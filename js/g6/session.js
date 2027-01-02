/**
 * js/g6/session.js: the one connection of a G6 page, and who may use it when.
 *
 * It owns one link (js/g6/link.js) and one runner (js/g6/runner.js), starts the connection
 * up, passes their events on to any number of subscribers, counts Stops and display
 * commands, reads files and uploads them, and writes the command log of a run to the
 * bridge. Trimmed copy of js/arena-session.js (the lab's older pages use that one).
 *
 *   const session = G6Session.shared();
 *   session.on('state', updateButtons);
 *   await session.connect();                 // in a click; resolves when the controller is ready
 *   const reply = await session.send(G6Wire.encodeStop());
 *
 * LOADING: classic <script src>, after js/g6/frame.js, wire.js, link.js and runner.js.
 *
 * EVENTS (.on(event, fn) gives back the function that unsubscribes):
 *   'log'        (text)                  trace line
 *   'error'      (err)                   the connection failed, or a subscriber threw
 *   'disconnect' ({ involuntary })       true: lost; false: disconnect() was called
 *   'state'      ({ connected, starting }) something changed: look at the getters again
 *   'runstatus'  (status)                of the runner
 *   'fault'      (fault)                 closed-loop fault; the run is being ended
 *   'bridgelost' ({ info, action, running }) the FicTrac bridge went away without being
 *                asked to; action 'aborted' | 'continued' | 'idle'
 *   'bootwait'   the start-up check:
 *                { phase: 'probe' }      the port is open, the controller is asked
 *                { phase: 'waiting', status, waited, elapsedMs, limitMs, flags }  not ready
 *                  yet; status 'no_reply' | 'scan_pending' | 'fingerprints' | 'bad_reply'
 *                { phase: 'done', outcome, elapsedMs, waited, … }  connect() settles. It
 *                  resolves with 'ready', and with 'display_active' (a display runs and
 *                  pauses the panel firmware check, which is then not waited for). It
 *                  rejects with 'timeout', 'no_reply', 'wrong_controller', 'cancelled';
 *                  `code` is the code of its error.
 *
 * START-UP. For some seconds after a reset the controller answers nothing, then it scans
 * its panels, which blocks it, and reads their firmware. Until it reports that both are
 * over, the session is STARTING: `connected` is false and every send and run is refused
 * (ARENA_STARTING_UP). Nothing is kept for later: a command kept across the wait could
 * outlive the Stop that should have canceled it. disconnect() cancels the wait. Three
 * limits end it (BOOT_GATE): no answer for 25 s in a row (ARENA_NO_REPLY), the scan not
 * done 25 s after the port opened, not ready after 120 s (both ARENA_NOT_READY). The port
 * is then closed: a session is disconnected, starting, or connected and ready. The open of
 * the port has its own limit (ARENA_OPEN_TIMEOUT).
 *
 * STOP waits for the command that is on the wire and goes before every background one. It
 * does not interrupt the wire.
 */
(function (global) {
    'use strict';

    let _shared = null; // one connection for a page

    // Milliseconds of a clock that never jumps, for durations.
    const monoNow = () => performance.now();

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

    // The size comes from the controller's reply: nothing larger is allocated for it.
    const PATTERN_FILE_MAX_BYTES = 256 * 1024 * 1024;
    // All files of the card: the page holds them and the finished ZIP at once.
    const SD_ARCHIVE_MAX_BYTES = 256 * 1024 * 1024;
    const SD_PATTERN_MAX_COUNT = 256; // pattern list of the firmware

    const BOOT_GATE = {
        pollMs: 300, // pause between two questions
        slowReplyMs: 500, // no answer for this long counts as "not ready": a page tells it
        // One question. Longer than the longest time the controller is blocked (3.4 s in the
        // firmware read of a panel that does not answer). A reply that comes later answers
        // nothing (request numbers), so asking again is safe.
        replyMs: 5000,
        // 1. No answer for this long in a row, at any point. A controller is silent for its
        //    first 6.2 s after a reset (arena 10-10, measured).
        silenceMs: 25000,
        // 2. The panel scan is not reported done this long after the port opened. It takes
        //    about 10 s with a panel absent, at most about 14 s.
        scanMs: 25000,
        // 3. Not ready this long after the port opened. Only the firmware read can take so
        //    long: 3.4 s for each panel that answers the scan but not the read, 102 s when
        //    all 30 of an arena 10-14 do that.
        maxMs: 120000,
        openMs: 10000 // the open of the port, after the chooser
    };
    const LINK_RECONNECT_MS = 10000; // how long the link looks for the port (its default)
    const BOOT_STATUS_TEXT = {
        no_reply: 'no answer yet',
        scan_pending: 'panel scan pending',
        fingerprints: 'reading panel firmware',
        bad_reply: 'an answer that could not be read'
    };
    const NO_ANSWER_TEXT =
        'The controller does not answer. Its firmware may be older than this program, or ' +
        'another program may be using it.';

    const coded = (code, message, more) => Object.assign(new Error(message), { code }, more);

    class G6Session {
        /**
         * @param {object} [opts] { wire, LinkClass, RunnerLib, BridgeClientLib (default: the
         *   ones of the page), bootGate (numbers in place of BOOT_GATE, for tests) }
         */
        constructor(opts) {
            const o = opts || {};
            const page = typeof window !== 'undefined' ? window : {};
            const need = (given, name) => {
                const v = given || page[name];
                if (!v) throw new Error('G6Session: window.' + name + ' is not loaded');
                return v;
            };
            this._wire = need(o.wire, 'G6Wire');
            this._LinkClass = need(o.LinkClass, 'G6Link');
            const RunnerLib = need(o.RunnerLib, 'G6Runner');
            // Optional: the FicTrac bridge client (js/fictrac-bridge-client.js).
            const BridgeClientLib = o.BridgeClientLib || page.FicTracBridgeClient;
            this._bootCfg = Object.assign({}, BOOT_GATE, o.bootGate);

            this._handlers = {};
            EVENTS.forEach((e) => (this._handlers[e] = new Set()));
            // While old data is shown as if it were live, nothing new may go out: the reason
            // (null: normal operation). Here, because every sender of a page meets here.
            this._outputInhibitedReason = null;
            this._boot = null; // the connect() or reconnect() in progress
            this._bootResult = null;
            this._stalledOpen = null; // an open that was given up on and has not settled
            this._displayCommands = 0;
            this._connections = 0;
            this._stops = 0;
            this._nextRun = null; // the run that is being prepared: see _clearFor
            this._mac = null; // of the controller on this connection
            this._leaving = null; // the disconnect() in progress
            this._archiveBusy = false;
            this._uploading = false;

            this._link = new this._LinkClass({
                onLog: (msg) => this._emit('log', msg),
                onError: (err) => this._emit('error', err),
                onDisconnect: () => {
                    this._nextRun = null;
                    this._runner.abort(); // without a Stop: the port is gone
                    this._cancelBootGate(true);
                    this._emit('disconnect', { involuntary: true });
                    this._emit('state');
                }
            });
            // Its frame commands go through this session, so that the run log has them too.
            // A refusal is a failure like a lost reply: the fault detector of the bridge
            // client counts both.
            this._bridge = BridgeClientLib
                ? new BridgeClientLib({
                      applyFrame: async (i) => {
                          const reply = await this.send(this._wire.encodeSetFramePosition(i));
                          if (reply.ok) return reply;
                          throw Object.assign(
                              new Error(
                                  'controller rejected SET_FRAME_POSITION (status ' +
                                      reply.status +
                                      ')'
                              ),
                              { status: reply.status, reply }
                          );
                      }
                  })
                : null;
            // The runner sends through this session too: its commands are logged, and the
            // rules for who may send hold for it.
            const self = this;
            this._runner = new RunnerLib.ArenaRunner(
                {
                    send: (command, sendOpts) =>
                        self.send(command, Object.assign({ ofRun: true }, sendOpts)),
                    get connected() {
                        return self.connected;
                    }
                },
                this._wire,
                this._bridge
            );
            if (this._bridge && typeof this._bridge.on === 'function') {
                // The controller stopped answering in a closed loop: the runner ends the run.
                this._bridge.on('fault', (f) => {
                    this._runner.fault((f && f.kind) || 'controller_unresponsive', f);
                    this._emit('fault', f);
                    this._emit('state');
                });
                // The bridge went away: the runner knows whether the run needs it.
                this._bridge.on('lost', (info) => {
                    const running = this.running;
                    const action = this._runner.onBridgeLost(info);
                    this._emit('bridgelost', { info: info || null, action, running });
                    this._emit('state');
                });
            }
        }

        static isSupported() {
            return typeof window !== 'undefined' && !!window.G6Link && window.G6Link.isSupported();
        }

        /** The one session of the page. */
        static shared(opts) {
            if (!_shared) _shared = new G6Session(opts);
            return _shared;
        }

        // ───────── events ─────────

        on(event, handler) {
            if (!this._handlers[event]) throw new Error('G6Session: no event "' + event + '"');
            this._handlers[event].add(handler);
            return () => this.off(event, handler);
        }

        off(event, handler) {
            if (this._handlers[event]) this._handlers[event].delete(handler);
        }

        _emit(event, arg) {
            const a =
                event === 'state' ? { connected: this.connected, starting: this.starting } : arg;
            // A copy: a handler may unsubscribe itself.
            for (const fn of Array.from(this._handlers[event])) {
                try {
                    fn(a);
                } catch (e) {
                    // One subscriber must not break the session or the others.
                    if (event !== 'error') this._emit('error', e);
                }
            }
        }

        // ───────── no output while old data is shown ─────────

        get outputInhibited() {
            return this._outputInhibitedReason !== null;
        }

        get outputInhibitedReason() {
            return this._outputInhibitedReason;
        }

        /**
         * Block every new command (`reason`, a text) or allow them again (null). Refused
         * while a run is active: stop it first. disconnect() always works.
         * @returns {boolean} whether this changed something
         */
        setOutputInhibited(reason) {
            const next = reason ? String(reason).trim() || null : null;
            if (next && this.running) {
                throw coded(
                    'ARENA_RUN_ACTIVE',
                    'Cannot inhibit arena output while a run is active — stop the live run first.'
                );
            }
            if (next === this._outputInhibitedReason) return false;
            this._outputInhibitedReason = next;
            if (next) this._nextRun = null;
            this._emit('state');
            return true;
        }

        _assertOutputAllowed(operation) {
            if (this.outputInhibited) throw this._inhibitedError(operation);
        }

        _inhibitedError(operation) {
            const reason = this._outputInhibitedReason;
            return coded(
                'ARENA_OUTPUT_INHIBITED',
                'Arena hardware output is inhibited (' + reason + '); cannot ' + operation + '.',
                { name: 'ArenaOutputInhibitedError', reason, operation }
            );
        }

        // ───────── connecting ─────────

        /** The port is open and the controller has started up: it may be used. */
        get connected() {
            return this._link.connected && !this._opening;
        }

        /** From the call of connect() or reconnect() until it settles. */
        get starting() {
            return this._boot !== null;
        }

        // The link may not be used by anyone but the start-up check.
        get _opening() {
            return this._boot !== null || this._stalledOpen !== null;
        }

        /**
         * Ask for a port, open it, and wait until the controller is ready. In a click.
         * Error codes: ARENA_NO_REPLY, ARENA_NOT_READY, ARENA_OPEN_TIMEOUT,
         * ARENA_OPEN_PENDING, ARENA_CONNECT_CANCELLED, ARENA_CONNECTION_LOST, and, with
         * `expectMac`, ARENA_WRONG_CONTROLLER: another unit than that one answered. It was
         * then asked for its identity and nothing else. (When another caller has that unit
         * open already, or is opening it, the error is the same and its connection stays.)
         * @param {object} [opts] { filters, expectMac }
         */
        async connect(opts) {
            this._assertOutputAllowed('connect');
            const o = opts || {};
            const link = this._link;
            await this._open(
                () => link.open().then(() => link.port),
                () => link.requestPort(o.filters ? { filters: o.filters } : undefined),
                0,
                o.expectMac
            );
        }

        /**
         * Open the controller again without a click, from the ports granted before (after a
         * restart or a lost connection). See G6Link.reconnect for `timeoutMs`, `pollMs`,
         * `allowAmbiguous`; `expectMac` as in connect(). → the port
         */
        async reconnect(opts) {
            this._assertOutputAllowed('reconnect');
            const o = opts || {};
            return this._open(
                () => this._link.reconnect(o),
                null,
                o.timeoutMs > 0 ? o.timeoutMs : LINK_RECONNECT_MS,
                o.expectMac
            );
        }

        // Open the link with `openLink`; the session is starting from before that until the
        // start-up check has ended. A second call meanwhile joins the first. `choose` is the
        // port chooser: it takes as long as the user needs.
        _open(openLink, choose, searchMs, expectMac) {
            const want = expectMac ? String(expectMac).toUpperCase() : null;
            const sameUnit = (port) => {
                if (!want || this._mac === want) return port;
                throw this._wrongControllerError(this._mac, want, false);
            };
            if (this._leaving)
                return this._leaving.then(() => this._open(openLink, choose, searchMs, expectMac));
            if (this._boot) return this._boot.opened.then(sameUnit);
            if (this._stalledOpen) {
                return Promise.reject(
                    coded(
                        'ARENA_OPEN_PENDING',
                        'The serial port is still being opened from the last attempt. ' +
                            'Replug the controller or reload the page, then connect again.'
                    )
                );
            }
            if (this._link.connected) return Promise.resolve(this._link.port).then(sameUnit);
            this._bootResult = null;
            this._mac = null;
            const gate = this._newBootGate();
            gate.expectMac = want;
            gate.opened = (async () => {
                const over = () => {
                    if (this._boot !== gate) return;
                    this._boot = null;
                    this._emit('state');
                };
                let port;
                try {
                    if (choose) await choose();
                    if (gate.ended) throw gate.error; // disconnect() during the chooser
                    port = await this._openWithin(openLink, gate.cfg.openMs + searchMs);
                } catch (e) {
                    over();
                    throw gate.ended ? gate.error : e;
                }
                if (gate.ended) {
                    // disconnect() while the port was being opened: starting until it is closed
                    await this._link.close();
                    over();
                    throw gate.error;
                }
                gate.t0 = gate.heardAt = monoNow();
                gate.phase = 'probe';
                this._emit('bootwait', { phase: 'probe' });
                this._runBootGate(gate).catch((e) => {
                    // A fault of this check: whether the controller is ready is not known.
                    this._finishBootGate(gate, 'no_reply', 'internal error: ' + e.message);
                    this._emit('error', e);
                });
                await gate.result;
                return port;
            })();
            return gate.opened;
        }

        // The open of the link, given up on after `ms`. Web Serial cannot cancel an open: one
        // that comes through later is closed again, and until it has settled the link is not
        // handed out and no new open is started on it.
        _openWithin(openLink, ms) {
            const opening = Promise.resolve().then(openLink);
            return new Promise((resolve, reject) => {
                let timer = setTimeout(() => {
                    timer = null;
                    const e = coded(
                        'ARENA_OPEN_TIMEOUT',
                        'The serial port did not open within ' +
                            Math.round(ms / 1000) +
                            ' s. Replug the controller or reload the page, then connect again.'
                    );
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

        _wrongControllerError(mac, want, closed) {
            return coded(
                'ARENA_WRONG_CONTROLLER',
                'This is not the controller that was ' +
                    (closed ? 'connected' : 'asked for') +
                    ' (' +
                    (mac ? 'MAC ' + mac : 'it reports no MAC') +
                    ', expected ' +
                    want +
                    ')' +
                    (closed ? ', so the connection was closed.' : '. Disconnect it first.')
            );
        }

        /**
         * Stop a run that is active, then close the port. Always works, and cancels a
         * connect() or reconnect() in progress. The 'disconnect' event has `stopAcked`:
         * true or false when a run was stopped (false: the display can still be on),
         * null when none was. From the call on only a Stop is sent, and nothing starts.
         */
        disconnect() {
            if (!this._leaving) {
                const over = () => {
                    this._leaving = null;
                };
                let begin;
                this._leaving = new Promise((r) => (begin = r)).then(over, over);
                this._disconnect().then(begin, begin);
            }
            return this._leaving;
        }

        async _disconnect() {
            this._nextRun = null;
            let stopAcked = null;
            // A port that is still being opened is closed by _open as soon as it is open.
            const opening = !!this._boot && this._boot.t0 === null;
            this._cancelBootGate();
            if (this.running) {
                stopAcked = false;
                if (this.outputInhibited) this._runner.abort();
                else {
                    try {
                        const reply = await this._runner.stop();
                        stopAcked = !!reply && reply.ok;
                    } catch (_) {
                        /* best effort: the port is closed in any case */
                    }
                }
                if (!stopAcked)
                    this._emit(
                        'log',
                        '!! the Stop before the disconnect was not confirmed: the display can still be on'
                    );
            }
            if (!opening) await this._link.close();
            this._emit('disconnect', { involuntary: false, stopAcked });
            this._emit('state');
        }

        // ───────── the start-up check ─────────

        /**
         * The check in progress, once the port is open: { phase: 'probe' | 'waiting', status,
         * waited, elapsedMs }, or null. `waited`: a page shows its "starting up" dialog.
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

        /** How the check of this connection ended: { outcome, elapsedMs, waited }, or null. */
        get bootGateResult() {
            return this._bootResult;
        }

        _leavingError() {
            return coded('ARENA_DISCONNECTING', 'Not sent: the connection is being closed.');
        }

        _startingError(operation) {
            return coded(
                'ARENA_STARTING_UP',
                'The controller is still starting up; cannot ' + operation + ' yet.',
                { operation }
            );
        }

        _newBootGate() {
            const gate = {
                cfg: this._bootCfg,
                expectMac: null,
                t0: null, // the port is open since then
                phase: 'opening',
                status: 'probe',
                waited: false,
                logged: null, // status of the last trace line
                heard: false, // the controller has answered something
                heardAt: null, // when it last did (before the first: the open of the port)
                scanned: false, // it has said that its panel scan is done
                ended: false,
                error: null,
                opened: null, // what connect() gives back
                timer: null,
                wake: null,
                slowTimer: null
            };
            gate.result = new Promise((resolve, reject) => {
                gate.resolve = resolve;
                gate.reject = reject;
            });
            gate.result.catch(() => {}); // _open takes it
            this._boot = gate;
            return gate;
        }

        // Its questions go straight to the link (everyone else is refused meanwhile), one at
        // a time, and never into the command log. They only read, and end an upload that an
        // earlier connection left open.
        async _runBootGate(gate) {
            const cfg = gate.cfg;
            const W = this._wire;
            const live = () => this._boot === gate && !gate.ended;
            const elapsed = () => monoNow() - gate.t0;
            const quiet = () => monoNow() - gate.heardAt;
            const limitMs = () => this._bootLimitMs(gate);
            const left = () => Math.min(cfg.silenceMs - quiet(), limitMs() - elapsed());

            // "Not ready", and why. One trace line for each change.
            let pause = false;
            const report = (status, flags) => {
                pause = true;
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
                            BOOT_STATUS_TEXT[status] +
                            (flags === null
                                ? ''
                                : ' (inventory flags 0x' +
                                  flags.toString(16).padStart(2, '0') +
                                  ')')
                    );
                }
                this._emit('bootwait', {
                    phase: 'waiting',
                    status,
                    waited: true,
                    elapsedMs: Math.round(elapsed()),
                    limitMs: limitMs(),
                    flags
                });
            };
            // One question → its reply, decoded; null when nothing came that can be read
            // (told by report()) or the check is over. After a "not ready" it waits first.
            const ask = async (command, decode) => {
                if (pause) {
                    pause = false;
                    await this._bootSleep(gate, Math.max(0, Math.min(cfg.pollMs, left())));
                    if (!live()) return null;
                }
                if (left() <= 0) {
                    this._finishBootGate(gate, quiet() >= cfg.silenceMs ? 'no_reply' : 'timeout');
                    return null;
                }
                if (!gate.waited)
                    gate.slowTimer = setTimeout(() => report('no_reply', null), cfg.slowReplyMs);
                let reply = null;
                try {
                    reply = await this._link.send(command, {
                        timeoutMs: cfg.replyMs,
                        quiet: gate.waited
                    });
                } catch (e) {
                    // A timeout. (A connection that ended has canceled this check.)
                    if (live() && !this._link.connected)
                        this._finishBootGate(gate, 'no_reply', e.message);
                }
                clearTimeout(gate.slowTimer);
                if (!live()) return null;
                if (!reply) {
                    report('no_reply', null);
                    return null;
                }
                gate.heard = true;
                gate.heardAt = monoNow();
                const value = decode(reply);
                if (!value) report('bad_reply', null);
                return live() ? value : null; // a subscriber can have disconnected
            };

            // 1. Who is it?
            let info = null;
            while (!info) {
                info = await ask(W.encodeGetControllerInfo(), (r) => {
                    const i = W.decodeControllerInfo(r);
                    return i && !i.featuresTruncated ? i : null;
                });
                if (!live()) return;
            }
            if (gate.expectMac && info.mac !== gate.expectMac) {
                this._finishBootGate(gate, 'wrong_controller', info.mac || null);
                return;
            }
            this._mac = info.mac || null;
            // Before the scan is waited for: the controller does not start it while an upload
            // is open, and it ends one by itself only after 30 s.
            await this._endLeftoverUpload();
            if (!live()) return;

            // 2. Ready when the scan (and its second try) is done and no firmware read runs.
            //    One such reply is enough: the firmware starts the read in the step that ends
            //    the scan, and only a command of a host starts either again.
            const FLAGS = W.PANEL_INVENTORY_FLAGS;
            for (;;) {
                const inv = await ask(W.encodeGetPanelInventory(), W.decodePanelInventory);
                if (!live()) return;
                if (!inv) continue;
                const pending = !!(inv.flags & FLAGS.BOOT_SCAN_PENDING);
                const reading = !!(inv.flags & FLAGS.FP_IN_PROGRESS);
                if (!pending) gate.scanned = true;
                if (!pending && !reading) break;
                report(pending ? 'scan_pending' : 'fingerprints', inv.flags);
                if (!live()) return;
                if (pending) continue;
                // 3. Only the firmware read is left, and it stands still while a display
                //    runs (a reconnect in the middle of one).
                const health = await ask(W.encodeGetHealth(), W.decodeHealth);
                if (!live()) return;
                if (health && health.displayActive) {
                    this._finishBootGate(gate, 'display_active');
                    return;
                }
            }
            this._finishBootGate(gate, 'ready');
        }

        // An upload that an earlier connection left open makes the controller refuse every
        // command (status 15) until it ends it by itself after 30 s. Ending none is fine.
        async _endLeftoverUpload() {
            if (this._leaving) return; // the next connect() ends it
            try {
                await this._link.send(this._wire.encodeUploadCancel(), { quiet: true });
            } catch (_) {
                /* it ends by itself, and send() asks again when it meets one */
            }
        }

        // For "it answers but is not ready": the limit of the scan, then the total.
        _bootLimitMs(gate) {
            const cfg = gate.cfg;
            return gate.scanned ? cfg.maxMs : Math.min(cfg.scanMs, cfg.maxMs);
        }

        // A pause that the end of the check cuts short.
        _bootSleep(gate, ms) {
            return new Promise((resolve) => {
                gate.wake = resolve;
                gate.timer = setTimeout(resolve, ms);
            });
        }

        // The one way a check ends. `why`: what 'no_reply' failed with, or the MAC that
        // 'wrong_controller' found.
        _finishBootGate(gate, outcome, why, lost) {
            if (this._boot !== gate || gate.ended) return;
            gate.ended = true;
            clearTimeout(gate.slowTimer);
            clearTimeout(gate.timer);
            if (gate.wake) gate.wake();
            const elapsedMs = gate.t0 === null ? 0 : Math.round(monoNow() - gate.t0);
            const secs = (elapsedMs / 1000).toFixed(1) + ' s';
            const result = { outcome, elapsedMs, waited: gate.waited };
            const log = (text) => this._emit('log', '-- ' + text);
            const done = () => {
                this._emit('bootwait', Object.assign({ phase: 'done' }, result));
                this._emit('state');
            };
            if (outcome === 'ready' || outcome === 'display_active') {
                if (outcome === 'display_active')
                    log(
                        'a display is running, so its paused panel firmware check is not ' +
                            'waited for (' +
                            secs +
                            ')'
                    );
                else if (gate.waited) log('controller ready after ' + secs);
                this._boot = null; // connected from here
                this._connections++;
                this._bootResult = result;
                done();
                gate.resolve(result);
                return;
            }
            let err;
            if (outcome === 'timeout') {
                const last = BOOT_STATUS_TEXT[gate.status] || gate.status;
                result.limitMs = this._bootLimitMs(gate); // the one that was hit
                result.lastStatus = gate.status;
                err = coded(
                    'ARENA_NOT_READY',
                    'The controller did not report ready within ' +
                        Math.round(result.limitMs / 1000) +
                        ' s (last answer: ' +
                        last +
                        '), so the connection was closed. Power-cycle the arena and connect again.'
                );
                log(
                    'the controller never reported ready (' + secs + ', last answer: ' + last + ')'
                );
            } else if (outcome === 'wrong_controller') {
                result.mac = why;
                result.expectedMac = gate.expectMac;
                err = this._wrongControllerError(why, gate.expectMac, true);
                log(
                    'another controller answered (' +
                        (why ? 'MAC ' + why : 'it reports no MAC') +
                        ', expected ' +
                        gate.expectMac +
                        ')'
                );
            } else if (outcome === 'no_reply') {
                result.quietMs = Math.round(monoNow() - gate.heardAt);
                result.error = why || 'no reply';
                err = coded(
                    'ARENA_NO_REPLY',
                    why
                        ? 'The controller could not be read while it was starting up (' + why + ').'
                        : gate.heard
                          ? 'The controller stopped answering while it was starting up. ' +
                            'Check power and USB, then connect again.'
                          : NO_ANSWER_TEXT
                );
                log(
                    'no answer from the controller for ' +
                        (result.quietMs / 1000).toFixed(1) +
                        ' s' +
                        (why ? ' (' + why + ')' : '')
                );
            } else if (lost) {
                err = coded(
                    'ARENA_CONNECTION_LOST',
                    'The connection was lost while the controller was starting up.'
                );
            } else {
                err = coded(
                    'ARENA_CONNECT_CANCELLED',
                    'Connecting was cancelled: disconnected while the controller was starting up.'
                );
            }
            result.code = err.code;
            gate.error = err;
            // The link is closed before the session stops being "starting", so `connected` is
            // never true in between. A port that is still being opened is closed by _open.
            const opening = gate.t0 === null;
            const closing = lost || opening ? Promise.resolve() : this._link.close();
            if (!opening) this._boot = null;
            done();
            closing.then(() => gate.reject(err)); // then the caller may connect again
        }

        // disconnect(), or a lost port.
        _cancelBootGate(lost) {
            if (this._boot) this._finishBootGate(this._boot, 'cancelled', null, !!lost);
            this._bootResult = null;
        }

        // ───────── commands ─────────

        /**
         * Send a command → its reply { status, opcode, payload, ok }. A refusal is a reply.
         * @param {{opcode:number, body:Uint8Array}} command from js/g6/wire.js
         * @param {object} [opts] { timeoutMs, background, quiet, refuse } as in G6Link.send,
         *   silent: not in the command log of the bridge (polls), and
         *   ofRun: from the runner. A Stop or All Off of anyone else cancels a start that is
         *   being prepared.
         */
        send(command, opts) {
            this._assertOutputAllowed('send');
            if (this._opening) return Promise.reject(this._startingError('send'));
            const W = this._wire;
            const isStop = W.isStop(command);
            const ends = isStop || command.opcode === W.OPCODES.ALL_OFF;
            if (this._leaving && !isStop) return Promise.reject(this._leavingError());
            if (ends && !(opts && opts.ofRun)) this._nextRun = null;
            // Counted when queued: see displayCommandCount and stopCount.
            const shows = W.isDisplayCommand(command);
            if (shows) this._displayCommands++;
            if (ends) this._stops++;
            // Asked again when its turn on the wire comes: it can have waited. A Stop
            // overtakes the background lane, and a display that was queued there before it
            // must not start after it.
            const stops = this._stops;
            const refuse = () => {
                if (isStop) return null; // one that was asked for goes out in any case
                const no = opts && opts.refuse ? opts.refuse() : null; // first: it can do things
                if (no) return no;
                if (this.outputInhibited) return this._inhibitedError('send');
                if (this._leaving) return this._leavingError();
                if (shows && opts && opts.background && this._stops !== stops)
                    return coded('ARENA_STOPPED', 'Not sent: the display was stopped meanwhile.');
                return null;
            };
            const p = this._link.send(command, Object.assign({}, opts, { refuse }));
            p.then(
                (reply) => {
                    // Somebody else's upload, or one of ours whose end was lost. Only this
                    // one refusal reaches the caller; the command is not repeated, because a
                    // Stop can have come in between.
                    if (reply.status === W.UPLOAD_STATUS.UPLOAD_OPEN && !this._uploading)
                        this._endLeftoverUpload();
                },
                () => {}
            );
            if (this._bridge && this._bridge.logging && !(opts && opts.silent)) {
                const t = Date.now();
                const p0 = monoNow();
                p.then(
                    (reply) => this._logCommand(command, t, p0, reply, null),
                    (err) => this._logCommand(command, t, p0, null, err)
                );
            }
            return p;
        }

        /** The FicTrac bridge client, or null. */
        get bridge() {
            return this._bridge;
        }

        // One arena_command row of the run log. `head` and `len` are those of the layout
        // that every log has had from the start (length, opcode, arguments; 32, u16 length,
        // bytes for a streamed frame): fictrac-bridge/bridge.py and the log readers parse
        // it. `dt` is from the queueing to the reply.
        _logCommand(command, t, p0, reply, err) {
            const { opcode, body } = command;
            const n = body.length;
            const head =
                opcode === this._wire.OPCODES.STREAM_FRAME
                    ? [opcode, n & 0xff, n >> 8]
                    : [(n + 1) & 0xff, opcode];
            const bytes = head.concat(Array.from(body.subarray(0, 8 - head.length)));
            const len = head.length + n;
            this._bridge.log({
                event: 'arena_command',
                t,
                dt: Math.round(monoNow() - p0),
                len,
                head:
                    bytes.map((b) => b.toString(16).padStart(2, '0')).join(' ') +
                    (len > 8 ? ' …' : ''),
                status: reply ? reply.status : null,
                echo: reply ? reply.opcode : null,
                ok: reply ? reply.ok : null,
                error: err ? err.message || String(err) : null
            });
        }

        get wire() {
            return this._wire;
        }

        /**
         * Display commands queued so far, by anyone. An operation of several steps notes it
         * and sends a Stop of its own only when nobody else changed the display meanwhile.
         */
        get displayCommandCount() {
            return this._displayCommands;
        }

        /** Stops (and All Off) queued so far. Another value later: somebody stopped. */
        get stopCount() {
            return this._stops;
        }

        /** Connections so far. Another value later: not the connection you started on. */
        get connectionCount() {
            return this._connections;
        }

        // ───────── files ─────────

        // For a read or upload of many commands: throws when its connection or its time is
        // over. `perMiBMs` is added to the limit for each MiB once the size is known.
        _watch(what, o) {
            const conn = this._connections;
            const t0 = monoNow();
            return (got, size) => {
                if (this._opening) throw this._startingError('start the ' + what);
                if (!this.connected || this._connections !== conn)
                    throw new Error(what + ' stopped: the connection changed');
                const limit = o.timeoutMs + ((size || 0) / 1048576) * (o.timeoutPerMiBMs || 0);
                if (o.timeoutMs && monoNow() - t0 > limit)
                    throw new Error(what + ' timed out after ' + got + '/' + size + ' bytes');
            };
        }

        /**
         * One file of the card, block by block (G6Wire.readFileBlocks has the rules: it is
         * never put together from two files). Every other command goes between two blocks.
         * @param {number} index pattern number from 1, or the index of a G6Wire.SD_ROOT_FILES
         * @param {object} [opts] { timeoutMs, timeoutPerMiBMs, maxBytes, background,
         *   cancelled(), onProgress(bytesRead, fileSize) }
         * @returns {Promise<Uint8Array>}
         */
        async readPatternFile(index, opts) {
            const o = opts || {};
            const what = 'pattern read';
            const file = await this._wire.readFileBlocks((c, s) => this.send(c, s), index, {
                what,
                maxBytes: o.maxBytes || PATTERN_FILE_MAX_BYTES,
                check: this._watch(what, o),
                cancelled: o.cancelled,
                onProgress: o.onProgress,
                send: { background: !!o.background, silent: true, quiet: true }
            });
            return file.bytes;
        }

        /**
         * The whole card as one ZIP: both manifest files, then every pattern. Byte for byte
         * the archive that the controller once sent itself, so its check sum is the same. A
         * file that is added, deleted, renamed or written during the read ends it with an
         * error. The display must be stopped.
         * @param {object} [opts] { timeoutMs, timeoutPerMiBMs, background,
         *   onProgress(bytesRead, bytesTotal, fileName) }
         * @returns {Promise<Uint8Array>}
         */
        async readSdArchive(opts) {
            if (this._archiveBusy) throw new Error('archive read refused: another one is running');
            this._archiveBusy = true;
            try {
                return await this._readSdArchive(opts || {});
            } finally {
                this._archiveBusy = false;
            }
        }

        async _readSdArchive(o) {
            const W = this._wire;
            const what = 'archive read';
            const lane = { background: !!o.background, silent: true, quiet: true };
            const watch = this._watch(what, o);
            let total = null;
            let done = 0;
            const check = () => watch(done, total);
            const ask = async (command) => {
                check();
                const reply = await this.send(command, lane);
                check();
                return reply;
            };
            const changed = () =>
                new Error(what + ' stopped: the files on the card changed while it was being read');
            let generation = null;
            // The size of one file (a block request for no bytes).
            const sizeOf = async (index, label, optional) => {
                const b = W.decodeBlock(await ask(W.encodeBlockRead(index, 0, 0)));
                if (!b) throw new Error(what + ' failed at ' + label + ': no block reply');
                if (!b.ok) {
                    if (optional && b.status === W.SD_FILE_NOT_FOUND_STATUS) return null;
                    throw new Error(
                        what + ' failed at ' + label + ': ' + (b.message || 'status ' + b.status)
                    );
                }
                if (generation === null) generation = b.generation;
                else if (b.generation !== generation) throw changed();
                if (b.fileSize > PATTERN_FILE_MAX_BYTES)
                    throw new Error(
                        what + ' refused: ' + label + ' is reported as ' + b.fileSize + ' bytes'
                    );
                return b.fileSize;
            };
            // Which files, and how large. A name and the file count carry no generation, so
            // each is asked between two replies that do: a change anywhere ends the read.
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
                const size = await sizeOf(rf.index, rf.name, true);
                if (size !== null) files.push({ index: rf.index, name: rf.name, size });
            }
            const seen = new Set();
            for (let i = 1; i <= count; i++) {
                const size = await sizeOf(i, 'pattern ' + i, false);
                const name = W.decodePatternFilename(await ask(W.encodeGetPatternFilename(i)));
                // A plain file name: it becomes a path in the ZIP.
                if (!name || /[\\/]/.test(name) || name === '.' || name === '..' || seen.has(name))
                    throw new Error(what + ' failed: no usable name for pattern ' + i);
                seen.add(name);
                files.push({ index: i, name: 'patterns/' + name, size });
            }
            if ((await readCount()) !== count) throw changed();
            const sum = files.reduce((n, f) => n + f.size, 0);
            if (sum > SD_ARCHIVE_MAX_BYTES)
                throw new Error(what + ' refused: the card holds ' + sum + ' bytes of files');
            total = sum;
            for (const f of files) {
                const before = done;
                const file = await W.readFileBlocks((c, s) => this.send(c, s), f.index, {
                    what,
                    check,
                    expect: { fileSize: f.size, generation },
                    send: lane,
                    onProgress: (got) => {
                        done = before + got;
                        if (o.onProgress) o.onProgress(done, total, f.name);
                    }
                });
                f.bytes = file.bytes;
            }
            return W.buildSdArchiveZip(files.map((f) => ({ name: f.name, bytes: f.bytes })));
        }

        /**
         * One file to the card (G6Wire.uploadFile has the rules). Until it ends the
         * controller runs only Stop and reads; every other command is refused (status 15).
         * @param {number} target G6Wire.UPLOAD_TARGET_STAGING, UPLOAD_TARGET_PANEL_FIRMWARE,
         *   or the number of the pattern to replace
         * @param {Uint8Array} bytes the whole file
         * @param {object} [opts] { onProgress(bytesSent, size), cancelled() }
         * @returns {Promise<{size, crc32, chunks, resent}>}
         */
        async upload(target, bytes, opts) {
            if (this._uploading) throw new Error('upload refused: another one is running');
            if (!this.connected) throw new Error('upload refused: not connected');
            this._uploading = true;
            const o = opts || {};
            try {
                return await this._wire.uploadFile((c, s) => this.send(c, s), target, bytes, {
                    check: this._watch('upload', o),
                    cancelled: o.cancelled,
                    onProgress: o.onProgress,
                    send: { silent: true, quiet: true }
                });
            } finally {
                this._uploading = false;
            }
        }

        // ───────── runs ─────────

        /** A single trial or a sequence is active. */
        get running() {
            return this._runner.active;
        }

        get runConditionName() {
            return this._runner.conditionName;
        }

        /**
         * One trial; `durationSec` > 0 stops it from here. Ends an active run first.
         * @param {object} a { params (G6Wire.encodeTrialParams), durationSec, conditionName,
         *   onStatus }
         * @returns the controller's reply, or null
         */
        async runTrial(a) {
            (await this._clearFor('run a trial'))();
            return this._runner.start(
                Object.assign({}, a, { onStatus: (s) => this._onRunStatus(s, a.onStatus) })
            );
        }

        /**
         * A whole sequence. Ends an active run first. `a` is the argument of
         * ArenaRunner.runSequence (js/g6/runner.js).
         * @returns {Promise<object>} the summary of the run
         */
        async runSequence(a) {
            (await this._clearFor('run a sequence'))();
            return this._runner.runSequence(
                Object.assign({}, a, { onProgress: (s) => this._onRunStatus(s, a.onProgress) })
            );
        }

        // Ends the active run. A Stop, a disconnect, the interlock, or a newer start while
        // this waits cancels the start that it prepares (code ARENA_RUN_CANCELLED): nothing
        // may start behind a Stop. → a function that throws then; call it right before the start.
        async _clearFor(operation) {
            this._assertOutputAllowed(operation);
            if (this._opening) throw this._startingError(operation);
            if (this._leaving) throw this._leavingError();
            const mine = (this._nextRun = {});
            if (this.running) await this._runner.stop();
            return () => {
                if (this._nextRun !== mine)
                    throw coded(
                        'ARENA_RUN_CANCELLED',
                        'Not started: stopped or replaced before it began.'
                    );
                this._nextRun = null;
            };
        }

        /** Stop the run and the display, and cancel a start that is being prepared. */
        async stop() {
            this._nextRun = null;
            this._assertOutputAllowed('send STOP');
            const r = await this._runner.stop();
            this._emit('state');
            return r;
        }

        // A status of the runner: to the run log of the bridge, to the subscribers, and to
        // the one who started the run.
        _onRunStatus(s, perCall) {
            if (this._bridge && this._bridge.logging) {
                this._bridge.log({ event: 'runner', ...this._loggable(s) });
            }
            this._emit('runstatus', s);
            this._emit('state');
            if (perCall) perCall(s);
        }

        // What the run log keeps of a status (JSON has no Error and no bytes).
        _loggable(s) {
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
                // LED activation: on or off, brightness, millivolts, and its rule
                'on',
                'ledPercent',
                'mv',
                'ledActivation',
                'action' // bridge-lost: 'stopped' | 'continued'
            ];
            for (const k of keys) if (s[k] !== undefined) out[k] = s[k];
            if (s.params && typeof s.params === 'object') out.params = s.params;
            if (s.step && s.step.conditionName) out.condition = s.step.conditionName;
            // The records of the remote control are complete and JSON-safe as they are.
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
            // Why the run ended.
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

    if (typeof module !== 'undefined' && module.exports) module.exports = G6Session;
    else global.G6Session = G6Session;
})(typeof window !== 'undefined' ? window : this);
