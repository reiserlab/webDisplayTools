/**
 * g6-studio-frame.js: how a command and a reply are written on the wire between G6 Studio
 * (g6_studio.html) and the controller. THE one place in G6 Studio's JavaScript that knows it.
 *
 * WHY THIS FILE EXISTS (decision of 2026-12-31, command frame for the new boards, choice 8):
 * the host-controller link of the new boards gets a new envelope (marker, 16-bit length,
 * request number, opcode, body, CRC-16). G6 Studio gets its own copy of the frame building
 * and the reply reading; js/arena-link.js, js/arena-wire-g6.js and js/arena-session.js stay
 * as they are for Arena Studio, the Console and the v3 designer. When the envelope comes, it
 * is a change in this file (and in its Python twin, scripts/studio-smoke/g6_studio_hw_frame.py)
 * plus the request-number rule in js/g6-studio-link.js.
 *
 * TODAY THIS FILE WRITES TODAY'S FORM. Nothing on the wire changes with it.
 *
 * Two forms are kept apart:
 *
 *   The COMMAND FORM and the REPLY FORM are what the rest of the code passes around. They do
 *   not change when the wire does. Wire encoders build the command form, the simulated
 *   controller's handle() takes it, the link resolves a request with the reply form and
 *   ArenaWireG6.decodeResponse reads it.
 *     command:        [n, opcode, arguments…]            n = number of bytes that follow
 *     streamed frame: [0x32, len_lo, len_hi, bytes…]     (the one command with a 16-bit length)
 *     reply:          [n, status, opcode, payload…]      n = number of bytes that follow
 *
 *   The WIRE FORM is the bytes on the serial line. Today it is the same bytes as the
 *   command form and the reply form, so the four functions below copy nothing.
 *
 * Host side (js/g6-studio-link.js):          commandToWire, replyFromWire
 * Controller side (js/g6-studio-sim.js):     commandFromWire, replyToWire, byteStream
 *
 * The request number (`reqNo`) is an argument and a result everywhere already. Today's
 * form has none: it is ignored on the way out and `undefined` on the way in.
 *
 * A limit of this wire form, the controller's own: a command whose length byte is 0x32
 * (50 bytes follow, for example an I2C write of 46 data bytes) reads as a streamed frame,
 * here and in the controller. G6 Studio sends no such command.
 *
 * Classic dual-export (window.G6StudioFrame + CommonJS). No DOM, no I/O.
 */
(function (root) {
    'use strict';

    const FORM = 'length-prefix'; // the wire form this file writes
    const HAS_REQUEST_NUMBER = false; // a reply names its request only by the opcode
    const STREAM_FRAME = 0x32;

    const bytesOf = (b) => (b instanceof Uint8Array ? b : Uint8Array.from(b));

    // ───────────────────────── host side ─────────────────────────

    /**
     * A command (command form) as the bytes to write.
     * @param {Uint8Array|number[]} command
     * @param {number} [reqNo]  request number; not on the wire in this form
     * @returns {Uint8Array}
     */
    function commandToWire(command, reqNo) {
        void reqNo;
        return bytesOf(command);
    }

    /**
     * Take what is at the front of the bytes received from the controller.
     *
     *   null                       nothing complete yet: wait for more bytes
     *   { used, stray }            `used` bytes were `stray` short runs that are no reply
     *                              (debug text of a DEBUG_SERIAL build, for example)
     *   { used, reply, reqNo }     one reply, in the reply form (an independent copy)
     *
     * A reply has a status and an opcode at least, so a length under 2 is not one. Such
     * runs are skipped together, as many as are complete, so that a file body read as
     * frames is one step and not tens of thousands.
     * @param {Uint8Array} buf
     */
    function replyFromWire(buf) {
        if (!buf || buf.length < 1) return null;
        const n = buf[0];
        if (buf.length < 1 + n) return null;
        if (n < 2) {
            let at = 0;
            let stray = 0;
            while (at < buf.length && buf[at] < 2 && at + buf[at] < buf.length) {
                at += 1 + buf[at];
                stray++;
            }
            return { used: at, stray };
        }
        return { used: 1 + n, reply: new Uint8Array(buf.subarray(0, 1 + n)), reqNo: undefined };
    }

    // ───────────────────────── controller side ─────────────────────────

    /**
     * Take one command from the front of the bytes a host wrote.
     *   null                         not complete yet
     *   { used, command, reqNo }     the command, in the command form (an independent copy)
     * @param {Uint8Array} buf
     */
    function commandFromWire(buf) {
        if (!buf || buf.length < 2) return null;
        let total;
        if (buf[0] === STREAM_FRAME) {
            if (buf.length < 3) return null;
            total = 3 + (buf[1] | (buf[2] << 8));
        } else total = 1 + buf[0];
        if (buf.length < total) return null;
        return { used: total, command: new Uint8Array(buf.subarray(0, total)), reqNo: undefined };
    }

    /**
     * A reply (reply form) as the bytes the controller writes.
     * @param {Uint8Array|number[]} reply
     * @param {number} [reqNo]  the request number of the command it answers; not on the
     *   wire in this form
     * @returns {Uint8Array}
     */
    function replyToWire(reply, reqNo) {
        void reqNo;
        return bytesOf(reply);
    }

    /**
     * A controller as a byte stream: feed it what the host wrote, get the replies to
     * write back. `handle(command)` takes the command form and returns the reply form
     * (the simulated controller's handle). One splitter for the page's fake serial port
     * and for the Node process of the hardware pass.
     *
     *   const stream = byteStream(ctl.handle);
     *   for (const out of stream.feed(chunk)) write(out.bytes);   // out.reply is the reply form
     */
    function byteStream(handle) {
        let rx = new Uint8Array(0);
        return {
            feed(chunk) {
                const add = bytesOf(chunk);
                const merged = new Uint8Array(rx.length + add.length);
                merged.set(rx, 0);
                merged.set(add, rx.length);
                rx = merged;
                const out = [];
                for (;;) {
                    const got = commandFromWire(rx);
                    if (!got) break;
                    rx = rx.slice(got.used);
                    const reply = handle(got.command);
                    out.push({ reply, bytes: replyToWire(reply, got.reqNo) });
                }
                return out;
            },
            reset() {
                rx = new Uint8Array(0);
            },
            get partial() {
                return rx.length;
            }
        };
    }

    const api = {
        FORM,
        HAS_REQUEST_NUMBER,
        STREAM_FRAME,
        commandToWire,
        replyFromWire,
        commandFromWire,
        replyToWire,
        byteStream
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.G6StudioFrame = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
