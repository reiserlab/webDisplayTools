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
    /**
     * The pair's confirmed direction beside what the session rig file asks for.
     *   status = the GET_DIO34 reply (mode 'inputs' | 'outputs'), rigIo = parseRigIo()
     * → { text, differs, title }. `differs` only when the rig file names a direction (ports
     * 3/4 listed and not both off) and the controller reports the other one. The buttons act
     * at once, so this is how a direction set by hand shows against the rig.
     */
    function rigDirection(status, rigIo) {
        const now =
            status && (status.mode === 'inputs' || status.mode === 'outputs') ? status.mode : null;
        if (!now) return { text: '', differs: false, title: '' };
        const plan = planFromRig(rigIo);
        const name = (m) => (m === 'outputs' ? 'Outputs' : 'Inputs');
        const text = 'now: ' + name(now);
        if (!plan)
            return {
                text,
                differs: false,
                title: 'What the controller reports. The session rig file names no direction for Digital IO 3 and 4.'
            };
        const differs = plan.mode !== now;
        return {
            text: differs ? text + ' (rig: ' + name(plan.mode) + ')' : text,
            differs,
            title: differs
                ? 'The controller reports ' +
                  name(now) +
                  ', the session rig file asks for ' +
                  name(plan.mode) +
                  '. Apply rig I/O (top of this tool) sets the pair back to the rig file.'
                : 'What the controller reports. It matches the session rig file.'
        };
    }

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

    // ── PWM on Digital IO 3/4 (outputs only) ────────────────────────────────────
    const PWM = { DUTY_MAX: 1000, PERIOD_MIN_US: 100, PERIOD_MAX_US: 1000000 };

    /** The ONE feature gate for 0x93 / 0x92: the 0xC2 feature `dio34_pwm`. */
    function pwmSupported(features) {
        return Array.isArray(features) && features.includes('dio34_pwm');
    }

    /** Percent (0..100, one decimal) → thousandths, or null when it is not a number in range. */
    function pctToDuty(pct) {
        const v = typeof pct === 'string' ? Number(pct.trim()) : pct;
        if (typeof v !== 'number' || !Number.isFinite(v) || v < 0 || v > 100) return null;
        return Math.round(v * 10);
    }
    const dutyToPct = (duty) => duty / 10;

    /** Hz → whole microseconds, or null when the period is outside 100..1,000,000 us (10 kHz..1 Hz). */
    function hzToPeriodUs(hz) {
        const v = typeof hz === 'string' ? Number(hz.trim()) : hz;
        if (typeof v !== 'number' || !Number.isFinite(v) || v <= 0) return null;
        const us = Math.round(1e6 / v);
        return us < PWM.PERIOD_MIN_US || us > PWM.PERIOD_MAX_US ? null : us;
    }
    /** 1000 → "1 kHz", 20000 → "50 Hz", 1000000 → "1 Hz" */
    function formatHz(periodUs) {
        const hz = 1e6 / periodUs;
        const r = (x) => String(Number(x.toPrecision(3)));
        return hz >= 1000 ? r(hz / 1000) + ' kHz' : r(hz) + ' Hz';
    }

    /** What one port does: "LOW", "HIGH" or "PWM 25.0 % at 1 kHz". st = Wire.decodeDio34Pwm(). */
    function pwmPortText(st, port) {
        if (!st) return '';
        const duty = port === 3 ? st.duty3 : st.duty4;
        if (duty <= 0) return 'LOW';
        if (duty >= PWM.DUTY_MAX) return 'HIGH';
        return 'PWM ' + dutyToPct(duty).toFixed(1) + ' % at ' + formatHz(st.periodUs);
    }
    /** True while the port switches (a duty strictly between 0 and 100 %). */
    function pwmActive(st, port) {
        if (!st) return false;
        const duty = port === 3 ? st.duty3 : st.duty4;
        return duty > 0 && duty < PWM.DUTY_MAX;
    }

    /**
     * A caution for a duty at a period, or ''. One step is 1 us, and the edges are written
     * in a timer interrupt, so an on- or off-time of 1 to 2 us is not accurate.
     */
    function pwmCaution(duty, periodUs) {
        if (!(duty > 0 && duty < PWM.DUTY_MAX) || !(periodUs > 0)) return '';
        const onUs = (duty * periodUs) / PWM.DUTY_MAX;
        const offUs = periodUs - onUs;
        if (Math.min(onUs, offUs) < 3)
            return (
                'The ' +
                (onUs < offUs ? 'on' : 'off') +
                ' time is under 3 µs at this frequency, so this duty is not accurate.'
            );
        if (periodUs < PWM.DUTY_MAX)
            return (
                'At ' +
                formatHz(periodUs) +
                ' one step is ' +
                Number((100 / periodUs).toPrecision(2)) +
                ' % of the period.'
            );
        return '';
    }

    /**
     * True while the Studio must keep a command going: the controller drops a duty set
     * with 0x92 when it gets no command for `timeoutS`. A HIGH can come from 0x92 too, so
     * every duty above 0 counts.
     */
    function pwmNeedsKeepAlive(st) {
        return !!(st && st.timeoutS > 0 && (st.duty3 > 0 || st.duty4 > 0));
    }

    /** How often the keep-alive reads: a third of the controller's timeout, 0.5 to 5 s. */
    function pwmKeepAliveMs(st) {
        const s = st && st.timeoutS > 0 ? st.timeoutS : 15;
        return Math.max(500, Math.min(5000, Math.floor((s * 1000) / 3)));
    }

    /** The line shown after the controller dropped a duty, or ''. */
    function pwmTimeoutText(st) {
        if (!st || !st.timedOut) return '';
        return (
            'The controller set the PWM outputs to 0 %: it got no command for ' +
            (st.timeoutS > 0 ? st.timeoutS + ' s' : 'its timeout') +
            '. Set the duty again to restart.'
        );
    }

    /** What happens to an output when the Studio goes away (the line under the controls). */
    function pwmHoldText(st) {
        if (st && st.timeoutS > 0)
            return (
                'The controller sets a PWM duty to 0 % when it gets no command for ' +
                st.timeoutS +
                ' s (Studio closed, cable pulled). Disconnect sets a switching output to 0 % at once. ' +
                'A level set with the LOW or HIGH button stays; 100 % set as a duty is dropped like any duty.'
            );
        return (
            (st && st.timeoutS === 0 ? 'The controller timeout is off. ' : '') +
            'A PWM output keeps running when the Studio closes or the cable is pulled. ' +
            'Disconnect sets a switching output to 0 % first; before you close the page or ' +
            'pull the cable, set it to 0 % yourself.'
        );
    }

    /** The note shown when the last read of the PWM state failed, or ''. */
    function pwmUnconfirmedText(failures) {
        return failures > 0
            ? 'The controller did not answer the last PWM read: the state shown is the last one read. Reading again.'
            : '';
    }

    /**
     * The keep-alive as a single-flight ticker. tick() is called often (every 500 ms); it
     * reads when a duty is set and the interval has passed. A failed read keeps the last
     * state (the page must not drop it: the keep-alive would stop and the controller would
     * drop the duty) and is tried again after PWM_KEEPALIVE_RETRY_MS.
     *
     * io.needed(): boolean        a duty is set and the controller has a timeout
     * io.intervalMs(): number     pwmKeepAliveMs of the current state
     * io.blocked(): boolean       something else owns the link (post-mortem, replay)
     * io.read(): Promise<boolean> one 0x93 read; true when the reply was accepted
     * io.now(): number            ms
     * tick() → 'busy' | 'idle' | 'blocked' | 'wait' | 'read' | 'failed'
     */
    const PWM_KEEPALIVE_RETRY_MS = 1000;
    function createPwmKeepAlive(io) {
        const now = io.now || (() => Date.now());
        let busy = false;
        let lastAt = -Infinity;
        let failures = 0;
        return {
            get failures() {
                return failures;
            },
            get busy() {
                return busy;
            },
            reset() {
                lastAt = -Infinity;
                failures = 0;
            },
            async tick() {
                // Only the tick that took the lock may release it.
                if (busy) return 'busy';
                if (!io.needed()) {
                    failures = 0;
                    return 'idle';
                }
                if (io.blocked && io.blocked()) return 'blocked';
                const every = io.intervalMs();
                const wait = failures ? Math.min(PWM_KEEPALIVE_RETRY_MS, every) : every;
                if (now() - lastAt < wait) return 'wait';
                busy = true;
                lastAt = now();
                let ok = false;
                try {
                    ok = !!(await io.read());
                } catch (_) {
                    ok = false;
                } finally {
                    busy = false;
                }
                failures = ok ? 0 : failures + 1;
                return ok ? 'read' : 'failed';
            }
        };
    }

    /** The ports the Studio sets to 0 % when it lets go of the controller: those that switch. */
    function pwmPortsToStop(st) {
        return [3, 4].filter((port) => pwmActive(st, port));
    }

    /**
     * The PWM state to keep when the PWM gate closes (a failed GET_DIO34, a rig without the
     * ports): a state with a switching port stays, so Disconnect can still set it to 0 %;
     * anything else is forgotten.
     */
    function pwmKeepOnGateLoss(st) {
        return st && pwmPortsToStop(st).length ? st : null;
    }

    const StudioDio34 = {
        EDGE_CHOICES,
        availability,
        rigDirection,
        planFromRig,
        recordingState,
        createEdgeLog,
        fmtInterval,
        formatEdge,
        formatStats,
        configEvent,
        PWM,
        pwmSupported,
        pctToDuty,
        dutyToPct,
        hzToPeriodUs,
        formatHz,
        pwmPortText,
        pwmActive,
        pwmCaution,
        pwmPortsToStop,
        pwmKeepOnGateLoss,
        pwmNeedsKeepAlive,
        pwmKeepAliveMs,
        pwmTimeoutText,
        pwmHoldText,
        pwmUnconfirmedText,
        createPwmKeepAlive,
        PWM_KEEPALIVE_RETRY_MS
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = StudioDio34;
    if (typeof global !== 'undefined') global.StudioDio34 = StudioDio34;
})(typeof window !== 'undefined' ? window : this);
