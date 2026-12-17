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

    console.log('\n=== Summary ===');
    console.log(total - failed + ' / ' + total + ' checks passed');
    process.exit(failed ? 1 : 0);
})();
