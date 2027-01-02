#!/usr/bin/env node
/**
 * g6_studio.html as text: what it loads, its looks, its help, and that the wiring it took
 * over from Arena Studio is still there. What the page DOES is checked in a browser:
 * tests/test-g6-studio-smoke.py.
 */
'use strict';
const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');

const ROOT = path.join(__dirname, '..');
const read = (f) => fs.readFileSync(path.join(ROOT, f), 'utf8');
const page = read('g6_studio.html');
const sheet = read('css/g6-studio.css');
const tools = fs
    .readdirSync(path.join(ROOT, 'js/g6/tools'))
    .map((f) => read('js/g6/tools/' + f))
    .join('\n');
const styles = (page.match(/<style>[\s\S]*?<\/style>/g) || []).join('\n') + sheet;

let total = 0;
let failures = 0;
function check(name, ok, detail) {
    total++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${ok || !detail ? '' : ': ' + detail}`);
    if (!ok) failures++;
}

console.log('=== what it loads ===');
const scripts = Array.from(page.matchAll(/<script src="([^"?]+)[^"]*"/g), (m) => m[1]);
const OLD = ['arena-wire-g6', 'arena-link', 'arena-session', 'arena-runner-g6'];
check('none of the old stack', !scripts.some((s) => OLD.some((o) => s.includes(o + '.js'))));
for (const f of [
    'wire',
    'link',
    'session',
    'runner',
    'checks',
    'run-record',
    'status-row',
    'studio-bench',
    'tools/rail',
    'tools/patterns'
])
    check('js/g6/' + f + '.js', scripts.includes('js/g6/' + f + '.js'));
const missing = scripts.filter(
    (s) => !/^https?:/.test(s) && !fs.existsSync(path.join(ROOT, s)) && !s.includes("'")
);
check('every script exists', !missing.length, missing.join(' '));
const fonts = Array.from(sheet.matchAll(/url\(["']?([^"')]+)/g), (m) => m[1]);
check(
    'the fonts come from the repository, with their licenses',
    fonts.length >= 4 &&
        fonts.every((f) => fs.existsSync(path.join(ROOT, 'css', f))) &&
        fs.readdirSync(path.join(ROOT, 'css/fonts')).filter((f) => /OFL/i.test(f)).length === 2 &&
        !/fonts\.g(oogleapis|static)\.com/.test(page + sheet)
);

console.log('=== a run ===');
const fn = (head) => {
    const at = page.indexOf('\n' + head); // at the start of a line: a function of the module
    return at < 0 ? '' : page.slice(at, page.indexOf('\n}\n', at) + 1);
};
check(
    'every Stop of the page is the one that also cancels a run in preparation',
    !/session\.stop\(\)/.test(page)
);
check(
    'a run sets up the runtime variables of its protocol',
    /Studio\.prepareRuntimeControls\(runId\)/.test(fn('function startRunLog('))
);
check(
    'a run reads the controller before it is planned, and holds it',
    /bench\.hold\([\s\S]*bench\.run\.prepare\(\)[\s\S]*makePlan\([\s\S]*start: true/.test(
        fn('async function startRun(')
    )
);
const called = Array.from(page.matchAll(/\bStudio\.(onRun\w+|bench\.\w+)\(/g), (m) => m[1]);
const bench = read('js/g6/studio-bench.js');
const api = bench.slice(bench.indexOf('Studio.bench = {'));
check(
    'what it calls exists',
    [...new Set(called)].every((n) =>
        n.startsWith('bench.')
            ? new RegExp('\\b' + n.slice(6) + '\\b').test(api)
            : page.includes('Studio.' + n + ' = ')
    ),
    called.join(' ')
);

console.log('=== its own names in the browser ===');
// Arena Studio and G6 Studio share one origin, and must not share settings or tabs.
const keys = Array.from(
    (page + tools).matchAll(/(?:(?:local|session)Storage\.\w+Item\(|KEY = )'([^']+)'/g),
    (m) => m[1]
);
const foreign = [...new Set(keys)].filter((k) => !k.startsWith('g6studio_'));
check(
    'every storage key has the prefix g6studio_',
    keys.length > 10 && !foreign.length,
    foreign.join(' ')
);
check(
    'its own window name',
    page.includes("tierName('g6-studio')") && !page.includes("'arena-studio'")
);

console.log('=== what was cut stays out ===');
for (const [what, re] of [
    ['the soak', /fmSoak|runSoak/],
    ['the Alt look', /alt-studio|studio-alt|data-alt/i],
    ['"Open demo…"', /fmOpenDemo/],
    ['the log format select', /fmLogLevel/],
    ['"Turn off LED"', /btnLedOff|TURN OFF LED/i],
    ['the 1x12of18 bench rig', /(?<!NOT_G6_STUDIO_RIGS = \[')g6_1x12of18/],
    ['the panel-mode commands', /encodeSetPanelMode|encodeSetPanelDisplay/],
    ['the duty of a trial', /encode\w*Duty/]
])
    check(what, !re.test(page + read('js/g6/studio-bench.js') + tools));

console.log('=== ids ===');
const ids = Array.from(page.matchAll(/\bid="([\w-]+)"/g), (m) => m[1]);
const twice = ids.filter((v, i) => ids.indexOf(v) !== i);
check('no id twice', !twice.length, twice.join(' '));
// Made by a script when it runs.
const MADE = new Set(
    Array.from(
        (
            page +
            scripts
                .filter((s) => fs.existsSync(path.join(ROOT, s)))
                .map(read)
                .join('\n')
        ).matchAll(/\.id ?= ?'([\w-]+)'|id="([\w-]+)"/g),
        (m) => m[1] || m[2]
    )
);
const asked = new Set(
    Array.from(
        (page + read('js/g6/studio-bench.js') + tools).matchAll(
            /(?:\$|getElementById)\('([\w-]+)'\)/g
        ),
        (m) => m[1]
    )
);
const gone = [...asked].filter((i) => !MADE.has(i));
check('every id the scripts ask for exists', asked.size > 100 && !gone.length, gone.join(' '));

console.log('=== the ? help ===');
const help = page.slice(
    page.indexOf('var HELP = {'),
    page.indexOf('\n  };', page.indexOf('var HELP = {'))
);
const helpKeys = Array.from(help.matchAll(/^ {4}'((?:[^'\\]|\\.)+)':/gm), (m) => m[1]);
const classes = new Set(
    Array.from(page.matchAll(/\bclass="([^"]+)"/g)).flatMap((m) => m[1].split(/\s+/))
);
const matchesNothing = helpKeys.filter((k) =>
    k.split(',').every((one) => {
        const names = one.match(/#[\w-]+|\.[\w-]+/g) || [];
        const attr = one.match(/\[([\w-]+)="([^"]+)"\]/);
        return (
            !names.length ||
            !names.every((n) =>
                n[0] === '#' ? ids.includes(n.slice(1)) : classes.has(n.slice(1))
            ) ||
            (attr && !page.includes(attr[1] + '="' + attr[2] + '"'))
        );
    })
);
check('there is help for the page', helpKeys.length > 50, String(helpKeys.length));
check('each help text belongs to an element', !matchesNothing.length, matchesNothing.join(' | '));
const buttons = Array.from(page.matchAll(/<button\b[^>]*>/g), (m) => m[0]);
const noTip = buttons.filter(
    (b) =>
        !/title=/.test(b) &&
        !helpKeys.some((k) => k.includes('#' + (b.match(/id="([\w-]+)"/) || [])[1]))
);
console.log('  note  buttons without a tooltip or help: ' + noTip.length);

console.log('=== the looks ===');
const used = new Set(
    Array.from((page + sheet).matchAll(/(?:var\(\s*|\b(?:read|tint)\(')(--[\w-]+)/g), (m) => m[1])
);
const defined = new Set(Array.from((page + sheet).matchAll(/(--[\w-]+)\s*:/g), (m) => m[1]));
const undef = [...used].filter((v) => !defined.has(v));
check('every token used is defined', !undef.length, undef.join(' '));
function block(sel) {
    const a = page.indexOf(sel);
    const out = {};
    for (const m of page.slice(a, page.indexOf('\n  }', a)).matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g))
        out[m[1]] = m[2].trim();
    return out;
}
const looks = { dark: block(':root{') };
for (const t of ['light', 'night'])
    looks[t] = Object.assign({}, looks.dark, block(':root[data-ui-theme="' + t + '"]{'));
const options = (page.match(/<select id="uiTheme"[\s\S]*?<\/select>/) || [''])[0];
check(
    'three: Standard, Light, Night',
    (options.match(/<option/g) || []).length === 3 &&
        ['dark">Standard', 'light">Light', 'night">Night'].every((o) => options.includes(o))
);
check(
    'the look is set before the page is drawn',
    page.indexOf("localStorage.getItem('g6studio_ui_theme')") < page.indexOf('<body')
);
const DESIGN = {
    '--bg': '#171b1e',
    '--surface': '#20262b',
    '--border': '#343b40',
    '--text': '#e5e9ed',
    '--dim': '#aab5bc',
    '--accent': '#85b99a',
    '--hover': '#a4ceb3',
    '--warn': '#ff9800'
};
const offDesign = Object.keys(DESIGN).filter(
    (k) => (looks.dark[k] || '').toLowerCase() !== DESIGN[k]
);
check(
    'Standard has the colors of the design',
    !offDesign.length,
    offDesign.map((k) => k + ' ' + looks.dark[k]).join(' ')
);

// WCAG 2 contrast. A token that is not an opaque #color is an error, not a pass.
const lum = (hex) => {
    const m = /^#([0-9a-f]{6})$/i.exec(hex);
    if (!m) throw new Error('not #rrggbb: ' + hex);
    const [r, g, b] = [0, 2, 4]
        .map((i) => parseInt(m[1].slice(i, i + 2), 16) / 255)
        .map((v) => (v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4)));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const ratio = (a, b) => {
    const [x, y] = [lum(a), lum(b)];
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
};
const PAIRS = [
    ['--text', '--bg', 4.5],
    ['--text', '--surface', 4.5],
    ['--dim', '--surface', 4.5],
    ['--dim', '--bg', 4.5],
    ['--accent', '--surface', 4.5],
    ['--accent', '--bg', 4.5],
    ['--on-accent', '--accent', 4.5],
    ['--warn', '--surface', 4.5],
    ['--warn', '--bg', 4.5],
    ['--danger', '--surface', 4.5],
    ['--on-danger', '--danger', 4.5],
    ['--focus', '--bg', 3],
    ['--edge', '--surface', 3]
];
for (const t of Object.keys(looks)) {
    const low = [];
    for (const [fg, bg, need] of PAIRS) {
        try {
            const r = ratio(looks[t][fg], looks[t][bg]);
            if (!(r >= need)) low.push(fg + ' on ' + bg + ' ' + r.toFixed(2));
        } catch (e) {
            low.push(fg + ' on ' + bg + ' ' + e.message);
        }
    }
    check('contrast of ' + t, !low.length, low.join('; '));
}
check('no color of the old page in the style sheet', !/#(1a1f26|0f1419|00e676)\b/i.test(styles));

console.log('=== the checks that Arena Studio has too, on this page ===');
for (const t of ['replay', 'preview-sources', 'remote-control', 'github', 'runtime-vars']) {
    const r = spawnSync(
        process.execPath,
        [...process.execArgv, path.join(__dirname, 'test-studio-' + t + '.js')],
        {
            cwd: ROOT,
            encoding: 'utf8',
            env: Object.assign({}, process.env, { STUDIO_PAGE: 'g6_studio.html' })
        }
    );
    const bad = (r.stdout || '').split('\n').filter((l) => /FAIL {2}/.test(l));
    check(
        'test-studio-' + t + '.js',
        r.status === 0,
        bad.join(' | ') || (r.stderr || '').slice(-400)
    );
}

console.log(`\n=== Summary ===\n${total - failures} / ${total} checks passed`);
process.exit(failures ? 1 : 0);
