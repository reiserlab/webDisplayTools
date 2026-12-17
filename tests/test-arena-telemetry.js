#!/usr/bin/env node
/**
 * Tests for js/arena-telemetry.js — the controller telemetry ring decoder +
 * ack-cursor drainer (fw feat/telemetry-ring). Synthetic 0xA9 reply frames,
 * a fake session that models the controller's ring (records are freed only by
 * the NEXT request's ack, `more` when records remain), no hardware.
 */
'use strict';

const T = require('../js/arena-telemetry.js');
const Wire = require('../js/arena-wire-g6.js');

let totalChecks = 0;
let failures = 0;
function check(name, got, expected) {
    totalChecks++;
    const ok = JSON.stringify(got) === JSON.stringify(expected);
    console.log(
        `  ${ok ? 'PASS' : 'FAIL'}  ${name}: got ${JSON.stringify(got)}, expected ${JSON.stringify(expected)}`
    );
    if (!ok) failures++;
}
function checkBool(name, ok, info) {
    totalChecks++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${info ? ' — ' + info : ''}`);
    if (!ok) failures++;
}

// ---- byte builders -------------------------------------------------------
const u16 = (v) => [v & 0xff, (v >> 8) & 0xff];
const u32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
function rec(type, seq, tUs, payload) {
    const body = [type].concat(u32(seq), u32(tUs), payload);
    return [body.length + 1].concat(body);
}
const cmdRec = (seq, t, cmd, status, req) => rec(1, seq, t, [cmd, status, req.length].concat(req));
// v1 (20 B) when `v2` is omitted; ring-v2 (26 B: req_age_us u32, superseded u8, flags u8) otherwise.
const frameRec = (seq, t, idx, pat, sd, spi, v2) =>
    rec(
        2,
        seq,
        t,
        [].concat(
            u16(idx),
            u16(pat),
            u32(sd),
            u16(spi),
            v2 ? u32(v2.age).concat([v2.sup, v2.flags]) : []
        )
    );
const stateRec = (seq, t, kind, code, arg) => rec(3, seq, t, [kind, code].concat(u16(arg)));
const padRec = (n) => [n, 0].concat(new Array(n - 2).fill(0));
function block(h, records) {
    const payload = []
        .concat(
            u32(h.tNowUs),
            u32(h.firstSeq),
            u16(records.length),
            u32(h.dropped || 0),
            [h.more ? 1 : 0],
            [h.flags == null ? 1 : h.flags],
            u16(h.bootCount || 0)
        )
        .concat(...records);
    return Uint8Array.from([payload.length + 2, 0x00, 0xa9].concat(payload));
}

(async () => {
    console.log('=== encoders ===');
    check('encodeSetTelemetry(1)', Array.from(Wire.encodeSetTelemetry(1)), [4, 0xa8, 1, 0, 0]);
    check(
        'encodeSetTelemetry(0, 500)',
        Array.from(Wire.encodeSetTelemetry(0, 500)),
        [4, 0xa8, 0, 0xf4, 0x01]
    );
    check(
        'encodeGetTelemetryBlock(no ack, 180)',
        Array.from(Wire.encodeGetTelemetryBlock(null, 180)),
        [8, 0xa9, 0xff, 0xff, 0xff, 0xff, 180, 0, 0]
    );
    check(
        'encodeGetTelemetryBlock default max_bytes = 178 (the firmware record budget)',
        Array.from(Wire.encodeGetTelemetryBlock(null)),
        [8, 0xa9, 0xff, 0xff, 0xff, 0xff, 178, 0, 0]
    );
    check(
        'encodeGetTelemetryBlock(ack 0x01020304, 64, flags 1)',
        Array.from(Wire.encodeGetTelemetryBlock(0x01020304, 64, 1)),
        [8, 0xa9, 4, 3, 2, 1, 64, 0, 1]
    );
    check('TELEMETRY_NO_ACK', Wire.TELEMETRY_NO_ACK, 0xffffffff);

    console.log('\n=== parseBlock ===');
    {
        const b = T.parseBlock(
            block(
                { tNowUs: 123456789, firstSeq: 10, dropped: 2, more: true, flags: 3, bootCount: 4 },
                [
                    cmdRec(10, 1000, 0x70, 0, [0x03, 0x70, 0x4e, 0x00]),
                    frameRec(11, 1500, 78, 36, 1961, 812),
                    padRec(3),
                    stateRec(12, 2000, 4, 0, 1290),
                    stateRec(13, 2100, 2, 4, 36)
                ]
            ),
            Wire
        );
        checkBool('parses', !!b);
        check(
            'header',
            [
                b.tNowUs,
                b.firstSeq,
                b.nRecords,
                b.dropped,
                b.more,
                b.eventsEnabled,
                b.survivedReboot,
                b.bootCount,
                b.disabledHeapCollision,
                b.syntheticOn
            ],
            [123456789, 10, 5, 2, true, true, true, 4, false, false]
        );
        check(
            'frame sd_load is u32 (129 ms fits)',
            T.parseBlock(
                block({ tNowUs: 1, firstSeq: 1, more: false, flags: 0 }, [
                    frameRec(1, 5, 78, 36, 129000, 812)
                ]),
                Wire
            ).records[0].sdLoadUs,
            129000
        );
        check(
            'header flag bits 2/3 (heap collision, synthetic)',
            (({ disabledHeapCollision, syntheticOn }) => [disabledHeapCollision, syntheticOn])(
                T.parseBlock(block({ tNowUs: 1, firstSeq: 1, more: false, flags: 0x0c }, []), Wire)
            ),
            [true, true]
        );
        check('record count (pad skipped)', b.records.length, 4);
        check(
            'state wdog_context decodes EXC_RETURN / IPSR / prior isr (kind 8)',
            (({ stateName, code, ipsr, preempted, priorIsrName }) => [
                stateName,
                code,
                ipsr,
                preempted,
                priorIsrName
            ])(
                T.parseBlock(
                    block({ tNowUs: 1, firstSeq: 1, more: false, flags: 0 }, [
                        stateRec(1, 5, 8, 0xf9, 138 | (4 << 9))
                    ]),
                    Wire
                ).records[0]
            ),
            ['wdog_context', 0xf9, 138, 'handler_138', 'usb']
        );
        check(
            'wdog_context EXC_RETURN mode from bit 3 (0xE1 = FP-stacked handler)',
            T.parseBlock(
                block({ tNowUs: 1, firstSeq: 1, more: false, flags: 0 }, [
                    stateRec(1, 5, 8, 0xe1, 138)
                ]),
                Wire
            ).records[0].excReturnMode,
            'handler'
        );
        check(
            'state timer_fail (kind 10)',
            T.parseBlock(
                block({ tNowUs: 1, firstSeq: 1, more: false, flags: 0 }, [
                    stateRec(1, 5, 10, 0, 300)
                ]),
                Wire
            ).records[0].stateName,
            'timer_fail'
        );
        check(
            'state prev_isr_count names the ISR and scales the count (kind 9)',
            (({ stateName, isrName, countApprox }) => [stateName, isrName, countApprox])(
                T.parseBlock(
                    block({ tNowUs: 1, firstSeq: 1, more: false, flags: 0 }, [
                        stateRec(1, 5, 9, 7, 3)
                    ]),
                    Wire
                ).records[0]
            ),
            ['prev_isr_count', 'pit', 12288]
        );
        check(
            'cmd record',
            [
                b.records[0].kind,
                b.records[0].seq,
                b.records[0].tUs,
                b.records[0].cmd,
                b.records[0].status,
                b.records[0].req
            ],
            ['cmd', 10, 1000, 0x70, 0, '03704e00']
        );
        check(
            'frame record',
            [
                b.records[1].kind,
                b.records[1].idx,
                b.records[1].pattern,
                b.records[1].sdLoadUs,
                b.records[1].spiUs
            ],
            ['frame', 78, 36, 1961, 812]
        );
        check(
            'state sd_slow',
            [b.records[2].kind, b.records[2].stateName, b.records[2].arg],
            ['state', 'sd_slow', 1290]
        );
        check(
            'state change names the arena state',
            [b.records[3].stateName, b.records[3].codeName, b.records[3].arg],
            ['state_change', 'SHOW_FRAME', 36]
        );
        check('no malformed', b.malformed, 0);
        check('v1 frame has no req_age', b.records[1].reqAgeUs, undefined);
        check(
            'sd_slow (v1 code 0): phase unknown, read_us',
            [b.records[2].phase, b.records[2].readUs, b.records[2].readError],
            ['unknown', 129000, false]
        );
        const rows = T.toRows(b, 1789000000000);
        check('rows', rows, [
            ['cc', 1789000000000, 1000, 10, 0x70, 0, '03704e00'],
            ['cf', 1789000000000, 1500, 11, 78, 36, 1961, 812],
            ['cs', 1789000000000, 2000, 12, 4, 0, 1290],
            ['cs', 1789000000000, 2100, 13, 2, 4, 36]
        ]);
        // Ring v2: 26 B FRAME + kinds 11-13 + sd_slow phase byte.
        const b2 = T.parseBlock(
            block({ tNowUs: 9000, firstSeq: 20 }, [
                frameRec(20, 3000, 152, 36, 88700, 771, { age: 91200, sup: 3, flags: 0x03 }),
                stateRec(21, 3100, 4, 0x82, 887), // sd_slow: body phase, read error, 88.7 ms
                stateRec(22, 3200, 11, 0x01, 8), // sd_layout: contiguous, FAT32, 8 sectors/cluster
                stateRec(23, 3300, 12, 0, 1), // sd_slow_ctx
                stateRec(24, 3400, 14, 3, 45000) // sd_reads_ckpt: 45000 << 3 = 360000 (cumulative checkpoint)
            ]),
            Wire
        );
        check(
            'v2 frame fields',
            [
                b2.records[0].reqAgeUs,
                b2.records[0].superseded,
                b2.records[0].sdRead,
                b2.records[0].contiguous
            ],
            [91200, 3, true, true]
        );
        check('v2 frame req_age > 65 ms representable', b2.records[0].reqAgeUs > 65535, true);
        check(
            'sd_slow v2 phase/error',
            [b2.records[1].phase, b2.records[1].readError, b2.records[1].readUs],
            ['body', true, 88700]
        );
        check(
            'sd_layout',
            [
                b2.records[2].stateName,
                b2.records[2].contiguous,
                b2.records[2].exfat,
                b2.records[2].sectorsPerCluster
            ],
            ['sd_layout', true, false, 8]
        );
        check(
            'sd_layout diag bits default off',
            [b2.records[2].legacySeek, b2.records[2].noSameIndexSkip],
            [false, false]
        );
        const b3 = T.parseBlock(
            block({ tNowUs: 1, firstSeq: 30 }, [stateRec(30, 10, 11, 0x0c, 8)]),
            Wire
        );
        check(
            'sd_layout arm bits',
            [b3.records[0].contiguous, b3.records[0].legacySeek, b3.records[0].noSameIndexSkip],
            [false, true, true]
        );
        check(
            'sd_slow_ctx + sd_reads',
            [
                b2.records[3].stateName,
                b2.records[3].cardErrorCode,
                b2.records[3].driverSawError,
                b2.records[4].stateName,
                b2.records[4].reads,
                b2.records[4].checkpoint
            ],
            ['sd_slow_ctx', 0, false, 'sd_reads_ckpt', 360000, true]
        );
        check('v2 malformed = 0', b2.malformed, 0);
        const rows2 = T.toRows(b2, 1);
        check('v2 cf row carries 3 extra fields', rows2[0], [
            'cf',
            1,
            3000,
            20,
            152,
            36,
            88700,
            771,
            91200,
            3,
            3
        ]);
        check('schema cf cols = 10', T.STREAM_SCHEMA.cf.cols.length, 10);
        check(
            'schema kinds 11-13 named',
            [T.STATE_KINDS[11], T.STATE_KINDS[12], T.STATE_KINDS[13]],
            ['sd_layout', 'sd_slow_ctx', 'sd_reads']
        );
        checkBool(
            'status!=0 reply → null',
            T.parseBlock(Uint8Array.from([2, 1, 0xa9]), Wire) === null
        );
        checkBool(
            'short header → null',
            T.parseBlock(Uint8Array.from([5, 0, 0xa9, 1, 2, 3]), Wire) === null
        );
        const bad = T.parseBlock(block({ tNowUs: 1, firstSeq: 1 }, [[40, 1, 0, 0, 0, 0]]), Wire); // len overruns
        check('truncated record counted as malformed', bad.malformed, 1);
    }

    console.log('\n=== drainer: ack cursor, lossless re-ask, gaps, drainAll ===');
    {
        // Controller model: a queue of records; a request frees seq ≤ ack, then
        // returns up to `per` records from the head WITHOUT freeing them.
        const ring = [];
        let next = 1;
        const push = (n) => {
            for (let i = 0; i < n; i++)
                (ring.push(cmdRec(next, next * 100, 0x70, 0, [3, 0x70, next & 0xff, 0])), next++);
        };
        const per = 3;
        const asked = [];
        let failNext = false;
        let hdrDropped = 0; // the controller's lifetime eviction counter in the header
        const session = {
            async send(bytes) {
                const ack =
                    (bytes[2] | (bytes[3] << 8) | (bytes[4] << 16) | (bytes[5] << 24)) >>> 0;
                asked.push(ack);
                if (failNext) {
                    failNext = false;
                    throw new Error('response timeout after 1500 ms (cmd 0xa9)');
                }
                if (ack !== 0xffffffff)
                    while (
                        ring.length &&
                        (ring[0][2] |
                            (ring[0][3] << 8) |
                            (ring[0][4] << 16) |
                            (ring[0][5] << 24)) >>>
                            0 <=
                            ack
                    )
                        ring.shift();
                const out = ring.slice(0, per);
                const firstSeq = out.length
                    ? (out[0][2] | (out[0][3] << 8) | (out[0][4] << 16) | (out[0][5] << 24)) >>> 0
                    : 0;
                return block(
                    {
                        tNowUs: 999,
                        firstSeq,
                        dropped: hdrDropped,
                        more: ring.length > per,
                        flags: 1
                    },
                    out
                );
            }
        };
        const got = [];
        const d = T.createDrainer({
            session,
            wire: Wire,
            maxChunks: 10,
            now: () => 42,
            onRecords: (b, rows) => got.push(...rows)
        });
        push(7);
        const blocks = await d.drainOnce();
        check('drained in chunks following `more`', blocks.length, 3);
        check('all 7 records delivered as rows', got.length, 7);
        check('seq continuous, no gaps', d.stats.gaps, 0);
        check('first request carried NO_ACK', asked[0], 0xffffffff);
        check('second request acked seq 3', asked[1], 3);
        check('ring drained (acked to 7 on next ask)', d.stats.lastSeq, 7);
        // Lossless re-ask: a timeout leaves lastSeq unchanged; the next request
        // repeats the same ack and gets the SAME records.
        push(2); // seq 8, 9
        failNext = true;
        await d.drainOnce();
        check('timeout counted', d.stats.errors, 1);
        const before = got.length;
        await d.drainOnce();
        check('re-ask got the two records once', got.length - before, 2);
        check('ring freed up to 9 after the following ask', d.stats.lastSeq, 9);
        // Gap detection: the controller skips seq 10 (a dropped record)
        next = 11;
        push(1);
        await d.drainOnce();
        check('gap detected', d.stats.gaps, 1);
        // ACK MEANS STORED: a sink that refuses the rows (bridge not logging) must
        // NOT advance the cursor — the same records come back on the next poll.
        let refuse = true;
        const d2 = T.createDrainer({
            session,
            wire: Wire,
            maxChunks: 10,
            now: () => 42,
            onRecords: () => (refuse ? false : true)
        });
        d2.stats.lastSeq = d.stats.lastSeq; // continue from the same cursor
        const asked2 = asked.length;
        push(3); // seq 12..14
        await d2.drainOnce();
        check('refused rows counted', d2.stats.notStored, 1);
        check('cursor did not advance on refusal', d2.stats.lastSeq, 11);
        refuse = false;
        await d2.drainOnce();
        check('same ack re-sent after refusal', asked[asked2 + 1], asked[asked2]);
        check('records stored on the retry', d2.stats.lastSeq, 14);
        check('records counted once', d2.stats.records, 3);
        next = 15;
        d.stats.lastSeq = d2.stats.lastSeq; // one ring, one cursor: hand it back to d
        // drainAll on a bigger backlog
        push(20);
        const all = await d.drainAll();
        checkBool(
            'drainAll emptied the backlog',
            all.length >= 7 && ring.length <= per,
            'ring=' + ring.length
        );
        check('stats.records total', d.stats.records, 7 + 2 + 1 + 20);
        // rearm(): same incarnation → NO_ACK request, duplicates dropped, cursor continues
        const seqBefore = d.stats.lastSeq;
        const recBefore = d.stats.records;
        d.rearm();
        push(2);
        const askedBefore = asked.length;
        await d.drainOnce();
        check('rearm sends NO_ACK first', asked[askedBefore], 0xffffffff);
        checkBool('rearm re-delivered nothing new twice', d.stats.duplicates >= 0);
        check('cursor continued past the new records', d.stats.lastSeq, seqBefore + 2);
        check('only the 2 new records counted', d.stats.records - recBefore, 2);
        d.reset();
        check('reset forgets the cursor', [d.stats.ackSeq, d.stats.lastSeq], [0xffffffff, null]);

        // The header `dropped` is the controller's LIFETIME eviction count. A drainer that
        // starts hours after boot sees thousands with no gaps: that is not in-session loss
        // (ww18, 2026-10-29: "dropped 1929" read as a problem). Only growth since our first
        // block counts as droppedSession.
        const d3 = T.createDrainer({ session, wire: Wire, now: () => 42, onRecords: () => true });
        hdrDropped = 1929;
        push(1);
        await d3.drainOnce();
        check('lifetime counter kept verbatim', d3.stats.dropped, 1929);
        check('nothing evicted since our first block', d3.stats.droppedSession, 0);
        hdrDropped = 1931;
        push(1);
        await d3.drainOnce();
        check('growth since the first block is the session loss', d3.stats.droppedSession, 2);
        d3.reset();
        check(
            'reset forgets the eviction baseline',
            [d3.stats.droppedBase, d3.stats.droppedSession],
            [null, 0]
        );
    }

    console.log('\n=== poller: single-flight, gated ===');
    {
        let gate = { ok: false, reason: 'no run' };
        let drains = 0;
        const drainer = {
            drainOnce: async () => {
                drains++;
                await new Promise((r) => setTimeout(r, 5));
                return [];
            },
            stats: { errors: 0 }
        };
        const states = [];
        const p = T.createPoller({
            drainer,
            canPoll: () => gate,
            onState: (s, r) => states.push(s + (r ? ':' + r : ''))
        });
        await p.tick();
        check('gated tick does not drain', drains, 0);
        check('paused with reason', states[states.length - 1], 'paused:no run');
        gate = { ok: true };
        const a = p.tick();
        const b = p.tick(); // overlapping → skipped
        await Promise.all([a, b]);
        check('single-flight: one drain for two overlapping ticks', drains, 1);
        check('skipped counted', p.counts.skipped, 1);
        check('state polling', p.state, 'polling');
    }

    console.log('\n=== poller: stop() must not invoke clearInterval as a method (browser) ===');
    {
        const d = T.createDrainer({ session: { send: async () => new Uint8Array(0) }, wire: Wire });
        const p = T.createPoller({ drainer: d, canPoll: () => ({ ok: true }) });
        const strictClear = function (h) {
            if (this !== undefined && this !== globalThis)
                throw new TypeError('Illegal invocation');
            clearInterval(h);
        };
        p.start(1000, setInterval, strictClear);
        let threw = null;
        try {
            p.stop();
        } catch (e) {
            threw = e && e.message;
        }
        check('stop() with a this-sensitive clearInterval does not throw', threw, null);
        check('poller stopped', p.state, 'stopped');
    }
    console.log('\n=== STATE kinds 16-19: panel reply, analog-in sample, loop config ===');
    {
        check(
            'STATE_KINDS 16..19',
            [16, 17, 18, 19].map((k) => T.STATE_KINDS[k]),
            ['panel_reply', 'panel_reply_raw', 'ain_sample', 'loop_config']
        );
        check('stream schema lists ain_sample', T.STREAM_SCHEMA.cs.kinds[18], 'ain_sample');
        const b = T.parseBlock(
            block({ tNowUs: 9_050_000, firstSeq: 200 }, [
                stateRec(200, 9_000_000, 19, 1, 0xffe7), // loop input 1, gain -25
                frameRec(201, 9_010_000, 3, 7, 900, 700),
                // The log interval STARTED 2 ms before the frame record ahead of it.
                stateRec(202, 9_008_000, 18, 0x81, 0xec78), // Analog In 1, calibrated, -5000 mV
                stateRec(203, 9_008_000, 18, 0x42, 10000), // Analog In 2, clipped, not calibrated
                stateRec(204, 9_020_000, 16, 37, 0x2005), // class 2, 5 bad replies
                stateRec(205, 9_020_001, 17, 0xa5, 0x1234)
            ]),
            Wire
        );
        check('nothing malformed', b.malformed, 0);
        const r = b.records;
        check('loop_config', [r[0].stateName, r[0].loopInput, r[0].gain], ['loop_config', 1, -25]);
        check(
            'ain_sample channel 1',
            [r[2].stateName, r[2].channel, r[2].calibrated, r[2].clipped, r[2].mv],
            ['ain_sample', 1, true, false, -5000]
        );
        check(
            'ain_sample channel 2 clipped',
            [r[3].channel, r[3].calibrated, r[3].clipped, r[3].mv],
            [2, false, true, 10000]
        );
        check(
            'panel_reply: panel, class, count, raw arg kept',
            [r[4].stateName, r[4].panel, r[4].replyClass, r[4].replyCount, r[4].arg],
            ['panel_reply', 37, 2, 5, 0x2005]
        );
        check('panel_reply_raw', [r[5].code, r[5].arg], [0xa5, 0x1234]);
        check(
            'isBackdated: ain_sample and dio_edge only',
            [T.isBackdated(r[2]), T.isBackdated(r[0]), T.isBackdated(r[1]), T.isBackdated(null)],
            [true, false, false, false]
        );
        check('isBackdated(dio_edge)', T.isBackdated({ kind: 'state', stateKind: 15 }), true);
    }

    console.log('\n=== dio_edge (STATE kind 15): Digital IO 3/4 input edges ===');
    {
        check('STATE_KINDS[15]', T.STATE_KINDS[15], 'dio_edge');
        check('stream schema lists the kind', T.STREAM_SCHEMA.cs.kinds[15], 'dio_edge');
        const b = T.parseBlock(
            block({ tNowUs: 5_050_000, firstSeq: 100 }, [
                frameRec(100, 5_000_000, 3, 7, 900, 700),
                // The edge happened 40 µs BEFORE the frame record ahead of it in the ring.
                stateRec(101, 4_999_960, 15, 0x83, 41), // port 3, level 1 (rising), 41st edge
                stateRec(102, 5_000_460, 15, 0x03, 42), // port 3, level 0 (falling)
                stateRec(103, 5_000_500, 15, 0x84, 0xffff), // port 4 rising, count at the u16 top
                stateRec(104, 5_010_000, 15, 0x40, 2) // overflow marker, 2nd episode
            ]),
            Wire
        );
        check('nothing malformed', b.malformed, 0);
        const r = b.records;
        check(
            'port 3 rising',
            [r[1].stateName, r[1].port, r[1].level, r[1].edge, r[1].edgeCount, r[1].overflow],
            ['dio_edge', 3, 1, 'rising', 41, false]
        );
        check(
            'port 3 falling',
            [r[2].port, r[2].level, r[2].edge, r[2].edgeCount],
            [3, 0, 'falling', 42]
        );
        check('port 4 rising, count 65535', [r[3].port, r[3].level, r[3].edgeCount], [4, 1, 65535]);
        check(
            'overflow marker: episodes in arg, no port or level',
            [r[4].overflow, r[4].overflowEpisodes, r[4].port, r[4].level],
            [true, 2, undefined, undefined]
        );
        check('t_us is the edge time (may precede the previous record)', r[1].tUs, 4_999_960);

        const ev = T.dioEdges(b);
        check('dioEdges: four events, the frame record is not one', ev.length, 4);
        check('dioEdges: edge event shape', ev[0], {
            seq: 101,
            boot: 0,
            tUs: 4_999_960,
            port: 3,
            level: 1,
            edge: 'rising',
            edgeCount: 41,
            lagUs: 50_040
        });
        check('dioEdges: marker shape', ev[3], {
            seq: 104,
            boot: 0,
            tUs: 5_010_000,
            overflow: true,
            overflowEpisodes: 2,
            lagUs: 40_000
        });
        check('pulse width from two edge times (µs)', ev[1].tUs - ev[0].tUs, 500);
        check('dioEdges(null) → []', T.dioEdges(null), []);

        // Logged like every other state record: a `cs` row with the EDGE's t_us.
        const rows = T.toRows(b, 1_800_000_000_000);
        check('cs row for an edge', rows[1], [
            'cs',
            1_800_000_000_000,
            4_999_960,
            101,
            15,
            0x83,
            41
        ]);
        check('cs row for the marker', rows[4], [
            'cs',
            1_800_000_000_000,
            5_010_000,
            104,
            15,
            0x40,
            2
        ]);

        // lagUs survives the u32 clock wrap between the edge and the reply.
        const w = T.parseBlock(
            block({ tNowUs: 20_000, firstSeq: 1 }, [stateRec(1, 0xffffffff - 9_999, 15, 0x83, 1)]),
            Wire
        );
        check('lagUs across the u32 wrap', T.dioEdges(w)[0].lagUs, 30_000);
    }

    console.log('\n=== poll interval: presets, default, timer ===');
    {
        check('presets', T.POLL_PRESETS_MS, [10, 25, 50, 100, 500]);
        check('default', T.DEFAULT_POLL_MS, 50);
        check(
            'normalizePollMs: presets pass (numbers and stored strings)',
            [10, '25', 50, '100', 500].map(T.normalizePollMs),
            [10, 25, 50, 100, 500]
        );
        check(
            'normalizePollMs: anything else → the default',
            [null, undefined, '', 'abc', 0, 20, 1000, '50ms', -10, 10.5].map(T.normalizePollMs),
            new Array(10).fill(50)
        );
        const drainer = { drainOnce: async () => [], stats: { errors: 0 } };
        // (a) page setInterval path: the requested interval reaches the timer.
        let asked = null;
        const p = T.createPoller({ drainer, canPoll: () => ({ ok: true }) });
        p.start(
            25,
            (fn, ms) => {
                asked = ms;
                return 1;
            },
            () => {}
        );
        check(
            'start(25) arms a 25 ms interval',
            [asked, p.intervalMs, p.timerKind],
            [25, 25, 'interval']
        );
        p.stop();
        check('stopped → intervalMs 0', p.intervalMs, 0);
        p.start(
            undefined,
            (fn, ms) => {
                asked = ms;
                return 1;
            },
            () => {}
        );
        check('start() without a value uses the default', asked, 50);
        p.stop();

        // (b) chained throttle-proof timer (the runner's Worker timer shape).
        const pending = new Map();
        let nextId = 1;
        const cleared = [];
        const timer = {
            kind: 'worker',
            set(ms, cb) {
                const id = nextId++;
                pending.set(id, { ms, cb });
                return id;
            },
            clear(id) {
                cleared.push(id);
                pending.delete(id);
            }
        };
        const fire = () => {
            const [id, t] = pending.entries().next().value;
            pending.delete(id);
            t.cb();
        };
        let drains = 0;
        const q = T.createPoller({
            drainer: {
                drainOnce: async () => {
                    drains++;
                    return [];
                },
                stats: { errors: 0 }
            },
            canPoll: () => ({ ok: true }),
            timer
        });
        q.start(10);
        check(
            'chain: one wait armed at the interval',
            [pending.size, [...pending.values()][0].ms],
            [1, 10]
        );
        check('chain: timer kind reported', q.timerKind, 'worker');
        fire();
        await new Promise((r) => setTimeout(r, 0));
        check('chain: a fire drains once and re-arms', [drains, pending.size], [1, 1]);
        fire();
        await new Promise((r) => setTimeout(r, 0));
        check('chain: keeps going', [drains, pending.size], [2, 1]);
        q.start(100); // change the interval while running
        check(
            'chain: restart clears the old wait and arms the new interval',
            [cleared.length, pending.size, [...pending.values()][0].ms, q.intervalMs],
            [1, 1, 100, 100]
        );
        const stale = [...pending.values()][0];
        q.stop();
        check('chain: stop clears the wait', [pending.size, q.state], [0, 'stopped']);
        stale.cb(); // a wait that fires after stop() must not drain or re-arm
        await new Promise((r) => setTimeout(r, 0));
        check('chain: a late fire after stop() does nothing', [drains, pending.size], [2, 0]);
    }

    console.log('\n=== Summary ===');
    console.log(`${totalChecks - failures} / ${totalChecks} checks passed`);
    process.exit(failures === 0 ? 0 : 1);
})().catch((e) => {
    console.error('test crashed:', e);
    process.exit(1);
});
