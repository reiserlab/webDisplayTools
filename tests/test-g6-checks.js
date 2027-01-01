#!/usr/bin/env node
/**
 * js/g6/checks.js (what a controller can do, whether a protocol can run, the texts for what
 * a controller reports) and the parts of js/g6/wire.js that came from the G6 Studio
 * prototype (modes, range, metronome, samples, panel identity and tables, link counters,
 * the block reader). First without a controller, then on the controller that is built from
 * the firmware (sim/README.md).
 *
 * The expected values are those of the prototype's own test (tests/test-g6-studio.js until
 * 2027-01-01), which took them from the firmware.
 */
'use strict';
const Wire = require('./g6-wire-bytes.js');
const GW = Wire;
const Core = require('../js/g6/checks.js');
const Runner = require('../js/g6/runner.js');
const PatEncoder = require('../js/pat-encoder.js');
const Card = require('../sim/card.js');
const { controller } = require('./g6-sim-controller.js');

let total = 0;
let failures = 0;
function check(name, got, want) {
    total++;
    const ok = JSON.stringify(got) === JSON.stringify(want);
    if (!ok) failures++;
    console.log(
        `  ${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : `: got ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`}`
    );
}
const checkBool = (name, v) => check(name, !!v, true);
const throws = (name, fn) => {
    let threw = false;
    try {
        fn();
    } catch (_) {
        threw = true;
    }
    check(name, threw, true);
};
const bytes = (u8) => Array.from(u8);
const frame = (cmd, status, payload) =>
    Uint8Array.from([2 + payload.length, status, cmd, ...payload]);
const le16 = (v) => [v & 0xff, (v >> 8) & 0xff];
const le32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];

// ───────────────────────── wire: requests ─────────────────────────
console.log('\n=== wire: requests (contract bytes) ===');
check('set mode Standard = [02 1D 00]', bytes(GW.encodeSetOperatingMode(0)), [0x02, 0x1d, 0x00]);
check('set mode 2P imaging = [02 1D 01]', bytes(GW.encodeSetOperatingMode(1)), [0x02, 0x1d, 0x01]);
check('get mode = [01 1E]', bytes(GW.encodeGetOperatingMode()), [0x01, 0x1e]);
check(
    'two modes only: Standard and 2P imaging, values 0 and 1',
    GW.MODES.map((m) => [m.value, m.label, m.panelDisplay, m.refreshHz, m.darkOnError]),
    [
        [0, 'Standard', 0, 400, false],
        [1, '2P imaging', 2, 400, true]
    ]
);
throws('mode 2 is refused (Dim and High brightness are gone)', () => GW.encodeSetOperatingMode(2));
throws('mode 3 is refused', () => GW.encodeSetOperatingMode(3));
throws('mode 0xFF (custom) cannot be selected', () => GW.encodeSetOperatingMode(0xff));
check('all-on at range 3 = [02 FF 03]', bytes(GW.encodeAllOn(3)), [0x02, 0xff, 0x03]);
throws('all-on range 7 is refused', () => GW.encodeAllOn(7));
check('get metronome = [01 95]', bytes(GW.encodeGetMetronome()), [0x01, 0x95]);
check('clear metronome = [02 94 01]', bytes(GW.encodeClearMetronome()), [0x02, 0x94, 0x01]);
check(
    'latest samples = [06 97 FF FF FF FF 1A]',
    bytes(GW.encodeGetAnalogSamples()),
    [0x06, 0x97, 0xff, 0xff, 0xff, 0xff, 26]
);
check(
    'samples from 0x01020304, 5 of them',
    bytes(GW.encodeGetAnalogSamples(0x01020304, 5)),
    [0x06, 0x97, 0x04, 0x03, 0x02, 0x01, 5]
);
throws('more than 26 samples is refused', () => GW.encodeGetAnalogSamples(0, 27));
check('get power input = [01 9B]', bytes(GW.encodeGetPowerInput()), [0x01, 0x9b]);
check('identity sweep = [02 D0 02]', bytes(GW.encodeStartIdentitySweep()), [0x02, 0xd0, 0x02]);
check('identity summary = [01 DE]', bytes(GW.encodeGetPanelIdentity()), [0x01, 0xde]);
check('identity of panel 7 = [02 DE 07]', bytes(GW.encodeGetPanelIdentity(7)), [0x02, 0xde, 7]);
check('windows of panel 3 = [02 DC 03]', bytes(GW.encodeGetPanelWindows(3)), [0x02, 0xdc, 3]);
check(
    'apply the v0.5 table to panels 1-10, this session only (action 0)',
    bytes(GW.encodeApplyPanelWindows(1, 10, 1, [7700, 9900, 16100, 11300])),
    [0x0d, 0xdd, 1, 10, 0, 1, 0x14, 0x1e, 0xac, 0x26, 0xe4, 0x3e, 0x24, 0x2c]
);
throws('a window above 45000 ns is refused', () =>
    GW.encodeApplyPanelWindows(1, 1, 1, [45001, 0, 0, 0])
);
throws('a sum above 48000 ns is refused', () =>
    GW.encodeApplyPanelWindows(1, 1, 1, [20000, 20000, 8000, 1])
);
checkBool('the page has no encoder that stores a table', !('encodeStorePanelWindows' in GW));

console.log('\n=== wire: range ===');
check('trial parameter for range 0 is 1', GW.trialRangeParam(0), 1);
check('trial parameter for range 6 is 7', GW.trialRangeParam(6), 7);
check('no range = the stored byte = 0', GW.trialRangeParam(null), 0);
throws('range 7 has no trial parameter', () => GW.trialRangeParam(7));
check('light at range 3 is 1/8', GW.rangeLight(3), 0.125);
check('labels', [0, 1, 6].map(GW.rangeLabel), ['full', '1/2', '1/64']);
check(
    'isRange',
    [GW.isRange(0), GW.isRange(6), GW.isRange(7), GW.isRange(1.5), GW.isRange('2')],
    [true, true, false, false, false]
);

console.log('\n=== what this controller has ===');
{
    const info = { featureBits: (1 << 14) | (1 << 16) | (1 << 1) };
    check(
        'bits 1, 14, 16 set; 15 clear',
        [1, 14, 15, 16].map((b) => GW.hasFeature(info, b)),
        [true, true, false, true]
    );
    check('no feature list = no feature', GW.hasFeature({ featureBits: null }, 14), false);
    check('no reply = no feature', GW.hasFeature(null, 14), false);
    check('only what differs between boards is a gate', Core.gates(info), {
        qwiic: true,
        power: true,
        ledScan: false,
        panelRaw: false
    });
    check('no reply: nothing', Object.values(Core.gates(null)), [false, false, false, false]);
    checkBool('a closed gate has a reason', Core.gateReason(Core.gates(null), 'power').length > 10);
    check('an open gate has none', Core.gateReason(Core.gates(info), 'power'), '');
    check('no controller', Core.gateReason(null, 'power'), 'Not connected.');
    check(
        'a command is logged as its opcode and its body',
        Core.commandHex(require('../js/g6/wire.js').encodeAllOn(3)),
        'FF 03'
    );
}

// ───────────────────────── wire: replies ─────────────────────────
console.log('\n=== wire: replies ===');
{
    const rec = [2, 1, 1, 2, ...le16(400), 0, 0x03, ...le16(8000), ...le16(20), 10, 2, 6, 3];
    const m = GW.decodeOperatingMode(frame(0x1e, 0, rec));
    check('board id is byte 15 of the record', [m.boardId, m.boardName], [3, '10-14']);
    check(
        'board names of the contract',
        [1, 2, 3, 4, 5].map((id) => GW.boardName(id)),
        ['10-10 v1.1.7', '10-10 v2', '10-14', '12-18', 'G6_2x10 (10-10 board)']
    );
    check('board id 0 is "not reported"', GW.boardName(0), null);
    check('an unknown board id is shown as its number', GW.boardName(9), 'board 9');
    check('no board id at all', [GW.boardName(undefined), GW.boardName(null)], [null, null]);
    check(
        '2P imaging record (version 2)',
        [
            m.version,
            m.versionKnown,
            m.darkOnError,
            m.panelDisplayName,
            m.mode,
            m.label,
            m.custom,
            m.refreshHz,
            m.running,
            m.metronomeHz,
            m.ticksPerFrame,
            m.pairsPerFrame,
            m.allOnRange,
            m.rangeMax
        ],
        [2, true, true, 'triggered', 1, '2P imaging', false, 400, true, 8000, 20, 10, 2, 6]
    );
    const c = GW.decodeOperatingMode(
        frame(0x1e, 0, [2, 0xff, 1, 3, ...le16(500), 0, 2, ...le16(8000), ...le16(16), 10, 0, 6, 0])
    );
    check(
        'custom record',
        [c.custom, c.label, c.selectedLabel, c.panelDisplayName, c.refreshHz],
        [true, 'custom', '2P imaging', 'gated', 500]
    );

    // The check the contract asks for before a display starts.
    check('a record that matches the table: no problem', GW.modeProblem(m), '');
    check('… also as the answer to a request for 1', GW.modeProblem(m, 1), '');
    check('custom is not a table problem', GW.modeProblem(c), '');
    checkBool(
        'custom after a request for a mode is one',
        /reports custom after a request for 2P imaging/.test(GW.modeProblem(c, 1))
    );
    checkBool('no record', /did not report/.test(GW.modeProblem(null)));
    // A version 1 build (four modes): value 1 was Dim, one-shot at 100 frames per second.
    const v1 = GW.decodeOperatingMode(
        frame(0x1e, 0, [1, 1, 1, 0, ...le16(100), 0, 1, ...le16(8000), ...le16(80), 10, 0, 6, 2])
    );
    check(
        'a version 1 record decodes, but its mode values get no name',
        [v1.version, v1.versionKnown, v1.label, v1.refreshHz, v1.boardName],
        [1, false, 'mode 1 of record version 1', 100, '10-10 v2']
    );
    checkBool(
        'a version 1 record is a problem',
        /version 1; this page knows version 2/.test(GW.modeProblem(v1))
    );
    // Version 2 by number, but the controller's value 1 is not this page's 2P imaging.
    const odd = GW.decodeOperatingMode(
        frame(0x1e, 0, [2, 1, 1, 0, ...le16(100), 0, 0, ...le16(8000), ...le16(80), 10, 0, 6, 2])
    );
    const why = GW.modeProblem(odd, 1);
    checkBool(
        "a mode whose settings are not the table's is named, with each difference",
        /not this page's 2P imaging/.test(why) &&
            /panel display mode one-shot \(expected triggered\)/.test(why) &&
            /100 frames per second \(expected 400\)/.test(why) &&
            /dark on error off \(expected on\)/.test(why)
    );
    checkBool(
        'a mode value the page does not know',
        /does not know/.test(
            GW.modeProblem(
                GW.decodeOperatingMode(
                    frame(0x1e, 0, [
                        2,
                        2,
                        2,
                        1,
                        ...le16(400),
                        0,
                        0,
                        ...le16(8000),
                        ...le16(20),
                        10,
                        0,
                        6,
                        2
                    ])
                )
            )
        )
    );
    check('a record with board id 0', [c.boardId, c.boardName], [0, null]);
    check(
        'a refused reply decodes to null',
        GW.decodeOperatingMode(frame(0x1d, 1, [0x73, 0x74])),
        null
    );
    check(
        'a short reply decodes to null',
        GW.decodeOperatingMode(frame(0x1e, 0, rec.slice(0, 15))),
        null
    );
    check(
        'an unknown version decodes to null',
        GW.decodeOperatingMode(frame(0x1e, 0, [3].concat(rec.slice(1)))),
        null
    );
    check(
        'refusal text',
        GW.refusalText(
            frame(
                0x1d,
                1,
                Array.from('stop the display first').map((ch) => ch.charCodeAt(0))
            )
        ),
        'stop the display first'
    );
}
{
    const rec = [
        1,
        0x03,
        ...le16(8000),
        ...le16(20),
        10,
        4,
        ...le32(123456),
        ...le32(4000),
        ...le32(3),
        ...le32(2),
        ...le32(1),
        ...le32(60000),
        ...le32(50),
        ...le32(4),
        ...le32(10000),
        ...le32(7),
        ...le16(41),
        ...le16(1860)
    ];
    check('metronome record is 52 bytes', rec.length, GW.METRONOME_BYTES);
    const m = GW.decodeMetronome(frame(0x95, 0, rec));
    check(
        'metronome fields',
        [
            m.sending,
            m.supplySampled,
            m.analogPaused,
            m.lostTicks,
            m.ticks,
            m.frames,
            m.lateSlots,
            m.skippedSlots,
            m.skippedFrames,
            m.samples,
            m.samplesHeld,
            m.tickIsrMaxUs,
            m.frameSendUs
        ],
        [true, true, false, 4, 123456, 4000, 3, 2, 1, 10000, 7, 41, 1860]
    );
}
{
    const samples = [
        ...le16(1234),
        ...le16(0xfffe),
        ...le16(950),
        0x00,
        ...le16(0x8000),
        ...le16(5),
        ...le16(0),
        0x1f
    ];
    const d = GW.decodeAnalogSamples(
        frame(0x97, 0, [1, 0x05, ...le32(5002), ...le32(5000), 2, ...samples])
    );
    check(
        'samples header',
        [d.next, d.first, d.count, d.ai1Calibrated, d.ai2Calibrated, d.supplyPresent],
        [5002, 5000, 2, true, false, true]
    );
    check(
        'sample 0',
        [d.samples[0].ai1Mv, d.samples[0].ai2Mv, d.samples[0].supplyMa, d.samples[0].ai1Held],
        [1234, -2, 950, false]
    );
    check(
        'sample 1 (negative, every flag)',
        [
            d.samples[1].ai1Mv,
            d.samples[1].ai1Held,
            d.samples[1].ai2Held,
            d.samples[1].supplyHeld,
            d.samples[1].ai1AtEnd,
            d.samples[1].ai2AtEnd
        ],
        [-32768, true, true, true, true, true]
    );
    check(
        'a reply cut inside a sample decodes to null',
        GW.decodeAnalogSamples(frame(0x97, 0, [1, 0, ...le32(1), ...le32(0), 1, 1, 2, 3])),
        null
    );
}
{
    const rec = [
        1,
        0x1b,
        4,
        1,
        3,
        0x91,
        ...le16(0),
        ...le16(1840),
        ...le16(5000),
        ...le16(3000),
        1,
        1,
        ...le16(9),
        0,
        0,
        ...le16(0),
        2,
        0x61,
        ...le32(0x0001912c)
    ];
    const p = GW.decodePowerInput(frame(0x9b, 0, rec));
    check(
        'power input',
        [
            p.powerGood,
            p.contract,
            p.vbusOk,
            p.currentFresh,
            p.supplyMa,
            p.contractMv,
            p.contractMa,
            p.pdStateName,
            p.powerGoodDrops,
            p.sources.length
        ],
        [true, true, true, false, 1840, 5000, 3000, 'contract', 2, 1]
    );
    check('power text', Core.powerText(p), '1.84 A, about 9.2 W');
}
{
    const page0 = [
        1,
        0x07,
        1,
        ...[7700, 9900, 16100, 11300].flatMap(le16),
        1,
        ...[7700, 9900, 16100, 11300].flatMap(le16)
    ];
    const page1 = [
        2,
        0x07,
        1,
        ...[3000, 3500, 5000, 0].flatMap(le16),
        1,
        ...[3000, 3500, 5000, 0].flatMap(le16)
    ];
    const page2 = [
        3,
        0x03,
        0x70,
        0x82,
        0xf8,
        0xa9,
        0x36,
        0x07,
        0xfe,
        0xee,
        ...le16(5),
        ...le32(0x12345678),
        ...le16(9849),
        ...le16(0x5790)
    ];
    check('pages are 20 bytes', [page0.length, page1.length, page2.length], [20, 20, 20]);
    const id = GW.decodePanelIdentity(frame(0xde, 0, [0x0f, 4, ...page0, ...page1, ...page2]));
    check(
        'identity: standard table',
        [
            id.scan.activeMode,
            id.scan.activeWindows,
            id.scan.storedWindows,
            id.scan.activeEqualsStored
        ],
        [1, [7700, 9900, 16100, 11300], [7700, 9900, 16100, 11300], true]
    );
    check(
        'identity: Triggered table',
        [id.trig.tableSet, id.trig.windows, id.trig.risingEdge, id.trig.storedRisingEdge],
        [true, [3000, 3500, 5000, 0], true, true]
    );
    check(
        'identity: chip id, label, checksum',
        [id.id.chipId, id.id.type, id.id.serial, id.id.dateIso, id.id.checksumHex],
        ['7082F8A93607FEEE', 5, 0x12345678, '2026-12-19', '5790']
    );
    const none = GW.decodePanelIdentity(frame(0xde, 0, [0x08, 4, ...new Array(60).fill(0)]));
    check(
        'a panel that was asked and gave nothing',
        [none.asked, none.scan, none.trig, none.id],
        [true, null, null, null]
    );
    const old = GW.decodePanelIdentity(
        frame(0xde, 0, [0x1b, 4, ...page0, ...page0, ...new Array(20).fill(0)])
    );
    check(
        'older panel firmware answers page 1 with page 0: not taken as a Triggered table',
        [old.wrongFormat, old.trig],
        [true, null]
    );
    const s = GW.decodeIdentitySummary(frame(0xde, 0, [1, 0x01, 20, 19, 4, 0, ...le32(1500)]));
    check(
        'identity summary',
        [s.completed, s.running, s.panelCount, s.panelsRead, s.ageMs],
        [true, false, 20, 19, 1500]
    );
}
{
    const r = GW.decodeSetPanelWindows(frame(0xdd, 0, [3, 6, 3, 0, 0, 1, 0]));
    check(
        'set-windows result',
        [r.allOk, r.okCount, r.panels.map((p) => p.ok), r.panels[2].panel],
        [false, 3, [true, true, false, true], 5]
    );
    check(
        'a set-windows reply that contradicts itself is not read: a count that is not the number of results 0, a byte too many, a byte too few',
        [
            GW.decodeSetPanelWindows(frame(0xdd, 0, [3, 6, 4, 0, 0, 1, 0])),
            GW.decodeSetPanelWindows(frame(0xdd, 0, [3, 6, 3, 0, 0, 1, 0, 0])),
            GW.decodeSetPanelWindows(frame(0xdd, 0, [3, 6, 3, 0, 0, 1])),
            GW.decodeSetPanelWindows(frame(0xdd, 0, [7, 7, 1, 1]))
        ],
        [null, null, null, null]
    );
    check(
        'windowsProblem',
        [
            GW.windowsProblem([1, 2, 3, 4]),
            !!GW.windowsProblem([1, 2, 3]),
            !!GW.windowsProblem([1.5, 0, 0, 0]),
            !!GW.windowsProblem([-1, 0, 0, 0])
        ],
        [null, true, true, true]
    );
    const info = GW.decodePatternInfo(
        frame(0x88, 0, [...le16(8), 2, 2, 10, 0, 0, ...le32(1000), 128, 1])
    );
    check('pattern info: an old file', [info.storedByte, info.oldFile], [128, true]);
    const info12 = GW.decodePatternInfo(
        frame(0x88, 0, [...le16(8), 2, 2, 10, 0, 0, ...le32(1000), 2])
    );
    check('pattern info without the flags byte', [info12.flags, info12.oldFile], [null, false]);
}

// ───────────────────────── core ─────────────────────────
console.log('\n=== core: status line ===');
{
    const fw = {
        rows: 2,
        cols: 10,
        sha: 'abc12345',
        date: '2026-12-21',
        branch: 'main',
        dirty: false
    };
    check(
        'board id 0: not reported',
        Core.boardText(fw, 0),
        '10 columns x 2 rows, board not reported'
    );
    check(
        'firmware without the mode record: not reported',
        Core.boardText(fw, undefined),
        '10 columns x 2 rows, board not reported'
    );
    check('board id 2', Core.boardText(fw, 2), '10-10 v2, 10 columns x 2 rows');
    check('board id 3', Core.boardText(fw, 3), '10-14, 10 columns x 2 rows');
    check(
        'a board id the page does not know: the number',
        Core.boardText(fw, 17),
        'board 17, 10 columns x 2 rows'
    );
    check('no firmware reply and no id', Core.boardText(null, 0), 'board not reported');
    checkBool(
        'the board is never inferred',
        !/inferred/.test(Core.boardText(fw, 0) + Core.boardText(fw, 2))
    );
    check('firmware text', Core.firmwareText(fw), 'abc12345 2026-12-21 main');
    const inv = {
        entries: [
            { panel: 1, status: 3 },
            { panel: 2, status: 1 },
            { panel: 3, status: 6 }
        ]
    };
    check('panel count', Core.panelCount(inv), { present: 2, total: 3, missing: [2] });
    check('panel count text', Core.panelCountText(inv), '2 of 3 panels');
    check('mode status', Core.modeStatus({ custom: false, label: 'Standard', refreshHz: 400 }), {
        text: 'Standard (400 per second)',
        level: 'ok'
    });
    check(
        'custom is a warning',
        Core.modeStatus({
            custom: true,
            panelDisplayName: 'gated',
            refreshHz: 500,
            selectedLabel: '2P imaging'
        }).level,
        'warn'
    );
    check(
        'a mode record of another version is a warning',
        Core.modeStatus({
            versionKnown: false,
            version: 1,
            custom: false,
            label: 'x',
            refreshHz: 100
        }),
        { text: 'mode record version 1: not known to this page', level: 'warn' }
    );
    const twoP = { versionKnown: true, custom: false, mode: 1, panelDisplay: 2 };
    check('range 4 in 2P imaging: nothing to say', Core.rangeLimitNote(twoP, 4), '');
    checkBool(
        'ranges 5 and 6 in 2P imaging: not exact halvings',
        /not exact halvings/.test(Core.rangeLimitNote(twoP, 5)) &&
            /not exact halvings/.test(Core.rangeLimitNote(twoP, 6))
    );
    check(
        'range 6 in Standard: nothing to say',
        Core.rangeLimitNote({ versionKnown: true, custom: false, mode: 0, panelDisplay: 0 }, 6),
        ''
    );
    check('range 4 with triggered panels is named 1/16', Core.rangeText(twoP, 4), '1/16');
    check(
        'range 5 with triggered panels keeps its name, with an asterisk',
        Core.rangeText(twoP, 5),
        '1/32*'
    );
    check(
        'range 6 with triggered panels keeps its name, with an asterisk',
        Core.rangeText(twoP, 6),
        '1/64*'
    );
    check(
        'range 6 in Standard is 1/64',
        Core.rangeText({ versionKnown: true, mode: 0, panelDisplay: 0 }, 6),
        '1/64'
    );
    check('range 6 with no mode record is 1/64', Core.rangeText(null, 6), '1/64');
    checkBool(
        'the note is the legend of the asterisk',
        Core.rangeLimitNote(twoP, 6).startsWith('* ')
    );
    checkBool(
        'a custom mode with triggered panels has the same limit',
        Core.rangeInexact({ versionKnown: true, custom: true, mode: 255, panelDisplay: 2 }, 5)
    );
    checkBool(
        'a record of an unknown version says nothing about the ranges',
        !Core.rangeInexact({ versionKnown: false, mode: 1, panelDisplay: 2 }, 6)
    );
    check('no record: nothing to say', Core.rangeLimitNote(null, 6), '');
    check(
        'a gate reason found on this connection wins',
        [
            Core.gateReason(
                { modeSelect: false, why: { modeSelect: 'Modes are off: x.' } },
                'modeSelect'
            ),
            Core.gateReason({ modeSelect: false }, 'modeSelect'),
            Core.gateReason({ modeSelect: true }, 'modeSelect')
        ],
        ['Modes are off: x.', 'Not available on this controller.', '']
    );
    const base = { frames: 100, lateSlots: 5, skippedSlots: 1, skippedFrames: 0 };
    const now = { frames: 500, lateSlots: 7, skippedSlots: 1, skippedFrames: 0, frameSendUs: 1860 };
    const m = Core.metronomeSince(base, now);
    check(
        'timing since the display started',
        [m.frames, m.late, m.skippedSlots, m.clean],
        [400, 2, 0, false]
    );
    check(
        'a cleared counter starts again from 0',
        Core.metronomeSince(base, {
            frames: 3,
            lateSlots: 0,
            skippedSlots: 0,
            skippedFrames: 0,
            frameSendUs: 0
        }).frames,
        3
    );
    check(
        'timing text',
        Core.metronomeText(m, 400),
        '2 late, 0 skipped · frame sent in 1.86 ms of 2.5 ms'
    );
    const lost = Core.metronomeSince(null, {
        frames: 1,
        lateSlots: 0,
        skippedSlots: 0,
        skippedFrames: 0,
        frameSendUs: 1000,
        lostTicks: 3
    });
    check(
        'lost ticks are never clean',
        [lost.clean, /3 lost ticks/.test(Core.metronomeText(lost, 400))],
        [false, true]
    );
}

console.log('\n=== core: rate check (row 23) ===');
check('rate below refresh', Core.rateProblem(100, 400), null);
check('rate equal to refresh', Core.rateProblem(400, 400), null);
checkBool('rate above refresh warns', /skips frames/.test(Core.rateProblem(500, 400)));
checkBool('a reverse rate counts by size', !!Core.rateProblem(-200, 100));
check('no refresh known = no verdict', Core.rateProblem(500, null), null);

console.log('\n=== core: test frames (row 10) ===');
{
    const geom = { rows: 2, cols: 10 };
    for (const t of Core.TEST_FRAMES) {
        const g = Core.testFrame(t.key, geom, { panel: 13, bank: 2 });
        check(t.key + ': size', g.length, 40 * 200);
        checkBool(
            t.key + ': values 0 to 15',
            g.every((v) => v <= 15)
        );
        checkBool(
            t.key + ': something is lit',
            g.some((v) => v > 0)
        );
    }
    const one = Core.testFrame('one', geom, { panel: 13 });
    // Panel 13 = row 1 (second from the bottom), column 2.
    let outside = 0;
    for (let r = 0; r < 40; r++)
        for (let c = 0; c < 200; c++) {
            const inPanel = r >= 20 && c >= 40 && c < 60;
            if (!!one[r * 200 + c] !== inPanel) outside++;
        }
    check('one panel: exactly panel 13 is lit', outside, 0);
    const banks = Core.testFrame('banks', geom, { bank: 3 });
    check('banks: one pixel in four', banks.filter((v) => v).length, (40 * 200) / 4);
    const gray = Core.testFrame('gray', geom);
    check('gray: all 16 levels are used', new Set(gray).size, 16);
    // The frame goes through the real encoder at range 5.
    const buf = PatEncoder.encode({
        generation: 'G6',
        gs_val: 16,
        numFrames: 1,
        rowCount: 2,
        colCount: 10,
        pixelRows: 40,
        pixelCols: 200,
        frames: [Core.testFrame('numbers', geom)],
        stretchValues: [5]
    });
    const payload = new Uint8Array(buf).subarray(
        PatEncoder.G6_HEADER_SIZE,
        PatEncoder.G6_HEADER_SIZE + Wire.streamFrameBytes(20, 16)
    );
    const lastBytes = [];
    for (let i = 0; i < 20; i++) lastBytes.push(payload[4 + i * 203 + 202]);
    check('every block of a streamed frame ends in the range', lastBytes, new Array(20).fill(5));
}

console.log('\n=== core: traces and the sample cursor (rows 4, 17) ===');
{
    const t = Core.createTrace(8);
    for (let i = 1; i <= 4; i++) t.push(i);
    check('a part-filled trace keeps its time axis (newest at the right)', t.columns(4), [
        null,
        null,
        { min: 1, max: 2 },
        { min: 3, max: 4 }
    ]);
    for (let i = 5; i <= 12; i++) t.push(i);
    check('a full trace holds the last 8', [t.size, t.range()], [8, { min: 5, max: 12 }]);
    t.push(NaN);
    check('a gap is not a value', t.last(), null);
    const cur = Core.createSampleCursor();
    check('the first request asks for the latest', cur.first(), GW.SAMPLES_LATEST);
    cur.accept({ first: 100, count: 26, next: 126, samples: [] });
    check('then for the next sample', cur.first(), 126);
    const r = cur.accept({ first: 200, count: 10, next: 210, samples: [] });
    check(
        'a reply that starts later = lost samples',
        [r.lost, cur.lost, cur.first()],
        [74, 74, 210]
    );
    cur.accept({ first: 210, count: 0, next: 210, samples: [] });
    check('an empty reply keeps the place', cur.first(), 210);
    cur.accept({ first: 0, count: 5, next: 5, samples: [] });
    check('a restarted controller is not counted as loss', [cur.lost, cur.first()], [74, 5]);
}

console.log('\n=== core: panels (rows 19 to 21) ===');
{
    check('parse "1-5, 8"', Core.parsePanelList('1-5, 8', 20), { panels: [1, 2, 3, 4, 5, 8] });
    check('empty = all', Core.parsePanelList('', 4), { panels: [1, 2, 3, 4] });
    checkBool('out of range is an error', !!Core.parsePanelList('1-21', 20).error);
    checkBool('text is an error', !!Core.parsePanelList('top row', 20).error);
    check('ranges', Core.rangesText([1, 2, 3, 7, 8, 12]), '1-3, 7-8, 12');
    const ident = (w, sum) => ({
        scan: { activeMode: 1, activeWindows: w },
        trig: { tableSet: false, windows: w.map((x) => Math.round(x / 3)), risingEdge: false },
        id: { checksumHex: sum }
    });
    const v05 = [7700, 9900, 16100, 11300];
    const v04 = [3200, 4500, 10200, 29900];
    const uniform = [1, 2, 3].map((p) => ({
        panel: p,
        present: true,
        fwCrc: 0xabc,
        identity: ident(v05, '5790')
    }));
    const u = Core.comparePanels(uniform);
    check(
        'a uniform arena is all the same',
        [u.allSame, u.checked, u.lines.every((l) => l.same)],
        [true, 3, true]
    );
    const mixed = uniform.concat([
        { panel: 4, present: true, fwCrc: 0xdef, identity: ident(v04, '1111') },
        { panel: 5, present: false }
    ]);
    const m = Core.comparePanels(mixed);
    check('a mixed arena is not', [m.allSame, m.checked], [false, 4]);
    const std = m.lines.find((l) => l.key === 'standard');
    check(
        'the line names the panels that differ',
        std.groups.map((g) => g.panels),
        [[1, 2, 3], [4]]
    );
    checkBool('and says so in words', /Panels 1-3: .*; Panel 4: /.test(Core.compareText(std)));
    check('the trigger edge agrees', m.lines.find((l) => l.key === 'edge').same, true);
    const partial = Core.comparePanels([
        { panel: 1, present: true, fwCrc: 1, identity: null },
        { panel: 2, present: true, fwCrc: 1, identity: ident(v05, 'AAAA') }
    ]);
    check('a panel that was not read is never "all the same"', partial.allSame, false);
    check('nothing present is never "all the same"', Core.comparePanels([]).allSame, false);

    // No panel firmware image on the card: the controller's sums cover the first 64 KB only.
    // The bench gave ONE sum (9DF5BF79) for panels that ran two images, and the page said
    // "the same on every panel".
    check(
        'a list with the "prefix" flag: the sums cover the start of the firmware',
        [
            Core.firmwareStartBytes({ flags: 0x13, fpLen: 65536 }),
            Core.firmwareStartBytes({ flags: 0x0b, fpLen: 81920 }),
            Core.firmwareStartBytes({ flags: 0x13, fpLen: 0 }),
            Core.firmwareStartBytes(null)
        ],
        [65536, null, 0, null]
    );
    check(
        'in words',
        [Core.startText(65536), Core.startText(500), Core.startText(0)],
        ['the first 64 KB', 'the first 500 bytes', 'the start']
    );
    const startOnly = uniform.map((r) =>
        Object.assign({}, r, { fwCrc: 0x9df5bf79, fwStartBytes: 65536 })
    );
    const so = Core.comparePanels(startOnly);
    const soFw = so.lines.find((l) => l.key === 'firmware');
    check(
        'equal sums over the start only are not "all the same"; nothing differs either',
        [so.allSame, so.noDifference, soFw.same, soFw.startOnly, soFw.startBytes],
        [false, true, true, true, 65536]
    );
    check(
        'the firmware line says what was compared, and not "the same"',
        Core.compareText(soFw),
        'Panel firmware: no difference found in the first 64 KB (9DF5BF79). The card has no ' +
            "panel firmware image, so the controller compared only the first 64 KB of each panel's firmware."
    );
    check(
        'the other lines keep their sentence',
        so.lines
            .filter((l) => l.key !== 'firmware')
            .every((l) => !l.startOnly && / the same on every panel /.test(Core.compareText(l))),
        true
    );
    check('the verdict is neither "the same" nor a warning', Core.compareVerdict(so), {
        text: 'No difference found. Panel firmware was compared on the first 64 KB only.',
        level: ''
    });
    check(
        'the verdicts of the two other cases are the old ones',
        [Core.compareVerdict(u), Core.compareVerdict(m)],
        [
            { text: 'The same on every panel.', level: 'ok' },
            { text: 'Not the same on every panel.', level: 'warn' }
        ]
    );
    check(
        'with an image on the card no line is "start only"',
        [u.noDifference, u.lines.some((l) => l.startOnly), Core.compareText(u.lines[0])],
        [true, false, 'Panel firmware: the same on every panel (00000ABC).']
    );
    const soDiff = Core.comparePanels(
        startOnly.concat([
            {
                panel: 4,
                present: true,
                fwCrc: 0x11112222,
                fwStartBytes: 65536,
                identity: ident(v05, '5790')
            }
        ])
    );
    check(
        'different sums over the start do show different firmware; the line says what the sums are of',
        [soDiff.noDifference, Core.compareVerdict(soDiff).level, Core.compareText(soDiff.lines[0])],
        [
            false,
            'warn',
            'Panel firmware: 2 different. Panels 1-3: 9DF5BF79; Panel 4: 11112222. The card has no ' +
                "panel firmware image, so the controller compared only the first 64 KB of each panel's firmware."
        ]
    );
    const soPart = Core.comparePanels([
        { panel: 1, present: true, fwCrc: 7, fwStartBytes: 0, identity: null },
        { panel: 2, present: true, identity: null }
    ]);
    check(
        'a list that does not say how much it covers, read on one of two panels',
        Core.compareText(soPart.lines[0]),
        'Panel firmware: no difference found in the start of the 1 panel read (00000007). The card has no ' +
            "panel firmware image, so the controller compared only the start of each panel's firmware."
    );
    // A comparison that is not complete is not a difference (review of 2027-01-01): the
    // verdict has three outcomes.
    const noSum = Core.comparePanels(
        uniform.map((p, i) => (i === 0 ? Object.assign({}, p, { fwCrc: 0 }) : p))
    );
    check(
        'one panel without a check sum, the rest the same: nothing differs, and it is not "the same"',
        [noSum.allSame, noSum.noDifference, Core.compareVerdict(noSum)],
        [
            false,
            false,
            {
                text: 'No difference found in what was read. Not read on every panel: Panel firmware.',
                level: ''
            }
        ]
    );
    check(
        'its firmware line says on how many panels it was read',
        Core.compareText(noSum.lines[0]),
        'Panel firmware: the same on the 2 panels read (00000ABC).'
    );
    const bare = Core.comparePanels([
        { panel: 1, present: true, fwCrc: 0, identity: null },
        { panel: 2, present: true, fwCrc: 0, identity: null },
        { panel: 3, present: false }
    ]);
    check(
        'panels that answer and were not read: no warning, every line named',
        Core.compareVerdict(bare),
        {
            text:
                'No difference found in what was read. Not read on every panel: Panel firmware, ' +
                'standard window table, triggered table, trigger edge, configuration checksum.',
            level: ''
        }
    );
    check(
        'a difference that was found stays a warning when another line was not read',
        Core.compareVerdict(
            Core.comparePanels(
                mixed.map((p, i) => (i === 0 ? Object.assign({}, p, { fwCrc: 0 }) : p))
            )
        ),
        { text: 'Not the same on every panel.', level: 'warn' }
    );
    check('no panel present: nothing to compare', Core.compareVerdict(Core.comparePanels([])), {
        text: 'No panel to compare.',
        level: ''
    });
    check(
        'a list with presence and no check sums says why; a list with sums, one in progress, one not scanned and no list say nothing',
        [0x01, 0x0b, 0x13, 0x05, 0x00]
            .map((flags) => Core.sumsMissingText({ flags }) !== '')
            .concat([Core.sumsMissingText(null) !== '']),
        [true, false, false, false, false, false]
    );
    checkBool(
        'the sentence names when the controller takes the sums',
        /takes them when it\s+starts/.test(Core.sumsMissingText({ flags: 0x01 }))
    );
    check(
        'revert plan groups neighbors with the same table',
        Core.revertPlan([
            { panel: 3, mode: 1, windows: v05 },
            { panel: 1, mode: 1, windows: v05 },
            { panel: 2, mode: 1, windows: v05 },
            { panel: 4, mode: 1, windows: v04 },
            { panel: 6, mode: 1, windows: v04 }
        ]).map((r) => [r.first, r.last, r.windows[0]]),
        [
            [1, 3, 7700],
            [4, 4, 3200],
            [6, 6, 3200]
        ]
    );
    const kept = new Map([
        [1, {}],
        [3, {}]
    ]);
    check(
        'the test table goes only to panels whose table was read',
        Core.windowTargets([1, 2, 3, 4], kept),
        { apply: [1, 3], left: [2, 4] }
    );
    check('no table read: no panel gets the test table', Core.windowTargets([5, 6], new Map()), {
        apply: [],
        left: [5, 6]
    });
    check('no panels asked', Core.windowTargets(null, kept), { apply: [], left: [] });
}

console.log('\n=== core: protocol plan (rows 22 and 23) ===');
{
    check(
        'logical names',
        ['003_grating.pat', 'X001_grating.pat', 'dir/sub/grating.pat', 'grating'].map(
            Core.sdLogicalName
        ),
        ['grating', 'grating', 'grating', 'grating']
    );
    const lookup = Core.patternLookup(['001_all_on.pat', '002_grating.pat', '003_grating.pat']);
    check(
        'a name on the card twice is ambiguous',
        Core.resolvePattern({ pattern: 'grating' }, lookup).index,
        null
    );
    check('by name', Core.resolvePattern({ pattern: 'patterns/all_on.pat' }, lookup), {
        index: 1,
        by: 'name'
    });
    check(
        'by index when the name is not there',
        Core.resolvePattern({ pattern: 'missing', pattern_ID: 2 }, lookup),
        { index: 2, by: 'id' }
    );
    check(
        'an index past the card is not a pattern',
        Core.resolvePattern({ pattern_ID: 9 }, lookup).index,
        null
    );

    const tp = (o) =>
        Object.assign(
            {
                type: 'controller',
                command_name: 'trialParams',
                mode: 2,
                frame_rate: 10,
                duration: 1,
                _unknownKeys: {}
            },
            o
        );
    const exp = {
        conditions: [
            {
                name: 'a',
                commands: [
                    tp({ pattern: 'all_on', _unknownKeys: { range: 3 } }),
                    { type: 'wait', duration: 1 }
                ]
            },
            { name: 'b', commands: [tp({ pattern: 'all_on', frame_rate: 500 })] },
            { name: 'unused', commands: [tp({ pattern: 'not_there' })] }
        ],
        sequence: [
            { kind: 'ref', condition_name: 'a' },
            { kind: 'ref', condition_name: 'b' }
        ]
    };
    const steps = Runner.flattenStructure(exp, {}).steps;
    const one = Core.patternLookup(['001_all_on.pat']);
    const plan = Core.protocolPlan(exp, {
        steps,
        lookup: one,
        refreshHz: 400
    });
    check('no blockers', plan.blockers, []);
    check(
        'a condition the sequence never reaches is not checked',
        plan.patterns.map((p) => p.name),
        ['all_on']
    );
    check(
        'range 3 is where the runner reads it',
        plan.conditionsByName.get('a').commands[0].range,
        3
    );
    check('the protocol itself is not changed', exp.conditions[0].commands[0].range, undefined);
    check(
        'no range = the stored byte',
        plan.conditionsByName.get('b').commands[0].range,
        undefined
    );
    check('rate above refresh is a warning, not a blocker', plan.warnings.length, 1);
    check(
        'the runner resolves the pattern from the plan',
        plan.resolvePatternId(plan.conditionsByName.get('a').commands[0]),
        1
    );
    check(
        'and a copy of the command too',
        plan.resolvePatternId(Object.assign({}, exp.conditions[1].commands[0])),
        1
    );
    check('trials counted', plan.trials, 2);
    // The real runner turns the planned command into the trial parameters the page expects.
    const ir = Runner.translateCommand(plan.conditionsByName.get('a').commands[0], {
        patternId: 1
    });
    check('the runner takes the range from there', [ir.op, ir.params.range], ['trialParams', 3]);

    const dutyExp = {
        conditions: [{ name: 'a', commands: [tp({ pattern: 'all_on', duty: 128 })] }],
        sequence: [{ kind: 'ref', condition_name: 'a' }]
    };
    const dutySteps = Runner.flattenStructure(dutyExp, {}).steps;
    checkBool(
        'an old `duty` blocks the run',
        Core.protocolPlan(dutyExp, {
            steps: dutySteps,
            lookup: one
        }).blockers.some((b) => /duty/.test(b))
    );
    const bad = {
        conditions: [
            { name: 'a', commands: [tp({ pattern: 'all_on', _unknownKeys: { range: 9 } })] }
        ],
        sequence: [{ kind: 'ref', condition_name: 'a' }]
    };
    checkBool(
        'range 9 blocks the run',
        Core.protocolPlan(bad, {
            steps: Runner.flattenStructure(bad, {}).steps,
            lookup: one
        }).blockers.length === 1
    );
    checkBool(
        'a missing pattern blocks the run',
        Core.protocolPlan(exp, {
            steps,
            lookup: Core.patternLookup([])
        }).blockers.some((b) => /not on the card/.test(b))
    );
    checkBool(
        'no trials blocks the run',
        Core.protocolPlan({ conditions: [] }, { steps: [] }).blockers.length === 1
    );
    check('time format', [Core.formatSeconds(9), Core.formatSeconds(125)], ['9 s', '2 min 05 s']);

    // A level on Digital IO 1 or 2 in a protocol, and a port that is no output.
    const dout = (channel, state) => ({
        type: 'controller',
        command_name: 'setDigitalOut',
        channel,
        state
    });
    const dExp = {
        conditions: [
            { name: 'a', commands: [tp({ pattern: 'all_on' }), dout(1, 1), dout(1, 0)] },
            { name: 'unused', commands: [dout(2, 1)] }
        ],
        sequence: [{ kind: 'ref', condition_name: 'a' }]
    };
    const dSteps = Runner.flattenStructure(dExp, {}).steps;
    // Which ports, and which of them refuse a level, is the runner's rule (one place);
    // the page gives it the copies of the conditions that the run gets.
    const dPlan = Core.protocolPlan(dExp, { steps: dSteps, lookup: Core.patternLookup([]) });
    const dPorts = Runner.sequenceDigitalOutPorts(dSteps, dPlan.conditionsByName);
    check(
        'the ports a protocol sets a level on: the conditions in the trial order only',
        dPorts,
        [1]
    );
    check(
        'a protocol without a level: no port',
        Runner.sequenceDigitalOutPorts(
            steps,
            Core.protocolPlan(exp, { steps, lookup: Core.patternLookup([]) }).conditionsByName
        ),
        []
    );
    const roles = (r1, r2) => [
        { port: 1, role: r1 },
        { port: 2, role: r2 }
    ];
    const says = (ports, r) => Core.digitalOutBlockers(Runner.digitalOutBlocked(ports, r));
    check(
        'a port that is an output: nothing is said',
        says([1], roles('out_programmable', 'in_trigger')),
        []
    );
    check(
        'a port that is off: nothing is said (its first level makes it an output)',
        says([1, 2], roles('off', 'off')),
        []
    );
    const asInput = says([1, 2], roles('in_trigger', 'out_programmable'));
    checkBool(
        'a port that is a trigger input is named, with what the controller does and what to do',
        asInput.length === 1 &&
            /Digital IO 1 is an input now: the controller refuses such a level, so the run is not started\. Set Digital IO 1 to Output first\./.test(
                asInput[0]
            )
    );
    checkBool(
        'a port that is the frame-start output is named too',
        /Digital IO 2 is the frame-start output now/.test(
            says([2], roles('out_programmable', 'out_debug_framescan'))[0]
        )
    );
    check('roles that were not read: nothing is said', says([1], null), []);
    check(
        'every role the runner refuses has a text on the page',
        Runner.digitalOutBlocked([1, 2], roles('in_trigger', 'out_debug_framescan')).length,
        says([1, 2], roles('in_trigger', 'out_debug_framescan')).length
    );
}

console.log('\n=== core: log (row 24) ===');
{
    const log = Core.createLog({ max: 3, now: () => new Date('2026-12-21T12:00:00Z') });
    for (let i = 0; i < 5; i++) log.add(i % 2 ? 'warn' : 'info', 'line ' + i);
    check('the log is capped', [log.lines.length, log.dropped], [3, 2]);
    checkBool('the saved text says lines were dropped', /2 earlier lines/.test(log.text()));
    checkBool('and marks warnings', /\[warn\] line 3/.test(log.text()));
    check('a mark counts every line ever added', log.total, 5);
    check(
        'the lines after a mark, also when older lines were dropped',
        [log.since(4).map((l) => l.text), log.since(0).length, log.since(5)],
        [['line 4'], 3, []]
    );
    log.clear();
    log.add('info', 'after the clear');
    check(
        'a mark stays valid across Clear',
        [log.total, log.since(5).map((l) => l.text)],
        [6, ['after the clear']]
    );
    check('hex', Core.hexBytes(Uint8Array.from([1, 0xff, 0x1e]), 12), '01 FF 1E');
}

// ─────────────── the rows the controller drives, and a larger pattern ───────────────
console.log('\n=== rows the controller drives, a pattern with more rows ===');
{
    const fw2 = { rows: 2, cols: 10, rowsSetting: true };
    const rows2of4 = { rows: 2, buildRows: 4, cols: 10, source: 1 };
    check(
        'firmware without the setting drives the rows of its build',
        Core.displayGeom({ rows: 4, cols: 10 }, null),
        { rows: 4, cols: 10, buildRows: 4 }
    );
    check(
        'the setting names the driven rows and the rows of the build',
        Core.displayGeom(fw2, rows2of4),
        {
            rows: 2,
            cols: 10,
            buildRows: 4
        }
    );
    check('no firmware record: no geometry', Core.displayGeom(null, null), null);
    check(
        'the board chip names the rows of the build and the driven rows',
        Core.boardText(fw2, 2, rows2of4),
        '10-10 v2, 10 columns x 4 rows, 2 driven'
    );
    check(
        'all rows driven: no extra words',
        Core.boardText({ rows: 4, cols: 10 }, 0, { rows: 4, buildRows: 4, cols: 10, source: 0 }),
        '10 columns x 4 rows, board not reported'
    );
    check('a stored setting is no problem', Core.rowsProblem(rows2of4), '');
    checkBool(
        'a damaged setting is named',
        /damaged/.test(Core.rowsProblem({ rows: 4, buildRows: 4, cols: 10, source: 2 }))
    );
    // The 10-10 as found on 2026-12-21: 4 rows driven, panels fitted in rows 1 and 2.
    const inv = { entries: [] };
    for (let i = 1; i <= 40; i++) inv.entries.push({ panel: i, status: i <= 20 ? 4 : 1 });
    const g4 = { rows: 4, cols: 10, buildRows: 4 };
    check('rows where no panel answers', Core.emptyRows(inv, g4), [3, 4]);
    checkBool(
        'the hint names the rows and the setting that fits',
        /row 3 and 4/.test(Core.emptyRowsText(inv, g4)) &&
            /set to drive 2/.test(Core.emptyRowsText(inv, g4))
    );
    inv.entries[25].status = 4;
    check('one panel in a row is enough', Core.emptyRows(inv, g4), [4]);
    check(
        'an arena where nothing answers is not a row problem',
        Core.emptyRows({ entries: inv.entries.map((e) => ({ panel: e.panel, status: 1 })) }, g4),
        []
    );
    check(
        'an inventory of another size is not judged',
        Core.emptyRows(inv, { rows: 2, cols: 10 }),
        []
    );
    const mid = { entries: [] };
    for (let i = 1; i <= 30; i++) mid.entries.push({ panel: i, status: i > 10 && i <= 20 ? 1 : 4 });
    checkBool(
        'an empty row in the middle gets no setting advice',
        /row 2/.test(Core.emptyRowsText(mid, { rows: 3, cols: 10 })) &&
            !/set to drive/.test(Core.emptyRowsText(mid, { rows: 3, cols: 10 }))
    );

    // How a pattern fits.
    const g2 = { rows: 2, cols: 10, buildRows: 4 };
    check('the same size fits', Core.patternFit({ rows: 2, cols: 10 }, g2).fit, 'exact');
    const larger = Core.patternFit({ rows: 4, cols: 10 }, g2);
    check('more rows, the same columns: larger', larger.fit, 'larger');
    checkBool(
        'the warning names both sizes, the rows that reach the arena and who leaves out the others',
        /4 x 10 panels/.test(larger.text) &&
            /drives 2 x 10/.test(larger.text) &&
            /rows 1 to 2 of 4/.test(larger.text) &&
            /controller leaves out/.test(larger.text)
    );
    check('fewer rows: another size', Core.patternFit({ rows: 2, cols: 10 }, g4).fit, 'other');
    check('other columns: another size', Core.patternFit({ rows: 4, cols: 12 }, g2).fit, 'other');
    check(
        'no pattern info or no geometry: not judged',
        [Core.patternFit(null, g2).fit, Core.patternFit({ rows: 2, cols: 10 }, null).fit],
        ['unknown', 'unknown']
    );

    // The frames sent for a larger pattern are the first rows of the file, byte for byte.
    const R = 80;
    const C = 200;
    const frames = [];
    for (let f = 0; f < 3; f++) {
        const g = new Uint8Array(R * C);
        for (let r = 0; r < R; r++) for (let c = 0; c < C; c++) g[r * C + c] = (r + c + f) % 16;
        frames.push(g);
    }
    const enc = (rowCount, fr, stretch) =>
        new Uint8Array(
            PatEncoder.encode({
                generation: 'G6',
                gs_val: 16,
                numFrames: fr.length,
                rowCount,
                colCount: 10,
                pixelRows: rowCount * 20,
                pixelCols: C,
                frames: fr,
                stretchValues: fr.map(() => stretch)
            })
        );
    const tall = enc(4, frames, 0);
    const info = { rows: 4, cols: 10, frameCount: 3, gsVal: 2 };
    check(
        'the gray-level byte of the file: 1 = 2 levels, 2 = 16 levels',
        [Core.patternLevels({ gsVal: 1 }), Core.patternLevels({ gsVal: 2 })],
        [2, 16]
    );
    const lay = Core.patternLayout(tall, info);
    check(
        'layout of a version 2 file',
        [lay.headerSize, lay.block, lay.panels, lay.frameSize],
        [18, 203, 40, 4 + 40 * 203 + 2]
    );
    throws('a file of another length is refused', () =>
        Core.patternLayout(tall.subarray(0, tall.length - 1), info)
    );
    const v1 = new Uint8Array(17 + 3 * (4 + 40 * 203));
    v1[17] = 0x46;
    v1[18] = 0x52;
    check(
        'a version 1 file has a 17-byte header and no frame check',
        [Core.patternLayout(v1, info).headerSize, Core.patternLayout(v1, info).frameSize],
        [17, 4 + 40 * 203]
    );
    // The same picture, its two bottom panel rows only, at range 3.
    const low = enc(2, [frames[2].subarray(0, 40 * C)], 3);
    const want = low.subarray(
        PatEncoder.G6_HEADER_SIZE,
        PatEncoder.G6_HEADER_SIZE + Wire.streamFrameBytes(20, 16)
    );
    const got = Core.streamPayload(tall, lay, 2, 20, 3);
    check(
        'frame 2, rows 1 and 2, at range 3 = the 2-row pattern of the same picture',
        Array.from(got),
        Array.from(want)
    );
    checkBool(
        'the payload is what the stream request takes',
        Wire.encodeStreamFrame(got, { panels: 20 }).length === 2 + got.length
    );
    check(
        'range null keeps the byte of the file',
        Core.streamPayload(tall, lay, 0, 20, null)[4 + 202],
        0
    );
    throws('a frame past the end is refused', () => Core.streamPayload(tall, lay, 3, 20, 0));
    throws('more panels than the file has is refused', () =>
        Core.streamPayload(tall, lay, 0, 41, 0)
    );

    check(
        'frame index by time, forward',
        [0, 49, 50, 999, 1000].map((ms) => Core.streamFrameAt(ms, 20, 0, 8)),
        [0, 0, 1, 3, 4]
    );
    check('… wraps at the last frame', Core.streamFrameAt(1000, 20, 6, 8), 2);
    check(
        '… backward',
        [0, 50, 100].map((ms) => Core.streamFrameAt(ms, -20, 0, 8)),
        [0, 7, 6]
    );
}

// ─────────────── firmware of 2026-12-30: calibration mark, supply mean, uneven rates ───────────────
console.log('\n=== firmware of 2026-12-30 ===');
{
    // The mark of the calibration record (0xA7 flags bit 6).
    check('the mark is flags bit 6', GW.CAL_AI2_OTHER_CONVERTER, 0x40);
    check('no record = no mark', GW.ai2CalRepeat(null), false);
    check('flags 0x40 = repeat the calibration', GW.ai2CalRepeat({ flags: 0x40 }), true);
    check('other flag bits are not the mark', GW.ai2CalRepeat({ flags: 0xbf }), false);
    check(
        'calibrated and marked',
        Core.calNote({ cal1: true, cal2: true }, 'repeat'),
        'Analog In 2: calibrated, repeat the calibration. '
    );
    check('calibrated, no mark: nothing to say', Core.calNote({ cal1: true, cal2: true }, ''), '');
    checkBool(
        'a record that could not be read is said, not passed over',
        /could not be read/.test(Core.calNote({ cal1: true, cal2: true }, 'unread'))
    );
    check(
        'not calibrated wins over the mark',
        Core.calNote({ cal1: false, cal2: false }, 'repeat'),
        'Analog In 1 is not calibrated. Analog In 2 is not calibrated. '
    );
    // The supply current: a mean, never one 1 ms value.
    checkBool(
        'the supply mean is over 7 ms or more, whole cycles of 5 ms and of 7 ms',
        Core.SUPPLY_MEAN_MIN_MS >= 7 &&
            Core.SUPPLY_MEAN_MS % 5 === 0 &&
            Core.SUPPLY_MEAN_MS % 7 === 0
    );
    const sm = Core.createSupplyMean();
    for (let i = 0; i < 6; i++) sm.add({ supplyMa: 1000 });
    check('fewer than 7 values: no mean yet', sm.value(), null);
    check('the 7th value gives one', sm.add({ supplyMa: 1000 }), 1000);
    sm.add({ supplyMa: 9000, supplyHeld: true });
    check('a held sample is not a new measurement', [sm.value(), sm.size], [1000, 7]);
    sm.clear();
    check('after clear there is no mean', sm.value(), null);
    // The window is of time: held samples take their milliseconds, so a long hold ends
    // the mean, and the values after it are not mixed with the ones before.
    for (let i = 0; i < 35; i++) sm.add({ supplyMa: 4400 });
    check('35 measured ms at 4.4 A', sm.value(), 4400);
    for (let i = 0; i < 20; i++) sm.add({ supplyMa: 4400, supplyHeld: true });
    check(
        '20 held ms: the mean is of the 15 measured ms that are left',
        [sm.value(), sm.size],
        [4400, 15]
    );
    for (let i = 0; i < 1000; i++) sm.add({ supplyMa: 4400, supplyHeld: true });
    check('a long hold: no mean, not the old value', [sm.value(), sm.size], [null, 0]);
    for (let i = 0; i < 6; i++) sm.add({ supplyMa: 200 });
    check('6 new values after the hold: not yet', sm.value(), null);
    check('the 7th: the new level only', sm.add({ supplyMa: 200 }), 200);
    for (let i = 0; i < 40; i++) sm.add({ supplyMa: 200 }, 1000 + i);
    check('fresh at the time of the last sample', sm.value(1039), 200);
    check('still shown just inside the limit', sm.value(1039 + Core.SUPPLY_STALE_MS), 200);
    check(
        'no sample for longer than the limit: no mean',
        sm.value(1040 + Core.SUPPLY_STALE_MS),
        null
    );
    check('one new sample and it is back', sm.add({ supplyMa: 200 }, 5000), 200);

    // A rate that does not divide the refresh rate.
    check('20 per second at 400: nothing to say', Core.rateNote(20, 400), '');
    check('400 at 400: nothing to say', Core.rateNote(400, 400), '');
    check(
        '0 and no refresh rate: nothing to say',
        [Core.rateNote(0, 400), Core.rateNote(60, 0)],
        ['', '']
    );
    checkBool(
        '133 at 400: intervals of 7.5 ms and 10 ms, by design',
        /7\.5 ms and 10 ms, by design/.test(Core.rateNote(133, 400))
    );
    checkBool('a negative rate is the same', /7\.5 ms and 10 ms/.test(Core.rateNote(-133, 400)));
    check('above the refresh rate the warning speaks, not the note', Core.rateNote(500, 400), '');
    check('it is not a rate problem', Core.rateProblem(133, 400), null);
    const tp = (o) =>
        Object.assign(
            {
                type: 'controller',
                command_name: 'trialParams',
                mode: 2,
                frame_index: 0,
                duration: 1,
                gain: 0
            },
            o
        );
    const exp = {
        conditions: [
            { name: 'even', commands: [tp({ pattern: 'all_on', frame_rate: 100 })] },
            { name: 'uneven', commands: [tp({ pattern: 'all_on', frame_rate: 133 })] }
        ],
        sequence: [
            { kind: 'ref', condition_name: 'even' },
            { kind: 'ref', condition_name: 'uneven' }
        ]
    };
    const plan = Core.protocolPlan(exp, {
        steps: Runner.flattenStructure(exp, {}).steps,
        lookup: Core.patternLookup(['001_all_on.pat']),
        refreshHz: 400
    });
    check(
        'a protocol with 133 per second: no warning, no blocker',
        [plan.warnings, plan.blockers],
        [[], []]
    );
    check(
        'and one note, for the uneven trial only',
        plan.notes.map((n) => n.replace(/: Pattern rate.*/, '')),
        ['Condition uneven']
    );
    checkBool('the note has the intervals', /7\.5 ms and 10 ms, by design/.test(plan.notes[0]));
    {
        const many = {
            conditions: ['a', 'b', 'c'].map((name) => ({
                name,
                commands: [tp({ pattern: 'all_on', frame_rate: name === 'c' ? 300 : 133 })]
            })),
            sequence: ['a', 'b', 'c', 'a', 'b'].map((n) => ({ kind: 'ref', condition_name: n }))
        };
        const p2 = Core.protocolPlan(many, {
            steps: Runner.flattenStructure(many, {}).steps,
            lookup: Core.patternLookup(['001_all_on.pat']),
            refreshHz: 400
        });
        check(
            'one note per rate, with its conditions, however many trials',
            p2.notes.map((n) => n.replace(/: Pattern rate (\d+).*/, ' @$1')),
            ['Conditions a, b @133', 'Condition c @300']
        );
    }
    check('a pattern of one frame is not stepped: no note', Core.rateNote(133, 400, 1), '');
    check(
        'a protocol with a one-frame pattern at 133 per second: no note',
        Core.protocolPlan(exp, {
            steps: Runner.flattenStructure(exp, {}).steps,
            lookup: Core.patternLookup(['001_all_on.pat']),
            refreshHz: 400,
            frameCount: (index) => (index === 1 ? 1 : undefined)
        }).notes,
        []
    );
    checkBool(
        'the note speaks of expected intervals',
        /are expected at intervals of/.test(Core.rateNote(133, 400))
    );
    checkBool('two frames: the note', Core.rateNote(133, 400, 2) !== '');
}

// ─────────────── one build per board (2026-12-30): bits 18 and 19, the build name ───────────────
console.log('\n=== one firmware build per board ===');
{
    const info = (bits) => ({ featureBits: bits >>> 0, capabilities: [] });
    check('feature bits 18 and 19', [GW.FEATURE.LED_SCAN, GW.FEATURE.PANEL_RAW], [18, 19]);
    check(
        'the build is named from the board id and bits 18 and 19',
        [
            GW.buildName(2, info(0x000fffff)), // arena-10-10-v2
            GW.buildName(3, info(0x000affff)), // arena-10-14: no power input, no LED scan
            GW.buildName(1, info(0x0002fffd)), // arena-10-10-v1 sets neither bit
            GW.buildName(2, info(0x0003ffff)), // the bench build before 1fc197b
            GW.buildName(2, null),
            GW.buildName(0, info(0x000fffff))
        ],
        ['arena-10-10-v2', 'arena-10-14', null, null, null, null]
    );
    const g = Core.gates(info(0x000fffff));
    check(
        'gates name the LED scan and the raw panel message',
        [g.ledScan, g.panelRaw],
        [true, true]
    );
    const g14 = Core.gates(info(0x000affff));
    check(
        'the 10-14 build: no power input, no LED scan',
        [g14.power, g14.ledScan, g14.panelRaw],
        [false, false, true]
    );
    checkBool(
        'the build line names the build and says the page uses neither command',
        /arena-10-10-v2/.test(Core.buildText(2, info(0x000fffff))) &&
            /this page uses neither/.test(Core.buildText(2, info(0x000fffff)))
    );
    check('no build line for firmware that does not say', Core.buildText(2, info(0x0003ffff)), '');
    check(
        'the page has no command for the LED scan or the raw panel message',
        Object.values(GW.OPCODES).filter((v) => v === 0xd7 || v === 0xda || v === 0xdb),
        []
    );

    // Reply counts. The controller does not count a position its panel list knows as empty,
    // so a count on such a position is named apart and is not a warning.
    const recs = [
        { panel: 1, present: true, bad: 0 },
        { panel: 2, present: true, bad: 0 },
        { panel: 21, present: false, bad: 80 },
        { panel: 22, present: false, bad: 80 }
    ];
    check(
        'reply line: nothing bad, a count on an empty position is named apart',
        Core.replyLine(recs),
        {
            text: 'Panel replies: no bad reply from a panel that is present. Positions 21-22, where no panel answers: 160 bad replies counted.',
            level: ''
        }
    );
    recs[1].bad = 3;
    const bad = Core.replyLine(recs);
    checkBool(
        'reply line: a panel that is present and has bad replies is a warning',
        bad.level === 'warn' && /bad replies from panel 2 \(3\)/.test(bad.text)
    );
    recs[1].bad = 65535;
    checkBool(
        'reply line: a count at its limit is said so',
        /65535 or more/.test(Core.replyLine(recs).text)
    );
    check(
        'reply line: no empty position with a count, no second sentence',
        Core.replyLine([
            { panel: 1, present: true, bad: 0 },
            { panel: 21, present: false, bad: 0 }
        ]),
        { text: 'Panel replies: no bad reply from a panel that is present.', level: '' }
    );
    check(
        'reply line: the reply check is off, so the line does not say "no bad reply"',
        Core.replyLine(recs, { checkOn: false, checked: 0 }),
        {
            text: 'Panel replies: the reply check of this controller is switched off, so nothing is counted.',
            level: ''
        }
    );
    check(
        'reply line: nothing checked yet, so the line does not say "no bad reply"',
        Core.replyLine([{ panel: 1, present: true, bad: 0 }], { checkOn: true, checked: 0 }).text,
        'Panel replies: no reply has been counted yet (no display has run since the controller started or the counts were cleared).'
    );
    check(
        'reply line: replies were checked, the line is as without a summary',
        Core.replyLine([{ panel: 1, present: true, bad: 0 }], { checkOn: true, checked: 400 }).text,
        'Panel replies: no bad reply from a panel that is present.'
    );
    check(
        'reply line: no counts read, no line',
        Core.replyLine([{ panel: 1, present: true, bad: null }]),
        {
            text: '',
            level: ''
        }
    );
}

// ───────────────────────── on the controller built from the firmware ─────────────────────────
// A controller with a clock of its own: pass(ms) lets time go by (the page file takes at
// most 200 ms at once), ask(command) gives the reply.
async function timed(opts) {
    let clock = 1000;
    const ctl = await controller(Object.assign({ now: () => clock }, opts));
    const ask = (c) => ctl.handle(c[1] === 0x32 ? streamed(c) : c);
    return {
        ctl,
        ask,
        ok: (c) => Wire.decodeResponse(ask(c)).ok,
        pass(ms) {
            for (let left = ms; left > 0; left -= 100) {
                clock += Math.min(100, left);
                ctl.run();
            }
        }
    };
}
// The one command that is longer than the form [1 + arguments, opcode, arguments...] holds
// has its length after the opcode there: [32, length u16, arguments...].
const streamed = (c) => {
    const n = c.length - 2;
    return Uint8Array.from([0x32, n & 255, n >> 8, ...c.subarray(2)]);
};
const encodePattern = (rows, frames, range) =>
    new Uint8Array(
        PatEncoder.encode({
            generation: 'G6',
            gs_val: 16,
            numFrames: frames.length,
            rowCount: rows,
            colCount: 10,
            pixelRows: rows * 20,
            pixelCols: 200,
            frames,
            stretchValues: frames.map(() => range)
        })
    );

async function onController() {
    console.log('\n=== on the controller: what it is, its mode, its range ===');
    {
        const { ctl, ask, ok, pass } = await timed({ absent: [8] });
        const info = Wire.decodeControllerInfo(ask(Wire.encodeGetControllerInfo()));
        check('the 10-10 v2 build has every board part', Object.values(Core.gates(info)), [
            true,
            true,
            true,
            true
        ]);
        const fw = Wire.decodeFirmwareVersion(ask(Wire.encodeGetFirmwareVersion()));
        const rows = Wire.decodeActiveRows(ask(Wire.encodeGetActiveRows()));
        check('rows driven, of the rows of the build', Core.displayGeom(fw, rows), {
            rows: 2,
            cols: 10,
            buildRows: 4
        });
        let mode = GW.decodeOperatingMode(ask(GW.encodeGetOperatingMode()));
        check(
            'the board chip and the build name',
            [Core.boardText(fw, mode.boardId, rows), GW.buildName(mode.boardId, info)],
            ['10-10 v2, 10 columns x 4 rows, 2 driven', 'arena-10-10-v2']
        );
        check(
            'Standard after a start, and the record matches the table',
            [Core.modeStatus(mode), GW.modeProblem(mode), mode.running, mode.rangeMax],
            [{ text: 'Standard (400 per second)', level: 'ok' }, '', false, 6]
        );
        mode = GW.decodeOperatingMode(ask(GW.encodeSetOperatingMode(1)));
        check(
            '2P imaging: triggered, 400 per second, dark on error, as the table says',
            [mode.label, mode.panelDisplayName, mode.refreshHz, mode.darkOnError],
            ['2P imaging', 'triggered', 400, true]
        );
        check('… with nothing to say against it', GW.modeProblem(mode, 1), '');
        check('range 6 is marked there', Core.rangeText(mode, 6), '1/64*');
        check(
            'a mode the controller does not have is refused with the modes it has',
            /mode 0 Standard, 1 2P imaging/.test(
                GW.refusalText(ask(Uint8Array.from([2, 0x1d, 2])))
            ),
            true
        );
        ask(GW.encodeSetOperatingMode(0));
        checkBool('all on at range 2', ok(GW.encodeAllOn(2)));
        mode = GW.decodeOperatingMode(ask(GW.encodeGetOperatingMode()));
        check(
            'its range is read back, the display runs',
            [mode.allOnRange, mode.running],
            [2, true]
        );
        check(
            'a mode change is refused while the display runs',
            GW.refusalText(ask(GW.encodeSetOperatingMode(1))),
            'stop the display first'
        );
        checkBool('all on without a range uses that one', ok(GW.encodeAllOn()));
        pass(50);
        check('… range 2', ctl.state.range, 2);
        checkBool('Stop', ok(Wire.encodeStop()));
        check('nothing so far was a command the firmware does not know', ctl.state.unknown, 0);
        const cal = Wire.decodeAnalogCal(ask(Wire.encodeGetAnalogCal()));
        check(
            'the calibration record: both inputs, no mark',
            [cal.channels[0].valid, cal.channels[1].valid, GW.ai2CalRepeat(cal)],
            [true, true, false]
        );
    }

    console.log('\n=== on the controller: streamed frames and larger patterns ===');
    {
        const { ctl, ask, ok, pass } = await timed();
        const frameAt = (range) =>
            encodePattern(2, [Core.testFrame('checker', { rows: 2, cols: 10 })], range).subarray(
                PatEncoder.G6_HEADER_SIZE,
                PatEncoder.G6_HEADER_SIZE + Wire.streamFrameBytes(20, 16)
            );
        checkBool(
            'a test frame at range 6 is taken',
            ok(Wire.encodeStreamFrame(frameAt(6), { panels: 20 }))
        );
        checkBool(
            'one with an old duty byte is not',
            !ok(Wire.encodeStreamFrame(frameAt(128), { panels: 20 }))
        );
        ask(Wire.encodeStop());
        const info = Wire.decodePatternInfo(ask(Wire.encodeGetPatternInfo(4)));
        const geom = { rows: 2, cols: 10 };
        check('the fourth file has more rows', Core.patternFit(info, geom).fit, 'larger');
        const play = (patternId, range) =>
            Wire.encodeTrialParams({ mode: 2, patternId, frameRate: 10, range });
        check(
            'the controller plays it and leaves out 2 rows',
            [ok(play(4, 0)), ctl.state.pattern, ctl.state.rowsSkipped],
            [true, 4, 2]
        );
        ask(Wire.encodeStop());
        const bytes = ctl.patterns[3].bytes;
        const layout = Core.patternLayout(bytes, info);
        const part = (panels) =>
            Wire.encodeStreamFrame(Core.streamPayload(bytes, layout, 1, panels, 2), { panels });
        checkBool('its first two rows are taken as a streamed frame', ok(part(20)));
        pass(50);
        check(
            '… at the range sent',
            [ctl.state.displayActive, ctl.state.streamed, ctl.state.range],
            [true, 2, 2]
        );
        checkBool('all four rows in one streamed frame are not', !ok(part(40)));
        ask(Wire.encodeStop());
        const old = Wire.decodePatternInfo(ask(Wire.encodeGetPatternInfo(3)));
        check('a file that stores a duty is marked', [old.storedByte, old.oldFile], [128, true]);
        check(
            '… and plays only with a range',
            [ok(play(3, null)), ok(play(3, 2)), (pass(50), ctl.state.range)],
            [false, true, 2]
        );
        ask(Wire.encodeStop());

        const four = await timed({ rows: 4, patterns: Card.patterns(PatEncoder, 2, 10) });
        const small = Wire.decodePatternInfo(four.ask(Wire.encodeGetPatternInfo(1)));
        check(
            'fewer rows than driven: another size',
            Core.patternFit(small, { rows: 4, cols: 10 }).fit,
            'other'
        );
        checkBool(
            '… which the controller refuses, with both sizes',
            /2 x 10 panels, the controller drives 4 x 10/.test(GW.refusalText(four.ask(play(1, 0))))
        );
    }

    console.log('\n=== on the controller: supply, frame timing, samples ===');
    {
        const { ctl, ask, pass } = await timed();
        const power = () => GW.decodePowerInput(ask(GW.encodeGetPowerInput()));
        pass(3000);
        const dark = power();
        checkBool(
            'power-good, a contract, a current',
            dark.powerGood && dark.contract && dark.supplyMa > 0
        );
        ask(GW.encodeAllOn(0));
        const base = GW.decodeMetronome(ask(GW.encodeGetMetronome()));
        pass(3000);
        const bright = power();
        ask(GW.encodeAllOn(3));
        pass(3000);
        const dim = power();
        checkBool(
            'the supply current follows the light',
            bright.supplyMa > dim.supplyMa && dim.supplyMa > dark.supplyMa
        );
        const since = Core.metronomeSince(base, GW.decodeMetronome(ask(GW.encodeGetMetronome())));
        checkBool(
            '400 frames a second, and the timing is clean',
            Math.abs(since.frames - 2400) < 10 && since.clean
        );
        check(
            'the counters can be cleared',
            GW.decodeMetronome(ask(GW.encodeClearMetronome())).frames,
            0
        );

        // The samples: 1000 a second, 26 in a reply.
        const cur = Core.createSampleCursor();
        let asks = 0;
        const readOne = async (first) => {
            asks++;
            return GW.decodeAnalogSamples(ask(GW.encodeGetAnalogSamples(first, GW.SAMPLES_MAX)));
        };
        let r = await Core.drainSamples(cur, readOne);
        check('the first read: the latest 26', [r.samples.length, r.lost], [26, 0]);
        asks = 0;
        let got = 0;
        for (let i = 0; i < 50; i++) {
            pass(20);
            r = await Core.drainSamples(cur, readOne);
            got += r.samples.length;
            if (r.lost) got = NaN;
        }
        check(
            '50 reads in a second: 1000 samples, none lost, one reply each',
            [got, asks],
            [1000, 50]
        );
        const mean = Core.createSupplyMean();
        pass(100);
        r = await Core.drainSamples(cur, readOne);
        for (const s of r.samples) mean.add(s);
        checkBool(
            'the mean of the samples is the level of the supply',
            Math.abs(mean.value() - ctl.supplyLevelMa()) < 20
        );
        checkBool(
            'the status chip takes the mean when there is one',
            Core.powerText(dim, mean.value()).startsWith((mean.value() / 1000).toFixed(2) + ' A') &&
                Core.powerText(dim).startsWith((dim.supplyMa / 1000).toFixed(2) + ' A')
        );
        pass(2000);
        asks = 0;
        r = await Core.drainSamples(cur, readOne);
        check(
            'a stall of 2 s is made up in one read',
            [r.samples.length, r.lost, asks],
            [2000, 0, 77]
        );
        pass(6000);
        r = await Core.drainSamples(cur, readOne);
        check(
            'after 6 s the store has wrapped: 4096 samples and the loss',
            [r.samples.length, r.lost],
            [4096, 1904]
        );
        ask(Wire.encodeStop());
    }

    console.log('\n=== on the controller: panels ===');
    {
        // Two kinds of panels, as on the bench arena.
        const { ctl, ask, pass } = await timed({ uniform: false, absent: [8] });
        const list = () => Wire.decodePanelInventory(ask(Wire.encodeGetPanelInventory()));
        const inv = list();
        check(
            '19 of 20 panels',
            [Core.panelCountText(inv), Core.panelCount(inv).missing],
            ['19 of 20 panels', [8]]
        );
        check('the sums cover the whole firmware', Core.firmwareStartBytes(inv), null);
        ask(GW.encodeStartIdentitySweep());
        const summary = () => GW.decodeIdentitySummary(ask(GW.encodeGetPanelIdentity()));
        check('the identity read runs', summary().running, true);
        pass(1000);
        const sum = summary();
        check(
            'and ends with 19 panels',
            [sum.completed, sum.running, sum.panelsRead],
            [true, false, 19]
        );
        const recs = inv.entries.map((e) => ({
            panel: e.panel,
            present: e.status >= 2,
            fwCrc: e.crc32,
            fwStartBytes: Core.firmwareStartBytes(inv),
            identity: GW.decodePanelIdentity(ask(GW.encodeGetPanelIdentity(e.panel)))
        }));
        checkBool(
            'every panel that is there has a chip id, the absent one has none',
            recs.every((x) =>
                x.present ? x.identity.id.chipId.length === 16 : x.identity.id === null
            )
        );
        const cmp = Core.comparePanels(recs);
        check(
            'two kinds of panels are told apart',
            [
                Core.compareVerdict(cmp).level,
                cmp.lines.find((l) => l.key === 'standard').groups.length,
                cmp.lines.find((l) => l.key === 'firmware').groups.length
            ],
            ['warn', 2, 2]
        );
        const tail = Wire.decodePanelTailTable(ask(Wire.encodeGetPanelTail()));
        checkBool('panel temperatures', tail.rows[0].tempC > 20 && tail.rows[7].tempC === null);

        // The window-table test: read, apply, read back, revert.
        const table = (p) => GW.decodePanelWindows(ask(GW.encodeGetPanelWindows(p)));
        const before = [1, 2, 3].map((p) => {
            const t = GW.revertibleTable(table(p));
            return { panel: p, mode: t.mode, windows: t.windows };
        });
        const apply = (w) => GW.decodeSetPanelWindows(ask(GW.encodeApplyPanelWindows(1, 3, 1, w)));
        let set = apply([1000, 2000, 3000, 4000]);
        check('apply: three panels as requested', [set.allOk, set.okCount], [true, 3]);
        check(
            'read back, and nothing is stored on the panel',
            [table(2).activeWindows, table(2).storedWindows],
            [[1000, 2000, 3000, 4000], null]
        );
        ctl.state.inject.windowRead = [2];
        check(
            'a panel that gives no valid table',
            [Wire.decodeResponse(ask(GW.encodeGetPanelWindows(2))).ok, !!table(3)],
            [false, true]
        );
        ctl.state.inject.windowRead = [];
        ctl.state.inject.windowSet = { 2: 1 };
        set = apply([1100, 2100, 3100, 4100]);
        check(
            'a request that fails on one panel names it',
            [set.okCount, set.panels.map((x) => x.code)],
            [2, [0, 1, 0]]
        );
        ctl.state.inject.windowSet = {};
        for (const r of Core.revertPlan(before))
            ask(GW.encodeApplyPanelWindows(r.first, r.last, r.mode, r.windows));
        check(
            'Revert puts every table back',
            [1, 2, 3].map((p) => table(p).activeWindows),
            before.map((b) => b.windows)
        );
        const t3 = table(3);
        const not = (change) => GW.revertibleTable(Object.assign({}, t3, change));
        check(
            'not kept for Revert: no table, a panel status, a table that does not run yet, a mode or on-times a request cannot carry',
            [
                GW.revertibleTable(null),
                not({ panelStatus: 0x40 }),
                not({ applied: false }),
                not({ activeMode: 2 }),
                not({ activeWindows: [46000, 0, 0, 0] }),
                not({ activeWindows: [20000, 20000, 5000, 4000] })
            ],
            [null, null, null, null, null, null]
        );
        ask(GW.encodeAllOn(3));
        check(
            'no panel is read while a display runs',
            Wire.decodeResponse(ask(GW.encodeGetPanelWindows(1))).status,
            10
        );
        pass(1000);
        ask(Wire.encodeStop());
        const replies = Wire.decodePanelReplySummary(ask(Wire.encodeGetPanelReplyStats()));
        const line = Core.replyLine(
            recs.map((x, i) => Object.assign({}, x, { bad: replies.badPerPanel[i] })),
            replies
        );
        check(
            'the panel replies: none bad from a panel that is there, and the absent one is no warning',
            [line.level, line.text.startsWith('Panel replies: no bad reply from a panel that is')],
            ['', true]
        );

        // The controller drops its list when the number of rows changes.
        check(
            'the rows are set to 1 and back to 2',
            [1, 2].map((n) => Wire.decodeResponse(ask(Wire.encodeSetActiveRows(n))).ok),
            [true, true]
        );
        const none = list();
        check(
            'then no panel has been asked: "not scanned", and no row is called empty',
            [
                Core.panelsScanned(none),
                Core.panelCountText(none),
                none.entries.every((e) => e.statusName === 'unknown'),
                Core.emptyRowsText(none, { rows: 2, cols: 10 })
            ],
            [false, 'panels not scanned', true, '']
        );
        ask(Wire.encodePanelInventoryScan(0));
        const later = list();
        check(
            'after the check: which panels answer, and no check sums of their firmware',
            [Core.panelCountText(later), Core.sumsMissingText(later) !== ''],
            ['19 of 20 panels', true]
        );
        const noSums = Core.comparePanels(
            later.entries.map((e) => ({
                panel: e.panel,
                present: e.status >= 2,
                fwCrc: e.crc32,
                fwStartBytes: Core.firmwareStartBytes(later),
                identity: null
            }))
        );
        check(
            'nothing is compared then, and that is no difference',
            [noSums.lines[0].read, Core.compareVerdict(noSums).level],
            [0, '']
        );
    }

    console.log('\n=== on the controller: a list of 40 panels is read whole, or not at all ===');
    {
        const { ctl, ask } = await timed({ rows: 4, patterns: [] });
        const reads = [];
        const page = async (first) => {
            reads.push(first);
            return Wire.decodePanelInventory(
                ask(first ? Wire.encodeGetPanelInventory(first) : Wire.encodeGetPanelInventory())
            );
        };
        let r = await Core.readPanelList(page);
        check(
            'two pages, one list',
            [r.inv.entries.map((e) => e.panel).join(), r.why, reads, Core.panelCountText(r.inv)],
            [Array.from({ length: 40 }, (_, i) => i + 1).join(), '', [0, 32], '40 panels']
        );
        reads.length = 0;
        r = await Core.readPanelList(async (first) =>
            first ? (reads.push(first), null) : page(0)
        );
        check(
            'a second page that is refused: no list, with the reason, and no second try',
            [r.inv, r.why, reads, Core.panelCountText(r.inv)],
            [
                null,
                'the page from panel 33 on was refused or not understood',
                [0, 32],
                'panels not read'
            ]
        );
        // The controller checks its panels between the two pages.
        const rescan = (times) => async (first) => {
            if (first && times-- > 0) ask(Wire.encodePanelInventoryScan(0));
            return page(first);
        };
        reads.length = 0;
        r = await Core.readPanelList(rescan(1));
        check(
            'pages of two checks of the panels are not joined: the list is read again',
            [r.inv && r.inv.entries.length, r.why, reads],
            [40, '', [0, 32, 0, 32]]
        );
        reads.length = 0;
        r = await Core.readPanelList(rescan(99));
        check(
            'a list that keeps changing is given up after three reads',
            [r.inv, r.why, reads.length],
            [null, 'the controller checked its panels again during the read', 6]
        );
        r = await Core.readPanelList(async () => null);
        check(
            'no first page: no list, and the reason says so',
            [r.inv, r.why],
            [null, 'the controller refused the list, or its answer was not understood']
        );
        check('no command was unknown', ctl.state.unknown, 0);
    }
    await linkCounters();
    await blockReader();
}

// The counts of the serial line: only frames that came over the line are counted, so the
// bytes go through write() here.
async function linkCounters() {
    console.log('\n=== link counters (0x9C) ===');
    const Frame = require('../js/g6/frame.js');
    const real = require('../js/g6/wire.js');
    const ctl = await controller();
    const events = [];
    const reader = Frame.reader(Frame.MAX_N_REPLY);
    ctl.onData = (b) => events.push(...reader.feed(b).filter((e) => e.frame));
    const ask = async (c, n) => {
        events.length = 0;
        ctl.write(Frame.buildFrame(n, c.opcode, c.body));
        for (let i = 0; i < 200 && !events.length; i++) {
            await new Promise((r) => setTimeout(r, 1));
            ctl.run();
        }
        const f = events[0].frame;
        return { status: f.body[0], opcode: f.opcode, payload: f.body.slice(1), ok: !f.body[0] };
    };
    const counts = async (n) => real.decodeLinkCounters(await ask(real.encodeGetLinkCounters(), n));
    const first = await counts(1);
    await ask(real.encodeGetControllerInfo(), 2);
    const base = await counts(3);
    check(
        'two more commands ran, two more replies went out',
        [base.version, base.run - first.run, base.replies - first.replies],
        [2, 2, 2]
    );
    check('nothing that must stay 0 was counted', Core.linkSince(null, base).faults, 0);
    // A damaged frame: one byte of a good frame changed.
    const hurt = Frame.buildFrame(4, 0xc2, []);
    hurt[hurt.length - 1] ^= 0x55;
    ctl.write(hurt);
    const now = await counts(5);
    const d = Core.linkSince(base, now);
    check(
        'one more command ran (the read itself), one bad frame, its bytes dropped',
        [d.run, d.badFrames, d.bytesDropped, d.faults],
        [1, 1, hurt.length, 1 + hurt.length]
    );
    check(
        'the chip names them',
        Core.linkText(d),
        '1 bad frame, ' + hurt.length + ' bytes dropped'
    );
    check('a clean link', Core.linkText(Core.linkSince(base, base)), 'clean · 0 commands');
    check('no read: not read', Core.linkText(Core.linkSince(base, null)), 'not read');
    checkBool(
        "the detail has every count, since Connect and in the controller's count",
        Core.linkDetail(d, now).split('\n').length === 7 &&
            /bad frames: 1 since Connect, 1 in the controller's count/.test(Core.linkDetail(d, now))
    );
    // A controller that restarted counts from 0 again: no negative numbers.
    const after = Core.linkSince(now, base);
    check('counts below the base start at 0', after.badFrames >= 0 && after.run >= 0, true);
    // ... and every count does, not only the one that fell (review of 2027-01-01): with a
    // base of 2 dropped replies, the counts 0, 1, 2, 3 after a restart read 0, 1, 0, 1.
    const zero = {
        run: 0,
        replies: 0,
        badFrames: 0,
        unfinished: 0,
        refused: 0,
        bytesDropped: 0,
        repliesDropped: 0
    };
    const b2 = Object.assign({}, zero, { run: 500, replies: 500, repliesDropped: 2 });
    let lb = b2;
    let prev = b2;
    const seen = [];
    const flags = [];
    [0, 1, 2, 3].forEach((n, i) => {
        const s = Object.assign({}, zero, { run: 3 + i, replies: 3 + i, repliesDropped: n });
        const rb = Core.linkRebase(lb, prev, s);
        lb = rb.base;
        prev = s;
        flags.push(rb.restarted);
        seen.push(Core.linkSince(lb, s).repliesDropped);
    });
    check(
        'after a restart the dropped replies read 0, 1, 2, 3: a fault does not go back to clean',
        seen,
        [0, 1, 2, 3]
    );
    check('the restart is seen once', flags, [true, false, false, false]);
    check(
        'one sample held against the old base: every count from 0, not only the one that fell',
        Core.linkSince(b2, Object.assign({}, zero, { run: 4, replies: 4, repliesDropped: 2 }))
            .repliesDropped,
        2
    );
    check(
        'a sample below the one before it is a restart, even above the base',
        Core.linkRebase(
            zero,
            Object.assign({}, zero, { run: 40 }),
            Object.assign({}, zero, { run: 2 })
        ).restarted,
        true
    );
    check(
        'counts that only rise keep their base; the first sample is the base; no sample changes nothing',
        [
            Core.linkRebase(b2, b2, Object.assign({}, b2, { run: 501 })).base === b2,
            Core.linkRebase(null, null, b2).base === b2,
            Core.linkRebase(b2, b2, null).base === b2,
            Core.linkRebase(b2, b2, null).restarted
        ],
        [true, true, true, false]
    );
    check(
        'what the counts are counted from, in words',
        [
            Core.linkFromText('connect'),
            Core.linkFromText('click'),
            Core.linkFromText('restart'),
            Core.linkFromText()
        ],
        [
            'since Connect',
            'since the counts were started here',
            'since the counts went back',
            'since Connect'
        ]
    );
    checkBool(
        'the detail says so after a click',
        /bad frames: 1 since the counts were started here, 1 in the controller's count/.test(
            Core.linkDetail(d, now, 'click')
        )
    );
    check(
        'a reply of another version is not read',
        GW.decodeLinkCounters(Uint8Array.from([2 + 29, 0, 0x9c, 3, ...new Array(28).fill(0)])),
        null
    );
    check(
        'a short reply is not read',
        GW.decodeLinkCounters(Uint8Array.from([2 + 5, 0, 0x9c, 2, 0, 0, 0, 0])),
        null
    );
    check(
        'a refusal is not read',
        GW.decodeLinkCounters(Uint8Array.from([2 + 1, 3, 0x9c, 0x55])),
        null
    );
}

async function blockReader() {
    console.log('\n=== a pattern file, read in blocks ===');
    {
        const { ctl, ask, ok } = await timed();
        const file = ctl.patterns[0].bytes;
        const size = file.length;
        const seen = [];
        // readFileBlocks() sends commands as js/g6/wire.js makes them.
        const viaWire = (onAsk) => async (cmd, o) => {
            seen.push({ cmd, o });
            const other = onAsk ? onAsk(cmd) : undefined;
            return other !== undefined ? other : Wire.replyOf(ask(Wire.bytesOf(cmd)));
        };
        const block = (index, offset, length) =>
            Wire.decodeBlock(ask(Wire.encodeBlockRead(index, offset, length)));
        check(
            'the request: index, offset and a 16-bit length',
            bytes(Wire.encodeBlockRead(3, 0x01020304, 480)),
            [9, 0x8c, 3, 0, 4, 3, 2, 1, 0xe0, 0x01]
        );
        throws('pattern 0 is refused here', () => Wire.encodeBlockRead(0, 0, 480));
        throws('an offset below 0 too', () => Wire.encodeBlockRead(1, -1, 480));
        throws('a block above 4096 too', () => Wire.encodeBlockRead(1, 0, 4097));
        throws('an index that is not whole too', () => Wire.encodeBlockRead(1.5, 0, 480));
        check(
            'an offset that is the size gives no bytes',
            [block(1, size, 480).ok, block(1, size, 480).data.length],
            [true, 0]
        );
        check('an offset past it is refused', block(1, size + 1, 480).ok, false);
        const progress = [];
        const whole = await GW.readFileBlocks(viaWire(), 1, {
            send: { background: true },
            onProgress: (got, sz) => progress.push([got, sz])
        });
        check(
            'a whole file in blocks of 480: every byte, the number of blocks, the progress',
            [
                Buffer.from(whole.bytes).equals(Buffer.from(file)),
                whole.blocks,
                seen.length,
                progress.length,
                progress[progress.length - 1],
                seen.every((s) => s.cmd.body[6] === 0xe0 && s.cmd.body[7] === 1 && s.o.background)
            ],
            [
                true,
                Math.ceil(size / 480),
                Math.ceil(size / 480),
                Math.ceil(size / 480),
                [size, size],
                true
            ]
        );
        const big = await GW.readFileBlocks(viaWire(), 1, { blockBytes: 4096 });
        check(
            'and in blocks of 4096 (the most the controller gives)',
            [Buffer.from(big.bytes).equals(Buffer.from(file)), big.blocks],
            [true, Math.ceil(size / 4096)]
        );
        const fails = async (name, p, re, code) => {
            let said = null;
            try {
                await p;
            } catch (e) {
                said = e;
            }
            checkBool(
                name,
                !!said && re.test(said.message) && (code === undefined || said.code === code),
                said && said.message
            );
        };
        seen.length = 0;
        await fails(
            'a file the controller reports as larger than the limit is not read: one request, nothing allocated',
            GW.readFileBlocks(viaWire(), 1, { maxBytes: size - 1 }),
            /refused: the controller reports a file of/
        );
        check('one request went out for it', seen.length, 1);
        let asked = 0;
        seen.length = 0;
        await fails(
            'a read that is no longer wanted ends between two blocks',
            GW.readFileBlocks(viaWire(), 1, { cancelled: () => ++asked > 4 }),
            /cancelled at 960\//,
            GW.READ_CANCELLED
        );
        check('two blocks were read, no third request', seen.length, 2);
        await fails(
            'no pattern with that index: the text of the controller',
            GW.readFileBlocks(viaWire(), 200, {}),
            /failed at byte 0: Index out of range/
        );
        checkBool('all on', ok(Wire.encodeAllOn(3)));
        await fails(
            'a display runs: the text of the controller, which the page reads',
            GW.readFileBlocks(viaWire(), 1, {}),
            /stop display first/i
        );
        checkBool('All off', ok(Wire.encodeAllOff()));
        const fake = (change) =>
            viaWire((cmd) => {
                const off = new DataView(cmd.body.buffer).getUint32(2, true);
                const base = {
                    size,
                    offset: off,
                    generation: 1,
                    index: 1,
                    n: Math.min(480, size - off)
                };
                const f = Object.assign(base, change(off) || {});
                const p = new Uint8Array(12 + f.n);
                new DataView(p.buffer).setUint32(0, f.size, true);
                new DataView(p.buffer).setUint32(4, f.offset, true);
                new DataView(p.buffer).setUint16(8, f.generation, true);
                new DataView(p.buffer).setUint16(10, f.index, true);
                return f.raw !== undefined
                    ? f.raw
                    : { status: 0, opcode: 0x8c, payload: p, ok: true };
            });
        await fails(
            'a reply for another offset',
            GW.readFileBlocks(
                fake((off) => (off ? { offset: 0 } : null)),
                1,
                {}
            ),
            /failed at byte 480: the reply is for pattern 1, byte 0/
        );
        await fails(
            'a reply for another pattern',
            GW.readFileBlocks(
                fake(() => ({ index: 2 })),
                1,
                {}
            ),
            /the reply is for pattern 2/
        );
        await fails(
            'the pattern list changed while the file was read',
            GW.readFileBlocks(
                fake((off) => (off ? { generation: 2 } : null)),
                1,
                {}
            ),
            /the files on the card changed/
        );
        await fails(
            'the file size changed while it was read',
            GW.readFileBlocks(
                fake((off) => (off ? { size: size + 1 } : null)),
                1,
                {}
            ),
            /the files on the card changed/
        );
        await fails(
            'a block with fewer bytes than asked for',
            GW.readFileBlocks(
                fake((off) => (off ? { n: 479 } : null)),
                1,
                {}
            ),
            /a block of 479 bytes, expected 480/
        );
        await fails(
            'a reply to another command',
            GW.readFileBlocks(
                fake(() => ({
                    raw: { status: 0, opcode: 0x88, payload: new Uint8Array(20), ok: true }
                })),
                1,
                {}
            ),
            /no block reply/
        );
        await fails(
            'a reply that is bytes',
            GW.readFileBlocks(
                fake(() => ({ raw: Uint8Array.from([2, 0, 0x8c]) })),
                1,
                {}
            ),
            /no block reply/
        );
        let bad = '';
        try {
            await GW.readFileBlocks(viaWire(), 1, { blockBytes: 5000 });
        } catch (e) {
            bad = e.message;
        }
        checkBool(
            'a block size above 4096 is refused',
            /blockBytes must be 1\.\.4096/.test(bad),
            bad
        );
    }
}

async function samplesWithGaps() {
    console.log('\n=== samples: gaps, failures, restarts ===');
    // A gap in the middle of one read: its place is kept, so a mean never mixes the
    // values of the two sides (26 samples at 1 A, 74 lost, 9 at 3 A).
    const mk = (first, count, ma, next) => ({
        first,
        count,
        next,
        samples: Array.from({ length: count }, () => ({ ai1Mv: 0, ai2Mv: 0, supplyMa: ma }))
    });
    const replies = [mk(0, 26, 1000, 26), mk(100, 9, 3000, 109)];
    const c2 = Core.createSampleCursor();
    c2.accept(mk(0, 0, 0, 0));
    const g = await Core.drainSamples(c2, async () => replies.shift());
    check('the drain names where the gap is', [g.samples.length, g.lost, g.gaps], [35, 74, [26]]);
    const mean = Core.createSupplyMean();
    let shown = null;
    g.samples.forEach((smp, i) => {
        if (g.gaps.includes(i)) mean.clear();
        shown = mean.add(smp);
    });
    check('the mean after the gap is of the new values only', shown, 3000);

    // A later read that fails: the samples already taken are returned, not dropped.
    const c3 = Core.createSampleCursor();
    c3.accept(mk(0, 0, 0, 0));
    let calls = 0;
    const part = await Core.drainSamples(c3, async () => {
        if (calls++ === 0) return mk(0, 26, 1000, 60);
        throw new Error('timeout');
    });
    check(
        'a failed second read keeps the first 26 samples',
        [part.samples.length, part.replies],
        [26, 1]
    );
    check('and the next read goes on after them', c3.first(), 26);
    check('the failure is reported with them, not passed over', part.error, 'timeout');
    check('with the age of the newest sample: 34 ms behind the controller', part.behind, 34);
    check('a read that reaches the newest sample is 0 ms behind', g.behind, 0);
    {
        // The mean takes the time of the newest sample, so a backlog is not shown as now.
        const old = Core.createSupplyMean();
        const now = 100000;
        for (let k = 0; k < 35; k++) old.add({ supplyMa: 1000 }, now - 1500);
        check('samples that are 1.5 s old give no present value', old.value(now), null);
        for (let k = 0; k < 35; k++) old.add({ supplyMa: 1000 }, now - 34);
        check('samples that are 34 ms old do', old.value(now), 1000);
    }

    // A controller that restarted: its sample numbers start again, which is a gap too.
    const c4 = Core.createSampleCursor();
    c4.accept(mk(5000, 10, 1000, 5010));
    const again = await Core.drainSamples(c4, async () => mk(0, 12, 2000, 12));
    check('a restart of the controller is a gap', [again.samples.length, again.gaps], [12, [0]]);
    check('and it is named', again.restarted, true);
    // The firmware's answer right after a restart is often empty (the number asked for
    // is beyond its new count): the gap waits for the first samples.
    const c5 = Core.createSampleCursor();
    c5.accept(mk(5000, 10, 4400, 5010));
    const empty = await Core.drainSamples(c5, async () => mk(5, 0, 0, 5));
    check(
        'an empty reply after a restart: named at once, no samples, no gap yet',
        [empty.restarted, empty.samples.length, empty.gaps],
        [true, 0, []]
    );
    const later = await Core.drainSamples(c5, async () => mk(5, 12, 180, 17));
    check(
        'the first samples after it carry the gap',
        [later.samples.length, later.gaps],
        [12, [0]]
    );
    const next = await Core.drainSamples(c5, async () => mk(17, 3, 180, 20));
    check('and the ones after that follow on', [next.gaps, next.restarted], [[], false]);
    // One page as the pure check sees it.
    const first = { first: 0, n: 32, panelCount: 40, scanId: 7, flags: 0x0b };
    const page = (over) =>
        Object.assign(
            { first: 32, n: 8, panelCount: 40, scanId: 7, flags: 0x0b, entries: new Array(8) },
            over
        );
    check(
        'a page is held against the first: position, count, scan number, state, size',
        [
            Core.panelPageProblem(first, 32, page()),
            Core.panelPageProblem(first, 32, page({ first: 0 })).why,
            Core.panelPageProblem(first, 32, page({ panelCount: 20 })).changed,
            Core.panelPageProblem(first, 32, page({ scanId: 8 })).changed,
            Core.panelPageProblem(first, 32, page({ flags: 0x0f })).changed,
            Core.panelPageProblem(first, 32, page({ entries: new Array(9) })).why,
            Core.panelPageProblem(first, 32, page({ n: 0, entries: [] })).why
        ],
        [
            null,
            'the page from panel 33 on starts at panel 1',
            true,
            true,
            true,
            'the page from panel 33 on has more panels than the list',
            'the page from panel 33 on was empty'
        ]
    );
}

(async () => {
    await samplesWithGaps();
    await onController();
    console.log(`\n=== Summary ===\n${total - failures} / ${total} checks passed`);
    process.exit(failures > 0 ? 1 : 0);
})();
