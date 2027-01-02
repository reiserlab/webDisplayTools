#!/usr/bin/env node
/**
 * sim_server.js: the firmware-built simulator behind stdin and stdout, for the bring-up
 * script (`pixi run bringup -- --sim`) and its tests.
 *
 * WHY: the simulated controller is the controller firmware itself, compiled for the computer
 * (the firmware repository's `sim/`, as WebAssembly). This file holds NO model of the
 * controller: it says what is connected (panels, cables, the card), starts the firmware, and
 * passes bytes. A reply is what the firmware gives.
 *
 * Bytes in: command frames as on the serial port (host link version 2). Bytes out: the
 * firmware's reply frames. Nothing is put on or taken off here.
 *
 * WHERE THE SIMULATOR IS: `sim/arena-sim-wasm.js` of this repository (one pinned copy for
 * every tool; `sim/firmware.json` names the firmware commit). The environment variable
 * G6_ARENA_SIM_DIR names another folder, for a trial of a newer build: the file is looked for
 * in that folder, then in its `build/` (as the firmware repository's own build leaves it).
 *
 * Options: one JSON object as the first argument.
 *  What is connected (settings of the simulator, the form of its `world.txt`):
 *   {"rows":2}               rows the controller is set to drive (1 to 4; default 2)
 *   {"absent":[7]}           positions with no panel
 *   {"uniform":true}         every panel has the same firmware and tables (default: two
 *                            panel versions, as the bench arena)
 *   {"kit":"plain"}          the test kit without an AD3: Analog Out to Analog In 1, Digital IO
 *                            1 to 3, Digital IO 2 to 4
 *   {"tee":true}             a tee joins Analog In 2 to Analog Out too
 *   {"swap":true}            with the kit: the two Digital IO cables are swapped
 *   {"noCable":"d1"}         with the kit: one cable is missing ("ao", "d1" or "d2")
 *   {"aiScale":[50,1.035]}   the cable to an input: the level at the input is this offset (mV)
 *                            plus this slope times Analog Out
 *   {"join":true}            a cable joins Digital IO 1 and 2 (a cabling mistake)
 *   {"aoOn":1}               Analog Out is on this Digital IO port (a cabling mistake)
 *   {"dioHighMv":3500}       from this level on a Digital IO port reads Analog Out as high
 *   {"world":["load 95 1"]}  more settings lines, as they are, after the ones above (the last
 *                            setting of a thing counts). They are given before the firmware
 *                            starts; `host-pause` and `busy` work only while it runs and are
 *                            given after the start-up below.
 *  The card:
 *   {"patterns":false}       leave the demo patterns (patterns/g6_2x10) off the card
 *   {"testPatterns":false}   leave the bring-up's test patterns off the card
 *   {"testPatterns":"10-10"} which set of rig/bringup/patterns is on the card (default "10-10")
 *   {"card":["/a/b.pat"]}    more files for the card
 *  What was done before the script connects, each with the firmware's own commands:
 *   {"cal":"both"}           Analog In 1 and 2 were calibrated against Analog Out
 *   {"dioRoles":[1,1]}       the roles of Digital IO 1 and 2 (0 off, 1 input, 2 programmable
 *                            output, 3 frame scan; the firmware starts with [2,1])
 *   {"aoStartMv":2500}       Analog Out is at this level
 *   {"aoMode":1}             Analog Out follows the frame number
 *   {"pwmPeriodUs":1000}     a PWM of this period was set on Digital IO 3 and 4 and turned off
 *                            again: the period stays, the duty is 0, the ports are inputs
 *   {"repliesCleared":true}  the panel reply counters were cleared after the start (the
 *                            firmware checks the panels' replies while it starts)
 *   {"upMs":20000}           the controller has been up at least this long, at most 120000 (it
 *                            always has been up for 15 s: the panel checks after a start are over)
 *
 * NOT OPTIONS: anything that asks for other firmware or another board (a feature bit taken
 * away, another board id, no crash record, no SD card record, a build of fewer rows), or for
 * a state this simulator cannot be in (a crash record with a fault, a calibration that must
 * be repeated). The simulator is the firmware of today. A test that needs such a reply
 * changes the reply on the line, in its own link. This server ends with a message when it is
 * asked for one.
 *
 * A restart of the controller (the command 0x01, or its watchdog in a newer build) is not
 * simulated: the firmware stays silent after it. This server then ends with a message, so
 * that a request does not wait for nothing.
 *
 * Time: the firmware's clock follows the computer's clock. When the computer holds this
 * process up, the firmware makes the time up at once, as a controller that ran on (at most
 * 60 s: a computer that slept). Its up-time so stays with the clock of the computer.
 * A command is taken at once: for that the firmware's clock may run up to 1 ms ahead.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const { performance } = require('perf_hooks');

const ROOT = path.join(__dirname, '..', '..');
// An absolute path: require() reads a relative one from this file's folder, not from the
// working directory.
const SIM_DIR = path.resolve(process.env.G6_ARENA_SIM_DIR || path.join(ROOT, 'sim'));
const BUILD =
    [
        path.join(SIM_DIR, 'arena-sim-wasm.js'),
        path.join(SIM_DIR, 'build', 'arena-sim-wasm.js')
    ].find((f) => fs.existsSync(f)) || null;
const SPACE = 16384; // of the buffer for the firmware's bytes: more than its longest reply
const UP_MAX_MS = 120000; // the start-up runs this time before the first request is taken: it must stay short
const HEAD_START_MS = 15000; // past the panel checks after a start (3.5 s and about 9 s)
const CATCH_UP_MS = 60000;
const ANSWER_STEP_US = 100;
const ANSWER_STEPS = 10;
const AHEAD_MS = 1;
const DRAIN_MS = 1500; // after the end of the input; the bring-up's link waits 2 s for this process

function die(text) {
    process.stderr.write('sim_server: ' + text + '\n');
    process.exit(2);
}

let o = {};
if (process.argv[2]) {
    try {
        o = JSON.parse(process.argv[2]);
    } catch (e) {
        die('the options are not JSON: ' + e.message);
    }
}
if (o === null || typeof o !== 'object' || Array.isArray(o))
    die('the options must be one JSON object');

// prettier-ignore
const OPTIONS = [
    'rows', 'absent', 'uniform', 'kit', 'tee', 'swap', 'noCable', 'aiScale', 'join', 'aoOn',
    'dioHighMv', 'world', 'patterns', 'testPatterns', 'card', 'cal', 'dioRoles', 'aoStartMv', 'repliesCleared',
    'aoMode', 'pwmPeriodUs', 'upMs'
];
// prettier-ignore
const OTHER_FIRMWARE = ['features', 'boardId', 'buildRows', 'crash', 'sdCard', 'framedLink', 'cols', 'allOnRange', 'calFlags', 'calRepeat'];
for (const k of Object.keys(o)) {
    if (OTHER_FIRMWARE.includes(k)) {
        die(
            `"${k}" asks for other firmware, another board, or a state the simulator cannot be in. The simulated controller is the firmware itself. ` +
                'Change the reply on the line, in the test.'
        );
    }
    if (!OPTIONS.includes(k))
        die(`"${k}" is no option of this server (see the head of sim_server.js)`);
}
const isInt = (v, lo, hi) => Number.isInteger(v) && v >= lo && v <= hi;
const bad = (test, text) => {
    if (test) die(text);
};
for (const k of ['uniform', 'tee', 'swap', 'join', 'patterns', 'repliesCleared'])
    bad(o[k] !== undefined && typeof o[k] !== 'boolean', `${k} must be true or false`);
bad(
    o.testPatterns !== undefined && o.testPatterns !== false && typeof o.testPatterns !== 'string',
    'testPatterns must be false or the name of a pattern set'
);
bad(o.aoMode !== undefined && o.aoMode !== 0 && o.aoMode !== 1, 'aoMode must be 0 or 1');
const rows = o.rows === undefined ? 2 : o.rows;
bad(![1, 2, 3, 4].includes(rows), 'rows must be 1 to 4');
const positions = rows * 10;
bad(
    o.absent !== undefined && !(Array.isArray(o.absent) && o.absent.every((p) => isInt(p, 1, 40))),
    'absent must be a list of positions, each 1 to 40'
);
bad(o.kit !== undefined && o.kit !== 'plain', 'kit must be "plain"');
bad(
    o.noCable !== undefined && !['ao', 'd1', 'd2'].includes(o.noCable),
    'noCable must be "ao", "d1" or "d2"'
);
bad(
    o.aiScale !== undefined &&
        !(
            Array.isArray(o.aiScale) &&
            o.aiScale.length === 2 &&
            o.aiScale.every((v) => typeof v === 'number' && isFinite(v))
        ),
    'aiScale must be two numbers: offset in mV, slope'
);
bad(o.aoOn !== undefined && !isInt(o.aoOn, 1, 4), 'aoOn must be a Digital IO port, 1 to 4');
bad(o.dioHighMv !== undefined && !isInt(o.dioHighMv, 0, 10000), 'dioHighMv must be a level in mV');
bad(
    o.world !== undefined &&
        !(
            Array.isArray(o.world) &&
            o.world.every((l) => typeof l === 'string' && !/[\r\n]/.test(l))
        ),
    'world must be a list of settings lines'
);
bad(
    o.card !== undefined && !(Array.isArray(o.card) && o.card.every((f) => typeof f === 'string')),
    'card must be a list of files'
);
bad(
    o.cal !== undefined && o.cal !== 'both' && o.cal !== 'none',
    'cal must be "both" or "none" (a calibration that must be repeated is not simulated)'
);
bad(
    o.dioRoles !== undefined &&
        !(
            Array.isArray(o.dioRoles) &&
            o.dioRoles.length === 2 &&
            o.dioRoles.every((r) => isInt(r, 0, 3))
        ),
    'dioRoles must be two roles, each 0 to 3'
);
bad(o.aoStartMv !== undefined && !isInt(o.aoStartMv, 0, 5000), 'aoStartMv must be 0 to 5000');
bad(
    o.pwmPeriodUs !== undefined && !isInt(o.pwmPeriodUs, 1, 0xffffff),
    'pwmPeriodUs must be a period in microseconds'
);
bad(
    o.upMs !== undefined && !(typeof o.upMs === 'number' && o.upMs >= 0 && o.upMs <= UP_MAX_MS),
    `upMs must be 0 to ${UP_MAX_MS}`
);

// ---- what is connected: lines of the simulator's settings ----
const lines = [
    `rows ${rows}`,
    `panel 1-${positions} present`,
    'reference 0b0b0005',
    // all panels at full level draw 4200 mA, whatever their number: every arena fits the supply
    `supply 180 60 ${4200 / positions}`,
    'led 2',
    'noise 3',
    'load 5 1' // the simulator measures no load: it reports what this line says
];
if (!o.uniform)
    lines.push(
        `panel ${positions / 2 + 1}-${positions} firmware 0a11ce04 windows 3200,4500,10200,29900`
    );
for (let p = 1; p <= positions; p++) lines.push(`panel ${p} temp ${31 + (p % 7) * 0.6}`);
for (const p of o.absent || []) if (p <= positions) lines.push(`panel ${p} absent`);
const kit = o.kit === 'plain';
const [offset, slope] = o.aiScale || [0, 1];
const cables = [];
cables.push(kit && o.noCable !== 'ao' ? `cable ao ai1 ${offset} ${slope}` : 'input ai1 40');
cables.push(o.tee && o.noCable !== 'ao' ? `cable ao ai2 ${offset} ${slope}` : 'input ai2 40');
if (kit) {
    // prettier-ignore
    for (const [a, b] of o.swap ? [[1, 4], [2, 3]] : [[1, 3], [2, 4]]) {
        // a connector takes one cable
        if (o.noCable !== 'd' + a && ![a, b].includes(o.aoOn)) cables.push(`cable dio${a} dio${b}`);
    }
}
if (o.join) cables.push('cable dio1 dio2');
if (o.aoOn) cables.push(`cable ao dio${o.aoOn}`);
if (o.dioHighMv !== undefined) cables.push(`dio-high ${o.dioHighMv}`);

// ---- the card ----
const card = [];
const addFile = (file) => {
    const name = path.basename(file);
    // The card has one folder: a second file of a name would take the place of the first.
    bad(
        card.some((f) => f.name.toLowerCase() === name.toLowerCase()),
        `two files for the card have the name ${name}`
    );
    bad(!fs.statSync(file).isFile(), `${file} is not a file`);
    card.push({ name, bytes: fs.readFileSync(file) });
};
try {
    if (o.patterns !== false) {
        const folder = path.join(ROOT, 'patterns', 'g6_2x10', 'patterns');
        for (const name of fs.readdirSync(folder).sort())
            if (name.endsWith('.pat')) addFile(path.join(folder, name));
    }
    if (o.testPatterns !== false) {
        const setName = typeof o.testPatterns === 'string' ? o.testPatterns : '10-10';
        bad(!/^[A-Za-z0-9-]+$/.test(setName), 'testPatterns is not the name of a pattern set');
        const folder = path.join(__dirname, 'patterns', setName);
        let man;
        try {
            man = JSON.parse(fs.readFileSync(path.join(folder, 'set.json'), 'utf8'));
        } catch (e) {
            die('no test pattern set ' + setName + ': ' + e.message);
        }
        // The files are the ones the check compares the card with, read from the same folder.
        for (const f of man.files) addFile(path.join(folder, 'card', f.name));
    }
    for (const f of o.card || []) addFile(f);
} catch (e) {
    die('a file for the card cannot be read: ' + e.message);
}

if (!BUILD) {
    die(
        `the firmware-built simulator is not there (no arena-sim-wasm.js in ${SIM_DIR} or its build/). ` +
            "It comes with the repository's sim/ folder; G6_ARENA_SIM_DIR names another folder."
    );
}
// Settings that work only while the firmware runs; every other line is given before its start
// (`rows`, `card` and `power no-chip` work only then, and a supply has made its offer by the
// time the script connects).
const RUN_ONLY = /^\s*(host-pause|busy)\b/;
const world = o.world || [];
const before = [...lines, ...cables, ...world.filter((l) => !RUN_ONLY.test(l))];

require(BUILD)().then((m) => {
    const buf = m._malloc(SPACE);
    const put = (bytes) => {
        const at = m._malloc(bytes.length || 1);
        m.HEAPU8.set(bytes, at);
        return at;
    };
    const setting = (line) => {
        const at = m.stringToNewUTF8(line);
        const err = m.UTF8ToString(m._sim_setting(at));
        m._free(at);
        if (err) die(`the simulator refuses the setting "${line}": ${err}`);
    };
    // One command of the start-up, past the serial line: the options are not met when the
    // firmware refuses it.
    const must = (...request) => {
        const at = put(request);
        const n = m._sim_command(at, request.length, buf, SPACE);
        m._free(at);
        const reply = m.HEAPU8.slice(buf, buf + n);
        if (!n || reply[0] !== 0) {
            die(
                `the firmware refuses the start-up command 0x${request[0].toString(16)}: ` +
                    (n ? Buffer.from(reply.subarray(1)).toString('latin1') : 'no reply')
            );
        }
    };
    const le16 = (v) => [v & 255, (v >> 8) & 255];

    for (const line of before) setting(line);
    for (const f of card) {
        const at = put(f.bytes);
        const name = m.stringToNewUTF8(f.name);
        m._sim_card_file(name, at, f.bytes.length);
        m._free(name);
        m._free(at);
    }
    m._sim_begin();
    m._sim_step(Math.max(HEAD_START_MS, o.upMs || 0) * 1000);

    if (o.cal === 'both') {
        // Both analog inputs calibrated against Analog Out, by the firmware's own commands, on
        // cables without an offset; then what the options connect to the two inputs again.
        for (const l of ['cable ao ai1', 'cable ao ai2', 'noise 0']) setting(l);
        // prettier-ignore
        for (const [action, mv] of [[0, 0], [1, 5000]]) {
            must(0xa0, ...le16(mv));
            m._sim_step(50000);
            for (const ch of [1, 2]) must(0xa6, ch, action, ...le16(mv));
        }
        for (const ch of [1, 2]) must(0xa6, ch, 3, 0, 0, 0, 0, 3);
        must(0xa0, 0, 0);
        // Each input and the noise have one setting, the last one given: all of them again.
        for (const l of before)
            if (/^\s*(cable\s+ao\s+ai|input\s+ai|unplug\s+ai|noise\b)/.test(l)) setting(l);
    }
    if (o.repliesCleared) must(0xd5, 0x03); // the check stays on (bit 0), the counters are cleared (bit 1)
    if (o.dioRoles) o.dioRoles.forEach((role, i) => must(0xac, i + 1, role));
    if (o.aoStartMv) must(0xa0, ...le16(o.aoStartMv));
    if (o.aoMode) must(0xa3, 1);
    if (o.pwmPeriodUs) {
        must(0xae, 1, 0);
        must(0x92, 3, 0, 0, ...le16(o.pwmPeriodUs), ...le16(o.pwmPeriodUs >>> 16));
        must(0xae, 0, 0);
    }
    for (const line of world) if (RUN_ONLY.test(line)) setting(line);

    // ---- bytes in, time, bytes out ----
    let start = performance.now();
    const from = m._sim_us();
    let last = Date.now(); // of the last bytes in or out
    let over = false; // the controller was restarted: this server is ending
    let inbox = Buffer.alloc(0); // bytes of the host that the firmware has no room for yet
    // A build that can say how much its USB buffer takes gets no more than that at once (the
    // rest waits, as a write on the serial port would). A build that cannot takes all.
    const room = () => (m._sim_room ? m._sim_room() : inbox.length);
    // A restart shows in one of two ways, by the build.
    const restarted = () =>
        m._sim_quiet() === 3 || (m._sim_restart_due ? m._sim_restart_due() !== 0 : false);
    function give() {
        const n = Math.min(inbox.length, room());
        if (!n) return;
        const at = put(inbox.subarray(0, n));
        m._sim_write(at, n);
        m._free(at);
        inbox = inbox.subarray(n);
    }
    function take() {
        for (let n; (n = m._sim_read(buf, SPACE)) > 0; ) {
            last = Date.now();
            process.stdout.write(Buffer.from(m.HEAPU8.slice(buf, buf + n)));
        }
        if (!over && restarted()) {
            over = true;
            process.stdout.end(() =>
                die(
                    'the controller restarted (the command 0x01, or its watchdog). A restart is not simulated.'
                )
            );
        }
    }
    const ahead = () => (m._sim_us() - from) / 1000 - (performance.now() - start); // ms
    function pump() {
        let behind = -ahead();
        if (behind > CATCH_UP_MS) {
            start += behind - CATCH_UP_MS;
            behind = CATCH_UP_MS;
        }
        if (behind > 0) m._sim_step(Math.round(behind * 1000));
        give();
        take();
    }
    process.stdin.on('data', (b) => {
        pump(); // the firmware gets the bytes at the time of now, not at the time of the last pass
        last = Date.now();
        inbox = inbox.length ? Buffer.concat([inbox, b]) : b;
        give();
        // The firmware takes the command now and answers: its clock runs up to 1 ms ahead of
        // the computer's for that, and waits there. Without this a reply would wait for the
        // next pass of the timer, and a read of the lines would take four times as long.
        for (let i = 0; i < ANSWER_STEPS && m._sim_quiet() === 0 && ahead() < AHEAD_MS; i++) {
            m._sim_step(ANSWER_STEP_US);
            give();
            take();
        }
    });
    process.stdin.on('end', () => {
        const ended = Date.now(); // the replies under way come first
        setInterval(() => {
            const quiet = Date.now() - Math.max(last, ended);
            const state = inbox.length ? 0 : m._sim_quiet(); // 2: nothing is under way
            if (state === 2 ? quiet > 50 : quiet > DRAIN_MS) {
                if (state !== 2) {
                    process.stderr.write(
                        'sim_server: the input ended ' +
                            (state === 1
                                ? 'inside a frame'
                                : 'while the firmware was still at work') +
                            '\n'
                    );
                }
                process.stdout.end(() => process.exit(state === 2 ? 0 : 1));
            }
        }, 20);
    });
    setInterval(pump, 1);
});
