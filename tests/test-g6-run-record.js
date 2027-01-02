#!/usr/bin/env node
/**
 * js/g6/run-record.js: the checks before a run and the controller part of the run log
 * (plan, section 3). Without a page; the page itself is checked in a browser
 * (scripts/studio-smoke/g6_studio_smoke.py).
 */
'use strict';
const path = require('path');
const { pathToFileURL } = require('url');
const Checks = require('../js/g6/checks.js');
const RR = require('../js/g6/run-record.js');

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
const has = (name, list, re) => check(name, list.filter((t) => re.test(t)).length, 1);

const yaml = (controller, trial) => `version: 3
experiment_info:
  name: "record"
  date_created: "2027-01-01"
  author: "test"
  pattern_library: "./patterns"
rig: "./configs/rigs/g6_2x10.yaml"
${controller}variables:
  dur: &dur 1
conditions:
  - name: "one"
    commands:
      - type: "controller"
        command_name: "trialParams"
        pattern: "grating.pat"
        pattern_ID: 1
        duration: *dur
        mode: 2
        frame_index: 1
        frame_rate: 10
        gain: 0
${trial || ''}      - type: "wait"
        duration: 1
experiment:
  - one
`;

(async () => {
    const { parseV3Protocol } = await import(
        pathToFileURL(path.join(__dirname, '..', 'js', 'protocol-yaml-v3.js')).href
    );
    const exp = (c, t) => parseV3Protocol(yaml(c, t));
    const card = Checks.patternLookup(['grating.pat']);
    const roles = [{ role: 2 }, { role: 2 }];
    const plan = (o) =>
        RR.runPlan(
            Object.assign(
                {
                    exp: exp(''),
                    lookup: card,
                    connected: true,
                    listed: true,
                    opMode: { custom: false },
                    roles,
                    recorded: true
                },
                o
            )
        );

    console.log('=== the mode of a protocol ===');
    const m = (c, o) => {
        const r = RR.protocolMode(exp(c), o);
        return [r.mode, r.key, r.named, r.blockers.length];
    };
    check('none named: Standard', m(''), [0, 'standard', false, 0]);
    check('standard', m('controller:\n  mode: standard\n'), [0, 'standard', true, 0]);
    check('2p_imaging', m('controller:\n  mode: 2p_imaging\n'), [1, '2p_imaging', true, 0]);
    check('an unknown mode is refused', m('controller:\n  mode: dim\n'), [null, null, true, 1]);
    for (const c of ['controller: 2p_imaging\n', 'controller: [standard]\n'])
        check('no block: refused, ' + c.trim(), m(c), [null, null, false, 1]);
    for (const c of ['[2p_imaging]', '1', 'true', 'null'])
        check('a mode that is no name: refused, ' + c, m('controller:\n  mode: ' + c + '\n')[3], 1);
    check('an empty block is none', m('controller:\n'), [0, 'standard', false, 0]);
    has(
        'the list of rigs was not read, and no mode, is refused',
        RR.protocolMode(exp(''), { rigUnread: RR.NO_RIG_LIST }).blockers,
        /^The list of rigs was not read/
    );
    for (const k of Object.keys(RR.RETIRED_CONTROLLER_KEYS))
        check('the retired key ' + k + ' is refused', m('controller:\n  ' + k + ': 1\n')[3], 1);
    check('a 2P rig and no mode is refused', m('', { rig2p: 'Rig 2P' })[3], 1);
    check('a rig file that was not read, and no mode, is refused', m('', { rigUnread: 'R' })[3], 1);
    check('… not with a mode', m('controller:\n  mode: 2p_imaging\n', { rigUnread: 'R' })[3], 0);
    check(
        'a 2P rig and standard by name is not',
        m('controller:\n  mode: standard\n', { rig2p: 'Rig 2P' })[3],
        0
    );

    console.log('=== before a run ===');
    let p = plan({});
    check('a protocol that can run', [p.blockers, p.setsMode, p.stepList.length], [[], true, 1]);
    p = plan({ opMode: { custom: true } });
    has('custom settings refuse a recorded run', p.blockers, /custom settings/);
    check('… which sets no mode', p.setsMode, false);
    p = plan({ opMode: { custom: true }, recorded: false });
    check('a test runs in custom settings', p.blockers, []);
    has('… with a warning', p.warnings, /custom settings/);
    p = plan({ lookup: Checks.patternLookup(['other.pat']) });
    has('the name is not on the card, the number is: a warning', p.warnings, /grating/);
    p = plan({ lookup: Checks.patternLookup([]) });
    check('a pattern that is not on the card refuses', p.blockers.length > 0, true);
    p = plan({ lookup: null, connected: false });
    check('… not while nothing is connected', p.blockers, []);
    p = plan({ lookup: null, listed: false });
    check('a card that was not listed: a warning for the buttons', p.blockers, []);
    has('… which says so', p.warnings, /was not listed/);
    p = plan({ lookup: null, listed: false, start: true });
    has('… and a refusal when a run starts', p.blockers, /was not listed/);
    p = plan({ lookup: Checks.patternLookup([null]), unnamed: 1 });
    has('a file without a name is not taken by its number', p.blockers, /did not give the name/);
    p = plan({ only: 'one' });
    check(
        'one condition',
        p.stepList.map((s) => [s.kind, s.conditionName]),
        [['ref', 'one']]
    );
    p = plan({ exp: exp('', '        duty: 50\n') });
    check('a duty is refused', p.blockers.length > 0, true);

    const channel = (c) => ({
        runtimeBindings: [
            { variable: 'port', condition_name: c, command_index: 0, parameter_path: ['channel'] }
        ]
    });
    has(
        'a runtime variable on a Digital IO',
        plan(channel('one')).blockers,
        /runtime variable port/
    );
    check('… in a condition that does not run', plan(channel('other')).blockers, []);

    console.log('=== one missing name, two numbers ===');
    {
        const two =
            yaml('', '').replace('experiment:\n  - one\n', '') +
            yaml('', '')
                .split('conditions:\n')[1]
                .replace('"one"', '"two"')
                .replace('pattern_ID: 1', 'pattern_ID: 2')
                .replace('  - one\n', '  - one\n  - two\n');
        const t = plan({
            exp: parseV3Protocol(two),
            lookup: Checks.patternLookup(['a.pat', 'b.pat'])
        });
        check('both files are in the plan', t.patterns.map((x) => x.index).sort(), [1, 2]);
        const f = (oldFile) => ({ rows: 2, cols: 10, oldFile });
        const r = RR.patternRows(
            t,
            new Map([
                [1, f(true)],
                [2, f(false)]
            ]),
            { rows: 2, cols: 10 }
        );
        has('and the old one of them is refused', r.blockers, /Condition one: .* is an old file/);
    }

    console.log('=== ranges and patterns ===');
    const ranges = (t) =>
        RR.trialRanges(plan({ exp: exp('', t) })).map((r) => [
            r.condition,
            r.pattern_id,
            r.range,
            r.range_byte
        ]);
    check('no range: the one of the pattern, byte 0', ranges(''), [['one', 1, null, 0]]);
    check('range 0 is byte 1', ranges('        range: 0\n'), [['one', 1, 0, 1]]);
    check('range 6 is byte 7', ranges('        range: 6\n'), [['one', 1, 6, 7]]);
    const geom = { rows: 2, cols: 10, buildRows: 2 };
    const rows = (info, t) => RR.patternRows(plan({ exp: exp('', t) }), new Map([[1, info]]), geom);
    const info = (r, c, old) => ({ rows: r, cols: c, oldFile: !!old });
    check('a pattern that fits', rows(info(2, 10)), {
        patterns: [
            {
                name: 'grating',
                index: 1,
                file_rows: 2,
                file_cols: 10,
                driven_rows: 2,
                driven_cols: 10,
                old_file: false
            }
        ],
        blockers: [],
        warnings: []
    });
    check(
        'more rows than driven: a warning',
        [rows(info(4, 10)).blockers.length, rows(info(4, 10)).warnings.length],
        [0, 1]
    );
    check('another number of columns: refused', rows(info(2, 12)).blockers.length, 1);
    check(
        'a size that was not read: refused',
        [rows(null).blockers.length, rows(null).warnings.length],
        [1, 0]
    );
    check('an old file without a range is refused', rows(info(2, 10, true)).blockers.length, 1);
    check('… with one it runs', rows(info(2, 10, true), '        range: 3\n').blockers.length, 0);

    const light = (c, t, stored) =>
        RR.patternRows(
            plan({ exp: exp(c, t) }),
            new Map([[1, Object.assign(info(2, 10), { storedByte: stored })]]),
            geom
        ).warnings.length;
    const twoP = 'controller:\n  mode: 2p_imaging\n';
    check(
        'ranges 5 and 6 in 2P imaging: a warning, also for the range of the pattern itself',
        [
            light(twoP, '        range: 5\n', 0),
            light(twoP, '', 6),
            light(twoP, '        range: 4\n', 6),
            light('', '        range: 5\n', 6)
        ],
        [1, 1, 0, 0]
    );

    console.log('=== the run log ===');
    const link = (run, bad) => ({
        run,
        replies: run,
        badFrames: bad,
        unfinished: 0,
        refused: 0,
        bytesDropped: 0,
        repliesDropped: 0
    });
    const power = {
        contract: true,
        contractMv: 5000,
        contractMa: 3000,
        vbusOk: true,
        pdOn: true,
        pdStateName: 'contract',
        currentFresh: true,
        supplyMa: 800
    };
    const start = RR.startRecord(
        {
            plan: plan({}),
            opMode: null,
            geom,
            roles: [{ role: 2 }, { role: 1 }],
            power,
            link: link(10, 0),
            metronome: null
        },
        []
    );
    check(
        'mode, rows, roles',
        [start.protocol_mode, start.protocol_mode_named, start.driven_rows, start.port_roles],
        ['standard', false, 2, { digital_io_1: 2, digital_io_2: 1 }]
    );
    check(
        'a reading that is missing is null',
        [start.operating_mode, start.board_id, start.metronome_start],
        [null, null, null]
    );
    check(
        'a current that is not fresh is null',
        RR.powerRecord(Object.assign({}, power, { currentFresh: false })).supply_ma,
        null
    );
    const refusals = RR.createRefusals();
    check('an error that is no refusal', refusals.note({ phase: 'error' }), null);
    refusals.note({
        phase: 'error',
        op: 'trialParams',
        index: 0,
        step: { conditionName: 'one' },
        response: { ok: false, status: 1, opcode: 8 },
        controllerText: 'no such file'
    });
    const end = RR.endRecord(start, {
        summary: { errors: 1, stopAcked: true },
        refusals: refusals.list,
        power: null,
        link: link(25, 1),
        metronome: null
    });
    check(
        'the result and the refusal, with the words of the controller',
        [end.result, end.refused_count, end.refused[0]],
        [
            'finished with 1 error',
            1,
            {
                command: 'trialParams',
                condition: 'one',
                step: 1,
                status: 1,
                controller_text: 'no such file'
            }
        ]
    );
    check(
        'the link during the run',
        [end.link_during_run.run, end.link_during_run.bad_frames],
        [15, 1]
    );
    check(
        'counts that went back give no difference',
        RR.endRecord(start, { link: link(3, 0) }).link_during_run,
        null
    );

    const loop = RR.createRefusals();
    const no = { status: 3, ok: false, opcode: 0x70, payload: Uint8Array.from([78, 111]) };
    loop.noteFrame(Object.assign(new Error('rejected'), { reply: no }));
    loop.noteFrame(Object.assign(new Error('rejected'), { reply: no }));
    loop.noteFrame(Object.assign(new Error('no reply to 17'), { code: 'T' }));
    loop.noteFrame(Object.assign(new Error('no reply to 18'), { code: 'T' }));
    loop.noteFrame(new Error('response timeout after 1000 ms (cmd 0x73)'));
    loop.noteFrame(new Error('the port was closed'));
    loop.noteFrame(
        Object.assign(new Error('rejected'), { reply: Object.assign({}, no, { status: 4 }) })
    );
    check(
        'equal failures of frames are one entry; a missing reply is no refusal',
        [loop.frames, loop.list.map((r) => [r.status, r.controller_text, r.reason, r.count])],
        [
            7,
            [
                [3, 'No', undefined, 2],
                [null, null, 'no reply to 17', 2],
                [null, null, 'response timeout after 1000 ms (cmd 0x73)', 1],
                [null, null, 'the port was closed', 1],
                [4, 'No', undefined, 1]
            ]
        ]
    );
    const counted = RR.endRecord(start, { refusals: loop.list });
    check(
        '… and they are counted apart',
        [counted.refused_count, counted.unanswered_count],
        [3, 4]
    );
    const supply = {
        contract: true,
        contractMv: 20000,
        contractMa: 3000,
        vbusOk: true,
        pdOn: true
    };
    const key = (o) => RR.powerKey(Object.assign({}, supply, o));
    check(
        'a change of the supply: what it gives, not the current',
        [
            key({ supplyMa: 5, currentFresh: true }) === key({}),
            key({ contractMa: 3010 }) === key({})
        ],
        [true, false]
    );

    console.log('=== the line at the end ===');
    check('a clean run', RR.endText({ errors: 0, stopAcked: true }), {
        clean: true,
        text: 'Run finished.'
    });
    check('errors are not clean', RR.endText({ errors: 2, stopAcked: true }), {
        clean: false,
        text: 'Run finished with 2 errors.'
    });
    check(
        'a Stop that was not confirmed is said',
        /last Stop was not confirmed/.test(RR.endText({ errors: 0 }).text),
        true
    );
    check(
        'a refused run gives the reason',
        RR.endText({ errors: 0, refused: { reason: 'Because.' } }),
        { text: 'Because.', clean: false }
    );
    check('no result', RR.endText(null).clean, false);

    console.log(`\n=== Summary ===\n${total - failures} / ${total} checks passed`);
    process.exit(failures ? 1 : 0);
})();
