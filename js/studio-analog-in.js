/**
 * studio-analog-in.js — the logic behind the Arena Studio Console's "Analog In"
 * panel (docs/development/analog-input-plan.md § 4, S1), kept DOM-free so it is
 * Node-testable (tests/test-studio-analog-in.js):
 *
 *   - createMonitor()   ring buffer of [ms, ain1, ain2] samples over a time window,
 *                       per-channel last/min/max, sample rate estimate
 *   - createPoller()    single-flight periodic reader: never issues a second
 *                       GET_ANALOG_IN while one is in flight, pauses (with a reason)
 *                       whenever the gate says no — panel closed, not connected, no
 *                       io_ext firmware, run active, user pause — and reports state
 *                       CHANGES (not every tick) so the Console log is not flooded
 *   - sweepPlan / fitLinear / summarizeSweep / sweepCsv — the AO → AI loopback
 *                       self-test (cable "Analog Out (0-5V)" J27 to an Analog In BNC,
 *                       step the output 0..5000 mV, read the input, fit slope/offset)
 *   - describeFlags()   the GET_ANALOG_IN 0xA4 reply flags byte (firmware F1+)
 *   - drawStripChart()  canvas trace of both channels (browser only; guarded)
 *   - calibration       CAL limits, calLine / calPrecheck (the controller's commit checks),
 *                       createCalFlow() (discard → sample A → sample B → commit, with the
 *                       Analog Out loopback variant), checkRow / checkCsv, and the saved
 *                       calibration file (calFilePath / calFileContent)
 *
 * Volts: the controller reports millivolts of BNC input on a nominal ±10 V scale
 * (per-board calibration is firmware F2). 1 LSB is ~4.9 mV with the 12-bit F1
 * firmware, ~19.6 mV before it.
 *
 * LOADING: classic <script src> (window-global `StudioAnalogIn` + CommonJS), no ES
 * `export` — same rule as arena-session.js (CLAUDE.md).
 */
(function (global) {
    'use strict';

    const FULL_SCALE_MV = 10000; // ±10 V front end
    const AO_MAX_MV = 5000; // "Analog Out (0-5V)" range
    // GET_ANALOG_IN 0xA4 reply flags (5th byte; absent on pre-F1 firmware).
    const AIN_FLAGS = { CH1_CAL: 0x01, CH2_CAL: 0x02, BITS12: 0x04 };

    function isNum(v) {
        return typeof v === 'number' && Number.isFinite(v);
    }

    /** '+1234 mV' / '-7263 mV' / '—' */
    function formatMv(mv) {
        if (!isNum(mv)) return '—';
        const r = Math.round(mv);
        return (r > 0 ? '+' : '') + r + ' mV';
    }

    /** Position of a mV value on the ±10 V bar, 0..1 (clamped). */
    function barFraction(mv) {
        if (!isNum(mv)) return 0.5;
        return Math.min(1, Math.max(0, (mv + FULL_SCALE_MV) / (2 * FULL_SCALE_MV)));
    }

    /** Decode the 0xA4 flags byte (null/undefined = pre-F1 firmware, 10-bit, uncal). */
    function describeFlags(flags) {
        const f = isNum(flags) ? flags : null;
        const bits12 = f !== null && !!(f & AIN_FLAGS.BITS12);
        const cal1 = f !== null && !!(f & AIN_FLAGS.CH1_CAL);
        const cal2 = f !== null && !!(f & AIN_FLAGS.CH2_CAL);
        const parts = [];
        parts.push(f === null ? '10-bit (pre-F1 fw)' : bits12 ? '12-bit' : '10-bit');
        parts.push(
            cal1 && cal2
                ? 'calibrated'
                : cal1 || cal2
                  ? 'cal: ' + (cal1 ? 'AI1' : 'AI2') + ' only'
                  : 'uncalibrated'
        );
        return {
            flags: f,
            bits12,
            cal1,
            cal2,
            lsbMv: bits12 ? 4.9 : 19.6,
            text: parts.join(' · ')
        };
    }

    function median(values) {
        const v = (values || [])
            .filter(isNum)
            .slice()
            .sort((a, b) => a - b);
        if (!v.length) return NaN;
        const m = v.length >> 1;
        return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2;
    }

    // ── monitor ────────────────────────────────────────────────────────────────
    /**
     * @param {object} [opts] {windowMs=30000, maxSamples=4000}
     */
    function createMonitor(opts) {
        const o = opts || {};
        const windowMs = isNum(o.windowMs) && o.windowMs > 0 ? o.windowMs : 30000;
        const maxSamples = isNum(o.maxSamples) && o.maxSamples > 0 ? o.maxSamples : 4000;
        let samples = []; // [{ms, a1, a2}]
        const range = { 1: { min: NaN, max: NaN }, 2: { min: NaN, max: NaN } };
        let total = 0;

        function trim(nowMs) {
            const cutoff = nowMs - windowMs;
            let i = 0;
            while (i < samples.length && samples[i].ms < cutoff) i++;
            if (i) samples.splice(0, i);
            if (samples.length > maxSamples) samples.splice(0, samples.length - maxSamples);
        }
        function track(ch, v) {
            if (!isNum(v)) return;
            const r = range[ch];
            r.min = isNum(r.min) ? Math.min(r.min, v) : v;
            r.max = isNum(r.max) ? Math.max(r.max, v) : v;
        }
        return {
            get windowMs() {
                return windowMs;
            },
            push(ms, a1, a2) {
                const t = isNum(ms)
                    ? ms
                    : samples.length
                      ? samples[samples.length - 1].ms + 100
                      : 0;
                samples.push({ ms: t, a1: isNum(a1) ? a1 : NaN, a2: isNum(a2) ? a2 : NaN });
                total++;
                track(1, a1);
                track(2, a2);
                trim(t);
            },
            samples() {
                return samples.slice();
            },
            /** {last, min, max, n} for channel 1|2 (mV). */
            stats(ch) {
                const key = ch === 2 ? 'a2' : 'a1';
                const last = samples.length ? samples[samples.length - 1][key] : NaN;
                const r = range[ch === 2 ? 2 : 1];
                return { last, min: r.min, max: r.max, n: total };
            },
            /** Achieved sample rate over the last ~20 samples, Hz (NaN if < 2). */
            rateHz() {
                const n = Math.min(samples.length, 20);
                if (n < 2) return NaN;
                const a = samples[samples.length - n];
                const b = samples[samples.length - 1];
                const dt = b.ms - a.ms;
                return dt > 0 ? ((n - 1) * 1000) / dt : NaN;
            },
            resetMinMax() {
                range[1] = { min: NaN, max: NaN };
                range[2] = { min: NaN, max: NaN };
            },
            clear() {
                samples = [];
            }
        };
    }

    // ── poller ─────────────────────────────────────────────────────────────────
    /**
     * @param {object} a
     * @param {function():Promise<object>} a.read      one GET_ANALOG_IN round trip → decoded reply
     * @param {function():{ok:boolean,reason?:string}} a.canPoll  the gate, evaluated every tick
     * @param {function(object):void} [a.onSample]
     * @param {function(string,string):void} [a.onState]  (state, reason) on CHANGE only:
     *        'polling' | 'paused' | 'error'
     * @param {number} [a.maxConsecutiveErrors=5]  after this many failed reads in a row the
     *        poller parks itself ('error' state) until the gate flips or resume() is called
     */
    const POLL_SKIPPED = Object.freeze({ skipped: true });
    function createPoller(a) {
        const read = a.read;
        const canPoll = a.canPoll || (() => ({ ok: true }));
        const onSample = a.onSample || (() => {});
        const onState = a.onState || (() => {});
        const maxErrors = isNum(a.maxConsecutiveErrors) ? a.maxConsecutiveErrors : 5;
        let inFlight = false;
        let timer = null;
        let intervalMs = 100;
        let state = 'paused';
        let reason = 'not started';
        let errors = 0;
        let clearImpl = null;
        let ticks = 0;
        let skipped = 0;
        let lastGateOk = null;

        function setState(s, r) {
            const rr = r || '';
            if (s === state && rr === reason) return;
            state = s;
            reason = rr;
            onState(s, rr);
        }

        async function tick() {
            ticks++;
            const gate = canPoll();
            const ok = !!(gate && gate.ok);
            if (ok !== lastGateOk) {
                lastGateOk = ok;
                if (ok) errors = 0; // gate re-opened → forgive a previous error streak
            }
            if (!ok) {
                setState('paused', (gate && gate.reason) || 'paused');
                return false;
            }
            if (errors >= maxErrors) {
                setState('error', 'read failed ' + errors + '× — paused (resume to retry)');
                return false;
            }
            if (inFlight) {
                skipped++; // single-flight: the previous read is still on the wire
                return false;
            }
            inFlight = true;
            try {
                const r = await read();
                // The read chose not to ask this time (its own slower cadence): that is
                // neither a sample nor a recovery. The error count and the state stay.
                if (r === POLL_SKIPPED) return false;
                errors = 0;
                onSample(r);
                setState('polling', '');
                return true;
            } catch (e) {
                errors++;
                setState('error', (e && e.message) || String(e));
                return false;
            } finally {
                inFlight = false;
            }
        }

        return {
            tick,
            /** Start (or restart at a new rate). `setIntervalImpl`/`clearIntervalImpl` are injectable for tests. */
            start(ms, setIntervalImpl, clearIntervalImpl) {
                this.stop();
                intervalMs = isNum(ms) && ms >= 20 ? Math.round(ms) : 100;
                const si =
                    setIntervalImpl || (typeof setInterval === 'function' ? setInterval : null);
                clearImpl =
                    clearIntervalImpl ||
                    (typeof clearInterval === 'function' ? clearInterval : null);
                if (!si) throw new Error('StudioAnalogIn poller: no setInterval available');
                timer = si(() => {
                    tick();
                }, intervalMs);
            },
            stop() {
                if (timer !== null && clearImpl) clearImpl(timer);
                timer = null;
            },
            /** Clear an error streak (user resume). */
            resume() {
                errors = 0;
            },
            get running() {
                return timer !== null;
            },
            get intervalMs() {
                return intervalMs;
            },
            get state() {
                return state;
            },
            get reason() {
                return reason;
            },
            get errors() {
                return errors;
            },
            get stats() {
                return { ticks, skipped, errors };
            }
        };
    }

    // ── loopback sweep ─────────────────────────────────────────────────────────
    /** Inclusive AO levels from..to by step, clamped to 0..5000 mV, integers. */
    function sweepPlan(fromMv, toMv, stepMv) {
        const from = isNum(fromMv) ? Math.max(0, Math.min(AO_MAX_MV, Math.round(fromMv))) : 0;
        const to = isNum(toMv) ? Math.max(0, Math.min(AO_MAX_MV, Math.round(toMv))) : AO_MAX_MV;
        const step = isNum(stepMv) && stepMv > 0 ? Math.round(stepMv) : 500;
        const out = [];
        if (to >= from) for (let v = from; v <= to; v += step) out.push(v);
        else for (let v = from; v >= to; v -= step) out.push(v);
        if (out[out.length - 1] !== to) out.push(to);
        return out;
    }

    /** Ordinary least squares y = slope·x + offset; null when < 2 finite points. */
    function fitLinear(xs, ys) {
        const pts = [];
        for (let i = 0; i < Math.min(xs.length, ys.length); i++) {
            if (isNum(xs[i]) && isNum(ys[i])) pts.push([xs[i], ys[i]]);
        }
        const n = pts.length;
        if (n < 2) return null;
        let sx = 0;
        let sy = 0;
        for (const [x, y] of pts) {
            sx += x;
            sy += y;
        }
        const mx = sx / n;
        const my = sy / n;
        let sxx = 0;
        let sxy = 0;
        for (const [x, y] of pts) {
            sxx += (x - mx) * (x - mx);
            sxy += (x - mx) * (y - my);
        }
        const slope = sxx > 0 ? sxy / sxx : NaN;
        const offset = my - slope * mx;
        let se = 0;
        let maxAbsErr = 0;
        for (const [x, y] of pts) {
            const e = y - (slope * x + offset);
            se += e * e;
            maxAbsErr = Math.max(maxAbsErr, Math.abs(e));
        }
        return { slope, offset, rmse: Math.sqrt(se / n), maxAbsErr, n };
    }

    /**
     * rows: [{aoMv, ai1Mv, ai2Mv}], ch: 1|2 (the input the cable feeds).
     * Returns {ch, fit, rows:[{aoMv, aiMv, errMv}], verdict:'ok'|'check'|'fail', text}.
     * Verdict: slope within ±5 % of 1, |offset| ≤ 150 mV and max |err| ≤ 150 mV → ok
     * (a loopback that reads AO + 1 V is linear but wrong — offset is diagnostic);
     * slope in ±15 % → check; else fail (an un-reworked board saturates near +10 V → fail).
     */
    function summarizeSweep(rows, ch) {
        const key = ch === 2 ? 'ai2Mv' : 'ai1Mv';
        const xs = rows.map((r) => r.aoMv);
        const ys = rows.map((r) => r[key]);
        const fit = fitLinear(xs, ys);
        const out = rows.map((r) => ({
            aoMv: r.aoMv,
            aiMv: r[key],
            errMv: fit ? r[key] - (fit.slope * r.aoMv + fit.offset) : NaN
        }));
        let verdict = 'fail';
        if (fit && isNum(fit.slope)) {
            const slopeOk = Math.abs(fit.slope - 1) <= 0.05;
            const offsetOk = Math.abs(fit.offset) <= 150;
            if (slopeOk && offsetOk && fit.maxAbsErr <= 150) verdict = 'ok';
            else if (Math.abs(fit.slope - 1) <= 0.15) verdict = 'check';
        }
        const text = fit
            ? 'slope ' +
              fit.slope.toFixed(4) +
              ' · offset ' +
              Math.round(fit.offset) +
              ' mV · max |err| ' +
              Math.round(fit.maxAbsErr) +
              ' mV · ' +
              fit.n +
              ' steps · ' +
              verdict
            : 'not enough points';
        return { ch: ch === 2 ? 2 : 1, fit, rows: out, verdict, text };
    }

    /** CSV of a sweep: ao_mv,ai1_mv,ai2_mv */
    function sweepCsv(rows) {
        const lines = ['ao_mv,ai1_mv,ai2_mv'];
        for (const r of rows || []) {
            lines.push(
                [r.aoMv, r.ai1Mv, r.ai2Mv].map((v) => (isNum(v) ? Math.round(v) : '')).join(',')
            );
        }
        return lines.join('\n') + '\n';
    }

    // ── strip chart (browser only) ─────────────────────────────────────────────
    /**
     * Draw both channels over the monitor window on a <canvas>. Returns false when
     * there is no usable canvas (Node, or the panel is not rendered).
     * @param {HTMLCanvasElement} canvas
     * @param {Array<{ms:number,a1:number,a2:number}>} samples
     * @param {object} [opts] {windowMs=30000, nowMs=Date.now(), colors}
     */
    function drawStripChart(canvas, samples, opts) {
        if (!canvas || typeof canvas.getContext !== 'function') return false;
        const ctx = canvas.getContext('2d');
        if (!ctx) return false;
        const o = opts || {};
        const W = canvas.width;
        const H = canvas.height;
        const windowMs = isNum(o.windowMs) ? o.windowMs : 30000;
        const now = isNum(o.nowMs) ? o.nowMs : Date.now();
        const colors = o.colors || {
            a1: '#00e676',
            a2: '#4fa8ff',
            grid: '#2d3640',
            zero: '#8b949e'
        };
        ctx.clearRect(0, 0, W, H);
        // grid: ±10, ±5 V; zero line brighter
        ctx.strokeStyle = colors.grid;
        ctx.lineWidth = 1;
        for (const v of [-10000, -5000, 5000, 10000]) {
            const y = H - barFraction(v) * H;
            ctx.beginPath();
            ctx.moveTo(0, Math.round(y) + 0.5);
            ctx.lineTo(W, Math.round(y) + 0.5);
            ctx.stroke();
        }
        ctx.strokeStyle = colors.zero;
        ctx.beginPath();
        ctx.moveTo(0, Math.round(H / 2) + 0.5);
        ctx.lineTo(W, Math.round(H / 2) + 0.5);
        ctx.stroke();
        const x = (ms) => W - ((now - ms) / windowMs) * W;
        for (const [key, color] of [
            ['a1', colors.a1],
            ['a2', colors.a2]
        ]) {
            ctx.strokeStyle = color;
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            let pen = false;
            for (const s of samples || []) {
                if (!isNum(s[key])) {
                    pen = false;
                    continue;
                }
                const px = x(s.ms);
                const py = H - barFraction(s[key]) * H;
                if (!pen) {
                    ctx.moveTo(px, py);
                    pen = true;
                } else ctx.lineTo(px, py);
            }
            ctx.stroke();
        }
        return true;
    }

    // ── calibration (firmware record version 2; docs/analog-calibration.md in the firmware repo) ──
    // The controller samples each point itself (1,024 conversions over 200 ms), holds the two
    // points in RAM and stores them only on a commit, where it checks the pair. The Studio
    // drives that sequence and shows what the controller answers; the controller's refusal
    // text is the authority, the checks here only spare the user a round trip.
    //
    // Two ways to make the points:
    //   'supply'  a floating bench supply, about −5.5 V and +5.5 V, the meter reading typed
    //             (method 1; the reference procedure, both polarities)
    //   'ao'      a BNC cable from Analog Out to the input; the Studio sets 500 mV and
    //             4500 mV. A typed meter reading is optional: with one at BOTH points the
    //             record is method 2, otherwise method 3 ("approximate": the output follows
    //             the 5 V panel rail and reads about 1.7 % high with panels dark). Needs the
    //             firmware feature `ai_cal_short_span`. The negative half is never exercised.
    const CAL = {
        NOMINAL_MV_PER_COUNT: 19800 / 4095, // V_adc = (Vin + 10 V) / 6, 3.3 V full scale, 12 bits
        NOMINAL_ZERO_COUNTS: (10000 / 19800) * 4095,
        METHODS: { driven: 1, aoMeter: 2, aoCommanded: 3 },
        LIMITS: {
            1: { minSpanMv: 8000, gainTol: 0.03 },
            2: { minSpanMv: 3000, gainTol: 0.03 },
            3: { minSpanMv: 3000, gainTol: 0.05 }
        },
        ZERO_TOL_MV: 300,
        SUPPLY_POINTS_MV: { A: -5500, B: 5500 },
        AO_POINTS_MV: { A: 500, B: 4500 },
        AO_METER_TOL_MV: 150, // a typed reading further than this from the commanded level is a typo or wrong wiring
        AO_SETTLE_MS: 300,
        CHECK_LIMIT_MV: 20,
        CHECK_ZERO_LIMIT_MV: 10,
        CHECK_READS: 50,
        DEADBAND_MAX_MV: 2000
    };

    function calMethodText(method) {
        return method === 1
            ? 'bench supply, meter'
            : method === 2
              ? 'Analog Out, meter'
              : method === 3
                ? 'Analog Out, commanded (approximate)'
                : method
                  ? 'method ' + method
                  : 'none';
    }

    /** '5.502' (volts, as a meter shows it) → integer mV, or null when not a voltage within ±10 V. */
    function parseVolts(text) {
        const t = String(text == null ? '' : text)
            .trim()
            .replace(',', '.');
        if (!t) return null;
        const v = Number(t);
        if (!Number.isFinite(v) || Math.abs(v) > 10) return null;
        return Math.round(v * 1000);
    }

    /**
     * The line through two points {raw (counts), mv}: mV = mvPerCount × (raw − zeroCounts).
     * gainPct and zeroMv are the departures from the nominal front end, the two numbers the
     * controller checks at commit. null when the points do not define a line.
     */
    function calLine(a, b) {
        if (!a || !b || !isNum(a.raw) || !isNum(b.raw) || !isNum(a.mv) || !isNum(b.mv)) return null;
        if (a.raw === b.raw || a.mv === b.mv) return null;
        const mvPerCount = (b.mv - a.mv) / (b.raw - a.raw);
        const zeroCounts = a.raw - a.mv / mvPerCount;
        return {
            mvPerCount,
            zeroCounts,
            gainPct: (mvPerCount / CAL.NOMINAL_MV_PER_COUNT - 1) * 100,
            zeroMv: (zeroCounts - CAL.NOMINAL_ZERO_COUNTS) * CAL.NOMINAL_MV_PER_COUNT
        };
    }

    /** calLine of one channel of a decoded record (Wire.decodeAnalogCal), or null. */
    function calLineOf(chRec) {
        if (!chRec || !chRec.valid) return null;
        return calLine({ raw: chRec.rawA, mv: chRec.mvA }, { raw: chRec.rawB, mv: chRec.mvB });
    }

    /**
     * What the controller will check at commit, checked here first.
     * @returns {{ok:boolean, problems:string[], line:object|null}}
     */
    function calPrecheck(method, a, b) {
        const lim = CAL.LIMITS[method] || CAL.LIMITS[1];
        const problems = [];
        const line = calLine(a, b);
        if (!a || !b || !isNum(a.mv) || !isNum(b.mv)) {
            return { ok: false, problems: ['both points are needed'], line: null };
        }
        const span = Math.abs(b.mv - a.mv);
        if (span < lim.minSpanMv) {
            problems.push(
                'the two voltages are ' +
                    (span / 1000).toFixed(2) +
                    ' V apart; this method needs at least ' +
                    lim.minSpanMv / 1000 +
                    ' V'
            );
        }
        if (!line) problems.push('the two points do not define a line');
        else {
            if (Math.abs(line.gainPct) > lim.gainTol * 100) {
                problems.push(
                    'gain is ' +
                        line.gainPct.toFixed(1) +
                        ' % from nominal (limit ' +
                        lim.gainTol * 100 +
                        ' %): a mistyped voltage, swapped leads, or a board fault'
                );
            }
            if (Math.abs(line.zeroMv) > CAL.ZERO_TOL_MV) {
                problems.push(
                    'zero is ' +
                        Math.round(line.zeroMv) +
                        ' mV from nominal (limit ' +
                        CAL.ZERO_TOL_MV +
                        ' mV)'
                );
            }
        }
        return { ok: problems.length === 0, problems, line };
    }

    /** Is a typed meter reading believable for an Analog Out point? */
    function aoTypedOk(typedMv, commandedMv) {
        return (
            isNum(typedMv) &&
            isNum(commandedMv) &&
            Math.abs(typedMv - commandedMv) <= CAL.AO_METER_TOL_MV
        );
    }

    /** Method of a finished pair: supply → 1; Analog Out → 2 only when BOTH points were typed. */
    function calMethodFor(mode, points) {
        if (mode !== 'ao') return CAL.METHODS.driven;
        const typed = points && points.A && points.A.typed && points.B && points.B.typed;
        return typed ? CAL.METHODS.aoMeter : CAL.METHODS.aoCommanded;
    }

    function isoDate(unixTime) {
        return isNum(unixTime) && unixTime > 0
            ? new Date(unixTime * 1000).toISOString().slice(0, 10)
            : '';
    }

    /**
     * Display rows of one channel of the record: [[label, text], …].
     * @param {object} chRec  one of Wire.decodeAnalogCal(...).channels
     */
    function calChannelRows(chRec) {
        if (!chRec) return [['state', '—']];
        const rows = [];
        const held =
            chRec.heldA || chRec.heldB
                ? ' · sampled, not stored: ' + (chRec.heldA ? 'A' : '') + (chRec.heldB ? 'B' : '')
                : '';
        if (!chRec.valid) {
            rows.push(['state', 'not calibrated (nominal scale)' + held]);
            rows.push(['deadband', chRec.deadbandMv + ' mV']);
            return rows;
        }
        const line = calLineOf(chRec);
        const date = isoDate(chRec.unixTime);
        rows.push([
            'state',
            'calibrated' + (date ? ' ' + date : '') + ' · ' + calMethodText(chRec.method) + held
        ]);
        rows.push(['point A', formatMv(chRec.mvA) + ' at ' + chRec.rawA.toFixed(1) + ' counts']);
        rows.push(['point B', formatMv(chRec.mvB) + ' at ' + chRec.rawB.toFixed(1) + ' counts']);
        if (line) {
            rows.push([
                'line',
                line.mvPerCount.toFixed(4) +
                    ' mV/count (' +
                    (line.gainPct >= 0 ? '+' : '') +
                    line.gainPct.toFixed(2) +
                    ' % from nominal) · zero ' +
                    (line.zeroMv >= 0 ? '+' : '') +
                    Math.round(line.zeroMv) +
                    ' mV from nominal'
            ]);
        }
        rows.push(['deadband', chRec.deadbandMv + ' mV']);
        return rows;
    }

    /** One line for the tool's status: 'AI1 calibrated 2026-12-13 · AI2 not calibrated'. */
    function calSummary(record) {
        if (!record) return 'no calibration record';
        const parts = record.channels.map((c, i) => {
            const date = isoDate(c.unixTime);
            return (
                'AI' +
                (i + 1) +
                ' ' +
                (c.valid
                    ? 'calibrated' + (date ? ' ' + date : '') + (c.method === 3 ? ' (approx.)' : '')
                    : 'not calibrated')
            );
        });
        if (record.oneGoodCopy) parts.push('one good stored copy: set the deadband again');
        return parts.join(' · ');
    }

    /**
     * A commit replaces the stored points with no history. '' unless an Analog Out
     * calibration would replace a bench-supply one (the more accurate record).
     */
    function calReplaceWarning(record, ch, mode) {
        const c = record && record.channels && record.channels[ch === 2 ? 1 : 0];
        if (mode !== 'ao' || !c || !c.valid || c.method !== CAL.METHODS.driven) return '';
        const date = isoDate(c.unixTime);
        return (
            'Analog In ' +
            (ch === 2 ? 2 : 1) +
            ' has a bench-supply calibration' +
            (date ? ' from ' + date : '') +
            '. An Analog Out calibration is less accurate and will replace it.'
        );
    }

    /**
     * '' unless both inputs are calibrated by different methods: a commanded Analog Out
     * gain is about 2 % low, so Mode 4 on "Analog In 1 minus 2" would see equal inputs differ.
     */
    function calMixedMethodNote(record) {
        const c = record && record.channels;
        if (!c || !c[0].valid || !c[1].valid || c[0].method === c[1].method) return '';
        return (
            'the two inputs were calibrated by different methods (' +
            calMethodText(c[0].method) +
            ' / ' +
            calMethodText(c[1].method) +
            '): use one method for both if Mode 4 follows Analog In 1 minus Analog In 2'
        );
    }

    /** The record as it goes into run_metadata.analog_cal (compact, no display text). */
    /**
     * opts.unknown: a calibration write got no clear answer and the record could not be
     * read back, so what the controller holds is not known. The run metadata then says so
     * (stored_unknown) and the record, when there is one, is only the last one read.
     */
    function calForRunMeta(record, opts) {
        const unknown = !!(opts && opts.unknown);
        if (!record) return unknown ? { stored_unknown: true } : null;
        const meta = calRecordMeta(record);
        if (unknown) meta.stored_unknown = true;
        return meta;
    }
    function calRecordMeta(record) {
        return {
            version: record.version,
            adc_bits: record.adcBits,
            source: record.source,
            flags: record.flags,
            channels: record.channels.map((c, i) => ({
                channel: i + 1,
                valid: c.valid,
                method: c.method,
                raw_a: c.rawA,
                mv_a: c.mvA,
                raw_b: c.rawB,
                mv_b: c.mvB,
                deadband_mv: c.deadbandMv,
                unix_time: c.unixTime
            }))
        };
    }

    // ── check (verification against a known voltage) ──
    /** Mean of the chosen channel over decoded GET_ANALOG_IN replies. */
    function meanOfReads(reads, ch) {
        const key = ch === 2 ? 'ain2Mv' : 'ain1Mv';
        const v = (reads || []).map((r) => r && r[key]).filter(isNum);
        if (!v.length) return NaN;
        return v.reduce((a, b) => a + b, 0) / v.length;
    }

    /**
     * Flags of one check, over ALL its reads: over range when any read was (a clipped sample pulls
     * the mean toward the true value, so the last read alone says too little), calibrated only when
     * every read was.
     */
    function checkFlags(reads, ch) {
        const list = (reads || []).filter(Boolean);
        const over = ch === 2 ? 'over2' : 'over1';
        const cal = ch === 2 ? 'cal2' : 'cal1';
        return {
            overRange: list.some((r) => !!r[over]),
            calibrated: list.length > 0 && list.every((r) => !!r[cal])
        };
    }

    /**
     * One check row: the residual and whether it is inside the limit (±10 mV at 0 V, ±20 mV
     * elsewhere). An over-range input is never a pass: its reading is the clip level, not the input.
     */
    function checkRow(ch, trueMv, readMv, flags) {
        const limitMv = trueMv === 0 ? CAL.CHECK_ZERO_LIMIT_MV : CAL.CHECK_LIMIT_MV;
        const errMv = isNum(readMv) && isNum(trueMv) ? readMv - trueMv : NaN;
        const overRange = !!(flags && flags.overRange);
        const row = {
            ch: ch === 2 ? 2 : 1,
            trueMv,
            readMv,
            errMv,
            limitMv,
            overRange,
            pass: !overRange && isNum(errMv) && Math.abs(errMv) <= limitMv
        };
        if (flags && 'calibrated' in flags) row.calibrated = !!flags.calibrated;
        return row;
    }

    function checkCsv(rows) {
        const lines = ['channel,true_mv,read_mv,err_mv,limit_mv,pass,over_range'];
        for (const r of rows || []) {
            lines.push(
                [
                    r.ch,
                    r.trueMv,
                    isNum(r.readMv) ? r.readMv.toFixed(1) : '',
                    isNum(r.errMv) ? r.errMv.toFixed(1) : '',
                    r.limitMv,
                    r.pass ? 'yes' : 'no',
                    r.overRange ? 'yes' : 'no'
                ].join(',')
            );
        }
        return lines.join('\n') + '\n';
    }

    // ── the saved calibration file (data repo, rigs/<rig-id>/calibration/) ──
    /** rigs/<rig-id>/calibration/analog_in_<mac>_<YYYY-MM-DDTHHMMZ>.json, or null without a rig id / MAC. */
    function calFilePath(rigId, mac, date) {
        const rig = String(rigId || '').trim();
        const m = String(mac || '')
            .trim()
            .toLowerCase()
            .replace(/[^0-9a-f]/g, '');
        if (!/^[A-Za-z0-9._-]+$/.test(rig) || rig.includes('..') || m.length !== 12) return null;
        const d = date instanceof Date ? date : new Date(date);
        if (Number.isNaN(d.getTime())) return null;
        const stamp = d.toISOString().slice(0, 16).replace(':', '') + 'Z'; // 2026-12-14T1532Z
        return 'rigs/' + rig + '/calibration/analog_in_' + m + '_' + stamp + '.json';
    }

    /**
     * The file's content. `a`: {rigId, mac, firmware, toolVersion, date, record, sessions, checks}
     * — `sessions` = what this Studio session did per channel ({channel, mode, method, points});
     * the controller's record alone does not hold the meter readings' provenance.
     */
    function calFileContent(a) {
        const d = a.date instanceof Date ? a.date : new Date(a.date);
        const doc = {
            schema: 'analog_in_calibration_v1',
            saved_at: d.toISOString(),
            rig_id: a.rigId || null,
            controller_mac: a.mac || null,
            firmware: a.firmware || null,
            tool: a.toolVersion || null,
            note:
                'The calibration belongs to this arena board and its Teensy as a pair. ' +
                'This file is a copy made at the time above: the calibration in force is the one stored on the controller.',
            record: calForRunMeta(a.record),
            channels: (a.record ? a.record.channels : []).map((c, i) => {
                const line = calLineOf(c);
                return {
                    channel: i + 1,
                    calibrated: !!c.valid,
                    method: c.method,
                    method_text: calMethodText(c.method),
                    approximate: c.method === 3,
                    calibrated_on: isoDate(c.unixTime) || null,
                    mv_per_count: line ? line.mvPerCount : null,
                    zero_counts: line ? line.zeroCounts : null,
                    gain_pct_from_nominal: line ? line.gainPct : null,
                    zero_mv_from_nominal: line ? line.zeroMv : null,
                    deadband_mv: c.deadbandMv
                };
            }),
            sessions: a.sessions || [],
            checks: a.checks || []
        };
        return JSON.stringify(doc, null, 2) + '\n';
    }

    // ── the calibration sequence ──
    /**
     * Drives one channel's calibration on the controller. DOM-free; all I/O is injected:
     * @param {object} io
     * @param {object} io.wire                     js/arena-wire-g6.js
     * @param {function(Uint8Array,string):Promise<{ok:boolean,payload?:Uint8Array,text?:string,resp?:*}>} io.send
     *        one logged round trip; `text` = the controller's reason on a refusal
     * @param {function():boolean} io.shortSpan    firmware has `ai_cal_short_span`
     * @param {function():Promise<number|null>} io.getAo     current Analog Out level, mV
     * @param {function(number):Promise<boolean>} io.setAo   true when the controller accepted it
     * @param {function():Promise<object|null>} [io.readRecord]  the stored record (decodeAnalogCal),
     *        read after a commit that got no reply, to learn whether it was stored
     * @param {function(number):Promise<void>} [io.sleep]
     * @param {function():number} [io.nowUnix]
     *
     * Steps: 'idle' → start() → 'A' → sample() → 'B' → sample() → 'ready' → commit() → 'idle'.
     * cancel() from any step discards the held points and restores Analog Out;
     * cancel({ keepAo: true }) leaves Analog Out alone (something else, a run, owns it now).
     * While a step is in flight every method, cancel() included, resolves to {ok:false}: nothing
     * was done, and the caller must say so. Every method resolves to {ok, text?, …}; nothing
     * here throws for a controller refusal.
     */
    /**
     * '' when a calibration WRITE may go out now, else the reason it may not.
     * s: { connected, hasCal, hasRecord, running, postmortem, batch, sweeping }
     */
    function calBlocked(s) {
        if (!s || !s.connected) return 'not connected';
        if (!s.hasCal) return 'this controller firmware has no analog input calibration';
        if (!s.hasRecord)
            return 'the calibration record could not be read (press Read): the firmware may be too old';
        if (s.running) return 'a run is active';
        if (s.postmortem) return 'a post-mortem owns the link';
        if (s.batch) return 'a batch program is running';
        if (s.rigApplying) return 'a new session rig is being applied to the controller';
        if (s.sweeping) return 'a loopback sweep is running';
        return '';
    }
    /**
     * '' when the Check reads (GET_ANALOG_IN) may go out now. A controller without the
     * analog inputs answers the opcode with an error on the arena, so the capability gates it.
     * s: { connected, hasAnalogIn, running, postmortem, closedLoop, batch, sweeping, calBusy }
     */
    function checkBlocked(s) {
        if (!s || !s.connected) return 'not connected';
        if (!s.hasAnalogIn) return 'this controller firmware cannot read the analog inputs';
        if (s.running) return 'a run is active';
        if (s.postmortem) return 'a post-mortem owns the link';
        if (s.closedLoop) return 'the closed loop is on: turn it off first';
        if (s.batch) return 'a batch program is running';
        if (s.rigApplying) return 'a new session rig is being applied to the controller';
        if (s.sweeping) return 'a loopback sweep is running';
        if (s.calBusy) return 'a calibration step is running';
        return '';
    }
    /**
     * What Cancel may do now. A run owns Analog Out, so a cancel during one drops the held
     * points and leaves the output alone. → { keepAo, text }
     */
    function cancelPlan(view, s) {
        const ao = !!view && view.mode === 'ao';
        const owned = !!s && (!!s.running || !!s.closedLoop);
        // After a commit whose outcome is not known, Cancel only drops the held points: it
        // says nothing about what is stored.
        const stored =
            s && s.commitUnknown
                ? 'cancelled. It is NOT known whether the last commit was stored: press Read'
                : 'cancelled: the stored calibration is unchanged';
        return {
            keepAo: ao && owned,
            text: ao && owned ? stored + '. Analog Out was left as the run has it' : stored
        };
    }

    function createCalFlow(io) {
        const W = io.wire;
        const sleep = io.sleep || ((ms) => new Promise((r) => setTimeout(r, ms)));
        const nowUnix = io.nowUnix || (() => Math.floor(Date.now() / 1000));
        let st = fresh();
        let busy = false;

        function fresh() {
            return { step: 'idle', ch: null, mode: null, points: {}, prevAoMv: null };
        }
        function view() {
            return {
                step: st.step,
                ch: st.ch,
                mode: st.mode,
                points: Object.assign({}, st.points),
                targetMv:
                    st.step === 'A' || st.step === 'B'
                        ? (st.mode === 'ao' ? CAL.AO_POINTS_MV : CAL.SUPPLY_POINTS_MV)[st.step]
                        : null,
                method: st.step === 'ready' ? calMethodFor(st.mode, st.points) : null,
                busy
            };
        }
        async function restoreAo() {
            if (st.mode !== 'ao' || st.prevAoMv == null) return true;
            return !!(await io.setAo(st.prevAoMv));
        }
        async function driveAo(point) {
            const ok = await io.setAo(CAL.AO_POINTS_MV[point]);
            if (ok) await sleep(CAL.AO_SETTLE_MS);
            return !!ok;
        }
        // Leave the sequence: best-effort discard, Analog Out back where it was.
        async function leave(text) {
            let restored = true;
            try {
                if (st.ch) await io.send(W.encodeAnalogCalDiscard(st.ch), 'discard held points');
                restored = await restoreAo();
            } catch (_) {
                restored = false;
            }
            const wasAo = st.mode === 'ao';
            st = fresh();
            return { ok: false, text, aoRestored: !wasAo || restored };
        }
        async function guarded(fn) {
            if (busy) return { ok: false, text: 'the previous step is still running' };
            busy = true;
            try {
                return await fn();
            } finally {
                busy = false;
            }
        }

        return {
            view,
            get step() {
                return st.step;
            },
            start(ch, mode) {
                return guarded(async () => {
                    if (st.step !== 'idle')
                        return { ok: false, text: 'a calibration is in progress' };
                    const c = ch === 2 ? 2 : 1;
                    const m = mode === 'ao' ? 'ao' : 'supply';
                    if (m === 'ao' && !io.shortSpan()) {
                        return {
                            ok: false,
                            text: 'this firmware cannot calibrate from Analog Out (it needs points 8 V apart): use the bench supply method, or update the controller firmware'
                        };
                    }
                    st = fresh();
                    st.ch = c;
                    st.mode = m;
                    if (m === 'ao') {
                        st.prevAoMv = await io.getAo();
                        if (st.prevAoMv == null) {
                            st = fresh();
                            return { ok: false, text: 'could not read the Analog Out level' };
                        }
                    }
                    // A point left by an abandoned attempt must never pair with a new one.
                    const r = await io.send(W.encodeAnalogCalDiscard(c), 'discard held points');
                    if (!r || !r.ok) {
                        const t = (r && r.text) || 'the controller refused to start';
                        st = fresh();
                        return { ok: false, text: t };
                    }
                    st.step = 'A';
                    if (m === 'ao' && !(await driveAo('A'))) {
                        return leave(
                            'Analog Out refused the level: set its role to programmable in the I/O tool and start again'
                        );
                    }
                    return { ok: true, view: view() };
                });
            },
            /**
             * Sample the current point. typedMv: the meter reading (required for 'supply',
             * optional for 'ao' — null/undefined means "use the commanded level").
             */
            sample(typedMv) {
                return guarded(async () => {
                    if (st.step !== 'A' && st.step !== 'B') {
                        return { ok: false, text: 'no point is waiting to be sampled' };
                    }
                    const point = st.step;
                    const typed = isNum(typedMv);
                    let mv;
                    if (st.mode === 'ao') {
                        const cmd = CAL.AO_POINTS_MV[point];
                        if (typed && !aoTypedOk(typedMv, cmd)) {
                            return {
                                ok: false,
                                text:
                                    'the typed reading is more than ' +
                                    CAL.AO_METER_TOL_MV +
                                    ' mV from the ' +
                                    cmd +
                                    ' mV that Analog Out was set to: check the reading and the cable'
                            };
                        }
                        mv = typed ? Math.round(typedMv) : cmd;
                    } else {
                        if (!typed) return { ok: false, text: 'type the meter reading first' };
                        if (Math.abs(typedMv) > 10000) {
                            return { ok: false, text: 'the voltage must be within ±10 V' };
                        }
                        mv = Math.round(typedMv);
                    }
                    const r = await io.send(
                        W.encodeAnalogCalSample(st.ch, point, mv),
                        'sample point ' + point + ' at ' + mv + ' mV'
                    );
                    if (!r || !r.ok) {
                        return {
                            ok: false,
                            text: (r && r.text) || 'the controller refused the point'
                        };
                    }
                    const stats = W.decodeAnalogCalSample(r.resp);
                    if (!stats) return { ok: false, text: 'unreadable sample reply' };
                    st.points[point] = { mv, typed, raw: stats.mean, stats };
                    if (point === 'A') {
                        st.step = 'B';
                        if (st.mode === 'ao' && !(await driveAo('B'))) {
                            return leave(
                                'Analog Out refused the level for point B: calibration cancelled'
                            );
                        }
                    } else {
                        st.step = 'ready';
                    }
                    const out = { ok: true, point, mv, stats, view: view() };
                    if (st.step === 'ready') {
                        out.precheck = calPrecheck(
                            calMethodFor(st.mode, st.points),
                            st.points.A,
                            st.points.B
                        );
                    }
                    return out;
                });
            },
            commit() {
                return guarded(async () => {
                    if (st.step !== 'ready') return { ok: false, text: 'sample both points first' };
                    const method = calMethodFor(st.mode, st.points);
                    // Method 1 goes without the method byte: the frame every ai_cal firmware knows.
                    const stamp = nowUnix();
                    const bytes =
                        method === CAL.METHODS.driven
                            ? W.encodeAnalogCalCommit(st.ch, stamp)
                            : W.encodeAnalogCalCommit(st.ch, stamp, method);
                    const r = await io.send(bytes, 'commit (' + calMethodText(method) + ')');
                    let record = null;
                    if (r && r.ok) {
                        record = W.decodeAnalogCal(r.resp);
                    } else if (r && r.noReply && io.readRecord) {
                        // No reply is not a refusal: the controller may have stored the record
                        // and the reply was lost. The stored time stamp is this commit's own.
                        let back = null;
                        try {
                            back = await io.readRecord();
                        } catch (_) {
                            back = null;
                        }
                        const c = back && back.channels && back.channels[st.ch - 1];
                        if (!c) {
                            return {
                                ok: false,
                                unknown: true,
                                text: 'no reply to the commit, and the record could not be read back: it is not known whether the calibration was stored. Press Read, then Cancel'
                            };
                        }
                        // This commit's own record: its time stamp AND both of its voltages.
                        const mine =
                            c.valid &&
                            c.unixTime === stamp >>> 0 &&
                            c.mvA === st.points.A.mv &&
                            c.mvB === st.points.B.mv;
                        if (!mine) {
                            return {
                                ok: false,
                                text: 'no reply to the commit; the record read back afterward is unchanged'
                            };
                        }
                        record = back;
                    } else {
                        // The points stay held on the controller: the user cancels or commits again.
                        return {
                            ok: false,
                            text: (r && r.text) || 'the controller refused the commit'
                        };
                    }
                    const done = {
                        ok: true,
                        channel: st.ch,
                        mode: st.mode,
                        method,
                        points: st.points,
                        record,
                        confirmedByReadBack: !(r && r.ok)
                    };
                    done.aoRestored = await restoreAo();
                    st = fresh();
                    return done;
                });
            },
            cancel(opts) {
                return guarded(async () => {
                    if (st.step === 'idle') return { ok: true, aoRestored: true, aoKept: false };
                    const keepAo = !!(opts && opts.keepAo) && st.mode === 'ao';
                    if (keepAo) st.prevAoMv = null; // restoreAo() then leaves the output alone
                    const r = await leave('cancelled');
                    return { ok: true, aoRestored: r.aoRestored, aoKept: keepAo };
                });
            }
        };
    }

    const StudioAnalogIn = {
        FULL_SCALE_MV,
        AO_MAX_MV,
        AIN_FLAGS,
        formatMv,
        barFraction,
        describeFlags,
        median,
        createMonitor,
        createPoller,
        POLL_SKIPPED,
        sweepPlan,
        fitLinear,
        summarizeSweep,
        sweepCsv,
        drawStripChart,
        CAL,
        calMethodText,
        parseVolts,
        calLine,
        calLineOf,
        calPrecheck,
        calBlocked,
        checkBlocked,
        cancelPlan,
        aoTypedOk,
        calMethodFor,
        calChannelRows,
        calSummary,
        calReplaceWarning,
        calMixedMethodNote,
        calForRunMeta,
        meanOfReads,
        checkFlags,
        checkRow,
        checkCsv,
        calFilePath,
        calFileContent,
        createCalFlow
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = StudioAnalogIn;
    global.StudioAnalogIn = StudioAnalogIn;
})(typeof window !== 'undefined' ? window : globalThis);
