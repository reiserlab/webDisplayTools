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

    /** Curve points [[percent, mV], …] → sorted, checked; null when unusable. */
    function parseCurve(raw, offMv, fullMv, warnings, name) {
        if (raw == null) return null;
        if (!Array.isArray(raw)) {
            warnings.push('devices: ' + name + ': curve must be a list of [percent, mV] pairs');
            return null;
        }
        const pts = [];
        for (const p of raw) {
            const pct = Array.isArray(p) ? Number(p[0]) : isObj(p) ? Number(p.percent) : NaN;
            const mv = Array.isArray(p) ? Number(p[1]) : isObj(p) ? Number(p.mv) : NaN;
            if (!(pct > 0 && pct <= 100) || !isMv(mv)) {
                warnings.push(
                    'devices: ' +
                        name +
                        ': curve point ' +
                        JSON.stringify(p) +
                        ' ignored (percent 0–100 above 0, mV 0–5000)'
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
            offMv: Math.round(offMv),
            fullMv: Math.round(fullMv),
            curve: curve,
            source: curve ? 'measured' : 'entered',
            driver: entry.driver == null ? null : String(entry.driver),
            wavelengthNm: Number.isFinite(wl) && wl > 0 ? wl : null,
            calibrated: entry.calibrated == null ? null : String(entry.calibrated).slice(0, 10)
        };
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
            if (!connectors.includes('analog_out')) {
                out.warnings.push(
                    'devices: ' + name + ': an LED must list the analog_out connector; LED ignored'
                );
                return;
            }
            if (out.led) {
                out.warnings.push(
                    'devices: ' +
                        name +
                        ': a second LED on analog_out; only "' +
                        out.led.name +
                        '" is used'
                );
                return;
            }
            out.led = parseLed(e, name, out.warnings);
        });
        return out;
    }

    /**
     * Percent of maximum → Analog Out mV for a rig LED spec ({offMv, fullMv, curve}).
     * 0 % (or less, or not a number) = offMv. With a curve: straight lines between its
     * points, and between offMv at 0 % and the first point. Without: one straight line.
     */
    function ledPercentToMv(spec, percent) {
        const p = Number(percent);
        if (!Number.isFinite(p) || p <= 0) return spec.offMv;
        const pct = Math.min(100, p);
        const pts = [[0, spec.offMv]].concat(
            spec.curve && spec.curve.length ? spec.curve : [[100, spec.fullMv]]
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

    /** True when `mv` on Analog Out lights the LED (any level that is not the off level). */
    function ledIsOn(spec, mv) {
        if (!Number.isFinite(mv)) return false;
        const dir = Math.sign(spec.fullMv - spec.offMv);
        return dir < 0 ? mv < spec.offMv : mv > spec.offMv;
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
            l.source === 'measured'
                ? 'measured curve, ' +
                      l.curve.length +
                      ' points' +
                      (l.calibrated ? ' (' + l.calibrated + ')' : '')
                : 'entered levels, not measured: ' + l.offMv + ' mV off, ' + l.fullMv + ' mV full'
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
                          off_mv: l.offMv,
                          full_mv: l.fullMv,
                          curve: l.curve,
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
        parseRigDevices,
        ledPercentToMv,
        ledIsOn,
        ledMode,
        ledSummary,
        toRunMeta
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.StudioDevices = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
