#!/usr/bin/env python3
"""test-rig-bringup.py: the G6 arena bring-up (rig/bringup/, `pixi run bringup`), with no hardware.

Run by `pixi run test` at the repository root (scripts/run-tests.py finds tests/test-*.py).
Standalone, no pytest. Needs Node.js (the root environment has it): the simulated controller
is the JavaScript one of G6 Studio (js/g6-studio-sim.js). NO SERIAL PORT IS OPENED.

What it pins:
  1. The catalog (checks.toml) is sound and covers what the plan asks for.
  2. rig/bringup/wire.py encodes and decodes exactly as the JavaScript wire modules do
     (tests/rig-bringup-wire-helper.js runs the real ones on the same bytes).
  3. A whole run against the simulated controller: results, exit status, report, record.
  4. The verdict of each built check when the controller reports a fault, and the cases a
     review found (2026-12-21): no command to firmware that lacks it, a panel that comes and
     goes, values that were never read, old temperatures, a display that is running.
  5. The link: a request with no reply stays in the trace, a late reply does not spoil the
     checks after it, and SerialLink against a stand-in for pyserial.
  6. The hardware record: a run keeps its own copy; the rig's record is replaced only by a
     complete run with no failure, of the same controller.
  7. The script opens no port by itself and imports no serial module.
"""
from __future__ import annotations

import builtins
import copy
import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRINGUP = ROOT / "rig" / "bringup"
sys.path.insert(0, str(BRINGUP))

import bringup  # noqa: E402
import checks  # noqa: E402
import link as link_mod  # noqa: E402
import report  # noqa: E402
import wire  # noqa: E402
from link import LinkError, SerialLink, SimLink  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, info: str = "") -> None:
    results.append((name, bool(ok), info))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'' if ok else ' -- ' + str(info)}")


# Requests that only read. 0xD0 with action 2 asks the panels for their identity.
# d2: the row setting. 80, 82, 8c: the list of the card and the bytes of a file. b0: the Qwiic bus scan.
READ_ONLY = {"c2", "cb", "d1", "1e", "de", "d4", "d8", "95", "9b", "ca", "d2", "80", "82", "8c", "b0"}


def snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def same(py, js, where: str, out: list[str]) -> None:
    """Every field the Python decoder gives must equal the JavaScript one (names in snake_case)."""
    if isinstance(py, dict):
        if not isinstance(js, dict):
            out.append(f"{where}: Python gives a record, JavaScript gives {js!r}")
            return
        js_by = {snake(k): v for k, v in js.items()}
        for k, v in py.items():
            if k not in js_by:
                out.append(f"{where}.{k}: not in the JavaScript record")
            else:
                same(v, js_by[k], f"{where}.{k}", out)
    elif isinstance(py, list):
        if not isinstance(js, list) or len(py) != len(js):
            out.append(f"{where}: {py!r} != {js!r}")
            return
        for i, (a, b) in enumerate(zip(py, js)):
            same(a, b, f"{where}[{i}]", out)
    elif isinstance(py, str) and isinstance(js, str):
        if py.lower() != js.lower():
            out.append(f"{where}: {py!r} != {js!r}")
    elif py != js:
        out.append(f"{where}: {py!r} != {js!r}")


def run_helper(node: str, sim_options: dict, steps: list[dict]) -> dict:
    proc = subprocess.run(
        [node, str(ROOT / "tests" / "rig-bringup-wire-helper.js")],
        input=json.dumps({"simOptions": sim_options, "steps": steps}),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError("the wire helper failed: " + proc.stderr.strip())
    return json.loads(proc.stdout)


def run_bringup(args: list[str], rigs_dir: Path) -> tuple[int, str, Path | None]:
    proc = subprocess.run(
        [sys.executable, str(BRINGUP / "bringup.py"), "--rigs-dir", str(rigs_dir), *args],
        capture_output=True,
        text=True,
        timeout=120,
        stdin=subprocess.DEVNULL,
    )
    m = re.search(r"^Report: (.+)$", proc.stdout, re.M)
    return proc.returncode, proc.stdout + proc.stderr, Path(m.group(1)).parent if m else None


def statuses(run_dir: Path) -> dict[str, str]:
    data = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8"))
    return {r["id"]: r["status"] for r in data["results"]}


class PatchLink:
    """A SimLink whose replies a test can change: {opcode: fn(payload) or fn(payload, link)}.

    dead: opcodes that get no reply (the request is not passed on).
    late: opcodes whose reply comes too late (the request is passed on, the reply is left on
          the line, and the caller sees a timeout).
    """

    name = "patched simulated controller"

    def __init__(self, inner: SimLink, patches: dict | None = None, dead: set | None = None, late: set | None = None, simulated: bool = True, raw: dict | None = None) -> None:
        self.inner = inner
        self.raw = raw or {}  # {opcode: fn(reply frame) -> reply frame}: for a wrong echo or a cut frame
        self.patches = patches or {}
        self.dead = dead or set()
        self.late = late or set()
        self.simulated = simulated
        self.sent: list[bytes] = []
        self.resyncs = 0

    def request(self, frame: bytes, timeout: float = 2.0) -> bytes:
        self.sent.append(bytes(frame))
        if frame[1] in self.dead:
            raise LinkError("no answer (test)")
        if frame[1] in self.late:
            self.inner._proc.stdin.write(bytes(frame))
            self.inner._proc.stdin.flush()
            raise LinkError("the answer came too late (test)")
        reply = bytearray(self.inner.request(frame, timeout))
        fn = self.patches.get(frame[1])
        if fn:
            payload = bytearray(reply[3:])
            if fn.__code__.co_argcount == 2:
                fn(payload, self)
            else:
                fn(payload)
            reply[3:] = payload
            reply[0] = len(reply) - 1  # a patch may make the payload shorter
        if frame[1] in self.raw:
            return bytes(self.raw[frame[1]](bytes(reply)))
        return bytes(reply)

    def resync(self) -> bool:
        self.resyncs += 1
        return self.inner.resync()

    def close(self) -> None:
        self.inner.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


ANSWERS = {"board": "10-10-v2", "rows": None, "panel_query": True}


def run_patched(cat: dict, patches: dict | None = None, dead: set | None = None, sim_options: dict | None = None, answers: dict | None = None, late: set | None = None):
    link = PatchLink(SimLink(sim_options or {"uniform": True}), patches, dead, late)
    try:
        ctx = checks.Context(link, answers or dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        link.close()
    return res, link, ctx


class ScriptLink:
    """A link that answers from a function: frame -> payload bytes (status 0)."""

    simulated = True
    name = "scripted"

    def __init__(self, answer) -> None:
        self.answer = answer

    def request(self, frame: bytes, timeout: float = 2.0) -> bytes:
        payload = bytes(self.answer(frame))
        return bytes([2 + len(payload), 0, frame[1]]) + payload

    def resync(self) -> bool:
        return True


def inventory_page(count: int, first: int, n: int, scan_id: int = 1) -> bytes:
    head = bytes([1, count, 0x0B, first, n]) + (0x0B0B0005).to_bytes(4, "little") + (81920).to_bytes(4, "little") + (1000).to_bytes(4, "little") + bytes([scan_id])
    return head + b"".join(bytes([3]) + (0x0B0B0005).to_bytes(4, "little") for _ in range(n))


class FakeSerialModule:
    """A stand-in for pyserial: Serial(port, ...) reads from `rx` and records what is written."""

    def __init__(self, rx: bytes = b"", fail_read: bool = False, fail_open: bool = False) -> None:
        self.rx = bytearray(rx)
        self.tx = bytearray()
        self.fail_read = fail_read
        self.fail_open = fail_open
        self.opened: list[str] = []
        self.closed = False

    def Serial(self, port, baud, timeout=0.0, write_timeout=0.0, exclusive=None):  # noqa: N802 (pyserial's name)
        if self.fail_open:
            raise OSError("port busy (test)")
        self.opened.append(port)
        self.exclusive = exclusive
        return self

    def write(self, data) -> int:
        self.tx += bytes(data)
        return len(data)

    def flush(self) -> None:
        pass

    def read(self, n: int = 1) -> bytes:
        if self.fail_read:
            raise OSError("device not configured (test)")
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    def reset_input_buffer(self) -> None:
        self.rx.clear()

    def close(self) -> None:
        self.closed = True


class NoTerminal:
    """Stands in for stdin: not a terminal, and nothing to read. The suite may be started
    from a terminal; no test may then ask a question (or list real ports) by accident."""

    def isatty(self) -> bool:
        return False

    def readline(self) -> str:
        return ""


def run_main(argv: list[str]) -> tuple[int, str]:
    """bringup.main() in this process, its output captured, with no terminal on stdin."""
    out = io.StringIO()
    real_stdin = sys.stdin
    sys.stdin = NoTerminal()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = bringup.main(argv)
    finally:
        sys.stdin = real_stdin
    return rc, out.getvalue()


def main() -> int:
    node = shutil.which("node")
    if not node:
        print("FAIL: Node.js is needed for this test (the simulated controller is JavaScript).")
        return 1

    # ── 1. the catalog ──
    print("== checks.toml")
    cat = checks.load_catalog()
    problems = checks.catalog_problems(cat)
    check("the catalog has no problems", not problems, "; ".join(problems))
    # The run plan (owner, 2026-12-21): 15 minutes, 25 with an AD3, each kit connected once.
    times = {(run, kit): checks.run_seconds(cat, run, kit)["total"] for run, kit in (("quick", "ad3"), ("quick", "plain"), ("extended", "ad3"))}
    check(
        "the standard run fits 15 minutes with either kit, and the extended run 25 minutes",
        times[("quick", "ad3")] <= 900 and times[("quick", "plain")] <= 900 and times[("extended", "ad3")] <= 1500 and cat["runs"]["quick"]["minutes"] == 15 and cat["runs"]["extended"]["minutes"] == 25,
        str(times),
    )
    slow = copy.deepcopy(cat)
    next(c for c in slow["checks"] if c["id"] == "everything")["quick_s"] += 300
    check("a plan that takes longer than its run is a catalog problem", any("more than its 15 minutes" in p for p in checks.catalog_problems(slow)))
    no_row = copy.deepcopy(cat)
    no_row["checks"][0]["run"] = None
    check("a check without a row in the plan is a catalog problem", any("[plan] needs a row" in p for p in checks.catalog_problems(no_row)))
    twice = copy.deepcopy(cat)
    twice["kits"][1]["connect"].append(["Digital IO 1", "Analog In 2", "x"])
    check("a kit that uses one connector twice is a catalog problem", sum("is connected 2 times" in p for p in checks.catalog_problems(twice)) == 2)
    check(
        "each kit reaches every connector of the controller once, in one setup",
        all(sorted(n for row in kit["connect"] for end in row[:2] for n in checks.CONNECTORS if n in end) == sorted(checks.CONNECTORS) for kit in cat["kits"]),
    )
    by_id = {c["id"]: c for c in cat["checks"]}
    check(
        "each part is measured alone first, then everything at once; the 10 minute run is on request",
        by_id["everything"]["run"] == "quick" and by_id["everything"]["quick_s"] == 120 and by_id["everything"]["extended_s"] == 300 and by_id["long-run"]["run"] == "special" and by_id["frame-timing"]["run"] == "quick",
    )
    check("no built check needs a cable yet", all(c["kit"] == "none" for c in cat["checks"] if c["built"]))
    clash = copy.deepcopy(cat)
    next(c for c in clash["checks"] if c["id"] == "stop")["drives"] = [["Analog Out", "Digital IO 1", "Digital IO 3"]]
    check(
        "a check that would make both ends of one cable outputs (kit without an AD3) is a catalog problem",
        any("stop: in the kit without an AD3, Digital IO 1 and Digital IO 3" in p for p in checks.catalog_problems(clash)),
        str(checks.catalog_problems(clash)),
    )
    pair = copy.deepcopy(cat)
    next(c for c in pair["checks"] if c["id"] == "everything")["drives"] = [["Digital IO 2", "Digital IO 3"]]
    check(
        "Digital IO 3 as an output makes Digital IO 4 one too: with Digital IO 2 driven that is a catalog problem",
        any("everything: in the kit without an AD3, Digital IO 2 and Digital IO 4" in p for p in checks.catalog_problems(pair)),
        str(checks.catalog_problems(pair)),
    )
    undeclared = copy.deepcopy(cat)
    next(c for c in undeclared["checks"] if c["id"] == "dio-34")["drives"] = None
    check("a check that uses the kit and does not say what it drives is a catalog problem", any("dio-34: a check that uses the kit needs `drives`" in p for p in checks.catalog_problems(undeclared)))
    rc, out = run_main(["--cabling"])
    check("--cabling shows both kits and the three run times, and opens nothing", rc == 0 and "With an AD3 (recommended)" in out and "Without an AD3" in out and out.count("Limit:") == 3 and "Digital IO 4" in out, out[:300])
    ids = [c["id"] for c in cat["checks"]]
    check("at least 55 checks", len(ids) >= 55, str(len(ids)))
    # What the bring-up must cover (the task of 2026-12-21): outputs, inputs, both modes,
    # range, Stop, panels, power and load, SD card, Analog In, Digital IO, the timing items.
    must = [
        "connect", "board", "features", "panels-present", "panel-identity", "panel-replies",
        "range", "mode-standard", "mode-2p", "stop", "frame-timing", "analog-noise", "frame-start",
        "frame-sequence", "analog-out", "analog-in", "analog-cal", "dio-12-out", "dio-12-in",
        "dio-34", "dio-34-pwm", "power-input", "controller-load", "sd-card", "qwiic",
        "triggered-table", "path-simple", "path-full", "hardware-record",
    ]  # fmt: skip
    missing = [m for m in must if m not in ids]
    check("every required function has a check", not missing, str(missing))
    fills = [c["id"] for c in cat["checks"] if c["fills_in"]]
    check(
        "calibration, the Triggered table and the fitted rows are marked as filling in for the page",
        {"analog-cal", "triggered-table", "active-rows"} <= set(fills),
        str(fills),
    )
    built = [c for c in cat["checks"] if c["built"]]
    check("the read-only checks of the first version are built", {"connect", "board", "features", "panels-present", "panel-identity"} <= {c["id"] for c in built})
    check("no built check stores anything on the arena", all(not c["writes"] for c in built))
    md = report.check_table_md(cat)
    rows = [ln for ln in md.splitlines() if re.match(r"\| \d+ \|", ln)]
    check("the review table has one row per check", len(rows) == len(ids), f"{len(rows)} rows, {len(ids)} checks")
    check("every table row has eleven cells, the time in the run among them", all(len(re.split(r"(?<!\\)\|", ln)) == 13 for ln in rows) and "Time in the run" in md)

    # ── 2. the Python wire against the JavaScript wire ──
    print("== wire.py against js/arena-wire-g6.js and js/g6-studio-wire.js")
    steps = [
        (wire.encode_get_controller_info(), "ArenaWireG6.decodeControllerInfo", wire.decode_controller_info),
        (wire.encode_get_firmware_version(), "ArenaWireG6.decodeFirmwareVersion", wire.decode_firmware_version),
        (wire.encode_get_panel_inventory(), "ArenaWireG6.decodePanelInventory", wire.decode_panel_inventory),
        (wire.encode_get_health(), "ArenaWireG6.decodeHealth", wire.decode_health),
        (wire.encode_get_panel_reply_stats(), "ArenaWireG6.decodePanelReplySummary", wire.decode_panel_reply_summary),
        (wire.encode_get_panel_tail(), "ArenaWireG6.decodePanelTailTable", wire.decode_panel_tail_table),
        (wire.encode_get_operating_mode(), "G6StudioWire.decodeOperatingMode", wire.decode_operating_mode),
        (wire.encode_get_metronome(), "G6StudioWire.decodeMetronome", wire.decode_metronome),
        (wire.encode_get_power_input(), "G6StudioWire.decodePowerInput", wire.decode_power_input),
        (wire.encode_get_panel_identity(), "G6StudioWire.decodeIdentitySummary", wire.decode_identity_summary),
        (wire.encode_start_identity_sweep(), "ArenaWireG6.decodePanelInventory", wire.decode_panel_inventory),
        (wire.encode_get_panel_identity(), "G6StudioWire.decodeIdentitySummary", wire.decode_identity_summary),
        (wire.encode_get_panel_identity(1), "G6StudioWire.decodePanelIdentity", wire.decode_panel_identity),
        (wire.encode_get_panel_identity(8), "G6StudioWire.decodePanelIdentity", wire.decode_panel_identity),
        (wire.encode_get_panel_identity(20), "G6StudioWire.decodePanelIdentity", wire.decode_panel_identity),
    ]
    job = [{"hex": f.hex(" "), "decoder": d, "advanceMs": 400} for f, d, _ in steps]
    helper = run_helper(node, {"absent": [8]}, job)
    for (frame, decoder, py_decode), reply in zip(steps, helper["replies"]):
        py = py_decode(bytes.fromhex(reply["hex"]))
        diffs: list[str] = []
        if py is None or reply["decoded"] is None:
            diffs.append(f"Python {'None' if py is None else 'record'}, JavaScript {'null' if reply['decoded'] is None else 'record'}")
        else:
            same(py, reply["decoded"], "reply", diffs)
        check(f"0x{frame[1]:02X} {decoder.split('.')[1]} decodes the same in Python", not diffs, "; ".join(diffs[:4]))
    # The row setting, the card and the Qwiic jack. The card is the page's simulated card.
    more = [
        (wire.encode_get_active_rows(), "ArenaWireG6.decodeActiveRows"),
        (wire.encode_get_file_count(), "ArenaWireG6.decodeFileCount"),
        (wire.encode_get_pattern_filename(2), "ArenaWireG6.decodePatternFilename"),
        (wire.encode_get_pattern_info(2), "ArenaWireG6.decodePatternInfo"),
        (wire.encode_get_pattern_info(2), "G6StudioWire.decodePatternInfoFlags"),
        (wire.encode_get_pattern_block(2, 16, 100), "ArenaWireG6.decodePatternBlock"),
        (wire.encode_get_i2c_scan(), "ArenaWireG6.decodeI2cScan"),
        (wire.encode_get_pattern_filename(99), "ArenaWireG6.decodePatternFilename"),
        (wire.encode_get_pattern_info(99), "ArenaWireG6.decodePatternInfo"),
    ]
    proc = subprocess.run(
        [node, str(ROOT / "tests" / "rig-bringup-wire-helper.js")],
        input=json.dumps({"simOptions": {"rows": 2, "buildRows": 4}, "defaultPatterns": True, "steps": [{"hex": f.hex(" "), "decoder": d} for f, d in more]}),
        capture_output=True,
        text=True,
        timeout=60,
    )
    check("the wire helper answers the card commands", proc.returncode == 0, proc.stderr[-300:])
    rep_ = [(bytes.fromhex(r["hex"]), r["decoded"]) for r in json.loads(proc.stdout)["replies"]] if proc.returncode == 0 else []
    if rep_:
        diffs = []
        rows_py = wire.decode_active_rows(rep_[0][0])
        same(rows_py, rep_[0][1], "active rows", diffs)
        check("0xD2 decodeActiveRows decodes the same in Python, and a stored count of 2 of 4 reads as stored", not diffs and rows_py == {"rows": 2, "build_rows": 4, "cols": 10, "source": 1, "source_name": "stored", "stored": True}, f"{diffs} {rows_py}")
        check("0x80 decodeFileCount decodes the same in Python", wire.decode_file_count(rep_[1][0]) == rep_[1][1] and rep_[1][1] > 0, str(rep_[1][1]))
        check("0x82 decodePatternFilename decodes the same in Python", wire.decode_pattern_filename(rep_[2][0]) == rep_[2][1] and rep_[2][1], str(rep_[2][1]))
        info_py = wire.decode_pattern_info(rep_[3][0])
        diffs = []
        same({k: v for k, v in info_py.items() if k not in ("stored_byte", "flags", "old_file")}, rep_[3][1], "pattern info", diffs)
        same({k: info_py[k] for k in ("stored_byte", "flags", "old_file")}, rep_[4][1], "pattern info flags", diffs)
        check("0x88 decodePatternInfo and decodePatternInfoFlags decode the same in Python", not diffs and info_py["file_size"] > 116 and info_py["stored_byte"] == rep_[3][1]["dutyCycle"], "; ".join(diffs))
        blk_py = wire.decode_pattern_block(rep_[5][0])
        blk_js = rep_[5][1]
        check(
            "0x8C decodePatternBlock decodes the same in Python: size, offset, generation, index and the bytes",
            blk_py is not None
            and (blk_py["file_size"], blk_py["offset"], blk_py["generation"], blk_py["index"], list(blk_py["data"])) == (blk_js["fileSize"], blk_js["offset"], blk_js["generation"], blk_js["index"], blk_js["data"])
            and (blk_py["offset"], blk_py["index"], len(blk_py["data"])) == (16, 2, 100)
            and blk_py["file_size"] == info_py["file_size"],
            str(blk_js)[:200],
        )
        check("0xB0 decodeI2cScan decodes the same in Python", wire.decode_i2c_scan(rep_[6][0]) == rep_[6][1]["addresses"] == [], str(rep_[6][1]))
        check("a refused card request decodes to nothing in both", wire.decode_pattern_filename(rep_[7][0]) is None and rep_[7][1] is None and wire.decode_pattern_info(rep_[8][0]) is None and rep_[8][1] is None)
    old_file = [wire.decode_pattern_info(bytes([14, 0, 0x88]) + bytes(11) + bytes([b]))["old_file"] for b in (6, 7)]
    check("a 12-byte pattern info (no flags byte): a stored byte above the largest range is an old file, as on the page", old_file == [False, True], str(old_file))
    check("a bus scan whose count does not fit its bytes decodes to nothing", wire.decode_i2c_scan(bytes([4, 0, 0xB0, 2, 0x39])) is None and wire.decode_i2c_scan(bytes([5, 0, 0xB0, 2, 0x39, 0x44])) == [0x39, 0x44])
    check("a row setting no controller reports decodes to nothing", wire.decode_active_rows(bytes([6, 0, 0xD2, 5, 4, 10, 1])) is None and wire.decode_active_rows(bytes([6, 0, 0xD2, 0, 4, 10, 1])) is None and wire.decode_active_rows(bytes([6, 0, 0xD2, 2, 4, 0, 1])) is None)
    for bad_args, what in (((0, 0), "index 0"), ((1, -1), "a negative offset"), ((1, 0, 185), "185 bytes")):
        try:
            wire.encode_get_pattern_block(*bad_args)
            ok = False
        except ValueError:
            ok = True
        check(f"a block request with {what} is refused before it is sent", ok)
    enc = helper["encoders"]
    pairs = {
        "controller_info": wire.encode_get_controller_info(),
        "firmware_version": wire.encode_get_firmware_version(),
        "panel_inventory": wire.encode_get_panel_inventory(),
        "panel_inventory_32": wire.encode_get_panel_inventory(32),
        "health": wire.encode_get_health(),
        "panel_reply_stats": wire.encode_get_panel_reply_stats(),
        "panel_tail": wire.encode_get_panel_tail(),
        "operating_mode": wire.encode_get_operating_mode(),
        "metronome": wire.encode_get_metronome(),
        "power_input": wire.encode_get_power_input(),
        "identity_sweep": wire.encode_start_identity_sweep(),
        "identity_summary": wire.encode_get_panel_identity(),
        "identity_5": wire.encode_get_panel_identity(5),
        "active_rows": wire.encode_get_active_rows(),
        "file_count": wire.encode_get_file_count(),
        "pattern_filename_3": wire.encode_get_pattern_filename(3),
        "pattern_info_3": wire.encode_get_pattern_info(3),
        "pattern_block": wire.encode_get_pattern_block(3, 70000, 100),
        "pattern_block_whole": wire.encode_get_pattern_block(3, 0),
        "i2c_scan": wire.encode_get_i2c_scan(),
    }
    wrong = [k for k, v in pairs.items() if v.hex(" ") != enc[k]]
    check("every request is the same bytes as the JavaScript encoder", not wrong and set(pairs) == set(enc), str(wrong))
    const = helper["constants"]
    diffs = []
    same(wire.MODES, const["modes"], "MODES", diffs)
    check("the mode table equals the page's", not diffs and len(wire.MODES) == len(const["modes"]), "; ".join(diffs))
    check("mode record version and the custom value equal the page's", wire.OPERATING_MODE_VERSION == const["modeVersion"] and wire.MODE_CUSTOM == const["modeCustom"])
    check(
        "the row source names, the block size and the largest range equal the page's",
        wire.ACTIVE_ROWS_SOURCE_NAMES == const["activeRowsSourceNames"] and wire.PATTERN_BLOCK_MAX == const["patternBlockMax"] and wire.RANGE_MAX == const["rangeMax"],
        f"{const['activeRowsSourceNames']} {const['patternBlockMax']} {const['rangeMax']}",
    )
    check("the board table equals the page's", {str(k): v for k, v in wire.BOARDS.items()} == const["boards"], str(const["boards"]))
    js_feature = {k.lower(): v for k, v in const["feature"].items()}
    off = {k: v for k, v in js_feature.items() if wire.FEATURE.get(k) != v}
    check("the feature bits equal the page's", not off, str(off))
    # The bits the page does not name, by number: from the firmware contract, section 1.
    check(
        "the feature bits the page does not name are the contract's, and no bit is used twice",
        {k: v for k, v in wire.FEATURE.items() if k not in js_feature}
        == {"ai_sampler": 2, "mode4_input": 4, "psram_range": 5, "panel_diag": 6, "ai_cal_short_span": 7, "boot_scan_flag": 12, "led_scan": 18, "panel_raw": 19}
        and sorted(wire.FEATURE.values()) == list(range(20))
        and set(wire.FEATURE_TEXT) == set(wire.FEATURE.values()),
        str({k: v for k, v in wire.FEATURE.items() if k not in js_feature}),
    )
    check("panel display and USB-C state names equal the page's", wire.PANEL_DISPLAY_NAMES == const["panelDisplayNames"] and wire.PD_STATE_NAMES == const["pdStateNames"])
    check("a cut reply decodes to nothing", wire.decode_response(bytes([5, 0, 0xC2])) is None and wire.decode_controller_info(bytes([2, 0, 0xC2])) is None)
    check("a refused reply gives its reason", wire.refusal_text(bytes([5, 1, 0x1D]) + b"no!") == "no!" and wire.decode_operating_mode(bytes([5, 1, 0x1D]) + b"no!") is None)

    # ── 3. whole runs against the simulated controller ──
    print("== pixi run bringup -- --sim")
    tmp = Path(tempfile.mkdtemp(prefix="bringup-test-"))
    try:
        rc, out, run_dir = run_bringup(["--sim", "--by", "tester"], tmp / "a")
        check("a default simulated run exits 0", rc == 0, out[-400:])
        st = statuses(run_dir) if run_dir else {}
        want = {
            "connect": "pass", "firmware": "pass", "features": "pass", "board": "pass", "mode-after-boot": "pass",
            "panels-present": "pass", "panel-identity": "pass", "panels-same": "check", "panel-replies": "not_run",
            "panel-temperature": "pass", "metronome-rest": "pass", "power-input": "pass", "controller-load": "pass",
            "hardware-record": "pass", "active-rows": "pass", "sd-demo-patterns": "pass", "qwiic": "pass",
        }  # fmt: skip
        check("every built check has the expected result (the simulated arena has two panel versions, and its card holds the test patterns)", st == want, str({k: v for k, v in st.items() if want.get(k) != v}))
        if run_dir:
            html_text = (run_dir / "report.html").read_text(encoding="utf-8")
            check("the report starts with the checklist", 0 < html_text.find('id="checklist"') < html_text.find('id="detail"'))
            check("the report says the run was simulated", "Simulated controller." in html_text)
            check("the report names every built function", all(c["function"] in html_text for c in built))
            check("the report teaches: what it is, what proves it, what it means", all(h in html_text for h in ("What it is", "What proves it", "What the result means")))
            check("the report lists the planned checks", 'id="planned"' in html_text and "Analog In calibration" in html_text)
            check("the report holds the wire trace", "01 c2" in html_text)
            data_trace = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8"))["trace"]
            lines = (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
            check("every command is also in trace.jsonl, written as it was sent", len(lines) == 2 * len(data_trace) and json.loads(lines[0])["tx"] == "01 c2", f"{len(lines)} lines")
            data = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8"))
            check(
                "bringup.json names its run (the folder, as the hardware record does) and says how the run went",
                data["meta"]["run"] == run_dir.name and data["meta"]["outcome"] == {"exit_status": rc, "fault": "", "stopped_early": False, "record_asked": False, "record_replaced": False},
                f"{data['meta'].get('run')} {data['meta'].get('outcome')}",
            )
            sent = [t["tx"].split() for t in data["trace"]]
            bad = [" ".join(s) for s in sent if s[1] not in READ_ONLY and s != ["02", "d0", "02"]]
            check("the run sent only read requests", not bad and len(sent) > 20, str(bad))
            blocks = [t for t in data["trace"] if t["what"] == "pattern block"]
            check(
                "the blocks of the card read are in the trace, each with its header and the count of its bytes, not the bytes",
                len(blocks) > 1000 and all(t.get("many") and not t.get("error") and len(t["rx"]) < 100 for t in blocks) and sum("and 184 more bytes" in t["rx"] for t in blocks) > 1000,
                f"{len(blocks)} {blocks[0]['rx'] if blocks else ''}",
            )
            check("the report shows a run of block requests as one line and stays small", "more requests of this kind" in html_text and len(html_text) < 250_000, str(len(html_text)))
            check("the hardware record says how many rows the run judged against, and that the scan found them", "rows_fitted: 2" in (run_dir / "hardware.yaml").read_text(encoding="utf-8") and "rows_fitted_from: scan" in (run_dir / "hardware.yaml").read_text(encoding="utf-8"))
            yaml_text = (run_dir / "hardware.yaml").read_text(encoding="utf-8")
            check("the hardware record names the board and is marked simulated", 'board: "10-10 v2"' in yaml_text and "simulated: true" in yaml_text, yaml_text[:300])
            check("the hardware record lists 20 panels with a chip id", yaml_text.count("chip_id:") == 20 and "panels_missing: []" in yaml_text)
            check("a simulated run does not write a rig's own record", not (tmp / "a" / "simulated-rig" / "hardware.yaml").exists())
            keys = report.read_record_keys(yaml_text)
            check("the record carries its kind, its schema, its run and the controller id", {k: v for k, v in keys.items() if k != "run_utc"} == {"kind": report.RECORD_KIND, "schema": report.RECORD_SCHEMA, "controller_id": "04:E9:E5:51:10:10", "run": run_dir.name} and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", keys["run_utc"] or "") is not None and f'run: "{run_dir.name}"' in yaml_text and "complete: true" in yaml_text, str(keys))

        rc, out, run_dir = run_bringup(["--sim", "--sim-options", '{"uniform": true, "absent": [7]}'], tmp / "b")
        st = statuses(run_dir) if run_dir else {}
        check("a missing panel fails the run and is named", rc == 1 and st.get("panels-present") == "fail" and "position: 7" in out, out[-300:])
        check("a uniform arena passes 'same on every panel'", st.get("panels-same") == "pass")

        rc, out, run_dir = run_bringup(["--sim", "--sim-options", '{"features": 16383}'], tmp / "c")
        st = statuses(run_dir) if run_dir else {}
        check(
            "firmware without the range byte and the modes: the feature check fails, the new checks are not run",
            rc == 1 and st.get("features") == "fail" and all(st.get(k) == "not_run" for k in ("board", "mode-after-boot", "metronome-rest", "power-input")),
            str(st),
        )
        data = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8")) if run_dir else {"trace": []}
        new_cmds = [t["tx"] for t in data["trace"] if t["tx"].split()[1] in ("1e", "95", "9b")]
        check("no command is sent to firmware that does not have it", not new_cmds, str(new_cmds))

        rc, out, run_dir = run_bringup(["--sim", "--board", "10-14"], tmp / "d")
        check("a build for another board than the one named fails", rc == 1 and statuses(run_dir).get("board") == "fail", out[-300:])
        rc, out, run_dir = run_bringup(["--sim", "--board", "10-14", "--sim-options", '{"boardId": 3}'], tmp / "e")
        check("a 10-14 build on a rig named 10-14 passes", statuses(run_dir).get("board") == "pass", out[-300:])
        rc, out, run_dir = run_bringup(["--sim", "--sim-options", '{"boardId": 1}'], tmp / "f")
        check("a board this bring-up does not support fails", statuses(run_dir).get("board") == "fail", out[-300:])

        rc, out, _ = run_bringup([], tmp / "g")
        check("without --sim or --port the script stops and opens nothing", rc == 2 and "--port" in out and not (tmp / "g").exists(), out)
        rc, out, _ = run_bringup(["--sim", "--port", "x"], tmp / "g")
        check("--sim with --port is refused", rc == 2)
        rc, out, _ = run_bringup(["--list"], tmp / "g")
        check("--list prints the checks", rc == 0 and "planned" in out and "built" in out)
        rc, out, _ = run_bringup(["--list", "--markdown"], tmp / "g")
        check("--list --markdown prints the review table", rc == 0 and out.startswith("| # | Function |"))
        rc, out, _ = run_bringup(["--help"], tmp / "g")
        check("--help works", rc == 0 and "--sim" in out and "--panel-query" in out)
        rc, out, _ = run_bringup(["--sim", "--rows", "0"], tmp / "g")
        check("--rows 0 is refused before anything runs", rc == 2 and not (tmp / "g").exists(), out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # ── 4. the verdict of each check when the controller reports a fault ──
    print("== verdicts")

    # The whole runs above used the real interval and tolerance of the metronome check. The
    # many runs below use a short interval, so the tolerance is wide; the rate cases pin it.
    checks.RATE_INTERVAL_S, checks.RATE_TOLERANCE = 0.25, 0.25

    def verdict(cid: str, **kw) -> str:
        res, _link, _ctx = run_patched(cat, **kw)
        return res[cid].status

    res, link, _ = run_patched(cat)
    check("a uniform simulated arena: nothing fails", all(r.status != "fail" for r in res.values()), str({k: r.summary for k, r in res.items() if r.status == "fail"}))

    def set_byte(at: int, value: int):
        def fn(p: bytearray) -> None:
            p[at] = value

        return fn

    def or_byte(at: int, bits: int):
        def fn(p: bytearray) -> None:
            p[at] |= bits

        return fn

    res, link, _ = run_patched(cat, patches={0x1E: or_byte(7, 0x01)})
    check(
        "a running display: the identity sweep is not sent and the check is NOT RUN",
        res["panel-identity"].status == "not_run" and res["panels-same"].status == "not_run" and bytes([2, 0xD0, 2]) not in link.sent,
        res["panel-identity"].summary,
    )
    check("a mode record of version 1 fails", verdict("mode-after-boot", patches={0x1E: set_byte(0, 1)}) == "fail")
    check("a mode that reads custom is CHECK", verdict("mode-after-boot", patches={0x1E: set_byte(1, 0xFF)}) == "check")
    check("a refresh rate that is not the mode's fails", verdict("mode-after-boot", patches={0x1E: set_byte(4, 200)}) == "fail")
    check("a pair count below half the positions fails", verdict("mode-after-boot", patches={0x1E: set_byte(12, 4)}) == "fail")
    check("a pair count above the positions fails", verdict("mode-after-boot", patches={0x1E: set_byte(12, 21)}) == "fail")
    # The firmware counts pairs from the positions it drives, not from the panels that answer.
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "absent": [7, 12]}, patches={0x1E: set_byte(12, 10)})
    check(
        "two panels missing: the mode record still passes, the panels check fails",
        res["mode-after-boot"].status == "pass" and res["panels-present"].status == "fail",
        res["mode-after-boot"].summary,
    )
    res, link, _ = run_patched(cat, answers={"board": None, "rows": None, "panel_query": True})
    check(
        "no board named is CHECK, and then no panel query is sent",
        res["board"].status == "check" and res["panel-identity"].status == "not_run" and bytes([2, 0xD0, 2]) not in link.sent,
        res["panel-identity"].summary,
    )
    res, link, _ = run_patched(cat, dead={0x1E})
    check(
        "a mode record that does not come: the board check fails, and no panel query is sent",
        res["board"].status == "fail" and res["panel-identity"].status == "not_run" and bytes([2, 0xD0, 2]) not in link.sent,
        res["panel-identity"].summary,
    )
    res, link, _ = run_patched(cat, sim_options={"uniform": True, "features": 16383})
    check(
        "firmware that cannot report its board: no panel query is sent",
        res["board"].status == "not_run" and res["panel-identity"].status == "not_run" and bytes([2, 0xD0, 2]) not in link.sent,
        res["panel-identity"].summary,
    )
    check("a firmware built from changed code is CHECK", verdict("firmware", patches={0xCB: or_byte(3, 0x01)}) == "check")
    # The metronome verdict is about the time between its two readings. What the counters
    # held before is CHECK (the panel scan and the identity query can add to them).
    def on_second(fn):
        def patch(p: bytearray, link) -> None:
            if sum(1 for f in link.sent if f[1] == 0x95) >= 2:
                fn(p)

        return patch

    def add32(at: int, n: int):
        def fn(p: bytearray) -> None:
            p[at : at + 4] = ((int.from_bytes(p[at : at + 4], "little") + n) & 0xFFFFFFFF).to_bytes(4, "little")

        return fn

    res, _, _ = run_patched(cat, patches={0x95: set_byte(7, 1)})
    check("a lost tick from before the measurement is CHECK and is named", res["metronome-rest"].status == "check" and "1 lost ticks" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    check("a lost tick during the measurement fails", verdict("metronome-rest", patches={0x95: on_second(set_byte(7, 1))}) == "fail")
    check("a missed conversion from before the measurement is CHECK", verdict("metronome-rest", patches={0x95: set_byte(36, 1)}) == "check")
    check("a missed conversion during the measurement fails", verdict("metronome-rest", patches={0x95: on_second(add32(36, 1))}) == "fail")
    check("a tick interrupt of 40 us at 8 kHz is CHECK (it is the longest since start-up)", verdict("metronome-rest", patches={0x95: set_byte(48, 40)}) == "check")
    res, _, _ = run_patched(cat, patches={0x95: on_second(set_byte(48, 50))})
    check("a tick interrupt that grows past the limit during the measurement fails", res["metronome-rest"].status == "fail" and "50 us" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    res, _, _ = run_patched(cat, patches={0x95: on_second(add32(12, 100))})
    check("frames counted while 'no frames are being sent' fail", res["metronome-rest"].status == "fail" and "100 frames" in res["metronome-rest"].summary, res["metronome-rest"].summary)

    def all_held_after_many_good(p: bytearray, link) -> None:
        second = sum(1 for f in link.sent if f[1] == 0x95) >= 2
        add32(40, 1_000_000)(p)  # a million good samples before the measurement
        if second:
            n = int.from_bytes(p[40:44], "little") - 1_000_000
            p[44:48] = n.to_bytes(4, "little")  # every sample so far held; the first reading has none

    res, _, _ = run_patched(cat, patches={0x95: all_held_after_many_good})
    check("samples held during the measurement fail, however many good ones came before", res["metronome-rest"].status == "fail" and "held" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    wrap = {}

    def near_the_top(p: bytearray) -> None:
        for at in (8, 40):  # ticks and samples: the first reading sits just below 2^32
            base = wrap.setdefault(at, int.from_bytes(p[at : at + 4], "little"))
            add32(at, 0xFFFFFFFF - 50 - base)(p)

    res, _, _ = run_patched(cat, patches={0x95: near_the_top})
    check("counters that wrap past 2^32 between the readings still give the right rates", res["metronome-rest"].status == "pass", res["metronome-rest"].summary)
    res, _, _ = run_patched(cat, patches={0x95: or_byte(1, 0x01)})
    check("metronome: frames are being sent, so the check is NOT RUN", res["metronome-rest"].status == "not_run", res["metronome-rest"].summary)

    def frozen(at: int):
        def fn(p: bytearray) -> None:
            p[at : at + 4] = (5000).to_bytes(4, "little")

        return fn

    res, _, _ = run_patched(cat, patches={0x95: frozen(8)})
    check("metronome: ticks that do not advance fail", res["metronome-rest"].status == "fail" and "ticks per second" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    res, _, _ = run_patched(cat, patches={0x95: frozen(40)})
    check("metronome: samples that do not advance fail", res["metronome-rest"].status == "fail" and "samples per second" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    check("a power-good drop fails", verdict("power-input", patches={0x9B: set_byte(22, 1)}) == "fail")

    def no_contract(p: bytearray) -> None:
        p[1] &= ~0x10

    check("no USB-C contract is CHECK", verdict("power-input", patches={0x9B: no_contract}) == "check")

    def stale_current(p: bytearray) -> None:
        p[1] &= ~0x04

    res, _, _ = run_patched(cat, patches={0x9B: stale_current})
    check("a supply current with no fresh reading is CHECK and is not quoted", res["power-input"].status == "check" and "mA" not in res["power-input"].summary, res["power-input"].summary)

    def hot_panel(p: bytearray) -> None:
        p[4 + 4 * 2] = 900 & 0xFF  # panel 3: 90.0 C
        p[5 + 4 * 2] = 900 >> 8

    check("a panel at 90 C fails", verdict("panel-temperature", patches={0xD8: hot_panel}) == "fail")

    def old_ages(panels):
        def fn(p: bytearray) -> None:
            for k in panels:
                if p[7 + 4 * k] != 0xFF:
                    p[7 + 4 * k] = 254  # 25.4 s: "this old or older"

        return fn

    res, _, _ = run_patched(cat, patches={0xD8: old_ages(range(20))})
    check("temperatures of unknown age are not judged (NOT RUN)", res["panel-temperature"].status == "not_run", res["panel-temperature"].summary)
    def short_table(p: bytearray) -> None:
        del p[8:]  # one row: panel 1 only
        p[3] = 1

    res, _, _ = run_patched(cat, patches={0xD8: short_table})
    check("a temperature table that leaves panels out is not a pass", res["panel-temperature"].status == "check" and "panel: 2," in res["panel-temperature"].summary, res["panel-temperature"].summary)
    res, _, _ = run_patched(cat, patches={0xD8: old_ages([4])})
    check("one old temperature is CHECK and names the panel", res["panel-temperature"].status == "check" and "panel: 5" in res["panel-temperature"].summary, res["panel-temperature"].summary)

    def bad_replies(p: bytearray) -> None:
        p[4] = 100  # checked
        p[8] = 97  # good
        p[16] = 3  # none
        p[69 + 2 * 4] = 3  # panel 5

    res, _, _ = run_patched(cat, patches={0xD4: bad_replies})
    check("bad panel replies fail and name the panel", res["panel-replies"].status == "fail" and "panel: 5" in res["panel-replies"].summary, res["panel-replies"].summary)

    def good_replies(p: bytearray) -> None:
        p[4] = 100
        p[8] = 100

    check("checked replies with none bad pass", verdict("panel-replies", patches={0xD4: good_replies}) == "pass")
    check("a load of 95 % fails", verdict("controller-load", patches={0xCA: lambda p: p.__setitem__(slice(114, 116), (950).to_bytes(2, "little"))}) == "fail")
    check("a load of exactly 90 % fails (the limit is below 90 %)", verdict("controller-load", patches={0xCA: lambda p: p.__setitem__(slice(114, 116), (900).to_bytes(2, "little"))}) == "fail")
    res, link, ctx = run_patched(cat, dead={0xD8})
    check("a command with no answer fails that check, and the run goes on", res["panel-temperature"].status == "fail" and res["controller-load"].status == "pass", res["panel-temperature"].summary)
    lost = [t for t in ctx.trace if t["tx"] == "01 d8"]
    check("a request with no reply stays in the trace, with the reason", len(lost) == 1 and lost[0]["rx"] == "" and "no answer" in lost[0].get("error", ""), str(lost))
    check("the report shows a request with no reply", "(no reply)" in report.build_html({"rig": "r", "by": "b", "when": "w", "link": "l", "simulated": True, "board": None, "rows": None, "have": [], "script": "s"}, cat, res, ctx.trace))
    with tempfile.TemporaryDirectory(prefix="bringup-trace-") as tdir:
        seen = {}

        def answer(frame: bytes) -> bytes:  # runs while the request is "on the wire"
            seen["during"] = (Path(tdir) / "trace.jsonl").read_text(encoding="utf-8")
            return bytes([1, 0x80])

        with open(Path(tdir) / "trace.jsonl", "w", encoding="utf-8") as fh:
            c = checks.Context(ScriptLink(answer), {})
            c.trace_file = fh
            c.ask(wire.encode_get_controller_info(), "controller info")
        after_lines = (Path(tdir) / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        check(
            "a request is in trace.jsonl before its reply comes, and the reply follows with the same number",
            '"tx": "01 c2"' in seen.get("during", "") and len(after_lines) == 2 and json.loads(after_lines[1])["n"] == json.loads(after_lines[0])["n"] and json.loads(after_lines[1])["rx"],
            str(after_lines),
        )
    res, link, _ = run_patched(cat, late={0xD8})
    after = {k: res[k].status for k in ("metronome-rest", "power-input", "controller-load")}
    check(
        "a reply that comes too late fails its own check only: the link finds the frame boundary again",
        res["panel-temperature"].status == "fail" and set(after.values()) == {"pass"} and link.resyncs == 1,
        str(after),
    )

    # ── 4b. the cases of the review of 2026-12-21 ──
    print("== review cases")

    def no_health(p: bytearray) -> None:
        p[1] &= ~wire.CAP_HEALTH

    res, link, _ = run_patched(cat, patches={0xC2: no_health})
    sent_ops = {f[1] for f in link.sent}
    check(
        "firmware without the health record: 0xCB and 0xCA are never sent, and the firmware check fails",
        0xCB not in sent_ops and 0xCA not in sent_ops and res["connect"].status == "pass" and res["firmware"].status == "fail" and res["controller-load"].status == "not_run",
        str({k: r.status for k, r in res.items()}),
    )
    res, link, ctx = run_patched(cat, answers={"board": "10-10-v2", "rows": None, "panel_query": False})
    check(
        "the panel query is not sent unless the tester allows it",
        res["panel-identity"].status == "not_run" and bytes([2, 0xD0, 2]) not in link.sent and "PE04" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def vanish_after_sweep(p: bytearray, link) -> None:
        if bytes([2, 0xD0, 2]) in link.sent:
            p[18 + 5 * 6] = 1  # panel 7: absent in the scan of the sweep
            p[19 + 5 * 6 : 23 + 5 * 6] = bytes(4)

    res, _, ctx = run_patched(cat, patches={0xD1: vanish_after_sweep, 0xD0: vanish_after_sweep})
    check(
        "a panel that answers at start-up and not in the sweep's scan fails Panel identity",
        res["panels-present"].status == "pass" and res["panel-identity"].status == "fail" and "panel 7" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def fingerprints_failed(p: bytearray) -> None:
        for k in range(p[4]):
            p[18 + 5 * k] = 6  # fw_failed
            p[19 + 5 * k : 23 + 5 * k] = bytes(4)

    res, _, ctx = run_patched(cat, patches={0xD1: fingerprints_failed, 0xD0: fingerprints_failed})
    rec = report.hardware_record({"rig": "r", "by": "b", "when": "w", "simulated": True}, ctx.state)
    check(
        "failed fingerprints do not count as the same firmware; the record holds no value for them and is not complete",
        res["panels-same"].status == "check"
        and "panel firmware" in res["panels-same"].summary
        and all(pn["firmware"] is None and pn["firmware_state"] == "fw_failed" for pn in rec["panels"])
        and rec["complete"] is False,
        res["panels-same"].summary,
    )

    def one_stale(p: bytearray, link) -> None:
        if len(p) == 62 and link.sent[-1][2] == 7:
            p[0] |= 0x40  # the firmware's stale flag: the panel was written to after the sweep

    res, _, ctx = run_patched(cat, patches={0xDE: one_stale})
    check(
        "a panel whose record is marked stale (written to after the sweep): identity fails, names another program, keeps panels 1 to 6, and 'same on every panel' does not pass",
        res["panel-identity"].status == "fail" and "marked stale" in res["panel-identity"].summary and "Another program" in res["panel-identity"].summary
        and sorted(ctx.state.get("identity", {})) == [1, 2, 3, 4, 5, 6] and "Not asked: panel 8, 9" in res["panel-identity"].summary and res["panels-same"].status != "pass" and not report.record_complete(ctx.state),
        f"{res['panel-identity'].summary} / {res['panels-same'].status} {sorted(ctx.state.get('identity', {}))}",
    )
    first_answer = {}

    def all_the_same_chip(p: bytearray) -> None:
        if len(p) == 62:
            p[2:] = first_answer.setdefault("p", bytes(p[2:]))

    res, _, ctx = run_patched(cat, patches={0xDE: all_the_same_chip})
    check(
        "twenty panels with one chip id fail Panel identity",
        res["panel-identity"].status == "fail" and "chip id" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )
    res, link, _ = run_patched(cat, answers={"board": "10-14", "rows": None, "panel_query": True})
    check(
        "after a failed board check no panel query is sent",
        res["board"].status == "fail" and res["panel-identity"].status == "not_run" and bytes([2, 0xD0, 2]) not in link.sent,
        res["panel-identity"].summary,
    )

    def no_inventory_bit(p: bytearray) -> None:
        p[9] &= ~0x01

    res, link, _ = run_patched(cat, patches={0xC2: no_inventory_bit})
    check(
        "firmware with the identity bit but without the inventory bit: 0xD1 and the sweep are never sent",
        res["panel-identity"].status == "not_run" and not {0xD0, 0xD1} & {f[1] for f in link.sent},
        str({k: r.status for k, r in res.items()}),
    )
    # ── the firmware of 2026-12-30: a command the build lacks lights the error sign and ends a display ──
    read_ops = {int(x, 16) for x in READ_ONLY} | {0xD0}
    res_all, link, ctx_all = run_patched(cat)
    sent_ops = {f[1] for f in link.sent}
    check("a whole run sends only the read commands of the built checks", sent_ops <= read_ops, str(sorted(hex(o) for o in sent_ops - read_ops)))
    sweeps = [bytes(f) for f in link.sent if f[1] == 0xD0]
    check("the one panel command of a run is one identity sweep (0xD0, action 2)", sweeps == [bytes([2, 0xD0, 2])], str(sweeps))
    all_bits = ctx_all.state["info"]["feature_bits"]
    gated = {
        0: {0xD0, 0xD1, 0xDE},  # no inventory: no sweep either
        3: {0xD4, 0xD5},
        8: {0xD8},
        11: {0xD0, 0xDE},
        15: {0x1D, 0x1E, 0x94, 0x95, 0x97},
        16: {0x9A, 0x9B},
        1: {0xB0},
        13: {0x80, 0x82, 0x8C},
    }
    for bit, ops in gated.items():
        res, link, ctx = run_patched(cat, sim_options={"uniform": True, "features": all_bits & ~(1 << bit)})
        got = {f[1] for f in link.sent} & ops
        check(
            f"feature bit {bit} clear: the run connects, none of that bit's commands is sent, the others still are",
            res["connect"].status == "pass" and not wire.has_feature(ctx.state["info"], bit) and not got and {0xD4, 0xD8, 0x1E, 0x95, 0x9B} - ops <= {f[1] for f in link.sent},
            f"connect {res['connect'].status}; sent of the bit: {sorted(hex(o) for o in got)}; all sent: {sorted(hex(o) for o in {f[1] for f in link.sent})}",
        )

    def bare(p: bytearray) -> None:  # no capability, no feature
        p[1] = 0
        p[9:13] = bytes(4)

    res, link, ctx = run_patched(cat, patches={0xC2: bare})
    check(
        "firmware with no feature and no health record: the run connects and sends one command, the info request",
        res["connect"].status == "pass" and ctx.state["info"]["feature_bits"] == 0 and [bytes(f) for f in link.sent] == [wire.encode_get_controller_info()],
        f"connect {res['connect'].status}: {res['connect'].summary}; sent {[bytes(f).hex() for f in link.sent]}",
    )
    check(
        "feature bit 17 (a larger pattern is played) is known and listed",
        wire.FEATURE["larger_pattern"] == 17 and any(r[0] == "17" and r[2] == "yes" for r in res_all["features"].table["rows"]) and not any("does not know" in n for n in res_all["features"].notes),
        str(res_all["features"].notes),
    )
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "features": all_bits & ~(1 << 17)})
    check("firmware without bit 17 lists it as not present and still passes the feature check", res["features"].status == "pass" and any(r[0] == "17" and r[2] == "no" for r in res["features"].table["rows"]))
    # Rows with no panel (rule of the page, js/g6-studio-core.js emptyRowsText): by position.
    # The bench controller of 2026-12-30: set to drive 4 rows, panels in rows 1 and 2.
    four = {"uniform": True, "rows": 4}
    res, _, _ = run_patched(cat, sim_options={**four, "absent": list(range(21, 41))})
    s_ = res["panels-present"].summary
    a_ = res["active-rows"].summary
    check(
        "rows 3 and 4 empty of 4: the run finds 2 rows. Panels present passes on those, and Arena shape is the one CHECK: it names the rows, the setting and the power caveat",
        res["panels-present"].status == "pass"
        and "All 20 panels of the 2 rows with panels answered" in s_
        and "see Arena shape" in s_
        and res["active-rows"].status == "check"
        and all(x in a_ for x in ("Panels answer in rows 1 and 2", "set to drive 4 rows", "treats the arena as 2 rows", "the 20 empty positions are not counted as faults", "Set the controller to drive 2 rows", "Arena Studio", "If rows 3 and 4 are fitted, they have no power")),
        f"{s_} / {a_}",
    )
    res, _, _ = run_patched(cat, sim_options={**four, "absent": list(range(21, 41))}, answers={**ANSWERS, "rows": 3})
    s_ = res["panels-present"].summary
    check("the tester names 3 rows and 2 answer: the mismatch fails, the rows are named, the setting is not", res["panels-present"].status == "fail" and "You named 3 rows" in s_ and "row 3 and 4" in s_ and "set to drive" not in s_, s_)
    a_ = res["active-rows"].summary
    check("the same in Arena shape: fail, row 3 is the one to look at", res["active-rows"].status == "fail" and "You named 3 rows, and panels answer in 2" in a_ and "No panel answers in row 3:" in a_, a_)
    res, _, _ = run_patched(cat, sim_options={**four, "absent": list(range(21, 41)) + [5]})
    s_ = res["panels-present"].summary
    check(
        "empty last rows and one more missing panel: the missing panel is the one fault, and the empty rows are not listed with it",
        res["panels-present"].status == "fail" and "19 of the 20 panels of the 2 rows with panels answered" in s_ and "No panel at position: 5." in s_ and "21" not in s_ and res["active-rows"].status == "check",
        s_,
    )
    res, _, _ = run_patched(cat, sim_options={**four, "absent": list(range(11, 21))})
    s_ = res["panels-present"].summary
    check("an empty row in the middle is named, with no setting advice", res["panels-present"].status == "fail" and "row 2" in s_ and "set to drive" not in s_, s_)
    a_ = res["active-rows"].summary
    check("an empty row before a row with panels is a fault in Arena shape, not a shape", res["active-rows"].status == "fail" and "No panel answers in row 2, and a later row has panels" in a_, a_)
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "absent": list(range(1, 11))})
    s_ = res["panels-present"].summary
    check("an empty first row of 2 is named, with no setting advice", "row 1" in s_ and "set to drive" not in s_, s_)
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "absent": list(range(1, 21, 2))})
    s_ = res["panels-present"].summary
    check("ten scattered missing panels of 20 are not a row", res["panels-present"].status == "fail" and "No panel answers in row" not in s_, s_)
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "absent": list(range(1, 21))})
    check("an arena where nothing answers is not a row problem", "No panel answers in row" not in res["panels-present"].summary, res["panels-present"].summary)
    # The rule itself, without the simulator.
    inv40 = {"entries": [{"panel": i, "status": 4 if i <= 20 else 1} for i in range(1, 41)]}
    t_ = checks._empty_rows_text(inv40, 4, 10, 3)
    check("the tester says 3 rows are fitted and 2 answer: the rows are named, the setting is not", "row 3 and 4" in t_ and "Check the power" in t_ and "set to drive" not in t_, t_)
    check("the tester says 2 rows are fitted and 2 answer: the setting is named", "set to drive 2" in checks._empty_rows_text(inv40, 4, 10, 2))
    odd = {"entries": [{"panel": i, "status": 4 if i <= 20 else 7} for i in range(1, 41)]}
    check("a status this script does not know is not an empty position", checks._empty_rows(odd, 4, 10) == [])
    check("an inventory of another size is not judged", checks._empty_rows(inv40, 2, 10) == [] and checks._empty_rows(inv40, 0, 10) == [])
    res, _, _ = run_patched(cat, sim_options={**four, "absent": list(range(21, 41))}, patches={0xCB: set_byte(0, 1)})
    check("firmware that does not report the rows in use gets no hint about rows", "No panel answers in row" not in res["panels-present"].summary, res["panels-present"].summary)

    res, _, _ = run_patched(cat, patches={0xCB: set_byte(1, 4)})
    check("rows in use that do not fit the inventory fail Panels present", res["panels-present"].status == "fail" and "4 rows" in res["panels-present"].summary, res["panels-present"].summary)

    def summary_says_none(p: bytearray) -> None:
        if len(p) == 10:
            p[3] = 0

    res, _, ctx = run_patched(cat, patches={0xDE: summary_says_none})
    check(
        "a sweep summary that says no panel was read against 20 answers fails Panel identity",
        res["panel-identity"].status == "fail" and "must agree" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def fingerprints_not_valid(p: bytearray) -> None:
        p[2] &= ~wire.INVENTORY_FLAGS["fp_valid"]

    res, _, ctx = run_patched(cat, patches={0xD1: fingerprints_not_valid, 0xD0: fingerprints_not_valid})
    check(
        "fingerprints that the controller does not mark valid are not values",
        res["panels-same"].status == "check" and not report.record_complete(ctx.state) and "0B0B0005" not in report.hardware_yaml({"rig": "r", "by": "b", "when": "w", "simulated": True}, ctx.state).split("panels:")[-1],
        res["panels-same"].summary,
    )

    def no_commit(p: bytearray) -> None:
        p[4:12] = b" " * 8

    res, _, ctx = run_patched(cat, patches={0xCB: no_commit})
    check("a build that does not name its commit fails, and the record is not complete", res["firmware"].status == "fail" and not report.record_complete(ctx.state), res["firmware"].summary)
    res, _, ctx = run_patched(cat, dead={0xCA})
    check(
        "a health record that the firmware lists but does not give: Panel identity fails (a restart cannot be ruled out)",
        res["panel-identity"].status == "fail" and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def restarted(p: bytearray, link) -> None:
        if bytes([2, 0xD0, 2]) in link.sent:
            p[2:6] = bytes(4)  # up for 0 ms: the controller started again

    res, _, ctx = run_patched(cat, patches={0xCA: restarted})
    check(
        "a controller that restarts during the panel scan fails Panel identity",
        res["panel-identity"].status == "fail" and "restarted" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def still_fingerprinting(p: bytearray) -> None:
        p[2] |= wire.INVENTORY_FLAGS["fp_in_progress"]

    t_wait = time.monotonic()
    res, _, _ = run_patched(cat, patches={0xD1: still_fingerprinting, 0xCA: or_byte(1, 0x04), 0x1E: or_byte(7, 0x01)})
    check(
        "a display that is running: Connect does not wait for the fingerprints, and says so",
        res["connect"].status == "pass" and any("display is running" in n for n in res["connect"].notes) and time.monotonic() - t_wait < 20,
        res["connect"].summary,
    )

    # The question for the panel query: only a typed yes allows it.
    class Tty:
        def isatty(self) -> bool:
            return True

    def typed(replies: dict, fn, default=""):
        """Run fn() as on a terminal. replies: {words of a question: the answer typed}; an
        answer that is an exception is raised (end of input). Other questions get `default`."""
        real_tty, old_input = sys.stdin, builtins.input

        def fake_input(prompt=""):
            for words, reply in replies.items():
                if words in prompt:
                    if isinstance(reply, Exception):
                        raise reply
                    return reply
            return default

        builtins.input, sys.stdin = fake_input, Tty()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return fn()
        finally:
            builtins.input, sys.stdin = old_input, real_tty

    def namespace(**kw):
        base = dict(have="cable", rig="r", by="b", board="10-10-v2", rows=2, yes=False, sim=False, panel_query=False)
        base.update(kw)
        return bringup.argparse.Namespace(**base)

    def asked(reply) -> bool:
        return typed({"arena idle": "y", "panel identity query": reply}, lambda: bringup.gather_answers(namespace()))["panel_query"]

    check("Enter alone at the panel query question means no", asked("") is False)
    check("no answer at all (end of input) means no", asked(EOFError()) is False)
    check("a typed y allows the panel query", asked("y") is True)

    def stopped(replies: dict) -> bool:
        try:
            typed(replies, lambda: bringup.gather_answers(namespace()))
        except SystemExit as e:
            return "idle" in str(e)
        return False

    check("Enter alone at 'is the arena idle' stops the run before any command", stopped({}) and stopped({"arena idle": EOFError()}))
    for name, reply in (("Enter alone", ""), ("end of input", EOFError())):
        got = typed({"arena idle": "y", "controller board": reply}, lambda: bringup.gather_answers(namespace(board=None, panel_query=True)))
        res, link, _ = run_patched(cat, answers={"board": got["board"], "rows": None, "panel_query": got["panel_query"]})
        check(
            f"{name} at the board question names no board: the board is not passed and no panel query is sent",
            got["board"] is None and res["board"].status == "check" and res["panel-identity"].status == "not_run" and bytes([2, 0xD0, 2]) not in link.sent,
            f"{got['board']} {res['board'].status} {res['panel-identity'].status}",
        )
    got = typed({"arena idle": "y", "controller board": "10-14"}, lambda: bringup.gather_answers(namespace(board=None)))
    check("a board that is typed is taken", got["board"] == "10-14", str(got["board"]))

    # What to test, when the script is started with no flag: the person picks; no port is opened.
    ports = [{"device": "/dev/cu.usbmodem1", "description": "USB Serial", "controller": True}, {"device": "/dev/cu.Bluetooth", "description": "", "controller": False}]
    check("the start question: 1 is the simulated controller", typed({"Your choice": "1"}, lambda: bringup.choose_target(ports)) == ("sim", None))
    check("the start question: a listed port is taken by its number", typed({"Your choice": "2"}, lambda: bringup.choose_target(ports)) == ("port", "/dev/cu.usbmodem1"))
    check("the start question: Enter alone, q, or end of input stops", all(typed({"Your choice": r}, lambda: bringup.choose_target(ports)) is None for r in ("", "q", EOFError())))

    class FakePorts:
        @staticmethod
        def comports():
            mk = lambda device, vid, description: type("P", (), {"device": device, "vid": vid, "description": description})()  # noqa: E731
            return [mk("/dev/cu.Bluetooth", None, "n/a"), mk("/dev/cu.usbmodem9", 0x16C0, "USB Serial")]

    listed = link_mod.list_serial_ports(FakePorts)
    check("the port list puts a controller first and marks it", [p["device"] for p in listed] == ["/dev/cu.usbmodem9", "/dev/cu.Bluetooth"] and listed[0]["controller"] and not listed[1]["controller"], str(listed))
    rc, out = run_main([])
    check("started with no flag and no terminal, the script asks nothing, opens nothing and stops", rc == 2 and "--port" in out, out[-200:])
    opened = []
    real_serial_link = bringup.SerialLink
    bringup.SerialLink = lambda port: opened.append(port)
    try:
        rc, out = run_main(["--port", "fake-port", "--rig", "r", "--board", "10-10-v2"])
    finally:
        bringup.SerialLink = real_serial_link
    check("a real port without a terminal and without --yes is not opened: nobody said the arena is idle", rc == 2 and not opened and "idle" in out, out[-200:])
    rc, out = run_main(["--sim", "--sim-options", "1"])
    check("--sim-options that is not a JSON object is refused, not a crash", rc == 2 and "JSON object" in out, out[-200:])

    # ── the fourth review ──
    check("a commit id is 7 to 40 hex digits; the word `unknown` is not one", wire.is_commit("51a0c0de") and wire.is_commit("a" * 40) and not any(wire.is_commit(x) for x in ("unknown", "", None, "51a0c0", "51a0c0dg")))
    check("a controller address: six bytes, not all zero", wire.is_mac("04:E9:E5:51:10:10") and not any(wire.is_mac(x) for x in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF", "04:E9:E5", "", None)))

    def commit_unknown(p: bytearray) -> None:
        p[4:12] = b"unknown\x00"

    res, _, ctx = run_patched(cat, patches={0xCB: commit_unknown})
    check(
        "a build whose commit reads `unknown` fails, and the record is not complete",
        res["firmware"].status == "fail" and "unknown" in res["firmware"].summary and not report.record_complete(ctx.state),
        res["firmware"].summary,
    )

    def prefix_only(p: bytearray) -> None:
        p[2] = (p[2] | wire.INVENTORY_FLAGS["fp_prefix"]) & ~wire.INVENTORY_FLAGS["ref_present"]

    res, _, ctx = run_patched(cat, patches={0xD1: prefix_only, 0xD0: prefix_only})
    y = report.hardware_yaml({"rig": "r", "by": "b", "when": "w", "simulated": True}, ctx.state)
    check(
        "fingerprints of the first 64 KiB only: 'same on every panel' is CHECK, and the record says so and names no reference",
        res["panels-same"].status == "check" and "64 KiB" in res["panels-same"].summary and "panel_firmware_reference: null" in y and 'panel_firmware_compared: "first 64 KiB only"' in y,
        res["panels-same"].summary,
    )

    def put16(at: int, value: int):
        def fn(p: bytearray) -> None:
            p[at : at + 2] = value.to_bytes(2, "little")

        return fn

    res, _, _ = run_patched(cat, patches={0x95: put16(2, 0)})
    check("a metronome that reports 0 ticks per second fails", res["metronome-rest"].status == "fail" and "above 0" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    res, _, _ = run_patched(cat, patches={0x95: put16(2, 12000)})
    check("a metronome rate that is not the mode record's fails", res["metronome-rest"].status == "fail" and "must agree" in res["metronome-rest"].summary, res["metronome-rest"].summary)

    # The metronome is fixed at 8000 ticks per second. Another rate is CHECK, never a silent PASS.
    def mode_12k(p: bytearray) -> None:  # 400 frames per second of 30 ticks: the record fits itself
        put16(8, 12000)(p)
        put16(10, 30)(p)

    def says_12k(p: bytearray) -> None:  # reports 12000 and counts 4000 per second: far outside any tolerance
        put16(2, 12000)(p)
        put16(4, 30)(p)
        p[8:12] = (int.from_bytes(p[8:12], "little") // 2).to_bytes(4, "little")

    def counts_12k(p: bytearray) -> None:  # reports 12000 and counts 12000 per second
        put16(2, 12000)(p)
        put16(4, 30)(p)
        p[8:12] = ((int.from_bytes(p[8:12], "little") * 3 // 2) & 0xFFFFFFFF).to_bytes(4, "little")

    def both(*fns):
        def patch(p: bytearray, link) -> None:
            for fn in fns:
                fn(p, link) if fn.__code__.co_argcount == 2 else fn(p)

        return patch

    res, _, _ = run_patched(cat, patches={0x1E: mode_12k, 0x95: says_12k})
    check("a rate of 12000 on the mode record is CHECK and names both rates", res["mode-after-boot"].status == "check" and "12000" in res["mode-after-boot"].summary and "8000" in res["mode-after-boot"].summary, res["mode-after-boot"].summary)
    check("ticks are judged against the rate the controller reports: 4000 counted at 12000 fails", res["metronome-rest"].status == "fail" and "(expected 12000)" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    check("a failed timing at 12000 still says the interrupt is not judged", any("not judged" in n for n in res["metronome-rest"].notes), str(res["metronome-rest"].notes))
    res, _, ctx = run_patched(cat, patches={0x1E: mode_12k, 0x95: counts_12k})
    check(
        "a controller that keeps 12000 ticks per second is CHECK, not PASS: its interrupt is not judged",
        res["metronome-rest"].status == "check" and "not judged" in res["metronome-rest"].summary and "expected" not in res["metronome-rest"].summary,
        res["metronome-rest"].summary,
    )
    check("the not-judged sentence is in the summary once, not also in the notes", res["metronome-rest"].summary.count("not judged") == 1 and not any("not judged" in n for n in res["metronome-rest"].notes))
    check("that run has no failed check", not [r.id for r in res.values() if r.status == "fail"], str([r.id for r in res.values() if r.status == "fail"]))
    why = bringup.why_not_promote(res, ctx.state, None, "2026-12-21T00:00:00.000000Z")
    check("a run at 12000 does not become the rig's record, also with no failed check", "12000 ticks per second" in why and "supported firmware" in why, why)
    no_mode = {k: v for k, v in ctx.state.items() if k != "mode"}
    check("a run that did not read the metronome rate does not become the rig's record", "did not read the controller's metronome rate" in bringup.why_not_promote(res, no_mode, None, "2026-12-21T00:00:00.000000Z"))
    res, _, _ = run_patched(cat, patches={0x1E: mode_12k, 0x95: both(counts_12k, on_second(set_byte(48, 50)))})
    check("at 12000 a long tick interrupt is CHECK and is shown", res["metronome-rest"].status == "check" and "(50 us) is not judged" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    res, _, _ = run_patched(cat, patches={0x1E: mode_12k, 0x95: both(counts_12k, set_byte(36, 1))})
    check(
        "at 12000 a fault from before the measurement and the not-judged interrupt are both named",
        res["metronome-rest"].status == "check" and "1 missed conversions" in res["metronome-rest"].summary and "not judged" in res["metronome-rest"].summary,
        res["metronome-rest"].summary,
    )
    res, _, _ = run_patched(cat, patches={0x1E: mode_12k, 0x95: both(counts_12k, on_second(set_byte(7, 1)))})
    check("at 12000 a lost tick still fails", res["metronome-rest"].status == "fail" and "1 lost ticks" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    res, _, _ = run_patched(cat, patches={0x1E: both(mode_12k, set_byte(1, 0xFF))})
    check(
        "a custom mode at 12000 names both: custom and the rate",
        res["mode-after-boot"].status == "check" and "custom" in res["mode-after-boot"].summary and "12000" in res["mode-after-boot"].summary,
        res["mode-after-boot"].summary,
    )
    res, _, _ = run_patched(cat, patches={0x95: on_second(add32(16, 3))})
    check("late slots during the measurement fail", res["metronome-rest"].status == "fail" and "3 late slots" in res["metronome-rest"].summary, res["metronome-rest"].summary)
    res, _, _ = run_patched(cat, patches={0x95: add32(16, 3)})
    check("late slots from before the measurement are CHECK", res["metronome-rest"].status == "check" and "late slots" in res["metronome-rest"].summary, res["metronome-rest"].summary)

    def short_health(p: bytearray) -> None:
        del p[100:]

    res, _, ctx = run_patched(cat, patches={0xCA: short_health}, answers={"board": "10-10-v2", "rows": None, "panel_query": False})
    check(
        "a health record that the firmware lists but that is cut short fails Controller load (it is not 'not there')",
        res["controller-load"].status == "fail" and "cut short" in res["controller-load"].summary,
        f"{res['controller-load'].status}: {res['controller-load'].summary}",
    )
    def cut_health_to(n: int):
        def fn(p: bytearray) -> None:
            del p[n:]

        return fn

    for cut in (55, 100, 139):
        link = PatchLink(SimLink({"uniform": True}), {0xCA: cut_health_to(cut)}, simulated=False)
        try:
            ctx = checks.Context(link, dict(ANSWERS))
            res = checks.run_checks(ctx, cat)
        finally:
            link.close()
        check(
            f"a real port: a health record cut to {cut} bytes (no load section) ends the run at its first reading: no identity sweep, no record, exit status 1",
            sum(1 for f in link.sent if f[1] == 0xCA) == 1 and bytes([2, 0xD0, 2]) not in link.sent and "health" in ctx.state.get("link_failed", "")
            and bringup.why_not_promote(res, ctx.state, None, "2026-12-21T00:00:00.000000Z") != "" and bringup.exit_status(len([r for r in res.values() if r.status == "fail"]), False, ctx.state) == 1,
            f"{ctx.state.get('link_failed')} {[f.hex() for f in link.sent[-3:]]}",
        )

    def summary_other_count(p: bytearray) -> None:
        if len(p) == 10:
            p[2] = 5

    res, _, ctx = run_patched(cat, patches={0xDE: summary_other_count})
    check(
        "a sweep summary for 5 positions against an inventory of 20 fails Panel identity",
        res["panel-identity"].status == "fail" and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def sweep_number_stuck(p: bytearray) -> None:
        p[4 if len(p) == 10 else 1] = 9

    res, _, ctx = run_patched(cat, patches={0xDE: sweep_number_stuck})
    check(
        "a sweep number that does not move on: the answers are not taken as this run's",
        res["panel-identity"].status == "fail" and "new identity sweep" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def sweep_of_another_program(p: bytearray) -> None:
        p[4 if len(p) == 10 else 1] = (p[4 if len(p) == 10 else 1] + 1) & 0xFF  # one sweep further than this run's

    def after_start(fn):
        def patch(p: bytearray, link) -> None:
            if bytes([2, 0xD0, 2]) in link.sent:
                fn(p)

        return patch

    res, _, ctx = run_patched(cat, patches={0xDE: after_start(sweep_of_another_program)})
    check(
        "a sweep number two further on is another program's sweep: its answers are not taken",
        res["panel-identity"].status == "fail" and "Another program" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def thirty_positions(p: bytearray) -> None:
        p[1] = 30

    res, _, ctx = run_patched(cat, patches={0xD0: thirty_positions, 0xD1: after_start(thirty_positions)})
    check(
        "an inventory that lists more positions after the sweep than at start-up fails, and the record is not complete",
        res["panel-identity"].status == "fail" and not report.record_complete(ctx.state) and "hardware-record" not in res,
        f"{res['panel-identity'].status}: {res['panel-identity'].summary}",
    )

    def chip_id_zero(p: bytearray, link) -> None:
        if len(p) == 62 and link.sent[-1][2] == 4:
            p[42:62] = bytes([p[42]]) + bytes(19)  # page 2 of panel 4: its format byte, then nothing

    res, _, ctx = run_patched(cat, patches={0xDE: chip_id_zero})
    check("a chip id of all zeros is no identity", res["panel-identity"].status == "fail" and not report.record_complete(ctx.state), res["panel-identity"].summary)
    res, link, _ = run_patched(cat, patches={0x1E: set_byte(0, 1)})
    check(
        "a mode record of a version this script does not know: the board is not passed and no panel query is sent",
        res["board"].status == "fail" and res["panel-identity"].status == "not_run" and bytes([2, 0xD0, 2]) not in link.sent,
        res["board"].summary,
    )

    def slow_second_reply(p: bytearray, link) -> None:
        if sum(1 for f in link.sent if f[1] == 0x95) >= 2:
            time.sleep(0.2)  # the counters are read; the computer gets them late

    res, _, _ = run_patched(cat, patches={0x95: slow_second_reply})
    check(
        "a reply that the computer gets late is CHECK (run again), not a fault of the metronome",
        res["metronome-rest"].status == "check" and "timed" in res["metronome-rest"].summary,
        f"{res['metronome-rest'].status}: {res['metronome-rest'].summary}",
    )

    def rescan_not_valid(p: bytearray) -> None:
        p[2] &= ~wire.INVENTORY_FLAGS["presence_valid"]

    res, _, ctx = run_patched(cat, patches={0xD0: rescan_not_valid, 0xD1: after_start(rescan_not_valid)})
    check(
        "a panel scan that the controller does not mark valid after the sweep fails, and the record is not complete",
        res["panel-identity"].status == "fail" and "valid" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        f"{res['panel-identity'].status}: {res['panel-identity'].summary}",
    )

    def first_scan_not_valid(p: bytearray, link) -> None:
        if bytes([2, 0xD0, 2]) not in link.sent:
            p[2] &= ~wire.INVENTORY_FLAGS["presence_valid"]

    res, _, _ = run_patched(cat, patches={0xD1: first_scan_not_valid})
    check(
        "no valid scan at start-up: the sweep's scan is not compared with it, and no panel is blamed for coming and going",
        "comes and goes" not in res["panel-identity"].summary and "changed during" not in res["panel-identity"].summary,
        f"{res['panel-identity'].status}: {res['panel-identity'].summary}",
    )
    res, _, ctx = run_patched(cat, sim_options={"uniform": True}, patches={0xD0: lambda p: None, 0xD1: after_start(set_byte(18 + 5 * 6, 1))})
    page = report.build_html({"rig": "r", "by": "b", "when": "w", "link": "l", "simulated": True, "board": None, "rows": None, "have": [], "script": "s"}, cat, res, ctx.trace, ctx.state)
    check(
        "a panel that goes away during the run: the tile does not say 'all answer'",
        res["panel-identity"].status == "fail" and "changed during the run" in page and "19 of 20" in page and not re.search(r"19 of 20</div>.{0,200}all answer", page, re.S),
        res["panel-identity"].summary,
    )

    def psram_only(p: bytearray) -> None:
        p[4:8] = (10).to_bytes(4, "little")
        p[8:12] = (9).to_bytes(4, "little")
        p[32:36] = (1).to_bytes(4, "little")

    res, _, _ = run_patched(cat, patches={0xD4: psram_only})
    check(
        "a reply that did not match after a PSRAM frame fails (an error count for the block this firmware sends), and does not say 'on panel: none'",
        res["panel-replies"].status == "fail" and "1 bad replies after a frame from panel memory (PSRAM)" in res["panel-replies"].summary and "on panel: none" not in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )

    # The bench of 2026-12-30: 4 rows driven, panels in rows 1 and 2. The dark frames at start-up
    # go out before the scan, so the empty positions have bad replies.
    def bad_on(panels, total=None):
        def fn(p: bytearray) -> None:
            n = 2 * len(panels) if total is None else total
            p[4:8] = (int.from_bytes(p[4:8], "little") + n + 100).to_bytes(4, "little")
            p[8:12] = (int.from_bytes(p[8:12], "little") + 100).to_bytes(4, "little")
            p[16:20] = n.to_bytes(4, "little")  # class "none": nothing drove the return line
            for q in panels:
                p[69 + 2 * (q - 1) : 71 + 2 * (q - 1)] = (2).to_bytes(2, "little")

        return fn

    bench = {"uniform": True, "rows": 4, "absent": list(range(21, 41))}
    two_rows = {**ANSWERS, "rows": 2}

    def pairs_of_40(p: bytearray) -> None:  # the firmware counts the pairs of the positions it drives; the simulator those of the panels that answer
        p[12] = 20

    def run_bench(d4=None, more=None, answers=None, sim=None):
        patches = {0x1E: pairs_of_40, **(more or {})}
        if d4:
            patches[0xD4] = d4
        return run_patched(cat, sim_options=sim or bench, patches=patches, answers=answers or two_rows)

    def failed(res_) -> list:
        return [r.id for r in res_.values() if r.status == "fail"]

    NO_RECORD_YET = "2026-12-21T00:00:00.000000Z"
    res, _, ctx = run_bench()
    check(
        "the bench set-up with nothing wrong: no failed check, the panel checks pass, Arena shape is the one CHECK, and that CHECK keeps the run from becoming the rig's record",
        failed(res) == []
        and res["panels-present"].status == "pass"
        and res["active-rows"].status == "check"
        and "If rows 3 and 4 are fitted" not in res["active-rows"].summary  # the tester named 2 rows
        and res["panel-replies"].status in ("pass", "not_run")
        and "(active-rows)" in bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET),
        f"{failed(res)} {res['panel-replies'].summary} / {bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)}",
    )
    res, _, ctx = run_bench(bad_on(range(21, 41)))
    s_ = res["panel-replies"].summary
    check(
        "missing replies only from positions beyond the rows the tester named, all accounted for, pass and point to Arena shape",
        res["panel-replies"].status == "pass" and "No bad reply from a panel" in s_ and "40 missing replies" in s_ and "beyond the 2 rows you named" in s_ and "See Arena shape" in s_ and failed(res) == [],
        f"{failed(res)} {s_}",
    )
    why_ = bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)
    check("that run does not become the rig's record: Arena shape needs a person's look, and it is the only check named", "(active-rows)" in why_ and "row setting" in why_, why_)
    res, _, _ = run_bench(bad_on(range(21, 41)), answers=dict(ANSWERS))
    check(
        "the same with no rows named passes too: the scan found the 2 rows, and Arena shape carries the caveat that a row without power looks the same",
        res["panel-replies"].status == "pass" and "beyond the 2 rows with panels" in res["panel-replies"].summary and res["active-rows"].status == "check" and "a row without power looks the same" in res["active-rows"].summary,
        f"{res['panel-replies'].summary} / {res['active-rows'].summary}",
    )
    res, _, _ = run_bench(bad_on([5] + list(range(21, 41))), sim={**bench, "absent": [5] + list(range(21, 41))})
    s_ = res["panel-replies"].summary
    check(
        "a position in a named row where the scan found no panel is not explained away: fail, and it is named",
        res["panel-replies"].status == "fail" and "where the scan found no panel: 5." in s_ and "These are in the 2 rows you named" in s_ and "no power or a bad connector" in s_ and "Also on positions beyond the 2 rows you named" in s_,
        s_,
    )

    def totals(checked: int, match: int, none: int):
        def fn(p: bytearray) -> None:
            p[4:8] = checked.to_bytes(4, "little")
            p[8:12] = match.to_bytes(4, "little")
            p[16:20] = none.to_bytes(4, "little")
            p[69 + 2 * 20 : 71 + 2 * 20] = min(none, 65535).to_bytes(2, "little")  # all on position 21

        return fn

    for checked, match, none in ((0, 0, 2), (1, 100, 2), (100, 99, 2)):
        res, _, _ = run_bench(totals(checked, match, none))
        check(f"counters that do not add up get no exemption: {checked} checked, {match} good, {none} missing fails", res["panel-replies"].status == "fail" and "do not add up" in res["panel-replies"].summary, res["panel-replies"].summary)
    res, _, _ = run_bench(totals(101, 99, 2))
    check("the same counters when they add up pass", res["panel-replies"].status == "pass" and "2 missing replies" in res["panel-replies"].summary, res["panel-replies"].summary)

    def also(fn, more):
        def patch(p: bytearray) -> None:
            fn(p)
            more(p)

        return patch

    def put32(at: int, value: int):
        return lambda p: p.__setitem__(slice(at, at + 4), value.to_bytes(4, "little"))

    def add_checked(n: int):  # keeps the totals adding up when a fixture adds replies of another class
        return lambda p: p.__setitem__(slice(4, 8), (int.from_bytes(p[4:8], "little") + n).to_bytes(4, "little"))

    def is_fail_with(res_, text: str) -> bool:
        return res_["panel-replies"].status == "fail" and text in res_["panel-replies"].summary and "rests on your statement" not in res_["panel-replies"].summary

    res, _, _ = run_bench(bad_on(range(21, 41), total=45))
    check("counts per panel that do not account for every bad reply fail: 40 named, 45 counted", is_fail_with(res, "add up to 40, not 45"), res["panel-replies"].summary)
    res, _, _ = run_bench(also(bad_on(range(21, 41)), lambda p: p.__setitem__(slice(69 + 2 * 20, 71 + 2 * 20), (65535).to_bytes(2, "little"))))
    check("a count per panel at its limit fails: the counts cannot account for every bad reply", is_fail_with(res, "at its limit (65535)"), res["panel-replies"].summary)
    res, _, _ = run_bench(also(also(bad_on(range(21, 41), total=38), put32(12, 2)), add_checked(2)))
    check("an empty reply (a panel answered) is not explained by a position with no panel: fail", is_fail_with(res, "2 empty and 0 wrong replies cannot come from a position with no panel"), res["panel-replies"].summary)
    res, _, _ = run_bench(also(also(bad_on(range(21, 41), total=38), put32(20, 2)), add_checked(2)))
    check("a wrong reply is not explained by a position with no panel: fail", is_fail_with(res, "0 empty and 2 wrong replies"), res["panel-replies"].summary)
    res, _, _ = run_bench(also(also(bad_on(range(21, 41)), put32(32, 3)), add_checked(3)))
    check(
        "missing replies on empty positions with PSRAM errors as well fail, for that reason (the counters add up)",
        is_fail_with(res, "3 bad replies after a frame from panel memory (PSRAM)") and "are not named by panel" in res["panel-replies"].summary and "do not add up" not in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )

    def none_good_mixed(p: bytearray) -> None:  # 42 checked, none good: 2 missing on an empty position, 40 after PSRAM frames
        put32(4, 42)(p)
        put32(8, 0)(p)
        put32(16, 2)(p)
        put32(28, 40)(p)
        p[69 + 2 * 20 : 71 + 2 * 20] = (2).to_bytes(2, "little")

    res, _, ctx = run_bench(none_good_mixed)
    check(
        "42 checked and not one good fails before any explanation by empty positions; it is the only failed check, and the run is no record",
        failed(res) == ["panel-replies"] and "not one good" in res["panel-replies"].summary and bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET) == "a check of this run failed",
        f"{failed(res)} {res['panel-replies'].summary}",
    )
    real_replies = checks.CHECKS["panel-replies"]

    def replies_after_change(ctx_):
        ctx_.state["inventory_changed"] = True  # as the identity sweep sets it when a panel came or went
        return real_replies(ctx_)

    checks.CHECKS["panel-replies"] = replies_after_change
    try:
        res, _, _ = run_bench(bad_on(range(21, 41)))
    finally:
        checks.CHECKS["panel-replies"] = real_replies
    check("when the panels found changed during the run, missing replies on empty positions are not explained away", is_fail_with(res, "changed during this run"), res["panel-replies"].summary)

    def status_of(panel: int, status: int):
        def patch(p: bytearray) -> None:
            k = panel - 1 - p[3]  # p[3] = the first position of this page
            if 0 <= k < p[4]:
                p[18 + 5 * k] = status

        return patch

    for panel, status, what in ((5, 7, "a status this script does not know in a named row"), (5, 0, "a position not scanned in a named row"), (25, 0, "a position not scanned beyond the named rows"), (25, 7, "an unknown status beyond the named rows")):
        res, _, _ = run_patched(cat, sim_options=bench, patches={0xD1: status_of(panel, status)}, answers={**ANSWERS, "rows": 2})
        s_ = res["panels-present"].summary
        check(f"{what}: not 'all 20 answered', the check fails", res["panels-present"].status == "fail" and "All 20" not in s_, s_)
    res, _, _ = run_bench(bad_on([3] + list(range(21, 41))))
    s_ = res["panel-replies"].summary
    check("a bad reply from a fitted panel fails and names that panel, apart from the empty positions", res["panel-replies"].status == "fail" and "Bad replies on panel: 3." in s_ and "Also on positions beyond the 2 rows you named" in s_, s_)
    res, _, _ = run_patched(cat, sim_options=bench, patches={0xD4: bad_on([], total=5)})
    check("bad replies that no panel is named for fail", res["panel-replies"].status == "fail" and "names no panel" in res["panel-replies"].summary, res["panel-replies"].summary)
    res, _, _ = run_patched(cat, patches={0xD4: bad_on([7])})
    check("on a full arena a bad reply still fails", res["panel-replies"].status == "fail" and "on panel: 7." in res["panel-replies"].summary, res["panel-replies"].summary)
    res, _, _ = run_patched(cat, sim_options=bench, answers={**ANSWERS, "rows": 2})
    s_ = res["panels-present"].summary
    check(
        "the tester names 2 rows, all 20 answer, the controller drives 4: Panels present passes, and the setting is the CHECK of Arena shape",
        res["panels-present"].status == "pass" and "All 20 panels of the 2 rows you named answered" in s_ and "The controller drives 4 rows: see Arena shape" in s_ and res["active-rows"].status == "check" and "set to drive 4 rows" in res["active-rows"].summary,
        f"{s_} / {res['active-rows'].summary}",
    )
    res, _, _ = run_patched(cat, sim_options={**bench, "absent": [4] + list(range(21, 41))}, answers={**ANSWERS, "rows": 2})
    s_ = res["panels-present"].summary
    check("the same with a panel missing in a named row fails", res["panels-present"].status == "fail" and "You named 2 rows" in s_, s_)

    # ── Arena shape: the rows with panels are found by the scan, not asked for ──
    res, _, ctx = run_patched(cat)
    check(
        "a full arena: Arena shape passes, and the run judges against every row",
        res["active-rows"].status == "pass" and "panels answer in every row" in res["active-rows"].summary and ctx.state["shape"]["fitted"] == 2 and ctx.state["shape"]["named"] is None and ctx.state["active_rows"]["source_name"] == "default",
        res["active-rows"].summary,
    )
    res, _, ctx = run_patched(cat, patches={0xD2: set_byte(3, 2)})
    check(
        "a damaged stored row count on a full arena is a CHECK that says to store it again, and the run is no record",
        res["active-rows"].status == "check" and any("damaged" in n and "Store the count again" in n for n in res["active-rows"].notes) and "(active-rows)" in bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET),
        f"{res['active-rows'].summary} {res['active-rows'].notes}",
    )
    res, _, _ = run_patched(cat, patches={0xD2: set_byte(0, 1)})
    check("a row setting that does not agree with the build record fails", res["active-rows"].status == "fail" and "The two must agree" in res["active-rows"].summary, res["active-rows"].summary)
    res, _, _ = run_patched(cat, answers={**ANSWERS, "rows": 4})
    check(
        "the tester names more rows than the firmware build has: fail, and no setting is advised that the controller would refuse",
        res["active-rows"].status == "fail" and "You named 4 rows, and this firmware build drives at most 2" in res["active-rows"].summary and "Set the controller" not in res["active-rows"].summary,
        res["active-rows"].summary,
    )
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "rows": 2, "buildRows": 4}, answers={**ANSWERS, "rows": 4})
    check(
        "the tester names 4 rows, the controller is set to 2 of a build of 4: fail, with the setting to change",
        res["active-rows"].status == "fail" and "You named 4 rows, and the controller drives 2 (the firmware build can drive 4)" in res["active-rows"].summary and "Set the controller to drive 4 rows" in res["active-rows"].summary,
        res["active-rows"].summary,
    )
    res, _, ctx = run_patched(cat, sim_options={"uniform": True, "rows": 2, "buildRows": 4})
    check(
        "a controller set to 2 rows of a build of 4, all 20 answer: PASS, with a note that rows beyond the setting are not scanned",
        res["active-rows"].status == "pass" and ctx.state["active_rows"]["stored"] and any("A row beyond those is not scanned" in n and "can drive 4 rows" in n for n in res["active-rows"].notes),
        f"{res['active-rows'].summary} {res['active-rows'].notes}",
    )
    res, _, _ = run_patched(cat)
    check("a controller that drives every row of its build gets no such note", res["active-rows"].status == "pass" and not res["active-rows"].notes, str(res["active-rows"].notes))
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "rows": 3, "buildRows": 4, "absent": list(range(21, 31))})
    check(
        "a build of 4 rows set to 3, with panels in 2: CHECK, and the note about the row that is not scanned is there too",
        res["active-rows"].status == "check" and "Panels answer in rows 1 and 2" in res["active-rows"].summary and any("can drive 4 rows" in n and "set to drive 3" in n for n in res["active-rows"].notes),
        f"{res['active-rows'].summary} {res['active-rows'].notes}",
    )
    res, _, _ = run_patched(cat, patches={0xD2: set_byte(3, 255)})
    check("a row setting with a source this script does not know fails", res["active-rows"].status == "fail" and "a value this script does not know (255)" in res["active-rows"].summary, res["active-rows"].summary)
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "rows": 4}, answers={**ANSWERS, "rows": 2})
    check("the tester names fewer rows than answer: fail, and the script offers to find the rows", res["active-rows"].status == "fail" and "You named 2 rows, and panels answer in 4" in res["active-rows"].summary and "leave --rows out" in res["active-rows"].summary, res["active-rows"].summary)
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "absent": list(range(1, 21))})
    check("no panel in any row: Arena shape fails and names the panel power", res["active-rows"].status == "fail" and "No panel answers in any row" in res["active-rows"].summary, res["active-rows"].summary)
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "absent": list(range(1, 11))})
    check("an empty first row is a fault, not a shape", res["active-rows"].status == "fail" and "No panel answers in row 1, and a later row has panels" in res["active-rows"].summary, res["active-rows"].summary)
    res, _, ctx = run_patched(cat, sim_options={"uniform": True, "absent": list(range(11, 21))}, patches={0xD1: status_of(15, 0)})
    check(
        "a last row with no panel and one position the scan did not decide: the rows are not known, fail, and nothing is exempt",
        res["active-rows"].status == "fail" and "left positions undecided" in res["active-rows"].summary and ctx.state["shape"]["fitted"] is None and res["panels-present"].status == "fail",
        f"{res['active-rows'].summary} / {res['panels-present'].summary}",
    )
    res, _, ctx = run_patched(cat, sim_options={"uniform": True, "rows": 4, "absent": list(range(31, 41))})
    check(
        "3 rows of 4 with panels: the run treats the arena as 3 rows",
        res["active-rows"].status == "check" and "Panels answer in rows 1, 2 and 3" in res["active-rows"].summary and "the 10 empty positions" in res["active-rows"].summary and "If row 4 is fitted, it has no power" in res["active-rows"].summary and "All 30 panels of the 3 rows with panels answered" in res["panels-present"].summary,
        f"{res['active-rows'].summary} / {res['panels-present'].summary}",
    )
    res, _, ctx = run_patched(cat, sim_options=bench, patches={0xD1: set_byte(2, 0)})
    check(
        "an inventory that is not a valid scan: the rows are not known, Arena shape is NOT RUN and nothing is exempt",
        res["active-rows"].status == "not_run" and "has not scanned its panels" in res["active-rows"].summary and ctx.state.get("shape") is None and res["panels-present"].status != "pass",
        f"{res['active-rows'].status}: {res['active-rows'].summary} / {res['panels-present'].status}: {res['panels-present'].summary}",
    )

    res, _, ctx = run_patched(cat, sim_options=bench, patches={0x1E: pairs_of_40})
    meta_ = {"rig": "r", "by": "b", "when": "w", "simulated": True, "link": "sim", "run": "x"}
    html_ = report.build_html(meta_, cat, res, ctx.trace, ctx.state)
    rec_ = report.hardware_record(meta_, ctx.state)
    check(
        "2 rows of 4 with panels: the report's tile counts 20 of 20 and says that 40 positions are driven",
        '<div class="v">20 of 20</div>' in html_ and "the controller drives 40 positions" in html_ and "20 of 40" not in html_,
        re.findall(r'Panels found</div><div class="v">[^<]*</div><div class="s">[^<]*', html_)[:1].__str__(),
    )
    check(
        "the hardware record of that run: no missing panel, 20 fitted positions of 40, and the 20 empty ones in their own list",
        rec_["panels_missing"] == [] and rec_["positions"] == 40 and rec_["positions_fitted"] == 20 and rec_["positions_beyond_fitted_rows"] == list(range(21, 41)) and rec_["rows_fitted"] == 2 and rec_["rows_fitted_from"] == "scan",
        str({k: rec_.get(k) for k in ("panels_missing", "positions", "positions_fitted", "rows_fitted")}),
    )
    res, _, ctx = run_patched(cat, sim_options={**bench, "absent": [5] + list(range(21, 41))}, patches={0x1E: pairs_of_40})
    rec_ = report.hardware_record(meta_, ctx.state)
    html_ = report.build_html(meta_, cat, res, ctx.trace, ctx.state)
    check("the same with panel 5 missing: the record lists 5 as missing and the tile counts 19 of 20", rec_["panels_missing"] == [5] and '<div class="v">19 of 20</div>' in html_, str(rec_["panels_missing"]))
    res, _, ctx = run_patched(cat)
    rec_ = report.hardware_record(meta_, ctx.state)
    check(
        "a full arena: the record's fitted positions are all positions, the other list is empty, and the scan's rows are given with no named rows",
        rec_["positions_fitted"] == rec_["positions"] == 20 and rec_["positions_beyond_fitted_rows"] == [] and rec_["panels_missing"] == [] and (rec_["rows_named"], rec_["rows_with_panels"], rec_["rows_fitted"]) == (None, 2, 2),
        str(rec_.get("positions_fitted")),
    )
    res, _, ctx = run_patched(cat, answers={**ANSWERS, "rows": 4})
    rec_ = report.hardware_record({**meta_, "rows": 4}, ctx.state)
    check(
        "the tester names 4 rows on a controller that drives 2: the record does not claim fitted rows or positions; it gives what was named and what the scan found",
        (rec_["rows_fitted"], rec_["rows_fitted_from"], rec_["positions_fitted"], rec_["rows_named"], rec_["rows_with_panels"]) == (None, None, None, 4, 2) and rec_["panels_missing"] == [],
        str({k: rec_.get(k) for k in ("rows_fitted", "rows_fitted_from", "positions_fitted", "rows_named", "rows_with_panels")}),
    )
    res, _, ctx = run_patched(cat, sim_options=bench, patches={0xD1: set_byte(2, 0), 0x1E: pairs_of_40})
    rec_ = report.hardware_record(meta_, ctx.state)
    check(
        "a scan that is not valid: no fitted rows or positions in the record, and every empty position is listed as missing",
        (rec_["rows_fitted"], rec_["positions_fitted"], rec_["rows_with_panels"]) == (None, None, None) and rec_["panels_missing"] == list(range(21, 41)) and rec_["positions_beyond_fitted_rows"] == [],
        str({k: rec_.get(k) for k in ("rows_fitted", "positions_fitted", "panels_missing")}),
    )

    def invalid_after_sweep(p: bytearray, link_) -> None:
        if bytes([2, 0xD0, 2]) in link_.sent:
            p[2] = 0
            k = 0
            while 18 + 5 * k < len(p):
                p[18 + 5 * k] = 1
                k += 1

    res, _, ctx = run_patched(cat, patches={0xD1: invalid_after_sweep, 0xCA: restarted})
    html_ = report.build_html(meta_, cat, res, ctx.trace, ctx.state)
    check(
        "a restart during the identity sweep and a scan that is not valid: Panel identity fails for the restart, and the tile still does not show 'all answer'",
        res["panel-identity"].status == "fail" and "restarted during the panel scan" in res["panel-identity"].summary and ctx.state.get("inventory_changed") is True and "changed during the run" in html_ and "all answer" not in html_.split("Panels found")[1][:300],
        res["panel-identity"].summary,
    )
    res, _, ctx = run_patched(cat)
    check("a good identity sweep leaves 'the panels changed' unset, so the tile shows the panels as before", ctx.state.get("inventory_changed") is False and res["panel-identity"].status == "pass", str(ctx.state.get("inventory_changed")))
    res, _, ctx = run_patched(cat, patches={0xD1: invalid_after_sweep})
    html_ = report.build_html(meta_, cat, res, ctx.trace, ctx.state)
    check(
        "a scan that is not valid after the identity sweep: Panel identity fails, and the tile does not show that scan's count as 'all answer'",
        res["panel-identity"].status == "fail" and "0 of 20" in html_ and "changed during the run" in html_ and not re.search(r'Panels found</div><div class="v">0 of 20</div>.{0,200}all answer', html_, re.S),
        res["panel-identity"].summary,
    )

    # ── Test patterns on the card ──
    def card(res_):
        return res_["sd-demo-patterns"]

    def rows_of(res_) -> dict:
        return {r[0]: r[3] for r in card(res_).table["rows"]}

    res, link, ctx = run_patched(cat)
    tp = ctx.state.get("test_patterns") or {}
    check(
        "the simulated card holds the test patterns: PASS, every file equal, and the run remembers where each one is",
        card(res).status == "pass" and "All 9 test patterns are on the card, byte for byte" in card(res).summary and set(rows_of(res).values()) == {"equal, byte for byte"} and tp.get("complete") is True and tp.get("range") == 3 and sorted(tp["on_card"].values()) == list(range(5, 14)),
        f"{card(res).summary} {tp}",
    )
    check("the other files on the card are listed and not judged", any(k == "Other files on the card" and v.startswith("4: ") for k, v in card(res).details), str(card(res).details))
    blocks = [f for f in link.sent if f[1] == 0x8C]
    want_bytes = sum(len(b) for b in checks._pattern_set(ctx)[2].values())
    spans: dict[int, list] = {}
    for f in blocks:
        if f[8]:
            spans.setdefault(int.from_bytes(f[2:4], "little"), []).append((int.from_bytes(f[4:8], "little"), f[8]))
    sizes_ = {tp["on_card"][n]: len(b) for n, b in checks._pattern_set(ctx)[2].items()}
    tiled = set(spans) == set(sizes_) and all(
        [o for o, _ in spans[i]] == [sum(n for _, n in spans[i][:k]) for k in range(len(spans[i]))] and sum(n for _, n in spans[i]) == sizes_[i] for i in spans
    )
    check("every byte of every test pattern was asked for exactly once, in order, in blocks of at most 184", tiled and sum(f[8] for f in blocks) == want_bytes and max(f[8] for f in blocks) == 184, f"{sum(f[8] for f in blocks)} of {want_bytes}")
    heads = [int.from_bytes(f[2:4], "little") for f in blocks if f[8] == 0]
    check("the list is one header per file, and the first file's header once more after the second count", heads == list(range(1, 14)) + [1] and [f[1] for f in link.sent if f[1] in (0x80,)] == [0x80, 0x80], str(heads))
    res, link, ctx = run_patched(cat, sim_options={"uniform": True, "testPatterns": False})
    check(
        "a card without the test patterns: CHECK, each file is named, the tester is told how to load them, and no file is read",
        card(res).status == "check"
        and "9 of the 9 test patterns are not on the card" in card(res).summary
        and "bringup_09_panel_map.pat" in card(res).summary
        and "rig/bringup/patterns/10-10/card" in card(res).summary
        and "Load them with Arena Studio" in card(res).summary
        and "Delete" not in card(res).summary
        and ctx.state["test_patterns"]["complete"] is False
        and not [f for f in link.sent if f[1] == 0x8C and f[8] > 0]  # the headers of the 4 other files, and no bytes
        and len([f for f in link.sent if f[1] == 0x8C]) == 5,  # one per file, and the first one again to close the list
        card(res).summary,
    )
    res, _, ctx = run_patched(cat, sim_options={"uniform": True, "patterns": False, "testPatterns": False})
    check("an empty card: CHECK, every test pattern is missing", card(res).status == "check" and "9 of the 9" in card(res).summary and ("Pattern files on the card", "0") in card(res).details, card(res).summary)
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "patterns": False})
    check("a card with only the test patterns passes, with no list of other files", card(res).status == "pass" and not any(k == "Other files on the card" for k, _ in card(res).details), card(res).summary)

    def other_byte(index: int, offset: int):
        def fn(p: bytearray) -> None:
            if int.from_bytes(p[10:12], "little") == index and int.from_bytes(p[4:8], "little") == offset:
                p[12 + 3] ^= 0x01

        return fn

    res, _, ctx = run_patched(cat, patches={0x8C: other_byte(5, 368)})
    check(
        "one changed bit in one file on the card: CHECK, that file is named with the byte, the others are equal",
        card(res).status == "check"
        and "1 file has the name of a test pattern and other content: bringup_01_bank0.pat." in card(res).summary
        and rows_of(res)["bringup_01_bank0.pat"] == "other content from byte 371"
        and "Delete this file from the card in Arena Studio first" in card(res).summary
        and "stores a second copy under another name" in card(res).summary
        and list(rows_of(res).values()).count("equal, byte for byte") == 8
        and ctx.state["test_patterns"]["complete"] is False
        and "bringup_01_bank0.pat" not in ctx.state["test_patterns"]["on_card"],
        f"{card(res).summary} {rows_of(res)}",
    )

    def size_plus_one(p: bytearray) -> None:
        p[0:4] = (int.from_bytes(p[0:4], "little") + 1).to_bytes(4, "little")

    res, link, _ = run_patched(cat, patches={0x8C: size_plus_one})
    check(
        "a file with the name of a test pattern and another size is not read: CHECK, 'another file of this name', and the advice is to delete it first",
        card(res).status == "check"
        and "9 files have the name of a test pattern and other content" in card(res).summary
        and all("another file of this name" in v for v in rows_of(res).values())
        and "Delete these files from the card in Arena Studio first" in card(res).summary
        and not [f for f in link.sent if f[1] == 0x8C and f[8] > 0],
        card(res).summary,
    )

    def block_field(at: int, offset_from: int, value: int):
        def fn(p: bytearray) -> None:
            if int.from_bytes(p[4:8], "little") >= offset_from:
                p[at] = value

        return fn

    res, link, ctx = run_patched(cat, patches={0x8C: block_field(8, 184, 9)})
    def data_blocks(link_) -> list:
        return [f for f in link_.sent if f[1] == 0x8C and f[8] > 0]

    check(
        "the card's generation changes while a file is read: FAIL, 'changed while they were read', the read stops, and the run is no longer whole",
        card(res).status == "fail" and "The files on the card changed while they were read" in card(res).summary and len(data_blocks(link)) == 2 and "files on the card changed" in ctx.state.get("link_failed", ""),
        f"{card(res).summary} / {ctx.state.get('link_failed')}",
    )

    def generation_of_file(index_from: int, value: int):
        def fn(p: bytearray) -> None:
            if int.from_bytes(p[10:12], "little") >= index_from:
                p[8:10] = value.to_bytes(2, "little")

        return fn

    res, link, ctx = run_patched(cat, patches={0x8C: generation_of_file(7, 2)})
    check(
        "the generation differs between two files (not inside one): FAIL already while the card is listed, and no file is compared",
        card(res).status == "fail" and "The files on the card changed while they were read" in card(res).summary and not data_blocks(link) and ctx.state["test_patterns"]["complete"] is False and "files on the card changed" in ctx.state.get("link_failed", ""),
        card(res).summary,
    )

    def data_generation_of_file(index_from: int, value: int):
        def fn(p: bytearray) -> None:
            if len(p) > 12 and int.from_bytes(p[10:12], "little") >= index_from:
                p[8:10] = value.to_bytes(2, "little")

        return fn

    res, link, ctx = run_patched(cat, patches={0x8C: data_generation_of_file(7, 2)})
    done_files = {int.from_bytes(f[2:4], "little") for f in data_blocks(link)}
    check(
        "the generation changes between two files that are read (after files 5 and 6 were read whole): FAIL at the first block of file 7, never PASS",
        card(res).status == "fail" and "The files on the card changed" in card(res).summary and done_files == {5, 6, 7} and len([f for f in data_blocks(link) if int.from_bytes(f[2:4], "little") == 7]) == 1 and ctx.state["test_patterns"]["complete"] is False,
        f"{card(res).summary} {sorted(done_files)}",
    )

    def last_header_generation(p: bytearray, link_) -> None:
        if len([f for f in link_.sent if f[1] == 0x80]) >= 2:  # after the second count: the header that closes the list
            p[8:10] = (77).to_bytes(2, "little")

    res, link, ctx = run_patched(cat, sim_options={"uniform": True, "testPatterns": False}, patches={0x8C: last_header_generation})
    check(
        "a card with no test pattern whose file list changes after the last name: FAIL, not CHECK with advice to load files",
        card(res).status == "fail" and "The files on the card changed" in card(res).summary and "Load" not in card(res).summary,
        card(res).summary,
    )

    def size_at(index: int, offset: int):
        def fn(p: bytearray) -> None:
            if int.from_bytes(p[10:12], "little") == index and int.from_bytes(p[4:8], "little") == offset:
                p[0:4] = (int.from_bytes(p[0:4], "little") + 1).to_bytes(4, "little")

        return fn

    res, link, ctx = run_patched(cat, patches={0x8C: size_at(5, 920)})
    odd = [t for t in ctx.trace if t["what"] == "pattern block" and t.get("error")]
    html_ = report.build_html({"rig": "r", "by": "b", "when": "w", "simulated": True, "link": "sim", "run": "x"}, cat, res, ctx.trace, ctx.state)
    check(
        "a block inside a file that reports another file size: FAIL, and that reply is in the trace whole with its reason, shown by itself in the report",
        card(res).status == "fail"
        and len(odd) == 1
        and "had 8144 when the card was listed" in odd[0]["error"]
        and "more bytes" not in odd[0]["rx"]
        and len(odd[0]["rx"].split()) == 3 + 12 + 184
        and not odd[0].get("many")
        and "had 8144 when the card was listed" in html_,
        f"{card(res).summary} {str(odd)[:200]}",
    )

    def count_then(n_first: int, later: int):
        def fn(p: bytearray, link_) -> None:
            if len([f for f in link_.sent if f[1] == 0x80]) > n_first:
                p[0:2] = later.to_bytes(2, "little")

        return fn

    res, link, ctx = run_patched(cat, patches={0x80: count_then(1, 14)})
    check("the file count changes while the card is listed: FAIL, and no file is compared", card(res).status == "fail" and "The files on the card changed" in card(res).summary and not data_blocks(link), card(res).summary)

    def one_name(p: bytearray) -> None:
        p[:] = bytes([5]) + b"a.pat"

    res, link, ctx = run_patched(cat, patches={0x82: one_name})
    check(
        "two files of one name on the card: FAIL, the list cannot be used, and the run is no longer whole",
        card(res).status == "fail" and "Two files on the card have the name a.pat (patterns 1 and 2)" in card(res).summary and not data_blocks(link) and "pattern name" in ctx.state.get("link_failed", ""),
        card(res).summary,
    )

    def name_with_tail(p: bytearray) -> None:
        p[0] -= 1  # the length says one character less than the reply holds

    res, link, ctx = run_patched(cat, patches={0x82: name_with_tail})
    check(
        "a name reply whose length does not fit its bytes: FAIL, no file is called missing, and the run is no longer whole",
        card(res).status == "fail" and "no usable name for pattern 1 of 13" in card(res).summary and "not on the card" not in card(res).summary and "pattern name" in ctx.state.get("link_failed", ""),
        card(res).summary,
    )

    def no_name(p: bytearray) -> None:
        p[:] = bytes([0])

    res, link, ctx = run_patched(cat, patches={0x82: no_name})
    check(
        "an accepted name reply with no name: FAIL, the list cannot be used, and no file is called missing",
        card(res).status == "fail" and "no usable name for pattern 1 of 13" in card(res).summary and "not on the card" not in card(res).summary and "pattern name" in ctx.state.get("link_failed", ""),
        card(res).summary,
    )

    def card_out(p: bytearray) -> None:
        p[1] &= 0xFE

    res, link, _ = run_patched(cat, patches={0xCA: card_out})
    check(
        "the health record says no card is mounted: FAIL 'no SD card', and the tester is not told to load files",
        card(res).status == "fail" and "no SD card that it can read" in card(res).summary and "Load" not in card(res).summary and not [f for f in link.sent if f[1] in (0x80, 0x8C)],
        card(res).summary,
    )

    def refused_block(status: int, text: bytes, offset: int = 184):
        def fn(fr: bytes) -> bytes:
            if int.from_bytes(fr[7:11], "little") != offset or len(fr) <= 15:
                return fr
            return bytes([2 + len(text), status, 0x8C]) + text

        return fn

    def real_run(raw=None, patches=None):
        """A run on a link that says it is a real port: after a fault nothing more is sent."""
        link_ = PatchLink(SimLink({"uniform": True}), patches=patches, raw=raw, simulated=False)
        try:
            ctx_ = checks.Context(link_, dict(ANSWERS))
            res_ = checks.run_checks(ctx_, cat)
        finally:
            link_.close()
        return res_, link_, ctx_

    res, link, ctx = real_run(raw={0x8C: refused_block(10, b"Stop display first")})
    check(
        "a real port: the controller refuses a block because a display runs: the check is NOT RUN, the run stops, and no command is sent after it (no Qwiic scan)",
        card(res).status == "not_run" and "A display is running" in card(res).summary and link.sent[-1][1] == 0x8C and res["qwiic"].status == "not_run" and "display is running" in ctx.state.get("link_failed", ""),
        f"{card(res).summary} / last sent 0x{link.sent[-1][1]:02X} / {res['qwiic'].status}",
    )
    whole = [t for t in ctx.trace if t["what"] == "pattern block" and t.get("error")]
    check(
        "the refused block is in the trace whole, with what was wrong, and is not one of a run",
        len(whole) == 1 and whole[0]["error"] == "refused" and "more bytes" not in whole[0]["rx"] and whole[0]["rx"].startswith("14 0a 8c") and not whole[0].get("many"),
        str(whole)[:300],
    )
    html_ = report.build_html({"rig": "r", "by": "b", "when": "w", "simulated": False, "link": "port", "run": "x"}, cat, res, ctx.trace, ctx.state)
    check("the report shows the refused block by itself, with its reason", "! refused" in html_ and "14 0a 8c 53 74 6f 70" in html_, "")
    res, link, ctx = real_run(raw={0x8C: refused_block(1, b"SD transfer in progress")})
    check(
        "a real port: a block refused because a file transfer is going on: FAIL, the tester is told to close other programs, and no command is sent after it",
        card(res).status == "fail" and "A file transfer is going on, or the card changed" in card(res).summary and "refused to read a file it had listed" in ctx.state.get("link_failed", "") and "SD transfer in progress" in card(res).summary and link.sent[-1][1] == 0x8C and res["qwiic"].status == "not_run",
        card(res).summary,
    )

    def cut_block(fr: bytes) -> bytes:
        if int.from_bytes(fr[7:11], "little") != 184 or len(fr) <= 15:
            return fr
        return bytes([7, 0, 0x8C]) + fr[3:8]  # accepted, and shorter than a block header

    res, link, ctx = real_run(raw={0x8C: cut_block})
    check(
        "a real port: an accepted block reply that is cut short: FAIL, and no command is sent after it",
        card(res).status == "fail" and "a block did not fit its request" in card(res).summary and link.sent[-1][1] == 0x8C and res["qwiic"].status == "not_run" and "does not decode" in ctx.state.get("link_failed", ""),
        f"{card(res).summary} / {ctx.state.get('link_failed')}",
    )
    def refused_name(fr: bytes, n=[0]) -> bytes:
        n[0] += 1
        return fr if n[0] < 3 else bytes([20, 1, 0x82]) + b"Index out of range"

    res, link, ctx = real_run(raw={0x82: refused_name})
    check(
        "a real port: the controller refuses the name of a file it has just listed: FAIL, and no command is sent after it (no Qwiic scan)",
        card(res).status == "fail" and "no usable name for pattern 3 of 13 (status 1: Index out of range)" in card(res).summary and link.sent[-1][1] == 0x82 and res["qwiic"].status == "not_run",
        f"{card(res).summary} / last sent 0x{link.sent[-1][1]:02X} / {res['qwiic'].status}",
    )
    res, link, ctx = real_run(raw={0x8C: refused_block(5, b"File error")})
    check(
        "a real port: the controller cannot read a file from the card (status 5): FAIL 'damaged', nothing is called different, and the run goes on to the Qwiic scan",
        card(res).status == "fail" and "could not read bringup_01_bank0.pat from the card" in card(res).summary and "other content" not in card(res).summary and res["qwiic"].status == "pass" and not ctx.state.get("link_failed"),
        f"{card(res).summary} / {res['qwiic'].status}",
    )
    res, link, ctx = real_run(raw={0x8C: refused_block(4, b"SD card not present")})
    check(
        "a real port: a block refused for 'no card' (status 4): FAIL 'no SD card', and the run goes on to the Qwiic scan",
        card(res).status == "fail" and "no SD card that it can read" in card(res).summary and not ctx.state.get("link_failed") and res["qwiic"].status == "pass" and link.sent[-1][1] == 0xB0,
        f"{card(res).summary} / {res['qwiic'].status}",
    )
    real_limit = checks.CARD_READ_LIMIT_S
    try:
        checks.CARD_READ_LIMIT_S = -1.0
        res, link, _ = run_patched(cat)
        check("a card read that takes longer than its limit ends: FAIL, with where it stopped", card(res).status == "fail" and "took longer than" in card(res).summary and len([f for f in link.sent if f[1] == 0x8C]) == 0, card(res).summary)
        checks.CARD_READ_LIMIT_S = 0.5

        names_seen = [0]

        def slow_name(p: bytearray) -> None:
            names_seen[0] += 1
            if names_seen[0] == 2:
                time.sleep(0.7)

        res, link, _ = run_patched(cat, patches={0x82: slow_name})
        check(
            "the limit is watched during the listing too: a slow reply in the list ends the check at the next request",
            card(res).status == "fail" and "took longer than" in card(res).summary and "pattern 3 of 13" in card(res).summary and len([f for f in link.sent if f[1] == 0x82]) == 2,
            card(res).summary,
        )
    finally:
        checks.CARD_READ_LIMIT_S = real_limit
    res, link, ctx = run_patched(cat, patches={0x8C: block_field(10, 184, 7)})
    check(
        "a block that is for another file: FAIL, the link is no longer trusted, and the read stops",
        card(res).status == "fail" and "a block did not fit its request" in card(res).summary and "pattern block" in ctx.state.get("link_failed", "") and len(data_blocks(link)) == 2,
        f"{card(res).summary} / {ctx.state.get('link_failed')}",
    )

    def short_block(p: bytearray) -> None:
        if int.from_bytes(p[4:8], "little") == 184:
            del p[-1]

    res, _, ctx = run_patched(cat, patches={0x8C: short_block})
    check("a block one byte short of its request: FAIL, never taken for the file", card(res).status == "fail" and "a block did not fit its request" in card(res).summary, card(res).summary)
    res, _, _ = run_patched(cat, dead={0x80})
    check("no answer to the pattern count fails the card check", card(res).status == "fail", card(res).summary)
    real_board_sets = dict(checks.PATTERN_SET_OF_BOARD)
    try:
        checks.PATTERN_SET_OF_BOARD[2] = "no-such-folder"
        res, link, _ = run_patched(cat)
        check("a board whose pattern set is named and whose folder is missing: FAIL as a fault of the script, not 'no patterns for this board'", card(res).status == "fail" and "set.json is missing" in card(res).summary and "fault of the script's files" in card(res).summary, card(res).summary)
    finally:
        checks.PATTERN_SET_OF_BOARD.clear()
        checks.PATTERN_SET_OF_BOARD.update(real_board_sets)
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "boardId": 3}, answers={**ANSWERS, "board": "10-14"})
    check("a board with no test pattern set yet: NOT RUN, and it says so", card(res).status == "not_run" and "no test patterns for this board yet" in card(res).summary, card(res).summary)
    real_sets = checks.PATTERN_SETS
    broken = Path(tempfile.mkdtemp(prefix="bringup-set-"))
    try:
        shutil.copytree(real_sets / "10-10", broken / "10-10")
        victim = broken / "10-10" / "card" / "bringup_05_all_banks.pat"
        data = bytearray(victim.read_bytes())
        data[200] ^= 0x10
        victim.write_bytes(data)
        checks.PATTERN_SETS = broken
        res, link, _ = run_patched(cat)
        check(
            "a test pattern in the script's own folder that is not the file set.json names: FAIL as a fault of the script, and the card is not read",
            card(res).status == "fail" and "bringup_05_all_banks.pat" in card(res).summary and "fault of the script's files, not of the arena" in card(res).summary and not [f for f in link.sent if f[1] in (0x80, 0x8C)],
            card(res).summary,
        )
    finally:
        checks.PATTERN_SETS = real_sets
        shutil.rmtree(broken, ignore_errors=True)
    empty_set = Path(tempfile.mkdtemp(prefix="bringup-set-"))
    try:
        (empty_set / "10-10").mkdir()
        (empty_set / "10-10" / "set.json").write_text(json.dumps({"board": "10-10", "files": []}), encoding="utf-8")
        checks.PATTERN_SETS = empty_set
        res, _, _ = run_patched(cat)
        check("a set.json that names no file: FAIL as a fault of the script, never 'all 0 test patterns are on the card'", card(res).status == "fail" and "names no file" in card(res).summary, card(res).summary)
    finally:
        checks.PATTERN_SETS = real_sets
        shutil.rmtree(empty_set, ignore_errors=True)
    bad_sim = SimLink({"testPatterns": "no-such-set"})
    try:
        bad_sim.request(wire.encode_get_controller_info())
        refused = False
    except LinkError:
        refused = True
    finally:
        bad_sim.close()
    check("the simulated controller refuses the name of a pattern set it does not have", refused)

    # ── Qwiic jack ──
    def bus(*addrs):
        def fn(p: bytearray) -> None:
            p[:] = bytes([len(addrs), *addrs])

        return fn

    res, _, ctx = run_patched(cat)
    check(
        "an empty Qwiic bus with no part listed passes, and does not claim that the jack works",
        res["qwiic"].status == "pass" and "no part answers on the Qwiic jack" in res["qwiic"].summary and "You listed none" in res["qwiic"].summary and "jack works" not in res["qwiic"].summary and ctx.state["qwiic"] == [],
        res["qwiic"].summary,
    )
    res, _, _ = run_patched(cat, answers={**ANSWERS, "have": ["qwiic"]})
    check("an empty Qwiic bus when the tester listed sensors fails", res["qwiic"].status == "fail" and "you listed sensors there" in res["qwiic"].summary, res["qwiic"].summary)
    res, _, ctx = run_patched(cat, patches={0xB0: bus(0x39, 0x55)})
    check(
        "two addresses on the bus: both are given, the known one is named as likely, and the tester is told to list the parts",
        res["qwiic"].status == "pass"
        and "2 addresses answer on the Qwiic jack: 0x39 (AS7343 spectral light sensor), 0x55." in res["qwiic"].summary
        and any("not a proof" in n for n in res["qwiic"].notes)
        and res["qwiic"].table["rows"] == [["0x39", "AS7343 spectral light sensor"], ["0x55", "not known to this script"]]
        and any("--have qwiic" in n for n in res["qwiic"].notes)
        and ctx.state["qwiic"] == [0x39, 0x55],
        f"{res['qwiic'].summary} {res['qwiic'].notes}",
    )
    res, _, _ = run_patched(cat, patches={0xB0: bus(0x39)}, answers={**ANSWERS, "have": ["qwiic"]})
    check("one part, listed by the tester: pass, with no note about listing", res["qwiic"].status == "pass" and "1 address answers" in res["qwiic"].summary and not any("--have qwiic" in n for n in res["qwiic"].notes), f"{res['qwiic'].summary} {res['qwiic'].notes}")

    def cut_scan(p: bytearray) -> None:
        p[:] = bytes([3, 0x39])

    res, _, ctx = run_patched(cat, patches={0xB0: cut_scan})
    check("a bus scan whose count does not fit: FAIL, and the link is no longer trusted", res["qwiic"].status == "fail" and "does not decode" in res["qwiic"].summary and "Qwiic bus scan" in ctx.state.get("link_failed", ""), res["qwiic"].summary)
    res, _, ctx = run_patched(cat, patches={0xB0: bus(0x39, 0xFF)})
    check("an address above 0x7F in the bus scan is not an address: FAIL, never a part", res["qwiic"].status == "fail" and "does not decode" in res["qwiic"].summary and "qwiic" not in ctx.state, res["qwiic"].summary)
    for addrs_, what in (((0x03, 0x39), "an address the controller does not scan (0x03)"), ((0x39, 0x39), "the same address twice"), ((0x78,), "an address above 0x77")):
        res, _, ctx = run_patched(cat, patches={0xB0: bus(*addrs_)})
        check(f"a bus scan with {what} is not a scan: FAIL", res["qwiic"].status == "fail" and "does not decode" in res["qwiic"].summary and "Qwiic bus scan" in ctx.state.get("link_failed", ""), res["qwiic"].summary)
    res, _, ctx = run_patched(cat, patches={0xB0: bus(0x08, 0x77)})
    check("the first and the last address of the scan (0x08, 0x77) are taken", res["qwiic"].status == "pass" and ctx.state["qwiic"] == [0x08, 0x77], res["qwiic"].summary)
    link = PatchLink(SimLink({"uniform": True}), raw={0xB0: lambda fr: bytes([2, 4, 0xB0])})
    try:
        ctx = checks.Context(link, dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        link.close()
    check("a bus that does not work (status 4): FAIL, with the likely cause, and the run goes on", res["qwiic"].status == "fail" and "status 4" in res["qwiic"].summary and "The bus is busy or does not work" in res["qwiic"].summary and not ctx.state.get("link_failed"), res["qwiic"].summary)

    # A real port: after one lost reply the run sends nothing more.
    link = PatchLink(SimLink({"uniform": True}), late={0xD8}, simulated=False)
    try:
        ctx = checks.Context(link, dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        link.close()
    after = link.sent[max(i for i, f in enumerate(link.sent) if f[1] == 0xD8) + 1 :]
    check(
        "a real port: after a reply that came too late the script sends no more commands",
        res["panel-temperature"].status == "fail" and not after and all(res[k].status == "not_run" and "failed earlier" in res[k].summary for k in ("metronome-rest", "power-input", "controller-load")),
        f"{[f.hex() for f in after]} {res['metronome-rest'].summary}",
    )
    # The same rule for a reply with the wrong echo and for a frame that is cut short.
    def wrong_echo(reply: bytes) -> bytes:
        return reply[:2] + bytes([0xD4]) + reply[3:]

    def cut_frame(reply: bytes) -> bytes:
        return reply[:-2]  # the length byte now names more bytes than there are

    for name, mangle in (("a reply with the wrong echo", wrong_echo), ("a frame that is cut short", cut_frame)):
        link = PatchLink(SimLink({"uniform": True}), simulated=False, raw={0xD8: mangle})
        try:
            ctx = checks.Context(link, dict(ANSWERS))
            res = checks.run_checks(ctx, cat)
        finally:
            link.close()
        after = link.sent[max(i for i, f in enumerate(link.sent) if f[1] == 0xD8) + 1 :]
        check(
            f"a real port: after {name} the script sends no more commands",
            res["panel-temperature"].status == "fail" and not after and all(res[k].status == "not_run" and "failed earlier" in res[k].summary for k in ("metronome-rest", "power-input", "controller-load")),
            f"{[f.hex() for f in after]} {res['panel-temperature'].summary}",
        )

    # Inside one check too: an identity record that does not decode ends the series of requests.
    cut_at = []

    def third_record_short(p: bytearray, link_) -> None:
        if len(link_.sent[-1]) == 3 and link_.sent[-1][2] == 3 and not cut_at:  # the request names panel 3
            del p[4:]
            cut_at.append(len(link_.sent))

    link = PatchLink(SimLink({"uniform": True}), {0xDE: third_record_short}, simulated=False)
    try:
        ctx = checks.Context(link, dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        link.close()
    check(
        "a real port: an identity record that does not decode ends the run inside the check, with no further request",
        bool(cut_at) and len(link.sent) == cut_at[0] and res["panel-identity"].status == "fail" and "panel 3 could not be read" in res["panel-identity"].summary and res["panel-replies"].status == "not_run" and "failed earlier" in res["panel-replies"].summary,
        f"{cut_at} {len(link.sent)} {res['panel-identity'].summary}",
    )
    check(
        "the two identities read before that are kept and shown, the panels after it are named as not asked, and the record is not complete",
        sorted(ctx.state.get("identity", {})) == [1, 2] and "Not asked: panel 4, 5" in res["panel-identity"].summary and "2 panels were read" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        f"{sorted(ctx.state.get('identity', {}))} {res['panel-identity'].summary}",
    )

    # A health record that is whole but does not decode: the same stop. The health record is asked more than once.
    health_asks = []

    def second_health_short(p: bytearray, link_) -> None:
        health_asks.append(len(link_.sent))
        if len(health_asks) == 2:
            del p[6:]

    link = PatchLink(SimLink({"uniform": True}), {0xCA: second_health_short}, simulated=False)
    try:
        ctx = checks.Context(link, dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        link.close()
    check(
        "a real port: a health record that does not decode ends the run, with no further request (no second try of 0xCA)",
        len(health_asks) == 2 and len(link.sent) == health_asks[1] and "health" in ctx.state.get("link_failed", "") and "does not decode" in ctx.state.get("link_failed", "") and res["controller-load"].status == "not_run",
        f"{health_asks} {len(link.sent)} {ctx.state.get('link_failed')}",
    )
    cut_at.clear()
    res, link, _ = run_patched(cat, patches={0xDE: third_record_short})
    check("the simulated controller goes on after such a record, and the check still fails", bool(cut_at) and len(link.sent) > cut_at[0] and res["panel-identity"].status == "fail", res["panel-identity"].summary)

    # A lost-tick counter (one byte) that was full before the measurement cannot show a new loss.
    def lost(*values):
        seen = []

        def patch(p: bytearray) -> None:
            p[7] = values[min(len(seen), len(values) - 1)]
            seen.append(1)

        return patch

    res, _, _ = run_patched(cat, patches={0x95: lost(255, 255)})
    m_ = res["metronome-rest"]
    check(
        "lost ticks 255 then 255: CHECK, the summary does not say 'no lost tick', the details say the loss is not known",
        m_.status == "check" and "no lost tick" not in m_.summary and "not known" in m_.summary and ("Lost ticks in that time", "not known (the counter is at its limit, 255)") in [tuple(d) for d in m_.details],
        m_.summary,
    )
    res, _, _ = run_patched(cat, patches={0x95: lost(254, 255)})
    m_ = res["metronome-rest"]
    check("lost ticks 254 then 255: a loss was seen, FAIL", m_.status == "fail" and "1 lost ticks or more" in m_.summary, m_.summary)
    res, _, _ = run_patched(cat, patches={0x95: lost(3, 3)})
    m_ = res["metronome-rest"]
    check("lost ticks 3 then 3: none in the measurement, the 3 from before make it CHECK", m_.status == "check" and "no lost tick" in m_.summary and "3 lost ticks" in m_.summary, m_.summary)

    res, _, _ = run_patched(cat, patches={0x95: lost(3, 0)})
    m_ = res["metronome-rest"]
    check(
        "lost ticks 3 then 0 (another program cleared the counters): CHECK, never PASS, no 'no lost tick', no negative count",
        m_.status == "check" and "were cleared" in m_.summary and "no lost tick" not in m_.summary and not any("-" in str(v) for k, v in m_.details if k == "Lost ticks in that time"),
        f"{m_.status} {m_.summary}",
    )
    res, _, _ = run_patched(cat, patches={0x95: lost(3, 1)})
    m_ = res["metronome-rest"]
    check("lost ticks 3 then 1: one tick was lost after the clear, inside the measurement: FAIL", m_.status == "fail" and "1 lost ticks" in m_.summary, f"{m_.status} {m_.summary}")

    # The clear also sets the conversion count to 0. That alone shows it, also when a fault counter
    # is as high after the clear as it was before.
    def readings(*fns):  # one patch for each reading of the record, the last one repeats
        seen = []

        def patch(p: bytearray) -> None:
            fn = fns[min(len(seen), len(fns) - 1)]
            seen.append(1)
            fn(p)

        return patch

    def fields(**kv):  # conversions at 28, conversions missed at 36, lost ticks at 7
        at = {"conversions": 28, "missed": 36}

        def fn(p: bytearray) -> None:
            for k, v in kv.items():
                if k == "lost":
                    p[7] = v
                else:
                    p[at[k] : at[k] + 4] = v.to_bytes(4, "little")

        return fn

    res, _, ctx = run_patched(cat, patches={0x95: readings(fields(conversions=800000), fields(conversions=4000))})
    m_ = res["metronome-rest"]
    check(
        "the conversion count falls from 800000 to 4000 with all else steady: the counters were cleared, CHECK and never PASS, and the run is no record",
        m_.status == "check" and "were cleared" in m_.summary and "another program" in bringup.why_not_promote(res, ctx.state, None, "2026-12-21T00:00:00.000000Z"),
        f"{m_.status} {m_.summary} / {bringup.why_not_promote(res, ctx.state, None, '2026-12-21T00:00:00.000000Z')}",
    )
    res, _, _ = run_patched(cat, patches={0x95: readings(fields(conversions=800000, lost=1), fields(conversions=4000, lost=1))})
    m_ = res["metronome-rest"]
    check("one lost tick before the clear and one after it: the one after it is inside the measurement, FAIL", m_.status == "fail" and "1 lost ticks" in m_.summary, f"{m_.status} {m_.summary}")
    res, _, _ = run_patched(cat, patches={0x95: readings(fields(missed=0xFFFFFFFF), fields(missed=0))})
    m_ = res["metronome-rest"]
    check("a 32-bit counter that wraps (0xFFFFFFFF to 0) is one new missed conversion, not a clear: FAIL", m_.status == "fail" and "1 missed conversions" in m_.summary and "cleared" not in m_.summary, f"{m_.status} {m_.summary}")
    res, _, ctx = run_patched(cat, patches={0x95: lost(255, 255)})
    check(
        "a run whose lost-tick counter was full before the measurement has no failed check and is still no record",
        not [r.id for r in res.values() if r.status == "fail"] and "lost-tick counter was full" in bringup.why_not_promote(res, ctx.state, None, "2026-12-21T00:00:00.000000Z"),
        bringup.why_not_promote(res, ctx.state, None, "2026-12-21T00:00:00.000000Z"),
    )

    def run_real(patches=None, raw=None):
        link_ = PatchLink(SimLink({"uniform": True}), patches, simulated=False, raw=raw)
        try:
            ctx_ = checks.Context(link_, dict(ANSWERS))
            res_ = checks.run_checks(ctx_, cat)
        finally:
            link_.close()
        return res_, link_, ctx_

    def after_last(link_, opcode: int) -> list:
        return [f.hex() for f in link_.sent[max(i for i, f in enumerate(link_.sent) if f[1] == opcode) + 1 :]]

    def asked(link_, opcode: int) -> int:
        return sum(1 for f in link_.sent if f[1] == opcode)

    WHEN = "2026-12-21T00:00:00.000000Z"
    res, link, ctx = run_real()
    whole = (asked(link, 0x95), asked(link, 0xCA), len(link.sent))
    check(
        "a real port with nothing wrong: no failed check, the run is whole, nothing stopped it, exit status 0",
        failed(res) == [] and not ctx.state.get("link_failed") and bringup.exit_status(len(failed(res)), False, ctx.state) == 0 and whole[0] == 2,
        f"{failed(res)} {whole}",
    )
    check("one failed check on a whole run is exit status 1", bringup.exit_status(1, False, {}) == 1 and bringup.exit_status(0, True, {}) == 1 and bringup.exit_status(0, False, {}) == 0)
    res, link, ctx = run_real({0x95: readings(fields(conversions=800000), fields(conversions=4000))})
    check(
        "a real port: counters cleared by another program end the run (two readings, then no 0x9B and no 0xCA)",
        res["metronome-rest"].status == "check" and asked(link, 0x95) == 2 and after_last(link, 0x95) == [] and res["power-input"].status == "not_run" and "found in use" in res["power-input"].summary,
        f"{after_last(link, 0x95)} {res['power-input'].summary}",
    )
    n_failed = len([r.id for r in res.values() if r.status == "fail"])
    check("that run has no failed check and still exits with status 1", n_failed == 0 and bringup.exit_status(n_failed, False, ctx.state) == 1)
    page = report.build_html({"rig": "r", "by": "b", "when": "w", "link": "l", "simulated": False, "board": None, "rows": None, "have": [], "script": "s"}, cat, res, ctx.trace, ctx.state)
    check("its report says that the run was stopped early, and does not say that nothing needs a decision", "The run was stopped early" in page and "Nothing failed and nothing needs a decision" not in page)
    res, link, ctx = run_real({0x95: readings(fields(conversions=2**32 - 12000, lost=1), fields(conversions=4000, lost=1))})
    m_ = res["metronome-rest"]
    check(
        "a conversion count near its limit that 'wraps' by more than the ticks allow is a clear, not a wrap: the lost tick after it fails",
        m_.status == "fail" and "1 lost ticks" in m_.summary and bool(ctx.state.get("link_failed")),
        f"{m_.status} {m_.summary}",
    )
    def conversions_past_the_limit(extra: int, lost: int):
        """The conversion count starts 100 under its 32-bit limit and grows as the ticks do, plus `extra`."""
        t_first = []

        def patch(p: bytearray) -> None:
            t = int.from_bytes(p[8:12], "little")
            t_first.append(t)
            grown = (t - t_first[0]) + (extra if len(t_first) > 1 else 0)
            p[28:32] = ((2**32 - 100 + grown) & 0xFFFFFFFF).to_bytes(4, "little")
            p[7] = lost

        return patch

    res, link, ctx = run_real({0x95: conversions_past_the_limit(200, lost=1)})
    m_ = res["metronome-rest"]
    check(
        "conversions that grow by 200 more than the ticks did are a clear, not a wrap: the lost tick counted after it fails, and the run is stopped",
        m_.status == "fail" and "1 lost ticks" in m_.summary and "cleared" in ctx.state.get("link_failed", ""),
        f"{m_.status} {m_.summary} / {ctx.state.get('link_failed')}",
    )
    res, link, ctx = run_real({0x95: conversions_past_the_limit(0, lost=1)})
    m_ = res["metronome-rest"]
    check(
        "the same with conversions that grow exactly as the ticks: a true wrap, the lost tick is from before, CHECK, the run goes on",
        m_.status == "check" and "1 lost ticks" in m_.summary and not ctx.state.get("link_failed") and asked(link, 0x9B) == 1,
        f"{m_.status} {m_.summary} / {ctx.state.get('link_failed')}",
    )

    # During the reading of the panels' records another sweep starts (another program).
    def other_sweep_from_panel_3(p: bytearray, link_) -> None:
        sent = link_.sent[-1]
        if len(sent) == 3 and sent[2] >= 3:
            p[1] = (p[1] + 1) & 0xFF  # the sweep id of a panel's record

    res, link, ctx = run_real({0xDE: other_sweep_from_panel_3})
    s_ = res["panel-identity"].summary
    check(
        "a real port: a panel record of another sweep ends the run there; panels 1 and 2 are kept, panel 4 on is not asked",
        res["panel-identity"].status == "fail" and "another sweep" in s_ and sorted(ctx.state.get("identity", {})) == [1, 2] and link.sent[-1] == bytes([2, 0xDE, 3]) and res["panel-replies"].status == "not_run",
        f"{s_} {link.sent[-1].hex()} {sorted(ctx.state.get('identity', {}))}",
    )

    def refuse_sweep(reply: bytes) -> bytes:  # the controller refuses the sweep: a status that is not "display active"
        return bytes([2, 1, 0xD0])

    res, link, ctx = run_real(raw={0xD0: refuse_sweep})
    check(
        "a real port: a refused identity sweep (for example a file transfer is going on) ends the run with no further request",
        res["panel-identity"].status == "fail" and "not idle" in res["panel-identity"].summary and after_last(link, 0xD0) == [] and res["panel-replies"].status == "not_run",
        f"{res['panel-identity'].summary} {after_last(link, 0xD0)}",
    )

    def tail_cut(p: bytearray) -> None:
        del p[3:]

    res, link, ctx = run_real({0xD8: tail_cut})
    check(
        "a real port: a temperature table that does not decode ends the run too (one rule for every command)",
        res["panel-temperature"].status == "fail" and after_last(link, 0xD8) == [] and asked(link, 0x95) == 0 and "does not decode" in ctx.state.get("link_failed", ""),
        f"{after_last(link, 0xD8)} {ctx.state.get('link_failed')}",
    )

    res, link, ctx = run_real({0x95: or_byte(1, 0x01)})  # the metronome says frames are being sent
    check(
        "a real port: a display that started during the run ends it at the first reading, and the run is no record",
        res["metronome-rest"].status != "pass" and asked(link, 0x95) == 1 and after_last(link, 0x95) == [] and res["power-input"].status == "not_run" and "a display is running" in bringup.why_not_promote(res, ctx.state, None, WHEN) and bringup.exit_status(0, False, ctx.state) == 1,
        f"{res['metronome-rest'].status} {asked(link, 0x95)} {after_last(link, 0x95)} {bringup.why_not_promote(res, ctx.state, None, WHEN)}",
    )

    def display_from(n: int):  # the health record says a display runs, from the n-th reading on
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) >= n:
                p[1] |= 0x04  # health flags, bit 2 = a display runs

        return patch

    res, link, ctx = run_real({0xCA: display_from(whole[1])})
    check(
        "a real port: a display seen only in the last health reading (the load check) stops the run: no record, exit status 1",
        "a display is running" in ctx.state.get("link_failed", "") and bringup.why_not_promote(res, ctx.state, None, WHEN) != "" and bringup.exit_status(0, False, ctx.state) == 1 and after_last(link, 0xCA) == [],
        f"{ctx.state.get('link_failed')} / {bringup.why_not_promote(res, ctx.state, None, WHEN)}",
    )
    res, link, ctx = run_real({0xCA: display_from(1)})
    check(
        "a real port: a display seen in the health reading before the identity sweep: the sweep command is not sent",
        "a display is running" in ctx.state.get("link_failed", "") and bytes([2, 0xD0, 2]) not in link.sent and asked(link, 0xCA) == 1 and after_last(link, 0xCA) == [],
        f"{ctx.state.get('link_failed')} {asked(link, 0xCA)} {[f.hex() for f in link.sent[-4:]]}",
    )

    def sweep_of_another(p: bytearray, link_) -> None:
        if len(link_.sent[-1]) == 2 and any(f == bytes([2, 0xD0, 2]) for f in link_.sent):
            p[4] = (p[4] + 5) & 0xFF  # the sweep id of the state record

    res, link, ctx = run_real({0xDE: sweep_of_another})
    check(
        "a real port: an identity sweep that is not this run's (another program) ends the run with no further request",
        res["panel-identity"].status == "fail" and "Another program" in res["panel-identity"].summary and after_last(link, 0xDE) == [] and res["panel-replies"].status == "not_run",
        f"{res['panel-identity'].summary} {after_last(link, 0xDE)}",
    )

    def mode_cut(p: bytearray) -> None:
        del p[6:]

    res, link, ctx = run_real({0x1E: mode_cut})
    check(
        "a real port: a mode record that does not decode ends the run: it is not known whether a display runs",
        asked(link, 0x1E) == 1 and after_last(link, 0x1E) == [] and "operating mode" in ctx.state.get("link_failed", "") and "does not decode" in ctx.state.get("link_failed", ""),
        f"{after_last(link, 0x1E)} {ctx.state.get('link_failed')}",
    )

    # A request of the identity series that gets no usable reply: the identities read before it are kept.
    holder = {}

    def late_for_panel_3(reply: bytes) -> bytes:
        sent = holder["link"].sent[-1]
        if len(sent) == 3 and sent[2] == 3:
            raise LinkError("the answer came too late (test)")
        return reply

    for real in (True, False):
        link = PatchLink(SimLink({"uniform": True}), simulated=not real, raw={0xDE: late_for_panel_3})
        holder["link"] = link
        try:
            ctx = checks.Context(link, dict(ANSWERS))
            res = checks.run_checks(ctx, cat)
        finally:
            link.close()
        s_ = res["panel-identity"].summary
        check(
            f"{'a real port' if real else 'the simulated controller'}: a lost reply for panel 3 keeps the identities of panels 1 and 2 and names the panels not asked",
            res["panel-identity"].status == "fail" and sorted(ctx.state.get("identity", {})) == [1, 2] and "came too late" in s_ and "Not asked: panel 4, 5" in s_ and not report.record_complete(ctx.state),
            f"{sorted(ctx.state.get('identity', {}))} {s_}",
        )

    # The reply record must fit the arena on every path, also when no reply is bad.
    def good_replies(panels=None, counts_for=None):
        def fn(p: bytearray) -> None:
            p[4:8] = (100).to_bytes(4, "little")
            p[8:12] = (100).to_bytes(4, "little")
            if panels is not None:
                p[2] = panels
            if counts_for is not None:
                p[3] = counts_for
                del p[69 + 2 * counts_for :]

        return fn

    res, _, _ = run_patched(cat, patches={0xD4: good_replies()})
    check("100 replies, all good, on a record that fits the arena passes", res["panel-replies"].status == "pass", res["panel-replies"].summary)
    res, _, _ = run_patched(cat, patches={0xD4: good_replies(panels=1)})
    check("the same on a record for 1 position, on an arena of 20, fails", res["panel-replies"].status == "fail" and "must agree" in res["panel-replies"].summary, res["panel-replies"].summary)
    res, _, _ = run_patched(cat, patches={0xD4: good_replies(counts_for=0)})
    check("the same on a record with no counts per panel fails", res["panel-replies"].status == "fail" and "does not fit itself" in res["panel-replies"].summary, res["panel-replies"].summary)

    # Firmware that does not report the rows it drives: the script cannot say that a silent position is in a named row.
    def no_rows_setting(p: bytearray) -> None:
        p[0] = 1  # the older build record: it does not say which rows the controller drives

    res, _, _ = run_bench(bad_on(range(21, 41)), more={0xCB: no_rows_setting})
    s_ = res["panel-replies"].summary
    check(
        "firmware without the row setting: silent positions are named, and no panel is said to be in a named row",
        res["panel-replies"].status == "fail" and "does not say which rows it drives" in s_ and "in the rows you named" not in s_,
        f"{res['firmware'].summary} / {s_}",
    )

    res, link, _ = run_patched(cat, late={0xD8})
    check("the simulated controller goes on after a late reply, so the other checks are still shown", res["metronome-rest"].status != "not_run" and any(f[1] == 0x95 for f in link.sent))
    rc = subprocess.run([sys.executable, str(ROOT / "rig" / "bringup" / "bringup.py"), "--sim", "--sa"], capture_output=True, text=True)
    check("a flag cut short (--sa for --save-record) is refused", rc.returncode == 2 and "unrecognized arguments" in rc.stderr, rc.stderr[-200:])
    rc = subprocess.run([sys.executable, str(ROOT / "rig" / "bringup" / "bringup.py"), "--sim", "--pa"], capture_output=True, text=True)
    check("a flag cut short (--pa for --panel-query) is refused", rc.returncode == 2 and "unrecognized arguments" in rc.stderr, rc.stderr[-200:])


    def contract_of_nothing(p: bytearray) -> None:
        p[10:14] = bytes(4)

    res, _, _ = run_patched(cat, patches={0x9B: contract_of_nothing})
    check("a USB-C contract of 0 V and 0 A fails", res["power-input"].status == "fail", res["power-input"].summary)

    def one_tick_per_frame(p: bytearray) -> None:
        p[10:12] = (1).to_bytes(2, "little")

    res, _, _ = run_patched(cat, patches={0x1E: one_tick_per_frame})
    check("a mode record whose rates do not fit each other fails", res["mode-after-boot"].status == "fail", res["mode-after-boot"].summary)
    link = PatchLink(SimLink({"uniform": True}), {0x1E: or_byte(7, 0x01)}, simulated=False)
    try:
        ctx = checks.Context(link, dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        link.close()
    after_mode = link.sent[max(i for i, f in enumerate(link.sent) if f[1] == 0x1E) + 1 :]
    check(
        "a display that runs on a real arena: the script sends no more commands, and does not send Stop",
        not after_mode and all(res[k].status == "not_run" for k in ("panels-present", "panel-identity", "metronome-rest", "power-input", "controller-load")),
        f"{[f.hex() for f in after_mode]} {res['power-input'].summary}",
    )
    rc, out = run_main(["--sim", "--save-record"])
    check("--sim with --save-record is refused", rc == 2 and "real controller" in out, out[-200:])
    rc, out = run_main(["--cabling"])
    check("--cabling says not to connect a kit yet, and why", "DO NOT CONNECT A KIT YET" in out and "inputs" in out)

    def sweep_ack_empty(p: bytearray) -> None:
        del p[:]

    res, _, ctx = run_patched(cat, patches={0xD0: sweep_ack_empty})
    check("an empty answer to the sweep command fails Panel identity", res["panel-identity"].status == "fail" and not report.record_complete(ctx.state), res["panel-identity"].summary)

    def replies_none_good(p: bytearray) -> None:
        p[4:8] = (42).to_bytes(4, "little")
        p[28:32] = (42).to_bytes(4, "little")  # all 42 missing while a stored pattern played

    res, _, _ = run_patched(cat, patches={0xD4: replies_none_good})
    check("42 replies checked, none good (missing after PSRAM frames) fails", res["panel-replies"].status == "fail" and "not one good" in res["panel-replies"].summary, res["panel-replies"].summary)

    def replies(checked: int, match: int, absent: int = 0):
        def fn(p: bytearray) -> None:
            p[4:8] = checked.to_bytes(4, "little")
            p[8:12] = match.to_bytes(4, "little")
            p[36:40] = absent.to_bytes(4, "little")

        return fn

    res, _, _ = run_patched(cat, patches={0xD4: replies(42, 0)})
    check("42 replies checked and not one good fails", res["panel-replies"].status == "fail" and "not one good" in res["panel-replies"].summary, res["panel-replies"].summary)
    res, _, _ = run_patched(cat, patches={0xD4: replies(42, 40)})
    check("42 replies checked, 40 good, none counted bad: the counters do not add up (CHECK)", res["panel-replies"].status == "check" and "add up" in res["panel-replies"].summary, res["panel-replies"].summary)
    res, _, _ = run_patched(cat, patches={0xD4: replies(100, 95, 5)})
    check("100 replies checked, 95 good and 5 from empty positions pass", res["panel-replies"].status == "pass", res["panel-replies"].summary)

    def mode_zero_rate(p: bytearray) -> None:
        p[8:10] = bytes(2)

    res, _, _ = run_patched(cat, patches={0x1E: mode_zero_rate})
    check("a mode record with a rate of 0 fails", res["mode-after-boot"].status == "fail", res["mode-after-boot"].summary)

    class FullDisk:
        def write(self, text):
            raise OSError("no space left on device")

        def flush(self):
            pass

    link = PatchLink(SimLink({"uniform": True}))
    try:
        ctx = checks.Context(link, dict(ANSWERS))
        ctx.trace_file = FullDisk()
        res = checks.run_checks(ctx, cat)
    finally:
        link.close()
    check(
        "a command log that cannot be written is noted, and the run may not become the rig's record",
        "no space" in ctx.state.get("trace_lost", "") and not report.record_complete(ctx.state) and "log of this run" in bringup.why_not_promote(res, ctx.state, None, "2026-12-21T00:00:00.000000Z"),
        str(ctx.state.get("trace_lost")),
    )

    def other_sweep(p: bytearray) -> None:
        if len(p) == 62:
            p[1] ^= 0x01

    res, _, ctx = run_patched(cat, patches={0xDE: other_sweep})
    check(
        "an identity answer of another sweep is not taken as a reading of this run",
        res["panel-identity"].status == "fail" and res["panels-same"].status == "not_run" and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def read_inv(answer):
        return checks._read_inventory(checks.Context(ScriptLink(answer), {}))

    inv = read_inv(lambda f: inventory_page(40, f[2] if len(f) > 2 else 0, 32 if (f[2] if len(f) > 2 else 0) == 0 else 8))
    check("an inventory of 40 positions is read in two pages", inv is not None and len(inv["entries"]) == 40 and [e["panel"] for e in inv["entries"]] == list(range(1, 41)))
    check("an inventory whose second page repeats the first is refused", read_inv(lambda f: inventory_page(40, 0, 32)) is None)
    check("an inventory whose pages disagree on the count is refused", read_inv(lambda f: inventory_page(40 if len(f) == 2 else 39, f[2] if len(f) > 2 else 0, 32 if len(f) == 2 else 7)) is None)

    # ── 4c. SerialLink against a stand-in for pyserial (no port is opened) ──
    print("== SerialLink (stand-in for pyserial)")
    link_mod.RESYNC_QUIET_S, link_mod.RESYNC_MAX_S = 0.02, 0.2

    class InterruptedSerial(FakeSerialModule):
        def read(self, n: int = 1) -> bytes:
            raise KeyboardInterrupt

    stopped = InterruptedSerial()
    try:
        SerialLink("/dev/fake-port", serial_module=stopped)
        interrupted = False
    except KeyboardInterrupt:
        interrupted = True
    check("Ctrl-C while the port is opened: the port is closed and the interrupt goes on", interrupted and stopped.closed)
    class ChattySerial(FakeSerialModule):
        def read(self, n: int = 1) -> bytes:
            return b"\x55" * n  # something keeps sending

    chatty = ChattySerial()
    try:
        SerialLink("/dev/fake-port", serial_module=chatty)
        refused_busy = ""
    except LinkError as e:
        refused_busy = str(e)
    check("a port that never becomes quiet is refused, closed, and nothing is written to it", "did not become quiet" in refused_busy and chatty.closed and not chatty.tx, refused_busy)
    reply = bytes([4, 0, 0xC2, 1, 0x80])
    fake = FakeSerialModule()
    ser = SerialLink("/dev/fake-port", serial_module=fake)
    fake.rx += b"\xffboot: hello\n" + reply
    got = ser.request(wire.encode_get_controller_info(), timeout=0.5)
    check("a diagnostic text line before a reply is skipped", got == reply and bytes(fake.tx) == bytes([1, 0xC2]) and fake.opened == ["/dev/fake-port"], got.hex(" "))
    check("the port is opened for this program alone (exclusive)", fake.exclusive is True)
    try:
        ser.request(wire.encode_get_controller_info(), timeout=0.1)
        timed_out = False
    except LinkError:
        timed_out = True
    check("no reply in time is a LinkError", timed_out)
    fake.rx += b"\x05\x00"  # the start of a late reply
    ser.resync()
    check("resync throws away what was still on the line", len(fake.rx) == 0)
    fake.fail_read = True
    try:
        ser.request(wire.encode_get_controller_info(), timeout=0.1)
        wrapped = False
    except LinkError as e:
        wrapped = "serial port failed" in str(e)
    check("a port that fails while reading is a LinkError, not a crash", wrapped)
    ser.close()
    check("close closes the port", fake.closed)
    try:
        SerialLink("/dev/fake-port", serial_module=FakeSerialModule(fail_open=True))
        refused = False
    except LinkError as e:
        refused = "could not open" in str(e)
    check("a port that cannot be opened is a LinkError that names it", refused)

    # ── 4d. the rig's hardware record: when a run may replace it ──
    print("== hardware record")
    real_serial = bringup.SerialLink
    tmp = Path(tempfile.mkdtemp(prefix="bringup-record-"))
    try:
        sim_options = {"uniform": True}
        mac = [None]

        def fake_port(port):  # stands in for SerialLink: a "real" run on the simulated controller
            def set_mac(p: bytearray) -> None:
                if mac[0]:
                    p[2:8] = bytes(mac[0])

            return PatchLink(SimLink(sim_options), {0xC2: set_mac}, simulated=False)

        bringup.SerialLink = fake_port
        base = ["--port", "fake", "--yes", "--rig", "rig1", "--board", "10-10-v2", "--rigs-dir", str(tmp)]
        rig_record = tmp / "rig1" / "hardware.yaml"

        def last_run() -> Path:
            return sorted((tmp / "rig1" / "reports").iterdir(), key=lambda d: d.stat().st_mtime)[-1]

        save = base + ["--panel-query", "--save-record"]
        rc, out = run_main(base + ["--panel-query"])
        st = statuses(last_run())
        check(
            "a real run without --save-record keeps its record in the run folder and does not touch the rig's",
            rc == 0 and st["hardware-record"] == "pass" and (last_run() / "hardware.yaml").exists() and not rig_record.exists(),
            out[-400:],
        )
        rc, out = run_main(base + ["--save-record"])
        st = statuses(last_run())
        check(
            "--save-record without the panel query: the record is not complete, so the rig gets none, and the exit status says so",
            rc == 1 and "NOT replaced" in out and st["hardware-record"] == "check" and st["panel-identity"] == "not_run" and not rig_record.exists(),
            out[-400:],
        )
        (tmp / "rig1" / "hardware.yaml.lock").write_text("", encoding="utf-8")
        rc, out = run_main(save)
        check(
            "while another run holds the rig's lock, the record is not written",
            statuses(last_run())["hardware-record"] == "check" and not rig_record.exists() and (tmp / "rig1" / "hardware.yaml.lock").exists(),
            out[-400:],
        )
        (tmp / "rig1" / "hardware.yaml.lock").unlink()
        rc, out = run_main(save)
        first = rig_record.read_text(encoding="utf-8") if rig_record.exists() else ""
        check(
            "a complete run with no failure writes the rig's record, the same as its own copy, and leaves no lock",
            rc == 0
            and statuses(last_run())["hardware-record"] == "pass"
            and first != ""
            and first == (last_run() / "hardware.yaml").read_text(encoding="utf-8")
            and not (tmp / "rig1" / "hardware.yaml.lock").exists(),
            out[-400:],
        )
        time.sleep(1.1)  # run folders are named by the second
        rc, out = run_main(save)
        before = last_run() / "hardware-before.yaml"
        check(
            "the next complete run replaces the record and keeps the one that was there",
            statuses(last_run())["hardware-record"] == "pass" and before.exists() and before.read_text(encoding="utf-8") == first and rig_record.read_text(encoding="utf-8") != first,
            out[-400:],
        )
        first = rig_record.read_text(encoding="utf-8")
        sim_options = {"uniform": True, "absent": [7]}
        rc, out = run_main(save)
        check(
            "a run with a failed check leaves the rig's record as it was and keeps its own",
            rc == 1 and statuses(last_run())["hardware-record"] == "check" and rig_record.read_text(encoding="utf-8") == first and "panels_missing: [7]" in (last_run() / "hardware.yaml").read_text(encoding="utf-8"),
            out[-400:],
        )
        sim_options = {"uniform": True}
        mac[0] = [0x04, 0xE9, 0xE5, 0x00, 0x00, 0x01]
        rc, out = run_main(save)
        html_text = (last_run() / "report.html").read_text(encoding="utf-8")
        check(
            "another controller under the same rig name does not replace the record",
            statuses(last_run())["hardware-record"] == "check" and rig_record.read_text(encoding="utf-8") == first and "another controller" in html_text,
            out[-400:],
        )
        mac[0] = None

        def refused(text: str, why: str) -> bool:
            rig_record.write_text(text, encoding="utf-8")
            run_main(save)
            return statuses(last_run())["hardware-record"] == "check" and rig_record.read_text(encoding="utf-8") == text and why in (last_run() / "report.html").read_text(encoding="utf-8")

        check("a record of a newer script is not replaced", refused(first.replace("schema: 1", "schema: 99"), "newer version"))
        check("a file that this script did not write is not replaced", refused("board: something else\n", "not a hardware record"))
        check("a record that names no controller is not replaced", refused("kind: g6-rig-hardware\nschema: 1\nowner: somebody\n", "names no controller"))
        check("a record with a key twice is not replaced", refused(first + "schema: 99\n", "not a hardware record"))
        check("a record of a later run is not replaced", refused(re.sub(r'^run_utc: .*$', 'run_utc: "2099-01-01T00:00:00.000000Z"', first, flags=re.M), "later run"))
        check("a record that does not say which run wrote it is not replaced", refused(re.sub(r'^run_utc: .*\n', '', first, flags=re.M), "which run wrote it") and refused(re.sub(r'^run: .*\n', '', first, flags=re.M), "which run wrote it"))
        check("a record whose run time is not in the one layout is not replaced", refused(re.sub(r'^run_utc: .*$', 'run_utc: "0000"', first, flags=re.M), "which run wrote it"))
        check("a record with two controller ids is not replaced", refused(first.replace("controller:\n", 'controller:\n  id: "04:E9:E5:00:00:09"\n', 1), "not a hardware record"))
        _, _, ctx_ok = run_patched(cat)  # a complete reading of the same controller
        older = "2026-01-01T00:00:00.000000Z"
        check(
            "the order of two runs is their start in UTC, not the folder name",
            "later run" in bringup.why_not_promote({}, ctx_ok.state, first, older) and bringup.why_not_promote({}, ctx_ok.state, first, "2099-01-01T00:00:00.000000Z") == "",
        )
        leftovers = [f.name for f in (tmp / "rig1").rglob("*.tmp-*")]
        check("no temporary file is left behind", not leftovers, str(leftovers))
        a = bringup.make_run_dir(tmp / "rig2", "2026-12-21_120000")
        b = bringup.make_run_dir(tmp / "rig2", "2026-12-21_120000")
        check("two runs in one second get two folders", a != b and a.is_dir() and b.is_dir(), f"{a.name} {b.name}")
    finally:
        bringup.SerialLink = real_serial
        shutil.rmtree(tmp, ignore_errors=True)
    res, _, _ = run_patched(cat, dead={0xC2})
    check("no answer at all: Connect fails and the rest is NOT RUN", res["connect"].status == "fail" and all(r.status == "not_run" for k, r in res.items() if k != "connect"))

    # ── 5. report helpers, and what the module scope imports ──
    print("== report and imports")
    check("text is escaped and backticks become code", report.rich("a <b> `x<y`") == "a &lt;b&gt; <code>x&lt;y</code>")
    y = report.to_yaml({"a": "10-10 v2", "b": [1, 2], "c": {"d": True, "e": None}, "f": [{"g": "yes"}], "h": "plain"})
    check("a line break in a name stays inside its quotes in the record", report.to_yaml({"by": "Ana\nschema: 99"}) == 'by: "Ana\\nschema: 99"', report.to_yaml({"by": "Ana\nschema: 99"}))
    check("the YAML writer quotes what is not a plain word", 'a: "10-10 v2"' in y and "b: [1, 2]" in y and "d: true" in y and "e: null" in y and '- g: "yes"' in y and "h: plain" in y, y)
    proc = subprocess.run(
        [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(BRINGUP)!r}); import bringup; print('serial' in sys.modules)"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    check("importing the script loads no serial module", proc.returncode == 0 and proc.stdout.strip() == "False", proc.stdout + proc.stderr)

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks pass")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
