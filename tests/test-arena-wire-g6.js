#!/usr/bin/env node
/**
 * Golden-vector tests for js/arena-wire-g6.js (the G6 wire encoders + decoder).
 *
 * Run: node tests/test-arena-wire-g6.js
 *
 * Every encoder is pinned against bytes lifted from the reference host
 * encoders and the firmware:
 *   - scripts/play_pattern.py  (trial-params, set-frame-position)
 *   - scripts/all_on.py        (all-on / all-off)
 *   - scripts/web-serial/main.js (every button's byte sequence)
 *   - src/commands.h           (opcodes)
 * in the sibling repo LED-Display_G6_Firmware_Arena. The negative-gain int16
 * Mode-4 case is pinned explicitly — it's the easy-to-get-wrong one.
 *
 * Exits 0 on PASS, 1 on any FAIL. Wired into `npm test` for CI.
 */

'use strict';

const Wire = require('../js/arena-wire-g6.js');

let totalChecks = 0;
let failures = 0;

const hex = (bytes) =>
    Array.from(bytes)
        .map((b) => b.toString(16).padStart(2, '0'))
        .join(' ');

// Assert an encoder's bytes equal an expected hex string (e.g. '0c 08 02').
function checkBytes(name, got, expectedHex) {
    totalChecks++;
    const gotHex = hex(got);
    const ok = gotHex === expectedHex;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}: got [${gotHex}], expected [${expectedHex}]`);
    if (!ok) failures++;
}

function check(name, got, expected) {
    totalChecks++;
    const ok = got === expected;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}: got ${got}, expected ${expected}`);
    if (!ok) failures++;
}

function checkBool(name, ok, info) {
    totalChecks++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${info ? ' — ' + info : ''}`);
    if (!ok) failures++;
}

// Assert a call throws (used for encoder range validation).
function checkThrows(name, fn) {
    totalChecks++;
    let threw = false;
    try {
        fn();
    } catch (_) {
        threw = true;
    }
    console.log(`  ${threw ? 'PASS' : 'FAIL'}  ${name}: ${threw ? 'threw' : 'did NOT throw'}`);
    if (!threw) failures++;
}

console.log('=== Simple command frames (all_on.py / main.js) ===');
checkBytes('encodeAllOn', Wire.encodeAllOn(), '01 ff');
checkBytes('encodeAllOff', Wire.encodeAllOff(), '01 00');
checkBytes('encodeStop', Wire.encodeStop(), '01 30');
checkBytes('encodeGetIp', Wire.encodeGetIp(), '01 c1');
checkBytes('encodeGetControllerInfo', Wire.encodeGetControllerInfo(), '01 c2');
checkBytes('getControllerInfo (alias)', Wire.getControllerInfo(), '01 c2');
checkBytes('encodeGetSpiClock', Wire.encodeGetSpiClock(), '01 c6');
checkBytes('encodeGetFramesSent', Wire.encodeGetFramesSent(), '01 33');
checkBytes('encodeResetFramesSent', Wire.encodeResetFramesSent(), '01 34');

console.log('\n=== uint16 set-commands (main.js framing) ===');
checkBytes('encodeSetSpiClock(20)', Wire.encodeSetSpiClock(20), '03 c5 14 00');
checkBytes('encodeSetRefreshRate(100)', Wire.encodeSetRefreshRate(100), '03 16 64 00');
checkBytes('encodeSetRefreshRate(200)', Wire.encodeSetRefreshRate(200), '03 16 c8 00');
checkBytes('encodeSetFramePosition(10)', Wire.encodeSetFramePosition(10), '03 70 0a 00');
// index 258 = 0x0102 exercises the high byte of the u16 LE.
checkBytes('encodeSetFramePosition(258)', Wire.encodeSetFramePosition(258), '03 70 02 01');

console.log('\n=== G6 analog/digital output (0xA0 / 0xAA) ===');
// set-ao-voltage (0xA0): mv as u16 LE. 2500 = 0x09C4 -> lo C4, hi 09.
checkBytes('encodeSetAoVoltage(2500)', Wire.encodeSetAoVoltage(2500), '03 a0 c4 09');
checkBytes('encodeSetAoVoltage(0)', Wire.encodeSetAoVoltage(0), '03 a0 00 00');
checkBytes('encodeSetAoVoltage(5000)', Wire.encodeSetAoVoltage(5000), '03 a0 88 13');
// set-digital-out (0xAA): [channel, state].
checkBytes('encodeSetDigitalOut(1,1)', Wire.encodeSetDigitalOut(1, 1), '03 aa 01 01');
checkBytes('encodeSetDigitalOut(2,0)', Wire.encodeSetDigitalOut(2, 0), '03 aa 02 00');

console.log('\n=== io_ext command set (0xAC/0xAD/0xA3/0xA4) — fw feat/dio-roles-ao-modes ===');
checkBytes(
    'encodeSetDioRole(1, framescan)',
    Wire.encodeSetDioRole(1, 'out_debug_framescan'),
    '03 ac 01 03'
);
checkBytes('encodeSetDioRole(2, 1) numeric', Wire.encodeSetDioRole(2, 1), '03 ac 02 01');
checkBytes('encodeGetDioRole', Wire.encodeGetDioRole(), '01 ad');
checkBytes('encodeSetAoMode(frame_number)', Wire.encodeSetAoMode('frame_number'), '02 a3 01');
checkBytes('encodeSetAoMode(0)', Wire.encodeSetAoMode(0), '02 a3 00');
checkBytes('encodeGetAnalogIn', Wire.encodeGetAnalogIn(), '01 a4');
checkThrows('dio role port 0 throws (1-based)', () => Wire.encodeSetDioRole(0, 2));
checkThrows('dio role 4 throws', () => Wire.encodeSetDioRole(1, 4));
checkThrows('dio role bad name throws', () => Wire.encodeSetDioRole(1, 'sideways'));
checkThrows('ao mode 2 throws', () => Wire.encodeSetAoMode(2));
// decodeDioRole: [role1=out_programmable, HIGH, role2=in_trigger, LOW]
{
    const d = Wire.decodeDioRole(Uint8Array.from([0x06, 0x00, 0xad, 0x02, 0x01, 0x01, 0x00]));
    check('decodeDioRole port1 role', d[0].role, 'out_programmable');
    check('decodeDioRole port1 level', d[0].level, 1);
    check('decodeDioRole port2 role', d[1].role, 'in_trigger');
    check('decodeDioRole port2 is port 2', d[1].port, 2);
    checkBool(
        'decodeDioRole rejects status!=0',
        Wire.decodeDioRole(Uint8Array.from([0x06, 0x01, 0xad, 0x02, 0x01, 0x01, 0x00])) === null
    );
}
// decodeAnalogIn: int16 LE pair — -7263 mV = 0xE3A1, +1234 mV = 0x04D2.
{
    const a = Wire.decodeAnalogIn(Uint8Array.from([0x06, 0x00, 0xa4, 0xa1, 0xe3, 0xd2, 0x04]));
    check('decodeAnalogIn ain1 signed', a.ain1Mv, -7263);
    check('decodeAnalogIn ain2', a.ain2Mv, 1234);
    check(
        'decodeAnalogIn pre-F1: no flags byte → null/false',
        String([a.flags, a.bits12, a.cal1, a.cal2]),
        String([null, false, false, false])
    );
    // F1 firmware appends a flags byte: 0x04 = 12-bit raw scale, 0x01/0x02 = per-channel cal.
    const b = Wire.decodeAnalogIn(
        Uint8Array.from([0x07, 0x00, 0xa4, 0xa1, 0xe3, 0xd2, 0x04, 0x06])
    );
    check(
        'decodeAnalogIn F1 flags',
        String([b.flags, b.bits12, b.cal1, b.cal2]),
        '6,true,false,true'
    );
    check('decodeAnalogIn F1 values unchanged', String([b.ain1Mv, b.ain2Mv]), '-7263,1234');
}

console.log('\n=== trial-params (0x08) — golden vectors from play_pattern.py ===');
// Mode 2, pattern 1, 30 fps, init 0 — the canonical golden vector.
checkBytes(
    'trial mode2 pat1 30fps init0',
    Wire.encodeTrialParams({ mode: 2, patternId: 1, frameRate: 30, initPos: 0 }),
    '0c 08 02 01 00 1e 00 00 00 00 00 00 00'
);
// Defaults: mode=2, patternId=1, frameRate=0, initPos=0, gain=0, duration=0.
checkBytes(
    'trial defaults (mode2 pat1)',
    Wire.encodeTrialParams(),
    '0c 08 02 01 00 00 00 00 00 00 00 00 00'
);
// Mode 4 closed-loop, NEGATIVE gain -50 -> int16 LE CE FF (the must-pin case).
checkBytes(
    'trial mode4 gain -50 -> CE FF',
    Wire.encodeTrialParams({ mode: 4, patternId: 1, frameRate: 0, gain: -50, initPos: 0 }),
    '0c 08 04 01 00 00 00 00 00 ce ff 00 00'
);
// play_pattern.py docstring example: Mode 4 gain -20 -> int16 LE EC FF.
checkBytes(
    'trial mode4 gain -20 -> EC FF',
    Wire.encodeTrialParams({ mode: 4, patternId: 1, gain: -20 }),
    '0c 08 04 01 00 00 00 00 00 ec ff 00 00'
);
// Widened-gain case: -500 is past the old int8 ceiling, exercising the gain
// high byte -> int16 LE 0C FE.
checkBytes(
    'trial mode4 gain -500 -> 0C FE',
    Wire.encodeTrialParams({ mode: 4, patternId: 1, gain: -500 }),
    '0c 08 04 01 00 00 00 00 00 0c fe 00 00'
);
// int16 boundaries: -32768 -> 00 80, 32767 -> FF 7F, -1 -> FF FF.
check('gain -32768 lo byte', Wire.encodeTrialParams({ gain: -32768 })[9], 0x00);
check('gain -32768 hi byte', Wire.encodeTrialParams({ gain: -32768 })[10], 0x80);
check('gain 32767 lo byte', Wire.encodeTrialParams({ gain: 32767 })[9], 0xff);
check('gain 32767 hi byte', Wire.encodeTrialParams({ gain: 32767 })[10], 0x7f);
check('gain -1 lo byte', Wire.encodeTrialParams({ gain: -1 })[9], 0xff);
check('gain -1 hi byte', Wire.encodeTrialParams({ gain: -1 })[10], 0xff);
// Mode 3 show-frame with a large pattern id / init exercises both u16 hi bytes.
// init_pos now sits at offset 7-8 (post-relayout).
checkBytes(
    'trial mode3 pat300 init513',
    Wire.encodeTrialParams({ mode: 3, patternId: 300, initPos: 513 }),
    '0c 08 03 2c 01 00 00 01 02 00 00 00 00'
);
// NEGATIVE frame_rate = Mode-2 REVERSE (fw reads int16 since ee74c33, fw #4).
// -2 Hz -> int16 LE FE FF — the two's-complement must-pin case for the rate.
checkBytes(
    'trial mode2 rate -2 (reverse) -> FE FF',
    Wire.encodeTrialParams({ mode: 2, patternId: 1, frameRate: -2, initPos: 0 }),
    '0c 08 02 01 00 fe ff 00 00 00 00 00 00'
);
// int16 boundaries: -30 -> E2 FF (G4-ish reverse rate), 32767 -> FF 7F, -32768 -> 00 80.
checkBytes(
    'trial mode2 rate -30 -> E2 FF',
    Wire.encodeTrialParams({ mode: 2, patternId: 1, frameRate: -30 }),
    '0c 08 02 01 00 e2 ff 00 00 00 00 00 00'
);
check('rate 32767 lo byte', Wire.encodeTrialParams({ frameRate: 32767 })[5], 0xff);
check('rate 32767 hi byte', Wire.encodeTrialParams({ frameRate: 32767 })[6], 0x7f);
check('rate -32768 hi byte', Wire.encodeTrialParams({ frameRate: -32768 })[6], 0x80);
// duration=0 (default) is covered by 'trial defaults' above. 1.5 s -> 150
// ticks (10 ms/tick) -> int16 LE 96 00, at the new offset 11-12.
checkBytes(
    'trial duration 1.5s -> 150 ticks (96 00)',
    Wire.encodeTrialParams({ mode: 2, patternId: 1, duration: 1.5 }),
    '0c 08 02 01 00 00 00 00 00 00 00 96 00'
);
// Length byte is always 0x0C (12 bytes follow: cmd + 11 params); total = 13 B.
check('trial frame total length', Wire.encodeTrialParams().length, 13);
check('trial length byte', Wire.encodeTrialParams()[0], 0x0c);

// duty (fw #33) is an optional 12th param byte — omitted keeps the 11-param
// (13-byte total) form; passing it appends the byte and bumps length to 0x0D.
check('trial frame total length (no duty)', Wire.encodeTrialParams().length, 13);
checkBytes(
    'trial duty=0x40 appends param[11], length 0x0D',
    Wire.encodeTrialParams({ mode: 3, patternId: 1, duty: 0x40 }),
    '0d 08 03 01 00 00 00 00 00 00 00 00 00 40'
);
check('trial frame total length (with duty)', Wire.encodeTrialParams({ duty: 0 }).length, 14);
checkThrows('duty -1 throws', () => Wire.encodeTrialParams({ duty: -1 }));
checkThrows('duty 256 throws', () => Wire.encodeTrialParams({ duty: 256 }));

console.log('\n=== encoder range validation (throws) ===');
checkThrows('gain -32769 throws', () => Wire.encodeTrialParams({ gain: -32769 }));
checkThrows('gain 32768 throws', () => Wire.encodeTrialParams({ gain: 32768 }));
checkThrows('patternId 70000 throws', () => Wire.encodeTrialParams({ patternId: 70000 }));
// frame_rate is int16 now: 32768..65535 would ALIAS to reverse rates on the
// signed firmware — must throw, not silently encode (they were legal as u16).
checkThrows('rate 32768 throws (would alias to reverse)', () =>
    Wire.encodeTrialParams({ frameRate: 32768 })
);
checkThrows('rate 65535 throws (was legal as u16)', () =>
    Wire.encodeTrialParams({ frameRate: 65535 })
);
checkThrows('rate -32769 throws', () => Wire.encodeTrialParams({ frameRate: -32769 }));
// duration ticks must fit uint16: 655.35 s is the max representable (65535
// ticks); 655.36 s rounds to 65536 ticks and must throw, not wrap.
checkThrows('duration 655.36s throws (tick overflow)', () =>
    Wire.encodeTrialParams({ duration: 655.36 })
);
checkThrows('frame position -1 throws', () => Wire.encodeSetFramePosition(-1));
checkThrows('frame position 70000 throws', () => Wire.encodeSetFramePosition(70000));
checkThrows('non-integer mhz throws', () => Wire.encodeSetSpiClock(20.5));
checkThrows('ao voltage 6000 mV throws', () => Wire.encodeSetAoVoltage(6000));
checkThrows('ao voltage -1 mV throws', () => Wire.encodeSetAoVoltage(-1));
checkBytes(
    'encodeSetDigitalOut(3,1) — Digital IO 3',
    Wire.encodeSetDigitalOut(3, 1),
    '03 aa 03 01'
);
checkBytes(
    'encodeSetDigitalOut(4,0) — Digital IO 4',
    Wire.encodeSetDigitalOut(4, 0),
    '03 aa 04 00'
);
checkThrows('digital out channel 5 throws', () => Wire.encodeSetDigitalOut(5, 1));
checkThrows('digital out channel 0 throws', () => Wire.encodeSetDigitalOut(0, 1));

console.log('\n=== firmware domain validation (modes 2/3/4, patternId>=1, SPI 1..30) ===');
// Firmware only accepts modes 2/3/4 — fail fast instead of emitting a bad frame.
checkThrows('mode 1 throws', () => Wire.encodeTrialParams({ mode: 1 }));
checkThrows('mode 5 (stream) throws', () => Wire.encodeTrialParams({ mode: 5 }));
checkThrows('mode 0 throws', () => Wire.encodeTrialParams({ mode: 0 }));
checkBool('mode 2 ok', Wire.encodeTrialParams({ mode: 2 })[2] === 2);
checkBool('mode 3 ok', Wire.encodeTrialParams({ mode: 3 })[2] === 3);
checkBool('mode 4 ok', Wire.encodeTrialParams({ mode: 4 })[2] === 4);
// patternId is 1-based on the firmware.
checkThrows('patternId 0 throws', () => Wire.encodeTrialParams({ patternId: 0 }));
// SPI clock is clamped to 1..30 MHz on the firmware.
checkThrows('SPI clock 0 throws', () => Wire.encodeSetSpiClock(0));
checkThrows('SPI clock 31 throws', () => Wire.encodeSetSpiClock(31));
checkBytes('SPI clock 1 ok', Wire.encodeSetSpiClock(1), '03 c5 01 00');
checkBytes('SPI clock 30 ok', Wire.encodeSetSpiClock(30), '03 c5 1e 00');

console.log('\n=== stream-frame (0x32) — firmware SerialManager stream header ===');
check('OPCODES.STREAM_FRAME', Wire.OPCODES.STREAM_FRAME, 0x32);
check('STREAM_FRAME_BYTES.GS2', Wire.STREAM_FRAME_BYTES.GS2, 1064);
check('STREAM_FRAME_BYTES.GS16', Wire.STREAM_FRAME_BYTES.GS16, 4064);
// On-wire: [0x32, len_lo, len_hi, ...payload]. GS16 len 4064 = 0x0FE0 LE.
const sfGs16 = Wire.encodeStreamFrame(new Uint8Array(4064));
checkBytes('stream GS16 header', sfGs16.subarray(0, 3), '32 e0 0f');
check('stream GS16 total length', sfGs16.length, 4067);
// GS2 len 1064 = 0x0428 LE.
const sfGs2 = Wire.encodeStreamFrame(new Uint8Array(1064));
checkBytes('stream GS2 header', sfGs2.subarray(0, 3), '32 28 04');
check('stream GS2 total length', sfGs2.length, 1067);
// Payload is copied verbatim after the 3-byte header (first + last byte).
const sfMarked = new Uint8Array(1064);
sfMarked[0] = 0x46;
sfMarked[1063] = 0xab;
const sfM = Wire.encodeStreamFrame(sfMarked);
check('stream payload[0] copied', sfM[3], 0x46);
check('stream payload[last] copied', sfM[1066], 0xab);
// Accepts a plain number[] receiver too.
checkBool(
    'stream accepts number[]',
    Wire.encodeStreamFrame(new Array(1064).fill(0)).length === 1067
);
// Only the two firmware-accepted sizes are valid (mode inferred from size).
checkThrows('stream wrong size 100 throws', () => Wire.encodeStreamFrame(new Uint8Array(100)));
checkThrows('stream wrong size 4063 throws', () => Wire.encodeStreamFrame(new Uint8Array(4063)));
// Firmware-sized frames: the controller accepts exactly its compiled panel count.
check('streamFrameBytes(20, GS2) = STREAM_FRAME_BYTES.GS2', Wire.streamFrameBytes(20, 2), 1064);
check('streamFrameBytes(20, GS16) = STREAM_FRAME_BYTES.GS16', Wire.streamFrameBytes(20, 16), 4064);
check('streamFrameBytes(48, GS2) — 4x12 build (arena_12-18)', Wire.streamFrameBytes(48, 2), 2548);
check('streamFrameBytes(48, GS16) — 4x12 build', Wire.streamFrameBytes(48, 16), 9748);
check(
    'streamFrameBytes(40, GS16) — 4x10 build (fw constants.h 8124)',
    Wire.streamFrameBytes(40, 16),
    8124
);
const sf48 = Wire.encodeStreamFrame(new Uint8Array(9748), { panels: 48 });
checkBytes('48-panel GS16 header: 32 + u16 LE 9748', sf48.slice(0, 3), '32 14 26');
checkThrows('a 20-panel payload is refused for a 48-panel build', () =>
    Wire.encodeStreamFrame(new Uint8Array(4064), { panels: 48 })
);
checkThrows('panels 0 rejected', () => Wire.streamFrameBytes(0, 16));

console.log('\n=== decodeResponse framing ===');
// get-controller-info reply: [len=4, status=0, echo=0xC2, version=2, cap=0x11].
// length byte = 4 = status + echo + 2 payload bytes.
const ciFrame = Uint8Array.from([0x04, 0x00, 0xc2, 0x02, 0x11]);
const ci = Wire.decodeResponse(ciFrame);
checkBool('decodeResponse returns object', !!ci);
check('  .length', ci.length, 4);
check('  .status', ci.status, 0);
check('  .echoCmd', ci.echoCmd, 0xc2);
check('  .ok', ci.ok, true);
checkBytes('  .payload', ci.payload, '02 11');

// A rejected command: status != 0 -> ok false.
const rej = Wire.decodeResponse(Uint8Array.from([0x02, 0x01, 0x08]));
check('rejected status', rej.status, 1);
check('rejected ok=false', rej.ok, false);

// Absent / malformed / incomplete frames -> null.
checkBool('empty frame -> null', Wire.decodeResponse(new Uint8Array([])) === null);
checkBool('length<2 -> null', Wire.decodeResponse(Uint8Array.from([0x01, 0x00])) === null);
checkBool(
    'incomplete frame -> null',
    Wire.decodeResponse(Uint8Array.from([0x05, 0x00, 0xc2, 0x02])) === null,
    'claims 5 bytes, only 3 present'
);
// Regression: a plain number[] must NOT throw (TypedArray.slice rejects a
// non-typed-array receiver — decodeResponse normalizes to Uint8Array first).
const ciArr = Wire.decodeResponse([0x04, 0x00, 0xc2, 0x02, 0x11]);
checkBool('decodeResponse(number[]) does not throw', !!ciArr);
checkBytes('decodeResponse(number[]) payload', ciArr.payload, '02 11');

console.log('\n=== field decoders (main.js / controller_info.py) ===');
// 0x11 = bit0 (g6_mode) + bit4 (v3_gated).
const info = Wire.decodeControllerInfo(ci);
check('controller version', info.version, 2);
check('controller capability', info.capability, 0x11);
check('controller caps', info.capabilities.join(','), 'g6_mode,v3_gated');
// Field decoders also accept a raw frame directly (asResponse coercion).
checkBool(
    'decodeControllerInfo accepts raw frame',
    Wire.decodeControllerInfo(ciFrame).version === 2
);
// A non-OK controller-info reply must not be decoded as valid metadata.
checkBool(
    'decodeControllerInfo rejects status!=0',
    Wire.decodeControllerInfo(Uint8Array.from([0x04, 0x01, 0xc2, 0x02, 0x11])) === null
);

// Optional trailing MAC (6 bytes) — physical-setup identity from the Teensy
// unique ID. Old firmware (2-byte payload) → mac null; extended reply → parsed.
checkBool(
    'decodeControllerInfo mac null on old fw',
    Wire.decodeControllerInfo(Uint8Array.from([0x04, 0x00, 0xc2, 0x02, 0x11])).mac === null
);
check(
    'decodeControllerInfo mac parsed',
    Wire.decodeControllerInfo(
        Uint8Array.from([0x0a, 0x00, 0xc2, 0x02, 0x11, 0x04, 0xe9, 0xe5, 0xab, 0xcd, 0x12])
    ).mac,
    '04:E9:E5:AB:CD:12'
);
// Capability bit 5 = io_ext (SET_DIO_ROLE 0xAC / GET_DIO_ROLE 0xAD /
// SET_AO_MODE 0xA3 / GET_ANALOG_IN 0xA4) — fw feat/dio-roles-ao-modes
// advertises 0x23; hosts detect the DIO-role machinery by this bit.
check(
    'decodeControllerInfo io_ext capability (0x23)',
    Wire.decodeControllerInfo(Uint8Array.from([0x04, 0x00, 0xc2, 0x01, 0x23])).capabilities.join(
        ','
    ),
    'g6_mode,v2_local_storage,io_ext'
);

// SPI clock reply: [len=4, status=0, echo=0xC6, 20, 0] -> 20 MHz.
check('decodeSpiClock', Wire.decodeSpiClock(Uint8Array.from([0x04, 0x00, 0xc6, 0x14, 0x00])), 20);
checkBool(
    'decodeSpiClock rejects status!=0',
    Wire.decodeSpiClock(Uint8Array.from([0x04, 0x01, 0xc6, 0x14, 0x00])) === null
);

// Refresh-rate pair: encoder AND decoder were defined but missing from the
// export list — "Get refresh rate" silently threw in both consoles.
checkBytes('encodeGetRefreshRate', Wire.encodeGetRefreshRate(), '01 17');
check(
    'decodeRefreshRate',
    Wire.decodeRefreshRate(Uint8Array.from([0x04, 0x00, 0x17, 0xe8, 0x03])),
    1000
);
checkBool(
    'decodeRefreshRate rejects status!=0',
    Wire.decodeRefreshRate(Uint8Array.from([0x04, 0x01, 0x17, 0xe8, 0x03])) === null
);

// frames-sent reply: u32 LE. 0x12345678 -> 78 56 34 12.
check(
    'decodeFramesSent',
    Wire.decodeFramesSent(Uint8Array.from([0x06, 0x00, 0x33, 0x78, 0x56, 0x34, 0x12])),
    0x12345678
);
// High-bit-set value confirms unsigned (>>> 0) handling: 0xFFFFFFFF.
check(
    'decodeFramesSent unsigned',
    Wire.decodeFramesSent(Uint8Array.from([0x06, 0x00, 0x33, 0xff, 0xff, 0xff, 0xff])),
    4294967295
);

// get-ip reply: ASCII payload "10.0.0.5".
const ipAscii = '10.0.0.5';
const ipBytes = [ipAscii.length + 2, 0x00, 0xc1, ...Array.from(ipAscii, (c) => c.charCodeAt(0))];
check('decodeIp', Wire.decodeIp(Uint8Array.from(ipBytes)), '10.0.0.5');

console.log('\n=== set-pattern-filename (0x83) opcode-first framing ===');
// Short name: [0x83, idx_lo, idx_hi, name_len, chars...] — NO leading length byte.
// "a.pat" (5 chars), idx=0 → [83 00 00 05 61 2e 70 61 74]
checkBytes(
    'encodeSetPatternFilename idx=0 short',
    Wire.encodeSetPatternFilename(0, 'a.pat'),
    '83 00 00 05 61 2e 70 61 74'
);
// 50-char name (the failing case): length would have been 0x36 > 0x32 in the old framing.
// With opcode-first, the first byte is always 0x83 regardless of name length.
const longName = '0019_right_window_yaw_stepsize0.46875_final_G6.pat'; // 50 chars
const longFrame = Wire.encodeSetPatternFilename(0, longName);
check('encodeSetPatternFilename long: first byte is opcode 0x83', longFrame[0], 0x83);
check(
    'encodeSetPatternFilename long: length byte absent (frame.length = 4+name)',
    longFrame.length,
    54
);
check('encodeSetPatternFilename long: name_len byte = 50', longFrame[3], 50);
checkThrows('encodeSetPatternFilename 64-char name throws', () =>
    Wire.encodeSetPatternFilename(0, 'a'.repeat(64))
);
checkThrows('encodeSetPatternFilename empty name throws', () =>
    Wire.encodeSetPatternFilename(0, '')
);

console.log('\n=== panel firmware / ISP (0xE0 / 0xE3 / 0xC8) ===');

// get-firmware-info (0xE3): plain [01 E3].
checkBytes('encodeGetFirmwareInfo', Wire.encodeGetFirmwareInfo(), '01 e3');

// g6-program-panel (0xC8): [02 C8 panel_number], 1-based panel number.
checkBytes('encodeG6ProgramPanel(1)', Wire.encodeG6ProgramPanel(1), '02 c8 01');
checkBytes('encodeG6ProgramPanel(20)', Wire.encodeG6ProgramPanel(20), '02 c8 14');
checkThrows('encodeG6ProgramPanel(0) throws (1-based)', () => Wire.encodeG6ProgramPanel(0));
checkThrows('encodeG6ProgramPanel(256) throws', () => Wire.encodeG6ProgramPanel(256));

// g6-verify-panel (0xC9): [02 C9 panel_number], 1-based panel number.
checkBytes('encodeG6VerifyPanel(1)', Wire.encodeG6VerifyPanel(1), '02 c9 01');
checkBytes('encodeG6VerifyPanel(20)', Wire.encodeG6VerifyPanel(20), '02 c9 14');
checkThrows('encodeG6VerifyPanel(0) throws (1-based)', () => Wire.encodeG6VerifyPanel(0));
checkThrows('encodeG6VerifyPanel(256) throws', () => Wire.encodeG6VerifyPanel(256));

// set-firmware-file (0xE0): opcode-first, NO index, uint64 LE length then data.
// data [01 02 03 04] → [e0, 04 00 00 00 00 00 00 00, 01 02 03 04].
checkBytes(
    'encodeSetFirmwareFile([1,2,3,4])',
    Wire.encodeSetFirmwareFile(Uint8Array.from([1, 2, 3, 4])),
    'e0 04 00 00 00 00 00 00 00 01 02 03 04'
);
check(
    'encodeSetFirmwareFile total length = 9 + data',
    Wire.encodeSetFirmwareFile(new Uint8Array(100)).length,
    109
);

// set-firmware-file reply: uint32 LE CRC-32 (0x12345678 → 78 56 34 12).
check(
    'decodeSetFirmwareFileResponse',
    Wire.decodeSetFirmwareFileResponse(Uint8Array.from([0x06, 0x00, 0xe0, 0x78, 0x56, 0x34, 0x12])),
    0x12345678
);
checkBool(
    'decodeSetFirmwareFileResponse rejects status!=0',
    Wire.decodeSetFirmwareFileResponse(Uint8Array.from([0x05, 0x01, 0xe0, 0, 0, 0, 0])) === null
);

// get-firmware-info reply: 32-byte footer {magic[8], version[16], crc32 LE, size LE}.
const footer = new Uint8Array(32);
footer.set(
    Array.from('G6PANFW\0', (c) => c.charCodeAt(0)),
    0
);
footer.set(
    Array.from('1a2b3c4d', (c) => c.charCodeAt(0)),
    8
); // version, NUL-padded
footer.set([0x21, 0x12, 0x23, 0x21], 24); // crc32 = 0x21231221 LE
footer.set([0x00, 0x67, 0x01, 0x00], 28); // size = 91904 (0x00016700) LE
const fwInfoFrame = Uint8Array.from([2 + 32, 0x00, 0xe3, ...footer]);
const fwInfo = Wire.decodeFirmwareInfo(fwInfoFrame);
checkBool('decodeFirmwareInfo returns object', !!fwInfo);
check('decodeFirmwareInfo magic', fwInfo && fwInfo.magic, 'G6PANFW');
check('decodeFirmwareInfo version', fwInfo && fwInfo.version, '1a2b3c4d');
check('decodeFirmwareInfo imageCrc32', fwInfo && fwInfo.imageCrc32, 0x21231221);
check('decodeFirmwareInfo imageSize', fwInfo && fwInfo.imageSize, 91904);
checkBool(
    'decodeFirmwareInfo short payload -> null',
    Wire.decodeFirmwareInfo(Uint8Array.from([0x03, 0x00, 0xe3, 0x00])) === null
);

// g6-program-panel reply: status + ASCII detail.
const okFlash = Wire.decodeProgramPanelResponse(Uint8Array.from([0x02, 0x00, 0xc8]));
checkBool('decodeProgramPanelResponse success ok=true', okFlash && okFlash.ok === true);
const failAscii = 'ISP_ENTER failed';
const failFrame = [
    failAscii.length + 2,
    0x01,
    0xc8,
    ...Array.from(failAscii, (c) => c.charCodeAt(0))
];
const failFlash = Wire.decodeProgramPanelResponse(Uint8Array.from(failFrame));
checkBool('decodeProgramPanelResponse failure ok=false', failFlash && failFlash.ok === false);
check('decodeProgramPanelResponse failure message', failFlash && failFlash.message, failAscii);

console.log('\n=== get-pattern-info (0x88) — issue #18 ===');
check('OPCODES.GET_PATTERN_INFO', Wire.OPCODES.GET_PATTERN_INFO, 0x88);
// [03 88 idx_lo idx_hi], 1-based. 1 -> 01 00; 258 = 0x0102 exercises the hi byte.
checkBytes('encodeGetPatternInfo(1)', Wire.encodeGetPatternInfo(1), '03 88 01 00');
checkBytes('encodeGetPatternInfo(258)', Wire.encodeGetPatternInfo(258), '03 88 02 01');
checkThrows('encodeGetPatternInfo(0) throws (1-based)', () => Wire.encodeGetPatternInfo(0));
// decodePatternInfo: 12-byte LE payload
//   frame_count u16 · gs u8 · rows u8 · cols u8 · arena u8 · obs u8 · file_size u32 · stretch u8
// length byte = 2 + 12 = 0x0E. Values: frames 258, GS2, 2x10, arena 5, obs 9,
// file_size 91904 (0x00016700 LE), stretch 0xAB.
const piFrame = Uint8Array.from([
    0x0e, 0x00, 0x88, 0x02, 0x01, 0x02, 0x02, 0x0a, 0x05, 0x09, 0x00, 0x67, 0x01, 0x00, 0xab
]);
const pi = Wire.decodePatternInfo(piFrame);
checkBool('decodePatternInfo returns object', !!pi);
check('  .frameCount', pi && pi.frameCount, 258);
check('  .gsVal', pi && pi.gsVal, 2);
check('  .rows', pi && pi.rows, 2);
check('  .cols', pi && pi.cols, 10);
check('  .arenaId', pi && pi.arenaId, 5);
check('  .observerId', pi && pi.observerId, 9);
check('  .fileSize', pi && pi.fileSize, 91904);
check('  .dutyCycle', pi && pi.dutyCycle, 0xab);
check('  .stretch (alias)', pi && pi.stretch, 0xab);
checkBool(
    'decodePatternInfo rejects status!=0',
    Wire.decodePatternInfo(
        Uint8Array.from([0x0e, 0x01, 0x88, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    ) === null
);
checkBool(
    'decodePatternInfo short payload -> null',
    Wire.decodePatternInfo(Uint8Array.from([0x03, 0x00, 0x88, 0x02])) === null
);

console.log('\n=== set/get-panel-display-mode (0x1B / 0x1C) — issue #19 ===');
check('OPCODES.SET_PANEL_DISPLAY_MODE', Wire.OPCODES.SET_PANEL_DISPLAY_MODE, 0x1b);
check('OPCODES.GET_PANEL_DISPLAY_MODE', Wire.OPCODES.GET_PANEL_DISPLAY_MODE, 0x1c);
check('PANEL_DISPLAY_MODE_NAMES[0]', Wire.PANEL_DISPLAY_MODE_NAMES[0], 'oneshot');
check('PANEL_DISPLAY_MODE_NAMES[1]', Wire.PANEL_DISPLAY_MODE_NAMES[1], 'persist');
check('PANEL_DISPLAY_MODE_NAMES[3]', Wire.PANEL_DISPLAY_MODE_NAMES[3], 'gated');
// set: [02 1B mode].
checkBytes('encodeSetPanelDisplayMode(0)', Wire.encodeSetPanelDisplayMode(0), '02 1b 00');
checkBytes('encodeSetPanelDisplayMode(1)', Wire.encodeSetPanelDisplayMode(1), '02 1b 01');
checkBytes('encodeSetPanelDisplayMode(3)', Wire.encodeSetPanelDisplayMode(3), '02 1b 03');
checkThrows('encodeSetPanelDisplayMode(4) throws', () => Wire.encodeSetPanelDisplayMode(4));
checkThrows('encodeSetPanelDisplayMode(-1) throws', () => Wire.encodeSetPanelDisplayMode(-1));
// get: [01 1C].
checkBytes('encodeGetPanelDisplayMode', Wire.encodeGetPanelDisplayMode(), '01 1c');
// decode: single mode byte from a 0x1C reply [03 00 1C mode] or 0x1B echo.
check(
    'decodePanelDisplayMode(0x1C=2)',
    Wire.decodePanelDisplayMode(Uint8Array.from([0x03, 0x00, 0x1c, 0x02])),
    2
);
check(
    'decodePanelDisplayMode(0x1B echo=1)',
    Wire.decodePanelDisplayMode(Uint8Array.from([0x03, 0x00, 0x1b, 0x01])),
    1
);
checkBool(
    'decodePanelDisplayMode rejects status!=0',
    Wire.decodePanelDisplayMode(Uint8Array.from([0x03, 0x01, 0x1c, 0x02])) === null
);

// ── GET_HEALTH 0xCA (fw #50 soak/post-mortem probe) ─────────────────────────
console.log('\n=== GET_HEALTH (0xCA) ===');
checkBytes('encodeGetHealth', Wire.encodeGetHealth(), '01 ca');
check('OPCODES.GET_HEALTH', Wire.OPCODES.GET_HEALTH, 0xca);
check('HEALTH_PAYLOAD_BYTES', Wire.HEALTH_PAYLOAD_BYTES, 55);
{
    // Build a 55-byte payload field by field (LE).
    const u8 = (v) => [v & 0xff];
    const u16 = (v) => [v & 0xff, (v >> 8) & 0xff];
    const u32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
    const payload = [].concat(
        u8(1), // ver
        u8(0x0b), // flags: sd_mounted | pattern_open | breadcrumb_valid (not display_active)
        u32(123456), // uptime_ms
        u32(9876543), // loop_count
        u32(4800), // loop_max_us
        u32(310), // loop_max_1s_us
        u32(77777), // sd_reads
        u32(2900), // sd_read_max_us
        u8(0), // sd_err
        u32(0), // sd_err_data
        u32(0x12345678), // frames_sent
        u32(0xfffffffe), // isr_count (unsigned)
        u32(70707), // cmd70_count
        u8(4), // state = SHOW_FRAME
        u16(199), // cur_frame
        u32(0x00000800), // reset_cause (bit 11 = ... any u32 survives)
        u8(1), // prev_breadcrumb = sd_read
        u32(4000000000) // prev_breadcrumb_us (unsigned)
    );
    check('fixture is 55 bytes', payload.length, 55);
    const frame = Uint8Array.from([payload.length + 2, 0x00, 0xca].concat(payload));
    const h = Wire.decodeHealth(frame);
    checkBool('decodeHealth returns an object', !!h);
    check('ver', h.ver, 1);
    check(
        'flags decoded',
        [h.sdMounted, h.patternOpen, h.displayActive, h.breadcrumbValid].join(','),
        'true,true,false,true'
    );
    check('uptimeMs', h.uptimeMs, 123456);
    check('loopCount', h.loopCount, 9876543);
    check('loopMaxUs / loopMax1sUs', [h.loopMaxUs, h.loopMax1sUs].join(','), '4800,310');
    check('sdReads / sdReadMaxUs', [h.sdReads, h.sdReadMaxUs].join(','), '77777,2900');
    check('sdErr / sdErrData', [h.sdErr, h.sdErrData].join(','), '0,0');
    check('framesSent', h.framesSent, 0x12345678);
    check('isrCount unsigned', h.isrCount, 4294967294);
    check('cmd70Count', h.cmd70Count, 70707);
    check('state / curFrame', [h.state, h.curFrame].join(','), '4,199');
    check('resetCause u32', h.resetCause, 0x800);
    check('prevBreadcrumb + name', [h.prevBreadcrumb, h.prevBreadcrumbOp].join(','), '1,sd_read');
    check('prevBreadcrumbUs unsigned', h.prevBreadcrumbUs, 4000000000);
    checkBool('short payload → null', Wire.decodeHealth(frame.slice(0, 20)) === null);
    checkBool(
        'status!=0 → null',
        Wire.decodeHealth(Uint8Array.from([payload.length + 2, 0x01, 0xca].concat(payload))) ===
            null
    );
    // Longer payload (future fields appended) still decodes.
    const longer = Uint8Array.from([payload.length + 4, 0x00, 0xca].concat(payload, [9, 9]));
    checkBool('longer payload tolerated', Wire.decodeHealth(longer) !== null);
    checkBool(
        '2-byte tail does not decode as the slow-op tail',
        Wire.decodeHealth(longer).slowOp === undefined
    );
    // The shipped 66-byte layout: 11-byte slowest-op tail.
    const tail = [].concat(u8(0x01), u8(1), u32(1300000), u8(2), u32(4200));
    const full = Uint8Array.from(
        [payload.length + tail.length + 2, 0x00, 0xca].concat(payload, tail)
    );
    const hf = Wire.decodeHealth(full);
    check('HEALTH_PAYLOAD_BYTES_FULL', Wire.HEALTH_PAYLOAD_BYTES_FULL, 66);
    check('tail: prevBreadcrumbArg (opcode of the reset command)', hf.prevBreadcrumbArg, 0x01);
    check('tail: prevSlowOp + name', [hf.prevSlowOp, hf.prevSlowOpName].join(','), '1,sd_read');
    check('tail: prevSlowUs', hf.prevSlowUs, 1300000);
    check('tail: slowOp + name', [hf.slowOp, hf.slowOpName].join(','), '2,spi_transfer');
    check('tail: slowUs', hf.slowUs, 4200);
}
// GET_FRAME_POSITION 0x72: cur_frame u16 LE + frame_count u16 LE.
checkBytes('encodeGetFramePosition', Wire.encodeGetFramePosition(), '01 72');
{
    const fp = Wire.decodeFramePosition(
        Uint8Array.from([0x06, 0x00, 0x72, 0xc7, 0x00, 0xc8, 0x00])
    );
    check('decodeFramePosition index', fp && fp.index, 199);
    check('decodeFramePosition frameCount', fp && fp.frameCount, 200);
    checkBool(
        'decodeFramePosition rejects status!=0',
        Wire.decodeFramePosition(Uint8Array.from([0x06, 0x01, 0x72, 0, 0, 0, 0])) === null
    );
}
// GET_FIRMWARE_VERSION 0xCB: build identity (ships with the health capability).
checkBytes('encodeGetFirmwareVersion', Wire.encodeGetFirmwareVersion(), '01 cb');
check('FIRMWARE_VERSION_PAYLOAD_BYTES', Wire.FIRMWARE_VERSION_PAYLOAD_BYTES, 46);
{
    const pad = (s, n) => (s + ' '.repeat(n)).slice(0, n);
    const bytes = (s) => Array.from(s).map((c) => c.charCodeAt(0));
    const payload = [1, 2, 10, 0x01].concat(
        bytes(pad('06a6f25', 8)),
        bytes('2026-09-12'),
        bytes(pad('feat/controller-health-2x10', 24))
    );
    check('fixture is 46 bytes', payload.length, 46);
    const v = Wire.decodeFirmwareVersion(
        Uint8Array.from([payload.length + 2, 0x00, 0xcb].concat(payload))
    );
    check('ver', v.ver, 1);
    check('arena rows×cols', v.arena, '2x10');
    check('sha trimmed', v.sha, '06a6f25');
    check('date', v.date, '2026-09-12');
    check('flags bit 2 = telemetry ring (absent here)', v.telemetry, false);
    check('flags bit 3 = crash report / health v2 (absent here)', v.crashReport, false);
    check('flags bit 4 = free-running refresh timer (absent here)', v.freeRunningTimer, false);
    check('flags bit 5 = SD fast path / GET_SD_INFO (absent here)', v.sdFastPath, false);
    {
        const p2 = payload.slice();
        p2[3] = 0x3c; // telemetry + crashreport + freerun + sdfast, clean tree
        const v2 = Wire.decodeFirmwareVersion(
            Uint8Array.from([p2.length + 2, 0x00, 0xcb].concat(p2))
        );
        check(
            'flags 0x3c decode',
            [v2.telemetry, v2.crashReport, v2.freeRunningTimer, v2.sdFastPath, v2.dirty].join(','),
            'true,true,true,true,false'
        );
        check('label suffixes', v2.label.endsWith(' freerun sdfast'), true);
    }
    // GET_SD_INFO (0xCD): 30 B fixture — SanDisk-style CID, 32 GB SDHC, FAT32, 32 KiB clusters.
    {
        checkBytes('encodeGetSdInfo', Wire.encodeGetSdInfo(), '01 cd');
        const cid = [
            0x03, 0x53, 0x44, 0x53, 0x43, 0x33, 0x32, 0x47, 0x80, 0x12, 0x34, 0xab, 0xcd, 0x01,
            0x75, 0x01
        ];
        const sd = [1, 0x07, 3, 32].concat(
            [0x00, 0xb0, 0xb9, 0x03], // 62,500,864 sectors = 32.0 GB
            [0x00, 0x80, 0x00, 0x00], // 32 KiB clusters
            cid,
            [0xff, 0]
        );
        check('sd_info fixture is 30 bytes', sd.length, 30);
        const si = Wire.decodeSdInfo(Uint8Array.from([sd.length + 2, 0x00, 0xcd].concat(sd)));
        check(
            'sd_info mounted/cid/csd',
            [si.mounted, si.cidValid, si.csdValid].join(','),
            'true,true,true'
        );
        check(
            'sd_info manufacturer + name',
            [si.manufacturer, si.oid, si.pnm, si.prv].join('|'),
            'SanDisk|SD|SC32G|8.0'
        );
        check(
            'sd_info serial + date',
            [si.psnHex, si.mdtYear, si.mdtMonth].join(','),
            '1234abcd,2023,5'
        );
        check(
            'sd_info geometry',
            [
                si.cardTypeName,
                si.fatTypeName,
                si.capacityGB,
                si.bytesPerCluster,
                si.sectorsPerCluster
            ].join(','),
            'SDHC/SDXC,FAT32,32,32768,64'
        );
        check(
            'sd_info label',
            si.label,
            'SanDisk SC32G 8.0 sn 1234abcd (2023-05) 32 GB SDHC/SDXC FAT32 32 KiB clusters'
        );
        const none = sd.slice();
        none[1] = 0;
        const sn = Wire.decodeSdInfo(Uint8Array.from([none.length + 2, 0x01, 0xcd].concat(none)));
        check(
            'sd_info status 1 (no card) still decodes',
            [sn && sn.mounted, sn && sn.label].join(','),
            'false,no card'
        );
        checkBool(
            'sd_info short payload → null',
            Wire.decodeSdInfo(Uint8Array.from([5, 0x00, 0xcd, 1, 0, 0])) === null
        );
        check(
            'sd_info diag byte 0 → no diag',
            [si.sdDiag, si.legacySeek, si.noSameIndexSkip].join(','),
            '0,false,false'
        );
        const dg = sd.slice();
        dg[29] = 0x03;
        const sdg = Wire.decodeSdInfo(Uint8Array.from([dg.length + 2, 0x00, 0xcd].concat(dg)));
        check(
            'sd_info diag byte 3 decodes + label suffix',
            [
                sdg.legacySeek,
                sdg.noSameIndexSkip,
                sdg.label.endsWith('[diag legacy-seek no-skip]')
            ].join(','),
            'true,true,true'
        );
        checkBytes('encodeSetSdDiag(1)', Wire.encodeSetSdDiag(1), '02 ce 01');
        checkBytes(
            'encodeSetSdDiag(legacy|noskip)',
            Wire.encodeSetSdDiag(Wire.SD_DIAG_LEGACY_SEEK | Wire.SD_DIAG_NO_SAME_INDEX_SKIP),
            '02 ce 03'
        );
        checkThrows('encodeSetSdDiag rejects reserved bits', () => Wire.encodeSetSdDiag(4));
    }
    check(
        'ISR names 4–7 (usb/sdhc/lpspi/pit)',
        Wire.HEALTH_ISR_NAMES.slice(4).join(','),
        'usb,sdhc,lpspi,pit'
    );
    check('branch truncated to 24', v.branch, 'feat/controller-health-2');
    check('dirty flag', v.dirty, true);
    check('debug flag', v.debug, false);
    check('label', v.label, '06a6f25* 2x10 2026-09-12 feat/controller-health-2');
    checkBool(
        'status!=0 → null',
        Wire.decodeFirmwareVersion(
            Uint8Array.from([payload.length + 2, 0x01, 0xcb].concat(payload))
        ) === null
    );
    checkBool(
        'short → null',
        Wire.decodeFirmwareVersion(Uint8Array.from([5, 0x00, 0xcb, 1, 2, 10])) === null
    );
}
// GET_HEALTH ver 2 tail (fw fb11681): 89 B — ISR breadcrumb + watchdog PC capture.
{
    const u32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
    const base = new Array(66).fill(0);
    base[0] = 2; // ver
    base[55] = 0x70; // prev_breadcrumb_arg
    const tail = [3].concat(
        u32(123456),
        u32(0x6000abcd),
        u32(0x60001235),
        [0x0f],
        [0],
        u32(42),
        u32(9999)
    );
    const payload = base.concat(tail);
    check('v2 payload is 89 B', payload.length, Wire.HEALTH_PAYLOAD_BYTES_V2);
    const h = Wire.decodeHealth(Uint8Array.from([payload.length + 2, 0x00, 0xca].concat(payload)));
    check('prev ISR = watchdog', h.prevIsrLastName, 'watchdog');
    check('prev ISR count', h.prevIsrCount, 123456);
    check('captured PC hex', h.prevWdogPcHex, '0x6000abcd');
    check(
        'wdog flags decoded',
        [
            h.wdogArmed,
            h.prevResetWasWatchdog,
            h.prevPcCaptured,
            h.wdogCompiledIn,
            h.wdogSuspended
        ].join(),
        'true,true,true,true,false'
    );
    check('kicks', h.wdogKicks, 9999);
    check(
        'sub-op names',
        [Wire.HEALTH_BREADCRUMB_OPS[6], Wire.HEALTH_BREADCRUMB_OPS[9]].join(),
        'cmd_disarm_timer,cmd_respond'
    );
    const v3 = payload.concat(u32(0x2520), u32(0x36e0));
    check('v3 payload is 97 B', v3.length, Wire.HEALTH_PAYLOAD_BYTES_V3);
    const h3 = Wire.decodeHealth(Uint8Array.from([v3.length + 2, 0x00, 0xca].concat(v3)));
    check('v3 CS at boot', h3.wdogCsBootHex, '0x2520');
    check(
        'v3 hardware EN/INT/UPDATE/RCS/CMD32',
        [h3.wdogHwEnabled, h3.wdogHwInt, h3.wdogHwUpdate, h3.wdogHwRcs, h3.wdogHwCmd32].join(),
        'true,true,true,true,true'
    );
    check('v2 payload has no v3 fields', h.wdogCsNow, undefined);
    const v4 = v3.concat(u32(500), u32(1000), [0x10]);
    check('v4 payload is 106 B', v4.length, Wire.HEALTH_PAYLOAD_BYTES_V4);
    const h4 = Wire.decodeHealth(Uint8Array.from([v4.length + 2, 0x00, 0xca].concat(v4)));
    check('v4 timeout seconds', h4.wdogTimeoutS, 2);
    check('v4 verify bits', [h4.wdogVerifyRcsTimeout, h4.wdogVerifyKeyRetry].join(), 'false,true');
    const u16b = (v) => [v & 0xff, (v >> 8) & 0xff];
    const v5 = v4.concat(u16b(16), u16b(0), u16b(1), u16b(7));
    check('v5 payload is 114 B', v5.length, Wire.HEALTH_PAYLOAD_BYTES_V5);
    const h5 = Wire.decodeHealth(Uint8Array.from([v5.length + 2, 0x00, 0xca].concat(v5)));
    check(
        'v5 CNT diagnostics',
        [h5.wdogCntBeforeMax, h5.wdogCntAfterMin, h5.wdogCntAfterMax, h5.wdogCntNow].join(),
        '16,0,1,7'
    );
    // ver 6: CPU load estimate (fw src/Health.h). 26 B at fixed offsets 114..139.
    check('v5 reply has no load (older firmware shows nothing, not zeros)', h5.load, undefined);
    const tail6 = [].concat(
        u16b(137), // busy
        u16b(612), // busy max since boot
        u16b(41), // isr
        u16b(9),
        u16b(20),
        u16b(95),
        u16b(11),
        u16b(2), // input, commands, display, background, output
        u32(70123), // loops/s (> 16 bit)
        u16b(1004), // window ms
        u16b(3600), // windows
        u16b(1) // dropped
    );
    const v6 = v5.concat(tail6);
    v6[0] = 6;
    check('v6 payload is 140 B', v6.length, Wire.HEALTH_PAYLOAD_BYTES_V6);
    const h6 = Wire.decodeHealth(Uint8Array.from([v6.length + 2, 0x00, 0xca].concat(v6)));
    check(
        'v6 load fields',
        JSON.stringify(h6.load),
        JSON.stringify({
            busyPermille: 137,
            busyPermilleMax: 612,
            isrPermille: 41,
            sectionPermille: { input: 9, commands: 20, display: 95, background: 11, output: 2 },
            loopsPerS: 70123,
            windowMs: 1004,
            windows: 3600,
            windowsDropped: 1
        })
    );
    check('v6 keeps the v5 fields where they were', h6.wdogCntNow, 7);
    check(
        'section names in wire order',
        Wire.HEALTH_LOAD_SECTIONS.join(),
        Object.keys(h6.load.sectionPermille).join()
    );
    const short6 = v6.slice(0, 139);
    check(
        'ver 6 but one byte short → no load',
        Wire.decodeHealth(Uint8Array.from([short6.length + 2, 0x00, 0xca].concat(short6))).load,
        undefined
    );
    const long5 = v6.slice();
    long5[0] = 5;
    check(
        '140 B but ver 5 → no load (the version byte is the gate)',
        Wire.decodeHealth(Uint8Array.from([long5.length + 2, 0x00, 0xca].concat(long5))).load,
        undefined
    );
    const v7 = v6.concat([1, 2, 3, 4]);
    v7[0] = 7;
    check(
        'a later, longer version still decodes the load',
        Wire.decodeHealth(Uint8Array.from([v7.length + 2, 0x00, 0xca].concat(v7))).load
            .busyPermille,
        137
    );
    const h66 = Wire.decodeHealth(Uint8Array.from([66 + 2, 0x00, 0xca].concat(base)));
    check('66 B payload has no v2 fields', h66.wdogFlags, undefined);
}
// GET_CRASHREPORT 0xCC: PJRC arm_fault_info_struct passthrough.
{
    check('encodeGetCrashReport', Array.from(Wire.encodeGetCrashReport()).join(), '1,204');
    const u32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
    const rec = [].concat(
        u32(11), // len in WORDS (sizeof(arm_fault_info_struct)/4)
        u32(3),
        u32(0x00008200),
        u32(0x40000000),
        u32(0),
        u32(0x2027f000),
        u32(0x60001234),
        u32(0x21000000),
        [0, 0, 0x48, 0x42],
        u32(1789242267),
        u32(0xdeadbeef)
    );
    const payload = rec.concat(new Array(128 - rec.length).fill(0));
    payload[0x40] = 1;
    payload[0x44] = 7;
    const c = Wire.decodeCrashReport(
        Uint8Array.from([payload.length + 2, 0x00, 0xcc].concat(payload))
    );
    check('fault present', c.present, true);
    check('fault name', c.faultName, 'HardFault');
    check('bfar', c.bfar, 0x2027f000);
    check('return address', c.retAddrHex, '0x60001234');
    checkBool('temperature decoded (~50 °C)', Math.abs(c.tempC - 50) < 0.01, c.tempC);
    check(
        'pjrc breadcrumb mask + first word',
        [c.pjrcBreadcrumbMask, c.pjrcBreadcrumbs[0]].join(),
        '1,7'
    );
    const empty = Wire.decodeCrashReport(
        Uint8Array.from([130, 0x00, 0xcc].concat(new Array(128).fill(0)))
    );
    check('empty record → present=false', empty.present, false);
}
// Capability bit 7 = health.
{
    const ci = Uint8Array.from([0x04, 0x00, 0xc2, 0x02, 0xa3]);
    const d = Wire.decodeControllerInfo(ci);
    checkBool('capability bit 7 → health', d.capabilities.includes('health'));
    checkBool('bit 5 io_ext still decoded alongside', d.capabilities.includes('io_ext'));
}

// LAB-160: 0x8F formats the whole card — one shared, generous timeout (not the old 30 s).
{
    checkBytes('purge-memory frame', Wire.encodePurgeMemory(), '01 8f');
    check('PURGE_MEMORY_TIMEOUT_MS exported (120 s)', Wire.PURGE_MEMORY_TIMEOUT_MS, 120000);
    const fs = require('fs');
    const path = require('path');
    for (const page of ['arena_studio.html', 'arena_console.html']) {
        const html = fs.readFileSync(path.join(__dirname, '..', page), 'utf8');
        checkBool(
            page + ': 0x8F uses the shared timeout',
            html.includes('Wire.PURGE_MEMORY_TIMEOUT_MS') &&
                !/encodePurgeMemory\(\)[\s\S]{0,200}timeoutMs: 30000/.test(html)
        );
    }
}

// Panel inventory (fw #59, g6_03 § 0xD_): 0xC2 feature bitmap after the MAC,
// 0xD0/0xD1 encoders, the 18-byte 0xD1 page header with scan_id at [17].
console.log('\n=== panel inventory (0xC2 features, 0xD0 / 0xD1) ===');
{
    // 0xC2 with MAC + feature bitmap [4, 01 00 00 00] → panel_inventory; cap 0xA3.
    const ciFeat = Uint8Array.from([
        0x0f, 0x00, 0xc2, 0x02, 0xa3, 0x04, 0xe9, 0xe5, 0xab, 0xcd, 0x12, 0x04, 0x01, 0x00, 0x00,
        0x00
    ]);
    const fi = Wire.decodeControllerInfo(ciFeat);
    check('feature bitmap parsed', fi.featureBits, 1);
    check('feature names', fi.features.join(','), 'panel_inventory');
    check(
        'caps with health (0xA3)',
        fi.capabilities.join(','),
        'g6_mode,v2_local_storage,io_ext,health'
    );
    check('mac still parsed with features', fi.mac, '04:E9:E5:AB:CD:12');
    // qwiic_i2c = bit 1; ai_cal = capability bit 6 (0xE3 with #47 merged).
    const fq = Wire.decodeControllerInfo(
        Uint8Array.from([
            0x0f, 0x00, 0xc2, 0x02, 0xe3, 1, 2, 3, 4, 5, 6, 0x04, 0x02, 0x00, 0x00, 0x00
        ])
    );
    check('qwiic_i2c feature', fq.features.join(','), 'qwiic_i2c');
    check(
        'ai_cal capability (0xE3)',
        fq.capabilities.join(','),
        'g6_mode,v2_local_storage,io_ext,ai_cal,health'
    );
    // No bitmap (8-byte payload) → featureBits null, features []; truncated bitmap → same.
    const f8 = Wire.decodeControllerInfo(
        Uint8Array.from([0x0a, 0x00, 0xc2, 0x02, 0xa3, 1, 2, 3, 4, 5, 6])
    );
    checkBool('no bitmap → featureBits null', f8.featureBits === null && f8.features.length === 0);
    const ft = Wire.decodeControllerInfo(
        Uint8Array.from([0x0c, 0x00, 0xc2, 0x02, 0xa3, 1, 2, 3, 4, 5, 6, 0x04, 0x01])
    );
    checkBool(
        'truncated bitmap → no features',
        ft.featureBits === null && ft.features.length === 0
    );
    check(
        'FEATURE_BITS exported',
        Wire.FEATURE_BITS.map(([, n]) => n).join(','),
        'panel_inventory,qwiic_i2c,ai_sampler,panel_reply_check,mode4_input,psram_duty,panel_diag,ai_cal_short_span,panel_tail,dio34_pwm,boot_scan_flag,pattern_block_read'
    );
    // Feature bit 12 (boot_scan_flag): the second bitmap byte, 0x10.
    const fb = Wire.decodeControllerInfo(
        Uint8Array.from([0x0d, 0x00, 0xc2, 0x02, 0xa3, 1, 2, 3, 4, 5, 6, 0x02, 0x01, 0x10])
    );
    check(
        'feature bit 12 → boot_scan_flag',
        fb.features.join(','),
        'panel_inventory,boot_scan_flag'
    );
    checkBool('feature bit 12 in featureBits', fb.featureBits === 0x1001);

    checkBytes('panel-inventory-scan presence', Wire.encodePanelInventoryScan(0), '02 d0 00');
    checkBytes('panel-inventory-scan fingerprints', Wire.encodePanelInventoryScan(1), '02 d0 01');
    checkThrows('panel-inventory-scan rejects action 2', () => Wire.encodePanelInventoryScan(2));
    checkBytes('get-panel-inventory default', Wire.encodeGetPanelInventory(), '01 d1');
    checkBytes('get-panel-inventory first=32', Wire.encodeGetPanelInventory(32), '02 d1 20');
    checkThrows('get-panel-inventory rejects 256', () => Wire.encodeGetPanelInventory(256));

    // A 3-panel page (panel_count 3, so one page): flags 0x13 = presence_valid |
    // fp_valid | fp_prefix, first 0, n 3, ref_crc 0, fp_len 65536, age 1234 ms,
    // scan_id 7; panels: 5 (no ref) crc 0x9BE0D3C7, absent, 6 (no ISP).
    const page = Uint8Array.from([
        0x23,
        0x00,
        0xd1, // len 35 (status + echo + 33 payload), status 0, echo
        0x01,
        0x03,
        0x13,
        0x00,
        0x03, // version, count, flags, first, n
        0x00,
        0x00,
        0x00,
        0x00, // ref_crc32
        0x00,
        0x00,
        0x01,
        0x00, // fp_len 65536
        0xd2,
        0x04,
        0x00,
        0x00, // age_ms 1234
        0x07, // scan_id
        0x05,
        0xc7,
        0xd3,
        0xe0,
        0x9b, // panel 1: fw_no_reference, crc 0x9BE0D3C7
        0x01,
        0x00,
        0x00,
        0x00,
        0x00, // panel 2: absent
        0x06,
        0x00,
        0x00,
        0x00,
        0x00 // panel 3: fw_failed
    ]);
    const pi = Wire.decodePanelInventory(page);
    checkBool('decodePanelInventory parses', !!pi);
    check('inventory panelCount', pi.panelCount, 3);
    check('inventory flags', pi.flagNames.join(','), 'PRESENCE_VALID,FP_VALID,FP_PREFIX');
    {
        // flags 0x24: the boot scan has not run yet and a fingerprint sweep is running.
        const boot = Uint8Array.from(page);
        boot[5] = 0x24; // [len, status, echo, version, panel_count, flags, …]
        check(
            'inventory flags: BOOT_SCAN_PENDING named',
            Wire.decodePanelInventory(boot).flagNames.join(','),
            'FP_IN_PROGRESS,BOOT_SCAN_PENDING'
        );
        check('BOOT_SCAN_PENDING is 0x20', Wire.PANEL_INVENTORY_FLAGS.BOOT_SCAN_PENDING, 0x20);
    }
    check('inventory fpLen', pi.fpLen, 65536);
    check('inventory ageMs', pi.ageMs, 1234);
    check('inventory scanId', pi.scanId, 7);
    check(
        'inventory entry panel numbers (1-based)',
        pi.entries.map((e) => e.panel).join(','),
        '1,2,3'
    );
    check(
        'inventory entry statuses',
        pi.entries.map((e) => e.statusName).join(','),
        'fw_no_reference,absent,fw_failed'
    );
    check('inventory crc32 LE', pi.entries[0].crc32, 0x9be0d3c7);
    // 0xD0 replies carry the same payload under its own echo byte.
    const scanReply = Uint8Array.from(page);
    scanReply[2] = 0xd0;
    checkBool(
        'decodePanelInventory accepts the 0xD0 echo',
        Wire.decodePanelInventory(scanReply).scanId === 7
    );
    // Past the end: n = 0, 18-byte header only.
    const empty = Uint8Array.from([
        0x14, 0x00, 0xd1, 1, 3, 0x13, 3, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 7
    ]);
    check(
        'inventory past-end page has no entries',
        Wire.decodePanelInventory(empty).entries.length,
        0
    );
    // Length mismatch (17-byte pre-scan_id header) and error status → null.
    checkBool(
        'inventory rejects a short header',
        Wire.decodePanelInventory(page.slice(0, 20)) === null
    );
    checkBool(
        'inventory rejects status!=0',
        Wire.decodePanelInventory(Uint8Array.from([0x04, 0x0a, 0xd0, 0x53, 0x74])) === null
    );
    check('OPCODES.PANEL_INVENTORY_SCAN', Wire.OPCODES.PANEL_INVENTORY_SCAN, 0xd0);
    check('OPCODES.GET_PANEL_INVENTORY', Wire.OPCODES.GET_PANEL_INVENTORY, 0xd1);
}

console.log('\n=== Qwiic I2C bridge (0xB0 / 0xB1) — LAB-214 ===');
{
    // Byte vectors identical to the firmware repo's tests/qwiic_sensors.py i2c_xfer framing:
    // params = [addr, wlen, *w, rlen] → frame [len(params)+1, 0xB1, *params].
    checkBytes('encodeGetI2cScan', Wire.encodeGetI2cScan(), '01 b0');
    checkBytes('I2C probe (ACK only)', Wire.encodeI2cTransfer(0x44, [], 0), '04 b1 44 00 00');
    checkBytes(
        'SHT4x measure-high write leg',
        Wire.encodeI2cTransfer(0x44, [0xfd], 0),
        '05 b1 44 01 fd 00'
    );
    checkBytes(
        'SHT4x read leg (plain 6-byte read)',
        Wire.encodeI2cTransfer(0x44, [], 6),
        '04 b1 44 00 06'
    );
    checkBytes(
        'TSL2591 ID read (CMD|0x12)',
        Wire.encodeI2cTransfer(0x29, [0xb2], 1),
        '05 b1 29 01 b2 01'
    );
    checkBytes(
        'PCA9685 LED0 write (4 bytes)',
        Wire.encodeI2cTransfer(0x40, [0x06, 0, 0, 0x33, 0x01], 0),
        '09 b1 40 05 06 00 00 33 01 00'
    );
    checkBytes('rlen default 0', Wire.encodeI2cTransfer(0x10, [0x07]), '05 b1 10 01 07 00');
    checkThrows('addr 0x80 rejected', () => Wire.encodeI2cTransfer(0x80, [], 0));
    checkThrows('rlen 65 rejected', () => Wire.encodeI2cTransfer(0x10, [], 65));
    checkThrows('write byte 256 rejected', () => Wire.encodeI2cTransfer(0x10, [256], 0));
    checkThrows('write > 64 bytes rejected', () =>
        Wire.encodeI2cTransfer(0x10, new Array(65).fill(0), 0)
    );

    const scan = Wire.decodeI2cScan(Uint8Array.from([7, 0, 0xb0, 4, 0x10, 0x29, 0x39, 0x44]));
    checkBool('decodeI2cScan ok', scan && scan.ok && scan.addresses.join(',') === '16,41,57,68');
    const empty = Wire.decodeI2cScan(Uint8Array.from([3, 0, 0xb0, 0]));
    checkBool('decodeI2cScan empty bus', empty && empty.ok && empty.addresses.length === 0);
    check(
        'decodeI2cScan count/payload mismatch → null',
        Wire.decodeI2cScan(Uint8Array.from([4, 0, 0xb0, 3, 0x10])),
        null
    );
    const noJackMsg = 'No Qwiic jack on this hardware variant';
    const noJack = Wire.decodeI2cScan(
        Uint8Array.from([2 + noJackMsg.length, 1, 0xb0, ...Buffer.from(noJackMsg)])
    );
    checkBool(
        'decodeI2cScan no-jack variant',
        noJack && !noJack.ok && noJack.noJack && noJack.message === noJackMsg
    );
    const busErr = Wire.decodeI2cScan(Uint8Array.from([4, 4, 0xb0, 0x45, 0x52]));
    checkBool(
        'decodeI2cScan status 4 → bus error text',
        busErr && busErr.statusText === 'bus error/timeout' && !busErr.noJack
    );

    const xfer = Wire.decodeI2cTransfer(Uint8Array.from([3, 0, 0xb1, 0x50]));
    checkBool(
        'decodeI2cTransfer data',
        xfer && xfer.ok && xfer.data.length === 1 && xfer.data[0] === 0x50
    );
    const nack = Wire.decodeI2cTransfer(
        Uint8Array.from([2 + 16, 2, 0xb1, ...Buffer.from('I2C address NACK')])
    );
    checkBool(
        'decodeI2cTransfer address NACK',
        nack &&
            !nack.ok &&
            nack.status === 2 &&
            nack.statusText === 'address NACK' &&
            nack.data.length === 0
    );
    check(
        'decodeI2cTransfer short frame → null',
        Wire.decodeI2cTransfer(Uint8Array.from([5, 0, 0xb1])),
        null
    );
    check('OPCODES.GET_I2C_SCAN', Wire.OPCODES.GET_I2C_SCAN, 0xb0);
    check('OPCODES.I2C_TRANSFER', Wire.OPCODES.I2C_TRANSFER, 0xb1);
    check('I2C_READ_MAX', Wire.I2C_READ_MAX, 64);
}

console.log('\n=== Digital IO 3/4 pair: SET_DIO34 0xAE / GET_DIO34 0xAF (fw src/DioPair.h) ===');
{
    check('OPCODES.SET_DIO34', Wire.OPCODES.SET_DIO34, 0xae);
    check('OPCODES.GET_DIO34', Wire.OPCODES.GET_DIO34, 0xaf);
    checkBytes('encodeGetDio34', Wire.encodeGetDio34(), '01 af');
    checkBytes('inputs, no logging', Wire.encodeSetDio34('inputs'), '03 ae 00 00');
    checkBytes('inputs, port 3 both', Wire.encodeSetDio34('inputs', 'both', 'off'), '03 ae 00 03');
    checkBytes(
        'inputs, port 3 both + port 4 rising (edges bits 1:0 / 3:2)',
        Wire.encodeSetDio34('inputs', 'both', 'rising'),
        '03 ae 00 07'
    );
    checkBytes(
        'inputs, port 4 falling only',
        Wire.encodeSetDio34(0, 'off', 'falling'),
        '03 ae 00 08'
    );
    checkBytes('numeric edge codes', Wire.encodeSetDio34(0, 1, 2), '03 ae 00 09');
    checkBytes('outputs', Wire.encodeSetDio34('outputs'), '03 ae 01 00');
    checkBytes('outputs (numeric, edges off)', Wire.encodeSetDio34(1, 'off', 0), '03 ae 01 00');
    check('packDio34Edges(falling, both)', Wire.packDio34Edges('falling', 'both'), 0x0e);
    checkThrows('outputs with edge logging is refused (firmware refuses it too)', () =>
        Wire.encodeSetDio34('outputs', 'rising', 'off')
    );
    checkThrows('mode 2 throws', () => Wire.encodeSetDio34(2));
    checkThrows('unknown mode name throws', () => Wire.encodeSetDio34('input'));
    checkThrows('unknown edge name throws', () => Wire.encodeSetDio34('inputs', 'change'));
    checkThrows('edge code 4 throws (bits 7:4 are reserved)', () => Wire.encodeSetDio34(0, 4, 0));
    check('edge vocabulary', Wire.DIO34_EDGE_NAMES.join(','), 'off,rising,falling,both');

    // GET_DIO34 reply: flags · mode · edges · level3 · level4 · overflow_episodes u16 LE
    const reply = (payload) => Uint8Array.from([payload.length + 2, 0x00, 0xaf].concat(payload));
    const a = Wire.decodeDio34(reply([0x03, 0, 0x07, 1, 0, 0x34, 0x12]));
    check(
        'decode: inputs, recording, port 3 both / port 4 rising',
        [a.present, a.recording, a.mode, a.edge3, a.edge4, a.level3, a.level4].join(','),
        'true,true,inputs,both,rising,1,0'
    );
    check('decode: overflow episodes u16 LE', a.overflowEpisodes, 0x1234);
    check('decode: reserved trigger bits are 0', a.reservedEdgeBits, 0);
    const b = Wire.decodeDio34(reply([0x01, 1, 0x00, 0, 1, 0, 0]));
    check(
        'decode: outputs, edges not recorded (telemetry events off)',
        [b.present, b.recording, b.mode, b.edge3, b.edge4, b.level3, b.level4].join(','),
        'true,false,outputs,off,off,0,1'
    );
    const c = Wire.decodeDio34(reply([0x00, 0, 0, 0, 0, 0, 0]));
    check('decode: a board build without the ports → present false', c.present, false);
    check('decode: short reply → null', Wire.decodeDio34(reply([1, 0, 0, 0, 0, 0])), null);
    check(
        'decode: error status → null',
        Wire.decodeDio34(Uint8Array.from([9, 0x01, 0xaf, 1, 0, 0, 0, 0, 0, 0])),
        null
    );
    check('DIO34_PAYLOAD_BYTES', Wire.DIO34_PAYLOAD_BYTES, 7);

    // Capability: GET_FIRMWARE_VERSION flags bit 7 is the ONLY gate for 0xAE / 0xAF.
    const pad = (s, n) => (s + ' '.repeat(n)).slice(0, n);
    const bytes = (s) => Array.from(s).map((ch) => ch.charCodeAt(0));
    const fv = (flags) => {
        const p = [1, 3, 10, flags].concat(
            bytes(pad('b5a5fb8', 8)),
            bytes('2026-12-11'),
            bytes(pad('feat/dio34-edge-events', 24))
        );
        return Wire.decodeFirmwareVersion(Uint8Array.from([p.length + 2, 0x00, 0xcb].concat(p)));
    };
    check('0xCB flags bit 7 set → dio34', fv(0xfc).dio34, true);
    check('0xCB flags 0x7c (every older bit) → no dio34', fv(0x7c).dio34, false);
    check('bit 7 does not disturb the other flags', fv(0x80).telemetry, false);
}

// ---- Active panel rows (GET_ACTIVE_ROWS / SET_ACTIVE_ROWS, fw src/ArenaRows.h) ----
console.log('\n=== Active panel rows ===');
{
    const G = Wire.OPCODES.GET_ACTIVE_ROWS;
    const S = Wire.OPCODES.SET_ACTIVE_ROWS;
    const hx = (n) => n.toString(16).padStart(2, '0');
    check('opcodes are 0xD2 / 0xD3 (0xD0 / 0xD1 are panel inventory)', [G, S].join(','), '210,211');
    check(
        'no opcode number is used twice',
        new Set(Object.values(Wire.OPCODES)).size,
        Object.values(Wire.OPCODES).length
    );
    checkBytes('encodeGetActiveRows', Wire.encodeGetActiveRows(), '01 ' + hx(G));
    checkBytes('encodeSetActiveRows(3)', Wire.encodeSetActiveRows(3), '02 ' + hx(S) + ' 03');
    checkBytes(
        'encodeSetActiveRows(0) erases',
        Wire.encodeSetActiveRows(0, 4),
        '02 ' + hx(S) + ' 00'
    );
    checkBytes(
        'rows = build rows is allowed',
        Wire.encodeSetActiveRows(4, 4),
        '02 ' + hx(S) + ' 04'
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
        'rows above the build rows refused',
        throws(() => Wire.encodeSetActiveRows(5, 4)),
        true
    );
    check(
        'negative rows refused',
        throws(() => Wire.encodeSetActiveRows(-1)),
        true
    );
    check(
        'non-integer rows refused',
        throws(() => Wire.encodeSetActiveRows(2.5)),
        true
    );
    check(
        'missing rows refused',
        throws(() => Wire.encodeSetActiveRows()),
        true
    );
    const reply = (cmd, status, p) => Uint8Array.from([p.length + 2, status, cmd].concat(p));
    const st = Wire.decodeActiveRows(reply(G, 0, [3, 4, 10, 1]));
    check(
        'decode [3,4,10,1]',
        [st.rows, st.buildRows, st.cols, st.source, st.sourceName, st.stored].join(','),
        '3,4,10,1,stored,true'
    );
    check(
        'source 0 = default',
        Wire.decodeActiveRows(reply(S, 0, [4, 4, 10, 0])).sourceName,
        'default'
    );
    check(
        'source 2 = damaged',
        Wire.decodeActiveRows(reply(G, 0, [4, 4, 10, 2])).sourceName,
        'damaged'
    );
    check(
        'source 2 is not "stored"',
        Wire.decodeActiveRows(reply(G, 0, [4, 4, 10, 2])).stored,
        false
    );
    check('error status → null', Wire.decodeActiveRows(reply(S, 10, [3, 4, 10, 1])), null);
    check('short payload → null', Wire.decodeActiveRows(reply(G, 0, [3, 4, 10])), null);
    check(
        'active rows above build rows → null',
        Wire.decodeActiveRows(reply(G, 0, [5, 4, 10, 1])),
        null
    );
    check('zero active rows → null', Wire.decodeActiveRows(reply(G, 0, [0, 4, 10, 0])), null);
    // The gate: GET_FIRMWARE_VERSION ver >= 2.
    const pad = (t, n) => (t + ' '.repeat(n)).slice(0, n);
    const bytes = (t) => Array.from(t).map((ch) => ch.charCodeAt(0));
    const fv = (ver, rows) => {
        const p = [ver, rows, 10, 0xfc].concat(
            bytes(pad('76112b6', 8)),
            bytes('2026-12-11'),
            bytes(pad('feat/runtime-rows', 24))
        );
        return Wire.decodeFirmwareVersion(Uint8Array.from([p.length + 2, 0x00, 0xcb].concat(p)));
    };
    check('0xCB ver 1 → no row setting', fv(1, 4).rowsSetting, false);
    check('0xCB ver 2 → row setting', fv(2, 3).rowsSetting, true);
    check('0xCB ver 2 rows = the active rows', fv(2, 3).arena, '3x10');
    check('a later ver keeps the gate open', fv(3, 4).rowsSetting, true);
    check(
        'both encoders exported',
        typeof Wire.encodeGetActiveRows + typeof Wire.decodeActiveRows,
        'functionfunction'
    );
}

console.log('\n=== analog-in calibration v2 + sampler + Mode 4 loop input ===');
{
    const hx = (n) => n.toString(16).padStart(2, '0');
    const reply = (op, status, payload) =>
        Uint8Array.from([payload.length + 2, status, op].concat(payload));
    const u16 = (v) => [v & 0xff, (v >> 8) & 0xff];
    const u32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
    const J = (v) => JSON.stringify(v);
    check(
        'no opcode number is used twice (with the analog-in block)',
        new Set(Object.values(Wire.OPCODES)).size,
        Object.values(Wire.OPCODES).length
    );
    check(
        'calibration opcodes 0xA5 / 0xA6 / 0xA7',
        [Wire.OPCODES.GET_ANALOG_IN_RAW, Wire.OPCODES.SET_ANALOG_CAL, Wire.OPCODES.GET_ANALOG_CAL]
            .map(hx)
            .join(','),
        'a5,a6,a7'
    );
    // --- calibration ---
    checkBytes('get-analog-in-raw', Wire.encodeGetAnalogInRaw(), '01 a5');
    checkBytes('get-analog-cal', Wire.encodeGetAnalogCal(), '01 a7');
    checkBytes(
        'sample A at -5000 mV',
        Wire.encodeAnalogCalSample(1, 'A', -5000),
        '05 a6 01 00 78 ec'
    );
    checkBytes(
        'sample B at +5000 mV',
        Wire.encodeAnalogCalSample(2, 'b', 5000),
        '05 a6 02 01 88 13'
    );
    checkBytes('deadband 25 mV', Wire.encodeAnalogCalDeadband(1, 25), '05 a6 01 02 19 00');
    checkBytes(
        'commit with unix time',
        Wire.encodeAnalogCalCommit(2, 0x675a1234),
        '07 a6 02 03 34 12 5a 67'
    );
    checkBytes(
        'commit with method 3 (Analog Out, commanded values)',
        Wire.encodeAnalogCalCommit(1, 0x675a1234, Wire.ANALOG_CAL_METHODS.aoCommanded),
        '08 a6 01 03 34 12 5a 67 03'
    );
    checkThrows('method 0 refused', () => Wire.encodeAnalogCalCommit(1, 0, 0));
    checkThrows('method 4 refused', () => Wire.encodeAnalogCalCommit(1, 0, 4));
    check('methods', J(Wire.ANALOG_CAL_METHODS), J({ driven: 1, aoMeter: 2, aoCommanded: 3 }));
    checkBytes('discard', Wire.encodeAnalogCalDiscard(1), '03 a6 01 04');
    checkBytes('clear', Wire.encodeAnalogCalClear(2), '03 a6 02 ff');
    checkThrows('channel 0 refused', () => Wire.encodeAnalogCalDiscard(0));
    checkThrows('channel 3 refused', () => Wire.encodeAnalogCalClear(3));
    checkThrows('point C refused', () => Wire.encodeAnalogCalSample(1, 'C', 0));
    checkThrows('mV outside int16 refused', () => Wire.encodeAnalogCalSample(1, 'A', 40000));
    checkThrows('negative unix time refused', () => Wire.encodeAnalogCalCommit(1, -1));
    check(
        'decodeAnalogInRaw',
        J(Wire.decodeAnalogInRaw(reply(0xa5, 0, [].concat(u16(2048), u16(4095))))),
        J({ raw1: 2048, raw2: 4095 })
    );
    check('decodeAnalogInRaw short → null', Wire.decodeAnalogInRaw(reply(0xa5, 0, [1, 2])), null);
    check(
        'decodeAnalogCalSample (counts x16)',
        J(
            Wire.decodeAnalogCalSample(
                reply(
                    0xa6,
                    0,
                    [1, 1].concat(u16(2048 * 16 + 8), u16(12), u16(2046), u16(2051), u16(200))
                )
            )
        ),
        J({ channel: 1, point: 'B', mean: 2048.5, sd: 0.75, min: 2046, max: 2051, n: 200 })
    );
    check(
        'a record is not a sample reply',
        Wire.decodeAnalogCalSample(reply(0xa6, 0, new Array(34).fill(0))),
        null
    );
    const chan = (valid, ra, ma, rb, mb, db, t) =>
        [valid].concat(u16(ra), u16(ma & 0xffff), u16(rb), u16(mb & 0xffff), u16(db), u32(t));
    const recBytes = (ver, flags) =>
        [ver, 12, 1, flags].concat(
            chan(1, 400 * 16, -5000, 3700 * 16 + 4, 5000, 25, 1765000000),
            chan(0, 0, 0, 0, 0, 0, 0)
        );
    const cal = Wire.decodeAnalogCal(reply(0xa7, 0, recBytes(2, 0x01 | 0x08 | 0x20)));
    check('record is 34 B', recBytes(2, 0).length, Wire.ANALOG_CAL_PAYLOAD_BYTES);
    check(
        'decodeAnalogCal header',
        J([cal.version, cal.adcBits, cal.source, cal.sdCopyWritten, cal.oneGoodCopy]),
        J([2, 12, 1, true, true])
    );
    check(
        'decodeAnalogCal channel 1',
        J(cal.channels[0]),
        J({
            valid: true,
            method: 1,
            rawA: 400,
            mvA: -5000,
            rawB: 3700.25,
            mvB: 5000,
            deadbandMv: 25,
            unixTime: 1765000000,
            heldA: false,
            heldB: false
        })
    );
    check(
        'channel 2: not valid, point A held (flags bit 3)',
        J([cal.channels[1].valid, cal.channels[1].heldA, cal.channels[1].heldB]),
        J([false, true, false])
    );
    check(
        'ch1 held bits are flags bits 1-2',
        J(
            ((c) => [c.heldA, c.heldB])(
                Wire.decodeAnalogCal(reply(0xa7, 0, recBytes(2, 0x04))).channels[0]
            )
        ),
        J([false, true])
    );
    // The valid byte carries the method (ai_cal_short_span firmware): nonzero = calibrated.
    const rec3 = [2, 12, 1, 0].concat(
        chan(3, 2171 * 16, 500, 2999 * 16, 4500, 20, 1765000000),
        chan(0, 0, 0, 0, 0, 0, 0)
    );
    check(
        'method 3 record: valid, method 3',
        J(((c) => [c.valid, c.method])(Wire.decodeAnalogCal(reply(0xa7, 0, rec3)).channels[0])),
        J([true, 3])
    );
    check('version 1 record → null', Wire.decodeAnalogCal(reply(0xa7, 0, recBytes(1, 0))), null);
    check(
        'wrong length → null',
        Wire.decodeAnalogCal(reply(0xa7, 0, recBytes(2, 0).slice(0, 33))),
        null
    );
    check('error status → null', Wire.decodeAnalogCal(reply(0xa7, 1, recBytes(2, 0))), null);
    // --- 0xA4 over-range flags ---
    const a4 = Wire.decodeAnalogIn(reply(0xa4, 0, [0, 0, 0, 0, 0x08 | 0x01]));
    check('0xA4 over-range bits', J([a4.over1, a4.over2, a4.cal1]), J([true, false, true]));
    const a4b = Wire.decodeAnalogIn(reply(0xa4, 0, [0, 0, 0, 0, 0x10]));
    check('0xA4 Analog In 2 over range', J([a4b.over1, a4b.over2]), J([false, true]));
    check(
        '0xA4 without a flags byte: not over range',
        Wire.decodeAnalogIn(reply(0xa4, 0, [0, 0, 0, 0])).over1,
        false
    );
    // --- sampler ---
    // Literal numbers ON PURPOSE (decided 2026-12-13; firmware draft pull 79 was built with
    // 0xB2/0xB3, inside the Qwiic reservation, and has to follow).
    const S = 0x90;
    const G = 0x91;
    check(
        'sampler opcodes 0x90 (set) / 0x91 (get), outside the Qwiic block',
        [Wire.OPCODES.SET_ANALOG_IN_CONFIG, Wire.OPCODES.GET_ANALOG_IN_CONFIG].join(','),
        '144,145'
    );
    checkBytes('sampler off', Wire.encodeSetAnalogInConfig(0), '04 ' + hx(S) + ' 00 00 00');
    checkBytes(
        'both channels, 500 Hz log',
        Wire.encodeSetAnalogInConfig(3, 500),
        '04 ' + hx(S) + ' 03 f4 01'
    );
    checkBytes(
        'object form, Analog In 2 only at 10 Hz',
        Wire.encodeSetAnalogInConfig({ ain2: true }, 10),
        '04 ' + hx(S) + ' 02 0a 00'
    );
    checkBytes('get-analog-in-config', Wire.encodeGetAnalogInConfig(), '01 ' + hx(G));
    checkThrows('mask 4 refused', () => Wire.encodeSetAnalogInConfig(4, 0));
    checkThrows('log rate 20 Hz refused', () => Wire.encodeSetAnalogInConfig(1, 20));
    check('log rates', Wire.AIN_LOG_RATES_HZ.join(','), '0,10,50,100,250,500');
    const cfgBytes = [1, 3].concat(
        u16(1000),
        u16(250),
        [0x03],
        u32(123456),
        u32(2),
        u32(70000),
        u16(41)
    );
    check('sampler reply is 21 B', cfgBytes.length, Wire.AIN_CONFIG_PAYLOAD_BYTES);
    check(
        'decodeAnalogInConfig',
        J(Wire.decodeAnalogInConfig(reply(G, 0, cfgBytes))),
        J({
            version: 1,
            activeMask: 3,
            ain1: true,
            ain2: true,
            sampleHz: 1000,
            logHz: 250,
            flags: 3,
            sampling: true,
            recording: true,
            samples: 123456,
            missed: 2,
            logLost: 70000,
            isrMaxUs: 41
        })
    );
    check(
        'short sampler reply → null',
        Wire.decodeAnalogInConfig(reply(G, 0, cfgBytes.slice(0, 20))),
        null
    );
    check(
        'unknown sampler reply version → null',
        [0, 2, 255]
            .map((v) => Wire.decodeAnalogInConfig(reply(G, 0, [v].concat(cfgBytes.slice(1)))))
            .join(','),
        ',,'
    );
    check('refused sampler set → null', Wire.decodeAnalogInConfig(reply(S, 1, cfgBytes)), null);
    // --- trial params: Mode 4 loop input ---
    const tp = { mode: 4, patternId: 1, frameRate: 0, initPos: 1, gain: -25, duration: 0 };
    const base = Wire.encodeTrialParams(tp);
    const withDuty = Wire.encodeTrialParams(Object.assign({ duty: 50 }, tp));
    const withLoop = Wire.encodeTrialParams(Object.assign({ loopInput: 1 }, tp));
    const both = Wire.encodeTrialParams(Object.assign({ duty: 50, loopInput: 0 }, tp));
    check('no loop input: frame unchanged', base.length, 13);
    check('duty only: 0x0D frame', J([withDuty[0], withDuty.length]), J([0x0d, 14]));
    check(
        'loop input forces a duty byte of 0',
        J([withLoop[0], withLoop.length, withLoop[13], withLoop[14]]),
        J([0x0e, 15, 0, 1])
    );
    check('duty + loop input 0', J([both[0], both[13], both[14]]), J([0x0e, 50, 0]));
    check('the first 13 bytes do not change', hex(withLoop.slice(1, 13)), hex(base.slice(1, 13)));
    checkThrows('loop input 2 refused', () =>
        Wire.encodeTrialParams(Object.assign({ loopInput: 2 }, tp))
    );
    const expected = [
        'encodeGetAnalogInRaw',
        'encodeGetAnalogCal',
        'encodeAnalogCalSample',
        'encodeAnalogCalDeadband',
        'encodeAnalogCalCommit',
        'encodeAnalogCalDiscard',
        'encodeAnalogCalClear',
        'encodeSetAnalogInConfig',
        'encodeGetAnalogInConfig',
        'decodeAnalogInRaw',
        'decodeAnalogCalSample',
        'decodeAnalogCal',
        'decodeAnalogInConfig'
    ];
    check(
        'everything is exported',
        expected.filter((n) => typeof Wire[n] !== 'function').join(','),
        ''
    );
}

console.log('\n=== isDisplayCommand ===');
{
    const yes = [
        Wire.encodeAllOn(),
        Wire.encodeAllOff(),
        Wire.encodeStop(),
        Wire.encodeTrialParams({ mode: 2, patternId: 1, frameRate: 10 }),
        Wire.encodeSetFramePosition(3),
        Wire.encodeStreamFrame(new Uint8Array(Wire.streamFrameBytes(20, 2))),
        Uint8Array.from([0x03, 0x3a, 0, 0]), // display-psram-index
        Uint8Array.from([0x07, 0x3b, 0, 0, 1, 0, 10, 0]) // psram-play
    ];
    check(
        'display-changing requests',
        yes.map((b) => Wire.isDisplayCommand(b)).join(),
        yes.map(() => true).join()
    );
    const no = [
        Wire.encodeGetPanelDiag(1),
        Wire.encodeGetFirmwareVersion(),
        Wire.encodeSetAoVoltage(1000),
        Uint8Array.from([0x32, 0xa9].concat(new Array(49).fill(0))), // an ordinary 0x32-long request
        // Bulk requests start with the opcode; their byte 1 is an index or a length.
        Wire.encodeSetPatternFilename(0x30, 'test.pat'),
        Wire.encodeSetPatternFilename(0x08, 'test.pat'),
        Wire.encodeSetPatternFile(0xff, new Uint8Array(400)),
        Wire.encodeSetFirmwareFile(new Uint8Array(0x70)),
        new Uint8Array(0)
    ];
    check(
        'reads, analog out and a 0x32-byte ordinary request are not',
        no.map((b) => Wire.isDisplayCommand(b)).join(),
        no.map(() => false).join()
    );
}

console.log('\n=== controller info: a feature bitmap that was cut ===');
{
    const reply = (payload) => Uint8Array.from([payload.length + 2, 0x00, 0xc2].concat(payload));
    const mac = [1, 2, 3, 4, 5, 6];
    const whole = Wire.decodeControllerInfo(reply([2, 0x80].concat(mac, [2, 0x01, 0x10])));
    check(
        'a whole bitmap: features, not truncated',
        JSON.stringify([whole.featureBits, whole.featuresTruncated]),
        JSON.stringify([0x1001, false])
    );
    const cut = Wire.decodeControllerInfo(reply([2, 0x80].concat(mac, [2, 0x01])));
    check(
        'a bitmap that says 2 bytes and has 1: no features, flagged as truncated',
        JSON.stringify([cut.featureBits, cut.featuresTruncated]),
        JSON.stringify([null, true])
    );
    const old = Wire.decodeControllerInfo(reply([2, 0x80]));
    check(
        'firmware before the bitmap: no features, not truncated',
        JSON.stringify([old.featureBits, old.featuresTruncated]),
        JSON.stringify([null, false])
    );
    const none = Wire.decodeControllerInfo(reply([2, 0x80].concat(mac, [0])));
    check(
        'an empty bitmap: no features, not truncated',
        JSON.stringify([none.featureBits, none.featuresTruncated]),
        JSON.stringify([null, false])
    );
    const same = (name, got, expected) =>
        check(name, JSON.stringify(got), JSON.stringify(expected));
    // The supported shapes of the payload: 2 bytes (before the MAC), 8 (with the MAC), 9 or
    // more (with the bitmap). A payload that stops inside the MAC is no reply at all: a
    // caller must not read it as "firmware without the feature bitmap".
    same(
        'payload of 2, 8 and 9 bytes decodes',
        [2, 8, 9].map(
            (n) => !!Wire.decodeControllerInfo(reply([2, 0x80].concat(mac, [0]).slice(0, n)))
        ),
        [true, true, true]
    );
    same(
        'payload of 3 to 7 bytes (cut inside the MAC): null',
        [3, 4, 5, 6, 7].map((n) =>
            Wire.decodeControllerInfo(reply([2, 0x80].concat(mac).slice(0, n)))
        ),
        [null, null, null, null, null]
    );
    same(
        'payload of 0 or 1 byte: null',
        [0, 1].map((n) => Wire.decodeControllerInfo(reply([2, 0x80].slice(0, n)))),
        [null, null]
    );
}

console.log('\n=== panel diagnostics query (GET_PANEL_DIAG 0xD6) ===');
{
    const OP = 0xd6;
    check('opcode', Wire.OPCODES.GET_PANEL_DIAG, OP);
    checkBytes('encode panel 1', Wire.encodeGetPanelDiag(1), '02 d6 01');
    checkBytes('encode panel 40', Wire.encodeGetPanelDiag(40), '02 d6 28');
    for (const bad of [0, 256, 1.5, '3', null]) {
        let threw = false;
        try {
            Wire.encodeGetPanelDiag(bad);
        } catch (_) {
            threw = true;
        }
        check('encode refuses panel ' + JSON.stringify(bad), threw, true);
    }
    const reply = (status, p) => Uint8Array.from([p.length + 2, status, OP].concat(p));
    // [panel status, format 1, avg 31.2, last 31.5, samples 8, msgs 100000,
    //  drops 2, errors 1, skipped 3, sample 42 us, scan faults 5]
    const rec = [
        0x00, 0x01, 0x38, 0x01, 0x3b, 0x01, 0x08, 0x00, 0xa0, 0x86, 0x01, 0x00, 0x02, 0x00, 0x01,
        0x00, 0x03, 0x00, 0x2a, 0x05, 0x00
    ];
    check('payload size constant', Wire.PANEL_DIAG_PAYLOAD_BYTES, 21);
    const d = Wire.decodePanelDiag(reply(0, rec));
    check(
        'decoded record',
        JSON.stringify(d),
        JSON.stringify({
            panelStatus: 0,
            format: 1,
            tempAvgC: 31.2,
            tempLastC: 31.5,
            samples: 8,
            msgCount: 100000,
            queueDrops: 2,
            errorsShown: 1,
            framesSkipped: 3,
            sampleUsMax: 42,
            scanFaults: 5
        })
    );
    const cold = rec.slice();
    cold[2] = 0x9c; // -10.0 °C = 0xFF9C
    cold[3] = 0xff;
    check('negative temperature', Wire.decodePanelDiag(reply(0, cold)).tempAvgC, -10);
    const none = rec.slice();
    none[2] = 0x00; // -32768 = no sample yet
    none[3] = 0x80;
    check('no sample yet → null', Wire.decodePanelDiag(reply(0, none)).tempAvgC, null);
    check('short payload → null', Wire.decodePanelDiag(reply(0, rec.slice(0, 20))), null);
    const fmt2 = rec.slice();
    fmt2[1] = 2;
    check('unknown record format → null', Wire.decodePanelDiag(reply(0, fmt2)), null);
    check('error status → null', Wire.decodePanelDiag(reply(10, rec)), null);
    const info = Wire.decodeControllerInfo(
        Uint8Array.from([
            0x0f, 0x00, 0xc2, 0x02, 0xe3, 1, 2, 3, 4, 5, 6, 0x04, 0x40, 0x00, 0x00, 0x00
        ])
    );
    check('0xC2 feature bit 6 → panel_diag', info.features.join(','), 'panel_diag');
}

// ── Panel reply stats (0xD4) and panel tail snapshot (0xD8) ──
{
    const check = (name, got, expected) =>
        checkBool(name, JSON.stringify(got) === JSON.stringify(expected), JSON.stringify(got));
    const rep = (cmd, status, payload) =>
        Uint8Array.from([payload.length + 2, status, cmd].concat(payload));
    const le32 = (v) => [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
    const le16 = (v) => [v & 0xff, (v >>> 8) & 0xff];
    check('reply stats summary request', Array.from(Wire.encodeGetPanelReplyStats()), [1, 0xd4]);
    check('reply stats one panel', Array.from(Wire.encodeGetPanelReplyStats(7)), [2, 0xd4, 7]);
    let threw = false;
    try {
        Wire.encodeGetPanelReplyStats(0);
    } catch (_) {
        threw = true;
    }
    check('reply stats panel 0 refused', threw, true);
    // summary: ver 1, check on, 2 panels addressed, 3 of the build
    const sum = [1, 1, 2, 3]
        .concat(le32(1000), le32(990), le32(4), le32(3), le32(3)) // checked match empty none mismatch
        .concat(le32(0), le32(0), le32(0), le32(5), le32(2)) // psram x3, absent, unchecked
        .concat(le32(0), le32(990), le32(0)) // shift
        .concat([1, 3, 0xe0, 0xc0, 0, 0, 0x81, 0x10, 0x55]) // last bad: panel index 1, class 3
        .concat(le32(123456))
        .concat(le16(0), le16(10), le16(65535));
    const ds = Wire.decodePanelReplySummary(rep(0xd4, 0, sum));
    check(
        'summary counters',
        [ds.checked, ds.match, ds.empty, ds.none, ds.mismatch, ds.absent],
        [1000, 990, 4, 3, 3, 5]
    );
    check('summary per panel', ds.badPerPanel, [0, 10, 65535]);
    check('summary last bad is 1-based', [ds.lastBadPanel, ds.lastBadClass], [2, 3]);
    check('summary hex', [ds.lastBadRawHex, ds.lastBadExpHex], ['e0 c0 00 00', '81 10 55']);
    check('summary flags', [ds.checkOn, ds.panels, ds.panelsMax, ds.shift[1]], [true, 2, 3, 990]);
    check(
        'summary wrong length → null',
        Wire.decodePanelReplySummary(rep(0xd4, 0, sum.slice(0, -2))),
        null
    );
    const v2 = sum.slice();
    v2[0] = 2;
    check('summary unknown version → null', Wire.decodePanelReplySummary(rep(0xd4, 0, v2)), null);
    check('summary error status → null', Wire.decodePanelReplySummary(rep(0xd4, 1, sum)), null);
    const none = sum.slice();
    none[56] = 0xff;
    none[57] = 0xff;
    check(
        'summary no bad reply yet',
        Wire.decodePanelReplySummary(rep(0xd4, 0, none)).lastBadPanel,
        null
    );
    const one = [1, 7, 0x03, 1]
        .concat(le32(500), le32(2), le32(0), le32(1), le32(0), le32(0), le32(0), le32(0))
        .concat([0x81, 0, 0, 0, 0x01, 0x10, 0x55]);
    const d1 = Wire.decodePanelReplyOne(rep(0xd4, 0, one));
    check(
        'one panel',
        [d1.panel, d1.addressed, d1.known, d1.inventoryAbsent, d1.lastClassName],
        [7, true, true, false, 'empty']
    );
    check('one panel counts', [d1.match, d1.empty, d1.mismatch], [500, 2, 1]);
    check('one panel short → null', Wire.decodePanelReplyOne(rep(0xd4, 0, one.slice(1))), null);

    check('tail table request', Array.from(Wire.encodeGetPanelTail()), [1, 0xd8]);
    check('tail one panel request', Array.from(Wire.encodeGetPanelTail(20)), [2, 0xd8, 20]);
    // header: ver 1, check on + logging, period 10, 2 addressed; 3 records
    const table = [1, 3, 10, 2]
        .concat(le16(312), [0x00, 3]) // 31.2 °C, no flags, 0.3 s old
        .concat(le16(405), [0x12, 254]) // 40.5 °C, error showing + scan fault, >= 25.4 s
        .concat(le16(0xffff), [0xff, 0xff]); // never sent
    const dt = Wire.decodePanelTailTable(rep(0xd8, 0, table));
    check(
        'tail header',
        [dt.checkOn, dt.logging, dt.tempPeriod, dt.panels, dt.panelsMax],
        [true, true, 10, 2, 3]
    );
    check('tail row 1', [dt.rows[0].tempC, dt.rows[0].flags, dt.rows[0].tempAgeS], [31.2, 0, 0.3]);
    check('tail row 2 flags', dt.rows[1].flagNames.join(','), 'error_showing,scan_fault');
    check('tail row 2 age saturates', dt.rows[1].tempAgeS, 25.4);
    check(
        'tail row 3 never sent',
        [dt.rows[2].tempC, dt.rows[2].flags, dt.rows[2].tempAgeS],
        [null, null, null]
    );
    check(
        'tail ragged length → null',
        Wire.decodePanelTailTable(rep(0xd8, 0, table.slice(0, -1))),
        null
    );
    const bad = table.slice();
    bad[7] = 0xff; // a temperature with the "no temperature" age
    check(
        'tail temperature without age → null',
        Wire.decodePanelTailTable(rep(0xd8, 0, bad)),
        null
    );
    const more = table.slice();
    more[3] = 4;
    check(
        'tail more addressed than records → null',
        Wire.decodePanelTailTable(rep(0xd8, 0, more)),
        null
    );
    const rec = [1, 5, 0x01]
        .concat(le16(298), [0x06, 3])
        .concat(le32(120), le32(950), le32(0xffffffff))
        .concat(le32(1000), le32(2), le32(1), le32(0))
        .concat(le16(4), le32(99999));
    const dp = Wire.decodePanelTailOne(rep(0xd8, 0, rec));
    check(
        'tail one',
        [dp.panel, dp.addressed, dp.tempC, dp.lastErrorName, dp.errorAgeMs],
        [5, true, 29.8, 'PE03', null]
    );
    check(
        'tail one counts',
        [dp.accepted, dp.rejected, dp.stale, dp.unknown, dp.errorEvents, dp.match],
        [1000, 2, 1, 0, 4, 99999]
    );
    check('tail one flags', dp.flagNames.join(','), 'error_showing,error_event');
    check(
        'tail one wrong length → null',
        Wire.decodePanelTailOne(rep(0xd8, 0, rec.concat([0]))),
        null
    );
    check('error names', [0, 4, 99, 100, null].map(Wire.panelErrorName), [
        'ERR',
        'PE04',
        'PE99',
        'CE',
        null
    ]);
    const info = Wire.decodeControllerInfo(
        Uint8Array.from([
            0x0f, 0x00, 0xc2, 0x02, 0xe3, 1, 2, 3, 4, 5, 6, 0x04, 0x08, 0x01, 0x00, 0x00
        ])
    );
    check('0xC2 feature bits 3 and 8', info.features.join(','), 'panel_reply_check,panel_tail');
}

// ── PWM on Digital IO 3/4 (0x93 / 0x92) ──
{
    const eq = (name, got, expected) =>
        checkBool(name, JSON.stringify(got) === JSON.stringify(expected), JSON.stringify(got));
    const throws = (fn) => {
        try {
            fn();
            return false;
        } catch (_) {
            return true;
        }
    };
    eq('get', Array.from(Wire.encodeGetDio34Pwm()), [1, 0x93]);
    eq('duty of port 3', Array.from(Wire.encodeSetDio34PwmDuty(3, 250)), [4, 0x92, 3, 250, 0]);
    eq(
        'duty 100 % of port 4',
        Array.from(Wire.encodeSetDio34PwmDuty(4, 1000)),
        [4, 0x92, 4, 0xe8, 3]
    );
    eq(
        'period of both',
        Array.from(Wire.encodeSetDio34PwmPeriod(20000)),
        [5, 0x92, 0x20, 0x4e, 0, 0]
    );
    eq(
        'duty and period in one step',
        Array.from(Wire.encodeSetDio34Pwm(3, 500, 1000000)),
        [8, 0x92, 3, 0xf4, 1, 0x40, 0x42, 0x0f, 0]
    );
    eq(
        'out-of-range values are refused before they are sent',
        [
            throws(() => Wire.encodeSetDio34PwmDuty(2, 10)),
            throws(() => Wire.encodeSetDio34PwmDuty(3, 1001)),
            throws(() => Wire.encodeSetDio34PwmDuty(3, 2.5)),
            throws(() => Wire.encodeSetDio34PwmPeriod(99)),
            throws(() => Wire.encodeSetDio34PwmPeriod(1000001)),
            throws(() => Wire.encodeSetDio34Pwm(4, 500, 50))
        ],
        [true, true, true, true, true, true]
    );
    const rep = (status, p) => Uint8Array.from([p.length + 2, status, 0x93].concat(p));
    const st = [1, 0x07, 250, 0, 0xe8, 3, 0xe8, 3, 0, 0, 0x10, 0x27, 0, 0];
    eq('state', Wire.decodeDio34Pwm(rep(0, st)), {
        ver: 1,
        present: true,
        outputs: true,
        running: true,
        duty3: 250,
        duty4: 1000,
        periodUs: 1000,
        periods: 10000,
        timedOut: false,
        timeoutS: null,
        timeouts: null
    });
    const st16 = [1, 0x0b].concat(st.slice(2, 14), [30, 2]);
    eq(
        'host timeout fields of the 16-byte reply',
        (({ timedOut, timeoutS, timeouts, running }) => [timedOut, timeoutS, timeouts, running])(
            Wire.decodeDio34Pwm(rep(0, st16))
        ),
        [true, 30, 2, false]
    );
    eq('host timeout request', Array.from(Wire.encodeSetDio34PwmTimeout(30)), [2, 0x92, 30]);
    eq(
        'a bad host timeout is refused before it is sent',
        [
            throws(() => Wire.encodeSetDio34PwmTimeout(256)),
            throws(() => Wire.encodeSetDio34PwmTimeout(-1))
        ],
        [true, true]
    );
    eq(
        'a board without the ports',
        Wire.decodeDio34Pwm(rep(0, [1, 0].concat(st.slice(2)))).present,
        false
    );
    eq('refused → null', Wire.decodeDio34Pwm(rep(1, st)), null);
    eq('short → null', Wire.decodeDio34Pwm(rep(0, st.slice(0, 13))), null);
    eq('unknown version → null', Wire.decodeDio34Pwm(rep(0, [2].concat(st.slice(1)))), null);
    eq(
        'limits',
        [Wire.DIO34_PWM_DUTY_MAX, Wire.DIO34_PWM_PERIOD_MIN_US, Wire.DIO34_PWM_PERIOD_MAX_US],
        [1000, 100, 1000000]
    );
}

console.log(`\n=== Summary ===\n${totalChecks - failures} / ${totalChecks} checks passed`);
process.exit(failures > 0 ? 1 : 0);
