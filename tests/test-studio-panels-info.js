#!/usr/bin/env node
/**
 * Tests for js/studio-panels-info.js — the Arena Studio Console's "Panels info" tool:
 * cell health, badges, detail text, the live snapshot state, the selection helpers
 * for panel programming, and the page wiring.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const PI = require('../js/studio-panels-info.js');
const PT = require('../js/studio-panel-temps.js');
const Wire = require('../js/arena-wire-g6.js');

let total = 0;
let failed = 0;
function ok(name, cond) {
    total++;
    if (!cond) failed++;
    console.log(`  ${cond ? 'PASS' : 'FAIL'}  ${name}`);
}
function eq(name, got, want) {
    total++;
    const pass = JSON.stringify(got) === JSON.stringify(want);
    if (!pass) failed++;
    console.log(
        `  ${pass ? 'PASS' : 'FAIL'}  ${name}: got ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`
    );
}

const lay = PT.layout({ rig: { rowCount: 2, colCount: 10, installed: null } });
const cellOf = (panel) => lay.cells.find((c) => c.panel === panel);
const goodRead = {
    ok: true,
    tempAvgC: 30.4,
    tempLastC: 30.6,
    samples: 8,
    msgCount: 1000,
    errorsShown: 0,
    queueDrops: 0,
    framesSkipped: 0,
    scanFaults: 0
};
const info = (o) => PI.cellInfo(Object.assign({ cell: cellOf(3), cols: 10 }, o));

console.log('=== gates and text ===');
ok('live needs panel_tail', PI.liveSupported(['panel_tail']) && !PI.liveSupported(['panel_diag']));
ok('reply counts need panel_reply_check', PI.replySupported(['panel_reply_check']));
ok('no feature list → no', !PI.liveSupported(null) && !PI.replySupported(undefined));
eq('temperature text, 10 columns', PI.formatTemp(31.25, 10), '31.3');
eq('temperature text, 18 columns', PI.formatTemp(31.25, 18), '31');
eq('ages', [0.34, 42, 600].map(PI.formatAge), ['0.3 s', '42 s', '10 min']);
eq('flag words', PI.flagWords(0x12), ['shows an error code', 'LED scan fault']);
eq('flag levels', [0, 0x01, 0x08, 0x02, 0x20, null].map(PI.flagLevel), [
    'ok',
    'warn',
    'warn',
    'bad',
    'bad',
    'ok'
]);

console.log('=== cell health ===');
eq('no data', [info({}).level, info({}).main], ['none', '·']);
eq(
    'a column the rig leaves empty',
    info({ cell: { panel: 3, row: 0, col: 2, skip: 'not installed' } }).level,
    'skip'
);
{
    const i = info({ reading: goodRead, readAgeS: 5 });
    eq(
        'a stopped read',
        [i.level, i.main, i.live, i.stale, i.badge],
        ['ok', '30.4', false, false, '']
    );
}
{
    const i = info({ tail: { tempC: 33.1, flags: 0, tempAgeS: 0.2 } });
    eq('a live value', [i.level, i.main, i.live], ['ok', '33.1', true]);
}
{
    const i = info({
        reading: goodRead,
        readAgeS: 60,
        tail: { tempC: 33.1, flags: 0, tempAgeS: 0.2 }
    });
    eq('the newer of the two temperatures is shown (live)', i.main, '33.1');
    const j = info({
        reading: goodRead,
        readAgeS: 2,
        tail: { tempC: 33.1, flags: 0, tempAgeS: 25.4 }
    });
    eq(
        'the newer of the two temperatures is shown (read)',
        [j.main, j.live, j.stale],
        ['30.4', false, false]
    );
}
{
    const i = info({ tail: { tempC: 33.1, flags: 0, tempAgeS: 20 } });
    eq(
        'an old live value is marked stale',
        [i.main, i.live, i.stale, i.level],
        ['33.1', false, true, 'ok']
    );
}
{
    const i = info({ reading: { ok: false, error: 'no valid reply: 00' } });
    eq('no reply to a read', [i.level, i.main], ['bad', '✕']);
    const j = info({
        reading: { ok: false, error: 'x' },
        tail: { tempC: 31, flags: 0, tempAgeS: 0.1 }
    });
    eq(
        'a panel that reports live is not marked for an old failed read',
        [j.level, j.main],
        ['ok', '31.0']
    );
}
{
    const i = info({ tail: { tempC: 31, flags: 0x02, tempAgeS: 0.1 } });
    eq('error showing, code not known yet', [i.level, i.badge], ['bad', 'ERR']);
    const j = info({
        tail: { tempC: 31, flags: 0x06, tempAgeS: 0.1 },
        tailOne: { lastErrorName: 'PE03' }
    });
    eq('error showing with its code', [j.level, j.badge], ['bad', 'PE03']);
    const k = info({ tail: { tempC: 31, flags: 0x08, tempAgeS: 0.1 } });
    eq('a dropped message is a warning', [k.level, k.reasons], ['warn', ['dropped a message']]);
    const never = info({ tail: { tempC: null, flags: null, tempAgeS: null } });
    eq('a panel that never reported', never.level, 'none');
}
{
    const i = info({ reading: Object.assign({}, goodRead, { scanFaults: 2, errorsShown: 1 }) });
    eq('counters of a read raise a warning', [i.level, i.reasons.length], ['warn', 2]);
    const j = info({ reading: goodRead, replyBad: 4 });
    eq('bad replies raise a warning', [j.level, j.reasons], ['warn', ['4 bad replies to frames']]);
    const k = info({ reading: goodRead, replyBad: 0 });
    eq('no bad reply', k.level, 'ok');
}
{
    const inv = {
        mismatched: [3],
        noIsp: [],
        refPresent: true,
        firmware: [{ hex: '0xAB', panels: [3] }]
    };
    const i = info({ reading: goodRead, inventory: inv });
    eq(
        'firmware differs from the image',
        [i.level, i.mark, i.reasons],
        ['warn', true, ['firmware differs from the image on the card']]
    );
    const j = info({ reading: goodRead, inventory: Object.assign({}, inv, { refPresent: false }) });
    eq('firmware differs from most panels', j.reasons, ['firmware differs from most panels']);
    const k = info({ cell: cellOf(4), reading: goodRead, inventory: inv });
    eq('another panel is not marked', [k.level, k.mark], ['ok', false]);
    eq('fingerprint lookup', [PI.fingerprintOf(inv, 3), PI.fingerprintOf(inv, 4)], ['0xAB', null]);
}
{
    eq(
        'programming states',
        ['pending', 'flashing', 'verified', 'mismatch', 'skipped'].map((st) => {
            const i = info({ isp: st });
            return i.badge + ':' + i.level;
        }),
        ['…:none', '⚡:none', '✓:ok', '≠:bad', '✗:bad']
    );
    const i = info({ tail: { tempC: 31, flags: 0x02, tempAgeS: 0.1 }, isp: 'verified' });
    eq('a fault outranks a good programming result', i.level, 'bad');
}

{
    const i = info({
        reading: { ok: false, error: 'x' },
        tail: { tempC: 35.7, flags: 0, tempAgeS: 25.4 }
    });
    eq(
        'a panel that does not answer shows no old temperature',
        [i.main, i.tempC, i.stale, i.level],
        ['✕', null, false, 'bad']
    );
    const old = { tempC: 31, flags: 0x02, tempAgeS: 20 };
    const j = info({
        reading: goodRead,
        readAgeS: 2,
        tail: old,
        tailOne: { lastErrorName: 'PE03' }
    });
    eq('a newer read that answered outranks old status flags', [j.level, j.badge], ['ok', '']);
    const k = info({ reading: goodRead, readAgeS: 60, tail: old });
    eq('old status flags count while nothing newer exists', k.level, 'bad');
    // The age byte at its limit means "25.4 s or more": such a value has no known age.
    const sat = { tempC: 44, flags: 0x02, tempAgeS: 25.4 };
    const m = info({ reading: goodRead, readAgeS: 60, tail: sat });
    eq(
        'a live value of unknown age never replaces a stopped read (temperature and flags)',
        [m.tempC, m.level, m.live],
        [goodRead.tempAvgC, 'ok', false]
    );
    const n = info({ tail: sat });
    eq('with no read at all it is shown, as old', [n.tempC, n.stale, n.level], [44, true, 'bad']);
    const d = PI.detailLines({
        cell: cellOf(3),
        cols: 10,
        reading: goodRead,
        readAgeS: 2,
        tail: old
    }).join('\n');
    ok(
        'the detail still shows the old status, as old',
        d.includes('Status when it last reported: shows an error code')
    );
}

console.log('=== detail text ===');
{
    const lines = PI.detailLines({
        cell: cellOf(3),
        cols: 10,
        tail: { tempC: 31.2, flags: 0x02, tempAgeS: 0.3 },
        tailOne: {
            lastErrorName: 'PE03',
            errorAgeMs: 4000,
            errorEvents: 2,
            accepted: 900,
            rejected: 1,
            stale: 1,
            unknown: 0,
            match: 5000
        },
        replyOne: { match: 5000, empty: 2, none: 0, mismatch: 1, lastClassName: 'empty' },
        inventory: {
            mismatched: [],
            noIsp: [],
            refPresent: true,
            firmware: [{ hex: '0xAB', panels: [3] }]
        }
    });
    const text = lines.join('\n');
    ok('names the panel and its place', lines[0] === 'Panel 3 · row 1, column 3');
    ok('temperature with its age', text.includes('31.2 °C (reported 0.3 s ago)'));
    ok('status in words', text.includes('Status: shows an error code'));
    ok('error code and count', text.includes('Last error code PE03, 4.0 s ago · 2 error events'));
    ok('reply counts', text.includes('5000 good, 2 empty, 0 none, 1 wrong (last bad: empty)'));
    ok('firmware line', text.includes('Firmware 0xAB (matches the image on the card)'));
    ok('the fault is named', text.includes('Fault: shows an error code'));
    const old = PI.detailLines({
        cell: cellOf(3),
        cols: 10,
        tail: { tempC: 31, flags: 0, tempAgeS: 0.2 },
        tailOne: {
            lastErrorName: null,
            accepted: 0,
            rejected: 0,
            stale: 0,
            unknown: 0,
            match: 5000,
            errorEvents: 0
        }
    }).join('\n');
    ok('a panel without status messages is called out', old.includes('probably older'));
    eq(
        'an empty position',
        PI.detailLines({ cell: { panel: 9, row: 0, col: 8, skip: 'no panel' }, cols: 10 })[1],
        'The panel inventory found no panel here.'
    );
    ok(
        'a failed read says why',
        PI.detailLines({
            cell: cellOf(3),
            cols: 10,
            reading: { ok: false, error: 'no valid reply: 00' }
        })
            .join(' ')
            .includes('no valid reply: 00')
    );
}

console.log('=== summary ===');
{
    const items = [
        { cell: cellOf(1), info: info({ cell: cellOf(1), reading: goodRead }) },
        {
            cell: cellOf(2),
            info: info({ cell: cellOf(2), tail: { tempC: 36.8, flags: 0x08, tempAgeS: 0.1 } })
        },
        { cell: cellOf(3), info: info({ reading: { ok: false, error: 'x' } }) },
        { cell: cellOf(4), info: info({ cell: cellOf(4) }) },
        {
            cell: { panel: 5, skip: 'no panel' },
            info: info({ cell: { panel: 5, skip: 'no panel' } })
        }
    ];
    const s = PI.summarize(items);
    eq('counts', [s.panels, s.ok, s.warn, s.bad, s.none, s.live], [4, 1, 1, 1, 1, 1]);
    eq('temperature range', [s.min, s.max, s.maxPanel], [30.4, 36.8, 2]);
    eq(
        'one line',
        PI.describe(s),
        '4 panels · 1 ok · 1 to look at · 1 fault · 1 no values · 30.4 to 36.8 °C (panel 2 warmest)'
    );
    eq('rail text prefers faults', PI.railText(s), '1 fault');
    eq('rail text without trouble', PI.railText(PI.summarize(items.slice(0, 1))), '30–30 °C');
    eq('nothing yet', PI.describe(PI.summarize([items[3]])), '1 panels · no values yet');
    eq('empty', [PI.describe(PI.summarize([])), PI.railText(null)], ['', '–']);
}

console.log('=== status line ===');
{
    const now = 100000;
    ok('old firmware', PI.statusLine({ supported: false }).includes('only on a Read'));
    ok(
        'old firmware after a read',
        PI.statusLine({ supported: false, readAt: now - 5000, now }).includes(
            'Last read with the display stopped 5.0 s ago.'
        )
    );
    ok(
        'waiting',
        PI.statusLine({ supported: true, table: null }) === 'Waiting for the controller.'
    );
    ok(
        'reply check off',
        PI.statusLine({ supported: true, table: { checkOn: false } }).includes('reply check is off')
    );
    ok(
        'live',
        PI.statusLine({ supported: true, table: { checkOn: true }, liveCount: 20 }).startsWith(
            'Live: 20 panels'
        )
    );
    ok(
        'not live',
        PI.statusLine({ supported: true, table: { checkOn: true }, liveCount: 0 }).startsWith(
            'Not live'
        )
    );
}

console.log('=== live state ===');
{
    const live = PI.createLive();
    eq(
        'empty',
        [live.table, live.replyBad(), live.row(1), live.needOne(), live.liveCount()],
        [null, null, null, null, 0]
    );
    const table = (flags2) => ({
        checkOn: true,
        rows: [
            { panel: 1, tempC: 30, flags: 0, tempAgeS: 0.1 },
            { panel: 2, tempC: 31, flags: flags2, tempAgeS: 0.2 },
            { panel: 3, tempC: null, flags: null, tempAgeS: null },
            { panel: 4, tempC: 29, flags: 0, tempAgeS: 12 }
        ]
    });
    live.acceptTable(table(0x02), 5);
    eq('rows by panel', [live.row(2).tempC, live.row(9), live.at], [31, null, 5]);
    eq('live panels', [live.liveCount(), live.liveCount([1, 4])], [2, 1]);
    eq('a panel that shows an error needs its record', live.needOne(), 2);
    eq('…unless it is not in the grid', live.needOne([1, 3]), null);
    live.acceptOne({ panel: 2, lastErrorName: 'PE05', flags: 0x02 });
    eq('fetched once', [live.needOne(), live.one(2).lastErrorName], [null, 'PE05']);
    live.acceptTable(table(0x02), 6);
    eq('kept while the flags stay', live.one(2).lastErrorName, 'PE05');
    live.acceptTable(table(0x00), 7);
    eq('dropped when the flags change', live.one(2), null);
    live.acceptReply({ badPerPanel: [5, 0, 0, 0] });
    eq('the first summary is the baseline', live.replyBad(), [0, 0, 0, 0]);
    live.acceptReply({ badPerPanel: [7, 1, 0, 0] });
    eq('differences', live.replyBad(), [2, 1, 0, 0]);
    live.acceptReply({ badPerPanel: [1, 1, 0, 0] });
    eq('a cleared counter counts from zero', live.replyBad(), [1, 1, 0, 0]);
    live.rebase();
    eq('count from now', live.replyBad(), [0, 0, 0, 0]);
    live.clear();
    eq('cleared', [live.table, live.replyBad(), live.one(2)], [null, null, null]);
    eq('replyDelta without data', PI.replyDelta([1], null), null);
}

console.log('=== live values: aging and the plan of a pass ===');
{
    const live = PI.createLive();
    const rows = [1, 2, 3].map((panel) => ({ panel, tempC: 30, flags: 0, tempAgeS: 0.5 }));
    rows[2].tempAgeS = 25.4;
    live.acceptTable({ rows, checkOn: true }, 1000);
    eq('fresh table: two panels live', live.liveCount(null, 1000), 2);
    eq('row age without a clock is the controller age', live.row(1).tempAgeS, 0.5);
    eq('row age grows with the time since the table arrived', live.row(1, 5000).tempAgeS, 4.5);
    eq('a table that stopped arriving has no live panel', live.liveCount(null, 6000), 0);
    eq(
        'an age at the limit is marked unknown; an age that only grew past it is not',
        [
            live.row(3, 1000).tempAgeUnknown,
            live.row(1, 40000).tempAgeUnknown,
            live.row(1, 40000).tempAgeS
        ],
        [true, false, 39.5]
    );
    // Through the page path (the aged row), not a hand-made one.
    const satCell = info({ tail: live.row(3, 1000) });
    eq(
        'a panel whose age is unknown still shows its last temperature, as old',
        [satCell.tempC, satCell.stale, satCell.live],
        [30, true, false]
    );
    const faultRows = [1, 2, 3].map((panel) => ({ panel, tempC: 44, flags: 0x02, tempAgeS: 0.5 }));
    const live2 = PI.createLive();
    live2.acceptTable({ rows: faultRows, checkOn: true }, 1000);
    const later = info({ reading: goodRead, readAgeS: 60, tail: live2.row(3, 27000) });
    eq(
        'a fault seen 26 s ago still outranks a read made 60 s ago (the age is known)',
        [later.tempC, later.level],
        [44, 'bad']
    );
    const aged = info({ tail: live.row(1, 6000) });
    eq('the cell of a stalled table is not live', [aged.live, aged.stale], [false, true]);

    const plan = (o) =>
        PI.livePlan(Object.assign({ running: false, closedLoop: false, now: 100000 }, o));
    eq('idle: read with the one-panel extras', [plan({}).read, plan({}).extras], [true, true]);
    eq(
        'closed loop: nothing is sent',
        [plan({ closedLoop: true }).read, plan({ closedLoop: true, running: true }).read],
        [false, false]
    );
    eq(
        'run: one pass every 5 s, no extras, short timeout',
        [
            plan({ running: true, lastAt: 100000 - 1000 }).read,
            plan({ running: true, lastAt: 100000 - PI.LIVE_RUN_INTERVAL_MS }).read,
            plan({ running: true }).read,
            plan({ running: true }).extras,
            plan({ running: true }).timeoutMs < plan({}).timeoutMs
        ],
        [false, true, true, false, true]
    );
    ok(
        'status line names a failing live read instead of "Live"',
        /^Not updating: the controller did not answer/.test(
            PI.statusLine({
                supported: true,
                table: { checkOn: true },
                liveCount: 3,
                problem: 'the controller did not answer the live read (timeout)'
            })
        )
    );
    ok(
        'status line names a pause',
        PI.statusLine({
            supported: true,
            table: { checkOn: true },
            liveCount: 3,
            paused: 'the closed loop is on'
        }) === 'Live values paused: the closed loop is on.'
    );
    eq(
        'a reply counter at its limit is shown, not zero',
        PI.replyDelta([65535, 10], [65535, 12]),
        [65535, 2]
    );
}

console.log('=== selection for programming ===');
{
    const partial = PT.layout({
        rig: { rowCount: 2, colCount: 10, installed: [0, 1, 2, 3, 4, 5, 6, 8, 9] },
        inventory: { presenceValid: true, missing: [20] }
    });
    eq('positions that can be selected', PI.selectable(partial).length, 17);
    const inv = { presenceValid: true, present: [1, 2, 3, 8, 18, 19], mismatched: [2, 8, 19] };
    eq('differ: only positions of the grid', PI.selectDiffer(partial, inv), [2, 19]);
    eq('present: only positions of the grid', PI.selectPresent(partial, inv), [1, 2, 3, 19]);
    eq('no inventory → nothing is selected', PI.selectPresent(partial, null), []);
    eq(
        'a scan that has not finished → nothing is selected',
        PI.selectPresent(partial, { presenceValid: false, present: [1, 2] }),
        []
    );
    {
        // 3 rows of 10 on the controller, panels fitted in positions 1 to 20 only
        const lay3 = PT.layout({
            rig: { rowCount: 3, colCount: 10, installed: null },
            activeRows: { rows: 3, cols: 10 },
            inventory: null
        });
        const present = Array.from({ length: 20 }, (_, i) => i + 1);
        const pick = PI.selectPresent(lay3, { presenceValid: true, present, missing: [] });
        eq('an empty row is never selected', [pick.length, Math.max(...pick)], [20, 20]);
    }
    eq(
        'why "All present" has nothing to go on',
        [
            PI.presentProblem(null, false),
            PI.presentProblem(null, true),
            PI.presentProblem({ presenceValid: false, present: [] }, true),
            PI.presentProblem({ presenceValid: true, present: [] }, true),
            PI.presentProblem({ presenceValid: true, present: [1] }, true)
        ],
        [
            'this controller firmware has no panel inventory',
            'no panel inventory has been read on this connection yet',
            'the panel scan has not finished',
            'the panel scan found no panel',
            ''
        ]
    );
    eq('no inventory → nothing differs', PI.selectDiffer(partial, null), []);

    // ── a pass over some panels folded into the result for the whole arena ──
    const fleet20 = Array.from({ length: 20 }, (_, i) => i + 1);
    const part = PI.mergeVerify(null, {
        at: 't1',
        footer: 'v1',
        image: 'v1|1|9',
        fleet: fleet20,
        ok: [1, 2, 3],
        bad: []
    });
    eq(
        'three good panels are not a pass for twenty',
        [part.ok, part.verified, part.total, part.mismatched, part.unchecked.length],
        [null, 3, 20, [], 17]
    );
    const partBad = PI.mergeVerify(part, {
        at: 't2',
        footer: 'v1',
        image: 'v1|1|9',
        fleet: fleet20,
        ok: [4],
        bad: [5]
    });
    eq(
        'a mismatch in a subset fails the arena and is named',
        [partBad.ok, partBad.verified, partBad.mismatched, partBad.unchecked.length],
        [false, 4, [5], 15]
    );
    const full = {
        at: 't0',
        footer: 'v1',
        image: 'v1|1|9',
        ok: false,
        verified: 18,
        total: 20,
        mismatched: [7, 12]
    };
    const fixed = PI.mergeVerify(full, {
        at: 't3',
        footer: 'v1',
        image: 'v1|1|9',
        fleet: fleet20,
        ok: [7, 12],
        bad: []
    });
    eq(
        'repairing the failed panels of a whole-arena check gives a pass',
        [fixed.ok, fixed.verified, fixed.mismatched, fixed.unchecked],
        [true, 20, [], []]
    );
    const one = PI.mergeVerify(full, {
        at: 't3',
        footer: 'v1',
        image: 'v1|1|9',
        fleet: fleet20,
        ok: [7],
        bad: []
    });
    eq('the panel not repaired stays failed', [one.ok, one.mismatched], [false, [12]]);
    const reflashed = PI.mergeVerify(fixed, {
        at: 't4',
        footer: 'v1',
        image: 'v1|1|9',
        fleet: fleet20,
        ok: [],
        bad: [],
        unknown: [9]
    });
    eq(
        'a panel programmed without a check is no longer known good',
        [reflashed.ok, reflashed.verified, reflashed.unchecked],
        [null, 19, [9]]
    );
    const newImage = PI.mergeVerify(fixed, {
        at: 't5',
        footer: 'v2',
        image: 'v2|2|9',
        fleet: fleet20,
        ok: [1],
        bad: []
    });
    eq(
        'a result for another image does not count',
        [newImage.ok, newImage.verified, newImage.footer],
        [null, 1, 'v2']
    );
    const all = PI.mergeVerify(null, {
        at: 't6',
        footer: 'v1',
        image: 'v1|1|9',
        fleet: fleet20,
        ok: fleet20,
        bad: []
    });
    eq(
        'every panel checked and good → pass',
        [all.ok, all.verified, all.unchecked],
        [true, 20, []]
    );
    eq(
        'panels outside the arena are ignored',
        PI.mergeVerify(null, {
            at: 't',
            footer: 'v1',
            image: 'v1|1|9',
            fleet: [1, 2],
            ok: [1, 2, 30],
            bad: [40]
        }).ok,
        true
    );
    const sameVersion = PI.mergeVerify(fixed, {
        at: 't7',
        footer: 'v1',
        image: 'v1|777|9',
        fleet: fleet20,
        ok: [1],
        bad: []
    });
    eq(
        'another build with the same version does not count',
        [sameVersion.ok, sameVersion.verified],
        [null, 1]
    );
    const otherCtl = PI.mergeVerify(part, {
        at: 't8',
        footer: 'v1',
        image: 'v1|1|9',
        controller: 'aa:bb',
        fleet: fleet20,
        ok: fleet20.slice(3),
        bad: []
    });
    eq(
        'a result from another controller does not count',
        [otherCtl.ok, otherCtl.verified],
        [null, 17]
    );
    const blind = PI.mergeVerify(full, {
        at: 't9',
        footer: null,
        image: null,
        fleet: fleet20,
        ok: [7, 1],
        bad: [3]
    });
    eq(
        'without the image identity a known failure stays and nothing becomes good',
        [blind.ok, blind.mismatched, blind.verified, blind.image],
        [false, [3, 7, 12], 17, 'v1|1|9']
    );
    eq(
        'a pass that touched no panel changes nothing',
        PI.mergeVerify(full, {
            at: 't',
            footer: null,
            image: null,
            fleet: fleet20,
            ok: [],
            bad: []
        }) === full,
        true
    );
    const twoBlind = PI.mergeVerify(
        PI.mergeVerify(null, {
            at: 't',
            image: null,
            fleet: fleet20,
            ok: fleet20.slice(0, 10),
            bad: []
        }),
        { at: 't', image: null, fleet: fleet20, ok: fleet20.slice(10), bad: [] }
    );
    eq('two passes against an image nobody could read never add up to a pass', twoBlind.ok, null);
    const studioSrc = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    eq(
        'the page folds both set passes into the arena result and takes the lock before the first await',
        [
            (studioSrc.match(/Studio\.publishSetVerify\(/g) || []).length,
            /Studio\.panelVerify = \{/.test(studioSrc),
            /isp\.starting = true;\s+try \{ return await verifyPanelsLocked\(clog\); \} finally \{ isp\.starting = false; \}/.test(
                studioSrc
            ),
            studioSrc.includes('Studio.panelVerify = null; // … nor its panel firmware check'),
            /encodeSetFirmwareFile\(data\)[^\n]*\n[^\n]*\n\s+Studio\.panelVerify = null;/.test(
                studioSrc
            ),
            (studioSrc.match(/Studio\.publishPanelResult\(/g) || []).length,
            /isp\.starting = true;\s+try \{ return await ispBatchRunLocked\(opts\); \} finally \{ isp\.starting = false; \}/.test(
                studioSrc
            ),
            studioSrc.includes('Studio.ispBatchRunning = () => !!(isp.running || isp.starting);'),
            /function refuseOpenCalibration\(\) \{[\s\S]{0,500}Studio\.ispBatchRunning\(\)/.test(
                studioSrc
            )
        ],
        [3, false, true, true, true, 2, true, true, true]
    );
    eq('range text', PI.rangeText([5, 1, 2, 3, 7, 8, 3]), '1-3,5,7-8');
    eq(
        'selection text',
        [PI.selectionText([]), PI.selectionText([4]), PI.selectionText([1, 2, 7])],
        ['No panel selected', '1 panel selected: 4', '3 panels selected: 1-2,7']
    );
    eq(
        'states by panel',
        PI.ispByPanel([
            { panel: 2, state: 'flashing' },
            { panel: 3, state: 'pending' }
        ]),
        { 2: 'flashing', 3: 'pending' }
    );
    eq('no states', PI.ispByPanel(null), {});
}

console.log('=== page wiring ===');
{
    const studio = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    ok(
        'the module is loaded as a classic script',
        studio.includes('<script src="js/studio-panels-info.js"></script>')
    );
    ok(
        'the tool is called Panels info',
        studio.includes('>Panels info<span class="sub" id="cPtSum">') &&
            !studio.includes('>Panel temps<')
    );
    const gate = studio.slice(
        studio.indexOf('function piLiveGate()'),
        studio.indexOf('const piAsk')
    );
    ok(
        'the live read is gated on the features, the open tool, a post-mortem, a replay, a batch and a read',
        [
            'PI.liveSupported(Studio.features)',
            'PI.replySupported(Studio.features)',
            "classList.contains('open')",
            "Studio.mode !== 'console'",
            'Studio._activePostmortem',
            'session.outputInhibited',
            'Studio.ispBatchRunning',
            'pt.busy'
        ].every((s) => gate.includes(s))
    );
    ok(
        'live reads are quiet and on the background lane',
        studio.includes(
            'const piAsk = (bytes, cmd) => session.send(bytes, { timeoutMs: piTimeoutMs, expectedCmd: cmd, silent: true, background: true });'
        )
    );
    const liveGate = studio.slice(
        studio.indexOf('function piLiveGate()'),
        studio.indexOf('let piTimeoutMs')
    );
    ok(
        'the live read yields to the closed loop',
        liveGate.includes("if (br && br.apply) return 'the closed loop is on';")
    );
    ok(
        'a pass follows the tested plan (run: slow, no extras, short timeout)',
        studio.includes(
            'const plan = PI.livePlan({ running: !!session.running, closedLoop: !!(br && br.apply), lastAt: pi.liveAt, now: Date.now() });'
        ) &&
            studio.includes('if (!plan.read) return AI.POLL_SKIPPED;') &&
            studio.includes('piTimeoutMs = plan.timeoutMs;') &&
            studio.includes('const need = plan.extras ? piLive.needOne() : null;')
    );
    ok(
        'the poller state reaches the status line, and a parked poller starts again by itself',
        studio.includes('onState: piLiveState') &&
            studio.includes("paused: pi.livePaused || '', problem: pi.liveProblem || ''") &&
            studio.includes('piPoller.resume(); }, PI.LIVE_RETRY_MS);')
    );
    ok(
        'cells and the live count are aged by the time since the table arrived',
        studio.includes('piLive.row(cell.panel, Date.now())') &&
            studio.includes('piLive.liveCount(asked, Date.now())')
    );
    const read = studio.slice(
        studio.indexOf('async function piLiveRead()'),
        studio.indexOf('const piPoller')
    );
    ok(
        'each command is sent only with its feature',
        read.indexOf('PI.liveSupported(Studio.features)') < read.indexOf('encodeGetPanelTail()') &&
            read.indexOf('PI.replySupported(Studio.features)') <
                read.indexOf('encodeGetPanelReplyStats()')
    );
    ok(
        'a reply from another connection is dropped',
        (read.match(/gen !== pt\.gen/g) || []).length >= 2
    );
    ok(
        'one poller, once a second',
        studio.includes('if (piPoller) piPoller.start(1000);') &&
            studio.includes('read: piLiveRead,')
    );
    ok(
        'programming is refused in safe mode',
        /'cispbatch', 'cfwpick', 'cfwflash', 'cpiprogram',/.test(studio) &&
            studio.includes("$('cPiProg').disabled = !Studio.advanced;")
    );
    const prog = studio.slice(
        studio.indexOf('async function piProgram('),
        studio.indexOf('// One pass over the arena.')
    );
    ok(
        'programming needs the switch, advanced mode and a selection',
        prog.includes('if (!pi.prog || !Studio.advanced) return;') &&
            prog.includes('if (!panels.length)') &&
            prog.includes('ispBusy()')
    );
    ok(
        'the panels are scanned again after programming',
        prog.includes('if (res && !verifyOnly) await piRescan();')
    );
    ok(
        'program and verify go through the run guard',
        studio.includes('cpiprogram: () => guardDestructive(() => piProgram(false)),') &&
            studio.includes('cpiverify: () => guardDestructive(() => piProgram(true)),')
    );
    ok(
        'the batch programmer takes a set of panels',
        studio.includes(
            "const panels = opts && Array.isArray(opts.panels) ? opts.panels.slice() : parsePanelRange($('cIspRange').value);"
        )
    );
    ok(
        'the set is checked against the active rows in both passes',
        (studio.match(/Studio\.ispBatchCheck \? Studio\.ispBatchCheck\(panels\) : null/g) || [])
            .length === 2
    );
    ok(
        'verify stops the display first',
        studio
            .slice(
                studio.indexOf('Studio.ispVerifySet = async function'),
                studio.indexOf('Studio.ispBatchStop = function')
            )
            .includes('await Studio.quiesceDisplay(); // 0xC9 needs the display stopped')
    );
    ok(
        'the grid shows the programming states',
        studio.includes('isp.states = states;') &&
            studio.includes('Studio.ispStates = () => isp.states || null;')
    );
    ok(
        'a disconnect clears the live values and the selection',
        studio.includes('if (piLive) piLive.clear();') && studio.includes('pi.picked = [];')
    );
    ok(
        'raw bytes mark the I/O readings stale',
        studio.includes(
            'if (Studio.ioTool) Studio.ioTool.markStale(); // raw bytes may change an output'
        )
    );
    ok(
        'a stale I/O reading shows its time',
        studio.includes(
            "const ioWhen = (snap, stale) => (stale && snap.at ? ' (' + new Date(snap.at).toLocaleTimeString() + ')' : '');"
        )
    );
    for (const id of [
        'cPiColor',
        'cPiCount',
        'cPiLive',
        'cPiProg',
        'cPiProgBtn',
        'cPiVerifyBtn',
        'cPiStopBtn'
    ]) {
        ok('help text for #' + id, studio.includes("'#" + id + "':"));
        ok(
            'tooltip on #' + id,
            new RegExp('id="' + id + '"[^>]*title="').test(studio) ||
                new RegExp('title="[^"]*"[^>]*id="' + id + '"').test(studio) ||
                id === 'cPiProg'
        );
    }
    const keys = Object.keys(Wire);
    for (const fn of [
        'encodeGetPanelTail',
        'decodePanelTailTable',
        'decodePanelTailOne',
        'encodeGetPanelReplyStats',
        'decodePanelReplySummary',
        'decodePanelReplyOne'
    ])
        ok('wire export ' + fn, keys.includes(fn));
}

{
    const html = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    eq(
        'Program mode shows the numbers, not the temperatures',
        [
            /grid\.classList\.toggle\('prog', !!pi\.prog\)/.test(html),
            /\.pt-grid\.prog \.pt-v\{display:none\}/.test(html),
            /el\.style\.background = !pi\.prog && byTemp/.test(html)
        ],
        [true, true, true]
    );
    eq(
        '"All present" says why when there is no usable scan',
        /const why = PI\.presentProblem\(Studio\.panels, \(Studio\.features \|\| \[\]\)\.includes\('panel_inventory'\)\);/.test(
            html
        ),
        true
    );
    eq(
        'a layout cached by a Read is dropped when the controller shape changed',
        /function ptLay\(\) \{[\s\S]{0,260}pt\.layout\.rows !== now\.rows[\s\S]{0,80}pt\.layout = null;/.test(
            html
        ) && !/pt\.layout \|\| ptLayout\(\)/.test(html),
        true
    );
}

console.log(`\n=== Summary ===\n${total - failed} / ${total} checks passed`);
process.exit(failed > 0 ? 1 : 0);
