#!/usr/bin/env node
/**
 * Hardware-free tests for js/arena-link.js (the Web Serial transport).
 *
 * Run: node tests/test-arena-link.js
 *
 * A real arena needs manual verification, but the risky logic — stream
 * de-framing across chunk boundaries, single-flight + echo-verified
 * correlation, timeout cleanup + rx flush, read-error/disconnect teardown, and
 * partial-open rollback — is all exercised here with a fake reader/writer/port
 * and an injected `navigator.serial`. No browser, no hardware.
 *
 * Exits 0 on PASS, 1 on any FAIL. Wired into `npm test` for CI.
 */

'use strict';

const ArenaLink = require('../js/arena-link.js');
const Wire = require('../js/arena-wire-g6.js');

let totalChecks = 0;
let failures = 0;

const hex = (bytes) =>
    Array.from(bytes)
        .map((b) => b.toString(16).padStart(2, '0'))
        .join(' ');

function checkBool(name, ok, info) {
    totalChecks++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${info ? ' — ' + info : ''}`);
    if (!ok) failures++;
}

function checkBytes(name, got, expectedHex) {
    totalChecks++;
    const gotHex = hex(got);
    const ok = gotHex === expectedHex;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}: got [${gotHex}], expected [${expectedHex}]`);
    if (!ok) failures++;
}

// Assert a promise rejects, optionally matching the message.
async function checkRejects(name, promise, matcher) {
    totalChecks++;
    let rejected = false;
    let msg = '';
    try {
        await promise;
    } catch (e) {
        rejected = true;
        msg = (e && e.message) || String(e);
    }
    const ok = rejected && (!matcher || matcher.test(msg));
    console.log(
        `  ${ok ? 'PASS' : 'FAIL'}  ${name}${rejected ? ' — ' + msg : ' (did NOT reject)'}`
    );
    if (!ok) failures++;
}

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
    // Test driver: deliver an incoming chunk to the read loop.
    push(chunk) {
        const item = { value: Uint8Array.from(chunk), done: false };
        if (this.waiters.length) this.waiters.shift().resolve(item);
        else this.queue.push(item);
    }
    // Test driver: make the in-flight read() reject (simulate I/O failure).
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
    constructor(opts) {
        this.writes = [];
        this._opts = opts || {};
    }
    async write(bytes) {
        if (this._opts.failWrite) throw new Error('write failed');
        this.writes.push(Uint8Array.from(bytes));
    }
    releaseLock() {}
}

class FakePort {
    constructor(reader, writer, opts) {
        this._reader = reader;
        this._writer = writer;
        this._opts = opts || {};
        this.opened = false;
        this.closed = false;
    }
    async open(opts) {
        this.opened = true;
        this.openOpts = opts;
        this._reader.canceled = false; // a real port has a new stream at every open
    }
    async close() {
        this.closed = true;
    }
    get readable() {
        return { getReader: () => this._reader };
    }
    get writable() {
        return {
            getWriter: () => {
                if (this._opts.failGetWriter) throw new Error('getWriter failed');
                return this._writer;
            }
        };
    }
}

// Build a fresh link + injected navigator.serial for one scenario.
function setup(opts) {
    opts = opts || {};
    const reader = new FakeReader();
    const writer = new FakeWriter(opts.writer);
    const port = new FakePort(reader, writer, opts.port);
    const listeners = {};
    global.navigator = {
        serial: {
            requestPort: async () => port,
            addEventListener: (t, fn) => {
                (listeners[t] = listeners[t] || []).push(fn);
            },
            removeEventListener: (t, fn) => {
                const a = listeners[t] || [];
                const i = a.indexOf(fn);
                if (i >= 0) a.splice(i, 1);
            },
            _dispatch: (t, ev) => {
                (listeners[t] || []).slice().forEach((fn) => fn(ev));
            }
        }
    };
    const events = { errors: [], disconnects: 0 };
    const link = new ArenaLink({
        onError: (e) => events.errors.push(e),
        onDisconnect: () => {
            events.disconnects++;
        }
    });
    return { link, reader, writer, port, events };
}

// Canonical request encoders + matching response frames.
const REQ_INFO = '01 c2';
const REQ_SPI = '01 c6';
const RESP_INFO = Uint8Array.from([0x04, 0x00, 0xc2, 0x02, 0x11]); // echo 0xC2
const RESP_SPI = Uint8Array.from([0x04, 0x00, 0xc6, 0x14, 0x00]); // echo 0xC6

// GET_PATTERN_FILE (0x84) header frame [10, status 0, 0x84, size u64 LE] + a body.
function fileHeader(size) {
    const h = new Uint8Array(11);
    h[0] = 10;
    h[2] = 0x84;
    h[3] = size & 0xff;
    h[4] = (size >> 8) & 0xff;
    h[5] = (size >> 16) & 0xff;
    h[6] = (size >>> 24) & 0xff;
    return h;
}
const fileBody = (n) => Uint8Array.from({ length: n }, (_, i) => i & 0xff);

let finishedAll = false;
// A promise that never settles ends Node with exit code 0 and no summary: a failure.
process.on('exit', () => {
    if (!finishedAll) {
        console.error('FAIL  the test ended before its summary (a promise never settled)');
        process.exitCode = 1;
    }
});

async function main() {
    console.log('=== feature detection ===');
    delete global.navigator;
    checkBool('isSupported() false without navigator.serial', ArenaLink.isSupported() === false);

    console.log('\n=== guards ===');
    {
        const { link } = setup();
        checkBool('isSupported() true with navigator.serial', ArenaLink.isSupported() === true);
        await checkRejects(
            'send before connect rejects',
            link.send(Wire.encodeGetControllerInfo()),
            /not connected/
        );
    }

    console.log('\n=== connect + correlated response round-trip ===');
    {
        const { link, reader, writer, port } = setup();
        await link.connect();
        checkBool('connected after connect()', link.connected === true);
        const p = link.send(Wire.encodeGetControllerInfo());
        await flush();
        checkBytes('request written to port', writer.writes[0], REQ_INFO);
        reader.push(RESP_INFO);
        const frame = await p;
        checkBytes('resolves with response frame', frame, '04 00 c2 02 11');
        const info = Wire.decodeControllerInfo(Wire.decodeResponse(frame));
        checkBool('frame decodes (version=2)', info && info.version === 2);
        await link.close();
        checkBool('not connected after close()', link.connected === false);
        checkBool('port closed after close()', port.closed === true);
    }

    console.log('\n=== echo verification (desync) ===');
    {
        const { link, reader } = setup();
        await link.connect();
        const p = link.send(Wire.encodeGetControllerInfo()); // expects echo 0xc2
        await flush();
        reader.push(RESP_SPI); // echo 0xC6 — wrong
        await checkRejects('mismatched echo rejects as desync', p, /desync/);
        // A caller that must tell "a frame came, the wrong one" from "nothing came" (the
        // session's boot gate) reads the code.
        const code = await p.then(
            () => null,
            (e) => e.code
        );
        checkBool('…with the code ARENA_LINK_DESYNC', code === 'ARENA_LINK_DESYNC');
        await link.close();
    }

    console.log('\n=== de-framing across chunk boundaries ===');
    {
        const { link, reader } = setup();
        await link.connect();
        const p = link.send(Wire.encodeGetControllerInfo());
        await flush();
        reader.push([0x04, 0x00]); // first half of the frame
        await flush();
        reader.push([0xc2, 0x02, 0x11]); // second half
        const frame = await p;
        checkBytes('split frame reassembled', frame, '04 00 c2 02 11');
        await link.close();
    }

    console.log('\n=== runt/stray bytes ignored ===');
    {
        const { link, reader } = setup();
        await link.connect();
        const p = link.send(Wire.encodeGetControllerInfo());
        await flush();
        reader.push([0x00]); // claimedLen 0 — runt
        reader.push([0x01, 0x00]); // claimedLen 1, no echo — runt
        await flush();
        reader.push(RESP_INFO); // the real reply
        const frame = await p;
        checkBytes('runts skipped, real frame resolves', frame, '04 00 c2 02 11');
        await link.close();
    }

    console.log('\n=== timeout + rx flush recovery ===');
    {
        const { link, reader } = setup();
        await link.connect();
        const p = link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 20 });
        await flush();
        await checkRejects('send times out with no reply', p, /timeout/);
        // rxBuf was flushed + inflight cleared — a fresh send still works.
        const p2 = link.send(Wire.encodeGetControllerInfo());
        await flush();
        reader.push(RESP_INFO);
        const frame = await p2;
        checkBytes('send works again after a timeout', frame, '04 00 c2 02 11');
        await link.close();
    }

    console.log('\n=== late response after timeout does not poison the next request ===');
    {
        const { link, reader } = setup();
        await link.connect();
        const p1 = link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 20 }); // echo c2
        await flush();
        await checkRejects('first request times out', p1, /timeout/);
        reader.push(RESP_INFO); // the tardy echo-c2 reply — no request waiting, dropped
        await flush();
        const p2 = link.send(Wire.encodeGetSpiClock()); // echo c6
        await flush();
        reader.push(RESP_SPI); // echo c6
        const frame = await p2;
        checkBytes('next request gets its OWN reply, not the stale one', frame, '04 00 c6 14 00');
        await link.close();
    }

    console.log('\n=== single-flight serialization ===');
    {
        const { link, reader, writer } = setup();
        await link.connect();
        const p1 = link.send(Wire.encodeGetControllerInfo()); // echo c2
        const p2 = link.send(Wire.encodeGetSpiClock()); // echo c6
        await flush();
        checkBool('only the first request is written', writer.writes.length === 1);
        checkBytes('first write is get-info', writer.writes[0], REQ_INFO);
        reader.push(RESP_INFO); // resolves p1, releases p2 to write
        const f1 = await p1;
        await flush();
        checkBool('second request written after first resolves', writer.writes.length === 2);
        checkBytes('second write is get-spi', writer.writes[1], REQ_SPI);
        reader.push(RESP_SPI);
        const f2 = await p2;
        checkBytes('p1 resolved with get-info reply', f1, '04 00 c2 02 11');
        checkBytes('p2 resolved with get-spi reply', f2, '04 00 c6 14 00');
        await link.close();
    }

    console.log('\n=== read-loop error -> connection failure ===');
    {
        const { link, reader, port, events } = setup();
        await link.connect();
        const p = link.send(Wire.encodeGetControllerInfo());
        await flush();
        reader.fail(new Error('USB read failure'));
        await checkRejects('in-flight request rejected on read error', p, /USB read failure/);
        checkBool('onError fired', events.errors.length === 1);
        checkBool('onDisconnect fired', events.disconnects === 1);
        checkBool('not connected after read error', link.connected === false);
        await flush();
        checkBool('port closed after read error', port.closed === true);
        await link.close();
    }

    console.log('\n=== disconnect event -> clean teardown ===');
    {
        const { link, reader, port, events } = setup();
        await link.connect();
        const p = link.send(Wire.encodeGetControllerInfo());
        await flush();
        global.navigator.serial._dispatch('disconnect', { target: port });
        await checkRejects('in-flight request rejected on disconnect', p, /disconnected/);
        checkBool('onDisconnect fired (event)', events.disconnects === 1);
        checkBool('onError NOT fired on clean unplug', events.errors.length === 0);
        checkBool('not connected after disconnect', link.connected === false);
        reader.cancel(); // release the lingering read loop
        await link.close();
    }

    console.log('\n=== partial open() rollback ===');
    {
        const { link, port } = setup({ port: { failGetWriter: true } });
        await checkRejects(
            'open() rejects when getWriter throws',
            link.connect(),
            /getWriter failed/
        );
        checkBool('port closed on open rollback', port.closed === true);
        checkBool('not connected after failed open', link.connected === false);
    }

    console.log('\n=== write deadline: a stalled write rejects like a timeout ===');
    {
        const { link, writer, reader } = setup();
        await link.connect();
        writer.write = () => new Promise(() => {}); // USB write never completes
        const t0 = Date.now();
        await checkRejects(
            'stalled write → timeout rejection',
            link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 40 }),
            /response timeout/
        );
        checkBool('rejected promptly (not hung)', Date.now() - t0 < 1000);
        checkBool('no request left in flight', link._inflight === null);
        reader.cancel();
        await link.close();
    }

    console.log(
        '\n=== open(): 1 MiB Web Serial read buffer (Chrome default 255 B loses bulk bytes) ==='
    );
    {
        const { link, reader, port } = setup();
        await link.connect();
        checkBool(
            'default bufferSize is 1 MiB',
            port.openOpts && port.openOpts.bufferSize === 1 << 20,
            JSON.stringify(port.openOpts)
        );
        checkBool('baudRate still passed', port.openOpts && port.openOpts.baudRate === 115200);
        reader.cancel();
        await link.close();
    }
    {
        const { link, reader, port } = setup();
        await link.connect({ bufferSize: 4096 });
        checkBool('bufferSize override honored', port.openOpts.bufferSize === 4096);
        reader.cancel();
        await link.close();
    }

    console.log('\n=== bulk read (0x84): body across chunks, stall detection ===');
    {
        const { link, reader } = setup();
        await link.connect();
        const p = link.sendBulkRead(Wire.encodeGetPatternFile(1), { timeoutMs: 2000 });
        await flush();
        const body = fileBody(600);
        const first = new Uint8Array(11 + 100);
        first.set(fileHeader(600), 0);
        first.set(body.subarray(0, 100), 11);
        reader.push(first); // header + the first body bytes in one chunk
        reader.push(body.subarray(100, 400));
        reader.push(body.subarray(400));
        const data = await p;
        checkBool('bulk body reassembled', data.length === 600 && data[599] === body[599]);
        reader.cancel();
        await link.close();
    }
    {
        // Bench 2026-10-07: the body arrived ~1 KB short and the read waited out its
        // full timeout while every later command queued behind it.
        const { link, reader } = setup();
        await link.connect();
        const t0 = Date.now();
        const p = link.sendBulkRead(Wire.encodeGetPatternFile(1), {
            timeoutMs: 5000,
            idleTimeoutMs: 40
        });
        await flush();
        reader.push(fileHeader(1000));
        reader.push(fileBody(700)); // 300 bytes never come
        await checkRejects('short body rejects as stalled', p, /stalled: got 700\/1000 bytes/);
        checkBool('rejected at the idle limit, not the 5 s timeout', Date.now() - t0 < 1000);
        // The queue is free again: the next command goes out and resolves.
        const q = link.send(Wire.encodeGetControllerInfo());
        await flush();
        reader.push(RESP_INFO);
        checkBytes('next command works after a stalled bulk read', await q, '04 00 c2 02 11');
        reader.cancel();
        await link.close();
    }
    console.log('\n=== a late reply during a bulk read (issue 311: the Studio froze) ===');
    {
        // A 0x88 times out (a controller busy with its SD card right after a reset), the
        // thumbnail download goes out next, and the 0x88 reply arrives then.
        const { link, reader } = setup();
        let logs = 0;
        link._onLog = () => logs++;
        await link.connect();
        const slow = link.send(Wire.encodeGetPatternInfo(2), { timeoutMs: 30 });
        await checkRejects('the slow request times out', slow, /response timeout/);
        const p = link.sendBulkRead(Wire.encodeGetPatternFile(1), { timeoutMs: 2000 });
        await flush();
        logs = 0;
        reader.push([4, 0, 0x88, 1, 0]); // the late reply
        await flush();
        const body = new Uint8Array(60000); // a dark pattern: zeros
        body[59999] = 7;
        reader.push(fileHeader(60000));
        for (let o = 0; o < 60000; o += 16384) reader.push(body.subarray(o, o + 16384));
        const data = await p;
        checkBool(
            'the late reply is dropped and the download completes',
            data.length === 60000 && data[59999] === 7
        );
        checkBool('a handful of log lines, not one per byte', logs < 10);
        reader.cancel();
        await link.close();
    }
    {
        // A frame that is a real desync (no request timed out) still rejects the bulk read,
        // and its header + body, which arrive anyway, are swallowed: not read as frames.
        const { link, reader } = setup();
        let logs = 0;
        link._onLog = () => logs++;
        await link.connect();
        const p = link.sendBulkRead(Wire.encodeGetPatternFile(1), { timeoutMs: 2000 });
        p.catch(() => {});
        await flush();
        reader.push([4, 0, 0xc6, 1, 0]);
        await checkRejects('desync rejects the bulk read', p, /desync/);
        const q = link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 1000 });
        await flush();
        logs = 0;
        const N = 178000;
        const body = new Uint8Array(N); // zeros: every byte a one-byte "frame" before the fix
        body.fill(4, 1000, 2000); // and bytes that look like frame lengths
        const t0 = Date.now();
        const first = new Uint8Array(11 + 5000);
        first.set(fileHeader(N), 0);
        reader.push(first); // header + the first body bytes in one chunk
        for (let o = 5000; o < N; o += 16384) reader.push(body.subarray(o, o + 16384));
        await flush(20);
        checkBool('the orphan body costs a few log lines (was ' + N + ')', logs < 10);
        checkBool('and no time', Date.now() - t0 < 500);
        reader.push(RESP_INFO); // the reply of the request that was in flight during the body
        checkBytes(
            'the request in flight during the orphan body gets its own reply',
            await q,
            '04 00 c2 02 11'
        );
        reader.cancel();
        await link.close();
    }
    {
        // The same skipped body, but its last bytes and the reply to the request in
        // flight arrive in ONE serial chunk. The reply must be parsed at once: left in
        // the buffer it would wait for another chunk and the request would time out.
        const { link, reader } = setup();
        link._onLog = () => {};
        await link.connect();
        const p = link.sendBulkRead(Wire.encodeGetPatternFile(1), { timeoutMs: 2000 });
        p.catch(() => {});
        await flush();
        reader.push([4, 0, 0xc6, 1, 0]);
        await checkRejects('desync rejects the bulk read (one-chunk case)', p, /desync/);
        const q = link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 300 });
        await flush();
        const N = 40000;
        const body = new Uint8Array(N);
        reader.push(fileHeader(N));
        reader.push(body.subarray(0, 30000));
        const last = new Uint8Array(10000 + RESP_INFO.length);
        last.set(body.subarray(30000), 0);
        last.set(RESP_INFO, 10000); // the end of the body and the next reply, together
        reader.push(last);
        checkBytes(
            'a reply in the same chunk as the end of a skipped body is delivered',
            await q,
            '04 00 c2 02 11'
        );
        checkBool('nothing is left in the receive buffer', link._rxBuf.length === 0);
        reader.cancel();
        await link.close();
    }
    {
        // A bulk read that was rejected (desync), then a quick close and reopen of the
        // same port, then a download of ANOTHER file. The controller did not reset: the
        // old file's header and body still arrive, now on the new connection. They are
        // skipped (the skip window outlives the connection) and the new download gets
        // its own bytes. The bulk header names no file, so nothing else could tell.
        const { link, reader } = setup();
        link._onLog = () => {};
        await link.connect();
        const p = link.sendBulkRead(Wire.encodeGetPatternFile(1), { timeoutMs: 2000 });
        p.catch(() => {});
        await flush();
        reader.push([4, 0, 0xc6, 1, 0]);
        await checkRejects('desync rejects the bulk read (reconnect case)', p, /desync/);
        reader.cancel();
        await link.close();
        await link.connect();
        const q = link.sendBulkRead(Wire.encodeGetPatternFile(2), { timeoutMs: 2000 });
        await flush();
        const oldFile = new Uint8Array(3000).fill(1);
        const newFile = new Uint8Array(2000).fill(2);
        reader.push(fileHeader(oldFile.length)); // what the old connection was owed
        reader.push(oldFile);
        reader.push(fileHeader(newFile.length));
        reader.push(newFile);
        const data = await q;
        checkBool(
            'after a reconnect the old file is skipped and the new download gets its own bytes',
            data.length === 2000 && data[0] === 2 && data[1999] === 2,
            data.length + ' bytes, first ' + data[0]
        );
        reader.cancel();
        await link.close();
    }
    {
        // Stray bytes with nothing in flight: counted, one line.
        const { link, reader } = setup();
        const lines = [];
        link._onLog = (m) => lines.push(m);
        await link.connect();
        lines.length = 0;
        reader.push(new Uint8Array(50000));
        await flush();
        checkBool(
            '50000 stray bytes → one log line',
            lines.length === 1 && /50000 stray/.test(lines[0])
        );
        const q = link.send(Wire.encodeGetControllerInfo(), { timeoutMs: 1000 });
        await flush();
        reader.push(RESP_INFO);
        checkBytes('the link still works after them', await q, '04 00 c2 02 11');
        reader.cancel();
        await link.close();
    }
    {
        // A slow but steady stream that outlasts the idle limit still completes.
        const { link, reader } = setup();
        await link.connect();
        const p = link.sendBulkRead(Wire.encodeGetPatternFile(1), {
            timeoutMs: 5000,
            idleTimeoutMs: 40
        });
        await flush();
        reader.push(fileHeader(500));
        for (let i = 0; i < 5; i++) {
            await flush(25); // 5 × 25 ms > the 40 ms idle limit in total
            reader.push(fileBody(100));
        }
        const data = await p.catch((e) => e);
        checkBool('steady slow body completes', data instanceof Uint8Array && data.length === 500);
        reader.cancel();
        await link.close();
    }

    console.log('\n=== quiet requests (a poll): not in the trace ===');
    {
        const { link, reader, writer } = setup();
        const lines = [];
        link._onLog = (m) => lines.push(m);
        await link.connect();
        lines.length = 0;
        const p = link.send(Wire.encodeGetControllerInfo(), { quiet: true });
        await flush();
        checkBytes('a quiet request is written all the same', writer.writes[0], REQ_INFO);
        reader.push(RESP_INFO);
        checkBytes('…and resolves with its reply', await p, '04 00 c2 02 11');
        checkBool(
            'no trace line for the request or its reply',
            lines.length === 0,
            lines.join('|')
        );
        const q = link.send(Wire.encodeGetControllerInfo());
        await flush();
        reader.push(RESP_INFO);
        await q;
        checkBool(
            'the next request is traced as before: one "->" line, one "<-" line',
            lines.length === 2 && /^->/.test(lines[0]) && /^\s+<-/.test(lines[1]),
            lines.join('|')
        );
        // A frame that is NOT the quiet request's reply is still traced (a desync must show).
        lines.length = 0;
        const r = link.send(Wire.encodeGetControllerInfo(), { quiet: true });
        await flush();
        reader.push(RESP_SPI);
        await r.catch(() => {});
        checkBool(
            'a wrong frame during a quiet request is traced',
            lines.some((m) => /<-/.test(m)),
            lines.join('|')
        );
        reader.cancel();
        await link.close();
    }

    console.log('\n=== background lane: user commands go first ===');
    {
        const { link, reader, writer } = setup();
        await link.connect();
        const order = [];
        const b1 = link.send(Wire.encodeGetPatternInfo(1), { background: true });
        const b2 = link.send(Wire.encodeGetPatternInfo(2), { background: true });
        const b3 = link.send(Wire.encodeGetPatternInfo(3), { background: true });
        await flush();
        checkBool('background request goes out when idle', writer.writes.length === 1);
        checkBool(
            'two background requests wait',
            link.pending.background === 2 && link.pending.inFlight,
            JSON.stringify(link.pending)
        );
        const fg = link.send(Wire.encodeGetSpiClock()); // the user's command
        const reply88 = (i) => [0x0e, 0x00, 0x88, i, 0, 2, 2, 10, 0, 0, 0, 0, 0, 0, 0];
        reader.push(reply88(1)); // finishes the in-flight background request
        await b1;
        await flush();
        checkBytes('the user command jumps the background queue', writer.writes[1], REQ_SPI);
        reader.push(RESP_SPI);
        await fg;
        await flush();
        reader.push(reply88(2));
        await b2;
        await flush();
        reader.push(reply88(3));
        await b3;
        writer.writes.forEach((w) => order.push(w[1].toString(16) + (w[2] ? ':' + w[2] : '')));
        checkBool(
            'then the background lane resumes in order',
            order.join(' ') === '88:1 c6 88:2 88:3',
            order.join(' ')
        );
        reader.cancel();
        await link.close();
    }
    {
        // A failed background request does not stall the queue.
        const { link, reader } = setup();
        await link.connect();
        const b = link.send(Wire.encodeGetPatternInfo(1), { background: true, timeoutMs: 20 });
        const f = link.send(Wire.encodeGetControllerInfo());
        await checkRejects('background request times out', b, /timeout/);
        await flush();
        reader.push(RESP_INFO);
        checkBytes('queued foreground request still runs', await f, '04 00 c2 02 11');
        reader.cancel();
        await link.close();
    }
    {
        // Callers see their reply before the next queued request is written.
        const { link, reader, writer } = setup();
        await link.connect();
        let writesAtResolve = -1;
        const p1 = link.send(Wire.encodeGetControllerInfo()).then(() => {
            writesAtResolve = writer.writes.length;
        });
        const p2 = link.send(Wire.encodeGetSpiClock()).catch(() => {}); // close() rejects it
        await flush();
        reader.push(RESP_INFO);
        await p1;
        checkBool('next request not yet written when the caller resumes', writesAtResolve === 1);
        reader.push(RESP_SPI);
        await p2;
        reader.cancel();
        await link.close();
    }

    console.log('\n=== reconnect(): granted-port reopen without a gesture (fw #50 recovery) ===');
    {
        // Same port still valid (no re-enumeration): reopen it.
        const { link, reader, port } = setup();
        await link.connect();
        global.navigator.serial._dispatch('disconnect', { target: port });
        await flush();
        checkBool('disconnected after unplug event', link.connected === false);
        global.navigator.serial.getPorts = async () => [port];
        const p = await link.reconnect({ timeoutMs: 500, pollMs: 20 });
        checkBool('reconnect reopened the same port', p === port && link.connected === true);
        reader.cancel();
        await link.close();
    }
    {
        // Re-enumerated: old port object is dead, one granted port matches VID/PID.
        const { link, reader, port } = setup();
        port.getInfo = () => ({ usbVendorId: 0x16c0, usbProductId: 0x0483 });
        await link.connect();
        global.navigator.serial._dispatch('disconnect', { target: port });
        await flush();
        port.open = async () => {
            throw new Error('device gone');
        };
        const reader2 = new FakeReader();
        const newPort = new FakePort(reader2, new FakeWriter());
        newPort.getInfo = () => ({ usbVendorId: 0x16c0, usbProductId: 0x0483 });
        const other = new FakePort(new FakeReader(), new FakeWriter());
        other.getInfo = () => ({ usbVendorId: 0x0403, usbProductId: 0x6001 }); // an FTDI, not ours
        global.navigator.serial.getPorts = async () => [other, newPort];
        const p = await link.reconnect({ timeoutMs: 500, pollMs: 20 });
        checkBool('reconnect picked the VID/PID match, not the FTDI', p === newPort);
        checkBool('connected on the new port', link.connected === true && link.port === newPort);
        reader.cancel();
        reader2.cancel();
        await link.close();
    }
    {
        // Ambiguous: two granted ports match → refuse (never guess a controller).
        const { link, reader, port } = setup();
        port.getInfo = () => ({ usbVendorId: 0x16c0, usbProductId: 0x0483 });
        await link.connect();
        global.navigator.serial._dispatch('disconnect', { target: port });
        await flush();
        port.open = async () => {
            throw new Error('device gone');
        };
        const a = new FakePort(new FakeReader(), new FakeWriter());
        const b = new FakePort(new FakeReader(), new FakeWriter());
        a.getInfo = b.getInfo = () => ({ usbVendorId: 0x16c0, usbProductId: 0x0483 });
        global.navigator.serial.getPorts = async () => [a, b];
        await checkRejects(
            'two matching granted ports → ambiguous',
            link.reconnect({ timeoutMs: 300, pollMs: 20 }),
            /ambiguous/
        );
        checkBool('still disconnected after refusal', link.connected === false);
        reader.cancel();
    }
    {
        // Nothing comes back: times out with a manual-connect hint.
        const { link, reader, port } = setup();
        await link.connect();
        global.navigator.serial._dispatch('disconnect', { target: port });
        await flush();
        port.open = async () => {
            throw new Error('device gone');
        };
        global.navigator.serial.getPorts = async () => [];
        const t0 = Date.now();
        await checkRejects(
            'no granted port → times out',
            link.reconnect({ timeoutMs: 120, pollMs: 20 }),
            /no granted port came back.*connect manually/
        );
        checkBool('honoured the timeout', Date.now() - t0 < 2000);
        reader.cancel();
    }

    console.log(`\n=== Summary ===\n${totalChecks - failures} / ${totalChecks} checks passed`);
    finishedAll = true;
    process.exit(failures > 0 ? 1 : 0);
}

main().catch((e) => {
    console.error('test harness crashed:', e);
    process.exit(1);
});
