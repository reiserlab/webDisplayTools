#!/usr/bin/env node
/**
 * Pattern files are read from the controller block by block (GET_PATTERN_BLOCK, 0x8C).
 *
 * Bench 2026-12-20 (10-10 arena, macOS, Chrome): a click on a pattern in the SD listing
 * dropped the link ("Break received — bulk download aborted after 32409/162538 bytes").
 * The 0x84 download streams the whole file as raw bytes. Chrome's Web Serial reads the
 * port in a tty mode whose kernel input queue holds about 1 KB and drops what does not
 * fit. Lost bytes in 0xFF-rich data read as a serial break, and the link then closes
 * (fail-closed, as designed); in other files the loss is silent and the preview is
 * missing. The read buffer size (tests/test-arena-link.js) cannot prevent it.
 *
 * With 0x8C the host asks for at most 184 bytes per request, so never more than one
 * framed reply is in flight. Each reply names its index, its offset and the card's pattern-list
 * generation, so a late reply or a file that changed between two blocks stops the read
 * instead of ending up in the file. session.readPatternFile() uses it when the caller says
 * the controller reports feature bit 13 (pattern_block_read), else the 0x84 stream.
 * The caller decides from the feature list of the connect (0xC2): an unknown opcode
 * shows an error on the arena, so the opcode is never sent as a probe.
 *
 * The Studio call sites are pinned in tests/test-studio-link-priority.js.
 */
'use strict';

const path = require('path');

const Wire = require(path.join(__dirname, '..', 'js', 'arena-wire-g6.js'));
const ArenaSession = require(path.join(__dirname, '..', 'js', 'arena-session.js'));

let totalChecks = 0;
let failures = 0;
function check(name, ok, detail) {
    totalChecks++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${!ok && detail ? ' — ' + detail : ''}`);
    if (!ok) failures++;
}

// A 1000-byte file, rich in 0xFF like the pattern that dropped the link.
const file = new Uint8Array(1000);
for (let i = 0; i < file.length; i++) file[i] = (i * 7) & 1 ? 0xff : i & 0xff;

const sent = [];
// The controller side of 0x8C. Index 9 answers an error; index 7 reports another file
// size from the second block on; index 5 stops sending data halfway; index 6 reports
// another generation from the second block on; index 4 answers the second request with
// the first block again (a late duplicate); index 3 answers as index 2 (a late reply of
// another read); index 8 sends more bytes than the file has left; index 10 answers
// after 15 ms; index 11 answers after the connection has changed; index 12 reports a
// 3 GiB file.
class FakeLink {
    constructor() {
        this.connected = true;
    }
    static isSupported() {
        return true;
    }
    on() {}
    off() {}
    async send(bytes, opts) {
        sent.push({ bytes: Array.from(bytes), opts });
        const idx = bytes[2] | (bytes[3] << 8);
        const off = (bytes[4] | (bytes[5] << 8) | (bytes[6] << 16) | (bytes[7] << 24)) >>> 0;
        const len = bytes[8];
        if (idx === 9) return Uint8Array.from([2 + 3, 1, 0x8c, 0x62, 0x61, 0x64]); // "bad"
        if (idx === 10) await new Promise((r) => setTimeout(r, 15));
        if (idx === 11 && FakeLink.onSend) FakeLink.onSend();
        if (idx === 12) {
            return Uint8Array.from([
                2 + 12 + 1,
                0,
                0x8c,
                0,
                0,
                0,
                0xc0,
                0,
                0,
                0,
                0,
                41,
                0,
                12,
                0,
                7
            ]);
        }
        if (idx === 8) {
            // a 100-byte file, and a full block of 184 bytes for it
            const d8 = file.subarray(0, 184);
            return Uint8Array.from([
                2 + 12 + d8.length,
                0,
                0x8c,
                100,
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                41,
                0,
                8,
                0,
                ...d8
            ]);
        }
        const at = idx === 4 && off > 0 ? 0 : off;
        const d = idx === 5 && off >= 368 ? new Uint8Array(0) : file.subarray(at, at + len);
        const as = idx === 3 ? 2 : idx;
        const size = idx === 7 && off > 0 ? 999 : file.length;
        const gen = idx === 6 && off > 0 ? 42 : 41;
        return Uint8Array.from([
            2 + 12 + d.length,
            0,
            0x8c,
            size & 255,
            size >> 8,
            0,
            0,
            at & 255,
            at >> 8,
            0,
            0,
            gen,
            0,
            as,
            0,
            ...d
        ]);
    }
    async sendBulkRead(bytes) {
        sent.push({ bulk: Array.from(bytes) });
        return Uint8Array.from([1, 2, 3]);
    }
}

async function rejects(p) {
    try {
        await p;
        return null;
    } catch (e) {
        return e;
    }
}

(async () => {
    console.log('=== wire: GET_PATTERN_BLOCK (0x8C) ===');
    check('opcode 0x8C', Wire.OPCODES.GET_PATTERN_BLOCK === 0x8c);
    check('at most 184 bytes per block', Wire.PATTERN_BLOCK_MAX === 184);
    check(
        'request frame [08 8C idx(2) offset(4) len]',
        Array.from(Wire.encodeGetPatternBlock(0x0102, 0x0a0b0c0d, 184)).join() ===
            [8, 0x8c, 2, 1, 0x0d, 0x0c, 0x0b, 0x0a, 184].join()
    );
    const throws = (fn) => {
        try {
            fn();
            return false;
        } catch (_) {
            return true;
        }
    };
    check(
        'a length over 184 is refused',
        throws(() => Wire.encodeGetPatternBlock(1, 0, 185))
    );
    check(
        'index 0 is refused (indices are 1-based)',
        throws(() => Wire.encodeGetPatternBlock(0, 0, 10))
    );
    const dec = Wire.decodePatternBlock(
        Uint8Array.from([2 + 12 + 2, 0, 0x8c, 0xe8, 3, 0, 0, 0x74, 1, 0, 0, 0x29, 1, 5, 2, 7, 8])
    );
    check(
        'reply: file size, offset, generation, index, then the bytes',
        dec &&
            dec.ok &&
            dec.fileSize === 1000 &&
            dec.offset === 372 &&
            dec.generation === 0x129 &&
            dec.index === 0x205 &&
            Array.from(dec.data).join() === '7,8'
    );
    check(
        'a reply shorter than its header is no block',
        Wire.decodePatternBlock(Uint8Array.from([2 + 4, 0, 0x8c, 0xe8, 3, 0, 0])) === null
    );
    const err = Wire.decodePatternBlock(Uint8Array.from([2 + 3, 1, 0x8c, 0x62, 0x61, 0x64]));
    check('an error reply carries its message', err && !err.ok && /bad/.test(err.message));
    check(
        'feature bit 13 is pattern_block_read',
        new Map(Wire.FEATURE_BITS).get(13) === 'pattern_block_read'
    );

    console.log('\n=== session.readPatternFile ===');
    const s = new ArenaSession({
        wire: Wire,
        LinkClass: FakeLink,
        RunnerLib: {
            ArenaRunner: class {
                on() {}
            }
        }
    });

    const got = await s.readPatternFile(1, { blocks: true, background: true });
    check(
        'the whole file, byte for byte',
        got.length === 1000 && got.every((b, i) => b === file[i])
    );
    check(
        'six requests, each for at most 184 bytes',
        sent.length === 6 && sent.every((x) => x.bytes[1] === 0x8c && x.bytes[8] === 184),
        `${sent.length} requests`
    );
    check(
        'each request starts where the last reply ended',
        sent.map((x) => x.bytes[4] | (x.bytes[5] << 8)).join() === '0,184,368,552,736,920'
    );
    check(
        'every block goes in the lane the caller asked for, quietly',
        sent.every((x) => x.opts.background && x.opts.quiet)
    );

    sent.length = 0;
    await s.readPatternFile(1, { blocks: true });
    check(
        'without background: true the blocks are foreground sends',
        sent.length === 6 && sent.every((x) => !x.opts.background)
    );

    sent.length = 0;
    const old = await s.readPatternFile(1, { blocks: false });
    check(
        'without the feature: the 0x84 stream, and no 0x8C on the wire',
        old.length === 3 && sent.length === 1 && sent[0].bulk.join() === '3,132,1,0'
    );

    const e1 = await rejects(s.readPatternFile(9, { blocks: true }));
    check('an error status stops the read with its message', e1 && /bad/.test(e1.message));

    const e2 = await rejects(s.readPatternFile(7, { blocks: true }));
    check('a file size that changes stops the read', e2 && /changed/.test(e2.message));

    const e4 = await rejects(s.readPatternFile(6, { blocks: true }));
    check(
        'a generation that changes stops the read (same size, another file)',
        e4 && /changed/.test(e4.message)
    );

    sent.length = 0;
    const e5 = await rejects(s.readPatternFile(4, { blocks: true }));
    check(
        'a reply for another offset stops the read (a late duplicate is not a block)',
        e5 && /the reply is for pattern 4, byte 0/.test(e5.message) && sent.length === 2,
        e5 ? e5.message : 'no error'
    );

    sent.length = 0;
    const e6 = await rejects(s.readPatternFile(3, { blocks: true }));
    check(
        'a reply for another pattern stops the read at once',
        e6 && /the reply is for pattern 2, byte 0/.test(e6.message) && sent.length === 1,
        e6 ? e6.message : 'no error'
    );

    sent.length = 0;
    const e3 = await rejects(s.readPatternFile(5, { blocks: true }));
    check(
        'an empty block before the end stops the read (no endless loop)',
        e3 && /stopped at/.test(e3.message) && sent.length === 3,
        e3 ? e3.message : 'no error'
    );

    const e7 = await rejects(s.readPatternFile(8, { blocks: true }));
    check(
        'a block with more bytes than the file has left is refused, not cut to fit',
        e7 && /a block of 184 bytes, expected 100/.test(e7.message),
        e7 ? e7.message : 'no error'
    );

    const e8 = await rejects(s.readPatternFile(12, { blocks: true }));
    check(
        'a file size beyond the limit is refused before anything is allocated',
        e8 && /reports a file of 3221225472 bytes/.test(e8.message),
        e8 ? e8.message : 'no error'
    );

    sent.length = 0;
    const e9 = await rejects(s.readPatternFile(10, { blocks: true, timeoutMs: 10 }));
    check(
        'the time limit also ends a read whose reply came late (checked after the block)',
        e9 && /timed out/.test(e9.message) && sent.length === 1,
        e9 ? e9.message : 'no error'
    );
    const slow = await s.readPatternFile(10, {
        blocks: true,
        timeoutMs: 10,
        timeoutPerMiBMs: 1048576 * 1000
    });
    check('timeoutPerMiBMs adds time for the size of the file', slow.length === 1000);

    const marks = [];
    await s.readPatternFile(1, {
        blocks: true,
        onProgress: (got, size) => marks.push(got + '/' + size)
    });
    check(
        'onProgress after every block',
        marks.length === 6 && marks[0] === '184/1000' && marks[5] === '1000/1000',
        marks.join(' ')
    );

    FakeLink.onSend = () => {
        s._connections++;
    };
    const e10 = await rejects(s.readPatternFile(11, { blocks: true }));
    FakeLink.onSend = null;
    check(
        'a connection that changes during a block stops the read',
        e10 && /the connection changed/.test(e10.message),
        e10 ? e10.message : 'no error'
    );

    console.log(`\n=== Summary ===\n${totalChecks - failures} / ${totalChecks} checks passed`);
    process.exit(failures > 0 ? 1 : 0);
})();
