/**
 * studio-devices.js: the rig YAML `devices:` section (what is cabled to the controller's
 * connectors) and the stimulus LED's percent → Analog Out level.
 *
 *   devices:
 *     - name: stim_led
 *       kind: led
 *       connectors: [analog_out]      # a LIST: later devices use several connectors
 *       driver: BuckPuck 3021         # free text
 *       wavelength_nm: 617
 *       off_mv: 5000                  # Analog Out level for 0 %
 *       full_mv: 1650                 # Analog Out level for 100 %
 *       curve:                        # optional, measured: [percent of maximum, mV]
 *         - [1, 4080]
 *         - [50, 3010]
 *         - [100, 1650]
 *       calibrated: 2026-12-14        # optional, the date of the measurement
 *
 * The LED can also be switched by PWM on Digital IO 3 or 4 (one of the two, never both):
 *
 *     - name: stim_led
 *       kind: led
 *       connectors: [digital_io_3]    # digital_io_3 | digital_io_4 → drive: pwm
 *       drive: pwm                    # optional: follows from the connector
 *       period_us: 1000               # PWM period, 100 to 1000000 (shared by both ports)
 *       off_duty: 0                   # duty in thousandths for 0 % (default 0)
 *       full_duty: 1000               # duty in thousandths for 100 % (default 1000)
 *       curve:                        # optional, measured: [percent of maximum, duty]
 *         - [50, 480]
 *         - [100, 1000]
 *
 * One spec shape serves both: `offLevel` / `fullLevel` / `curve` are in the drive's own
 * unit (mV on Analog Out, thousandths of duty on PWM), `maxLevel` is the top of that unit.
 * `offMv` / `fullMv` repeat the levels for an Analog Out LED and are null for PWM.
 *
 * Rules:
 *  - Tolerant, like parseRigIo: never throws; a bad entry becomes a warning.
 *  - Every kind is kept (name, kind, connectors), with a warning for a kind this Studio
 *    does not know. Only `kind: led` has behavior today.
 *  - A rig file WITHOUT a `devices:` section is a legacy rig: `declared` is false and the
 *    built-in BuckPuck curve stays (the same mV as before, byte for byte).
 *  - A `devices:` section without an LED means the rig has no stimulus LED.
 *  - The curve holds only normalized points (percent of maximum → mV). Sensor counts and
 *    absolute units live in the calibration record, never in the rig file.
 *  - Without `curve`, the level is linear between `off_mv` and `full_mv`: "entered, not
 *    measured".
 *
 * Classic dual-export module (window.StudioDevices + CommonJS). No DOM, no I/O.
 */
(function (root) {
    'use strict';

    const AO_MIN_MV = 0;
    const AO_MAX_MV = 5000;
    const DUTY_MAX = 1000; // thousandths, the unit of the controller's PWM command
    const PWM_PERIOD_MIN_US = 100;
    const PWM_PERIOD_MAX_US = 1000000;
    const PWM_PERIOD_DEFAULT_US = 1000;
    const PWM_CONNECTORS = { digital_io_3: 3, digital_io_4: 4 };
    const KNOWN_KINDS = ['led'];
    const CONNECTORS = [
        'analog_out',
        'analog_in',
        'digital_io_1',
        'digital_io_2',
        'digital_io_3',
        'digital_io_4',
        'qwiic'
    ];

    const isObj = (v) => !!v && typeof v === 'object' && !Array.isArray(v);
    const isMv = (v) => Number.isFinite(v) && v >= AO_MIN_MV && v <= AO_MAX_MV;
    const isDuty = (v) => Number.isFinite(v) && v >= 0 && v <= DUTY_MAX;

    function connectorList(raw, warnings, name) {
        const list = Array.isArray(raw) ? raw : raw == null ? [] : [raw];
        const out = [];
        for (const c of list) {
            const key = String(c).trim().toLowerCase();
            if (!CONNECTORS.includes(key)) {
                warnings.push(
                    'devices: ' +
                        name +
                        ': unknown connector "' +
                        c +
                        '" (' +
                        CONNECTORS.join(', ') +
                        ')'
                );
                continue;
            }
            if (!out.includes(key)) out.push(key);
        }
        return out;
    }

    /**
     * Curve points [[percent, level], …] → sorted, checked; null when unusable. `unit` =
     * {key: 'mv' | 'duty', label: 'mV' | 'duty', max, ok(v)}.
     */
    function parseCurve(raw, offMv, fullMv, warnings, name, unit) {
        const u = unit || { key: 'mv', label: 'mV', max: AO_MAX_MV, ok: isMv };
        if (raw == null) return null;
        if (!Array.isArray(raw)) {
            warnings.push(
                'devices: ' + name + ': curve must be a list of [percent, ' + u.label + '] pairs'
            );
            return null;
        }
        const pts = [];
        for (const p of raw) {
            const pct = Array.isArray(p) ? Number(p[0]) : isObj(p) ? Number(p.percent) : NaN;
            const mv = Array.isArray(p) ? Number(p[1]) : isObj(p) ? Number(p[u.key]) : NaN;
            if (!(pct > 0 && pct <= 100) || !u.ok(mv)) {
                warnings.push(
                    'devices: ' +
                        name +
                        ': curve point ' +
                        JSON.stringify(p) +
                        ' ignored (percent 0–100 above 0, ' +
                        u.label +
                        ' 0–' +
                        u.max +
                        ')'
                );
                continue;
            }
            pts.push([pct, Math.round(mv)]);
        }
        pts.sort((a, b) => a[0] - b[0]);
        for (let i = 1; i < pts.length; i++) {
            if (pts[i][0] === pts[i - 1][0]) {
                warnings.push('devices: ' + name + ': curve has two points at ' + pts[i][0] + ' %');
                return null;
            }
        }
        if (pts.length < 2) {
            warnings.push(
                'devices: ' + name + ': curve needs at least two points; using a straight line'
            );
            return null;
        }
        // The level must move one way from off to full (either direction: a BuckPuck is inverted).
        const dir = Math.sign(fullMv - offMv);
        let prev = offMv;
        for (const p of pts) {
            if (dir !== 0 && Math.sign(p[1] - prev) === -dir) {
                warnings.push(
                    'devices: ' +
                        name +
                        ': curve is not monotonic at ' +
                        p[0] +
                        ' %; using a straight line'
                );
                return null;
            }
            prev = p[1];
        }
        return pts;
    }

    function parseLed(entry, name, warnings) {
        const offMv = Number(entry.off_mv);
        const fullMv = Number(entry.full_mv);
        if (!isMv(offMv) || !isMv(fullMv) || offMv === fullMv) {
            warnings.push(
                'devices: ' +
                    name +
                    ': an LED needs off_mv and full_mv (0–5000 mV, different); LED ignored'
            );
            return null;
        }
        const curve = parseCurve(entry.curve, offMv, fullMv, warnings, name);
        const wl = Number(entry.wavelength_nm);
        return {
            name: name,
            drive: 'analog',
            connector: 'analog_out',
            channel: null,
            periodUs: null,
            unit: 'mV',
            maxLevel: AO_MAX_MV,
            offLevel: Math.round(offMv),
            fullLevel: Math.round(fullMv),
            offMv: Math.round(offMv),
            fullMv: Math.round(fullMv),
            curve: curve,
            source: curve ? 'measured' : 'entered',
            driver: entry.driver == null ? null : String(entry.driver),
            wavelengthNm: Number.isFinite(wl) && wl > 0 ? wl : null,
            calibrated: entry.calibrated == null ? null : String(entry.calibrated).slice(0, 10)
        };
    }

    /** An LED switched by PWM on Digital IO 3 or 4. `connector` = digital_io_3 | digital_io_4. */
    function parseLedPwm(entry, name, connector, warnings) {
        const offDuty = entry.off_duty == null ? 0 : Number(entry.off_duty);
        const fullDuty = entry.full_duty == null ? DUTY_MAX : Number(entry.full_duty);
        if (!isDuty(offDuty) || !isDuty(fullDuty) || offDuty === fullDuty) {
            warnings.push(
                'devices: ' +
                    name +
                    ': a PWM LED needs off_duty and full_duty in thousandths (0–1000, different); LED ignored'
            );
            return null;
        }
        let periodUs = entry.period_us == null ? PWM_PERIOD_DEFAULT_US : Number(entry.period_us);
        if (
            !Number.isInteger(periodUs) ||
            periodUs < PWM_PERIOD_MIN_US ||
            periodUs > PWM_PERIOD_MAX_US
        ) {
            warnings.push(
                'devices: ' +
                    name +
                    ': period_us must be a whole number, ' +
                    PWM_PERIOD_MIN_US +
                    ' to ' +
                    PWM_PERIOD_MAX_US +
                    '; using ' +
                    PWM_PERIOD_DEFAULT_US
            );
            periodUs = PWM_PERIOD_DEFAULT_US;
        }
        const curve = parseCurve(entry.curve, offDuty, fullDuty, warnings, name, {
            key: 'duty',
            label: 'duty',
            max: DUTY_MAX,
            ok: isDuty
        });
        const wl = Number(entry.wavelength_nm);
        return {
            name: name,
            drive: 'pwm',
            connector: connector,
            channel: PWM_CONNECTORS[connector],
            periodUs: periodUs,
            unit: 'duty',
            maxLevel: DUTY_MAX,
            offLevel: Math.round(offDuty),
            fullLevel: Math.round(fullDuty),
            offMv: null,
            fullMv: null,
            curve: curve,
            source: curve ? 'measured' : 'entered',
            driver: entry.driver == null ? null : String(entry.driver),
            wavelengthNm: Number.isFinite(wl) && wl > 0 ? wl : null,
            calibrated: entry.calibrated == null ? null : String(entry.calibrated).slice(0, 10)
        };
    }

    /**
     * Which drive an LED entry asks for: {drive: 'analog'} | {drive: 'pwm', connector} |
     * {error}. `drive:` is optional and must agree with the connectors.
     */
    function ledDriveOf(entry, connectors) {
        const pwmPorts = connectors.filter((c) => PWM_CONNECTORS[c]);
        const hasAo = connectors.includes('analog_out');
        const want = String(entry.drive == null ? '' : entry.drive)
            .trim()
            .toLowerCase();
        if (want && want !== 'pwm' && want !== 'analog' && want !== 'analog_out')
            return { error: 'drive must be analog or pwm' };
        if (hasAo && pwmPorts.length)
            return { error: 'an LED lists analog_out OR one of digital_io_3 / digital_io_4' };
        if (pwmPorts.length > 1)
            return { error: 'a PWM LED uses ONE of digital_io_3 / digital_io_4' };
        if (pwmPorts.length) {
            if (want && want !== 'pwm')
                return { error: 'drive: analog needs the analog_out connector' };
            return { drive: 'pwm', connector: pwmPorts[0] };
        }
        if (hasAo) {
            if (want === 'pwm') return { error: 'drive: pwm needs digital_io_3 or digital_io_4' };
            return { drive: 'analog' };
        }
        return { error: 'an LED must list analog_out, digital_io_3 or digital_io_4' };
    }

    /**
     * Parse a rig's `devices:`. → { declared, devices: [{name, kind, connectors, known}],
     * led: spec | null, warnings: [] }. Accepts a list of entries or a mapping name → entry.
     */
    function parseRigDevices(rigData) {
        const out = { declared: false, devices: [], led: null, warnings: [] };
        const raw = isObj(rigData) ? rigData.devices : undefined;
        if (raw === undefined || raw === null) return out;
        out.declared = true;
        let entries = [];
        if (Array.isArray(raw)) entries = raw.map((e) => [isObj(e) ? e.name : null, e]);
        else if (isObj(raw)) entries = Object.keys(raw).map((k) => [k, raw[k]]);
        else {
            out.warnings.push('devices: must be a list of devices');
            return out;
        }
        const seen = new Set();
        entries.forEach(([rawName, e], i) => {
            if (!isObj(e)) {
                out.warnings.push('devices: entry ' + (i + 1) + ' is not a mapping; ignored');
                return;
            }
            const name = String(rawName == null || rawName === '' ? 'device' + (i + 1) : rawName);
            if (seen.has(name)) {
                out.warnings.push(
                    'devices: two devices are named "' + name + '"; the second is ignored'
                );
                return;
            }
            seen.add(name);
            const kind = String(e.kind == null ? '' : e.kind)
                .trim()
                .toLowerCase();
            const known = KNOWN_KINDS.includes(kind);
            if (!kind) out.warnings.push('devices: ' + name + ': no kind');
            else if (!known)
                out.warnings.push(
                    'devices: ' +
                        name +
                        ': kind "' +
                        kind +
                        '" is not used by this Studio yet (kept, no behavior)'
                );
            const connectors = connectorList(e.connectors, out.warnings, name);
            out.devices.push({ name: name, kind: kind, connectors: connectors, known: known });
            if (kind !== 'led') return;
            const dr = ledDriveOf(e, connectors);
            if (dr.error) {
                out.warnings.push('devices: ' + name + ': ' + dr.error + '; LED ignored');
                return;
            }
            if (out.led) {
                out.warnings.push(
                    'devices: ' + name + ': a second LED; only "' + out.led.name + '" is used'
                );
                return;
            }
            out.led =
                dr.drive === 'pwm'
                    ? parseLedPwm(e, name, dr.connector, out.warnings)
                    : parseLed(e, name, out.warnings);
        });
        return out;
    }

    const offOf = (spec) => (spec.offLevel == null ? spec.offMv : spec.offLevel);
    const fullOf = (spec) => (spec.fullLevel == null ? spec.fullMv : spec.fullLevel);

    /**
     * Percent of maximum → the level for a rig LED spec, in the drive's unit (mV on Analog
     * Out, thousandths of duty on PWM). 0 % (or less, or not a number) = the off level.
     * With a curve: straight lines between its points, and between the off level at 0 % and
     * the first point. Without: one straight line.
     */
    function ledPercentToLevel(spec, percent) {
        const p = Number(percent);
        const off = offOf(spec);
        if (!Number.isFinite(p) || p <= 0) return off;
        const pct = Math.min(100, p);
        const pts = [[0, off]].concat(
            spec.curve && spec.curve.length ? spec.curve : [[100, fullOf(spec)]]
        );
        for (let i = 1; i < pts.length; i++) {
            if (pct <= pts[i][0]) {
                const a = pts[i - 1];
                const b = pts[i];
                return Math.round(a[1] + ((pct - a[0]) / (b[0] - a[0])) * (b[1] - a[1]));
            }
        }
        return pts[pts.length - 1][1];
    }

    /** The older name: an Analog Out LED's level is in mV. */
    const ledPercentToMv = ledPercentToLevel;

    /** True when this level lights the LED (any level on the lit side of the off level). */
    function ledIsOn(spec, mv) {
        if (!Number.isFinite(mv)) return false;
        const dir = Math.sign(fullOf(spec) - offOf(spec));
        return dir < 0 ? mv < offOf(spec) : mv > offOf(spec);
    }

    /** "3000 mV" on Analog Out, "48.0 % duty" on PWM. `spec` null = the built-in curve (mV). */
    function ledLevelText(spec, level) {
        if (spec && spec.drive === 'pwm') return (level / 10).toFixed(1) + ' % duty';
        return level + ' mV';
    }

    /**
     * Why a PWM LED cannot be driven on this controller now, or ''. An Analog Out LED never
     * has a problem here. c = {features: [names] | null, dio34: {present, mode} | null}.
     */
    function ledDriveProblem(spec, c) {
        if (!spec || spec.drive !== 'pwm') return '';
        const feats = c && Array.isArray(c.features) ? c.features : null;
        if (!feats) return 'the controller has not reported its features yet';
        if (!feats.includes('dio34_pwm'))
            return 'this controller firmware has no PWM on Digital IO 3 and 4';
        const d = c && c.dio34;
        if (!d || !d.present) return 'this controller has no Digital IO 3 and 4';
        if (d.mode !== 'outputs')
            return 'Digital IO 3 and 4 are inputs: list both ports as out_programmable under io: dio: in the rig file';
        return '';
    }

    /** What applies to this rig: 'rig' (declared LED), 'none' (declared, no LED), 'builtin' (legacy). */
    function ledMode(parsed) {
        if (!parsed || !parsed.declared) return 'builtin';
        return parsed.led ? 'rig' : 'none';
    }

    /** One line for the LED tool. */
    function ledSummary(parsed) {
        const mode = ledMode(parsed);
        if (mode === 'builtin')
            return 'Built-in BuckPuck curve (this rig file has no devices: section).';
        if (mode === 'none') return 'This rig declares no LED.';
        const l = parsed.led;
        const bits = [l.name];
        if (l.driver) bits.push(l.driver);
        if (l.wavelengthNm) bits.push(l.wavelengthNm + ' nm');
        bits.push(
            l.drive === 'pwm'
                ? 'PWM on Digital IO ' + l.channel + ', period ' + l.periodUs + ' µs'
                : 'Analog Out'
        );
        const unit = l.drive === 'pwm' ? ' ‰ duty' : ' mV';
        bits.push(
            l.source === 'measured'
                ? 'measured curve, ' +
                      l.curve.length +
                      ' points' +
                      (l.calibrated ? ' (' + l.calibrated + ')' : '')
                : 'entered levels, not measured: ' +
                      l.offLevel +
                      unit +
                      ' off, ' +
                      l.fullLevel +
                      unit +
                      ' full'
        );
        return bits.join(' · ');
    }

    /** `run_metadata.devices`: what the rig declared and which LED curve the run used. */
    function toRunMeta(parsed) {
        const mode = ledMode(parsed);
        const l = parsed && parsed.led;
        return {
            schema: 1,
            declared: !!(parsed && parsed.declared),
            devices: parsed
                ? parsed.devices.map((d) => ({
                      name: d.name,
                      kind: d.kind,
                      connectors: d.connectors
                  }))
                : [],
            led:
                mode === 'rig'
                    ? {
                          name: l.name,
                          curve_source: l.source, // 'measured' | 'entered' (entered = not measured)
                          drive: l.drive, // 'analog' (Analog Out, mV) | 'pwm' (thousandths of duty)
                          connector: l.connector,
                          period_us: l.periodUs,
                          level_unit: l.unit,
                          off_level: l.offLevel,
                          full_level: l.fullLevel,
                          off_mv: l.offMv, // null for a PWM LED
                          full_mv: l.fullMv,
                          curve: l.curve, // [percent of maximum, level]
                          driver: l.driver,
                          wavelength_nm: l.wavelengthNm,
                          calibrated: l.calibrated
                      }
                    : mode === 'builtin'
                      ? { name: null, curve_source: 'builtin' }
                      : null
        };
    }

    const api = {
        KNOWN_KINDS,
        CONNECTORS,
        DUTY_MAX,
        PWM_PERIOD_DEFAULT_US,
        parseRigDevices,
        ledPercentToLevel,
        ledPercentToMv,
        ledIsOn,
        ledLevelText,
        ledDriveProblem,
        ledMode,
        ledSummary,
        toRunMeta
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.StudioDevices = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
