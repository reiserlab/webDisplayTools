#!/usr/bin/env node
/**
 * js/g6/status-row.js without a page: what the row says for each reading, above all that a
 * missing or an old reading never looks like a good one. The drawing is checked in a
 * browser (scripts/studio-smoke/g6_studio_smoke.py).
 */
'use strict';
const Wire = require('../js/g6/wire.js');
const Row = require('../js/g6/status-row.js');

let total = 0;
let failures = 0;
function check(name, got, want) {
    total++;
    const ok = JSON.stringify(got) === JSON.stringify(want);
    if (!ok) failures++;
    console.log(
        `  ${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : `: got ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`}`
    );
}

// The reply to 0x9B as the controller sends it: 24 bytes.
const CHIP = 1,
    GOOD = 2,
    FRESH = 4,
    VBUS = 8,
    CONTRACT = 16,
    PD_ON = 32;
function power(flags, state, cc, ma, mv, limit) {
    const p = new Uint8Array(24);
    p.set([1, flags, state, cc]);
    const v = new DataView(p.buffer);
    v.setUint16(8, ma, true);
    v.setUint16(10, mv, true);
    v.setUint16(12, limit, true);
    return Wire.decodePowerInput({ status: 0, ok: true, opcode: 0x9b, payload: p });
}
const contract = power(CHIP | GOOD | FRESH | VBUS | CONTRACT | PD_ON, 4, 2, 1240, 5000, 5000);

console.log('=== the power record ===');
check(
    'CC line, current and contract',
    [contract.ccLine, contract.supplyMa, contract.contractMv, contract.contractMa],
    [2, 1240, 5000, 5000]
);
check(
    'a refused read is no record',
    Wire.decodePowerInput({ status: 1, ok: false, opcode: 0x9b, payload: new Uint8Array() }),
    null
);

const NOW = 1e6;
const history = () => {
    const h = Row.createHistory({ now: () => NOW });
    h.start();
    return h;
};
const item = (p, more) =>
    Row.powerItem(
        Object.assign({ now: NOW, hasPower: true, power: p, powerAt: NOW }, more),
        history()
    );
const says = (p, more) => {
    const i = item(p, more);
    return [i.text, i.level];
};

console.log('=== the displays of the power section ===');
check('a contract', says(contract), ['USB-C 5 V 5 A', '']);
check(
    'a contract of 3 A',
    says(power(CHIP | GOOD | FRESH | VBUS | CONTRACT | PD_ON, 4, 1, 900, 5000, 3000)),
    ['USB-C 5 V 3 A', '']
);
check('no contract', says(power(CHIP | GOOD | FRESH | VBUS | PD_ON, 1, 0, 900, 0, 0)), [
    'USB-C: no contract',
    'warn'
]);
check(
    '… and what to do',
    item(power(CHIP | GOOD | FRESH | VBUS | PD_ON, 1, 0, 900, 0, 0)).hint,
    'Unplug the supply and plug it in again.'
);
check('no supply voltage', says(power(CHIP | GOOD | FRESH | PD_ON, 1, 0, 0, 0, 0)), [
    'USB-C: no supply',
    'warn'
]);
check('PD switched off', says(power(CHIP | GOOD | FRESH | VBUS, 0, 1, 900, 0, 0)), [
    'USB-C 5 V, PD off',
    ''
]);
check('the chip does not answer', says(power(GOOD | FRESH | PD_ON, 7, 0, 900, 0, 0)), [
    'USB-C: no answer',
    'warn'
]);
check(
    'a supply that is not good',
    says(power(CHIP | FRESH | VBUS | CONTRACT | PD_ON, 4, 1, 900, 5000, 5000)),
    ['USB-C 5 V 5 A', 'warn']
);
check('a board without USB-C PD has no section', item(null, { hasPower: false }), null);

console.log('=== missing and old readings ===');
check('power never read', says(null, { powerAt: 0 }), ['not read', 'old']);
check('power, old', says(contract, { powerAt: NOW - 60000 }), ['USB-C 5 V 5 A (old)', 'old']);
const fact = (i, k) => (i.card.facts.find((f) => f[0] === k) || [])[1];
check(
    '… and gives no current',
    fact(item(contract, { powerAt: NOW - 60000 }), 'current now'),
    'no fresh reading'
);
check(
    'a current that is not fresh is not shown',
    fact(item(power(CHIP | GOOD | VBUS | CONTRACT | PD_ON, 4, 1, 900, 5000, 5000)), 'current now'),
    'no fresh reading'
);
check('a fresh one is', fact(item(contract), 'current now'), '1.24 A');

const mode = {
    version: 2,
    versionKnown: true,
    mode: 0,
    custom: false,
    label: 'Standard',
    selected: 0,
    panelDisplay: 0,
    panelDisplayName: 'free-running',
    refreshHz: 400,
    allOnRange: 4,
    darkOnError: false
};
const link = {
    run: 120,
    replies: 120,
    badFrames: 0,
    unfinished: 0,
    refused: 0,
    bytesDropped: 0,
    repliesDropped: 0
};
const fw = { rows: 2, cols: 10, sha: '1ab2495abc', dirty: false, date: '', branch: '' };
const inv = (absent) => ({
    flags: 1,
    entries: Array.from({ length: 20 }, (_, i) => ({
        panel: i + 1,
        status: absent.includes(i + 1) ? 0 : 2
    }))
});
const good = {
    connected: true,
    now: NOW,
    mode,
    modeAt: NOW,
    fw,
    boardId: null,
    rows: { rows: 2, buildRows: 2, cols: 10 },
    inv: inv([]),
    invAt: NOW,
    hasPower: true,
    power: contract,
    powerAt: NOW,
    load: { busy: 312, busyMax: 400 },
    loadAt: NOW,
    link,
    linkBase: null,
    linkAt: NOW,
    linkFrom: 'connect'
};
const row = (more) => Row.items(Object.assign({}, good, more), history());
const one = (key, more) => {
    const i = row(more).find((x) => x.key === key);
    return [i.text, i.level];
};
check('not connected: nothing', Row.items({ connected: false }, history()), []);
check(
    'the order',
    row().map((i) => i.key),
    ['mode', 'board', 'panels', 'power', 'load', 'link']
);
check(
    'all good: no level but the board that names itself by its firmware',
    row()
        .filter((i) => i.level)
        .map((i) => i.key),
    []
);
check(
    'nothing read: no item looks good',
    Row.items({ connected: true, now: NOW, hasPower: true }, history())
        .filter((i) => !i.level)
        .map((i) => i.key),
    []
);
check(
    'everything old: mode, power, load, link',
    row({ modeAt: 1, powerAt: 1, loadAt: 1, linkAt: 1 })
        .filter((i) => i.level === 'old')
        .map((i) => i.key),
    ['mode', 'power', 'load', 'link']
);
check(
    'custom settings',
    one('mode', { mode: Object.assign({}, mode, { custom: true, mode: 255 }) }),
    ['custom', 'warn']
);
check(
    'a mode record this page does not know',
    one('mode', { mode: Object.assign({}, mode, { versionKnown: false }) })[1],
    'warn'
);
check('a missing panel', one('panels', { inv: inv([7]) }), ['19 of 20', 'warn']);
check(
    'panels not scanned are not "0 of 20"',
    one('panels', { inv: Object.assign(inv([7]), { flags: 0 }) }),
    ['not scanned', 'warn']
);
check('load', one('load'), ['31 %', '']);
check('a high load', one('load', { load: { busy: 950, busyMax: 950 } }), ['95 %', 'warn']);
check('an old load gives no number', one('load', { loadAt: 1 }), ['not updating', 'old']);
check('a clean link', one('link'), ['clean', '']);
const bad = row({ link: Object.assign({}, link, { badFrames: 2 }) }).find((i) => i.key === 'link');
check(
    'a link with faults says which and stays at every width',
    [/2 /.test(bad.text), bad.level, bad.stays],
    [true, 'warn', true]
);
check(
    '… also when the reading is old',
    one('link', { link: Object.assign({}, link, { badFrames: 2 }), linkAt: 1 })[1],
    'warn'
);

console.log('=== the last 10 minutes ===');
let t = 0;
const h = Row.createHistory({ now: () => t, keepMs: 1000 });
h.start();
for (const [at, v] of [
    [0, 1],
    [400, null],
    [800, 3],
    [1300, 4]
]) {
    t = at;
    h.add('load', v);
}
check(
    'older values go',
    h.values('load').map((p) => p.v),
    [null, 3, 4]
);
check('the first value is no change', h.change('mode', 'Standard'), false);
check('the same is no change', h.change('mode', 'Standard'), false);
check('another is', h.change('mode', '2P imaging'), true);
check(
    'both are listed',
    h.changes('mode').map((c) => c.text),
    ['Standard', '2P imaging']
);
h.start();
check('a new connection starts again', [h.values('load').length, h.changes('mode').length], [0, 0]);
const parts = (values) => Row.graphParts(values, 10, 100000, 100000).parts.map((p) => p.length);
check(
    'a failed read is a gap, not a zero',
    parts([
        { t: 1, v: 5 },
        { t: 2, v: null },
        { t: 3, v: 5 },
        { t: 4, v: 5 }
    ]),
    [1, 2]
);
check(
    'so is a time without reads',
    parts([
        { t: 1, v: 5 },
        { t: 40000, v: 5 }
    ]),
    [1, 1]
);
check('a value above the scale raises it', Row.graphParts([{ t: 1, v: 20 }], 10, 2, 10).top, 20);

console.log(`\n=== Summary ===\n${total - failures} / ${total} checks passed`);
process.exit(failures ? 1 : 0);
