#!/usr/bin/env node
// make_patterns.js: the test patterns of the G6 arena bring-up (LAB-391).
//
//     node rig/bringup/patterns/make_patterns.js            write rig/bringup/patterns/10-10/
//     node rig/bringup/patterns/make_patterns.js --out DIR  write the set into the new folder DIR
//     node rig/bringup/patterns/make_patterns.js --check    compare the set in the repository with a fresh one
//
// A set is one folder: card/ holds what goes onto the SD card (the pattern files and
// INDEX.txt, their list) and set.json says what each file shows. The folder must not exist:
// to make the set of the repository again, delete 10-10/ first. Everything is written into a
// folder of another name, which then gets its name in one step: a run that is cut short
// leaves no half set.
//
// The range of the set is fixed (RANGE below), so a file name always means the same bytes.
// A trial can name another range for a file; that needs no other file.
//
// One set per board. The files are G6PT version 2, 16 levels. The last byte of every panel
// block is a brightness range (0 = full, each step halves the light, 6 = 1/64), not a duty:
// the controller refuses a file that stores a duty.
//
// Where an LED sits comes from js/panel-color.js (PanelColor.bankAt), the same function the
// pattern tools use. A panel has four LED banks in a 2 x 2 mosaic. Which LED is on a bank
// is a property of the panel (its parts list), so the patterns are named by bank, not by
// color: README.md in this folder has the table.
//
// The encoder is js/pat-encoder.js. Its "stretch" value is the last byte of each block.
// Every file is parsed again with js/pat-parser.js and compared pixel by pixel before it is
// written. rig/bringup/patfile.py checks the files once more, in Python, with the rules of
// the controller (tests/test-rig-bringup-patterns.py).
'use strict';
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const ROOT = path.resolve(__dirname, '..', '..', '..');
const PatEncoder = require(path.join(ROOT, 'js/pat-encoder.js'));
const PM = require(path.join(ROOT, 'js/pat-parser.js'));
const PatParser = PM.default || PM;
const PanelColor = require(path.join(ROOT, 'js/panel-color.js'));

const PANEL = 20; // LEDs per panel side
const BANKS = 4;

// The size of a set is the largest the controller of that board can drive. A file with the
// columns of the arena and its active rows or more plays (feature bit 17: the rows that are
// not driven are skipped). A file with fewer rows is refused. So one size plays on every
// active-rows setting. arena_id is the registry id in js/arena-configs.js; the controller
// reports it and does not check it.
const BOARDS = {
    '10-10': { rows: 4, cols: 10, arena_id: 6, arena: 'G6_4x10' }
};

// The middle of the scale (0 to 6): one eighth of full light.
const RANGE = 3;

// 3 x 5 digits, top row first, one bit per LED cell (2 x 2 LEDs).
const DIGITS = {
    0: ['111', '101', '101', '101', '111'],
    1: ['010', '110', '010', '010', '111'],
    2: ['111', '001', '111', '100', '111'],
    3: ['111', '001', '111', '001', '111'],
    4: ['101', '101', '111', '001', '001'],
    5: ['111', '100', '111', '001', '111'],
    6: ['111', '100', '111', '101', '111'],
    7: ['111', '001', '010', '010', '010'],
    8: ['111', '101', '111', '101', '111'],
    9: ['111', '101', '111', '001', '111']
};

/** The panel map: 1 where an LED of the panel at `position` (1-based) is lit. Row 0 = bottom. */
function panelMapCell(position) {
    const lit = new Uint8Array(PANEL * PANEL);
    const set = (row, col) => {
        lit[row * PANEL + col] = 1;
    };
    // Origin mark: 4 x 4 LEDs in the bottom left corner.
    for (let r = 0; r < 4; r++) for (let c = 0; c < 4; c++) set(r, c);
    // The number: digits of 6 x 10 LEDs (each bit is one 2 x 2 cell), 2 LEDs apart,
    // rows 6 to 15, centered on even columns.
    const text = String(position);
    const width = text.length * 6 + (text.length - 1) * 2;
    const left = (PANEL - width) / 2 - (((PANEL - width) / 2) % 2);
    for (let i = 0; i < text.length; i++) {
        const glyph = DIGITS[text[i]];
        for (let gr = 0; gr < 5; gr++) {
            for (let gc = 0; gc < 3; gc++) {
                if (glyph[gr][gc] !== '1') continue;
                const row = 6 + (4 - gr) * 2; // glyph row 0 is the top
                const col = left + i * 8 + gc * 2;
                set(row, col);
                set(row, col + 1);
                set(row + 1, col);
                set(row + 1, col + 1);
            }
        }
    }
    return lit;
}

/**
 * The set: name, frames, what each frame shows, and the level of the LED at (frame, row, col).
 * Rows and columns count LEDs over the whole arena: row 0 is the bottom, column 0 the left
 * edge of panel 1.
 */
function patterns(board) {
    const cells = [];
    for (let p = 1; p <= board.rows * board.cols; p++) cells.push(panelMapCell(p));
    const bank = (r, c) => PanelColor.bankAt(r, c);
    const set = [];
    for (let b = 0; b < BANKS; b++) {
        set.push({
            name: `bringup_0${b + 1}_bank${b}`,
            frames: 1,
            shows: `LED bank ${b} of every panel at level 15. All other LEDs are off.`,
            level: (f, r, c) => (bank(r, c) === b ? 15 : 0)
        });
    }
    set.push({
        name: 'bringup_05_all_banks',
        frames: 1,
        shows: 'Every LED of every panel at level 15.',
        level: () => 15
    });
    set.push({
        name: 'bringup_06_bank_cycle_4f',
        frames: 4,
        shows: 'Frame n (0 to 3) lights LED bank n of every panel at level 15.',
        level: (f, r, c) => (bank(r, c) === f ? 15 : 0)
    });
    set.push({
        name: 'bringup_07_levels_16f',
        frames: 16,
        shows: 'Frame n (0 to 15) has every LED at level n. Frame 0 is dark.',
        level: (f) => f
    });
    set.push({
        name: 'bringup_08_ramp_move_20f',
        frames: 20,
        shows:
            'Vertical stripes, 40 LEDs per period: a ramp of the 16 levels (2 LEDs per level), ' +
            'then 8 dark LEDs. Each frame moves it 2 LEDs toward higher columns ' +
            '(from panel 1 toward panel 2). The bright edge leads. 20 frames are one period.',
        level: (f, r, c) => {
            const p = (((c - 2 * f) % 40) + 40) % 40;
            return p < 32 ? p >> 1 : 0;
        }
    });
    set.push({
        name: 'bringup_09_panel_map',
        frames: 1,
        shows:
            'Every panel shows its position number (1 is the first panel of row 1) at level 15, ' +
            'and a square of 4 x 4 LEDs in its bottom left corner.',
        level: (f, r, c) => {
            const position = Math.floor(r / PANEL) * board.cols + Math.floor(c / PANEL);
            return cells[position][(r % PANEL) * PANEL + (c % PANEL)] ? 15 : 0;
        }
    });
    return set;
}

function build(board, pattern) {
    const pixelRows = board.rows * PANEL;
    const pixelCols = board.cols * PANEL;
    const frames = [];
    for (let f = 0; f < pattern.frames; f++) {
        const frame = new Uint8Array(pixelRows * pixelCols);
        for (let r = 0; r < pixelRows; r++) {
            for (let c = 0; c < pixelCols; c++) {
                const v = pattern.level(f, r, c);
                if (!Number.isInteger(v) || v < 0 || v > 15) {
                    throw new Error(`${pattern.name}: level ${v} at frame ${f}, ${r}, ${c}`);
                }
                frame[r * pixelCols + c] = v;
            }
        }
        frames.push(frame);
    }
    const buf = Buffer.from(
        PatEncoder.encode({
            generation: 'G6',
            gs_val: 16,
            numFrames: pattern.frames,
            rowCount: board.rows,
            colCount: board.cols,
            pixelRows,
            pixelCols,
            frames,
            stretchValues: frames.map(() => RANGE),
            arena_id: board.arena_id,
            observer_id: 0
        })
    );
    // Parse it again: the file must hold what was asked for. (The parser prints a summary
    // of every file it reads: not wanted here.)
    const log = console.log;
    let back;
    console.log = () => {};
    try {
        // strict: a wrong checksum is an error, not a warning.
        back = PatParser.parsePatFile(
            buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength),
            { strict: true }
        );
    } finally {
        console.log = log;
    }
    const same =
        back.generation === 'G6' &&
        back.gs_val === 16 &&
        back.numFrames === pattern.frames &&
        back.rowCount === board.rows &&
        back.colCount === board.cols &&
        back.arena_id === board.arena_id &&
        back.frames.every(
            (fr, f) => fr.length === frames[f].length && fr.every((v, i) => v === frames[f][i])
        );
    if (!same) throw new Error(`${pattern.name}: the file does not parse back to its frames`);
    // The range is the last byte of every block (203 bytes each, after 4 bytes per frame).
    const frameLen = 4 + board.rows * board.cols * 203 + 2;
    for (let f = 0; f < pattern.frames; f++) {
        for (let p = 0; p < board.rows * board.cols; p++) {
            const last = buf[18 + f * frameLen + 4 + p * 203 + 202];
            if (last !== RANGE) throw new Error(`${pattern.name}: block ends in ${last}`);
        }
    }
    return buf;
}

/** The whole set of a board: [{name, data, frames, shows}], names with ".pat". */
function makeSet(boardName) {
    const board = Object.prototype.hasOwnProperty.call(BOARDS, boardName)
        ? BOARDS[boardName]
        : null;
    if (!board) throw new Error(`no board ${boardName} (known: ${Object.keys(BOARDS).join(', ')})`);
    return patterns(board).map((p) => ({
        name: p.name + '.pat',
        frames: p.frames,
        shows: p.shows,
        data: build(board, p)
    }));
}

const sha1 = (data) => crypto.createHash('sha1').update(data).digest('hex');

/** The manifest: what the bring-up script reads to compare a card with the set. */
function manifest(boardName, set) {
    const board = BOARDS[boardName];
    return {
        board: boardName,
        arena: board.arena,
        arena_id: board.arena_id,
        rows: board.rows,
        cols: board.cols,
        levels: 16,
        range: RANGE,
        generator: 'rig/bringup/patterns/make_patterns.js',
        files: set.map((p) => ({
            name: p.name,
            frames: p.frames,
            size: p.data.length,
            sha1: sha1(p.data),
            shows: p.shows
        }))
    };
}

/** INDEX.txt, one line per file and the count: the list a card is compared with. */
function index(set) {
    const lines = set.map(
        (p, i) =>
            `${String(i + 1).padStart(2)} ${p.name.padEnd(28)} status 0 ` +
            `${String(p.data.length).padStart(8)} B sha1 ${sha1(p.data).slice(0, 12)}`
    );
    return lines.join('\n') + `\n# end: ${set.length} files\n`;
}

function write(dir, boardName, set) {
    if (fs.existsSync(dir)) throw new Error(`${dir} exists: delete it first`);
    fs.mkdirSync(path.dirname(dir), { recursive: true });
    // Into a folder of another name first; the set gets its name when it is whole.
    const part = fs.mkdtempSync(dir + '.part-');
    try {
        fs.mkdirSync(path.join(part, 'card'));
        for (const p of set) fs.writeFileSync(path.join(part, 'card', p.name), p.data);
        fs.writeFileSync(path.join(part, 'card', 'INDEX.txt'), index(set));
        fs.writeFileSync(
            path.join(part, 'set.json'),
            JSON.stringify(manifest(boardName, set), null, 2) + '\n'
        );
        fs.renameSync(part, dir); // fails when a folder with files took the name meanwhile
    } catch (e) {
        fs.rmSync(part, { recursive: true, force: true });
        throw e;
    }
}

// A text file of the set, as it is in a checkout: Git may have given it other line ends.
const text = (file) => fs.readFileSync(file, 'utf8').replace(/\r\n/g, '\n');

/** Differences between the set in the folder `dir` and a fresh one. */
function compare(dir, boardName, set) {
    const out = [];
    const card = path.join(dir, 'card');
    const want = new Map(set.map((p) => [p.name, p.data]));
    for (const name of fs.existsSync(dir) ? fs.readdirSync(dir) : []) {
        if (name !== 'card' && name !== 'set.json') out.push(`${name}: not part of the set`);
    }
    for (const name of fs.existsSync(card) ? fs.readdirSync(card) : []) {
        if (!want.has(name) && name !== 'INDEX.txt') out.push(`${name}: not part of the set`);
    }
    for (const [name, data] of want) {
        const file = path.join(card, name);
        if (!fs.existsSync(file)) out.push(`${name}: missing`);
        else if (!fs.readFileSync(file).equals(data)) out.push(`${name}: differs`);
    }
    const ifile = path.join(card, 'INDEX.txt');
    if (!fs.existsSync(ifile)) out.push('INDEX.txt: missing');
    else if (text(ifile) !== index(set)) out.push('INDEX.txt: differs');
    const mfile = path.join(dir, 'set.json');
    const fresh = JSON.stringify(manifest(boardName, set), null, 2) + '\n';
    if (!fs.existsSync(mfile)) out.push('set.json: missing');
    else if (text(mfile) !== fresh) out.push('set.json: differs');
    return out;
}

function main(argv) {
    let boardName = '10-10';
    let out = null;
    let check = false;
    for (let i = 0; i < argv.length; i++) {
        if (argv[i] === '--check') {
            check = true;
        } else if (argv[i] === '--board' || argv[i] === '--out') {
            const value = argv[i + 1];
            if (value === undefined || value === '' || value.startsWith('--')) {
                throw new Error(`${argv[i]} needs a value`);
            }
            if (argv[i] === '--board') boardName = value;
            else out = value;
            i++;
        } else {
            throw new Error(`unknown argument ${argv[i]}`);
        }
    }
    const set = makeSet(boardName);
    const dir = (out ? path.resolve(out) : path.join(__dirname, boardName)).replace(/[\\/]+$/, '');
    if (check) {
        const diff = compare(dir, boardName, set);
        if (diff.length) {
            console.log(`${dir} is not the set this script makes:\n  ` + diff.join('\n  '));
            return 1;
        }
        console.log(`${dir}: ${set.length} files, the same as a fresh set`);
        return 0;
    }
    write(dir, boardName, set);
    for (const p of set) {
        console.log(`${p.name}: ${p.frames} frame${p.frames > 1 ? 's' : ''}, ${p.data.length} B`);
    }
    const total = set.reduce((n, p) => n + p.data.length, 0);
    console.log(`${set.length} files, ${total} B, range ${RANGE}, in ${dir}`);
    return 0;
}

if (require.main === module) {
    try {
        process.exitCode = main(process.argv.slice(2));
    } catch (e) {
        console.error(String(e.message || e));
        process.exitCode = 2;
    }
}

module.exports = { BOARDS, RANGE, makeSet, manifest, index, panelMapCell };
