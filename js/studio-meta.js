/**
 * studio-meta.js — Arena Studio run metadata helpers (DOM-free, testable).
 *
 * Pure helpers behind the Run-view metadata side panel and the read-only lock:
 *   - makeRunId(now, rand)  → short, time-ordered, collision-resistant run id
 *   - buildMeta({...})      → the `meta` object createRunLog() expects (run-log.js:127)
 *   - canMutate({mode, importMode}) → the single read-only chokepoint truth (design §6)
 *
 * The protocol sha256 is computed in the browser with crypto.subtle (async) and
 * passed IN as `doc.sha256` — this module stays synchronous so it is fully
 * Node-unit-testable. Clocks (now/rand) are injectable for deterministic tests.
 *
 * LOADING: classic <script src> (window-global + CommonJS dual-export, no ES
 * `export`) — same pattern as arena-session.js / run-log.js, so it loads before
 * the module block and dodges the ES-import-cache gotcha.
 */
(function (global) {
    'use strict';

    /**
     * Short run id: base36(ms-since-epoch) + a base36 random suffix, last 8 chars.
     * Lexicographically time-ordered (base36 of ms is monotonic); the random
     * suffix breaks same-millisecond collisions. run-log.js filename() appends it.
     * @param {Function} [now]  () => ms-since-epoch (default Date.now)
     * @param {Function} [rand] () => [0,1) (default Math.random)
     */
    function makeRunId(now, rand) {
        const nowFn = now || Date.now;
        const randFn = rand || Math.random;
        const t = Math.floor(nowFn()).toString(36);
        const r = Math.floor(randFn() * 0x10000)
            .toString(36)
            .padStart(3, '0');
        return (t + r).slice(-8);
    }

    /**
     * Assemble the run-log metadata header. All string fields are trimmed;
     * missing provenance is null (run-log.js also nulls protocol_sha256 for
     * intent:'test'). No DOM, no clock — feed the pieces in.
     * @param {object} a
     * @param {object} a.panel   {experimenter, genotype, age, sex, fly_number, notes} from the side panel
     * @param {object} a.doc     {filename, sha256}  loaded/edited protocol
     * @param {object} a.session {firmware, controllerId, panels} — firmware/controllerId from
     *                           GET_CONTROLLER_INFO 0xC2 / 0xCB, panels = StudioPanelInventory
     *                           .toRunMeta() of the 0xD1 inventory (null on firmware without it)
     * @param {object} a.rig     {name, arenaConfig} from the loaded rig YAML (NOT the controller)
     * @param {string} a.toolVersion  e.g. 'Arena Studio v0.1'
     * @param {string} a.runId
     * @param {object} [a.build]  release tier of the page — BuildChannel.detect():
     *                            {channel: 'production'|'next'|'local', sha, candidate}
     */
    function buildMeta(a) {
        const o = a || {};
        const panel = o.panel || {};
        const doc = o.doc || {};
        const session = o.session || {};
        const rig = o.rig || {};
        const build = o.build || {};
        const cand = build.candidate || null;
        const s = (v) => (v == null ? '' : String(v)).trim();
        return {
            run_id: o.runId || null,
            experimenter: s(panel.experimenter),
            genotype: s(panel.genotype),
            age: s(panel.age),
            sex: s(panel.sex),
            fly_number: s(panel.fly_number),
            notes: s(panel.notes),
            protocol_filename: doc.filename || 'untitled.yaml',
            protocol_sha256: doc.sha256 || null,
            arena_config: rig.arenaConfig || null,
            rig: rig.name || null,
            firmware: session.firmware || null,
            // Physical-setup identity: the controller's Ethernet MAC, derived
            // from the Teensy's burned-in unique ID. null until the firmware
            // ships it in the 0xC2 reply (tolerant decode on the web side).
            controller_id: session.controllerId || null,
            // The analog-in calibration record read at link-up (StudioAnalogIn.calForRunMeta);
            // null when the firmware has none or it was not read.
            analog_cal: session.analogCal || null,
            // The rig file's `devices:` and the LED curve this run used (StudioDevices.toRunMeta):
            // led.curve_source = 'measured' | 'entered' (levels typed, not measured) | 'builtin'
            // (rig file without the section: the built-in BuckPuck curve). null = module missing.
            devices: session.devices || null,
            // Which panels answered at RUN START and the firmware fingerprint each
            // runs (GET_PANEL_INVENTORY 0xD1, fw #59), StudioPanelInventory.toRunMeta():
            // {schema: 1, status: 'ok'|'pending'|'failed'|'unsupported'|'disconnected',
            // count, present, missing, panel_status[], firmware[{crc32, panels}],
            // mismatched, ref_crc32, fp_len, presence_valid, fp_valid, fp_in_progress,
            // scan_id, age_ms}. Only null when the Studio asset itself is missing.
            panels: session.panels || null,
            tool_version: o.toolVersion || null,
            // Which release tier ran this (docs/development/release-process.md): a Next
            // candidate shares its upcoming tool_version with the release, so `channel` +
            // `build` (the deployed commit) are what tell the two apart.
            channel: build.channel || null,
            build: build.sha || null,
            candidate: cand
                ? cand.label || (cand.name ? cand.name + (cand.rc ? '-rc' + cand.rc : '') : null)
                : null
        };
    }

    /**
     * The read-only lock truth (design §6): the protocol is mutable ONLY in Edit
     * mode and never during a D4 import. Wrapped by pushUndo() so the guard is
     * unavoidable at every mutation site.
     * @param {object} s {mode:'run'|'edit'|'console', importMode:boolean}
     */
    function canMutate(s) {
        const st = s || {};
        return st.mode === 'edit' && !st.importMode;
    }

    /**
     * Is the green "Run experiment" (recorded) action allowed? Requires a live
     * connection, a live FicTrac bridge (the universal run logger — a dead
     * bridge must block loudly, not lose data silently), both required
     * metadata fields, a saved (non-dirty) protocol, and every referenced
     * pattern resolvable on the SD (missingPatterns preflight — an
     * unresolvable name would otherwise fail MID-run).
     * Returns {ok, reason} so the UI can show a disabled-with-reason tooltip.
     * The blue "Test experiment" path ignores this (needs only `connected`);
     * Console/bench quick ops stay ungated.
     */
    function canRunExperiment(s) {
        const st = s || {};
        if (!st.connected) return { ok: false, reason: 'Connect to run' };
        if (!st.hasProtocol) return { ok: false, reason: 'Open a protocol to run' };
        if (st.dirty || st.unsaved)
            return { ok: false, reason: 'Save the protocol to run as an experiment' };
        if (!String(st.experimenter || '').trim())
            return { ok: false, reason: 'Experimenter is required' };
        if (!String(st.genotype || '').trim())
            return { ok: false, reason: 'Fly genotype is required' };
        if (!st.bridgeConnected)
            return {
                ok: false,
                reason: 'Bridge not connected — recorded runs are logged through it (pixi run bridge)'
            };
        if (Array.isArray(st.missingPatterns) && st.missingPatterns.length) {
            const names = st.missingPatterns.map((n) => '"' + n + '"').join(', ');
            return {
                ok: false,
                reason:
                    'Pattern ' +
                    names +
                    ' not on SD — upload it via Console → SD upload, then reconnect'
            };
        }
        return { ok: true, reason: '' };
    }

    const StudioMeta = { makeRunId, buildMeta, canMutate, canRunExperiment };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = StudioMeta;
    }
    if (typeof global !== 'undefined') {
        global.StudioMeta = StudioMeta;
    }
})(typeof window !== 'undefined' ? window : this);
