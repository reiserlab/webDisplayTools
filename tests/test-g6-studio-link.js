#!/usr/bin/env node
/**
 * G6 Studio's own copy of the link (js/g6-studio-link.js) and of the wire form
 * (js/g6-studio-frame.js): decision of 2026-12-31, command frame, choice 8.
 *
 * 1. The frame functions, in today's form.
 * 2. The copy against the shared file it was made from: its code differs only where it
 *    calls the frame functions, and js/arena-link.js still has the content the copy was
 *    made from (a change there must be looked at for the copy too).
 * 3. The shared link's own test files, run against the copy.
 */
'use strict';
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { spawnSync } = require('child_process');

const root = path.join(__dirname, '..');
const Frame = require(path.join(root, 'js', 'g6-studio-frame.js'));
const Link = require(path.join(root, 'js', 'g6-studio-link.js'));
const Wire = require(path.join(root, 'js', 'arena-wire-g6.js'));

let passed = 0;
let failed = 0;
function check(name, got, want) {
    const ok = JSON.stringify(got) === JSON.stringify(want);
    if (ok) passed++;
    else {
        failed++;
        console.log(
            '  FAIL ' +
                name +
                '\n       got  ' +
                JSON.stringify(got) +
                '\n       want ' +
                JSON.stringify(want)
        );
    }
}
const checkBool = (name, ok) => check(name, !!ok, true);
const u8 = (a) => Uint8Array.from(a);
const arr = (b) => Array.from(b);

// ───────────────────────── 1. the frame functions ─────────────────────────
console.log('=== the wire form (today: length prefix) ===');
{
    check('the form is named', Frame.FORM, 'length-prefix');
    check('and has no request number', Frame.HAS_REQUEST_NUMBER, false);

    const stop = [1, 0x30];
    check('a command is written as it is', arr(Frame.commandToWire(stop, 7)), stop);
    check('a plain array gives bytes', Frame.commandToWire(stop) instanceof Uint8Array, true);
    const stream = [0x32, 4, 0, 9, 8, 7, 6];
    check('a streamed frame is written as it is', arr(Frame.commandToWire(stream)), stream);

    // host side: replies
    check('no bytes: nothing yet', Frame.replyFromWire(u8([])), null);
    check('half a reply: nothing yet', Frame.replyFromWire(u8([4, 0, 0x30])), null);
    const one = Frame.replyFromWire(u8([2, 0, 0x30, 9, 9]));
    check('a reply is taken', [one.used, arr(one.reply), one.reqNo], [3, [2, 0, 0x30], undefined]);
    const src = u8([3, 0, 0x30, 5]);
    const copy = Frame.replyFromWire(src).reply;
    src[1] = 9;
    check('the reply is an independent copy', copy[1], 0);
    check(
        'stray short runs are skipped together',
        Frame.replyFromWire(u8([0, 0, 1, 65, 2, 0, 0x30])),
        {
            used: 4,
            stray: 3
        }
    );
    check('a stray run that is not complete waits', Frame.replyFromWire(u8([1])), null);
    check('a stray run stops before one that is not complete', Frame.replyFromWire(u8([0, 1])), {
        used: 1,
        stray: 1
    });
    const long = [255, 0, 0x8c].concat(new Array(253).fill(1));
    check('a reply of the largest length', Frame.replyFromWire(u8(long)).used, 256);

    // controller side: commands
    check('one byte of a command: nothing yet', Frame.commandFromWire(u8([1])), null);
    const cmd = Frame.commandFromWire(u8([1, 0x30, 1, 0x00]));
    check('a command is taken', [cmd.used, arr(cmd.command), cmd.reqNo], [2, [1, 0x30], undefined]);
    check('two bytes of a streamed frame: nothing yet', Frame.commandFromWire(u8([0x32, 4])), null);
    check(
        'a streamed frame waits for its bytes',
        Frame.commandFromWire(u8([0x32, 4, 0, 1, 2, 3])),
        null
    );
    const sf = Frame.commandFromWire(u8(stream.concat([1, 0x30])));
    check('a streamed frame is taken', [sf.used, arr(sf.command)], [7, stream]);
    check('a reply is written as it is', arr(Frame.replyToWire([2, 0, 0x30], 7)), [2, 0, 0x30]);

    // a controller as a byte stream
    const seen = [];
    const stream2 = Frame.byteStream((c) => {
        seen.push(arr(c));
        return u8([2, 0, c[0] === 0x32 ? 0x32 : c[1]]);
    });
    check('half a command gives no reply', stream2.feed(u8([1])).length, 0);
    check('and is kept', stream2.partial, 1);
    const outs = stream2.feed(u8([0x30, 0x32, 2, 0, 5, 6, 1]));
    check(
        'two commands in one write give two replies, in order',
        outs.map((o) => arr(o.bytes)),
        [
            [2, 0, 0x30],
            [2, 0, 0x32]
        ]
    );
    check('the handler got the command form', seen, [
        [1, 0x30],
        [0x32, 2, 0, 5, 6]
    ]);
    stream2.reset();
    check('reset drops half a command', stream2.partial, 0);

    // against the shared encoders and decoder: the forms are the ones they use
    const stopCmd = Wire.encodeStop();
    check('the shared Stop encoder builds [1, 0x30]', arr(stopCmd), [1, 0x30]);
    const wireStop = Frame.commandFromWire(Frame.commandToWire(stopCmd));
    check(
        'a shared encoder goes out and comes back as the same command',
        arr(wireStop.command),
        arr(stopCmd)
    );
    const reply = Frame.replyFromWire(Frame.replyToWire([4, 0, 0x30, 79, 75])).reply;
    const decoded = Wire.decodeResponse(reply);
    check(
        'the reply form is what the shared decoder reads',
        [decoded.status, decoded.echoCmd, arr(decoded.payload)],
        [0, 0x30, [79, 75]]
    );
}

// ───────────────────────── 2. the copy and the shared file ─────────────────────────
console.log('\n=== js/g6-studio-link.js against js/arena-link.js ===');
{
    // line ends as in the repository (LF), whatever the checkout made of them
    const lf = (p) => fs.readFileSync(p, 'utf8').replace(/\r\n/g, '\n');
    const shared = lf(path.join(root, 'js', 'arena-link.js'));
    const copy = lf(path.join(root, 'js', 'g6-studio-link.js'));
    const sha = crypto.createHash('sha256').update(shared).digest('hex');
    const recorded = (copy.match(/made from js\/arena-link\.js, SHA-256 ([0-9a-f]{64})/) || [])[1];
    check(
        'js/arena-link.js is the file the copy was made from (if it changed: does the change belong in js/g6-studio-link.js too? then record the new sum there)',
        recorded,
        sha
    );

    // The code of both, from the first line of the module to the end, line by line:
    // every line of the shared file is in the copy, in order, except the lines the frame
    // calls replace; the copy adds only the lines listed here.
    const body = (text, start) => text.slice(text.indexOf(start)).split('\n');
    const a = body(shared, 'const ArenaLink = (function () {');
    const b = body(copy, 'const G6StudioLink = (function () {');
    const onlyShared = [];
    const onlyCopy = [];
    // longest common subsequence, on trimmed lines
    const n = a.length;
    const m = b.length;
    const lcs = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
    for (let i = n - 1; i >= 0; i--)
        for (let j = m - 1; j >= 0; j--)
            lcs[i][j] =
                a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    for (let i = 0, j = 0; i < n || j < m;) {
        if (i < n && j < m && a[i] === b[j]) {
            i++;
            j++;
        } else if (j < m && (i === n || lcs[i][j + 1] >= lcs[i + 1][j]))
            onlyCopy.push(b[j++].trim());
        else onlyShared.push(a[i++].trim());
    }
    const code = (lines) => lines.filter((l) => l && !l.startsWith('//'));
    check('lines of the shared link that the copy does not have (code only)', code(onlyShared), [
        'const ArenaLink = (function () {',
        'await Promise.race([this._writer.write(payload), settled]);',
        'await Promise.race([this._writer.write(payload), settled]);',
        'const claimedLen = this._rxBuf[0];',
        'const totalNeeded = 1 + claimedLen;',
        'if (this._rxBuf.length < totalNeeded) break;',
        'if (claimedLen < 2) {',
        'let at = 0;',
        'const buf = this._rxBuf;',
        'while (at < buf.length && buf[at] < 2 && at + buf[at] < buf.length) {',
        'at += 1 + buf[at];',
        'runts++;',
        '}',
        'this._rxBuf = buf.slice(at);',
        'const frame = this._rxBuf.slice(0, totalNeeded);',
        'this._rxBuf = this._rxBuf.slice(totalNeeded);',
        'module.exports = ArenaLink;',
        'window.ArenaLink = ArenaLink;'
    ]);
    check('lines of the copy that the shared link does not have (code only)', code(onlyCopy), [
        'const G6StudioLink = (function () {',
        'const Frame =',
        "typeof module !== 'undefined' && module.exports",
        "? require('./g6-studio-frame.js')",
        ": typeof window !== 'undefined'",
        '? window.G6StudioFrame',
        ': undefined;',
        "if (!Frame) throw new Error('g6-studio-link.js: js/g6-studio-frame.js is not loaded');",
        'await Promise.race([this._writer.write(Frame.commandToWire(payload)), settled]);',
        'await Promise.race([this._writer.write(Frame.commandToWire(payload)), settled]);',
        'const got = Frame.replyFromWire(this._rxBuf);',
        'if (!got) break;',
        'this._rxBuf = this._rxBuf.slice(got.used);',
        'if (!got.reply) {',
        'runts += got.stray;',
        'const frame = got.reply;',
        'module.exports = G6StudioLink;',
        'window.G6StudioLink = G6StudioLink;'
    ]);
    checkBool(
        "the copy is a class with the shared link's methods",
        ['send', 'sendBulkRead', 'connect', 'reconnect', 'close', 'flushRx'].every(
            (k) => typeof Link.prototype[k] === 'function'
        )
    );
    checkBool('and says whether Web Serial is there', typeof Link.isSupported === 'function');

    const html = fs.readFileSync(path.join(root, 'g6_studio.html'), 'utf8');
    checkBool('the page does not load the shared link', !/src="js\/arena-link\.js/.test(html));
    checkBool(
        'the page loads the frame file before its link',
        html.indexOf('src="js/g6-studio-frame.js') > 0 &&
            html.indexOf('src="js/g6-studio-frame.js') < html.indexOf('src="js/g6-studio-link.js')
    );
    checkBool(
        'and its link before the session',
        html.indexOf('src="js/g6-studio-link.js') < html.indexOf('src="js/arena-session.js')
    );
    checkBool(
        "the session is made with the page's own link",
        /ArenaSession\.shared\(\{\s*LinkClass:\s*window\.G6StudioLink\s*\}\)/.test(html)
    );
    for (const f of ['arena_studio.html', 'arena_console.html', 'experiment_designer_v3.html']) {
        const other = fs.readFileSync(path.join(root, f), 'utf8');
        checkBool(
            f + " does not load G6 Studio's link or frame file",
            !/g6-studio-(link|frame)\.js/.test(other)
        );
    }
}

// ───────────────────────── 3. the shared link's tests, against the copy ─────────────────────────
console.log("\n=== the shared link's own tests, run against the copy ===");
{
    const alias = path.join(__dirname, 'g6-studio-link-alias.cjs');
    for (const [file, least] of [
        ['test-arena-link.js', 75],
        ['test-arena-link-recovery.js', 550],
        ['test-arena-boot-gate.js', 692]
    ]) {
        const run = spawnSync(
            process.execPath,
            [...process.execArgv, '--require', alias, path.join(__dirname, file)],
            {
                cwd: root,
                encoding: 'utf8',
                maxBuffer: 64 * 1024 * 1024
            }
        );
        const out = (run.stdout || '') + (run.stderr || '');
        const handed = Number(
            (out.match(/G6-LINK-ALIAS handed out js\/g6-studio-link\.js (\d+) time/) || [])[1] || 0
        );
        const counts = out.match(/(\d+) \/ (\d+) checks passed/);
        checkBool(file + ' ran against the copy (the copy was handed out)', handed >= 1);
        check(file + ' exits with 0', run.status, 0);
        checkBool(
            file + ': every check passes, and no fewer than when the copy was made (' + least + ')',
            counts && counts[1] === counts[2] && Number(counts[2]) >= least
        );
        if (run.status !== 0 || !counts) console.log(out.split('\n').slice(-25).join('\n'));
    }
}

console.log('\n' + passed + ' / ' + (passed + failed) + ' checks passed');
process.exit(failed ? 1 : 0);
