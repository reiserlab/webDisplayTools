"""checks.py: the bring-up's checks and the runner.

The catalog (what each check is, what proves it, what it needs) is data: checks.toml.
This module holds the code of the checks that are built, keyed by the catalog id, and the
runner that decides for each catalog row: run it, or mark it NOT RUN with the reason.

Without the tester's OK every check only READS. Two things need an OK each. The panel identity
check makes the controller scan for panels again and read three pages from every panel that
answers (see check_panel_identity). The display checks (section C) show light on the arena:
all-on at a dim range, streamed test frames and one pattern from the card; they end what they
start, and they clear the panel reply counters. No check sets Analog Out or a Digital IO port,
or changes a stored setting, a calibration or a file on the controller, the panels or the card.
Two reads reach beyond the controller's own records: the card check reads pattern files from
the SD card, and the Qwiic check asks every address of the Qwiic jack for an answer.

The arena's shape is found, not asked for: _shape() takes the rows in which a panel answered
from the controller's scan, and the panel checks judge against those rows. The tester may
still name the rows (--rows); then the scan must agree.

Standard library only.
"""

from __future__ import annotations

import hashlib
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
STATUS_SD_NOT_PRESENT = 4  # controller status: no SD card is mounted
STATUS_SD_FILE = 5  # controller status: a file is not on the card or cannot be read

# Waits. A controller is silent for about 6.2 s after a reset and up to 3.4 s in one
# fingerprint step; a fingerprint sweep with every panel failing takes 102 s on 30 panels
# (js/arena-session.js, BOOT_GATE_DEFAULTS).
REQUEST_TIMEOUT_S = 10.0  # a reply can wait behind two fingerprint steps of 3.4 s each
FIRST_REQUEST_TIMEOUT_S = 25.0  # the page's own limit for silence while the controller starts
SCAN_WAIT_S = 120.0
IDENTITY_WAIT_S = 60.0

PRESENT = wire.PANEL_PRESENT  # inventory statuses of a panel that answered the scan
ABSENT = 1  # inventory status of a position where the scan found no panel (0 = not scanned)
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
        # callable(question) -> True (yes), False (no) or None (no answer), set by the caller
        # when a person is at the terminal. None: nobody is asked, and a look is not confirmed.
        self.person = None
        self.trace_file = None  # an open text file: every exchange is appended as one JSON line

    def ask(self, frame: bytes, what: str, timeout: float = REQUEST_TIMEOUT_S, keep: int = 0, judge=None, opcode: int | None = None, starts_display: bool = False) -> dict:
        """Send one request. Returns the decoded reply. Raises LinkError when there is none.

        The request goes into the trace before it is sent, so one that gets no reply is still
        there. After a lost or wrong reply the link is brought back to a frame boundary.

        `keep`: for a request that is one of very many (a block of a file), the trace keeps the
        first `keep` bytes of a good reply and the count of the rest, so the report stays
        readable. `judge(reply) -> text` says what is wrong with a reply ("" for a good one). A
        reply that is refused, or that the judge finds wrong, is kept whole with that text.

        `opcode`: the command the reply must echo, for a request whose second byte is not its
        command (a streamed frame). The trace keeps the first bytes of such a request.

        `starts_display`: the request starts or changes the script's own display. The display
        is marked as the script's own only when the request is really sent: a request that is
        refused here, before the port, must not end in a Stop that would stop a display the
        script never started.
        """
        op = frame[1] if opcode is None else opcode
        if self.halted:
            # Replies carry no request number. After a lost, wrong or unreadable reply on a real
            # port a late one could be taken for the answer to this request, so nothing is sent.
            raise LinkError(f"not sent ({what}): the link failed earlier in this run ({self.state['link_failed']})")
        if starts_display:
            if self.state.get("link_failed") and not self.state.get("own_display"):
                # also on a simulated controller: after a fault the display may be somebody's
                raise LinkError(f"not sent ({what}): the run was stopped earlier ({self.state['link_failed']}), so nothing is shown")
            self.state["own_display"] = True  # from here on a lost reply still ends in Stop
        tx = frame.hex(" ") if opcode is None or len(frame) <= 16 else frame[:7].hex(" ") + f" ... and {len(frame) - 7} more bytes"
        entry = {"t": round(time.monotonic() - self.t0, 3), "what": what, "tx": tx, "rx": ""}
        self.trace.append(entry)
        self._log({"n": len(self.trace), "t": entry["t"], "what": what, "tx": entry["tx"]})
        try:
            try:
                reply = self.link.request(frame, timeout=timeout)
            except LinkError as e:
                entry["error"] = str(e)
                self.state.setdefault("link_failed", f"{what}: {e}")
                self.link.resync()
                raise
            entry["rx"] = reply.hex(" ")
            r = wire.decode_response(reply)
            problem = ""
            if r is None:
                problem = f"{what}: the reply is not a whole frame"
            elif r["echo_cmd"] != op:
                problem = f"{what}: the reply is for command 0x{r['echo_cmd']:02X}, not 0x{op:02X}"
            if problem:
                entry["error"] = problem
                self.state.setdefault("link_failed", problem)
                self.link.resync()
                raise LinkError(problem)
            self._watch(op, r)
            if keep:
                wrong = judge(r) if judge else ("" if r["ok"] else "refused")
                if wrong:
                    entry["error"] = wrong  # kept whole, and shown by itself in the report
                else:
                    entry["many"] = True  # the report shows a run of these as one line
                    if len(reply) > keep:
                        entry["rx"] = reply[:keep].hex(" ") + f" ... and {len(reply) - keep} more bytes"
            return r
        finally:
            done = {"n": len(self.trace), "t": round(time.monotonic() - self.t0, 3), "rx": entry["rx"]}
            if "error" in entry:
                done["error"] = entry["error"]
            self._log(done)

    def read(self, decoder, frame: bytes, what: str, timeout: float = REQUEST_TIMEOUT_S):
        """ask(), then decode. One rule for every command: a reply that the controller marks as
        accepted and that does not decode stops the run (see fault). The script and the firmware
        do not agree on the record, and replies carry no request number. A refusal is a whole
        answer, so this reader does not stop the run for it; a check for which a refusal shows
        that the arena is in use (the identity sweep) stops the run itself."""
        r = self.ask(frame, what, timeout)
        rec = decoder(r)
        if rec is None and r["ok"]:
            self.fault(f"{what}: the reply does not decode")
        return rec

    def _watch(self, opcode: int, r: dict) -> None:
        """Every reply that says whether a display runs is looked at here, whichever check asked
        for it. A display that the script did not start itself is somebody else's: the arena is
        in use. The run is stopped (see fault) and is no record. While the script's own display
        may be on (state "own_display", set before the command that starts it and cleared only
        when the controller says that no display runs) a running display is expected."""
        spec = _SAYS_DISPLAY_RUNS.get(opcode)
        if spec and not self.state.get("own_display"):
            rec = spec[0](r)
            if rec and rec.get(spec[1]):
                self.fault("a display is running on this arena")

    def last_stop(self) -> None:
        """Stop, when the script's own display may still be on: after a check that showed light,
        and when the run ends for any reason. Stop and the mode record that confirms it are the
        only commands still sent after the link has failed, because a display that the script
        started must not be left on. Both replies must echo their command. Only a mode record
        that says no display runs clears "own_display" and "display_left_on"; otherwise the
        state keeps "display_left_on", and the caller tells the tester."""
        if not self.state.get("own_display"):
            return

        def send(frame: bytes, what: str) -> dict | None:
            entry = {"t": round(time.monotonic() - self.t0, 3), "what": what, "tx": frame.hex(" "), "rx": ""}
            self.trace.append(entry)
            n = len(self.trace)
            self._log({"n": n, "t": entry["t"], "what": what, "tx": entry["tx"]})
            r = None
            try:
                reply = self.link.request(frame, timeout=REQUEST_TIMEOUT_S)
                entry["rx"] = reply.hex(" ")
                r = wire.decode_response(reply)
                if not r or r["echo_cmd"] != frame[1]:
                    entry["error"], r = "the reply is not for this command", None
            except Exception as e:  # the link is gone, or the port: nothing more can be sent
                entry["error"] = f"no reply: {e}"
            done = {"n": n, "t": round(time.monotonic() - self.t0, 3), "rx": entry["rx"]}
            if "error" in entry:
                done["error"] = entry["error"]
            self._log(done)
            return r

        try:
            if self.state.get("link_failed"):
                self.link.resync()
        except Exception:
            pass
        dark = False
        if send(wire.encode_stop(), "Stop (the script's own display, at the end)") is not None:
            rec = wire.decode_operating_mode(send(wire.encode_get_operating_mode(), "operating mode (after that Stop)"))
            dark = rec is not None and not rec["running"]
        if dark:
            self.state["own_display"] = False
            self.state.pop("display_left_on", None)
        else:
            self.state["display_left_on"] = True

    def fault(self, text: str) -> None:
        """The run cannot go on as a whole run. Either the link can no longer be trusted (a reply
        was lost, was for another command, or is whole but cannot be read where the same command
        is asked more than once: inventory pages, identity records, health, metronome, mode), or
        the arena was found in use (a display runs, another program started a sweep or cleared
        counters). On a real port the run sends no more commands. The run exits with status 1,
        the report says so, and the run does not become the rig's record."""
        self.state.setdefault("link_failed", text)

    @property
    def halted(self) -> bool:
        """True when ask() will send nothing more (a real port after a fault)."""
        # a link that does not say it is simulated is taken for a real one
        return bool(self.state.get("link_failed")) and not getattr(self.link, "simulated", False)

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


def _decode_health_whole(r) -> dict | None:
    """wire.decode_health, but a record of the version that holds the load (6 and later) and
    is too short to hold it is no record: it was cut."""
    rec = wire.decode_health(r)
    if rec and rec["ver"] >= 6 and "load" not in rec:
        return None
    return rec


# reply -> (decoder, the field that is true while a display runs)
_SAYS_DISPLAY_RUNS = {
    wire.encode_get_health()[1]: (wire.decode_health, "display_active"),
    wire.encode_get_operating_mode()[1]: (wire.decode_operating_mode, "running"),
    wire.encode_get_metronome()[1]: (wire.decode_metronome, "sending"),
}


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
        first_page = ctx.read(wire.decode_panel_inventory, wire.encode_get_panel_inventory(), "panel inventory", timeout=timeout)
        if first_page is None or first_page["first"] != 0:
            ctx.fault("the panel inventory does not decode")
            return None
        entries = list(first_page["entries"])
        ok = True
        while len(entries) < first_page["panel_count"] and ok:
            page = ctx.read(wire.decode_panel_inventory, wire.encode_get_panel_inventory(len(entries)), "panel inventory page")
            if page is None or page["n"] == 0:
                ctx.fault("a page of the panel inventory does not decode")
                return None
            if page["scan_id"] != first_page["scan_id"]:
                ok = False  # a scan ran between two pages: read again
            elif page["first"] != len(entries) or page["panel_count"] != first_page["panel_count"]:
                ctx.fault("the pages of the panel inventory do not fit together")
                return None
            entries.extend(page["entries"])
        if ok:
            if len(entries) != first_page["panel_count"]:
                ctx.fault("the pages of the panel inventory do not fit together")
                return None
            inv = dict(first_page)
            inv["entries"] = entries
            return inv
    ctx.fault("the panel inventory changed between its pages, twice")
    return None


def _present_of(inv: dict | None) -> list[int]:
    return [e["panel"] for e in inv["entries"] if e["status"] in PRESENT] if inv else []


def check_connect(ctx: Context) -> Result:
    info = ctx.read(wire.decode_controller_info, wire.encode_get_controller_info(), "controller info", timeout=FIRST_REQUEST_TIMEOUT_S)
    if info is None:
        return Result("connect", FAIL, "The controller answered, but its info record does not decode.")
    ctx.state["info"] = info
    # 0xCB came with the health record. Firmware without it shows an error on the arena when
    # it gets a command it does not know, so the build is asked for only when capability
    # bit 7 says the command is there.
    ctx.state["fw"] = None
    if info.get("capability", 0) & wire.CAP_HEALTH:
        fw = ctx.read(wire.decode_firmware_version, wire.encode_get_firmware_version(), "firmware version")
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
        return Result("firmware", CHECK, summary + " This is not a release build: " + " and ".join(why) + ".", details)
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
        ctx.state["mode"] = ctx.read(wire.decode_operating_mode, wire.encode_get_operating_mode(), "operating mode")
        if ctx.state["mode"] is None:
            ctx.fault("the operating mode record does not decode, so it is not known whether a display runs")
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


def _rows_text(rows: list[int]) -> str:
    """'row 3', 'rows 3 and 4', 'rows 2, 3 and 4'."""
    if len(rows) == 1:
        return f"row {rows[0]}"
    return "rows " + ", ".join(str(r) for r in rows[:-1]) + " and " + str(rows[-1])


def _shape(ctx: Context) -> dict | None:
    """The shape of the arena for the rest of the run, worked out once from the panel scan:

      driven     rows the controller drives (its stored setting, or all rows of the build)
      cols       columns
      answering  rows (1-based) in which a panel answered
      silent     rows in which the scan found no panel at any position
      found      n when rows 1..n answer and every later row is silent, else None
      named      rows the tester named (--rows), or None
      fitted     the rows the run judges against: `named` when given, else `found`

    None when the firmware does not report the rows it drives, the scan is not valid, or the
    inventory does not fit the rows. A row without power looks the same as a row that is not
    fitted, so `found` is a finding of the scan and the Arena shape check says what it rests on.

    The shape is that of the scan at the start of the run and is not worked out again. When the
    identity sweep finds other panels than that scan, Panel identity fails and
    `inventory_changed` is set, and Panel reply errors then exempts no position.
    """
    if "shape" in ctx.state:
        return ctx.state["shape"]
    inv, fw = ctx.state.get("inventory"), ctx.state.get("fw")
    shape = None
    if inv and fw and fw["rows_setting"] and fw["rows"] and fw["cols"] and inv["flags"] & wire.INVENTORY_FLAGS["presence_valid"] and len(inv["entries"]) == fw["rows"] * fw["cols"]:
        rows, cols = fw["rows"], fw["cols"]
        by_panel = sorted(inv["entries"], key=lambda e: e["panel"])
        row_of = [by_panel[r * cols : (r + 1) * cols] for r in range(rows)]
        answering = [r + 1 for r in range(rows) if any(e["status"] in PRESENT for e in row_of[r])]
        silent = [r + 1 for r in range(rows) if all(e["status"] == ABSENT for e in row_of[r])]
        n = len(answering)
        found = n if n and answering == list(range(1, n + 1)) and silent == list(range(n + 1, rows + 1)) else None
        named = ctx.answers.get("rows")
        shape = {"driven": rows, "cols": cols, "answering": answering, "silent": silent, "found": found, "named": named, "fitted": named or found}
    ctx.state["shape"] = shape
    return shape


def _fitted(ctx: Context) -> tuple[int, int, str] | None:
    """(rows, columns, words for those rows) the run judges against, when they are known and
    lie within the rows the controller drives."""
    shape = _shape(ctx)
    if not shape or not shape["fitted"] or shape["fitted"] > shape["driven"]:
        return None
    n = shape["fitted"]
    words = f"the {n} row{'s' if n != 1 else ''} you named" if shape["named"] else f"the {n} row{'s' if n != 1 else ''} with panels"
    return n, shape["cols"], words


def check_active_rows(ctx: Context) -> Result:
    fw = ctx.state.get("fw")
    if not fw or not fw["rows_setting"]:
        return Result("active-rows", NOT_RUN, "This firmware does not say how many rows it drives.")
    rec = ctx.read(wire.decode_active_rows, wire.encode_get_active_rows(), "active rows")
    if rec is None:
        return Result("active-rows", FAIL, "The controller did not give its row setting.")
    ctx.state["active_rows"] = rec
    source = {0: "nothing stored: every row of the build", 1: "stored in the controller", 2: "the stored record is damaged: every row of the build"}.get(rec["source"], rec["source_name"])
    details = [
        ("Rows the controller drives", f"{rec['rows']} ({source})"),
        ("Rows of the firmware build", str(rec["build_rows"])),
        ("Columns", str(rec["cols"])),
    ]
    if rec["source"] not in (0, 1, 2):
        return Result("active-rows", FAIL, f"The row setting names where it comes from with a value this script does not know ({rec['source']}). The script and the firmware do not agree on this record.", details)
    if (rec["rows"], rec["cols"]) != (fw["rows"], fw["cols"]):
        return Result("active-rows", FAIL, f"The row setting reads {rec['rows']} rows of {rec['cols']}, and the build record {fw['rows']} rows of {fw['cols']}. The two must agree.", details)
    inv = ctx.state.get("inventory")
    if inv is None or not inv["flags"] & wire.INVENTORY_FLAGS["presence_valid"]:
        return Result("active-rows", NOT_RUN, "The controller has not scanned its panels, so the rows with panels are not known.", details)
    shape = _shape(ctx)
    if shape is None:
        return Result("active-rows", FAIL, f"The controller drives {rec['rows']} rows of {rec['cols']}, but its inventory has {inv['panel_count']} positions. The two must agree.", details)
    driven, found, named = shape["driven"], shape["found"], shape["named"]
    details.append(("Rows in which a panel answers", ", ".join(str(r) for r in shape["answering"]) or "none"))
    details.append(("Rows named by the tester", str(named) if named else "not named"))
    if not shape["answering"]:
        return Result("active-rows", FAIL, "No panel answers in any row. Check the power of the panels.", details)
    if named and named > rec["build_rows"]:
        return Result(
            "active-rows",
            FAIL,
            f"You named {named} rows, and this firmware build drives at most {rec['build_rows']}. Name the rows that are fitted. If the arena has {named} rows of panels, it needs the firmware build for that board.",
            details,
        )
    if named and named > driven:
        return Result(
            "active-rows",
            FAIL,
            f"You named {named} rows, and the controller drives {driven} (the firmware build can drive {rec['build_rows']}). Set the controller to drive {named} rows (active panel rows, in Arena Studio), then run again.",
            details,
        )
    if found is None:
        if shape["silent"] and max(shape["answering"]) > min(shape["silent"]):
            holes = [r for r in shape["silent"] if r < max(shape["answering"])]
            return Result("active-rows", FAIL, f"No panel answers in {_rows_text(holes)}, and a later row has panels. Check the power and the cables of {'those rows' if len(holes) > 1 else 'that row'}.", details)
        return Result("active-rows", FAIL, "The scan left positions undecided, so the rows with panels are not known. Run again; if it stays, check the panel power.", details)
    if named and named != found:
        if named > found:
            rest = list(range(found + 1, named + 1))
            text = f"You named {named} rows, and panels answer in {found}. No panel answers in {_rows_text(rest)}: check the power and the cables of {'those rows' if len(rest) > 1 else 'that row'}."
        else:
            text = f"You named {named} rows, and panels answer in {found}. Name the rows that are fitted, or leave --rows out: the script finds the rows with panels."
        return Result("active-rows", FAIL, text, details)
    notes = []
    if rec["source"] == 2:
        notes.append("The row count stored in the controller is damaged, so it drives every row of the build. Store the count again (active panel rows, in Arena Studio).")
    if rec["build_rows"] > driven:
        # The scan covers the rows the controller drives, and no others.
        notes.append(
            f"The firmware build can drive {rec['build_rows']} rows, and the controller is set to drive {driven}. A row beyond those is not scanned, so panels there would not be seen. "
            f"If the arena has more than {driven} row{'s' if driven != 1 else ''} of panels, set the count (active panel rows, in Arena Studio), then run again."
        )
    if found == driven:
        status = CHECK if rec["source"] == 2 else PASS
        return Result("active-rows", status, f"The controller drives {driven} row{'s' if driven != 1 else ''} of {shape['cols']} panels, and panels answer in every row.", details, notes)
    empty = list(range(found + 1, driven + 1))
    text = (
        f"Panels answer in {_rows_text(list(range(1, found + 1)))}. The controller is set to drive {driven} rows. "
        f"This run treats the arena as {found} row{'s' if found != 1 else ''}: the {len(empty) * shape['cols']} empty positions are not counted as faults. "
        f"Set the controller to drive {found} row{'s' if found != 1 else ''} (active panel rows, in Arena Studio): a pattern made for {found} row{'s' if found != 1 else ''} does not play while it drives {driven}, and the start is slower."
    )
    if not named:
        text += f" If {_rows_text(empty)} {'are' if len(empty) > 1 else 'is'} fitted, {'they have' if len(empty) > 1 else 'it has'} no power: a row without power looks the same."
    return Result("active-rows", CHECK, text, details, notes)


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
    fitted = _fitted(ctx)
    if fitted:
        # Judged against the rows that are fitted (named by the tester, else found by the scan).
        # The rows the controller drives beyond them are the Arena shape check's finding.
        n_rows, cols, words = fitted
        by_panel = sorted(inv["entries"], key=lambda e: e["panel"])
        in_rows, beyond = by_panel[: n_rows * cols], by_panel[n_rows * cols :]
        missing = [e["panel"] for e in in_rows if e["status"] not in PRESENT]
        extra = [e["panel"] for e in beyond if e["status"] != ABSENT]  # a panel, or a position the scan left undecided
        details.append(("Rows judged", f"{n_rows} ({'named by the tester' if rows_named else 'found by the scan'})"))
        if not missing and not extra:
            more = f" The controller drives {fw['rows']} rows: see Arena shape." if n_rows < fw["rows"] else ""
            return Result("panels-present", PASS, f"All {len(in_rows)} panels of {words} answered.{more}", details, table=table)
        parts = []
        if missing:
            head = f"You named {n_rows} rows ({len(in_rows)} panels), and {len(in_rows) - len(missing)} of them answered." if rows_named else f"{len(in_rows) - len(missing)} of the {len(in_rows)} panels of {words} answered."
            parts.append(f"{head} No panel at position: {_panels(missing)}.")
        if extra:
            parts.append(f"Beyond {words}, the scan did not find these positions empty: {_panels(extra)}.")
        if rows_named and rows_hint:
            parts.append(rows_hint)
        return Result("panels-present", FAIL, " ".join(parts), details, table=table)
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
    "This check makes the controller scan every position for a panel again and read three pages of settings from each "
    "panel that answers. A panel with firmware older than the query shows the code PE04 on its LEDs. No setting is changed."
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
    earlier = ctx.read(wire.decode_identity_summary, wire.encode_get_panel_identity(), "identity sweep state, before")
    if earlier is None:
        ctx.fault("the state of the identity sweep does not decode")
        return Result("panel-identity", FAIL, "The state of the identity sweep does not decode.")
    if earlier["running"]:
        return Result("panel-identity", NOT_RUN, "An identity sweep is running already: the controller's own sweep after a start, or another program. Wait a minute, close other programs, then run again.")
    r = ctx.ask(wire.encode_start_identity_sweep(), "start the identity sweep", timeout=10.0)
    if r["status"] == STATUS_DISPLAY_ACTIVE:
        ctx.fault("a display is running on this arena (the controller refused the identity sweep)")
        return Result("panel-identity", NOT_RUN, "A display is running, and this check needs it stopped. Stop the display, then run again.")
    if not r["ok"]:
        # for example a file transfer that is going on: the arena is not idle
        ctx.fault("the controller refused the identity sweep (" + _refused(r) + "): the arena is not idle")
        return Result("panel-identity", FAIL, "The controller refused the identity sweep (" + _refused(r) + "). The arena is not idle: something else is using the controller.")
    if wire.decode_panel_inventory(r) is None:
        ctx.fault("the answer to the identity sweep command does not decode")
        return Result("panel-identity", FAIL, "The controller's answer to the identity sweep command does not decode.")
    expected_sweep = (earlier["sweep_id"] + 1) & 0xFF  # the controller counts one up for each sweep it starts
    t_start = time.monotonic()
    while True:
        summary = ctx.read(wire.decode_identity_summary, wire.encode_get_panel_identity(), "identity sweep state")
        if summary is None:
            ctx.fault("the state of the identity sweep does not decode")
            return Result("panel-identity", FAIL, "The state of the identity sweep does not decode.")
        if summary["sweep_id"] not in (earlier["sweep_id"], expected_sweep):
            ctx.fault(f"the controller shows identity sweep {summary['sweep_id']}, not the one this run started: another program is using this controller")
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
            # The controller holds a sweep back while a display runs or a file is moved.
            ctx.fault(f"the identity sweep is not finished after {IDENTITY_WAIT_S:.0f} s: the controller is busy with something else")
            return Result("panel-identity", FAIL, f"The identity sweep is not finished after {IDENTITY_WAIT_S:.0f} s. The controller holds a sweep back while a display runs or a file is moved.")
        time.sleep(0.1)
    took = time.monotonic() - t_start
    # The sweep scans presence again. Its inventory must show the same panels as the scan at
    # start-up: a panel that comes and goes is a fault, and the record must not hide it.
    after = _read_inventory(ctx)
    if after is None:
        return Result("panel-identity", FAIL, "The panel inventory does not decode after the identity sweep.")
    ctx.state["inventory"] = after
    # Until this scan is shown to be valid and to hold the panels of the first one (below), the
    # report must not show its panels under the result of the first scan.
    ctx.state["inventory_changed"] = True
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
        ctx.state["inventory_changed"] = True  # the report must not show this scan's panels under the first scan's result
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
    cut_short = ""  # set when the link was stopped inside the series: the panels after that were not asked
    for panel in _present_of(after):
        try:
            rec = ctx.read(wire.decode_panel_identity, wire.encode_get_panel_identity(panel), f"identity of panel {panel}")
            lost = ""
        except LinkError as e:  # no reply, a wrong one, a cut frame: ask() has set the stop
            rec, lost = None, str(e)
        if rec is None:
            ctx.fault(f"the identity record of panel {panel} does not decode")
            incomplete.append(panel)
            if lost or ctx.halted:
                # The series ends here (on a real port nothing more is sent at all). What was
                # read so far is kept and shown.
                not_asked = [q for q in _present_of(after) if q > panel]
                incomplete.extend(not_asked)
                cut_short = f"The identity record of panel {panel} could not be read" + (f" ({lost})" if lost else "") + ", so the sweep was not read further."
                cut_short += f" Not asked: panel {_panels(not_asked)}." if not_asked else ""
                break
            continue
        if rec["sweep_id"] != summary["sweep_id"]:
            # Another sweep was started while this run read its own: another program is using the controller.
            ctx.fault(f"the identity record of panel {panel} is of sweep {rec['sweep_id']}, not sweep {summary['sweep_id']} that this run started: another program is using this controller")
            not_asked = [q for q in _present_of(after) if q > panel]
            stale.append(panel)
            incomplete.extend(not_asked)
            cut_short = f"The identity record of panel {panel} is of another sweep ({rec['sweep_id']}, not {summary['sweep_id']}), so the sweep was not read further. Another program is using this controller."
            cut_short += f" Not asked: panel {_panels(not_asked)}." if not_asked else ""
            break
        if rec["stale"]:
            # The firmware marks a record stale when a panel's table, label or firmware was written
            # after the sweep. This run writes nothing: another program is using the controller.
            ctx.fault(f"the identity record of panel {panel} is marked stale (the panel was written to after the sweep): another program is using this controller")
            not_asked = [q for q in _present_of(after) if q > panel]
            stale.append(panel)
            incomplete.extend(not_asked)
            cut_short = f"The identity record of panel {panel} is marked stale: the panel was written to after this run's sweep, so the sweep was not read further. Another program is using this controller."
            cut_short += f" Not asked: panel {_panels(not_asked)}." if not_asked else ""
            break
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
    if cut_short:
        also_stale = f" No answer of this sweep from panel: {_panels(stale)}." if stale else ""
        return Result("panel-identity", FAIL, cut_short + f" {len(records)} panels were read before that; they are in the table." + also_stale, details, notes, table)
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


def _test_frame_hint(ctx: Context) -> str:
    """Why no test frame was shown before the replies were judged; '' when one could be."""
    if not ctx.answers.get("display"):
        return "With --display the script shows a test frame first."
    no = _no_display(ctx, "")
    return f"The script showed no test frame: {no.summary}" if no else ""


def check_panel_replies(ctx: Context) -> Result:
    since = "since start-up or the last clear"
    framed = False
    if ctx.answers.get("display") and _no_display(ctx, "panel-replies") is None:
        # With the tester's OK the counters are cleared and a test frame is shown, so that the
        # replies judged are those of this run. It also gives the panels a frame to report
        # their temperature with (the next check).
        problem = _reply_test_frame(ctx)
        if problem:
            return Result("panel-replies", FAIL, problem)
        if problem is None:
            framed = True
            since = f"in a test frame of {TEST_FRAME_S:.0f} s (all-on at range {TEST_FRAME_RANGE})"
    rec = ctx.read(wire.decode_panel_reply_summary, wire.encode_get_panel_reply_stats(), "panel reply counters")
    if rec is None:
        return Result("panel-replies", FAIL, "The reply counters do not decode.")
    ctx.state["replies"] = rec
    stored = rec["psram_empty"] + rec["psram_none"] + rec["psram_mismatch"]
    pixel_bad = rec["empty"] + rec["none"] + rec["mismatch"]
    # The firmware counts every checked reply in exactly one of eight counters (32 bits each).
    adds_up = (rec["match"] + rec["absent"] + pixel_bad + stored) & 0xFFFFFFFF == rec["checked"]
    sum_text = f"The counters do not add up: {rec['checked']} replies checked, {rec['match']} good, {rec['absent']} from empty positions, {pixel_bad + stored} bad."
    details = [
        ("Reply check", "on" if rec["check_on"] else "off"),
        (f"Replies checked {since}", str(rec["checked"])),
        ("Good", str(rec["match"])),
        ("Empty", str(rec["empty"])),
        ("Missing", str(rec["none"])),
        ("Wrong", str(rec["mismatch"])),
        ("Bad after a frame from panel memory (PSRAM)", str(stored)),
        ("From positions known to be empty", str(rec["absent"])),
    ]
    if not rec["check_on"]:
        return Result("panel-replies", CHECK, "The reply check is switched off on this controller.", details)
    if framed:
        details.insert(0, ("Test frame", f"all-on at range {TEST_FRAME_RANGE} for {TEST_FRAME_S:.0f} s, after the counters were cleared"))
        mode = ctx.state.get("mode") or {}
        # one reply per position and frame; half of that is far below any arena that works
        expected = (mode.get("refresh_hz") or 0) * TEST_FRAME_S * rec["panels"]
        if rec["checked"] < 0.5 * expected:
            return Result(
                "panel-replies",
                FAIL,
                f"The test frame ran for {TEST_FRAME_S:.0f} s, and the controller checked {rec['checked']} replies. "
                f"{rec['panels']} positions at {mode.get('refresh_hz')} frames per second give about {expected:.0f}. Frames were not sent, or their replies were not checked.",
                details,
            )
    inv = ctx.state.get("inventory")
    if len(rec["bad_per_panel"]) < rec["panels"]:
        return Result("panel-replies", FAIL, f"The reply counters name {rec['panels']} positions but hold counts for {len(rec['bad_per_panel'])}. The record does not fit itself.", details)
    if inv and rec["panels"] != inv["panel_count"]:
        return Result("panel-replies", FAIL, f"The reply counters are for {rec['panels']} positions and the panel inventory has {inv['panel_count']}. The two must agree.", details)
    if rec["checked"] and rec["match"] == 0:
        # before any explanation below: an arena on which no reply is good is not explained by empty positions
        return Result("panel-replies", FAIL, f"{rec['checked']} replies checked {since}, and not one good.", details)
    # The counts per panel hold the three classes after a pixel frame (not the PSRAM ones) and stop at 65535.
    bad_panels = [i + 1 for i, n in enumerate(rec["bad_per_panel"]) if n]
    if stored or pixel_bad or bad_panels:
        parts = []
        if pixel_bad or bad_panels:
            parts.append(f"{pixel_bad} bad replies {since}")
        if stored:
            # For the five-byte block this firmware sends, these are error counts like the others
            # (firmware README, panel reply check). The summary names no panel for them.
            parts.append(f"{stored} bad replies after a frame from panel memory (PSRAM)")
        head = " and ".join(parts) + "."
        fw = ctx.state.get("fw")
        rows_named = ctx.answers.get("rows")
        scanned = bool(inv and inv["flags"] & wire.INVENTORY_FLAGS["presence_valid"])
        no_panel = {e["panel"] for e in inv["entries"] if e["status"] == ABSENT} if scanned else set()
        # Positions that are meant to be empty: beyond the rows that are fitted (named by the
        # tester, else the rows in which the scan found panels: the Arena shape check says what
        # that rests on). That needs the rows the controller drives (firmware that reports the
        # setting). A position in a fitted row where the scan found no panel is not explained.
        fitted = _fitted(ctx) if scanned else None
        shape_known = bool(fitted)
        beyond = {p for p in no_panel if p > fitted[0] * fitted[1]} if shape_known else set()
        words = fitted[2] if fitted else ""
        on_beyond = [p for p in bad_panels if p in beyond]
        on_silent = [p for p in bad_panels if p in no_panel and p not in beyond]
        on_answering = [p for p in bad_panels if p not in no_panel]
        if on_answering or on_silent:
            where = []
            if on_answering:
                where.append(f"Bad replies on panel: {_panels(on_answering)}.")
            if on_silent:
                if shape_known:
                    why = f"These are in {words}, so a panel there has no power or a bad connector."
                elif not rows_named:
                    why = "An empty position and a panel without power look the same: say how many rows are fitted (--rows)."
                else:
                    why = "An empty position and a panel without power look the same, and this firmware does not say which rows it drives, so the script cannot tell which of these are meant to be empty."
                where.append(f"Bad replies on positions where the scan found no panel: {_panels(on_silent)}. {why}")
            if on_beyond:
                where.append(f"Also on positions beyond {words}: {_panels(on_beyond)}.")
            return Result("panel-replies", FAIL, head + " " + " ".join(where), details)
        # One case is not a fault to repair: a position that is meant to be empty gives "missing"
        # replies until the controller has scanned its panels (the dark frames at start-up go out
        # before the scan). It is accepted only when the records leave nothing else open.
        why_not = ""
        if not adds_up:
            why_not = sum_text
        elif stored:
            why_not = "The replies after a frame from panel memory are not named by panel."
        elif not bad_panels:
            why_not = "The controller names no panel."
        elif rec["empty"] or rec["mismatch"]:
            why_not = f"{rec['empty']} empty and {rec['mismatch']} wrong replies cannot come from a position with no panel, and the controller's counts per panel do not say which reply came from where."
        elif any(n >= 0xFFFF for n in rec["bad_per_panel"]):
            why_not = "A count per panel is at its limit (65535), so the counts cannot account for every bad reply."
        elif sum(rec["bad_per_panel"]) != pixel_bad:
            why_not = f"The counts per panel add up to {sum(rec['bad_per_panel'])}, not {pixel_bad}, so some bad replies are not accounted for."
        elif ctx.state.get("inventory_changed"):
            why_not = "The panels found changed during this run, so a position that is empty now may have held a panel."
        if why_not:
            seen = f" The counts per panel name only positions beyond {words} ({_panels(on_beyond)})." if on_beyond else ""
            return Result("panel-replies", FAIL, head + seen + " " + why_not, details)
        # Not a finding of its own: the positions are empty because the controller drives more
        # rows than are fitted, and the Arena shape check carries that (and what it rests on).
        return Result(
            "panel-replies",
            PASS,
            f"No bad reply from a panel. {pixel_bad} missing replies {since} are all from positions beyond {words}, where the scan found no panel ({_panels(on_beyond)}). "
            "The controller counts such replies until it has scanned its panels after a start. The counts per panel account for every one. See Arena shape.",
            details,
        )
    if rec["checked"] == 0:
        if not adds_up:
            return Result("panel-replies", CHECK, sum_text, details)
        return Result(
            "panel-replies",
            NOT_RUN,
            ("No reply has been checked since start-up or the last clear, so there is none to judge. " + _test_frame_hint(ctx)).strip(),
            details,
        )
    if not adds_up:
        # the firmware counts the replies of positions it knows to be empty among the checked ones
        return Result("panel-replies", CHECK, sum_text, details)
    return Result("panel-replies", PASS, f"{rec['checked']} replies checked {since}, none bad.", details)


def check_panel_temperature(ctx: Context) -> Result:
    rec = ctx.read(wire.decode_panel_tail_table, wire.encode_get_panel_tail(), "panel temperatures")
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
            + ("Panels report with their replies to frames. " + _test_frame_hint(ctx)).strip(),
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


# ── C. display ───────────────────────────────────────────────────────────────────────────
#
# These checks show light. They run only when the tester allows it (--display, or the question
# at the start), on a board that passed the board check, in Standard mode. What the script
# starts it also ends: every check that shows light ends with Stop and then reads that no
# display runs (see _shown and Context.last_stop).
#
# Where the board has a supply current monitor (the 10-10 v2) the light is judged by the
# current it draws, so these checks need no person. A person at the terminal is asked what the
# arena shows; with nobody there, what only eyes can tell is reported as not confirmed.
#
# The limits are from one bench arena (2026-12-30: 10-10 v2 controller, 20 panels of two
# versions, USB-C PD supply at 5 V). Mean current above the dark arena: a frame of zeros
# +122 mA, one LED bank at level 15 and range 3 +162 to +190 mA, all four banks +316 mA; all-on
# at ranges 6 to 2 +237, 247, 269, 317, 423 mA; levels 0 to 15 rise from +122 to +316 mA with
# three pairs of equal neighbors (5/6, 10/11, 14/15).

DISPLAY_NOTE = (
    "With --display the script shows light on the arena: all LEDs on at a dim brightness range (never brighter than range 2, a quarter of full), "
    "its own test frames at range 3, and a test pattern from the SD card. It ends every display, with Stop or with all-off, and reads that no display runs. "
    "Stop also sets Analog Out to 0 V and the Digital IO outputs low. The script clears the panel reply counters. "
    "An output that is set to follow the display (Analog Out in frame-number mode, a Digital IO port that gives a pulse per frame) follows these displays too. "
    "No setting is stored. The controller keeps the range of the last all-on until it restarts."
)


def display_commands(trace: list[dict]) -> int:
    """How many commands of a run started or changed a display (all-on, a streamed frame, a
    trial). The report says what was shown, not only what was allowed."""
    n = 0
    for t in trace:
        tx = t.get("tx", "").split()
        if tx[:1] == ["32"] and tx[3:5] == ["46", "52"]:
            n += 1  # a streamed frame: 32, length, "FR"
        elif tx[1:2] in (["ff"], ["08"]) and tx[:1] != ["32"]:
            n += 1
    return n
NO_SUPPLY = "The supply current could not be read (this board or firmware has no reading, or too few of its samples were fresh)."
DISPLAY_LEFT_ON = (
    "The script could not confirm that its own display stopped. THE ARENA MAY STILL SHOW LIGHT. "
    "Send Stop from Arena Studio, or switch the arena's power off and on."
)
BRIGHTEST_ALL_ON_RANGE = 2  # a brighter all-on releases more load at once than a USB-C PD supply takes (bench, 2026-12-30)
TEST_FRAME_RANGE = wire.RANGE_MAX  # the dimmest
TEST_FRAME_S = 4.0  # the test frame of the reply check
SUPPLY_WINDOW_MS = 210  # the supply current is the mean of this many 1 ms samples
SETTLE_S = 0.3  # after the display changed, before the supply current is read: longer than the window
LOOK_S = 3.0  # a frame for a person stays this long when nobody is asked
BANK_LOOK_S = 1.0  # each LED bank, when a person is asked
LIGHT_MIN_MA_PER_PANEL = 12.0  # all-on at range 2, above the dark arena (bench: 21 per panel; a display of dark frames alone adds 6)
SUPPLY_READ_S = 2.0  # one reading of the supply current takes no longer than this
BANK_MIN_MA_PER_PANEL = 1.0  # one LED bank at range 3, above a frame of zeros (bench: 2.0 to 3.4)
RETURN_MA = 15.0  # after the display ends the current is back within this of the dark value (or 10 % of the rise)
STEP_JUDGED_MA = 8.0  # the ratio of two range steps is judged when the smaller is this large
STEP_RATIO = (1.4, 3.2)  # a range step adds about twice the current of the one before
LEVEL_FALL_MA = 4.0  # a gray level may read this much below a darker one (or 3 % of the span)
PLAY_RATE = 20  # frames per second: one period of the ramp per second
PLAY_S = 4.0  # the trial ends by itself after this
PLAY_WATCH_S = 3.0  # the frame position is read for this long
PLAY_RATE_TOLERANCE = 0.10
STOPPED_TRIAL_S = 2.0  # the trial that is stopped after a quarter of its time
FILE_BANKS = ["bringup_01_bank0.pat", "bringup_02_bank1.pat", "bringup_03_bank2.pat", "bringup_04_bank3.pat"]
FILE_ALL_BANKS = "bringup_05_all_banks.pat"
FILE_LEVELS = "bringup_07_levels_16f.pat"
FILE_RAMP = "bringup_08_ramp_move_20f.pat"
FILE_MAP = "bringup_09_panel_map.pat"


def _no_display(ctx: Context, cid: str) -> Result | None:
    """Why a check that shows light does not run now (a NOT RUN result), or None when it may."""
    if not ctx.answers.get("display"):
        return Result(cid, NOT_RUN, "This check shows light on the arena. You did not allow it. Run again with --display to allow it.")
    if ctx.state.get("display_left_on"):
        return Result(cid, NOT_RUN, DISPLAY_LEFT_ON)
    if ctx.state.get("link_failed"):
        return Result(cid, NOT_RUN, f"The run was stopped earlier ({ctx.state['link_failed']}). Nothing more is shown.")
    if ctx.state.get("no_more_display"):
        return Result(cid, NOT_RUN, ctx.state["no_more_display"])
    if not ctx.has(wire.FEATURE["range"]):
        return Result(cid, NOT_RUN, "This firmware does not list the brightness range (feature bit 14). Every display command of this script ends with a range, so nothing is shown.")
    if not (ctx.state.get("info") or {}).get("capability", 0) & wire.CAP_HEALTH:
        return Result(cid, NOT_RUN, "This firmware has no health record, so a restart of the controller during a display could not be seen. Nothing is shown.")
    if not ctx.state.get("board_verified"):
        return Result(cid, NOT_RUN, "The board check did not pass (see Board id). Nothing is shown until the firmware is known to be the build for the board you named.")
    rec = ctx.state.get("mode")
    if rec is None:
        return Result(cid, NOT_RUN, "The operating mode was not read, so the script does not know how the arena would show a frame.")
    if rec["custom"] or rec["mode"] != wire.MODES[0]["value"]:
        return Result(cid, NOT_RUN, f"The controller is in {rec['label']} mode. This version shows its frames in Standard mode only. Select Standard in Arena Studio, then run again.")
    if not ctx.state.get("mode_ok"):
        return Result(cid, NOT_RUN, "The operating mode record did not pass (see Operating mode record). Nothing is shown until the controller's mode is one the script knows.")
    if not _present(ctx):
        return Result(cid, NOT_RUN, "The scan found no panel, so there is nothing to light.")
    return None


def _no_more_display(ctx: Context, why: str) -> None:
    """After a restart of the controller or a fault of its supply during a display: what the
    run read before (board, panels, mode) is of another start, and the load must not be
    repeated. No later check shows anything."""
    ctx.state.setdefault("no_more_display", f"{why} Nothing more is shown in this run. Find the cause, then run again.")


def _supply_ma(ctx: Context, what: str, window_ms: int = SUPPLY_WINDOW_MS) -> float | None:
    """The mean supply current of the last `window_ms` milliseconds, in mA. None when there is
    no reading: a board or firmware without one, or too few fresh samples in the window."""
    if not (ctx.has(wire.FEATURE["ai_sampler"]) and ctx.has(wire.FEATURE["modes"]) and ctx.has(wire.FEATURE["power_input"])):
        return None  # 0x97 came with the modes (bit 15), on top of the sampler (bit 2); the supply needs bit 16
    label = f"supply current ({what})"

    def judge(r: dict) -> str:
        return "" if wire.decode_analog_samples(r) else ("refused" if not r["ok"] else "does not decode")

    def samples(first: int | None, count: int) -> dict | None:
        r = ctx.ask(wire.encode_get_analog_samples(first, count), label, keep=14, judge=judge)
        rec = wire.decode_analog_samples(r)
        if rec is None and r["ok"]:
            ctx.fault("the 1 ms samples do not decode")
            raise LinkError("the 1 ms samples do not decode")
        return rec

    head = samples(None, 1)
    if head is None or not head["supply_present"]:
        return None
    end = head["next"]
    first = max(0, end - window_ms)
    values: list[int] = []
    deadline = time.monotonic() + SUPPLY_READ_S
    while first < end and time.monotonic() < deadline:
        want = min(wire.SAMPLES_MAX, end - first)
        rec = samples(first, want)
        if rec is None or rec["count"] == 0:
            break
        if rec["first"] < first or rec["count"] > want:
            # every page must start at or after the sample asked for, or this loop never ends
            ctx.fault("the 1 ms samples came back out of order")
            raise LinkError(f"the 1 ms samples came back out of order (asked from {first}, got {rec['count']} from {rec['first']})")
        values += [s["supply_ma"] for s in rec["samples"] if not s["supply_held"]]
        first = rec["first"] + rec["count"]
    if len(values) < window_ms // 4:
        return None  # too few fresh values to call it a mean
    return sum(values) / len(values)


def _dark_ma(ctx: Context) -> float | None:
    """The supply current of the dark arena, before a check shows anything. The check before
    may have ended its display a moment ago, and the mean reaches back SUPPLY_WINDOW_MS, so
    this waits first (bench, 2026-12-30: without the wait the dark value held the light of the
    check before)."""
    time.sleep(SETTLE_S)
    return _supply_ma(ctx, "dark")


def _show(ctx: Context, frame: bytes, what: str, opcode: int | None = None) -> dict:
    """Send a command that starts or changes the script's own display (see Context.ask)."""
    return ctx.ask(frame, what, opcode=opcode, starts_display=True)


def _running_now(ctx: Context, what: str) -> bool:
    """Whether a display runs, from a fresh mode record (the record of the start of the run is
    left as it is)."""
    rec = ctx.read(wire.decode_operating_mode, wire.encode_get_operating_mode(), f"operating mode ({what})")
    if rec is None:
        ctx.fault("the operating mode record does not decode, so it is not known whether a display runs")
        raise LinkError("the operating mode record does not decode")
    return rec["running"]


def _stop_display(ctx: Context) -> bool:
    """Stop, then the controller must say that no display runs. True when it does."""
    r = ctx.ask(wire.encode_stop(), "Stop")
    if _running_now(ctx, "after Stop"):
        ctx.state["display_left_on"] = True
        ctx.fault("a display still runs after Stop")
        return False
    ctx.state["own_display"] = False
    if not r["ok"]:
        # the firmware answers Stop with an error when Analog Out did not answer; the display is dark
        ctx.state["stop_problem"] = _refused(r)
        return False
    return True


def _end_display(ctx: Context) -> None:
    """The end of every check that shows light. Never raises."""
    if not ctx.state.get("own_display"):
        return
    try:
        if not ctx.halted:
            _stop_display(ctx)
    except LinkError as e:
        ctx.fault(f"Stop: {e}")
    ctx.last_stop()  # sends nothing when the display is known to be off


def _guard_start(ctx: Context) -> tuple:
    """The controller's up-time and its power input, before a display. Raises LinkError when
    the up-time cannot be read: then nothing is shown."""
    ctx.state.pop("stop_problem", None)  # of an earlier check
    return _uptime_ms(ctx), _power_now(ctx, "before the display")


def _supply_not_ready(ctx: Context, start: tuple) -> str:
    """Why nothing is shown now, from the power input before the display; '' when it is good."""
    if not ctx.has(wire.FEATURE["power_input"]):
        return ""
    power = start[1]
    if not power or not power["chip"] or not power["power_good"]:
        return "The power input does not report a good supply now (see Supply power), so nothing is shown."
    return ""


def _guard_end(ctx: Context, start: tuple) -> str:
    """After a display has ended: what happened to the controller or its supply while it was
    shown, or ''. A restart or a supply fault also keeps every later check from showing
    anything (see _no_more_display). Every check that shows light goes through this."""
    if ctx.state.get("link_failed"):
        return ""  # nothing more can be asked; the check has failed for that reason
    try:
        up1, power1 = _uptime_ms(ctx), _power_now(ctx, "after the display")
    except LinkError as e:
        ctx.fault(f"after a display: {e}")
        _no_more_display(ctx, "The controller could not be read after a display.")
        return f"The controller could not be read after the display ({e}), so a restart is not ruled out."
    if _restarted(start[0], up1):
        _no_more_display(ctx, "The controller restarted during a display.")
        return "The controller restarted during this check (its up-time went back). The supply did not hold the display, or the release of its load."
    problem = _power_problem(ctx, start[1], power1)
    if problem:
        _no_more_display(ctx, "The power input reported a fault, or could not be read, during a display.")
    return problem


def _shown(ctx: Context, cid: str, body) -> Result:
    """Run the part of a check that shows light. Whatever happens in it, the display is
    stopped after it; a display that could not be stopped fails the check. So does a restart
    of the controller or a fault of its supply while the display was shown."""
    start = _guard_start(ctx)
    not_ready = _supply_not_ready(ctx, start)
    if not_ready:
        return Result(cid, NOT_RUN, not_ready)
    fault_before = ctx.state.get("link_failed")
    try:
        res = body()
    finally:
        _end_display(ctx)
    if ctx.state.get("display_left_on") or ctx.state.get("own_display"):
        return Result(cid, FAIL, DISPLAY_LEFT_ON, res.details, res.notes, res.table)
    stop_problem = ctx.state.pop("stop_problem", None)
    if ctx.state.get("link_failed") and not fault_before and res.status != FAIL:
        # for one, a Stop that left the display on and a second Stop that ended it
        return Result(cid, FAIL, f"The run was stopped during this check ({ctx.state['link_failed']}). The display is dark now.", res.details, res.notes, res.table)
    problem = _guard_end(ctx, start)
    if problem:
        return Result(cid, FAIL, problem, res.details, res.notes, res.table)
    if stop_problem and res.status != FAIL:
        return Result(cid, FAIL, f"The controller answered Stop with an error ({stop_problem}). The display is dark.", res.details, res.notes, res.table)
    return res


def _look(ctx: Context, question: str) -> bool | None:
    """Ask the person at the terminal. None when nobody is there or no answer was given."""
    return ctx.person(question) if ctx.person else None


def _restarted(up_before: int | None, up_after: int | None) -> bool:
    return up_before is not None and up_after is not None and up_after < up_before


def _power_now(ctx: Context, what: str) -> dict | None:
    if not ctx.has(wire.FEATURE["power_input"]):
        return None
    return ctx.read(wire.decode_power_input, wire.encode_get_power_input(), f"power input ({what})")


def _power_problem(ctx: Context, before: dict | None, after: dict | None) -> str:
    """What the power input says went wrong between two readings; '' when nothing did. On a
    board with a power input both readings are needed: a missing one is not a pass."""
    if not ctx.has(wire.FEATURE["power_input"]):
        return ""
    if not before or not after:
        return "The power input could not be read before and after the display, so a drop of the supply is not ruled out."
    if not after["chip"]:
        return "The power input chip did not answer after the display, so a drop of the supply is not ruled out."
    if not after["power_good"]:
        return "The power input reports that the supply is not good after the display ended."
    if after["power_good_drops"] != before["power_good_drops"]:
        return "The supply dropped out during this check (the power input counted a power-good drop)."
    if after["hard_resets"] != before["hard_resets"]:
        return "The USB-C supply was reset during this check (the power input counted a hard reset)."
    return ""


def _ma(value: float | None) -> str:
    return "not measured" if value is None else f"{value:.0f} mA"


def _test_frames(ctx: Context, cid: str):
    """(files, positions) for the frames the script streams: the test pattern files of the
    repository, cut to the positions this controller drives. A NOT RUN result when they do not
    fit this controller."""
    try:
        found = _pattern_set(ctx)
    except (OSError, ValueError, KeyError) as e:
        return Result(cid, FAIL, f"The script's own test patterns cannot be used ({e}). This is a fault of the script's files, not of the arena.")
    if found is None:
        return Result(cid, NOT_RUN, "There are no test frames for this board yet.")
    _name, man, files = found
    shape = _shape(ctx)
    if not shape:
        return Result(cid, NOT_RUN, "The rows and columns this controller drives are not known (see Arena shape), so a frame of the right size cannot be made.")
    if shape["cols"] != man.get("cols") or shape["driven"] > man.get("rows", 0) or man.get("levels") != 16:
        return Result(
            cid,
            NOT_RUN,
            f"The test frames are made for {man.get('rows')} rows of {man.get('cols')} panels, and this controller drives {shape['driven']} rows of {shape['cols']}.",
        )
    return files, shape["driven"] * shape["cols"]


def _stream(ctx: Context, files: dict, name: str, frame_index: int, positions: int, what: str) -> dict:
    payload = wire.stream_payload(files[name], frame_index, positions)
    return _show(ctx, wire.encode_stream_frame(payload), what, opcode=wire.STREAM_FRAME)


def check_panel_map(ctx: Context) -> Result:
    cid = "panel-map"
    no = _no_display(ctx, cid)
    if no:
        return no
    frames = _test_frames(ctx, cid)
    if isinstance(frames, Result):
        return frames
    files, positions = frames

    def body() -> Result:
        dark = _dark_ma(ctx)
        r = _stream(ctx, files, FILE_MAP, 0, positions, "frame with the panel numbers")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused the frame with the panel numbers ({_refused(r)}).")
        time.sleep(SETTLE_S)
        lit = _supply_ma(ctx, "panel numbers")
        running = _running_now(ctx, "panel numbers")
        details = [("Frame", f"{FILE_MAP}, streamed at range {_frame_range(files[FILE_MAP])} to {positions} positions")]
        if dark is not None and lit is not None:
            details.append(("Supply current", f"{lit:.0f} mA, {lit - dark:+.0f} mA against the dark arena"))
        if not running:
            return Result(cid, FAIL, "The controller took the frame, and its mode record says that no display runs.", details)
        seen = _look(
            ctx,
            "Look at the arena. Every panel shows its position number, and a square in its bottom left corner. "
            "Panel 1 is the first panel of row 1 (the bottom row), and the numbers count along each row. "
            "Are the numbers in that order, upright, with the square at the bottom left?",
        )
        if seen is None and not ctx.person:
            time.sleep(LOOK_S)
        if seen is False:
            return Result(
                cid,
                FAIL,
                "You saw the panel numbers in another order, or not upright. Check that each column cable goes to its own column connector, and that every panel sits the right way up.",
                details,
            )
        if seen is None:
            return Result(cid, CHECK, "The frame with the panel numbers was shown, and nobody confirmed the order. Only a look at the arena can tell it: run again at the arena and answer the question.", details)
        return Result(cid, PASS, "You confirmed it: the panel numbers are in order and upright.", details)

    return _shown(ctx, cid, body)


def _frame_range(file_bytes: bytes) -> int:
    """The brightness range a 16-level pattern file stores (the last byte of its first block)."""
    return file_bytes[18 + 4 + 202]


def check_all_on_off(ctx: Context) -> Result:
    cid = "all-on-off"
    no = _no_display(ctx, cid)
    if no:
        return no
    rng = BRIGHTEST_ALL_ON_RANGE
    panels = len(_present(ctx))

    def body() -> Result:
        dark = _dark_ma(ctx)
        r = _show(ctx, wire.encode_all_on(rng), f"all-on at range {rng}")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused all-on at range {rng} ({_refused(r)}).")
        time.sleep(SETTLE_S)
        lit = _supply_ma(ctx, "all-on")
        running = _running_now(ctx, "all-on")
        seen = _look(ctx, "Look at the arena. Is every panel lit? (A single dark LED is for the LED scan, not for this question.)") if running else None
        r = ctx.ask(wire.encode_all_off(), "all-off")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused all-off ({_refused(r)}).")
        time.sleep(SETTLE_S)
        after = _supply_ma(ctx, "after all-off")
        still = _running_now(ctx, "after all-off")
        if not still:
            ctx.state["own_display"] = False
        details = [
            ("All-on", f"range {rng} (a quarter of full brightness)"),
            ("Supply current, dark", _ma(dark)),
            ("Supply current, all-on", _ma(lit)),
            ("Supply current, after all-off", _ma(after)),
        ]
        if not running:
            return Result(cid, FAIL, "The controller took all-on, and its mode record says that no display runs.", details)
        if still:
            return Result(cid, FAIL, "A display still runs after all-off.", details)
        measured = dark is not None and lit is not None and after is not None
        if dark is not None and lit is not None:  # the rise is judged also when the current after all-off is missing
            rise, need = lit - dark, LIGHT_MIN_MA_PER_PANEL * panels
            if rise < need:
                return Result(
                    cid,
                    FAIL,
                    f"All-on at range {rng} raised the supply current by {rise:.0f} mA. {panels} panels should add {need:.0f} mA or more. The panels get no LED power, or they do not light.",
                    details,
                )
        if dark is not None and after is not None:
            limit = max(RETURN_MA, 0.1 * (lit - dark)) if lit is not None else RETURN_MA
            if abs(after - dark) > limit:
                return Result(cid, FAIL, f"After all-off the supply current is {after:.0f} mA, and it was {dark:.0f} mA before. The arena did not go dark.", details)
        if seen is False:
            return Result(cid, FAIL, "You saw a panel that stayed dark while every LED was on. Check that panel's seat and its column's power.", details)
        if not measured and any(v is not None for v in (dark, lit, after)):
            return Result(cid, CHECK, "All-on and all-off were taken, and the mode record followed. The supply current could not be read at every step, so it does not confirm that the LEDs lit and went dark.", details)
        if not measured and seen is None:
            return Result(
                cid,
                CHECK,
                "All-on and all-off were taken, and the mode record followed. " + NO_SUPPLY + " Nobody looked at the arena, so the light itself is not confirmed.",
                details,
            )
        notes = []
        if seen is None:
            notes.append("Nobody was asked to look. The supply current shows that LEDs lit and went dark. It does not show that every panel did: Dead and weak LEDs does that.")
        if measured:
            text = f"All-on at range {rng} raised the supply current by {lit - dark:.0f} mA ({panels} panels). All-off brought it back to the dark value."
        else:
            text = "You confirmed that every panel lit. All-on and all-off were taken, and the mode record followed."
        return Result(cid, PASS, text, details, notes)

    return _shown(ctx, cid, body)


def check_colors_gray(ctx: Context) -> Result:
    cid = "colors-gray"
    no = _no_display(ctx, cid)
    if no:
        return no
    frames = _test_frames(ctx, cid)
    if isinstance(frames, Result):
        return frames
    files, positions = frames
    panels = len(_present(ctx))

    def body() -> Result:
        hold = BANK_LOOK_S if ctx.person else 0.0
        if ctx.person:
            ctx.say("Look at the arena now: one LED color at a time (4 frames), then all LEDs in 16 steps from dark to bright.")

        def shown(name: str, index: int, what: str, extra: float = 0.0) -> float | None:
            r = _stream(ctx, files, name, index, positions, what)
            if not r["ok"]:
                raise _Refused(f"The controller refused the frame '{what}' ({_refused(r)}).")
            time.sleep(SETTLE_S)
            value = _supply_ma(ctx, what)
            if extra:
                time.sleep(extra)
            return value

        try:
            zero = shown(FILE_LEVELS, 0, "level 0 (a dark frame)")
            banks = [shown(name, 0, f"LED bank {i}", hold) for i, name in enumerate(FILE_BANKS)]
            all_banks = shown(FILE_ALL_BANKS, 0, "all four LED banks", hold)
            levels = [zero] + [shown(FILE_LEVELS, n, f"level {n}") for n in range(1, 16)]
        except _Refused as e:
            return Result(cid, FAIL, str(e))
        running = _running_now(ctx, "gray levels")
        seen = _look(ctx, "Did you see four frames, each with one LED color on every panel, and then all LEDs in steps from dark to bright?") if running else None
        details = [("Frames", f"streamed at range {_frame_range(files[FILE_LEVELS])} to {positions} positions: 4 LED banks, all banks, 16 levels")]
        if not running:
            return Result(cid, FAIL, "The controller took the frames, and its mode record says that no display runs.", details)
        values = banks + [all_banks] + levels
        measured = all(v is not None for v in values)
        table = None
        if measured:
            rows = [[f"LED bank {i}", f"{b - zero:.0f}"] for i, b in enumerate(banks)]
            rows.append(["All four LED banks", f"{all_banks - zero:.0f}"])
            rows += [[f"Level {n}", f"{v - zero:.0f}"] for n, v in enumerate(levels)]
            table = {"head": ["Frame", "Supply current above a dark frame (mA)"], "rows": rows}
            need = BANK_MIN_MA_PER_PANEL * panels
            weak = [i for i, b in enumerate(banks) if b - zero < need]
            if weak:
                return Result(
                    cid,
                    FAIL,
                    f"LED bank {_panels(weak)} adds less than {need:.0f} mA to a dark frame ({panels} panels). The LEDs of that bank do not light. "
                    "(The bank's color depends on the panel version: see the panel's LED map.)",
                    details,
                    table=table,
                )
            total, parts = all_banks - zero, sum(b - zero for b in banks)
            if not 0.6 * parts <= total <= 1.4 * parts:
                return Result(cid, FAIL, f"All four banks together add {total:.0f} mA, and the four one by one add {parts:.0f} mA. The two should be about equal.", details, table=table)
            span = levels[15] - zero
            if span < 0.6 * total:
                return Result(cid, FAIL, f"Level 15 adds {span:.0f} mA to a dark frame, and the frame of all banks at level 15 adds {total:.0f} mA. The two frames are the same picture.", details, table=table)
            tolerance = max(LEVEL_FALL_MA, 0.03 * span)
            fell = [n for n in range(1, 16) if levels[n] < max(levels[:n]) - tolerance]
            if fell:
                return Result(cid, FAIL, f"Gray level {_panels(fell)} draws less current than a darker level. The levels must not get darker as they rise.", details, table=table)
            middle = (levels[8] - zero) / span
            if not 0.2 <= middle <= 0.9:
                return Result(
                    cid,
                    FAIL,
                    f"Level 8 draws {100 * middle:.0f} % of what level 15 draws above a dark frame. It should be between the two: the panels do not show gray levels.",
                    details,
                    table=table,
                )
        if seen is False:
            return Result(cid, FAIL, "You did not see four colors one at a time and then steps from dark to bright. Run the check again and watch; if it shows the same, see the table for what the current says.", details, table=table)
        if not measured and any(v is not None for v in values):
            return Result(cid, CHECK, "The frames were shown. The supply current could not be read for every frame, so the LED banks and the levels were not judged.", details)
        if not measured and seen is None:
            return Result(cid, CHECK, "The frames were shown. " + NO_SUPPLY + " Nobody looked at the arena, so the light itself is not confirmed.", details)
        notes = []
        if seen is None:
            notes.append("Nobody was asked to look. The supply current shows that every bank lights and that the levels rise. It does not show the colors.")
        if measured:
            equal = [f"{n - 1}/{n}" for n in range(1, 16) if abs(levels[n] - levels[n - 1]) <= 2.0]
            if equal:
                notes.append(f"Neighbor levels that draw the same current (within 2 mA): {', '.join(equal)}. The panel's table of on-times decides how far apart two levels are.")
            text = (
                f"Each LED bank lights ({min(b - zero for b in banks):.0f} to {max(b - zero for b in banks):.0f} mA above a dark frame), "
                f"and the 16 levels rise to {levels[15] - zero:.0f} mA without falling."
            )
        else:
            text = "You confirmed the four colors and the steps from dark to bright."
        return Result(cid, PASS, text, details, notes, table)

    return _shown(ctx, cid, body)


class _Refused(Exception):
    """A frame of a sequence was refused: the check ends with this text."""


def check_range(ctx: Context) -> Result:
    cid = "range"
    no = _no_display(ctx, cid)
    if no:
        return no
    steps = list(range(wire.RANGE_MAX, BRIGHTEST_ALL_ON_RANGE - 1, -1))  # 6, 5, 4, 3, 2

    def body() -> Result:
        dark = _dark_ma(ctx)
        if dark is None:
            return Result(cid, NOT_RUN, NO_SUPPLY + " The light sensor part of this check is not built yet, so there is nothing to judge.")
        values: list[float] = []
        for rng in steps:
            r = _show(ctx, wire.encode_all_on(rng), f"all-on at range {rng}")
            if not r["ok"]:
                return Result(cid, FAIL, f"The controller refused all-on at range {rng} ({_refused(r)}).")
            time.sleep(SETTLE_S)
            value = _supply_ma(ctx, f"range {rng}")
            if value is None:
                return Result(cid, FAIL, f"The supply current could not be read at range {rng}.")
            values.append(value)
        rec = ctx.read(wire.decode_operating_mode, wire.encode_get_operating_mode(), "operating mode (all-on)")
        stopped = _stop_display(ctx)  # the largest release of load in this run
        time.sleep(SETTLE_S)
        after = _supply_ma(ctx, "after Stop") if stopped else None
        added = [b - a for a, b in zip(values, values[1:])]
        table = {
            "head": ["Range", "Supply current (mA)", "Above the dark arena (mA)", "Added by this step (mA)"],
            "rows": [[str(rng), f"{v:.0f}", f"{v - dark:.0f}", "" if i == 0 else f"{added[i - 1]:.0f}"] for i, (rng, v) in enumerate(zip(steps, values))],
        }
        details = [("Supply current, dark", _ma(dark)), ("Supply current, after Stop", _ma(after)), ("Brightest range shown", f"{steps[-1]} (ranges 1 and 0 are not shown: see the guide)")]
        if not stopped:
            stop_problem = ctx.state.pop("stop_problem", None)
            text = f"The controller answered Stop with an error ({stop_problem}). The display is dark." if stop_problem else "The display did not stop when the script sent Stop."
            return Result(cid, FAIL, text, details, table=table)
        if rec is None or not rec["running"] or rec["all_on_range"] != steps[-1]:
            return Result(cid, FAIL, f"After all-on at range {steps[-1]} the mode record does not say that a display runs with all-on range {steps[-1]}.", details, table=table)
        if values[0] - dark <= 0:
            return Result(cid, FAIL, f"All-on at range {steps[0]} draws no more current than the dark arena.", details, table=table)
        flat = [steps[i + 1] for i, d in enumerate(added) if d <= 0]
        if flat:
            return Result(cid, FAIL, f"Range {_panels(flat)} draws no more current than the range one step dimmer. Each step to a smaller range number must be brighter.", details, table=table)
        ratios = [(steps[i + 2], added[i + 1] / added[i]) for i in range(len(added) - 1) if added[i] >= STEP_JUDGED_MA]
        wrong = [(rng, x) for rng, x in ratios if not STEP_RATIO[0] <= x <= STEP_RATIO[1]]
        if wrong:
            text = ", ".join(f"the step to range {rng} adds {x:.1f} times the step before it" for rng, x in wrong)
            return Result(cid, FAIL, f"A step of one range should add about twice the current of the step before it: {text}.", details, table=table)
        if after is not None and abs(after - dark) > max(RETURN_MA, 0.1 * (values[-1] - dark)):
            return Result(cid, FAIL, f"After Stop the supply current is {after:.0f} mA, and it was {dark:.0f} mA before. The arena did not go dark.", details, table=table)
        notes = ["The light sensor part of this check is not built yet: the brightness is judged by the supply current alone."]
        if after is None:
            return Result(
                cid,
                CHECK,
                f"Each range from {steps[0]} to {steps[-1]} draws more current than the one before. The supply current could not be read after Stop, so the current does not show that the arena went dark.",
                details,
                notes,
                table,
            )
        if not ratios:
            return Result(cid, CHECK, f"Each range from {steps[0]} to {steps[-1]} draws more current than the one before. The steps are too small on this arena to judge that each doubles.", details, notes, table)
        said = ", ".join(f"{x:.1f}" for _, x in ratios)
        return Result(
            cid,
            PASS,
            f"Each range from {steps[0]} to {steps[-1]} is brighter than the one before, and each step adds about twice the current of the step before it ({said} times). "
            "The supply held, and the controller did not restart.",
            details,
            notes,
            table,
        )

    return _shown(ctx, cid, body)


def check_play_pattern(ctx: Context) -> Result:
    cid = "play-pattern"
    no = _no_display(ctx, cid)
    if no:
        return no
    check_sd_test_patterns(ctx)  # reads the card when this run has not yet (the display is stopped now)
    index = ((ctx.state.get("test_patterns") or {}).get("on_card") or {}).get(FILE_RAMP)
    if not index:
        return Result(cid, NOT_RUN, f"The test pattern {FILE_RAMP} is not on the card, byte for byte (see Test patterns on the card). This version plays that file only.")
    try:
        found = _pattern_set(ctx)
    except (OSError, ValueError, KeyError) as e:
        return Result(cid, FAIL, f"The script's own test patterns cannot be used ({e}). This is a fault of the script's files, not of the arena.")
    n_frames = next(f["frames"] for f in found[1]["files"] if f["name"] == FILE_RAMP)
    rows, driven = found[1].get("rows"), (_shape(ctx) or {}).get("driven")
    if not rows or not driven:
        return Result(cid, NOT_RUN, "The rows this controller drives are not known (see Arena shape), so it is not known whether it can play the test pattern.")
    if rows < driven or (rows > driven and not ctx.has(wire.FEATURE["larger_pattern"])):
        return Result(cid, NOT_RUN, f"The test pattern is made for {rows} rows, and this controller drives {driven}. This firmware plays a pattern only when its rows are the rows the controller drives" + (", or more." if ctx.has(wire.FEATURE["larger_pattern"]) else "."))

    def body() -> Result:
        r = _show(ctx, wire.encode_trial_params(wire.MODE_OPEN_LOOP, index, PLAY_RATE, 0, 0, PLAY_S), f"play pattern {index} at {PLAY_RATE} frames per second for {PLAY_S:.0f} s")
        t0 = time.monotonic()
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused to play {FILE_RAMP} ({_refused(r)}).")
        if ctx.person:
            ctx.say(f"Look at the arena now: a ramp of gray levels moves for {PLAY_S:.0f} s.")
        reads: list[tuple[float, int]] = []
        counts: set[int] = set()
        while time.monotonic() - t0 < PLAY_WATCH_S:
            reply = ctx.ask(wire.encode_get_frame_position(), "frame position", keep=7)
            pos = wire.decode_frame_position(reply)
            if pos is None:
                if reply["ok"]:
                    ctx.fault("frame position: the reply does not decode")  # as Context.read does
                return Result(cid, FAIL, f"The frame position could not be read while the pattern played ({_refused(reply) if not reply['ok'] else 'the reply does not decode'}).")
            reads.append((time.monotonic() - t0, pos["index"]))
            counts.add(pos["frame_count"])
            time.sleep(0.04)
        running_mid = _running_now(ctx, "while the pattern plays")
        time.sleep(max(0.0, PLAY_S + 0.6 - (time.monotonic() - t0)))
        running_end = _running_now(ctx, "after the end of the trial")
        if not running_end:
            ctx.state["own_display"] = False
        seen = _look(ctx, "Did the ramp move from panel 1 toward panel 2 (toward higher panel numbers), with its bright edge in front?")
        jumps = [(b - a) % n_frames for (_, a), (_, b) in zip(reads, reads[1:])]
        elapsed = reads[-1][0] - reads[0][0] if len(reads) > 1 else 0.0
        rate = sum(jumps) / elapsed if elapsed > 0 else 0.0
        details = [
            ("Pattern", f"{FILE_RAMP} (number {index} on the card, {n_frames} frames)"),
            ("Asked for", f"{PLAY_RATE} frames per second for {PLAY_S:.0f} s"),
            ("Frame position", f"{sum(jumps)} steps in {elapsed:.2f} s: {rate:.1f} frames per second ({len(reads)} reads)"),
        ]
        if counts != {n_frames}:
            return Result(cid, FAIL, f"The controller says the pattern has {_panels(sorted(counts))} frames. The file has {n_frames}.", details)
        if not running_mid:
            return Result(cid, FAIL, f"The trial of {PLAY_S:.0f} s ended before {PLAY_WATCH_S:.0f} s had passed.", details)
        # What is certain comes before what could not be judged.
        if running_end:
            return Result(cid, FAIL, f"The trial of {PLAY_S:.0f} s did not end by itself: a display still runs {PLAY_S + 0.6:.1f} s after its start.", details)
        if seen is False:
            return Result(cid, FAIL, "You saw the ramp move the other way, or not at all. The columns of the arena are in another order than the pattern expects: see Panel order.", details)
        beyond = sorted({i for _, i in reads if i >= n_frames})
        if beyond:
            return Result(cid, FAIL, f"The controller gave frame position {_panels(beyond)}. The pattern has {n_frames} frames, numbered from 0.", details)
        # A step of half the pattern or more is a step backward when the two reads were too
        # close together for the pattern to get that many frames on, even at twice the rate.
        gaps = [t1 - t0 for (t0, _), (t1, _) in zip(reads, reads[1:])]
        far = [(j, gap) for j, gap in zip(jumps, gaps) if j >= n_frames // 2]
        back = [j for j, gap in far if gap * 2 * PLAY_RATE < j]
        if back:
            return Result(
                cid,
                FAIL,
                f"The frame position went backward {len(back)} times in {len(jumps)} steps (a pattern of {n_frames} frames, read about every {1000 * elapsed / max(1, len(jumps)):.0f} ms). The trial asked for {PLAY_RATE} frames per second forward.",
                details,
            )
        if far:
            return Result(cid, CHECK, "The frame position was read too slowly to follow the pattern, so its rate was not judged.", details)
        if abs(rate - PLAY_RATE) > PLAY_RATE_TOLERANCE * PLAY_RATE:
            return Result(cid, FAIL, f"The pattern moved at {rate:.1f} frames per second. The trial asked for {PLAY_RATE}.", details)

        # A trial that is stopped early must not end the display that comes after it.
        r = _show(ctx, wire.encode_trial_params(wire.MODE_OPEN_LOOP, index, PLAY_RATE, 0, 0, STOPPED_TRIAL_S), f"play the pattern for {STOPPED_TRIAL_S:g} s (stopped after {STOPPED_TRIAL_S / 4:g} s)")
        t1 = time.monotonic()
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused the second trial ({_refused(r)}).", details)
        time.sleep(STOPPED_TRIAL_S / 4)
        r = ctx.ask(wire.encode_stop(), "Stop (during the trial)")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused Stop during a trial ({_refused(r)}).", details)
        r = _show(ctx, wire.encode_all_on(TEST_FRAME_RANGE), f"all-on at range {TEST_FRAME_RANGE}")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused all-on after a stopped trial ({_refused(r)}).", details)
        time.sleep(max(0.0, 1.5 * STOPPED_TRIAL_S - (time.monotonic() - t1)))
        survives = _running_now(ctx, "all-on, after the end time of the stopped trial")
        details.append(("All-on after a stopped trial", f"still on {STOPPED_TRIAL_S / 2:g} s after the trial's end time" if survives else "went dark"))
        if not survives:
            return Result(cid, FAIL, "All-on went dark at the end time of a trial that had been stopped before. A stopped trial must not end a later display.", details)
        notes = ["This version plays the pattern in Standard mode only."]
        if seen is None:
            notes.append("Nobody was asked to look, so the direction on the arena is not confirmed. The frame position is the controller's own count.")
        return Result(
            cid,
            PASS,
            f"The pattern played at {rate:.1f} frames per second ({PLAY_RATE} asked), and the trial ended by itself after {PLAY_S:.0f} s. All-on after a stopped trial stayed on.",
            details,
            notes,
        )

    return _shown(ctx, cid, body)


def _reply_test_frame(ctx: Context) -> str | None:
    """For Panel reply errors: clear the counters and show all-on at the dimmest range for
    TEST_FRAME_S. Returns None when the frame was shown, '' when it was not (the counters are
    then judged as they are), or what went wrong."""
    rec = ctx.read(wire.decode_panel_reply_summary, wire.encode_get_panel_reply_stats(), "panel reply counters, before the test frame")
    if rec is None or not rec["check_on"]:
        return ""  # the caller reads again and says why
    start = _guard_start(ctx)
    if _supply_not_ready(ctx, start):
        return ""
    problem = None
    try:
        r = ctx.ask(wire.encode_set_panel_reply_check(True, True), "clear the panel reply counters")
        cleared = wire.decode_panel_reply_summary(r)  # the reply to the clear is the summary after it
        if not r["ok"]:
            problem = f"The controller refused to clear the reply counters ({_refused(r)})."
        elif cleared is None:
            ctx.fault("clear of the panel reply counters: the reply does not decode")  # as Context.read does
            problem = "The controller took the clear of the reply counters, and its reply does not decode."
        elif cleared["checked"]:
            # counters that were not cleared would be judged as the replies of the test frame
            problem = f"The controller took the clear of the reply counters, and its counters still read {cleared['checked']} checked replies."
        else:
            r = _show(ctx, wire.encode_all_on(TEST_FRAME_RANGE), f"test frame: all-on at range {TEST_FRAME_RANGE}")
            if r["ok"]:
                time.sleep(TEST_FRAME_S)
            else:
                problem = f"The controller refused the test frame, all-on at range {TEST_FRAME_RANGE} ({_refused(r)})."
    finally:
        _end_display(ctx)
    stop_problem = ctx.state.pop("stop_problem", None)
    if ctx.state.get("display_left_on") or ctx.state.get("own_display"):
        return DISPLAY_LEFT_ON
    guard = _guard_end(ctx, start)
    if guard:
        return guard
    if problem:
        return problem
    if stop_problem:
        return f"The controller answered Stop with an error ({stop_problem}). The display is dark."
    return None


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
    first = ctx.read(wire.decode_metronome, wire.encode_get_metronome(), "metronome counters")
    t_first = time.monotonic()
    slow = t_first - t_ask  # how long the reply took: the reading was taken somewhere in that time
    if first is None:
        ctx.fault("the metronome record does not decode")
        return Result("metronome-rest", FAIL, "The metronome record does not decode.")
    if first["sending"]:
        ctx.fault("a display is running on this arena (the metronome sends frames)")
        return Result("metronome-rest", NOT_RUN, stopped_text)
    time.sleep(RATE_INTERVAL_S)
    t_ask = time.monotonic()
    rec = ctx.read(wire.decode_metronome, wire.encode_get_metronome(), "metronome counters, second reading")
    seconds = time.monotonic() - t_first
    slow += time.monotonic() - t_ask
    unsure = slow / seconds  # share of the interval that the two replies may have shifted
    if rec is None:
        ctx.fault("the metronome record does not decode")
        return Result("metronome-rest", FAIL, "The metronome record does not decode.")
    if rec["sending"]:
        ctx.fault("a display is running on this arena (the metronome sends frames)")
        return Result("metronome-rest", NOT_RUN, stopped_text)
    ctx.state["metronome"] = rec
    if not rec["metronome_hz"] or rec["metronome_hz"] != first["metronome_hz"]:
        ctx.fault(f"the metronome rate changed during the measurement ({first['metronome_hz']}, then {rec['metronome_hz']}): a setting was changed, or the record is not sound")
        return Result("metronome-rest", FAIL, f"The metronome reports a rate of {first['metronome_hz']}, then {rec['metronome_hz']} ticks per second. It must be one steady rate above 0.")
    mode = ctx.state.get("mode")
    if mode and mode["metronome_hz"] != rec["metronome_hz"]:
        ctx.fault(f"the metronome rate ({rec['metronome_hz']}) is not the one the mode record gave earlier in this run ({mode['metronome_hz']}): a setting was changed")
        return Result(
            "metronome-rest",
            FAIL,
            f"The metronome reports {rec['metronome_hz']} ticks per second, and the mode record {mode['metronome_hz']}. The two must agree.",
        )
    d = {k: _delta32(rec[k], first[k]) for k in ("ticks", "samples", "samples_held", "conversions_missed", "skipped_slots", "skipped_frames", "late_slots")}
    lost_now = rec["lost_ticks"] - first["lost_ticks"]  # one byte that stops at 255
    lost_full = first["lost_ticks"] == 255  # full before the measurement: a loss during it cannot be seen
    if lost_full:
        ctx.state["lost_ticks_unknown"] = True  # such a run does not become the rig's record
    # Another program can clear the fault counters (not the tick and sample counts) between the
    # two readings. Then a counter is lower than before, and its growth cannot be taken. What it
    # holds now was counted after the clear, inside the measurement, so that much is still judged.
    # A clear sets all of them to 0 at once, the conversion count (one per tick) among them. A
    # single 32-bit counter that is lower without that has wrapped: its growth is taken as before.
    # The firmware takes the tick count and the conversion count in one snapshot, and a tick
    # holds one conversion at most. Growth of the conversion count (taken with the wrap) beyond
    # the growth of the tick count is not growth: the count was set back. The computer's timing
    # plays no part in this.
    grow_max = d["ticks"] + 2
    cleared = _delta32(rec["conversions"], first["conversions"]) > grow_max or rec["lost_ticks"] < first["lost_ticks"] or rec["tick_isr_max_us"] < first["tick_isr_max_us"]
    if cleared:
        # Another program is using this controller. On a real port the run sends no more, and
        # the run does not become the rig's record.
        ctx.fault("the metronome's fault counters were cleared during the measurement: another program is using this controller")
        for k in ("samples_held", "conversions_missed", "skipped_slots", "skipped_frames", "late_slots"):
            d[k] = rec[k]
        lost_now, lost_full = rec["lost_ticks"], False
        ctx.state.pop("lost_ticks_unknown", None)
    tick_rate = d["ticks"] / seconds
    sample_rate = d["samples"] / seconds
    held_share = d["samples_held"] / d["samples"] if d["samples"] else 0.0
    details = [
        ("Metronome", f"{rec['metronome_hz']} ticks per second"),
        ("Frames are being sent", "no"),
        ("Measured over", f"{seconds:.2f} s"),
        ("Ticks per second", f"{tick_rate:.0f}"),
        ("1 ms samples per second", f"{sample_rate:.0f}"),
        ("Lost ticks in that time", "not known (the counter is at its limit, 255)" if lost_full else str(lost_now) + (" after the counters were cleared" if cleared else "")),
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
        "This run did not clear the counters. The counts called since start-up run from the start, or from the last clear by another program. They include the panel scan at start-up and the identity query.",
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
        bad.append(f"{lost_now} lost ticks" + (" or more (the counter reached its limit, 255)" if rec["lost_ticks"] == 255 else ""))
    if d["conversions_missed"]:
        bad.append(f"{d['conversions_missed']} missed conversions")
    if held_share >= HELD_MAX_SHARE:
        bad.append(f"{held_share * 100:.1f} % of the samples held")
    if d["skipped_slots"] or d["skipped_frames"]:
        bad.append(f"{d['skipped_slots']} skipped slots and {d['skipped_frames']} skipped frames")
    if d["late_slots"]:
        bad.append(f"{d['late_slots']} late slots")
    d_frames = rec["frames"] if cleared else _delta32(rec["frames"], first["frames"])
    if d_frames:
        ctx.fault(f"{d_frames} frames were sent during the metronome measurement: the arena is in use")
        bad.append(f"{d_frames} frames were sent although the controller says no frames are being sent")
    limit = TICK_ISR_MAX_US if rec["metronome_hz"] == METRONOME_HZ else None
    not_judged = ""  # said once with every verdict below: a second run cannot make this one a PASS
    if limit is None:
        not_judged = (
            f"The longest tick interrupt ({rec['tick_isr_max_us']} us) is not judged: the limit ({TICK_ISR_MAX_US} us) is for {METRONOME_HZ} ticks per second, "
            f"and this controller runs at {rec['metronome_hz']}."
        )
    isr_new = limit is not None and rec["tick_isr_max_us"] >= limit and (cleared or rec["tick_isr_max_us"] > first["tick_isr_max_us"])
    if isr_new:
        bad.append(f"a tick interrupt of {rec['tick_isr_max_us']} us (limit {limit} us)")
    if bad:
        return Result("metronome-rest", FAIL, "The metronome did not keep its schedule while it was measured: " + ", ".join(bad) + ".", details, notes + ([not_judged] if not_judged else []))
    if cleared and not untimed:
        return Result(
            "metronome-rest",
            CHECK,
            "The fault counters were cleared while they were measured, so the measurement is not whole: a fault before the clear cannot be seen. "
            f"None was counted after it ({tick_rate:.0f} ticks and {sample_rate:.0f} samples per second). Another program is using this controller: close it, then run again."
            + (" " + not_judged if not_judged else ""),
            details,
            notes,
        )
    earlier = []
    if lost_full:
        earlier.append("255 or more lost ticks")
    elif rec["lost_ticks"]:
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
    if lost_full:
        clean = (
            f"{tick_rate:.0f} ticks and {sample_rate:.0f} samples per second and no missed conversion while it was measured. "
            "Lost ticks in that time are not known: the counter was at its limit (255) before the measurement. Restart the controller, then run again."
        )
    else:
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
    rec = ctx.read(wire.decode_power_input, wire.encode_get_power_input(), "power input")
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
        return Result("power-input", FAIL, f"Power good went low {rec['power_good_drops']} times since start-up. The supply may have shut off under load.", details)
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
            health = ctx.read(_decode_health_whole, wire.encode_get_health(), "controller health")
            if health is None:  # listed by the firmware, so "not there" is not the reason
                ctx.fault("the health record is cut short or does not decode")
                raise LinkError("the health record is cut short or does not decode")
            ctx.state["health"] = health
    return ctx.state["health"]


def _health_now(ctx: Context) -> dict | None:
    """A fresh health record (not the one kept for the load check), or None when the firmware
    does not have it."""
    info = ctx.state.get("info") or {}
    if not info.get("capability", 0) & wire.CAP_HEALTH:
        return None
    health = ctx.read(_decode_health_whole, wire.encode_get_health(), "controller health")
    if health is None:
        ctx.fault("the health record does not decode")
    return health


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
# ── SD card: the test patterns ──────────────────────────────────────────────────────────

PATTERN_SETS = HERE / "patterns"
PATTERN_SET_OF_BOARD = {2: "10-10"}  # board id (0x1E) -> folder of rig/bringup/patterns
CARD_FILES_MAX = 2000  # more files than this on a card: the list is not read
CARD_READ_LIMIT_S = 120.0  # the whole card check; the bench card (374 kB in 9 files) takes under 1 s


def _pattern_set(ctx: Context) -> tuple[str, dict, dict] | None:
    """(folder name, manifest, {name: bytes}) of the test patterns for this board, or None
    when no set is made for it. Raises ValueError when the script's own files are missing or
    damaged."""
    board_id = (ctx.state.get("mode") or {}).get("board_id")
    if board_id is None:
        board_id = wire.SUPPORTED_BOARDS.get(ctx.answers.get("board") or "")
    name = PATTERN_SET_OF_BOARD.get(board_id)
    if not name:
        return None
    folder = PATTERN_SETS / name
    if not (folder / "set.json").is_file():
        raise ValueError(f"rig/bringup/patterns/{name}/set.json is missing")
    man = json.loads((folder / "set.json").read_text(encoding="utf-8"))
    if not man.get("files"):
        raise ValueError(f"rig/bringup/patterns/{name}/set.json names no file")
    files = {}
    for f in man["files"]:
        data = (folder / "card" / f["name"]).read_bytes()
        if len(data) != f["size"] or hashlib.sha1(data).hexdigest() != f["sha1"]:
            raise ValueError(f"{f['name']} in rig/bringup/patterns/{name}/card is not the file its set.json names")
        files[f["name"]] = data
    return name, man, files


class _CardStop(Exception):
    """The card check ends here, with this result."""

    def __init__(self, status: str, text: str) -> None:
        super().__init__(text)
        self.status = status
        self.text = text


CARD_CHANGED = "The files on the card changed while they were read. Another program is using the controller. Close it, then run again."


def _card_time(card: dict, label: str) -> None:
    if time.monotonic() > card["deadline"]:
        raise _CardStop(FAIL, f"Reading the card took longer than {CARD_READ_LIMIT_S:.0f} s. The check stopped at {label}. Check the USB cable and the card, then run again.")


def _card_block(ctx: Context, card: dict, index: int, offset: int, want: int, label: str, size: int | None = None) -> dict:
    """One block request for file `index`: `want` bytes from `offset`. With 0 bytes the reply
    is the header alone: the size of the file and the generation of the card's file list.
    `size`: the size the file had when the card was listed, when the caller knows it.

    `card` holds what all requests of the check share: the one generation every reply must
    carry (the firmware changes it when a file is added, deleted, renamed or rewritten) and
    the time limit. Port of the rules of readSdArchive in js/arena-session.js.

    A reply that cannot be used ends the check (_CardStop). When it shows that the arena is
    not idle or that the link cannot be trusted, the run is stopped too (ctx.fault): the
    controller refuses a block while a display runs or a file transfer is going on.
    """
    _card_time(card, label)
    got: dict = {}

    def judge(r: dict) -> str:
        blk = got["blk"] = wire.decode_pattern_block(r)
        if blk is None:
            return "refused" if not r["ok"] else "the reply does not decode"
        if (blk["index"], blk["offset"], len(blk["data"])) != (index, offset, want):
            return f"the reply is for file {blk['index']} at byte {blk['offset']} ({len(blk['data'])} bytes), not file {index} at byte {offset} ({want} bytes)"
        if card["generation"] is not None and blk["generation"] != card["generation"]:
            return f"the generation of the card's file list changed ({card['generation']}, then {blk['generation']})"
        if size is not None and blk["file_size"] != size:
            return f"the file has {blk['file_size']} bytes now and had {size} when the card was listed, with no change of the generation"
        return ""

    r = ctx.ask(wire.encode_get_pattern_block(index, offset, want), "pattern block", keep=3 + wire.PATTERN_BLOCK_HEADER, judge=judge)
    blk = got["blk"]
    if blk is None and not r["ok"]:
        if r["status"] == STATUS_DISPLAY_ACTIVE:
            ctx.fault("a display is running on this arena (the controller refused to read a file)")
            raise _CardStop(NOT_RUN, "A display is running, and the card is read with the display stopped. Stop the display, then run again.")
        if r["status"] == STATUS_SD_NOT_PRESENT:
            raise _CardStop(FAIL, NO_CARD)
        if r["status"] == STATUS_SD_FILE:
            raise _CardStop(FAIL, f"The controller could not read {label} from the card ({_refused(r)}). The card or the file is damaged. This file was not compared.")
        # A file transfer that is going on, or a file that was listed and is no longer there:
        # the card is not in the state the check started from. The run ends here.
        ctx.fault(f"the controller refused to read a file it had listed ({_refused(r)})")
        raise _CardStop(FAIL, f"The controller refused to read {label} ({_refused(r)}). A file transfer is going on, or the card changed: something else may be using the controller. Close other programs, then run again.")
    wrong = judge(r)
    if blk is None or (blk["index"], blk["offset"], len(blk["data"])) != (index, offset, want):
        ctx.fault(f"pattern block: {wrong}")
        raise _CardStop(FAIL, f"{label} could not be read back: a block did not fit its request ({wrong}). Run again.")
    if card["generation"] is None:
        card["generation"] = blk["generation"]
    elif blk["generation"] != card["generation"]:
        ctx.fault("the files on the card changed while they were read: another program is using this controller")
        raise _CardStop(FAIL, CARD_CHANGED)
    if size is not None and blk["file_size"] != size:
        ctx.fault(f"pattern block: {label}: {wrong}")
        raise _CardStop(FAIL, CARD_CHANGED)
    return blk


def _card_count(ctx: Context, card: dict) -> int:
    _card_time(card, "the pattern count")
    count = ctx.read(wire.decode_file_count, wire.encode_get_file_count(), "pattern count")
    if count is None:
        raise _CardStop(FAIL, "The controller did not give the number of patterns on its SD card. Check that a card is in the controller.")
    return count


def _card_list(ctx: Context, card: dict) -> tuple[dict[str, int], dict[int, int]]:
    """({name: number on the card}, {number: bytes}) of every pattern file. A reply that
    carries the generation must carry the same one as every other, and what carries none is
    read between two that do: each name after the header of its own file, and the count once
    more at the end, followed by the header of the first file again. So a file that is added,
    deleted, renamed or rewritten from the first request to the last one of the list ends the
    check. (An empty card has no file to ask a generation of: its count is read twice.)"""
    count = _card_count(ctx, card)
    card["count"] = count
    if count > CARD_FILES_MAX:
        raise _CardStop(NOT_RUN, f"The card holds {count} pattern files. The script reads the list of a card with up to {CARD_FILES_MAX}.")
    on_card: dict[str, int] = {}
    sizes: dict[int, int] = {}
    for i in range(1, count + 1):
        label = f"pattern {i} of {count}"
        blk = _card_block(ctx, card, i, 0, 0, label)
        _card_time(card, label)
        r = ctx.ask(wire.encode_get_pattern_filename(i), "pattern name")
        name = wire.decode_pattern_filename(r)
        if name is not None and len(r["payload"]) != 1 + r["payload"][0]:
            name = None  # the reply is a length and that many characters, and nothing else
        if name is None or not name or name in (".", "..") or "/" in name or "\\" in name or any(ord(c) < 0x20 or ord(c) > 0x7E for c in name):
            # The file was listed a moment ago (its header was read), so a refusal or a name
            # that cannot be one means the card changed or the reply is not sound.
            ctx.fault(f"pattern name: no usable name for {label} ({_refused(r) if not r['ok'] else 'the reply holds no file name'})")
            raise _CardStop(FAIL, f"The controller gave no usable name for {label}{' (' + _refused(r) + ')' if not r['ok'] else ''}. The card changed, or the reply is not sound. Run again.")
        if name in on_card:
            ctx.fault(f"pattern name: {label} has the name of pattern {on_card[name]} ({name}): the list of the card is not sound")
            raise _CardStop(FAIL, f"Two files on the card have the name {name} (patterns {on_card[name]} and {i}). A card holds a name once: the list cannot be used.")
        on_card[name] = i
        sizes[i] = blk["file_size"]
    if _card_count(ctx, card) != count:
        ctx.fault("the number of files on the card changed while they were listed: another program is using this controller")
        raise _CardStop(FAIL, CARD_CHANGED)
    if count:
        _card_block(ctx, card, 1, 0, 0, f"pattern 1 of {count}", size=sizes[1])  # closes the list: one more reply with the generation
    return on_card, sizes


def _read_card_file(ctx: Context, card: dict, index: int, size: int, label: str) -> bytes:
    """The `size` bytes of file `index`, block by block."""
    out = bytearray()
    while len(out) < size:
        want = min(wire.PATTERN_BLOCK_MAX, size - len(out))
        blk = _card_block(ctx, card, index, len(out), want, label, size=size)
        out += blk["data"]
    return bytes(out)


NO_CARD = "The controller has no SD card that it can read. Put a card in the controller (or seat it again), restart the controller, then run again."


def check_sd_test_patterns(ctx: Context) -> Result:
    """The card is read once in a run. Play a pattern from the card comes earlier in the order
    and needs the result, so it asks for it here first; this check then reports the same read."""
    if "test_patterns_result" not in ctx.state:
        ctx.state["test_patterns_result"] = _sd_test_patterns(ctx)
    return ctx.state["test_patterns_result"]


def _sd_test_patterns(ctx: Context) -> Result:
    cid = "sd-demo-patterns"
    try:
        found = _pattern_set(ctx)
    except (OSError, ValueError, KeyError) as e:
        return Result(cid, FAIL, f"The script's own test patterns cannot be used ({e}). This is a fault of the script's files, not of the arena.")
    if found is None:
        return Result(cid, NOT_RUN, "There are no test patterns for this board yet.")
    set_name, man, files = found
    details = [("Test pattern set", f"rig/bringup/patterns/{set_name} ({len(files)} files, range {man.get('range')})")]
    health = _health(ctx)
    if health is not None and not health["sd_mounted"]:
        return Result(cid, FAIL, NO_CARD, details)
    head = ["File", "Number on the card", "Bytes", "Result"]
    rows: list[list[str]] = []
    card = {"generation": None, "deadline": time.monotonic() + CARD_READ_LIMIT_S, "count": None}
    t0 = time.monotonic()
    missing, different, equal, read = [], [], {}, 0
    ctx.state["test_patterns"] = {"set": set_name, "range": man.get("range"), "on_card": {}, "complete": False}
    try:
        on_card, sizes = _card_list(ctx, card)
        details.append(("Pattern files on the card", str(card["count"])))
        for f in man["files"]:
            name = f["name"]
            index = on_card.get(name)
            if index is None:
                missing.append(name)
                rows.append([name, "", str(f["size"]), "not on the card"])
                continue
            if sizes[index] != f["size"]:
                different.append(name)
                rows.append([name, str(index), str(sizes[index]), f"another file of this name ({sizes[index]} bytes, the test pattern has {f['size']})"])
                continue
            data = _read_card_file(ctx, card, index, f["size"], name)
            read += len(data)
            if data == files[name]:
                equal[name] = index
                rows.append([name, str(index), str(len(data)), "equal, byte for byte"])
            else:
                first = next(i for i, (x, y) in enumerate(zip(data, files[name])) if x != y)
                different.append(name)
                rows.append([name, str(index), str(len(data)), f"other content from byte {first}"])
        _card_time(card, "the end of the read")
    except _CardStop as stop:
        if card["count"] is not None and not any(k == "Pattern files on the card" for k, _ in details):
            details.append(("Pattern files on the card", str(card["count"])))
        return Result(cid, stop.status, stop.text, details, table={"head": head, "rows": rows} if rows else None)
    details.append(("Read back", f"{read} bytes in {time.monotonic() - t0:.1f} s"))
    others = sorted(n for n in on_card if n not in files)
    if others:
        details.append(("Other files on the card", f"{len(others)}: " + ", ".join(others[:12]) + (" ..." if len(others) > 12 else "")))
    table = {"head": head, "rows": rows}
    ctx.state["test_patterns"] = {"set": set_name, "range": man.get("range"), "on_card": equal, "complete": not missing and not different}
    notes = []
    fw = ctx.state.get("fw")
    if fw and fw.get("rows") and man.get("rows") and fw["rows"] != man["rows"] and not ctx.has(wire.FEATURE["larger_pattern"]):
        notes.append(f"The test patterns are made for {man['rows']} rows, and this controller drives {fw['rows']}. This firmware plays a pattern only when its rows are the rows the controller drives.")
    if not missing and not different:
        return Result(cid, PASS, f"All {len(files)} test patterns are on the card, byte for byte.", details, notes, table)
    parts = []
    if missing:
        parts.append(f"{len(missing)} of the {len(files)} test patterns {'are' if len(missing) > 1 else 'is'} not on the card: {', '.join(missing)}. Load {'them' if len(missing) > 1 else 'it'} with Arena Studio, from rig/bringup/patterns/{set_name}/card.")
    if different:
        parts.append(
            f"{len(different)} file{'s have' if len(different) > 1 else ' has'} the name of a test pattern and other content: {', '.join(different)}. "
            f"Arena Studio does not replace a file: it stores a second copy under another name. Delete {'these files' if len(different) > 1 else 'this file'} from the card in Arena Studio first, "
            f"then load the test pattern{'s' if len(different) > 1 else ''} from rig/bringup/patterns/{set_name}/card."
        )
    parts.append("This version loads and deletes nothing. The checks that show a pattern need the test patterns: run again when they are on the card.")
    return Result(cid, CHECK, " ".join(parts), details, notes, table)


# ── Qwiic jack ───────────────────────────────────────────────────────────────────────────


def check_qwiic(ctx: Context) -> Result:
    r = ctx.ask(wire.encode_get_i2c_scan(), "Qwiic bus scan")
    addrs = wire.decode_i2c_scan(r)
    # The firmware scans 0x08 to 0x77, each address once: anything else is not a scan.
    if addrs is None or any(not 0x08 <= a <= 0x77 for a in addrs) or len(set(addrs)) != len(addrs):
        if r["ok"]:
            ctx.fault("Qwiic bus scan: the reply does not decode")
            return Result("qwiic", FAIL, "The bus scan does not decode.")
        why = {4: "The bus is busy or does not work (a short between the lines, or a part that holds a line low)."}.get(r["status"], "")
        return Result("qwiic", FAIL, f"The controller could not scan the Qwiic jack (status {r['status']}{': ' + wire.refusal_text(r) if wire.refusal_text(r) else ''}). {why}".strip())
    ctx.state["qwiic"] = addrs
    table = {"head": ["Address", "Likely part"], "rows": [[f"0x{a:02X}", wire.QWIIC_PARTS.get(a, "not known to this script")] for a in addrs]}
    listed = "qwiic" in (ctx.answers.get("have") or [])
    details = [("Parts the tester listed", "sensors on the Qwiic jack" if listed else "none")]
    if not addrs:
        if listed:
            return Result("qwiic", FAIL, "No part answers on the Qwiic jack, and you listed sensors there. Check the cable and that the part is a 3.3 V Qwiic part.", details)
        # An empty scan does not prove the jack: that needs a part that answers.
        return Result("qwiic", PASS, "The bus scan ran, and no part answers on the Qwiic jack. You listed none. The jack itself is tested only with a part on it.", details)
    names = ", ".join(f"0x{a:02X} ({wire.QWIIC_PARTS[a]})" if a in wire.QWIIC_PARTS else f"0x{a:02X}" for a in addrs)
    notes = ["This version scans the bus. It does not read the sensors yet.", "An address names a likely part, not a proof of it. One part can answer at two addresses."]
    if not listed:
        notes.append("You listed no Qwiic part. Give --have qwiic when parts are fitted, so that an empty bus fails.")
    return Result("qwiic", PASS, f"{len(addrs)} address{'es answer' if len(addrs) > 1 else ' answers'} on the Qwiic jack: {names}.", details, notes, table)


CHECKS = {
    "connect": check_connect,
    "firmware": check_firmware,
    "features": check_features,
    "board": check_board,
    "mode-after-boot": check_mode_after_boot,
    "active-rows": check_active_rows,
    "panels-present": check_panels_present,
    "panel-identity": check_panel_identity,
    "panels-same": check_panels_same,
    "panel-replies": check_panel_replies,
    "panel-temperature": check_panel_temperature,
    "metronome-rest": check_metronome_rest,
    "power-input": check_power_input,
    "controller-load": check_controller_load,
    "panel-map": check_panel_map,
    "all-on-off": check_all_on_off,
    "colors-gray": check_colors_gray,
    "range": check_range,
    "play-pattern": check_play_pattern,
    "sd-demo-patterns": check_sd_test_patterns,
    "qwiic": check_qwiic,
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
        real = not getattr(ctx.link, "simulated", False)
        busy = (ctx.state.get("mode") or {}).get("running") and real
        if cid != "connect" and not ctx.state.get("connected"):
            res = Result(cid, NOT_RUN, "There is no connection to the controller.")
        elif busy and cid != "board":
            # The arena is in use after all. Every command renews the time limit of an output
            # that another program left on, so the script sends no more. It does not send Stop:
            # the display may be somebody's experiment.
            res = Result(cid, NOT_RUN, "A display is running on this arena, so it is not idle. The script sent no more commands. Stop the display, then run again.")
        elif real and ctx.state.get("link_failed"):
            # Replies carry no request number. After a lost or wrong reply on a real port a late
            # one could be taken for the answer to a later request, so the run ends here.
            res = Result(
                cid,
                NOT_RUN,
                f"The link to the controller failed earlier in this run, or the arena was found in use ({ctx.state['link_failed']}). The script sent no more commands. "
                "Check the cable and that no other program uses the arena, then run again.",
            )
        else:
            missing = missing_features(ctx, check) if cid != "connect" else []
            if missing:
                res = Result(cid, NOT_RUN, "This firmware does not have: " + ", ".join(missing) + ".")
            else:
                try:
                    res = CHECKS[cid](ctx)
                except LinkError as e:
                    ctx.fault(f"{cid}: {e}")  # whatever raised it: on a real port the run ends here
                    res = Result(cid, FAIL, f"The controller did not answer as expected: {e}.")
                except Exception as e:  # a fault of this script: say so, keep going
                    res = Result(cid, FAIL, f"The script failed in this check ({type(e).__name__}: {e}). This is a fault of the script, not of the arena.")
                    res.notes.append(traceback.format_exc())
        if cid == "mode-after-boot":
            ctx.state["mode_ok"] = res.status == PASS  # the display checks show nothing without it
        if ctx.state.get("own_display") and not ctx.state.get("display_left_on"):
            # A check that showed light ends it itself. This is for the check that could not
            # (the link failed in the middle, or the script failed). A Stop that was already
            # given up is not tried again after every later check: each try can take the whole
            # reply time. The command that started the run tries once more at its end.
            ctx.last_stop()
        if ctx.state.get("display_left_on") and not ctx.state.get("display_left_on_said"):
            ctx.state["display_left_on_said"] = True  # the check in which it happened says so, whatever else it found
            if DISPLAY_LEFT_ON not in res.summary:
                res = Result(cid, FAIL, f"{DISPLAY_LEFT_ON} ({res.summary})", res.details, res.notes, res.table)
        results[cid] = res
        if on_result:
            on_result(check, res)
    return results
