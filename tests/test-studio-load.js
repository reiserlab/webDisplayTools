#!/usr/bin/env node
/**
 * Controller CPU load (GET_HEALTH ver 6): sample extraction, window dedup, run-log
 * row, summary math (mean / 95th percentile / max, per trial and condition), the
 * live line's wording, the 1 Hz poller, and the page wiring.
 */
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('../js/studio-load.js');
const Wire = require('../js/arena-wire-g6.js');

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
const checkBool = (name, v) => check(name, !!v, true);

const load = (o) =>
    Object.assign(
        {
            busyPermille: 137,
            busyPermilleMax: 612,
            isrPermille: 41,
            sectionPermille: { input: 9, commands: 20, display: 95, background: 11, output: 2 },
            loopsPerS: 70123,
            windowMs: 1004,
            windows: 3600,
            windowsDropped: 1
        },
        o || {}
    );
const smp = (busy, display, loops, o) =>
    Object.assign(
        {
            busy,
            busyMax: 999,
            isr: 10,
            sections: [1, 2, display, 3, 4],
            loops,
            windowMs: 1000,
            windows: 1,
            dropped: 0
        },
        o || {}
    );

console.log('\n=== sampleFromHealth: nothing for older firmware, never zeros ===');
{
    check('no health → null', L.sampleFromHealth(null), null);
    check('health without load (ver <= 5) → null', L.sampleFromHealth({ ver: 5 }), null);
    check(
        'ver 6 before the first window (windows = 0) → null',
        L.sampleFromHealth({ load: load({ windows: 0 }) }),
        null
    );
    check('ver 6 sample', L.sampleFromHealth({ load: load() }), {
        busy: 137,
        busyMax: 612,
        isr: 41,
        sections: [9, 20, 95, 11, 2],
        loops: 70123,
        windowMs: 1004,
        windows: 3600,
        dropped: 1
    });
    check('section order is the wire order', L.SECTIONS, Wire.HEALTH_LOAD_SECTIONS);
}

console.log('\n=== createSampler: one row per window ===');
{
    const s = L.createSampler();
    const w = (windows) => smp(100, 50, 1000, { windows });
    check('first read is new', s.accept(w(10)), { fresh: true, missed: 0 });
    check('same window again is not', s.accept(w(10)), { fresh: false, missed: 0 });
    check('next window', s.accept(w(11)), { fresh: true, missed: 0 });
    check('two windows skipped are counted', s.accept(w(14)), { fresh: true, missed: 2 });
    check('counter went back (controller restarted) → new', s.accept(w(2)), {
        fresh: true,
        missed: 0
    });
    s.accept(w(65534));
    check('reaching the saturated counter', s.accept(w(65535), 1_000_000), {
        fresh: true,
        missed: 0
    });
    check(
        'saturated counter: a read 300 ms later is the same window',
        s.accept(w(65535), 1_000_300),
        { fresh: false, missed: 0 }
    );
    check('saturated counter: one sample per window length', s.accept(w(65535), 1_002_000), {
        fresh: true,
        missed: 0
    });
    check('null sample', s.accept(null), { fresh: false, missed: 0 });
}

console.log('\n=== run-log row ===');
{
    const row = L.toRow(L.sampleFromHealth({ load: load() }), 1800000000000);
    check('cl row', row, ['cl', 1800000000000, 137, 41, 9, 20, 95, 11, 2, 70123, 1004, 3600, 1]);
    check('schema names every column after the tag', L.ROW_SCHEMA.cols.length, row.length - 1);
}

console.log('\n=== stats: mean, 95th percentile (nearest rank), max, in percent ===');
{
    check('empty → null', L.stats([]), null);
    check('one value', L.stats([137]), { mean: 13.7, p95: 13.7, max: 13.7 });
    const hundred = Array.from({ length: 100 }, (_, i) => (i + 1) * 10); // 1.0 % … 100.0 %
    check('1..100 %', L.stats(hundred), { mean: 50.5, p95: 95, max: 100 });
    check(
        '20 values: the 95th percentile is the 19th, not the max',
        L.stats(Array.from({ length: 19 }, () => 100).concat([900])),
        { mean: 14, p95: 10, max: 90 }
    );
    check('order does not matter', L.stats([900, 100, 500]), { mean: 50, p95: 90, max: 90 });
    check('non-numbers are ignored', L.stats([100, null, undefined, NaN, 300]), {
        mean: 20,
        p95: 30,
        max: 30
    });
}

console.log('\n=== run recorder: whole run, per trial, per condition ===');
{
    const r = L.createRunRecorder();
    r.add(smp(999, 999, 1)); // before begin(): ignored
    check('nothing recorded before the run', r.count, 0);
    r.begin(smp(50, 10, 90000, { dropped: 2 }));
    r.add(smp(100, 40, 80000, { dropped: 2 })); // before the first trial: run total only
    r.mark({ trial: 1, condition: 'grating_cw' });
    r.add(smp(300, 200, 40000, { dropped: 2 }));
    r.add(smp(500, 400, 30000, { dropped: 2, windowMs: 1300 }), 1);
    r.mark({ trial: 2, condition: 'iti' });
    r.add(smp(100, 20, 85000, { dropped: 3 }));
    r.mark({ trial: 3, condition: 'grating_cw' });
    r.add(smp(700, 600, 20000, { dropped: 3 }));
    r.mark({ trial: 4, condition: 'iti' }); // a trial shorter than one window: no sample
    const sum = r.finish();
    check('samples', sum.samples, 5);
    check('busy over the run (time-weighted mean)', sum.busy_pct, { mean: 34.9, p95: 70, max: 70 });
    check('display section over the run', sum.display_pct, { mean: 26, p95: 60, max: 60 });
    check('slowest loop rate', sum.loops_per_s_min, 20000);
    check('longest window', sum.window_ms_max, 1300);
    check('dropped windows = change since the run started', sum.windows_dropped, 1);
    check('windows not read', sum.windows_missed, 1);
    check("the run's max comes from its samples, not the since-boot peak", sum.busy_pct.max, 70);
    check(
        'per trial',
        sum.trials.map((t) => [t.trial, t.condition, t.samples, t.busy_pct && t.busy_pct.max]),
        [
            [1, 'grating_cw', 2, 50],
            [2, 'iti', 1, 10],
            [3, 'grating_cw', 1, 70],
            [4, 'iti', 0, null]
        ]
    );
    check('a trial with no sample has null stats, not zeros', sum.trials[3].loops_per_s_min, null);
    check(
        'per condition (trials pooled)',
        sum.conditions.map((c) => [
            c.condition,
            c.trials,
            c.samples,
            c.busy_pct.mean,
            c.display_pct.max
        ]),
        [
            ['grating_cw', 2, 3, 50, 60],
            ['iti', 2, 1, 10, 2]
        ]
    );
    checkBool('the summary says it is an estimate', /idle polling floor/.test(sum.estimate));
    check('finish() ends the run', r.active, false);
    const empty = L.createRunRecorder();
    empty.begin(null);
    check('a run with no sample has no summary', empty.finish(), null);
    const noBase = L.createRunRecorder();
    noBase.begin(null);
    noBase.add(smp(1, 1, 1, { dropped: 7 }));
    noBase.add(smp(1, 1, 1, { dropped: 9 }));
    check(
        'no live sample at run start: first sample is the baseline',
        noBase.finish().windows_dropped,
        2
    );
    checkBool(
        'one-line summary',
        /busy mean 34\.9% · 95th 70% · max 70% · display mean 26%/.test(L.formatSummary(sum))
    );
    checkBool(
        'summary line mentions dropped and unread windows',
        /1 window\(s\) dropped · 1 window\(s\) not read/.test(L.formatSummary(sum))
    );
}

console.log('\n=== time weighting, trial boundaries, long runs ===');
{
    check(
        'a 1 s window at 10 % and a 5 s window at 90 % average 76.7 %, not 50 %',
        L.stats([100, 900], [1000, 5000]).mean,
        76.7
    );
    check('without weights the mean is plain', L.stats([100, 900]).mean, 50);
    const r = L.createRunRecorder();
    r.begin(null);
    r.mark({ trial: 1, condition: 'a', t: 10_000 });
    r.add(smp(900, 800, 1000), 0, 10_400, true); // read 0.4 s into the trial: mostly the time before it
    r.add(smp(200, 100, 5000), 0, 11_900, true); // could still have started before the trial
    r.add(smp(300, 100, 5000), 0, 12_000, true); // 12.0 - 1.0 - 1.0 = 10.0: inside
    r.add(smp(400, 100, 5000), 0, 13_000, false);
    r.mark({ trial: 2, condition: 'b', t: 13_200 });
    r.add(smp(800, 100, 5000), 0, 14_000, null);
    const sum = r.finish();
    check('whole-run statistics use every sample', sum.samples, 5);
    check('samples that may straddle a trial start count for no trial', sum.boundary_samples, 3);
    check(
        'only windows that began inside the trial are credited to it',
        sum.trials.map((t) => [t.trial, t.samples, t.busy_pct && t.busy_pct.max]),
        [
            [1, 2, 40],
            [2, 0, null]
        ]
    );
    check('rows the run log refused are counted', sum.rows_not_stored, 1);
    check('coverage = read / (read + not read)', sum.coverage, 1);
    checkBool(
        'the summary states the attribution rule',
        /cannot have started before the trial/.test(sum.attribution)
    );
    const big = L.createRunRecorder();
    big.begin(null);
    big.mark({ trial: 1, condition: 'long' });
    for (let i = 0; i < 200000; i++) big.add(smp(i % 1000, 5, 1000 + (i % 7)));
    const bs = big.finish();
    check(
        'a 200 000-sample run summarizes without a stack overflow',
        [bs.samples, bs.busy_pct.max, bs.loops_per_s_min],
        [200000, 99.9, 1000]
    );
    const cov = L.createRunRecorder();
    cov.begin(null);
    cov.add(smp(1, 1, 1), 0);
    cov.add(smp(1, 1, 1), 2);
    check('two of four windows read → coverage 0.5', cov.finish().coverage, 0.5);
}

console.log('\n=== live line ===');
{
    const s = L.sampleFromHealth({ load: load() });
    check('parts', L.formatLive(s), {
        main: 'busy 14%', // one decimal only below 10 %
        peak: 'peak 61%',
        secondary: '70k loops/s · interrupts 4.1%',
        note: '',
        level: 'ok'
    });
    check('no sample → null', L.formatLive(null), null);
    check(
        'peak of the last minute, labeled',
        L.formatLive(s, { peak1m: 432 }).peak,
        'peak 1 min 43%'
    );
    check('no window in the last minute', L.formatLive(s, { peak1m: null }).peak, 'peak 1 min –');
    const pk = L.createPeak();
    check('empty → null', pk.max(0), null);
    pk.add(1000, 1000); // a saturated second
    pk.add(190, 2000);
    pk.add(250, 30000);
    check('highest of the last minute', pk.max(30500), 1000);
    check('the saturated second is still in at exactly 60 s', pk.max(61000), 1000);
    check('and out after it', pk.max(61001), 250);
    pk.add(NaN, 62000);
    pk.add(undefined, 62000);
    check('a value that is not a number is not taken', pk.max(62000), 250);
    check('all older than a minute → null', pk.max(200000), null);
    pk.add(500, 300000);
    check('a clock set back drops the later samples', pk.max(250000), null);
    pk.add(300, 250000);
    pk.reset();
    check('reset', pk.max(250000), null);
    const html = require('fs').readFileSync(
        require('path').join(__dirname, '..', 'arena_studio.html'),
        'utf8'
    );
    check(
        'the page feeds new windows to the peak, shows it, and clears it on disconnect',
        /if \(ld\.peak\) ld\.peak\.add\(s\.busy, now\);/.test(html) &&
            /peak1m: ld\.peak\.max\(Date\.now\(\)\)/.test(html) &&
            /if \(ld\.peak\) ld\.peak\.reset\(\);/.test(html),
        true
    );
    check(
        'stale',
        [L.formatLive(s, { stale: true }).note, L.formatLive(s, { stale: true }).level],
        ['not updating', 'warn']
    );
    check(
        'a long window is shown',
        L.formatLive(Object.assign({}, s, { windowMs: 2400 })).note,
        'window 2.4 s'
    );
    check('very busy is flagged', L.formatLive(Object.assign({}, s, { busy: 950 })).level, 'warn');
    const segs = L.barSegments(s);
    check(
        'bar: five parts in order, widths in percent',
        segs.map((g) => [g.key, g.widthPct]),
        [
            ['input', 0.9],
            ['commands', 2],
            ['display', 9.5],
            ['background', 1.1],
            ['output', 0.2]
        ]
    );
    check(
        'bar widths add up to busy',
        Math.round(segs.reduce((a, g) => a + g.widthPct, 0) * 10),
        137
    );
    checkBool(
        'describe() names the display section in words',
        /display \(SD reads \+ panel transfers\) 9\.5%/.test(L.describe(s))
    );
    check(
        'loop-rate formatting',
        [L.fmtLoops(950), L.fmtLoops(4200), L.fmtLoops(70123), L.fmtLoops(1500000)],
        ['950', '4.2k', '70k', '1.5M']
    );
}

console.log('\n=== poller: 1 Hz, single-flight, gated ===');
(async () => {
    const timers = [];
    const timer = {
        set: (ms, cb) => timers.push({ ms, cb }) - 1,
        clear: (h) => (timers[h] = null)
    };
    let allow = true;
    let reads = 0;
    let release = null;
    const got = [];
    const states = [];
    const p = L.createPoller({
        timer,
        canPoll: () => (allow ? { ok: true } : { ok: false, reason: 'run' }),
        read: () =>
            new Promise((res) => {
                reads++;
                release = () => res({ load: load() });
            }),
        onHealth: (h) => got.push(h),
        onState: (s, r) => states.push(s + (r ? ':' + r : ''))
    });
    p.start();
    check('default interval is one second', timers[0].ms, 1000);
    check('reads at once on start', reads, 1);
    timers[0].cb(); // next tick while the first read is still in flight
    await Promise.resolve();
    check('single-flight: no second read while one is pending', reads, 1);
    check('the timer re-arms itself', timers.length, 2);
    release();
    await new Promise((r) => setTimeout(r, 0));
    check('the reply reaches onHealth', got.length, 1);
    allow = false;
    check('gated tick does not read', await p.tick(), false);
    check('reads unchanged', reads, 1);
    checkBool('paused state carries the reason', states.includes('paused:run'));
    const bad = L.createPoller({
        timer,
        read: async () => {
            throw new Error('timeout');
        },
        onHealth: () => got.push('x')
    });
    check('a failed read is not a sample', await bad.tick(), false);
    check('and is reported as an error state', [bad.state, bad.reason], ['error', 'timeout']);
    // finalization: a read in flight must be awaitable, and its reply still delivered
    let rel2 = null;
    const seen = [];
    const q = L.createPoller({
        timer,
        read: () => new Promise((res) => (rel2 = () => res({ load: load() }))),
        onHealth: (h) => seen.push(h)
    });
    const first = q.tick();
    check('a second tick during a pending read does not read', await q.tick(), false);
    let idleDone = false;
    const idle = q.idle().then(() => (idleDone = true));
    await Promise.resolve();
    check('idle() waits for the pending read', idleDone, false);
    rel2();
    await idle;
    check(
        'idle() resolves after the reply was delivered',
        [idleDone, seen.length, await first],
        [true, 1, true]
    );
    await q.idle();
    checkBool('idle() with nothing pending resolves at once', true);
    p.stop();
    check('stop() clears the timer', timers[1], null);

    console.log('\n=== page wiring ===');
    const html = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    // Every inline CLASSIC script must compile: one brace lost in a comment takes down
    // Connect and STOP with it, and no string check would notice (review 2026-12-11).
    {
        const vm = require('vm');
        const re = /<script(?![^>]*\bsrc=)([^>]*)>([\s\S]*?)<\/script>/g;
        let m;
        let n = 0;
        const bad = [];
        while ((m = re.exec(html))) {
            if (/type\s*=\s*["'](module|importmap|application\/json|text\/template)/.test(m[1]))
                continue;
            n++;
            try {
                new vm.Script(m[2], { filename: 'arena_studio.html inline #' + n });
            } catch (e) {
                bad.push(
                    '#' +
                        n +
                        ' (line ' +
                        html.slice(0, m.index).split('\n').length +
                        '): ' +
                        e.message
                );
            }
        }
        checkBool('the page has inline classic scripts to check', n >= 3);
        check('every inline classic script compiles', bad, []);
    }
    checkBool(
        'module loaded as a classic script',
        /<script src="js\/studio-load\.js"><\/script>/.test(html)
    );
    checkBool('the line starts hidden', /id="cLoad" hidden/.test(html));
    checkBool(
        'never sends 0xCA without the health capability',
        /function ldCanPoll\(\)[\s\S]{0,400}capabilities\.includes\('health'\)/.test(html)
    );
    checkBool(
        'a reply without the load tail stops the polling for this connection',
        /if \(!h\.load\) \{ ld\.unsupported = true;/.test(html) &&
            /h\.ver >= 6 && !h\.load\) throw/.test(html)
    );
    checkBool(
        'reads are quiet and use the background lane',
        /encodeGetHealth\(\), \{ timeoutMs: 2000, silent: true, background: true \}/.test(html) &&
            /if \(!h\) throw new Error\('unreadable health reply'\)/.test(html)
    );
    checkBool(
        'uses the Worker timer',
        /ldPoller = LD \? LD\.createPoller\(\{[\s\S]{0,500}sleepTimer\(\)/.test(html)
    );
    checkBool(
        'run start, trial start and run end are hooked',
        /Studio\.load\.beginRun\(\)/.test(html) &&
            /Studio\.load\.markTrial\(s\.index, nm\)/.test(html) &&
            /Studio\.load\.finishRun\(\)/.test(html)
    );
    checkBool(
        'a post-mortem waits for a health read in flight',
        /await Studio\.load\.idle\(\)/.test(html)
    );
    checkBool('disconnect clears the line', /Studio\.load\.onDisconnect\(\)/.test(html));
    checkBool('Help text exists', /'#cLoad':/.test(html));
    for (const id of ['cLoad', 'cLoadBusy', 'cLoadBar', 'cLoadPeak', 'cLoadMore'])
        checkBool('#' + id + ' exists', html.includes('id="' + id + '"'));

    console.log(`\n=== Summary ===\n${total - failures} / ${total} checks passed`);
    process.exit(failures > 0 ? 1 : 0);
})();
