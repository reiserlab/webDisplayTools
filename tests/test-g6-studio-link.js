#!/usr/bin/env node
/**
 * Tests for js/g6-studio-link.js: G6 Studio's own Web Serial link, which speaks "G6
 * controller link: wire format, version 2" (js/g6-studio-frame.js).
 *
 * Run: node tests/test-g6-studio-link.js
 *
 *   1. The file is what scripts/make-g6-studio-link.js makes from js/arena-link.js: the
 *      connection code is the shared link's, line for line, and a change of the shared
 *      file reaches the copy (or stops the script).
 *   2. The page's wiring: the page loads the frame file and the link, gives the link to
 *      the session, and the three other pages do not load either.
 *   3. The request number: 1 to 255, one more for each command, a random start at every
 *      open, and what is written is the frame of the wire format.
 *   4. Whose reply it is: request number AND opcode. The case the old form could not
 *      tell: a late reply with the opcode of the request in flight.
 *   5. The reader: the reply vectors, a damaged, a cut and a doubled reply, stray bytes,
 *      frames the controller sends by itself.
 *   6. What the wire format does not have: the raw download, retired opcodes.
 *   7. The connection: close and a read error with a request in flight, connect again.
 *
 * A fake reader / writer / port and an injected `navigator.serial`: no browser, no
 * hardware. Exits 0 on PASS, 1 on any FAIL.
 */
'use strict';

const fs = require('fs');
const path = require('path');

const Frame = require('../js/g6-studio-frame.js');
const Link = require('../js/g6-studio-link.js');
const Wire = require('../js/arena-wire-g6.js');
const Maker = require('../scripts/make-g6-studio-link.js');

const root = path.join(__dirname, '..');
const V = JSON.parse(
    fs.readFileSync(path.join(__dirname, 'fixtures', 'g6-command-frame-vectors-v2.json'), 'utf8')
);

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
    checkBool(name, a === b, 'got ' + String(a).slice(0, 240) + ', expected ' + b.slice(0, 240));
}
async function rejects(name, promise, re, code) {
    let err = null;
    try {
        await promise;
    } catch (e) {
        err = e;
    }
    const ok =
        err !== null &&
        (!re || re.test(err.message || String(err))) &&
        (code === undefined || err.code === code);
    checkBool(
        name,
        ok,
        err === null ? 'did not reject' : (err.message || String(err)) + ' / code ' + err.code
    );
}
const hex = (b) => Buffer.from(b).toString('hex');
const un = (h) => Uint8Array.from(Buffer.from(h.replace(/\s+/g, ''), 'hex'));
const arr = (b) => Array.from(b);
const flush = (ms = 5) => new Promise((r) => setTimeout(r, ms));

// ───────────────────────── fakes ─────────────────────────
class FakeReader {
    constructor() {
        this.waiters = [];
        this.queue = [];
        this.canceled = false;
        this.error = null;
    }
    read() {
        if (this.error) return Promise.reject(this.error);
        if (this.queue.length) return Promise.resolve(this.queue.shift());
        if (this.canceled) return Promise.resolve({ value: undefined, done: true });
        return new Promise((resolve, reject) => this.waiters.push({ resolve, reject }));
    }
    push(chunk) {
        const item = { value: Uint8Array.from(chunk), done: false };
        if (this.waiters.length) this.waiters.shift().resolve(item);
        else this.queue.push(item);
    }
    fail(err) {
        this.error = err;
        const ws = this.waiters;
        this.waiters = [];
        ws.forEach((w) => w.reject(err));
    }
    async cancel() {
        this.canceled = true;
        const ws = this.waiters;
        this.waiters = [];
        ws.forEach((w) => w.resolve({ value: undefined, done: true }));
    }
    releaseLock() {}
}
class FakeWriter {
    constructor() {
        this.writes = [];
    }
    async write(bytes) {
        this.writes.push(Uint8Array.from(bytes));
    }
    releaseLock() {}
}
function setup() {
    const state = { reader: new FakeReader(), writer: new FakeWriter(), opens: 0 };
    const port = {
        async open() {
            state.opens++;
            // a real port has a new stream at every open
            state.reader = new FakeReader();
        },
        async close() {},
        getInfo: () => ({}),
        get readable() {
            return { getReader: () => state.reader };
        },
        get writable() {
            return { getWriter: () => state.writer };
        }
    };
    // (Node has a `navigator` of its own, with a getter only.)
    Object.defineProperty(globalThis, 'navigator', {
        configurable: true,
        writable: true,
        value: {
            serial: {
                requestPort: async () => port,
                getPorts: async () => [port],
                addEventListener() {},
                removeEventListener() {}
            }
        }
    });
    const logs = [];
    const lost = [];
    const link = new Link({
        onLog: (...a) => logs.push(a.join(' ')),
        onDisconnect: (info) => lost.push(info)
    });
    return {
        link,
        logs,
        lost,
        port,
        state,
        get reader() {
            return state.reader;
        },
        get writer() {
            return state.writer;
        },
        // the frame the link wrote last, read back
        last() {
            const w = state.writer.writes[state.writer.writes.length - 1];
            const ev = Frame.reader(Frame.MAX_N_TO_CONTROLLER).feed(w);
            return ev.length === 1 && ev[0].frame ? ev[0].frame : null;
        },
        // the controller's answer to the frame written last
        answer(replyForm, reqNo) {
            const sent = this.last();
            state.reader.push(
                Frame.replyToWire(replyForm, reqNo === undefined ? sent.reqNo : reqNo)
            );
        }
    };
}
const STOP_OK = [4, 0, 0x30, 79, 75];
const INFO_OK = [4, 0, 0xc2, 2, 0x11];

async function main() {
    // ───────────────────────── 1. the copy is what the script makes ─────────────────────────
    console.log('=== js/g6-studio-link.js is made from js/arena-link.js ===');
    {
        const lf = (p) => fs.readFileSync(p, 'utf8').replace(/\r\n/g, '\n');
        const shared = lf(path.join(root, 'js', 'arena-link.js'));
        const copy = lf(path.join(root, 'js', 'g6-studio-link.js'));
        let made = null;
        let why = '';
        try {
            made = Maker.make(shared);
        } catch (e) {
            why = e.message;
        }
        checkBool(
            'scripts/make-g6-studio-link.js still finds every place it changes in js/arena-link.js',
            made !== null,
            why
        );
        checkBool(
            'js/g6-studio-link.js is exactly what the script makes (after a change of js/arena-link.js or of the script: pixi run node scripts/make-g6-studio-link.js --write)',
            made !== null && made.text === copy
        );
        check(
            'the replaced reply matching of the shared file is the one that was read',
            made && made.matchingSha,
            Maker.MATCHING_SHA256
        );
        // What the script must not leave behind, and what it must put in.
        const code = copy
            .split('\n')
            .filter((l) => !/^\s*(\/\/|\*|\/\*)/.test(l))
            .join('\n');
        checkBool('no late-reply window is set', !/_lateUntil\.set\(/.test(code));
        checkBool('no desync error is made', !/ARENA_LINK_DESYNC/.test(code));
        checkBool(
            'a command is written as a frame of the frame file',
            /Frame\.commandToWire\(payload, reqNo\)/.test(code) &&
                /this\._writer\.write\(wire\)/.test(code)
        );
        checkBool(
            'the raw download of the shared file cannot be reached',
            /sendBulkRead\(\) \{/.test(code) && !/this\._sendOneBulkRead\(/.test(code)
        );
        checkBool(
            "the bytes received go to the frame file's reader, and into no buffer of the link",
            /for \(const got of this\._frames\.feed\(chunk\)\)/.test(code) &&
                /this\._frames = Frame\.replyReader\(\)/.test(code) &&
                !/merged\.set\(chunk/.test(code)
        );
        checkBool(
            'the rule: request number and opcode',
            /got\.reqNo !== entry\.reqNo \|\| opcode !== entry\.expectedCmd/.test(code)
        );
        // A change in the shared file's connection code reaches the copy.
        const probe = shared.replace('const DEFAULT_TIMEOUT_MS', 'const DEFAULT_TIMEOUT_MS_X');
        checkBool(
            'a change of the shared connection code reaches the copy',
            probe !== shared && /DEFAULT_TIMEOUT_MS_X/.test(Maker.make(probe).text)
        );
        // A change in the replaced part stops the script.
        let stopped = '';
        try {
            Maker.make(
                shared.replace(
                    'const claimedLen = this._rxBuf[0];',
                    'const claimedLen = this._rxBuf[0]; '
                )
            );
        } catch (e) {
            stopped = e.message;
        }
        checkBool(
            'a change of the shared reply matching stops the script',
            /reply matching of js\/arena-link\.js changed/.test(stopped),
            stopped
        );
    }

    // ───────────────────────── 2. the page's wiring ─────────────────────────
    console.log('\n=== the page ===');
    {
        const html = fs.readFileSync(path.join(root, 'g6_studio.html'), 'utf8');
        const at = (name) => html.indexOf('src="js/' + name);
        checkBool(
            'the page loads wire, frame, link, runner, session in this order',
            at('arena-wire-g6.js') >= 0 &&
                at('arena-wire-g6.js') < at('g6-studio-frame.js') &&
                at('g6-studio-frame.js') < at('g6-studio-link.js') &&
                at('g6-studio-link.js') < at('arena-runner-g6.js') &&
                at('arena-runner-g6.js') < at('arena-session.js')
        );
        checkBool('the page does not load js/arena-link.js', at('arena-link.js') < 0);
        checkBool(
            'the session gets the link as its LinkClass',
            /ArenaSession\.shared\(\{ LinkClass: window\.G6StudioLink \}\)/.test(html)
        );
        checkBool(
            'a pattern file is read in blocks on every host (the link has no raw download)',
            /GW\.readFileBlocks\(\(cmd, o\) => session\.send\(cmd, o\)/.test(html) &&
                !/readPatternFile|usesBlockReads/.test(html)
        );
        checkBool('the page reads no archive', !/readSdArchive|sendBulkRead/.test(html));
        checkBool(
            'no answer at Connect: the text of the wire format, and the old form is not tried',
            html.includes(
                "'The controller does not answer. Its firmware may be older than this program, or another program may be using it.'"
            ) && /e\.code === 'ARENA_NO_REPLY'\) notice\(NO_ANSWER, 'err'\)/.test(html)
        );
        for (const f of [
            'arena_studio.html',
            'arena_console.html',
            'experiment_designer_v3.html'
        ]) {
            const other = fs.readFileSync(path.join(root, f), 'utf8');
            checkBool(
                f + " does not load G6 Studio's link or frame file",
                !/g6-studio-(link|frame)\.js/.test(other)
            );
        }
    }

    // ───────────────────────── 3. the request number ─────────────────────────
    console.log('\n=== the request number ===');
    {
        const t = setup();
        const random = Math.random;
        Math.random = () => 0.5;
        await t.link.connect();
        Math.random = random;
        const first = t.link.send(Wire.encodeStop());
        await flush();
        const one = t.last();
        check('the first command: opcode, no arguments', [one.opcode, one.body.length], [0x30, 0]);
        checkBool('its number is 1 to 255', one.reqNo >= 1 && one.reqNo <= 255);
        check(
            'what is written is the frame of the wire format, in one write',
            [t.writer.writes.length, hex(t.writer.writes[0])],
            [1, hex(Frame.commandToWire(Wire.encodeStop(), one.reqNo))]
        );
        t.answer(STOP_OK);
        check('the reply comes back in the reply form', arr(await first), STOP_OK);

        const second = t.link.send(Wire.encodeGetControllerInfo());
        await flush();
        check('the next command has the next number', t.last().reqNo, one.reqNo + 1);
        t.answer(INFO_OK);
        await second;

        // 255 goes to 1
        t.link._reqNo = 253;
        const seen = [];
        for (let i = 0; i < 4; i++) {
            const p = t.link.send(Wire.encodeStop());
            await flush();
            seen.push(t.last().reqNo);
            t.answer(STOP_OK);
            await p;
        }
        check('253 is followed by 254, 255, 1, 2: never 0', seen, [254, 255, 1, 2]);
        await t.link.close();

        // a random start at every open
        const starts = [];
        for (const r of [0, 0.25, 0.999999]) {
            const u = setup();
            Math.random = () => r;
            await u.link.connect();
            Math.random = random;
            const p = u.link.send(Wire.encodeStop());
            await flush();
            starts.push(u.last().reqNo);
            u.answer(STOP_OK);
            await p;
            await u.link.close();
        }
        checkBool(
            'the start differs with the random number',
            new Set(starts).size === 3,
            String(starts)
        );
        checkBool(
            'and is 1 to 255 at both ends',
            starts.every((n) => n >= 1 && n <= 255),
            String(starts)
        );
    }

    // ───────────────────────── 4. whose reply it is ─────────────────────────
    console.log("\n=== a reply is the link's own when number and opcode both match ===");
    {
        const t = setup();
        await t.link.connect();

        // the right opcode with another number
        let p = t.link.send(Wire.encodeStop(), { timeoutMs: 400 });
        await flush();
        let n = t.last().reqNo;
        t.answer(STOP_OK, n === 255 ? 1 : n + 1);
        t.answer(STOP_OK, n === 1 ? 255 : n - 1);
        await flush();
        check('a reply with another number is dropped, the request waits', t.link._dropped, 2);
        t.answer([4, 0, 0x30, 1, 2]);
        check('the reply with its number resolves it', arr(await p), [4, 0, 0x30, 1, 2]);

        // the right number with another opcode: dropped, and no desync error
        p = t.link.send(Wire.encodeStop(), { timeoutMs: 400 });
        await flush();
        t.answer(INFO_OK);
        await flush();
        check('a reply with the number and another opcode is dropped', t.link._dropped, 3);
        t.answer(STOP_OK);
        check('and the request is answered by its own reply', arr(await p), STOP_OK);

        // THE case of the old form: pattern 1's info is given up, its reply comes while
        // pattern 2's info is in flight. Same opcode, another number.
        const slow = t.link.send(Wire.encodeGetPatternInfo(1), { timeoutMs: 60 });
        await flush();
        const slowNo = t.last().reqNo;
        await rejects('the info of pattern 1 times out', slow, /response timeout/);
        const two = t.link.send(Wire.encodeGetPatternInfo(2), { timeoutMs: 400 });
        await flush();
        const twoNo = t.last().reqNo;
        t.reader.push(Frame.replyToWire([4, 0, 0x88, 20, 0], slowNo)); // 20 frames: pattern 1
        await flush();
        checkBool(
            'the late reply of pattern 1 does not answer pattern 2',
            t.link._inflight !== null
        );
        t.reader.push(Frame.replyToWire([4, 0, 0x88, 16, 0], twoNo)); // 16 frames: pattern 2
        check(
            'pattern 2 gets its own reply (16 frames, not 20)',
            arr(await two),
            [4, 0, 0x88, 16, 0]
        );
        check('the late one was dropped and counted', t.link._dropped, 4);
        checkBool(
            'one log line says so',
            t.logs.some((l) => /dropped 1 unsolicited frame/.test(l))
        );

        // a reply with nothing in flight
        t.reader.push(Frame.replyToWire(STOP_OK, 9));
        await flush();
        check('a reply with nothing in flight is dropped', t.link._dropped, 5);

        // a reply of a connection before this one: after a new open the number is another
        await t.link.close();
        const random = Math.random;
        Math.random = () => 0.1;
        await t.link.connect();
        Math.random = random;
        p = t.link.send(Wire.encodeStop(), { timeoutMs: 400 });
        await flush();
        n = t.last().reqNo;
        t.reader.push(Frame.replyToWire(STOP_OK, twoNo === n ? n + 1 : twoNo));
        await flush();
        checkBool(
            'a reply with a number of the connection before does not answer',
            t.link._inflight !== null
        );
        t.answer(STOP_OK);
        await p;
        await t.link.close();
    }

    // ───────────────────────── 4b. a timeout does not free a number ─────────────────────────
    // The controller answers each command once and in order (wire format, section 5), so
    // a number is free when the reply to it or to a later command has come. After 254
    // commands in a row without a reply the next number could be one whose reply is
    // still owed: the link writes nothing more.
    console.log('\n=== a timeout alone does not free a request number ===');
    {
        const t = setup();
        const errors = [];
        t.link._onError = (e) => errors.push(e);
        await t.link.connect();
        const silent = async (count) => {
            const nos = [];
            for (let i = 0; i < count; i++) {
                await t.link
                    .send(Wire.encodeGetControllerInfo(), { timeoutMs: 2, quiet: true })
                    .catch(() => {});
                nos.push(t.last().reqNo);
            }
            return nos;
        };
        // 253 without a reply, then one that is answered: every number is free again
        let nos = await silent(253);
        check('253 commands without a reply are counted', t.link._unanswered, 253);
        let p = t.link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 400 });
        await flush();
        t.answer(INFO_OK);
        check('the next one is written and answered', arr(await p), INFO_OK);
        check('a reply taken as an answer sets the count to 0', t.link._unanswered, 0);

        // a late reply that is dropped frees nothing
        nos = await silent(10);
        t.reader.push(Frame.replyToWire(INFO_OK, nos[3]));
        await flush();
        check(
            'a late reply is dropped and the count stays',
            [t.link._unanswered, t.link._inflight],
            [10, null]
        );

        // 244 more: 254 in a row
        nos = nos.concat(await silent(244));
        check(
            '254 commands in a row without a reply: 254 numbers, none twice',
            new Set(nos).size,
            254
        );
        check('… all written', t.link._unanswered, 254);
        const writes = t.writer.writes.length;
        await rejects(
            'the 255th is not sent: its number could be one whose reply is still owed',
            t.link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 400 }),
            /answered none of the last 254 commands.*was not sent/,
            'ARENA_NO_FREE_NUMBER'
        );
        check('nothing was written for it', t.writer.writes.length, writes);
        check(
            'the connection ended, and the page is told why',
            [t.link.connected, t.lost.length, errors.length, errors[0] && errors[0].code],
            [false, 1, 1, 'ARENA_NO_FREE_NUMBER']
        );
        // the reply to the first of them, late, finds no request it could answer
        t.reader.push(Frame.replyToWire(INFO_OK, nos[0]));
        await flush();
        await rejects(
            'a request on the ended connection is refused as not sent',
            t.link.send(Wire.encodeGetControllerInfo()),
            /not connected/,
            'ARENA_NOT_SENT'
        );

        // a new connection starts at 0
        await t.link.connect();
        check(
            'connect again works, and the count starts at 0',
            [t.link.connected, t.link._unanswered],
            [true, 0]
        );
        p = t.link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 400 });
        await flush();
        t.answer(INFO_OK);
        check('… and a command is answered', arr(await p), INFO_OK);
        await t.link.close();
    }

    // ───────────────────────── 5. the reader ─────────────────────────
    console.log('\n=== the reader ===');
    {
        const t = setup();
        await t.link.connect();

        // the reply rows of the vectors, each as the answer to a command with its number
        for (const f of V.frames) {
            if (f.direction !== 'controller to host' || f.request === 0) continue;
            t.link._reqNo = f.request === 1 ? 255 : f.request - 1;
            const body = un(f.body);
            const p = t.link.send([1, f.opcode], { timeoutMs: 400 });
            await flush();
            check('vector "' + f.name + '": the command has its number', t.last().reqNo, f.request);
            t.reader.push(un(f.frame));
            check('vector "' + f.name + '": read as status, opcode, payload', arr(await p), [
                1 + body.length,
                body[0],
                f.opcode,
                ...body.slice(1)
            ]);
        }

        const ask = async () => {
            const p = t.link.send(Wire.encodeStop(), { timeoutMs: 300 });
            p.catch(() => {});
            await flush();
            return { p };
        };
        const reply = () => Frame.replyToWire(STOP_OK, t.last().reqNo);

        // byte by byte
        let q = await ask();
        for (const b of reply()) t.reader.push([b]);
        check('a reply in single bytes', arr(await q.p), STOP_OK);

        // damaged, then whole
        q = await ask();
        const damaged = reply();
        damaged[7] ^= 0x40;
        t.reader.push(damaged);
        await flush();
        checkBool('a damaged reply answers nothing', t.link._inflight !== null);
        t.reader.push(reply());
        check('the whole one behind it does', arr(await q.p), STOP_OK);
        checkBool(
            'the damaged bytes are counted as stray',
            t.logs.some((l) => /ignored \d+ stray byte/.test(l))
        );

        // doubled
        const before = t.link._dropped;
        q = await ask();
        const twice = reply();
        t.reader.push([...twice, ...twice]);
        check('a doubled reply answers once', arr(await q.p), STOP_OK);
        await flush();
        check('its second copy is dropped', t.link._dropped, before + 1);
        q = await ask();
        t.answer([4, 0, 0x30, 9, 9]);
        check('and the next request is not answered by it', arr(await q.p), [4, 0, 0x30, 9, 9]);

        // cut: the request times out, the rest comes later and answers nothing
        q = await ask();
        const whole = reply();
        t.reader.push(whole.subarray(0, 6));
        await rejects('a cut reply: the request times out', q.p, /response timeout/);
        q = await ask();
        t.reader.push(whole.subarray(6)); // the rest of the old reply
        await flush();
        checkBool('the rest of the cut reply answers nothing', t.link._inflight !== null);
        t.answer(STOP_OK);
        check('the next request is answered by its own reply', arr(await q.p), STOP_OK);

        // old-form bytes and noise in front of a reply
        q = await ask();
        t.reader.push([4, 0, 0x30, 79, 75, 0, 0, 1, 9]);
        t.reader.push(reply());
        check('bytes that are no frame in front of the reply', arr(await q.p), STOP_OK);

        // A megabyte of markers in front of a reply. (The first copy of this link kept a
        // receive buffer and copied it for every marker: 64 KiB of them took 250 ms.)
        const flood = new Uint8Array(1 << 20).fill(0xf5);
        const slow = t.link.send(Wire.encodeStop(), { timeoutMs: 5000 });
        await flush();
        const t0 = Date.now();
        for (let at = 0; at < flood.length; at += 65536)
            t.reader.push(flood.subarray(at, at + 65536));
        t.reader.push(reply());
        check('1 MiB of markers in front of a reply: the reply is read', arr(await slow), STOP_OK);
        checkBool('in well under a second', Date.now() - t0 < 700, Date.now() - t0 + ' ms');

        // unasked frames
        q = await ask();
        t.reader.push(Frame.buildFrame(0, Frame.UNASKED_DEBUG_TEXT, Buffer.from('[12] loop 3 ms')));
        t.reader.push(Frame.buildFrame(0, 0x7e, [1, 2, 3]));
        await flush();
        checkBool(
            'a frame the controller sends by itself answers nothing',
            t.link._inflight !== null
        );
        checkBool(
            'debug text is logged',
            t.logs.some((l) => l.includes('dbg [12] loop 3 ms'))
        );
        t.reader.push(reply());
        await q.p;

        // a reply too long for the reply form
        q = await ask();
        t.reader.push(Frame.buildFrame(t.last().reqNo, 0x30, [0, ...new Array(300).fill(1)]));
        await rejects(
            'a reply too long for the reply form rejects its request',
            q.p,
            /too long/,
            'ARENA_REPLY_TOO_LONG'
        );

        // a structured reply: the fields, whatever the length
        const block = Uint8Array.from([9, 0x8c, 1, 0, 0, 0, 0, 0, 0xe0, 0x01]);
        let sp = t.link.send(block, { timeoutMs: 300, structured: true });
        await flush();
        const longBody = [0, ...new Array(12 + 480).fill(0xf5)];
        t.reader.push(Frame.buildFrame(t.last().reqNo, 0x8c, longBody));
        let sr = await sp;
        check(
            'a request that asks for a structured reply gets status, opcode and payload, also above 253 bytes',
            [
                sr.status,
                sr.opcode,
                sr.payload.length,
                sr.payload instanceof Uint8Array,
                sr.payload[491]
            ],
            [0, 0x8c, 492, true, 0xf5]
        );
        check(
            'the block read went out with its 16-bit length',
            Array.from(t.writer.writes[t.writer.writes.length - 1]),
            Array.from(Frame.buildFrame(t.last().reqNo, 0x8c, [1, 0, 0, 0, 0, 0, 0xe0, 0x01]))
        );
        sp = t.link.send(block, { timeoutMs: 300, structured: true });
        await flush();
        t.reader.push(Frame.buildFrame(t.last().reqNo, 0x8c, [10, 0x53, 0x74, 0x6f, 0x70]));
        sr = await sp;
        check(
            'a short one comes the same way (a refusal with its text)',
            [sr.status, sr.opcode, Buffer.from(sr.payload).toString()],
            [10, 0x8c, 'Stop']
        );
        sp = t.link.send(block, { timeoutMs: 300, structured: true });
        await flush();
        t.reader.push(Frame.buildFrame((t.last().reqNo % 255) + 1, 0x8c, longBody));
        t.reader.push(Frame.buildFrame(t.last().reqNo, 0x88, longBody));
        await flush();
        checkBool(
            'a long reply with another number or another opcode does not answer it',
            t.link._inflight !== null
        );
        t.reader.push(Frame.buildFrame(t.last().reqNo, 0x8c, longBody));
        await sp;

        // a quiet request is not traced
        const lines = t.logs.length;
        const quiet = t.link.send(Wire.encodeStop(), { timeoutMs: 300, quiet: true });
        await flush();
        t.answer(STOP_OK);
        await quiet;
        check('a quiet request and its reply are not logged', t.logs.length, lines);
        await t.link.close();
    }

    // ───────────────────────── 6. what the wire format does not have ─────────────────────────
    console.log('\n=== not on this wire form ===');
    {
        const t = setup();
        await t.link.connect();
        await rejects(
            'the raw download is refused',
            t.link.sendBulkRead(Wire.encodeGetPatternFile(1)),
            /no raw download/,
            'ARENA_NOT_SENT'
        );
        await rejects(
            'a retired opcode is refused',
            t.link.send(Wire.encodeGetPatternFile(1)),
            /retired/,
            'ARENA_NOT_SENT'
        );
        await rejects(
            'a command that is no command',
            t.link.send([5, 0x30]),
            /length/,
            'ARENA_NOT_SENT'
        );
        check('nothing was written for any of them', t.writer.writes.length, 0);
        const p = t.link.send(Wire.encodeStop());
        await flush();
        t.answer(STOP_OK);
        check('and the link goes on', arr(await p), STOP_OK);

        // a streamed frame: the caller names the opcode to wait for, as with the shared link
        const body = [0x46, 0x52, 0, 0, 1, 2, 3, 4];
        const s = t.link.send([0x32, body.length, 0, ...body], { expectedCmd: 0x32 });
        await flush();
        check(
            'a streamed frame goes out with opcode 0x32 and its bytes',
            [t.last().opcode, arr(t.last().body)],
            [0x32, body]
        );
        t.answer([2, 0, 0x32]);
        check('and its reply comes back', arr(await s), [2, 0, 0x32]);

        // a block read: 16-bit length on the wire
        const b = t.link.send(Wire.encodeGetPatternBlock(1, 0, 184));
        await flush();
        check(
            'a block read has a 16-bit length on the wire',
            hex(t.last().body),
            '0100' + '00000000' + 'b800'
        );
        t.answer([2, 4, 0x8c]);
        await b;
        await t.link.close();
    }

    // ───────────────────────── 7. the connection ─────────────────────────
    console.log('\n=== the connection ===');
    {
        const t = setup();
        await t.link.connect();
        // background waits for foreground
        const order = [];
        const a = t.link.send(Wire.encodeStop());
        const bg = t.link.send(Wire.encodeGetControllerInfo(), { background: true });
        const fg = t.link.send([2, 0xff, 3]);
        for (let i = 0; i < 3; i++) {
            await flush();
            const l = t.last();
            order.push(l.opcode);
            t.answer([2, 0, l.opcode]);
        }
        await Promise.all([a, bg, fg]);
        check('the foreground lane goes first', order, [0x30, 0xff, 0xc2]);

        // close with a request in flight
        const p = t.link.send(Wire.encodeStop(), { timeoutMs: 2000 });
        p.catch(() => {});
        await flush();
        const closing = t.link.close();
        await rejects('close rejects the request in flight', p);
        await closing;
        checkBool('the link is closed', !t.link.connected);
        await rejects(
            'a send on a closed link is refused',
            t.link.send(Wire.encodeStop()),
            /not connected/,
            'ARENA_NOT_SENT'
        );

        // connect again, a read error with a request in flight
        await t.link.connect();
        const q = t.link.send(Wire.encodeStop(), { timeoutMs: 2000 });
        q.catch(() => {});
        await flush();
        const err = new Error('Break received');
        err.name = 'BreakError';
        t.reader.fail(err);
        await rejects('a read error rejects the request in flight', q);
        await flush(30);
        checkBool('the connection ended', !t.link.connected);
        checkBool('and was reported as lost', t.lost.length >= 1);

        // and again: works without a reload
        await t.link.connect();
        const r = t.link.send(Wire.encodeStop());
        await flush();
        t.answer(STOP_OK);
        check('Connect on the same port works again', arr(await r), STOP_OK);

        // A write the port does not take (a stalled USB write). Before, the request
        // timed out as "no reply", the next command was written behind it, and both
        // went to the controller when the port took bytes again (review of 2026-12-31).
        // The port here holds each write until the test lets it go; an abort of the
        // writer drops what is held (as a serial port does), and what is let go after
        // an abort does not reach the device. The reader's cancel can be held too.
        const taken = t.writer.write.bind(t.writer);
        const hold = () => {
            const h = { held: [], aborts: 0, closes: 0, delivered: 0, cancel: null };
            t.writer.write = (bytes) =>
                new Promise((resolve, reject) =>
                    h.held.push({
                        // the request number of the frame the link handed over
                        reqNo: Frame.reader(Frame.MAX_N_TO_CONTROLLER).feed(bytes)[0].frame.reqNo,
                        go: () => {
                            if (h.aborts) return reject(new Error('aborted'));
                            h.delivered++;
                            resolve(taken(bytes));
                        },
                        fail: (err) => reject(err)
                    })
                );
            t.writer.abort = async () => {
                h.aborts++;
                h.held.forEach((w) => w.fail(new Error('aborted')));
            };
            const close = t.port.close;
            t.port.close = async () => {
                h.closes++;
            };
            h.undo = () => {
                delete t.writer.write;
                delete t.writer.abort;
                t.port.close = close;
            };
            return h;
        };
        let h = hold();
        // the reader's cancel does not settle (a port that is slow to let go)
        let letCancel = null;
        const cancel0 = t.reader.cancel.bind(t.reader);
        t.reader.cancel = () => new Promise((resolve) => (letCancel = () => resolve(cancel0())));
        const lost0 = t.lost.length;
        const s1 = t.link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 60 });
        const s2 = t.link.send([2, 0xff, 3], { timeoutMs: 60 }); // all on, queued behind it
        s1.catch(() => {});
        s2.catch(() => {});
        await rejects(
            'a command the port does not take in time fails as a stalled write, not as "no reply"',
            s1,
            /did not take the command.*not known/,
            'ARENA_WRITE_STALLED'
        );
        await rejects(
            'the command queued behind it is rejected as not sent',
            s2,
            null,
            'ARENA_NOT_SENT'
        );
        check(
            "the writer is aborted at once, while the reader's cancel has not settled",
            [h.aborts, typeof letCancel, h.closes],
            [1, 'function', 0]
        );
        checkBool(
            'the connection ended and was reported as lost',
            !t.link.connected && t.lost.length === lost0 + 1,
            [t.link.connected, t.lost.length - lost0]
        );
        check('the queued command was never handed to the port', h.held.length, 1);
        h.held.forEach((w) => w.go()); // the port takes bytes again
        await flush(10);
        check('what the port let go after that did not reach the device', h.delivered, 0);
        await rejects(
            'and a send after it is refused',
            t.link.send(Wire.encodeStop()),
            /not connected/,
            'ARENA_NOT_SENT'
        );
        letCancel();
        await flush(20);
        check('the port is closed once the reader has let go', h.closes, 1);
        h.undo();

        // A reply that is read before the port reports the write as done is the answer
        // when the report follows within the time limit, and the connection stays.
        await t.link.connect();
        h = hold();
        const s3 = t.link.send(Wire.encodeStop(), { timeoutMs: 80 });
        const s3b = t.link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 80 });
        s3b.catch(() => {});
        await flush();
        const w3 = h.held[0];
        t.state.reader.push(Frame.replyToWire(STOP_OK, w3.reqNo));
        await flush(15);
        check('until then the next request is not written', h.held.length, 1);
        w3.go();
        check(
            'a reply that comes before the write is reported done is taken once it is',
            arr(await s3),
            STOP_OK
        );
        await flush(5);
        check('and the next request is written after it', h.held.length, 2);
        h.held[1].go();
        await flush();
        t.answer(INFO_OK);
        check('and answered', arr(await s3b), INFO_OK);
        checkBool('the connection stays', t.link.connected && h.aborts === 0);

        // A reply with the number of a command the port never reports as written is not
        // its answer (the second copy of an old reply, after the numbers came round):
        // the request fails, the writer is aborted, nothing is written behind it.
        const lost1 = t.lost.length;
        const s4 = t.link.send(Wire.encodeStop(), { timeoutMs: 60 });
        const s5 = t.link.send([2, 0xff, 3], { timeoutMs: 60 });
        s4.catch(() => {});
        s5.catch(() => {});
        await flush();
        t.state.reader.push(Frame.replyToWire(STOP_OK, h.held[2].reqNo));
        await rejects(
            'a reply for a command the port does not report as written is not taken',
            s4,
            /a reply came.*did not report the command as written.*not known/,
            'ARENA_WRITE_STALLED'
        );
        await rejects('the command queued behind it is not sent', s5, null, 'ARENA_NOT_SENT');
        check(
            'the writer is aborted, the queued command never reached the port, the loss is reported',
            [h.aborts, h.held.length, t.lost.length - lost1, t.link.connected],
            [1, 3, 1, false]
        );
        await flush(20);
        h.undo();

        // A write the port reports as failed: part of the command may have gone out, so
        // it is not "not sent", and the connection ends.
        await t.link.connect();
        h = hold();
        const lost2 = t.lost.length;
        const s6 = t.link.send(Wire.encodeStop(), { timeoutMs: 60 });
        const s7 = t.link.send([2, 0xff, 3], { timeoutMs: 60 });
        s6.catch(() => {});
        s7.catch(() => {});
        await flush();
        h.held[0].fail(new Error('device gone'));
        await rejects(
            'a write the port reports as failed is not "not sent"',
            s6,
            /the write failed \(device gone\).*not known/,
            'ARENA_WRITE_FAILED'
        );
        await rejects('the command queued behind it is not sent', s7, null, 'ARENA_NOT_SENT');
        check(
            'the connection ended, the loss is reported, the queued command never reached the port',
            [t.link.connected, t.lost.length - lost2, h.held.length],
            [false, 1, 1]
        );
        await flush(20);
        h.undo();
        await t.link.close();
    }

    // ───────────────────────── 8. old input at the open ─────────────────────────
    // The wire format, "What a host does": to forget old input, read until 20 ms bring
    // nothing (a computer can hold about 1 MB of replies that nobody read).
    console.log('\n=== old input is forgotten at the open ===');
    {
        const t = setup();
        let t0 = Date.now();
        await t.link.connect();
        const plain = Date.now() - t0;
        checkBool(
            'with no input the open takes its 20 ms and little more',
            plain >= 20 && plain < 200,
            plain + ' ms'
        );
        await t.link.close();

        // Old replies arrive for about 100 ms after the port opened. The gaps between
        // them are this test's own timers: a run in which one of them was 15 ms or more
        // (a busy computer) shows nothing and is made again.
        let run = null;
        for (let attempt = 0; attempt < 5 && !(run && run.steady); attempt++) {
            if (run) await t.link.close();
            const dropped0 = t.link._dropped;
            const logs0 = t.logs.length;
            let done = false;
            const opening = t.link.connect().then(() => (done = true));
            await flush(1); // the port is open and the read loop runs
            let lastAt = Date.now();
            let steady = true;
            const doneWhile = [];
            for (let i = 0; i < 12; i++) {
                if (Date.now() - lastAt >= 15) steady = false;
                t.reader.push(Frame.replyToWire(STOP_OK, 1 + i));
                t.reader.push(Frame.replyToWire(INFO_OK, 100 + i));
                lastAt = Date.now();
                doneWhile.push(done);
                await flush(8);
            }
            await opening;
            run = {
                steady,
                doneWhile,
                after: Date.now() - lastAt,
                dropped: t.link._dropped - dropped0,
                logs: t.logs.slice(logs0)
            };
        }
        checkBool('old input arrived without a gap of 15 ms (the test itself)', run.steady);
        checkBool(
            'the open is not done while old input arrives',
            run.doneWhile.every((d) => !d),
            JSON.stringify(run.doneWhile)
        );
        checkBool(
            'and is done 20 ms after the last byte',
            run.after >= 20 && run.after < 200,
            run.after + ' ms'
        );
        check('the old replies were dropped and counted', run.dropped, 24);
        checkBool(
            'and the log says how many',
            run.logs.some((l) => l.includes('dropped 24 old frame(s) at the open'))
        );
        const p = t.link.send(Wire.encodeStop());
        await flush();
        t.answer(STOP_OK);
        check('the first request after it is answered by its own reply', arr(await p), STOP_OK);
        await t.link.close();

        // Half an old reply during the wait, its rest after the first request: the old
        // reply has the number and the opcode of that request, and must not answer it.
        {
            const random = Math.random;
            Math.random = () => 0.5;
            const old = Frame.replyToWire([4, 0, 0x30, 1, 2], 129); // not the real answer
            let joined = false;
            const first = t.link.connect();
            await flush(1);
            t.reader.push(old.subarray(0, 6));
            const second = t.link.connect().then(() => (joined = true));
            await flush(4);
            checkBool(
                'while old input is dropped the link is not connected, and a second connect() waits',
                !t.link.connected && !joined
            );
            await rejects(
                'a request in that time is not written',
                t.link.send(Wire.encodeStop()),
                /not connected/,
                'ARENA_NOT_SENT'
            );
            await first;
            await second;
            Math.random = random;
            checkBool('then both are done and the link is connected', t.link.connected && joined);
            const writes = t.writer.writes.length;
            const q = t.link.send(Wire.encodeStop(), { timeoutMs: 400 });
            await flush();
            check('the first request has the number of the old reply', t.last().reqNo, 129);
            check('one request was written', t.writer.writes.length, writes + 1);
            t.reader.push(old.subarray(6)); // the rest of the old reply
            await flush(20);
            checkBool('the rest of the old reply does not answer it', t.link._inflight !== null);
            t.answer(STOP_OK);
            check('its own reply does', arr(await q), STOP_OK);
            await t.link.close();
        }

        // a controller that never stops sending is waited for 2 s, not longer
        t0 = Date.now();
        let open2 = false;
        const never = t.link.connect().then(() => (open2 = true));
        await flush(1);
        while (!open2 && Date.now() - t0 < 4000) {
            t.reader.push(Frame.buildFrame(0, Frame.UNASKED_DEBUG_TEXT, Buffer.from('tick')));
            await flush(5);
        }
        await never;
        const took = Date.now() - t0;
        checkBool(
            'input that never stops: the open is done after 2 s',
            took >= 2000 && took < 2600,
            took + ' ms'
        );
        checkBool(
            'and the log says that old input may still arrive',
            t.logs.some((l) => l.includes('did not stop sending for 2000 ms'))
        );
        await t.link.close();

        // the connection ends during the wait
        const ending = t.link.connect();
        await flush(1);
        const err = new Error('Break received');
        err.name = 'BreakError';
        t.reader.fail(err);
        await rejects('a read error during the wait: the open fails', ending, /closed while/);
        await flush(30);
        checkBool('and the connection has ended', !t.link.connected);
        const closing = t.link.connect();
        await flush(1);
        await t.link.close();
        await rejects('a close during the wait: the open fails', closing, /closed while/);
        checkBool('and the link is closed', !t.link.connected);
        await t.link.connect();
        const r = t.link.send(Wire.encodeStop());
        await flush();
        t.answer(STOP_OK);
        check('and Connect works again', arr(await r), STOP_OK);
        await t.link.close();
    }

    // ───────── review of 2027-01-01: number reuse, and a write report across connections ─────────
    console.log('\n=== a refused command takes no request number ===');
    {
        // A Stop that gets no reply, 254 commands the link refuses, a second Stop. With a
        // number taken at every call the second Stop had the number of the first, and
        // the late reply to the first read as its answer.
        const t = setup();
        await t.link.connect();
        const first = t.link.send(Wire.encodeStop(), { timeoutMs: 30 });
        await rejects('a Stop without a reply times out', first, /./);
        const n1 = t.last().reqNo;
        let refused = 0;
        for (let i = 0; i < 254; i++) {
            await t.link.send(Wire.encodeGetPatternFile(1)).catch((e) => {
                if (e.code === 'ARENA_NOT_SENT') refused++;
            });
        }
        const second = t.link.send(Wire.encodeStop(), { timeoutMs: 200 });
        await flush();
        const n2 = t.last().reqNo;
        check(
            '254 refused commands later, the second Stop has the next number, not the first one again',
            [refused, n2, t.link._unanswered],
            [254, (n1 % 255) + 1, 2]
        );
        let done = false;
        second.then(
            () => (done = true),
            () => (done = true)
        );
        t.state.reader.push(Frame.replyToWire(STOP_OK, n1));
        await flush(10);
        checkBool('the late reply to the first Stop is not the answer to the second', !done);
        t.answer(STOP_OK);
        check('its own reply is', arr(await second), STOP_OK);
        await t.link.close();
    }

    console.log('\n=== a write report that comes after its connection ===');
    {
        // The port holds each write until the test lets it go or fails it.
        const holdWrites = (t) => {
            const real = t.writer.write.bind(t.writer);
            const held = [];
            t.writer.write = (bytes) =>
                new Promise((resolve, reject) =>
                    held.push({
                        reqNo: Frame.reader(Frame.MAX_N_TO_CONTROLLER).feed(bytes)[0].frame.reqNo,
                        go: () => resolve(real(bytes)),
                        fail: reject
                    })
                );
            return { held, undo: () => delete t.writer.write };
        };

        // A reply is read, the port has not reported the write, the link is closed.
        let t = setup();
        await t.link.connect();
        let h = holdWrites(t);
        const s1 = t.link.send(Wire.encodeStop(), { timeoutMs: 400 });
        await flush();
        t.state.reader.push(Frame.replyToWire(STOP_OK, h.held[0].reqNo));
        await flush();
        const t0 = Date.now();
        const closing = t.link.close();
        await rejects(
            'a request whose write was never reported does not end well at close, reply or not',
            s1,
            /connection ended before the port reported the command as written/,
            'ARENA_WRITE_STALLED'
        );
        checkBool('and it ends with the close, not at its time limit', Date.now() - t0 < 200);
        await closing;
        h.undo();
        await t.link.connect();
        const lost0 = t.lost.length;
        h.held[0].fail(new Error('device gone')); // the OLD connection's write fails now
        await flush(10);
        checkBool(
            'a write of the old connection that fails later does not end the new connection',
            t.link.connected && t.lost.length === lost0
        );
        let r = t.link.send(Wire.encodeStop());
        await flush();
        t.answer(STOP_OK);
        check('which still works', arr(await r), STOP_OK);
        await t.link.close();

        // The same with a connection that is lost (not closed) during the wait.
        t = setup();
        await t.link.connect();
        h = holdWrites(t);
        const s2 = t.link.send(Wire.encodeStop(), { timeoutMs: 400 });
        await flush();
        t.state.reader.push(Frame.replyToWire(STOP_OK, h.held[0].reqNo));
        await flush();
        t.state.reader.fail(new Error('Break received'));
        await rejects(
            'a lost connection ends the wait too',
            s2,
            /connection ended before the port reported/,
            'ARENA_WRITE_STALLED'
        );
        h.undo();
        await flush(20);
        await t.link.close();

        // A reply that is too long for the reply form, read before the write is reported:
        // the request is rejected for its length, and the next one still waits for the
        // port's word on the first.
        t = setup();
        await t.link.connect();
        h = holdWrites(t);
        const s3 = t.link.send(Wire.encodeStop(), { timeoutMs: 300 });
        const s4 = t.link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 300 });
        s3.catch(() => {});
        s4.catch(() => {});
        await flush();
        t.state.reader.push(
            Frame.buildFrame(h.held[0].reqNo, 0x30, [0, ...new Array(300).fill(1)])
        );
        await flush(15);
        check(
            'a too-long reply before the write report: the next request is not written yet',
            h.held.length,
            1
        );
        const lost1 = t.lost.length;
        h.held[0].fail(new Error('device gone'));
        await rejects(
            'and a write that then fails ends the connection',
            s3,
            /the write failed/,
            'ARENA_WRITE_FAILED'
        );
        await rejects('the request behind it is not sent', s4, null, 'ARENA_NOT_SENT');
        check(
            'nothing was written behind it, and the loss is reported',
            [h.held.length, t.lost.length - lost1, t.link.connected],
            [1, 1, false]
        );
        h.undo();
        await flush(20);

        // The usual order (the write is reported, then the reply comes) with a too-long
        // reply: its own error, and the connection stays.
        t = setup();
        await t.link.connect();
        const s5 = t.link.send(Wire.encodeStop(), { timeoutMs: 300 });
        await flush();
        t.state.reader.push(Frame.buildFrame(t.last().reqNo, 0x30, [0, ...new Array(300).fill(1)]));
        await rejects(
            'a too-long reply after the write report',
            s5,
            /too long/,
            'ARENA_REPLY_TOO_LONG'
        );
        r = t.link.send(Wire.encodeStop());
        await flush();
        t.answer(STOP_OK);
        check('the connection stays', [arr(await r), t.link.connected], [STOP_OK, true]);
        await t.link.close();
    }

    // Fourth review (2027-01-01): a connection that ends (close(), a read error) while
    // the port still holds a command told the caller "failed" and left the command in
    // the port's queue, where it could go out afterwards. Only the time limit aborted
    // the writer. And a Stop that was written and answered lost its answer when the
    // connection ended between the port's report and the link's next step.
    console.log('\n=== a connection that ends with a write the port has not reported ===');
    {
        const ALL_ON = [2, 0xff, 3];
        // The port holds each write until the test lets it go. An abort of the writer
        // drops what is held: what is let go after it does not reach the device. That is
        // THIS fake's rule. It shows that the link asks for the abort at the right
        // moment, not that an abort stops a write on a real port (a native stream can
        // still deliver a write that has begun; review of 2027-01-01). The reader's cancel is held too (a port slow to let go).
        const holdPort = (t) => {
            const real = t.writer.write.bind(t.writer);
            const h = { held: [], aborts: 0, delivered: 0, letCancel: null, cancelAsked: 0 };
            t.writer.write = (bytes) => {
                const w = {
                    reqNo: Frame.reader(Frame.MAX_N_TO_CONTROLLER).feed(bytes)[0].frame.reqNo
                };
                w.promise = new Promise((resolve, reject) => {
                    w.go = () => {
                        if (h.aborts) return reject(new Error('aborted'));
                        h.delivered++;
                        real(bytes);
                        resolve();
                    };
                    w.fail = reject;
                });
                h.held.push(w);
                return w.promise;
            };
            t.writer.abort = async () => {
                h.aborts++;
                h.held.forEach((w) => w.fail(new Error('aborted')));
            };
            const reader = t.reader;
            const cancel0 = reader.cancel.bind(reader);
            reader.cancel = () => {
                h.cancelAsked++;
                return new Promise((resolve) => (h.letCancel = () => resolve(cancel0())));
            };
            h.undo = () => {
                delete t.writer.write;
                delete t.writer.abort;
            };
            return h;
        };

        // close() with the command in flight and not taken by the port
        let t = setup();
        await t.link.connect();
        let h = holdPort(t);
        const a1 = t.link.send(ALL_ON, { timeoutMs: 2000 });
        a1.catch(() => {});
        await flush();
        let closing = t.link.close();
        check(
            'close with a command the port still holds: the writer is aborted at once',
            h.aborts,
            1
        );
        await rejects('its caller is told it failed', a1);
        h.held[0].go(); // the port takes bytes again
        await flush(5);
        check('and the command does not go out afterwards', h.delivered, 0);
        h.letCancel();
        await closing;
        h.undo();

        // a read error with the command in flight and not taken by the port
        t = setup();
        await t.link.connect();
        h = holdPort(t);
        const a2 = t.link.send(ALL_ON, { timeoutMs: 2000 });
        a2.catch(() => {});
        await flush();
        t.state.reader.fail(new Error('Break received'));
        await rejects('a read error rejects the command the port still holds', a2);
        check(
            'and the writer is aborted before the reader has let go',
            [h.aborts, h.letCancel !== null],
            [1, true]
        );
        h.held[0].go();
        await flush(5);
        check('so that command does not go out afterwards either', h.delivered, 0);
        h.letCancel();
        await flush(20);
        h.undo();
        await t.link.close();

        // a reply was read first (the write report is owed), then the link is closed
        t = setup();
        await t.link.connect();
        h = holdPort(t);
        const a3 = t.link.send(ALL_ON, { timeoutMs: 2000 });
        a3.catch(() => {});
        await flush();
        t.state.reader.push(Frame.replyToWire([2, 0, 0xff], h.held[0].reqNo));
        await flush();
        closing = t.link.close();
        check('close with a write report owed: the writer is aborted at once', h.aborts, 1);
        await rejects(
            'the reply is not taken as its answer',
            a3,
            /connection ended before the port reported the command as written/,
            'ARENA_WRITE_STALLED'
        );
        h.held[0].go();
        await flush(5);
        check('and the command does not go out after that', h.delivered, 0);
        h.letCancel();
        await closing;
        h.undo();

        // A command that the port HAS reported is not dropped: no abort at close.
        t = setup();
        await t.link.connect();
        h = holdPort(t);
        const a4 = t.link.send(Wire.encodeStop(), { timeoutMs: 2000 });
        a4.catch(() => {});
        await flush();
        h.held[0].go();
        await flush();
        closing = t.link.close();
        check('close after the port reported the write: nothing to abort', h.aborts, 0);
        await rejects('the request in flight ends with the close', a4);
        h.letCancel();
        await closing;
        h.undo();

        // The reply is read, the port reports the write, and the link is closed before
        // the request has gone on (the close runs right behind the port's report): the
        // Stop was written and answered, and that is what its caller gets.
        t = setup();
        await t.link.connect();
        h = holdPort(t);
        const s1 = t.link.send(Wire.encodeStop(), { timeoutMs: 2000 });
        s1.catch(() => {});
        await flush();
        t.state.reader.push(Frame.replyToWire(STOP_OK, h.held[0].reqNo));
        await flush();
        closing = null;
        h.held[0].promise.then(() => {
            closing = t.link.close();
        });
        h.held[0].go();
        let got = null;
        try {
            got = arr(await s1);
        } catch (e) {
            got = (e && e.code) || String(e);
        }
        check('a Stop that was written and answered keeps its answer at close', got, STOP_OK);
        check('and nothing is aborted for it', [h.aborts, h.delivered], [0, 1]);
        h.letCancel();
        await closing;
        h.undo();

        // The same moment with a write the port reports as FAILED: the caller is told
        // that, not that no report came.
        t = setup();
        await t.link.connect();
        h = holdPort(t);
        const s2 = t.link.send(Wire.encodeStop(), { timeoutMs: 2000 });
        s2.catch(() => {});
        await flush();
        t.state.reader.push(Frame.replyToWire(STOP_OK, h.held[0].reqNo));
        await flush();
        closing = null;
        h.held[0].promise.then(null, () => {
            closing = t.link.close();
        });
        h.held[0].fail(new Error('device gone'));
        await rejects(
            'a write reported as failed right before the close is told as a failed write',
            s2,
            /the write failed \(device gone\).*connection has ended/,
            'ARENA_WRITE_FAILED'
        );
        h.letCancel();
        await closing;
        h.undo();

        // and the link still connects and works after all of that
        await t.link.connect();
        const r = t.link.send(Wire.encodeStop());
        await flush();
        t.answer(STOP_OK);
        check('Connect on the same port works afterwards', arr(await r), STOP_OK);
        await t.link.close();
    }

    console.log('\n' + passed + ' / ' + (passed + failed) + ' checks passed');
    process.exit(failed ? 1 : 0);
}

main().catch((e) => {
    console.log('FAIL  the test ended with an error: ' + (e && e.stack ? e.stack : e));
    process.exit(1);
});
