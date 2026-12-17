/**
 * studio-dio34.js — pure helpers for the "Digital IO 3 (5V)" / "Digital IO 4 (5V)"
 * controls in the Arena Studio Console (firmware contract: src/DioPair.h in
 * LED-Display_G6_Firmware_Arena; wire: js/arena-wire-g6.js SET_DIO34 0xAE /
 * GET_DIO34 0xAF; edge records: js/arena-telemetry.js STATE kind 15).
 *
 * The two ports share one direction line, so they are a PAIR: both inputs (boot
 * default) or both programmable outputs. In input mode each port can log its
 * edges (off | rising | falling | both); every edge is stamped on the controller
 * clock and reaches the Studio with the telemetry ring drain.
 *
 * No DOM and no I/O here (Node-tested in tests/test-studio-dio34.js). The Console
 * glue in arena_studio.html owns the sends and the rendering.
 *
 * Classic dual-export (window global + CommonJS), no bare ES `export`.
 */
(function (global) {
    'use strict';

    const EDGE_CHOICES = ['off', 'rising', 'falling', 'both'];

    /**
     * Should the Console show the controls?
     *   'hidden'      firmware without the commands, no reply, or a board build
     *                 without the ports — show nothing and send nothing
     *   'undeclared'  the firmware drives the ports but the session rig's io: block
     *                 does not list ports 3/4. The arena_10-10 firmware cannot tell
     *                 a v1 board (no connectors) from a v2, so the rig file decides.
     *   'ready'       show the controls
     * @param {{firmwareVersion:?object, status:?object, rigIo:?object}} a
     *        firmwareVersion = Wire.decodeFirmwareVersion(), status = Wire.decodeDio34(),
     *        rigIo = PluginRegistry.parseRigIo()
     */
    function availability(a) {
        const fv = a && a.firmwareVersion;
        if (!fv || !fv.dio34) return { state: 'hidden', reason: 'firmware' };
        const st = a.status;
        if (!st) return { state: 'hidden', reason: 'no reply' };
        if (!st.present) return { state: 'hidden', reason: 'board' };
        const pair = a.rigIo && a.rigIo.dio34;
        if (!pair || !pair.declared) return { state: 'undeclared', reason: 'rig' };
        return { state: 'ready', reason: '' };
    }

    /**
     * What the rig asks for → the commands to send at connect, or null (both ports
     * off = don't touch).
     * @returns {?{mode:string, edge3:string, edge4:string, default3:number, default4:number}}
     */
    function planFromRig(rigIo) {
        const pair = rigIo && rigIo.dio34;
        if (!pair || !pair.declared || !pair.mode) return null;
        const p3 = pair.ports[0];
        const p4 = pair.ports[1];
        if (pair.mode === 'outputs')
            return {
                mode: 'outputs',
                edge3: 'off',
                edge4: 'off',
                default3: p3.role === 'out_programmable' && p3.default ? 1 : 0,
                default4: p4.role === 'out_programmable' && p4.default ? 1 : 0
            };
        return {
            mode: 'inputs',
            edge3: p3.role === 'in' ? p3.edges : 'off',
            edge4: p4.role === 'in' ? p4.edges : 'off',
            default3: 0,
            default4: 0
        };
    }

    /**
     * One plain sentence about whether edges are reaching the run log.
     *   level 'off'  no edge logging selected (or output mode)
     *         'warn' selected, but not recorded or not collected
     *         'ok'   recorded and collected
     * @param {{status:?object, draining:boolean, pollMs:number, drainReason:string}} a
     */
    function recordingState(a) {
        const st = a && a.status;
        if (!st) return { level: 'off', text: '' };
        if (st.mode !== 'inputs') return { level: 'off', text: 'Outputs: no edge logging.' };
        if (st.edge3 === 'off' && st.edge4 === 'off')
            return { level: 'off', text: 'Edge logging is off on both ports.' };
        if (!st.recording)
            return {
                level: 'warn',
                text: 'Edges are NOT being recorded: the controller’s event recording is off (Debug ▾ → telemetry).'
            };
        if (!a.draining)
            return {
                level: 'warn',
                text:
                    'Edges are NOT reaching a log' +
                    (a.drainReason ? ' (' + a.drainReason + ')' : '') +
                    '. The Studio collects them while a log is being written: a recorded run, or Console logging through the bridge. Until then the controller keeps only its most recent events.'
            };
        return {
            level: 'ok',
            text:
                'Recording edges with the controller’s timestamp' +
                (a.pollMs ? ' · collected every ' + a.pollMs + ' ms' : '') +
                '.'
        };
    }

    /** a is after b in modular u32 sequence space. */
    function seqAfter(a, b) {
        const d = (a - b) >>> 0;
        return d !== 0 && d < 0x80000000;
    }

    function median(sorted) {
        const n = sorted.length;
        if (!n) return null;
        return n % 2 ? sorted[(n - 1) / 2] : (sorted[n / 2 - 1] + sorted[n / 2]) / 2;
    }

    /**
     * Rolling view of the edges the telemetry drain delivered (ArenaTelemetry.dioEdges
     * output). Re-delivered records (a block the log sink refused is read again) are
     * dropped by ring sequence number.
     *   counts[port]     edges seen by this page
     *   lost[port]       jumps in the controller's per-port accepted-edge count:
     *                    records that left the ring before the Studio read them
     *   overflowMarkers  overflow markers seen (the controller paused logging for
     *                    at least 10 ms: edges in that gap are lost on both ports)
     *   overflowEpisodes the controller's own episode count from the last marker
     *   recent()         the newest `max` entries, oldest first; an edge entry adds
     *                    dtUs = time since the previous edge on the SAME port
     *   lagStats()       {n, medianMs, maxMs} of the delivery lag (edge → the reply
     *                    that carried it, on the controller clock) over the last
     *                    `lagWindow` edges
     */
    function createEdgeLog(o) {
        o = o || {};
        const max = o.max || 8;
        const lagWindow = o.lagWindow || 200;
        let recent = [];
        let lags = [];
        let lastSeq = null;
        let lastBoot = null;
        const s = {
            counts: { 3: 0, 4: 0 },
            lost: { 3: 0, 4: 0 },
            overflowMarkers: 0,
            overflowEpisodes: null,
            total: 0
        };
        const last = { 3: null, 4: null }; // {tUs, edgeCount}

        function push(events) {
            let added = 0;
            for (const e of events || []) {
                // A controller reset restarts seq, the edge counts and the clock: without
                // this, every edge after a reset would be dropped as "already seen".
                if (typeof e.boot === 'number') {
                    if (lastBoot != null && e.boot !== lastBoot) {
                        lastSeq = null;
                        last[3] = last[4] = null;
                    }
                    lastBoot = e.boot;
                }
                if (typeof e.seq === 'number') {
                    if (lastSeq != null && !seqAfter(e.seq, lastSeq)) continue;
                    lastSeq = e.seq;
                }
                added++;
                s.total++;
                if (typeof e.lagUs === 'number') {
                    lags.push(e.lagUs);
                    if (lags.length > lagWindow) lags = lags.slice(-lagWindow);
                }
                const entry = Object.assign({}, e);
                if (e.overflow) {
                    s.overflowMarkers++;
                    s.overflowEpisodes = e.overflowEpisodes;
                } else if (e.port === 3 || e.port === 4) {
                    s.counts[e.port]++;
                    const prev = last[e.port];
                    if (prev) {
                        entry.dtUs = (e.tUs - prev.tUs) >>> 0;
                        const step = (e.edgeCount - prev.edgeCount) & 0xffff;
                        if (step > 1) s.lost[e.port] += step - 1;
                    }
                    last[e.port] = { tUs: e.tUs, edgeCount: e.edgeCount };
                }
                recent.push(entry);
            }
            if (recent.length > max) recent = recent.slice(-max);
            return added;
        }

        return {
            push,
            stats: s,
            recent: () => recent.slice(),
            lagStats() {
                if (!lags.length) return { n: 0, medianMs: null, maxMs: null };
                const sorted = lags.slice().sort((a, b) => a - b);
                return {
                    n: sorted.length,
                    medianMs: median(sorted) / 1000,
                    maxMs: sorted[sorted.length - 1] / 1000
                };
            },
            /** Forget everything shown (the Clear button; a new connection). */
            reset() {
                recent = [];
                lags = [];
                lastSeq = null;
                lastBoot = null;
                s.counts[3] = s.counts[4] = 0;
                s.lost[3] = s.lost[4] = 0;
                s.overflowMarkers = 0;
                s.overflowEpisodes = null;
                s.total = 0;
                last[3] = last[4] = null;
            }
        };
    }

    function fmtInterval(us) {
        if (us == null) return '';
        if (us < 1000) return us + ' µs';
        if (us < 1e6) return (us / 1000).toFixed(us < 1e5 ? 3 : 1) + ' ms';
        return (us / 1e6).toFixed(3) + ' s';
    }

    /** One readout line for a recent() entry. */
    function formatEdge(e) {
        if (e.overflow)
            return (
                '!! overflow: logging paused on both ports, edges lost (episode ' +
                e.overflowEpisodes +
                ')'
            );
        return (
            'IO ' +
            e.port +
            ' ' +
            (e.level ? '↑ rising ' : '↓ falling') +
            '  t ' +
            (e.tUs / 1e6).toFixed(6) +
            ' s' +
            (e.dtUs != null ? '  +' + fmtInterval(e.dtUs) : '')
        );
    }

    /** The summary line under the readout. `status` = the last GET_DIO34 (or null). */
    function formatStats(log, status) {
        const s = log.stats;
        const lag = log.lagStats();
        const parts = ['IO 3: ' + s.counts[3] + ' edges', 'IO 4: ' + s.counts[4] + ' edges'];
        // The controller's own episode count (GET_DIO34, or the newest marker) when it
        // is ahead of the markers this page has seen; never less than those.
        const overflow = Math.max(
            s.overflowMarkers,
            status && status.overflowEpisodes != null ? status.overflowEpisodes : 0,
            s.overflowEpisodes != null ? s.overflowEpisodes : 0
        );
        parts.push('overflows ' + overflow);
        if (s.lost[3] + s.lost[4]) parts.push('not collected ' + (s.lost[3] + s.lost[4]));
        if (lag.n)
            parts.push(
                'delivery lag ' +
                    lag.medianMs.toFixed(1) +
                    ' ms median, ' +
                    lag.maxMs.toFixed(1) +
                    ' ms max'
            );
        return parts.join(' · ');
    }

    /** The run-log event written when the pair's configuration is set or read at run start. */
    function configEvent(status, source) {
        if (!status) return null;
        return {
            event: 'dio34_config',
            source: source || 'console',
            mode: status.mode,
            edges_3: status.edge3,
            edges_4: status.edge4,
            level_3: status.level3,
            level_4: status.level4,
            recording: status.recording,
            overflow_episodes: status.overflowEpisodes
        };
    }

    const StudioDio34 = {
        EDGE_CHOICES,
        availability,
        planFromRig,
        recordingState,
        createEdgeLog,
        fmtInterval,
        formatEdge,
        formatStats,
        configEvent
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = StudioDio34;
    if (typeof global !== 'undefined') global.StudioDio34 = StudioDio34;
})(typeof window !== 'undefined' ? window : this);
