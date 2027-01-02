/**
 * js/g6/wire.js: the commands of a G6 controller and their replies. One module for the
 * whole G6 stack (link, session, runner, checks, pages).
 *
 * COMMANDS ARE TYPED. Every encoder returns { opcode, body } (body: Uint8Array, the
 * arguments as src/commands.h of the firmware has them after the opcode). Every decoder
 * takes a reply { status, opcode, payload, ok } as js/g6/link.js resolves a request with
 * it. Nothing here, and nothing that uses this module, tells a command from its bytes:
 * js/g6/frame.js puts the opcode and the body into a frame (wire format version 2) and
 * takes them out again.
 *
 * No I/O: sending is js/g6/link.js, a connection is js/g6/session.js. The two functions
 * that talk are `readFileBlocks` and `uploadFile`, and they are given their `send`.
 *
 * WHERE IT COMES FROM: the encoders and decoders of js/arena-wire-g6.js that a G6
 * controller still has, and the ones the G6 Studio prototype added (range, operating
 * mode, metronome, samples, power input, link counters, panel identity, panel windows,
 * block reads). New here: the upload commands 0x87 / 0x89 / 0x8B / 0x8D, and the rename
 * 0x83 as a command like any other.
 * LEFT OUT, because a G6 controller does not take them or the G6 tools do not send them:
 * the raw transfers 0x84, 0x85, 0x8A and 0xE0 (retired), panel display mode 0x1B / 0x1C
 * and the refresh-rate and SPI-clock setters (the operating mode sets all three), the
 * frame counters, the IP query, the capability names, the raw counts and the recording
 * rates of the analog inputs, the time-out of the PWM (no page sends these three), and a
 * trial's duty (a trial names a brightness RANGE).
 *
 * RULE: a page sends a command only when its feature bit is set (hasFeature). An opcode
 * the build does not have lights the error glyph on the arena and ends a display.
 *
 * All multi-byte values are little-endian. A decoder returns null for a reply that is
 * refused, short or of an unknown version, unless its comment says otherwise.
 *
 * Classic dual-export (window.G6Wire + CommonJS). No ES `export` keyword: the file loads
 * with a plain <script src>.
 */
const G6Wire = (function () {
    'use strict';

    // Host command opcodes (firmware src/commands.h). Only what the G6 tools send.
    const OPCODES = {
        ALL_OFF: 0x00,
        SYSTEM_RESET: 0x01, // acknowledges, then restarts
        TRIAL_PARAMS: 0x08, // mode, pattern, rate, start frame, gain, duration, range, loop input
        SET_OPERATING_MODE: 0x1d,
        GET_OPERATING_MODE: 0x1e,
        STOP_DISPLAY: 0x30,
        STREAM_FRAME: 0x32, // "FR", frame index, panel blocks
        SET_FRAME_POSITION: 0x70,
        GET_FRAME_POSITION: 0x72,
        GET_FILE_COUNT: 0x80,
        GET_PATTERN_FILENAME: 0x82,
        SET_PATTERN_FILENAME: 0x83, // index u16 (0 = the staging file), name length u8, chars
        DELETE_PATTERN_FILE: 0x86,
        UPLOAD_BEGIN: 0x87, // target u16, size u32, CRC-32 u32
        GET_PATTERN_INFO: 0x88,
        UPLOAD_CHUNK: 0x89, // offset u32, then 1 to 4096 bytes
        UPLOAD_COMMIT: 0x8b,
        GET_PATTERN_BLOCK: 0x8c, // index u16, offset u32, length u16
        UPLOAD_CANCEL: 0x8d,
        PURGE_MEMORY: 0x8f, // formats the SD card
        SET_DIO34_PWM: 0x92,
        GET_DIO34_PWM: 0x93,
        SET_METRONOME: 0x94,
        GET_METRONOME: 0x95,
        GET_ANALOG_SAMPLES: 0x97,
        GET_POWER_INPUT: 0x9b,
        GET_LINK_COUNTERS: 0x9c,
        SET_AO_VOLTAGE: 0xa0,
        GET_AO_VOLTAGE: 0xa1,
        SET_AO_MODE: 0xa3,
        GET_ANALOG_IN: 0xa4,
        SET_ANALOG_CAL: 0xa6,
        GET_ANALOG_CAL: 0xa7,
        SET_TELEMETRY: 0xa8,
        GET_TELEMETRY_BLOCK: 0xa9,
        SET_DIGITAL_OUT: 0xaa,
        GET_DIGITAL_OUT: 0xab,
        SET_DIO_ROLE: 0xac,
        GET_DIO_ROLE: 0xad,
        SET_DIO34: 0xae,
        GET_DIO34: 0xaf,
        GET_I2C_SCAN: 0xb0,
        I2C_TRANSFER: 0xb1,
        GET_CONTROLLER_INFO: 0xc2,
        G6_PROGRAM_PANEL: 0xc8,
        G6_VERIFY_PANEL: 0xc9,
        GET_HEALTH: 0xca,
        GET_FIRMWARE_VERSION: 0xcb,
        GET_CRASHREPORT: 0xcc,
        GET_SD_INFO: 0xcd,
        SET_SD_DIAG: 0xce,
        PANEL_INVENTORY_SCAN: 0xd0,
        GET_PANEL_INVENTORY: 0xd1,
        GET_ACTIVE_ROWS: 0xd2,
        SET_ACTIVE_ROWS: 0xd3, // 0 = erase the stored setting
        GET_PANEL_REPLY_STATS: 0xd4,
        GET_PANEL_DIAG: 0xd6,
        GET_PANEL_TAIL: 0xd8,
        GET_PANEL_BANK_WINDOWS: 0xdc,
        SET_PANEL_BANK_WINDOWS: 0xdd,
        GET_PANEL_IDENTITY: 0xde,
        GET_FIRMWARE_INFO: 0xe3,
        ALL_ON: 0xff
    };

    // The bits of the 0xC2 feature list, under the firmware's names
    // (src/constants.h, feature_bit_*). A bit is never reused.
    const FEATURE = {
        PANEL_INVENTORY: 0, // 0xD0 / 0xD1
        QWIIC_I2C: 1, // 0xB0 / 0xB1, only on builds with the jack
        AI_SAMPLER: 2, // 0x90 / 0x91
        PANEL_REPLY_CHECK: 3, // 0xD4 / 0xD5
        MODE4_INPUT: 4, // trial params: the loop input byte
        PSRAM_RANGE: 5,
        PANEL_DIAG: 6, // 0xD6
        AI_CAL_SHORT_SPAN: 7, // 0xA6 commit takes a method byte
        PANEL_TAIL: 8, // 0xD8
        DIO34_PWM: 9, // 0x92 / 0x93
        PANEL_BANK_WINDOWS: 10, // 0xDC / 0xDD
        PANEL_IDENTITY: 11, // 0xDE, 0xD0 action 2
        BOOT_SCAN_FLAG: 12, // 0xD0 / 0xD1 flags bit 0x20: the panel scan after power-on is still to come
        PATTERN_BLOCK_READ: 13, // 0x8C
        RANGE_BYTE: 14, // the last byte of every display command is a brightness range
        MODES_METRONOME: 15, // 0x1D / 0x1E, 0x94 / 0x95, 0x97
        POWER_INPUT: 16, // 0x9B
        LARGER_PATTERN: 17, // a pattern with more panel rows than the controller drives
        // The G6 tools NAME the next two and send neither command: the LED scan 0xDA / 0xDB
        // (any other command ends a running scan, 0xC2 included) and the raw panel message
        // 0xD7 (it can write a panel's stored tables).
        LED_SCAN: 18,
        PANEL_RAW: 19,
        FRAMED_LINK: 20 // wire format version 2 (js/g6/frame.js); a controller that answers at all has it
    };
    const FEATURE_NAMES = Object.keys(FEATURE).map((k) => [FEATURE[k], k.toLowerCase()]);

    // `info` is decodeControllerInfo(); a reply without the list has no feature.
    function hasFeature(info, bit) {
        if (!info || typeof info.featureBits !== 'number') return false;
        if (!Number.isInteger(bit) || bit < 0 || bit > 31) return false;
        return ((info.featureBits >>> bit) & 1) === 1;
    }

    // ───────────────────────── commands and replies ─────────────────────────

    /** A command: { opcode, body }. `args` is a list of byte values or a Uint8Array. */
    function command(opcode, args) {
        intIn(opcode, 0, 255, 'opcode');
        const body = args instanceof Uint8Array ? args : Uint8Array.from(args || []);
        return { opcode, body };
    }

    /**
     * A reply as the decoders read it: { status, opcode, payload, ok }, or null for what
     * is no reply. The link resolves a request with exactly this, so decodeResponse of a
     * reply gives the same fields back; it is here for callers that were handed
     * something and want to know whether it is a reply.
     */
    function decodeResponse(reply) {
        if (
            !reply ||
            typeof reply !== 'object' ||
            !Number.isInteger(reply.status) ||
            !(reply.payload instanceof Uint8Array)
        )
            return null;
        return {
            status: reply.status,
            opcode: reply.opcode,
            payload: reply.payload,
            ok: reply.status === 0
        };
    }
    const asResponse = decodeResponse;

    function okPayload(resp, minBytes) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < minBytes) return null;
        return r.payload;
    }

    function u16(p, at) {
        return p[at] | (p[at + 1] << 8);
    }
    function i16(p, at) {
        const v = u16(p, at);
        return v >= 0x8000 ? v - 0x10000 : v;
    }
    function u32(p, at) {
        return (p[at] | (p[at + 1] << 8) | (p[at + 2] << 16) | (p[at + 3] << 24)) >>> 0;
    }
    function le32(v) {
        return [v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff];
    }
    function intIn(value, lo, hi, name) {
        if (!Number.isInteger(value) || value < lo || value > hi) {
            throw new RangeError(
                name + ' must be an integer ' + lo + ' to ' + hi + ', got ' + value
            );
        }
        return value;
    }
    function hex(bytes) {
        let s = '';
        for (let i = 0; i < bytes.length; i++) s += bytes[i].toString(16).padStart(2, '0');
        return s.toUpperCase();
    }

    // The ASCII reason of a refused reply (status != 0), or '' when there is none.
    function refusalText(resp) {
        const r = asResponse(resp);
        if (!r || r.ok) return '';
        let s = '';
        for (let i = 0; i < r.payload.length; i++) {
            const c = r.payload[i];
            if (c >= 0x20 && c < 0x7f) s += String.fromCharCode(c);
        }
        return s;
    }

    // The commands that change what the arena shows. The session counts them and holds
    // them back behind its output interlock.
    const DISPLAY_OPCODES = [
        OPCODES.ALL_ON,
        OPCODES.ALL_OFF,
        OPCODES.TRIAL_PARAMS,
        OPCODES.STOP_DISPLAY,
        OPCODES.STREAM_FRAME,
        OPCODES.SET_FRAME_POSITION
    ];
    function isDisplayCommand(cmd) {
        return !!cmd && DISPLAY_OPCODES.includes(cmd.opcode);
    }
    function isStop(cmd) {
        return !!cmd && cmd.opcode === OPCODES.STOP_DISPLAY;
    }

    // How long to wait for the reply to a command, in ms (wire format, "What a host
    // does"). A panel scan or sweep that is running can add up to 3.4 s to any of them.
    const DEFAULT_TIMEOUT_MS = 1000;
    const TIMEOUT_MS = {
        [OPCODES.SET_PATTERN_FILENAME]: 5000,
        [OPCODES.DELETE_PATTERN_FILE]: 5000,
        [OPCODES.UPLOAD_BEGIN]: 5000,
        [OPCODES.UPLOAD_CHUNK]: 5000,
        [OPCODES.GET_PATTERN_BLOCK]: 5000,
        [OPCODES.UPLOAD_COMMIT]: 10000,
        [OPCODES.PANEL_INVENTORY_SCAN]: 10000,
        [OPCODES.PURGE_MEMORY]: 120000, // a format takes longer on a larger card
        [OPCODES.G6_PROGRAM_PANEL]: 120000,
        [OPCODES.G6_VERIFY_PANEL]: 120000
    };
    function timeoutFor(opcode) {
        return TIMEOUT_MS[opcode] || DEFAULT_TIMEOUT_MS;
    }

    // Display modes (trial-params `mode` byte). 5 = stream is set via a
    // different command and is not encodable here.
    const TRIAL_MODES = {
        OPEN_LOOP: 2, // host-free frame advance at frame_rate (negative = reverse)
        SHOW_FRAME: 3, // host sets the frame via SET_FRAME_POSITION
        CLOSED_LOOP: 4 // analog-in × gain, computed on the controller
    };

    // GET_PANEL_INVENTORY entry status byte (firmware PanelInventory::PanelStatus).
    const PANEL_STATUS_NAMES = [
        'unknown', // 0 not scanned
        'absent', // 1 no COMM_CHECK reply
        'present', // 2 replied; not fingerprinted (yet)
        'fw_match', // 3 fingerprint == /firmware/panel.bin
        'fw_differs', // 4 fingerprint != /firmware/panel.bin
        'fw_no_reference', // 5 fingerprinted; no SD image to compare against
        'fw_failed' // 6 replied to COMM_CHECK but not to ISP
    ];
    const PANEL_INVENTORY_FLAGS = {
        PRESENCE_VALID: 0x01,
        FP_VALID: 0x02,
        FP_IN_PROGRESS: 0x04,
        REF_PRESENT: 0x08,
        FP_PREFIX: 0x10,
        // The boot blank + presence scan, or its one retry, has not run yet (feature
        // 'boot_scan_flag'). The controller is ready for commands when this bit and
        // FP_IN_PROGRESS are both clear (js/g6/session.js, start-up gate).
        BOOT_SCAN_PENDING: 0x20
    };

    // ───────────────────────── validation helpers ─────────────────────────

    function requireInt(value, name) {
        if (typeof value !== 'number' || !Number.isInteger(value)) {
            throw new TypeError(name + ' must be an integer, got ' + value);
        }
        return value;
    }

    // Validate a uint8 and return it.
    function u8(value, name) {
        requireInt(value, name);
        if (value < 0 || value > 0xff) {
            throw new RangeError(name + ' must be 0..255, got ' + value);
        }
        return value;
    }

    // Validate a uint16 and return it as [lo, hi] little-endian.
    function u16le(value, name) {
        requireInt(value, name);
        if (value < 0 || value > 0xffff) {
            throw new RangeError(name + ' must be 0..65535, got ' + value);
        }
        return [value & 0xff, (value >> 8) & 0xff];
    }

    // Validate a signed int16 and return [lo, hi] little-endian two's
    // complement. e.g. -2 -> [0xFE, 0xFF]. Used for trial-params frame_rate,
    // which firmware reads as int16 (fw #4, ee74c33: negative = Mode-2
    // reverse). NOTE this also REJECTS 32768..65535 — since the firmware went
    // signed, those unsigned values would silently alias to reverse rates.
    function i16le(value, name) {
        requireInt(value, name);
        if (value < -32768 || value > 32767) {
            throw new RangeError(name + ' must be -32768..32767 (int16), got ' + value);
        }
        return [value & 0xff, (value >> 8) & 0xff];
    }

    // Validate a trial-params display mode. The firmware only accepts 2/3/4 and
    // rejects anything else with a controller-side error glyph, so we fail fast
    // here rather than emit a known-bad frame.
    function requireMode(value) {
        requireInt(value, 'mode');
        if (
            value !== TRIAL_MODES.OPEN_LOOP &&
            value !== TRIAL_MODES.SHOW_FRAME &&
            value !== TRIAL_MODES.CLOSED_LOOP
        ) {
            throw new RangeError(
                'mode must be 2 (open-loop), 3 (show-frame), or 4 (closed-loop), got ' + value
            );
        }
        return value;
    }

    function encodeAllOff() {
        return command(OPCODES.ALL_OFF); // 00
    }

    function encodeStop() {
        return command(OPCODES.STOP_DISPLAY); // 30
    }

    function encodeSystemReset() {
        return command(OPCODES.SYSTEM_RESET); // 01
    }

    /**
     * trial-params (0x08): mode, pattern and timing of a trial.
     *   body: mode, pattern u16, rate i16, start frame u16, gain i16, duration u16,
     *         range byte, [loop input]
     * The RANGE BYTE is 0 for the range stored in the pattern, and 1 to 7 for range 0
     * to 6 (trialRangeParam). It is always sent: a trial without a named range plays at
     * the pattern's own.
     *
     * @param {object} p
     * @param {number} [p.mode=2]       2 open loop / 3 show frame / 4 closed loop
     * @param {number} [p.patternId=1]  1-based pattern id (Nth .pat in /patterns)
     * @param {number} [p.frameRate=0]  frames a second, int16; negative plays mode 2 in
     *                                  reverse; the sign is ignored in modes 3 and 4
     * @param {number} [p.initPos=0]    first frame (0-based)
     * @param {number} [p.gain=0]       signed int16 (mode 4: tenths of frames a second per volt)
     * @param {number} [p.duration=0]   length of the trial in SECONDS as the controller
     *                                  runs it (10 ms ticks on the wire); 0 = until stopped
     * @param {number|null} [p.range]   brightness range 0 to 6; null or left out = the
     *                                  range stored in the pattern
     * @param {number} [p.loopInput]    mode 4 loop input: 0 = Analog In 1, 1 = Analog In 1
     *                                  minus Analog In 2 (feature bit MODE4_INPUT)
     * @throws {RangeError} also for a `duty`: a trial names a range, and a duty is not
     *   turned into one
     */
    function encodeTrialParams(p) {
        p = p || {};
        if (p.duty !== undefined) {
            throw new RangeError(
                'a trial has no duty: name a brightness range (0 to ' + RANGE_MAX + ')'
            );
        }
        const mode = requireMode(p.mode === undefined ? TRIAL_MODES.OPEN_LOOP : p.mode);
        const patternId = p.patternId === undefined ? 1 : p.patternId;
        requireInt(patternId, 'patternId');
        if (patternId < 1) {
            throw new RangeError('patternId must be >= 1 (1-based), got ' + patternId);
        }
        const pat = u16le(patternId, 'patternId');
        const rate = i16le(p.frameRate === undefined ? 0 : p.frameRate, 'frameRate');
        const init = u16le(p.initPos === undefined ? 0 : p.initPos, 'initPos');
        const gain = i16le(p.gain === undefined ? 0 : p.gain, 'gain');
        const durationTicks = u16le(
            Math.round((p.duration === undefined ? 0 : p.duration) * 100),
            'duration'
        ); // seconds -> 10 ms ticks
        const params = [
            mode,
            ...pat,
            ...rate,
            ...init,
            ...gain,
            ...durationTicks,
            trialRangeParam(p.range)
        ];
        const loopInput = p.loopInput === undefined ? undefined : p.loopInput;
        if (loopInput !== undefined && loopInput !== 0 && loopInput !== 1) {
            throw new RangeError(
                'loopInput must be 0 (Analog In 1) or 1 (Analog In 1 - Analog In 2), got ' +
                    loopInput
            );
        }
        if (loopInput !== undefined) params.push(loopInput);
        return command(OPCODES.TRIAL_PARAMS, params);
    }

    // set-frame-position (0x70) — Mode 3 host-commanded frame index (u16 LE).
    function encodeSetFramePosition(index) {
        return command(OPCODES.SET_FRAME_POSITION, u16le(index, 'index')); // 70 lo hi
    }

    /**
     * stream-frame (0x32): one frame from the host. The controller copies it into its frame
     * buffer and shows it until the next command; no pattern on the card is needed.
     * `payload` is exactly one .pat frame without its 2-byte CRC: "FR", the frame index
     * (u16), then the panel blocks row by row. Take it from the pattern encoder, so that a
     * streamed frame shows as the same .pat would from the card:
     *     const buf = new Uint8Array(PatEncoder.encodeG6({ ...one frame... }));
     *     const payload = buf.subarray(PatEncoder.G6_HEADER_SIZE,
     *                                  PatEncoder.G6_HEADER_SIZE + streamFrameBytes(panels, gs));
     * The controller tells GS2 from GS16 by the length, so only these two lengths are
     * accepted.
     */
    // Stream-frame payload size for a firmware build that drives `panels` panels:
    // 4-byte prefix + one block per panel (GS2 53 B, GS16 203 B). The firmware
    // accepts exactly its compiled panel count (constants.h panel_count_per_frame):
    // 20 panels are 1064 / 4064 bytes.
    const STREAM_BLOCK_BYTES = { GS2: 53, GS16: 203 };
    function streamFrameBytes(panels, gs) {
        requireInt(panels, 'panels');
        if (panels < 1) throw new RangeError('panels must be >= 1, got ' + panels);
        return 4 + panels * (gs === 2 ? STREAM_BLOCK_BYTES.GS2 : STREAM_BLOCK_BYTES.GS16);
    }

    // opts.panels: the connected firmware's panel count (default 20 — the 2x10 sizes).
    function encodeStreamFrame(payload, opts) {
        const body = payload instanceof Uint8Array ? payload : Uint8Array.from(payload);
        const panels = opts && opts.panels !== undefined ? opts.panels : 20;
        const gs2 = streamFrameBytes(panels, 2);
        const gs16 = streamFrameBytes(panels, 16);
        if (body.length !== gs2 && body.length !== gs16) {
            throw new RangeError(
                'stream-frame payload for ' +
                    panels +
                    ' panels must be ' +
                    gs2 +
                    ' (GS2) or ' +
                    gs16 +
                    ' (GS16) bytes, got ' +
                    body.length
            );
        }
        return command(OPCODES.STREAM_FRAME, body);
    }

    function encodeGetControllerInfo() {
        return command(OPCODES.GET_CONTROLLER_INFO); // C2
    }

    // get-file-count (0x80) — number of *.pat files in /patterns on the SD card.
    function encodeGetFileCount() {
        return command(OPCODES.GET_FILE_COUNT); // 80
    }

    // set-pattern-filename (0x83) — rename pattern at 1-based idx (0 = pattern.temp).
    // Returns new 1-based uint16 index after re-sort via decodeSetPatternFilenameResponse.
    // Body: idx u16, name_len, chars.
    function encodeSetPatternFilename(index, name) {
        requireInt(index, 'index');
        if (index < 0 || index > 0xffff) {
            throw new RangeError('index must be 0..65535, got ' + index);
        }
        const nameBytes = [];
        for (let i = 0; i < name.length; i++) nameBytes.push(name.charCodeAt(i) & 0xff);
        if (nameBytes.length === 0 || nameBytes.length > 63) {
            throw new RangeError('filename must be 1..63 chars, got ' + nameBytes.length);
        }
        const idx = u16le(index, 'index');
        return command(OPCODES.SET_PATTERN_FILENAME, [...idx, nameBytes.length, ...nameBytes]);
    }

    // get-firmware-info (0xE3) — read the 32-byte footer of /firmware/panel.bin.
    function encodeGetFirmwareInfo() {
        return command(OPCODES.GET_FIRMWARE_INFO); // E3
    }

    // g6-program-panel (0xC8) — reflash one panel from /firmware/panel.bin over
    // the SPI ISP path. `panelNumber` is 1-based (matches the panel-map labels);
    // the controller converts to its 0-based arena index. Long-running (stage to
    // LittleFS + reboot + OTA install), so give the transport a generous timeout.
    function encodeG6ProgramPanel(panelNumber) {
        if (panelNumber < 1) throw new RangeError('panelNumber is 1-based (>= 1)');
        return command(OPCODES.G6_PROGRAM_PANEL, [u8(panelNumber, 'panelNumber')]); // C8 n
    }

    // g6-verify-panel (0xC9) — CRC the panel's running app flash against the SD
    // footer (ISP_ENTER + ISP_VERIFY_CRC). Confirms a g6-program-panel install
    // actually took; no reboot, no flash write. `panelNumber` is 1-based.
    function encodeG6VerifyPanel(panelNumber) {
        if (panelNumber < 1) throw new RangeError('panelNumber is 1-based (>= 1)');
        return command(OPCODES.G6_VERIFY_PANEL, [u8(panelNumber, 'panelNumber')]); // C9 n
    }

    // get-pattern-filename (0x82) — filename for the 1-based pattern index on SD.
    function encodeGetPatternFilename(index) {
        requireInt(index, 'index');
        if (index < 1) {
            throw new RangeError('index must be >= 1 (1-based), got ' + index);
        }
        return command(OPCODES.GET_PATTERN_FILENAME, u16le(index, 'index')); // 82 lo hi
    }

    // get-pattern-info (0x88) — cheap header metadata for the 1-based pattern:
    // frame count, grayscale, geometry, arena/observer id, file size, and the
    // first frame's panel-0 duty cycle. A small framed reply (NOT the 0x84 bulk
    // path), so it sidesteps the bulk-download stall and needs no ALL_OFF.
    function encodeGetPatternInfo(index) {
        requireInt(index, 'index');
        if (index < 1) throw new RangeError('index must be >= 1 (1-based), got ' + index);
        return command(OPCODES.GET_PATTERN_INFO, u16le(index, 'index')); // 88 lo hi
    }

    // Block-read indexes from 0xFF00 up are not patterns but the manifest files in the card's
    // root, in the order GET_SD_ARCHIVE stores them (firmware kBlockRootFileBase). A file that
    // is not on the card answers SD_FILE_NOT_FOUND_STATUS, and the archive leaves it out.
    const SD_ROOT_FILES = [
        { index: 0xff00, name: 'MANIFEST.bin' },
        { index: 0xff01, name: 'MANIFEST.txt' }
    ];
    const SD_FILE_NOT_FOUND_STATUS = 5; // ControllerError CE_SD_FILE_ERROR
    const SD_ARCHIVE_MAX_ENTRIES = 258; // firmware kArchiveMaxEntries: 2 manifests + 256 patterns

    let crc32Table = null;
    function crc32(bytes) {
        if (!crc32Table) {
            crc32Table = new Uint32Array(256);
            for (let n = 0; n < 256; n++) {
                let c = n;
                for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
                crc32Table[n] = c >>> 0;
            }
        }
        let c = 0xffffffff;
        for (let i = 0; i < bytes.length; i++) c = crc32Table[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
        return (c ^ 0xffffffff) >>> 0;
    }

    /**
     * The ZIP that GET_SD_ARCHIVE (0x8A) streams, built on the host from files read in
     * blocks: byte for byte what the firmware sends for the same files in the same order
     * (CommandProcessor::serviceArchive). Stored entries (no compression) with data
     * descriptors; all dates and attributes are zero, so the same card gives the same bytes
     * and the same content hash on every host.
     * @param {{name: string, bytes: Uint8Array}[]} entries  names of 1..79 one-byte characters
     * @returns {Uint8Array}
     */
    function buildSdArchiveZip(entries) {
        if (!Array.isArray(entries)) throw new TypeError('entries must be an array');
        if (entries.length > SD_ARCHIVE_MAX_ENTRIES)
            throw new RangeError('at most ' + SD_ARCHIVE_MAX_ENTRIES + ' entries');
        const names = entries.map((e) => {
            const n = new Uint8Array(e.name.length);
            for (let i = 0; i < e.name.length; i++) {
                const ch = e.name.charCodeAt(i);
                // One byte per character, as decodePatternFilename() gives the name.
                if (ch < 1 || ch > 0xff)
                    throw new RangeError('entry name has a character outside one byte: ' + e.name);
                n[i] = ch;
            }
            if (n.length < 1 || n.length > 79)
                throw new RangeError('entry name must be 1..79 characters: ' + e.name);
            return n;
        });
        let total = 22;
        entries.forEach((e, i) => {
            total += 30 + names[i].length + e.bytes.length + 16 + 46 + names[i].length;
        });
        if (total > 0xffffffff) throw new RangeError('archive over 4 GiB');
        const out = new Uint8Array(total);
        const dv = new DataView(out.buffer);
        const crcs = [];
        const offsets = [];
        let o = 0;
        entries.forEach((e, i) => {
            const crc = crc32(e.bytes);
            crcs.push(crc);
            offsets.push(o);
            dv.setUint32(o, 0x04034b50, true); // local file header
            dv.setUint16(o + 4, 20, true); // version needed
            dv.setUint16(o + 6, 0x0008, true); // flags: sizes follow in a data descriptor
            dv.setUint16(o + 26, names[i].length, true);
            out.set(names[i], o + 30);
            o += 30 + names[i].length;
            out.set(e.bytes, o);
            o += e.bytes.length;
            dv.setUint32(o, 0x08074b50, true); // data descriptor
            dv.setUint32(o + 4, crc, true);
            dv.setUint32(o + 8, e.bytes.length, true);
            dv.setUint32(o + 12, e.bytes.length, true);
            o += 16;
        });
        const cdOffset = o;
        entries.forEach((e, i) => {
            dv.setUint32(o, 0x02014b50, true); // central directory entry
            dv.setUint16(o + 4, 20, true); // version made by
            dv.setUint16(o + 6, 20, true); // version needed
            dv.setUint16(o + 8, 0x0008, true);
            dv.setUint32(o + 16, crcs[i], true);
            dv.setUint32(o + 20, e.bytes.length, true);
            dv.setUint32(o + 24, e.bytes.length, true);
            dv.setUint16(o + 28, names[i].length, true);
            dv.setUint32(o + 42, offsets[i], true);
            out.set(names[i], o + 46);
            o += 46 + names[i].length;
        });
        dv.setUint32(o, 0x06054b50, true); // end of central directory
        dv.setUint16(o + 8, entries.length, true);
        dv.setUint16(o + 10, entries.length, true);
        dv.setUint32(o + 12, o - cdOffset, true);
        dv.setUint32(o + 16, cdOffset, true);
        return out;
    }

    function encodePurgeMemory() {
        return command(OPCODES.PURGE_MEMORY); // 8F
    }

    // delete-pattern-file (0x86) — delete the pattern at 1-based index.
    // index=0 deletes /patterns/pattern.temp if it exists.
    function encodeDeletePatternFile(index) {
        requireInt(index, 'index');
        if (index < 0 || index > 0xffff)
            throw new RangeError('index out of range [0, 65535], got ' + index);
        return command(OPCODES.DELETE_PATTERN_FILE, u16le(index, 'index')); // 86 lo hi
    }

    // set-ao-voltage (0xA0) — drive the MCP4725 DAC (BNC J27) to a DC level.
    // mv: 0–5000 millivolts; 0 drives DAC code 0 (0 V = effectively off).
    // Firmware converts: dacCode = mv * 4095 / 5000.
    function encodeSetAoVoltage(mv) {
        requireInt(mv, 'mv');
        if (mv < 0 || mv > 5000) {
            throw new RangeError('mv must be 0..5000, got ' + mv);
        }
        return command(OPCODES.SET_AO_VOLTAGE, u16le(mv, 'mv')); // A0 lo hi
    }

    // get-ao-voltage (0xA1) — read the AO level back from the DAC register (mV, uint16 LE).
    // It is the DAC's own value, quantized to 12 bits, not an echo of the last command;
    // the firmware answers status 1 "I2C read failed" when the DAC does not respond.
    function encodeGetAoVoltage() {
        return command(OPCODES.GET_AO_VOLTAGE); // A1
    }

    // set-digital-out (0xAA) — drive a "Digital IO n (5V)" BNC HIGH/LOW as a TTL output.
    // channel: 1 = "Digital IO 1 (5V)" (J3, D37), 2 = "Digital IO 2 (5V)" (J4, D35) —
    // channel number == board silkscreen number == rig io: port number.
    // channel 3 | 4 = "Digital IO 3/4 (5V)" (arena_10-14, arena_10-10 v2): accepted by
    // the firmware only while the pair is in output mode (SET_DIO34 mode 1, no
    // auto-promote) and only on a board that reports 0xCB flags bit 7 (`dio34`).
    // state: true/1 = HIGH, false/0 = LOW; anything else is refused ("0" is no LOW)
    function encodeSetDigitalOut(channel, state) {
        if (channel !== 1 && channel !== 2 && channel !== 3 && channel !== 4)
            throw new RangeError('channel must be 1..4, got ' + channel);
        if (![0, 1, true, false].includes(state))
            throw new RangeError('state must be 0 or 1, got ' + JSON.stringify(state));
        return command(OPCODES.SET_DIGITAL_OUT, [channel, state ? 1 : 0]); // AA ch state
    }

    // get-digital-out (0xAB) — read current state of both digital outputs.
    // Response payload: [do1_state, do2_state], each 0 (LOW) or 1 (HIGH).
    function encodeGetDigitalOut() {
        return command(OPCODES.GET_DIGITAL_OUT); // AB
    }

    // ── io_ext command set (#135; controllers advertising capability bit 5) ──
    // DIO role wire codes — the shared vocabulary with the rig YAML io: block
    // (js/plugin-registry.js RIG_IO_ROLES) and the firmware's DioRole enum.
    const DIO_ROLE_CODES = { off: 0, in_trigger: 1, out_programmable: 2, out_debug_framescan: 3 };
    const DIO_ROLE_NAMES = ['off', 'in_trigger', 'out_programmable', 'out_debug_framescan'];

    // set-dio-role (0xAC) — configure a "Digital IO n (5V)" BNC's role.
    // port: 1|2 (board silkscreen number == rig io: port == 0xAA channel).
    // role: a DIO_ROLE_CODES name string or its numeric code 0..3.
    function encodeSetDioRole(port, role) {
        if (port !== 1 && port !== 2) throw new RangeError('port must be 1 or 2, got ' + port);
        const code = typeof role === 'string' ? DIO_ROLE_CODES[role] : role;
        if (!Number.isInteger(code) || code < 0 || code > 3) {
            throw new RangeError(
                'role must be 0..3 or one of ' + DIO_ROLE_NAMES.join('/') + ', got ' + role
            );
        }
        return command(OPCODES.SET_DIO_ROLE, [port, code]); // AC port role
    }

    // get-dio-role (0xAD) — read both ports' roles + live pin levels (the BNC
    // level, through the translator, when the port is in an input role).
    function encodeGetDioRole() {
        return command(OPCODES.GET_DIO_ROLE); // AD
    }

    // ── "Digital IO 3 (5V)" / "Digital IO 4 (5V)" pair (fw src/DioPair.h) ───────────
    // The two ports share ONE direction line: both inputs (mode 0, boot default) or
    // both programmable outputs (mode 1, driven with SET_DIGITAL_OUT channel 3 | 4).
    // Input edge logging is per port: off | rising | falling | both. Each selected
    // edge becomes a telemetry STATE record of kind 15 (js/arena-telemetry.js).
    // Send 0xAE / 0xAF only when decodeFirmwareVersion().dio34 is set (0xCB flags bit 7).
    const DIO34_MODE_CODES = { inputs: 0, outputs: 1 };
    const DIO34_MODE_NAMES = ['inputs', 'outputs'];
    const DIO34_EDGE_CODES = { off: 0, rising: 1, falling: 2, both: 3 };
    const DIO34_EDGE_NAMES = ['off', 'rising', 'falling', 'both'];
    const DIO34_FLAG_PRESENT = 0x01; // this firmware BUILD drives the ports (a v1 arena_10-10 board still reports it)
    const DIO34_FLAG_RECORDING = 0x02; // telemetry events are on, so selected edges are recorded
    function _dio34Edge(v, label) {
        const code = typeof v === 'string' ? DIO34_EDGE_CODES[v] : v == null ? 0 : v;
        if (code !== 0 && code !== 1 && code !== 2 && code !== 3)
            throw new RangeError(
                label + ' must be 0..3 or one of ' + DIO34_EDGE_NAMES.join('/') + ', got ' + v
            );
        return code;
    }
    /** Pack the per-port edge choices into the wire `edges` byte (bits 1:0 port 3, 3:2 port 4). */
    function packDio34Edges(edge3, edge4) {
        return _dio34Edge(edge3, 'port 3 edges') | (_dio34Edge(edge4, 'port 4 edges') << 2);
    }
    // set-dio34 (0xAE). mode: 'inputs' | 'outputs' or 0 | 1. edge3 / edge4: an edge
    // name or code, inputs only — the firmware refuses outputs with edges != 0, and so
    // does this encoder (bits 7:4 of the byte are reserved for trigger actions).
    function encodeSetDio34(mode, edge3, edge4) {
        const m = typeof mode === 'string' ? DIO34_MODE_CODES[mode] : mode;
        if (m !== 0 && m !== 1)
            throw new RangeError('mode must be 0|1 or inputs/outputs, got ' + mode);
        const edges = packDio34Edges(edge3, edge4);
        if (m === 1 && edges !== 0)
            throw new RangeError('edge logging needs input mode (outputs take edges off/off)');
        return command(OPCODES.SET_DIO34, [m, edges]); // AE mode edges
    }
    // PWM on Digital IO 3/4 (firmware README "PWM on Digital IO 3/4", src/DioPair.h). Gate on
    // 0xC2 feature bit 9 (`dio34_pwm`) AND the reply's `present` flag (arena_12-18 has no such
    // ports). The pair must be in output mode (SET_DIO34 mode 1), else 0x92 is refused with
    // status 1 and a text. Duty is in thousandths (0 = static LOW, 1000 = static HIGH); the
    // period (100..1,000,000 us) is shared by both ports. Nothing is stored: a controller
    // reset gives 1000 us, duty 0, inputs. HOST TIMEOUT: a duty set with 0x92 drops to 0 when
    // the controller gets no command for `timeout_s` (10 s after a reset; the 14-byte reply of
    // the first PWM build has no timeout and keeps the duty). A level set with
    // SET_DIGITAL_OUT 0xAA on channel 3|4 (duty 0 / 1000) is not subject to the timeout.
    const DIO34_PWM_DUTY_MAX = 1000;
    const DIO34_PWM_PERIOD_MIN_US = 100;
    const DIO34_PWM_PERIOD_MAX_US = 1000000;
    const DIO34_PWM_PAYLOAD_BYTES = 14; // first PWM build: no host timeout
    const DIO34_PWM_PAYLOAD_BYTES_TIMEOUT = 16; // + timeout_s u8, timeouts u8
    function pwmChannel(ch) {
        if (ch !== 3 && ch !== 4) throw new RangeError('PWM channel must be 3 or 4, got ' + ch);
        return ch;
    }
    function pwmDuty(duty) {
        if (!Number.isInteger(duty) || duty < 0 || duty > DIO34_PWM_DUTY_MAX)
            throw new RangeError('PWM duty must be 0..1000 thousandths, got ' + duty);
        return [duty & 0xff, duty >> 8];
    }
    function pwmPeriod(us) {
        if (!Number.isInteger(us) || us < DIO34_PWM_PERIOD_MIN_US || us > DIO34_PWM_PERIOD_MAX_US)
            throw new RangeError('PWM period must be 100..1000000 us, got ' + us);
        return [us & 0xff, (us >>> 8) & 0xff, (us >>> 16) & 0xff, (us >>> 24) & 0xff];
    }
    function encodeGetDio34Pwm() {
        return command(OPCODES.GET_DIO34_PWM); // 93
    }
    /** Duty of one port: ch, duty u16. */
    function encodeSetDio34PwmDuty(ch, duty) {
        return command(OPCODES.SET_DIO34_PWM, [pwmChannel(ch)].concat(pwmDuty(duty)));
    }
    /** Period of BOTH ports: period_us u32. */
    function encodeSetDio34PwmPeriod(us) {
        return command(OPCODES.SET_DIO34_PWM, pwmPeriod(us));
    }
    /** Duty of one port and the shared period in one step: ch, duty u16, period_us u32. */
    function encodeSetDio34Pwm(ch, duty, us) {
        return command(
            OPCODES.SET_DIO34_PWM,
            [pwmChannel(ch)].concat(pwmDuty(duty), pwmPeriod(us))
        );
    }
    function decodeDio34Pwm(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < DIO34_PWM_PAYLOAD_BYTES) return null;
        const p = r.payload;
        if (p[0] !== 1) return null;
        const dv = new DataView(p.buffer, p.byteOffset, p.length);
        return {
            ver: p[0],
            present: !!(p[1] & 0x01), // this board has the ports
            outputs: !!(p[1] & 0x02), // the pair is in output mode
            running: !!(p[1] & 0x04), // the PWM timer is running
            duty3: dv.getUint16(2, true),
            duty4: dv.getUint16(4, true),
            periodUs: dv.getUint32(6, true),
            periods: dv.getUint32(10, true), // periods started since boot (diagnostic)
            // Host timeout (16-byte reply). null = a build without it: outputs keep running.
            timedOut: !!(p[1] & 0x08), // a duty was dropped by the timeout and none was set since
            timeoutS: p.length >= DIO34_PWM_PAYLOAD_BYTES_TIMEOUT ? p[14] : null, // 0 = off
            timeouts: p.length >= DIO34_PWM_PAYLOAD_BYTES_TIMEOUT ? p[15] : null // drops since boot (stops at 255)
        };
    }
    function encodeGetDio34() {
        return command(OPCODES.GET_DIO34); // AF
    }
    // get-dio34 (0xAF) reply, 7 B: flags · mode · edges · level3 · level4 ·
    // overflow_episodes u16 LE. `present` = the firmware build drives the ports (the
    // rig configuration decides whether the BNCs exist on an arena_10-10 board);
    // `recording` = selected edges are being written to the telemetry ring.
    const DIO34_PAYLOAD_BYTES = 7;
    function decodeDio34(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < DIO34_PAYLOAD_BYTES) return null;
        const p = r.payload;
        const edges = p[2];
        return {
            flags: p[0],
            present: !!(p[0] & DIO34_FLAG_PRESENT),
            recording: !!(p[0] & DIO34_FLAG_RECORDING),
            modeCode: p[1],
            mode: DIO34_MODE_NAMES[p[1]] || 'mode' + p[1],
            edges: edges,
            edge3: DIO34_EDGE_NAMES[edges & 0x03],
            edge4: DIO34_EDGE_NAMES[(edges >> 2) & 0x03],
            reservedEdgeBits: edges >> 4, // trigger actions (not implemented): 0 today
            level3: p[3] ? 1 : 0,
            level4: p[4] ? 1 : 0,
            overflowEpisodes: p[5] | (p[6] << 8)
        };
    }

    // set-ao-mode (0xA3) — 0/'programmable' (0xA0 levels + 0xA2 LUT) or
    // 1/'frame_number' (DAC tracks the SD-pattern frame position, 0–5 V
    // normalized; 0xA0/0xA2 are refused by firmware while active).
    function encodeSetAoMode(mode) {
        const code = mode === 'programmable' ? 0 : mode === 'frame_number' ? 1 : mode;
        if (code !== 0 && code !== 1) {
            throw new RangeError('mode must be 0/programmable or 1/frame_number, got ' + mode);
        }
        return command(OPCODES.SET_AO_MODE, [code]); // A3 mode
    }

    // get-analog-in (0xA4) — read both "Analog In n (±10V)" BNCs.
    function encodeGetAnalogIn() {
        return command(OPCODES.GET_ANALOG_IN); // A4
    }

    // ───────────────────────────── decoders ───────────────────────────────

    /**
     * get-controller-info (0xC2) reply -> {version, capability, capabilities[], mac,
     * featureBits, features[], featuresTruncated}, or null for a reply that is none of the
     * three shapes the firmware sends: {version, capability} (2 bytes), the same plus the
     * MAC (8 bytes), the same plus the feature bitmap [N, features[N]] (9 bytes or more).
     * A payload of 3 to 7 bytes is a reply that was cut, not old firmware: null.
     */
    function decodeControllerInfo(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 2) return null;
        if (r.payload.length > 2 && r.payload.length < 8) return null;
        const version = r.payload[0];
        const capability = r.payload[1];
        // Optional trailing MAC (6 bytes) — the controller's Ethernet MAC is
        // derived from the Teensy's burned-in unique ID, so it identifies the
        // physical setup. Older firmware sends only {version, capability};
        // mac is null then (tolerant extension, see firmware issue).
        let mac = null;
        if (r.payload.length >= 8) {
            mac = Array.from(r.payload.slice(2, 8))
                .map((b) => b.toString(16).padStart(2, '0').toUpperCase())
                .join(':');
        }
        // Optional feature bitmap [N, features[N]] after the MAC. Valid only when
        // the payload holds all N bytes; a truncated bitmap reads as no features, and
        // `featuresTruncated` says so (a reply that was cut is not old firmware).
        let featureBits = null;
        let features = [];
        let featuresTruncated = false;
        if (r.payload.length >= 9) {
            const n = r.payload[8];
            featuresTruncated = n > 0 && r.payload.length < 9 + n;
            if (n > 0 && r.payload.length >= 9 + n) {
                featureBits = 0;
                for (let i = 0; i < Math.min(n, 4); i++) {
                    featureBits |= r.payload[9 + i] << (8 * i);
                }
                featureBits >>>= 0;
                features = FEATURE_NAMES.filter(([bit]) => featureBits & (1 << bit)).map(
                    ([, name]) => name
                );
            }
        }
        return { version, capability, mac, featureBits, features, featuresTruncated };
    }

    /**
     * panel-inventory-scan (0xD0): [D0 action]. action 0 = presence only
     * (panels still present keep their fingerprint), 1 = presence + restart the
     * fingerprint sweep. Needs ALL_OFF (else status 10) and no SD transfer.
     * Replies with 0xD1 page 0 (echo 0xD0). Gate on feature 'panel_inventory'.
     */
    function encodePanelInventoryScan(action) {
        requireInt(action, 'action');
        if (action !== 0 && action !== 1) {
            throw new RangeError('action must be 0 (presence) or 1 (presence + fingerprints)');
        }
        return command(OPCODES.PANEL_INVENTORY_SCAN, [action]);
    }

    /**
     * get-panel-inventory (0xD1): [D1] or [D1 first]. `first` = 0-based
     * index of the page's first panel (32 per page). Pure read, always allowed.
     */
    function encodeGetPanelInventory(first) {
        if (first === undefined || first === null) {
            return command(OPCODES.GET_PANEL_INVENTORY);
        }
        requireInt(first, 'first');
        if (first < 0 || first > 255) throw new RangeError('first must be 0..255');
        return command(OPCODES.GET_PANEL_INVENTORY, [first]);
    }

    /**
     * 0xD1 page (also the 0xD0 reply) -> {version, panelCount, flags, flagNames,
     * first, n, refCrc32, fpLen, ageMs, scanId, entries[{panel, status, statusName,
     * crc32}]} or null. Header (18 B, LE): version=1, panel_count, flags, first, n,
     * ref_crc32 u32, fp_len u32, age_ms u32, scan_id; then n × {status u8, crc32
     * u32}. `panel` is the 1-based panel number (first + k + 1), the numbering
     * 0xC8/0xC9 use. `scanId` changes on every presence scan: the pages of one
     * multi-page read must agree, else re-read (firmware PanelInventory.h).
     */
    function decodePanelInventory(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok) return null;
        const p = r.payload;
        if (p.length < 18 || p[0] !== 1) return null;
        const n = p[4];
        if (p.length !== 18 + 5 * n) return null;
        const u32 = (o) => (p[o] | (p[o + 1] << 8) | (p[o + 2] << 16) | (p[o + 3] << 24)) >>> 0;
        const flags = p[2];
        const first = p[3];
        const entries = [];
        for (let k = 0; k < n; k++) {
            const o = 18 + 5 * k;
            const status = p[o];
            entries.push({
                panel: first + k + 1,
                status,
                statusName: PANEL_STATUS_NAMES[status] || 'status_' + status,
                crc32: u32(o + 1)
            });
        }
        return {
            version: p[0],
            panelCount: p[1],
            flags,
            flagNames: Object.keys(PANEL_INVENTORY_FLAGS).filter(
                (k) => flags & PANEL_INVENTORY_FLAGS[k]
            ),
            first,
            n,
            refCrc32: u32(5),
            fpLen: u32(9),
            ageMs: u32(13),
            scanId: p[17],
            entries
        };
    }

    // get-frame-position (0x72) — Mode-3 current frame index + open pattern's frame count.
    function encodeGetFramePosition() {
        return command(OPCODES.GET_FRAME_POSITION); // 72
    }
    // Reply: cur_frame_index u16 LE, frame_count u16 LE.
    function decodeFramePosition(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 4) return null;
        const m = r.payload;
        return { index: m[0] | (m[1] << 8), frameCount: m[2] | (m[3] << 8) };
    }

    // get-health (0xCA) — controller health counters (fw #50 soak/post-mortem probe).
    function encodeGetHealth() {
        return command(OPCODES.GET_HEALTH); // CA
    }

    // Reply payload (schema ver 1, 55 bytes, all little-endian; cumulative counters,
    // nothing clears on read):
    //   ver u8 · flags u8 (bit0 sd_mounted, bit1 pattern_open, bit2 display_active,
    //   bit3 breadcrumb_valid) · uptime_ms u32 · loop_count u32 · loop_max_us u32 ·
    //   loop_max_1s_us u32 · sd_reads u32 · sd_read_max_us u32 · sd_err u8 ·
    //   sd_err_data u32 · frames_sent u32 · isr_count u32 · cmd70_count u32 ·
    //   state u8 · cur_frame u16 · reset_cause u32 (SRC_SRSR at boot) ·
    //   prev_breadcrumb u8 · prev_breadcrumb_us u32
    // The breadcrumb is what the PREVIOUS boot was doing when it last wrote it
    // (survives SYSTEM_RESET 0x01, not a power cycle). Returns null on a bad/short
    // reply; tolerant of longer payloads — the shipped firmware appends an 11-byte
    // slowest-op tail (66 B total, decoded below when present).
    // Version 6 of the record, the one every G6 controller sends. A later version may add
    // bytes behind it; the offsets never move.
    const HEALTH_VERSION = 6;
    const HEALTH_PAYLOAD_BYTES = 140;
    const HEALTH_BREADCRUMB_OPS = [
        'idle',
        'sd_read',
        'spi_transfer',
        'usb_write',
        'command',
        'sd_open',
        // fw fb11681: sub-ops inside handleSetFramePosition (arg = 0x70)
        'cmd_disarm_timer',
        'cmd_preload',
        'cmd_arm_timer',
        'cmd_respond'
    ];
    // ids 4–7 = driver-vector trampolines added by the free-running build (fw eca07f6+): usb = IRQ_USB1,
    // sdhc = IRQ_SDHC1, lpspi = IRQ_LPSPI3/4, pit = IRQ_PIT (the refresh timer's own interrupt).
    const HEALTH_ISR_NAMES = [
        'none',
        'refresh_timer',
        'spi_dma',
        'watchdog',
        'usb',
        'sdhc',
        'lpspi',
        'pit'
    ];
    const HEALTH_LOAD_SECTIONS = ['input', 'commands', 'display', 'background', 'output'];
    function decodeHealth(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < HEALTH_PAYLOAD_BYTES) return null;
        const m = r.payload;
        let o = 0;
        const u8 = () => m[o++];
        const u16 = () => {
            const v = m[o] | (m[o + 1] << 8);
            o += 2;
            return v;
        };
        const u32 = () => {
            const v = (m[o] | (m[o + 1] << 8) | (m[o + 2] << 16) | (m[o + 3] << 24)) >>> 0;
            o += 4;
            return v;
        };
        const ver = u8();
        if (ver < HEALTH_VERSION) return null;
        const flags = u8();
        const h = {
            ver,
            flags,
            sdMounted: !!(flags & 0x01),
            patternOpen: !!(flags & 0x02),
            displayActive: !!(flags & 0x04),
            breadcrumbValid: !!(flags & 0x08),
            uptimeMs: u32(),
            loopCount: u32(),
            loopMaxUs: u32(),
            loopMax1sUs: u32(),
            sdReads: u32(),
            sdReadMaxUs: u32(),
            sdErr: u8(),
            sdErrData: u32(),
            framesSent: u32(),
            isrCount: u32(),
            cmd70Count: u32(),
            state: u8(),
            curFrame: u16(),
            resetCause: u32(),
            prevBreadcrumb: u8(),
            prevBreadcrumbUs: u32()
        };
        h.prevBreadcrumbOp = HEALTH_BREADCRUMB_OPS[h.prevBreadcrumb] || 'op_' + h.prevBreadcrumb;
        // A host-commanded
        // SYSTEM_RESET is itself a dispatched command, so `prevBreadcrumb` after a
        // 0x01 always reads "command 0x01" — the firmware therefore also keeps
        // the single SLOWEST op + duration of the previous boot (and of this one).
        //   prev_breadcrumb_arg u8 (opcode when prev op = command) · prev_slow_op u8 ·
        //   prev_slow_us u32 · slow_op u8 · slow_us u32
        h.prevBreadcrumbArg = u8();
        h.prevSlowOp = u8();
        h.prevSlowUs = u32();
        h.slowOp = u8();
        h.slowUs = u32();
        h.prevSlowOpName = HEALTH_BREADCRUMB_OPS[h.prevSlowOp] || 'op_' + h.prevSlowOp;
        h.slowOpName = HEALTH_BREADCRUMB_OPS[h.slowOp] || 'op_' + h.slowOp;
        // Which ISR the previous boot was inside when it
        // died, the stacked PC/LR captured by the watchdog's pre-reset IRQ, and the
        // watchdog state of this boot.
        h.prevIsrLast = u8();
        h.prevIsrLastName = HEALTH_ISR_NAMES[h.prevIsrLast] || 'isr_' + h.prevIsrLast;
        h.prevIsrCount = u32();
        h.prevWdogPc = u32();
        h.prevWdogLr = u32();
        h.wdogFlags = u8();
        h.isrLast = u8();
        h.isrLastName = HEALTH_ISR_NAMES[h.isrLast] || 'isr_' + h.isrLast;
        h.isrLastCount = u32(); // interrupts of any kind (isrCount: of the refresh timer)
        h.wdogKicks = u32();
        h.wdogArmed = !!(h.wdogFlags & 0x01);
        h.prevResetWasWatchdog = !!(h.wdogFlags & 0x02);
        h.prevPcCaptured = !!(h.wdogFlags & 0x04);
        h.wdogCompiledIn = !!(h.wdogFlags & 0x08);
        h.wdogSuspended = !!(h.wdogFlags & 0x10);
        h.wdogStarving = !!(h.wdogFlags & 0x20);
        h.wdogConfigFailed = !!(h.wdogFlags & 0x40);
        h.prevWdogPcHex = h.prevPcCaptured
            ? '0x' + h.prevWdogPc.toString(16).padStart(8, '0')
            : null;
        h.prevWdogLrHex = h.prevPcCaptured
            ? '0x' + h.prevWdogLr.toString(16).padStart(8, '0')
            : null;
        // The RTWDOG control register as read at boot (reset
        // default, expected 0x2520) and live — the hardware's own word on whether the
        // watchdog is enabled (CS bit 7 EN), independent of the firmware's flags.
        h.wdogCsBoot = u32();
        h.wdogCsNow = u32();
        h.wdogCsBootHex = '0x' + h.wdogCsBoot.toString(16);
        h.wdogCsNowHex = '0x' + h.wdogCsNow.toString(16);
        h.wdogHwEnabled = !!(h.wdogCsNow & 0x80);
        h.wdogHwInt = !!(h.wdogCsNow & 0x40);
        h.wdogHwUpdate = !!(h.wdogCsNow & 0x20);
        h.wdogHwRcs = !!(h.wdogCsNow & 0x400);
        h.wdogHwCmd32 = !!(h.wdogCsNow & 0x2000);
        // The RTWDOG clock is measured at boot (128 kHz/256
        // ≈ 500 Hz on this silicon, not the 125 Hz the datasheet's LPO implies) and
        // TOVAL derived from it; `wdogVerify` bits explain any config complaint.
        h.wdogTickHz = u32();
        h.wdogTovalNow = u32();
        h.wdogVerify = u8();
        h.wdogTimeoutS = h.wdogTickHz
            ? Math.round((h.wdogTovalNow / h.wdogTickHz) * 100) / 100
            : null;
        h.wdogVerifyRcsTimeout = !!(h.wdogVerify & 0x01);
        h.wdogVerifyEnMismatch = !!(h.wdogVerify & 0x02);
        h.wdogVerifyTovalMismatch = !!(h.wdogVerify & 0x04);
        h.wdogVerifyTickFallback = !!(h.wdogVerify & 0x08);
        h.wdogVerifyKeyRetry = !!(h.wdogVerify & 0x10);
        // WDOG3_CNT read before/after each refresh (min/max since
        // boot) and live — settles whether the ~190-tick expiry offset is a comparator
        // constant, a non-zero refresh base, or refreshes being ignored.
        h.wdogCntBeforeMax = u16();
        h.wdogCntAfterMin = u16();
        h.wdogCntAfterMax = u16();
        h.wdogCntNow = u16();
        // CPU load estimate (src/Health.h): share of the last
        // completed ~1 s window spent above the loop's idle floor, in permille.
        const w = (at) => m[at] | (m[at + 1] << 8);
        h.load = {
            busyPermille: w(114), // all sections; 1000 = no time at the idle floor
            busyPermilleMax: w(116), // highest window since boot
            isrPermille: w(118), // inside wrapped interrupts (already part of busy)
            sectionPermille: {
                input: w(120),
                commands: w(122),
                display: w(124), // SD frame reads + panel transfers
                background: w(126),
                output: w(128)
            },
            loopsPerS: (w(130) | (w(132) << 16)) >>> 0,
            windowMs: w(134), // 1000 when healthy, longer under heavy load
            windows: w(136), // completed since boot (saturates); 0 = nothing published yet
            windowsDropped: w(138) // a section ran over 6 s; that window was discarded
        };
        return h;
    }

    // get-crashreport (0xCC, fw fb11681) — raw top 128 B of OCRAM: PJRC's
    // arm_fault_info_struct {len, ipsr, cfsr, hfsr, mmfar, bfar, ret_addr, xpsr,
    // temp f32, time, crc} (44 B) written by the core's fault handler, then PJRC's
    // own breadcrumb words at +0x40. Never cleared by the read. Gate on the 0xCB
    // crash-report flag (bit 3, `decodeFirmwareVersion().crashReport`), NOT the
    // telemetry bit.
    function encodeGetCrashReport() {
        return command(OPCODES.GET_CRASHREPORT); // CC
    }
    const CRASHREPORT_PAYLOAD_BYTES = 128;
    function decodeCrashReport(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 44) return null;
        const m = r.payload;
        const dv = new DataView(m.buffer, m.byteOffset, m.byteLength);
        const u = (o) => dv.getUint32(o, true);
        const c = {
            len: u(0),
            ipsr: u(4),
            cfsr: u(8),
            hfsr: u(12),
            mmfar: u(16),
            bfar: u(20),
            retAddr: u(24),
            xpsr: u(28),
            tempC: dv.getFloat32(32, true),
            time: u(36),
            crc: u(40),
            rawHex: Array.from(m)
                .map((b) => b.toString(16).padStart(2, '0'))
                .join('')
        };
        // PJRC's fault handler stores len = sizeof(struct)/4 = 11 WORDS (startup.c),
        // and isvalid() checks that plus a CRC (the core's private detail). We check
        // the length (accepting a byte count too, defensively) and decode the fault
        // bits so a reader does not need the datasheet.
        c.present = (c.len === 11 || c.len === 44) && c.ipsr !== 0;
        c.faultName =
            c.ipsr === 3
                ? 'HardFault'
                : c.ipsr === 4
                  ? 'MemManage'
                  : c.ipsr === 5
                    ? 'BusFault'
                    : c.ipsr === 6
                      ? 'UsageFault'
                      : c.ipsr
                        ? 'exception_' + c.ipsr
                        : null;
        c.retAddrHex = '0x' + c.retAddr.toString(16).padStart(8, '0');
        if (m.length >= 0x40 + 4) {
            c.pjrcBreadcrumbMask = u(0x40);
            c.pjrcBreadcrumbs = [];
            for (let i = 0; i < 6 && 0x44 + i * 4 + 4 <= m.length; i++)
                c.pjrcBreadcrumbs.push(u(0x44 + i * 4));
        }
        return c;
    }

    // get-firmware-version (0xCB) — the controller's BUILD identity, compiled in
    // by the firmware's PlatformIO pre-script. Ships with GET_HEALTH; older
    // firmware answers an unknown opcode with an error GLYPH on the arena, so
    // hosts must gate this on capability bit 7 (`health`).
    function encodeGetFirmwareVersion() {
        return command(OPCODES.GET_FIRMWARE_VERSION); // CB
    }
    // Payload (46 B): ver u8 · rows u8 · cols u8 · flags u8 (bit0 dirty tree,
    // bit1 DEBUG_SERIAL build) · sha[8] ASCII · date[10] "YYYY-MM-DD" · branch[24]
    // ASCII, space/NUL padded. `label` is the one-line form the Studio records in
    // run_metadata.firmware, e.g. "06a6f25 2x10 2026-09-12 feat/controller-health".
    const FIRMWARE_VERSION_PAYLOAD_BYTES = 46;
    function decodeFirmwareVersion(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < FIRMWARE_VERSION_PAYLOAD_BYTES) return null;
        const m = r.payload;
        const ascii = (from, len) =>
            Array.from(m.subarray(from, from + len))
                .map((b) => (b >= 0x20 && b < 0x7f ? String.fromCharCode(b) : ''))
                .join('')
                .trim();
        const v = {
            ver: m[0],
            rows: m[1],
            cols: m[2],
            flags: m[3],
            dirty: !!(m[3] & 0x01),
            debug: !!(m[3] & 0x02),
            telemetry: !!(m[3] & 0x04), // ring buffer (0xA8/0xA9) present — the ONLY gate for SET_TELEMETRY
            crashReport: !!(m[3] & 0x08), // GET_CRASHREPORT 0xCC + GET_HEALTH ver 2 (fw fb11681+): the ONLY gate for 0xCC
            freeRunningTimer: !!(m[3] & 0x10), // fw eca07f6+: SET_FRAME_POSITION never disarms/re-arms the refresh timer
            sdFastPath: !!(m[3] & 0x20), // fw 200fada+: O(1) seeks, same-index skip, 26 B FRAME (ring v2), GET_SD_INFO 0xCD — the ONLY gate for 0xCD
            sdDiag: !!(m[3] & 0x40), // fw 2c83f45+: SET_SD_DIAG 0xCE + STATE kind 14 — the ONLY gate for 0xCE
            dio34: !!(m[3] & 0x80), // SET_DIO34 0xAE / GET_DIO34 0xAF + 0xAA channel 3|4 + STATE kind 15 — the ONLY gate for them
            rowsSetting: m[0] >= 2, // ver 2+: `rows` is the ACTIVE row count and GET/SET_ACTIVE_ROWS answer — the ONLY gate for them
            sha: ascii(4, 8),
            date: ascii(12, 10),
            branch: ascii(22, 24)
        };
        v.arena = v.rows + 'x' + v.cols;
        v.label =
            (v.sha || 'unknown') +
            (v.dirty ? '*' : '') +
            ' ' +
            v.arena +
            ' ' +
            (v.date || '?') +
            (v.branch ? ' ' + v.branch : '') +
            (v.debug ? ' (debug)' : '') +
            (v.freeRunningTimer ? ' freerun' : '') +
            (v.sdFastPath ? ' sdfast' : '');
        return v;
    }

    // Active panel rows (fw src/ArenaRows.h). One build drives 1..N of its panel
    // rows; the count is a setting in the controller's EEPROM (survives resets and
    // firmware uploads). Frames (0x32), SD patterns and 0xCB `rows` all follow it,
    // so re-read 0xCB after a set. Send both only when
    // decodeFirmwareVersion().rowsSetting is set.
    const ACTIVE_ROWS_PAYLOAD_BYTES = 4;
    const ACTIVE_ROWS_SOURCE_NAMES = ['default', 'stored', 'damaged']; // 0 nothing stored (all rows) · 1 EEPROM · 2 damaged record (all rows)
    function encodeGetActiveRows() {
        return command(OPCODES.GET_ACTIVE_ROWS);
    }
    // rows 1..buildRows stores and applies; rows 0 ERASES the setting (back to all
    // rows of the build). Refused while the display runs (CE_DISPLAY_ACTIVE) or
    // during an SD transfer: send STOP_DISPLAY first. `buildRows` (optional) is
    // GET_ACTIVE_ROWS byte 1; when given, a larger value is refused here.
    function encodeSetActiveRows(rows, buildRows) {
        requireInt(rows, 'rows');
        const max = buildRows == null ? 255 : buildRows;
        if (buildRows != null) requireInt(buildRows, 'buildRows');
        if (rows < 0 || rows > max) {
            throw new RangeError('rows must be 0 (erase) or 1..' + max + ', got ' + rows);
        }
        return command(OPCODES.SET_ACTIVE_ROWS, [rows]);
    }
    // Reply of both commands → { rows, buildRows, cols, source, sourceName, stored }
    // or null (error status, short payload, or values a controller cannot report).
    function decodeActiveRows(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < ACTIVE_ROWS_PAYLOAD_BYTES) return null;
        const p = r.payload;
        if (!(p[0] >= 1 && p[0] <= p[1] && p[2] > 0)) return null;
        return {
            rows: p[0],
            buildRows: p[1],
            cols: p[2],
            source: p[3],
            sourceName: ACTIVE_ROWS_SOURCE_NAMES[p[3]] || 'source' + p[3],
            stored: p[3] === 1
        };
    }

    // get-panel-reply-stats (0xD4) — the controller's count of what every panel answered
    // to every frame (firmware README "Panel reply check"). Gate on feature bit 3
    // (`panel_reply_check`). Nothing is clear-on-read; the counters are 32-bit and wrap,
    // so a poller takes differences. Allowed while the display runs.
    function encodeGetPanelReplyStats(panel) {
        if (panel === undefined || panel === null) return command(OPCODES.GET_PANEL_REPLY_STATS); // D4
        if (!Number.isInteger(panel) || panel < 1 || panel > 255)
            throw new Error('encodeGetPanelReplyStats: panel must be 1..255');
        return command(OPCODES.GET_PANEL_REPLY_STATS, [panel]); // D4 panel
    }
    const PANEL_REPLY_CLASS_NAMES = {
        0: 'match',
        1: 'empty',
        2: 'none',
        3: 'mismatch',
        5: 'psram_empty',
        6: 'psram_none',
        7: 'psram_mismatch'
    };
    const PANEL_REPLY_SUMMARY_FIXED_BYTES = 69;
    const PANEL_REPLY_ONE_BYTES = 43;
    const hexBytes = (p, o, n) =>
        Array.from(p.subarray(o, o + n), (b) => b.toString(16).padStart(2, '0')).join(' ');
    // Summary: 69 + 2 × panels_max bytes. → null unless ok, version 1 and the exact length.
    // `badPerPanel[i]` = empty + none + mismatch of panel i + 1, saturating at 65535.
    function decodePanelReplySummary(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < PANEL_REPLY_SUMMARY_FIXED_BYTES) return null;
        const p = r.payload;
        if (p[0] !== 1 || p.length !== PANEL_REPLY_SUMMARY_FIXED_BYTES + 2 * p[3]) return null;
        const dv = new DataView(p.buffer, p.byteOffset, p.length);
        const u = (o) => dv.getUint32(o, true);
        const badPerPanel = [];
        for (let i = 0; i < p[3]; i++)
            badPerPanel.push(dv.getUint16(PANEL_REPLY_SUMMARY_FIXED_BYTES + 2 * i, true));
        return {
            ver: p[0],
            checkOn: !!(p[1] & 1),
            panels: p[2],
            panelsMax: p[3],
            checked: u(4),
            match: u(8),
            empty: u(12),
            none: u(16),
            mismatch: u(20),
            psramEmpty: u(24),
            psramNone: u(28),
            psramMismatch: u(32),
            absent: u(36),
            unchecked: u(40),
            shift: [u(44), u(48), u(52)],
            lastBadPanel: p[56] === 0xff ? null : p[56] + 1, // 1-based here; 0-based on the wire
            lastBadClass: p[57] === 0xff ? null : p[57],
            lastBadRawHex: hexBytes(p, 58, 4),
            lastBadExpHex: hexBytes(p, 62, 3),
            lastBadMs: u(65),
            badPerPanel
        };
    }
    // One panel, 43 bytes. → null unless ok, version 1 and 43 bytes.
    function decodePanelReplyOne(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length !== PANEL_REPLY_ONE_BYTES) return null;
        const p = r.payload;
        if (p[0] !== 1) return null;
        const dv = new DataView(p.buffer, p.byteOffset, p.length);
        const u = (o) => dv.getUint32(o, true);
        return {
            ver: p[0],
            panel: p[1],
            addressed: !!(p[2] & 1),
            known: !!(p[2] & 2),
            inventoryAbsent: !!(p[2] & 4),
            lastClass: p[3] === 0xff ? null : p[3],
            lastClassName: p[3] === 0xff ? null : PANEL_REPLY_CLASS_NAMES[p[3]] || 'class ' + p[3],
            match: u(4),
            empty: u(8),
            none: u(12),
            mismatch: u(16),
            psramEmpty: u(20),
            psramNone: u(24),
            psramMismatch: u(28),
            absent: u(32),
            lastRawHex: hexBytes(p, 36, 4),
            lastExpHex: hexBytes(p, 40, 3)
        };
    }

    // get-panel-tail (0xD8) — the latest values every panel sent in its reply tail:
    // temperature, status flags, error events (firmware README "GET_PANEL_TAIL"). Gate on
    // feature bit 8 (`panel_tail`). The controller answers from memory: no panel traffic,
    // allowed while the display runs. The values are current only while the display runs
    // with the reply check on, so read the age. Every request writes a CMD record to the
    // telemetry ring: poll about once a second, not faster.
    function encodeGetPanelTail(panel) {
        if (panel === undefined || panel === null) return command(OPCODES.GET_PANEL_TAIL); // D8
        if (!Number.isInteger(panel) || panel < 1 || panel > 255)
            throw new Error('encodeGetPanelTail: panel must be 1..255');
        return command(OPCODES.GET_PANEL_TAIL, [panel]); // D8 panel
    }
    // Status flags a panel reports (bit → name), in bit order.
    const PANEL_TAIL_FLAGS = [
        [0x01, 'restarted'],
        [0x02, 'error_showing'],
        [0x04, 'error_event'],
        [0x08, 'queue_drop'],
        [0x10, 'scan_fault'],
        [0x20, 'psram_missing']
    ];
    const panelTailFlagNames = (flags) =>
        PANEL_TAIL_FLAGS.filter(([bit]) => flags & bit).map(([, name]) => name);
    // The glyph a panel shows for an error event code (null = no event).
    function panelErrorName(code) {
        if (code === null || code === undefined) return null;
        if (code === 0) return 'ERR';
        return code < 100 ? 'PE' + String(code).padStart(2, '0') : 'CE';
    }
    const PANEL_TAIL_ONE_BYTES = 41;
    // Table: 4-byte header + 4 bytes per panel of the build. → null unless ok, version 1
    // and a whole number of records. A row's tempC / flags / tempAgeS are null while the
    // panel has not sent that value; tempAgeS 25.4 means 25.4 s or more.
    function decodePanelTailTable(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 4) return null;
        const p = r.payload;
        if (p[0] !== 1 || (p.length - 4) % 4) return null;
        const panelsMax = (p.length - 4) / 4;
        if (p[3] > panelsMax) return null;
        const dv = new DataView(p.buffer, p.byteOffset, p.length);
        const rows = [];
        for (let i = 0; i < panelsMax; i++) {
            const temp = dv.getUint16(4 + 4 * i, true);
            const status = p[6 + 4 * i];
            const age = p[7 + 4 * i];
            if ((temp === 0xffff) !== (age === 0xff)) return null;
            rows.push({
                panel: i + 1,
                tempC: temp === 0xffff ? null : temp / 10,
                flags: status === 0xff ? null : status,
                flagNames: status === 0xff ? [] : panelTailFlagNames(status),
                tempAgeS: age === 0xff ? null : age / 10
            });
        }
        return {
            ver: p[0],
            checkOn: !!(p[1] & 1),
            logging: !!(p[1] & 2),
            tempPeriod: p[2],
            panels: p[3],
            panelsMax,
            rows
        };
    }
    // One panel, 41 bytes. Ages are milliseconds, null = never. → null unless ok,
    // version 1 and 41 bytes.
    function decodePanelTailOne(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length !== PANEL_TAIL_ONE_BYTES) return null;
        const p = r.payload;
        if (p[0] !== 1) return null;
        const dv = new DataView(p.buffer, p.byteOffset, p.length);
        const u = (o) => dv.getUint32(o, true);
        const age = (o) => (u(o) === 0xffffffff ? null : u(o));
        const temp = dv.getUint16(3, true);
        const err = p[6] === 0xff ? null : p[6];
        return {
            ver: p[0],
            panel: p[1],
            addressed: !!(p[2] & 1),
            inventoryAbsent: !!(p[2] & 2),
            tempC: temp === 0xffff ? null : temp / 10,
            flags: p[5] === 0xff ? null : p[5],
            flagNames: p[5] === 0xff ? [] : panelTailFlagNames(p[5]),
            lastError: err,
            lastErrorName: panelErrorName(err),
            tempAgeMs: age(7),
            statusAgeMs: age(11),
            errorAgeMs: age(15),
            accepted: u(19),
            rejected: u(23),
            stale: u(27),
            unknown: u(31),
            errorEvents: dv.getUint16(35, true),
            match: u(37)
        };
    }

    // get-panel-diag (0xD6) — ONE panel's diagnostics record: die temperature and
    // counters. Gate on 0xC2 feature bit 6 (`panel_diag`). Two more rules the
    // controller cannot enforce for the host:
    //   · A panel whose firmware lacks the query reads it as a wrong protocol
    //     version and shows the PE04 glyph. The controller cannot tell which
    //     firmware a panel runs, so the HOST decides which positions to ask.
    //   · After a failed query (status 1 "no valid reply: …") the panel may still
    //     be waiting for its read: send STOP_DISPLAY before the next query.
    // Refused with status 10 while the display runs, and with status 1 while the
    // inventory's background fingerprint sweep is still going.
    function encodeGetPanelDiag(panel) {
        if (!Number.isInteger(panel) || panel < 1 || panel > 255)
            throw new Error('encodeGetPanelDiag: panel must be 1..255');
        return command(OPCODES.GET_PANEL_DIAG, [panel]); // D6 panel
    }
    // Reply payload: [panel status u8, record[20]]. The record belongs to the
    // PANEL firmware (format 1, little-endian): temperatures are i16 in 0.1 °C,
    // -32768 = no sample yet. On a quiet bus the panel samples once per query,
    // so `tempAvgC` covers the last eight queries. → null unless ok, 21 bytes
    // and format 1.
    const PANEL_DIAG_PAYLOAD_BYTES = 21;
    const PANEL_DIAG_FORMAT = 1;
    function decodePanelDiag(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < PANEL_DIAG_PAYLOAD_BYTES) return null;
        const p = r.payload;
        if (p[1] !== PANEL_DIAG_FORMAT) return null;
        const dv = new DataView(p.buffer, p.byteOffset + 1, 20);
        const temp = (o) => {
            const v = dv.getInt16(o, true);
            return v === -32768 ? null : v / 10;
        };
        return {
            panelStatus: p[0],
            format: p[1],
            tempAvgC: temp(1),
            tempLastC: temp(3),
            samples: dv.getUint16(5, true),
            msgCount: dv.getUint32(7, true),
            queueDrops: dv.getUint16(11, true),
            errorsShown: dv.getUint16(13, true),
            framesSkipped: dv.getUint16(15, true),
            sampleUsMax: dv.getUint8(17),
            scanFaults: dv.getUint16(18, true)
        };
    }

    // get-sd-info (0xCD) — the SD CARD's identity (CID/CSD, cached by SdFat at
    // mount, so O(1)) plus volume geometry. Every stall measurement / card
    // comparison must be attributable to a physical card. Gate on 0xCB flags
    // bit 5 (`sdFastPath`).
    function encodeGetSdInfo() {
        return command(OPCODES.GET_SD_INFO); // CD
    }
    // set-sd-diag (0xCE) — bench A/B switches for the causal test of the SD-card
    // stalls: bit0 legacy seek (the NEXT pattern open skips contiguousRange →
    // FAT-chain-walking seeks), bit1 no same-index skip (every 0x70 reads). Both
    // off at boot; readback = GET_SD_INFO byte 29. Gate on 0xCB flags bit 5.
    const SD_DIAG_LEGACY_SEEK = 0x01;
    const SD_DIAG_NO_SAME_INDEX_SKIP = 0x02;
    function encodeSetSdDiag(flags) {
        const f = u8(flags, 'sd diag flags');
        if (f & ~0x03) throw new RangeError('sd diag flags: bits 2-7 are reserved');
        return command(OPCODES.SET_SD_DIAG, [f]); // CE flags
    }
    // Payload (30 B): ver u8 · flags u8 (bit0 mounted, bit1 CID valid, bit2 CSD
    // valid) · card_type u8 · fat_type u8 (12/16/32, 64 = exFAT) · sectors u32 ·
    // bytes_per_cluster u32 · cid[16] raw · sd_status_maint u8 (0xFF = not read) ·
    // reserved u8. Status 1 (no card) still carries the payload.
    const SD_INFO_PAYLOAD_BYTES = 30;
    // SD manufacturer IDs (CID byte 0) — the common ones; unknown → hex.
    const SD_MANUFACTURERS = {
        0x01: 'Panasonic',
        0x02: 'Toshiba/Kioxia',
        0x03: 'SanDisk',
        0x09: 'ATP',
        0x13: 'KingMax',
        0x1b: 'Samsung',
        0x1d: 'ADATA',
        0x27: 'Phison',
        0x28: 'Lexar',
        0x31: 'Silicon Power',
        0x41: 'Kingston',
        0x5d: 'Swissbit',
        0x6f: 'STMicro',
        0x74: 'Transcend',
        0x76: 'Patriot',
        0x82: 'Sony/Gobe',
        0x9c: 'Angelbird/Hoodman'
    };
    const SD_CARD_TYPES = ['none', 'SD1', 'SD2', 'SDHC/SDXC'];
    function decodeSdInfo(resp) {
        const r = asResponse(resp);
        if (!r || r.payload.length < SD_INFO_PAYLOAD_BYTES) return null; // status 1 (no card) still decodes
        const m = r.payload;
        const u32le = (o) => (m[o] | (m[o + 1] << 8) | (m[o + 2] << 16) | (m[o + 3] << 24)) >>> 0;
        const ascii = (from, len) =>
            Array.from(m.subarray(from, from + len))
                .map((b) => (b >= 0x20 && b < 0x7f ? String.fromCharCode(b) : ''))
                .join('')
                .trim();
        const cid = m.subarray(12, 28);
        const v = {
            ver: m[0],
            flags: m[1],
            mounted: !!(m[1] & 0x01),
            cidValid: !!(m[1] & 0x02),
            csdValid: !!(m[1] & 0x04),
            cardType: m[2],
            cardTypeName: SD_CARD_TYPES[m[2]] || 'type_' + m[2],
            fatType: m[3],
            fatTypeName: m[3] === 64 ? 'exFAT' : m[3] ? 'FAT' + m[3] : 'unknown',
            sectors: u32le(4),
            capacityGB: Math.round((u32le(4) * 512) / 1e7) / 100, // decimal GB, 2 dp
            bytesPerCluster: u32le(8),
            sectorsPerCluster: u32le(8) >> 9,
            cidHex: Array.from(cid)
                .map((b) => b.toString(16).padStart(2, '0'))
                .join(''),
            mid: cid[0],
            manufacturer:
                SD_MANUFACTURERS[cid[0]] || 'mid_0x' + cid[0].toString(16).padStart(2, '0'),
            oid: ascii(13, 2),
            pnm: ascii(15, 5),
            prv: (cid[8] >> 4) + '.' + (cid[8] & 0x0f),
            psn: ((cid[9] << 24) | (cid[10] << 16) | (cid[11] << 8) | cid[12]) >>> 0,
            mdtYear: 2000 + (((cid[13] & 0x0f) << 4) | (cid[14] >> 4)),
            mdtMonth: cid[14] & 0x0f,
            sdStatusMaint: m[28],
            sdDiag: m[29], // SET_SD_DIAG flags in force (0 = production behaviour)
            legacySeek: !!(m[29] & 0x01), // requested (next open)
            noSameIndexSkip: !!(m[29] & 0x02),
            legacySeekApplied: !!(m[29] & 0x04) // in force for the currently open file
        };
        v.psnHex = v.psn.toString(16).padStart(8, '0');
        v.label = !v.mounted
            ? 'no card'
            : v.manufacturer +
              ' ' +
              (v.pnm || '?') +
              ' ' +
              v.prv +
              ' sn ' +
              v.psnHex +
              ' (' +
              v.mdtYear +
              '-' +
              String(v.mdtMonth).padStart(2, '0') +
              ') ' +
              v.capacityGB +
              ' GB ' +
              v.cardTypeName +
              ' ' +
              v.fatTypeName +
              ' ' +
              (v.bytesPerCluster >= 1024
                  ? v.bytesPerCluster / 1024 + ' KiB'
                  : v.bytesPerCluster + ' B') +
              ' clusters' +
              (v.sdDiag & 0x03
                  ? ' [diag ' +
                    (v.legacySeek ? 'legacy-seek ' : '') +
                    (v.noSameIndexSkip ? 'no-skip' : '') +
                    ']'
                  : '');
        return v;
    }

    // Telemetry ring (fw feat/telemetry-ring; proposal § 3.1). Requests only —
    // block/record DECODING lives in js/arena-telemetry.js (it owns the record
    // schema, seq/drop accounting and the compact log rows).
    function encodeSetTelemetry(flags, rateHz) {
        const f = u8(flags == null ? 1 : flags, 'flags');
        const r = rateHz == null ? 0 : rateHz;
        return command(OPCODES.SET_TELEMETRY, [f].concat(u16le(r, 'rateHz'))); // A8 flags lo hi
    }
    // ack_seq: highest record seq the host has safely stored (freed on the
    // controller); 0xFFFFFFFF = no ack. max_bytes: cap on returned record bytes
    // (the firmware clamps to 178 so the reply stays one framed message).
    const TELEMETRY_NO_ACK = 0xffffffff;
    const TELEMETRY_MAX_RECORD_BYTES = 178; // fw kRecordBytesMax (196 B payload − 18 B header)
    function encodeGetTelemetryBlock(ackSeq, maxBytes, flags) {
        const a = ackSeq == null ? TELEMETRY_NO_ACK : ackSeq >>> 0;
        const m = maxBytes == null ? TELEMETRY_MAX_RECORD_BYTES : maxBytes;
        requireInt(m, 'maxBytes');
        if (m < 0 || m > 0xffff) throw new RangeError('maxBytes out of range: ' + m);
        return command(
            OPCODES.GET_TELEMETRY_BLOCK,
            [a & 0xff, (a >>> 8) & 0xff, (a >>> 16) & 0xff, (a >>> 24) & 0xff].concat(
                u16le(m, 'maxBytes'),
                [u8(flags || 0, 'flags')]
            )
        ); // A9 a0 a1 a2 a3 m_lo m_hi flags
    }

    // get-file-count (0x80) reply carries the count as uint16 LE.
    function decodeFileCount(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 2) return null;
        return r.payload[0] | (r.payload[1] << 8);
    }

    // set-pattern-filename (0x83) response: uint16 LE new 1-based index.
    function decodeSetPatternFilenameResponse(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 2) return null;
        return r.payload[0] | (r.payload[1] << 8);
    }

    // get-pattern-filename (0x82) reply: 1-byte length prefix + ASCII filename chars.
    function decodePatternFilename(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 1) return null;
        const len = r.payload[0];
        if (r.payload.length < 1 + len) return null;
        let s = '';
        for (let i = 1; i <= len; i++) s += String.fromCharCode(r.payload[i]);
        return s;
    }

    // get-pattern-info (0x88) reply: 12-byte little-endian payload
    //   frame_count u16 · gs u8 · rows u8 · cols u8 · arena u8 · observer u8
    //   · file_size u32 · duty_cycle u8 (firmware name; the .pat tools call this
    //     per-frame byte "stretch"); here it is `storedByte`
    // Returns a structured object, or null on error / short payload.
    function decodePatternInfo(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 12) return null;
        const p = r.payload;
        return {
            frameCount: p[0] | (p[1] << 8),
            gsVal: p[2],
            rows: p[3],
            cols: p[4],
            arenaId: p[5],
            observerId: p[6],
            fileSize: (p[7] | (p[8] << 8) | (p[9] << 16) | (p[10] << 24)) >>> 0,
            storedByte: p[11],
            // With the range byte (feature bit 14) a 13th byte of flags follows. bit 0:
            // the stored byte is above the largest range, so the file is an old one
            // that stores a duty.
            flags: p.length >= 13 ? p[12] : null,
            oldFile: p.length >= 13 ? !!(p[12] & 0x01) : p[11] > RANGE_MAX
        };
    }

    // get-digital-out (0xAB) reply: {do1: 0|1, do2: 0|1} or null on error.
    function decodeDigitalOut(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 2) return null;
        return { do1: r.payload[0] & 1, do2: r.payload[1] & 1 };
    }

    // set/get-ao-voltage (0xA0/0xA1) reply carries the commanded level as uint16 LE mV.
    function decodeAoVoltage(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 2) return null;
        return r.payload[0] | (r.payload[1] << 8);
    }

    // get-dio-role (0xAD) reply: [role1, level1, role2, level2]. Returns one
    // entry per port with the role NAME (the rig io:/RIG_IO_ROLES vocabulary);
    // an unknown future role code is reported as 'role<code>'.
    function decodeDioRole(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 4) return null;
        const p = r.payload;
        const name = (code) => DIO_ROLE_NAMES[code] || 'role' + code;
        return [
            { port: 1, role: name(p[0]), roleCode: p[0], level: p[1] ? 1 : 0 },
            { port: 2, role: name(p[2]), roleCode: p[2], level: p[3] ? 1 : 0 }
        ];
    }

    // get-analog-in (0xA4) reply: two int16 LE mV on the nominal ±10 V scale,
    // plus — since firmware F1 (analog-input-plan § 3) — a flags byte:
    // bit0 = channel 1 per-board calibration applied (F2), bit1 = channel 2,
    // bit2 = raw scale is 12-bit. Pre-F1 firmware sends 4 bytes → flags null,
    // all false (10-bit, uncalibrated). Bench diagnostic values until calibrated.
    function decodeAnalogIn(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 4) return null;
        const i16 = (lo, hi) => {
            const u = lo | (hi << 8);
            return u >= 0x8000 ? u - 0x10000 : u;
        };
        const flags = r.payload.length >= 5 ? r.payload[4] : null;
        return {
            ain1Mv: i16(r.payload[0], r.payload[1]),
            ain2Mv: i16(r.payload[2], r.payload[3]),
            flags: flags,
            cal1: flags !== null && !!(flags & 0x01),
            cal2: flags !== null && !!(flags & 0x02),
            bits12: flags !== null && !!(flags & 0x04),
            over1: flags !== null && !!(flags & 0x08), // Analog In 1 at an end of the ADC range (fw feat/ai-calibration)
            over2: flags !== null && !!(flags & 0x10)
        };
    }

    // ---- analog-in calibration, record version 2 (fw feat/ai-calibration) ----
    // Two DRIVEN points per channel (voltages typed from a meter), held in the
    // controller's RAM until a commit; a sampled point is not stored before the
    // commit, and discard drops it. Deadband and clear are stored AT ONCE and
    // discard does not undo them (clear erases the stored calibration). Gate
    // on capability bit 6 (`ai_cal`) AND on GET_ANALOG_CAL version 2: older
    // firmware gives the same action numbers other meanings and stores at once.
    const ANALOG_CAL_VERSION = 2;
    const ANALOG_CAL_PAYLOAD_BYTES = 34;
    const ANALOG_CAL_SAMPLE_BYTES = 12;
    const ANALOG_CAL_ACTIONS = {
        sampleA: 0,
        sampleB: 1,
        deadband: 2,
        commit: 3,
        discard: 4,
        clear: 0xff
    };
    // How a calibration was made. The commit sends it (methods 2 and 3 need feature bit 7
    // `ai_cal_short_span`); the record returns it in the per-channel `valid` byte, so
    // "calibrated" is `valid !== 0`, never `=== 1`.
    //   1 driven points (bench supply, meter reading typed): span >= 8 V, gain within 3 %
    //   2 Analog Out loopback, meter reading typed:          span >= 3 V, gain within 3 %
    //   3 Analog Out loopback, commanded values:             span >= 3 V, gain within 5 %
    const ANALOG_CAL_METHODS = { driven: 1, aoMeter: 2, aoCommanded: 3 };
    function calChannel(ch) {
        requireInt(ch, 'channel');
        if (ch !== 1 && ch !== 2) throw new RangeError('channel must be 1 or 2, got ' + ch);
        return ch;
    }
    function encodeGetAnalogCal() {
        return command(OPCODES.GET_ANALOG_CAL); // A7
    }
    // Sample one point: point 'A' | 'B', mv = the voltage applied to the BNC (int16 mV).
    function encodeAnalogCalSample(ch, point, mv) {
        const pt = String(point).toUpperCase();
        if (pt !== 'A' && pt !== 'B') throw new RangeError("point must be 'A' or 'B'");
        const action = pt === 'A' ? ANALOG_CAL_ACTIONS.sampleA : ANALOG_CAL_ACTIONS.sampleB;
        return command(OPCODES.SET_ANALOG_CAL, [calChannel(ch), action, ...i16le(mv, 'mv')]);
    }
    function encodeAnalogCalDeadband(ch, mv) {
        return command(OPCODES.SET_ANALOG_CAL, [
            calChannel(ch),
            ANALOG_CAL_ACTIONS.deadband,
            ...u16le(mv, 'deadband mv')
        ]);
    }
    // Commit the two held points; unixTime (seconds, u32) dates the record. `method`
    // (ANALOG_CAL_METHODS) is optional: without it the frame is the one every ai_cal
    // firmware knows (driven points). Send 2 or 3 only to firmware with `ai_cal_short_span`.
    function encodeAnalogCalCommit(ch, unixTime, method) {
        requireInt(unixTime, 'unixTime');
        if (unixTime < 0 || unixTime > 0xffffffff) throw new RangeError('unixTime must be a u32');
        const body = [
            calChannel(ch),
            ANALOG_CAL_ACTIONS.commit,
            unixTime & 0xff,
            (unixTime >>> 8) & 0xff,
            (unixTime >>> 16) & 0xff,
            (unixTime >>> 24) & 0xff
        ];
        if (method !== undefined && method !== null) {
            requireInt(method, 'method');
            if (method < 1 || method > 3) throw new RangeError('method must be 1, 2 or 3');
            body.push(method);
        }
        return command(OPCODES.SET_ANALOG_CAL, body);
    }
    // Drop the points held in RAM (start every calibration with this).
    function encodeAnalogCalDiscard(ch) {
        return command(OPCODES.SET_ANALOG_CAL, [calChannel(ch), ANALOG_CAL_ACTIONS.discard]);
    }
    // Erase the stored calibration of one channel.
    function encodeAnalogCalClear(ch) {
        return command(OPCODES.SET_ANALOG_CAL, [calChannel(ch), ANALOG_CAL_ACTIONS.clear]);
    }
    // Reply of a sample action (12 B): statistics of the 200 ms sample. Counts
    // are sent x16; mean/sd come back as counts.
    function decodeAnalogCalSample(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length !== ANALOG_CAL_SAMPLE_BYTES) return null;
        const p = r.payload;
        const u16 = (o) => p[o] | (p[o + 1] << 8);
        return {
            channel: p[0],
            point: p[1] === 0 ? 'A' : p[1] === 1 ? 'B' : 'point' + p[1],
            mean: u16(2) / 16,
            sd: u16(4) / 16,
            min: u16(6),
            max: u16(8),
            n: u16(10)
        };
    }
    // The calibration record (0xA7, and the reply of commit / discard / deadband /
    // clear). null unless it is a version-2, 34-byte record.
    function decodeAnalogCal(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length !== ANALOG_CAL_PAYLOAD_BYTES) return null;
        const p = r.payload;
        if (p[0] !== ANALOG_CAL_VERSION) return null;
        const u16 = (o) => p[o] | (p[o + 1] << 8);
        const i16 = (o) => (u16(o) >= 0x8000 ? u16(o) - 0x10000 : u16(o));
        const u32 = (o) => (p[o] | (p[o + 1] << 8) | (p[o + 2] << 16) | (p[o + 3] << 24)) >>> 0;
        const flags = p[3];
        const channel = (i) => {
            const o = 4 + 15 * i;
            const held = (flags >> (1 + 2 * i)) & 3;
            return {
                valid: p[o] !== 0,
                method: p[o], // 0 none; 1-3 = ANALOG_CAL_METHODS (1 on firmware before the method byte)
                rawA: u16(o + 1) / 16,
                mvA: i16(o + 3),
                rawB: u16(o + 5) / 16,
                mvB: i16(o + 7),
                deadbandMv: u16(o + 9),
                unixTime: u32(o + 11),
                heldA: !!(held & 1), // a sampled point waiting in RAM for the commit
                heldB: !!(held & 2)
            };
        };
        return {
            version: p[0],
            adcBits: p[1],
            source: p[2],
            flags,
            sdCopyWritten: !!(flags & 0x01),
            oneGoodCopy: !!(flags & 0x20), // only one good EEPROM copy: set the deadband again to rewrite
            channels: [channel(0), channel(1)]
        };
    }

    // get-firmware-info (0xE3) reply: 32-byte footer
    //   {magic[8], version[16], image_crc32 (u32 LE), image_size (u32 LE)}.
    function decodeFirmwareInfo(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 32) return null;
        const p = r.payload;
        const ascii = (start, end) => {
            let s = '';
            for (let i = start; i < end; i++) {
                const b = p[i];
                if (b === 0) break;
                if (b >= 0x20 && b < 0x7f) s += String.fromCharCode(b);
            }
            return s;
        };
        const u32 = (o) => (p[o] | (p[o + 1] << 8) | (p[o + 2] << 16) | (p[o + 3] << 24)) >>> 0;
        return {
            magic: ascii(0, 8),
            version: ascii(8, 24),
            imageCrc32: u32(24),
            imageSize: u32(28)
        };
    }

    // g6-program-panel (0xC8) reply: status byte + ASCII detail. `ok` === flash
    // succeeded; `message` carries the controller's diagnostic / failure step.
    // ── Qwiic I2C bridge (0xB0 / 0xB1) ──
    // Status codes the firmware returns for both commands (I2C_TRANSFER also uses 2/3/5).
    const I2C_STATUS_TEXT = {
        1: 'bad framing',
        2: 'address NACK',
        3: 'data NACK',
        4: 'bus error/timeout',
        5: 'short read'
    };
    const I2C_READ_MAX = 64; // firmware qwiic_i2c_read_byte_count_max
    const I2C_WRITE_MAX = 64; // host-side cap; register writes are a few bytes

    function encodeGetI2cScan() {
        return command(OPCODES.GET_I2C_SCAN); // B0
    }

    // [4+wlen, B1, addr, wlen, w..., rlen]. wlen = 0 → plain read; rlen = 0 → plain
    // write; both 0 → ACK probe of the address.
    function encodeI2cTransfer(addr, wbytes, rlen) {
        requireInt(addr, 'addr');
        if (addr < 0 || addr > 0x7f) {
            throw new RangeError('addr must be a 7-bit address 0..127, got ' + addr);
        }
        const w = Array.from(wbytes || []);
        if (w.length > I2C_WRITE_MAX) {
            throw new RangeError('I2C write is ' + w.length + ' bytes, max ' + I2C_WRITE_MAX);
        }
        w.forEach((b, i) => u8(b, 'wbytes[' + i + ']'));
        const n = rlen === undefined ? 0 : rlen;
        requireInt(n, 'rlen');
        if (n < 0 || n > I2C_READ_MAX) {
            throw new RangeError('rlen must be 0..' + I2C_READ_MAX + ', got ' + n);
        }
        return command(OPCODES.I2C_TRANSFER, [addr, w.length, ...w, n]);
    }

    function _asciiPayload(payload) {
        let message = '';
        for (let i = 0; i < payload.length; i++) {
            const b = payload[i];
            if (b >= 0x20 && b < 0x7f) message += String.fromCharCode(b);
        }
        return message;
    }

    // Shared shape for both I2C replies: a non-ok status carries an ASCII reason;
    // "No Qwiic jack…" marks a firmware variant without the jack (arena_10-10 / 2x10).
    function _i2cResult(r) {
        const message = r.ok ? '' : _asciiPayload(r.payload);
        return {
            ok: r.ok,
            status: r.status,
            statusText: r.ok ? 'ok' : I2C_STATUS_TEXT[r.status] || 'status ' + r.status,
            message,
            noJack: !r.ok && /no qwiic jack/i.test(message)
        };
    }

    // GET_I2C_SCAN → { ok, status, statusText, message, noJack, addresses: [7-bit…] }.
    // null for a short/unparseable frame or a count that disagrees with the payload.
    function decodeI2cScan(resp) {
        const r = asResponse(resp);
        if (!r) return null;
        const out = _i2cResult(r);
        out.addresses = [];
        if (!r.ok) return out;
        if (r.payload.length < 1) return null;
        const count = r.payload[0];
        if (r.payload.length !== 1 + count) return null;
        out.addresses = Array.from(r.payload.slice(1, 1 + count));
        return out;
    }

    // I2C_TRANSFER → { ok, status, statusText, message, noJack, data: Uint8Array }.
    function decodeI2cTransfer(resp) {
        const r = asResponse(resp);
        if (!r) return null;
        const out = _i2cResult(r);
        out.data = r.ok ? Uint8Array.from(r.payload) : new Uint8Array(0);
        return out;
    }

    function decodeProgramPanelResponse(resp) {
        const r = asResponse(resp);
        if (!r) return null;
        let message = '';
        for (let i = 0; i < r.payload.length; i++) {
            const b = r.payload[i];
            if (b >= 0x20 && b < 0x7f) message += String.fromCharCode(b);
        }
        return { ok: r.ok, status: r.status, message };
    }

    // ───────────────────────── brightness range (bit 14) ─────────────────────────

    // 0 = full, each step halves the light. The controller reports its own largest
    // range in the 0x1E record (rangeMax); this is the value of the contract.
    const RANGE_MAX = 6;

    function isRange(value, max) {
        const top = Number.isInteger(max) ? max : RANGE_MAX;
        return Number.isInteger(value) && value >= 0 && value <= top;
    }

    // Light relative to range 0.
    function rangeLight(range) {
        intIn(range, 0, RANGE_MAX, 'range');
        return 1 / (1 << range);
    }

    function rangeLabel(range) {
        intIn(range, 0, RANGE_MAX, 'range');
        return range === 0 ? 'full' : '1/' + (1 << range);
    }

    // TRIAL_PARAMS param[11]: 0 = the byte stored in the pattern, 1 to 7 = range 0 to 6.
    // `range` null or undefined = the stored byte.
    function trialRangeParam(range) {
        if (range === null || range === undefined) return 0;
        return intIn(range, 0, RANGE_MAX, 'range') + 1;
    }

    // All on (0xFF). With a range: set the all-on range and show all-on in the selected
    // mode. Without: all-on at the range the controller holds.
    function encodeAllOn(range) {
        if (range === undefined || range === null) return command(OPCODES.ALL_ON);
        return command(OPCODES.ALL_ON, [intIn(range, 0, RANGE_MAX, 'range')]);
    }

    // ───────────────────────── operating mode (bit 15) ─────────────────────────

    const MODE_CUSTOM = 0xff;
    const PANEL_DISPLAY_NAMES = ['one-shot', 'persistent', 'triggered', 'gated'];
    // The table of the contract, section 5: two modes (Michael, 2026-12-21). The
    // brightness range is the one way to dim. THE mode values live here only; they
    // belong to version 2 of the 0x1E record (in version 1, value 1 was another mode).
    const OPERATING_MODE_VERSION = 2;
    const MODES = [
        {
            value: 0,
            key: 'standard',
            label: 'Standard',
            panelDisplay: 0,
            refreshHz: 400,
            darkOnError: false
        },
        {
            value: 1,
            key: '2p_imaging',
            label: '2P imaging',
            panelDisplay: 2,
            refreshHz: 400,
            darkOnError: true
        }
    ];
    // In 2P imaging (panels triggered) ranges above this are dimmer but not exact halvings.
    const RANGE_MAX_EXACT_2P = 4;

    function modeByValue(value) {
        for (const m of MODES) if (m.value === value) return m;
        return null;
    }

    function modeLabel(value) {
        if (value === MODE_CUSTOM) return 'custom';
        const m = modeByValue(value);
        return m ? m.label : 'unknown (' + value + ')';
    }

    function encodeSetOperatingMode(mode) {
        if (!modeByValue(mode)) throw new RangeError('mode must be one of the table, got ' + mode);
        return command(OPCODES.SET_OPERATING_MODE, [mode]);
    }

    function encodeGetOperatingMode() {
        return command(OPCODES.GET_OPERATING_MODE);
    }

    const OPERATING_MODE_BYTES = 16;

    /**
     * Is a mode record what this page's table says? The contract asks for this check
     * before a display starts: firmware with another table would otherwise run another
     * mode under the same value.
     * @param {object|null} rec    decodeOperatingMode() result
     * @param {number} [wanted]    the value just requested with 0x1D
     * @returns {string} '' = no problem, else the reason
     */
    function modeProblem(rec, wanted) {
        if (!rec) return 'the controller did not report its mode';
        if (!rec.versionKnown) {
            return (
                'the mode record of this firmware is version ' +
                rec.version +
                '; this page knows version ' +
                OPERATING_MODE_VERSION
            );
        }
        if (wanted !== undefined && rec.mode !== wanted) {
            return (
                'the controller reports ' + rec.label + ' after a request for ' + modeLabel(wanted)
            );
        }
        if (rec.custom) return '';
        const m = modeByValue(rec.mode);
        if (!m)
            return 'the controller reports mode ' + rec.mode + ', which this page does not know';
        const diff = [];
        if (rec.panelDisplay !== m.panelDisplay) {
            diff.push(
                'panel display mode ' +
                    rec.panelDisplayName +
                    ' (expected ' +
                    PANEL_DISPLAY_NAMES[m.panelDisplay] +
                    ')'
            );
        }
        if (rec.refreshHz !== m.refreshHz) {
            diff.push(rec.refreshHz + ' frames per second (expected ' + m.refreshHz + ')');
        }
        if (rec.darkOnError !== m.darkOnError) {
            diff.push(
                'dark on error ' +
                    (rec.darkOnError ? 'on' : 'off') +
                    ' (expected ' +
                    (m.darkOnError ? 'on' : 'off') +
                    ')'
            );
        }
        if (!diff.length) return '';
        return (
            "the controller's " +
            m.label +
            " is not this page's " +
            m.label +
            ': ' +
            diff.join(', ')
        );
    }

    // Board id, byte 15 of the 0x1E record: the board the firmware was BUILT for (it comes
    // from the build flags, not from the hardware). 0 = not reported. A number is never
    // reused; a value this table does not know is shown as its number.
    const BOARDS = {
        1: '10-10 v1.1.7',
        2: '10-10 v2',
        3: '10-14',
        4: '12-18',
        5: 'G6_2x10 (10-10 board)'
    };
    // → the board's name, 'board N' for a number this page does not know, null for 0.
    function boardName(id) {
        if (!Number.isInteger(id) || id <= 0) return null;
        return BOARDS[id] || 'board ' + id;
    }

    // The firmware build, from 2026-12-30 one per board (firmware commit 1fc197b). The
    // controller does not send the name: it follows from the board id and from feature
    // bits 18 and 19, which only these builds set. → the name, or null when the reply does
    // not say (the 10-10 v1 build sets neither bit).
    function buildName(boardId, info) {
        const scan = hasFeature(info, FEATURE.LED_SCAN);
        const raw = hasFeature(info, FEATURE.PANEL_RAW);
        if (boardId === 2 && scan && raw) return 'arena-10-10-v2';
        if (boardId === 3 && raw && !scan) return 'arena-10-14';
        return null;
    }

    // Reply of 0x1E, and of an accepted 0x1D.
    function decodeOperatingMode(resp) {
        const p = okPayload(resp, OPERATING_MODE_BYTES);
        // Versions 1 and 2 have the same layout. The mode VALUES mean something else in
        // version 1 (the four-mode table), so they get no name there: `versionKnown`.
        if (!p || (p[0] !== 1 && p[0] !== OPERATING_MODE_VERSION)) return null;
        const known = p[0] === OPERATING_MODE_VERSION;
        const mode = p[1];
        const name = (v) =>
            known || v === MODE_CUSTOM ? modeLabel(v) : 'mode ' + v + ' of record version ' + p[0];
        return {
            version: p[0],
            versionKnown: known,
            mode,
            custom: mode === MODE_CUSTOM,
            label: name(mode),
            selected: p[2],
            selectedLabel: name(p[2]),
            panelDisplay: p[3],
            panelDisplayName: PANEL_DISPLAY_NAMES[p[3]] || 'unknown',
            refreshHz: u16(p, 4),
            tickSource: p[6],
            running: !!(p[7] & 0x01),
            darkOnError: !!(p[7] & 0x02),
            metronomeHz: u16(p, 8),
            ticksPerFrame: u16(p, 10),
            pairsPerFrame: p[12],
            allOnRange: p[13],
            rangeMax: p[14],
            boardId: p[15],
            boardName: boardName(p[15])
        };
    }

    // ───────────────────────── metronome counters (bit 15) ─────────────────────────

    function encodeGetMetronome() {
        return command(OPCODES.GET_METRONOME);
    }

    // flags bit 0 = clear the counters. Replies with the record.
    function encodeClearMetronome() {
        return command(OPCODES.SET_METRONOME, [0x01]);
    }

    const METRONOME_BYTES = 52;

    function decodeMetronome(resp) {
        const p = okPayload(resp, METRONOME_BYTES);
        if (!p || p[0] !== 1) return null;
        return {
            version: p[0],
            sending: !!(p[1] & 0x01),
            supplySampled: !!(p[1] & 0x02),
            analogPaused: !!(p[1] & 0x04),
            metronomeHz: u16(p, 2),
            ticksPerFrame: u16(p, 4),
            pairsPerFrame: p[6],
            // Ticks the timer made and the interrupt never served (255 = 255 or more). Must be 0.
            lostTicks: p[7],
            ticks: u32(p, 8),
            frames: u32(p, 12),
            lateSlots: u32(p, 16),
            skippedSlots: u32(p, 20),
            skippedFrames: u32(p, 24),
            conversions: u32(p, 28),
            conversionsSkipped: u32(p, 32),
            conversionsMissed: u32(p, 36),
            samples: u32(p, 40),
            samplesHeld: u32(p, 44),
            tickIsrMaxUs: u16(p, 48),
            frameSendUs: u16(p, 50)
        };
    }

    // ───────────────────────── 1 kHz samples (bit 15) ─────────────────────────

    const SAMPLES_LATEST = 0xffffffff;
    const SAMPLES_MAX = 26; // samples in one reply
    const SAMPLE_BYTES = 7;
    const SAMPLE_STORE = 4096; // the controller holds this many (about 4 s)

    // `first`: number of the first sample wanted; SAMPLES_LATEST = the latest `max`.
    function encodeGetAnalogSamples(first, max) {
        const f = first === undefined || first === null ? SAMPLES_LATEST : first;
        if (!Number.isInteger(f) || f < 0 || f > 0xffffffff) {
            throw new RangeError('first must be a sample number (uint32), got ' + first);
        }
        const n =
            max === undefined || max === null ? SAMPLES_MAX : intIn(max, 1, SAMPLES_MAX, 'max');
        return command(OPCODES.GET_ANALOG_SAMPLES, [...le32(f), n]);
    }

    function decodeAnalogSamples(resp) {
        const p = okPayload(resp, 11);
        if (!p || p[0] !== 1) return null;
        const count = p[10];
        if (p.length < 11 + count * SAMPLE_BYTES) return null;
        const samples = [];
        for (let i = 0; i < count; i++) {
            const at = 11 + i * SAMPLE_BYTES;
            const f = p[at + 6];
            samples.push({
                ai1Mv: i16(p, at),
                ai2Mv: i16(p, at + 2),
                supplyMa: u16(p, at + 4),
                ai1Held: !!(f & 0x01),
                ai2Held: !!(f & 0x02),
                supplyHeld: !!(f & 0x04),
                ai1AtEnd: !!(f & 0x08),
                ai2AtEnd: !!(f & 0x10)
            });
        }
        return {
            version: p[0],
            ai1Calibrated: !!(p[1] & 0x01),
            ai2Calibrated: !!(p[1] & 0x02),
            supplyPresent: !!(p[1] & 0x04),
            next: u32(p, 2),
            first: u32(p, 6),
            count,
            samples
        };
    }

    // ───────────────────────── Analog In calibration record (0xA7) ─────────────────────────

    // Flags (byte 3) bit 6: the Analog In 2 points were taken on the other converter. They
    // stay in force, and the calibration of Analog In 2 should be repeated (firmware
    // ca55d94). Only this record has the mark: 0xA4 and 0x97 show the input as calibrated.
    const CAL_AI2_OTHER_CONVERTER = 0x40;
    // `cal` is ArenaWireG6.decodeAnalogCal(); null = not read.
    function ai2CalRepeat(cal) {
        return !!(cal && typeof cal.flags === 'number' && cal.flags & CAL_AI2_OTHER_CONVERTER);
    }

    // ───────────────────────── power input (bit 16) ─────────────────────────

    const PD_STATE_NAMES = [
        'USB-C default power',
        'waiting for the source',
        'requested',
        'accepted',
        'contract',
        'no answer from the source',
        'rejected by the source',
        'bus error'
    ];

    function encodeGetPowerInput() {
        return command(OPCODES.GET_POWER_INPUT);
    }

    const POWER_INPUT_BYTES = 24;

    function decodePowerInput(resp) {
        const p = okPayload(resp, POWER_INPUT_BYTES);
        if (!p || p[0] !== 1) return null;
        const flags = p[1];
        const pdoCount = Math.min(p[15], Math.floor((p.length - POWER_INPUT_BYTES) / 4));
        const sources = [];
        for (let i = 0; i < pdoCount; i++) sources.push(u32(p, POWER_INPUT_BYTES + 4 * i));
        return {
            version: p[0],
            flags,
            chip: !!(flags & 0x01),
            powerGood: !!(flags & 0x02),
            currentFresh: !!(flags & 0x04),
            vbusOk: !!(flags & 0x08),
            contract: !!(flags & 0x10),
            pdOn: !!(flags & 0x20),
            pdState: p[2],
            pdStateName: PD_STATE_NAMES[p[2]] || 'unknown',
            ccLine: p[3], // the CC line a source is seen on: 1 or 2, 0 = none
            supplyMa: u16(p, 8), // nominal conversion of the eFuse current monitor: not calibrated
            contractMv: u16(p, 10),
            contractMa: u16(p, 12),
            hardResets: p[19],
            powerGoodDrops: p[22],
            sources
        };
    }

    // ───────────────────────── link counters (bit 20) ─────────────────────────

    // [9C]: what the controller counted on its side of the link since its restart
    // (wire format version 2, section 8). No arguments, changes nothing.
    function encodeGetLinkCounters() {
        return command(OPCODES.GET_LINK_COUNTERS);
    }

    const LINK_COUNTERS_VERSION = 2;
    const LINK_COUNTERS_BYTES = 29; // version u8, then seven u32

    /**
     * 0x9C reply -> the seven counts, or null for a reply this page cannot read.
     *   run            commands the controller ran (a refusal by the command itself counts)
     *   badFrames      frames with a wrong check sum, length or escape
     *   unfinished     frames ended by the next start marker
     *   refused        commands refused before they ran (number 0, too long, busy)
     *   bytesDropped   bytes received that were not part of a good frame
     *   replies        replies sent whole
     *   repliesDropped replies dropped because USB did not take them
     */
    function decodeLinkCounters(resp) {
        const p = okPayload(resp, LINK_COUNTERS_BYTES);
        if (!p || p[0] !== LINK_COUNTERS_VERSION || p.length !== LINK_COUNTERS_BYTES) return null;
        return {
            version: p[0],
            run: u32(p, 1),
            badFrames: u32(p, 5),
            unfinished: u32(p, 9),
            refused: u32(p, 13),
            bytesDropped: u32(p, 17),
            replies: u32(p, 21),
            repliesDropped: u32(p, 25)
        };
    }

    // ───────────────────────── panel presence (bit 0) ─────────────────────────

    // The check of which panels answer, [D0 00], is the shared encoder's
    // Wire.encodePanelInventoryScan(0): the controller checks again which panels answer,
    // then replies with the first page of its panel list (0xD1 form). Display stopped; the
    // controller turns its outputs off first. The page asks it of firmware without the
    // identity read (bit 11), whose [D0 02] does the same check before it reads the
    // panels. Neither takes check sums of the panel firmware (only action 1 does).

    // ───────────────────────── panel identity (bit 11) ─────────────────────────

    // [D0 02]: rescan presence, then read every panel's three pages. Display stopped.
    // Panel firmware without the query shows its PE04 glyph. Replies with 0xD1 page 0.
    function encodeStartIdentitySweep() {
        return command(OPCODES.PANEL_INVENTORY_SCAN, [0x02]);
    }

    // [DE] summary, [DE panel] one panel (1-based). No panel traffic.
    function encodeGetPanelIdentity(panel) {
        if (panel === undefined || panel === null) {
            return command(OPCODES.GET_PANEL_IDENTITY);
        }
        return command(OPCODES.GET_PANEL_IDENTITY, [intIn(panel, 1, 255, 'panel')]);
    }

    function decodeIdentitySummary(resp) {
        const p = okPayload(resp, 10);
        if (!p || p[0] !== 1) return null;
        return {
            version: p[0],
            completed: !!(p[1] & 0x01),
            running: !!(p[1] & 0x02),
            panelCount: p[2],
            panelsRead: p[3],
            sweepId: p[4],
            panelInProgress: p[5],
            ageMs: u32(p, 6)
        };
    }

    function windowsAt(p, at) {
        return [u16(p, at), u16(p, at + 2), u16(p, at + 4), u16(p, at + 6)];
    }

    // Page 0 of panel command 0x06 (format 1): scan mode and the standard table.
    function decodePageScan(page) {
        if (!page || page.length < 20 || page[0] !== 1) return null;
        const flags = page[1];
        const hasStored = !!(flags & 0x02) && page[11] !== 0xff;
        return {
            flags,
            applied: !!(flags & 0x01),
            activeEqualsStored: !!(flags & 0x04),
            activeIsBuildDefault: !!(flags & 0x08),
            storeFailed: !!(flags & 0x10),
            activeMode: page[2],
            activeWindows: windowsAt(page, 3),
            storedMode: hasStored ? page[11] : null,
            storedWindows: hasStored ? windowsAt(page, 12) : null
        };
    }

    // Page 1 (format 2): the Triggered table. Offsets 2 and 11 hold the trigger edge
    // flags (bit 0 = rising); 11 is 0xFF when no table is stored.
    function decodePageTrig(page) {
        if (!page || page.length < 20 || page[0] !== 2) return null;
        const flags = page[1];
        const hasStored = !!(flags & 0x02) && page[11] !== 0xff;
        return {
            flags,
            applied: !!(flags & 0x01),
            tableSet: !(flags & 0x08),
            activeEqualsStored: !!(flags & 0x04),
            storeFailed: !!(flags & 0x10),
            risingEdge: !!(page[2] & 0x01),
            windows: windowsAt(page, 3),
            storedRisingEdge: hasStored ? !!(page[11] & 0x01) : null,
            storedWindows: hasStored ? windowsAt(page, 12) : null
        };
    }

    // Page 2 (format 3): chip id, panel label, configuration checksum.
    function decodePageId(page) {
        if (!page || page.length < 20 || page[0] !== 3) return null;
        const flags = page[1];
        const hasLabel = !!(flags & 0x02);
        const days = u16(page, 16);
        let dateIso = null;
        if (hasLabel && days > 0) {
            dateIso = new Date(Date.UTC(2000, 0, 1) + days * 86400000).toISOString().slice(0, 10);
        }
        return {
            flags,
            chipId: hex(page.slice(2, 10)),
            hasLabel,
            type: hasLabel ? u16(page, 10) : null,
            serial: hasLabel ? u32(page, 12) : null,
            dateIso,
            checksum: u16(page, 18),
            checksumHex: u16(page, 18).toString(16).padStart(4, '0').toUpperCase()
        };
    }

    const IDENTITY_RECORD_BYTES = 62;

    // [DE panel]: [state, sweep id, page 0, page 1, page 2 (20 B each)].
    function decodePanelIdentity(resp) {
        const p = okPayload(resp, IDENTITY_RECORD_BYTES);
        if (!p) return null;
        const state = p[0];
        return {
            state,
            asked: !!(state & 0x08),
            wrongFormat: !!(state & 0x10),
            panelStatus: !!(state & 0x20),
            stale: !!(state & 0x40),
            sweepId: p[1],
            scan: state & 0x01 ? decodePageScan(p.slice(2, 22)) : null,
            trig: state & 0x02 ? decodePageTrig(p.slice(22, 42)) : null,
            id: state & 0x04 ? decodePageId(p.slice(42, 62)) : null
        };
    }

    // ───────────────────────── panel window tables (bit 10) ─────────────────────────

    const WINDOW_MAX_NS = 45000; // one window
    const WINDOW_SUM_MAX_NS = 48000; // the four together
    const WINDOW_BANKS = ['violet', 'blue', 'green', 'yellow-orange'];

    // null when the table is valid, else the reason in plain words.
    function windowsProblem(windows) {
        if (!Array.isArray(windows) || windows.length !== 4) return 'Four on-times are needed.';
        let sum = 0;
        for (let i = 0; i < 4; i++) {
            const w = windows[i];
            if (!Number.isInteger(w) || w < 0)
                return 'Each on-time is a whole number of ns, 0 or more.';
            if (w > WINDOW_MAX_NS) return 'One on-time is at most ' + WINDOW_MAX_NS + ' ns.';
            sum += w;
        }
        if (sum > WINDOW_SUM_MAX_NS) {
            return (
                'The four on-times together are at most ' +
                WINDOW_SUM_MAX_NS +
                ' ns (now ' +
                sum +
                ').'
            );
        }
        return null;
    }

    // [DC panel]: one panel's standard table, read from the panel. Display stopped.
    function encodeGetPanelWindows(panel) {
        return command(OPCODES.GET_PANEL_BANK_WINDOWS, [intIn(panel, 1, 255, 'panel')]);
    }

    // Reply: [panel status, 20 bytes of page 0].
    function decodePanelWindows(resp) {
        const p = okPayload(resp, 21);
        if (!p) return null;
        const scan = decodePageScan(p.slice(1, 21));
        if (!scan) return null;
        scan.panelStatus = p[0];
        return scan;
    }

    // A table read from a panel (decodePanelWindows) → {mode, windows} when a request can
    // set it again and it is what the panel shows with, else null: not read, a panel that
    // reports a status other than 0 (the controller counts that as a failed read-back), a
    // table the scan does not run yet, a mode other than 0 or 1, on-times over the limits.
    function revertibleTable(scan) {
        if (!scan || scan.panelStatus !== 0 || !scan.applied) return null;
        if (scan.activeMode !== 0 && scan.activeMode !== 1) return null;
        if (windowsProblem(scan.activeWindows)) return null;
        return { mode: scan.activeMode, windows: scan.activeWindows.slice() };
    }

    // [DD first last 00 mode 4 x u16]: apply a table to panels first..last for this
    // session only (action 0: nothing is stored on a panel). This page never sends
    // action 1 (store) or 2 (erase), so the encoder does not take an action.
    function encodeApplyPanelWindows(first, last, mode, windows) {
        intIn(first, 1, 255, 'first');
        intIn(last, first, 255, 'last');
        intIn(mode, 0, 1, 'mode');
        const why = windowsProblem(windows);
        if (why) throw new RangeError(why);
        const args = [first, last, 0x00, mode];
        for (const w of windows) args.push(w & 0xff, (w >> 8) & 0xff);
        return command(OPCODES.SET_PANEL_BANK_WINDOWS, args);
    }

    const SET_RESULT_TEXT = [
        'as requested',
        'no valid reply (absent, or panel firmware without the command)',
        'read back, but not as requested',
        'the panel reports a failed store',
        'the panel answered with an error',
        'table held, the scan does not run it yet'
    ];

    // Reply of 0xDD: [first, last, ok count, one result byte per panel].
    function decodeSetPanelWindows(resp) {
        const p = okPayload(resp, 3);
        if (!p) return null;
        const first = p[0];
        const last = p[1];
        const n = last - first + 1;
        // The reply is exactly its count and one result per panel, and the count is the
        // number of results 0: a reply that contradicts itself is not read.
        if (n < 1 || p.length !== 3 + n) return null;
        const panels = [];
        for (let i = 0; i < n; i++) {
            const code = p[3 + i];
            panels.push({
                panel: first + i,
                code,
                ok: code === 0,
                text: SET_RESULT_TEXT[code] || 'result ' + code
            });
        }
        if (panels.filter((x) => x.ok).length !== p[2]) return null;
        return { first, last, okCount: p[2], allOk: p[2] === n, panels };
    }

    // ───────────── a file on the card, read in blocks (0x8C, feature bit 13) ─────────────
    // Wire format version 2 (command-frame-spec-v2-2026-12-31.md): the request is
    // [index u16, offset u32, length u16]; the controller gives at most 4096 bytes. The
    // reply: file size u32, the request's offset u32, pattern-list generation u16 (it
    // changes when a file on the card is added, deleted, renamed or rewritten), the
    // request's index u16, then the bytes.
    //
    // BLOCK_BYTES is what a page asks for. With every byte of the reply escaped, the frame
    // of a 480-byte block is 999 bytes on the wire: under the 1 KB that the serial input
    // queue of Chrome on macOS holds (a longer reply can lose bytes there; the check sum
    // would catch it, and the read would fail).
    const BLOCK_READ = 0x8c;
    const BLOCK_HEADER = 12;
    const BLOCK_BYTES = 480;
    const BLOCK_BYTES_LIMIT = 4096; // the most the controller gives for one request
    const READ_CANCELLED = 'G6_READ_CANCELLED';

    // [8C index(2) offset(4) length(2)]
    function encodeBlockRead(index, offset, length) {
        const n = length == null ? BLOCK_BYTES : length;
        for (const [v, name, max] of [
            [index, 'index', 0xffff],
            [offset, 'offset', 0xffffffff],
            [n, 'length', BLOCK_BYTES_LIMIT]
        ]) {
            if (!Number.isInteger(v) || v < 0 || v > max)
                throw new RangeError(name + ' must be 0..' + max + ', got ' + v);
        }
        if (index < 1) throw new RangeError('index must be >= 1 (1-based), got ' + index);
        return command(BLOCK_READ, [index & 0xff, index >> 8, ...le32(offset), n & 0xff, n >> 8]);
    }

    // A reply → { ok, status, fileSize, offset, generation, index, data, message },
    // or null when it is not a reply to a block read, or too short to be one.
    function decodeBlock(r) {
        if (!r || r.opcode !== BLOCK_READ || !(r.payload instanceof Uint8Array)) return null;
        const p = r.payload;
        if (r.status !== 0) {
            return {
                ok: false,
                status: r.status,
                fileSize: null,
                offset: null,
                generation: null,
                index: null,
                data: new Uint8Array(0),
                message: String.fromCharCode.apply(null, Array.from(p.subarray(0, 200)))
            };
        }
        if (p.length < BLOCK_HEADER) return null;
        const u32 = (i) => (p[i] | (p[i + 1] << 8) | (p[i + 2] << 16) | (p[i + 3] << 24)) >>> 0;
        return {
            ok: true,
            status: 0,
            fileSize: u32(0),
            offset: u32(4),
            generation: p[8] | (p[9] << 8),
            index: p[10] | (p[11] << 8),
            data: p.subarray(BLOCK_HEADER),
            message: ''
        };
    }

    /**
     * One file of the card, block by block. Stops with an Error on: a refused request (the
     * controller's own text is in the message), a reply for another index or offset, a
     * file size or pattern-list generation that differs from the first block's, a block
     * that is not exactly the bytes asked for, a file above `maxBytes` (asked BEFORE
     * anything is allocated: the size comes from the controller), what `check` throws, and
     * `cancelled()` (code 'G6_READ_CANCELLED'; asked before every request and after every
     * reply, so a read that is no longer wanted ends between two blocks).
     * @param {function} send (command, opts) → Promise of the reply { status, opcode,
     *   payload }, for example (c, o) => session.send(c, o)
     * @param {number} index 1-based pattern index
     * @param {object} [opts] { blockBytes (BLOCK_BYTES), maxBytes (no limit),
     *   check(bytesRead, fileSize) (throws to end the read; asked when `cancelled` is),
     *   cancelled(), onProgress(bytesRead, fileSize), expect { fileSize, generation } (when
     *   the caller knows them), send: options for every request (the lane), what (start of
     *   every error text) }
     * @returns {Promise<{bytes: Uint8Array, generation: number, blocks: number}>}
     */
    async function readFileBlocks(send, index, opts) {
        const o = opts || {};
        const what = o.what || 'pattern read';
        const block = o.blockBytes == null ? BLOCK_BYTES : o.blockBytes;
        if (!Number.isInteger(block) || block < 1 || block > BLOCK_BYTES_LIMIT)
            throw new RangeError('blockBytes must be 1..' + BLOCK_BYTES_LIMIT + ', got ' + block);
        const check = (got, size) => {
            if (o.check) o.check(got, size);
            if (o.cancelled && o.cancelled()) {
                const err = new Error(what + ' cancelled at ' + got + '/' + size + ' bytes');
                err.code = READ_CANCELLED;
                throw err;
            }
        };
        const fail = (got, text) => new Error(what + ' failed at byte ' + got + ': ' + text);
        const changed = () =>
            new Error(what + ' stopped: the files on the card changed while it was being read');
        const expect = o.expect || null;
        let size = null;
        let generation = null;
        let buf = null;
        let got = 0;
        let blocks = 0;
        while (size === null || got < size) {
            check(got, size);
            const b = decodeBlock(await send(encodeBlockRead(index, got, block), o.send || {}));
            check(got, size); // again after the reply: the request may have waited in the queue
            if (!b) throw fail(got, 'no block reply');
            if (!b.ok) {
                const err = fail(got, b.message || 'status ' + b.status);
                err.status = b.status; // SD_FILE_NOT_FOUND_STATUS: no such file
                throw err;
            }
            if (b.index !== index || b.offset !== got)
                throw fail(got, 'the reply is for pattern ' + b.index + ', byte ' + b.offset);
            if (size === null) {
                if (o.maxBytes != null && b.fileSize > o.maxBytes) {
                    throw new Error(
                        what +
                            ' refused: the controller reports a file of ' +
                            b.fileSize +
                            ' bytes (the limit is ' +
                            o.maxBytes +
                            ')'
                    );
                }
                size = b.fileSize;
                generation = b.generation;
                if (expect && (expect.fileSize !== size || expect.generation !== generation))
                    throw changed();
                buf = new Uint8Array(size);
            } else if (b.fileSize !== size || b.generation !== generation) throw changed();
            // Exactly the bytes asked for, or what the file has left: fewer would never
            // end, more is not this file.
            const want = Math.min(block, size - got);
            if (b.data.length !== want) {
                throw new Error(
                    what +
                        ' stopped at ' +
                        got +
                        '/' +
                        size +
                        ' bytes: a block of ' +
                        b.data.length +
                        ' bytes, expected ' +
                        want
                );
            }
            buf.set(b.data, got);
            got += want;
            blocks++;
            if (o.onProgress) o.onProgress(got, size);
        }
        return { bytes: buf, generation, blocks };
    }

    // ───────────────────────── upload (0x87, 0x89, 0x8B, 0x8D) ─────────────────────────
    //
    // A file goes to the card as: begin (target, size, CRC-32 of the whole file), chunks in
    // order, commit. While an upload is open the controller runs only Stop, the upload
    // commands and reads; any other command gets status 15 and changes nothing. An upload
    // ends with a good commit, a failed one, cancel, a new begin, a card error, 30 s
    // without an accepted chunk, and a restart. In every case but the first the old file
    // is as it was.
    const UPLOAD_TARGET_STAGING = 0; // then 0x83 names it
    const UPLOAD_TARGET_PANEL_FIRMWARE = 0xff02; // then 0xC8 installs it on one panel at a time
    const UPLOAD_CHUNK_MAX = 4096;
    const UPLOAD_STATUS = {
        REFUSED: 1, // the payload is text
        WRONG_OFFSET: 2, // the payload is the expected offset u32
        NO_CARD: 4,
        MISMATCH: 7, // size or CRC-32 does not match at commit
        DISPLAY_RUNNING: 10, // or the error glyph shows; the upload stays open
        NOT_OPEN: 13,
        UPLOAD_OPEN: 15 // another command while an upload is open
    };
    const UPLOAD_CANCELLED = 'G6_UPLOAD_CANCELLED';
    const UPLOAD_UNKNOWN = 'G6_UPLOAD_UNKNOWN';

    // Target: 0 = the staging file, 1 to n = replace that pattern, 0xFF02 = the panel
    // firmware image. Size 0 is refused by the controller; it is refused here too.
    function encodeUploadBegin(target, size, crc) {
        intIn(target, 0, 0xffff, 'target');
        intIn(size, 1, 0xffffffff, 'size');
        intIn(crc, 0, 0xffffffff, 'crc32');
        return command(OPCODES.UPLOAD_BEGIN, [
            target & 0xff,
            target >> 8,
            ...le32(size),
            ...le32(crc)
        ]);
    }

    function encodeUploadChunk(offset, bytes) {
        intIn(offset, 0, 0xffffffff, 'offset');
        const data = bytes instanceof Uint8Array ? bytes : Uint8Array.from(bytes);
        if (data.length < 1 || data.length > UPLOAD_CHUNK_MAX)
            throw new RangeError(
                'a chunk has 1 to ' + UPLOAD_CHUNK_MAX + ' bytes, got ' + data.length
            );
        const body = new Uint8Array(4 + data.length);
        body.set(le32(offset), 0);
        body.set(data, 4);
        return command(OPCODES.UPLOAD_CHUNK, body);
    }

    function encodeUploadCommit() {
        return command(OPCODES.UPLOAD_COMMIT);
    }

    function encodeUploadCancel() {
        return command(OPCODES.UPLOAD_CANCEL);
    }

    /**
     * The reply to an upload command (0x87, 0x89, 0x8B) →
     *   { ok, status, message, maxChunk | nextOffset | crc32, expectedOffset }
     * or null for what is no reply to one, or an accepted reply that is too short.
     * `expectedOffset` is set for status 2 (send from there); `message` is the
     * controller's text for a refusal.
     */
    function decodeUpload(reply) {
        const r = asResponse(reply);
        if (!r) return null;
        const out = { ok: r.ok, status: r.status, opcode: r.opcode, message: '' };
        if (!r.ok) {
            if (r.status === UPLOAD_STATUS.WRONG_OFFSET && r.payload.length >= 4)
                out.expectedOffset = u32(r.payload, 0);
            else out.message = refusalText(r);
            return out;
        }
        if (r.opcode === OPCODES.UPLOAD_BEGIN) {
            if (r.payload.length < 2) return null;
            out.maxChunk = u16(r.payload, 0);
        } else if (r.opcode === OPCODES.UPLOAD_CHUNK) {
            if (r.payload.length < 4) return null;
            out.nextOffset = u32(r.payload, 0);
        } else if (r.opcode === OPCODES.UPLOAD_COMMIT) {
            if (r.payload.length < 4) return null;
            out.crc32 = u32(r.payload, 0);
        } else return null;
        return out;
    }

    /**
     * One file to the card: begin, chunks, commit. Resolves when the controller has
     * confirmed the commit with the file's own CRC-32. Rejects with an Error whose
     * `status` is the controller's (when it answered) on: a refused begin, chunk or
     * commit; a CRC-32 that is not the file's; a connection error; `cancelled()` (code
     * 'G6_UPLOAD_CANCELLED'). After any failure that can have left the upload open, a
     * cancel (0x8D) is sent so that the controller runs other commands again. The old file
     * is then as it was, with one exception: neither commit was answered (code
     * 'G6_UPLOAD_UNKNOWN'). The file can then be replaced: read it back.
     *
     * What the wire format allows for a reply that did not come is done once each: the
     * chunk is sent again (the controller does not write it twice), and the commit is
     * sent again (the controller answers a repeated commit with the CRC-32 of the last
     * one done). A display that is running (status 10) is not stopped here: the caller
     * decides that, and gets the refusal.
     *
     * @param {function} send (command, opts) → Promise of a reply; a timeout rejects with
     *   a message that contains "response timeout"
     * @param {number} target 0 = staging file, 1..n = that pattern, 0xFF02 = panel firmware
     * @param {Uint8Array} bytes the whole file
     * @param {object} [opts] { chunkBytes (the controller's largest), cancelled(),
     *   check(bytesSent, size) (throws to end the upload; asked, like cancelled(), before
     *   each chunk and before the commit),
     *   onProgress(bytesSent, size), send: options for every request, what (start of every
     *   error text) }
     * @returns {Promise<{size:number, crc32:number, chunks:number, resent:number}>}
     */
    async function uploadFile(send, target, bytes, opts) {
        const o = opts || {};
        const what = o.what || 'upload';
        const file = bytes instanceof Uint8Array ? bytes : Uint8Array.from(bytes);
        const crc = crc32(file);
        const sendOpts = o.send || {};
        const fail = (text, status) => {
            const err = new Error(what + ' ' + text);
            if (status !== undefined) err.status = status;
            return err;
        };
        const isTimeout = (e) => !!e && /response timeout/.test(e.message || '');
        const refusal = (r, doing) =>
            fail(
                'refused at ' +
                    doing +
                    ': ' +
                    (r.message || 'status ' + r.status) +
                    (r.status === UPLOAD_STATUS.DISPLAY_RUNNING ? ' (stop the display first)' : ''),
                r.status
            );
        const goOn = (at) => {
            if (o.check) o.check(at, file.length);
            if (!o.cancelled || !o.cancelled()) return;
            const err = fail('cancelled at ' + at + '/' + file.length + ' bytes');
            err.code = UPLOAD_CANCELLED;
            throw err;
        };
        let open = true; // from the begin on, also when its reply is lost
        let resent = 0;
        let chunks = 0;
        try {
            const begin = decodeUpload(
                await send(encodeUploadBegin(target, file.length, crc), sendOpts)
            );
            if (!begin) throw fail('failed: no reply to the begin that this program can read');
            if (!begin.ok) {
                open = false;
                throw refusal(begin, 'the begin');
            }
            const most = Math.min(begin.maxChunk || UPLOAD_CHUNK_MAX, UPLOAD_CHUNK_MAX);
            const step = o.chunkBytes == null ? most : intIn(o.chunkBytes, 1, most, 'chunkBytes');
            let at = 0;
            let again = false; // the chunk at `at` was sent once already
            while (at < file.length) {
                goOn(at);
                const piece = file.subarray(at, Math.min(at + step, file.length));
                let r;
                try {
                    r = decodeUpload(await send(encodeUploadChunk(at, piece), sendOpts));
                } catch (e) {
                    if (!isTimeout(e) || again) throw e;
                    again = true; // no reply: the same chunk once more
                    resent++;
                    continue;
                }
                if (!r)
                    throw fail(
                        'failed at byte ' + at + ': no chunk reply that this program can read'
                    );
                if (!r.ok) throw refusal(r, 'byte ' + at);
                if (r.nextOffset !== at + piece.length)
                    throw fail(
                        'failed at byte ' +
                            at +
                            ': the controller expects byte ' +
                            r.nextOffset +
                            ' next'
                    );
                at = r.nextOffset;
                again = false;
                chunks++;
                if (o.onProgress) o.onProgress(at, file.length);
            }
            // The commit replaces the old file. It can wait behind other commands, so it is
            // asked once more right before it is written (G6Link.send, `refuse`).
            goOn(at);
            let stopped = null;
            let written = false; // one commit, as far as is known
            const refuse = () => {
                try {
                    goOn(at);
                } catch (e) {
                    stopped = e;
                }
                return stopped;
            };
            let done;
            try {
                try {
                    done = decodeUpload(
                        await send(encodeUploadCommit(), Object.assign({}, sendOpts, { refuse }))
                    );
                } catch (e) {
                    if (stopped || !isTimeout(e)) throw e;
                    written = true;
                    resent++; // no reply: a commit may be sent again
                    done = decodeUpload(await send(encodeUploadCommit(), sendOpts));
                }
                if (!done) throw new Error('no reply that this program can read');
            } catch (e) {
                if (stopped) throw stopped;
                if (!written && e && (e.notSent || e.code === 'ARENA_NOT_SENT')) throw e;
                const err = fail(
                    'not confirmed: the commit got no answer (' +
                        e.message +
                        '). Whether the file on the card was replaced is not known: read it back.'
                );
                err.code = UPLOAD_UNKNOWN;
                throw err;
            }
            // A commit, good or failed, ends the upload on the controller, unless a display
            // is running.
            open = done.status === UPLOAD_STATUS.DISPLAY_RUNNING;
            if (!done.ok) throw refusal(done, 'the commit');
            if (done.crc32 !== crc)
                throw fail(
                    'failed: the controller wrote a file with another check sum (' +
                        hex(le32(done.crc32).reverse()) +
                        ', expected ' +
                        hex(le32(crc).reverse()) +
                        ')'
                );
            return { size: file.length, crc32: crc, chunks, resent };
        } catch (err) {
            if (open) {
                try {
                    await send(encodeUploadCancel(), sendOpts);
                } catch (_) {
                    /* the connection is gone: the upload ends by itself after 30 s, or at the next begin */
                }
            }
            throw err;
        }
    }

    return {
        OPCODES,
        MODES,
        I2C_STATUS_TEXT,
        I2C_READ_MAX,
        PANEL_STATUS_NAMES,
        PANEL_INVENTORY_FLAGS,
        STREAM_BLOCK_BYTES,
        streamFrameBytes,
        encodeAllOff,
        encodeStop,
        encodeSystemReset,
        encodeTrialParams,
        encodeSetFramePosition,
        encodeStreamFrame,
        encodeGetControllerInfo,
        encodeGetHealth,
        encodeGetFramePosition,
        encodeGetFirmwareVersion,
        encodeGetSdInfo,
        encodeSetSdDiag,
        SD_DIAG_LEGACY_SEEK,
        SD_DIAG_NO_SAME_INDEX_SKIP,
        encodeSetTelemetry,
        encodeGetTelemetryBlock,
        TELEMETRY_NO_ACK,
        encodeGetFileCount,
        encodeGetPatternFilename,
        encodeGetPatternInfo,
        encodeSetPatternFilename,
        SD_ROOT_FILES,
        SD_FILE_NOT_FOUND_STATUS,
        SD_ARCHIVE_MAX_ENTRIES,
        crc32,
        buildSdArchiveZip,
        encodeDeletePatternFile,
        encodePurgeMemory,
        encodeGetFirmwareInfo,
        encodeG6ProgramPanel,
        encodeG6VerifyPanel,
        encodePanelInventoryScan,
        encodeGetPanelInventory,
        encodeSetAoVoltage,
        encodeGetAoVoltage,
        encodeGetDigitalOut,
        encodeSetDigitalOut,
        DIO_ROLE_CODES,
        DIO_ROLE_NAMES,
        encodeSetDioRole,
        encodeGetDioRole,
        encodeGetDio34Pwm,
        encodeSetDio34PwmDuty,
        encodeSetDio34PwmPeriod,
        encodeSetDio34Pwm,
        decodeDio34Pwm,
        DIO34_PWM_DUTY_MAX,
        DIO34_PWM_PERIOD_MIN_US,
        DIO34_PWM_PERIOD_MAX_US,
        DIO34_MODE_CODES,
        DIO34_MODE_NAMES,
        DIO34_EDGE_CODES,
        DIO34_EDGE_NAMES,
        DIO34_FLAG_PRESENT,
        DIO34_FLAG_RECORDING,
        DIO34_PAYLOAD_BYTES,
        packDio34Edges,
        encodeSetDio34,
        encodeGetDio34,
        encodeSetAoMode,
        encodeGetAnalogIn,
        ANALOG_CAL_METHODS,
        encodeGetAnalogCal,
        encodeAnalogCalSample,
        encodeAnalogCalDeadband,
        encodeAnalogCalCommit,
        encodeAnalogCalDiscard,
        encodeAnalogCalClear,
        encodeGetI2cScan,
        encodeI2cTransfer,
        decodeControllerInfo,
        decodeHealth,
        decodeFramePosition,
        decodeFirmwareVersion,
        FIRMWARE_VERSION_PAYLOAD_BYTES,
        encodeGetActiveRows,
        encodeSetActiveRows,
        decodeActiveRows,
        ACTIVE_ROWS_PAYLOAD_BYTES,
        encodeGetPanelDiag,
        decodePanelDiag,
        encodeGetPanelReplyStats,
        decodePanelReplySummary,
        decodePanelReplyOne,
        PANEL_REPLY_CLASS_NAMES,
        encodeGetPanelTail,
        decodePanelTailTable,
        decodePanelTailOne,
        PANEL_TAIL_FLAGS,
        panelTailFlagNames,
        panelErrorName,
        PANEL_DIAG_PAYLOAD_BYTES,
        ACTIVE_ROWS_SOURCE_NAMES,
        decodeSdInfo,
        SD_INFO_PAYLOAD_BYTES,
        HEALTH_VERSION,
        HEALTH_PAYLOAD_BYTES,
        HEALTH_LOAD_SECTIONS,
        HEALTH_BREADCRUMB_OPS,
        HEALTH_ISR_NAMES,
        encodeGetCrashReport,
        decodeCrashReport,
        CRASHREPORT_PAYLOAD_BYTES,
        decodeFileCount,
        decodePatternFilename,
        decodePatternInfo,
        decodeSetPatternFilenameResponse,
        decodeAoVoltage,
        decodeDigitalOut,
        decodeDioRole,
        decodeDio34,
        decodeAnalogIn,
        decodeAnalogCalSample,
        decodeAnalogCal,
        ANALOG_CAL_VERSION,
        ANALOG_CAL_PAYLOAD_BYTES,
        ANALOG_CAL_SAMPLE_BYTES,
        ANALOG_CAL_ACTIONS,
        decodeFirmwareInfo,
        decodeProgramPanelResponse,
        decodeI2cScan,
        decodeI2cTransfer,
        decodePanelInventory,
        FEATURE,
        hasFeature,
        BLOCK_BYTES,
        BLOCK_BYTES_LIMIT,
        READ_CANCELLED,
        encodeBlockRead,
        decodeBlock,
        readFileBlocks,
        refusalText,
        RANGE_MAX,
        isRange,
        rangeLight,
        rangeLabel,
        trialRangeParam,
        MODE_CUSTOM,
        PANEL_DISPLAY_NAMES,
        modeByValue,
        modeLabel,
        encodeSetOperatingMode,
        encodeGetOperatingMode,
        decodeOperatingMode,
        BOARDS,
        boardName,
        buildName,
        OPERATING_MODE_BYTES,
        OPERATING_MODE_VERSION,
        RANGE_MAX_EXACT_2P,
        modeProblem,
        CAL_AI2_OTHER_CONVERTER,
        ai2CalRepeat,
        encodeGetMetronome,
        encodeClearMetronome,
        decodeMetronome,
        METRONOME_BYTES,
        SAMPLES_LATEST,
        SAMPLES_MAX,
        SAMPLE_BYTES,
        SAMPLE_STORE,
        encodeGetAnalogSamples,
        decodeAnalogSamples,
        PD_STATE_NAMES,
        encodeGetPowerInput,
        decodePowerInput,
        POWER_INPUT_BYTES,
        encodeGetLinkCounters,
        decodeLinkCounters,
        encodeStartIdentitySweep,
        encodeGetPanelIdentity,
        decodeIdentitySummary,
        decodePanelIdentity,
        decodePageScan,
        decodePageTrig,
        decodePageId,
        IDENTITY_RECORD_BYTES,
        WINDOW_MAX_NS,
        WINDOW_SUM_MAX_NS,
        WINDOW_BANKS,
        windowsProblem,
        encodeGetPanelWindows,
        decodePanelWindows,
        revertibleTable,
        encodeApplyPanelWindows,
        decodeSetPanelWindows,
        SET_RESULT_TEXT,
        FEATURE_NAMES,
        command,
        decodeResponse,
        isDisplayCommand,
        isStop,
        DISPLAY_OPCODES,
        DEFAULT_TIMEOUT_MS,
        TIMEOUT_MS,
        timeoutFor,
        TRIAL_MODES,
        encodeAllOn,
        UPLOAD_TARGET_STAGING,
        UPLOAD_TARGET_PANEL_FIRMWARE,
        UPLOAD_CHUNK_MAX,
        UPLOAD_STATUS,
        UPLOAD_CANCELLED,
        UPLOAD_UNKNOWN,
        encodeUploadBegin,
        encodeUploadChunk,
        encodeUploadCommit,
        encodeUploadCancel,
        decodeUpload,
        uploadFile
    };
})();

// Export for Node.js (CommonJS): the tests.
if (typeof module !== 'undefined' && module.exports) {
    module.exports = G6Wire;
}

// Export for the browser: <script src> callers read window.G6Wire.
if (typeof window !== 'undefined') {
    window.G6Wire = G6Wire;
}
