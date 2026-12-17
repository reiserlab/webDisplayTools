/**
 * arena-telemetry.js — decoder + drainer for the G6 controller's telemetry RING
 * (firmware `feat/telemetry-ring`, design: docs/development/
 * controller-telemetry-ring-buffer-proposal.md § 3.1; first target: fw #50).
 *
 * The controller keeps a 64 KiB byte ring of timestamped records in
 * reboot-surviving OCRAM: CMD (every command it processed, with the reply
 * status), FRAME (each displayed frame change with its SD load + SPI time) and
 * STATE (mode changes, error glyphs, slow SD reads, overruns, boots). The host
 * drains it with GET_TELEMETRY_BLOCK 0xA9 using an ACK CURSOR: a block is only
 * freed by the NEXT request's ack_seq, so a lost or timed-out reply is harmless
 * — re-ask with the same ack and get the same bytes.
 *
 * Wire (little-endian):
 *   block payload: t_now_us u32 · first_seq u32 · n_records u16 · dropped u32 ·
 *                  more u8 · flags u8 (bit0 events on, bit1 contents survived a
 *                  reboot) · boot_count u16   = 18 B header, then records
 *   record: len u8 (total) · type u8 · seq u32 · t_us u32 · payload
 *     1 CMD   : cmd u8 · status u8 · plen u8 · payload[plen ≤ 8]   (request bytes)
 *     2 FRAME : idx u16 · pattern u16 · sd_load_us u32 · spi_us u32   (20 B; 26 B in ring v2, see below)
 *     3 STATE : kind u8 · code u8 · arg u16
 *               kind 8 wdog_context (boot after a watchdog reset, fw eca07f6 follow-up): code = the
 *               watchdog handler's EXC_RETURN low byte (0xF9 preempted thread mode, 0xF1 a handler),
 *               arg bits 0–8 = stacked xPSR IPSR (0 = thread, 138 = the PIT handler), bits 9–15 =
 *               isr_last before the watchdog overwrote it. kind 9 prev_isr_count: code = ISR id,
 *               arg = previous boot's entry count >> 12 (saturating). kind 10 timer_fail:
 *               IntervalTimer::begin() failed, arg = requested refresh rate.
 *               kind 15 dio_edge (fw src/DioPair.h, 0xCB flags bit 7): one selected edge on
 *               "Digital IO 3 (5V)" / "Digital IO 4 (5V)". t_us = the time of the EDGE (taken in
 *               the pin interrupt), so it can be slightly EARLIER than the record before it in
 *               the ring — never assume t_us is monotonic across kinds. code bits 2:0 = port
 *               (3 | 4), bit 7 = level after the edge, bit 6 = overflow marker (port and level
 *               0); arg = that port's count of accepted edges since boot (low 16 bits), or on
 *               a marker the number of overflow episodes since boot. Over 32 edges per 10 ms
 *               (both ports together) logging pauses on BOTH ports for 10 ms and one marker is
 *               written: edges in the gap are lost and not counted.
 *     0 PAD   : filler at the ring's wrap point (skipped)
 *
 * Log rows (behavior_v2 companion streams, proposal § 3.3; `rx` = host receive
 * epoch ms, `t_us` = raw controller micros(), `seq` = ring sequence):
 *   ["cc", rx, t_us, seq, cmd, status, "reqhex"]
 *   ["cf", rx, t_us, seq, idx, pattern, sd_load_us, spi_us(, req_age_us, superseded, flags)]
 *         — the three trailing fields exist only for ring-v2 firmware (0xCB flags bit 5,
 *           26 B FRAME records); readers must treat them as optional.
 *   ["cs", rx, t_us, seq, kind, code, arg]
 *
 * Classic dual-export (window global + CommonJS), no bare ES `export`.
 */
(function (global) {
    'use strict';

    const HEADER_BYTES = 18;
    const REC = { PAD: 0, CMD: 1, FRAME: 2, STATE: 3 };
    const STATE_KINDS = {
        1: 'boot',
        2: 'state_change',
        3: 'error_glyph',
        4: 'sd_slow',
        5: 'ring_overrun',
        6: 'telemetry',
        7: 'sd_open',
        8: 'wdog_context',
        9: 'prev_isr_count',
        10: 'timer_fail', // IntervalTimer::begin() failed: arg = requested refresh rate (Hz)
        11: 'sd_layout', // after sd_open: code bit0 contiguous file, bit1 exFAT; arg = sectors/cluster
        12: 'sd_slow_ctx', // follows sd_slow: code = SdFat card errorCode() (sticky), arg = errorData() >> 16 (USDHC error bits)
        13: 'sd_reads', // at STOP / next trial start: reads = arg << code (readFrame calls while that pattern was open)
        14: 'sd_reads_ckpt', // every 30k reads while open: cumulative so far = arg << code (lower bound if the run dies)
        15: 'dio_edge', // Digital IO 3/4 input edge: code bits 2:0 port, bit 7 level, bit 6 overflow marker; arg = accepted-edge count (or overflow episodes)
        16: 'panel_reply', // panel reply check (fw PanelReply.h), rate-limited: code = panel (0-based) of the first bad reply, arg = reply class << 12 | min(4095, bad replies since the last record)
        17: 'panel_reply_raw', // follows panel_reply: code = byte 0 of that reply as received, arg = byte 1 | byte 2 << 8
        18: 'ain_sample', // logged analog input (fw feat/ai-sampler): code bits 1:0 channel, bit 7 calibrated, bit 6 clipped; arg = int16 mV, mean of the log interval; t_us = START of the interval
        19: 'loop_config' // start of a closed-loop trial: code = loop input (0 Analog In 1, 1 Analog In 1 - Analog In 2), arg = gain int16 (tenths of fps per volt)
    };
    const ST_DIO_EDGE = 15;
    const ST_PANEL_REPLY = 16;
    const ST_AIN_SAMPLE = 18;
    const ST_LOOP_CONFIG = 19;
    const AIN_SAMPLE_CALIBRATED = 0x80;
    const AIN_SAMPLE_CLIPPED = 0x40;
    // Records whose t_us is NOT the time the record was written (an edge, the start of a
    // log interval): they can precede the record before them. Consumers that keep a clock
    // (js/trial-quality.js) must skip them.
    const isBackdated = (rec) =>
        !!rec &&
        rec.kind === 'state' &&
        (rec.stateKind === ST_DIO_EDGE || rec.stateKind === ST_AIN_SAMPLE);
    const DIO_EDGE_LEVEL = 0x80;
    const DIO_EDGE_OVERFLOW = 0x40;
    // Ring drain interval (ms). The delivery lag of a controller event (a Digital IO
    // edge, a frame record) to the Studio is at most one interval plus the read; a
    // shorter interval costs more USB round trips on the link the run also uses.
    const POLL_PRESETS_MS = [10, 25, 50, 100, 500];
    const DEFAULT_POLL_MS = 50;
    /** A stored / typed value → one of POLL_PRESETS_MS (anything else → the default). */
    function normalizePollMs(v) {
        const n = typeof v === 'string' && v.trim() !== '' ? Number(v) : v;
        return POLL_PRESETS_MS.indexOf(n) !== -1 ? n : DEFAULT_POLL_MS;
    }
    // sd_slow (kind 4) code byte, ring v2: bits 0-1 = slowest phase of the read, bit 7 = read error.
    const SD_SLOW_PHASES = ['unknown', 'seek', 'body', 'tail'];
    const ISR_NAMES = [
        'none',
        'refresh_timer',
        'spi_dma',
        'watchdog',
        'usb',
        'sdhc',
        'lpspi',
        'pit'
    ];
    const ARENA_STATES = [
        'ALL_OFF',
        'ALL_ON',
        'STREAMING_FRAME',
        'OPEN_LOOP',
        'SHOW_FRAME',
        'CLOSED_LOOP',
        'PSRAM_PLAY',
        'ERROR_DISPLAY'
    ];
    const NO_ACK = 0xffffffff;

    const hex = (u8) =>
        Array.from(u8)
            .map((b) => b.toString(16).padStart(2, '0'))
            .join('');

    function u16(m, o) {
        return m[o] | (m[o + 1] << 8);
    }
    function u32(m, o) {
        return (m[o] | (m[o + 1] << 8) | (m[o + 2] << 16) | (m[o + 3] << 24)) >>> 0;
    }
    /** a is after b in modular u32 sequence space (half-range rule). */
    function seqAfter(a, b) {
        const d = (a - b) >>> 0;
        return d !== 0 && d < 0x80000000;
    }

    /** Parse one 0xA9 reply FRAME (as returned by session.send) → block or null. */
    function parseBlock(resp, wire) {
        const W = wire || (typeof global !== 'undefined' ? global.ArenaWireG6 : null);
        const d = W ? W.decodeResponse(resp) : null;
        if (!d || !d.ok) return null;
        const m = d.payload;
        if (!m || m.length < HEADER_BYTES) return null;
        const block = {
            tNowUs: u32(m, 0),
            firstSeq: u32(m, 4),
            nRecords: u16(m, 8),
            dropped: u32(m, 10),
            more: !!(m[14] & 1),
            flags: m[15],
            eventsEnabled: !!(m[15] & 1),
            survivedReboot: !!(m[15] & 2),
            disabledHeapCollision: !!(m[15] & 4), // ring refused: heap reached its address
            syntheticOn: !!(m[15] & 8), // T1 synthetic producer running
            bootCount: u16(m, 16),
            records: [],
            bytes: m.length - HEADER_BYTES,
            malformed: 0,
            rawHex: hex(m) // decoder-independent copy (kept only in crash dumps)
        };
        let o = HEADER_BYTES;
        while (o < m.length) {
            const len = m[o];
            if (len < 2 || o + len > m.length) {
                block.malformed++;
                break;
            }
            const type = m[o + 1];
            if (type === REC.PAD) {
                o += len;
                continue;
            }
            if (len < 10) {
                block.malformed++;
                o += len;
                continue;
            }
            const rec = { type, seq: u32(m, o + 2), tUs: u32(m, o + 6) };
            const p = o + 10;
            const plen = len - 10;
            if (type === REC.CMD && plen >= 3) {
                rec.kind = 'cmd';
                rec.cmd = m[p];
                rec.status = m[p + 1];
                const n = Math.min(m[p + 2], plen - 3, 8);
                rec.req = hex(m.subarray(p + 3, p + 3 + n));
            } else if (type === REC.FRAME && plen >= 10) {
                rec.kind = 'frame';
                rec.idx = u16(m, p);
                rec.pattern = u16(m, p + 2);
                rec.sdLoadUs = u32(m, p + 4); // u32: the 129 ms SD tail must fit (u16 caps at 65 ms)
                rec.spiUs = u16(m, p + 8);
                if (plen >= 16) {
                    // Ring v2 (fw sd_fastpath): dispatch→SPI latency of the request that
                    // produced this frame (u32 — a 30–90 ms card stall must be representable),
                    // loads replaced before any transfer, source flags.
                    rec.reqAgeUs = u32(m, p + 10);
                    rec.superseded = m[p + 14];
                    rec.flags = m[p + 15];
                    rec.sdRead = !!(rec.flags & 0x01);
                    rec.contiguous = !!(rec.flags & 0x02);
                }
            } else if (type === REC.STATE && plen >= 4) {
                rec.kind = 'state';
                rec.stateKind = m[p];
                rec.stateName = STATE_KINDS[m[p]] || 'kind_' + m[p];
                rec.code = m[p + 1];
                rec.arg = u16(m, p + 2);
                if (rec.stateKind === 2)
                    rec.codeName = ARENA_STATES[rec.code] || 'state_' + rec.code;
                if (rec.stateKind === 8) {
                    rec.ipsr = rec.arg & 0x1ff;
                    rec.priorIsr = rec.arg >> 9;
                    rec.priorIsrName = ISR_NAMES[rec.priorIsr] || 'isr_' + rec.priorIsr;
                    rec.preempted = rec.ipsr === 0 ? 'thread' : 'handler_' + rec.ipsr;
                    // EXC_RETURN low byte: bit 3 = 1 → returned to thread mode (0xF9/0xE9/0xFD/0xED),
                    // 0 → a handler was preempted (0xF1/0xE1). FP-stacked variants clear bit 4.
                    rec.excReturnMode = rec.code & 0x08 ? 'thread' : 'handler';
                }
                if (rec.stateKind === 9) {
                    rec.isrName = ISR_NAMES[rec.code] || 'isr_' + rec.code;
                    rec.countApprox = rec.arg * 4096;
                }
                if (rec.stateKind === 4) {
                    rec.readUs = rec.arg * 100;
                    rec.phase = SD_SLOW_PHASES[rec.code & 0x03]; // 'unknown' on ring-v1 firmware (code 0)
                    rec.readError = !!(rec.code & 0x80);
                }
                if (rec.stateKind === 11) {
                    rec.contiguous = !!(rec.code & 0x01);
                    rec.exfat = !!(rec.code & 0x02);
                    rec.legacySeek = !!(rec.code & 0x04); // SET_SD_DIAG bit0 in force at this open (A/B arm)
                    rec.noSameIndexSkip = !!(rec.code & 0x08); // SET_SD_DIAG bit1 in force
                    rec.sectorsPerCluster = rec.arg;
                }
                if (rec.stateKind === 12) {
                    rec.cardErrorCode = rec.code; // sticky SdFat errorCode(): 0 = no driver error this boot
                    rec.irqstatHi = rec.arg; // USDHC IRQSTAT bits 16-31 at the driver's LAST error
                    rec.driverSawError = rec.code !== 0;
                }
                if (rec.stateKind === 13 || rec.stateKind === 14) {
                    rec.reads = rec.arg * Math.pow(2, rec.code); // code = binary shift
                    rec.checkpoint = rec.stateKind === 14; // 14: cumulative so far (lower bound); 13: final for that open
                }
                if (rec.stateKind === ST_DIO_EDGE) {
                    rec.overflow = !!(rec.code & DIO_EDGE_OVERFLOW);
                    if (rec.overflow) {
                        rec.overflowEpisodes = rec.arg; // episodes since boot (u16)
                    } else {
                        rec.port = rec.code & 0x07; // 3 | 4
                        rec.level = rec.code & DIO_EDGE_LEVEL ? 1 : 0; // level AFTER the edge
                        rec.edge = rec.level ? 'rising' : 'falling';
                        rec.edgeCount = rec.arg; // that port's accepted edges since boot, low 16 bits
                    }
                }
                if (rec.stateKind === ST_PANEL_REPLY) {
                    rec.panel = rec.code; // 0-based
                    rec.replyClass = rec.arg >> 12;
                    rec.replyCount = rec.arg & 0x0fff; // saturates at 4095
                }
                if (rec.stateKind === ST_AIN_SAMPLE) {
                    rec.channel = rec.code & 0x03; // 1 | 2
                    rec.calibrated = !!(rec.code & AIN_SAMPLE_CALIBRATED);
                    rec.clipped = !!(rec.code & AIN_SAMPLE_CLIPPED);
                    rec.mv = rec.arg >= 0x8000 ? rec.arg - 0x10000 : rec.arg; // mean of the interval
                }
                if (rec.stateKind === ST_LOOP_CONFIG) {
                    rec.loopInput = rec.code; // 0 Analog In 1, 1 Analog In 1 - Analog In 2
                    rec.gain = rec.arg >= 0x8000 ? rec.arg - 0x10000 : rec.arg; // tenths of fps per volt
                }
            } else {
                rec.kind = 'unknown';
                rec.raw = hex(m.subarray(p, p + plen));
                block.malformed++;
            }
            block.records.push(rec);
            o += len;
        }
        return block;
    }

    /**
     * The Digital IO 3/4 edge events of a parsed block, in ring order:
     *   edge   {seq, tUs, port, level, edge, edgeCount, lagUs}
     *   marker {seq, tUs, overflow: true, overflowEpisodes, lagUs}
     * `tUs` is the controller clock at the EDGE (same clock as FRAME records). `lagUs`
     * = block.tNowUs − tUs: how old the edge was when the controller built this reply,
     * i.e. the delivery lag set by the poll interval (without the USB transit).
     */
    function dioEdges(block) {
        const out = [];
        if (!block || !block.records) return out;
        for (const r of block.records) {
            if (r.kind !== 'state' || r.stateKind !== ST_DIO_EDGE) continue;
            const lagUs = (block.tNowUs - r.tUs) >>> 0;
            if (r.overflow)
                out.push({
                    seq: r.seq,
                    boot: block.bootCount,
                    tUs: r.tUs,
                    overflow: true,
                    overflowEpisodes: r.overflowEpisodes,
                    lagUs
                });
            else
                out.push({
                    seq: r.seq,
                    boot: block.bootCount,
                    tUs: r.tUs,
                    port: r.port,
                    level: r.level,
                    edge: r.edge,
                    edgeCount: r.edgeCount,
                    lagUs
                });
        }
        return out;
    }

    /** Compact log rows for a parsed block (proposal § 3.3). `rx` = receive epoch ms. */
    function toRows(block, rx) {
        const rows = [];
        for (const r of block.records) {
            if (r.kind === 'cmd') rows.push(['cc', rx, r.tUs, r.seq, r.cmd, r.status, r.req]);
            else if (r.kind === 'frame') {
                const row = ['cf', rx, r.tUs, r.seq, r.idx, r.pattern, r.sdLoadUs, r.spiUs];
                if (r.reqAgeUs != null) row.push(r.reqAgeUs, r.superseded, r.flags); // ring v2 only
                rows.push(row);
            } else if (r.kind === 'state')
                rows.push(['cs', rx, r.tUs, r.seq, r.stateKind, r.code, r.arg]);
        }
        return rows;
    }

    /** The `streams` schema line the bridge log carries once per logging session. */
    const STREAM_SCHEMA = {
        cc: {
            cols: ['rx', 't_us', 'seq', 'cmd', 'status', 'req'],
            desc: 'controller-side command record'
        },
        cf: {
            cols: [
                'rx',
                't_us',
                'seq',
                'idx',
                'pattern',
                'sd_load_us',
                'spi_us',
                'req_age_us',
                'superseded',
                'flags'
            ],
            desc: 'displayed frame change (req_age_us/superseded/flags only from ring-v2 firmware; optional)'
        },
        cs: {
            cols: ['rx', 't_us', 'seq', 'kind', 'code', 'arg'],
            desc: 'state/error/boot event',
            kinds: STATE_KINDS
        }
    };

    /**
     * Ack-cursor drainer. `session.send(bytes, {timeoutMs})` returns the reply
     * frame. State: `ackSeq` = last seq stored by the host (sent as the ack on
     * the next request), stats for the UI/log.
     * @param {object} d {session, wire, timeoutMs=1500, maxBytes=178, maxChunks=40, now,
     *        onRecords(block, rows, rx) → return false to REFUSE the rows (not stored):
     *        the drainer then withholds its ack so the controller keeps them.}
     */
    function createDrainer(d) {
        const session = d.session;
        const W = d.wire || (typeof global !== 'undefined' ? global.ArenaWireG6 : null);
        const timeoutMs = d.timeoutMs || 1500;
        const maxBytes = d.maxBytes || 178; // the firmware's record budget per block
        // Per-poll budget = maxChunks × 178 B. Under Chrome's background-tab timer
        // throttling a poll may run only once per second, and Mode-3 production at
        // 200–286 Hz with 26 B FRAME records is ~6.5–10 KB/s (Codex review,
        // 2026-09-13): 40 chunks (7 KB) could not keep up and would silently lose
        // the evidence that certifies a trial. 200 chunks ≈ 35 KB per poll; the loop
        // stops at `more == 0`, so the cost is paid only while a backlog exists.
        const maxChunks = d.maxChunks || 200;
        const now = d.now || (() => Date.now());
        const onRecords = d.onRecords || (() => {});
        // Coverage events for the per-trial verdict (whole-stack review, 2026-09-13): a
        // drain error, a refused batch or a sequence gap means records may be missing
        // from the log — the trial open at that moment can be 'unknown' but never 'pass'.
        const onCoverage = d.onCoverage || (() => {});
        const st = {
            ackSeq: NO_ACK, // nothing acked yet
            lastSeq: null, // highest seq seen
            records: 0,
            blocks: 0,
            bytes: 0,
            gaps: 0, // seq discontinuities seen (should equal controller-reported drops)
            dropped: 0, // controller's LIFETIME eviction counter (header value, since its boot)
            droppedBase: null, // that counter at our first block of this ring incarnation
            droppedSession: 0, // evictions since then = loss this drainer could have prevented
            errors: 0,
            notStored: 0, // rows the sink refused (ack withheld, will be re-read)
            duplicates: 0, // records re-delivered after a rearm (already stored, dropped)
            incarnations: 0, // ring re-initialisations seen (power cycles)
            lastTNowUs: null,
            bootCount: null,
            survivedReboot: false,
            lastError: null
        };
        let busy = false;
        let peekNext = false; // next request goes out with NO_ACK (see rearm)
        const idleWaiters = [];

        /**
         * One poll: ask with the current ack, parse, ack what we got. Follows
         * `more` up to maxChunks. Resolves the array of parsed blocks.
         */
        async function drainOnce(opts) {
            if (busy) return [];
            busy = true;
            const blocks = [];
            try {
                for (let i = 0; i < maxChunks; i++) {
                    const ack = st.lastSeq == null || peekNext ? NO_ACK : st.lastSeq;
                    let resp;
                    try {
                        resp = await session.send(W.encodeGetTelemetryBlock(ack, maxBytes), {
                            timeoutMs,
                            silent: true // the reply IS the log; don't echo 20 requests/s into it
                        });
                    } catch (e) {
                        st.errors++;
                        st.lastError = (e && e.message) || String(e);
                        onCoverage('drain_error', { error: st.lastError });
                        break;
                    }
                    const block = parseBlock(resp, W);
                    if (!block) {
                        st.errors++;
                        st.lastError = 'unparseable telemetry block';
                        onCoverage('drain_error', { error: st.lastError });
                        break;
                    }
                    const rx = now();
                    let freshRing = false;
                    // Ring incarnation check (review finding: an old ack after a power
                    // cycle would free unseen records). A different boot_count with the
                    // ring NOT marked survived ⇒ fresh ring: forget the cursor. Same
                    // incarnation after a rearm ⇒ drop records we already stored.
                    if (peekNext) {
                        peekNext = false;
                        if (st.bootCount != null && block.bootCount !== st.bootCount) {
                            if (!block.survivedReboot) {
                                st.lastSeq = null;
                                freshRing = true;
                            }
                            st.incarnations++;
                        }
                        if (st.lastSeq != null) {
                            const before = block.records.length;
                            block.records = block.records.filter((r) =>
                                seqAfter(r.seq, st.lastSeq)
                            );
                            st.duplicates += before - block.records.length;
                        }
                    }
                    st.blocks++;
                    st.bytes += block.bytes;
                    st.lastTNowUs = block.tNowUs;
                    st.dropped = block.dropped;
                    // The header counter is the controller's lifetime eviction count: it
                    // includes everything the ring evicted before this drainer ever asked
                    // (a Studio connected hours after boot sees thousands with gaps 0).
                    // Only the growth since our first block of this incarnation is loss
                    // the host could have prevented, so that is what the UI reports.
                    if (st.droppedBase == null || freshRing || block.dropped < st.droppedBase) {
                        st.droppedBase = block.dropped;
                    }
                    st.droppedSession = (block.dropped - st.droppedBase) >>> 0;
                    st.bootCount = block.bootCount;
                    st.survivedReboot = block.survivedReboot;
                    st.heapCollision = block.disabledHeapCollision;
                    if (block.records.length) {
                        // ACK MEANS STORED (review finding): hand the rows to the sink
                        // first; only when it accepted them does the cursor advance.
                        // A refused block is re-requested with the old ack next poll.
                        const accepted = onRecords(block, toRows(block, rx), rx) !== false;
                        if (!accepted) {
                            st.notStored++;
                            onCoverage('rows_not_stored', {
                                seq: block.records[0].seq,
                                n: block.records.length
                            });
                            blocks.push(block);
                            break;
                        }
                        for (const r of block.records) {
                            if (st.lastSeq != null && r.seq !== (st.lastSeq + 1) >>> 0) {
                                st.gaps++;
                                onCoverage('seq_gap', { from: st.lastSeq, to: r.seq });
                            }
                            st.lastSeq = r.seq;
                            st.records++;
                        }
                        st.ackSeq = st.lastSeq;
                    }
                    blocks.push(block);
                    if (!block.more || (opts && opts.single)) break;
                }
            } finally {
                busy = false;
                idleWaiters.splice(0).forEach((r) => r());
            }
            return blocks;
        }

        /** Drain until the controller reports nothing more (post-reboot crash dump). */
        async function drainAll(limitChunks) {
            const all = [];
            for (let i = 0; i < (limitChunks || 400); i++) {
                const refusedBefore = st.notStored;
                const blocks = await drainOnce({ single: true });
                if (!blocks.length) break;
                if (st.notStored > refusedBefore) break; // sink refused: don't spin on the same block
                all.push(blocks[0]);
                if (!blocks[0].more && !blocks[0].records.length) break;
                if (!blocks[0].more) break;
            }
            return all;
        }

        /** Forget the cursor entirely (test/reset helper). */
        function reset() {
            st.ackSeq = NO_ACK;
            st.lastSeq = null;
            st.droppedBase = null;
            st.droppedSession = 0;
            peekNext = false;
        }

        /**
         * Re-arm after a (re)connection or a controller reboot: the NEXT request
         * carries NO_ACK, so nothing is freed until we have seen which ring
         * incarnation answers. Same incarnation ⇒ already-stored records are
         * dropped as duplicates and the cursor continues; fresh ring ⇒ cursor reset.
         */
        function rearm() {
            peekNext = true;
        }

        /** Resolves once no drain is in flight (post-mortem: own the link, THEN go quiet). */
        function idle() {
            return busy ? new Promise((r) => idleWaiters.push(r)) : Promise.resolve();
        }

        return { drainOnce, drainAll, reset, rearm, idle, stats: st };
    }

    /**
     * Single-flight periodic poller (the Analog In poller's shape): `canPoll()`
     * gates each tick; `drainer.drainOnce()` does the work.
     */
    function createPoller(a) {
        const drainer = a.drainer;
        const canPoll = a.canPoll || (() => ({ ok: true }));
        const onState = a.onState || (() => {});
        // Optional throttle-proof timer {set(ms, cb) → handle, clear(handle)} — the
        // runner's Worker-backed ArenaRunnerG6.sleepTimer(). A page setInterval is
        // clamped to 1 s once the tab is hidden or the window is covered (1 min after
        // 5 min hidden), which would turn a 50 ms drain into a 1 s one exactly when
        // the operator works in another window. With `timer`, ticks are a re-armed
        // chain of one-shot waits instead of a setInterval.
        const chainTimer = a.timer && typeof a.timer.set === 'function' ? a.timer : null;
        let timer = null;
        let chain = null; // { handle } while the chained timer is armed
        let intervalMs = 0;
        let state = 'stopped';
        let reason = '';
        let ticks = 0;
        let skipped = 0;
        let running = false;
        function setState(s, r) {
            if (s === state && (r || '') === reason) return;
            state = s;
            reason = r || '';
            onState(state, reason);
        }
        async function tick() {
            ticks++;
            const g = canPoll();
            if (!(g && g.ok)) {
                setState('paused', (g && g.reason) || 'paused');
                return false;
            }
            if (running) {
                skipped++;
                return false;
            }
            running = true;
            try {
                await drainer.drainOnce();
                setState(
                    drainer.stats.lastError && drainer.stats.errors ? 'polling' : 'polling',
                    ''
                );
                return true;
            } finally {
                running = false;
            }
        }
        return {
            tick,
            start(ms, setIntervalImpl, clearIntervalImpl) {
                this.stop();
                intervalMs = ms || DEFAULT_POLL_MS;
                if (chainTimer && !setIntervalImpl) {
                    const mine = { handle: null };
                    chain = mine;
                    const arm = () => {
                        mine.handle = chainTimer.set(intervalMs, () => {
                            if (chain !== mine) return; // stopped or restarted meanwhile
                            arm(); // fixed cadence: re-arm first, the tick is single-flight
                            tick();
                        });
                    };
                    arm();
                    setState('polling', '');
                    return;
                }
                const si =
                    setIntervalImpl || (typeof setInterval === 'function' ? setInterval : null);
                const ci =
                    clearIntervalImpl ||
                    (typeof clearInterval === 'function' ? clearInterval : null);
                // Plain calls only: window.clearInterval invoked as a METHOD of this
                // poller object throws "Illegal invocation" in browsers (found on the
                // bench 2026-09-12 — it would have aborted the fault post-mortem).
                this._clear = ci ? (h) => ci(h) : null;
                if (!si) throw new Error('telemetry poller: no setInterval available');
                timer = si(() => {
                    tick();
                }, intervalMs);
                setState('polling', '');
            },
            stop() {
                if (timer && this._clear) this._clear(timer);
                timer = null;
                if (chain) {
                    const c = chain;
                    chain = null;
                    if (c.handle != null) chainTimer.clear(c.handle);
                }
                intervalMs = 0;
                setState('stopped', '');
            },
            get state() {
                return state;
            },
            get reason() {
                return reason;
            },
            /** The interval the poller is running at (0 when stopped). */
            get intervalMs() {
                return intervalMs;
            },
            /** 'worker' | 'timeout' (the chained timer's mechanism) or 'interval' (page setInterval). */
            get timerKind() {
                return chainTimer ? chainTimer.kind || 'chain' : 'interval';
            },
            get counts() {
                return { ticks, skipped };
            }
        };
    }

    const ArenaTelemetry = {
        HEADER_BYTES,
        REC,
        STATE_KINDS,
        SD_SLOW_PHASES,
        ARENA_STATES,
        NO_ACK,
        ST_DIO_EDGE,
        ST_AIN_SAMPLE,
        ST_LOOP_CONFIG,
        isBackdated,
        POLL_PRESETS_MS,
        DEFAULT_POLL_MS,
        normalizePollMs,
        STREAM_SCHEMA,
        parseBlock,
        toRows,
        dioEdges,
        createDrainer,
        createPoller
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = ArenaTelemetry;
    if (typeof global !== 'undefined') global.ArenaTelemetry = ArenaTelemetry;
})(typeof window !== 'undefined' ? window : this);
