/**
 * g6-studio-sim.js: a simulated G6 arena controller for G6 Studio (g6_studio.html?sim=1).
 *
 * WHY: the page can be opened, clicked through and tested without an arena. The model
 * answers the commands the page sends with the reply layouts of the firmware and of
 * controller-modes-range-contract-2026-12-21.md. It is NOT the firmware: it proves the
 * page's logic and layouts, not timing, light or electrical behavior.
 *
 * Two parts:
 *   createController(opts)  the model. handle(command) → reply, in the command form and
 *                           the reply form of js/g6-studio-frame.js. Pure apart from the
 *                           clock it is given (opts.now, milliseconds).
 *   installFakeSerial(ctl)  browser only: puts a `navigator.serial` in place whose one
 *                           port talks to the model, so the page's link runs unchanged.
 *                           The page calls it only for ?sim=1.
 *   byteStream(ctl)         the model as a byte stream, for a process that carries the
 *                           bytes itself.
 *
 * The model never reads or writes the wire form: the bytes of the serial line are split
 * into commands, and replies are put on the line, by js/g6-studio-frame.js (load it first).
 *
 * tests/test-g6-studio-sim.js decodes every reply with the real decoders
 * (js/arena-wire-g6.js, js/g6-studio-wire.js), so a layout that drifts fails there.
 *
 * Classic dual-export (window.G6StudioSim + CommonJS).
 */
(function (root) {
    'use strict';

    // The wire form of a command and of a reply: js/g6-studio-frame.js.
    const Frame =
        typeof module !== 'undefined' && module.exports
            ? require('./g6-studio-frame.js')
            : root && root.G6StudioFrame;
    if (!Frame) throw new Error('g6-studio-sim.js: js/g6-studio-frame.js is not loaded');

    const RANGE_MAX = 6;
    const STORE = 4096;

    function le16(v) {
        return [v & 0xff, (v >> 8) & 0xff];
    }
    function le32(v) {
        return [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
    }
    function ascii(s, len) {
        const out = [];
        for (let i = 0; i < len; i++) out.push(i < s.length ? s.charCodeAt(i) & 0x7f : 0);
        return out;
    }
    // Small deterministic noise in -1..1 from an integer.
    function noise(n) {
        let x = (n * 2654435761) >>> 0;
        x ^= x >>> 15;
        x = Math.imul(x, 2246822519) >>> 0;
        x ^= x >>> 13;
        return (x & 0xffff) / 32768 - 1;
    }

    const V05 = [7700, 9900, 16100, 11300];
    const V04 = [3200, 4500, 10200, 29900];

    /**
     * @param {object} [opts]
     * @param {function} [opts.now]     clock in ms (default Date.now)
     * @param {number} [opts.rows=2] [opts.cols=10]  the rows the controller drives, and its columns
     * @param {number} [opts.buildRows=rows]  the rows of the firmware build (GET_ACTIVE_ROWS)
     * @param {number[]} [opts.absent]  panel numbers (1-based) with no panel
     * @param {boolean} [opts.uniform]  every panel has the same firmware and tables
     *                                  (default: a mixed arena, as on the bench)
     * @param {boolean} [opts.noImage]  the card has no panel firmware image: the panel list
     *                                  has check sums over the first 64 KB only (flag 0x10),
     *                                  the same on every panel, and no "match" / "differs"
     *                                  (as on the bench until 2026-12-31 23:04)
     * @param {number} [opts.calFlags=0]  flags byte of the calibration record (0xA7)
     * @param {number} [opts.allOnRange=2]  the all-on range after a start (0 on firmware
     *                                  before 2026-12-30)
     * @param {string} [opts.cal]       'none': firmware without the calibration commands (no
     *                                  `ai_cal` capability, 0xA7 is an unknown command);
     *                                  'refused': 0xA7 answers with an error; 'v3': a record
     *                                  of a later version
     * @param {Array} [opts.patterns]   [{name, bytes, frames, gs, storedByte}]
     * @param {number} [opts.features]  override the feature bitmap (uint32)
     * @param {number} [opts.boardId=2] board id in the 0x1E record (2 = arena_10-10 v2)
     * @param {boolean} [opts.tee]      Analog Out is on a tee to both analog inputs, which are
     *                                  not calibrated (as on the bench): both read
     *                                  150 mV + 1.046 x the output, Analog In 2 5 mV more
     * @param {number[]} [opts.dioRoles=[2, 1]]  the role codes of Digital IO 1 and 2 at the
     *                                  start (0 off, 1 trigger input, 2 output, 3 frame start).
     *                                  The default is the firmware's after a start
     * @param {boolean} [opts.dioLoop]  Digital IO 1 is cabled to 3 and 2 to 4 (as on the
     *                                  bench): while 3 / 4 are inputs they read the level
     *                                  that 1 / 2 drive as a programmable output
     */
    // Feature bits 0 to 4 and 6 to 20: the build `arena-10-10-v2` without bit 5 (0x3A, which
    // this model does not answer). Bits 18 and 19 (LED scan, raw panel message) are set and
    // their commands are NOT answered: the page must send neither, and one that it sends
    // is counted in `state.unknown`. Bit 20: the controller speaks wire format version 2
    // (js/g6-studio-frame.js); the raw transfers 0x84, 0x8A, 0x85 and 0xE0 are retired and
    // answered like any command this model does not have.
    const DEFAULT_FEATURES = (0x1fffff & ~(1 << 5)) >>> 0;

    const SUPPLY_RIPPLE = [1, -0.5, 0.5, -1, 0];

    function createController(opts) {
        const o = opts || {};
        const now = o.now || (() => Date.now());
        // A whole number in a small range, or the default: a value from an address
        // (?rows=Infinity) must not make the model build panels without end.
        const whole = (v, lo, hi, dflt) => (Number.isInteger(v) && v >= lo && v <= hi ? v : dflt);
        const rows = whole(o.rows, 1, 8, 2);
        const cols = whole(o.cols, 1, 24, 10);
        const buildRows = Math.max(rows, whole(o.buildRows, 1, 8, rows));
        const nPanels = rows * cols;
        const absent = new Set(o.absent || []);
        const boardId = o.boardId !== undefined ? o.boardId & 0xff : 2;
        const t0 = now();
        const features = o.features !== undefined ? o.features >>> 0 : DEFAULT_FEATURES;
        const largerPattern = !!((features >>> 17) & 1);

        const panels = [];
        for (let p = 1; p <= nPanels; p++) {
            const old = !o.uniform && p > nPanels / 2;
            panels.push({
                panel: p,
                present: !absent.has(p),
                fwCrc: old ? 0x0a11ce04 : 0x0b0b0005,
                mode: 1,
                build: (old ? V04 : V05).slice(),
                windows: (old ? V04 : V05).slice(),
                stored: null,
                chipId: [0xe6, 0x61, 0x38, 0x52, 0x83, 0x00, (p * 37) & 0xff, p],
                tempC: 31 + (p % 7) * 0.6
            });
        }

        const st = {
            mode: 0,
            selected: 0,
            modeVersion: 2,
            panelDisplay: 0,
            refreshHz: 400,
            // The all-on range after a start: 2 (a quarter of full) on firmware from
            // 2026-12-30, 0 before. `[01 FF]` shows all-on at this range.
            allOnRange: o.allOnRange === undefined ? 2 : o.allOnRange,
            displayActive: false,
            lit: 0, // share of LEDs lit, 0..1, for the supply model
            range: 0,
            pattern: 0,
            trialRange: false, // a trial is in force: its range applies to a frame position
            frameIndex: 0,
            frameCount: 0,
            aoMv: 0,
            aoMode: 0,
            // After a start the firmware has Digital IO 1 as a programmable output that
            // drives low and Digital IO 2 as the trigger input (CommandProcessor::begin();
            // the board answers `ad 00 02 00 01 01`). `dioRoles` starts the model otherwise:
            // a program that left Digital IO 1 an input leaves [1, 1] until the next start.
            dioRole: Array.isArray(o.dioRoles) ? [o.dioRoles[0] & 3, o.dioRoles[1] & 3] : [2, 1],
            dioLevel: [0, 0],
            d34Mode: 0,
            d34Edges: 0,
            d34Level: [0, 0],
            pwmDuty: [0, 0],
            pwmPeriodUs: 1000,
            sweepId: 0,
            sweepEndsAt: null,
            sweepDone: false,
            runStartedAt: null,
            framesBefore: 0,
            metBase: { late: 0, skippedSlots: 0, skippedFrames: 0, frames: 0 },
            // windowRead: panel numbers that give no valid reply to the table read (0xDC);
            // windowSilent: panel numbers whose table read gets no answer from the controller;
            // windowLate: {panel, ms}: the answer to that panel's table read comes this late
            // (in the browser transport only); windowSet: {panel number: result code} that a
            // table request (0xDD) reports for the panel, which then keeps its table;
            // windowSetSilent: a table request sets the tables and gets no answer;
            // stopRefuse: this many Stops are refused, after stopSkip Stops that are not
            inject: {
                late: 0,
                skippedSlots: 0,
                skippedFrames: 0,
                windowRead: [],
                windowSilent: [],
                windowLate: null,
                windowSet: {},
                windowSetSilent: false,
                stopSkip: 0,
                stopRefuse: 0
            },
            // False: the controller has not checked which panels answer (as after a change
            // of the number of panel rows). The list then has flags 0 and every entry
            // "unknown". A rescan (0xD0, any action) sets it.
            presenceValid: o.scanned !== false,
            // The number of the check of the panels the list is from (byte 17 of every
            // page): it changes with every check (0xD0), as the controller's does.
            scanId: 1,
            // For a test of a list that cannot be read in full. `refuseFrom` = N: a page
            // that starts at position N or later is refused. `rescanOnRead`: the
            // controller checks its panels again after every page it sends (a count of
            // how many times is left), so two pages of one read are of two checks.
            listFault: { refuseFrom: null, rescanOnRead: 0 },
            // The check sums of the panel firmware are a second thing (firmware
            // PanelInventory: scanPresence() against startFingerprints()). The controller
            // takes them in its scan after a start, and after that only on action 1 of
            // 0xD0. A list that was not scanned and is then asked with action 0 or 2 knows
            // which panels answer and has no check sum: every panel that answers is
            // "present" with sum 0, and the flag "sums valid" is clear.
            sumsValid: o.scanned !== false,
            calFlags: o.calFlags || 0,
            unknown: 0, // requests with an opcode this controller does not know
            log: []
        };
        const patterns = (o.patterns || []).slice();

        function reply(cmd, status, payload) {
            let body = payload || [];
            if (typeof body === 'string') body = ascii(body, body.length);
            const out = new Uint8Array(3 + body.length);
            out[0] = 2 + body.length;
            out[1] = status;
            out[2] = cmd;
            out.set(body, 3);
            return out;
        }

        function setActive(on, lit, range) {
            if (on && !st.displayActive) st.runStartedAt = now();
            if (!on && st.displayActive) {
                st.framesBefore = framesNow();
                st.runStartedAt = null;
            }
            st.displayActive = on;
            st.lit = on ? lit : 0;
            if (range !== undefined) st.range = range;
        }
        function framesNow() {
            if (st.runStartedAt === null) return st.framesBefore;
            return st.framesBefore + Math.floor(((now() - st.runStartedAt) * st.refreshHz) / 1000);
        }
        function isCustom() {
            const rowsOf = [
                [0, 400], // Standard: one-shot
                [2, 400] // 2P imaging: triggered
            ];
            const r = rowsOf[st.selected];
            return st.panelDisplay !== r[0] || st.refreshHz !== r[1];
        }
        function pairsPerFrame() {
            return Math.ceil(panels.filter((p) => p.present).length / 2);
        }
        // A 1 ms value depends on where in the frame it was taken: with a display on, the
        // values repeat every 5 ms (1 ms samples against a refresh period of 2.5 ms) around
        // their mean. SUPPLY_RIPPLE sums to 0, so a mean over whole 5 ms is the level.
        // In 2P imaging the panels light only on a trigger, and this model has none: dark.
        function lightNow() {
            return st.selected === 1 ? 0 : st.lit / (1 << st.range);
        }
        function supplyLevelMa() {
            return 180 + (st.displayActive ? 60 : 0) + 4200 * lightNow();
        }
        function supplyMa(n) {
            const light = lightNow();
            const ripple = st.displayActive ? 0.3 * 4200 * light * SUPPLY_RIPPLE[n % 5] : 0;
            return Math.max(0, Math.round(supplyLevelMa() + ripple + 6 * noise(n * 3 + 1)));
        }
        // The status record's current (0x9B): one reading every 100 ms through a filter
        // that takes a quarter of each new reading. The readings fall on changing frame
        // phases, so this value moves less than a 1 ms sample and more than the mean.
        let imon = null;
        let imonTick = -1;
        function statusSupplyMa() {
            const tick = Math.floor(sampleCount() / 100);
            if (imon === null || tick - imonTick > 40) {
                imon = supplyMa(tick * 101);
                imonTick = tick;
            }
            for (; imonTick < tick; imonTick++) imon += (supplyMa((imonTick + 1) * 101) - imon) / 4;
            return Math.round(imon);
        }
        function sampleAt(n) {
            if (o.tee) {
                const v = 150 + 1.046 * st.aoMv;
                return {
                    ai1: Math.round(v + 3 * noise(n)),
                    ai2: Math.round(v + 5 + 3 * noise(n + 7)),
                    ma: supplyMa(n)
                };
            }
            // Analog In 1 follows Analog Out (a loopback cable); Analog In 2 is a 1 Hz sine.
            const ai1 = Math.round(st.aoMv + 3 * noise(n));
            const ai2 = Math.round(
                2500 + 2000 * Math.sin((2 * Math.PI * n) / 1000) + 3 * noise(n + 7)
            );
            return { ai1, ai2, ma: supplyMa(n) };
        }
        function sampleCount() {
            return Math.max(0, Math.floor(now() - t0));
        }
        function inputLevel(port) {
            // A 1 Hz square wave on every input, so a row has something to show.
            return Math.floor((now() - t0) / 500 + port) % 2;
        }

        function opModeRecord() {
            return [
                st.modeVersion, // 2 = the two-mode table
                isCustom() ? 0xff : st.selected,
                st.selected,
                st.panelDisplay,
                ...le16(st.refreshHz),
                0,
                (st.displayActive ? 1 : 0) | (st.selected === 1 ? 2 : 0), // 2P imaging: dark on error
                ...le16(8000),
                ...le16(Math.round(8000 / st.refreshHz)),
                pairsPerFrame(),
                st.allOnRange,
                RANGE_MAX,
                boardId
            ];
        }
        function metronomeRecord() {
            const frames = framesNow() - st.metBase.frames;
            const ticks = Math.floor(((now() - t0) * 8000) / 1000);
            const n = sampleCount();
            return [
                1,
                (st.displayActive ? 1 : 0) | 2,
                ...le16(8000),
                ...le16(Math.round(8000 / st.refreshHz)),
                pairsPerFrame(),
                0,
                ...le32(ticks >>> 0),
                ...le32(Math.max(0, frames)),
                ...le32(Math.max(0, st.inject.late - st.metBase.late)),
                ...le32(Math.max(0, st.inject.skippedSlots - st.metBase.skippedSlots)),
                ...le32(Math.max(0, st.inject.skippedFrames - st.metBase.skippedFrames)),
                ...le32((n * 6) >>> 0),
                ...le32(n >>> 0),
                ...le32(0),
                ...le32(n >>> 0),
                ...le32(0),
                ...le16(38),
                ...le16(st.displayActive ? Math.round(1e6 / st.refreshHz) - 250 : 0)
            ];
        }
        // One page of the panel list: 32 panels at most, as the firmware sends it. The
        // rest is asked for with [02 D1 first].
        function inventoryRecord(first) {
            const from = Math.min(first || 0, nPanels);
            const n = Math.min(32, nPanels - from);
            if (!st.presenceValid) {
                const blank = [1, nPanels, 0x00, from, n, ...le32(0), ...le32(0), ...le32(0), 0];
                for (let k = 0; k < n; k++) blank.push(0, ...le32(0));
                return blank;
            }
            if (!st.sumsValid) {
                const bare = [1, nPanels, 0x01, from, n, ...le32(0), ...le32(0)];
                bare.push(...le32(Math.floor(now() - t0)), st.scanId);
                for (const p of panels.slice(from, from + n))
                    bare.push(p.present ? 2 : 1, ...le32(0));
                return bare;
            }
            // No image on the card: flags "presence valid", "sums valid" and "prefix" (no
            // "reference present"), reference sum 0, 64 KB covered, every panel "no
            // reference" with the sum of a start that both images share.
            const out = o.noImage
                ? [1, nPanels, 0x13, from, n, ...le32(0), ...le32(65536)]
                : [1, nPanels, 0x0b, from, n, ...le32(0x0b0b0005), ...le32(81920)];
            out.push(...le32(Math.floor(now() - t0)), st.scanId);
            for (const p of panels.slice(from, from + n)) {
                if (o.noImage) {
                    out.push(p.present ? 5 : 1, ...le32(p.present ? 0x9df5bf79 : 0));
                    continue;
                }
                const status = !p.present ? 1 : p.fwCrc === 0x0b0b0005 ? 3 : 4;
                out.push(status, ...le32(p.present ? p.fwCrc : 0));
            }
            return out;
        }
        function page0(p) {
            const active = p.windows;
            const same = (a, b) => a.join() === b.join();
            let flags = 0x01;
            if (p.stored) flags |= 0x02;
            if (p.stored && same(active, p.stored.windows) && p.mode === p.stored.mode)
                flags |= 0x04;
            if (same(active, p.build) && p.mode === 1) flags |= 0x08;
            const out = [1, flags, p.mode];
            for (const w of active) out.push(...le16(w));
            out.push(p.stored ? p.stored.mode : 0xff);
            for (let i = 0; i < 4; i++) out.push(...le16(p.stored ? p.stored.windows[i] : 0));
            return out;
        }
        function page1(p) {
            // No Triggered table set: derived = the standard table / 3.
            const out = [2, 0x01 | 0x08, 0];
            for (const w of p.windows) out.push(...le16(Math.round(w / 3)));
            out.push(0xff);
            for (let i = 0; i < 4; i++) out.push(0, 0);
            return out;
        }
        function page2(p) {
            // A stand-in checksum: the same for panels with the same tables.
            let sum = p.mode;
            for (const w of p.windows) sum = (sum * 31 + w) & 0xffff;
            return [3, 0x01, ...p.chipId, 0, 0, 0, 0, 0, 0, 0, 0, ...le16(sum)];
        }
        function sweepState() {
            if (st.sweepEndsAt !== null && now() >= st.sweepEndsAt) {
                st.sweepEndsAt = null;
                st.sweepDone = true;
                st.sweepDoneAt = now();
            }
            return { running: st.sweepEndsAt !== null, done: st.sweepDone };
        }

        function stopOutputs() {
            st.aoMv = 0;
            for (let i = 0; i < 2; i++) if (st.dioRole[i] === 2) st.dioLevel[i] = 0;
            st.d34Level = [0, 0];
            st.pwmDuty = [0, 0];
        }
        function pwmRecord() {
            const flags =
                0x01 | (st.d34Mode === 1 ? 0x02 : 0) | (st.pwmDuty[0] || st.pwmDuty[1] ? 0x04 : 0);
            return [
                1,
                flags,
                ...le16(st.pwmDuty[0]),
                ...le16(st.pwmDuty[1]),
                ...le32(st.pwmPeriodUs),
                ...le32(0),
                10,
                0
            ];
        }

        const NEEDS_STOP = 'stop the display first';

        function handle(req) {
            const b = req instanceof Uint8Array ? req : Uint8Array.from(req);
            // STREAM_FRAME has its own framing: [0x32, len_lo, len_hi, payload].
            if (b[0] === 0x32 && b.length >= 3 && b.length === 3 + (b[1] | (b[2] << 8))) {
                return handleStream(b.subarray(3));
            }
            const cmd = b[1];
            const len = b[0];
            st.log.push(cmd);
            switch (cmd) {
                case 0x00: // ALL_OFF: blanks the display only
                    setActive(false, 0);
                    st.trialRange = false; // the trial is over, and its range with it
                    return reply(cmd, 0, 'All-Off Received');
                case 0x30: // STOP: display dark and every output off
                    if (st.inject.stopSkip > 0) st.inject.stopSkip--;
                    else if (st.inject.stopRefuse > 0) {
                        st.inject.stopRefuse--;
                        return reply(cmd, 1, 'Stop refused (injected)');
                    }
                    setActive(false, 0);
                    st.trialRange = false;
                    stopOutputs();
                    return reply(cmd, 0, 'Display has been stopped');
                case 0xff: {
                    if (len === 2) {
                        if (b[2] > RANGE_MAX) return reply(cmd, 1, 'range must be 0 to 6');
                        st.allOnRange = b[2];
                    }
                    setActive(true, 1, st.allOnRange);
                    st.trialRange = false; // all on replaces the trial
                    return reply(cmd, 0, 'All-On Received');
                }
                case 0x08: {
                    const mode = b[2];
                    const idx = b[3] | (b[4] << 8);
                    const param11 = len >= 0x0d ? b[13] : 0;
                    if (idx < 1 || idx > patterns.length) return reply(cmd, 1, 'No such pattern');
                    if (param11 > RANGE_MAX + 1) return reply(cmd, 1, 'range must be 0 to 6');
                    const pat = patterns[idx - 1];
                    // The firmware plays a pattern only when it is exactly the driven
                    // rows x columns (SdManager).
                    // With feature bit 17 it also plays one with more rows (contract
                    // section 10): rows 1 to the driven rows of each frame.
                    const patRows = pat.rows || rows;
                    if (largerPattern ? patRows < rows || patRows * cols > 48 : patRows !== rows) {
                        return reply(
                            cmd,
                            1,
                            largerPattern
                                ? 'TRIAL_PARAMS: load failed: the pattern is ' +
                                      patRows +
                                      ' x ' +
                                      cols +
                                      ' panels, the controller drives ' +
                                      rows +
                                      ' x ' +
                                      cols +
                                      ' (it plays the same columns with as many rows or more, up to 48 panels)'
                                : 'TRIAL_PARAMS: load failed'
                        );
                    }
                    st.rowsSkipped = patRows - rows;
                    const stored = pat.storedByte || 0;
                    if (param11 === 0 && stored > RANGE_MAX) {
                        return reply(
                            cmd,
                            1,
                            'TRIAL_PARAMS: the pattern stores a duty, not a range (old file): rewrite it or name a range'
                        );
                    }
                    st.pattern = idx;
                    st.frameCount = pat.frames;
                    st.frameIndex = (b[7] | (b[8] << 8)) % Math.max(1, pat.frames);
                    st.trial = {
                        mode,
                        idx,
                        frameRate: ((b[5] | (b[6] << 8)) << 16) >> 16,
                        param11
                    };
                    st.trialRange = true;
                    setActive(
                        true,
                        pat.lit === undefined ? 0.5 : pat.lit,
                        param11 ? param11 - 1 : stored
                    );
                    return reply(cmd, 0, 'Trial started');
                }
                case 0x70: {
                    if (!st.pattern) return reply(cmd, 1, 'No pattern loaded');
                    if (!st.trialRange) {
                        // The range a trial named belongs to that trial. After All off,
                        // Stop or all on, a frame of the pattern that is still open is
                        // shown at the byte stored in its file, and a duty there is
                        // refused (firmware tests/test_trial_range.py).
                        const pat = patterns[st.pattern - 1];
                        const stored = pat.storedByte || 0;
                        if (stored > RANGE_MAX) {
                            return reply(
                                cmd,
                                1,
                                'SET_FRAME_POSITION: the pattern stores a duty, not a range (old file)'
                            );
                        }
                        setActive(true, pat.lit === undefined ? 0.5 : pat.lit, stored);
                    }
                    st.frameIndex = (b[2] | (b[3] << 8)) % Math.max(1, st.frameCount);
                    return reply(cmd, 0, []);
                }
                case 0x72:
                    return reply(cmd, 0, [...le16(st.frameIndex), ...le16(st.frameCount)]);
                case 0x1b: // low-level: panel display mode (another tool) → custom
                    st.panelDisplay = b[2] & 3;
                    return reply(cmd, 0, []);
                case 0x16: {
                    // low-level: refresh rate (another tool) → custom. It must divide the
                    // metronome rate and leave one tick per panel pair; 0 is refused.
                    const hz = b[2] | (b[3] << 8);
                    if (hz === 0) return reply(cmd, 1, 'refresh rate must not be 0');
                    if (8000 % hz !== 0 || 8000 / hz < pairsPerFrame()) {
                        return reply(cmd, 1, 'refresh rate does not fit the metronome');
                    }
                    st.refreshHz = hz;
                    return reply(cmd, 0, []);
                }
                case 0x1d: {
                    if (st.displayActive) return reply(cmd, 1, NEEDS_STOP);
                    if (b[2] > 1) return reply(cmd, 1, 'mode must be 0 or 1');
                    st.selected = b[2];
                    st.panelDisplay = [0, 2][b[2]];
                    st.refreshHz = 400;
                    return reply(cmd, 0, opModeRecord());
                }
                case 0x1e:
                    return reply(cmd, 0, opModeRecord());
                case 0x94:
                    if (b[2] & 1) {
                        st.metBase = {
                            late: st.inject.late,
                            skippedSlots: st.inject.skippedSlots,
                            skippedFrames: st.inject.skippedFrames,
                            frames: framesNow()
                        };
                    }
                    return reply(cmd, 0, metronomeRecord());
                case 0x95:
                    return reply(cmd, 0, metronomeRecord());
                case 0x97: {
                    const want = (b[2] | (b[3] << 8) | (b[4] << 16) | (b[5] << 24)) >>> 0;
                    let max = b[6];
                    if (max === 0 || max > 26) max = 26;
                    const next = sampleCount();
                    const oldest = Math.max(0, next - STORE);
                    let first =
                        want === 0xffffffff ? Math.max(oldest, next - max) : Math.max(want, oldest);
                    const count = Math.max(0, Math.min(max, next - first));
                    if (count === 0) first = Math.min(want, next);
                    const out = [1, 0x07, ...le32(next >>> 0), ...le32(first >>> 0), count];
                    for (let i = 0; i < count; i++) {
                        const s = sampleAt(first + i);
                        out.push(
                            ...le16(s.ai1 & 0xffff),
                            ...le16(s.ai2 & 0xffff),
                            ...le16(s.ma),
                            0
                        );
                    }
                    return reply(cmd, 0, out);
                }
                case 0x9b: {
                    const ma = statusSupplyMa();
                    const out = [1, 0x01 | 0x02 | 0x04 | 0x08 | 0x10 | 0x20 | 0x40, 4, 1, 3, 0x91];
                    out.push(...le16(Math.round((ma / 1000) * 0.492 * (4095 / 3.3) * 16) & 0xffff));
                    out.push(...le16(ma), ...le16(5000), ...le16(5000), 1, 1, ...le16(12));
                    out.push(0, 0, ...le16(0), 0, 0x61);
                    out.push(...le32(0x0001912c)); // one fixed 5 V source object
                    return reply(cmd, 0, out);
                }
                case 0xa0:
                    st.aoMv = Math.min(5000, b[2] | (b[3] << 8));
                    return reply(cmd, 0, []);
                case 0xa1:
                    return reply(cmd, 0, [...le16(st.aoMv), 0, ...le16(0), 0]);
                case 0xa3:
                    st.aoMode = b[2] ? 1 : 0;
                    return reply(cmd, 0, []);
                case 0xa7: {
                    if (o.cal === 'none') {
                        st.unknown++; // not a command of this firmware
                        return reply(cmd, 3, 'Unknown command');
                    }
                    if (o.cal === 'refused') return reply(cmd, 1, 'no calibration record');
                    // Calibration record, version 2, 34 bytes: both inputs calibrated.
                    // st.calFlags bit 6 = the Analog In 2 points are from the other converter.
                    const ch = [
                        1,
                        ...le16(100 * 16),
                        ...le16(0),
                        ...le16(3900 * 16),
                        ...le16(5000),
                        ...le16(0),
                        ...le32(0)
                    ];
                    const version = o.cal === 'v3' ? 3 : 2;
                    return reply(cmd, 0, [version, 12, 1, st.calFlags & 0xff, ...ch, ...ch]);
                }
                case 0xa4: {
                    const s = sampleAt(sampleCount());
                    return reply(cmd, 0, [...le16(s.ai1 & 0xffff), ...le16(s.ai2 & 0xffff), 0x07]);
                }
                case 0xaa: {
                    const ch = b[2];
                    const level = b[3] ? 1 : 0;
                    if (ch === 1 || ch === 2) {
                        if (st.dioRole[ch - 1] === 0) st.dioRole[ch - 1] = 2;
                        if (st.dioRole[ch - 1] !== 2) {
                            return reply(
                                cmd,
                                1,
                                'Digital IO ' + ch + ' is not a programmable output'
                            );
                        }
                        st.dioLevel[ch - 1] = level;
                        return reply(cmd, 0, []);
                    }
                    if (ch === 3 || ch === 4) {
                        if (st.d34Mode !== 1) return reply(cmd, 1, 'Digital IO 3/4 are inputs');
                        st.d34Level[ch - 3] = level;
                        st.pwmDuty[ch - 3] = 0;
                        return reply(cmd, 0, []);
                    }
                    return reply(cmd, 1, 'channel must be 1 to 4');
                }
                case 0xac: {
                    const port = b[2];
                    if (port !== 1 && port !== 2) return reply(cmd, 1, 'port must be 1 or 2');
                    if (b[3] > 3) return reply(cmd, 1, 'role must be 0 to 3');
                    st.dioRole[port - 1] = b[3];
                    if (b[3] !== 2) st.dioLevel[port - 1] = 0;
                    return reply(cmd, 0, []);
                }
                case 0xad: {
                    const lv = (i) =>
                        st.dioRole[i] === 2
                            ? st.dioLevel[i]
                            : st.dioRole[i] === 3
                              ? st.displayActive
                                  ? 1
                                  : 0
                              : st.dioRole[i] === 1
                                ? inputLevel(i)
                                : 0;
                    return reply(cmd, 0, [st.dioRole[0], lv(0), st.dioRole[1], lv(1)]);
                }
                case 0xae:
                    if (b[2] > 1) return reply(cmd, 1, 'mode must be 0 or 1');
                    if (b[2] === 1 && b[3] !== 0)
                        return reply(cmd, 1, 'no edge logging on outputs');
                    st.d34Mode = b[2];
                    st.d34Edges = b[3];
                    st.d34Level = [0, 0];
                    st.pwmDuty = [0, 0];
                    return reply(cmd, 0, []);
                case 0xaf: {
                    const l = (i) =>
                        st.d34Mode === 1
                            ? st.d34Level[i]
                            : o.dioLoop && st.dioRole[i] === 2
                              ? st.dioLevel[i]
                              : inputLevel(i + 2);
                    return reply(cmd, 0, [0x01, st.d34Mode, st.d34Edges, l(0), l(1), 0, 0]);
                }
                case 0x93:
                    return reply(cmd, 0, pwmRecord());
                case 0x92: {
                    if (st.d34Mode !== 1) return reply(cmd, 1, 'Digital IO 3/4 are inputs');
                    if (len === 4 || len === 8) {
                        const ch = b[2];
                        const duty = b[3] | (b[4] << 8);
                        if ((ch !== 3 && ch !== 4) || duty > 1000)
                            return reply(cmd, 1, 'bad channel or duty');
                        st.pwmDuty[ch - 3] = duty;
                        if (len === 8)
                            st.pwmPeriodUs =
                                (b[5] | (b[6] << 8) | (b[7] << 16) | (b[8] << 24)) >>> 0;
                    } else if (len === 5) {
                        const us = (b[2] | (b[3] << 8) | (b[4] << 16) | (b[5] << 24)) >>> 0;
                        if (us < 100 || us > 1000000)
                            return reply(cmd, 1, 'period must be 100 to 1000000 us');
                        st.pwmPeriodUs = us;
                    } else return reply(cmd, 1, 'bad length');
                    return reply(cmd, 0, pwmRecord());
                }
                case 0xb0:
                    return reply(cmd, 0, [0]); // an empty Qwiic bus
                case 0xb1:
                    return reply(cmd, 2, 'no device answered');
                case 0xc2: {
                    return reply(cmd, 0, [
                        1,
                        o.cal === 'none' ? 0xe3 & ~0x40 : 0xe3, // bit 6 = ai_cal
                        0x04,
                        0xe9,
                        0xe5,
                        0x51,
                        0x10,
                        0x10,
                        4,
                        ...le32(features)
                    ]);
                }
                case 0xd2:
                    // [active rows, rows of this build, cols, source (1 = stored)]
                    return reply(cmd, 0, [rows, buildRows, cols, rows < buildRows ? 1 : 0]);
                case 0xcb:
                    return reply(cmd, 0, [
                        2,
                        rows,
                        cols,
                        0x80 | 0x20 | 0x04,
                        ...ascii('51a0c0de', 8),
                        ...ascii('2026-12-21', 10),
                        ...ascii('simulated-controller', 24)
                    ]);
                case 0xca: {
                    const p = new Array(140).fill(0);
                    p[0] = 6;
                    p[1] = 0x01 | (st.displayActive ? 0x04 : 0);
                    const up = le32(Math.floor(now() - t0));
                    for (let i = 0; i < 4; i++) p[2 + i] = up[i];
                    const busy =
                        (st.displayActive ? 420 : 60) + Math.round(15 * noise(sampleCount() >> 10));
                    const put = (at, v) => {
                        p[at] = v & 0xff;
                        p[at + 1] = (v >> 8) & 0xff;
                    };
                    put(114, busy);
                    put(116, 520);
                    put(118, 30);
                    put(120, 10);
                    put(122, 20);
                    put(124, st.displayActive ? busy - 60 : 0);
                    put(126, 20);
                    put(128, 10);
                    put(130, 52000);
                    put(132, 0);
                    put(134, 1000);
                    put(136, Math.min(0xffff, Math.floor((now() - t0) / 1000) + 1));
                    put(138, 0);
                    return reply(cmd, 0, p);
                }
                case 0xd0: {
                    if (st.displayActive) return reply(cmd, 10, NEEDS_STOP);
                    if (b[2] > 2)
                        return reply(
                            cmd,
                            1,
                            'action must be 0 presence, 1 presence+fingerprint, 2 presence+identity'
                        );
                    st.presenceValid = true;
                    st.scanId = (st.scanId % 255) + 1;
                    // Only action 1 takes the check sums (here at once; the controller
                    // takes them over the next seconds, flag "in progress").
                    if (b[2] === 1) st.sumsValid = true;
                    if (b[2] === 2) {
                        st.sweepId = (st.sweepId + 1) & 0xff;
                        st.sweepDone = false;
                        st.sweepEndsAt = now() + 300;
                    }
                    return reply(cmd, 0, inventoryRecord());
                }
                case 0xd1: {
                    const from = len >= 2 ? b[2] : 0;
                    const fault = st.listFault;
                    if (fault.refuseFrom !== null && from >= fault.refuseFrom)
                        return reply(cmd, 1, 'GET_PANEL_INVENTORY: page refused (test)');
                    const page = inventoryRecord(from);
                    if (fault.rescanOnRead > 0) {
                        fault.rescanOnRead--;
                        st.scanId = (st.scanId % 255) + 1;
                    }
                    return reply(cmd, 0, page);
                }
                case 0xd4: {
                    // As the firmware counts (src/PanelReply.cpp): a position the panel
                    // inventory knows as empty is not an error. Its missing replies go to
                    // `absent` (offset 36), not to `none` and not to the per-panel counts.
                    const out = new Array(69 + 2 * nPanels).fill(0);
                    out[0] = 1;
                    out[1] = 1;
                    out[2] = nPanels;
                    out[3] = nPanels;
                    const frames = framesNow();
                    const empty = panels.filter((q) => !q.present).length;
                    le32(frames * nPanels).forEach((v, k) => {
                        out[4 + k] = v;
                    });
                    le32(frames * (nPanels - empty)).forEach((v, k) => {
                        out[8 + k] = v;
                    });
                    le32(frames * empty).forEach((v, k) => {
                        out[36 + k] = v;
                    });
                    out[56] = 0xff;
                    out[57] = 0xff;
                    return reply(cmd, 0, out);
                }
                case 0xd8: {
                    const out = [1, 0x01, 10, nPanels];
                    for (const p of panels) {
                        if (!p.present) out.push(0xff, 0xff, 0xff, 0xff);
                        else
                            out.push(
                                ...le16(Math.round((p.tempC + (st.displayActive ? 2 : 0)) * 10)),
                                0,
                                5
                            );
                    }
                    return reply(cmd, 0, out);
                }
                case 0xdc: {
                    if (st.displayActive) return reply(cmd, 10, NEEDS_STOP);
                    const p = panels[b[2] - 1];
                    if (!p) return reply(cmd, 1, 'Panel number out of range');
                    if (st.inject.windowSilent.includes(p.panel)) return new Uint8Array(0);
                    if (!p.present || st.inject.windowRead.includes(p.panel))
                        return reply(cmd, 1, 'no valid reply');
                    const out = reply(cmd, 0, [0, ...page0(p)]);
                    const late = st.inject.windowLate;
                    if (late && late.panel === p.panel) out.lateMs = late.ms;
                    return out;
                }
                case 0xdd: {
                    if (st.displayActive) return reply(cmd, 10, NEEDS_STOP);
                    const first = b[2];
                    const last = b[3];
                    const action = b[4];
                    const mode = b[5];
                    if (first < 1 || last < first || last > nPanels)
                        return reply(cmd, 1, 'Panel range');
                    if (action !== 0) return reply(cmd, 1, 'The simulator does not store tables');
                    const w = [];
                    for (let i = 0; i < 4; i++) w.push(b[6 + 2 * i] | (b[7 + 2 * i] << 8));
                    if (w.some((x) => x > 45000) || w[0] + w[1] + w[2] + w[3] > 48000) {
                        return reply(cmd, 1, 'Window table over the limit');
                    }
                    const out = [first, last, 0];
                    for (let n = first; n <= last; n++) {
                        const p = panels[n - 1];
                        if (!p.present) out.push(1);
                        else if (st.inject.windowSet[n]) out.push(st.inject.windowSet[n]);
                        else {
                            p.mode = mode;
                            p.windows = w.slice();
                            out.push(0);
                            out[2]++;
                        }
                    }
                    if (st.inject.windowSetSilent) return new Uint8Array(0);
                    return reply(cmd, 0, out);
                }
                case 0xde: {
                    const sw = sweepState();
                    if (len === 1) {
                        const present = panels.filter((p) => p.present).length;
                        return reply(cmd, 0, [
                            1,
                            (sw.done ? 1 : 0) | (sw.running ? 2 : 0),
                            nPanels,
                            sw.done ? present : 0,
                            st.sweepId,
                            sw.running ? 1 : 0,
                            ...le32(sw.done ? Math.floor(now() - st.sweepDoneAt) : 0)
                        ]);
                    }
                    const p = panels[b[2] - 1];
                    if (!p) return reply(cmd, 1, 'Panel number out of range');
                    if (!sw.done || !p.present) {
                        return reply(cmd, 0, [
                            sw.done ? 0x08 : 0,
                            st.sweepId,
                            ...new Array(60).fill(0)
                        ]);
                    }
                    return reply(cmd, 0, [0x0f, st.sweepId, ...page0(p), ...page1(p), ...page2(p)]);
                }
                case 0x80:
                    return reply(cmd, 0, le16(patterns.length));
                case 0x82: {
                    const idx = b[2] | (b[3] << 8);
                    const pat = patterns[idx - 1];
                    if (!pat) return reply(cmd, 1, 'No such pattern');
                    return reply(cmd, 0, [pat.name.length, ...ascii(pat.name, pat.name.length)]);
                }
                case 0x88: {
                    const idx = b[2] | (b[3] << 8);
                    const pat = patterns[idx - 1];
                    if (!pat) return reply(cmd, 1, 'No such pattern');
                    const stored = pat.storedByte || 0;
                    return reply(cmd, 0, [
                        ...le16(pat.frames),
                        pat.gs === 2 ? 1 : 2,
                        pat.rows || rows,
                        cols,
                        0,
                        0,
                        ...le32(pat.bytes.length),
                        stored,
                        stored > RANGE_MAX ? 1 : 0
                    ]);
                }
                case 0x8c: {
                    const idx = b[2] | (b[3] << 8);
                    const off = (b[4] | (b[5] << 8) | (b[6] << 16) | (b[7] << 24)) >>> 0;
                    // The length is 8 bits in the command form and 16 bits on the wire
                    // (js/g6-studio-frame.js gives the wide one when it does not fit in
                    // one byte). The controller gives 4096 bytes at most.
                    const want = Math.min(4096, b[0] >= 9 ? b[8] | (b[9] << 8) : b[8]);
                    // The firmware reads no pattern file while a display runs
                    // (CE_DISPLAY_ACTIVE, status 10, "Stop display first").
                    if (st.displayActive) {
                        st.blockRefused = (st.blockRefused || 0) + 1;
                        return reply(cmd, 10, 'Stop display first');
                    }
                    const pat = patterns[idx - 1];
                    if (!pat) return reply(cmd, 1, 'No such file');
                    // (An offset that is the size gives no bytes and status 0.)
                    if (off > pat.bytes.length)
                        return reply(cmd, 1, 'Offset past the end of the file');
                    st.blockReads = (st.blockReads || 0) + 1;
                    const data = pat.bytes.subarray(off, off + want);
                    const head = [
                        ...le32(pat.bytes.length),
                        ...le32(off),
                        ...le16(1),
                        ...le16(idx)
                    ];
                    // More than the reply form holds (253 bytes of payload): the frame
                    // file writes this one from its parts.
                    if (head.length + data.length > 253)
                        return {
                            status: 0,
                            opcode: cmd,
                            payload: Uint8Array.from([...head, ...data])
                        };
                    return reply(cmd, 0, [...head, ...data]);
                }
                default:
                    // The firmware draws an error glyph for a command it does not know.
                    st.unknown++;
                    return reply(cmd, 3, 'Unknown command');
            }
        }

        function handleStream(payload) {
            st.log.push(0x32);
            const nBlocks = nPanels;
            const body = payload.length - 4;
            const block = body / nBlocks;
            if (block !== 53 && block !== 203) return reply(0x32, 1, 'frame size');
            st.streamed = (st.streamed || 0) + 1;
            st.lastStream = payload.slice();
            let lit = 0;
            let range = 0;
            for (let i = 0; i < nBlocks; i++) {
                const at = 4 + i * block;
                const last = payload[at + block - 1];
                if (last > RANGE_MAX) return reply(0x32, 1, 'range must be 0 to 6 in every block');
                range = last;
                // The light of the block: its levels (two pixels a byte at 16 levels, eight
                // at 2 levels) as a share of every pixel at its brightest.
                for (let k = 2; k < block - 1; k++) {
                    const v = payload[at + k];
                    if (block === 203) lit += ((v & 15) + (v >> 4)) / 30;
                    else for (let bit = 0; bit < 8; bit++) lit += ((v >> bit) & 1) / 8;
                }
            }
            setActive(true, Math.min(1, lit / (nBlocks * (block - 3))), range);
            st.trialRange = false; // a streamed frame replaces the trial
            return reply(0x32, 0, []);
        }

        return { handle, state: st, panels, patterns, rows, cols, buildRows, supplyLevelMa };
    }

    /**
     * Small patterns for the simulated card, built with PatEncoder (js/pat-encoder.js).
     * The third entry stands for an old file that stores a duty.
     */
    function defaultPatterns(PatEncoder, rows, cols) {
        const C = cols * 20;
        const mk = (name, numFrames, fn, stored, patRows) => {
            const nRows = patRows || rows;
            const R = nRows * 20;
            const frames = [];
            for (let f = 0; f < numFrames; f++) {
                const g = new Uint8Array(R * C);
                for (let r = 0; r < R; r++) for (let c = 0; c < C; c++) g[r * C + c] = fn(f, r, c);
                frames.push(g);
            }
            const buf = PatEncoder.encode({
                generation: 'G6',
                gs_val: 16,
                numFrames,
                rowCount: nRows,
                colCount: cols,
                pixelRows: R,
                pixelCols: C,
                frames,
                stretchValues: new Array(numFrames).fill(stored)
            });
            return {
                name,
                bytes: new Uint8Array(buf),
                frames: numFrames,
                gs: 16,
                storedByte: stored,
                rows: nRows,
                lit: 0.5
            };
        };
        return [
            mk('001_grating_20px.pat', 20, (f, r, c) => ((c + f) % 20 < 10 ? 15 : 0), 0),
            mk('002_bar_4px.pat', 16, (f, r, c) => ((c + 4 * f) % 64 < 4 ? 15 : 0), 2),
            mk('003_old_duty_file.pat', 4, (f, r, c) => ((r + f) % 8 < 4 ? 15 : 0), 128),
            // Two more panel rows than the controller drives. Each panel row has its own
            // level (row 1 = 1, row 2 = 2, ...), and one bright column moves with the frame.
            mk(
                '004_tall_' + (rows + 2) + 'x' + cols + '.pat',
                8,
                (f, r, c) => ((c + 5 * f) % 40 < 5 ? 15 : 1 + Math.floor(r / 20)),
                0,
                rows + 2
            )
        ];
    }

    /**
     * Browser only. Replaces navigator.serial with one that offers a single port wired
     * to `ctl`. Returns the fake. The real navigator.serial is not used afterward.
     */
    function installFakeSerial(ctl, opts) {
        const delayMs = (opts && opts.delayMs) || 2;
        let reader = null;
        let open = false;
        const listeners = {};

        // The bytes the page writes are split into commands, and each reply is put into
        // its wire form, by js/g6-studio-frame.js (the one place that knows the wire form).
        const stream = Frame.byteStream((command) => ctl.handle(command));

        // For a test of a request with no reply: the replies to these opcodes are lost on
        // the way (the command ran; the page's request then ends at its time limit).
        const faults = { dropReplyOps: [] };

        function answer(outs) {
            for (const out of outs) {
                if (faults.dropReplyOps.includes(out.opcode)) continue;
                // A reply goes to the connection that asked: one that comes after the port
                // was closed, or opened again, is dropped.
                const to = reader;
                setTimeout(
                    () => {
                        if (open && reader && reader === to && out.bytes.length)
                            reader.enqueue(out.bytes);
                    },
                    delayMs + (out.reply.lateMs || 0)
                );
            }
        }
        function feed(chunk) {
            answer(stream.feed(chunk));
        }

        const port = {
            getInfo: () => ({ usbVendorId: 0x16c0, usbProductId: 0x0483 }),
            async open() {
                if (open) throw new Error('port already open');
                open = true;
                stream.reset();
                port.readable = new ReadableStream({
                    start(c) {
                        reader = c;
                    },
                    cancel() {
                        reader = null;
                    }
                });
                port.writable = new WritableStream({
                    write(chunk) {
                        feed(chunk instanceof Uint8Array ? chunk : new Uint8Array(chunk));
                    }
                });
            },
            async close() {
                open = false;
                reader = null;
                port.readable = null;
                port.writable = null;
            },
            readable: null,
            writable: null
        };
        const serial = {
            simulated: true,
            // What the simulated port counted (0x9C). A test may raise a count.
            linkCounters: stream.counters,
            // Test switches of the simulated port (see `faults` above).
            faults,
            requestPort: async () => port,
            getPorts: async () => [port],
            addEventListener(type, fn) {
                (listeners[type] = listeners[type] || []).push(fn);
            },
            removeEventListener(type, fn) {
                listeners[type] = (listeners[type] || []).filter((f) => f !== fn);
            }
        };
        Object.defineProperty(navigator, 'serial', { value: serial, configurable: true });
        return serial;
    }

    /**
     * A controller as a byte stream, for a process that carries its bytes itself (the
     * hardware pass tried without hardware): feed(bytes) → the replies to write back, as
     * { reply, bytes }. The wire form is the one of js/g6-studio-frame.js.
     */
    function byteStream(ctl) {
        return Frame.byteStream((command) => ctl.handle(command));
    }

    const api = {
        createController,
        defaultPatterns,
        installFakeSerial,
        byteStream,
        DEFAULT_FEATURES
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.G6StudioSim = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
