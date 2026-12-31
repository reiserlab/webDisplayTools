#!/usr/bin/env node
/**
 * Tests for js/g6-studio-frame.js: "G6 controller link: wire format, version 2" as G6
 * Studio writes and reads it.
 *
 * Run: node tests/test-g6-studio-frame.js
 *
 * THE TEST VECTORS ARE THE FIRMWARE SESSION'S (command-frame-vectors-v2-2026-12-31.json,
 * copied to tests/fixtures/g6-command-frame-vectors-v2.json; its SHA-256 is pinned
 * below). Three programs are built from that file: the controller firmware, the Python
 * library and this page. A change of the fixture is a change of the wire format.
 *
 *   1. the frames of the vectors: built, read back, cut, with one bit wrong
 *   2. the sequences of the vectors: the simulated controller's reader (byteStream)
 *   3. the byte streams of the vectors for a host's reader
 *   4. the three reading rules, and the work a reader does
 *   5. the command form and the reply form: what goes in and comes out
 *   6. what the wire format does not have, and the limits
 *   7. the host's reader: a damaged, a cut and a doubled reply, unasked frames
 *   8. the simulated controller's side: request number 0, too long, the link counters
 *
 * Exits 0 on PASS, 1 on any FAIL.
 */
'use strict';

const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const Frame = require('../js/g6-studio-frame.js');
const Wire = require('../js/arena-wire-g6.js');

const FIXTURE = path.join(__dirname, 'fixtures', 'g6-command-frame-vectors-v2.json');
const FIXTURE_SHA256 = '1bb0d197bc81b4e974a2215f5a3dc86b30c8c73cd188f6f15ffb48e75c0af893';

let passed = 0;
let failed = 0;
function checkBool(name, ok, info) {
    if (ok) passed++;
    else {
        failed++;
        console.log('  FAIL  ' + name + (info ? ' — ' + info : ''));
    }
}
function check(name, got, want) {
    const a = JSON.stringify(got);
    const b = JSON.stringify(want);
    checkBool(name, a === b, 'got ' + a.slice(0, 200) + ', expected ' + b.slice(0, 200));
}
function throws(name, fn, re) {
    let msg = null;
    try {
        fn();
    } catch (e) {
        msg = e.message;
    }
    checkBool(name, msg !== null && (!re || re.test(msg)), msg === null ? 'did not throw' : msg);
}
const hex = (b) => Buffer.from(b).toString('hex');
const un = (h) => Uint8Array.from(Buffer.from(h.replace(/\s+/g, ''), 'hex'));
const arr = (b) => Array.from(b);
const cat = (...parts) => Uint8Array.from(parts.flatMap((p) => arr(p)));
const bytewise = (b) => arr(b).map((x) => Uint8Array.of(x));
const TO = Frame.MAX_N_TO_CONTROLLER;
const BACK = Frame.MAX_N_REPLY;

/** Everything a reader finds in a byte stream that comes in these pieces. */
function events(chunks, maxN) {
    const r = Frame.reader(maxN);
    const out = [];
    for (const c of chunks) for (const ev of r.feed(c)) out.push(ev);
    return { out, partial: r.partial };
}
/** The frames of it, as the vectors write them: [request number, opcode, body in hex]. */
function frames(chunks, maxN) {
    return events(chunks, maxN)
        .out.filter((ev) => ev.frame)
        .map((ev) => [ev.frame.reqNo, ev.frame.opcode, hex(ev.frame.body)]);
}
/** What was dropped: [bytes, why]. */
function drops(chunks, maxN) {
    return events(chunks, maxN)
        .out.filter((ev) => !ev.frame)
        .map((ev) => [ev.dropped, ev.why]);
}

const raw = fs.readFileSync(FIXTURE);
const V = JSON.parse(raw.toString('utf8'));

// ───────────────────────── 1. the frames of the vectors ─────────────────────────
console.log('=== the frames of the test vectors ===');
{
    check(
        'the fixture is the vectors file of wire format version 2',
        crypto.createHash('sha256').update(raw).digest('hex'),
        FIXTURE_SHA256
    );
    check('the vectors name their format', V.format, 'G6 controller link, wire format version 2');
    check('there are 24 frames', V.frames.length, 24);
    check(
        'the form of this file',
        [Frame.FORM, Frame.VERSION, Frame.ESCAPE],
        ['frame-v2', 2, 0xf6]
    );
    check('CRC-16/CCITT-FALSE of "123456789"', Frame.crc16(Buffer.from('123456789')), 0x29b1);

    for (const f of V.frames) {
        const frame = un(f.frame);
        const body = un(f.body);
        const toController = f.direction === 'host to controller';
        const maxN = toController ? TO : BACK;
        check('built: ' + f.name, hex(Frame.buildFrame(f.request, f.opcode, body)), f.frame);
        checkBool(
            'no marker behind the first byte: ' + f.name,
            !arr(frame).slice(1).includes(Frame.MARKER)
        );
        const whole = events([frame], maxN);
        check(
            'read: ' + f.name,
            [frames([frame], maxN), whole.out.length, whole.out[0].size, whole.partial],
            [[[f.request, f.opcode, f.body]], 1, frame.length, 0]
        );
        // A byte at a time: nothing before the last byte, the frame with it.
        const r = Frame.reader(maxN);
        let early = 0;
        let last = [];
        for (let i = 0; i < frame.length; i++) {
            last = r.feed(frame.subarray(i, i + 1));
            if (i < frame.length - 1 && last.length) early++;
        }
        check(
            'a byte at a time: ' + f.name,
            [early, last.length, last[0] && hex(last[0].frame.body)],
            [0, 1, f.body]
        );
        // One bit wrong anywhere: no frame.
        let taken = 0;
        const step = Math.max(1, Math.floor(frame.length / 97));
        for (let i = 1; i < frame.length; i += step) {
            const bad = Uint8Array.from(frame);
            bad[i] ^= 0x10;
            if (frames([bad], maxN).length) taken++;
        }
        check('one bit wrong is no frame: ' + f.name, taken, 0);

        const got = whole.out[0].frame;
        if (toController) {
            const command = Frame.commandFromFrame(got);
            if (command) {
                check('its opcode: ' + f.name, Frame.commandOpcode(command), f.opcode);
                check(
                    'command form and back: ' + f.name,
                    hex(Frame.commandToWire(command, f.request)),
                    f.frame
                );
            } else {
                checkBool(
                    'no command form only above 254 bytes: ' + f.name,
                    body.length > 254 && f.opcode !== Frame.STREAM_FRAME
                );
            }
        } else if (f.request === Frame.UNASKED) {
            const u = Frame.replyFromFrame(got, frame.length);
            check('unasked: ' + f.name, [u.unasked.kind, hex(u.unasked.body)], [f.opcode, f.body]);
        } else {
            const r2 = Frame.replyFromFrame(got, frame.length);
            if (body.length - 1 <= 253) {
                check(
                    'reply form: ' + f.name,
                    [r2.reqNo, arr(r2.reply)],
                    [f.request, [1 + body.length, body[0], f.opcode, ...arr(body.subarray(1))]]
                );
                check(
                    'reply form and back: ' + f.name,
                    hex(Frame.replyToWire(r2.reply, f.request)),
                    f.frame
                );
            } else {
                check(
                    'a reply above the reply form: ' + f.name,
                    [r2.tooLong, r2.reqNo, r2.opcode],
                    [body.length - 1, f.request, f.opcode]
                );
            }
        }
    }
}

// ───────────────────────── 2. the sequences ─────────────────────────
console.log("=== the sequences for the controller's reader ===");
function runSequence(pieces) {
    const stream = Frame.byteStream((c) => Uint8Array.from([2, 0, Frame.commandOpcode(c)]));
    const ran = [];
    for (const p of pieces)
        for (const out of stream.feed(p)) ran.push([out.reqNo, out.opcode, hex(out.body)]);
    return { ran, stream };
}
{
    check('there are 19 sequences', V.sequences.length, 19);
    for (const s of V.sequences) {
        const pieces = s.writes.map((w) => un(w[1]));
        const a = runSequence(pieces);
        check(s.name + ': the commands that run', a.ran, s.expect);
        check(s.name + ': nothing is left waiting', a.stream.partial, 0);
        const b = runSequence(bytewise(cat(...pieces)));
        check(s.name + ': the same a byte at a time (no rule has a time in it)', b.ran, s.expect);
    }
}

// ───────────────────────── 3. the host's byte streams ─────────────────────────
console.log("=== the byte streams for a host's reader ===");
{
    check('there are 6 streams', V.replies.length, 6);
    for (const s of V.replies) {
        const data = un(s.bytes);
        check(s.name + ': the frames found', frames([data], BACK), s.expect);
        check(s.name + ': the same a byte at a time', frames(bytewise(data), BACK), s.expect);
        const rx = Frame.replyReader();
        // A reply of more than 253 payload bytes has no reply form (see the header of the
        // frame file): the reader names it and its length, and gives no reply.
        const got = rx
            .feed(data)
            .filter((g) => g.reply || g.unasked || g.tooLong)
            .map((g) =>
                g.unasked
                    ? [0, g.unasked.kind, hex(g.unasked.body)]
                    : g.tooLong
                      ? [g.reqNo, g.opcode, 'too long: ' + g.tooLong]
                      : [g.reqNo, g.reply[2], hex([g.reply[1], ...arr(g.reply.subarray(3))])]
            );
        const want = s.expect.map((e) =>
            e[2].length / 2 - 1 > 253 ? [e[0], e[1], 'too long: ' + (e[2].length / 2 - 1)] : e
        );
        check(s.name + ': as replies and unasked frames', got, want);
    }
}

// ───────────────────────── 4. the three reading rules ─────────────────────────
console.log('=== the reading rules ===');
{
    const stop = Frame.commandToWire([1, 0x30], 7);
    const allOn = Frame.commandToWire([2, 0xff, 3], 8);
    check(
        'Stop and all on are the frames of the vectors',
        [hex(stop), hex(allOn)],
        ['f501000730b05d', 'f5020008ff03b2cf']
    );

    check(
        'a marker always starts a new frame: the unfinished one is dropped',
        [
            frames([cat(allOn.subarray(0, 5), stop)], TO),
            drops([cat(allOn.subarray(0, 5), stop)], TO)
        ],
        [[[7, 0x30, '']], [[5, 'unfinished']]]
    );
    check(
        'the marker twice',
        [frames([cat([0xf5], stop)], TO), drops([cat([0xf5], stop)], TO)],
        [[[7, 0x30, '']], [[1, 'unfinished']]]
    );
    const badEsc = cat(allOn.subarray(0, 5), [0xf6, 0x03], allOn.subarray(5), stop);
    check(
        'the escape byte before a byte other than 01 and 02 ends the frame',
        [frames([badEsc], TO), drops([badEsc], TO)],
        [
            [[7, 0x30, '']],
            [
                [7, 'escape'],
                [3, 'outside']
            ]
        ]
    );
    const escMarker = cat(allOn.subarray(0, 5), [0xf6], stop);
    check(
        'the escape byte before a marker: the marker starts a frame',
        [frames([escMarker], TO), drops([escMarker], TO)],
        [[[7, 0x30, '']], [[6, 'unfinished']]]
    );
    check(
        'length 0 and a length above the limit end the frame',
        [
            drops([un('f50000')], TO),
            drops([un('f5be1f')], TO),
            drops([un('f50f10')], BACK),
            drops([un('f50e10')], BACK)
        ],
        [[[3, 'length']], [[3, 'length']], [[3, 'length']], []]
    );
    const wrong = Uint8Array.from(allOn);
    wrong[wrong.length - 1] ^= 1;
    check(
        'a whole frame with a wrong check sum is dropped as a whole',
        [frames([cat(wrong, stop)], TO), drops([cat(wrong, stop)], TO)],
        [[[7, 0x30, '']], [[wrong.length, 'sum']]]
    );
    check(
        'bytes before a marker are dropped, and counted in one piece',
        [
            frames([cat([1, 0x30, 2, 0xff, 1], stop)], TO),
            drops([cat([1, 0x30, 2, 0xff, 1], stop)], TO)
        ],
        [[[7, 0x30, '']], [[5, 'outside']]]
    );
    // A frame inside the data of another one is never a frame on the wire.
    const inner = Frame.buildFrame(8, 0xff, [0]); // all on at range 0
    const chunk = Frame.buildFrame(19, 0x89, cat([0, 0, 0, 0], inner, new Uint8Array(20)));
    let ranOther = 0;
    for (let cut = 1; cut < chunk.length; cut++) {
        const got = frames([cat(chunk.subarray(0, cut), stop)], TO);
        if (JSON.stringify(got) !== JSON.stringify([[7, 0x30, '']])) ranOther++;
    }
    check(
        'an upload chunk that holds an all-on frame, cut at any byte, then Stop: only Stop is read',
        ranOther,
        0
    );
    const half = Frame.reader(TO);
    half.feed(allOn.subarray(0, 4));
    check('a frame under way: its bytes so far', half.partial, 4);
    half.reset();
    check('reset forgets it', [half.partial, half.feed(allOn.subarray(4)).length], [0, 1]);

    // The work is linear in the bytes, whatever they are (the first link copied its
    // receive buffer for every marker: 64 KiB of markers took a quarter of a second).
    const mib = 1 << 20;
    const cases = {
        markers: new Uint8Array(mib).fill(0xf5),
        'starts of frames': Uint8Array.from({ length: mib }, (_, i) => (i % 3 === 0 ? 0xf5 : 0x10)),
        'bytes that are no frame': new Uint8Array(mib).fill(0x41),
        'bad escapes': Uint8Array.from({ length: mib }, (_, i) => [0xf5, 0x09, 0xf6, 0x07][i % 4])
    };
    for (const [name, data] of Object.entries(cases)) {
        const r = Frame.reader(BACK);
        const t0 = process.hrtime.bigint();
        let n = 0;
        for (let at = 0; at < data.length; at += 4096)
            n += r.feed(data.subarray(at, at + 4096)).length;
        const ms = Number(process.hrtime.bigint() - t0) / 1e6;
        checkBool(
            '1 MiB of ' + name + ' is read in well under a second',
            ms < 700 && n > 0,
            ms.toFixed(0) + ' ms, ' + n + ' events'
        );
    }
}

// ───────────────────────── 5. command form and reply form ─────────────────────────
console.log('=== the command form and the reply form ===');
{
    const one = (bytes, maxN) => events([bytes], maxN).out[0].frame;
    const streamCmd = Uint8Array.from([0x32, 0x04, 0x01, ...new Array(260).fill(0)]);
    const w = Frame.commandToWire(streamCmd, 200);
    const back = one(w, TO);
    check(
        'a streamed frame is one frame',
        [back.reqNo, back.opcode, back.body.length],
        [200, 0x32, 260]
    );
    check('and comes back in the command form', arr(Frame.commandFromFrame(back)), arr(streamCmd));

    // A command of 50 bytes that follow has the length byte 0x32, the opcode of a
    // streamed frame: an I2C write of 46 bytes.
    const i2c = Wire.encodeI2cTransfer(0x29, new Array(46).fill(0x55), 0);
    check('an I2C write of 46 bytes starts with 0x32', [i2c[0], i2c.length], [0x32, 51]);
    check('its opcode is the I2C transfer, not a streamed frame', Frame.commandOpcode(i2c), 0xb1);
    const f50 = one(Frame.commandToWire(i2c, 9), TO);
    check('and it goes out as that command', [f50.opcode, f50.body.length], [0xb1, 49]);
    check('and comes back as it was', arr(Frame.commandFromFrame(f50)), arr(i2c));
    check('a streamed frame keeps its opcode', Frame.commandOpcode(streamCmd), 0x32);

    const blk = Wire.encodeGetPatternBlock(1, 0, 184);
    check(
        'a block read is written with a 16-bit length',
        hex(one(Frame.commandToWire(blk, 14), TO).body),
        '0100000000' + '00' + 'b800'
    );
    check(
        'and reads back with the 8-bit one of the command form',
        arr(Frame.commandFromFrame(one(Frame.commandToWire(blk, 14), TO))),
        arr(blk)
    );
    const big = Frame.commandFromFrame(one(un('f509000e8c010000000000000425a8'), TO));
    check(
        'a block read of 1024 bytes keeps its 16-bit length',
        arr(big),
        [9, 0x8c, 1, 0, 0, 0, 0, 0, 0, 4]
    );

    const rep = Frame.replyReader().feed(Frame.replyToWire([4, 0, 0x30, 79, 75], 200))[0];
    check(
        'a reply: the reply form and its request number',
        [arr(rep.reply), rep.reqNo],
        [[4, 0, 0x30, 79, 75], 200]
    );
    check('an empty reply is no reply', Frame.replyToWire([], 5).length, 0);
    throws(
        'a reply whose length byte is wrong is not written',
        () => Frame.replyToWire([5, 0, 0x30], 1),
        /length byte/
    );
    // A reply that the reply form cannot hold is written from its parts.
    const payload = Uint8Array.from({ length: 1036 }, (_, i) => i & 0xff);
    const long = Frame.replyToWire({ status: 0, opcode: 0x8c, payload }, 14);
    const lf = one(long, BACK);
    check(
        'a block of 1024 bytes as a reply frame',
        [
            lf.reqNo,
            lf.opcode,
            lf.body.length,
            lf.body[0],
            hex(lf.body.subarray(1)) === hex(payload)
        ],
        [14, 0x8c, 1037, 0, true]
    );
    const lr = Frame.replyReader().feed(long)[0];
    check(
        'the host has no reply form for it',
        [lr.tooLong, lr.reqNo, lr.opcode, lr.reply],
        [1036, 14, 0x8c, undefined]
    );
}

// ───────────────────────── 6. what is not there, and the limits ─────────────────────────
console.log('=== what the wire format does not have, and the limits ===');
{
    throws(
        'the raw download 0x84 is retired',
        () => Frame.commandToWire([3, 0x84, 1, 0], 1),
        /retired/
    );
    throws('the raw archive 0x8A is retired', () => Frame.commandToWire([1, 0x8a], 1), /retired/);
    throws(
        'the raw pattern upload 0x85 (opcode first) is refused',
        () => Frame.commandToWire([0x85, 1, 2, 3], 1),
        /old form|retired/
    );
    throws(
        'the raw firmware upload 0xE0 (opcode first) is refused',
        () => Frame.commandToWire([0xe0, 1, 2, 3], 1),
        /old form|retired/
    );
    throws(
        'the old pattern-name form (opcode first) is refused',
        () => Frame.commandToWire([0x83, 9, 9, 9, 9], 1),
        /old form/
    );
    // An upload of the old form whose size also fits the command form: [0x85, index 1,
    // 123 as u64, 123 bytes] is 134 bytes, "a length byte 0x85 and 133 bytes that follow",
    // and its second byte would be the opcode: 0x01, a reset (review of 2026-12-31).
    const upload123 = Wire.encodeSetPatternFile(1, new Uint8Array(123));
    check(
        'a pattern upload of 123 bytes also fits the command form, with the opcode 0x01',
        [upload123.length, upload123[0], 1 + upload123[0], upload123[1]],
        [134, 0x85, 134, 0x01]
    );
    throws(
        'it is refused as the upload it is',
        () => Frame.commandToWire(upload123, 1),
        /0x85 in its old form/
    );
    const fw216 = Wire.encodeSetFirmwareFile(new Uint8Array(216));
    check(
        'a firmware upload of 216 bytes also fits the command form',
        [fw216.length, 1 + fw216[0], fw216[1]],
        [225, 225, 216]
    );
    throws('it is refused too', () => Frame.commandToWire(fw216, 1), /0xe0 in its old form/);
    const name128 = [0x83, 1, 0, 128, ...new Array(128).fill(0x41)];
    check(
        'a pattern name of the old form with 128 characters fits it as well',
        name128.length,
        1 + 0x83
    );
    throws('and is refused', () => Frame.commandToWire(name128, 1), /0x83 in its old form/);
    for (const size of [0, 1, 122, 124, 200, 5000])
        throws(
            'an upload of ' + size + ' bytes is refused',
            () => Frame.commandToWire(Wire.encodeSetPatternFile(1, new Uint8Array(size)), 1),
            /old form/
        );
    // An old form that was cut short is no whole old form, and can fit the command form:
    // an upload of 124 bytes less its last byte is 134 bytes, "a length byte 0x85 and
    // 133 bytes that follow", second byte 0x01. The bytes do not say what was meant, so
    // every command that starts with 0x83, 0x85 or 0xE0 is refused (review of 2026-12-31).
    const cut124 = Wire.encodeSetPatternFile(1, new Uint8Array(124).fill(7)).slice(0, -1);
    check(
        'an upload of 124 bytes less its last byte fits the command form, opcode 0x01',
        [cut124.length, cut124[0], cut124[1]],
        [134, 0x85, 0x01]
    );
    throws('it is refused', () => Frame.commandToWire(cut124, 1), /0x85: the old form.*cut short/);
    const cutFw = Wire.encodeSetFirmwareFile(new Uint8Array(217).fill(7)).slice(0, -1);
    checkBool(
        'a firmware upload less its last byte fits the command form too',
        cutFw.length === 1 + cutFw[0] && cutFw[0] === 0xe0
    );
    throws('and is refused', () => Frame.commandToWire(cutFw, 1), /0xe0: the old form.*cut short/);
    for (const n of [0x83, 0x85, 0xe0])
        throws(
            'a command with ' +
                n +
                ' bytes after its length byte is refused: it starts like an old form',
            () => Frame.commandToWire([n, 0xb1, 0x29, 64, ...new Array(n - 3).fill(1)], 1),
            /does not send it on this wire form/
        );
    for (const n of [0x82, 0x84, 0x86, 0xdf, 0xe1])
        checkBool(
            'a command with ' + n + ' bytes after its length byte is written',
            Frame.commandToWire([n, 0xb1, 0x29, 64, ...new Array(n - 3).fill(1)], 1).length > 0
        );
    throws(
        'a command whose length byte is wrong',
        () => Frame.commandToWire([5, 0xac], 1),
        /length/
    );
    throws('one byte is no command', () => Frame.commandToWire([1], 1), /length and an opcode/);
    for (const bad of [0, 256, -1, 1.5, NaN, undefined])
        throws(
            'request number ' + bad + ' is refused',
            () => Frame.commandToWire([1, 0x30], bad),
            /1 to 255/
        );
    check(
        'request number 255 is written',
        events([Frame.commandToWire([1, 0x30], 255)], TO).out[0].frame.reqNo,
        255
    );

    // The limit is 255 (the first text of version 2 said 67, which cut an I2C write to
    // 63 bytes). 255 is also the most the command form holds.
    const ok255 = [255, 0xb1, ...new Array(254).fill(0)];
    check(
        'a command of 255 bytes is the longest',
        events([Frame.commandToWire(ok255, 1)], TO).out[0].frame.body.length,
        254
    );
    const back255 = Frame.commandFromFrame(
        events([Frame.commandToWire(ok255, 1)], TO).out[0].frame
    );
    check(
        'and the controller side reads it back as the same command (a body of 254 bytes)',
        back255 && [back255.length, hex(back255) === hex(Uint8Array.from(ok255))],
        [256, true]
    );
    check(
        'a body of 255 bytes has no command form',
        Frame.commandFromFrame({ reqNo: 1, opcode: 0x89, body: new Uint8Array(255) }),
        null
    );
    checkBool(
        'the longest I2C write of the shared encoder (64 bytes) fits',
        Frame.commandToWire(Wire.encodeI2cTransfer(0x29, new Array(64).fill(1), 0), 1).length > 0
    );
    const maxStream = Uint8Array.from([
        0x32,
        8124 & 0xff,
        8124 >>> 8,
        ...new Array(8124).fill(0xf5)
    ]);
    const worst = Frame.commandToWire(maxStream, 18);
    checkBool(
        'the largest streamed frame with every byte F5 is twice as long on the wire',
        worst.length >= 6 + 2 * 8124
    );
    check('and reads back', events([worst], TO).out[0].frame.body.length, 8124);
    throws(
        'a streamed frame above 8125 is refused',
        () => Frame.commandToWire([0x32, 8125 & 0xff, 8125 >>> 8, ...new Array(8125).fill(0)], 1),
        /more than the 8125/
    );
    check(
        'the limits and the feature bit',
        [Frame.MAX_N_TO_CONTROLLER, Frame.MAX_N_COMMAND, Frame.MAX_N_REPLY, Frame.FEATURE_BIT],
        [8125, 255, 4110, 20]
    );
    check(
        'no time is in this file',
        [Frame.PARTIAL_MS, typeof Frame.byteStream(() => []).due],
        [undefined, 'undefined']
    );
}

// ───────────────────────── 7. the host's reader ─────────────────────────
console.log("=== the host's reader ===");
{
    const R = (reply, no) => Frame.replyToWire(reply, no);
    const mode = R([18, 0, 0x1e, ...new Array(16).fill(0)], 9);
    const stopOk = R([2, 0, 0x30], 5);
    const kinds = (got) =>
        got.map((g) =>
            g.reply
                ? ['reply', g.reqNo, g.reply[2]]
                : g.unasked
                  ? ['unasked', g.unasked.kind]
                  : g.tooLong
                    ? ['tooLong', g.reqNo]
                    : ['stray', g.stray, g.why || 'no status']
        );

    let rx = Frame.replyReader();
    check(
        'a cut reply, then a whole one: the whole one is read at once',
        kinds(rx.feed(cat(mode.subarray(0, 12), stopOk))),
        [
            ['stray', 12, 'unfinished'],
            ['reply', 5, 0x30]
        ]
    );
    rx = Frame.replyReader();
    const damaged = Uint8Array.from(mode);
    damaged[10] ^= 0x04;
    check('a damaged reply, then the same one whole', kinds(rx.feed(cat(damaged, mode))), [
        ['stray', mode.length, 'sum'],
        ['reply', 9, 0x1e]
    ]);
    rx = Frame.replyReader();
    check(
        'the same reply twice: both are given, with their number (the link takes one)',
        kinds(rx.feed(cat(stopOk, stopOk))),
        [
            ['reply', 5, 0x30],
            ['reply', 5, 0x30]
        ]
    );
    rx = Frame.replyReader();
    check('half a reply waits', [kinds(rx.feed(mode.subarray(0, 9))), rx.partial], [[], 9]);
    check(
        'its rest finishes it',
        [kinds(rx.feed(mode.subarray(9))), rx.partial],
        [[['reply', 9, 0x1e]], 0]
    );
    rx = Frame.replyReader();
    check(
        'debug text between two replies',
        kinds(rx.feed(cat(stopOk, Frame.buildFrame(0, 1, Buffer.from('boot ok')), mode))),
        [
            ['reply', 5, 0x30],
            ['unasked', 1],
            ['reply', 9, 0x1e]
        ]
    );
    rx = Frame.replyReader();
    check(
        'a frame with a request number and no status byte is no reply',
        kinds(rx.feed(Frame.buildFrame(5, 0x30, []))),
        [['stray', 7, 'no status']]
    );
    rx = Frame.replyReader();
    check(
        'bytes of the old reply form are dropped',
        kinds(rx.feed(Uint8Array.from([2, 0, 0x30, 0]))),
        [['stray', 4, 'outside']]
    );
    rx = Frame.replyReader();
    const p253 = rx.feed(Frame.buildFrame(5, 0x8c, [0, ...new Array(253).fill(7)]))[0];
    check('253 bytes of payload fit the reply form', p253.reply.length, 256);
    const p254 = rx.feed(Frame.buildFrame(5, 0x8c, [0, ...new Array(254).fill(7)]))[0];
    check('254 do not', [p254.tooLong, p254.reqNo, p254.opcode], [254, 5, 0x8c]);
    rx = Frame.replyReader();
    const esc = R([4, 0, 0x17, 0xf5, 0x01], 4);
    const at = arr(esc).indexOf(0xf6) + 1;
    check(
        'a reply parted inside an escape is read whole',
        [kinds(rx.feed(esc.subarray(0, at))), kinds(rx.feed(esc.subarray(at)))],
        [[], [['reply', 4, 0x17]]]
    );
    rx = Frame.replyReader();
    rx.feed(mode.subarray(0, 9));
    rx.reset();
    check(
        'reset drops half a reply; its rest is then no frame',
        kinds(rx.feed(cat(mode.subarray(9), stopOk))),
        [
            ['stray', mode.length - 9, 'outside'],
            ['reply', 5, 0x30]
        ]
    );
}

// ───────────────────────── 8. the simulated controller's side ─────────────────────────
console.log('=== the controller side: byteStream ===');
{
    const seen = [];
    const stream = Frame.byteStream((c) => {
        seen.push(arr(c));
        return Uint8Array.from([4, 0, Frame.commandOpcode(c), 79, 75]);
    });
    const answers = (outs) => outs.map((o) => [o.reqNo, o.opcode, hex(o.bytes)]);
    const stop = Frame.commandToWire([1, 0x30], 21);
    check('a command runs and is answered with its number', answers(stream.feed(stop)), [
        [21, 0x30, hex(Frame.replyToWire([4, 0, 0x30, 79, 75], 21))]
    ]);
    check('the handler got the command form', seen, [[1, 0x30]]);

    check(
        'a command with request number 0 is not run and gets no reply',
        [answers(stream.feed(Frame.buildFrame(0, 0x30, []))), seen.length],
        [[], 1]
    );
    const tooLong = stream.feed(Frame.buildFrame(22, 0xb1, new Array(255).fill(0)));
    const tl = Frame.replyReader().feed(tooLong[0].bytes)[0];
    check(
        'a command above 255 bytes is refused with status 1, and not run',
        [tl.reply[1], tl.reqNo, seen.length],
        [1, 22, 1]
    );
    const chunk = stream.feed(Frame.buildFrame(23, 0x89, new Array(400).fill(1)));
    check(
        'an upload chunk has no command form: the model does not know it',
        [Frame.replyReader().feed(chunk[0].bytes)[0].reply[1], seen.length],
        [3, 1]
    );

    // half a command, then a whole one: the marker of the second ends the first
    const allOn = Frame.commandToWire([2, 0xff, 3], 24);
    check(
        'half a command runs nothing',
        [answers(stream.feed(allOn.subarray(0, 5))), stream.partial],
        [[], 5]
    );
    check(
        'a whole one behind it runs, the half never does',
        [stream.feed(stop).length, seen.length, stream.partial],
        [1, 2, 0]
    );
    const wrong = Uint8Array.from(allOn);
    wrong[5] ^= 1;
    stream.feed(wrong);
    stream.feed(Uint8Array.from([1, 0x30]));
    stream.feed(cat(allOn.subarray(0, 5), [0xf6, 0x09]));
    check('a damaged command, bytes of the old form and a bad escape run nothing', seen.length, 2);

    const counters = stream.feed(Frame.commandToWire([1, 0x9c], 30));
    const body = Frame.replyReader().feed(counters[0].bytes)[0].reply;
    const u32 = (i) =>
        (body[4 + 4 * i] |
            (body[5 + 4 * i] << 8) |
            (body[6 + 4 * i] << 16) |
            (body[7 + 4 * i] << 24)) >>>
        0;
    check(
        'the link counters: version 2, then run, bad frames, unfinished, refused, bytes dropped, replies, replies dropped',
        [body.length, body[1], body[2], body[3], [0, 1, 2, 3, 4, 5, 6].map(u32)],
        [3 + 1 + 28, 0, 0x9c, 2, [4, 2, 1, 2, 5 + wrong.length + 2 + 7, 4, 0]]
    );
    check("they are not the model's business", seen.length, 2);

    stream.feed(allOn.subarray(0, 4));
    stream.reset();
    check('reset drops half a command', stream.partial, 0);
}

console.log('\n' + passed + ' / ' + (passed + failed) + ' checks passed');
process.exit(failed ? 1 : 0);
