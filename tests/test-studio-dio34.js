#!/usr/bin/env node
/**
 * Tests for js/studio-dio34.js — the pure helpers behind the Arena Studio's
 * "Digital IO 3/4" controls: when to show them, what the rig asks for, whether
 * edges are reaching a log, and the recent-edges readout. Also checks that the
 * Studio page wires the gate, the setting and the replay freeze. No hardware.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const D = require('../js/studio-dio34.js');
const T = require('../js/arena-telemetry.js');
const Wire = require('../js/arena-wire-g6.js');
const Registry = require('../js/plugin-registry.js');

let totalChecks = 0;
let failures = 0;
function check(name, got, expected) {
    totalChecks++;
    const ok = JSON.stringify(got) === JSON.stringify(expected);
    console.log(
        `  ${ok ? 'PASS' : 'FAIL'}  ${name}: got ${JSON.stringify(got)}, expected ${JSON.stringify(expected)}`
    );
    if (!ok) failures++;
}
function checkBool(name, ok, info) {
    totalChecks++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${info ? ' — ' + info : ''}`);
    if (!ok) failures++;
}

const rigWith = (dio) => Registry.parseRigIo({ io: { dio } });
const rigInputs = rigWith([
    { port: 3, role: 'in', edges: 'rising' },
    { port: 4, role: 'in', edges: 'both' }
]);
const status = (o) =>
    Object.assign(
        {
            present: true,
            recording: true,
            mode: 'inputs',
            edge3: 'off',
            edge4: 'off',
            level3: 0,
            level4: 0,
            overflowEpisodes: 0
        },
        o
    );

console.log('=== availability: firmware bit, board build, rig declaration ===');
{
    const fv = { dio34: true };
    check(
        'no firmware record → hidden',
        D.availability({ firmwareVersion: null, status: status(), rigIo: rigInputs }).state,
        'hidden'
    );
    check(
        'firmware without 0xCB bit 7 → hidden (never probe)',
        D.availability({ firmwareVersion: { dio34: false }, status: status(), rigIo: rigInputs }),
        { state: 'hidden', reason: 'firmware' }
    );
    check(
        'no GET_DIO34 reply → hidden',
        D.availability({ firmwareVersion: fv, status: null, rigIo: rigInputs }).state,
        'hidden'
    );
    check(
        'a board build without the ports (present = 0) → hidden',
        D.availability({
            firmwareVersion: fv,
            status: status({ present: false }),
            rigIo: rigInputs
        }),
        { state: 'hidden', reason: 'board' }
    );
    check(
        'the rig does not list ports 3/4 (a v1 arena_10-10 board) → undeclared',
        D.availability({
            firmwareVersion: fv,
            status: status(),
            rigIo: rigWith([{ port: 1, role: 'off' }])
        }),
        { state: 'undeclared', reason: 'rig' }
    );
    check(
        'no rig readable → undeclared',
        D.availability({ firmwareVersion: fv, status: status(), rigIo: null }).state,
        'undeclared'
    );
    check(
        'listed with role off still counts as "the BNCs exist"',
        D.availability({
            firmwareVersion: fv,
            status: status(),
            rigIo: rigWith([{ port: 3, role: 'off' }])
        }).state,
        'ready'
    );
    check(
        'firmware + board + rig → ready',
        D.availability({ firmwareVersion: fv, status: status(), rigIo: rigInputs }).state,
        'ready'
    );
}

console.log('\n=== rigDirection: the confirmed direction against the rig file ===');
{
    const inRig = rigWith([
        { port: 3, role: 'in' },
        { port: 4, role: 'in' }
    ]);
    const outRig = rigWith([
        { port: 3, role: 'out_programmable' },
        { port: 4, role: 'out_programmable' }
    ]);
    const d = (mode, rig) => {
        const r = D.rigDirection(mode ? { mode } : null, rig);
        return [r.text, r.differs];
    };
    check('matches the rig: not amber', d('inputs', inRig), ['now: Inputs', false]);
    check('outputs by hand on an inputs rig: amber, names the rig', d('outputs', inRig), [
        'now: Outputs (rig: Inputs)',
        true
    ]);
    check('inputs on an outputs rig: amber', d('inputs', outRig), [
        'now: Inputs (rig: Outputs)',
        true
    ]);
    check('rig does not list the ports: never amber', d('outputs', rigWith([])), [
        'now: Outputs',
        false
    ]);
    check('rig lists them as off: never amber', d('outputs', rigWith([{ port: 3, role: 'off' }])), [
        'now: Outputs',
        false
    ]);
    check('no rig file: never amber', d('outputs', null), ['now: Outputs', false]);
    check('nothing read from the controller: no text', d(null, inRig), ['', false]);
    checkBool(
        'the hover text names Apply rig I/O when they differ',
        /Apply rig I\/O/.test(D.rigDirection({ mode: 'outputs' }, inRig).title)
    );
    const page = require('fs').readFileSync(
        require('path').join(__dirname, '..', 'arena_studio.html'),
        'utf8'
    );
    checkBool(
        'the page draws it from the last confirmed status and the session rig',
        /const dir = D34\.rigDirection\(st, d34\.rigIo\), el = \$\('cDio34NowDir'\);/.test(page) &&
            /el\.classList\.toggle\('differs', dir\.differs\)/.test(page)
    );
}

console.log('\n=== planFromRig: what to send at connect ===');
{
    check('rig without the ports → nothing', D.planFromRig(rigWith([])), null);
    check(
        "both off → nothing (don't touch)",
        D.planFromRig(rigWith([{ port: 3, role: 'off' }])),
        null
    );
    check('inputs with per-port edges', D.planFromRig(rigInputs), {
        mode: 'inputs',
        edge3: 'rising',
        edge4: 'both',
        default3: 0,
        default4: 0
    });
    const plan = D.planFromRig(rigInputs);
    check(
        'the plan encodes to the wire bytes',
        Array.from(Wire.encodeSetDio34(plan.mode, plan.edge3, plan.edge4)),
        [3, 0xae, 0, 0x0d]
    );
    check(
        'outputs need BOTH ports named (output mode drives both connectors)',
        D.planFromRig(
            rigWith([
                { port: 3, role: 'out_programmable' },
                { port: 4, role: 'out_programmable', default: 1 }
            ])
        ),
        { mode: 'outputs', edge3: 'off', edge4: 'off', default3: 0, default4: 1 }
    );
    check(
        'one port as output, the other unlisted → nothing',
        D.planFromRig(rigWith([{ port: 4, role: 'out_programmable', default: 1 }])),
        null
    );
    check(
        'a misspelled role never turns the pair into outputs',
        D.planFromRig(
            rigWith([
                { port: 3, role: 'inn' },
                { port: 4, role: 'out_programmable' }
            ])
        ),
        null
    );
    check(
        'a conflicting declaration → nothing',
        D.planFromRig(
            rigWith([
                { port: 3, role: 'in' },
                { port: 4, role: 'out_programmable' }
            ])
        ),
        null
    );
}

console.log('\n=== recordingState: say clearly when edges are not recorded ===');
{
    check('no status → nothing to say', D.recordingState({ status: null }).level, 'off');
    check(
        'logging off on both ports',
        D.recordingState({ status: status(), draining: true }).level,
        'off'
    );
    check(
        'outputs → off',
        D.recordingState({ status: status({ mode: 'outputs' }), draining: true }).level,
        'off'
    );
    const notRec = D.recordingState({
        status: status({ edge3: 'both', recording: false }),
        draining: true
    });
    check('GET_DIO34 flags bit 1 clear → warn', notRec.level, 'warn');
    checkBool(
        '…and it says NOT being recorded',
        /NOT being recorded/.test(notRec.text),
        notRec.text
    );
    const notDrained = D.recordingState({
        status: status({ edge4: 'rising' }),
        draining: false,
        drainReason: 'bridge not logging'
    });
    check('recorded on the controller but not collected → warn', notDrained.level, 'warn');
    checkBool(
        '…naming the reason',
        /NOT reaching a log/.test(notDrained.text) && /bridge not logging/.test(notDrained.text),
        notDrained.text
    );
    const ok = D.recordingState({
        status: status({ edge3: 'rising' }),
        draining: true,
        pollMs: 50
    });
    check('recorded and collected → ok', ok.level, 'ok');
    checkBool('…with the interval', /every 50 ms/.test(ok.text), ok.text);
}

console.log('\n=== edge log: counts, intervals, lag, re-delivery ===');
{
    const log = D.createEdgeLog({ max: 4 });
    const ev = (seq, tUs, port, level, edgeCount, lagUs) => ({
        seq,
        tUs,
        port,
        level,
        edge: level ? 'rising' : 'falling',
        edgeCount,
        lagUs
    });
    check(
        'push returns how many were new',
        log.push([ev(10, 1_000_000, 3, 1, 1, 20_000), ev(11, 1_000_500, 3, 0, 2, 19_500)]),
        2
    );
    check('same-port interval (pulse width)', log.recent()[1].dtUs, 500);
    check('first edge on a port has no interval', log.recent()[0].dtUs, undefined);
    check('re-delivered records are dropped by seq', log.push([ev(10, 1_000_000, 3, 1, 1, 1)]), 0);
    {
        // A controller reset restarts seq and the edge counts: nothing may be dropped or
        // counted as lost across it.
        const lg = D.createEdgeLog();
        const b = (boot, e) => Object.assign(e, { boot });
        lg.push([b(4, ev(900, 5_000_000, 3, 1, 40, 100))]);
        check(
            'first record after a reboot is kept',
            lg.push([b(5, ev(2, 1_000, 3, 1, 1, 100))]),
            1
        );
        check('a reboot is not counted as lost edges', lg.stats.lost[3], 0);
        check('no interval across a reboot', lg.recent()[1].dtUs, undefined);
        check('dedup still works after the reboot', lg.push([b(5, ev(2, 1_000, 3, 1, 1, 100))]), 0);
    }
    log.push([
        ev(12, 1_010_000, 4, 1, 7, 10_000),
        { seq: 13, tUs: 1_020_000, overflow: true, overflowEpisodes: 1, lagUs: 5_000 },
        ev(14, 1_100_000, 3, 1, 6, 2_000) // count jumped 2 → 6: three records never reached us
    ]);
    check('per-port counts', [log.stats.counts[3], log.stats.counts[4]], [3, 1]);
    check(
        'overflow marker counted, episode kept',
        [log.stats.overflowMarkers, log.stats.overflowEpisodes],
        [1, 1]
    );
    check('a jump in the accepted-edge count = records not collected', log.stats.lost[3], 3);
    check(
        'recent() keeps the newest `max`, oldest first',
        log.recent().map((e) => e.seq),
        [11, 12, 13, 14]
    );
    const lag = log.lagStats();
    check('lag stats over all edges (ms)', [lag.n, lag.medianMs, lag.maxMs], [5, 10, 20]);
    const wrap = D.createEdgeLog();
    wrap.push([ev(1, 0xffffff00, 3, 1, 0xffff, 0), ev(2, 0x00000100, 3, 0, 0, 0)]);
    check('interval across the u32 clock wrap', wrap.recent()[1].dtUs, 0x200);
    check('edge count wraps at 65536 without a false loss', wrap.stats.lost[3], 0);
    log.reset();
    check(
        'reset clears everything',
        [log.recent().length, log.stats.total, log.lagStats().n],
        [0, 0, 0]
    );
    check('…and accepts an old seq again (new connection)', log.push([ev(1, 5, 3, 1, 1, 0)]), 1);
}

console.log('\n=== telemetry block → edge log (the Studio path) ===');
{
    const u16 = (v) => [v & 0xff, (v >> 8) & 0xff];
    const u32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
    const stateRec = (seq, t, kind, code, arg) => {
        const body = [3].concat(u32(seq), u32(t), [kind, code], u16(arg));
        return [body.length + 1].concat(body);
    };
    const recs = [
        stateRec(1, 2_000_000, 15, 0x83, 1),
        stateRec(2, 2_010_000, 15, 0x03, 2),
        stateRec(3, 2_010_100, 7, 0, 4) // sd_open: not an edge
    ];
    const payload = [].concat(
        u32(2_060_000),
        u32(1),
        u16(recs.length),
        u32(0),
        [0],
        [1],
        u16(0),
        ...recs
    );
    const block = T.parseBlock(
        Uint8Array.from([payload.length + 2, 0, 0xa9].concat(payload)),
        Wire
    );
    const log = D.createEdgeLog();
    log.push(T.dioEdges(block));
    check('two edges reach the log', log.stats.counts[3], 2);
    check('10 ms pulse', log.recent()[1].dtUs, 10_000);
    check(
        'readout line',
        D.formatEdge(log.recent()[1]),
        'IO 3 ↓ falling  t 2.010000 s  +10.000 ms'
    );
    check(
        'stats line',
        D.formatStats(log, status({ overflowEpisodes: 0 })),
        'IO 3: 2 edges · IO 4: 0 edges · overflows 0 · delivery lag 55.0 ms median, 60.0 ms max'
    );
    check(
        'overflow marker line',
        D.formatEdge({ overflow: true, overflowEpisodes: 3 }),
        '!! overflow: logging paused on both ports, edges lost (episode 3)'
    );
    check('fmtInterval', [5, 1500, 250_000, 2_500_000].map(D.fmtInterval), [
        '5 µs',
        '1.500 ms',
        '250.0 ms',
        '2.500 s'
    ]);
}

console.log('\n=== run-log event ===');
{
    check(
        'configEvent',
        D.configEvent(status({ edge3: 'both', level4: 1, overflowEpisodes: 2 }), 'rig'),
        {
            event: 'dio34_config',
            source: 'rig',
            mode: 'inputs',
            edges_3: 'both',
            edges_4: 'off',
            level_3: 0,
            level_4: 1,
            recording: true,
            overflow_episodes: 2
        }
    );
    check('configEvent(null) → null', D.configEvent(null), null);
}

console.log('\n=== Studio page wiring ===');
{
    const html = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    const replay = fs.readFileSync(path.join(__dirname, '..', 'js', 'studio-replay.js'), 'utf8');
    const presets = Array.from(html.matchAll(/<select id="fmPollMs"[\s\S]*?<\/select>/g))[0][0];
    check(
        'the Controller events setting offers exactly the presets',
        Array.from(presets.matchAll(/<option value="(\d+)"/g)).map((m) => Number(m[1])),
        T.POLL_PRESETS_MS
    );
    checkBool('the setting is stored per browser', html.includes("'studio_telemetry_poll_ms'"));
    checkBool(
        'no poller start is hard-coded to 100 ms any more',
        !/poller\.start\(100\)/.test(html)
    );
    checkBool(
        'the telemetry poller gets the Worker-backed timer',
        /timer: window\.ArenaRunnerG6 && window\.ArenaRunnerG6\.sleepTimer/.test(html)
    );
    checkBool('replay freezes the new logging row', replay.includes("'#fmPollRow'"));
    checkBool(
        'the helper module is loaded as a classic script',
        /<script src="js\/studio-dio34\.js"><\/script>/.test(html)
    );
    checkBool(
        'every GET_DIO34 send sits behind the firmware gate',
        (() => {
            // d34Read is the only quiet reader; its callers check d34HasFw()/availability first.
            const reads = html.match(/Wire\.encodeGetDio34\(\)/g) || [];
            return (
                reads.length === 2 &&
                /function d34HasFw\(\)[\s\S]{0,200}fv\.dio34/.test(html) &&
                /dio34: Studio\.dio34 && Studio\.dio34\.hasFirmware \? Wire\.decodeDio34/.test(
                    html
                ) &&
                /get hasFirmware\(\) \{\s*return d34HasFw\(\);/.test(html)
            );
        })()
    );
    checkBool(
        'the gate needs a firmware read from THIS connection',
        /d34\.fwFresh && fv && fv\.dio34/.test(html)
    );
    checkBool(
        'controls and hint start hidden',
        /<div id="cDio34" hidden>/.test(html) && /id="cDio34Hint" hidden/.test(html)
    );
    for (const id of [
        'cDio34In',
        'cDio34Out',
        'cDio34Edge3',
        'cDio34Edge4',
        'cDio34Lvl3',
        'cDio34Lvl4',
        'cDio34Edges',
        'cDio34Stats',
        'cDio34Note',
        'cDio34O3High',
        'cDio34O4High',
        'fmPollMs'
    ]) {
        const m = html.match(new RegExp('<[^>]*id="' + id + '"[^>]*>'));
        checkBool('#' + id + ' exists and has a tooltip', !!(m && /title="/.test(m[0])));
    }
    checkBool(
        'edges reach the readout from the telemetry drain',
        /Studio\.dio34\.onBlock\(block\)/.test(html)
    );
    checkBool(
        'the run-start controller snapshot records the pair',
        /dio34: Studio\.dio34 && Studio\.dio34\.hasFirmware/.test(html)
    );
    checkBool(
        'one confirm guards every switch to outputs (Console and rig file)',
        (html.match(/confirm\('Make Digital IO 3 and 4 both OUTPUTS\?/g) || []).length === 1 &&
            (html.match(/d34ConfirmOutputs\(/g) || []).length === 3
    );
    checkBool(
        'the rig path uses the checked configuration path, not raw sends',
        !/session\.send\(Wire\.encodeSetDio34/.test(html) &&
            /await d34Configure\(plan\.mode, plan\.edge3, plan\.edge4, 'rig'/.test(html)
    );
}

// ── PWM on Digital IO 3/4 ──
{
    const eq = (name, got, expected) =>
        checkBool(name, JSON.stringify(got) === JSON.stringify(expected), JSON.stringify(got));
    const studio = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    eq(
        'gate: the feature',
        [D.pwmSupported(['dio34_pwm']), D.pwmSupported(['panel_tail']), D.pwmSupported(null)],
        [true, false, false]
    );
    eq(
        'percent → thousandths',
        ['0', '25', '12.34', 100, '100.1', '-1', 'x', ''].map(D.pctToDuty),
        [0, 250, 123, 1000, null, null, null, 0]
    );
    eq('thousandths → percent', [0, 250, 1000].map(D.dutyToPct), [0, 25, 100]);
    eq('Hz → microseconds', [1000, '50', 1, 10000, 3, 0.5, 10100, 0, 'x'].map(D.hzToPeriodUs), [
        1000,
        20000,
        1000000,
        100,
        333333,
        null,
        null,
        null,
        null
    ]);
    eq('frequency text', [1000, 20000, 100, 1000000, 333333].map(D.formatHz), [
        '1 kHz',
        '50 Hz',
        '10 kHz',
        '1 Hz',
        '3 Hz'
    ]);
    const st = { duty3: 250, duty4: 1000, periodUs: 1000 };
    eq(
        'port text',
        [
            D.pwmPortText(st, 3),
            D.pwmPortText(st, 4),
            D.pwmPortText({ duty3: 0, duty4: 0, periodUs: 1000 }, 3),
            D.pwmPortText(null, 3)
        ],
        ['PWM 25.0 % at 1 kHz', 'HIGH', 'LOW', '']
    );
    eq(
        'switching',
        [D.pwmActive(st, 3), D.pwmActive(st, 4), D.pwmActive(null, 3)],
        [true, false, false]
    );
    eq(
        'only switching ports are set to 0 % on Disconnect',
        [
            D.pwmPortsToStop(st),
            D.pwmPortsToStop({ duty3: 0, duty4: 1000, periodUs: 1000 }),
            D.pwmPortsToStop({ duty3: 1, duty4: 999, periodUs: 1000 }),
            D.pwmPortsToStop(null)
        ],
        [[3], [], [3, 4], []]
    );
    eq(
        'a switching state survives a closed gate, so Disconnect can still stop it',
        [
            D.pwmKeepOnGateLoss(st) === st,
            D.pwmKeepOnGateLoss({ duty3: 0, duty4: 1000, periodUs: 1000 }),
            D.pwmKeepOnGateLoss(null)
        ],
        [true, null, null]
    );
    checkBool(
        'the page keeps that state when the gate closes',
        studio.includes(
            'd34.pwm = D34 && D34.pwmKeepOnGateLoss ? D34.pwmKeepOnGateLoss(d34.pwm) : null;'
        ) && !studio.includes('if (!d34PwmHas()) { d34.pwm = null; return null; }')
    );
    checkBool(
        'a 1 µs on time is called out',
        D.pwmCaution(1, 1000).includes('on time is under 3 µs')
    );
    checkBool(
        'a 1 µs off time is called out',
        D.pwmCaution(999, 1000).includes('off time is under 3 µs')
    );
    checkBool(
        'coarse steps at 10 kHz are called out',
        D.pwmCaution(500, 100) === 'At 10 kHz one step is 1 % of the period.'
    );
    eq(
        'no caution for an ordinary duty, LOW or HIGH',
        [D.pwmCaution(250, 1000), D.pwmCaution(0, 100), D.pwmCaution(1000, 100)],
        ['', '', '']
    );

    const has = studio.slice(
        studio.indexOf('function d34PwmHas()'),
        studio.indexOf('function d34PwmAccept(pw)')
    );
    checkBool(
        'PWM is shown only with the feature, the ports present and the pair as outputs',
        has.includes('D34.pwmSupported(Studio.features)') &&
            has.includes("d34.avail.state === 'ready'") &&
            has.includes('d34.pwm.present') &&
            has.includes("d34.status.mode === 'outputs'")
    );
    checkBool(
        'the read is quiet and sits behind the gate',
        /async function d34PwmRead\(opts\) \{\s*if \(!d34PwmHas\(\)\) \{[\s\S]{0,420}return null;\s*\}/.test(
            studio
        ) &&
            studio.includes(
                'Wire.encodeGetDio34Pwm(), Object.assign({ timeoutMs: 2000, silent: true }, opts || {})'
            )
    );
    checkBool(
        'every PWM request goes through one function that checks the gate and reads the reply',
        (studio.match(/Wire\.encodeSetDio34Pwm(Duty|Period)\(/g) || []).length === 4 &&
            /async function d34PwmSet\(bytes, label\) \{\s*if \(!d34PwmShown\(\)\) return false;/.test(
                studio
            ) &&
            studio.includes('const pw = resp ? Wire.decodeDio34Pwm(resp) : null;')
    );
    checkBool(
        'Disconnect sets a switching output to 0 % before the link closes',
        /Studio\.dio34\.stopPwm\(\); \} catch[\s\S]{0,400}Studio\.session\.disconnect\(\)/.test(
            studio
        ) && studio.includes('for (const port of D34.pwmPortsToStop(d34.pwm)) {')
    );
    checkBool(
        'a closing page tries too',
        studio.includes("window.addEventListener('pagehide', () => { d34StopPwm(); });")
    );
    checkBool(
        'the state is forgotten with the connection',
        /d34\.pendingRig = null;\s*d34\.pwm = null;/.test(studio)
    );
    checkBool(
        'a LOW / HIGH button is lit from the duty while PWM is known',
        studio.includes("classList.toggle('on', pw ? duty >= D34.PWM.DUTY_MAX : !!level);") &&
            studio.includes("classList.toggle('on', pw ? duty <= 0 : !level);")
    );
    checkBool(
        'the page says what happens when the Studio goes away, from the controller state',
        studio.includes("$('cDio34PwmWarn').textContent = D34.pwmHoldText(pw);")
    );
    eq(
        'hold text: timeout on, off, and a build without one',
        [
            D.pwmHoldText({ timeoutS: 30 }).startsWith(
                'The controller sets a PWM duty to 0 % when it gets no command for 30 s'
            ),
            D.pwmHoldText({ timeoutS: 0 }).startsWith(
                'The controller timeout is off. A PWM output keeps running'
            ),
            D.pwmHoldText({ timeoutS: null }).startsWith('A PWM output keeps running')
        ],
        [true, true, true]
    );
    eq(
        'a drop by the timeout is said in words',
        [
            D.pwmTimeoutText({ timedOut: true, timeoutS: 30 }),
            D.pwmTimeoutText({ timedOut: false, timeoutS: 30 }),
            D.pwmTimeoutText(null)
        ],
        [
            'The controller set the PWM outputs to 0 %: it got no command for 30 s. Set the duty again to restart.',
            '',
            ''
        ]
    );
    eq(
        'keep-alive only while a duty is set and the controller has a timeout',
        [
            D.pwmNeedsKeepAlive({ timeoutS: 30, duty3: 250, duty4: 0 }),
            D.pwmNeedsKeepAlive({ timeoutS: 30, duty3: 0, duty4: 1000 }),
            D.pwmNeedsKeepAlive({ timeoutS: 30, duty3: 0, duty4: 0 }),
            D.pwmNeedsKeepAlive({ timeoutS: 0, duty3: 250, duty4: 0 }),
            D.pwmNeedsKeepAlive({ timeoutS: null, duty3: 250, duty4: 0 }),
            D.pwmNeedsKeepAlive(null)
        ],
        [true, true, false, false, false, false]
    );
    eq(
        'keep-alive interval: a third of the timeout, 0.5 to 5 s',
        [10, 30, 255, 2, 1].map((timeoutS) => D.pwmKeepAliveMs({ timeoutS })),
        [3333, 5000, 5000, 666, 500]
    );
    const ka = studio.slice(
        studio.indexOf('async function d34PwmKeepAlive()'),
        studio.indexOf('(function d34KaLoop()')
    );
    const kaMake = studio.slice(
        studio.indexOf('const d34Ka = '),
        studio.indexOf('async function d34PwmKeepAlive()')
    );
    checkBool(
        'the page keep-alive is the tested ticker: quiet read on the background lane, yields to a post-mortem and a replay',
        kaMake.includes('D34.createPwmKeepAlive({') &&
            kaMake.includes('D34.pwmNeedsKeepAlive(d34.pwm)') &&
            kaMake.includes('D34.pwmKeepAliveMs(d34.pwm)') &&
            kaMake.includes('d34PwmRead({ background: true })') &&
            kaMake.includes('Studio._activePostmortem || session.outputInhibited') &&
            ka.includes('d34Ka.tick()')
    );
    checkBool(
        'the keep-alive runs on the Worker-backed timer',
        studio.includes('const D34_KEEPALIVE_TICK_MS = 500;') &&
            studio.includes('window.ArenaRunnerG6.sleepTimer()')
    );
    const readFn = studio.slice(
        studio.indexOf('async function d34PwmRead(opts)'),
        studio.indexOf('// One PWM request.')
    );
    checkBool(
        'a failed PWM read keeps the last state (only firmware without PWM clears it)',
        (readFn.match(/d34\.pwm = null/g) || []).length === 1 &&
            readFn.includes('D34.pwmKeepOnGateLoss(d34.pwm) : null;') &&
            readFn.includes('else d34.pwm = null;') &&
            readFn.includes('if (gen === d34.gen && d34.pwm) d34.pwmReadFailed = true;')
    );
    checkBool(
        'a drop is logged once, where every PWM reply is accepted',
        studio.includes('if (pw && pw.timedOut && !(was && was.timedOut)) clog(')
    );
    for (const id of ['cDio34Duty3', 'cDio34Duty4', 'cDio34Hz'])
        checkBool(
            'help and tooltip for #' + id,
            studio.includes("'#" + id + "':") &&
                new RegExp('id="' + id + '"[^>]*title="').test(studio)
        );
    for (const cmd of ['cd34pwm3', 'cd34pwm4', 'cd34pwmhz', 'cd34pwmoff'])
        checkBool(
            'button, handler and help for ' + cmd,
            studio.includes('data-cmd="' + cmd + '" title="') &&
                studio.includes(cmd + ': () =>') &&
                (cmd === 'cd34pwmoff' ? studio.includes('\'[data-cmd="cd34pwmoff"]\':') : true)
        );
}

// The keep-alive ticker, against a clock and a read the test controls.
async function keepAliveTests() {
    console.log('\n=== PWM keep-alive (behavior) ===');
    const mk = (over) => {
        const c = { t: 0, reads: 0, needed: true, blocked: false, result: true, gate: null };
        c.ka = D.createPwmKeepAlive(
            Object.assign(
                {
                    now: () => c.t,
                    needed: () => c.needed,
                    blocked: () => c.blocked,
                    intervalMs: () => 3333,
                    read: async () => {
                        c.reads++;
                        if (c.gate) await c.gate;
                        if (c.result === 'throw') throw new Error('timeout');
                        return c.result;
                    }
                },
                over || {}
            )
        );
        return c;
    };
    let c = mk();
    check('first tick reads at once', [await c.ka.tick(), c.reads], ['read', 1]);
    c.t = 3000;
    check('not again before the interval', [await c.ka.tick(), c.reads], ['wait', 1]);
    c.t = 3400;
    check('again after the interval', [await c.ka.tick(), c.reads], ['read', 2]);
    c.needed = false;
    c.t = 99999;
    check('no duty set: nothing is read', [await c.ka.tick(), c.reads], ['idle', 2]);
    c.needed = true;
    c.blocked = true;
    check(
        'a post-mortem or replay owns the link: nothing is read',
        [await c.ka.tick(), c.reads],
        ['blocked', 2]
    );

    // A failed read does not end the keep-alive: it retries soon, and keeps retrying.
    c = mk();
    c.result = false;
    check('a failed read is reported', [await c.ka.tick(), c.ka.failures], ['failed', 1]);
    c.t = 500;
    check('no retry storm', await c.ka.tick(), 'wait');
    c.t = D.PWM_KEEPALIVE_RETRY_MS;
    c.result = 'throw';
    check(
        'retried after 1 s, not after the full interval',
        [await c.ka.tick(), c.reads, c.ka.failures],
        ['failed', 2, 2]
    );
    c.t = 2 * D.PWM_KEEPALIVE_RETRY_MS;
    c.result = true;
    check(
        'still retrying; a good read clears the failure',
        [await c.ka.tick(), c.reads, c.ka.failures],
        ['read', 3, 0]
    );
    check(
        'three tries fit inside the 10 s host timeout after one lost reply',
        2 * D.PWM_KEEPALIVE_RETRY_MS + D.pwmKeepAliveMs({ timeoutS: 10 }) < 10000,
        true
    );

    // The lock: a tick that did not take it must not release it.
    c = mk();
    let release;
    c.gate = new Promise((r) => (release = r));
    const first = c.ka.tick();
    await Promise.resolve();
    check('a second tick during a read is turned away', [await c.ka.tick(), c.reads], ['busy', 1]);
    c.t = 99999;
    check(
        '… and did not release the lock: a third is turned away too',
        [await c.ka.tick(), c.reads, c.ka.busy],
        ['busy', 1, true]
    );
    release();
    check('the first read completes', [await first, c.ka.busy], ['read', false]);

    check(
        'unconfirmed note only after a failure',
        [D.pwmUnconfirmedText(0), /last one read/.test(D.pwmUnconfirmedText(1))],
        ['', true]
    );
    check(
        'the hold text does not promise that 100 % as a duty stays',
        /100 % set as a duty is dropped/.test(D.pwmHoldText({ timeoutS: 10 })),
        true
    );
}

keepAliveTests().then(() => {
    console.log(`\n=== Summary ===\n${totalChecks - failures} / ${totalChecks} checks passed`);
    process.exit(failures > 0 ? 1 : 0);
});
