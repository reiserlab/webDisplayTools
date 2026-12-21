/**
 * arena-link.js — Web Serial transport for the G6 Arena controller.
 *
 * Talks to the G6 Arena controller (Teensy 4.1) over its USB-CDC serial port.
 * This module is pure transport: it opens the port, runs a background reader
 * that de-frames the byte stream into length-prefixed frames, correlates each
 * response with the request that is waiting for it, and surfaces disconnects.
 * It has minimal protocol knowledge — only the length-prefix framing (first
 * byte = number of bytes that follow) and the echo_cmd byte used to correlate
 * a reply with its request. Build request bytes and decode response payloads
 * with js/arena-wire-g6.js.
 *
 *   const link = new ArenaLink({ onDisconnect: () => {...} });
 *   await link.requestPort();        // inside a user gesture (click)
 *   await link.open();               // baudRate defaults to 115200
 *   const frame = await link.send(ArenaWireG6.encodeGetControllerInfo());
 *   const info  = ArenaWireG6.decodeControllerInfo(ArenaWireG6.decodeResponse(frame));
 *
 * Correlation model — SINGLE-FLIGHT + echo-verified:
 *   The handoff requires correlating responses by echo_cmd. This protocol has
 *   no request id and can send the same opcode twice, so echo matching alone
 *   can't disambiguate two identical in-flight commands. We therefore serialize
 *   sends (only one outstanding at a time; concurrent send() calls queue) AND
 *   verify that the response's echo_cmd matches the in-flight request's opcode
 *   before resolving — a mismatch is surfaced as a desync rather than silently
 *   resolving the wrong request. On timeout the rx buffer is flushed so a late
 *   reply can't be mis-matched to the next request. This is a deliberate
 *   divergence from the reference scripts/web-serial/main.js, which resolves the
 *   oldest pending await regardless of echo (fine for its one-shot button UI,
 *   too loose for the shared substrate the runner will build on).
 *
 * Two lanes: a send with `{ background: true }` (connect-time sweeps, thumbnail
 *   fetches) waits while any foreground send is queued, so a user command never
 *   queues behind a sweep. FIFO within each lane. Nothing on the wire is
 *   preempted: a request already in flight (a bulk read included) finishes first.
 *
 * A request belongs to its connection: send() on a link that is closed, closing
 *   or lost is refused at once, and when a connection ends (close() or a lost
 *   port) the request in flight and every queued request are rejected. Nothing
 *   queued for one connection is written on the next. A request that is rejected
 *   before any byte of it was written (refused at once, still queued when the
 *   connection ended, or its write failed) carries the code ARENA_NOT_SENT: the
 *   controller never saw it. A request that was written and then lost its reply
 *   (timeout, close, lost port) does not.
 *
 * One teardown, with a limit: close() and a lost connection run the same
 *   teardown, which closes the port. Its port I/O gets `closeTimeoutMs` (2 s);
 *   a port whose close has not settled by then is not opened again, and not
 *   closed a second time, until it has.
 *
 * One port at a time: connect() / open() / reconnect() on a link that is
 *   connected return the port in use (no chooser), and a call made while
 *   another one is in progress joins it. requestPort() is refused in both
 *   cases. The port in use is never replaced before it is closed.
 *
 * Any serial read error ends the connection (a BreakError too: bytes were lost,
 *   and with no request id in the replies the stream cannot be trusted again).
 *   The port is closed, so the caller can open it again.
 *
 * Gotchas (from the reference README — all still apply):
 *   - Web Serial is Chromium-only (Chrome / Edge / Opera / Brave / Arc) on a
 *     desktop OS. Firefox and Safari do NOT implement navigator.serial — gate
 *     UI on ArenaLink.isSupported().
 *   - requestPort() must run inside a user gesture (e.g. a click handler).
 *   - Permissions are per-origin: opening from file:// and from an http origin
 *     prompts the port chooser separately for each.
 *   - baudRate is meaningless on USB CDC — the controller honors any value.
 *     115200 is a conventional placeholder.
 *   - Only one process can hold the port. Close pio device monitor / dwfpy /
 *     other terminals before connecting.
 *   - open() asks for a 1 MiB read buffer (`bufferSize`). Chrome's default is
 *     255 bytes, and with it a fast bulk stream (0x84 file / 0x8A archive) loses
 *     bytes or ends in "Break received" on macOS: bench 2026-10-07, an 81 KB
 *     pattern arrived 901 bytes short and the read waited out its timeout.
 *     With 1 MiB the same file arrives complete in ~9 ms.
 *   - DEBUG_SERIAL firmware builds interleave diagnostic text on the same pipe;
 *     a stray byte is treated as a frame length and can stall the parser behind
 *     a bogus length. The single-flight timeout (which flushes the rx buffer) is
 *     the resync: the request times out, the buffer clears, the next command
 *     starts clean. Prefer a non-DEBUG_SERIAL build for interactive use.
 *
 * Browser-global + Node CommonJS export, mirroring js/crc.js / js/arena-wire-g6.js.
 * No ES `export` keyword (a top-level `export` would break plain `<script src=>`
 * loading). Browser callers load via `<script src="js/arena-link.js">` and read
 * `window.ArenaLink`. Loading in Node is safe (navigator is only touched inside
 * methods); isSupported() simply returns false there.
 */

const ArenaLink = (function () {
    'use strict';

    const DEFAULT_BAUD_RATE = 115200; // ignored by USB CDC; conventional placeholder
    const DEFAULT_TIMEOUT_MS = 500; // controller replies in well under 1 ms
    const DEFAULT_BUFFER_SIZE = 1 << 20; // Web Serial read buffer (Chrome default 255 B loses bulk bytes)
    const LATE_REPLY_MS = 5000; // a reply this long after its request timed out is late, not a desync
    const CLOSE_TIMEOUT_MS = 2000; // a reader cancel or port close that has not settled by then is given up
    const ORPHAN_BULK_MS = 3000; // how long a rejected bulk read's header and body are still expected
    const DEFAULT_BULK_IDLE_MS = 5000; // a bulk body that stops arriving for this long has lost bytes
    const HEX_LOG_LIMIT = 32; // truncate longer payloads in the trace log

    const hex = (bytes) =>
        Array.from(bytes)
            .map((b) => b.toString(16).padStart(2, '0'))
            .join(' ');

    // USB identity of a SerialPort ({usbVendorId, usbProductId}) or null when the
    // browser exposes nothing (Bluetooth / virtual ports, old Chromium).
    function portInfo(port) {
        try {
            const i = port && typeof port.getInfo === 'function' ? port.getInfo() : null;
            if (!i || (i.usbVendorId == null && i.usbProductId == null)) return null;
            return { usbVendorId: i.usbVendorId, usbProductId: i.usbProductId };
        } catch (_) {
            return null;
        }
    }
    // A granted port matches when both ids equal the remembered ones; with no
    // remembered identity ANY port matches (the caller's ambiguity check applies).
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

    // The rejection of a request that never reached the wire (see the header).
    function notSent(message, cause) {
        const e = new Error(message);
        e.code = 'ARENA_NOT_SENT';
        if (cause) {
            if (cause.name) e.name = cause.name;
            e.cause = cause;
        }
        return e;
    }

    // Truncate long payloads (e.g. future stream frames) so the log stays readable.
    const hexDump = (bytes) =>
        bytes.length > HEX_LOG_LIMIT
            ? hex(bytes.subarray(0, 16)) + ' … (' + bytes.length + ' bytes)'
            : hex(bytes);

    class ArenaLink {
        /**
         * @param {object} [options]
         * @param {function():void}        [options.onDisconnect] device unplugged / port lost
         * @param {function(Error):void}   [options.onError]      background read-loop error
         * @param {function(string):void}  [options.onLog]        line-oriented trace log
         * @param {number}                 [options.closeTimeoutMs=2000] limit for the port I/O of a teardown
         */
        constructor(options) {
            options = options || {};
            this._onDisconnect = options.onDisconnect || null;
            this._onError = options.onError || null;
            this._onLog = options.onLog || null;

            this._port = null;
            this._reader = null;
            this._writer = null;
            this._readLoopPromise = null;
            this._connected = false;
            this._closing = false;
            this._closePromise = null; // a teardown in progress (open/connect/reconnect wait for it)
            this._closeIsLoss = false; // …and whether it is the one of a lost connection
            this._closeTimeoutMs =
                options.closeTimeoutMs > 0 ? options.closeTimeoutMs : CLOSE_TIMEOUT_MS;
            // The port this link has open: open() sets it, and the teardown that ends that
            // connection takes it and closes it. One open, one close.
            this._openPort = null;
            // The connect() / open() / reconnect() in progress (a promise for the port),
            // or null. A second call joins it: two of them would share `_port`.
            this._opening = null;
            // Ports whose teardown was given up (their close has not settled): not opened
            // again until it has.
            this._stuckPorts = new WeakSet();
            // The connection generation. It ends at close() and at a lost connection; a
            // request belongs to the generation it was queued in and is never written in
            // another one (a command for the old connection must not reach the next one).
            // A connect() / open() / reconnect() notes it too: a close() while it still
            // chooses, looks for or opens its port ends that attempt (see _closedSince).
            this._gen = 0;

            // Accumulator for incoming bytes — complete [length, ...] frames are
            // pulled off the front as they arrive.
            this._rxBuf = new Uint8Array(0);
            // The single outstanding request, or null. Shape:
            // { expectedCmd, resolve, reject, timer, bulkInit? }. Single-flight: there is
            // never more than one.
            this._inflight = null;
            // Active bulk-read state (set while receiving raw bytes for 0x84). When
            // non-null, _consumeIncoming routes bytes here instead of frame-parsing.
            // Shape: { remaining, total, chunks, resolve, reject, timer, deadline, idleMs }
            this._bulkRead = null;
            // Opcodes sent as bulk reads on this link. An ok header of one of them that
            // arrives when no bulk read waits for it still has its file body behind it.
            this._bulkCmds = new Set();
            // Requests that timed out a moment ago: opcode → time until which a reply to it
            // is a LATE reply, dropped, and not a desync of the request then in flight.
            this._lateUntil = new Map();
            // A bulk read rejected before its header arrived still gets its header and
            // body: until this time, the next header of a bulk opcode is that orphan.
            this._orphanBulkUntil = 0;
            // Serializes concurrent send() callers into one-at-a-time requests:
            // two FIFO lanes, the foreground one always served first (see _pump).
            this._lanes = { fg: [], bg: [] };
            this._busy = null; // the job on the wire, or null

            // Bind so add/removeEventListener share one reference.
            this._handleSerialDisconnect = this._handleSerialDisconnect.bind(this);
        }

        /** Feature-detect: Web Serial is Chromium-desktop only. */
        static isSupported() {
            return typeof navigator !== 'undefined' && !!navigator.serial;
        }

        get connected() {
            return this._connected;
        }

        get port() {
            return this._port;
        }

        _log() {
            if (this._onLog) this._onLog(Array.prototype.join.call(arguments, ' '));
        }

        _assertSupported() {
            if (!ArenaLink.isSupported()) {
                throw new Error(
                    'Web Serial API unavailable — use a Chromium-based browser ' +
                        '(Chrome / Edge / Opera) on desktop.'
                );
            }
        }

        /**
         * Prompt the OS serial-port chooser and remember the selection. MUST be
         * called from a user gesture (click). Optional `options` is passed
         * straight to navigator.serial.requestPort() (e.g. { filters }).
         * Refused, before the chooser, while the link is connected or a port is being
         * opened: the port in use is not replaced (close() first).
         */
        async requestPort(options) {
            this._assertSupported();
            if (this._connected || this._opening) {
                throw new Error(
                    'ArenaLink.requestPort: a port is open or being opened — close it first'
                );
            }
            return this._choosePort(options, false);
        }

        // `own`: the caller is connect(), which is the open in progress itself.
        async _choosePort(options, own) {
            const gen = this._gen;
            const picked = await navigator.serial.requestPort(options || {});
            await this._closed(); // a teardown still running would clear the new port
            // close() while the chooser was up: the selection is dropped. A standalone
            // requestPort() whose chooser was still up when another call connected, or
            // began to: the port in use is not replaced.
            this._closedSince(gen, 'requestPort', 'the port was being chosen');
            if (!own && (this._connected || this._opening)) {
                throw new Error(
                    'ArenaLink.requestPort: a port is open or being opened — close it first'
                );
            }
            this._port = picked;
            return this._port;
        }

        // close() was called since `gen` was noted: the attempt that noted it is over.
        _closedSince(gen, what, when) {
            if (gen === this._gen) return;
            throw new Error('ArenaLink.' + what + ': closed while ' + when);
        }

        // One connect() / open() / reconnect() at a time: `start` runs unless one is in
        // progress, and then the caller gets that one (a promise for the port).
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

        /**
         * Open the selected port and start the background reader. On a link that is
         * connected it does nothing; while a port is being opened it joins that open.
         * @param {object} [opts]
         * @param {number} [opts.baudRate=115200]
         * @param {number} [opts.bufferSize=1048576] Web Serial read buffer, bytes
         */
        async open(opts) {
            this._assertSupported();
            if (this._connected) return;
            await this._exclusive(() => this._open(opts));
        }

        // A close() from here on ends the attempt (the generation moves on): no port is
        // opened, and one that was opening is closed again.
        async _open(opts) {
            const gen = this._gen;
            await this._closed();
            this._closedSince(gen, 'open', 'the port was about to be opened');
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

            const baudRate = (opts && opts.baudRate) || DEFAULT_BAUD_RATE;
            const bufferSize = (opts && opts.bufferSize) || DEFAULT_BUFFER_SIZE;
            await port.open({ baudRate, bufferSize });
            // close() was called while the port was opening (it forgot the port): the
            // port must not stay open with nobody to close it.
            if (this._port !== port || gen !== this._gen) {
                await this._withinCloseLimit(
                    Promise.resolve()
                        .then(() => port.close())
                        .catch(() => {
                            /* best-effort */
                        }),
                    port
                );
                throw new Error('ArenaLink.open: closed while the port was opening');
            }
            // Remember the USB identity (VID/PID — all Web Serial exposes) so
            // reconnect() can find this device among the granted ports after a
            // firmware reset re-enumerates it.
            this._portInfo = portInfo(port);

            // Take the two stream locks. One that cannot be taken (or anything else that
            // fails before the link is connected) rolls the open back completely: a lock
            // already taken is released (a port with a locked stream does not close), then
            // the port is closed, within the close limit like every close. Nothing of a
            // failed open is left: no lock, no open port, no writer or reader on the link.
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
                        /* best-effort */
                    }
                }
                await this._withinCloseLimit(
                    Promise.resolve()
                        .then(() => port.close())
                        .catch(() => {
                            /* best-effort */
                        }),
                    port
                );
                throw err;
            }
            this._writer = writer;
            this._reader = reader;

            this._openPort = port;
            this._rxBuf = new Uint8Array(0);
            this._closing = false;
            this._connected = true;

            // Surface the device being physically unplugged.
            navigator.serial.addEventListener('disconnect', this._handleSerialDisconnect);

            this._readLoopPromise = this._readLoop(this._reader);
            this._log('-- connected');
            return port;
        }

        /**
         * Convenience: requestPort() then open(). Must run in a user gesture. On a link
         * that is connected it resolves with the port in use, without the chooser; while
         * a connect() / open() / reconnect() is in progress it joins that one.
         */
        async connect(opts) {
            this._assertSupported();
            if (this._connected) return this._port;
            return this._exclusive(async () => {
                opts = opts || {};
                await this._choosePort(opts.filters ? { filters: opts.filters } : undefined, true);
                return this._open(opts);
            });
        }

        /**
         * Re-open the controller WITHOUT a user gesture, from the ports the user
         * has already granted (navigator.serial.getPorts()). For unattended
         * recovery after SYSTEM_RESET (0x01) / a soak-harness fault (fw #50):
         * the Teensy re-enumerates, so the old SerialPort object is usually dead
         * and the device comes back as a new granted port with the same VID/PID.
         *
         * Candidate order: the previously used SerialPort object first (no
         * re-enumeration happened), then granted ports whose getInfo() matches
         * the remembered VID/PID. VID/PID names a PRODUCT, not a unit — with two
         * or more matching granted ports the call refuses (ambiguous) unless
         * `allowAmbiguous`; callers should verify the controller's MAC via 0xC2
         * afterwards regardless. Polls until `timeoutMs` (default 10 s) so the
         * ~1–3 s re-enumeration window is covered.
         * @param {object} [opts] {timeoutMs=10000, pollMs=500, allowAmbiguous=false, baudRate}
         * @returns {Promise<SerialPort>} the port now open
         */
        async reconnect(opts) {
            this._assertSupported();
            if (this._connected) return this._port;
            return this._exclusive(() => this._reconnect(opts || {}));
        }

        async _reconnect(opts) {
            // A close() from here on ends the search: no further round, no close or open
            // of a candidate, and the port stays forgotten (close() forgets it, and this
            // search does not bring one back).
            const gen = this._gen;
            const stopIfClosed = () =>
                this._closedSince(gen, 'reconnect', 'the port was being looked for');
            await this._closed(); // then `_port` below is what the teardown left
            stopIfClosed();
            const timeoutMs = opts.timeoutMs > 0 ? opts.timeoutMs : 10000;
            const pollMs = opts.pollMs > 0 ? opts.pollMs : 500;
            const want = this._portInfo || null;
            const old = this._port;
            // Ports whose close this call gave up on: never closed a second time, also not
            // once that close has settled (they are then opened as they are).
            const gaveUp = new Set();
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
                // A port whose close has not settled is no candidate: asked on EVERY
                // round, the port used before included (its close can time out here).
                const usable = (p) => !!p && !this._stuckPorts.has(p);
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
                const candidates = (usable(old) ? [old] : []).concat(matching);
                for (const p of candidates) {
                    try {
                        // A port whose device vanished may still be "open" from
                        // the OS's point of view — release it before re-opening.
                        // (Within the close limit: a close that does not settle marks the
                        // port, and it is no candidate until that close has settled.)
                        if (!gaveUp.has(p)) {
                            const closed = await this._withinCloseLimit(
                                Promise.resolve()
                                    .then(() => p.close())
                                    .catch(() => {
                                        /* already closed / never opened */
                                    }),
                                p
                            );
                            if (!closed) gaveUp.add(p);
                        }
                        stopIfClosed();
                        this._port = p;
                        await this._open(opts);
                        this._log(
                            '-- reconnected' + (p === old ? ' (same port)' : ' (re-enumerated)')
                        );
                        return p;
                    } catch (e) {
                        if (gen !== this._gen) throw e; // closed meanwhile: no other candidate, no retry
                        lastErr = e;
                        this._port = old;
                    }
                }
                if (Date.now() >= deadline) {
                    throw new Error(
                        'reconnect: no granted port came back within ' +
                            timeoutMs +
                            ' ms' +
                            (lastErr ? ' (' + (lastErr.message || lastErr) + ')' : '') +
                            ' — connect manually'
                    );
                }
                await new Promise((r) => setTimeout(r, pollMs));
                stopIfClosed();
            }
        }

        /**
         * Write a request and resolve with the correlated response FRAME
         * (Uint8Array, including the length byte — pass it straight to
         * ArenaWireG6.decodeResponse). Concurrent calls are serialized
         * (single-flight). Rejects on write error, timeout, echo desync, or
         * disconnect.
         * @param {Uint8Array|number[]} bytes request frame
         * @param {object} [opts]
         * @param {number} [opts.timeoutMs=500]
         * @param {number} [opts.expectedCmd] response echo_cmd to correlate on;
         *   defaults to bytes[1]. A stream frame ([0x32, len_lo, len_hi, ...])
         *   carries its opcode at byte 0 (byte 1 is a length), so pass 0x32.
         * @param {boolean} [opts.background=false] queue in the background lane:
         *   sent only when no foreground send is waiting (sweeps, prefetches).
         * @param {boolean} [opts.quiet=false] no trace-log line for this request and its
         *   reply (a poll sent several times a second whose caller logs the changes).
         * @returns {Promise<Uint8Array>}
         */
        send(bytes, opts) {
            return this._enqueue((gen) => this._sendOne(bytes, opts, gen), opts, 'send');
        }

        /**
         * Requests not yet settled: { foreground, background } still queued and
         * whether one is on the wire (`inFlight`). For diagnostics and tests.
         */
        get pending() {
            return {
                foreground: this._lanes.fg.length,
                background: this._lanes.bg.length,
                inFlight: !!this._busy
            };
        }

        // Queue `run` (a (gen) => Promise) in its lane; resolves/rejects with it. Refused
        // at once when the link is not usable (closed, closing, lost): a request queued
        // then would wait for the NEXT connection.
        _enqueue(run, opts, what) {
            if (!this._usable()) {
                return Promise.reject(notSent('ArenaLink.' + what + ': not connected'));
            }
            const gen = this._gen;
            const lane = opts && opts.background ? this._lanes.bg : this._lanes.fg;
            return new Promise((resolve, reject) => {
                lane.push({ run: () => run(gen), resolve, reject });
                this._pump();
            });
        }

        // May a request go on the wire? Not from the moment close() is called (or the
        // connection fails): the writer stays there while the reader is being cancelled,
        // and a request written in that window reached the controller during teardown.
        _usable() {
            return !!this._writer && this._connected && !this._closing;
        }

        // The end of a connection (close() or a lost port): every request still queued,
        // in both lanes, is rejected now, and the generation moves on, so a request of
        // this connection that is still on its way to the writer is never written (the
        // generation moved on when the end began: in close(), in _failConnection).
        _endGeneration(why) {
            this._busy = null;
            for (const lane of [this._lanes.fg, this._lanes.bg]) {
                while (lane.length) {
                    lane.shift().reject(notSent('ArenaLink: not connected (' + why + ')'));
                }
            }
        }

        // Start the next queued request when none is in flight: foreground lane
        // first, so a user command waits for at most the one request on the wire.
        _pump() {
            if (this._busy) return;
            const job = this._lanes.fg.shift() || this._lanes.bg.shift();
            if (!job) return;
            this._busy = job;
            // Settle the caller first and start the next request a microtask later,
            // so a caller sees its reply before anything else goes on the wire (the
            // order the old single promise chain gave). A job of an earlier connection
            // that settles late does not start anything.
            const next = () =>
                Promise.resolve().then(() => {
                    if (this._busy !== job) return;
                    this._busy = null;
                    this._pump();
                });
            let p;
            try {
                p = Promise.resolve(job.run());
            } catch (err) {
                p = Promise.reject(err);
            }
            p.then(
                (v) => {
                    job.resolve(v);
                    next();
                },
                (err) => {
                    job.reject(err);
                    next();
                }
            );
        }

        /**
         * Send a request and receive the raw bulk data that the firmware streams
         * after its standard response header. Designed for 0x84 get-pattern-file:
         * the firmware sends [length, 0, echo, size_b0..b7] as a normal response
         * frame, then writes `size` raw bytes directly to the transport without
         * framing. This method handles both the framed header and the raw bytes,
         * returning a Promise<Uint8Array> that resolves to the complete file data.
         *
         * @param {Uint8Array|number[]} bytes request frame
         * @param {object} [opts]
         * @param {number} [opts.timeoutMs=30000] applies to both header and data phases
         * @param {number} [opts.idleTimeoutMs=5000] data phase: reject when no byte
         *   arrives for this long (the stream lost bytes) instead of waiting out timeoutMs
         * @param {boolean} [opts.background=false] queue in the background lane (see send)
         * @returns {Promise<Uint8Array>}
         */
        sendBulkRead(bytes, opts) {
            return this._enqueue(
                (gen) => this._sendOneBulkRead(bytes, opts, gen),
                opts,
                'sendBulkRead'
            );
        }

        async _sendOneBulkRead(bytes, opts, gen) {
            if (!this._usable() || gen !== this._gen) {
                throw notSent('ArenaLink.sendBulkRead: not connected');
            }
            const timeoutMs = (opts && opts.timeoutMs) || 30000;
            const idleMs = (opts && opts.idleTimeoutMs) || DEFAULT_BULK_IDLE_MS;
            const payload = bytes instanceof Uint8Array ? bytes : Uint8Array.from(bytes);
            const expectedCmd = opts && opts.expectedCmd != null ? opts.expectedCmd : payload[1];
            this._bulkCmds.add(expectedCmd);

            // Create the data promise now so bulkInit can hold its resolve/reject.
            let dataResolve, dataReject;
            const dataPromise = new Promise((res, rej) => {
                dataResolve = res;
                dataReject = rej;
            });

            // A read that fails at its header never hands this promise to the caller: its
            // rejection must not surface as an unhandled one.
            dataPromise.catch(() => {});

            // Wait for the header frame. The inflight entry carries bulkInit so
            // _consumeIncoming switches to bulk-drain mode atomically when the
            // header arrives, before any file bytes can be misread as frames.
            const headerPromise = new Promise((resolve, reject) => {
                const entry = {
                    expectedCmd,
                    resolve,
                    reject,
                    timer: null,
                    bulkInit: { timeoutMs, idleMs, dataResolve, dataReject }
                };
                entry.timer = setTimeout(() => {
                    if (this._inflight !== entry) return;
                    this._inflight = null;
                    this._rxBuf = new Uint8Array(0);
                    dataReject(new Error('bulk-read header timeout after ' + timeoutMs + ' ms'));
                    reject(new Error('bulk-read header timeout after ' + timeoutMs + ' ms'));
                }, timeoutMs);
                this._inflight = entry;
            });

            this._log('->', hexDump(payload));
            // As in _sendOne: the write is raced against the header promise, so a write
            // that stalls ends with its request (the timeout, a close, a lost port) and the
            // caller is not left pending after its connection has ended.
            const settled = headerPromise.then(
                () => undefined,
                () => undefined
            );
            const entry = this._inflight;
            try {
                await Promise.race([this._writer.write(payload), settled]);
            } catch (err) {
                if (this._inflight === entry) {
                    clearTimeout(entry.timer);
                    this._inflight = null;
                }
                dataReject(err);
                throw notSent((err && err.message) || String(err), err); // the write failed
            }

            // Wait for _consumeIncoming to resolve the header and set up _bulkRead.
            await headerPromise;

            // Return the data promise — resolves with Uint8Array when all file bytes
            // arrive, or rejects on timeout/error. The send queue stays occupied
            // until the download finishes.
            return dataPromise;
        }

        // Drain `chunk` into the active _bulkRead accumulator. Returns the number of
        // bytes consumed. If remaining reaches 0, resolves the data promise.
        _drainToBulk(chunk) {
            const br = this._bulkRead;
            if (!br || br.remaining <= 0) return 0;
            const take = Math.min(chunk.length, br.remaining);
            if (take > 0 && !br.discard) br.chunks.push(chunk.slice(0, take));
            br.remaining -= take;
            if (br.remaining > 0 && take > 0) this._armBulkTimer(br); // still arriving
            if (br.remaining <= 0) {
                clearTimeout(br.timer);
                this._bulkRead = null;
                let total = 0;
                for (const c of br.chunks) total += c.length;
                const out = new Uint8Array(total);
                let off = 0;
                for (const c of br.chunks) {
                    out.set(c, off);
                    off += c.length;
                }
                br.resolve(out);
            }
            return take;
        }

        // (Re)start the bulk body's timer: fire after `idleMs` without a byte
        // (bytes were lost — fail fast, the queue behind it is waiting) or at the
        // overall deadline, whichever comes first. Called on every chunk.
        _armBulkTimer(br) {
            clearTimeout(br.timer);
            const left = Math.max(0, br.deadline - Date.now());
            const stalled = left > br.idleMs;
            br.timer = setTimeout(
                () => {
                    if (this._bulkRead !== br) return;
                    this._bulkRead = null;
                    this._rxBuf = new Uint8Array(0); // a partial body must not be read as frames
                    const got = br.total - br.remaining;
                    br.reject(
                        new Error(
                            stalled
                                ? 'bulk-read data stalled: got ' +
                                      got +
                                      '/' +
                                      br.total +
                                      ' bytes, none for ' +
                                      br.idleMs +
                                      ' ms'
                                : 'bulk-read data timeout: got ' + got + '/' + br.total + ' bytes'
                        )
                    );
                },
                stalled ? br.idleMs : left
            );
        }

        async _sendOne(bytes, opts, gen) {
            if (!this._usable() || gen !== this._gen) {
                throw notSent('ArenaLink.send: not connected');
            }
            const timeoutMs = (opts && opts.timeoutMs) || DEFAULT_TIMEOUT_MS;
            const payload = bytes instanceof Uint8Array ? bytes : Uint8Array.from(bytes);
            // Binary commands are [length, cmd, ...] so the cmd is byte 1; a
            // stream frame is [0x32, len_lo, len_hi, ...] so its opcode is byte 0.
            // Let callers override which echo_cmd to correlate the reply on.
            const expectedCmd = opts && opts.expectedCmd != null ? opts.expectedCmd : payload[1];

            // Park the await BEFORE writing so a very fast reply can't arrive
            // before its promise exists. The executor runs synchronously, so
            // `_inflight` is set before we write.
            let entry = null;
            const respPromise = new Promise((resolve, reject) => {
                entry = {
                    expectedCmd,
                    resolve,
                    reject,
                    timer: null,
                    quiet: !!(opts && opts.quiet)
                };
                entry.timer = setTimeout(() => {
                    if (this._inflight !== entry) return;
                    this._inflight = null;
                    // Flush partial/late bytes so a tardy reply can't be
                    // mis-matched to the NEXT request.
                    this._rxBuf = new Uint8Array(0);
                    if (expectedCmd !== undefined)
                        this._lateUntil.set(expectedCmd, Date.now() + LATE_REPLY_MS);
                    reject(
                        new Error(
                            'response timeout after ' +
                                timeoutMs +
                                ' ms (cmd 0x' +
                                (expectedCmd === undefined ? '??' : expectedCmd.toString(16)) +
                                ')'
                        )
                    );
                }, timeoutMs);
                this._inflight = entry;
            });

            if (!entry.quiet) this._log('->', hexDump(payload));
            // The deadline covers the WRITE too: a stalled USB write (host stack
            // wedged, device half-gone) used to leave the caller pending forever
            // while the response timer fired into the void. Race the write against
            // the response promise — if the timer wins, the write is abandoned and
            // the caller sees the ordinary timeout rejection.
            const settled = respPromise.then(
                () => undefined,
                () => undefined
            );
            try {
                await Promise.race([this._writer.write(payload), settled]);
            } catch (err) {
                if (this._inflight === entry) {
                    clearTimeout(entry.timer);
                    this._inflight = null;
                }
                throw notSent((err && err.message) || String(err), err); // the write failed
            }
            return respPromise;
        }

        /**
         * Drop any buffered, unparsed RX bytes. Used after a QUIET PERIOD in the
         * fw #50 fault lifecycle: with no request id on the wire, a late reply to
         * an earlier 0x70 can otherwise be taken as the answer to the next probe.
         * Only meaningful when nothing is in flight; a pending request keeps its
         * timer. Returns the number of bytes discarded.
         */
        flushRx() {
            const n = this._rxBuf.length;
            this._rxBuf = new Uint8Array(0);
            if (n) this._log('-- flushed ' + n + ' stale rx byte(s)');
            return n;
        }

        /**
         * Close the port and tear down I/O. Safe to call when already closed. A call
         * while a close is in progress returns that same teardown: it awaits the
         * reader's cancellation and then clears reader, writer and port, so a second
         * one, or an open() that did not wait for it, would have its NEW reader and
         * writer cleared by the old teardown (a link that says connected and cannot send).
         */
        close() {
            // The generation ends NOW, at every call (also one that returns the teardown
            // in progress or waits behind one): a connect() / reconnect() that still
            // chooses, looks for or opens its port sees it and gives up.
            this._gen++;
            if (this._closePromise && !this._closeIsLoss) return this._closePromise;
            return this._startTeardown(null);
        }

        // Resolves when no teardown (close() or a lost connection) is in progress.
        async _closed() {
            while (this._closePromise) await this._closePromise;
        }

        // Start the teardown: for close() (`lost` null) or for a lost connection (`lost`
        // = { err }). The state changes of _teardown happen before this returns. A
        // close() that is called while the port of a lost connection is still being
        // closed runs after it, never beside it.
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

        // The ONE teardown, for close() and for a lost connection: no request can be
        // sent from its first line on, the request in flight and every queued request
        // are rejected, then reader and writer are released and the port is CLOSED (a
        // port left open cannot be opened again: the next Connect then fails with "The
        // port is already open" until the page is reloaded or the device is unplugged).
        // After a lost connection the port object stays known (reconnect() tries it
        // first); after close() it is forgotten.
        async _teardown(lost) {
            const wasConnected = this._connected;
            this._closing = true;
            this._connected = false;
            if (ArenaLink.isSupported()) {
                navigator.serial.removeEventListener('disconnect', this._handleSerialDisconnect);
            }
            this._rejectInflight(lost ? lost.err : new Error('port closed'));
            this._endGeneration(lost ? 'connection lost' : 'port closed');

            // The port I/O of this teardown, on its own references: when it is given up
            // below it goes on in the background and must not touch a later connection.
            const reader = this._reader;
            const writer = this._writer;
            const loop = this._readLoopPromise;
            // The teardown that ends a connection closes the port that connection opened
            // (`_openPort`, whatever `_port` is by now). It takes that job HERE, once: the
            // I/O below closes the port it was given even when its reader's cancel settles
            // after the limit, and a later teardown (a close() after a lost connection)
            // neither closes it again nor beside this one.
            const port = this._openPort;
            const closesPort = !!port;
            this._openPort = null;
            this._reader = null;
            this._writer = null;
            this._readLoopPromise = null;
            this._rxBuf = new Uint8Array(0);
            // `_lateUntil` and `_orphanBulkUntil` are NOT cleared here, on purpose: a
            // controller that did not reset still sends what it owed the old connection
            // (the reply to a request that timed out, the header and body of a bulk read
            // nobody waits for), and after a quick reconnect that arrives on the new one.
            // Both marks run out by themselves (LATE_REPLY_MS, ORPHAN_BULK_MS). Kept, the
            // worst case is a download that times out; cleared, a bulk read on the new
            // connection would be answered with the OLD file (the header names no file).
            const io = (async () => {
                if (reader) {
                    try {
                        await reader.cancel();
                    } catch (_) {
                        /* best-effort (the stream of a lost port is errored) */
                    }
                    try {
                        reader.releaseLock();
                    } catch (_) {
                        /* already released */
                    }
                }
                try {
                    if (writer) writer.releaseLock();
                } catch (_) {
                    /* best-effort */
                }
                try {
                    if (loop) await loop;
                } catch (_) {
                    /* read loop ended */
                }
                try {
                    if (closesPort) await port.close();
                } catch (_) {
                    /* best-effort: already closed when the device was unplugged */
                }
            })();
            await this._withinCloseLimit(io, closesPort ? port : null);
            if (!lost) this._port = null;
            this._closing = false;
            if (wasConnected && !lost) this._log('-- disconnected');
        }

        // Wait for `io` (port I/O of a teardown; it never rejects), but not longer than
        // the close limit: a reader cancel or a port close that never settles (a wedged
        // USB stack) must not keep close(), and every connect() after it, waiting
        // forever. Given up: `port` is not opened again until that I/O has settled (if it
        // ever does). Resolves true when it finished in time.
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

        // ───────────────────────── internals ─────────────────────────

        // Append a chunk and pull every complete [length, ...] frame off the
        // front. With single-flight, a complete frame belongs to the one
        // outstanding request — but only if its echo_cmd matches. Same framing as
        // the firmware's SerialManager / NetworkManager: first byte = count of
        // bytes that follow.
        //
        // When _bulkRead is active (after a 0x84 response header), bytes are
        // routed directly to the bulk accumulator without frame parsing.
        _consumeIncoming(chunk) {
            // Fast path: bulk-read mode — drain raw bytes without frame parsing.
            if (this._bulkRead) {
                const taken = this._drainToBulk(chunk);
                // Bytes after the end of the body are frames again: the reply to the
                // next request can arrive in the same chunk as the last bytes of a body
                // that is being skipped (the request behind it was already sent). Parse
                // them now; left in the buffer they would wait for another chunk, and
                // that reply would time out. (The body ended, so `_bulkRead` is null.)
                if (taken < chunk.length && !this._bulkRead) {
                    this._consumeIncoming(chunk.slice(taken));
                }
                return;
            }

            const merged = new Uint8Array(this._rxBuf.length + chunk.length);
            merged.set(this._rxBuf, 0);
            merged.set(chunk, this._rxBuf.length);
            this._rxBuf = merged;

            // Stray bytes are COUNTED and reported in one line per chunk, never one log line
            // each: a file body read as frames is tens of thousands of them, and the Studio
            // writes every log line into the page (it froze: issue 311, 2026-12-18).
            let runts = 0;
            let unsolicited = 0;
            const report = () => {
                if (runts) this._log('  !! ignored ' + runts + ' stray byte(s)');
                if (unsolicited) this._log('  !! dropped ' + unsolicited + ' unsolicited frame(s)');
                runts = unsolicited = 0;
            };
            while (this._rxBuf.length >= 1) {
                const claimedLen = this._rxBuf[0];
                const totalNeeded = 1 + claimedLen;
                if (this._rxBuf.length < totalNeeded) break;

                // A real response is [len>=2, status, echo_cmd, ...]. Anything shorter is
                // stray bytes (e.g. DEBUG noise): skip the whole run of them in one step.
                if (claimedLen < 2) {
                    let at = 0;
                    const buf = this._rxBuf;
                    while (at < buf.length && buf[at] < 2 && at + buf[at] < buf.length) {
                        at += 1 + buf[at];
                        runts++;
                    }
                    this._rxBuf = buf.slice(at);
                    continue;
                }

                // Independent copy so the resolved frame doesn't alias rxBuf.
                const frame = this._rxBuf.slice(0, totalNeeded);
                this._rxBuf = this._rxBuf.slice(totalNeeded);

                const entry = this._inflight;

                // The ok header of a bulk read that nobody waits for any more (it was
                // rejected by a late reply to an earlier request, or it timed out): its
                // file body follows. Swallow the body as raw bytes; read as frames it is
                // garbage that can also answer the next request by accident. The request
                // in flight, if any, stays in flight: its own reply comes after the body.
                if (
                    this._bulkCmds.has(frame[2]) &&
                    frame[1] === 0 &&
                    frame.length >= 11 &&
                    (Date.now() < this._orphanBulkUntil ||
                        !(entry && entry.bulkInit && entry.expectedCmd === frame[2]))
                ) {
                    this._orphanBulkUntil = 0;
                    const size =
                        (frame[3] | (frame[4] << 8) | (frame[5] << 16) | (frame[6] << 24)) >>> 0;
                    report();
                    this._log('  !! bulk header nobody waits for, skipping its ' + size + ' bytes');
                    if (size > 0) {
                        const noop = () => {};
                        this._bulkRead = {
                            remaining: size,
                            total: size,
                            chunks: [],
                            discard: true,
                            resolve: noop,
                            reject: noop,
                            timer: null,
                            deadline: Date.now() + 30000,
                            idleMs: DEFAULT_BULK_IDLE_MS
                        };
                        this._armBulkTimer(this._bulkRead);
                        const rest = this._rxBuf;
                        this._rxBuf = new Uint8Array(0);
                        if (rest.length > 0) {
                            const taken = this._drainToBulk(rest);
                            if (taken < rest.length) this._consumeIncoming(rest.slice(taken));
                        }
                        return;
                    }
                    continue;
                }

                // The reply to a quiet request is not traced (its caller logs what changed).
                if (!(entry && entry.quiet && frame[2] === entry.expectedCmd)) {
                    this._log('  <-', hexDump(frame));
                }

                if (!entry) {
                    // No request is waiting — late/unsolicited frame.
                    unsolicited++;
                    this._lateUntil.delete(frame[2]); // the late reply came: the next one is not late
                    continue;
                }

                const echoCmd = frame[2];
                if (echoCmd !== entry.expectedCmd && this._lateUntil.get(echoCmd) > Date.now()) {
                    // The reply to a request that timed out a moment ago (a controller busy
                    // with its SD card right after a reset answers late). It is not the
                    // answer to the request in flight, and not a desync: drop it, keep waiting.
                    this._lateUntil.delete(echoCmd);
                    this._log('  !! late reply to 0x' + echoCmd.toString(16) + ', dropped');
                    continue;
                }
                if (echoCmd !== entry.expectedCmd) {
                    // Response opcode doesn't match the in-flight request: a
                    // host/firmware desync. Surface it rather than hide it.
                    clearTimeout(entry.timer);
                    this._inflight = null;
                    if (entry.bulkInit) {
                        entry.bulkInit.dataReject(new Error('desync during bulk-read header'));
                        this._orphanBulkUntil = Date.now() + ORPHAN_BULK_MS; // its header and body still come
                    }
                    const desync = new Error(
                        'response echo 0x' +
                            echoCmd.toString(16) +
                            ' does not match in-flight request 0x' +
                            (entry.expectedCmd === undefined
                                ? '??'
                                : entry.expectedCmd.toString(16)) +
                            ' (desync)'
                    );
                    // For a caller that must tell "a frame came, the wrong one" from "nothing
                    // came" (the session's boot gate).
                    desync.code = 'ARENA_LINK_DESYNC';
                    entry.reject(desync);
                    continue;
                }

                clearTimeout(entry.timer);
                this._inflight = null;

                // For bulk-read requests: atomically switch to bulk-drain mode
                // before resolving so no file bytes can be misread as frames.
                if (entry.bulkInit) {
                    const status = frame[1];
                    if (status !== 0 || frame.length < 11) {
                        entry.bulkInit.dataReject(
                            new Error('get-pattern-file error: status=' + status)
                        );
                        entry.resolve(frame);
                        continue;
                    }
                    // Extract lower 32 bits of the uint64 LE file size (upper 4 = 0 for <4 GB files).
                    const sz =
                        (frame[3] | (frame[4] << 8) | (frame[5] << 16) | (frame[6] << 24)) >>> 0;
                    if (sz === 0) {
                        entry.bulkInit.dataResolve(new Uint8Array(0));
                        entry.resolve(frame);
                        continue;
                    }
                    // Set up bulk drain: overall deadline timeoutMs from now, and
                    // an idle limit re-armed on every chunk (_armBulkTimer).
                    const bi = entry.bulkInit;
                    this._bulkRead = {
                        remaining: sz,
                        total: sz,
                        chunks: [],
                        resolve: bi.dataResolve,
                        reject: bi.dataReject,
                        timer: null,
                        deadline: Date.now() + bi.timeoutMs,
                        idleMs: bi.idleMs || DEFAULT_BULK_IDLE_MS
                    };
                    this._armBulkTimer(this._bulkRead);
                    // Drain any file bytes that already arrived with the header frame.
                    const leftover = this._rxBuf;
                    this._rxBuf = new Uint8Array(0);
                    entry.resolve(frame);
                    report();
                    if (leftover.length > 0) this._drainToBulk(leftover);
                    return; // bulk mode active — stop frame parsing
                }

                entry.resolve(frame);
            }
            report();
        }

        // Bound to ITS reader: the loop of a connection whose teardown was given up may
        // still be parked on a read, and neither its bytes nor its error belong to the
        // connection that came after it.
        // ANY read error ends the connection, a BreakError (bytes were lost) as much as a
        // NetworkError (the device is gone): the replies carry no request id, so after
        // lost bytes nothing that arrives can be matched to a request again. Nothing is
        // read after the error: the request in flight and the queued ones are rejected,
        // the port is closed (the shared teardown), and the caller connects again. A
        // stream that ends while the link is connected is the same case.
        async _readLoop(reader) {
            let err;
            try {
                for (;;) {
                    const { value, done } = await reader.read();
                    if (this._reader !== reader) return; // teardown, or an earlier connection
                    if (done) {
                        err = new Error('the serial read stream ended');
                        break;
                    }
                    if (value && value.length) this._consumeIncoming(value);
                }
            } catch (e) {
                err = e || new Error('serial read error');
            }
            if (this._closing || !this._connected || this._reader !== reader) return;
            this._failConnection(err, true);
        }

        _rejectInflight(err) {
            if (this._inflight) {
                clearTimeout(this._inflight.timer);
                const entry = this._inflight;
                this._inflight = null;
                if (entry.bulkInit) {
                    const base = err && err.message ? err.message : String(err);
                    entry.bulkInit.dataReject(
                        new Error(base + ' — bulk download aborted before header (0 bytes)')
                    );
                }
                entry.reject(err);
            }
            if (this._bulkRead) {
                clearTimeout(this._bulkRead.timer);
                const br = this._bulkRead;
                this._bulkRead = null;
                // Report how far the bulk (0x84) download got before the link
                // dropped — for a device reset (Break) mid-download, the byte
                // count ≈ the firmware's buffer limit, which pinpoints the bug.
                const total = br.total || 0;
                const got = total - br.remaining;
                const base = err && err.message ? err.message : String(err);
                br.reject(
                    new Error(
                        base + ' — bulk download aborted after ' + got + '/' + total + ' bytes'
                    )
                );
            }
        }

        // Shared failure path for read-loop errors and device disconnects.
        // Idempotent: once disconnected (or after an explicit close()), it's a
        // no-op. The link is unusable when this returns; its port is then closed by
        // the same teardown as close() (open() / reconnect() wait for it).
        _failConnection(err, reportError) {
            if (!this._connected) return;
            this._gen++;
            this._startTeardown({ err });

            this._log('-- connection lost:', (err && err.message) || err);
            if (reportError && this._onError) this._onError(err);
            if (this._onDisconnect) this._onDisconnect();
        }

        // navigator.serial 'disconnect' — the device was unplugged.
        _handleSerialDisconnect(event) {
            // Fail-safe: only ignore the event if we can POSITIVELY identify a
            // DIFFERENT port. Some Chromium versions deliver the event at
            // navigator.serial (target is the Serial object, not the SerialPort);
            // if we can't tell, fall through to cleanup rather than no-op.
            const target = event && event.target;
            const isPort = typeof SerialPort !== 'undefined' && target instanceof SerialPort;
            if (this._port && isPort && target !== this._port) {
                return; // a different port disconnected
            }
            this._failConnection(new Error('port disconnected'), false);
        }
    }

    return ArenaLink;
})();

// Export for Node.js (CommonJS) — used by tests/test-arena-link.js.
if (typeof module !== 'undefined' && module.exports) {
    module.exports = ArenaLink;
}

// Export for browser (global) — used by <script src=> callers (the G6 web
// console, LAB-93) which read window.ArenaLink.
if (typeof window !== 'undefined') {
    window.ArenaLink = ArenaLink;
}
