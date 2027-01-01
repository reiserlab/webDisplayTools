#!/usr/bin/env node
/**
 * sim_server.js: the simulated controller of G6 Studio (js/g6-studio-sim.js), behind
 * stdin and stdout, for the bring-up script (`pixi run bringup -- --sim`).
 *
 * WHY: the bring-up is tested without an arena against the SAME simulated controller the
 * web page uses. There is one model of the controller's replies, not two.
 *
 * Bytes in: command frames as on the serial port (host link version 2: marker F5, length,
 * request number, opcode, arguments, check sum; F5 and F6 behind the marker are escaped).
 * Bytes out: one reply frame per command, with the command's request number. The frame is
 * put on and taken off at the end of this file ("THE FRAME"). Between there and the page's
 * model a command and a reply have the form the model speaks: [len, opcode, args...] (the
 * stream frame: [0x32, len_lo, len_hi, payload]) and [len, status, echo, payload...].
 *
 * Options: one JSON object as the first argument, passed to createController():
 *   {"rows":2,"cols":10,"absent":[7],"uniform":true,"features":65535,"boardId":3}
 *   {"dioRoles":[1,1]}       the roles of Digital IO 1 and 2 at the start (0 off, 1 input,
 *                            2 programmable output, 3 frame scan). The model's default is
 *                            [2,1], as the firmware starts: Digital IO 1 a programmable
 *                            output (low), Digital IO 2 the trigger input. This server
 *                            refuses values that are not roles (the model would cut them
 *                            to 2 bits).
 * and, for this server only:
 *   {"patterns":false}       leave the page's demo patterns off the card
 *   {"testPatterns":false}   leave the bring-up's test patterns off the card
 *                            (both false: an empty SD card)
 *   {"testPatterns":"10-10"} which set of rig/bringup/patterns is on the card (default "10-10")
 *   {"upMs":1000}            the controller has been up this long when the server starts
 *                            (its 1 ms samples then reach back that far; default 0)
 *   {"kit":"plain"}          the test kit without an AD3 is connected: Analog Out to Analog In 1,
 *                            Digital IO 1 to 3, Digital IO 2 to 4 (see "THE KIT" below)
 *   {"tee":true}             with the kit: a tee joins Analog In 2 to Analog Out too
 *   {"swap":true}            with the kit: the two Digital IO cables are swapped
 *   {"noCable":"d1"}         with the kit: one cable is missing ("ao", "d1" or "d2")
 *   {"aoMode":1}             Analog Out follows the frame number when the server starts
 *   {"cal":"both"}           a calibration of Analog In 1 and 2 is stored ("ch2-repeat": and
 *                            the one of Analog In 2 must be repeated; default: none stored)
 *   {"aiScale":[151,1.046]}  with the kit: an input that carries Analog Out reads this offset
 *                            (mV) plus this slope times the output (default: the output itself)
 *   {"crash":true}           the firmware gives the crash record ("fault": and it holds one)
 *   {"sdCard":false}         the firmware does not give the SD card record
 *   {"framedLink":false}     the feature list does not name the frame (bit 20)
 *
 * WHAT THIS SERVER CHANGES for every reply: the panel inventory (0xD0, 0xD1) goes out in the
 * firmware's pages of 32 panels. The page's model gives every panel in one record, which for
 * 40 positions is a longer frame than the firmware's reply buffer holds; the Python library
 * (arena_interface) does not take such a frame for a reply. A reply that is still longer than
 * the firmware's limit ends the server with a message.
 * Two more changes come with the frame (see "THE FRAME" at the end): the feature list of
 * 0xC2 names it (bit 20), and a block of a file (0x8C) is asked for with a length of 2 bytes
 * and holds up to 4096 bytes, as in the firmware that speaks the frame. The page's model
 * takes a length of 1 byte and gives 184 bytes; a block is put together from its pieces.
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
 * THE KIT, and what else the checks of the kit need (rig/bringup/checks.py, sections E to G):
 *   - with {"kit":"plain"} an input reads the output at the other end of its cable: Digital IO
 *     3 and 4 as inputs read Digital IO 1 and 2 as outputs, and the other way round, PWM
 *     included. An input with no driven output on its cable reads low. Analog In 2 reads
 *     Analog Out over a tee, or a steady 40 mV (a light sensor in the dark).
 *   - PWM on Digital IO 3 and 4 counts its periods.
 *   - 0xA0 is refused while Analog Out follows the frame number, as in the firmware.
 *   - 0xA7 (calibration record of Analog In), 0xCC (crash record) and 0xCD (SD card record).
 *
 * The card of a simulated arena holds the page's demo patterns and, after them, the test
 * patterns of the bring-up: a default simulated run shows what a prepared card looks like.
 */
'use strict';

const path = require('path');
const { performance } = require('perf_hooks');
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
const kit = opts.kit === 'plain';
const tee = kit && !!opts.tee;
const cal = opts.cal || null;
const crash = opts.crash || false;
const sdCard = opts.sdCard !== false;
const startAoMode = opts.aoMode ? 1 : 0;
const noCable = opts.noCable || '';
const swap = !!opts.swap;
const aiScale = opts.aiScale || [0, 1];
const join = !!opts.join; // the two Digital IO lines of the kit are joined: each input sees both outputs
const aoStartMv = opts.aoStartMv || 0; // Analog Out as another program left it
// The start roles of Digital IO 1 and 2 are the model's (Sim.createController, opts.dioRoles).
if (
    opts.dioRoles !== undefined &&
    (!Array.isArray(opts.dioRoles) ||
        opts.dioRoles.length !== 2 ||
        !opts.dioRoles.every((r) => Number.isInteger(r) && r >= 0 && r <= 3))
) {
    process.stderr.write('sim_server: dioRoles must be two roles, each 0 to 3\n');
    process.exit(2);
}
const pwmStartUs = opts.pwmPeriodUs || 0;
const aoOn = opts.aoOn || 0; // Analog Out is connected to this Digital IO port (1 to 4) by mistake
const dioHighMv = opts.dioHighMv || 2000; // a Digital IO input reads high above this (5 V logic is sure from 3500 on)
for (const k of [
    'kit',
    'tee',
    'swap',
    'noCable',
    'aoMode',
    'cal',
    'crash',
    'sdCard',
    'aiScale',
    'join',
    'aoStartMv',
    'pwmPeriodUs',
    'aoOn',
    'dioHighMv'
])
    delete opts[k];
const ctl = Sim.createController(opts);
const st = ctl.state;
st.aoMode = startAoMode;
st.aoMv = aoStartMv;
if (pwmStartUs) st.pwmPeriodUs = pwmStartUs;

// Analog Out over time. A 1 ms sample of Analog In is of the moment it was taken: a window
// that is read right after Analog Out changed still holds samples of the level before.
const aoLog = [{ t: -Infinity, mv: st.aoMv }];
function aoNote() {
    if (st.aoMv !== aoLog[aoLog.length - 1].mv) aoLog.push({ t: performance.now(), mv: st.aoMv });
}
function aoAt(t) {
    for (let i = aoLog.length - 1; i > 0; i--) if (aoLog[i].t <= t) return aoLog[i].mv;
    return aoLog[0].mv;
}

// PWM on Digital IO 3 and 4: when it started, and the periods counted before that.
const pwm = { t0: null, periods: 0 };
function pwmRunning() {
    return st.d34Mode === 1 && (st.pwmDuty[0] > 0 || st.pwmDuty[1] > 0);
}
function pwmSince() {
    return pwm.t0 === null ? 0 : ((performance.now() - pwm.t0) * 1000) / st.pwmPeriodUs;
}
// What the firmware turns off before a scan of the panels (0xD0): what Stop turns off.
function outputsOff() {
    st.aoMv = 0;
    for (let i = 0; i < 2; i++) if (st.dioRole[i] === 2) st.dioLevel[i] = 0;
    st.d34Level = [0, 0];
    st.pwmDuty = [0, 0];
}
function pwmTrack(before) {
    // call after a command: `before` = { running, periodUs } as they were
    const running = pwmRunning();
    if (before.running && (!running || before.periodUs !== st.pwmPeriodUs)) {
        pwm.periods += Math.floor(((performance.now() - pwm.t0) * 1000) / before.periodUs);
        pwm.t0 = running ? performance.now() : null;
    } else if (!before.running && running) {
        pwm.t0 = performance.now();
    }
}
function pwmLevel(i) {
    if (st.pwmDuty[i] >= 1000) return 1;
    return pwmSince() % 1 < st.pwmDuty[i] / 1000 ? 1 : 0;
}
// The level an output puts on its connector, or null when the port does not drive.
function out12(i) {
    return st.dioRole[i] === 2
        ? st.dioLevel[i]
        : st.dioRole[i] === 3
          ? st.displayActive
              ? 1
              : 0
          : null;
}
function out34(i) {
    if (st.d34Mode !== 1) return null;
    return st.pwmDuty[i] > 0 ? pwmLevel(i) : st.d34Level[i];
}
// The far end of the cable on Digital IO 1/2 (i = 0|1) is Digital IO 3/4, and the other way.
// The level on the cable of port i, given the function of the outputs at its other end.
function lineLevel(out, i) {
    if (join) {
        const a = out(0);
        const b = out(1);
        return a === null && b === null ? null : (a || 0) | (b || 0);
    }
    return far(i) < 0 ? null : out(far(i));
}
function far(i) {
    if (noCable === 'd1' && (swap ? 1 - i : i) === 0) return -1;
    if (noCable === 'd2' && (swap ? 1 - i : i) === 1) return -1;
    return swap ? 1 - i : i;
}
function le16(v) {
    return [v & 0xff, (v >> 8) & 0xff];
}
function le32(v) {
    return [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
}
function frameOf(cmd, status, body) {
    const text = typeof body === 'string' ? Array.from(Buffer.from(body, 'ascii')) : body;
    return Uint8Array.from([2 + text.length, status, cmd, ...text]);
}
function calRecord() {
    const p = new Array(34).fill(0);
    p[0] = 2;
    p[1] = 12;
    if (cal) {
        p[3] = 0x01 | (cal === 'ch2-repeat' ? 0x40 : 0);
        const zero = (10000 / 19800) * 4095;
        const perCount = 19800 / 4095;
        for (let i = 0; i < 2; i++) {
            const o = 4 + 15 * i;
            p[o] = 3; // Analog Out, commanded values
            const a = Math.round(zero * 16);
            const b = Math.round((zero + 5000 / perCount) * 16);
            p.splice(o + 1, 2, ...le16(a));
            p.splice(o + 3, 2, ...le16(0));
            p.splice(o + 5, 2, ...le16(b));
            p.splice(o + 7, 2, ...le16(5000));
            p.splice(o + 11, 4, ...le32(1798675200)); // 2026-12-31
        }
    }
    return p;
}
function crashRecord() {
    const p = new Array(128).fill(0);
    if (crash === 'fault') {
        p.splice(0, 4, ...le32(11));
        p.splice(4, 4, ...le32(3)); // HardFault
        p.splice(24, 4, ...le32(0x6000abcd));
    }
    return p;
}
function sdRecord() {
    const p = new Array(30).fill(0);
    p[0] = 1;
    p[1] = 0x07;
    p[2] = 3;
    p[3] = 32;
    p.splice(4, 4, ...le32(62333952)); // 31.9 GB
    p.splice(8, 4, ...le32(32768));
    p[12] = 0x03;
    p.splice(15, 5, ...Buffer.from('SIM32', 'ascii'));
    p[28] = 0xff;
    return p;
}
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
    const cmd = opcodeOf(frame);
    if (cmd === 0xd5 && frame[0] === 2) {
        if (frame[2] & 2) {
            st.framesBefore = 0;
            if (st.runStartedAt !== null) st.runStartedAt = Date.now();
        }
        const summary = ctl.handle(Uint8Array.from([0x01, 0xd4]));
        summary[2] = 0xd5;
        return summary;
    }
    // what the page's simulated controller does not answer
    if (cmd === 0xa7) return frameOf(cmd, 0, calRecord());
    if (cmd === 0xcc && crash) return frameOf(cmd, 0, crashRecord());
    if (cmd === 0xcd && sdCard) return frameOf(cmd, 0, sdRecord());
    if (cmd === 0xa0 && st.aoMode === 1) {
        return frameOf(cmd, 1, 'AO is in frame_number mode - SET_AO_MODE (0xA3) 0 first');
    }
    const before = { running: pwmRunning(), periodUs: st.pwmPeriodUs };
    if (cmd === 0xd0) {
        // A scan of the panels, in the firmware's order (handlePanelInventoryScan): the
        // action is checked, then the display, then every output is turned off, as Stop
        // does (firmware b51c72e). The page's model does not do the first and the last
        // yet. This is before the two lines that track PWM and Analog Out, so the count
        // of PWM periods ends here and the 1 ms samples see 0 V from here on.
        if (frame[2] > 2) {
            return frameOf(
                cmd,
                1,
                'action must be 0 presence, 1 presence+fingerprint, 2 presence+identity'
            );
        }
        if (!st.displayActive) outputsOff();
    }
    const reply = ctl.handle(frame);
    pwmTrack(before);
    aoNote();
    if (cmd === 0xcb && reply[1] === 0) {
        // firmware flags: bit 3 = the crash record, bit 5 = the SD card record
        reply[3 + 3] = (reply[3 + 3] & ~0x28) | (crash ? 0x08 : 0) | (sdCard ? 0x20 : 0);
    }
    if ((cmd === 0x93 || cmd === 0x92) && reply[1] === 0) {
        const n = (pwm.periods + Math.floor(pwmSince())) >>> 0;
        reply.set(le32(n), 3 + 10);
    }
    if (kit && reply[1] === 0) {
        if (cmd === 0xad) {
            // Digital IO 1 and 2 as inputs read the far end of their cable
            for (let i = 0; i < 2; i++) {
                if (st.dioRole[i] === 2 || st.dioRole[i] === 3) continue;
                const level = lineLevel(out34, i);
                reply[3 + 1 + 2 * i] =
                    level === null ? (aoOn === i + 1 && st.aoMv > dioHighMv ? 1 : 0) : level;
            }
        } else if (cmd === 0xaf && st.d34Mode === 0) {
            for (let i = 0; i < 2; i++) {
                const level = lineLevel(out12, i);
                reply[3 + 3 + i] =
                    level === null ? (aoOn === i + 3 && st.aoMv > dioHighMv ? 1 : 0) : level;
            }
        } else if (cmd === 0xaf) {
            for (let i = 0; i < 2; i++) reply[3 + 3 + i] = out34(i);
        } else if (cmd === 0x97 || cmd === 0xa4) {
            // Analog In 1 reads Analog Out over its cable. Analog In 2 does so over a tee, or it
            // reads a light sensor in the dark; so does Analog In 1 without its cable.
            const count = cmd === 0x97 ? reply[3 + 10] : 1;
            const now = performance.now();
            // a page of samples: the number of the next sample (payload 2..5), of the first of the page (6..9)
            const p32 = (o) =>
                (reply[3 + o] |
                    (reply[4 + o] << 8) |
                    (reply[5 + o] << 16) |
                    (reply[6 + o] << 24)) >>>
                0;
            const next = cmd === 0x97 ? p32(2) : 0;
            const first = cmd === 0x97 ? p32(6) : 0;
            for (let i = 0; i < count; i++) {
                const at = cmd === 0x97 ? 3 + 11 + 7 * i : 3;
                const wobble = ((i * 7) % 5) - 2;
                // one sample a millisecond: sample n was taken (next - 1 - n) ms ago, whichever page gives it
                const mv = cmd === 0x97 ? aoAt(now - (next - 1 - (first + i))) : st.aoMv;
                const follow = Math.round(aiScale[0] + aiScale[1] * mv);
                reply.set(le16(noCable === 'ao' ? 40 + wobble : follow), at);
                reply.set(le16(tee && noCable !== 'ao' ? follow + wobble : 40 + wobble), at + 2);
            }
        }
    }
    if (!cal && reply[1] === 0 && (cmd === 0x97 || cmd === 0xa4)) {
        // no calibration is stored, so none is applied (flag bits 0 and 1)
        reply[3 + (cmd === 0x97 ? 1 : 4)] &= ~0x03;
    }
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

// The firmware sends the panel inventory in pages of 32 panels (src/PanelInventory.h): one
// reply holds at most 196 payload bytes. The model of the page gives every panel in one
// record, which for more than 35 panels is a frame no controller sends. Cut it into the
// firmware's pages: payload [3] = first panel of the page, [4] = entries in the page.
const INVENTORY_PAGE = 32;
const INVENTORY_HEAD = 18;
const REPLY_LENGTH_MAX = 198; // the firmware's reply buffer is 200 bytes
// A stream frame starts with its opcode, [0x32, length lo, length hi, ...]; its second byte
// is a length, not a command.
function isStream(frame) {
    return frame[0] === 0x32 && frame.length === 3 + (frame[1] | (frame[2] << 8));
}
function opcodeOf(frame) {
    return isStream(frame) ? 0x32 : frame[1];
}
function inventoryPage(reply, frame) {
    const cmd = opcodeOf(frame);
    if ((cmd !== 0xd0 && cmd !== 0xd1) || reply[1] !== 0 || reply[2] !== cmd) return reply;
    // A page that the simulated controller cut itself (its first position is not 0) is left as it is.
    if (reply[3 + 3] !== 0) return reply;
    const all = reply[3 + 4];
    const first = cmd === 0xd1 && frame[0] === 2 ? frame[2] : 0;
    const n = Math.max(0, Math.min(INVENTORY_PAGE, all - first));
    const head = Array.from(reply.subarray(3, 3 + INVENTORY_HEAD));
    head[3] = first;
    head[4] = n;
    const at = 3 + INVENTORY_HEAD + 5 * first;
    const entries = Array.from(reply.subarray(at, at + 5 * n));
    return Uint8Array.from([2 + head.length + entries.length, 0, reply[2], ...head, ...entries]);
}
function send(frame) {
    const reply = inventoryPage(answer(frame), frame);
    if (reply.length - 1 > REPLY_LENGTH_MAX) {
        process.stderr.write(
            'sim_server: the reply to 0x' +
                opcodeOf(frame).toString(16) +
                ' has ' +
                (reply.length - 1) +
                ' bytes after its length byte; the firmware sends ' +
                REPLY_LENGTH_MAX +
                ' at most\n'
        );
        process.exit(1);
    }
    return reply;
}

// ── THE FRAME (host link version 2) ─────────────────────────────────────────────────────
// On the wire: F5, then length (2 bytes, low first: the opcode and what follows it),
// request number, opcode, body, CRC-16/CCITT-FALSE over length to body (low byte first).
// Behind the marker F5 goes as F6 01 and F6 as F6 02. A marker starts a frame, always.
const MARKER = 0xf5;
const ESCAPE = 0xf6;
const COMMAND_MAX = 8125; // the longest command (a stream frame, an upload chunk)
const PLAIN_MAX = 255; // every other command: opcode and arguments
const STATUS_TOO_LONG = 1;
function crc16(bytes) {
    let crc = 0xffff;
    for (const b of bytes) {
        crc ^= b << 8;
        for (let i = 0; i < 8; i++)
            crc = crc & 0x8000 ? ((crc << 1) ^ 0x1021) & 0xffff : (crc << 1) & 0xffff;
    }
    return crc;
}
function wireOf(number, opcode, body) {
    const length = 1 + body.length;
    const inner = [length & 0xff, length >> 8, number, opcode, ...body];
    const crc = crc16(inner);
    inner.push(crc & 0xff, crc >> 8);
    const out = [MARKER];
    for (const b of inner) {
        if (b === MARKER) out.push(ESCAPE, 1);
        else if (b === ESCAPE) out.push(ESCAPE, 2);
        else out.push(b);
    }
    return Buffer.from(out);
}
// A block of a file (0x8C): [index (2), offset (4), length (2)] -> the 12 bytes of the block's
// head and up to BLOCK_MAX bytes of the file, from the model's pieces of 184 bytes.
const BLOCK_MAX = 4096;
const MODEL_BLOCK = 184;
function blockRead(body) {
    const want = body[6] | (body[7] << 8);
    if (want > BLOCK_MAX) return frameOf(0x8c, 1, 'length');
    let offset = (body[2] | (body[3] << 8) | (body[4] << 16) | (body[5] << 24)) >>> 0;
    let head = null;
    const data = [];
    for (;;) {
        const n = Math.min(MODEL_BLOCK, want - data.length);
        const piece = send(Uint8Array.from([8, 0x8c, body[0], body[1], ...le32(offset), n]));
        if (piece[1] !== 0) return piece;
        if (head === null) head = Array.from(piece.subarray(3, 15));
        const got = piece.subarray(15);
        for (const b of got) data.push(b);
        offset += got.length;
        if (got.length < n || data.length >= want) break;
    }
    return Uint8Array.from([0, 0, 0x8c, ...head, ...data]); // receive() does not read the count byte
}
// One command, as the frame carried it -> the reply frame with the same request number.
const FRAMED_LINK = opts.framedLink !== false;
function receive(number, opcode, body) {
    // Number 0 is for frames the controller sends. The firmware does not run a command that
    // carries it, and sends no reply: no reply could name that command.
    if (number === 0) return;
    let reply;
    if (opcode === 0x32) {
        reply = send(Uint8Array.from([0x32, body.length & 0xff, body.length >> 8, ...body]));
    } else if (1 + body.length > PLAIN_MAX) {
        reply = frameOf(opcode, STATUS_TOO_LONG, []); // as the firmware answers a longer command
    } else if (opcode === 0x8c) {
        // The firmware takes one form: index (2), offset (4), length (2). The form before
        // the frame (a 1-byte length) is refused, and not handed to the page's model.
        reply =
            body.length === 8
                ? blockRead(body)
                : frameOf(0x8c, 1, 'Expected [8C index u16, offset u32, length u16]');
    } else {
        reply = send(Uint8Array.from([1 + body.length, opcode, ...body]));
    }
    // 0xC2: the feature list is payload [8] = its bytes, then the bits, low byte first.
    // Bit 20 (the frame) follows `framedLink` alone, whatever the page's model lists: this
    // server speaks the frame, so it names the bit, also when `features` leaves it out;
    // and {"framedLink": false} takes it away, also from a model that lists it itself.
    if (opcode === 0xc2 && reply[1] === 0 && reply.length >= 3 + 12 && reply[3 + 8] >= 3) {
        if (FRAMED_LINK) reply[3 + 9 + 2] |= 0x10;
        else reply[3 + 9 + 2] &= ~0x10;
    }
    process.stdout.write(wireOf(number, reply[2], [reply[1], ...reply.subarray(3)]));
}
let got = null; // the frame begun: its bytes behind the marker, as they were sent. null: none
let pair = false; // the byte before was F6: this one says which byte it stands for
function take(byte) {
    if (byte === MARKER) {
        got = [];
        pair = false;
        return;
    }
    if (got === null) return; // before a marker: skipped
    if (pair) {
        pair = false;
        if (byte === 1) byte = MARKER;
        else if (byte === 2) byte = ESCAPE;
        else {
            got = null; // no pair: the frame is given up
            return;
        }
    } else if (byte === ESCAPE) {
        pair = true;
        return;
    }
    got.push(byte);
    if (got.length < 2) return;
    const length = got[0] | (got[1] << 8);
    if (length < 1 || length > COMMAND_MAX) {
        got = null; // a length no command has
        return;
    }
    if (got.length < 2 + 1 + length + 2) return;
    const frame = got;
    got = null;
    const end = frame.length - 2;
    if (crc16(frame.slice(0, end)) !== (frame[end] | (frame[end + 1] << 8))) return; // given up, no reply
    receive(frame[2], frame[3], frame.slice(4, end));
}
process.stdin.on('data', (chunk) => {
    for (const byte of chunk) take(byte);
});
process.stdin.on('end', () => process.exit(0));
