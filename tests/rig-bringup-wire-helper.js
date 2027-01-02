/**
 * rig-bringup-wire-helper.js: the JavaScript half of tests/test-rig-bringup.py.
 *
 * WHY: the bring-up script builds its commands and reads its records with the lab's Python
 * interface (arena_interface, through rig/bringup/records.py). The G6 pages use the
 * JavaScript wire module js/g6/wire.js. This helper runs the REAL JavaScript module on the
 * replies the Python test sends, and returns what it encodes and decodes, so the test can
 * compare the two field by field. A Python record that drifts from the JavaScript fails there.
 *
 * It holds no controller. The replies are the ones the firmware simulator gave to the test
 * (rig/bringup/sim_server.js), as the link gives them: [opcode, status, payload]. A command
 * is [opcode, arguments]. The frame around both is the link's and is not compared here.
 *
 * stdin:  {"steps": [{"raw": "c2 00 01 e3 ...", "decoder": "G6Wire.decodeControllerInfo"}]}
 * stdout: {"replies": [{"hex": "...", "decoded": {...}}], "encoders": {...}, "constants": {...}}
 *
 * Not a test by itself (the runner picks up tests/test-*.js only).
 */
'use strict';

const path = require('path');
const root = path.join(__dirname, '..');
const G6Wire = require(path.join(root, 'js', 'g6', 'wire.js'));
const G6Frame = require(path.join(root, 'js', 'g6', 'frame.js'));
const modules = { G6Wire };

const toHex = (bytes) => Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join(' ');
// A typed command { opcode, body } as the bytes the link puts into a frame.
// Only what the link would send: the frame module's own test of a command.
const bytesOf = (cmd) => {
    if (!G6Frame.isCommand(cmd)) throw new Error('an encoder gave no command the link sends');
    return toHex([cmd.opcode, ...cmd.body]);
};
// The bytes of a reply as the module's decoders take one (js/g6/frame.js).
const replyOf = (raw) => ({
    opcode: raw[0],
    status: raw[1],
    payload: raw.subarray(2),
    ok: raw[1] === 0
});
const fromHex = (hex) =>
    Uint8Array.from(
        hex
            .trim()
            .split(/\s+/)
            .map((h) => parseInt(h, 16))
    );

let input = '';
process.stdin.on('data', (c) => (input += c));
process.stdin.on('end', () => {
    const job = JSON.parse(input);
    const replies = [];
    for (const step of job.steps) {
        if (typeof step.raw !== 'string') {
            throw new Error('a step needs "raw": the reply to decode');
        }
        const raw = fromHex(step.raw);
        if (raw.length < 2) throw new Error('a reply is [opcode, status, payload]: ' + step.raw);
        const hex = toHex(raw); // before a decoder sees the bytes
        const reply = replyOf(raw);
        let decoded = null;
        if (step.decoder) {
            const [mod, fn] = step.decoder.split('.');
            if (!modules[mod] || typeof modules[mod][fn] !== 'function') {
                throw new Error('no such decoder: ' + step.decoder);
            }
            decoded = modules[mod][fn](reply);
        }
        // "then": a function of the page that reads the decoded record (its answer is `then`).
        let then;
        if (step.then) {
            const [mod, fn] = step.then.split('.');
            if (!modules[mod] || typeof modules[mod][fn] !== 'function') {
                throw new Error('no such function: ' + step.then);
            }
            then = modules[mod][fn](decoded);
        }
        replies.push({ hex, decoded, then });
    }
    const encoders = {
        controller_info: bytesOf(G6Wire.encodeGetControllerInfo()),
        firmware_version: bytesOf(G6Wire.encodeGetFirmwareVersion()),
        panel_inventory: bytesOf(G6Wire.encodeGetPanelInventory()),
        panel_inventory_32: bytesOf(G6Wire.encodeGetPanelInventory(32)),
        health: bytesOf(G6Wire.encodeGetHealth()),
        panel_reply_stats: bytesOf(G6Wire.encodeGetPanelReplyStats()),
        panel_tail: bytesOf(G6Wire.encodeGetPanelTail()),
        operating_mode: bytesOf(G6Wire.encodeGetOperatingMode()),
        metronome: bytesOf(G6Wire.encodeGetMetronome()),
        power_input: bytesOf(G6Wire.encodeGetPowerInput()),
        identity_sweep: bytesOf(G6Wire.encodeStartIdentitySweep()),
        identity_summary: bytesOf(G6Wire.encodeGetPanelIdentity()),
        identity_5: bytesOf(G6Wire.encodeGetPanelIdentity(5)),
        active_rows: bytesOf(G6Wire.encodeGetActiveRows()),
        file_count: bytesOf(G6Wire.encodeGetFileCount()),
        pattern_filename_3: bytesOf(G6Wire.encodeGetPatternFilename(3)),
        pattern_info_3: bytesOf(G6Wire.encodeGetPatternInfo(3)),
        pattern_block: bytesOf(G6Wire.encodeBlockRead(3, 70000, 100)),
        pattern_block_whole: bytesOf(G6Wire.encodeBlockRead(3, 0)),
        i2c_scan: bytesOf(G6Wire.encodeGetI2cScan()),
        // the display commands of the bring-up (rig/bringup/checks.py, section C)
        all_on_2: bytesOf(G6Wire.encodeAllOn(2)),
        all_off: bytesOf(G6Wire.encodeAllOff()),
        stop: bytesOf(G6Wire.encodeStop()),
        trial_play: bytesOf(
            G6Wire.encodeTrialParams({
                mode: 2,
                patternId: 8,
                frameRate: 20,
                initPos: 0,
                gain: 0,
                duration: 4
            })
        ),
        trial_back: bytesOf(
            G6Wire.encodeTrialParams({
                mode: 2,
                patternId: 300,
                frameRate: -100,
                initPos: 7,
                gain: -3,
                duration: 2.5
            })
        ),
        trial_range_2: bytesOf(
            G6Wire.encodeTrialParams({
                mode: 2,
                patternId: 8,
                frameRate: 20,
                initPos: 0,
                gain: 0,
                duration: 4,
                range: 2
            })
        ),
        frame_position: bytesOf(G6Wire.encodeGetFramePosition()),
        analog_samples_latest: bytesOf(G6Wire.encodeGetAnalogSamples()),
        analog_samples_1: bytesOf(G6Wire.encodeGetAnalogSamples(null, 1)),
        analog_samples_at: bytesOf(G6Wire.encodeGetAnalogSamples(70000, 5)),
        // the outputs and inputs of the test kit (rig/bringup/checks.py, sections E to G)
        set_operating_mode_0: bytesOf(G6Wire.encodeSetOperatingMode(0)),
        set_operating_mode_1: bytesOf(G6Wire.encodeSetOperatingMode(1)),
        set_ao_0: bytesOf(G6Wire.encodeSetAoVoltage(0)),
        set_ao_5000: bytesOf(G6Wire.encodeSetAoVoltage(5000)),
        get_ao: bytesOf(G6Wire.encodeGetAoVoltage()),
        set_ao_mode_0: bytesOf(G6Wire.encodeSetAoMode(0)),
        set_ao_mode_1: bytesOf(G6Wire.encodeSetAoMode(1)),
        get_analog_in: bytesOf(G6Wire.encodeGetAnalogIn()),
        get_analog_cal: bytesOf(G6Wire.encodeGetAnalogCal()),
        digital_out_1_high: bytesOf(G6Wire.encodeSetDigitalOut(1, 1)),
        digital_out_4_low: bytesOf(G6Wire.encodeSetDigitalOut(4, 0)),
        dio_role_1_in: bytesOf(G6Wire.encodeSetDioRole(1, 'in_trigger')),
        dio_role_2_out: bytesOf(G6Wire.encodeSetDioRole(2, 'out_programmable')),
        get_dio_role: bytesOf(G6Wire.encodeGetDioRole()),
        dio34_inputs: bytesOf(G6Wire.encodeSetDio34('inputs')),
        dio34_outputs: bytesOf(G6Wire.encodeSetDio34('outputs')),
        get_dio34: bytesOf(G6Wire.encodeGetDio34()),
        get_dio34_pwm: bytesOf(G6Wire.encodeGetDio34Pwm()),
        pwm_duty_3_250: bytesOf(G6Wire.encodeSetDio34PwmDuty(3, 250)),
        pwm_4_500_100ms: bytesOf(G6Wire.encodeSetDio34Pwm(4, 500, 100000)),
        get_crash_report: bytesOf(G6Wire.encodeGetCrashReport()),
        get_sd_info: bytesOf(G6Wire.encodeGetSdInfo()),
        // a frame of 20 positions, 16 levels: byte i of the body is i mod 256
        stream_frame: bytesOf(
            G6Wire.encodeStreamFrame(
                Uint8Array.from({ length: G6Wire.streamFrameBytes(20, 16) }, (_, i) => i & 0xff),
                { panels: 20 }
            )
        )
    };
    const constants = {
        modes: G6Wire.MODES,
        modeVersion: G6Wire.OPERATING_MODE_VERSION,
        modeCustom: G6Wire.MODE_CUSTOM,
        boards: G6Wire.BOARDS,
        feature: G6Wire.FEATURE,
        activeRowsSourceNames: G6Wire.ACTIVE_ROWS_SOURCE_NAMES,
        blockBytes: G6Wire.BLOCK_BYTES,
        blockBytesLimit: G6Wire.BLOCK_BYTES_LIMIT,
        rangeMax: G6Wire.RANGE_MAX,
        samplesMax: G6Wire.SAMPLES_MAX,
        samplesLatest: G6Wire.SAMPLES_LATEST,
        streamBlockBytes: G6Wire.STREAM_BLOCK_BYTES,
        modeOpenLoop: G6Wire.TRIAL_MODES.OPEN_LOOP,
        panelDisplayNames: G6Wire.PANEL_DISPLAY_NAMES,
        pdStateNames: G6Wire.PD_STATE_NAMES,
        dioRoleNames: G6Wire.DIO_ROLE_NAMES,
        dio34ModeNames: G6Wire.DIO34_MODE_NAMES,
        analogCalVersion: G6Wire.ANALOG_CAL_VERSION
    };
    // the bytes of a block as a list, not as an object with one key per byte
    const plain = (k, v) => (v instanceof Uint8Array ? Array.from(v) : v);
    process.stdout.write(JSON.stringify({ replies, encoders, constants }, plain));
});
