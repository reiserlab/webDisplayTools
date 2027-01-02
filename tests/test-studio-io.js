/**
 * test-studio-io.js — the I/O tool's pure helpers (js/studio-io.js):
 * checked replies, and the confirmed connector state kept apart from the request.
 */
'use strict';
const Wire = require('../js/arena-wire-g6.js');
const IO = require('../js/studio-io.js');

let total = 0;
let failed = 0;
function eq(name, got, want) {
    total++;
    const ok = JSON.stringify(got) === JSON.stringify(want);
    if (!ok) failed++;
    console.log(
        (ok ? '  PASS  ' : '  FAIL  ') +
            name +
            (ok ? '' : ': got ' + JSON.stringify(got) + ', expected ' + JSON.stringify(want))
    );
}
const reply = (op, status, payload) =>
    Uint8Array.from([2 + payload.length, status, op].concat(payload));
const ascii = (s) => Array.from(s).map((c) => c.charCodeAt(0));
const thrown = (fn) => {
    try {
        fn();
        return null;
    } catch (e) {
        return e.message;
    }
};

console.log('=== checkReply: a reply that arrives is not an acceptance ===');
eq('ok reply passes', IO.checkReply(Wire, reply(0xaa, 0, []), 'level').ok, true);
eq(
    'an error reply throws with the status and the firmware reason',
    thrown(() => IO.checkReply(Wire, reply(0xac, 1, ascii('bad role')), 'role')),
    'role: the controller refused (status 1 «bad role»)'
);
eq(
    'an error reply without text',
    thrown(() => IO.checkReply(Wire, reply(0xa0, 10, []), 'level')),
    'level: the controller refused (status 10)'
);
eq(
    'no reply at all',
    thrown(() => IO.checkReply(Wire, null, 'mode')),
    'mode: the controller refused (no reply)'
);

console.log('\n=== dioState: confirmed state from whichever read the firmware has ===');
const roles = Wire.decodeDioRole(reply(0xad, 0, [2, 1, 1, 0]));
eq('io_ext firmware: role + level per port', IO.dioState(roles, null), [
    { port: 1, role: 'out_programmable', level: 1 },
    { port: 2, role: 'in_trigger', level: 0 }
]);
eq('older firmware: levels only', IO.dioState(null, [0, 1]), [
    { port: 1, role: null, level: 0 },
    { port: 2, role: null, level: 1 }
]);
eq('nothing readable', IO.dioState(null, null), null);

console.log('\n=== what the row shows ===');
const st = IO.dioState(roles, null);
eq('now text with a role', IO.nowText(st[0]), 'now: out_programmable · HIGH');
eq('now text, levels only', IO.nowText({ port: 1, role: null, level: 0 }), 'now: LOW');
eq('not read', IO.nowText(null), '');
eq('the selector asks for another role → differs', IO.roleDiffers('out_programmable', st[1]), true);
eq('same role', IO.roleDiffers('in_trigger', st[1]), false);
eq(
    '"keep" (leave as is) asks for nothing, so it never differs',
    IO.roleDiffers('keep', st[1]),
    false
);
eq('"off" is a real role: differs from in_trigger', IO.roleDiffers('off', st[1]), true);
eq('"off" asked and off confirmed', IO.roleDiffers('off', { role: 'off', level: 0 }), false);
eq('LOW / HIGH: an output may be driven', IO.canDrive(st[0]), true);
eq('LOW / HIGH: not an input', IO.canDrive(st[1]), false);
eq('LOW / HIGH: not a connector that is off', IO.canDrive({ role: 'off', level: 0 }), false);
eq(
    'LOW / HIGH: firmware known to have no roles drives',
    IO.canDrive({ role: null, level: 0 }, true),
    true
);
eq(
    'LOW / HIGH: capabilities not read yet is not "no roles"',
    [IO.canDrive({ role: null, level: 0 }, false), IO.canDrive({ role: null, level: 0 })],
    [false, false]
);
eq('LOW / HIGH: a reported role wins over "legacy"', IO.canDrive({ role: 'off' }, true), false);
eq('LOW / HIGH: no reading, no drive', IO.canDrive(null), false);
eq(
    'the refusal names the role',
    IO.driveBlockedText({ role: 'off' }),
    'the controller reports the role off for this connector.'
);
eq(
    'no confirmed role (older firmware) → cannot differ',
    IO.roleDiffers('out_programmable', {
        role: null,
        level: 1
    }),
    false
);
eq(
    'an output lights its confirmed level',
    [IO.litLevel(st[0]), IO.litLevel({ role: 'out_programmable', level: 0 })],
    [1, 0]
);
eq('an input lights neither button', IO.litLevel(st[1]), null);
eq('older firmware: the level is all there is', IO.litLevel({ role: null, level: 1 }), 1);
eq('not read → neither', IO.litLevel(null), null);

eq(
    'a stale reading is "was", never "now"',
    IO.nowText(st[0], true),
    'was: out_programmable · HIGH'
);

// ---- createReader: the read lifecycle, against a fake session ----
function fakeSession(script) {
    // script(op, n) → reply bytes | null | throws; hooks run before the reply resolves.
    const s = { connected: true, running: false, sent: [], before: {} };
    s.send = async (bytes) => {
        const op = bytes.length > 1 && bytes[0] === bytes.length - 1 ? bytes[1] : bytes[0];
        s.sent.push(op);
        await null;
        if (s.before[op]) s.before[op]();
        return script(op, s.sent.length);
    };
    return s;
}
const ROLE_OK = reply(0xad, 0, [2, 1, 1, 0]); // port 1 out_programmable HIGH, port 2 in_trigger LOW
const AO_OK = reply(0xa1, 0, [0xc4, 0x09]); // 2500 mV
const std = (op) =>
    op === 0xad ? ROLE_OK : op === 0xa1 ? AO_OK : op === 0xab ? reply(0xab, 0, [0, 1]) : null;
const mk = (s, ext) => {
    const seen = [];
    const r = IO.createReader({
        session: s,
        Wire,
        hasExt: () => ext !== false,
        onChange: (snap) => seen.push(JSON.parse(JSON.stringify(snap))),
        now: () => 1000
    });
    return { r, seen };
};

(async () => {
    console.log('\n=== createReader: what is published, and when ===');
    {
        const s = fakeSession(std);
        const { r } = mk(s);
        const got = await r.read();
        const snap = r.snapshot();
        eq(
            'a read publishes Digital IO and Analog Out',
            [got, snap.state[0].level, snap.state[1].role, snap.aoMv, snap.at],
            [{ dio: true, ao: true }, 1, 'in_trigger', 2500, 1000]
        );
        eq('io_ext firmware is asked with 0xAD then 0xA1', s.sent, [0xad, 0xa1]);
    }
    {
        const s = fakeSession(std);
        const { r } = mk(s, false);
        await r.read();
        eq(
            'older firmware: levels only, from 0xAB',
            [s.sent, r.snapshot().state],
            [
                [0xab, 0xa1],
                [
                    { port: 1, role: null, level: 0 },
                    { port: 2, role: null, level: 1 }
                ]
            ]
        );
    }
    {
        const s = fakeSession(std);
        s.running = true;
        const { r, seen } = mk(s);
        eq('nothing is sent during a run', [await r.read(), s.sent, seen.length], [null, [], 0]);
    }
    {
        const s = fakeSession(std);
        const { r, seen } = mk(s);
        s.before[0xad] = () => (s.running = true); // a run starts while the first query is out
        eq(
            'a run that starts between the queries: nothing published, Analog Out not asked',
            [await r.read(), s.sent, seen.length, r.snapshot().state],
            [null, [0xad], 0, null]
        );
    }
    {
        const s = fakeSession(std);
        const { r } = mk(s);
        s.before[0xa1] = () => (s.running = true); // … while the second query is out
        const got = await r.read();
        eq(
            'a run that starts during the Analog Out query: that value is not published',
            [got, r.snapshot().aoMv],
            [null, null]
        );
    }
    {
        const s = fakeSession(std);
        const { r } = mk(s);
        await r.read();
        s.before[0xad] = () => r.reset(); // the link drops during a read
        const got = await r.read();
        eq(
            "a disconnect during a read: the old link's answer is dropped",
            [got, r.snapshot().state, r.snapshot().aoMv],
            [null, null, null]
        );
    }
    {
        const s = fakeSession((op) => (op === 0xad ? ROLE_OK : null)); // Analog Out never answers
        const { r } = mk(s);
        const got = await r.read();
        eq(
            'Analog Out not answering does not erase Digital IO',
            [got, r.snapshot().state[0].level, r.snapshot().aoMv],
            [{ dio: true, ao: false }, 1, null]
        );
    }
    {
        let fail = false;
        const s = fakeSession((op) => (fail && op === 0xad ? reply(0xad, 1, []) : std(op)));
        const { r } = mk(s);
        await r.read();
        fail = true;
        const got = await r.read();
        const snap = r.snapshot();
        eq(
            'a failed re-read keeps the old value but marks it stale',
            [got.dio, snap.state[0].level, snap.staleDio, snap.staleAo],
            [false, 1, true, false]
        );
    }
    {
        const s = fakeSession(std);
        const { r } = mk(s);
        const a = r.read();
        const b = r.read();
        const c = r.read();
        await Promise.all([a, b, c]);
        eq(
            'requests during a read share it and cause exactly one more',
            [a === b && b === c, s.sent],
            [true, [0xad, 0xa1, 0xad, 0xa1]]
        );
        await r.read();
        eq('afterwards a new read runs normally', s.sent.length, 6);
    }
    {
        const s = fakeSession(std);
        const { r, seen } = mk(s);
        await r.read();
        const n = seen.length;
        r.markStale('ao');
        eq(
            'another writer of Analog Out marks only that reading stale',
            [r.snapshot().staleAo, r.snapshot().staleDio, seen.length],
            [true, false, n + 1]
        );
        r.markStale();
        r.markStale();
        eq(
            'a run marks both, and repeats do not re-publish',
            [r.snapshot().staleDio, seen.length],
            [true, n + 2]
        );
        await r.read();
        eq(
            'a fresh read clears the stale marks',
            [r.snapshot().staleDio, r.snapshot().staleAo],
            [false, false]
        );
    }
    {
        const s = fakeSession(std);
        const { r, seen } = mk(s);
        r.markStale();
        eq('nothing read yet: nothing to mark stale', seen.length, 0);
    }

    {
        // The role check before LOW / HIGH: Digital IO only, never waits for Analog Out.
        const s = fakeSession(std);
        const { r } = mk(s);
        const st = await r.readDio();
        eq('readDio asks Digital IO only', s.sent, [0xad]);
        eq(
            'readDio returns the fresh roles',
            [st[0].role, st[1].role],
            ['out_programmable', 'in_trigger']
        );
        eq('readDio publishes the reading', r.snapshot().state[0].role, 'out_programmable');
        s.running = true;
        eq('readDio during a run: no answer', await r.readDio(), null);
        s.running = false;
        const s2 = fakeSession((op) => (op === 0xad ? null : std(op)));
        const r2 = mk(s2).r;
        eq('readDio with no reply: null (no drive)', await r2.readDio(), null);
    }

    console.log('\n=== rigChangeBlocked: when a session rig may be changed by hand ===');
    {
        const on = { connected: true };
        eq(
            'not connected: never blocked (Connect applies the rig)',
            IO.rigChangeBlocked({ connected: false, running: true }),
            null
        );
        eq('connected and idle: allowed', IO.rigChangeBlocked(on), null);
        const each = [
            'running',
            'soak',
            'postmortem',
            'batch',
            'calOpen',
            'sweeping',
            'replay'
        ].map((k) => typeof IO.rigChangeBlocked(Object.assign({}, on, { [k]: true })));
        eq(
            'a run, soak, controller check, panel programming, open calibration, loopback sweep and replay each block',
            each,
            Array(7).fill('string')
        );
        eq(
            'a run is named',
            IO.rigChangeBlocked({ connected: true, running: true, calOpen: true }),
            'a run owns the controller'
        );
    }

    console.log("\n=== rigForController: the rig a controller's answers point at ===");
    {
        const index = require('../configs/rigs/index.json').rigs;
        const pick = (rows, cols, features) => {
            const r = IO.rigForController(index, { rows, cols, features });
            return r ? r.name : null;
        };
        eq(
            '10-14 board (10 columns + Qwiic jack), 3 rows: the 10-of-14 ring rig',
            pick(3, 10, ['qwiic_i2c']),
            'g6_3x10of14'
        );
        eq('10-10 board (no jack), 3 rows: the full-circle rig', pick(3, 10, []), 'g6_3x10');
        eq('features unknown: the full-circle rig', pick(3, 10, null), 'g6_3x10');
        eq(
            '10-14 board with 4 rows: no ring rig for it, the full-circle rig',
            pick(4, 10, ['qwiic_i2c']),
            'g6_4x10'
        );
        eq(
            '2x10 course controller: the first 2x10 rig, as before',
            pick(2, 10, []),
            'cshl_g6_2x10_ball'
        );
        eq('12-18 board, 1 row: its ring rig', pick(1, 12, ['qwiic_i2c']), 'g6_1x12of18_bench');
        eq(
            'a partial rig is never picked for a board without that ring',
            IO.rigForController(
                [
                    { name: 'p', arena: 'G6_3x10of14' },
                    { name: 'f', arena: 'G6_3x10' }
                ],
                { rows: 3, cols: 10, features: [] }
            ).name,
            'f'
        );
        eq(
            'only a ring rig exists: it is used',
            IO.rigForController([{ name: 'p', arena: 'G6_3x10of14' }], {
                rows: 3,
                cols: 10,
                features: []
            }).name,
            'p'
        );
        eq('no rig with these rows and columns', pick(5, 10, []), null);
        eq(
            'bad input',
            [IO.rigForController(null, { rows: 3, cols: 10 }), IO.rigForController(index, {})],
            [null, null]
        );
        const html = require('fs').readFileSync(
            require('path').join(__dirname, '..', 'arena_studio.html'),
            'utf8'
        );
        eq(
            "the page asks the helper with the controller's features",
            /SI\.rigForController\(rigIndex, \{ rows, cols, features: Studio\.features \}\)/.test(
                html
            ),
            true
        );
    }

    console.log('\n=== createRigApply: one at a time, the latest rig wins ===');
    {
        const st = {
            connected: true,
            waiting: false,
            blocked: null,
            current: 'b',
            applied: [],
            skipped: []
        };
        let release = null;
        const mkApply = (hold) =>
            IO.createRigApply({
                connected: () => st.connected,
                waiting: () => st.waiting,
                blocked: () => st.blocked,
                current: () => st.current,
                apply: (name) => {
                    st.applied.push(name);
                    return hold ? new Promise((res) => (release = res)) : Promise.resolve();
                },
                skipped: (name, why) => st.skipped.push(name + ': ' + why)
            });
        let ra = mkApply(false);
        eq(
            'a request is applied',
            [await ra.request('b'), st.applied, ra.busy],
            ['done', ['b'], false]
        );
        eq('nothing waiting: kick does nothing', [await ra.kick(), st.applied.length], ['idle', 1]);

        // three picks in quick succession: the first runs, the last one waiting replaces the second
        st.applied = [];
        ra = mkApply(true);
        st.current = 'a';
        const first = ra.request('a');
        await Promise.resolve();
        eq(
            'a second pick during an apply is queued',
            [await ra.request('b'), ra.busy],
            ['queued', true]
        );
        await ra.request('c');
        st.current = 'c';
        release();
        await Promise.resolve();
        await Promise.resolve();
        release();
        await first;
        eq('the first and the LAST are applied, the one in between is not', st.applied, ['a', 'c']);
        eq('idle afterwards', ra.busy, false);

        // the connect-time setup is still running: wait, then apply at its end
        st.applied = [];
        st.waiting = true;
        ra = mkApply(false);
        st.current = 'd';
        eq(
            'during the connect-time setup the request waits',
            [await ra.request('d'), st.applied, ra.busy],
            ['waiting', [], true]
        );
        st.waiting = false;
        eq(
            'kick at the end of the setup applies it',
            [await ra.kick(), st.applied],
            ['done', ['d']]
        );

        // something took the controller between the pick and the apply
        st.applied = [];
        st.blocked = 'a run owns the controller';
        eq(
            'blocked at apply time: dropped and reported, nothing sent',
            [await ra.request('d'), st.applied, st.skipped, ra.busy],
            ['done', [], ['d: a run owns the controller'], false]
        );
        st.blocked = null;
        st.skipped = [];

        // a request for a rig that is no longer the session rig
        st.current = 'e';
        eq(
            'a request for a rig that is no longer current is dropped',
            [await ra.request('d'), st.applied],
            ['done', []]
        );

        // the link dropped while a request waited
        st.waiting = true;
        st.current = 'f';
        await ra.request('f');
        st.connected = false;
        st.waiting = false;
        eq(
            'disconnected: the waiting request is forgotten (Connect applies the rig)',
            [await ra.kick(), st.applied, ra.busy],
            ['idle', [], false]
        );
        st.connected = true;
        st.waiting = true;
        await ra.request('f');
        ra.reset();
        eq('reset forgets a waiting request', ra.busy, false);
        st.waiting = false;
        {
            let seen;
            let go;
            const told = [];
            const one = IO.createRigApply({
                connected: () => true,
                current: () => 'x',
                apply: (n, token) => new Promise((r) => (go = r)).then(() => (seen = token)),
                skipped: (n, why) => told.push(why)
            });
            const p = one.request('x');
            one.reset('Stop was pressed');
            go();
            await p;
            eq(
                'reset with a reason ends the apply that is under way, and says it',
                [seen.cancelled, seen.reason, told],
                [true, 'Stop was pressed', ['Stop was pressed']]
            );
        }

        // an apply that throws does not lock the queue
        const bad = IO.createRigApply({
            connected: () => true,
            current: () => 'x',
            apply: () => Promise.reject(new Error('boom')),
            skipped: (n, why) => st.skipped.push(n + ': ' + why)
        });
        eq(
            'an apply that fails is reported and the queue is free again',
            [await bad.request('x'), st.skipped, bad.busy],
            ['done', ['x: boom'], false]
        );
    }

    console.log('\n=== createRigApply: an apply that hangs, and a reset during an apply ===');
    {
        const skipped = [];
        let tok = null;
        let finish = null;
        const slow = IO.createRigApply({
            connected: () => true,
            current: () => 'x',
            timeoutMs: 30,
            apply: (name, token) => {
                tok = token;
                return new Promise((res) => (finish = res));
            },
            skipped: (n, why) => skipped.push(n + ': ' + why)
        });
        const p = slow.request('x');
        eq('busy while the apply runs (a run is refused in that time)', slow.busy, true);
        await new Promise((r) => setTimeout(r, 80));
        eq(
            'past the time limit the apply is told to stop, and the queue is STILL held',
            [tok.cancelled, /longer than/.test(tok.reason), slow.busy],
            [true, true, true]
        );
        finish();
        eq(
            'the queue is free only when the apply has returned, and the stop is reported',
            [await p, slow.busy, skipped.length],
            ['done', false, 1]
        );

        let release = null;
        let tok2 = null;
        const ra = IO.createRigApply({
            connected: () => true,
            current: () => 'y',
            apply: (name, token) => {
                tok2 = token;
                return new Promise((res) => (release = res));
            }
        });
        const p2 = ra.request('y');
        ra.reset();
        eq(
            'reset during an apply tells it to stop at its next step',
            [tok2.cancelled, tok2.reason, ra.busy],
            [true, 'the connection ended', true]
        );
        release();
        await p2;
        eq('and the queue is free when it returns', ra.busy, false);
    }

    console.log('\n=== the page: what waits for a rig being applied ===');
    {
        const html = require('fs').readFileSync(
            require('path').join(__dirname, '..', 'arena_studio.html'),
            'utf8'
        );
        const ap = html.slice(
            html.indexOf('async function applyRigToController('),
            html.indexOf('Studio.rigApply = ')
        );
        eq(
            'a stop part-way is reported with what was done',
            /only PARTLY applied \(' \+ why \+ '\)\. Done: '/.test(ap) &&
                (ap.match(/if \(stopped\(\)\) return;/g) || []).length >= 5,
            true
        );
        eq('the apply reads its cancel token', /token && token\.cancelled/.test(ap), true);
        eq(
            'calibration, Apply rig I/O, panel programming and soak wait for a rig being applied',
            [
                /rigApplying: !!\(Studio\.rigApply && Studio\.rigApply\.busy\)/.test(html),
                /if \(Studio\.rigApply && Studio\.rigApply\.busy\) \{ clog\('rig io: a new session rig is being applied/.test(
                    html
                ),
                /if \(Studio\.rigApply && Studio\.rigApply\.busy\) \{ ispLog\(/.test(html),
                /if \(Studio\.rigApply && Studio\.rigApply\.busy\) \{ Studio\.showBanner\('Soak:/.test(
                    html
                )
            ],
            [true, true, true, true]
        );
        const io = html.slice(
            html.indexOf('Studio.applyRigIo = async function (opts) {'),
            html.indexOf('const applyRigIoInner = Studio.applyRigIo;')
        );
        eq(
            'every rig I/O write asks first whether the request is out of date',
            /const tx = async \(bytes, what\) => \{\s*const why = stopWhy\(\);\s*if \(why\) \{ stopped = why; throw new Error\('not sent \(' \+ why \+ '\)'\); \}/.test(
                io
            ),
            true
        );
        eq(
            'the rig apply hands its stop check and its rig I/O to the routine',
            /await Studio\.applyRigIo\(\{ stop: stopWhy, io \}\)/.test(ap),
            true
        );
        eq(
            'a Digital IO 3/4 failure counts as a failure',
            /Studio\.dio34\.applyRig\(io, applied\); \} catch \(e\) \{ failed\+\+;/.test(io),
            true
        );
        eq(
            'a Qwiic scan or setup failure is reported, not called applied',
            /q\.setupErrors\)\) problems\.push\(/.test(ap),
            true
        );
        eq(
            'a loopback sweep and a rig apply exclude each other',
            [
                /sweeping: !!\(Studio\.analogSweepRunning && Studio\.analogSweepRunning\(\)\)/.test(
                    html
                ),
                /if \(Studio\.rigApply && Studio\.rigApply\.busy\) \{ clog\('loopback sweep:/.test(
                    html
                )
            ],
            [true, true]
        );
        eq(
            'panel programming re-checks right before it takes the controller',
            (
                html.match(
                    /if \(Studio\.rigApply && Studio\.rigApply\.busy\) \{ ispLog\([^\n]*\n(?:    if \(Studio\.session\.running[^\n]*\n)?    isp\.running = true;/g
                ) || []
            ).length,
            2
        );
        eq(
            'the rig file fetch has a time limit',
            /setTimeout\(\(\) => ac\.abort\(\), 10000\)/.test(html),
            true
        );
        eq(
            'a rig that follows the controller goes through the same queue',
            /if \(Studio\.rigApply\) Studio\.rigApply\.request\(hit\.name\);/.test(html),
            true
        );
        eq(
            'Qwiic setups run one after another',
            /const run = qwSetupChain\.then\(qwiicSetupInner, qwiicSetupInner\);/.test(html),
            true
        );
    }

    console.log('\n=== the page: a rig picked by hand is applied to the connected controller ===');
    {
        const html = require('fs').readFileSync(
            require('path').join(__dirname, '..', 'arena_studio.html'),
            'utf8'
        );
        const fn = html.slice(
            html.indexOf('function setSessionRig('),
            html.indexOf('// ---- a session rig changed by hand')
        );
        eq(
            'setSessionRig asks the gate before it changes anything',
            fn.indexOf('rigChangeBlockedNow()') > 0 &&
                fn.indexOf('rigChangeBlockedNow()') < fn.indexOf('Studio.currentRig = {'),
            true
        );
        eq(
            'only an explicit change on a live connection is applied',
            /const live = !!\(o\.explicit && changed && Studio\.session && Studio\.session\.connected\);/.test(
                fn
            ),
            true
        );
        eq(
            'the request goes out after the rig is set',
            fn.indexOf('Studio.rigApply.request(rigName)') > fn.indexOf('Studio.currentRig = {'),
            true
        );
        const ap = html.slice(
            html.indexOf('async function applyRigToController('),
            html.indexOf('Studio.rigApply = ')
        );
        const order = [
            'await renderRigIoMenu()',
            'await Studio.applyRigIo(',
            'Studio.readControllerFields()',
            'Studio.refreshControllerGate()',
            'Studio.qwiicSetup()'
        ].map((t) => ap.indexOf(t));
        eq(
            'apply: selectors, rig I/O, field read, run gate, Qwiic setup, in that order',
            order.every((v, i) => v > 0 && (i === 0 || v > order[i - 1])),
            true
        );
        eq('the port is not closed', /session\.(disconnect|reconnect)\(/.test(ap), false);
        eq(
            'the connect-time setup hands over at its end',
            /finally \{\s*Studio\.controllerInitBusy = false;\s*if \(Studio\.rigApply\) Studio\.rigApply\.kick\(\);/.test(
                html
            ),
            true
        );
        eq(
            'a run is refused while a rig is being applied',
            /function refuseOpenCalibration\(\) \{\s*if \(Studio\.rigApply && Studio\.rigApply\.busy\) \{/.test(
                html
            ),
            true
        );
        eq(
            'Disconnect forgets a waiting rig change',
            /Studio\.capabilities = null;\s*if \(Studio\.rigApply\) Studio\.rigApply\.reset\(\);/.test(
                html
            ),
            true
        );
    }

    console.log('\n=== Summary ===');
    console.log(total - failed + ' / ' + total + ' checks passed');
    process.exit(failed ? 1 : 0);
})();
