#!/usr/bin/env node
/**
 * js/g6/tools/rail.js and js/g6/tools/patterns.js: what they decide, with the listing, the
 * records and the files of the simulated controller (sim/README.md). What the tool does on the
 * page: the part `patterns` of scripts/studio-smoke/g6_studio_smoke.py.
 */
'use strict';
const assert = require('assert');
const Wire = require('../js/g6/wire.js');
const Core = require('../js/g6/checks.js');
const Rail = require('../js/g6/tools/rail.js');
const P = require('../js/g6/tools/patterns.js');
const Link = require('../js/g6/link.js');
const Runner = require('../js/g6/runner.js');
const Session = require('../js/g6/session.js');
const { plugged } = require('./g6-sim-controller.js');

let passed = 0;
let failed = 0;
async function test(name, fn) {
    try {
        await fn();
        passed++;
        console.log('  PASS  ' + name);
    } catch (e) {
        failed++;
        console.log('  FAIL  ' + name + ': ' + (e.stack || e));
    }
}

(async () => {
    console.log('=== the rail ===');
    await test('open at the first start: Patterns, Play, I/O, Analog In', () => {
        const all = ['patterns', 'play', 'io', 'ai', 'qwiic', 'panels', 'loop', 'adv'];
        assert.deepStrictEqual(
            all.filter((k) => Rail.isOpen(k, null)),
            ['patterns', 'play', 'io', 'ai']
        );
    });
    await test('afterwards what the page remembers; a tool it does not know yet as at first', () => {
        const kept = JSON.stringify({ patterns: false, qwiic: true });
        assert.deepStrictEqual(
            ['patterns', 'qwiic', 'play', 'panels'].map((k) => Rail.isOpen(k, kept)),
            [false, true, true, false]
        );
        for (const bad of ['', 'x', '[]', '{"patterns":"no"}', 'null'])
            assert.strictEqual(Rail.isOpen('patterns', bad), true, bad);
    });
    await test('the log keeps two lines and never more than half of the view', () => {
        assert.deepStrictEqual(
            [5, 100, 900, NaN, 'x'].map((h) => Rail.logHeight(h, 800)),
            [34, 100, 400, 34, 34]
        );
    });

    console.log('=== patterns, on the card of the simulated controller ===');
    await plugged({});
    const session = new Session({ wire: Wire, LinkClass: Link, RunnerLib: Runner });
    await session.connect();
    const ask = (cmd) => session.send(cmd, { silent: true, quiet: true });
    const list = async () => {
        const names = [];
        const n = Wire.decodeFileCount(await ask(Wire.encodeGetFileCount()));
        for (let i = 1; i <= n; i++)
            names.push(Wire.decodePatternFilename(await ask(Wire.encodeGetPatternFilename(i))));
        return names;
    };
    const names = await list();
    const infos = new Map();
    for (let i = 1; i <= names.length; i++)
        infos.set(i, Wire.decodePatternInfo(await ask(Wire.encodeGetPatternInfo(i))));
    const mode = Wire.decodeOperatingMode(await ask(Wire.encodeGetOperatingMode()));

    await test('one row per file, with its frames and levels; the old file is marked', () => {
        const r = P.rows(names, infos);
        assert.deepStrictEqual(
            r.map((x) => [x.index, x.frames, x.levels, x.old]),
            [
                [1, '20', 'GS16', false],
                [2, '16', 'GS16', false],
                [3, '4', 'GS16', true],
                [4, '8', 'GS16', false]
            ]
        );
        const none = P.rows([null], new Map())[0];
        assert.deepStrictEqual([none.label, none.frames, none.old], ['(no name)', '', false]);
    });
    await test('the facts name the stored range, or the duty of an old file', () => {
        assert.deepStrictEqual(P.facts(infos.get(2), mode), [
            '16 frames · GS16 · 2 × 10 panels',
            'stored range 2 (1/4) · ' + Math.round(infos.get(2).fileSize / 1024) + ' kB'
        ]);
        assert.match(
            P.facts(infos.get(3), mode)[1],
            /^an old file: it stores a duty \(128\) and no range/
        );
        assert.match(
            P.facts({ ...infos.get(2), frameCount: 1, fileSize: 3e6 }, null).join(),
            /^1 frame ·.* 2\.9 MB$/
        );
    });
    await test('no preview of a large file, nor while the display is on', () => {
        assert.strictEqual(P.noPreview(infos.get(1), false), '');
        assert.match(P.noPreview(infos.get(1), true), /display is on. Press All off/);
        assert.match(P.noPreview({ fileSize: P.PREVIEW_MAX_BYTES + 1 }, false), /larger than 1 MB/);
        assert.match(
            P.noPreview(null, false, 'A run is active: wait for its end.'),
            /^No preview now\. A run is active/
        );
    });
    await test('the picture has the bottom row of the arena last, and dims rows that are not driven', async () => {
        const PatParser = (await import('../js/pat-parser.js')).default;
        const quiet = console.log;
        console.log = () => {};
        let pat;
        try {
            const bytes = await session.readPatternFile(4, { timeoutMs: 60000 });
            pat = PatParser.parsePatFile(bytes.slice().buffer);
        } finally {
            console.log = quiet;
        }
        assert.strictEqual(pat.pixelRows, 80);
        const px = P.picture(pat, 0, [150, 30, 0], 40);
        assert.strictEqual(px.length, 200 * 80 * 4);
        const at = (row, col) =>
            Array.from(px.slice((row * 200 + col) * 4, (row * 200 + col) * 4 + 4));
        // Column 6 is beside the bright bar: panel row 1 has level 1, row 4 level 4.
        assert.deepStrictEqual(at(79, 6), [10, 2, 0, 255]);
        assert.deepStrictEqual(at(0, 6), [10, 2, 0, 255]); // 4 × 1/4
        assert.deepStrictEqual(at(79, 0), [150, 30, 0, 255]);
        assert.deepStrictEqual(at(0, 0), [38, 8, 0, 255]);
    });
    await test('the question names the file, and says when the numbers change', () => {
        const r = P.rows(names, infos);
        assert.match(
            P.deleteQuestion(r[1], 4),
            /pattern 2, 002_bar_4px\.pat.*cannot be undone[\s\S]*moves up/
        );
        assert.doesNotMatch(P.deleteQuestion(r[3], 4), /moves up/);
    });
    await test('after a deletion the later files have new numbers, and the selection follows its name', async () => {
        const r = Wire.decodeResponse(await ask(Wire.encodeDeletePatternFile(2)));
        assert.ok(r.ok);
        const now = await list();
        assert.deepStrictEqual(now, [names[0], names[2], names[3]]);
        assert.strictEqual(P.again(names[2], now), 2);
        assert.strictEqual(P.again(names[1], now), null);
        assert.strictEqual(P.again(null, [null, 'a']), null);
    });
    await test('a taller pattern gets the warning of the checks', () => {
        assert.strictEqual(Core.patternFit(infos.get(4), { rows: 2, cols: 10 }).fit, 'larger');
    });
    await session.disconnect();

    console.log(`\n=== Summary ===\n${passed} / ${passed + failed} checks passed`);
    process.exit(failed ? 1 : 0);
})();
