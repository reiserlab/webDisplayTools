/**
 * For the twins of older tests: js/g6/wire.js, with a command given as the bytes
 * [1 + arguments, opcode, arguments…] and a reply taken as [length, status, opcode,
 * payload…]. That is how those tests write their expected values, which come from the
 * firmware and from the lab's older programs.
 */
'use strict';
const Wire = require('../js/g6/wire.js');

const bytesOf = (c) =>
    c && c.body && c.opcode !== undefined
        ? Uint8Array.from([(1 + c.body.length) & 0xff, c.opcode, ...c.body])
        : c;
const replyOf = (b) =>
    b instanceof Uint8Array && b.length >= 3
        ? { status: b[1], opcode: b[2], payload: b.slice(3), ok: b[1] === 0 }
        : b;

module.exports = new Proxy(Wire, {
    get(w, name) {
        const v = w[name];
        if (typeof v !== 'function') return v;
        if (/^encode/.test(name)) return (...a) => bytesOf(v(...a));
        if (/^(decode|refusalText$)/.test(name)) return (r, ...a) => v(replyOf(r), ...a);
        return v;
    }
});
module.exports.bytesOf = bytesOf;
module.exports.replyOf = replyOf;
