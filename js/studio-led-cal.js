/**
 * studio-led-cal.js: measure the stimulus LED's percent → Analog Out curve with the Qwiic
 * broadband light sensor (TSL2591), for the rig YAML `devices:` LED entry.
 *
 * The page supplies the hardware (set Analog Out, configure and read the sensor, sleep);
 * everything here is pure or takes those as functions, so Node tests run it against a
 * simulated LED.
 *
 *   sweep()    dark reading → sensor gain chosen at the full level → N levels from off
 *              to full, each averaged → refuses saturation and a too-small signal
 *   analyze()  dark-subtracted signal, which sensor channel, monotonic check
 *   buildCurve() normalized [percent of maximum, mV] points for the rig file
 *   verify()   drives a few percents through the new curve and measures them again
 *   rigYaml()  the `devices:` entry to paste into the rig file
 *   recordContent() the dated record: per step the Analog Out level and the RAW counts of
 *              both sensor channels, gain, integration time, dark reading, sensor part and
 *              address, and an optional sensor scale, so absolute intensity can be derived
 *              later. The rig file never holds sensor counts or absolute units.
 *
 * The LED always goes back to its off level, also after an error or a cancel.
 *
 * The LED can be on Analog Out or on PWM (Digital IO 3 or 4). A "level" is in the drive's
 * own unit: mV (0 to 5000) or thousandths of duty (0 to 1000). The code keeps the names
 * `mv` / `setAo` from the Analog Out case; `maxLevel` and `drive` say which unit it is.
 *
 * Classic dual-export module (window.StudioLedCal + CommonJS).
 */
(function (root) {
    'use strict';

    const GAINS = ['max', 'high', 'med', 'low']; // most sensitive first
    const GAIN_FACTOR = { low: 1, med: 25, high: 428, max: 9876 };
    const ATIME_MS = 200; // 65535 full scale (100 ms stops at 36863)
    const CEILING = 65535;
    const TARGET_MAX_FRACTION = 0.8; // the full level must stay under this part of full scale
    const MIN_SIGNAL_COUNTS = 400; // dark-subtracted counts at full, or the sweep is refused
    const MONOTONIC_TOLERANCE = 0.02; // a step may fall this part of the maximum (noise)
    const VERIFY_PERCENTS = [5, 10, 25, 50, 75, 100];
    const VERIFY_LIMIT_PCT = 3; // measured − requested, in percent of maximum
    const CURVE_PERCENTS = [1, 2, 5, 10, 15, 20, 30, 40, 50, 60, 70, 80, 90, 100];
    const DEFAULTS = { steps: 26, reads: 3, settleMs: 80 };

    class LedCalError extends Error {
        constructor(code, message) {
            super(message);
            this.name = 'LedCalError';
            this.code = code;
        }
    }

    const PWM_MAX_PERIOD_US = 20000; // the sensor integrates 200 ms: at least 10 periods

    /** The levels of a sweep, from off to full, both ends included. `maxLevel`: 5000 (mV) or 1000 (duty). */
    function planLevels(offMv, fullMv, steps, maxLevel) {
        const n = Math.max(5, Math.min(101, Math.round(Number(steps) || DEFAULTS.steps)));
        const max = maxLevel > 0 ? Number(maxLevel) : 5000;
        const ok = (v) => Number.isInteger(v) && v >= 0 && v <= max;
        if (!ok(offMv) || !ok(fullMv) || offMv === fullMv)
            throw new LedCalError(
                'BAD_RANGE',
                max === 5000
                    ? 'The off and full levels must be different, 0 to 5000 mV.'
                    : 'The off and full duty must be different, 0 to ' + max + ' thousandths.'
            );
        const out = [];
        for (let i = 0; i < n; i++) {
            const mv = Math.round(offMv + ((fullMv - offMv) * i) / (n - 1));
            if (!out.length || out[out.length - 1] !== mv) out.push(mv);
        }
        return out;
    }

    function mean(list, key) {
        return list.reduce((s, r) => s + r[key], 0) / list.length;
    }

    /** Average several sensor reads ({full, ir, sat}) into one. `sat` if any read was. */
    function averageReads(reads) {
        return {
            full: mean(reads, 'full'),
            ir: mean(reads, 'ir'),
            sat: reads.some((r) => r.sat),
            n: reads.length
        };
    }

    /**
     * Run the sweep. `io`: { setAo(mv), configure({gain, atime_ms}), read() → {full, ir, sat},
     * sleep(ms), cancelled() → bool, onProgress({phase, i, n, mv}) }.
     * → { offMv, fullMv, gain, atimeMs, dark, steps: [{mv, full, ir, sat}], at }
     */
    async function sweep(io, opts) {
        const o = Object.assign({}, DEFAULTS, opts || {});
        const levels = planLevels(o.offMv, o.fullMv, o.steps, o.maxLevel);
        const progress = io.onProgress || (() => {});
        const check = () => {
            if (io.cancelled && io.cancelled()) throw new LedCalError('CANCELLED', 'Cancelled.');
        };
        const settle = o.settleMs + ATIME_MS * 2;
        const measure = async () => {
            await io.sleep(settle);
            const reads = [];
            for (let k = 0; k < o.reads; k++) {
                check();
                reads.push(await io.read());
                if (k < o.reads - 1) await io.sleep(ATIME_MS + 20);
            }
            return averageReads(reads);
        };
        try {
            // 1. Gain: the most sensitive one that keeps the full level under the target.
            await io.setAo(o.fullMv);
            let gain = null;
            for (const g of GAINS) {
                check();
                progress({ phase: 'gain', gain: g });
                await io.configure({ gain: g, atime_ms: ATIME_MS });
                const r = await measure();
                if (!r.sat && Math.max(r.full, r.ir) < CEILING * TARGET_MAX_FRACTION) {
                    gain = g;
                    break;
                }
            }
            if (!gain)
                throw new LedCalError(
                    'SATURATED',
                    'The sensor saturates at the full level even at its lowest gain. Move it away from the LED or cover it with a neutral filter.'
                );
            // 2. Dark reading at the off level, at that gain.
            await io.setAo(o.offMv);
            progress({ phase: 'dark' });
            const dark = await measure();
            // 3. The levels, from off to full.
            const steps = [];
            for (let i = 0; i < levels.length; i++) {
                check();
                progress({ phase: 'sweep', i: i + 1, n: levels.length, mv: levels[i] });
                await io.setAo(levels[i]);
                const r = await measure();
                steps.push({ mv: levels[i], full: r.full, ir: r.ir, sat: r.sat });
            }
            return {
                offMv: o.offMv,
                fullMv: o.fullMv,
                gain: gain,
                atimeMs: ATIME_MS,
                reads: o.reads,
                dark: { full: dark.full, ir: dark.ir },
                steps: steps,
                at: new Date().toISOString()
            };
        } finally {
            try {
                await io.setAo(o.offMv); // the LED never stays lit
            } catch (_) {
                /* the link is gone: nothing more to do */
            }
        }
    }

    /**
     * Dark-subtract and check a sweep. → { ok, problems: [], channel: 'full'|'ir',
     * maxSignal, points: [{mv, signal, frac}] } (points in sweep order, off → full).
     */
    function analyze(sw) {
        const problems = [];
        const sig = (ch) => sw.steps.map((s) => s[ch] - sw.dark[ch]);
        const span = (list) => Math.max.apply(null, list) - Math.min.apply(null, list);
        // The channel with the larger response: `full` for a visible LED, `ir` for an infrared one.
        const channel = span(sig('ir')) > span(sig('full')) * 0.9 ? 'ir' : 'full';
        const signal = sig(channel);
        const maxSignal = Math.max.apply(null, signal);
        if (sw.steps.some((s) => s.sat)) problems.push('The sensor saturated during the sweep.');
        if (!(maxSignal >= MIN_SIGNAL_COUNTS))
            problems.push(
                'The signal is too small (' +
                    Math.round(maxSignal) +
                    ' counts above dark; ' +
                    MIN_SIGNAL_COUNTS +
                    ' needed). Move the sensor closer to the LED and shield it from room light.'
            );
        // Monotonic within noise: no step may fall more than the tolerance below the running maximum.
        let runMax = -Infinity;
        let worst = 0;
        for (const v of signal) {
            if (runMax - v > worst) worst = runMax - v;
            if (v > runMax) runMax = v;
        }
        if (maxSignal > 0 && worst > maxSignal * MONOTONIC_TOLERANCE)
            problems.push(
                'The light does not rise steadily from the off level to the full level (a drop of ' +
                    ((100 * worst) / maxSignal).toFixed(1) +
                    ' % of maximum). Check the off and full levels, and for changing room light.'
            );
        const points = sw.steps.map((s, i) => ({
            mv: s.mv,
            signal: signal[i],
            frac: maxSignal > 0 ? Math.max(0, signal[i]) / maxSignal : 0
        }));
        return { ok: problems.length === 0, problems, channel, maxSignal, points };
    }

    /**
     * The rig-file curve from an analysis: [[percent, mV], …] at CURVE_PERCENTS. The measured
     * fractions are made non-decreasing (running maximum) and each percent is placed by a
     * straight line between the two measured levels around it.
     */
    function buildCurve(an) {
        const pts = [];
        let run = 0;
        for (const p of an.points) {
            run = Math.max(run, p.frac);
            pts.push({ mv: p.mv, frac: run });
        }
        const curve = [];
        for (const pct of CURVE_PERCENTS) {
            const f = pct / 100;
            let mv = pts[pts.length - 1].mv;
            for (let i = 0; i < pts.length; i++) {
                if (pts[i].frac >= f) {
                    if (i === 0 || pts[i].frac === pts[i - 1].frac) mv = pts[i].mv;
                    else {
                        const a = pts[i - 1];
                        const b = pts[i];
                        mv = a.mv + ((f - a.frac) / (b.frac - a.frac)) * (b.mv - a.mv);
                    }
                    break;
                }
            }
            curve.push([pct, Math.round(mv)]);
        }
        return curve;
    }

    /**
     * Drive VERIFY_PERCENTS through `toMv(percent)` and measure. Same `io` as sweep().
     * → { rows: [{percent, mv, measured, err, pass}], pass, limit }
     */
    async function verify(io, sw, an, toMv) {
        const rows = [];
        const progress = io.onProgress || (() => {});
        try {
            await io.configure({ gain: sw.gain, atime_ms: sw.atimeMs });
            for (let i = 0; i < VERIFY_PERCENTS.length; i++) {
                if (io.cancelled && io.cancelled())
                    throw new LedCalError('CANCELLED', 'Cancelled.');
                const pct = VERIFY_PERCENTS[i];
                const mv = toMv(pct);
                progress({ phase: 'verify', i: i + 1, n: VERIFY_PERCENTS.length, mv: mv });
                await io.setAo(mv);
                await io.sleep(DEFAULTS.settleMs + sw.atimeMs * 2);
                const reads = [];
                for (let k = 0; k < sw.reads; k++) {
                    reads.push(await io.read());
                    if (k < sw.reads - 1) await io.sleep(sw.atimeMs + 20);
                }
                const r = averageReads(reads);
                const measured = (100 * (r[an.channel] - sw.dark[an.channel])) / an.maxSignal;
                const err = measured - pct;
                rows.push({
                    percent: pct,
                    mv: mv,
                    measured: measured,
                    err: err,
                    sat: r.sat,
                    pass: !r.sat && Math.abs(err) <= VERIFY_LIMIT_PCT
                });
            }
        } finally {
            try {
                await io.setAo(sw.offMv);
            } catch (_) {
                /* link gone */
            }
        }
        return { rows: rows, pass: rows.every((r) => r.pass), limit: VERIFY_LIMIT_PCT };
    }

    const yamlText = (s) => "'" + String(s).replace(/'/g, "''") + "'";

    /**
     * Why this PWM period cannot be calibrated with the light sensor, or ''. The sensor
     * integrates 200 ms; a long period would beat against it.
     */
    function pwmPeriodProblem(periodUs) {
        return periodUs > PWM_MAX_PERIOD_US
            ? 'The PWM period is longer than ' +
                  PWM_MAX_PERIOD_US / 1000 +
                  ' ms: the light sensor cannot average it. Use a shorter period for the measurement.'
            : '';
    }

    /**
     * The `devices:` entry for the rig file. `d`: {name, driver, wavelengthNm, offMv, fullMv,
     * curve, date, drive: 'analog' | 'pwm', channel: 3 | 4, periodUs}. For PWM the levels are
     * thousandths of duty.
     */
    function rigYaml(d) {
        const pwm = d.drive === 'pwm';
        const lines = [
            'devices:',
            '  - name: ' + (d.name || 'stim_led'),
            '    kind: led',
            '    connectors: [' + (pwm ? 'digital_io_' + d.channel : 'analog_out') + ']'
        ];
        if (pwm) lines.push('    drive: pwm');
        if (d.driver) lines.push('    driver: ' + yamlText(d.driver));
        if (d.wavelengthNm) lines.push('    wavelength_nm: ' + d.wavelengthNm);
        if (pwm) {
            lines.push(
                '    period_us: ' + d.periodUs + ' # PWM period (shared by Digital IO 3 and 4)'
            );
            lines.push('    off_duty: ' + d.offMv + ' # duty in thousandths for 0 %');
            lines.push('    full_duty: ' + d.fullMv + ' # duty in thousandths for 100 %');
        } else {
            lines.push('    off_mv: ' + d.offMv + ' # Analog Out level for 0 %');
            lines.push('    full_mv: ' + d.fullMv + ' # Analog Out level for 100 %');
        }
        if (d.curve && d.curve.length) {
            lines.push('    calibrated: ' + String(d.date || '').slice(0, 10));
            lines.push(
                '    curve: # measured: [percent of maximum, ' +
                    (pwm ? 'duty in thousandths' : 'mV') +
                    ']'
            );
            for (const p of d.curve) lines.push('      - [' + p[0] + ', ' + p[1] + ']');
        }
        return lines.join('\n') + '\n';
    }

    /** rigs/<rig-id>/calibration/led_<name>_<stamp>.json, or null for a bad rig id / name. */
    function recordPath(rigId, name, date) {
        const rig = String(rigId || '').trim();
        const n = String(name || 'stim_led').trim();
        if (!/^[A-Za-z0-9._-]+$/.test(rig) || rig.includes('..')) return null;
        if (!/^[A-Za-z0-9_-]+$/.test(n)) return null;
        const d = date instanceof Date ? date : new Date(date);
        if (Number.isNaN(d.getTime())) return null;
        const stamp = d.toISOString().slice(0, 16).replace(':', '') + 'Z';
        return 'rigs/' + rig + '/calibration/led_' + n + '_' + stamp + '.json';
    }

    /**
     * The record's content. `a`: {rigId, mac, firmware, toolVersion, date, led: {name, driver,
     * wavelengthNm}, sensor: {part, address, mux}, sweep, analysis, curve, verify,
     * sensorScale: {value, unit, wavelength_nm} | null, absoluteAtFull: {value, unit} | null}.
     */
    function recordContent(a) {
        const d = a.date instanceof Date ? a.date : new Date(a.date);
        const sw = a.sweep;
        const pwm = !!(a.led && a.led.drive === 'pwm');
        const levelKey = pwm ? 'duty' : 'ao_mv';
        const doc = {
            schema: 'led_calibration_v1',
            saved_at: d.toISOString(),
            rig_id: a.rigId || null,
            controller_id: a.mac || null,
            firmware: a.firmware || null,
            tool_version: a.toolVersion || null,
            led: {
                name: (a.led && a.led.name) || 'stim_led',
                driver: (a.led && a.led.driver) || null,
                wavelength_nm: (a.led && a.led.wavelengthNm) || null
            },
            sensor: Object.assign({ part: 'TSL2591' }, a.sensor || {}, {
                gain: sw.gain,
                gain_factor: GAIN_FACTOR[sw.gain],
                integration_ms: sw.atimeMs,
                reads_per_step: sw.reads,
                // Multiply dark-subtracted counts (at this gain and integration time) by `value`
                // to get `unit`. null = the sensor itself was not calibrated.
                scale: a.sensorScale || null
            }),
            measured_at: sw.at,
            // How the LED is driven. level_unit says what every level below is in: 'mV' on
            // Analog Out (keys off_mv / full_mv / ao_mv), 'duty_thousandths' on PWM (keys
            // off_duty / full_duty / duty).
            drive: pwm
                ? {
                      type: 'pwm',
                      connector: 'digital_io_' + a.led.channel,
                      period_us: a.led.periodUs,
                      level_unit: 'duty_thousandths'
                  }
                : { type: 'analog', connector: 'analog_out', level_unit: 'mV' },
            [pwm ? 'off_duty' : 'off_mv']: sw.offMv,
            [pwm ? 'full_duty' : 'full_mv']: sw.fullMv,
            dark: { full: sw.dark.full, ir: sw.dark.ir },
            // RAW counts of both channels per step (not dark-subtracted).
            steps: sw.steps.map((s) => ({
                [levelKey]: s.mv,
                full: s.full,
                ir: s.ir,
                saturated: !!s.sat
            })),
            channel_used: a.analysis.channel,
            max_signal_counts: a.analysis.maxSignal,
            // Entered by the user from another instrument, at 100 %. null when not entered.
            absolute_at_full: a.absoluteAtFull || null,
            curve: a.curve, // [percent of maximum, level]: the points written to the rig file
            verify: a.verify
                ? {
                      limit_pct: a.verify.limit,
                      pass: a.verify.pass,
                      rows: a.verify.rows.map((r) => ({
                          percent: r.percent,
                          [levelKey]: r.mv,
                          measured_pct: Math.round(r.measured * 100) / 100,
                          err_pct: Math.round(r.err * 100) / 100,
                          pass: r.pass
                      }))
                  }
                : null
        };
        return JSON.stringify(doc, null, 2) + '\n';
    }

    /** "5 %: 5.4 % (+0.4) · …" for the Console. */
    function verifyText(v) {
        return v.rows
            .map((r) => {
                const err = Math.round(r.err * 10) / 10 || 0; // never "-0.0"
                return (
                    r.percent +
                    ' %: ' +
                    r.measured.toFixed(1) +
                    ' % (' +
                    (err >= 0 ? '+' : '') +
                    err.toFixed(1) +
                    ')' +
                    (r.pass ? '' : ' ✗')
                );
            })
            .join(' · ');
    }

    const api = {
        GAINS,
        ATIME_MS,
        MIN_SIGNAL_COUNTS,
        VERIFY_PERCENTS,
        VERIFY_LIMIT_PCT,
        CURVE_PERCENTS,
        DEFAULTS,
        LedCalError,
        planLevels,
        averageReads,
        sweep,
        analyze,
        buildCurve,
        verify,
        pwmPeriodProblem,
        rigYaml,
        recordPath,
        recordContent,
        verifyText
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.StudioLedCal = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
