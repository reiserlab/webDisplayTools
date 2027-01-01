#!/usr/bin/env node
/**
 * js/g6/frame.js against the test vectors of "G6 controller link: wire format, version 2".
 *
 * Run: node tests/test-g6-frame.js
 *
 * THE VECTORS ARE THE FIRMWARE'S (command-frame-vectors-v2-2026-12-31.json, copied to
 * tests/fixtures/g6-command-frame-vectors-v2.json; its SHA-256 is pinned below). The
 * controller firmware, the Python library and these tools are built from that file: a
 * change of the fixture is a change of the wire format.
 *
 *   1. the frames of the vectors: built, read back, cut, with one bit wrong
 *   2. the sequences of the vectors, on the controller built from the firmware (sim/)
 *   3. the byte streams of the vectors for a host's reader
 *   4. the three reading rules, and the work a reader does
 *   5. what is no command, and the limits
 *   6. the host's reader: a damaged, a cut and a doubled reply, unasked frames
 */
'use strict';

const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const Frame = require('../js/g6/frame.js');
const Wire = require('../js/g6/wire.js');
const { controller } = require('./g6-sim-controller.js');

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
            if (!Frame.RETIRED.includes(f.opcode) && f.request > 0)
                check(
                    'as a command: ' + f.name,
                    hex(Frame.commandFrame({ opcode: f.opcode, body }, f.request)),
                    f.frame
                );
        } else if (f.request === Frame.UNASKED) {
            const u = Frame.replyOf(got, frame.length);
            check('unasked: ' + f.name, [u.unasked.kind, hex(u.unasked.body)], [f.opcode, f.body]);
        } else {
            const r2 = Frame.replyOf(got, frame.length);
            check(
                'as a reply: ' + f.name,
                [r2.reqNo, r2.reply.status, r2.reply.opcode, hex(r2.reply.payload), r2.reply.ok],
                [f.request, body[0], f.opcode, hex(body.subarray(1)), body[0] === 0]
            );
        }
    }
}

// ───────────────────────── 2. the sequences ─────────────────────────
async function sequences() {
    console.log('=== the sequences, on the controller built from the firmware ===');
    check('there are 19 sequences', V.sequences.length, 19);
    for (const s of V.sequences) {
        const pieces = s.writes.map((w) => un(w[1]));
        for (const [how, writes] of [
            ['as written', pieces],
            ['a byte at a time', bytewise(cat(...pieces))]
        ]) {
            const ctl = await controller({ patterns: [] });
            for (const w of writes) ctl.write(w);
            check(
                s.name + ', ' + how + ': the commands that run',
                ctl.state.log,
                s.expect.map((e) => e[1])
            );
        }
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
        const got = rx
            .feed(data)
            .filter((g) => g.reply || g.unasked)
            .map((g) =>
                g.unasked
                    ? [0, g.unasked.kind, hex(g.unasked.body)]
                    : [g.reqNo, g.reply.opcode, hex([g.reply.status, ...g.reply.payload])]
            );
        check(s.name + ': as replies and unasked frames', got, s.expect);
    }
}

// ───────────────────────── 4. the three reading rules ─────────────────────────
console.log('=== the reading rules ===');
{
    const stop = Frame.commandFrame(Wire.encodeStop(), 7);
    const allOn = Frame.commandFrame(Wire.encodeAllOn(3), 8);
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

// ───────────────────────── 5. commands, and the limits ─────────────────────────
console.log('=== what is no command, and the limits ===');
{
    const body = (n) => ({ body: new Uint8Array(n) });
    const no = (name, command, reqNo, re) => {
        let msg = null;
        try {
            Frame.commandFrame(command, reqNo);
        } catch (e) {
            msg = e.message;
        }
        checkBool(name, msg !== null && re.test(msg), msg === null ? 'it was built' : msg);
    };
    for (const n of [0, 256, -1, 1.5, undefined])
        no('request number ' + n, Wire.encodeStop(), n, /request number must be 1 to 255/);
    for (const [name, c] of [
        ['bytes', Uint8Array.from([1, 0x30])],
        ['nothing', null],
        ['a list as the body', { opcode: 1, body: [] }],
        ['no opcode', { body: new Uint8Array(0) }],
        ['opcode 256', { opcode: 256, body: new Uint8Array(0) }]
    ])
        no(name + ' is no command', c, 1, /a command is/);
    check('the retired commands', Frame.RETIRED, [0x84, 0x8a, 0x85, 0xe0]);
    for (const opcode of Frame.RETIRED) no('retired', { opcode, ...body(2) }, 1, /retired/);
    check(
        'the limits: to the controller, other commands, replies',
        [Frame.MAX_N_TO_CONTROLLER, Frame.MAX_N_COMMAND, Frame.MAX_N_REPLY],
        [8125, 255, 4110]
    );
    check('the commands that may be long', Frame.LONG_COMMANDS, [0x32, 0x89]);
    for (const opcode of Frame.LONG_COMMANDS) {
        Frame.commandFrame({ opcode, ...body(8124) }, 1);
        no('a long one above the limit', { opcode, ...body(8125) }, 1, /more than the 8125/);
    }
    Frame.commandFrame({ opcode: 0xb1, ...body(254) }, 1);
    no('another one above its limit', { opcode: 0xb1, ...body(255) }, 1, /more than the 255/);
}

// ───────────────────────── 6. the host's reader ─────────────────────────
console.log("=== the host's reader ===");
{
    // (length, status, opcode, payload) as a frame
    const R = (b, no) => Frame.buildFrame(no, b[2], [b[1], ...b.slice(3)]);
    const mode = R([18, 0, 0x1e, ...new Array(16).fill(0)], 9);
    const stopOk = R([2, 0, 0x30], 5);
    const kinds = (got) =>
        got.map((g) =>
            g.reply
                ? ['reply', g.reqNo, g.reply.opcode]
                : g.unasked
                  ? ['unasked', g.unasked.kind]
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
    const most = rx.feed(Frame.buildFrame(5, 0x8c, [0, ...new Array(4108).fill(7)]))[0];
    check('the longest reply', most.reply.payload.length, 4108);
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

(async () => {
    await sequences();
    console.log(passed + ' / ' + (passed + failed) + ' checks passed');
    process.exit(failed ? 1 : 0);
})().catch((e) => {
    console.error('test crashed:', e);
    process.exit(1);
});
