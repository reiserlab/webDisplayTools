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
 *   {"patterns":false}   start with an empty SD card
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
