"""checks.py: the bring-up's checks and the runner.

The catalog (what each check is, what proves it, what it needs) is data: checks.toml.
This module holds the code of the checks that are built, keyed by the catalog id, and the
runner that decides for each catalog row: run it, or mark it NOT RUN with the reason.

Without the tester's OK every check only READS. Three things need an OK each. The panel
identity check makes the controller scan for panels again and read three pages from every panel
that answers (see check_panel_identity). The display checks (section C) show light on the
arena: all-on at a dim range, streamed test frames and one pattern from the card; they end what
they start, and they clear the panel reply counters. Two of them change the operating mode or
the refresh rate for a moment and select Standard again. The kit checks (section E) drive
Analog Out and the Digital IO ports through the test kit; before and after each of them every
Digital IO port is an input and Analog Out is at 0 V, and that is read back. No check changes a
stored setting, a calibration or a file on the controller, the panels or the card.
Two reads reach beyond the controller's own records: the card check reads pattern files from
the SD card, and the Qwiic check asks every address of the Qwiic jack for an answer.

The arena's shape is found, not asked for: _shape() takes the rows in which a panel answered
from the controller's scan, and the panel checks judge against those rows. The tester may
still name the rows (--rows); then the scan must agree.

The commands are built by the lab's Python interface to the controller (arena_interface,
pinned in the root pixi.toml). Everything else is the standard library.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import time
import tomllib
import traceback
from dataclasses import dataclass, field
from pathlib import Path

import patfile
import records
from link import NEEDS_LIBRARY, LinkError, NotSent

try:
    from arena_interface import messages as m
except ImportError:
    # The lab's Python interface to the controller is not installed. The catalog and the
    # cabling can still be shown; a run needs it, and Context says so (as the link does).
    m = None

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
LAST_TIMEOUT_S = 3.0  # a request of the last resort (Stop, outputs off, Standard): several are sent in a row
FIRST_REQUEST_TIMEOUT_S = 25.0  # the page's own limit for silence while the controller starts
SCAN_WAIT_S = 120.0
IDENTITY_WAIT_S = 60.0

PRESENT = records.PANEL_PRESENT  # inventory statuses of a panel that answered the scan
ABSENT = 1  # inventory status of a position where the scan found no panel (0 = not scanned)
FINGERPRINTED = records.PANEL_FINGERPRINTED  # only these carry a firmware fingerprint
FW_MATCH, FW_DIFFERS = records.PANEL_STATUS_NAMES.index("fw_match"), records.PANEL_STATUS_NAMES.index("fw_differs")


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
            if bit not in records.FEATURE_TEXT:
                out.append(f"{cid}: feature bit {bit} has no name in records.FEATURE_TEXT")
        if c.get("run") not in RUNS or c.get("kit") not in PLAN_KITS:
            out.append(f"{cid}: [plan] needs a row [run, seconds, seconds, kit] with run in {RUNS} and kit in {PLAN_KITS}")
        elif c["run"] == "quick" and not 0 < c["quick_s"] <= c["extended_s"]:
            out.append(f"{cid}: a check of the standard run needs its seconds, and not fewer in the extended run")
        elif c["run"] == "extended" and (c["quick_s"] or not c["extended_s"]):
            out.append(f"{cid}: a check of the extended run only needs 0 s in the standard run and its seconds in the extended run")
        elif c["run"] == "special" and (c["quick_s"] or c["extended_s"]):
            out.append(f"{cid}: a check on request takes no time in the two runs")
        elif c["built"] and c["kit"] == "ad3":
            out.append(f"{cid}: a built check must not need an AD3 yet")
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


class Unsupported(Exception):
    """A request of the library was not sent: the controller did not report what the library
    says the command needs. The catalog gates a check on its feature bits; this is the net
    under it, at the one place every request passes."""


PORT_OPS = (0xAC, 0xAE)  # the role of Digital IO 1 or 2, the direction of Digital IO 3 and 4: see Context.ask ("ports_changed")


def _request(request: m.Request) -> tuple[bytes, int]:
    """(the command: its opcode and its arguments, the opcode the reply must echo), from a
    Request of the library. Nothing else is taken: a request carries what the firmware must
    report before it may be sent (see Context._lacking), and bytes do not. The frame around
    the command is the link's (link.py)."""
    if not isinstance(request, m.Request):
        raise TypeError(f"a request of the library is needed (arena_interface.messages), not {type(request).__name__}; see _bad_argument for a command that must be refused")
    return bytes(request.command), int(request.opcode)


def _bad_argument(like: m.Request, params: bytes) -> m.Request:
    """A command with an argument that the library refuses to build (a range of 7, a mode
    that does not exist), for a check that must see the controller refuse it. It is the
    command `like` with other argument bytes, and it keeps what `like` requires of the
    firmware. So `like` must be the same command with a good argument, and with a
    requirement (both commands that use this came with a feature). A template without one
    would let the command through on any firmware."""
    if not isinstance(like, m.Request) or like.requires is None:
        raise ValueError("the template must be a request of the library that requires something of the firmware")
    return m.Request(like.opcode, body=bytes(params), requires=like.requires)


LAST_DECODERS = ("decode_operating_mode", "decode_dio34", "decode_dio_role", "decode_ao_status")


def last_resorts() -> dict:
    """The commands of the last resorts, as (bytes, command) pairs. They are built once, at
    the start of a run, and not when they are needed: a way out must not depend on a builder.
    Raises LinkError when the library is missing or cannot build them, so that such a run
    ends before anything is shown or driven."""
    if m is None:
        raise LinkError(NEEDS_LIBRARY)
    try:
        built = {
            "stop": m.stop_display(),
            "mode": m.get_operating_mode(),
            "standard": m.set_operating_mode(records.MODES[0]["value"]),
            "dio34_in": m.set_dio34(records.DIO34_INPUTS),
            "dio1_in": m.set_dio_role(1, records.ROLE_IN),
            "dio2_in": m.set_dio_role(2, records.ROLE_IN),
            "ao_zero": m.set_ao_voltage(0),
            "dio34": m.get_dio34(),
            "dio12": m.get_dio_role(),
            "ao": m.get_ao_voltage(),
        }
        for name in LAST_DECODERS:  # the replies that confirm a last resort are read with these
            if not callable(getattr(m, name, None)):
                raise AttributeError(f"the library has no {name}")
        return {key: _request(request) for key, request in built.items()}
    except Exception as e:
        raise LinkError(
            f"The Python package arena_interface cannot build the commands that end a run, or read their replies ({type(e).__name__}: {e}). "
            "It is not the commit that the repository pins. Run `pixi install` in the repository, then start the script with `pixi run bringup`."
        ) from e


class Context:
    """What a check gets: the link, the tester's answers, and what earlier checks read."""

    def __init__(self, link, answers: dict, last: dict | None = None) -> None:
        """`last`: the commands of the last resorts, when the caller has built them already
        (last_resorts()); they are built here otherwise."""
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
        self.confirmed_last: set[str] = set()  # what a last resort confirmed ("display", "outputs", "mode"): see _unasked
        self._last = dict(last) if last is not None else last_resorts()  # raises LinkError: no library, or one that cannot build them
        self.held: list[str] = []  # the requests that were not sent because the controller did not report what they need (see _lacking)
        self._unasked_seen = 0  # the link's count of traffic that nobody waited for, when last looked at
        self._noisy = False  # the last wait for a quiet line ended without one

    def ask(self, frame: m.Request, what: str, timeout: float = REQUEST_TIMEOUT_S, keep: int = 0, judge=None, starts_display: bool = False, drives_output: bool = False, changes_mode: bool = False) -> dict:
        """Send one request. Returns the decoded reply. Raises LinkError when there is none.

        `frame`: a request of the library (`arena_interface.messages`, e.g. `m.all_on(3)`).
        The library says which command the reply echoes, and what the firmware must report
        before the command may be sent (see _lacking). The time limit is the check's own
        (`timeout`): the library's is made for a program that waits on, and is not used.

        The request goes into the trace before it is sent, so one that gets no reply is still
        there. After a lost or wrong reply the link is brought back to a frame boundary.

        `keep`: for a request that is one of very many (a block of a file), the trace keeps the
        first `keep` bytes of a good reply and the count of the rest, so the report stays
        readable. `judge(reply) -> text` says what is wrong with a reply ("" for a good one). A
        reply that is refused, or that the judge finds wrong, is kept whole with that text.

        The trace keeps a command and a reply as the link gives them: the opcode first,
        without the frame around them. Of a long streamed frame it keeps the first bytes.

        `starts_display`: the request starts or changes the script's own display. The display
        is marked as the script's own only when the request is really sent: a request that is
        refused here, before the port, must not end in a Stop that would stop a display the
        script never started.

        `changes_mode`: the request selects a mode or changes a low-level setting of one. The
        same rule, for "own_mode" and the Standard that every way out selects again.

        `drives_output`: the request makes a port an output or sets a level on one. The same
        rule: the outputs are marked as the script's own ("own_outputs") only when the request
        is really sent, and from then on every way out makes the ports inputs again.
        """
        request = frame
        frame, op = _request(request)
        lacking = self._lacking(request)
        if lacking:
            self.held.append(f"{what}: {lacking}")
            raise Unsupported(f"not sent ({what}): the controller does not report {lacking}, which the command needs")
        if self.halted:
            # After a lost, wrong or unreadable reply on a real port it is not known what the
            # controller did with that request, or who else talks to it, so nothing is sent.
            raise LinkError(f"not sent ({what}): the link failed earlier in this run ({self.state['link_failed']})")
        claims: list[str] = []  # what becomes the script's own with this request: see `wrote` below
        if starts_display:
            if self.state.get("link_failed") and not self.state.get("own_display"):
                # also on a simulated controller: after a fault the display may be somebody's
                raise LinkError(f"not sent ({what}): the run was stopped earlier ({self.state['link_failed']}), so nothing is shown")
            claims.append("own_display")  # from here on a lost reply still ends in Stop
        if drives_output:
            if self.state.get("link_failed") and not self.state.get("own_outputs"):
                raise LinkError(f"not sent ({what}): the run was stopped earlier ({self.state['link_failed']}), so nothing is driven")
            claims.append("own_outputs")  # from here on a lost reply still ends with the ports as inputs
        if changes_mode:
            claims.append("own_mode")  # until Standard is read back, the mode is not known
        tx = frame.hex(" ") if op != m.Opcode.STREAM_FRAME or len(frame) <= 16 else frame[:7].hex(" ") + f" ... and {len(frame) - 7} more bytes"
        entry = {"t": round(time.monotonic() - self.t0, 3), "what": what, "tx": tx, "rx": ""}
        self.trace.append(entry)
        self._log({"n": len(self.trace), "t": entry["t"], "what": what, "tx": entry["tx"]})
        had = {key: self.state.get(key) for key in claims}
        try:
            try:
                # The display, the outputs and the mode become the script's own here, at the
                # request, and not before the trace was written. `wrote` is set to False
                # first, so an interrupt between these lines and the link's own write is
                # seen below as "nothing written", and not as the write of the request before.
                if hasattr(self.link, "wrote"):
                    self.link.wrote = False
                for key in claims:
                    self.state[key] = True
                reply = self.link.request(frame, timeout=timeout)
                if op in PORT_OPS:
                    self.state["ports_changed"] = True
            except BaseException as e:
                if op in PORT_OPS and getattr(self.link, "wrote", None) is not False:
                    self.state["ports_changed"] = True  # written, and no answer: the controller may have done it
                if getattr(self.link, "wrote", None) is False:
                    # Nothing was written (the line was not clean, the link is closed, or the
                    # run was interrupted before the write). The display, the outputs and the
                    # mode are then not the script's because of THIS command: the last resort
                    # must not stop a display, switch off outputs or select a mode that
                    # somebody else set.
                    entry["sent"] = False
                    for key in claims:
                        if not had[key]:
                            self.state[key] = False
                if not isinstance(e, LinkError):
                    if entry.get("sent") is not False:
                        # Ctrl-C after the write: the reply is still on its way. The run is
                        # not whole, and the last resort first waits for a quiet line, so
                        # that reply is not on the line when Stop is confirmed.
                        entry["error"] = "interrupted before the reply was read"
                        self.state.setdefault("link_failed", f"{what}: interrupted before the reply was read")
                    raise
                entry["error"] = str(e)
                self.state.setdefault("link_failed", f"{what}: {e}")
                self._noisy = self.link.resync() is False
                self._unasked()
                raise
            entry["rx"] = reply.hex(" ")
            r = records.decode_response(reply)
            problem = ""
            if r is None:
                problem = f"{what}: the reply has no status byte"
            elif r["echo_cmd"] != op:
                problem = f"{what}: the reply is for command 0x{r['echo_cmd']:02X}, not 0x{op:02X}"
            if problem:
                entry["error"] = problem
                self.state.setdefault("link_failed", problem)
                self._noisy = self.link.resync() is False
                self._unasked()
                raise LinkError(problem)
            self._watch(op, r, what)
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
            if entry.get("sent") is False:
                done["sent"] = False
            else:
                # The request number the frame carried. A reply "for another request" names
                # two numbers; with this one in every row the trace shows whose they were.
                number = getattr(self.link, "number", None)
                if isinstance(number, int) and number:
                    entry["rn"] = done["rn"] = number
            self._log(done)

    def _lacking(self, request) -> str:
        """What this request of the library requires and the controller did not report, in
        words ('' when nothing). The library names, per request, the capability, the feature,
        the flag of the firmware version record or the version of that record with which the
        command came: older firmware can take the same bytes for another command. Before the
        controller info is read nothing is known, so only a command that requires nothing is
        sent (the controller info itself is one)."""
        need = request.requires  # a library without this field is not the pinned one: that must show, not pass
        if need is None:
            return ""
        info = self.state.get("info")
        if not isinstance(info, dict):
            return "anything yet (its controller info was not read)"
        fw = self.state.get("fw") or {}
        if isinstance(need, m.FirmwareRecord):
            return "" if (fw.get("ver") or 0) >= need.version else f"{need.name} of the firmware version record"
        if isinstance(need, m.Feature):
            have, kind = info.get("feature_bits") or 0, "feature"
        elif isinstance(need, m.Capability):
            have, kind = info.get("capability") or 0, "capability"
        elif isinstance(need, m.FirmwareFlag):
            have, kind = fw.get("flags") or 0, "firmware flag"
        else:
            return f"what the library requires ({need!r})"
        missing = int(need) & ~have
        if not missing:
            return ""
        names = [flag.name for flag in type(need) if flag.value & missing and flag.value & (flag.value - 1) == 0]
        return f"{kind} " + (" and ".join(names) if names else f"bits {missing:#x}")

    def read(self, decoder, frame: m.Request, what: str, timeout: float = REQUEST_TIMEOUT_S):
        """ask(), then decode. One rule for every command: a reply that the controller marks as
        accepted and that does not decode stops the run (see fault). The script and the firmware
        do not agree on the record. A refusal is a whole
        answer, so this reader does not stop the run for it; a check for which a refusal shows
        that the arena is in use (the identity sweep) stops the run itself."""
        r = self.ask(frame, what, timeout)
        rec = decoder(r)
        if rec is None and r["ok"]:
            why = records.reason(decoder, r)  # the library's words: too short, another record version, a value it does not know
            self.fault(f"{what}: the reply does not decode" + (f" ({why})" if why else ""))
        return rec

    def _watch(self, opcode: int, r: dict, what: str) -> None:
        """Every reply that says whether a display runs is looked at here, whichever check asked
        for it. A display that the script did not start itself is somebody else's: the arena is
        in use. The run is stopped (see fault) and is no record. While the script's own display
        may be on (state "own_display", set before the command that starts it and cleared only
        when the controller says that no display runs) a running display is expected.

        Such a reply that the controller marks as accepted and that does not decode stops the
        run too, whoever asked (a check that only looks at "ok" would go on) and whether the
        script's own display is on or not: it may have said that a display runs, or which
        mode is in force, and a later reply that says "idle" does not take that back."""
        spec = _says_display_runs().get(opcode)
        if not spec:
            return
        rec = spec[0](r)
        if rec is None and r["ok"]:
            why = records.reason(spec[0], r)
            self.fault(f"{what}: the reply does not decode" + (f" ({why})" if why else ""))
        elif rec and rec.get(spec[1]) and not self.state.get("own_display"):
            self.fault("a display is running on this arena")

    def last_stop(self) -> None:
        """Stop, when the script's own display may still be on: after a check that showed light,
        and when the run ends for any reason. Stop and the mode record that confirms it are
        still sent after the link has failed, because a display that the script started must
        not be left on (the two other last resorts, last_outputs_off and last_standard, do the
        same for the outputs and the mode that the script set). Both replies must echo their command. Only a mode record
        that says no display runs clears "own_display" and "display_left_on"; otherwise the
        state keeps "display_left_on", and the caller tells the tester."""
        if not self.state.get("own_display"):
            return

        send = self._send_last
        self._quiet_last()
        dark = False
        if send(self._last["stop"], "Stop (the script's own display, at the end)") is not None:
            rec = records.decode_operating_mode(send(self._last["mode"], "operating mode (after that Stop)"))
            dark = rec is not None and not rec["running"]
        if dark:
            self.state["own_display"] = False
            self.state.pop("display_left_on", None)
            self.confirmed_last.add("display")
        else:
            self.state["display_left_on"] = True

    def _quiet_last(self) -> None:
        """Before the commands of a last resort, after a fault: wait for a quiet line, so a
        late reply is not taken for theirs. Once per noisy line: a wait that found no quiet
        line (3 s) is not repeated, and the commands go out at once."""
        try:
            if self.state.get("link_failed") and not self._noisy:
                self._noisy = self.link.resync() is False
        except Exception:
            pass
        self._unasked()

    def _unasked(self) -> None:
        """Look at the link's count of traffic that nobody waited for (a frame before a
        request, a second frame with a reply, a reply with another request number, bytes that
        are no frame). Such traffic means that another program talks to this controller, or
        that the line lost bytes. That program can have changed what a last resort confirmed
        before, and a request number is one of 255, so one of its frames can carry the number
        of a request of this run: the confirmations no longer count, and the tester is told
        that the display, the outputs or the mode may be left as they were."""
        n = getattr(self.link, "unasked", 0)
        if n == self._unasked_seen:
            return
        self._unasked_seen = n
        self.state["unasked_traffic"] = True
        for what in sorted(self.confirmed_last):
            if what == "display":
                self.state["own_display"] = self.state["display_left_on"] = True
            elif what == "outputs":
                self.state["own_outputs"] = self.state["outputs_left_on"] = True
            elif what == "mode":
                self.state["own_mode"] = self.state["mode_left"] = True
        self.confirmed_last.clear()

    def _send_last(self, built: tuple[bytes, int], what: str) -> dict | None:
        """One request of the last resort (last_stop, last_outputs_off): sent also after the
        link has failed, never raises. None when there is no reply for this command. `built`
        is one of self._last: the bytes, and the command the reply echoes. Nothing is held
        back here for what the firmware reports: the script set what these commands undo."""
        frame, op = built
        entry = {"t": round(time.monotonic() - self.t0, 3), "what": what, "tx": frame.hex(" "), "rx": ""}
        self.trace.append(entry)
        n = len(self.trace)
        self._log({"n": n, "t": entry["t"], "what": what, "tx": entry["tx"]})
        r = None
        try:
            # request_last writes in every case; a link without it (a stand-in) has only request
            reply = getattr(self.link, "request_last", self.link.request)(frame, timeout=LAST_TIMEOUT_S)
            entry["rx"] = reply.hex(" ")
            r = records.decode_response(reply)
            if not r or r["echo_cmd"] != op:
                entry["error"], r = "the reply is not for this command", None
        except Exception as e:  # the link is gone, or the port: nothing more can be sent
            entry["error"] = f"no reply: {e}"
        if "error" in entry:
            # A last resort is sent whatever happened before. What goes wrong in it is still
            # a fault of the run: such a run is not whole, and does not become the rig's record.
            self.fault(f"{what}: {entry['error']}")
        self._unasked()
        done = {"n": n, "t": round(time.monotonic() - self.t0, 3), "rx": entry["rx"]}
        if "error" in entry:
            done["error"] = entry["error"]
        number = getattr(self.link, "number", None)
        if isinstance(number, int) and number and getattr(self.link, "wrote", True):
            entry["rn"] = done["rn"] = number  # the request number the frame carried
        self._log(done)
        return r

    def last_outputs_off(self) -> None:
        """Make every Digital IO port an input and set Analog Out to 0 V, when an output that
        the script set may still be on: after a kit check that could not end itself, and when
        the run ends for any reason. Like last_stop, these commands are sent also after the
        link has failed. Digital IO 3 and 4 first: with the kit without an AD3 each of them is
        joined to Digital IO 1 or 2. Only read-backs that say inputs and 0 V clear
        "own_outputs" and "outputs_left_on"."""
        if not self.state.get("own_outputs"):
            return
        self._quiet_last()
        self.state["ports_changed"] = True  # these commands set the role and the direction of every port
        end = " (the script's own outputs, at the end)"
        # Seven requests, each with the short wait of the last resort (LAST_TIMEOUT_S). The
        # read-backs are sent also when no command was answered: a reply can be lost while the
        # command was done, and only a read-back can say that the outputs are off.
        self._send_last(self._last["dio34_in"], "Digital IO 3 and 4: inputs" + end)
        self._send_last(self._last["dio1_in"], "Digital IO 1: input" + end)
        self._send_last(self._last["dio2_in"], "Digital IO 2: input" + end)
        self._send_last(self._last["ao_zero"], "Analog Out: 0 V" + end)
        pair = records.decode_dio34(self._send_last(self._last["dio34"], "Digital IO 3 and 4 (after that)"))
        roles = records.decode_dio_role(self._send_last(self._last["dio12"], "Digital IO 1 and 2 (after that)"))
        ao = records.decode_ao_voltage(self._send_last(self._last["ao"], "Analog Out (after that)"))
        # what the ports were after the last resort, for the run's record (ports_record)
        self.state["ports_after_last_resort"] = {k: v for k, v in (("roles", roles), ("pair", pair), ("ao", ao)) if v is not None}
        safe = (
            pair is not None
            and pair["present"]
            and pair["mode_code"] == records.DIO34_INPUTS
            and roles is not None
            and all(r["role_code"] == records.ROLE_IN for r in roles)
            and ao is not None
            and ao["mv"] <= AO_BACK_MV
        )
        if safe:
            self.state["own_outputs"] = False
            self.state.pop("outputs_left_on", None)
            self.confirmed_last.add("outputs")
        else:
            # The run ends here: nothing more is shown or driven, and on a real port nothing
            # more is sent (each command would also renew the time limit of a PWM output).
            self.state["outputs_left_on"] = True
            self.fault("an output that the script set could not be confirmed off")

    def last_standard(self) -> bool:
        """Select Standard again and read it back, when the script changed the operating mode
        or the refresh rate ("own_mode") and has not read Standard since. Like last_stop, the
        two commands are sent also after the link has failed. Only a mode record that says
        Standard clears "own_mode" and "mode_left". Call it after last_stop: the controller
        refuses a mode change while a display runs."""
        if not self.state.get("own_mode"):
            return True
        self._quiet_last()
        end = " (the script changed the mode, at the end)"
        self._send_last(self._last["standard"], "select Standard" + end)
        rec = records.decode_operating_mode(self._send_last(self._last["mode"], "operating mode (after that)"))
        if rec is not None and _is_standard(rec):
            self.state.pop("own_mode", None)
            self.state.pop("mode_left", None)
            self.confirmed_last.add("mode")
            return True
        self.state["mode_left"] = True
        return False

    def last_look(self) -> None:
        """After the last command of a run: look at the line once more. A request looks at
        the line before it writes, so what came after the last reply (a second reply, bytes
        that are no frame) would else go unseen, and the run could become the rig's record.
        Anything but whole unasked frames (the text of a debug build) is a fault of the run."""
        look = getattr(self.link, "leftover", None)
        if look is None:
            return
        try:
            left = look()
        except Exception as e:
            left = f"the line could not be looked at after the last request ({e})"
        if left:
            text = f"at the end of the run, {left}"
            if self.state.get("link_failed"):
                self.state["link_failed"] += f"; and {text}"  # the first fault stays first
            self.fault(text)
            self._unasked_seen = -1  # whatever was left: the confirmations of the last resorts no longer count
        self._unasked()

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
        return records.has_feature(self.state.get("info"), bit)


@functools.cache
def _says_display_runs() -> dict:
    """reply -> (decoder, the field that is true while a display runs). Made at the first
    request and not at import: the catalog can be shown without the library."""
    return {
        int(m.Opcode.GET_HEALTH): (records.decode_health, "display_active"),
        int(m.Opcode.GET_OPERATING_MODE): (records.decode_operating_mode, "running"),
        int(m.Opcode.SET_OPERATING_MODE): (records.decode_operating_mode, "running"),  # the same record, in the reply to a selection
        int(m.Opcode.GET_METRONOME): (records.decode_metronome, "sending"),
    }


def _refused(r: dict) -> str:
    text = records.refusal_text(r)
    return f"status {r['status']}" + (f": {text}" if text else "")


def _panels(nums: list[int]) -> str:
    return ", ".join(str(n) for n in sorted(nums)) if nums else "none"


# ── A. connect and identity ──────────────────────────────────────────────────────────────


def _read_inventory(ctx: Context, timeout: float = REQUEST_TIMEOUT_S) -> dict | None:
    """All pages of 0xD1, merged. None when a page does not decode or the pages do not fit
    together (same rules as js/studio-panel-inventory.js)."""
    for _attempt in range(2):
        first_page = ctx.read(records.decode_panel_inventory, m.get_panel_inventory(), "panel inventory", timeout=timeout)
        if first_page is None or first_page["first"] != 0:
            ctx.fault("the panel inventory does not decode")
            return None
        entries = list(first_page["entries"])
        ok = True
        while len(entries) < first_page["panel_count"] and ok:
            page = ctx.read(records.decode_panel_inventory, m.get_panel_inventory(len(entries)), "panel inventory page")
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
    try:
        info = ctx.read(records.decode_controller_info, m.get_controller_info(), "controller info", timeout=FIRST_REQUEST_TIMEOUT_S)
    except NotSent:
        raise  # something was on the line before the request: another program, not old firmware
    except LinkError as e:
        if getattr(ctx.link, "simulated", False):
            raise
        # The first request of a run. Firmware older than the command frame reads the frame's
        # marker as the length of a command, waits for the rest, and answers nothing.
        ctx.fault(f"connect: {e}")
        return Result(
            "connect",
            FAIL,
            f"The controller did not answer the first request as expected: {e}. "
            "This script speaks the command frame (host link version 2) only, and firmware older than the frame does not answer it. "
            "Install the current controller firmware, then run again. If the firmware is current, check the cable and that no other program uses the arena.",
        )
    if info is None:
        return Result("connect", FAIL, "The controller answered, but its info record does not decode.")
    if not records.has_feature(info, records.FEATURE["framed_link"]):
        # Firmware that speaks the frame lists it. A controller that answers a frame and does
        # not list it (bit 20 not set, or no feature list at all) is not a build this script
        # knows: nothing more is asked of it.
        return Result(
            "connect",
            FAIL,
            "The controller answered in the command frame, but its feature list does not name the frame (feature bit 20). "
            "This script knows no such firmware, so it asks nothing more. Install the current controller firmware, then run again.",
        )
    ctx.state["info"] = info
    # 0xCB came with the health record. Firmware without it shows an error on the arena when
    # it gets a command it does not know, so the build is asked for only when capability
    # bit 7 says the command is there.
    ctx.state["fw"] = None
    if info.get("capability", 0) & records.CAP_HEALTH:
        fw = ctx.read(records.decode_firmware_version, m.get_firmware_version(), "firmware version")
        if fw is None:
            return Result("connect", FAIL, "The controller answered, but its firmware version does not decode.")
        ctx.state["fw"] = fw
    waited = 0.0
    if ctx.has(records.FEATURE["panel_inventory"]):
        # The controller scans its panels when it starts. Wait until that is finished.
        busy = records.INVENTORY_FLAGS["boot_scan_pending"] | records.INVENTORY_FLAGS["fp_in_progress"]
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
            if not inv["flags"] & records.INVENTORY_FLAGS["boot_scan_pending"]:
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
    if not records.is_commit(fw["sha"]):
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
        return Result("features", FAIL, "This firmware has no feature list. It is older than this bring-up expects.")
    _note_replies_start(ctx)  # the first moment at which it is known that the build has the counters
    rows = [[str(bit), text, "yes" if (bits >> bit) & 1 else "no"] for bit, text in sorted(records.FEATURE_TEXT.items())]
    unknown = [b for b in range(32) if (bits >> b) & 1 and b not in records.FEATURE_TEXT]
    notes = []
    if unknown:
        notes.append("Feature bits this script does not know: " + ", ".join(str(b) for b in unknown) + ". The firmware is newer than the script.")
    table = {"head": ["Bit", "Feature", "Present"], "rows": rows}
    missing = [records.FEATURE_TEXT[b] for b in (records.FEATURE["range"], records.FEATURE["modes"]) if not (bits >> b) & 1]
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
        ctx.state["mode"] = ctx.read(records.decode_operating_mode, m.get_operating_mode(), "operating mode")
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
    if board_id == 0:
        return Result("board", FAIL, "The firmware does not report a board.", details)
    if board_id not in records.SUPPORTED_BOARDS.values():
        return Result("board", FAIL, f"The firmware was built for the {name}. This bring-up supports the 10-10 v2 and the 10-14.", details)
    named = ctx.answers.get("board")
    if not named:
        return Result("board", CHECK, f"The firmware was built for the {name}. You did not name your board, so it was not compared.", details)
    details.append(("Board you named", named))
    if records.SUPPORTED_BOARDS.get(named) != board_id:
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
    problem = records.mode_problem(rec)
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
    if inv and fw and fw["rows_setting"] and fw["rows"] and fw["cols"] and inv["flags"] & records.INVENTORY_FLAGS["presence_valid"] and len(inv["entries"]) == fw["rows"] * fw["cols"]:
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
    rec = ctx.read(records.decode_active_rows, m.get_active_rows(), "active rows")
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
    if inv is None or not inv["flags"] & records.INVENTORY_FLAGS["presence_valid"]:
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
    if not inv["flags"] & records.INVENTORY_FLAGS["presence_valid"]:
        return Result("panels-present", FAIL, "The controller has not scanned its panels.", details)
    present = _present(ctx)
    absent = [e["panel"] for e in inv["entries"] if e["status"] not in PRESENT]
    details.append(("Panels found", str(len(present))))
    crc = records.panel_fingerprints(inv)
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
    "panel that answers. A panel with firmware older than the query shows the code PE04 on its LEDs. No setting is changed. "
    "Before the scan the controller turns its outputs off, as Stop does: a level on Analog Out, an Analog Out table and PWM end."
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
    earlier = ctx.read(records.decode_identity_summary, m.get_panel_identity(), "identity sweep state, before")
    if earlier is None:
        ctx.fault("the state of the identity sweep does not decode")
        return Result("panel-identity", FAIL, "The state of the identity sweep does not decode.")
    if earlier["running"]:
        return Result("panel-identity", NOT_RUN, "An identity sweep is running already: the controller's own sweep after a start, or another program. Wait a minute, close other programs, then run again.")
    r = ctx.ask(m.panel_inventory_scan(m.PanelScan.IDENTITY), "start the identity sweep", timeout=10.0)
    # for the report: whether the scan (and the outputs-off before it) happened
    ctx.state["panel_scan"] = "started" if r["ok"] else "analog out" if "analog out" in _refused(r).lower() else "refused"
    if r["status"] == STATUS_DISPLAY_ACTIVE:
        ctx.fault("a display is running on this arena (the controller refused the identity sweep)")
        return Result("panel-identity", NOT_RUN, "A display is running, and this check needs it stopped. Stop the display, then run again.")
    if not r["ok"] and "analog out" in _refused(r).lower():
        # Before the scan the controller turns its outputs off, as Stop does. It answers
        # this when Analog Out could not be switched off (its converter did not answer).
        # The script did not set Analog Out, so it does not claim it: it says what is not known.
        ctx.fault("the controller did not start the identity sweep (" + _refused(r) + "): Analog Out may still be on")
        return Result(
            "panel-identity",
            FAIL,
            "The controller did not start the identity sweep: it could not switch Analog Out off first (" + _refused(r) + "). "
            "ANALOG OUT MAY STILL BE ON, at the level another program set. The script did not set it and sent nothing more. "
            "Check what Analog Out drives; switch the arena's power off and on if you are not sure.",
        )
    if not r["ok"]:
        # for example a file transfer that is going on: the arena is not idle
        ctx.fault("the controller refused the identity sweep (" + _refused(r) + "): the arena is not idle")
        return Result("panel-identity", FAIL, "The controller refused the identity sweep (" + _refused(r) + "). The arena is not idle: something else is using the controller.")
    if records.decode_panel_inventory(r) is None:
        ctx.fault("the answer to the identity sweep command does not decode")
        return Result("panel-identity", FAIL, "The controller's answer to the identity sweep command does not decode.")
    expected_sweep = (earlier["sweep_id"] + 1) & 0xFF  # the controller counts one up for each sweep it starts
    t_start = time.monotonic()
    while True:
        summary = ctx.read(records.decode_identity_summary, m.get_panel_identity(), "identity sweep state")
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
    valid = records.INVENTORY_FLAGS["presence_valid"]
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
    by_panel = {}
    incomplete = []
    stale = []
    cut_short = ""  # set when the link was stopped inside the series: the panels after that were not asked
    for panel in _present_of(after):
        try:
            rec = ctx.read(records.decode_panel_identity, m.get_panel_identity(panel), f"identity of panel {panel}")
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
        by_panel[panel] = rec
    chips: dict[str, list[int]] = {}
    for panel, rec in by_panel.items():
        if rec["id"]:
            chips.setdefault(rec["id"]["chip_id"], []).append(panel)
    doubles = {chip: members for chip, members in chips.items() if len(members) > 1}
    whole = sum(1 for r in by_panel.values() if r["scan"] and r["trig"] and r["id"])
    # the controller's own counts against the answers and against its inventory
    count_differs = summary["panel_count"] != after["panel_count"]
    disagree = summary["panels_read"] != whole or count_differs
    ctx.state["identity"] = by_panel
    ctx.state["identity_complete"] = bool(by_panel) and not incomplete and not stale and not came and not went and not doubles and not disagree
    rows = []
    for panel, rec in sorted(by_panel.items()):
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
    details = [("Panels read", f"{len(by_panel)} of {len(_present_of(after))} present"), ("Sweep took", f"{took:.1f} s")]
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
        return Result("panel-identity", FAIL, cut_short + f" {len(by_panel)} panels were read before that; they are in the table." + also_stale, details, notes, table)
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
    if not by_panel:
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
    return Result("panel-identity", PASS, f"All {len(by_panel)} panels gave their identity and settings.", details, notes, table)


NOT_READ = "not read"


def check_panels_same(ctx: Context) -> Result:
    by_panel = ctx.state.get("identity")
    if not by_panel:
        return Result("panels-same", NOT_RUN, "The panel identities were not read (see Panel identity).")
    inv = ctx.state.get("inventory")
    # Only a finished fingerprint is a value. A failed one reads 00000000 on every panel and
    # must not count as "the same firmware".
    crc = records.panel_fingerprints(inv)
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
    split: dict[str, set] = {}  # a setting that differs -> the groups of panels it splits the arena into
    FIRMWARE, TABLES = "Panel firmware", ("Standard table", "Triggered table")
    for name, get in aspects.items():
        groups: dict[str, list[int]] = {}
        for panel, rec in sorted(by_panel.items()):
            groups.setdefault(get(panel, rec), []).append(panel)
        if NOT_READ in groups:
            unread.append(name.lower())
        if len([v for v in groups if v != NOT_READ]) > 1:
            differ.append(name.lower())
            split[name] = {tuple(members) for members in groups.values()}
        for value, members in groups.items():
            rows.append([name, value, _panels(members)])
    # Against the reference image on the controller's SD card, when it holds one: the
    # controller's own verdict per panel (the inventory's state), not a comparison by this script.
    # Only for a panel whose fingerprint is a value (as the table above and the report).
    on_card = [e["panel"] for e in inv["entries"] if e["panel"] in by_panel and e["panel"] in crc and e["status"] == FW_MATCH] if records.reference_present(inv) else []
    not_on_card = [e["panel"] for e in inv["entries"] if e["panel"] in by_panel and e["panel"] in crc and e["status"] == FW_DIFFERS] if records.reference_present(inv) else []
    if on_card:
        rows.append(["Against the image on the SD card (at the controller's last firmware scan)", "the same image", _panels(on_card)])
    if not_on_card:
        rows.append(["Against the image on the SD card (at the controller's last firmware scan)", "another image", _panels(not_on_card)])
    table = {"head": ["Setting", "Value", "Panels"], "rows": rows}
    not_covered = sorted(set(_present(ctx)) - set(by_panel))
    covered_text = f" No identity was read from panel: {_panels(not_covered)}, so the comparison leaves them out." if not_covered else ""
    if differ:
        text = "Not the same on every panel: " + ", ".join(differ) + "."
        # The script cannot read a panel's hardware version. It says what the groups show: two
        # panel versions have two firmware images and two sets of window tables, so the firmware
        # and the window tables then split the panels into the same groups. (The trigger edge
        # and the checksum are settings of one panel, not of a panel version.)
        # A window table is its four windows: the mode in force is a setting, not the table.
        windows = (lambda r: tuple(r["scan"]["active_windows"]) if r["scan"] else None, lambda r: tuple(r["trig"]["windows"]) if r["trig"] else None)
        tables = []
        for get_windows in windows:
            by_value: dict = {}
            for panel, rec in sorted(by_panel.items()):
                by_value.setdefault(get_windows(rec), []).append(panel)
            if len([v for v in by_value if v is not None]) > 1:
                tables.append({tuple(members) for members in by_value.values()})
        firmware = split.get(FIRMWARE)
        if firmware is None and tables:
            text += " Window tables that differ are expected only for an arena with two panel versions."
        elif firmware is None:
            text += " These are settings of a single panel, not of a panel version: the panels of one arena should agree in them."
        elif any(k.lower() in unread for k in (FIRMWARE, *TABLES)):
            text += " The firmware or a window table was not read on every panel, so the script cannot say whether they differ between the same groups of panels."
        elif tables and all(v == firmware for v in tables):
            n = len(firmware)
            text += (
                f" The firmware and the window tables split the panels into the same {n} groups (" + "; ".join("panel " + _panels(list(g)) for g in sorted(firmware)) + "). "
                f"That fits an arena with {n} panel versions, each with its own firmware image and tables. The script cannot read the panel version itself: "
                "on an arena with one panel version, update the panels."
            )
        elif tables:
            text += " The firmware does not split the panels into the same groups as the window tables, so this does not fit two panel versions that each have their own image: see the groups in the table. Panels of one version should run one image."
        else:
            text += " Panels with the same window tables run different firmware images. Panels of one version should run one image: update the panels."
        if on_card and not_on_card:
            # the controller's verdict from its start-up: a panel that got new firmware since then shows its old state
            text += f" At the controller's last firmware scan, panel {_panels(on_card)} ran the image on its SD card, and panel {_panels(not_on_card)} another image."
        if unread:
            text += " Not read on every panel: " + ", ".join(unread) + "."
        return Result("panels-same", CHECK, text + covered_text, table=table)
    if not_covered:
        return Result("panels-same", CHECK, f"The same on the {len(by_panel)} panels that were read." + covered_text, table=table)
    if unread:
        return Result(
            "panels-same",
            CHECK,
            "Could not be compared, because it was not read on every panel: " + ", ".join(unread) + ". See the table.",
            table=table,
        )
    if not records.fingerprints_whole_image(inv):
        return Result(
            "panels-same",
            CHECK,
            f"The settings are the same on all {len(by_panel)} panels. The panel firmware was compared over its first 64 KiB only, "
            "because the controller has no reference image on its SD card: two different images can agree there.",
            table=table,
        )
    return Result("panels-same", PASS, f"Firmware and settings are the same on all {len(by_panel)} panels.", table=table)


def _test_frame_hint(ctx: Context) -> str:
    """Why no test frame was shown before the replies were judged; '' when one could be."""
    if not ctx.answers.get("display"):
        return "With --display the script shows a test frame first."
    no = _no_display(ctx, "")
    return f"The script showed no test frame: {no.summary}" if no else ""


# The counters of the panel reply check (32 bits each; they wrap). Between two clears they only grow.
REPLY_COUNTS = ("checked", "match", "absent", "empty", "none", "mismatch", "psram_empty", "psram_none", "psram_mismatch")
SINCE_START_UP = "since start-up or the last clear"
# No arena gets near this many frames a second. It bounds what a counter can gain between two
# readings, which tells a counter that wrapped from a counter that was set back.
REPLY_FRAMES_PER_S_MAX = 2000
REPLIES_SET_BACK = "the panel reply counters were set back during the run: another program is using this controller, or the controller restarted"


def _note_replies_start(ctx: Context) -> None:
    """Read the panel reply counters once, early in the run. Panel reply errors compares its
    own reading with this one: a bad reply that came during the run is a fault of now, and a
    count that was there before the run is old. Only a build that has the counters is asked.
    When the reading fails, the state holds why, and Panel reply errors does not pass."""
    if "replies_start" in ctx.state or not ctx.has(records.FEATURE["panel_reply_check"]):
        return
    ctx.state["replies_start"] = None
    what = "panel reply counters, at the start of the run"
    try:
        rec = ctx.read(records.decode_panel_reply_summary, m.get_panel_reply_stats(), what)  # a record that does not decode stops the run, as everywhere
    except Unsupported as e:
        ctx.state["replies_start_problem"] = f"the command was {e}"
        return
    except LinkError as e:
        ctx.fault(f"{what}: {e}")  # as in any check: on a real port the run ends here
        ctx.state["replies_start_problem"] = str(e)
        return
    if rec is None:
        ctx.state["replies_start_problem"] = "the controller refused it, or its record does not decode"
        return
    # "unfit": the reading does not fit itself. Its counts are then no base for a comparison,
    # but what it says about the switch of the check and the number of positions still is.
    unfit = _reading_problem(ctx, rec, arena=False)
    ctx.state["replies_start"] = {"rec": rec, "at": time.monotonic(), "unfit": unfit, "trace": len(ctx.trace)}
    if unfit:
        ctx.state["replies_start_problem"] = "it does not fit: " + unfit


def _replies_since(before: dict, now: dict, gain_max: int) -> tuple[dict | None, str]:
    """What the counters gained between two readings, as a record of the same form: (gained, "").
    Or (None, why) when `now` does not continue `before`:
      "positions"  the two readings are for another number of positions;
      "set back"   a counter is lower than it was and did not wrap: the counters were cleared
                   (by another program) or the controller restarted.
    A 32-bit counter wraps; a count per panel stops at 65535 and never wraps. `gain_max`: the
    most replies the controller can have checked between the two readings. A counter that
    gained more than that (taken with the wrap) was set back."""
    a, b = before["bad_per_panel"], now["bad_per_panel"]
    if before["panels"] != now["panels"] or len(a) != len(b):
        return None, "positions"
    gained = {k: _delta32(now[k], before[k]) for k in REPLY_COUNTS}
    # "unchecked" is not a class of checked replies (it is no part of the sums), but it is a
    # counter of the same record, and a clear sets it back with the others.
    unchecked = _delta32(now["unchecked"], before["unchecked"])
    if any(g > gain_max for g in (*gained.values(), unchecked)) or any(y < x for x, y in zip(a, b)):
        return None, "set back"
    out = dict(now)
    out.update(gained)
    out["unchecked"] = unchecked
    out["bad_per_panel"] = [y - x for x, y in zip(a, b)]
    # A count per panel stops at 65535: what such a panel gained is then a lower bound.
    out["at_limit"] = [i + 1 for i, (x, y) in enumerate(zip(a, b)) if y >= 0xFFFF and y > x]
    return out, ""


def _continues(ctx: Context, earlier: dict, rec: dict, when: str) -> tuple[dict | None, str]:
    """(what the counters gained since an earlier reading of this run, ""), or (None, what is
    wrong) when `rec` does not continue it: a fault of the run (see Context.fault). (None, "")
    when the earlier reading does not fit itself: its counts are then not compared."""
    was = earlier["rec"]
    if was["check_on"] != rec["check_on"]:
        # The script switches the check on only with its own clear, after this comparison.
        now_, then = ("on", "off") if rec["check_on"] else ("off", "on")
        ctx.fault(f"the panel reply check was switched {now_} during the run: another program is using this controller, or the controller restarted")
        return None, f"The panel reply check is {now_}. {when[0].upper() + when[1:]} it was {then}: another program switched it, or the controller restarted. The replies of this run cannot be judged."
    positions = f"The panel reply counters are for {rec['panels']} positions. {when[0].upper() + when[1:]} they were for {was['panels']}: the row setting was changed during the run."
    if earlier.get("unfit"):
        if was["panels"] != rec["panels"] or len(was["bad_per_panel"]) != len(rec["bad_per_panel"]):
            ctx.fault("the panel reply counters are for another number of positions than earlier in the run: another program is using this controller")
            return None, positions
        if any(y < x for x, y in zip(was["bad_per_panel"], rec["bad_per_panel"])):
            # a count per panel never falls (it stops at 65535), whatever the sums of that reading were
            ctx.fault(REPLIES_SET_BACK)
            return None, f"The panel reply counters are lower than {when}: another program cleared them, or the controller restarted. What they held is lost, so the replies of this run cannot be judged."
        return None, ""
    seconds = time.monotonic() - earlier["at"] + 10  # generous: the controller's clock is not this computer's
    gained, why = _replies_since(was, rec, int(seconds * REPLY_FRAMES_PER_S_MAX * max(len(rec["bad_per_panel"]), 1)))
    if gained is not None:
        return gained, ""
    ctx.fault(REPLIES_SET_BACK if why == "set back" else "the panel reply counters are for another number of positions than earlier in the run: another program is using this controller")
    if why == "positions":
        return None, positions
    return None, f"The panel reply counters are lower than {when}: another program cleared them, or the controller restarted. What they held is lost, so the replies of this run cannot be judged."


def _replies_of_run(ctx: Context, rec: dict, latest: bool = False) -> tuple[dict | None, str]:
    """(what the counters gained since the reading at the start of the run, ""), or (None, what
    is wrong) when `rec` does not continue that reading or the reading before it. That is a
    fault of the run (see Context.fault): somebody else uses the controller, or it restarted.
    (None, "") when there is no reading from the start to compare the counts with.
    `latest`: give what the counters gained since the last reading instead, when there is one
    (for the reading at the end of the run: what came before the last reading is judged).

    Every reading that passes here is kept as the last one, and the next must continue it: a
    reading with bad replies that the script took and did not judge (the test frame was not
    shown after it) cannot be followed by counters that no longer hold them."""
    gained = None
    start = ctx.state.get("replies_start")
    if start:
        gained, lost = _continues(ctx, start, rec, "at the start of this run")
        if lost:
            return None, lost
    last = ctx.state.get("replies_last")
    if last is not None and last["rec"] is not rec:
        since_last, lost = _continues(ctx, last, rec, "at an earlier reading of this run")
        if lost:
            return None, lost
        if since_last is not None and (gained is None or latest):
            # No reading from the start (or the caller asks for it). What came since the last
            # reading is of this run all the same.
            gained = dict(since_last, since_last_reading=True, seconds=time.monotonic() - last["at"], trace=last["trace"])
    if gained is not None and "seconds" not in gained:
        gained = dict(gained, seconds=time.monotonic() - start["at"], trace=start["trace"])
    if last is None or last["rec"] is not rec:
        # "unfit": as for the reading from the start (see _continues)
        ctx.state["replies_last"] = {"rec": rec, "at": time.monotonic(), "trace": len(ctx.trace), "unfit": _reading_problem(ctx, rec, arena=False)}
    return gained, ""


def _cleared_note(before_clear: dict) -> tuple[str, list]:
    """What the script's own clear took away: a sentence for a result that is about something
    else, and the rows for the details of every result after the clear. `before_clear`: the
    reading before the clear, and whether the clear took effect (see _reply_test_frame)."""
    rec, done = before_clear["rec"], before_clear["done"]
    if done is False:
        return "", []  # nothing was cleared: the counters still hold it
    bad = _bad_count(rec)
    stored = rec["psram_empty"] + rec["psram_none"] + rec["psram_mismatch"]  # the controller names no panel for these
    panels = [i + 1 for i, n in enumerate(rec["bad_per_panel"]) if n]
    head = "Before the script cleared the counters" if done else "Before the script's clear (it is not known whether it took effect)"
    rows = [(f"{head}: replies checked {SINCE_START_UP}", str(rec["checked"])), (f"{head}: bad replies", str(bad))]
    if panels:
        rows.append((f"{head}: positions with bad replies", _panels(panels)))
    if stored:
        rows.append((f"{head}: bad replies after a frame from panel memory (no position named)", str(stored)))
    if not (bad or panels):
        return "", rows
    held = f"{bad - stored} bad replies {SINCE_START_UP}" + (f", on position: {_panels(panels)}" if panels else "")
    if stored:
        held += f", and {stored} bad replies after a frame from panel memory"
    if done:
        return f" The counters that the script cleared held {held}.", rows
    return f" The script sent a clear of the counters and does not know whether it took effect. Before it they held {held}.", rows


def _adds_up(rec: dict) -> bool:
    """The firmware counts every checked reply in exactly one of eight counters (32 bits each)."""
    return (rec["match"] + rec["absent"] + _bad_count(rec)) & 0xFFFFFFFF == rec["checked"] & 0xFFFFFFFF


def _positions_problem(ctx: Context, rec: dict, arena: bool = True) -> str:
    """"" when the record holds a count for every position it names, and (with `arena`) is
    for as many positions as the panel inventory. Else what does not fit."""
    if len(rec["bad_per_panel"]) < rec["panels"]:
        return f"The reply counters name {rec['panels']} positions but hold counts for {len(rec['bad_per_panel'])}. The record does not fit itself."
    inv = ctx.state.get("inventory")
    if arena and inv and rec["panels"] != inv["panel_count"]:
        return f"The reply counters are for {rec['panels']} positions and the panel inventory has {inv['panel_count']}. The two must agree."
    return ""


def _reading_problem(ctx: Context, rec: dict, arena: bool = True) -> str:
    """"" when a reading of the reply counters fits itself and the arena, else what does not.
    Every reading that a verdict rests on is held against this: the one from the start of the
    run, the one before the script's clear, and the last one. `arena=False` for the reading
    from the start: the inventory in the state is the latest one, and positions that changed
    since the start are a fault of the run that the comparison of the readings finds
    (_replies_of_run), not a reason to drop the reading."""
    misfit = _positions_problem(ctx, rec, arena)
    if misfit:
        return misfit
    if not _adds_up(rec):
        return f"The counters do not add up: {rec['checked']} replies checked, {rec['match']} good, {rec['absent']} from empty positions, {_bad_count(rec)} bad."
    return ""


def _bad_count(rec: dict) -> int:
    return rec["empty"] + rec["none"] + rec["mismatch"] + rec["psram_empty"] + rec["psram_none"] + rec["psram_mismatch"]


def _bad_replies(ctx: Context, rec: dict, since: str, of_run: bool = False) -> tuple[str, str] | None:
    """Judge the bad replies of one set of counts: a reading, or what the counters gained
    between two readings (_replies_since). None when no reply is bad. Else (FAIL, text), or
    (PASS, text) for the one case that is not a fault to repair (below). `of_run`: the counts
    came during this run, after the controller's scan of its panels: that case does not hold
    for them."""
    inv = ctx.state.get("inventory")
    stored = rec["psram_empty"] + rec["psram_none"] + rec["psram_mismatch"]
    pixel_bad = rec["empty"] + rec["none"] + rec["mismatch"]
    # The counts per panel hold the three classes after a pixel frame (not the PSRAM ones) and stop at 65535.
    bad_panels = [i + 1 for i, n in enumerate(rec["bad_per_panel"]) if n]
    if not (stored or pixel_bad or bad_panels):
        return None
    adds_up = _adds_up(rec)
    parts = []
    if pixel_bad or bad_panels:
        parts.append(f"{pixel_bad} bad replies {since}")
    if stored:
        # For the five-byte block this firmware sends, these are error counts like the others
        # (firmware README, panel reply check). The summary names no panel for them.
        parts.append(f"{stored} bad replies after a frame from panel memory (PSRAM)")
    head = " and ".join(parts) + "."
    rows_named = ctx.answers.get("rows")
    scanned = bool(inv and inv["flags"] & records.INVENTORY_FLAGS["presence_valid"])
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
        per = rec["bad_per_panel"]
        limit = set(rec.get("at_limit", [i + 1 for i, n in enumerate(per) if n >= 0xFFFF]))
        where.append("Counts: " + ", ".join(f"panel {q}: {per[q - 1]}" + (" or more" if q in limit else "") for q in sorted(on_answering + on_silent)) + ".")
        if on_beyond:
            where.append(f"Also on positions beyond {words}: {_panels(on_beyond)}.")
        return FAIL, head + " " + " ".join(where)
    # One case is not a fault to repair: a position that is meant to be empty gives "missing"
    # replies until the controller has scanned its panels (the dark frames at start-up go out
    # before the scan). It is accepted only when the records leave nothing else open.
    why_not = ""
    if not adds_up:
        why_not = f"The counters do not add up: {rec['checked']} replies checked, {rec['match']} good, {rec['absent']} from empty positions, {pixel_bad + stored} bad."
    elif stored:
        why_not = "The replies after a frame from panel memory are not named by panel."
    elif not bad_panels:
        why_not = "The controller names no panel."
    elif rec["empty"] or rec["mismatch"]:
        why_not = f"{rec['empty']} empty and {rec['mismatch']} wrong replies cannot come from a position with no panel, and the controller's counts per panel do not say which reply came from where."
    elif rec.get("at_limit", [i + 1 for i, n in enumerate(rec["bad_per_panel"]) if n >= 0xFFFF]):
        why_not = "A count per panel is at its limit (65535), so the counts cannot account for every bad reply."
    elif sum(rec["bad_per_panel"]) != pixel_bad:
        why_not = f"The counts per panel add up to {sum(rec['bad_per_panel'])}, not {pixel_bad}, so some bad replies are not accounted for."
    elif ctx.state.get("inventory_changed"):
        why_not = "The panels found changed during this run, so a position that is empty now may have held a panel."
    if why_not:
        seen = f" The counts per panel name only positions beyond {words} ({_panels(on_beyond)})." if on_beyond else ""
        return FAIL, head + seen + " " + why_not
    if of_run:
        # Once the scan is done the firmware counts the silence of a position it found empty
        # apart ("from positions known to be empty"), until that position drives the return
        # line. A missing reply from such a position during the run is therefore no left-over
        # of the start: something answered there after the scan, and then did not.
        return (
            FAIL,
            f"{head} They are from positions beyond {words}, where the scan found no panel ({_panels(on_beyond)}). Once it has scanned its panels, the controller counts the silence of "
            "an empty position apart. So these positions answered at some time after the scan and then stopped: look for a panel or a loose connector there.",
        )
    # Not a finding of its own: the positions are empty because the controller drives more
    # rows than are fitted, and the Arena shape check carries that (and what it rests on).
    return (
        PASS,
        f"No bad reply from a panel. {pixel_bad} missing replies {since} are all from positions beyond {words}, where the scan found no panel ({_panels(on_beyond)}). "
        "The controller counts such replies until it has scanned its panels after a start. The counts per panel account for every one. See Arena shape.",
    )


def check_panel_replies(ctx: Context) -> Result:
    """A bad reply that came during this run is a fault of now: FAIL. A count that was there
    before the run (a fault of hours ago stays in the counters until they are cleared or the
    controller restarts) is old: CHECK, with the count and the panel named.

    Three readings say which is which: one early in the run (_note_replies_start), one before
    the script clears the counters for its test frame, and one at the end of this check. What
    the check covers is the time between the first and the last of them. The display checks
    come after this check: what the counters gain in them is judged at the end of the run
    (check_panel_replies_end)."""
    ctx.state.pop("replies_before_clear", None)
    ctx.state.pop("replies_cleared_said", None)
    ctx.state.pop("replies_frame_skipped", None)
    try:
        res = _panel_replies(ctx)
    except BaseException:
        # The runner makes the result (see run_checks). What the script cleared goes with it.
        before_clear = ctx.state.pop("replies_before_clear", None)
        text = _cleared_note(before_clear)[0].strip() if before_clear else ""
        if text:
            ctx.state["unwound_problem"] = (ctx.state.get("unwound_problem", "") + " " + text).strip()
        raise
    before_clear = ctx.state.pop("replies_before_clear", None)
    if before_clear is not None:
        # The script sent a clear. Whatever the result: what the counters held before is in it.
        text, rows = _cleared_note(before_clear)
        if ctx.state.pop("replies_cleared_said", None):
            text = ""  # the result is about those counts already
        res = Result(res.id, res.status, res.summary + text, list(res.details) + [r for r in rows if r not in res.details], res.notes, res.table)
    skipped = ctx.state.pop("replies_frame_skipped", None)
    if skipped and res.status in (PASS, NOT_RUN, CHECK):
        # The tester asked for the test frame, and the script could not show it. The counters
        # as they are may hold no reply of this run at all. (NOT RUN would let the run become
        # the rig's record.)
        said = "" if "The script showed no test frame" in res.summary else f" The script showed no test frame: {skipped}"
        res = Result(res.id, CHECK, f"{res.summary}{said} These are the counters as they are, not the replies of a test frame.", res.details, res.notes, res.table)
    return res


def _panel_replies(ctx: Context) -> Result:
    _note_replies_start(ctx)
    start = ctx.state.get("replies_start")
    if start and start["unfit"]:
        start = None  # a reading that does not fit itself: no counts to compare with (see _continues for what is still compared)
    no_start = ""
    if not start:
        why = ctx.state.get("replies_start_problem")
        no_start = "The reading of the counters at the start of this run failed" + (f" ({why})" if why else "") + ", so the script cannot tell what came during the run, or whether the counters were cleared during it."
    since = SINCE_START_UP
    framed = False
    no_light = _no_display(ctx, "panel-replies") if ctx.answers.get("display") else None
    if no_light is not None:
        ctx.state["replies_frame_skipped"] = no_light.summary  # asked for, and not shown: no PASS (see check_panel_replies)
    elif ctx.answers.get("display"):
        # With the tester's OK the counters are cleared and a test frame is shown, so that the
        # replies judged are those of this run. It also gives the panels a frame to report
        # their temperature with (the next check).
        problem = _reply_test_frame(ctx)
        if problem:
            return Result("panel-replies", FAIL, problem)
        if problem is None:
            framed = True
            since = f"in a test frame of {TEST_FRAME_S:.0f} s (all-on at range {TEST_FRAME_RANGE})"
    rec = ctx.read(records.decode_panel_reply_summary, m.get_panel_reply_stats(), "panel reply counters")
    if rec is None:
        return Result("panel-replies", FAIL, "The reply counters do not decode.")
    ctx.state["replies"] = rec
    stored = rec["psram_empty"] + rec["psram_none"] + rec["psram_mismatch"]
    pixel_bad = rec["empty"] + rec["none"] + rec["mismatch"]
    adds_up = _adds_up(rec)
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
    # Which counts are of this run (`new`: what the counters gained since the reading at the
    # start; with the test frame also the whole of `rec`, counted after the script's own clear)
    # and which were there before it (`old`). First of all, and whatever the state of the reply
    # check: do the counters continue the reading from the start of the run?
    run_s = time.monotonic() - start["at"] if start else 0.0
    before_clear = ctx.state["replies_before_clear"]["rec"] if framed else None
    new = old = None
    new_since = f"during this run ({run_s:.0f} s)"
    if framed:
        if not rec["check_on"]:
            # the script's own clear switched the check on
            ctx.fault("the panel reply check was switched off during the test frame: another program is using this controller, or the controller restarted")
            return Result("panel-replies", FAIL, "The panel reply check is off after the test frame, and the script had switched it on: another program switched it off, or the controller restarted. The replies of the test frame cannot be judged.", details)
        if rec["panels"] != before_clear["panels"] or len(rec["bad_per_panel"]) != len(before_clear["bad_per_panel"]):
            ctx.fault("the panel reply counters are for another number of positions than before the test frame: another program is using this controller")
            return Result("panel-replies", FAIL, f"The panel reply counters are for {rec['panels']} positions after the test frame. Before it they were for {before_clear['panels']}: the row setting was changed during the run.", details)
        most = int((time.monotonic() - ctx.state["replies_clear_at"] + 10) * REPLY_FRAMES_PER_S_MAX * max(len(rec["bad_per_panel"]), 1))
        if max(rec["unchecked"], *(rec[k] for k in REPLY_COUNTS)) > most:
            ctx.fault("the panel reply counters hold more after the test frame than the controller can count in that time: they are not those of the test frame")
            return Result(
                "panel-replies",
                FAIL,
                f"The counters hold {rec['checked']} checked replies after a test frame of {TEST_FRAME_S:.0f} s. The controller cannot check that many in that time, so these are not the counters that the script cleared.",
                details,
            )
        # The reading that the check at the end of the run continues (check_panel_replies_end).
        ctx.state["replies_after_frame"] = {"rec": rec, "at": time.monotonic(), "trace": len(ctx.trace), "unfit": _reading_problem(ctx, rec, arena=False)}
        new_since = "during this run, before the test frame"
        new, _ = _replies_of_run(ctx, before_clear)  # the test frame was shown only because this reading continues the first
        old = before_clear
    else:
        new, lost = _replies_of_run(ctx, rec)
        if lost:
            return Result("panel-replies", FAIL, f"{lost} The counters now hold {rec['checked']} checked replies, {_bad_count(rec)} of them bad.", details)
        if new is not None and new.get("since_last_reading"):
            new_since = "during this run, after the script's reading before the test frame"
        old = rec
    if new is not None:
        details.append((f"Replies checked {new_since}", str(new["checked"])))
        details.append((f"Bad replies {new_since}", str(_bad_count(new))))
    if not framed and adds_up and new is not None and _adds_up(new):
        # Whose frames were these? Before any verdict about the panels (see _foreign_frames).
        # (With the test frame, _reply_test_frame asked this before it cleared the counters.)
        foreign = _foreign_frames(ctx, new, new_since)
        if foreign:
            bad = _bad_replies(ctx, new, new_since, of_run=True)
            return Result("panel-replies", FAIL, ((bad[1] + " ") if bad and bad[0] == FAIL else "") + foreign, details)
    if not framed and not rec["check_on"]:
        grew = _grew_while_off(ctx, new, new_since)
        if grew:
            return Result("panel-replies", FAIL, grew, details)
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
    misfit = _positions_problem(ctx, rec)
    if misfit:
        return Result("panel-replies", FAIL, misfit, details)

    # 1. Of this run: a fault of now.
    whole = _bad_replies(ctx, rec, since, of_run=framed)  # after the script's own clear every count is of this run
    # (the count of good replies can wrap to 0: not when the run itself saw good ones)
    none_good = bool(rec["checked"]) and rec["match"] == 0 and (framed or new is None or not new["match"])
    if framed:  # the script cleared the counters itself: every count of `rec` is of this run
        if none_good:
            # before any explanation: an arena on which no reply is good is not explained by empty positions
            return Result("panel-replies", FAIL, f"{rec['checked']} replies checked {since}, and not one good.", details)
        if whole and whole[0] == FAIL:
            return Result("panel-replies", FAIL, whole[1], details)
    if new is not None:
        if new["checked"] and new["match"] == 0:
            return Result("panel-replies", FAIL, f"{new['checked']} replies checked {new_since}, and not one good.", details)
        judged = _bad_replies(ctx, new, new_since, of_run=True)
        if judged and judged[0] == FAIL:
            more = ""
            if framed:
                ctx.state["replies_cleared_said"] = True
                more = f" The test frame after that: {rec['checked']} replies checked, {_bad_count(rec)} bad."
            elif _bad_count(rec) > _bad_count(new):
                older = "came before that reading, and the script cannot say whether before this run" if new.get("since_last_reading") else "are older than this run"
                more = f" In all the counters hold {_bad_count(rec)} bad replies {SINCE_START_UP}: the others {older}."
            return Result("panel-replies", FAIL, judged[1] + more, details)

    # 2. From before this run: old. A person judges it; the script names the count and the panel.
    if old is not None:
        old_since = SINCE_START_UP + (", before the script cleared the counters" if framed else "")
        judged = whole if old is rec else _bad_replies(ctx, old, old_since)
        old_text = judged[1] if judged and judged[0] == FAIL else ""
        if none_good if old is rec else (old["checked"] and old["match"] == 0 and not (new is not None and new["match"])):
            old_text = (f"{old['checked']} replies checked {since if old is rec else old_since}, and not one good. " + old_text).strip()
        if old_text:
            if framed:
                ctx.state["replies_cleared_said"] = True
                frame = sum_text if not adds_up else f"{rec['checked']} replies checked {since}, no bad reply from a panel."
                if no_start:
                    text = f"{frame} Before the test frame the counters held a count of unknown age, which the script has cleared: {old_text} {no_start}"
                else:
                    text = f"{frame} The counters held an older count, which the script has cleared: {old_text}"
                    if adds_up:
                        text += " No bad reply from a panel came in this run up to the end of the test frame: the count is old."
            elif no_start:
                text = old_text + " " + no_start
                if new is not None and adds_up:
                    text += f" No bad reply from a panel came {new_since} ({new['checked']} replies checked)."
            elif not adds_up:
                text = old_text + " " + sum_text + " So the script cannot say what came during this run."
            elif new["checked"]:
                text = old_text + f" No bad reply from a panel came in this run up to this check ({new['checked']} replies checked in {run_s:.0f} s): the count is old."
            else:
                text = old_text + " The count is old: it was there at the start of this run. No reply was checked in this run up to this check, so it does not show whether the fault is still there."
            if not framed:
                text = (text + " " + _test_frame_hint(ctx)).strip()
            return Result("panel-replies", CHECK, text, details)

    # 3. No bad reply, or the one case that is not a fault (see _bad_replies).
    if rec["checked"] == 0 and not whole and adds_up and not no_start and new is not None and new["checked"]:
        # the 32-bit count of checked replies wrapped to exactly 0 during the run
        return Result("panel-replies", PASS, f"{new['checked']} replies checked {new_since}, none bad.", details)
    if rec["checked"] == 0 and not whole:
        if not adds_up:
            return Result("panel-replies", CHECK, sum_text, details)
        if no_start:
            return Result("panel-replies", CHECK, "No reply has been checked since start-up or the last clear, so there is none to judge. " + no_start, details)
        return Result(
            "panel-replies",
            NOT_RUN,
            ("No reply has been checked since start-up or the last clear, so there is none to judge. " + _test_frame_hint(ctx)).strip(),
            details,
        )
    if no_start:
        # Without the first reading nothing shows that these counters were not cleared during the run.
        return Result("panel-replies", CHECK, (whole[1] if whole else sum_text if not adds_up else f"{rec['checked']} replies checked {since}, none bad.") + " " + no_start, details)
    if whole:
        return Result("panel-replies", PASS, whole[1], details)
    if not adds_up:
        # the firmware counts the replies of positions it knows to be empty among the checked ones
        return Result("panel-replies", CHECK, sum_text, details)
    return Result("panel-replies", PASS, f"{rec['checked']} replies checked {since}, none bad.", details)


def _displays_accepted(trace: list[dict]) -> int:
    """How many commands of a stretch of the trace started or changed a display and were
    accepted by the controller. (display_commands counts what was sent: a command that the
    controller refused, as Range limits sends on purpose, showed nothing.)"""
    n = 0
    for t in _commands_sent(trace, DISPLAY_OPCODES):
        if "error" in t:
            continue
        try:
            r = records.decode_response(bytes.fromhex(t.get("rx", "").split(" ...")[0]))
        except ValueError:
            continue
        if r and r["ok"]:
            n += 1
    return n


def _grew_while_off(ctx: Context, gained: dict | None, since: str) -> str:
    """The controller counts no reply while its reply check is off. Counters that grew between
    two readings that both say "off": the check was switched on and off again in between, by
    another program. A fault of the run (see Context.fault). '' when they did not grow."""
    if gained is None or not (gained["checked"] or gained["unchecked"]):
        return ""
    ctx.fault("the panel reply counters grew while the reply check reads off: another program is using this controller")
    return (
        f"The reply check is off at this reading and at the one before, and the counters grew {since}: {gained['checked']} replies checked, {gained['unchecked']} left unjudged. "
        "The controller counts nothing while the check is off, so another program switched it on and off again in that time."
    )


ARENA_IN_USE_FRAMES = "the controller counted panel replies while the script had shown nothing: frames are being sent, so the arena is in use"


def _foreign_frames(ctx: Context, gained: dict | None, since: str) -> str:
    """The controller counts a panel reply (judged or not) only when it sends a frame. Replies
    that were counted in a run in which the script has sent no command that makes the
    controller send frames (FRAME_OPCODES) belong to frames of another program: the arena is in
    use, a fault of the run (see Context.fault), whatever those replies were. Returns what to
    say, or '' when there is nothing of that kind. Not asked for counts that do not add up.

    Once the script has shown a display, a later stretch without a display command of its own
    is not judged here: the last frames of a display that just ended may be counted in it."""
    if gained is None or not (gained["checked"] or gained["unchecked"]) or _commands_sent(ctx.trace, FRAME_OPCODES):
        return ""
    ctx.fault(ARENA_IN_USE_FRAMES)
    counted = f"{gained['checked']} replies" + (f" (and left {gained['unchecked']} more unjudged)" if gained["unchecked"] else "")
    return f"The controller checked {counted} {since}, and the script has shown nothing in this run and sent no Stop. Frames were sent to the panels in that time: another program is using this arena."


def check_panel_replies_end(ctx: Context) -> Result:
    """Runs after every check but the two last ones, Digital IO roles at the end of the run
    and Controller health (RUN_LAST). Panel reply errors judged the counters
    up to its own last reading, and the display checks come after it. This reads the counters
    once more: what they gained since is of this run, so a bad reply in it is FAIL. The
    reading must continue the one before it, as every reading of the run.

    The reading it continues: the one after the test frame when the script cleared the
    counters; the answer to that clear when Panel reply errors took no reading after it (or
    one that does not fit itself); else the last reading of the chain that _replies_of_run
    keeps (and the one from the start).

    The counters give one total for that time. A PASS says that replies were checked and none
    was bad. It does not say that every display of the run was checked."""
    cid = "panel-replies-end"
    rec = ctx.read(records.decode_panel_reply_summary, m.get_panel_reply_stats(), "panel reply counters, at the end of the run")
    if rec is None:
        return Result(cid, FAIL, "The controller refused the reading of the reply counters at the end of the run, or its record does not decode. The replies of the checks after Panel reply errors are not judged.")
    all_bad = _bad_count(rec)
    held = f"The counters now hold {rec['checked']} checked replies {SINCE_START_UP}, {all_bad} of them bad."
    details = [
        ("Reply check", "on" if rec["check_on"] else "off"),
        (f"In all, {SINCE_START_UP}: replies checked", str(rec["checked"])),
        (f"In all, {SINCE_START_UP}: bad replies", str(all_bad)),
    ]
    clear = ctx.state.get("replies_clear")
    after_frame = ctx.state.get("replies_after_frame")
    gained, lost, since = None, "", ""
    if clear is not None and clear["done"] is not False:
        # The script sent a clear, so the readings before it are not continued.
        base = None
        if after_frame is not None:
            since = "after the test frame of Panel reply errors"
            gained, lost = _continues(ctx, after_frame, rec, "after the test frame")  # a reading that does not fit itself: (None, ""), see there
            base = after_frame
        if gained is None and not lost and clear["done"]:
            # No reading after the test frame that counts can be compared with. The answer to
            # the script's clear is one: all 0. (A test frame that was shown is in the time since.)
            since = "after the script cleared the counters in Panel reply errors"
            base = {"rec": clear["cleared"], "at": clear["at"], "trace": clear["trace"]}
            gained, lost = _continues(ctx, base, rec, "right after the script's clear")
        if base is None:
            return Result(
                cid,
                CHECK,
                "The script sent a clear of the counters in Panel reply errors and does not know whether it took effect, so this reading has no earlier one to continue. "
                f"{held} The script cannot say which of them came after Panel reply errors.",
                details,
            )
        if gained is not None:
            gained = dict(gained, seconds=time.monotonic() - base["at"], trace=base["trace"])
    else:
        gained, lost = _replies_of_run(ctx, rec, latest=True)
        if gained is not None:
            since = "after the last reading of the counters in Panel reply errors" if gained.get("since_last_reading") else "after the reading at the start of this run"
    if lost:
        return Result(cid, FAIL, f"{lost} {held}", details)
    misfit = _positions_problem(ctx, rec)
    if misfit:
        return Result(cid, FAIL, misfit, details)
    if not rec["check_on"]:
        # It was off at the reading before, too (a change is a fault of the run, above).
        grew = _grew_while_off(ctx, gained, since)
        if grew:
            return Result(cid, FAIL, grew, details)
        return Result(cid, NOT_RUN, "The reply check is switched off on this controller, so it checked no reply. See Panel reply errors.", details)
    if gained is None:
        why = ctx.state.get("replies_start_problem")
        return Result(
            cid,
            CHECK,
            "There is no earlier reading of the counters in this run that this one can be compared with" + (f" (the reading at the start: {why})" if why else "") + f". {held} The script cannot say which of them came during the run.",
            details,
        )
    since_s = f"{since} ({gained['seconds']:.0f} s)"
    stretch = ctx.trace[gained["trace"] :]
    shown, asked = _displays_accepted(stretch), display_commands(stretch)
    stored = gained["psram_empty"] + gained["psram_none"] + gained["psram_mismatch"]
    details[1:1] = [
        (f"Replies checked {since_s}", str(gained["checked"])),
        ("Good", str(gained["match"])),
        ("Empty", str(gained["empty"])),
        ("Missing", str(gained["none"])),
        ("Wrong", str(gained["mismatch"])),
        ("Bad after a frame from panel memory (PSRAM)", str(stored)),
        ("From positions known to be empty", str(gained["absent"])),
        ("Not judged", str(gained["unchecked"])),
        ("Display commands that the controller accepted in that time", f"{shown} of {asked} sent"),
    ]
    sums_ok = _adds_up(rec) and _adds_up(gained)
    judged = _bad_replies(ctx, gained, since_s, of_run=True)
    bad_text = judged[1] if judged and judged[0] == FAIL else ""
    # 1. Whose frames were these? Before any verdict about the panels, and whatever the replies were.
    foreign = _foreign_frames(ctx, gained, since_s) if sums_ok else ""
    if foreign:
        return Result(cid, FAIL, (bad_text + " " + foreign).strip(), details)
    # 2. A bad reply in that time is of this run.
    if bad_text:
        more = f" In all the counters hold {all_bad} bad replies {SINCE_START_UP}." if all_bad > _bad_count(gained) else ""
        return Result(cid, FAIL, f"{bad_text} They came during this run.{more}", details)
    # 3. Counts that do not add up are no base for the verdicts below.
    if not sums_ok:
        odd = rec if not _adds_up(rec) else gained
        what = "The counters do not add up" if odd is rec else f"What the counters gained {since} does not add up (the reading before this one does not fit this one)"
        return Result(
            cid,
            CHECK,
            f"{what}: {odd['checked']} replies checked, {odd['match']} good, {odd['absent']} from empty positions, {_bad_count(odd)} bad. So the script cannot say what came {since}.",
            details,
        )
    # 4. Replies that were counted while the controller accepted no display command of the
    # script: the last frames of a display that just ended, the dark frames of a Stop, or
    # somebody else's. Not a PASS.
    if (gained["checked"] or gained["unchecked"]) and not shown:
        return Result(
            cid,
            CHECK,
            f"The controller checked {gained['checked']} replies {since_s} (and left {gained['unchecked']} unjudged), and it accepted no display command of the script in that time ({asked} sent). The script cannot say whose frames these were.",
            details,
        )
    if gained["checked"] and gained["match"] == 0:
        return Result(cid, FAIL, f"{gained['checked']} replies checked {since_s}, and not one good.", details)
    if gained["checked"] == 0:
        if shown:
            return Result(cid, CHECK, f"The controller accepted {shown} display commands of the script {since_s} and checked no reply in that time. Frames were not sent, or their replies were not checked.", details)
        hint = "No check showed a display in that time." if ctx.answers.get("display") else "With --display the display checks run in that time, and this check judges their replies."
        return Result(cid, NOT_RUN, f"No reply was checked {since_s}, so there is none to judge. {hint}", details)
    return Result(cid, PASS, f"{gained['checked']} replies checked {since_s}, none bad.", details)


def check_panel_temperature(ctx: Context) -> Result:
    rec = ctx.read(records.decode_panel_tail_table, m.get_panel_tail(), "panel temperatures")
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
    "For the mode checks it selects Standard, sets the refresh rate to 200 per second for a moment, and selects Standard again. "
    "Stop also sets Analog Out to 0 V and the Digital IO outputs low. The script clears the panel reply counters. "
    "An output that is set to follow the display (Analog Out in frame-number mode, a Digital IO port that gives a pulse per frame) follows these displays too. "
    "No setting is stored. The controller keeps the range of the last all-on until it restarts."
)


# The commands that start or change a display: all-on, a streamed frame, a trial. And the
# commands after which the controller sends frames to the panels: those, and the two that end
# a display (Stop and all-off send dark frames).
DISPLAY_OPCODES = ("ff", "32", "08")
FRAME_OPCODES = DISPLAY_OPCODES + ("30", "00")


def _commands_sent(trace: list[dict], opcodes: tuple) -> list[dict]:
    """The requests of a stretch of the trace with one of these opcodes that were written."""
    return [t for t in trace if t.get("sent") is not False and t.get("tx", "").split()[:1] in ([o] for o in opcodes)]


def display_commands(trace: list[dict]) -> int:
    """How many commands of a run started or changed a display (all-on, a streamed frame, a
    trial). The report says what was shown, not only what was allowed."""
    return len(_commands_sent(trace, DISPLAY_OPCODES))
NO_SUPPLY = "The supply current could not be read (this board or firmware has no reading, or too few of its samples were fresh)."
DISPLAY_LEFT_ON = (
    "The script could not confirm that its own display stopped. THE ARENA MAY STILL SHOW LIGHT. "
    "Switch the arena's power off and on."
)
BRIGHTEST_ALL_ON_RANGE = 2  # a brighter all-on releases more load at once than a USB-C PD supply takes (bench, 2026-12-30)
TEST_FRAME_RANGE = records.RANGE_MAX  # the dimmest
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
    if ctx.state.get("outputs_left_on"):
        return Result(cid, NOT_RUN, OUTPUTS_LEFT_ON)
    if ctx.state.get("link_failed"):
        return Result(cid, NOT_RUN, f"The run was stopped earlier ({ctx.state['link_failed']}). Nothing more is shown.")
    if ctx.state.get("no_more_display"):
        return Result(cid, NOT_RUN, ctx.state["no_more_display"])
    if not ctx.has(records.FEATURE["range"]):
        return Result(cid, NOT_RUN, "This firmware does not list the brightness range (feature bit 14). Every display command of this script ends with a range, so nothing is shown.")
    if not (ctx.state.get("info") or {}).get("capability", 0) & records.CAP_HEALTH:
        return Result(cid, NOT_RUN, "This firmware has no health record, so a restart of the controller during a display could not be seen. Nothing is shown.")
    if not ctx.state.get("board_verified"):
        return Result(cid, NOT_RUN, "The board check did not pass (see Board id). Nothing is shown until the firmware is known to be the build for the board you named.")
    rec = ctx.state.get("mode")
    if rec is not None and rec["board_id"] in records.BOARDS_WITH_POWER_INPUT and not ctx.has(records.FEATURE["power_input"]):
        return Result(
            cid,
            NOT_RUN,
            f"The {rec['board_name']} has a USB-C power input, and this firmware does not list its record (feature bit 16). "
            "Without it a drop of the supply during a display could not be seen. Nothing is shown. Install the current controller firmware, then run again.",
        )
    if rec is None:
        return Result(cid, NOT_RUN, "The operating mode was not read, so the script does not know how the arena would show a frame.")
    if rec["custom"] or rec["mode"] != records.MODES[0]["value"]:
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


def _sample_window(ctx: Context, label: str, window_ms: int, usable=None) -> tuple[dict, list[dict]] | None:
    """(the newest record, the 1 ms samples of the last `window_ms` milliseconds). None when
    `usable(record)` says that the record does not hold what the caller needs."""

    def judge(r: dict) -> str:
        return "" if records.decode_analog_samples(r) else ("refused" if not r["ok"] else "does not decode")

    def samples(first: int | None, count: int) -> dict | None:
        r = ctx.ask(m.get_analog_samples(first, count), label, keep=13, judge=judge)
        rec = records.decode_analog_samples(r)
        if rec is None and r["ok"]:
            ctx.fault("the 1 ms samples do not decode")
            raise LinkError("the 1 ms samples do not decode")
        return rec

    head = samples(None, 1)
    if head is None or (usable and not usable(head)):
        return None
    end = head["next"]
    first = max(0, end - window_ms)
    values: list[dict] = []
    deadline = time.monotonic() + SUPPLY_READ_S
    while first < end and time.monotonic() < deadline:
        want = min(records.SAMPLES_MAX, end - first)
        rec = samples(first, want)
        if rec is None or rec["count"] == 0:
            break
        if rec["first"] < first or rec["count"] > want:
            # every page must start at or after the sample asked for, or this loop never ends
            ctx.fault("the 1 ms samples came back out of order")
            raise LinkError(f"the 1 ms samples came back out of order (asked from {first}, got {rec['count']} from {rec['first']})")
        values += rec["samples"]
        first = rec["first"] + rec["count"]
    return head, values


def _supply_ma(ctx: Context, what: str, window_ms: int = SUPPLY_WINDOW_MS) -> float | None:
    """The mean supply current of the last `window_ms` milliseconds, in mA. None when there is
    no reading: a board or firmware without one, or too few fresh samples in the window."""
    if not (ctx.has(records.FEATURE["ai_sampler"]) and ctx.has(records.FEATURE["modes"]) and ctx.has(records.FEATURE["power_input"])):
        return None  # 0x97 came with the modes (bit 15), on top of the sampler (bit 2); the supply needs bit 16
    got = _sample_window(ctx, f"supply current ({what})", window_ms, lambda head: head["supply_present"])
    values = [x["supply_ma"] for x in got[1] if not x["supply_held"]] if got is not None else []
    value = sum(values) / len(values) if len(values) >= window_ms // 4 else None  # fewer fresh values are not called a mean
    _note_draw(ctx, value, what)  # for Supply power: see _draw_verdict. A reading that could not be taken is noted too
    return value


def _draw_log(ctx: Context) -> list:
    """The supply currents the run measured and the power input records it read, in the
    order of the run: see _judge_draw."""
    return ctx.state.setdefault("draw_log", [])


def _note_draw(ctx: Context, value: float | None, what: str) -> None:
    """A supply current a display check measured, in mA; None when the reading could not be
    taken. It is rounded: a reading is compared as it is shown."""
    _draw_log(ctx).append({"reading": None if value is None else round(value), "what": what, "display_check": True})


def _note_power(ctx: Context, rec: dict, what: str) -> None:
    """Every power input record the run reads comes here. Its own current value goes into
    the log first: the firmware filters it over some 100 ms, so it belongs to the time
    before the record. Then what the supply allows from this record on."""
    log = _draw_log(ctx)
    if rec["current_fresh"]:
        log.append({"reading": round(rec["supply_ma"]), "what": f"the power input's own value, {what}", "display_check": False})
    log.append({"allows": _supply_allows(rec)})


def _allows_id(allows: dict | None) -> tuple | None:
    return (allows["kind"], allows["ma"], allows["mv"]) if allows else None


def _judge_draw(log: list) -> dict:
    """The log of one run, judged. It changes nothing and reads nothing.

    Each reading stands between two power input records: the last one before it and the
    next one after it (the last reading of a run has only the one before). When both allow
    the same, the reading is compared with that. When they differ, the contract changed
    around the reading and nobody knows which one held: the reading is `crossing` and is not
    compared. `over` is the compared reading that is furthest above what the supply allowed.
    `allowed` is what the supply allowed, in order, each change once. `missed` are the
    readings of the display checks that could not be taken."""
    power = [i for i, e in enumerate(log) if "allows" in e]
    out = {"peak": None, "over": None, "crossing": [], "missed": [], "allowed": [], "display_readings": 0}
    for i, e in enumerate(log):
        if "allows" in e:
            if not out["allowed"] or _allows_id(out["allowed"][-1]) != _allows_id(e["allows"]):
                out["allowed"].append(e["allows"])
            continue
        if e["reading"] is None:
            out["missed"].append(e["what"])
            continue
        out["display_readings"] += 1 if e["display_check"] else 0
        if out["peak"] is None or e["reading"] > out["peak"]["reading"]:
            out["peak"] = e
        around = [log[j]["allows"] for j in ([k for k in power if k < i][-1:] + [k for k in power if k > i][:1])]
        if not around:
            continue  # no power input record in this run
        if any(_allows_id(a) != _allows_id(around[0]) for a in around):
            out["crossing"].append(e)
            continue
        allows = around[0]
        if allows and e["reading"] > allows["ma"] and (out["over"] is None or e["reading"] - allows["ma"] > out["over"]["reading"] - out["over"]["allows"]["ma"]):
            out["over"] = dict(e, allows=allows)
    return out


def _dark_ma(ctx: Context) -> float | None:
    """The supply current of the dark arena, before a check shows anything. The check before
    may have ended its display a moment ago, and the mean reaches back SUPPLY_WINDOW_MS, so
    this waits first (bench, 2026-12-30: without the wait the dark value held the light of the
    check before)."""
    time.sleep(SETTLE_S)
    return _supply_ma(ctx, "dark")


class _Refused(Exception):
    """A frame of a sequence or a command of a kit check was refused: the check ends with
    this text."""


class _PowerHeld(_Refused):
    """The power input reported a fault between two display commands of one check: the next
    one was not sent, and the check ends with this text."""


def _show(ctx: Context, frame: m.Request, what: str) -> dict:
    """Send a command that starts or changes the script's own display (see Context.ask).

    A check can show more than one display (the steps of the range, a second trial, the
    frames of the banks). Before each one but the first the power input is read: what it
    counted at the display before must not be followed by another load."""
    if ctx.state.get("shows_in_check"):
        held = _power_step(ctx, f"before: {what}")
        if held:
            raise _PowerHeld(f"Before the next display of this check ({what}): {held} It was not shown.")
    ctx.state["shows_in_check"] = ctx.state.get("shows_in_check", 0) + 1
    return ctx.ask(frame, what, starts_display=True)


def _running_now(ctx: Context, what: str) -> bool:
    """Whether a display runs, from a fresh mode record (the record of the start of the run is
    left as it is)."""
    rec = ctx.read(records.decode_operating_mode, m.get_operating_mode(), f"operating mode ({what})")
    if rec is None:
        ctx.fault("the operating mode record does not decode, so it is not known whether a display runs")
        raise LinkError("the operating mode record does not decode")
    return rec["running"]


def _stop_display(ctx: Context) -> bool:
    """Stop, then the controller must say that no display runs. True when it does."""
    r = ctx.ask(m.stop_display(), "Stop")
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
    except Exception as e:
        # A fault of this script or of the library (a builder), or a command that was held
        # back. Stop is how every display is ended, so the run is not whole: on a real port
        # nothing more is shown or driven. The Stop below was built at the start of the run.
        ctx.fault(f"Stop: the script failed ({type(e).__name__}: {e})")
    ctx.last_stop()  # sends nothing when the display is known to be off


def _guard_start(ctx: Context) -> tuple:
    """The controller's up-time and its power input, before a display. Raises LinkError when
    the up-time cannot be read: then nothing is shown."""
    ctx.state.pop("stop_problem", None)  # of an earlier check
    ctx.state["shows_in_check"] = 0  # see _show
    fault_before = ctx.state.get("link_failed")
    up = _uptime_ms(ctx)
    if ctx.state.get("link_failed") and not fault_before:
        # The health record just stopped the run (a display of another program). Nothing more
        # is asked: the caller says that the run was stopped and that the script changed
        # nothing. A request now would be held back, and the check would end with those words.
        return up, None
    power = _power_now(ctx, "before the display")
    _power_between(ctx, power, "since the reading before it (after the display before, or at a step of it)")
    return up, power


def _supply_not_ready(ctx: Context, start: tuple) -> str:
    """Why nothing is shown now, from the power input before the display; '' when it is good."""
    if not ctx.has(records.FEATURE["power_input"]):
        return ""
    power = start[1]
    not_good = not power or not power["chip"] or not power["power_good"]
    # A fault of the controller's own power input comes first, also when the supply is not
    # good in the same reading: it is not a supply that is off for now. No later check
    # tries again, also when the next reading looks good, and Supply power fails for it.
    # (Whatever the other flags of the record say: a record that is damaged in two places
    # is not trusted more than one that is damaged in one.)
    fault = (_power_record_fault(power) or _power_counts_full(power)) if power else ""
    if fault:
        if not power["chip"]:
            fault += " The record also says that the USB-C chip did not answer at start-up."
        if not power["power_good"]:
            fault += " Power is not good either."
        ctx.state.setdefault("power_fault_seen", f"Before a display: {fault} No display was shown after that.")
        _no_more_display(ctx, f"{fault} (See Supply power.)")
        return ctx.state["no_more_display"]
    if not_good:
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
    except Exception as e:
        # a fault of this script or of the library: what the display did to the controller
        # and its supply is not known, and the next reading would be a new starting point
        _no_more_display(ctx, "The controller could not be checked after a display.")
        return f"The controller could not be checked after the display ({type(e).__name__}: {e}), so a restart or a supply fault is not ruled out."
    if _restarted(start[0], up1):
        ctx.state["restarted"] = True  # the ports are as after a start, not as the script left them
        _no_more_display(ctx, "The controller restarted during a display.")
        return "The controller restarted during this check (its up-time went back). The supply did not hold the display, or the release of its load."
    problem = _power_problem(ctx, start[1], power1)
    if problem:
        _no_more_display(ctx, "The power input reported a fault, or could not be read, during a display.")
    return problem


def _guard_unwound(ctx: Context, start: tuple) -> None:
    """_guard_end for a check that ends by an exception (a command that was held back, a
    fault of the script). The runner makes the result of such a check; what happened to the
    controller or its supply while the display was shown must still keep the later checks
    from showing light, and the runner adds it to the result ("unwound_problem"). When even
    that cannot be judged, nothing more is shown. Never raises."""
    try:
        problem = _guard_end(ctx, start)
    except Exception as e:
        problem = f"The controller could not be checked after the display ({type(e).__name__}: {e}), so a restart or a supply fault is not ruled out."
        _no_more_display(ctx, "The controller could not be checked after a display.")
    if problem:
        ctx.state["unwound_problem"] = problem


def _shown(ctx: Context, cid: str, body) -> Result:
    """Run the part of a check that shows light. Whatever happens in it, the display is
    stopped after it; a display that could not be stopped fails the check. So does a restart
    of the controller or a fault of its supply while the display was shown."""
    fault_at_entry = ctx.state.get("link_failed")
    start = _guard_start(ctx)
    if ctx.state.get("link_failed") and not fault_at_entry:
        # for one, a display of another program, seen in the health record: nothing of this
        # check is sent, and nothing is the script's to stop, to turn off or to set back
        return Result(cid, FAIL, f"The run was stopped before this check showed anything ({ctx.state['link_failed']}). The script changed nothing.")
    if ctx.state.get("no_more_display"):
        return Result(cid, NOT_RUN, ctx.state["no_more_display"])  # a restart, seen by the up-time just read
    not_ready = _supply_not_ready(ctx, start)
    if not_ready:
        return Result(cid, NOT_RUN, not_ready)
    fault_before = ctx.state.get("link_failed")
    try:
        res = body()
    except _PowerHeld as e:
        res = Result(cid, FAIL, str(e))  # the display is stopped below, as after every body
    except BaseException as e:
        _end_display(ctx)
        if isinstance(e, Exception):
            _guard_unwound(ctx, start)
        raise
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
    if not ctx.has(records.FEATURE["power_input"]):
        return None
    rec = ctx.read(records.decode_power_input, m.get_power_input(), f"power input ({what})")
    if rec is not None:
        _note_power(ctx, rec, what)
    return rec


def _power_between(ctx: Context, rec: dict | None, since: str) -> str:
    """The watch of the power input over the whole run. Every record the run reads outside
    the two readings of one display comes here: before a display, before each brighter step
    of a display, and at Supply power. It is compared with the record the run read last. An
    event the power input counted between the two (a power-good drop, a hard reset, errors
    on the bus to the USB-C chip) happened while no check compared: it keeps every later
    check from showing light, and Supply power fails for it. '' when nothing was counted."""
    if rec is None:
        return ""
    last, ctx.state["power_last"] = ctx.state.get("power_last"), rec
    if last is None or ctx.state.get("restarted"):
        return ""  # the first record of the run; or counts of another start of the controller
    events = []
    if rec["power_good_drops"] != last["power_good_drops"]:
        events.append("a power-good drop (the supply dropped out)")
    if rec["hard_resets"] != last["hard_resets"]:
        events.append("a hard reset of the USB-C supply")
    if rec["i2c_errors"] > last["i2c_errors"]:
        least = "at least " if rec["i2c_errors"] >= records.I2C_ERRORS_FULL else ""
        events.append(f"{least}{rec['i2c_errors'] - last['i2c_errors']} errors on the bus to the USB-C chip, so a reset of the supply is not ruled out")
    elif rec["i2c_errors"] < last["i2c_errors"]:
        events.append("a count of errors on the bus to the USB-C chip that went back")
    if not events:
        return ""
    text = f"The power input counted {' and '.join(events)} {since}."
    ctx.state.setdefault("power_fault_seen", f"{text} No display was shown after that.")
    _no_more_display(ctx, f"{text} (See Supply power.)")
    return text


def _power_problem(ctx: Context, before: dict | None, after: dict | None) -> str:
    """What the power input says went wrong between the two readings of one display; ''
    when nothing did. On a board with a power input both readings are needed: a missing one
    is not a pass. Every fault found is kept for Supply power, which fails for it at the
    end of the run also when its own reading is good again; the first one is the text of
    the check, and the others follow it."""
    if not ctx.has(records.FEATURE["power_input"]):
        return ""
    if after:
        ctx.state["power_last"] = after  # the watch of the whole run goes on from here
    if not before or not after:
        problems = ["The power input could not be read before and after the display, so a drop of the supply is not ruled out."]
    else:
        problems = _power_problems(before, after)
    if not problems:
        return ""
    ctx.state.setdefault("power_fault_seen", f"At a display: {' '.join(problems)} No display was shown after that.")
    return problems[0] + (" Also: " + " ".join(problems[1:]) if len(problems) > 1 else "")


def _power_problems(before: dict, after: dict) -> list[str]:
    """Every fault between the two readings of one display, the plainest first."""
    problems = []
    if not after["chip"]:
        problems.append("The power input chip did not answer after the display, so a drop of the supply is not ruled out.")
    if not after["power_good"]:
        problems.append("The power input reports that the supply is not good after the display ended.")
    if after["power_good_drops"] != before["power_good_drops"]:
        problems.append("The supply dropped out during this check (the power input counted a power-good drop).")
    if after["hard_resets"] != before["hard_resets"]:
        problems.append("The USB-C supply was reset during this check (the power input counted a hard reset).")
    # The controller hears of a reset of the supply through its USB-C chip. When the record
    # after the display cannot be trusted, or the bus to the chip had errors during the
    # display, a reset is not ruled out. The counts stop at their limits: a display is not
    # started on a full count (see _supply_not_ready), so a count that is the same before
    # and after says that nothing was counted.
    fault = _power_record_fault(after)
    if fault:
        problems.append(f"After the display: {fault} So a reset of the supply is not ruled out.")
    elif after["i2c_errors"] > before["i2c_errors"]:
        least = "at least " if after["i2c_errors"] >= records.I2C_ERRORS_FULL else ""
        problems.append(f"The controller counted {least}{after['i2c_errors'] - before['i2c_errors']} errors on the bus to the USB-C chip of its power input during this check, so a reset of the supply is not ruled out.")
    elif after["i2c_errors"] < before["i2c_errors"]:
        problems.append("The count of errors on the bus to the USB-C chip of the power input went back during this check, so a loss of contact with the chip could not be seen.")
    return problems


def _power_held(ctx: Context, text: str) -> str:
    """A fault of the power input seen at one reading between two displays of one check. It
    is kept for the whole run, also when the next reading is good again: no later check
    shows light, and Supply power fails for it. Returns `text`."""
    ctx.state.setdefault("power_fault_seen", f"Between two displays of one check: {text} No display was shown after that.")
    _no_more_display(ctx, f"{text} (See Supply power.)")
    return text


def _power_step(ctx: Context, what: str) -> str:
    """Inside a check that shows more than one display: the power input before the next
    one (see _show). '' when it is as good as at the display before; else why the next one
    is not shown. Whatever is found here keeps every later check from showing light."""
    if not ctx.has(records.FEATURE["power_input"]):
        return ""
    rec = _power_now(ctx, what)
    if rec is None:
        return _power_held(ctx, "The power input could not be read while a display of this check was on, so a drop of the supply is not ruled out.")
    counted = _power_between(ctx, rec, "since the display before, in the same check")
    if counted:
        return counted
    fault = _power_record_fault(rec) or _power_counts_full(rec)
    if fault:
        return _power_held(ctx, fault)
    if not rec["chip"]:
        return _power_held(ctx, "The power input chip did not answer while a display of this check was on, so a drop of the supply is not ruled out.")
    if not rec["power_good"]:
        return _power_held(ctx, "The power input reports that the supply is not good while a display of this check is on.")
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
    payload = patfile.stream_payload(files[name], frame_index, positions)
    return _show(ctx, m.stream_frame(payload), what)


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
        r = _show(ctx, m.all_on(rng), f"all-on at range {rng}")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused all-on at range {rng} ({_refused(r)}).")
        time.sleep(SETTLE_S)
        lit = _supply_ma(ctx, "all-on")
        running = _running_now(ctx, "all-on")
        seen = _look(ctx, "Look at the arena. Is every panel lit? (A single dark LED is for the LED scan, not for this question.)") if running else None
        r = ctx.ask(m.all_off(), "all-off")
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


def check_range(ctx: Context) -> Result:
    cid = "range"
    no = _no_display(ctx, cid)
    if no:
        return no
    steps = list(range(records.RANGE_MAX, BRIGHTEST_ALL_ON_RANGE - 1, -1))  # 6, 5, 4, 3, 2

    def body() -> Result:
        dark = _dark_ma(ctx)
        if dark is None:
            return Result(cid, NOT_RUN, NO_SUPPLY + " The light sensor part of this check is not built yet, so there is nothing to judge.")
        values: list[float] = []
        for rng in steps:
            # Each step is a larger load than the one before. What the power input counted
            # at the last step must not be followed by a brighter one: _show reads it.
            r = _show(ctx, m.all_on(rng), f"all-on at range {rng}")
            if not r["ok"]:
                return Result(cid, FAIL, f"The controller refused all-on at range {rng} ({_refused(r)}).")
            time.sleep(SETTLE_S)
            value = _supply_ma(ctx, f"range {rng}")
            if value is None:
                return Result(cid, FAIL, f"The supply current could not be read at range {rng}.")
            values.append(value)
        rec = ctx.read(records.decode_operating_mode, m.get_operating_mode(), "operating mode (all-on)")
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
    if rows < driven or (rows > driven and not ctx.has(records.FEATURE["larger_pattern"])):
        return Result(cid, NOT_RUN, f"The test pattern is made for {rows} rows, and this controller drives {driven}. This firmware plays a pattern only when its rows are the rows the controller drives" + (", or more." if ctx.has(records.FEATURE["larger_pattern"]) else "."))

    def body() -> Result:
        r = _show(ctx, m.trial_params(m.TrialMode.OPEN_LOOP, index, frame_rate=PLAY_RATE, duration=PLAY_S), f"play pattern {index} at {PLAY_RATE} frames per second for {PLAY_S:.0f} s")
        t0 = time.monotonic()
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused to play {FILE_RAMP} ({_refused(r)}).")
        if ctx.person:
            ctx.say(f"Look at the arena now: a ramp of gray levels moves for {PLAY_S:.0f} s.")
        reads: list[tuple[float, int]] = []
        counts: set[int] = set()
        while time.monotonic() - t0 < PLAY_WATCH_S:
            reply = ctx.ask(m.get_frame_position(), "frame position", keep=6)
            pos = records.decode_frame_position(reply)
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
        r = _show(ctx, m.trial_params(m.TrialMode.OPEN_LOOP, index, frame_rate=PLAY_RATE, duration=STOPPED_TRIAL_S), f"play the pattern for {STOPPED_TRIAL_S:g} s (stopped after {STOPPED_TRIAL_S / 4:g} s)")
        t1 = time.monotonic()
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused the second trial ({_refused(r)}).", details)
        time.sleep(STOPPED_TRIAL_S / 4)
        r = ctx.ask(m.stop_display(), "Stop (during the trial)")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused Stop during a trial ({_refused(r)}).", details)
        r = _show(ctx, m.all_on(TEST_FRAME_RANGE), f"all-on at range {TEST_FRAME_RANGE}")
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
    rec = ctx.read(records.decode_panel_reply_summary, m.get_panel_reply_stats(), "panel reply counters, before the test frame")
    if rec is None:
        ctx.state["replies_frame_skipped"] = "The controller refused the reading of the counters before it."
        return ""  # the caller reads again
    gained, lost = _replies_of_run(ctx, rec)  # before anything else, and whatever the state of the check
    if not lost and not rec["check_on"]:
        return ""  # the caller reads again and says why
    unfit = "" if lost else _reading_problem(ctx, rec)
    if unfit:
        return unfit + " The script cleared nothing and showed no test frame."
    if not lost and (gained is None or _adds_up(gained)):
        # Replies that were counted before the script showed anything: somebody else's frames.
        foreign = _foreign_frames(ctx, gained, "during this run, before the test frame")
        if foreign:
            bad = _bad_replies(ctx, gained, "during this run, before the test frame", of_run=True)
            return ((bad[1] + " ") if bad and bad[0] == FAIL else "") + foreign + " The script cleared nothing and showed no test frame."
    if lost:
        # Somebody else uses this controller, or it restarted (a fault of the run: see
        # Context.fault). Nothing is cleared and no light is shown.
        return f"{lost} The script cleared nothing and showed no test frame. The counters now hold {rec['checked']} checked replies, {_bad_count(rec)} of them bad."
    fault_at_entry = ctx.state.get("link_failed")
    start = _guard_start(ctx)
    if ctx.state.get("link_failed") and not fault_at_entry:
        return f"The run was stopped before the test frame was shown ({ctx.state['link_failed']}). The script changed nothing."
    if ctx.state.get("no_more_display"):
        return ctx.state["no_more_display"]  # a restart, seen by the up-time just read: nothing is cleared or shown
    not_ready = _supply_not_ready(ctx, start)
    if not_ready:
        ctx.state["replies_frame_skipped"] = not_ready
        return ""
    problem = None
    clear, frame = m.set_panel_reply_check(True, clear=True), m.all_on(TEST_FRAME_RANGE)  # both before the counters are cleared
    # What the clear takes away: Panel reply errors still judges it. "done": None while it is
    # not known whether the clear took effect, False when it did not, True when it did.
    before_clear = ctx.state["replies_before_clear"] = {"rec": rec, "done": None}
    ctx.state["replies_clear"] = before_clear  # for the rest of the run (check_panel_replies_end)
    asked = False
    try:
        r = ctx.ask(clear, "clear the panel reply counters")
        asked = True
        cleared = records.decode_panel_reply_summary(r)  # the reply to the clear is the summary after it
        ctx.state["replies_clear_at"] = time.monotonic()
        before_clear.update(cleared=cleared, at=ctx.state["replies_clear_at"], trace=len(ctx.trace))
        # The answer must say what was asked for: the check on, the same positions, every count 0.
        # One that does not (or does not decode) leaves it open whether the counters were cleared.
        fits = cleared is not None and cleared["check_on"] and cleared["panels"] == rec["panels"] and len(cleared["bad_per_panel"]) == len(rec["bad_per_panel"])
        empty = cleared is not None and not any(cleared[k] for k in (*REPLY_COUNTS, "unchecked")) and not any(cleared["bad_per_panel"])
        before_clear["done"] = False if not r["ok"] else (True if fits and empty else None)
        if not r["ok"]:
            problem = f"The controller refused to clear the reply counters ({_refused(r)})."
        elif cleared is None:
            ctx.fault("clear of the panel reply counters: the reply does not decode")  # as Context.read does
            problem = "The controller took the clear of the reply counters, and its reply does not decode."
        elif not fits:
            # before the counts: whatever they are, this is not the controller state the script set
            ctx.fault("the answer to the clear of the panel reply counters is not for what was asked: the check is off, or the positions changed")
            problem = "The controller took the clear of the reply counters, and its answer does not fit what the script asked for: the reply check is off, or the counters are for another number of positions. No test frame was shown."
        elif cleared["checked"]:
            # counters that were not cleared would be judged as the replies of the test frame
            ctx.fault("the panel reply counters still count right after the script's clear: frames are being sent, so the arena is in use")
            problem = f"The controller took the clear of the reply counters, and its counters still read {cleared['checked']} checked replies. No test frame was shown."
        elif not empty:
            ctx.fault("the panel reply counters still hold counts right after the script's clear: frames are being sent, so the arena is in use")
            problem = f"The controller took the clear of the reply counters, and its counters still hold counts ({_bad_count(cleared)} bad replies, {cleared['unchecked']} replies not judged). No test frame was shown."
        else:
            r = _show(ctx, frame, f"test frame: all-on at range {TEST_FRAME_RANGE}")
            if r["ok"]:
                time.sleep(TEST_FRAME_S)
            else:
                problem = f"The controller refused the test frame, all-on at range {TEST_FRAME_RANGE} ({_refused(r)})."
    except BaseException as e:  # as _shown: the display is ended, and the supply is still judged
        if isinstance(e, NotSent) and not asked:
            before_clear["done"] = False  # the clear never left this computer
        _end_display(ctx)
        if isinstance(e, Exception):
            _guard_unwound(ctx, start)
        raise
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
    first = ctx.read(records.decode_metronome, m.get_metronome(), "metronome counters")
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
    rec = ctx.read(records.decode_metronome, m.get_metronome(), "metronome counters, second reading")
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


def _power_record_fault(rec: dict) -> str:
    """What makes a power input record one that says nothing sure about the supply; '' when
    nothing does. One rule for the check "Supply power" and for the readings before and
    after a display. The firmware gives the contract flag and the "Power Delivery on" flag
    from its one state, so a record in which they do not fit the state was not read right."""
    state = rec["pd_state"]
    if state == records.PD_STATE_BUS_ERROR:
        return f"The controller cannot talk to the USB-C chip of the power input (bus error, {rec['i2c_errors']} errors so far)."
    if not 0 <= state < len(records.PD_STATE_NAMES):
        return f"The power input record names a state that this script does not know ({state})."
    if rec["contract"] != (state == records.PD_STATE_CONTRACT) or rec["pd_on"] != (state != records.PD_STATE_OFF):
        return f"The power input record contradicts itself: contract {'yes' if rec['contract'] else 'no'}, Power Delivery {'on' if rec['pd_on'] else 'off'}, state \"{rec['pd_state_name']}\"."
    if rec["contract"] and not (rec["contract_mv"] and rec["contract_ma"]):
        return f"The controller reports a USB-C contract of {rec['contract_mv']} mV and {rec['contract_ma']} mA. That is not a contract."
    return ""


def _power_counts_full(rec: dict) -> str:
    """A count of the power input that is at its limit hides the next event; '' when none is."""
    full = [
        name
        for name, key, limit in (
            ("errors on the bus to the USB-C chip", "i2c_errors", records.I2C_ERRORS_FULL),
            ("power-good drops", "power_good_drops", records.POWER_EVENTS_FULL),
            ("hard resets", "hard_resets", records.POWER_EVENTS_FULL),
        )
        if rec[key] >= limit
    ]
    return f"The power input's count of {' and of '.join(full)} is full, so one more during a display could not be seen." if full else ""


def _advertised_text(rec: dict) -> str:
    """What the supply advertises without a contract, as a sentence. The controller reads it
    through its USB-C chip and keeps the last value when a read fails: after errors on the
    bus to the chip the value is given as one that may be old."""
    level = rec["type_c_current"]
    if level == 0:
        text = "The controller reads no advertised current from the supply."
    elif 0 < level < len(records.TYPE_C_CURRENT_TEXT):
        text = f"The supply advertises {records.TYPE_C_CURRENT_TEXT[level]} at 5 V."
    else:
        text = f"The controller does not say what the supply advertises (level {level})."
    if rec["i2c_errors"]:
        text += f" That reading may be old: the bus to the USB-C chip had {rec['i2c_errors']} errors since the controller started."
    return text


def _no_contract_text(rec: dict) -> str:
    """The summary of "Supply power" when there is no contract. It says what the record
    shows: what the supply advertises, whether Power Delivery is on, how many messages came.
    It names no cause that the record does not show. The count of messages is since the
    controller started, so it says nothing about the last attempt alone.

    When Power Delivery is off, the controller names no CC line and reads no advertised
    current, and the bus to its USB-C chip had no error, it sees no supply on a CC line of
    the jack while power is good. A USB-C cable has one CC wire, and which CC contact of the
    jack it meets depends on which way round the plug is in. So the next test is to turn the
    plug over, after the run. (Bench 10-10 v2, 2026-12-31: one way round no supply on CC in
    14 of 14 starts, the other way a contract in 6 of 6. The plug was not turned back, so a
    fault of one CC contact is likely and not shown: the text says "points to".) With Power
    Delivery on the firmware reads only the line it chose, and after bus errors the reading
    may be old: then the record does not show that no line sees a supply, and nothing about
    the plug is said."""
    again = "switch the arena's power off and on and run again; report it with the bringup.json if it stays."
    none_read = rec["type_c_current"] == 0
    unseen = none_read and rec["cc_line"] == 0 and not rec["pd_on"] and not rec["i2c_errors"]
    flip = ""
    if unseen:
        flip = (
            " Power is good, and the controller sees no supply on a CC line of the USB-C jack. "
            "After this run has finished, switch the arena off, turn the USB-C plug over at the arena, switch it on and run again: the cable's one CC wire then meets the jack's other CC contact. "
            "If there is a contract that way, and none when the plug is turned back, that points to a CC contact of the jack or of the plug: check the jack."
        )
    count = rec["messages_received"]
    least = "at least " if count >= records.MESSAGES_FULL else ""  # the firmware's count stops there
    got = "no Power Delivery message" if count == 0 else f"{least}{count} Power Delivery message{'s' if count != 1 else ''}"
    if rec["pd_on"]:
        state = f"Power Delivery is on and there is no contract (state: {rec['pd_state_name']}; the controller has received {got} since it started). Run again in a minute. If there is still none, {again}"
    elif count == 0 and unseen:
        # not "normal for a supply without Power Delivery": such a supply still shows on a CC line
        state = "Power Delivery is off, and the controller has received no Power Delivery message since it started. If turning the plug over changes nothing, try another cable and supply; report it with the bringup.json if it stays."
    elif count == 0 and none_read:
        # no advertised current, and the record does not show that no line sees a supply: no word on the plug, and none on a supply without Power Delivery
        state = f"Power Delivery is off, and the controller has received no Power Delivery message since it started. For a contract, {again}"
    elif count == 0:
        state = (
            "Power Delivery is off, and the controller has received no Power Delivery message since it started. "
            f"That is normal for a supply that does not speak Power Delivery. If this supply does speak it, {again}"
        )
    else:
        state = f"Power Delivery is off. The controller has received {got} since it started. For a contract, {again}"
    return f"No USB-C contract. {_advertised_text(rec)}{flip} {state}"


DEFAULT_USB_MAX_MA = 900  # the most "the default USB current" can be: a USB 3 port. A USB 2 port gives 500 mA, and a port may give less
CONTRACT_MAX_MA = 5000  # the most a USB-C cable carries: a contract above it is not one
DRAW_ADVICE = " The reading is not calibrated: check the current with a USB-C meter. If it holds, the arena needs a supply and cable that allow more current (USB-C gives 5 A at most), or a dimmer display."


def _supply_allows(rec: dict) -> dict | None:
    """How much current the supply lets the arena draw: `ma`, `mv`, `words`, `kind`
    ("contract", "advertised", "default"). It is the contract's current, or without a
    contract the current the supply advertises on its CC line. "The default USB current" is
    not one number: 500 mA from a USB 2 port, 900 mA from a USB 3 port, less from a port
    that has not agreed to it, and the controller cannot tell. `ma` is then the 900 mA, the
    most it can be, and _draw_verdict does not judge a draw below it.

    None when the record does not show it: no advertised current, a level the script does
    not know, an advertised current that may be old (errors on the bus to the USB-C chip;
    the contract is not read through that value), a contract current that cannot be one
    (0, or more than a USB-C cable carries)."""
    if rec["contract"]:
        ma = rec["contract_ma"]
        return {"ma": ma, "mv": rec["contract_mv"], "words": f"the contract's {ma / 1000:.2f} A at {rec['contract_mv'] / 1000:.1f} V", "kind": "contract"} if 0 < ma <= CONTRACT_MAX_MA else None
    if rec["i2c_errors"]:
        return None
    return {
        1: {"ma": DEFAULT_USB_MAX_MA, "mv": 5000, "words": "the 900 mA that the default USB current gives at most", "kind": "default"},
        2: {"ma": 1500, "mv": 5000, "words": "the 1.5 A the supply advertises", "kind": "advertised"},
        3: {"ma": 3000, "mv": 5000, "words": "the 3 A the supply advertises", "kind": "advertised"},
    }.get(rec["type_c_current"])


def _allowed_text(allowed: list) -> str:
    """What the supply allowed during the run, each change once; a long list is cut."""
    words = [a["words"] if a else "not known" for a in allowed]
    if len(words) > 4:
        words = words[:2] + [f"{len(words) - 3} more changes"] + words[-1:]
    return ", then ".join(words)


def _draw_verdict(ctx: Context, rec: dict) -> tuple[str, str, list]:
    """The supply currents the run measured, against what the supply allowed: a sentence for
    the summary of "Supply power", a verdict ("inside", "above", "not judged", "not
    compared"), and rows for the details. It limits nothing: the display checks show what
    they show (all LEDs on at range 2 at the brightest), and this says afterwards whether
    the supply was one for it. Only "inside" lets Supply power pass.

    The readings are of two kinds. A display check takes the mean of the 1 ms samples of the
    last SUPPLY_WINDOW_MS (fewer when some samples were not fresh): dark, at a frame, at each
    range. And every power input record the run reads carries the power input's own filtered
    value: before and after a display, before each further step, and at Supply power. Both
    are the arena's own monitor, not calibrated, and both hide a short peak: above what the
    supply allowed is CHECK with both numbers, not FAIL.

    _judge_draw compares each reading with what the supply allowed around it. The draw is
    "not judged" when what the supply allows changed during the run (a change between two
    records is not seen), when a reading of a display check could not be taken (the highest
    reading may then not be the highest draw), and on the default USB current up to 900 mA.

    Not in it: a check that shows light and takes no reading (a pattern that plays, the long
    run), and any check that the catalog runs after Supply power."""
    _note_power(ctx, rec, "at Supply power")
    j = _judge_draw(_draw_log(ctx))
    peak, over, allowed, missed = j["peak"], j["over"], j["allowed"], j["missed"]
    allows = allowed[-1]
    none_by_display = "" if j["display_readings"] else "; no display check measured the supply current"
    rows = [
        ("Highest supply current measured in this run", f"{peak['reading']} mA ({peak['what']}{none_by_display}; not calibrated)" if peak else "none measured"),
        ("What the supply allows", f"changed during this run: {_allowed_text(allowed)}" if len(allowed) > 1 else f"{allows['ma']} mA: {allows['words']}" if allows else "not known"),
    ]
    if over and over["what"] != (peak or {}).get("what"):
        rows.append(("A reading above what the supply allowed", f"{over['reading']} mA ({over['what']}): more than {over['allows']['words']}"))
    if missed:
        rows.append(("Readings of the display checks that could not be taken", f"{len(missed)}: {', '.join(missed[:4])}{' and more' if len(missed) > 4 else ''}"))

    def out(text: str, verdict: str) -> tuple[str, str, list]:
        return text, verdict, rows + [("The draw against what the supply allows", verdict)]

    lost = f" {len(missed)} reading{'s' if len(missed) != 1 else ''} of the display checks could not be taken ({', '.join(missed[:4])}{' and more' if len(missed) > 4 else ''})" if missed else ""
    if peak is None:
        return out(f" The draw of the arena is not compared with what the supply allows: no supply current was measured.{lost + '.' if lost else ''}", "not compared")
    said = f"The highest supply current this run measured is {peak['reading']} mA ({peak['what']}{none_by_display})"
    if over:
        if (over["reading"], over["what"]) == (peak["reading"], peak["what"]):
            text = f" {said}: MORE than {over['allows']['words']}."
        else:
            text = f" {said}. Another reading ({over['what']}) was {over['reading']} mA: MORE than {over['allows']['words']}, which is what the supply allowed then."
        return out(text + DRAW_ADVICE, "above")
    if len(allowed) > 1:
        return out(
            f" {said}. What the supply allows changed during this run ({_allowed_text(allowed)}), so the draw is not judged: "
            "no reading was above what the supply allowed around it, where the records showed that, and a change between two records is not seen.",
            "not judged",
        )
    if allows is None:
        return out(f" {said}. It is not compared with what the supply allows: the record does not show that.", "not compared")
    if allows["kind"] == "default":
        return out(
            f" {said}. The supply advertises only the default USB current: 500 mA from a USB 2 port, 900 mA from a USB 3 port at most, and the controller cannot tell what this port gives. "
            "So the draw is not judged. A USB-C supply and cable that make a contract leave no doubt.",
            "not judged",
        )
    if missed:
        return out(f" {said}.{lost}, so the highest reading may not be the highest draw: the draw is not judged against {allows['words']}.", "not judged")
    return out(f" {said}: inside {allows['words']}.", "inside")


def check_power_input(ctx: Context) -> Result:
    rec = ctx.read(records.decode_power_input, m.get_power_input(), "power input")
    if rec is None:
        return Result("power-input", FAIL, "The power input record does not decode.")
    ctx.state["power"] = rec
    draw, verdict, draw_rows = _draw_verdict(ctx, rec)
    also = draw if verdict == "above" else ""  # said with a FAIL too: it may be why the supply dropped out
    details = [
        ("USB-C state", rec["pd_state_name"]),
        ("Contract", f"{rec['contract_mv'] / 1000:.1f} V, {rec['contract_ma'] / 1000:.2f} A" if rec["contract"] else "none"),
        ("Power good", "yes" if rec["power_good"] else "no"),
        ("Power-good drops since start-up", str(rec["power_good_drops"])),
        ("Supply current now", f"{rec['supply_ma']} mA (not calibrated)" if rec["current_fresh"] else "no current reading"),
        *draw_rows,
        ("Offers of the supply", str(len(rec["sources"]))),
        ("Supply advertises without a contract", records.type_c_current_text(rec["type_c_current"]) + " (as last read)"),
        ("Power Delivery messages since start-up", str(rec["messages_received"])),
        ("Errors on the bus to the USB-C chip", str(rec["i2c_errors"])),
    ]
    if not rec["chip"]:
        return Result("power-input", FAIL, "The USB-C chip of the power input does not answer." + also, details)
    if not rec["power_good"]:
        return Result("power-input", FAIL, "Power is not good at the power input." + also, details)
    if rec["power_good_drops"]:
        return Result("power-input", FAIL, f"Power good went low {rec['power_good_drops']} times since start-up. The supply may have shut off under load.{also}", details)
    fault = _power_record_fault(rec)
    if fault:
        # In the bus error state the firmware clears "Power Delivery on" and keeps the last
        # Type-C level it read: neither says anything about the supply now.
        advice = "What the supply offers cannot be read. Switch the arena's power off and on and run again; report it with the bringup.json if it stays." if rec["pd_state"] == records.PD_STATE_BUS_ERROR else "Run again; report it with the bringup.json if it stays."
        return Result("power-input", FAIL, f"{fault} {advice}{also}", details)
    _power_between(ctx, rec, "since the last display")
    seen = ctx.state.get("power_fault_seen")
    if seen:
        # A display check found this, or the power input counted it between two displays or
        # after the last one. The checks after it are NOT RUN, so the fault must fail here,
        # also when the record is good now.
        return Result("power-input", FAIL, f"Earlier in this run. {seen} Switch the arena's power off and on and run again; report it with the bringup.json if it stays.{also}", details)
    now = f" The arena draws {rec['supply_ma']} mA now." if rec["current_fresh"] else ""
    if not rec["contract"]:
        return Result("power-input", CHECK, _no_contract_text(rec) + now + draw, details)
    watts = rec["contract_mv"] * rec["contract_ma"] / 1e6
    text = f"Contract {rec['contract_mv'] / 1000:.1f} V at {rec['contract_ma'] / 1000:.2f} A ({watts:.0f} W). Power is good."
    if not rec["current_fresh"]:
        return Result("power-input", CHECK, text + " The supply current has no current reading." + draw, details)
    # PASS only when the draw was compared and was inside: "above", "not judged" and "not
    # compared" (a contract current that cannot be one) are for a person to look at
    return Result("power-input", PASS if verdict == "inside" else CHECK, text + now + draw, details)


def _health(ctx: Context) -> dict | None:
    if "health" not in ctx.state:
        info = ctx.state.get("info") or {}
        if not info.get("capability", 0) & records.CAP_HEALTH:
            ctx.state["health"] = None
        else:
            health = ctx.read(records.decode_health, m.get_health(), "controller health")
            if health is None:  # listed by the firmware, so "not there" is not the reason
                ctx.fault("the health record is cut short or does not decode")
                raise LinkError("the health record is cut short or does not decode")
            ctx.state["health"] = health
            _note_uptime(ctx, health)
    return ctx.state["health"]


def _health_now(ctx: Context) -> dict | None:
    """A fresh health record (not the one kept for the load check), or None when the firmware
    does not have it."""
    info = ctx.state.get("info") or {}
    if not info.get("capability", 0) & records.CAP_HEALTH:
        return None
    health = ctx.read(records.decode_health, m.get_health(), "controller health")
    if health is None:
        ctx.fault("the health record does not decode")
    else:
        _note_uptime(ctx, health)
    return health


def _note_uptime(ctx: Context, health: dict) -> None:
    """Every up-time the run reads is kept with the time of this computer: the health check
    looks at all of them at the end of the run (a restart of the controller in between)."""
    log = ctx.state.setdefault("uptime_log", [])
    now = (time.monotonic(), health["uptime_ms"])
    if log and _went_back(log[-1], now):
        # What the run read and set before is of another start of the controller: its ports
        # are as after a start, not as the script left them.
        ctx.state["restarted"] = True
        _no_more_display(ctx, "The controller restarted during this run (its up-time went back).")
    log.append(now)


def _went_back(a: tuple, b: tuple) -> bool:
    """Two (time of this computer, up-time in ms) readings between which the controller
    restarted: the up-time went back, or it grew less than the clock allows."""
    return b[1] < a[1] or (b[1] - a[1]) < (b[0] - a[0]) * 1000 - UPTIME_SLACK_MS


def _uptime_ms(ctx: Context) -> int | None:
    """The controller's up-time now. None only when the firmware has no health record. A
    health record that the firmware lists but that cannot be read raises LinkError: the
    caller must not go on as if nothing had to be checked."""
    info = ctx.state.get("info") or {}
    if not info.get("capability", 0) & records.CAP_HEALTH:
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

BLOCK_TRACE_KEEP = 14  # of a good block of a file the trace keeps this much (the reply's head and the block's own), and the count of the rest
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
        board_id = records.SUPPORTED_BOARDS.get(ctx.answers.get("board") or "")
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
        blk = got["blk"] = records.decode_pattern_block(r)
        if blk is None:
            return "refused" if not r["ok"] else "the reply does not decode"
        if (blk["index"], blk["offset"], len(blk["data"])) != (index, offset, want):
            return f"the reply is for file {blk['index']} at byte {blk['offset']} ({len(blk['data'])} bytes), not file {index} at byte {offset} ({want} bytes)"
        if card["generation"] is not None and blk["generation"] != card["generation"]:
            return f"the generation of the card's file list changed ({card['generation']}, then {blk['generation']})"
        if size is not None and blk["file_size"] != size:
            return f"the file has {blk['file_size']} bytes now and had {size} when the card was listed, with no change of the generation"
        return ""

    r = ctx.ask(m.get_pattern_block(index, offset, want), "pattern block", keep=BLOCK_TRACE_KEEP, judge=judge)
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
        ctx.state["card_generation"] = blk["generation"]  # every later read of the run must see the same list
    elif blk["generation"] != card["generation"]:
        ctx.fault("the files on the card changed while they were read: another program is using this controller")
        raise _CardStop(FAIL, CARD_CHANGED)
    if size is not None and blk["file_size"] != size:
        ctx.fault(f"pattern block: {label}: {wrong}")
        raise _CardStop(FAIL, CARD_CHANGED)
    return blk


def _card_count(ctx: Context, card: dict) -> int:
    _card_time(card, "the pattern count")
    count = ctx.read(records.decode_file_count, m.get_file_count(), "pattern count")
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
    known = ctx.state.get("card_count")
    if known is not None and count != known:
        # an empty list has no file to ask a generation of, so the number is kept too
        ctx.fault(f"the card held {known} pattern files earlier in this run and holds {count} now: another program is using this controller")
        raise _CardStop(FAIL, CARD_CHANGED)
    ctx.state["card_count"] = count
    if count > CARD_FILES_MAX:
        raise _CardStop(NOT_RUN, f"The card holds {count} pattern files. The script reads the list of a card with up to {CARD_FILES_MAX}.")
    on_card: dict[str, int] = {}
    sizes: dict[int, int] = {}
    for i in range(1, count + 1):
        label = f"pattern {i} of {count}"
        blk = _card_block(ctx, card, i, 0, 0, label)
        _card_time(card, label)
        r = ctx.ask(m.get_pattern_filename(i), "pattern name")
        name = records.decode_pattern_filename(r)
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
        want = min(records.PATTERN_BLOCK_MAX, size - len(out))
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
    card = {"generation": ctx.state.get("card_generation"), "deadline": time.monotonic() + CARD_READ_LIMIT_S, "count": None}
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
    if fw and fw.get("rows") and man.get("rows") and fw["rows"] != man["rows"] and not ctx.has(records.FEATURE["larger_pattern"]):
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
    r = ctx.ask(m.get_i2c_scan(), "Qwiic bus scan")
    addrs = records.decode_i2c_scan(r)
    # The firmware scans 0x08 to 0x77, each address once: anything else is not a scan.
    if addrs is None or any(not 0x08 <= a <= 0x77 for a in addrs) or len(set(addrs)) != len(addrs):
        if r["ok"]:
            ctx.fault("Qwiic bus scan: the reply does not decode")
            return Result("qwiic", FAIL, "The bus scan does not decode.")
        why = {4: "The bus is busy or does not work (a short between the lines, or a part that holds a line low)."}.get(r["status"], "")
        return Result("qwiic", FAIL, f"The controller could not scan the Qwiic jack (status {r['status']}{': ' + records.refusal_text(r) if records.refusal_text(r) else ''}). {why}".strip())
    ctx.state["qwiic"] = addrs
    table = {"head": ["Address", "Likely part"], "rows": [[f"0x{a:02X}", records.QWIIC_PARTS.get(a, "not known to this script")] for a in addrs]}
    listed = "qwiic" in (ctx.answers.get("have") or [])
    details = [("Parts the tester listed", "sensors on the Qwiic jack" if listed else "none")]
    if not addrs:
        if listed:
            return Result("qwiic", FAIL, "No part answers on the Qwiic jack, and you listed sensors there. Check the cable and that the part is a 3.3 V Qwiic part.", details)
        # An empty scan does not prove the jack: that needs a part that answers.
        return Result("qwiic", PASS, "The bus scan ran, and no part answers on the Qwiic jack. You listed none. The jack itself is tested only with a part on it.", details)
    names = ", ".join(f"0x{a:02X} ({records.QWIIC_PARTS[a]})" if a in records.QWIIC_PARTS else f"0x{a:02X}" for a in addrs)
    notes = ["This version scans the bus. It does not read the sensors yet.", "An address names a likely part, not a proof of it. One part can answer at two addresses."]
    if not listed:
        notes.append("You listed no Qwiic part. Give --have qwiic when parts are fitted, so that an empty bus fails.")
    return Result("qwiic", PASS, f"{len(addrs)} address{'es answer' if len(addrs) > 1 else ' answers'} on the Qwiic jack: {names}.", details, notes, table)


# ── E. the test kit: Analog Out, Analog In, Digital IO ───────────────────────────────────
#
# The kit without an AD3 (checks.toml, [[kit]] "plain"): Analog Out to Analog In 1, Digital IO 1
# to Digital IO 3, Digital IO 2 to Digital IO 4. Analog In 2 holds a light sensor, or a tee
# from Analog Out; the cabling check finds out which.
#
# The rule of every check here: before anything is driven, all four Digital IO ports are made
# inputs and Analog Out is set to 0 V, and that is read back (_kit_safe). The same is done when
# the check ends, on every way out (_driven, and Context.last_outputs_off as the last resort).
# The two ends of a cable are never outputs at the same time: Digital IO 3 and 4 share one
# direction, so either ports 1 and 2 drive, or ports 3 and 4 do.
#
# Limits and their source (bench arena 10-10 v2, 2026-12-30, one arena): Analog Out reads back
# within 1 mV of the value set. Analog In, not calibrated, reads 151 mV + 1.046 x the output,
# and the readings lie on that line within a few mV. So an input that is not calibrated is
# judged against a line fitted to its own readings, not against a fixed error in mV.

KIT_NOTE = (
    "With --kit plain the script drives Analog Out (0 to 5 V) and the Digital IO ports through the test kit without an AD3: "
    "Analog Out to Analog In 1, Digital IO 1 to Digital IO 3, Digital IO 2 to Digital IO 4, and nothing else on these connectors: what is connected to them gets these signals. "
    "Before and after each of these checks the script makes all four Digital IO ports inputs and sets Analog Out to 0 V, and reads that back. "
    "At the end of the run, when no check of the kit failed and every cable was found, it gives Digital IO 1 and 2 the roles they had at the start (after a controller start: Digital IO 1 an output, low) and reads that back. "
    "Otherwise it puts no role back: the ports that it made inputs stay inputs. Digital IO 3 and 4 stay inputs and Analog Out stays at 0 V. No setting is stored."
)
OUTPUTS_LEFT_ON = (
    "The script could not confirm that the outputs it set are off. ANALOG OUT OR A DIGITAL IO PORT MAY STILL BE DRIVEN. "
    "Switch the arena's power off and on before you connect anything else to these connectors."
)
CAP_IO_EXT = 0x20  # capability bit 5 of 0xC2: port roles (0xAC, 0xAD) and the Analog Out mode
CAP_AI_CAL = 0x40  # capability bit 6 of 0xC2: the calibration record of Analog In (0xA7)
AO_BACK_MV = 3  # Analog Out read back: this close to the value set (its converter has 12 bits: 1.2 mV a step)
AO_SETTLE_S = 0.15  # after Analog Out changed, before Analog In is read
AI_WINDOW_MS = 100  # Analog In is the mean of this many 1 ms samples
KIT_FOLLOW_MV = 3000  # the cabling check sets Analog Out to this
KIT_MISWIRE_MV = 4500  # and then to this, with every port an input: above the 3.5 V from which a 5 V logic input must read high
KIT_FOLLOW_SHARE = 0.8  # an input that rises by this share of it follows Analog Out
AO_LEVELS_MV = (0, 1000, 2500, 4000, 5000)
AI_GAIN_RANGE = (0.90, 1.20)  # an input that is not calibrated: the slope of its line (bench: 1.046)
AI_OFFSET_MAX_MV = 500  # and its reading at 0 V (bench: 151 mV)
AI_FIT_RESIDUAL_MV = 25.0  # and how far a reading may lie from the line
AI_CAL_LIMIT_MV = 100.0  # a calibrated input reads Analog Out this close
AI_PATHS_MV = 80.0  # the single reading (0xA4) and the mean of the 1 ms samples agree this close
AI_SINGLE_READS = 5  # the single reading is the median of this many
DIO_SETTLE_S = 0.02
DIO_LEVELS = ((0, 0), (1, 0), (0, 1), (1, 1), (0, 0))
PWM_SLOW_US = 100000  # 10 periods a second: slow enough to count each edge by reading the other end
PWM_WATCH_S = 2.0
PWM_FAST_US = 1000
PWM_FAST_S = 1.0
PWM_RATE_TOLERANCE = 0.05  # the fast period, timed by this computer
PWM_SHARE_TOLERANCE = 0.10
PWM_SHARE_READS = 150  # the share of high reads at the fast period is judged from this many reads (bench: about 400)
PWM_RESOLVE_S = 0.010  # a watch of the slow PWM is judged only when no two reads are further apart than this
PWM_MIN_PERIODS = 10  # ... and when it saw this many periods
PWM_QUIET_GAP_S = 0.025  # "the lines stayed low" needs reads no further apart than this (a pulse of the 25 % step)
PWM_QUIET_READS = 20  # ... and this many of them
PWM_QUIET_S = 0.3
PWM_WATCHES = 3  # a watch that a pause of this computer spoiled is made again, up to this many in all
PWM_STATE = {"present": "present", "outputs": "outputs", "running": "running", "timed_out": "timed out", "duty3": "duty of Digital IO 3", "duty4": "duty of Digital IO 4", "period_us": "period"}
PWM_RULE = "2026-12-30: each pulse, each gap and the period between rising edges, from the request and reply times of the reads"
WATCH_PAUSE_S = 0.001  # between two reads of the levels of Digital IO 1 and 2: this, up to twice this
CAL_ZERO_COUNTS = 100.0  # a stored calibration: its zero is this close to the nominal one (about 480 mV)
CABLES = {
    "ao_ai1": "from Analog Out to Analog In 1",
    "d1_d3": "from Digital IO 1 to Digital IO 3",
    "d2_d4": "from Digital IO 2 to Digital IO 4",
}


def _no_kit(ctx: Context, cid: str, needs: tuple = ()) -> Result | None:
    """Why a check that drives an output through the kit does not run now, or None."""
    if ctx.answers.get("kit") != "plain":
        return Result(cid, NOT_RUN, "This check drives Analog Out or a Digital IO port through the test kit. You did not say that the kit is connected. Run again with --kit plain (see --cabling for the cables).")
    if ctx.state.get("outputs_left_on"):
        return Result(cid, NOT_RUN, OUTPUTS_LEFT_ON)
    if ctx.state.get("link_failed"):
        return Result(cid, NOT_RUN, f"The run was stopped earlier ({ctx.state['link_failed']}). Nothing more is driven.")
    if ctx.state.get("no_more_display"):
        # a restart of the controller, a fault of its supply, or a mode that is not confirmed
        return Result(cid, NOT_RUN, f"{ctx.state['no_more_display']} Nothing more is driven either.")
    if not ctx.state.get("board_verified"):
        return Result(cid, NOT_RUN, "The board check did not pass (see Board id). Nothing is driven until the firmware is known to be the build for the board you named.")
    info, fw = ctx.state.get("info") or {}, ctx.state.get("fw") or {}
    if not info.get("capability", 0) & CAP_IO_EXT or not fw.get("dio34"):
        return Result(cid, NOT_RUN, "This firmware does not list the port roles of Digital IO 1 and 2 (capability bit 5) and Digital IO 3 and 4 (firmware flag 7). The script cannot make every port an input, so it drives nothing.")
    if not (ctx.has(records.FEATURE["ai_sampler"]) and ctx.has(records.FEATURE["modes"])):
        return Result(cid, NOT_RUN, "This firmware does not give the 1 ms samples of Analog In (feature bits 2 and 15), which the kit checks read.")
    if cid != "cabling":
        kit = ctx.state.get("kit")
        if kit is None:
            return Result(cid, NOT_RUN, "The cabling check did not finish (see Cabling of the test kit), so the script does not know what is connected. Nothing is driven.")
        missing = [CABLES[n] for n in needs if not kit.get(n)]
        if missing:
            return Result(cid, NOT_RUN, f"The cabling check did not find the cable {' and the cable '.join(missing)}. This check needs it.")
    return None


def _must(ctx: Context, frame: m.Request, what: str, drives: bool = False) -> None:
    """A command the kit checks rely on. A refusal ends the check: _Refused carries the text."""
    r = ctx.ask(frame, what, drives_output=drives)
    if not r["ok"]:
        raise _Refused(f"The controller refused: {what} ({_refused(r)}).")


def _roles(ctx: Context, what: str) -> list[dict]:
    rec = ctx.read(records.decode_dio_role, m.get_dio_role(), f"Digital IO 1 and 2 ({what})")
    if rec is None:
        raise _Refused(f"The controller did not give the roles of Digital IO 1 and 2 ({what}).")
    return rec


def _pair(ctx: Context, what: str) -> dict:
    rec = ctx.read(records.decode_dio34, m.get_dio34(), f"Digital IO 3 and 4 ({what})")
    if rec is None:
        raise _Refused(f"The controller did not give the state of Digital IO 3 and 4 ({what}).")
    return rec


def _ao_back(ctx: Context, what: str) -> dict:
    r = ctx.ask(m.get_ao_voltage(), f"Analog Out read back ({what})")
    rec = records.decode_ao_voltage(r)
    if rec is None:
        if r["ok"]:
            # the converter may be fine: it is the record that this script cannot read
            why = records.reason(records.decode_ao_voltage, r)
            ctx.fault(f"the Analog Out read-back does not decode ({why})")
            raise _Refused(f"Analog Out could not be read back ({what}): the reply does not decode ({why}). The firmware gives another record than this script reads.")
        raise _Refused(f"Analog Out could not be read back ({what}): {_refused(r)}. Its converter does not answer.")
    return rec


def _ai_mv(ctx: Context, what: str, window_ms: int = AI_WINDOW_MS) -> dict:
    """Analog In 1 and 2 as the mean of the last `window_ms` 1 ms samples: {"ai1", "sd1",
    "end1" (samples at an end of the converter's range), "ai2", "sd2", "end2", "cal" (per
    input: a calibration is applied)}."""
    got = _sample_window(ctx, f"Analog In ({what})", window_ms)
    if got is None:
        raise _Refused(f"The 1 ms samples of Analog In could not be read ({what}).")
    head, samples = got
    out: dict = {"cal": (head["ai1_calibrated"], head["ai2_calibrated"])}
    for i in (1, 2):
        v = [x[f"ai{i}_mv"] for x in samples if not x[f"ai{i}_held"]]
        if len(v) < window_ms // 4:
            raise _Refused(f"Too few of the 1 ms samples of Analog In {i} were fresh ({len(v)} of {window_ms}, {what}).")
        mean = sum(v) / len(v)
        out[f"ai{i}"] = mean
        out[f"sd{i}"] = (sum((x - mean) ** 2 for x in v) / len(v)) ** 0.5
        out[f"end{i}"] = sum(1 for x in samples if x[f"ai{i}_at_end"])
    return out


def _set_ao(ctx: Context, mv: int, what: str = "") -> None:
    _must(ctx, m.set_ao_voltage(mv), f"Analog Out {mv} mV{what}", drives=mv > 0)
    time.sleep(AO_SETTLE_S)


def _kit_safe(ctx: Context) -> str:
    """Every Digital IO port an input and Analog Out at 0 V, each read back. '' when every
    read-back agrees, else what did not. Nothing here drives a level above 0 V. Digital IO 3
    and 4 come first: each is joined to Digital IO 1 or 2 by a cable of the kit."""
    # From the first command on, the state of the outputs is the script's to confirm: until
    # every read-back below agrees, "own_outputs" says that it is not known. A safe state that
    # is not reached then ends in last_outputs_off, like an output that the script set.
    # Not after a fault of the run, when the script has set nothing: the arena may be in use by
    # another program, and its ports are not the script's to change (the rule of Context.ask).
    if ctx.state.get("link_failed") and not ctx.state.get("own_outputs"):
        return f"The run was stopped earlier ({ctx.state['link_failed']}), so no port was changed."
    try:
        # drives=True: "own_outputs" is set when the command is written (Context.ask), not
        # before. A command that the link did not send changes nothing, and the ports are
        # then not the script's to take back.
        if "ports_found" not in ctx.state:  # the cabling check keeps it; this is for a way here that did not pass it
            _note_ports_found(ctx, _roles(ctx, "as found"), _pair(ctx, "as found"))
        _must(ctx, m.set_dio34(records.DIO34_INPUTS), "Digital IO 3 and 4: inputs", drives=True)
        _must(ctx, m.set_dio_role(1, records.ROLE_IN), "Digital IO 1: input", drives=True)
        _must(ctx, m.set_dio_role(2, records.ROLE_IN), "Digital IO 2: input", drives=True)
        r = ctx.ask(m.set_ao_voltage(0), "Analog Out 0 mV", drives_output=True)
        if not r["ok"] and "frame_number" in records.refusal_text(r):
            # Another program left Analog Out following the frame number. There is no command
            # to read that mode, so the refusal is how the script learns of it.
            ctx.state["ao_mode_changed"] = True  # before the command: its reply can be lost
            _must(ctx, m.set_ao_mode(0), "Analog Out: programmable mode", drives=True)
            r = ctx.ask(m.set_ao_voltage(0), "Analog Out 0 mV", drives_output=True)
        if not r["ok"]:
            return f"The controller refused to set Analog Out to 0 V ({_refused(r)})."
        pair = _pair(ctx, "read back")
        if not pair["present"]:
            return "The controller says that this board has no Digital IO 3 and 4."
        if pair["mode_code"] != records.DIO34_INPUTS:
            return f"Digital IO 3 and 4 read back as {pair['mode']} after they were made inputs."
        roles = _roles(ctx, "read back")
        for port in roles:
            if port["role_code"] != records.ROLE_IN:
                return f"Digital IO {port['port']} reads back as {port['role']} after it was made an input."
        ao = _ao_back(ctx, "0 V")
        if ao["mv"] > AO_BACK_MV:
            return f"Analog Out reads back as {ao['mv']} mV after it was set to 0 V."
    except _Refused as e:
        return str(e)
    ctx.state["own_outputs"] = False
    return ""


def _kit_end(ctx: Context, safe: bool = True) -> str:
    """The end of every check that drives an output. Never raises. '' when the ports are
    inputs again and Analog Out is at 0 V. `safe` False: the check ended before it wrote its
    first command, so the safe state is not made again (the ports are not the script's)."""
    problem = ""
    # A display of the script comes first (the Stop check shows light and drives): Stop is one
    # command, it also sets Analog Out to 0 V and the Digital IO levels low, and it must not
    # wait behind the seven requests of the outputs when the link has failed.
    _end_display(ctx)
    try:
        if not ctx.halted and (ctx.state.get("own_outputs") or (safe and not ctx.state.get("link_failed"))):
            problem = _kit_safe(ctx)
    except LinkError as e:
        ctx.fault(f"outputs off: {e}")
        problem = str(e)
    except Exception as e:
        # A fault of this script or of the library (a builder), or a command that was held
        # back. The run is not whole, and the commands built at the start of the run make
        # the ports inputs now, before anything else is asked.
        ctx.fault(f"outputs off: the script failed ({type(e).__name__}: {e})")
        problem = f"the script failed ({type(e).__name__}: {e})"
    ctx.last_outputs_off()  # sends nothing when the outputs are known to be off
    return problem


def _driven(ctx: Context, cid: str, body) -> Result:
    """Run the part of a check that drives outputs. It starts from the safe state, and
    whatever happens in it the ports are made inputs again after it; outputs that could not
    be turned off fail the check."""
    fault_before = ctx.state.get("link_failed")
    _health_now(ctx)  # a display of another program, or a restart, since the last check
    if ctx.state.get("link_failed") and not fault_before:
        return Result(cid, FAIL, f"The run was stopped before this check drove anything ({ctx.state['link_failed']}). The script changed nothing.")
    if ctx.state.get("no_more_display"):
        return Result(cid, NOT_RUN, f"{ctx.state['no_more_display']} Nothing more is driven either.")
    untouched = False
    try:
        try:
            problem = _kit_safe(ctx)
        except BaseException:
            # Ctrl-C (or a refused write) before the first command of the safe state went out:
            # the ports are not the script's, and the end of this check changes none of them.
            untouched = not ctx.state.get("own_outputs")
            raise
        if problem:
            return Result(cid, FAIL, f"{problem} The script did not get every port to a safe state, so it drove nothing in this check.")
        time.sleep(AO_SETTLE_S)  # Analog Out may have been above 0 V until now: the 1 ms samples of before must be gone
        try:
            res = body()
        except _Refused as e:
            res = Result(cid, FAIL, str(e))
    finally:
        end_problem = _kit_end(ctx, safe=not untouched)
    if ctx.state.get("outputs_left_on") or ctx.state.get("own_outputs"):
        return Result(cid, FAIL, OUTPUTS_LEFT_ON, res.details, res.notes, res.table)
    if ctx.state.get("link_failed") and not fault_before and res.status != FAIL:
        return Result(cid, FAIL, f"The run was stopped during this check ({ctx.state['link_failed']}). The outputs are off now.", res.details, res.notes, res.table)
    if end_problem and res.status != FAIL:
        return Result(cid, FAIL, f"After the check: {end_problem}", res.details, res.notes, res.table)
    return res


# --- The roles of Digital IO 1 and 2, put back at the end of the run -----------------------
# The kit checks make every Digital IO port an input before anything is driven and after each
# check. A controller starts with Digital IO 1 as a programmable output, and it refuses a
# level for a port that is not one (0xAA) until the role is set again (0xAC). A run that left
# the port an input would leave an arena that refuses the next program's level. So the last
# thing a run does to the ports is to give Digital IO 1 and 2 the roles they had when the
# script first read them. Digital IO 3 and 4 stay inputs and Analog Out stays at 0 V: each of
# them is at the other end of a cable of the kit, and a level is not the script's to put back.

ROLES_DRIVING = (records.ROLE_OUT, records.ROLE_FRAMESCAN)


def _note_ports_found(ctx: Context, roles: list, pair: dict, ao: dict | None = None) -> None:
    """Keep what the ports were when the script first read them, before it changed any."""
    if "ports_found" not in ctx.state:
        ctx.state["ports_found"] = {"roles": [dict(r) for r in roles], "pair": dict(pair), "ao_mv": ao["mv"] if ao else None}


def _port_text(port: dict) -> str:
    """"Digital IO 1 out_programmable (low)". The level of a port that is not a programmable
    output is the level on its connector, or follows the display: it is not named."""
    text = f"Digital IO {port['port']} {port['role']}"
    return f"{text} ({_level_text(port['level'])})" if port["role_code"] == records.ROLE_OUT else text


def _pair_text(pair: dict) -> str:
    if not pair["present"]:
        return "Digital IO 3 and 4 not there (the controller does not report them)"
    return f"Digital IO 3 and 4 {pair['mode']}" + (", with edges recorded" if pair["edges"] else "")


PORTS_FOREIGN = "a port is not as the script left it at the end of the run: another program is using this controller"
PORTS_NOT_AS_SET = "a port did not read back as the script set it at the end of the run: another program is using this controller, or something else drives a line of the kit"


def _ports_not_as(ctx: Context, what: str, want: list, seen: dict) -> str:
    """Read Digital IO 1 and 2, then Digital IO 3 and 4, then Analog Out, and judge each
    reading before the next request is sent: a port that is wrong is known at once, and is
    not lost when a later read fails. `want`: the role that each of Digital IO 1 and 2 must
    have. Digital IO 3 and 4 must be plain inputs and Analog Out at 0 V. A port that drives
    must read low, and so must the other end of its cable: the script sets no level here, and
    no display runs. Returns what is not so, or ''. `seen` gets what was read, for the details.
    Raises _Refused or LinkError when a reading cannot be had."""
    seen["roles"] = roles = _roles(ctx, what)
    for port, role in zip(roles, want, strict=True):
        if port["role_code"] != role:
            return _port_text(port)
        if port["role_code"] in ROLES_DRIVING and port["level"]:
            return f"Digital IO {port['port']} ({port['role']}) reads high"
    seen["pair"] = pair = _pair(ctx, what)
    if not pair["present"] or pair["mode_code"] != records.DIO34_INPUTS or pair["edges"]:
        return _pair_text(pair)
    for port, far in zip(roles, (pair["level3"], pair["level4"]), strict=True):
        if port["role_code"] in ROLES_DRIVING and far:
            return f"Digital IO {port['port'] + 2} reads high, and it is at the other end of the cable of Digital IO {port['port']}, which drives low"
    seen["ao"] = ao = _ao_back(ctx, what)
    if ao["mv"] > AO_BACK_MV:
        return f"Analog Out {ao['mv']} mV"
    return ""


def _ports_plain(seen: dict | None) -> dict | None:
    """One reading of the ports, for bringup.json. A part that was not read is null."""
    if not seen:
        return None
    pair = seen.get("pair")
    ao = seen.get("ao_mv", (seen.get("ao") or {}).get("mv"))
    return {
        "dio_1_2": [{"port": r["port"], "role": r["role"], "level": r["level"]} for r in seen["roles"]] if "roles" in seen else None,
        "dio_3_4": {"present": bool(pair["present"]), "mode": pair["mode"], "edges_recorded": bool(pair["edges"]), "levels": [pair["level3"], pair["level4"]]} if pair else None,
        "analog_out_mv": ao,
    }


def ports_record(state: dict) -> dict:
    """For bringup.json: the Digital IO ports and Analog Out as the script first read them,
    and as its last check read them. A program reads the roles found and left here, not in
    the text of a check. Each reading is kept apart, and none is taken for the state now:
    `at_start`: the first reading, before the script changed a port. `end_read`: the last
    reading of the last check of the ports (null when that check read nothing).
    `after_last_resort`: the reading after the script made every port an input as its last
    resort (null when it did not have to). `port_commands_written`: the script wrote a
    command that sets the role of Digital IO 1 or 2 or the direction of Digital IO 3 and 4
    (Analog Out is not in it). The flags say what came after a reading: a fault of the run,
    a restart of the controller."""
    found = state.get("ports_found")
    if found is None or not state.get("ports_changed"):
        # a reading alone is not a change: the script wrote no role and no direction
        return {"port_commands_written": False, "at_start": _ports_plain(found)}
    return {
        "port_commands_written": True,
        "at_start": _ports_plain(found),
        "end_read": _ports_plain(state.get("ports_last")),
        "after_last_resort": _ports_plain(state.get("ports_after_last_resort")),
        "roles_put_back": bool(state.get("ports_back")),
        "end_check_failed": bool(state.get("ports_end_failed")),
        "outputs_not_confirmed_off": bool(state.get("own_outputs") or state.get("outputs_left_on")),
        "controller_restarted": bool(state.get("restarted")),
        "run_fault": state.get("link_failed") or "",
    }


def _seen_text(seen: dict) -> str:
    parts = [f"{_port_text(seen['roles'][0])}, {_port_text(seen['roles'][1])}"] if "roles" in seen else []
    if "pair" in seen:
        parts.append(_pair_text(seen["pair"]))
    if "ao" in seen:
        parts.append(f"Analog Out {seen['ao']['mv']} mV")
    return ", ".join(parts) or "nothing could be read"


def check_dio_roles_end(ctx: Context) -> Result:
    """The one check that drives and does not end in the safe state (see _driven): when it
    passes, Digital IO 1 and 2 have the roles of the start of the run, and one of them may be
    an output. So it makes an output only when no check of the kit failed and the cabling
    check found every cable (_no_kit), from the safe state read just before, and it lets the
    role stay only when every port reads back as expected. Every other way out makes the
    ports inputs again.

    What it cannot know: whether something else drives a line before the port is made an
    output. An input with nothing driving it reads high about as often as low on the bench
    (the as-found readings of 2026-12-31 and 2027-01-01), so a level read before says nothing.
    That is the same for every kit check that makes a port an output (_driven). The first
    reading after the command says it: the port and the other end of its cable must read low."""
    cid = "dio-roles-end"
    found = ctx.state.get("ports_found")
    if found is None or not ctx.state.get("ports_changed"):
        why = "No check of the test kit got as far as a port." if ctx.answers.get("kit") == "plain" else "Only the checks of the test kit change a port (--kit plain)."
        return Result(cid, NOT_RUN, f"The script changed no Digital IO port in this run, so there is nothing to put back. {why}")
    was = found["roles"]
    start = f"{_port_text(was[0])}, {_port_text(was[1])}, {_pair_text(found['pair'])}"
    details = [("At the start of the run", start + (f", Analog Out {found['ao_mv']} mV" if found["ao_mv"] is not None else ""))]
    other = [p for p in was if p["role_code"] != records.ROLE_IN]
    if other:
        # what the reader must know whenever a role is not put back
        stays = (
            " ".join(f"Digital IO {p['port']} was {p['role']} at the start of the run and may be an input now." for p in other)
            + " The controller refuses a level for a port that is an input. Set the role again (0xAC), or restart the controller, before you use the port as an output."
        )
    else:
        # no claim about what the ports are now: this text also ends a summary that found a port changed by somebody else
        stays = "Digital IO 1 and 2 were inputs at the start of the run, so the script had no role to put back."

    def failed(summary: str) -> Result:
        ctx.state["ports_end_failed"] = True  # the report does not say what the ports are: it points here
        return Result(cid, FAIL, summary, details)

    if not ctx.state.get("link_failed"):
        _health_now(ctx)  # a restart of the controller, or a fault of the link, since the last check
    if ctx.state.get("restarted"):
        return Result(
            cid,
            NOT_RUN,
            "The controller restarted during the run. A controller starts with Digital IO 1 as a programmable output, and a check may have made the ports inputs after the restart: what they are now was not read. Nothing was put back.",
            details,
        )
    if ctx.state.get("own_outputs") and not ctx.state.get("outputs_left_on"):
        return Result(cid, NOT_RUN, f"{OUTPUTS_LEFT_ON} No role was put back. {stays}", details)
    # The same gate as every check that drives through the kit, with all three cables: a role
    # that drives is put back only onto a line that the cabling check found, alone on its cable.
    no = _no_kit(ctx, cid, needs=("ao_ai1", "d1_d3", "d2_d4"))
    if no:
        return Result(cid, NOT_RUN, f"{no.summary} No role was put back. {stays}", details)
    # ... and only when nothing that the kit checks found since speaks against it: a check of
    # the kit that failed (also one after a cabling check that passed) leaves the ports as inputs.
    status = ctx.state.get("kit_status") or {}
    bad = [c for c, st in status.items() if st == FAIL]
    if status.get("cabling") not in (PASS, CHECK) or bad:
        names = {c["id"]: c["function"] for c in (ctx.state.get("catalog") or {}).get("checks", [])}
        which = ", ".join(names.get(c, c) for c in bad) if bad else "Cabling of the test kit did not pass"
        return Result(cid, NOT_RUN, f"A check of the test kit did not go well ({which}). The script makes no port an output at the end of such a run. No role was put back. {stays}", details)
    seen: dict = {}
    foreign = unread = ""
    try:
        # Every kit check ended in the safe state, read back: every port an input, Analog Out
        # 0 V. Anything else now was set by somebody else, also a role that is the one of the start.
        foreign = _ports_not_as(ctx, "at the end of the run", [records.ROLE_IN, records.ROLE_IN], seen)
    except _Refused as e:
        unread = str(e)
    except LinkError as e:
        ctx.fault(f"{cid}: {e}")
        unread = f"The controller did not answer as expected when the script read the ports at the end of the run: {e}."
    details.append(("At the end of the run, before anything was put back", _seen_text(seen)))
    ctx.state["ports_last"] = seen
    if unread:
        # not every port could be read: the report claims no state for them (ports_end_failed)
        return failed(f"{unread} No role was put back. {stays}")
    if foreign:
        ctx.fault(PORTS_FOREIGN)
        return failed(f"{foreign} at the end of the run. The script left every Digital IO port an input and Analog Out at 0 V: another program is using the controller. No role was put back. {stays}")
    back: list[str] = []
    now = seen
    if other:
        problem = ""
        now = {}
        want = [records.ROLE_IN, records.ROLE_IN]
        try:
            for port in other:
                # drives=True: from this command on, every way out but the one below makes the
                # ports inputs again (Context.last_outputs_off). Only read-backs that say the
                # roles of the start, every driving port and its far end low, Digital IO 3 and 4
                # still plain inputs and Analog Out still at 0 V let the role stay. Each port is
                # read back before the next one is made an output.
                _must(ctx, m.set_dio_role(port["port"], port["role_code"]), f"Digital IO {port['port']}: {port['role']} again, as at the start of the run", drives=True)
                back.append(f"Digital IO {port['port']}")
                want[port["port"] - 1] = port["role_code"]
                reading: dict = {}
                try:
                    wrong = _ports_not_as(ctx, f"after Digital IO {port['port']} got the role of the start again", want, reading)
                finally:
                    if reading:
                        # kept at once, also in part: a later reading that fails must not put an older one in its place
                        now = ctx.state["ports_last"] = reading
                if wrong:
                    # as in _one_end_drives: the script did not set that, so the run ends here
                    ctx.fault(PORTS_NOT_AS_SET)
                    problem = f"{wrong} after the script gave {' and '.join(back)} the role of the start again. That is not what the script set."
                    break
        except _Refused as e:
            problem = str(e)
        except LinkError as e:
            ctx.fault(f"{cid}: {e}")
            problem = f"The controller did not answer as expected while the roles were put back: {e}."
        if now:
            details.append(("After the roles were put back", _seen_text(now)))
        if problem:
            if ctx.state.get("own_outputs"):
                # still set: the end of this check (run_checks) makes every port an input again, at once
                then = "The script makes all four Digital IO ports inputs again and sets Analog Out to 0 V (its last resort, also for a port that another program set)."
            else:
                then = "No command that makes a port an output was written, so the script changes nothing more."  # nothing is the script's own: no last resort
            return failed(f"{problem} {then} {stays}")
        ctx.state["own_outputs"] = False  # read back: the roles of the start, and nothing else drives
    ctx.state["ports_back"] = True
    roles_now = f"{_port_text(now['roles'][0])}, {_port_text(now['roles'][1])}"
    if back:
        summary = f"The script made every Digital IO port an input for its checks. At the end it gave {' and '.join(back)} the role of the start of the run again. Now: {roles_now}."
    else:
        summary = f"Digital IO 1 and 2 have the roles of the start of the run ({roles_now}). Nothing had to be put back."
    look = []
    low = [w for w in was if w["role_code"] == records.ROLE_OUT and w["level"]]
    if low:
        names_ = " and ".join(f"Digital IO {w['port']}" for w in low)
        look.append(f"{names_} {'was' if len(low) == 1 else 'were'} high at the start of the run and {'is' if len(low) == 1 else 'are'} low now: the script sets no level at the end.")
    pair_was = found["pair"]
    if pair_was["mode_code"] != now["pair"]["mode_code"] or pair_was["edges"] != now["pair"]["edges"]:
        look.append(f"At the start: {_pair_text(pair_was)}. Now: {_pair_text(now['pair'])}. The script does not put that back: each of the two ports is joined to Digital IO 1 or 2 by a cable of the kit.")
    if found["ao_mv"] is not None and found["ao_mv"] > AO_BACK_MV:
        details.append(("Analog Out", f"{found['ao_mv']} mV at the start of the run, 0 V now: the script leaves it at 0 V"))
    if look:
        return Result(cid, CHECK, f"{summary} {' '.join(look)}", details)
    return Result(cid, PASS, summary, details)


def _level_text(level: int) -> str:
    return "high" if level else "low"


def check_cabling(ctx: Context) -> Result:
    cid = "cabling"
    no = _no_kit(ctx, cid)
    if no:
        return no
    _health(ctx)  # the run's first up-time, when no earlier check read one: a restart while outputs are driven is then seen (Controller health)
    try:
        roles0, pair0, ao0 = _roles(ctx, "as found"), _pair(ctx, "as found"), _ao_back(ctx, "as found")
    except _Refused as e:
        return Result(cid, FAIL, str(e))
    _note_ports_found(ctx, roles0, pair0, ao0)  # before the first command that changes a port: see check_dio_roles_end
    found = (
        f"Digital IO 1 {roles0[0]['role']} ({_level_text(roles0[0]['level'])}), Digital IO 2 {roles0[1]['role']} ({_level_text(roles0[1]['level'])}), "
        f"Digital IO 3 and 4 {pair0['mode']}, Analog Out {ao0['mv']} mV"
    )
    details = [("As found", found)]

    def body() -> Result:
        details.append(("Before anything was driven", "all four Digital IO ports inputs, Analog Out 0 V, read back"))
        if ctx.state.get("ao_mode_changed"):
            details.append(("Analog Out mode", "it followed the frame number (left by another program); the script set it to programmable, and it stays so"))
        if ctx.person:
            lines = "\n".join(f"  {a}  to  {b}" for a, b, _why in _plain_kit(ctx))
            ok = ctx.person(
                "All Digital IO ports are inputs now and Analog Out is at 0 V. Connect the test kit now, if it is not connected yet:\n"
                f"{lines}\nIs the kit connected like this, with nothing else on these connectors?"
            )
            if not ok:
                return Result(cid, NOT_RUN, "You did not confirm that the kit is connected. Nothing was driven. Connect the kit, then run again.", details)
            # The answer can take minutes. The arena must still be idle (a display of another
            # program stops the run here), and the safe state is read again before anything is driven.
            _health_now(ctx)
            if ctx.state.get("no_more_display"):
                return Result(cid, NOT_RUN, f"{ctx.state['no_more_display']} Nothing was driven.", details)
            problem = _kit_safe(ctx)
            if problem:
                return Result(cid, FAIL, f"{problem} The ports were safe before the question and are not now, so the script drove nothing.", details)
            time.sleep(AO_SETTLE_S)
        rows: list[list[str]] = []
        # Analog Out to Analog In 1 (and to Analog In 2 over a tee)
        def digital_now(what: str) -> list[int]:
            """The levels of the four ports. All four must be inputs here: nothing has been made
            an output yet, so a port that is one was set by another program, or by a restart."""
            roles, pair = _roles(ctx, what), _pair(ctx, what)
            out = [f"Digital IO {r['port']}" for r in roles if r["role_code"] != records.ROLE_IN]
            if not pair["present"] or pair["mode_code"] != records.DIO34_INPUTS:
                out.append("Digital IO 3 and 4")
            if out:
                ctx.fault(f"{' and '.join(out)} not an input in the cabling check, and the script did not set that")
                raise _Refused(f"{' and '.join(out)} did not read as an input ({what}). The script did not set that, so another program is using the controller, or it restarted. No Digital IO port was made an output.")
            return [roles[0]["level"], roles[1]["level"], pair["level3"], pair["level4"]]

        low, d_low = _ai_mv(ctx, "Analog Out 0 V"), digital_now("Analog Out 0 V")
        _set_ao(ctx, KIT_FOLLOW_MV)
        high, d_high = _ai_mv(ctx, f"Analog Out {KIT_FOLLOW_MV} mV"), digital_now(f"Analog Out {KIT_FOLLOW_MV} mV")
        # The Digital IO ports are 5 V logic: an input is sure to read high from 3.5 V on
        # (0.7 x 5 V), so 3 V alone could miss Analog Out on one of them.
        _set_ao(ctx, KIT_MISWIRE_MV)
        d_top = digital_now(f"Analog Out {KIT_MISWIRE_MV} mV")
        _set_ao(ctx, 0)
        # A Digital IO port that goes high with Analog Out: Analog Out is connected to it. The
        # ports are all inputs now. As an output that port would drive against Analog Out.
        ao_on = [n for n, (a, b, c) in enumerate(zip(d_low, d_high, d_top), start=1) if not a and (b or c)]
        if ao_on:
            ctx.state["kit"] = {"ao_ai1": False, "ao_ai2": False, "d1_d3": False, "d2_d4": False}
            rows.append(["Analog Out", f"Analog Out 0 V, then {KIT_FOLLOW_MV / 1000:.0f} V and {KIT_MISWIRE_MV / 1000:.1f} V", f"Digital IO {_panels(ao_on)} went high with it", "ANALOG OUT IS ON A DIGITAL IO PORT"])
            return Result(
                cid,
                FAIL,
                f"Analog Out moves Digital IO {_panels(ao_on)}: Analog Out is connected to a Digital IO port. No Digital IO port was made an output, and no check of the kit runs. "
                "Connect the kit as `pixi run bringup -- --cabling` shows, then run again.",
                details,
                table={"head": ["Connection", "The script set", "The other end", "Result"], "rows": rows},
            )
        rise = {i: high[f"ai{i}"] - low[f"ai{i}"] for i in (1, 2)}
        follows = {i: rise[i] >= KIT_FOLLOW_SHARE * KIT_FOLLOW_MV for i in (1, 2)}
        step = f"Analog Out 0 V, then {KIT_FOLLOW_MV / 1000:.0f} V"
        rows.append(["Analog Out to Analog In 1", step, f"Analog In 1 rose by {rise[1]:.0f} mV", "found" if follows[1] else "NOT FOUND"])
        rows.append(["Analog In 2", step, f"Analog In 2 rose by {rise[2]:.0f} mV", "follows Analog Out (a tee)" if follows[2] else "does not follow Analog Out (a light sensor, or nothing)"])
        if not follows[1]:
            # The script does not know where Analog Out is connected. A port it makes an output
            # could be the one: nothing is driven until the cable is found.
            ctx.state["kit"] = {"ao_ai1": False, "ao_ai2": False, "d1_d3": False, "d2_d4": False}
            return Result(
                cid,
                FAIL,
                "The cable from Analog Out to Analog In 1 was not found, so the script does not know where Analog Out is connected. "
                "It made no Digital IO port an output, and no check of the kit runs. Connect the kit as `pixi run bringup -- --cabling` shows, then run again.",
                details,
                table={"head": ["Connection", "The script set", "The other end", "Result"], "rows": rows},
            )
        # Digital IO 1 to 3 and 2 to 4: ports 3 and 4 are inputs, one of ports 1 and 2 drives at a time
        seen: dict[int, list] = {}
        for port in (1, 2):
            _must(ctx, m.set_dio_role(port, records.ROLE_OUT), f"Digital IO {port}: output", drives=True)
            got = []
            for level in (1, 0):
                _must(ctx, m.set_digital_out(port, level), f"Digital IO {port} {_level_text(level)}", drives=True)
                time.sleep(DIO_SETTLE_S)
                pair = _pair(ctx, f"Digital IO {port} {_level_text(level)}")
                _one_end_drives(ctx, pair=pair, want_12_out=True)
                got.append((pair["level3"], pair["level4"]))
            _must(ctx, m.set_dio_role(port, records.ROLE_IN), f"Digital IO {port}: input")
            back = _roles(ctx, f"Digital IO {port} an input again")[port - 1]
            if back["role_code"] != records.ROLE_IN:  # the next port is driven only when this one no longer does
                raise _Refused(f"Digital IO {port} reads back as {back['role']} after it was made an input again. Nothing more was driven.")
            seen[port] = got
        own = {1: [g[0] for g in seen[1]], 2: [g[1] for g in seen[2]]}  # port 1 on port 3, port 2 on port 4
        other = {1: [g[1] for g in seen[1]], 2: [g[0] for g in seen[2]]}  # port 1 on port 4, port 2 on port 3
        cable = {port: own[port] == [1, 0] for port in (1, 2)}
        swapped = not cable[1] and not cable[2] and other[1] == [1, 0] and other[2] == [1, 0]
        # A port that also moves the port of the other cable: the two lines are joined, or a
        # cable is on a wrong port. Later checks set Digital IO 1 and 2 (and 3 and 4) to different
        # levels, so two outputs could drive one line. (On the bench arena the other port stays
        # at one level while a port is driven: 2026-12-30.)
        joined = [port for port in (1, 2) if not swapped and other[port] == [1, 0]]
        for port in (1, 2):
            far = port + 2
            text = f"Digital IO {far} read {_level_text(own[port][0])}, then {_level_text(own[port][1])}"
            verdict = "found" if cable[port] else "NOT FOUND"
            if port in joined:
                text += f"; Digital IO {7 - far} read {_level_text(other[port][0])}, then {_level_text(other[port][1])}"
                verdict = f"REACHES DIGITAL IO {7 - far}"
            rows.append([f"Digital IO {port} to Digital IO {far}", f"Digital IO {port} high, then low", text, verdict])
        ctx.state["kit"] = {"ao_ai1": follows[1], "ao_ai2": follows[2], "d1_d3": cable[1] and not joined, "d2_d4": cable[2] and not joined}
        table = {"head": ["Connection", "The script set", "The other end", "Result"], "rows": rows}
        notes = ["After each check of the kit all four Digital IO ports are inputs and Analog Out is at 0 V. At the end of the run the script gives Digital IO 1 and 2 the roles of the start again, when no check of the kit failed and every cable was found (see Digital IO roles, end of run)."]
        if not follows[2]:
            notes.append("Analog In 2 does not follow Analog Out. With the light sensor of the kit on it, that is right. The checks of Analog Out then read Analog In 1 only.")
        missing = [name for name, key in (("Analog Out to Analog In 1", "ao_ai1"), ("Digital IO 1 to Digital IO 3", "d1_d3"), ("Digital IO 2 to Digital IO 4", "d2_d4")) if not ctx.state["kit"][key]]
        if joined:
            return Result(
                cid,
                FAIL,
                f"Digital IO {joined[0]} moves Digital IO {5 - joined[0]}, the port of the other cable: the two Digital IO lines are joined, or the kit is not connected as --cabling shows. "
                "The checks of the Digital IO ports do not run, because two outputs could drive one line. Check the kit and the connectors, then run again.",
                details,
                notes,
                table,
            )
        if swapped:
            return Result(cid, FAIL, "The two Digital IO cables are swapped: Digital IO 1 reaches Digital IO 4, and Digital IO 2 reaches Digital IO 3. Move one end of each, then run again.", details, notes, table)
        if missing:
            return Result(
                cid,
                FAIL,
                f"{len(missing)} of the 3 connections of the kit {'do' if len(missing) > 1 else 'does'} not carry its signal: {'; '.join(missing)}. "
                "Check that cable and its connectors, then run again. The checks that need it do not run.",
                details,
                notes,
                table,
            )
        tee = " Analog In 2 follows Analog Out too (a tee)." if follows[2] else ""
        return Result(cid, PASS, f"All 3 connections of the kit carry their signal.{tee}", details, notes, table)

    return _driven(ctx, cid, body)


def _plain_kit(ctx: Context) -> list:
    """The connections of the kit without an AD3, from the catalog."""
    cat = ctx.state.get("catalog") or load_catalog()
    return next((k["connect"] for k in cat["kits"] if k.get("id") == "plain"), [])


def _line_fit(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """(offset, slope, the largest distance of a point from the line) of a least-squares line."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    offset = my - slope * mx
    return offset, slope, max(abs(y - (offset + slope * x)) for x, y in zip(xs, ys))


def _input_problem(i: int, levels: list[int], readings: list[float], calibrated: bool) -> tuple[str, str]:
    """(what is wrong with Analog In `i` against Analog Out, how it reads) for the levels set."""
    offset, slope, residual = _line_fit([float(v) for v in levels], readings)
    how = f"Analog In {i} reads {offset + 0.0:.0f} mV + {slope:.3f} x Analog Out, within {residual:.0f} mV".replace("reads -0 mV", "reads 0 mV")
    if calibrated:
        worst = max(zip(levels, readings), key=lambda lr: abs(lr[1] - lr[0]))
        if abs(worst[1] - worst[0]) > AI_CAL_LIMIT_MV:
            return f"Analog In {i} is calibrated and reads {worst[1]:.0f} mV with Analog Out at {worst[0]} mV (limit {AI_CAL_LIMIT_MV:.0f} mV). Its calibration does not fit, or Analog Out is off.", how
        return "", how + " (calibrated)"
    how += " (not calibrated)"
    if not AI_GAIN_RANGE[0] <= slope <= AI_GAIN_RANGE[1]:
        return f"Analog In {i} follows Analog Out with a slope of {slope:.3f} (expected {AI_GAIN_RANGE[0]:.2f} to {AI_GAIN_RANGE[1]:.2f}). Its input stage or Analog Out has the wrong gain.", how
    if abs(offset) > AI_OFFSET_MAX_MV:
        return f"Analog In {i} reads {offset:.0f} mV with Analog Out at 0 V (limit {AI_OFFSET_MAX_MV} mV).", how
    if residual > AI_FIT_RESIDUAL_MV:
        return f"The readings of Analog In {i} do not lie on a line: one is {residual:.0f} mV off (limit {AI_FIT_RESIDUAL_MV:.0f} mV). Analog Out or the input is not linear, or the cable is loose.", how
    return "", how


def check_analog_out(ctx: Context) -> Result:
    cid = "analog-out"
    no = _no_kit(ctx, cid, ("ao_ai1",))
    if no:
        return no
    tee = ctx.state["kit"]["ao_ai2"]

    def body() -> Result:
        rows, back_wrong, ends = [], [], 0
        readings: dict[int, list[float]] = {1: [], 2: []}
        cal = (False, False)
        boot = None
        for mv in AO_LEVELS_MV:
            _set_ao(ctx, mv)
            back = _ao_back(ctx, f"{mv} mV")
            boot = back
            ai = _ai_mv(ctx, f"Analog Out {mv} mV")
            cal = ai["cal"]
            ends += ai["end1"] + (ai["end2"] if tee else 0)
            for i in (1, 2):
                readings[i].append(ai[f"ai{i}"])
            if abs(back["mv"] - mv) > AO_BACK_MV:
                back_wrong.append(f"{mv} mV reads back as {back['mv']} mV")
            rows.append([f"{mv} mV", f"{back['mv']} mV", f"{ai['ai1']:.0f} mV (sd {ai['sd1']:.0f})", f"{ai['ai2']:.0f} mV (sd {ai['sd2']:.0f})" if tee else "not connected to Analog Out"])
        _set_ao(ctx, 0)
        table = {"head": ["Analog Out set", "Reads back", "Analog In 1", "Analog In 2"], "rows": rows}
        details = []
        if boot and boot["boot_status"] is not None:
            details.append(("Analog Out converter at start-up", "answered" if boot["boot_status"] & records.AO_BOOT_DAC_ANSWERED else "did not answer"))
            details.append(("Power-on level of Analog Out", f"{boot['default_mv']} mV"))
        problems, hows = [], []
        for i in (1, 2) if tee else (1,):
            problem, how = _input_problem(i, list(AO_LEVELS_MV), readings[i], cal[i - 1])
            hows.append(how)
            if problem:
                problems.append(problem)
        details += [(f"Analog In {i + 1} against Analog Out", how) for i, how in enumerate(hows)]
        if back_wrong:
            return Result(cid, FAIL, f"Analog Out does not hold the value set: {'; '.join(back_wrong)} (limit {AO_BACK_MV} mV).", details, table=table)
        if boot and boot["power_down"]:
            return Result(cid, FAIL, "The converter of Analog Out reports that its output is switched off (power-down bits set).", details, table=table)
        if ends:
            return Result(cid, FAIL, f"{ends} samples of Analog In were at an end of the converter's range while Analog Out was between 0 and 5 V. The input clips.", details, table=table)
        if problems:
            return Result(cid, FAIL, " ".join(problems), details, table=table)
        notes = ["Without an AD3 the true voltage of Analog Out is not measured: the check shows that the output moves an input as a line. A calibration of the inputs needs a meter or an AD3."]
        return Result(cid, PASS, f"Analog Out reads back each of {len(AO_LEVELS_MV)} levels within {AO_BACK_MV} mV. {hows[0]}.", details, notes, table)

    return _driven(ctx, cid, body)


def check_analog_in(ctx: Context) -> Result:
    cid = "analog-in"
    no = _no_kit(ctx, cid, ("ao_ai1",))
    if no:
        return no
    tee = ctx.state["kit"]["ao_ai2"]

    def body() -> Result:
        rows = []
        worst, at_end = 0.0, []
        last = None
        for mv in (0, 2500):
            _set_ao(ctx, mv)
            ai = _ai_mv(ctx, f"Analog Out {mv} mV")
            # The single reading is one conversion, and one conversion can be 3 standard
            # deviations off (bench: 22 to 31 mV at 0 V). So it is read AI_SINGLE_READS times,
            # and the median is compared.
            reads = [ctx.read(records.decode_analog_in, m.get_analog_in(), f"Analog In, one reading (Analog Out {mv} mV)") for _ in range(AI_SINGLE_READS)]
            if any(r is None for r in reads):
                return Result(cid, FAIL, "The controller did not give a reading of Analog In (0xA4).")
            one = dict(reads[-1])
            for i in (1, 2):
                one[f"ain{i}_mv"] = sorted(r[f"ain{i}_mv"] for r in reads)[len(reads) // 2]
                one[f"over{i}"] = any(r[f"over{i}"] for r in reads)
            last = one
            for i in (1, 2) if tee else (1,):
                worst = max(worst, abs(one[f"ain{i}_mv"] - ai[f"ai{i}"]))
                if one[f"over{i}"] or ai[f"end{i}"]:
                    at_end.append(f"Analog In {i} with Analog Out at {mv} mV")
            rows.append([f"{mv} mV", f"{one['ain1_mv']} mV", f"{ai['ai1']:.0f} mV", f"{one['ain2_mv']} mV", f"{ai['ai2']:.0f} mV"])
        _set_ao(ctx, 0)
        table = {"head": ["Analog Out", f"Analog In 1, median of {AI_SINGLE_READS} readings", "Analog In 1, mean of 1 ms samples", f"Analog In 2, median of {AI_SINGLE_READS} readings", "Analog In 2, mean of 1 ms samples"], "rows": rows}
        cal = [("calibrated" if last[f"cal{i}"] else "not calibrated") for i in (1, 2)]
        details = [
            ("Analog In 1", cal[0]),
            ("Analog In 2", cal[1] + ("" if tee else "; it does not follow Analog Out (a light sensor, or nothing), so its level is not judged")),
            ("Converter", "12 bits" if last["bits12"] else "10 bits"),
        ]
        if at_end:
            return Result(cid, FAIL, f"An input is at an end of its converter's range with 0 to 2.5 V on it: {'; '.join(at_end)}.", details, table=table)
        if worst > AI_PATHS_MV:
            return Result(cid, FAIL, f"The single reading of an input and the mean of its 1 ms samples differ by {worst:.0f} mV (limit {AI_PATHS_MV:.0f} mV). The two ways to read Analog In do not agree.", details, table=table)
        notes = []
        if not (last["cal1"] and last["cal2"]):
            notes.append("An input that is not calibrated reads on the nominal scale of the board: see Analog In calibration check.")
        if not tee and last["over2"]:
            notes.append("Analog In 2 is at an end of its range. With nothing connected that is expected.")
        both = "Both inputs" if tee else "Analog In 1"
        return Result(cid, PASS, f"{both} read, and the single reading agrees with the 1 ms samples within {worst:.0f} mV. Analog In 1 is {cal[0]}, Analog In 2 is {cal[1]}.", details, notes, table)

    return _driven(ctx, cid, body)


def check_analog_cal(ctx: Context) -> Result:
    """Read only: the stored calibration against the nominal scale of the board."""
    cid = "analog-cal-check"
    info = ctx.state.get("info") or {}
    if not info.get("capability", 0) & CAP_AI_CAL:
        return Result(cid, NOT_RUN, "This firmware does not list the calibration of Analog In (capability bit 6).")
    r = ctx.ask(m.get_analog_cal(), "Analog In calibration record")
    rec = records.decode_analog_cal(r)
    if rec is None:
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused to give the calibration record ({_refused(r)}).")
        if not r["payload"] or r["payload"][0] == records.ANALOG_CAL_VERSION:
            # No record at all, or the version the script knows and it cannot be read: the
            # rule of Context.read. Only a record that names another version is a CHECK.
            why = records.reason(records.decode_analog_cal, r)
            ctx.fault(f"Analog In calibration record: the reply does not decode ({why})")
            says = f"says version {records.ANALOG_CAL_VERSION}, has {len(r['payload'])} bytes" if r["payload"] else "is empty"
            return Result(cid, FAIL, f"The calibration record {says} and cannot be read ({why}). The run stops here.")
        return Result(cid, CHECK, f"The calibration record of this firmware is not the one this script knows (version {r['payload'][0]}, {len(r['payload'])} bytes; the script knows version {records.ANALOG_CAL_VERSION}).")
    rows, bad, todo = [], [], []
    for i, ch in enumerate(rec["channels"], start=1):
        if not ch["valid"]:
            rows.append([f"Analog In {i}", "none stored", "", "", "", ""])
            todo.append(f"Analog In {i} has no stored calibration")
            continue
        span = ch["raw_b"] - ch["raw_a"]
        if span == 0 or ch["mv_b"] == ch["mv_a"]:
            rows.append([f"Analog In {i}", "stored", f"{ch['mv_a']} mV and {ch['mv_b']} mV", "", "", "its two points are the same"])
            bad.append(f"the two points of Analog In {i} are the same {'reading' if span == 0 else 'voltage'}")
            continue
        if ch["method"] not in records.ANALOG_CAL_METHODS:
            todo.append(f"Analog In {i} was calibrated with method {ch['method']}, which this script does not know")
        gain = (ch["mv_b"] - ch["mv_a"]) / span
        zero = ch["raw_a"] - ch["mv_a"] / gain
        ratio = gain / records.AI_NOMINAL_MV_PER_COUNT
        limit = records.ANALOG_CAL_GAIN_TOLERANCE.get(ch["method"], 0.05)
        when = time.strftime("%Y-%m-%d", time.gmtime(ch["unix_time"])) if ch["unix_time"] else "no date"
        verdict = "within the limits"
        if abs(ratio - 1) > limit:
            verdict = f"gain {100 * (ratio - 1):+.1f} % from nominal (limit {100 * limit:.0f} %)"
            bad.append(f"the gain of Analog In {i} is {100 * (ratio - 1):+.1f} % from the nominal one (limit {100 * limit:.0f} %)")
        elif abs(zero - records.AI_NOMINAL_ZERO_COUNTS) > CAL_ZERO_COUNTS:
            verdict = f"zero {zero - records.AI_NOMINAL_ZERO_COUNTS:+.0f} counts from nominal (limit {CAL_ZERO_COUNTS:.0f})"
            bad.append(f"the zero of Analog In {i} is {zero - records.AI_NOMINAL_ZERO_COUNTS:+.0f} counts from the nominal one (limit {CAL_ZERO_COUNTS:.0f})")
        method = records.ANALOG_CAL_METHODS.get(ch["method"], "method " + str(ch["method"]))
        rows.append([f"Analog In {i}", f"{method}, {when}", f"{ch['mv_a']} mV and {ch['mv_b']} mV", f"{gain:.3f} mV per count ({100 * (ratio - 1):+.1f} %)", f"{zero:.0f} counts", verdict])
        if ch["held_a"] or ch["held_b"]:
            todo.append(f"a calibration point of Analog In {i} waits in the controller's memory (another program started a calibration and did not finish it)")
    table = {"head": ["Input", "Calibration", "Points", "Gain", "Zero", "Against the nominal scale"], "rows": rows}
    details = [
        ("Nominal scale", f"{records.AI_NOMINAL_MV_PER_COUNT:.3f} mV per count, zero at {records.AI_NOMINAL_ZERO_COUNTS:.0f} counts ({rec['adc_bits']} bits)"),
        ("Copy on the SD card", "written" if rec["sd_copy_written"] else "not written"),
    ]
    if rec["ch2_repeat"]:
        todo.append("the points of Analog In 2 were taken on the other converter: repeat its calibration")
    if rec["one_good_copy"]:
        todo.append("only one of the two stored copies of the record is good")
    if bad:
        return Result(cid, FAIL, f"The stored calibration does not fit the board: {'; '.join(bad)}. Repeat the calibration in Arena Studio.", details, table=table)
    if todo:
        text = "; ".join(todo)
        # Stored points stay in force, also the points the firmware marks "to be repeated".
        # Only an input with no stored calibration reads on the nominal scale.
        none = [str(i) for i, ch in enumerate(rec["channels"], start=1) if not ch["valid"]]
        until = f"Analog In {' and '.join(none)} read{'s' if len(none) == 1 else ''} on the nominal scale of the board" if none else "the stored calibration stays in force"
        return Result(cid, CHECK, f"{text[0].upper()}{text[1:]}. Calibrate in Arena Studio (the extended run of this script will do it with an AD3). Until then {until}.", details, table=table)
    return Result(cid, PASS, "A calibration is stored for both inputs, and each is within the limits of the nominal scale.", details, table=table)


def _drive_12(ctx: Context) -> None:
    for port in (1, 2):
        _must(ctx, m.set_dio_role(port, records.ROLE_OUT), f"Digital IO {port}: output", drives=True)


def _one_end_drives(ctx: Context, roles: list | None = None, pair: dict | None = None, want_12_out: bool = False) -> None:
    """Called with what a check just read while it drives one end of the kit's cables. The
    other end must still be inputs. When it is not, the script did not make it so: another
    program is using the controller, or it restarted. The run ends here, and the ports are
    made inputs (see _driven)."""
    problem = ""
    if want_12_out and pair is not None and pair["mode_code"] != records.DIO34_INPUTS:
        problem = "Digital IO 3 and 4 are outputs while Digital IO 1 and 2 drive"
    if not want_12_out and roles is not None:
        out = [str(r["port"]) for r in roles if r["role_code"] != records.ROLE_IN]
        if out:
            problem = f"Digital IO {' and '.join(out)} {'is an output' if len(out) == 1 else 'are outputs'} while Digital IO 3 and 4 drive"
    if problem:
        ctx.fault(f"{problem}: both ends of a cable drive, and the script did not set that")
        raise _Refused(f"{problem}: both ends of a cable drive. The script did not set that, so another program is using the controller, or it restarted. Nothing more is driven.")


def _drive_34(ctx: Context) -> None:
    """Digital IO 3 and 4 as outputs. Ports 1 and 2 must read back as inputs first: each is
    joined to port 3 or 4 by a cable."""
    for port in _roles(ctx, "before ports 3 and 4 drive"):
        if port["role_code"] != records.ROLE_IN:
            raise _Refused(f"Digital IO {port['port']} is not an input ({port['role']}), so Digital IO 3 and 4 were not made outputs.")
    _must(ctx, m.set_dio34(records.DIO34_OUTPUTS), "Digital IO 3 and 4: outputs", drives=True)


def check_dio_12_out(ctx: Context) -> Result:
    cid = "dio-12-out"
    no = _no_kit(ctx, cid, ("d1_d3", "d2_d4"))
    if no:
        return no

    def body() -> Result:
        _drive_12(ctx)
        rows, wrong = [], []
        for s1, s2 in DIO_LEVELS:
            _must(ctx, m.set_digital_out(1, s1), f"Digital IO 1 {_level_text(s1)}", drives=True)
            _must(ctx, m.set_digital_out(2, s2), f"Digital IO 2 {_level_text(s2)}", drives=True)
            time.sleep(DIO_SETTLE_S)
            roles, pair = _roles(ctx, "levels"), _pair(ctx, "levels")
            _one_end_drives(ctx, pair=pair, want_12_out=True)
            back, far = (roles[0]["level"], roles[1]["level"]), (pair["level3"], pair["level4"])
            ok = back == (s1, s2) and far == (s1, s2) and all(r["role_code"] == records.ROLE_OUT for r in roles)
            rows.append([f"{_level_text(s1)}, {_level_text(s2)}", f"{_level_text(back[0])}, {_level_text(back[1])}", f"{_level_text(far[0])}, {_level_text(far[1])}", "ok" if ok else "WRONG"])
            if not ok:
                wrong.append(f"set {_level_text(s1)}, {_level_text(s2)}: read back {_level_text(back[0])}, {_level_text(back[1])}; Digital IO 3 and 4 read {_level_text(far[0])}, {_level_text(far[1])}")
        table = {"head": ["Digital IO 1, 2 set", "Read back", "Digital IO 3, 4 read", "Result"], "rows": rows}
        if wrong:
            return Result(cid, FAIL, f"Digital IO 1 and 2 as outputs: {len(wrong)} of {len(DIO_LEVELS)} steps are wrong. First: {wrong[0]}.", table=table)
        return Result(cid, PASS, f"Digital IO 1 and 2 drive both levels: all {len(DIO_LEVELS)} steps read back and reach Digital IO 3 and 4.", table=table)

    return _driven(ctx, cid, body)


def check_dio_12_in(ctx: Context) -> Result:
    cid = "dio-12-in"
    no = _no_kit(ctx, cid, ("d1_d3", "d2_d4"))
    if no:
        return no

    def body() -> Result:
        _drive_34(ctx)
        rows, wrong = [], []
        for s3, s4 in DIO_LEVELS:
            _must(ctx, m.set_digital_out(3, s3), f"Digital IO 3 {_level_text(s3)}", drives=True)
            _must(ctx, m.set_digital_out(4, s4), f"Digital IO 4 {_level_text(s4)}", drives=True)
            time.sleep(DIO_SETTLE_S)
            roles = _roles(ctx, "levels")
            _one_end_drives(ctx, roles=roles)
            got = (roles[0]["level"], roles[1]["level"])
            ok = got == (s3, s4) and all(r["role_code"] == records.ROLE_IN for r in roles)
            rows.append([f"{_level_text(s3)}, {_level_text(s4)}", f"{_level_text(got[0])}, {_level_text(got[1])}", "ok" if ok else "WRONG"])
            if not ok:
                wrong.append(f"Digital IO 3, 4 driven {_level_text(s3)}, {_level_text(s4)}: Digital IO 1, 2 read {_level_text(got[0])}, {_level_text(got[1])}")
        table = {"head": ["Digital IO 3, 4 driven", "Digital IO 1, 2 read", "Result"], "rows": rows}
        if wrong:
            return Result(cid, FAIL, f"Digital IO 1 and 2 as inputs: {len(wrong)} of {len(DIO_LEVELS)} steps are wrong. First: {wrong[0]}.", table=table)
        return Result(cid, PASS, f"Digital IO 1 and 2 follow the level driven into them: all {len(DIO_LEVELS)} steps.", table=table)

    return _driven(ctx, cid, body)


def check_dio_34(ctx: Context) -> Result:
    cid = "dio-34"
    no = _no_kit(ctx, cid, ("d1_d3", "d2_d4"))
    if no:
        return no

    def body() -> Result:
        rows, wrong, unsure = [], [], []
        # 1. as inputs, a level on port 3 is refused: the pair has one direction, and nothing changes it but its own command
        r = ctx.ask(m.set_digital_out(3, 1), "Digital IO 3 high while the pair is inputs (must be refused)", drives_output=True)
        pair = _pair(ctx, "after the refused level")
        refused = not r["ok"] and pair["mode_code"] == records.DIO34_INPUTS
        if refused and "input" not in records.refusal_text(r).lower():
            unsure.append(f"the level on Digital IO 3 was refused, and the answer does not name the direction ({_refused(r)})")
        rows.append(["inputs", "Digital IO 3 high", "refused, still inputs" if refused else "ACCEPTED", "ok" if refused else "WRONG"])
        if not refused:
            wrong.append("a level on Digital IO 3 was accepted while the pair was inputs")
            return Result(cid, FAIL, "The controller took a level for Digital IO 3 while Digital IO 3 and 4 were inputs. The pair must change direction only by its own command.", table={"head": HEAD_34, "rows": rows})
        # 2. as inputs they follow ports 1 and 2
        _drive_12(ctx)
        for s1, s2 in ((1, 0), (0, 1), (0, 0)):
            _must(ctx, m.set_digital_out(1, s1), f"Digital IO 1 {_level_text(s1)}", drives=True)
            _must(ctx, m.set_digital_out(2, s2), f"Digital IO 2 {_level_text(s2)}", drives=True)
            time.sleep(DIO_SETTLE_S)
            pair = _pair(ctx, "as inputs")
            _one_end_drives(ctx, pair=pair, want_12_out=True)
            got = (pair["level3"], pair["level4"])
            ok = got == (s1, s2) and pair["mode_code"] == records.DIO34_INPUTS
            rows.append(["inputs", f"Digital IO 1, 2 driven {_level_text(s1)}, {_level_text(s2)}", f"read {_level_text(got[0])}, {_level_text(got[1])}", "ok" if ok else "WRONG"])
            if not ok:
                wrong.append(f"as inputs, with Digital IO 1, 2 driven {_level_text(s1)}, {_level_text(s2)} they read {_level_text(got[0])}, {_level_text(got[1])}")
        for port in (1, 2):
            _must(ctx, m.set_dio_role(port, records.ROLE_IN), f"Digital IO {port}: input")
        # 3. as outputs: the level reads back, and it reaches ports 1 and 2
        _drive_34(ctx)
        for s3, s4 in DIO_LEVELS:
            _must(ctx, m.set_digital_out(3, s3), f"Digital IO 3 {_level_text(s3)}", drives=True)
            _must(ctx, m.set_digital_out(4, s4), f"Digital IO 4 {_level_text(s4)}", drives=True)
            time.sleep(DIO_SETTLE_S)
            pair, roles = _pair(ctx, "as outputs"), _roles(ctx, "as outputs")
            _one_end_drives(ctx, roles=roles)
            back, far = (pair["level3"], pair["level4"]), (roles[0]["level"], roles[1]["level"])
            ok = back == (s3, s4) and far == (s3, s4) and pair["mode_code"] == records.DIO34_OUTPUTS
            rows.append(["outputs", f"set {_level_text(s3)}, {_level_text(s4)}", f"read back {_level_text(back[0])}, {_level_text(back[1])}; Digital IO 1, 2 read {_level_text(far[0])}, {_level_text(far[1])}", "ok" if ok else "WRONG"])
            if not ok:
                wrong.append(f"as outputs set {_level_text(s3)}, {_level_text(s4)}: read back {_level_text(back[0])}, {_level_text(back[1])}; Digital IO 1, 2 read {_level_text(far[0])}, {_level_text(far[1])}")
        table = {"head": HEAD_34, "rows": rows}
        notes = ["Counting pulses on Digital IO 3 and 4 (100 edges in, 100 counted) is a check of its own and is not built yet."]
        if wrong:
            return Result(cid, FAIL, f"Digital IO 3 and 4: {len(wrong)} steps are wrong. First: {wrong[0]}.", notes=notes, table=table)
        if unsure:
            return Result(cid, CHECK, f"Digital IO 3 and 4 follow as inputs and drive both levels as outputs. One step was not judged: {unsure[0]}. Run again.", notes=notes, table=table)
        return Result(cid, PASS, "Digital IO 3 and 4 follow as inputs and drive both levels as outputs. A level sent while they were inputs was refused.", notes=notes, table=table)

    return _driven(ctx, cid, body)


HEAD_34 = ["Digital IO 3 and 4", "Step", "Seen", "Result"]


def _pwm(ctx: Context, what: str) -> dict:
    rec = ctx.read(records.decode_dio34_pwm, m.get_dio34_pwm(), f"PWM on Digital IO 3 and 4 ({what})")
    if rec is None:
        raise _Refused(f"The controller did not give the PWM record ({what}).")
    return rec


def _set_pwm(ctx: Context, frame: m.Request, what: str, drives: bool = True) -> dict:
    r = ctx.ask(frame, what, drives_output=drives)
    rec = records.decode_dio34_pwm(r)
    if rec is None:
        if r["ok"]:  # the rule of Context.read: accepted, and the script cannot read the record
            ctx.fault(f"{what}: the reply does not decode")
            raise LinkError(f"{what}: the reply does not decode")
        raise _Refused(f"The controller refused: {what} ({_refused(r)}).")
    return rec


def _watch_12(ctx: Context, seconds: float, what: str) -> list[tuple[float, int, int, float]]:
    """(time of the reply, level of Digital IO 1, level of Digital IO 2, time the request left),
    read about 400 times a second. The controller read the levels at some moment between the
    two times: that is all this computer knows of when.
    The pause between two reads changes from read to read (1.0 to 2.0 ms), so the reads do not
    fall on one phase of a PWM period. (Read as fast as a real link gives, one run sent 54,000
    of these requests and its trace took 10 MB: bench, 2026-12-30.)"""

    def judge(r: dict) -> str:
        return "" if records.decode_dio_role(r) else ("refused" if not r["ok"] else "does not decode")

    out = []
    t0 = time.monotonic()
    while True:
        sent = time.monotonic() - t0
        r = ctx.ask(m.get_dio_role(), what, keep=6, judge=judge)
        roles = records.decode_dio_role(r)
        if roles is None:
            if r["ok"]:
                ctx.fault(f"{what}: the reply does not decode")
                raise LinkError(f"{what}: the reply does not decode")
            raise _Refused(f"The controller did not give the levels of Digital IO 1 and 2 ({what}).")
        _one_end_drives(ctx, roles=roles)  # ports 3 and 4 drive while this watches: ports 1 and 2 must be inputs
        t = time.monotonic() - t0
        out.append((t, roles[0]["level"], roles[1]["level"], sent))
        if t >= seconds:
            return out
        time.sleep(WATCH_PAUSE_S + (len(out) * 0.000137) % WATCH_PAUSE_S)


def _edges(samples: list[tuple], port: int) -> tuple[int, float]:
    """(rising edges, the share of the reads that were high) of Digital IO `port` (1 or 2)."""
    levels = [x[port] for x in samples]
    return sum(1 for a, b in zip(levels, levels[1:]) if not a and b), sum(levels) / len(levels)


def _read_times(samples: list[tuple]) -> tuple[list[float], list[float], list[float]]:
    """(reply, sent, spans) of the samples of _watch_12. The controller read the levels of a
    sample at some moment between `sent` and `reply`, so two reads next to each other are at
    most `span` apart: from the request of the first to the reply of the second. A sample
    without its fourth value is taken as sent when the reply before it came, which is the
    earliest it can be."""
    reply = [x[0] for x in samples]
    sent = [x[3] if len(x) > 3 else (reply[i - 1] if i else 0.0) for i, x in enumerate(samples)]
    return reply, sent, [reply[i + 1] - sent[i] for i in range(len(samples) - 1)]


def _edge_verdict(samples: list[tuple], port: int, duty: int, period_us: int, seconds: float) -> dict:
    """What the reads of the other end of a cable show of a slow PWM. No clock and no link:
    `samples` are (time of the reply, level of port 1, level of port 2, time the request
    left), `duty` is in tenths of a percent, `seconds` the time the watch was asked to take.

    {"verdict": "ok" | "wrong" | "unsure", "qualified", "rough", "why": [..], "pulses",
     "high_ms": (least, most) | None, "low_ms", "period_ms", "periods", "share_lo",
     "share_hi", "longest_ms", "window_s", "at_limit", "marginal"}

    The reads are cut into runs of one level. A run has a least time (request of its last
    read less reply of its first) and, when the reads before and after it have the other
    level, a most time. A rising edge lies between the last low read and the first high one.

    "wrong": no PWM in tolerance gives these reads. In tolerance means every period within
    PWM_RATE_TOLERANCE of the one set and a duty within PWM_SHARE_TOLERANCE of the one set,
    both at once. Such a PWM has no part shorter or longer than `band` says, so: a run that
    is longer than the longest part, a part that is shorter than the shortest, rising edges
    that no set of periods in tolerance fits (each edge is known to lie in a window; the
    windows of a chain are taken together, so errors that add up show), or a high time out
    of tolerance whatever happened in the time not known. A gap in the reads
    that can hold a whole part of a PWM in tolerance ends a run and ends a chain of edges:
    nothing is concluded across it.

    "ok": a statement about the line, so it needs a qualified watch: the whole time asked
    for, with no two reads further apart than PWM_RESOLVE_S (from the request of one to the
    reply of the next). Then every part of the waveform that is longer than PWM_RESOLVE_S
    was read at least once, whatever the waveform is. In that watch nothing is "wrong",
    every whole pulse and gap is in tolerance by its least and its most time (one whose
    bounds reach over a limit is not), the mean period between the first rising edge and the
    last is in tolerance, and the high time is in tolerance whatever happened between a low
    and a high read. A part shorter than PWM_RESOLVE_S may not be seen, and one period alone
    is known only to about two read times: that is the resolution, and the report says so.

    Else "unsure". Taking reads away makes runs shorter and bounds wider, or ends the
    qualification: "ok" and "wrong" can become "unsure". They cannot become each other, but
    for a fault under the resolution: a part shorter than PWM_RESOLVE_S, or single periods
    that are out by less than the windows of their edges and cancel over a few periods
    (the mean period and the high time are still right then)."""
    period_s = period_us / 1e6
    d, tol, rate = duty / 1000, PWM_SHARE_TOLERANCE, PWM_RATE_TOLERANCE
    # The shortest and the longest part in tolerance, by level: the least duty at the shortest period, the most at the longest.
    band = {1: ((d - tol) * period_s * (1 - rate), (d + tol) * period_s * (1 + rate)), 0: ((1 - d - tol) * period_s * (1 - rate), (1 - d + tol) * period_s * (1 + rate))}
    short = min(band[0][0], band[1][0])
    levels = [1 if x[port] else 0 for x in samples]
    reply, sent, spans = _read_times(samples)
    n = len(samples)
    longest = max([reply[0]] + spans)
    window = (max(0.0, sent[-1] - reply[0]), reply[-1] - sent[0])  # the least and the most time from the first read to the last
    qualified = n >= 2 and longest < PWM_RESOLVE_S and window[0] >= seconds - 2 * PWM_RESOLVE_S
    # runs of one level: (first read, last read, level). A PWM in tolerance keeps its level between two reads of a run.
    runs, first = [], 0
    for i in range(n):
        if i == n - 1 or levels[i + 1] != levels[i] or spans[i] >= band[1 - levels[i]][0]:
            runs.append((first, i, levels[i]))
            first = i + 1

    def joined(a: tuple, b: tuple) -> bool:
        """Runs next to each other: the level changed once between them, in a span too short to hold more."""
        return a[2] != b[2] and spans[a[1]] < short

    name = {1: "high", 0: "low"}
    why, known, whole, at_limit, marginal = [], [0.0, 0.0], {0: [], 1: []}, 0, 0
    for k, (f, end, v) in enumerate(runs):
        least = max(0.0, sent[end] - reply[f])
        known[v] += least
        if least > band[v][1]:
            why.append(f"{name[v]} for {least * 1000:.0f} ms or more from {reply[f]:.2f} s (the longest {name[v]} part in tolerance is {band[v][1] * 1000:.0f} ms)")
        if 0 < k < len(runs) - 1 and joined(runs[k - 1], runs[k]) and joined(runs[k], runs[k + 1]):
            most = reply[runs[k + 1][0]] - sent[runs[k - 1][1]]
            whole[v].append((least, most))
            if most < band[v][0]:
                why.append(f"{name[v]} for less than {most * 1000:.0f} ms at {reply[f]:.2f} s (the shortest {name[v]} part in tolerance is {band[v][0] * 1000:.0f} ms)")
            elif least <= band[v][1] and not (band[v][0] <= least and most <= band[v][1]):
                at_limit += 1  # its bounds reach over a limit: this part is not shown to be in tolerance, and not shown to be out
                if spans[runs[k - 1][1]] < PWM_RESOLVE_S and spans[end] < PWM_RESOLVE_S:
                    marginal += 1  # ... and both its ends were read closely: no pause made this, so a watch made again does not undo it
    # chains of rising edges with nothing hidden between them: [(earliest, latest), ...]
    chains, at = [], None
    for k in range(1, len(runs)):
        a, b = runs[k - 1], runs[k]
        if not (a[2] == 0 and b[2] == 1 and joined(a, b)):
            continue
        edge = (sent[a[1]], reply[b[0]])
        if at is not None and k == at + 2 and joined(runs[at], runs[at + 1]):
            chains[-1].append(edge)
        else:
            chains.append([edge])
        at = k
    best, period_v = None, "unsure"
    for chain in chains:
        if len(chain) < 2:
            continue
        m = len(chain) - 1
        lo, hi = (chain[-1][0] - chain[0][1]) / m, (chain[-1][1] - chain[0][0]) / m
        if lo > period_s * (1 + rate) or hi < period_s * (1 - rate):
            period_v = "wrong"
            why.append(f"{m} period{'s' if m > 1 else ''} of {lo * 1000:.1f} to {hi * 1000:.1f} ms from {chain[0][0]:.2f} s ({period_us / 1000:.0f} ms set)")
        # Is there one time for each rising edge, inside its window, with every period in
        # tolerance? `fit` is where the edge can be, given all the edges before it; `a` and `b`
        # are the edges that its earliest and its latest time come from. No time left: the
        # periods between that edge and this one are too short or too long, however the
        # edges lie in their windows. Said once for a chain.
        p_min, p_max = period_s * (1 - rate), period_s * (1 + rate)
        fit, a, b, said = chain[0], 0, 0, False
        for i in range(1, len(chain)):
            e = chain[i]
            early, late = fit[0] + p_min, fit[1] + p_max
            if e[0] > late or e[1] < early:
                j = b if e[0] > late else a
                k, lo_k, hi_k = i - j, e[0] - chain[j][1], e[1] - chain[j][0]
                period_v = "wrong"
                if not said:
                    why.append(
                        f"one period of {lo_k * 1000:.0f} to {hi_k * 1000:.0f} ms at {chain[j][0]:.2f} s ({period_us / 1000:.0f} ms set)"
                        if k == 1
                        else f"{k} periods that took {lo_k * 1000:.0f} to {hi_k * 1000:.0f} ms from {chain[j][0]:.2f} s ({k * p_min * 1000:.0f} to {k * p_max * 1000:.0f} ms in tolerance)"
                    )
                said, fit, a, b = True, e, i, i
                continue
            if e[0] >= early:
                a = i
            if e[1] <= late:
                b = i
            fit = (max(e[0], early), min(e[1], late))
        if best is None or m > best[0]:
            best = (m, lo, hi)
    if period_v != "wrong" and best and best[0] >= PWM_MIN_PERIODS and period_s * (1 - rate) <= best[1] and best[2] <= period_s * (1 + rate):
        period_v = "ok"
    share_lo, share_hi = (known[1] / window[1], 1 - known[0] / window[1]) if window[1] > 0 else (0.0, 1.0)
    # A window that is not a whole number of periods changes the share of a good PWM by this at most (d (1 - d) period / window).
    part = 0.25 * period_s * (1 + rate) / window[0] if window[0] > 0 else 1.0
    if share_hi < d - tol - part or share_lo > d + tol + part:
        duty_v = "wrong"
        why.append(f"high for {100 * share_lo:.0f} to {100 * share_hi:.0f} % of the time ({duty / 10:.0f} % set)")
    else:
        duty_v = "ok" if d - tol + part <= share_lo and share_hi <= d + tol - part else "unsure"
        if duty_v == "unsure" and share_hi - share_lo <= tol:
            marginal += 1  # the high time is known closely and is not shown to be inside: no pause made this
    if why:
        verdict = "wrong"
    else:
        verdict = "ok" if qualified and len(chains) == 1 and period_v == duty_v == "ok" and not at_limit else "unsure"

    def spread(parts: list) -> tuple | None:
        return (min(x[0] for x in parts) * 1000, max(x[1] for x in parts) * 1000) if parts else None

    return {
        "verdict": verdict, "qualified": qualified, "why": why, "pulses": len(whole[1]), "high_ms": spread(whole[1]), "low_ms": spread(whole[0]),
        "period_ms": (best[1] * 1000, best[2] * 1000) if best else None, "periods": best[0] if best else 0, "share_lo": share_lo, "share_hi": share_hi,
        "longest_ms": longest * 1000, "window_s": window, "at_limit": at_limit, "marginal": marginal,
        # reads too far apart, or so slow that a part, the high time or the period is known only roughly: a repeat can help
        "rough": not qualified or share_hi - share_lo > tol or best is None or best[2] - best[1] > rate * period_s or any(most - least > tol * period_s for v in whole for least, most in whole[v]),
    }  # fmt: skip


def _sample_verdict(share: float, reads: int, duty: float = 0.5) -> str:
    """"ok" | "wrong" | "unsure" for the share of high reads at the fast period. The reads are
    slower than the period, so the share is a sample of the duty, not a measurement: in
    tolerance is ok, more than twice the tolerance out is wrong, between them (or with too
    few reads) it is not judged."""
    if reads < PWM_SHARE_READS:
        return "unsure"
    off_by = abs(share - duty)
    return "ok" if off_by <= PWM_SHARE_TOLERANCE + 1e-9 else ("wrong" if off_by > 2 * PWM_SHARE_TOLERANCE + 1e-9 else "unsure")


def _stayed_low(samples: list[tuple]) -> str:
    """"low" | "high" | "unsure": did Digital IO 1 and 2 stay low while they were watched. One
    high read is "high". "low" needs enough reads, close enough together that a pulse of the
    slow PWM cannot fall between two."""
    if any(x[1] or x[2] for x in samples):
        return "high"
    reply, _sent, spans = _read_times(samples)
    return "low" if len(samples) >= PWM_QUIET_READS and max([reply[0]] + spans) < PWM_QUIET_GAP_S else "unsure"


def _count_verdict(periods: int, lo: float, hi: float, absolute: float = 0.0, relative: float = 0.0) -> str:
    """"ok" | "wrong" | "unsure" for the periods the controller counted between two of its
    counts. The time between them is known only within bounds (`lo` to `hi`, in periods): the
    controller took each count at some moment while this computer waited for the reply. "ok"
    needs the count within the tolerance for every time in the bounds, "wrong" needs it out
    of tolerance for every such time. A pause of this computer widens the bounds, so it can
    give "unsure", never "ok"."""

    def least(x: float) -> float:
        return x * (1 - relative) - absolute

    def most(x: float) -> float:
        return x * (1 + relative) + absolute

    if least(hi) <= periods <= most(lo):
        return "ok"
    if periods < least(lo) or periods > most(hi):
        return "wrong"
    return "unsure"


def _pwm_differs(rec: dict, expect: dict) -> list[str]:
    """What in a PWM record is not as `expect` says. A value of None is not known and not judged."""
    return [f"{PWM_STATE[k]} {int(rec[k])}, not {int(v)}" for k, v in expect.items() if v is not None and rec[k] != v]


def check_dio_34_pwm(ctx: Context) -> Result:
    cid = "dio-34-pwm"
    no = _no_kit(ctx, cid, ("d1_d3", "d2_d4"))
    if no:
        return no

    # What the PWM record must be, built from the commands of this check (never from a reply). None: not known.
    expect = {"present": True, "outputs": True, "running": False, "timed_out": False, "duty3": None, "duty4": None, "period_us": None}

    def body() -> Result:
        found = _pwm(ctx, "as found")
        try:
            # the two commands of the way back, built before anything is changed: the way
            # back must not depend on a builder
            back = (m.set_dio34_pwm(3, 0, found["period_us"]), m.set_dio34_pwm(4, 0))
        except ValueError:  # the script could not set this period back, so it changes nothing
            return Result(cid, FAIL, f"The PWM record gives a period of {found['period_us']} us, which the firmware cannot have (100 us to 1 s). Nothing was driven.")
        try:
            res = counted(found)
        finally:
            problem = period_back(found, back)
        if problem and res.status != FAIL:
            return Result(cid, FAIL, f"The period of the PWM could not be set back to the {found['period_us']} us it had before this check: {problem}.", res.details, res.notes, res.table)
        return res

    def period_back(found: dict, back: tuple) -> str:
        """Both duties 0 and the period as it was found, on every way out: a program that sets
        a duty alone gets the frequency it had before this check, and a duty that stayed set
        would run again as soon as the pair is made outputs. Never raises. '' when done."""
        try:
            if not ctx.state.get("own_outputs"):
                ctx.state.pop("pwm_period_found", None)  # the pair was never made outputs, so no PWM command was taken
                return ""
            if ctx.halted:
                return ""  # nothing more is sent: the period may stay changed, and the report says so (pwm_period_found)
            if "pwm_period_found" not in ctx.state:
                # No command with a period was tried, so the period is as it was. The period this
                # check only read is not written: a wrong read would change the controller.
                return ""
            want = {"present": True, "outputs": True, "timed_out": False, "duty3": 0, "period_us": found["period_us"]}
            first = _set_pwm(ctx, back[0], f"PWM, Digital IO 3: duty 0, period {found['period_us']} us (as found)", drives=False)
            # Both replies are judged whole. In the first, port 4 has the duty this check last commanded (0 when the check ran to its end).
            duty4 = first["duty4"] if expect["duty4"] is None else expect["duty4"]
            off = _pwm_differs(first, {**want, "duty4": expect["duty4"], "running": 0 < duty4 < 1000})
            rec = _set_pwm(ctx, back[1], "PWM, Digital IO 4: duty 0", drives=False)
            off += _pwm_differs(rec, {**want, "duty4": 0, "running": False})
            if off:
                return f"the replies to the two commands are not what was commanded ({', '.join(off)}); the last reads back period {rec['period_us']} us, duty {rec['duty3'] / 10:.0f} % and {rec['duty4'] / 10:.0f} %"
        except _Refused as e:
            return str(e)
        except LinkError as e:
            ctx.fault(f"PWM period as found: {e}")
            return str(e)
        except Exception as e:  # a fault of this script: the period may stay changed, and the report says so (pwm_period_found)
            return f"the script failed ({type(e).__name__}: {e})"
        ctx.state.pop("pwm_period_found", None)
        return ""

    def counted(found: dict) -> Result:
        _drive_34(ctx)
        rows, wrong, paused, at_edge, repeats, judged = [], [], [], [], [], []

        def differs(rec: dict) -> list[str]:
            return _pwm_differs(rec, expect)

        def set_to(frame: m.Request, what: str, **now: int) -> tuple[dict, list[str]]:
            """One PWM command. (the record it answers with, what in it is not as commanded)."""
            if "period_us" in now:
                ctx.state["pwm_period_found"] = found["period_us"]  # from the first command with a period until the period is read back: the report says when it is not
            expect.update(now)
            expect["running"] = None if None in (expect["duty3"], expect["duty4"]) else bool(expect["duty3"] or expect["duty4"])
            rec = _set_pwm(ctx, frame, what)
            return rec, differs(rec)

        def watch(period_us: int, seconds: float, what: str) -> tuple[list, int, float, float, tuple | None]:
            """(reads, periods counted, the least and the most periods the time between the two
            counts holds, None or (the PWM record that is not as commanded, "before" or "after"
            the watch)). The controller took each count at some moment while this computer
            waited for the reply. A record that is not as commanded before the watch: nothing
            is watched."""
            b0, before, b1 = time.monotonic(), _pwm(ctx, "before the count"), time.monotonic()
            if differs(before):
                return [], 0, 0.0, 0.0, (before, "before")
            seen = _watch_12(ctx, seconds, what)
            a0, after, a1 = time.monotonic(), _pwm(ctx, "after the count"), time.monotonic()
            return seen, _delta32(after["periods"], before["periods"]), (a0 - b1) * 1e6 / period_us, (a1 - b0) * 1e6 / period_us, (after, "after") if differs(after) else None

        def stop_here(label: str, rec: dict, when: str) -> None:
            """The PWM record `rec` is not what this check commanded: something else changed it, or the controller did not do as told. No more PWM is set."""
            rows.append([label, f"duty {rec['duty3'] / 10:.0f} % and {rec['duty4'] / 10:.0f} %, period {rec['period_us']} us" + ("" if rec["running"] else ", not running"), {"set": "not watched", "before": "not watched", "after": ""}[when], "", "WRONG"])
            said = {
                "set": "the reply to the command is not what was commanded",
                "before": "the PWM did not stay as it was set: the record before the watch is not what was commanded",
                "after": "the PWM did not stay as it was set until the end of the watch",
            }[when]
            wrong.append(f"{label}: {said} ({', '.join(differs(rec))}). The check set no more PWM")

        def cable(ev: dict, io: int) -> str:
            pulses = f"{ev['pulses']} pulses of {ev['high_ms'][0]:.0f} to {ev['high_ms'][1]:.0f} ms" if ev["high_ms"] else "no whole pulse"
            period = f", period {ev['period_ms'][0]:.1f} to {ev['period_ms'][1]:.1f} ms" if ev["period_ms"] else ""
            return f"Digital IO {io}: {pulses}{period}, high for {100 * ev['share_lo']:.0f} to {100 * ev['share_hi']:.0f} % of the time"

        def slow(label: str, frame: m.Request, **now: int) -> bool:
            """One step at the slow period: both cables are judged. False: no more PWM is set."""
            rec, drift = set_to(frame, "PWM, " + label, **now)
            if drift:
                stop_here(label, rec, "set")
                return False
            duties = {1: expect["duty3"], 2: expect["duty4"]}  # Digital IO 1 sees port 3, Digital IO 2 sees port 4
            for attempt in range(1, PWM_WATCHES + 1):
                seen, periods, lo, hi, not_as_set = watch(PWM_SLOW_US, PWM_WATCH_S, f"Digital IO 1 and 2 while PWM runs ({label})")
                if not_as_set:
                    stop_here(label, *not_as_set)
                    return False
                count_v = _count_verdict(periods, lo, hi, absolute=1, relative=PWM_RATE_TOLERANCE)  # the same as 2 periods in 2 s; a longer watch has the tolerance of its length
                evs = {io: _edge_verdict(seen, io, duty, PWM_SLOW_US, PWM_WATCH_S) for io, duty in duties.items() if duty}
                still = [io for io, duty in duties.items() if not duty and any(x[io] for x in seen)]  # a port with duty 0 must stay low
                bad = bool(still) or count_v == "wrong" or any(ev["verdict"] == "wrong" for ev in evs.values())
                pause = count_v == "unsure" or any(ev["verdict"] == "unsure" and ev["rough"] for ev in evs.values())
                if bad or not pause or attempt == PWM_WATCHES:
                    break
                # What a watch that is made again did show stays in the result: a value at the edge of its limits is not forgotten.
                for io, ev in evs.items():
                    if ev["verdict"] == "unsure" and (ev["marginal"] or not ev["rough"]):
                        at_edge.append(f"{cable(ev, io)} ({duties[io] / 10:.0f} % set, within {100 * PWM_SHARE_TOLERANCE:.0f} points; watch {attempt})")
                repeats.append(f"{label}: watch {attempt} was not judged (the longest time between two reads {max(ev['longest_ms'] for ev in evs.values()):.0f} ms, the count read within {(hi - lo) * PWM_SLOW_US / 1000:.0f} ms) and was made again")
            gaps = f"{len(seen)} reads in {seen[-1][0]:.1f} s, the longest time between two reads {max(ev['longest_ms'] for ev in evs.values()):.0f} ms"
            unsure = {io: ev for io, ev in evs.items() if ev["verdict"] == "unsure"}
            if bad:
                verdict = "WRONG"
            elif unsure:
                verdict = "not judged (too few reads, or a pause)" if any(ev["rough"] for ev in unsure.values()) else "not judged (a value at the edge of its limits)"
            elif count_v != "ok":
                verdict = "the count was not judged (a pause)"
            else:
                verdict = "ok"
            rows.append([
                label,
                f"duty {rec['duty3'] / 10:.0f} % and {rec['duty4'] / 10:.0f} %, period {rec['period_us'] / 1000:.0f} ms",
                "; ".join([cable(ev, io) for io, ev in evs.items()] + [f"Digital IO {io} READ HIGH with duty 0" for io in still] + [f"Digital IO {io} low" for io, duty in duties.items() if not duty and io not in still]) + f" ({gaps})",
                f"{periods} periods in {lo * PWM_SLOW_US / 1e6:.2f} to {hi * PWM_SLOW_US / 1e6:.2f} s",
                verdict,
            ])  # fmt: skip
            for io, ev in evs.items():
                judged.append((
                    f"Judged, {label}, Digital IO {io}",
                    f"{cable(ev, io)}; gaps of {ev['low_ms'][0]:.0f} to {ev['low_ms'][1]:.0f} ms; {ev['periods']} periods between the first rising edge and the last; "
                    f"window {ev['window_s'][0]:.3f} to {ev['window_s'][1]:.3f} s; {gaps} (limit {PWM_RESOLVE_S * 1000:.0f} ms); {periods} periods counted in a time of {lo:.2f} to {hi:.2f} periods"
                    if ev["low_ms"] else f"{cable(ev, io)}; {gaps}; {periods} periods counted in a time of {lo:.2f} to {hi:.2f} periods",
                ))  # fmt: skip
            if bad:
                reasons = [f"Digital IO {io}: {'; '.join(ev['why'][:3])}" for io, ev in evs.items() if ev["why"]] + [f"Digital IO {io} read high though its port has duty 0" for io in still]
                if count_v == "wrong":
                    reasons.append(f"the controller counted {periods} periods (expected about {(lo + hi) / 2:.0f})")
                wrong.append(f"{label}: {'; '.join(reasons)}. Seen: {'; '.join(cable(ev, io) for io, ev in evs.items())} ({gaps})")
            else:
                for io, ev in unsure.items():
                    if ev["rough"]:
                        paused.append(f"{cable(ev, io)} ({gaps}; the limit is {PWM_RESOLVE_S * 1000:.0f} ms)")
                    if ev["marginal"] or not ev["rough"]:
                        at_edge.append(f"{cable(ev, io)} ({duties[io] / 10:.0f} % set, within {100 * PWM_SHARE_TOLERANCE:.0f} points)")
                if count_v != "ok":
                    paused.append(f"a pause of {(hi - lo) * PWM_SLOW_US / 1000:.0f} ms while it read the controller's count of periods ({label})")
            return True

        def fast() -> None:
            """The fast period: counted by the controller, timed by this computer."""
            label = f"Digital IO 3: duty 50 %, period {PWM_FAST_US} us"
            rec, drift = set_to(m.set_dio34_pwm(3, 500, PWM_FAST_US), "PWM, " + label, duty3=500, period_us=PWM_FAST_US)
            if drift:
                return stop_here(label, rec, "set")
            duties = {1: expect["duty3"] / 1000, 2: expect["duty4"] / 1000}
            for attempt in range(1, PWM_WATCHES + 1):
                seen, periods, lo, hi, not_as_set = watch(PWM_FAST_US, PWM_FAST_S, "Digital IO 1 and 2 while fast PWM runs on Digital IO 3")
                if not_as_set:
                    return stop_here(label, *not_as_set)
                count_v = _count_verdict(periods, lo, hi, relative=PWM_RATE_TOLERANCE)
                shares = {io: _edges(seen, io)[1] for io in duties}
                seen_v = {io: _sample_verdict(shares[io], len(seen), duty) for io, duty in duties.items()}
                bad = count_v == "wrong" or "wrong" in seen_v.values()
                # A share that is not judged with enough reads is a result, not a pause: the watch is not made again for it.
                if bad or not (count_v == "unsure" or len(seen) < PWM_SHARE_READS) or attempt == PWM_WATCHES:
                    break
                if len(seen) >= PWM_SHARE_READS and any(v != "ok" for v in seen_v.values()):  # ... and it stays in the result when the watch is made again for the count
                    at_edge.append(f"at the {PWM_FAST_US} us period, in {len(seen)} reads (watch {attempt}): " + "; ".join(f"Digital IO {io} high in {100 * shares[io]:.0f} % of the reads ({100 * duty:.0f} % set)" for io, duty in duties.items()))
                repeats.append(f"{label}: watch {attempt} was not judged ({len(seen)} reads, the count read within {(hi - lo) * PWM_FAST_US / 1000:.0f} ms) and was made again")
            took = f"{lo * PWM_FAST_US / 1e6:.2f} to {hi * PWM_FAST_US / 1e6:.2f} s"
            sampled = "; ".join(f"Digital IO {io} high in {100 * shares[io]:.0f} % of the reads ({100 * duty:.0f} % set)" for io, duty in duties.items())
            if bad:
                verdict = "WRONG"
            elif any(v != "ok" for v in seen_v.values()):
                verdict = "the duty was not judged (too few reads, or a share near the limit)"
            elif count_v != "ok":
                verdict = "the count was not judged (a pause)"
            else:
                verdict = "ok"
            rows.append([label, f"duty {rec['duty3'] / 10:.0f} % and {rec['duty4'] / 10:.0f} %, period {rec['period_us']} us", f"{sampled} ({len(seen)} reads)", f"{periods} periods in {took}", verdict])
            judged.append((f"Judged, period {PWM_FAST_US} us", f"{periods} periods counted in a time of {lo:.1f} to {hi:.1f} periods; {sampled}; {len(seen)} reads"))
            if bad:
                wrong.append(f"period {PWM_FAST_US} us: the controller counted {periods} periods in {took} (expected {lo:.0f} to {hi:.0f}); {sampled}, in {len(seen)} reads")
            else:
                if any(v != "ok" for v in seen_v.values()):
                    (paused if len(seen) < PWM_SHARE_READS else at_edge).append(f"at the {PWM_FAST_US} us period, in {len(seen)} reads: {sampled}")
                if count_v != "ok":
                    paused.append(f"a pause of {(hi - lo) * PWM_FAST_US / 1000:.0f} ms while it read the controller's count of periods at the {PWM_FAST_US} us period")

        # The record now that the pair is outputs gives the duty of port 3 and the period. Then
        # port 4 to duty 0: from here on the whole record is what this check commanded.
        base = _pwm(ctx, "after the pair was made outputs")
        odd = _pwm_differs(base, {"present": True, "outputs": True}) + [f"duty of Digital IO {port} {base[k]}" for port, k in ((3, "duty3"), (4, "duty4")) if base[k] > 1000]
        if odd:
            return Result(cid, FAIL, f"The PWM record after Digital IO 3 and 4 were made outputs is not one the firmware can give ({', '.join(odd)}). This check set no PWM and did not change the period.")
        if base["period_us"] != found["period_us"]:
            return Result(
                cid, FAIL,
                f"Two reads of the PWM record before the first PWM command give two periods: {found['period_us']} us, then {base['period_us']} us. "
                "Another program changes the PWM, or a reply is wrong. This check set no PWM and did not change the period.",
            )  # fmt: skip
        expect.update(duty3=base["duty3"], period_us=base["period_us"])
        rec, drift = set_to(m.set_dio34_pwm(4, 0), "PWM, Digital IO 4: duty 0 (before the first step)", duty4=0)
        if drift:
            stop_here("Digital IO 4: duty 0 (before the first step)", rec, "set")
        elif slow(f"Digital IO 3: duty 50 %, period {PWM_SLOW_US // 1000} ms", m.set_dio34_pwm(3, 500, PWM_SLOW_US), duty3=500, period_us=PWM_SLOW_US) and slow("Digital IO 4: duty 25 %", m.set_dio34_pwm(4, 250), duty4=250):
            fast()
        # off again
        # `expect` still holds the last duty commanded for port 4, so the reply to the first of the two is judged whole too.
        _rec3, drift3 = set_to(m.set_dio34_pwm(3, 0), "PWM, Digital IO 3: duty 0", duty3=0)
        rec, drift4 = set_to(m.set_dio34_pwm(4, 0), "PWM, Digital IO 4: duty 0", duty4=0)
        for attempt in range(1, PWM_WATCHES + 1):
            quiet = _watch_12(ctx, PWM_QUIET_S, "Digital IO 1 and 2 after PWM was set to 0")
            lines = _stayed_low(quiet)
            if lines != "unsure":
                break
        off = not rec["running"] and rec["duty3"] == 0 and rec["duty4"] == 0 and not drift3 and not drift4
        seen_off = {"low": "Digital IO 1 and 2 low", "high": "a port still read high", "unsure": f"no high level in {len(quiet)} reads, which are too few or too far apart to say that the lines stayed low"}[lines]
        rows.append(["both: duty 0", "running" if rec["running"] else "not running", seen_off, "", "WRONG" if not off or lines == "high" else ("ok" if lines == "low" else "the lines were not judged (too few reads, or a pause)")])
        if not off or lines == "high":
            wrong.append("after duty 0 on both ports the PWM still runs, or a port still reads high" + (f" (the replies: {', '.join(drift3 + drift4)})" if drift3 or drift4 else ""))
        elif lines == "unsure":
            paused.append(f"Digital IO 1 and 2 after duty 0: {len(quiet)} reads in {quiet[-1][0]:.1f} s")
        table = {"head": ["Set", "Reads back", "On the other end of the cable", "Counted by the controller", "Result"], "rows": rows}
        details = [
            ("Host timeout of the PWM", f"{rec['timeout_s']} s without a command" if rec["timeout_s"] else "none"),
            ("Period as found", f"{found['period_us']} us; the script sets it back at the end, with both duties 0"),
            ("Rule of the judgment", PWM_RULE),
            *judged,
        ]
        notes = [
            "Without an AD3 the pulses are timed by reading the other end of the cable, and the period is timed by this computer. Duty and period are not measured to 1 %: that needs an AD3.",
            f"At the {PWM_SLOW_US // 1000} ms period each time is given as the least and the most it can be: the level is not known between a low read and a high read. "
            f"A pulse or a gap shorter than {PWM_RESOLVE_S * 1000:.0f} ms may not be seen. At the {PWM_FAST_US} us period the reads are slower than the period, so the share of high reads is a sample of the duty.",
            *repeats,
        ]
        if wrong:
            return Result(cid, FAIL, f"PWM on Digital IO 3 and 4: {len(wrong)} steps are wrong. First: {wrong[0]}.", details, notes, table)
        if paused or at_edge:
            why = []
            if paused:
                why.append(f"This computer read too slowly or with a pause, in each of up to {PWM_WATCHES} watches: {'; '.join(paused)}. Run again with fewer programs open.")
            if at_edge:
                why.append(f"A value is at the edge of its limits, and these reads do not measure it closely enough: {'; '.join(at_edge)}. Measure it with an oscilloscope or an AD3.")
            return Result(cid, CHECK, f"The controller reads back the PWM it was set to and turns it off, and nothing that could be judged is wrong. Not judged: {' '.join(why)}", details, notes, table)
        return Result(cid, PASS, f"PWM on Digital IO 3 and 4 reads back, and the other end of each cable sees it: {rows[0][2].split(' (')[0]}. At the {PWM_FAST_US} us period the controller counted {rows[2][3]}.", details, notes, table)

    return _driven(ctx, cid, body)


# ── F. Stop, the range limits and the mode rules (display and kit together) ──────────────

OUT_RANGE = records.RANGE_MAX  # the all-on of these checks: the dimmest
STOP_AO_MV = 2500
MODE_OTHER_HZ = 200  # a refresh rate that is not the one of a mode: the mode then reads custom
MODE_FRAMES_S = 2.0  # frames are counted for this long
MODE_RATE_TOLERANCE = 0.01
PWM_PERIOD_LEFT = (
        "The PWM check changed the period of Digital IO 3 and 4 and could not set it back to the {found} us it found. Both duties are 0 when the ports are inputs. "
        "A program that sets a duty alone gets the changed period: set the period with the duty, or restart the controller (the period is then 1000 us)."
    )
MODE_LEFT = "The script changed the refresh rate or the mode and could not confirm that Standard is selected again. Select Standard in Arena Studio, or restart the controller."


def check_range_refused(ctx: Context) -> Result:
    cid = "range-refused"
    no = _no_display(ctx, cid)
    if no:
        return no
    frames = _test_frames(ctx, cid)
    if isinstance(frames, Result):
        return frames
    files, positions = frames
    bad_range = records.RANGE_MAX + 1

    def body() -> Result:
        r = _show(ctx, m.all_on(OUT_RANGE), f"all-on at range {OUT_RANGE}")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused all-on at range {OUT_RANGE} ({_refused(r)}).")
        time.sleep(SETTLE_S)
        before = _supply_ma(ctx, "all-on")
        rows = []
        wrong, blind, other_reason = [], [], []
        payload = bytearray(patfile.stream_payload(files[FILE_ALL_BANKS], 0, positions))
        block = (len(payload) - 4) // positions
        for i in range(positions):
            payload[4 + (i + 1) * block - 1] = bad_range
        for what, frame in (
            (f"all-on with range {bad_range}", _bad_argument(m.all_on(OUT_RANGE), bytes([bad_range]))),
            (f"a streamed frame whose range byte is {bad_range}", m.stream_frame(bytes(payload))),
        ):
            r = _show(ctx, frame, what + " (must be refused)")
            time.sleep(SETTLE_S)
            after = _supply_ma(ctx, "after " + what)
            rec = ctx.read(records.decode_operating_mode, m.get_operating_mode(), f"operating mode (after {what})")
            if rec is None:
                raise LinkError("the operating mode record does not decode")
            same = rec["running"] and rec["all_on_range"] == OUT_RANGE
            measured = before is not None and after is not None
            moved = measured and abs(after - before) > RETURN_MA
            ok = not r["ok"] and same and not moved
            if ok and "range" not in _refused(r).lower():
                other_reason.append(f"{what}: {_refused(r)}")  # refused, and not for its range (busy, for one): no proof of the limit
            if not measured:
                blind.append(what)
            display = "CHANGED" if not same or moved else ("unchanged" if measured else "unchanged by the mode record; the current was not read")
            rows.append([what, f"refused ({_refused(r)})" if not r["ok"] else "ACCEPTED", display, _ma(after), "WRONG" if not ok else ("ok" if measured else "not judged by the current")])
            if r["ok"]:
                wrong.append(f"{what} was accepted")
            elif not ok:
                wrong.append(f"{what} was refused, and the display changed")
        table = {"head": ["Sent", "Answer", "Display", "Supply current after", "Result"], "rows": rows}
        details = [("Display during the check", f"all-on at range {OUT_RANGE}"), ("Supply current before", _ma(before))]
        if wrong:
            return Result(cid, FAIL, f"A range above {records.RANGE_MAX} must be refused with the display unchanged: {'; '.join(wrong)}.", details, table=table)
        if other_reason:
            return Result(cid, CHECK, f"A range above {records.RANGE_MAX} was refused, and the answer does not name the range, so the refusal may have another cause: {'; '.join(other_reason)}.", details, table=table)
        if blind:
            return Result(cid, CHECK, f"All-on with range {bad_range} and a frame with range {bad_range} were both refused, and the mode record did not change. {NO_SUPPLY} So the light itself was not judged.", details, table=table)
        return Result(cid, PASS, f"All-on with range {bad_range} and a frame with range {bad_range} were both refused, and the display did not change.", details, table=table)

    return _shown(ctx, cid, body)


def _mode_now(ctx: Context, what: str) -> dict:
    rec = ctx.read(records.decode_operating_mode, m.get_operating_mode(), f"operating mode ({what})")
    if rec is None:
        ctx.fault("the operating mode record does not decode")
        raise LinkError("the operating mode record does not decode")
    return rec


def _is_standard(rec: dict) -> bool:
    return not rec["custom"] and rec["mode"] == records.MODES[0]["value"] and not records.mode_problem(rec)


def _select_standard(ctx: Context) -> bool:
    """Select Standard and read it back. Never raises. False: the mode is not confirmed, and
    nothing more is shown in this run."""
    try:
        if not ctx.halted:
            ctx.ask(m.set_operating_mode(records.MODES[0]["value"]), "select Standard")
            if _is_standard(_mode_now(ctx, "after Standard was selected")):
                ctx.state.pop("own_mode", None)
                ctx.state.pop("mode_left", None)
                return True
    except LinkError as e:
        ctx.fault(f"select Standard: {e}")
    except Exception as e:  # a fault of this script or of the library (a builder): the run is not whole
        ctx.fault(f"select Standard: the script failed ({type(e).__name__}: {e})")
    if ctx.last_standard():
        return True  # one more try, sent also after the link failed (then nothing more is shown anyway)
    ctx.state["mode_left"] = True
    _no_more_display(ctx, MODE_LEFT)
    return False


def _mode_owned(ctx: Context, cid: str, body) -> Result:
    """Run a check that changes the operating mode or the refresh rate. It sets "own_mode"
    before its first change. On every way out Standard is selected again and read back, after
    the display of the check has ended (the controller refuses a mode change while a display
    runs). A mode that is not confirmed fails the check, and nothing more is shown."""
    fault_before = ctx.state.get("link_failed")
    try:
        res = body()
    finally:
        left = ctx.state.get("own_mode") and not _select_standard(ctx)
    if left:
        return Result(cid, FAIL, MODE_LEFT, res.details, res.notes, res.table)
    if ctx.state.get("link_failed") and not fault_before and res.status != FAIL:
        # for one, a fault of the script on the way back, and a last resort that set Standard
        return Result(cid, FAIL, f"The run was stopped during this check ({ctx.state['link_failed']}). Standard is selected again.", res.details, res.notes, res.table)
    return res


def check_mode_standard(ctx: Context) -> Result:
    cid = "mode-standard"
    no = _no_display(ctx, cid)
    if no:
        return no
    std = records.MODES[0]

    def body() -> Result:
        if ctx.state.get("link_failed"):
            raise LinkError(f"not sent (select Standard): the run was stopped earlier ({ctx.state['link_failed']})")
        # changes_mode: until Standard is read back, the mode is not known ("own_mode", set when the command is written)
        r = ctx.ask(m.set_operating_mode(std["value"]), "select Standard", changes_mode=True)
        rec = records.decode_operating_mode(r)
        if rec is None:
            if r["ok"]:  # the rule of Context.read: accepted, and the script cannot read the record
                ctx.fault("select Standard: the reply does not decode")
            return Result(cid, FAIL, f"The controller did not answer the selection of Standard with its mode record ({_refused(r) if not r['ok'] else 'the reply does not decode'}).")
        if rec["running"]:  # the script shows nothing now: a display is of another program (the run was stopped for it)
            return Result(cid, FAIL, "The mode record says that a display runs, and the script started none. Close every other program that uses the arena, then run again.")
        problem = records.mode_problem(rec)
        details = [("Mode record", f"{rec['label']}: {rec['panel_display_name']}, {rec['refresh_hz']} frames per second, errors {'dark' if rec['dark_on_error'] else 'shown'}")]
        if rec["custom"] or rec["mode"] != std["value"] or problem:
            return Result(cid, FAIL, f"After Standard was selected the controller reports {rec['label']}{': ' + problem if problem else ''}.", details)
        ctx.state.pop("own_mode", None)
        r = _show(ctx, m.all_on(OUT_RANGE), f"all-on at range {OUT_RANGE}")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused all-on at range {OUT_RANGE} ({_refused(r)}).", details)
        time.sleep(SETTLE_S)
        a = ctx.read(records.decode_metronome, m.get_metronome(), "metronome (first)")
        time.sleep(MODE_FRAMES_S)
        b = ctx.read(records.decode_metronome, m.get_metronome(), "metronome (second)")
        if a is None or b is None:
            raise LinkError("the metronome record does not decode")
        ticks, frames = _delta32(b["ticks"], a["ticks"]), _delta32(b["frames"], a["frames"])
        if not ticks or not b["metronome_hz"]:
            return Result(cid, FAIL, "The metronome did not count between two readings, so the frame rate cannot be taken.", details)
        rate = frames / (ticks / b["metronome_hz"])
        details.append(("Frames counted", f"{frames} in {ticks / b['metronome_hz']:.2f} s of the controller's clock: {rate:.1f} per second"))
        if abs(rate - std["refresh_hz"]) > MODE_RATE_TOLERANCE * std["refresh_hz"]:
            return Result(cid, FAIL, f"In Standard the controller sent {rate:.1f} frames per second. It must send {std['refresh_hz']} within {100 * MODE_RATE_TOLERANCE:.0f} %.", details)
        return Result(cid, PASS, f"Standard: one-shot, {std['refresh_hz']} frames per second, errors shown. The controller sent {rate:.1f} frames per second.", details)

    return _mode_owned(ctx, cid, lambda: _shown(ctx, cid, body))


def check_mode_locks(ctx: Context) -> Result:
    cid = "mode-locks"
    no = _no_display(ctx, cid)
    if no:
        return no
    std = records.MODES[0]["value"]

    def body() -> Result:
        rows, wrong, unsure = [], [], []

        def row(step: str, seen: str, ok: bool) -> None:
            rows.append([step, seen, "ok" if ok else "WRONG"])
            if not ok:
                wrong.append(f"{step}: {seen}")

        # 1. a change while a display runs is refused
        r = _show(ctx, m.all_on(OUT_RANGE), f"all-on at range {OUT_RANGE}")
        if not r["ok"]:
            return Result(cid, FAIL, f"The controller refused all-on at range {OUT_RANGE} ({_refused(r)}).")
        # changes_mode: from here on every way out selects Standard again
        r = ctx.ask(m.set_operating_mode(records.MODES[1]["value"]), f"select {records.MODES[1]['label']} while a display runs (must be refused)", changes_mode=True)
        rec = _mode_now(ctx, "after the refused change")
        if not r["ok"] and "display" not in records.refusal_text(r).lower():
            unsure.append(f"the change while a display runs was refused, and the answer does not name the display ({_refused(r)})")
        row(
            f"Select {records.MODES[1]['label']} while a display runs",
            f"{'refused (' + _refused(r) + ')' if not r['ok'] else 'ACCEPTED'}; the mode reads {rec['label']}; the display {'still runs' if rec['running'] else 'STOPPED'}",
            not r["ok"] and _is_standard(rec) and rec["running"],
        )
        if not _stop_display(ctx):
            return Result(cid, FAIL, "The display did not stop, so the other mode rules were not tried.", table={"head": HEAD_LOCKS, "rows": rows})
        if not r["ok"] and _is_standard(rec):
            # 2. a low-level change makes the mode read custom
            r = ctx.ask(m.set_refresh_rate(MODE_OTHER_HZ), f"refresh rate {MODE_OTHER_HZ} per second (a low-level change)", changes_mode=True)
            rec = _mode_now(ctx, "after the low-level change")
            row(f"Set the refresh rate to {MODE_OTHER_HZ} per second", f"{'taken' if r['ok'] else 'refused (' + _refused(r) + ')'}; the mode reads {rec['label']}, {rec['refresh_hz']} frames per second", r["ok"] and rec["custom"] and rec["refresh_hz"] == MODE_OTHER_HZ)
            # 3. selecting the mode again gives its name back
            r = ctx.ask(m.set_operating_mode(std), "select Standard again", changes_mode=True)
            rec = _mode_now(ctx, "after Standard was selected again")
            row("Select Standard again", f"the mode reads {rec['label']}, {rec['refresh_hz']} frames per second", r["ok"] and _is_standard(rec))
            # 4. a mode that is not in the table is refused
            r = ctx.ask(_bad_argument(m.set_operating_mode(std), bytes([len(records.MODES)])), f"select mode {len(records.MODES)} (must be refused)", changes_mode=True)
            rec = _mode_now(ctx, "after the refused mode")
            if not r["ok"] and "mode" not in records.refusal_text(r).lower():
                unsure.append(f"mode {len(records.MODES)} was refused, and the answer does not name the mode ({_refused(r)})")
            row(f"Select mode {len(records.MODES)}, which does not exist", f"{'refused' if not r['ok'] else 'ACCEPTED'}; the mode reads {rec['label']}", not r["ok"] and _is_standard(rec))
        table = {"head": HEAD_LOCKS, "rows": rows}
        if wrong:
            return Result(cid, FAIL, f"A mode rule does not hold. {wrong[0]}.", table=table)
        if unsure:
            return Result(cid, CHECK, f"The mode rules held, and one refusal was not judged: {unsure[0]}. Run again.", table=table)
        return Result(cid, PASS, "The mode cannot change while a display runs, reads custom after a low-level change, gets its name back when it is selected again, and a mode that does not exist is refused.", table=table)

    return _mode_owned(ctx, cid, lambda: _shown(ctx, cid, body))


HEAD_LOCKS = ["Step", "Seen", "Result"]


def check_stop(ctx: Context) -> Result:
    cid = "stop"
    no = _no_display(ctx, cid) or _no_kit(ctx, cid, ("ao_ai1", "d1_d3", "d2_d4"))
    if no:
        return no

    def body() -> Result:
        rows, wrong = [], []

        def row(step: str, what: str, seen: str, ok: bool) -> None:
            rows.append([step, what, seen, "ok" if ok else "WRONG"])
            if not ok:
                wrong.append(f"{step}, {what}: {seen}")

        def stop_failed(rest: str) -> Result:
            # Stop is how the script and every other program end a display and its outputs.
            # When it does not, nothing more is shown or driven in this run.
            _no_more_display(ctx, "Stop or all-off did not do what it must (see Stop).")
            return Result(cid, FAIL, f"Stop or all-off did not do what it must. {wrong[0]}.{' ' + rest if rest else ''}", table={"head": HEAD_STOP, "rows": rows})

        def outputs_on(step: str) -> float:
            """Analog Out at 2.5 V and Digital IO 1 and 2 high, seen on the inputs of the kit;
            then all-on. Returns the reading of Analog In 1 at 0 V."""
            zero = _ai_mv(ctx, "Analog Out 0 V")["ai1"]
            _set_ao(ctx, STOP_AO_MV)
            _drive_12(ctx)
            for port in (1, 2):
                _must(ctx, m.set_digital_out(port, 1), f"Digital IO {port} high", drives=True)
            time.sleep(DIO_SETTLE_S)
            ai, pair = _ai_mv(ctx, f"Analog Out {STOP_AO_MV} mV")["ai1"], _pair(ctx, "outputs on")
            _one_end_drives(ctx, pair=pair, want_12_out=True)
            on = ai - zero >= KIT_FOLLOW_SHARE * STOP_AO_MV and (pair["level3"], pair["level4"]) == (1, 1)
            row(step, "outputs on before", f"Analog In 1 {ai:.0f} mV, Digital IO 3 and 4 read {_level_text(pair['level3'])}, {_level_text(pair['level4'])}", on)
            r = _show(ctx, m.all_on(OUT_RANGE), f"all-on at range {OUT_RANGE}")
            lit = r["ok"] and _running_now(ctx, "all-on")
            row(step, "display on before", "all-on runs" if lit else "all-on does not run", lit)
            return zero

        # Step 1: Stop turns the display and the outputs off
        zero = outputs_on("Stop")
        stopped = _stop_display(ctx)
        time.sleep(AO_SETTLE_S)
        ao, ai, pair, roles = _ao_back(ctx, "after Stop"), _ai_mv(ctx, "after Stop")["ai1"], _pair(ctx, "after Stop"), _roles(ctx, "after Stop")
        _one_end_drives(ctx, pair=pair, want_12_out=True)
        row("Stop", "display", "stopped" if stopped else "NOT STOPPED, or Stop answered with an error", stopped)
        row("Stop", "Analog Out", f"reads back {ao['mv']} mV; Analog In 1 {ai:.0f} mV", ao["mv"] <= AO_BACK_MV and abs(ai - zero) < (1 - KIT_FOLLOW_SHARE) * STOP_AO_MV)
        row("Stop", "Digital IO 1 and 2", f"read back {_level_text(roles[0]['level'])}, {_level_text(roles[1]['level'])}; Digital IO 3 and 4 read {_level_text(pair['level3'])}, {_level_text(pair['level4'])}", (roles[0]["level"], roles[1]["level"], pair["level3"], pair["level4"]) == (0, 0, 0, 0))
        row("Stop", "directions", f"Digital IO 1 {roles[0]['role']}, Digital IO 2 {roles[1]['role']}", all(r["role_code"] == records.ROLE_OUT for r in roles))
        if wrong:
            return stop_failed("The other steps were not run.")
        problem = _kit_safe(ctx)
        if problem:
            return Result(cid, FAIL, f"{problem} The other steps were not run.", table={"head": HEAD_STOP, "rows": rows})
        # Step 2: Stop turns PWM off
        if ctx.has(records.FEATURE["dio34_pwm"]):
            _drive_34(ctx)
            # duties only: the period stays as it is, so this check leaves it as it found it
            _set_pwm(ctx, m.set_dio34_pwm(3, 500), "PWM, Digital IO 3: duty 50 %")
            rec = _set_pwm(ctx, m.set_dio34_pwm(4, 500), "PWM, Digital IO 4: duty 50 %")
            r = _show(ctx, m.all_on(OUT_RANGE), f"all-on at range {OUT_RANGE}")
            pwm_on = bool(rec["running"] and rec["outputs"] and rec["duty3"] == 500 and rec["duty4"] == 500 and r["ok"])
            row("Stop with PWM", "PWM and display on before", "PWM runs on both ports, all-on runs" if pwm_on else f"PWM or all-on does not run (duty {rec['duty3']} and {rec['duty4']})", pwm_on)
            stopped = _stop_display(ctx)
            rec = _pwm(ctx, "after Stop")
            lines, quiet = "unsure", []
            try:
                for _again in range(PWM_WATCHES):  # a watch with a pause of this computer is repeated
                    quiet = _watch_12(ctx, PWM_QUIET_S, "Digital IO 1 and 2 after Stop")
                    lines = _stayed_low(quiet)
                    if lines != "unsure":
                        break
            except _Refused:
                lines = "unsure"  # the lines could not be read: not shown low. The rows below still judge Stop, and a failed Stop ends all driving.
            low = lines == "low"  # not shown low is not low: Stop is the command that must work
            lines_said = {"low": "low", "high": "still saw a high level", "unsure": f"had no high level in {len(quiet)} reads, which are too few or too far apart to show that the lines stayed low ({PWM_WATCHES} watches): this computer was too slow to judge Stop"}[lines]
            row("Stop with PWM", "display", "stopped" if stopped else "NOT STOPPED, or Stop answered with an error", stopped)
            row("Stop with PWM", "PWM", f"{'running' if rec['running'] else 'not running'}, duty {rec['duty3']} and {rec['duty4']}; Digital IO 1 and 2 {lines_said}", not rec["running"] and rec["duty3"] == 0 and rec["duty4"] == 0 and low)
            row("Stop with PWM", "direction", "Digital IO 3 and 4 still outputs" if rec["outputs"] else "Digital IO 3 and 4 are inputs", rec["outputs"])
            if wrong:
                return stop_failed("The last step was not run.")
            problem = _kit_safe(ctx)
            if problem:
                return Result(cid, FAIL, f"{problem} The last step was not run.", table={"head": HEAD_STOP, "rows": rows})
        # Step 3: all-off ends the display and leaves the outputs
        zero = outputs_on("All-off")
        r = ctx.ask(m.all_off(), "all-off")
        time.sleep(AO_SETTLE_S)
        running = _running_now(ctx, "after all-off")
        if not running:
            ctx.state["own_display"] = False
        ao, ai, pair = _ao_back(ctx, "after all-off"), _ai_mv(ctx, "after all-off")["ai1"], _pair(ctx, "after all-off")
        _one_end_drives(ctx, pair=pair, want_12_out=True)
        row("All-off", "display", "stopped" if r["ok"] and not running else "NOT STOPPED", r["ok"] and not running)
        row("All-off", "Analog Out", f"reads back {ao['mv']} mV; Analog In 1 {ai:.0f} mV", abs(ao["mv"] - STOP_AO_MV) <= AO_BACK_MV and ai - zero >= KIT_FOLLOW_SHARE * STOP_AO_MV)
        row("All-off", "Digital IO 1 and 2", f"Digital IO 3 and 4 read {_level_text(pair['level3'])}, {_level_text(pair['level4'])}", (pair["level3"], pair["level4"]) == (1, 1))
        if wrong:
            return stop_failed("")
        table = {"head": HEAD_STOP, "rows": rows}
        pwm = ", PWM off" if ctx.has(records.FEATURE["dio34_pwm"]) else ""
        return Result(cid, PASS, f"Stop: display stopped, Analog Out 0 V, Digital IO low{pwm}, directions unchanged. All-off: display stopped, outputs as they were. Each was measured on the inputs of the kit.", table=table)

    return _shown(ctx, cid, lambda: _driven(ctx, cid, body))


HEAD_STOP = ["Step", "What", "Seen", "Result"]


# ── G. controller health, and the SD card as a whole ─────────────────────────────────────

UPTIME_SLACK_MS = 2000  # the controller's up-time may fall this far behind this computer's clock between two readings
UPTIME_MIN_SPAN_S = 1.0  # over a run at least this long the up-time must have grown at all
CARD_INFO_MAX = 300  # the info of more pattern files than this is not read


def check_health(ctx: Context) -> Result:
    """Runs last (RUN_LAST): it looks at every up-time the run read."""
    cid = "health"
    try:
        _health(ctx)  # the run's first reading, when no earlier check took one
    except LinkError:
        pass
    health = _health_now(ctx)
    if health is None:
        if (ctx.state.get("info") or {}).get("capability", 0) & records.CAP_HEALTH:
            return Result(cid, FAIL, "The health record does not decode.")
        return Result(cid, NOT_RUN, "This firmware has no health record.")
    log = ctx.state.get("uptime_log", [])
    details = [
        ("Up for", f"{health['uptime_ms'] / 1000:.0f} s"),
        ("Cause of the last reset", records.reset_cause_text(health["reset_cause"])),
        ("SD card mounted", "yes" if health["sd_mounted"] else "no"),
        ("Up-time readings in this run", str(len(log))),
    ]
    restarts = []
    for (t_a, up_a), (t_b, up_b) in zip(log, log[1:]):
        if _went_back((t_a, up_a), (t_b, up_b)):
            restarts.append(f"up-time {up_a / 1000:.0f} s, then {up_b / 1000:.0f} s after {t_b - t_a:.0f} s")
    if restarts:
        ctx.state["restarted"] = True  # before anything else is read: the report must say it
    crash = None
    if (ctx.state.get("fw") or {}).get("crash_report"):
        crash = ctx.read(records.decode_crash_report, m.get_crash_report(), "crash record")
        if crash is None:
            return Result(cid, FAIL, "The crash record could not be read.", details)
        details.append(("Crash record", f"{crash['fault_name']} at 0x{crash['ret_addr']:08X}" if crash["present"] else "none"))
    else:
        details.append(("Crash record", "this firmware does not give it"))
    if len(log) >= 2:
        span, grew = log[-1][0] - log[0][0], log[-1][1] - log[0][1]
        if span >= UPTIME_MIN_SPAN_S and grew <= 0 and not restarts:
            return Result(cid, FAIL, f"The controller's up-time did not grow in {span:.0f} s ({log[0][1]} ms, then {log[-1][1]} ms). Its health record does not show that it runs.", details)
    if restarts:
        ctx.state["restarted"] = True  # the ports are as after a start, not as the script left them
        return Result(cid, FAIL, f"The controller restarted during this run ({restarts[0]}). Every check after that read another start of the controller. Find the cause (supply, cable), then run again.", details)
    if crash and crash["present"]:
        return Result(cid, FAIL, f"The controller holds a crash record: {crash['fault_name']} at 0x{crash['ret_addr']:08X}. Its firmware stopped on a fault at some time before this run. Send this report to the firmware's authors. The record stays until the controller's power is switched off.", details)
    if len(log) < 2:
        return Result(cid, CHECK, "The up-time was read once only, so the run does not show that the controller kept running.", details)
    span = log[-1][0] - log[0][0]
    no_crash = "No crash record, and the" if crash is not None else "The"
    not_given = "" if crash is not None else " This firmware does not give a crash record."
    return Result(cid, PASS, f"{no_crash} controller ran through the whole run: its up-time grew with the clock in all {len(log)} readings over {span:.0f} s.{not_given}", details)


def _card_patterns(ctx: Context) -> dict:
    """The list of the card with the info of every pattern, read once in a run:
    {"stop": _CardStop or None, "count", "rows": [{index, name, size, info or None, refusal}], "cut": bool}."""
    if "card_patterns" in ctx.state:
        return ctx.state["card_patterns"]
    card = {"generation": ctx.state.get("card_generation"), "deadline": time.monotonic() + CARD_READ_LIMIT_S, "count": None}
    out: dict = {"stop": None, "count": None, "rows": [], "cut": False}
    try:
        on_card, sizes = _card_list(ctx, card)
        out["count"] = card["count"]
        by_index = sorted((i, name) for name, i in on_card.items())
        out["cut"] = len(by_index) > CARD_INFO_MAX
        for i, name in by_index[:CARD_INFO_MAX]:
            _card_time(card, name)
            r = ctx.ask(m.get_pattern_info(i), "pattern info")
            info = records.decode_pattern_info(r)
            if info is None and r["ok"]:
                # The firmware refuses a file whose header it cannot read, so an accepted
                # reply that does not decode is a fault of the reply. The reason names what
                # the library did not read (a levels code, a length).
                why = records.reason(records.decode_pattern_info, r)
                ctx.fault(f"pattern info of {name}: the reply does not decode ({why})")
                raise _CardStop(FAIL, f"The info of {name} (file {i} on the card) does not decode: {why}. The controller accepted the request, so the file or the reply is damaged. Run again; if it comes again, load this file again.")
            if info is not None and info["file_size"] != sizes[i]:
                ctx.fault("the files on the card changed while they were read")
                raise _CardStop(FAIL, CARD_CHANGED)
            out["rows"].append({"index": i, "name": name, "size": sizes[i], "info": info, "refusal": "" if info else _refused(r)})
        if by_index:
            _card_block(ctx, card, by_index[0][0], 0, 0, by_index[0][1], size=sizes[by_index[0][0]])  # closes the list: one more reply with the generation
    except _CardStop as stop:
        out["stop"] = stop
        out["count"] = card["count"]
    ctx.state["card_patterns"] = out
    return out


def _fits(ctx: Context, info: dict) -> str | None:
    """'' when this controller can play the pattern, else why not. None when the shape of the
    arena is not known, so the question has no answer."""
    shape = _shape(ctx)
    if not shape:
        return None
    if info["cols"] != shape["cols"]:
        return f"{info['cols']} columns, and this arena has {shape['cols']}"
    if info["rows"] == shape["driven"]:
        return ""
    if ctx.has(records.FEATURE["larger_pattern"]) and info["rows"] > shape["driven"] and info["rows"] * info["cols"] <= 48:
        return ""
    return f"{info['rows']} rows, and this controller drives {shape['driven']}"


def check_sd_card(ctx: Context) -> Result:
    cid = "sd-card"
    details = []
    health = _health(ctx)
    sd = None
    if (ctx.state.get("fw") or {}).get("sd_fast_path"):
        r = ctx.ask(m.get_sd_info(), "SD card info")
        sd = records.decode_sd_info(r)
        if sd is None:
            if not r["ok"]:  # a refusal is a text, not the record
                return Result(cid, FAIL, f"The controller did not give the SD card record ({_refused(r)}). The card was not judged. Run again.")
            ctx.fault("SD card info: the reply does not decode")
            return Result(cid, FAIL, "The SD card record does not decode.")
        if sd["mounted"]:
            details.append(("Card", f"{sd['card_type_name']}, {sd['capacity_gb']:.1f} GB, {sd['fat_type_name']}" + (f", {sd['pnm']}" if sd["pnm"] else "")))
    if (sd is not None and not sd["mounted"]) or (health is not None and not health["sd_mounted"]):
        return Result(cid, FAIL, NO_CARD, details)
    got = _card_patterns(ctx)
    if got["count"] is not None:
        details.append(("Pattern files on the card", str(got["count"])))
    if got["stop"]:
        return Result(cid, got["stop"].status, got["stop"].text, details)
    rows, unread, other, old, unjudged = [], [], [], [], []
    first_refusal = ""
    for row in got["rows"]:
        info = row["info"]
        if info is None:
            first_refusal = first_refusal or row["refusal"] or "no reason given"
            unread.append(row["name"])
            rows.append([str(row["index"]), row["name"], str(row["size"]), "", "", "", "", f"could not be read ({row['refusal']})"])
            continue
        why = _fits(ctx, info)
        if why is None:
            unjudged.append(row["name"])
        elif why:
            other.append(row["name"])
        if info["old_file"]:
            old.append(row["name"])
        levels = {1: "2", 2: "16"}.get(info["gs_val"], f"code {info['gs_val']}")
        stored = f"duty {info['stored_byte']} (an old file)" if info["old_file"] else f"range {info['stored_byte']}"
        rows.append([str(row["index"]), row["name"], str(row["size"]), str(info["frame_count"]), levels, f"{info['rows']} x {info['cols']}", stored, "not judged" if why is None else ("fits" if not why else "for another arena: " + why)])
    table = {"head": ["Number", "File", "Bytes", "Frames", "Levels", "Rows x columns", "Stored", "This arena"], "rows": rows}
    notes = []
    if got["cut"]:
        notes.append(f"The card holds {got['count']} pattern files. The info of the first {CARD_INFO_MAX} was read.")
    if old:
        notes.append(f"{len(old)} file{'s store' if len(old) > 1 else ' stores'} a duty in place of a range (see Old pattern files).")
    if unread:
        return Result(cid, FAIL, f"The controller could not read {len(unread)} of the pattern files on the card: {', '.join(unread[:6])}. The first answer: {first_refusal}. When a second run says the same, the card or these files are damaged.", details, notes, table)
    if not rows:
        return Result(cid, CHECK, "A card is mounted, and it holds no pattern file. Load patterns with Arena Studio.", details, notes)
    if other:
        return Result(cid, CHECK, f"A card is mounted. {len(other)} of its {len(rows)} pattern files {'are' if len(other) > 1 else 'is'} made for another arena and cannot be played here: {', '.join(other[:6])}{' ...' if len(other) > 6 else ''}.", details, notes, table)
    if unjudged:
        return Result(cid, CHECK, f"A card is mounted with {len(rows)} pattern files. Whether they fit this arena was not judged, because the shape of the arena is not known (see Arena shape).", details, notes, table)
    if got["cut"]:
        return Result(cid, CHECK, f"A card is mounted. The first {len(rows)} of its {got['count']} pattern files fit this arena; the others were not read.", details, notes, table)
    return Result(cid, PASS, f"A card is mounted, and all {len(rows)} pattern files on it fit this arena.", details, notes, table)


def check_old_patterns(ctx: Context) -> Result:
    cid = "old-patterns"
    health = _health(ctx)
    if health is not None and not health["sd_mounted"]:
        return Result(cid, NOT_RUN, "No SD card is mounted (see SD card and pattern list).")
    got = _card_patterns(ctx)
    if got["stop"]:
        # This check reads the list first. A list that failed is a FAIL here too: when the
        # failure stops the run, no later check would say it.
        status = FAIL if got["stop"].status == FAIL else NOT_RUN
        return Result(cid, status, f"The card could not be listed (see SD card and pattern list): {got['stop'].text}")
    read = [row for row in got["rows"] if row["info"]]
    old = [row for row in read if row["info"]["old_file"]]
    details = [("Pattern files read", f"{len(read)} of {got['count']}")]
    if old:
        table = {"head": ["Number", "File", "Stored byte"], "rows": [[str(r["index"]), r["name"], str(r["info"]["stored_byte"])] for r in old]}
        return Result(
            cid,
            CHECK,
            f"{len(old)} of the {len(read)} pattern files store a duty in place of a brightness range: {', '.join(r['name'] for r in old[:6])}{' ...' if len(old) > 6 else ''}. "
            "The firmware refuses such a file unless the trial names a range. Make these files again in Arena Studio.",
            details,
            table=table,
        )
    if len(read) < (got["count"] or 0):
        return Result(cid, CHECK, f"No old file among the {len(read)} pattern files that were read. {got['count'] - len(read)} more were not read.", details)
    if not read:
        return Result(cid, PASS, "The card holds no pattern file, so no old one.", details)
    return Result(cid, PASS, f"No old file on the card: all {len(read)} pattern files store a brightness range.", details)


def check_sd_readback(ctx: Context) -> Result:
    cid = "sd-readback"
    first = check_sd_test_patterns(ctx)  # read once in a run; this check reads one file a second time
    state = ctx.state.get("test_patterns") or {}
    equal = state.get("on_card") or {}
    if not equal:
        return Result(cid, NOT_RUN, f"No test pattern is on the card byte for byte (see Bring-up test patterns: {STATUS_WORD[first.status]}), so there is no file whose content the script knows.")
    found = _pattern_set(ctx)
    files = found[2]
    name = max(equal, key=lambda n: len(files[n]))
    card = {"generation": ctx.state.get("card_generation"), "deadline": time.monotonic() + CARD_READ_LIMIT_S, "count": None}
    t0 = time.monotonic()
    try:
        data = _read_card_file(ctx, card, equal[name], len(files[name]), name)
    except _CardStop as stop:
        return Result(cid, stop.status, stop.text)
    seconds = max(time.monotonic() - t0, 1e-6)
    blocks = -(-len(data) // records.PATTERN_BLOCK_MAX)
    details = [("File", f"{name} (number {equal[name]} on the card)"), ("Read", f"{len(data)} bytes in {blocks} blocks, {seconds:.2f} s, {len(data) / 1024 / seconds:.0f} kB per second")]
    if data != files[name]:
        at = next(i for i, (x, y) in enumerate(zip(data, files[name])) if x != y)
        return Result(cid, FAIL, f"{name} read back with other content from byte {at}, and it was equal a moment before. The card or the link gives different bytes for the same file.", details)
    return Result(cid, PASS, f"{name} read back in {blocks} blocks, byte for byte: {len(data)} bytes at {len(data) / 1024 / seconds:.0f} kB per second.", details)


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
    "panel-replies-end": check_panel_replies_end,
    "dio-roles-end": check_dio_roles_end,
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
    "health": check_health,
    "cabling": check_cabling,
    "analog-out": check_analog_out,
    "analog-in": check_analog_in,
    "analog-cal-check": check_analog_cal,
    "dio-12-out": check_dio_12_out,
    "dio-12-in": check_dio_12_in,
    "dio-34": check_dio_34,
    "dio-34-pwm": check_dio_34_pwm,
    "stop": check_stop,
    "range-refused": check_range_refused,
    "mode-standard": check_mode_standard,
    "mode-locks": check_mode_locks,
    "sd-card": check_sd_card,
    "old-patterns": check_old_patterns,
    "sd-readback": check_sd_readback,
    "hardware-record": None,
}


# Checks that run after all the others, in this order, wherever the catalog lists them: the
# last reading of the panel reply counters judges the replies of every display the run
# showed (and finds another program's frames before anything is put back), the roles of
# Digital IO 1 and 2 are put back when no check drives a port any more, and the health check
# looks at every up-time the run read.
RUN_LAST = ("panel-replies-end", "dio-roles-end", "health")


def missing_features(ctx: Context, check: dict) -> list[str]:
    return [f"{records.FEATURE_TEXT[b]} (feature bit {b})" for b in check["needs_bits"] if not ctx.has(b)]


def run_checks(ctx: Context, cat: dict, on_result=None) -> dict[str, Result]:
    """Run every built check of the catalog in its order. hardware-record is left to the caller."""
    results: dict[str, Result] = {}
    ctx.state["catalog"] = cat
    order = [c for c in cat["checks"] if c["id"] not in RUN_LAST] + [c for cid in RUN_LAST for c in cat["checks"] if c["id"] == cid]
    for check in order:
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
            # After a lost or wrong reply on a real port it is not known what the controller
            # did with that request, or who else talks to it, so the run ends here.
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
                sent_before = len(ctx.trace)
                try:
                    res = CHECKS[cid](ctx)
                except Unsupported as e:
                    # The catalog let the check start, and the library holds a command back.
                    # Nothing wrong was sent. A check that sent nothing at all did not run. A
                    # check that was stopped in the middle is not complete, and what it found
                    # on its way out is lost with the exception: that is a FAIL, so the run
                    # cannot become the rig's record. What it set is undone below.
                    if len(ctx.trace) == sent_before:
                        res = Result(cid, NOT_RUN, f"The first command of this check was {e}.")
                    else:
                        res = Result(cid, FAIL, f"A command of this check was {e}. The check ran in part and is not complete. This is a gap in the script (the catalog or the check must ask for what every command needs before the first one is sent), not a fault of the arena.")
                except LinkError as e:
                    ctx.fault(f"{cid}: {e}")  # whatever raised it: on a real port the run ends here
                    res = Result(cid, FAIL, f"The controller did not answer as expected: {e}.")
                except Exception as e:  # a fault of this script: say so, keep going
                    res = Result(cid, FAIL, f"The script failed in this check ({type(e).__name__}: {e}). This is a fault of the script, not of the arena.")
                    res.notes.append(traceback.format_exc())
                unwound = ctx.state.pop("unwound_problem", None)
                if unwound:
                    # the check ended by an exception while it showed light: what the
                    # controller and its supply did in that time is part of the result
                    res = Result(cid, FAIL, f"{res.summary} {unwound}", res.details, res.notes, res.table)
        if cid == "stop" and res.status == FAIL:
            # Stop is how every display and output is ended. However the check failed (a
            # wrong reading, a fault of the script, a held-back command): nothing more is
            # shown or driven in this run.
            _no_more_display(ctx, "The Stop check failed (see Stop).")
        if cid == "mode-after-boot":
            ctx.state["mode_ok"] = res.status == PASS  # the display checks show nothing without it
        if ctx.state.get("own_display") and not ctx.state.get("display_left_on"):
            # A check that showed light ends it itself. This is for the check that could not
            # (the link failed in the middle, or the script failed). A Stop that was already
            # given up is not tried again after every later check: each try can take the whole
            # reply time. The command that started the run tries once more at its end.
            ctx.last_stop()
        if ctx.state.get("own_outputs") and not ctx.state.get("outputs_left_on"):
            ctx.last_outputs_off()  # the same rule for an output the script set (see Context.last_outputs_off)
        if ctx.state.get("outputs_left_on") and not ctx.state.get("outputs_left_on_said"):
            ctx.state["outputs_left_on_said"] = True
            if OUTPUTS_LEFT_ON not in res.summary:
                res = Result(cid, FAIL, f"{OUTPUTS_LEFT_ON} ({res.summary})", res.details, res.notes, res.table)
        if ctx.state.get("own_mode") and not ctx.state.get("mode_left"):
            _select_standard(ctx)  # a mode check that could not set the mode back itself (once: see the Stop above)
        if ctx.state.get("pwm_period_found") is not None and cid == "dio-34-pwm":
            res.notes.append(PWM_PERIOD_LEFT.format(found=ctx.state["pwm_period_found"]))
        if ctx.state.get("mode_left") and not ctx.state.get("mode_left_said"):
            ctx.state["mode_left_said"] = True
            if MODE_LEFT not in res.summary:
                res = Result(cid, FAIL, f"{MODE_LEFT} ({res.summary})", res.details, res.notes, res.table)
        if ctx.state.get("display_left_on") and not ctx.state.get("display_left_on_said"):
            ctx.state["display_left_on_said"] = True  # the check in which it happened says so, whatever else it found
            if DISPLAY_LEFT_ON not in res.summary:
                res = Result(cid, FAIL, f"{DISPLAY_LEFT_ON} ({res.summary})", res.details, res.notes, res.table)
        if check.get("kit") == "any" and cid != "dio-roles-end":
            # how each check of the kit went: the last check of the ports makes no port an
            # output again after one that failed (check_dio_roles_end)
            ctx.state.setdefault("kit_status", {})[cid] = res.status
        if cid == "dio-roles-end" and res.status == FAIL:
            ctx.state["ports_end_failed"] = True  # however it failed, also by an exception: the report claims no state for the ports
        results[cid] = res
        if on_result:
            on_result(check, res)
    return results
