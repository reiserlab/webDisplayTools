#!/usr/bin/env node
/**
 * G6 Studio (g6_studio.html): the page's own wire module (js/g6-studio-wire.js, checked
 * against the byte layouts of controller-modes-range-contract-2026-12-21.md), its pure
 * logic (js/g6-studio-core.js), the simulated controller (js/g6-studio-sim.js, every
 * reply decoded with the real decoders) and the page's wiring.
 */
'use strict';
const fs = require('fs');
const path = require('path');
const Wire = require('../js/arena-wire-g6.js');
const GW = require('../js/g6-studio-wire.js');
const Core = require('../js/g6-studio-core.js');
const Sim = require('../js/g6-studio-sim.js');
const PatEncoder = require('../js/pat-encoder.js');
const Runner = require('../js/arena-runner-g6.js');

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
check('all-on at range 3 = [02 FF 03]', bytes(GW.encodeAllOnRange(3)), [0x02, 0xff, 0x03]);
throws('all-on range 7 is refused', () => GW.encodeAllOnRange(7));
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

console.log('\n=== wire: feature gates ===');
{
    const info = { featureBits: (1 << 14) | (1 << 16) | (1 << 1) };
    check(
        'bits 1, 14, 16 set; 15 clear',
        [
            GW.hasFeature(info, 1),
            GW.hasFeature(info, 14),
            GW.hasFeature(info, 15),
            GW.hasFeature(info, 16)
        ],
        [true, true, false, true]
    );
    check('no feature list = no feature', GW.hasFeature({ featureBits: null }, 14), false);
    check('no reply = no feature', GW.hasFeature(null, 14), false);
    const g = Core.gates(info, { dio34: true });
    check(
        'gates',
        [g.range, g.modes, g.power, g.qwiic, g.dio34, g.identity],
        [true, false, true, true, true, false]
    );
    checkBool('a closed gate has a reason', Core.gateReason(g, 'modes').length > 10);
    check('an open gate has none', Core.gateReason(g, 'range'), '');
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
    const info = GW.decodePatternInfoFlags(
        frame(0x88, 0, [...le16(8), 2, 2, 10, 0, 0, ...le32(1000), 128, 1])
    );
    check('pattern info: an old file', [info.storedByte, info.oldFile], [128, true]);
    const info12 = GW.decodePatternInfoFlags(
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
        ['Modes are off: x.', 'This controller firmware has no operating modes (feature 15).', '']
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
        rangeFirmware: true,
        refreshHz: 400
    });
    check('no blockers', plan.blockers, []);
    check(
        'a condition the sequence never reaches is not checked',
        plan.patterns.map((p) => p.name),
        ['all_on']
    );
    check(
        'range 3 goes out as trial parameter 4',
        plan.conditionsByName.get('a').commands[0].duty,
        4
    );
    check('the protocol itself is not changed', exp.conditions[0].commands[0].duty, undefined);
    check('no range = the stored byte', plan.conditionsByName.get('b').commands[0].duty, undefined);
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
    check(
        'the runner sends the range in the 12th trial parameter',
        [ir.op, ir.params.duty],
        ['trialParams', 4]
    );

    const dutyExp = {
        conditions: [{ name: 'a', commands: [tp({ pattern: 'all_on', duty: 128 })] }],
        sequence: [{ kind: 'ref', condition_name: 'a' }]
    };
    const dutySteps = Runner.flattenStructure(dutyExp, {}).steps;
    checkBool(
        'an old `duty` blocks the run on range firmware',
        Core.protocolPlan(dutyExp, {
            steps: dutySteps,
            lookup: one,
            rangeFirmware: true
        }).blockers.some((b) => /duty/.test(b))
    );
    check(
        'and passes on older firmware',
        Core.protocolPlan(dutyExp, { steps: dutySteps, lookup: one, rangeFirmware: false })
            .blockers,
        []
    );
    checkBool(
        '`range` blocks the run on firmware without it',
        Core.protocolPlan(exp, { steps, lookup: one, rangeFirmware: false }).blockers.some((b) =>
            /range/.test(b)
        )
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
            lookup: one,
            rangeFirmware: true
        }).blockers.length === 1
    );
    checkBool(
        'a missing pattern blocks the run',
        Core.protocolPlan(exp, {
            steps,
            lookup: Core.patternLookup([]),
            rangeFirmware: true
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

// ───────────────────────── simulated controller ─────────────────────────
console.log('\n=== simulator: every reply decodes with the real decoders ===');
{
    let clock = 1000000;
    const pats = Sim.defaultPatterns(PatEncoder, 2, 10);
    const ctl = Sim.createController({ now: () => clock, patterns: pats, absent: [8] });
    const ask = (req) => ctl.handle(req);
    const ok = (req) => Wire.decodeResponse(ask(req)).ok;

    const info = Wire.decodeControllerInfo(ask(Wire.encodeGetControllerInfo()));
    const g = Core.gates(info, Wire.decodeFirmwareVersion(ask(Wire.encodeGetFirmwareVersion())));
    check(
        'gates of the simulated controller',
        [
            g.range,
            g.modes,
            g.power,
            g.qwiic,
            g.identity,
            g.windows,
            g.health,
            g.dio34,
            g.pwm,
            g.tail
        ],
        new Array(10).fill(true)
    );
    checkBool(
        'the boot gate reads its features',
        info.features.includes('boot_scan_flag') && info.features.includes('pattern_block_read')
    );
    const fw = Wire.decodeFirmwareVersion(ask(Wire.encodeGetFirmwareVersion()));
    check('firmware version', [fw.rows, fw.cols, fw.sha, fw.dio34], [2, 10, '51a0c0de', true]);
    const inv = Wire.decodePanelInventory(ask(Wire.encodeGetPanelInventory()));
    check('inventory: 19 of 20', Core.panelCount(inv), { present: 19, total: 20, missing: [8] });
    checkBool(
        'inventory: the boot scan is over',
        !(inv.flags & Wire.PANEL_INVENTORY_FLAGS.BOOT_SCAN_PENDING)
    );
    const h = Wire.decodeHealth(ask(Wire.encodeGetHealth()));
    checkBool(
        'health has the load',
        h && h.load && h.load.busyPermille > 0 && h.load.windowMs === 1000
    );

    // Mode and range.
    let mode = GW.decodeOperatingMode(ask(GW.encodeGetOperatingMode()));
    check(
        'Standard after boot',
        [mode.label, mode.refreshHz, mode.running, mode.rangeMax],
        ['Standard', 400, false, 6]
    );
    check('the simulated board is the 10-10 v2', [mode.boardId, mode.boardName], [2, '10-10 v2']);
    {
        const other = Sim.createController({ now: () => clock, patterns: pats, boardId: 3 });
        check(
            'a simulated board id can be set',
            GW.decodeOperatingMode(other.handle(GW.encodeGetOperatingMode())).boardName,
            '10-14'
        );
        // The low-level refresh rate (0x16): 0 and a rate that does not fit are refused.
        const rate = (hz) => Wire.decodeResponse(other.handle([3, 0x16, hz & 0xff, hz >> 8])).ok;
        const hzNow = () => GW.decodeOperatingMode(other.handle(GW.encodeGetOperatingMode()));
        check('refresh rate 0 is refused', [rate(0), hzNow().refreshHz], [false, 400]);
        check(
            'a rate that does not divide 8000 is refused',
            [rate(300), hzNow().refreshHz],
            [false, 400]
        );
        check(
            'a rate with less than one tick per panel pair is refused',
            [rate(1000), hzNow().refreshHz],
            [false, 400]
        );
        check(
            'a rate that fits is accepted and reads back as custom',
            [rate(200), hzNow().refreshHz, hzNow().custom],
            [true, 200, true]
        );
    }
    check(
        'the simulated record is version 2 and matches the table',
        [mode.version, GW.modeProblem(mode)],
        [2, '']
    );
    mode = GW.decodeOperatingMode(ask(GW.encodeSetOperatingMode(1)));
    check(
        '2P imaging selected: triggered, 400 per second, dark on error',
        [mode.label, mode.panelDisplayName, mode.refreshHz, mode.ticksPerFrame, mode.darkOnError],
        ['2P imaging', 'triggered', 400, 20, true]
    );
    check('… and it matches the table', GW.modeProblem(mode, 1), '');
    check(
        'the simulated controller refuses mode 2',
        [
            Wire.decodeResponse(ask(Uint8Array.from([2, 0x1d, 2]))).ok,
            GW.refusalText(ask(Uint8Array.from([2, 0x1d, 2])))
        ],
        [false, 'mode must be 0 or 1']
    );
    checkBool('all-on at range 2', ok(GW.encodeAllOnRange(2)));
    mode = GW.decodeOperatingMode(ask(GW.encodeGetOperatingMode()));
    check('all-on range read back, display running', [mode.allOnRange, mode.running], [2, true]);
    const refused = ask(GW.encodeSetOperatingMode(0));
    check(
        'a mode change while the display runs is refused with the reason',
        [Wire.decodeResponse(refused).ok, GW.refusalText(refused)],
        [false, 'stop the display first']
    );
    check(
        'all-on range 7 is refused',
        Wire.decodeResponse(ask(Uint8Array.from([2, 0xff, 7]))).ok,
        false
    );
    checkBool('all off', ok(Wire.encodeAllOff()));
    checkBool(
        'the mode can change after all off',
        GW.decodeOperatingMode(ask(GW.encodeSetOperatingMode(1))).label === '2P imaging'
    );
    check(
        'Standard is not dark on error',
        GW.decodeOperatingMode(ask(GW.encodeSetOperatingMode(0))).darkOnError,
        false
    );
    ask(GW.encodeSetOperatingMode(1));
    ask(Uint8Array.from([2, 0x1b, 3]));
    check(
        'a low-level display-mode change reads back as custom',
        GW.decodeOperatingMode(ask(GW.encodeGetOperatingMode())).custom,
        true
    );
    check(
        'selecting a mode again ends custom',
        GW.decodeOperatingMode(ask(GW.encodeSetOperatingMode(0))).custom,
        false
    );

    // Stream.
    const stream = (range) => {
        const buf = PatEncoder.encode({
            generation: 'G6',
            gs_val: 16,
            numFrames: 1,
            rowCount: 2,
            colCount: 10,
            pixelRows: 40,
            pixelCols: 200,
            frames: [Core.testFrame('checker', { rows: 2, cols: 10 })],
            stretchValues: [range]
        });
        const payload = new Uint8Array(buf).subarray(
            PatEncoder.G6_HEADER_SIZE,
            PatEncoder.G6_HEADER_SIZE + Wire.streamFrameBytes(20, 16)
        );
        return ask(Wire.encodeStreamFrame(payload, { panels: 20 }));
    };
    check('a streamed frame at range 6 is taken', Wire.decodeResponse(stream(6)).ok, true);
    check(
        'a streamed frame with an old duty byte is refused whole',
        Wire.decodeResponse(stream(128)).ok,
        false
    );

    // Outputs and Stop.
    checkBool('Analog Out 2500 mV', ok(Wire.encodeSetAoVoltage(2500)));
    check('Analog Out read back', Wire.decodeAoVoltage(ask(Wire.encodeGetAoVoltage())), 2500);
    checkBool('Digital IO 1 as output', ok(Wire.encodeSetDioRole(1, 'out_programmable')));
    checkBool('Digital IO 1 high', ok(Wire.encodeSetDigitalOut(1, 1)));
    check('role and level read back', Wire.decodeDioRole(ask(Wire.encodeGetDioRole()))[0], {
        port: 1,
        role: 'out_programmable',
        roleCode: 2,
        level: 1
    });
    check(
        'Digital IO 3 cannot be driven as an input',
        Wire.decodeResponse(ask(Wire.encodeSetDigitalOut(3, 1))).ok,
        false
    );
    checkBool('Digital IO 3/4 as outputs', ok(Wire.encodeSetDio34('outputs', 'off', 'off')));
    checkBool('Digital IO 4 high', ok(Wire.encodeSetDigitalOut(4, 1)));
    const d34 = Wire.decodeDio34(ask(Wire.encodeGetDio34()));
    check(
        'pair read back',
        [d34.present, d34.mode, d34.level3, d34.level4],
        [true, 'outputs', 0, 1]
    );
    const pwm = Wire.decodeDio34Pwm(ask(Wire.encodeSetDio34Pwm(3, 250, 2000)));
    check(
        'PWM read back',
        [pwm.present, pwm.outputs, pwm.duty3, pwm.periodUs, pwm.timeoutS],
        [true, true, 250, 2000, 10]
    );
    checkBool('Stop', ok(Wire.encodeStop()));
    const after = [
        Wire.decodeAoVoltage(ask(Wire.encodeGetAoVoltage())),
        Wire.decodeDioRole(ask(Wire.encodeGetDioRole()))[0].level,
        Wire.decodeDio34(ask(Wire.encodeGetDio34())).level4,
        Wire.decodeDio34Pwm(ask(Wire.encodeGetDio34Pwm())).duty3,
        GW.decodeOperatingMode(ask(GW.encodeGetOperatingMode())).running
    ];
    check('Stop turns every output off (contract section 3)', after, [0, 0, 0, 0, false]);
    check(
        'and leaves the roles',
        [
            Wire.decodeDioRole(ask(Wire.encodeGetDioRole()))[0].role,
            Wire.decodeDio34(ask(Wire.encodeGetDio34())).mode
        ],
        ['out_programmable', 'outputs']
    );
    ask(Wire.encodeSetAoVoltage(1000));
    ask(Wire.encodeAllOff());
    check('all off leaves the outputs', Wire.decodeAoVoltage(ask(Wire.encodeGetAoVoltage())), 1000);

    // The roles of Digital IO 1 and 2 after a start are the firmware's.
    {
        const fresh = Sim.createController({ patterns: pats });
        const r = Wire.decodeDioRole(fresh.handle(Wire.encodeGetDioRole()));
        check(
            'after a start Digital IO 1 is an output that drives low and 2 is the trigger input',
            [r[0].role, r[0].level, r[1].role],
            ['out_programmable', 0, 'in_trigger']
        );
        checkBool(
            'a level on Digital IO 1 is taken without a role request',
            Wire.decodeResponse(fresh.handle(Wire.encodeSetDigitalOut(1, 1))).ok
        );
        check(
            'a level on Digital IO 2, the trigger input, is refused',
            Wire.decodeResponse(fresh.handle(Wire.encodeSetDigitalOut(2, 1))).ok,
            false
        );
        const left = Sim.createController({ patterns: pats, dioRoles: [1, 1] });
        check(
            'a controller that a program left with Digital IO 1 as an input: roles as given, and its level is refused',
            [
                Wire.decodeDioRole(left.handle(Wire.encodeGetDioRole())).map((d) => d.role),
                Wire.decodeResponse(left.handle(Wire.encodeSetDigitalOut(1, 1))).ok
            ],
            [['in_trigger', 'in_trigger'], false]
        );
    }

    // Inputs.
    const ai = Wire.decodeAnalogIn(ask(Wire.encodeGetAnalogIn()));
    checkBool(
        'Analog In 1 follows Analog Out (simulated cable)',
        Math.abs(ai.ain1Mv - 1000) < 10 && ai.cal1
    );
    clock += 3000;
    const cur = Core.createSampleCursor();
    let d = GW.decodeAnalogSamples(ask(GW.encodeGetAnalogSamples(cur.first())));
    check('latest samples: 26', d.count, 26);
    cur.accept(d);
    clock += 20;
    d = GW.decodeAnalogSamples(ask(GW.encodeGetAnalogSamples(cur.first())));
    check('20 ms later: 20 new samples, none lost', [d.count, cur.accept(d).lost], [20, 0]);
    clock += 5000;
    d = GW.decodeAnalogSamples(ask(GW.encodeGetAnalogSamples(cur.first())));
    checkBool(
        'after 5 s without a read the store has wrapped: loss is counted',
        cur.accept(d).lost > 0
    );
    const pw = GW.decodePowerInput(ask(GW.encodeGetPowerInput()));
    checkBool('power input', pw.powerGood && pw.contract && pw.supplyMa > 0);
    const dark = pw.supplyMa;
    // The status record's current is a filtered reading: it needs about 2 s to follow.
    ask(GW.encodeAllOnRange(0));
    clock += 3000;
    const bright = GW.decodePowerInput(ask(GW.encodeGetPowerInput())).supplyMa;
    ask(GW.encodeAllOnRange(3));
    clock += 3000;
    const dim = GW.decodePowerInput(ask(GW.encodeGetPowerInput())).supplyMa;
    checkBool(
        'the supply current follows the light (all-on, then range 3)',
        bright > dim && dim > dark
    );
    clock += 1000;
    const met = GW.decodeMetronome(ask(GW.encodeGetMetronome()));
    checkBool('metronome counts frames while the display runs', met.sending && met.frames >= 400);
    check('clear the counters', GW.decodeMetronome(ask(GW.encodeClearMetronome())).frames, 0);
    ask(Wire.encodeStop());

    // Panels.
    check(
        'panel reads are refused while the display runs',
        (ask(GW.encodeAllOnRange(0)), Wire.decodeResponse(ask(GW.encodeGetPanelWindows(1))).status),
        10
    );
    ask(Wire.encodeStop());
    checkBool(
        'identity sweep starts',
        Wire.decodePanelInventory(ask(GW.encodeStartIdentitySweep())) !== null
    );
    check(
        'sweep running',
        GW.decodeIdentitySummary(ask(GW.encodeGetPanelIdentity())).running,
        true
    );
    clock += 400;
    const sum = GW.decodeIdentitySummary(ask(GW.encodeGetPanelIdentity()));
    check(
        'sweep done, 19 panels read',
        [sum.completed, sum.running, sum.panelsRead],
        [true, false, 19]
    );
    const recs = [];
    for (let p = 1; p <= 20; p++) {
        const id = GW.decodePanelIdentity(ask(GW.encodeGetPanelIdentity(p)));
        recs.push({
            panel: p,
            present: inv.entries[p - 1].status >= 2,
            fwCrc: inv.entries[p - 1].crc32,
            identity: id
        });
    }
    checkBool(
        'every present panel has a chip id',
        recs
            .filter((r) => r.present)
            .every((r) => r.identity.id && r.identity.id.chipId.length === 16)
    );
    check('the absent panel has none', recs[7].identity.id, null);
    const cmp = Core.comparePanels(recs);
    check(
        'the simulated arena is mixed, like the bench arena',
        [cmp.allSame, cmp.lines.find((l) => l.key === 'standard').groups.length],
        [false, 2]
    );
    const tail = Wire.decodePanelTailTable(ask(Wire.encodeGetPanelTail()));
    checkBool('panel temperatures', tail.rows[0].tempC > 20 && tail.rows[7].tempC === null);
    checkBool(
        'reply summary',
        Wire.decodePanelReplySummary(ask(Wire.encodeGetPanelReplyStats())).badPerPanel.length === 20
    );

    // Window-table test: read, apply for the session, read back, revert.
    const before = [];
    for (const p of [1, 2, 3]) {
        const w = GW.decodePanelWindows(ask(GW.encodeGetPanelWindows(p)));
        before.push({ panel: p, mode: w.activeMode, windows: w.activeWindows });
    }
    const set = GW.decodeSetPanelWindows(
        ask(GW.encodeApplyPanelWindows(1, 3, 1, [1000, 2000, 3000, 4000]))
    );
    check('apply: three panels as requested', [set.allOk, set.okCount], [true, 3]);
    const w2 = GW.decodePanelWindows(ask(GW.encodeGetPanelWindows(2)));
    check(
        'read back equals the entry, nothing stored',
        [w2.activeWindows, w2.storedWindows],
        [[1000, 2000, 3000, 4000], null]
    );
    ctl.state.inject.windowRead = [2];
    check(
        'a panel can be made to give no reply to the table read',
        [
            Wire.decodeResponse(ask(GW.encodeGetPanelWindows(2))).ok,
            !!GW.decodePanelWindows(ask(GW.encodeGetPanelWindows(3)))
        ],
        [false, true]
    );
    ctl.state.inject.windowRead = [];
    ctl.state.inject.windowSilent = [2];
    check(
        'a panel can be made to give no answer at all to the table read',
        [
            ctl.handle(GW.encodeGetPanelWindows(2)).length,
            ctl.handle(GW.encodeGetPanelWindows(3)).length > 0
        ],
        [0, true]
    );
    ctl.state.inject.windowSilent = [];
    {
        const scan = GW.decodePanelWindows(ask(GW.encodeGetPanelWindows(3)));
        check('a table that was read can be set again', GW.revertibleTable(scan), {
            mode: scan.activeMode,
            windows: scan.activeWindows
        });
        const not = (change) => GW.revertibleTable(Object.assign({}, scan, change));
        check(
            'not kept for Revert: no table, a panel status other than 0, a table the scan does not run yet, a mode or on-times a request cannot carry',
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
        ctl.state.inject.windowLate = { panel: 3, ms: 2300 };
        check(
            'a table reply can be marked to come late (the browser transport delays it)',
            [
                ctl.handle(GW.encodeGetPanelWindows(3)).lateMs,
                ctl.handle(GW.encodeGetPanelWindows(2)).lateMs
            ],
            [2300, undefined]
        );
        ctl.state.inject.windowLate = null;
        ctl.state.inject.windowSet = { 2: 1 };
        const forced = GW.decodeSetPanelWindows(
            ctl.handle(GW.encodeApplyPanelWindows(1, 3, 1, [1100, 2100, 3100, 4100]))
        );
        check(
            'a table request can be made to fail for one panel: its result is reported, it keeps its table, the others take the new one',
            [
                forced.okCount,
                forced.panels.map((x) => x.code),
                GW.decodePanelWindows(ctl.handle(GW.encodeGetPanelWindows(2))).activeWindows.join(),
                GW.decodePanelWindows(ctl.handle(GW.encodeGetPanelWindows(3))).activeWindows.join()
            ],
            [2, [0, 1, 0], '1000,2000,3000,4000', '1100,2100,3100,4100']
        );
        ctl.state.inject.windowSet = {};
        ctl.state.inject.windowSetSilent = true;
        check(
            'a table request can be made to get no answer, and the panels have the table all the same',
            [
                ctl.handle(GW.encodeApplyPanelWindows(1, 3, 1, [1200, 2200, 3200, 4200])).length,
                GW.decodePanelWindows(ctl.handle(GW.encodeGetPanelWindows(2))).activeWindows.join()
            ],
            [0, '1200,2200,3200,4200']
        );
        ctl.state.inject.windowSetSilent = false;
        ctl.handle(GW.encodeApplyPanelWindows(1, 3, 1, [1000, 2000, 3000, 4000]));
    }
    for (const r of Core.revertPlan(before))
        ask(GW.encodeApplyPanelWindows(r.first, r.last, r.mode, r.windows));
    check(
        'revert puts the table back',
        GW.decodePanelWindows(ask(GW.encodeGetPanelWindows(2))).activeWindows,
        before[1].windows
    );
    check(
        'a store is not simulated and the page never sends one',
        Wire.decodeResponse(ask(Uint8Array.from([0x0d, 0xdd, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0])))
            .ok,
        false
    );

    // Patterns.
    check('file count', Wire.decodeFileCount(ask(Wire.encodeGetFileCount())), 4);
    check(
        'file name',
        Wire.decodePatternFilename(ask(Wire.encodeGetPatternFilename(2))),
        '002_bar_4px.pat'
    );
    const pi = ask(Wire.encodeGetPatternInfo(3));
    check(
        'pattern info: frames and the old-file mark',
        [Wire.decodePatternInfo(pi).frameCount, GW.decodePatternInfoFlags(pi).oldFile],
        [4, true]
    );
    check(
        'a new file is not marked',
        GW.decodePatternInfoFlags(ask(Wire.encodeGetPatternInfo(1))).oldFile,
        false
    );
    const blk = Wire.decodePatternBlock(ask(Wire.encodeGetPatternBlock(1, 0, 184)));
    check(
        'block read: first block of file 1',
        [blk.ok, blk.fileSize, blk.offset, blk.index, blk.data.length],
        [true, pats[0].bytes.length, 0, 1, 184]
    );
    checkBool(
        'play file 1 at range 0',
        ok(
            Wire.encodeTrialParams({
                mode: 2,
                patternId: 1,
                frameRate: 20,
                duty: GW.trialRangeParam(0)
            })
        )
    );
    check(
        'the old file is refused without a range',
        Wire.decodeResponse(ask(Wire.encodeTrialParams({ mode: 2, patternId: 3, frameRate: 20 })))
            .ok,
        false
    );
    checkBool(
        'and plays with one',
        ok(Wire.encodeTrialParams({ mode: 3, patternId: 3, duty: GW.trialRangeParam(2) }))
    );
    checkBool('step to frame 2', ok(Wire.encodeSetFramePosition(2)));
    check('frame position', Wire.decodeFramePosition(ask(Wire.encodeGetFramePosition())), {
        index: 2,
        frameCount: 4
    });
    // The range a trial names belongs to the trial (firmware tests/test_trial_range.py).
    checkBool('all on replaces the trial', ok(GW.encodeAllOnRange(3)));
    const late = Wire.decodeResponse(ask(Wire.encodeSetFramePosition(1)));
    check(
        'after it a frame of the old file is refused: its stored byte is a duty',
        [late.ok, /no pattern/i.test(late.text || '')],
        [false, false]
    );
    checkBool(
        'the pattern is still open and plays when a trial names a range again',
        ok(Wire.encodeTrialParams({ mode: 3, patternId: 3, duty: GW.trialRangeParam(2) })) &&
            ok(Wire.encodeSetFramePosition(1))
    );
    checkBool(
        'a file that stores a range, at range 5 for the trial',
        ok(Wire.encodeTrialParams({ mode: 3, patternId: 1, duty: GW.trialRangeParam(5) }))
    );
    check(
        'the display runs at the range of the trial',
        [ctl.state.displayActive, ctl.state.range],
        [true, 5]
    );
    // The firmware reads no pattern file while a display runs (tests/test_pattern_block.py:
    // test_block_refused_while_display_active). The page's preview depends on it.
    const held = Wire.decodePatternBlock(ask(Wire.encodeGetPatternBlock(1, 0, 184)));
    check(
        'a block read while a display runs is refused with status 10 and the words of the firmware',
        [held.ok, held.status, held.message, ctl.state.blockRefused],
        [false, 10, 'Stop display first', 1]
    );
    checkBool('All off ends the trial', ok(Wire.encodeAllOff()));
    check(
        'and answered again after All off',
        Wire.decodePatternBlock(ask(Wire.encodeGetPatternBlock(1, 0, 184))).ok,
        true
    );
    checkBool('a frame position after it is accepted', ok(Wire.encodeSetFramePosition(1)));
    check(
        'and shows the frame at the range stored in the file, not at the range of the trial',
        [ctl.state.displayActive, ctl.state.range],
        [true, pats[0].storedByte || 0]
    );
    checkBool('Stop', ok(Wire.encodeStop()));
    // A streamed frame replaces the trial too.
    checkBool(
        'a trial at range 5 again',
        ok(Wire.encodeTrialParams({ mode: 3, patternId: 1, duty: GW.trialRangeParam(5) }))
    );
    {
        const blank = new Uint8Array(Wire.streamFrameBytes(ctl.panels.length, 16));
        for (let k = 0; k < ctl.panels.length; k++) blank[4 + (k + 1) * 203 - 1] = 4;
        checkBool(
            'a streamed frame at range 4',
            ok(Wire.encodeStreamFrame(blank, { panels: ctl.panels.length }))
        );
    }
    checkBool('a frame position after the streamed frame', ok(Wire.encodeSetFramePosition(1)));
    check(
        'shows the frame at the range stored in the file: the streamed frame ended the trial',
        ctl.state.range,
        pats[0].storedByte || 0
    );
    checkBool('Stop again', ok(Wire.encodeStop()));
    check(
        'a command the model does not know is an error, as on the firmware',
        Wire.decodeResponse(ask(Uint8Array.from([1, 0x77]))).ok,
        false
    );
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
    check(
        'the gate follows the version record',
        [
            Core.gates(null, { rowsSetting: true }).rows,
            Core.gates(null, { rowsSetting: false }).rows,
            Core.gates(null, null).rows
        ],
        [true, false, false]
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
        'the warning names both sizes, the rows that reach the arena and the timing',
        /4 x 10 panels/.test(larger.text) &&
            /drives 2 x 10/.test(larger.text) &&
            /rows 1 to 2 of 4/.test(larger.text) &&
            /browser/.test(larger.text)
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
        Wire.encodeStreamFrame(got, { panels: 20 }).length === 3 + got.length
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

    // Firmware with feature bit 17: the controller leaves out the rows itself.
    const byCtl = Core.patternFit({ rows: 4, cols: 10 }, g2, true);
    check(
        'with feature bit 17 the controller plays a larger pattern',
        [byCtl.fit, byCtl.by],
        ['larger', 'controller']
    );
    checkBool(
        'its warning names the rows and not the browser',
        /rows 1 to 2 of 4/.test(byCtl.text) &&
            /controller leaves out/.test(byCtl.text) &&
            !/browser/.test(byCtl.text)
    );
    check('without the bit the page sends the rows', larger.by, 'browser');
    check(
        'the gate is feature bit 17',
        [
            Core.gates({ featureBits: 1 << 17 }, null).largerPattern,
            Core.gates({ featureBits: 0xffff }, null).largerPattern
        ],
        [true, false]
    );

    // A pattern file is read in blocks, and only when the controller says it has them.
    check(
        'the gate of a pattern preview is feature bit 13 (block read)',
        [
            Core.gates({ featureBits: 1 << 13 }, null).blockRead,
            Core.gates({ featureBits: (0xffffffff & ~(1 << 13)) >>> 0 }, null).blockRead,
            Core.gates(null, null).blockRead
        ],
        [true, false, false]
    );
    {
        const page = fs.readFileSync(path.join(__dirname, '..', 'g6_studio.html'), 'utf8');
        const gate = page.indexOf('if (!st.g.blockRead)');
        const read = page.indexOf('GW.readFileBlocks(');
        checkBool(
            'the page asks that gate before it reads a pattern file, and reads one in one place only',
            gate > 0 &&
                read > gate &&
                page.indexOf('GW.readFileBlocks(', read + 1) < 0 &&
                !/readPatternFile|sendBulkRead|encodeGetPatternBlock/.test(page)
        );
        // The simulated controller reads a block with the 16-bit length of the wire: 1024
        // bytes in one reply, more than the reply form holds, through the frame file.
        const FrameFile = require('../js/g6-studio-frame.js');
        const pats = Sim.defaultPatterns(PatEncoder, 2, 10);
        const sim = Sim.createController({ patterns: pats });
        const stream = Sim.byteStream(sim);
        const size = pats[0].bytes.length;
        const ask = (len, no) => {
            const outs = stream.feed(
                FrameFile.buildFrame(no, 0x8c, [1, 0, 0, 0, 0, 0, len & 0xff, len >>> 8])
            );
            const ev = FrameFile.reader(FrameFile.MAX_N_REPLY).feed(outs[0].bytes);
            return ev.length === 1 && ev[0].frame ? ev[0].frame : null;
        };
        const want = Math.min(1024, size);
        const blk = ask(1024, 40);
        check(
            'a block read of 1024 bytes over the wire gives that many bytes of the file',
            [
                size > 300,
                blk && blk.reqNo,
                blk && blk.opcode,
                blk && blk.body[0],
                blk && blk.body.length,
                blk &&
                    Buffer.from(blk.body.subarray(13)).equals(
                        Buffer.from(pats[0].bytes.subarray(0, want))
                    )
            ],
            [true, 40, 0x8c, 0, 13 + want, true]
        );
        const most = ask(0xffff, 41);
        check(
            'a length above 4096 gives 4096 bytes at most',
            most && most.body.length,
            13 + Math.min(4096, size)
        );
        const small = ask(GW.BLOCK_BYTES, 42);
        check(
            'and 480 bytes, as the page asks, give 480',
            [GW.BLOCK_BYTES, small && small.body.length],
            [480, 13 + 480]
        );
        // The longest frame such a reply can be: every byte behind the marker escaped.
        const worst = FrameFile.buildFrame(
            0xf5,
            0xf5,
            new Array(1 + 12 + GW.BLOCK_BYTES).fill(0xf5)
        );
        checkBool(
            'the reply to a block of that size is under 1 KB on the wire, whatever its bytes',
            worst.length < 1024 &&
                FrameFile.buildFrame(1, 0x8c, new Array(1 + 12 + GW.BLOCK_BYTES + 16).fill(0xf5))
                    .length > 1024,
            worst.length
        );
        // What the firmware refuses, the simulated controller refuses too.
        const frameOf = (outs) => {
            const ev = FrameFile.reader(FrameFile.MAX_N_REPLY).feed(outs[0].bytes);
            return ev.length === 1 && ev[0].frame ? ev[0].frame : null;
        };
        const le32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
        const text = (f) => f && Buffer.from(f.body.subarray(1)).toString();
        const short = frameOf(stream.feed(FrameFile.buildFrame(43, 0x8c, [1, 0, 0, 0, 0, 0, 184])));
        check(
            'a block read with a 1-byte length on the wire is refused (status 1)',
            [short && short.body[0], /length u16/.test(text(short))],
            [1, true]
        );
        const at = (off, no) =>
            frameOf(stream.feed(FrameFile.buildFrame(no, 0x8c, [1, 0, ...le32(off), 184, 0])));
        const end = at(size, 44);
        check(
            'an offset that is the size gives no bytes and status 0',
            end && [end.body[0], end.body.length],
            [0, 13]
        );
        const past = at(size + 1, 45);
        check(
            'an offset past the end of the file is refused (status 1)',
            [past && past.body[0], /past the end/.test(text(past))],
            [1, true]
        );

        // G6 Studio's own block reader against the simulated controller, through the
        // frame file both ways, with structured replies (no one-byte length anywhere).
        check(
            'the block read request: index, offset and a 16-bit length',
            Array.from(GW.encodeBlockRead(3, 0x01020304, 480)),
            [9, 0x8c, 3, 0, 4, 3, 2, 1, 0xe0, 0x01]
        );
        check(
            'on the wire it is the 8 argument bytes as they are',
            Array.from(FrameFile.commandToWire(GW.encodeBlockRead(3, 0x01020304, 480), 7)),
            Array.from(FrameFile.buildFrame(7, 0x8c, [3, 0, 4, 3, 2, 1, 0xe0, 0x01]))
        );
        for (const [bad, why] of [
            [() => GW.encodeBlockRead(0, 0, 480), /index/],
            [() => GW.encodeBlockRead(1, -1, 480), /offset/],
            [() => GW.encodeBlockRead(1, 0, 4097), /length/],
            [() => GW.encodeBlockRead(1.5, 0, 480), /index/]
        ]) {
            let said = '';
            try {
                bad();
            } catch (e) {
                said = e.message;
            }
            checkBool('a block read request out of range is refused: ' + why, why.test(said), said);
        }
    }

    // The simulated controller: a build of 4 rows that drives 2, without feature bit 17.
    const pats = Sim.defaultPatterns(PatEncoder, 2, 10);
    const old = Sim.createController({
        patterns: pats,
        buildRows: 4,
        features: (Sim.DEFAULT_FEATURES & ~(1 << 17)) >>> 0
    });
    const rowsRec = Wire.decodeActiveRows(old.handle(Wire.encodeGetActiveRows()));
    check(
        'simulator: active rows reply',
        [rowsRec.rows, rowsRec.buildRows, rowsRec.cols, rowsRec.stored],
        [2, 4, 10, true]
    );
    const tallInfo = Wire.decodePatternInfo(old.handle(Wire.encodeGetPatternInfo(4)));
    check(
        'simulator: the fourth file has 4 rows',
        [tallInfo.rows, tallInfo.cols, tallInfo.frameCount],
        [4, 10, 8]
    );
    const playTall = Wire.encodeTrialParams({ mode: 2, patternId: 4, frameRate: 10, duty: 1 });
    const refused = Wire.decodeResponse(old.handle(playTall));
    check(
        'simulator without bit 17: the controller refuses to play it',
        [refused.ok, GW.refusalText(refused)],
        [false, 'TRIAL_PARAMS: load failed']
    );
    const sLay = Core.patternLayout(pats[3].bytes, tallInfo);
    const sent = Core.streamPayload(pats[3].bytes, sLay, 1, 20, 2);
    checkBool(
        'simulator: its first two rows are accepted as a streamed frame',
        Wire.decodeResponse(old.handle(Wire.encodeStreamFrame(sent, { panels: 20 }))).ok
    );
    check(
        'simulator: the display runs at the range sent',
        [old.state.displayActive, old.state.streamed],
        [true, 1]
    );
    checkBool(
        'simulator: all 4 rows as one streamed frame are refused',
        !Wire.decodeResponse(
            old.handle(
                Wire.encodeStreamFrame(Core.streamPayload(pats[3].bytes, sLay, 1, 40, 2), {
                    panels: 40
                })
            )
        ).ok
    );

    // With feature bit 17 (the default of the simulator, as the contract's other bits).
    const ctl = Sim.createController({ patterns: pats, buildRows: 4 });
    checkBool(
        'simulator: feature bit 17 is in the list',
        GW.hasFeature(Wire.decodeControllerInfo(ctl.handle(Wire.encodeGetControllerInfo())), 17)
    );
    check(
        'simulator with bit 17: the controller plays the larger pattern and skips 2 rows',
        [Wire.decodeResponse(ctl.handle(playTall)).ok, ctl.state.pattern, ctl.state.rowsSkipped],
        [true, 4, 2]
    );
    // A build that drives 4 rows: a 2-row pattern has fewer rows and stays refused.
    const four = Sim.createController({ patterns: pats, rows: 4 });
    const small = Wire.decodeResponse(
        four.handle(Wire.encodeTrialParams({ mode: 2, patternId: 1, frameRate: 10, duty: 1 }))
    );
    checkBool(
        'simulator with bit 17: fewer rows stay refused, and the text names both sizes',
        !small.ok &&
            /^TRIAL_PARAMS: load failed: the pattern is 2 x 10 panels, the controller drives 4 x 10/.test(
                GW.refusalText(small)
            )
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
    checkBool(
        'the calibration record is read only with the ai_cal capability',
        Core.gates({ capabilities: ['ai_cal'] }, null).aiCal &&
            !Core.gates({ capabilities: ['health'] }, null).aiCal
    );
    for (const flags of [0, 0x40]) {
        const ctl = Sim.createController({ calFlags: flags });
        const info = Wire.decodeControllerInfo(ctl.handle(Wire.encodeGetControllerInfo()));
        const cal = Wire.decodeAnalogCal(ctl.handle(Wire.encodeGetAnalogCal()));
        checkBool(
            'simulated record, flags ' + flags + ': version 2, both inputs calibrated',
            Core.gates(info, null).aiCal && cal && cal.channels[0].valid && cal.channels[1].valid
        );
        check('… and the mark is ' + (flags ? 'set' : 'clear'), GW.ai2CalRepeat(cal), !!flags);
        check('… with no unknown command', ctl.state.unknown, 0);
    }

    {
        const none = Sim.createController({ cal: 'none' });
        const info = Wire.decodeControllerInfo(none.handle(Wire.encodeGetControllerInfo()));
        check(
            'firmware without the calibration commands: no gate',
            Core.gates(info, null).aiCal,
            false
        );
        none.handle(Wire.encodeGetAnalogCal());
        check('… and 0xA7 is an unknown command there', none.state.unknown, 1);
        const refused = Sim.createController({ cal: 'refused' });
        const resp = refused.handle(Wire.encodeGetAnalogCal());
        check('a refused record does not decode', Wire.decodeAnalogCal(resp), null);
        check('… and the controller says why', GW.refusalText(resp), 'no calibration record');
        const v3 = Sim.createController({ cal: 'v3', calFlags: 0x40 });
        check(
            'a record of a later version is not read as version 2',
            Wire.decodeAnalogCal(v3.handle(Wire.encodeGetAnalogCal())),
            null
        );
    }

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

    // The simulated supply depends on the frame phase while a display is on.
    let clock = 5000000;
    const ctl = Sim.createController({ now: () => clock });
    clock += 3000;
    ctl.handle(GW.encodeAllOnRange(0));
    clock += 200;
    const level = ctl.supplyLevelMa();
    const cur = Core.createSampleCursor();
    const mean = Core.createSupplyMean();
    const singles = [];
    const means = [];
    for (let k = 0; k < 10; k++) {
        clock += 20;
        const d = GW.decodeAnalogSamples(ctl.handle(GW.encodeGetAnalogSamples(cur.first())));
        cur.accept(d);
        for (const s of d.samples) {
            singles.push(s.supplyMa);
            const v = mean.add(s);
            if (mean.size >= Core.SUPPLY_MEAN_MS) means.push(v);
        }
    }
    const spread = (a) => Math.max(...a) - Math.min(...a);
    checkBool(
        'single 1 ms values differ by more than 1 A with all LEDs on',
        spread(singles) > 1000
    );
    checkBool(
        'the mean over ' + Core.SUPPLY_MEAN_MS + ' ms stays within 10 mA of the level',
        means.length > 50 && means.every((v) => Math.abs(v - level) < 10)
    );
    const pw = GW.decodePowerInput(ctl.handle(GW.encodeGetPowerInput()));
    checkBool(
        'the status chip takes the mean, not the one value of the status record',
        Core.powerText(pw, level).startsWith((level / 1000).toFixed(2) + ' A') &&
            Core.powerText(pw).startsWith((pw.supplyMa / 1000).toFixed(2) + ' A')
    );
    checkBool('the note names the mean', /mean over \d+ ms/.test(Core.supplyValueNote(true)));
    checkBool(
        'and without samples it names the filtered reading of the status record',
        /filtered reading \(one reading every 100 ms\)/.test(Core.supplyValueNote(false))
    );
    {
        // The status record's current is a filtered reading: it moves less than one sample.
        const statusValues = [];
        for (let k = 0; k < 30; k++) {
            clock += 100;
            statusValues.push(GW.decodePowerInput(ctl.handle(GW.encodeGetPowerInput())).supplyMa);
        }
        checkBool(
            'the simulated status current moves less than the single samples',
            spread(statusValues) < spread(singles) / 2
        );
    }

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
        rangeFirmware: true,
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
            rangeFirmware: true,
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
            rangeFirmware: true,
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

    // The all-on range after a start is the controller's (2 from firmware of 2026-12-30, 0
    // before): the page takes its Range control from the mode record and has no value of its own.
    for (const [boot, opts] of [
        [2, {}],
        [0, { allOnRange: 0 }]
    ]) {
        const c = Sim.createController(opts);
        const rec = GW.decodeOperatingMode(c.handle(GW.encodeGetOperatingMode()));
        check(
            'simulated controller: all-on range ' + boot + ' after a start',
            rec.allOnRange,
            boot
        );
        c.handle(Wire.encodeAllOn());
        check(
            '… and [01 FF] shows all-on at that range',
            [c.state.displayActive, c.state.range],
            [true, boot]
        );
    }
    checkBool(
        'the page takes its range from the mode record at Connect',
        /if \(st\.mode\) st\.range = st\.mode\.allOnRange <= GW\.RANGE_MAX \? st\.mode\.allOnRange : 0;/.test(
            fs.readFileSync(path.join(__dirname, '..', 'g6_studio.html'), 'utf8')
        )
    );
    checkBool(
        'with the range the page always names it for all-on ([02 FF range])',
        /if \(st\.g\.range\) await command\('All on at range ' \+ st\.range, GW\.encodeAllOnRange\(st\.range\)\);/.test(
            fs.readFileSync(path.join(__dirname, '..', 'g6_studio.html'), 'utf8')
        )
    );

    // A pattern read that the controller refuses because a display runs: the page tells it
    // from both read paths (block read: the firmware's words; stream read: "status=10").
    {
        const src = fs.readFileSync(path.join(__dirname, '..', 'g6_studio.html'), 'utf8');
        const m = /const dark = \/(.+?)\/i\.test\(errText\(e\)\);/.exec(src);
        const dark = m ? new RegExp(m[1], 'i') : /$^/;
        check(
            'the page tells a pattern read refused for a running display, from the block read and from the stream read',
            [
                'pattern read failed at byte 0: Stop display first',
                'get-pattern-file error: status=10',
                'pattern read failed at byte 0: status 10',
                'get-pattern-file error: status=1',
                'pattern read failed at byte 0: No such file'
            ].map((x) => dark.test(x)),
            [true, true, true, false, false]
        );
        checkBool(
            'and asks the controller for no pattern file while it knows that a display is on, or was on at the selection',
            /if \(onAtStart \|\| displayOn\(\)\) \{ st\.patNoPreview = true; \$\('patInfo'\)\.textContent = head \+ NEEDS_DARK; return; \}\s+try \{/.test(
                src
            )
        );
        checkBool(
            'a held frame that came from the browser is never stepped with a frame position',
            /if \(st\.heldFrom !== 'card'\) \{[^}]*if \(!stream\.held\) throw new Error\(/.test(src)
        );
    }

    // The lead of the frame-number output (a firmware constant that has changed twice) stays
    // out of the page and its tests.
    const files = [
        'g6_studio.html',
        'js/g6-studio-core.js',
        'js/g6-studio-wire.js',
        'js/g6-studio-sim.js',
        'js/g6-studio-frame.js',
        'js/g6-studio-link.js'
    ];
    const lead = files.filter((f) =>
        /1\.2 ?ms|1200 ?(us|µs)|0\.45 ?ms|0\.5 ?ms|[45]\d0 ?(us|µs)|playback_lead|\blead\b/i.test(
            fs.readFileSync(path.join(__dirname, '..', f), 'utf8')
        )
    );
    check('the lead of the frame-number output is not built into the page', lead, []);
    const html = fs.readFileSync(path.join(__dirname, '..', 'g6_studio.html'), 'utf8');
    checkBool(
        'the page reads the calibration record behind its gate',
        /if \(live\(gen\) && st\.g && st\.g\.aiCal\) \{[^}]*?await ask\(Wire\.encodeGetAnalogCal\(\)\)/.test(
            html
        ) && (html.match(/encodeGetAnalogCal\(\)/g) || []).length === 1
    );
    checkBool(
        'the page shows the mean of the supply samples',
        /supMean\.add\(s, t\)/.test(html) && !/traces\.sup\.push\(s\.supplyMa\)/.test(html)
    );
    check(
        'the page has one place that asks for the controller info (the browser check counts the sends)',
        (html.match(/encodeGetControllerInfo\(\)/g) || []).length,
        1
    );
    checkBool(
        'the value and the status line take the supply current from one place',
        (html.match(/supplyNow\(\)/g) || []).length === 3 && !/supMean\.value\(\)/.test(html)
    );
    check(
        'the page and its five modules are loaded as one set (one cache token)',
        Array.from(
            new Set(
                (
                    html.match(
                        /js\/g6-studio-(?:frame|link|wire|core|sim)\.js\?v=[0-9A-Za-z._-]+/g
                    ) || []
                ).map((m) => m.split('?v=')[1])
            )
        ).length,
        1
    );
    check(
        'all five have a token',
        (html.match(/js\/g6-studio-(?:frame|link|wire|core|sim)\.js\?v=[0-9A-Za-z._-]+/g) || [])
            .length,
        5
    );
    checkBool(
        'Run asks again whether the display was stopped right before the run starts',
        /stillWanted\(\);\s+summary = await session\.runSequence\(/.test(html)
    );
    checkBool(
        'the page sends no timed trial of its own',
        !/encodeTrialParams\(\{[^}]*duration/.test(html)
    );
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
    const g = Core.gates(info(0x000fffff), null);
    check(
        'gates name the LED scan and the raw panel message',
        [g.ledScan, g.panelRaw],
        [true, true]
    );
    const g14 = Core.gates(info(0x000affff), null);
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

    // The simulated controller is the bench build: bits 18 and 19 set, their commands unknown.
    const c = Sim.createController({});
    const ci = Wire.decodeControllerInfo(c.handle(Wire.encodeGetControllerInfo()));
    check(
        'simulated controller: bits 18 and 19 are set',
        [GW.hasFeature(ci, 18), GW.hasFeature(ci, 19)],
        [true, true]
    );
    check('… and it is named arena-10-10-v2', GW.buildName(2, ci), 'arena-10-10-v2');
    c.handle(Uint8Array.from([0x01, 0xda]));
    check('… an LED scan request is counted as a command it does not know', c.state.unknown, 1);

    // 2P imaging lights the panels only on a trigger: all on stays dark in the model.
    const dark = Sim.createController({});
    dark.handle(GW.encodeAllOnRange(3));
    const lit = dark.supplyLevelMa();
    dark.handle(Wire.encodeAllOff());
    dark.handle(GW.encodeSetOperatingMode(1));
    dark.handle(GW.encodeAllOnRange(3));
    check(
        'simulated controller: all on in 2P imaging adds no light',
        [lit, dark.supplyLevelMa()],
        [180 + 60 + 4200 / 8, 180 + 60]
    );

    // A streamed frame's light is its levels, not the count of bytes that are not 0.
    const geom = { rows: 2, cols: 10 };
    const light = (key) => {
        const s = Sim.createController({});
        const grid = Core.testFrame(key, geom);
        const layout = { rows: 2, cols: 10, gs: 16 };
        const packed = PatEncoder.encode({
            generation: 'G6',
            gs_val: 16,
            numFrames: 1,
            rowCount: 2,
            colCount: 10,
            pixelRows: 40,
            pixelCols: 200,
            frames: [grid],
            stretchValues: [0]
        });
        const info = { rows: 2, cols: 10, gs: 16, frameCount: 1 };
        const lay = Core.patternLayout(new Uint8Array(packed), info);
        const payload = Core.streamPayload(new Uint8Array(packed), lay, 0, 20, 3);
        s.handle(Wire.encodeStreamFrame(payload, { panels: 20 }));
        void layout;
        return (s.supplyLevelMa() - 240) / (4200 / 8);
    };
    let share = 0;
    for (const v of Core.testFrame('checker', geom)) share += v;
    share /= 15 * 40 * 200;
    checkBool(
        'simulated controller: a streamed frame adds light by its levels',
        Math.abs(light('checker') - share) < 0.01 && light('numbers') < light('checker') - 0.15
    );

    // Analog Out on a tee to both inputs, uncalibrated, as on the bench.
    let t = 0;
    const tee = Sim.createController({ tee: true, now: () => t });
    tee.handle(Wire.encodeSetAoVoltage(2000));
    t = 100;
    const smp = GW.decodeAnalogSamples(tee.handle(GW.encodeGetAnalogSamples(0xffffffff, 20)));
    const mean = (k) => smp.samples.reduce((a, x) => a + x[k], 0) / smp.samples.length;
    checkBool(
        'simulated controller: with the tee both inputs follow Analog Out',
        Math.abs(mean('ai1Mv') - (150 + 1.046 * 2000)) < 5 &&
            Math.abs(mean('ai2Mv') - mean('ai1Mv') - 5) < 5
    );

    // The bench cables: Digital IO 1 to 3 and 2 to 4.
    const loop = Sim.createController({ rows: 2, cols: 10, dioLoop: true });
    const d34 = () => Wire.decodeDio34(loop.handle(Wire.encodeGetDio34()));
    loop.handle(Wire.encodeSetDioRole(1, 'out_programmable'));
    loop.handle(Wire.encodeSetDigitalOut(1, 1));
    const up = d34();
    loop.handle(Wire.encodeSetDigitalOut(1, 0));
    check(
        'simulated controller: with the cables Digital IO 3 reads what Digital IO 1 drives',
        [up.mode, up.level3, d34().level3],
        ['inputs', 1, 0]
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
    // As the firmware counts (src/PanelReply.cpp): replies of a position known as empty go
    // to `absent`, not to `none` and not to the per-panel counts.
    let tt = 0;
    const half = Sim.createController({ rows: 4, cols: 10, absent: [21, 22], now: () => tt });
    half.handle(GW.encodeAllOnRange(3));
    tt = 1000;
    const sum = Wire.decodePanelReplySummary(half.handle(Wire.encodeGetPanelReplyStats()));
    checkBool(
        'simulated controller: empty positions are counted as absent, not as bad replies',
        sum.checked > 0 &&
            sum.absent === sum.checked / 20 &&
            sum.match === sum.checked - sum.absent &&
            sum.none === 0 &&
            sum.badPerPanel[20] === 0 &&
            sum.badPerPanel[21] === 0 &&
            sum.badPerPanel[0] === 0
    );

    const html = fs.readFileSync(path.join(__dirname, '..', 'g6_studio.html'), 'utf8');
    checkBool(
        'the page logs the build at Connect',
        /Core\.buildText\(st\.mode\.boardId, st\.info\)/.test(html)
    );
    checkBool(
        'the page shows the reply line after Read panels',
        /Core\.replyLine\(recs, st\.replySum\)/.test(html)
    );
    // The parts occur in the text in this order, each after the one before it.
    const inOrder = (text, parts) => {
        let from = 0;
        for (const part of parts) {
            const i = text.indexOf(part, from);
            if (i < 0) return false;
            from = i + part.length;
        }
        return true;
    };
    // The hardware pass is in four files; the checks read them as one text, in this order.
    const hwFile = (f) =>
        fs.readFileSync(path.join(__dirname, '..', 'scripts', 'studio-smoke', f), 'utf8');
    const hwEnd = hwFile('g6_studio_hw_end.py');
    const hw = [
        hwFile('g6_studio_hw_guard.py'),
        hwFile('g6_studio_hw_bridge.py'),
        hwEnd,
        hwFile('g6_studio_hw.py')
    ].join('\n');
    checkBool(
        'the hardware pass shows nothing brighter than range 2',
        /RANGE_MIN = 2\b/.test(hw) && /if not RANGE_MIN <= args\.range <= 6:/.test(hw)
    );
    // What the pass may send is tested by execution in tests/test-g6-studio-hw-bridge.py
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
            /window\.localStorage\.setItem\('arena\.blockReads', 'on'\)/.test(hw) &&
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
                "GW.revertibleTable(await readPanelTable(p, 'Window-table test', gen))",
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
                'const bytes = GW.encodeGetPanelWindows(p);',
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
                'res = GW.decodeSetPanelWindows(',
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
                (html.match(/GW\.encodeGetPanelWindows\(/g) || []).length === 1 &&
                (html.match(/GW\.encodeApplyPanelWindows\(/g) || []).length === 1 &&
                !/encodeGetPanelWindows/.test(hw) &&
                /await window\.G6Studio\.readPanelTable\(/.test(hw) &&
                /window\.G6Studio\.readPanelTable = \(panel\) =>\s+busy\('Table read', \(\) => readPanelTable\(panel, 'Table read', st\.gen\)\);/.test(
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
                /if \(d && !d\.ok\) throw new Error\('the controller refused Stop/.test(html)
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
                'pwm0 = await pwm_wire() if has_pwm else None',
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
            'the hardware pass takes the PWM gate from the feature list the script read on the wire too, and Apply and Revert must finish',
            inOrder(hw, [
                'pwm_wire_bit = None if guard.features is None else bool(guard.features >> 9 & 1)',
                "has_pwm = bool(g.get('pwm')) or bool(pwm_wire_bit)",
                'if has_pwm:',
                "raise RuntimeError('a PWM runs on Digital IO 3 / 4",
                "ended = [await wait_for(p, f'!{ST}.busy', 30, 0.25)]",
                "ended[1] = await wait_for(p, f'!{ST}.busy', 30, 0.25)",
                "rep.check(all(ended) and not refused(since) and 'failed' not in since.lower(), "
            ])
        );
    }
    checkBool(
        'the hardware pass reads the page log by counted lines, not by characters on the screen',
        /window\.G6Studio\.logMark\(\)/.test(hw) &&
            /window\.G6Studio\.logSince\(%d\)/.test(hw) &&
            !/getElementById\('log'\)\.innerText\.(length|slice)/.test(hw) &&
            /window\.G6Studio\.logMark = \(\) => log\.total;/.test(html)
    );
    checkBool(
        'Qwiic transfers write no line each to the page log',
        /Q\.createBus\(\(b, o\) => session\.send\(b, o\), \{ sendOpts: \{ silent: true, quiet: true \} \}\)/.test(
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

// ───────────────────────── the panel list comes in parts ─────────────────────────
console.log('\n=== simulated controller: panel list of 40 in two parts ===');
{
    const ctl = Sim.createController({ rows: 4, cols: 10 });
    const a = Wire.decodePanelInventory(ctl.handle(Wire.encodeGetPanelInventory()));
    const b = Wire.decodePanelInventory(ctl.handle(Wire.encodeGetPanelInventory(32)));
    check(
        'the first part holds 32 of 40 panels',
        [a.panelCount, a.first, a.n, a.entries.length],
        [40, 0, 32, 32]
    );
    check(
        'the second part holds the other 8',
        [b.panelCount, b.first, b.n, b.entries.length],
        [40, 32, 8, 8]
    );
    check(
        'and they are panels 33 to 40',
        b.entries.map((e) => e.panel),
        [33, 34, 35, 36, 37, 38, 39, 40]
    );
    const small = Wire.decodePanelInventory(
        Sim.createController({ rows: 2, cols: 10 }).handle(Wire.encodeGetPanelInventory())
    );
    check('a list of 20 panels is one part', [small.panelCount, small.n], [20, 20]);
}

// ───────────────────────── no panel firmware image on the card ─────────────────────────
console.log('\n=== a card without a panel firmware image ===');
{
    const ctl = Sim.createController({ rows: 2, cols: 10, absent: [8], noImage: true });
    const inv = Wire.decodePanelInventory(ctl.handle(Wire.encodeGetPanelInventory()));
    check(
        'the list: presence and sums valid, "prefix", no reference',
        [inv.flags, inv.flagNames, inv.refCrc32, inv.fpLen],
        [0x13, ['PRESENCE_VALID', 'FP_VALID', 'FP_PREFIX'], 0, 65536]
    );
    check(
        'every present panel is "fw_no_reference" with one sum, the absent one has none',
        [
            inv.entries.filter((e) => e.statusName === 'fw_no_reference' && e.crc32 === 0x9df5bf79)
                .length,
            inv.entries[7].statusName,
            inv.entries[7].crc32
        ],
        [19, 'absent', 0]
    );
    check('the page: the sums cover 64 KB', Core.firmwareStartBytes(inv), 65536);
    check('the panels count as before', Core.panelCountText(inv), '19 of 20 panels');
    const withImage = Wire.decodePanelInventory(
        Sim.createController({ rows: 2, cols: 10 }).handle(Wire.encodeGetPanelInventory())
    );
    check(
        'with an image (the default): "match" for one half, "differs" for the other, whole image',
        [
            withImage.entries.map((e) => e.status).join(''),
            withImage.flags & 0x10,
            Core.firmwareStartBytes(withImage)
        ],
        ['33333333334444444444', 0, null]
    );
}

// ───────────────────────── panels not scanned ─────────────────────────
console.log('\n=== a controller that has not checked which panels answer ===');
{
    const ctl = Sim.createController({ rows: 2, cols: 10, absent: [8], scanned: false });
    const before = Wire.decodePanelInventory(ctl.handle(Wire.encodeGetPanelInventory()));
    check('the list has no "presence valid" flag', before.flags & 0x01, 0);
    check(
        'every entry is "unknown" (status 0), not "no answer" (status 1)',
        before.entries.every((e) => e.status === 0 && e.statusName === 'unknown'),
        true
    );
    check('the page: not scanned', Core.panelsScanned(before), false);
    check('the chip says so', Core.panelCountText(before), 'panels not scanned');
    check(
        'no row is named as empty: nothing was asked',
        Core.emptyRowsText(before, { rows: 2, cols: 10 }),
        ''
    );
    checkBool(
        'the words name the cure',
        /has not checked which panels answer/.test(Core.NOT_SCANNED_TEXT) &&
            /Read panels/.test(Core.NOT_SCANNED_TEXT)
    );
    check(
        'the presence check is [02 D0 00], from the shared encoder',
        Array.from(Wire.encodePanelInventoryScan(0)),
        [2, 0xd0, 0]
    );
    check('the page wire module has no second encoder for it', GW.encodeRescanPresence, undefined);
    const reply = Wire.decodePanelInventory(ctl.handle(Wire.encodePanelInventoryScan(0)));
    check('its reply is the list, checked', Core.panelsScanned(reply), true);
    check('19 of 20 answer after it', Core.panelCountText(reply), '19 of 20 panels');
    const later = Wire.decodePanelInventory(ctl.handle(Wire.encodeGetPanelInventory()));
    check('and a later read says the same', Core.panelCountText(later), '19 of 20 panels');

    const two = Sim.createController({ rows: 2, cols: 10, scanned: false });
    two.handle(GW.encodeStartIdentitySweep());
    check(
        'the identity read (action 2) checks presence first',
        Core.panelsScanned(Wire.decodePanelInventory(two.handle(Wire.encodeGetPanelInventory()))),
        true
    );
    const three = Sim.createController({ rows: 2, cols: 10, scanned: false });
    const bad = { status: three.handle(Uint8Array.from([2, 0xd0, 3]))[1] };
    check('an action above 2 is refused', bad.status, 1);
    check(
        '… and checks nothing',
        Core.panelsScanned(Wire.decodePanelInventory(three.handle(Wire.encodeGetPanelInventory()))),
        false
    );
    check('a list from a controller that ran its check: scanned', Core.panelsScanned(later), true);
    // The check of which panels answer takes no check sums of the panel firmware (firmware
    // PanelInventory: scanPresence() against startFingerprints()). The simulated controller
    // gave the panels sums at once, which hid an incomplete comparison.
    check(
        'after the presence check the list has presence and no check sums',
        [
            later.flags,
            later.entries.filter((e) => e.status === 2 && e.crc32 === 0).length,
            later.entries.filter((e) => e.status === 1).length,
            later.refCrc32,
            later.fpLen
        ],
        [0x01, 19, 1, 0, 0]
    );
    const laterRecs = later.entries.map((e) => ({
        panel: e.panel,
        present: e.status >= 2,
        fwCrc: e.crc32,
        fwStartBytes: Core.firmwareStartBytes(later),
        identity: null
    }));
    check(
        'the page compares nothing there and does not call it a difference',
        [
            Core.comparePanels(laterRecs).lines[0].read,
            Core.compareVerdict(Core.comparePanels(laterRecs)).level,
            Core.sumsMissingText(later) !== ''
        ],
        [0, '', true]
    );
    const twoList = Wire.decodePanelInventory(two.handle(Wire.encodeGetPanelInventory()));
    check(
        'the identity read (action 2) takes no check sums either',
        [twoList.flags, twoList.entries.every((e) => e.status === 2 && e.crc32 === 0)],
        [0x01, true]
    );
    const summed = Wire.decodePanelInventory(ctl.handle(Wire.encodePanelInventoryScan(1)));
    check(
        'a scan with check sums (action 1) gives them',
        [summed.flags & 0x02, summed.entries.filter((e) => e.status >= 3 && e.crc32 !== 0).length],
        [0x02, 19]
    );
    check('no list: nothing to say', Core.panelsScanned(null), true);
}

// ───────────────────────── link counters ─────────────────────────
console.log('\n=== link counters (0x9C) ===');
{
    const Frame = require('../js/g6-studio-frame.js');
    check('the request is [01 9C]', Array.from(GW.encodeGetLinkCounters()), [1, 0x9c]);
    const stream = Sim.byteStream(Sim.createController({ rows: 2, cols: 10 }));
    const ask = (command, n) => {
        const outs = stream.feed(Frame.commandToWire(command, n));
        return outs.length ? outs[outs.length - 1].reply : null;
    };
    ask(Wire.encodeGetControllerInfo(), 1);
    ask(Wire.encodeGetControllerInfo(), 2);
    const base = GW.decodeLinkCounters(ask(GW.encodeGetLinkCounters(), 3));
    check(
        'two commands and this read ran; two replies were sent before this one',
        [base.version, base.run, base.replies],
        [2, 3, 2]
    );
    check(
        'nothing that must stay 0 was counted',
        [base.badFrames, base.unfinished, base.refused, base.bytesDropped, base.repliesDropped],
        [0, 0, 0, 0, 0]
    );
    // A damaged frame: one byte of a good frame changed.
    const hurt = Frame.commandToWire(Wire.encodeGetControllerInfo(), 4);
    hurt[hurt.length - 1] ^= 0x55;
    stream.feed(hurt);
    stream.counters.repliesDropped += 2;
    const now = GW.decodeLinkCounters(ask(GW.encodeGetLinkCounters(), 5));
    const d = Core.linkSince(base, now);
    check('since the first read: one more command ran (the read itself)', d.run, 1);
    check('one bad frame', d.badFrames, 1);
    check('its bytes were dropped', d.bytesDropped, hurt.length);
    check('two replies dropped', d.repliesDropped, 2);
    check('faults: the sum of the counts that must stay 0', d.faults, 3 + hurt.length);
    check(
        'the chip names them',
        Core.linkText(d),
        '1 bad frame, ' + hurt.length + ' bytes dropped, 2 replies dropped'
    );
    check('a clean link', Core.linkText(Core.linkSince(base, base)), 'clean · 0 commands');
    check('no read: not read', Core.linkText(Core.linkSince(base, null)), 'not read');
    checkBool(
        "the detail has every count, since Connect and in the controller's count",
        Core.linkDetail(d, now).split('\n').length === 7 &&
            /replies dropped: 2 since Connect, 2 in the controller's count/.test(
                Core.linkDetail(d, now)
            )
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
        /replies dropped: 2 since the counts were started here, 2 in the controller's count/.test(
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
    check(
        'the gate is the feature bit of the wire format (20)',
        [
            Core.gates({ featureBits: 1 << 20, capabilities: [] }, null).linkCounters,
            Core.gates({ featureBits: 0xfffff, capabilities: [] }, null).linkCounters
        ],
        [true, false]
    );
}

// ───────────────────────── page: link chip, panel scan order ─────────────────────────
console.log('\n=== page: the link chip and the order of Read panels ===');
{
    const html = fs.readFileSync(path.join(__dirname, '..', 'g6_studio.html'), 'utf8');
    const inOrder = (text, parts) => {
        let at = -1;
        for (const part of parts) {
            at = text.indexOf(part, at + 1);
            if (at < 0) return false;
        }
        return true;
    };
    checkBool(
        'the link chip is in the status line, with a hover text',
        /<span class="chip" id="stLink" title="[^"]{40,}" hidden><\/span>/.test(html)
    );
    const poller = html.slice(
        html.indexOf('statusPoller = Load.createPoller('),
        html.indexOf('statusPoller.start();')
    );
    checkBool(
        'the counters are read by the status poller, quietly, behind their gate',
        inOrder(poller, [
            'if (st.g.linkCounters) {',
            'GW.decodeLinkCounters(await poll(GW.encodeGetLinkCounters()))',
            'linkWatch();',
            'renderStatus();'
        ])
    );
    check(
        'the request is sent from two places only: Connect and the poller',
        html.split('GW.encodeGetLinkCounters()').length - 1,
        2
    );
    checkBool(
        'the first read of a connection is the base, and a disconnect forgets both',
        html.includes(
            'if (st.g.linkCounters) st.link = st.linkBase = st.linkLast = GW.decodeLinkCounters(await ask(GW.encodeGetLinkCounters()));'
        ) && html.includes('st.link = st.linkBase = st.linkLast = null;')
    );
    checkBool(
        'the poller moves the base for good when the counts went back, and shows a failed read as not read',
        inOrder(poller, [
            'const lc = GW.decodeLinkCounters(await poll(GW.encodeGetLinkCounters()));',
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
            'if (st.g.identity) {',
            'GW.encodeStartIdentitySweep()',
            '} else if (st.g.inventory) {',
            'st.inv = await readInventory();',
            'if (st.inv && !Core.panelsScanned(st.inv)) {',
            'Wire.encodePanelInventoryScan(0)',
            'if (st.g.inventory) {',
            'st.inv = await readInventory();',
            'if (!st.inv && st.invWhy) {',
            'throw new Error(',
            'const recs = [];'
        ])
    );
    check(
        'the presence check is asked for in one place, the identity read in one',
        [
            html.split('Wire.encodePanelInventoryScan(0)').length - 1,
            html.split('GW.encodeStartIdentitySweep()').length - 1
        ],
        [1, 1]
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
    const htmlPath = path.join(__dirname, '..', 'g6_studio.html');
    if (!fs.existsSync(htmlPath)) {
        checkBool('g6_studio.html exists', false);
    } else {
        const html = fs.readFileSync(htmlPath, 'utf8');
        const order = [
            'arena-wire-g6.js',
            'g6-studio-frame.js',
            'g6-studio-link.js',
            'arena-runner-g6.js',
            'arena-session.js',
            'g6-studio-wire.js',
            'g6-studio-core.js'
        ];
        const at = order.map((f) => html.indexOf('src="js/' + f));
        checkBool(
            "the modules load as classic scripts in the session's order (wire, the page's own frame and link, runner, session)",
            at.every((p, i) => p > 0 && (i === 0 || p > at[i - 1]))
        );
        checkBool(
            'connection and Stop are in a classic script, before the module block',
            html.indexOf('id="g6-classic"') > 0 &&
                html.indexOf('id="g6-classic"') < html.indexOf('<script type="module"')
        );
        checkBool(
            "the page uses the one shared session, with the page's own link",
            /ArenaSession\.shared\(\{ LinkClass: window\.G6StudioLink \}\)/.test(html)
        );
        checkBool('and its boot gate', /enableBootGate\(\)/.test(html));
        checkBool(
            "a pattern file is read with G6 Studio's own block reader, through session.send",
            /GW\.readFileBlocks\(\(cmd, o\) => session\.send\(cmd, o\), p\.index, \{/.test(html) &&
                /const lane = \{ structured: true, background: true, silent: true, quiet: true \};/.test(
                    html
                ) &&
                /maxBytes: PREVIEW_MAX_BYTES,/.test(html) &&
                /cancelled: \(\) => token !== st\.patToken \|\| !live\(gen\),/.test(html)
        );
        checkBool(
            'the page has no raw file reader of its own',
            !/sendBulkRead|encodeGetPatternFile\b|encodeGetSdArchive/.test(html)
        );
        checkBool(
            'no command stores a window table',
            !/0xdd[^\n]*\b0x0[12]\b|encodeStore/i.test(html)
        );
        checkBool(
            'the simulator is loaded only on request',
            /sim=1/.test(html) && /G6StudioSim/.test(html)
        );
        checkBool(
            'the footer is one line: name, version, time, GitHub',
            /G6 Studio v0\.1 \| \d{4}-\d{2}-\d{2} \d{2}:\d{2} ET/.test(html)
        );
        const index = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
        checkBool('the page is not linked from the index', !/g6_studio/.test(index));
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
}

// ───────────────────── G6 Studio's own block reader, whole files ─────────────────────
// Against the simulated controller, through the frame file both ways, with structured
// replies. It is called from the async part at the end of this file.
async function blockReaderTests() {
    console.log('\n=== block reader: whole files in blocks (structured replies) ===');
    {
        const FrameFile = require('../js/g6-studio-frame.js');
        const pats = Sim.defaultPatterns(PatEncoder, 2, 10);
        const sim = Sim.createController({ patterns: pats });
        const stream = Sim.byteStream(sim);
        const size = pats[0].bytes.length;
        let no = 60;
        const seen = [];
        const viaWire = (onAsk) => async (cmd, o) => {
            no = (no % 255) + 1;
            seen.push({ cmd: Array.from(cmd), o });
            if (onAsk) {
                const other = onAsk(cmd);
                if (other !== undefined) return other;
            }
            const outs = stream.feed(FrameFile.commandToWire(cmd, no));
            const got = FrameFile.replyReader()
                .feed(outs[0].bytes)
                .filter((g) => g.fields);
            return got.length === 1 && got[0].reqNo === no ? got[0].fields : null;
        };
        const progress = [];
        const whole = await GW.readFileBlocks(viaWire(), 1, {
            send: { background: true },
            onProgress: (got, sz) => progress.push([got, sz])
        });
        check(
            'a whole file in blocks of 480: every byte, the number of blocks, the progress',
            [
                Buffer.from(whole.bytes).equals(Buffer.from(pats[0].bytes)),
                whole.blocks,
                seen.length,
                progress.length,
                progress[progress.length - 1],
                seen.every((s) => s.cmd[8] === 0xe0 && s.cmd[9] === 1 && s.o.background === true)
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
            [Buffer.from(big.bytes).equals(Buffer.from(pats[0].bytes)), big.blocks],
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
            /failed at byte 0: No such file/
        );
        sim.state.displayActive = true;
        await fails(
            'a display runs: the text of the controller, which the page reads',
            GW.readFileBlocks(viaWire(), 1, {}),
            /stop display first/i
        );
        sim.state.displayActive = false;
        const fake = (change) =>
            viaWire((cmd) => {
                const off = (cmd[4] | (cmd[5] << 8) | (cmd[6] << 16) | (cmd[7] << 24)) >>> 0;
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
                return f.raw !== undefined ? f.raw : { status: 0, opcode: 0x8c, payload: p };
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
                fake(() => ({ raw: { status: 0, opcode: 0x88, payload: new Uint8Array(20) } })),
                1,
                {}
            ),
            /no block reply/
        );
        await fails(
            'a reply in the reply form (not structured)',
            GW.readFileBlocks(
                fake(() => ({ raw: Uint8Array.from([2, 0, 0x8c]) })),
                1,
                {}
            ),
            /no block reply/
        );
        await fails(
            'the time limit',
            GW.readFileBlocks(
                viaWire(() => new Promise((r) => setTimeout(() => r(undefined), 30))),
                1,
                { timeoutMs: 10 }
            ),
            /timed out after 0\/null bytes|timed out after/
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

// ───────────────────────── 1 kHz samples: the reader keeps up ─────────────────────────
(async () => {
    console.log('\n=== samples: a late read catches up (contract section 7) ===');
    let clock = 2000000;
    const pats = Sim.defaultPatterns(PatEncoder, 2, 10);
    const ctl = Sim.createController({ now: () => clock, patterns: pats });
    clock += 3000; // the controller has been sampling for 3 s
    const cur = Core.createSampleCursor();
    let asks = 0;
    const readOne = async (first) => {
        asks++;
        return GW.decodeAnalogSamples(ctl.handle(GW.encodeGetAnalogSamples(first, GW.SAMPLES_MAX)));
    };
    let r = await Core.drainSamples(cur, readOne);
    check('first read: the latest 26, then nothing more', [r.samples.length, r.lost], [26, 0]);

    // 50 reads a second for 2 s: every sample arrives, one reply per read.
    asks = 0;
    let got = 0;
    let lost = 0;
    for (let i = 0; i < 100; i++) {
        clock += 20;
        r = await Core.drainSamples(cur, readOne);
        got += r.samples.length;
        lost += r.lost;
    }
    check('50 reads a second for 2 s: 2000 samples, none lost', [got, lost, asks], [2000, 0, 100]);

    // 40 reads a second WITHOUT asking again (the old page): one late tick is never made up.
    {
        const c2 = Core.createSampleCursor();
        const one = () =>
            c2.accept(
                GW.decodeAnalogSamples(ctl.handle(GW.encodeGetAnalogSamples(c2.first(), 26)))
            );
        one();
        const t0 = clock;
        clock += 500; // one stall of half a second
        let n = 0;
        for (let i = 0; i < 40; i++) {
            n += one().samples.length;
            clock += 25;
        }
        const behind = clock - t0 - n;
        checkBool(
            'one reply per tick at 40 a second stays behind after a stall (' + behind + ' samples)',
            behind > 400
        );
    }

    // The same stall with the drain: one read makes it up.
    clock += 500;
    asks = 0;
    r = await Core.drainSamples(cur, readOne);
    // 500 ms of the stall + the 1500 ms the comparison above let pass
    check('a stall is made up in one read', [r.samples.length, r.lost], [2000, 0]);
    checkBool('… by asking again while a reply is full (' + asks + ' requests)', asks === 77);
    clock += 20;
    r = await Core.drainSamples(cur, readOne);
    check('… and the next read is one reply again', [r.samples.length, r.replies], [20, 1]);

    // Longer than the controller's 4 s store: the gap is counted, never hidden.
    clock += 6000;
    r = await Core.drainSamples(cur, readOne);
    check(
        'after 6 s the store has wrapped: 4096 samples and the loss',
        [r.samples.length, r.lost],
        [4096, 1904]
    );

    // A reader that stops (a disconnect) ends the drain without an error.
    clock += 1000;
    let n = 0;
    r = await Core.drainSamples(cur, async (first) => (n++ < 3 ? readOne(first) : null));
    check('the drain stops when the reader stops', [r.replies, r.samples.length], [3, 78]);
    let threw = false;
    try {
        await Core.drainSamples(cur, async () => null);
    } catch (e) {
        threw = /could not be read/.test(e.message);
    }
    checkBool('a first reply that cannot be read is an error', threw);
    r = await Core.drainSamples(cur, readOne, 2);
    check('the number of replies in one read is limited', r.replies, 2);

    {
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
        check(
            'the drain names where the gap is',
            [g.samples.length, g.lost, g.gaps],
            [35, 74, [26]]
        );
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
        check(
            'a restart of the controller is a gap',
            [again.samples.length, again.gaps],
            [12, [0]]
        );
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
    }

    {
        const html = fs.readFileSync(path.join(__dirname, '..', 'g6_studio.html'), 'utf8');
        checkBool('the page reads samples with the drain', /Core\.drainSamples\(cursor/.test(html));
        const ms = /const SAMPLE_POLL_MS = (\d+);/.exec(html);
        checkBool('the page reads at least 50 times a second', ms && Number(ms[1]) <= 20);
        checkBool('the page shows the board id of the mode record', /st\.mode\.boardId/.test(html));
        checkBool('no inferred board name on the page', !/inferred/.test(html));
    }

    // ───────────── the whole panel list, or none (fourth review, 2027-01-01) ─────────────
    console.log('\n=== the panel list is read whole, or not at all ===');
    {
        const pats = Sim.defaultPatterns(PatEncoder, 2, 10);
        const make = () => Sim.createController({ patterns: pats, rows: 4, buildRows: 4 });
        // As the page reads a page of the list (g6_studio.html readInventory).
        const reads = [];
        const pageOf = (ctl) => async (first) => {
            reads.push(first);
            return Wire.decodePanelInventory(
                ctl.handle(
                    first ? Wire.encodeGetPanelInventory(first) : Wire.encodeGetPanelInventory()
                )
            );
        };
        let ctl = make();
        let r = await Core.readPanelList(pageOf(ctl));
        check(
            'a 40-panel controller: two pages, one list',
            [r.inv && r.inv.entries.length, r.why, reads],
            [40, '', [0, 32]]
        );
        check(
            'and the list counts as before',
            Core.panelCountText(r.inv),
            Core.panelCount(r.inv).present + ' panels'
        );

        // The second page is refused: no list, and the page says why. Before, the first
        // 32 entries were the list ("32 panels", "The same on every panel.").
        ctl = make();
        ctl.state.listFault.refuseFrom = 32;
        reads.length = 0;
        r = await Core.readPanelList(pageOf(ctl));
        check(
            'a second page that is refused: no list, with the reason, and no second try',
            [r.inv, r.why, reads],
            [null, 'the page from panel 33 on was refused or not understood', [0, 32]]
        );
        check('which the chip shows as not read', Core.panelCountText(r.inv), 'panels not read');

        // The controller checks its panels between the two pages: the read starts again,
        // and the list it gives is of one check.
        ctl = make();
        ctl.state.listFault.rescanOnRead = 1;
        reads.length = 0;
        r = await Core.readPanelList(pageOf(ctl));
        check(
            'pages of two checks of the panels are not joined: the list is read again',
            [r.inv && r.inv.entries.length, r.why, reads],
            [40, '', [0, 32, 0, 32]]
        );
        checkBool(
            'and every page of the list that is kept has one scan number',
            r.inv.scanId === ctl.state.scanId
        );

        // A controller that checks its panels again and again: no list after three tries.
        ctl = make();
        ctl.state.listFault.rescanOnRead = 99;
        reads.length = 0;
        r = await Core.readPanelList(pageOf(ctl));
        check(
            'a list that keeps changing is given up after three reads',
            [r.inv, r.why, reads.length],
            [null, 'the controller checked its panels again during the read', 6]
        );

        // A geometry that is no small whole number is not taken (an address with
        // rows=Infinity built panels without end).
        check(
            'the simulated controller takes whole rows and columns in a small range only',
            [
                Sim.createController({ rows: Infinity }).rows,
                Sim.createController({ rows: 4 }).rows,
                Sim.createController({ rows: 2.5, cols: -3 }).cols,
                Sim.createController({ rows: 2, buildRows: 1e9 }).buildRows
            ],
            [2, 4, 10, 2]
        );

        // The first page is refused: the list was not read, and the reason says so
        // (before, no reason was given, and "Read panels" took every position as a panel).
        r = await Core.readPanelList(async () => null);
        check(
            'no first page: no list, and the reason says so',
            [r.inv, r.why],
            [null, 'the controller refused the list, or its answer was not understood']
        );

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

        const html = fs.readFileSync(path.join(__dirname, '..', 'g6_studio.html'), 'utf8');
        checkBool(
            'the page reads the list through it, in one place',
            html.split('Core.readPanelList(').length - 1 === 1 &&
                html.split('Wire.decodePanelInventory(').length - 1 === 1
        );
    }

    await blockReaderTests();

    console.log(`\n=== Summary ===\n${total - failures} / ${total} checks passed`);
    process.exit(failures > 0 ? 1 : 0);
})();
