/**
 * The text of g6_bench.html and of its hardware pass: that the parts which keep a bench
 * arena safe are there, each once and in the right order. What the code does is tested by
 * execution: the page in tests/test-g6-bench-smoke.py, the pass in
 * tests/test-g6-bench-hw-sim.py and tests/test-g6-bench-hw-bridge.py.
 */
'use strict';
const fs = require('fs');
const path = require('path');

let total = 0;
let failures = 0;
function check(what, got, want) {
    total++;
    const ok = JSON.stringify(got) === JSON.stringify(want);
    if (!ok) failures++;
    console.log(
        (ok ? 'PASS  ' : 'FAIL  ') +
            what +
            (ok ? '' : ': got ' + JSON.stringify(got) + ', want ' + JSON.stringify(want))
    );
}
const checkBool = (what, ok) => check(what, !!ok, true);
const text = (...at) => fs.readFileSync(path.join(__dirname, '..', ...at), 'utf8');
// The parts occur in the text in this order, each after the one before it.
function inOrder(where, parts) {
    let from = 0;
    for (const part of parts) {
        const i = where.indexOf(part, from);
        if (i < 0) return false;
        from = i + part.length;
    }
    return true;
}
const html = text('g6_bench.html');

// ───────────────────────── what the page sends ─────────────────────────
console.log('\n=== what the page sends ===');
checkBool(
    'the page takes its range from the mode record at Connect',
    /if \(mode && !st\.rangeRead\) \{\s+st\.range = mode\.allOnRange <= Wire\.RANGE_MAX \? mode\.allOnRange : 0;/.test(
        html
    )
);
checkBool(
    'the page always names the range for all-on',
    html.includes("await command('All on at range ' + st.range, Wire.encodeAllOn(st.range));") &&
        html.split('Wire.encodeAllOn(').length - 1 ===
            html.split('Wire.encodeAllOn(st.range)').length - 1
);
checkBool(
    'the page asks for no pattern file while it knows that a display is on, or was on at the selection',
    /if \(onAtStart \|\| displayOn\(\)\) \{ st\.patNoPreview = true; \$\('patInfo'\)\.textContent = head \+ NEEDS_DARK; return; \}\s+try \{/.test(
        html
    )
);
checkBool(
    'a pattern file is read by the session, up to the size of a preview, and not past a Stop or another selection',
    inOrder(html, [
        'await session.readPatternFile(p.index, {',
        'maxBytes: PREVIEW_MAX_BYTES',
        'cancelled: () => token !== st.patToken || !live(gen)'
    ])
);
check(
    'the page asks for the controller info in one place',
    html.split('encodeGetControllerInfo()').length - 1,
    1
);
check(
    'and for the calibration record in one place',
    html.split('encodeGetAnalogCal()').length - 1,
    1
);
checkBool(
    'the value and the status line take the supply current from one place, a mean',
    html.split('supplyNow()').length - 1 === 3 &&
        /supMean\.add\(s, t\)/.test(html) &&
        !/traces\.sup\.push\(s\.supplyMa\)/.test(html)
);
checkBool('the page reads samples with the drain', /Core\.drainSamples\(cursor/.test(html));
checkBool(
    'at least 50 times a second',
    Number((/const SAMPLE_POLL_MS = (\d+);/.exec(html) || [])[1]) <= 20
);
checkBool(
    'the page sends no timed trial of its own',
    !/encodeTrialParams\(\{[^}]*duration/.test(html)
);
checkBool('and no duty', !/duty:/.test(html.replace(/duty3|duty4|pwmDuty/g, '')));
checkBool(
    'Run asks again whether the display was stopped right before the run starts',
    /stillWanted\(\);\s+summary = await session\.runSequence\(/.test(html)
);
checkBool(
    'the page reads the panel list whole, in one place',
    html.split('Core.readPanelList(').length - 1 === 1 &&
        html.split('Wire.decodePanelInventory(').length - 1 === 1
);
// The lead of the frame-number output (a firmware constant that has changed twice) stays out.
check(
    'the lead of the frame-number output is not built into the page or its modules',
    [
        'g6_bench.html',
        'js/g6/checks.js',
        'js/g6/wire.js',
        'js/g6/frame.js',
        'js/g6/link.js',
        'js/g6/session.js'
    ].filter((f) =>
        /1\.2 ?ms|1200 ?(us|µs)|0\.45 ?ms|0\.5 ?ms|[45]\d0 ?(us|µs)|playback_lead|\blead\b/i.test(
            text(f)
        )
    ),
    []
);

// ───────────────────────── panels, tables, and the hardware pass ─────────────────────────
console.log('\n=== panels, window tables, and the hardware pass ===');
{
    checkBool(
        'the page logs the build at Connect',
        /Core\.buildText\(st\.mode\.boardId, st\.info\)/.test(html)
    );
    checkBool(
        'the page shows the reply line after Read panels',
        /Core\.replyLine\(recs, st\.replySum\)/.test(html)
    );
    // The hardware pass is in four files; the checks read them as one text, in this order.
    const hwFile = (f) =>
        fs.readFileSync(path.join(__dirname, '..', 'scripts', 'studio-smoke', f), 'utf8');
    const hwEnd = hwFile('g6_bench_hw_end.py');
    const hw = [
        hwFile('g6_bench_hw_guard.py'),
        hwFile('g6_bench_hw_bridge.py'),
        hwEnd,
        hwFile('g6_bench_hw.py')
    ].join('\n');
    checkBool(
        'the hardware pass shows nothing brighter than range 2',
        /RANGE_MIN = 2\b/.test(hw) && /if not RANGE_MIN <= args\.range <= 6:/.test(hw)
    );
    // What the pass may send is tested by execution in tests/test-g6-bench-hw-bridge.py
    // (the bridge and its guard, with requests built by the page's own encoders). Here:
    // the two lines of the script that the rest hangs on.
    {
        // In the `finally` of the pass: the script's own Stop is the first thing that is
        // awaited, and in own_stop() the device comes before the first word of the report.
        const fin = hw.indexOf("flags['cleanup'] = True  # from here a signal does not interrupt");
        const stop = hw.indexOf('left = await own_stop(bridge, guard, fl, rep)');
        const shot = hw.indexOf(
            "await asyncio.wait_for(p.shot(os.path.join(out, 'hw-99-at-the-end.jpg')), 5)"
        );
        const between = hw.slice(fin, stop);
        checkBool(
            'the hardware pass sends its own Stop before its diagnostics, and awaits nothing before it',
            fin > 0 && stop > fin && shot > stop && !/\bawait\b|rep\.|print\(/.test(between)
        );
        // own_stop and leave_dark are read from their own file.
        const own = hwEnd.slice(hwEnd.indexOf('async def own_stop('));
        checkBool(
            'in own_stop the device comes before the first word of the report',
            own.length > 500 &&
                own.indexOf('leave_dark(bridge, fl, left)') > 0 &&
                own.indexOf('bridge.take()') > 0 &&
                own.indexOf('rep.') > 0 &&
                own.indexOf('leave_dark(bridge, fl, left)') < own.indexOf('rep.') &&
                own.indexOf('bridge.take()') < own.indexOf('rep.')
        );
        const dark = hwEnd.slice(
            hwEnd.indexOf('async def leave_dark('),
            hwEnd.indexOf('async def own_stop(')
        );
        checkBool(
            'leave_dark prints nothing and writes no file',
            dark.length > 500 && !/rep\.|print\(|open\(/.test(dark)
        );
    }
    checkBool(
        'the hardware pass has a guard on the wire: an allow list with the range of the pass as its floor, armed by the pass',
        /guard = Guard\(args\.range, ao=bool\(args\.ao or args\.tee\), dio=\[c for c in args\.dio if c in '12'\], d34=args\.d34, windows=args\.windows,\n\s+qwiic=bool\(args\.qwiic or args\.expect_qwiic\), need_frame=alone\)/.test(
            hw
        ) &&
            hw.indexOf('io_pre = await dio_fresh()') > 0 &&
            hw.indexOf('io_pre = await dio_fresh()') <
                hw.indexOf('guard.arm(displays=show_ok, since=seen0, proof_since=proof0)') &&
            (hw.match(/guard\.arm\(/g) || []).length === 1 &&
            // the read it is armed on has a request number of its own (asked of the bridge)
            inOrder(hw, [
                'seen0, proof0 = guard.mode_n, guard.mode_proof_n',
                'bridge.protect(0x1E)',
                'await mode_rec()',
                'guard.arm(displays=show_ok, since=seen0, proof_since=proof0)'
            ]) &&
            (hw.match(/bridge\.protect\(/g) || []).length === 1 &&
            hw.indexOf("raise RuntimeError('a display is running on the controller") > 0 &&
            hw.indexOf("raise RuntimeError('a display is running on the controller") <
                hw.indexOf('guard.arm(displays=show_ok, since=seen0, proof_since=proof0)') &&
            // the one bridge of the pass has that guard (a bridge without one forwards everything)
            /\n    bridge = Bridge\(dev, trace, guard, token=token\)\n/.test(hw) &&
            (hw.match(/\bBridge\(/g) || []).length === 1 &&
            !/allon[-_]sha/.test(hw) &&
            !/NEVER = \{/.test(hw)
    );
    checkBool(
        'the hardware pass grants a digital output on the wire only for its own check, and has a watchdog outside the event loop',
        /why = guard\.grant_dio\(n, d34_absent=/.test(hw) &&
            /guard\.revoke_dio\(n\)/.test(hw) &&
            /why34 = guard\.grant_d34\(since=seen0\)/.test(hw) &&
            // a grant that is refused: nothing is noted to be put back, nothing is changed
            inOrder(hw, [
                'why34 = guard.grant_d34(since=seen0)',
                "rep.skip('Digital IO 3 and 4', why34)",
                "fl['d34'] = (io1['d34Code'], io1['edges'])",
                "await set_value('#d34Mode', 'outputs')"
            ]) &&
            (hw.match(/fl\['d34'\] = \(/g) || []).length === 1 &&
            /guard\.revoke_d34\(\)/.test(hw) &&
            /dog = Watchdog\(args\.max_seconds \+ 90,/.test(hw) &&
            /stall=30\.0\)/.test(hw) &&
            /dog\.start\(\)/.test(hw)
    );
    {
        const apply = html.slice(
            html.indexOf("on('btnWinApply', 'click'"),
            html.indexOf("on('btnWinRevert', 'click'")
        );
        // Each text must be there (a position of -1 would pass an "is before" test), in this order.
        checkBool(
            'the page applies a test table only to panels whose table it has read and can set again',
            inOrder(apply, [
                "Wire.revertibleTable(await readPanelTable(p, 'Window-table test', gen))",
                'const t = Core.windowTargets(list.panels, {',
                'if (!t.apply.length) throw new Error(',
                'if (!st.winBefore.has(p)) st.winBefore.set(p, read.get(p));',
                'if (read.has(p)) st.winBefore.delete(p);',
                "await applyWindows(Core.toRanges(t.apply), mode, windows, 'Apply the table to', gen, {",
                'onSend: keep,',
                'onUnsent: unkeep',
                '} finally {',
                'winCheck();'
            ]) &&
                (apply.match(/await applyWindows\(/g) || []).length === 1 &&
                (apply.match(/st\.winBefore\.set\(/g) || []).length === 1 &&
                !/toRanges\(list\.panels\)/.test(apply) &&
                !/catch/.test(apply)
        );
        const lock = html.slice(
            html.indexOf('async function busy('),
            html.indexOf('const sleep = ')
        );
        checkBool(
            'the busy lock is released only by the operation that took it (a disconnect clears it, and another operation may hold it by then)',
            inOrder(lock, [
                'const mine = (st.busyOwner = {});',
                '} finally {',
                'if (st.busyOwner === mine) {',
                "st.busy = '';"
            ]) &&
                (html.match(/st\.busy = ''/g) || []).length === 2 &&
                /st\.busy = '';\s+st\.busyOwner = null;\s+st\.tableOpen = null;/.test(html)
        );
        const tables = html.slice(
            html.indexOf('async function readPanelTable('),
            html.indexOf("on('btnWinApply', 'click'")
        );
        checkBool(
            'after a table request that got no answer none is sent on that connection, a request the link never wrote is not kept, and a panel that gave no valid reply is read after a Stop, right after its range',
            inOrder(tables, [
                'mustBeLive(gen, what);',
                'refuseIfTablesOff(what);',
                'const bytes = Wire.encodeGetPanelWindows(p);',
                'try {',
                'await ask(bytes, { timeoutMs: 2000 })',
                "if (!live(gen) || (e && e.code === 'ARENA_NOT_SENT')) throw e;",
                "st.tableOpen = { write: false, panels: ' ' + p };",
                'throw new Error(what + ',
                "st.stopOwed = 'Panel ' + p + ' gave no valid reply to a table read';",
                "await stopAll(what + ': panel ' + p + ' gave no valid reply');",
                'async function afterNoReply(panels, what, gen) {',
                "st.stopOwed = 'Panel' + (panels.length === 1 ? ' ' : 's ') +",
                'await stopAll(what);',
                'await readPanelTable(p, what, gen);',
                'mustBeLive(gen, what);',
                'refuseIfTablesOff(what);',
                'if (h.onSend) h.onSend(r);',
                'const was = st.winUnsure;',
                "st.winUnsure = what + ' ' + name;",
                'res = Wire.decodeSetPanelWindows(',
                'if (!res || res.first !== r.first || res.last !== r.last) throw new Error(',
                'if (e && e.refusal) {',
                'st.winUnsure = was;',
                'if (h.onUnsent) h.onUnsent(r);',
                "} else if (live(gen) && !(e && e.code === 'ARENA_NOT_SENT')) {",
                'st.tableOpen = { write: true, panels: name.slice(5) };',
                'if (p.code === 1) noReply.push(p.panel);',
                'if (done.length === res.panels.length) st.winUnsure = was;',
                'if (h.onDone) h.onDone(done);',
                'if (noReply.length) await afterNoReply(noReply, what, gen);'
            ]) &&
                /onDone: \(ps\) => ps\.forEach\(\(p\) => st\.winBefore\.delete\(p\)\)/.test(html) &&
                !/if \(ok === n\) st\.winBefore\.clear\(\);/.test(html) &&
                // every table request of the page goes through the two guarded functions
                (html.match(/Wire\.encodeGetPanelWindows\(/g) || []).length === 1 &&
                (html.match(/Wire\.encodeApplyPanelWindows\(/g) || []).length === 1 &&
                !/encodeGetPanelWindows/.test(hw) &&
                /await window\.G6Bench\.readPanelTable\(/.test(hw) &&
                /window\.G6Bench\.readPanelTable = \(panel\) =>\s+busy\('Table read', \(\) => readPanelTable\(panel, 'Table read', st\.gen\)\);/.test(
                    html
                ) &&
                // which table the panels run: taken back in two places only, and dropped with the kept tables
                (html.match(/st\.winUnsure = was;/g) || []).length === 2 &&
                (html.match(/st\.winUnsure = '';/g) || []).length === 1 &&
                /if \(!st\.winBefore\.size\) st\.winUnsure = '';/.test(html) &&
                !/await sleep\(3000\)/.test(tables)
        );
        checkBool(
            'the tables kept for Revert are dropped by no connection, and used only on the connection or the controller they were read from; no display starts while a table request has no answer, the tables are not known, or a Stop is owed',
            inOrder(html, [
                'function refuseIfModeBad(what) {',
                "if (st.tableOpen) throw new Error(what + ': ' + tablesOff());",
                "if (st.winUnsure && !keptForOther()) throw new Error(what + ': ' + unsureText());",
                'if (st.stopOwed) throw new Error(',
                "st.stopOwed = '';",
                'function teardown() {',
                'st.tableOpen = null;',
                'async function initController(gen) {',
                'const keptHere = () => !st.winBefore.size || st.winGen === st.gen || !!(st.info && st.info.mac && st.info.mac === st.winMac);',
                'const keptForOther = () =>',
                "refuseIfTablesOff('Window-table test');",
                "refuseIfKeptElsewhere('Window-table test');",
                "await stopAll('Window-table test');",
                "mustBeLive(gen, 'Window-table test');",
                'st.winMac = st.info ? st.info.mac : null;',
                'st.winGen = st.gen;',
                "refuseIfTablesOff('Revert window tables');",
                "refuseIfKeptElsewhere('Revert window tables');",
                "await stopAll('Revert window tables');",
                "mustBeLive(gen, 'Revert window tables');"
            ]) &&
                // no connection drops the kept tables: only a page load does
                (html.match(/st\.winBefore\.clear\(\)/g) || []).length === 0 &&
                (html.match(/st\.stopOwed = '';/g) || []).length === 1 &&
                /if \(r && !r\.ok\) throw new Error\('the controller refused Stop/.test(html)
        );
        checkBool(
            'the hardware pass grants one panel for the window-table test, on the table it read on the wire, and keeps that table before the first change',
            inOrder(hw, [
                "elif not (await usable('#btnWinApply'))['ok']:",
                'n_t = guard.table_n',
                'before = await win_fresh(first)',
                'why_t = guard.grant_table(first, since=n_t)',
                'found = guard.table_found',
                "fl['win'] = (first, found[0], found[1])",
                'test = guard.table_test',
                "await set_value('#winPanels', str(first), 'input')",
                'n_set = guard.set_n',
                "await click('#btnWinApply')",
                'rep.check(guard.set_n == n_set + 1 and guard.set_seen == done_ok, ',
                "await act('#btnWinRevert', 'window table: Revert')",
                'rep.check(guard.set_n == n_set + 1 and guard.set_seen == done_ok, ',
                'after = await table_wire(first)',
                "raise RuntimeError('panel %s does not have its earlier window table after Revert",
                'guard.revoke_table()'
            ]) &&
                (hw.match(/click\('#btnWinApply'\)/g) || []).length === 1 &&
                (hw.match(/guard\.grant_table\(/g) || []).length === 1
        );
        checkBool(
            'the hardware pass keeps the PWM period it read on the wire before it changes it, and does not make the ports inputs when the period could not be put back',
            inOrder(hw, [
                "raise RuntimeError('a PWM runs on Digital IO 3 / 4",
                'why_not = guard.arm(displays=show_ok, since=seen0, proof_since=proof0)',
                'pwm0 = await pwm_wire()',
                "fl['pwm'] = pwm0['period']",
                "await act('#btnPwmSet', 'PWM')",
                'await put_back(pwm_back(), ',
                "if not back['pwm'] and not flags.get('cleanup'):",
                "raise RuntimeError('the PWM period of Digital IO 3 / 4 could not be put back",
                'async def d34_back():'
            ]) && (hw.match(/act\('#btnPwmSet'/g) || []).length === 1
        );
        checkBool(
            'the hardware pass sets a Digital IO 1 / 2 output to off for the check of 3 / 4 only with a grant, notes the role first, and takes the grant back before 3 / 4 may be outputs',
            inOrder(hw, [
                'if args.d34_free:',
                "why = guard.grant_dio(n, d34_absent=(at['d34'] == 'none' and not at['hasD34']), since=seen0)",
                "fl['roles'][n] = io0['codes'][n - 1]  # before the change: the end puts it back",
                "done = await set_value(f'#d{n}Role', 'off')",
                'guard.revoke_dio(n)  # while 3 / 4 are driven',
                'why34 = guard.grant_d34(since=seen0)',
                'for n, role, sel_before in freed:',
                "why = guard.grant_dio(n, d34_absent=(at['d34'] == 'none' and not at['hasD34']), since=seen0)",
                'await put_back(role_back(n, role, sel_before), '
            ]) &&
                /if args\.d34 and args\.d34_free:\n(\s+#.*\n)+\s+guard\.dio = guard\.dio \| frozenset\(\(1, 2\)\)/.test(
                    hw
                ) &&
                (hw.match(/'off'\)/g) || []).length === 1
        );
        checkBool(
            'the end of the hardware pass reads the PWM record and the panel table again, the PWM before the direction of the ports',
            inOrder(
                hw.slice(hw.indexOf('async def leave_dark('), hw.indexOf('async def own_stop(')),
                [
                    "pwm = fl.get('pwm')",
                    "bytes([0x05, 0x92]) + pwm.to_bytes(4, 'little')",
                    "await bridge.direct(GET_PWM, 'script reads the PWM record after the period (0x93)', tries=2)",
                    'elif pwm_now is None:',
                    "d34 = fl.get('d34')",
                    'bytes([0x03, 0xAE, d34[0], d34[1] or 0])',
                    'await bridge.direct(GET_D34, ',
                    "win = fl.get('win')",
                    'async def stop_after():',
                    'await bridge.direct_stop()',
                    'async def read(what):',
                    "if not ok and res['stopped'] is not False:",
                    'await stop_after()',
                    "elif not fl.get('win_changed') or (",
                    'elif not quiet:',
                    "res['not_put_back'].append(",
                    'panel_table_frame(panel, mode, times)',
                    'if not took:',
                    'await stop_after()',
                    'if quiet:',
                    "'script reads the table of panel %d again (0xDC)'"
                ]
            )
        );
        checkBool(
            'the hardware pass ends before it changes anything when a PWM runs, and Apply and Revert must finish',
            inOrder(hw, [
                "raise RuntimeError('a PWM runs on Digital IO 3 / 4",
                'guard.arm(displays=show_ok',
                "ended = [await wait_for(p, f'!{ST}.busy', 30, 0.25)]",
                "ended[1] = await wait_for(p, f'!{ST}.busy', 30, 0.25)",
                "rep.check(all(ended) and not refused(since) and 'failed' not in since.lower(), "
            ])
        );
    }
    checkBool(
        'the hardware pass reads the page log by counted lines, not by characters on the screen',
        /window\.G6Bench\.logMark\(\)/.test(hw) &&
            /window\.G6Bench\.logSince\(%d\)/.test(hw) &&
            !/getElementById\('log'\)\.innerText\.(length|slice)/.test(hw) &&
            /window\.G6Bench\.logMark = \(\) => log\.total;/.test(html)
    );
    checkBool(
        'Qwiic transfers write no line each to the page log',
        /Q\.createBus\(\(c, o\) => session\.send\(c, o\), \{ Wire, sendOpts: \{ silent: true, quiet: true \} \}\)/.test(
            html
        )
    );
    checkBool(
        'the page forgets what it read from the panels when the connection ends',
        /st\.panels = \[\];\n    st\.replySum = null;\n    st\.panelSel = null;\n    renderPanels\(\);/.test(
            html
        )
    );
    checkBool(
        'the hardware pass answers No to the page unless Digital IO 3 / 4 were asked for',
        /window\.confirm = \(\) => false; true'\)  # the page's one question/.test(hw) &&
            (hw.match(/window\.confirm = \(\) => true/g) || []).length === 1
    );
}

// ───────────────────────── page: link chip, panel scan order ─────────────────────────
console.log('\n=== page: the link chip and the order of Read panels ===');
{
    checkBool(
        'the link chip is in the status line, with a hover text',
        /<span class="chip" id="stLink" title="[^"]{40,}" hidden><\/span>/.test(html)
    );
    const poller = html.slice(
        html.indexOf('statusPoller = Load.createPoller('),
        html.indexOf('statusPoller.start();')
    );
    checkBool(
        'the counters are read by the status poller, quietly',
        inOrder(poller, [
            'Wire.decodeLinkCounters(await poll(Wire.encodeGetLinkCounters()))',
            'linkWatch();',
            'renderStatus();'
        ])
    );
    check(
        'the request is sent from two places only: Connect and the poller',
        html.split('Wire.encodeGetLinkCounters()').length - 1,
        2
    );
    checkBool(
        'the first read of a connection is the base, and a disconnect forgets both',
        html.includes(
            'st.link = st.linkBase = st.linkLast = Wire.decodeLinkCounters(await ask(Wire.encodeGetLinkCounters()));'
        ) && html.includes('st.link = st.linkBase = st.linkLast = null;')
    );
    checkBool(
        'the poller moves the base for good when the counts went back, and shows a failed read as not read',
        inOrder(poller, [
            'const lc = Wire.decodeLinkCounters(await poll(Wire.encodeGetLinkCounters()));',
            'const rb = Core.linkRebase(st.linkBase, st.link || st.linkLast, lc);',
            'st.linkBase = rb.base;',
            "st.linkFrom = 'restart';",
            'st.link = lc;'
        ])
    );
    checkBool(
        'a click says what the counts are counted from afterwards',
        html.includes("st.linkFrom = 'click';") &&
            html.includes('Core.linkDetail(ld, st.link, st.linkFrom)') &&
            html.includes("Core.linkFromText(st.linkFrom) + '.'")
    );
    const read = html.slice(
        html.indexOf("on('btnReadPanels'"),
        html.indexOf('function renderPanels()')
    );
    checkBool(
        'Read panels: the controller checks which panels answer before the list is read',
        inOrder(read, [
            "await stopAll('Read panels');",
            'Wire.encodeStartIdentitySweep()',
            'st.inv = await readInventory();',
            'if (!st.inv) {',
            'throw new Error(',
            'const recs = [];'
        ])
    );
    check(
        'the identity read is asked for in one place, and no other scan',
        [
            html.split('encodePanelInventoryScan').length - 1,
            html.split('Wire.encodeStartIdentitySweep()').length - 1
        ],
        [0, 1]
    );
    checkBool(
        'Connect says when the list is not scanned',
        html.includes(
            "if (st.inv && !Core.panelsScanned(st.inv)) say('warn', Core.NOT_SCANNED_TEXT);"
        )
    );
}

// ───────────────────────── page wiring ─────────────────────────
console.log('\n=== page ===');
{
    const modules = ['frame', 'wire', 'link', 'runner', 'session', 'checks'];
    const tags = Array.from(
        html.matchAll(/<script src="js\/g6\/(\w+)\.js\?v=([\w.-]+)"><\/script>/g)
    );
    check(
        'the six modules of js/g6 load as classic scripts, in this order',
        tags.map((m) => m[1]),
        modules
    );
    check('as one set, with one cache token', new Set(tags.map((m) => m[2])).size, 1);
    checkBool(
        'connection and Stop are in a classic script, before the module block',
        html.indexOf('id="g6-classic"') > 0 &&
            html.indexOf('id="g6-classic"') < html.indexOf('<script type="module"')
    );
    checkBool(
        'the page uses the one shared session',
        html.includes('const session = window.G6Session.shared();')
    );
    check(
        "nothing of the other pages' stack is on the page",
        html.match(/js\/arena-[\w-]+\.js|window\.Arena\w+/g),
        null
    );
    check(
        'every encoder and decoder the page names is in js/g6/wire.js',
        Array.from(new Set(Array.from(html.matchAll(/\bWire\.(\w+)/g), (m) => m[1]))).filter(
            (n) => !(n in require('../js/g6/wire.js'))
        ),
        []
    );
    checkBool(
        'the page has no raw file reader of its own',
        !/sendBulkRead|encodeGetPatternFile\b|encodeGetSdArchive/.test(html)
    );
    checkBool('no command stores a window table', !/0xdd[^\n]*\b0x0[12]\b|encodeStore/i.test(html));
    checkBool(
        'the simulator is loaded only on request',
        /sim=1/.test(html) && /G6StudioSim/.test(html)
    );
    checkBool(
        'the footer is one line: name, version, time, GitHub',
        /G6 Bench v\d+\.\d+ \| \d{4}-\d{2}-\d{2} \d{2}:\d{2} ET/.test(html)
    );
    const index = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
    checkBool('the page is not linked from the index', !/g6_bench|g6_studio/.test(index));
    for (const id of [
        'btnConnect',
        'btnStop',
        'modeSel',
        'rangeSel',
        'btnAllOn',
        'btnAllOff',
        'btnShowFrame',
        'patList',
        'btnPlay',
        'aoMv',
        'btnReadPanels',
        'btnWinApply',
        'btnWinRevert',
        'btnOpenProtocol',
        'btnRun',
        'btnSaveLog',
        'log'
    ])
        checkBool('#' + id + ' exists', html.includes('id="' + id + '"'));
    const missingTitle = (html.match(/<(button|select|input)\b[^>]*>/g) || []).filter(
        (t) => !/\btitle=/.test(t) && !/type="file"/.test(t)
    );
    check('every button, select and input has a tooltip', missingTitle, []);
}

console.log(`\n=== Summary ===\n${total - failures} / ${total} checks passed`);
process.exit(failures > 0 ? 1 : 0);
