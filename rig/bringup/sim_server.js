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
 *   {"upMs":1000}            the controller has been up this long when the server starts
 *                            (its 1 ms samples then reach back that far; default 0)
 *
 * WHAT THIS SERVER ADDS for the display checks (rig/bringup/checks.py, section C). The page's
 * simulated controller does not model these, and that file belongs to the Studio page, so
 * they are kept here:
 *   - a trial that plays (0x08, mode 2) moves through its frames with time, and a trial with
 *     a duration ends by itself: the display goes dark and the frame position stays. A later
 *     display command takes the trial's place.
 *   - the supply current of a streamed frame follows its gray levels (the page's model counts
 *     the bytes that are not 0, so level 1 and level 15 draw the same).
 *   - 0xD5 [02 D5 flags]: bit 1 clears the panel reply counters; the reply is the summary of
 *     0xD4 with 0xD5 as its echo (firmware src/commands.h).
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
        process.stderr.write(
            'sim_server: no test pattern set ' + setName + ': ' + e.message + '\n'
        );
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

if (opts.upMs > 0) {
    // The simulated controller takes its start time from the first reading of its clock.
    let first = true;
    opts.now = () => {
        if (!first) return Date.now();
        first = false;
        return Date.now() - opts.upMs;
    };
}
const ctl = Sim.createController(opts);
const st = ctl.state;
let rx = Buffer.alloc(0);

// A trial in progress: {t0, startIndex, rate (frames per second, signed), durationMs, frames}.
let trial = null;

function tick() {
    if (!trial) return;
    if (!st.displayActive) {
        trial = null;
        return;
    }
    const end = trial.durationMs ? trial.t0 + trial.durationMs : Infinity;
    const at = Math.min(Date.now(), end);
    const n = Math.max(1, trial.frames);
    const steps = Math.trunc(((at - trial.t0) * trial.rate) / 1000);
    st.frameIndex = (((trial.startIndex + steps) % n) + n) % n;
    if (Date.now() >= end) {
        trial = null;
        ctl.handle(Uint8Array.from([0x01, 0x00])); // dark, as after all-off; the position stays
    }
}

// The share of full light of a streamed frame ("FR", number, one block per position): the mean
// level for 16-level blocks (203 bytes, 4 bits per LED), the lit LEDs for 2-level blocks.
function lightShare(payload) {
    const blocks = ctl.rows * ctl.cols;
    const block = (payload.length - 4) / blocks;
    let sum = 0;
    for (let i = 0; i < blocks; i++) {
        const at = 4 + i * block;
        for (let k = 2; k < block - 1; k++) {
            const v = payload[at + k];
            if (block === 203) sum += (v >> 4) + (v & 0x0f);
            else for (let bit = 0; bit < 8; bit++) sum += (v >> bit) & 1;
        }
    }
    return sum / (blocks * 400 * (block === 203 ? 15 : 1));
}

function answer(frame) {
    tick();
    const stream = frame[0] === 0x32 && frame.length === 3 + (frame[1] | (frame[2] << 8));
    const cmd = stream ? 0x32 : frame[1];
    if (cmd === 0xd5 && frame[0] === 2) {
        if (frame[2] & 2) {
            st.framesBefore = 0;
            if (st.runStartedAt !== null) st.runStartedAt = Date.now();
        }
        const summary = ctl.handle(Uint8Array.from([0x01, 0xd4]));
        summary[2] = 0xd5;
        return summary;
    }
    const reply = ctl.handle(frame);
    if (reply[1] !== 0) return reply; // refused: the display is as it was
    if (cmd === 0x08) {
        trial = {
            t0: Date.now(),
            startIndex: st.frameIndex,
            rate: frame[2] === 2 ? ((frame[5] | (frame[6] << 8)) << 16) >> 16 : 0,
            durationMs: (frame[11] | (frame[12] << 8)) * 10,
            frames: st.frameCount
        };
    } else if (cmd === 0x00 || cmd === 0x30 || cmd === 0xff || cmd === 0x32) {
        trial = null;
    } else if (cmd === 0x70 && trial) {
        trial.t0 = Date.now();
        trial.startIndex = st.frameIndex;
    }
    if (cmd === 0x32) st.lit = lightShare(frame.subarray(3));
    return reply;
}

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
        process.stdout.write(Buffer.from(answer(frame)));
    }
});
process.stdin.on('end', () => process.exit(0));
