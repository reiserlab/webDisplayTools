#!/usr/bin/env node
/**
 * js/g6/session.js with the real link and the real runner, on the controller that is built
 * from the firmware (sim/): its start-up after a reset, who may send when, files, uploads,
 * and runs. Where a test needs a port that fails, the fault is one of tests/g6-fake-port.js.
 *
 * Run: node tests/test-g6-session.js
 */
'use strict';
const Session = require('../js/g6/session.js');
const Link = require('../js/g6/link.js');
const Runner = require('../js/g6/runner.js');
const Wire = require('../js/g6/wire.js');
const Frame = require('../js/g6/frame.js');
const { plugged, patterns, Sim } = require('./g6-sim-controller.js');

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
const began = performance.now();
const section = (t) =>
    console.log('\n=== ' + t + ' === (' + ((performance.now() - began) / 1000).toFixed(1) + ' s)');
const sleep = (ms = 5) => new Promise((r) => setTimeout(r, ms));
const errorOf = (p) =>
    p.then(
        () => null,
        (e) => e
    );
async function until(what, cond, ms = 5000) {
    for (const end = Date.now() + ms; !cond(); await sleep(2))
        if (Date.now() > end) throw new Error('waited too long for: ' + what);
}
const code = (e) => (e ? e.code || e.message : null);

// A session on a port, and what it says.
function sessionOn(t, opts) {
    const session = new Session(
        Object.assign({ wire: Wire, LinkClass: Link, RunnerLib: Runner }, opts)
    );
    const seen = { boot: [], log: [], states: [], disconnects: [], errors: [], run: [] };
    session.on('bootwait', (e) => seen.boot.push(e));
    session.on('log', (l) => seen.log.push(l));
    session.on('state', (s) =>
        seen.states.push((s.connected ? 'C' : '-') + (s.starting ? 'S' : '-'))
    );
    session.on('disconnect', (d) => seen.disconnects.push(d.involuntary));
    session.on('error', (e) => seen.errors.push(e.message));
    session.on('runstatus', (s) => seen.run.push(s));
    return Object.assign(t, { session, seen });
}
const open = async (opts, sessionOpts) => sessionOn(await plugged(opts), sessionOpts);
const ready = async (opts, sessionOpts) => {
    const t = await open(opts, sessionOpts);
    await t.session.connect();
    return t;
};
const end = async (t) => {
    await t.session.disconnect();
    t.serial.stop();
};
const last = (seen) => seen.boot[seen.boot.length - 1];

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

async function startUp() {
    section('start-up: a controller that is ready');
    {
        const t = await open();
        const { session, seen } = t;
        same(
            'before',
            [session.connected, session.starting, session.bootWait],
            [false, false, null]
        );
        await session.connect();
        same('after', [session.connected, session.starting], [true, false]);
        same(
            'no "starting up" was told',
            seen.boot.map((e) => e.phase),
            ['probe', 'done']
        );
        ok('no pause between the questions', session.bootGateResult.elapsedMs < 250);
        same(
            'asked: who, then an old upload is ended, the panels',
            t.ctl.state.log,
            [0xc2, 0x8d, 0xd1]
        );
        ok('a 2nd connect() changes nothing', (await session.connect()) === undefined);
        same('one connection', [session.connectionCount, t.port.opens], [1, 1]);
        await end(t);
        same('disconnect() is told as wanted', seen.disconnects, [false]);
    }

    section('start-up: from a reset of the controller, two panels absent');
    {
        const t = await open({ sinceReset: 1, absent: [3, 17], speed: 0.2 });
        const { session, seen } = t;
        const p = session.connect();
        const second = session.connect();
        await until(
            'the scan',
            () => session.bootWait && session.bootWait.status === 'scan_pending'
        );
        same('meanwhile', [session.connected, session.starting], [false, true]);
        same(
            'nobody may send, and the error says why',
            [
                code(await errorOf(session.send(Wire.encodeAllOn()))),
                code(await errorOf(session.runTrial({ params: {} }))),
                code(await errorOf(session.runSequence(sequence([])))),
                code(await errorOf(session.readPatternFile(1)))
            ],
            Array(4).fill('ARENA_STARTING_UP')
        );
        ok('stop() has nothing to send', (await session.stop()) === null);
        await Promise.all([p, second]);
        const told = seen.boot.filter((e) => e.phase === 'waiting').map((e) => e.status);
        ok('the scan, then the firmware read', told[0] === 'scan_pending', told.join());
        ok(
            'one trace line for each change',
            seen.log.filter((l) => /starting up/.test(l)).length <= 3
        );
        same('ready', [last(seen).outcome, session.connected], ['ready', true]);
        ok(
            'never connected before the end',
            seen.states.every(
                (s, i) => s !== 'CS' && (s !== 'C-' || i > seen.states.indexOf('-S'))
            ),
            seen.states.join()
        );
        const inv = Wire.decodePanelInventory(await session.send(Wire.encodeGetPanelInventory()));
        same('the scan is over', inv.flags & Wire.PANEL_INVENTORY_FLAGS.BOOT_SCAN_PENDING, 0);
        await end(t);
    }

    section('start-up: the limits');
    {
        // At this speed the scan takes longer than the limit.
        const t = await open(
            { sinceReset: 1, speed: 0.02 },
            { bootGate: { scanMs: 200, pollMs: 50 } }
        );
        const e = await errorOf(t.session.connect());
        same('scan not done in time', [code(e), t.session.connected], ['ARENA_NOT_READY', false]);
        ok('the text says what it last said', /last answer: panel scan pending/.test(e.message));
        same('the port is closed', [t.port.closes, last(t.seen).lastStatus], [1, 'scan_pending']);
        t.session._bootCfg.scanMs = 25000;
        await t.session.connect();
        same('a later attempt succeeds', t.session.connected, true);
        await end(t);
    }
    {
        // Once the scan is done the long limit holds, and it ends too.
        const t = await open({ sinceReset: 1, speed: 0.2 }, { bootGate: { pollMs: 10 } });
        t.session.on('bootwait', (e) => {
            if (e.status === 'fingerprints') t.session._bootCfg.maxMs = 1;
        });
        const e = await errorOf(t.session.connect());
        same(
            'firmware read not done in time',
            [code(e), last(t.seen).lastStatus],
            ['ARENA_NOT_READY', 'fingerprints']
        );
        await end(t);
    }
    {
        const t = await open(null, {
            bootGate: { replyMs: 40, silenceMs: 200, slowReplyMs: 20, pollMs: 5 }
        });
        t.port.faults.toHost = () => [];
        const e = await errorOf(t.session.connect());
        same('no answer at all', [code(e), last(t.seen).outcome], ['ARENA_NO_REPLY', 'no_reply']);
        ok(
            'the text names both reasons',
            /older than this program/.test(e.message) && /another program/.test(e.message)
        );
        ok('asked again meanwhile', t.ctl.state.log.filter((c) => c === 0xc2).length >= 3);
        // It answers once, then no more.
        let n = 0;
        t.port.faults.toHost = (b) => (n++ ? [] : [b]);
        const e2 = await errorOf(t.session.connect());
        ok('stopped answering: another text', /stopped answering/.test(e2.message), e2.message);
        // The first answers are lost: asked again, and ready.
        let lost = 0;
        t.port.faults.toHost = (b) => (lost++ < 2 ? [] : [b]);
        await t.session.connect();
        same('two replies lost: connected', [t.session.connected, lost > 2], [true, true]);
        ok(
            'told while it waited',
            t.seen.boot.some((x) => x.status === 'no_reply')
        );
        await end(t);
    }
    {
        // An answer that is no controller information (one frame is written anew).
        const t = await open(null, { bootGate: { pollMs: 5 } });
        let n = 0;
        t.port.faults.toHost = (b) =>
            n++ ? [b] : [Frame.buildFrame(Sim.partsOf(b).reqNo, 0xc2, [1])];
        await t.session.connect();
        same(
            'a refused question is asked again',
            [t.seen.boot.filter((x) => x.status === 'bad_reply').length, t.session.connected],
            [1, true]
        );
        await end(t);
    }

    section('start-up: another controller, a cancel, a lost port');
    {
        const t = await open();
        const e = await errorOf(t.session.connect({ expectMac: '00:11:22:33:44:55' }));
        same(
            'another unit answers',
            [code(e), t.session.connected],
            ['ARENA_WRONG_CONTROLLER', false]
        );
        same('it was asked for nothing else', t.ctl.state.log, [0xc2]);
        const mac = last(t.seen).mac;
        ok('its address is told', /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/.test(mac), mac);
        await t.session.connect({ expectMac: mac.toLowerCase() });
        same('the right unit', t.session.connected, true);
        await end(t);
    }
    for (const how of ['disconnect', 'unplug']) {
        const t = await open({ sinceReset: 1, speed: 0.2 });
        const p = errorOf(t.session.connect());
        await until('the scan', () => t.seen.boot.some((e) => e.status === 'scan_pending'));
        if (how === 'disconnect') await t.session.disconnect();
        else t.port.unplug();
        same(
            how + ' during the start-up',
            [code(await p), t.session.starting, t.session.connected, last(t.seen).outcome],
            [
                how === 'disconnect' ? 'ARENA_CONNECT_CANCELLED' : 'ARENA_CONNECTION_LOST',
                false,
                false,
                'cancelled'
            ]
        );
        same('told as', t.seen.disconnects, [how === 'unplug']);
        t.port.plug();
        await t.session.connect();
        same('and connected again', t.session.connected, true);
        await end(t);
    }

    section('start-up: the open of the port');
    {
        const t = await open(null, { bootGate: { openMs: 30 } });
        const realOpen = t.port.open.bind(t.port);
        let letOpen;
        t.port.open = () => new Promise((r) => (letOpen = r)).then(realOpen);
        same('does not come', code(await errorOf(t.session.connect())), 'ARENA_OPEN_TIMEOUT');
        same(
            'not usable meanwhile',
            code(await errorOf(t.session.connect())),
            'ARENA_OPEN_PENDING'
        );
        letOpen();
        await until('the late open is closed', () => t.port.closes === 1);
        t.port.open = realOpen;
        await sleep();
        await t.session.connect();
        same('then it connects', t.session.connected, true);
        await end(t);
    }
    {
        const t = await open();
        const realOpen = t.port.open.bind(t.port);
        let letOpen;
        t.port.open = () => new Promise((r) => (letOpen = r)).then(realOpen);
        const p = errorOf(t.session.connect());
        await until('the open', () => letOpen);
        await t.session.disconnect();
        letOpen();
        same('disconnect() during the open', code(await p), 'ARENA_CONNECT_CANCELLED');
        same(
            'the port is closed',
            [t.port.opens, t.port.closes, t.session.starting],
            [1, 1, false]
        );
        await end(t);
    }

    section('start-up: a display runs and holds the firmware read');
    {
        const t = await open({ sinceReset: 1, speed: 0.2 });
        const link = new Link();
        await link.connect();
        const F = Wire.PANEL_INVENTORY_FLAGS;
        for (;;) {
            const inv = Wire.decodePanelInventory(await link.send(Wire.encodeGetPanelInventory()));
            if (!(inv.flags & F.BOOT_SCAN_PENDING) && inv.flags & F.FP_IN_PROGRESS) break;
            if (!inv.flags) throw new Error('the firmware read was missed');
            await sleep(10);
        }
        await link.send(Wire.encodeAllOn());
        await link.close();
        await t.session.connect();
        same('connected, the read is not waited for', last(t.seen).outcome, 'display_active');
        same('the display runs on', t.ctl.state.displayActive, true);
        await t.session.stop();
        await end(t);
    }

    section('an upload that an earlier connection left open');
    {
        const t = await open();
        const link = new Link();
        await link.connect();
        const begun = await link.send(Wire.encodeUploadBegin(0, 100, 1));
        same(
            'the controller refuses others',
            [begun.status, (await link.send(Wire.encodeAllOn())).status],
            [0, 15]
        );
        await link.close();
        await t.session.connect();
        same('after connect() it does not', (await t.session.send(Wire.encodeAllOn())).status, 0);
        // And one that appears later.
        await t.session.stop();
        await t.session._link.send(Wire.encodeUploadBegin(0, 100, 1));
        same(
            'the first command is refused, and not repeated',
            (await t.session.send(Wire.encodeAllOn())).status,
            15
        );
        same('the next one runs', (await t.session.send(Wire.encodeAllOn())).status, 0);
        await end(t);
    }

    section('lost, and open again without a click');
    {
        const t = await ready();
        t.port.unplug();
        await sleep();
        same(
            'told',
            [t.seen.disconnects, t.session.connected, t.session.bootGateResult],
            [[true], false, null]
        );
        setTimeout(() => t.port.plug(), 60);
        await t.session.reconnect({ timeoutMs: 2000, pollMs: 20 });
        same('connected again', [t.session.connected, t.session.connectionCount], [true, 2]);
        await end(t);
    }
}

async function senders() {
    section('who may send');
    {
        const t = await ready();
        const { session } = t;
        same(
            'off at first',
            [session.outputInhibited, session.outputInhibitedReason],
            [false, null]
        );
        same(
            'set, set again',
            [session.setOutputInhibited(' replay '), session.setOutputInhibited('replay')],
            [true, false]
        );
        const sentBefore = t.ctl.state.log.length;
        const refused = [];
        for (const f of [
            () => session.send(Wire.encodeStop()),
            () => session.runTrial({}),
            () => session.runSequence({}),
            () => session.stop(),
            () => session.connect(),
            () => session.reconnect()
        ])
            refused.push(code(await errorOf((async () => f())())));
        same('every way out is refused', refused, Array(6).fill('ARENA_OUTPUT_INHIBITED'));
        same('nothing was sent', t.ctl.state.log.length, sentBefore);
        session.setOutputInhibited(null);
        ok('off again: it sends', (await session.send(Wire.encodeStop())).ok);
        const run = session.runSequence(sequence([wait(30)]));
        await until('the run', () => session.running);
        let err = null;
        try {
            session.setOutputInhibited('replay');
        } catch (e) {
            err = e;
        }
        same('refused during a run', code(err), 'ARENA_RUN_ACTIVE');
        await session.stop();
        await run;
        session.setOutputInhibited('replay');
        await session.disconnect();
        same('disconnect() always works', session.connected, false);
        t.serial.stop();
    }

    section('counters and order');
    {
        const t = await ready();
        const { session } = t;
        const before = [session.displayCommandCount, session.stopCount];
        const all = [
            session.send(Wire.encodeAllOn(3)),
            session.send(Wire.encodeStop()),
            session.send(Wire.encodeAllOff()),
            session.send(Wire.encodeGetHealth())
        ];
        same(
            'counted when queued: display commands, Stops',
            [session.displayCommandCount - before[0], session.stopCount - before[1]],
            [3, 2]
        );
        await Promise.all(all);
        // A Stop goes before the background commands that wait.
        const from = t.ctl.state.log.length;
        const reads = Array.from({ length: 12 }, () =>
            session.send(Wire.encodeGetPatternInfo(1), { background: true })
        );
        const stop = session.send(Wire.encodeStop());
        await Promise.all([...reads, stop]);
        const order = t.ctl.state.log.slice(from);
        ok('a Stop overtakes the background lane', order.indexOf(0x30) <= 1, order.join());
        await end(t);
    }

    section('a subscriber that throws');
    {
        const t = await open();
        let other = 0;
        t.session.on('state', () => {
            throw new Error('mine');
        });
        const off = t.session.on('state', () => other++);
        await t.session.connect();
        ok('the others are called, the error is told', other > 0 && t.seen.errors[0] === 'mine');
        off();
        const n = other;
        await end(t);
        same('unsubscribed', other, n);
        let err = null;
        try {
            t.session.on('nope', () => {});
        } catch (e) {
            err = e;
        }
        ok('an unknown event is refused', /no event "nope"/.test(err && err.message));
    }

    section('one session for a page');
    {
        const o = { wire: Wire, LinkClass: Link, RunnerLib: Runner };
        ok('shared() gives the same one', Session.shared(o) === Session.shared());
        let err = null;
        try {
            new Session({ LinkClass: Link, RunnerLib: Runner });
        } catch (e) {
            err = e;
        }
        ok('a missing module is named', /G6Wire is not loaded/.test(err && err.message));
    }
}

async function files() {
    section('files of the card');
    const t = await ready();
    const { session } = t;
    const card = patterns();
    {
        const progress = [];
        const got = await session.readPatternFile(2, {
            onProgress: (a, b) => progress.push([a, b])
        });
        ok(
            'a pattern, byte for byte',
            Buffer.compare(Buffer.from(got), Buffer.from(card[1].bytes)) === 0
        );
        same('progress to the end', progress.pop(), [card[1].bytes.length, card[1].bytes.length]);
        ok('no trace line for a block', !t.seen.log.some((l) => /8c/i.test(l)));
        const e = await errorOf(session.readPatternFile(99));
        ok('no such file: the words of the controller', e.status > 0 && /range/i.test(e.message));
        let blocks = 0;
        const c = await errorOf(session.readPatternFile(1, { cancelled: () => blocks++ > 2 }));
        same('cancelled', c.code, Wire.READ_CANCELLED);
        ok(
            'a time limit',
            /timed out/.test(
                (await errorOf(session.readPatternFile(1, { timeoutMs: 0.001 }))).message
            )
        );
    }
    {
        // The connection changes during a read: it ends, and does not go on in the next one.
        let n = 0;
        const p = errorOf(
            session.readPatternFile(1, {
                onProgress: () => {
                    if (n++ === 1) t.port.unplug();
                }
            })
        );
        ok('unplugged during a read: it ends', !!(await p));
        t.port.plug();
        await session.connect();
    }
    {
        const names = [];
        const zip = await session.readSdArchive({
            onProgress: (a, b, name) => names[names.length - 1] !== name && names.push(name)
        });
        same(
            'the archive has every pattern',
            names.filter((x) => /^patterns\//.test(x)).length,
            card.length
        );
        ok(
            'each file is in it, whole',
            card.every(
                (p) =>
                    Buffer.from(zip).includes(Buffer.from(p.bytes)) &&
                    Buffer.from(zip).includes(p.name)
            )
        );
        const two = [session.readSdArchive(), errorOf(session.readSdArchive())];
        ok('one at a time', /another one is running/.test((await two[1]).message));
        await two[0];
    }
    {
        // Upload to the staging file, then give it its name: a new pattern on the card.
        const file = card[3].bytes.slice();
        const sent = [];
        const r = await session.upload(Wire.UPLOAD_TARGET_STAGING, file, {
            onProgress: (a) => sent.push(a)
        });
        same(
            'confirmed with its CRC-32',
            [r.size, r.crc32, r.resent],
            [file.length, Wire.crc32(file), 0]
        );
        same('progress to the end', sent.pop(), file.length);
        const named = Wire.decodeSetPatternFilenameResponse(
            await session.send(Wire.encodeSetPatternFilename(0, 'zz_new.pat'))
        );
        ok('named', named && named.ok !== false, JSON.stringify(named));
        const count = Wire.decodeFileCount(await session.send(Wire.encodeGetFileCount()));
        same('one file more', count, card.length + 1);
        let found = 0;
        for (let i = 1; i <= count; i++)
            if (
                Wire.decodePatternFilename(await session.send(Wire.encodeGetPatternFilename(i))) ===
                'zz_new.pat'
            )
                found = i;
        ok(
            'the card has it',
            found > 0 &&
                Buffer.compare(
                    Buffer.from(await session.readPatternFile(found)),
                    Buffer.from(file)
                ) === 0
        );
        // In place of a pattern; cancelled; while a display runs.
        await session.upload(1, card[2].bytes);
        ok(
            'replaced',
            Buffer.compare(
                Buffer.from(await session.readPatternFile(1)),
                Buffer.from(card[2].bytes)
            ) === 0
        );
        let k = 0;
        const c = await errorOf(session.upload(2, card[0].bytes, { cancelled: () => k++ > 0 }));
        same('cancelled', c.code, Wire.UPLOAD_CANCELLED);
        ok(
            'the old file is there',
            Buffer.compare(
                Buffer.from(await session.readPatternFile(2)),
                Buffer.from(card[1].bytes)
            ) === 0
        );
        same('and other commands run', (await session.send(Wire.encodeAllOn())).status, 0);
        const d = await errorOf(session.upload(0, file));
        same('a display runs: refused', d.status, Wire.UPLOAD_STATUS.DISPLAY_RUNNING);
        await session.stop();
        const both = [session.upload(0, file), errorOf(session.upload(0, file))];
        ok('one at a time', /another one is running/.test((await both[1]).message));
        await both[0];
        // A reply lost on the way: the chunk goes again, the file is whole.
        let drop = 1;
        const chunkMs = Wire.TIMEOUT_MS[Wire.OPCODES.UPLOAD_CHUNK];
        Wire.TIMEOUT_MS[Wire.OPCODES.UPLOAD_CHUNK] = 250;
        t.port.faults.toHost = (b) => (Sim.partsOf(b).opcode === 0x89 && drop-- > 0 ? [] : [b]);
        const again = await session.upload(Wire.UPLOAD_TARGET_STAGING, file);
        same('a lost reply: sent once more', [again.resent, again.crc32], [1, Wire.crc32(file)]);
        t.port.faults.toHost = null;
        Wire.TIMEOUT_MS[Wire.OPCODES.UPLOAD_CHUNK] = chunkMs;
        // A Stop during an upload is not refused.
        let stopped = null;
        await session.upload(0, file, {
            onProgress: () => (stopped = stopped || session.send(Wire.encodeStop()))
        });
        same('a Stop during an upload', (await stopped).status, 0);
    }
    await end(t);
    ok(
        'not connected: refused',
        /not connected/.test((await errorOf(session.upload(0, card[0].bytes))).message)
    );
}

// A bridge client as far as the session uses it.
function bridgeLib() {
    const made = [];
    class FakeBridge {
        constructor(o) {
            this.applyFrame = o.applyFrame;
            this.rows = [];
            this.logging = true;
            this.h = {};
            made.push(this);
        }
        on(ev, fn) {
            this.h[ev] = fn;
            return () => delete this.h[ev];
        }
        log(row) {
            this.rows.push(row);
        }
        setApply() {}
        setConfig() {}
        connect() {}
        disconnect() {}
    }
    return Object.assign(FakeBridge, { made });
}

async function runs() {
    section('runs on the controller');
    {
        const t = await ready();
        const { session, ctl } = t;
        const state = (role) => session.send(Wire.encodeSetDioRole(1, role, 0));
        // Both ports as the demo protocols want them.
        ok('the port is an output', (await state(Wire.DIO_ROLE_CODES.out_programmable)).ok);
        const s = await session.runSequence(
            sequence([
                ctlCmd('allOn', { range: 2 }),
                ctlCmd('setDigitalOut', { channel: 1, state: 1 }),
                ctlCmd('setAnalogOut', { mv: 1500 }),
                wait(0.02)
            ])
        );
        same(
            'a run without an error',
            [s.completed, s.errors, s.stopAcked, Runner.runResult(s)],
            [true, 0, true, 'completed']
        );
        same(
            'the Stop at its end: dark, Analog Out 0 mV',
            [ctl.state.displayActive, ctl.state.aoMv],
            [false, 0]
        );
        ok(
            'the events reach the subscribers',
            t.seen.run.some((e) => e.phase === 'sequence-complete')
        );

        // A level that the controller refuses: the role changes after the run has started.
        const r = await session.runSequence(
            sequence(
                [
                    ctlCmd('allOn'),
                    wait(0.1),
                    ctlCmd('setDigitalOut', { channel: 1, state: 1 }),
                    wait(0.01)
                ],
                {
                    onProgress: (e) => {
                        if (e.phase === 'command' && e.op === 'allOn')
                            state(Wire.DIO_ROLE_CODES.in_trigger);
                    }
                }
            )
        );
        same(
            'a refused level',
            [r.completed, Runner.runResult(r)],
            [true, 'finished with 1 error']
        );
        const err = t.seen.run.find((e) => e.phase === 'error');
        ok(
            'with the words of the controller',
            /role/i.test(err && err.controllerText),
            err && err.reason
        );

        // The port is an input now: the next run does not start.
        const from = ctl.state.log.length;
        const n = await session.runSequence(
            sequence([ctlCmd('allOn'), ctlCmd('setDigitalOut', { channel: 1, state: 1 })])
        );
        same(
            'a port that is no output',
            [n.completed, Runner.runResult(n)],
            [false, 'not started']
        );
        same('no command of it was sent', ctl.state.log.slice(from), [0xad, 0x30]);

        // A pattern that is not there.
        const trial = (pattern_ID, more) =>
            Object.assign(
                {
                    type: 'controller',
                    command_name: 'trialParams',
                    pattern: 'x.pat',
                    pattern_ID,
                    mode: 2,
                    frame_index: 1,
                    frame_rate: 20,
                    gain: 0,
                    duration: 0.05
                },
                more
            );
        const m = await session.runSequence(
            sequence([trial(1), wait(0.05)], { resolvePatternId: () => 77 })
        );
        same('a pattern that is not on the card', Runner.runResult(m), 'finished with 1 error');
        let shown = null;
        const g = await session.runSequence(
            sequence([trial(1, { range: 4 }), wait(0.05)], {
                onProgress: (e) => e.op === 'wait' && (shown = ctl.state.range)
            })
        );
        same('a trial with a range', [Runner.runResult(g), shown], ['completed', 4]);

        // Stop in the middle.
        const mid = session.runSequence(sequence([ctlCmd('allOn'), wait(30)]));
        await until('the display', () => session.running && ctl.state.displayActive);
        await session.stop();
        same('stopped', [Runner.runResult(await mid), ctl.state.displayActive], ['stopped', false]);

        // One trial, and a second one that replaces it.
        const params = { mode: 2, patternId: 1, frameRate: 10, gain: 0, initPos: 0, duration: 0 };
        ok(
            'a trial',
            (await session.runTrial({ params, durationSec: 0.05 })).ok && session.running
        );
        await until('its end', () => !session.running);
        await session.runTrial({ params });
        const next = await session.runSequence(sequence([wait(0.01)]));
        same('a run ends the trial before it', Runner.runResult(next), 'completed');
        await session.runTrial({ params });
        await session.disconnect();
        same(
            'disconnect() stops it first',
            [ctl.state.displayActive, session.running],
            [false, false]
        );

        // The port goes away.
        await session.connect();
        const lost = session.runSequence(sequence([ctlCmd('allOn'), wait(30)]));
        await until('the display', () => ctl.state.displayActive);
        t.port.unplug();
        const l = await lost;
        same(
            'unplugged during a run',
            [l.completed, l.aborted, session.running],
            [false, true, false]
        );
        t.serial.stop();
    }

    section('the command log of the bridge');
    {
        const Lib = bridgeLib();
        const t = await ready(null, { BridgeClientLib: Lib });
        const { session } = t;
        const bridge = Lib.made[0];
        same('the start-up is not in it', bridge.rows, []);
        await session.send(Wire.encodeAllOn(2));
        await session.send(Wire.encodeGetHealth(), { silent: true });
        await session.send(
            Wire.encodeTrialParams({
                mode: 2,
                patternId: 1,
                frameRate: 10,
                gain: 0,
                initPos: 1,
                duration: 0
            })
        );
        await errorOf(session.send(Wire.encodeStreamFrame(new Uint8Array(1064))));
        await sleep();
        const rows = bridge.rows.map(({ event, len, head, status, echo }) => [
            event,
            len,
            head,
            status,
            echo
        ]);
        same('in the layout of every log so far', rows.slice(0, 2), [
            ['arena_command', 3, '02 ff 02', 0, 0xff],
            ['arena_command', 14, '0d 08 02 01 00 0a 00 01 …', 0, 0x08]
        ]);
        same('a streamed frame', rows[2] && rows[2].slice(1, 3), [
            1067,
            '32 28 04 00 00 00 00 00 …'
        ]);

        // Frames of the closed loop: a refusal is a failure.
        const e = await errorOf(bridge.applyFrame(9999)); // the pattern has fewer frames
        ok('a refused frame position is an error', e && e.status === 1, e && e.message);
        // A fault that the bridge client finds ends the run.
        const run = session.runSequence(sequence([ctlCmd('allOn'), wait(30)]));
        await until('the display', () => t.ctl.state.displayActive);
        const faults = [];
        session.on('fault', (f) => faults.push(f.kind));
        bridge.h.fault({ kind: 'controller_unresponsive' });
        same(
            'a fault ends the run',
            Runner.runResult(await run),
            'ended by a fault: controller_unresponsive'
        );
        same('and is told', faults, ['controller_unresponsive']);
        const ended = bridge.rows.filter((r) => r.event === 'runner' && r.summary).pop();
        ok('the log has the summary', ended && ended.summary.fault === 'controller_unresponsive');
        const lost = [];
        session.on('bridgelost', (x) => lost.push([x.action, x.running]));
        bridge.h.lost({ apply: false });
        same('the bridge lost, no run', lost, [['idle', false]]);
        await end(t);
    }
}

(async () => {
    await startUp();
    await senders();
    await files();
    await runs();
    console.log('\n' + passed + ' / ' + (passed + failed) + ' checks passed');
    process.exit(failed ? 1 : 0);
})().catch((e) => {
    console.error('test crashed:', e);
    process.exit(1);
});
