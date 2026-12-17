#!/usr/bin/env node
/**
 * Tests for the rig YAML `devices:` section and the stimulus LED curve:
 *   js/studio-devices.js   the tolerant parser, percent → mV, run metadata
 *   js/arena-runner-g6.js  setLedDevice: the runner uses the rig's LED everywhere
 *   js/studio-led-cal.js   the calibration sweep against a simulated LED and sensor
 * and that the Studio page wires them. No hardware.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const SD = require('../js/studio-devices.js');
const LC = require('../js/studio-led-cal.js');
const Runner = require('../js/arena-runner-g6.js');
const Meta = require('../js/studio-meta.js');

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

const ledEntry = (extra) =>
    Object.assign(
        { name: 'stim_led', kind: 'led', connectors: ['analog_out'], off_mv: 5000, full_mv: 1650 },
        extra || {}
    );

console.log('\n── rig devices: parser ──');
{
    const none = SD.parseRigDevices({ name: 'rig' });
    check(
        'no section: legacy rig',
        [none.declared, none.led, none.devices.length],
        [false, null, 0]
    );
    check('no section → built-in curve', SD.ledMode(none), 'builtin');
    check('null rig data does not throw', SD.parseRigDevices(null).declared, false);

    const empty = SD.parseRigDevices({ devices: [] });
    check('empty section: the rig has no LED', [empty.declared, SD.ledMode(empty)], [true, 'none']);

    const p = SD.parseRigDevices({
        devices: [ledEntry({ driver: 'BuckPuck 3021', wavelength_nm: 617 })]
    });
    check('entered LED', p.led, {
        name: 'stim_led',
        drive: 'analog',
        connector: 'analog_out',
        channel: null,
        periodUs: null,
        unit: 'mV',
        maxLevel: 5000,
        offLevel: 5000,
        fullLevel: 1650,
        offMv: 5000,
        fullMv: 1650,
        curve: null,
        source: 'entered',
        driver: 'BuckPuck 3021',
        wavelengthNm: 617,
        calibrated: null
    });
    check('no warnings for a good entry', p.warnings, []);
    check('mode', SD.ledMode(p), 'rig');

    const m = SD.parseRigDevices({
        devices: [
            ledEntry({
                curve: [
                    [100, 1650],
                    [1, 4080],
                    [50, 3010]
                ],
                calibrated: '2026-12-14'
            })
        ]
    });
    check('measured curve is sorted', m.led.curve, [
        [1, 4080],
        [50, 3010],
        [100, 1650]
    ]);
    check('measured source and date', [m.led.source, m.led.calibrated], ['measured', '2026-12-14']);

    const mapping = SD.parseRigDevices({ devices: { stim_led: ledEntry({ name: undefined }) } });
    check('mapping form name → entry', mapping.led && mapping.led.name, 'stim_led');

    const future = SD.parseRigDevices({
        devices: [
            {
                name: 'tilt',
                kind: 'arena_tilt',
                connectors: ['qwiic', 'digital_io_3', 'digital_io_4']
            },
            ledEntry()
        ]
    });
    check('an unknown kind is kept, with its connector list', future.devices[0], {
        name: 'tilt',
        kind: 'arena_tilt',
        connectors: ['qwiic', 'digital_io_3', 'digital_io_4'],
        known: false
    });
    checkBool(
        'an unknown kind gives a warning and no behavior',
        future.warnings.length === 1 && /not used by this Studio yet/.test(future.warnings[0])
    );
    check('the LED next to it still works', future.led.name, 'stim_led');

    const bad = [
        [{ devices: 'led' }, /must be a list/],
        [
            { devices: [ledEntry({ connectors: ['digital_io_1'] })] },
            /must list analog_out, digital_io_3 or digital_io_4/
        ],
        [{ devices: [ledEntry({ off_mv: 5000, full_mv: 5000 })] }, /needs off_mv and full_mv/],
        [{ devices: [ledEntry({ full_mv: 6000 })] }, /needs off_mv and full_mv/],
        [{ devices: [ledEntry({ connectors: ['analog_out', 'bnc9'] })] }, /unknown connector/],
        [{ devices: [ledEntry(), ledEntry()] }, /two devices are named/],
        [{ devices: [ledEntry(), ledEntry({ name: 'led2' })] }, /a second LED/],
        [{ devices: [ledEntry({ curve: [[50, 3000]] })] }, /at least two points/],
        [
            {
                devices: [
                    ledEntry({
                        curve: [
                            [10, 3000],
                            [50, 3500],
                            [100, 1650]
                        ]
                    })
                ]
            },
            /not monotonic/
        ],
        [{ devices: [42] }, /not a mapping/]
    ];
    for (const [data, re] of bad) {
        const r = SD.parseRigDevices(data);
        checkBool(
            'warning: ' + re.source,
            r.warnings.some((w) => re.test(w)),
            r.warnings.join(' | ')
        );
    }
    check(
        'a bad curve falls back to the straight line, the LED stays',
        SD.parseRigDevices({ devices: [ledEntry({ curve: [[50, 3000]] })] }).led.source,
        'entered'
    );
    check(
        'an LED with bad levels is not used: the rig has no LED',
        SD.ledMode(SD.parseRigDevices({ devices: [ledEntry({ full_mv: 6000 })] })),
        'none'
    );
}

console.log('\n── LED percent → mV ──');
{
    const lin = { offMv: 5000, fullMv: 1000, curve: null };
    check(
        'entered levels: a straight line',
        [0, -5, 'x', 25, 50, 100, 150].map((p) => SD.ledPercentToMv(lin, p)),
        [5000, 5000, 5000, 4000, 3000, 1000, 1000]
    );
    const up = { offMv: 0, fullMv: 5000, curve: null };
    check(
        'a driver that is not inverted',
        [0, 50, 100].map((p) => SD.ledPercentToMv(up, p)),
        [0, 2500, 5000]
    );
    const cur = {
        offMv: 5000,
        fullMv: 1650,
        curve: [
            [1, 4080],
            [50, 3010],
            [100, 1650]
        ]
    };
    check(
        'measured curve: straight lines between the points, off below the first',
        [0, 0.5, 1, 25.5, 50, 75, 100].map((p) => SD.ledPercentToMv(cur, p)),
        [5000, 4540, 4080, 3545, 3010, 2330, 1650]
    );
    check(
        'on / off follows the direction of the driver',
        [
            SD.ledIsOn(lin, 5000),
            SD.ledIsOn(lin, 4999),
            SD.ledIsOn(up, 0),
            SD.ledIsOn(up, 1),
            SD.ledIsOn(lin, NaN)
        ],
        [false, true, false, true, false]
    );
}

console.log('\n── the runner uses the rig LED ──');
{
    const builtin = [0, 1, 20, 50, 100].map(Runner.ledPercentToMv);
    check('built-in curve is unchanged (byte for byte)', builtin, [5000, 4075, 3619, 2954, 1650]);
    check(
        'built-in off level and on test',
        [Runner.ledOffMv(), Runner.ledIsOn(3000), Runner.ledIsOn(5000), Runner.ledIsOn(0)],
        [5000, true, false, false]
    );

    const led = { offMv: 0, fullMv: 4000, curve: null };
    Runner.setLedDevice({
        offMv: led.offMv,
        toMv: (p) => SD.ledPercentToMv(led, p),
        isOn: (mv) => SD.ledIsOn(led, mv)
    });
    check('rig LED: percent → mV', [0, 25, 100].map(Runner.ledPercentToMv), [0, 1000, 4000]);
    check(
        'rig LED: off level and on test',
        [Runner.ledOffMv(), Runner.ledIsOn(0), Runner.ledIsOn(1000)],
        [0, false, true]
    );
    const act = Runner.makeLedActivator(
        { baseline: 0, zones: [{ level: 50, ramp_in: [2, 2], ramp_out: [5, 5] }] },
        10
    );
    const a0 = act.step(0);
    const a1 = act.step(3);
    check(
        'the conditional-LED activator uses the rig LED',
        [a0.mv, a1.mv, a1.changed],
        [0, 2000, true]
    );
    check('activator "on" follows the rig off level', act.on, true);
    let threw = false;
    try {
        Runner.setLedDevice({ offMv: 9000, toMv: () => 0 });
    } catch (_) {
        threw = true;
    }
    check('a bad device is refused', threw, true);
    Runner.setLedDevice(null);
    check(
        'null puts the built-in curve back',
        [0, 1, 20, 50, 100].map(Runner.ledPercentToMv),
        builtin
    );
}

console.log('\n── run metadata ──');
{
    const p = SD.parseRigDevices({ devices: [ledEntry()] });
    const rm = SD.toRunMeta(p);
    check('entered levels are marked as not measured', rm.led.curve_source, 'entered');
    check('legacy rig', SD.toRunMeta(SD.parseRigDevices({})).led, {
        name: null,
        curve_source: 'builtin'
    });
    check('declared, no LED', SD.toRunMeta(SD.parseRigDevices({ devices: [] })).led, null);
    check(
        'rig file not read (null) counts as built-in',
        SD.toRunMeta(null).led.curve_source,
        'builtin'
    );
    check(
        'buildMeta carries devices',
        Meta.buildMeta({ runId: 'r', session: { devices: rm } }).devices.led.name,
        'stim_led'
    );
    check('buildMeta without → null', Meta.buildMeta({ runId: 'r' }).devices, null);
    checkBool(
        'summary: entered',
        /entered levels, not measured: 5000 mV off, 1650 mV full/.test(SD.ledSummary(p))
    );
    checkBool(
        'summary: legacy',
        /Built-in BuckPuck curve/.test(SD.ledSummary(SD.parseRigDevices({})))
    );
}

// A simulated LED + TSL2591: light = (dead zone, then a power law of the drive), sensor
// counts = dark + light × gain factor, saturating at 65535.
function fakeBench(o) {
    const cfg = Object.assign(
        { offMv: 5000, fullMv: 1650, onMv: 4200, lightAtFull: 30, dark: 12, noise: 0, bump: null },
        o || {}
    );
    const st = { ao: cfg.offMv, gain: 'med', aoLog: [], reads: 0, cancelAt: null };
    const factor = { low: 1, med: 25, high: 428, max: 9876 };
    const light = (mv) => {
        const x = (cfg.onMv - mv) / (cfg.onMv - cfg.fullMv);
        if (x <= 0) return 0;
        let v = cfg.lightAtFull * Math.pow(Math.min(1, x), 1.4);
        if (cfg.bump && Math.abs(mv - cfg.bump.mv) < 80) v *= cfg.bump.factor;
        return v;
    };
    return {
        st,
        light,
        io: {
            setAo: async (mv) => {
                st.ao = mv;
                st.aoLog.push(mv);
            },
            configure: async (c) => {
                st.gain = c.gain;
            },
            read: async () => {
                st.reads++;
                const n = cfg.noise ? Math.sin(st.reads * 12.9898) * cfg.noise : 0;
                const full = Math.min(
                    65535,
                    Math.round(cfg.dark + light(st.ao) * factor[st.gain] + n)
                );
                const ir = Math.min(
                    65535,
                    Math.round(cfg.dark / 2 + light(st.ao) * factor[st.gain] * 0.2)
                );
                return { full, ir, sat: full >= 65535 || ir >= 65535, valid: true };
            },
            sleep: async () => {},
            cancelled: () => st.cancelAt !== null && st.reads >= st.cancelAt
        }
    };
}

(async () => {
    console.log('\n── LED calibration: sweep, checks, curve ──');
    check(
        'levels: off → full, both ends',
        [LC.planLevels(5000, 1650, 5), LC.planLevels(0, 100, 5)],
        [
            [5000, 4163, 3325, 2488, 1650],
            [0, 25, 50, 75, 100]
        ]
    );
    let threw = null;
    try {
        LC.planLevels(5000, 5000);
    } catch (e) {
        threw = e.code;
    }
    check('equal levels are refused', threw, 'BAD_RANGE');

    const b = fakeBench();
    const sw = await LC.sweep(b.io, { offMv: 5000, fullMv: 1650 });
    check('gain: the most sensitive one that does not saturate', sw.gain, 'high');
    check(
        'steps and the dark reading',
        [sw.steps.length, sw.dark.full, sw.steps[0].mv, sw.steps[25].mv],
        [26, 12, 5000, 1650]
    );
    check('the LED ends at its off level', b.st.aoLog[b.st.aoLog.length - 1], 5000);
    const an = LC.analyze(sw);
    check('analysis passes', [an.ok, an.problems, an.channel], [true, [], 'full']);
    const curve = LC.buildCurve(an);
    check(
        'curve percents',
        curve.map((p) => p[0]),
        LC.CURVE_PERCENTS
    );
    checkBool(
        'curve mV falls from the off side to the full level',
        curve.every((p, i) => i === 0 || p[1] <= curve[i - 1][1]) &&
            curve[curve.length - 1][1] === 1650,
        JSON.stringify(curve)
    );
    // The curve must reproduce the simulated LED: light at the curve's mV ≈ the percent.
    const spec = { offMv: 5000, fullMv: 1650, curve };
    const worst = Math.max.apply(
        null,
        [5, 10, 25, 50, 75, 100].map((pct) =>
            Math.abs((100 * b.light(SD.ledPercentToMv(spec, pct))) / b.light(1650) - pct)
        )
    );
    checkBool(
        'the curve gives the asked percent of maximum light within 2 %',
        worst < 2,
        'worst ' + worst.toFixed(2)
    );
    checkBool(
        'the parser accepts the curve',
        SD.parseRigDevices({ devices: [ledEntry({ curve })] }).led.source === 'measured'
    );

    const ver = await LC.verify(b.io, sw, an, (p) => SD.ledPercentToMv(spec, p));
    check('verification passes', [ver.pass, ver.rows.length, ver.limit], [true, 6, 3]);
    check('the LED is off after the check', b.st.aoLog[b.st.aoLog.length - 1], 5000);
    const lineVer = await LC.verify(b.io, sw, an, (p) =>
        SD.ledPercentToMv({ offMv: 5000, fullMv: 1650, curve: null }, p)
    );
    check('a straight line on this LED fails the check', lineVer.pass, false);
    checkBool(
        'check text',
        /^5 %: \d+\.\d % \([+-]\d+\.\d\)/.test(LC.verifyText(ver)),
        LC.verifyText(ver)
    );

    const bright = fakeBench({ lightAtFull: 80000 });
    let code = null;
    try {
        await LC.sweep(bright.io, { offMv: 5000, fullMv: 1650 });
    } catch (e) {
        code = e.code;
    }
    check('saturation at the lowest gain is refused', code, 'SATURATED');
    check('…and the LED is turned off', bright.st.aoLog[bright.st.aoLog.length - 1], 5000);

    const dim = LC.analyze(
        await LC.sweep(fakeBench({ lightAtFull: 0.01 }).io, { offMv: 5000, fullMv: 1650 })
    );
    checkBool(
        'a too-small signal is refused',
        !dim.ok && /signal is too small/.test(dim.problems[0]),
        dim.problems.join(' ')
    );

    const bumpy = LC.analyze(
        await LC.sweep(fakeBench({ bump: { mv: 3000, factor: 0.5 } }).io, {
            offMv: 5000,
            fullMv: 1650
        })
    );
    checkBool(
        'a drop in the middle is refused',
        !bumpy.ok && bumpy.problems.some((t) => /does not rise steadily/.test(t)),
        bumpy.problems.join(' ')
    );

    const wrongWay = LC.analyze(await LC.sweep(fakeBench().io, { offMv: 1650, fullMv: 5000 }));
    checkBool('off and full swapped is refused', !wrongWay.ok, wrongWay.problems.join(' '));

    const noisy = LC.analyze(
        await LC.sweep(fakeBench({ noise: 20 }).io, { offMv: 5000, fullMv: 1650 })
    );
    check('small noise passes', noisy.ok, true);

    const c = fakeBench();
    c.st.cancelAt = 30;
    code = null;
    try {
        await LC.sweep(c.io, { offMv: 5000, fullMv: 1650 });
    } catch (e) {
        code = e.code;
    }
    check(
        'cancel stops the sweep and turns the LED off',
        [code, c.st.aoLog[c.st.aoLog.length - 1]],
        ['CANCELLED', 5000]
    );

    const ir = LC.analyze({
        offMv: 5000,
        fullMv: 1650,
        dark: { full: 10, ir: 10 },
        steps: [0, 1, 2, 3, 4].map((i) => ({
            mv: 5000 - i * 800,
            full: 10 + i * 500,
            ir: 10 + i * 490,
            sat: false
        }))
    });
    check('an infrared LED uses the IR channel', ir.channel, 'ir');

    console.log('\n── rig YAML and the record ──');
    const yaml = LC.rigYaml({
        name: 'stim_led',
        driver: "Bob's driver",
        wavelengthNm: 617,
        offMv: 5000,
        fullMv: 1650,
        curve,
        date: '2026-12-14T15:00:00Z'
    });
    checkBool(
        'yaml: entry head',
        yaml.startsWith(
            'devices:\n  - name: stim_led\n    kind: led\n    connectors: [analog_out]\n'
        )
    );
    checkBool(
        'yaml: quoted driver, date and curve',
        yaml.includes("driver: 'Bob''s driver'") &&
            yaml.includes('calibrated: 2026-12-14') &&
            yaml.includes('      - [100, 1650]')
    );
    const entered = LC.rigYaml({ name: 'stim_led', offMv: 0, fullMv: 5000 });
    checkBool(
        'yaml without a measurement has the two levels only',
        !entered.includes('curve') &&
            entered.includes('off_mv: 0') &&
            entered.includes('full_mv: 5000')
    );
    let parsedBack = null;
    try {
        const { parseRigYAMLText } = await import('../js/protocol-yaml-v3.js');
        parsedBack = SD.parseRigDevices(parseRigYAMLText(yaml));
    } catch (e) {
        parsedBack = { error: String(e) };
    }
    checkBool(
        'the copied YAML parses back to the same LED',
        parsedBack.led &&
            JSON.stringify(parsedBack.led.curve) === JSON.stringify(curve) &&
            parsedBack.led.driver === "Bob's driver" &&
            parsedBack.warnings.length === 0,
        JSON.stringify(parsedBack).slice(0, 200)
    );

    check(
        'record path',
        LC.recordPath('rig03-sr', 'stim_led', '2026-12-14T15:32:10Z'),
        'rigs/rig03-sr/calibration/led_stim_led_2026-12-14T1532Z.json'
    );
    check(
        'bad rig id or name → null',
        [
            LC.recordPath('../x', 'a', new Date()),
            LC.recordPath('rig', 'a b', new Date()),
            LC.recordPath('rig', 'a', 'nope')
        ],
        [null, null, null]
    );
    const GH = require('../js/studio-github.js');
    checkBool(
        'the record path is writable in the data repo',
        GH.isWritablePath
            ? GH.isWritablePath(LC.recordPath('rig03-sr', 'stim_led', '2026-12-14T15:32:10Z'))
            : true
    );
    const rec = JSON.parse(
        LC.recordContent({
            rigId: 'rig03-sr',
            mac: '04:E9:E5:1F:06:98',
            firmware: null,
            toolVersion: 'x',
            date: '2026-12-14T15:32:10Z',
            led: { name: 'stim_led', driver: 'BuckPuck 3021', wavelengthNm: 617 },
            sensor: { address: '0x29' },
            sweep: sw,
            analysis: an,
            curve,
            verify: ver,
            sensorScale: { value: 0.0021, unit: 'µW/cm² per count', wavelength_nm: 617 },
            absoluteAtFull: null
        })
    );
    check(
        'record: schema and sensor settings',
        [
            rec.schema,
            rec.sensor.part,
            rec.sensor.gain,
            rec.sensor.gain_factor,
            rec.sensor.integration_ms,
            rec.sensor.address
        ],
        ['led_calibration_v1', 'TSL2591', 'high', 428, 200, '0x29']
    );
    check(
        'record: raw counts of both channels per step',
        [rec.steps.length, Object.keys(rec.steps[0])],
        [26, ['ao_mv', 'full', 'ir', 'saturated']]
    );
    check(
        'record: dark reading, sensor scale, no absolute value',
        [rec.dark.full, rec.sensor.scale.value, rec.absolute_at_full],
        [12, 0.0021, null]
    );
    check(
        'record: curve and check',
        [rec.curve.length, rec.verify.pass, rec.verify.rows.length],
        [LC.CURVE_PERCENTS.length, true, 6]
    );

    console.log('\n── page wiring ──');
    const studio = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    checkBool(
        'both modules are classic scripts before the runner is used',
        studio.includes('<script src="js/studio-devices.js"></script>') &&
            studio.includes('<script src="js/studio-led-cal.js"></script>')
    );
    checkBool(
        'the rig read parses devices: with io: and peripherals:',
        studio.includes(
            'devices: window.StudioDevices ? window.StudioDevices.parseRigDevices(data) : null,'
        )
    );
    checkBool(
        'a rig change installs the LED in the runner',
        studio.includes('if (Studio.refreshRigDevices) Studio.refreshRigDevices();') &&
            studio.includes('offMv: led.offLevel, maxLevel: led.maxLevel,') &&
            studio.includes(
                'toMv: (p) => SD.ledPercentToLevel(led, p), isOn: (mv) => SD.ledIsOn(led, mv),'
            ) &&
            studio.includes(
                'encode: pwm ? (W, level) => W.encodeSetDio34PwmDuty(led.channel, level) : null,'
            )
    );
    checkBool(
        'a stale rig read is dropped',
        studio.includes('if (name !== (Studio.currentRig && Studio.currentRig.name)) return;')
    );
    checkBool(
        'a rig that declares no LED hides the LED tool and TURN OFF LED',
        studio.includes("document.body.classList.toggle('rig-no-led', mode === 'none');") &&
            studio.includes(
                'body.rig-no-led [data-panel="led"],body.rig-no-led #btnLedOff{display:none!important}'
            )
    );
    checkBool(
        'OFF and TURN OFF LED use the rig off level',
        (studio.match(/R && R\.ledOffMv \? R\.ledOffMv\(\)/g) || []).length === 2
    );
    checkBool(
        'the scope asks the runner whether the LED is on',
        studio.includes('window.ArenaRunnerG6.ledIsOn(mv)')
    );
    checkBool(
        'run metadata carries the devices',
        studio.includes(
            'devices: window.StudioDevices ? window.StudioDevices.toRunMeta(Studio.rigDevices) : null,'
        )
    );
    const start = studio.slice(
        studio.indexOf('async function ledCalStart()'),
        studio.indexOf('function ledCalYamlText()')
    );
    checkBool(
        'Measure: Qwiic gate, sensor found, confirm, display stopped, in that order',
        start.indexOf("qwGate('read')") > 0 &&
            start.indexOf("qwGate('read')") < start.indexOf('ledCalSensor()') &&
            start.indexOf('ledCalSensor()') < start.indexOf('confirm(') &&
            start.indexOf('confirm(') < start.indexOf('await quiesceDisplay()') &&
            start.indexOf('await quiesceDisplay()') < start.indexOf('LC.sweep(')
    );
    checkBool(
        'Measure stops when a run starts, the link drops or a post-mortem takes the link',
        start.includes(
            'cancelled: () => lc.cancel || !session.connected || session.running || !!Studio._activePostmortem'
        )
    );
    checkBool(
        'every Analog Out reply is checked, and the I/O tool reading is marked stale',
        start.includes("if (!d || !d.ok) throw new Error('the controller refused '") &&
            start.includes(
                'session.send(ledCalBytes(inp, mv), { timeoutMs: 2000, silent: true })'
            ) &&
            (start.match(/Studio\.ioTool\.markStale\('ao'\)/g) || []).length === 2
    );
    checkBool(
        'Measure is advanced only and confirms during a run',
        studio.includes("'cledcalstart'\n    ]);") &&
            studio.includes('cledcalstart: () => guardDestructive(ledCalRun(ledCalStart)),')
    );
    for (const cmd of [
        'cledcalstart',
        'cledcalcancel',
        'cledcalyaml',
        'cledcalcopy',
        'cledcalsave'
    ])
        checkBool(
            'button with tooltip and handler for ' + cmd,
            new RegExp('data-cmd="' + cmd + '"[^>]*title="').test(studio) &&
                studio.includes('        ' + cmd + ': ')
        );
    for (const id of [
        'cLedCalName',
        'cLedCalDriver',
        'cLedCalNm',
        'cLedCalOff',
        'cLedCalFull',
        'cLedCalAbs',
        'cLedCalAbsUnit',
        'cLedCalScale',
        'cLedCalScaleUnit',
        'cLedCalShow',
        'cLedCalDrive',
        'cLedCalPeriod'
    ])
        checkBool('tooltip for #' + id, new RegExp('id="' + id + '"[^>]*title="').test(studio));

    // ── An LED on PWM (Digital IO 3 or 4) ──
    console.log('\n=== LED on PWM: rig file, levels, runner, calibration, page ===');
    {
        const pwmEntry = (over) =>
            Object.assign(
                { name: 'stim_led', kind: 'led', connectors: ['digital_io_3'], period_us: 2000 },
                over || {}
            );
        const p = SD.parseRigDevices({ devices: [ledEntry()] }); // an Analog Out LED, for comparison
        const q = SD.parseRigDevices({ devices: [pwmEntry()] });
        check(
            'PWM LED: drive, port, period, default duty range',
            q.led && [
                q.led.drive,
                q.led.connector,
                q.led.channel,
                q.led.periodUs,
                q.led.offLevel,
                q.led.fullLevel,
                q.led.maxLevel,
                q.led.offMv,
                q.led.source
            ],
            ['pwm', 'digital_io_3', 3, 2000, 0, 1000, 1000, null, 'entered']
        );
        check('no warnings for it', q.warnings, []);
        const q4 = SD.parseRigDevices({
            devices: [
                pwmEntry({
                    connectors: ['digital_io_4'],
                    drive: 'pwm',
                    period_us: undefined,
                    off_duty: 20,
                    full_duty: 900,
                    curve: [
                        [100, 900],
                        [50, 400]
                    ]
                })
            ]
        });
        check(
            'Digital IO 4, default period, measured duty curve (sorted)',
            [q4.led.channel, q4.led.periodUs, q4.led.curve, q4.led.source],
            [
                4,
                1000,
                [
                    [50, 400],
                    [100, 900]
                ],
                'measured'
            ]
        );
        check(
            'percent → duty: straight line',
            [0, 50, 100, 150].map((v) => SD.ledPercentToLevel(q.led, v)),
            [0, 500, 1000, 1000]
        );
        check(
            'percent → duty: through the curve',
            [0, 25, 50, 75, 100].map((v) => SD.ledPercentToLevel(q4.led, v)),
            [20, 210, 400, 650, 900]
        );
        check(
            'lit or not, on duty',
            [
                SD.ledIsOn(q.led, 0),
                SD.ledIsOn(q.led, 1),
                SD.ledIsOn(q4.led, 20),
                SD.ledIsOn(q4.led, 21)
            ],
            [false, true, false, true]
        );
        const inv = SD.parseRigDevices({ devices: [pwmEntry({ off_duty: 1000, full_duty: 0 })] });
        check(
            'an inverted driver (dark at 100 % duty)',
            [
                SD.ledPercentToLevel(inv.led, 0),
                SD.ledPercentToLevel(inv.led, 25),
                SD.ledIsOn(inv.led, 1000),
                SD.ledIsOn(inv.led, 999)
            ],
            [1000, 750, false, true]
        );
        check(
            'level text',
            [
                SD.ledLevelText(q.led, 480),
                SD.ledLevelText(p.led, 3000),
                SD.ledLevelText(null, 5000)
            ],
            ['48.0 % duty', '3000 mV', '5000 mV']
        );
        checkBool(
            'summary names the drive',
            /PWM on Digital IO 3, period 2000 µs/.test(SD.ledSummary(q)) &&
                /Analog Out/.test(SD.ledSummary(p))
        );
        const meta = SD.toRunMeta(q).led;
        check(
            'run metadata says how the LED was driven',
            [
                meta.drive,
                meta.connector,
                meta.period_us,
                meta.level_unit,
                meta.off_level,
                meta.full_level,
                meta.off_mv
            ],
            ['pwm', 'digital_io_3', 2000, 'duty', 0, 1000, null]
        );
        check(
            'run metadata of an Analog Out LED keeps its mV keys',
            [SD.toRunMeta(p).led.drive, SD.toRunMeta(p).led.off_mv, SD.toRunMeta(p).led.full_mv],
            ['analog', 5000, 1650]
        );

        const badPwm = [
            [pwmEntry({ connectors: ['digital_io_3', 'digital_io_4'] }), /ONE of digital_io_3/],
            [pwmEntry({ connectors: ['analog_out', 'digital_io_3'] }), /analog_out OR one of/],
            [pwmEntry({ drive: 'analog' }), /drive: analog needs the analog_out connector/],
            [
                pwmEntry({ connectors: ['analog_out'], drive: 'pwm', off_mv: 5000, full_mv: 1650 }),
                /drive: pwm needs digital_io_3 or digital_io_4/
            ],
            [pwmEntry({ drive: 'servo' }), /drive must be analog or pwm/],
            [pwmEntry({ off_duty: 500, full_duty: 500 }), /needs off_duty and full_duty/],
            [pwmEntry({ full_duty: 1001 }), /needs off_duty and full_duty/]
        ];
        for (const [entry, re] of badPwm) {
            const r = SD.parseRigDevices({ devices: [entry] });
            checkBool(
                'refused: ' + re.source,
                r.led === null && r.warnings.some((w) => re.test(w)),
                r.warnings.join(' | ')
            );
        }
        const per = SD.parseRigDevices({ devices: [pwmEntry({ period_us: 50 })] });
        checkBool(
            'a bad period falls back to the default, with a warning',
            per.led.periodUs === 1000 && /period_us must be/.test(per.warnings[0])
        );
        const cv = SD.parseRigDevices({
            devices: [
                pwmEntry({
                    curve: [
                        [50, 1200],
                        [100, 1000]
                    ]
                })
            ]
        });
        checkBool(
            'a curve point above 1000 is ignored',
            cv.led.curve === null && /duty 0–1000/.test(cv.warnings[0]),
            cv.warnings.join(' | ')
        );

        // why a PWM LED cannot be driven
        const ok = { features: ['dio34_pwm'], dio34: { present: true, mode: 'outputs' } };
        check(
            'drive problem: none on a ready controller, none for Analog Out',
            [
                SD.ledDriveProblem(q.led, ok),
                SD.ledDriveProblem(p.led, null),
                SD.ledDriveProblem(null, null)
            ],
            ['', '', '']
        );
        check(
            'drive problem: each gate',
            [
                /not reported/.test(SD.ledDriveProblem(q.led, { features: null })),
                /no PWM/.test(SD.ledDriveProblem(q.led, { features: [], dio34: ok.dio34 })),
                /no Digital IO 3 and 4/.test(
                    SD.ledDriveProblem(q.led, { features: ['dio34_pwm'], dio34: null })
                ),
                /no Digital IO 3 and 4/.test(
                    SD.ledDriveProblem(q.led, {
                        features: ['dio34_pwm'],
                        dio34: { present: false, mode: 'outputs' }
                    })
                ),
                /are inputs/.test(
                    SD.ledDriveProblem(q.led, {
                        features: ['dio34_pwm'],
                        dio34: { present: true, mode: 'inputs' }
                    })
                )
            ],
            [true, true, true, true, true]
        );

        // the runner sends a PWM LED as a duty on its port
        const R = require('../js/arena-runner-g6.js');
        const W = require('../js/arena-wire-g6.js');
        try {
            R.setLedDevice({
                offMv: q.led.offLevel,
                maxLevel: q.led.maxLevel,
                toMv: (v) => SD.ledPercentToLevel(q.led, v),
                isOn: (v) => SD.ledIsOn(q.led, v),
                encode: (w, level) => w.encodeSetDio34PwmDuty(q.led.channel, level),
                minStep: 1
            });
            check(
                'runner: percent → duty, clamped to 1000',
                [R.ledPercentToMv(0), R.ledPercentToMv(50), R.ledPercentToMv(100), R.ledOffMv()],
                [0, 500, 1000, 0]
            );
            check(
                'runner: the bytes are the PWM duty command',
                Array.from(R.ledEncode(W, 500)),
                Array.from(W.encodeSetDio34PwmDuty(3, 500))
            );
            R.setLedDevice(null);
            check(
                'runner: back to Analog Out with no device',
                Array.from(R.ledEncode(W, 3000)),
                Array.from(W.encodeSetAoVoltage(3000))
            );
            let threw = false;
            try {
                R.setLedDevice({ offMv: 2000, maxLevel: 1000, toMv: () => 0 });
            } catch (_) {
                threw = true;
            }
            check('runner: an off level above the top of the unit is refused', threw, true);
        } finally {
            R.setLedDevice(null);
        }
        const rsrc = fs.readFileSync(
            path.join(__dirname, '..', 'js', 'arena-runner-g6.js'),
            'utf8'
        );
        checkBool(
            'runner: ledDrive and the conditional LED go through ledEncode',
            (rsrc.match(/ledEncode\(this\._wire, /g) || []).length === 3 &&
                /typeof ir\.ledPercent === 'number'\s*\? ledEncode\(W, ir\.mv\)\s*: W\.encodeSetAoVoltage\(ir\.mv\)/.test(
                    rsrc
                )
        );

        // calibration on duty
        check(
            'sweep levels on duty',
            [LC.planLevels(0, 1000, 5, 1000), LC.planLevels(1000, 0, 5, 1000)],
            [
                [0, 250, 500, 750, 1000],
                [1000, 750, 500, 250, 0]
            ]
        );
        let bad = null;
        try {
            LC.planLevels(0, 1650, 5, 1000);
        } catch (e) {
            bad = e.message;
        }
        checkBool('a duty above 1000 is refused', /0 to 1000 thousandths/.test(bad || ''), bad);
        check(
            'period too long for the light sensor',
            [LC.pwmPeriodProblem(1000), /longer than 20 ms/.test(LC.pwmPeriodProblem(50000))],
            ['', true]
        );
        const y = LC.rigYaml({
            name: 'stim_led',
            drive: 'pwm',
            channel: 4,
            periodUs: 2000,
            offMv: 0,
            fullMv: 1000,
            curve: [
                [50, 400],
                [100, 1000]
            ],
            date: '2026-12-17'
        });
        checkBool(
            'rig YAML for a PWM LED',
            /connectors: \[digital_io_4\]/.test(y) &&
                /drive: pwm/.test(y) &&
                /period_us: 2000/.test(y) &&
                /off_duty: 0/.test(y) &&
                /full_duty: 1000/.test(y) &&
                !/off_mv/.test(y),
            y
        );
        const back = SD.parseRigDevices(require('yaml').parse(y));
        check(
            'that YAML parses back to the same LED',
            [back.warnings, back.led.drive, back.led.channel, back.led.periodUs, back.led.curve],
            [
                [],
                'pwm',
                4,
                2000,
                [
                    [50, 400],
                    [100, 1000]
                ]
            ]
        );
        const ya = LC.rigYaml({ name: 'stim_led', offMv: 5000, fullMv: 1650 });
        checkBool(
            'rig YAML for an Analog Out LED is unchanged',
            /connectors: \[analog_out\]/.test(ya) && /off_mv: 5000/.test(ya) && !/drive:/.test(ya),
            ya
        );

        // the page
        checkBool(
            'page: a PWM LED keeps the keep-alive reading',
            studio.includes("Studio.rigDevices.led.drive === 'pwm'))),")
        );
        checkBool(
            "page: the LED tool sends through the rig's drive",
            studio.includes("await send(ledBytes(mv), 'LED ' + p + '% → ' + ledCmdText(mv));") &&
                studio.includes("await send(ledBytes(off), 'LED OFF → ' + ledCmdText(off));") &&
                studio.includes('await session.send(ledBytes(ledMvFor(p)), { timeoutMs: 1000 });')
        );
        checkBool(
            'page: Set asks first whether the LED can be driven',
            /cledset: async \(\) => \{[\s\S]{0,300}const why = await ledReady\(\);\s*if \(why\) \{ clog\('LED not set: ' \+ why, 'err'\);/.test(
                studio
            )
        );
        checkBool(
            'page: the period is sent once per connection and LED, never during a run',
            studio.includes(
                "const key = String(Studio.controllerId || '') + '|' + led.channel + '|' + led.periodUs;"
            ) &&
                studio.includes("if (s.running) return ''; // a run set it up at its start") &&
                studio.includes('W.encodeSetDio34Pwm(led.channel, led.offLevel, led.periodUs)') &&
                studio.includes(
                    "Studio._ledPwmSet = null; // a PWM LED's period belongs to one connection"
                )
        );
        checkBool(
            'page: a run that sets the LED is refused when the PWM LED cannot be driven',
            studio.includes('if (refuseLedDrive(exp)) return true;') &&
                /function refuseLedDrive\(exp\) \{[\s\S]{0,500}ledDriveProblem\(led, /.test(studio)
        );
        checkBool(
            'page: the run start sets the PWM LED up before the first trial',
            /const why = await Studio\.ledDeviceReady\(\); if \(why && Studio\.rawLog\)[^\n]*\n    try \{/.test(
                studio
            )
        );
        checkBool(
            "page: TURN OFF LED uses the rig's drive",
            studio.includes(
                'await Studio.session.send(R && R.ledEncode ? R.ledEncode(Wire, mv) : Wire.encodeSetAoVoltage(mv));'
            )
        );
        checkBool(
            'page: the calibration sets the period first and sweeps on the chosen drive',
            /if \(inp\.drive === 'pwm'\) \{\s*const d = Wire\.decodeResponse\(await session\.send\(Wire\.encodeSetDio34PwmPeriod\(inp\.periodUs\)/.test(
                studio
            ) &&
                studio.includes(
                    'LC.sweep(io, { offMv: inp.offMv, fullMv: inp.fullMv, maxLevel: inp.maxLevel })'
                )
        );
    }

    console.log(`\n=== Summary ===\n${totalChecks - failures} / ${totalChecks} checks passed`);
    process.exit(failures > 0 ? 1 : 0);
})();
