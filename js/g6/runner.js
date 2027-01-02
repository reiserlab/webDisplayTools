/**
 * js/g6/runner.js: a protocol condition, or a whole sequence of them, on the arena.
 *
 * Copy of js/arena-runner-g6.js for the G6 pages. It has no DOM and no port: it sends
 * through the session (js/g6/session.js), which the constructor gets.
 *   - PURE: flattenStructure (trial order), translateCommand (one YAML command → what to
 *     do), buildTrialParams, the LED and bias rules.
 *   - ArenaRunner: start() for one trial, runSequence() for the order. Trial times are
 *     kept here, not by the controller. A plugin command that the browser cannot drive is
 *     skipped with a warning.
 *
 * What is different from js/arena-runner-g6.js:
 *   - EVERY reply is read. A command that the controller refuses (also a Stop, All On, an
 *     Analog Out level, a frame position, an LED level) is an error of the run: it is
 *     counted, and the run goes on. runResult() then says "finished with N errors".
 *   - A trial names a brightness `range` (0 to 6, left out: what the pattern stores). A
 *     protocol with `duty` is refused at that trial.
 *   - Nothing is written to Analog Out at a Stop. A Stop of this controller sets every
 *     output to its rest level (Analog Out 0 V).
 *   - The check of the Digital IO ports before a run asks for the roles directly: every
 *     G6 controller reports them.
 */
'use strict';

const G6Runner = (function () {
    const inNode = typeof module !== 'undefined' && !!module.exports;
    const Wire = inNode ? require('./wire.js') : window.G6Wire;

    // connectorCommand: added to a step's own timeout_s so the browser outlasts the device
    // node's deadline (poll period 0.25 s + a status reconcile + two message hops).
    const CONNECTOR_TIMEOUT_MARGIN_MS = 3000;
    // ---- pure helpers (hardware-free, unit-tested) -----------------------

    /**
     * Find the controller `trialParams` command in a condition's command list.
     * IMPORTANT: a condition's controller commands are a family (allOn, allOff,
     * stopDisplay, setPositionX, trialParams) — only trialParams maps to
     * encodeTrialParams, so we must match on command_name, not just
     * type === 'controller'.
     * @returns {object|null} the trialParams command, or null if none.
     */
    function findTrialParams(condition) {
        if (!condition || !Array.isArray(condition.commands)) return null;
        return (
            condition.commands.find(
                (c) => c && c.type === 'controller' && c.command_name === 'trialParams'
            ) || null
        );
    }

    /**
     * List the plugin commands in a condition that a dry-run will SKIP, so the
     * UI can warn about them (DoD: "plugin commands skipped with a visible
     * warning").
     * @returns {Array<{plugin_name:string, command_name:string}>}
     */
    function listSkippedPlugins(condition, driveablePlugins) {
        if (!condition || !Array.isArray(condition.commands)) return [];
        // `driveablePlugins` (optional Set of plugin names): the ones the runner DOES
        // execute — the built-in `log`, FicTracPlugin instances, and connector-driven
        // devices (BiasPlugin via the bridge, LAB-303) — so the preflight note counts only
        // what will really be skipped. Without it every plugin command is listed (legacy).
        const drive =
            driveablePlugins && typeof driveablePlugins.has === 'function'
                ? driveablePlugins
                : null;
        return condition.commands
            .filter((c) => c && c.type === 'plugin' && !(drive && drive.has(c.plugin_name)))
            .map((c) => ({
                plugin_name: c.plugin_name || '(unnamed)',
                command_name: c.command_name || '(unnamed)'
            }));
    }

    /**
     * Is a condition eligible for the web dry-run? The web runner only sends
     * arena/controller commands, so a condition is runnable iff it has a
     * trialParams command AND no plugin commands (camera/backlight/etc. can't be
     * driven from the browser). Waits and other controller commands are allowed.
     * Gates the ▶ button so it only appears where the run is faithful (no
     * silently-skipped plugins).
     * @returns {boolean}
     */
    function isDryRunEligible(condition) {
        return !!findTrialParams(condition) && listSkippedPlugins(condition).length === 0;
    }

    /**
     * Map a v3 `frame_index` to the wire `init_pos`.
     *
     * OPEN QUESTION (hardware-confirm): the handoff asserts frame_index == the
     * wire init_pos, but js/g6/wire.js documents init_pos as 0-based while v3
     * fixtures author `frame_index: 1`. We pass through for now — if hardware
     * shows an off-by-one, this is the ONE line to change (e.g. `n - 1`).
     */
    function frameIndexToInitPos(frameIndex) {
        if (frameIndex === undefined || frameIndex === null || frameIndex === '') return 0;
        const n = Number(frameIndex);
        if (!Number.isFinite(n)) {
            throw new Error('frame_index is not a number: ' + JSON.stringify(frameIndex));
        }
        return n; // pass-through (see note above)
    }

    function toNumber(value, name) {
        const n = Number(value);
        if (!Number.isFinite(n)) {
            throw new Error(name + ' is not a number: ' + JSON.stringify(value));
        }
        return n;
    }

    /**
     * Build the encodeTrialParams() argument object from a condition's
     * trialParams command + an externally-resolved 1-based SD pattern index.
     *
     * Coerces every numeric field with Number() (defends against YAML parsers
     * that yield string scalars) and throws a CLEAR Error on values the wire
     * can't represent, before the encoder's terser RangeError would fire:
     *   - mode ∉ {2,3,4}
     *   - non-integer / < 1 patternId
     * Gain is coerced; encodeTrialParams enforces the int16 range. frame_rate
     * is passed through SIGNED — negative plays Mode 2 in reverse (G4-style
     * count-down; fw ee74c33+, fw issue #4), sign ignored by firmware in
     * Modes 3/4; encodeTrialParams enforces the int16 range.
     *
     * COMPAT (2026-07-08): the wire `duration` is PINNED TO 0 — "no controller
     * auto-stop" — while host-side timing (hostSideTrialEnd) remains the
     * authoritative trial clock. Sending the real duration made fw #39
     * controllers blank the display at exactly `duration` seconds, where
     * protocols authored against host timing expect the pattern to keep
     * playing until the next command (often through the ITI). Host timing is
     * untouched: translateCommand's durationSec / conditionDuration read
     * cmd.duration directly. Re-enable (pass cmd.duration through) together
     * with the run-complete timing swap at the SWAP POINT below.
     *
     * range is ALWAYS included, null when the protocol names none: the controller then uses
     * the byte that the pattern stores. So no trial runs at the range of the one before. A
     * bad value, and a `duty` (the arenas before G6 v1 had one), throws here: then this
     * trial is skipped as an error of the run.
     *
     * @param {object} cmd  the trialParams controller command
     * @param {{patternId:number}} opts  the resolved 1-based SD index
     * @returns {{mode:number, patternId:number, frameRate:number, gain:number, initPos:number, duration:number, range:number|null}}
     */
    function buildTrialParams(cmd, opts) {
        cmd = cmd || {};
        opts = opts || {};

        const mode = cmd.mode === undefined ? 2 : toNumber(cmd.mode, 'mode');
        if (mode !== 2 && mode !== 3 && mode !== 4) {
            throw new Error(
                'Unsupported mode ' +
                    mode +
                    ' — dry-run handles mode 2 (open-loop), 3 (show-frame), or 4 (closed-loop).'
            );
        }

        const frameRate = cmd.frame_rate === undefined ? 0 : toNumber(cmd.frame_rate, 'frame_rate');

        const gain = cmd.gain === undefined ? 0 : toNumber(cmd.gain, 'gain');
        const initPos = frameIndexToInitPos(cmd.frame_index);
        const duration = 0; // COMPAT: no controller auto-stop — see the doc block above

        if (cmd.duty !== undefined && cmd.duty !== '') {
            throw new Error(
                'duty is not supported on this arena: name a brightness range (0 to ' +
                    Wire.RANGE_MAX +
                    ') in its place'
            );
        }
        const range = optionalRange(commandRange(cmd));

        const patternId = toNumber(opts.patternId, 'patternId');
        if (!Number.isInteger(patternId) || patternId < 1) {
            throw new Error(
                'patternId must be an integer >= 1 (1-based SD index), got ' +
                    JSON.stringify(opts.patternId)
            );
        }

        return { mode, patternId, frameRate, gain, initPos, duration, range };
    }

    // Where a parsed command has its `range`: the v3 parser keeps a key that it does not know
    // in `_unknownKeys` (js/g6/checks.js has the same rule for its check before the run).
    function commandRange(cmd) {
        if (cmd.range !== undefined) return cmd.range;
        return cmd._unknownKeys ? cmd._unknownKeys.range : undefined;
    }

    // The `range` of a protocol command: 0 to 6, or null when it names none ('' is what an
    // empty field of the editor gives).
    function optionalRange(value) {
        if (value === undefined || value === null || value === '') return null;
        const range = toNumber(value, 'range');
        if (!Wire.isRange(range)) {
            throw new Error(
                'range must be a whole number from 0 to ' +
                    Wire.RANGE_MAX +
                    ', got ' +
                    JSON.stringify(value)
            );
        }
        return range;
    }

    // The controller commands the sequence runner can EMIT on G6, grounded in the
    // firmware command set (commands.h): trialParams (0x08), allOn (0xFF),
    // allOff (0x00), stopDisplay (0x30), setPositionX → SET_FRAME_POSITION (0x70),
    // setAnalogOut → SET_AO_VOLTAGE (0xA0), setDigitalOut → SET_DIGITAL_OUT (0xAA).
    // The last two are G6-only (native G6-controller BNC I/O); the runner is G6-only
    // so no extra guard is needed. This mirrors plugin-registry's
    // isKnownControllerCommand, duplicated on purpose because this module must stay
    // import-free (no sibling imports). Anything else (e.g. a legacy setColorDepth →
    // SWITCH_GRAYSCALE 0x06, dropped on G6) is an error, not a silent no-op.
    // A link "response timeout" (G6Link's message) — the controller-unresponsive
    // signature of firmware #50, as opposed to a rejected/odd reply.
    function isTimeoutError(e) {
        const m = e && (e.message || String(e));
        return typeof m === 'string' && /response timeout/i.test(m);
    }

    const RUNNABLE_CONTROLLER_COMMANDS = [
        'trialParams',
        'allOn',
        'allOff',
        'stopDisplay',
        'setPositionX',
        'setAnalogOut',
        'setDigitalOut',
        'ledDrive'
    ];

    // BuckPuck 3021/3023 LED driver: map brightness percent (% of MAX light
    // output) to the control voltage (mV) on the "Analog Out" BNC. Digitized from
    // the LEDdynamics datasheet Fig. 3 (normalized output-current vs control-
    // voltage transfer), so "percent" ≈ % of max current/light, not % of the
    // voltage range. Control pin: ≤~1.65 V = full, ≥~4.2 V = off. APPROXIMATE (read
    // off a small figure, ~few %); replace CURVE with measured (mv, frac) points
    // for a photometric calibration. 0% → 5000 mV sits safely past the 4.2 V ±5%
    // shutoff so the LED is reliably dark.
    const LED_OFF_MV = 5000;
    const BUCKPUCK_CURVE = [
        { mv: 1650, frac: 1.0 },
        { mv: 2000, frac: 0.9 },
        { mv: 2500, frac: 0.72 },
        { mv: 3000, frac: 0.5 },
        { mv: 3500, frac: 0.28 },
        { mv: 4000, frac: 0.08 },
        { mv: 4200, frac: 0.0 }
    ];
    // Bench calibration (2026-07-08): with the raw datasheet curve, input 1–4 % left
    // the LED fully dark, 5 % was flickery, 6 % solid — i.e. a ~5 % dead zone at the
    // bottom. LED_ON_FLOOR_PCT removes it: input % is remapped so 1 % lands on the
    // raw-5 % (just-on) level and 100 % stays full, giving a usable 0.1–100 % scale.
    // Documented in configs/calibration/buckpuck_g6.json; see issue #156 for driving
    // this from the rig config. ledDrive (protocol intensity) shares this function.
    const LED_ON_FLOOR_PCT = 5;
    function ledPercentToMv(percent) {
        const p = Number(percent);
        if (!Number.isFinite(p) || p <= 0) return LED_OFF_MV;
        // Remap 1..100 % → raw ON_FLOOR..100 % (linear), so the dead zone is gone.
        const inPct = Math.min(100, p);
        const rawPct = LED_ON_FLOOR_PCT + ((inPct - 1) * (100 - LED_ON_FLOOR_PCT)) / 99;
        const frac = Math.max(0, Math.min(1, rawPct / 100));
        const c = BUCKPUCK_CURVE;
        if (frac >= c[0].frac) return c[0].mv;
        for (let i = 0; i < c.length - 1; i++) {
            const a = c[i];
            const b = c[i + 1];
            if (frac <= a.frac && frac >= b.frac) {
                const t = (a.frac - frac) / (a.frac - b.frac);
                return Math.round(a.mv + t * (b.mv - a.mv));
            }
        }
        return c[c.length - 1].mv;
    }

    // ---- conditional LED activation (graded zones, closed loop) -----------
    //
    // A closed-loop (Mode 3, FicTrac-stepped) trial can drive the BuckPuck LED
    // as a FUNCTION of the displayed frame index: author-specified ZONES, each
    // with its own level and linear ramp edges, over a baseline level. The frame
    // index is live (computed by the bridge from FicTrac — post-bias, i.e. the
    // stimulus position actually on the arena), so this is HOST-side: the
    // runner subscribes to the bridge's per-frame 'applied' event and sends
    // SET_AO_VOLTAGE (0xA0) whenever the commanded voltage moves by at least
    // LED_MIN_STEP_MV — a handful of commands per zone crossing, never one per
    // frame on a plateau — and never ahead of a frame the bridge client is
    // about to send (see ArenaRunner._drainLed), so it doesn't starve the
    // SET_FRAME_POSITION traffic on the same serial link.
    //
    // Spec (trialParams `led_activation`):
    //   baseline    % outside every zone (default 0 = dark; Shubham's "dim
    //               baseline + brighter probe zone" is baseline 2 / zone 10)
    //   zones       [{ level:%, ramp_in:[a,b], ramp_out:[c,d] }, …]
    //                 ramp_in  [a,b]: baseline at a → level at b (a == b: hard edge, level from a)
    //                 ramp_out [c,d]: level at c → baseline at d (c == d: hard edge, baseline from d)
    //               so a zone occupies frames [a, d) and holds `level` on b..c. Frame
    //               indices are 0-based, in the SAME space the wire uses (SET_FRAME_POSITION).
    //               A zone may wrap through frame 0 (a > d): it is unrolled modulo the
    //               pattern's frame count. Overlapping zones → the brighter one wins.
    //               A single integer for a ramp is a hard edge ([x] ≡ [x,x]).
    //   level + on_ranges   SUGAR for hard-edged zones at one level: [s, e] (inclusive)
    //               ≡ { level, ramp_in:[s,s], ramp_out:[e+1,e+1] }. Kept for existing protocols.
    //   hysteresis  ACCEPTED, WARNED, IGNORED since v0.86 — a ramp of ≥ 2 frames is the
    //               anti-chatter now (a dithering fly just modulates the LED a little).
    //
    // Levels are % of full brightness on the shared BuckPuck curve (ledPercentToMv);
    // fractional % is fine (≈ 24 mV per % at the dim end of the 12-bit DAC). Any
    // non-zero level below LED_MIN_LEVEL_PCT snaps UP to it — below that the
    // driver is in its dead zone and the LED is dark while the log says "on".
    const LED_MIN_LEVEL_PCT = 1;
    // Smallest commanded-voltage change worth a serial command (≈ 3 LSB of the
    // 12-bit 0–5 V DAC). Ramps step ~20 mV per frame at typical levels, so a
    // ramp costs about one AO write per frame; a plateau costs none.
    const LED_MIN_STEP_MV = 4;
    const LED_FRAMES_MAX = 65535; // frames of a pattern file (u16): no index is above this

    // Snap a level (%) into what the LED can actually show: 0 stays dark,
    // (0, LED_MIN_LEVEL_PCT) → LED_MIN_LEVEL_PCT, cap 100, 0.01 % resolution
    // (keeps ramp arithmetic from surfacing 7.999999 in the run log).
    function snapLedLevel(v) {
        const p = Number(v);
        if (!Number.isFinite(p) || p <= 0) return 0;
        if (p < LED_MIN_LEVEL_PCT) return LED_MIN_LEVEL_PCT;
        return Math.round(Math.min(100, p) * 100) / 100;
    }

    // Parse one ramp edge: [a, b] (a → b) or a bare integer x (≡ [x, x]).
    function parseLedRamp(raw, where) {
        const pair = Array.isArray(raw) ? raw : [raw, raw];
        if (pair.length === 1) pair.push(pair[0]);
        if (pair.length !== 2) {
            throw new Error(
                'led_activation.' +
                    where +
                    ' must be [from, to] (or one index), got ' +
                    JSON.stringify(raw)
            );
        }
        const a = toNumber(pair[0], where + '[0]');
        const b = toNumber(pair[1], where + '[1]');
        if (
            !Number.isInteger(a) ||
            !Number.isInteger(b) ||
            Math.min(a, b) < 0 ||
            Math.max(a, b) >= LED_FRAMES_MAX
        ) {
            throw new Error(
                'led_activation.' +
                    where +
                    ' must be integer frame indices from 0 to ' +
                    (LED_FRAMES_MAX - 1) +
                    ', got ' +
                    JSON.stringify(raw)
            );
        }
        return [a, b];
    }

    function parseLedLevel(raw, where, fallback) {
        const v = raw === undefined || raw === '' ? fallback : toNumber(raw, where);
        if (v === undefined) throw new Error('led_activation.' + where + ' is required');
        if (v < 0 || v > 100) {
            throw new Error(
                'led_activation.' + where + ' must be 0..100 %, got ' + JSON.stringify(raw)
            );
        }
        return v;
    }

    // Validate + normalize a raw led_activation spec. Returns
    // { baseline, zones:[{level, ramp_in:[a,b], ramp_out:[c,d]}], level?, on_ranges?, warning? }
    // (on_ranges are ALSO unrolled into `zones`, so the runner has one code path;
    // the sugar keys are echoed for run-log readability), or null when absent.
    // THROWS (clear message) on malformed input so translateCommand turns it into
    // a skip-this-trial {op:'error'} rather than a mid-run failure. Coerces string
    // scalars (YAML) like the rest of the runner.
    function normalizeLedActivation(raw) {
        if (raw === undefined || raw === null || raw === '') return null;
        if (typeof raw !== 'object' || Array.isArray(raw)) {
            throw new Error('led_activation must be a mapping {baseline, zones, level, on_ranges}');
        }
        const baseline = parseLedLevel(raw.baseline, 'baseline', 0);
        // `level` (sugar) defaults to 0 = "never lights" for a bare on_ranges list,
        // exactly as before v0.86; explicit zones each carry their own level.
        const level = raw.level === undefined ? undefined : parseLedLevel(raw.level, 'level', 0);
        const out = { baseline, zones: [] };
        let warning = null;

        if (raw.hysteresis !== undefined && raw.hysteresis !== '' && raw.hysteresis !== null) {
            const h = toNumber(raw.hysteresis, 'led_activation.hysteresis');
            warning =
                'led_activation.hysteresis (' +
                h +
                ') is ignored since Arena Studio v0.86 — use zones with ramp_in/ramp_out of a few frames for chatter-free edges';
        }

        if (raw.on_ranges !== undefined) {
            if (!Array.isArray(raw.on_ranges)) {
                throw new Error('led_activation.on_ranges must be a list of [start, end] pairs');
            }
            const lvl = level === undefined ? 0 : level;
            out.level = lvl;
            out.on_ranges = raw.on_ranges.map((pair, i) => {
                if (!Array.isArray(pair) || pair.length !== 2) {
                    throw new Error(
                        'led_activation.on_ranges[' +
                            i +
                            '] must be a [start, end] pair, got ' +
                            JSON.stringify(pair)
                    );
                }
                let [a, b] = parseLedRamp(pair, 'on_ranges[' + i + ']');
                if (a > b) {
                    const t = a;
                    a = b;
                    b = t;
                } // tolerate a reversed pair
                out.zones.push({ level: lvl, ramp_in: [a, a], ramp_out: [b + 1, b + 1] });
                return [a, b];
            });
        } else if (level !== undefined) {
            out.level = level; // authored without ranges: harmless, echoed
        }

        if (raw.zones !== undefined && raw.zones !== null) {
            if (!Array.isArray(raw.zones)) {
                throw new Error(
                    'led_activation.zones must be a list of {level, ramp_in, ramp_out}'
                );
            }
            raw.zones.forEach((z, i) => {
                const where = 'zones[' + i + ']';
                if (!z || typeof z !== 'object' || Array.isArray(z)) {
                    throw new Error(
                        'led_activation.' + where + ' must be a mapping {level, ramp_in, ramp_out}'
                    );
                }
                if (z.ramp_in === undefined || z.ramp_out === undefined) {
                    throw new Error('led_activation.' + where + ' needs both ramp_in and ramp_out');
                }
                out.zones.push({
                    level: parseLedLevel(z.level, where + '.level', level),
                    ramp_in: parseLedRamp(z.ramp_in, where + '.ramp_in'),
                    ramp_out: parseLedRamp(z.ramp_out, where + '.ramp_out')
                });
            });
        }
        if (warning) out.warning = warning;
        return out;
    }

    // The per-frame level vector (%), length = the pattern's frame count `n`.
    // Zones are unrolled modulo n (each edge index is bumped by n until it is
    // ≥ the previous one, so a > d wraps through frame 0) and written over the
    // baseline; where zones overlap the brighter value wins. With n unknown
    // (null) the vector is sized to the highest authored index + 1 and nothing
    // wraps — the runner calls setModulus() with the controller-resolved count
    // before the first frame is ever applied (startClosedLoop), so that is only
    // the pre-loop placeholder. PURE.
    function buildLedLevelVector(spec, n) {
        const s = spec || { baseline: 0, zones: [] };
        const zones = Array.isArray(s.zones) ? s.zones : [];
        let N = Number.isInteger(n) && n > 0 ? n : 0;
        if (!N) {
            let hi = 0;
            for (const z of zones)
                hi = Math.max(hi, z.ramp_in[0], z.ramp_in[1], z.ramp_out[0], z.ramp_out[1]);
            N = hi + 1;
        }
        const base = snapLedLevel(s.baseline);
        const vec = new Array(N).fill(base);
        const touched = new Array(N).fill(false);
        for (const z of zones) {
            const a = z.ramp_in[0];
            let b = z.ramp_in[1];
            let c = z.ramp_out[0];
            let d = z.ramp_out[1];
            while (b < a) b += N;
            while (c < b) c += N;
            while (d < c) d += N;
            const span = Math.min(d - a, N); // never more than one full turn
            for (let k = 0; k < span; k++) {
                const i = a + k;
                let frac;
                if (i <= b) frac = a === b ? 1 : (i - a) / (b - a);
                else if (i <= c) frac = 1;
                else frac = (d - i) / (d - c);
                const lvl = base + (Number(z.level) - base) * frac;
                const j = i % N;
                vec[j] = touched[j] ? Math.max(vec[j], lvl) : lvl;
                touched[j] = true;
            }
        }
        for (let j = 0; j < N; j++) vec[j] = snapLedLevel(vec[j]);
        return vec;
    }

    // ---- closed-loop bias waveform (LAB-185) ------------------------------
    //
    // A disturbance added to the FicTrac closed loop so the display keeps moving
    // even when the fly is still — the stimulus for disturbance-rejection
    // experiments. Authored as an added rotational VELOCITY (deg/s peak); the
    // BRIDGE integrates it analytically and folds the resulting angle into its
    // heading→frame-index mapping (fictrac-bridge/bridge.py bias_angle_deg).
    // The runner's only job is to validate the spec and push it as bridge config.
    //
    // Spec (on the fictrac plugin's `startClosedLoop` params):
    //   bias_type       'none' | 'constant' | 'sine' | 'square'
    //   bias_amplitude  peak angular velocity, deg/s (negative reverses direction)
    //   bias_frequency  Hz — sine/square only, ignored by constant/none
    const BIAS_TYPES = ['none', 'constant', 'sine', 'square'];

    // Validate + normalize the bias params of a startClosedLoop command. Returns
    // { bias, warning } — `bias` is null when no waveform was authored (so the IR
    // stays byte-identical to the pre-bias shape), `warning` is a string or null.
    // THROWS (clear message) on malformed input so translateCommand turns it into a
    // skip-this-step {op:'error'} rather than a silent no-op at the bridge.
    function normalizeBias(params) {
        const p = params || {};
        if (p.bias_type === undefined || p.bias_type === null || p.bias_type === '') {
            return { bias: null, warning: null };
        }
        const type = String(p.bias_type).trim().toLowerCase();
        if (BIAS_TYPES.indexOf(type) < 0) {
            throw new Error(
                'bias_type must be one of ' +
                    BIAS_TYPES.join('/') +
                    ', got ' +
                    JSON.stringify(p.bias_type)
            );
        }
        if (type === 'none') return { bias: null, warning: null };

        // toNumber coerces string YAML scalars and THROWS on anything non-finite
        // (NaN/Infinity included), which is the non-finite rejection — no extra guard.
        // '' is what a blank designer field yields: treat as unset, like `range` does.
        const amplitude =
            p.bias_amplitude === undefined || p.bias_amplitude === ''
                ? 0
                : toNumber(p.bias_amplitude, 'bias_amplitude');
        const frequency =
            p.bias_frequency === undefined || p.bias_frequency === ''
                ? 0
                : toNumber(p.bias_frequency, 'bias_frequency');

        let warning = null;
        if (type === 'sine' || type === 'square') {
            // 0 Hz is the divide-by-ω case: the bridge would defensively return a 0
            // bias, which looks exactly like "the disturbance didn't work". Fail the
            // step instead, where the author gets told why.
            if (frequency === 0) {
                throw new Error(
                    'bias_frequency must be non-zero for bias_type ' +
                        type +
                        ' (0 Hz has no period — use bias_type constant for a steady drift)'
                );
            }
            // A negative frequency is well-defined but a NO-OP: both waveforms have a
            // cosine velocity, which is even in ω, so f and −f are identical. Run it,
            // but say so — the author probably meant to reverse the direction.
            if (frequency < 0) {
                warning =
                    'bias_frequency ' +
                    frequency +
                    ' Hz is treated as ' +
                    Math.abs(frequency) +
                    ' Hz (the waveform is even in frequency) — negate bias_amplitude to reverse direction';
            }
        }
        return { bias: { type, amplitude, frequency }, warning };
    }

    // Build a STATEFUL evaluator from a (normalized or raw) spec and the pattern's
    // frame count. step(index) returns { level, mv, on, changed } — `changed` is
    // true only when the commanded voltage moved by ≥ LED_MIN_STEP_MV (or crossed
    // dark/lit) since the last value the caller was told to send, so the caller
    // sends one AO command per real change and none on a plateau. prime(mv)
    // records what the caller already put on the wire (the install-time
    // baseline) so the first frame doesn't repeat it. PURE + offline-testable
    // (no bridge, no wire).
    function makeLedActivator(spec, modulus) {
        const s =
            spec && Array.isArray(spec.zones)
                ? spec
                : normalizeLedActivation(spec) || { baseline: 0, zones: [] };
        let vec = buildLedLevelVector(s, modulus);
        let lastMv = null; // last mV handed back as `changed` (≈ what is on the wire)
        const wrap = (index) => {
            const k = Math.round(Number(index));
            if (!Number.isFinite(k)) return null;
            return ((k % vec.length) + vec.length) % vec.length;
        };
        return {
            get modulus() {
                return vec.length;
            },
            get levels() {
                return vec.slice();
            },
            get on() {
                return lastMv != null && lastMv !== LED_OFF_MV;
            },
            // Re-size to the controller-resolved frame count (zones re-unroll).
            setModulus(n) {
                if (Number.isInteger(n) && n > 0 && n !== vec.length)
                    vec = buildLedLevelVector(s, n);
            },
            levelAt(index) {
                const j = wrap(index);
                return j == null ? snapLedLevel(s.baseline) : vec[j];
            },
            prime(mv) {
                lastMv = mv;
            },
            step(index) {
                const level = this.levelAt(index);
                const mv = ledPercentToMv(level);
                let changed;
                if (lastMv == null) changed = true;
                else if ((mv === LED_OFF_MV) !== (lastMv === LED_OFF_MV)) changed = true;
                else changed = Math.abs(mv - lastMv) >= LED_MIN_STEP_MV;
                if (changed) lastMv = mv;
                return { level, mv, on: level > 0, changed };
            }
        };
    }

    /**
     * The wall-clock duration of a condition, in seconds: max(trialParams.duration,
     * sum of wait durations). Mirrors the v3 designer's timeline math; pure so the
     * runner and the timeline preview share ONE definition. Number()-coerces to
     * defend against string YAML scalars. Rounded to ms precision so summed floats
     * don't surface IEEE artifacts (0.74×3 = 2.2199999999999998 → 2.22) in the Run
     * chips / estimate / timeline; the actual arena timing uses each command's own
     * duration (not this), so the rounding is display/estimate-only.
     */
    function conditionDuration(cond) {
        if (!cond || !Array.isArray(cond.commands)) return 0;
        let tp = 0;
        let wait = 0;
        for (const c of cond.commands) {
            if (c && c.type === 'controller' && c.command_name === 'trialParams') {
                tp = Math.max(tp, Number(c.duration) || 0);
            }
            if (c && c.type === 'wait') wait += Number(c.duration) || 0;
        }
        return Math.round(Math.max(tp, wait) * 1000) / 1000;
    }

    /**
     * Count the wire-sending commands in a condition (everything except `wait`,
     * which is a local timer, not a serial round-trip). conditionDuration counts
     * only nominal display/wait time; each of these commands also costs a real
     * `await link.send(...)` round-trip, and across a whole protocol those add up
     * to a drift the duration sum misses. The run estimate multiplies this count
     * by a per-command overhead that the app LEARNS from completed runs (a fixed
     * constant can't fit both command-light and command-heavy protocols). PURE, so
     * it sits alongside conditionDuration as the estimator's other primitive.
     */
    function conditionCommandCount(cond) {
        if (!cond || !Array.isArray(cond.commands)) return 0;
        let n = 0;
        for (const c of cond.commands) if (c && c.type !== 'wait') n++;
        return n;
    }

    /**
     * Flatten an experiment_structure into the ordered list of steps the runner
     * (and the timeline preview) execute: refs, block trials × repetitions, and
     * intertrial (ITI) conditions inserted BETWEEN consecutive trials but NOT after
     * the final trial of the final rep.
     *
     * PURE — takes the parsed `experiment` object, returns { steps, hasRandom }.
     * `opts.shuffle(arr)` (optional) is applied per-rep to a block's trial order
     * when the block has `randomize: true`; the timeline preview passes NO shuffle
     * (nominal order), the run path passes a real shuffle. `opts.conditionDuration`
     * overrides the duration function (defaults to the module's).
     *
     * Step shapes (kind):
     *   ref         { kind, label, conditionName, seqIdx, dur }
     *   block-trial { kind, label, conditionName, seqIdx, blockName, trialIdxInBlock,
     *                 dur, rep, repsTotal, randomize }
     *   iti         { kind, label, conditionName, seqIdx, blockName, dur }
     */
    function flattenStructure(experiment, opts) {
        opts = opts || {};
        const durOf =
            typeof opts.conditionDuration === 'function'
                ? opts.conditionDuration
                : conditionDuration;
        const shuffle = typeof opts.shuffle === 'function' ? opts.shuffle : null;
        const out = { steps: [], hasRandom: false };
        if (
            !experiment ||
            !Array.isArray(experiment.sequence) ||
            !Array.isArray(experiment.conditions)
        ) {
            return out;
        }
        const byName = new Map(experiment.conditions.map((c) => [c.name, c]));
        const steps = out.steps;
        for (let seqIdx = 0; seqIdx < experiment.sequence.length; seqIdx++) {
            const entry = experiment.sequence[seqIdx];
            if (!entry) continue;
            if (entry.kind === 'ref') {
                steps.push({
                    kind: 'ref',
                    label: entry.condition_name,
                    conditionName: entry.condition_name,
                    seqIdx,
                    dur: durOf(byName.get(entry.condition_name))
                });
            } else if (entry.kind === 'block') {
                if (entry.randomize) out.hasRandom = true;
                const reps = entry.repetitions || 1;
                const iti = entry.intertrial ? byName.get(entry.intertrial) : null;
                const baseTrials = Array.isArray(entry.trials) ? entry.trials : [];
                for (let r = 0; r < reps; r++) {
                    // Randomize per-rep only when a shuffle is supplied (the run
                    // path). slice() so the source array is never mutated.
                    const trials =
                        entry.randomize && shuffle ? shuffle(baseTrials.slice()) : baseTrials;
                    for (let t = 0; t < trials.length; t++) {
                        const condName = trials[t];
                        steps.push({
                            kind: 'block-trial',
                            label: condName,
                            conditionName: condName,
                            seqIdx,
                            blockName: entry.name,
                            trialIdxInBlock: t,
                            dur: durOf(byName.get(condName)),
                            rep: r,
                            repsTotal: reps,
                            randomize: !!entry.randomize
                        });
                        const isLastTrialOfFinalRep = r === reps - 1 && t === trials.length - 1;
                        if (entry.intertrial && !isLastTrialOfFinalRep) {
                            steps.push({
                                kind: 'iti',
                                label: 'iti: ' + entry.intertrial,
                                conditionName: entry.intertrial,
                                seqIdx,
                                blockName: entry.name,
                                dur: durOf(iti)
                            });
                        }
                    }
                }
            }
        }
        return out;
    }

    // JSON-safe copy of a bridge 'lost' info for the run record (the summary and the
    // bridge-lost event both serialize into the run log).
    function lostDetail(info) {
        const out = { kind: 'bridge_lost' };
        if (!info || typeof info !== 'object') return out;
        for (const k of ['code', 'reason', 'wasClean', 'apply', 'logFile', 'url', 't']) {
            const v = info[k];
            if (v !== undefined && v !== null && v !== '' && typeof v !== 'object') out[k] = v;
        }
        return out;
    }

    /**
     * Does any condition this sequence runs carry a plugin command that acts through
     * the bridge (FicTrac today)? Losing the bridge mid-run makes every later such
     * step run blind, so ArenaRunner.onBridgeLost stops a run for which this is true.
     * Scans the authored command lists (runtime controls change parameters, never
     * plugin names), each condition once.
     * @param {Array} steps
     * @param {Map} conditionsByName
     * @param {Set<string>|null} bridgePluginNames  plugin instance names routed via the bridge
     * @returns {boolean}
     */
    function sequenceUsesBridge(steps, conditionsByName, bridgePluginNames) {
        if (!bridgePluginNames || typeof bridgePluginNames.has !== 'function') return false;
        if (!bridgePluginNames.size) return false;
        const seen = new Set();
        for (const step of Array.isArray(steps) ? steps : []) {
            const name = step && step.conditionName;
            if (seen.has(name)) continue;
            seen.add(name);
            const cond = conditionsByName && conditionsByName.get(name);
            if (!cond || !Array.isArray(cond.commands)) continue;
            for (const cmd of cond.commands) {
                if (cmd && cmd.type === 'plugin' && bridgePluginNames.has(cmd.plugin_name))
                    return true;
            }
        }
        return false;
    }

    /**
     * The ports (1 | 2) on which the conditions of a trial order set a Digital IO level
     * (`setDigitalOut`, SET_DIGITAL_OUT 0xAA), in ascending order.
     */
    function sequenceDigitalOutPorts(steps, conditionsByName) {
        const ports = new Set();
        const seen = new Set();
        for (const step of Array.isArray(steps) ? steps : []) {
            const name = step && step.conditionName;
            if (seen.has(name)) continue;
            seen.add(name);
            const cond = conditionsByName && conditionsByName.get(name);
            if (!cond || !Array.isArray(cond.commands)) continue;
            for (const cmd of cond.commands) {
                if (!cmd || cmd.type !== 'controller' || cmd.command_name !== 'setDigitalOut')
                    continue;
                const port = Number(cmd.channel);
                if (port === 1 || port === 2) ports.add(port);
            }
        }
        return Array.from(ports).sort();
    }

    // Roles in which the controller refuses a level for Digital IO 1 / 2. A port that is
    // `off` becomes an output with its first level, so it is not in this list.
    const DIO_ROLE_REFUSES_LEVEL = {
        in_trigger: 'a trigger input',
        out_debug_framescan: 'the frame-start output'
    };

    /**
     * The ports of `ports` on which the controller refuses a level now.
     * @param {number[]} ports  sequenceDigitalOutPorts()
     * @param {Array|null} roles  G6Wire.decodeDioRole() of the controller, null = not read
     * @returns {Array<{port:number, role:string, what:string}>} `what` = the role in words
     */
    function digitalOutBlocked(ports, roles) {
        const bad = [];
        for (const port of Array.isArray(ports) ? ports : []) {
            const d = Array.isArray(roles) ? roles[port - 1] : null;
            const what = d && DIO_ROLE_REFUSES_LEVEL[d.role];
            if (what) bad.push({ port, role: d.role, what });
        }
        return bad;
    }

    /**
     * Why a run that sets a level on these ports cannot start, or '' when it can.
     * Arguments as digitalOutBlocked().
     */
    function digitalOutRefusal(ports, roles) {
        const bad = digitalOutBlocked(ports, roles).map(
            (b) => 'Digital IO ' + b.port + ' is ' + b.what
        );
        if (!bad.length) return '';
        return (
            'The run is not started: the protocol sets a level on a port that is not an output (' +
            bad.join(', ') +
            '). The controller refuses such a level. Make the port an output first, in the rig ' +
            'file or with its role control, and start the run again.'
        );
    }

    const stopNotConfirmed = (why) =>
        'the last Stop was not confirmed (' + why + '): the display can still be on';

    /**
     * How a run ended, for the page and its record (`summary`: what runSequence resolves
     * with). Only 'completed' is a clean run.
     */
    function runResult(summary) {
        const errors = summary.errors + ' error' + (summary.errors === 1 ? '' : 's');
        if (summary.refused) return 'not started';
        if (summary.fault) return 'ended by a fault: ' + summary.fault;
        if (summary.bridgeLost) return 'ended: the bridge was lost';
        if (summary.aborted) return 'stopped' + (summary.errors ? ' with ' + errors : '');
        return summary.errors ? 'finished with ' + errors : 'completed';
    }

    /**
     * Translate ONE v3 command into a wire-neutral instruction descriptor (the
     * "command IR"). PURE and wire-free so it is trivially unit-testable; the
     * executor (ArenaRunner.runSequence) maps each `op` to a G6Wire encoder.
     *
     * @param {object} cmd  a v3 command ({type:'controller'|'wait'|'plugin', …})
     * @param {object} [opts]
     * @param {number|null} [opts.patternId]  resolved 1-based SD index for a
     *        trialParams command (null/undefined ⇒ unresolvable ⇒ {op:'error'}).
     * @param {Set<string>} [opts.fictracPluginNames]  plugin names whose class is
     *        FicTracPlugin — such plugin commands become fictrac* ops (else skip).
     * @returns {object} one of:
     *   { op:'trialParams', params, durationSec }
     *   { op:'allOn', range } | { op:'allOff' | 'stopDisplay' }
     *   { op:'setFramePosition', index }            // 0-based frame index (Mode 3)
     *   { op:'setAnalogOut', mv }                    // G6-only, 0–5000 mV (0xA0)
     *   { op:'setDigitalOut', channel, state }       // G6-only, ch 1|2, state 0|1 (0xAA)
     *   { op:'wait', durationSec }
     *   { op:'logMessage', message, level }          // built-in log plugin → bridge log
     *   { op:'fictracConnect' | 'fictracDisconnect' }        // FicTrac bridge lifecycle
     *   { op:'fictracApply', on, coupling, degPerFrame, bias, warning } // start/stop Mode-3 closed-loop
     *          coupling: dimensionless (1 = 1:1); degPerFrame: pitch override or null (rig)
     *          bias: {type, amplitude, frequency} disturbance waveform, or null when
     *          none was authored; stopClosedLoop always carries {type:'none'} to clear it
     *   { op:'skip', reason, plugin_name, command_name }   // other plugin → not driveable
     *   { op:'error', reason }                              // unsupported / malformed
     */
    function translateCommand(cmd, opts) {
        opts = opts || {};
        if (!cmd || !cmd.type) {
            return { op: 'error', reason: 'Malformed command (missing type).' };
        }
        if (cmd.type === 'wait') {
            return { op: 'wait', durationSec: Number(cmd.duration) || 0 };
        }
        if (cmd.type === 'plugin') {
            const pname = cmd.plugin_name || '(unnamed)';
            const cname = cmd.command_name || '(unnamed)';
            const params = cmd.params || {};
            // The built-in `log` plugin is EXECUTED (Decision 6): its message is
            // written to the unified bridge log. Always, independent of fictrac names.
            if (cmd.plugin_name === 'log') {
                return {
                    op: 'logMessage',
                    message: params.message != null ? String(params.message) : '',
                    level: params.level || 'INFO'
                };
            }
            // FicTrac is the first runner-driven device plugin. The caller passes the
            // set of plugin names whose class is FicTracPlugin (opts.fictracPluginNames).
            const fictracNames = opts.fictracPluginNames;
            const isFictrac =
                fictracNames &&
                typeof fictracNames.has === 'function' &&
                fictracNames.has(cmd.plugin_name);
            if (isFictrac) {
                switch (cname) {
                    case 'connect':
                        return { op: 'fictracConnect' };
                    case 'disconnect':
                        return { op: 'fictracDisconnect' };
                    case 'startClosedLoop': {
                        let bias, warning;
                        try {
                            // Validated HERE (not at apply time) so a malformed bias skips
                            // this step via {op:'error'} instead of silently no-op'ing at
                            // the bridge, where it would read as "the disturbance failed".
                            ({ bias, warning } = normalizeBias(params));
                        } catch (e) {
                            return { op: 'error', reason: e.message };
                        }
                        // `gain` (deg/frame) was RETIRED in v0.85. The legacy ±1.8 — the pitch
                        // of every 10-column G6 pattern, i.e. an unambiguous coupling ±1 — is
                        // accepted with a deprecation WARNING (37 course protocols carried it on
                        // the day this shipped); any other value meant a fractional coupling
                        // that jumped once per revolution, so it is refused with the recipe.
                        let legacyWarning = null;
                        let legacyCoupling = null;
                        if (
                            params.gain !== undefined &&
                            params.gain !== null &&
                            params.gain !== ''
                        ) {
                            const g = Number(params.gain);
                            if (Number.isFinite(g) && Math.abs(Math.abs(g) - 1.8) < 1e-9) {
                                legacyCoupling = g > 0 ? 1 : -1;
                                legacyWarning =
                                    'startClosedLoop.gain ' +
                                    g +
                                    ' is retired (v0.85) — running as coupling ' +
                                    legacyCoupling +
                                    '. Replace it with `coupling: ' +
                                    legacyCoupling +
                                    '` (the display pitch now comes from the rig).';
                            } else {
                                const approx =
                                    Number.isFinite(g) && g
                                        ? Math.round((1.8 / g) * 100) / 100
                                        : '?';
                                return {
                                    op: 'error',
                                    reason:
                                        'startClosedLoop.gain (' +
                                        JSON.stringify(params.gain) +
                                        ') was retired in Studio v0.85: the display pitch now comes from the rig ' +
                                        '(360 / azimuth px; override with deg_per_frame) and the closed-loop ' +
                                        'strength is `coupling` (1 = the display follows the ball 1:1, -1 = ' +
                                        'reversed, 0.75 / 1.25 = under / over; this gain ≈ coupling ' +
                                        approx +
                                        '). Replace `gain` with `coupling`.'
                                };
                            }
                        }
                        const coupling =
                            params.coupling === undefined ||
                            params.coupling === null ||
                            params.coupling === ''
                                ? legacyCoupling !== null
                                    ? legacyCoupling
                                    : Number.isFinite(Number(opts.defaultCoupling))
                                      ? Number(opts.defaultCoupling)
                                      : 1
                                : Number(params.coupling);
                        if (!Number.isFinite(coupling)) {
                            return {
                                op: 'error',
                                reason:
                                    'coupling is not a number: ' + JSON.stringify(params.coupling)
                            };
                        }
                        const dpfRaw = params.deg_per_frame;
                        const degPerFrame =
                            dpfRaw === undefined || dpfRaw === null || dpfRaw === ''
                                ? null
                                : Number(dpfRaw);
                        if (
                            degPerFrame !== null &&
                            !(Number.isFinite(degPerFrame) && degPerFrame > 0)
                        ) {
                            return {
                                op: 'error',
                                reason:
                                    'deg_per_frame must be a positive number, got ' +
                                    JSON.stringify(dpfRaw)
                            };
                        }
                        // DEPRECATED explicit START POSITION (0-based frame, v0.89). Since v0.91
                        // the epoch opens at the condition's trialParams frame_index (see the
                        // fictracApply case in _runIR), so this is redundant; still accepted
                        // for protocols written for v0.89, and it wins (with a warning) when it
                        // disagrees with frame_index.
                        const sfRaw = params.start_frame;
                        let startFrame = null;
                        if (sfRaw !== undefined && sfRaw !== null && sfRaw !== '') {
                            const sf = Number(sfRaw);
                            if (!Number.isInteger(sf) || sf < 0) {
                                return {
                                    op: 'error',
                                    reason:
                                        'start_frame must be a non-negative integer frame index, got ' +
                                        JSON.stringify(sfRaw)
                                };
                            }
                            startFrame = sf;
                        }
                        return {
                            op: 'fictracApply',
                            on: true,
                            coupling,
                            startFrame, // null = open the epoch at the trialParams frame_index
                            degPerFrame, // null = use the rig-derived pitch the caller supplies
                            // ALWAYS carry a bias, `{type:'none'}` when none was
                            // authored — same reasoning as `range` in buildTrialParams:
                            // every closed-loop epoch must be self-describing. Sending
                            // nothing would leave whatever the bridge still had
                            // installed (a previous condition's waveform, or a stale
                            // one from an aborted run) silently driving this trial.
                            bias: bias || { type: 'none' },
                            warning: [legacyWarning, warning].filter(Boolean).join(' · ') || null
                        };
                    }
                    case 'stopClosedLoop':
                        // Clear the bias too: the bridge integrates from its own phase
                        // clock, so a waveform left installed would keep accumulating into
                        // the frame index through every following trial.
                        return { op: 'fictracApply', on: false, bias: { type: 'none' } };
                    default:
                        return {
                            op: 'skip',
                            reason: 'unknown fictrac command "' + cname + '"',
                            plugin_name: pname,
                            command_name: cname
                        };
                }
            }
            // Device connectors (LAB-303): plugins the BRIDGE drives on the runner's behalf
            // (connector_command → connector_reply). opts.connectorPluginNames maps a plugin
            // INSTANCE name → connector id ('bias' for BiasPlugin). The command goes through
            // as written — the bridge / device node validates it and answers ok | error |
            // unknown; `timeout_s` in params (optional) bounds the wait (LAB-303 semantics).
            const connectors = opts.connectorPluginNames;
            const connector =
                connectors && typeof connectors.get === 'function'
                    ? connectors.get(cmd.plugin_name)
                    : null;
            if (connector) {
                const tS = Number(params.timeout_s);
                return {
                    op: 'connectorCommand',
                    connector,
                    plugin_name: pname,
                    command_name: cname,
                    params: params && typeof params === 'object' ? params : {},
                    timeoutS: Number.isFinite(tS) && tS > 0 ? tS : null
                };
            }
            // Any other plugin: skipped-with-warning (unchanged — the browser can't
            // drive arbitrary MATLAB-side plugins).
            return {
                op: 'skip',
                reason: 'plugin command (the browser cannot drive plugins)',
                plugin_name: pname,
                command_name: cname
            };
        }
        if (cmd.type === 'controller') {
            const name = cmd.command_name;
            if (name === 'trialParams') {
                if (opts.patternId === undefined || opts.patternId === null) {
                    return {
                        op: 'error',
                        reason:
                            'No SD pattern index for trialParams pattern "' +
                            (cmd.pattern || '(empty)') +
                            '" — not in the active set and no usable pattern_ID.'
                    };
                }
                let params, ledActivation;
                try {
                    params = buildTrialParams(cmd, { patternId: opts.patternId });
                    // Validate here (not at apply time) so a malformed spec
                    // skips this trial via {op:'error'} instead of throwing
                    // inside the async 'applied' handler mid-run.
                    ledActivation = normalizeLedActivation(cmd.led_activation);
                } catch (e) {
                    return { op: 'error', reason: e.message };
                }
                const ir = {
                    op: 'trialParams',
                    params,
                    durationSec: Number(cmd.duration) > 0 ? Number(cmd.duration) : 0,
                    // Only Mode 3 has a host-visible live index to gate on; carry
                    // the spec regardless and let the runner apply it when mode===3.
                    ledActivation: ledActivation || null
                };
                // A deprecated-but-tolerated key (hysteresis) runs, with a warning
                // the run log keeps (same {phase:'warn'} path as startClosedLoop).
                if (ledActivation && ledActivation.warning) ir.warning = ledActivation.warning;
                return ir;
            }
            if (name === 'allOn') {
                // Without a range: the one the controller holds for All On.
                try {
                    return { op: 'allOn', range: optionalRange(commandRange(cmd)) };
                } catch (e) {
                    return { op: 'error', reason: e.message };
                }
            }
            if (name === 'allOff') return { op: 'allOff' };
            if (name === 'stopDisplay') return { op: 'stopDisplay' };
            if (name === 'setPositionX') {
                // Mode-3 frame jump: posX is a 0-based frame index → 0x70.
                const index = Number(cmd.posX);
                return { op: 'setFramePosition', index: Number.isFinite(index) ? index : 0 };
            }
            if (name === 'setAnalogOut') {
                // G6-only: drive BNC J27 DAC (SET_AO_VOLTAGE 0xA0), 0–5000 mV.
                const mv = Number(cmd.mv);
                if (!Number.isInteger(mv) || mv < 0 || mv > 5000) {
                    return {
                        op: 'error',
                        reason:
                            'setAnalogOut mv must be an integer 0–5000 (millivolts), got ' +
                            JSON.stringify(cmd.mv)
                    };
                }
                return { op: 'setAnalogOut', mv };
            }
            if (name === 'ledDrive') {
                // BuckPuck LED driver on the AO line: percent (0..100, % of full
                // brightness) → control voltage (mV) via the datasheet curve, then
                // reuse the setAnalogOut IR (SET_AO_VOLTAGE 0xA0). Instantaneous.
                const pct = Number(cmd.percent);
                if (!Number.isFinite(pct) || pct < 0 || pct > 100) {
                    return {
                        op: 'error',
                        reason:
                            'ledDrive percent must be a number 0–100, got ' +
                            JSON.stringify(cmd.percent)
                    };
                }
                // ledPercent rides along so the scope can label the LED box with
                // the commanded % (the mv is the inverted BuckPuck control voltage).
                return { op: 'setAnalogOut', mv: ledPercentToMv(pct), ledPercent: pct };
            }
            if (name === 'setDigitalOut') {
                // G6-only: drive the "Digital IO 1/2 (5V)" BNCs (J3/J4) as TTL outputs
                // (SET_DIGITAL_OUT 0xAA; channel == board silkscreen number).
                const channel = Number(cmd.channel);
                const state = Number(cmd.state);
                if (channel !== 1 && channel !== 2) {
                    return {
                        op: 'error',
                        reason:
                            'setDigitalOut channel must be 1 (DO1/J3) or 2 (DO2/J4), got ' +
                            JSON.stringify(cmd.channel)
                    };
                }
                if (state !== 0 && state !== 1) {
                    return {
                        op: 'error',
                        reason:
                            'setDigitalOut state must be 0 (LOW) or 1 (HIGH), got ' +
                            JSON.stringify(cmd.state)
                    };
                }
                return { op: 'setDigitalOut', channel, state };
            }
            return {
                op: 'error',
                reason:
                    'Unsupported controller command "' +
                    (name || '(unnamed)') +
                    '" — not in the G6 runner palette ' +
                    '(trialParams/allOn/allOff/stopDisplay/setPositionX).' +
                    (name === 'setColorDepth'
                        ? ' setColorDepth maps to SWITCH_GRAYSCALE 0x06, which is dropped on G6 ' +
                          '(color depth is a .pat/SD-header property, not a runtime command).'
                        : '')
            };
        }
        return { op: 'error', reason: 'Unknown command type "' + cmd.type + '".' };
    }

    // ---- timing model (interim host-side) -------------------------------

    /**
     * TIMING MODEL — host-side (firmware issue
     * reiserlab/LED-Display_G6_Firmware_Arena#4). The controller can end a trial by
     * itself, but it then goes dark at that moment, and protocols are written for a
     * pattern that plays until the next command (buildTrialParams has the details). So
     * the browser holds the trial's display time. IMPORTANT: a trialParams display OVERLAPS the condition's `wait`
     * commands (the controller loops the pattern autonomously while the host waits),
     * so the trial duration is NOT added to the waits. runSequence sleeps the waits
     * as they occur, then calls this ONCE per condition to "top up" only the
     * remainder — `max(trialDuration, sum(waits)) - sum(waits)` — giving a
     * wall-clock of `max(trialDuration, sum(waits))`, matching conditionDuration /
     * the timeline. (Sleeping per trialParams AND per wait double-counted — the bug
     * this model fixes.)
     *
     * SWAP POINT: once the controller signals the end of a trial, replace this with a function that AWAITS
     * the controller's run-complete event instead of sleeping — or inject
     * `opts.timing` into runSequence. Nothing else in the runner changes.
     * The wire-side duration exists in the encoder, but buildTrialParams PINS
     * it to 0 (compat — see its doc block): the two must flip together. When
     * this function is replaced with an await-run-complete implementation,
     * also pass cmd.duration through in buildTrialParams so the controller
     * actually times the trial.
     *
     * Best-effort: a slept/closed tab won't fire the timer, so STOP/abort is the
     * primary control.
     *
     * @param {number} remainderSec               trial time left after the waits (0 ⇒ none)
     * @param {function(number):Promise} sleep     abort-aware sleep(ms)
     */
    async function hostSideTrialEnd(remainderSec, sleep) {
        await sleep((Number(remainderSec) || 0) * 1000);
    }

    // ---- throttle-proof host-side wait timer ------------------------------
    //
    // A page setTimeout is throttled once the tab is hidden or the window is
    // occluded: Chrome aligns it to 1 s ticks (1 min after 5 min hidden). On the
    // Bergamo 2P rig (2026-10-16) every host-timed 3 s step ran 4.00 s while the
    // operator worked in ScanImage over the Studio window. Dedicated Workers are
    // not throttled, so the wait is armed in a Worker built from an inline blob
    // URL (no extra file — this module must stay a classic <script src>). A page
    // setTimeout is armed beside it as a backstop and whichever fires first wins,
    // so the Worker path is never worse than the old behavior. Where Worker /
    // Blob / URL are missing (Node tests, old engines) or the Worker fails, the
    // setTimeout alone runs, exactly as before.
    const SLEEP_WORKER_SRC =
        'var t={};' +
        'self.onmessage=function(e){var d=e.data;' +
        "if(d.op==='set'){t[d.id]=setTimeout(function(){delete t[d.id];self.postMessage(d.id)},d.ms)}" +
        "else if(d.op==='clear'){clearTimeout(t[d.id]);delete t[d.id]}};";

    /** A wait that overshoots its request by more than this is reported as a 'warn' event. */
    const SLEEP_LATE_WARN_MS = 250;

    /**
     * Build a wait timer: set(ms, cb) → handle, clear(handle). `kind` says which
     * mechanism is live ('worker' | 'timeout'); `lastError` why the Worker was
     * dropped, if it was. `deps` lets tests inject a fake Worker / Blob / URL /
     * setTimeout; by default the globals are used.
     * @param {{Worker?:function, Blob?:function, URL?:object, setTimeout?:function, clearTimeout?:function}} [deps]
     */
    function createSleepTimer(deps) {
        deps = deps || {};
        const g = typeof globalThis !== 'undefined' ? globalThis : {};
        const WorkerCtor = deps.Worker !== undefined ? deps.Worker : g.Worker;
        const BlobCtor = deps.Blob !== undefined ? deps.Blob : g.Blob;
        const URLObj = deps.URL !== undefined ? deps.URL : g.URL;
        const setT = deps.setTimeout || setTimeout;
        const clearT = deps.clearTimeout || clearTimeout;
        let worker = null;
        let workerState = 'unset'; // 'unset' | 'ready' | 'unavailable'
        let lastError = null;
        let nextId = 1;
        const pending = new Map(); // id → { cb, backstop, inWorker }

        function dropWorker(reason) {
            // The backstop timeouts already cover every pending wait — nothing is lost.
            if (worker) {
                try {
                    worker.terminate();
                } catch (_) {
                    /* ignore */
                }
            }
            worker = null;
            workerState = 'unavailable';
            lastError = reason ? String(reason.message || reason) : 'worker failed';
        }
        function fire(id) {
            const p = pending.get(id);
            if (!p) return; // the other arm fired first, or clear() won
            pending.delete(id);
            if (p.backstop !== null) clearT(p.backstop);
            if (p.inWorker && worker) {
                try {
                    worker.postMessage({ op: 'clear', id });
                } catch (_) {
                    /* ignore */
                }
            }
            p.cb();
        }
        function ensureWorker() {
            if (workerState !== 'unset') return;
            const ok =
                typeof WorkerCtor === 'function' &&
                typeof BlobCtor === 'function' &&
                URLObj &&
                typeof URLObj.createObjectURL === 'function';
            if (!ok) {
                workerState = 'unavailable';
                lastError = 'Worker/Blob/URL unavailable';
                return;
            }
            try {
                const url = URLObj.createObjectURL(
                    new BlobCtor([SLEEP_WORKER_SRC], { type: 'text/javascript' })
                );
                const w = new WorkerCtor(url);
                w.onmessage = (e) => fire(e && e.data);
                w.onerror = (e) => dropWorker(e || 'worker error');
                worker = w;
                workerState = 'ready';
            } catch (e) {
                dropWorker(e);
            }
        }
        return {
            set(ms, cb) {
                ensureWorker();
                const id = nextId++;
                const p = { cb, backstop: null, inWorker: false };
                pending.set(id, p);
                p.backstop = setT(() => fire(id), ms);
                if (worker) {
                    try {
                        worker.postMessage({ op: 'set', id, ms });
                        p.inWorker = true;
                    } catch (e) {
                        dropWorker(e);
                    }
                }
                return id;
            },
            clear(id) {
                const p = pending.get(id);
                if (!p) return;
                pending.delete(id);
                if (p.backstop !== null) clearT(p.backstop);
                if (p.inWorker && worker) {
                    try {
                        worker.postMessage({ op: 'clear', id });
                    } catch (_) {
                        /* ignore */
                    }
                }
            },
            get kind() {
                ensureWorker();
                return worker ? 'worker' : 'timeout';
            },
            get lastError() {
                return lastError;
            },
            get pendingCount() {
                return pending.size;
            },
            /** Tests only: tear the Worker down (pending waits keep their backstop). */
            dispose() {
                if (worker) dropWorker('disposed');
            }
        };
    }

    let _sharedSleepTimer = null;
    /** The page-wide wait timer (one Worker per page, created on first use). */
    function sleepTimer() {
        if (!_sharedSleepTimer) _sharedSleepTimer = createSleepTimer();
        return _sharedSleepTimer;
    }

    // ---- run-state machine ----------------------------------------------

    /**
     * Owns one active run at a time — either a single-trial dry-run (start) or a
     * whole flattened sequence (runSequence). A double-click can't queue two runs
     * because both reject while active.
     *
     * STOP is best-effort: a closed/slept tab won't fire the auto-stop timer or the
     * host-side trial timing, so manual stop() is the primary mechanism. stop() sets
     * an abort flag the sequence loop checks before every step and every command,
     * and resolves any in-progress host-side wait immediately so STOP halts promptly.
     */
    // What belongs to ONE run, so that a run which is stopped or replaced while it waits for
    // something cannot be taken for the one after it. `stopped`: it sends nothing more.
    const newRun = () => ({
        stopped: false, // stop(), fault(), a lost bridge or port
        stopping: null, // the Stop of stop(): a promise of its reply
        fault: null, // set by fault() / a timed-out wire command
        faultDetail: null,
        bridgeLost: null // the bridge's 'lost' info
    });

    class ArenaRunner {
        /**
         * @param {object} link  { send(command) → Promise of a reply, connected }: the session
         * @param {object} [wire] the G6Wire module (default: the page's)
         * @param {object} [bridge] a FicTracBridgeClient-like object (connect/disconnect/
         *        setApply/setConfig/log). Optional — only needed to execute fictrac
         *        plugin commands; without it those ops degrade to a logged note.
         */
        constructor(link, wire, bridge) {
            this._link = link;
            this._wire = wire || Wire;
            this._bridge = bridge || null;
            this._active = false;
            this._timer = null; // single-trial auto-stop timer
            this._conditionName = null;
            this._lastResponse = null;
            this._run = newRun(); // the run that is active, or the last one
            this._sleepTimer = null; // in-progress host-side wait (a sleepTimer() handle)
            this._sleepResolve = null; // resolver for the in-progress wait
            this._timerImpl = null; // tests: a createSleepTimer() to use instead of the shared one
            this._ledActivator = null; // active conditional-LED evaluator (Mode 3)
            this._ledUnsub = null; // bridge 'applied' unsubscribe for the above
            this._summary = null; // counts of the sequence that runs
            this._emit = null; // current run's status emit (for async LED events)
            this._bridgeRequired = false; // this run's record lives on the bridge (recorded runs)
            this._bridgeDependent = false; // this run has steps that act through the bridge
        }

        get active() {
            return this._active;
        }

        get conditionName() {
            return this._conditionName;
        }
        get lastResponse() {
            return this._lastResponse;
        }

        /**
         * Send trialParams and (optionally) arm an auto-stop after durationSec.
         * @param {object} a
         * @param {object} a.params         encodeTrialParams() argument object
         * @param {number} [a.durationSec]  auto-stop after this many seconds (>0)
         * @param {string} [a.conditionName]
         * @param {function} [a.onStatus]   status callback (phase events)
         * @returns {Promise<object|null>}  the decoded response (or null)
         */
        async start(a) {
            a = a || {};
            if (this._active) {
                throw new Error('A run is already active — stop it first.');
            }
            if (!a.params) {
                throw new Error('ArenaRunner.start requires { params }.');
            }
            const emit = (s) => {
                if (typeof a.onStatus === 'function') a.onStatus(s);
            };
            this._emit = emit; // for async side-effects (LED activation on 'applied')

            this._active = true;
            const run = (this._run = newRun());
            // A status callback can stop or replace this run too.
            const over = () => run.stopped || this._run !== run;
            this._conditionName = a.conditionName || null;
            this._bridgeRequired = false; // a single trial depends on the bridge only via apply
            this._bridgeDependent = false;

            let resp;
            try {
                emit({ phase: 'sending', conditionName: this._conditionName, params: a.params });
                if (over()) return null;
                resp = await this._link.send(this._wire.encodeTrialParams(a.params));
            } catch (e) {
                // Stopped meanwhile: that Stop went out behind the trial.
                if (over()) throw e;
                this._clear();
                // The reply was lost, and perhaps only the reply: the trial can be running.
                if (this._link.connected) {
                    try {
                        await this._link.send(this._wire.encodeStop());
                    } catch (_) {
                        /* the error below says what happened first */
                    }
                }
                emit({ phase: 'error', error: e });
                throw e;
            }

            // Stopped, or replaced by another run, while the trial waited for its reply: no
            // timer and no "running" for it.
            if (over()) return resp;
            this._lastResponse = resp;

            if (!resp.ok) {
                // controller refused the command — nothing is running
                this._clear();
                emit({
                    phase: 'rejected',
                    response: resp,
                    controllerText: this._wire.refusalText(resp)
                });
                return resp;
            }

            emit({ phase: 'running', response: resp, conditionName: this._conditionName });
            if (over()) return resp;

            const ms = Number(a.durationSec) > 0 ? Number(a.durationSec) * 1000 : 0;
            if (ms > 0) {
                this._timer = setTimeout(async () => {
                    if (over()) return;
                    this._timer = null;
                    let why;
                    try {
                        const reply = await this.stop();
                        if (reply && reply.ok) {
                            emit({ phase: 'auto-stopped' });
                            return;
                        }
                        why = reply ? 'status ' + reply.status : 'not connected';
                    } catch (e) {
                        why = e.message;
                    }
                    emit({ phase: 'error', reason: stopNotConfirmed(why) });
                }, ms);
            }
            return resp;
        }

        /**
         * Stop the active run: raise the abort flag, resolve any in-progress
         * host-side wait, clear the auto-stop timer, mark inactive, and send STOP if
         * the link is connected. Idempotent and NOT import-mode-guarded by the
         * UI — a run must remain stoppable. The sequence loop, if running, observes
         * the abort flag and unwinds (its own finally also sends STOP — harmless).
         * @returns {Promise<object|null>} the STOP response (or null if offline)
         */
        async stop() {
            const run = this._run;
            const before = run.stopping;
            run.stopped = true;
            this._resolveSleep();
            if (this._timer) {
                clearTimeout(this._timer);
                this._timer = null;
            }
            this._active = false;
            this._conditionName = null;
            this._clearLedActivator(true); // the Stop below sets Analog Out
            this._disarmClosedLoop(); // stop streaming frames + clear any bias waveform
            this._emit = null;
            // Who was told "LED off" above can have sent the Stop already.
            if (run.stopping !== before) return run.stopping;
            if (!this._link.connected) return null;
            run.stopping = this._link.send(this._wire.encodeStop());
            return run.stopping;
        }

        /** Public abort-without-STOP. Aborts a running sequence and unblocks its
         *  current host-side wait WITHOUT sending a STOP frame — for use when the
         *  link is already gone (involuntary disconnect / link error), where a
         *  STOP send would only error (the session calls this at a lost connection). */
        abort() {
            this._clear();
        }

        /**
         * External FAULT (firmware #50): the closed-loop bridge client saw repeated
         * 0x70 timeouts, or some other watcher decided the controller is gone.
         * Records the reason, emits a `fault` status event into the current run,
         * then unwinds like abort() (wakes the host-side wait, disarms closed loop,
         * NO STOP send here — the sequence's finally still tries a best-effort
         * STOP and records whether it was acked). The terminal `aborted` event's
         * summary carries `fault`, which the run-log adapter turns into the
         * CONTROLLER_FAULT outcome (never ABORTED_BY_USER).
         * @param {string} [reason='controller_unresponsive']
         * @param {object} [detail] JSON-safe context (failures, window, lastError…)
         */
        fault(reason, detail) {
            const run = this._run;
            run.fault = reason || 'controller_unresponsive';
            run.faultDetail = detail && typeof detail === 'object' ? detail : null;
            if (this._emit) {
                try {
                    this._emit({
                        phase: 'fault',
                        reason: run.fault,
                        detail: run.faultDetail
                    });
                } catch (_) {
                    /* a status sink must not break the unwind */
                }
            }
            this._clear();
        }

        /** The fault reason of the current/last run, or null. */
        get faultReason() {
            return this._run.fault;
        }

        /**
         * The bridge WebSocket dropped (FicTracBridgeClient 'lost' — the session calls
         * this). Decides what the active run does:
         *   - 'aborted'   the run needs the bridge — a closed loop was applying, a later
         *                 step acts through the bridge (a FicTrac plugin), or the run's
         *                 record lives on it (`bridgeRequired`, recorded runs) → bridgeLost()
         *   - 'continued' a test run that needs nothing from the bridge: it keeps going,
         *                 with a 'bridge-lost' event so the transcript says logging stopped
         *   - 'idle'      no run is active
         * @param {object} [info] the client's 'lost' info ({code, apply, logFile, …})
         * @returns {'aborted'|'continued'|'idle'}
         */
        onBridgeLost(info) {
            if (!this._active) return 'idle';
            const apply = !!(info && info.apply);
            if (apply || this._bridgeDependent || this._bridgeRequired) {
                this.bridgeLost(info);
                return 'aborted';
            }
            if (this._emit) {
                try {
                    this._emit({
                        phase: 'bridge-lost',
                        reason: 'bridge_lost',
                        action: 'continued',
                        detail: lostDetail(info)
                    });
                } catch (_) {
                    /* a status sink must not break the caller */
                }
            }
            return 'continued';
        }

        /**
         * End the active run because the bridge is gone. Records the loss (the terminal
         * summary carries `bridgeLost`, which the run log turns into the BRIDGE_LOST
         * outcome — never ABORTED_BY_USER, never a controller fault), emits a
         * `bridge-lost` status event, then takes the ordinary stop() path: the serial
         * link is healthy, so the display gets a real STOP, the LED goes off and the
         * closed loop is disarmed, exactly as for an operator STOP.
         * @param {object} [info] the client's 'lost' info
         * @returns {Promise} the stop() result (never rejects)
         */
        bridgeLost(info) {
            const run = this._run;
            run.bridgeLost = lostDetail(info);
            if (this._emit) {
                try {
                    this._emit({
                        phase: 'bridge-lost',
                        reason: 'bridge_lost',
                        action: 'stopped',
                        detail: run.bridgeLost
                    });
                } catch (_) {
                    /* a status sink must not break the stop */
                }
                // Who was told can have stopped or replaced the run: one Stop is enough.
                if (run.stopping || this._run !== run)
                    return Promise.resolve(run.stopping).catch(() => null);
            }
            return this.stop().catch(() => null);
        }

        /** The bridge-loss record of the current/last run, or null. */
        get bridgeLostInfo() {
            return this._run.bridgeLost;
        }

        /** Clear run-state without sending STOP (used on disconnect/error). Also
         *  aborts a running sequence and unblocks its current wait. */
        _clear() {
            this._run.stopped = true;
            this._resolveSleep();
            if (this._timer) {
                clearTimeout(this._timer);
                this._timer = null;
            }
            this._active = false;
            this._conditionName = null;
            this._clearLedActivator(true); // the port is gone, or a Stop follows
            this._disarmClosedLoop(); // bridge-side, so it still works with no link
            this._emit = null;
        }

        /**
         * Tear down the FicTrac closed loop: force the shared bridge's apply OFF AND
         * clear any bias waveform (idempotent, never throws). Called at sequence start,
         * at sequence end/abort, from stop() and on disconnect — `stopClosedLoop` only
         * runs on the happy path, and a mid-trial STOP used to leave the bridge (a)
         * still streaming SET_FRAME_POSITION at the arena, so a stale apply=true from
         * Console use or an aborted run drove frames into the next run's non-Mode-3
         * steps, and (b) integrating a disturbance whose phase clock kept running, so
         * the NEXT run inherited a stale, already-drifted bias.
         *
         * Bridge-only (WebSocket), so it is safe even when the serial link is gone —
         * which is exactly the _clear()/abort() case. Best-effort: a dead bridge
         * socket must never break teardown.
         *
         * The bias is cleared only when the CLIENT has one installed, so a bias set
         * on the bridge's own CLI (--bias-type) survives a run rather than being
         * silently stomped by it.
         */
        _disarmClosedLoop() {
            const b = this._bridge;
            if (!b) return;
            try {
                if (typeof b.setApply === 'function') b.setApply(false);
                if (b.bias && b.bias.type !== 'none' && typeof b.setConfig === 'function') {
                    b.setConfig({ bias: { type: 'none' } });
                }
            } catch (_) {
                /* best-effort */
            }
        }

        // ---- conditional LED activation (install / teardown) --------------
        // Installed by a Mode-3 trialParams carrying led_activation; driven by
        // the bridge's per-frame 'applied' event; sends SET_AO_VOLTAGE whenever
        // the zone level vector moves the commanded voltage by ≥ LED_MIN_STEP_MV
        // (hard edges = one send per crossing; ramps ≈ one per frame while
        // ramping; plateaus = none). Superseded by the next trialParams, and
        // cleared by allOff / stopDisplay, sequence end, stop(), and disconnect.
        // `modulus` is the pattern's frame count when the caller already knows
        // it; startClosedLoop re-sizes via setModulus() once the controller says.
        _installLedActivator(spec, modulus) {
            const run = this._run;
            this._clearLedActivator();
            if (run.stopped || this._run !== run) return; // by who was told "LED off"
            if (!spec || !this._bridge || typeof this._bridge.on !== 'function') return;
            const act = makeLedActivator(spec, modulus);
            this._ledActivator = act;
            this._ledPending = null;
            // Deterministic start state: the baseline level (dark when 0). Prime
            // the activator with it so the first applied frame on the baseline
            // doesn't repeat the send.
            const baseLevel = act.levelAt(null);
            const baseMv = ledPercentToMv(baseLevel);
            act.prime(baseMv);
            this._ledSentMv = baseMv; // what is on the wire (drain skips a no-op re-send)
            const emit = this._emit;
            const baseSent = this._sendLed(baseMv);
            // A lit baseline (baseline > 0, or a zone covering every frame — e.g. the
            // course "uniform heat" baseline/probe trials) is the LED turning ON at
            // trial start. Nothing later "changes", so without this event the scope's
            // LED box and the run log would never show the LED on at all (rig03,
            // 2026-09-23). index null = not tied to an applied frame.
            // Told when the controller has taken it.
            if (baseLevel > 0 && emit)
                baseSent.then((taken) => {
                    if (taken && this._ledActivator === act)
                        emit({
                            phase: 'led-activation',
                            on: true,
                            index: null,
                            ledPercent: baseLevel,
                            mv: baseMv,
                            baseline: true
                        });
                });
            // on() returns an unsubscribe fn.
            this._ledUnsub = this._bridge.on('applied', (index) => {
                if (this._ledActivator !== act) return; // superseded — ignore late events
                const r = act.step(index);
                // Latest-wins: a newer level supersedes one still waiting for the link.
                if (r.changed) this._ledPending = { mv: r.mv, level: r.level, on: r.on, index };
                this._drainLed();
            });
        }

        /**
         * Single-flight sender for the LED level. Yields to the stimulus: while the
         * bridge client holds a frame it is about to send (`hasPending`), the AO
         * write waits for the next 'applied' event instead of queueing ahead of
         * that SET_FRAME_POSITION on the serial link (protects the per-frame
         * `req_age_us` budget). One 'led-activation' status per send — the run
         * log gets WHEN each level took effect (analysis provenance).
         */
        async _drainLed() {
            if (this._ledInFlight) return;
            this._ledInFlight = true;
            try {
                while (this._ledPending && this._ledActivator) {
                    if (this._bridge && this._bridge.hasPending) return; // re-entered on the next 'applied'
                    const p = this._ledPending;
                    this._ledPending = null;
                    // A change that was superseded straight back to the level already
                    // on the wire (dark→lit→dark while yielding) is not worth a write.
                    if (p.mv === this._ledSentMv) continue;
                    this._ledSentMv = p.mv;
                    const act = this._ledActivator;
                    const emit = this._emit;
                    const taken = await this._sendLed(p.mv);
                    if (taken && emit && this._ledActivator === act) {
                        emit({
                            phase: 'led-activation',
                            on: p.on,
                            index: p.index,
                            ledPercent: p.level,
                            mv: p.mv
                        });
                    }
                }
            } finally {
                this._ledInFlight = false;
            }
        }
        // ---- closed-loop frame modulus -------------------------------------
        /**
         * The frame count of the Mode-3 pattern this closed-loop epoch will steer —
         * the modulus the bridge wraps every streamed index with. Two sources, in
         * order:
         *
         *   1. `acc.fictracFrames`, from the caller's `resolvePatternFrames` hook.
         *      In the Studio that reads a `.pat` header the page has already parsed,
         *      which in practice means ONLY the pattern whose Console thumbnail was
         *      rendered — every other pattern comes back null (the SD listing carries
         *      filenames, not frame counts). So this is a fast path, never a guarantee.
         *   2. GET_PATTERN_INFO (0x88) against the controller, which reports the
         *      authoritative `frameCount` for any 1-based SD index. Same query the
         *      Console's Mode-3 "Load" does to bound its stepper. Cached per pattern
         *      index for the life of the runner: the card can't change under us
         *      mid-run, and a closed-loop condition repeated across blocks must not
         *      pay a serial round-trip every repetition.
         *
         * Returns a positive integer, or null when neither source can answer (offline,
         * no Mode-3 trialParams in the condition, or a controller that won't say) —
         * which the caller MUST treat as "do not start the loop".
         */
        async _resolveFrameModulus(acc) {
            const known = Number(acc && acc.fictracFrames);
            if (Number.isFinite(known) && known > 0) return Math.round(known);
            const pat = acc && acc.fictracPatternId;
            if (!Number.isInteger(pat) || pat < 1) return null;
            if (!this._frameCountCache) this._frameCountCache = new Map();
            if (this._frameCountCache.has(pat)) return this._frameCountCache.get(pat);
            let frames = null;
            if (this._link.connected) {
                try {
                    const resp = await this._link.send(this._wire.encodeGetPatternInfo(pat), {
                        timeoutMs: 2000
                    });
                    const info = this._wire.decodePatternInfo(resp);
                    const n = info && Number(info.frameCount);
                    if (Number.isFinite(n) && n > 0) frames = Math.round(n);
                } catch (_) {
                    /* best-effort: a failed query is "unknown", not a run-killer */
                }
            }
            this._frameCountCache.set(pat, frames); // negative caching included
            return frames;
        }

        // `atStop`: a Stop follows (or the port is gone). Nothing is written then: the Stop
        // sets Analog Out to 0 V. Else the LED goes dark between two trials.
        _clearLedActivator(atStop) {
            if (this._ledUnsub) {
                try {
                    this._ledUnsub();
                } catch (_) {
                    /* ignore */
                }
                this._ledUnsub = null;
            }
            this._ledPending = null; // a level still waiting for the link is moot now
            if (this._ledActivator) {
                this._ledActivator = null;
                // The baseline is a level of a trial, not of the time between two trials (the
                // link serializes, so this lands after any level write in flight).
                const darkMv = ledPercentToMv(0);
                const offMv = atStop ? 0 : darkMv;
                const wasLit = this._ledSentMv !== undefined && this._ledSentMv !== darkMv;
                this._ledSentMv = offMv;
                if (!atStop) this._sendLed(offMv);
                // If the LED was lit when the trial ended, say so: the scope closes its
                // LED box here and the run log gets the OFF edge (otherwise a trial that
                // ends inside a zone leaves the box open into the next trial).
                if (wasLit && this._emit) {
                    this._emit({
                        phase: 'led-activation',
                        on: false,
                        index: null,
                        // 0 V is full power on a driver with an inverted input: after a
                        // Stop this event says that the trial's LED rule has ended, and
                        // no percentage.
                        ledPercent: atStop ? null : 0,
                        mv: offMv,
                        teardown: true
                    });
                }
            }
        }
        // One LED level. → whether the controller took it. A refusal and a lost reply are
        // errors of the run that sent it; the level on the wire is then not known, so the
        // next one is sent in any case. (A lost connection ends the run by itself.)
        async _sendLed(mv) {
            if (!this._link.connected) return false;
            const emit = this._emit;
            const summary = this._summary;
            const what = { op: 'ledLevel', value: mv };
            try {
                const reply = await this._link.send(this._wire.encodeSetAoVoltage(mv));
                if (reply.ok) return true;
                this._refused(reply, what, emit, summary);
            } catch (e) {
                if (this._link.connected) {
                    if (summary) summary.errors++;
                    if (emit)
                        emit(
                            Object.assign(
                                {
                                    phase: 'error',
                                    error: e,
                                    reason: 'the LED level was not confirmed: ' + e.message
                                },
                                what
                            )
                        );
                }
            }
            if (this._ledSentMv === mv) this._ledSentMv = undefined;
            return false;
        }

        // The controller refused a command of the run: counted and told. The run goes on.
        _refused(reply, what, emit, summary) {
            if (summary) summary.errors++;
            const text = this._wire.refusalText(reply);
            if (emit)
                emit(
                    Object.assign(
                        {
                            phase: 'error',
                            response: reply,
                            controllerText: text,
                            reason:
                                'the controller refused ' +
                                (what.op || 'a command') +
                                ' (status ' +
                                reply.status +
                                (text ? ': ' + text : '') +
                                ')'
                        },
                        what
                    )
                );
        }

        /** Resolve + clear any in-progress host-side wait (makes STOP prompt). */
        _resolveSleep() {
            if (this._sleepTimer) {
                (this._timerImpl || sleepTimer()).clear(this._sleepTimer);
                this._sleepTimer = null;
            }
            if (this._sleepResolve) {
                const r = this._sleepResolve;
                this._sleepResolve = null;
                r();
            }
        }

        /**
         * Abort-aware sleep: resolves after `ms`, OR immediately if already aborted
         * or stop() fires mid-wait. Only one wait is outstanding at a time (the
         * sequence loop awaits each in turn). The wait runs on the throttle-proof
         * sleepTimer() (Worker + backstop setTimeout); a wait that still overshoots
         * by more than SLEEP_LATE_WARN_MS is reported as a 'warn' event, so a
         * throttled or starved page shows up in the run log instead of only in the
         * data.
         */
        _sleep(ms) {
            return new Promise((resolve) => {
                if (this._run.stopped || !(ms > 0)) {
                    resolve();
                    return;
                }
                const t0 = Date.now();
                this._sleepResolve = resolve;
                this._sleepTimer = (this._timerImpl || sleepTimer()).set(ms, () => {
                    this._sleepTimer = null;
                    this._sleepResolve = null;
                    const late = Date.now() - t0 - ms;
                    if (late > SLEEP_LATE_WARN_MS && typeof this._emit === 'function') {
                        try {
                            this._emit({
                                phase: 'warn',
                                reason:
                                    'host-timed wait ran ' +
                                    ((ms + late) / 1000).toFixed(2) +
                                    ' s instead of ' +
                                    (ms / 1000).toFixed(2) +
                                    ' s (browser timer throttling? keep the Studio window visible)',
                                requested_ms: ms,
                                actual_ms: ms + late
                            });
                        } catch (_) {
                            /* a logging failure must not break the run */
                        }
                    }
                    resolve();
                });
            });
        }

        /**
         * Run a whole flattened sequence on the arena. Walks each step's condition
         * and replays its command list in order (trialParams / allOn / allOff /
         * stopDisplay / setPositionX + client-side waits). The built-in `log` plugin
         * and `fictrac` plugin commands are EXECUTED (log → bridge log; fictrac →
         * closed/open-loop via the bridge client); all OTHER plugin commands are
         * skipped-with-warning; unsupported controller commands (e.g. setColorDepth)
         * and unresolvable patterns are surfaced as errors then skipped (the
         * proceed-and-skip policy). Trial timing is host-side (see hostSideTrialEnd).
         * The abort flag is checked before every step AND every command, so STOP
         * halts promptly. On completion or abort the finally sends a best-effort STOP.
         *
         * @param {object} a
         * @param {Array}    a.steps             flattenStructure(...).steps
         * @param {Map}      a.conditionsByName  conditionName → condition object
         * @param {function} a.resolvePatternId  (trialParamsCmd) ⇒ 1-based SD index | null
         * @param {function} [a.resolvePatternFrames] (trialParamsCmd) ⇒ frame count | null
         *                                        (Mode-3 index modulus for closed-loop)
         * @param {number}   [a.degPerFrame]     display pitch, deg per frame index, from the
         *                                        rig (360 / azimuth px); pushed to the bridge
         *                                        at each startClosedLoop unless the command
         *                                        sets its own deg_per_frame
         * @param {number}   [a.defaultCoupling] coupling for a startClosedLoop that names none
         *                                        (default 1; ±1 when the caller mapped a legacy
         *                                        plugin-config gain ±1.8)
         * @param {function} [a.resolveCondition] async optional trial-boundary hook:
         *        (conditionName, {index,total,step,condition,conditionsByName}) ⇒
         *        condition | {condition, runtimeRecord}.  A runtimeRecord may
         *        also supply resolved_commands, in which case the runner builds
         *        a non-mutating condition copy around those commands.  The hook
         *        runs after step-start and before any command translation/send.
         * @param {Set|Array} [a.fictracPluginNames]  plugin names whose class is FicTracPlugin
         * @param {Map|object} [a.connectorPluginNames] plugin INSTANCE name → connector id the
         *                                        bridge drives for the runner ('bias' for
         *                                        BiasPlugin; LAB-303 connectors)
         * @param {boolean}  [a.bridgeRequired]  the run's record lives on the bridge (a
         *                                        recorded run): losing the bridge stops it even
         *                                        when no step acts through the bridge. A
         *                                        protocol's own FicTrac `disconnect` then ends
         *                                        the closed loop and leaves the bridge connected
         * @param {function} [a.beforeEnd]       async (summary) => void, after the last Stop and
         *                                        before the terminal event: what the caller knows
         *                                        of the run goes into the summary here, so every
         *                                        listener gets the same one
         * @param {function} [a.onProgress]      progress/event callback (see phases below)
         * @param {function} [a.timing]          async (durationSec, sleep) ⇒ trial end
         *                                        (defaults to host-side; firmware #4 swap)
         * @param {function} [a.sleep]           async (ms) ⇒ void (defaults to the
         *                                        abort-aware _sleep; tests inject instant)
         * @returns {Promise<{completed:boolean, aborted:boolean, steps:number, errors:number, skipped:number}>}
         */
        async runSequence(a) {
            a = a || {};
            if (this._active) {
                throw new Error('A run is already active — stop it first.');
            }
            const steps = Array.isArray(a.steps) ? a.steps : [];
            const conditionsByName = a.conditionsByName || new Map();
            const resolvePatternId =
                typeof a.resolvePatternId === 'function' ? a.resolvePatternId : () => null;
            const resolvePatternFrames =
                typeof a.resolvePatternFrames === 'function' ? a.resolvePatternFrames : () => null;
            // Display pitch for the closed loop (deg per frame index), derived by the caller
            // from the rig (360 / azimuth px). A startClosedLoop `deg_per_frame` overrides it;
            // with neither the bridge keeps its own default (1.8).
            const degPerFrame =
                Number.isFinite(Number(a.degPerFrame)) && Number(a.degPerFrame) > 0
                    ? Number(a.degPerFrame)
                    : null;
            // Coupling used by a startClosedLoop that names none. 1 unless the caller derived
            // ±1 from a legacy fictrac plugin-config `gain: ±1.8` (the soft-accept path).
            const defaultCoupling = Number.isFinite(Number(a.defaultCoupling))
                ? Number(a.defaultCoupling)
                : 1;
            const resolveCondition =
                typeof a.resolveCondition === 'function' ? a.resolveCondition : null;
            const fictracPluginNames =
                a.fictracPluginNames instanceof Set
                    ? a.fictracPluginNames
                    : Array.isArray(a.fictracPluginNames)
                      ? new Set(a.fictracPluginNames)
                      : null;
            const connectorPluginNames =
                a.connectorPluginNames instanceof Map
                    ? a.connectorPluginNames
                    : a.connectorPluginNames && typeof a.connectorPluginNames === 'object'
                      ? new Map(Object.entries(a.connectorPluginNames))
                      : null;
            const timing = typeof a.timing === 'function' ? a.timing : hostSideTrialEnd;
            const sleep = typeof a.sleep === 'function' ? a.sleep : (ms) => this._sleep(ms);
            const emit = (s) => {
                if (typeof a.onProgress === 'function') a.onProgress(s);
            };
            this._emit = emit; // for async side-effects (LED activation on 'applied')
            let terminal = null; // emitted after cleanup (see finally)

            this._active = true;
            // After every await: is this still the run that the runner is running, and may it
            // go on? (Every start sets a new one: runSequence and start().)
            const run = (this._run = newRun());
            // Per-run: the card's contents (and so any pattern index's frame count)
            // can change between runs via an SD upload, but never mid-run.
            this._frameCountCache = new Map();
            this._bridgeRequired = !!a.bridgeRequired;
            // Steps that act through the bridge: FicTrac plugin commands AND device
            // connectors (BiasPlugin / ScanImagePlugin via connector_command, LAB-303) —
            // after a bridge loss every later such step would run blind.
            const bridgePlugins = new Set(fictracPluginNames || []);
            if (connectorPluginNames)
                for (const k of connectorPluginNames.keys()) bridgePlugins.add(k);
            this._bridgeDependent =
                !!this._bridge && sequenceUsesBridge(steps, conditionsByName, bridgePlugins);
            this._oldBridgeStartWarned = false; // one "bridge ignores the start frame" warning per run
            // A stale closed-loop apply (left on by Console use or an aborted run)
            // would push FicTrac frames into the opening Mode-2 step — the firmware
            // rejects each 0x70 with status 1 and the log fills with errors
            // (rig03-sr, 2026-09-04: 304 rejects in the first 3 s). Start clean.
            this._disarmClosedLoop();
            const summary = {
                completed: false,
                aborted: false,
                steps: steps.length,
                errors: 0,
                skipped: 0
            };
            this._summary = summary;

            try {
                // A level on Digital IO 1 / 2 needs the port to be an output: the controller
                // refuses it for a trigger input or the frame-start output, and the run would
                // go on without its TTL. The roles are read here, after everything a Stop, a
                // fault or a lost bridge needs is set (above), and before the first step. A
                // run that cannot drive its ports runs no step: it ends with one error
                // (`summary.refused`) through the usual end of a run, so a page closes its
                // record as for any run. A protocol without such a level asks nothing.
                let refused = false;
                let check = null;
                const dioPorts = sequenceDigitalOutPorts(steps, conditionsByName);
                if (dioPorts.length) {
                    check = await this._digitalOutRefusal(
                        dioPorts,
                        () => this._run === run && !run.stopped
                    );
                    if (this._run !== run) {
                        // Another run was started meanwhile: no event, no command.
                        return {
                            completed: false,
                            aborted: true,
                            steps: steps.length,
                            errors: 0,
                            skipped: 0
                        };
                    }
                }
                emit({ phase: 'sequence-start', total: steps.length });
                // Stopped (or a fault, or the bridge lost) while the roles were read: the
                // run ends as that, below, whatever the roles say.
                if (check && !run.stopped && check.why) {
                    refused = true;
                    summary.errors++;
                    summary.refused = { code: 'ARENA_DIO_NOT_OUTPUT', reason: check.why };
                    emit({
                        phase: 'error',
                        code: 'ARENA_DIO_NOT_OUTPUT',
                        ports: check.ports,
                        reason: check.why
                    });
                } else if (check && !run.stopped && check.notRead) {
                    emit({
                        phase: 'warn',
                        reason:
                            'The roles of the Digital IO ports could not be read (' +
                            check.notRead +
                            '). The run starts; a level that the controller refuses is an ' +
                            'error of the run.'
                    });
                }
                for (let i = 0; !refused && i < steps.length; i++) {
                    if (run.stopped) break;
                    const step = steps[i];
                    let cond = conditionsByName.get(step.conditionName) || null;
                    this._conditionName = step.conditionName || null;
                    emit({
                        phase: 'step-start',
                        index: i,
                        total: steps.length,
                        step,
                        next: i + 1 < steps.length ? steps[i + 1] : null
                    });
                    if (!cond || !Array.isArray(cond.commands)) {
                        summary.errors++;
                        emit({
                            phase: 'error',
                            index: i,
                            step,
                            reason:
                                'Condition "' +
                                step.conditionName +
                                '" not found or has no commands — skipped.'
                        });
                        emit({ phase: 'step-done', index: i, total: steps.length, step });
                        continue;
                    }
                    // Optional Alt-UI/runtime-controls seam.  It is intentionally
                    // absent from the default path, so existing pages execute the
                    // exact same condition object/order as before.  The resolver
                    // may be async (for future durable logging) but must finish at
                    // the boundary before the first command is translated.
                    if (resolveCondition) {
                        let resolution;
                        try {
                            resolution = await resolveCondition(step.conditionName, {
                                index: i,
                                total: steps.length,
                                step,
                                condition: cond,
                                conditionsByName
                            });
                        } catch (e) {
                            summary.errors++;
                            emit({
                                phase: 'error',
                                index: i,
                                step,
                                error: e,
                                reason: 'condition resolution failed: ' + (e && (e.message || e))
                            });
                            emit({ phase: 'step-done', index: i, total: steps.length, step });
                            continue;
                        }

                        let runtimeRecord = null;
                        if (
                            resolution &&
                            typeof resolution === 'object' &&
                            Object.prototype.hasOwnProperty.call(resolution, 'condition')
                        ) {
                            runtimeRecord = resolution.runtimeRecord || null;
                            if (
                                resolution.condition !== undefined &&
                                resolution.condition !== null
                            ) {
                                cond = resolution.condition;
                            }
                        } else if (
                            resolution &&
                            typeof resolution === 'object' &&
                            Object.prototype.hasOwnProperty.call(resolution, 'runtimeRecord')
                        ) {
                            runtimeRecord = resolution.runtimeRecord || null;
                            if (Array.isArray(resolution.commands)) {
                                cond = Object.assign({}, cond, { commands: resolution.commands });
                            }
                        } else if (resolution !== undefined && resolution !== null) {
                            cond = resolution;
                        }

                        // RuntimeControlSession.beginTrial() returns a complete
                        // authoritative record.  If the wrapper did not construct
                        // a condition itself, use the record's resolved commands in
                        // a shallow copy — never mutate the parsed YAML model.
                        if (
                            runtimeRecord &&
                            Array.isArray(runtimeRecord.resolved_commands) &&
                            (!cond ||
                                !Array.isArray(cond.commands) ||
                                (resolution && resolution.condition === undefined))
                        ) {
                            cond = Object.assign({}, cond || {}, {
                                name: (cond && cond.name) || step.conditionName,
                                commands: runtimeRecord.resolved_commands
                            });
                        }

                        if (runtimeRecord) {
                            const applied = Array.isArray(runtimeRecord.apply_events)
                                ? runtimeRecord.apply_events
                                : [];
                            for (const applyEvent of applied) {
                                emit({
                                    phase: 'runtime-control-applied',
                                    index: i,
                                    total: steps.length,
                                    step,
                                    runtimeControlApply: applyEvent
                                });
                            }
                            emit({
                                phase: 'trial-resolved',
                                index: i,
                                total: steps.length,
                                step,
                                conditionName: step.conditionName,
                                runtimeRecord
                            });
                        }

                        if (!cond || !Array.isArray(cond.commands)) {
                            summary.errors++;
                            emit({
                                phase: 'error',
                                index: i,
                                step,
                                reason:
                                    'Condition resolver returned no command list for "' +
                                    step.conditionName +
                                    '" — skipped.'
                            });
                            emit({ phase: 'step-done', index: i, total: steps.length, step });
                            continue;
                        }
                    }
                    // Per-condition timing accumulators: the max trialParams target
                    // duration and the total time actually slept on wait commands.
                    // fictracFrames tracks the current Mode-3 pattern's frame count
                    // (index modulus) so a following fictrac.startClosedLoop can push
                    // the right modulus to the bridge. fictracPatternId records which
                    // pattern that count must describe, so the modulus can be recovered
                    // from the CONTROLLER (0x88) when the host resolver comes up empty.
                    // fictracInitPos is that trialParams' frame_index (wire init_pos):
                    // the frame a following startClosedLoop opens its epoch on.
                    const acc = {
                        trialTargetSec: 0,
                        waitedSec: 0,
                        fictracFrames: null,
                        fictracPatternId: null,
                        fictracInitPos: null,
                        degPerFrame // the rig's display pitch (deg per frame index), or null
                    };
                    for (const cmd of cond.commands) {
                        if (run.stopped) break;
                        const ir = translateCommand(cmd, {
                            patternId: resolvePatternId(cmd),
                            fictracPluginNames,
                            connectorPluginNames,
                            defaultCoupling
                        });
                        if (cmd.type === 'controller' && cmd.command_name === 'trialParams') {
                            const f = Number(resolvePatternFrames(cmd));
                            acc.fictracFrames = Number.isFinite(f) && f > 0 ? f : null;
                            acc.fictracPatternId =
                                ir.op === 'trialParams' && ir.params ? ir.params.patternId : null;
                            acc.fictracInitPos =
                                ir.op === 'trialParams' && ir.params ? ir.params.initPos : null;
                        }
                        try {
                            await this._runIR(ir, {
                                step,
                                index: i,
                                emit,
                                sleep,
                                summary,
                                acc,
                                live: () => this._run === run && !run.stopped
                            });
                        } catch (e) {
                            // A wire/link failure mid-command: surface it and abort
                            // the run (the finally sends STOP). Don't blindly continue
                            // past a command whose fate is not known.
                            summary.errors++;
                            run.stopped = true;
                            // A response TIMEOUT on a protocol command is the same
                            // controller-unresponsive fault the closed-loop path
                            // detects (fw #50: the 0x08 after the 0x70s) — label
                            // it so the run's outcome is CONTROLLER_FAULT, not a
                            // generic user abort.
                            if (isTimeoutError(e) && !run.fault) {
                                run.fault = 'controller_unresponsive';
                                run.faultDetail = {
                                    op: ir.op,
                                    error: e && (e.message || String(e))
                                };
                            }
                            emit({
                                phase: 'error',
                                index: i,
                                step,
                                error: e,
                                reason: 'send failed: ' + (e && (e.message || e))
                            });
                            break;
                        }
                    }
                    // Condition-level host-side trial timing: hold so the trial gets
                    // its full display duration OVERLAPPING the waits (not added to
                    // them), making wall-clock == max(trialDuration, sum(waits)) — the
                    // value conditionDuration / the timeline shows. When firmware #4
                    // lands (controller enforces duration + signals done), this top-up
                    // is what gets swapped for awaiting that signal.
                    if (!run.stopped && acc.trialTargetSec > acc.waitedSec) {
                        await timing(acc.trialTargetSec - acc.waitedSec, sleep);
                    }
                    emit({ phase: 'step-done', index: i, total: steps.length, step });
                }
                summary.aborted = run.stopped;
                summary.completed = !run.stopped && !refused;
                // fault: null for a clean run or a user STOP; a reason string when
                // the controller stopped answering (fault() / a timed-out command).
                summary.fault = run.fault;
                if (run.faultDetail) summary.faultDetail = run.faultDetail;
                // The bridge dropped and the run stopped for it (BRIDGE_LOST outcome).
                // A continued test run records only its bridge-lost event, not this.
                if (run.bridgeLost) summary.bridgeLost = run.bridgeLost;
                // The terminal event is emitted from `finally`, AFTER the best-effort
                // STOP, so the serialized summary (run log, auto-commit trigger)
                // carries `stopAcked` — review finding: it used to be present only
                // on the returned object.
                terminal = { phase: run.stopped ? 'aborted' : 'sequence-complete', summary };
                return summary;
            } finally {
                if (this._run === run) {
                    // Reset the run-state, before the Stop below.
                    this._active = false;
                    this._conditionName = null;
                    this._resolveSleep();
                    this._clearLedActivator(true); // the Stop sets Analog Out
                    // Idempotent after a stopClosedLoop; THE fix when a mid-trial STOP
                    // skipped stopClosedLoop entirely — never leak apply=true (or a bias
                    // waveform) into the next run.
                    this._disarmClosedLoop();
                    if (!run.stopping && this._link.connected) this._stopAtEnd(run);
                }
                // (When another run has started, its state and its display are left alone;
                // its start came behind the Stop that ended this one.)
                //
                // "Fail closed" is two claims — the host stopped advancing (true here) and
                // the display is quiescent (only if the Stop is acked; it rides the same
                // possibly-wedged link, and panels latch their last frame). Record which,
                // never assume. A run has one Stop: its own, or that of stop() — a second
                // one could end what somebody has started since.
                summary.stopAcked = false;
                let failed = 'not connected';
                let error;
                let response; // the controller's refusal of the Stop
                if (run.stopping) {
                    try {
                        const reply = await run.stopping;
                        summary.stopAcked = reply.ok;
                        failed = reply.ok ? '' : 'status ' + reply.status;
                        if (!reply.ok) response = reply;
                    } catch (e) {
                        error = e;
                        failed = e.message;
                    }
                }
                // No events: another run was started before this one told of its start.
                if (terminal || this._run === run) {
                    // A run that was ended by the loss of the connection has said so. One
                    // that reached its end has not, and its display can still be on.
                    if (failed && (this._link.connected || summary.completed)) {
                        summary.errors++;
                        emit({
                            phase: 'error',
                            op: 'stopDisplay',
                            error,
                            response,
                            reason: stopNotConfirmed(failed)
                        });
                    }
                    if (terminal && typeof a.beforeEnd === 'function') {
                        try {
                            await a.beforeEnd(summary);
                        } catch (e) {
                            summary.errors++;
                            emit({ phase: 'error', error: e, reason: e.message });
                        }
                    }
                    if (terminal) emit(terminal);
                }
                if (this._summary === summary) this._summary = null;
                if (this._run === run) this._emit = null;
            }
        }

        // The Stop at the end of a run that nobody stopped.
        _stopAtEnd(run) {
            run.stopping = (async () => this._link.send(this._wire.encodeStop()))();
        }

        /**
         * Before a run: can it drive the Digital IO ports it sets a level on
         * (`ports` = sequenceDigitalOutPorts())?
         * `going()` is asked before the request: a run that was stopped or replaced
         * sends nothing more.
         * -> { why, ports, notRead }: `why` '' = the run can start, else the text of
         *    digitalOutRefusal() and `ports` = the ports it names; `notRead` = why the
         *    roles could not be read ('' = read, or not needed). Roles that were not read
         *    do not stop the run: a refused level is then an error of its step (see
         *    `setDigitalOut` in _runIR), and a controller that does not answer is found
         *    by the run's first command, as before.
         */
        async _digitalOutRefusal(ports, going) {
            const none = { why: '', ports: [], notRead: '' };
            if (!ports.length || !this._link.connected || !going()) return none;
            const notRead = (what) => ({ why: '', ports: [], notRead: what });
            let roles = null;
            try {
                roles = this._wire.decodeDioRole(
                    await this._link.send(this._wire.encodeGetDioRole())
                );
            } catch (e) {
                return notRead(e.message);
            }
            if (!Array.isArray(roles)) return notRead('the role record was not understood');
            const bad = digitalOutBlocked(ports, roles);
            return {
                why: digitalOutRefusal(ports, roles),
                ports: bad.map((b) => b.port),
                notRead: ''
            };
        }

        /**
         * Execute one command IR over the link: send the matching wire frame and,
         * for trialParams, apply the host-side trial timing. Skips/errors are
         * surfaced via emit and do NOT abort the run. Mutates `ctx.summary`.
         * Throws only on a link/send failure (the caller aborts the run).
         */
        async _runIR(ir, ctx) {
            const { step, index, emit, sleep, summary, acc } = ctx;
            const live = ctx.live || (() => true); // stopped or replaced while it waited?
            const W = this._wire;
            // A command whose reply says only whether it was taken.
            const plain = async (command, value, more) => {
                const reply = await this._link.send(command);
                const what = { index, step, op: ir.op };
                if (value !== undefined) what.value = value;
                if (reply.ok) emit(Object.assign({ phase: 'command' }, what, more));
                else this._refused(reply, what, emit, summary);
            };
            switch (ir.op) {
                case 'trialParams': {
                    const resp = await this._link.send(W.encodeTrialParams(ir.params));
                    if (live()) this._lastResponse = resp;
                    if (!resp.ok) {
                        this._refused(resp, { index, step, op: ir.op }, emit, summary);
                        // No closed loop on a pattern that is not shown.
                        acc.fictracFrames = acc.fictracPatternId = acc.fictracInitPos = null;
                        return;
                    }
                    if (!live()) return; // the LED of this trial is not wanted any more
                    emit({
                        phase: 'trial-running',
                        index,
                        step,
                        response: resp,
                        params: ir.params,
                        durationSec: ir.durationSec,
                        // Record the activation spec (if any) so the run log
                        // shows this trial gated the LED, with what ranges/level.
                        ledActivation: ir.ledActivation || undefined
                    });
                    if (!live()) return; // stopped by who was just told
                    // Conditional LED activation: only Mode 3 exposes a live
                    // host-visible frame index to gate on. A new trialParams
                    // always supersedes the previous activator (install replaces,
                    // or clears when this trial has no spec / isn't Mode 3).
                    if (ir.params && ir.params.mode === 3 && ir.ledActivation) {
                        // acc.fictracFrames is the host-resolved frame count when the
                        // page knows it (else null → startClosedLoop re-sizes the
                        // zone vector from the controller's 0x88 answer).
                        this._installLedActivator(ir.ledActivation, acc.fictracFrames);
                    } else {
                        this._clearLedActivator();
                    }
                    if (ir.warning) {
                        if (this._bridge)
                            this._bridge.log({ event: 'warn', message: ir.warning, level: 'WARN' });
                        emit({ phase: 'warn', index, step, op: 'trialParams', reason: ir.warning });
                    }
                    // Trial timing is host-side (interim — firmware #4) but does NOT
                    // block here: the controller displays the pattern autonomously
                    // while the condition's wait commands run CONCURRENTLY. We only
                    // record the trial's target duration; runSequence tops up at the
                    // end of the condition if the waits didn't cover it, so the
                    // condition's wall-clock == max(trialDuration, sum(waits)) — the
                    // same value the timeline estimates. (Sleeping here AND on every
                    // wait double-counted the time.)
                    acc.trialTargetSec = Math.max(acc.trialTargetSec, Number(ir.durationSec) || 0);
                    return;
                }
                case 'allOn':
                    return plain(W.encodeAllOn(ir.range));
                case 'allOff':
                    this._clearLedActivator(); // display cleared → LED dark, stop gating
                    return plain(W.encodeAllOff());
                case 'stopDisplay':
                    this._clearLedActivator(true); // the Stop sets Analog Out itself
                    return plain(W.encodeStop());
                case 'setFramePosition':
                    return plain(W.encodeSetFramePosition(ir.index), ir.index);
                case 'setAnalogOut':
                    return plain(W.encodeSetAoVoltage(ir.mv), ir.mv, { ledPercent: ir.ledPercent });
                case 'setDigitalOut':
                    // Refused when the port is no output (its role can change during a run).
                    return plain(W.encodeSetDigitalOut(ir.channel, ir.state), {
                        channel: ir.channel,
                        state: ir.state
                    });
                case 'wait':
                    await sleep((Number(ir.durationSec) || 0) * 1000);
                    acc.waitedSec += Number(ir.durationSec) || 0;
                    emit({ phase: 'command', index, step, op: ir.op, value: ir.durationSec });
                    return;
                // ---- FicTrac (the first runner-driven device plugin) ----------
                // These ops are INSTANTANEOUS: they open/close the bridge or toggle
                // its apply flag / push config. Duration is held by the
                // surrounding wait/trialParams; the Mode-3 apply loop streams frames
                // in the background on the bridge client's WS events. They do NOT
                // touch the timing accumulators.
                case 'fictracConnect':
                    if (this._bridge) {
                        try {
                            this._bridge.connect();
                        } catch (_) {
                            /* best-effort; the designer also auto-connects at run start */
                        }
                    }
                    emit({ phase: 'command', index, step, op: ir.op });
                    return;
                case 'fictracDisconnect':
                    if (this._bridge && this._bridgeRequired) {
                        // The bridge writes the record of this run: it stays to its end.
                        this._disarmClosedLoop();
                        emit({
                            phase: 'command',
                            index,
                            step,
                            op: ir.op,
                            message:
                                'the closed loop is off; the bridge stays connected, because it writes the record of this run'
                        });
                        return;
                    }
                    if (this._bridge) {
                        try {
                            this._bridge.disconnect();
                        } catch (_) {
                            /* best-effort */
                        }
                    }
                    emit({ phase: 'command', index, step, op: ir.op });
                    return;
                case 'fictracApply': {
                    const warnings = ir.warning ? [ir.warning] : [];
                    if (this._bridge) {
                        // The index MODULUS is not optional. The bridge wraps every
                        // frame index with `% n_frames`, so if we don't push the loaded
                        // pattern's true frame count it keeps its own default (200) and
                        // streams SET_FRAME_POSITION indices that DON'T EXIST in the
                        // pattern — on the bench (2026-08-12, Isabel) a 200-index sweep
                        // into a short grating showed a flickering panel map with the
                        // real pattern flashing through, and left the display engine
                        // wedged until a power cycle. A 200-frame pattern hid this for
                        // months by accidentally matching that default.
                        let frames = null;
                        if (ir.on) {
                            frames = await this._resolveFrameModulus(acc);
                            if (!live()) return; // never arm the loop behind a Stop
                            if (frames == null) {
                                // Fail the STEP (the `range`/bias precedent) rather than
                                // the run — but never start the loop on a guessed
                                // modulus. A silent wrong guess is the outcome that
                                // costs a bench session.
                                summary.errors++;
                                emit({
                                    phase: 'error',
                                    index,
                                    step,
                                    op: ir.op,
                                    reason:
                                        'closed loop not started: unknown frame count for pattern ' +
                                        (acc.fictracPatternId == null
                                            ? '(no Mode-3 trialParams in this condition, or it was refused)'
                                            : 'idx ' + acc.fictracPatternId) +
                                        ' — the bridge would wrap frame indices on the wrong modulus and drive frames the pattern does not have.'
                                });
                                return;
                            }
                            // The LED zone vector wraps on the same modulus the bridge
                            // does — re-size it now, before the first frame is applied.
                            if (
                                this._ledActivator &&
                                typeof this._ledActivator.setModulus === 'function'
                            ) {
                                this._ledActivator.setModulus(frames);
                            }
                        }
                        // One setConfig carries frames + coupling + pitch + bias + epoch: the
                        // bridge re-zeros its bias PHASE clock on any config message containing
                        // `bias` and re-TARES the heading on `epoch`, so pushing them together
                        // makes every closed-loop epoch start at phase 0 from the loaded frame.
                        const cfg = {};
                        if (frames != null) cfg.frames = frames;
                        if (ir.on) {
                            cfg.coupling = Number.isFinite(ir.coupling) ? ir.coupling : 1;
                            const pitch = ir.degPerFrame != null ? ir.degPerFrame : acc.degPerFrame;
                            if (Number.isFinite(pitch) && pitch > 0) cfg.deg_per_frame = pitch;
                            // Where the tared epoch OPENS: the trialParams frame_index, i.e.
                            // the frame the controller is already showing, so the loop
                            // carries on from it. Without this the first FicTrac frame
                            // jumped the display to frame 0 (bridge ≥ 3.3 tares every
                            // epoch; rig7 P3 trials authored to open on 25/75 all opened
                            // on 0). The bridge turns it into offset = start × pitch. An
                            // explicit params.start_frame (v0.89, now redundant) still wins.
                            const shown = acc.fictracInitPos;
                            const open = ir.startFrame != null ? ir.startFrame : shown;
                            if (Number.isInteger(open) && open >= 0) {
                                cfg.start_frame = open % frames;
                                if (
                                    ir.startFrame != null &&
                                    Number.isInteger(shown) &&
                                    shown >= 0 &&
                                    shown % frames !== cfg.start_frame
                                ) {
                                    warnings.push(
                                        'start_frame ' +
                                            ir.startFrame +
                                            ' differs from the trialParams frame_index ' +
                                            shown +
                                            ': the display shows ' +
                                            shown +
                                            ' until the first FicTrac frame, then jumps. The closed loop opens at frame_index — set frame_index and drop start_frame.'
                                    );
                                }
                                const b = this._bridge;
                                if (
                                    cfg.start_frame !== 0 &&
                                    !this._oldBridgeStartWarned &&
                                    typeof b.supportsStartFrame === 'function' &&
                                    b.supportsStartFrame() === false
                                ) {
                                    this._oldBridgeStartWarned = true;
                                    warnings.push(
                                        'bridge ' +
                                            (b.bridgeInfo && b.bridgeInfo.version) +
                                            ' ignores the closed-loop start frame (needs 3.4+): trials open on frame 0, not ' +
                                            cfg.start_frame +
                                            '. Restart the bridge from the current repo.'
                                    );
                                }
                            }
                            cfg.epoch = true;
                        }
                        if (ir.bias) cfg.bias = ir.bias;
                        if (Object.keys(cfg).length) this._bridge.setConfig(cfg);
                        this._bridge.setApply(!!ir.on);
                    }
                    for (const w of warnings) {
                        // A warning is NOT a skip — the step ran. Its own phase keeps
                        // summary.skipped honest while still surfacing in the run log.
                        if (this._bridge)
                            this._bridge.log({ event: 'warn', message: w, level: 'WARN' });
                        emit({ phase: 'warn', index, step, op: ir.op, reason: w });
                    }
                    emit({ phase: 'command', index, step, op: ir.op, value: !!ir.on });
                    return;
                }
                case 'logMessage':
                    if (this._bridge)
                        this._bridge.log({ event: 'log', message: ir.message, level: ir.level });
                    emit({ phase: 'log', index, step, message: ir.message, level: ir.level });
                    return;
                // ---- device connectors (LAB-303): the bridge drives the device --------
                // Sequential, like MATLAB's plugin calls: the step waits for the reply
                // (BIAS start-capture ≈ 0.2–0.3 s). Timing accumulators are untouched —
                // the surrounding wait/trialParams hold the trial's duration.
                case 'connectorCommand': {
                    const b = this._bridge;
                    const sup =
                        b && typeof b.supportsConnector === 'function'
                            ? b.supportsConnector(ir.connector)
                            : null;
                    if (!b || !b.connected || typeof b.connectorCommand !== 'function' || !sup) {
                        // The same visible skip a plugin command got before connectors
                        // existed, with the reason spelled out: a ≤ 3.4 bridge never
                        // advertises connectors, so a stale bridge is named, not silent.
                        summary.skipped++;
                        emit({
                            phase: 'skip',
                            index,
                            step,
                            reason:
                                !b || !b.connected
                                    ? 'bridge not connected — "' +
                                      ir.connector +
                                      '" connector unavailable'
                                    : sup === null
                                      ? 'bridge ' +
                                        ((b.bridgeInfo && b.bridgeInfo.version) || '?') +
                                        ' advertises no connectors (bridge ≥ 4 / rig bridge node needed)'
                                      : 'bridge has no "' + ir.connector + '" connector',
                            plugin_name: ir.plugin_name,
                            command_name: ir.command_name
                        });
                        return;
                    }
                    const t0 = Date.now();
                    const rep = await b.connectorCommand({
                        connector: ir.connector,
                        plugin: ir.plugin_name,
                        command: ir.command_name,
                        params: ir.params,
                        timeoutS: ir.timeoutS,
                        // The node's deadline + a margin for its poll period, the status
                        // reconcile it runs on a timeout, and the two hops — so a reply that
                        // lands right at the deadline is an outcome, not an 'unknown'.
                        timeoutMs: ir.timeoutS
                            ? ir.timeoutS * 1000 + CONNECTOR_TIMEOUT_MARGIN_MS
                            : undefined
                    });
                    const value = {
                        connector: ir.connector,
                        outcome: (rep && rep.outcome) || 'error',
                        ok: !!(rep && rep.ok),
                        value: rep ? rep.value : undefined,
                        artifact: rep && rep.artifact ? rep.artifact : undefined,
                        rtt_ms: rep && rep.rtt_ms != null ? rep.rtt_ms : Date.now() - t0,
                        error: rep && rep.error ? rep.error : undefined
                    };
                    emit({
                        phase: 'command',
                        index,
                        step,
                        op: ir.op,
                        plugin_name: ir.plugin_name,
                        command_name: ir.command_name,
                        value
                    });
                    if (!rep || !rep.ok) {
                        // Proceed-and-skip (the range/bias precedent): the STEP failed, the run
                        // goes on. 'unknown' (no reply in time) is named as such — the device
                        // may have acted; the bridge reconciles with a status poll.
                        summary.errors++;
                        emit({
                            phase: 'error',
                            index,
                            step,
                            op: ir.op,
                            reason:
                                ir.plugin_name +
                                '.' +
                                ir.command_name +
                                ' → ' +
                                value.outcome +
                                (value.error ? ': ' + value.error : '')
                        });
                    }
                    return;
                }
                case 'skip':
                    summary.skipped++;
                    emit({
                        phase: 'skip',
                        index,
                        step,
                        reason: ir.reason,
                        plugin_name: ir.plugin_name,
                        command_name: ir.command_name
                    });
                    return;
                case 'error':
                default:
                    summary.errors++;
                    emit({ phase: 'error', index, step, reason: ir.reason || 'unknown command' });
                    return;
            }
        }
    }

    return {
        findTrialParams,
        listSkippedPlugins,
        isDryRunEligible,
        frameIndexToInitPos,
        buildTrialParams,
        conditionDuration,
        conditionCommandCount,
        flattenStructure,
        translateCommand,
        sequenceUsesBridge, // does a run have steps that act through the bridge? (bridge-loss policy)
        sequenceDigitalOutPorts, // the Digital IO ports a run sets a level on
        digitalOutBlocked, // which of them refuse a level now (by their role)
        digitalOutRefusal, // why a run cannot drive them ('' = it can)
        runResult, // how a run ended, in words ('completed' = clean)
        hostSideTrialEnd,
        RUNNABLE_CONTROLLER_COMMANDS,
        LED_OFF_MV, // BuckPuck "LED dark" analog level (mV) — the scope's on/off threshold
        ledPercentToMv, // BuckPuck brightness % → AO control voltage (mV); 0% → LED_OFF_MV
        normalizeLedActivation, // validate/normalize a trialParams led_activation spec (throws on bad)
        buildLedLevelVector, // per-frame LED level (%) vector from a normalized spec + frame count
        snapLedLevel, // 0 stays dark, (0, LED_MIN_LEVEL_PCT) → LED_MIN_LEVEL_PCT, cap 100
        LED_MIN_LEVEL_PCT, // BuckPuck dead-zone floor for a lit LED (%)
        LED_MIN_STEP_MV, // smallest AO change the activator bothers to send (mV)
        normalizeBias, // validate/normalize startClosedLoop bias params → {bias, warning} (throws on bad)
        makeLedActivator, // pure stateful index→{level, mv, changed} evaluator over the zone vector
        createSleepTimer, // throttle-proof wait timer factory (Worker + backstop setTimeout)
        sleepTimer, // the page-wide instance the runner's host-side waits use
        SLEEP_LATE_WARN_MS, // overshoot (ms) above which a host-timed wait logs a 'warn'
        ArenaRunner
    };
})();

if (typeof module !== 'undefined' && module.exports) module.exports = G6Runner;
if (typeof window !== 'undefined') window.G6Runner = G6Runner;
