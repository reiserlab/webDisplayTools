#!/usr/bin/env node
/**
 * Hardware-free checks for the three connection rules of js/arena-link.js.
 *
 * Run: node tests/test-arena-link-recovery.js [path-to-another-webDisplayTools-tree]
 *
 * A. A request belongs to its connection. A request made on a link that is closed,
 *    closing or lost is refused at once. When a connection ends (close() or a lost
 *    port), the request in flight and every queued request, in both lanes, are
 *    rejected. Nothing queued for one connection is written on the next.
 *      A1  a request on a link that is not connected is refused, not queued
 *      A2  close(): nothing reaches the port once it has begun
 *      A3  a request queued before the connection ended is never written after a reopen
 *      A4  a request of an earlier connection that reaches the sender is refused
 *      A5  a request rejected before any byte of it was written carries the code
 *          ARENA_NOT_SENT; one that was written and lost its reply does not
 * B. One teardown, with a time limit, for close() and for a lost connection.
 *      B1  close() twice is one teardown; a new connection waits for it
 *      B2  a teardown that never finishes is given up; that port is not opened again
 *      B3  a reader cancel that settles after the limit: the port is still closed, once
 *      B4  close() during the teardown of a lost connection runs after it
 *      B5  a reader whose cancel rejects is still unlocked, and the port closed
 *      B6  the reader of a connection that was given up cannot touch the next connection
 *      B7  reconnect(): a port whose close timed out is not closed a second time
 *      B8  one port at a time: a connect while connected, or while a port is being
 *          opened, does not replace the port in use; close() during an open
 *      B9  an open that fails half way (a stream lock cannot be taken) leaves no lock
 *          and no open port
 *      B10 close() ends a connect() / requestPort() whose chooser is still up and a
 *          reconnect() that is still looking for its port: nothing is opened afterwards;
 *          a standalone requestPort() does not replace the port of a newer connection
 * C. Any serial read error ends the connection: the port is closed, nothing is read
 *    or written afterwards, and Connect on the same port works.
 *      C1  every kind of read error (BreakError, NetworkError, …), then connect() and
 *          reconnect() on the same port
 *      C2  a read error during a pattern download: the download and a queued STOP are
 *          rejected, and bytes that arrive afterwards are never parsed
 *
 * Exits 0 on PASS, 1 on any FAIL.
 */

'use strict';

const path = require('path');
const root = path.resolve(process.argv[2] || path.join(__dirname, '..'));
const ArenaLink = require(path.join(root, 'js', 'arena-link.js'));
const Wire = require(path.join(root, 'js', 'arena-wire-g6.js'));

let total = 0;
let failures = 0;
function check(name, ok, info) {
    total++;
    if (!ok) failures++;
    console.log(
        '  ' + (ok ? 'PASS' : 'FAIL') + '  ' + name + (info !== undefined ? ' — ' + info : '')
    );
}
const sleep = (ms = 5) => new Promise((r) => setTimeout(r, ms));
function namedError(name, message) {
    const e = new Error(message);
    e.name = name;
    return e;
}
// Settles to { ok, value | error } within `ms`, or { pending: true }.
function settled(promise, ms) {
    return Promise.race([
        promise.then(
            (value) => ({ ok: true, value }),
            (error) => ({ ok: false, error })
        ),
        sleep(ms).then(() => ({ pending: true }))
    ]);
}
const why = (r) => (r.pending ? 'still pending' : r.ok ? 'resolved' : r.error && r.error.message);
const rejectedWith = (r, re) => r.ok === false && re.test((r.error && r.error.message) || '');

// ───────────────────────── fakes (Web Serial semantics) ─────────────────────────

class FakeReader {
    constructor() {
        this.waiters = [];
        this.queue = [];
        this.error = null;
        this.canceled = false;
        this.locked = false;
        this.reads = 0;
        this.cancelGate = null; // a promise: cancel() waits for it (a slow or wedged port)
        this.cancelError = null; // cancel() rejects with it
    }
    read() {
        this.reads++;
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
    // The stream ends (no error): every read from now on is { done: true }.
    end() {
        this.canceled = true;
        const ws = this.waiters;
        this.waiters = [];
        ws.forEach((w) => w.resolve({ value: undefined, done: true }));
    }
    async cancel() {
        if (this.cancelGate) await this.cancelGate;
        if (this.cancelError) throw this.cancelError;
        if (this.error) throw this.error; // cancel() on an errored stream rejects
        this.end();
    }
    // Releasing the lock rejects a read that is still pending (as the Streams standard says).
    releaseLock() {
        this.locked = false;
        const ws = this.waiters;
        this.waiters = [];
        ws.forEach((w) => w.reject(new TypeError('The reader was released.')));
    }
}

const USB = { usbVendorId: 0x16c0, usbProductId: 0x0483 };

// A port as Chrome gives it: open() on an open port and close() on a closed one throw
// InvalidStateError; close() rejects while its stream is locked; every open() has a new
// stream; a non-fatal read error (BreakError) leaves the port open with a NEW readable;
// a fatal one (NetworkError) leaves no readable.
class FakePort {
    constructor() {
        this.isOpen = false;
        this.reader = new FakeReader(); // the reader of the current stream
        this.writes = [];
        this.fatal = false;
        this.openCalls = 0;
        this.closeCalls = 0;
        this.closing = 0; // close() calls that have not settled
        this.maxClosing = 0;
        this.getReaderCalls = 0;
        this.closeGate = null; // a promise: close() waits for it
        this.openGate = null; // a promise: open() waits for it
        this.dead = false; // open() fails (the device is gone)
        this.stallWrite = false; // the next write hangs until releaseWrite() is called
        this.releaseWrite = null;
        this.writerLocked = false; // a writer holds the lock of the writable
        this.getWriterError = null; // the next getWriter() throws it (once)
        this.getReaderError = null; // the next getReader() throws it (once)
    }
    getInfo() {
        return USB;
    }
    async open() {
        if (this.isOpen) throw namedError('InvalidStateError', 'The port is already open.');
        if (this.dead) throw namedError('NetworkError', 'Failed to open serial port.');
        this.openCalls++;
        if (this.openGate) await this.openGate;
        this.isOpen = true;
        this.fatal = false;
        this.reader = new FakeReader();
    }
    async close() {
        this.closeCalls++;
        if (!this.isOpen) throw namedError('InvalidStateError', 'The port is already closed.');
        if (this.reader.locked) throw new TypeError('Cannot cancel a locked stream');
        if (this.writerLocked) throw new TypeError('Cannot abort a locked stream');
        this.closing++;
        this.maxClosing = Math.max(this.maxClosing, this.closing);
        if (this.closeGate) await this.closeGate;
        this.closing--;
        this.isOpen = false;
    }
    get readable() {
        if (!this.isOpen || this.fatal) return null;
        const r = this.reader;
        return {
            getReader: () => {
                if (this.getReaderError) {
                    const e = this.getReaderError;
                    this.getReaderError = null;
                    throw e;
                }
                if (r.locked) throw new TypeError('The stream is locked.');
                r.locked = true;
                this.getReaderCalls++;
                return r;
            }
        };
    }
    get writable() {
        const port = this;
        return {
            getWriter: () => {
                if (port.getWriterError) {
                    const e = port.getWriterError;
                    port.getWriterError = null;
                    throw e;
                }
                if (port.writerLocked) throw new TypeError('The stream is locked.');
                port.writerLocked = true;
                return {
                    async write(bytes) {
                        if (port.writeError) {
                            // The write fails: nothing reaches the device.
                            const e = port.writeError;
                            port.writeError = null;
                            throw e;
                        }
                        port.writes.push(Uint8Array.from(bytes));
                        if (port.stallWrite) {
                            port.stallWrite = false;
                            await new Promise((resolve) => (port.releaseWrite = resolve));
                        }
                    },
                    releaseLock() {
                        port.writerLocked = false;
                    }
                };
            }
        };
    }
    // Test drivers.
    push(chunk) {
        this.reader.push(chunk);
    }
    // The read in progress rejects. Returns the reader that failed.
    failRead(name, message) {
        const old = this.reader;
        if (name === 'NetworkError') this.fatal = true;
        else this.reader = new FakeReader(); // the new stream of the open port
        old.fail(namedError(name, message));
        return old;
    }
}

// One link, one port; `ser.pick` is what the chooser returns, `ser.granted` what
// getPorts() returns.
function setup(linkOptions) {
    const port = new FakePort();
    const events = { errors: [], disconnects: 0, log: [] };
    const listeners = {};
    const ser = {
        pick: port,
        granted: [port],
        chooserCalls: 0,
        requestPort: async () => {
            ser.chooserCalls++;
            return ser.pick;
        },
        getPorts: async () => ser.granted,
        addEventListener: (t, fn) => {
            (listeners[t] = listeners[t] || []).push(fn);
        },
        removeEventListener: (t, fn) => {
            const a = listeners[t] || [];
            const i = a.indexOf(fn);
            if (i >= 0) a.splice(i, 1);
        },
        dispatch: (t, ev) => {
            (listeners[t] || []).slice().forEach((fn) => fn(ev));
        }
    };
    // (Node's own `navigator` global is a getter: replace it.)
    Object.defineProperty(global, 'navigator', {
        configurable: true,
        writable: true,
        value: { serial: ser }
    });
    const link = new ArenaLink(
        Object.assign(
            {
                onDisconnect: () => events.disconnects++,
                onError: (e) => events.errors.push(e),
                onLog: (...parts) => events.log.push(parts.join(' '))
            },
            linkOptions || {}
        )
    );
    return { link, port, events, ser };
}

const INFO = () => Wire.encodeGetControllerInfo();
const STOP = () => Wire.encodeStop();
const FILE = (i) => Wire.encodeGetPatternFile(i);
const OK = (op) => [0x02, 0x00, op]; // a (short) ok reply that echoes `op`
function fileHeader(size) {
    return [0x0a, 0x00, 0x84, size & 0xff, (size >> 8) & 0xff, (size >> 16) & 0xff, 0, 0, 0, 0, 0];
}
const lastOp = (port) => (port.writes.length ? port.writes[port.writes.length - 1][1] : null);
const idle = (link) =>
    !link.pending.inFlight && !link.pending.foreground && !link.pending.background;
// A promise the test settles by hand.
function gate() {
    let open;
    const promise = new Promise((resolve) => (open = resolve));
    return { promise, open };
}

// One case: an exception in it is a failure of that case, and the next case still runs.
async function section(title, fn) {
    console.log('\n=== ' + title + ' ===');
    try {
        await fn();
    } catch (e) {
        check('case ran to its end', false, (e && e.stack) || e);
    }
}
// A rejection that nobody handles is a failure. A case that expects a rejection takes it
// where it occurs (settled(), a .catch); nothing is suppressed here.
process.on('unhandledRejection', (e) => {
    check('no unhandled rejection', false, (e && e.stack) || String(e));
});

// A promise that never settles ends Node with exit code 0 and no summary: a failure.
let finishedAll = false;
process.on('exit', () => {
    if (!finishedAll) {
        console.error('FAIL  the test ended before its summary (a promise never settled)');
        process.exitCode = 1;
    }
});

async function main() {
    // ───────────────────────── A. connection generation ─────────────────────────

    await section('A1. a request on a link that is not connected is refused', async () => {
        const { link, port } = setup();
        const never = await settled(link.send(INFO()), 50);
        check('never opened: send() is refused', rejectedWith(never, /not connected/), why(never));
        const neverBulk = await settled(link.sendBulkRead(FILE(1)), 50);
        check(
            'never opened: sendBulkRead() is refused',
            rejectedWith(neverBulk, /not connected/),
            why(neverBulk)
        );
        await link.connect();
        await link.close();
        const p = link.send(STOP());
        check('closed: the request is not queued', idle(link), JSON.stringify(link.pending));
        const closed = await settled(p, 50);
        check('closed: …it is refused at once', rejectedWith(closed, /not connected/), why(closed));
        const bg = await settled(link.send(INFO(), { background: true }), 50);
        check('closed: the background lane too', rejectedWith(bg, /not connected/), why(bg));
        check('nothing was written', port.writes.length === 0, port.writes.length);
    });

    await section('A2. close(): nothing reaches the port once it has begun', async () => {
        // close() cancels the reader first and that takes time; the writer is there
        // until it is done. A request made, or still queued, in that window must not be
        // written: it would be a hardware command during the teardown.
        const { link, port } = setup();
        await link.connect();
        const hold = gate();
        port.reader.cancelGate = hold.promise;
        const inflight = link.send(INFO(), { timeoutMs: 1000 });
        const queued = link.send(Wire.encodeSetAoVoltage(5000)); // behind the one in flight
        const queuedBg = link.sendBulkRead(FILE(1), { background: true });
        await sleep();
        check('one request is on the wire before close()', port.writes.length === 1);
        const closing = link.close();
        const made = link.send(Wire.encodeAllOn()); // a caller that reacts to the failure
        const madeBulk = link.sendBulkRead(FILE(2));
        const r = await Promise.all(
            [inflight, queued, queuedBg, made, madeBulk].map((p) => settled(p, 100))
        );
        check(
            'the request in flight fails: port closed',
            rejectedWith(r[0], /port closed/),
            why(r[0])
        );
        check(
            'a request queued behind it is rejected',
            rejectedWith(r[1], /not connected/),
            why(r[1])
        );
        check('…and a queued bulk read', rejectedWith(r[2], /not connected/), why(r[2]));
        check(
            'a send made while closing is refused',
            rejectedWith(r[3], /not connected/),
            why(r[3])
        );
        check('…and a bulk read', rejectedWith(r[4], /not connected/), why(r[4]));
        check('nothing is queued or in flight', idle(link), JSON.stringify(link.pending));
        check(
            'close() is still waiting for the reader',
            (await settled(closing, 20)).pending === true
        );
        hold.open();
        await closing;
        await sleep(20);
        check(
            'no byte was written after close() began',
            port.writes.length === 1,
            port.writes.length
        );
        check(
            'closed, and the port with it',
            link.connected === false && port.isOpen === false && port.closeCalls === 1
        );
    });

    for (const how of ['close()', 'BreakError', 'NetworkError', 'disconnect event']) {
        for (const release of ['late', 'never']) {
            const label = how + ', the old write completes ' + release;
            await section('A3. queued before the connection ended (' + label + ')', async () => {
                // A bulk read whose WRITE hangs in the USB stack, with commands queued
                // behind it in both lanes. The connection ends and the same port is opened
                // again. None of the queued commands may run then.
                const { link, port, ser } = setup();
                await link.connect();
                port.stallWrite = true;
                const old = [
                    link.sendBulkRead(FILE(1), { timeoutMs: 5000 }),
                    link.send(Wire.encodeAllOn()),
                    link.send(STOP()),
                    link.send(Wire.encodeAllOff(), { background: true }),
                    link.sendBulkRead(FILE(2), { background: true })
                ];
                await sleep();
                check(
                    'one request on the wire, four queued',
                    link.pending.inFlight &&
                        link.pending.foreground === 2 &&
                        link.pending.background === 2 &&
                        port.writes.length === 1,
                    JSON.stringify(link.pending)
                );
                if (how === 'close()') link.close();
                else if (how === 'disconnect event') ser.dispatch('disconnect', { target: port });
                else port.failRead(how, how + ' on the line');
                const r = await Promise.all(old.map((p) => settled(p, 100)));
                check(
                    'all five are rejected at once',
                    r.every((x) => x.ok === false),
                    r.map(why).join(' | ')
                );
                check(
                    'the queued ones say why',
                    r.slice(1).every((x) => rejectedWith(x, /not connected/)),
                    r.slice(1).map(why).join(' | ')
                );
                check('nothing is queued or in flight', idle(link), JSON.stringify(link.pending));
                const again = await settled(link.connect(), 500); // the Connect button
                check(
                    'the same port is opened again',
                    again.ok === true && link.connected,
                    why(again)
                );
                const release0 = port.releaseWrite;
                if (release === 'late' && release0) release0(); // only now does the old write end
                await sleep(30);
                check(
                    'nothing that was queued before is written on the new connection',
                    port.writes.length === 1,
                    port.writes.length + ' write(s)'
                );
                const q = link.send(INFO(), { timeoutMs: 500 });
                await sleep();
                check(
                    'its first bytes are the first request made on it',
                    port.writes.length === 2 && lastOp(port) === 0xc2,
                    port.writes.length + ' write(s)'
                );
                port.push(OK(0xc2));
                const rq = await settled(q, 300);
                check('…and that request is answered', rq.ok === true, why(rq));
                await link.close();
            });
        }
    }

    await section('A4. a request of an earlier connection never reaches the writer', async () => {
        const { link, port } = setup();
        await link.connect();
        const gen0 = link._gen;
        await link.close();
        check('the generation moves on at close()', link._gen === gen0 + 1, link._gen);
        await link.connect();
        const one = await settled(link._sendOne(Wire.encodeAllOn(), {}, gen0), 50);
        check(
            'a send of the earlier generation is refused',
            rejectedWith(one, /not connected/),
            why(one)
        );
        const bulk = await settled(link._sendOneBulkRead(FILE(1), {}, gen0), 50);
        check('…a bulk read too', rejectedWith(bulk, /not connected/), why(bulk));
        check('…and nothing was written for them', port.writes.length === 0, port.writes.length);
        const gen1 = link._gen;
        port.failRead('BreakError', 'Break received');
        await sleep();
        check('the generation moves on at a lost connection', link._gen === gen1 + 1, link._gen);
        await link.close();
    });

    await section('A5. ARENA_NOT_SENT: a request the link never wrote', async () => {
        const code = (r) => (r.ok === false && r.error ? r.error.code : 'no error');
        const NOT_SENT = 'ARENA_NOT_SENT';
        // Refused at once: never opened, and closed.
        const { link, port } = setup();
        const never = await settled(link.send(STOP()), 50);
        const neverBulk = await settled(link.sendBulkRead(FILE(1)), 50);
        check(
            'refused on a link that was never opened: the code, the message as before',
            code(never) === NOT_SENT &&
                never.error.message === 'ArenaLink.send: not connected' &&
                code(neverBulk) === NOT_SENT &&
                neverBulk.error.message === 'ArenaLink.sendBulkRead: not connected',
            why(never) + ' / ' + why(neverBulk)
        );
        // Queued when the connection ended: by close(), and by a lost port.
        for (const how of ['close()', 'a read error']) {
            await link.connect();
            const before = port.writes.length;
            const inflight = link.send(INFO(), { timeoutMs: 1000 });
            const queued = link.send(STOP());
            const queuedBg = link.sendBulkRead(FILE(1), { background: true });
            await sleep();
            if (how === 'close()') await link.close();
            else port.failRead('BreakError', 'Break received');
            const r = await Promise.all([inflight, queued, queuedBg].map((p) => settled(p, 200)));
            check(
                how + ': the queued requests carry the code',
                code(r[1]) === NOT_SENT &&
                    code(r[2]) === NOT_SENT &&
                    /^ArenaLink: not connected \(/.test(r[1].error.message),
                why(r[1]) + ' / ' + why(r[2])
            );
            check(
                how + ': the request in flight was written, so it does NOT',
                r[0].ok === false && code(r[0]) !== NOT_SENT && port.writes.length === before + 1,
                why(r[0]) + ' / code ' + code(r[0])
            );
            await link.close();
            await sleep(20);
        }
        // A request of an earlier connection that reaches the sender.
        await link.connect();
        const stale = await settled(link._sendOne(STOP(), {}, link._gen - 1), 50);
        const staleBulk = await settled(link._sendOneBulkRead(FILE(1), {}, link._gen - 1), 50);
        check(
            'a request of an earlier connection: the code',
            code(stale) === NOT_SENT && code(staleBulk) === NOT_SENT,
            code(stale) + ' / ' + code(staleBulk)
        );
        // The write itself fails: nothing reached the device.
        const before = port.writes.length;
        port.writeError = namedError('NetworkError', 'The device has been lost.');
        const failed = await settled(link.send(STOP()), 100);
        check(
            'a write that fails: the code, the message and the name of the write error',
            code(failed) === NOT_SENT &&
                failed.error.message === 'The device has been lost.' &&
                failed.error.name === 'NetworkError' &&
                port.writes.length === before,
            why(failed) + ' / code ' + code(failed)
        );
        port.writeError = namedError('NetworkError', 'The device has been lost.');
        const failedBulk = await settled(link.sendBulkRead(FILE(1)), 100);
        check(
            '…a bulk read whose write fails too',
            code(failedBulk) === NOT_SENT && port.writes.length === before,
            why(failedBulk) + ' / code ' + code(failedBulk)
        );
        // Written, then no reply: sent. (A reset whose acknowledgement is lost.)
        const lost = await settled(link.send(STOP(), { timeoutMs: 20 }), 200);
        check(
            'a request that was written and timed out does NOT carry the code',
            rejectedWith(lost, /response timeout/) &&
                code(lost) === undefined &&
                port.writes.length === before + 1,
            why(lost) + ' / code ' + code(lost)
        );
        await link.close();
    });

    // ───────────────────────── B. one teardown, with a limit ─────────────────────────

    for (const how of ['connect', 'reconnect']) {
        await section(
            'B1. a new connection waits for the close in progress: ' + how + '()',
            async () => {
                // close() cancels the reader first, which takes time, and only then clears
                // the reader, the writer and the port. A connection opened meanwhile must not
                // be wiped by that teardown ("connected", with no writer and no port).
                const { link, port, ser } = setup();
                await link.connect();
                const hold = gate();
                port.reader.cancelGate = hold.promise;
                const port2 = new FakePort(); // the controller after its reset: a new port object
                ser.pick = port2;
                ser.granted = [port2];
                const c1 = link.close();
                const c2 = link.close();
                check('a second close() returns the teardown in progress', c1 === c2);
                const again =
                    how === 'reconnect'
                        ? link.reconnect({ timeoutMs: 500, pollMs: 5 })
                        : link.connect();
                await sleep(20);
                check(
                    'the new connection waits for the old teardown',
                    link.connected === false && port2.isOpen === false
                );
                hold.open();
                const p = await settled(again, 500);
                await c1;
                check(
                    'connected on the new port',
                    p.ok === true && p.value === port2 && link.connected && link.port === port2,
                    why(p)
                );
                check(
                    'the old port was closed, once',
                    port.isOpen === false && port.closeCalls === 1
                );
                const q = link.send(INFO(), { timeoutMs: 500 });
                await sleep();
                check(
                    'a request is written to the NEW port',
                    port2.writes.length === 1 && port.writes.length === 0
                );
                port2.push(OK(0xc2));
                const rq = await settled(q, 300);
                check('…and its reply is read', rq.ok === true, why(rq));
                await link.close();
                check(
                    'closed, and the new port with it',
                    link.connected === false && port2.isOpen === false && link.port === null
                );
            }
        );
    }

    for (const stuck of ['port.close()', 'reader.cancel()']) {
        for (const how of ['close()', 'a read error']) {
            const label = stuck + ' never settles, ' + how;
            await section('B2. a teardown that never finishes is given up: ' + label, async () => {
                const { link, port, ser, events } = setup({ closeTimeoutMs: 40 });
                await link.connect();
                const oldReader = port.reader;
                if (stuck === 'port.close()') port.closeGate = new Promise(() => {});
                else oldReader.cancelGate = new Promise(() => {});
                const t0 = Date.now();
                if (how === 'close()') {
                    await link.close();
                    const took = Date.now() - t0;
                    check('close() returns at its limit', took >= 35 && took < 500, took + ' ms');
                    check('closed, no port kept', link.connected === false && link.port === null);
                } else {
                    port.failRead('BreakError', 'Break received');
                    await sleep();
                    check(
                        'disconnected at once',
                        link.connected === false && events.disconnects === 1
                    );
                }
                // The chooser hands out the same port: refused, and that settles.
                const again = await settled(link.connect(), 1000);
                const took = Date.now() - t0;
                check(
                    'that port is not opened again',
                    rejectedWith(again, /has not closed yet/) && port.openCalls === 1,
                    why(again)
                );
                check('…and the refusal comes at the limit, not later', took < 500, took + ' ms');
                check(
                    'the trace says that the port was given up',
                    events.log.some((m) => /did not close within 40 ms/.test(m)),
                    events.log.join(' | ')
                );
                // reconnect() does not pick the stuck port either (it has the same USB
                // identity as the new one: with it there would be two matches).
                const port2 = new FakePort();
                ser.granted = [port, port2];
                const p = await settled(link.reconnect({ timeoutMs: 500, pollMs: 5 }), 1000);
                check(
                    'a later connection opens another port',
                    p.ok === true && p.value === port2 && link.connected && link.port === port2,
                    why(p)
                );
                // The old reader may still be parked on a read: its bytes and its error are
                // not the new connection's.
                const errors = events.errors.length;
                const disconnects = events.disconnects;
                const q = link.send(INFO(), { timeoutMs: 500 });
                await sleep();
                oldReader.push(OK(0xc6));
                oldReader.fail(new Error('old port died'));
                await sleep();
                port2.push(OK(0xc2));
                const rq = await settled(q, 300);
                check('the new connection is answered by its own port', rq.ok === true, why(rq));
                check(
                    'the old port cannot fail the new connection',
                    link.connected === true &&
                        events.errors.length === errors &&
                        events.disconnects === disconnects
                );
                check(
                    'nothing was written to the old port',
                    port.writes.length === 0 && port2.writes.length === 1
                );
                check(
                    'the stuck port was never closed twice',
                    port.closeCalls === (stuck === 'port.close()' ? 1 : 0) && port.maxClosing <= 1,
                    port.closeCalls + ' close call(s)'
                );
                await link.close();
            });
        }
    }

    for (const how of ['close()', 'BreakError', 'NetworkError']) {
        await section('B3. a reader cancel that settles after the limit: ' + how, async () => {
            // The teardown gives the port up at its limit. When the cancel settles later,
            // THAT teardown still unlocks and closes the port it was given, exactly once;
            // a close() in between does not close the port beside it.
            const { link, port, events } = setup({ closeTimeoutMs: 40 });
            await link.connect();
            const reader = port.reader;
            const hold = gate();
            reader.cancelGate = hold.promise;
            if (how !== 'close()') port.failRead(how, how + ' on the line');
            await link.close(); // after a lost connection: the page's own disconnect
            check(
                'given up at the limit: the port is still open',
                link.connected === false && port.isOpen === true && port.closeCalls === 0,
                port.closeCalls + ' close call(s)'
            );
            check(
                'the trace says that the port was given up, once',
                events.log.filter((m) => /did not close within 40 ms/.test(m)).length === 1,
                events.log.join(' | ')
            );
            const early = await settled(link.connect(), 300);
            check(
                'Connect is refused meanwhile',
                rejectedWith(early, /has not closed yet/),
                why(early)
            );
            await link.close();
            check(
                'a second close() meanwhile does not close the port',
                port.closeCalls === 0 && port.isOpen === true,
                port.closeCalls + ' close call(s)'
            );
            hold.open(); // the cancel settles, long after the limit
            await sleep(20);
            check('the reader lock was released', reader.locked === false);
            check(
                'the first teardown closed the port it was given, exactly once',
                port.isOpen === false && port.closeCalls === 1 && port.maxClosing === 1,
                port.closeCalls + ' close call(s), isOpen=' + port.isOpen
            );
            await link.close();
            check(
                'a later close() does not close it again',
                port.closeCalls === 1,
                port.closeCalls
            );
            const again = await settled(link.connect(), 300);
            check(
                'Connect on the same port works now',
                again.ok === true && link.connected && port.openCalls === 2,
                why(again)
            );
            const q = link.send(INFO(), { timeoutMs: 500 });
            await sleep();
            port.push(OK(0xc2));
            const rq = await settled(q, 300);
            check('…and a request is answered', rq.ok === true, why(rq));
            await link.close();
            check('its own close is one more', port.closeCalls === 2 && port.isOpen === false);
        });
    }

    await section('B4. close() during the teardown of a lost connection', async () => {
        const { link, port, events } = setup();
        await link.connect();
        const reader = port.reader;
        const hold = gate();
        reader.cancelGate = hold.promise;
        const inflight = link.send(INFO(), { timeoutMs: 1000 });
        await sleep();
        port.failRead('NetworkError', 'The device has been lost.');
        const ri = await settled(inflight, 100);
        check(
            'the request in flight is rejected',
            rejectedWith(ri, /device has been lost/),
            why(ri)
        );
        const closing = link.close();
        check(
            'close() waits for the teardown of the lost connection',
            (await settled(closing, 20)).pending === true && port.closeCalls === 0
        );
        hold.open();
        await closing;
        check(
            'the port was unlocked and closed, once, by one teardown',
            reader.locked === false &&
                port.isOpen === false &&
                port.closeCalls === 1 &&
                port.maxClosing === 1,
            port.closeCalls + ' close call(s)'
        );
        check('the link has forgotten the port', link.port === null);
        check('one disconnect reported', events.disconnects === 1, events.disconnects);
        const refused = await settled(link.send(INFO()), 50);
        check('a send afterwards is refused', rejectedWith(refused, /not connected/), why(refused));
    });

    await section(
        'B5. a reader whose cancel rejects is still unlocked, the port closed',
        async () => {
            // Web Serial: close() rejects while a stream is locked. The lock must be released
            // whatever cancel() does.
            const { link, port } = setup();
            await link.connect();
            const reader = port.reader;
            reader.cancelError = namedError('NetworkError', 'The device has been lost.');
            await link.close();
            check('the reader lock was released', reader.locked === false);
            check('the port was closed', port.isOpen === false && port.closeCalls === 1);
            const again = await settled(link.connect(), 300);
            check('Connect works again', again.ok === true && link.connected === true, why(again));
            await link.close();
        }
    );

    for (const what of ['bytes', 'a read error', 'the end of its stream']) {
        await section('B6. the reader of a connection that was given up: ' + what, async () => {
            // The cancel never settles, so the old read loop is still parked on its read
            // when the next connection (another port) is in use.
            const { link, port, ser, events } = setup({ closeTimeoutMs: 40 });
            await link.connect();
            const oldReader = port.reader;
            oldReader.cancelGate = new Promise(() => {});
            await link.close();
            const port2 = new FakePort();
            ser.pick = port2;
            const again = await settled(link.connect(), 300);
            check(
                'connected on another port',
                again.ok === true && link.port === port2,
                why(again)
            );
            const q = link.send(INFO(), { timeoutMs: 500 });
            await sleep();
            if (what === 'bytes') oldReader.push(OK(0xc6));
            else if (what === 'a read error')
                oldReader.fail(namedError('NetworkError', 'old port died'));
            else oldReader.end();
            await sleep(20);
            check(
                'the new connection is still up, nothing reported',
                link.connected === true && events.errors.length === 0 && events.disconnects === 0,
                events.errors.length + ' error(s), ' + events.disconnects + ' disconnect(s)'
            );
            check('its request is still in flight', (await settled(q, 10)).pending === true);
            port2.push(OK(0xc2));
            const rq = await settled(q, 300);
            check('…and is answered by its own port', rq.ok === true, why(rq));
            check('the new port is still open', port2.isOpen === true && port2.closeCalls === 0);
            await link.close();
        });
    }

    for (const which of ['the port used before', 'a re-enumerated port']) {
        for (const later of [
            'never settles',
            'settles later',
            'never settles, but another port appears'
        ]) {
            const label = which + ', its close ' + later;
            await section('B7. reconnect(): a close that times out (' + label + ')', async () => {
                // The device came back, but the OS still holds a port open and its close
                // does not settle within the limit. reconnect() polls: it must not close
                // that port again on every round (the closes would pile up, in parallel).
                const { link, port, ser, events } = setup({ closeTimeoutMs: 40 });
                await link.connect();
                ser.dispatch('disconnect', { target: port });
                await sleep(20);
                check(
                    'lost, and the port closed by the teardown',
                    !link.connected && port.closeCalls === 1
                );
                const hold = gate();
                let bad = port;
                if (which === 'a re-enumerated port') {
                    port.dead = true;
                    bad = new FakePort();
                    ser.granted = [bad];
                }
                bad.isOpen = true; // still open, as the OS sees it
                bad.closeGate = hold.promise;
                const before = bad.closeCalls;
                const pending = settled(link.reconnect({ timeoutMs: 300, pollMs: 5 }), 2000);
                await sleep(120); // the limit (40 ms) and many poll rounds
                check(
                    'the port was closed once, and not again while that close is pending',
                    bad.closeCalls === before + 1 && bad.maxClosing === 1,
                    bad.closeCalls - before + ' close call(s), ' + bad.maxClosing + ' at a time'
                );
                check(
                    'the trace says once that it was given up',
                    events.log.filter((m) => /did not close within 40 ms/.test(m)).length === 1
                );
                check(
                    '…and it was not opened',
                    bad.openCalls === (bad === port ? 1 : 0),
                    bad.openCalls
                );
                if (later === 'never settles') {
                    const r = await pending;
                    check(
                        'reconnect() rejects at its own limit',
                        rejectedWith(r, /no granted port came back/) && !link.connected,
                        why(r)
                    );
                    check(
                        'still one close, never two at a time',
                        bad.closeCalls === before + 1 && bad.maxClosing === 1,
                        bad.closeCalls - before + ' close call(s)'
                    );
                } else if (later === 'settles later') {
                    hold.open(); // the close settles: the port is closed now
                    const r = await pending;
                    check(
                        'reconnect() opens that port once its close has settled',
                        r.ok === true && r.value === bad && link.connected && link.port === bad,
                        why(r)
                    );
                    check(
                        '…without a second close',
                        bad.closeCalls === before + 1,
                        bad.closeCalls - before + ' close call(s)'
                    );
                    await link.close();
                } else {
                    const good = new FakePort();
                    ser.granted = ser.granted.concat([good]);
                    const r = await pending;
                    check(
                        'reconnect() opens the other port',
                        r.ok === true && r.value === good && link.connected && link.port === good,
                        why(r)
                    );
                    check(
                        'the stuck port: still one close',
                        bad.closeCalls === before + 1 && bad.maxClosing === 1,
                        bad.closeCalls - before + ' close call(s)'
                    );
                    await link.close();
                    check(
                        'close() closes the port in use, not the stuck one',
                        !good.isOpen && bad.closeCalls === before + 1
                    );
                }
            });
        }
    }

    await section('B8. a connect while connected does not replace the port in use', async () => {
        const { link, port, ser } = setup();
        await link.connect();
        const other = new FakePort();
        ser.pick = other;
        ser.granted = [other];
        const again = await settled(link.connect(), 300);
        check(
            'connect() resolves with the port in use, without the chooser',
            again.ok === true && again.value === port && ser.chooserCalls === 1,
            why(again) + ', ' + ser.chooserCalls + ' chooser call(s)'
        );
        const chosen = await settled(link.requestPort(), 300);
        check(
            'requestPort() is refused before the chooser',
            rejectedWith(chosen, /close it first/) && ser.chooserCalls === 1,
            why(chosen)
        );
        const re = await settled(link.reconnect({ timeoutMs: 100, pollMs: 5 }), 300);
        check(
            'reconnect() resolves with the port in use',
            re.ok === true && re.value === port,
            why(re)
        );
        await link.open();
        check(
            'the link still has its port, and only that one was opened',
            link.port === port && link.connected && port.openCalls === 1 && other.openCalls === 0
        );
        const q = link.send(INFO(), { timeoutMs: 500 });
        await sleep();
        check(
            'a request goes to the port in use',
            port.writes.length === 1 && other.writes.length === 0
        );
        port.push(OK(0xc2));
        check('…and is answered', (await settled(q, 300)).ok === true);
        await link.close();
        check(
            'close() closes the port that was open',
            port.isOpen === false && port.closeCalls === 1 && other.closeCalls === 0,
            'isOpen=' + port.isOpen + ', ' + port.closeCalls + ' close call(s)'
        );
        // A teardown closes the port the link opened even if `_port` is something else.
        await link.connect(); // the chooser now gives `other`
        check(
            'the next connect() uses the chooser again',
            link.port === other && ser.chooserCalls === 2
        );
        link._port = port;
        await link.close();
        check(
            'the port that was open is the one closed',
            other.isOpen === false && other.closeCalls === 1
        );
    });

    for (const second of ['connect', 'reconnect', 'open', 'requestPort']) {
        await section('B8. ' + second + '() while a port is being opened', async () => {
            const { link, port, ser } = setup();
            const hold = gate();
            port.openGate = hold.promise;
            const first = link.connect();
            await sleep();
            check(
                'the first connect() is opening its port',
                port.openCalls === 1 && !link.connected
            );
            const other = new FakePort();
            ser.pick = other;
            ser.granted = [other];
            const p2 =
                second === 'connect'
                    ? link.connect()
                    : second === 'reconnect'
                      ? link.reconnect({ timeoutMs: 100, pollMs: 5 })
                      : second === 'open'
                        ? link.open()
                        : link.requestPort();
            // requestPort() is refused at once: its rejection is expected, and taken here.
            const refused = second === 'requestPort' ? settled(p2, 100) : null;
            await sleep(20);
            check(
                'no second chooser, no second port opened or closed',
                ser.chooserCalls === 1 &&
                    other.openCalls === 0 &&
                    other.closeCalls === 0 &&
                    port.closeCalls === 0,
                ser.chooserCalls + ' chooser call(s)'
            );
            check("the port being opened is still the link's port", link.port === port);
            if (second === 'requestPort') {
                const r = await refused;
                check('requestPort() is refused', rejectedWith(r, /close it first/), why(r));
            } else {
                check(
                    'the second call waits for the open in progress',
                    (await settled(p2, 20)).pending === true
                );
            }
            hold.open();
            const r1 = await settled(first, 300);
            check(
                'the first connect() resolves with its port',
                r1.ok === true && r1.value === port,
                why(r1)
            );
            if (second !== 'requestPort') {
                const r2 = await settled(p2, 300);
                check(
                    'the second call resolved with it too',
                    r2.ok === true && (second === 'open' || r2.value === port),
                    why(r2)
                );
            }
            check(
                'one connection, on the first port',
                link.connected &&
                    link.port === port &&
                    port.openCalls === 1 &&
                    other.openCalls === 0
            );
            await link.close();
            check('closed, once', port.isOpen === false && port.closeCalls === 1);
        });
    }

    // An open that fails half way (the port opened, a stream lock could not be taken) is
    // rolled back completely: no lock is left, the port is closed, and Connect works again.
    for (const which of ['reader', 'writer']) {
        await section(
            'B9. the ' + which + ' lock cannot be taken: the open is rolled back',
            async () => {
                const { link, port } = setup();
                const boom = new TypeError('The stream is locked (test).');
                if (which === 'reader') port.getReaderError = boom;
                else port.getWriterError = boom;
                const r = await settled(link.connect(), 500);
                check(
                    'connect() rejects with that error',
                    r.ok === false && r.error === boom,
                    why(r)
                );
                check(
                    'no lock is left on the port',
                    port.writerLocked === false && port.reader.locked === false,
                    'writer locked: ' + port.writerLocked + ', reader locked: ' + port.reader.locked
                );
                check(
                    'the port was closed, once',
                    port.isOpen === false && port.closeCalls === 1 && port.openCalls === 1,
                    'isOpen=' + port.isOpen + ', ' + port.closeCalls + ' close call(s)'
                );
                check(
                    'the link is not connected and holds no writer or reader',
                    link.connected === false && link._writer === null && link._reader === null
                );
                const again = await settled(link.connect(), 500);
                check('Connect works afterwards', again.ok === true && link.connected, why(again));
                const q = link.send(INFO(), { timeoutMs: 500 });
                await sleep();
                port.push(OK(0xc2));
                check('…and a request is answered', (await settled(q, 300)).ok === true);
                await link.close();
                check(
                    'closed again, nothing locked',
                    port.isOpen === false && port.writerLocked === false && port.closeCalls === 2
                );
            }
        );
    }

    await section('B8. close() while a port is being opened', async () => {
        const { link, port } = setup();
        const hold = gate();
        port.openGate = hold.promise;
        const first = settled(link.connect(), 2000);
        await sleep();
        await link.close();
        check(
            'close() returns; nothing is connected',
            link.connected === false && link.port === null
        );
        hold.open(); // the port opens after all
        const r = await first;
        check('connect() rejects', rejectedWith(r, /closed while the port was opening/), why(r));
        check(
            'the port that opened late was closed again',
            port.isOpen === false && port.closeCalls === 1 && link.connected === false,
            'isOpen=' + port.isOpen + ', ' + port.closeCalls + ' close call(s)'
        );
        const again = await settled(link.connect(), 300);
        check('Connect works afterwards', again.ok === true && link.connected, why(again));
        await link.close();
    });

    // A chooser the test resolves by hand.
    const heldChooser = (ser) => {
        const hold = gate();
        ser.requestPort = async () => {
            ser.chooserCalls++;
            await hold.promise;
            return ser.pick;
        };
        return hold;
    };

    await section('B10. close() while connect() waits for the port chooser', async () => {
        const { link, port, ser } = setup();
        const hold = heldChooser(ser);
        const first = settled(link.connect(), 2000);
        await sleep();
        await link.close();
        hold.open(); // the user picks the port after all
        const r = await first;
        check(
            'connect() rejects',
            rejectedWith(r, /closed while the port was being chosen/),
            why(r)
        );
        await sleep(20);
        check(
            'the port was not opened and is not selected',
            port.openCalls === 0 && link.port === null && link.connected === false,
            port.openCalls + ' open call(s), port ' + (link.port ? 'selected' : 'null')
        );
        const again = settled(link.connect(), 300);
        await sleep();
        hold.open();
        const a = await again;
        check('Connect works afterwards', a.ok === true && link.connected, why(a));
        await link.close();
    });

    await section(
        'B10. close() while a standalone requestPort() waits for the chooser',
        async () => {
            const { link, port, ser } = setup();
            const hold = heldChooser(ser);
            const choosing = settled(link.requestPort(), 2000);
            await sleep();
            await link.close();
            hold.open();
            const r = await choosing;
            check(
                'requestPort() rejects',
                rejectedWith(r, /closed while the port was being chosen/),
                why(r)
            );
            const o = await settled(link.open(), 300);
            check(
                'no port is selected: open() has nothing to open',
                rejectedWith(o, /No port selected/) && port.openCalls === 0 && link.port === null,
                why(o)
            );
        }
    );

    await section(
        'B10. a standalone requestPort() that resolves after another call connected',
        async () => {
            const { link, port, ser } = setup();
            await link.connect(); // the link knows the port's USB identity from here on
            await link.close();
            const other = new FakePort();
            const hold = heldChooser(ser);
            ser.pick = other;
            const choosing = settled(link.requestPort(), 2000); // the chooser stays up
            await sleep();
            const re = await settled(link.reconnect({ timeoutMs: 300, pollMs: 10 }), 600);
            check('reconnect() connects meanwhile', re.ok === true && link.port === port, why(re));
            hold.open(); // …and now the chooser returns another port
            const r = await choosing;
            check(
                'requestPort() rejects: a port is open',
                rejectedWith(r, /a port is open or being opened/),
                why(r)
            );
            check(
                'the port in use is still the selected one, and it is connected',
                link.port === port && link.connected === true && other.openCalls === 0
            );
            const q = link.send(INFO(), { timeoutMs: 500 });
            await sleep();
            port.push(OK(0xc2));
            check('a request is answered on it', (await settled(q, 300)).ok === true);
            const closes = port.closeCalls;
            await link.close();
            check(
                'close() closes the port in use, once',
                port.isOpen === false && port.closeCalls === closes + 1 && other.closeCalls === 0,
                port.closeCalls - closes + ' close call(s)'
            );
        }
    );

    await section('B10. close() while reconnect() looks for its port', async () => {
        const { link, port, ser } = setup();
        await link.connect();
        await link.close();
        const opens = port.openCalls;
        ser.granted = []; // the device has not come back yet
        let rounds = 0;
        ser.getPorts = async () => {
            rounds++;
            return ser.granted;
        };
        const re = settled(link.reconnect({ timeoutMs: 2000, pollMs: 20 }), 3000);
        await sleep(50);
        await link.close();
        const roundsAtClose = rounds;
        ser.granted = [port]; // …and comes back after the close()
        const r = await settled(re, 300);
        check(
            'reconnect() rejects soon, long before its own time limit',
            !r.pending && rejectedWith(r.value, /closed while the port was being looked for/),
            r.pending ? 'still pending' : why(r.value)
        );
        await sleep(80); // several poll rounds
        check(
            'the port that came back was not opened; nothing is selected or connected',
            port.openCalls === opens && link.port === null && link.connected === false,
            port.openCalls - opens + ' open call(s)'
        );
        check(
            'the granted ports were looked at before the close(), and not once after it',
            roundsAtClose >= 2 && rounds === roundsAtClose,
            roundsAtClose + ' round(s) before, ' + (rounds - roundsAtClose) + ' after'
        );
        const again = await settled(link.connect(), 300);
        check('Connect works afterwards', again.ok === true && link.connected, why(again));
        await link.close();
    });

    await section('B10. close() while reconnect() reads the granted ports', async () => {
        const { link, port, ser } = setup();
        await link.connect();
        await link.close();
        const opens = port.openCalls;
        const hold = gate();
        ser.getPorts = async () => {
            await hold.promise;
            return [port];
        };
        const re = settled(link.reconnect({ timeoutMs: 2000, pollMs: 20 }), 3000);
        await sleep();
        await link.close();
        const closes = port.closeCalls;
        hold.open();
        const r = await settled(re, 300);
        check(
            'reconnect() rejects',
            !r.pending && rejectedWith(r.value, /closed while the port was being looked for/),
            r.pending ? 'still pending' : why(r.value)
        );
        await sleep(20);
        check(
            'the port was not opened',
            port.openCalls === opens && link.port === null && link.connected === false
        );
        check(
            'the port was not touched at all (no close of a candidate after the close())',
            port.closeCalls === closes,
            port.closeCalls - closes + ' close call(s)'
        );
    });

    await section('B10. close() while reconnect() opens its port: no second try', async () => {
        const { link, port } = setup();
        await link.connect();
        await link.close();
        const opens = port.openCalls;
        const hold = gate();
        port.openGate = hold.promise;
        const re = settled(link.reconnect({ timeoutMs: 2000, pollMs: 20 }), 3000);
        await sleep(20);
        check('the open is in progress', port.openCalls === opens + 1, port.openCalls - opens);
        await link.close();
        port.openGate = null;
        hold.open(); // the port opens after all
        const r = await settled(re, 300);
        check(
            'reconnect() rejects',
            !r.pending && rejectedWith(r.value, /closed while/),
            r.pending ? 'still pending' : why(r.value)
        );
        await sleep(80); // several poll rounds
        check(
            'the port that opened late was closed again, and it is not tried a second time',
            port.isOpen === false &&
                port.openCalls === opens + 1 &&
                link.connected === false &&
                link.port === null,
            'isOpen=' + port.isOpen + ', ' + (port.openCalls - opens) + ' open call(s)'
        );
    });

    await section('B10. close() while reconnect() waits for a teardown', async () => {
        // reconnect() is called while the old connection is still being closed, and
        // close() is called again before that has finished: the search never starts.
        const { link, port, ser } = setup();
        await link.connect();
        const hold = gate();
        port.reader.cancelGate = hold.promise;
        let rounds = 0;
        ser.getPorts = async () => {
            rounds++;
            return ser.granted;
        };
        const c1 = link.close();
        const re = settled(link.reconnect({ timeoutMs: 2000, pollMs: 20 }), 3000);
        await sleep();
        link.close(); // the teardown in progress; the caller gives up on the reconnect
        hold.open();
        await c1;
        const r = await settled(re, 300);
        await sleep(60);
        check(
            'reconnect() rejects',
            !r.pending && rejectedWith(r.value, /closed while the port was being looked for/),
            r.pending ? 'still pending' : why(r.value)
        );
        check(
            'the granted ports were never looked at, and nothing was opened',
            rounds === 0 && port.openCalls === 1 && link.connected === false && link.port === null,
            rounds + ' round(s), ' + port.openCalls + ' open call(s)'
        );
    });

    await section('B10. close() while reconnect() closes a candidate port', async () => {
        // The port of the lost device is still open for the OS, so reconnect() closes it
        // before it opens it, and that close takes time. close() meanwhile: no open.
        const { link, port } = setup();
        await link.connect();
        port.failRead('BreakError', 'Break received');
        await sleep(20);
        const opens = port.openCalls;
        const hold = gate();
        port.isOpen = true; // (as the OS sees it)
        port.closeGate = hold.promise;
        const re = settled(link.reconnect({ timeoutMs: 2000, pollMs: 20 }), 3000);
        await sleep(20);
        check('the candidate is being closed', port.closing === 1, port.closing);
        await link.close();
        port.closeGate = null;
        hold.open();
        const r = await settled(re, 300);
        await sleep(60);
        check(
            'reconnect() rejects',
            !r.pending && rejectedWith(r.value, /closed while the port was being looked for/),
            r.pending ? 'still pending' : why(r.value)
        );
        check(
            'the port was not opened; nothing is selected or connected',
            port.openCalls === opens && link.connected === false && link.port === null,
            port.openCalls - opens + ' open call(s), connected=' + link.connected
        );
    });

    await section(
        'B10. close() while reconnect() opens its port, past its time limit',
        async () => {
            // The search time is over when the open fails because of the close(): the answer
            // is still "closed", not "no granted port came back", and no port stays selected.
            const { link, port } = setup();
            await link.connect();
            port.failRead('BreakError', 'Break received'); // lost: the link keeps the port object
            await sleep(20);
            const opens = port.openCalls;
            const hold = gate();
            port.openGate = hold.promise;
            const re = settled(link.reconnect({ timeoutMs: 30, pollMs: 5 }), 3000);
            await sleep(60);
            check('the open is in progress', port.openCalls === opens + 1, port.openCalls - opens);
            await link.close();
            port.openGate = null;
            hold.open();
            const r = await settled(re, 300);
            check(
                'reconnect() rejects with the close, not with "no granted port came back"',
                !r.pending &&
                    rejectedWith(r.value, /^ArenaLink\.open: closed while the port was opening$/),
                r.pending ? 'still pending' : why(r.value)
            );
            await sleep(20);
            check(
                'the port is closed again and is not selected',
                port.isOpen === false && link.port === null && link.connected === false,
                'isOpen=' + port.isOpen + ', port ' + (link.port ? 'selected' : 'null')
            );
        }
    );

    for (const how of ['connect', 'reconnect']) {
        await section(
            'B10. close() in the same turn as the port opens: ' + how + '()',
            async () => {
                // The port's open settles in the turn in which close() is called: the
                // teardown has not forgotten the port yet when the open goes on.
                const { link, port } = setup();
                if (how === 'reconnect') {
                    await link.connect();
                    await link.close();
                }
                const opens = port.openCalls;
                const hold = gate();
                port.openGate = hold.promise;
                const opening = settled(
                    how === 'reconnect'
                        ? link.reconnect({ timeoutMs: 2000, pollMs: 20 })
                        : link.connect(),
                    3000
                );
                await sleep(20);
                check(
                    'the open is in progress',
                    port.openCalls === opens + 1,
                    port.openCalls - opens
                );
                port.openGate = null;
                hold.open(); // the port opens …
                const closing = link.close(); // … and close() is called, in the same turn
                const r = await settled(opening, 300);
                await closing;
                await sleep(80);
                check(
                    how + '() rejects',
                    !r.pending && rejectedWith(r.value, /closed while the port was opening/),
                    r.pending ? 'still pending' : why(r.value)
                );
                check(
                    'the port is closed again, with no lock left; the link is not connected',
                    port.isOpen === false &&
                        port.writerLocked === false &&
                        port.openCalls === opens + 1 &&
                        link.connected === false &&
                        link.port === null,
                    'isOpen=' + port.isOpen + ', connected=' + link.connected
                );
                const again = await settled(link.connect(), 300);
                check('Connect works afterwards', again.ok === true && link.connected, why(again));
                await link.close();
            }
        );
    }

    await section(
        'B10. open() behind the teardown of a lost connection, then close()',
        async () => {
            const { link, port } = setup();
            await link.connect();
            const hold = gate();
            port.closeGate = hold.promise; // the port of the lost connection closes slowly
            port.failRead('BreakError', 'Break received');
            await sleep();
            const opens = port.openCalls;
            const o = settled(link.open(), 3000); // waits for that teardown
            await sleep();
            const closing = link.close(); // …and the caller gives up meanwhile
            port.closeGate = null;
            hold.open();
            const r = await settled(o, 500);
            await closing;
            check(
                'open() rejects: closed',
                !r.pending && rejectedWith(r.value, /closed while the port was about to be opened/),
                r.pending ? 'still pending' : why(r.value)
            );
            check(
                'the port was not opened again',
                port.openCalls === opens && port.isOpen === false && link.connected === false,
                port.openCalls - opens + ' open call(s)'
            );
        }
    );

    // ───────────────────────── C. read errors ─────────────────────────

    const KINDS = [
        ['BreakError', 'Break received'],
        ['NetworkError', 'The device has been lost.'],
        ['FramingError', 'Framing error'],
        ['BufferOverrunError', 'Buffer overrun'],
        ['AbortError', 'The read was aborted'],
        ['the stream ends', 'the serial read stream ended']
    ];
    for (const [kind, message] of KINDS) {
        for (const reopen of ['connect', 'reconnect']) {
            await section(
                'C1. ' + kind + ' ends the connection; then ' + reopen + '()',
                async () => {
                    const { link, port, events } = setup();
                    await link.connect();
                    const first = port.reader;
                    const inflight = link.send(INFO(), { timeoutMs: 2000 });
                    const queued = link.send(STOP());
                    const queuedBg = link.send(Wire.encodeGetPatternInfo(1), { background: true });
                    await sleep();
                    if (kind === 'the stream ends') first.end();
                    else port.failRead(kind, message);
                    const [ri, rq, rb] = await Promise.all(
                        [inflight, queued, queuedBg].map((p) => settled(p, 100))
                    );
                    check(
                        'the request in flight is rejected with the error',
                        rejectedWith(ri, new RegExp(message.replace(/\./g, '\\.'))),
                        why(ri)
                    );
                    check(
                        'the queued STOP is rejected',
                        rejectedWith(rq, /not connected/),
                        why(rq)
                    );
                    check(
                        '…and the queued background read',
                        rejectedWith(rb, /not connected/),
                        why(rb)
                    );
                    check(
                        'reported as lost: one error, one disconnect',
                        link.connected === false &&
                            events.errors.length === 1 &&
                            events.disconnects === 1,
                        events.errors.length + ' error(s), ' + events.disconnects + ' disconnect(s)'
                    );
                    const refused = await settled(link.send(STOP()), 50);
                    check(
                        'a request made now is refused',
                        rejectedWith(refused, /not connected/),
                        why(refused)
                    );
                    await sleep(20);
                    check(
                        'the port was unlocked and closed, once',
                        first.locked === false && port.isOpen === false && port.closeCalls === 1,
                        'isOpen=' + port.isOpen + ', ' + port.closeCalls + ' close call(s)'
                    );
                    // Nothing reads after the error: not the old reader, not a new one.
                    const readsThen = first.reads;
                    const logThen = events.log.length;
                    first.push(OK(0x30));
                    port.push(OK(0x30));
                    await sleep(20);
                    check(
                        'no reader was started after the error',
                        port.getReaderCalls === 1 &&
                            first.reads === readsThen &&
                            (port.reader === first || port.reader.reads === 0)
                    );
                    check(
                        'bytes that arrive afterwards are not parsed',
                        events.log.length === logThen && link._rxBuf.length === 0,
                        events.log.slice(logThen).join(' | ')
                    );
                    check(
                        'nothing was written after the error',
                        port.writes.length === 1,
                        port.writes.length
                    );
                    // The same port again, without a page reload.
                    const again = await settled(
                        reopen === 'connect'
                            ? link.connect() // the Connect button
                            : link.reconnect({ timeoutMs: 300, pollMs: 5 }),
                        500
                    );
                    check(
                        reopen + '() on the same port works',
                        again.ok === true &&
                            again.value === port &&
                            link.connected &&
                            port.openCalls === 2,
                        why(again)
                    );
                    const q = link.send(STOP(), { timeoutMs: 500 });
                    await sleep();
                    check(
                        'a STOP is written on the new connection',
                        port.writes.length === 2 && lastOp(port) === 0x30
                    );
                    check(
                        '…and not acknowledged before the controller answers',
                        (await settled(q, 20)).pending === true
                    );
                    port.push(OK(0x30));
                    const r2 = await settled(q, 300);
                    check('…then it is', r2.ok === true, why(r2));
                    check(
                        'the new connection is not touched by the old error',
                        link.connected === true &&
                            events.errors.length === 1 &&
                            events.disconnects === 1
                    );
                    await link.close();
                }
            );
        }
    }

    for (const kind of ['BreakError', 'NetworkError']) {
        for (const phase of ['in the body', 'before the header']) {
            const label = kind + ' ' + phase;
            await section('C2. a read error during a pattern download: ' + label, async () => {
                const { link, port, events } = setup();
                await link.connect();
                const first = port.reader;
                const file = link.sendBulkRead(FILE(1), { timeoutMs: 5000 });
                await sleep();
                if (phase === 'in the body') {
                    port.push(fileHeader(600));
                    port.push(new Array(200).fill(0x55));
                    await sleep();
                }
                // The operator's STOP, made while the download is running.
                const stop = link.send(STOP(), { timeoutMs: 1000 });
                await sleep();
                check('the STOP waits behind the download', port.writes.length === 1);
                const logThen = events.log.length;
                port.failRead(kind, kind + ' on the line');
                // The rest of the file arrives all the same. It holds the bytes of a STOP
                // acknowledgement: parsed as frames, they would answer the STOP.
                const rest = OK(0x30).concat(new Array(397).fill(0x55));
                first.push(rest);
                port.push(rest);
                const rf = await settled(file, 100);
                const rs = await settled(stop, 100);
                check(
                    'the download is rejected',
                    rejectedWith(
                        rf,
                        phase === 'in the body' ? /aborted after 200\/600 bytes/ : /on the line/
                    ),
                    why(rf)
                );
                check(
                    'the queued STOP is rejected, not acknowledged',
                    rejectedWith(rs, /not connected/),
                    why(rs)
                );
                await sleep(30);
                check(
                    'the port was closed, once',
                    port.isOpen === false && port.closeCalls === 1,
                    'isOpen=' + port.isOpen + ', ' + port.closeCalls + ' close call(s)'
                );
                check(
                    'no reader was started after the error',
                    port.getReaderCalls === 1 && (port.reader === first || port.reader.reads === 0)
                );
                check(
                    'the bytes that arrived afterwards were never parsed',
                    !events.log.slice(logThen).some((m) => /<-|late|stray|unsolicited/.test(m)) &&
                        link._rxBuf.length === 0 &&
                        link._bulkRead === null &&
                        link._inflight === null,
                    events.log.slice(logThen).join(' | ')
                );
                check('the STOP was never written', port.writes.length === 1, port.writes.length);
                check(
                    'reported as lost: one error, one disconnect',
                    events.errors.length === 1 && events.disconnects === 1
                );
                // Connect again: a STOP gets its own acknowledgement.
                const again = await settled(link.connect(), 300);
                check('Connect works again', again.ok === true && link.connected, why(again));
                const stop2 = link.send(STOP(), { timeoutMs: 500 });
                await sleep();
                check('the STOP is written now', port.writes.length === 2 && lastOp(port) === 0x30);
                check('…and waits for the controller', (await settled(stop2, 20)).pending === true);
                port.push(OK(0x30));
                const r2 = await settled(stop2, 300);
                check('…whose answer acknowledges it', r2.ok === true, why(r2));
                await link.close();
            });
        }
    }

    finishedAll = true;
    console.log('\n=== Summary ===\n' + (total - failures) + ' / ' + total + ' checks passed');
    process.exit(failures ? 1 : 0);
}

main().catch((e) => {
    console.error(e);
    process.exit(1);
});
