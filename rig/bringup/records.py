"""records.py: the controller's records as the checks and the report read them.

Every record is decoded by the lab's Python interface to the controller
(arena_interface.messages, pinned in the root pixi.toml). This module holds no record
layout and looks at no byte of a payload. It turns what the library decodes into the
dicts the checks, the report and bringup.json use (the field names of the web pages'
JavaScript modules, in snake_case), and it holds the bring-up's own words and limits for those records: the texts of the
feature bits, the table of the operating modes, the boards.

The library reads a reply strictly: a record that is cut, of another version, or with a
value it does not know raises its ProtocolError, and the decoders here give None for it.
Two things are the bring-up's own:
- SD card (decode_sd_info): "no card" must come with status 1 and a card with status 0.
  A refusal has status 1 too, and its payload is a text.
- Controller info (decode_controller_info): `feature_bits` is None when the reply has no
  feature list (or a list of no bytes), and 0 for a list whose bytes name no feature, as
  the JavaScript reads it. The library says which through `feature_bytes`.
A decoder never raises: bytes on which the library itself fails (any exception) give None,
and `reason` says so. The last resorts decode replies too, and must not stop on one.

The library reads these replies more strictly than the JavaScript, and the bring-up keeps
the library's rule (no support for older firmware, and a cut reply is no record):
- a crash record must have all 128 bytes (JavaScript: 44);
- the PWM record must have its time limit, 16 bytes (JavaScript: 14);
- the Analog Out record must have its status, 6 bytes (JavaScript: 2);
- an Analog In reading must have its flags, 5 bytes (JavaScript: 4);
- a pattern whose levels code is neither 1 nor 2 does not decode (JavaScript: the code).
One value differs: a text of the firmware version record ends at its first zero byte, and
a byte that is not printing ASCII reads "?" (JavaScript: such bytes are dropped, so a
damaged commit can read as a clean one). The test asserts each of these differences.

One reply is decoded once. decode_response gives a `Reply`, which keeps what each decoder
made of it: the trace, the watch for a running display and the check all ask the same
reply, and all get the same record or the same reason, whatever the library does on a
second call.

A decoder takes a reply ([echo, status, payload...], as bytes or already split by
decode_response) and returns a dict, or None for a reply that is refused or that the
library does not read (too short, another record version, a value it does not know).
`reason(decoder, reply)` gives the library's words for a reply that does not decode.

tests/test-rig-bringup.py runs these decoders and the JavaScript modules on the same bytes
and fails when a field differs. Five fields of the power input record are not on the page
(see decode_power_input): the test compares those with the bytes of real records.

No I/O.
"""

from __future__ import annotations

import re

try:
    from arena_interface import messages as m
    from arena_interface.errors import ProtocolError
except ImportError:  # see checks.py: the catalog and the cabling can be shown without the library
    m = None

    class ProtocolError(Exception):
        pass


# ── the reply frame ──────────────────────────────────────────────────────────────────────


class Reply(dict):
    """A reply, split by decode_response. It keeps what each decoder made of it
    (`made`: decoder -> (record or None, reason)), so that everything that reads one reply
    gets one result, and the library runs once for it."""

    __slots__ = ("made",)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.made: dict = {}


def decode_response(buf: bytes | None) -> Reply | None:
    """A reply as the link gives it (the opcode it echoes, its status, its payload) ->
    {echo_cmd, status, payload, ok}, or None when it has no status byte."""
    if not buf or len(buf) < 2:
        return None
    return Reply(
        echo_cmd=buf[0],
        status=buf[1],
        payload=bytes(buf[2:]),
        ok=buf[1] == 0,
    )


def _once(r: dict, key, build) -> tuple[dict | None, str]:
    """(the record, "") or (None, why), from one call of `build` for this reply."""
    made = getattr(r, "made", None)  # a plain dict (a test's) keeps nothing
    if made is not None and key in made:
        return made[key]
    try:
        out = (build(), "")
    except ProtocolError as e:  # the library does not read it
        out = (None, str(e) or "the library does not read this reply")
    except Exception as e:  # the library failed on it
        out = (None, f"the library failed on this reply ({type(e).__name__}: {e})")
    if made is not None:
        made[key] = out
    return out


def _as_response(resp) -> dict | None:
    if resp is None:
        return None
    if isinstance(resp, dict):
        return resp
    return decode_response(bytes(resp))


def refusal_text(resp) -> str:
    """The reason the controller gives with a refused reply, or ''."""
    r = _as_response(resp)
    if not r or r["ok"]:
        return ""
    return "".join(chr(c) for c in r["payload"] if 0x20 <= c < 0x7F)


def _record(build):
    """A decoder of the shape the checks use, from a function payload -> dict that reads
    the payload with the library. A refused reply and a payload the library does not read
    give None; `decoder.why(reply)` gives the reason."""

    def decode(resp):
        r = _as_response(resp)
        if not r or not r["ok"]:
            return None
        return _once(r, build, lambda: build(r["payload"]))[0]

    def why(resp) -> str:
        r = _as_response(resp)
        if not r:
            return "the reply has no status byte"
        if not r["ok"]:
            return f"the controller refused (status {r['status']})"
        return _once(r, build, lambda: build(r["payload"]))[1]

    decode.why = why
    decode.__name__ = build.__name__.lstrip("_")
    decode.__doc__ = build.__doc__
    return decode


def reason(decoder, resp) -> str:
    """Why `decoder` gives None for this reply, in the library's words ('' when it decodes,
    or when the decoder does not say)."""
    why = getattr(decoder, "why", None)
    return why(resp) if why else ""


def _names(flags) -> list[str]:
    """The names of the bits that are set, as the web pages spell them (lower case)."""
    return [f.name.lower() for f in type(flags) if f.value & int(flags) and f.value & (f.value - 1) == 0]


# ── 0xC2 controller info, 0xCB firmware version ─────────────────────────────────────────

# Bits of the 0xC2 feature list: name -> bit. A bit is never reused. The names are the
# library's (`Feature`, the firmware contract, section 1), in lower case; the test compares
# this table with the library's and with the bits the web pages name.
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
    "framed_link": 20,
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
    20: "command frame (host link version 2), files in frames",
}
CAP_HEALTH = 0x80  # capability bit 7 of 0xC2: never send 0xCA or 0xCB without it
CAP_IO_EXT = 0x20  # capability bit 5: the port roles of Digital IO 1 and 2, Analog In


def has_feature(info: dict | None, bit: int) -> bool:
    if not info or not isinstance(info.get("feature_bits"), int):
        return False
    if not 0 <= bit <= 31:
        return False
    return (info["feature_bits"] >> bit) & 1 == 1


def is_commit(text) -> bool:
    """True for a Git commit id as the firmware reports it (7 to 40 hex digits). A build
    made without Git reports the word `unknown`: that names no commit."""
    return isinstance(text, str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", text) is not None


def is_mac(text) -> bool:
    """True for a network address that can stand for one controller: six bytes, not all 00 or FF."""
    if not isinstance(text, str) or re.fullmatch(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}", text) is None:
        return False
    return text.replace(":", "").upper() not in ("000000000000", "FFFFFFFFFFFF")


@_record
def decode_controller_info(p: bytes) -> dict:
    """`feature_bits` is None for firmware that sends no feature list (or an empty one). A
    reply that ends inside the address or inside the list does not decode."""
    info = m.decode_controller_info(p)
    listed = bool(info.feature_bytes)  # None: no list. 0: a list of no bytes.
    return {
        "version": info.protocol_version,
        "capability": int(info.capabilities),
        "mac": info.mac,
        "feature_bits": int(info.features) & 0xFFFFFFFF if listed else None,  # the first four bytes of the list, as the JavaScript reads it
    }


@_record
def decode_firmware_version(p: bytes) -> dict:
    fw = m.decode_firmware_version(p)
    flag = m.FirmwareFlag
    return {
        "ver": fw.version,
        "rows": fw.rows,
        "cols": fw.cols,
        "flags": int(fw.flags),
        "dirty": flag.DIRTY in fw.flags,
        "debug": flag.DEBUG_BUILD in fw.flags,
        "telemetry": flag.TELEMETRY in fw.flags,
        "crash_report": flag.CRASH_REPORT in fw.flags,  # the only gate of 0xCC
        "sd_fast_path": flag.SD_FAST_PATH in fw.flags,  # the only gate of 0xCD
        "dio34": flag.DIO34 in fw.flags,
        "rows_setting": fw.version >= 2,
        "sha": fw.git_sha,
        "date": fw.build_date,
        "branch": fw.branch,
    }


# ── 0xD2 active panel rows (firmware that reports the setting: 0xCB version 2) ──────────


@_record
def decode_active_rows(p: bytes) -> dict:
    """Rows driven, rows of this build, columns, and where the number comes from. Values
    that are no arena (0 rows, more rows than the build has) do not decode."""
    rec = m.decode_active_rows(p)
    source = int(rec.source)
    return {
        "rows": rec.rows,
        "build_rows": rec.build_rows,
        "cols": rec.cols,
        "source": source,
        "source_name": rec.source.name.lower() if isinstance(rec.source, m.RowsSource) else f"source{source}",
        "stored": source == 1,
    }


# ── 0x1E operating mode (feature bit 15) ────────────────────────────────────────────────

# The table of the contract, section 5: what each mode sets. It is the bring-up's own
# expectation (a certificate does not take its limits from the code it tests); the test
# compares it with the library's OPERATING_MODES and with the table of js/g6-studio-wire.js.
MODE_CUSTOM = 0xFF
PANEL_DISPLAY_NAMES = ["one-shot", "persistent", "triggered", "gated"]
MODES = [
    {"value": 0, "key": "standard", "label": "Standard", "panel_display": 0, "refresh_hz": 400, "dark_on_error": False},
    {"value": 1, "key": "2p_imaging", "label": "2P imaging", "panel_display": 2, "refresh_hz": 400, "dark_on_error": True},
]
BOARDS = {1: "10-10 v1.1.7", 2: "10-10 v2", 3: "10-14", 4: "12-18", 5: "G6_2x10 (10-10 board)"}
# Boards this bring-up supports (plan decision 44), by the key a user types.
SUPPORTED_BOARDS = {"10-10-v2": 2, "10-14": 3}
BOARDS_WITH_POWER_INPUT = {2}  # board ids with the USB-C power input: their firmware must give its record (feature bit 16)


def mode_by_value(value: int) -> dict | None:
    for mode in MODES:
        if mode["value"] == value:
            return mode
    return None


def mode_label(value: int) -> str:
    if value == MODE_CUSTOM:
        return "custom"
    mode = mode_by_value(value)
    return mode["label"] if mode else f"unknown ({value})"


def board_name(board_id: int) -> str | None:
    if not isinstance(board_id, int) or board_id <= 0:
        return None
    return BOARDS.get(board_id, f"board {board_id}")


@_record
def decode_operating_mode(p: bytes) -> dict:
    """The mode in force and its settings. A record of another version, or one that names a
    mode or a panel display mode the library does not know, does not decode."""
    rec = m.decode_operating_mode(p)
    custom = rec.mode is None
    mode = MODE_CUSTOM if custom else int(rec.mode)
    selected = int(rec.selected)
    panel = int(rec.panel_display_mode)
    return {
        "version": m.OPERATING_MODE_RECORD_VERSION,
        "mode": mode,
        "custom": custom,
        "label": mode_label(mode),
        "selected": selected,
        "selected_label": mode_label(selected),
        "panel_display": panel,
        "panel_display_name": PANEL_DISPLAY_NAMES[panel] if panel < len(PANEL_DISPLAY_NAMES) else "unknown",
        "refresh_hz": rec.refresh_rate,
        "tick_source": rec.tick_source,
        "running": rec.running,
        "dark_on_error": rec.dark_on_error,
        "metronome_hz": rec.metronome_hz,
        "ticks_per_frame": rec.ticks_per_frame,
        "pairs_per_frame": rec.pairs_per_frame,
        "all_on_range": rec.all_on_range,
        "range_max": rec.range_max,
        "board_id": rec.board_id,
        "board_name": board_name(rec.board_id),
    }


def mode_problem(rec: dict | None) -> str:
    """'' when the mode record is what the table says, else the reason (port of modeProblem)."""
    if not rec:
        return "the controller did not report its mode"
    if rec["custom"]:
        return ""
    mode = mode_by_value(rec["mode"])
    if not mode:
        return f"the controller reports mode {rec['mode']}, which this script does not know"
    diff = []
    if rec["panel_display"] != mode["panel_display"]:
        diff.append(f"panel display mode {rec['panel_display_name']} (expected {PANEL_DISPLAY_NAMES[mode['panel_display']]})")
    if rec["refresh_hz"] != mode["refresh_hz"]:
        diff.append(f"{rec['refresh_hz']} frames per second (expected {mode['refresh_hz']})")
    if rec["dark_on_error"] != mode["dark_on_error"]:
        diff.append(f"dark on error {'on' if rec['dark_on_error'] else 'off'} (expected {'on' if mode['dark_on_error'] else 'off'})")
    if not diff:
        return ""
    return f"the controller's {mode['label']} is not this script's {mode['label']}: " + ", ".join(diff)


# ── 0x95 metronome counters (feature bit 15) ────────────────────────────────────────────


@_record
def decode_metronome(p: bytes) -> dict:
    rec = m.decode_metronome(p)
    return {
        "version": m.METRONOME_RECORD_VERSION,
        "sending": rec.sending,
        "supply_sampled": rec.supply_sampled,
        "analog_paused": rec.analog_paused,
        "metronome_hz": rec.metronome_hz,
        "ticks_per_frame": rec.ticks_per_frame,
        "pairs_per_frame": rec.pairs_per_frame,
        "lost_ticks": rec.lost_ticks,
        "ticks": rec.ticks,
        "frames": rec.frames,
        "late_slots": rec.late_slots,
        "skipped_slots": rec.skipped_slots,
        "skipped_frames": rec.skipped_frames,
        "conversions": rec.conversions,
        "conversions_skipped": rec.conversions_skipped,
        "conversions_missed": rec.conversions_missed,
        "samples": rec.samples,
        "samples_held": rec.samples_held,
        "tick_isr_max_us": rec.tick_isr_max_us,
        "frame_send_us": rec.frame_send_us,
    }


# ── 0x9B power input (feature bit 16) ───────────────────────────────────────────────────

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
# Three states the checks name. The numbers are the firmware's; the test compares them with
# the library's `PdState`.
PD_STATE_OFF = 0  # Power Delivery is off: the arena runs on what the supply gives without a contract
PD_STATE_CONTRACT = 4
PD_STATE_BUS_ERROR = 7  # the controller cannot talk to its USB-C chip
# Where the firmware's counts stop (it does not let them wrap). A count that is full hides
# the next event.
I2C_ERRORS_FULL = 0xFFFF  # errors on the bus to the USB-C chip
MESSAGES_FULL = 0xFFFF  # Power Delivery messages received
POWER_EVENTS_FULL = 0xFF  # power-good drops, hard resets

# What a supply advertises on the connector without a contract (the record's Type-C current
# level, by number, as the controller's USB-C chip last read it). The library names the levels.
TYPE_C_CURRENT_TEXT = ["nothing", "the default USB current", "1.5 A", "3 A"]


def type_c_current_text(level: int) -> str:
    return TYPE_C_CURRENT_TEXT[level] if 0 <= level < len(TYPE_C_CURRENT_TEXT) else f"unknown (level {level})"



@_record
def decode_power_input(p: bytes) -> dict:
    """`sources`: the offers of the supply, each as the 32-bit object the source sent.
    `type_c_current`: what the supply advertises without a contract (TYPE_C_CURRENT_TEXT).
    `messages_received`: the Power Delivery messages the controller got since it started (the
    firmware does not clear the count when Power Delivery stops or starts again).

    The web page does not decode `cc_line`, `type_c_current`, `offers_received`,
    `messages_received` and `i2c_errors`: the test compares those with the record's bytes."""
    rec = m.decode_power_input(p)
    state = int(rec.pd_state)
    return {
        "version": m.POWER_INPUT_RECORD_VERSION,
        "chip": rec.chip,
        "power_good": rec.power_good,
        "current_fresh": rec.current_fresh,
        "vbus_ok": rec.vbus_ok,
        "contract": rec.contract,
        "pd_on": rec.pd_on,
        "pd_state": state,
        "pd_state_name": PD_STATE_NAMES[state] if state < len(PD_STATE_NAMES) else "unknown",
        "cc_line": rec.cc_line,
        "type_c_current": rec.type_c_current,
        "offers_received": rec.sources_received,
        "messages_received": rec.messages_received,
        "i2c_errors": rec.i2c_errors,
        "supply_ma": rec.supply_ma,
        "contract_mv": rec.contract_mv,
        "contract_ma": rec.contract_ma,
        "hard_resets": rec.hard_resets,
        "power_good_drops": rec.power_good_drops,
        "sources": [s.raw for s in rec.sources],
    }


# ── 0xCA health: only what the bring-up reads ───────────────────────────────────────────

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


def reset_cause_text(value: int) -> str:
    names = [name for bit, name in RESET_CAUSE_BITS if value & bit]
    return ", ".join(names) if names else f"not named (0x{value:X})"


@_record
def decode_health(p: bytes) -> dict:
    """Flags, up-time and (record version 6 and later) the load estimate. A record of
    version 6 that is too short to hold its load does not decode: it was cut."""
    h = m.decode_health(p)
    rec = {
        "ver": h.version,
        "sd_mounted": h.sd_mounted,
        "pattern_open": h.pattern_open,
        "display_active": h.display_active,
        "uptime_ms": h.uptime_ms,
        "breadcrumb_valid": h.breadcrumb_valid,
        "reset_cause": h.reset_cause,
    }
    if h.load is not None:
        rec["load"] = {
            "busy_permille": h.load.busy_permille,
            "busy_permille_max": h.load.busy_permille_max,
            "isr_permille": h.load.isr_permille,
            "window_ms": h.load.window_ms,
            "windows": h.load.windows,
            "windows_dropped": h.load.windows_dropped,
        }
    return rec


# ── 0xD0 / 0xD1 panel inventory (feature bit 0) ─────────────────────────────────────────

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


@_record
def decode_panel_inventory(p: bytes) -> dict:
    """One page of the inventory (32 panels at most). A page that does not fit the panel
    count, or whose length is not that of its panels, does not decode."""
    inv = m.decode_panel_inventory(p)
    entries = []
    for e in inv.entries:
        status = int(e.status)
        entries.append(
            {
                "panel": e.panel,
                "status": status,
                "status_name": PANEL_STATUS_NAMES[status] if status < len(PANEL_STATUS_NAMES) else f"status_{status}",
                "crc32": e.crc32,
            }
        )
    flags = int(inv.flags)
    return {
        "version": m.PANEL_RECORD_VERSION,
        "panel_count": inv.panel_count,
        "flags": flags,
        "flag_names": [k for k, bit in INVENTORY_FLAGS.items() if flags & bit],
        "first": inv.first,
        "n": len(entries),
        "ref_crc32": inv.reference_crc32,
        "fp_len": inv.fingerprint_length,
        "age_ms": inv.age_ms,
        "scan_id": inv.scan_id,
        "entries": entries,
    }


# ── 0xDE panel identity (feature bit 11) ────────────────────────────────────────────────


@_record
def decode_identity_summary(p: bytes) -> dict:
    rec = m.decode_panel_identity_summary(p)
    return {
        "version": m.PANEL_RECORD_VERSION,
        "completed": rec.completed,
        "running": rec.running,
        "panel_count": rec.panel_count,
        "panels_read": rec.panels_read,
        "sweep_id": rec.sweep_id,
        "panel_in_progress": rec.panel_in_progress,
        "age_ms": rec.age_ms,
    }


def _windows(w) -> list[int] | None:
    return None if w is None else list(w)


@_record
def decode_panel_identity(p: bytes) -> dict:
    """One panel: what the sweep read of its three pages. A page the panel did not give, or
    one of another format, is None."""
    rec = m.decode_panel_identity(p)
    scan, trig, label = rec.scan, rec.trigger, rec.label
    return {
        "asked": rec.asked,
        "wrong_format": rec.wrong_format,
        "panel_status": rec.panel_status,
        "stale": rec.stale,
        "sweep_id": rec.sweep_id,
        "scan": None
        if scan is None
        else {
            "applied": scan.applied,
            "active_equals_stored": scan.active_equals_stored,
            "active_is_build_default": scan.active_is_build_default,
            "store_failed": scan.store_failed,
            "active_mode": scan.active_mode,
            "active_windows": _windows(scan.active_windows),
            "stored_mode": scan.stored_mode,
            "stored_windows": _windows(scan.stored_windows),
        },
        "trig": None
        if trig is None
        else {
            "applied": trig.applied,
            "table_set": trig.table_set,
            "active_equals_stored": trig.active_equals_stored,
            "store_failed": trig.store_failed,
            "rising_edge": trig.rising_edge,
            "windows": _windows(trig.windows),
            "stored_rising_edge": trig.stored_rising_edge,
            "stored_windows": _windows(trig.stored_windows),
        },
        "id": None
        if label is None
        else {
            "chip_id": label.chip_id,
            "has_label": label.has_label,
            "type": label.panel_type,
            "serial": label.serial,
            "date_iso": label.date.isoformat() if label.date else None,
            "checksum": label.checksum,
            "checksum_hex": f"{label.checksum:04X}",
        },
    }


# ── 0xD4 panel reply check (feature bit 3), 0xD8 panel temperatures (feature bit 8) ──────


@_record
def decode_panel_reply_summary(p: bytes) -> dict:
    rec = m.decode_panel_reply_stats(p)
    return {
        "ver": m.PANEL_RECORD_VERSION,
        "check_on": rec.check_on,
        "panels": rec.panels,
        "panels_max": len(rec.bad_per_panel),
        "checked": rec.checked,
        "match": rec.match,
        "empty": rec.empty,
        "none": rec.no_reply,
        "mismatch": rec.mismatch,
        "psram_empty": rec.psram_empty,  # the same three kinds of bad reply, while a stored pattern plays
        "psram_none": rec.psram_no_reply,
        "psram_mismatch": rec.psram_mismatch,
        "absent": rec.absent,
        "unchecked": rec.unchecked,
        "last_bad_panel": rec.last_bad_panel,
        "last_bad_class": rec.last_bad_class,
        "bad_per_panel": list(rec.bad_per_panel),
    }


@_record
def decode_panel_tail_table(p: bytes) -> dict:
    rec = m.decode_panel_tail(p)
    return {
        "ver": m.PANEL_RECORD_VERSION,
        "check_on": rec.check_on,
        "logging": rec.logging,
        "temp_period": rec.temperature_period,
        "panels": rec.panels,
        "panels_max": len(rec.rows),
        "rows": [
            {
                "panel": row.panel,
                "temp_c": row.temperature_c,
                "flags": None if row.flags is None else int(row.flags),
                "flag_names": [] if row.flags is None else _names(row.flags),
                "temp_age_s": row.temperature_age_s,
            }
            for row in rec.rows
        ],
    }


# ── SD card: pattern list and block read (0x80, 0x82, 0x88, 0x8C) ───────────────────────

# Limits the checks plan with. The library has the same numbers (the test compares them).
RANGE_MAX = 6  # the largest brightness range
PATTERN_BLOCK_MAX = 4096  # the largest block of one reply
SAMPLES_MAX = 26  # samples in one reply


@_record
def decode_file_count(p: bytes) -> int:
    return m.decode_u16(p, "pattern count")


@_record
def decode_pattern_filename(p: bytes) -> str:
    return m.decode_pattern_filename(p)


@_record
def decode_pattern_info(p: bytes) -> dict:
    """`gs_val`: the levels code of the file (1 = 2 levels, 2 = 16 levels; another code does
    not decode). `old_file`: the stored byte is a duty of an old file and not a range."""
    info = m.decode_pattern_info(p)
    return {
        "frame_count": info.frame_count,
        "gs_val": {m.GrayLevel.GS2: 1, m.GrayLevel.GS16: 2}[info.gray_level],  # a level the library adds later does not pass as one of these
        "rows": info.rows,
        "cols": info.cols,
        "arena_id": info.arena_id,
        "observer_id": info.observer_id,
        "file_size": info.file_size,
        "stored_byte": info.stored_byte,
        "old_file": info.old_file,
    }


@_record
def decode_pattern_block(p: bytes) -> dict:
    """{file_size, offset, generation, index, data}. A block longer than one reply holds, or
    one that reaches past the end of its file, does not decode."""
    blk = m.decode_pattern_block(p)
    return {"file_size": blk.file_size, "offset": blk.offset, "generation": blk.generation, "index": blk.index, "data": bytes(blk.data)}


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


@_record
def decode_i2c_scan(p: bytes) -> list[int]:
    """The 7-bit addresses that answered."""
    return list(m.decode_i2c_scan(p))


# ── display ──────────────────────────────────────────────────────────────────────────────


@_record
def decode_frame_position(p: bytes) -> dict:
    pos = m.decode_frame_position(p)
    return {"index": pos.index, "frame_count": pos.frame_count}


@_record
def decode_analog_samples(p: bytes) -> dict:
    """The 1 ms samples: Analog In 1 and 2 (mV) and the supply current (mA). A "held" value
    repeats the one before it (the converter gave none in that millisecond)."""
    rec = m.decode_analog_samples(p)
    return {
        "version": m.ANALOG_SAMPLES_VERSION,
        "ai1_calibrated": rec.calibrated1,
        "ai2_calibrated": rec.calibrated2,
        "supply_present": rec.supply_present,
        "next": rec.next,
        "first": rec.first,
        "count": len(rec.samples),
        "samples": [
            {
                "ai1_mv": s.ain1_mv,
                "ai2_mv": s.ain2_mv,
                "supply_ma": s.supply_ma,
                "ai1_held": s.ain1_held,
                "ai2_held": s.ain2_held,
                "supply_held": s.supply_held,
                "ai1_at_end": s.ain1_at_end,
                "ai2_at_end": s.ain2_at_end,
            }
            for s in rec.samples
        ],
    }


# ── outputs and inputs of the test kit (rig/bringup/checks.py, sections E and F) ────────

ROLE_OFF, ROLE_IN, ROLE_OUT, ROLE_FRAMESCAN = 0, 1, 2, 3  # m.DioRole
DIO34_INPUTS, DIO34_OUTPUTS = 0, 1  # m.Dio34Mode
# The nominal scale of Analog In (firmware constants.h, ai_cal_nominal_*): the converter's
# counts (12 bits) against the voltage at the BNC, before a calibration.
AI_NOMINAL_MV_PER_COUNT = 19800.0 / 4095.0
AI_NOMINAL_ZERO_COUNTS = 10000.0 / 19800.0 * 4095.0
ANALOG_CAL_VERSION = 2  # the record version the library reads
ANALOG_CAL_METHODS = {1: "driven points, meter reading", 2: "Analog Out, meter reading", 3: "Analog Out, commanded values"}
ANALOG_CAL_GAIN_TOLERANCE = {1: 0.03, 2: 0.03, 3: 0.05}  # what the firmware accepts at a commit, by method
AO_BOOT_DAC_ANSWERED = 0x01  # 0xA1 boot status: the converter of Analog Out answered at start-up
SD_CARD_TYPES = ["none", "SD1", "SD2", "SDHC/SDXC"]


@_record
def decode_ao_voltage(p: bytes) -> dict:
    """The level of Analog Out as its converter holds it (mV, 12 bits), the status of the
    converter at start-up and its power-on default. `power_down`: the output is switched
    off now; `power_down_stored`: it is stored as off for the next start."""
    ao = m.decode_ao_status(p)
    return {
        "mv": ao.mv,
        "boot_status": ao.boot_status,
        "default_mv": ao.default_mv,
        "power_down": ao.powered_down,
        "power_down_stored": ao.powered_down_at_start,
    }


@_record
def decode_analog_in(p: bytes) -> dict:
    """A reading without its flags does not decode (firmware from before the flags; without
    them an input at the end of its range would pass)."""
    ain = m.decode_analog_in(p)
    return {
        "ain1_mv": ain.ain1_mv,
        "ain2_mv": ain.ain2_mv,
        "cal1": ain.calibrated1,
        "cal2": ain.calibrated2,
        "bits12": ain.bits12,
        "over1": ain.at_end1,  # Analog In 1 at an end of the converter's range
        "over2": ain.at_end2,
    }


@_record
def decode_analog_cal(p: bytes) -> dict:
    """The stored calibration of Analog In 1 and 2 (record version 2). `ch2_repeat`: the
    points of Analog In 2 were taken on the other converter, so its calibration must be
    repeated (firmware constants.h)."""
    cal = m.decode_analog_cal(p)
    return {
        "version": m.ANALOG_CAL_VERSION,
        "adc_bits": cal.adc_bits,
        "source": cal.source,
        "sd_copy_written": cal.sd_copy_written,
        "one_good_copy": cal.one_good_copy,
        "ch2_repeat": cal.ch2_repeat,
        "channels": [
            {
                "valid": ch.method != 0,
                "method": ch.method,
                "raw_a": ch.raw_a,
                "mv_a": ch.mv_a,
                "raw_b": ch.raw_b,
                "mv_b": ch.mv_b,
                "deadband_mv": ch.deadband_mv,
                "unix_time": ch.unix_time,
                "held_a": ch.held_a,
                "held_b": ch.held_b,
            }
            for ch in cal.channels
        ],
    }


@_record
def decode_dio_role(p: bytes) -> list[dict]:
    """Digital IO 1 and 2: the role of each port and the level at its pin now. A role the
    library does not know does not decode."""
    ports = m.decode_dio_role(p)
    return [{"port": i + 1, "role": port.role.name.lower(), "role_code": int(port.role), "level": 1 if port.high else 0} for i, port in enumerate(ports)]


@_record
def decode_dio34(p: bytes) -> dict:
    """Digital IO 3 and 4. `edges`: which edges are recorded, bits 1:0 port 3 and 3:2 port 4."""
    rec = m.decode_dio34(p)
    return {
        "present": rec.present,
        "recording": rec.recording,
        "mode_code": int(rec.mode),
        "mode": rec.mode.name.lower(),
        "edges": int(rec.edges3) | int(rec.edges4) << 2,
        "level3": 1 if rec.high3 else 0,
        "level4": 1 if rec.high4 else 0,
        "overflow_episodes": rec.overflow_episodes,
    }


@_record
def decode_dio34_pwm(p: bytes) -> dict:
    rec = m.decode_dio34_pwm(p)
    return {
        "ver": m.DIO34_PWM_VERSION,
        "present": rec.present,
        "outputs": rec.outputs,
        "running": rec.running,
        "timed_out": rec.timed_out,
        "duty3": rec.duty3,
        "duty4": rec.duty4,
        "period_us": rec.period_us,
        "periods": rec.periods,
        "timeout_s": rec.timeout_s,
        "timeouts": rec.timeouts,
    }


@_record
def decode_crash_report(p: bytes) -> dict:
    """The record the processor writes when it stops on a fault. `present`: there is one.
    `fault_name`: for every stored fault number, also in a record that is not present."""
    rec = m.decode_crash_report(p)
    return {
        "len": rec.length,
        "ipsr": rec.ipsr,
        "cfsr": rec.cfsr,
        "hfsr": rec.hfsr,
        "ret_addr": rec.return_address,
        "present": rec.present,
        "fault_name": m.crash_fault_name(rec.ipsr),
    }


def _sd_info(p: bytes, status: int) -> dict:
    # A refusal has status 1 too, and its payload is a text. The library refuses a record of
    # another version; that "no card" comes with status 1 and a card with status 0 is looked
    # at here.
    sd = m.decode_sd_info(p)
    if sd.mounted != (status == 0):
        raise ProtocolError(f"SD info: the record says {'a card' if sd.mounted else 'no card'} and the reply has status {status}")
    return {
        "ver": m.SD_INFO_VERSION,
        "mounted": sd.mounted,
        "cid_valid": sd.cid_valid,
        "card_type": sd.card_type,
        "card_type_name": SD_CARD_TYPES[sd.card_type] if sd.card_type < len(SD_CARD_TYPES) else f"type_{sd.card_type}",
        "fat_type": sd.fat_type,
        "fat_type_name": "exFAT" if sd.fat_type == 64 else (f"FAT{sd.fat_type}" if sd.fat_type else "unknown"),
        "sectors": sd.sectors,
        "capacity_gb": int(sd.capacity_bytes / 1e7 + 0.5) / 100,
        "bytes_per_cluster": sd.bytes_per_cluster,
        "mid": sd.manufacturer_id,
        "pnm": "".join(c for c in sd.product_name if " " <= c < "\x7f").strip(),
    }


def decode_sd_info(resp) -> dict | None:
    """The card and its volume. A reply with status 1 (no card) still carries the record."""
    r = _as_response(resp)
    if not r or r["status"] not in (0, 1):
        return None
    return _once(r, _sd_info, lambda: _sd_info(r["payload"], r["status"]))[0]


def _sd_why(resp) -> str:
    r = _as_response(resp)
    if not r:
        return "the reply has no status byte"
    if r["status"] not in (0, 1):
        return f"the controller refused (status {r['status']})"
    return _once(r, _sd_info, lambda: _sd_info(r["payload"], r["status"]))[1]


decode_sd_info.why = _sd_why
