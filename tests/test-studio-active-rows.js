#!/usr/bin/env node
/**
 * Tests for js/studio-active-rows.js — the pure helpers behind the Arena Studio's
 * "Panel rows" control (the controller's active panel rows, firmware
 * src/ArenaRows.h) — and for the wiring in arena_studio.html that must not regress:
 * the ver gate, confirm-before-write, stop-before-write, the firmware-record
 * refresh after a write, the pattern geometry checks and the run-log field.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const AR = require('../js/studio-active-rows.js');
const SG = require('../js/studio-stream-geometry.js');

let total = 0;
let failures = 0;
function ok(name, cond) {
    total++;
    if (!cond) failures++;
    console.log((cond ? '  PASS  ' : '  FAIL  ') + name);
}
function eq(name, got, want) {
    ok(name + ': got ' + JSON.stringify(got) + ', expected ' + JSON.stringify(want), got === want);
}

const st = (rows, buildRows, source) => ({
    rows,
    buildRows,
    cols: 10,
    source,
    sourceName: ['default', 'stored', 'damaged'][source],
    stored: source === 1
});

console.log('\n=== gate + description ===');
eq('no firmware record → not supported', AR.supported(null), false);
eq('ver 1 record → not supported', AR.supported({ ver: 1, rowsSetting: false }), false);
eq('ver 2 record → supported', AR.supported({ ver: 2, rowsSetting: true }), true);
eq('describe stored', AR.describe(st(3, 4, 1)), '3 of 4 rows · stored in the controller');
eq('describe default', AR.describe(st(4, 4, 0)), '4 of 4 rows · nothing stored, using all rows');
ok('describe damaged says so', /damaged/.test(AR.describe(st(4, 4, 2))));
eq(
    'describe one-row build',
    AR.describe(st(1, 1, 0)),
    '1 of 1 row · nothing stored, using all rows'
);
eq('describe null', AR.describe(null), 'not available');
eq('choices 1..build rows', AR.choices(st(3, 4, 1)).join(','), '1,2,3,4');
eq('choices without a state', AR.choices(null).length, 0);

console.log('\n=== planSet ===');
{
    const p = AR.planSet(st(4, 4, 0), 3);
    ok('4 → 3: allowed, a write', p.ok && !p.noop && !p.erase && p.rows === 3);
    ok('confirm names the panel count', /30 panels/.test(p.confirm));
    ok('confirm says it is stored in the controller', /stored in the controller/.test(p.confirm));
    ok('confirm says patterns must be 3×10', /3×10/.test(p.confirm));
    ok('confirm says the rows above are no longer driven', /no longer driven/.test(p.confirm));
    ok('confirm says the display is stopped', /display is stopped/.test(p.confirm));
}
ok('same stored value → noop', AR.planSet(st(3, 4, 1), 3).noop === true);
ok(
    'all rows by default → storing the same count is still a write (source changes)',
    AR.planSet(st(4, 4, 0), 4).noop === false
);
{
    const p = AR.planSet(st(3, 4, 1), 0);
    ok('erase: allowed, a write', p.ok && p.erase && !p.noop);
    ok('erase confirm names the row count it goes back to', /all 4 rows/.test(p.confirm));
    ok('erase confirm says patterns must be 4×10', /4×10/.test(p.confirm));
}
ok('erase with nothing stored → noop', AR.planSet(st(4, 4, 0), 0).noop === true);
ok('erase a damaged record → a write', AR.planSet(st(4, 4, 2), 0).noop === false);
ok('rows above the build → refused', AR.planSet(st(4, 4, 0), 5).ok === false);
ok('negative → refused', AR.planSet(st(4, 4, 0), -1).ok === false);
ok('NaN (empty select) → refused', AR.planSet(st(4, 4, 0), NaN).ok === false);
ok('no state → refused', AR.planSet(null, 3).ok === false);
ok(
    'raising the rows does not claim rows stop being driven',
    !/no longer driven/.test(AR.planSet(st(3, 4, 1), 4).confirm)
);

console.log('\n=== rig check ===');
eq('G6_3x10of14 → 3 rows', AR.rigRowsFromConfig('G6_3x10of14').rowCount, 3);
eq('G6_2x8of10 → 2 rows', AR.rigRowsFromConfig('G6_2x8of10').rowCount, 2);
eq('G4.1 names parse', AR.rigRowsFromConfig('G4.1_2x12').rowCount, 2);
eq('unknown name → null', AR.rigRowsFromConfig('custom'), null);
eq('rig rows = active rows → null', AR.rigCheck({ rowCount: 3 }, st(3, 4, 1)), null);
{
    const c = AR.rigCheck({ rowCount: 3 }, st(4, 4, 0));
    ok('3-row rig on 4 active rows: warns and suggests 3', c && c.suggestRows === 3);
    ok('message names both counts', /3 rows/.test(c.message) && /4 of 4/.test(c.message));
}
{
    const c = AR.rigCheck({ rowCount: 4 }, st(2, 2, 0));
    ok('4-row rig on a 2-row build: warns, nothing to suggest', c && c.suggestRows === null);
}
eq('no state → null', AR.rigCheck({ rowCount: 3 }, null), null);
eq('no rig → null', AR.rigCheck(null, st(3, 4, 1)), null);

console.log('\n=== connect offer + batch programming ===');
{
    const c = AR.rigCheck({ rowCount: 3 }, st(4, 4, 0));
    const t = AR.offerText(c, st(4, 4, 0), 'g6_3x10of14');
    ok(
        'offer names the rig, both row counts and the panel count',
        /g6_3x10of14/.test(t) && /3 rows/.test(t) && /4 of 4/.test(t) && /30 panels/.test(t)
    );
    ok('offer says the value is stored in the controller', /stored in the controller/.test(t));
    eq(
        'no offer when the build cannot drive the rig',
        AR.offerText(AR.rigCheck({ rowCount: 4 }, st(2, 2, 0)), st(2, 2, 0), 'r'),
        null
    );
    eq('no offer without a mismatch', AR.offerText(null, st(3, 4, 1), 'r'), null);
    eq('default range 3×10', AR.batchDefaultRange({ rowCount: 3, colCount: 10 }), '1-30');
    eq('default range 2×10', AR.batchDefaultRange({ rowCount: 2, colCount: 10 }), '1-20');
    eq('default range without a rig', AR.batchDefaultRange(null), '1-20');
    const all = (n) => Array.from({ length: n }, (_, i) => i + 1);
    eq(
        'firmware without the setting: no check',
        AR.batchCheck(all(40), { rowCount: 3 }, null),
        null
    );
    eq(
        'rig and controller agree, range inside: fine',
        AR.batchCheck(all(30), { rowCount: 3 }, st(3, 4, 1)),
        null
    );
    ok(
        'a panel above the active rows refuses the whole batch',
        /panel 31 \(and 9 more\)/.test(AR.batchCheck(all(40), { rowCount: 3 }, st(3, 4, 1)))
    );
    ok(
        'rig and controller disagree: refused',
        /session rig has 4 rows/.test(AR.batchCheck(all(30), { rowCount: 4 }, st(3, 4, 1)))
    );
}

console.log('\n=== pattern geometry ===');
eq(
    'matching pattern → null',
    AR.patternMismatch({ rows: 3, cols: 10 }, { rows: 3, cols: 10 }),
    null
);
ok(
    '4×10 pattern at 3 rows → message',
    /4×10 panels.*set to 3×10/.test(
        AR.patternMismatch({ rows: 4, cols: 10 }, { rows: 3, cols: 10 })
    )
);
ok('column mismatch → message', !!AR.patternMismatch({ rows: 3, cols: 12 }, { rows: 3, cols: 10 }));
eq('unknown pattern → null', AR.patternMismatch(null, { rows: 3, cols: 10 }), null);
eq('unknown controller → null', AR.patternMismatch({ rows: 3, cols: 10 }, null), null);
eq('zero geometry → null', AR.patternMismatch({ rows: 0, cols: 0 }, { rows: 3, cols: 10 }), null);
{
    const PatEncoder = require('../js/pat-encoder.js');
    const buf = PatEncoder.encode({
        generation: 'G6',
        gs_val: 2,
        numFrames: 1,
        rowCount: 3,
        colCount: 10,
        pixelRows: 60,
        pixelCols: 200,
        frames: [new Uint8Array(60 * 200)],
        stretchValues: [1]
    });
    const g = AR.patHeaderGeometry(new Uint8Array(buf));
    ok('header geometry of an encoded 3×10 pattern', g && g.rows === 3 && g.cols === 10);
    eq('not a G6 pattern → null', AR.patHeaderGeometry(new Uint8Array(20)), null);
    eq('too short → null', AR.patHeaderGeometry(new Uint8Array(4)), null);
}

console.log('\n=== stream frames follow the active rows ===');
{
    // After SET_ACTIVE_ROWS 3, 0xCB reports rows = 3: the frame builder must size to it.
    const rig3 = SG.rigGeometry({ num_rows: 3, num_cols: 10 });
    const t = SG.streamTarget(rig3, { rows: 3, cols: 10 });
    ok('3×10 rig at 3 active rows: a 30-panel frame', t.ok && t.rows * t.cols === 30);
    const rig4 = SG.rigGeometry({ num_rows: 4, num_cols: 10 });
    ok(
        '4×10 rig at 3 active rows: refused, not sent',
        !SG.streamTarget(rig4, { rows: 3, cols: 10 }).ok
    );
    const t2 = SG.streamTarget(SG.rigGeometry({ num_rows: 2, num_cols: 10 }), {
        rows: 3,
        cols: 10
    });
    ok('2×10 rig at 3 active rows: 30 panels (rows repeated)', t2.ok && t2.rows === 3);
}

console.log('\n=== run metadata ===');
eq(
    'toRunMeta',
    JSON.stringify(AR.toRunMeta(st(3, 4, 1))),
    JSON.stringify({ active: 3, build: 4, cols: 10, source: 'stored' })
);
eq('toRunMeta without the setting', AR.toRunMeta(null), null);

console.log('\n=== arena_studio.html wiring ===');
{
    const html = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    const between = (a, b) => {
        const i = html.indexOf(a);
        const j = i < 0 ? -1 : html.indexOf(b, i + a.length);
        return i >= 0 && j > i ? html.slice(i, j) : '';
    };
    ok(
        'the helper is a classic script loaded before the Studio shell',
        /<script src="js\/studio-active-rows\.js"><\/script>/.test(html) &&
            html.indexOf('js/studio-active-rows.js') < html.indexOf('(function ConsoleView()')
    );
    const refresh = between(
        'Studio.refreshActiveRows = async function',
        'Studio.refreshFirmwareVersion = async function'
    );
    ok(
        'GET_ACTIVE_ROWS is sent only behind the ver gate',
        refresh.indexOf('AR.supported(Studio.firmwareVersion)') >= 0 &&
            refresh.indexOf('AR.supported(Studio.firmwareVersion)') <
                refresh.indexOf('encodeGetActiveRows()')
    );
    eq(
        'no other GET_ACTIVE_ROWS send in the page',
        html.split('encodeGetActiveRows()').length - 1,
        1
    );
    const fvBody = between(
        'Studio.refreshFirmwareVersion = async function',
        '// Panel inventory (fw #59'
    );
    ok(
        'every firmware-record read also reads the setting',
        /Studio\.firmwareVersion = v;[\s\S]{0,120}await Studio\.refreshActiveRows\(\)/.test(fvBody)
    );
    ok(
        'a connection without a build record clears the setting',
        (fvBody.match(/Studio\.activeRows = null/g) || []).length >= 2
    );
    const set = between('Studio.setActiveRows = async function', 'async function patGeometryOk');
    ok(
        'the only SET_ACTIVE_ROWS send is in Studio.setActiveRows',
        html.split('encodeSetActiveRows(').length - 1 === 1 && set.includes('encodeSetActiveRows(')
    );
    const iConfirm = set.indexOf('confirm(plan.confirm)');
    const iStop = set.indexOf('await quiesceDisplay()');
    const iSend = set.indexOf('encodeSetActiveRows(');
    const iReread = set.indexOf('await Studio.refreshFirmwareVersion()');
    ok(
        'confirm → stop the display → send → re-read 0xCB, in that order',
        iConfirm >= 0 && iConfirm < iStop && iStop < iSend && iSend < iReread
    );
    ok(
        'a failed re-read drops the stale firmware record',
        /if \(!fv\) \{\s*Studio\.firmwareVersion = null;/.test(set)
    );
    ok(
        'refused during a run, a batch program and a post-mortem',
        /session\.running/.test(
            html.slice(
                html.indexOf('function rowsBusy()'),
                html.indexOf('Studio.setActiveRows = async function')
            )
        ) &&
            /ispBatchRunning/.test(
                html.slice(
                    html.indexOf('function rowsBusy()'),
                    html.indexOf('Studio.setActiveRows = async function')
                )
            ) &&
            /_activePostmortem/.test(
                html.slice(
                    html.indexOf('function rowsBusy()'),
                    html.indexOf('Studio.setActiveRows = async function')
                )
            )
    );
    ok(
        'success is judged from the read-back, not the request',
        /now\.source === 1 && now\.rows === want/.test(set)
    );
    ok(
        'the controls sit behind the Controller ▾ advanced lock',
        /querySelectorAll\('#cActiveRows, \[data-cmd="crowsset"\], \[data-cmd="crowserase"\]/.test(
            html
        )
    );
    ok(
        'Set / Erase / Get are wired',
        /crowsset: \(\) => Studio\.setActiveRows\(num\('cActiveRows'\)\)/.test(html) &&
            /crowserase: \(\) => Studio\.setActiveRows\(0\)/.test(html) &&
            /crowsget:/.test(html)
    );
    [
        'cActiveRows',
        'cActiveRowsSet',
        'cActiveRowsErase',
        'cActiveRowsGet',
        'cActiveRowsState'
    ].forEach((id) => {
        const m = new RegExp('<[^>]*id="' + id + '"[^>]*>').exec(html);
        ok('#' + id + ' exists and has a tooltip', !!m && / title="/.test(m[0]));
    });
    ok(
        'Console trial start checks the pattern geometry first',
        /if \(!\(await patGeometryOk\(p\.patternId, 'trial params'\)\)\) return;/.test(html)
    );
    ok(
        'Mode 3 load checks the pattern geometry first',
        /if \(!\(await patGeometryOk\(pat, 'Mode 3 load'\)\)\) return;/.test(html)
    );
    ok(
        'a run is refused on a pattern geometry mismatch',
        /if \(await refusePatternGeometry\(exp\)\) return null;/.test(html)
    );
    ok(
        'a single-condition test is refused too',
        /if \(await refusePatternGeometry\(doc\.experiment, name\)\) return;/.test(html)
    );
    ok(
        "the card listing keeps each pattern's rows and cols",
        /p\.card = \{ frames: info\.frameCount, fileSize: info\.fileSize, rows: info\.rows, cols: info\.cols \}/.test(
            html
        )
    );
    ok(
        'uploads warn about a mismatching pattern',
        /AR\.patternMismatch\(AR\.patHeaderGeometry\(f\.bytes\), Studio\.firmwareVersion\)/.test(
            html
        )
    );
    ok(
        'run_metadata carries controller_rows',
        /md\.controller_rows = window\.StudioActiveRows \? window\.StudioActiveRows\.toRunMeta\(Studio\.activeRows\) : null;/.test(
            html
        )
    );
    const chk = between('Studio.checkRigRows = function', 'Studio.rigRowsProblem = function');
    ok('the connect offer needs a chosen rig', /opts\.offer && rig && rig\.explicit/.test(chk));
    ok(
        'the offer is made once per rig + controller + setting',
        /key !== rowsOffered/.test(chk) && /rowsOffered = key;/.test(chk)
    );
    ok('safe mode gets no offer', /if \(!Studio\.advanced\) clog\(/.test(chk));
    ok(
        'the offer writes only after a yes, through Studio.setActiveRows',
        /if \(confirm\(text\)\) Studio\.setActiveRows\(c\.suggestRows, \{ confirmed: true \}\)/.test(
            chk
        ) && chk.split('setActiveRows(').length - 1 === 1
    );
    ok(
        'no offer while a run, a soak, a post-mortem or a write owns the controller',
        /session\.running \|\| Studio\.soak \|\| Studio\._activePostmortem \|\| rowsWriting/.test(
            chk
        )
    );
    ok(
        'link-up and rig changes ask with offer: true',
        (html.match(/Studio\.checkRigRows\(\{ offer: true \}\)/g) || []).length === 2
    );
    const gate = between(
        'async function refusePatternGeometry(exp, onlyCondition) {',
        'function rigNameForProtocol'
    );
    ok(
        'runs are refused while the rig and the controller disagree on the rows',
        gate.indexOf('Studio.rigRowsProblem()') >= 0 &&
            gate.indexOf('Studio.rigRowsProblem()') < gate.indexOf('patternGeometryMismatches')
    );
    const batch = between('Studio.ispBatchRun = async function', 'isp.running = true;');
    ok(
        'batch programming is checked before the image precheck and the confirm',
        batch.indexOf('Studio.ispBatchCheck(panels)') >= 0 &&
            batch.indexOf('Studio.ispBatchCheck(panels)') < batch.indexOf('encodeGetFirmwareInfo')
    );
    ok(
        'the batch range follows the rig but keeps a typed range',
        /if \(el\.value === el\.dataset\.auto\) el\.value = want;/.test(html)
    );
}

console.log('\n=== Summary ===\n' + (total - failures) + ' / ' + total + ' checks passed');
process.exit(failures > 0 ? 1 : 0);
