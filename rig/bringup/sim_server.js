#!/usr/bin/env node
/**
 * sim_server.js: the simulated controller of G6 Studio (js/g6-studio-sim.js), behind
 * stdin and stdout, for the bring-up script (`pixi run bringup -- --sim`).
 *
 * WHY: the bring-up is tested without an arena against the SAME simulated controller the
 * web page uses. There is one model of the controller's replies, not two.
 *
 * Bytes in: request frames as on the serial port ([len, opcode, args...], or the stream
 * frame [0x32, len_lo, len_hi, payload]). Bytes out: one reply frame per request.
 *
 * Options: one JSON object as the first argument, passed to createController():
 *   {"rows":2,"cols":10,"absent":[7],"uniform":true,"features":65535,"boardId":3}
 * and, for this server only:
 *   {"patterns":false}       leave the page's demo patterns off the card
 *   {"testPatterns":false}   leave the bring-up's test patterns off the card
 *                            (both false: an empty SD card)
 *   {"testPatterns":"10-10"} which set of rig/bringup/patterns is on the card (default "10-10")
 *
 * The card of a simulated arena holds the page's demo patterns and, after them, the test
 * patterns of the bring-up: a default simulated run shows what a prepared card looks like.
 */
'use strict';

const path = require('path');
const Sim = require(path.join(__dirname, '..', '..', 'js', 'g6-studio-sim.js'));

let opts = {};
if (process.argv[2]) {
    try {
        opts = JSON.parse(process.argv[2]);
    } catch (e) {
        process.stderr.write('sim_server: the options are not JSON: ' + e.message + '\n');
        process.exit(2);
    }
}

const rows = opts.rows || 2;
const cols = opts.cols || 10;
if (opts.patterns === false) {
    opts.patterns = [];
} else if (!Array.isArray(opts.patterns)) {
    const PatEncoder = require(path.join(__dirname, '..', '..', 'js', 'pat-encoder.js'));
    opts.patterns = Sim.defaultPatterns(PatEncoder, rows, cols);
}
if (opts.testPatterns !== false) {
    // The files are the ones the check compares the card with, read from the same folder.
    const fs = require('fs');
    const setName = typeof opts.testPatterns === 'string' ? opts.testPatterns : '10-10';
    if (!/^[A-Za-z0-9-]+$/.test(setName)) {
        process.stderr.write('sim_server: testPatterns is not the name of a pattern set\n');
        process.exit(2);
    }
    const folder = path.join(__dirname, 'patterns', setName);
    let man;
    try {
        man = JSON.parse(fs.readFileSync(path.join(folder, 'set.json'), 'utf8'));
    } catch (e) {
        process.stderr.write('sim_server: no test pattern set ' + setName + ': ' + e.message + '\n');
        process.exit(2);
    }
    for (const f of man.files) {
        opts.patterns.push({
            name: f.name,
            bytes: Uint8Array.from(fs.readFileSync(path.join(folder, 'card', f.name))),
            frames: f.frames,
            gs: man.levels,
            rows: man.rows,
            storedByte: man.range
        });
    }
}
delete opts.testPatterns;

const ctl = Sim.createController(opts);
let rx = Buffer.alloc(0);

process.stdin.on('data', (chunk) => {
    rx = Buffer.concat([rx, chunk]);
    for (;;) {
        if (rx.length < 2) return;
        let total;
        if (rx[0] === 0x32) {
            if (rx.length < 3) return;
            total = 3 + (rx[1] | (rx[2] << 8));
        } else {
            total = 1 + rx[0];
        }
        if (rx.length < total) return;
        const frame = Uint8Array.from(rx.subarray(0, total));
        rx = rx.subarray(total);
        process.stdout.write(Buffer.from(ctl.handle(frame)));
    }
});
process.stdin.on('end', () => process.exit(0));
