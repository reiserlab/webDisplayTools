/**
 * g6-studio-frame.js: how a command and a reply are written on the wire between G6 Studio
 * (g6_studio.html) and the controller. THE one place in G6 Studio's JavaScript that knows it.
 *
 * THE WIRE FORM IS "G6 controller link: wire format, version 2" (firmware session,
 * 2026-12-31, command-frame-spec-v2-2026-12-31.md, decided 12:03: the marker is escaped
 * inside a frame; its test vectors are a test of this file, tests/test-g6-studio-frame.js).
 * The new boards (10-10 v2, 10-14) speak it and nothing else. Arena Studio, the Console
 * and the v3 designer keep the old form for the 10-10 v1: they do not load this file, and
 * js/arena-link.js, js/arena-wire-g6.js and js/arena-session.js are not changed for it.
 *
 * The fields of a frame, before escaping:
 *
 *   byte 0      marker            F5
 *   bytes 1-2   length N          little-endian; the opcode and the body, so N >= 1
 *   byte 3      request number    1 to 255 from the host; 0 = sent by the controller unasked
 *   byte 4      opcode
 *   bytes 5..   body              command: the arguments. reply: status, then the payload
 *   last 2      check sum         CRC-16/CCITT-FALSE over bytes 1 to 3+N, low byte first
 *
 * Behind the marker every F5 is sent as F6 01 and every F6 as F6 02 (the check sum
 * included). So an F5 on the wire is always the start of a frame, and nothing else is.
 *
 * READING, both sides (section 4; no rule has a time in it): `reader` below.
 *   1. Drop bytes until an F5. An F5 always starts a new frame, also in the middle of
 *      one: the unfinished one is dropped.
 *   2. Undo the escapes while reading. F6 before a byte other than 01 and 02 ends the
 *      frame.
 *   3. A length of 0 or above the limit ends the frame. With N + 5 bytes behind the
 *      marker the check sum decides: good, take the frame; bad, drop it.
 * A frame that failed is never searched for another one inside.
 *
 * Two forms are kept apart:
 *
 *   The COMMAND FORM and the REPLY FORM are what the rest of the code passes around. Wire
 *   encoders (js/arena-wire-g6.js, js/g6-studio-wire.js) build the command form, the
 *   simulated controller's handle() takes it, the link resolves a request with the reply
 *   form and ArenaWireG6.decodeResponse reads it. They are the layouts of the old wire
 *   form and stay as they are:
 *     command:        [n, opcode, arguments…]            n = number of bytes that follow
 *     streamed frame: [0x32, len_lo, len_hi, bytes…]
 *     reply:          [n, status, opcode, payload…]      n = number of bytes that follow
 *
 *   The WIRE FORM is the frame above. The functions below go between the two.
 *
 * Host side (js/g6-studio-link.js):          commandToWire, replyReader
 * Controller side (js/g6-studio-sim.js):     commandFromFrame, replyToWire, byteStream
 *
 * WHAT DOES NOT FIT, and what this file does about it:
 *   - Block read 0x8C: its length argument is 16 bits on the wire (8 bits in the command
 *     form the shared encoder builds). commandToWire widens it, commandFromFrame narrows
 *     it when it fits.
 *   - Retired: 0x84 raw download, 0x8A raw archive, 0x85 raw pattern upload, 0xE0 raw
 *     firmware upload. commandToWire refuses them (an Error): files go as block reads
 *     and as upload frames.
 *   - The old pattern-name form [0x83, …] and the raw upload forms start with their opcode.
 *     G6 Studio sends none of them; commandToWire refuses them.
 *   - A command other than a streamed frame and an upload chunk has at most 255 bytes
 *     (opcode and arguments). That is also the most the command form holds (its length
 *     is one byte), so commandToWire never meets a longer one; the simulated controller
 *     answers a longer frame with status 1, as the firmware does.
 *   - A reply whose payload is longer than 253 bytes has no reply form (its length is one
 *     byte). The reply reader reports it as `tooLong`, with no `reply`. Every reply also
 *     comes as its FIELDS ({status, opcode, payload}), whatever its length: a caller that
 *     asks the link for a structured reply (G6 Studio's block read, js/g6-studio-wire.js)
 *     gets those and never meets the limit.
 *
 * Classic dual-export (window.G6StudioFrame + CommonJS). No DOM, no I/O.
 */
(function (root) {
    'use strict';

    const FORM = 'frame-v2'; // the wire form this file writes
    const VERSION = 2;
    const HAS_REQUEST_NUMBER = true; // a reply carries the number of its command
    const MARKER = 0xf5;
    const ESCAPE = 0xf6; // F5 → F6 01, F6 → F6 02, behind the marker
    const STREAM_FRAME = 0x32;
    const UPLOAD_CHUNK = 0x89;
    const BLOCK_READ = 0x8c;
    const LINK_COUNTERS = 0x9c;
    const UNASKED = 0; // request number of a frame the controller sends by itself
    const UNASKED_DEBUG_TEXT = 0x01;
    const FEATURE_BIT = 20; // 0xC2 feature bit of a controller that speaks this form

    const MAX_N_TO_CONTROLLER = 8125; // a 16-level frame of 40 panels
    const MAX_N_COMMAND = 255; // every command but a streamed frame and an upload chunk
    const MAX_N_REPLY = 4110; // a block read of 4096 bytes
    const RETIRED = [0x84, 0x8a, 0x85, 0xe0];
    const OPCODE_FIRST_FORMS = [0x83, 0x85, 0xe0]; // old forms that start with their opcode

    /**
     * Do these bytes read as one of the old forms that start with their opcode? Each
     * carries its own length: [0x83, index u16, name length, name], [0x85, index u16,
     * file length u64, file], [0xE0, file length u64, file]. Asked BEFORE the command
     * form: an upload of 123 bytes ([0x85, 1, 0, 123, …], 134 bytes) also fits "a
     * length byte and 133 bytes that follow" and would go out as command 0x01, a reset.
     */
    function oldFormOf(c) {
        const u64 = (at) => {
            let v = 0;
            for (let i = 7; i >= 0; i--) v = v * 256 + c[at + i];
            return v;
        };
        if (c[0] === 0x83) return c.length >= 4 && c.length === 4 + c[3];
        if (c[0] === 0x85) return c.length >= 11 && c.length === 11 + u64(3);
        if (c[0] === 0xe0) return c.length >= 9 && c.length === 9 + u64(1);
        return false;
    }

    const bytesOf = (b) => (b instanceof Uint8Array ? b : Uint8Array.from(b));
    const hex2 = (n) => '0x' + n.toString(16).padStart(2, '0');

    /** CRC-16/CCITT-FALSE (0x1021, start 0xFFFF, no reflection, no final XOR) of bytes[from, to). */
    function crc16(bytes, from, to) {
        let crc = 0xffff;
        const end = to === undefined ? bytes.length : to;
        for (let i = from || 0; i < end; i++) {
            crc ^= bytes[i] << 8;
            for (let k = 0; k < 8; k++)
                crc = crc & 0x8000 ? ((crc << 1) ^ 0x1021) & 0xffff : (crc << 1) & 0xffff;
        }
        return crc;
    }

    /**
     * One frame as it goes over the wire: the marker, then length, request number,
     * opcode, body and check sum with their F5 and F6 escaped.
     */
    function buildFrame(reqNo, opcode, body) {
        const b = body ? bytesOf(body) : new Uint8Array(0);
        const n = 1 + b.length;
        if (n > 0xffff) throw new RangeError('a frame of ' + n + ' bytes has no length field');
        const core = new Uint8Array(n + 5); // what stands behind the marker, before escaping
        core[0] = n & 0xff;
        core[1] = n >>> 8;
        core[2] = reqNo & 0xff;
        core[3] = opcode & 0xff;
        core.set(b, 4);
        const crc = crc16(core, 0, 3 + n);
        core[3 + n] = crc & 0xff;
        core[4 + n] = crc >>> 8;
        let special = 0;
        for (let i = 0; i < core.length; i++)
            if (core[i] === MARKER || core[i] === ESCAPE) special++;
        const out = new Uint8Array(1 + core.length + special);
        out[0] = MARKER;
        let at = 1;
        for (let i = 0; i < core.length; i++) {
            const v = core[i];
            if (v === MARKER || v === ESCAPE) {
                out[at++] = ESCAPE;
                out[at++] = v === MARKER ? 1 : 2;
            } else out[at++] = v;
        }
        return out;
    }

    /**
     * A reader of a byte stream, by rules 1 to 3 of the wire format (see the header), one
     * byte at a time. It keeps what is unfinished, so a chunk is looked at once: the work
     * is linear in the bytes, whatever they are.
     *
     *   const r = reader(maxN);            maxN: the largest length this side takes
     *   for (const ev of r.feed(chunk)) …  in the order of the bytes:
     *       { frame: { reqNo, opcode, body }, size }   one good frame (`size` bytes on the wire)
     *       { dropped: n, why }                        n bytes that are no frame:
     *           'outside'     bytes before a marker
     *           'unfinished'  a frame that the next marker ended
     *           'escape'      F6 before a byte other than 01 and 02
     *           'length'      a length of 0 or above maxN
     *           'sum'         a whole frame with a wrong check sum
     *   r.partial   bytes of a frame that is under way (its marker included)
     *   r.reset()   forget a frame that is under way
     */
    function reader(maxN) {
        let inFrame = false;
        let esc = false; // the byte before was F6
        let onWire = 0; // bytes of the frame under way, as received, marker included
        let len = 0; // bytes behind the marker so far, escapes undone
        let need = 0; // N + 5, once the length is read
        let lo = 0;
        let core = null;

        return {
            feed(chunk) {
                const events = [];
                let outside = 0;
                for (let i = 0; i < chunk.length; i++) {
                    const b = chunk[i];
                    if (b === MARKER) {
                        if (inFrame) events.push({ dropped: onWire, why: 'unfinished' });
                        else if (outside) {
                            events.push({ dropped: outside, why: 'outside' });
                            outside = 0;
                        }
                        inFrame = true;
                        esc = false;
                        onWire = 1;
                        len = 0;
                        need = 0;
                        core = null;
                        continue;
                    }
                    if (!inFrame) {
                        outside++;
                        continue;
                    }
                    onWire++;
                    let v = b;
                    if (esc) {
                        esc = false;
                        if (b === 1) v = MARKER;
                        else if (b === 2) v = ESCAPE;
                        else {
                            events.push({ dropped: onWire, why: 'escape' });
                            inFrame = false;
                            continue;
                        }
                    } else if (b === ESCAPE) {
                        esc = true;
                        continue;
                    }
                    if (len === 0) {
                        lo = v;
                        len = 1;
                        continue;
                    }
                    if (len === 1) {
                        const n = lo | (v << 8);
                        if (n === 0 || n > maxN) {
                            events.push({ dropped: onWire, why: 'length' });
                            inFrame = false;
                            continue;
                        }
                        need = n + 5;
                        core = new Uint8Array(need);
                        core[0] = lo;
                        core[1] = v;
                        len = 2;
                        continue;
                    }
                    core[len++] = v;
                    if (len < need) continue;
                    const n = need - 5;
                    const crc = crc16(core, 0, 3 + n);
                    if (core[3 + n] !== (crc & 0xff) || core[4 + n] !== crc >>> 8)
                        events.push({ dropped: onWire, why: 'sum' });
                    else
                        events.push({
                            frame: {
                                reqNo: core[2],
                                opcode: core[3],
                                body: core.subarray(4, 3 + n)
                            },
                            size: onWire
                        });
                    inFrame = false;
                    core = null;
                }
                if (outside) events.push({ dropped: outside, why: 'outside' });
                return events;
            },
            get partial() {
                return inFrame ? onWire : 0;
            },
            reset() {
                inFrame = false;
                esc = false;
                core = null;
            }
        };
    }

    // ───────────────────────── host side ─────────────────────────

    /**
     * A command in the command form → { opcode, body } as its frame has them.
     * @throws {Error} for a command the wire format does not have, or one that is not in
     *   the command form (its length byte does not match its bytes)
     */
    function fieldsOf(command) {
        const c = bytesOf(command);
        if (c.length < 2) throw new Error('a command has a length and an opcode at least');
        let opcode;
        let body;
        if (oldFormOf(c)) {
            // Also when the bytes fit the command form as well: which of the two the
            // caller meant is not known, and one of them is an upload.
            throw new Error(
                'command ' +
                    hex2(c[0]) +
                    ' in its old form: G6 Studio does not send it on this wire form'
            );
        } else if (OPCODE_FIRST_FORMS.includes(c[0])) {
            // Not a whole old form, but it starts like one: an old form that was cut
            // short or damaged (an upload of 124 bytes less its last byte is 134 bytes
            // and fits "a length byte 0x85 and 133 bytes that follow"), or an ordinary
            // command with 131, 133 or 224 bytes after its length byte. The bytes do
            // not say which. No command G6 Studio builds has such a length, so every
            // command that starts with one of the three is refused.
            throw new Error(
                'a command that starts with ' +
                    hex2(c[0]) +
                    ': the old form of that command cut short, or a command with ' +
                    c[0] +
                    ' bytes after its length byte, which the bytes do not tell apart. ' +
                    'G6 Studio does not send it on this wire form'
            );
        } else if (
            c[0] === STREAM_FRAME &&
            c.length >= 3 &&
            c.length === 3 + (c[1] | (c[2] << 8))
        ) {
            // (An ordinary command of 50 bytes that follow also starts with 0x32. It is told
            // apart by its length: only [0x32, 0x30, 0, 48 bytes] fits both, and Stop takes
            // no arguments.)
            opcode = STREAM_FRAME;
            body = c.subarray(3);
        } else if (c.length === 1 + c[0]) {
            opcode = c[1];
            body = c.subarray(2);
        } else {
            throw new Error('a command whose length does not match its bytes');
        }
        if (RETIRED.includes(opcode))
            throw new Error(
                'command ' +
                    hex2(opcode) +
                    ' is retired in wire format version 2 (files go as block reads and upload frames)'
            );
        if (opcode === BLOCK_READ && body.length === 7) {
            // index u16, offset u32, length u8 → length u16
            const wide = new Uint8Array(8);
            wide.set(body, 0);
            body = wide;
        }
        const n = 1 + body.length;
        const limit =
            opcode === STREAM_FRAME || opcode === UPLOAD_CHUNK
                ? MAX_N_TO_CONTROLLER
                : MAX_N_COMMAND;
        if (n > limit)
            throw new RangeError(
                'command ' +
                    hex2(opcode) +
                    ' is ' +
                    n +
                    ' bytes, more than the ' +
                    limit +
                    ' the controller takes'
            );
        return { opcode, body };
    }

    /**
     * The opcode of a command in the command form: the one its frame gets (a streamed
     * frame is told from an ordinary command of 50 bytes by its length, as in fieldsOf).
     */
    function commandOpcode(command) {
        const c = bytesOf(command);
        if (c[0] === STREAM_FRAME && c.length >= 3 && c.length === 3 + (c[1] | (c[2] << 8)))
            return STREAM_FRAME;
        return c[1];
    }

    /**
     * A command (command form) as the frame to write.
     * @param {Uint8Array|number[]} command
     * @param {number} reqNo  request number, 1 to 255
     * @returns {Uint8Array}
     * @throws {Error} for a command the wire format does not have, or one that is not in
     *   the command form
     */
    function commandToWire(command, reqNo) {
        if (!(reqNo >= 1 && reqNo <= 255) || reqNo !== Math.floor(reqNo))
            throw new RangeError('request number must be 1 to 255, got ' + reqNo);
        const f = fieldsOf(command);
        return buildFrame(reqNo, f.opcode, f.body);
    }

    /**
     * What a frame from the controller is to the host:
     *   { unasked: {kind, body} }       a frame the controller sent by itself (kind 1:
     *                                   debug text, UTF-8)
     *   { stray: size, noStatus: true } a frame with a request number and no status byte
     *   { tooLong, reqNo, opcode, fields }
     *                                   a good reply that has no reply form (see the header)
     *   { reply, reqNo, fields }        one reply, in the reply form, and the request
     *                                   number of the command it answers
     * `fields` = { status, opcode, payload (Uint8Array, a copy) }: the same reply without
     * the reply form's one-byte length.
     */
    function replyFromFrame(frame, size) {
        if (frame.reqNo === UNASKED) return { unasked: { kind: frame.opcode, body: frame.body } };
        if (frame.body.length < 1) return { stray: size, noStatus: true };
        const payload = frame.body.length - 1;
        const fields = {
            status: frame.body[0],
            opcode: frame.opcode,
            payload: Uint8Array.from(frame.body.subarray(1))
        };
        if (payload > 253)
            return { tooLong: payload, reqNo: frame.reqNo, opcode: frame.opcode, fields };
        const reply = new Uint8Array(3 + payload);
        reply[0] = 2 + payload;
        reply[1] = frame.body[0];
        reply[2] = frame.opcode;
        reply.set(frame.body.subarray(1), 3);
        return { reply, reqNo: frame.reqNo, fields };
    }

    /**
     * The bytes received from the controller, as what they are to the host.
     *
     *   const rx = replyReader();
     *   for (const got of rx.feed(chunk)) …   as replyFromFrame, and
     *       { stray: n, why }                 n bytes that are no frame (why: as `reader`)
     *   rx.partial, rx.reset()                as `reader`
     */
    function replyReader() {
        const r = reader(MAX_N_REPLY);
        return {
            feed(chunk) {
                const out = [];
                for (const ev of r.feed(chunk)) {
                    if (ev.frame) out.push(replyFromFrame(ev.frame, ev.size));
                    else out.push({ stray: ev.dropped, why: ev.why });
                }
                return out;
            },
            get partial() {
                return r.partial;
            },
            reset() {
                r.reset();
            }
        };
    }

    // ───────────────────────── controller side ─────────────────────────

    /**
     * A frame a host wrote ({ reqNo, opcode, body }) → its command in the command form,
     * or null when it has none (a body of more than 254 bytes that is no streamed frame:
     * the length byte of the command form counts the opcode and the body, 255 at most).
     */
    function commandFromFrame(frame) {
        let body = frame.body;
        if (frame.opcode === STREAM_FRAME) {
            const command = new Uint8Array(3 + body.length);
            command[0] = STREAM_FRAME;
            command[1] = body.length & 0xff;
            command[2] = body.length >>> 8;
            command.set(body, 3);
            return command;
        }
        if (frame.opcode === BLOCK_READ && body.length === 8 && body[7] === 0)
            body = body.subarray(0, 7); // length u16 → u8, when it fits
        if (body.length > MAX_N_COMMAND - 1) return null;
        const command = new Uint8Array(2 + body.length);
        command[0] = 1 + body.length;
        command[1] = frame.opcode;
        command.set(body, 2);
        return command;
    }

    /**
     * A reply as the frame the controller writes. `reply` is the reply form, or, for a
     * payload that the reply form cannot hold, { status, opcode, payload }. An empty
     * reply is no reply.
     * @param {Uint8Array|number[]|{status:number, opcode:number, payload:Uint8Array}} reply
     * @param {number} reqNo  the request number of the command it answers
     * @returns {Uint8Array}
     */
    function replyToWire(reply, reqNo) {
        if (reply && reply.payload !== undefined && reply.opcode !== undefined) {
            const p = bytesOf(reply.payload);
            const long = new Uint8Array(1 + p.length);
            long[0] = reply.status;
            long.set(p, 1);
            return buildFrame(reqNo, reply.opcode, long);
        }
        const r = bytesOf(reply);
        if (r.length === 0) return r;
        if (r.length < 3 || r.length !== 1 + r[0])
            throw new Error('a reply whose length byte does not match its bytes');
        const body = new Uint8Array(r.length - 2); // status, then the payload
        body[0] = r[1];
        body.set(r.subarray(3), 1);
        return buildFrame(reqNo, r[2], body);
    }

    /** A reply with a status and a text, in the reply form. */
    function textReply(opcode, status, text) {
        const t = Array.from(text, (ch) => ch.charCodeAt(0) & 0x7f);
        return Uint8Array.from([2 + t.length, status, opcode, ...t]);
    }

    /**
     * A controller as a byte stream, by sections 3, 4, 6 and 8 of the wire format: feed
     * it what the host wrote, get the replies to write back. `handle(command)` takes the
     * command form and returns the reply form (the simulated controller's handle).
     *
     *   const stream = byteStream(ctl.handle);
     *   for (const out of stream.feed(chunk)) write(out.bytes);   // out.reply: the reply form
     *
     * A command runs when its last byte was read, and never before. There is no time in
     * it: a frame that is not finished waits for its rest or for the next marker. The
     * link counters (0x9C) are answered here: they are the link's, not the model's.
     * NOT MODELLED: a reply that USB does not take for 1 s (section 5; the counter stays
     * 0), and the commands that are refused while an upload is open (the model has no
     * upload).
     */
    function byteStream(handle) {
        const rx = reader(MAX_N_TO_CONTROLLER);
        const count = {
            run: 0,
            badFrames: 0,
            unfinished: 0,
            refused: 0,
            dropped: 0,
            replies: 0,
            repliesDropped: 0
        };

        function countersReply() {
            const out = [VERSION];
            const seven = [
                count.run,
                count.badFrames,
                count.unfinished,
                count.refused,
                count.dropped,
                count.replies,
                count.repliesDropped
            ];
            for (const v of seven)
                out.push(v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff);
            return Uint8Array.from([2 + out.length, 0, LINK_COUNTERS, ...out]);
        }

        function run(frame, out) {
            if (frame.reqNo === UNASKED) {
                count.refused++; // not run, no reply
                return;
            }
            let reply;
            const n = 1 + frame.body.length;
            const command = commandFromFrame(frame);
            if (
                frame.opcode !== STREAM_FRAME &&
                frame.opcode !== UPLOAD_CHUNK &&
                n > MAX_N_COMMAND
            ) {
                count.refused++;
                reply = textReply(frame.opcode, 1, 'Command too long');
            } else if (frame.opcode === LINK_COUNTERS && frame.body.length === 0) {
                count.run++;
                reply = countersReply();
            } else if (frame.opcode === BLOCK_READ && frame.body.length !== 8) {
                // On the wire a block read has a 16-bit length, and nothing else is one
                // (the firmware's words). The command form's 7 bytes are not a frame body.
                count.run++;
                reply = textReply(
                    frame.opcode,
                    1,
                    'Expected [8C index u16, offset u32, length u16]'
                );
            } else if (!command) {
                // A command with no command form (an upload chunk): the model does not
                // have it, and says so as it does for any opcode it does not know.
                count.run++;
                reply = textReply(frame.opcode, 3, 'Unknown command');
            } else {
                count.run++;
                reply = handle(command);
            }
            const bytes = replyToWire(reply, frame.reqNo);
            if (bytes.length) count.replies++;
            out.push({ reply, bytes, reqNo: frame.reqNo, opcode: frame.opcode, body: frame.body });
        }

        return {
            feed(chunk) {
                const out = [];
                for (const ev of rx.feed(bytesOf(chunk))) {
                    if (ev.frame) {
                        run(ev.frame, out);
                        continue;
                    }
                    count.dropped += ev.dropped;
                    if (ev.why === 'unfinished') count.unfinished++;
                    else if (ev.why !== 'outside') count.badFrames++;
                }
                return out;
            },
            reset() {
                rx.reset();
            },
            get partial() {
                return rx.partial;
            },
            counters: count
        };
    }

    const api = {
        FORM,
        VERSION,
        HAS_REQUEST_NUMBER,
        MARKER,
        ESCAPE,
        STREAM_FRAME,
        UNASKED,
        UNASKED_DEBUG_TEXT,
        FEATURE_BIT,
        MAX_N_TO_CONTROLLER,
        MAX_N_COMMAND,
        MAX_N_REPLY,
        RETIRED,
        crc16,
        buildFrame,
        reader,
        commandOpcode,
        commandToWire,
        replyFromFrame,
        replyReader,
        commandFromFrame,
        replyToWire,
        byteStream
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.G6StudioFrame = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
