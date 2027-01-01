#!/usr/bin/env node
/**
 * What must hold when things overlap or an answer is lost: a Stop is the last word, a run
 * that was replaced touches nothing, an end that was not confirmed is not called clean, and
 * an upload leaves no doubt about the card. Session, link and runner together on the
 * controller that is built from the firmware (sim/); each case was a fault once (reviews of
 * 2027-01-01).
 *
 * Run: node tests/test-g6-stop.js
 */
'use strict';
const path = require('path');
const { pathToFileURL } = require('url');
const Session = require('../js/g6/session.js');
const Link = require('../js/g6/link.js');
const Runner = require('../js/g6/runner.js');
const Wire = require('../js/g6/wire.js');
const Checks = require('../js/g6/checks.js');
const { plugged, patterns, Sim } = require('./g6-sim-controller.js');

let passed = 0;
let failed = 0;
function same(name, got, want) {
    if (JSON.stringify(got) === JSON.stringify(want)) return passed++;
    failed++;
    console.log(
        '  FAIL  ' + name + ' — got ' + JSON.stringify(got) + ', expected ' + JSON.stringify(want)
    );
}
const ok = (name, cond) => same(name, !!cond, true);
const section = (t) => console.log('\n=== ' + t + ' ===');
const sleep = (ms = 5) => new Promise((r) => setTimeout(r, ms));
const errorOf = (p) =>
    p.then(
        () => null,
        (e) => e
    );
const code = (e) => (e ? e.code || e.message : null);
async function until(what, cond, ms = 5000) {
    for (const end = Date.now() + ms; !cond(); await sleep(2))
        if (Date.now() > end) throw new Error('waited too long for: ' + what);
}

async function ready(opts, more) {
    const t = await plugged(opts);
    t.session = new Session(
        Object.assign({ wire: Wire, LinkClass: Link, RunnerLib: Runner }, more)
    );
    t.seen = [];
    t.session.on('runstatus', (s) => t.seen.push(s));
    await t.session.connect();
    // Replies of these opcodes are lost, `n` times.
    t.lose = (opcode, n = 1) => {
        t.port.faults.toHost = (b) => (Sim.partsOf(b).opcode === opcode && n-- > 0 ? [] : [b]);
    };
    t.from = t.ctl.state.log.length;
    t.sent = () => t.ctl.state.log.slice(t.from);
    t.end = async () => {
        t.port.faults.toHost = null;
        await t.session.disconnect();
        t.serial.stop();
    };
    return t;
}
// Shorter time limits for replies that never come.
async function quick(opcodes, fn) {
    const old = opcodes.map((o) => Wire.TIMEOUT_MS[o]);
    opcodes.forEach((o) => (Wire.TIMEOUT_MS[o] = 200));
    try {
        return await fn();
    } finally {
        opcodes.forEach((o, i) => {
            if (old[i] === undefined) delete Wire.TIMEOUT_MS[o];
            else Wire.TIMEOUT_MS[o] = old[i];
        });
    }
}
const params = { mode: 2, patternId: 1, frameRate: 10, range: 3 };
const ctlCmd = (command_name, more) => Object.assign({ type: 'controller', command_name }, more);
const wait = (duration) => ({ type: 'wait', duration });
const sequence = (commands, more) =>
    Object.assign(
        {
            steps: [{ kind: 'ref', conditionName: 'c', label: 'c', seqIdx: 0, dur: 0 }],
            conditionsByName: new Map([['c', { name: 'c', commands }]]),
            resolvePatternId: () => 1
        },
        more
    );

async function stopIsLast() {
    section('a Stop is the last word');
    const t = await ready();
    const { session, ctl } = t;
    {
        const p = errorOf(session.runTrial({ params }));
        await session.stop();
        same('a Stop right behind a start: not started', code(await p), 'ARENA_RUN_CANCELLED');
        await sleep(20);
        same(
            'no trial was sent, dark',
            [t.sent().includes(0x08), ctl.state.displayActive],
            [false, false]
        );
    }
    {
        await session.runTrial({ params });
        ok('a trial runs', ctl.state.displayActive);
        t.from = ctl.state.log.length;
        const p = errorOf(session.runSequence(sequence([ctlCmd('allOn'), wait(5)])));
        await session.stop();
        same('a Stop while a run replaces it', code(await p), 'ARENA_RUN_CANCELLED');
        await sleep(20);
        same(
            'the new run sent nothing, dark',
            [t.sent().includes(0xff), ctl.state.displayActive, session.running],
            [false, false, false]
        );
    }
    {
        const first = errorOf(session.runTrial({ params }));
        const second = session.runTrial({ params });
        same(
            'of two starts the newer one counts',
            [code(await first), (await second).ok],
            ['ARENA_RUN_CANCELLED', true]
        );
        await session.stop();
    }
    {
        // The reply to the trial comes after the Stop: its timer must not end the next one.
        t.seen.length = 0;
        const p = session.runTrial({ params, durationSec: 0.15 });
        while (!session.running) await null; // no pause: its reply is still on the way
        await session.stop();
        await p;
        same(
            'no "running" is told after the Stop',
            t.seen.map((e) => e.phase).filter((x) => x === 'running'),
            []
        );
        await session.runTrial({ params });
        await sleep(250);
        same(
            'the timer of a stopped start stops nothing',
            [session.running, ctl.state.displayActive],
            [true, true]
        );
        await session.stop();
    }
    {
        // Behind a slow answer: an all-on of the background lane that a Stop overtakes.
        const reads = [1, 2].map(() => session.send(Wire.encodeGetHealth()));
        const on = errorOf(session.send(Wire.encodeAllOn(3), { background: true }));
        const stop = session.send(Wire.encodeStop());
        await Promise.all([...reads, stop]);
        same(
            'an overtaken all-on is not sent',
            [code(await on), ctl.state.displayActive],
            ['ARENA_STOPPED', false]
        );
    }
    {
        const read = session.send(Wire.encodeGetHealth());
        const on = errorOf(session.send(Wire.encodeAllOn(3)));
        session.setOutputInhibited('a test');
        same(
            'the interlock counts for what waits',
            [(await read).ok, code(await on), ctl.state.displayActive],
            [true, 'ARENA_OUTPUT_INHIBITED', false]
        );
        session.setOutputInhibited(null);
        ok('and it ends', (await session.send(Wire.encodeAllOn(3))).ok);
        await session.stop();
    }
    await t.end();
}

async function orderings() {
    section('a Stop from a status callback, from the log, and while it disconnects');
    const t = await ready();
    const { session, ctl } = t;
    const once = (phase, fn) => {
        const off = session.on('runstatus', (s) => {
            if (s.phase !== phase) return;
            off();
            fn();
        });
    };
    const dark = () => [session.running, ctl.state.displayActive];
    for (const phase of ['sending', 'running']) {
        t.from = ctl.state.log.length;
        let stop = null;
        once(phase, () => (stop = session.stop()));
        await errorOf(session.runTrial({ params, durationSec: 0.05 }));
        await stop;
        await sleep(100);
        same('a Stop at "' + phase + '" of a trial: dark', dark(), [false, false]);
        same(
            'one Stop, and a trial only when it was already out',
            [0x08, 0x30].map((o) => t.sent().filter((x) => x === o).length),
            [phase === 'sending' ? 0 : 1, 1]
        );
    }
    const mode2 = ctlCmd('trialParams', {
        pattern: 'x.pat',
        pattern_ID: 1,
        mode: 2,
        frame_index: 1,
        frame_rate: 10,
        gain: 0,
        duration: 0.05
    });
    {
        t.from = ctl.state.log.length;
        once('trial-running', () => session.stop());
        const s = await session.runSequence(
            sequence([mode2, wait(0.05), ctlCmd('allOn', { range: 3 }), wait(0.05)])
        );
        same(
            'a Stop at "trial-running"',
            [Runner.runResult(s), ...dark()],
            ['stopped', false, false]
        );
        same(
            'nothing of the run comes after it',
            [0xff, 0x30].map((o) => t.sent().filter((x) => x === o).length),
            [0, 1]
        );
    }
    {
        const p = errorOf(session.runTrial({ params }));
        const stop = await session.send(Wire.encodeStop());
        same(
            'a Stop that is sent as a command cancels a start too',
            [stop.ok, code(await p), ...dark()],
            [true, 'ARENA_RUN_CANCELLED', false, false]
        );
    }
    {
        await session.send(Wire.encodeAllOn(3));
        const before = errorOf(session.send(Wire.encodeGetHealth()));
        const stop = errorOf(session.send(Wire.encodeStop()));
        session.setOutputInhibited('a test');
        await before;
        same('the interlock lets a Stop that waits pass', [await stop, dark()[1]], [null, false]);
        session.setOutputInhibited(null);
    }
    {
        // Stop, then all-on by hand while the run is still ending.
        let go = null;
        const run = session.runSequence(
            sequence([wait(0.01)], {
                resolveCondition: (name, x) => new Promise((r) => (go = () => r(x.condition)))
            })
        );
        await until('the hook', () => go);
        await session.stop();
        await session.send(Wire.encodeAllOn(3));
        t.from = ctl.state.log.length;
        go();
        await run;
        await sleep(30);
        same(
            'a stopped run sends no second Stop: what came after it stays on',
            [t.sent().includes(0x30), ctl.state.displayActive],
            [false, true]
        );
        await session.stop();
    }
    {
        const bad = await errorOf(
            session.send(Wire.encodeGetHealth(), {
                refuse: () => {
                    throw new Error('from the caller');
                }
            })
        );
        same(
            'an error in the last check is the error of that command',
            code(bad),
            'from the caller'
        );
        const sealed = Object.freeze(new Error('sealed'));
        const read = session.send(Wire.encodeGetHealth());
        ok(
            'nor does one that cannot be marked hold up the line',
            await errorOf(session.send(Wire.encodeGetHealth(), { refuse: () => sealed }))
        );
        await read;
        same('and the next one runs', (await session.send(Wire.encodeGetHealth())).ok, true);
    }
    {
        await session.runTrial({ params });
        t.from = ctl.state.log.length;
        const bye = session.disconnect();
        t.seen.length = 0;
        const late = await errorOf(session.runTrial({ params }));
        const told = t.seen.map((e) => e.phase).filter((x) => x === 'sending');
        const again = session.connect();
        await bye;
        same(
            'nothing starts while it disconnects',
            [code(late), told, t.sent().includes(0x08), ctl.state.displayActive],
            ['ARENA_DISCONNECTING', [], false, false]
        );
        await again;
        same('a connect at that moment waits and then connects', session.connected, true);
    }
    {
        // The last check before the wire disconnects.
        await session.runTrial({ params });
        t.from = ctl.state.log.length;
        let bye = null;
        const on = await errorOf(
            session.send(Wire.encodeAllOn(3), {
                refuse: () => {
                    bye = session.disconnect();
                    return null;
                }
            })
        );
        await bye;
        same(
            'after that only the Stop is sent',
            [code(on), t.sent()],
            ['ARENA_DISCONNECTING', [0x30]]
        );
    }
    await t.end();
}

async function ownership() {
    section('a run that was replaced touches nothing');
    const t = await ready();
    const { session, ctl } = t;
    let go = null;
    const a = session.runSequence(
        sequence([ctlCmd('setAnalogOut', { mv: 1200 }), wait(0.01)], {
            resolveCondition: (name, x) => new Promise((r) => (go = () => r(x.condition)))
        })
    );
    await until('the hook', () => go);
    const b = session.runSequence(sequence([ctlCmd('allOn', { range: 3 }), wait(0.3)]));
    await until('the second run', () => ctl.state.displayActive);
    t.from = ctl.state.log.length;
    go();
    const first = await a;
    await sleep(50);
    same('the first one sends nothing more', t.sent(), []);
    same(
        'it is a stopped run, its Stop was confirmed',
        [Runner.runResult(first), first.stopAcked],
        ['stopped', true]
    );
    same('the second one goes on', [session.running, ctl.state.displayActive], [true, true]);
    same('and ends by itself', Runner.runResult(await b), 'completed');
    ok(
        'each told its end',
        t.seen.filter((s) => /^(aborted|sequence-complete)$/.test(s.phase)).length === 2
    );
    await t.end();
}

async function lostAnswers() {
    section('an answer that is lost');
    const t = await ready();
    const { session, ctl } = t;
    await quick([0x08, 0x30, 0xa0], async () => {
        t.lose(0x08);
        const e = await errorOf(session.runTrial({ params }));
        ok('the reply to a trial', /response timeout/.test(e && e.message));
        same('the trial is stopped', [ctl.state.displayActive, session.running], [false, false]);

        await session.runTrial({ params, durationSec: 0.05 });
        t.seen.length = 0;
        t.lose(0x30);
        await until('the end', () => t.seen.length);
        same(
            'the Stop of a timed trial',
            [t.seen[0].phase, /not confirmed/.test(t.seen[0].reason)],
            ['error', true]
        );

        t.lose(0x30);
        const s = await session.runSequence(sequence([ctlCmd('allOn', { range: 3 }), wait(0.01)]));
        same(
            'the last Stop of a run',
            [s.completed, s.stopAcked, Runner.runResult(s)],
            [true, false, 'finished with 1 error']
        );
    });
    {
        // The port goes away at the last Stop.
        t.port.faults.toHost = (b) => {
            if (Sim.partsOf(b).opcode !== 0x30) return [b];
            t.port.unplug();
            return [];
        };
        const s = await session.runSequence(sequence([ctlCmd('allOn', { range: 3 }), wait(0.01)]));
        same(
            'the connection ends with the last Stop',
            [s.stopAcked, Runner.runResult(s)],
            [false, 'finished with 1 error']
        );
        t.port.faults.toHost = null;
        t.port.plug();
        await session.connect();
    }
    await quick([0x30], async () => {
        await session.runTrial({ params });
        t.lose(0x30);
        const told = [];
        session.on('disconnect', (d) => told.push(d));
        await session.disconnect();
        same('disconnect says that its Stop was not confirmed', told, [
            { involuntary: false, stopAcked: false }
        ]);
    });
    t.serial.stop();
}

async function closedLoop() {
    section('closed loop and LED');
    const made = [];
    class Bridge {
        constructor() {
            this.calls = [];
            this.h = {};
            this.connected = true;
            made.push(this);
        }
        on(ev, fn) {
            (this.h[ev] = this.h[ev] || new Set()).add(fn);
            return () => this.h[ev].delete(fn);
        }
        log() {}
        connect() {}
        disconnect() {}
        setConfig() {}
        setApply(on) {
            if (on) this.calls.push(on);
        }
    }
    const t = await ready(null, { BridgeClientLib: Bridge });
    const { session } = t;
    const bridge = made[0];
    const mode3 = ctlCmd('trialParams', {
        pattern: 'x.pat',
        pattern_ID: 1,
        mode: 3,
        frame_index: 1,
        frame_rate: 0,
        gain: 0,
        duration: 0.02
    });
    const loop = { type: 'plugin', plugin_name: 'fictrac', command_name: 'startClosedLoop' };
    const run = (commands, more) =>
        session.runSequence(
            sequence(commands, Object.assign({ fictracPluginNames: ['fictrac'] }, more))
        );
    const good = await run([mode3, loop, wait(0.02)]);
    same('a trial, then the loop', [good.errors, bridge.calls], [0, [true]]);
    bridge.calls.length = 0;
    const bad = await run([mode3, loop, wait(0.02)], {
        resolvePatternId: () => 77,
        resolvePatternFrames: () => 10
    });
    same('a refused trial: no loop', [bad.errors, bridge.calls], [2, []]);
    // A Stop while the frame count is being read.
    const p = run([mode3, loop, wait(5)]);
    t.port.faults.toHost = (b) => {
        if (Sim.partsOf(b).opcode === 0x88) session.stop();
        return [b];
    };
    await p;
    t.port.faults.toHost = null;
    same('a Stop before the loop: no loop', bridge.calls, []);

    const lit = Object.assign({}, mode3, { led_activation: { level: 20, on_ranges: [[0, 3]] } });
    await quick([0xa0], async () => {
        t.seen.length = 0;
        t.lose(0xa0);
        const s = await run([lit, wait(0.3)], { resolvePatternFrames: () => 4 });
        same(
            'an LED level that was not confirmed: an error, and no "on"',
            [s.errors, t.seen.filter((e) => e.phase === 'led-activation' && e.on).length],
            [1, 0]
        );
    });
    {
        let stop = null;
        t.seen.length = 0;
        t.port.faults.toHost = (b) => {
            if (Sim.partsOf(b).opcode === 0xa0 && !stop) stop = session.stop();
            return [b];
        };
        await run([lit, wait(0.3)], { resolvePatternFrames: () => 4 });
        t.port.faults.toHost = null;
        ok('(a Stop together with the LED reply)', stop);
        same(
            'no LED "on" is told after the Stop',
            t.seen.filter((e) => e.phase === 'led-activation' && e.on).length,
            0
        );
    }
    {
        // The LED rule of the first trial ends, and who is told that stops the run.
        t.from = t.ctl.state.log.length;
        const off = session.on('runstatus', (e) => {
            if (!e.teardown) return;
            off();
            session.stop();
        });
        await run([lit, wait(0.05), lit, wait(0.3)], { resolvePatternFrames: () => 4 });
        await sleep(30);
        same(
            'a Stop between two LED rules: no level after it, 0 V',
            [t.sent().filter((x) => x === 0x30).length, t.ctl.state.aoMv],
            [1, 0]
        );
    }
    {
        t.seen.length = 0;
        t.from = t.ctl.state.log.length;
        const p = run([lit, wait(5)], { resolvePatternFrames: () => 4 });
        await until('the LED', () => t.seen.some((e) => e.phase === 'led-activation' && e.on));
        const off = session.on('runstatus', (e) => {
            if (!e.teardown) return;
            off();
            session.stop();
        });
        await session.stop();
        await p;
        same(
            'a Stop from inside a Stop: one goes out',
            t.sent().filter((x) => x === 0x30).length,
            1
        );
    }
    {
        t.from = t.ctl.state.log.length;
        let next = null;
        const off = session.on('runstatus', (e) => {
            if (e.phase !== 'bridge-lost') return;
            off();
            next = session.runTrial({ params });
        });
        const p = run([mode3, loop, wait(5)], { bridgeRequired: true });
        await until('the loop', () => bridge.calls.length);
        bridge.h.lost.forEach((fn) => fn({ apply: true }));
        await p;
        await next;
        await sleep(30);
        same(
            'the bridge is lost and a new run replaces this one: one Stop, the new one runs',
            [t.sent().filter((x) => x === 0x30).length, t.ctl.state.displayActive],
            [1, true]
        );
        await session.stop();
        bridge.calls.length = 0;
    }
    let why = '';
    try {
        Runner.normalizeLedActivation({ level: 20, on_ranges: [[0, 1e9]] });
    } catch (e) {
        why = e.message;
    }
    ok('a frame index that no pattern has is refused', /0 to 65534/.test(why));
    await t.end();
}

async function connecting() {
    section('which controller, and what it was left with');
    const t = await ready();
    const { session } = t;
    const mac = Wire.decodeControllerInfo(await session.send(Wire.encodeGetControllerInfo())).mac;
    const wrong = { expectMac: '00:11:22:33:44:55' };
    same(
        'already open: the wrong unit is refused',
        [code(await errorOf(session.connect(wrong))), session.connected],
        ['ARENA_WRONG_CONTROLLER', true]
    );
    same(
        'the right one is not',
        await errorOf(session.connect({ expectMac: mac.toLowerCase() })),
        null
    );
    await session.disconnect();
    const both = [session.connect(), errorOf(session.connect(wrong))];
    await both[0];
    same(
        'a second caller who joins',
        [code(await both[1]), session.connected],
        ['ARENA_WRONG_CONTROLLER', true]
    );
    await t.end();
    {
        // An upload from before, on a controller that has not done its panel scan. Its clock
        // runs 5 times slower: by itself the upload would end after 150 s.
        const u = await plugged({ sinceReset: 1, speed: 0.2 });
        const link = new Link({});
        await link.requestPort();
        await link.open();
        const begun = await link.send(Wire.encodeUploadBegin(0, 5000, 1), { timeoutMs: 5000 });
        await link.close();
        const s = new Session({
            wire: Wire,
            LinkClass: Link,
            RunnerLib: Runner,
            bootGate: { scanMs: 3500 }
        });
        same(
            'an upload left open does not hold the start',
            [begun.ok, await errorOf(s.connect())],
            [true, null]
        );
        await s.disconnect();
        u.serial.stop();
    }
}

async function uploads() {
    section('uploads that end early');
    const t = await ready();
    const { session } = t;
    const card = patterns();
    const is = async (index, bytes) =>
        Buffer.compare(Buffer.from(await session.readPatternFile(index)), Buffer.from(bytes)) === 0;
    let cancelled = false;
    const c = await errorOf(
        session.upload(2, card[0].bytes, {
            cancelled: () => cancelled,
            onProgress: (at, size) => (cancelled = at === size)
        })
    );
    same(
        'cancelled with the last chunk',
        [code(c), await is(2, card[1].bytes)],
        [Wire.UPLOAD_CANCELLED, true]
    );
    {
        // Cancelled while the commit waits behind another command.
        let stop = false;
        let read = null;
        const w = await errorOf(
            session.upload(2, card[0].bytes, {
                cancelled: () => stop,
                onProgress: (at, size) => {
                    if (at !== size) return;
                    read = session.send(Wire.encodeGetHealth());
                    read.then(() => (stop = true));
                }
            })
        );
        ok('(a read was in front)', read && (await read).ok);
        same(
            'cancelled while the commit waits: the old file stays',
            [code(w), await is(2, card[1].bytes)],
            [Wire.UPLOAD_CANCELLED, true]
        );
    }
    {
        // The last check throws an error that looks like a lost reply.
        let last = false;
        const w = await errorOf(
            session.upload(2, card[0].bytes, {
                cancelled: () => {
                    if (last) throw new Error('response timeout');
                    return false;
                },
                onProgress: (at, size) => {
                    if (at !== size) return;
                    session.send(Wire.encodeGetHealth()).then(() => (last = true));
                }
            })
        );
        same(
            'a commit that was refused is not sent again',
            [!!w, await is(2, card[1].bytes)],
            [true, true]
        );
    }
    await quick([0x87, 0x8b], async () => {
        t.lose(0x87);
        ok(
            'the reply to the begin is lost',
            /response timeout/.test(code(await errorOf(session.upload(2, card[0].bytes))))
        );
        same('other commands run at once', (await session.send(Wire.encodeAllOn(3))).status, 0);
        await session.stop();
        t.lose(0x8b, 2);
        const u = await errorOf(session.upload(2, card[0].bytes));
        same(
            'no answer to the commit: not known, and it says so',
            [code(u), /read it back/.test(u.message)],
            [Wire.UPLOAD_UNKNOWN, true]
        );
        ok('(the file was replaced)', await is(2, card[0].bytes));
    });
    await t.end();
}

async function protocolFile() {
    section('from the protocol file to the arena');
    const { parseV3Protocol } = await import(
        pathToFileURL(path.join(__dirname, '..', 'js', 'protocol-yaml-v3.js')).href
    );
    const exp = parseV3Protocol(`version: 3
experiment_info: {name: t, date_created: "2027-01-01", author: t, pattern_library: p}
rig: r
experiment:
  - name: b
    trials: [one, two, three]
    repetitions: 6
    randomize: true
conditions:
${['one', 'two', 'three'].map((n) => `  - name: ${n}\n    commands:\n      - {type: controller, command_name: allOn, range: 6}\n      - {type: wait, duration: 0.1}`).join('\n')}
`);
    const { steps } = Runner.flattenStructure(exp, { shuffle: Checks.shuffle });
    const order = steps.map((s) => s.conditionName);
    ok(
        'a randomized block is not in the order of the file (1 in 46656 by chance)',
        order.join() !== Array(6).fill('one,two,three').join()
    );
    ok(
        'every repetition has each trial',
        [0, 3, 6, 9, 12, 15].every((i) => new Set(order.slice(i, i + 3)).size === 3)
    );
    const plan = Checks.protocolPlan(exp, {
        steps,
        lookup: Checks.patternLookup([]),
        refreshHz: 200
    });
    same('no blocker', plan.blockers, []);
    // The panels report a range after the first frame that has it: the wait is long enough.
    const t = await ready();
    const { session, ctl } = t;
    for (const [what, conditionsByName] of [
        ['checked by the page', plan.conditionsByName],
        ['straight from the parser', new Map(exp.conditions.map((c) => [c.name, c]))]
    ]) {
        await session.send(Wire.encodeAllOn(1));
        let range = null;
        await session.runSequence({
            steps: steps.slice(0, 1),
            conditionsByName,
            onProgress: (e) => e.op === 'wait' && (range = ctl.state.range)
        });
        same('the range of an all-on, ' + what, range, 6);
    }
    await t.end();
    exp.conditions[0].commands[0]._unknownKeys.range = 9;
    ok(
        'a bad range of an all-on stops the run before it starts',
        /range/.test(
            Checks.protocolPlan(exp, { steps, lookup: Checks.patternLookup([]) }).blockers.join()
        )
    );
}

// A command that is never settled would otherwise hang the whole suite.
setTimeout(() => {
    console.error('not finished after 60 s: a command was never settled');
    process.exit(1);
}, 60000);

(async () => {
    for (const part of [
        stopIsLast,
        orderings,
        ownership,
        lostAnswers,
        closedLoop,
        connecting,
        uploads,
        protocolFile
    ])
        await part();
    console.log('\n' + passed + ' / ' + (passed + failed) + ' checks passed');
    process.exit(failed ? 1 : 0);
})().catch((e) => {
    console.error('crashed: ' + (e && e.stack));
    process.exit(1);
});
