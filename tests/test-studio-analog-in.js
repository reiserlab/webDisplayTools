#!/usr/bin/env node
/**
 * Tests for js/studio-analog-in.js (the Console "Analog In" panel logic) and the
 * panel's wiring in arena_studio.html. No DOM: the poller is driven by calling
 * tick() with injected timers; the monitor/sweep math is pure.
 * Run: node tests/test-studio-analog-in.js   (wired into `pixi run test`)
 */
'use strict';

const fs = require('fs');
const path = require('path');
const AI = require('../js/studio-analog-in.js');
const Wire = require('../js/arena-wire-g6.js');
const studioHtml = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');

let total = 0;
let failures = 0;
function check(name, got, expected) {
    total++;
    const ok = JSON.stringify(got) === JSON.stringify(expected);
    console.log(
        `  ${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : ` — got ${JSON.stringify(got)}, expected ${JSON.stringify(expected)}`}`
    );
    if (!ok) failures++;
}
function checkBool(name, ok, info) {
    total++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : ' — ' + (info || '')}`);
    if (!ok) failures++;
}
function approx(name, got, expected, tol) {
    total++;
    const ok = typeof got === 'number' && Math.abs(got - expected) <= (tol == null ? 1e-9 : tol);
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}: got ${got}, expected ${expected}`);
    if (!ok) failures++;
}
const tick = () => new Promise((r) => setTimeout(r, 0));

async function main() {
    console.log('=== formatting / flags ===');
    check('formatMv +', AI.formatMv(1234.4), '+1234 mV');
    check('formatMv −', AI.formatMv(-7263), '-7263 mV');
    check('formatMv 0', AI.formatMv(0), '0 mV');
    check('formatMv NaN', AI.formatMv(NaN), '—');
    approx('barFraction 0 V = middle', AI.barFraction(0), 0.5);
    approx('barFraction +10 V = right', AI.barFraction(10000), 1);
    approx('barFraction −12 V clamps', AI.barFraction(-12000), 0);
    check(
        'describeFlags pre-F1 (no byte)',
        AI.describeFlags(null).text,
        '10-bit (pre-F1 fw) · uncalibrated'
    );
    check('describeFlags 12-bit uncal', AI.describeFlags(0x04).text, '12-bit · uncalibrated');
    check('describeFlags 12-bit both cal', AI.describeFlags(0x07).text, '12-bit · calibrated');
    check('describeFlags one channel cal', AI.describeFlags(0x05).text, '12-bit · cal: AI1 only');
    check(
        'describeFlags lsb',
        [AI.describeFlags(0x04).lsbMv, AI.describeFlags(0).lsbMv],
        [4.9, 19.6]
    );
    check('median odd / even', [AI.median([3, 1, 2]), AI.median([4, 1, 3, 2])], [2, 2.5]);
    check('median empty → NaN', Number.isNaN(AI.median([])), true);

    console.log('=== decodeAnalogIn (wire) — 4-byte pre-F1 and 5-byte F1 replies ===');
    {
        const old = Wire.decodeAnalogIn(
            Uint8Array.from([0x06, 0x00, 0xa4, 0xa1, 0xe3, 0xd2, 0x04])
        );
        check('pre-F1: values', [old.ain1Mv, old.ain2Mv], [-7263, 1234]);
        check('pre-F1: flags null', old.flags, null);
        check('pre-F1: bits12/cal false', [old.bits12, old.cal1, old.cal2], [false, false, false]);
        const f1 = Wire.decodeAnalogIn(
            Uint8Array.from([0x07, 0x00, 0xa4, 0xa1, 0xe3, 0xd2, 0x04, 0x05])
        );
        check('F1: values unchanged', [f1.ain1Mv, f1.ain2Mv], [-7263, 1234]);
        check('F1: flags byte', f1.flags, 5);
        check('F1: bits12 + cal1 decoded', [f1.bits12, f1.cal1, f1.cal2], [true, true, false]);
    }

    console.log('=== createMonitor ===');
    {
        const m = AI.createMonitor({ windowMs: 1000 });
        m.push(0, 100, -200);
        m.push(100, 300, -100);
        m.push(200, 50, -400);
        check('stats ch1', m.stats(1), { last: 50, min: 50, max: 300, n: 3 });
        check('stats ch2', m.stats(2), { last: -400, min: -400, max: -100, n: 3 });
        approx('rateHz from spacing', m.rateHz(), 10);
        m.push(1500, 0, 0); // everything older than the window is trimmed
        check(
            'window trim keeps only in-window samples',
            m.samples().map((s) => s.ms),
            [1500]
        );
        check('min/max persist across trim', [m.stats(1).min, m.stats(1).max], [0, 300]);
        m.resetMinMax();
        check('resetMinMax → NaN until next push', Number.isNaN(m.stats(1).min), true);
        m.push(1600, 7, 8);
        check(
            'after reset, min/max restart from new samples',
            [m.stats(1).min, m.stats(1).max],
            [7, 7]
        );
        m.clear();
        check('clear empties samples', m.samples().length, 0);
        const m2 = AI.createMonitor({ windowMs: 1e9, maxSamples: 3 });
        for (let i = 0; i < 5; i++) m2.push(i, i, i);
        check(
            'maxSamples cap',
            m2.samples().map((s) => s.ms),
            [2, 3, 4]
        );
        m2.push(undefined, 1, 1);
        check('missing ms → previous + 100', m2.samples().pop().ms, 104);
    }

    console.log('=== createPoller: single-flight, gate, errors, timers ===');
    {
        let gate = { ok: true };
        const pending = [];
        const samples = [];
        const states = [];
        const p = AI.createPoller({
            read: () => new Promise((res, rej) => pending.push({ res, rej })),
            canPoll: () => gate,
            onSample: (s) => samples.push(s),
            onState: (s, r) => states.push([s, r]),
            maxConsecutiveErrors: 2
        });
        check('initial state paused', p.state, 'paused');
        p.tick(); // read #1 in flight
        p.tick(); // skipped (single-flight)
        p.tick(); // skipped
        await tick();
        check('only one read in flight', pending.length, 1);
        check('skipped ticks counted', p.stats.skipped, 2);
        pending[0].res({ ain1Mv: 1, ain2Mv: 2 });
        await tick();
        check('sample delivered', samples, [{ ain1Mv: 1, ain2Mv: 2 }]);
        check('state → polling once', states, [['polling', '']]);
        gate = { ok: false, reason: 'run active' };
        p.tick();
        p.tick();
        await tick();
        check('gate closed → paused with reason, reported once', states.slice(1), [
            ['paused', 'run active']
        ]);
        check('no read issued while paused', pending.length, 1);
        gate = { ok: true };
        p.tick();
        await tick();
        pending[1].rej(new Error('timeout'));
        await tick();
        check('read error → error state with message', states[states.length - 1], [
            'error',
            'timeout'
        ]);
        p.tick();
        await tick();
        pending[2].rej(new Error('timeout'));
        await tick();
        check('errors counted', p.errors, 2);
        p.tick();
        await tick();
        check('at maxConsecutiveErrors the poller parks itself', p.state, 'error');
        checkBool('… with a resume hint', /paused \(resume to retry\)/.test(p.reason), p.reason);
        check('no further read attempted', pending.length, 3);
        p.resume();
        p.tick();
        await tick();
        check('resume() allows a new read', pending.length, 4);
        pending[3].res({ ain1Mv: 5, ain2Mv: 6 });
        await tick();
        check('recovered → polling', p.state, 'polling');
        gate = { ok: false, reason: 'panel closed' };
        p.tick();
        await tick();
        gate = { ok: true };
        p.tick();
        await tick();
        check('gate reopen resets error count', p.errors, 0);
        pending[4].res({ ain1Mv: 0, ain2Mv: 0 });
        await tick();

        // injected timers: start / restart at a new rate / stop
        const timers = [];
        let cleared = 0;
        const fakeSet = (fn, ms) => {
            timers.push({ fn, ms });
            return timers.length;
        };
        const fakeClear = () => {
            cleared++;
        };
        p.start(100, fakeSet, fakeClear);
        check(
            'start registers an interval at the requested period',
            [p.running, p.intervalMs, timers[0].ms],
            [true, 100, 100]
        );
        p.start(500, fakeSet, fakeClear);
        check(
            'restart clears the old interval and uses the new period',
            [cleared, p.intervalMs, timers.length],
            [1, 500, 2]
        );
        p.start(5, fakeSet, fakeClear);
        check('period floor for silly values', p.intervalMs, 100);
        p.stop();
        check('stop clears', [p.running, cleared], [false, 3]);
        timers[2].fn(); // a fired interval callback just ticks
        await tick();
        check('interval callback ticks the poller', pending.length, 6);
    }

    console.log('=== sweep: plan, fit, summary, csv ===');
    check('sweepPlan default 0..5000 by 500', AI.sweepPlan(0, 5000, 500).length, 11);
    check(
        'sweepPlan ends exactly at `to`',
        AI.sweepPlan(0, 5000, 1500),
        [0, 1500, 3000, 4500, 5000]
    );
    check('sweepPlan clamps to the AO range', AI.sweepPlan(-100, 9000, 5000), [0, 5000]);
    check('sweepPlan descending', AI.sweepPlan(1000, 0, 500), [1000, 500, 0]);
    check('sweepPlan bad step → 500', AI.sweepPlan(0, 1000, 0), [0, 500, 1000]);
    {
        const xs = [0, 1000, 2000, 3000, 4000, 5000];
        const ys = xs.map((x) => 1.02 * x + 15);
        const f = AI.fitLinear(xs, ys);
        approx('fitLinear slope', f.slope, 1.02, 1e-9);
        approx('fitLinear offset', f.offset, 15, 1e-6);
        approx('fitLinear rmse exact fit', f.rmse, 0, 1e-6);
        check('fitLinear n', f.n, 6);
        check('fitLinear < 2 points → null', AI.fitLinear([1], [2]), null);
        check('fitLinear ignores NaN rows', AI.fitLinear([0, NaN, 1000], [0, 5, 1000]).n, 2);
        const rows = xs.map((x) => ({ aoMv: x, ai1Mv: 1.02 * x + 15, ai2Mv: 40 }));
        const good = AI.summarizeSweep(rows, 1);
        check('summarizeSweep ok verdict', good.verdict, 'ok');
        checkBool(
            'summarizeSweep text',
            /slope 1\.0200 · offset 15 mV · max \|err\| 0 mV · 6 steps · ok/.test(good.text),
            good.text
        );
        check('summarizeSweep rows carry per-step error', good.rows.length, 6);
        const bad = AI.summarizeSweep(
            xs.map((x) => ({ aoMv: x, ai1Mv: 9990, ai2Mv: 0 })),
            1
        ); // saturated (un-reworked board)
        check('saturated input → fail', bad.verdict, 'fail');
        const meh = AI.summarizeSweep(
            xs.map((x) => ({ aoMv: x, ai1Mv: 0.9 * x, ai2Mv: 0 })),
            1
        );
        check('10 % slope error → check', meh.verdict, 'check');
        const ch2 = AI.summarizeSweep(
            xs.map((x) => ({ aoMv: x, ai1Mv: 0, ai2Mv: x })),
            2
        );
        check('channel 2 fit', [ch2.ch, ch2.verdict], [2, 'ok']);
        // Linear but offset by +1 V: slope is perfect, so this used to pass as ok.
        const off = AI.summarizeSweep(
            [0, 1000, 2000, 3000, 4000, 5000].map((v) => ({ aoMv: v, ai1Mv: v + 1000, ai2Mv: 0 })),
            1
        );
        check('1 V offset with perfect slope → check, not ok', off.verdict, 'check');
        check('offset reported in the text', /offset 1000 mV/.test(off.text), true);
        check(
            'sweepCsv',
            AI.sweepCsv(rows.slice(0, 2)),
            'ao_mv,ai1_mv,ai2_mv\n0,15,40\n1000,1035,40\n'
        );
    }
    check('drawStripChart without a canvas → false', AI.drawStripChart(null, []), false);
    check('drawStripChart with a non-canvas → false', AI.drawStripChart({}, []), false);

    console.log('=== arena_studio.html wiring ===');
    checkBool(
        'loads js/studio-analog-in.js as a classic script after the wire module',
        studioHtml.indexOf('<script src="js/studio-analog-in.js"') >
            studioHtml.indexOf('<script src="js/arena-wire-g6.js') &&
            studioHtml.indexOf('<script src="js/studio-analog-in.js"') > 0,
        'script tag'
    );
    checkBool(
        'rail button data-panel="ai"',
        /<div class="rail-btn" data-panel="ai"[^>]*>Analog In<span class="sub" id="cAiSum">/.test(
            studioHtml
        ),
        'rail'
    );
    checkBool(
        'panel section data-panel="ai"',
        /<section class="panel" data-panel="ai">/.test(studioHtml),
        'section'
    );
    for (const id of [
        'cAiStatus',
        'cAiPoll',
        'cAiRate',
        'cAiFlags',
        'cAi1Val',
        'cAi2Val',
        'cAi1Bar',
        'cAi2Bar',
        'cAi1Range',
        'cAi2Range',
        'cAiChart',
        'cAiLoopCh',
        'cAiLoopStep',
        'cAiSweepSum',
        'cAiSweepTable',
        'cAiSweepCsv'
    ])
        checkBool(`panel element #${id}`, new RegExp(`id="${id}"`).test(studioHtml), id);
    for (const cmd of ['caipoll', 'caireset', 'caisweep', 'caisweepcsv']) {
        checkBool(
            `button data-cmd="${cmd}"`,
            new RegExp(`data-cmd="${cmd}"`).test(studioHtml),
            cmd
        );
        checkBool(`handler ${cmd}:`, new RegExp(`^\\s+${cmd}: `, 'm').test(studioHtml), cmd);
    }
    checkBool(
        'poller reads via session.send (quiet), not the logging send()',
        /const resp = await session\.send\(Wire\.encodeGetAnalogIn\(\)\)/.test(studioHtml),
        'quiet read'
    );
    checkBool(
        'poller gate pauses during a run',
        /if \(session\.running\) return \{ ok: false, reason: 'paused — run active' \}/.test(
            studioHtml
        ),
        'run gate'
    );
    checkBool(
        'poller gate requires io_ext',
        /reason: 'needs io_ext firmware'/.test(studioHtml),
        'io_ext gate'
    );
    checkBool(
        'HELP map: rail entry',
        /'\.rail-btn\[data-panel="ai"\]': '/.test(studioHtml),
        'help rail'
    );
    checkBool('HELP map: panel entry', /^\s+ai: '/m.test(studioHtml), 'help panel');
    checkBool(
        'trial gain tooltip states the firmware scale (tenths of fps per volt)',
        /gain \(mode 4\), in tenths of frames\/s per volt on Analog In 1: 10 = 1 fps\/V, 100 = 10 fps\/V/.test(
            studioHtml
        ) && !/unity = 100 frames\/s per volt/.test(studioHtml),
        'gain tooltip'
    );
    checkBool('footer bumped past v0.71', !/Arena Studio v0\.71 \|/.test(studioHtml), 'footer');
    checkBool('sweep restores the previous AO level', /\(restore\)/.test(studioHtml), 'restore');

    // ───────────────────────── calibration ─────────────────────────
    console.log('\n=== calibration: math, limits, text ===');
    const CAL = AI.CAL;
    check('parseVolts meter reading', AI.parseVolts('-5.502'), -5502);
    check('parseVolts decimal comma', AI.parseVolts('5,498'), 5498);
    check('parseVolts empty → null', AI.parseVolts(''), null);
    check('parseVolts outside ±10 V → null', AI.parseVolts('12'), null);
    check('parseVolts text → null', AI.parseVolts('abc'), null);
    // A nominal board: raw = zero + mv / (mV per count).
    const nomRaw = (mv) => CAL.NOMINAL_ZERO_COUNTS + mv / CAL.NOMINAL_MV_PER_COUNT;
    const nomLine = AI.calLine({ raw: nomRaw(-5500), mv: -5500 }, { raw: nomRaw(5500), mv: 5500 });
    approx('nominal board: gain 0 %', nomLine.gainPct, 0, 1e-9);
    approx('nominal board: zero 0 mV', nomLine.zeroMv, 0, 1e-6);
    check('calLine: same raw → null', AI.calLine({ raw: 5, mv: 0 }, { raw: 5, mv: 100 }), null);
    check('calLine: missing point → null', AI.calLine(null, { raw: 5, mv: 100 }), null);
    // A board 2 % high in gain with the zero 100 mV off.
    const offRaw = (mv) =>
        CAL.NOMINAL_ZERO_COUNTS +
        100 / CAL.NOMINAL_MV_PER_COUNT +
        mv / (CAL.NOMINAL_MV_PER_COUNT * 1.02);
    const offLine = AI.calLine({ raw: offRaw(-5500), mv: -5500 }, { raw: offRaw(5500), mv: 5500 });
    approx('gain +2 %', offLine.gainPct, 2, 1e-6);
    approx('zero +100 mV', offLine.zeroMv, 100, 1e-6);

    const pA = { raw: nomRaw(-5500), mv: -5500 };
    const pB = { raw: nomRaw(5500), mv: 5500 };
    check('precheck: driven ±5.5 V passes', AI.calPrecheck(1, pA, pB).ok, true);
    const aoA = { raw: nomRaw(500), mv: 500 };
    const aoB = { raw: nomRaw(4500), mv: 4500 };
    checkBool(
        'precheck: Analog Out points fail the driven method (span < 8 V)',
        !AI.calPrecheck(1, aoA, aoB).ok &&
            /at least 8 V/.test(AI.calPrecheck(1, aoA, aoB).problems[0])
    );
    check('precheck: Analog Out points pass method 2', AI.calPrecheck(2, aoA, aoB).ok, true);
    check('precheck: Analog Out points pass method 3', AI.calPrecheck(3, aoA, aoB).ok, true);
    // Commanded values against an output that reads 4 % high: outside 3 %, inside 5 %.
    const hi = (mv) => nomRaw(mv * 1.04);
    check(
        'precheck: 4 % gain fails method 2',
        AI.calPrecheck(2, { raw: hi(500), mv: 500 }, { raw: hi(4500), mv: 4500 }).ok,
        false
    );
    check(
        'precheck: 4 % gain passes method 3',
        AI.calPrecheck(3, { raw: hi(500), mv: 500 }, { raw: hi(4500), mv: 4500 }).ok,
        true
    );
    checkBool(
        'precheck: zero 400 mV off is named',
        AI.calPrecheck(
            1,
            { raw: pA.raw + 83, mv: -5500 },
            { raw: pB.raw + 83, mv: 5500 }
        ).problems.some((t) => /zero is/.test(t))
    );
    check('precheck: one point only', AI.calPrecheck(1, pA, null).ok, false);

    check('aoTypedOk within 150 mV', AI.aoTypedOk(512, 500), true);
    check('aoTypedOk 200 mV off', AI.aoTypedOk(700, 500), false);
    check(
        'method: supply → 1',
        AI.calMethodFor('supply', { A: { typed: true }, B: { typed: true } }),
        1
    );
    check(
        'method: Analog Out, both typed → 2',
        AI.calMethodFor('ao', { A: { typed: true }, B: { typed: true } }),
        2
    );
    check(
        'method: Analog Out, one typed → 3',
        AI.calMethodFor('ao', { A: { typed: true }, B: { typed: false } }),
        3
    );
    check('method text 3 says approximate', /approximate/.test(AI.calMethodText(3)), true);
    check('method text 0', AI.calMethodText(0), 'none');

    const chCal = {
        valid: true,
        method: 1,
        rawA: nomRaw(-5500),
        mvA: -5500,
        rawB: nomRaw(5500),
        mvB: 5500,
        deadbandMv: 20,
        unixTime: 1765584000,
        heldA: false,
        heldB: false
    };
    const chNone = {
        valid: false,
        method: 0,
        rawA: 0,
        mvA: 0,
        rawB: 0,
        mvB: 0,
        deadbandMv: 20,
        unixTime: 0,
        heldA: true,
        heldB: false
    };
    const record = {
        version: 2,
        adcBits: 12,
        source: 1,
        flags: 0,
        sdCopyWritten: false,
        oneGoodCopy: false,
        channels: [chCal, chNone]
    };
    const rowsCal = new Map(AI.calChannelRows(chCal));
    checkBool(
        'record rows: calibrated with date and method',
        /^calibrated 2025-12-13 · bench supply, meter$/.test(rowsCal.get('state')),
        rowsCal.get('state')
    );
    checkBool(
        'record rows: line vs nominal',
        /mV\/count \(\+0\.00 % from nominal\) · zero \+0 mV/.test(rowsCal.get('line')),
        rowsCal.get('line')
    );
    const rowsNone = new Map(AI.calChannelRows(chNone));
    checkBool(
        'record rows: not calibrated, held point shown',
        /not calibrated.*sampled, not stored: A/.test(rowsNone.get('state')),
        rowsNone.get('state')
    );
    check('record rows: no points for an uncalibrated input', rowsNone.has('point A'), false);
    check('summary', AI.calSummary(record), 'AI1 calibrated 2025-12-13 · AI2 not calibrated');
    check('summary: no record', AI.calSummary(null), 'no calibration record');
    checkBool(
        'summary: method 3 marked approximate, one good copy named',
        /AI1 calibrated 2025-12-13 \(approx\.\).*one good stored copy/.test(
            AI.calSummary(
                Object.assign({}, record, {
                    oneGoodCopy: true,
                    channels: [Object.assign({}, chCal, { method: 3 }), chNone]
                })
            )
        )
    );
    const rm = AI.calForRunMeta(record);
    check(
        'run meta: channel fields',
        [
            rm.channels[0].channel,
            rm.channels[0].valid,
            rm.channels[0].method,
            rm.channels[0].mv_a,
            rm.channels[0].deadband_mv,
            rm.channels[1].valid
        ],
        [1, true, 1, -5500, 20, false]
    );
    check('run meta: no record → null', AI.calForRunMeta(null), null);
    check(
        'run meta: an unclear write marks the record as not known',
        [
            AI.calForRunMeta(record, { unknown: true }).stored_unknown,
            AI.calForRunMeta(record, { unknown: true }).channels.length,
            AI.calForRunMeta(null, { unknown: true }),
            'stored_unknown' in AI.calForRunMeta(record, { unknown: false })
        ],
        [true, record.channels.length, { stored_unknown: true }, false]
    );
    const Meta = require('../js/studio-meta.js');
    check(
        'buildMeta carries analog_cal',
        Meta.buildMeta({ runId: 'r', session: { analogCal: rm } }).analog_cal.channels.length,
        2
    );
    check('buildMeta without a record → null', Meta.buildMeta({ runId: 'r' }).analog_cal, null);

    checkBool(
        'replacing a bench-supply record from Analog Out warns',
        /bench-supply calibration from 2025-12-13.*replace it/.test(
            AI.calReplaceWarning(record, 1, 'ao')
        )
    );
    check('no warning for the supply method', AI.calReplaceWarning(record, 1, 'supply'), '');
    check('no warning for an uncalibrated input', AI.calReplaceWarning(record, 2, 'ao'), '');
    check('no warning without a record', AI.calReplaceWarning(null, 1, 'ao'), '');
    const mixedRec = Object.assign({}, record, {
        channels: [chCal, Object.assign({}, chCal, { method: 3 })]
    });
    checkBool(
        'different methods on the two inputs are named',
        /different methods/.test(AI.calMixedMethodNote(mixedRec))
    );
    check(
        'same method → no note',
        AI.calMixedMethodNote(Object.assign({}, record, { channels: [chCal, chCal] })),
        ''
    );
    check('one input uncalibrated → no note', AI.calMixedMethodNote(record), '');
    checkBool(
        'Start asks before an Analog Out calibration replaces a bench-supply one',
        /const replace = AI\.calReplaceWarning\(aiCal\.record, ch, mode\);\s*\n\s*if \(replace && !confirm\(/.test(
            studioHtml
        )
    );

    console.log('\n=== calibration: check rows ===');
    approx(
        'meanOfReads channel 2',
        AI.meanOfReads(
            [
                { ain1Mv: 1, ain2Mv: 10 },
                { ain1Mv: 3, ain2Mv: 20 }
            ],
            2
        ),
        15
    );
    checkBool('meanOfReads empty → NaN', Number.isNaN(AI.meanOfReads([], 1)));
    const cr = AI.checkRow(1, 4000, 4012.4);
    check(
        'check row inside ±20 mV',
        [cr.pass, cr.limitMv, Math.round(cr.errMv * 10) / 10],
        [true, 20, 12.4]
    );
    check('check row outside', AI.checkRow(2, -8000, -8031).pass, false);
    check(
        '0 V uses the ±10 mV limit',
        [AI.checkRow(1, 0, 12).pass, AI.checkRow(1, 0, 12).limitMv],
        [false, 10]
    );
    check('no reading → not a pass', AI.checkRow(1, 0, NaN).pass, false);
    check(
        'check CSV',
        AI.checkCsv([cr]),
        'channel,true_mv,read_mv,err_mv,limit_mv,pass,over_range\n1,4000,4012.4,12.4,20,yes,no\n'
    );
    // Over range: any read of the check counts, and an over-range check is never a pass.
    const clipped = [
        { ain1Mv: 9800, over1: true, cal1: true, over2: false, cal2: true },
        { ain1Mv: 9790, over1: false, cal1: true, over2: false, cal2: false },
        { ain1Mv: 9795, over1: false, cal1: true, over2: false, cal2: true }
    ];
    check('flags: an earlier over-range read counts', AI.checkFlags(clipped, 1), {
        overRange: true,
        calibrated: true
    });
    check('flags: per channel, calibrated only when every read was', AI.checkFlags(clipped, 2), {
        overRange: false,
        calibrated: false
    });
    check('flags: no reads', AI.checkFlags([], 1), { overRange: false, calibrated: false });
    const over = AI.checkRow(1, 9800, 9795, AI.checkFlags(clipped, 1));
    check(
        'over range is never a pass, even inside the limit',
        [over.pass, over.overRange, over.calibrated, Math.abs(over.errMv) <= over.limitMv],
        [false, true, true, true]
    );
    check(
        'check CSV names over range',
        AI.checkCsv([over]).split('\n')[1],
        '1,9800,9795.0,-5.0,20,no,yes'
    );
    checkBool(
        'page: the check takes its flags from every read',
        /AI\.checkRow\(ch, trueMv, AI\.meanOfReads\(reads, ch\), AI\.checkFlags\(reads, ch\)\)/.test(
            studioHtml
        ) && !/last\.over[12]/.test(studioHtml)
    );

    console.log('\n=== calibration: saved file ===');
    const when = new Date('2026-12-14T15:32:10Z');
    check(
        'file path',
        AI.calFilePath('ww18', '04:E9:E5:1F:06:98', when),
        'rigs/ww18/calibration/analog_in_04e9e51f0698_2026-12-14T1532Z.json'
    );
    check('file path: no rig id → null', AI.calFilePath('', '04:E9:E5:1F:06:98', when), null);
    check(
        'file path: rig id with a slash → null',
        AI.calFilePath('a/b', '04:E9:E5:1F:06:98', when),
        null
    );
    check('file path: short MAC → null', AI.calFilePath('ww18', '04:E9', when), null);
    const GHm = require('../js/studio-github.js');
    check(
        'the Studio may write that path',
        GHm.isAllowedPath(AI.calFilePath('ww18', '04:E9:E5:1F:06:98', when)),
        true
    );
    check('…but not a rig file', GHm.isAllowedPath('rigs/ww18/rig.yaml'), false);
    check(
        '…nor another file type in calibration/',
        GHm.isAllowedPath('rigs/ww18/calibration/x.yaml'),
        false
    );
    check('…nor a nested path', GHm.isAllowedPath('rigs/ww18/calibration/a/b.json'), false);
    const fileDoc = JSON.parse(
        AI.calFileContent({
            rigId: 'ww18',
            mac: '04:E9:E5:1F:06:98',
            firmware: 'abc',
            toolVersion: 'v',
            date: when,
            record: Object.assign({}, record, {
                channels: [Object.assign({}, chCal, { method: 3 }), chNone]
            }),
            sessions: [{ channel: 1 }],
            checks: []
        })
    );
    check(
        'file: schema, rig, mac',
        [fileDoc.schema, fileDoc.rig_id, fileDoc.controller_mac, fileDoc.saved_at],
        ['analog_in_calibration_v1', 'ww18', '04:E9:E5:1F:06:98', '2026-12-14T15:32:10.000Z']
    );
    check(
        'file: channel 1 method 3 is approximate',
        [
            fileDoc.channels[0].calibrated,
            fileDoc.channels[0].approximate,
            fileDoc.channels[0].calibrated_on
        ],
        [true, true, '2025-12-13']
    );
    check(
        'file: channel 2 not calibrated',
        [fileDoc.channels[1].calibrated, fileDoc.channels[1].mv_per_count],
        [false, null]
    );
    check('file: sessions kept', fileDoc.sessions.length, 1);

    console.log('\n=== calibration: the sequence against a fake controller ===');
    // A fake controller: holds points in RAM, stores on commit, refuses like the firmware.
    function fakeController(opts) {
        const o = opts || {};
        const u16 = (v) => [v & 0xff, (v >> 8) & 0xff];
        const u32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
        const c = {
            sent: [],
            ao: 5000,
            aoLog: [],
            held: {},
            stored: null,
            refuseSample: '',
            refuseCommit: '',
            refuseDiscard: false,
            aoRefuse: false,
            shortSpan: !!o.shortSpan,
            gainErr: o.gainErr || 1
        };
        const ok = (payload) => ({
            ok: true,
            resp: Uint8Array.from([payload.length + 2, 0, 0xa6].concat(payload))
        });
        const recordBytes = () => {
            const ch = (st) =>
                st
                    ? [st.method].concat(
                          u16(Math.round(st.A.raw * 16)),
                          u16(st.A.mv & 0xffff),
                          u16(Math.round(st.B.raw * 16)),
                          u16(st.B.mv & 0xffff),
                          u16(20),
                          u32(st.t)
                      )
                    : [0].concat(new Array(14).fill(0));
            return [2, 12, 1, 0].concat(ch(c.stored), ch(null));
        };
        c.readRecord = async () => Wire.decodeAnalogCal(ok(recordBytes()).resp);
        c.io = {
            wire: Wire,
            shortSpan: () => c.shortSpan,
            sleep: async () => {},
            nowUnix: () => 1765700000,
            getAo: async () => c.ao,
            setAo: async (mv) => {
                if (c.aoRefuse) return false;
                c.ao = mv;
                c.aoLog.push(mv);
                return true;
            },
            send: async (bytes, label) => {
                const b = Array.from(bytes);
                c.sent.push({ bytes: b, label });
                const action = b[3];
                if (action === 4) {
                    if (c.refuseDiscard) return { ok: false, text: 'Stop display first' };
                    c.held = {};
                    return ok(recordBytes());
                }
                if (action === 0 || action === 1) {
                    if (c.refuseSample) return { ok: false, text: c.refuseSample };
                    let mv = b[4] | (b[5] << 8);
                    if (mv >= 0x8000) mv -= 0x10000;
                    // The input is at the Analog Out level in loopback, at the typed voltage otherwise.
                    const actual = o.loopback ? c.ao * c.gainErr : mv;
                    const raw = Math.round(nomRaw(actual));
                    c.held[action === 0 ? 'A' : 'B'] = { raw, mv };
                    return ok(
                        [b[2], action].concat(
                            u16(raw * 16),
                            u16(16),
                            u16(raw - 3),
                            u16(raw + 3),
                            u16(1024)
                        )
                    );
                }
                if (action === 3) {
                    if (c.refuseCommit) return { ok: false, text: c.refuseCommit };
                    const method = b.length >= 9 ? b[8] : 1;
                    const pc = AI.calPrecheck(method, c.held.A, c.held.B);
                    if (!pc.ok)
                        return {
                            ok: false,
                            text: 'points too close: need at least 8 V between them'
                        };
                    c.stored = {
                        method,
                        A: c.held.A,
                        B: c.held.B,
                        t: b[4] | (b[5] << 8) | (b[6] << 16) | (b[7] << 24)
                    };
                    c.held = {};
                    return ok(recordBytes());
                }
                return { ok: false, text: 'unknown action' };
            }
        };
        return c;
    }

    // Supply method, end to end.
    {
        const c = fakeController();
        const flow = AI.createCalFlow(c.io);
        check('idle at first', flow.step, 'idle');
        check('sample before start is refused', (await flow.sample(-5500)).ok, false);
        const st = await flow.start(1, 'supply');
        check('start ok → point A', [st.ok, flow.step, st.view.targetMv], [true, 'A', -5500]);
        check('start sends a discard first', c.sent[0].bytes, [0x03, 0xa6, 0x01, 0x04]);
        check('supply method never touches Analog Out', c.aoLog.length, 0);
        check('second start refused', (await flow.start(2, 'supply')).ok, false);
        const noV = await flow.sample(null);
        check(
            'supply sample without a reading is refused, nothing sent',
            [noV.ok, c.sent.length, flow.step],
            [false, 1, 'A']
        );
        const sA = await flow.sample(-5502);
        check(
            'sample A: typed value goes on the wire',
            c.sent[1].bytes,
            Array.from(Wire.encodeAnalogCalSample(1, 'A', -5502))
        );
        check(
            'sample A ok → point B',
            [sA.ok, sA.point, sA.stats.n, flow.step, sA.view.targetMv],
            [true, 'A', 1024, 'B', 5500]
        );
        check('commit before B is refused', (await flow.commit()).ok, false);
        c.refuseSample = 'input clipped';
        const clip = await flow.sample(9900);
        check(
            'a refused point keeps the step and shows the controller text',
            [clip.ok, clip.text, flow.step],
            [false, 'input clipped', 'B']
        );
        c.refuseSample = '';
        const sB = await flow.sample(5498);
        check(
            'sample B ok → ready, precheck passes',
            [sB.ok, flow.step, sB.precheck.ok, sB.view.method],
            [true, 'ready', true, 1]
        );
        const done = await flow.commit();
        const commitBytes = c.sent[c.sent.length - 1].bytes;
        check(
            'driven commit has NO method byte (the frame old firmware knows)',
            commitBytes,
            Array.from(Wire.encodeAnalogCalCommit(1, 1765700000))
        );
        check(
            'commit ok, record decoded, back to idle',
            [
                done.ok,
                done.method,
                done.record.channels[0].valid,
                done.record.channels[0].mvA,
                flow.step
            ],
            [true, 1, true, -5502, 'idle']
        );
        check(
            'points reported with their statistics',
            [done.points.A.mv, done.points.A.typed, done.points.B.stats.n],
            [-5502, true, 1024]
        );
    }

    // A commit the controller refuses leaves the points held; cancel discards.
    {
        const c = fakeController();
        const flow = AI.createCalFlow(c.io);
        await flow.start(2, 'supply');
        await flow.sample(-2000);
        const sB = await flow.sample(2000);
        checkBool(
            '4 V apart: precheck warns before the commit',
            !sB.precheck.ok && /at least 8 V/.test(sB.precheck.problems[0])
        );
        const r = await flow.commit();
        check(
            'refused commit: text shown, still ready, nothing stored',
            [r.ok, /8 V/.test(r.text), flow.step, c.stored],
            [false, true, 'ready', null]
        );
        const n = c.sent.length;
        const cx = await flow.cancel();
        check(
            'cancel discards on channel 2 and goes idle',
            [cx.ok, c.sent[n].bytes, flow.step],
            [true, [0x03, 0xa6, 0x02, 0x04], 'idle']
        );
        check(
            'cancel when idle sends nothing',
            [(await flow.cancel()).ok, c.sent.length],
            [true, n + 1]
        );
    }

    // The controller refuses to start (display running).
    {
        const c = fakeController();
        c.refuseDiscard = true;
        const flow = AI.createCalFlow(c.io);
        const st = await flow.start(1, 'supply');
        check(
            'refused start: text, idle',
            [st.ok, st.text, flow.step],
            [false, 'Stop display first', 'idle']
        );
    }

    // Analog Out method needs the firmware feature.
    {
        const c = fakeController({ loopback: true, shortSpan: false });
        const flow = AI.createCalFlow(c.io);
        const st = await flow.start(1, 'ao');
        checkBool(
            'Analog Out method refused without ai_cal_short_span, nothing sent',
            !st.ok && c.sent.length === 0 && c.aoLog.length === 0 && flow.step === 'idle',
            st.text
        );
    }

    // Analog Out method, commanded values → method 3; previous level restored.
    {
        const c = fakeController({ loopback: true, shortSpan: true, gainErr: 1.017 });
        c.ao = 5000; // LED dark
        const flow = AI.createCalFlow(c.io);
        const st = await flow.start(1, 'ao');
        check(
            'start drives Analog Out to 500 mV',
            [st.ok, c.aoLog, st.view.targetMv],
            [true, [500], 500]
        );
        const sA = await flow.sample(null);
        check(
            'untyped point A sends the commanded value, then drives 4500 mV',
            [sA.ok, sA.mv, c.aoLog],
            [true, 500, [500, 4500]]
        );
        const sB = await flow.sample(undefined);
        check(
            'ready as method 3; a 1.7 % output error is inside its 5 % limit',
            [sB.view.method, sB.precheck.ok],
            [3, true]
        );
        const done = await flow.commit();
        check(
            'commit carries method 3',
            c.sent[c.sent.length - 1].bytes,
            Array.from(Wire.encodeAnalogCalCommit(1, 1765700000, 3))
        );
        check(
            'stored as method 3; Analog Out back at 5000 mV',
            [done.ok, done.record.channels[0].method, done.aoRestored, c.ao],
            [true, 3, true, 5000]
        );
    }

    // Analog Out method with a meter at both points → method 2; a wild reading is refused.
    {
        const c = fakeController({ loopback: true, shortSpan: true, gainErr: 1.017 });
        c.ao = 1200;
        const flow = AI.createCalFlow(c.io);
        await flow.start(2, 'ao');
        const wild = await flow.sample(900);
        check(
            'typed reading 400 mV from the commanded level is refused, nothing sampled',
            [wild.ok, /150 mV/.test(wild.text), flow.step, c.sent.length],
            [false, true, 'A', 1]
        );
        await flow.sample(508);
        const sB = await flow.sample(4577);
        check('both typed → method 2', sB.view.method, 2);
        const done = await flow.commit();
        check(
            'method 2 stored with the typed voltages; Analog Out restored',
            [
                done.ok,
                done.record.channels[0].method,
                done.record.channels[0].mvA,
                done.record.channels[0].mvB,
                c.ao
            ],
            [true, 2, 508, 4577, 1200]
        );
    }
    // One typed, one not → method 3.
    {
        const c = fakeController({ loopback: true, shortSpan: true });
        const flow = AI.createCalFlow(c.io);
        await flow.start(1, 'ao');
        await flow.sample(505);
        const sB = await flow.sample(null);
        check('mixed typed / commanded → method 3', sB.view.method, 3);
        const cx = await flow.cancel();
        check(
            'cancel restores Analog Out and discards',
            [cx.aoRestored, c.ao, flow.step],
            [true, 5000, 'idle']
        );
    }
    // Analog Out refuses the level (frame_number role): the sequence ends cleanly.
    {
        const c = fakeController({ loopback: true, shortSpan: true });
        c.aoRefuse = true;
        const flow = AI.createCalFlow(c.io);
        const st = await flow.start(1, 'ao');
        check(
            'Analog Out refusal ends the sequence',
            [st.ok, /programmable/.test(st.text), flow.step],
            [false, true, 'idle']
        );
    }
    // Single-flight: a second call while one is on the wire is refused.
    {
        const c = fakeController();
        let release;
        const gate = new Promise((r) => (release = r));
        const send0 = c.io.send;
        c.io.send = async (b, l) => {
            await gate;
            return send0(b, l);
        };
        const flow = AI.createCalFlow(c.io);
        const p1 = flow.start(1, 'supply');
        const second = await flow.start(1, 'supply');
        check(
            'overlapping call refused',
            [second.ok, /still running/.test(second.text)],
            [false, true]
        );
        release();
        check('the first call completes', (await p1).ok, true);
    }

    console.log('\n=== poller: a skipped pass is neither a sample nor a recovery ===');
    {
        let mode = 'fail';
        let reads = 0;
        const states = [];
        const samples = [];
        const p = AI.createPoller({
            read: async () => {
                if (mode === 'skip') return AI.POLL_SKIPPED;
                reads++;
                if (mode === 'fail') throw new Error('timeout');
                return 1;
            },
            onSample: (v) => samples.push(v),
            onState: (st) => states.push(st),
            maxConsecutiveErrors: 3
        });
        await p.tick();
        mode = 'skip';
        await p.tick();
        await p.tick();
        check(
            'skipped passes keep the error state',
            [p.state, p.errors, samples.length],
            ['error', 1, 0]
        );
        mode = 'fail';
        await p.tick();
        mode = 'skip';
        await p.tick();
        mode = 'fail';
        await p.tick();
        check('failures between skipped passes add up to the park threshold', p.errors, 3);
        await p.tick();
        check('parked: no further read', [reads, /paused/.test(p.reason)], [3, true]);
        p.resume();
        mode = 'ok';
        await p.tick();
        check('only a real read recovers', [p.state, samples.length], ['polling', 1]);
    }

    console.log('\n=== calibration: safety paths (behavior) ===');
    // Cancel while a step is in flight cancels NOTHING and says so.
    {
        const c = fakeController();
        const flow = AI.createCalFlow(c.io);
        await flow.start(1, 'supply');
        let release;
        const gate = new Promise((r) => (release = r));
        const send0 = c.io.send;
        c.io.send = async (b, l) => {
            await gate;
            return send0(b, l);
        };
        const sampling = flow.sample(-5500);
        const sentBefore = c.sent.length;
        const r = await flow.cancel();
        check(
            'cancel during a running step: not ok, nothing sent, the step stays',
            [r.ok, /still running/.test(r.text), c.sent.length, flow.step],
            [false, true, sentBefore, 'A']
        );
        release();
        await sampling;
        c.io.send = send0;
        const r2 = await flow.cancel();
        check('cancel after the step finished works', [r2.ok, flow.step], [true, 'idle']);
    }
    // Cancel restores Analog Out; with keepAo (a run owns the output) it writes nothing.
    {
        const c = fakeController({ loopback: true, shortSpan: true });
        c.ao = 1800;
        const flow = AI.createCalFlow(c.io);
        await flow.start(1, 'ao');
        const r = await flow.cancel();
        check(
            'cancel puts Analog Out back',
            [r.ok, r.aoRestored, r.aoKept, c.ao, c.aoLog],
            [true, true, false, 1800, [500, 1800]]
        );
    }
    {
        const c = fakeController({ loopback: true, shortSpan: true });
        c.ao = 1800;
        const flow = AI.createCalFlow(c.io);
        await flow.start(1, 'ao');
        c.ao = 3210; // a run set the output meanwhile
        const writes = c.aoLog.length;
        const r = await flow.cancel({ keepAo: true });
        check(
            'cancel with keepAo: held points dropped, Analog Out not written',
            [r.ok, r.aoKept, c.ao, c.aoLog.length, flow.step, c.sent[c.sent.length - 1].bytes[3]],
            [true, true, 3210, writes, 'idle', 4]
        );
        check(
            'keepAo means nothing for the supply method',
            (
                await (async () => {
                    const c2 = fakeController();
                    const f2 = AI.createCalFlow(c2.io);
                    await f2.start(1, 'supply');
                    return f2.cancel({ keepAo: true });
                })()
            ).aoKept,
            false
        );
    }
    // A commit whose reply is lost: the record is read back.
    {
        const lostReply = (c) => {
            const send0 = c.io.send;
            c.io.send = async (b, l) => {
                const r = await send0(b, l); // the controller acts on it
                return Array.from(b)[3] === 3 ? { ok: false, noReply: true, text: 'no reply' } : r;
            };
        };
        const ready = async (c) => {
            const flow = AI.createCalFlow(c.io);
            await flow.start(1, 'supply');
            await flow.sample(-5500);
            await flow.sample(5500);
            return flow;
        };
        let c = fakeController();
        c.io.readRecord = c.readRecord;
        let flow = await ready(c);
        lostReply(c);
        let r = await flow.commit();
        check(
            'lost reply, record read back carries this commit: stored',
            [r.ok, r.confirmedByReadBack, r.record.channels[0].valid, flow.step],
            [true, true, true, 'idle']
        );

        c = fakeController();
        c.io.readRecord = c.readRecord;
        flow = await ready(c);
        c.io.send = async () => ({ ok: false, noReply: true, text: 'no reply' }); // never reached the controller
        r = await flow.commit();
        check(
            'lost request, record unchanged: not stored, points still held',
            [r.ok, !!r.unknown, /unchanged/.test(r.text), flow.step],
            [false, false, true, 'ready']
        );

        // The same second, other voltages (an earlier calibration): not this commit.
        c = fakeController();
        flow = await ready(c);
        c.io.readRecord = async () => {
            const rec = await c.readRecord();
            return rec;
        };
        c.stored = {
            method: 1,
            A: { raw: 300, mv: -5400 },
            B: { raw: 3700, mv: 5400 },
            t: 1765700000
        };
        c.io.send = async () => ({ ok: false, noReply: true, text: 'no reply' });
        r = await flow.commit();
        check(
            'a stored record with the same time stamp but other voltages is not taken for this commit',
            [r.ok, /unchanged/.test(r.text)],
            [false, true]
        );

        c = fakeController();
        c.io.readRecord = async () => {
            throw new Error('timeout');
        };
        flow = await ready(c);
        lostReply(c);
        r = await flow.commit();
        check(
            'lost reply and no read-back: reported as not known, never as "not stored"',
            [r.ok, r.unknown, /not known/.test(r.text)],
            [false, true, true]
        );

        c = fakeController();
        c.io.readRecord = c.readRecord;
        c.refuseCommit = 'points too close';
        flow = await ready(c);
        r = await flow.commit();
        check(
            'a refusal is a refusal: no read-back, the controller text is shown',
            [r.ok, r.text, !!r.unknown],
            [false, 'points too close', false]
        );
    }
    // The gates, as functions of the page state.
    {
        const base = {
            connected: true,
            hasCal: true,
            hasAnalogIn: true,
            hasRecord: true,
            running: false,
            postmortem: false,
            closedLoop: false,
            batch: false,
            sweeping: false,
            calBusy: false
        };
        const w = (f, over) => f(Object.assign({}, base, over));
        check('a write may go out when nothing is in the way', w(AI.calBlocked, {}), '');
        check(
            'writes are refused: no link, no firmware, no record, run, post-mortem, batch, sweep',
            [
                { connected: false },
                { hasCal: false },
                { hasRecord: false },
                { running: true },
                { postmortem: true },
                { batch: true },
                { sweeping: true }
            ].map((o) => w(AI.calBlocked, o) !== ''),
            [true, true, true, true, true, true, true]
        );
        check('a Check may read when nothing is in the way', w(AI.checkBlocked, {}), '');
        check(
            'Check is refused: no link, no analog-in firmware, run, post-mortem, closed loop, batch, sweep, step',
            [
                { connected: false },
                { hasAnalogIn: false },
                { running: true },
                { postmortem: true },
                { closedLoop: true },
                { batch: true },
                { sweeping: true },
                { calBusy: true }
            ].map((o) => w(AI.checkBlocked, o) !== ''),
            [true, true, true, true, true, true, true, true]
        );
        check(
            'Check without the analog-in capability names the firmware',
            /firmware/.test(w(AI.checkBlocked, { hasAnalogIn: false })),
            true
        );
        check(
            'Cancel plan: Analog Out is left alone during a run or the closed loop, loopback method only',
            [
                AI.cancelPlan({ mode: 'ao' }, base).keepAo,
                AI.cancelPlan({ mode: 'ao' }, Object.assign({}, base, { running: true })).keepAo,
                AI.cancelPlan({ mode: 'ao' }, Object.assign({}, base, { closedLoop: true })).keepAo,
                AI.cancelPlan({ mode: 'supply' }, Object.assign({}, base, { running: true })).keepAo
            ],
            [false, true, true, false]
        );
        check(
            'Cancel after a commit of unknown outcome does not claim "unchanged"',
            [
                /unchanged/.test(
                    AI.cancelPlan(
                        { mode: 'supply' },
                        Object.assign({}, base, { commitUnknown: true })
                    ).text
                ),
                /NOT known/.test(
                    AI.cancelPlan(
                        { mode: 'supply' },
                        Object.assign({}, base, { commitUnknown: true })
                    ).text
                )
            ],
            [false, true]
        );
        check(
            'Cancel plan says that Analog Out was left',
            /Analog Out was left/.test(
                AI.cancelPlan({ mode: 'ao' }, Object.assign({}, base, { running: true })).text
            ),
            true
        );
    }

    console.log('\n=== calibration: Studio wiring ===');
    for (const id of [
        'cAiCalState',
        'cAiCalTable',
        'cAiCalCh',
        'cAiCalMode',
        'cAiCalStart',
        'cAiCalCancel',
        'cAiCalV',
        'cAiCalSample',
        'cAiCalCommit',
        'cAiCalMsg',
        'cAiCalDb',
        'cAiChkV',
        'cAiChkTable',
        'cAiChkCsv',
        'cAiCalCopy',
        'cAiCalSave'
    ])
        checkBool(`calibration element #${id}`, new RegExp(`id="${id}"`).test(studioHtml), id);
    const calCmds = [
        'caicalread',
        'caicalstart',
        'caicalsample',
        'caicalcommit',
        'caicalcancel',
        'caicaldb',
        'caicalclear',
        'caicheck',
        'caicheckcsv',
        'caicalcopy',
        'caicalsave'
    ];
    for (const cmd of calCmds) {
        const tag = (studioHtml.match(new RegExp(`<button[^>]*data-cmd="${cmd}"[^>]*>`)) || [
            ''
        ])[0];
        checkBool(`button ${cmd} exists with a tooltip`, / title="[^"]{20,}"/.test(tag), cmd);
        checkBool(`handler ${cmd}:`, new RegExp(`^\\s+${cmd}: `, 'm').test(studioHtml), cmd);
    }
    const safeSet = (studioHtml.match(/const SAFE_BLOCKED_CMDS = new Set\(\[([\s\S]*?)\]\);/) || [
        '',
        ''
    ])[1];
    for (const cmd of ['caicalstart', 'caicalsample', 'caicalcommit', 'caicaldb', 'caicalclear'])
        checkBool(`safe mode blocks ${cmd}`, safeSet.includes(`'${cmd}'`), cmd);
    for (const cmd of ['caicalread', 'caicalcancel', 'caicheck', 'caicalcopy', 'caicalsave'])
        checkBool(`safe mode allows ${cmd}`, !safeSet.includes(`'${cmd}'`), cmd);
    checkBool(
        'calibration writes are gated on the ai_cal capability',
        /Studio\.capabilities\.includes\('ai_cal'\)/.test(studioHtml)
    );
    checkBool(
        'the Analog Out method is gated on ai_cal_short_span',
        /Studio\.features\.includes\('ai_cal_short_span'\)/.test(studioHtml)
    );
    checkBool(
        'the page asks the tested gates, with the live page state',
        studioHtml.includes(
            "function aiCalBlocked() { return AI ? AI.calBlocked(aiCalGateState()) : 'not connected'; }"
        ) &&
            studioHtml.includes('AI.checkBlocked(aiCalGateState())') &&
            studioHtml.includes('AI.cancelPlan(aiCal.flow.view(), aiCalGateState())') &&
            studioHtml.includes('aiCal.flow.cancel({ keepAo: plan.keepAo })')
    );
    checkBool(
        'a run is refused while a calibration is open (both run entry points pass this gate)',
        /function refuseUnsupportedRequires\(exp\) \{\s*if \(refuseOpenCalibration\(\)\) return true;/.test(
            studioHtml
        ) && (studioHtml.match(/refuseUnsupportedRequires\(/g) || []).length >= 3
    );
    checkBool(
        'a Cancel that did nothing is not reported as cancelled',
        /if \(!r\.ok\) \{[^}]*not cancelled yet/.test(studioHtml)
    );
    checkBool(
        'Disconnect closes an open calibration before it lets go of the link',
        /Studio\.analogCalClose\(\);[^\n]*\n\s*if \(Studio\.dio34 && Studio\.dio34\.stopPwm\)[\s\S]{0,400}Studio\.session\.disconnect\(\)/.test(
            studioHtml
        )
    );
    checkBool(
        'sessions and checks are stamped with their controller; only the connected one is shown and saved',
        studioHtml.includes('const entry = { mac: Studio.controllerId || null,') &&
            studioHtml.includes('row.mac = Studio.controllerId || null;') &&
            studioHtml.includes('sessions: aiCalMine(aiCal.sessions)') &&
            studioHtml.includes('checks: aiCalMine(aiCal.checks).map(') &&
            studioHtml.includes('const mine = aiCalMine(aiCal.checks);')
    );
    checkBool(
        'a calibration counts as open from the first moment of Start, and the run checks again right before it begins',
        studioHtml.includes('aiCal.starting = true; // a run is refused from here on') &&
            studioHtml.includes('return !!(aiCal.starting || (aiCal.flow &&') &&
            /if \(refuseOpenCalibration\(\)\) throw new Error\('[^']*'\);[\s\S]{0,400}summary = await Studio\.session\.runSequence\(/.test(
                studioHtml
            ) &&
            /await quiesceDisplay\(\);[^\n]*\n[^\n]*\n\s*const late = aiCalBlocked\(\);/.test(
                studioHtml
            )
    );
    checkBool(
        'a reply that does not decode keeps the record read earlier',
        studioHtml.includes(
            'if (rec || !aiCal.record) { aiCal.record = rec; Studio.analogCal = rec; }'
        )
    );
    checkBool(
        'Start stops the display first',
        /await quiesceDisplay\(\); \/\/ the firmware calibrates only with the display stopped/.test(
            studioHtml
        )
    );
    checkBool(
        'Start goes through the run guard',
        /caicalstart: \(\) => guardDestructive\(/.test(studioHtml)
    );
    checkBool(
        'Clear asks first',
        /confirm\('Erase the stored calibration of Analog In '/.test(studioHtml)
    );
    checkBool(
        'the live readout yields to a calibration step',
        /if \(aiUser\.calBusy\) return \{ ok: false, reason: 'calibration step running' \}/.test(
            studioHtml
        )
    );
    checkBool(
        'the record is read on every link-up, on the background lane',
        /Studio\.refreshAnalogCal\(\{ background: true \}\)/.test(studioHtml) &&
            /background: !!o\.background/.test(studioHtml)
    );
    checkBool(
        'a disconnect forgets the record',
        /Studio\.analogCalOnDisconnect\(\)/.test(studioHtml)
    );
    checkBool(
        'the record goes into run metadata',
        /analogCal: window\.StudioAnalogIn \? window\.StudioAnalogIn\.calForRunMeta\(Studio\.analogCal, \{ unknown: /.test(
            studioHtml
        ) &&
            studioHtml.includes('Studio.analogCalUnknown = () => !!aiCal.commitUnknown;') &&
            studioHtml.includes("$('cAiCalSave').disabled = !rec || !!aiCal.commitUnknown;") &&
            studioHtml.includes('press Read before Check or Save')
    );
    checkBool(
        'calibration steps are logged to the run log',
        /event: 'analog_cal', action: action/.test(studioHtml) &&
            /event: 'analog_cal_check'/.test(studioHtml)
    );
    checkBool(
        'Analog Out writes mark the I/O reading stale',
        /Studio\.ioTool\.markStale\('ao'\);\s*\n\s*const r = await send\(Wire\.encodeSetAoVoltage\(mv\), 'SET_AO_VOLTAGE 0xA0 ' \+ mv \+ ' mV \(calibration\)'\)/.test(
            studioHtml
        )
    );
    checkBool(
        'HELP map: calibration entries',
        /'#cAiCalStart': '/.test(studioHtml) && /'#cAiCalMode': '/.test(studioHtml)
    );

    check(
        'a rig being applied blocks a calibration write and a check',
        [
            AI.calBlocked({ connected: true, hasCal: true, hasRecord: true, rigApplying: true }),
            AI.checkBlocked({ connected: true, hasAnalogIn: true, rigApplying: true })
        ],
        Array(2).fill('a new session rig is being applied to the controller')
    );
    console.log('\n=== Summary ===');
    console.log(`${total - failures} / ${total} checks passed`);
    process.exit(failures ? 1 : 0);
}

main().catch((e) => {
    console.error('test crashed:', e);
    process.exit(1);
});
