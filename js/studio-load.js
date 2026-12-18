/**
 * studio-load.js — controller CPU load: the pure logic behind the Console's
 * "Controller load" line and the per-run load summary.
 *
 * Source: GET_HEALTH (0xCA) ver 6, decoded by ArenaWireG6.decodeHealth().load
 * (firmware src/Health.h, "CPU load ESTIMATE"). The firmware publishes ONE value
 * per completed ~1 s window; the Studio reads it once per second. There is no
 * averaging setting.
 *
 * What the numbers mean (keep the UI wording honest):
 *   - "busy" is an ESTIMATE of the share of time the controller's main loop spends
 *     above its idle polling floor. Waiting inside a panel transfer or a slow SD
 *     read counts as busy.
 *   - It reads LOW on a controller that has not had an idle loop pass since boot.
 *   - It is not a frame-timing check: use the stimulus-quality verdicts for that.
 *
 * Run log: one compact row per NEW window while a log is open,
 *   ["cl", rx_ms, busy, isr, input, commands, display, background, output,
 *    loops_per_s, window_ms, windows, dropped]          (shares in permille)
 * and one `controller_load_summary` event at run end (see createRunRecorder).
 *
 * Classic dual-export (window.StudioLoad + CommonJS). No DOM, no I/O.
 */
(function (root) {
    'use strict';

    const SECTIONS = ['input', 'commands', 'display', 'background', 'output'];
    const SECTION_LABELS = {
        input: 'input (USB receive)',
        commands: 'commands',
        display: 'display (SD reads + panel transfers)',
        background: 'background (telemetry, transfers)',
        output: 'output (replies)'
    };
    const POLL_MS = 1000;
    const WINDOWS_SATURATED = 0xffff;
    const ROW_TAG = 'cl';
    const ROW_SCHEMA = {
        cols: [
            'rx',
            'busy_permille',
            'isr_permille',
            'input_permille',
            'commands_permille',
            'display_permille',
            'background_permille',
            'output_permille',
            'loops_per_s',
            'window_ms',
            'windows',
            'windows_dropped'
        ],
        desc: 'controller CPU load estimate, one row per completed ~1 s window (GET_HEALTH ver 6); busy = time above the idle polling floor'
    };

    /**
     * decodeHealth() result → a load sample, or null when this firmware has no load
     * estimate or has not published a window yet (never zeros for "unknown").
     */
    function sampleFromHealth(h) {
        const l = h && h.load;
        if (!l || !l.windows) return null;
        const sp = l.sectionPermille || {};
        return {
            busy: l.busyPermille,
            busyMax: l.busyPermilleMax,
            isr: l.isrPermille,
            sections: SECTIONS.map((k) => sp[k] || 0),
            loops: l.loopsPerS,
            windowMs: l.windowMs,
            windows: l.windows,
            dropped: l.windowsDropped
        };
    }

    /**
     * The firmware publishes one window per second and the host reads once per
     * second, so a read can see the same window twice or skip one. `accept` says
     * whether a sample is a NEW window and how many were skipped since the last.
     * The window counter saturates at 65535 (about 18 h): from then on every read
     * is taken as new.
     */
    function createSampler() {
        let last = null;
        let lastFreshMs = null;
        return {
            /** @param {?object} s sample  @param {number} [nowMs] read time (needed once the counter saturates) */
            accept(s, nowMs) {
                if (!s) return { fresh: false, missed: 0 };
                const now = typeof nowMs === 'number' ? nowMs : Date.now();
                let fresh = true;
                let missed = 0;
                if (last != null && s.windows >= WINDOWS_SATURATED && last >= WINDOWS_SATURATED) {
                    // The counter is stuck at its ceiling (about 18 h of uptime): it no longer
                    // identifies a window. Take at most one sample per window length; skipped
                    // windows can no longer be counted.
                    fresh =
                        lastFreshMs == null ||
                        now - lastFreshMs >= Math.max(900, (s.windowMs || 1000) - 100);
                } else if (last != null && s.windows >= last) {
                    fresh = s.windows !== last;
                    missed = fresh ? s.windows - last - 1 : 0;
                } // else: first read, or the counter went back (the controller restarted)
                last = s.windows;
                if (fresh) lastFreshMs = now;
                return { fresh, missed };
            },
            reset() {
                last = null;
                lastFreshMs = null;
            }
        };
    }

    /**
     * The highest busy value of the windows read in the last `spanMs` (default one minute),
     * for the live line. The firmware's own peak is since boot: one saturated second (an SD
     * upload, the start) pins it at 100 % until the next reset.
     */
    const PEAK_SPAN_MS = 60000;
    function createPeak(spanMs) {
        const span = spanMs > 0 ? spanMs : PEAK_SPAN_MS;
        let items = []; // [ms, busy permille], oldest first
        const trim = (now) => {
            // also drops samples "from the future" (the computer's clock was set back)
            items = items.filter((it) => now - it[0] <= span && it[0] <= now);
        };
        return {
            /** One NEW window. @param {number} busy permille  @param {number} nowMs */
            add(busy, nowMs) {
                if (typeof busy !== 'number' || !Number.isFinite(busy)) return;
                trim(nowMs);
                items.push([nowMs, busy]);
            },
            /** → the highest busy permille of the last span, or null when there is none. */
            max(nowMs) {
                trim(nowMs);
                return items.length
                    ? Math.max.apply(
                          null,
                          items.map((it) => it[1])
                      )
                    : null;
            },
            reset() {
                items = [];
            }
        };
    }

    function toRow(s, rxMs) {
        return [ROW_TAG, rxMs, s.busy, s.isr].concat(s.sections, [
            s.loops,
            s.windowMs,
            s.windows,
            s.dropped
        ]);
    }

    const round1 = (v) => Math.round(v * 10) / 10;

    /**
     * mean / 95th percentile (nearest rank) / max of permille values, as PERCENT (0.1 steps).
     * `weights` (the windows' lengths) make the mean a TIME-weighted one: windows get longer
     * under load, so an unweighted mean would under-count the busy stretches. The percentile
     * and the maximum are over windows.
     */
    function stats(permille, weights) {
        const v = [];
        const w = [];
        (permille || []).forEach((x, i) => {
            if (typeof x !== 'number' || !isFinite(x)) return;
            const wt = weights && weights[i] > 0 ? weights[i] : 1;
            v.push(x);
            w.push(wt);
        });
        if (!v.length) return null;
        const sorted = v.slice().sort((a, b) => a - b);
        const rank = Math.max(1, Math.ceil(0.95 * sorted.length));
        let sum = 0;
        let wsum = 0;
        for (let i = 0; i < v.length; i++) {
            sum += v[i] * w[i];
            wsum += w[i];
        }
        return {
            mean: round1(sum / wsum / 10),
            p95: round1(sorted[rank - 1] / 10),
            max: round1(sorted[sorted.length - 1] / 10)
        };
    }

    function summarize(samples) {
        const n = samples.length;
        const w = samples.map((s) => s.windowMs);
        let loopsMin = null;
        let windowMax = null;
        for (const s of samples) {
            if (loopsMin == null || s.loops < loopsMin) loopsMin = s.loops;
            if (windowMax == null || s.windowMs > windowMax) windowMax = s.windowMs;
        }
        return {
            samples: n,
            busy_pct: stats(
                samples.map((s) => s.busy),
                w
            ),
            display_pct: stats(
                samples.map((s) => s.sections[2]),
                w
            ),
            loops_per_s_min: loopsMin,
            window_ms_max: windowMax
        };
    }

    /**
     * Collects a run's samples. The firmware gives a window no timestamp, so a sample
     * read at `t` covers a window that ended somewhere in the read interval before `t`:
     * it started no earlier than  t - windowMs - pollMs.  A sample is credited to a
     * trial only when that earliest start is inside the trial; a sample that may
     * straddle a trial start counts for the run but for NO trial (`boundary_samples`).
     * Trials shorter than about two windows therefore have no statistics (null), which
     * is the honest answer.
     *
     *   begin(baseline)                run start; `baseline` = latest live sample or null
     *                                  (only for the dropped-window count)
     *   mark({trial, condition, t})    a trial starts at host time t (ms)
     *   add(sample, missed, t, stored) one NEW window read at host time t; stored=false
     *                                  when the run log refused its row
     *   finish() → summary object (see telemetry-logging-reference.md § 3,
     *              `controller_load_summary`) or null when no sample was taken.
     * The run's maximum comes from its samples: the firmware's own peak is since boot.
     */
    function createRunRecorder(o) {
        const pollMs = (o && o.pollMs) || POLL_MS;
        let all = [];
        let groups = []; // {trial, condition, t, samples: []}
        let current = null;
        let baselineDropped = null;
        let missed = 0;
        let boundary = 0;
        let notStored = 0;
        let active = false;
        const api = {
            get active() {
                return active;
            },
            get count() {
                return all.length;
            },
            begin(baseline) {
                all = [];
                groups = [];
                current = null;
                missed = 0;
                boundary = 0;
                notStored = 0;
                baselineDropped = baseline ? baseline.dropped : null;
                active = true;
            },
            mark(m) {
                if (!active) return;
                current = {
                    trial: m && typeof m.trial === 'number' ? m.trial : groups.length + 1,
                    condition: (m && m.condition) || null,
                    t: m && typeof m.t === 'number' ? m.t : null,
                    samples: []
                };
                groups.push(current);
            },
            add(s, nMissed, t, stored) {
                if (!active || !s) return;
                all.push(s);
                if (nMissed > 0) missed += nMissed;
                if (stored === false) notStored++;
                if (baselineDropped == null) baselineDropped = s.dropped;
                if (!current) return;
                const inside =
                    current.t == null ||
                    typeof t !== 'number' ||
                    t - (s.windowMs || POLL_MS) - pollMs >= current.t;
                if (inside) current.samples.push(s);
                else boundary++;
            },
            finish() {
                active = false;
                if (!all.length) return null;
                const out = summarize(all);
                const lastDropped = all[all.length - 1].dropped;
                out.windows_dropped = Math.max(0, lastDropped - (baselineDropped || 0));
                out.windows_missed = missed;
                out.coverage = round1((100 * all.length) / (all.length + missed)) / 100;
                out.boundary_samples = boundary;
                out.rows_not_stored = notStored;
                out.source = 'GET_HEALTH ver 6, one sample per completed ~1 s window';
                out.estimate =
                    'busy = share of time above the idle polling floor (includes waiting inside panel transfers and SD reads); not a frame-timing check. mean = time-weighted over the windows read; p95 and max are over windows. Sections follow the firmware loop: a host-stepped frame is counted under commands, not display. Windows not read (windows_missed) tend to be the busy ones.';
                out.attribution =
                    'a window has no controller timestamp: a sample counts for a trial only when its window cannot have started before the trial did; others are in boundary_samples';
                out.trials = groups.map((g) =>
                    Object.assign({ trial: g.trial, condition: g.condition }, summarize(g.samples))
                );
                const byCond = new Map();
                for (const g of groups) {
                    if (!g.condition) continue;
                    let c = byCond.get(g.condition);
                    if (!c) byCond.set(g.condition, (c = { trials: 0, samples: [] }));
                    c.trials++;
                    for (const x of g.samples) c.samples.push(x);
                }
                out.conditions = Array.from(byCond, ([condition, c]) =>
                    Object.assign({ condition, trials: c.trials }, summarize(c.samples))
                );
                return out;
            }
        };
        return api;
    }

    const pct = (permille) => (permille / 10).toFixed(permille < 100 ? 1 : 0) + '%';
    function fmtLoops(n) {
        if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
        if (n >= 1e4) return Math.round(n / 1000) + 'k';
        if (n >= 1e3) return (n / 1000).toFixed(1) + 'k';
        return String(n);
    }

    /**
     * The live line's parts. `stale` = no new window for 3 s (the loop is stuck or the reads fail).
     * `peak1m` = the highest busy permille of the last minute (createPeak): shown as "peak 1 min";
     * null = no window in the last minute. Without the option: the firmware's peak since boot.
     */
    function formatLive(s, o) {
        if (!s) return null;
        const stale = !!(o && o.stale);
        const has1m = !!o && Object.prototype.hasOwnProperty.call(o, 'peak1m');
        return {
            main: 'busy ' + pct(s.busy),
            peak: !has1m
                ? 'peak ' + pct(s.busyMax)
                : 'peak 1 min ' + (typeof o.peak1m === 'number' ? pct(o.peak1m) : '–'),
            secondary: fmtLoops(s.loops) + ' loops/s · interrupts ' + pct(s.isr),
            note: stale
                ? 'not updating'
                : s.windowMs > 1500
                  ? 'window ' + (s.windowMs / 1000).toFixed(1) + ' s'
                  : '',
            level: stale ? 'warn' : s.busy >= 900 ? 'warn' : 'ok'
        };
    }

    /** Bar segments in section order; widths in percent of the whole bar (they sum to busy). */
    function barSegments(s) {
        if (!s) return [];
        return SECTIONS.map((key, i) => ({
            key,
            label: SECTION_LABELS[key],
            permille: s.sections[i],
            widthPct: Math.max(0, Math.min(100, s.sections[i] / 10))
        }));
    }

    function describe(s) {
        if (!s) return '';
        return barSegments(s)
            .map((g) => g.label + ' ' + pct(g.permille))
            .join(' · ');
    }

    function formatSummary(sum) {
        if (!sum || !sum.busy_pct) return '';
        const b = sum.busy_pct;
        const d = sum.display_pct;
        return (
            'controller load (estimate, ' +
            sum.samples +
            ' windows): busy mean ' +
            b.mean +
            '% · 95th ' +
            b.p95 +
            '% · max ' +
            b.max +
            '% · display mean ' +
            d.mean +
            '% · 95th ' +
            d.p95 +
            '% · max ' +
            d.max +
            '% · slowest loop rate ' +
            fmtLoops(sum.loops_per_s_min) +
            '/s' +
            (sum.windows_dropped ? ' · ' + sum.windows_dropped + ' window(s) dropped' : '') +
            (sum.windows_missed ? ' · ' + sum.windows_missed + ' window(s) not read' : '') +
            (sum.rows_not_stored ? ' · ' + sum.rows_not_stored + ' row(s) not stored' : '')
        );
    }

    /**
     * Single-flight 1 Hz reader. `read()` resolves to a decodeHealth() result (or
     * throws); `canPoll()` → {ok, reason}; `timer` = {set(ms, cb) → handle,
     * clear(handle)} (the runner's Worker-backed sleepTimer(), so a hidden window
     * keeps sampling), else setTimeout.
     */
    function createPoller(a) {
        const timer =
            a.timer && typeof a.timer.set === 'function'
                ? a.timer
                : { set: (ms, cb) => setTimeout(cb, ms), clear: (h) => clearTimeout(h) };
        const intervalMs = a.intervalMs || POLL_MS;
        let handle = null;
        let on = false;
        let busy = false;
        let pending = null; // the read in flight (idle() awaits it)
        let state = 'stopped';
        let reason = '';
        const setState = (s, r) => {
            if (s === state && r === reason) return;
            state = s;
            reason = r || '';
            if (a.onState) a.onState(state, reason);
        };
        async function readOnce() {
            try {
                const h = await a.read();
                setState('polling', '');
                // Delivered even after stop(): the reply belongs to the run that asked for it.
                a.onHealth(h);
                return true;
            } catch (e) {
                setState('error', (e && e.message) || String(e));
                return false;
            } finally {
                busy = false;
                pending = null;
            }
        }
        function tick() {
            const g = a.canPoll ? a.canPoll() : { ok: true };
            if (!(g && g.ok)) {
                setState('paused', (g && g.reason) || 'paused');
                return Promise.resolve(false);
            }
            if (busy) return Promise.resolve(false);
            busy = true;
            pending = readOnce();
            return pending;
        }
        /** Resolves when no read is in flight (never rejects). */
        function idle() {
            return pending ? pending.then(() => undefined) : Promise.resolve();
        }
        function arm() {
            handle = timer.set(intervalMs, () => {
                handle = null;
                if (!on) return;
                arm();
                tick();
            });
        }
        return {
            start() {
                if (on) return;
                on = true;
                arm();
                tick();
            },
            stop() {
                on = false;
                if (handle != null) timer.clear(handle);
                handle = null;
                setState('stopped', '');
            },
            tick,
            idle,
            get running() {
                return on;
            },
            get state() {
                return state;
            },
            get reason() {
                return reason;
            }
        };
    }

    const StudioLoad = {
        SECTIONS,
        SECTION_LABELS,
        POLL_MS,
        ROW_TAG,
        ROW_SCHEMA,
        sampleFromHealth,
        createSampler,
        createPeak,
        PEAK_SPAN_MS,
        toRow,
        stats,
        summarize,
        createRunRecorder,
        formatLive,
        barSegments,
        describe,
        formatSummary,
        fmtLoops,
        createPoller
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = StudioLoad;
    root.StudioLoad = StudioLoad;
})(typeof window !== 'undefined' ? window : globalThis);
