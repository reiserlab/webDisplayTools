"""wire.py: the controller commands the bring-up uses, as Python.

This is NOT a second description of the wire. The authority is the pair of JavaScript modules
the web pages use (js/arena-wire-g6.js and js/g6-studio-wire.js) and the firmware contract
(controller-modes-range-contract-2026-12-21.md). Every function here is a port of the function
of the same name there (camelCase there, snake_case here), and tests/test-rig-bringup.py runs
both on the same bytes and fails when a field differs. Change the JavaScript first.

All multi-byte values are little-endian. A request is [len, opcode, args...]. A reply is
[len, status, echo, payload...]. A decoder takes a reply (bytes) and returns a dict, or None
for a reply that is refused, short, or of a version it does not know.

Standard library only. No I/O.
"""

from __future__ import annotations

import re
import struct

# ── opcodes (firmware src/commands.h) ────────────────────────────────────────────────────

GET_OPERATING_MODE = 0x1E
GET_FILE_COUNT = 0x80
GET_PATTERN_FILENAME = 0x82
GET_PATTERN_INFO = 0x88
GET_PATTERN_BLOCK = 0x8C
GET_METRONOME = 0x95
GET_POWER_INPUT = 0x9B
GET_I2C_SCAN = 0xB0
GET_CONTROLLER_INFO = 0xC2
GET_HEALTH = 0xCA
GET_FIRMWARE_VERSION = 0xCB
GET_ACTIVE_ROWS = 0xD2
PANEL_INVENTORY_SCAN = 0xD0
GET_PANEL_INVENTORY = 0xD1
GET_PANEL_REPLY_STATS = 0xD4
GET_PANEL_TAIL = 0xD8
GET_PANEL_IDENTITY = 0xDE

# Bits of the 0xC2 feature list. A bit is never reused. The list is the one of the firmware
# contract (section 1; `feature_bit_*` in the firmware's constants.h). The web pages name only
# the bits they use, so this table is longer than theirs: the test compares the bits both name
# and lists the ones only this table has.
FEATURE = {
    "panel_inventory": 0,
    "qwiic": 1,
    "ai_sampler": 2,
    "panel_reply_check": 3,
    "mode4_input": 4,
    "psram_range": 5,
    "panel_diag": 6,
    "ai_cal_short_span": 7,
    "panel_tail": 8,
    "dio34_pwm": 9,
    "panel_windows": 10,
    "panel_identity": 11,
    "boot_scan_flag": 12,
    "pattern_block_read": 13,
    "range": 14,
    "modes": 15,
    "power_input": 16,
    "larger_pattern": 17,
    "led_scan": 18,
    "panel_raw": 19,
}
FEATURE_TEXT = {
    0: "panel inventory",
    1: "Qwiic jack",
    2: "Analog In sampler",
    3: "panel reply check",
    4: "closed loop from Analog In",
    5: "frames from PSRAM",
    6: "panel diagnostics",
    7: "Analog In calibration from Analog Out",
    8: "panel temperatures",
    9: "PWM on Digital IO 3 and 4",
    10: "panel window tables",
    11: "panel identity",
    12: "start-up scan flag",
    13: "pattern block read",
    14: "brightness range",
    15: "operating modes and metronome",
    16: "power input",
    17: "plays a pattern with more rows than it drives",
    18: "single-LED current scan",
    19: "raw panel message",
}
CAP_HEALTH = 0x80  # capability bit 7 of 0xC2: never send 0xCA without it

# The table of the contract, section 5. The mode VALUES belong to version 2 of the 0x1E record.
OPERATING_MODE_VERSION = 2
MODE_CUSTOM = 0xFF
PANEL_DISPLAY_NAMES = ["one-shot", "persistent", "triggered", "gated"]
MODES = [
    {"value": 0, "key": "standard", "label": "Standard", "panel_display": 0, "refresh_hz": 400, "dark_on_error": False},
    {"value": 1, "key": "2p_imaging", "label": "2P imaging", "panel_display": 2, "refresh_hz": 400, "dark_on_error": True},
]
BOARDS = {1: "10-10 v1.1.7", 2: "10-10 v2", 3: "10-14", 4: "12-18", 5: "G6_2x10 (10-10 board)"}
# Boards this bring-up supports (plan decision 44), by the key a user types.
SUPPORTED_BOARDS = {"10-10-v2": 2, "10-14": 3}

PANEL_STATUS_NAMES = ["unknown", "absent", "present", "fw_match", "fw_differs", "fw_no_reference", "fw_failed"]
PANEL_PRESENT = (2, 3, 4, 5, 6)  # statuses of a panel that answered the scan (js/studio-panel-inventory.js)
PANEL_FINGERPRINTED = (3, 4, 5)  # only these carry a firmware fingerprint
INVENTORY_FLAGS = {
    "presence_valid": 0x01,
    "fp_valid": 0x02,
    "fp_in_progress": 0x04,
    "ref_present": 0x08,
    "fp_prefix": 0x10,
    "boot_scan_pending": 0x20,
}


def panel_fingerprints(inv: dict | None) -> dict[int, int]:
    """panel -> firmware fingerprint, only where the inventory really holds one: the
    fingerprints are marked valid, they cover some flash, and the panel's status is one of
    the fingerprinted ones. A failed fingerprint reads 0 and is not a value."""
    if not inv or not inv["flags"] & INVENTORY_FLAGS["fp_valid"] or not inv["fp_len"]:
        return {}
    return {e["panel"]: e["crc32"] for e in inv["entries"] if e["status"] in PANEL_FINGERPRINTED}


def fingerprints_whole_image(inv: dict | None) -> bool:
    """True when the fingerprints cover the whole panel image. Without a reference image on
    the SD card the controller fingerprints only the first 64 KiB (flag fp_prefix): two
    different images can then give the same fingerprint."""
    return bool(inv) and not inv["flags"] & INVENTORY_FLAGS["fp_prefix"]


def reference_present(inv: dict | None) -> bool:
    """True when the controller holds a reference panel image to compare against."""
    return bool(inv) and bool(inv["flags"] & INVENTORY_FLAGS["ref_present"])


def is_commit(text) -> bool:
    """True for a Git commit id as the firmware reports it (7 to 40 hex digits). A build
    made without Git reports the word `unknown`: that names no commit."""
    return isinstance(text, str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", text) is not None


def is_mac(text) -> bool:
    """True for a network address that can stand for one controller: six bytes, not all 00 or FF."""
    if not isinstance(text, str) or re.fullmatch(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}", text) is None:
        return False
    return text.replace(":", "").upper() not in ("000000000000", "FFFFFFFFFFFF")


PANEL_TAIL_FLAGS = [
    (0x01, "restarted"),
    (0x02, "error_showing"),
    (0x04, "error_event"),
    (0x08, "queue_drop"),
    (0x10, "scan_fault"),
    (0x20, "psram_missing"),
]
PD_STATE_NAMES = [
    "USB-C default power",
    "waiting for the source",
    "requested",
    "accepted",
    "contract",
    "no answer from the source",
    "rejected by the source",
    "bus error",
]

# ── helpers ──────────────────────────────────────────────────────────────────────────────


def frame(opcode: int, args: bytes | list[int] = b"") -> bytes:
    """[len, opcode, args...]"""
    body = bytes(args)
    if len(body) > 253:
        raise ValueError("a request holds at most 253 argument bytes")
    return bytes([1 + len(body), opcode]) + body


def decode_response(buf: bytes | None) -> dict | None:
    """A reply frame -> {length, status, echo_cmd, payload, ok}, or None when it is not whole."""
    if not buf:
        return None
    length = buf[0]
    if length < 2 or len(buf) < 1 + length:
        return None
    return {
        "length": length,
        "status": buf[1],
        "echo_cmd": buf[2],
        "payload": bytes(buf[3 : 1 + length]),
        "ok": buf[1] == 0,
    }


def _as_response(resp) -> dict | None:
    if resp is None:
        return None
    if isinstance(resp, dict):
        return resp
    return decode_response(bytes(resp))


def _ok_payload(resp, min_bytes: int) -> bytes | None:
    r = _as_response(resp)
    if not r or not r["ok"] or len(r["payload"]) < min_bytes:
        return None
    return r["payload"]


def _u16(p: bytes, at: int) -> int:
    return p[at] | (p[at + 1] << 8)


def _u32(p: bytes, at: int) -> int:
    return struct.unpack_from("<I", p, at)[0]


def _ascii(p: bytes) -> str:
    return "".join(chr(c) for c in p if 0x20 <= c < 0x7F).strip()


def refusal_text(resp) -> str:
    """The reason the controller gives with a refused reply, or ''."""
    r = _as_response(resp)
    if not r or r["ok"]:
        return ""
    return "".join(chr(c) for c in r["payload"] if 0x20 <= c < 0x7F)


def has_feature(info: dict | None, bit: int) -> bool:
    if not info or not isinstance(info.get("feature_bits"), int):
        return False
    if not 0 <= bit <= 31:
        return False
    return (info["feature_bits"] >> bit) & 1 == 1


# ── 0xC2 controller info, 0xCB firmware version ─────────────────────────────────────────


def encode_get_controller_info() -> bytes:
    return frame(GET_CONTROLLER_INFO)


def decode_controller_info(resp) -> dict | None:
    r = _as_response(resp)
    if not r or not r["ok"] or len(r["payload"]) < 2:
        return None
    p = r["payload"]
    if 2 < len(p) < 8:
        return None  # a reply that was cut, not old firmware
    mac = ":".join(f"{b:02X}" for b in p[2:8]) if len(p) >= 8 else None
    feature_bits = None
    truncated = False
    if len(p) >= 9:
        n = p[8]
        truncated = n > 0 and len(p) < 9 + n
        if n > 0 and len(p) >= 9 + n:
            feature_bits = 0
            for i in range(min(n, 4)):
                feature_bits |= p[9 + i] << (8 * i)
    return {
        "version": p[0],
        "capability": p[1],
        "mac": mac,
        "feature_bits": feature_bits,
        "features_truncated": truncated,
    }


def encode_get_firmware_version() -> bytes:
    return frame(GET_FIRMWARE_VERSION)


def decode_firmware_version(resp) -> dict | None:
    p = _ok_payload(resp, 46)
    if p is None:
        return None
    flags = p[3]
    return {
        "ver": p[0],
        "rows": p[1],
        "cols": p[2],
        "flags": flags,
        "dirty": bool(flags & 0x01),
        "debug": bool(flags & 0x02),
        "telemetry": bool(flags & 0x04),
        "crash_report": bool(flags & 0x08),  # the only gate of 0xCC
        "sd_fast_path": bool(flags & 0x20),  # the only gate of 0xCD
        "dio34": bool(flags & 0x80),
        "rows_setting": p[0] >= 2,
        "sha": _ascii(p[4:12]),
        "date": _ascii(p[12:22]),
        "branch": _ascii(p[22:46]),
    }


# ── 0xD2 active panel rows (firmware that reports the setting: 0xCB version 2) ──────────

ACTIVE_ROWS_SOURCE_NAMES = ["default", "stored", "damaged"]  # 0 nothing stored (all rows), 1 stored, 2 damaged record (all rows)


def encode_get_active_rows() -> bytes:
    return frame(GET_ACTIVE_ROWS)


def decode_active_rows(resp) -> dict | None:
    """[active rows, rows of this build, cols, source]. None for a refusal, a short payload or
    values a controller cannot report."""
    p = _ok_payload(resp, 4)
    if p is None or not (1 <= p[0] <= p[1] and p[2] > 0):
        return None
    return {
        "rows": p[0],
        "build_rows": p[1],
        "cols": p[2],
        "source": p[3],
        "source_name": ACTIVE_ROWS_SOURCE_NAMES[p[3]] if p[3] < len(ACTIVE_ROWS_SOURCE_NAMES) else f"source{p[3]}",
        "stored": p[3] == 1,
    }


# ── 0x1E operating mode (feature bit 15) ────────────────────────────────────────────────


def mode_by_value(value: int) -> dict | None:
    for m in MODES:
        if m["value"] == value:
            return m
    return None


def mode_label(value: int) -> str:
    if value == MODE_CUSTOM:
        return "custom"
    m = mode_by_value(value)
    return m["label"] if m else f"unknown ({value})"


def board_name(board_id: int) -> str | None:
    if not isinstance(board_id, int) or board_id <= 0:
        return None
    return BOARDS.get(board_id, f"board {board_id}")


def encode_get_operating_mode() -> bytes:
    return frame(GET_OPERATING_MODE)


def decode_operating_mode(resp) -> dict | None:
    p = _ok_payload(resp, 16)
    if p is None or p[0] not in (1, OPERATING_MODE_VERSION):
        return None
    known = p[0] == OPERATING_MODE_VERSION

    def name(v: int) -> str:
        return mode_label(v) if known or v == MODE_CUSTOM else f"mode {v} of record version {p[0]}"

    return {
        "version": p[0],
        "version_known": known,
        "mode": p[1],
        "custom": p[1] == MODE_CUSTOM,
        "label": name(p[1]),
        "selected": p[2],
        "selected_label": name(p[2]),
        "panel_display": p[3],
        "panel_display_name": PANEL_DISPLAY_NAMES[p[3]] if p[3] < len(PANEL_DISPLAY_NAMES) else "unknown",
        "refresh_hz": _u16(p, 4),
        "tick_source": p[6],
        "running": bool(p[7] & 0x01),
        "dark_on_error": bool(p[7] & 0x02),
        "metronome_hz": _u16(p, 8),
        "ticks_per_frame": _u16(p, 10),
        "pairs_per_frame": p[12],
        "all_on_range": p[13],
        "range_max": p[14],
        "board_id": p[15],
        "board_name": board_name(p[15]),
    }


def mode_problem(rec: dict | None) -> str:
    """'' when the mode record is what the table says, else the reason (port of modeProblem)."""
    if not rec:
        return "the controller did not report its mode"
    if not rec["version_known"]:
        return f"the mode record of this firmware is version {rec['version']}; this script knows version {OPERATING_MODE_VERSION}"
    if rec["custom"]:
        return ""
    m = mode_by_value(rec["mode"])
    if not m:
        return f"the controller reports mode {rec['mode']}, which this script does not know"
    diff = []
    if rec["panel_display"] != m["panel_display"]:
        diff.append(f"panel display mode {rec['panel_display_name']} (expected {PANEL_DISPLAY_NAMES[m['panel_display']]})")
    if rec["refresh_hz"] != m["refresh_hz"]:
        diff.append(f"{rec['refresh_hz']} frames per second (expected {m['refresh_hz']})")
    if rec["dark_on_error"] != m["dark_on_error"]:
        diff.append(f"dark on error {'on' if rec['dark_on_error'] else 'off'} (expected {'on' if m['dark_on_error'] else 'off'})")
    if not diff:
        return ""
    return f"the controller's {m['label']} is not this script's {m['label']}: " + ", ".join(diff)


# ── 0x95 metronome counters (feature bit 15) ────────────────────────────────────────────


def encode_get_metronome() -> bytes:
    return frame(GET_METRONOME)


def decode_metronome(resp) -> dict | None:
    p = _ok_payload(resp, 52)
    if p is None or p[0] != 1:
        return None
    return {
        "version": p[0],
        "sending": bool(p[1] & 0x01),
        "supply_sampled": bool(p[1] & 0x02),
        "analog_paused": bool(p[1] & 0x04),
        "metronome_hz": _u16(p, 2),
        "ticks_per_frame": _u16(p, 4),
        "pairs_per_frame": p[6],
        "lost_ticks": p[7],
        "ticks": _u32(p, 8),
        "frames": _u32(p, 12),
        "late_slots": _u32(p, 16),
        "skipped_slots": _u32(p, 20),
        "skipped_frames": _u32(p, 24),
        "conversions": _u32(p, 28),
        "conversions_skipped": _u32(p, 32),
        "conversions_missed": _u32(p, 36),
        "samples": _u32(p, 40),
        "samples_held": _u32(p, 44),
        "tick_isr_max_us": _u16(p, 48),
        "frame_send_us": _u16(p, 50),
    }


# ── 0x9B power input (feature bit 16) ───────────────────────────────────────────────────


def encode_get_power_input() -> bytes:
    return frame(GET_POWER_INPUT)


def decode_power_input(resp) -> dict | None:
    p = _ok_payload(resp, 24)
    if p is None or p[0] != 1:
        return None
    flags = p[1]
    pdo_count = min(p[15], (len(p) - 24) // 4)
    return {
        "version": p[0],
        "flags": flags,
        "chip": bool(flags & 0x01),
        "power_good": bool(flags & 0x02),
        "current_fresh": bool(flags & 0x04),
        "vbus_ok": bool(flags & 0x08),
        "contract": bool(flags & 0x10),
        "pd_on": bool(flags & 0x20),
        "pd_state": p[2],
        "pd_state_name": PD_STATE_NAMES[p[2]] if p[2] < len(PD_STATE_NAMES) else "unknown",
        "supply_ma": _u16(p, 8),
        "contract_mv": _u16(p, 10),
        "contract_ma": _u16(p, 12),
        "hard_resets": p[19],
        "power_good_drops": p[22],
        "sources": [_u32(p, 24 + 4 * i) for i in range(pdo_count)],
    }


# ── 0xCA health: only what the bring-up reads ───────────────────────────────────────────


def encode_get_health() -> bytes:
    return frame(GET_HEALTH)


def decode_health(resp) -> dict | None:
    """flags, uptime and (record version 6) the load estimate. Port of a part of decodeHealth."""
    p = _ok_payload(resp, 55)
    if p is None:
        return None
    flags = p[1]
    h = {
        "ver": p[0],
        "flags": flags,
        "sd_mounted": bool(flags & 0x01),
        "pattern_open": bool(flags & 0x02),
        "display_active": bool(flags & 0x04),
        "uptime_ms": _u32(p, 2),
        "breadcrumb_valid": bool(flags & 0x08),
        "reset_cause": _u32(p, 46),
        "prev_breadcrumb": p[50],
    }
    if p[0] >= 6 and len(p) >= 140:
        h["load"] = {
            "busy_permille": _u16(p, 114),
            "busy_permille_max": _u16(p, 116),
            "isr_permille": _u16(p, 118),
            "window_ms": _u16(p, 134),
            "windows": _u16(p, 136),
            "windows_dropped": _u16(p, 138),
        }
    return h


# ── 0xD0 / 0xD1 panel inventory (feature bit 0) ─────────────────────────────────────────


def encode_get_panel_inventory(first: int | None = None) -> bytes:
    """`first` = 0-based index of the page's first panel (32 panels per page)."""
    if first is None:
        return frame(GET_PANEL_INVENTORY)
    if not 0 <= first <= 255:
        raise ValueError("first must be 0..255")
    return frame(GET_PANEL_INVENTORY, [first])


def encode_start_identity_sweep() -> bytes:
    """[02 D0 02]: rescan presence, then read every panel's three pages. Display stopped."""
    return frame(PANEL_INVENTORY_SCAN, [0x02])


def decode_panel_inventory(resp) -> dict | None:
    r = _as_response(resp)
    if not r or not r["ok"]:
        return None
    p = r["payload"]
    if len(p) < 18 or p[0] != 1:
        return None
    n = p[4]
    if len(p) != 18 + 5 * n:
        return None
    flags = p[2]
    first = p[3]
    entries = []
    for k in range(n):
        o = 18 + 5 * k
        status = p[o]
        entries.append(
            {
                "panel": first + k + 1,
                "status": status,
                "status_name": PANEL_STATUS_NAMES[status] if status < len(PANEL_STATUS_NAMES) else f"status_{status}",
                "crc32": _u32(p, o + 1),
            }
        )
    return {
        "version": p[0],
        "panel_count": p[1],
        "flags": flags,
        "flag_names": [k for k, bit in INVENTORY_FLAGS.items() if flags & bit],
        "first": first,
        "n": n,
        "ref_crc32": _u32(p, 5),
        "fp_len": _u32(p, 9),
        "age_ms": _u32(p, 13),
        "scan_id": p[17],
        "entries": entries,
    }


# ── 0xDE panel identity (feature bit 11) ────────────────────────────────────────────────


def encode_get_panel_identity(panel: int | None = None) -> bytes:
    """[01 DE] summary, [02 DE panel] one panel (1-based). No panel traffic."""
    if panel is None:
        return frame(GET_PANEL_IDENTITY)
    if not 1 <= panel <= 255:
        raise ValueError("panel must be 1..255")
    return frame(GET_PANEL_IDENTITY, [panel])


def decode_identity_summary(resp) -> dict | None:
    p = _ok_payload(resp, 10)
    if p is None or p[0] != 1:
        return None
    return {
        "version": p[0],
        "completed": bool(p[1] & 0x01),
        "running": bool(p[1] & 0x02),
        "panel_count": p[2],
        "panels_read": p[3],
        "sweep_id": p[4],
        "panel_in_progress": p[5],
        "age_ms": _u32(p, 6),
    }


def _windows_at(p: bytes, at: int) -> list[int]:
    return [_u16(p, at), _u16(p, at + 2), _u16(p, at + 4), _u16(p, at + 6)]


def decode_page_scan(page: bytes) -> dict | None:
    """Page 0 of panel command 0x06 (format 1): scan mode and the standard table."""
    if not page or len(page) < 20 or page[0] != 1:
        return None
    flags = page[1]
    has_stored = bool(flags & 0x02) and page[11] != 0xFF
    return {
        "flags": flags,
        "applied": bool(flags & 0x01),
        "active_equals_stored": bool(flags & 0x04),
        "active_is_build_default": bool(flags & 0x08),
        "store_failed": bool(flags & 0x10),
        "active_mode": page[2],
        "active_windows": _windows_at(page, 3),
        "stored_mode": page[11] if has_stored else None,
        "stored_windows": _windows_at(page, 12) if has_stored else None,
    }


def decode_page_trig(page: bytes) -> dict | None:
    """Page 1 (format 2): the Triggered table and the trigger edge (bit 0 = rising)."""
    if not page or len(page) < 20 or page[0] != 2:
        return None
    flags = page[1]
    has_stored = bool(flags & 0x02) and page[11] != 0xFF
    return {
        "flags": flags,
        "applied": bool(flags & 0x01),
        "table_set": not (flags & 0x08),
        "active_equals_stored": bool(flags & 0x04),
        "store_failed": bool(flags & 0x10),
        "rising_edge": bool(page[2] & 0x01),
        "windows": _windows_at(page, 3),
        "stored_rising_edge": bool(page[11] & 0x01) if has_stored else None,
        "stored_windows": _windows_at(page, 12) if has_stored else None,
    }


def decode_page_id(page: bytes) -> dict | None:
    """Page 2 (format 3): chip id, panel label, configuration checksum."""
    if not page or len(page) < 20 or page[0] != 3:
        return None
    flags = page[1]
    has_label = bool(flags & 0x02)
    days = _u16(page, 16)
    date_iso = None
    if has_label and days > 0:
        import datetime as _dt

        date_iso = (_dt.date(2000, 1, 1) + _dt.timedelta(days=days)).isoformat()
    return {
        "flags": flags,
        "chip_id": page[2:10].hex().upper(),
        "has_label": has_label,
        "type": _u16(page, 10) if has_label else None,
        "serial": _u32(page, 12) if has_label else None,
        "date_iso": date_iso,
        "checksum": _u16(page, 18),
        "checksum_hex": f"{_u16(page, 18):04X}",
    }


def decode_panel_identity(resp) -> dict | None:
    """[02 DE panel]: [state, sweep id, page 0, page 1, page 2 (20 bytes each)]."""
    p = _ok_payload(resp, 62)
    if p is None:
        return None
    state = p[0]
    return {
        "state": state,
        "asked": bool(state & 0x08),
        "wrong_format": bool(state & 0x10),
        "panel_status": bool(state & 0x20),
        "stale": bool(state & 0x40),
        "sweep_id": p[1],
        "scan": decode_page_scan(p[2:22]) if state & 0x01 else None,
        "trig": decode_page_trig(p[22:42]) if state & 0x02 else None,
        "id": decode_page_id(p[42:62]) if state & 0x04 else None,
    }


# ── 0xD4 panel reply check (feature bit 3), 0xD8 panel temperatures (feature bit 8) ──────


def encode_get_panel_reply_stats() -> bytes:
    return frame(GET_PANEL_REPLY_STATS)


def decode_panel_reply_summary(resp) -> dict | None:
    r = _as_response(resp)
    if not r or not r["ok"] or len(r["payload"]) < 69:
        return None
    p = r["payload"]
    if p[0] != 1 or len(p) != 69 + 2 * p[3]:
        return None
    return {
        "ver": p[0],
        "check_on": bool(p[1] & 1),
        "panels": p[2],
        "panels_max": p[3],
        "checked": _u32(p, 4),
        "match": _u32(p, 8),
        "empty": _u32(p, 12),
        "none": _u32(p, 16),
        "mismatch": _u32(p, 20),
        "psram_empty": _u32(p, 24),  # the same three kinds of bad reply, while a stored pattern plays
        "psram_none": _u32(p, 28),
        "psram_mismatch": _u32(p, 32),
        "absent": _u32(p, 36),
        "unchecked": _u32(p, 40),
        "last_bad_panel": None if p[56] == 0xFF else p[56] + 1,
        "last_bad_class": None if p[57] == 0xFF else p[57],
        "bad_per_panel": [_u16(p, 69 + 2 * i) for i in range(p[3])],
    }


def encode_get_panel_tail() -> bytes:
    return frame(GET_PANEL_TAIL)


def decode_panel_tail_table(resp) -> dict | None:
    r = _as_response(resp)
    if not r or not r["ok"] or len(r["payload"]) < 4:
        return None
    p = r["payload"]
    if p[0] != 1 or (len(p) - 4) % 4:
        return None
    panels_max = (len(p) - 4) // 4
    if p[3] > panels_max:
        return None
    rows = []
    for i in range(panels_max):
        temp = _u16(p, 4 + 4 * i)
        status = p[6 + 4 * i]
        age = p[7 + 4 * i]
        if (temp == 0xFFFF) != (age == 0xFF):
            return None
        rows.append(
            {
                "panel": i + 1,
                "temp_c": None if temp == 0xFFFF else temp / 10,
                "flags": None if status == 0xFF else status,
                "flag_names": [] if status == 0xFF else [n for bit, n in PANEL_TAIL_FLAGS if status & bit],
                "temp_age_s": None if age == 0xFF else age / 10,
            }
        )
    return {
        "ver": p[0],
        "check_on": bool(p[1] & 1),
        "logging": bool(p[1] & 2),
        "temp_period": p[2],
        "panels": p[3],
        "panels_max": panels_max,
        "rows": rows,
    }



# ── SD card: pattern list and block read (0x80, 0x82, 0x88, 0x8C) ───────────────────────

RANGE_MAX = 6  # the largest brightness range (js/g6-studio-wire.js RANGE_MAX)
PATTERN_BLOCK_HEADER = 12
PATTERN_BLOCK_MAX = 184  # the largest block of one reply
PATTERN_INFO_OLD_FILE = 0x01  # 0x88 flags: the stored byte is above 6, a duty and not a range


def encode_get_file_count() -> bytes:
    return frame(GET_FILE_COUNT)


def decode_file_count(resp) -> int | None:
    p = _ok_payload(resp, 2)
    return None if p is None else _u16(p, 0)


def _index_args(index: int) -> bytes:
    if not 1 <= index <= 0xFFFF:
        raise ValueError(f"a pattern index is 1 to 65535, got {index}")
    return struct.pack("<H", index)


def encode_get_pattern_filename(index: int) -> bytes:
    return frame(GET_PATTERN_FILENAME, _index_args(index))


def decode_pattern_filename(resp) -> str | None:
    p = _ok_payload(resp, 1)
    if p is None or len(p) < 1 + p[0]:
        return None
    return "".join(chr(c) for c in p[1 : 1 + p[0]])


def encode_get_pattern_info(index: int) -> bytes:
    return frame(GET_PATTERN_INFO, _index_args(index))


def decode_pattern_info(resp) -> dict | None:
    """12 bytes as the web pages read them, plus the flags byte of firmware with the range
    byte (feature bit 14). `old_file`: the stored byte is a duty of an old file and not a range
    (the flag when the firmware sends it, else a stored byte above the largest range, as
    decodePatternInfoFlags of the page)."""
    p = _ok_payload(resp, 12)
    if p is None:
        return None
    flags = p[12] if len(p) >= 13 else None
    return {
        "frame_count": _u16(p, 0),
        "gs_val": p[2],
        "rows": p[3],
        "cols": p[4],
        "arena_id": p[5],
        "observer_id": p[6],
        "file_size": _u32(p, 7),
        "stored_byte": p[11],
        "flags": flags,
        "old_file": p[11] > RANGE_MAX if flags is None else bool(flags & PATTERN_INFO_OLD_FILE),
    }


def encode_get_pattern_block(index: int, offset: int, length: int = PATTERN_BLOCK_MAX) -> bytes:
    if not 0 <= offset <= 0xFFFFFFFF:
        raise ValueError(f"offset out of range: {offset}")
    if not 0 <= length <= PATTERN_BLOCK_MAX:
        raise ValueError(f"a block holds 0 to {PATTERN_BLOCK_MAX} bytes, got {length}")
    return frame(GET_PATTERN_BLOCK, _index_args(index) + struct.pack("<IB", offset, length))


def decode_pattern_block(resp) -> dict | None:
    """{file_size, offset, generation, index, data}. None for a refusal or a short payload."""
    p = _ok_payload(resp, PATTERN_BLOCK_HEADER)
    if p is None:
        return None
    return {
        "file_size": _u32(p, 0),
        "offset": _u32(p, 4),
        "generation": _u16(p, 8),
        "index": _u16(p, 10),
        "data": bytes(p[PATTERN_BLOCK_HEADER:]),
    }


# ── Qwiic jack: bus scan (0xB0, feature bit 1) ──────────────────────────────────────────

# 7-bit addresses of the parts the lab uses on the jack (firmware tests/qwiic_sensors.py and
# tests/qwiic_peripherals.py). An address names a likely part, not a proof of it.
QWIIC_PARTS = {
    0x10: "VEML7700 light sensor",
    0x29: "TSL2591 light sensor",
    0x39: "AS7343 spectral light sensor",
    0x40: "PCA9685 servo driver",
    0x44: "SHT4x temperature and humidity sensor",
    0x6A: "LSM6DSOX motion sensor",
    0x70: "PCA9548 multiplexer (or the all-call address of a PCA9685)",
}


def encode_get_i2c_scan() -> bytes:
    return frame(GET_I2C_SCAN)


def decode_i2c_scan(resp) -> list[int] | None:
    """The 7-bit addresses that answered. None for a refusal or a count that does not fit."""
    p = _ok_payload(resp, 1)
    if p is None or len(p) != 1 + p[0]:
        return None
    return list(p[1:])


# ── display: what the bring-up shows itself (only when the tester allows it) ─────────────
#
# All-on always names its range ([02 FF range]). A streamed frame has its own framing:
# [0x32, length low, length high, "FR", frame number (2 bytes), one block per driven position].
# The reply is an ordinary frame with 0x32 as its echo. 0xD5 has no encoder in the JavaScript
# modules: [02 D5 flags], bit 0 = check the panel replies, bit 1 = clear the counters; the
# reply is the summary of 0xD4 (firmware src/commands.h).

ALL_OFF = 0x00
TRIAL_PARAMS = 0x08
STOP = 0x30
STREAM_FRAME = 0x32
GET_FRAME_POSITION = 0x72
GET_ANALOG_SAMPLES = 0x97
SET_PANEL_REPLY_CHECK = 0xD5
ALL_ON = 0xFF
MODE_OPEN_LOOP = 2  # a trial that plays its pattern at a frame rate
SAMPLES_LATEST = 0xFFFFFFFF
SAMPLES_MAX = 26  # samples in one reply
SAMPLE_BYTES = 7
STREAM_BLOCK_BYTES = {2: 53, 16: 203}  # bytes of one panel block, by the number of levels


def encode_stop() -> bytes:
    return frame(STOP)


def encode_all_off() -> bytes:
    return frame(ALL_OFF)


def encode_all_on(brightness_range: int) -> bytes:
    if not 0 <= brightness_range <= RANGE_MAX:
        raise ValueError(f"range must be 0 to {RANGE_MAX}")
    return frame(ALL_ON, [brightness_range])


def encode_stream_frame(payload: bytes) -> bytes:
    body = bytes(payload)
    if not 4 < len(body) <= 0xFFFF:
        raise ValueError("a streamed frame holds 5 to 65535 bytes")
    return bytes([STREAM_FRAME, len(body) & 0xFF, len(body) >> 8]) + body


def stream_payload(file_bytes: bytes, frame_index: int, positions: int) -> bytes:
    """Frame `frame_index` of a G6 pattern file as the payload of a streamed frame: "FR", the
    frame number, and the blocks of the first `positions` panels (row 1 first). The file must
    hold that many panels or more. The frame's checksum is not sent."""
    data = bytes(file_bytes)
    if len(data) < 18 or data[:4] != b"G6PT":
        raise ValueError("not a G6 pattern file")
    frames = data[6] | (data[7] << 8)
    panels = data[8] * data[9]
    block = {1: 53, 2: 203}.get(data[10])
    if block is None:
        raise ValueError("unknown levels code in the pattern file")
    frame_len = 4 + panels * block + 2
    if not 0 <= frame_index < frames or len(data) != 18 + frames * frame_len:
        raise ValueError("the pattern file does not hold that frame")
    if not 1 <= positions <= panels:
        raise ValueError(f"the pattern file holds {panels} panels, {positions} are wanted")
    start = 18 + frame_index * frame_len
    return data[start : start + 4 + positions * block]


def encode_trial_params(mode: int, pattern: int, frame_rate: int = 0, init_pos: int = 0, gain: int = 0, duration_s: float = 0.0) -> bytes:
    """[0C 08 mode pattern(2) rate(2, signed) first frame(2) gain(2, signed) duration(2, 10 ms)].
    The pattern is shown at the range its file stores."""
    if pattern < 1:
        raise ValueError("patterns count from 1")
    ticks = round(duration_s * 100)
    if not 0 <= ticks <= 0xFFFF:
        raise ValueError("duration: 0 to 655.35 s")
    return frame(TRIAL_PARAMS, bytes([mode]) + struct.pack("<HhHhH", pattern, frame_rate, init_pos, gain, ticks))


def encode_get_frame_position() -> bytes:
    return frame(GET_FRAME_POSITION)


def decode_frame_position(resp) -> dict | None:
    p = _ok_payload(resp, 4)
    if p is None:
        return None
    return {"index": _u16(p, 0), "frame_count": _u16(p, 2)}


def encode_set_panel_reply_check(check: bool = True, clear: bool = False) -> bytes:
    return frame(SET_PANEL_REPLY_CHECK, [(1 if check else 0) | (2 if clear else 0)])


def encode_get_analog_samples(first: int | None = None, count: int | None = None) -> bytes:
    """`first`: the number of the first sample wanted; None = the latest `count`."""
    f = SAMPLES_LATEST if first is None else first
    if not 0 <= f <= 0xFFFFFFFF:
        raise ValueError("first must be a sample number (32 bits)")
    n = SAMPLES_MAX if count is None else count
    if not 1 <= n <= SAMPLES_MAX:
        raise ValueError(f"count: 1 to {SAMPLES_MAX}")
    return frame(GET_ANALOG_SAMPLES, struct.pack("<IB", f, n))


def decode_analog_samples(resp) -> dict | None:
    """The 1 ms samples: Analog In 1 and 2 (mV) and the supply current (mA). A "held" value
    repeats the one before it (the converter gave none in that millisecond)."""
    p = _ok_payload(resp, 11)
    if p is None or p[0] != 1:
        return None
    count = p[10]
    if len(p) < 11 + count * SAMPLE_BYTES:
        return None
    samples = []
    for i in range(count):
        at = 11 + i * SAMPLE_BYTES
        f = p[at + 6]
        samples.append(
            {
                "ai1_mv": struct.unpack_from("<h", p, at)[0],
                "ai2_mv": struct.unpack_from("<h", p, at + 2)[0],
                "supply_ma": _u16(p, at + 4),
                "ai1_held": bool(f & 0x01),
                "ai2_held": bool(f & 0x02),
                "supply_held": bool(f & 0x04),
                "ai1_at_end": bool(f & 0x08),
                "ai2_at_end": bool(f & 0x10),
            }
        )
    return {
        "version": p[0],
        "ai1_calibrated": bool(p[1] & 0x01),
        "ai2_calibrated": bool(p[1] & 0x02),
        "supply_present": bool(p[1] & 0x04),
        "next": _u32(p, 2),
        "first": _u32(p, 6),
        "count": count,
        "samples": samples,
    }


# ── outputs and inputs of the test kit (rig/bringup/checks.py, sections E and F) ────────
# Ports of the functions of the same name in js/arena-wire-g6.js and js/g6-studio-wire.js.

SET_REFRESH_RATE = 0x16
SET_OPERATING_MODE = 0x1D
SET_DIO34_PWM = 0x92
GET_DIO34_PWM = 0x93
SET_AO_VOLTAGE = 0xA0
GET_AO_VOLTAGE = 0xA1
SET_AO_MODE = 0xA3
GET_ANALOG_IN = 0xA4
GET_ANALOG_CAL = 0xA7
SET_DIGITAL_OUT = 0xAA
SET_DIO_ROLE = 0xAC
GET_DIO_ROLE = 0xAD
SET_DIO34 = 0xAE
GET_DIO34 = 0xAF
GET_CRASHREPORT = 0xCC
GET_SD_INFO = 0xCD

AO_MAX_MV = 5000
DIO_ROLE_NAMES = ["off", "in_trigger", "out_programmable", "out_debug_framescan"]
ROLE_OFF, ROLE_IN, ROLE_OUT, ROLE_FRAMESCAN = 0, 1, 2, 3
DIO34_INPUTS, DIO34_OUTPUTS = 0, 1
DIO34_MODE_NAMES = ["inputs", "outputs"]
PWM_DUTY_MAX = 1000
PWM_PERIOD_MIN_US, PWM_PERIOD_MAX_US = 100, 1000000
# The nominal scale of Analog In (firmware constants.h, ai_cal_nominal_*): the converter's
# counts (12 bits) against the voltage at the BNC, before a calibration.
AI_NOMINAL_MV_PER_COUNT = 19800.0 / 4095.0
AI_NOMINAL_ZERO_COUNTS = 10000.0 / 19800.0 * 4095.0
ANALOG_CAL_VERSION = 2
ANALOG_CAL_METHODS = {1: "driven points, meter reading", 2: "Analog Out, meter reading", 3: "Analog Out, commanded values"}
ANALOG_CAL_GAIN_TOLERANCE = {1: 0.03, 2: 0.03, 3: 0.05}  # what the firmware accepts at a commit, by method
AO_BOOT_DAC_ANSWERED = 0x01  # 0xA1 boot status: the converter of Analog Out answered at start-up
# Bits of the reset cause (the processor's SRC_SRSR register, read at start-up).
RESET_CAUSE_BITS = [
    (0x01, "power-on"),
    (0x02, "processor lockup or software reset"),
    (0x04, "security unit"),
    (0x08, "reset pin"),
    (0x10, "watchdog"),
    (0x20, "debugger"),
    (0x40, "debugger (software)"),
    (0x80, "watchdog 3"),
    (0x100, "over-temperature"),
]
SD_CARD_TYPES = ["none", "SD1", "SD2", "SDHC/SDXC"]


def reset_cause_text(value: int) -> str:
    names = [name for bit, name in RESET_CAUSE_BITS if value & bit]
    return ", ".join(names) if names else f"not named (0x{value:X})"


def encode_set_operating_mode(mode: int) -> bytes:
    if not mode_by_value(mode):
        raise ValueError(f"mode must be one of the table, got {mode}")
    return frame(SET_OPERATING_MODE, [mode])


def encode_set_refresh_rate(hz: int) -> bytes:
    if not 0 <= hz <= 0xFFFF:
        raise ValueError("hz: 0 to 65535")
    return frame(SET_REFRESH_RATE, struct.pack("<H", hz))


def encode_set_ao_voltage(mv: int) -> bytes:
    if not 0 <= mv <= AO_MAX_MV:
        raise ValueError(f"mv must be 0 to {AO_MAX_MV}")
    return frame(SET_AO_VOLTAGE, struct.pack("<H", mv))


def encode_get_ao_voltage() -> bytes:
    return frame(GET_AO_VOLTAGE)


def decode_ao_voltage(resp) -> dict | None:
    """The level of Analog Out as its converter holds it (mV, 12 bits). Firmware with the
    6-byte reply adds the status of the converter at start-up and its power-on default."""
    p = _ok_payload(resp, 2)
    if p is None:
        return None
    out = {"mv": _u16(p, 0), "boot_status": None, "default_mv": None, "power_down": None, "power_down_stored": None}
    if len(p) >= 6:
        # byte 5: the power-down bits as they are now (bits 1:0) and as stored for the next
        # start (bits 5:4); 0 = the output is on (firmware CommandProcessor.cpp, 0xA1)
        out.update({"boot_status": p[2], "default_mv": _u16(p, 3), "power_down": p[5] & 0x03, "power_down_stored": (p[5] >> 4) & 0x03})
    return out


def encode_set_ao_mode(mode: int) -> bytes:
    """0 = programmable (a level set with 0xA0), 1 = Analog Out follows the frame number."""
    if mode not in (0, 1):
        raise ValueError("mode must be 0 (programmable) or 1 (frame number)")
    return frame(SET_AO_MODE, [mode])


def encode_get_analog_in() -> bytes:
    return frame(GET_ANALOG_IN)


def decode_analog_in(resp) -> dict | None:
    p = _ok_payload(resp, 4)
    if p is None:
        return None
    flags = p[4] if len(p) >= 5 else None
    f = flags or 0
    return {
        "ain1_mv": struct.unpack_from("<h", p, 0)[0],
        "ain2_mv": struct.unpack_from("<h", p, 2)[0],
        "flags": flags,
        "cal1": bool(f & 0x01),
        "cal2": bool(f & 0x02),
        "bits12": bool(f & 0x04),
        "over1": bool(f & 0x08),  # Analog In 1 at an end of the converter's range
        "over2": bool(f & 0x10),
    }


def encode_get_analog_cal() -> bytes:
    return frame(GET_ANALOG_CAL)


def decode_analog_cal(resp) -> dict | None:
    """The stored calibration of Analog In 1 and 2 (record version 2, 34 bytes). `ch2_repeat`
    (flags bit 6) is not named in the JavaScript module: the points of Analog In 2 were taken
    on the other converter, so its calibration must be repeated (firmware constants.h)."""
    p = _ok_payload(resp, 34)
    if p is None or len(p) != 34 or p[0] != ANALOG_CAL_VERSION:
        return None
    flags = p[3]

    def channel(i: int) -> dict:
        o = 4 + 15 * i
        held = (flags >> (1 + 2 * i)) & 3
        return {
            "valid": p[o] != 0,
            "method": p[o],
            "raw_a": _u16(p, o + 1) / 16,
            "mv_a": struct.unpack_from("<h", p, o + 3)[0],
            "raw_b": _u16(p, o + 5) / 16,
            "mv_b": struct.unpack_from("<h", p, o + 7)[0],
            "deadband_mv": _u16(p, o + 9),
            "unix_time": _u32(p, o + 11),
            "held_a": bool(held & 1),
            "held_b": bool(held & 2),
        }

    return {
        "version": p[0],
        "adc_bits": p[1],
        "source": p[2],
        "flags": flags,
        "sd_copy_written": bool(flags & 0x01),
        "one_good_copy": bool(flags & 0x20),
        "ch2_repeat": bool(flags & 0x40),
        "channels": [channel(0), channel(1)],
    }


def encode_set_digital_out(channel: int, state) -> bytes:
    if channel not in (1, 2, 3, 4):
        raise ValueError(f"channel must be 1 to 4, got {channel}")
    return frame(SET_DIGITAL_OUT, [channel, 1 if state else 0])


def encode_set_dio_role(port: int, role: int) -> bytes:
    if port not in (1, 2):
        raise ValueError(f"port must be 1 or 2, got {port}")
    if role not in (0, 1, 2, 3):
        raise ValueError(f"role must be 0 to 3, got {role}")
    return frame(SET_DIO_ROLE, [port, role])


def encode_get_dio_role() -> bytes:
    return frame(GET_DIO_ROLE)


def decode_dio_role(resp) -> list[dict] | None:
    """Digital IO 1 and 2: the role of each port and the level at its pin now."""
    p = _ok_payload(resp, 4)
    if p is None:
        return None

    def name(code: int) -> str:
        return DIO_ROLE_NAMES[code] if code < len(DIO_ROLE_NAMES) else f"role{code}"

    return [
        {"port": 1, "role": name(p[0]), "role_code": p[0], "level": 1 if p[1] else 0},
        {"port": 2, "role": name(p[2]), "role_code": p[2], "level": 1 if p[3] else 0},
    ]


def encode_set_dio34(mode: int, edges: int = 0) -> bytes:
    """Digital IO 3 and 4 share one direction: 0 = both inputs, 1 = both outputs. `edges`
    (inputs only): which edges are recorded, bits 1:0 port 3 and 3:2 port 4."""
    if mode not in (0, 1):
        raise ValueError(f"mode must be 0 (inputs) or 1 (outputs), got {mode}")
    if not 0 <= edges <= 0x0F:
        raise ValueError("edges: 0 to 15")
    if mode == 1 and edges:
        raise ValueError("edges are recorded on inputs only")
    return frame(SET_DIO34, [mode, edges])


def encode_get_dio34() -> bytes:
    return frame(GET_DIO34)


def decode_dio34(resp) -> dict | None:
    p = _ok_payload(resp, 7)
    if p is None:
        return None
    return {
        "flags": p[0],
        "present": bool(p[0] & 0x01),
        "recording": bool(p[0] & 0x02),
        "mode_code": p[1],
        "mode": DIO34_MODE_NAMES[p[1]] if p[1] < len(DIO34_MODE_NAMES) else f"mode{p[1]}",
        "edges": p[2],
        "level3": 1 if p[3] else 0,
        "level4": 1 if p[4] else 0,
        "overflow_episodes": _u16(p, 5),
    }


def _pwm_channel(ch: int) -> int:
    if ch not in (3, 4):
        raise ValueError(f"PWM channel must be 3 or 4, got {ch}")
    return ch


def _pwm_duty(duty: int) -> bytes:
    if not 0 <= duty <= PWM_DUTY_MAX:
        raise ValueError(f"PWM duty must be 0 to {PWM_DUTY_MAX} thousandths, got {duty}")
    return struct.pack("<H", duty)


def _pwm_period(us: int) -> bytes:
    if not PWM_PERIOD_MIN_US <= us <= PWM_PERIOD_MAX_US:
        raise ValueError(f"PWM period must be {PWM_PERIOD_MIN_US} to {PWM_PERIOD_MAX_US} us, got {us}")
    return struct.pack("<I", us)


def encode_get_dio34_pwm() -> bytes:
    return frame(GET_DIO34_PWM)


def encode_set_dio34_pwm_duty(ch: int, duty: int) -> bytes:
    return frame(SET_DIO34_PWM, bytes([_pwm_channel(ch)]) + _pwm_duty(duty))


def encode_set_dio34_pwm(ch: int, duty: int, period_us: int) -> bytes:
    """The duty of one port (thousandths) and the period of both, in one step."""
    return frame(SET_DIO34_PWM, bytes([_pwm_channel(ch)]) + _pwm_duty(duty) + _pwm_period(period_us))


def decode_dio34_pwm(resp) -> dict | None:
    p = _ok_payload(resp, 14)
    if p is None or p[0] != 1:
        return None
    return {
        "ver": p[0],
        "present": bool(p[1] & 0x01),
        "outputs": bool(p[1] & 0x02),
        "running": bool(p[1] & 0x04),
        "timed_out": bool(p[1] & 0x08),
        "duty3": _u16(p, 2),
        "duty4": _u16(p, 4),
        "period_us": _u32(p, 6),
        "periods": _u32(p, 10),
        "timeout_s": p[14] if len(p) >= 16 else None,
        "timeouts": p[15] if len(p) >= 16 else None,
    }


def encode_get_crash_report() -> bytes:
    return frame(GET_CRASHREPORT)


def decode_crash_report(resp) -> dict | None:
    """The record the processor writes when it stops on a fault. `present`: there is one."""
    p = _ok_payload(resp, 44)
    if p is None:
        return None
    length, ipsr = _u32(p, 0), _u32(p, 4)
    names = {3: "HardFault", 4: "MemManage", 5: "BusFault", 6: "UsageFault"}
    return {
        "len": length,
        "ipsr": ipsr,
        "cfsr": _u32(p, 8),
        "hfsr": _u32(p, 12),
        "ret_addr": _u32(p, 24),
        "present": length in (11, 44) and ipsr != 0,
        "fault_name": names.get(ipsr, f"exception_{ipsr}") if ipsr else None,
    }


def encode_get_sd_info() -> bytes:
    return frame(GET_SD_INFO)


def decode_sd_info(resp) -> dict | None:
    """The card and its volume. A reply with status 1 (no card) still carries the record."""
    r = _as_response(resp)
    if not r or r["status"] not in (0, 1) or len(r["payload"]) < 30:
        return None
    p = r["payload"]
    # A refusal has status 1 too, and its payload is a text. The record is version 1, and
    # with status 1 it says that no card is mounted.
    if p[0] != 1 or bool(p[1] & 0x01) != (r["status"] == 0):
        return None
    cid = p[12:28]
    return {
        "ver": p[0],
        "flags": p[1],
        "mounted": bool(p[1] & 0x01),
        "cid_valid": bool(p[1] & 0x02),
        "card_type": p[2],
        "card_type_name": SD_CARD_TYPES[p[2]] if p[2] < len(SD_CARD_TYPES) else f"type_{p[2]}",
        "fat_type": p[3],
        "fat_type_name": "exFAT" if p[3] == 64 else (f"FAT{p[3]}" if p[3] else "unknown"),
        "sectors": _u32(p, 4),
        "capacity_gb": int(_u32(p, 4) * 512 / 1e7 + 0.5) / 100,
        "bytes_per_cluster": _u32(p, 8),
        "mid": cid[0],
        "pnm": _ascii(cid[3:8]),
        "sd_diag": p[29],
    }
