/**
 * js/g6/frame.js: how a command and a reply are written on the wire between the G6 web
 * tools and a G6 controller. THE one place in the G6 stack that knows it.
 *
 * THE WIRE FORM IS "G6 controller link: wire format, version 2" (firmware, 2026-12-31;
 * its test vectors are a test of this file: tests/test-g6-frame.js). The G6 controllers
 * (10-10 v2, 10-14) speak it and nothing else. Arena Studio, the Console and the v3
 * designer keep the older form: they do not load this file.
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
 * READING, both sides (no rule has a time in it): `reader` below.
 *   1. Drop bytes until an F5. An F5 always starts a new frame, also in the middle of
 *      one: the unfinished one is dropped.
 *   2. Undo the escapes while reading. F6 before a byte other than 01 and 02 ends the
 *      frame.
 *   3. A length of 0 or above the limit ends the frame. With N + 5 bytes behind the
 *      marker the check sum decides: good, take the frame; bad, drop it.
 * A frame that failed is never searched for another one inside.
 *
 * COMMANDS AND REPLIES ARE TYPED. Nothing in the G6 stack guesses what a command is
 * from its bytes:
 *
 *   command   { opcode, body }                   body: Uint8Array, the arguments
 *   reply     { status, opcode, payload, ok }    payload: Uint8Array; ok = status 0
 *
 * js/g6/wire.js builds commands and reads replies; js/g6/link.js writes a command with
 * `commandFrame` and reads replies with `replyReader`. A reply has no length limit of
 * its own below the frame's (4110): a block read of 4096 bytes is a reply like any other.
 *
 * Classic dual-export (window.G6Frame + CommonJS). No DOM, no I/O.
 */
(function (root) {
    'use strict';

    const FORM = 'frame-v2'; // the wire form this file writes
    const VERSION = 2;
    const MARKER = 0xf5;
    const ESCAPE = 0xf6; // F5 → F6 01, F6 → F6 02, behind the marker
    const UNASKED = 0; // request number of a frame the controller sends by itself
    const UNASKED_DEBUG_TEXT = 0x01;
    const FEATURE_BIT = 20; // 0xC2 feature bit of a controller that speaks this form

    const MAX_N_TO_CONTROLLER = 8125; // a 16-level frame of 40 panels
    const MAX_N_COMMAND = 255; // every command but a streamed frame and an upload chunk
    const MAX_N_REPLY = 4110; // a block read of 4096 bytes
    const LONG_COMMANDS = [0x32, 0x89]; // streamed frame, upload chunk: up to MAX_N_TO_CONTROLLER
    // Raw download, raw archive, raw pattern upload, raw firmware upload. Their numbers
    // are not used again; a controller answers them like any opcode it does not have.
    const RETIRED = [0x84, 0x8a, 0x85, 0xe0];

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

    // ───────────────────────── commands ─────────────────────────

    /**
     * Is this a command as the G6 stack passes it around: { opcode, body }, the opcode
     * a whole number from 0 to 255, the body a Uint8Array?
     */
    function isCommand(c) {
        return (
            !!c &&
            typeof c === 'object' &&
            Number.isInteger(c.opcode) &&
            c.opcode >= 0 &&
            c.opcode <= 255 &&
            c.body instanceof Uint8Array
        );
    }

    /**
     * A command as the frame to write.
     * @param {{opcode:number, body:Uint8Array}} command
     * @param {number} reqNo  request number, 1 to 255
     * @returns {Uint8Array}
     * @throws {Error} for what is no command, for a retired opcode, and for a command
     *   longer than the controller takes. Nothing is written for any of them.
     */
    function commandFrame(command, reqNo) {
        if (!(reqNo >= 1 && reqNo <= 255) || reqNo !== Math.floor(reqNo))
            throw new RangeError('request number must be 1 to 255, got ' + reqNo);
        if (!isCommand(command))
            throw new TypeError(
                'a command is { opcode, body } with a Uint8Array body (build it with js/g6/wire.js)'
            );
        if (RETIRED.includes(command.opcode))
            throw new Error(
                'command ' +
                    hex2(command.opcode) +
                    ' is retired in wire format version 2 (files go as block reads and upload frames)'
            );
        const n = 1 + command.body.length;
        const limit = LONG_COMMANDS.includes(command.opcode) ? MAX_N_TO_CONTROLLER : MAX_N_COMMAND;
        if (n > limit)
            throw new RangeError(
                'command ' +
                    hex2(command.opcode) +
                    ' is ' +
                    n +
                    ' bytes, more than the ' +
                    limit +
                    ' the controller takes'
            );
        return buildFrame(reqNo, command.opcode, command.body);
    }

    // ───────────────────────── replies ─────────────────────────

    /**
     * What a frame from the controller is to the host:
     *   { unasked: {kind, body} }         a frame the controller sent by itself (kind 1:
     *                                     debug text, UTF-8)
     *   { stray: size, noStatus: true }   a frame with a request number and no status byte
     *   { reply, reqNo }                  one reply, { status, opcode, payload, ok }, and
     *                                     the request number of the command it answers
     * The payload is a copy: the reader's buffer is not handed out.
     */
    function replyOf(frame, size) {
        if (frame.reqNo === UNASKED) {
            return { unasked: { kind: frame.opcode, body: Uint8Array.from(frame.body) } };
        }
        if (frame.body.length < 1) return { stray: size, noStatus: true };
        const status = frame.body[0];
        return {
            reply: {
                status,
                opcode: frame.opcode,
                payload: Uint8Array.from(frame.body.subarray(1)),
                ok: status === 0
            },
            reqNo: frame.reqNo
        };
    }

    /**
     * The bytes received from the controller, as what they are to the host.
     *
     *   const rx = replyReader();
     *   for (const got of rx.feed(chunk)) …   as replyOf, and
     *       { stray: n, why }                 n bytes that are no frame (why: as `reader`)
     *   rx.partial, rx.reset()                as `reader`
     */
    function replyReader() {
        const r = reader(MAX_N_REPLY);
        return {
            feed(chunk) {
                const out = [];
                for (const ev of r.feed(chunk)) {
                    if (ev.frame) out.push(replyOf(ev.frame, ev.size));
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

    const api = {
        FORM,
        VERSION,
        MARKER,
        ESCAPE,
        UNASKED,
        UNASKED_DEBUG_TEXT,
        FEATURE_BIT,
        MAX_N_TO_CONTROLLER,
        MAX_N_COMMAND,
        MAX_N_REPLY,
        LONG_COMMANDS,
        RETIRED,
        crc16,
        buildFrame,
        reader,
        isCommand,
        commandFrame,
        replyOf,
        replyReader
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.G6Frame = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
