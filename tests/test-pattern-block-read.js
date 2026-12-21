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
 * instead of ending up in the file. session.readPatternFile() uses it when the controller
 * reports feature bit 13 (pattern_block_read) AND the host is one that loses bytes in a
 * stream (macOS; session.usesBlockReads()), else the 0x84 stream: Windows and Linux do not
 * lose bytes, and one request per 184 bytes is much slower there. The feature list comes
 * from 0xC2: an unknown opcode shows an error on the arena, so 0x8C is never sent as a probe.
 *
 * The whole-card archive (0x8A) is the same kind of raw stream. session.readSdArchive() reads
 * both manifest files (block-read indexes 0xFF00, 0xFF01) and every pattern by blocks and
 * builds the ZIP itself (Wire.buildSdArchiveZip), byte for byte the firmware's archive.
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

    console.log('\n=== wire: the archive ZIP built on the host ===');
    check('crc32 of "123456789"', Wire.crc32(Buffer.from('123456789')) === 0xcbf43926);
    const a768 = new Uint8Array(768);
    for (let i = 0; i < a768.length; i++) a768[i] = i & 255;
    // The same sample and hash as tests/test_pattern_block.py in the arena firmware repo
    // (STORE_ZIP_SAMPLE / STORE_ZIP_GOLDEN), whose builder is compared on hardware with the
    // ZIP that GET_SD_ARCHIVE streams.
    const sampleZip = Wire.buildSdArchiveZip([
        { name: 'MANIFEST.bin', bytes: Uint8Array.from([2, 0, 0, 0, 0, 0]) },
        { name: 'MANIFEST.txt', bytes: Uint8Array.from(Buffer.from('Pattern Set\n')) },
        { name: 'patterns/a.pat', bytes: a768 },
        { name: 'patterns/empty.pat', bytes: new Uint8Array(0) }
    ]);
    check(
        'the sample archive has the bytes the firmware test expects',
        require('crypto').createHash('sha256').update(sampleZip).digest('hex') ===
            '9a58610a070061001022025493a0fe988f97614575a7b29803ef2119ef2d553d'
    );
    const emptyZip = Wire.buildSdArchiveZip([]);
    check(
        'an empty card is the 22-byte end record alone',
        emptyZip.length === 22 && emptyZip[0] === 0x50 && emptyZip[3] === 0x06
    );
    check(
        'a name with a character outside one byte is refused',
        throws(() => Wire.buildSdArchiveZip([{ name: 'p/\u20ac.pat', bytes: new Uint8Array(0) }]))
    );
    check(
        'the manifest files are block-read indexes 0xFF00 and 0xFF01',
        Wire.SD_ROOT_FILES.map((f) => f.index + ':' + f.name).join() ===
            '65280:MANIFEST.bin,65281:MANIFEST.txt'
    );

    console.log('\n=== session.readSdArchive and the choice of block reads ===');
    // A card: MANIFEST.bin, no MANIFEST.txt, two patterns (one empty).
    const card = {
        gen: 7,
        features: 0x20, // byte 1 of the feature bitmap: bit 13
        root: { 0xff00: Uint8Array.from([2, 0, 0, 0, 0, 0]) },
        patterns: [
            { name: 'b.pat', bytes: file },
            { name: 'zero.pat', bytes: new Uint8Array(0) }
        ],
        log: [],
        bumpAt: -1 // number of data blocks after which the generation moves
    };
    let dataBlocks = 0;
    const reply = (status, cmd, payload) =>
        Uint8Array.from([2 + payload.length, status, cmd, ...payload]);
    class CardLink {
        constructor() {
            this.connected = true;
        }
        static isSupported() {
            return true;
        }
        on() {}
        off() {}
        async send(bytes) {
            const cmd = bytes[1];
            card.log.push(cmd);
            if (cmd === 0xc2) {
                if (card.cutInfo) return Uint8Array.from([2, 0, cmd]); // a reply with no body
                return reply(0, cmd, [1, 0, 1, 2, 3, 4, 5, 6, 4, 0, card.features, 0, 0]);
            }
            if (cmd === 0x80) {
                const n = card.count === undefined ? card.patterns.length : card.count;
                const r = reply(0, cmd, [n & 255, n >> 8]);
                if (card.afterCount) {
                    const f = card.afterCount;
                    card.afterCount = null;
                    f(); // the card changes right after this reply
                }
                return r;
            }
            if (cmd === 0x82) {
                const n = card.patterns[(bytes[2] | (bytes[3] << 8)) - 1].name;
                return reply(0, cmd, [n.length, ...Buffer.from(n)]);
            }
            if (cmd !== 0x8c) throw new Error('unexpected command ' + cmd);
            const idx = bytes[2] | (bytes[3] << 8);
            const off = (bytes[4] | (bytes[5] << 8) | (bytes[6] << 16) | (bytes[7] << 24)) >>> 0;
            const f = idx >= 0xff00 ? card.root[idx] : card.patterns[idx - 1].bytes;
            if (!f) return reply(5, cmd, Array.from(Buffer.from('File not found')));
            const d = f.subarray(off, off + bytes[8]);
            if (d.length && dataBlocks++ === card.bumpAt) card.gen++;
            return reply(0, cmd, [
                f.length & 255,
                f.length >> 8,
                0,
                0,
                off & 255,
                off >> 8,
                0,
                0,
                card.gen,
                0,
                idx & 255,
                idx >> 8,
                ...d
            ]);
        }
        async sendBulkRead(bytes) {
            card.log.push('bulk:' + bytes[1]);
            return Uint8Array.from([9, 9]);
        }
    }
    const mk = (blockReads) =>
        new ArenaSession({
            wire: Wire,
            LinkClass: CardLink,
            blockReads,
            RunnerLib: {
                ArenaRunner: class {
                    on() {}
                }
            }
        });
    const expected = Wire.buildSdArchiveZip([
        { name: 'MANIFEST.bin', bytes: card.root[0xff00] },
        { name: 'patterns/b.pat', bytes: file },
        { name: 'patterns/zero.pat', bytes: new Uint8Array(0) }
    ]);

    const on = mk('on');
    let last = null;
    const zip = await on.readSdArchive({
        onProgress: (got, total, name) => (last = [got, total, name])
    });
    check(
        'the archive from blocks is the ZIP of the manifest and both patterns',
        zip.length === expected.length && zip.every((v, i) => v === expected[i])
    );
    check('no raw stream was used', !card.log.some((c) => String(c).startsWith('bulk')));
    check(
        'progress ends at the total of all files',
        last && last[0] === 1006 && last[1] === 1006 && last[2] === 'patterns/zero.pat',
        JSON.stringify(last)
    );
    check(
        'the controller was asked once for its features',
        card.log.filter((c) => c === 0xc2).length === 1
    );
    card.log.length = 0;
    const one = await on.readPatternFile(1);
    check(
        'readPatternFile without `blocks` follows the same choice, with no second feature request',
        one.length === file.length && !card.log.includes(0xc2) && card.log.every((c) => c === 0x8c)
    );

    card.bumpAt = dataBlocks + 2;
    const eg = await rejects(on.readSdArchive());
    check(
        'a card that changes during the archive read stops it',
        eg && /the files on the card changed/.test(eg.message),
        eg ? eg.message : 'no error'
    );
    card.bumpAt = -1;

    // A pattern that arrives between the file count and the first block: every later
    // reply carries the new generation, so only the second count shows it.
    const added = { name: 'new.pat', bytes: Uint8Array.from([1, 2, 3]) };
    const addAfterCount = () => {
        card.afterCount = () => {
            card.patterns.push(added);
            card.gen++;
        };
    };
    addAfterCount();
    const ea = await rejects(on.readSdArchive());
    check(
        'a pattern added right after the file count stops the archive',
        ea && /the files on the card changed/.test(ea.message),
        ea ? ea.message : 'no error'
    );
    card.patterns.pop();
    const rootKept = card.root;
    card.root = {};
    addAfterCount();
    const eb = await rejects(on.readSdArchive());
    check(
        'also on a card without manifest files',
        eb && /the files on the card changed/.test(eb.message),
        eb ? eb.message : 'no error'
    );
    card.patterns.pop();
    card.root = rootKept;

    card.count = 300;
    const ec = await rejects(on.readSdArchive());
    check(
        'a file count over the pattern list limit is refused',
        ec && /reports 300 patterns/.test(ec.message),
        ec ? ec.message : 'no error'
    );
    delete card.count;
    for (const bad of ['a/b.pat', '..', 'zero.pat']) {
        const keep = card.patterns[0].name;
        card.patterns[0].name = bad;
        const en = await rejects(on.readSdArchive());
        check(
            'a pattern name that is no plain, unique file name is refused: ' + bad,
            en && /no usable name for pattern/.test(en.message),
            en ? en.message : 'no error'
        );
        card.patterns[0].name = keep;
    }

    const two = await Promise.allSettled([on.readSdArchive(), on.readSdArchive()]);
    check(
        'a second archive read while one runs is refused, and the first one ends',
        two[0].status === 'fulfilled' &&
            two[0].value.length === expected.length &&
            two[1].status === 'rejected' &&
            /another one is running/.test(two[1].reason.message)
    );
    const again = await on.readSdArchive();
    check('and the next one runs', again.length === expected.length);

    // The feature list: one request for calls that arrive together, and a reply that
    // cannot be read is an error (never the stream on this host), asked again next time.
    card.log.length = 0;
    const both = mk('on');
    const answers = await Promise.all([both.usesBlockReads(), both.usesBlockReads()]);
    check(
        'two calls at once share one feature request',
        answers[0] === true &&
            answers[1] === true &&
            card.log.filter((c) => c === 0xc2).length === 1
    );
    const cut = mk('on');
    card.cutInfo = true;
    card.log.length = 0;
    const ecut = await rejects(cut.readPatternFile(1));
    const ecutArchive = await rejects(cut.readSdArchive());
    check(
        'a feature reply that cannot be read is an error, not the stream',
        ecut &&
            /feature list could not be read/.test(ecut.message) &&
            ecutArchive &&
            /feature list could not be read/.test(ecutArchive.message) &&
            !card.log.some((c) => String(c).startsWith('bulk')),
        ecut ? ecut.message : 'no error'
    );
    card.cutInfo = false;
    check('and the next call asks again', (await cut.usesBlockReads()) === true);

    card.features = 0;
    check(
        'without the firmware feature: no block reads',
        (await mk('on').usesBlockReads()) === false
    );
    card.log.length = 0;
    const streamed = await mk('on').readSdArchive();
    check(
        'and the archive is the old 0x8A stream',
        streamed.length === 2 && card.log.includes('bulk:' + Wire.OPCODES.GET_SD_ARCHIVE)
    );
    card.features = 0x20;

    card.log.length = 0;
    check(
        'block reads forced off: the stream, and the controller is not asked',
        (await mk('off').usesBlockReads()) === false && card.log.length === 0
    );
    // Node has its own global navigator (and it names this machine's platform), so every
    // case sets the one it means.
    const setNavigator = (value) =>
        Object.defineProperty(globalThis, 'navigator', {
            value,
            configurable: true,
            writable: true
        });
    const realNavigator = globalThis.navigator;
    setNavigator(undefined);
    card.log.length = 0;
    check(
        'no navigator: the stream, and the controller is not asked',
        (await mk().usesBlockReads()) === false && card.log.length === 0
    );
    setNavigator({
        platform: 'MacIntel',
        userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'
    });
    check('Chrome on macOS reads in blocks', (await mk().usesBlockReads()) === true);
    setNavigator({ userAgentData: { platform: 'macOS' }, platform: '', userAgent: '' });
    check('macOS by userAgentData alone', (await mk().usesBlockReads()) === true);
    setNavigator({ platform: 'Win32', userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)' });
    check('Windows keeps the stream', (await mk().usesBlockReads()) === false);
    setNavigator({
        userAgentData: { platform: 'Linux' },
        platform: 'Linux x86_64',
        userAgent: 'X11; Linux x86_64'
    });
    check('Linux keeps the stream', (await mk().usesBlockReads()) === false);
    setNavigator(realNavigator);

    console.log(`\n=== Summary ===\n${totalChecks - failures} / ${totalChecks} checks passed`);
    process.exit(failures > 0 ? 1 : 0);
})();
