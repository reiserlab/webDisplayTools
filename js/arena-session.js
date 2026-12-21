/**
 * arena-session.js — the single shared arena connection broker (Stage A).
 *
 * Owns ONE ArenaLink + ONE ArenaRunner for a page, multicasts the link's
 * callbacks (log / error / disconnect) to any number of subscribers, and
 * exposes the union of what arena_console.html and experiment_designer_v3.html
 * need: connection lifecycle, a raw queued send (console), and the run
 * mechanism — single trial + whole sequence + STOP (designer).
 *
 * WHY THIS EXISTS: both pages today each `new window.ArenaLink(...)` (console
 * ~:1139 classic; designer ~:5216 inside its ES-module block) and the designer
 * also `new ArenaRunner(...)` and pokes the runner's private `_clear()` on
 * disconnect. This module collapses that duplicated ownership into one place so
 * the console, the (Stage B) runner page, and the (Stage C) merged page can all
 * drive the same broker with identical, tested logic.
 *
 * LOADING: classic <script src> only — window-global + CommonJS dual-export, NO
 * ES `export` (a bare `export` breaks classic loading and the whole point is to
 * dodge the catastrophic ES-import-failure-under-GitHub-Pages-cache bug; see
 * CLAUDE.md). Load order: the classic <script src> tags for arena-wire-g6.js,
 * arena-link.js, arena-runner-g6.js MUST appear before this one, and this one
 * before any module block that reads window.ArenaSession.
 *
 * NOT YET WIRED: as of Stage A first commit, no HTML page loads this file. It is
 * the contract for review; the two pages are retrofitted in a later step.
 *
 * EVENTS (subscribe with .on(event, fn) — returns an unsubscribe fn):
 *   'log'        (msg:string)                  — transport trace line (tx/rx/notes)
 *   'error'      (err:Error)                    — background read-loop error
 *   'disconnect' ({ involuntary:boolean })      — port closed (cable-pull = true, user Disconnect = false)
 *   'state'      ({connected, starting})        — connection/run state changed; re-evaluate
 *                                                 UI gating. The payload is what the getters of
 *                                                 the same names say at that moment.
 *   'runstatus'  (s:object)                     — runner status/progress phase (single-trial AND sequence)
 *   'fault'      (f:object)                     — closed-loop controller fault (fw #50); the run is aborting
 *   'bridgelost' ({info, action, running})      — the FicTrac bridge socket dropped without being
 *                                                 asked to. action: 'aborted' (the run is stopping,
 *                                                 outcome BRIDGE_LOST) | 'continued' (a test run that
 *                                                 needs nothing from the bridge) | 'idle' (no run).
 *                                                 info = the client's 'lost' info (info.apply: a
 *                                                 closed loop was running, e.g. the Console's)
 *   'bootwait'   ({phase, …})                   — boot gate progress (only after enableBootGate()):
 *                                                 {phase:'probe'} the port is open and the gate asks
 *                                                 the controller for its features; {phase:'waiting',
 *                                                 status, waited, elapsedMs, limitMs, flags} one event
 *                                                 per observation (status: 'no_reply' | 'scan_pending' |
 *                                                 'fingerprints' | 'bad_reply'; waited: the controller
 *                                                 has said "not ready" or has not answered for
 *                                                 500 ms, the time for a page to show its dialog;
 *                                                 limitMs: the "not ready" limit of this phase, from
 *                                                 the open of the port: 25 s, 120 s for the sweep);
 *                                                 {phase:'done', outcome, elapsedMs, waited} the gate
 *                                                 ended and connect() settles. Outcomes that connect:
 *                                                 'ready' (the controller reported ready),
 *                                                 'display_active' (a display is running, which
 *                                                 pauses the panel firmware check: not waited for),
 *                                                 'not_needed' (firmware without the feature).
 *                                                 Outcomes that do not: 'timeout' (it answers, but
 *                                                 its panel scan is still pending after 25 s or it
 *                                                 is not ready after 120 s: {limitMs: the limit that
 *                                                 was hit, lastStatus}; the link is closed),
 *                                                 'no_reply' (nothing came from the controller for
 *                                                 25 s in a row, + 4 s for a request under way, or
 *                                                 a request failed: {timedOut, quietMs, error}; the
 *                                                 link is closed), 'cancelled'
 *                                                 (disconnect() or a lost port). All three carry
 *                                                 `code`, the code of the error connect() rejects
 *                                                 with.
 *
 * BOOT GATE (opt-in, enableBootGate()): for several seconds after a reset the controller
 * answers nothing, then blanks the panels and scans them, and that scan blocks its command
 * loop (~50 ms per absent panel, up to ~2.4 s; once more 4 s later when a panel is absent).
 * Firmware with feature bit 12 (boot_scan_flag) reports it in the GET_PANEL_INVENTORY flags.
 * With the gate on, connect() and reconnect() resolve only when the controller has started
 * up. Until then the session is STARTING: `connected` is false (a 'state' event can still
 * come, from stop() for example; its payload then says {connected: false, starting: true}),
 * and send() / sendBulkRead() / runTrial() / runSequence() are refused (ARENA_STARTING_UP).
 * Nothing is queued for later: a command kept across the wait could outlive the STOP, the
 * bridge loss or the replay that should have cancelled it. Only the gate uses the link (one
 * GET_CONTROLLER_INFO, then GET_PANEL_INVENTORY polls, and GET_HEALTH to see whether a
 * display is running; a GET_CONTROLLER_INFO reply that cannot be read is asked for again,
 * it is not taken for old firmware), one request at a time, and none is given up before a
 * limit of the gate, so no reply of the gate is still to come when connect() resolves. (One
 * exception: a request that FAILED while the link stayed connected is asked again after a
 * pause. An echo desync is an answer that cannot be read; its own reply may still come, see
 * "Known limits" in the rules document. A failed write is no answer: a gate that hears
 * nothing from the controller for the silence time ends 'no_reply', never as connected.)
 * disconnect() cancels a pending connect(). A page needs no startup check of its own: it
 * awaits connect().
 * The open of the port has a limit of its own (a port that never opens rejects connect()).
 * Three limits end the wait: 25 s in a row without a frame from the controller, at any point
 * (ARENA_NO_REPLY); the panel scan still pending 25 s after the port opened; not ready 120 s
 * after the port opened (the fingerprint sweep of an arena whose panels do not answer it can
 * take 102 s; both ARENA_NOT_READY). See BOOT_GATE_DEFAULTS.
 * A controller that answers but has not reported ready by its limit is NOT connected
 * to: the port is closed and connect() rejects with ARENA_NOT_READY. So the session has three
 * states only: disconnected, starting, connected (and ready). There is no "connected for
 * diagnostics" state; a page that must look at such a controller does not turn the gate on.
 * An automatic reconnect names the controller it expects (`expectMac`): another one is
 * refused the same way (ARENA_WRONG_CONTROLLER), before the session is connected.
 * See _open and _runBootGate; the whole lifecycle is in
 * docs/development/arena-studio-rules-detail.md ("Controller boot gate").
 *
 * SEND / STOP SEMANTICS: ArenaLink.send is single-flight + echo-correlated +
 * FIFO-queued (arena-link.js). STOP therefore QUEUES behind any in-flight send
 * — it is best-effort, not a wire interrupt — and on a slept/backgrounded tab
 * host-side timers may not fire. This module does not pretend otherwise.
 */
(function (global) {
    'use strict';

    // Page-wide singleton (one connection per page). Held in closure scope.
    let _shared = null;

    // Monotonic ms clock for durations (performance.now in browsers + Node ≥16;
    // Date.now fallback). Wall-clock `t` stamps stay Date.now (epoch, for t0 offsets).
    const monoNow =
        typeof performance !== 'undefined' && typeof performance.now === 'function'
            ? () => performance.now()
            : () => Date.now();

    const EVENTS = [
        'log',
        'error',
        'disconnect',
        'state',
        'runstatus',
        'fault',
        'bridgelost',
        'bootwait'
    ];

    // Boot gate numbers (enableBootGate takes overrides; tests use short times).
    // The bits the gate reads are the wire module's (readBootReply): none is numbered here.
    // The largest pattern file readPatternFile() reads in blocks: the size comes from the
    // controller's reply and is not trusted with an allocation beyond this.
    const PATTERN_FILE_MAX_BYTES = 256 * 1024 * 1024;
    // The whole card as one archive: the sum of all files, before anything is allocated.
    // The page holds the files and the finished ZIP at once (twice this), and at 184 bytes
    // per request a larger card would take the better part of an hour.
    const SD_ARCHIVE_MAX_BYTES = 256 * 1024 * 1024;
    const SD_PATTERN_MAX_COUNT = 256; // firmware pattern list

    /**
     * Does this host lose bytes in a raw serial stream from the controller (0x84, 0x8A)?
     * Chrome on macOS does (its tty input queue holds about 1 KB); Windows and Linux do not,
     * and there the stream is much faster than one request per 184 bytes. So block reads
     * are used on macOS only. localStorage 'arena.blockReads' = 'on' | 'off' overrides the
     * choice on this browser (bench tests on either kind of host).
     * @param {'on'|'off'} [forced] the session's own override (tests)
     */
    function hostLosesStreamBytes(forced) {
        if (forced === 'on') return true;
        if (forced === 'off') return false;
        try {
            // window.localStorage only: Node has a global of that name that warns when read.
            const v =
                typeof window !== 'undefined' &&
                window.localStorage &&
                window.localStorage.getItem('arena.blockReads');
            if (v === 'on') return true;
            if (v === 'off') return false;
        } catch (_) {
            /* storage blocked: fall through to the platform */
        }
        const nav = typeof navigator !== 'undefined' ? navigator : null;
        if (!nav) return false;
        const platform = (nav.userAgentData && nav.userAgentData.platform) || nav.platform || '';
        return /mac/i.test(platform) || /Mac OS X/.test(nav.userAgent || '');
    }

    const BOOT_GATE_DEFAULTS = {
        pollMs: 300, // pause between readiness polls
        slowReplyMs: 500, // a request of the gate unanswered for this long counts as "not ready"
        // THREE limits. All end the gate with the port closed and connect() rejecting.
        // 1. Silence (rolling): no frame from the controller for this long in a row, at
        //    any point of the gate: it is not there, or not there any more ('no_reply',
        //    ARENA_NO_REPLY). A controller answers nothing for its first ~6.2 s after a
        //    reset (its USB port is there from ~0.7 s: measured, arena 10-10), for up to
        //    ~2.4 s while it scans its panels and for up to 3.4 s in one fingerprint step
        //    of a panel that does not answer; 25 s is far above all of them.
        silenceMs: 25000,
        // 2. The panel scan: the controller answers, but has not said that its boot scan
        //    is done (BOOT_SCAN_PENDING clear) this long after the port opened ('timeout',
        //    ARENA_NOT_READY). The firmware clears that flag about 3.5 s after its reset,
        //    plus the scan (50 ms per absent panel), plus, with a panel absent, 4 s and
        //    the scan once more: about 9.5 s (20 panels) or 10.5 s (30), at most about
        //    14 s when a fingerprint step delays the retry.
        scanMs: 25000,
        // 3. The total: the controller keeps answering but has not reported ready
        //    (BOOT_SCAN_PENDING and FP_IN_PROGRESS both clear) this long after the port
        //    opened ('timeout', ARENA_NOT_READY). Only the fingerprint sweep can take
        //    this long: a panel that answers the scan but not the sweep costs up to 3.4 s
        //    (firmware: kEnterRetryDelayMs 400 + kVerifyTimeoutMs 3000), so a sweep with
        //    EVERY panel failing takes 68 s on 20 panels (arena 10-10) and 102 s on 30
        //    (arena 10-14), after the ~14 s of the scan: 116 s. With 25 s here, seven
        //    failing panels were enough to refuse a controller that works.
        maxMs: 120000,
        // Every request of the gate waits for its reply for the silence time that is
        // left (never beyond the total limit) plus this, so no request gives up early
        // and none is left with its reply still to come. A request that runs out ends
        // the gate ('no_reply').
        graceMs: 4000,
        backstopMs: 1000, // after a request's own time: the same end if it never settles
        // The open of the serial port itself (after the port chooser): a port that has not
        // opened by then rejects connect(). reconnect() adds the link's own search time.
        openMs: 10000
    };
    // A timer may fire this much before its time on the monotonic clock.
    const TIMER_SLACK_MS = 5;
    // ArenaLink.reconnect looks for the port for this long by default (its `timeoutMs`).
    const LINK_RECONNECT_MS = 10000;
    // Trace-log words for the gate's status (one line per change).
    const BOOT_STATUS_TEXT = {
        no_reply: 'no answer yet',
        scan_pending: 'panel scan pending',
        fingerprints: 'reading panel firmware',
        bad_reply: 'an answer that could not be read'
    };

    // How the boot gate reads its two replies. The ONE place that says what "ready" is.
    //   'info' (GET_CONTROLLER_INFO 0xC2) → null for a reply that cannot be read (an error
    //       status, a shape the firmware does not send, a feature bitmap that was cut: it
    //       is not "old firmware", it is asked again), else {info, reportsScan, hasHealth}.
    //       reportsScan: this firmware reports its boot scan (the feature bit), so the
    //       inventory is polled; without it the controller is ready as soon as it answers.
    //       hasHealth: GET_HEALTH may be sent (never blind: an unknown opcode draws an
    //       error glyph on the arena).
    //   'inventory' (GET_PANEL_INVENTORY 0xD1) → null for a reply that cannot be read,
    //       else {flags, pending, sweeping, ready}. ready: the boot scan (and its retry)
    //       has run AND no fingerprint sweep is running.
    // Which bit is which is the wire module's business (ArenaWireG6.FEATURE_BITS
    // 'boot_scan_flag', CAPABILITY_BITS 'health', PANEL_INVENTORY_FLAGS): the decoded
    // names and the named flags are used here, no bit number.
    function readBootReply(W, what, resp) {
        const decode = (fn) => {
            try {
                return typeof fn === 'function' ? fn(resp) : null;
            } catch (_) {
                return null;
            }
        };
        if (what === 'info') {
            const info = decode(W.decodeControllerInfo);
            if (!info || info.featuresTruncated) return null;
            const has = (list, name) => Array.isArray(list) && list.indexOf(name) >= 0;
            return {
                info,
                reportsScan:
                    has(info.features, 'boot_scan_flag') &&
                    !!W.PANEL_INVENTORY_FLAGS &&
                    typeof W.encodeGetPanelInventory === 'function' &&
                    typeof W.decodePanelInventory === 'function',
                hasHealth:
                    typeof W.encodeGetHealth === 'function' &&
                    typeof W.decodeHealth === 'function' &&
                    has(info.capabilities, 'health')
            };
        }
        const inv = decode(W.decodePanelInventory);
        const FLAGS = W.PANEL_INVENTORY_FLAGS;
        if (!inv || !FLAGS) return null;
        const pending = !!(inv.flags & FLAGS.BOOT_SCAN_PENDING);
        const sweeping = !!(inv.flags & FLAGS.FP_IN_PROGRESS);
        return { flags: inv.flags, pending, sweeping, ready: !pending && !sweeping };
    }

    class ArenaSession {
        /**
         * @param {object} [opts]
         * @param {object} [opts.wire]      ArenaWireG6-like encoder set (default window.ArenaWireG6)
         * @param {Function} [opts.LinkClass]  ArenaLink ctor (default window.ArenaLink) — injectable for tests
         * @param {object} [opts.RunnerLib]    ArenaRunnerG6 module (default window.ArenaRunnerG6) — injectable for tests
         * @param {'on'|'off'} [opts.blockReads] force block reads on or off (default: on macOS only)
         */
        constructor(opts) {
            const o = opts || {};
            this._wire = o.wire || (typeof window !== 'undefined' ? window.ArenaWireG6 : undefined);
            // 'on' | 'off': force block reads on or off for this session (tests); else the host decides.
            this._blockReadsForced =
                o.blockReads === 'on' || o.blockReads === 'off' ? o.blockReads : null;
            this._blockReads = null; // {conn, value}: usesBlockReads() of the current connection
            this._archiveBusy = false; // readSdArchive() by blocks is running
            const LinkClass =
                o.LinkClass || (typeof window !== 'undefined' ? window.ArenaLink : undefined);
            const RunnerLib =
                o.RunnerLib || (typeof window !== 'undefined' ? window.ArenaRunnerG6 : undefined);
            // Optional: the FicTrac bridge client (js/fictrac-bridge-client.js). Only
            // needed to drive/log FicTrac; absent ⇒ fictrac ops degrade gracefully.
            const BridgeClientLib =
                o.BridgeClientLib ||
                (typeof window !== 'undefined' ? window.FicTracBridgeClient : undefined);
            if (!LinkClass)
                throw new Error('ArenaSession: window.ArenaLink not loaded (check <script> order)');
            if (!RunnerLib)
                throw new Error(
                    'ArenaSession: window.ArenaRunnerG6 not loaded (check <script> order)'
                );

            this._LinkClass = LinkClass;
            this._handlers = {};
            EVENTS.forEach((e) => (this._handlers[e] = new Set()));
            // Replay/viewer mode uses this broker-level latch to guarantee that
            // no NEW serial operation can be started while historical data is
            // being presented as if it were live.  The latch is deliberately in
            // ArenaSession (rather than in one UI) because console sends,
            // sequence runs, FicTrac frame application, and bulk reads all meet
            // here.  null means normal live operation.
            this._outputInhibitedReason = null;
            // Boot gate (see the header): off until enableBootGate(). `_boot` is the
            // connect() / reconnect() in progress (the session is "starting" while it is
            // set), `_bootResult` how the gate of this connection ended.
            this._bootCfg = null;
            this._boot = null;
            this._bootResult = null;
            // An open that was given up on (its limit) and has not settled yet: until it
            // has, the link is not handed out and no new connect is started on it.
            this._stalledOpen = null;

            // ONE link with the three callbacks fanned out to subscribers. On an
            // INVOLUNTARY loss (cable-pull / read-loop death) abort the runner
            // WITHOUT sending STOP (the port is gone) via the new public abort().
            // Fall back to the legacy private _clear() if abort() is absent — this
            // tolerates a GitHub-Pages stale-cache window where a freshly-deployed
            // arena-session.js runs against an older cached arena-runner-g6.js that
            // predates abort(). Harmless once caches catch up.
            this._displayCommands = 0;
            // connectionCount / stopCount (see the getters).
            this._connections = 0;
            this._stops = 0;
            this._link = new LinkClass({
                onLog: (msg) => this._emit('log', msg),
                onError: (err) => this._emit('error', err),
                onDisconnect: () => {
                    this._abortRunner();
                    this._cancelBootGate('the connection was lost', true);
                    this._emit('disconnect', { involuntary: true });
                    this._emit('state');
                }
            });
            // The FicTrac bridge client. Its applyFrame routes through THIS session's
            // send() (not the bare link) so the command logger (below) captures the
            // streamed SET_FRAME_POSITION frames too. Consumers (console / designer)
            // override clampFrame / canApply and drive connect/apply/logging via
            // .bridge. Null when the module isn't loaded — the runner tolerates it.
            this._bridge = BridgeClientLib
                ? new BridgeClientLib({
                      // A controller REJECT (status ≠ 0 — "no pattern selected",
                      // "index out of range") is an apply failure too, so the
                      // bridge client's fault detector counts it. Bench
                      // 2026-09-12: 21k rejects streamed for minutes without
                      // tripping anything because only throws were counted.
                      applyFrame: (i) =>
                          this.send(this._wire.encodeSetFramePosition(i)).then((resp) => {
                              const d = this._wire.decodeResponse
                                  ? this._wire.decodeResponse(resp)
                                  : null;
                              if (d && !d.ok) {
                                  const e = new Error(
                                      'controller rejected SET_FRAME_POSITION (status ' +
                                          d.status +
                                          ')'
                                  );
                                  e.status = d.status;
                                  throw e;
                              }
                              return resp;
                          })
                  })
                : null;
            // The runner sends through THIS session, not the bare link, so every
            // wire command it issues (trialParams, STOP, AO/DO…) lands in the run
            // log as an arena_command row next to the 0x70 stream — the fw #50
            // post-mortem needs the 0x08 timeout in the same record — and obeys
            // the output interlock like every other sender.
            const self = this;
            const runnerLink = {
                send: (bytes, opts) => self.send(bytes, opts),
                get connected() {
                    return self.connected; // not while the controller is starting up
                }
            };
            this._runner = new RunnerLib.ArenaRunner(runnerLink, this._wire, this._bridge);
            // Closed-loop fault (fw #50): the bridge client latched
            // controller_unresponsive → abort the run WITHOUT a STOP through the
            // wedged link (runner.fault: reason + 'fault' status event, then the
            // abort unwind; the sequence's finally still tries one STOP and
            // records stopAcked) and tell the page.
            if (this._bridge && typeof this._bridge.on === 'function') {
                this._bridge.on('fault', (f) => {
                    const kind = (f && f.kind) || 'controller_unresponsive';
                    if (typeof this._runner.fault === 'function') this._runner.fault(kind, f);
                    else this._abortRunner();
                    this._emit('fault', f);
                    this._emit('state');
                });
                // Bridge lost mid-run (LAB-303 S1, ww18 2026-10-15): the socket dropped
                // without disconnect() asking. The client has already forced apply off
                // and failed every pending request; the RUNNER decides whether the run
                // stops (it needs the bridge) or continues, and the page banners it.
                this._bridge.on('lost', (info) => this._onBridgeLost(info));
            }
        }

        _onBridgeLost(info) {
            const running = !!this._runner.active;
            let action = running ? 'continued' : 'idle';
            if (typeof this._runner.onBridgeLost === 'function') {
                action = this._runner.onBridgeLost(info);
            } else if (running && !this.outputInhibited) {
                // Stale-cache runner without onBridgeLost: stop the run the ordinary way
                // (the serial link is fine) rather than let it run on blind.
                this._runner.stop().catch(() => {});
                action = 'aborted';
            }
            this._emit('bridgelost', { info: info || null, action, running });
            this._emit('state');
        }

        /** Web Serial available? (Chromium-desktop only.) Gate every connect UI on this. */
        static isSupported() {
            const LinkClass = typeof window !== 'undefined' ? window.ArenaLink : undefined;
            return !!(LinkClass && LinkClass.isSupported && LinkClass.isSupported());
        }

        /** The lazily-created page-wide singleton. Every consumer calls this. */
        static shared(opts) {
            if (!_shared) _shared = new ArenaSession(opts);
            return _shared;
        }

        /** Test/teardown hook: drop the singleton (does not close any open port). */
        static _resetShared() {
            _shared = null;
        }

        // ---- events ----------------------------------------------------------

        /** Subscribe. Returns an unsubscribe fn. */
        on(event, handler) {
            if (!this._handlers[event])
                throw new Error('ArenaSession: unknown event "' + event + '"');
            this._handlers[event].add(handler);
            return () => this.off(event, handler);
        }

        off(event, handler) {
            if (this._handlers[event]) this._handlers[event].delete(handler);
        }

        _emit(event, ...args) {
            const set = this._handlers[event];
            if (!set) return;
            // 'state' carries what the session is now (the same as its getters say).
            if (event === 'state' && !args.length) {
                args = [{ connected: this.connected, starting: this.starting }];
            }
            // Copy so a handler that unsubscribes mid-dispatch can't mutate the live set.
            for (const fn of Array.from(set)) {
                try {
                    fn(...args);
                } catch (e) {
                    // A subscriber throwing must not break the broker or sibling subscribers.
                    if (event !== 'error') this._emit('error', e);
                }
            }
        }

        // Abort a run WITHOUT a STOP send (the port is gone). Prefers the public
        // abort(); falls back to the legacy private _clear() for a stale-cache runner.
        _abortRunner() {
            if (typeof this._runner.abort === 'function') this._runner.abort();
            else if (typeof this._runner._clear === 'function') this._runner._clear();
        }

        // ---- hardware-output interlock --------------------------------------

        /** True while new serial/hardware operations are blocked. */
        get outputInhibited() {
            return this._outputInhibitedReason !== null;
        }

        /** Human-readable owner/reason for the active interlock, or null. */
        get outputInhibitedReason() {
            return this._outputInhibitedReason;
        }

        /**
         * Enable/clear the page-wide hardware-output interlock.
         *
         * Pass a non-empty reason to enable it; pass null/false/'' to clear it.
         * Enabling while a runner is active is rejected: an already-started
         * wire transaction cannot be recalled safely, so the caller must stop
         * the live run before entering replay.  `disconnect()` remains allowed
         * under the interlock so the serial port can always be closed.
         *
         * @returns {boolean} true when the latch changed
         */
        setOutputInhibited(reason) {
            const next =
                reason === null || reason === undefined || reason === false
                    ? null
                    : String(reason).trim() || null;
            if (next && this._runner.active) {
                const e = new Error(
                    'Cannot inhibit arena output while a run is active — stop the live run first.'
                );
                e.code = 'ARENA_RUN_ACTIVE';
                throw e;
            }
            if (next === this._outputInhibitedReason) return false;
            this._outputInhibitedReason = next;
            this._emit('state');
            return true;
        }

        _assertOutputAllowed(operation) {
            if (!this.outputInhibited) return;
            const e = new Error(
                'Arena hardware output is inhibited' +
                    (this._outputInhibitedReason ? ' (' + this._outputInhibitedReason + ')' : '') +
                    '; cannot ' +
                    operation +
                    '.'
            );
            e.name = 'ArenaOutputInhibitedError';
            e.code = 'ARENA_OUTPUT_INHIBITED';
            e.reason = this._outputInhibitedReason;
            e.operation = operation;
            throw e;
        }

        // ---- connection lifecycle -------------------------------------------

        /**
         * True while the serial port is open and the controller may be used. With the
         * boot gate on (enableBootGate) that is NOT yet the case while connect() /
         * reconnect() is pending: the port is open then, but only the gate uses it.
         */
        get connected() {
            return this._link.connected && !this._boot && !this._stalledOpen;
        }

        /**
         * True from the call of connect() / reconnect() until it resolves or rejects, when
         * the boot gate is on. Every send and run is refused meanwhile (ARENA_STARTING_UP);
         * disconnect() cancels it.
         */
        get starting() {
            return this._boot !== null;
        }

        /**
         * Open the port. MUST be called inside a user gesture (the OS port
         * chooser runs on the first await). Convenience requestPort()+open().
         * With the boot gate on, resolves only when the controller has started up (see
         * the header), and rejects when it did not answer (code ARENA_NO_REPLY), when
         * disconnect() was called meanwhile (ARENA_CONNECT_CANCELLED), when the port
         * went away (ARENA_CONNECTION_LOST) or when the port did not open
         * (ARENA_OPEN_TIMEOUT). 'state' is emitted when it settles. A controller that
         * answered but never reported ready by the limit is not connected to: the port is
         * closed and connect() rejects with ARENA_NOT_READY.
         * `expectMac` (gate on; an automatic reconnect passes it, a manual Connect does
         * not): the MAC the controller must report in its GET_CONTROLLER_INFO reply. Another
         * MAC, or a reply without one, is a refused connect: the port is closed and
         * connect() rejects with ARENA_WRONG_CONTROLLER. The session never was connected,
         * so no subscriber initializes that controller.
         * @param {object} [opts] {filters?, baudRate?, expectMac?} — forwarded to
         *        ArenaLink.connect
         */
        async connect(opts) {
            this._assertOutputAllowed('connect');
            const link = this._link;
            // With the gate on, the port chooser and the open are two steps: the chooser
            // takes as long as the user needs, the open has a limit (_open).
            if (
                this._bootCfg &&
                !link.connected &&
                typeof link.requestPort === 'function' &&
                typeof link.open === 'function'
            ) {
                await this._open(
                    () => link.open(opts).then(() => link.port),
                    () =>
                        link.requestPort(
                            opts && opts.filters ? { filters: opts.filters } : undefined
                        ),
                    0,
                    opts && opts.expectMac
                );
                return;
            }
            await this._open(() => link.connect(opts));
        }

        /**
         * Re-open the controller from the already-granted ports, no user gesture
         * (see ArenaLink.reconnect — fw #50 recovery / soak continuation). Emits
         * 'state' on success; rejects with the link's reason (ambiguous / timeout), or,
         * with the boot gate on, as connect() does (`opts.expectMac`: see connect()).
         */
        async reconnect(opts) {
            this._assertOutputAllowed('reconnect');
            if (typeof this._link.reconnect !== 'function') {
                throw new Error('ArenaLink.reconnect unavailable (stale arena-link.js?)');
            }
            // The link looks for the port for `timeoutMs` first: the open limit comes on top.
            const searchMs = opts && opts.timeoutMs > 0 ? opts.timeoutMs : LINK_RECONNECT_MS;
            return this._open(
                () => this._link.reconnect(opts),
                null,
                searchMs,
                opts && opts.expectMac
            );
        }

        // Open the link with `openLink` (a () => Promise). With the boot gate on, and only
        // for a link that is not open yet, the session is "starting" from BEFORE the link
        // opens (a subscriber to the link's "-- connected" trace line must not be able to
        // send) until the gate has ended. A second connect() / reconnect() meanwhile
        // joins the one in progress: one gate per connection, never two.
        // `choose` (connect() only): the port chooser, before the open and without a limit.
        // The open itself is given up after openMs (+ `searchMs`, the link's own search
        // for a port in reconnect()): see _openWithin.
        // `expectMac`: the controller this gate must find (see connect()). A call that
        // joins a gate in progress gets that gate's answer, with that gate's expectation.
        _open(openLink, choose, searchMs, expectMac) {
            if (this._boot) return this._boot.opened;
            if (!this._bootCfg || this._link.connected) {
                const wasConnected = this._link.connected;
                return openLink().then((port) => {
                    if (!wasConnected) this._connections++;
                    this._emit('state');
                    return port;
                });
            }
            if (this._stalledOpen) {
                const e = new Error(
                    'The serial port is still being opened from the last attempt. ' +
                        'Replug the controller or reload the page, then connect again.'
                );
                e.code = 'ARENA_OPEN_PENDING';
                return Promise.reject(e);
            }
            this._bootResult = null;
            const gate = this._newBootGate();
            gate.expectMac = expectMac ? String(expectMac).toUpperCase() : null;
            gate.opened = (async () => {
                let port;
                try {
                    if (choose) await choose();
                    // disconnect() during the chooser: nothing is opened.
                    if (gate.ended) throw gate.error;
                    port = await this._openWithin(
                        gate,
                        openLink,
                        gate.cfg.openMs + (searchMs || 0)
                    );
                } catch (e) {
                    // The chooser was dismissed, the port is busy, no granted port came
                    // back, or the port did not open in time.
                    if (this._boot === gate) {
                        this._boot = null;
                        this._emit('state');
                    }
                    throw gate.ended && gate.error ? gate.error : e; // cancelled meanwhile
                }
                if (gate.ended) {
                    // disconnect() was called while the port was being opened. The session
                    // stays "starting" until that port is closed again (see _finishBootGate).
                    try {
                        await this._link.close();
                    } catch (_) {
                        /* best-effort */
                    }
                    if (this._boot === gate) {
                        this._boot = null;
                        this._emit('state');
                    }
                    throw gate.error;
                }
                gate.t0 = monoNow();
                gate.heardAt = gate.t0; // the silence is counted from the open of the port
                gate.phase = 'probe';
                this._emit('bootwait', { phase: 'probe' });
                this._runBootGate(gate).catch((e) => {
                    // A bug in the gate: fail closed. Whether the controller is ready is
                    // not known, so the connection is not handed out.
                    this._finishBootGate(
                        gate,
                        'no_reply',
                        'internal error: ' + ((e && e.message) || String(e))
                    );
                    this._emit('error', e);
                });
                await gate.result;
                return port;
            })();
            return gate.opened;
        }

        // The open of the link, given up after `ms`: connect() then rejects
        // (ARENA_OPEN_TIMEOUT) and the session is no longer "starting". Web Serial cannot
        // cancel an open, so one that still comes through later is closed again, and until
        // it has settled the link is not handed out (`connected` stays false) and no new
        // connect is started on it (ARENA_OPEN_PENDING): two opens would share one link.
        // The timer is not the gate's backstop: a disconnect() during the open leaves it
        // running, so the session cannot wait for a port that never opens.
        _openWithin(gate, openLink, ms) {
            const opening = Promise.resolve().then(openLink);
            return new Promise((resolve, reject) => {
                let timer = setTimeout(() => {
                    timer = null;
                    const e = new Error(
                        'The serial port did not open within ' +
                            Math.round(ms / 1000) +
                            ' s. Replug the controller or reload the page, then connect again.'
                    );
                    e.code = 'ARENA_OPEN_TIMEOUT';
                    const stalled = opening
                        .then(() => this._link.close())
                        .catch(() => {})
                        .then(() => {
                            if (this._stalledOpen === stalled) this._stalledOpen = null;
                            this._emit('state');
                        });
                    this._stalledOpen = stalled;
                    this._emit('log', '-- the serial port did not open: giving up on it');
                    reject(e);
                }, ms);
                opening.then(
                    (port) => {
                        if (timer === null) return; // given up on: closed above
                        clearTimeout(timer);
                        resolve(port);
                    },
                    (e) => {
                        if (timer === null) return;
                        clearTimeout(timer);
                        reject(e);
                    }
                );
            });
        }

        /** Discard stale RX bytes on the link (quiet-period resync). 0 when unsupported. */
        flushRx() {
            return typeof this._link.flushRx === 'function' ? this._link.flushRx() : 0;
        }

        /**
         * User-initiated teardown: stop any active run (best-effort STOP), then
         * close the port. Emits 'disconnect' with involuntary:false. Always safe. While
         * the controller is starting up it cancels the pending connect() / reconnect().
         */
        async disconnect() {
            // A port that is still being opened is closed by _open as soon as it is open
            // (closing the link under its own open() would leave the port open).
            const opening = !!this._boot && this._boot.t0 === null;
            this._cancelBootGate('disconnected');
            if (this._runner.active) {
                // The interlock is normally enabled only while idle.  If an
                // injected/legacy runner nevertheless reports active, abort it
                // locally rather than violating the latch with a STOP frame.
                if (this.outputInhibited) this._abortRunner();
                else {
                    try {
                        await this._runner.stop();
                    } catch (_) {
                        /* best-effort */
                    }
                }
            }
            if (!opening) {
                try {
                    await this._link.close();
                } catch (_) {
                    /* best-effort */
                }
            }
            this._emit('disconnect', { involuntary: false });
            this._emit('state');
        }

        // ---- boot gate: connect() resolves when the controller has started up ----

        /**
         * Turn the boot gate on for this session (see the header). Off by default: a page
         * that never calls this connects exactly as before. `opts` overrides the numbers
         * in BOOT_GATE_DEFAULTS (tests). Takes effect at the next connect() / reconnect().
         */
        enableBootGate(opts) {
            this._bootCfg = Object.assign({}, BOOT_GATE_DEFAULTS, opts || {});
            return this;
        }

        /**
         * The boot gate run in progress, once the port is open: {phase: 'probe' |
         * 'waiting', status, waited, elapsedMs}, or null. `waited` turns true at the first
         * poll that says "not ready", or when a request of the gate is unanswered for
         * slowReplyMs: from then on a page shows its "starting up" dialog. A controller
         * that answers at once and is ready at its first poll never sets it.
         */
        get bootWait() {
            const g = this._boot;
            if (!g || g.t0 === null) return null;
            return {
                phase: g.phase,
                status: g.status,
                waited: g.waited,
                elapsedMs: Math.round(monoNow() - g.t0)
            };
        }

        /**
         * How the boot gate of this connection ended: {outcome, elapsedMs, waited}, or
         * null (no gate, still starting, or not connected). outcome 'ready' is the only
         * one that says the controller reported ready ('display_active' and 'not_needed'
         * connect without that report). A gate that ended any other way left no connection.
         */
        get bootGateResult() {
            return this._bootResult;
        }

        // True while the link may not be used by anyone but the gate: a connect() /
        // reconnect() is in progress, or an open that was given up on has not settled.
        get _opening() {
            return this._boot !== null || this._stalledOpen !== null;
        }

        // Refused while the controller is starting up: nothing is queued for later (a
        // command kept for later can outlive the STOP, the bridge loss or the replay
        // that should have cancelled it).
        _startingError(operation) {
            const e = new Error(
                'The controller is still starting up; cannot ' + operation + ' yet.'
            );
            e.code = 'ARENA_STARTING_UP';
            e.operation = operation;
            return e;
        }

        // The state of one connect() / reconnect() with the gate on. From here on the
        // session is "starting": `connected` is false and sends are refused.
        _newBootGate() {
            const gate = {
                cfg: this._bootCfg, // the numbers of THIS run (enableBootGate may be called again)
                t0: null, // set when the port is open
                phase: 'opening',
                status: 'probe',
                waited: false,
                logged: null, // the status of the last trace line
                // True once the controller has sent ANYTHING in this run: a reply, also one
                // that cannot be read or belongs to another request. A request that failed
                // without one (a write error) is no answer. Without any, the gate ends
                // 'no_reply' at its limit, never as connected.
                heard: false,
                heardAt: null, // when the last frame came (before the first: the port opened)
                // True once an inventory reply said that the boot scan is done: from then
                // on only the fingerprint sweep is waited for, with the total limit.
                scanned: false,
                lastFailure: null, // of the last request, when it failed with nothing heard
                ended: false,
                error: null,
                opened: null, // the promise connect() / reconnect() returns
                timer: null,
                wake: null,
                slowTimer: null,
                backstop: null
            };
            gate.result = new Promise((resolve, reject) => {
                gate.resolve = resolve;
                gate.reject = reject;
            });
            gate.result.catch(() => {}); // awaited in _open; never an unhandled rejection
            this._boot = gate;
            return gate;
        }

        // The gate's own requests: straight to the link (everyone else is refused while
        // the session is starting; these only read), never in the bridge command log.
        // ONE at a time, and each is waited for until it is answered or the controller
        // is given up on, so no reply of the gate can arrive after connect() resolves.
        async _runBootGate(gate) {
            const cfg = gate.cfg;
            const W = this._wire;
            const live = () => this._boot === gate && !gate.ended;
            const elapsed = () => monoNow() - gate.t0;
            const quiet = () => monoNow() - gate.heardAt; // since the last frame
            // Either limit: nothing heard for the silence time, or answers for the limit
            // of this phase (the scan's, then the total) and none "ready".
            const limitMs = () => this._bootLimitMs(gate);
            const pastLimit = () => quiet() >= cfg.silenceMs || elapsed() >= limitMs();
            // The time to the next limit, for a pause: none sleeps past it.
            const left = () =>
                Math.max(0, Math.min(cfg.silenceMs - quiet(), limitMs() - elapsed()));
            // One 'waiting' event per observation. From the first sign that the controller
            // is not ready (`waited`), a page shows its dialog. The trace gets ONE line per
            // change of status: the polls themselves are sent quiet (about three a second).
            const report = (status, flags, detail) => {
                gate.status = status;
                gate.phase = 'waiting';
                const first = !gate.waited;
                gate.waited = true;
                if (status !== gate.logged) {
                    gate.logged = status;
                    this._emit(
                        'log',
                        (first
                            ? '-- controller is starting up, not connected until it is ready: '
                            : '-- controller starting up: ') +
                            (BOOT_STATUS_TEXT[status] || status) +
                            (flags == null
                                ? ''
                                : ' (inventory flags 0x' +
                                  flags.toString(16).padStart(2, '0') +
                                  ')') +
                            (detail ? ' (' + detail + ')' : '')
                    );
                }
                this._emit('bootwait', {
                    phase: 'waiting',
                    status,
                    waited: true,
                    elapsedMs: Math.round(elapsed()),
                    limitMs: limitMs(), // "not ready" ends the wait this long after the open
                    flags
                });
            };
            // One request. Its timeout is the silence time that is left (never beyond the
            // total limit) plus the grace, so it never gives up while the gate may still
            // end well: a request that lands in a silent stretch (the first seconds after
            // a reset, a blocking panel scan or fingerprint step) is simply answered
            // seconds later, and a controller that has gone quiet is given up after the
            // silence time, not at the total limit. Meanwhile, after `slowReplyMs` without a
            // reply, say "not ready" (any firmware: a controller that does not answer is
            // starting up). Returns:
            //   the reply frame;
            //   {failed: message, heard} for a request that failed while the link stayed
            //     connected and before its own time ran out. The caller asks again after
            //     its pause. `heard`: the controller sent something (an echo desync: the
            //     reply to a request of an earlier connection came first), which is an
            //     answer that cannot be read. Not heard (a write error): nothing came,
            //     that is no answer at all, and a gate that never hears anything ends
            //     'no_reply' at the silence limit (see `limit` below);
            //   null when the gate is over: it was cancelled, the link is closed, or the
            //     request ran out of its time ('no_reply').
            const ask = async (bytes, silently) => {
                if (!gate.waited) {
                    gate.slowTimer = setTimeout(() => {
                        if (live() && !gate.waited) report('no_reply', null);
                    }, cfg.slowReplyMs);
                }
                let resp = null;
                let failure = null;
                let heard = false;
                const waitMs =
                    Math.max(0, Math.min(cfg.silenceMs - quiet(), cfg.maxMs - elapsed())) +
                    cfg.graceMs;
                const sentAt = monoNow();
                // The backstop for a request that never settles at all (its own timeout
                // does not fire): the same end, a little later.
                gate.backstop = setTimeout(
                    () => this._finishBootGate(gate, 'no_reply', 'a request never settled'),
                    waitMs + cfg.backstopMs
                );
                try {
                    resp = await this._link.send(bytes, {
                        timeoutMs: waitMs,
                        quiet: !!silently // no trace line per poll: report() logs the changes
                    });
                    heard = true;
                    gate.lastFailure = null;
                } catch (e) {
                    failure = (e && e.message) || String(e) || 'request failed';
                    heard = !!(e && e.code === 'ARENA_LINK_DESYNC'); // a frame came, the wrong one
                }
                clearTimeout(gate.slowTimer);
                clearTimeout(gate.backstop);
                if (!live()) return null;
                if (heard) {
                    gate.heard = true;
                    gate.heardAt = monoNow();
                }
                if (failure) {
                    // A request's timeout fires when its time has run out, never before.
                    const ranOut = monoNow() - sentAt >= waitMs - TIMER_SLACK_MS;
                    if (ranOut || !this._link.connected) {
                        this._finishBootGate(gate, 'no_reply', failure);
                        return null;
                    }
                    gate.lastFailure = heard ? null : failure;
                    return { failed: failure, heard };
                }
                return resp;
            };
            // A limit is reached (asked before every request). The controller answered
            // (whatever it said) up to now and never said ready: 'timeout'. It sent nothing
            // for the silence time, or nothing at all (every request failed, a dead
            // writer): 'no_reply'. Either way the link is closed and connect() rejects.
            const limit = () =>
                gate.heard && quiet() < cfg.silenceMs
                    ? this._finishBootGate(gate, 'timeout')
                    : this._finishBootGate(gate, 'no_reply', gate.lastFailure || 'no reply');
            // What to say about a request that brought no reply that can be read: an answer
            // that could not be read, or (a failed write) no answer.
            const unread = (resp) =>
                resp.failed && !resp.heard
                    ? report('no_reply', null, resp.failed)
                    : report('bad_reply', null, badReply(resp));
            // A reply that does not decode (error status, short payload) is an answer all
            // the same: the gate goes on. Both replies are read by readBootReply.
            const read = (what, resp) => (resp.failed ? null : readBootReply(W, what, resp));

            // What a reply that could not be read was, for the trace.
            const badReply = (resp) => {
                if (resp.failed) return resp.failed;
                let d = null;
                try {
                    d = typeof W.decodeResponse === 'function' ? W.decodeResponse(resp) : null;
                } catch (_) {
                    d = null;
                }
                return d && !d.ok ? 'status ' + d.status : resp.length + ' bytes';
            };

            // 1. Which firmware is this? Only firmware with the feature bit reports the
            //    pending scan; any other is connected as soon as it answers. That needs a
            //    reply that DECODES: an error status or a reply that was cut is not "old
            //    firmware" (it would skip the gate), so it is asked for again, like any
            //    other answer that cannot be read, until one decodes or a limit.
            //    The limits are looked at before EACH request, also after the pause (a
            //    timer that fires late must not start a request past a limit).
            let got = null;
            for (let n = 0; ; n++) {
                if (pastLimit()) return limit();
                const resp = await ask(W.encodeGetControllerInfo(), n > 0);
                if (!resp) return;
                got = read('info', resp);
                if (got) break;
                unread(resp);
                if (!live()) return; // a subscriber disconnected
                if (pastLimit()) return limit();
                await this._bootSleep(gate, Math.min(cfg.pollMs, left()));
                if (!live()) return;
            }
            // Is this the controller the caller expects (an automatic reconnect)? Asked
            // at the first reply that decodes, before anything else is sent: another unit,
            // or one that names no MAC, is not connected to.
            if (gate.expectMac && (got.info.mac || null) !== gate.expectMac) {
                return this._finishBootGate(gate, 'wrong_controller', got.info.mac || null);
            }
            if (!got.reportsScan) return this._finishBootGate(gate, 'not_needed');
            // GET_HEALTH is never sent blind (an unknown opcode draws an error glyph on
            // the arena): only with the `health` capability bit of this reply.
            let askHealth = got.hasHealth;

            // 2. Poll GET_PANEL_INVENTORY page 0 until the controller is ready: the boot
            //    scan (and its retry) has run AND no fingerprint sweep is running. ONE
            //    such reply is enough: the firmware starts the sweep in the same step
            //    that ends the scan, and nothing but a host command starts either again,
            //    so "both clear" does not flip back while this page sends nothing else.
            //    The limits are looked at between requests: replies came, but never
            //    "ready". Until a reply says that the scan is done the limit is the
            //    scan's; from then on (only the sweep is left) it is the total.
            gate.phase = 'waiting';
            for (;;) {
                if (pastLimit()) return limit();
                const resp = await ask(W.encodeGetPanelInventory(), true);
                if (!resp) return;
                const inv = read('inventory', resp);
                if (inv && inv.ready) return this._finishBootGate(gate, 'ready');
                if (inv && !inv.pending) gate.scanned = true;
                if (inv) report(inv.pending ? 'scan_pending' : 'fingerprints', inv.flags);
                else unread(resp);
                if (!live()) return; // a subscriber disconnected

                // 3. The boot scan has run and only the fingerprint sweep is left. The
                //    firmware pauses that sweep for as long as a display runs (a
                //    reconnect in the middle of a display), so FP_IN_PROGRESS can stay
                //    set without end: ask whether a display is running, and if so do not
                //    wait for the sweep. One reply that decodes settles the question for
                //    this run; any other reply is asked again at the next such poll.
                if (askHealth && inv && !inv.pending && inv.sweeping) {
                    if (pastLimit()) return limit();
                    const h = await ask(W.encodeGetHealth(), false);
                    if (!h) return;
                    let health = null;
                    try {
                        health = h.failed ? null : W.decodeHealth(h);
                    } catch (_) {
                        health = null;
                    }
                    if (health) {
                        askHealth = false;
                        if (health.displayActive) {
                            return this._finishBootGate(gate, 'display_active');
                        }
                    }
                }
                await this._bootSleep(gate, Math.min(cfg.pollMs, left()));
                if (!live()) return;
            }
        }

        // The limit for "it answers, but is not ready", from the open of the port: the
        // scan's until the controller has said that its boot scan is done, then the total.
        _bootLimitMs(gate) {
            const cfg = gate.cfg;
            return gate.scanned ? cfg.maxMs : Math.min(cfg.scanMs, cfg.maxMs);
        }

        // A pause the end of the gate cuts short.
        _bootSleep(gate, ms) {
            return new Promise((resolve) => {
                gate.wake = resolve;
                gate.timer = setTimeout(() => {
                    gate.timer = null;
                    gate.wake = null;
                    resolve();
                }, ms);
            });
        }

        // The ONE way a gate run ends. Idempotent per run.
        //   'ready' | 'display_active' | 'not_needed': the session is connected from
        //       here; connect() resolves. No request of the gate is unanswered at that
        //       moment.
        //   'timeout': the controller answered up to a limit and never said ready: its
        //       boot scan was still pending at the scan limit, or its fingerprint sweep
        //       still ran at the total limit. The link is closed; connect() rejects
        //       (ARENA_NOT_READY). The session is never connected to a controller that
        //       has not started up.
        //   'no_reply': a request of the gate ran out of its time (nothing came from the
        //       controller for the silence time + grace), or it failed and the link is not
        //       connected any more, or nothing was heard for the silence time because
        //       every request failed, or the gate itself failed. The link is closed;
        //       connect() rejects.
        //   'cancelled': disconnect() was called, or the port went away (`lost`).
        //       connect() rejects.
        _finishBootGate(gate, outcome, why, lost) {
            if (this._boot !== gate || gate.ended) return;
            gate.ended = true;
            clearTimeout(gate.backstop);
            clearTimeout(gate.slowTimer);
            clearTimeout(gate.timer);
            if (gate.wake) gate.wake();
            const elapsedMs = gate.t0 === null ? 0 : Math.round(monoNow() - gate.t0);
            const secs = (elapsedMs / 1000).toFixed(1) + ' s';
            const result = { outcome, elapsedMs, waited: gate.waited };
            if (outcome === 'ready' || outcome === 'display_active' || outcome === 'not_needed') {
                if (outcome === 'display_active') {
                    this._emit(
                        'log',
                        '-- a display is running, so its paused panel firmware check is not ' +
                            'waited for (' +
                            secs +
                            ')'
                    );
                } else if (outcome === 'ready' && gate.waited) {
                    this._emit('log', '-- controller ready after ' + secs);
                } else if (outcome === 'not_needed' && gate.waited) {
                    this._emit('log', '-- controller answered after ' + secs);
                }
                this._boot = null; // connected from here
                this._connections++;
                this._bootResult = result;
                this._emit('bootwait', Object.assign({ phase: 'done' }, result));
                this._emit('state');
                gate.resolve(result);
                return;
            }
            let err;
            if (outcome === 'timeout') {
                // It answered up to the limit of its phase and never said ready (that
                // includes a GET_CONTROLLER_INFO reply that never could be read). Not a
                // controller to work with, and not one to configure: no connection.
                // `limitMs` is the limit that was hit: the scan's or the total.
                const lastStatus = BOOT_STATUS_TEXT[gate.status] || gate.status;
                result.limitMs = this._bootLimitMs(gate);
                result.lastStatus = gate.status;
                err = new Error(
                    'The controller did not report ready within ' +
                        Math.round(result.limitMs / 1000) +
                        ' s (last answer: ' +
                        lastStatus +
                        '), so the connection was closed. Power-cycle the arena and connect again.'
                );
                err.code = 'ARENA_NOT_READY';
                this._emit(
                    'log',
                    '-- the controller never reported ready (' +
                        secs +
                        ', last answer: ' +
                        lastStatus +
                        '): closing the connection'
                );
            } else if (outcome === 'wrong_controller') {
                // Not the unit an automatic reconnect was made for (`why`: the MAC it
                // reported, or null). Only GET_CONTROLLER_INFO was sent to it.
                result.mac = why || null;
                result.expectedMac = gate.expectMac;
                const found = why ? 'MAC ' + why : 'it reports no MAC';
                err = new Error(
                    'This is not the controller that was connected (' +
                        found +
                        ', expected ' +
                        gate.expectMac +
                        '), so the connection was closed.'
                );
                err.code = 'ARENA_WRONG_CONTROLLER';
                this._emit(
                    'log',
                    '-- another controller answered (' +
                        found +
                        ', expected ' +
                        gate.expectMac +
                        '): closing the connection'
                );
            } else if (outcome === 'no_reply') {
                // Before a limit only a request that failed on a link that is no longer
                // connected, or an error inside the gate, ends up here (a timeout cannot).
                // At a limit (`timedOut`): nothing came for the silence time, or a request
                // ran out at the total limit; `quietMs` is the time since the last frame
                // (since the open of the port when there was none). A gate that heard
                // nothing because its requests FAILED (a dead writer) says so.
                result.quietMs = Math.round(monoNow() - gate.heardAt);
                result.timedOut =
                    result.quietMs >= gate.cfg.silenceMs || elapsedMs >= this._bootLimitMs(gate);
                result.error = why || 'no reply';
                const quietSecs = (result.quietMs / 1000).toFixed(1) + ' s';
                const unsent =
                    !gate.heard && gate.lastFailure
                        ? ' (every request failed: ' + gate.lastFailure + ')'
                        : '';
                err = new Error(
                    (result.timedOut
                        ? 'The controller did not answer for ' +
                          Math.round(result.quietMs / 1000) +
                          ' s' +
                          unsent +
                          '.'
                        : 'The controller could not be read while it was starting up (' +
                          result.error +
                          ').') + ' Check power and USB, then connect again.'
                );
                err.code = 'ARENA_NO_REPLY';
                this._emit(
                    'log',
                    (result.timedOut
                        ? '-- no answer from the controller for ' + quietSecs + unsent
                        : '-- the startup check failed after ' + secs + ' (' + result.error + ')') +
                        ': closing the connection'
                );
            } else if (lost) {
                err = new Error('The connection was lost while the controller was starting up.');
                err.code = 'ARENA_CONNECTION_LOST';
            } else {
                err = new Error(
                    'Connecting was cancelled: disconnected while the controller was starting up.'
                );
                err.code = 'ARENA_CONNECT_CANCELLED';
            }
            result.code = err.code;
            gate.error = err;
            this._bootResult = null;
            // Close the link before the session stops being "starting", so `connected`
            // is never true in between. (A lost port is closed already.) A port that is
            // still being opened cannot be closed yet: _open closes it when it is open,
            // and the session stays "starting" until then.
            const opening = gate.t0 === null;
            let closing = Promise.resolve();
            if (!lost && !opening) {
                closing = Promise.resolve(this._link.close()).catch(() => {});
            }
            if (!opening) this._boot = null;
            this._emit('bootwait', Object.assign({ phase: 'done' }, result));
            this._emit('state');
            // connect() rejects once the port is closed: the caller may connect again.
            closing.then(() => gate.reject(err));
        }

        // disconnect() or a lost port: end a gate that is running.
        _cancelBootGate(why, lost) {
            if (this._boot) this._finishBootGate(this._boot, 'cancelled', why, !!lost);
            this._bootResult = null;
        }

        // ---- raw transport (console: raw-hex, stream frames, .pat playback) --

        /**
         * Send a request frame and await its echo-correlated response FRAME
         * (Uint8Array incl. leading length byte — feed straight to
         * ArenaWireG6.decodeResponse; do NOT slice). Queues FIFO behind any
         * in-flight send.
         * @param {Uint8Array|number[]} bytes
         * @param {object} [opts] {expectedCmd?, timeoutMs?, silent?, background?} — pass
         *        expectedCmd:0x32 for STREAM_FRAME; `silent: true` skips the bridge command
         *        log (for meta traffic such as the telemetry drain's 0xA9 requests, whose
         *        payload IS the log); `background: true` queues behind every foreground
         *        send (connect-time sweeps, prefetches — see ArenaLink "Two lanes").
         * @returns {Promise<Uint8Array>}
         */
        send(bytes, opts) {
            this._assertOutputAllowed('send');
            if (this._opening) return Promise.reject(this._startingError('send'));
            // Counted when queued, so a caller can tell that someone else changed the display
            // while its own request was out (see displayCommandCount).
            // `display: true` marks a request the wire module cannot classify (raw bytes).
            if (
                (opts && opts.display) ||
                (this.displayTracking && this._wire.isDisplayCommand(bytes))
            ) {
                this._displayCommands++;
            }
            if (this._isStopFrame(bytes)) this._stops++;
            const p = this._link.send(bytes, opts);
            if (opts && opts.silent) return p;
            // Bridge-as-single-logger (default-on): when logging is active, post every
            // arena command to the bridge's unified JSONL — timestamped on the browser
            // side (t) and again by the bridge on receipt (rx_ms), so arena events and
            // FicTrac frames share one clock. Attaches to a branch of the promise so
            // the caller still sees the original resolution/rejection.
            if (this._bridge && this._bridge.logging) {
                const t = typeof Date !== 'undefined' ? Date.now() : 0;
                const p0 = monoNow();
                p.then(
                    (resp) => this._logCommand(bytes, t, p0, resp, null),
                    (err) => this._logCommand(bytes, t, p0, null, err)
                );
            }
            return p;
        }

        /** The FicTrac bridge client (or null if the module isn't loaded). */
        get bridge() {
            return this._bridge;
        }

        // First few bytes of a command frame as hex (for the command log).
        _head(bytes) {
            if (!bytes || !bytes.length) return '';
            const n = Math.min(8, bytes.length);
            const parts = [];
            for (let i = 0; i < n; i++) parts.push(bytes[i].toString(16).padStart(2, '0'));
            return parts.join(' ') + (bytes.length > n ? ' …' : '');
        }

        // Append one arena_command entry to the bridge log (decodes the reply if any).
        // `dt` is the HOST-OBSERVED round trip: from the moment this send was
        // queued (it may wait behind an in-flight command) to the reply/timeout,
        // on the monotonic clock — not the controller's service time.
        _logCommand(bytes, t, p0, resp, err) {
            let status = null;
            let echo = null;
            let ok = null;
            try {
                const d = resp && resp.length ? this._wire.decodeResponse(resp) : null;
                if (d) {
                    status = d.status;
                    echo = d.echoCmd;
                    ok = d.ok;
                }
            } catch (_) {
                /* undecodable reply — log the request anyway */
            }
            this._bridge.log({
                event: 'arena_command',
                t,
                dt: Math.round(monoNow() - p0),
                len: bytes ? bytes.length : 0,
                head: this._head(bytes),
                status,
                echo,
                ok,
                error: err ? err.message || String(err) : null
            });
        }

        /**
         * Bulk-read variant: send a request, then stream response chunks until
         * the controller signals EOF. See ArenaLink.sendBulkRead for details.
         * @param {Uint8Array|number[]} bytes
         * @param {object} [opts] {timeoutMs?, idleTimeoutMs?, background?}
         * @returns {Promise<Uint8Array>}
         */
        sendBulkRead(bytes, opts) {
            this._assertOutputAllowed('bulk-read');
            if (this._opening) return Promise.reject(this._startingError('bulk-read'));
            return this._link.sendBulkRead(bytes, opts);
        }

        /**
         * Read a whole pattern file from the controller's SD card.
         *
         * With the firmware feature 'pattern_block_read' the file is read block by block
         * (GET_PATTERN_BLOCK, at most 184 bytes per reply, one request at a time). Chrome's
         * serial layer on macOS holds about 1 KB of input and drops what does not fit, so
         * the GET_PATTERN_FILE stream loses bytes there, and a lost byte next to 0xFF reads
         * as "Break received". No reply of a block read is larger than that queue, and with
         * `background: true` every other request goes ahead between two blocks.
         * Every reply names its index, its offset and the card's pattern-list generation: a
         * reply for another index or offset, or a generation or file size that changes between two blocks
         * (another request deleted, renamed or rewrote a file meanwhile), stops the read
         * with an error. It is never patched together from two files.
         * Without the feature (`blocks` false) this is the old stream (sendBulkRead).
         * @param {number} index 1-based pattern index
         * A block must hold exactly the bytes that were asked for and that the file has left;
         * a file size over PATTERN_FILE_MAX_BYTES is refused before anything is allocated.
         * @param {object} [opts] {blocks? (the controller has 'pattern_block_read'),
         *   timeoutMs? (whole file; with `blocks`, checked before and after every block),
         *   timeoutPerMiBMs? (with `blocks`: added to timeoutMs per MiB of the file, once its
         *   size is known), onProgress? (with `blocks`: (bytesRead, fileSize) after every
         *   block), background?}
         * @returns {Promise<Uint8Array>}
         */
        async readPatternFile(index, opts) {
            const o = opts || {};
            const W = this._wire;
            const lane = { background: !!o.background, silent: true, quiet: true };
            // `blocks` given: the caller knows the feature list from its connect. Left out:
            // usesBlockReads() asks the controller once per connection. The block opcode
            // itself is never sent as a probe: an old firmware shows an error pattern on
            // the arena for a command it does not know.
            const blocks = o.blocks === undefined ? await this.usesBlockReads(lane) : !!o.blocks;
            if (!blocks) return this.sendBulkRead(W.encodeGetPatternFile(index), o);
            const t0 = Date.now();
            const file = await this._readFileBlocks(index, {
                what: 'pattern read',
                lane,
                conn: this._connections,
                overtime: (got, size) => {
                    if (!o.timeoutMs) return;
                    const extra = size === null ? 0 : (size / 1048576) * (o.timeoutPerMiBMs || 0);
                    if (Date.now() - t0 > o.timeoutMs + extra) {
                        throw new Error(
                            'pattern read timed out after ' + got + '/' + size + ' bytes'
                        );
                    }
                },
                onBlock: o.onProgress ? (n, got, size) => o.onProgress(got, size) : null
            });
            return file.bytes;
        }

        /**
         * Are files read in blocks on this connection? Yes when this host loses bytes in a
         * raw stream (hostLosesStreamBytes: Chrome on macOS) and the controller reports
         * 'pattern_block_read' (which covers the manifest indexes too). The controller is
         * asked once per connection (0xC2); a reply that cannot be read is an error, not a
         * "no" (the stream would lose bytes here), and the next call asks again.
         * @param {object} [lane] {background?} for that one request
         * @returns {Promise<boolean>}
         */
        async usesBlockReads(lane) {
            if (!hostLosesStreamBytes(this._blockReadsForced)) return false;
            const conn = this._connections;
            const known = this._blockReads;
            if (known && known.conn === conn) return known.value; // a boolean, or the request under way
            const W = this._wire;
            const asked = (async () => {
                // The same reader as the boot gate. A reply that is cut or cannot be read
                // is not "old firmware": falling back to the stream would lose bytes on
                // this host, so it is an error and the next call asks again.
                const boot = readBootReply(
                    W,
                    'info',
                    await this.send(W.encodeGetControllerInfo(), {
                        background: !!(lane && lane.background),
                        silent: true,
                        quiet: true
                    })
                );
                if (this._connections !== conn)
                    throw new Error('feature list not read: the connection changed');
                if (!boot) throw new Error('the controller feature list could not be read');
                return (boot.info.features || []).includes('pattern_block_read');
            })();
            // Calls that arrive while the request is under way share it.
            const mine = { conn, value: asked };
            this._blockReads = mine;
            try {
                const value = await asked;
                if (this._blockReads === mine) mine.value = value;
                return value;
            } catch (e) {
                if (this._blockReads === mine) this._blockReads = null;
                throw e;
            }
        }

        /**
         * One file by blocks (GET_PATTERN_BLOCK): a pattern (1-based index) or a manifest
         * file (Wire.SD_ROOT_FILES). Stops with an error on a connection change, a reply for
         * another index or offset, a file size or generation that differs from the first
         * block (or from `c.size` / `c.generation` when the caller already knows them), a
         * block that is not exactly the bytes asked for, or a file over the size limit.
         * @param {number} index
         * @param {object} c {what (start of every error text), lane, conn, overtime(got, size)
         *   (throws when the time is up), onBlock?(n, got, size), size?, generation?}
         * @returns {Promise<{bytes: Uint8Array, generation: number}>}
         */
        async _readFileBlocks(index, c) {
            const W = this._wire;
            let size = c.size === undefined ? null : c.size;
            let generation = c.generation === undefined ? null : c.generation;
            let buf = size === null ? null : new Uint8Array(size);
            let got = 0;
            let first = true;
            while (first || got < size) {
                if (this._connections !== c.conn)
                    throw new Error(c.what + ' stopped: the connection changed');
                c.overtime(got, size);
                const b = W.decodePatternBlock(
                    await this.send(
                        W.encodeGetPatternBlock(index, got, W.PATTERN_BLOCK_MAX),
                        c.lane
                    )
                );
                // Again after the reply: the request may have waited in the queue.
                if (this._connections !== c.conn)
                    throw new Error(c.what + ' stopped: the connection changed');
                if (!b) throw new Error(c.what + ' failed at byte ' + got + ': no block reply');
                if (!b.ok) {
                    throw new Error(
                        c.what +
                            ' failed at byte ' +
                            got +
                            ': ' +
                            (b.message || 'status ' + b.status)
                    );
                }
                if (b.index !== index || b.offset !== got) {
                    throw new Error(
                        c.what +
                            ' failed at byte ' +
                            got +
                            ': the reply is for pattern ' +
                            b.index +
                            ', byte ' +
                            b.offset
                    );
                }
                if (size === null) {
                    if (b.fileSize > PATTERN_FILE_MAX_BYTES) {
                        throw new Error(
                            c.what +
                                ' refused: the controller reports a file of ' +
                                b.fileSize +
                                ' bytes'
                        );
                    }
                    size = b.fileSize;
                    buf = new Uint8Array(size);
                } else if (b.fileSize !== size) {
                    throw new Error(
                        c.what + ' stopped: the files on the card changed while it was being read'
                    );
                }
                if (generation === null) generation = b.generation;
                else if (b.generation !== generation) {
                    throw new Error(
                        c.what + ' stopped: the files on the card changed while it was being read'
                    );
                }
                first = false;
                c.overtime(got, size); // with the size known: the request may have waited in the queue
                // Exactly the bytes asked for, or what the file has left: fewer would never
                // end, more is not this file.
                const want = Math.min(W.PATTERN_BLOCK_MAX, size - got);
                if (b.data.length !== want) {
                    throw new Error(
                        c.what +
                            ' stopped at ' +
                            got +
                            '/' +
                            size +
                            ' bytes: a block of ' +
                            b.data.length +
                            ' bytes, expected ' +
                            want
                    );
                }
                buf.set(b.data, got);
                got += want;
                if (c.onBlock) c.onBlock(want, got, size);
            }
            return { bytes: buf, generation };
        }

        /**
         * The whole SD card as one ZIP: both manifest files, then every pattern.
         *
         * With block reads (see usesBlockReads) every file is read by blocks and the ZIP is
         * built here (Wire.buildSdArchiveZip): byte for byte the archive that
         * GET_SD_ARCHIVE streams, so its content hash is the same on every host. The raw
         * 0x8A stream loses bytes in Chrome on macOS like the 0x84 stream does. All replies
         * must carry one pattern-list generation: a file that is added, deleted, renamed or
         * rewritten during the read stops it with an error. The display must be stopped
         * (the controller refuses block reads while it runs).
         * Without block reads this is the old stream (sendBulkRead).
         * @param {object} [opts] {blocks? (default: usesBlockReads()), timeoutMs? (whole
         *   archive), timeoutPerMiBMs? (with blocks: added per MiB once the sizes are known),
         *   onProgress? (with blocks: (bytesRead, bytesTotal, fileName) after every block),
         *   background?}
         * @returns {Promise<Uint8Array>}
         */
        async readSdArchive(opts) {
            const o = opts || {};
            const W = this._wire;
            const lane = { background: !!o.background, silent: true, quiet: true };
            const blocks = o.blocks === undefined ? await this.usesBlockReads(lane) : !!o.blocks;
            if (!blocks) return this.sendBulkRead(W.encodeGetSdArchive(), o);
            const what = 'archive read';
            // One at a time: two would interleave thousands of requests and hold the card twice.
            if (this._archiveBusy) throw new Error(what + ' refused: another one is running');
            this._archiveBusy = true;
            try {
                return await this._readSdArchiveBlocks(o, lane, what);
            } finally {
                this._archiveBusy = false;
            }
        }

        /** readSdArchive() with block reads: see there. */
        async _readSdArchiveBlocks(o, lane, what) {
            const W = this._wire;
            const conn = this._connections;
            const t0 = Date.now();
            let total = null;
            let done = 0;
            const live = () => {
                if (this._connections !== conn)
                    throw new Error(what + ' stopped: the connection changed');
            };
            const overtime = () => {
                if (!o.timeoutMs) return;
                const extra = total === null ? 0 : (total / 1048576) * (o.timeoutPerMiBMs || 0);
                if (Date.now() - t0 > o.timeoutMs + extra) {
                    throw new Error(what + ' timed out after ' + done + '/' + total + ' bytes');
                }
            };
            const ask = async (bytes) => {
                live();
                overtime();
                const r = await this.send(bytes, lane);
                live();
                return r;
            };
            let generation = null;
            // Size and generation of one file, without its bytes (a block request for none).
            const head = async (index, label, optional) => {
                const b = W.decodePatternBlock(await ask(W.encodeGetPatternBlock(index, 0, 0)));
                if (!b) throw new Error(what + ' failed at ' + label + ': no block reply');
                if (!b.ok) {
                    if (optional && b.status === W.SD_FILE_NOT_FOUND_STATUS) return null;
                    throw new Error(
                        what + ' failed at ' + label + ': ' + (b.message || 'status ' + b.status)
                    );
                }
                if (b.index !== index || b.offset !== 0)
                    throw new Error(
                        what + ' failed at ' + label + ': the reply is for another request'
                    );
                if (generation === null) generation = b.generation;
                else if (b.generation !== generation) {
                    throw new Error(
                        what + ' stopped: the files on the card changed while it was being read'
                    );
                }
                if (b.fileSize > PATTERN_FILE_MAX_BYTES)
                    throw new Error(
                        what + ' refused: ' + label + ' is reported as ' + b.fileSize + ' bytes'
                    );
                return b.fileSize;
            };

            // Which files, and how large. Every reply that carries the generation must carry
            // the same one, and what carries none is read between two that do: each name
            // after the head of its own file, and the file count once more after the last
            // head (blocks follow). So a file that is added, deleted or renamed anywhere
            // from the first request on stops the read, also before the first block.
            const readCount = async () => {
                const n = W.decodeFileCount(await ask(W.encodeGetFileCount()));
                if (n === null) throw new Error(what + ' failed: no file count');
                if (n > SD_PATTERN_MAX_COUNT)
                    throw new Error(what + ' refused: the controller reports ' + n + ' patterns');
                return n;
            };
            const count = await readCount();
            const files = [];
            for (const rf of W.SD_ROOT_FILES) {
                const size = await head(rf.index, rf.name, true);
                if (size !== null) files.push({ index: rf.index, name: rf.name, size });
            }
            const seen = new Set();
            for (let i = 1; i <= count; i++) {
                const size = await head(i, 'pattern ' + i, false);
                const name = W.decodePatternFilename(await ask(W.encodeGetPatternFilename(i)));
                // A plain file name: it becomes a path in the ZIP.
                if (!name || /[\\/]/.test(name) || name === '.' || name === '..' || seen.has(name))
                    throw new Error(what + ' failed: no usable name for pattern ' + i);
                seen.add(name);
                files.push({ index: i, name: 'patterns/' + name, size });
            }
            if ((await readCount()) !== count) {
                throw new Error(
                    what + ' stopped: the files on the card changed while it was being read'
                );
            }
            let sum = 0;
            for (const f of files) sum += f.size;
            if (sum > SD_ARCHIVE_MAX_BYTES)
                throw new Error(what + ' refused: the card holds ' + sum + ' bytes of files');
            total = sum;
            overtime();
            for (const f of files) {
                const file = await this._readFileBlocks(f.index, {
                    what,
                    lane,
                    conn,
                    overtime,
                    size: f.size,
                    generation,
                    onBlock: (n) => {
                        done += n;
                        if (o.onProgress) o.onProgress(done, total, f.name);
                    }
                });
                f.bytes = file.bytes;
            }
            return W.buildSdArchiveZip(files.map((f) => ({ name: f.name, bytes: f.bytes })));
        }

        /** Convenience accessor for the wire encoder set (callers may also use window.ArenaWireG6). */
        get wire() {
            return this._wire;
        }

        /**
         * How many display-changing requests (Wire.isDisplayCommand) have been queued through
         * send() on this page, from any sender. A multi-step Console operation notes the
         * count and, before a follow-up STOP of its own, checks that only its own requests
         * moved it; otherwise the STOP would cancel someone else's display.
         */
        get displayCommandCount() {
            return this._displayCommands;
        }

        /**
         * The number of this page's connections so far: one more each time connect() /
         * reconnect() brings a connection up (with the boot gate on: when the gate ends
         * ready). A caller that notes it and finds another value later is not on the
         * connection it started on.
         */
        get connectionCount() {
            return this._connections;
        }

        /**
         * How many STOP_DISPLAY and ALL_OFF requests have been queued through send() on this
         * page, whoever asked (the STOP button, the runner, the Console). A caller that
         * prepares a display request across an await notes it: another value afterwards
         * means that somebody stopped the display meanwhile, and the request is stale.
         */
        get stopCount() {
            return this._stops;
        }

        // Exactly the STOP_DISPLAY or the ALL_OFF frame ([01, opcode]).
        _isStopFrame(bytes) {
            const OP = this._wire && this._wire.OPCODES;
            return !!(
                OP &&
                bytes &&
                bytes.length === 2 &&
                bytes[0] === 1 &&
                (bytes[1] === OP.STOP_DISPLAY || bytes[1] === OP.ALL_OFF)
            );
        }

        /** False with a cached wire module that cannot classify requests: the count means nothing. */
        get displayTracking() {
            return !!this._wire && typeof this._wire.isDisplayCommand === 'function';
        }

        // ---- run mechanism (designer: single-trial + whole-sequence + STOP) --

        /** True while a single-trial or sequence run is active. */
        get running() {
            return this._runner.active;
        }

        /** Name of the condition currently running (or null). */
        get runConditionName() {
            return this._runner.conditionName;
        }

        /**
         * Run a SINGLE trial (LAB-94 dry-run): sends only trialParams, arms an
         * optional host-timed auto-stop. Pre-empts any active run first.
         * @param {object} a
         * @param {object} a.params              encodeTrialParams arg {mode,patternId,frameRate,initPos,gain,duration,duty}
         * @param {number} [a.durationSec]        >0 arms a host-side auto-stop
         * @param {string} [a.conditionName]
         * @param {Function} [a.onStatus]         per-call status sink (also broadcast as 'runstatus')
         * @returns {Promise<object|null>} decoded trialParams response
         */
        async runTrial(a) {
            this._assertOutputAllowed('run a trial');
            if (this._opening) throw this._startingError('run a trial');
            const args = a || {};
            if (this._runner.active) await this._runner.stop();
            return this._runner.start({
                params: args.params,
                durationSec: args.durationSec,
                conditionName: args.conditionName,
                onStatus: (s) => this._onRunStatus(s, args.onStatus)
            });
        }

        /**
         * Run a WHOLE flattened sequence (LAB-97). Pre-empts any active run.
         * @param {object} a
         * @param {Array}  a.steps               flattenStructure(experiment,...).steps
         * @param {Map}    a.conditionsByName     name -> condition
         * @param {Function} [a.resolvePatternId] trialParamsCmd -> 1-based SD index | null
         * @param {Function} [a.resolveCondition] optional async trial-boundary resolver;
         *        forwarded verbatim to ArenaRunner.runSequence
         * @param {Function} [a.onProgress]       per-call progress sink (also broadcast as 'runstatus')
         * @param {boolean}  [a.bridgeRequired]   the run's record lives on the bridge (recorded runs):
         *        a bridge loss stops it even with no FicTrac step (see ArenaRunner.onBridgeLost)
         * @param {Function} [a.timing]           host-timing fn (default runner's hostSideTrialEnd — FW#4 swap point)
         * @param {Function} [a.sleep]            sleep(ms) (default runner's abort-aware sleep; tests inject instant)
         * @returns {Promise<{completed,aborted,steps,errors,skipped}>}
         */
        async runSequence(a) {
            this._assertOutputAllowed('run a sequence');
            if (this._opening) throw this._startingError('run a sequence');
            const args = a || {};
            if (this._runner.active) await this._runner.stop();
            return this._runner.runSequence({
                steps: args.steps,
                conditionsByName: args.conditionsByName,
                resolvePatternId: args.resolvePatternId,
                resolvePatternFrames: args.resolvePatternFrames,
                resolveCondition: args.resolveCondition,
                fictracPluginNames: args.fictracPluginNames,
                connectorPluginNames: args.connectorPluginNames, // LAB-303 device connectors (BiasPlugin → bridge)
                bridgeRequired: args.bridgeRequired, // recorded runs: losing the bridge stops the run
                timing: args.timing,
                sleep: args.sleep,
                onProgress: (s) => this._onRunStatus(s, args.onProgress)
            });
        }

        /** Best-effort, queued STOP (STOP_DISPLAY 0x30). Idempotent; safe mid-run. */
        async stop() {
            this._assertOutputAllowed('send STOP');
            const r = await this._runner.stop();
            this._emit('state');
            return r;
        }

        // Forward a runner status/progress event to the broadcast channel + per-call sink.
        // Also route the SEMANTIC event to the bridge log (default-on logger): stim
        // type + timing + all protocol commands, on the bridge clock, interleaved with
        // FicTrac frames — the analysis-grade record (no raw byte-heads).
        _onRunStatus(s, perCall) {
            if (this._bridge && this._bridge.logging) {
                this._bridge.log({ event: 'runner', ...this._sanitizeRunStatus(s) });
            }
            this._emit('runstatus', s);
            this._emit('state');
            if (perCall) perCall(s);
        }

        // Pick JSON-safe, analysis-relevant fields off a runner status event (drops
        // Error objects / response Uint8Arrays; keeps trialParams params, op/value, etc.).
        _sanitizeRunStatus(s) {
            const out = {};
            if (!s || typeof s !== 'object') return out;
            const keys = [
                'phase',
                'index',
                'total',
                'op',
                'value',
                'reason',
                'message',
                'level',
                'durationSec',
                'conditionName',
                // conditional-LED-activation provenance: the per-transition ON/OFF
                // flag + brightness, and the spec on the trial-running event, so
                // the committed run log is self-contained (was dropped → the log
                // had transition times/index but not whether the LED went on/off).
                'on',
                'ledPercent',
                'mv', // v0.86 graded zones: the commanded AO voltage per level step
                'ledActivation',
                'action' // bridge-lost: 'stopped' | 'continued'
            ];
            for (const k of keys) if (s[k] !== undefined) out[k] = s[k];
            if (s.params && typeof s.params === 'object') out.params = s.params;
            if (s.step && s.step.conditionName) out.condition = s.step.conditionName;
            // Runtime-control boundary records are already JSON-safe and carry
            // the complete YAML/session/apply provenance.  Keep them nested so
            // bridge JSONL receives the authoritative record without expanding
            // the scalar allowlist every time the proposal grows a field.
            if (s.runtimeControlApply && typeof s.runtimeControlApply === 'object') {
                out.runtimeControlApply = s.runtimeControlApply;
            }
            if (s.runtimeRecord && typeof s.runtimeRecord === 'object') {
                out.runtimeRecord = s.runtimeRecord;
            }
            if (s.response && typeof s.response === 'object') {
                out.status = s.response.status;
                out.ok = s.response.ok;
            }
            if (s.error) out.error = s.error.message || String(s.error);
            // fault context (fw #50) + the terminal summary (fault / stopAcked /
            // counts) so the committed log says WHY a run ended, not just that it did.
            if (s.detail && typeof s.detail === 'object') out.detail = s.detail;
            if (s.summary && typeof s.summary === 'object') {
                const sm = {};
                for (const k of [
                    'completed',
                    'aborted',
                    'steps',
                    'errors',
                    'skipped',
                    'fault',
                    'faultDetail',
                    'bridgeLost',
                    'stopAcked'
                ]) {
                    if (s.summary[k] !== undefined) sm[k] = s.summary[k];
                }
                out.summary = sm;
            }
            return out;
        }
    }

    // Dual-export: CommonJS (Node tests) + window global (classic <script src>).
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = ArenaSession;
    }
    if (typeof global !== 'undefined') {
        global.ArenaSession = ArenaSession;
    }
})(typeof window !== 'undefined' ? window : this);
