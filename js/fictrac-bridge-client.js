/**
 * fictrac-bridge-client.js — the shared WebSocket client for the local FicTrac
 * bridge (fictrac-bridge/bridge.py).
 *
 * Extracted verbatim-in-spirit from arena_console.html's `clBridge` so BOTH the
 * console and the v3 designer's web runner drive ONE tested code path. The client
 * is DOM-agnostic: it knows nothing about buttons or the stepper — the consumer
 * injects `applyFrame(index)` (how to push a frame to the arena) and `clampFrame`
 * / `canApply` policy, and subscribes to events for UI.
 *
 * WHAT THE BRIDGE SPEAKS (see fictrac-bridge/README.md):
 *   bridge → us:  {"type":"frame","index":<int>,"seq":<int>,"t":<ms>,
 *                  "ms":<int>,"fc":<int>,"idx":<int>,"ft":<ms|null>,
 *                  "x":<rad>,"y":<rad>,"hd":<rad>}   (behavior_v1 fields — the live
 *                    oscilloscope's raw state; index/seq/t kept for back-compat)
 *                 {"type":"log_export_result","name":..,"content":..}  (or {"error":..})
 *                 {"type":"hello_ack","bridge":..,"levels":[..],"level":..,"logging":..}
 *                    (bridge ≥ 3.0 only — an OLD bridge never answers hello)
 *                 {"type":"log_control_ack","enabled":..,"level":..,"requested":..,"file":..}
 *                    (`level` = the level the bridge will ACTUALLY write; an unknown
 *                     requested level is ignored by the bridge, so this is how a
 *                     stale bridge becomes visible instead of silently logging v1)
 *                 {"type":"remote_attach_ack","ok":..,"on":..,"error"?:..}   (rig gateway only)
 *                 {"type":"run_request","id":..,"action":"run"|"stop",…}     (remote-control
 *                    mode, LAB-357: a controller program asks this page to run a protocol)
 *   us → bridge:  {"type":"hello","client":...,"v":1}
 *                 {"type":"config","fictrac_port":..,"gain":..,"offset":..,"frames":..}
 *                 {"type":"log_control","enabled":<bool>,
 *                                       "level":"behavior_v2"|"behavior_v1"|"full"}
 *                     (opens/closes the log file; level picks the frame-row format)
 *                 {"type":"log", ...}                        (an event to append)
 *                 {"type":"log_export"}                      (close + stream back the log)
 *                 {"type":"remote_attach","on":<bool>}       (become / stop being the page
 *                    that executes remote run requests; needs hello_ack `remote: true`)
 *                 {"type":"run_status","id":..,"state":..,…} (progress + result of a remote run)
 *
 * APPLY vs LOGGING are INDEPENDENT (per the open-loop requirement):
 *   - apply   = drive the arena (stream SET_FRAME_POSITION via applyFrame). Off ⇒
 *               FicTrac is still received/logged but the arena is untouched.
 *   - logging = tell the bridge to record this session to its JSONL file.
 * The apply loop is COALESCED + SINGLE-FLIGHT: only the newest index is ever in
 * flight, so a fast feed never backs up behind USB latency.
 *
 * LOADING: classic <script src> only — window-global + CommonJS dual-export, NO
 * ES `export` (same rule as arena-session.js — dodge the catastrophic
 * ES-import-failure-under-stale-cache bug; see CLAUDE.md).
 *
 * EVENTS (subscribe with .on(event, fn) — returns an unsubscribe fn):
 *   'status'  (text:string, kind:string)   — connection status changed
 *   'disconnect' ({involuntary:bool, url})  — the WebSocket closed; involuntary = not our
 *                                            disconnect() (bridge killed / crashed / network).
 *                                            ArenaSession ends a run that depends on the
 *                                            bridge with the BRIDGE_LOST outcome (LAB-303 S1).
 *   'stats'   (stats:object)               — {recv, applied, drop, rateHz} updated
 *   'frame'   (index:int)                  — a frame index arrived (pre-apply)
 *   'sample'  (sample:object)              — behavior_v1 kinematic sample for the
 *                                            scope: {ms, fc, idx, ft, x, y, hd, t}
 *                                            (only when the bridge forwards them)
 *   'applied' (index:int)                  — a frame was applied to the arena
 *   'blocked' (reason:string)              — a frame could not be applied (canApply false)
 *   'apply'   (on:bool)                     — closed-loop apply was enabled/disabled
 *   'bias'    (bias:object|null)           — the bias waveform pushed to the bridge
 *                                            changed: {type, amplitude, frequency}
 *   'log'     (msg:string, kind:string)    — human-readable trace line
 *   'loglevel' (info:object)               — the bridge acknowledged a log level:
 *                                            {requested, level, ok, levels, enabled,
 *                                             file, source:'log_control'|'hello'}.
 *                                            ok=false ⇒ the bridge cannot write the
 *                                            requested level (too old) and `level`
 *                                            is what it logs instead.
 *   'fault'   (fault:object)               — the closed-loop apply loop latched a
 *                                            controller fault (fw #50)
 *   'lost'    (info:object)                — an OPEN bridge socket closed without
 *                                            disconnect() asking for it (bridge killed
 *                                            or crashed). Fail closed BEFORE this fires:
 *                                            apply is already OFF and every pending
 *                                            request already settled. info = {url, code,
 *                                            reason, wasClean, apply (was it on), logging,
 *                                            logFile, recv, t}. ArenaSession routes it to
 *                                            the runner (ArenaRunner.onBridgeLost).
 *   'run_request' (msg:object)             — a remote controller's run_request, relayed by the
 *                                            gateway (only while this page is attached). The
 *                                            client does NOT act on it: the Studio's remote-
 *                                            control glue decides (js/studio-remote-control.js).
 *   'remote_attach' (info:object)          — the attach state changed: {ok, on, error, auto,
 *                                            reason}. `auto` = a re-attach after a reconnect;
 *                                            a loss reports {ok:false, on:false, reason:'bridge lost'}.
 */
(function (global) {
    'use strict';

    const EVENTS = [
        'status',
        'stats',
        'frame',
        'sample',
        'applied',
        'blocked',
        'apply',
        'bias',
        'log',
        'loglevel',
        'fault',
        'lost',
        'run_request',
        'remote_attach'
    ];
    // Log levels this client knows how to request, most-preferred first. The
    // bridge advertises ITS list in hello_ack; a level missing there is one the
    // running bridge is too old for. Mirrors bridge.py LOG_LEVELS.
    const LOG_LEVELS = ['behavior_v2', 'behavior_v1', 'full'];

    class FicTracBridgeClient {
        /**
         * @param {object} [opts]
         * @param {function(number):Promise} [opts.applyFrame]  push a frame index to
         *        the arena (e.g. i => session.send(wire.encodeSetFramePosition(i))).
         *        Required to actually drive; without it apply is a no-op.
         * @param {function(number):number} [opts.clampFrame]   clamp an index into range
         * @param {function():boolean} [opts.canApply]          gate: may we apply now?
         *        (console: () => stepper.loaded && session.connected). Default: always.
         * @param {function} [opts.WebSocketImpl]  WebSocket ctor (default global WebSocket) — injectable for tests
         * @param {function():number} [opts.now]   clock (default Date.now) — injectable for tests
         */
        constructor(opts) {
            const o = opts || {};
            this._applyFrame = typeof o.applyFrame === 'function' ? o.applyFrame : null;
            // Default clamp = wrap on the frame count we last PUSHED to the bridge
            // (see _clampToFrames). Belt-and-braces: the bridge already wraps on its
            // own n_frames, but only the host knows whether that value ever arrived.
            this._clampFrame =
                typeof o.clampFrame === 'function' ? o.clampFrame : (i) => this._clampToFrames(i);
            this._canApply = typeof o.canApply === 'function' ? o.canApply : () => true;
            this._WS = o.WebSocketImpl || (typeof WebSocket !== 'undefined' ? WebSocket : null);
            this._now = typeof o.now === 'function' ? o.now : () => Date.now();

            this._handlers = {};
            EVENTS.forEach((e) => (this._handlers[e] = new Set()));

            this._ws = null;
            this._apply = false;
            this._logging = false;
            this._pending = null; // newest index awaiting send (coalesced)
            this._inFlight = false; // a drain loop is running
            this._exportPending = null; // single-in-flight log_export request
            this._recv = 0;
            this._applied = 0;
            this._rateCount = 0;
            this._rateHz = 0;
            this._rateTimer = null;
            this._lastBlockedMs = 0;
            this._biasNowDeg = null; // live bias angle from the newest frame (display only)

            // Fault detector (firmware #50 — the Mode-3 controller wedge). The
            // apply loop used to swallow every 0x70 timeout and keep spinning at
            // 2 Hz for the rest of the run, so a wedged controller produced a
            // "completed" run. Now a rolling window of apply outcomes trips a
            // latched fault once `faultThreshold` of the last `faultWindow`
            // applies failed ("≥3 of 10", not "3 consecutive": a late reply to
            // an earlier 0x70 can satisfy the next request and reset a
            // consecutive counter). On fault: apply is forced OFF (fail closed)
            // and a 'fault' event fires — ArenaSession routes it to the runner.
            this._faultThreshold = Number.isInteger(o.faultThreshold) ? o.faultThreshold : 3;
            this._faultWindow = Number.isInteger(o.faultWindow) ? o.faultWindow : 10;
            this._applyOutcomes = []; // most recent apply results, 1 = failed, 0 = ok
            this._applyFailures = 0; // total failed applies (timeouts, rejects, link errors)
            this._fault = null; // latched fault record, or null

            // Bridge config (mirrors the console inputs). Sent on connect + on change.
            // logLevel is the log format requested when logging starts
            // ('behavior_v2' default | 'behavior_v1' | 'full'); the browser ASSERTS
            // it so the runner logs deterministically regardless of how the bridge
            // process was launched. The bridge answers with the level it will
            // actually write (log_control_ack) — see ackedLogLevel.
            // `bias` is the one OBJECT-valued config key (LAB-185): the closed-loop
            // disturbance waveform {type, amplitude, frequency}. null = never set, so
            // nothing is pushed and an old bridge is unaffected.
            // `coupling` (bridge 3.3) is the dimensionless closed-loop strength; `deg_per_frame`
            // the display pitch (the pre-3.3 `gain`). `gain` is kept mirrored to deg_per_frame
            // and sent alongside so a 3.2 bridge still tracks the pitch; it ignores `coupling`
            // (see supportsCoupling — the Studio warns when it asks a 3.2 bridge for k ≠ 1).
            this._config = {
                fictrac_port: 60000,
                coupling: 1,
                deg_per_frame: 1.8,
                gain: 1.8,
                offset: 0,
                frames: null,
                bias: null,
                logLevel: LOG_LEVELS[0]
            };
            this._epochPending = false; // transient: next config push carries epoch:true
            // Epoch gate (bridge ≥ 3.4 stamps frames with `epoch`, +1 per tare). After we
            // request an epoch, frames still carrying the PREVIOUS epoch id were computed
            // before the tare — applying one flashed a stale index for one frame at
            // closed-loop start. They are counted in stats.stale and not applied.
            this._lastEpochId = null; // last `epoch` seen on a frame (null = bridge doesn't stamp)
            this._epochGate = null; // { since, at } while waiting for the post-tare epoch
            this._stale = 0;
            this._bridgeInfo = null; // from hello_ack: {version, levels, level} (null = old bridge / not yet)
            this._ackedLevel = null; // from log_control_ack while logging is enabled
            this._logFile = null; // basename of the log file the bridge opened (log_control_ack)
            this._ackWaiters = []; // waitForLogLevelAck() resolvers
            this._cmdWaiters = new Map(); // connectorCommand() id → {resolve, timer, base}
            this._cmdSeq = 0;
            this._lastLoss = null; // the most recent 'lost' info (null = never lost)
            // Remote-control mode (LAB-357). `_remoteWanted` survives a reconnect (the client
            // re-attaches on the next hello_ack); `_remoteAttached` is the gateway's last word.
            this._remoteWanted = false;
            this._remoteAttached = false;
            this._attachWaiter = null; // single in-flight remote_attach {resolve, timer, on, auto}
        }

        // ---- events ----------------------------------------------------------
        on(event, fn) {
            if (!this._handlers[event])
                throw new Error('FicTracBridgeClient: unknown event "' + event + '"');
            this._handlers[event].add(fn);
            return () => this.off(event, fn);
        }
        off(event, fn) {
            if (this._handlers[event]) this._handlers[event].delete(fn);
        }
        _emit(event, ...args) {
            const set = this._handlers[event];
            if (!set) return;
            for (const fn of Array.from(set)) {
                try {
                    fn(...args);
                } catch (_) {
                    /* a subscriber must not break the client or siblings */
                }
            }
        }

        // ---- state -----------------------------------------------------------
        get connected() {
            return !!(this._ws && this._ws.readyState === 1 /* OPEN */);
        }
        /**
         * True while a frame index is coalesced and ABOUT TO BE SENT — apply is on,
         * the consumer permits it, and the drain loop has not picked it up yet —
         * i.e. the next thing this client will put on the serial link is a
         * SET_FRAME_POSITION. The runner's LED activator checks this before
         * queueing an AO write so a level change never lands ahead of a frame
         * (keeps the per-frame `req_age_us` budget intact). While apply is off,
         * handleFrame still records the newest index (stats / scope path) but
         * nothing will drain it, so that stale index does NOT count here.
         */
        get hasPending() {
            if (this._pending == null || !this._apply || !this._applyFrame) return false;
            return typeof this._canApply !== 'function' || !!this._canApply();
        }
        get apply() {
            return this._apply;
        }
        get logging() {
            return this._logging;
        }
        get config() {
            return Object.assign({}, this._config);
        }
        get stats() {
            return {
                recv: this._recv,
                applied: this._applied,
                stale: this._stale, // pre-tare frames withheld at an epoch start
                drop: Math.max(0, this._recv - this._applied),
                rateHz: this._rateHz,
                applyFailures: this._applyFailures,
                fault: this._fault
            };
        }

        /** The latched fault record ({kind, failures, window, …}) or null. */
        get fault() {
            return this._fault;
        }

        /** Clear the fault latch + outcome window (a new run / apply session starts clean). */
        resetFaultWindow() {
            this._applyOutcomes = [];
            this._fault = null;
        }

        // Record one apply outcome; trip the fault latch when the window fills
        // with failures. Fail closed: apply goes OFF before anyone is told.
        _recordApply(failed, err, index) {
            const w = this._applyOutcomes;
            w.push(failed ? 1 : 0);
            if (w.length > this._faultWindow) w.shift();
            if (!failed) return;
            this._applyFailures++;
            if (this._fault) return;
            const n = w.reduce((a, b) => a + b, 0);
            if (n < this._faultThreshold) return;
            this._fault = {
                kind: 'controller_unresponsive',
                failures: n,
                window: w.length,
                threshold: this._faultThreshold,
                lastIndex: index,
                lastError: err ? err.message || String(err) : null,
                t: this._now()
            };
            if (this._apply) {
                this._apply = false;
                this._emit('apply', false);
            }
            this._emit('fault', this._fault);
        }

        // ---- connection ------------------------------------------------------
        /**
         * Open the bridge WebSocket. Idempotent: if already open, does nothing.
         * @param {string} [url]  ws:// URL; remembered so a later connect() reconnects.
         */
        connect(url) {
            if (url) this._url = url;
            if (this.connected) return;
            if (!this._url) {
                this._emit('log', 'bridge: no URL to connect to', 'err');
                return;
            }
            if (!this._WS) {
                this._emit('log', 'bridge: WebSocket unavailable in this environment', 'err');
                return;
            }
            let ws;
            try {
                ws = new this._WS(this._url);
            } catch (e) {
                this._emit('log', 'bridge: bad URL — ' + (e && (e.message || e)), 'err');
                return;
            }
            // Superseding a socket that is still closing: its waiters can never be answered
            // by the new one, and its late onclose is ignored as stale (below).
            if (this._ws) this._failPending('bridge reconnecting');
            this._ws = ws;
            this._recv = 0;
            this._applied = 0;
            this._pending = null;
            let opened = false; // a socket that never opened was a failed connect, not a loss
            this._emit('status', 'connecting…', 'dim');
            ws.onopen = () => {
                opened = true;
                this._emit('status', 'connected', 'accent');
                this._emit('log', 'bridge: connected to ' + this._url, 'info');
                this._send({ type: 'hello', client: 'webDisplayTools', v: 1 });
                this.sendConfig();
                if (this._logging)
                    this._send({
                        type: 'log_control',
                        enabled: true,
                        level: this._config.logLevel
                    });
                this._startRateTimer();
                this._emit('stats', this.stats);
            };
            ws.onmessage = (ev) => {
                let msg;
                try {
                    msg = JSON.parse(ev.data);
                } catch (_) {
                    return; // ignore non-JSON
                }
                if (msg && msg.type === 'frame') this.handleFrame(msg.index, msg);
                else if (msg && msg.type === 'log_export_result') this._handleExportResult(msg);
                else if (msg && msg.type === 'hello_ack') this._handleHelloAck(msg);
                else if (msg && msg.type === 'log_control_ack') this._handleLogControlAck(msg);
                else if (msg && msg.type === 'connector_reply') this._handleConnectorReply(msg);
                else if (msg && msg.type === 'remote_attach_ack') this._handleRemoteAttachAck(msg);
                else if (msg && msg.type === 'run_request') this._emit('run_request', msg);
            };
            ws.onerror = () => this._emit('status', 'error', 'err');
            ws.onclose = (ev) => {
                // A superseded socket closing after a reconnect must not tear down the
                // new one's state.
                if (this._ws !== ws && this._ws !== null) return;
                // disconnect() clears _ws BEFORE closing, so a close that finds this
                // socket still current was not asked for: the bridge went away.
                const lost = opened && this._ws === ws;
                const wasApply = this._apply;
                this._stopRateTimer();
                this._ws = null;
                if (lost) {
                    // Fail closed first: nothing may keep "driving" from a dead feed.
                    this._pending = null;
                    if (this._apply) {
                        this._apply = false;
                        this._emit('apply', false);
                    }
                }
                const logFile = this._logFile;
                this._bridgeInfo = null;
                this._ackedLevel = null;
                this._logFile = null;
                // The gateway forgets an executor whose socket closed: this page is no longer
                // attached, whatever it wants (a reconnect re-attaches — _handleHelloAck).
                const wasAttached = this._remoteAttached;
                this._remoteAttached = false;
                this._failPending(lost ? 'bridge lost' : 'bridge disconnected');
                if (wasAttached)
                    this._emit('remote_attach', {
                        ok: false,
                        on: false,
                        error: null,
                        auto: false,
                        reason: lost ? 'bridge lost' : 'bridge disconnected'
                    });
                this._emit('status', lost ? 'disconnected (bridge lost)' : 'disconnected', 'dim');
                this._emit('stats', this.stats);
                if (lost) {
                    this._lastLoss = {
                        url: this._url || null,
                        code: ev && Number.isFinite(ev.code) ? ev.code : null,
                        reason: (ev && ev.reason) || '',
                        wasClean: !!(ev && ev.wasClean),
                        apply: wasApply,
                        logging: this._logging,
                        logFile,
                        recv: this._recv,
                        t: this._now()
                    };
                    this._emit(
                        'log',
                        'bridge lost (' +
                            (this._lastLoss.code != null
                                ? 'code ' + this._lastLoss.code
                                : 'socket closed') +
                            (wasApply ? ', closed loop was running' : '') +
                            ')',
                        'err'
                    );
                    this._emit('lost', Object.assign({}, this._lastLoss));
                }
            };
        }

        /** Close the bridge WebSocket (idempotent). A close asked for here is never 'lost'. */
        disconnect() {
            const ws = this._ws;
            this._ws = null; // first: onclose may run synchronously, and must see a requested close
            // A requested close kills every request still waiting on this socket (export,
            // level ack): settle them NOW. Its onclose may arrive late or, after a reconnect,
            // be ignored as stale — so it must not be the only place they settle.
            if (ws) this._failPending('bridge disconnected');
            if (ws) {
                try {
                    ws.close();
                } catch (_) {
                    /* closing socket can throw — ignore */
                }
            }
            this._stopRateTimer();
        }

        /** The most recent unexpected loss ('lost' info), or null if the bridge never dropped. */
        get lastLoss() {
            return this._lastLoss ? Object.assign({}, this._lastLoss) : null;
        }

        // Settle every request still waiting on the bridge, NOW — a dead socket will
        // never answer, and a caller must not sit out its timeout (log export 15 s).
        // The one place a new request/reply pair registers its fail-fast path.
        _failPending(reason) {
            this._settleAckWaiters(null);
            // connector_command waiters (LAB-303 connectors): the device may have acted — 'unknown'.
            this._settleCmdWaiters(reason);
            // remote_attach waiter (LAB-357): not attached — a dead socket never acks.
            this._settleAttach({ ok: false, on: false, error: reason });
            this._settleExport(
                'reject',
                new Error(
                    reason === 'bridge lost'
                        ? 'bridge lost — the connection dropped during log export'
                        : 'bridge disconnected during log export'
                )
            );
        }

        // ---- config / logging ------------------------------------------------
        /**
         * Merge config (any subset of fictrac_port/gain/offset/frames/bias) and push if
         * connected. `bias` is an OBJECT ({type, amplitude, frequency}) — the scalar keys
         * are pushed only when finite, so it needs its own branch or it would be dropped.
         */
        setConfig(partial) {
            if (partial && typeof partial === 'object') {
                for (const k of ['fictrac_port', 'coupling', 'offset', 'frames']) {
                    if (partial[k] !== undefined && partial[k] !== null)
                        this._config[k] = partial[k];
                }
                // deg_per_frame and its pre-3.3 alias `gain` are ONE value (the pitch).
                const pitch =
                    partial.deg_per_frame !== undefined && partial.deg_per_frame !== null
                        ? partial.deg_per_frame
                        : partial.gain !== undefined && partial.gain !== null
                          ? partial.gain
                          : undefined;
                if (pitch !== undefined) {
                    this._config.deg_per_frame = pitch;
                    this._config.gain = pitch;
                }
                if (partial.epoch) {
                    this._epochPending = true;
                    // Arm the epoch gate: frames still stamped with the current epoch id
                    // predate the tare we are about to request. Only when the bridge
                    // stamps epochs (an old bridge never sets _lastEpochId → no gate).
                    if (this._lastEpochId != null)
                        this._epochGate = { since: this._lastEpochId, at: this._now() };
                }
                // Per-trial start position: a ONE-SHOT that rides on this push only and is
                // never stored, so a later plain sendConfig() cannot re-open a running
                // epoch on that frame. The bridge turns it into offset = start_frame × pitch.
                if (Number.isInteger(partial.start_frame) && partial.start_frame >= 0)
                    this._startFrameOnce = partial.start_frame;
                if (partial.bias !== undefined) this.setBias(partial.bias, true);
                if (
                    partial.coupling !== undefined &&
                    Number(partial.coupling) !== 1 &&
                    this.supportsCoupling() === false
                ) {
                    this._emit(
                        'log',
                        'bridge ' +
                            (this._bridgeInfo && this._bridgeInfo.version) +
                            ' predates coupling (needs 3.3+): it will run the closed loop at 1:1, ignoring coupling ' +
                            partial.coupling,
                        'warn'
                    );
                }
            }
            this.sendConfig();
        }
        /** Dimensionless closed-loop coupling last pushed (1 = 1:1). */
        get coupling() {
            return this._config.coupling;
        }
        /** Display pitch (deg per frame index) last pushed. */
        get degPerFrame() {
            return this._config.deg_per_frame;
        }
        /**
         * Does the connected bridge implement `coupling` (≥ 3.3)? true/false from the
         * hello_ack version string; null when unknown (no hello_ack yet / pre-3.0 bridge).
         */
        supportsCoupling() {
            return this._bridgeAtLeast(3, 3);
        }
        /**
         * Does the connected bridge honour `start_frame` (≥ 3.4)? An older one ignores it
         * and opens every closed-loop epoch on frame 0. Same true/false/null contract.
         */
        supportsStartFrame() {
            return this._bridgeAtLeast(3, 4);
        }
        _bridgeAtLeast(wantMajor, wantMinor) {
            const v = this._bridgeInfo && this._bridgeInfo.version;
            if (typeof v !== 'string') return null;
            const m = v.match(/^\s*(\d+)\.(\d+)/);
            if (!m) return null;
            const major = Number(m[1]);
            const minor = Number(m[2]);
            return major > wantMajor || (major === wantMajor && minor >= wantMinor);
        }
        /**
         * Install the closed-loop bias waveform. Emits 'bias' when it changes so a UI can
         * show what the bridge was told. Note the bridge re-zeros its bias PHASE clock on
         * every config message that carries a `bias` key — so re-pushing the same waveform
         * restarts it at phase 0, which is exactly what a new closed-loop epoch wants.
         * @param {object|null} bias  {type, amplitude, frequency}; null/'none' clears it
         * @param {boolean} [deferSend]  true when the caller will sendConfig() itself
         */
        setBias(bias, deferSend) {
            const next =
                bias && typeof bias === 'object'
                    ? {
                          type: String(bias.type || 'none'),
                          amplitude: Number(bias.amplitude) || 0,
                          frequency: Number(bias.frequency) || 0
                      }
                    : null;
            const before = JSON.stringify(this._config.bias);
            this._config.bias = next;
            if (JSON.stringify(next) !== before) this._emit('bias', next);
            if (!deferSend) this.sendConfig();
        }
        /** The bias waveform last pushed to the bridge (null when never set). */
        get bias() {
            return this._config.bias;
        }
        /** Bias angle (deg) the bridge reported on the newest frame; null when inactive
         *  (no bias running, or a pre-bias bridge that never sends the field). */
        get biasAngleDeg() {
            return this._biasNowDeg;
        }
        /** Push the current config to the bridge (no-op when disconnected). */
        sendConfig() {
            const cfg = { type: 'config' };
            const c = this._config;
            if (Number.isInteger(this._startFrameOnce)) {
                cfg.start_frame = this._startFrameOnce; // one-shot (see setConfig)
                this._startFrameOnce = null;
            }
            if (Number.isFinite(c.fictrac_port)) cfg.fictrac_port = c.fictrac_port;
            if (Number.isFinite(c.coupling)) cfg.coupling = c.coupling;
            if (Number.isFinite(c.deg_per_frame)) {
                cfg.deg_per_frame = c.deg_per_frame;
                cfg.gain = c.deg_per_frame; // pre-3.3 bridges read the pitch under this name
            }
            if (Number.isFinite(c.offset)) cfg.offset = c.offset;
            if (Number.isFinite(c.frames)) cfg.frames = c.frames;
            if (c.bias) cfg.bias = c.bias;
            if (this._epochPending) {
                cfg.epoch = true; // a new closed-loop epoch: the bridge re-tares the heading
                this._epochPending = false;
            }
            this._send(cfg);
        }

        /** Set the clamp policy (index → in-range index). Consumer-specific. */
        setClampFrame(fn) {
            if (typeof fn === 'function') this._clampFrame = fn;
        }
        /** The frame count last pushed to the bridge (null when never set). */
        get frames() {
            return this._config.frames;
        }
        /**
         * Default clamp: wrap an index onto the pattern frame count we last pushed to
         * the bridge. The bridge does its own `% n_frames`, so this only matters when
         * the two disagree — a config push that never landed, or a bridge launched
         * with a `--frames` we never overrode. In that window an unwrapped index goes
         * to SET_FRAME_POSITION as a frame the loaded pattern does not have, which the
         * firmware renders as a flickering panel map and can leave the display engine
         * wedged until a power cycle (bench, 2026-08-12). Unknown count ⇒ identity,
         * since guessing a modulus is worse than passing the bridge's own value through.
         */
        _clampToFrames(i) {
            const n = this._config.frames;
            if (!Number.isInteger(n) || n <= 0) return i;
            return ((i % n) + n) % n;
        }
        /** Set the apply gate (may we drive the arena right now?). Consumer-specific. */
        setCanApply(fn) {
            if (typeof fn === 'function') this._canApply = fn;
        }
        /** Set how a frame index reaches the arena. Consumer-specific. */
        setApplyFrame(fn) {
            if (typeof fn === 'function') this._applyFrame = fn;
        }

        /**
         * Enable/disable driving the arena from FicTrac frames (Mode-3 streaming).
         * Enabling does NOT flush a stale pending index (matches the console) — the
         * next incoming frame drives, so we never apply a heading from before activation.
         */
        setApply(on) {
            const next = !!on;
            const changed = next !== this._apply;
            if (changed && next) this.resetFaultWindow(); // a fresh apply session starts clean
            this._apply = next;
            if (changed) this._emit('apply', this._apply);
        }

        /**
         * Select the log level for the NEXT log the bridge opens: 'behavior_v2'
         * (compact arena echoes, the default), 'behavior_v1' (the pre-2026-09
         * format) or 'full' (25-column FicTrac record). Takes effect at the next
         * setLogging(true) / reconnect (the bridge applies it when it opens a fresh
         * file). Unknown values are ignored.
         */
        setLogLevel(level) {
            if (LOG_LEVELS.includes(level)) this._config.logLevel = level;
        }
        /** The level this client will request (not necessarily what the bridge writes). */
        get logLevel() {
            return this._config.logLevel;
        }
        /**
         * The level the bridge acknowledged for the CURRENT log file (log_control_ack
         * with enabled=true), or null: not yet acked, logging off, or an old bridge
         * that never acks (then it writes behavior_v1 / whatever --log-frames said).
         */
        get ackedLogLevel() {
            return this._ackedLevel;
        }
        /**
         * Basename of the log file the bridge opened for the current logging session
         * (log_control_ack `file`), or null: not acked yet, logging off, disconnected,
         * or a bridge too old to name it. A run stashes it so a later push can check
         * that log_export serves THIS run's file, not one a restarted bridge opened.
         */
        get logFile() {
            return this._logFile;
        }
        /** hello_ack facts {version, levels, level} — null until a ≥3.0 bridge answers. */
        get bridgeInfo() {
            return this._bridgeInfo;
        }
        /**
         * Can the connected bridge write `level`? true/false from hello_ack; null when
         * unknown (no hello_ack yet — including every pre-3.0 bridge).
         */
        bridgeSupportsLevel(level) {
            const lv = level || this._config.logLevel;
            if (!this._bridgeInfo || !Array.isArray(this._bridgeInfo.levels)) return null;
            return this._bridgeInfo.levels.includes(lv);
        }
        /**
         * Can the connected bridge drive device connector `name` ('bias', …)? true/false
         * from hello_ack's `connectors` list; null when unknown — no hello_ack yet, or a
         * bridge that predates connectors (every ≤ 3.4 bridge). The runner treats null
         * as "not driveable" and skips the command visibly.
         */
        supportsConnector(name) {
            if (!this._bridgeInfo || !Array.isArray(this._bridgeInfo.connectors)) return null;
            return this._bridgeInfo.connectors.includes(name);
        }
        /**
         * Send one device-plugin command through the bridge (connector_command →
         * connector_reply, LAB-303). Resolves with the reply object
         * {connector, plugin, command, ok, outcome:'ok'|'error'|'unknown', value, error,
         * steps, rtt_ms, artifact?}. It NEVER rejects: not connected → outcome 'error';
         * no connector_reply within `timeoutMs` (default 15 s) → outcome 'unknown' (the
         * command may or may not have taken effect — the LAB-303 semantics); a disconnect
         * while in flight → 'unknown' as well. One id per call; late replies are dropped.
         * @param {object} req {connector:'bias', plugin:'camera', command:'startRecording',
         *                      params:{…}, timeoutS?, timeoutMs?}
         * @returns {Promise<object>}
         */
        connectorCommand(req) {
            req = req || {};
            const base = {
                connector: req.connector || null,
                plugin: req.plugin || null,
                command: req.command || null
            };
            if (!this.connected) {
                return Promise.resolve(
                    Object.assign(base, {
                        ok: false,
                        outcome: 'error',
                        error: 'bridge not connected'
                    })
                );
            }
            const id = 'c' + ++this._cmdSeq + '-' + Date.now().toString(36);
            const msg = {
                type: 'connector_command',
                id,
                connector: base.connector,
                plugin: base.plugin,
                command: base.command,
                params: req.params && typeof req.params === 'object' ? req.params : {}
            };
            if (Number.isFinite(Number(req.timeoutS)) && Number(req.timeoutS) > 0)
                msg.timeout_s = Number(req.timeoutS);
            if (!this._send(msg)) {
                return Promise.resolve(
                    Object.assign(base, {
                        ok: false,
                        outcome: 'error',
                        error: 'send failed (socket closing)'
                    })
                );
            }
            const timeoutMs = Number(req.timeoutMs) > 0 ? Number(req.timeoutMs) : 15000; // > the nodes' default slow-command deadline
            return new Promise((resolve) => {
                const w = { resolve, timer: null, base };
                w.timer = setTimeout(() => {
                    this._cmdWaiters.delete(id);
                    resolve(
                        Object.assign({}, base, {
                            ok: false,
                            outcome: 'unknown',
                            error: 'no connector_reply within ' + timeoutMs + ' ms'
                        })
                    );
                }, timeoutMs);
                this._cmdWaiters.set(id, w);
            });
        }
        _handleConnectorReply(msg) {
            const w = msg && msg.id != null ? this._cmdWaiters.get(msg.id) : null;
            if (!w) return; // a late reply after our timeout, or another client's
            this._cmdWaiters.delete(msg.id);
            if (w.timer && typeof clearTimeout !== 'undefined') clearTimeout(w.timer);
            const rep = Object.assign({}, w.base, msg);
            delete rep.type;
            if (typeof rep.ok !== 'boolean') rep.ok = rep.outcome === 'ok';
            if (!rep.outcome) rep.outcome = rep.ok ? 'ok' : 'error';
            w.resolve(rep);
        }
        _settleCmdWaiters(reason) {
            const ws = Array.from(this._cmdWaiters.values());
            this._cmdWaiters.clear();
            for (const w of ws) {
                if (w.timer && typeof clearTimeout !== 'undefined') clearTimeout(w.timer);
                w.resolve(
                    Object.assign({}, w.base, { ok: false, outcome: 'unknown', error: reason })
                );
            }
        }
        // ---- remote-control mode (LAB-357) ------------------------------------
        /**
         * Does the connected bridge relay remote run requests (hello_ack `remote: true` —
         * the rig gateway, rig/nodes/bridge_node.py)? true/false from hello_ack; null when
         * unknown (no hello_ack yet — including every pre-3.0 bridge). Bridge 3.4 answers
         * hello without the field → false: the Studio must refuse remote-control mode there.
         */
        supportsRemote() {
            if (!this._bridgeInfo) return null;
            return this._bridgeInfo.remote === true;
        }
        /** True while the gateway has this page registered as the executor. */
        get remoteAttached() {
            return this._remoteAttached && this.connected;
        }
        /** True while this client wants to be the executor (re-attaches after a reconnect). */
        get remoteWanted() {
            return this._remoteWanted;
        }
        /**
         * Become (on=true) or stop being (on=false) the page that executes remote run
         * requests: sends remote_attach, resolves with the gateway's remote_attach_ack
         * {ok, on, error}. NEVER rejects: not connected, a bridge without remote support, no
         * ack within `timeoutMs` (3 s) and a bridge loss while waiting all resolve
         * {ok:false, on:false, error}. While attached-or-wanted, the client re-attaches by
         * itself on the hello_ack of every reconnect; on=false ends that.
         * @param {boolean} on
         * @param {number} [timeoutMs]
         * @returns {Promise<{ok:boolean, on:boolean, error:string|null}>}
         */
        remoteAttach(on, timeoutMs) {
            const want = !!on;
            if (!want) {
                // Leaving always succeeds locally: stop wanting it first, so a reconnect
                // can never re-attach a page whose operator has taken it back.
                this._remoteWanted = false;
                if (!this.connected) {
                    this._remoteAttached = false;
                    this._settleAttach({ ok: false, on: false, error: 'superseded' });
                    return Promise.resolve({ ok: true, on: false, error: null });
                }
            } else {
                if (!this.connected)
                    return Promise.resolve({ ok: false, on: false, error: 'bridge not connected' });
                if (this.supportsRemote() !== true)
                    return Promise.resolve({
                        ok: false,
                        on: false,
                        error:
                            this.supportsRemote() === false
                                ? 'this bridge does not support remote control (it needs the rig gateway: cd rig && pixi run rig)'
                                : 'the bridge has not answered hello yet'
                    });
                this._remoteWanted = true;
            }
            return this._sendAttach(want, false, timeoutMs);
        }
        _sendAttach(on, auto, timeoutMs) {
            // One remote_attach in flight: a newer request supersedes the older waiter.
            this._settleAttach({ ok: false, on: false, error: 'superseded' });
            if (!this._send({ type: 'remote_attach', on: on })) {
                if (!on) this._remoteAttached = false;
                return Promise.resolve({
                    ok: !on,
                    on: false,
                    error: on ? 'send failed (socket closing)' : null
                });
            }
            const ms = Number(timeoutMs) > 0 ? Number(timeoutMs) : 3000;
            return new Promise((resolve) => {
                const w = { resolve, timer: null, on, auto };
                w.timer = setTimeout(() => {
                    if (this._attachWaiter !== w) return;
                    this._attachWaiter = null;
                    if (!on) this._remoteAttached = false; // we stopped wanting it either way
                    const res = {
                        ok: false,
                        on: false,
                        error: 'no remote_attach_ack within ' + ms + ' ms'
                    };
                    resolve(res);
                    this._emit('remote_attach', Object.assign({ auto, reason: 'timeout' }, res));
                }, ms);
                this._attachWaiter = w;
            });
        }
        _settleAttach(result) {
            const w = this._attachWaiter;
            if (!w) return;
            this._attachWaiter = null;
            if (w.timer && typeof clearTimeout !== 'undefined') clearTimeout(w.timer);
            w.resolve(result);
        }
        _handleRemoteAttachAck(msg) {
            const res = {
                ok: !!msg.ok,
                on: !!msg.on,
                error: typeof msg.error === 'string' && msg.error ? msg.error : null
            };
            const w = this._attachWaiter;
            // The gateway's word is the state: attached only on an ok ack for on:true.
            this._remoteAttached = res.ok && res.on;
            this._settleAttach(res);
            this._emit(
                'remote_attach',
                Object.assign(
                    { auto: !!(w && w.auto), reason: w && w.auto ? 'reconnect' : null },
                    res
                )
            );
        }
        /**
         * Send one run_status (remote-control mode): {id, state, detail?, step?, summary?}.
         * Returns false when it could not be sent (not connected / socket closing) — the
         * gateway then tells the controller "Studio disconnected" itself.
         * @param {object} obj
         * @returns {boolean} sent
         */
        sendRunStatus(obj) {
            if (!obj || typeof obj !== 'object' || !obj.id || !obj.state) return false;
            return this._send(Object.assign({}, obj, { type: 'run_status' }));
        }

        /**
         * Resolve with the acked level once the bridge answers the pending
         * log_control (or immediately if it already has); null after `timeoutMs`
         * (default 1000) — i.e. an old bridge, or not connected.
         */
        waitForLogLevelAck(timeoutMs) {
            if (this._ackedLevel) return Promise.resolve(this._ackedLevel);
            if (!this.connected || !this._logging) return Promise.resolve(null);
            return new Promise((resolve) => {
                const w = { resolve, timer: null };
                w.timer = setTimeout(() => {
                    this._ackWaiters = this._ackWaiters.filter((x) => x !== w);
                    resolve(null);
                }, timeoutMs || 1000);
                this._ackWaiters.push(w);
            });
        }
        _settleAckWaiters(level) {
            const ws = this._ackWaiters;
            this._ackWaiters = [];
            for (const w of ws) {
                if (w.timer && typeof clearTimeout !== 'undefined') clearTimeout(w.timer);
                w.resolve(level);
            }
        }
        _handleHelloAck(msg) {
            this._bridgeInfo = {
                version: msg.bridge || null,
                levels: Array.isArray(msg.levels) ? msg.levels.slice() : [],
                level: msg.level || null,
                // Device connectors the bridge drives for the runner (LAB-303); null = a
                // bridge that predates connectors (every ≤ 3.4 bridge).
                connectors: Array.isArray(msg.connectors) ? msg.connectors.slice() : null,
                // Remote-control relay (LAB-357): only the rig gateway says `remote: true`.
                remote: msg.remote === true,
                // Live dashboard rows (sendLive): only a gateway that keeps them out of the record.
                live: msg.live === true
            };
            // A reconnect while remote-control mode is on: attach again (the gateway forgot
            // this page when the old socket closed). A bridge without the relay cannot.
            if (this._remoteWanted) {
                if (this._bridgeInfo.remote) this._sendAttach(true, true);
                else
                    this._emit('remote_attach', {
                        ok: false,
                        on: false,
                        auto: true,
                        reason: 'reconnect',
                        error: 'this bridge does not support remote control (it needs the rig gateway: cd rig && pixi run rig)'
                    });
            }
            const requested = this._config.logLevel;
            const ok = this._bridgeInfo.levels.includes(requested);
            if (!ok) {
                this._emit(
                    'log',
                    'bridge ' +
                        (msg.bridge || '?') +
                        ' cannot write ' +
                        requested +
                        ' (it offers ' +
                        this._bridgeInfo.levels.join(', ') +
                        ') — restart `pixi run bridge` from the current checkout',
                    'err'
                );
            }
            this._emit('loglevel', {
                source: 'hello',
                requested: requested,
                level: ok ? requested : this._bridgeInfo.level,
                ok: ok,
                levels: this._bridgeInfo.levels,
                enabled: !!msg.logging,
                file: null
            });
        }
        _handleLogControlAck(msg) {
            const requested = msg.requested != null ? msg.requested : this._config.logLevel;
            const level = msg.level || null;
            const enabled = !!msg.enabled;
            this._ackedLevel = enabled ? level : null;
            this._logFile = enabled && typeof msg.file === 'string' ? msg.file : null;
            const ok = !enabled || level === requested;
            if (!ok) {
                this._emit(
                    'log',
                    'bridge too old for ' +
                        requested +
                        ' — logging ' +
                        level +
                        ' instead (restart `pixi run bridge` from the current checkout)',
                    'err'
                );
            }
            this._emit('loglevel', {
                source: 'log_control',
                requested: requested,
                level: level,
                ok: ok,
                levels: this._bridgeInfo ? this._bridgeInfo.levels : null,
                enabled: enabled,
                file: msg.file || null
            });
            if (enabled) this._settleAckWaiters(level);
        }

        /** Turn the bridge's session log file on/off (sends log_control + the level). */
        setLogging(on) {
            this._logging = !!on;
            this._ackedLevel = null; // pending until the bridge acks this request
            this._logFile = null; // the ack names the file this request opens
            const msg = { type: 'log_control', enabled: this._logging };
            if (this._logging) msg.level = this._config.logLevel;
            this._send(msg);
        }

        /** Append an event to the bridge log (only when logging is on + connected). */
        log(obj) {
            if (this._logging && this.connected) {
                this._send(Object.assign({ type: 'log' }, obj));
            }
        }

        /**
         * Compact array rows for the run log (controller telemetry streams
         * "cc"/"cf"/"cs" from js/arena-telemetry.js). The bridge writes each row
         * verbatim as one NDJSON line — same shape as the behavior_v2 ["a", …]
         * arena echoes, so readers dispatch on Array.isArray + row[0]. Needs
         * bridge ≥ 3.1 (a 3.0 bridge writes the whole message as one verbatim
         * object instead). Returns false when NOT logging/connected, so the caller
         * (the telemetry drainer) withholds its ack and the controller keeps the rows.
         * @param {Array<Array>} rows
         * @returns {boolean} accepted
         */
        logRows(rows) {
            if (!Array.isArray(rows) || !rows.length) return true;
            if (!(this._logging && this.connected)) return false; // not stored — caller keeps them
            // A send on a closing socket throws inside _send: that batch was NOT stored,
            // so report false and the drainer withholds its ack (whole-stack review, 2026-09-13).
            return this._send({ type: 'rows', rows });
        }

        /**
         * Rows for a LIVE dashboard on the rig, never for a run log. They go out as their
         * own message type (`live`), which the rig gateway (rig/nodes/bridge_node.py)
         * publishes on /arena/browser and does not record, whoever has a log open. Sent
         * only to a bridge whose hello_ack says `live: true`: an older bridge would write
         * an unknown message into an open log. Returns false when nothing was sent.
         * @param {Array<Array>} rows
         * @returns {boolean} sent
         */
        sendLive(rows) {
            if (!Array.isArray(rows) || !rows.length) return true;
            if (!this.connected || this.supportsLive() !== true) return false;
            return this._send({ type: 'live', rows });
        }
        /** Does the connected bridge take `live` rows (hello_ack `live: true`)? null = no hello_ack yet. */
        supportsLive() {
            if (!this._bridgeInfo) return null;
            return this._bridgeInfo.live === true;
        }

        /**
         * Ask the bridge for the current/most-recent log file (log_export →
         * log_export_result). The bridge CLOSES the active log first, so call
         * this at run completion (after the last log() event). The first
         * request/response pair in the protocol: single-in-flight — concurrent
         * calls share one Promise. Resolves {name, content}; rejects when
         * disconnected, on a bridge-side error, or after `timeoutMs` (15s
         * default — the file streams back as ONE message, so this is one
         * round-trip, not a transfer loop).
         * @param {number} [timeoutMs]
         * @returns {Promise<{name: string|null, content: string}>}
         */
        exportLog(timeoutMs) {
            if (this._exportPending) return this._exportPending.promise;
            if (!this.connected) {
                return Promise.reject(new Error('bridge not connected — no log to export'));
            }
            const pending = {};
            pending.promise = new Promise((resolve, reject) => {
                pending.resolve = resolve;
                pending.reject = reject;
            });
            pending.timer = setTimeout(() => {
                this._settleExport(
                    'reject',
                    new Error(
                        'log export timed out — no log_export reply from the bridge. ' +
                            'The running bridge may be an older build; restart `pixi run bridge` from the current version.'
                    )
                );
            }, timeoutMs || 15000);
            this._exportPending = pending;
            this._send({ type: 'log_export' });
            return pending.promise;
        }

        _handleExportResult(msg) {
            if (msg && msg.error) {
                this._settleExport('reject', new Error('bridge: ' + msg.error));
            } else {
                this._settleExport('resolve', {
                    name: (msg && msg.name) || null,
                    content: String((msg && msg.content) != null ? msg.content : '')
                });
            }
        }

        _settleExport(how, arg) {
            const p = this._exportPending;
            if (!p) return;
            this._exportPending = null;
            if (p.timer && typeof clearTimeout !== 'undefined') clearTimeout(p.timer);
            if (how === 'resolve') p.resolve(arg);
            else p.reject(arg);
        }

        // ---- frame handling (the coalesced single-flight apply loop) ---------
        /**
         * A frame index arrived from the bridge. Counts it, coalesces it as the
         * newest pending index, and (if applying + permitted) drains it to the arena.
         * The optional full `msg` carries the behavior_v1 kinematic fields — when
         * present they're re-emitted as a 'sample' event for the live oscilloscope
         * (the frame-driving path itself only needs the index).
         * PUBLIC so tests can drive it without a live WebSocket.
         */
        handleFrame(index, msg) {
            if (!Number.isFinite(index)) return;
            this._recv++;
            this._rateCount++;
            this._pending = index; // coalesce — only the newest index matters
            // Live bias angle the bridge folded into this index (absent when no bias is
            // active, or when talking to a pre-bias bridge) — display only.
            this._biasNowDeg = typeof msg?.bias === 'number' ? msg.bias : null;
            this._emit('frame', index);
            // behavior_v1 sample for the scope — only when the bridge forwards the
            // kinematic fields (older bridges send index-only → no 'sample').
            if (msg && (typeof msg.hd === 'number' || typeof msg.x === 'number')) {
                this._emit('sample', {
                    ms: typeof msg.ms === 'number' ? msg.ms : null,
                    fc: typeof msg.fc === 'number' ? msg.fc : msg.seq,
                    idx: typeof msg.idx === 'number' ? msg.idx : index,
                    ft: typeof msg.ft === 'number' ? msg.ft : null,
                    x: msg.x,
                    y: msg.y,
                    hd: msg.hd,
                    t: typeof msg.t === 'number' ? msg.t : this._now()
                });
            }
            // Epoch stamp (bridge ≥ 3.4): remember it, and while an epoch gate is armed
            // withhold frames that still carry the pre-tare epoch id. The gate opens on
            // the first frame with a new id, or after 1 s (never wedge the loop if the
            // bridge somehow never tares).
            const epoch = msg && Number.isFinite(msg.epoch) ? msg.epoch : null;
            if (epoch != null) this._lastEpochId = epoch;
            let stale = false;
            if (this._epochGate) {
                const g = this._epochGate;
                if (epoch != null && epoch === g.since && this._now() - g.at < 1000) stale = true;
                else this._epochGate = null;
            }
            if (stale && this._apply) this._stale++;
            this._emit('stats', this.stats);
            if (!this._apply) return;
            if (stale) return; // computed before the tare — the next frame lands on the start frame
            if (!this._applyFrame) return;
            if (!this._canApply()) {
                const now = this._now();
                if (now - this._lastBlockedMs >= 500) {
                    this._lastBlockedMs = now;
                    this._emit('blocked', 'cannot apply frame (no pattern loaded / disconnected)');
                }
                return;
            }
            this._drain();
        }

        async _drain() {
            if (this._inFlight) return; // a drain loop is already running
            this._inFlight = true;
            try {
                while (this._pending != null && this._apply && this._canApply()) {
                    // #199: the bridge applies a new `frames` modulus one frame late
                    // (its config message is async), so the first index after a
                    // trial change can carry the PREVIOUS pattern's modulus →
                    // "index out of range" + an error glyph on the arena. Wrap
                    // locally into the configured range first; the consumer's
                    // clampFrame still runs after. Now that controller rejects count
                    // toward the fault window, this also keeps short alternating
                    // trials from tripping a false CONTROLLER_FAULT.
                    let idx = this._pending;
                    const n = this._config.frames;
                    if (Number.isFinite(n) && n > 0 && Number.isFinite(idx)) {
                        idx = ((Math.round(idx) % n) + n) % n;
                    }
                    const i = this._clampFrame(idx);
                    this._pending = null;
                    try {
                        await this._applyFrame(i);
                        this._applied++;
                        this._recordApply(false, null, i);
                        this._emit('applied', i);
                        this._emit('stats', this.stats);
                    } catch (e) {
                        this._emit('log', 'bridge apply failed: ' + (e && (e.message || e)), 'err');
                        // Counted, not swallowed (fw #50): enough failures in the
                        // window latch a fault and stop the loop (apply → false).
                        this._recordApply(true, e, i);
                    }
                }
            } finally {
                this._inFlight = false;
            }
        }

        // ---- internals -------------------------------------------------------
        _send(obj) {
            const ws = this._ws;
            if (ws && ws.readyState === 1 /* OPEN */) {
                try {
                    ws.send(JSON.stringify(obj));
                    return true;
                } catch (_) {
                    return false; // a closing socket can throw on send — the caller decides
                }
            }
            return false;
        }
        _startRateTimer() {
            if (this._rateTimer || typeof setInterval === 'undefined') return;
            this._rateTimer = setInterval(() => {
                this._rateHz = this._rateCount;
                this._rateCount = 0;
                this._emit('stats', this.stats);
            }, 1000);
        }
        _stopRateTimer() {
            if (this._rateTimer && typeof clearInterval !== 'undefined') {
                clearInterval(this._rateTimer);
            }
            this._rateTimer = null;
            this._rateHz = 0;
        }
    }

    // Dual-export: CommonJS (Node tests) + window global (classic <script src>).
    FicTracBridgeClient.LOG_LEVELS = LOG_LEVELS.slice();

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = FicTracBridgeClient;
    }
    if (typeof global !== 'undefined') {
        global.FicTracBridgeClient = FicTracBridgeClient;
    }
})(typeof window !== 'undefined' ? window : this);
