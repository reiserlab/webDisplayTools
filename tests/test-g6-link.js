#!/usr/bin/env node
/**
 * js/g6/link.js: the life of a request in every order of its events, each source of these
 * events on a fake port (tests/g6-fake-port.js) with a scripted device, and the link with the
 * controller that is built from the firmware (sim/).
 * The rules for opening, closing and losing a port: tests/test-g6-link-recovery.js.
 *
 * Run: node tests/test-g6-link.js
 */
'use strict';
const fs = require('fs');
const path = require('path');
const Link = require('../js/g6/link.js');
const Wire = require('../js/g6/wire.js');
const Frame = require('../js/g6/frame.js');
const Firmware = require('../sim/arena-sim-page.js');
const Sim = require('./g6-fake-port.js');
const { controller, plugged } = require('./g6-sim-controller.js');
const V = JSON.parse(
    fs.readFileSync(path.join(__dirname, 'fixtures/g6-command-frame-vectors-v2.json'), 'utf8')
);

let passed = 0;
let failed = 0;
function ok(name, cond, info) {
    if (cond) passed++;
    else {
        failed++;
        console.log('  FAIL  ' + name + (info === undefined ? '' : ' — ' + info));
    }
}
const same = (name, got, want) =>
    ok(
        name,
        JSON.stringify(got) === JSON.stringify(want),
        'got ' + JSON.stringify(got) + ', expected ' + JSON.stringify(want)
    );
const section = (t) => console.log('\n=== ' + t + ' ===');
const sleep = (ms = 5) => new Promise((r) => setTimeout(r, ms));
// → the error a promise rejects with, or null
const errorOf = (p) =>
    p.then(
        () => null,
        (e) => e
    );
const un = (h) => Uint8Array.from(Buffer.from(h.replace(/\s+/g, ''), 'hex'));
const text = (b) => Buffer.from(b).toString();

const STOP = Wire.encodeStop();
const INFO = Wire.encodeGetControllerInfo();

// A device the test answers for: it keeps the frames that arrive.
function scripted(linkOptions) {
    const dev = { frames: [], onData: null, auto: null };
    dev.write = (bytes) => {
        for (const ev of Frame.reader(Frame.MAX_N_TO_CONTROLLER).feed(bytes)) {
            if (!ev.frame) continue;
            dev.frames.push(ev.frame);
            if (dev.auto) dev.auto(ev.frame);
        }
    };
    dev.last = () => dev.frames[dev.frames.length - 1];
    // body = status, payload
    dev.send = (reqNo, opcode, body) => dev.onData(Frame.buildFrame(reqNo, opcode, body));
    dev.answer = (body = [0], f = dev.last()) => dev.send(f.reqNo, f.opcode, body);
    const port = new Sim.Port(dev);
    const serial = Sim.installSerial([port]);
    const logs = [];
    const order = [];
    const link = new Link(
        Object.assign(
            {
                onLog: (l) => logs.push(l),
                onError: (e) => order.push('error ' + (e.code || e.message)),
                onDisconnect: () => order.push('disconnect')
            },
            linkOptions
        )
    );
    return { dev, port, serial, link, logs, order };
}

process.on('unhandledRejection', (e) => ok('no unhandled rejection', false, e && e.stack));
let finished = false;
process.on('exit', () => {
    if (!finished) {
        console.log('FAIL  the test ended before its summary (a promise never settled)');
        process.exitCode = 1;
    }
});

function everyOrder() {
    section('the life of a request: every order of its events');
    const LOST = new Error('device lost');
    const EVENTS = {
        W: () => ({ type: 'written' }),
        F: () => ({ type: 'writeFailed', error: new Error('device gone') }),
        R: () => ({ type: 'reply', reply: 'the reply' }),
        D: () => ({ type: 'deadline' }),
        C: () => ({ type: 'connectionEnd', error: LOST })
    };
    const fresh = () => Link.newRequest({ reqNo: 7, opcode: 0x30, timeoutMs: 2000 });
    const orders = [];
    const grow = (sofar) => {
        orders.push(sofar);
        if (sofar.length < 5) for (const k of Object.keys(EVENTS)) grow(sofar + k);
    };
    grow('');
    same('orders tried', orders.length, 3906);
    const bad = {};
    const note = (what, order) => (bad[what] = bad[what] || []).push(order);
    let answers = 0;
    for (const order of orders) {
        const req = fresh();
        let over = false;
        let seen = '';
        for (const k of order) {
            const before = JSON.stringify(req);
            const end = Link.requestStep(req, EVENTS[k]());
            if (over) {
                if (end) note('a request ends once', order);
                if (JSON.stringify(req) !== before) note('an ended request does not change', order);
                continue;
            }
            const W = seen.includes('W');
            const R = seen.includes('R');
            seen += k;
            // What must follow, from the rules in the head of js/g6/link.js.
            let want = null;
            if (k === 'W') want = R ? 'reply' : null;
            else if (k === 'R') want = W ? 'reply' : null;
            else if (k === 'F') want = 'ARENA_WRITE_FAILED +end';
            else if (k === 'D') want = W ? 'timeout' : 'ARENA_WRITE_STALLED +drop +end';
            else if (W) want = 'lost';
            else want = (R ? 'ARENA_WRITE_STALLED' : 'lost') + ' +drop';
            let got = null;
            if (end) {
                got = end.reply
                    ? 'reply'
                    : end.error === LOST
                      ? 'lost'
                      : end.error.code ||
                        (/response timeout/.test(end.error.message) ? 'timeout' : 'other');
                if (end.dropPortQueue) got += ' +drop';
                if (end.endConnection) got += ' +end';
                over = true;
                if (end.reply) answers++;
            }
            if (got !== want) note(k + ' after "' + seen.slice(0, -1) + '": ' + want, got);
        }
        if (over !== req.over) note('over is told', order);
    }
    same('every order follows the rules', bad, {});
    ok('some orders end with an answer', answers > 100, answers);

    // Total: nothing makes it throw.
    const evil = {
        get message() {
            throw new Error('no message');
        },
        toString() {
            throw new Error('no text');
        }
    };
    let threw = null;
    try {
        for (const error of [undefined, null, 'text', 7, evil])
            for (const reply of [false, true])
                for (const type of ['writeFailed', 'connectionEnd', 'no such event']) {
                    const req = fresh();
                    if (reply) Link.requestStep(req, EVENTS.R());
                    const end = Link.requestStep(req, { type, error });
                    if (type === 'writeFailed' && !(end.error instanceof Error)) threw = 'no error';
                }
    } catch (e) {
        threw = e;
    }
    same('it does not throw, whatever the port throws', threw, null);
}

async function requestNumbers() {
    section('request numbers');
    const t = scripted();
    await t.link.connect();
    const ask = async () => {
        const p = t.link.send(STOP);
        await sleep(1);
        t.dev.answer();
        await p;
        return t.dev.last().reqNo;
    };
    const first = await ask();
    ok('the first is 1 to 255', first >= 1 && first <= 255, first);
    t.link._reqNo = 253;
    same(
        '253 is followed by 254, 255, 1, 2',
        [await ask(), await ask(), await ask(), await ask()],
        [254, 255, 1, 2]
    );
    await t.link.close();
    const random = Math.random;
    const starts = [];
    for (const r of [0, 0.3, 0.999999]) {
        Math.random = () => r;
        await t.link.connect();
        Math.random = random;
        starts.push(await ask());
        await t.link.close();
    }
    ok(
        'a random start at every open, 1 to 255 at both ends',
        new Set(starts).size === 3 && starts.every((n) => n >= 1 && n <= 255),
        starts
    );
    // A command refused before the port takes no number.
    await t.link.connect();
    const n = await ask();
    const bads = [{ opcode: 0x84, body: new Uint8Array(0) }, [1, 0x30], null];
    for (const bad of bads)
        same('refused before the wire', (await errorOf(t.link.send(bad))).code, 'ARENA_NOT_SENT');
    same('… and no number was used', await ask(), (n % 255) + 1);
    same('… nor counted', t.link.counts.unanswered, 0);
    await t.link.close();
    t.serial.stop();
}

async function matching() {
    section('whose reply it is');
    const t = scripted();
    await t.link.connect();
    let p = t.link.send(STOP, { timeoutMs: 400 });
    await sleep();
    const { reqNo } = t.dev.last();
    t.dev.send((reqNo % 255) + 1, 0x30, [0, 1]);
    t.dev.send(reqNo, 0xc2, [0, 2]);
    await sleep();
    same('another number, another opcode: dropped', t.link.counts.droppedFrames, 2);
    ok('… and the request still waits', t.link.pending.inFlight);
    t.dev.send(reqNo, 0x30, [0, 3]);
    t.dev.send(reqNo, 0x30, [0, 4]);
    const r = await p;
    same('its own reply, typed', [r.status, r.opcode, [...r.payload], r.ok], [0, 0x30, [3], true]);
    await sleep();
    same('a second copy is dropped', t.link.counts.droppedFrames, 3);

    // The reply of a request that was given up comes while the same command, for another
    // pattern, is on the wire.
    p = errorOf(t.link.send(Wire.encodeGetPatternInfo(1), { timeoutMs: 30 }));
    await sleep();
    const old = t.dev.last();
    ok('a timeout says so', /^response timeout after 30 ms/.test((await p).message));
    ok('… and the connection goes on', t.link.connected);
    p = t.link.send(Wire.encodeGetPatternInfo(2), { timeoutMs: 400 });
    await sleep();
    t.dev.answer([0, 20], old);
    await sleep();
    t.dev.answer([0, 16]);
    same('a late reply does not answer the next request', [...(await p).payload], [16]);

    // A refusal is a reply.
    p = t.link.send(STOP);
    await sleep();
    t.dev.answer([13, ...Buffer.from('no')]);
    const no = await p;
    same('a refusal resolves', [no.status, no.ok, text(no.payload)], [13, false, 'no']);

    // Unasked frames.
    p = t.link.send(STOP);
    await sleep();
    t.dev.send(0, Frame.UNASKED_DEBUG_TEXT, Buffer.from('loop 3 ms'));
    t.dev.send(0, 0x7e, [1]);
    await sleep();
    ok('a frame nobody asked for answers nothing', t.link.pending.inFlight);
    ok('… debug text is logged', t.logs.includes('  dbg loop 3 ms'));
    // Noise, a damaged reply, a cut one, then the whole one in single bytes.
    const whole = Frame.buildFrame(t.dev.last().reqNo, 0x30, [0, 0xf5, 0xf6]);
    const damaged = whole.slice();
    damaged[damaged.length - 3] ^= 4;
    t.port.inject([1, 2, 3]);
    t.port.inject(damaged);
    t.port.inject(whole.subarray(0, 6));
    for (const b of whole) t.port.inject([b]);
    same(
        'noise, a damaged and a cut reply before the whole one',
        [...(await p).payload],
        [0xf5, 0xf6]
    );
    ok(
        '… the bytes are counted',
        t.logs.some((l) => /stray byte/.test(l))
    );

    for (const f of V.frames) {
        if (f.direction !== 'controller to host' || f.request === 0) continue;
        t.link._reqNo = f.request === 1 ? 255 : f.request - 1;
        const q = t.link.send({ opcode: f.opcode, body: new Uint8Array(0) }, { timeoutMs: 400 });
        await sleep();
        t.port.inject(un(f.frame));
        const got = await q;
        same(
            'vector "' + f.name + '"',
            [got.opcode, got.status, ...got.payload],
            [f.opcode, ...un(f.body)]
        );
    }

    // 1 MiB of markers does not slow the reader down.
    p = t.link.send(STOP, { timeoutMs: 5000 });
    await sleep();
    const t0 = Date.now();
    for (let i = 0; i < 16; i++) t.port.inject(new Uint8Array(65536).fill(0xf5));
    t.dev.answer();
    await p;
    ok('1 MiB of markers, in under a second', Date.now() - t0 < 1000, Date.now() - t0 + ' ms');

    const lines = t.logs.length;
    p = t.link.send(STOP, { quiet: true });
    await sleep();
    t.dev.answer();
    await p;
    same('a quiet request is not logged', t.logs.length, lines);
    await t.link.close();
    t.serial.stop();
}

async function oldInput() {
    section('old input is forgotten at the open');
    const t = scripted();
    const real = t.port.open.bind(t.port);
    let from = 1;
    t.port.open = async () => {
        await real();
        // 255 replies to a Stop, one for every number, in pieces, and then half of one
        for (let n = from; n <= 255; n++) setTimeout(() => t.dev.send(n, 0x30, [0, 99]), n / 10);
        setTimeout(() => t.port.inject(Frame.buildFrame(1, 0x30, [0, 9, 9]).subarray(0, 7)), 30);
    };
    const connecting = t.link.connect();
    await sleep(3);
    ok('not connected while it is read', !t.link.connected);
    same(
        'a command made then is refused',
        (await errorOf(t.link.send(STOP))).code,
        'ARENA_NOT_SENT'
    );
    await connecting;
    same('every old reply was dropped', t.link.counts.droppedFrames, 255);
    const p = t.link.send(STOP, { timeoutMs: 300 });
    await sleep();
    t.dev.answer([0, 7]);
    same('the first command gets its own reply', [...(await p).payload], [7]);
    await t.link.close();

    // A controller that never stops sending: the open ends all the same.
    t.port.open = async () => {
        await real();
        const tick = setInterval(() => {
            if (t.port.readable) t.dev.onData && t.dev.send(3, 0x30, [0]);
            else clearInterval(tick);
        }, 4);
    };
    const t0 = Date.now();
    await t.link.connect();
    const took = Date.now() - t0;
    ok('a stream that never stops: 2 s', took >= 1900 && took < 3000, took + ' ms');
    ok(
        '… with a line in the log',
        t.logs.some((l) => /did not stop sending/.test(l))
    );
    await t.link.close();

    // A close during it, and a read error during it.
    from = 999;
    t.port.open = async () => {
        await real();
        setTimeout(() => t.link.close(), 5);
    };
    ok(
        'a close during it ends the open',
        /closed while/.test((await errorOf(t.link.connect())).message)
    );
    t.port.open = async () => {
        await real();
        setTimeout(() => t.port.breakLine('BreakError', 'Break received'), 5);
    };
    ok('a read error too', (await errorOf(t.link.connect())) !== null && !t.link.connected);
    await sleep(20);
    t.port.open = real;
    await t.link.connect();
    ok('and Connect works again', t.link.connected);
    await t.link.close();
    t.serial.stop();
}

async function sources() {
    section('a write that the port does not report');
    {
        const t = scripted();
        await t.link.connect();
        t.port.faults.holdWrites = true;
        const a = errorOf(t.link.send(Wire.encodeAllOn(3), { timeoutMs: 40 }));
        const b = errorOf(t.link.send(STOP));
        const ea = await a;
        same('the time limit: its own code', ea.code, 'ARENA_WRITE_STALLED');
        ok('… it does not claim to know', /not known/.test(ea.message), ea.message);
        same('the one behind it was never written', (await b).code, 'ARENA_NOT_SENT');
        ok('the connection ended', !t.link.connected);
        same('one error, one disconnect', t.order, ['error ARENA_WRITE_STALLED', 'disconnect']);
        t.port.release();
        await sleep(20);
        same('the writer was aborted: nothing reaches the device later', t.dev.frames.length, 0);
        t.port.faults.holdWrites = false;
        await t.link.connect();
        const p = t.link.send(STOP);
        await sleep();
        t.dev.answer();
        ok('Connect works again', (await p).ok);
        await t.link.close();
        t.serial.stop();
    }
    {
        // A port that delivers after the abort all the same: the next connection is not
        // touched by it.
        const t = scripted();
        await t.link.connect();
        Object.assign(t.port.faults, { holdWrites: true, abortLeaks: true });
        const a = await errorOf(t.link.send(STOP, { timeoutMs: 30 }));
        same('the same with a port that ignores the abort', a.code, 'ARENA_WRITE_STALLED');
        t.port.release();
        await sleep(20);
        same('… its bytes do go out (so "not known" is right)', t.dev.frames.length, 1);
        t.serial.stop();
    }
    {
        // The reply comes, the report does not.
        const t = scripted();
        await t.link.connect();
        t.port.faults.holdReports = true;
        let settled = false;
        let p = t.link.send(STOP, { timeoutMs: 60 }).finally(() => (settled = true));
        await sleep();
        t.dev.answer();
        await sleep();
        ok('a reply before the report does not end the request', !settled);
        t.port.release();
        ok('… the report then does', (await p).ok);
        p = errorOf(t.link.send(STOP, { timeoutMs: 30 }));
        await sleep();
        t.dev.answer();
        const e = await p;
        ok(
            'without the report the reply is no answer',
            e && e.code === 'ARENA_WRITE_STALLED' && /a reply came/.test(e.message),
            e && e.message
        );
        t.port.release();
        t.serial.stop();
    }

    section('a write that fails');
    {
        const t = scripted();
        await t.link.connect();
        t.port.faults.failWrite = new Error('device gone');
        const a = errorOf(t.link.send(STOP));
        const b = errorOf(t.link.send(STOP));
        const ea = await a;
        same('its own code', [ea.code, ea.cause.message], ['ARENA_WRITE_FAILED', 'device gone']);
        same('the one behind it', (await b).code, 'ARENA_NOT_SENT');
        same('one error, one disconnect, in this order', t.order, [
            'error ARENA_WRITE_FAILED',
            'disconnect'
        ]);
        t.serial.stop();
    }

    section('the connection ends with a request on the wire');
    for (const how of ['close', 'read error', 'unplug']) {
        for (const held of [false, true]) {
            const t = scripted();
            await t.link.connect();
            t.port.faults.holdWrites = held;
            const a = errorOf(t.link.send(STOP));
            await sleep();
            if (how === 'close') t.link.close();
            else if (how === 'unplug') t.port.unplug();
            else t.port.breakLine('BreakError', 'Break received');
            const e = await a;
            const label = how + (held ? ', write not reported' : ', written');
            ok(label + ': the request ends', e !== null);
            ok(label + ': not told as never sent', e.code !== 'ARENA_NOT_SENT', e.code);
            t.port.release();
            await sleep(20);
            same(label + ': on the wire', t.dev.frames.length, held ? 0 : 1);
            same(
                label + ': notifications',
                [t.order.filter((x) => x === 'disconnect').length, t.link.connected],
                [how === 'close' ? 0 : 1, false]
            );
            t.serial.stop();
        }
    }
}

// The three faults that a Codex review reproduced in the prototype (2027-01-01).
async function prototypeFaults() {
    section('a request belongs to its connection');
    const t = scripted();
    await t.link.connect();
    const p = errorOf(t.link.send(STOP, { timeoutMs: 1000 }));
    await sleep();
    const old = t.link._inflight;
    await t.link.close();
    await p;
    await t.link.connect();
    // Its events, late, in every form: as if its timer had survived.
    old.over = false;
    old.write = 'owed';
    t.link._after(old, { type: 'deadline' });
    ok('a late event of an old request does not end a new connection', t.link.connected);
    same('… and tells nobody', t.order, []);
    await t.link.close();
    t.serial.stop();

    section('a callback of the page cannot break the link');
    const error = console.error;
    let told = 0;
    console.error = () => told++;
    const u = scripted({
        onLog: () => {
            throw new Error('log failed');
        },
        onError: () => {
            throw new Error('onError failed');
        }
    });
    await u.link.connect();
    for (let i = 0; i < 3; i++) {
        const q = u.link.send(STOP, { timeoutMs: 300 });
        await sleep();
        u.dev.answer();
        ok('a log that throws: the reply still answers', (await q).ok);
    }
    u.port.breakLine('BreakError', 'Break received');
    await sleep(20);
    same('an onError that throws: onDisconnect still comes', u.order, ['disconnect']);
    ok('it is told on the console', told > 0);
    console.error = error;
    u.serial.stop();

    const v = scripted({
        onLog: (l) => {
            if (l.startsWith('  <-')) v.link.close();
        }
    });
    await v.link.connect();
    const w = v.link.send(STOP, { timeoutMs: 300 });
    await sleep();
    v.dev.answer();
    ok('a log that closes the link: the reply was taken first', (await w).ok);
    v.serial.stop();
}

async function unanswered() {
    section('254 commands without a reply');
    const t = scripted();
    await t.link.connect();
    const silent = async (n) => {
        for (let i = 0; i < n; i++) await errorOf(t.link.send(INFO, { timeoutMs: 1, quiet: true }));
    };
    await silent(253);
    let p = t.link.send(INFO, { timeoutMs: 400 });
    await sleep();
    t.dev.answer();
    await p;
    same('one reply frees every number', t.link.counts.unanswered, 0);
    await silent(10);
    t.dev.answer([0], t.dev.frames[t.dev.frames.length - 4]);
    await sleep();
    same('a late reply frees none', t.link.counts.unanswered, 10);
    await silent(244);
    same(
        '254 numbers, none twice',
        new Set(t.dev.frames.slice(-254).map((f) => f.reqNo)).size,
        254
    );
    // A Stop still goes, with the last number.
    p = t.link.send(STOP, { timeoutMs: 400 });
    await sleep();
    same(
        'a Stop is written, with a number nobody is owed',
        [t.dev.last().opcode, new Set(t.dev.frames.slice(-255).map((f) => f.reqNo)).size],
        [0x30, 255]
    );
    t.dev.answer();
    ok('… and when it is answered the link goes on', (await p).ok && t.link.connected);
    same('… with every number free', t.link.counts.unanswered, 0);

    await silent(254);
    const n = t.dev.frames.length;
    const e = await errorOf(t.link.send(INFO));
    same('any other command is refused', e.code, 'ARENA_NO_FREE_NUMBER');
    same('… not written', t.dev.frames.length, n);
    ok('… and the connection ended', !t.link.connected);
    same('… the page is told', t.order, ['error ARENA_NO_FREE_NUMBER', 'disconnect']);
    await t.link.connect();
    same('a new connection starts at 0', t.link.counts.unanswered, 0);
    await silent(254);
    const s = await errorOf(t.link.send(STOP, { timeoutMs: 20 }));
    ok('a Stop without an answer: a timeout', /response timeout/.test(s.message));
    same(
        '… and the connection ends',
        [t.link.connected, t.order.slice(2)],
        [false, ['error ARENA_NO_FREE_NUMBER', 'disconnect']]
    );
    t.serial.stop();
}

async function lanes() {
    section('two lanes, one command at a time');
    const t = scripted();
    await t.link.connect();
    const ops = [];
    const all = [
        t.link.send(STOP),
        t.link.send(INFO, { background: true }),
        t.link.send(Wire.encodeAllOn(3)),
        t.link.send(Wire.encodeGetHealth(), { background: true }),
        t.link.send(STOP)
    ];
    same('waiting', t.link.pending, { foreground: 2, background: 2, inFlight: true });
    for (let i = 0; i < 5; i++) {
        await sleep();
        same('written so far', t.dev.frames.length, i + 1);
        ops.push(t.dev.last().opcode);
        t.dev.answer();
    }
    await Promise.all(all);
    same('the background waits for every other', ops, [
        0x30,
        Wire.encodeAllOn(3).opcode,
        0x30,
        0xc2,
        Wire.encodeGetHealth().opcode
    ]);
    await t.link.close();
    t.serial.stop();
}

async function firmware() {
    section('with the controller built from the firmware');
    const { ctl, port, serial } = await plugged();
    const logs = [];
    const link = new Link({ onLog: (l) => logs.push(l) });
    await link.connect();
    const info = Wire.decodeControllerInfo(await link.send(INFO));
    ok('0xC2 is answered and read', info && info.version === 1, JSON.stringify(info));
    ok('… with the bit of this wire format', Wire.hasFeature(info, Wire.FEATURE.FRAMED_LINK));
    const unknown = await link.send({ opcode: 0x7e, body: new Uint8Array(0) });
    ok(
        'an unknown opcode is a refusal',
        !unknown.ok && text(unknown.payload) === 'Unknown command'
    );

    // Commands one after another, and everything at once: each gets its own reply.
    const many = [];
    for (let i = 0; i < 300; i++) {
        const n = 1 + (i % 4);
        many.push(
            link
                .send(Wire.encodeGetPatternInfo(n), { quiet: true, background: i % 3 === 0 })
                .then((r) => [n, r.opcode, Wire.decodePatternInfo(r).frameCount])
        );
    }
    const frames = [20, 16, 4, 8];
    const got = await Promise.all(many);
    ok(
        '300 commands at once: each its own reply',
        got.every(([n, op, f]) => op === 0x88 && f === frames[n - 1]),
        JSON.stringify(got.slice(0, 5))
    );

    // A reply that is lost, damaged, doubled, cut in single bytes.
    const faults = {
        lost: () => [],
        damaged: (b) => [b.map((x, i) => (i === b.length - 2 ? x ^ 1 : x))]
    };
    for (const [name, f] of Object.entries(faults)) {
        port.faults.toHost = f;
        const e = await errorOf(link.send(STOP, { timeoutMs: 60 }));
        port.faults.toHost = null;
        ok('a ' + name + ' reply: a timeout', e && /response timeout/.test(e.message));
        ok('… and the next command is answered', (await link.send(STOP)).ok);
    }
    port.faults.toHost = (b) => [b, b];
    ok('a doubled reply', (await link.send(STOP)).ok && (await link.send(STOP)).ok);
    port.faults.toHost = (b) => Array.from(b, (x) => [x]);
    ok('a reply in single bytes', (await link.send(Wire.encodeGetHealth())).ok);
    port.faults.toHost = null;

    // The longest command and the longest block.
    const pat = ctl.patterns[0].bytes;
    const read = await Wire.readFileBlocks((c, o) => link.send(c, o), 1, {
        send: { quiet: true }
    });
    ok('a file, block by block, is the file', Buffer.from(read.bytes).equals(Buffer.from(pat)));

    // The controller stops taking our replies for 1.5 s: it drops some, and the link
    // goes on afterwards.
    ctl.setting('host-pause 1500');
    const e = await errorOf(link.send(STOP, { timeoutMs: 300 }));
    ok('a host that does not read: a timeout', e && /response timeout/.test(e.message));
    await sleep(1500);
    ok('… and the next command is answered', (await link.send(INFO)).ok);

    // Its main loop stands still: USB takes 4096 bytes, then a write waits. On the port of
    // the simulator's page file, which does this as Web Serial does.
    await link.close();
    serial.stop();
    await stalledWrite();
    const again = Sim.installSerial([port]);
    await link.requestPort();
    await link.open();

    // Close with replies still to come, and open again.
    const late = errorOf(link.send(INFO));
    await link.close();
    await late;
    await link.connect();
    ok('a new connection is answered', (await link.send(INFO)).ok);
    port.unplug();
    await sleep(20);
    ok('unplugged: the connection ended', !link.connected);
    setTimeout(() => port.plug(), 60);
    await link.reconnect({ timeoutMs: 1000, pollMs: 20 });
    ok('back: reconnect() without a click', (await link.send(INFO)).ok);
    await link.close();
    again.stop();
}

async function stalledWrite() {
    const before = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
    Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true });
    try {
        const ctl = await controller();
        Firmware.installFakeSerial(ctl);
        const link = new Link({});
        await link.requestPort();
        await link.open();
        const size = 20000;
        ok('an upload begins', (await link.send(Wire.encodeUploadBegin(0, size, 1))).ok);
        const from = ctl.state.log.length;
        ctl.setting('busy 1500');
        const chunk = Wire.encodeUploadChunk(0, new Uint8Array(4096).fill(0x55));
        ok('(one command is more than USB takes)', chunk.body.length > 4096);
        const e = await errorOf(link.send(chunk, { timeoutMs: 200 }));
        same(
            'a write that the controller does not take: its own error, the connection ends',
            [e && e.code, link.connected],
            ['ARENA_WRITE_STALLED', false]
        );
        await sleep(1600);
        ctl.run();
        same('the chunk that was cut off is never obeyed', ctl.state.log.slice(from), []);
        await link.open();
        const r = await link.send(Wire.encodeUploadCancel(), { timeoutMs: 2000 });
        ok('the next connection is answered', r.opcode === 0x8d);
        ok('… and a command after it', (await link.send(INFO)).ok);
        await link.close();
    } finally {
        Object.defineProperty(globalThis, 'navigator', before);
    }
}

(async () => {
    everyOrder();
    await requestNumbers();
    await matching();
    await oldInput();
    await sources();
    await prototypeFaults();
    await unanswered();
    await lanes();
    await firmware();
    finished = true;
    console.log('\n' + passed + ' / ' + (passed + failed) + ' checks passed');
    process.exit(failed ? 1 : 0);
})().catch((e) => {
    finished = true;
    console.log('FAIL  the test ended with an error: ' + (e && e.stack ? e.stack : e));
    process.exit(1);
});
