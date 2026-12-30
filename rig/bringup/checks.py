"""checks.py: the bring-up's checks and the runner.

The catalog (what each check is, what proves it, what it needs) is data: checks.toml.
This module holds the code of the checks that are built, keyed by the catalog id, and the
runner that decides for each catalog row: run it, or mark it NOT RUN with the reason.

Every check that is built today only READS, with one exception that the tester must allow:
the panel identity check sends one query to every panel (see check_panel_identity). No check
shows a frame, drives an output, or changes anything stored on the controller, the panels or
the SD card.

Standard library only.
"""

from __future__ import annotations

import json
import re
import time
import tomllib
import traceback
from dataclasses import dataclass, field
from pathlib import Path

import wire
from link import LinkError

HERE = Path(__file__).resolve().parent
CATALOG = HERE / "checks.toml"

PASS, FAIL, CHECK, NOT_RUN = "pass", "fail", "check", "not_run"
STATUS_WORD = {PASS: "PASS", FAIL: "FAIL", CHECK: "CHECK", NOT_RUN: "NOT RUN"}

REQUIRED_FIELDS = ("id", "group", "function", "script", "user", "proof", "equipment", "who", "commands", "firmware", "built")
DEFAULTS = {"needs_bits": [], "fills_in": False, "writes": False, "firmware_note": "", "what": "", "means": "", "drives": None}
RUNS = ("quick", "extended", "special")  # [plan]: in which run a check is
PLAN_KITS = ("none", "any", "ad3")  # [plan]: which cabling a check needs
# The connectors of the controller that a test kit must reach.
CONNECTORS = ("Analog In 1", "Analog In 2", "Analog Out", "Digital IO 1", "Digital IO 2", "Digital IO 3", "Digital IO 4")

# Limits. One place, so a reviewer can find and change them.
TEMP_MIN_C, TEMP_MAX_C = 10.0, 70.0
TEMP_AGE_UNKNOWN_S = 25.4  # the controller's age byte stops here: "25.4 s or more"
LOAD_MAX_PERMILLE = 900  # pass below this
HELD_MAX_SHARE = 0.01
# The metronome rate is one build constant, fixed at 8 kHz (owner, 2026-12-21; the 12 kHz build is
# dropped). The contract says a host relies on the record's field, not on this number: the
# arithmetic below uses the rate the controller reports, and another rate is CHECK, not FAIL.
METRONOME_HZ = 8000
TICK_ISR_MAX_US = 40  # longest tick interrupt at METRONOME_HZ (bench request, section 3)
RATE_INTERVAL_S = 1.0  # the two metronome readings are this far apart
RATE_TOLERANCE = 0.05  # ticks and samples per second: within 5 % of nominal
SAMPLES_PER_S = 1000
STATUS_DISPLAY_ACTIVE = 10  # controller status: the command needs the display stopped

# Waits. A controller is silent for about 6.2 s after a reset and up to 3.4 s in one
# fingerprint step; a fingerprint sweep with every panel failing takes 102 s on 30 panels
# (js/arena-session.js, BOOT_GATE_DEFAULTS).
REQUEST_TIMEOUT_S = 10.0  # a reply can wait behind two fingerprint steps of 3.4 s each
FIRST_REQUEST_TIMEOUT_S = 25.0  # the page's own limit for silence while the controller starts
SCAN_WAIT_S = 120.0
IDENTITY_WAIT_S = 60.0

PRESENT = wire.PANEL_PRESENT  # inventory statuses of a panel that answered the scan
FINGERPRINTED = wire.PANEL_FINGERPRINTED  # only these carry a firmware fingerprint


# ── catalog ──────────────────────────────────────────────────────────────────────────────


def load_catalog(path: Path = CATALOG) -> dict:
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    checks = []
    for row in raw.get("check", []):
        c = dict(DEFAULTS)
        c.update(row)
        c["needs_bits"] = list(c["needs_bits"])
        # The run plan of this check: which run, seconds in each run, which cabling.
        row = raw.get("plan", {}).get(c.get("id"))
        ok = isinstance(row, list) and len(row) == 4 and isinstance(row[1], int) and isinstance(row[2], int)
        c["run"], c["quick_s"], c["extended_s"], c["kit"] = row if ok else (None, 0, 0, None)
        checks.append(c)
    return {
        "groups": dict(raw.get("groups", {})),
        "checks": checks,
        "runs": dict(raw.get("runs", {})),
        "kits": list(raw.get("kit", [])),
        "person": dict(raw.get("person", {})),
        "plan_ids": list(raw.get("plan", {})),
    }


def run_seconds(cat: dict, run: str, kit: str) -> dict:
    """The time of one run with one kit ("ad3" or "plain"): checks, the person, the sum."""
    col = "quick_s" if run == "quick" else "extended_s"
    checks = sum(c[col] for c in cat["checks"] if c["run"] in (("quick",) if run == "quick" else ("quick", "extended")) and (c["kit"] != "ad3" or kit == "ad3"))
    person = cat["person"].get("questions", 0) + cat["person"].get(f"connect_kit_{kit}", 0)
    return {"checks": checks, "person": person, "total": checks + person}


def run_text(c: dict) -> str:
    """Where a check is in the run plan, in a few words (for the table and the list)."""
    if c["run"] == "special":
        return "on request"
    only = ", AD3 kit only" if c["kit"] == "ad3" else ""
    if c["run"] == "extended":
        return f"extended run only: {c['extended_s']} s{only}"
    longer = f" ({c['extended_s']} s in the extended run)" if c["extended_s"] != c["quick_s"] else ""
    return f"{c['quick_s']} s{longer}{only}"


def catalog_problems(cat: dict) -> list[str]:
    """What is wrong with the catalog, as sentences. Empty when it is sound."""
    out = []
    seen = set()
    for c in cat["checks"]:
        cid = c.get("id", "?")
        for f in REQUIRED_FIELDS:
            if f not in c or (f not in ("user", "built") and not str(c[f]).strip()):
                out.append(f"{cid}: field '{f}' is missing or empty")
        if cid in seen:
            out.append(f"{cid}: the id is used twice")
        seen.add(cid)
        if c.get("group") not in cat["groups"]:
            out.append(f"{cid}: group '{c.get('group')}' is not in [groups]")
        if c.get("who") not in ("alone", "person"):
            out.append(f"{cid}: who must be 'alone' or 'person'")
        if c.get("built"):
            if cid not in CHECKS:
                out.append(f"{cid}: marked built, but checks.py has no code for it")
            if not c.get("what") or not c.get("means"):
                out.append(f"{cid}: a built check needs 'what' and 'means' for the report")
            if c.get("writes") and cid != "hardware-record":
                out.append(f"{cid}: a built check must not write yet")
        elif cid in CHECKS:
            out.append(f"{cid}: checks.py has code for it, but the catalog says it is not built")
        for bit in c.get("needs_bits", []):
            if bit not in wire.FEATURE_TEXT:
                out.append(f"{cid}: feature bit {bit} has no name in wire.FEATURE_TEXT")
        if c.get("run") not in RUNS or c.get("kit") not in PLAN_KITS:
            out.append(f"{cid}: [plan] needs a row [run, seconds, seconds, kit] with run in {RUNS} and kit in {PLAN_KITS}")
        elif c["run"] == "quick" and not 0 < c["quick_s"] <= c["extended_s"]:
            out.append(f"{cid}: a check of the standard run needs its seconds, and not fewer in the extended run")
        elif c["run"] == "extended" and (c["quick_s"] or not c["extended_s"]):
            out.append(f"{cid}: a check of the extended run only needs 0 s in the standard run and its seconds in the extended run")
        elif c["run"] == "special" and (c["quick_s"] or c["extended_s"]):
            out.append(f"{cid}: a check on request takes no time in the two runs")
        elif c["built"] and c["kit"] != "none":
            out.append(f"{cid}: a built check must not need cabling yet")
        # A check that uses the kit says which connectors it makes outputs, step by step
        # (`drives`). In the kit without an AD3 a cable joins two ports of the controller: the
        # two ends must never be outputs in the same step. Digital IO 3 and 4 share one
        # direction line, so one of them as an output makes the other one an output too.
        if c.get("kit") in ("any", "ad3") and not isinstance(c.get("drives"), list):
            out.append(f"{cid}: a check that uses the kit needs `drives` (the connectors it makes outputs in each step; [] for none)")
        elif c.get("kit") == "any":
            plain = next((k for k in cat.get("kits", []) if k.get("id") == "plain"), {"connect": []})
            for step in c["drives"]:
                out_now = set(step) | ({"Digital IO 3", "Digital IO 4"} if {"Digital IO 3", "Digital IO 4"} & set(step) else set())
                unknown = [name for name in step if name not in CONNECTORS]
                if unknown:
                    out.append(f"{cid}: `drives` names '{unknown[0]}', which is not a connector")
                for a, b, _why in plain["connect"]:
                    ends = [name for name in CONNECTORS if re.search(rf"\b{name}\b", a) or re.search(rf"\b{name}\b", b)]
                    if len(ends) == 2 and set(ends) <= out_now:
                        out.append(f"{cid}: in the kit without an AD3, {ends[0]} and {ends[1]} are joined by a cable and would both be outputs in one step")
    for pid in cat.get("plan_ids", []):
        if pid not in seen:
            out.append(f"[plan] has a row for '{pid}', which is not a check")
    # The limits of the owner (2026-12-21): 15 minutes, 25 minutes with an AD3, each kit connected once.
    for run, kit in (("quick", "ad3"), ("quick", "plain"), ("extended", "ad3")):
        limit = cat.get("runs", {}).get(run, {}).get("minutes")
        if not limit:
            out.append(f"[runs.{run}] needs its limit in minutes")
        elif run_seconds(cat, run, kit)["total"] > limit * 60:
            out.append(f"the {run} run with the {kit} kit takes {run_seconds(cat, run, kit)['total']} s, more than its {limit} minutes")
    kits = {k.get("id"): k for k in cat.get("kits", [])}
    for kid in ("ad3", "plain"):
        if kid not in kits:
            out.append(f"[[kit]] '{kid}' is missing")
            continue
        ends = [end for row in kits[kid].get("connect", []) for end in row[:2]]
        for name in CONNECTORS:
            n = sum(1 for end in ends if re.search(rf"\b{name}\b", end))
            if n != 1:
                out.append(f"kit '{kid}': {name} is connected {n} times (each connector of the controller once)")
    return out


# ── results and context ──────────────────────────────────────────────────────────────────


@dataclass
class Result:
    id: str
    status: str
    summary: str
    details: list = field(default_factory=list)  # [(label, value)]
    notes: list = field(default_factory=list)  # [sentence]
    table: dict | None = None  # {"head": [...], "rows": [[...]]}

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "summary": self.summary,
            "details": [list(d) for d in self.details],
            "notes": list(self.notes),
            "table": self.table,
        }


class Context:
    """What a check gets: the link, the tester's answers, and what earlier checks read."""

    def __init__(self, link, answers: dict) -> None:
        self.link = link
        self.answers = answers
        self.state: dict = {}
        self.trace: list[dict] = []
        self.t0 = time.monotonic()
        self.progress = None  # callable(text), set by the caller
        self.trace_file = None  # an open text file: every exchange is appended as one JSON line

    def ask(self, frame: bytes, what: str, timeout: float = REQUEST_TIMEOUT_S) -> dict:
        """Send one request. Returns the decoded reply. Raises LinkError when there is none.

        The request goes into the trace before it is sent, so one that gets no reply is still
        there. After a lost or wrong reply the link is brought back to a frame boundary.
        """
        entry = {"t": round(time.monotonic() - self.t0, 3), "what": what, "tx": frame.hex(" "), "rx": ""}
        self.trace.append(entry)
        self._log({"n": len(self.trace), "t": entry["t"], "what": what, "tx": entry["tx"]})
        try:
            try:
                reply = self.link.request(frame, timeout=timeout)
            except LinkError as e:
                entry["error"] = str(e)
                self.link.resync()
                raise
            entry["rx"] = reply.hex(" ")
            r = wire.decode_response(reply)
            problem = ""
            if r is None:
                problem = f"{what}: the reply is not a whole frame"
            elif r["echo_cmd"] != frame[1]:
                problem = f"{what}: the reply is for command 0x{r['echo_cmd']:02X}, not 0x{frame[1]:02X}"
            if problem:
                entry["error"] = problem
                self.link.resync()
                raise LinkError(problem)
            return r
        finally:
            done = {"n": len(self.trace), "t": round(time.monotonic() - self.t0, 3), "rx": entry["rx"]}
            if "error" in entry:
                done["error"] = entry["error"]
            self._log(done)

    def _log(self, entry: dict) -> None:
        """Append one line to the run's trace file now. A request is written before it is
        sent and its reply after, with the same number `n`, so a run that hangs or is stopped
        still leaves the command it was waiting on."""
        if self.trace_file:
            try:
                self.trace_file.write(json.dumps(entry) + "\n")
                self.trace_file.flush()
            except OSError as e:
                # The run goes on, but its log is no longer whole: the report says so, and the
                # run may not become the rig's record.
                self.trace_file = None
                self.state["trace_lost"] = str(e)

    def say(self, text: str) -> None:
        """A line for the tester while a check waits."""
        if self.progress:
            self.progress(text)

    def has(self, bit: int) -> bool:
        return wire.has_feature(self.state.get("info"), bit)


def _refused(r: dict) -> str:
    text = wire.refusal_text(r)
    return f"status {r['status']}" + (f": {text}" if text else "")


def _panels(nums: list[int]) -> str:
    return ", ".join(str(n) for n in sorted(nums)) if nums else "none"


# ── A. connect and identity ──────────────────────────────────────────────────────────────


def _read_inventory(ctx: Context, timeout: float = REQUEST_TIMEOUT_S) -> dict | None:
    """All pages of 0xD1, merged. None when a page does not decode or the pages do not fit
    together (same rules as js/studio-panel-inventory.js)."""
    for _attempt in range(2):
        first_page = wire.decode_panel_inventory(ctx.ask(wire.encode_get_panel_inventory(), "panel inventory", timeout=timeout))
        if first_page is None or first_page["first"] != 0:
            return None
        entries = list(first_page["entries"])
        ok = True
        while len(entries) < first_page["panel_count"] and ok:
            page = wire.decode_panel_inventory(ctx.ask(wire.encode_get_panel_inventory(len(entries)), "panel inventory page"))
            if page is None or page["n"] == 0:
                return None
            if page["scan_id"] != first_page["scan_id"]:
                ok = False  # a scan ran between two pages: read again
            elif page["first"] != len(entries) or page["panel_count"] != first_page["panel_count"]:
                return None  # the pages do not fit together
            entries.extend(page["entries"])
        if ok:
            if len(entries) != first_page["panel_count"]:
                return None
            inv = dict(first_page)
            inv["entries"] = entries
            return inv
    return None


def _present_of(inv: dict | None) -> list[int]:
    return [e["panel"] for e in inv["entries"] if e["status"] in PRESENT] if inv else []


def check_connect(ctx: Context) -> Result:
    info = wire.decode_controller_info(ctx.ask(wire.encode_get_controller_info(), "controller info", timeout=FIRST_REQUEST_TIMEOUT_S))
    if info is None:
        return Result("connect", FAIL, "The controller answered, but its info record does not decode.")
    ctx.state["info"] = info
    # 0xCB came with the health record. Firmware without it shows an error on the arena when
    # it gets a command it does not know, so the build is asked for only when capability
    # bit 7 says the command is there.
    ctx.state["fw"] = None
    if info.get("capability", 0) & wire.CAP_HEALTH:
        fw = wire.decode_firmware_version(ctx.ask(wire.encode_get_firmware_version(), "firmware version"))
        if fw is None:
            return Result("connect", FAIL, "The controller answered, but its firmware version does not decode.")
        ctx.state["fw"] = fw
    waited = 0.0
    if ctx.has(wire.FEATURE["panel_inventory"]):
        # The controller scans its panels when it starts. Wait until that is finished.
        busy = wire.INVENTORY_FLAGS["boot_scan_pending"] | wire.INVENTORY_FLAGS["fp_in_progress"]
        t_start = time.monotonic()
        told = False
        while True:
            inv = _read_inventory(ctx)
            if inv is None:
                return Result("connect", FAIL, "The panel inventory does not decode.")
            if not inv["flags"] & busy:
                ctx.state["inventory"] = inv
                break
            # The firmware pauses its fingerprint sweep while a display runs, so that flag
            # can stay set without end. If the start-up scan is done and a display runs, do
            # not wait for the sweep (same rule as the page: js/arena-session.js).
            if not inv["flags"] & wire.INVENTORY_FLAGS["boot_scan_pending"]:
                health = _health_now(ctx)
                if health and health["display_active"]:
                    ctx.state["inventory"] = inv
                    ctx.state["fingerprints_paused"] = True
                    break
            waited = time.monotonic() - t_start
            if waited > SCAN_WAIT_S:
                return Result("connect", FAIL, f"The controller is still scanning its panels after {SCAN_WAIT_S:.0f} s.")
            if not told and waited > 2:
                ctx.say(f"The controller is scanning its panels. Waiting (up to {SCAN_WAIT_S:.0f} s).")
                told = True
            time.sleep(0.3)
    ctx.state["connected"] = True
    details = [("Link", ctx.link.name), ("Controller id (MAC)", info["mac"] or "not reported")]
    if waited:
        details.append(("Waited for the start-up scan", f"{waited:.1f} s"))
    notes = []
    if ctx.state.get("fingerprints_paused"):
        notes.append("A display is running, so the controller has not finished reading its panels' firmware. Stop the display and run again for the full result.")
    return Result("connect", PASS, "The controller answers.", details, notes)


def check_firmware(ctx: Context) -> Result:
    fw = ctx.state["fw"]
    if fw is None:
        return Result("firmware", FAIL, "This firmware is too old to report its build. Install current controller firmware.")
    details = [
        ("Commit", fw["sha"] or "unknown"),
        ("Date", fw["date"] or "unknown"),
        ("Branch", fw["branch"] or "unknown"),
        ("Rows in use" if fw["rows_setting"] else "Built for", f"{fw['rows']} rows x {fw['cols']} columns of panels"),
    ]
    if not wire.is_commit(fw["sha"]):
        named = f" (it reads `{fw['sha']}`)" if fw["sha"] else ""
        return Result("firmware", FAIL, f"The firmware does not name the commit it was built from{named}, so the build cannot be traced.", details)
    summary = f"Build {fw['sha']} of {fw['date'] or 'unknown date'}."
    if fw["dirty"] or fw["debug"]:
        why = []
        if fw["dirty"]:
            why.append("it was built from changed code")
        if fw["debug"]:
            why.append("it is a debug build")
        return Result("firmware", CHECK, summary + " This is a bench build: " + " and ".join(why) + ".", details)
    return Result("firmware", PASS, summary, details)


def check_features(ctx: Context) -> Result:
    info = ctx.state["info"]
    bits = info["feature_bits"]
    if bits is None:
        why = "The feature list was cut short." if info["features_truncated"] else "This firmware has no feature list."
        return Result("features", FAIL, why + " It is older than this bring-up expects.")
    rows = [[str(bit), text, "yes" if (bits >> bit) & 1 else "no"] for bit, text in sorted(wire.FEATURE_TEXT.items())]
    unknown = [b for b in range(32) if (bits >> b) & 1 and b not in wire.FEATURE_TEXT]
    notes = []
    if unknown:
        notes.append("Feature bits this script does not know: " + ", ".join(str(b) for b in unknown) + ". The firmware is newer than the script.")
    table = {"head": ["Bit", "Feature", "Present"], "rows": rows}
    missing = [wire.FEATURE_TEXT[b] for b in (wire.FEATURE["range"], wire.FEATURE["modes"]) if not (bits >> b) & 1]
    if missing:
        return Result(
            "features",
            FAIL,
            "This firmware does not have: " + ", ".join(missing) + ". It is older than this bring-up expects.",
            notes=notes,
            table=table,
        )
    present = sum(1 for r in rows if r[2] == "yes")
    return Result("features", PASS, f"{present} of {len(rows)} known features are present, the range byte and the modes among them.", notes=notes, table=table)


def _mode_record(ctx: Context) -> dict | None:
    if "mode" not in ctx.state:
        ctx.state["mode"] = wire.decode_operating_mode(ctx.ask(wire.encode_get_operating_mode(), "operating mode"))
    return ctx.state["mode"]


def check_board(ctx: Context) -> Result:
    rec = _mode_record(ctx)
    if rec is None:
        return Result("board", FAIL, "The mode record does not decode, so the board id cannot be read.")
    board_id = rec["board_id"]
    name = rec["board_name"]
    details = [("Board id", str(board_id)), ("Board", name or "not reported")]
    # A build for another board drives other pins. A check that sends panel traffic runs only
    # after this check has passed (ctx.state["board_verified"], set on the last line only).
    if not rec["version_known"]:
        return Result("board", FAIL, f"The mode record is version {rec['version']}, which this script does not know, so its board id cannot be trusted.", details)
    if board_id == 0:
        return Result("board", FAIL, "The firmware does not report a board.", details)
    if board_id not in wire.SUPPORTED_BOARDS.values():
        return Result("board", FAIL, f"The firmware was built for the {name}. This bring-up supports the 10-10 v2 and the 10-14.", details)
    named = ctx.answers.get("board")
    if not named:
        return Result("board", CHECK, f"The firmware was built for the {name}. You did not name your board, so it was not compared.", details)
    details.append(("Board you named", named))
    if wire.SUPPORTED_BOARDS.get(named) != board_id:
        return Result("board", FAIL, f"The firmware was built for the {name}, and you named the {named}. Install the build for your board.", details)
    ctx.state["board_verified"] = True
    return Result("board", PASS, f"The firmware was built for the {name}, the board you named.", details)


def check_mode_after_boot(ctx: Context) -> Result:
    rec = _mode_record(ctx)
    if rec is None:
        return Result("mode-after-boot", FAIL, "The mode record does not decode.")
    details = [
        ("Record version", str(rec["version"])),
        ("Mode", rec["label"]),
        ("Mode last selected", rec["selected_label"]),
        ("Panel display mode", rec["panel_display_name"]),
        ("Refresh rate", f"{rec['refresh_hz']} frames per second"),
        ("Metronome", f"{rec['metronome_hz']} ticks per second, {rec['ticks_per_frame']} ticks per frame"),
        ("Panel pairs per frame", str(rec["pairs_per_frame"])),
        ("All-on range", str(rec["all_on_range"])),
        ("Largest range", str(rec["range_max"])),
        ("Display running", "yes" if rec["running"] else "no"),
        ("Dark on error", "yes" if rec["dark_on_error"] else "no"),
    ]
    problem = wire.mode_problem(rec)
    if problem:
        return Result("mode-after-boot", FAIL, problem[0].upper() + problem[1:] + ".", details)
    zero = [name for name, key in (("refresh rate", "refresh_hz"), ("metronome rate", "metronome_hz"), ("ticks per frame", "ticks_per_frame"), ("panel pairs per frame", "pairs_per_frame")) if not rec[key]]
    if zero:
        return Result("mode-after-boot", FAIL, "The mode record reads 0 for: " + ", ".join(zero) + ". No display can run with that.", details)
    if not rec["custom"] and rec["metronome_hz"] != rec["refresh_hz"] * rec["ticks_per_frame"]:
        return Result(
            "mode-after-boot",
            FAIL,
            f"The mode record does not fit itself: {rec['refresh_hz']} frames per second of {rec['ticks_per_frame']} ticks are not {rec['metronome_hz']} ticks per second.",
            details,
        )
    other_rate = ""
    if rec["metronome_hz"] != METRONOME_HZ:
        other_rate = (
            f"The controller's metronome runs at {rec['metronome_hz']} ticks per second. The supported controller firmware runs it at {METRONOME_HZ}, "
            "and this bring-up's limits are for that rate. Check which firmware the controller has."
        )
    if rec["custom"]:
        return Result(
            "mode-after-boot",
            CHECK,
            "The mode reads custom: a low-level setting was changed after the mode was selected. Select a mode again (Stop, then pick the mode)." + (" " + other_rate if other_rate else ""),
            details,
        )
    inv = ctx.state.get("inventory")
    if inv:
        # The firmware counts the pairs of the positions it is set to drive, not of the panels
        # that answer. Its pair table is per board, so only the possible span is judged here.
        positions = inv["panel_count"]
        details.append(("Positions the controller drives", str(positions)))
        low, high = (positions + 1) // 2, positions
        if not low <= rec["pairs_per_frame"] <= high:
            return Result(
                "mode-after-boot",
                FAIL,
                f"The controller sends {rec['pairs_per_frame']} panel pairs per frame, which does not fit the {positions} positions it drives ({low} to {high} pairs).",
                details,
            )
    if other_rate:
        return Result("mode-after-boot", CHECK, other_rate, details)
    return Result(
        "mode-after-boot",
        PASS,
        f"{rec['label']}: {rec['panel_display_name']}, {rec['refresh_hz']} frames per second, metronome {rec['metronome_hz']} per second, {rec['pairs_per_frame']} panel pairs per frame.",
        details,
    )


# ── B. panels ────────────────────────────────────────────────────────────────────────────


def _present(ctx: Context) -> list[int]:
    return _present_of(ctx.state.get("inventory"))


def _empty_rows(inv: dict, rows: int, cols: int) -> list[int]:
    """Rows (1-based) in which no panel answered while another row has one that did.
    Port of emptyRows in js/g6-studio-core.js: by position, not by count."""
    if not rows or not cols or len(inv["entries"]) != rows * cols:
        return []
    by_panel = sorted(inv["entries"], key=lambda e: e["panel"])
    # status 2 and above = a panel answered, as the page reads it (a status this script does
    # not know is not taken for an empty position)
    out = [r + 1 for r in range(rows) if not any(e["status"] >= 2 for e in by_panel[r * cols : (r + 1) * cols])]
    return out if len(out) < rows else []


def _empty_rows_text(inv: dict, rows: int, cols: int, rows_named: int | None = None) -> str:
    """'' when every driven row has a panel that answers. Port of emptyRowsText.

    The row setting is stored in the controller and hides a row for good, so it is named only as
    a possibility, only when the empty rows are the last ones, and never against what the tester
    said is fitted. A row without power looks the same as a row without panels."""
    empty = _empty_rows(inv, rows, cols)
    if not empty:
        return ""
    names = str(empty[0]) if len(empty) == 1 else ", ".join(str(r) for r in empty[:-1]) + " and " + str(empty[-1])
    text = f"No panel answers in row {names}, and the controller drives {rows} rows. Check the power and the cables of {'those rows' if len(empty) > 1 else 'that row'} first."
    last_rows = all(r == rows - len(empty) + 1 + i for i, r in enumerate(empty))
    answering = rows - len(empty)
    if last_rows and rows_named in (None, answering):
        text += f" If the row{'s are' if len(empty) > 1 else ' is'} not fitted, the controller can be set to drive {answering} (active panel rows, in Arena Studio)."
    return text


def check_panels_present(ctx: Context) -> Result:
    inv = ctx.state.get("inventory")
    if inv is None:
        return Result("panels-present", FAIL, "The panel inventory was not read.")
    fw = ctx.state.get("fw")
    details = [("Positions the controller drives", str(inv["panel_count"]))]
    if fw:
        details.insert(0, ("Rows in use" if fw["rows_setting"] else "Firmware built for", f"{fw['rows']} rows x {fw['cols']} columns"))
    if not inv["flags"] & wire.INVENTORY_FLAGS["presence_valid"]:
        return Result("panels-present", FAIL, "The controller has not scanned its panels.", details)
    present = _present(ctx)
    absent = [e["panel"] for e in inv["entries"] if e["status"] not in PRESENT]
    details.append(("Panels found", str(len(present))))
    crc = wire.panel_fingerprints(inv)
    table = {
        "head": ["Panel", "State", "Firmware fingerprint"],
        "rows": [[str(e["panel"]), e["status_name"].replace("_", " "), f"{crc[e['panel']]:08X}" if e["panel"] in crc else ""] for e in inv["entries"]],
    }
    if fw and fw["rows_setting"] and fw["rows"] * fw["cols"] != inv["panel_count"]:
        return Result(
            "panels-present",
            FAIL,
            f"The controller says {fw['rows']} rows of {fw['cols']} are in use, but its inventory has {inv['panel_count']} positions. The two must agree.",
            details,
            table=table,
        )
    # The rows the controller drives are known only from firmware that reports the setting.
    rows_named = ctx.answers.get("rows")
    rows_hint = _empty_rows_text(inv, fw["rows"], fw["cols"], rows_named) if fw and fw["rows_setting"] else ""
    if rows_named and fw and rows_named * fw["cols"] != inv["panel_count"]:
        return Result(
            "panels-present",
            FAIL,
            f"You named {rows_named} rows ({rows_named * fw['cols']} panels), but the controller drives {inv['panel_count']} positions." + (" " + rows_hint if rows_hint else ""),
            details,
            table=table,
        )
    if absent:
        text = f"{len(present)} of {inv['panel_count']} panels answered. No panel at position: {_panels(absent)}."
        return Result("panels-present", FAIL, text + (" " + rows_hint if rows_hint else ""), details, table=table)
    return Result("panels-present", PASS, f"All {len(present)} panels answered.", details, table=table)


def _display_running(ctx: Context) -> bool | None:
    """True or False when the firmware says, None when it cannot say."""
    rec = ctx.state.get("mode")
    if rec is not None:
        return rec["running"]
    health = _health(ctx)
    return health["display_active"] if health else None


PANEL_QUERY_NOTE = (
    "This check sends one query to every panel. A panel with firmware older than the query shows the code PE04 "
    "on its LEDs. Nothing is stored."
)


def check_panel_identity(ctx: Context) -> Result:
    if not ctx.answers.get("panel_query"):
        return Result("panel-identity", NOT_RUN, PANEL_QUERY_NOTE + " You did not allow it. Run again with --panel-query to allow it.")
    if not ctx.state.get("board_verified"):
        return Result(
            "panel-identity",
            NOT_RUN,
            "The board check did not pass (see Board id). No panel query is sent until the firmware is known to be the build for the board you named.",
        )
    if _display_running(ctx):
        return Result("panel-identity", NOT_RUN, "A display is running, and this check needs it stopped. Stop the display, then run again.")
    before = ctx.state.get("inventory")
    up_before = _uptime_ms(ctx)
    # The controller numbers its sweeps. The number it shows now is noted, so that the answers
    # read below are known to be of the sweep this run started, not of an earlier one.
    earlier = wire.decode_identity_summary(ctx.ask(wire.encode_get_panel_identity(), "identity sweep state, before"))
    if earlier is None:
        return Result("panel-identity", FAIL, "The state of the identity sweep does not decode.")
    if earlier["running"]:
        return Result("panel-identity", NOT_RUN, "An identity sweep is running already: another program is using this controller. Close it, then run again.")
    r = ctx.ask(wire.encode_start_identity_sweep(), "start the identity sweep", timeout=10.0)
    if r["status"] == STATUS_DISPLAY_ACTIVE:
        return Result("panel-identity", NOT_RUN, "A display is running, and this check needs it stopped. Stop the display, then run again.")
    if not r["ok"]:
        return Result("panel-identity", FAIL, "The controller refused the identity sweep (" + _refused(r) + ").")
    if wire.decode_panel_inventory(r) is None:
        return Result("panel-identity", FAIL, "The controller's answer to the identity sweep command does not decode.")
    expected_sweep = (earlier["sweep_id"] + 1) & 0xFF  # the controller counts one up for each sweep it starts
    t_start = time.monotonic()
    while True:
        summary = wire.decode_identity_summary(ctx.ask(wire.encode_get_panel_identity(), "identity sweep state"))
        if summary is None:
            return Result("panel-identity", FAIL, "The state of the identity sweep does not decode.")
        if summary["sweep_id"] not in (earlier["sweep_id"], expected_sweep):
            return Result(
                "panel-identity",
                FAIL,
                f"The controller shows identity sweep {summary['sweep_id']}; this run started sweep {expected_sweep}. Another program is using this controller.",
            )
        if summary["completed"] and not summary["running"]:
            if summary["sweep_id"] != expected_sweep:
                return Result("panel-identity", FAIL, f"The controller did not start a new identity sweep (it still shows sweep {earlier['sweep_id']}).")
            break
        if time.monotonic() - t_start > IDENTITY_WAIT_S:
            return Result("panel-identity", FAIL, f"The identity sweep is not finished after {IDENTITY_WAIT_S:.0f} s.")
        time.sleep(0.1)
    took = time.monotonic() - t_start
    # The sweep scans presence again. Its inventory must show the same panels as the scan at
    # start-up: a panel that comes and goes is a fault, and the record must not hide it.
    after = _read_inventory(ctx)
    if after is None:
        return Result("panel-identity", FAIL, "The panel inventory does not decode after the identity sweep.")
    ctx.state["inventory"] = after
    # The scan holds the controller for up to 50 ms per missing panel. A controller that
    # restarted during it (its up-time went back) lost its state: say so.
    up_after = _uptime_ms(ctx)
    if up_before is not None and up_after is not None and up_after < up_before:
        ctx.state["identity_complete"] = False
        return Result(
            "panel-identity",
            FAIL,
            f"The controller restarted during the panel scan (up for {up_before / 1000:.0f} s before, {up_after / 1000:.0f} s after). Report this with the record of this run.",
        )
    valid = wire.INVENTORY_FLAGS["presence_valid"]
    if not after["flags"] & valid:
        ctx.state["identity_complete"] = False
        return Result("panel-identity", FAIL, "The controller does not mark its panel scan as valid after the identity sweep, so the panels found cannot be trusted.")
    if before is not None and not before["flags"] & valid:
        before = None  # there was no valid scan at start-up to compare with
    if before is not None and after["panel_count"] != before["panel_count"]:
        ctx.state["identity_complete"] = False
        ctx.state["inventory_changed"] = True
        return Result(
            "panel-identity",
            FAIL,
            f"The controller listed {before['panel_count']} panel positions at start-up and lists {after['panel_count']} now. The arena's shape changed during the run.",
        )
    came = sorted(set(_present_of(after)) - set(_present_of(before))) if before is not None else []
    went = sorted(set(_present_of(before)) - set(_present_of(after))) if before is not None else []
    ctx.state["inventory_changed"] = bool(came or went)
    records = {}
    incomplete = []
    stale = []
    for panel in _present_of(after):
        rec = wire.decode_panel_identity(ctx.ask(wire.encode_get_panel_identity(panel), f"identity of panel {panel}"))
        if rec is None:
            incomplete.append(panel)
            continue
        if rec["sweep_id"] != summary["sweep_id"] or rec["stale"]:
            stale.append(panel)  # an answer from an earlier sweep: not a reading of this run
            continue
        if not (rec["scan"] and rec["trig"] and rec["id"]) or not rec["id"]["chip_id"].strip("0") or not rec["id"]["chip_id"].upper().strip("F"):
            incomplete.append(panel)  # a chip id of all 0 or all F is no id
        records[panel] = rec
    chips: dict[str, list[int]] = {}
    for panel, rec in records.items():
        if rec["id"]:
            chips.setdefault(rec["id"]["chip_id"], []).append(panel)
    doubles = {chip: members for chip, members in chips.items() if len(members) > 1}
    whole = sum(1 for r in records.values() if r["scan"] and r["trig"] and r["id"])
    # the controller's own counts against the answers and against its inventory
    count_differs = summary["panel_count"] != after["panel_count"]
    disagree = summary["panels_read"] != whole or count_differs
    ctx.state["identity"] = records
    ctx.state["identity_complete"] = bool(records) and not incomplete and not stale and not came and not went and not doubles and not disagree
    rows = []
    for panel, rec in sorted(records.items()):
        ident, scan, trig = rec["id"], rec["scan"], rec["trig"]
        label = ""
        if ident and ident["has_label"]:
            label = f"type {ident['type']}, serial {ident['serial']}" + (f", {ident['date_iso']}" if ident["date_iso"] else "")
        rows.append(
            [
                str(panel),
                ident["chip_id"] if ident else "",
                label or "none",
                " ".join(str(w) for w in scan["active_windows"]) if scan else "",
                " ".join(str(w) for w in trig["windows"]) if trig else "",
                ("rising" if trig["rising_edge"] else "falling") if trig else "",
                ident["checksum_hex"] if ident else "",
            ]
        )
    table = {"head": ["Panel", "Chip id", "Label", "Standard table (ns)", "Triggered table (ns)", "Trigger edge", "Checksum"], "rows": rows}
    details = [("Panels read", f"{len(records)} of {len(_present_of(after))} present"), ("Sweep took", f"{took:.1f} s")]
    notes = [
        PANEL_QUERY_NOTE,
        "The firmware fingerprints in the hardware record are the ones the controller took when it started. The identity query does not take them again: "
        "a panel that got new firmware since the controller started shows its old fingerprint until the controller restarts.",
    ]
    if came or went:
        parts = []
        if went:
            parts.append(f"panel {_panels(went)} answered the scan at start-up but not this one")
        if came:
            parts.append(f"panel {_panels(came)} answers now but did not at start-up")
        return Result(
            "panel-identity",
            FAIL,
            "The panels found changed during this run: " + "; ".join(parts) + ". A panel that comes and goes has a bad connection.",
            details,
            notes,
            table,
        )
    if stale:
        return Result("panel-identity", FAIL, f"No answer of this sweep from panel: {_panels(stale)}. The controller holds an older answer.", details, notes, table)
    if incomplete:
        return Result(
            "panel-identity",
            FAIL,
            f"No complete answer from panel: {_panels(incomplete)}. Either the panel firmware is older than this query, or the panel did not answer (check its connection).",
            details,
            notes,
            table,
        )
    if not records:
        return Result("panel-identity", FAIL, "No panel is present, so none was read.", details, notes)
    if count_differs:
        return Result(
            "panel-identity",
            FAIL,
            f"The identity sweep covered {summary['panel_count']} panel positions, but the inventory lists {after['panel_count']}. The two must agree.",
            details,
            notes,
            table,
        )
    if disagree:
        return Result(
            "panel-identity",
            FAIL,
            f"The controller says it read {summary['panels_read']} panels, but it gave complete answers for {whole}. The two must agree.",
            details,
            notes,
            table,
        )
    if doubles:
        text = "; ".join(f"panel {_panels(members)} give chip id {chip}" for chip, members in sorted(doubles.items()))
        return Result("panel-identity", FAIL, f"A chip id belongs to one panel only, but {text}. The answers cannot be trusted.", details, notes, table)
    return Result("panel-identity", PASS, f"All {len(records)} panels gave their identity and settings.", details, notes, table)


NOT_READ = "not read"


def check_panels_same(ctx: Context) -> Result:
    records = ctx.state.get("identity")
    if not records:
        return Result("panels-same", NOT_RUN, "The panel identities were not read (see Panel identity).")
    inv = ctx.state.get("inventory")
    # Only a finished fingerprint is a value. A failed one reads 00000000 on every panel and
    # must not count as "the same firmware".
    crc = wire.panel_fingerprints(inv)
    aspects = {
        "Panel firmware": lambda p, r: f"{crc[p]:08X}" if p in crc else NOT_READ,
        "Standard table": lambda p, r: (f"mode {r['scan']['active_mode']}: " + " ".join(str(w) for w in r["scan"]["active_windows"])) if r["scan"] else NOT_READ,
        "Triggered table": lambda p, r: " ".join(str(w) for w in r["trig"]["windows"]) if r["trig"] else NOT_READ,
        "Trigger edge": lambda p, r: ("rising" if r["trig"]["rising_edge"] else "falling") if r["trig"] else NOT_READ,
        "Configuration checksum": lambda p, r: r["id"]["checksum_hex"] if r["id"] else NOT_READ,
    }
    rows = []
    differ = []
    unread = []
    for name, get in aspects.items():
        groups: dict[str, list[int]] = {}
        for panel, rec in sorted(records.items()):
            groups.setdefault(get(panel, rec), []).append(panel)
        if NOT_READ in groups:
            unread.append(name.lower())
        if len([v for v in groups if v != NOT_READ]) > 1:
            differ.append(name.lower())
        for value, members in groups.items():
            rows.append([name, value, _panels(members)])
    table = {"head": ["Setting", "Value", "Panels"], "rows": rows}
    not_covered = sorted(set(_present(ctx)) - set(records))
    covered_text = f" No identity was read from panel: {_panels(not_covered)}, so the comparison leaves them out." if not_covered else ""
    if differ:
        text = "Not the same on every panel: " + ", ".join(differ) + ". This is expected only for an arena with two panel versions."
        if unread:
            text += " Not read on every panel: " + ", ".join(unread) + "."
        return Result("panels-same", CHECK, text + covered_text, table=table)
    if not_covered:
        return Result("panels-same", CHECK, f"The same on the {len(records)} panels that were read." + covered_text, table=table)
    if unread:
        return Result(
            "panels-same",
            CHECK,
            "Could not be compared, because it was not read on every panel: " + ", ".join(unread) + ". See the table.",
            table=table,
        )
    if not wire.fingerprints_whole_image(inv):
        return Result(
            "panels-same",
            CHECK,
            f"The settings are the same on all {len(records)} panels. The panel firmware was compared over its first 64 KiB only, "
            "because the controller has no reference image on its SD card: two different images can agree there.",
            table=table,
        )
    return Result("panels-same", PASS, f"Firmware and settings are the same on all {len(records)} panels.", table=table)


def check_panel_replies(ctx: Context) -> Result:
    rec = wire.decode_panel_reply_summary(ctx.ask(wire.encode_get_panel_reply_stats(), "panel reply counters"))
    if rec is None:
        return Result("panel-replies", FAIL, "The reply counters do not decode.")
    ctx.state["replies"] = rec
    stored = rec["psram_empty"] + rec["psram_none"] + rec["psram_mismatch"]
    bad = rec["empty"] + rec["none"] + rec["mismatch"] + stored
    details = [
        ("Reply check", "on" if rec["check_on"] else "off"),
        ("Replies checked since start-up", str(rec["checked"])),
        ("Good", str(rec["match"])),
        ("Empty", str(rec["empty"])),
        ("Missing", str(rec["none"])),
        ("Wrong", str(rec["mismatch"])),
        ("Bad while a stored pattern played", str(stored)),
        ("From positions known to be empty", str(rec["absent"])),
    ]
    if not rec["check_on"]:
        return Result("panel-replies", CHECK, "The reply check is switched off on this controller.", details)
    bad_panels = [i + 1 for i, n in enumerate(rec["bad_per_panel"]) if n]
    if bad or bad_panels:
        where = f"on panel: {_panels(bad_panels)}" if bad_panels else "not counted per panel (they came while a stored pattern played)"
        return Result("panel-replies", FAIL, f"{bad} bad replies since start-up, {where}.", details)
    if rec["checked"] == 0:
        return Result(
            "panel-replies",
            NOT_RUN,
            "No frame has been sent since start-up, so there is no reply to judge. The full run will show a test frame first.",
            details,
        )
    if rec["match"] == 0:
        return Result("panel-replies", FAIL, f"{rec['checked']} replies checked since start-up, and not one good.", details)
    if rec["match"] + rec["absent"] != rec["checked"]:
        # the firmware counts the replies of positions it knows to be empty among the checked ones
        return Result(
            "panel-replies",
            CHECK,
            f"The counters do not add up: {rec['checked']} replies checked, {rec['match']} good, {rec['absent']} from empty positions, none counted bad.",
            details,
        )
    return Result("panel-replies", PASS, f"{rec['checked']} replies checked since start-up, none bad.", details)


def check_panel_temperature(ctx: Context) -> Result:
    rec = wire.decode_panel_tail_table(ctx.ask(wire.encode_get_panel_tail(), "panel temperatures"))
    if rec is None:
        return Result("panel-temperature", FAIL, "The temperature table does not decode.")
    ctx.state["tail"] = rec
    present = set(_present(ctx))
    rows = [r for r in rec["rows"] if r["panel"] in present]
    with_temp = [r for r in rows if r["temp_c"] is not None]
    # An age at the limit of the age byte means "this old or older": such a value says nothing
    # about the panel now.
    fresh = [r for r in with_temp if r["temp_age_s"] is not None and r["temp_age_s"] < TEMP_AGE_UNKNOWN_S]
    old = [r["panel"] for r in with_temp if r not in fresh]
    none = [r["panel"] for r in rows if r["temp_c"] is None] + sorted(present - {r["panel"] for r in rows})  # no value, or no row at all
    out_of_range = [r["panel"] for r in fresh if not TEMP_MIN_C <= r["temp_c"] <= TEMP_MAX_C]
    flagged = [r["panel"] for r in rows if r["flag_names"]]

    def age_text(r) -> str:
        if r["temp_age_s"] is None:
            return ""
        return f"{TEMP_AGE_UNKNOWN_S} or more" if r["temp_age_s"] >= TEMP_AGE_UNKNOWN_S else f"{r['temp_age_s']:.1f}"

    table = {
        "head": ["Panel", "Temperature (C)", "Age (s)", "Flags"],
        "rows": [
            [str(r["panel"]), "no value" if r["temp_c"] is None else f"{r['temp_c']:.1f}", age_text(r), ", ".join(r["flag_names"]).replace("_", " ")]
            for r in rows
        ],
    }
    notes = []
    if flagged:
        notes.append(f"Status flags are set on panel: {_panels(flagged)} (see the table).")
    if not with_temp:
        return Result("panel-temperature", NOT_RUN, "No panel has reported a temperature yet. Panels report it with their replies to frames.", notes=notes, table=table)
    if not fresh:
        temps = [r["temp_c"] for r in with_temp]
        return Result(
            "panel-temperature",
            NOT_RUN,
            f"The last temperatures ({min(temps):.1f} to {max(temps):.1f} C) are {TEMP_AGE_UNKNOWN_S} s old or older, so they do not describe the panels now. "
            "Panels report with their replies to frames. The full run will show a test frame first.",
            notes=notes,
            table=table,
        )
    temps = [r["temp_c"] for r in fresh]
    details = [("Coolest", f"{min(temps):.1f} C"), ("Warmest", f"{max(temps):.1f} C")]
    if out_of_range:
        return Result("panel-temperature", FAIL, f"Outside {TEMP_MIN_C:.0f} to {TEMP_MAX_C:.0f} C on panel: {_panels(out_of_range)}.", details, notes, table)
    if none or old:
        return Result(
            "panel-temperature",
            CHECK,
            f"No current temperature from panel: {_panels(none + old)}. The others read {min(temps):.1f} to {max(temps):.1f} C.",
            details,
            notes,
            table,
        )
    return Result("panel-temperature", PASS, f"All {len(fresh)} panels read {min(temps):.1f} to {max(temps):.1f} C.", details, notes, table)


# ── D. timing ────────────────────────────────────────────────────────────────────────────


def _delta32(now: int, before: int) -> int:
    """The growth of a 32-bit counter that may have wrapped once."""
    return (now - before) & 0xFFFFFFFF


def check_metronome_rest(ctx: Context) -> Result:
    """Two readings RATE_INTERVAL_S apart, display stopped. The verdict is about the time
    between the two. What the counters held before (since start-up, or since they were last
    cleared) is reported and makes the result CHECK: the panel scan at start-up and the
    identity query hold the controller and can add to them."""
    stopped_text = "A display is running, and this check needs it stopped. Stop the display, then run again."
    t_ask = time.monotonic()
    first = wire.decode_metronome(ctx.ask(wire.encode_get_metronome(), "metronome counters"))
    t_first = time.monotonic()
    slow = t_first - t_ask  # how long the reply took: the reading was taken somewhere in that time
    if first is None:
        return Result("metronome-rest", FAIL, "The metronome record does not decode.")
    if first["sending"]:
        return Result("metronome-rest", NOT_RUN, stopped_text)
    time.sleep(RATE_INTERVAL_S)
    t_ask = time.monotonic()
    rec = wire.decode_metronome(ctx.ask(wire.encode_get_metronome(), "metronome counters, second reading"))
    seconds = time.monotonic() - t_first
    slow += time.monotonic() - t_ask
    unsure = slow / seconds  # share of the interval that the two replies may have shifted
    if rec is None:
        return Result("metronome-rest", FAIL, "The metronome record does not decode.")
    if rec["sending"]:
        return Result("metronome-rest", NOT_RUN, stopped_text)
    ctx.state["metronome"] = rec
    if not rec["metronome_hz"] or rec["metronome_hz"] != first["metronome_hz"]:
        return Result("metronome-rest", FAIL, f"The metronome reports a rate of {first['metronome_hz']}, then {rec['metronome_hz']} ticks per second. It must be one steady rate above 0.")
    mode = ctx.state.get("mode")
    if mode and mode["metronome_hz"] != rec["metronome_hz"]:
        return Result(
            "metronome-rest",
            FAIL,
            f"The metronome reports {rec['metronome_hz']} ticks per second, and the mode record {mode['metronome_hz']}. The two must agree.",
        )
    d = {k: _delta32(rec[k], first[k]) for k in ("ticks", "samples", "samples_held", "conversions_missed", "skipped_slots", "skipped_frames", "late_slots")}
    lost_now = rec["lost_ticks"] - first["lost_ticks"]  # one byte that stops at 255
    tick_rate = d["ticks"] / seconds
    sample_rate = d["samples"] / seconds
    held_share = d["samples_held"] / d["samples"] if d["samples"] else 0.0
    details = [
        ("Metronome", f"{rec['metronome_hz']} ticks per second"),
        ("Frames are being sent", "no"),
        ("Measured over", f"{seconds:.2f} s"),
        ("Ticks per second", f"{tick_rate:.0f}"),
        ("1 ms samples per second", f"{sample_rate:.0f}"),
        ("Lost ticks in that time", str(lost_now)),
        ("Conversions missed in that time", str(d["conversions_missed"])),
        ("Samples held in that time", f"{d['samples_held']} ({held_share * 100:.2f} %)"),
        ("Since start-up: lost ticks", str(rec["lost_ticks"]) + (" or more" if rec["lost_ticks"] == 255 else "")),
        ("Since start-up: conversions missed", str(rec["conversions_missed"])),
        ("Since start-up: conversions skipped (a send was in the way)", str(rec["conversions_skipped"])),
        ("Since start-up: samples held", str(rec["samples_held"])),
        ("Since start-up: late, skipped slots, skipped frames", f"{rec['late_slots']}, {rec['skipped_slots']}, {rec['skipped_frames']}"),
        ("Longest tick interrupt since start-up", f"{rec['tick_isr_max_us']} us"),
    ]
    notes = [
        "The computer's clock times the two readings. A reply that is slow shifts the measured rates, so they are judged with a wide limit (5 %).",
        "This run did not clear the counters. Counts since start-up include the panel scan at start-up and the identity query.",
    ]
    bad = []
    untimed = []  # a rate that is off by less than the computer's own timing can explain
    for rate, nominal, unit in ((tick_rate, rec["metronome_hz"], "ticks"), (sample_rate, SAMPLES_PER_S, "samples")):
        off = abs(rate - nominal) / nominal
        if off > RATE_TOLERANCE + unsure:
            bad.append(f"{rate:.0f} {unit} per second (expected {nominal})")
        elif off > RATE_TOLERANCE:
            untimed.append(f"{rate:.0f} {unit} per second (expected {nominal})")
    if lost_now > 0:
        bad.append(f"{lost_now} lost ticks")
    elif first["lost_ticks"] == 255:
        bad.append("the lost-tick counter is at its limit of 255, so a new loss cannot be seen")
    if d["conversions_missed"]:
        bad.append(f"{d['conversions_missed']} missed conversions")
    if held_share >= HELD_MAX_SHARE:
        bad.append(f"{held_share * 100:.1f} % of the samples held")
    if d["skipped_slots"] or d["skipped_frames"]:
        bad.append(f"{d['skipped_slots']} skipped slots and {d['skipped_frames']} skipped frames")
    if d["late_slots"]:
        bad.append(f"{d['late_slots']} late slots")
    d_frames = _delta32(rec["frames"], first["frames"])
    if d_frames:
        bad.append(f"{d_frames} frames were sent although the controller says no frames are being sent")
    limit = TICK_ISR_MAX_US if rec["metronome_hz"] == METRONOME_HZ else None
    not_judged = ""  # said once with every verdict below: a second run cannot make this one a PASS
    if limit is None:
        not_judged = (
            f"The longest tick interrupt ({rec['tick_isr_max_us']} us) is not judged: the limit ({TICK_ISR_MAX_US} us) is for {METRONOME_HZ} ticks per second, "
            f"and this controller runs at {rec['metronome_hz']}."
        )
    isr_new = limit is not None and rec["tick_isr_max_us"] >= limit and rec["tick_isr_max_us"] > first["tick_isr_max_us"]
    if isr_new:
        bad.append(f"a tick interrupt of {rec['tick_isr_max_us']} us (limit {limit} us)")
    if bad:
        return Result("metronome-rest", FAIL, "The metronome did not keep its schedule while it was measured: " + ", ".join(bad) + ".", details, notes + ([not_judged] if not_judged else []))
    earlier = []
    if rec["lost_ticks"]:
        earlier.append(f"{rec['lost_ticks']} lost ticks")
    if rec["conversions_missed"]:
        earlier.append(f"{rec['conversions_missed']} missed conversions")
    if rec["skipped_slots"] or rec["skipped_frames"]:
        earlier.append(f"{rec['skipped_slots']} skipped slots and {rec['skipped_frames']} skipped frames")
    if rec["late_slots"]:
        earlier.append(f"{rec['late_slots']} late slots")
    if limit is not None and rec["tick_isr_max_us"] >= limit:
        earlier.append(f"a tick interrupt of {rec['tick_isr_max_us']} us (limit {limit} us)")
    if untimed:
        return Result(
            "metronome-rest",
            CHECK,
            f"The rate could not be timed well enough: {', '.join(untimed)}, but the controller's replies took {slow * 1000:.0f} ms of the {seconds:.2f} s measured. "
            "The computer or the USB link was slow. Run again." + (" " + not_judged if not_judged else ""),
            details,
            notes,
        )
    clean = f"{tick_rate:.0f} ticks and {sample_rate:.0f} samples per second, no lost tick and no missed conversion while it was measured."
    if earlier:
        clean += " Before that, since start-up: " + ", ".join(earlier) + "."
    if limit is None:
        # Not a PASS: one of the proofs (the interrupt limit) could not be judged at this rate.
        return Result(
            "metronome-rest",
            CHECK,
            clean + " " + not_judged,
            details,
            notes,
        )
    if earlier:
        return Result("metronome-rest", CHECK, clean, details, notes)
    return Result("metronome-rest", PASS, clean + f" Longest tick interrupt {rec['tick_isr_max_us']} us.", details, notes)


# ── G. power and load ────────────────────────────────────────────────────────────────────


def check_power_input(ctx: Context) -> Result:
    rec = wire.decode_power_input(ctx.ask(wire.encode_get_power_input(), "power input"))
    if rec is None:
        return Result("power-input", FAIL, "The power input record does not decode.")
    ctx.state["power"] = rec
    details = [
        ("USB-C state", rec["pd_state_name"]),
        ("Contract", f"{rec['contract_mv'] / 1000:.1f} V, {rec['contract_ma'] / 1000:.2f} A" if rec["contract"] else "none"),
        ("Power good", "yes" if rec["power_good"] else "no"),
        ("Power-good drops since start-up", str(rec["power_good_drops"])),
        ("Supply current now", f"{rec['supply_ma']} mA (not calibrated)" if rec["current_fresh"] else "no current reading"),
        ("Offers of the supply", str(len(rec["sources"]))),
    ]
    if not rec["chip"]:
        return Result("power-input", FAIL, "The USB-C chip of the power input does not answer.", details)
    if not rec["power_good"]:
        return Result("power-input", FAIL, "Power is not good at the power input.", details)
    if rec["power_good_drops"]:
        return Result("power-input", FAIL, f"Power dropped {rec['power_good_drops']} times since start-up: the supply shut off under load.", details)
    if rec["contract"] and not (rec["contract_mv"] and rec["contract_ma"]):
        return Result("power-input", FAIL, f"The controller reports a USB-C contract of {rec['contract_mv']} mV and {rec['contract_ma']} mA. That is not a contract.", details)
    if not rec["contract"]:
        return Result("power-input", CHECK, "No USB-C contract: the arena runs on the supply's default power. Use a supply that offers 5 V at 3 A or more.", details)
    watts = rec["contract_mv"] * rec["contract_ma"] / 1e6
    text = f"Contract {rec['contract_mv'] / 1000:.1f} V at {rec['contract_ma'] / 1000:.2f} A ({watts:.0f} W). Power is good."
    if not rec["current_fresh"]:
        return Result("power-input", CHECK, text + " The supply current has no current reading.", details)
    return Result("power-input", PASS, text + f" The arena draws {rec['supply_ma']} mA now.", details)


def _health(ctx: Context) -> dict | None:
    if "health" not in ctx.state:
        info = ctx.state.get("info") or {}
        if not info.get("capability", 0) & wire.CAP_HEALTH:
            ctx.state["health"] = None
        else:
            health = wire.decode_health(ctx.ask(wire.encode_get_health(), "controller health"))
            if health is None:  # listed by the firmware, so "not there" is not the reason
                raise LinkError("the health record does not decode")
            ctx.state["health"] = health
    return ctx.state["health"]


def _health_now(ctx: Context) -> dict | None:
    """A fresh health record (not the one kept for the load check), or None when the firmware
    does not have it."""
    info = ctx.state.get("info") or {}
    if not info.get("capability", 0) & wire.CAP_HEALTH:
        return None
    return wire.decode_health(ctx.ask(wire.encode_get_health(), "controller health"))


def _uptime_ms(ctx: Context) -> int | None:
    """The controller's up-time now. None only when the firmware has no health record. A
    health record that the firmware lists but that cannot be read raises LinkError: the
    caller must not go on as if nothing had to be checked."""
    info = ctx.state.get("info") or {}
    if not info.get("capability", 0) & wire.CAP_HEALTH:
        return None
    health = _health_now(ctx)
    if health is None:
        raise LinkError("the health record could not be read, so a restart of the controller cannot be ruled out")
    return health["uptime_ms"]


def check_controller_load(ctx: Context) -> Result:
    health = _health(ctx)
    if health is not None and health["ver"] >= 6 and "load" not in health:
        # a record of the version that holds the load, but too short to hold it
        return Result("controller-load", FAIL, f"The health record (version {health['ver']}) is cut short: the load cannot be read.")
    if health is None or "load" not in health:
        return Result("controller-load", NOT_RUN, "This firmware does not report its load.")
    load = health["load"]
    details = [
        ("Busy now", f"{load['busy_permille'] / 10:.1f} %"),
        ("Busiest second since start-up", f"{load['busy_permille_max'] / 10:.1f} %"),
        ("In interrupts", f"{load['isr_permille'] / 10:.1f} %"),
        ("Display running", "yes" if health["display_active"] else "no"),
        ("Up for", f"{health['uptime_ms'] / 1000:.0f} s"),
    ]
    if not load["windows"]:
        return Result("controller-load", NOT_RUN, "The controller has not finished its first load measurement (it takes one second).", details)
    if load["busy_permille"] >= LOAD_MAX_PERMILLE:
        return Result("controller-load", FAIL, f"The controller is busy {load['busy_permille'] / 10:.0f} % of the time (limit {LOAD_MAX_PERMILLE / 10:.0f} %).", details)
    state = "with a display running" if health["display_active"] else "with the display stopped"
    return Result("controller-load", PASS, f"The controller is busy {load['busy_permille'] / 10:.0f} % of the time, {state}.", details)


# ── registry and runner ──────────────────────────────────────────────────────────────────

# hardware-record is run by bringup.py after the others (it needs the output folder).
CHECKS = {
    "connect": check_connect,
    "firmware": check_firmware,
    "features": check_features,
    "board": check_board,
    "mode-after-boot": check_mode_after_boot,
    "panels-present": check_panels_present,
    "panel-identity": check_panel_identity,
    "panels-same": check_panels_same,
    "panel-replies": check_panel_replies,
    "panel-temperature": check_panel_temperature,
    "metronome-rest": check_metronome_rest,
    "power-input": check_power_input,
    "controller-load": check_controller_load,
    "hardware-record": None,
}


def missing_features(ctx: Context, check: dict) -> list[str]:
    return [f"{wire.FEATURE_TEXT[b]} (feature bit {b})" for b in check["needs_bits"] if not ctx.has(b)]


def run_checks(ctx: Context, cat: dict, on_result=None) -> dict[str, Result]:
    """Run every built check of the catalog in its order. hardware-record is left to the caller."""
    results: dict[str, Result] = {}
    for check in cat["checks"]:
        cid = check["id"]
        if not check["built"] or cid == "hardware-record":
            continue
        busy = (ctx.state.get("mode") or {}).get("running") and not getattr(ctx.link, "simulated", True)
        if cid != "connect" and not ctx.state.get("connected"):
            res = Result(cid, NOT_RUN, "There is no connection to the controller.")
        elif busy and cid != "board":
            # The arena is in use after all. Every command renews the time limit of an output
            # that another program left on, so the script sends no more. It does not send Stop:
            # the display may be somebody's experiment.
            res = Result(cid, NOT_RUN, "A display is running on this arena, so it is not idle. The script sent no more commands. Stop the display, then run again.")
        else:
            missing = missing_features(ctx, check) if cid != "connect" else []
            if missing:
                res = Result(cid, NOT_RUN, "This firmware does not have: " + ", ".join(missing) + ".")
            else:
                try:
                    res = CHECKS[cid](ctx)
                except LinkError as e:
                    res = Result(cid, FAIL, f"The controller did not answer as expected: {e}.")
                except Exception as e:  # a fault of this script: say so, keep going
                    res = Result(cid, FAIL, f"The script failed in this check ({type(e).__name__}: {e}). This is a fault of the script, not of the arena.")
                    res.notes.append(traceback.format_exc())
        results[cid] = res
        if on_result:
            on_result(check, res)
    return results
