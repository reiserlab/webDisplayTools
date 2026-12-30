/**
 * rig-bringup-wire-helper.js: the JavaScript half of tests/test-rig-bringup.py.
 *
 * WHY: the bring-up script (rig/bringup/wire.py) is a Python port of the wire modules the web
 * pages use. This helper runs the REAL JavaScript modules and the simulated controller on the
 * requests the Python test sends, and returns what they encode and decode, so the test can
 * compare the two field by field. A Python decoder that drifts from the JavaScript fails there.
 *
 * stdin:  {"simOptions": {...}, "defaultPatterns": false, "steps": [{"hex": "01 c2", "decoder": "ArenaWireG6.decodeControllerInfo", "advanceMs": 0}]}
 * stdout: {"replies": [{"hex": "...", "decoded": {...}}], "encoders": {...}, "constants": {...}}
 *
 * Not a test by itself (the runner picks up tests/test-*.js only).
 */
'use strict';

const path = require('path');
const root = path.join(__dirname, '..');
const ArenaWireG6 = require(path.join(root, 'js', 'arena-wire-g6.js'));
const G6StudioWire = require(path.join(root, 'js', 'g6-studio-wire.js'));
const Sim = require(path.join(root, 'js', 'g6-studio-sim.js'));
const modules = { ArenaWireG6, G6StudioWire };

const toHex = (bytes) => Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join(' ');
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
    let clock = 1000000;
    // "defaultPatterns": the card of the page's simulated arena, for the card commands.
    const patterns = job.defaultPatterns
        ? Sim.defaultPatterns(require(path.join(root, 'js', 'pat-encoder.js')), 2, 10)
        : [];
    const ctl = Sim.createController(Object.assign({ now: () => clock, patterns }, job.simOptions));
    clock += 5000; // the controller has been up for 5 s
    const replies = [];
    for (const step of job.steps) {
        clock += step.advanceMs || 0;
        const reply = ctl.handle(fromHex(step.hex));
        let decoded = null;
        if (step.decoder) {
            const [mod, fn] = step.decoder.split('.');
            if (!modules[mod] || typeof modules[mod][fn] !== 'function') {
                throw new Error('no such decoder: ' + step.decoder);
            }
            decoded = modules[mod][fn](reply);
        }
        replies.push({ hex: toHex(reply), decoded });
    }
    const encoders = {
        controller_info: toHex(ArenaWireG6.encodeGetControllerInfo()),
        firmware_version: toHex(ArenaWireG6.encodeGetFirmwareVersion()),
        panel_inventory: toHex(ArenaWireG6.encodeGetPanelInventory()),
        panel_inventory_32: toHex(ArenaWireG6.encodeGetPanelInventory(32)),
        health: toHex(ArenaWireG6.encodeGetHealth()),
        panel_reply_stats: toHex(ArenaWireG6.encodeGetPanelReplyStats()),
        panel_tail: toHex(ArenaWireG6.encodeGetPanelTail()),
        operating_mode: toHex(G6StudioWire.encodeGetOperatingMode()),
        metronome: toHex(G6StudioWire.encodeGetMetronome()),
        power_input: toHex(G6StudioWire.encodeGetPowerInput()),
        identity_sweep: toHex(G6StudioWire.encodeStartIdentitySweep()),
        identity_summary: toHex(G6StudioWire.encodeGetPanelIdentity()),
        identity_5: toHex(G6StudioWire.encodeGetPanelIdentity(5)),
        active_rows: toHex(ArenaWireG6.encodeGetActiveRows()),
        file_count: toHex(ArenaWireG6.encodeGetFileCount()),
        pattern_filename_3: toHex(ArenaWireG6.encodeGetPatternFilename(3)),
        pattern_info_3: toHex(ArenaWireG6.encodeGetPatternInfo(3)),
        pattern_block: toHex(ArenaWireG6.encodeGetPatternBlock(3, 70000, 100)),
        pattern_block_whole: toHex(ArenaWireG6.encodeGetPatternBlock(3, 0)),
        i2c_scan: toHex(ArenaWireG6.encodeGetI2cScan()),
        // the display commands of the bring-up (rig/bringup/checks.py, section C)
        all_on_2: toHex(G6StudioWire.encodeAllOnRange(2)),
        all_off: toHex(ArenaWireG6.encodeAllOff()),
        stop: toHex(ArenaWireG6.encodeStop()),
        trial_play: toHex(
            ArenaWireG6.encodeTrialParams({
                mode: 2,
                patternId: 8,
                frameRate: 20,
                initPos: 0,
                gain: 0,
                duration: 4
            })
        ),
        trial_back: toHex(
            ArenaWireG6.encodeTrialParams({
                mode: 2,
                patternId: 300,
                frameRate: -100,
                initPos: 7,
                gain: -3,
                duration: 2.5
            })
        ),
        frame_position: toHex(ArenaWireG6.encodeGetFramePosition()),
        analog_samples_latest: toHex(G6StudioWire.encodeGetAnalogSamples()),
        analog_samples_1: toHex(G6StudioWire.encodeGetAnalogSamples(null, 1)),
        analog_samples_at: toHex(G6StudioWire.encodeGetAnalogSamples(70000, 5)),
        // a frame of 20 positions, 16 levels: byte i of the body is i mod 256
        stream_frame: toHex(
            ArenaWireG6.encodeStreamFrame(
                Uint8Array.from(
                    { length: ArenaWireG6.streamFrameBytes(20, 16) },
                    (_, i) => i & 0xff
                ),
                { panels: 20 }
            )
        )
    };
    const constants = {
        modes: G6StudioWire.MODES,
        modeVersion: G6StudioWire.OPERATING_MODE_VERSION,
        modeCustom: G6StudioWire.MODE_CUSTOM,
        boards: G6StudioWire.BOARDS,
        feature: G6StudioWire.FEATURE,
        activeRowsSourceNames: ArenaWireG6.ACTIVE_ROWS_SOURCE_NAMES,
        patternBlockMax: ArenaWireG6.PATTERN_BLOCK_MAX,
        rangeMax: G6StudioWire.RANGE_MAX,
        samplesMax: G6StudioWire.SAMPLES_MAX,
        samplesLatest: G6StudioWire.SAMPLES_LATEST,
        streamBlockBytes: ArenaWireG6.STREAM_BLOCK_BYTES,
        modeOpenLoop: ArenaWireG6.MODES.OPEN_LOOP,
        panelDisplayNames: G6StudioWire.PANEL_DISPLAY_NAMES,
        pdStateNames: G6StudioWire.PD_STATE_NAMES
    };
    // the bytes of a block as a list, not as an object with one key per byte
    const plain = (k, v) => (v instanceof Uint8Array ? Array.from(v) : v);
    process.stdout.write(JSON.stringify({ replies, encoders, constants }, plain));
});
