/**
 * js/g6/link.js: the Web Serial link between a G6 page and a G6 controller.
 *
 * It opens the port, writes commands as frames, reads frames, gives each reply to the
 * request it answers, and reports a lost connection. It knows the frame (js/g6/frame.js)
 * and, from js/g6/wire.js, how long a command may take and which one is Stop. What a
 * command means is not its business.
 *
 *   const link = new G6Link({ onLog, onError, onDisconnect });
 *   await link.connect();                       // in a click: the browser asks for the port
 *   const reply = await link.send(G6Wire.encodeGetControllerInfo());
 *   // reply: { status, opcode, payload, ok }; a refusal is a reply, not an error
 *
 * ONE COMMAND AT A TIME. The next command is written when the one before is over. Calls
 * wait in two lanes: `{ background: true }` (sweeps, previews) goes only when no other
 * command waits. What is already on the wire is not interrupted.
 *
 * WHICH REPLY IS WHOSE. Every command carries a request number (1 to 255, one more each
 * time, 255 goes to 1, a random start at every open). A reply is the request's own when
 * its number AND its opcode match and no reply was read for it yet. Every other frame is
 * dropped and counted, so a reply that comes after its request was given up cannot answer
 * a later one.
 *   The controller sends at most one reply to a command, and replies in the order the
 * commands ran. So a number is free again when the reply to it, or to a later command,
 * has come; a timeout alone does not free it. The link counts the commands written since
 * a reply was last taken. At 254 (MAX_UNANSWERED) one number is left that no owed reply
 * can have, and it is kept for a STOP: any other command is refused (ARENA_NO_FREE_NUMBER)
 * and the connection ends. A Stop is written with that last number; when it is answered
 * the link goes on, when it is not the connection ends. A number counts as used only when
 * its command is handed to the port: a command refused before that takes none.
 *
 * THE LIFE OF A REQUEST is one object (newRequest) and one function that decides what
 * each event does to it (requestStep, no port and no timer in it). Five events: the port
 * reports the write done, the port reports it failed, the reply is read, the time limit
 * comes, the connection ends. One place acts on the decision (_after). The rules:
 *   - It has its answer when the port has reported the write AND the reply was read, in
 *     either order, both before any other end.
 *   - A write reported as failed ends the request and the connection (ARENA_WRITE_FAILED:
 *     part of the command may have gone out).
 *   - The time limit with the write not reported: ARENA_WRITE_STALLED, the writer is
 *     aborted and the connection ends. With the write reported: "response timeout", and
 *     the connection goes on.
 *   - The connection ends with the write not reported: the writer is aborted, so that the
 *     command does not go out after its caller was told it failed.
 *   - After its end a request takes no event. A request belongs to ITS connection
 *     (generation and writer): nothing it does can touch a later one.
 * So the next command is never written behind one the port still holds.
 *   NOT PROVEN: that aborting the writer keeps the bytes off a real USB port that has
 * stalled. The errors say "not known" for that reason.
 *
 * ERROR CODES (err.code):
 *   ARENA_NOT_SENT        nothing of the command was written
 *   ARENA_NO_FREE_NUMBER  254 commands in a row got no reply; not written, connection ended
 *   ARENA_WRITE_FAILED    the port reported the write as failed; connection ended
 *   ARENA_WRITE_STALLED   the port never reported the write; connection ended
 *   (none)                "response timeout after N ms", "port closed", a read error
 * The codes keep the names of js/arena-link.js: the shared modules read them.
 *
 * OLD INPUT IS FORGOTTEN AT OPEN. A computer can hold about 1 MB of replies nobody read,
 * and one in 255 of them has the number of the next command. open() is done when 20 ms
 * brought no byte (2 s at most); until then the link is not connected. Known limit: a
 * late reply of an old connection with the same number and opcode is unlikely, not
 * impossible.
 *
 * ANY READ ERROR ENDS THE CONNECTION: bytes were lost, and with them perhaps a reply. The
 * port is closed by the same teardown as close(), so that it can be opened again.
 *
 * ONE PORT, ONE TEARDOWN. connect() / open() / reconnect() on a connected link give the
 * port in use; a call made while another is in progress joins it; close() ends all of
 * them. A teardown's port I/O has `closeTimeoutMs` (2 s); a port that has not closed by
 * then is not opened again until it has.
 *
 * WEB SERIAL: Chrome, Edge and Opera on a desktop only; the port chooser needs a click;
 * permission is per origin; one program at a time holds the port; the baud rate means
 * nothing on USB. The read buffer is 1 MiB because Chrome's own (255 bytes) loses bytes.
 *
 * Classic dual-export (window.G6Link + CommonJS). Loading it in Node touches no port.
 */
const G6Link = (function () {
    'use strict';

    const inNode = typeof module !== 'undefined' && !!module.exports;
    const Frame = inNode ? require('./frame.js') : window.G6Frame;
    const Wire = inNode ? require('./wire.js') : window.G6Wire;
    if (!Frame || !Wire)
        throw new Error('js/g6/link.js: load js/g6/frame.js and js/g6/wire.js first');

    const MAX_UNANSWERED = 254; // of 255 numbers: the last one is kept for a Stop
    const BAUD_RATE = 115200; // USB ignores it
    const BUFFER_SIZE = 1 << 20;
    const CLOSE_TIMEOUT_MS = 2000;
    const QUIET_MS = 20; // old input is over when this long brought no byte
    const QUIET_LIMIT_MS = 2000;
    const HEX_LOG_LIMIT = 32; // bytes; longer ones are cut in the log

    // ───────────────────────── small helpers ─────────────────────────

    const hex = (bytes) => Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join(' ');

    // A command or a reply in the log, in the order of the wire: the opcode, then the rest.
    function hexDump(first, rest) {
        const n = first.length + rest.length;
        return n > HEX_LOG_LIMIT
            ? hex(first) + ' ' + hex(rest.subarray(0, 16)) + ' … (' + n + ' bytes)'
            : (hex(first) + ' ' + hex(rest)).trim();
    }

    // The text of a debug frame (UTF-8, one line).
    function debugText(body) {
        try {
            return new TextDecoder().decode(body);
        } catch (_) {
            return '(' + body.length + ' bytes)';
        }
    }

    // What went wrong, as text. Never throws, whatever was thrown at us.
    function causeText(e) {
        try {
            return (e && e.message) || String(e);
        } catch (_) {
            return 'unknown error';
        }
    }

    function linkError(code, message, cause) {
        const err = new Error(message);
        if (code) err.code = code;
        if (cause !== undefined) err.cause = cause;
        return err;
    }

    // The rejection of a command that never reached the wire.
    const notSent = (message, cause) => linkError('ARENA_NOT_SENT', message, cause);

    // USB identity of a SerialPort, or null when the browser exposes none.
    function portInfo(port) {
        try {
            const i = port && typeof port.getInfo === 'function' ? port.getInfo() : null;
            if (!i || (i.usbVendorId == null && i.usbProductId == null)) return null;
            return { usbVendorId: i.usbVendorId, usbProductId: i.usbProductId };
        } catch (_) {
            return null;
        }
    }
    // With no remembered identity any port matches (the caller then checks that there is
    // only one).
    function infoMatches(info, want) {
        if (!want) return true;
        return (
            !!info &&
            info.usbVendorId === want.usbVendorId &&
            info.usbProductId === want.usbProductId
        );
    }
    function describeInfo(info) {
        if (!info) return 'any USB serial device';
        const h = (n) => (n == null ? '?' : '0x' + n.toString(16).padStart(4, '0'));
        return 'VID ' + h(info.usbVendorId) + ' PID ' + h(info.usbProductId);
    }

    // ───────────────────────── the life of one request ─────────────────────────

    // What is known of a request is three facts: write, answer, over. `spec` adds its
    // number, opcode, time limit, and the connection it belongs to.
    function newRequest(spec) {
        return Object.assign(
            {
                write: 'owed', // the port's word on the write: 'owed' | 'reported' | 'failed'
                answer: null, // the reply that was read for it
                over: false,
                timer: null
            },
            spec
        );
    }

    /**
     * One event in the life of a request. Total: it has an answer for every event in
     * every state, and it does not throw.
     * @param {object} req the request's facts (newRequest); changed here
     * @param {object} ev { type: 'written' } | { type: 'writeFailed', error } |
     *   { type: 'reply', reply } | { type: 'deadline' } | { type: 'connectionEnd', error }
     * @returns {object|null} null: the request goes on. Else its end:
     *   { reply } or { error }, with dropPortQueue (what the port still holds of the
     *   command must not go out) and endConnection (nothing more may be written on this
     *   connection).
     */
    function requestStep(req, ev) {
        if (req.over) return null;
        const end = (how) => {
            req.over = true;
            return Object.assign({ dropPortQueue: false, endConnection: false }, how);
        };
        const cmd = '(cmd 0x' + Number(req.opcode).toString(16) + ')';
        switch (ev.type) {
            case 'written':
                req.write = 'reported';
                return req.answer ? end({ reply: req.answer }) : null;
            case 'reply':
                if (req.answer) return null; // one reply for a command
                req.answer = ev.reply;
                return req.write === 'reported' ? end({ reply: req.answer }) : null;
            case 'writeFailed':
                req.write = 'failed';
                return end({
                    error: linkError(
                        'ARENA_WRITE_FAILED',
                        'the write failed (' +
                            causeText(ev.error) +
                            (req.answer
                                ? '), though a reply came for the command: the port is not trusted further'
                                : '): whether part of the command reached the controller is not known'),
                        ev.error
                    ),
                    endConnection: true
                });
            case 'deadline':
                if (req.write === 'owed') {
                    return end({
                        error: linkError(
                            'ARENA_WRITE_STALLED',
                            req.answer
                                ? 'a reply came for the command ' +
                                      cmd +
                                      ', but the port did not report the command as written within ' +
                                      req.timeoutMs +
                                      ' ms: the reply is not taken as its answer, and whether the ' +
                                      'command reaches the controller is not known'
                                : 'the port did not take the command within ' +
                                      req.timeoutMs +
                                      ' ms ' +
                                      cmd +
                                      ': whether it reaches the controller is not known'
                        ),
                        dropPortQueue: true,
                        endConnection: true
                    });
                }
                return end({
                    error: new Error('response timeout after ' + req.timeoutMs + ' ms ' + cmd)
                });
            case 'connectionEnd':
                if (req.write === 'owed') {
                    return end({
                        error: req.answer
                            ? linkError(
                                  'ARENA_WRITE_STALLED',
                                  'the connection ended before the port reported the command as written ' +
                                      cmd +
                                      ': the reply that came is not taken as its answer (' +
                                      causeText(ev.error) +
                                      ')',
                                  ev.error
                              )
                            : ev.error,
                        dropPortQueue: true
                    });
                }
                return end({ error: ev.error });
            default:
                return null;
        }
    }

    // ───────────────────────── the link ─────────────────────────

    class G6Link {
        /**
         * @param {object} [options]
         * @param {function():void}       [options.onDisconnect] the connection was lost (not after close())
         * @param {function(Error):void}  [options.onError]      why, before onDisconnect
         * @param {function(string):void} [options.onLog]        one line of trace
         * @param {number}                [options.closeTimeoutMs=2000] limit for the port I/O of a teardown
         */
        constructor(options) {
            const o = options || {};
            this._onDisconnect = o.onDisconnect || null;
            this._onError = o.onError || null;
            this._onLog = o.onLog || null;
            this._closeTimeoutMs = o.closeTimeoutMs > 0 ? o.closeTimeoutMs : CLOSE_TIMEOUT_MS;

            // The port: chosen (`_port`), opened by this link (`_openPort`: one open, one
            // close), its USB identity for reconnect(), its two stream locks.
            this._port = null;
            this._openPort = null;
            this._portInfo = null;
            this._reader = null;
            this._writer = null;
            this._readLoopPromise = null;
            this._stuckPorts = new WeakSet(); // their close has not settled: not opened again

            // The connection. `_gen` is its generation: it moves on at close() and when a
            // connection is lost. Commands, requests and attempts to open belong to one.
            this._gen = 0;
            this._connected = false;
            this._closing = false;
            this._draining = false; // open() is still dropping old input
            this._opening = null; // the connect() / open() / reconnect() in progress
            this._closePromise = null; // the teardown in progress
            this._closeIsLoss = false; // …and whether it is the one of a lost connection

            // Commands: two lanes of waiting ones, the job on the wire, its request.
            this._lanes = { fg: [], bg: [] };
            this._busy = null;
            this._inflight = null;
            this._reqNo = 0; // of the last command handed to the port
            this._unanswered = 0; // commands written since a reply was last taken

            // Receiving.
            this._frames = Frame.replyReader();
            this._rxAt = 0;
            this._dropped = 0; // frames that answered no request in flight

            this._handleSerialDisconnect = this._handleSerialDisconnect.bind(this);
        }

        static isSupported() {
            return typeof navigator !== 'undefined' && !!navigator.serial;
        }

        get connected() {
            return this._connected && !this._draining;
        }

        get port() {
            return this._port;
        }

        /** Commands not yet settled: waiting in each lane, and whether one is on the wire. */
        get pending() {
            return {
                foreground: this._lanes.fg.length,
                background: this._lanes.bg.length,
                inFlight: !!this._busy
            };
        }

        /** Commands written since a reply was last taken, and frames dropped since the page loaded. */
        get counts() {
            return { unanswered: this._unanswered, droppedFrames: this._dropped };
        }

        // A callback of the page must not be able to break the link: what it throws stays
        // here.
        _call(fn, arg) {
            if (!fn) return;
            try {
                fn(arg);
            } catch (e) {
                if (typeof console !== 'undefined') console.error('G6Link: a callback threw', e);
            }
        }

        _log(...parts) {
            this._call(this._onLog, parts.join(' '));
        }

        _assertSupported() {
            if (!G6Link.isSupported()) {
                throw new Error(
                    'Web Serial API unavailable — use a Chromium-based browser ' +
                        '(Chrome / Edge / Opera) on desktop.'
                );
            }
        }

        // ───────── choosing and opening a port ─────────

        /**
         * Show the browser's port chooser and remember the choice. Must be called from a
         * click. Refused while a port is open or being opened (close() first).
         */
        async requestPort(options) {
            this._assertSupported();
            this._assertNoPortInUse();
            return this._choosePort(options, false);
        }

        _assertNoPortInUse() {
            if (this._connected || this._opening) {
                throw new Error(
                    'G6Link.requestPort: a port is open or being opened — close it first'
                );
            }
        }

        // `own`: the caller is connect(), which is the open in progress itself.
        async _choosePort(options, own) {
            const gen = this._gen;
            const picked = await navigator.serial.requestPort(options || {});
            await this._closed(); // a teardown still running would clear the new port
            this._assertSame(gen, 'requestPort', 'the port was being chosen');
            if (!own) this._assertNoPortInUse();
            this._port = picked;
            return picked;
        }

        // close() was called since `gen` was noted: the attempt that noted it is over.
        _assertSame(gen, what, when) {
            if (gen !== this._gen) throw new Error('G6Link.' + what + ': closed while ' + when);
        }

        // One connect() / open() / reconnect() at a time: a second caller gets the one in
        // progress (a promise for the port).
        _exclusive(start) {
            if (this._opening) return this._opening;
            const p = start(); // an async function: the chooser is called in this turn
            const done = () => {
                if (this._opening === p) this._opening = null;
            };
            this._opening = p;
            p.then(done, done);
            return p;
        }

        /** Open the chosen port. Nothing to do on a connected link. */
        async open(opts) {
            this._assertSupported();
            if (this._connected && !this._opening) return;
            await this._exclusive(() => this._open(opts));
        }

        /** requestPort(), then open(). Must run in a click. → the port */
        async connect(opts) {
            this._assertSupported();
            if (this._connected && !this._opening) return this._port;
            return this._exclusive(async () => {
                const o = opts || {};
                await this._choosePort(o.filters ? { filters: o.filters } : undefined, true);
                return this._open(o);
            });
        }

        // A port that this link opened and will not use, or holds from before: closed
        // within the close limit. → whether it has closed.
        _closePort(port) {
            return this._withinCloseLimit(
                Promise.resolve()
                    .then(() => port.close())
                    .catch(() => {
                        /* never opened, or already closed */
                    }),
                port
            );
        }

        async _open(opts) {
            const gen = this._gen;
            await this._closed();
            this._assertSame(gen, 'open', 'the port was about to be opened');
            const port = this._port;
            if (!port) {
                throw new Error('No port selected — call requestPort() first (in a user gesture).');
            }
            if (this._connected) return port;
            if (this._stuckPorts.has(port)) {
                throw new Error(
                    'That serial port has not closed yet and cannot be opened again. ' +
                        'Replug the controller or reload the page, then connect again.'
                );
            }
            await port.open({
                baudRate: (opts && opts.baudRate) || BAUD_RATE,
                bufferSize: (opts && opts.bufferSize) || BUFFER_SIZE
            });
            if (this._port !== port || gen !== this._gen) {
                await this._closePort(port); // closed meanwhile: nobody else would close it
                throw new Error('G6Link.open: closed while the port was opening');
            }
            this._portInfo = portInfo(port);

            // The two stream locks. When one cannot be taken the open is rolled back: a
            // port with a locked stream does not close.
            let writer = null;
            let reader = null;
            try {
                writer = port.writable.getWriter();
                reader = port.readable.getReader();
            } catch (err) {
                for (const lock of [writer, reader]) {
                    try {
                        if (lock) lock.releaseLock();
                    } catch (_) {
                        /* best effort */
                    }
                }
                await this._closePort(port);
                throw err;
            }
            this._writer = writer;
            this._reader = reader;
            this._openPort = port;
            this._frames = Frame.replyReader();
            this._reqNo = 1 + Math.floor(Math.random() * 255);
            this._unanswered = 0;
            this._closing = false;
            this._connected = true;
            navigator.serial.addEventListener('disconnect', this._handleSerialDisconnect);
            this._readLoopPromise = this._readLoop(reader);

            this._draining = true;
            try {
                await this._forgetOldInput(reader);
            } finally {
                this._draining = false;
            }
            this._assertSame(gen, 'open', 'old input was read'); // or a read error came
            this._frames.reset(); // half an old reply: its rest cannot finish it now
            this._log('-- connected');
            return port;
        }

        // Resolves when QUIET_MS brought no byte, or after QUIET_LIMIT_MS. What comes
        // meanwhile answers no request, so _receive drops and counts it.
        async _forgetOldInput(reader) {
            const start = Date.now();
            const before = this._dropped;
            this._rxAt = start;
            for (;;) {
                await new Promise((resolve) => setTimeout(resolve, 5));
                if (this._reader !== reader) return; // the connection ended: _open sees it
                const now = Date.now();
                if (now - this._rxAt >= QUIET_MS) break;
                if (now - start >= QUIET_LIMIT_MS) {
                    this._log(
                        '-- the controller did not stop sending for ' +
                            QUIET_LIMIT_MS +
                            ' ms after the port opened: old input may still arrive'
                    );
                    break;
                }
            }
            if (this._dropped > before)
                this._log('-- dropped ' + (this._dropped - before) + ' old frame(s) at the open');
        }

        /**
         * Open the controller again WITHOUT a click, from the ports already granted: after
         * a restart (0x01) or a lost connection it comes back as a new port with the same
         * USB identity. The port used before is tried first, then granted ports with the
         * same VID and PID. Those name a product, not a unit: two or more that match are
         * refused unless `allowAmbiguous`, and the caller checks the controller's MAC
         * (0xC2) in any case.
         * @param {object} [opts] { timeoutMs=10000, pollMs=500, allowAmbiguous=false }
         * @returns {Promise<SerialPort>}
         */
        async reconnect(opts) {
            this._assertSupported();
            if (this._connected && !this._opening) return this._port;
            return this._exclusive(() => this._reconnect(opts || {}));
        }

        async _reconnect(opts) {
            const gen = this._gen;
            const stopIfClosed = () =>
                this._assertSame(gen, 'reconnect', 'the port was being looked for');
            await this._closed(); // then `_port` is what the teardown left
            stopIfClosed();
            const timeoutMs = opts.timeoutMs > 0 ? opts.timeoutMs : 10000;
            const pollMs = opts.pollMs > 0 ? opts.pollMs : 500;
            const want = this._portInfo;
            const old = this._port;
            const gaveUp = new Set(); // ports whose close was given up here: not closed twice
            const deadline = Date.now() + timeoutMs;
            let lastErr = null;
            for (;;) {
                let granted = [];
                try {
                    granted = await navigator.serial.getPorts();
                } catch (e) {
                    lastErr = e;
                }
                stopIfClosed();
                const usable = (p) => !!p && !this._stuckPorts.has(p); // asked on every round
                const matching = granted.filter(
                    (p) => p !== old && usable(p) && infoMatches(portInfo(p), want)
                );
                if (matching.length > 1 && !opts.allowAmbiguous) {
                    throw new Error(
                        'reconnect: ' +
                            matching.length +
                            ' granted ports match ' +
                            describeInfo(want) +
                            ' — ambiguous, pick the port manually'
                    );
                }
                for (const p of (usable(old) ? [old] : []).concat(matching)) {
                    try {
                        // The port of a device that vanished can still be open for the
                        // browser: closed before it is opened.
                        if (!gaveUp.has(p) && !(await this._closePort(p))) gaveUp.add(p);
                        stopIfClosed();
                        this._port = p;
                        await this._open(opts);
                        this._log(
                            '-- reconnected' + (p === old ? ' (same port)' : ' (re-enumerated)')
                        );
                        return p;
                    } catch (e) {
                        if (gen !== this._gen) throw e; // closed meanwhile: no retry
                        lastErr = e;
                        this._port = old;
                    }
                }
                if (Date.now() >= deadline) {
                    throw new Error(
                        'reconnect: no granted port came back within ' +
                            timeoutMs +
                            ' ms' +
                            (lastErr ? ' (' + causeText(lastErr) + ')' : '') +
                            ' — connect manually'
                    );
                }
                await new Promise((r) => setTimeout(r, pollMs));
                stopIfClosed();
            }
        }

        // ───────── sending ─────────

        /**
         * Write a command and resolve with its reply { status, opcode, payload, ok }.
         * @param {{opcode:number, body:Uint8Array}} command from js/g6/wire.js
         * @param {object} [opts]
         * @param {number}  [opts.timeoutMs] time limit; left out: by opcode (Wire.timeoutFor)
         * @param {boolean} [opts.background=false] only when no other command waits
         * @param {boolean} [opts.quiet=false] no log line for it and its reply
         * @param {function} [opts.refuse] asked right before the command is written: an
         *   Error it returns rejects the command, which is then not sent
         */
        send(command, opts) {
            if (!this._usable()) return Promise.reject(notSent('G6Link.send: not connected'));
            const o = opts || {};
            const job = { command, opts: o, gen: this._gen };
            return new Promise((resolve, reject) => {
                job.resolve = resolve;
                job.reject = reject;
                (o.background ? this._lanes.bg : this._lanes.fg).push(job);
                this._pump();
            });
        }

        // May a command go on the wire? Not from the moment close() is called or the
        // connection fails: the writer is still there while the reader is being cancelled.
        _usable() {
            return !!this._writer && this.connected && !this._closing;
        }

        // Start the next waiting command when none is on the wire. The caller is settled
        // first and the next command starts a microtask later, so a caller sees its reply
        // before anything else goes out.
        _pump() {
            if (this._busy) return;
            const job = this._lanes.fg.shift() || this._lanes.bg.shift();
            if (!job) return;
            this._busy = job;
            const next = () =>
                Promise.resolve().then(() => {
                    if (this._busy !== job) return; // a job of an earlier connection
                    this._busy = null;
                    this._pump();
                });
            // Inside a promise, so that an error thrown on the way settles the command too.
            new Promise((go) => go(this._sendOne(job))).then(
                (reply) => {
                    job.resolve(reply);
                    next();
                },
                (err) => {
                    job.reject(err);
                    next();
                }
            );
        }

        // → a promise that settles when the command is over (requestStep).
        _sendOne({ command, opts, gen }) {
            if (!this._usable() || gen !== this._gen) {
                return Promise.reject(notSent('G6Link.send: not connected'));
            }
            const refused = opts.refuse ? opts.refuse() : null;
            if (refused) {
                refused.notSent = true;
                throw refused;
            }
            if (
                this._unanswered >= MAX_UNANSWERED &&
                !(this._unanswered === MAX_UNANSWERED && Wire.isStop(command))
            ) {
                const err = this._noFreeNumber('this command was not sent');
                this._failConnection(err, true);
                return Promise.reject(err);
            }
            const reqNo = (this._reqNo % 255) + 1;
            let wire;
            try {
                wire = Frame.commandFrame(command, reqNo);
            } catch (err) {
                return Promise.reject(notSent('G6Link.send: ' + causeText(err), err));
            }
            const timeoutMs = opts.timeoutMs > 0 ? opts.timeoutMs : Wire.timeoutFor(command.opcode);
            const writer = this._writer;
            const req = newRequest({ reqNo, opcode: command.opcode, timeoutMs, gen, writer });
            req.quiet = !!opts.quiet;
            const done = new Promise((resolve, reject) => {
                req.resolve = resolve;
                req.reject = reject;
            });
            // In flight before the write, so that a very fast reply finds it. The time
            // limit covers the write too.
            this._inflight = req;
            req.timer = setTimeout(() => this._after(req, { type: 'deadline' }), timeoutMs);
            this._reqNo = reqNo;
            this._unanswered++;
            let written;
            try {
                written = Promise.resolve(writer.write(wire));
            } catch (err) {
                written = Promise.reject(err);
            }
            written.then(
                () => this._after(req, { type: 'written' }),
                (error) => this._after(req, { type: 'writeFailed', error })
            );
            if (!req.quiet) this._log('->', hexDump([command.opcode], command.body));
            return done;
        }

        _noFreeNumber(what) {
            return linkError(
                'ARENA_NO_FREE_NUMBER',
                'the controller answered none of the last ' +
                    this._unanswered +
                    ' commands: no request number is free, so ' +
                    what +
                    '. The connection is ended; connect again.'
            );
        }

        // One event in the life of a request, and what follows from it. This is the ONLY
        // place where a request is settled, where the port's queue is dropped, and where
        // a request ends its connection: its own, never a later one.
        _after(req, ev) {
            const end = requestStep(req, ev);
            if (!end) return;
            clearTimeout(req.timer);
            if (this._inflight === req) this._inflight = null;
            if (end.dropPortQueue) this._dropQueuedWrite(req.writer, end.error);
            if (end.reply) req.resolve(end.reply);
            else req.reject(end.error);
            if (req.gen !== this._gen) return;
            if (end.endConnection) this._failConnection(end.error, true);
            // The last number was used (a Stop) and is now owed a reply as well.
            else if (end.error && this._unanswered > MAX_UNANSWERED)
                this._failConnection(this._noFreeNumber('nothing more can be sent'), true);
        }

        // What the port still holds of a command must not go out later.
        _dropQueuedWrite(writer, why) {
            try {
                const done = writer.abort(why);
                if (done && typeof done.catch === 'function') done.catch(() => {});
            } catch (_) {
                /* it cannot be aborted: closing the port is what is left */
            }
        }

        // ───────── receiving ─────────

        // Bound to ITS reader: the loop of an earlier connection can still wait for a
        // read, and neither its bytes nor its error belong to the one that came after.
        async _readLoop(reader) {
            let err;
            try {
                for (;;) {
                    const { value, done } = await reader.read();
                    if (this._reader !== reader) return;
                    if (done) {
                        err = new Error('the serial read stream ended');
                        break;
                    }
                    if (value && value.length) this._receive(value);
                }
            } catch (e) {
                err = e || new Error('serial read error');
            }
            if (this._reader !== reader) return;
            this._failConnection(err, true);
        }

        _receive(chunk) {
            this._rxAt = Date.now();
            // Counted and logged in one line per chunk, never one line each: the page
            // shows every line.
            let stray = 0;
            let unsolicited = 0;
            for (const got of this._frames.feed(chunk)) {
                if (got.stray) {
                    stray += got.stray;
                    continue;
                }
                if (got.unasked) {
                    if (got.unasked.kind === Frame.UNASKED_DEBUG_TEXT)
                        this._log('  dbg ' + debugText(got.unasked.body));
                    continue;
                }
                const { reply, reqNo } = got;
                const req = this._inflight;
                if (!req || req.answer || reqNo !== req.reqNo || reply.opcode !== req.opcode) {
                    unsolicited++;
                    this._dropped++;
                    continue;
                }
                this._unanswered = 0; // this reply, and so every one before it, has come
                this._after(req, { type: 'reply', reply });
                if (!req.quiet)
                    this._log('  <-', hexDump([reply.opcode, reply.status], reply.payload));
            }
            if (stray) this._log('  !! ignored ' + stray + ' stray byte(s)');
            if (unsolicited) this._log('  !! dropped ' + unsolicited + ' unsolicited frame(s)');
        }

        // ───────── the end of a connection ─────────

        /**
         * Close the port. Safe to call at any time: it also ends a connect() or
         * reconnect() in progress. A call while a close is in progress gets that one.
         */
        close() {
            this._gen++;
            if (this._closePromise && !this._closeIsLoss) return this._closePromise;
            return this._startTeardown(null);
        }

        // Resolves when no teardown is in progress.
        async _closed() {
            while (this._closePromise) await this._closePromise;
        }

        // A lost connection: a read error, a failed or stalled write, no free request
        // number, the device unplugged. Nothing to do when there is none. The link is
        // unusable when this returns; its port is closed by the teardown.
        _failConnection(err, reportError) {
            if (!this._connected) return;
            this._gen++;
            this._startTeardown({ err });
            this._log('-- connection lost:', causeText(err));
            if (reportError) this._call(this._onError, err);
            this._call(this._onDisconnect);
        }

        // navigator.serial 'disconnect'. Ignored only when it is surely about another
        // port: some browsers send it without saying which.
        _handleSerialDisconnect(event) {
            const target = event && event.target;
            const isPort = typeof SerialPort !== 'undefined' && target instanceof SerialPort;
            if (this._port && isPort && target !== this._port) return;
            this._failConnection(new Error('port disconnected'), false);
        }

        // For close() (`lost` null) or a lost connection ({ err }). Its state changes
        // happen before this returns. A close() during the teardown of a lost connection
        // runs after it, never beside it.
        _startTeardown(lost) {
            const prev = this._closePromise;
            const run = prev ? prev.then(() => this._teardown(lost)) : this._teardown(lost);
            const done = () => {
                if (this._closePromise === p) this._closePromise = null;
            };
            const p = run.then(done, done);
            this._closePromise = p;
            this._closeIsLoss = !!lost;
            return p;
        }

        // The ONE teardown: no command goes out from its first line on, the request in
        // flight and every waiting command are rejected, the streams are released and the
        // port is closed. A port left open could not be opened again. After a lost
        // connection the port object stays known (reconnect() tries it first).
        async _teardown(lost) {
            const wasConnected = this._connected;
            this._closing = true;
            this._connected = false;
            if (G6Link.isSupported())
                navigator.serial.removeEventListener('disconnect', this._handleSerialDisconnect);
            const error = lost ? lost.err : new Error('port closed');
            if (this._inflight) this._after(this._inflight, { type: 'connectionEnd', error });
            this._busy = null;
            const why = lost ? 'connection lost' : 'port closed';
            for (const lane of [this._lanes.fg, this._lanes.bg])
                while (lane.length)
                    lane.shift().reject(notSent('G6Link: not connected (' + why + ')'));

            // The port I/O works on its own references: when it is given up below it goes
            // on in the background and must not touch a later connection.
            const reader = this._reader;
            const writer = this._writer;
            const loop = this._readLoopPromise;
            const port = this._openPort;
            this._openPort = null;
            this._reader = null;
            this._writer = null;
            this._readLoopPromise = null;
            const io = (async () => {
                // Each step is best effort: the streams of a lost port have failed.
                const quietly = async (fn) => {
                    try {
                        await fn();
                    } catch (_) {
                        /* the next step all the same */
                    }
                };
                if (reader) {
                    await quietly(() => reader.cancel());
                    await quietly(() => reader.releaseLock());
                }
                if (writer) await quietly(() => writer.releaseLock());
                await quietly(() => loop);
                if (port) await quietly(() => port.close());
            })();
            await this._withinCloseLimit(io, port);
            if (!lost) this._port = null;
            this._closing = false;
            if (wasConnected && !lost) this._log('-- disconnected');
        }

        // Wait for `io` (it never rejects), but not longer than the close limit: a close
        // that never settles must not hold every later connect. Given up: `port` is not
        // opened again until that I/O has settled. → whether it finished in time.
        async _withinCloseLimit(io, port) {
            let timer = null;
            const gaveUp = await Promise.race([
                io.then(() => false),
                new Promise((resolve) => {
                    timer = setTimeout(() => resolve(true), this._closeTimeoutMs);
                })
            ]);
            clearTimeout(timer);
            if (gaveUp && port) {
                this._stuckPorts.add(port);
                io.then(() => this._stuckPorts.delete(port));
                this._log(
                    '-- the port did not close within ' +
                        this._closeTimeoutMs +
                        ' ms: given up, choose the port again'
                );
            }
            return !gaveUp;
        }
    }

    // For the tests only (the browser file has one name, G6Link).
    if (inNode) Object.assign(G6Link, { requestStep, newRequest, MAX_UNANSWERED });
    return G6Link;
})();

if (typeof module !== 'undefined' && module.exports) module.exports = G6Link;
if (typeof window !== 'undefined') window.G6Link = G6Link;
