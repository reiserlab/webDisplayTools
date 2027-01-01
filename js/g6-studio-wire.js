/**
 * g6-studio-wire.js: encoders and decoders for the controller commands that G6 Studio
 * (g6_studio.html) uses and js/arena-wire-g6.js does not have.
 *
 * Authority for every layout in this file:
 *   - controller-modes-range-contract-2026-12-21.md (firmware session, shared notes):
 *     brightness range (feature bit 14), operating mode 0x1D / 0x1E, metronome counters
 *     0x94 / 0x95 and the 1 kHz samples 0x97 (feature bit 15), power input (feature bit 16).
 *   - firmware src/commands.h, src/PanelIdentity.h, src/PowerInput.cpp: panel identity
 *     0xDE and 0xD0 action 2 (feature bit 11), panel window tables 0xDC / 0xDD (feature
 *     bit 10), power input status 0x9B.
 *   - panel firmware panel/src/bank_store_logic.h: the three pages of panel command 0x06.
 *
 * RULE: a page sends a command of this file only when its feature bit is set
 * (hasFeature). Firmware without the command draws an error glyph on the arena.
 *
 * All multi-byte values are little-endian. A request is [len, opcode, args...]; a reply
 * frame is [len, status, echo, payload...]. Every decoder takes a reply frame, or a
 * response object of ArenaWireG6.decodeResponse, and returns null for a reply that is
 * refused, short or of an unknown version.
 *
 * Classic dual-export (window.G6StudioWire + CommonJS). No DOM, no I/O.
 */
(function (root) {
    'use strict';

    const OPCODES = {
        SET_OPERATING_MODE: 0x1d,
        GET_OPERATING_MODE: 0x1e,
        SET_METRONOME: 0x94,
        GET_METRONOME: 0x95,
        GET_ANALOG_SAMPLES: 0x97,
        GET_POWER_INPUT: 0x9b,
        GET_LINK_COUNTERS: 0x9c,
        PANEL_INVENTORY_SCAN: 0xd0,
        GET_PANEL_BANK_WINDOWS: 0xdc,
        SET_PANEL_BANK_WINDOWS: 0xdd,
        GET_PANEL_IDENTITY: 0xde,
        ALL_ON: 0xff
    };

    // Bits of the 0xC2 feature list that this page gates on. Bits are never reused.
    const FEATURE = {
        PANEL_INVENTORY: 0,
        QWIIC: 1,
        PANEL_REPLY_CHECK: 3,
        PANEL_TAIL: 8,
        DIO34_PWM: 9,
        PANEL_WINDOWS: 10,
        PANEL_IDENTITY: 11,
        PATTERN_BLOCK_READ: 13,
        RANGE: 14,
        MODES: 15,
        POWER_INPUT: 16,
        // The controller plays a pattern with more panel rows than it drives (contract section 10).
        LARGER_PATTERN: 17,
        // Contract section 11. This page NAMES the two bits and sends neither command:
        // LED scan 0xDB / 0xDA (any other command ends a running scan, 0xC2 included) and
        // the raw panel message 0xD7 (it can write a panel's stored tables).
        LED_SCAN: 18,
        PANEL_RAW: 19,
        // "G6 controller link: wire format, version 2" (js/g6-studio-frame.js). A controller
        // that answers this page at all speaks it: the bit is shown, not asked for. The name
        // is the firmware's (feature_bit_framed_link), as in the library and the bring-up.
        FRAMED_LINK: 20
    };

    // `info` is ArenaWireG6.decodeControllerInfo(); a reply without the list has no feature.
    function hasFeature(info, bit) {
        if (!info || typeof info.featureBits !== 'number') return false;
        if (!Number.isInteger(bit) || bit < 0 || bit > 31) return false;
        return ((info.featureBits >>> bit) & 1) === 1;
    }

    // ───────────────────────── small helpers ─────────────────────────

    function asResponse(resp) {
        if (!resp) return null;
        if (resp.payload !== undefined && resp.status !== undefined) return resp;
        const buf = resp instanceof Uint8Array ? resp : Uint8Array.from(resp);
        if (buf.length < 3 || buf[0] < 2 || buf.length < 1 + buf[0]) return null;
        return {
            length: buf[0],
            status: buf[1],
            echoCmd: buf[2],
            payload: buf.slice(3, 1 + buf[0]),
            ok: buf[1] === 0
        };
    }

    function okPayload(resp, minBytes) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < minBytes) return null;
        return r.payload;
    }

    function u16(p, at) {
        return p[at] | (p[at + 1] << 8);
    }
    function i16(p, at) {
        const v = u16(p, at);
        return v >= 0x8000 ? v - 0x10000 : v;
    }
    function u32(p, at) {
        return (p[at] | (p[at + 1] << 8) | (p[at + 2] << 16) | (p[at + 3] << 24)) >>> 0;
    }
    function intIn(value, lo, hi, name) {
        if (!Number.isInteger(value) || value < lo || value > hi) {
            throw new RangeError(
                name + ' must be an integer ' + lo + ' to ' + hi + ', got ' + value
            );
        }
        return value;
    }
    function hex(bytes) {
        let s = '';
        for (let i = 0; i < bytes.length; i++) s += bytes[i].toString(16).padStart(2, '0');
        return s.toUpperCase();
    }

    // The ASCII reason of a refused reply (status != 0), or '' when there is none.
    function refusalText(resp) {
        const r = asResponse(resp);
        if (!r || r.ok) return '';
        let s = '';
        for (let i = 0; i < r.payload.length; i++) {
            const c = r.payload[i];
            if (c >= 0x20 && c < 0x7f) s += String.fromCharCode(c);
        }
        return s;
    }

    // ───────────────────────── brightness range (bit 14) ─────────────────────────

    // 0 = full, each step halves the light. The controller reports its own largest
    // range in the 0x1E record (rangeMax); this is the value of the contract.
    const RANGE_MAX = 6;

    function isRange(value, max) {
        const top = Number.isInteger(max) ? max : RANGE_MAX;
        return Number.isInteger(value) && value >= 0 && value <= top;
    }

    // Light relative to range 0.
    function rangeLight(range) {
        intIn(range, 0, RANGE_MAX, 'range');
        return 1 / (1 << range);
    }

    function rangeLabel(range) {
        intIn(range, 0, RANGE_MAX, 'range');
        return range === 0 ? 'full' : '1/' + (1 << range);
    }

    // TRIAL_PARAMS param[11]: 0 = the byte stored in the pattern, 1 to 7 = range 0 to 6.
    // `range` null or undefined = the stored byte.
    function trialRangeParam(range) {
        if (range === null || range === undefined) return 0;
        return intIn(range, 0, RANGE_MAX, 'range') + 1;
    }

    // [02 FF range]: set the all-on range and show all-on in the selected mode.
    function encodeAllOnRange(range) {
        return Uint8Array.from([0x02, OPCODES.ALL_ON, intIn(range, 0, RANGE_MAX, 'range')]);
    }

    // GET_PATTERN_INFO 0x88 with bit 14: a 13th byte of flags. bit 0 = the stored byte
    // is above the largest range: an old file that stores a duty.
    function decodePatternInfoFlags(resp) {
        const p = okPayload(resp, 12);
        if (!p) return null;
        const flags = p.length >= 13 ? p[12] : null;
        return {
            storedByte: p[11],
            flags,
            oldFile: flags === null ? p[11] > RANGE_MAX : !!(flags & 0x01)
        };
    }

    // ───────────────────────── operating mode (bit 15) ─────────────────────────

    const MODE_CUSTOM = 0xff;
    const PANEL_DISPLAY_NAMES = ['one-shot', 'persistent', 'triggered', 'gated'];
    // The table of the contract, section 5: two modes (Michael, 2026-12-21). The
    // brightness range is the one way to dim. THE mode values live here only; they
    // belong to version 2 of the 0x1E record (in version 1, value 1 was another mode).
    const OPERATING_MODE_VERSION = 2;
    const MODES = [
        {
            value: 0,
            key: 'standard',
            label: 'Standard',
            panelDisplay: 0,
            refreshHz: 400,
            darkOnError: false
        },
        {
            value: 1,
            key: '2p_imaging',
            label: '2P imaging',
            panelDisplay: 2,
            refreshHz: 400,
            darkOnError: true
        }
    ];
    // In 2P imaging (panels triggered) ranges above this are dimmer but not exact halvings.
    const RANGE_MAX_EXACT_2P = 4;

    function modeByValue(value) {
        for (const m of MODES) if (m.value === value) return m;
        return null;
    }

    function modeLabel(value) {
        if (value === MODE_CUSTOM) return 'custom';
        const m = modeByValue(value);
        return m ? m.label : 'unknown (' + value + ')';
    }

    function encodeSetOperatingMode(mode) {
        if (!modeByValue(mode)) throw new RangeError('mode must be one of the table, got ' + mode);
        return Uint8Array.from([0x02, OPCODES.SET_OPERATING_MODE, mode]);
    }

    function encodeGetOperatingMode() {
        return Uint8Array.from([0x01, OPCODES.GET_OPERATING_MODE]);
    }

    const OPERATING_MODE_BYTES = 16;

    /**
     * Is a mode record what this page's table says? The contract asks for this check
     * before a display starts: firmware with another table would otherwise run another
     * mode under the same value.
     * @param {object|null} rec    decodeOperatingMode() result
     * @param {number} [wanted]    the value just requested with 0x1D
     * @returns {string} '' = no problem, else the reason
     */
    function modeProblem(rec, wanted) {
        if (!rec) return 'the controller did not report its mode';
        if (!rec.versionKnown) {
            return (
                'the mode record of this firmware is version ' +
                rec.version +
                '; this page knows version ' +
                OPERATING_MODE_VERSION
            );
        }
        if (wanted !== undefined && rec.mode !== wanted) {
            return (
                'the controller reports ' + rec.label + ' after a request for ' + modeLabel(wanted)
            );
        }
        if (rec.custom) return '';
        const m = modeByValue(rec.mode);
        if (!m)
            return 'the controller reports mode ' + rec.mode + ', which this page does not know';
        const diff = [];
        if (rec.panelDisplay !== m.panelDisplay) {
            diff.push(
                'panel display mode ' +
                    rec.panelDisplayName +
                    ' (expected ' +
                    PANEL_DISPLAY_NAMES[m.panelDisplay] +
                    ')'
            );
        }
        if (rec.refreshHz !== m.refreshHz) {
            diff.push(rec.refreshHz + ' frames per second (expected ' + m.refreshHz + ')');
        }
        if (rec.darkOnError !== m.darkOnError) {
            diff.push(
                'dark on error ' +
                    (rec.darkOnError ? 'on' : 'off') +
                    ' (expected ' +
                    (m.darkOnError ? 'on' : 'off') +
                    ')'
            );
        }
        if (!diff.length) return '';
        return (
            "the controller's " +
            m.label +
            " is not this page's " +
            m.label +
            ': ' +
            diff.join(', ')
        );
    }

    // Board id, byte 15 of the 0x1E record: the board the firmware was BUILT for (it comes
    // from the build flags, not from the hardware). 0 = not reported. A number is never
    // reused; a value this table does not know is shown as its number.
    const BOARDS = {
        1: '10-10 v1.1.7',
        2: '10-10 v2',
        3: '10-14',
        4: '12-18',
        5: 'G6_2x10 (10-10 board)'
    };
    // → the board's name, 'board N' for a number this page does not know, null for 0.
    function boardName(id) {
        if (!Number.isInteger(id) || id <= 0) return null;
        return BOARDS[id] || 'board ' + id;
    }

    // The firmware build, from 2026-12-30 one per board (firmware commit 1fc197b). The
    // controller does not send the name: it follows from the board id and from feature
    // bits 18 and 19, which only these builds set. → the name, or null when the reply does
    // not say (older firmware, and the 10-10 v1 build, which sets neither bit).
    function buildName(boardId, info) {
        const scan = hasFeature(info, FEATURE.LED_SCAN);
        const raw = hasFeature(info, FEATURE.PANEL_RAW);
        if (boardId === 2 && scan && raw) return 'arena-10-10-v2';
        if (boardId === 3 && raw && !scan) return 'arena-10-14';
        return null;
    }

    // Reply of 0x1E, and of an accepted 0x1D.
    function decodeOperatingMode(resp) {
        const p = okPayload(resp, OPERATING_MODE_BYTES);
        // Versions 1 and 2 have the same layout. The mode VALUES mean something else in
        // version 1 (the four-mode table), so they get no name there: `versionKnown`.
        if (!p || (p[0] !== 1 && p[0] !== OPERATING_MODE_VERSION)) return null;
        const known = p[0] === OPERATING_MODE_VERSION;
        const mode = p[1];
        const name = (v) =>
            known || v === MODE_CUSTOM ? modeLabel(v) : 'mode ' + v + ' of record version ' + p[0];
        return {
            version: p[0],
            versionKnown: known,
            mode,
            custom: mode === MODE_CUSTOM,
            label: name(mode),
            selected: p[2],
            selectedLabel: name(p[2]),
            panelDisplay: p[3],
            panelDisplayName: PANEL_DISPLAY_NAMES[p[3]] || 'unknown',
            refreshHz: u16(p, 4),
            tickSource: p[6],
            running: !!(p[7] & 0x01),
            darkOnError: !!(p[7] & 0x02),
            metronomeHz: u16(p, 8),
            ticksPerFrame: u16(p, 10),
            pairsPerFrame: p[12],
            allOnRange: p[13],
            rangeMax: p[14],
            boardId: p[15],
            boardName: boardName(p[15])
        };
    }

    // ───────────────────────── metronome counters (bit 15) ─────────────────────────

    function encodeGetMetronome() {
        return Uint8Array.from([0x01, OPCODES.GET_METRONOME]);
    }

    // flags bit 0 = clear the counters. Replies with the record.
    function encodeClearMetronome() {
        return Uint8Array.from([0x02, OPCODES.SET_METRONOME, 0x01]);
    }

    const METRONOME_BYTES = 52;

    function decodeMetronome(resp) {
        const p = okPayload(resp, METRONOME_BYTES);
        if (!p || p[0] !== 1) return null;
        return {
            version: p[0],
            sending: !!(p[1] & 0x01),
            supplySampled: !!(p[1] & 0x02),
            analogPaused: !!(p[1] & 0x04),
            metronomeHz: u16(p, 2),
            ticksPerFrame: u16(p, 4),
            pairsPerFrame: p[6],
            // Ticks the timer made and the interrupt never served (255 = 255 or more). Must be 0.
            lostTicks: p[7],
            ticks: u32(p, 8),
            frames: u32(p, 12),
            lateSlots: u32(p, 16),
            skippedSlots: u32(p, 20),
            skippedFrames: u32(p, 24),
            conversions: u32(p, 28),
            conversionsSkipped: u32(p, 32),
            conversionsMissed: u32(p, 36),
            samples: u32(p, 40),
            samplesHeld: u32(p, 44),
            tickIsrMaxUs: u16(p, 48),
            frameSendUs: u16(p, 50)
        };
    }

    // ───────────────────────── 1 kHz samples (bit 15) ─────────────────────────

    const SAMPLES_LATEST = 0xffffffff;
    const SAMPLES_MAX = 26; // samples in one reply
    const SAMPLE_BYTES = 7;
    const SAMPLE_STORE = 4096; // the controller holds this many (about 4 s)

    // `first`: number of the first sample wanted; SAMPLES_LATEST = the latest `max`.
    function encodeGetAnalogSamples(first, max) {
        const f = first === undefined || first === null ? SAMPLES_LATEST : first;
        if (!Number.isInteger(f) || f < 0 || f > 0xffffffff) {
            throw new RangeError('first must be a sample number (uint32), got ' + first);
        }
        const n =
            max === undefined || max === null ? SAMPLES_MAX : intIn(max, 1, SAMPLES_MAX, 'max');
        return Uint8Array.from([
            0x06,
            OPCODES.GET_ANALOG_SAMPLES,
            f & 0xff,
            (f >>> 8) & 0xff,
            (f >>> 16) & 0xff,
            (f >>> 24) & 0xff,
            n
        ]);
    }

    function decodeAnalogSamples(resp) {
        const p = okPayload(resp, 11);
        if (!p || p[0] !== 1) return null;
        const count = p[10];
        if (p.length < 11 + count * SAMPLE_BYTES) return null;
        const samples = [];
        for (let i = 0; i < count; i++) {
            const at = 11 + i * SAMPLE_BYTES;
            const f = p[at + 6];
            samples.push({
                ai1Mv: i16(p, at),
                ai2Mv: i16(p, at + 2),
                supplyMa: u16(p, at + 4),
                ai1Held: !!(f & 0x01),
                ai2Held: !!(f & 0x02),
                supplyHeld: !!(f & 0x04),
                ai1AtEnd: !!(f & 0x08),
                ai2AtEnd: !!(f & 0x10)
            });
        }
        return {
            version: p[0],
            ai1Calibrated: !!(p[1] & 0x01),
            ai2Calibrated: !!(p[1] & 0x02),
            supplyPresent: !!(p[1] & 0x04),
            next: u32(p, 2),
            first: u32(p, 6),
            count,
            samples
        };
    }

    // ───────────────────────── Analog In calibration record (0xA7) ─────────────────────────

    // Flags (byte 3) bit 6: the Analog In 2 points were taken on the other converter. They
    // stay in force, and the calibration of Analog In 2 should be repeated (firmware
    // ca55d94). Only this record has the mark: 0xA4 and 0x97 show the input as calibrated.
    const CAL_AI2_OTHER_CONVERTER = 0x40;
    // `cal` is ArenaWireG6.decodeAnalogCal(); null = not read.
    function ai2CalRepeat(cal) {
        return !!(cal && typeof cal.flags === 'number' && cal.flags & CAL_AI2_OTHER_CONVERTER);
    }

    // ───────────────────────── power input (bit 16) ─────────────────────────

    const PD_STATE_NAMES = [
        'USB-C default power',
        'waiting for the source',
        'requested',
        'accepted',
        'contract',
        'no answer from the source',
        'rejected by the source',
        'bus error'
    ];

    function encodeGetPowerInput() {
        return Uint8Array.from([0x01, OPCODES.GET_POWER_INPUT]);
    }

    const POWER_INPUT_BYTES = 24;

    function decodePowerInput(resp) {
        const p = okPayload(resp, POWER_INPUT_BYTES);
        if (!p || p[0] !== 1) return null;
        const flags = p[1];
        const pdoCount = Math.min(p[15], Math.floor((p.length - POWER_INPUT_BYTES) / 4));
        const sources = [];
        for (let i = 0; i < pdoCount; i++) sources.push(u32(p, POWER_INPUT_BYTES + 4 * i));
        return {
            version: p[0],
            flags,
            chip: !!(flags & 0x01),
            powerGood: !!(flags & 0x02),
            currentFresh: !!(flags & 0x04),
            vbusOk: !!(flags & 0x08),
            contract: !!(flags & 0x10),
            pdOn: !!(flags & 0x20),
            pdState: p[2],
            pdStateName: PD_STATE_NAMES[p[2]] || 'unknown',
            supplyMa: u16(p, 8), // nominal conversion of the eFuse current monitor: not calibrated
            contractMv: u16(p, 10),
            contractMa: u16(p, 12),
            hardResets: p[19],
            powerGoodDrops: p[22],
            sources
        };
    }

    // ───────────────────────── link counters (bit 20) ─────────────────────────

    // [01 9C]: what the controller counted on its side of the link since its restart
    // (wire format version 2, section 8). No arguments, changes nothing.
    function encodeGetLinkCounters() {
        return Uint8Array.from([0x01, OPCODES.GET_LINK_COUNTERS]);
    }

    const LINK_COUNTERS_VERSION = 2;
    const LINK_COUNTERS_BYTES = 29; // version u8, then seven u32

    /**
     * 0x9C reply -> the seven counts, or null for a reply this page cannot read.
     *   run            commands the controller ran (a refusal by the command itself counts)
     *   badFrames      frames with a wrong check sum, length or escape
     *   unfinished     frames ended by the next start marker
     *   refused        commands refused before they ran (number 0, too long, busy)
     *   bytesDropped   bytes received that were not part of a good frame
     *   replies        replies sent whole
     *   repliesDropped replies dropped because USB did not take them
     */
    function decodeLinkCounters(resp) {
        const p = okPayload(resp, LINK_COUNTERS_BYTES);
        if (!p || p[0] !== LINK_COUNTERS_VERSION || p.length !== LINK_COUNTERS_BYTES) return null;
        return {
            version: p[0],
            run: u32(p, 1),
            badFrames: u32(p, 5),
            unfinished: u32(p, 9),
            refused: u32(p, 13),
            bytesDropped: u32(p, 17),
            replies: u32(p, 21),
            repliesDropped: u32(p, 25)
        };
    }

    // ───────────────────────── panel presence (bit 0) ─────────────────────────

    // The check of which panels answer, [02 D0 00], is the shared encoder's
    // Wire.encodePanelInventoryScan(0): the controller checks again which panels answer,
    // then replies with the first page of its panel list (0xD1 form). Display stopped; the
    // controller turns its outputs off first. The page asks it of firmware without the
    // identity read (bit 11), whose [02 D0 02] does the same check before it reads the
    // panels. Neither takes check sums of the panel firmware (only action 1 does).

    // ───────────────────────── panel identity (bit 11) ─────────────────────────

    // [02 D0 02]: rescan presence, then read every panel's three pages. Display stopped.
    // Panel firmware without the query shows its PE04 glyph. Replies with 0xD1 page 0.
    function encodeStartIdentitySweep() {
        return Uint8Array.from([0x02, OPCODES.PANEL_INVENTORY_SCAN, 0x02]);
    }

    // [01 DE] summary, [02 DE panel] one panel (1-based). No panel traffic.
    function encodeGetPanelIdentity(panel) {
        if (panel === undefined || panel === null) {
            return Uint8Array.from([0x01, OPCODES.GET_PANEL_IDENTITY]);
        }
        return Uint8Array.from([0x02, OPCODES.GET_PANEL_IDENTITY, intIn(panel, 1, 255, 'panel')]);
    }

    function decodeIdentitySummary(resp) {
        const p = okPayload(resp, 10);
        if (!p || p[0] !== 1) return null;
        return {
            version: p[0],
            completed: !!(p[1] & 0x01),
            running: !!(p[1] & 0x02),
            panelCount: p[2],
            panelsRead: p[3],
            sweepId: p[4],
            panelInProgress: p[5],
            ageMs: u32(p, 6)
        };
    }

    function windowsAt(p, at) {
        return [u16(p, at), u16(p, at + 2), u16(p, at + 4), u16(p, at + 6)];
    }

    // Page 0 of panel command 0x06 (format 1): scan mode and the standard table.
    function decodePageScan(page) {
        if (!page || page.length < 20 || page[0] !== 1) return null;
        const flags = page[1];
        const hasStored = !!(flags & 0x02) && page[11] !== 0xff;
        return {
            flags,
            applied: !!(flags & 0x01),
            activeEqualsStored: !!(flags & 0x04),
            activeIsBuildDefault: !!(flags & 0x08),
            storeFailed: !!(flags & 0x10),
            activeMode: page[2],
            activeWindows: windowsAt(page, 3),
            storedMode: hasStored ? page[11] : null,
            storedWindows: hasStored ? windowsAt(page, 12) : null
        };
    }

    // Page 1 (format 2): the Triggered table. Offsets 2 and 11 hold the trigger edge
    // flags (bit 0 = rising); 11 is 0xFF when no table is stored.
    function decodePageTrig(page) {
        if (!page || page.length < 20 || page[0] !== 2) return null;
        const flags = page[1];
        const hasStored = !!(flags & 0x02) && page[11] !== 0xff;
        return {
            flags,
            applied: !!(flags & 0x01),
            tableSet: !(flags & 0x08),
            activeEqualsStored: !!(flags & 0x04),
            storeFailed: !!(flags & 0x10),
            risingEdge: !!(page[2] & 0x01),
            windows: windowsAt(page, 3),
            storedRisingEdge: hasStored ? !!(page[11] & 0x01) : null,
            storedWindows: hasStored ? windowsAt(page, 12) : null
        };
    }

    // Page 2 (format 3): chip id, panel label, configuration checksum.
    function decodePageId(page) {
        if (!page || page.length < 20 || page[0] !== 3) return null;
        const flags = page[1];
        const hasLabel = !!(flags & 0x02);
        const days = u16(page, 16);
        let dateIso = null;
        if (hasLabel && days > 0) {
            dateIso = new Date(Date.UTC(2000, 0, 1) + days * 86400000).toISOString().slice(0, 10);
        }
        return {
            flags,
            chipId: hex(page.slice(2, 10)),
            hasLabel,
            type: hasLabel ? u16(page, 10) : null,
            serial: hasLabel ? u32(page, 12) : null,
            dateIso,
            checksum: u16(page, 18),
            checksumHex: u16(page, 18).toString(16).padStart(4, '0').toUpperCase()
        };
    }

    const IDENTITY_RECORD_BYTES = 62;

    // [02 DE panel]: [state, sweep id, page 0, page 1, page 2 (20 B each)].
    function decodePanelIdentity(resp) {
        const p = okPayload(resp, IDENTITY_RECORD_BYTES);
        if (!p) return null;
        const state = p[0];
        return {
            state,
            asked: !!(state & 0x08),
            wrongFormat: !!(state & 0x10),
            panelStatus: !!(state & 0x20),
            stale: !!(state & 0x40),
            sweepId: p[1],
            scan: state & 0x01 ? decodePageScan(p.slice(2, 22)) : null,
            trig: state & 0x02 ? decodePageTrig(p.slice(22, 42)) : null,
            id: state & 0x04 ? decodePageId(p.slice(42, 62)) : null
        };
    }

    // ───────────────────────── panel window tables (bit 10) ─────────────────────────

    const WINDOW_MAX_NS = 45000; // one window
    const WINDOW_SUM_MAX_NS = 48000; // the four together
    const WINDOW_BANKS = ['violet', 'blue', 'green', 'yellow-orange'];

    // null when the table is valid, else the reason in plain words.
    function windowsProblem(windows) {
        if (!Array.isArray(windows) || windows.length !== 4) return 'Four on-times are needed.';
        let sum = 0;
        for (let i = 0; i < 4; i++) {
            const w = windows[i];
            if (!Number.isInteger(w) || w < 0)
                return 'Each on-time is a whole number of ns, 0 or more.';
            if (w > WINDOW_MAX_NS) return 'One on-time is at most ' + WINDOW_MAX_NS + ' ns.';
            sum += w;
        }
        if (sum > WINDOW_SUM_MAX_NS) {
            return (
                'The four on-times together are at most ' +
                WINDOW_SUM_MAX_NS +
                ' ns (now ' +
                sum +
                ').'
            );
        }
        return null;
    }

    // [02 DC panel]: one panel's standard table, read from the panel. Display stopped.
    function encodeGetPanelWindows(panel) {
        return Uint8Array.from([
            0x02,
            OPCODES.GET_PANEL_BANK_WINDOWS,
            intIn(panel, 1, 255, 'panel')
        ]);
    }

    // Reply: [panel status, 20 bytes of page 0].
    function decodePanelWindows(resp) {
        const p = okPayload(resp, 21);
        if (!p) return null;
        const scan = decodePageScan(p.slice(1, 21));
        if (!scan) return null;
        scan.panelStatus = p[0];
        return scan;
    }

    // A table read from a panel (decodePanelWindows) → {mode, windows} when a request can
    // set it again and it is what the panel shows with, else null: not read, a panel that
    // reports a status other than 0 (the controller counts that as a failed read-back), a
    // table the scan does not run yet, a mode other than 0 or 1, on-times over the limits.
    function revertibleTable(scan) {
        if (!scan || scan.panelStatus !== 0 || !scan.applied) return null;
        if (scan.activeMode !== 0 && scan.activeMode !== 1) return null;
        if (windowsProblem(scan.activeWindows)) return null;
        return { mode: scan.activeMode, windows: scan.activeWindows.slice() };
    }

    // [0D DD first last 00 mode 4 x u16]: apply a table to panels first..last for this
    // session only (action 0: nothing is stored on a panel). This page never sends
    // action 1 (store) or 2 (erase), so the encoder does not take an action.
    function encodeApplyPanelWindows(first, last, mode, windows) {
        intIn(first, 1, 255, 'first');
        intIn(last, first, 255, 'last');
        intIn(mode, 0, 1, 'mode');
        const why = windowsProblem(windows);
        if (why) throw new RangeError(why);
        const out = [0x0d, OPCODES.SET_PANEL_BANK_WINDOWS, first, last, 0x00, mode];
        for (const w of windows) out.push(w & 0xff, (w >> 8) & 0xff);
        return Uint8Array.from(out);
    }

    const SET_RESULT_TEXT = [
        'as requested',
        'no valid reply (absent, or panel firmware without the command)',
        'read back, but not as requested',
        'the panel reports a failed store',
        'the panel answered with an error',
        'table held, the scan does not run it yet'
    ];

    // Reply of 0xDD: [first, last, ok count, one result byte per panel].
    function decodeSetPanelWindows(resp) {
        const p = okPayload(resp, 3);
        if (!p) return null;
        const first = p[0];
        const last = p[1];
        const n = last - first + 1;
        // The reply is exactly its count and one result per panel, and the count is the
        // number of results 0: a reply that contradicts itself is not read.
        if (n < 1 || p.length !== 3 + n) return null;
        const panels = [];
        for (let i = 0; i < n; i++) {
            const code = p[3 + i];
            panels.push({
                panel: first + i,
                code,
                ok: code === 0,
                text: SET_RESULT_TEXT[code] || 'result ' + code
            });
        }
        if (panels.filter((x) => x.ok).length !== p[2]) return null;
        return { first, last, okCount: p[2], allOk: p[2] === n, panels };
    }

    // ───────────── a file on the card, read in blocks (0x8C, feature bit 13) ─────────────
    // Wire format version 2 (command-frame-spec-v2-2026-12-31.md): the request is
    // [index u16, offset u32, length u16]; the controller gives at most 4096 bytes. The
    // reply: file size u32, the request's offset u32, pattern-list generation u16 (it
    // changes when a file on the card is added, deleted, renamed or rewritten), the
    // request's index u16, then the bytes.
    //
    // This is G6 Studio's own reader (the shared session's reads 184 bytes a request and
    // decodes a reply with a one-byte length). It asks the link for STRUCTURED replies:
    // send(command, { structured: true }) → { status, opcode, payload }.
    //
    // BLOCK_BYTES is what a page asks for. With every byte of the reply escaped, the frame
    // of a 480-byte block is 999 bytes on the wire: under the 1 KB that the serial input
    // queue of Chrome on macOS holds (a longer reply can lose bytes there; the check sum
    // would catch it, and the read would fail).
    const BLOCK_READ = 0x8c;
    const BLOCK_HEADER = 12;
    const BLOCK_BYTES = 480;
    const BLOCK_BYTES_LIMIT = 4096; // the most the controller gives for one request
    const READ_CANCELLED = 'G6_READ_CANCELLED';

    // [09 8C index(2) offset(4) length(2)]: the command form with the 16-bit length of the
    // wire (js/g6-studio-frame.js writes it as it is).
    function encodeBlockRead(index, offset, length) {
        const n = length == null ? BLOCK_BYTES : length;
        for (const [v, name, max] of [
            [index, 'index', 0xffff],
            [offset, 'offset', 0xffffffff],
            [n, 'length', BLOCK_BYTES_LIMIT]
        ]) {
            if (!Number.isInteger(v) || v < 0 || v > max)
                throw new RangeError(name + ' must be 0..' + max + ', got ' + v);
        }
        if (index < 1) throw new RangeError('index must be >= 1 (1-based), got ' + index);
        return Uint8Array.from([
            9,
            BLOCK_READ,
            index & 0xff,
            index >> 8,
            offset & 0xff,
            (offset >>> 8) & 0xff,
            (offset >>> 16) & 0xff,
            (offset >>> 24) & 0xff,
            n & 0xff,
            n >> 8
        ]);
    }

    // A structured reply → { ok, status, fileSize, offset, generation, index, data, message },
    // or null when it is not a reply to a block read, or too short to be one.
    function decodeBlock(r) {
        if (!r || r.opcode !== BLOCK_READ || !(r.payload instanceof Uint8Array)) return null;
        const p = r.payload;
        if (r.status !== 0) {
            return {
                ok: false,
                status: r.status,
                fileSize: null,
                offset: null,
                generation: null,
                index: null,
                data: new Uint8Array(0),
                message: String.fromCharCode.apply(null, Array.from(p.subarray(0, 200)))
            };
        }
        if (p.length < BLOCK_HEADER) return null;
        const u32 = (i) => (p[i] | (p[i + 1] << 8) | (p[i + 2] << 16) | (p[i + 3] << 24)) >>> 0;
        return {
            ok: true,
            status: 0,
            fileSize: u32(0),
            offset: u32(4),
            generation: p[8] | (p[9] << 8),
            index: p[10] | (p[11] << 8),
            data: p.subarray(BLOCK_HEADER),
            message: ''
        };
    }

    /**
     * One file of the card, block by block. Stops with an Error on: a refused request (the
     * controller's own text is in the message), a reply for another index or offset, a
     * file size or pattern-list generation that differs from the first block's, a block
     * that is not exactly the bytes asked for, a file above `maxBytes` (asked BEFORE
     * anything is allocated: the size comes from the controller), the time limit, and
     * `cancelled()` (code 'G6_READ_CANCELLED'; asked before every request and after every
     * reply, so a read that is no longer wanted ends between two blocks).
     * @param {function} send (command, opts) → Promise of a structured reply
     *   { status, opcode, payload }: the page passes (c, o) => session.send(c, o) and
     *   names { structured: true } in opts.send
     * @param {number} index 1-based pattern index
     * @param {object} [opts] { blockBytes (BLOCK_BYTES), maxBytes (no limit), timeoutMs
     *   (whole file, no limit), cancelled(), onProgress(bytesRead, fileSize), send: options
     *   for every request (the lane), what (start of every error text) }
     * @returns {Promise<{bytes: Uint8Array, generation: number, blocks: number}>}
     */
    async function readFileBlocks(send, index, opts) {
        const o = opts || {};
        const what = o.what || 'pattern read';
        const block = o.blockBytes == null ? BLOCK_BYTES : o.blockBytes;
        if (!Number.isInteger(block) || block < 1 || block > BLOCK_BYTES_LIMIT)
            throw new RangeError('blockBytes must be 1..' + BLOCK_BYTES_LIMIT + ', got ' + block);
        const t0 = Date.now();
        const check = (got, size) => {
            if (o.cancelled && o.cancelled()) {
                const err = new Error(what + ' cancelled at ' + got + '/' + size + ' bytes');
                err.code = READ_CANCELLED;
                throw err;
            }
            if (o.timeoutMs && Date.now() - t0 > o.timeoutMs)
                throw new Error(what + ' timed out after ' + got + '/' + size + ' bytes');
        };
        const fail = (got, text) => new Error(what + ' failed at byte ' + got + ': ' + text);
        const changed = () =>
            new Error(what + ' stopped: the files on the card changed while it was being read');
        let size = null;
        let generation = null;
        let buf = null;
        let got = 0;
        let blocks = 0;
        while (size === null || got < size) {
            check(got, size);
            const b = decodeBlock(await send(encodeBlockRead(index, got, block), o.send || {}));
            check(got, size); // again after the reply: the request may have waited in the queue
            if (!b) throw fail(got, 'no block reply');
            if (!b.ok) throw fail(got, b.message || 'status ' + b.status);
            if (b.index !== index || b.offset !== got)
                throw fail(got, 'the reply is for pattern ' + b.index + ', byte ' + b.offset);
            if (size === null) {
                if (o.maxBytes != null && b.fileSize > o.maxBytes) {
                    throw new Error(
                        what +
                            ' refused: the controller reports a file of ' +
                            b.fileSize +
                            ' bytes (the limit is ' +
                            o.maxBytes +
                            ')'
                    );
                }
                size = b.fileSize;
                generation = b.generation;
                buf = new Uint8Array(size);
            } else if (b.fileSize !== size || b.generation !== generation) throw changed();
            // Exactly the bytes asked for, or what the file has left: fewer would never
            // end, more is not this file.
            const want = Math.min(block, size - got);
            if (b.data.length !== want) {
                throw new Error(
                    what +
                        ' stopped at ' +
                        got +
                        '/' +
                        size +
                        ' bytes: a block of ' +
                        b.data.length +
                        ' bytes, expected ' +
                        want
                );
            }
            buf.set(b.data, got);
            got += want;
            blocks++;
            if (o.onProgress) o.onProgress(got, size);
        }
        return { bytes: buf, generation, blocks };
    }

    const api = {
        OPCODES,
        FEATURE,
        hasFeature,
        BLOCK_BYTES,
        BLOCK_BYTES_LIMIT,
        READ_CANCELLED,
        encodeBlockRead,
        decodeBlock,
        readFileBlocks,
        refusalText,
        RANGE_MAX,
        isRange,
        rangeLight,
        rangeLabel,
        trialRangeParam,
        encodeAllOnRange,
        decodePatternInfoFlags,
        MODES,
        MODE_CUSTOM,
        PANEL_DISPLAY_NAMES,
        modeByValue,
        modeLabel,
        encodeSetOperatingMode,
        encodeGetOperatingMode,
        decodeOperatingMode,
        BOARDS,
        boardName,
        buildName,
        OPERATING_MODE_BYTES,
        OPERATING_MODE_VERSION,
        RANGE_MAX_EXACT_2P,
        modeProblem,
        CAL_AI2_OTHER_CONVERTER,
        ai2CalRepeat,
        encodeGetMetronome,
        encodeClearMetronome,
        decodeMetronome,
        METRONOME_BYTES,
        SAMPLES_LATEST,
        SAMPLES_MAX,
        SAMPLE_BYTES,
        SAMPLE_STORE,
        encodeGetAnalogSamples,
        decodeAnalogSamples,
        PD_STATE_NAMES,
        encodeGetPowerInput,
        decodePowerInput,
        POWER_INPUT_BYTES,
        encodeGetLinkCounters,
        decodeLinkCounters,
        encodeStartIdentitySweep,
        encodeGetPanelIdentity,
        decodeIdentitySummary,
        decodePanelIdentity,
        decodePageScan,
        decodePageTrig,
        decodePageId,
        IDENTITY_RECORD_BYTES,
        WINDOW_MAX_NS,
        WINDOW_SUM_MAX_NS,
        WINDOW_BANKS,
        windowsProblem,
        encodeGetPanelWindows,
        decodePanelWindows,
        revertibleTable,
        encodeApplyPanelWindows,
        decodeSetPanelWindows,
        SET_RESULT_TEXT
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.G6StudioWire = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
