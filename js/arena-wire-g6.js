/**
 * arena-wire-g6.js — G6 Arena controller wire protocol (encoders + decoder).
 *
 * Pure bytes-in / bytes-out: every encoder returns a Uint8Array request frame,
 * `decodeResponse` parses a response frame, and the field decoders pull typed
 * values out of a decoded response. There is NO I/O here — that lives in
 * js/arena-link.js (the Web Serial transport). Keeping this module pure makes
 * it trivially Node-testable (see tests/test-arena-wire-g6.js).
 *
 * This is a PORT of an already-proven protocol, not a new design. The wire
 * format and opcodes are lifted from, and cross-checked against, the firmware
 * (LED-Display_G6_Firmware_Arena: src/commands.h, src/CommandProcessor.cpp,
 * src/SerialManager.cpp) and the reference host encoders (scripts/web-serial/
 * main.js, scripts/play_pattern.py, scripts/all_on.py, scripts/controller_info.py).
 * The firmware wins any disagreement.
 *
 * Wire format (identical on the USB-CDC serial path and the legacy TCP path):
 *   Request  frame: [length, cmd, params...]   length = #bytes AFTER it.
 *   Response frame: [length, status, echo_cmd, ...payload]   length = #bytes
 *                   after it (status + echo + payload). status == 0 means OK;
 *                   payload is ASCII for most commands, raw bytes for GET_*.
 *
 * So: all-off = `01 00`, all-on = `01 FF`, stop = `01 30`.
 *
 * Browser-global + Node CommonJS export, mirroring js/crc.js / js/g6-encoding.js.
 * No ES `export` keyword on purpose — a top-level `export` would make the file
 * module-only and break plain `<script src=>` loading. Browser callers load via
 * `<script src="js/arena-wire-g6.js">` and read `window.ArenaWireG6`; Node
 * callers use `require('./arena-wire-g6.js')`.
 */

const ArenaWireG6 = (function () {
    'use strict';

    // G4-compatible host command opcodes (src/commands.h). Not every opcode is
    // encoded here — this is the substrate set the web tools need. Stream-frame
    // (0x32) IS encoded (encodeStreamFrame, used by the Arena Console) but uses a
    // different on-wire header than the binary commands below: opcode first, then
    // a uint16 LE payload length (per the firmware SerialManager stream header),
    // not the single leading length byte the `frame()` helper emits.
    // GET/SET_ACTIVE_ROWS opcode numbers (firmware feat/runtime-rows 4cffc98). NOT 0xD0/0xD1:
    // those are the panel-inventory commands below.
    const ACTIVE_ROWS_OPCODES = { get: 0xd2, set: 0xd3 };
    // SET/GET_ANALOG_IN_CONFIG opcode numbers, in ONE place. Decided 2026-12-13: 0x90 (set) /
    // 0x91 (get), the first pair of the free 0x90-0x9F block. Firmware draft pull 79 was built
    // with 0xB2/0xB3, which g6_03-controller.md reserves for Qwiic sensor commands; firmware
    // must move to these numbers before anything in the Studio sends them.
    const AIN_SAMPLER_OPCODES = { set: 0x90, get: 0x91 };

    const OPCODES = {
        ALL_OFF: 0x00,
        SYSTEM_RESET: 0x01, // software reset — acks then reboots (SCB_AIRCR SYSRESETREQ)
        TRIAL_PARAMS: 0x08, // selects mode + pattern (Modes 2/3/4)
        SET_REFRESH_RATE: 0x16,
        GET_REFRESH_RATE: 0x17, // returns current refresh rate as uint16 LE Hz
        SET_PANEL_DISPLAY_MODE: 0x1b, // [02 1B mode] 0=oneshot 1=persist 2=triggered 3=gated; sticky
        GET_PANEL_DISPLAY_MODE: 0x1c, // [01 1C] returns current panel display mode as single byte
        SET_SPI_CLOCK: 0xc5, // uint16 LE MHz (1..30); echoes applied MHz
        GET_SPI_CLOCK: 0xc6, // returns uint16 LE current MHz
        GET_FRAMES_SENT: 0x33, // returns uint32 LE frames pushed to panels
        RESET_FRAMES_SENT: 0x34, // zeroes the frames-sent counter
        GET_FILE_COUNT: 0x80, // returns pattern file count on SD as uint16 LE
        GET_PATTERN_FILENAME: 0x82, // [03 82 idx_lo idx_hi] 1-based; returns 1-byte-len + filename
        GET_PATTERN_INFO: 0x88, // [03 88 idx_lo idx_hi] 1-based; framed reply: header metadata + frame-0 duty cycle (cheap preview)
        SET_PATTERN_FILENAME: 0x83, // [0x83, idx_lo, idx_hi, len, chars…] rename; returns new uint16 LE index
        // [08 8C idx_lo idx_hi off(4) len] 1-based; framed reply: file size u32 LE, offset u32 LE
        // (echo), pattern-list generation u16 LE, index u16 LE (echo), then up to len (max 184)
        // bytes from offset. One small reply per request (feature 'pattern_block_read').
        GET_PATTERN_BLOCK: 0x8c,
        GET_PATTERN_FILE: 0x84, // [03 84 idx_lo idx_hi] 1-based; response: uint64 LE size, then raw bytes
        SET_PATTERN_FILE: 0x85, // [0x85, idx_lo, idx_hi, len64 LE, data…] upload file (bulk stream)
        DELETE_PATTERN_FILE: 0x86, // [03 86 idx_lo idx_hi] delete 1-based pattern; idx=0 deletes pattern.temp
        PURGE_MEMORY: 0x8f, // [01 8F] format the SD card (wipes everything, not just /patterns)
        GET_SD_ARCHIVE: 0x8a, // [01 8A] stream full SD as ZIP; only in ALL_OFF state
        STOP_DISPLAY: 0x30,
        STREAM_FRAME: 0x32, // host-streamed full frame ("FR"+blocks; see encodeStreamFrame)
        SET_ETHERNET_IP: 0xc0, // reserved — not yet implemented
        GET_ETHERNET_IP: 0xc1,
        GET_CONTROLLER_INFO: 0xc2, // returns {version, capability_bitmap}
        SET_DIAG_OUTPUT: 0xc3, // [len=2,0xC3,on] mute/unmute DEBUG_SERIAL diagnostics
        GET_DIAG_OUTPUT: 0xc4, // returns current g_dbg_on state (0/1)
        GET_HEALTH: 0xca, // [01 CA] controller health counters + previous-boot breadcrumb (fw #50)
        GET_CRASHREPORT: 0xcc, // [01 CC] raw 128 B at OCRAM 0x2027FF80: PJRC arm_fault_info_struct + breadcrumbs (gate on 0xCB flags bit 3 = crash report)
        GET_FIRMWARE_VERSION: 0xcb, // [01 CB] build identity: git SHA, branch, date, arena rows×cols (gate on cap bit 7)
        GET_SD_INFO: 0xcd, // SD card identity + volume geometry (fw sd_fastpath; gate on 0xCB flags bit 5)
        SET_SD_DIAG: 0xce, // [02 CE flags] bench A/B: bit0 legacy FAT-chain seek (next open), bit1 no same-index skip (gate on 0xCB bit 6 = sdDiag)
        SET_TELEMETRY: 0xa8, // [04 A8 flags rate_lo rate_hi] telemetry ring: bit0 events on/off (fw feat/telemetry-ring)
        GET_TELEMETRY_BLOCK: 0xa9, // [08 A9 ack_seq u32 max_bytes u16 flags] ack-cursor drain of the ring (js/arena-telemetry.js decodes)
        SET_AO_VOLTAGE: 0xa0, // [03 A0 mv_lo mv_hi] set analog output (BNC J27) 0–5000 mV
        GET_AO_VOLTAGE: 0xa1, // [01 A1] DAC register readback (quantized to the 12-bit DAC) as uint16 LE mV; status 1 "I2C read failed" if the DAC does not answer
        SET_AO_MODE: 0xa3, // [02 A3 mode] 0=programmable | 1=frame_number (io_ext fw)
        GET_ANALOG_IN: 0xa4, // [01 A4] returns Analog In 1+2 as two int16 LE mV (io_ext fw)
        // Analog-in calibration, record version 2 (fw feat/ai-calibration; capability bit 6 `ai_cal`).
        GET_ANALOG_IN_RAW: 0xa5, // [01 A5] raw ADC counts of Analog In 1 + 2, two u16 LE
        SET_ANALOG_CAL: 0xa6, // [len A6 ch action args] two driven points held in RAM, then a commit
        GET_ANALOG_CAL: 0xa7, // [01 A7] the calibration record, 34 B
        // Background analog-in sampler (fw feat/ai-sampler, feature bit 2 `ai_sampler`).
        SET_ANALOG_IN_CONFIG: AIN_SAMPLER_OPCODES.set, // [04 op active_mask log_hz_lo log_hz_hi]; not stored on the controller
        GET_ANALOG_IN_CONFIG: AIN_SAMPLER_OPCODES.get, // [01 op] 21 B state + counters (also the SET reply)
        SET_DIGITAL_OUT: 0xaa, // [03 AA ch state] DO1 (ch=1, J3/D37) or DO2 (ch=2, J4/D35)
        GET_DIGITAL_OUT: 0xab, // [01 AB] returns current state of DO1 and DO2 as two bytes
        SET_DIO_ROLE: 0xac, // [03 AC port role] "Digital IO 1/2 (5V)" role (io_ext fw)
        GET_DIO_ROLE: 0xad, // [01 AD] returns [role1, level1, role2, level2] (io_ext fw)
        SET_DIO34: 0xae, // [03 AE mode edges] "Digital IO 3/4 (5V)" pair: mode 0 inputs / 1 outputs; edges bits 1:0 port 3, 3:2 port 4 (gate on 0xCB flags bit 7)
        GET_DIO34_PWM: 0x93, // [01 93] returns [ver, flags, duty3 u16, duty4 u16, period_us u32, periods u32, timeout_s u8, timeouts u8] (gate: feature bit 9)
        SET_DIO34_PWM: 0x92, // [04 92 ch duty u16] | [05 92 period_us u32] | [08 92 ch duty u16 period_us u32]; same reply (gate: feature bit 9, pair in output mode)
        GET_DIO34: 0xaf, // [01 AF] returns [flags, mode, edges, level3, level4, overflow_episodes u16 LE] (gate on 0xCB flags bit 7)
        SET_FRAME_POSITION: 0x70, // Mode 3: host-commanded frame index
        GET_FRAME_POSITION: 0x72, // [01 72] returns cur_frame_index + frame_count, both uint16 LE
        // Panel firmware / ISP (g6_03-controller.md § Panel firmware update).
        SET_FIRMWARE_FILE: 0xe0, // [0xE0, len64 LE, data…] upload image → /firmware/panel.bin; reply u32 LE CRC-32
        GET_FIRMWARE_INFO: 0xe3, // [01 E3] reply: 32-byte footer {magic[8], version[16], crc32 LE, size LE}
        G6_PROGRAM_PANEL: 0xc8, // [02 C8 panel_index] reflash one panel from /firmware/panel.bin via SPI ISP
        G6_VERIFY_PANEL: 0xc9, // [02 C9 panel_index] CRC the panel's running app flash vs /firmware/panel.bin footer
        PANEL_INVENTORY_SCAN: 0xd0, // [02 D0 action] re-probe the fleet: 0 presence (keeps fingerprints), 1 presence + fresh fingerprints; replies with 0xD1 page 0 (feature bit 0)
        GET_PANEL_INVENTORY: 0xd1, // [01 D1] | [02 D1 first] per-panel presence + firmware fingerprint, 32-panel pages (feature bit 0)
        // Active panel rows (fw src/ArenaRows.h): how many of the build's panel rows the controller
        // drives, stored in its EEPROM. Gate BOTH on GET_FIRMWARE_VERSION ver >= 2 (`rowsSetting`).
        GET_ACTIVE_ROWS: ACTIVE_ROWS_OPCODES.get, // [01 D2] returns [active rows, rows of this build, cols, source]
        GET_PANEL_REPLY_STATS: 0xd4, // [01 D4] summary | [02 D4 panel] one panel (1-based). Allowed while the display runs. Gate: feature bit 3
        GET_PANEL_TAIL: 0xd8, // [01 D8] table of every panel | [02 D8 panel] one panel (1-based). Controller memory only, allowed while the display runs. Gate: feature bit 8
        GET_PANEL_DIAG: 0xd6, // [02 D6 panel] 1-based; ONE panel's diagnostics record (temperature, counters). Display stopped. Gate: feature bit 6
        SET_ACTIVE_ROWS: ACTIVE_ROWS_OPCODES.set, // [02 D3 rows] rows 1..build rows, 0 = erase the setting; display must be stopped; same 4-byte reply
        // Qwiic / STEMMA QT I2C bridge (feature bit 1, arena_12-18 jack J2 = Wire1). Sensor-agnostic:
        // every register map lives host-side (js/qwiic-drivers.js). 0xB2–0xBF stay reserved.
        GET_I2C_SCAN: 0xb0, // [01 B0] returns [count, addr...] — every 7-bit address that ACKs (setup only: ~10 ms loop stall)
        I2C_TRANSFER: 0xb1, // [len B1 addr wlen w... rlen] write then repeated-start read; returns rlen bytes
        ALL_ON: 0xff
    };

    // Stream-frame payload byte counts (firmware constants.h): a 4-byte
    // "FR"+frame_index prefix followed by 20 row-major panel blocks. GS2 blocks
    // are 53 B, GS16 blocks are 203 B → 4 + 20*53 and 4 + 20*203. The firmware
    // infers the grayscale mode from the payload size, so these are the only two
    // lengths it accepts (full-grid 20-panel arenas, e.g. G6_2x10).
    const STREAM_FRAME_BYTES = { GS2: 1064, GS16: 4064 };

    // Display modes (trial-params `mode` byte). 5 = stream is set via a
    // different command and is not encodable here.
    const MODES = {
        OPEN_LOOP: 2, // host-free frame advance at frame_rate (negative = reverse)
        SHOW_FRAME: 3, // host sets the frame via SET_FRAME_POSITION
        CLOSED_LOOP: 4 // analog-in × gain, computed on the controller
    };

    // Panel display modes (set/get-panel-display-mode 0x1B/0x1C low 2 bits).
    // Index === wire value; use PANEL_DISPLAY_MODE_NAMES[mode] for labels. Only
    // oneshot/persist are physically exercisable today — triggered/gated need an
    // EINT trigger line the Slim controller lacks (wire-complete, not yet wired).
    const PANEL_DISPLAY_MODE_NAMES = ['oneshot', 'persist', 'triggered', 'gated'];

    // Capability bitmap bits in the get-controller-info (0xC2) reply
    // (controller_info.py / main.js, g6_03-controller.md § 5).
    const CAPABILITY_BITS = [
        [0, 'g6_mode'],
        [1, 'v2_local_storage'],
        [2, 'mode_1_tsi'],
        [3, 'v3_triggered'],
        [4, 'v3_gated'],
        // Extended I/O command set (#135): SET_DIO_ROLE 0xAC / GET_DIO_ROLE
        // 0xAD / SET_AO_MODE 0xA3 / GET_ANALOG_IN 0xA4 — hosts detect the
        // DIO-role machinery by this bit, not by firmware-version guessing.
        [5, 'io_ext'],
        // Per-board analog-input calibration (fw #47): GET_ANALOG_IN_RAW 0xA5 /
        // SET_ANALOG_CAL 0xA6 / GET_ANALOG_CAL 0xA7 + the 0xA4 flags byte.
        [6, 'ai_cal'],
        // Controller health counters + reset breadcrumb (GET_HEALTH 0xCA) — the
        // fw #50 soak/post-mortem probe. Hosts grey the health readout without it.
        [7, 'health']
    ];

    // The capability byte is full. New command families are advertised in the
    // feature bitmap appended to the 0xC2 reply after the MAC: payload[8] = N
    // bytes follow, bit k (LSB of features[0] = bit 0) = feature k. Presence is
    // signalled by payload length, like the MAC (g6_03-controller.md § 0xC2).
    const FEATURE_BITS = [
        [0, 'panel_inventory'], // PANEL_INVENTORY_SCAN 0xD0 / GET_PANEL_INVENTORY 0xD1
        [1, 'qwiic_i2c'], // GET_I2C_SCAN 0xB0 / I2C_TRANSFER 0xB1 (boards with the Qwiic jack: arena_12-18, arena_10-14)
        [2, 'ai_sampler'], // background analog-in sampler: SET/GET_ANALOG_IN_CONFIG + STATE kind 18 (was reserved as ai_stream)
        [3, 'panel_reply_check'], // GET_PANEL_REPLY_STATS 0xD4 / SET_PANEL_REPLY_CHECK 0xD5 + STATE kinds 16/17
        [4, 'mode4_input'], // trial params 13th byte (loop input) + STATE kind 19. Decided 2026-12-13: this
        // feature keeps bit 4; PSRAM duty and panel diagnostics take bits 5 and 6.
        [5, 'psram_duty'], // PSRAM replay takes [index u16, duty u8] (fw issue #40)
        [6, 'panel_diag'], // GET_PANEL_DIAG 0xD6: one panel's diagnostics record
        // Analog-in calibration from Analog Out: the 0xA6 commit takes a method byte and
        // accepts points 3 V apart (methods 2 and 3).
        [7, 'ai_cal_short_span'],
        [8, 'panel_tail'], // GET_PANEL_TAIL 0xD8: every panel's latest temperature + status flags (decided 2026-12-14)
        [9, 'dio34_pwm'], // GET_DIO34_PWM 0x93 / SET_DIO34_PWM 0x92: PWM on Digital IO 3/4 in output mode
        // The 0xD0/0xD1 flags byte reports the boot panel scan that has not run yet
        // (PANEL_INVENTORY_FLAGS.BOOT_SCAN_PENDING). Bits 10 and 11 belong to firmware
        // features this module does not use yet.
        [12, 'boot_scan_flag'],
        // GET_PATTERN_BLOCK 0x8C: a pattern file, or a manifest file (SD_ROOT_FILES), is read in
        // small framed blocks. Chrome's serial layer on macOS holds about 1 KB of input and
        // drops the rest, so the 0x84 and 0x8A streams lose bytes there (and a lost byte next
        // to 0xFF reads as "Break received").
        [13, 'pattern_block_read']
    ];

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
        // FP_IN_PROGRESS are both clear (js/arena-session.js, boot gate).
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
            value !== MODES.OPEN_LOOP &&
            value !== MODES.SHOW_FRAME &&
            value !== MODES.CLOSED_LOOP
        ) {
            throw new RangeError(
                'mode must be 2 (open-loop), 3 (show-frame), or 4 (closed-loop), got ' + value
            );
        }
        return value;
    }

    // Frame a command: [length, cmd, ...params] with length = #bytes after it.
    function frame(cmd, params) {
        params = params || [];
        return Uint8Array.from([params.length + 1, cmd, ...params]);
    }

    /**
     * True for a request that changes what the arena shows: ALL_ON / ALL_OFF, TRIAL_PARAMS,
     * STOP_DISPLAY, SET_FRAME_POSITION, a STREAM_FRAME, and the PSRAM display requests
     * 0x3A / 0x3B (no encoder here; reachable through the Console's raw sender). An ordinary
     * request is [len, opcode, ...] with len + 1 bytes in all. The bulk requests (stream
     * frame, pattern upload and rename, firmware upload) start with the opcode instead, so
     * the opcode is byte 0 whenever the total length does not fit the length prefix.
     */
    function isDisplayCommand(bytes) {
        if (!bytes || bytes.length < 2) return false;
        const op = bytes.length === bytes[0] + 1 ? bytes[1] : bytes[0];
        return (
            op === OPCODES.ALL_ON ||
            op === OPCODES.ALL_OFF ||
            op === OPCODES.TRIAL_PARAMS ||
            op === OPCODES.STOP_DISPLAY ||
            op === OPCODES.STREAM_FRAME ||
            op === OPCODES.SET_FRAME_POSITION ||
            op === 0x3a || // display-psram-index
            op === 0x3b // psram-play
        );
    }

    // ───────────────────────────── encoders ───────────────────────────────
    // Each returns a Uint8Array request frame ready to write to the transport.

    function encodeAllOn() {
        return frame(OPCODES.ALL_ON); // 01 FF
    }

    function encodeAllOff() {
        return frame(OPCODES.ALL_OFF); // 01 00
    }

    function encodeStop() {
        return frame(OPCODES.STOP_DISPLAY); // 01 30
    }

    function encodeSystemReset() {
        return frame(OPCODES.SYSTEM_RESET); // 01 01
    }

    /**
     * trial-params (0x08) — select display mode + pattern + timing.
     * Emits the documented 13-byte combined command:
     *   [0C 08 mode pat(LE16) rate(LE16) init(LE16) gain(LE16) duration(LE16)]
     * The length byte 0x0C = 12 = cmd + 11 param bytes, all required (fw #4
     * canonical re-layout: gain widened to int16, moved after init_pos, plus
     * a new controller-run Duration field). Passing `duty` appends a 12th
     * param byte (length 0x0D / 14 bytes total); omitting it keeps the
     * 11-param form (fw #33 accepts both).
     *
     * @param {object} p
     * @param {number} [p.mode=2]       display mode (2 open / 3 show-frame / 4 closed)
     * @param {number} [p.patternId=1]  1-based pattern id (Nth .pat in /patterns)
     * @param {number} [p.frameRate=0]  frame-advance rate in Hz, int16 — negative
     *                                  plays Mode 2 in REVERSE (G4-style count-down;
     *                                  fw ee74c33+); sign ignored in Modes 3/4
     * @param {number} [p.initPos=0]    initial frame index (0-based)
     * @param {number} [p.gain=0]       signed int16 velocity gain (Mode 4: tenths of fps per volt, 10 = 1 fps/V)
     * @param {number} [p.duration=0]   controller-run trial length, in SECONDS
     *                                  (converted to AC::constants::duration_tick_ms —
     *                                  10 ms — ticks on the wire); `0` = no auto-stop,
     *                                  the controller runs until told to stop
     * @param {number} [p.duty]         per-trial duty override 0-255 (fw #33,
     *                                  stateless: declared at trial start, cleared
     *                                  on ALL_OFF / SET_PATTERN_ID). Omitted or `0`
     *                                  = the pattern's stored duty_cycle flows
     *                                  through unchanged; transmit-time only.
     * @param {number} [p.loopInput]    Mode 4 loop input (fw feat/ai-sampler): 0 =
     *                                  Analog In 1, 1 = Analog In 1 minus Analog In 2.
     *                                  Appends a 13th param byte (length 0x0E) and
     *                                  forces the duty byte (0 when not given). The
     *                                  CALLER gates this on the firmware's feature
     *                                  bit BEFORE sending: older firmware accepts the
     *                                  longer frame, ignores the byte and runs on
     *                                  Analog In 1, so an OK reply proves nothing.
     *                                  On that firmware gain is tenths of fps per
     *                                  volt (fps = V x gain / 10).
     */
    function encodeTrialParams(p) {
        p = p || {};
        const mode = requireMode(p.mode === undefined ? MODES.OPEN_LOOP : p.mode);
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
        ); // seconds -> 10ms ticks, matching AC::constants::duration_tick_ms
        // mode, pat(2), rate(2), init(2), gain(2), duration(2) = 11 param bytes.
        const params = [mode, ...pat, ...rate, ...init, ...gain, ...durationTicks];
        const loopInput = p.loopInput === undefined ? undefined : p.loopInput;
        if (loopInput !== undefined && loopInput !== 0 && loopInput !== 1) {
            throw new RangeError(
                'loopInput must be 0 (Analog In 1) or 1 (Analog In 1 - Analog In 2), got ' +
                    loopInput
            );
        }
        if (p.duty !== undefined || loopInput !== undefined) {
            // optional 12th param byte; the loop input needs it in place (0 = pattern's stored duty)
            params.push(u8(p.duty === undefined ? 0 : p.duty, 'duty'));
        }
        if (loopInput !== undefined) params.push(loopInput); // optional 13th param byte (fw feat/ai-sampler)
        return frame(OPCODES.TRIAL_PARAMS, params); // 0C/0D/0E 08 ...
    }

    // set-frame-position (0x70) — Mode 3 host-commanded frame index (u16 LE).
    function encodeSetFramePosition(index) {
        return frame(OPCODES.SET_FRAME_POSITION, u16le(index, 'index')); // 03 70 lo hi
    }

    /**
     * stream-frame (0x32) — host-streamed full frame. The controller copies the
     * payload into its frame buffer, enters STREAMING_FRAME, and displays it
     * until the next command (no pattern/SD prerequisite).
     *
     * UNLIKE the binary commands above, the on-wire header is opcode-first with a
     * 2-byte little-endian payload length: [0x32, len_lo, len_hi, ...payload]
     * (firmware SerialManager stream header), NOT the single leading length byte
     * the `frame()` helper emits. `payload` is the per-frame body — a 4-byte
     * "FR"+frame_index prefix followed by the row-major panel blocks — i.e.
     * exactly one .pat frame minus its 2-byte CRC trailer. Build it by reusing
     * the proven pattern encoder and slicing off the file header + trailer:
     *     const buf = new Uint8Array(PatEncoder.encodeG6({ ...one frame... }));
     *     const len = STREAM_FRAME_BYTES[gs === 2 ? 'GS2' : 'GS16'];
     *     const payload = buf.subarray(PatEncoder.G6_HEADER_SIZE,
     *                                  PatEncoder.G6_HEADER_SIZE + len);
     * That guarantees a streamed frame displays exactly as the same .pat would
     * from SD. The firmware infers GS2 vs GS16 from the payload length, so only
     * the two STREAM_FRAME_BYTES sizes are accepted.
     *
     * Correlation note: because the opcode is byte 0 (not byte 1), pass the
     * matching expectedCmd to the transport — link.send(frame, {expectedCmd: 0x32}).
     *
     * @param {Uint8Array|number[]} payload per-frame body (1064 GS2 / 4064 GS16)
     * @returns {Uint8Array} on-wire stream frame [0x32, len_lo, len_hi, ...payload]
     */
    // Stream-frame payload size for a firmware build that drives `panels` panels:
    // 4-byte prefix + one block per panel (GS2 53 B, GS16 203 B). The firmware
    // accepts exactly its compiled panel count (constants.h panel_count_per_frame):
    // 20 on the 2x10 build (1064 / 4064 = STREAM_FRAME_BYTES), 48 on 4x12, etc.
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
        if (body.length > 0xffff)
            throw new RangeError('stream-frame payload exceeds the u16 length field');
        const out = new Uint8Array(3 + body.length);
        out[0] = OPCODES.STREAM_FRAME; // 0x32
        out[1] = body.length & 0xff; // payload length lo
        out[2] = (body.length >> 8) & 0xff; // payload length hi
        out.set(body, 3);
        return out;
    }

    // set-refresh-rate (0x16) — host override of the panel re-transmit rate (Hz, u16 LE).
    function encodeSetRefreshRate(hz) {
        return frame(OPCODES.SET_REFRESH_RATE, u16le(hz, 'hz')); // 03 16 lo hi
    }

    // get-refresh-rate (0x17) — read the current re-transmit rate.
    function encodeGetRefreshRate() {
        return frame(OPCODES.GET_REFRESH_RATE); // 01 17
    }

    // get-refresh-rate / set-refresh-rate reply carries the rate as uint16 LE Hz.
    function decodeRefreshRate(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 2) return null;
        return r.payload[0] | (r.payload[1] << 8);
    }

    // set-panel-display-mode (0x1B) — sticky panel display mode applied to every
    // frame the controller forwards/synthesizes (SD, streamed, ALL_ON). mode:
    // 0 oneshot / 1 persist / 2 triggered / 3 gated. Echoes the mode byte back.
    function encodeSetPanelDisplayMode(mode) {
        requireInt(mode, 'mode');
        if (mode < 0 || mode > 3) {
            throw new RangeError(
                'mode must be 0..3 (oneshot/persist/triggered/gated), got ' + mode
            );
        }
        return frame(OPCODES.SET_PANEL_DISPLAY_MODE, [mode]); // 02 1B mode
    }

    // get-panel-display-mode (0x1C) — read the current sticky panel display mode.
    function encodeGetPanelDisplayMode() {
        return frame(OPCODES.GET_PANEL_DISPLAY_MODE); // 01 1C
    }

    // set/get-panel-display-mode (0x1B/0x1C) reply carries the mode as a single
    // byte (0..3). Returns the mode number, or null on error / short payload.
    function decodePanelDisplayMode(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 1) return null;
        return r.payload[0];
    }

    // set-spi-clock (0xC5) — panel SPI master clock in whole MHz (u16 LE); echoes
    // applied MHz. The firmware clamps to 1..30 MHz, so reject out-of-range here.
    function encodeSetSpiClock(mhz) {
        requireInt(mhz, 'mhz');
        if (mhz < 1 || mhz > 30) {
            throw new RangeError('mhz must be 1..30, got ' + mhz);
        }
        return frame(OPCODES.SET_SPI_CLOCK, u16le(mhz, 'mhz')); // 03 C5 lo hi
    }

    function encodeGetSpiClock() {
        return frame(OPCODES.GET_SPI_CLOCK); // 01 C6
    }

    function encodeGetFramesSent() {
        return frame(OPCODES.GET_FRAMES_SENT); // 01 33
    }

    function encodeResetFramesSent() {
        return frame(OPCODES.RESET_FRAMES_SENT); // 01 34
    }

    function encodeGetIp() {
        return frame(OPCODES.GET_ETHERNET_IP); // 01 C1
    }

    function encodeGetControllerInfo() {
        return frame(OPCODES.GET_CONTROLLER_INFO); // 01 C2
    }

    // get-file-count (0x80) — number of *.pat files in /patterns on the SD card.
    function encodeGetFileCount() {
        return frame(OPCODES.GET_FILE_COUNT); // 01 80
    }

    // set-pattern-filename (0x83) — rename pattern at 1-based idx (0 = pattern.temp).
    // Returns new 1-based uint16 index after re-sort via decodeSetPatternFilenameResponse.
    // Uses opcode-first framing (same as 0x85): [0x83, idx_lo, idx_hi, name_len, chars…]
    // NOT frame() — the standard length-prefixed framing overflows for filenames > 45 chars
    // because the length byte would equal or exceed STREAM_FRAME_CMD (0x32 = 50).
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
        return new Uint8Array([
            OPCODES.SET_PATTERN_FILENAME,
            ...idx,
            nameBytes.length,
            ...nameBytes
        ]);
    }

    // set-pattern-file (0x85) — upload a .pat file. Opcode-first framing (NOT
    // the standard frame() helper): [0x85, idx_lo, idx_hi, len_b0..b7, data…]
    // idx = 0 writes to /patterns/pattern.temp; idx >= 1 overwrites that pattern.
    function encodeSetPatternFile(index, data) {
        requireInt(index, 'index');
        if (index < 0 || index > 0xffff) {
            throw new RangeError('index must be 0..65535, got ' + index);
        }
        const fileData = data instanceof Uint8Array ? data : new Uint8Array(data);
        const len = fileData.length;
        // [0x85, idx_lo, idx_hi, len_b0..b7, file_data…]
        const out = new Uint8Array(11 + len);
        out[0] = OPCODES.SET_PATTERN_FILE;
        out[1] = index & 0xff;
        out[2] = (index >> 8) & 0xff;
        // uint64 LE length — upper 4 bytes are 0 (files < 4 GB in practice).
        out[3] = len & 0xff;
        out[4] = (len >> 8) & 0xff;
        out[5] = (len >> 16) & 0xff;
        out[6] = (len >> 24) & 0xff;
        out[7] = 0;
        out[8] = 0;
        out[9] = 0;
        out[10] = 0;
        out.set(fileData, 11);
        return out;
    }

    // ─────────────────────── panel firmware / ISP ─────────────────────────

    // set-firmware-file (0xE0) — upload a panel firmware image to the controller
    // SD as /firmware/panel.bin (the controller holds a single firmware at a
    // time, so there is NO index). Opcode-first framing like 0x85:
    //   [0xE0, len_b0..b7 (uint64 LE), file_data…]
    // Reply payload: uint32 LE CRC-32 of the stored bytes (decodeSetFirmwareFileResponse).
    function encodeSetFirmwareFile(data) {
        const fileData = data instanceof Uint8Array ? data : new Uint8Array(data);
        const len = fileData.length;
        const out = new Uint8Array(9 + len);
        out[0] = OPCODES.SET_FIRMWARE_FILE;
        // uint64 LE length — upper 4 bytes are 0 (firmware images are < 4 GB).
        out[1] = len & 0xff;
        out[2] = (len >> 8) & 0xff;
        out[3] = (len >> 16) & 0xff;
        out[4] = (len >> 24) & 0xff;
        out[5] = 0;
        out[6] = 0;
        out[7] = 0;
        out[8] = 0;
        out.set(fileData, 9);
        return out;
    }

    // get-firmware-info (0xE3) — read the 32-byte footer of /firmware/panel.bin.
    function encodeGetFirmwareInfo() {
        return frame(OPCODES.GET_FIRMWARE_INFO); // 01 E3
    }

    // g6-program-panel (0xC8) — reflash one panel from /firmware/panel.bin over
    // the SPI ISP path. `panelNumber` is 1-based (matches the panel-map labels);
    // the controller converts to its 0-based arena index. Long-running (stage to
    // LittleFS + reboot + OTA install), so give the transport a generous timeout.
    function encodeG6ProgramPanel(panelNumber) {
        if (panelNumber < 1) throw new RangeError('panelNumber is 1-based (>= 1)');
        return frame(OPCODES.G6_PROGRAM_PANEL, [u8(panelNumber, 'panelNumber')]); // 02 C8 n
    }

    // g6-verify-panel (0xC9) — CRC the panel's running app flash against the SD
    // footer (ISP_ENTER + ISP_VERIFY_CRC). Confirms a g6-program-panel install
    // actually took; no reboot, no flash write. `panelNumber` is 1-based.
    function encodeG6VerifyPanel(panelNumber) {
        if (panelNumber < 1) throw new RangeError('panelNumber is 1-based (>= 1)');
        return frame(OPCODES.G6_VERIFY_PANEL, [u8(panelNumber, 'panelNumber')]); // 02 C9 n
    }

    // get-pattern-filename (0x82) — filename for the 1-based pattern index on SD.
    function encodeGetPatternFilename(index) {
        requireInt(index, 'index');
        if (index < 1) {
            throw new RangeError('index must be >= 1 (1-based), got ' + index);
        }
        return frame(OPCODES.GET_PATTERN_FILENAME, u16le(index, 'index')); // 03 82 lo hi
    }

    // get-pattern-info (0x88) — cheap header metadata for the 1-based pattern:
    // frame count, grayscale, geometry, arena/observer id, file size, and the
    // first frame's panel-0 duty cycle. A small framed reply (NOT the 0x84 bulk
    // path), so it sidesteps the bulk-download stall and needs no ALL_OFF.
    function encodeGetPatternInfo(index) {
        requireInt(index, 'index');
        if (index < 1) throw new RangeError('index must be >= 1 (1-based), got ' + index);
        return frame(OPCODES.GET_PATTERN_INFO, u16le(index, 'index')); // 03 88 lo hi
    }

    // get-pattern-block (0x8C) — up to `length` bytes of the 1-based pattern from `offset`.
    // A normal framed request (link.send()). Read a whole file with
    // ArenaSession.readPatternFile(), which asks block after block.
    // The reply: file size u32, the request's offset u32, pattern-list generation u16 (it
    // changes when a file on the card is added, deleted, renamed or rewritten), the request's
    // index u16, then the bytes. Index and offset are echoed so that a reply that belongs to
    // an earlier request is not taken for this one.
    const PATTERN_BLOCK_HEADER = 12;
    const PATTERN_BLOCK_MAX = 184; // firmware kBlockMaxBytes: 12 B header + 184 B = the largest reply payload
    function encodeGetPatternBlock(index, offset, length) {
        requireInt(index, 'index');
        requireInt(offset, 'offset');
        if (index < 1) throw new RangeError('index must be >= 1 (1-based), got ' + index);
        if (offset < 0 || offset > 0xffffffff)
            throw new RangeError('offset out of range: ' + offset);
        const n = length == null ? PATTERN_BLOCK_MAX : length;
        requireInt(n, 'length');
        if (n < 0 || n > PATTERN_BLOCK_MAX)
            throw new RangeError('length must be 0..' + PATTERN_BLOCK_MAX + ', got ' + n);
        return frame(OPCODES.GET_PATTERN_BLOCK, [
            ...u16le(index, 'index'),
            offset & 0xff,
            (offset >>> 8) & 0xff,
            (offset >>> 16) & 0xff,
            (offset >>> 24) & 0xff,
            n
        ]); // 08 8C idx(2) off(4) len
    }
    // → { ok, status, fileSize, data (Uint8Array), message } or null (no frame, wrong echo).
    function decodePatternBlock(resp) {
        const r = asResponse(resp);
        if (!r || r.echoCmd !== OPCODES.GET_PATTERN_BLOCK) return null;
        if (!r.ok) {
            return {
                ok: false,
                status: r.status,
                fileSize: null,
                offset: null,
                generation: null,
                index: null,
                data: new Uint8Array(0),
                message: String.fromCharCode.apply(null, r.payload)
            };
        }
        if (r.payload.length < PATTERN_BLOCK_HEADER) return null;
        const p = r.payload;
        const u32 = (i) => (p[i] | (p[i + 1] << 8) | (p[i + 2] << 16) | (p[i + 3] << 24)) >>> 0;
        return {
            ok: true,
            status: 0,
            fileSize: u32(0),
            offset: u32(4),
            generation: p[8] | (p[9] << 8),
            index: p[10] | (p[11] << 8),
            data: p.slice(PATTERN_BLOCK_HEADER),
            message: ''
        };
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

    // get-pattern-file (0x84) — request raw content of the 1-based pattern.
    // Use link.sendBulkRead() (not link.send()) to receive the streaming response.
    function encodeGetPatternFile(index) {
        requireInt(index, 'index');
        if (index < 1) throw new RangeError('index must be >= 1 (1-based), got ' + index);
        return frame(OPCODES.GET_PATTERN_FILE, u16le(index, 'index')); // 03 84 lo hi
    }

    // purge-memory (0x8F): format the SD card (wipes everything, not just
    // /patterns: also /firmware/panel.bin and both manifests). Much slower
    // than the per-file delete it replaced; give it a generous timeout.
    // A full-card SD.format() scales with card capacity — far beyond the old 10–15 s
    // /patterns delete (LAB-160; Modular-LED-Display g6_03-controller § 0x8F purge-memory).
    // Every page that sends 0x8F uses THIS value, so it is set in one place.
    const PURGE_MEMORY_TIMEOUT_MS = 120000;

    function encodePurgeMemory() {
        return frame(OPCODES.PURGE_MEMORY); // 01 8F
    }

    // delete-pattern-file (0x86) — delete the pattern at 1-based index.
    // index=0 deletes /patterns/pattern.temp if it exists.
    function encodeDeletePatternFile(index) {
        requireInt(index, 'index');
        if (index < 0 || index > 0xffff)
            throw new RangeError('index out of range [0, 65535], got ' + index);
        return frame(OPCODES.DELETE_PATTERN_FILE, u16le(index, 'index')); // 03 86 lo hi
    }

    // get-sd-archive (0x8A) — trigger full SD content as a ZIP download.
    // Only accepted when the display is in ALL_OFF (waiting) state.
    function encodeGetSdArchive() {
        return frame(OPCODES.GET_SD_ARCHIVE); // 01 8A
    }

    // set-ao-voltage (0xA0) — drive the MCP4725 DAC (BNC J27) to a DC level.
    // mv: 0–5000 millivolts; 0 drives DAC code 0 (0 V = effectively off).
    // Firmware converts: dacCode = mv * 4095 / 5000.
    function encodeSetAoVoltage(mv) {
        requireInt(mv, 'mv');
        if (mv < 0 || mv > 5000) {
            throw new RangeError('mv must be 0..5000, got ' + mv);
        }
        return frame(OPCODES.SET_AO_VOLTAGE, u16le(mv, 'mv')); // 03 A0 lo hi
    }

    // get-ao-voltage (0xA1) — read the AO level back from the DAC register (mV, uint16 LE).
    // It is the DAC's own value, quantized to 12 bits, not an echo of the last command;
    // the firmware answers status 1 "I2C read failed" when the DAC does not respond.
    function encodeGetAoVoltage() {
        return frame(OPCODES.GET_AO_VOLTAGE); // 01 A1
    }

    // set-digital-out (0xAA) — drive a "Digital IO n (5V)" BNC HIGH/LOW as a TTL output.
    // channel: 1 = "Digital IO 1 (5V)" (J3, D37), 2 = "Digital IO 2 (5V)" (J4, D35) —
    // channel number == board silkscreen number == rig io: port number.
    // channel 3 | 4 = "Digital IO 3/4 (5V)" (arena_10-14, arena_10-10 v2): accepted by
    // the firmware only while the pair is in output mode (SET_DIO34 mode 1, no
    // auto-promote) and only on firmware that advertises 0xCB flags bit 7 (`dio34`) —
    // older firmware rejects the channel with an error glyph, so callers gate on it.
    // state: true/1 = HIGH, false/0 = LOW
    function encodeSetDigitalOut(channel, state) {
        if (channel !== 1 && channel !== 2 && channel !== 3 && channel !== 4)
            throw new RangeError('channel must be 1..4, got ' + channel);
        return frame(OPCODES.SET_DIGITAL_OUT, [channel, state ? 1 : 0]); // 03 AA ch state
    }

    // get-digital-out (0xAB) — read current state of both digital outputs.
    // Response payload: [do1_state, do2_state], each 0 (LOW) or 1 (HIGH).
    function encodeGetDigitalOut() {
        return frame(OPCODES.GET_DIGITAL_OUT); // 01 AB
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
        return frame(OPCODES.SET_DIO_ROLE, [port, code]); // 03 AC port role
    }

    // get-dio-role (0xAD) — read both ports' roles + live pin levels (the BNC
    // level, through the translator, when the port is in an input role).
    function encodeGetDioRole() {
        return frame(OPCODES.GET_DIO_ROLE); // 01 AD
    }

    // ── "Digital IO 3 (5V)" / "Digital IO 4 (5V)" pair (fw src/DioPair.h) ───────────
    // The two ports share ONE direction line: both inputs (mode 0, boot default) or
    // both programmable outputs (mode 1, driven with SET_DIGITAL_OUT channel 3 | 4).
    // Input edge logging is per port: off | rising | falling | both. Each selected
    // edge becomes a telemetry STATE record of kind 15 (js/arena-telemetry.js).
    // GATE every 0xAE / 0xAF send on decodeFirmwareVersion().dio34 (0xCB flags bit 7):
    // older firmware answers an unknown opcode with an error glyph on the arena.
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
        return frame(OPCODES.SET_DIO34, [m, edges]); // 03 AE mode edges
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
        return frame(OPCODES.GET_DIO34_PWM); // 01 93
    }
    /** Duty of one port: [04 92 ch duty_lo duty_hi]. */
    function encodeSetDio34PwmDuty(ch, duty) {
        return frame(OPCODES.SET_DIO34_PWM, [pwmChannel(ch)].concat(pwmDuty(duty)));
    }
    /** Period of BOTH ports: [05 92 period_us u32]. */
    function encodeSetDio34PwmPeriod(us) {
        return frame(OPCODES.SET_DIO34_PWM, pwmPeriod(us));
    }
    /** Duty of one port and the shared period in one step: [08 92 ch duty u16 period_us u32]. */
    function encodeSetDio34Pwm(ch, duty, us) {
        return frame(OPCODES.SET_DIO34_PWM, [pwmChannel(ch)].concat(pwmDuty(duty), pwmPeriod(us)));
    }
    // Host timeout: a duty set with 0x92 drops to 0 when the controller gets no command
    // for this many seconds (0 = off, 0..255). Allowed in every mode; not stored.
    function encodeSetDio34PwmTimeout(seconds) {
        if (!Number.isInteger(seconds) || seconds < 0 || seconds > 255)
            throw new RangeError('PWM host timeout must be 0..255 s (got ' + seconds + ')');
        return frame(OPCODES.SET_DIO34_PWM, [seconds]); // 02 92 s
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
        return frame(OPCODES.GET_DIO34); // 01 AF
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
        return frame(OPCODES.SET_AO_MODE, [code]); // 02 A3 mode
    }

    // get-analog-in (0xA4) — read both "Analog In n (±10V)" BNCs.
    function encodeGetAnalogIn() {
        return frame(OPCODES.GET_ANALOG_IN); // 01 A4
    }

    // ───────────────────────────── decoders ───────────────────────────────

    /**
     * Parse a complete response frame [length, status, echo_cmd, ...payload].
     * `length` counts the bytes after itself. Returns a structured object, or
     * null for an absent / incomplete / too-short-to-be-a-response frame.
     *
     * @param {Uint8Array|number[]} bytes a full response frame (incl. length byte)
     * @returns {{length:number,status:number,echoCmd:number,payload:Uint8Array,ok:boolean}|null}
     */
    function decodeResponse(bytes) {
        if (!bytes || bytes.length === 0) return null;
        // Normalize to Uint8Array so a plain number[] works too (TypedArray.slice
        // throws on a non-typed-array receiver — see tests).
        const buf = bytes instanceof Uint8Array ? bytes : Uint8Array.from(bytes);
        const length = buf[0];
        // A response carries at least status + echo_cmd, so length >= 2.
        if (length < 2) return null;
        // Need every byte the length claims; otherwise the frame is incomplete.
        if (buf.length < 1 + length) return null;
        const status = buf[1];
        const echoCmd = buf[2];
        // payload = the bytes after echo_cmd, bounded by the claimed length.
        const payload = buf.slice(3, 1 + length);
        return { length, status, echoCmd, payload, ok: status === 0 };
    }

    // Coerce either a decoded response object or a raw frame into a decoded
    // object, so the field decoders accept whichever the caller has on hand.
    function asResponse(resp) {
        if (!resp) return null;
        if (resp.payload !== undefined && resp.status !== undefined) return resp;
        return decodeResponse(resp); // assume a raw frame
    }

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
        const capabilities = CAPABILITY_BITS.filter(([bit]) => capability & (1 << bit)).map(
            ([, name]) => name
        );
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
                features = FEATURE_BITS.filter(([bit]) => featureBits & (1 << bit)).map(
                    ([, name]) => name
                );
            }
        }
        return { version, capability, capabilities, mac, featureBits, features, featuresTruncated };
    }

    /**
     * panel-inventory-scan (0xD0): [02 D0 action]. action 0 = presence only
     * (panels still present keep their fingerprint), 1 = presence + restart the
     * fingerprint sweep. Needs ALL_OFF (else status 10) and no SD transfer.
     * Replies with 0xD1 page 0 (echo 0xD0). Gate on feature 'panel_inventory'.
     */
    function encodePanelInventoryScan(action) {
        requireInt(action, 'action');
        if (action !== 0 && action !== 1) {
            throw new RangeError('action must be 0 (presence) or 1 (presence + fingerprints)');
        }
        return Uint8Array.from([0x02, OPCODES.PANEL_INVENTORY_SCAN, action]);
    }

    /**
     * get-panel-inventory (0xD1): [01 D1] or [02 D1 first]. `first` = 0-based
     * index of the page's first panel (32 per page). Pure read, always allowed.
     */
    function encodeGetPanelInventory(first) {
        if (first === undefined || first === null) {
            return Uint8Array.from([0x01, OPCODES.GET_PANEL_INVENTORY]);
        }
        requireInt(first, 'first');
        if (first < 0 || first > 255) throw new RangeError('first must be 0..255');
        return Uint8Array.from([0x02, OPCODES.GET_PANEL_INVENTORY, first]);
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

    // set/get-spi-clock (0xC5/0xC6) reply carries the clock as uint16 LE MHz.
    function decodeSpiClock(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 2) return null;
        return r.payload[0] | (r.payload[1] << 8);
    }

    // get-frame-position (0x72) — Mode-3 current frame index + open pattern's frame count.
    function encodeGetFramePosition() {
        return frame(OPCODES.GET_FRAME_POSITION); // 01 72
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
        return frame(OPCODES.GET_HEALTH); // 01 CA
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
    const HEALTH_PAYLOAD_BYTES = 55;
    const HEALTH_PAYLOAD_BYTES_FULL = 66;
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
    const HEALTH_PAYLOAD_BYTES_V2 = 89; // fw fb11681: + ISR breadcrumb + RTWDOG pre-reset PC capture
    const HEALTH_PAYLOAD_BYTES_V3 = 97; // fw 86eeb4a: + raw WDOG3_CS at boot and live
    const HEALTH_PAYLOAD_BYTES_V4 = 106; // fw 54b57d0: + measured tick rate, live TOVAL, verify bits
    const HEALTH_PAYLOAD_BYTES_V5 = 114; // fw 4860fef: + WDOG3_CNT around each kick (offset diagnostics)
    const HEALTH_PAYLOAD_BYTES_V6 = 140; // fw 6be4544: + CPU load estimate (26 B)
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
        // Additive tail (firmware feat/controller-health, 66 B): a host-commanded
        // SYSTEM_RESET is itself a dispatched command, so `prevBreadcrumb` after a
        // 0x01 always reads "command 0x01" — the firmware therefore also keeps
        // the single SLOWEST op + duration of the previous boot (and of this one).
        //   prev_breadcrumb_arg u8 (opcode when prev op = command) · prev_slow_op u8 ·
        //   prev_slow_us u32 · slow_op u8 · slow_us u32
        if (m.length >= o + 11) {
            h.prevBreadcrumbArg = u8();
            h.prevSlowOp = u8();
            h.prevSlowUs = u32();
            h.slowOp = u8();
            h.slowUs = u32();
            h.prevSlowOpName = HEALTH_BREADCRUMB_OPS[h.prevSlowOp] || 'op_' + h.prevSlowOp;
            h.slowOpName = HEALTH_BREADCRUMB_OPS[h.slowOp] || 'op_' + h.slowOp;
        }
        // ver 2 tail (fw fb11681): which ISR the previous boot was inside when it
        // died, the stacked PC/LR captured by the watchdog's pre-reset IRQ, and the
        // watchdog state of this boot. Offsets 0–65 are unchanged.
        if (m.length >= HEALTH_PAYLOAD_BYTES_V2) {
            h.prevIsrLast = u8();
            h.prevIsrLastName = HEALTH_ISR_NAMES[h.prevIsrLast] || 'isr_' + h.prevIsrLast;
            h.prevIsrCount = u32();
            h.prevWdogPc = u32();
            h.prevWdogLr = u32();
            h.wdogFlags = u8();
            h.isrLast = u8();
            h.isrLastName = HEALTH_ISR_NAMES[h.isrLast] || 'isr_' + h.isrLast;
            h.isrCount = u32();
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
        }
        // ver 3 tail (fw 86eeb4a): the RTWDOG control register as read at boot (reset
        // default, expected 0x2520) and live — the hardware's own word on whether the
        // watchdog is enabled (CS bit 7 EN), independent of the firmware's flags.
        if (m.length >= HEALTH_PAYLOAD_BYTES_V3) {
            h.wdogCsBoot = u32();
            h.wdogCsNow = u32();
            h.wdogCsBootHex = '0x' + h.wdogCsBoot.toString(16);
            h.wdogCsNowHex = '0x' + h.wdogCsNow.toString(16);
            h.wdogHwEnabled = !!(h.wdogCsNow & 0x80);
            h.wdogHwInt = !!(h.wdogCsNow & 0x40);
            h.wdogHwUpdate = !!(h.wdogCsNow & 0x20);
            h.wdogHwRcs = !!(h.wdogCsNow & 0x400);
            h.wdogHwCmd32 = !!(h.wdogCsNow & 0x2000);
        }
        // ver 4 tail (fw 54b57d0): the RTWDOG clock is measured at boot (128 kHz/256
        // ≈ 500 Hz on this silicon, not the 125 Hz the datasheet's LPO implies) and
        // TOVAL derived from it; `wdogVerify` bits explain any config complaint.
        if (m.length >= HEALTH_PAYLOAD_BYTES_V4) {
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
        }
        // ver 5 tail (fw 4860fef): WDOG3_CNT read before/after each refresh (min/max since
        // boot) and live — settles whether the ~190-tick expiry offset is a comparator
        // constant, a non-zero refresh base, or refreshes being ignored.
        if (m.length >= HEALTH_PAYLOAD_BYTES_V5) {
            h.wdogCntBeforeMax = u16();
            h.wdogCntAfterMin = u16();
            h.wdogCntAfterMax = u16();
            h.wdogCntNow = u16();
        }
        // ver 6 tail (fw 6be4544, src/Health.h "CPU load ESTIMATE"): share of the last
        // completed ~1 s window spent above the loop's idle floor, in permille. Read at
        // FIXED offsets (older offsets never move). Present only when the reply says
        // ver >= 6 AND carries the bytes: older firmware gets no `load` at all, never zeros.
        if (ver >= 6 && m.length >= HEALTH_PAYLOAD_BYTES_V6) {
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
        }
        return h;
    }

    // get-crashreport (0xCC, fw fb11681) — raw top 128 B of OCRAM: PJRC's
    // arm_fault_info_struct {len, ipsr, cfsr, hfsr, mmfar, bfar, ret_addr, xpsr,
    // temp f32, time, crc} (44 B) written by the core's fault handler, then PJRC's
    // own breadcrumb words at +0x40. Never cleared by the read. Gate on the 0xCB
    // crash-report flag (bit 3, `decodeFirmwareVersion().crashReport`), NOT the
    // telemetry bit — older firmware glyphs on it.
    function encodeGetCrashReport() {
        return frame(OPCODES.GET_CRASHREPORT); // 01 CC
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
        return frame(OPCODES.GET_FIRMWARE_VERSION); // 01 CB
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
    // so re-read 0xCB after a set. GATE both commands on decodeFirmwareVersion()
    // .rowsSetting (ver >= 2): older firmware answers an unknown opcode with the
    // error display, so never probe.
    const ACTIVE_ROWS_PAYLOAD_BYTES = 4;
    const ACTIVE_ROWS_SOURCE_NAMES = ['default', 'stored', 'damaged']; // 0 nothing stored (all rows) · 1 EEPROM · 2 damaged record (all rows)
    function encodeGetActiveRows() {
        return frame(OPCODES.GET_ACTIVE_ROWS);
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
        return frame(OPCODES.SET_ACTIVE_ROWS, [rows]);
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
        if (panel === undefined || panel === null) return frame(OPCODES.GET_PANEL_REPLY_STATS); // 01 D4
        if (!Number.isInteger(panel) || panel < 1 || panel > 255)
            throw new Error('encodeGetPanelReplyStats: panel must be 1..255');
        return frame(OPCODES.GET_PANEL_REPLY_STATS, [panel]); // 02 D4 panel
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
        if (panel === undefined || panel === null) return frame(OPCODES.GET_PANEL_TAIL); // 01 D8
        if (!Number.isInteger(panel) || panel < 1 || panel > 255)
            throw new Error('encodeGetPanelTail: panel must be 1..255');
        return frame(OPCODES.GET_PANEL_TAIL, [panel]); // 02 D8 panel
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
        return frame(OPCODES.GET_PANEL_DIAG, [panel]); // 02 D6 panel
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
    // bit 5 (`sdFastPath`); older firmware flashes an error glyph on unknown opcodes.
    function encodeGetSdInfo() {
        return frame(OPCODES.GET_SD_INFO); // 01 CD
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
        return frame(OPCODES.SET_SD_DIAG, [f]); // 02 CE flags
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
        return frame(OPCODES.SET_TELEMETRY, [f].concat(u16le(r, 'rateHz'))); // 04 A8 flags lo hi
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
        return frame(
            OPCODES.GET_TELEMETRY_BLOCK,
            [a & 0xff, (a >>> 8) & 0xff, (a >>> 16) & 0xff, (a >>> 24) & 0xff].concat(
                u16le(m, 'maxBytes'),
                [u8(flags || 0, 'flags')]
            )
        ); // 08 A9 a0 a1 a2 a3 m_lo m_hi flags
    }

    // get-frames-sent (0x33) reply carries the master-sent count as uint32 LE.
    function decodeFramesSent(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 4) return null;
        const m = r.payload;
        return (m[0] | (m[1] << 8) | (m[2] << 16) | (m[3] << 24)) >>> 0;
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
    //     per-frame byte "stretch" — `stretch` stays as an alias for old callers)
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
            dutyCycle: p[11],
            stretch: p[11]
        };
    }

    // get-ip (0xC1) reply carries the dotted-quad address as ASCII bytes.
    function decodeIp(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length === 0) return null;
        let s = '';
        for (let i = 0; i < r.payload.length; i++) {
            const b = r.payload[i];
            if (b >= 0x20 && b < 0x7f) s += String.fromCharCode(b);
        }
        return s;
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
    function encodeGetAnalogInRaw() {
        return frame(OPCODES.GET_ANALOG_IN_RAW); // 01 A5
    }
    function encodeGetAnalogCal() {
        return frame(OPCODES.GET_ANALOG_CAL); // 01 A7
    }
    // Sample one point: point 'A' | 'B', mv = the voltage applied to the BNC (int16 mV).
    function encodeAnalogCalSample(ch, point, mv) {
        const pt = String(point).toUpperCase();
        if (pt !== 'A' && pt !== 'B') throw new RangeError("point must be 'A' or 'B'");
        const action = pt === 'A' ? ANALOG_CAL_ACTIONS.sampleA : ANALOG_CAL_ACTIONS.sampleB;
        return frame(OPCODES.SET_ANALOG_CAL, [calChannel(ch), action, ...i16le(mv, 'mv')]);
    }
    function encodeAnalogCalDeadband(ch, mv) {
        return frame(OPCODES.SET_ANALOG_CAL, [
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
        return frame(OPCODES.SET_ANALOG_CAL, body);
    }
    // Drop the points held in RAM (start every calibration with this).
    function encodeAnalogCalDiscard(ch) {
        return frame(OPCODES.SET_ANALOG_CAL, [calChannel(ch), ANALOG_CAL_ACTIONS.discard]);
    }
    // Erase the stored calibration of one channel.
    function encodeAnalogCalClear(ch) {
        return frame(OPCODES.SET_ANALOG_CAL, [calChannel(ch), ANALOG_CAL_ACTIONS.clear]);
    }
    // get-analog-in-raw (0xA5) reply → { raw1, raw2 } ADC counts, or null.
    function decodeAnalogInRaw(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 4) return null;
        const p = r.payload;
        return { raw1: p[0] | (p[1] << 8), raw2: p[2] | (p[3] << 8) };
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

    // ---- background analog-in sampler (fw feat/ai-sampler, feature bit 2) ----
    // 1 kHz per channel while any channel is active; block means at `logHz` go
    // into the telemetry ring as STATE kind 18 (js/arena-telemetry.js). NOT stored
    // on the controller: the host sends it after connecting. Refused during a
    // closed-loop trial. Two channels at 500 Hz fill the ring in under 5 s, so
    // logging needs a continuous drain.
    const AIN_LOG_RATES_HZ = [0, 10, 50, 100, 250, 500];
    const AIN_CONFIG_PAYLOAD_BYTES = 21;
    const AIN_CONFIG_VERSION = 1;
    // channels: a mask (bit0 Analog In 1, bit1 Analog In 2) or { ain1, ain2 }.
    function encodeSetAnalogInConfig(channels, logHz) {
        let mask = channels;
        if (channels && typeof channels === 'object') {
            mask = (channels.ain1 ? 1 : 0) | (channels.ain2 ? 2 : 0);
        }
        requireInt(mask, 'active mask');
        if (mask < 0 || mask > 3) throw new RangeError('active mask must be 0..3, got ' + mask);
        const hz = logHz === undefined ? 0 : logHz;
        if (AIN_LOG_RATES_HZ.indexOf(hz) < 0) {
            throw new RangeError('log rate must be one of ' + AIN_LOG_RATES_HZ.join('/') + ' Hz');
        }
        return frame(OPCODES.SET_ANALOG_IN_CONFIG, [mask, hz & 0xff, hz >> 8]);
    }
    function encodeGetAnalogInConfig() {
        return frame(OPCODES.GET_ANALOG_IN_CONFIG);
    }
    function decodeAnalogInConfig(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < AIN_CONFIG_PAYLOAD_BYTES) return null;
        const p = r.payload;
        if (p[0] !== AIN_CONFIG_VERSION) return null; // an unknown layout is never guessed at
        const u16 = (o) => p[o] | (p[o + 1] << 8);
        const u32 = (o) => (p[o] | (p[o + 1] << 8) | (p[o + 2] << 16) | (p[o + 3] << 24)) >>> 0;
        return {
            version: p[0],
            activeMask: p[1],
            ain1: !!(p[1] & 1),
            ain2: !!(p[1] & 2),
            sampleHz: u16(2),
            logHz: u16(4),
            flags: p[6],
            sampling: !!(p[6] & 0x01),
            recording: !!(p[6] & 0x02), // log samples are being recorded (telemetry events on)
            samples: u32(7),
            missed: u32(11), // conversions not finished at the next tick (expect 0)
            logLost: u32(15), // log samples the main loop did not collect in time
            isrMaxUs: u16(19)
        };
    }

    // set-firmware-file (0xE0) reply: uint32 LE CRC-32 of the stored image.
    function decodeSetFirmwareFileResponse(resp) {
        const r = asResponse(resp);
        if (!r || !r.ok || r.payload.length < 4) return null;
        const m = r.payload;
        return (m[0] | (m[1] << 8) | (m[2] << 16) | (m[3] << 24)) >>> 0;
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
        return frame(OPCODES.GET_I2C_SCAN); // 01 B0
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
        return frame(OPCODES.I2C_TRANSFER, [addr, w.length, ...w, n]);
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

    return {
        // Constants
        OPCODES,
        MODES,
        PANEL_DISPLAY_MODE_NAMES,
        CAPABILITY_BITS,
        FEATURE_BITS,
        I2C_STATUS_TEXT,
        I2C_READ_MAX,
        PANEL_STATUS_NAMES,
        PANEL_INVENTORY_FLAGS,
        STREAM_FRAME_BYTES,
        STREAM_BLOCK_BYTES,
        streamFrameBytes,

        // Encoders (request frames)
        encodeAllOn,
        encodeAllOff,
        encodeStop,
        encodeSystemReset,
        encodeTrialParams,
        encodeSetFramePosition,
        encodeStreamFrame,
        encodeSetRefreshRate,
        encodeGetRefreshRate,
        encodeSetPanelDisplayMode,
        encodeGetPanelDisplayMode,
        encodeSetSpiClock,
        encodeGetSpiClock,
        encodeGetFramesSent,
        encodeResetFramesSent,
        encodeGetIp,
        encodeGetControllerInfo,
        // Alias under the name the handoff lists for the get-info request.
        getControllerInfo: encodeGetControllerInfo,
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
        encodeGetPatternFile,
        encodeGetPatternBlock,
        decodePatternBlock,
        PATTERN_BLOCK_MAX,
        SD_ROOT_FILES,
        SD_FILE_NOT_FOUND_STATUS,
        SD_ARCHIVE_MAX_ENTRIES,
        crc32,
        buildSdArchiveZip,
        encodeSetPatternFile,
        encodeDeletePatternFile,
        encodePurgeMemory,
        PURGE_MEMORY_TIMEOUT_MS,
        encodeGetSdArchive,
        encodeSetFirmwareFile,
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
        encodeSetDio34PwmTimeout,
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
        encodeGetAnalogInRaw,
        ANALOG_CAL_METHODS,
        encodeGetAnalogCal,
        encodeAnalogCalSample,
        encodeAnalogCalDeadband,
        encodeAnalogCalCommit,
        encodeAnalogCalDiscard,
        encodeAnalogCalClear,
        encodeSetAnalogInConfig,
        encodeGetAnalogInConfig,
        encodeGetI2cScan,
        encodeI2cTransfer,

        // Decoders
        decodeResponse,
        decodeControllerInfo,
        decodeHealth,
        decodeFramePosition,
        decodeFirmwareVersion,
        FIRMWARE_VERSION_PAYLOAD_BYTES,
        encodeGetActiveRows,
        encodeSetActiveRows,
        decodeActiveRows,
        ACTIVE_ROWS_PAYLOAD_BYTES,
        isDisplayCommand,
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
        HEALTH_PAYLOAD_BYTES,
        HEALTH_PAYLOAD_BYTES_FULL,
        HEALTH_PAYLOAD_BYTES_V2,
        HEALTH_PAYLOAD_BYTES_V3,
        HEALTH_PAYLOAD_BYTES_V4,
        HEALTH_PAYLOAD_BYTES_V5,
        HEALTH_PAYLOAD_BYTES_V6,
        HEALTH_LOAD_SECTIONS,
        HEALTH_BREADCRUMB_OPS,
        HEALTH_ISR_NAMES,
        encodeGetCrashReport,
        decodeCrashReport,
        CRASHREPORT_PAYLOAD_BYTES,
        decodeSpiClock,
        decodeRefreshRate,
        decodePanelDisplayMode,
        decodeFramesSent,
        decodeIp,
        decodeFileCount,
        decodePatternFilename,
        decodePatternInfo,
        decodeSetPatternFilenameResponse,
        decodeAoVoltage,
        decodeDigitalOut,
        decodeDioRole,
        decodeDio34,
        decodeAnalogIn,
        decodeAnalogInRaw,
        decodeAnalogCalSample,
        decodeAnalogCal,
        decodeAnalogInConfig,
        ANALOG_CAL_VERSION,
        ANALOG_CAL_PAYLOAD_BYTES,
        ANALOG_CAL_SAMPLE_BYTES,
        ANALOG_CAL_ACTIONS,
        AIN_LOG_RATES_HZ,
        AIN_CONFIG_PAYLOAD_BYTES,
        AIN_CONFIG_VERSION,
        decodeSetFirmwareFileResponse,
        decodeFirmwareInfo,
        decodeProgramPanelResponse,
        decodeI2cScan,
        decodeI2cTransfer,
        decodePanelInventory
    };
})();

// Export for Node.js (CommonJS) — used by tests/test-arena-wire-g6.js.
if (typeof module !== 'undefined' && module.exports) {
    module.exports = ArenaWireG6;
}

// Export for browser (global) — used by <script src=> callers (the G6 web
// console, LAB-93) which read window.ArenaWireG6.
if (typeof window !== 'undefined') {
    window.ArenaWireG6 = ArenaWireG6;
}
