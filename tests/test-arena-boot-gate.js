#!/usr/bin/env node
/**
 * The boot gate of js/arena-session.js: after a reset the controller answers nothing for
 * some seconds, then scans its panels and does not answer while it does. Firmware with
 * feature bit 12 (boot_scan_flag) reports it in the GET_PANEL_INVENTORY flags
 * (BOOT_SCAN_PENDING 0x20). With the gate on, session.connect() / reconnect() resolve only
 * when the controller is ready (BOOT_SCAN_PENDING and FP_IN_PROGRESS both clear). Until then
 * the session is "starting": not connected, every send and run is refused, nothing is queued,
 * and Arena Studio covers the page with a dialog.
 *
 * Run: node tests/test-arena-boot-gate.js
 *
 * No hardware: the REAL ArenaLink and ArenaSession over a fake serial port, with a scripted
 * controller that answers in request order and can be blocked (a blocked controller answers
 * late, in a burst, as the firmware does during its panel scan). Times are scaled down
 * (enableBootGate overrides); the shipped numbers are pinned in "defaults".
 *
 *   (a) with bit 12 and the scan pending, connect() is pending and only the gate's requests
 *       reach the port; sends and runs are refused (ARENA_STARTING_UP), nothing is queued
 *   (b) a request of the gate is waited for however late its reply is: one at a time
 *   (c) the time limit: answers but never "ready" is refused (ARENA_NOT_READY, port closed);
 *       no answer fails connect() (ARENA_NO_REPLY)
 *   (c3) three limits: 25 s in a row without a frame, at any point (ARENA_NO_REPLY); the
 *       panel scan still pending after 25 s; not ready after 120 s (the fingerprint sweep);
 *       no request starts after any of them
 *   (d) without bit 12 (and without the gate) connect() is as before
 *   (e) disconnect() and a lost port cancel a pending connect()
 *   (f) the Studio call sites
 *   (g) a controller that answers nothing at first (the seconds after a reset)
 *   (h) a display is running: the paused fingerprint sweep is not waited for
 *   (i) the trace: one line per change of status, none per poll
 *   (j) one gate per connection: a redundant connect() / reconnect() starts no second one
 *   (k) run and STOP order with the real runner (trial then STOP is `08 30`)
 *   (d2) a feature read that cannot be read is asked again: it is not "old firmware"
 *   (q) Disconnect writes the LED OFF command after a brightness write that timed out
 *   (z) a serial read error while connected: reported as lost, the port is closed, and
 *       Connect on the same port goes through a whole new startup check
 *   (x) the time limit: a controller that never reports ready is NOT connected to
 *       (ARENA_NOT_READY, the port is closed, the next connect() works); three states only
 *   (p) the page's real run handlers: a run request while the session is starting is
 *       refused with a message, a handler that had to connect never goes on to its run,
 *       the real remote-control request handler refuses in the same step, and the
 *       Console's display handlers ask at the click and again before their write
 *   (w) the gate's writes fail: no answer at all is no connection
 *   (y) the open of the serial port has a limit
 *   (e3) an automatic reconnect names its controller (expectMac): another unit, or one
 *       that reports no MAC, is refused before the session is connected
 *       (ARENA_WRONG_CONTROLLER, the port is closed, only 0xC2 was written to it)
 *
 * Exits 0 on PASS, 1 on any FAIL.
 */

'use strict';

const fs = require('fs');
const path = require('path');

const ArenaLink = require('../js/arena-link.js');
const ArenaSession = require('../js/arena-session.js');
const Wire = require('../js/arena-wire-g6.js');
const Runner = require('../js/arena-runner-g6.js'); // the REAL runner: run / STOP order is asserted
// The REAL run log, its adapter and the run metadata: the page's startRunLog() uses them.
const RC = require('../js/studio-remote-control.js'); // the remote-control request rules
const RunLog = require('../js/run-log.js');
const RunLogAdapter = require('../js/studio-runlog-adapter.js');
const StudioMeta = require('../js/studio-meta.js');
const PM = require('../js/studio-postmortem.js'); // the REAL post-mortem, for its reconnect

let totalChecks = 0;
let failures = 0;

function check(name, got, expected) {
    totalChecks++;
    const ok = JSON.stringify(got) === JSON.stringify(expected);
    console.log(
        `  ${ok ? 'PASS' : 'FAIL'}  ${name}` +
            (ok ? '' : `: got ${JSON.stringify(got)}, expected ${JSON.stringify(expected)}`)
    );
    if (!ok) failures++;
}

function checkBool(name, ok, info) {
    totalChecks++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${!ok && info ? ' — ' + info : ''}`);
    if (!ok) failures++;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const hex2 = (b) => b.toString(16).padStart(2, '0');

// Settle a promise into {ok, value | error} so a test can look at both outcomes.
const settle = (p) =>
    p.then(
        (value) => ({ ok: true, value }),
        (error) => ({
            ok: false,
            error: (error && error.message) || String(error),
            code: error && error.code,
            raw: error
        })
    );

// ───────────────────────── fakes ─────────────────────────

class FakeReader {
    constructor() {
        this.waiters = [];
        this.queue = [];
        this.canceled = false;
        this.error = null;
        this.cancelDelayMs = 0; // > 0: cancel() takes this long, as a real port's can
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
        if (this.cancelDelayMs) await sleep(this.cancelDelayMs);
        this.canceled = true;
        const ws = this.waiters;
        this.waiters = [];
        ws.forEach((w) => w.resolve({ value: undefined, done: true }));
    }
    releaseLock() {}
}

// The scripted controller. It answers every request, in the order they were written, a
// moment after the write; while blocked it answers nothing and then everything at once.
// `answer(bytes, n)` → reply frame (array) or null for no reply; n = how many requests of
// that opcode came before this one.
class FakeController {
    constructor(answer) {
        this.reader = new FakeReader();
        this.answer = answer;
        this.ops = []; // opcode of every request written, in order
        this.counts = {};
        this.backlog = [];
        this.blockTimer = null; // set while blocked: the timer that ends the block
        this.onRequest = null; // (op, n) hook, e.g. to block at a chosen request
    }
    releaseLock() {}
    async write(bytes) {
        const op = bytes[1];
        const n = this.counts[op] || 0;
        this.counts[op] = n + 1;
        this.ops.push(op);
        this.backlog.push({ bytes: Uint8Array.from(bytes), n });
        if (this.onRequest) this.onRequest(op, n);
        setTimeout(() => this._service(), 1);
    }
    // Blocked from now until this call's timer fires (a later block() replaces it). The
    // timer alone ends the block and serves the backlog. It is not checked against a
    // Date.now() mark as well: Node's timers and Date.now() do not read the same clock, and
    // when the one timer ran a moment before such a mark, nothing served the backlog
    // afterwards (on the Linux CI runner a blocked request was at times never answered).
    block(ms) {
        clearTimeout(this.blockTimer);
        this.blockTimer = setTimeout(() => {
            this.blockTimer = null;
            this._service();
        }, ms);
    }
    _service() {
        if (this.blockTimer) return;
        while (this.backlog.length) {
            const req = this.backlog.shift();
            const reply = this.answer(req.bytes, req.n);
            if (reply) this.reader.push(reply);
        }
    }
    count(op) {
        return this.counts[op] || 0;
    }
    opsHex() {
        return this.ops.map(hex2).join(' ');
    }
}

class FakePort {
    constructor(ctl) {
        this.ctl = ctl;
        this.dead = false;
        this.openDelayMs = 0; // > 0: open() takes this long
        this.opens = 0;
        this.closes = 0;
    }
    async open() {
        if (this.dead) throw new Error('port is gone');
        if (this.openDelayMs) await sleep(this.openDelayMs);
        this.opens++;
    }
    async close() {
        this.closes++;
    }
    get readable() {
        return { getReader: () => this.ctl.reader };
    }
    get writable() {
        return { getWriter: () => this.ctl };
    }
}

// The rig bridge client, as far as the session, the runner and the page's run start use
// it, with the acknowledgement rules of the real one (js/fictrac-bridge-client.js:
// setLogging, waitForLogLevelAck, _handleLogControlAck, the close handler):
//   - setLogging() forgets the acknowledged level and the file name, and sends a request;
//   - the bridge answers the requests in order; the answer to an "on" request names the
//     level and the file it opened, and resolves EVERY pending waitForLogLevelAck(), not
//     only the one of the start that made the request;
//   - a waiter gives up after its timeout (null); a lost socket resolves all with null.
// `holdAcks`: the answers wait until the test calls ack(); otherwise each comes 1 ms later.
class FakeBridge {
    constructor(opts) {
        this.opts = opts;
        this.handlers = {};
        this.connected = true;
        this.logging = false;
        this.apply = false;
        this.hasPending = false;
        this.logLevel = 'behavior_v2';
        this.logFile = null;
        this.logs = [];
        this.stats = { rateHz: 100, applied: 0 };
        this.holdAcks = false;
        this.requests = []; // every setLogging(): true | false, in order
        this.unanswered = []; // requests the bridge has not answered yet
        this.files = 0;
        this._acked = null;
        this._waiters = [];
    }
    on(event, fn) {
        (this.handlers[event] = this.handlers[event] || new Set()).add(fn);
        return () => this.handlers[event].delete(fn);
    }
    emit(event, ...args) {
        for (const fn of Array.from(this.handlers[event] || [])) fn(...args);
    }
    log(o) {
        if (this.logging && this.connected)
            this.logs.push(Object.assign({ file: this.logFile }, o));
    }
    setLogging(on) {
        this.logging = !!on;
        this._acked = null; // pending until the bridge answers this request
        this.logFile = null;
        this.requests.push(this.logging);
        if (!this.connected) return; // nothing is sent
        this.unanswered.push(this.logging);
        if (!this.holdAcks) setTimeout(() => this.ack(), 1);
    }
    setLogLevel(level) {
        this.logLevel = level;
    }
    setConfig() {}
    connect() {
        this.connected = true;
    }
    /** The bridge answers its oldest unanswered request. → the file it named, or null. */
    ack() {
        if (!this.unanswered.length || !this.connected) return null;
        const on = this.unanswered.shift();
        this._acked = on ? this.logLevel : null;
        this.logFile = on ? 'log-' + ++this.files + '.jsonl' : null;
        this.emit('loglevel', { enabled: on, level: this._acked, file: this.logFile });
        if (on) this._settle(this._acked);
        return this.logFile;
    }
    /** The socket dropped without disconnect(). */
    lose() {
        this.connected = false;
        this.apply = false;
        this._acked = null;
        this.logFile = null;
        this.unanswered = [];
        this._settle(null);
        this.emit('lost', { apply: false, logging: this.logging, code: 1006 });
    }
    get waiting() {
        return this._waiters.length;
    }
    _settle(level) {
        const ws = this._waiters;
        this._waiters = [];
        for (const w of ws) {
            clearTimeout(w.timer);
            w.resolve(level);
        }
    }
    waitForLogLevelAck(timeoutMs) {
        if (this._acked) return Promise.resolve(this._acked);
        if (!this.connected || !this.logging) return Promise.resolve(null);
        return new Promise((resolve) => {
            const w = { resolve, timer: null };
            w.timer = setTimeout(() => {
                this._waiters = this._waiters.filter((x) => x !== w);
                resolve(null);
            }, timeoutMs || 1000);
            this._waiters.push(w);
        });
    }
}

// ───────────────────────── reply frames ─────────────────────────

// GET_CONTROLLER_INFO reply: version 2, a capability byte, a MAC, and the feature bitmap.
function infoFrame(featureBits, capability) {
    const payload = [2, capability == null ? 0x80 : capability, 1, 2, 3, 4, 5, 6];
    if (featureBits != null) payload.push(2, featureBits & 0xff, (featureBits >> 8) & 0xff);
    return [payload.length + 2, 0x00, 0xc2].concat(payload);
}
const INFO_BOOT_FLAG = infoFrame(0x1001); // panel_inventory + boot_scan_flag (bit 12)
const INFO_BOOT_FLAG_NO_HEALTH = infoFrame(0x1001, 0x00); // …without the `health` capability
const INFO_NO_FLAG = infoFrame(0x0001); // panel_inventory only
const INFO_OLD = [0x04, 0x00, 0xc2, 0x02, 0x11]; // firmware before the feature bitmap
const INFO_ERROR = [0x02, 0x01, 0xc2]; // an error status: an answer, but no features in it

// GET_PANEL_INVENTORY page 0 with two panels and the given flags byte.
function inventoryFrame(flags) {
    const payload = [1, 2, flags, 0, 2].concat(new Array(12).fill(0), [7]); // …, scan_id
    payload.push(3, 0, 0, 0, 0, 3, 0, 0, 0, 0); // two panels, fw_match
    return [payload.length + 2, 0x00, 0xd1].concat(payload);
}

// GET_HEALTH reply (the 55-byte payload): version 1 and the flags byte, the rest zero.
const HEALTH_SD = 0x01; // SD mounted, no display
const HEALTH_DISPLAY = 0x05; // SD mounted, display active (0x04)
function healthFrame(flags) {
    const payload = [1, flags].concat(new Array(Wire.HEALTH_PAYLOAD_BYTES - 2).fill(0));
    return [payload.length + 2, 0x00, 0xca].concat(payload);
}
const HEALTH_ERROR = [0x02, 0x01, 0xca]; // error status
const HEALTH_SHORT = [0x04, 0x00, 0xca, 0x01, HEALTH_DISPLAY]; // ok status, payload too short

const PENDING = Wire.PANEL_INVENTORY_FLAGS.BOOT_SCAN_PENDING;
const FP_BUSY = Wire.PANEL_INVENTORY_FLAGS.FP_IN_PROGRESS;
const VALID = Wire.PANEL_INVENTORY_FLAGS.PRESENCE_VALID;

// A controller whose inventory replies follow `flagsAt(n)` (n = poll number, from 0) and
// whose GET_HEALTH replies follow `healthAt(n)` (default: no display). Either may return a
// flags byte, a whole reply frame (array), or null for no reply.
function bootController(info, flagsAt, healthAt) {
    const frameOf = (v, build) => (v == null ? null : Array.isArray(v) ? v : build(v));
    return new FakeController((bytes, n) => {
        const op = bytes[1];
        if (op === 0xc2) return info;
        if (op === 0xd1) return frameOf(flagsAt(n), inventoryFrame);
        if (op === 0xca) return frameOf(healthAt ? healthAt(n) : HEALTH_SD, healthFrame);
        if (op === 0x84) return [10, 0, 0x84, 3, 0, 0, 0, 0, 0, 0, 0, 0xaa, 0xbb, 0xcc]; // header + 3 bytes
        // GET_PATTERN_INFO: 5 frames, GS16, 2 x 10 panels, 4000 B, duty 255
        if (op === 0x88) return [14, 0, 0x88, 5, 0, 16, 2, 10, 0, 0, 0xa0, 0x0f, 0, 0, 255];
        return [2, 0, op]; // any other command: ok, no payload
    });
}

// Fast numbers for the tests (the shipped ones are 300 / 500 / 120000 / 4000 / 1000 ms).
// slowReplyMs is long here, so only the tests that set it see that rule. The silence and
// scan limits (silenceMs, scanMs: 25 s each) are not set here: a test that does not name
// them has ONE limit, maxMs (both are longer than it); section (c3) sets them.
const FAST = { pollMs: 10, slowReplyMs: 250, maxMs: 3000, graceMs: 60, backstopMs: 40 };

function setup(ctl, gateOpts, extra) {
    const port = new FakePort(ctl);
    const granted = [port];
    // Node has a read-only global `navigator`: define ours over it.
    Object.defineProperty(global, 'navigator', {
        configurable: true,
        writable: true,
        value: {
            serial: {
                requestPort: async () => {
                    if (extra && extra.chooserDelayMs) await sleep(extra.chooserDelayMs); // the user picks
                    return port;
                },
                getPorts: async () => granted.slice(),
                addEventListener: () => {},
                removeEventListener: () => {}
            }
        }
    });
    const session = new ArenaSession({
        wire: (extra && extra.wire) || Wire,
        LinkClass: (extra && extra.LinkClass) || ArenaLink,
        RunnerLib: Runner,
        BridgeClientLib: (extra && extra.BridgeClientLib) || undefined
    });
    if (gateOpts !== false) session.enableBootGate(Object.assign({}, FAST, gateOpts || {}));
    // `states`: what the session said it was at every 'state' event; `live`: whether it
    // ever said "connected" at a gate event (it must not, before the gate has ended well).
    // `stateEvents`: what each 'state' event itself said ({connected, starting}).
    const seen = { boot: [], logs: [], errors: [], disconnects: [], states: [], stateEvents: [] };
    session.on('bootwait', (e) => {
        seen.boot.push(Object.assign({ connectedThen: session.connected }, e));
    });
    session.on('state', (e) => {
        seen.states.push([session.connected, session.starting]);
        seen.stateEvents.push(e);
    });
    session.on('log', (m) => seen.logs.push(m));
    session.on('error', (e) => seen.errors.push((e && e.message) || String(e)));
    session.on('disconnect', (d) => seen.disconnects.push(d));
    return { session, ctl, port, granted, seen };
}

// Wait until `cond()` holds. Bounded: after `ms` the test file fails, and says which
// requests the controller has seen (a gate that stopped polling must not hang the suite).
async function waitFor(ctl, cond, what, ms) {
    const t0 = Date.now();
    while (!cond()) {
        if (Date.now() - t0 > (ms || 2000)) {
            throw new Error(
                'timed out waiting for ' +
                    what +
                    '; requests written so far: ' +
                    (ctl.opsHex() || '(none)')
            );
        }
        await sleep(2);
    }
}

// The gate's 'done' event (undefined when there was none: the caller's checks then fail).
const doneOf = (seen) => seen.boot.find((e) => e.phase === 'done');

// A trial and a one-step sequence for the real runner.
const trial = () => ({
    params: { mode: 2, patternId: 1, frameRate: 10, initPos: 0, gain: 0, duration: 0 }
});
const sequence = (more) =>
    Object.assign(
        {
            steps: [{ kind: 'ref', conditionName: 'c', label: 'c', seqIdx: 0 }],
            conditionsByName: new Map([
                [
                    'c',
                    {
                        name: 'c',
                        commands: [
                            {
                                type: 'controller',
                                command_name: 'trialParams',
                                mode: 2,
                                frame_rate: 10,
                                gain: 0,
                                frame_index: 0,
                                duration: 5,
                                pattern: 'p'
                            },
                            { type: 'wait', duration: 5 }
                        ]
                    }
                ]
            ]),
            resolvePatternId: () => 1,
            resolvePatternFrames: () => 20
        },
        more || {}
    );
// Where the first STOP is on the wire, and whether a trial start comes after it.
const startAfterStop = (ctl) => {
    const i = ctl.ops.indexOf(0x30);
    return i >= 0 && ctl.ops.indexOf(0x08, i) >= 0;
};

const statuses = (seen) => seen.boot.filter((e) => e.phase === 'waiting').map((e) => e.status);
const noise = (seen) => seen.logs.filter((m) => /!!|desync|timeout/i.test(m));

let finishedAll = false;
// A promise that never settles ends Node with exit code 0 and no summary: a failure.
process.on('exit', () => {
    if (!finishedAll) {
        console.error('FAIL  the test ended before its summary (a promise never settled)');
        process.exitCode = 1;
    }
});

async function main() {
    console.log('=== defaults (the numbers the Studio ships with) ===');
    {
        const { session } = setup(bootController(INFO_OLD, () => 0));
        const cfg = session.enableBootGate()._bootCfg;
        check(
            'poll every 300 ms; "not ready" after 500 ms without an answer',
            [cfg.pollMs, cfg.slowReplyMs],
            [300, 500]
        );
        // The firmware's worst case for the total: the scan flag clears by ~14 s, then a
        // sweep in which every panel fails takes 3.4 s a panel: 68 s (20 panels), 102 s (30).
        check(
            'limits: 25 s of silence, 25 s for the panel scan, 120 s in all',
            [cfg.silenceMs, cfg.scanMs, cfg.maxMs],
            [25000, 25000, 120000]
        );
        checkBool(
            'the total covers a 30-panel sweep with every panel failing (14 s + 30 × 3.4 s)',
            cfg.maxMs >= 14000 + 30 * 3400 && cfg.scanMs >= 14000 && cfg.silenceMs > 6200 + 3400
        );
        // The 10-10 answers nothing until ~5.5 s after its USB port appears, and a panel
        // scan stalls a reply for ~2.4 s: no request of the gate has a short timeout.
        check(
            'a request waits for its reply for the silence time left + 4 s; backstop 1 s later',
            [cfg.graceMs, cfg.backstopMs],
            [4000, 1000]
        );
        check(
            'no short per-request timeout, no count of ready polls',
            ['probeTimeoutMs', 'pollTimeoutMs', 'readyPolls'].filter((k) => k in cfg),
            []
        );
        // The bits the gate reads are numbered in ONE place, the wire module.
        check(
            'the session numbers no bit itself',
            ['featureBit', 'pendingFlag', 'busyFlag', 'healthCapabilityBit'].filter(
                (k) => k in cfg
            ),
            []
        );
        check(
            'the wire module: feature bit 12, capability bit 7 (health), BOOT_SCAN_PENDING 0x20, FP_IN_PROGRESS 0x04',
            [
                Wire.FEATURE_BITS.find(([, n]) => n === 'boot_scan_flag')[0],
                Wire.CAPABILITY_BITS.find(([, n]) => n === 'health')[0],
                PENDING,
                FP_BUSY
            ],
            [12, 7, 0x20, 0x04]
        );
        // …and the session follows the wire module's numbers: with another value for the
        // pending flag there, THAT bit is the one the gate waits for.
        {
            const W2 = Object.assign({}, Wire, {
                PANEL_INVENTORY_FLAGS: Object.assign({}, Wire.PANEL_INVENTORY_FLAGS, {
                    BOOT_SCAN_PENDING: 0x40
                })
            });
            const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 3 ? 0x40 | VALID : VALID));
            const { session } = setup(ctl, null, { wire: W2 });
            await session.connect();
            check(
                "the gate waits for the bit the wire module names (the session's own copy is gone)",
                [ctl.count(0xd1), session.bootGateResult.outcome],
                [4, 'ready']
            );
            await session.disconnect();
        }
        check(
            'the wire module names bit 12',
            Wire.FEATURE_BITS.find(([b]) => b === 12)[1],
            'boot_scan_flag'
        );
        check(
            'no hold queue is left in the session',
            ['sendsHeld', 'bootGateSettled', '_throughHold', '_endHold', '_afterBootGate'].filter(
                (k) => k in session
            ),
            []
        );
    }

    console.log(
        '\n=== (a) bit 12 + scan pending: connect() is pending, only the gate uses the port ==='
    );
    {
        // Polls: pending, pending, pending + fingerprints, fingerprints, READY.
        // At the first poll with only the fingerprint sweep left the gate asks once whether
        // a display is running (GET_HEALTH, 0xCA): it is not, so the gate goes on waiting.
        const seq = [PENDING, PENDING, PENDING | FP_BUSY, VALID | FP_BUSY];
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < seq.length ? seq[n] : VALID));
        const { session, seen } = setup(ctl);
        // A page's 'state' subscriber sends as soon as the session says "connected" (the
        // Studio's connect-time work does).
        let fromState = null;
        session.on('state', () => {
            if (!fromState && session.connected)
                fromState = settle(session.send(Wire.encodeGetControllerInfo()));
        });
        const runStatus = [];
        session.on('runstatus', (st) => runStatus.push(st.phase));
        let resolved = false;
        const pConnect = settle(
            session.connect().then(() => {
                resolved = true;
            })
        );
        check(
            '"starting" from the call of connect(), before the port is open',
            [session.starting, session.connected, session.bootWait],
            [true, false, null]
        );

        // Mid-wait: three polls in.
        await waitFor(ctl, () => ctl.count(0xd1) >= 3, 'the third poll');
        check(
            'mid-wait: connect() is pending, not connected, no state event yet',
            [resolved, session.connected, session.starting, seen.states],
            [false, false, true, []]
        );
        check('mid-wait: the port itself is open', session._link.connected, true);
        check(
            'mid-wait: only the feature read and 0xD1 polls were written',
            ctl.opsHex(),
            'c2 d1 d1 d1'
        );
        const bw = session.bootWait;
        checkBool(
            'bootWait reports the wait',
            !!bw && bw.phase === 'waiting' && bw.waited === true
        );

        // Every send is refused, in every lane, and nothing is kept for later.
        const refused = await Promise.all([
            settle(session.send(Wire.encodeGetFileCount(), { timeoutMs: 500 })),
            settle(session.send(Wire.encodeGetPatternInfo(1), { background: true, silent: true })),
            settle(session.sendBulkRead(Wire.encodeGetPatternFile(1), { background: true })),
            settle(session.send(Wire.encodeAllOn()))
        ]);
        check(
            'send (foreground, background), bulk read: refused with ARENA_STARTING_UP',
            refused.map((r) => r.code),
            ['ARENA_STARTING_UP', 'ARENA_STARTING_UP', 'ARENA_STARTING_UP', 'ARENA_STARTING_UP']
        );
        checkBool(
            'the error says why',
            /still starting up; cannot send yet/.test(refused[0].error),
            refused[0].error
        );
        // So is a run (the real runner): it is not started and not kept for later.
        const runs = await Promise.all([
            settle(session.runTrial(trial())),
            settle(session.runSequence(sequence({ bridgeRequired: true })))
        ]);
        check(
            'runTrial and runSequence: refused with ARENA_STARTING_UP',
            runs.map((r) => r.code),
            ['ARENA_STARTING_UP', 'ARENA_STARTING_UP']
        );
        check('no run is active', [session.running, session._runner.active], [false, false]);
        check('the runner was never asked (no run status event)', runStatus, []);
        // STOP stays callable: there is no run and no usable link, so it sends nothing.
        const stop = await settle(session.stop());
        checkBool('stop() works while starting (nothing to send)', stop.ok && stop.value === null);

        const r = await pConnect;
        checkBool('connect() resolved', r.ok, r.error);
        const done = doneOf(seen);
        check('outcome', done && [done.outcome, done.waited], ['ready', true]);
        check(
            'connected from here',
            [session.connected, session.starting, session.bootWait],
            [true, false, null]
        );
        check(
            'state events: one from stop() while starting, one when the gate ended',
            seen.states,
            [
                [false, true],
                [true, false]
            ]
        );
        checkBool(
            'the session never said "connected" before the gate ended',
            seen.boot.filter((e) => e.phase !== 'done').every((e) => !e.connectedThen)
        );
        const viaState = await fromState;
        checkBool(
            "the state subscriber's command was answered",
            !!viaState && viaState.ok && viaState.value[2] === 0xc2
        );
        await sleep(30);
        // The whole wire record: the feature read, 5 polls with the one health read, then
        // the state subscriber's command. No refused command, no run, no STOP.
        check(
            'wire: gate traffic, then the first command after "connected"',
            ctl.opsHex(),
            'c2 d1 d1 d1 d1 ca d1 c2'
        );
        check('status line followed the flags', statuses(seen), [
            'scan_pending',
            'scan_pending',
            'scan_pending',
            'fingerprints'
        ]);
        check('bootGateResult', session.bootGateResult && session.bootGateResult.outcome, 'ready');
        check('no error events', seen.errors, []);
        const later = await settle(session.send(Wire.encodeGetFileCount()));
        checkBool('a later command goes straight through', later.ok && later.value[2] === 0x80);
        await session.disconnect();
    }

    console.log('\n=== (a2) a controller that is already ready: one poll, no dialog ===');
    {
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, seen } = setup(ctl);
        await session.connect();
        const done = doneOf(seen);
        check('outcome', done && [done.outcome, done.waited], ['ready', false]);
        check('wire', ctl.opsHex(), 'c2 d1');
        checkBool(
            'no event asked for the dialog',
            seen.boot.every((e) => !e.waited)
        );
        checkBool(
            'no "starting up" log line',
            !seen.logs.some((m) => /starting up|ready after/.test(m))
        );
        const p = await settle(session.send(Wire.encodeGetFileCount()));
        checkBool('a command after connect() is answered', p.ok && p.value[2] === 0x80);
        check('wire order', ctl.opsHex(), 'c2 d1 80');
        await session.disconnect();
    }

    console.log(
        '\n=== (a3) the first poll lands in the blocking scan: the dialog does not wait for it ==='
    );
    {
        // The controller is blocked for 150 ms from the first poll on, then ready. The poll
        // is answered when the scan is over; "not ready" is reported after slowReplyMs.
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        ctl.onRequest = (op, n) => {
            if (op === 0xd1 && n === 0) ctl.block(150);
        };
        const { session, seen } = setup(ctl, { slowReplyMs: 20 });
        const pConnect = settle(session.connect());
        await sleep(80); // the first poll is still unanswered
        const early = seen.boot.filter((e) => e.phase === 'waiting');
        check(
            'reported "not ready" while the first poll is still out',
            early.map((e) => [e.status, e.waited]),
            [['no_reply', true]]
        );
        check('connect() is still pending', [session.starting, session.connected], [true, false]);
        check('one poll on the wire, nothing else', ctl.opsHex(), 'c2 d1');
        const r = await pConnect;
        const done = doneOf(seen);
        check('outcome', [r.ok, done && done.outcome, done && done.waited], [true, 'ready', true]);
        check('wire: the one poll was waited for', ctl.opsHex(), 'c2 d1');
        check('no error events', seen.errors, []);
        await session.disconnect();
    }

    console.log('\n=== (b) a request of the gate is waited for, however late its reply ===');
    {
        // Poll 1 lands in a blocking scan of 200 ms. It is not given up: no second poll
        // goes out while it is unanswered, so no reply can arrive late and be taken for
        // the answer to something else. The controller is ready from poll 3 on.
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 3 ? PENDING : VALID));
        ctl.onRequest = (op, n) => {
            if (op === 0xd1 && n === 1) ctl.block(200);
        };
        const { session, seen } = setup(ctl);
        const pConnect = settle(session.connect());
        await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
        await sleep(120); // well inside the block
        check('during the block: ONE poll is out, no other was sent', ctl.opsHex(), 'c2 d1 d1');
        const c = await pConnect;
        check('the wait went on and ended ready', [c.ok, doneOf(seen).outcome], [true, 'ready']);
        const r = await Promise.all([
            settle(session.send(Wire.encodeGetFileCount())),
            settle(session.send(Wire.encodeGetPatternInfo(1)))
        ]);
        check(
            'the first commands after connect() got their own replies',
            r.map((x) => x.ok && x.value[2]),
            [0x80, 0x88]
        );
        check('four polls in all, then the commands', ctl.opsHex(), 'c2 d1 d1 d1 d1 80 88');
        check('no timeout, no late reply, no desync in the trace', noise(seen), []);
        check('connected, no error events', [session.connected, seen.errors], [true, []]);
        await session.disconnect();
    }
    {
        // The controller is silent for longer than several polls would have taken (300 ms),
        // from the feature read on, and is ready when it answers.
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        ctl.block(300);
        const { session, seen } = setup(ctl);
        const t0 = Date.now();
        const c = await settle(session.connect());
        const took = Date.now() - t0;
        check('long silence: ended ready', [c.ok, doneOf(seen).outcome], [true, 'ready']);
        checkBool(
            'long silence: connect() resolved when the answer came',
            took >= 290 && took < 600,
            took + ' ms'
        );
        check('long silence: one feature read, one poll', ctl.opsHex(), 'c2 d1');
        const after = await settle(session.send(Wire.encodeGetPatternInfo(2)));
        checkBool(
            'long silence: the link is in step afterwards',
            after.ok && after.value[2] === 0x88,
            after.error
        );
        check('long silence: nothing odd in the trace', noise(seen), []);
        await session.disconnect();
    }
    for (const [label, flag, outcome] of [
        ['ready', VALID, 'ready'],
        ['still pending', PENDING, 'timeout']
    ]) {
        // A reply that arrives after the limit but inside the grace: the request was still
        // waited for, and the reply decides: ready connects, still pending does not.
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 1 ? PENDING : flag));
        ctl.onRequest = (op, n) => {
            if (op === 0xd1 && n === 1) ctl.block(200);
        };
        const { session, seen, port } = setup(ctl, { maxMs: 100, graceMs: 400 });
        const c = await settle(session.connect());
        const done = doneOf(seen);
        const ready = outcome === 'ready';
        check(
            'answer past the limit (' + label + '): connect() ' + (ready ? 'resolves' : 'rejects'),
            [c.ok, c.code || null],
            ready ? [true, null] : [false, 'ARENA_NOT_READY']
        );
        check('answer past the limit (' + label + '): outcome', done && done.outcome, outcome);
        checkBool(
            'answer past the limit (' + label + '): it ended when the answer came',
            done && done.elapsedMs >= 190 && done.elapsedMs < 400,
            done && done.elapsedMs + ' ms'
        );
        check('answer past the limit (' + label + '): no poll after it', ctl.opsHex(), 'c2 d1 d1');
        check(
            'answer past the limit (' +
                label +
                '): ' +
                (ready ? 'connected' : 'not connected, the port closed'),
            [session.connected, port.closes, seen.disconnects],
            ready ? [true, 0, []] : [false, 1, []]
        );
        await session.disconnect();
    }

    console.log('\n=== (c) the time limit: answers, but never "ready" ===');
    {
        const ctl = bootController(INFO_BOOT_FLAG, () => PENDING); // never ready
        const { session, seen, port } = setup(ctl, { maxMs: 150 });
        const t0 = Date.now();
        const c = await settle(session.connect());
        const took = Date.now() - t0;
        const done = doneOf(seen);
        check('connect() REJECTS with ARENA_NOT_READY', [c.ok, c.code], [false, 'ARENA_NOT_READY']);
        check('outcome', done && done.outcome, 'timeout');
        checkBool('at the limit, not before and not much later', took >= 140 && took < 400, took);
        const lines = seen.logs.filter((m) => /never reported ready/.test(m));
        check('exactly one log line says the controller never reported ready', lines.length, 1);
        checkBool('only 0xD1 until the limit', /^c2( d1)+$/.test(ctl.opsHex()), ctl.opsHex());
        check(
            'not connected, not starting, no result kept, the port closed, no disconnect event',
            [
                session.connected,
                session.starting,
                session.bootGateResult,
                port.closes,
                seen.disconnects
            ],
            [false, false, null, 1, []]
        );
        check('nothing odd in the trace', noise(seen), []);
    }

    console.log('\n=== (c1) no request starts after the limit, also after a late timer ===');
    for (const [label, info, wire] of [
        // Replies that cannot be read: the feature read is asked again after each pause.
        ['the feature read', INFO_ERROR, 'c2 c2'],
        // Replies that say "pending": the inventory poll (the rule it already had).
        ['the inventory poll', INFO_BOOT_FLAG, 'c2 d1 d1']
    ]) {
        const ctl = bootController(info, () => PENDING);
        const { session, seen, port } = setup(ctl, { maxMs: 100, pollMs: 40 });
        // Every pause of the gate ends 30 ms late (a timer of a busy page). The requests
        // go out at about 0 and 70 ms; the pause after that ends at about 130 ms, past
        // the limit of 100 ms.
        const pause = session._bootSleep.bind(session);
        session._bootSleep = (gate, ms) => pause(gate, ms + 30);
        const c = await settle(session.connect());
        await sleep(80);
        const done = doneOf(seen);
        check(
            label + ': the gate ended at the limit, refused',
            [c.ok, c.code, done && done.outcome],
            [false, 'ARENA_NOT_READY', 'timeout']
        );
        check(label + ': no request was started after the limit', ctl.opsHex(), wire);
        check(
            label + ': the port is closed, not connected',
            [port.closes, session.connected, session.starting],
            [1, false, false]
        );
    }

    console.log(
        '\n=== (c2) no answer by the limit + grace: connect() fails, the port is closed ==='
    );
    for (const [label, answer, wire] of [
        [
            'silent after the feature read',
            (bytes) => (bytes[1] === 0xc2 ? INFO_BOOT_FLAG : null),
            'c2 d1'
        ],
        ['never an answer', () => null, 'c2']
    ]) {
        const ctl = new FakeController(answer);
        ctl.reader.cancelDelayMs = 15; // the port takes a moment to close
        const { session, seen, port } = setup(ctl, { maxMs: 150, graceMs: 60, slowReplyMs: 20 });
        // A subscriber that sends at the gate's last event, while the port is closing.
        let atDone = null;
        session.on('bootwait', (e) => {
            if (e.phase === 'done') atDone = settle(session.send(Wire.encodeSetAoVoltage(5000)));
        });
        const t0 = Date.now();
        const c = await settle(session.connect());
        const took = Date.now() - t0;
        checkBool(
            label + ': connect() REJECTS with ARENA_NO_REPLY and what to do',
            !c.ok &&
                c.code === 'ARENA_NO_REPLY' &&
                /did not answer for \d+ s\. Check power and USB, then connect again\./.test(
                    c.error
                ),
            c.error
        );
        checkBool(
            label + ': at the limit + grace, not at the limit',
            took >= 200 && took < 500,
            took + ' ms'
        );
        const done = doneOf(seen);
        check(
            label + ': the done event',
            done && [done.outcome, done.timedOut, done.code, done.connectedThen],
            ['no_reply', true, 'ARENA_NO_REPLY', false]
        );
        check(
            label + ': the port was closed before connect() rejected',
            [ctl.reader.canceled, port.closes, session._link.connected],
            [true, 1, false]
        );
        check(
            label + ': not connected, not starting, no result kept',
            [session.connected, session.starting, session.bootWait, session.bootGateResult],
            [false, false, null, null]
        );
        check(label + ': never "connected" at a state event', seen.states, [[false, false]]);
        check(label + ': no disconnect event (it never was connected)', seen.disconnects, []);
        const l = await atDone;
        checkBool(
            label + ': a write made at the done event is rejected',
            !!l && !l.ok && /not connected/.test(l.error),
            l && l.error
        );
        await sleep(60);
        check(label + ': nothing but the gate requests ever reached the port', ctl.opsHex(), wire);
        check(
            label + ': one log line says the controller did not answer',
            seen.logs.filter((m) => /no answer from the controller for/.test(m)).length,
            1
        );
        checkBool(
            label + ': the dialog was up first',
            statuses(seen).length >= 1 && statuses(seen)[0] === 'no_reply',
            statuses(seen).join(',')
        );
        check(label + ': no error event', seen.errors, []);
        // The controller is there now: connecting again works, with a gate of its own.
        ctl.reader = new FakeReader();
        ctl.answer = (bytes) => (bytes[1] === 0xc2 ? INFO_OLD : [2, 0, bytes[1]]);
        const again = await settle(session.connect());
        checkBool(
            label + ': connecting again works',
            again.ok && session.connected && session.bootGateResult.outcome === 'not_needed',
            again.error
        );
        await session.disconnect();
    }
    {
        // A request of the gate FAILS before the limit while the link stays connected
        // (here: the controller answers a poll with another opcode, an echo desync).
        // Something is there, so this is no silence: the request is asked again after the
        // pause, like a reply that cannot be read, and the gate goes on.
        for (const what of ['the feature read', 'a poll']) {
            const op = what === 'a poll' ? 0xd1 : 0xc2;
            const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 3 ? PENDING : VALID));
            const answer = ctl.answer;
            ctl.answer = (bytes, n) => (bytes[1] === op && n < 2 ? [2, 0, 0x99] : answer(bytes, n));
            const { session, seen, port } = setup(ctl);
            const pConnect = settle(session.connect());
            await waitFor(ctl, () => ctl.count(op) >= 2, 'the request asked again');
            const early = await settle(session.runTrial(trial()));
            check(
                'a failed request (' + what + '): not connected, a run is refused meanwhile',
                [session.connected, session.starting, session._link.connected, early.code],
                [false, true, true, 'ARENA_STARTING_UP']
            );
            const c = await pConnect;
            const done = doneOf(seen);
            check(
                'a failed request (' + what + '): asked again, and the gate ends "ready"',
                [c.ok, done && done.outcome, session.connected, port.closes],
                [true, 'ready', true, 0]
            );
            check(
                'a failed request (' + what + '): wire',
                ctl.opsHex(),
                what === 'a poll' ? 'c2 d1 d1 d1 d1' : 'c2 c2 c2 d1 d1 d1 d1'
            );
            check(
                'a failed request (' + what + '): each failure is an observation for the dialog',
                statuses(seen).filter((s) => s === 'bad_reply').length,
                2
            );
            checkBool(
                'a failed request (' + what + '): the trace names the mismatch, once',
                seen.logs.filter((m) =>
                    /an answer that could not be read \(.*(does not match|desync)/.test(m)
                ).length === 1,
                seen.logs.join(' | ')
            );
            checkBool(
                'a failed request (' + what + '): never connected before the gate ended',
                seen.boot.every((e) => e.phase === 'done' || !e.connectedThen)
            );
            await session.disconnect();
        }
    }
    {
        // Replies that cannot be read, until the limit: it answers, but never "ready". The
        // controller is there, so this is not "no reply": ARENA_NOT_READY, port closed.
        const ctl = bootController(INFO_BOOT_FLAG, () => [2, 0, 0x99]);
        const { session, seen, port } = setup(ctl, { maxMs: 120 });
        const c = await settle(session.connect());
        const done = doneOf(seen);
        check(
            'replies that cannot be read until the limit: not ready (not "no reply"), not connected',
            [c.ok, c.code, done && done.outcome, session.connected, port.closes],
            [false, 'ARENA_NOT_READY', 'timeout', false, 1]
        );
        checkBool(
            '…polled again and again meanwhile',
            /^c2( d1){3,}$/.test(ctl.opsHex()),
            ctl.opsHex()
        );
        check(
            '…and the error says what the limit was and what the last answer was',
            c.error,
            'The controller did not report ready within 0 s (last answer: an answer that could ' +
                'not be read), so the connection was closed. Power-cycle the arena and connect again.'
        );
    }
    {
        // A request that fails because the link is no longer connected ends the gate as
        // 'no_reply' at once (here a link whose send fails after it closed itself).
        class DroppingLink extends ArenaLink {
            async send(bytes, opts) {
                if (bytes[1] !== 0xd1) return super.send(bytes, opts);
                this._connected = false; // what the session asks: link.connected
                throw new Error('the link dropped');
            }
        }
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, seen } = setup(ctl, null, { LinkClass: DroppingLink });
        const c = await settle(session.connect());
        checkBool(
            'a failed request, the link not connected: connect() rejects, with the reason',
            !c.ok &&
                c.code === 'ARENA_NO_REPLY' &&
                /could not be read while it was starting up \(the link dropped\)/.test(c.error),
            c.error
        );
        const done = doneOf(seen);
        check('…the done event', done && [done.outcome, done.timedOut], ['no_reply', false]);
        check('…nothing was asked again', ctl.opsHex(), 'c2');
        check(
            '…one line in the trace',
            seen.logs.filter((m) => /the startup check failed/.test(m)).length,
            1
        );
        check(
            '…not connected, not starting',
            [session.connected, session.starting],
            [false, false]
        );
    }
    {
        // The backstop: a request that never settles at all (no reply, and its own timeout
        // never fires). The same end, backstopMs after the limit + grace.
        class StuckLink extends ArenaLink {
            send(bytes, opts) {
                if (bytes[1] === 0xd1) return new Promise(() => {});
                return super.send(bytes, opts);
            }
        }
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, seen } = setup(
            ctl,
            { maxMs: 80, graceMs: 40, backstopMs: 30 },
            { LinkClass: StuckLink }
        );
        const t0 = Date.now();
        const c = await settle(session.connect());
        const took = Date.now() - t0;
        const done = doneOf(seen);
        checkBool('backstop: connect() rejects', !c.ok && c.code === 'ARENA_NO_REPLY', c.error);
        check('backstop: the done event', done && [done.outcome, done.timedOut], [
            'no_reply',
            true
        ]);
        checkBool('backstop: after the limit + grace', took >= 140 && took < 400, took + ' ms');
        check('backstop: one request was stuck, nothing else was sent', ctl.opsHex(), 'c2');
        check(
            'backstop: closed, not connected',
            [session.connected, session._link.connected],
            [false, false]
        );
    }
    {
        // A bug inside the gate (here: the wire module throws): fail closed. The session
        // does not say "connected" on a controller it could not check.
        const wire = Object.assign({}, Wire, {
            encodeGetPanelInventory: () => {
                throw new Error('boom');
            }
        });
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, seen } = setup(ctl, null, { wire });
        const c = await settle(session.connect());
        checkBool(
            'internal error: connect() rejects (fail closed)',
            !c.ok && c.code === 'ARENA_NO_REPLY' && /internal error: boom/.test(c.error),
            c.error
        );
        check('internal error: an error event carries it', seen.errors, ['boom']);
        check(
            'internal error: closed, not connected, not starting',
            [session.connected, session._link.connected, session.starting],
            [false, false, false]
        );
        checkBool(
            'internal error: never "connected" at any event',
            seen.states.every((s) => !s[0]) && seen.boot.every((e) => !e.connectedThen)
        );
        const r = await settle(session.send(Wire.encodeAllOn()));
        checkBool('internal error: a send afterwards fails', !r.ok, r.error);
        await sleep(20);
        check('internal error: wire', ctl.opsHex(), 'c2');
    }

    console.log('\n=== (c3) three limits: silence (rolling), the panel scan, the total ===');
    {
        const SWEEP = VALID | FP_BUSY; // the scan is done, the fingerprint sweep runs
        // A controller that answers `flags` until the test sets `quiet` (then: nothing).
        const quietController = (flags) => {
            const ctl = bootController(INFO_BOOT_FLAG_NO_HEALTH, flags);
            const answer = ctl.answer;
            ctl.quiet = false;
            ctl.lastAnswerAt = null; // when the last reply went out
            ctl.answer = (bytes, n) => {
                if (ctl.quiet) return null;
                ctl.lastAnswerAt = Date.now();
                return answer(bytes, n);
            };
            return ctl;
        };
        // ---- silence: nothing for the silence time, at any point of the gate ----
        for (const [label, flags, wire] of [
            ['never an answer', null, /^c2$/],
            ['quiet while the scan is pending', () => PENDING, /^c2( d1)+$/],
            ['quiet during the sweep', (n) => (n < 2 ? PENDING : SWEEP), /^c2( d1){8,}$/]
        ]) {
            const ctl = quietController(flags || (() => PENDING));
            if (!flags) ctl.quiet = true;
            // Far from the other two limits: only the silence can end this gate early.
            const { session, seen, port } = setup(ctl, {
                silenceMs: 150,
                graceMs: 60,
                scanMs: 3000,
                maxMs: 3000
            });
            const t0 = Date.now();
            const pConnect = settle(session.connect());
            if (flags) {
                await sleep(250); // longer than the silence time + grace: answers all the while
                ctl.quiet = true; // from here on it says nothing more
            }
            const c = await pConnect;
            const end = Date.now();
            const quietFrom = ctl.lastAnswerAt || t0;
            const done = doneOf(seen);
            check(
                'silence (' + label + '): connect() rejects with ARENA_NO_REPLY',
                [c.ok, c.code, done && done.outcome, done && done.timedOut],
                [false, 'ARENA_NO_REPLY', 'no_reply', true]
            );
            // The request under way waits for the silence time that is left + the grace.
            checkBool(
                'silence (' + label + '): after the silence time + grace of quiet, not later',
                end - quietFrom >= 200 && end - quietFrom < 330,
                end - quietFrom + ' ms of quiet, ' + (end - t0) + ' ms in all'
            );
            checkBool(
                'silence (' + label + '): long before the total limit',
                end - t0 < 1000,
                end - t0 + ' ms'
            );
            checkBool(
                'silence (' + label + '): the done event names the quiet time, not the whole wait',
                done && done.quietMs >= 200 && done.quietMs < 330,
                done && done.quietMs + ' ms'
            );
            checkBool(
                'silence (' + label + '): the message is the "did not answer" one',
                /^The controller did not answer for 0 s\. Check power and USB/.test(c.error),
                c.error
            );
            const writes = ctl.ops.length;
            await sleep(60);
            checkBool(
                'silence (' + label + '): wire, and nothing written after the end',
                wire.test(ctl.opsHex()) && ctl.ops.length === writes,
                ctl.opsHex()
            );
            check(
                'silence (' + label + '): the port is closed, not connected',
                [port.closes, session.connected, session.starting, session.bootGateResult],
                [1, false, false, null]
            );
            // The trace has the quiet time too (0.2 to 0.3 s here), not the whole wait
            // (0.45 s or more).
            if (flags) {
                check(
                    'silence (' + label + '): the trace says how long nothing came',
                    seen.logs.filter((m) => /no answer from the controller for 0\.[23] s/.test(m))
                        .length,
                    1
                );
            }
        }
        {
            // A request waits for the silence time that is LEFT: the pause before it (100 ms
            // here, of 150) has used a part. One poll is answered, the next never.
            const ctl = quietController(() => PENDING);
            ctl.onRequest = (op, n) => {
                if (op === 0xd1 && n === 1) ctl.quiet = true;
            };
            const { session, seen } = setup(ctl, {
                silenceMs: 150,
                graceMs: 60,
                pollMs: 100,
                scanMs: 3000,
                maxMs: 3000
            });
            const c = await settle(session.connect());
            const done = doneOf(seen);
            check(
                'silence, a request sent 100 ms after the last frame: "no reply"',
                [c.code, done && done.outcome, ctl.opsHex()],
                ['ARENA_NO_REPLY', 'no_reply', 'c2 d1 d1']
            );
            checkBool(
                '…it waited for the 50 ms that were left + grace, not for the whole silence time again',
                done && done.quietMs >= 200 && done.quietMs < 270,
                done && done.quietMs + ' ms'
            );
        }
        // ---- the silence is ROLLING: pauses shorter than it, again and again ----
        {
            const ctl = bootController(INFO_BOOT_FLAG_NO_HEALTH, (n) => (n < 9 ? SWEEP : VALID));
            ctl.onRequest = (op, n) => {
                if (op === 0xd1 && (n === 1 || n === 4 || n === 7)) ctl.block(100);
            };
            const { session, seen, port } = setup(ctl, {
                silenceMs: 150,
                graceMs: 60,
                scanMs: 3000,
                maxMs: 3000
            });
            const c = await settle(session.connect());
            const done = doneOf(seen);
            check(
                'rolling: three pauses of 100 ms (silence limit 150 ms) do not end the gate',
                [c.ok, done && done.outcome, session.connected, port.closes],
                [true, 'ready', true, 0]
            );
            checkBool(
                'rolling: the wait was longer than the silence time + grace',
                done && done.elapsedMs > 300,
                done && done.elapsedMs + ' ms'
            );
            await session.disconnect();
        }
        // ---- the sweep: longer than the scan limit, shorter than the total: connects ----
        {
            let t0 = 0;
            const ctl = bootController(INFO_BOOT_FLAG, (n) =>
                n < 3 ? PENDING : Date.now() - t0 < 250 ? SWEEP : VALID
            );
            const { session, seen, port } = setup(ctl, { scanMs: 100, maxMs: 1500 });
            t0 = Date.now();
            const c = await settle(session.connect());
            const done = doneOf(seen);
            check(
                'a sweep longer than the scan limit: connect() resolves, ready',
                [c.ok, done && done.outcome, session.connected, port.closes],
                [true, 'ready', true, 0]
            );
            checkBool(
                '…after more than the scan limit and long before the total',
                done && done.elapsedMs >= 230 && done.elapsedMs < 700,
                done && done.elapsedMs + ' ms'
            );
            const waits = seen.boot.filter((e) => e.phase === 'waiting');
            check(
                '…each wait event names the limit of its phase: the scan, then the total',
                [
                    Array.from(
                        new Set(
                            waits.filter((e) => e.status === 'scan_pending').map((e) => e.limitMs)
                        )
                    ),
                    Array.from(
                        new Set(
                            waits.filter((e) => e.status === 'fingerprints').map((e) => e.limitMs)
                        )
                    )
                ],
                [[100], [1500]]
            );
            checkBool(
                '…polled through the sweep, one GET_HEALTH',
                /^c2 d1 d1 d1 d1 ca( d1){5,}$/.test(ctl.opsHex()),
                ctl.opsHex()
            );
            await session.disconnect();
        }
        // A poll that is under way AT the scan limit is not cut by it (a request waits for
        // the silence time, never beyond the total): its reply decides.
        {
            const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 1 ? PENDING : VALID));
            ctl.onRequest = (op, n) => {
                if (op === 0xd1 && n === 1) ctl.block(200);
            };
            const { session, seen } = setup(ctl, { scanMs: 100, graceMs: 30, maxMs: 3000 });
            const c = await settle(session.connect());
            const done = doneOf(seen);
            check(
                'a poll under way at the scan limit: waited for, and "ready" connects',
                [c.ok, done && done.outcome, ctl.opsHex()],
                [true, 'ready', 'c2 d1 d1']
            );
            await session.disconnect();
        }
        // ---- the scan limit: BOOT_SCAN_PENDING still set at its bound ----
        {
            const ctl = bootController(INFO_BOOT_FLAG, () => PENDING);
            const { session, seen, port } = setup(ctl, { scanMs: 1000, maxMs: 3000 });
            const t0 = Date.now();
            const c = await settle(session.connect());
            const took = Date.now() - t0;
            const done = doneOf(seen);
            check(
                'scan pending past its bound: refused, ARENA_NOT_READY',
                [c.ok, c.code, done && done.outcome, done && done.limitMs, done && done.lastStatus],
                [false, 'ARENA_NOT_READY', 'timeout', 1000, 'scan_pending']
            );
            checkBool(
                '…at the scan limit, not at the total',
                took >= 990 && took < 1400,
                took + ' ms'
            );
            check(
                '…the message names the limit that was hit',
                c.error,
                'The controller did not report ready within 1 s (last answer: panel scan ' +
                    'pending), so the connection was closed. Power-cycle the arena and connect again.'
            );
            check(
                '…the port is closed, not connected',
                [port.closes, session.connected, session.starting],
                [1, false, false]
            );
        }
        for (const [label, info, flags] of [
            // Until a reply SAYS that the scan is done, the bound is the scan's.
            ['no feature read that decodes', INFO_ERROR, () => PENDING],
            ['inventory replies that cannot be read', INFO_BOOT_FLAG, () => [2, 0, 0x99]]
        ]) {
            const ctl = bootController(info, flags);
            const { session, seen } = setup(ctl, { scanMs: 120, maxMs: 3000 });
            const t0 = Date.now();
            const c = await settle(session.connect());
            const took = Date.now() - t0;
            const done = doneOf(seen);
            check(
                label + ': the scan limit applies',
                [c.code, done && done.outcome, done && done.limitMs],
                ['ARENA_NOT_READY', 'timeout', 120]
            );
            checkBool(label + ': …at that limit', took >= 110 && took < 450, took + ' ms');
        }
        // ---- the total: a sweep that never ends ----
        {
            const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 2 ? PENDING : SWEEP));
            const { session, seen, port } = setup(ctl, { scanMs: 100, maxMs: 2000 });
            const t0 = Date.now();
            const c = await settle(session.connect());
            const took = Date.now() - t0;
            const done = doneOf(seen);
            check(
                'a sweep that never ends: refused at the total limit, ARENA_NOT_READY',
                [c.ok, c.code, done && done.outcome, done && done.limitMs, done && done.lastStatus],
                [false, 'ARENA_NOT_READY', 'timeout', 2000, 'fingerprints']
            );
            checkBool('…at the total, not before', took >= 1990 && took < 2400, took + ' ms');
            check(
                '…the message names the total',
                c.error,
                'The controller did not report ready within 2 s (last answer: reading panel ' +
                    'firmware), so the connection was closed. Power-cycle the arena and connect again.'
            );
            check(
                '…the port is closed, not connected',
                [port.closes, session.connected, session.starting],
                [1, false, false]
            );
        }
        // ---- no request starts after a limit, also after a late timer ----
        // Every pause of the gate ends 30 ms late (a timer of a busy page), as in (c1): the
        // requests go out at about 0 and 70 ms, the pause after that ends at about 140 ms,
        // past the limit of 100 ms.
        for (const [label, cfg, flags, code, limitMs] of [
            ['the scan limit', { scanMs: 100, maxMs: 3000 }, () => PENDING, 'ARENA_NOT_READY', 100],
            ['the total limit', { scanMs: 30, maxMs: 100 }, () => SWEEP, 'ARENA_NOT_READY', 100]
        ]) {
            const ctl = bootController(INFO_BOOT_FLAG_NO_HEALTH, flags);
            const { session, seen, port } = setup(ctl, Object.assign({ pollMs: 40 }, cfg));
            const pause = session._bootSleep.bind(session);
            session._bootSleep = (gate, ms) => pause(gate, ms + 30);
            const c = await settle(session.connect());
            await sleep(80);
            const done = doneOf(seen);
            check(
                'late timer, ' + label + ': the gate ended there, refused',
                [c.code, done && done.outcome, done && done.limitMs],
                [code, 'timeout', limitMs]
            );
            check('late timer, ' + label + ': no request after it', ctl.opsHex(), 'c2 d1 d1');
            check('late timer, ' + label + ': the port is closed', port.closes, 1);
        }
        {
            // The silence limit between requests: the controller answered, then every write
            // fails at once (nothing is under way to run out). Asked before each request.
            const ctl = bootController(INFO_BOOT_FLAG_NO_HEALTH, () => PENDING);
            const write = ctl.write.bind(ctl);
            const tries = [];
            ctl.write = async (b) => {
                tries.push(b[1]);
                if (tries.length > 2) throw new Error('the write failed (test)');
                return write(b);
            };
            const { session, seen, port } = setup(ctl, {
                silenceMs: 100,
                pollMs: 40,
                scanMs: 3000,
                maxMs: 3000
            });
            const pause = session._bootSleep.bind(session);
            session._bootSleep = (gate, ms) => pause(gate, ms + 30);
            const t0 = Date.now();
            const c = await settle(session.connect());
            const took = Date.now() - t0;
            await sleep(80);
            const done = doneOf(seen);
            check(
                'late timer, the silence limit: heard, then nothing for the silence time: "no reply"',
                [c.code, done && done.outcome, done && done.timedOut],
                ['ARENA_NO_REPLY', 'no_reply', true]
            );
            check(
                'late timer, the silence limit: no request after it (c2, d1, one d1 that failed)',
                tries.map(hex2).join(' '),
                'c2 d1 d1'
            );
            checkBool(
                'late timer, the silence limit: ended at the limit, not at the total',
                took < 400,
                took + ' ms'
            );
            check('late timer, the silence limit: the port is closed', port.closes, 1);
        }
        {
            // The backstop of a request that never settles follows the request's own time
            // (here the silence time), not the total limit.
            class StuckPoll extends ArenaLink {
                send(bytes, opts) {
                    if (bytes[1] === 0xd1) return new Promise(() => {});
                    return super.send(bytes, opts);
                }
            }
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            const { session, seen } = setup(
                ctl,
                { silenceMs: 80, graceMs: 40, backstopMs: 30, scanMs: 3000, maxMs: 3000 },
                { LinkClass: StuckPoll }
            );
            const t0 = Date.now();
            const c = await settle(session.connect());
            const took = Date.now() - t0;
            const done = doneOf(seen);
            check(
                'backstop of a stuck request: "no reply" after the silence time + grace + backstop',
                [c.code, done && done.outcome, done && done.timedOut],
                ['ARENA_NO_REPLY', 'no_reply', true]
            );
            checkBool('…not at the total limit', took >= 140 && took < 450, took + ' ms');
        }
    }

    console.log('\n=== (d) without bit 12 connect() is as before ===');
    for (const [label, info] of [
        ['feature bitmap without bit 12', INFO_NO_FLAG],
        ['firmware before the feature bitmap', INFO_OLD]
    ]) {
        const ctl = bootController(info, () => PENDING);
        const { session, seen } = setup(ctl);
        await session.connect();
        const done = doneOf(seen);
        check(label + ': outcome', done && [done.outcome, done.waited], ['not_needed', false]);
        check(
            label + ': connected, one state event',
            [session.connected, seen.states],
            [true, [[true, false]]]
        );
        const p1 = await settle(session.send(Wire.encodeGetFileCount()));
        const p2 = await settle(session.send(Wire.encodeGetPatternInfo(1), { background: true }));
        check(label + ': commands are answered', [p1.ok, p2.ok], [true, true]);
        check(label + ': no poll, the commands follow the feature read', ctl.opsHex(), 'c2 80 88');
        checkBool(
            label + ': no event asked for the dialog',
            seen.boot.every((e) => e.phase !== 'waiting')
        );
        checkBool(
            label + ': connected within a few ms',
            done.elapsedMs < 50,
            done.elapsedMs + ' ms'
        );
        check(
            label + ': bootGateResult is not "ready"',
            session.bootGateResult.outcome,
            'not_needed'
        );
        await session.disconnect();
    }
    {
        // A page that never enables the gate (arena_console.html, the designer): unchanged.
        const ctl = bootController(INFO_BOOT_FLAG, () => PENDING);
        const { session, seen } = setup(ctl, false);
        const p = session.connect();
        check('gate off: never "starting"', session.starting, false);
        await p;
        check(
            'gate off: connected, one state event, no gate request, no bootwait event',
            [session.connected, seen.states, ctl.opsHex(), seen.boot],
            [true, [[true, false]], '', []]
        );
        check('gate off: no gate result', session.bootGateResult, null);
        const r = await settle(session.send(Wire.encodeGetFileCount()));
        checkBool('gate off: a command is answered', r.ok);
        check('gate off: wire', ctl.opsHex(), '80');
        await session.disconnect();
    }

    console.log('\n=== (d2) a feature read that cannot be read is asked again ===');
    {
        // ok status, version, capability, MAC, then a bitmap that says 2 bytes and has 1.
        const cutPayload = [2, 0x80, 1, 2, 3, 4, 5, 6, 2, 0x01];
        const INFO_CUT = [cutPayload.length + 2, 0x00, 0xc2].concat(cutPayload);
        // ok status, version, capability, and a MAC that was cut (payload of 3 to 7 bytes).
        const short = (n) => [n + 2, 0x00, 0xc2].concat([2, 0x80, 1, 2, 3, 4, 5].slice(0, n));
        for (const [label, bad] of [
            ['an error reply to the feature read', INFO_ERROR],
            ['a feature bitmap that was cut', INFO_CUT],
            ['a payload of 3 bytes', short(3)],
            ['a payload of 7 bytes', short(7)]
        ]) {
            // Three replies that cannot be read, then the real one: the gate runs as for any
            // firmware with bit 12. (Before: the first one ended the gate as "old firmware".)
            const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 2 ? PENDING : VALID));
            const answer = ctl.answer;
            ctl.answer = (bytes, n) => (bytes[1] === 0xc2 && n < 3 ? bad : answer(bytes, n));
            const { session, seen } = setup(ctl);
            const pConnect = settle(session.connect());
            await waitFor(ctl, () => ctl.count(0xc2) >= 2, 'the second feature read');
            const early = await settle(session.runTrial(trial()));
            check(
                label + ': not connected, and a run is refused meanwhile',
                [session.connected, session.starting, early.code],
                [false, true, 'ARENA_STARTING_UP']
            );
            const c = await pConnect;
            const done = doneOf(seen);
            check(
                label + ': the gate went on to its polls and ended "ready"',
                [c.ok, done && done.outcome, done && done.waited],
                [true, 'ready', true]
            );
            check(label + ': wire', ctl.opsHex(), 'c2 c2 c2 c2 d1 d1 d1');
            check(
                label + ': each bad reply is an observation for the dialog',
                statuses(seen).slice(0, 3),
                ['bad_reply', 'bad_reply', 'bad_reply']
            );
            checkBool(
                label + ': never connected before the gate ended',
                seen.boot.every((e) => e.phase === 'done' || !e.connectedThen)
            );
            check(
                label + ': one trace line for the bad replies',
                seen.logs.filter((m) => /an answer that could not be read/.test(m)).length,
                1
            );
            await session.disconnect();
        }
        {
            // A payload too short for the MAC, at every poll: never "old firmware". The
            // gate ends at its limit, not connected; a whole reply at the next connect()
            // connects.
            const state = { info: [5, 0x00, 0xc2, 2, 0x80, 1] };
            const ctl = new FakeController((bytes) =>
                bytes[1] === 0xc2 ? state.info : [2, 0, bytes[1]]
            );
            const { session, seen } = setup(ctl, { maxMs: 100 });
            const c = await settle(session.connect());
            check(
                'a short payload at every read: the limit, not "not_needed"',
                [c.ok, c.code, doneOf(seen).outcome, session.connected],
                [false, 'ARENA_NOT_READY', 'timeout', false]
            );
            checkBool(
                '…nothing but feature reads on the wire',
                /^c2( c2)+$/.test(ctl.opsHex()),
                ctl.opsHex()
            );
            state.info = INFO_NO_FLAG;
            ctl.reader = new FakeReader(); // the port's stream of the next open
            const again = await settle(session.connect());
            checkBool(
                '…connected at the first whole reply of the next connect()',
                again.ok && session.connected,
                again.error
            );
            await session.disconnect();
        }
        {
            // Firmware without the feature is still connected at its first reply that decodes.
            const ctl = bootController(INFO_OLD, () => PENDING);
            ctl.answer = (bytes, n) =>
                bytes[1] === 0xc2 ? (n < 1 ? INFO_ERROR : INFO_OLD) : [2, 0, bytes[1]];
            const { session, seen } = setup(ctl);
            await session.connect();
            check(
                'an error reply, then old firmware: "not_needed" at the reply that decodes',
                [doneOf(seen).outcome, ctl.opsHex()],
                ['not_needed', 'c2 c2']
            );
            await session.disconnect();
        }
        {
            // Never a reply that decodes: the time limit, as for any controller that answers
            // but never says "ready". No command reaches the port before it.
            const ctl = bootController(INFO_ERROR, () => VALID);
            const { session, seen } = setup(ctl, { maxMs: 150 });
            const t0 = Date.now();
            const pConnect = settle(session.connect());
            await sleep(60);
            const early = await settle(session.runTrial(trial()));
            check(
                'error replies only: still starting after 60 ms, a run is refused',
                [session.connected, early.code],
                [false, 'ARENA_STARTING_UP']
            );
            const c = await pConnect;
            const done = doneOf(seen);
            check(
                'error replies only: ends at the time limit, not connected',
                [c.ok, c.code, done.outcome, session.connected],
                [false, 'ARENA_NOT_READY', 'timeout', false]
            );
            checkBool('…and not before it', Date.now() - t0 >= 140, Date.now() - t0 + ' ms');
            checkBool(
                'error replies only: nothing but feature reads on the wire',
                /^c2( c2)+$/.test(ctl.opsHex()),
                ctl.opsHex()
            );
            check('error replies only: no gate result is kept', session.bootGateResult, null);
        }
    }

    console.log('\n=== (k) run and STOP order, with the real runner ===');
    for (const gate of [false, null]) {
        const label = gate === false ? 'gate off' : 'gate on, after ready';
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session } = setup(ctl, gate);
        await session.connect();
        const wireFrom = (n) => ctl.ops.slice(n).map(hex2).join(' ');
        // A trial, and its STOP in the same turn (Run then Stop, or a run that is replaced).
        let at = ctl.ops.length;
        const pRun = settle(session.runTrial(trial()));
        check(label + ': the trial is with the runner in the same turn', session.running, true);
        const pStop = settle(session.stop());
        const [run, stop] = await Promise.all([pRun, pStop]);
        checkBool(label + ': the trial and the STOP were both answered', run.ok && stop.ok);
        check(label + ': on the wire the trial comes BEFORE its STOP', wireFrom(at), '08 30');
        check(label + ': stopped', session.running, false);
        await sleep(30);
        check(label + ': nothing follows the STOP', wireFrom(at), '08 30');
        // A sequence, stopped in the same turn and a little later.
        for (const delay of [0, 20]) {
            at = ctl.ops.length;
            const pSeq = settle(session.runSequence(sequence()));
            check(
                label + ': the sequence is with the runner in the same turn',
                session.running,
                true
            );
            if (delay) await sleep(delay);
            const st = await settle(session.stop());
            const sum = await pSeq;
            await sleep(30);
            const ops = ctl.ops.slice(at);
            const firstStop = ops.indexOf(0x30);
            checkBool(
                label + ': sequence stopped after ' + delay + ' ms: aborted, not running',
                st.ok && sum.ok && sum.value.aborted === true && !session.running,
                JSON.stringify(sum.value || sum.error)
            );
            checkBool(
                label + ': sequence stopped after ' + delay + ' ms: no trial starts after the STOP',
                firstStop >= 0 && ops.indexOf(0x08, firstStop) < 0,
                wireFrom(at)
            );
            if (delay) {
                checkBool(
                    label + ': the sequence had started its trial before the STOP',
                    ops.indexOf(0x08) >= 0 && ops.indexOf(0x08) < firstStop,
                    wireFrom(at)
                );
            }
        }
        await session.disconnect();
    }
    {
        // A run asked for while the controller starts up: refused, and it does not start
        // when the gate ends (the old hold queue started it AFTER a STOP: `30 08`).
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 4 ? PENDING : VALID));
        const { session } = setup(ctl);
        const pConnect = settle(session.connect());
        await waitFor(ctl, () => ctl.count(0xd1) >= 1, 'the first poll');
        const run = await settle(session.runTrial(trial()));
        const stop = await settle(session.stop());
        const seq = await settle(session.runSequence(sequence({ bridgeRequired: true })));
        check(
            'while starting: run refused, STOP fine, sequence refused',
            [run.code, stop.ok, seq.code],
            ['ARENA_STARTING_UP', true, 'ARENA_STARTING_UP']
        );
        checkBool('while starting: connect() resolves', (await pConnect).ok);
        await sleep(40);
        checkBool(
            'while starting: nothing but the gate requests reached the port, then or later',
            /^c2( d1)+$/.test(ctl.opsHex()) && !startAfterStop(ctl),
            ctl.opsHex()
        );
        check('while starting: no run is active afterwards', session.running, false);
        // The page asks again once connect() has resolved: that run is a normal one.
        const at = ctl.ops.length;
        const again = await settle(session.runTrial(trial()));
        await session.stop();
        check(
            'a run after connect() resolved: trial, then STOP',
            [again.ok, ctl.ops.slice(at).map(hex2).join(' ')],
            [true, '08 30']
        );
        await session.disconnect();
    }
    {
        // A subscriber to the link's "-- connected" trace line (it is emitted when the port
        // opens, before any gate request) that sends at once.
        for (const how of ['connect', 'reconnect']) {
            const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 2 ? PENDING : VALID));
            const { session } = setup(ctl);
            const early = [];
            let sawSession = null;
            session.on('log', (m) => {
                if (!/^-- (re)?connected/.test(m)) return;
                sawSession = [session.connected, session.starting, ctl.opsHex()];
                early.push(settle(session.send(Wire.encodeAllOn())));
                early.push(settle(session.sendBulkRead(Wire.encodeGetPatternFile(1))));
                early.push(settle(session.runTrial(trial())));
            });
            if (how === 'connect') await session.connect();
            else await session.reconnect({ timeoutMs: 300, pollMs: 5 });
            check(
                how + '(): at "-- connected" the session is starting and the wire is empty',
                sawSession,
                [false, true, '']
            );
            const codes = (await Promise.all(early)).map((r) => r.code);
            checkBool(
                how + '(): what that subscriber sent was refused',
                codes.length >= 3 && codes.every((c) => c === 'ARENA_STARTING_UP'),
                codes.join(',')
            );
            await sleep(20);
            check(
                how + '(): the probe is the first byte on the wire, then only polls',
                ctl.opsHex(),
                'c2 d1 d1 d1'
            );
            await session.disconnect();
        }
    }

    console.log('\n=== (e) disconnect() and a lost port cancel a pending connect() ===');
    {
        let ready = false;
        const ctl = bootController(INFO_BOOT_FLAG, () => (ready ? VALID : PENDING));
        const { session, seen, port } = setup(ctl);
        const pConnect = settle(session.connect());
        await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
        await session.disconnect(); // the dialog's Disconnect button
        const c = await pConnect;
        checkBool(
            'user disconnect: connect() rejects with the cancel code',
            !c.ok && c.code === 'ARENA_CONNECT_CANCELLED' && /cancelled/.test(c.error),
            c.error
        );
        const done = doneOf(seen);
        check('user disconnect: the done event', done && [done.outcome, done.code], [
            'cancelled',
            'ARENA_CONNECT_CANCELLED'
        ]);
        check(
            'user disconnect: the port is closed',
            [session._link.connected, port.closes, session.connected, session.starting],
            [false, 1, false, false]
        );
        check(
            'user disconnect: no wait, no result kept',
            [session.bootWait, session.bootGateResult],
            [null, null]
        );
        const n = ctl.ops.length;
        await sleep(60);
        check('user disconnect: no byte after it', ctl.ops.length, n);
        checkBool(
            'user disconnect: only gate requests were ever written',
            /^c2( d1)+$/.test(ctl.opsHex()),
            ctl.opsHex()
        );
        check('user disconnect: one voluntary disconnect event', seen.disconnects, [
            { involuntary: false }
        ]);
        checkBool(
            'user disconnect: never "connected" at a state event',
            seen.states.length >= 1 && seen.states.every((s) => !s[0]),
            JSON.stringify(seen.states)
        );
        // Connecting again is a new connection, with its own gate.
        ctl.reader = new FakeReader();
        ready = true;
        const again = await settle(session.connect());
        check(
            'user disconnect: connecting again works, with a second gate',
            [again.ok, session.connected, ctl.count(0xc2), session.bootGateResult.outcome],
            [true, true, 2, 'ready']
        );
        await session.disconnect();
    }
    {
        // The port takes 15 ms to close (the reader's cancel is asynchronous) and the
        // writer is there all that time. Nothing may reach the port meanwhile, and
        // connect() rejects only when the port is closed (its caller may connect again).
        const ctl = bootController(INFO_BOOT_FLAG, () => PENDING);
        ctl.reader.cancelDelayMs = 15;
        const { session } = setup(ctl);
        let closedAtReject = null;
        const pConnect = settle(session.connect()).then((r) => {
            closedAtReject = ctl.reader.canceled;
            return r;
        });
        await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
        const before = ctl.opsHex();
        const closing = session.disconnect();
        const late = settle(session.send(Wire.encodeAllOn())); // sent while the port closes
        const lateBulk = settle(session.sendBulkRead(Wire.encodeGetPatternFile(1)));
        const lateRun = settle(session.runTrial(trial()));
        await closing;
        const c = await pConnect;
        check(
            'slow close: connect() rejects with the cancel code, after the port is closed',
            [c.code, closedAtReject],
            ['ARENA_CONNECT_CANCELLED', true]
        );
        const l = await late;
        checkBool(
            'slow close: a send made while the port is closing is rejected',
            !l.ok && /not connected/.test(l.error),
            l.error
        );
        const b = await lateBulk;
        checkBool('slow close: so is a bulk read', !b.ok && /not connected/.test(b.error), b.error);
        const run = await lateRun;
        checkBool('slow close: and a run', !run.ok && !session.running, run.error);
        await sleep(40);
        check('slow close: no byte reached the port after Disconnect', ctl.opsHex(), before);
        checkBool(
            'slow close: only gate requests were ever written',
            /^c2( d1)+$/.test(ctl.opsHex()),
            ctl.opsHex()
        );
    }
    {
        const ctl = bootController(INFO_BOOT_FLAG, () => PENDING);
        const { session, seen } = setup(ctl);
        const pConnect = settle(session.connect());
        await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
        ctl.reader.fail(new Error('device lost')); // the port goes away
        const c = await pConnect;
        checkBool(
            'port lost: connect() rejects with ARENA_CONNECTION_LOST',
            !c.ok && c.code === 'ARENA_CONNECTION_LOST',
            c.error
        );
        const done = doneOf(seen);
        check('port lost: the done event', done && [done.outcome, done.code], [
            'cancelled',
            'ARENA_CONNECTION_LOST'
        ]);
        check(
            'port lost: not connected, not starting',
            [session.connected, session.starting],
            [false, false]
        );
        check('port lost: an involuntary disconnect event', seen.disconnects, [
            { involuntary: true }
        ]);
        const n = ctl.ops.length;
        await sleep(60);
        check('port lost: no request afterwards', ctl.ops.length, n);
    }
    {
        // disconnect() while the port is still being opened: the port is closed again as
        // soon as it is open, the session stays "starting" until then, and a subscriber
        // to "-- connected" cannot send in between.
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, seen, port } = setup(ctl);
        port.openDelayMs = 40;
        const early = [];
        session.on('log', (m) => {
            if (/^-- connected/.test(m)) early.push(settle(session.send(Wire.encodeAllOn())));
        });
        const pConnect = settle(session.connect());
        await sleep(10);
        await session.disconnect();
        check(
            'disconnect while opening: still starting until that port is closed',
            [session.starting, session.connected],
            [true, false]
        );
        const c = await pConnect;
        check(
            'disconnect while opening: connect() rejects with the cancel code',
            c.code,
            'ARENA_CONNECT_CANCELLED'
        );
        check(
            'disconnect while opening: the port was opened and closed again',
            [port.opens, port.closes, session._link.connected],
            [1, 1, false]
        );
        const e = early.length === 1 ? await early[0] : null;
        checkBool(
            'disconnect while opening: the "-- connected" subscriber was refused',
            !!e && !e.ok && e.code === 'ARENA_STARTING_UP',
            e && e.error
        );
        await sleep(20);
        check('disconnect while opening: nothing was written', ctl.opsHex(), '');
        check(
            'disconnect while opening: not starting, not connected afterwards',
            [session.starting, session.connected],
            [false, false]
        );
        checkBool(
            'disconnect while opening: never "connected" at a state event',
            seen.states.every((s) => !s[0]) && seen.states[seen.states.length - 1][1] === false,
            JSON.stringify(seen.states)
        );
    }
    {
        // The port cannot be opened (busy, unplugged): connect() fails as before and the
        // session is not left "starting".
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, seen, port } = setup(ctl);
        port.dead = true;
        const c = await settle(session.connect());
        checkBool(
            "open fails: connect() rejects with the port's own error",
            !c.ok && /port is gone/.test(c.error) && c.code === undefined,
            c.error
        );
        check(
            'open fails: not starting, not connected, no gate event',
            [session.starting, session.connected, seen.boot],
            [false, false, []]
        );
        check('open fails: one state event', seen.states, [[false, false]]);
        port.dead = false;
        const again = await settle(session.connect());
        check('open fails: a later connect() works', [again.ok, session.connected], [true, true]);
        await session.disconnect();
    }

    console.log('\n=== (e2) reconnect() after a reset waits again ===');
    {
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, seen, port, granted } = setup(ctl);
        await session.connect();
        ctl.reader.fail(new Error('device reset')); // the controller re-enumerates
        await sleep(5);
        check('link dropped', session.connected, false);
        port.dead = true;
        const ctl2 = bootController(INFO_BOOT_FLAG, (n) => (n < 2 ? PENDING : VALID));
        granted.push(new FakePort(ctl2));
        seen.boot.length = 0;
        let resolved = false;
        const pRe = settle(
            session.reconnect({ timeoutMs: 500, pollMs: 5 }).then((p) => {
                resolved = true;
                return p;
            })
        );
        await waitFor(ctl2, () => ctl2.count(0xd1) >= 1, 'the first poll on the new port');
        check(
            'reconnect() is pending while the controller starts up',
            [resolved, session.connected, session.starting],
            [false, false, true]
        );
        const r = await pRe;
        checkBool(
            'reconnect() resolves with the new port',
            r.ok && r.value === granted[1],
            r.error
        );
        const done = doneOf(seen);
        check('outcome', done && [done.outcome, done.waited], ['ready', true]);
        check('wire on the new port', ctl2.opsHex(), 'c2 d1 d1 d1');
        check('the result is there for the post-mortem', session.bootGateResult.outcome, 'ready');
        await session.disconnect();
    }

    console.log('\n=== (e3) an automatic reconnect names its controller ===');
    {
        // The unit of bootController's INFO_BOOT_FLAG, and another one on the same bench.
        const MAC_A = '01:02:03:04:05:06';
        const otherInfo = [2, 0x80, 0x0a, 0x0b, 0x0c, 0x0d, 0x0e, 0x0f, 2, 0x01, 0x10];
        const INFO_OTHER = [otherInfo.length + 2, 0x00, 0xc2].concat(otherInfo);
        const MAC_B = '0A:0B:0C:0D:0E:0F';
        // The first controller is connected, resets and never comes back; `second` is the
        // one a reconnect finds among the granted ports.
        const swapped = async (secondInfo, gateOpts) => {
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            const s = setup(ctl, gateOpts);
            await s.session.connect();
            ctl.reader.fail(new Error('device reset'));
            await sleep(5);
            s.port.dead = true;
            s.ctl2 = bootController(secondInfo, () => VALID);
            s.port2 = new FakePort(s.ctl2);
            s.granted.push(s.port2);
            s.seen.boot.length = 0;
            s.seen.states.length = 0;
            s.seen.disconnects.length = 0;
            // A subscriber that initializes the controller as soon as the session says
            // "connected" (as the Studio's pages do).
            s.initialized = 0;
            s.session.on('state', () => {
                if (!s.session.connected) return;
                s.initialized++;
                s.session.send(Wire.encodeSetAoVoltage(0)).catch(() => {});
            });
            return s;
        };
        for (const [label, info, expectMac, found] of [
            ['another controller', INFO_OTHER, MAC_A, 'MAC ' + MAC_B],
            ['a controller that reports no MAC', INFO_OLD, MAC_A, 'it reports no MAC']
        ]) {
            const s = await swapped(info);
            const { session, seen, ctl2, port2 } = s;
            const r = await settle(session.reconnect({ timeoutMs: 500, pollMs: 5, expectMac }));
            await sleep(30);
            check(
                label + ': reconnect() REJECTS with ARENA_WRONG_CONTROLLER',
                [r.ok, r.code],
                [false, 'ARENA_WRONG_CONTROLLER']
            );
            checkBool(
                label + ': the message names what was found and what was expected',
                r.error ===
                    'This is not the controller that was connected (' +
                        found +
                        ', expected ' +
                        MAC_A +
                        '), so the connection was closed.',
                r.error
            );
            const done = doneOf(seen);
            check(
                label + ': the done event',
                done && [done.outcome, done.code, done.expectedMac, done.connectedThen],
                ['wrong_controller', 'ARENA_WRONG_CONTROLLER', MAC_A, false]
            );
            // (Two closes: reconnect() closes a candidate port before it opens it.)
            check(
                label + ': only GET_CONTROLLER_INFO was written to it, and its port is closed',
                [ctl2.opsHex(), port2.opens, port2.closes, session._link.connected],
                ['c2', 1, 2, false]
            );
            check(
                label + ': never connected, nothing initialized, no result, no disconnect event',
                [
                    seen.states.some((st) => st[0]),
                    s.initialized,
                    session.connected,
                    session.starting,
                    session.bootGateResult,
                    seen.disconnects
                ],
                [false, 0, false, false, null, []]
            );
            check(
                label + ': one trace line says so',
                seen.logs.filter((m) => /another controller answered/.test(m)).length,
                1
            );
            // A connect that names no controller connects to what is there (the first
            // port is unplugged by now: one granted port is left).
            s.granted.splice(0, 1);
            ctl2.reader = new FakeReader();
            const again = await settle(session.reconnect({ timeoutMs: 500, pollMs: 5 }));
            check(
                label + ': a connect that names no MAC connects to it, as before',
                [again.ok, session.connected, s.initialized > 0],
                [true, true, true]
            );
            await session.disconnect();
        }
        {
            // The same controller comes back: connected. The MAC may be written in lower case.
            for (const expectMac of [MAC_B, MAC_B.toLowerCase()]) {
                const s = await swapped(INFO_OTHER);
                const r = await settle(
                    s.session.reconnect({ timeoutMs: 500, pollMs: 5, expectMac })
                );
                check(
                    'the expected controller (' + expectMac + '): connected',
                    [r.ok, s.session.connected, s.session.bootGateResult.outcome, s.ctl2.opsHex()],
                    [true, true, 'ready', 'c2 d1 a0']
                );
                await s.session.disconnect();
            }
        }
        {
            // connect() takes the same option (the port chooser, then the same gate).
            const ctl = bootController(INFO_OTHER, () => VALID);
            const { session, port } = setup(ctl);
            const c = await settle(session.connect({ expectMac: MAC_A }));
            check(
                'connect() with another MAC: refused, the port closed, only 0xC2 written',
                [c.code, session.connected, port.closes, ctl.opsHex()],
                ['ARENA_WRONG_CONTROLLER', false, 1, 'c2']
            );
        }
        {
            // The real post-mortem's reset experiment against the real session: the
            // controller is reset, another unit comes back on the granted ports.
            const s = await swapped(INFO_OTHER);
            const { session, ctl2, port2 } = s;
            ctl2.reader = new FakeReader();
            const said = [];
            const pm = PM.createPostmortem({
                session,
                wire: Wire,
                log: (m) => said.push(m),
                opts: { resetSettleMs: 5, reconnectTimeoutMs: 500 }
            });
            const out = await pm.resetAndReconnect({ expectMac: MAC_A, skipReset: true });
            await sleep(30);
            check(
                'post-mortem, another controller came back: not reconnected, identity not ok',
                [out.reconnected, out.reconnectCode, out.identityOk],
                [false, 'ARENA_WRONG_CONTROLLER', false]
            );
            checkBool(
                'post-mortem: the mismatch is in the record and in the log',
                /MAC 0A:0B:0C:0D:0E:0F, expected 01:02:03:04:05:06/.test(out.identityError) &&
                    said.some((m) => /This is not the controller that was connected/.test(m)),
                out.identityError
            );
            check(
                'post-mortem: nothing but GET_CONTROLLER_INFO was written to that controller',
                [ctl2.opsHex(), port2.opens, port2.closes, s.initialized, session.connected],
                ['c2', 1, 2, 0, false]
            );
        }
        {
            // Without the gate the session does not ask (the post-mortem's own check after
            // the reconnect is what is left there).
            const s = await swapped(INFO_OTHER, false);
            const r = await settle(
                s.session.reconnect({ timeoutMs: 500, pollMs: 5, expectMac: MAC_A })
            );
            check(
                'gate off: expectMac is not looked at',
                [r.ok, s.session.connected],
                [true, true]
            );
            await s.session.disconnect();
        }
    }

    console.log('\n=== (j) one gate per connection ===');
    {
        // reconnect() on a link that is connected already (a recovery that finds the link
        // up): no second gate, nothing on the wire, and a run in progress is not touched.
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 2 ? PENDING : VALID));
        const { session, seen, port } = setup(ctl);
        await session.connect();
        await session.runTrial(trial());
        const wire0 = ctl.opsHex();
        const boot0 = seen.boot.length;
        const res0 = session.bootGateResult;
        const p = session.reconnect({ timeoutMs: 200, pollMs: 5 });
        check(
            'redundant reconnect(): not "starting"',
            [session.starting, session.connected],
            [false, true]
        );
        const r = await settle(p);
        checkBool(
            'redundant reconnect(): resolves with the port',
            r.ok && r.value === port,
            r.error
        );
        await sleep(30);
        check(
            'redundant reconnect(): no gate request, no gate event, the same result, the run goes on',
            [ctl.opsHex(), seen.boot.length, session.bootGateResult === res0, session.running],
            [wire0, boot0, true, true]
        );
        await session.stop();
        await session.disconnect();
    }
    {
        // connect() / reconnect() again WHILE the controller starts up: they join the one in
        // progress (the old gate was cancelled and restarted by a redundant reconnect).
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 4 ? PENDING : VALID));
        const { session, seen } = setup(ctl);
        const p1 = settle(session.connect());
        await waitFor(ctl, () => ctl.count(0xd1) >= 1, 'the first poll');
        const early = [];
        const p2 = settle(session.reconnect({ timeoutMs: 200, pollMs: 5 }));
        const p3 = settle(session.connect());
        p2.then(() => early.push(session.starting));
        p3.then(() => early.push(session.starting));
        await sleep(15);
        check(
            'while starting: still one gate, and the second and third call are pending too',
            [session.starting, ctl.count(0xc2), early],
            [true, 1, []]
        );
        const rs = await Promise.all([p1, p2, p3]);
        check(
            'while starting: all three resolve when the one gate ends',
            rs.map((r) => r.ok),
            [true, true, true]
        );
        check(
            'while starting: one feature read, one probe event, one done event',
            [
                ctl.count(0xc2),
                seen.boot.filter((e) => e.phase === 'probe').length,
                seen.boot.filter((e) => e.phase === 'done').length
            ],
            [1, 1, 1]
        );
        check('while starting: wire', ctl.opsHex(), 'c2 d1 d1 d1 d1 d1');
        // A genuinely new connection gets a gate of its own.
        await session.disconnect();
        ctl.reader = new FakeReader();
        await session.connect();
        check('a new connection: a second gate', [ctl.count(0xc2), session.connected], [2, true]);
        await session.disconnect();
    }

    console.log('\n=== (g) a controller that answers nothing at first ===');
    {
        // After a reset the USB port appears seconds before the controller answers anything
        // (10-10: port at 0.7 s uptime, first answer at 6.2 s). Here: silent for 250 ms.
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 2 ? PENDING : VALID));
        ctl.block(250);
        const { session, seen } = setup(ctl, { slowReplyMs: 30 });
        const pConnect = settle(session.connect());
        await sleep(220); // the controller is still silent
        check(
            'during the silence: the dialog event, status "no answer yet"',
            seen.boot.filter((e) => e.phase === 'waiting').map((e) => [e.status, e.waited]),
            [['no_reply', true]]
        );
        check(
            '…connect() is still pending',
            [session.starting, session.connected, session.bootWait.waited],
            [true, false, true]
        );
        check('…and only the feature read is on the wire', ctl.opsHex(), 'c2');
        const c = await pConnect;
        const done = doneOf(seen);
        check('outcome', [c.ok, done && done.outcome, done && done.waited], [true, 'ready', true]);
        const r = await Promise.all([
            settle(session.send(Wire.encodeGetFileCount(), { timeoutMs: 100 })),
            settle(session.send(Wire.encodeGetPatternInfo(1), { timeoutMs: 100 }))
        ]);
        check(
            'commands after connect() are answered in time',
            r.map((x) => x.ok && x.value[2]),
            [0x80, 0x88]
        );
        check('wire', ctl.opsHex(), 'c2 d1 d1 d1 80 88');
        check('no error events', seen.errors, []);
        check('no timeout, so no late reply', noise(seen), []);
        check(
            'the trace says why the page is not connected yet',
            seen.logs.filter((m) => /is starting up/.test(m)),
            ['-- controller is starting up, not connected until it is ready: no answer yet']
        );
        await session.disconnect();
    }
    for (const [label, info] of [
        ['feature bitmap without bit 12', INFO_NO_FLAG],
        ['firmware before the feature bitmap', INFO_OLD]
    ]) {
        // Any firmware is silent after a reset: the dialog shows for it too, and connect()
        // resolves once the feature read is answered.
        const ctl = bootController(info, () => PENDING);
        ctl.block(150);
        const { session, seen } = setup(ctl, { slowReplyMs: 30 });
        const pConnect = settle(session.connect());
        await sleep(100);
        check(
            label + ', silent at first: the dialog event during the silence',
            seen.boot.filter((e) => e.phase === 'waiting').map((e) => [e.status, e.waited]),
            [['no_reply', true]]
        );
        check(label + ': only the feature read is on the wire', ctl.opsHex(), 'c2');
        const c = await pConnect;
        const done = doneOf(seen);
        check(label + ': outcome', [c.ok, done.outcome, done.waited], [true, 'not_needed', true]);
        checkBool(
            label + ': connected when the answer came',
            done.elapsedMs >= 140 && done.elapsedMs < 300,
            done.elapsedMs + ' ms'
        );
        check(label + ': no poll', ctl.opsHex(), 'c2');
        check(
            label + ': bootGateResult is not "ready"',
            session.bootGateResult.outcome,
            'not_needed'
        );
        check(
            label + ': one trace line for the end of the wait',
            seen.logs.filter((m) => /controller answered after/.test(m)).length,
            1
        );
        await session.disconnect();
    }

    console.log(
        '\n=== (h) a display is running: its paused fingerprint sweep is not waited for ==='
    );
    {
        // A reconnect in the middle of a display: the boot scan has run, the fingerprint
        // sweep is paused for as long as the display runs, so FP_IN_PROGRESS never clears.
        const ctl = bootController(
            INFO_BOOT_FLAG,
            () => VALID | FP_BUSY,
            () => HEALTH_DISPLAY
        );
        const { session, seen } = setup(ctl);
        const c = await settle(session.connect());
        const done = doneOf(seen);
        check(
            'outcome',
            [c.ok, done && done.outcome, done && done.waited],
            [true, 'display_active', true]
        );
        check('one poll, one health read', ctl.opsHex(), 'c2 d1 ca');
        checkBool('connected at once, not at the time limit', done.elapsedMs < 200, done.elapsedMs);
        const r = await settle(session.send(Wire.encodeGetFileCount()));
        checkBool('a command after it gets its own reply', r.ok && r.value[2] === 0x80, r.error);
        check(
            'one log line says a display is running',
            seen.logs.filter((m) => /a display is running/.test(m)).length,
            1
        );
        checkBool(
            'no "never reported ready" line',
            !seen.logs.some((m) => /never reported/.test(m))
        );
        check(
            'bootGateResult is "display_active", not "ready"',
            session.bootGateResult.outcome,
            'display_active'
        );
        check('connected', [session.connected, session.bootWait], [true, null]);
        check('no error events', seen.errors, []);
        await session.disconnect();
    }
    {
        // Same flags, no display: the health read is asked ONCE and the gate waits for the
        // sweep (four polls with FP_IN_PROGRESS, then the ready one).
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 4 ? VALID | FP_BUSY : VALID));
        const { session, seen } = setup(ctl);
        await session.connect();
        const done = doneOf(seen);
        check('no display: outcome', done && [done.outcome, done.waited], ['ready', true]);
        check('no display: health was asked once', ctl.count(0xca), 1);
        check('no display: the gate waited for the sweep', ctl.opsHex(), 'c2 d1 ca d1 d1 d1 d1');
        checkBool(
            'no display: no "display is running" line',
            !seen.logs.some((m) => /a display is running/.test(m))
        );
        await session.disconnect();
    }
    for (const [label, bad] of [
        ['an error status', HEALTH_ERROR],
        ['a payload that is too short', HEALTH_SHORT]
    ]) {
        // A health reply that does not decode settles nothing: asked again at the next
        // such poll.
        const ctl = bootController(
            INFO_BOOT_FLAG,
            () => VALID | FP_BUSY,
            (n) => (n === 0 ? bad : HEALTH_DISPLAY)
        );
        const { session, seen } = setup(ctl);
        await session.connect();
        const done = doneOf(seen);
        check('health reply with ' + label + ': outcome', done && done.outcome, 'display_active');
        check(
            'health reply with ' + label + ': asked again at the next poll',
            ctl.opsHex(),
            'c2 d1 ca d1 ca'
        );
        check('health reply with ' + label + ': no error events', seen.errors, []);
        await session.disconnect();
    }
    {
        // Every health reply is bad and the sweep ends by itself: asked at each such poll.
        const ctl = bootController(
            INFO_BOOT_FLAG,
            (n) => (n < 3 ? VALID | FP_BUSY : VALID),
            () => HEALTH_ERROR
        );
        const { session, seen } = setup(ctl);
        await session.connect();
        check('health never decodes: outcome', doneOf(seen).outcome, 'ready');
        check('health never decodes: asked at each poll', ctl.opsHex(), 'c2 d1 ca d1 ca d1 ca d1');
        await session.disconnect();
    }
    {
        // The health read lands in a blocked stretch (150 ms): it is waited for, like a
        // poll, and no second one goes out meanwhile.
        const ctl = bootController(
            INFO_BOOT_FLAG,
            () => VALID | FP_BUSY,
            () => HEALTH_DISPLAY
        );
        ctl.onRequest = (op, n) => {
            if (op === 0xca && n === 0) ctl.block(150);
        };
        const { session, seen } = setup(ctl);
        const pConnect = settle(session.connect());
        await waitFor(ctl, () => ctl.count(0xca) >= 1, 'the health read');
        await sleep(90);
        check('health answered late: nothing else was sent meanwhile', ctl.opsHex(), 'c2 d1 ca');
        check('health answered late: connect() still pending', session.starting, true);
        await pConnect;
        check('health answered late: outcome', doneOf(seen).outcome, 'display_active');
        const r = await settle(session.send(Wire.encodeGetFileCount()));
        checkBool(
            'health answered late: the next command gets its own reply',
            r.ok && r.value[2] === 0x80,
            r.error
        );
        check('health answered late: wire order', ctl.opsHex(), 'c2 d1 ca 80');
        check('health answered late: nothing odd in the trace', noise(seen), []);
        await session.disconnect();
    }
    {
        // The scan is still pending: no health read (a display that runs has ended the
        // scan), and a display that is reported does not end a wait for the boot scan.
        const ctl = bootController(
            INFO_BOOT_FLAG,
            (n) => (n < 3 ? PENDING | FP_BUSY : VALID),
            () => HEALTH_DISPLAY
        );
        const { session, seen } = setup(ctl);
        await session.connect();
        check('scan pending: outcome', doneOf(seen).outcome, 'ready');
        check('scan pending: no health read', ctl.count(0xca), 0);
        await session.disconnect();
    }
    {
        // GET_HEALTH is never sent blind: without the capability bit the gate only waits.
        const ctl = bootController(
            INFO_BOOT_FLAG_NO_HEALTH,
            (n) => (n < 2 ? VALID | FP_BUSY : VALID),
            () => HEALTH_DISPLAY
        );
        const { session, seen } = setup(ctl);
        await session.connect();
        check('no health capability: outcome', doneOf(seen).outcome, 'ready');
        check('no health capability: no 0xCA on the wire', ctl.opsHex(), 'c2 d1 d1 d1');
        await session.disconnect();
    }
    for (const missing of ['encodeGetHealth', 'decodeHealth']) {
        // A wire module without the health pair (another generation): the check is skipped.
        const wire = Object.assign({}, Wire, { [missing]: undefined });
        const ctl = bootController(
            INFO_BOOT_FLAG,
            (n) => (n < 2 ? VALID | FP_BUSY : VALID),
            () => HEALTH_DISPLAY
        );
        const { session, seen } = setup(ctl, null, { wire });
        await session.connect();
        check('wire without ' + missing + ': outcome', doneOf(seen).outcome, 'ready');
        check('wire without ' + missing + ': no 0xCA on the wire', ctl.count(0xca), 0);
        await session.disconnect();
    }
    {
        // A sweep that never ends and no health reading: the time limit ends the wait.
        const ctl = bootController(INFO_BOOT_FLAG_NO_HEALTH, () => VALID | FP_BUSY);
        const { session, seen } = setup(ctl, { maxMs: 120 });
        const c = await settle(session.connect());
        check(
            'sweep never ends, no health: not connected at the time limit',
            [c.ok, c.code, doneOf(seen).outcome, session.connected],
            [false, 'ARENA_NOT_READY', 'timeout', false]
        );
    }

    console.log('\n=== (i) the trace: one line per change of status, none per poll ===');
    {
        const seq = [PENDING, PENDING, PENDING | FP_BUSY, VALID | FP_BUSY, VALID | FP_BUSY];
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < seq.length ? seq[n] : VALID));
        const { session, seen } = setup(ctl);
        await session.connect();
        check('outcome', doneOf(seen).outcome, 'ready');
        check('six polls went out', ctl.count(0xd1), 6);
        const hex = (f) => '0x' + f.toString(16).padStart(2, '0');
        check(
            'the gate lines: one per change of status, with the flags',
            seen.logs.filter((m) => /starting up|controller ready/.test(m)),
            [
                '-- controller is starting up, not connected until it is ready: ' +
                    'panel scan pending (inventory flags ' +
                    hex(PENDING) +
                    ')',
                '-- controller starting up: reading panel firmware (inventory flags ' +
                    hex(VALID | FP_BUSY) +
                    ')',
                seen.logs.find((m) => /controller ready after/.test(m))
            ]
        );
        // The link traces a request as "-> <hex>" and a reply as "  <- <hex>".
        const sent = seen.logs.filter((m) => /^->/.test(m));
        const got = seen.logs.filter((m) => /^\s+<-/.test(m));
        check('request lines: the feature read and the health read, no poll', sent.length, 2);
        check('reply lines: the same two', got.length, 2);
        // The Studio's log pane colors a line as sent / received when it holds "tx", "rx",
        // "->" or "<-": the gate's own lines must be neither.
        const own = seen.logs.filter((m) => /^-- (controller|a display|the |no answer)/.test(m));
        checkBool(
            'the gate lines are not taken for wire traffic by the log pane',
            own.length >= 3 &&
                !own.some((m) => /(^|\s)›|->|tx/i.test(m) || /(^|\s)‹|<-|rx/i.test(m)),
            own.join(' | ')
        );
        // A command after the gate is traced as before.
        const n = seen.logs.length;
        await session.send(Wire.encodeGetFileCount());
        check(
            'a later command is traced: one request line, one reply line',
            [
                seen.logs.slice(n).filter((m) => /^->/.test(m)).length,
                seen.logs.slice(n).filter((m) => /^\s+<-/.test(m)).length
            ],
            [1, 1]
        );
        await session.disconnect();
    }
    {
        // A poll answered with an error status is an answer: one line says so (the quiet
        // poll itself is not traced), and the gate goes on.
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 2 ? [2, 3, 0xd1] : VALID));
        const { session, seen } = setup(ctl);
        await session.connect();
        const done = doneOf(seen);
        check('error reply to a poll: outcome', done && [done.outcome, done.waited], [
            'ready',
            true
        ]);
        check('error reply to a poll: statuses', statuses(seen), ['bad_reply', 'bad_reply']);
        check(
            'error reply to a poll: one line, with the status',
            seen.logs.filter((m) => /could not be read/.test(m)),
            [
                '-- controller is starting up, not connected until it is ready: ' +
                    'an answer that could not be read (status 3)'
            ]
        );
        check('error reply to a poll: the gate went on polling', ctl.opsHex(), 'c2 d1 d1 d1');
        const lines = seen.logs.filter((m) => /^--/.test(m));
        checkBool(
            'error reply to a poll: its lines are not taken for wire traffic',
            !lines.some((m) => /(^|\s)›|->|tx/i.test(m) || /(^|\s)‹|<-|rx/i.test(m)),
            lines.join(' | ')
        );
        await session.disconnect();
    }
    {
        // The lines of the failed outcomes, for the same log pane rule.
        const ctl = new FakeController(() => null);
        const { session, seen } = setup(ctl, { maxMs: 60, graceMs: 30, slowReplyMs: 10 });
        await settle(session.connect());
        const lines = seen.logs.filter((m) => /^--/.test(m));
        checkBool(
            'no answer: its lines are not taken for wire traffic',
            lines.length >= 2 &&
                !lines.some((m) => /(^|\s)›|->|tx/i.test(m) || /(^|\s)‹|<-|rx/i.test(m)),
            lines.join(' | ')
        );
    }

    console.log('\n=== the output interlock (replay) ===');
    {
        const ctl = bootController(INFO_BOOT_FLAG, (n) => (n < 3 ? PENDING : VALID));
        const { session, seen } = setup(ctl);
        session.setOutputInhibited('replay');
        const c = await settle(session.connect());
        checkBool(
            'connect() under the interlock is refused as before, and nothing starts',
            !c.ok && c.code === 'ARENA_OUTPUT_INHIBITED' && !session.starting && !seen.boot.length,
            c.error
        );
        check('…nothing was written', ctl.opsHex(), '');
        session.setOutputInhibited(null);
        await session.connect();
        await session.disconnect();
    }

    console.log(
        '\n=== (m) the reply to a poll that Disconnect cancelled arrives on the next connection ==='
    );
    {
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        ctl.onRequest = (op, n) => {
            if (op === 0xd1 && n === 0) ctl.block(150); // the first poll lands in the scan
        };
        const { session, seen, port } = setup(ctl);
        const p1 = settle(session.connect());
        await waitFor(ctl, () => ctl.count(0xd1) >= 1, 'the first poll');
        await session.disconnect(); // the dialog's Disconnect button, the poll unanswered
        const c1 = await p1;
        checkBool(
            'the first connect() is cancelled',
            !c1.ok && c1.code === 'ARENA_CONNECT_CANCELLED',
            c1.error
        );
        // Connect again at once, on the same port. The controller is still in its scan: it
        // answers the OLD poll first, then the new feature read. The old reply has another
        // opcode than the request in flight: that request fails (desync) while the link
        // stays connected, so it is asked again after the pause, in which the reply to the
        // failed request arrives and is dropped (nobody waits for it).
        ctl.reader = new FakeReader();
        const c2 = await settle(session.connect());
        check(
            'the second connect() resolves: the mismatch is asked again, not taken for an answer',
            [c2.ok, session.connected, session._link.connected, session.starting],
            [true, true, true, false]
        );
        checkBool(
            '…the trace names the mismatch',
            seen.logs.some((m) => /could not be read \(.*0xd1.*0xc2.*desync/.test(m)),
            seen.logs.join(' | ')
        );
        check(
            '…ready, after a wait',
            [session.bootGateResult.outcome, session.bootGateResult.waited],
            ['ready', true]
        );
        check('wire: the feature read twice, then the poll', ctl.opsHex(), 'c2 d1 c2 c2 d1');
        check('the port was opened twice and closed once', [port.opens, port.closes], [2, 1]);
        const r = await settle(session.send(Wire.encodeGetFileCount(), { timeoutMs: 300 }));
        checkBool('a command after it gets its own reply', r.ok && r.value[2] === 0x80, r.error);
        await session.disconnect();
    }

    console.log('\n=== (n) a port that never finishes closing: connect() still settles ===');
    // The link gives a teardown 50 ms here (2 s as shipped).
    class QuickCloseLink extends ArenaLink {
        constructor(options) {
            super(Object.assign({}, options, { closeTimeoutMs: 50 }));
        }
    }
    for (const stuck of ['port.close()', 'reader.cancel()']) {
        for (const how of ['no answer', 'Disconnect']) {
            const label = stuck + ' never settles, ' + how;
            const ctl = new FakeController((bytes) => (bytes[1] === 0xc2 ? INFO_BOOT_FLAG : null));
            const { session, seen, port } = setup(
                ctl,
                { maxMs: 120, graceMs: 40, slowReplyMs: 20 },
                { LinkClass: QuickCloseLink }
            );
            if (stuck === 'port.close()') port.close = () => new Promise(() => {});
            else ctl.reader.cancel = () => new Promise(() => {});
            const t0 = Date.now();
            const pConnect = settle(session.connect());
            let d = null;
            if (how === 'Disconnect') {
                await waitFor(ctl, () => ctl.count(0xd1) >= 1, 'the first poll');
                d = await settle(session.disconnect());
            }
            const c = await pConnect;
            const took = Date.now() - t0;
            check(
                label + ': connect() rejects with its own code',
                [c.ok, c.code],
                [false, how === 'Disconnect' ? 'ARENA_CONNECT_CANCELLED' : 'ARENA_NO_REPLY']
            );
            checkBool(label + ': …within the close limit', took < 1000, took + ' ms');
            if (d) checkBool(label + ': disconnect() itself returns', d.ok, d.error);
            check(
                label + ': the session is neither connected nor starting',
                [session.connected, session.starting, session._link.connected],
                [false, false, false]
            );
            checkBool(
                label + ': the trace says that the port was given up',
                seen.logs.some((m) => /did not close within 50 ms/.test(m)),
                seen.logs.join(' | ')
            );
            // The same port again: refused at once (it never closed), and that settles too.
            const again = await settle(session.connect());
            checkBool(
                label + ': the port that never closed is refused, not waited for',
                !again.ok && /has not closed yet/.test(again.error) && !session.starting,
                again.error
            );
            // A newly chosen port: connect proceeds.
            const ctl2 = bootController(INFO_BOOT_FLAG, () => VALID);
            const port2 = new FakePort(ctl2);
            global.navigator.serial.requestPort = async () => port2;
            const c2 = await settle(session.connect());
            check(
                label + ': a later connect() with a newly chosen port is ready',
                [c2.ok, session.connected, ctl2.opsHex()],
                [true, true, 'c2 d1']
            );
            const r = await settle(session.send(Wire.encodeGetFileCount(), { timeoutMs: 300 }));
            checkBool(label + ': …and it answers a command', r.ok && r.value[2] === 0x80, r.error);
            await session.disconnect();
        }
    }

    console.log('\n=== (z) a serial read error while connected ===');
    for (const [name, message] of [
        ['BreakError', 'Break received'],
        ['NetworkError', 'The device has been lost.']
    ]) {
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const answer = ctl.answer;
        ctl.answer = (bytes, n) => (bytes[1] === 0x80 && n === 0 ? null : answer(bytes, n));
        const { session, seen, port } = setup(ctl);
        await session.connect();
        const inflight = settle(session.send(Wire.encodeGetFileCount(), { timeoutMs: 2000 }));
        const queued = settle(session.send(Wire.encodeStop()));
        await waitFor(ctl, () => ctl.count(0x80) >= 1, 'the request in flight');
        const before = ctl.opsHex();
        const err = new Error(message);
        err.name = name;
        ctl.reader.fail(err);
        const [ri, rq] = await Promise.all([inflight, queued]);
        check(
            name + ': the request in flight and the queued STOP are rejected',
            [ri.ok, rq.ok],
            [false, false]
        );
        await sleep(10);
        check(
            name + ': the session reports the connection as lost',
            [session.connected, session.starting, seen.disconnects],
            [false, false, [{ involuntary: true }]]
        );
        check(name + ': the port was closed, once', [port.opens, port.closes], [1, 1]);
        ctl.reader.push([0x02, 0x00, 0x30]); // bytes that arrive afterwards
        await sleep(20);
        check(name + ': nothing was written after the error', ctl.opsHex(), before);
        checkBool(
            name + ': a command is refused until the next Connect',
            !(await settle(session.send(Wire.encodeStop()))).ok
        );
        // Connect on the same port, no page reload.
        ctl.reader = new FakeReader();
        const again = await settle(session.connect());
        check(
            name + ': Connect works again, through a whole new startup check',
            [again.ok, session.connected, session.bootGateResult && session.bootGateResult.outcome],
            [true, true, 'ready']
        );
        check(name + ': the same port was opened again', [port.opens, port.closes], [2, 1]);
        check(
            name + ': wire of the new connection',
            ctl.opsHex().slice(before.length + 1),
            'c2 d1'
        );
        const r = await settle(session.send(Wire.encodeStop(), { timeoutMs: 300 }));
        checkBool(name + ': a STOP gets its own reply', r.ok && r.value[2] === 0x30, r.error);
        await session.disconnect();
    }

    console.log(
        '\n=== (q) Disconnect writes the LED OFF command after a brightness write timed out ==='
    );
    {
        // The stimulus LED (conditional LED activation, real runner). A brightness write
        // that was never answered does not hold the OFF write: Disconnect puts it on the
        // wire before the port closes.
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const answer = ctl.answer;
        const levels = []; // every SET_AO_VOLTAGE written, in mV
        const levelAt = [];
        ctl.answer = (bytes, n) => {
            if (bytes[1] !== 0xa0) return answer(bytes, n);
            levels.push(bytes[2] | (bytes[3] << 8));
            return null; // the controller answers no AO write
        };
        ctl.onRequest = (op) => {
            if (op === 0xa0) levelAt.push(Date.now());
        };
        const { session, port } = setup(ctl, undefined, { BridgeClientLib: FakeBridge });
        await session.connect();
        const at = ctl.ops.length;
        const seq = sequence();
        const start = seq.conditionsByName.get('c').commands[0];
        start.mode = 3;
        start.led_activation = { baseline: 20 }; // lit from the start of the trial
        const pSeq = settle(session.runSequence(seq));
        await waitFor(ctl, () => ctl.count(0xa0) >= 1, 'the LED brightness write');
        await sleep(560); // that write times out (500 ms, the link's default)
        const closesBefore = port.closes;
        const t0 = Date.now();
        await session.disconnect();
        const sum = await pSeq;
        const offMv = Runner.ledPercentToMv(0);
        checkBool('LED: the run ended', sum.ok && !session.running, sum.error);
        check(
            'LED: the OFF write is on the wire after the brightness write that timed out',
            [levels.length, levels[0] !== offMv, levels[levels.length - 1]],
            [2, true, offMv]
        );
        checkBool(
            'LED: …written at once, not held',
            levelAt.length === 2 && levelAt[1] - t0 < 100,
            levelAt.length === 2 ? levelAt[1] - t0 + ' ms after Disconnect' : 'not written'
        );
        checkBool(
            'LED: wire of the run: trial start, brightness, OFF, then STOP',
            /^08 a0 a0( 30)+$/.test(ctl.ops.slice(at).map(hex2).join(' ')),
            ctl.ops.slice(at).map(hex2).join(' ')
        );
        check('LED: the port closed after that', port.closes - closesBefore, 1);
    }

    console.log(
        '\n=== (x) the time limit: a controller that never reports ready is not connected to ==='
    );
    {
        // The limit after 120 ms. `state` says what the controller reports.
        const state = { ready: false, sweep: false };
        const ctl = bootController(INFO_BOOT_FLAG, () =>
            state.ready ? VALID : state.sweep ? VALID | FP_BUSY : PENDING
        );
        ctl.reader.cancelDelayMs = 15; // the port takes a moment to close
        const { session, seen, port } = setup(ctl, { maxMs: 120 });
        // Every write to the port, as bytes.
        const frames = [];
        const write = ctl.write.bind(ctl);
        ctl.write = async (b) => {
            frames.push(Array.from(b).map(hex2).join(' '));
            return write(b);
        };
        // A subscriber that sends at the gate's last event, while the port is closing.
        let atDone = null;
        session.on('bootwait', (e) => {
            if (e.phase === 'done') atDone = settle(session.send(Wire.encodeSetAoVoltage(5000)));
        });
        const pConnect = settle(session.connect());
        await waitFor(ctl, () => ctl.count(0xd1) >= 1, 'the first poll');
        const early = [
            await settle(session.send(Wire.encodeAllOn())),
            await settle(session.sendBulkRead(Wire.encodeGetPatternFile(1))),
            await settle(session.runTrial(trial())),
            await settle(session.runSequence(sequence()))
        ];
        check(
            'while starting: send, bulk read, runTrial and runSequence are refused (ARENA_STARTING_UP)',
            early.map((x) => x.code),
            ['ARENA_STARTING_UP', 'ARENA_STARTING_UP', 'ARENA_STARTING_UP', 'ARENA_STARTING_UP']
        );
        const r = await pConnect;
        check(
            'pending forever: connect() REJECTS with ARENA_NOT_READY',
            [r.ok, r.code],
            [false, 'ARENA_NOT_READY']
        );
        checkBool(
            'the error names the limit and the last answer, and says what to do',
            /^The controller did not report ready within \d+ s \(last answer: panel scan pending\), so the connection was closed\. Power-cycle the arena and connect again\.$/.test(
                r.error
            ),
            r.error
        );
        const done = doneOf(seen);
        check(
            'the done event: outcome, code, the limit, the last status; not connected then',
            done && [done.outcome, done.code, done.limitMs, done.lastStatus, done.connectedThen],
            ['timeout', 'ARENA_NOT_READY', 120, 'scan_pending', false]
        );
        check(
            'the port was closed before connect() rejected',
            [ctl.reader.canceled, port.opens, port.closes, session._link.connected],
            [true, 1, 1, false]
        );
        check(
            'not connected, not starting, no gate in progress, no result kept',
            [session.connected, session.starting, session.bootWait, session.bootGateResult],
            [false, false, null, null]
        );
        checkBool(
            'the session was never connected: no state event and no gate event ever said so',
            seen.stateEvents.every((e) => !e.connected) &&
                seen.states.every((s) => !s[0]) &&
                seen.boot.every((e) => !e.connectedThen),
            JSON.stringify(seen.stateEvents)
        );
        check('the last state event: disconnected', seen.stateEvents.slice(-1)[0], {
            connected: false,
            starting: false
        });
        check('no disconnect event (there never was a connection)', seen.disconnects, []);
        check(
            'ONE trace line says the controller never reported ready and that the port is closed',
            seen.logs.filter((m) => /never reported ready .*: closing the connection/.test(m))
                .length,
            1
        );
        // Nothing but the two readiness probes reached the port.
        check(
            'during the timed-out gate only GET_CONTROLLER_INFO and GET_PANEL_INVENTORY were written',
            [Array.from(new Set(frames)).sort(), /^c2( d1)+$/.test(ctl.opsHex())],
            [['01 c2', '01 d1'], true]
        );
        const sentAtDone = await atDone;
        const later = await settle(session.send(Wire.encodeGetFileCount()));
        check(
            'a send at the done event, and one afterwards: refused, nothing written',
            [sentAtDone.ok, later.ok, Array.from(new Set(frames)).sort()],
            [false, false, ['01 c2', '01 d1']]
        );
        // The state that is gone: three states only (disconnected, starting, connected).
        check(
            'the session has no "not ready" state, no allowlist and no poll of its own',
            [
                'notReady' in session,
                'notReadyReason' in session,
                typeof session.allowedWhileNotReady,
                typeof session._pollReady,
                'readyPollMs' in session._bootCfg,
                typeof Wire.allowedWhileNotReady,
                'NOT_READY_READS' in Wire
            ],
            [false, false, 'undefined', 'undefined', false, 'undefined', false]
        );
        const n = ctl.ops.length;
        await sleep(100);
        check('nothing asks the controller after the gate ended', ctl.ops.length, n);

        // A second connect(): the port is opened again and the whole gate runs again.
        seen.boot.length = 0;
        ctl.reader = new FakeReader(); // the port's stream of the next open
        const r2 = await settle(session.connect());
        check(
            'a second connect() opens the port again, asks again, and is refused again while the scan is pending',
            [r2.ok, r2.code, port.opens, port.closes, ctl.count(0xc2)],
            [false, 'ARENA_NOT_READY', 2, 2, 2]
        );
        // A fingerprint sweep that never ends (no display running): not ready either.
        state.sweep = true;
        seen.boot.length = 0;
        ctl.reader = new FakeReader();
        const r3 = await settle(session.connect());
        check(
            'a fingerprint sweep that never ends: refused, the last status says so',
            [r3.ok, r3.code, doneOf(seen).lastStatus, port.closes],
            [false, 'ARENA_NOT_READY', 'fingerprints', 3]
        );
        // The controller is ready: the same connect() succeeds, and a run starts.
        state.ready = true;
        seen.boot.length = 0;
        ctl.reader = new FakeReader();
        const r4 = await settle(session.connect());
        check(
            'when the controller is ready the next connect() succeeds on the same port',
            [r4.ok, session.connected, session.bootGateResult.outcome, port.opens, port.closes],
            [true, true, 'ready', 4, 3]
        );
        check('…and the state event says connected', seen.stateEvents.slice(-1)[0], {
            connected: true,
            starting: false
        });
        const p = settle(session.runTrial(trial()));
        await waitFor(ctl, () => ctl.count(0x08) >= 1, 'the trial start');
        checkBool('…and a run starts', session.running);
        await session.stop();
        await p;
        await session.disconnect();
    }
    {
        // reconnect() (the fault post-mortem's way in) ends the same way.
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, seen, port, granted } = setup(ctl, { maxMs: 120 });
        await session.connect();
        ctl.reader.fail(new Error('device reset')); // the controller re-enumerates
        await sleep(5);
        port.dead = true;
        const ctl2 = bootController(INFO_BOOT_FLAG, () => PENDING); // never ready after its reset
        const port2 = new FakePort(ctl2);
        granted.push(port2);
        seen.boot.length = 0;
        const r = await settle(session.reconnect({ timeoutMs: 500, pollMs: 5 }));
        check(
            'reconnect() to a controller that never reports ready: rejects, the new port is closed',
            [r.ok, r.code, session.connected, session.starting, port2.opens, port2.closes],
            [false, 'ARENA_NOT_READY', false, false, 1, 2] // closes: reconnect() closes a port before it opens it, then the gate's teardown
        );
        check(
            '…no gate result for the post-mortem to read, and only the probes on the new port',
            [session.bootGateResult, /^c2( d1)+$/.test(ctl2.opsHex())],
            [null, true]
        );
    }

    console.log('\n=== (y) the open of the serial port has a limit ===');
    {
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, port, seen } = setup(ctl, { openMs: 60 });
        port.openDelayMs = 260; // the port opens long after the limit
        const t0 = Date.now();
        const r = await settle(session.connect());
        const took = Date.now() - t0;
        check(
            'a port that does not open: connect() rejects',
            [r.ok, r.code],
            [false, 'ARENA_OPEN_TIMEOUT']
        );
        checkBool('…at the limit, not when the port opens', took >= 55 && took < 200, took + ' ms');
        check(
            'the session is neither starting nor connected, and a state event said so',
            [session.starting, session.connected, seen.stateEvents.slice(-1)[0]],
            [false, false, { connected: false, starting: false }]
        );
        const r2 = await settle(session.connect());
        check(
            'a new connect() while that open is still pending is refused',
            [r2.ok, r2.code],
            [false, 'ARENA_OPEN_PENDING']
        );
        const r3 = await settle(session.send(Wire.encodeGetControllerInfo()));
        check('…and so is a send', [r3.ok, r3.code], [false, 'ARENA_STARTING_UP']);
        await sleep(300);
        check(
            'the port that opened late was closed again, and the session never said "connected"',
            [port.opens, port.closes, session.connected, seen.states.some(([c]) => c)],
            [1, 1, false, false]
        );
        check('nothing was sent to it', ctl.opsHex(), '');
        port.openDelayMs = 0;
        ctl.reader = new FakeReader();
        const r4 = await settle(session.connect());
        check('…and then connect() works again', [r4.ok, session.connected], [true, true]);
        await session.disconnect();
    }
    {
        // The port chooser is the user's time: it is not part of the limit.
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session } = setup(ctl, { openMs: 60 }, { chooserDelayMs: 150 });
        const p = settle(session.connect());
        await sleep(100);
        check(
            'during the chooser the session is starting',
            [session.starting, session.connected],
            [true, false]
        );
        const r = await p;
        check(
            'a slow port chooser does not fail the connect',
            [r.ok, session.connected],
            [true, true]
        );
        await session.disconnect();
    }
    {
        // disconnect() during the chooser: no port is opened at all.
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, port } = setup(ctl, { openMs: 60 }, { chooserDelayMs: 80 });
        const p = settle(session.connect());
        await sleep(20);
        await session.disconnect();
        const r = await p;
        check(
            'disconnect() during the port chooser: cancelled, nothing opened, not starting',
            [r.ok, r.code, port.opens, session.starting],
            [false, 'ARENA_CONNECT_CANCELLED', 0, false]
        );
    }
    {
        // disconnect() during an open that never comes through: the session does not wait
        // for that port (it stayed "starting" until the port opened).
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, port } = setup(ctl, { openMs: 60 });
        port.openDelayMs = 260;
        const t0 = Date.now();
        const p = settle(session.connect());
        await sleep(20);
        await session.disconnect();
        const r = await p;
        const took = Date.now() - t0;
        check(
            'disconnect() during a stalled open: connect() rejects as cancelled',
            [r.ok, r.code],
            [false, 'ARENA_CONNECT_CANCELLED']
        );
        checkBool(
            '…at the open limit, and the session is not starting any more',
            took < 200 && !session.starting,
            took + ' ms'
        );
        await sleep(300);
        check(
            '…the late port is closed again',
            [port.opens, port.closes >= 1, session.connected],
            [1, true, false]
        );
    }
    {
        // reconnect(): the link's own search time comes first, the open limit on top.
        const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
        const { session, port } = setup(ctl, { openMs: 60 });
        await session.connect();
        await session.disconnect();
        ctl.reader = new FakeReader();
        port.openDelayMs = 400;
        const t0 = Date.now();
        const r = await settle(session.reconnect({ timeoutMs: 50, pollMs: 5 }));
        const took = Date.now() - t0;
        check(
            'reconnect() with a port that does not open: rejected',
            [r.ok, r.code],
            [false, 'ARENA_OPEN_TIMEOUT']
        );
        checkBool(
            '…after the search time plus the open limit',
            took >= 105 && took < 300 && !session.starting,
            took + ' ms'
        );
        await sleep(450);
    }

    console.log(
        "\n=== (p) the page's run handlers, remote requests and Console display handlers ==="
    );
    {
        // The REAL page handlers, cut out of arena_studio.html, with the real session, link
        // and runner over the fake port. The rest of the page is a stub.
        const studioSrc = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
        const cut = (start, end) => {
            const a = studioSrc.indexOf(start);
            const b = a < 0 ? -1 : studioSrc.indexOf(end, a);
            if (a < 0 || b < 0) throw new Error('page code not found: ' + start);
            return studioSrc.slice(a, b + end.length);
        };
        const pageCode = [
            // ---- the classic shell ----
            cut('    async function toggleConnect() {', '\n    }\n'),
            cut('    function connectCancelled(e) {', '}\n'),
            cut('    function connectNotReady(e) {', '}\n'),
            cut('    function connectQuiet(e) {', '}\n'),
            cut('    const RUN_MESSAGES = {', '    Studio.RUN_MESSAGES = RUN_MESSAGES;\n'),
            cut('    Studio.runRefused = function () {', '\n    };\n'),
            cut('    Studio.readyForRun = async function (failPrefix) {', '\n    };\n'),
            cut('    async function doStop() {', '\n    }\n'),
            // ---- the Console view ----
            'const session = Studio.session;',
            cut('    function hex(bytes) {', '\n    }\n'),
            cut('    function displayGuard(what) {', '\n    }\n'),
            cut('    function displayRefused(what) {', '\n    }\n'),
            cut('    async function send(bytes, label, opts) {', '\n    }\n'),
            cut('    function stepperUnload(text) {', '\n    }\n'),
            cut('    function guardDestructive(fn) {', '\n    }\n'),
            'let autoStopTimer = null;',
            cut('    function clearAutoStop() {', '\n    }\n'),
            cut('    async function patGeometryOk(idx, what) {', '\n    }\n'),
            'const connected = () => !!(session && session.connected);',
            'const consoleState = { stepperLoaded: false, frameCount: null };',
            // The disconnect branch of syncEnabled(): its line for the stepper.
            'function onDisconnected() {',
            cut(
                "            if (consoleState.stepperLoaded || $('cFtApply').checked) stepperUnload(",
                ';\n'
            ),
            '}',
            // The real handlers of the display actions that await before they write, and
            // of the two LED buttons of the Console.
            'const handlers = {',
            cut('        ctrial: () => {', '\n        },\n'),
            cut('        cframeload: async () => {', '\n        },\n'),
            cut('        cledset: () => {', '\n        },\n'),
            cut('        cledoff: () => {', '\n        },\n'),
            '};',
            // ---- the module block: the run handlers ----
            cut('Studio.beginRun = async function (isExperiment) {', '\n};\n'),
            cut('Studio.runOnce = async function (isExperiment) {', '\n};\n'),
            cut('Studio.soak = null;\nconst SOAK_DEFAULTS', '};\n'),
            cut('const sleepMs = ', ';\n'),
            cut('Studio.startSoak = async function (cfg) {', '\n};\n'),
            cut('Studio.runCondition = async function (name) {', '\n};\n'),
            cut('function startRunLog(isExperiment) {', '\n}\n'),
            cut('async function runSteps(steps, conditionsByName, exp, isExperiment) {', '\n}\n'),
            'return { doStop, toggleConnect, consoleSend: send, handlers, consoleState, displayGuard, onDisconnected };'
        ].join('\n');
        // The remote-control glue: the REAL request handler and the REAL start of a remote
        // run (its own scope in the page: its `send` is the status sender).
        const remoteCode = [
            cut('    const META_FIELDS = {', ';\n'),
            cut('    function applyMetadata(md) {', '\n    }\n'),
            cut('    function bannerText() {', '\n    }\n'),
            cut('    async function startRun(req) {', '\n    }\n'),
            cut('    function onRunRequest(msg) {', '\n    }\n'),
            'return { onRunRequest };'
        ].join('\n');
        const cond = sequence().conditionsByName.get('c');
        const page = (ctl, gateOpts, extra) => {
            const s = setup(ctl, gateOpts, extra);
            // `banners`: every banner the page showed. `runLogs`: every run log it made.
            const ui = { banners: [], lines: [], clog: [], runLogs: [], els: {} };
            const el = (id) =>
                ui.els[id] ||
                (ui.els[id] = {
                    value: '',
                    checked: false,
                    disabled: false,
                    textContent: '',
                    innerHTML: '',
                    className: '',
                    style: {},
                    classList: { add() {}, remove() {}, toggle() {}, contains: () => false }
                });
            const Studio = {
                $: el,
                session: s.session,
                advanced: true,
                currentDoc: {
                    filename: 'p.yaml',
                    sha256: 'abc',
                    experiment: {
                        conditions: [cond],
                        sequence: [{ kind: 'ref', condition_name: 'c' }]
                    }
                },
                showBanner: (m) => ui.banners.push(m),
                rawLog: (m) => ui.lines.push(m),
                refreshState() {},
                refreshPanelInventory: async () => {},
                rigDegPerFrame: () => 1.25,
                runOverheadPerCmd: () => 0,
                handleControllerFault: async () => null,
                finalizeTrialQuality: async () => {},
                ioTool: { markStale() {} }
            };
            let activeLog = null;
            Object.defineProperty(Studio, 'activeRunLog', {
                enumerable: true,
                get: () => activeLog,
                set: (log) => {
                    if (log && ui.runLogs.indexOf(log) < 0) ui.runLogs.push(log);
                    activeLog = log;
                }
            });
            const env = {
                Studio,
                window: {
                    Studio,
                    StudioRunLogAdapter: RunLogAdapter,
                    StudioMeta,
                    ArenaRunnerG6: Runner
                },
                $: el,
                num: (id) => Number(el(id).value),
                AR: { patternMismatch: () => null }, // every pattern fits: the query is still sent
                document: { body: { classList: { add() {}, remove() {}, toggle() {} } } },
                confirm: () => true,
                RunnerLib: Runner,
                RunLog,
                Wire,
                showBanner: Studio.showBanner,
                rawLine: Studio.rawLog,
                clog: (m) => ui.clog.push(m),
                refreshState() {},
                shuffleInPlace: (a) => a,
                refuseUnsupportedRequires: () => false,
                refusePatternGeometry: async () => false,
                refuseOpenCalibration: () => false,
                fictracPluginNames: () => [],
                connectorPluginNames: () => new Set(),
                resolvePatternIdForCmd: () => 1,
                resolvePatternFramesForCmd: () => 20
            };
            const names = Object.keys(env);
            const fns = new Function(...names, pageCode)(...names.map((n) => env[n]));
            // Remote control: mode on, the real run state machine, statuses recorded.
            const remote = { sent: [], loads: 0, machine: RC.createMachine(), onLoad: null };
            Studio.loadProtocol = async () => {
                remote.loads++;
                if (remote.onLoad) await remote.onLoad();
                return true;
            };
            const renv = {
                Studio,
                RC,
                R: { on: true },
                machine: remote.machine,
                session: s.session,
                send: (m) => (m ? (remote.sent.push(m), true) : false),
                log: (m) => ui.lines.push('remote: ' + m),
                refresh() {},
                busy: () => remote.machine.busy || s.session.running,
                stopRun() {},
                sleep,
                bridge: null,
                $: el
            };
            const rnames = Object.keys(renv);
            remote.onRunRequest = new Function(...rnames, remoteCode)(
                ...rnames.map((n) => renv[n])
            ).onRunRequest;
            return Object.assign(s, { Studio, ui, fns, remote });
        };
        const slowBoot = () => {
            const state = { ready: false };
            const ctl = bootController(INFO_BOOT_FLAG, () => (state.ready ? VALID : PENDING));
            return { ctl, state };
        };
        const starts = (ctl) => ctl.count(0x08);
        // The page's messages for a run request that is refused (Studio.RUN_MESSAGES).
        const MSG = page(bootController(INFO_OLD, () => 0)).Studio.RUN_MESSAGES;
        checkBool(
            'the two messages of the page are different sentences (starting; connected, start again)',
            MSG.starting !== MSG.connected &&
                Object.keys(MSG).sort().join() === 'connected,starting' &&
                MSG.connected === 'Connected. Start the run again.'
        );
        // The soak's first line after Studio.readyForRun(): this session has no bridge client.
        const SOAK_PAST_READY = 'Soak: the rig bridge client is not loaded.';

        // Every way a run starts: the Run / Test buttons, the condition test, the soak, and
        // Studio.runOnce (a remote-control start and each soak iteration call it directly).
        const HANDLERS = {
            beginRun: (Studio) => Studio.beginRun(false),
            runCondition: (Studio) => Studio.runCondition('c'),
            startSoak: (Studio) => Studio.startSoak({ iterations: 1 }),
            runOnce: (Studio) => Studio.runOnce(false)
        };
        for (const handler of Object.keys(HANDLERS)) {
            const run = HANDLERS[handler];
            const connects = handler !== 'runOnce'; // runOnce never connects: its caller did
            const startsRun = handler !== 'startSoak'; // the soak stops at its bridge check here

            // Connected and ready BEFORE the request: the run starts. This is the only way
            // a run starts.
            {
                const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
                const { session, Studio, ui, fns } = page(ctl);
                await session.connect();
                const p = settle(run(Studio));
                if (startsRun) {
                    await waitFor(ctl, () => starts(ctl) >= 1, 'the trial start');
                    check(
                        handler + ', connected and ready: the run starts (one run log, no banner)',
                        [ui.runLogs.length, ui.banners],
                        [1, []]
                    );
                    await fns.doStop();
                    const r = await p;
                    checkBool(
                        handler + ', connected and ready: …and STOP ends it',
                        r.ok && !session.running
                    );
                    checkBool(
                        handler + ', connected and ready: wire is startup, one trial start, STOP',
                        /^c2 d1 08( 30)+$/.test(ctl.opsHex()),
                        ctl.opsHex()
                    );
                } else {
                    const r = await p;
                    check(
                        handler + ', connected and ready: the handler goes on',
                        [r.ok, session.connected, ui.banners],
                        [true, true, [SOAK_PAST_READY]]
                    );
                }
                await session.disconnect();
            }

            // A request while the session is starting is refused with the message, and
            // nothing starts when the wait ends.
            {
                const { ctl, state } = slowBoot();
                const { session, Studio, ui } = page(ctl);
                const opening = settle(session.connect()); // the Connect button's connect
                await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
                const r = await settle(run(Studio));
                check(
                    handler + ' while starting: returns at once, with the message',
                    [r.ok, session.starting, ui.banners],
                    [true, true, [MSG.starting]]
                );
                state.ready = true;
                await opening;
                await sleep(60);
                check(
                    handler + ' while starting: connected afterwards, and no run was started',
                    [session.connected, session.running, ui.runLogs.length, starts(ctl)],
                    [true, false, 0, 0]
                );
                checkBool(
                    handler + ' while starting: only the startup is on the wire',
                    /^c2( d1)+$/.test(ctl.opsHex()),
                    ctl.opsHex()
                );
                await session.disconnect();
            }

            if (!connects) continue;

            // The handler had to connect, and the controller was ready at once (no wait,
            // no dialog). It does NOT go on to its run: it says so, and the next request
            // (made on a connected page) runs.
            {
                const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
                const { session, Studio, ui, fns } = page(ctl);
                const r = await settle(run(Studio));
                await sleep(60);
                check(
                    handler +
                        ', its own connect (no wait): connected, no run, no run log, no trial start',
                    [
                        r.ok,
                        session.connected,
                        session.running,
                        ui.runLogs.length,
                        starts(ctl),
                        session.bootGateResult.waited
                    ],
                    [true, true, false, 0, 0, false]
                );
                check(
                    handler + ', its own connect (no wait): the banner says to start again',
                    ui.banners,
                    [MSG.connected]
                );
                checkBool(
                    handler + ', its own connect (no wait): only the startup is on the wire',
                    /^c2 d1$/.test(ctl.opsHex()),
                    ctl.opsHex()
                );
                const p2 = settle(run(Studio));
                if (startsRun) {
                    await waitFor(ctl, () => starts(ctl) >= 1, 'the trial start');
                    check(handler + ' again, connected: the run starts', ui.runLogs.length, 1);
                    await fns.doStop();
                    await p2;
                } else {
                    await p2;
                    check(handler + ' again, connected: goes on', ui.banners.slice(1), [
                        SOAK_PAST_READY
                    ]);
                }
                await session.disconnect();
            }

            // STOP during a FAST start-up (review 7): the controller answers its first
            // question after 120 ms, sooner than the 250 ms after which the gate says
            // "waiting", so no dialog was up and `waited` is false. The run must not start.
            {
                const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
                const { session, Studio, ui, fns } = page(ctl);
                ctl.block(120);
                const p = settle(run(Studio));
                await waitFor(ctl, () => ctl.count(0xc2) >= 1, 'the first question');
                await fns.doStop();
                const r = await p;
                await sleep(60);
                check(
                    handler + ' + STOP during a fast start-up: no run, no run log, no trial start',
                    [
                        r.ok,
                        session.connected,
                        session.running,
                        ui.runLogs.length,
                        starts(ctl),
                        session.bootGateResult.waited
                    ],
                    [true, true, false, 0, 0, false]
                );
                check(handler + ' + STOP during a fast start-up: "start again"', ui.banners, [
                    MSG.connected
                ]);
                await session.disconnect();
            }

            // The handler's own connect had to wait for the controller: the same.
            {
                const { ctl, state } = slowBoot();
                const { session, Studio, ui, fns } = page(ctl);
                const p = settle(run(Studio));
                await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
                checkBool(
                    handler + ', its own connect waits: the session is starting',
                    session.starting
                );
                state.ready = true;
                const r = await p;
                await sleep(60);
                check(
                    handler + ' after a wait: connected, no run, no run log, no trial start',
                    [r.ok, session.connected, session.running, ui.runLogs.length, starts(ctl)],
                    [true, true, false, 0, 0]
                );
                check(handler + ' after a wait: the same banner', ui.banners, [MSG.connected]);
                checkBool(
                    handler + ' after a wait: only the startup is on the wire',
                    /^c2( d1)+$/.test(ctl.opsHex()),
                    ctl.opsHex()
                );
                // The next request: connected, so it goes on.
                const p2 = settle(run(Studio));
                if (startsRun) {
                    await waitFor(ctl, () => starts(ctl) >= 1, 'the trial start');
                    check(handler + ' again after a wait: the run starts', ui.runLogs.length, 1);
                    await fns.doStop();
                    await p2;
                } else {
                    await p2;
                    check(handler + ' again after a wait: goes on', ui.banners.slice(1), [
                        SOAK_PAST_READY
                    ]);
                }
                await session.disconnect();
            }

            // Two requests during one pending connect: the second is refused, the first
            // (which connected) does not run either.
            {
                const { ctl, state } = slowBoot();
                const { session, Studio, ui } = page(ctl);
                const p1 = settle(run(Studio));
                await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
                const r2 = await settle(run(Studio));
                state.ready = true;
                const r1 = await p1;
                await sleep(60);
                check(
                    handler + ' twice: both end, with "still starting" and then "start again"',
                    [r1.ok, r2.ok, ui.banners],
                    [true, true, [MSG.starting, MSG.connected]]
                );
                check(
                    handler + ' twice: connected, no run, no run log, no trial start',
                    [session.connected, session.running, ui.runLogs.length, starts(ctl)],
                    [true, false, 0, 0]
                );
                await session.disconnect();
            }

            // STOP during the wait: the run does not start when the wait ends.
            {
                const { ctl, state } = slowBoot();
                const { session, Studio, ui, fns } = page(ctl);
                const p1 = settle(run(Studio));
                await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
                await fns.doStop();
                state.ready = true;
                const r1 = await p1;
                await sleep(60);
                check(
                    handler + ' + STOP during the wait: no run, no trial start, "start again"',
                    [r1.ok, session.running, ui.runLogs.length, starts(ctl), ui.banners],
                    [true, false, 0, 0, [MSG.connected]]
                );
                await session.disconnect();
            }

            // Disconnect during the wait (the dialog's button): no run, and no error banner.
            {
                const { ctl } = slowBoot();
                const { session, Studio, ui } = page(ctl);
                const p1 = settle(run(Studio));
                await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
                await session.disconnect();
                const r1 = await p1;
                check(
                    handler + ' + Disconnect during the wait: no run, no banner',
                    [r1.ok, session.connected, ui.runLogs.length, starts(ctl), ui.banners],
                    [true, false, 0, 0, []]
                );
            }

            // The handler's own connect runs into the time limit (the controller never
            // reports ready): not connected, no run, and NO banner from the handler. The
            // one message for it is the page's (#bootAlert, shown by the boot wait dialog
            // code at the gate's end; the headless page check reads it).
            {
                const { ctl } = slowBoot();
                const { session, Studio, ui } = page(ctl, { maxMs: 120 });
                const r = await settle(run(Studio));
                await sleep(30);
                check(
                    handler +
                        ', its own connect is refused (never ready): no run, no banner of its own',
                    [r.ok, session.connected, session.starting, ui.banners, ui.runLogs.length],
                    [true, false, false, [], 0]
                );
                checkBool(
                    handler +
                        ', its own connect is refused: only the two questions are on the wire',
                    /^c2( d1)+$/.test(ctl.opsHex()),
                    ctl.opsHex()
                );
                // …and the next request connects again (the port was closed, so it opens).
                const before = ctl.count(0xc2);
                ctl.reader = new FakeReader();
                await settle(run(Studio));
                check(
                    handler + ', the next request connects anew (and is refused again)',
                    [ctl.count(0xc2) - before, session.connected, ui.banners],
                    [1, false, []]
                );
            }

            // The connect fails (the controller never answers): the handler's own prefix.
            {
                const ctl = new FakeController(() => null);
                const { session, Studio, ui } = page(ctl, {
                    maxMs: 60,
                    graceMs: 30,
                    slowReplyMs: 20
                });
                const r = await settle(run(Studio));
                check(
                    handler + ', the controller never answers: no run, one banner',
                    [r.ok, session.connected, ui.runLogs.length, ui.banners.length],
                    [true, false, 0, 1]
                );
                checkBool(
                    handler + ', the controller never answers: the banner has the handler prefix',
                    (handler === 'startSoak'
                        ? /^Soak: connect failed — /
                        : /^Connect failed: /
                    ).test(ui.banners[0]),
                    ui.banners[0]
                );
            }
        }

        // ---- a remote-control run request: the REAL request handler and run start ----
        const runRequest = (id) => ({
            type: 'run_request',
            id,
            action: 'run',
            name: 'a.yaml',
            protocol: 'experiment_info:\n  name: a\n'
        });
        const statusOf = (m) => [m.id, m.state, m.detail];
        // Connected and ready: the request is accepted and its run starts.
        {
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            const { session, ui, fns, remote } = page(ctl);
            await session.connect();
            remote.onRunRequest(runRequest('r1'));
            await waitFor(ctl, () => starts(ctl) >= 1, 'the trial start of the remote run');
            check(
                'remote request, connected and ready: loaded, accepted, one run log, the trial started',
                [remote.loads, remote.sent.map((m) => m.state), ui.runLogs.length],
                [1, ['accepted'], 1]
            );
            await fns.doStop();
            await waitFor(ctl, () => !remote.machine.busy, 'the end of the remote run');
            await session.disconnect();
        }
        // Starting: refused in the same step, before the protocol is loaded, and told to the
        // sender, with the "still starting up" reason. Nothing starts when the wait ends.
        // (Review 7: a request was admitted on `connected` alone and ran later.)
        // Starting: the same, with the "still starting up" reason.
        {
            const { ctl, state } = slowBoot();
            const { session, ui, remote } = page(ctl);
            const opening = settle(session.connect());
            await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
            remote.onRunRequest(runRequest('r4'));
            check(
                'remote request while starting: rejected in the same step, with the reason',
                [remote.sent.map(statusOf), remote.loads, session.starting],
                [[['r4', 'rejected', MSG.starting]], 0, true]
            );
            state.ready = true;
            await opening;
            await sleep(80);
            check(
                'remote request while starting: …and nothing starts when the wait ends',
                [remote.sent.length, remote.loads, ui.runLogs.length, starts(ctl)],
                [1, 0, 0, 0]
            );
            // The next request, on the connected page, runs.
            remote.onRunRequest(runRequest('r5'));
            await waitFor(ctl, () => starts(ctl) >= 1, 'the trial start of the next request');
            check(
                'remote request after the controller is connected: accepted',
                remote.sent.slice(1).map((m) => [m.id, m.state]),
                [['r5', 'accepted']]
            );
            await session.stop();
            await waitFor(ctl, () => !remote.machine.busy, 'the end of the remote run');
            await session.disconnect();
        }
        // Not connected (a connect that was refused because the controller never reported
        // ready leaves the page disconnected): the decision's own "not connected" refusal.
        {
            const { ctl } = slowBoot();
            const { session, remote } = page(ctl, { maxMs: 120 });
            const c = await settle(session.connect());
            remote.onRunRequest(runRequest('r6'));
            check(
                'remote request after a refused connect: rejected (not connected), nothing loaded',
                [c.code, remote.sent.map((m) => [m.id, m.state]), remote.loads, starts(ctl)],
                ['ARENA_NOT_READY', [['r6', 'rejected']], 0, 0]
            );
        }

        // ---- the Console ----
        // A display action clicked while the session is STARTING: refused at the click, with
        // the Console's line, and nothing goes out when the controller is ready a moment
        // later.
        for (const action of ['cframeload', 'ctrial']) {
            const { ctl, state } = slowBoot();
            const { session, Studio, ui, fns } = page(ctl);
            Studio.firmwareVersion = { rows: 2, cols: 10 };
            // Valid trial parameters in the Console's fields (mode 2, pattern 1, 10 fps).
            const fields = {
                cPat: '1',
                cMode: '2',
                cRate: '10',
                cInit: '0',
                cGain: '0',
                cDur: '0'
            };
            for (const id of Object.keys(fields)) ui.els[id] = { value: fields[id] };
            ui.els.cTrialDuty = { value: '' };
            const opening = settle(session.connect());
            await waitFor(ctl, () => ctl.count(0xd1) >= 2, 'the second poll');
            const wasStarting = session.starting;
            await fns.handlers[action](); // the click
            state.ready = true;
            await opening;
            await sleep(60);
            check(
                action + ' clicked while starting, ready a moment later: nothing was sent',
                [
                    wasStarting,
                    session.connected,
                    /^c2( d1)+$/.test(ctl.opsHex()),
                    fns.consoleState.stepperLoaded
                ],
                [true, true, true, false]
            );
            check(
                action + ' clicked while starting: the Console says why, once',
                ui.clog.filter((m) => /not sent: the controller is still starting up/.test(m))
                    .length,
                1
            );
            await session.disconnect();
        }
        // A display action clicked while connected and READY, whose geometry query is still
        // out when that connection ends and a new one (ready too) begins: the action was
        // prepared on the first connection, and it is not sent on the second.
        for (const action of ['cframeload', 'ctrial']) {
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            const answer = ctl.answer;
            let hold = true; // GET_PATTERN_INFO is left unanswered on the first connection
            ctl.answer = (bytes, n) => (bytes[1] === 0x88 && hold ? null : answer(bytes, n));
            const { session, Studio, ui, fns } = page(ctl);
            Studio.firmwareVersion = { rows: 2, cols: 10 }; // so the geometry query is sent
            const fields = {
                cPat: '1',
                cMode: '2',
                cRate: '10',
                cInit: '0',
                cGain: '0',
                cDur: '0'
            };
            for (const id of Object.keys(fields)) ui.els[id] = { value: fields[id] };
            ui.els.cTrialDuty = { value: '' };
            await session.connect();
            const first = session.connectionCount;
            const click = fns.handlers[action](); // the click, on the first connection
            await waitFor(ctl, () => ctl.count(0x88) >= 1, 'the geometry query');
            await session.disconnect();
            ctl.reader = new FakeReader(); // the port's stream of the next open
            hold = false;
            await session.connect();
            await click;
            await sleep(60);
            check(
                action + ' prepared on one connection, a new one meanwhile: not sent on it',
                [
                    session.connected,
                    session.connectionCount - first,
                    ctl.count(0x08),
                    ui.clog.some((m) => /not sent: the connection changed/.test(m))
                ],
                [true, 1, 0, true]
            );
            await session.disconnect();
        }
        // The guard itself: null at the click while starting; and its second question says
        // no when the connection is not the one of the click any more.
        {
            const slow = slowBoot();
            const st = page(slow.ctl);
            const opening = settle(st.session.connect());
            await waitFor(slow.ctl, () => slow.ctl.count(0xd1) >= 1, 'the first poll');
            check('the guard at the click, starting: refused', st.fns.displayGuard('x'), null);
            await st.session.disconnect();
            await opening;

            const ok = page(bootController(INFO_BOOT_FLAG, () => VALID));
            await ok.session.connect();
            const go = ok.fns.displayGuard('x');
            check(
                'the guard, connected and ready: allowed, at the click and again',
                go && go(),
                true
            );
            // The second question asks the refusal itself again, whatever the gate's result
            // object is: the session says "starting" with the SAME result object (stated
            // here on the session, since the real one clears that object when a connect
            // begins), and the guard says no, with the Console's line.
            for (const [state, line] of [
                ['starting', /x not sent: the controller is still starting up/]
            ]) {
                const before = ok.ui.clog.length;
                Object.defineProperty(ok.session, state, { get: () => true, configurable: true });
                const answer = go();
                delete ok.session[state];
                check(
                    'the guard asked again while the session says ' + state + ': refused',
                    [
                        answer,
                        ok.ui.clog.slice(before).some((m) => line.test(m)),
                        ok.ui.clog.slice(before).some((m) => /the connection changed/.test(m))
                    ],
                    [false, true, false]
                );
            }
            check('the guard, that state gone: allowed again', go(), true);
            await ok.session.disconnect();
            ok.ctl.reader = new FakeReader(); // the port's stream of the next open
            await ok.session.connect();
            check(
                'the guard asked again on ANOTHER connection: refused, with a line',
                [go(), ok.ui.clog.some((m) => /the connection changed/.test(m))],
                [false, true]
            );
            await ok.session.disconnect();
        }
        // The Mode 3 load is "loaded" only on an acknowledgement that says ok.
        {
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            const answer = ctl.answer;
            let refuse = true;
            ctl.answer = (bytes, n) =>
                bytes[1] === 0x08 && refuse ? [2, 10, 0x08] : answer(bytes, n); // status 10
            const { session, ui, fns } = page(ctl);
            ui.els.cPat = { value: '1' };
            await session.connect();
            await fns.handlers.cframeload();
            check(
                'Mode 3 load, the firmware answers an error status: not loaded, and it says so',
                [
                    ctl.count(0x08),
                    fns.consoleState.stepperLoaded,
                    /^not loaded · pat 1 refused \(status 10\)/.test(ui.els.cStepState.textContent),
                    ui.clog.some((m) => /load Mode 3 · pat 1 · status 10/.test(m)),
                    ui.els.cFtApply.disabled
                ],
                [1, false, true, true, true]
            );
            refuse = false;
            await fns.handlers.cframeload();
            check(
                'Mode 3 load, acknowledged ok: loaded',
                [
                    ctl.count(0x08),
                    fns.consoleState.stepperLoaded,
                    /^loaded pat 1/.test(ui.els.cStepState.textContent)
                ],
                [2, true, true]
            );
            // …and a failed load after a good one is not "still loaded".
            refuse = true;
            await fns.handlers.cframeload();
            check(
                'Mode 3 load refused after a good one: not loaded any more',
                [fns.consoleState.stepperLoaded, /^not loaded/.test(ui.els.cStepState.textContent)],
                [false, true]
            );
            await session.disconnect();
        }

        // The two numbers the guard reads. connectionCount: one more per connect that
        // succeeded, with the gate and without it; a refused connect is none. stopCount:
        // one more per STOP or All off this session sent, whoever asked; no other frame.
        {
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            const { session } = setup(ctl);
            const counts = [[session.connectionCount, session.stopCount]];
            await session.connect();
            counts.push([session.connectionCount, session.stopCount]);
            await session.send(Wire.encodeAllOn());
            await session.send(Wire.encodeSetAoVoltage(100));
            await session.send(Wire.encodeTrialParams(trial().params));
            counts.push([session.connectionCount, session.stopCount]);
            await session.send(Wire.encodeStop()); // a Console STOP
            counts.push([session.connectionCount, session.stopCount]);
            await session.send(Wire.encodeAllOff()); // All off
            counts.push([session.connectionCount, session.stopCount]);
            await session.stop(); // the runner's STOP (the Stop button, a run's end)
            counts.push([session.connectionCount, session.stopCount]);
            await session.connect(); // already connected: the same connection
            counts.push([session.connectionCount, session.stopCount]);
            await session.disconnect();
            ctl.reader = new FakeReader(); // the port's stream of the next open
            await session.connect();
            counts.push([session.connectionCount, session.stopCount]);
            await session.disconnect();
            check('connectionCount and stopCount, step by step', counts, [
                [0, 0],
                [1, 0],
                [1, 0],
                [1, 1],
                [1, 2],
                [1, 3],
                [1, 3],
                [2, 3]
            ]);
            let fixed = true;
            try {
                session.connectionCount = 9;
                session.stopCount = 9;
            } catch (_) {
                fixed = true;
            }
            check(
                'both are read-only',
                [fixed, session.connectionCount, session.stopCount],
                [true, 2, 3]
            );

            const never = bootController(INFO_BOOT_FLAG, () => PENDING);
            const refused = setup(never, { maxMs: 80 });
            const c = await settle(refused.session.connect());
            check(
                'a refused connect is no connection',
                [c.code, refused.session.connectionCount],
                ['ARENA_NOT_READY', 0]
            );
            const plain = setup(
                bootController(INFO_OLD, () => 0),
                false
            ); // gate off
            await plain.session.connect();
            await plain.session.connect();
            check('without the gate: one per connect too', plain.session.connectionCount, 1);
            await plain.session.disconnect();
        }
        // A display action whose geometry query is still out when a STOP or All off goes
        // out on the same connection: the action was stopped before it began, so it is not
        // sent after the STOP. The wire ends with the STOP.
        const consoleFields = (ui) => {
            const fields = {
                cPat: '1',
                cMode: '2',
                cRate: '10',
                cInit: '0',
                cGain: '0',
                cDur: '0'
            };
            for (const id of Object.keys(fields)) ui.els[id] = { value: fields[id] };
            ui.els.cTrialDuty = { value: '' };
        };
        for (const action of ['cframeload', 'ctrial']) {
            for (const [who, stop, op] of [
                ['the Stop button (the runner)', (s) => s.session.stop(), '30'],
                [
                    'the Console STOP',
                    (s) => s.fns.consoleSend(Wire.encodeStop(), 'STOP_DISPLAY 0x30'),
                    '30'
                ],
                ['All off', (s) => s.fns.consoleSend(Wire.encodeAllOff(), 'ALL_OFF 0x00'), '00']
            ]) {
                const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
                // The answer to the geometry query takes 60 ms.
                ctl.onRequest = (opcode) => {
                    if (opcode === 0x88) ctl.block(60);
                };
                const st = page(ctl);
                const { session, Studio, ui, fns } = st;
                Studio.firmwareVersion = { rows: 2, cols: 10 }; // so the geometry query is sent
                consoleFields(ui);
                await session.connect();
                const click = fns.handlers[action](); // the click
                await waitFor(ctl, () => ctl.count(0x88) >= 1, 'the geometry query');
                const stopped = stop(st); // …and the STOP, while the query is out
                await click;
                await stopped;
                await sleep(80);
                check(
                    action + ', ' + who + ' during its geometry query: the wire ends with it',
                    ctl.opsHex(),
                    'c2 d1 88 ' + op
                );
                check(
                    action + ', ' + who + ': the Console says why, once; nothing loaded',
                    [
                        ui.clog.filter((m) =>
                            /not sent: a STOP or All off was sent while it was being prepared/.test(
                                m
                            )
                        ).length,
                        ui.clog.some((m) => /the connection changed/.test(m)),
                        fns.consoleState.stepperLoaded
                    ],
                    [1, false, false]
                );
                await session.disconnect();
            }
        }
        // …and a STOP that was sent BEFORE the click stops nothing that comes after it.
        {
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            const { session, Studio, ui, fns } = page(ctl);
            Studio.firmwareVersion = { rows: 2, cols: 10 };
            consoleFields(ui);
            await session.connect();
            await session.stop();
            await fns.handlers.cframeload();
            check(
                'Mode 3 load after an earlier STOP: sent, loaded',
                [ctl.opsHex(), fns.consoleState.stepperLoaded],
                ['c2 d1 30 88 08 88', true]
            );
            await session.disconnect();
        }

        // The Mode 3 state. "Loaded" needs the frame count read to come back, on the
        // connection of the click and with no STOP since.
        const loadedPage = async (extra) => {
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            const st = page(ctl, undefined, extra);
            st.ui.els.cPat = { value: '1' };
            await st.session.connect();
            return st;
        };
        // A STOP while the frame count is read (the load itself was acknowledged).
        {
            const st = await loadedPage();
            const { session, ctl, ui, fns } = st;
            ctl.onRequest = (opcode) => {
                if (opcode === 0x88) ctl.block(60);
            };
            const click = fns.handlers.cframeload();
            await waitFor(ctl, () => ctl.count(0x88) >= 1, 'the frame count query');
            const stopped = session.stop();
            await click;
            await stopped;
            check(
                'Mode 3 load, a STOP while its frame count is read: not loaded',
                [
                    ctl.opsHex(),
                    fns.consoleState.stepperLoaded,
                    fns.consoleState.frameCount,
                    ui.els.cStepState.textContent,
                    ui.els.cFtApply.disabled
                ],
                ['c2 d1 08 88 30', false, null, 'not loaded · pat 1 · 0x70', true]
            );
            await session.disconnect();
        }
        // The frame count read fails (the connection ends while it is out): never loaded,
        // also when a pattern was loaded before, and the FicTrac application is disarmed.
        {
            class ApplyBridge extends FakeBridge {
                constructor(opts) {
                    super(opts);
                    this.applyCalls = [];
                }
                setApply(on) {
                    this.apply = !!on;
                    this.applyCalls.push(!!on);
                }
            }
            const st = await loadedPage({ BridgeClientLib: ApplyBridge });
            const { session, ctl, ui, fns } = st;
            await fns.handlers.cframeload();
            const before = [fns.consoleState.stepperLoaded, ui.els.cFtApply.disabled];
            ui.els.cFtApply.checked = true; // the user armed the FicTrac application
            session.bridge.setApply(true);
            const answer = ctl.answer;
            ctl.answer = (bytes, n) => (bytes[1] === 0x88 ? null : answer(bytes, n));
            const click = fns.handlers.cframeload();
            await waitFor(ctl, () => ctl.count(0x88) >= 2, 'the second frame count query');
            await session.disconnect();
            await click;
            check(
                'Mode 3 load, its frame count read fails: not loaded, the FicTrac application off',
                [
                    before,
                    fns.consoleState.stepperLoaded,
                    fns.consoleState.frameCount,
                    ui.els.cStepState.textContent,
                    ui.els.cFtApply.checked,
                    ui.els.cFtApply.disabled,
                    session.bridge.applyCalls
                ],
                [
                    [true, false],
                    false,
                    null,
                    'not loaded · pat 1 · its frame count could not be read · 0x70',
                    false,
                    true,
                    [true, false]
                ]
            );
        }
        // The frame count read times out (the connection stays, nobody stopped): the read
        // did not come back, so the stepper is not loaded.
        {
            const st = await loadedPage();
            const { session, ctl, ui, fns } = st;
            const answer = ctl.answer;
            ctl.answer = (bytes, n) => (bytes[1] === 0x88 ? null : answer(bytes, n));
            await fns.handlers.cframeload(); // (the link's own timeout: 0.5 s)
            check(
                'Mode 3 load, its frame count read times out: not loaded',
                [
                    ctl.opsHex(),
                    session.connected,
                    fns.consoleState.stepperLoaded,
                    ui.els.cStepState.textContent,
                    ui.els.cFtApply.disabled
                ],
                [
                    'c2 d1 08 88',
                    true,
                    false,
                    'not loaded · pat 1 · its frame count could not be read · 0x70',
                    true
                ]
            );
            await session.disconnect();
        }
        // A disconnect: what was loaded belongs to the connection that is gone (the line
        // of syncEnabled(), run here as the page runs it when the session is not connected).
        {
            const st = await loadedPage();
            const { session, ui, fns } = st;
            await fns.handlers.cframeload();
            ui.els.cFtApply.checked = true;
            fns.consoleState.frameCount = 3; // (this fake controller names no frame count)
            const before = [fns.consoleState.stepperLoaded, fns.consoleState.frameCount];
            await session.disconnect();
            fns.onDisconnected();
            check(
                'disconnect: the stepper is not loaded any more, the FicTrac application is off',
                [
                    before,
                    fns.consoleState.stepperLoaded,
                    fns.consoleState.frameCount,
                    ui.els.cStepState.textContent,
                    ui.els.cFtApply.checked,
                    ui.els.cFtApply.disabled
                ],
                [[true, 3], false, null, 'not loaded · 0x70', false, true]
            );
            // Armed with nothing loaded (a load that failed): disarmed all the same.
            ui.els.cFtApply.checked = true;
            fns.onDisconnected();
            check('disconnect, armed but not loaded: disarmed', ui.els.cFtApply.checked, false);
            checkBool(
                'that line is in the disconnect branch of syncEnabled()',
                /function syncEnabled\(\) \{[\s\S]{0,900}?if \(!on\) \{\n\s*sdListedThisConnection = false;\n\s*clearAutoStop\(\);\n[^\n]*\n\s*if \(consoleState\.stepperLoaded \|\| \$\('cFtApply'\)\.checked\) stepperUnload\('not loaded · 0x70'\);/.test(
                    studioSrc
                )
            );
        }

        // The post-mortem's last banner (the REAL Studio.handleControllerFault, with a
        // post-mortem that returns a chosen result). A reconnect that was refused because
        // the controller never reported ready has its one message already (#bootAlert, from
        // the gate): no banner beside it. Another controller: one banner that says so.
        {
            const fault = cut(
                'Studio.handleControllerFault = async function (summary) {',
                '\n};\n'
            );
            const lastBanners = async (res) => {
                const banners = [];
                const Studio = {
                    session: { connected: false },
                    soak: null,
                    telemetry: null,
                    controllerId: '01:02:03:04:05:06',
                    showBanner: (m) => banners.push(m),
                    rawLog() {},
                    drainTelemetry: async () => null
                };
                const window = {
                    StudioPostmortem: { createPostmortem: () => ({ run: async () => res }) }
                };
                new Function('Studio', 'window', 'Wire', fault)(Studio, window, Wire);
                const got = await Studio.handleControllerFault({ fault: 'test' });
                return [got === res, banners.slice(1)]; // [0]: "post-mortem probes running"
            };
            const refused = (outcome, reconnectCode) => ({
                outcome,
                reset: { reconnected: false, reconnectCode }
            });
            const wrong =
                'Post-mortem: another controller answered after the reset, so Studio did not ' +
                'connect to it — see the run log.';
            check(
                'post-mortem banner: none when the reconnect was refused as never ready',
                [
                    await lastBanners(refused('reset-failed', 'ARENA_NOT_READY')),
                    await lastBanners(refused('self-reset-failed', 'ARENA_NOT_READY'))
                ],
                [
                    [true, []],
                    [true, []]
                ]
            );
            check(
                'post-mortem banner: one that names the other controller',
                [
                    await lastBanners(refused('reset-failed', 'ARENA_WRONG_CONTROLLER')),
                    await lastBanners(refused('self-reset-failed', 'ARENA_WRONG_CONTROLLER'))
                ],
                [
                    [true, [wrong]],
                    [true, [wrong]]
                ]
            );
            check(
                'post-mortem banner: every other outcome as before',
                [
                    await lastBanners(refused('reset-failed', 'ARENA_NO_REPLY')),
                    await lastBanners({ outcome: 'reset-failed', reset: { reconnected: true } }),
                    await lastBanners({ outcome: 'transient' }),
                    (await lastBanners({ outcome: 'recovered', reset: {} }))[1].length
                ],
                [
                    [true, ['Post-mortem: reset-failed — see the run log.']],
                    [true, ['Post-mortem: reset-failed — see the run log.']],
                    [
                        true,
                        ['Controller answered normally again — transient stall, run still aborted.']
                    ],
                    1
                ]
            );
        }

        // Where the page asks: every run handler connects through Studio.readyForRun(), which
        // never returns true after a connect of its own; Studio.runOnce (the soak loop, a
        // remote-control start) asks Studio.runRefused(); a remote request asks
        // Studio.runRefusal() before it starts anything.
        const ready = cut('    Studio.readyForRun = async function (failPrefix) {', '\n    };\n');
        check(
            'three run handlers start with Studio.readyForRun(); runOnce asks Studio.runRefused() first',
            [
                (studioSrc.match(/if \(!\(await Studio\.readyForRun\('[^']*'\)\)\) return;/g) || [])
                    .length,
                /Studio\.runOnce = async function \(isExperiment\) \{\n    const doc = Studio\.currentDoc;\n    if \(Studio\.runRefused\(\)\) return null;/.test(
                    studioSrc
                )
            ],
            [3, true]
        );
        check(
            'readyForRun() returns true in one place: connected before the request',
            [
                (ready.match(/return true;/g) || []).length,
                /if \(ses\.connected\) return true;\n\s*try \{ await ses\.connect\(\); \}/.test(
                    ready
                ),
                /bootGateResult|waited/.test(ready)
            ],
            [1, true, false]
        );
        checkBool(
            'the remote request handler refuses before startRun()',
            /const refusal = d\.do === 'run' && Studio\.runRefusal \? Studio\.runRefusal\(\) : null;\n\s*if \(refusal\) \{\n\s*send\(RC\.buildStatus\(d\.request\.id, 'rejected', \{ detail: refusal \}\)\);[\s\S]{0,200}return;\n\s*\}\n\s*if \(d\.do === 'run'\) \{/.test(
                studioSrc
            )
        );
    }

    console.log("\n=== (w) the gate's writes fail: no answer at all is no connection ===");
    {
        const failingWrites = (ctl, when) => {
            const write = ctl.write.bind(ctl);
            let n = 0;
            ctl.write = async (b) => {
                if (when(n++)) throw new Error('the write failed (test)');
                return write(b);
            };
        };
        // Every write fails and nothing ever comes back: connect() must not resolve. It
        // rejects at the limit with "no reply" (not "not ready": nothing was heard) and the
        // port is closed.
        {
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            failingWrites(ctl, () => true);
            const { session, port, seen } = setup(ctl, { maxMs: 120, slowReplyMs: 40 });
            const t0 = Date.now();
            const r = await settle(session.connect());
            const took = Date.now() - t0;
            check(
                'every write fails: connect() rejects with "no reply" (not "not ready"), not connected',
                [r.ok, r.code, session.connected, session.starting],
                [false, 'ARENA_NO_REPLY', false, false]
            );
            checkBool(
                '…at the limit, and the message names the write error',
                took >= 110 &&
                    took < 400 &&
                    /every request failed: the write failed \(test\)/.test(r.error),
                took + ' ms: ' + r.error
            );
            const done = doneOf(seen);
            check(
                '…the gate ended "no_reply", the port was closed, and no reply was ever written',
                [done && done.outcome, port.closes, ctl.ops.length, session.bootGateResult],
                ['no_reply', 1, 0, null]
            );
            check(
                '…while it tried, it said "no answer yet", never "an answer that could not be read"',
                Array.from(new Set(statuses(seen))),
                ['no_reply']
            );
        }
        // A write that fails ONCE, then a controller that answers: asked again, connected.
        {
            const ctl = bootController(INFO_BOOT_FLAG, () => VALID);
            failingWrites(ctl, (n) => n === 0);
            const { session } = setup(ctl);
            const r = await settle(session.connect());
            check(
                'one failed write, then answers: asked again, connected and ready',
                [r.ok, session.connected, session.bootGateResult.outcome],
                [true, true, 'ready']
            );
            await session.disconnect();
        }
        // Answers that cannot be read ARE answers (an error status for the whole limit):
        // the controller is there and never said ready: "not ready", not "no reply".
        {
            const ctl = bootController(INFO_ERROR, () => VALID);
            const { session, port } = setup(ctl, { maxMs: 120 });
            const r = await settle(session.connect());
            check(
                'answers that cannot be read for the whole limit: "not ready" (an answer came), port closed',
                [r.ok, r.code, session.connected, port.closes],
                [false, 'ARENA_NOT_READY', false, 1]
            );
        }
        // Replies that belong to no request of the gate (an echo desync) for the whole
        // limit: frames came, so a controller is there. "Not ready", not "no reply".
        {
            const ctl = new FakeController(() => [2, 0, 0x99]);
            const { session, seen, port } = setup(ctl, { maxMs: 120 });
            const r = await settle(session.connect());
            check(
                'replies with the wrong opcode for the whole limit: "not ready", port closed',
                [r.ok, r.code, session.connected, port.closes, Array.from(new Set(statuses(seen)))],
                [false, 'ARENA_NOT_READY', false, 1, ['bad_reply']]
            );
        }
        // The controller answered once ("scan pending"), then every write fails: it was
        // heard, so the limit ends "not ready". Either way: no connection, port closed.
        {
            const ctl = bootController(INFO_BOOT_FLAG, () => PENDING);
            failingWrites(ctl, (n) => n >= 2);
            const { session, port } = setup(ctl, { maxMs: 120 });
            const r = await settle(session.connect());
            check(
                'heard once, then the writes fail: the limit ends "not ready", port closed',
                [r.ok, r.code, session.connected, port.closes],
                [false, 'ARENA_NOT_READY', false, 1]
            );
        }
    }

    console.log('\n=== (f) Arena Studio call sites ===');
    {
        const root = path.join(__dirname, '..');
        const studio = fs.readFileSync(path.join(root, 'arena_studio.html'), 'utf8');
        const a = studio.indexOf('(function bootWaitDialog()');
        const dialog = a < 0 ? '' : studio.slice(a, studio.indexOf('})();', a));
        checkBool('the Studio has the boot wait dialog code', dialog.length > 0);
        checkBool('it turns the session gate on', /ses\.enableBootGate\(\)/.test(dialog));
        checkBool(
            'it tolerates an arena-session.js without the gate',
            /typeof ses\.enableBootGate !== 'function'\) return/.test(dialog)
        );
        checkBool(
            'it shows the dialog only once the controller is known not to be ready',
            /e\.phase === 'waiting' && e\.waited\) show\(e\)/.test(dialog)
        );
        checkBool(
            'it closes on the done event and on disconnect',
            /e\.phase === 'done'\) \{\s*hide\(\)/.test(dialog) &&
                /ses\.on\('disconnect', hide\);/.test(dialog)
        );
        checkBool(
            'its timer closes a dialog whose gate is gone',
            /if \(ses\.bootWait\) \{ lockPage\(\); paint\(\); \} else hide\(\)/.test(dialog)
        );
        checkBool(
            'its button disconnects through the session, not the Connect button',
            /ses\.disconnect\(\)/.test(dialog) && !/toggleConnect/.test(dialog)
        );
        checkBool('the dialog itself sends nothing', !/\.send\(|sendBulkRead/.test(dialog));
        checkBool(
            'the overlay element exists and starts hidden',
            /id="bootWaitOverlay"[^>]*style="display:none"/.test(studio)
        );
        checkBool('the dialog text', /Controller is starting up: checking panels…/.test(studio));
        checkBool(
            'the dialog has a text for a controller that does not answer yet',
            /no_reply: 'Waiting for the controller to answer'/.test(dialog)
        );
        // A wait can last two minutes (the firmware check of panels that do not answer):
        // the dialog counts the seconds and names the limit of the phase, which the session
        // gives with every wait event. Not for "no answer yet": that ends by the silence time.
        checkBool(
            'the dialog names the limit of the phase beside the seconds ("at most")',
            /limitMs = e\.limitMs \|\| 0;/.test(dialog) &&
                /const most = limitMs > 0 && status !== 'no_reply' \? ' \(at most ' \+ Math\.round\(limitMs \/ 1000\) \+ ' s\)' : '';/.test(
                    dialog
                ) &&
                /\+ secs \+ ' s' \+ most \+/.test(dialog)
        );
        // The banners: "no answer" makes connect() reject, and the caller of connect() shows
        // that; a cancel shows none. The time limit makes it reject too (ARENA_NOT_READY):
        // ONE message for it, shown by this code at the gate's done event, with a link to
        // the Arena Console page; the callers of connect() show no banner for that code
        // (the behavior is in the headless page check).
        const alertFn = dialog.slice(
            dialog.indexOf('function bootAlert(e) {'),
            dialog.indexOf('function paint(')
        );
        checkBool(
            'the done event of a timed-out gate shows the message; no other outcome does',
            /if \(e\.outcome === 'timeout'\) bootAlert\(e\);/.test(dialog) &&
                (dialog.match(/e\.outcome === '/g) || []).length === 1
        );
        checkBool(
            'the message: the text, the limit from the event, a link to the Arena Console page',
            /'The controller did not report ready within ' \+ secs \+ ' s, so Studio did not connect\. ' \+\s*'Power-cycle the arena and connect again\. To look at the controller as it is, open the ', a, '\.'\)/.test(
                alertFn
            ) &&
                /const secs = Math\.round\(\(e\.limitMs \|\| 25000\) \/ 1000\);/.test(alertFn) &&
                /a\.href = 'arena_console\.html';/.test(alertFn) &&
                /a\.textContent = 'Arena Console page';/.test(alertFn) &&
                !/innerHTML/.test(alertFn)
        );
        checkBool(
            'the message has its own element with a ✕, no timer; a new connect or a connection clears it',
            /id="bootAlert" role="alert"><span id="bootAlertTxt"><\/span><button type="button" id="bootAlertClose"/.test(
                studio
            ) &&
                !/setTimeout/.test(alertFn) &&
                /\$\('bootAlertClose'\)\.addEventListener\('click', \(\) => bootAlert\(null\)\);/.test(
                    dialog
                ) &&
                /if \(e\.phase === 'probe'\) \{ bootAlert\(null\); refreshState\(\); \}/.test(
                    dialog
                ) &&
                /ses\.on\('state', \(\) => \{ if \(ses\.connected\) bootAlert\(null\); \}\);/.test(
                    dialog
                )
        );
        checkBool(
            'the callers of connect() show no banner for a cancel or for "not ready" (shown once, above)',
            /function connectNotReady\(e\) \{ return !!\(e && e\.code === 'ARENA_NOT_READY'\); \}/.test(
                studio
            ) &&
                /function connectQuiet\(e\) \{ return connectCancelled\(e\) \|\| connectNotReady\(e\); \}/.test(
                    studio
                ) &&
                (studio.match(/if \(!connectQuiet\(e\)\) showBanner\(/g) || []).length === 2 &&
                !/if \(!connectCancelled\(e\)\) showBanner\(/.test(studio)
        );
        // Three states only: nothing of the "connected, not ready" state is left in the page.
        check(
            'the page has no "not ready" state: no notReady, no allowlist, no notice class',
            [
                '.notReady',
                'notReadyReason',
                'allowedWhileNotReady',
                'NOT_READY_READS',
                "'notready'",
                'syncNotReady'
            ].filter((w) => studio.indexOf(w) >= 0),
            []
        );
        checkBool(
            'its key handler leaves the keys to the remote STOP dialog',
            /if \(!open\) return;[\s\S]{0,400}if \(!\$\('remoteStopModal'\)\.hidden\) return;/.test(
                dialog
            )
        );

        // The Connect button and Studio.readyForRun (the run handlers' way to a connection) are
        // the only code of the page that calls connect(): it can take up to about 2 minutes.
        const calls = studio
            .split('\n')
            .filter((l) =>
                /= Studio\.session\.connect\(\)|await [\w.]*(session|ses)\.connect\(\)/.test(l)
            );
        check('two callers of session.connect() in the page', calls.length, 2);
        // The dialog is modal: everything else on the page is inert while it shows.
        checkBool(
            'the dialog makes the rest of the page inert while it shows, and gives it back',
            /\$\('bootWaitOverlay'\)\.style\.display = 'flex';\s*lockPage\(\);/.test(dialog) &&
                /\$\('bootWaitOverlay'\)\.style\.display = 'none';\s*unlockPage\(\);/.test(
                    dialog
                ) &&
                /el\.setAttribute\('inert', ''\);\s*inerted\.push\(el\);/.test(dialog) &&
                /inerted\.forEach\(\(el\) => el\.removeAttribute\('inert'\)\);/.test(dialog)
        );
        checkBool(
            'Tab goes to the Disconnect button wherever the focus was (before the "outside" rule)',
            /if \(e\.key === 'Tab'\) \{ e\.preventDefault\(\); if \(e\.type === 'keydown'\) \$\('bootWaitDisconnect'\)\.focus\(\); \}[^\n]*\n\s*else if \(!\$\('bootWaitOverlay'\)\.contains\(e\.target\)\) e\.preventDefault\(\);/.test(
                dialog
            )
        );
        check(
            'its only control is Disconnect',
            studio
                .slice(
                    studio.indexOf('id="bootWaitOverlay"'),
                    studio.indexOf('<!-- ===== BODY =====')
                )
                .match(/<(button|input|select|textarea|a)\b/g) || [],
            ['<button']
        );
        checkBool(
            'the Console Mode 3 load marks the stepper as loaded in one place only (its behavior: section (p))',
            (studio.match(/consoleState\.stepperLoaded = true;/g) || []).length === 1
        );
        // The Console display handlers that await before they write: the guard at the
        // click, and again right before the write (the behavior is in section (p)).
        checkBool(
            'trial params and the Mode 3 load take the guard first and ask it again before send()',
            /ctrial: \(\) => \{\n\s*const go = displayGuard\('trial params'\);[^\n]*\n\s*if \(!go\) return;/.test(
                studio
            ) &&
                /if \(!\(await patGeometryOk\(p\.patternId, 'trial params'\)\)\) return;\n\s*if \(!go\(\)\) return;/.test(
                    studio
                ) &&
                /cframeload: async \(\) => \{\n\s*const go = displayGuard\('Mode 3 load'\);[^\n]*\n\s*if \(!go\) return;/.test(
                    studio
                ) &&
                /if \(!\(await patGeometryOk\(pat, 'Mode 3 load'\)\)\) return;\n\s*if \(!go\(\)\) return;[^\n]*\n\s*const loaded = await send\(/.test(
                    studio
                )
        );
        // The automatic configuration after a connect runs at the connect, as before the
        // gate: a connected session is a ready one.
        checkBool(
            'the connect-time setup, the rig apply and the telemetry setup are not held back',
            /if \(on && !sdListedThisConnection\) \{/.test(studio) &&
                /waiting: \(\) => !!Studio\.controllerInitBusy,/.test(studio)
        );
        // One reader of the gate's two replies (js/arena-session.js).
        {
            const ses = fs.readFileSync(path.join(root, 'js/arena-session.js'), 'utf8');
            const body = (name) => {
                const a2 = ses.indexOf('        async ' + name + '(');
                return a2 < 0 ? '' : ses.slice(a2, ses.indexOf('\n        }\n', a2));
            };
            const gate = body('_runBootGate');
            checkBool(
                'the gate reads 0xC2 and 0xD1 through readBootReply() only; the one other reader of 0xC2 (usesBlockReads) uses it too',
                /readBootReply\(W, what, resp\)/.test(gate) &&
                    (ses.match(/readBootReply\(/g) || []).length === 3 &&
                    /readBootReply\(\s*W,\s*'info',/.test(body('usesBlockReads')) &&
                    !/decodeControllerInfo|decodePanelInventory|featuresTruncated/.test(gate) &&
                    // No bit is numbered in the session: the wire module's names are used.
                    !/featureBit|pendingFlag|busyFlag|healthCapabilityBit|info\.capability\b|info\.featureBits/.test(
                        ses
                    ) &&
                    (ses.match(/W\.decodeControllerInfo/g) || []).length === 1 &&
                    (ses.match(/decode\(W\.decodePanelInventory\)/g) || []).length === 1
            );
        }
        checkBool(
            'the raw hex sender is marked as a display command',
            /'RAW ' \+ hex\(Uint8Array\.from\(parts\)\), \{ display: true \}\)/.test(studio)
        );
        const t = studio.indexOf('async function toggleConnect() {');
        const toggle = t < 0 ? '' : studio.slice(t, studio.indexOf('function showBanner(msg)', t));
        checkBool(
            'the Connect button ignores a click while a connect is in progress',
            /if \(Studio\.session\.starting\) return;/.test(toggle)
        );
        checkBool(
            'the Connect handler shows "Connect failed" except for a cancel and for "not ready"',
            /if \(!connectQuiet\(e\)\) showBanner\('Connect failed: '/.test(toggle) &&
                /e\.code === 'ARENA_CONNECT_CANCELLED'/.test(toggle)
        );
        const s = studio.indexOf('function refreshState() {');
        const refresh = s < 0 ? '' : studio.slice(s, s + 1200);
        checkBool(
            'the Connect button says "Connecting…" and is disabled while starting',
            /starting \? 'Connecting…' : 'Connect'/.test(refresh) &&
                /\$\('connectBtn'\)\.disabled = starting;/.test(refresh)
        );

        const leftovers = [
            'arena_studio.html',
            'js/arena-session.js',
            'js/studio-postmortem.js'
        ].filter((f) =>
            /bootGateSettled|sendsHeld|_throughHold/.test(
                fs.readFileSync(path.join(root, f), 'utf8')
            )
        );
        check('no hold-queue name is left in the page or the modules', leftovers, []);
        checkBool(
            'no page code depends on a send being refused during startup',
            !/ARENA_STARTING_UP/.test(studio)
        );
        // One cache key for the two modules of the gate, so a cached arena-session.js
        // without it cannot meet the new page (the dialog would silently stay off).
        const key = (file) => {
            const m = studio.match(
                new RegExp('<script src="js/' + file + '\\?v=([\\w-]+)"></script>')
            );
            return m ? m[1] : null;
        };
        const sessionKey = key('arena-session\\.js');
        checkBool(
            'arena-session.js is loaded with a new cache key',
            /^\d{8}-[\w-]+$/.test(sessionKey || '') && sessionKey !== '20261015-bridge-lost',
            sessionKey
        );
        check('arena-link.js is loaded with the same key', key('arena-link\\.js'), sessionKey);
        // …and the fault post-mortem, which reads how the gate ended (an older one would
        // count a controller that never reported ready as recovered).
        check(
            'studio-postmortem.js is loaded with the same key',
            key('studio-postmortem\\.js'),
            sessionKey
        );

        check(
            'arena-wire-g6.js is loaded with the same key',
            key('arena-wire-g6\\.js'),
            sessionKey
        );
        // The old Console page loads the same modules and calls the session's block
        // readers: the same keys there, or a cached older module meets the new page.
        const consoleHtml = fs.readFileSync(path.join(root, 'arena_console.html'), 'utf8');
        const consoleKey = (file) => {
            const m = consoleHtml.match(
                new RegExp('<script src="js/' + file + '\\?v=([\\w-]+)"></script>')
            );
            return m ? m[1] : null;
        };
        check(
            'arena_console.html loads wire, link and session with the same key',
            ['arena-wire-g6\\.js', 'arena-link\\.js', 'arena-session\\.js'].map(consoleKey),
            [sessionKey, sessionKey, sessionKey]
        );
        // The "reading SD card…" lock (issue 311) is taken at every listing, whatever the
        // gate said: "panels ready" says nothing about the SD card.
        const b = studio.indexOf('const scan = ++patScanGen;');
        const lock = b < 0 ? '' : studio.slice(b, b + 400);
        checkBool(
            'the SD listing lock does not depend on the gate',
            /if \(fileCount && Studio\.session && Studio\.session\.connected\) \{\s*patScanLock\(true\)/.test(
                lock
            ) && !/bootGateResult/.test(lock)
        );
        checkBool(
            'the lock and its 8 s limit are still there',
            /const PAT_SCAN_MAX_MS = 8000;/.test(studio) &&
                /function patScanLock\(on\)/.test(studio)
        );
    }

    console.log('\n=== Summary ===');
    console.log(`${totalChecks - failures} / ${totalChecks} checks passed`);
    finishedAll = true;
    process.exit(failures === 0 ? 0 : 1);
}

main().catch((e) => {
    console.error('test harness error:', e);
    process.exit(1);
});
