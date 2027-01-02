#!/usr/bin/env node
/**
 * Tests for js/studio-postmortem.js — the controller-fault lifecycle (fw #50)
 * with a FAKED session (no hardware, no Web Serial): quiet period + rx flush,
 * confirmation probe, probe window, halt vs reset-continue, MAC identity check,
 * typed `probe` rows into the bridge log.
 *
 * Run: node tests/test-studio-postmortem.js
 */
'use strict';

const PM = require('../js/studio-postmortem.js');
const Wire = require('../js/arena-wire-g6.js');

let totalChecks = 0;
let failures = 0;
function check(name, got, expected) {
    totalChecks++;
    const ok = JSON.stringify(got) === JSON.stringify(expected);
    console.log(
        `  ${ok ? 'PASS' : 'FAIL'}  ${name}: got ${JSON.stringify(got)}, expected ${JSON.stringify(expected)}`
    );
    if (!ok) failures++;
}
function checkBool(name, ok, info) {
    totalChecks++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${info ? ' — ' + info : ''}`);
    if (!ok) failures++;
}

// A controller model: answers by opcode with a configurable delay; `wedged`
// makes every reply take `slowMs` (> the probe threshold) or time out.
function makeSession(model) {
    const rows = [];
    const sent = [];
    let clock = 0;
    const session = {
        connected: true,
        bridge: { logging: true, log: (o) => rows.push(o) },
        flushed: 0,
        flushRx() {
            this.flushed++;
            return 3;
        },
        reconnectCalls: 0,
        async reconnect() {
            this.reconnectCalls++;
            if (model.reconnectFails) throw new Error('reconnect: no granted port came back');
            model.afterReset && model.afterReset();
            this.connected = true;
            return {};
        },
        async send(bytes, opts) {
            const cmd = bytes[1];
            sent.push({ cmd, timeoutMs: opts && opts.timeoutMs });
            const r = model.reply(cmd, opts);
            if (r === 'timeout') {
                clock += (opts && opts.timeoutMs) || 500;
                throw new Error(
                    'response timeout after ' +
                        ((opts && opts.timeoutMs) || 500) +
                        ' ms (cmd 0x' +
                        cmd.toString(16) +
                        ')'
                );
            }
            clock += r.dt || 2;
            return r.frame;
        }
    };
    const deps = {
        session,
        wire: Wire,
        now: () => clock,
        sleep: async (ms) => {
            clock += ms;
        },
        log: () => {}
    };
    return { session, rows, sent, deps, tick: (ms) => (clock += ms) };
}

const ok = (cmd, payload) =>
    Uint8Array.from([2 + (payload || []).length, 0x00, cmd].concat(payload || []));
const macA = [0x04, 0xe9, 0xe5, 0x12, 0x91, 0xc0];
const infoFrame = (mac, cap) => ok(0xc2, [2, cap == null ? 0xa3 : cap].concat(mac || macA));
const u32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
function healthFrame(fields) {
    const f = Object.assign(
        {
            flags: 0x03, // SD mounted, pattern open; 0x04 = a display is running
            prevBreadcrumb: 0,
            prevSlowOp: 1,
            prevSlowUs: 1300000,
            resetCause: 0x00000800,
            loopMax1sUs: 300
        },
        fields || {}
    );
    const p = [1, f.flags].concat(
        u32(1000),
        u32(500),
        u32(4000),
        u32(f.loopMax1sUs),
        u32(10),
        u32(2000),
        [0],
        u32(0),
        u32(7),
        u32(9),
        u32(11),
        [4],
        [5, 0],
        u32(f.resetCause),
        [f.prevBreadcrumb],
        u32(123),
        [0x01, f.prevSlowOp],
        u32(f.prevSlowUs),
        [2],
        u32(4200)
    );
    return ok(0xca, p);
}

// The rejections of the REAL ArenaLink (js/arena-link.js) for a request that is refused
// on a link that is not connected, one still queued when the port is closed, and one that
// was written and is in flight when the port is closed.
async function realLinkErrors() {
    const ArenaLink = require('../js/arena-link.js');
    const waiters = [];
    const reader = {
        read: () => new Promise((resolve) => waiters.push(resolve)),
        cancel: async () => waiters.splice(0).forEach((w) => w({ value: undefined, done: true })),
        releaseLock() {}
    };
    const port = {
        open: async () => {},
        close: async () => {},
        readable: { getReader: () => reader },
        writable: { getWriter: () => ({ write: async () => {}, releaseLock() {} }) }
    };
    Object.defineProperty(global, 'navigator', {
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
    const link = new ArenaLink({});
    const caught = (p) =>
        p.then(
            () => null,
            (e) => e
        );
    const out = {};
    out['refused: not connected'] = await caught(link.send([1, 0x01]));
    await link.connect();
    const inflight = caught(link.send([1, 0xc2], { timeoutMs: 1000 }));
    const queued = caught(link.send([1, 0x01]));
    await new Promise((r) => setTimeout(r, 5));
    await link.close();
    out['in flight when the port closed'] = await inflight;
    out['queued when the port closed'] = await queued;
    return out;
}

// Healthy controller: every reply fast and ok.
function healthyModel() {
    return {
        reply(cmd) {
            if (cmd === 0xc2) return { frame: infoFrame(), dt: 2 };
            if (cmd === 0xca) return { frame: healthFrame(), dt: 2 };
            if (cmd === 0x33) return { frame: ok(0x33, u32(1234)), dt: 1 };
            if (cmd === 0x72) return { frame: ok(0x72, [5, 0, 200, 0]), dt: 1 };
            if (cmd === 0x01) return { frame: ok(0x01), dt: 2 };
            return { frame: ok(cmd), dt: 1 };
        }
    };
}
// Wedged controller: every reply slow (300 ms) or, when `dead`, timing out. Its own
// health reading says so too (loop_max_1s 300 ms) — that is what distinguishes it from a
// slow HOST talking to a healthy controller (hostSlowModel below).
function wedgedModel(opts) {
    opts = opts || {};
    const m = {
        wedged: true,
        reply(cmd) {
            if (!m.wedged) return healthyModel().reply(cmd);
            if (opts.dead) return 'timeout';
            if (cmd === 0xca) {
                return {
                    frame: healthFrame({ loopMax1sUs: (opts.slowMs || 300) * 1000 }),
                    dt: opts.slowMs || 300
                };
            }
            const h = healthyModel().reply(cmd);
            return { frame: h.frame, dt: opts.slowMs || 300 };
        },
        afterReset() {
            if (!opts.stayWedged) m.wedged = false;
        }
    };
    return m;
}

// Slow HOST, healthy controller: the link is up but every round trip takes `slowMs`
// (Windows lab PC, 2026-09-15). The controller's health says its loop is fast. A link
// drop on such a host must still be judged "recovered" after reconnect.
function hostSlowModel(opts) {
    opts = opts || {};
    const slow = opts.slowMs || 70;
    const m = {
        wedged: true,
        dropAfter: opts.dropAfter, // reconnect() flips wedged=false → link-drop path
        reply(cmd) {
            const h = healthyModel().reply(cmd);
            return { frame: h.frame, dt: slow };
        },
        afterReset() {
            m.wedged = false;
        }
    };
    return m;
}

(async () => {
    console.log('=== transient stall: confirmation probe answers fast → no lifecycle ===');
    {
        const t = makeSession(healthyModel());
        const pm = PM.createPostmortem(t.deps);
        const res = await pm.run({ policy: 'reset-continue' });
        check('outcome transient', res.outcome, 'transient');
        check('quiet period flushed rx', t.session.flushed, 1);
        check(
            'only the confirmation 0xC2 was sent',
            t.sent.map((s) => s.cmd),
            [0xc2]
        );
        check('confirmation used the long timeout', t.sent[0].timeoutMs, 2000);
        check(
            'phases logged',
            t.rows.map((r) => r.phase),
            ['begin', 'quiet', 'confirm', 'end']
        );
        checkBool('no reset attempted', t.session.reconnectCalls === 0);
    }

    console.log('\n=== wedged (slow replies), halt policy: probe window, no reset ===');
    {
        const t = makeSession(wedgedModel({ slowMs: 300 }));
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 5000, probeEveryMs: 2000 } })
        );
        const res = await pm.run({ policy: 'halt', faultDetail: { failures: 3 } });
        check('outcome halted', res.outcome, 'halted');
        checkBool('confirmed (slow ok reply is still a wedge)', res.confirmed === true);
        checkBool(
            'several probe passes ran',
            res.window.passes >= 2,
            'passes=' + res.window.passes
        );
        const names = t.rows.filter((r) => r.phase === 'window').map((r) => r.name);
        checkBool(
            'probe set covers RAM + SD commands',
            names.includes('frames_sent') &&
                names.includes('pattern_info_1') &&
                names.includes('firmware_info')
        );
        checkBool('health probed (capability present)', names.includes('health'));
        const probes = t.rows.filter((r) => r.phase === 'window' && r.dt != null);
        checkBool(
            'probes used 5 s timeouts',
            t.sent
                .filter((s) => s.cmd !== 0xc2 || s.timeoutMs === 5000)
                .every((s) => s.timeoutMs === 5000 || s.timeoutMs === 2000)
        );
        checkBool(
            'probe rows carry raw reply hex + decoded payload',
            probes.every((r) => typeof r.resp === 'string') && probes.some((r) => r.decoded)
        );
        check('window summary flags degraded', res.window.summary.degraded, true);
        check('window summary max dt', res.window.summary.maxDt, 300);
        checkBool(
            'SD vs RAM medians both reported',
            res.window.summary.medianDtSd === 300 && res.window.summary.medianDtRam === 300
        );
        checkBool(
            'no reset attempted under halt',
            !t.sent.some((s) => s.cmd === 0x01) && t.session.reconnectCalls === 0
        );
        checkBool(
            'begin row records the fault detail',
            t.rows[0].fault && t.rows[0].fault.failures === 3
        );
    }

    console.log('\n=== wedged (dead), halt: everything times out, summary says unresponsive ===');
    {
        const t = makeSession(wedgedModel({ dead: true }));
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'halt' });
        check('outcome halted', res.outcome, 'halted');
        check('unresponsive', res.window.summary.unresponsive, true);
        checkBool('timeouts counted', res.window.summary.timeouts > 0);
        const probe = t.rows.find((r) => r.phase === 'window');
        check(
            'timed-out probe row: status/ok null + error',
            [probe.status, probe.ok, /timeout/.test(probe.error)],
            [null, null, true]
        );
    }

    console.log('\n=== wedged, reset-continue: reset → reconnect → MAC verified → recovered ===');
    {
        const t = makeSession(wedgedModel({ slowMs: 200 }));
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('outcome recovered', res.outcome, 'recovered');
        checkBool(
            'SYSTEM_RESET sent with its own timeout',
            t.sent.some((s) => s.cmd === 0x01 && s.timeoutMs === 3000)
        );
        check('reconnect called once', t.session.reconnectCalls, 1);
        check('identity verified against the pre-reset MAC', res.reset.identityOk, true);
        check(
            'post-reset probe surfaces the previous boot slowest op',
            res.reset.prevSlowOp === undefined ? res.reset.prevBreadcrumb : res.reset.prevSlowOp,
            'idle'
        );
        checkBool('post-reset summary not degraded', res.reset.postSummary.degraded === false);
        const end = t.rows[t.rows.length - 1];
        check('end row', [end.phase, end.outcome], ['end', 'recovered']);
        const rr = t.rows.find((r) => r.name === 'reconnect');
        checkBool('reconnect row carries resetCause + breadcrumb', rr && rr.resetCause === 0x800);
    }

    console.log(
        '\n=== reset-continue: reconnect() resolves when the controller has started up ==='
    );
    // With the session's boot gate on, reconnect() resolves only when the controller has
    // started up, and rejects when it never answered or never reported ready. The
    // post-mortem needs no wait of its own: it reads how the gate ended, for its record.
    const withGate = (t, ms, result) => {
        const reopen = t.session.reconnect;
        t.session.reconnect = async function (o) {
            const port = await reopen.call(this, o);
            t.tick(ms); // the boot wait, inside reconnect()
            this.bootGateResult = result;
            return port;
        };
    };
    {
        const t = makeSession(wedgedModel({ slowMs: 200 }));
        withGate(t, 6000, { outcome: 'ready', elapsedMs: 6000, waited: true });
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('outcome recovered', res.outcome, 'recovered');
        check('the wait is in the record', res.reset.bootWait, { outcome: 'ready', ms: 6000 });
        checkBool(
            'the reconnect time includes it',
            res.reset.reconnectDt >= 6000,
            res.reset.reconnectDt
        );
        checkBool('post-reset summary not degraded', res.reset.postSummary.degraded === false);
        checkBool(
            'no post-reset probe time includes the wait',
            res.reset.post.every((r) => !(r.dt >= 6000))
        );
        check('one reconnect() call, no other wait', t.session.reconnectCalls, 1);
    }
    {
        // A controller that was ready at once (or firmware without the flag): nothing to record.
        const t = makeSession(wedgedModel({ slowMs: 200 }));
        withGate(t, 0, { outcome: 'ready', elapsedMs: 40, waited: false });
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('ready at once: outcome recovered', res.outcome, 'recovered');
        check('ready at once: no boot wait in the record', res.reset.bootWait, undefined);
    }

    console.log('\n=== reconnect() rejects during the boot wait → the recovery ends there ===');
    for (const [label, code, message] of [
        [
            'the controller never answered',
            'ARENA_NO_REPLY',
            'The controller did not answer for 29 s. Check power and USB, then connect again.'
        ],
        [
            'the controller never reported ready',
            'ARENA_NOT_READY',
            'The controller did not report ready within 25 s (last answer: panel scan pending), ' +
                'so the connection was closed. Power-cycle the arena and connect again.'
        ],
        [
            'the operator disconnected',
            'ARENA_CONNECT_CANCELLED',
            'Connecting was cancelled: disconnected while the controller was starting up.'
        ]
    ]) {
        const t = makeSession(wedgedModel({ slowMs: 200 }));
        let sentAtReject = null;
        t.session.reconnect = async function () {
            this.reconnectCalls++;
            this.connected = false; // the session closed the port before it rejected
            sentAtReject = t.sent.length;
            const e = new Error(message);
            e.code = code;
            throw e;
        };
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check(label + ': outcome reset-failed', res.outcome, 'reset-failed');
        check(label + ': nothing was sent afterwards', t.sent.length, sentAtReject);
        check(
            label + ': recorded as not reconnected, with the reason and its code',
            [res.reset.reconnected, res.reset.reconnectError, res.reset.reconnectCode],
            [false, message, code]
        );
        checkBool(
            label + ': no identity or health claim',
            res.reset.identityOk === undefined &&
                res.reset.health === undefined &&
                res.reset.postSummary === undefined
        );
        const row = t.rows.find((r) => r.name === 'reconnect');
        checkBool(label + ': the log row says so', !!row && row.reconnected === false);
    }

    console.log('\n=== the controller never reported ready after a reset of its own ===');
    {
        // The self-reset path: the session's boot gate ran into its time limit, so
        // reconnect() rejected (ARENA_NOT_READY) and the port is closed again. Not recovered,
        // nothing more is sent, and no "not ready" state is recorded: there is none.
        const t = makeSession(wedgedModel({ slowMs: 200 }));
        t.session.connected = false;
        let sentAtReject = null;
        t.session.reconnect = async function () {
            this.reconnectCalls++;
            this.connected = false;
            t.tick(25000);
            sentAtReject = t.sent.length;
            throw Object.assign(new Error('The controller did not report ready within 25 s'), {
                code: 'ARENA_NOT_READY'
            });
        };
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'halt' });
        check('self-reset, never ready: outcome', res.outcome, 'self-reset-failed');
        check('self-reset, never ready: recovered false', res.recovered, false);
        check(
            'self-reset, never ready: not reconnected, with the code',
            [res.reset.reconnected, res.reset.reconnectCode],
            [false, 'ARENA_NOT_READY']
        );
        check('self-reset, never ready: nothing was sent afterwards', t.sent.length, sentAtReject);
        checkBool(
            'self-reset, never ready: no "not ready" record, no boot wait, no probes',
            !('bootNotReady' in res.reset) &&
                res.reset.bootWait === undefined &&
                res.reset.postSummary === undefined
        );
    }
    {
        // Firmware without the flag is no veto.
        const t = makeSession(wedgedModel({ slowMs: 200 }));
        withGate(t, 800, { outcome: 'not_needed', elapsedMs: 800, waited: true });
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('gate ended "not_needed": recovered', res.outcome, 'recovered');
        check('gate ended "not_needed": no display claim', res.reset.displayActive, undefined);
    }

    console.log('\n=== a display still running at the reconnect: the controller did not reset ===');
    {
        // After SYSTEM_RESET the reconnect's gate ends "display_active": a display is
        // running, so the controller did not reset. The probes afterwards are healthy,
        // and the outcome is still not "recovered" (the soak does not continue).
        const t = makeSession(wedgedModel({ slowMs: 200 }));
        withGate(t, 800, { outcome: 'display_active', elapsedMs: 800, waited: true });
        const said = [];
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, {
                log: (msg) => said.push(msg),
                opts: { probeWindowMs: 1000, probeEveryMs: 500 }
            })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('display active after the reset: outcome', res.outcome, 'reset-failed');
        check('display active after the reset: recorded', res.reset.displayActive, true);
        checkBool(
            'display active after the reset: the probes ran and were healthy (only this vetoes)',
            res.reset.identityOk === true &&
                res.reset.postSummary.answered > 0 &&
                res.reset.postSummary.degraded === false &&
                res.reset.postSummary.failedRequired === 0
        );
        const row = t.rows.find((r) => r.name === 'reconnect');
        checkBool('display active after the reset: in the durable record', row.displayActive);
        checkBool(
            'display active after the reset: the log says so, never "recovered"',
            said.some((x) => x === '⚠ a display is still running: the controller did not reset') &&
                said.some((x) =>
                    /a display is still running: the controller did not reset — halting/.test(x)
                ) &&
                !said.some((x) => /controller recovered|did NOT recover/.test(x))
        );
    }
    {
        // A read error while a display runs: the link dropped, the post-mortem takes the
        // self-reset path, and the reconnect finds the ORIGINAL display still running.
        // That controller did not reset itself.
        const t = makeSession(healthyModel());
        t.session.connected = false; // the link dropped (a serial read error)
        withGate(t, 400, { outcome: 'display_active', elapsedMs: 400, waited: true });
        const said = [];
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, {
                log: (msg) => said.push(msg),
                opts: { probeWindowMs: 1000, probeEveryMs: 500 }
            })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check(
            'read error, the display still runs: outcome',
            [res.outcome, res.recovered, res.selfReset],
            ['self-reset-failed', false, true]
        );
        check('read error, the display still runs: recorded', res.reset.displayActive, true);
        check(
            'read error, the display still runs: no SYSTEM_RESET was sent',
            t.sent.some((x) => x.cmd === 0x01),
            false
        );
        checkBool(
            'read error, the display still runs: the log says so, never "came back"',
            said.some((x) =>
                /a display is still running: the controller did not reset — halting/.test(x)
            ) && !said.some((x) => /came back/.test(x))
        );
    }
    {
        // The gate did not ask: with the boot scan and the fingerprint sweep done it
        // answers 'ready' without a health request (and 'not_needed' on firmware without
        // the boot feature). The post-mortem's OWN health replies of this reconnect say
        // that a display runs. A controller that has reset runs none: no recovery.
        // Each reading vetoes on its own: [first, second] = which one reports a display.
        const cases = [
            [true, true],
            [true, false],
            [false, true]
        ];
        for (const gate of ['ready', 'not_needed']) {
            for (const dropped of [false, true]) {
                for (const [first, second] of cases) {
                    // Reset sent: a wedged controller that answers again after the reset.
                    // Link dropped: a healthy one. Its health replies after that are
                    // counted: the first is 'post-reset-first', the second 'post-reset'.
                    const m = dropped ? healthyModel() : wedgedModel({ slowMs: 200 });
                    const reply = m.reply;
                    let nth = 0;
                    m.reply = (cmd) => {
                        if (cmd !== 0xca || !(dropped || !m.wedged)) return reply(cmd);
                        nth++;
                        const active = nth === 1 ? first : second;
                        return { frame: healthFrame({ flags: active ? 0x07 : 0x03 }), dt: 2 };
                    };
                    const t = makeSession(m);
                    if (dropped) t.session.connected = false; // a serial read error
                    withGate(t, 40, { outcome: gate, elapsedMs: 40, waited: false });
                    const said = [];
                    const pm = PM.createPostmortem(
                        Object.assign({}, t.deps, {
                            log: (msg) => said.push(msg),
                            opts: { probeWindowMs: 1000, probeEveryMs: 500 }
                        })
                    );
                    const res = await pm.run({ policy: 'reset-continue' });
                    const named = [];
                    if (first) named.push('post-reset-first');
                    if (second) named.push('post-reset');
                    const tag =
                        'gate ' +
                        gate +
                        (dropped ? ', link dropped' : ', reset sent') +
                        ', display in ' +
                        named.join(' + ') +
                        ': ';
                    check(
                        tag + 'not a recovery',
                        [res.outcome, !!res.recovered],
                        [dropped ? 'self-reset-failed' : 'reset-failed', false]
                    );
                    check(tag + 'recorded', res.reset.displayActive, true);
                    check(tag + 'the reading is named', res.reset.displayActiveHealth, named);
                    const row = t.rows.find((r) => r.name === 'reconnect');
                    check(
                        tag + 'in the durable record',
                        [row.displayActive, row.displayActiveHealth],
                        [true, named]
                    );
                    checkBool(
                        tag + 'the log says so once, never "recovered" or "came back"',
                        said.filter(
                            (x) =>
                                x === '⚠ a display is still running: the controller did not reset'
                        ).length === 1 &&
                            !said.some((x) => /controller recovered|came back/.test(x))
                    );
                }
            }
        }
    }
    {
        // Only the gate of THIS reconnect counts: a result left from the connection before
        // (a reconnect() that found the link still up runs no new gate) says nothing.
        const t = makeSession(wedgedModel({ slowMs: 200 }));
        t.session.bootGateResult = { outcome: 'display_active', elapsedMs: 300, waited: true };
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check(
            'an old "display_active" result, no new gate: not taken as a running display',
            [res.outcome, res.reset.displayActive],
            ['recovered', undefined]
        );
    }

    console.log('\n=== the reconnect names its controller (expectMac) ===');
    {
        // The session's boot gate checks the unit before the session is connected: the
        // post-mortem passes the MAC of the connection it is recovering.
        const cases = [
            [
                'given by the page',
                { policy: 'reset-continue', expectMac: 'AA:BB:CC:DD:EE:FF' },
                'AA:BB:CC:DD:EE:FF'
            ],
            ['read at the confirmation probe', { policy: 'reset-continue' }, '04:E9:E5:12:91:C0']
        ];
        for (const [label, args, expected] of cases) {
            const t = makeSession(wedgedModel({ slowMs: 200 }));
            const calls = [];
            const reopen = t.session.reconnect;
            t.session.reconnect = async function (o) {
                calls.push(o);
                return reopen.call(this, o);
            };
            const pm = PM.createPostmortem(
                Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
            );
            await pm.run(args);
            check(
                'expected MAC ' + label + ': passed to reconnect()',
                calls.map((o) => o.expectMac),
                [expected]
            );
        }
        {
            // The self-reset path, with the MAC the page knows.
            const t = makeSession(healthyModel());
            t.session.connected = false;
            const calls = [];
            const reopen = t.session.reconnect;
            t.session.reconnect = async function (o) {
                calls.push(o);
                return reopen.call(this, o);
            };
            const pm = PM.createPostmortem(Object.assign({}, t.deps));
            await pm.run({ policy: 'halt', expectMac: '04:E9:E5:12:91:C0' });
            check(
                'self-reset path: the MAC is passed to reconnect()',
                calls.map((o) => o.expectMac),
                ['04:E9:E5:12:91:C0']
            );
        }
        {
            // No MAC is known (the page has none, the controller never answered 0xC2):
            // nothing is expected, as for a manual connect.
            const t = makeSession(healthyModel());
            t.session.connected = false;
            const calls = [];
            const reopen = t.session.reconnect;
            t.session.reconnect = async function (o) {
                calls.push(o);
                return reopen.call(this, o);
            };
            const pm = PM.createPostmortem(Object.assign({}, t.deps));
            await pm.run({ policy: 'halt' });
            check(
                'no MAC known: none is passed',
                calls.map((o) => o.expectMac),
                [undefined]
            );
        }
        for (const policy of ['reset-continue', 'halt']) {
            // The gate refused: another unit answered. Not reconnected, the mismatch is in
            // the record, and nothing is sent to that controller.
            const selfReset = policy === 'halt';
            const t = makeSession(selfReset ? healthyModel() : wedgedModel({ slowMs: 200 }));
            if (selfReset) t.session.connected = false;
            const message =
                'This is not the controller that was connected (MAC 04:E9:E5:1E:88:EC, ' +
                'expected 04:E9:E5:12:91:C0), so the connection was closed.';
            let sentAtReject = null;
            t.session.reconnect = async function () {
                this.reconnectCalls++;
                this.connected = false; // the session closed the port before it rejected
                sentAtReject = t.sent.length;
                throw Object.assign(new Error(message), { code: 'ARENA_WRONG_CONTROLLER' });
            };
            const said = [];
            const pm = PM.createPostmortem(
                Object.assign({}, t.deps, {
                    log: (msg) => said.push(msg),
                    opts: { probeWindowMs: 1000, probeEveryMs: 500 }
                })
            );
            const res = await pm.run({ policy, expectMac: '04:E9:E5:12:91:C0' });
            const label = 'another controller (' + (selfReset ? 'self-reset' : 'reset') + ')';
            check(
                label + ': outcome',
                res.outcome,
                selfReset ? 'self-reset-failed' : 'reset-failed'
            );
            check(
                label + ': not reconnected, the mismatch recorded',
                [
                    res.reset.reconnected,
                    res.reset.reconnectCode,
                    res.reset.identityOk,
                    res.reset.identityError
                ],
                [false, 'ARENA_WRONG_CONTROLLER', false, message]
            );
            check(label + ': nothing was sent afterwards', t.sent.length, sentAtReject);
            const row = t.rows.find((r) => r.name === 'reconnect');
            checkBool(
                label + ': in the durable record, and in the log',
                !!row && row.identityOk === false && said.some((x) => x === '⚠ ' + message)
            );
        }
    }

    console.log('\n=== reset-continue but the controller stays wedged → reset-failed ===');
    {
        const t = makeSession(wedgedModel({ slowMs: 300, stayWedged: true }));
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('outcome reset-failed', res.outcome, 'reset-failed');
        check('post-reset still degraded', res.reset.postSummary.degraded, true);
    }

    console.log('\n=== reconnect fails → reset-failed, no identity claim ===');
    {
        const m = wedgedModel({ slowMs: 300 });
        m.reconnectFails = true;
        const t = makeSession(m);
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('outcome reset-failed', res.outcome, 'reset-failed');
        check('reconnected false', res.reset.reconnected, false);
        checkBool('reconnect error recorded', /no granted port/.test(res.reset.reconnectError));
    }

    console.log(
        '\n=== MAC-less controller_info after reconnect → identity NOT ok (expected MAC) ==='
    );
    {
        const m = wedgedModel({ slowMs: 300 });
        const base = m.reply.bind(m);
        m.afterReset = () => {
            m.wedged = false;
            // 0xC2 answers but without the MAC bytes (older-firmware shape)
            m.reply = (cmd) => (cmd === 0xc2 ? { frame: ok(0xc2, [2, 0xa3]), dt: 2 } : base(cmd));
        };
        const t = makeSession(m);
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue', expectMac: '04:e9:e5:1e:88:ec' });
        check('outcome reset-failed (no MAC to verify)', res.outcome, 'reset-failed');
        check('identityOk false', res.reset.identityOk, false);
        checkBool(
            'identity error names the missing MAC',
            /no MAC|expected/.test(res.reset.identityError)
        );
    }

    console.log('\n=== post-reset: one probe answers, the rest time out → NOT recovered ===');
    {
        const m = wedgedModel({ slowMs: 300 });
        const base = m.reply.bind(m);
        m.afterReset = () => {
            m.wedged = false;
            // controller_info + frames_sent answer; everything else is dead
            m.reply = (cmd) => (cmd === 0xc2 || cmd === 0x33 ? base(cmd) : 'timeout');
        };
        const t = makeSession(m);
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('outcome reset-failed (timeouts after reset)', res.outcome, 'reset-failed');
        checkBool('post-reset timeouts counted', res.reset.postSummary.timeouts > 0);
        check('answered > 0 alone does not recover', res.reset.postSummary.answered > 0, true);
    }

    console.log(
        '\n=== capabilities unknown (0xC2 dead) → capability-gated probes are SKIPPED, not sent ==='
    );
    {
        const t = makeSession(wedgedModel({ dead: true }));
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        await pm.run({ policy: 'halt' });
        const sentCmds = t.sent.map((x) => x.cmd);
        check('no GET_HEALTH (0xCA) sent blind', sentCmds.includes(0xca), false);
        check('no GET_FIRMWARE_VERSION (0xCB) sent blind', sentCmds.includes(0xcb), false);
        checkBool(
            'skip reason recorded',
            t.rows.some((r) => r && r.skipped === 'capabilities unknown')
        );
    }

    console.log(
        '\n=== link dropped after the fault (hardware watchdog reboot) → self-reset path ==='
    );
    {
        const m = wedgedModel({ slowMs: 300 });
        const t = makeSession(m);
        t.session.connected = false; // the controller re-enumerated on its own
        let afterReconnectCalls = 0;
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, {
                afterReconnect: async () => {
                    afterReconnectCalls++;
                    return { records: 3 };
                },
                opts: { probeWindowMs: 1000, probeEveryMs: 500 }
            })
        );
        const res = await pm.run({ policy: 'halt' }); // policy irrelevant: it already reset
        check('outcome self-reset', res.outcome, 'self-reset');
        check('recovered', res.recovered, true);
        check(
            'no SYSTEM_RESET was sent',
            t.sent.some((x) => x.cmd === 0x01),
            false
        );
        check('reconnect attempted once', t.session.reconnectCalls, 1);
        check('evidence hook (ring drain) ran once', afterReconnectCalls, 1);
        checkBool('health probe ran before the post probes', !!res.reset.health);
        checkBool(
            'self_reset row recorded',
            t.rows.some((r) => r && r.name === 'self_reset')
        );
    }

    console.log(
        '\n=== link drops DURING the probe window (watchdog fires ~6 s in) → self-reset path ==='
    );
    {
        const m = wedgedModel({ slowMs: 300 });
        const t = makeSession(m);
        const baseSend = t.session.send.bind(t.session);
        let sends = 0;
        let dropped = false;
        t.session.send = async (bytes, opts) => {
            sends++;
            // after the confirm probe + a few window probes the controller reboots: the
            // port closes, further sends fail with a link error (not a timeout)
            if (!dropped && sends > 4) {
                dropped = true;
                t.session.connected = false;
                throw new Error('write failed: port closed');
            }
            if (!t.session.connected) throw new Error('not connected');
            return baseSend(bytes, opts);
        };
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, {
                afterReconnect: async () => ({ records: 5 }),
                opts: { probeWindowMs: 3000, probeEveryMs: 200 }
            })
        );
        const res = await pm.run({ policy: 'halt' });
        check('outcome self-reset', res.outcome, 'self-reset');
        checkBool(
            'window ended early on the link drop',
            t.rows.some((r) => r && r.phase === 'window-link-dropped')
        );
        check('reconnected once', t.session.reconnectCalls, 1);
        check(
            'no SYSTEM_RESET sent',
            t.sent.some((x) => x.cmd === 0x01),
            false
        );
    }

    console.log('\n=== wrong controller after reconnect → identity error ===');
    {
        const m = wedgedModel({ slowMs: 300 });
        const other = [0x04, 0xe9, 0xe5, 0x1e, 0x88, 0xec];
        const base = m.reply.bind(m);
        m.afterReset = () => {
            m.wedged = false;
            m.reply = (cmd) => (cmd === 0xc2 ? { frame: infoFrame(other), dt: 2 } : base(cmd));
        };
        const t = makeSession(m);
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue', expectMac: '04:E9:E5:12:91:C0' });
        check('identity mismatch detected', res.reset.identityOk, false);
        check('outcome not recovered', res.outcome, 'reset-failed');
    }

    console.log('\n=== operator abort mid-window ===');
    {
        const t = makeSession(wedgedModel({ slowMs: 300 }));
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 60000, probeEveryMs: 2000 } })
        );
        // Abort right after the first probe pass by hooking the session send.
        let n = 0;
        const orig = t.session.send.bind(t.session);
        t.session.send = async (b, o) => {
            n++;
            if (n === 4) pm.abort();
            return orig(b, o);
        };
        const res = await pm.run({ policy: 'reset-continue' });
        check('outcome operator-stop', res.outcome, 'operator-stop');
        checkBool('no reset after operator stop', !t.sent.some((s) => s.cmd === 0x01));
    }

    console.log(
        '\n=== slow HOST, healthy controller: reset-continue → recovered despite 70 ms replies ==='
    );
    {
        const t = makeSession(hostSlowModel({ slowMs: 70 }));
        const said = [];
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, {
                log: function () {
                    said.push(Array.prototype.slice.call(arguments).join(' '));
                },
                opts: { probeWindowMs: 1000, probeEveryMs: 500 }
            })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('outcome recovered', res.outcome, 'recovered');
        check('summary degraded (replies > 50 ms)', res.reset.postSummary.degraded, true);
        check(
            'controller not slow by its own account',
            res.reset.postSummary.controllerSlow,
            false
        );
        const end = t.rows.find((r) => r.phase === 'end');
        check('end row flags hostSlow', end && end.hostSlow, true);
        checkBool(
            'operator message names host-side latency',
            said.some((m) => /host-side latency/.test(m))
        );
    }

    console.log('\n=== slow host but NO health reading (old firmware) → still reset-failed ===');
    {
        const m = hostSlowModel({ slowMs: 70 });
        m.reply = ((base) => (cmd) =>
            cmd === 0xc2 ? { frame: infoFrame(macA, 0x23), dt: 70 } : base(cmd))(m.reply);
        const t = makeSession(m);
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 500, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('controllerSlow unknown', res.reset.postSummary.controllerSlow, null);
        check('outcome reset-failed', res.outcome, 'reset-failed');
    }

    console.log('\n=== probe set skips capability-gated health on old firmware ===');
    {
        const m = healthyModel();
        m.reply = ((base) => (cmd) =>
            cmd === 0xc2 ? { frame: infoFrame(macA, 0x23), dt: 300 } : base(cmd))(m.reply);
        const t = makeSession(m);
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, { opts: { probeWindowMs: 500, probeEveryMs: 500 } })
        );
        const res = await pm.run({ policy: 'halt' });
        const h = res.window.results.find((r) => r.name === 'health');
        checkBool(
            'health probe skipped without capability bit 7',
            h && /capability/.test(h.skipped)
        );
        checkBool('0xCA never sent', !t.sent.some((s) => s.cmd === 0xca));
    }

    console.log('\n=== a refused or unsent SYSTEM_RESET is never "recovered" ===');
    {
        // The controller answers SYSTEM_RESET with an error status: it was not reset. The
        // probes afterwards are healthy (the stall cleared by itself), and the outcome is
        // still not "recovered".
        const m = wedgedModel({ slowMs: 200 });
        m.reply = ((base) => (cmd) =>
            cmd === 0x01 ? { frame: Uint8Array.from([2, 0x01, 0x01]), dt: 2 } : base(cmd))(m.reply);
        const t = makeSession(m);
        const said = [];
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, {
                log: (msg) => said.push(msg),
                opts: { probeWindowMs: 1000, probeEveryMs: 500 }
            })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check('refused reset: outcome', res.outcome, 'reset-failed');
        const endRow = t.rows[t.rows.length - 1];
        check('refused reset: end row', [endRow.phase, endRow.outcome], ['end', 'reset-failed']);
        check(
            'refused reset: recorded with its status',
            [res.reset.resetRefused, res.reset.resetStatus, res.reset.resetAck],
            [true, 1, false]
        );
        checkBool(
            'refused reset: the probes afterwards were healthy (so only the refusal vetoes)',
            res.reset.identityOk === true &&
                res.reset.postSummary.answered > 0 &&
                res.reset.postSummary.degraded === false &&
                res.reset.postSummary.timeouts === 0
        );
        const row = t.rows.find((r) => r.name === 'system_reset');
        checkBool('refused reset: in the durable record', !!row && row.resetRefused === true);
        checkBool(
            'refused reset: the log says it was not reset, never "recovered"',
            said.some((x) => /refused by the controller \(status 1\)/.test(x)) &&
                said.some((x) => /was NOT reset \(SYSTEM_RESET refused\)/.test(x)) &&
                !said.some((x) => /controller recovered/.test(x))
        );
    }
    for (const code of ['ARENA_STARTING_UP', 'ARENA_OUTPUT_INHIBITED', 'ARENA_NOT_SENT']) {
        // The session refuses the request (or the link never wrote it), so no reset goes
        // out at all.
        const t = makeSession(wedgedModel({ slowMs: 200 }));
        const send = t.session.send.bind(t.session);
        let resets = 0;
        t.session.send = async (bytes, o) => {
            if (bytes[1] === 0x01) {
                resets++;
                throw Object.assign(new Error('refused by the session'), { code });
            }
            return send(bytes, o);
        };
        const said = [];
        const pm = PM.createPostmortem(
            Object.assign({}, t.deps, {
                log: (msg) => said.push(msg),
                opts: { probeWindowMs: 1000, probeEveryMs: 500 }
            })
        );
        const res = await pm.run({ policy: 'reset-continue' });
        check(code + ': outcome', res.outcome, 'reset-failed');
        check(
            code + ': recorded as not sent',
            [res.reset.resetUnsent, res.reset.resetAck, resets],
            [true, false, 1]
        );
        checkBool(code + ': not recorded as refused by the controller', !res.reset.resetRefused);
        checkBool(
            code + ': the probes afterwards were healthy',
            res.reset.identityOk === true && res.reset.postSummary.failedRequired === 0
        );
        checkBool(
            code + ': the log says it was not sent, never "recovered"',
            said.some((x) => /SYSTEM_RESET not sent \(refused by the session\)/.test(x)) &&
                said.some((x) => /was NOT reset \(SYSTEM_RESET not sent\)/.test(x)) &&
                !said.some((x) => /controller recovered/.test(x))
        );
    }
    {
        // The REAL link's rejections. A reset that was written and lost its
        // acknowledgement (the controller reset before it could answer: a timeout, or the
        // port went away with the request in flight) is judged by the probes. A reset the
        // link never wrote (not connected, still queued when the connection ended) is not
        // a reset: never "recovered".
        const linkErrors = await realLinkErrors();
        for (const [how, sent] of [
            ['timeout', true],
            ['in flight when the port closed', true],
            ['refused: not connected', false],
            ['queued when the port closed', false]
        ]) {
            const m = wedgedModel({ slowMs: 200 });
            const t = makeSession(m);
            if (how === 'timeout') {
                m.reply = ((base) => (cmd) => (cmd === 0x01 ? 'timeout' : base(cmd)))(m.reply);
            } else {
                const send = t.session.send.bind(t.session);
                t.session.send = async (bytes, o) => {
                    if (bytes[1] === 0x01) throw linkErrors[how];
                    return send(bytes, o);
                };
            }
            const pm = PM.createPostmortem(
                Object.assign({}, t.deps, { opts: { probeWindowMs: 1000, probeEveryMs: 500 } })
            );
            const res = await pm.run({ policy: 'reset-continue' });
            if (sent) {
                check('no ack (' + how + '): still recovered', res.outcome, 'recovered');
                checkBool(
                    'no ack (' + how + '): neither refused nor unsent',
                    !res.reset.resetRefused &&
                        !res.reset.resetUnsent &&
                        res.reset.resetAck === false
                );
            } else {
                check('never sent (' + how + '): not recovered', res.outcome, 'reset-failed');
                check(
                    'never sent (' + how + '): recorded as not sent',
                    [res.reset.resetUnsent, !!res.reset.resetRefused, res.reset.resetAck],
                    [true, false, false]
                );
                checkBool(
                    'never sent (' + how + '): the probes afterwards were healthy',
                    res.reset.identityOk === true && res.reset.postSummary.failedRequired === 0
                );
            }
        }
    }

    console.log('\n=== the G6 stack (js/g6/): requests and replies are objects ===');
    {
        const G6 = require('../js/g6/wire.js');
        const asked = [];
        const res = await PM.createPostmortem({
            wire: G6,
            session: {
                send: async (cmd) => {
                    asked.push(cmd.opcode);
                    return {
                        ok: true,
                        status: 0,
                        opcode: cmd.opcode,
                        payload: Uint8Array.from([1, 2])
                    };
                }
            },
            log: function () {}
        }).confirm();
        check('asked for the controller info', asked, [0xc2]);
        check(
            'request and reply are in the record as bytes',
            [res.result.req, res.result.resp],
            ['c2', '00c20102']
        );

        // The whole self-reset path, answered by the firmware (the simulated controller).
        const ctl = await require('./g6-sim-controller.js').controller();
        const session = {
            connected: false,
            bridge: null,
            reconnect: async () => {
                session.connected = true;
            },
            send: async (cmd) => {
                asked.push(cmd.opcode);
                const args = Array.from(cmd.body || []);
                const r = ctl.handle(Uint8Array.from([1 + args.length, cmd.opcode, ...args]));
                return { status: r[1], ok: r[1] === 0, opcode: r[2], payload: r.slice(3) };
            }
        };
        const info = G6.decodeControllerInfo(await session.send(G6.encodeGetControllerInfo()));
        const examine = () => {
            asked.length = 0;
            session.connected = false;
            return PM.createPostmortem({
                wire: G6,
                session,
                capabilities: ['health'],
                sleep: async () => {},
                log: function () {}
            }).run({ policy: 'halt', expectMac: info.mac });
        };
        let end = await examine();
        check(
            'the controller is identified',
            [end.reset.identityOk, end.outcome],
            [true, 'self-reset']
        );
        check(
            'health and firmware are read, and no probe is left out',
            [
                !!end.reset.health.decoded,
                end.reset.post.filter((p) => p.skipped).map((p) => p.name),
                end.reset.post.some((p) => p.name === 'firmware_version' && p.decoded)
            ],
            [true, [], true]
        );
        check('no command that the firmware does not have', ctl.state.unknown, 0);
        const on = G6.encodeAllOn(3);
        await session.send(on);
        end = await examine();
        check(
            'a display that still runs is seen: it did not reset',
            [end.reset.displayActive, end.recovered],
            [true, false]
        );
    }

    console.log('\n=== Summary ===');
    console.log(`${totalChecks - failures} / ${totalChecks} checks passed`);
    process.exit(failures === 0 ? 0 : 1);
})().catch((e) => {
    console.error('test crashed:', e);
    process.exit(1);
});
