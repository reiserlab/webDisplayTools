/**
 * test-fictrac-bridge-client.js — the shared FicTrac bridge client
 * (js/fictrac-bridge-client.js). No WebSocket / browser: we drive handleFrame()
 * directly and inject a controllable applyFrame to exercise the coalesced,
 * single-flight apply loop (the load-bearing behavior the console proved).
 */
'use strict';

const FicTracBridgeClient = require('../js/fictrac-bridge-client.js');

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
const tick = () => new Promise((r) => setTimeout(r, 0));

async function main() {
    console.log('=== coalesced single-flight apply loop (newest index wins) ===');
    {
        const applied = [];
        const gates = [];
        const client = new FicTracBridgeClient({
            applyFrame: (i) =>
                new Promise((res) => {
                    applied.push(i);
                    gates.push(res);
                }),
            clampFrame: (i) => i
        });
        client.setApply(true);
        client.handleFrame(1); // starts drain → applyFrame(1) in flight
        client.handleFrame(2); // in flight ⇒ just coalesces pending
        client.handleFrame(3); // supersedes 2 ⇒ pending = 3
        await tick();
        check('only frame 1 in flight so far', applied, [1]);
        gates[0](); // resolve applyFrame(1) → loop picks up pending (3), skips 2
        await tick();
        gates[1](); // resolve applyFrame(3)
        await tick();
        check('applied newest-wins (1 then 3, 2 dropped)', applied, [1, 3]);
        const s = client.stats;
        check('recv counts every frame', s.recv, 3);
        check('applied counts only sent', s.applied, 2);
        check('drop = recv - applied', s.drop, 1);
    }

    console.log('\n=== apply gate: setApply(false) does not drive ===');
    {
        const applied = [];
        const client = new FicTracBridgeClient({
            applyFrame: (i) => {
                applied.push(i);
                return Promise.resolve();
            }
        });
        client.handleFrame(5); // apply is off by default
        await tick();
        check('no apply while apply off', applied, []);
        client.setApply(true);
        client.handleFrame(7);
        await tick();
        check('applies once enabled', applied, [7]);
    }

    console.log(
        '\n=== hasPending: a coalesced frame is waiting for the drain loop (LED yield) ==='
    );
    {
        const gates = [];
        const client = new FicTracBridgeClient({
            applyFrame: () => new Promise((res) => gates.push(res)),
            clampFrame: (i) => i
        });
        checkBool('idle: hasPending false', client.hasPending === false);
        client.setApply(true);
        client.handleFrame(1); // taken by the drain immediately (in flight)
        await tick();
        checkBool('in flight, nothing queued: hasPending false', client.hasPending === false);
        client.handleFrame(2); // coalesced behind the in-flight apply
        checkBool(
            'frame queued behind the in-flight one: hasPending true',
            client.hasPending === true
        );
        gates[0]();
        await tick();
        checkBool('drain picked it up: hasPending false again', client.hasPending === false);
        gates[1]();
        await tick();
        // apply OFF: handleFrame still records the newest index (the stats path)
        // but nothing will drain it — a STALE index is not "about to be sent", so
        // it must NOT hold the LED writer off (between epochs the runner's
        // baseline/OFF writes would otherwise see a permanently-true hasPending).
        client.setApply(false);
        client.handleFrame(9);
        checkBool('apply off: a stale coalesced index is NOT pending', client.hasPending === false);
        // …and the moment apply is re-enabled with that index still queued, it is —
        // setApply alone does not drain; the NEXT frame's handleFrame does (≤ one
        // FicTrac frame period in a live loop), taking the newest index in flight.
        client.setApply(true);
        checkBool('apply back on with the index queued: pending again', client.hasPending === true);
        client.handleFrame(10);
        await tick();
        checkBool(
            'next frame drained it (in flight, none queued): not pending',
            client.hasPending === false
        );
        gates[2]();
        await tick();
        // canApply gate: a queued index the consumer refuses is not about to be sent either
        let allow = true;
        const gated = new FicTracBridgeClient({
            applyFrame: () => new Promise((res) => gates.push(res)),
            canApply: () => allow,
            now: () => 100000
        });
        gated.setApply(true);
        allow = false;
        gated.handleFrame(4); // blocked → stays coalesced
        checkBool('canApply false: queued index is NOT pending', gated.hasPending === false);
        allow = true;
        checkBool(
            'canApply true again: the same queued index IS pending',
            gated.hasPending === true
        );
    }

    console.log("\n=== 'apply' event fires on setApply transitions (closed-loop indicator) ===");
    {
        const client = new FicTracBridgeClient({});
        const events = [];
        client.on('apply', (on) => events.push(on));
        client.setApply(true); // false → true
        client.setApply(true); // no change → no event
        client.setApply(false); // true → false
        check('apply event only on change', events, [true, false]);
        checkBool('apply getter reflects state', client.apply === false);
    }

    console.log('\n=== canApply gate blocks + emits blocked ===');
    {
        const applied = [];
        let allow = false;
        let blocked = 0;
        const client = new FicTracBridgeClient({
            applyFrame: (i) => {
                applied.push(i);
                return Promise.resolve();
            },
            canApply: () => allow,
            now: () => 100000 // stable clock so the 500ms throttle doesn't fire twice
        });
        client.on('blocked', () => blocked++);
        client.setApply(true);
        client.handleFrame(1);
        await tick();
        check('blocked: nothing applied', applied, []);
        checkBool('blocked event emitted', blocked >= 1);
        allow = true;
        client.handleFrame(2);
        await tick();
        check('applies once canApply true', applied, [2]);
    }

    console.log('\n=== events + setters + disconnected no-ops ===');
    {
        const frames = [];
        const appliedEv = [];
        const client = new FicTracBridgeClient({});
        client.setApplyFrame((i) => {
            appliedEv.push(i);
            return Promise.resolve();
        });
        client.on('frame', (i) => frames.push(i));
        client.on('applied', (i) => appliedEv.push('ev:' + i));
        client.setApply(true);
        client.handleFrame(9);
        await tick();
        check('frame event fired', frames, [9]);
        checkBool('applied event fired', appliedEv.includes('ev:9'));
        // disconnected: config/log must not throw and must not "send"
        checkBool('not connected initially', client.connected === false);
        client.setConfig({ gain: 2.5, frames: 60 });
        check('config merged locally', client.config.gain, 2.5);
        check('frames merged locally', client.config.frames, 60);
        client.setLogging(true);
        checkBool('logging flag set even offline', client.logging === true);
        client.log({ event: 'x' }); // no throw when disconnected
        checkBool('log() offline is a no-op (no throw)', true);
    }

    console.log('\n=== behavior_v1 sample event ===');
    {
        const samples = [];
        const frames = [];
        const client = new FicTracBridgeClient({});
        client.on('sample', (s) => samples.push(s));
        client.on('frame', (i) => frames.push(i));
        // A full bridge frame message carries the behavior_v1 fields → 'sample'.
        client.handleFrame(42, {
            type: 'frame',
            index: 42,
            seq: 7,
            t: 1000,
            ms: 500,
            fc: 7,
            idx: 42,
            ft: 123.4,
            x: 0.1,
            y: 0.2,
            hd: 0.3
        });
        check('frame event still fires', frames, [42]);
        checkBool('sample event fired', samples.length === 1, JSON.stringify(samples));
        check('sample carries hd', samples[0] && samples[0].hd, 0.3);
        check('sample carries ft', samples[0] && samples[0].ft, 123.4);
        check('sample carries idx', samples[0] && samples[0].idx, 42);
        check('sample carries fc', samples[0] && samples[0].fc, 7);
        // An index-only frame (older bridge, no kinematic fields) → NO 'sample'.
        client.handleFrame(43);
        check('no sample without kinematic fields', samples.length, 1);
        check('frame still fired for index-only', frames, [42, 43]);
    }

    console.log('\n=== non-finite frame ignored ===');
    {
        const applied = [];
        const client = new FicTracBridgeClient({
            applyFrame: (i) => {
                applied.push(i);
                return Promise.resolve();
            }
        });
        client.setApply(true);
        client.handleFrame(NaN);
        client.handleFrame(undefined);
        await tick();
        check('non-finite indices ignored', applied, []);
        check('recv not incremented', client.stats.recv, 0);
    }

    // Minimal WebSocket double for the export request/response pair.
    class FakeWS {
        constructor(url) {
            FakeWS.last = this;
            this.url = url;
            this.readyState = 0;
            this.sent = [];
        }
        send(s) {
            this.sent.push(JSON.parse(s));
        }
        close() {
            this.readyState = 3;
            if (this.onclose) this.onclose();
        }
        open() {
            this.readyState = 1;
            if (this.onopen) this.onopen();
        }
        message(obj) {
            if (this.onmessage) this.onmessage({ data: JSON.stringify(obj) });
        }
    }

    console.log('\n=== epoch gate: pre-tare frames are withheld at closed-loop start ===');
    {
        // THE rig03 bout-6 glitch (2026-09-23): the runner pushes {epoch:true} then turns
        // apply on; a frame the bridge computed BEFORE it processed that config can still
        // arrive afterwards and was applied → a stale index for one frame. Bridge ≥ 3.4
        // stamps frames with `epoch` (+1 per tare); frames still carrying the old id are
        // withheld until the first post-tare frame.
        const applied = [];
        const client = new FicTracBridgeClient({
            WebSocketImpl: FakeWS,
            applyFrame: (i) => {
                applied.push(i);
                return Promise.resolve();
            },
            clampFrame: (i) => i
        });
        client.connect('ws://localhost:8765');
        FakeWS.last.open();
        client.setApply(true);
        client.handleFrame(5, { type: 'frame', index: 5, epoch: 1 });
        await tick();
        check('frame in epoch 1 applied normally', applied, [5]);
        client.setConfig({ coupling: -1, start_frame: 108, epoch: true }); // new epoch requested
        client.handleFrame(7, { type: 'frame', index: 7, epoch: 1 }); // computed pre-tare
        await tick();
        check('pre-tare frame (old epoch id) is NOT applied', applied, [5]);
        check('…and is counted as stale', client.stats.stale, 1);
        client.handleFrame(108, { type: 'frame', index: 108, epoch: 2 }); // first post-tare frame
        await tick();
        check('first post-tare frame applied (the start frame)', applied, [5, 108]);
        client.handleFrame(109, { type: 'frame', index: 109, epoch: 2 });
        await tick();
        check('gate is open again (later frames flow)', applied, [5, 108, 109]);
        check('stale count unchanged', client.stats.stale, 1);

        // An old bridge (no `epoch` on frames) must be unaffected: no gate, nothing withheld.
        const applied2 = [];
        const old = new FicTracBridgeClient({
            applyFrame: (i) => {
                applied2.push(i);
                return Promise.resolve();
            },
            clampFrame: (i) => i
        });
        old.setApply(true);
        old.handleFrame(5, { type: 'frame', index: 5 });
        old.setConfig({ epoch: true });
        old.handleFrame(7, { type: 'frame', index: 7 });
        await tick();
        check('old bridge without epoch stamps: every frame applied', applied2, [5, 7]);
        check('old bridge: stale stays 0', old.stats.stale, 0);
    }

    console.log('\n=== exportLog (log_export request/response) ===');
    {
        const client = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        // disconnected ⇒ immediate reject
        let rejected = null;
        await client.exportLog().catch((e) => (rejected = e.message));
        checkBool('disconnected export rejects', /not connected/.test(rejected), rejected);

        client.connect('ws://localhost:8765');
        const ws = FakeWS.last;
        ws.open();
        const p1 = client.exportLog(5000);
        const p2 = client.exportLog(5000);
        checkBool('single-in-flight shares the promise', p1 === p2, 'same promise');
        checkBool(
            'log_export sent once',
            ws.sent.filter((m) => m.type === 'log_export').length === 1,
            JSON.stringify(ws.sent)
        );
        ws.message({ type: 'log_export_result', name: 'arena-log-x.jsonl', content: '{"a":1}\n' });
        const got = await p1;
        check('resolves name', got.name, 'arena-log-x.jsonl');
        check('resolves content', got.content, '{"a":1}\n');

        // a second export after settle sends a fresh request
        const p3 = client.exportLog(5000);
        checkBool(
            'new request after settle',
            ws.sent.filter((m) => m.type === 'log_export').length === 2,
            'sent again'
        );
        ws.message({ type: 'log_export_result', error: 'no log file has been written' });
        let err3 = null;
        await p3.catch((e) => (err3 = e.message));
        checkBool('bridge error rejects', /no log file/.test(err3), err3);

        // timeout path
        const p4 = client.exportLog(10);
        let err4 = null;
        await p4.catch((e) => (err4 = e.message));
        checkBool('timeout rejects', /timed out/.test(err4), err4);

        // the socket drops while pending (the bridge went away) → "bridge lost"
        const p5 = client.exportLog(5000);
        ws.close();
        let err5 = null;
        await p5.catch((e) => (err5 = e.message));
        checkBool('a dropped socket rejects pending export', /bridge lost/.test(err5), err5);
        // the operator disconnects while pending → "disconnected"
        client.connect('ws://localhost:8765');
        FakeWS.last.open();
        const p6 = client.exportLog(5000);
        client.disconnect();
        let err6 = null;
        await p6.catch((e) => (err6 = e.message));
        checkBool('disconnect() rejects pending export', /disconnected/.test(err6), err6);
    }

    // ── LAB-303 S1 (ww18, 2026-10-15): the bridge was hard-killed mid closed loop and
    // the Studio only showed "bridge disconnected" — no event the runner could act on.
    console.log('\n=== bridge LOST: unexpected close → fail closed, fail pending, then "lost" ===');
    {
        const applied = [];
        const client = new FicTracBridgeClient({
            WebSocketImpl: FakeWS,
            applyFrame: (i) => {
                applied.push(i);
                return Promise.resolve();
            },
            clampFrame: (i) => i
        });
        const lost = [];
        const applyEvents = [];
        const logs = [];
        let applyAtLost = null;
        let exportSettledAtLost = false;
        client.on('apply', (on) => applyEvents.push(on));
        client.on('log', (m, k) => logs.push([k, m]));
        client.connect('ws://localhost:8765');
        const ws = FakeWS.last;
        ws.open();
        client.setLogging(true);
        ws.message({
            type: 'log_control_ack',
            enabled: true,
            level: 'behavior_v2',
            requested: 'behavior_v2',
            file: 'arena-log-20261015-153548-287.jsonl'
        });
        check('logFile from the ack', client.logFile, 'arena-log-20261015-153548-287.jsonl');
        client.setApply(true);
        client.handleFrame(4, { type: 'frame', index: 4 });
        await tick();
        check('closed loop applying before the loss', applied, [4]);
        // A pending export (15 s default timeout) and a pending level ack.
        const t0 = Date.now();
        let exportErr = null;
        const exp = client.exportLog(15000).catch((e) => (exportErr = e.message));
        client.setLogging(true); // re-request → the ack is pending again
        const ack = client.waitForLogLevelAck(15000);
        client.on('lost', (info) => {
            lost.push(info);
            applyAtLost = client.apply;
            exportSettledAtLost = exportErr !== null || client._exportPending === null;
        });
        // The bridge process dies: the socket closes without disconnect() asking.
        ws.readyState = 3;
        ws.onclose({ code: 1006, reason: '', wasClean: false });
        await exp;
        check('one "lost" event', lost.length, 1);
        check(
            'lost info names the close + that a closed loop was running',
            [lost[0].code, lost[0].wasClean, lost[0].apply, lost[0].url],
            [1006, false, true, 'ws://localhost:8765']
        );
        check('apply was already OFF when "lost" fired (fail closed first)', applyAtLost, false);
        check('…and an apply:false event went out', applyEvents[applyEvents.length - 1], false);
        checkBool('pending export already settled when "lost" fired', exportSettledAtLost);
        checkBool(
            'pending export rejected at once with "bridge lost" (not after its 15 s timeout)',
            /bridge lost/.test(exportErr) && Date.now() - t0 < 1000,
            exportErr + ' after ' + (Date.now() - t0) + ' ms'
        );
        check('pending level-ack waiter resolved null at once', await ack, null);
        check('connected false', client.connected, false);
        check('logFile cleared', client.logFile, null);
        check('lastLoss kept for the page', client.lastLoss && client.lastLoss.code, 1006);
        checkBool(
            'an err log line says the bridge was lost',
            logs.some(([k, m]) => k === 'err' && /bridge lost/.test(m)),
            JSON.stringify(logs)
        );
        // A frame arriving after the loss (it cannot, but a stray one must not drive).
        client.handleFrame(9, { type: 'frame', index: 9 });
        await tick();
        check('nothing applied after the loss', applied, [4]);
    }

    console.log('\n=== bridge LOST is only an UNEXPECTED close of an OPEN socket ===');
    {
        const client = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        let lost = 0;
        client.on('lost', () => lost++);
        // (a) the operator disconnects: FakeWS fires onclose synchronously inside close()
        client.connect('ws://localhost:8765');
        FakeWS.last.open();
        client.disconnect();
        check('disconnect() → no "lost"', lost, 0);
        check('disconnect() → lastLoss stays null', client.lastLoss, null);
        // (b) a connect attempt that never opened (bridge not running) is not a loss
        client.connect('ws://localhost:8765');
        const never = FakeWS.last;
        never.readyState = 3;
        never.onclose({ code: 1006 });
        check('failed connect → no "lost"', lost, 0);
        // (c) a superseded socket closing after a reconnect leaves the new one alone
        client.connect('ws://localhost:8765');
        const oldWs = FakeWS.last;
        oldWs.open();
        oldWs.close = function () {
            this.readyState = 2; // a real browser fires onclose later, asynchronously
        };
        // A request still waiting on the old socket must fail fast at disconnect(): the
        // old socket's late onclose is ignored as stale and the new one never answers it.
        const staleExport = client.exportLog(5000).then(
            () => 'resolved',
            (e) => e.message
        );
        client.disconnect();
        client.connect('ws://localhost:8765');
        const newWs = FakeWS.last;
        newWs.open();
        check(
            'export pending on the superseded socket fails fast',
            await staleExport,
            'bridge disconnected during log export'
        );
        oldWs.readyState = 3;
        oldWs.onclose({ code: 1000 });
        checkBool('stale close leaves the new socket connected', client.connected === true);
        check('stale close → no "lost"', lost, 0);
        newWs.readyState = 3;
        newWs.onclose({ code: 1006 });
        check('the live socket dropping IS a loss', lost, 1);
        check('apply was off → info.apply false', client.lastLoss.apply, false);
        // (d) reconnecting OVER a socket that is still closing (no disconnect() call)
        // settles the requests waiting on it; its late onclose is then ignored as stale.
        client.connect('ws://localhost:8765');
        const closing = FakeWS.last;
        closing.open();
        const exp2 = client.exportLog(5000).then(
            () => 'resolved',
            (e) => e.message
        );
        closing.readyState = 2; // CLOSING: connected === false, so connect() proceeds
        client.connect('ws://localhost:8765');
        const fresh = FakeWS.last;
        fresh.open();
        check(
            'export pending on a closing socket fails on reconnect',
            await exp2,
            'bridge disconnected during log export'
        );
        closing.readyState = 3;
        closing.onclose({ code: 1000 });
        checkBool('the stale close leaves the fresh socket connected', client.connected === true);
        check('stale close after a reconnect → still one loss', lost, 1);
    }

    console.log('\n=== log level (behavior_v2 default / v1 + full selectable) ===');
    {
        const client = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        check('LOG_LEVELS exposed, v2 first', FicTracBridgeClient.LOG_LEVELS, [
            'behavior_v2',
            'behavior_v1',
            'full'
        ]);
        client.connect('ws://localhost:8765');
        const ws = FakeWS.last;
        ws.open();
        const lastEnable = () => ws.sent.filter((m) => m.type === 'log_control' && m.enabled).pop();
        client.setLogging(true);
        check('setLogging asserts default level behavior_v2', lastEnable().level, 'behavior_v2');
        check('logLevel getter = requested level', client.logLevel, 'behavior_v2');
        client.setLogLevel('behavior_v1');
        client.setLogging(true);
        check('setLogLevel(behavior_v1) still selectable', lastEnable().level, 'behavior_v1');
        client.setLogLevel('full');
        client.setLogging(true);
        check('setLogLevel(full) → level full', lastEnable().level, 'full');
        client.setLogLevel('bogus'); // ignored
        client.setLogging(true);
        check('unknown level ignored (stays full)', lastEnable().level, 'full');
        client.setLogging(false);
        const off = ws.sent[ws.sent.length - 1];
        checkBool(
            'disabling sends log_control without a level',
            off.type === 'log_control' && off.enabled === false && off.level === undefined,
            JSON.stringify(off)
        );
    }

    console.log('\n=== bias waveform config (LAB-185) ===');
    {
        const client = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        client.connect('ws://localhost:8765');
        const ws = FakeWS.last;
        ws.open();
        const lastCfg = () => ws.sent.filter((m) => m.type === 'config').pop();

        // Nothing pushed until a bias is set — an old bridge must be unaffected.
        check('bias absent before it is ever set', client.bias, null);
        checkBool(
            'no bias key in the connect-time config',
            lastCfg().bias === undefined,
            JSON.stringify(lastCfg())
        );

        // THE regression this guards: `bias` is the one OBJECT-valued config key, and
        // sendConfig() gates the scalars on Number.isFinite — an object would be dropped.
        const seen = [];
        client.on('bias', (b) => seen.push(b));
        client.setConfig({ bias: { type: 'sine', amplitude: 90, frequency: 0.5 } });
        check('object-valued bias survives setConfig', lastCfg().bias, {
            type: 'sine',
            amplitude: 90,
            frequency: 0.5
        });
        check("'bias' event fired with the normalized spec", seen, [
            { type: 'sine', amplitude: 90, frequency: 0.5 }
        ]);
        check('bias getter reflects it', client.bias.type, 'sine');

        // Scalars still work alongside it, and still gate on finiteness.
        client.setConfig({ gain: 3.6, frames: 60 });
        check('scalars pushed alongside bias', [lastCfg().gain, lastCfg().frames], [3.6, 60]);
        check('bias persists across a scalar-only setConfig', lastCfg().bias.type, 'sine');
        client.setConfig({ gain: NaN });
        checkBool(
            'non-finite scalar omitted from the push',
            lastCfg().gain === undefined,
            JSON.stringify(lastCfg())
        );
        checkBool('bias still rides along', lastCfg().bias.type === 'sine', 'bias intact');
        client.setConfig({ gain: 3.6 }); // restore for the checks below

        // start_frame (per-trial start position) is a ONE-SHOT: on this push only.
        client.setConfig({ coupling: -1, frames: 200, start_frame: 57, epoch: true });
        check(
            'start_frame rides with coupling/frames/epoch on the same push',
            [lastCfg().coupling, lastCfg().frames, lastCfg().start_frame, lastCfg().epoch],
            [-1, 200, 57, true]
        );
        checkBool('start_frame is NOT stored in config', client.config.start_frame === undefined);
        client.sendConfig();
        checkBool(
            'a later plain push carries no start_frame',
            lastCfg().start_frame === undefined,
            JSON.stringify(lastCfg())
        );
        client.setConfig({ start_frame: 12.5 });
        checkBool('non-integer start_frame is dropped', lastCfg().start_frame === undefined);
        client.setConfig({ start_frame: -3 });
        checkBool('negative start_frame is dropped', lastCfg().start_frame === undefined);

        // Coercion: string scalars from YAML/DOM must become numbers.
        client.setConfig({ bias: { type: 'square', amplitude: '30', frequency: '2' } });
        check('string amplitude/frequency coerced', lastCfg().bias, {
            type: 'square',
            amplitude: 30,
            frequency: 2
        });

        // Re-pushing the SAME waveform must still reach the bridge (it re-zeros the
        // phase clock there, which is how each closed-loop epoch restarts at phase 0)
        // even though no 'bias' event fires, since nothing changed.
        const before = seen.length;
        const sentBefore = ws.sent.filter((m) => m.type === 'config').length;
        client.setConfig({ bias: { type: 'square', amplitude: 30, frequency: 2 } });
        checkBool(
            'identical bias still pushed (phase reset)',
            ws.sent.filter((m) => m.type === 'config').length === sentBefore + 1,
            'config resent'
        );
        check('no bias event when unchanged', seen.length, before);

        // stopClosedLoop's clear: {type:'none'} must be SENT (not omitted), so the
        // bridge stops integrating instead of leaking the waveform into later trials.
        client.setConfig({ bias: { type: 'none' } });
        check('type none is pushed, not dropped', lastCfg().bias, {
            type: 'none',
            amplitude: 0,
            frequency: 0
        });
        check("'bias' event fired for the clear", seen[seen.length - 1].type, 'none');

        // Explicit null clears it entirely (nothing more pushed).
        client.setBias(null);
        check('setBias(null) clears', client.bias, null);
        checkBool(
            'cleared bias omitted from config',
            lastCfg().bias === undefined,
            JSON.stringify(lastCfg())
        );

        // Reconnect must re-assert the bias, or a mid-run bridge restart would
        // silently drop the disturbance.
        client.setBias({ type: 'constant', amplitude: 45 });
        client.disconnect();
        client.connect('ws://localhost:8765');
        const ws2 = FakeWS.last;
        ws2.open();
        const cfg2 = ws2.sent.filter((m) => m.type === 'config').pop();
        check('bias re-sent on reconnect', cfg2.bias, {
            type: 'constant',
            amplitude: 45,
            frequency: 0
        });
        client.disconnect();
    }

    console.log('\n=== live bias angle from the frame message ===');
    {
        const client = new FicTracBridgeClient({ applyFrame: () => Promise.resolve() });
        check('biasAngleDeg null before any frame', client.biasAngleDeg, null);
        client.handleFrame(7, { hd: 0.1, x: 0, y: 0, bias: 12.5 });
        check('biasAngleDeg picked up from the frame', client.biasAngleDeg, 12.5);
        // An older bridge sends no `bias` field — must read as inactive, not stale.
        client.handleFrame(8, { hd: 0.2, x: 0, y: 0 });
        check('biasAngleDeg back to null when absent', client.biasAngleDeg, null);
        client.handleFrame(9, { hd: 0.3, x: 0, y: 0, bias: 0 });
        check('a zero bias angle is kept (not confused with absent)', client.biasAngleDeg, 0);
    }

    // The bridge wraps indices on its own n_frames, but only the host knows whether
    // the config push that set it ever landed. The default clamp wraps on the count
    // we last pushed, so a disagreement can't send the arena a frame index the
    // loaded pattern doesn't have (bench, 2026-08-12: that showed as a flickering
    // panel map and wedged the display engine until a power cycle).
    console.log('\n=== default clamp wraps on the pushed frame count ===');
    {
        const applied = [];
        const client = new FicTracBridgeClient({
            applyFrame: (i) => (applied.push(i), Promise.resolve())
        });
        check('frames unknown before any push', client.frames, null);
        client.setApply(true);
        client.handleFrame(250);
        await tick();
        check('unknown count passes the index through unchanged', applied, [250]);

        client.setConfig({ frames: 20 });
        check('frames records the pushed count', client.frames, 20);
        applied.length = 0;
        client.handleFrame(37);
        await tick();
        check('index wraps onto the 20-frame pattern', applied, [17]);
        applied.length = 0;
        client.handleFrame(-3);
        await tick();
        check('a negative index wraps non-negative (not -3)', applied, [17]);
        applied.length = 0;
        client.handleFrame(19);
        await tick();
        check('an in-range index is untouched', applied, [19]);

        // An explicit consumer clamp still wins over the default.
        const custom = [];
        const c2 = new FicTracBridgeClient({
            applyFrame: (i) => (custom.push(i), Promise.resolve()),
            clampFrame: () => 7
        });
        c2.setConfig({ frames: 20 });
        c2.setApply(true);
        c2.handleFrame(500);
        await tick();
        check('an injected clampFrame overrides the default', custom, [7]);
    }

    console.log('\n=== hello_ack / log_control_ack: the bridge names the level it writes ===');
    {
        const client = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        const events = [];
        const logs = [];
        client.on('loglevel', (i) => events.push(i));
        client.on('log', (m, kind) => logs.push([kind, m]));
        client.connect('ws://localhost:8765');
        const ws = FakeWS.last;
        ws.open();
        check('no hello_ack yet → bridgeInfo null', client.bridgeInfo, null);
        check(
            'no hello_ack yet → bridgeSupportsLevel unknown (null)',
            client.bridgeSupportsLevel('behavior_v2'),
            null
        );
        check('nothing acked yet', client.ackedLogLevel, null);
        // A pre-3.0 bridge never acks: waitForLogLevelAck resolves null after the timeout.
        client.setLogging(true);
        check('old bridge: wait times out → null', await client.waitForLogLevelAck(15), null);
        // A 3.0 bridge answers hello with its levels.
        ws.message({
            type: 'hello_ack',
            bridge: '3.0 · behavior_v2',
            levels: ['behavior_v2', 'behavior_v1', 'full'],
            level: 'behavior_v2',
            logging: false
        });
        check(
            'hello_ack recorded (connectors null: a bridge without device connectors; remote false: no remote-control relay; live false: no dashboard rows)',
            client.bridgeInfo,
            {
                version: '3.0 · behavior_v2',
                levels: ['behavior_v2', 'behavior_v1', 'full'],
                level: 'behavior_v2',
                connectors: null,
                remote: false,
                live: false
            }
        );
        check('bridgeSupportsLevel(v2) true', client.bridgeSupportsLevel('behavior_v2'), true);
        check('bridgeSupportsLevel(bogus) false', client.bridgeSupportsLevel('behavior_v9'), false);
        check(
            'hello loglevel event ok',
            [events[0].source, events[0].ok, events[0].level],
            ['hello', true, 'behavior_v2']
        );
        checkBool(
            'no warning when supported',
            logs.filter((l) => l[0] === 'err').length === 0,
            JSON.stringify(logs)
        );
        // Enable logging; the ack names the same level → ok, waiters resolve.
        client.setLogging(true);
        const pending = client.waitForLogLevelAck(5000);
        ws.message({
            type: 'log_control_ack',
            enabled: true,
            level: 'behavior_v2',
            requested: 'behavior_v2',
            file: 'arena-log-1.jsonl'
        });
        check('ack → ackedLogLevel', client.ackedLogLevel, 'behavior_v2');
        check('waitForLogLevelAck resolves with the acked level', await pending, 'behavior_v2');
        check(
            'already acked → immediate resolve',
            await client.waitForLogLevelAck(5000),
            'behavior_v2'
        );
        const e = events[events.length - 1];
        check(
            'log_control loglevel event',
            [e.source, e.ok, e.level, e.requested, e.file, e.enabled],
            ['log_control', true, 'behavior_v2', 'behavior_v2', 'arena-log-1.jsonl', true]
        );
        // Disable → acked level cleared, ack with enabled:false is ok regardless of level.
        client.setLogging(false);
        check('setLogging(false) clears acked level (pending)', client.ackedLogLevel, null);
        ws.message({
            type: 'log_control_ack',
            enabled: false,
            level: 'behavior_v2',
            requested: null,
            file: 'arena-log-1.jsonl'
        });
        check('disabled ack keeps ackedLogLevel null', client.ackedLogLevel, null);
        check('disabled ack is ok', events[events.length - 1].ok, true);
        // MISMATCH: the bridge cannot write what we asked → warning + ok:false.
        client.setLogging(true);
        ws.message({
            type: 'log_control_ack',
            enabled: true,
            level: 'behavior_v1',
            requested: 'behavior_v2',
            file: 'arena-log-2.jsonl'
        });
        const m = events[events.length - 1];
        check(
            'mismatch → ok false, level = what the bridge writes',
            [m.ok, m.level, m.requested],
            [false, 'behavior_v1', 'behavior_v2']
        );
        check(
            "mismatch → ackedLogLevel is the bridge's level",
            client.ackedLogLevel,
            'behavior_v1'
        );
        checkBool(
            'mismatch → err log line names both levels',
            logs.some(
                (l) =>
                    l[0] === 'err' &&
                    /too old for behavior_v2/.test(l[1]) &&
                    /logging behavior_v1/.test(l[1])
            ),
            JSON.stringify(logs.slice(-1))
        );
        // hello_ack from a bridge that lacks the requested level warns up front.
        const before = logs.length;
        ws.message({
            type: 'hello_ack',
            bridge: '2.9',
            levels: ['behavior_v1', 'full'],
            level: 'behavior_v1',
            logging: true
        });
        check(
            'hello without our level → loglevel ok:false with fallback level',
            [events[events.length - 1].ok, events[events.length - 1].level],
            [false, 'behavior_v1']
        );
        checkBool(
            'hello without our level → err log line',
            logs.length === before + 1 &&
                logs[before][0] === 'err' &&
                /cannot write behavior_v2/.test(logs[before][1]),
            JSON.stringify(logs.slice(before))
        );
        // Disconnect resets negotiation state (a fresh setLogging clears the
        // previous ack, so the waiter is really pending when the socket closes).
        client.setLogging(true);
        check('fresh setLogging → acked level pending again', client.ackedLogLevel, null);
        const w = client.waitForLogLevelAck(5000);
        ws.close();
        check('close → pending waiter resolves null', await w, null);
        check('close → bridgeInfo reset', client.bridgeInfo, null);
        check('close → ackedLogLevel reset', client.ackedLogLevel, null);
        check(
            'not connected → wait resolves null immediately',
            await client.waitForLogLevelAck(5000),
            null
        );
    }

    console.log('\n=== #199: indices wrap into the configured frame count before apply ===');
    {
        const applied = [];
        const client = new FicTracBridgeClient({
            applyFrame: (i) => {
                applied.push(i);
                return Promise.resolve();
            },
            clampFrame: (i) => i
        });
        client.setApply(true);
        client.setConfig({ frames: 20 });
        client.handleFrame(156); // computed with the previous 200-frame modulus
        await tick();
        client.handleFrame(19);
        await tick();
        client.handleFrame(-1); // negative wraps too
        await tick();
        check('156 mod 20 → 16, in-range untouched, -1 → 19', applied, [16, 19, 19]);
        client.setConfig({ frames: 200 });
        client.handleFrame(156);
        await tick();
        check('with the 200-frame modulus 156 passes through', applied[applied.length - 1], 156);
        const c2 = new FicTracBridgeClient({
            applyFrame: (i) => {
                applied.push(i);
                return Promise.resolve();
            },
            clampFrame: (i) => i
        });
        c2.setApply(true);
        c2.handleFrame(999); // no frames configured → no wrap
        await tick();
        check('no configured frame count → index untouched', applied[applied.length - 1], 999);
    }

    console.log('\n=== fault latch (fw #50): repeated apply failures fail closed ===');
    {
        // applyFrame fails (link timeout) for the given indices, succeeds otherwise.
        const failOn = new Set();
        const mk = (opts) => {
            const client = new FicTracBridgeClient(
                Object.assign(
                    {
                        applyFrame: (i) =>
                            failOn.has(i)
                                ? Promise.reject(
                                      new Error('response timeout after 500 ms (cmd 0x70)')
                                  )
                                : Promise.resolve(),
                        clampFrame: (i) => i,
                        now: () => 42
                    },
                    opts || {}
                )
            );
            const faults = [];
            const applyEv = [];
            client.on('fault', (f) => faults.push(f));
            client.on('apply', (on) => applyEv.push(on));
            client.setApply(true);
            return { client, faults, applyEv };
        };
        const drive = async (client, indices) => {
            for (const i of indices) {
                client.handleFrame(i);
                await tick();
                await tick();
            }
        };

        // Three straight timeouts → one fault, apply forced off, loop stops.
        failOn.clear();
        [10, 11, 12].forEach((i) => failOn.add(i));
        let t = mk();
        await drive(t.client, [1, 2, 10, 11, 12, 13]);
        check('three consecutive failures → exactly one fault', t.faults.length, 1);
        check('fault kind', t.faults[0] && t.faults[0].kind, 'controller_unresponsive');
        check('fault counts failures in window', t.faults[0] && t.faults[0].failures, 3);
        check('fault carries the last error', /timeout/.test(t.faults[0].lastError), true);
        check('apply forced OFF on fault', t.client.apply, false);
        check('apply=false event emitted', t.applyEv[t.applyEv.length - 1], false);
        check('stats expose the fault', !!t.client.stats.fault, true);
        check('stats count failures', t.client.stats.applyFailures, 3);
        check('frame 13 was NOT applied (loop stopped)', t.client.stats.applied, 2);

        // An isolated timeout (one failure, then successes) must NOT fault.
        failOn.clear();
        failOn.add(5);
        t = mk();
        await drive(t.client, [1, 2, 5, 6, 7, 8, 9]);
        check('isolated failure → no fault', t.faults.length, 0);
        check('isolated failure keeps apply ON', t.client.apply, true);
        check('isolated failure counted', t.client.stats.applyFailures, 1);

        // Interleaved: fail, ok, fail, ok, fail — "3 of the last 10", not
        // "3 consecutive" (a late reply to an old 0x70 can look like a success).
        failOn.clear();
        [20, 22, 24].forEach((i) => failOn.add(i));
        t = mk();
        await drive(t.client, [20, 21, 22, 23, 24, 25]);
        check('3 failures within the window → fault (interleaved)', t.faults.length, 1);

        // Window is bounded: 2 failures, then 10 successes, then 1 failure → no fault.
        failOn.clear();
        [30, 31, 45].forEach((i) => failOn.add(i));
        t = mk();
        await drive(t.client, [30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 45]);
        check('old failures age out of the window', t.faults.length, 0);

        // setApply(true) after a fault clears the latch + window.
        failOn.clear();
        [50, 51, 52].forEach((i) => failOn.add(i));
        t = mk();
        await drive(t.client, [50, 51, 52]);
        check('faulted', t.faults.length, 1);
        t.client.setApply(true);
        check('re-arming apply clears the fault', t.client.fault, null);
        failOn.clear();
        await drive(t.client, [60, 61]);
        check('drives again after re-arm', t.client.stats.applied, 2);
        check('no second fault without new failures', t.faults.length, 1);

        // Configurable threshold/window.
        failOn.clear();
        [70, 71].forEach((i) => failOn.add(i));
        t = mk({ faultThreshold: 2, faultWindow: 4 });
        await drive(t.client, [70, 71]);
        check('custom threshold 2 → fault after two failures', t.faults.length, 1);
        check('custom window reported', t.faults[0] && t.faults[0].window, 2);
    }

    console.log('\n=== coupling + deg_per_frame (bridge 3.3) — gain is the pitch alias ===');
    {
        const client = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        const warns = [];
        client.on('log', (m, kind) => warns.push([kind, m]));
        client.connect('ws://x');
        FakeWS.last.readyState = 1;
        FakeWS.last.onopen && FakeWS.last.onopen();
        const lastCfg = () => FakeWS.last.sent.filter((m) => m.type === 'config').pop();
        check(
            'defaults: coupling 1, pitch 1.8 under both names',
            [lastCfg().coupling, lastCfg().deg_per_frame, lastCfg().gain],
            [1, 1.8, 1.8]
        );
        client.setConfig({ coupling: 0.75, deg_per_frame: 3.6 });
        check(
            'coupling + pitch pushed',
            [lastCfg().coupling, lastCfg().deg_per_frame],
            [0.75, 3.6]
        );
        check('legacy gain key mirrors the pitch for a 3.2 bridge', lastCfg().gain, 3.6);
        check('getters', [client.coupling, client.degPerFrame], [0.75, 3.6]);
        client.setConfig({ gain: 1.8 });
        check(
            'gain (alias) sets the pitch',
            [client.degPerFrame, lastCfg().deg_per_frame],
            [1.8, 1.8]
        );
        client.setConfig({ epoch: true, coupling: 1 });
        check('epoch:true rides ONE push', lastCfg().epoch, true);
        client.setConfig({ offset: 0 });
        check('...and is not repeated', lastCfg().epoch, undefined);
        check('no hello_ack yet → supportsCoupling unknown', client.supportsCoupling(), null);
        FakeWS.last.onmessage({
            data: JSON.stringify({
                type: 'hello_ack',
                bridge: '3.2 · behavior_v2 (…)',
                levels: ['behavior_v2'],
                level: 'behavior_v2',
                logging: false
            })
        });
        check('3.2 bridge → no coupling support', client.supportsCoupling(), false);
        const before = warns.length;
        client.setConfig({ coupling: 1.25 });
        checkBool(
            'asking a 3.2 bridge for k≠1 warns',
            warns.length === before + 1 && /predates coupling/.test(warns[warns.length - 1][1]),
            JSON.stringify(warns.slice(-1))
        );
        client.setConfig({ coupling: 1 });
        check('k = 1 does not warn', warns.length, before + 1);
        FakeWS.last.onmessage({
            data: JSON.stringify({
                type: 'hello_ack',
                bridge: '3.3 · behavior_v2 + coupling',
                levels: ['behavior_v2'],
                level: 'behavior_v2',
                logging: false
            })
        });
        check('3.3 bridge → coupling supported', client.supportsCoupling(), true);
        client.setConfig({ coupling: 0.5 });
        check('no warning on a 3.3 bridge', warns.length, before + 1);
        // start_frame (the closed-loop start position) needs 3.4; a 3.3 bridge opens on 0.
        check('3.3 bridge → start_frame NOT supported', client.supportsStartFrame(), false);
        FakeWS.last.onmessage({
            data: JSON.stringify({
                type: 'hello_ack',
                bridge: '3.4 · behavior_v2 + start_frame + epoch-stamped frames',
                levels: ['behavior_v2'],
                level: 'behavior_v2',
                logging: false
            })
        });
        check('3.4 bridge → start_frame supported', client.supportsStartFrame(), true);
        check('3.4 bridge → coupling still supported', client.supportsCoupling(), true);
        FakeWS.last.onmessage({
            data: JSON.stringify({ type: 'hello_ack', bridge: '4.0', levels: [], logging: false })
        });
        check(
            '4.0 bridge → start_frame supported (major beats minor)',
            client.supportsStartFrame(),
            true
        );
    }

    console.log('\n=== connector_command / connector_reply (LAB-303 device connectors) ===');
    {
        const RealWS = global.WebSocket;
        global.WebSocket = FakeWS;
        try {
            const client = new FicTracBridgeClient({ applyFrame: () => Promise.resolve() });
            check(
                'supportsConnector null before any hello_ack',
                client.supportsConnector('bias'),
                null
            );
            // Not connected → immediate error outcome, never a throw.
            const offline = await client.connectorCommand({
                connector: 'bias',
                plugin: 'camera',
                command: 'getTimestamp'
            });
            check('not connected → outcome error', [offline.ok, offline.outcome], [false, 'error']);
            client.connect('ws://x');
            const ws = FakeWS.last;
            ws.open();
            // A ≤ 3.4 bridge: hello_ack without `connectors` → null (unknown), not false.
            ws.message({
                type: 'hello_ack',
                bridge: '3.4',
                levels: ['behavior_v2'],
                level: 'behavior_v2'
            });
            check('3.4 hello_ack → supportsConnector null', client.supportsConnector('bias'), null);
            ws.message({
                type: 'hello_ack',
                bridge: '3.4 · rig',
                levels: ['behavior_v2'],
                level: 'behavior_v2',
                connectors: ['bias']
            });
            check(
                'connectors advertised → true/false',
                [client.supportsConnector('bias'), client.supportsConnector('daq')],
                [true, false]
            );
            // Round trip: the sent message carries id/connector/plugin/command/params; the
            // matching reply resolves the promise with the bridge's fields merged in.
            const p1 = client.connectorCommand({
                connector: 'bias',
                plugin: 'camera',
                command: 'startRecording',
                params: { filename: 'a.avi' },
                timeoutS: 5
            });
            const sent = ws.sent.filter((m) => m.type === 'connector_command').pop();
            check(
                'connector_command sent with the request fields',
                [sent.connector, sent.plugin, sent.command, sent.params, sent.timeout_s],
                ['bias', 'camera', 'startRecording', { filename: 'a.avi' }, 5]
            );
            checkBool(
                'connector_command carries an id',
                typeof sent.id === 'string' && sent.id.length > 0,
                sent.id
            );
            ws.message({ type: 'connector_reply', id: 'not-ours', ok: true, outcome: 'ok' }); // another client's → ignored
            ws.message({
                type: 'connector_reply',
                id: sent.id,
                ok: true,
                outcome: 'ok',
                value: '/v/a.avi',
                rtt_ms: 180.1,
                artifact: { kind: 'video', path: '/v/a.avi' }
            });
            const r1 = await p1;
            check(
                'reply resolves with ok/outcome/value/artifact',
                [r1.ok, r1.outcome, r1.value, r1.artifact.path, r1.plugin, r1.command],
                [true, 'ok', '/v/a.avi', '/v/a.avi', 'camera', 'startRecording']
            );
            check('reply has no wire `type` field', r1.type, undefined);
            // Error reply from the device node → ok false, outcome error, error text kept.
            const p2 = client.connectorCommand({
                connector: 'bias',
                plugin: 'camera',
                command: 'bogus'
            });
            const s2 = ws.sent.filter((m) => m.type === 'connector_command').pop();
            ws.message({
                type: 'connector_reply',
                id: s2.id,
                ok: false,
                outcome: 'error',
                error: "unknown plugin command 'bogus'"
            });
            const r2 = await p2;
            check(
                'error reply → ok false + error text',
                [r2.ok, r2.outcome, r2.error],
                [false, 'error', "unknown plugin command 'bogus'"]
            );
            // No reply within timeoutMs → UNKNOWN (the command may have taken effect).
            const p3 = client.connectorCommand({
                connector: 'bias',
                plugin: 'camera',
                command: 'getTimestamp',
                timeoutMs: 20
            });
            const r3 = await p3;
            check('timeout → outcome unknown', [r3.ok, r3.outcome], [false, 'unknown']);
            const s3 = ws.sent.filter((m) => m.type === 'connector_command').pop();
            ws.message({ type: 'connector_reply', id: s3.id, ok: true, outcome: 'ok' }); // late reply: dropped, no throw
            // Disconnect with a command in flight → unknown, and the waiter table is empty.
            const p4 = client.connectorCommand({
                connector: 'bias',
                plugin: 'camera',
                command: 'stopRecording'
            });
            ws.close();
            const r4 = await p4;
            check(
                'bridge lost mid-flight → outcome unknown',
                [r4.ok, r4.outcome, r4.error],
                [false, 'unknown', 'bridge lost']
            );
            check('no waiters left after disconnect', client._cmdWaiters.size, 0);
        } finally {
            global.WebSocket = RealWS;
        }
    }

    console.log('\n=== remote-control mode (LAB-357): attach, run_request, run_status ===');
    {
        const HELLO_GATEWAY = {
            type: 'hello_ack',
            bridge: '3.4 · rig plan-b',
            levels: ['behavior_v2', 'behavior_v1', 'full'],
            level: 'behavior_v2',
            remote: true
        };
        const HELLO_34 = {
            type: 'hello_ack',
            bridge: '3.4 · behavior_v2',
            levels: ['behavior_v2', 'behavior_v1', 'full'],
            level: 'behavior_v2'
        };
        const client = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        const attachEvents = [];
        const requests = [];
        client.on('remote_attach', (i) => attachEvents.push(i));
        client.on('run_request', (m) => requests.push(m));
        check('supportsRemote: unknown before any hello_ack', client.supportsRemote(), null);
        const offline = await client.remoteAttach(true);
        check(
            'remoteAttach while disconnected → not ok, never rejects',
            [offline.ok, offline.on, offline.error],
            [false, false, 'bridge not connected']
        );
        checkBool('… and it does not start wanting a re-attach', client.remoteWanted === false);
        check(
            'sendRunStatus while disconnected → false',
            client.sendRunStatus({ id: 'r', state: 'done' }),
            false
        );

        // Bridge 3.4: hello_ack without `remote` → refuse, send nothing.
        client.connect('ws://x');
        let ws = FakeWS.last;
        ws.open();
        const early = await client.remoteAttach(true);
        checkBool(
            'before hello_ack: refused (unknown is not yes)',
            early.ok === false && /has not answered hello/.test(early.error)
        );
        ws.message(HELLO_34);
        check('supportsRemote: false on bridge 3.4', client.supportsRemote(), false);
        const r34 = await client.remoteAttach(true);
        checkBool(
            'bridge 3.4 → refused with the reason',
            r34.ok === false && /does not support remote control/.test(r34.error),
            JSON.stringify(r34)
        );
        checkBool(
            'nothing was sent to a bridge without the relay',
            ws.sent.filter((m) => m.type === 'remote_attach').length === 0
        );
        client.disconnect();

        // The rig gateway: attach, ack, events.
        client.connect('ws://x');
        ws = FakeWS.last;
        ws.open();
        ws.message(HELLO_GATEWAY);
        check('supportsRemote: true on the gateway', client.supportsRemote(), true);
        checkBool(
            'no attach is sent on connect unless it is wanted',
            ws.sent.filter((m) => m.type === 'remote_attach').length === 0
        );
        const p1 = client.remoteAttach(true);
        check(
            'remote_attach on:true sent',
            ws.sent.filter((m) => m.type === 'remote_attach').pop(),
            { type: 'remote_attach', on: true }
        );
        checkBool('not attached until the gateway says so', client.remoteAttached === false);
        ws.message({ type: 'remote_attach_ack', ok: true, on: true });
        check('ack resolves the promise', await p1, { ok: true, on: true, error: null });
        checkBool('attached', client.remoteAttached === true && client.remoteWanted === true);
        check(
            "'remote_attach' event carries the ack",
            [attachEvents.length, attachEvents[0].ok, attachEvents[0].on, attachEvents[0].auto],
            [1, true, true, false]
        );

        // run_request is handed to subscribers, untouched; the client starts nothing itself.
        const req = {
            type: 'run_request',
            id: 'r1',
            action: 'run',
            name: 'a.yaml',
            protocol: 'version: 3\n'
        };
        ws.message(req);
        check("'run_request' event carries the message verbatim", requests, [req]);
        check(
            'sendRunStatus sends a run_status',
            [
                client.sendRunStatus({
                    id: 'r1',
                    state: 'running',
                    step: { i: 1, n: 2, condition: 'cw' }
                }),
                ws.sent[ws.sent.length - 1]
            ],
            [
                true,
                {
                    id: 'r1',
                    state: 'running',
                    step: { i: 1, n: 2, condition: 'cw' },
                    type: 'run_status'
                }
            ]
        );
        check(
            'sendRunStatus refuses a status without id or state',
            [client.sendRunStatus({ id: 'r1' }), client.sendRunStatus(null)],
            [false, false]
        );

        // A refused attach (another Studio holds the slot).
        const client2 = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        client2.connect('ws://x');
        const ws2 = FakeWS.last;
        ws2.open();
        ws2.message(HELLO_GATEWAY);
        const p2 = client2.remoteAttach(true);
        ws2.message({
            type: 'remote_attach_ack',
            ok: false,
            on: false,
            error: 'another Studio is already in remote-control mode on this gateway'
        });
        const refused = await p2;
        checkBool(
            "a refusal resolves not ok with the gateway's error, and the page is not attached",
            refused.ok === false &&
                /another Studio/.test(refused.error) &&
                client2.remoteAttached === false
        );

        // Bridge LOST while attached: not attached any more, waiters settle, then re-attach on reconnect.
        attachEvents.length = 0;
        const pending = client.remoteAttach(true); // a second attach in flight when the socket dies
        let lostSeen = null;
        client.on('lost', () => {
            lostSeen = { attached: client.remoteAttached, waiter: client._attachWaiter };
        });
        ws.close(); // not asked for → a loss
        check('an attach in flight settles at the loss (fail-fast, no 3 s wait)', await pending, {
            ok: false,
            on: false,
            error: 'bridge lost'
        });
        checkBool(
            "before 'lost' fires: no longer attached and no waiter left",
            lostSeen && lostSeen.attached === false && lostSeen.waiter === null,
            JSON.stringify(lostSeen)
        );
        checkBool(
            "'remote_attach' reports the loss",
            attachEvents.some(
                (e) => e.ok === false && e.on === false && e.reason === 'bridge lost'
            ),
            JSON.stringify(attachEvents)
        );
        checkBool('still wanted: a reconnect re-attaches', client.remoteWanted === true);
        attachEvents.length = 0;
        client.connect('ws://x');
        ws = FakeWS.last;
        ws.open();
        checkBool(
            'no re-attach before the new hello_ack',
            ws.sent.filter((m) => m.type === 'remote_attach').length === 0
        );
        ws.message(HELLO_GATEWAY);
        check(
            're-attach sent by itself on the hello_ack of the reconnect',
            ws.sent.filter((m) => m.type === 'remote_attach'),
            [{ type: 'remote_attach', on: true }]
        );
        ws.message({ type: 'remote_attach_ack', ok: true, on: true });
        checkBool(
            "attached again, reported as an automatic re-attach ('auto')",
            client.remoteAttached === true &&
                attachEvents.length === 1 &&
                attachEvents[0].auto === true &&
                attachEvents[0].ok === true,
            JSON.stringify(attachEvents)
        );

        // A reconnect onto a bridge WITHOUT the relay: no attach sent, the event says why.
        attachEvents.length = 0;
        ws.close();
        client.connect('ws://x');
        ws = FakeWS.last;
        ws.open();
        ws.message(HELLO_34);
        checkBool(
            'reconnect onto bridge 3.4: nothing sent, the event carries the reason',
            ws.sent.filter((m) => m.type === 'remote_attach').length === 0 &&
                attachEvents.some(
                    (e) =>
                        e.ok === false &&
                        e.auto === true &&
                        /does not support remote control/.test(e.error)
                ),
            JSON.stringify(attachEvents)
        );

        // Leaving: on:false ends the wanting first, so a later reconnect never re-attaches.
        ws.close();
        client.connect('ws://x');
        ws = FakeWS.last;
        ws.open();
        ws.message(HELLO_GATEWAY);
        ws.message({ type: 'remote_attach_ack', ok: true, on: true });
        const pOff = client.remoteAttach(false);
        checkBool('leaving stops the wanting at once', client.remoteWanted === false);
        check(
            'remote_attach on:false sent',
            ws.sent.filter((m) => m.type === 'remote_attach').pop(),
            {
                type: 'remote_attach',
                on: false
            }
        );
        ws.message({ type: 'remote_attach_ack', ok: true, on: false });
        check('leave acked', await pOff, { ok: true, on: false, error: null });
        checkBool('detached', client.remoteAttached === false);
        ws.close();
        client.connect('ws://x');
        ws = FakeWS.last;
        ws.open();
        ws.message(HELLO_GATEWAY);
        checkBool(
            'after leaving, a reconnect does NOT re-attach',
            ws.sent.filter((m) => m.type === 'remote_attach').length === 0
        );
        const offNow = await (() => {
            client.disconnect();
            return client.remoteAttach(false);
        })();
        check('leaving while disconnected succeeds locally', offNow, {
            ok: true,
            on: false,
            error: null
        });

        // No ack: the attach times out (not ok), it never hangs.
        const client3 = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        client3.connect('ws://x');
        const ws3 = FakeWS.last;
        ws3.open();
        ws3.message(HELLO_GATEWAY);
        const slow = await client3.remoteAttach(true, 20);
        checkBool(
            'no remote_attach_ack → resolves not ok after the timeout',
            slow.ok === false &&
                /no remote_attach_ack/.test(slow.error) &&
                client3.remoteAttached === false
        );
        client3.disconnect();
    }

    console.log(
        '\n=== sendLive: dashboard rows, their own message type, only to a bridge that says live ==='
    );
    {
        const client = new FicTracBridgeClient({ WebSocketImpl: FakeWS });
        const row = ['ai', 1, 2500, -100, 3];
        checkBool('not connected → false', client.sendLive([row]) === false);
        client.connect('ws://x');
        const ws = FakeWS.last;
        ws.open();
        checkBool(
            'no hello_ack yet → unknown, nothing sent',
            client.supportsLive() === null && client.sendLive([row]) === false
        );
        ws.message({
            type: 'hello_ack',
            bridge: '3.4',
            levels: ['behavior_v2'],
            level: 'behavior_v2'
        });
        checkBool(
            'a bridge without live → false, nothing sent',
            client.supportsLive() === false && client.sendLive([row]) === false
        );
        check(
            'no live or rows message so far',
            ws.sent.filter((m) => m.type === 'live' || m.type === 'rows'),
            []
        );
        ws.message({
            type: 'hello_ack',
            bridge: '3.4 · rig',
            levels: ['behavior_v2'],
            level: 'behavior_v2',
            live: true
        });
        checkBool(
            'gateway with live: true → sent, no log needed',
            client.logging === false && client.sendLive([row]) === true
        );
        check(
            'one live message, never a rows message',
            ws.sent.filter((m) => m.type === 'live' || m.type === 'rows'),
            [{ type: 'live', rows: [row] }]
        );
        checkBool(
            'empty / not an array → true, nothing sent',
            client.sendLive([]) === true && client.sendLive(null) === true
        );
        check('still one live message', ws.sent.filter((m) => m.type === 'live').length, 1);
        client.disconnect();
        checkBool('after disconnect → false', client.sendLive([row]) === false);
    }

    console.log('\n=== Summary ===');
    console.log(`${totalChecks - failures} / ${totalChecks} checks passed`);
    process.exit(failures === 0 ? 0 : 1);
}

main().catch((e) => {
    console.error('test crashed:', e);
    process.exit(1);
});
