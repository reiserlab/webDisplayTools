#!/usr/bin/env python3
"""test-rig-bringup.py: the G6 arena bring-up (rig/bringup/, `pixi run bringup`), with no hardware.

Run by `pixi run test` at the repository root (scripts/run-tests.py finds tests/test-*.py).
Standalone, no pytest. Needs Node.js (the root environment has it): the simulated controller
is the arena firmware itself, built as a WebAssembly program by the firmware repository
(sim/), behind rig/bringup/sim_server.js. A test that needs a reply the firmware does not
give changes it on the line (SimLink's line options, PatchLink): old firmware, another board,
a crash record with a fault, a calibration that must be repeated. A test that cannot run
where the tests run is skipped with the reason (skip()). NO SERIAL PORT IS OPENED.

The checks wait on the real clock (a watch of a PWM output takes its seconds), and the whole
file takes about 15 minutes. So it is in sections, and each section runs in a process of its own:

    python tests/test-rig-bringup.py                      all sections, one after another (about 15 minutes)
    python tests/test-rig-bringup.py --section test-kit   one section, in this process (--list names them)
    python tests/test-rig-bringup.py --jobs 8             all sections, 8 at a time (about 6 minutes)

A section is a function with `@section(seconds)`. What two sections use is at module level,
above the first section. A section must leave the modules it changes as it found them: the
next one may run without it. Every failure counts, however the sections run. Some checks
time this computer, and sections that run side by side disturb them. So the sections with
such checks are marked (`@section(seconds, timed=True)`), and with --jobs they run after
the others, one at a time. Other programs on a busy computer can still disturb them: the
run then names the commands that run the failed sections alone (see run_side_by_side). A section that is stopped takes the programs it started with it on
macOS and Linux; on Windows it does not (not tested there).

What it pins:
  1. The catalog (checks.toml) is sound and covers what the plan asks for.
  2. the lab's Python interface (arena_interface) builds every request, and rig/bringup/records.py
     reads every record, exactly as the JavaScript wire module of the G6 pages does (js/g6/wire.js)
     (tests/rig-bringup-wire-helper.js runs the real one on the same bytes).
  3. A whole run against the simulated controller: results, exit status, report, record.
  4. The verdict of each built check when the controller reports a fault, and the cases a
     review found (2026-12-21): no command to firmware that lacks it, a panel that comes and
     goes, values that were never read, old temperatures, a display that is running.
  5. The link: a request with no reply stays in the trace, a late reply does not spoil the
     checks after it, and SerialLink against a stand-in for pyserial.
  6. The hardware record: a run keeps its own copy; the rig's record is replaced only by a
     complete run with no failure, of the same controller.
  7. The script opens no port by itself.
"""
from __future__ import annotations

import argparse
import ast
import builtins
import concurrent.futures
import copy
import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import _thread
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRINGUP = ROOT / "rig" / "bringup"
sys.path.insert(0, str(BRINGUP))

import bringup  # noqa: E402
import checks  # noqa: E402
import link as link_mod  # noqa: E402
import report  # noqa: E402
import patfile  # noqa: E402
import records  # noqa: E402
from arena_interface import frame as lib_frame  # noqa: E402  (the frame of the host link: the fake ports of the serial-link tests build replies with it)
from arena_interface import messages as m  # noqa: E402  (the lab's Python interface: the checks build their commands with it)
from link import LinkError, NotSent, SerialLink  # noqa: E402
from link import SimLink as FirmwareSim  # noqa: E402

# The simulated controller is the arena firmware itself (rig/bringup/sim_server.js starts the
# firmware's own simulator build). It cannot be other firmware or another board, and the
# server refuses an option that asks for that. A test that needs a controller that reports
# less changes the reply ON THE LINE, after the firmware gave it. These options of a test's
# SimLink do that and never reach the simulator:
#   features    a mask: of the feature bits the firmware lists, only these are reported
#               (the command frame, bit 20, stays listed: see framedLink)
#   framedLink  False: the command frame (feature bit 20) is not listed
#   boardId     the board id in the operating mode record
#   buildRows   how many rows the build can drive, in the record of the row setting
#   crash       "fault": the crash record holds a HardFault at 0x6000ABCD (the firmware
#               simulator cannot restart after a fault, so its own record is always empty)
#   calRepeat   True: the calibration record says that Analog In 2 must be repeated (the
#               firmware simulator cannot start with a stored calibration of that state)
# A changed reply shows how the script reads that reply. It does not show that such a
# controller works: the 10-14 of these tests (board id 3, no power input, no LED scan) is
# the 10-10 v2 firmware in everything else (LAB-399 lists what the simulator lacks).
LINE_OPTIONS = ("features", "framedLink", "boardId", "buildRows", "crash", "calRepeat")
FRAME_BIT = 1 << 20


class SimLink(FirmwareSim):
    """The firmware simulator, with the replies a test asked to change on the line."""

    def __init__(self, options: dict | None = None, node: str | None = None) -> None:
        options = dict(options or {})
        self.line = {k: options.pop(k) for k in LINE_OPTIONS if k in options}
        if self.line.get("crash", "fault") != "fault" or not isinstance(self.line.get("calRepeat", True), bool):
            raise ValueError(f"line options: crash is 'fault' and calRepeat is True or False, not {self.line}")
        if self.line.get("calRepeat") and options.get("cal") != "both":
            raise ValueError("line option calRepeat: the flag is for stored points of Analog In 2 (give cal: both)")
        super().__init__(options, node)

    def _exchange(self, command: bytes, timeout: float, always: bool) -> bytes:
        reply = super()._exchange(command, timeout, always)
        if not self.line or len(reply) < 2 or reply[1] != 0:
            return reply
        r, op = bytearray(reply), reply[0]
        if op == 0xC2 and len(r) >= 15 and ("features" in self.line or "framedLink" in self.line):
            bits = int.from_bytes(r[11:15], "little")
            if "features" in self.line:
                bits &= self.line["features"] | FRAME_BIT
            if self.line.get("framedLink") is False:
                bits &= ~FRAME_BIT
            r[11:15] = bits.to_bytes(4, "little")
        elif op == 0x1E and "boardId" in self.line and len(r) >= 18:
            r[17] = self.line["boardId"]
        elif op == 0xD2 and "buildRows" in self.line and len(r) >= 6:
            r[3] = self.line["buildRows"]
        elif op == 0xCC and self.line.get("crash") == "fault" and len(r) >= 30:
            # The record is the processor library's fault record, which the firmware passes on as
            # it is (Health.h): 32-bit words [length in words, fault number, ..., return address
            # at byte 24, ...].
            r[2:6] = (11).to_bytes(4, "little")
            r[6:10] = (3).to_bytes(4, "little")  # HardFault
            r[26:30] = (0x6000ABCD).to_bytes(4, "little")
        elif op == 0xA7 and self.line.get("calRepeat") and len(r) >= 6:
            r[2 + 3] |= 0x40  # the flags of the record: Analog In 2 must be repeated
        return bytes(r)





class _Commands:
    """`cmd.all_on(3)`: the bytes of the request `m.all_on(3)` of the lab's Python interface.
    The tests send these past the checks, and look for them in what a run sent."""

    def __getattr__(self, name):
        build = getattr(m, name)
        return lambda *args, **kw: bytes(build(*args, **kw).command)

    @staticmethod
    def identity_sweep() -> bytes:
        return bytes(m.panel_inventory_scan(m.PanelScan.IDENTITY).command)


cmd = _Commands()


BLOCK = records.PATTERN_BLOCK_MAX  # the most bytes of a file in one reply


def blen(f: bytes) -> int:
    """The length a block request (0x8C) asks for: [opcode, index (2), offset (4), length (2)]."""
    return int.from_bytes(f[7:9], "little")
ALL_ON = int(m.Opcode.ALL_ON)
OPEN_LOOP = int(m.TrialMode.OPEN_LOOP)

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, info: str = "") -> None:
    results.append((name, bool(ok), info))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'' if ok else ' -- ' + str(info)}")


# A test that cannot run where the tests run is skipped, with the reason, and the run lists it.
NO_SIGSTOP = "this computer cannot hold a process up and let it go on (no SIGSTOP: Windows)"
skipped: list[tuple[str, str]] = []
# What the tests run on a changed reply only. Every whole run prints this list, so a run with
# no failure does not read as proof of these on the firmware (LAB-399).
LINE_ONLY = (
    "a 10-14 build (its board id, and a feature list without the power input and the LED scan)",
    "a crash record after a fault",
    "a stored calibration that must be repeated",
)


def print_line_only() -> None:
    print(f"\nOn a changed reply only, {len(LINE_ONLY)} (not yet run on the firmware itself, LAB-399):")
    print("\n".join(f"  {what}" for what in LINE_ONLY))


def skip(name: str, why: str) -> None:
    """A test that cannot run here, with the reason. It is no check: it neither passes nor fails."""
    skipped.append((name, why))
    print(f"  SKIP  {name} -- {why}")


# Requests that only read. 0xD0 with action 2 asks the panels for their identity.
# d2: the row setting. 80, 82, 8c: the list of the card and the bytes of a file. b0: the Qwiic bus scan.
# 88: the info of a pattern. a7: the calibration record of Analog In. cd: the SD card record. cc: the crash record.
READ_ONLY = {"c2", "cb", "d1", "1e", "de", "d4", "d8", "95", "9b", "ca", "d2", "80", "82", "8c", "b0", "88", "a7", "cd", "cc"}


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


# The fields of the power input record that the web page does not decode (records.py names
# them at decode_power_input; rig/BRINGUP.md, "Rules", names the exception).
POWER_INPUT_NOT_ON_THE_PAGE = ("cc_line", "type_c_current", "offers_received", "messages_received", "i2c_errors")


def power_input_as_on_the_page(reply):
    """The power input record without the fields that the web page does not decode. Those
    are compared with the bytes of the record instead (section "verdicts")."""
    rec = records.decode_power_input(reply)
    return rec and {k: v for k, v in rec.items() if k not in POWER_INPUT_NOT_ON_THE_PAGE}


def run_helper(node: str, sim_options: dict, steps: list[dict]) -> dict:
    """The JavaScript wire module (js/g6/wire.js) on the same bytes (tests/rig-bringup-wire-helper.js). The
    helper holds no controller. A step with "command" is asked of the firmware simulator
    here ("waitMs": a wait before it), and the helper decodes that reply; a step with "raw"
    is a reply as it is. Both as the link gives a reply: [opcode, status, payload]."""
    job, sim = [], None
    try:
        for step in steps:
            if "raw" in step:
                job.append(step)
                continue
            sim = sim or SimLink(sim_options)
            time.sleep(step.get("waitMs", 0) / 1000)
            reply = sim.request(step["command"])
            if reply[:1] != step["command"][:1]:  # as the script's own link and the page's link require
                raise RuntimeError(f"the reply to 0x{step['command'][0]:02X} names another command: {reply[:2].hex(' ')}")
            job.append({"raw": reply.hex(" "), "decoder": step.get("decoder"), "then": step.get("then")})
    finally:
        if sim:
            sim.close()
    proc = subprocess.run(
        [node, str(ROOT / "tests" / "rig-bringup-wire-helper.js")],
        input=json.dumps({"steps": job}),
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


# The card of the simulated controller: the demo patterns of the repository and the nine test patterns.
DEMO_FILES = len(list((ROOT / "patterns" / "g6_2x10" / "patterns").glob("*.pat")))
CARD_FILES = 9 + DEMO_FILES


# The 10-14, as far as the line can show it: its board id, and a feature list without the power
# input and the LED scan (the firmware's constants.h: no supply current monitor on that board, so
# no supply current reading).
BOARD_10_14 = {
    "uniform": True,
    "boardId": 3,
    "features": ~((1 << records.FEATURE["power_input"]) | (1 << records.FEATURE["led_scan"])) & 0xFFFFFFFF,
}
# The tester's answers on that board. A test names them itself: no helper changes an answer to
# agree with the controller.
# A whole run on that board against a whole run on the 10-10 v2: no power input, no test patterns
# for the board yet (so no demo patterns and no read-back from the card). Its panels are all of
# one version here (uniform), which the run of the 10-10 v2 does not have.
WANT_10_14 = {"panels-same": "pass", "power-input": "not_run", "sd-demo-patterns": "not_run", "sd-readback": "not_run"}
DISPLAY_ANSWERS_10_14 = {"board": "10-14", "rows": None, "panel_query": False, "display": True}


def run_bringup_here(args: list[str], rigs_dir: Path) -> tuple[int, str, Path | None]:
    """As run_bringup(), in this process. The simulated controller is then this file's SimLink,
    so `--sim-options` may hold an option that changes a reply on the line (LINE_OPTIONS)."""
    real = bringup.SimLink
    bringup.SimLink = SimLink
    try:
        rc, out = run_main(["--rigs-dir", str(rigs_dir), *args])
    finally:
        bringup.SimLink = real
    found = re.search(r"^Report: (.+)$", out, re.M)
    return rc, out, Path(found.group(1)).parent if found else None


def statuses(run_dir: Path) -> dict[str, str]:
    data = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8"))
    return {r["id"]: r["status"] for r in data["results"]}


class PatchLink:
    """A SimLink whose replies a test can change: {opcode: fn(payload) or fn(payload, link)}.

    dead: opcodes that get no reply (the request is not passed on).
    late: opcodes whose reply comes too late (the request is passed on, the reply is left on
          the line, and the caller sees a timeout).

    It has no `wrote`: Context.ask then takes every request for written, the careful side.
    What a link does when it writes nothing is tested through SerialLink on fake ports.
    """

    name = "patched simulated controller"

    not_sent: set = set()  # opcodes that are never written (NotSent), for the one test that sets it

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
        return self._request(frame, timeout, self.inner.request)

    def request_last(self, frame: bytes, timeout: float = 2.0) -> bytes:
        return self._request(frame, timeout, self.inner.request_last)

    def _request(self, frame: bytes, timeout: float, send) -> bytes:
        self.sent.append(bytes(frame))
        if frame[0] in self.not_sent:
            raise NotSent("not sent: the port took none of the request's bytes (test)")
        if frame[0] in self.dead:
            raise LinkError("no answer (test)")
        if frame[0] in self.late:
            self.inner.number = lib_frame.next_request_number(self.inner.number)
            self.inner._proc.stdin.write(lib_frame.encode_frame(self.inner.number, frame[0], frame[1:]))
            self.inner._proc.stdin.flush()
            raise LinkError("the answer came too late (test)")
        reply = bytearray(send(frame, timeout))
        fn = self.patches.get(frame[0])
        if fn:
            payload = bytearray(reply[2:])
            if fn.__code__.co_argcount == 2:
                fn(payload, self)
            else:
                fn(payload)
            reply[2:] = payload
        if frame[0] in self.raw:
            return bytes(self.raw[frame[0]](bytes(reply)))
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


def counters_at_0(sim_options: dict | None, patches: dict | None) -> dict:
    """The options of a simulated controller for a test with these patches. A test that
    changes the panel reply counters (0xD4) writes whole numbers. So its controller starts
    with the counters cleared (the firmware's own clear, before the run): what the firmware
    counted while it started is then not mixed into the numbers of the test."""
    options = dict(sim_options or {"uniform": True})
    if 0xD4 in (patches or {}):
        options.setdefault("repliesCleared", True)
    return options


def run_patched(cat: dict, patches: dict | None = None, dead: set | None = None, sim_options: dict | None = None, answers: dict | None = None, late: set | None = None):
    link = PatchLink(SimLink(counters_at_0(sim_options, patches)), patches, dead, late)
    try:
        ctx = checks.Context(link, answers or dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        link.close()
    return res, link, ctx


def known(ctx, features: int = (1 << 20) - 1, capability: int = 0xE3, flags: int = 0xAC, ver: int = 2):
    """A Context made by hand, as after the connect check of a controller that reports
    everything: a command that the library ties to a feature is sent only when the controller
    reported it (Context._lacking)."""
    ctx.state["info"] = {"version": 1, "capability": capability, "mac": None, "feature_bits": features}
    ctx.state["fw"] = {"ver": ver, "flags": flags}
    return ctx


class ScriptLink:
    """A link that answers from a function: frame -> payload bytes (status 0)."""

    simulated = True
    name = "scripted"

    def __init__(self, answer) -> None:
        self.answer = answer

    def request(self, frame: bytes, timeout: float = 2.0) -> bytes:
        payload = bytes(self.answer(frame))
        return bytes([frame[0], 0]) + payload

    def resync(self) -> bool:
        return True


class RawLink(ScriptLink):
    """A link that answers from a function: frame -> the whole reply, status and all."""

    def request(self, frame: bytes, timeout: float = 2.0) -> bytes:
        return bytes(self.answer(frame))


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

    @property
    def in_waiting(self) -> int:  # the link asks how much there is before it reads
        return len(self.rx)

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


# ── Shared by the sections ──
# Each section below is a function, and it can run alone (`--section`). What two sections
# use is here. `cat` and `node` are set by setup().

cat: dict = {}
node = ""

# The whole runs of the first sections use the real interval and tolerance of the metronome
# check (`real_rate=True`). The many runs of the other sections use a short interval, so the
# tolerance is wide; the rate cases pin it. run_here() sets it for each section.
REAL_RATE = (checks.RATE_INTERVAL_S, checks.RATE_TOLERANCE)
SHORT_RATE = (0.25, 0.25)

# The sections, in the order of the file. name: (the function, about how many seconds it takes,
# real_rate). The seconds only decide which section starts first when they run side by side;
# --list shows them.
SECTIONS: dict[str, tuple] = {}
# The sections whose checks time this computer (a watch of a PWM output must not pause for
# 10 ms). When sections run side by side these run after the others, one at a time.
TIMED: set[str] = set()


def section(seconds: int, real_rate: bool = False, timed: bool = False):
    """Marks a function as a section of this file. Its name on the command line is the
    function's, with hyphens. `timed`: its checks time this computer (see TIMED)."""

    def register(fn):
        name = fn.__name__.replace("_", "-")
        SECTIONS[name] = (fn, seconds, real_rate)
        if timed:
            TIMED.add(name)
        return fn

    return register


# replies that are cut or changed
def cut_to(reply: bytes, n: int) -> bytes:
    """The same reply with only the first n bytes of its payload."""
    return reply[: 2 + n]



def set_byte(at: int, value: int):
    def fn(p: bytearray) -> None:
        p[at] = value

    return fn



def or_byte(at: int, bits: int):
    def fn(p: bytearray) -> None:
        p[at] |= bits

    return fn



def on_second(fn):
    def patch(p: bytearray, link) -> None:
        if sum(1 for f in link.sent if f[0] == 0x95) >= 2:
            fn(p)

    return patch



def add32(at: int, n: int):
    def fn(p: bytearray) -> None:
        p[at : at + 4] = ((int.from_bytes(p[at : at + 4], "little") + n) & 0xFFFFFFFF).to_bytes(4, "little")

    return fn



# a person at the keyboard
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
    base = dict(have="cable", rig="r", by="b", board="10-10-v2", rows=2, yes=False, sim=False, panel_query=False, display=False, kit=None)
    base.update(kw)
    return bringup.argparse.Namespace(**base)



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


def during_run(fn):
    """A patch of the reply counters that is not yet there at the start of the run: the first
    reading (right after the feature list) is the simulated controller's own, so what the
    patch adds came during the run. Without it a patched count is there from the start: old."""
    seen = []

    def patch(p: bytearray) -> None:
        seen.append(1)
        if len(seen) > 1:
            fn(p)

    return patch


bench = {"uniform": True, "rows": 4, "absent": list(range(21, 41))}
two_rows = {**ANSWERS, "rows": 2}



def run_bench(d4=None, more=None, answers=None, sim=None, old=False):
    """d4: a patch of the reply counters. It comes during the run; with old=True it is there
    from the first reading on, as a count from before the run."""
    patches = dict(more or {})
    if d4:
        patches[0xD4] = d4 if old else during_run(d4)
    return run_patched(cat, sim_options=sim or bench, patches=patches, answers=answers or two_rows)



def failed(res_) -> list:
    return [r.id for r in res_.values() if r.status == "fail"]


NO_RECORD_YET = "2026-12-21T00:00:00.000000Z"

# a run of the display checks
SHOWN = {"connect", "firmware", "features", "board", "mode-after-boot", "active-rows", "panels-present"}
DISPLAY_ANSWERS = {"board": "10-10-v2", "rows": None, "panel_query": False, "display": True}


def ops(link) -> list[int]:
    """The commands sent so far; a streamed frame counts as 0x32."""
    return [f[0] for f in link.sent]



def display_run(only, patches=None, dead=None, raw=None, sim_options=None, answers=None, simulated=True, person=None, late=None):
    """The checks that fill the state, then the checks named in `only`."""
    sub = copy.deepcopy(cat)
    for c in sub["checks"]:
        c["built"] = c["built"] and c["id"] in SHOWN | set(only)
    # A controller that has been up for a second: its 1 ms samples reach back past the window of the supply current.
    link = PatchLink(SimLink({"upMs": 1000, **counters_at_0(sim_options, patches)}), patches, dead, late, simulated=simulated, raw=raw)
    answers = answers or dict(DISPLAY_ANSWERS)
    try:
        ctx = checks.Context(link, answers)
        ctx.person = person
        res = checks.run_checks(ctx, sub)
    finally:
        try:
            link.end = end_state(link.inner)
        except Exception:
            link.end = None
        link.close()
    return res, link, ctx



def end_state(inner) -> dict:
    """What the simulated controller itself says after a run, asked past the patches: the
    directions, Analog Out, the PWM. (What the commands of a run say is not proof: a
    command can be refused or lost.)"""
    inner.resync()

    def ask(frame: bytes):
        return records.decode_response(inner.request(frame, 2.0))

    pair, roles, ao = records.decode_dio34(ask(cmd.get_dio34())), records.decode_dio_role(ask(cmd.get_dio_role())), records.decode_ao_voltage(ask(cmd.get_ao_voltage()))
    pwm = records.decode_dio34_pwm(ask(cmd.get_dio34_pwm()))
    mode = records.decode_operating_mode(ask(cmd.get_operating_mode()))
    return {
        "d34": pair["mode_code"],
        "r1": roles[0]["role_code"],
        "r2": roles[1]["role_code"],
        "ao": ao["mv"],
        "period": pwm["period_us"] if pwm else None,
        "duty": (pwm["duty3"], pwm["duty4"]) if pwm else None,
        "standard": bool(mode and not mode["custom"] and mode["mode"] == 0),
        "running": bool(mode and mode["running"]),
    }



def refuse(text: str):
    return lambda reply: bytes([reply[0], 1]) + text.encode()




def display_at(n: int):  # the n-th health record says that a display runs
    seen = []

    def patch(p):
        seen.append(1)
        if len(seen) == n:
            p[1] |= 0x04

    return patch



# a run of the checks of the test kit
KIT_IDS = ["cabling", "analog-out", "analog-in", "dio-12-out", "dio-12-in", "dio-34", "dio-34-pwm"]
KIT_ANSWERS = {"board": "10-10-v2", "rows": None, "panel_query": False, "display": True, "kit": "plain"}


def kit_run(only, patches=None, dead=None, raw=None, sim=None, answers=None, simulated=True, person=None, late=None):
    return display_run(only, patches, dead, raw, {"uniform": True, "kit": "plain", "tee": True, **(sim or {})}, answers or dict(KIT_ANSWERS), simulated, person, late)



def left(link_) -> dict:
    """What the commands of a run leave: the direction of each port and the level of Analog Out."""
    st_ = {"d34": None, "r1": None, "r2": None, "ao": None}
    for f in link_.sent:
        if f[0] == 0xAE:
            st_["d34"] = f[1]
        elif f[0] == 0xAC:
            st_[f"r{f[1]}"] = f[2]
        elif f[0] == 0xA0:
            st_["ao"] = int.from_bytes(f[1:3], "little")
    return st_


SAFE = {"d34": 0, "r1": 1, "r2": 1, "ao": 0}


def drove(link_) -> list[str]:
    """The commands that put a level on a connector: Analog Out above 0 V, a port made an output, a level, PWM."""
    return [bytes(f).hex(" ") for f in link_.sent if (f[0] == 0xA0 and int.from_bytes(f[1:3], "little") > 0) or (f[0] == 0xAC and f[2] >= 2) or (f[0] == 0xAE and f[1] == 1) or f[0] in (0xAA, 0x92)]



def both_ends(link_) -> bool:
    """True when the commands ever made both ends of a cable outputs: Digital IO 3 and 4 while port 1 or 2 was not an input."""
    r, d34 = {1: None, 2: None}, None
    for f in link_.sent:
        if f[0] == 0xAC:
            r[f[1]] = f[2]
        elif f[0] == 0xAE:
            d34 = f[1]
        if d34 == 1 and (r[1] != 1 or r[2] != 1):
            return True
    return False



def last_ao(link_) -> int:
    sent = [f for f in link_.sent if f[0] == 0xA0]
    return int.from_bytes(sent[-1][1:3], "little") if sent else 0



def summaries(res_, ids) -> str:
    return str({k: f"{res_[k].status}: {res_[k].summary[:110]}" for k in ids if k in res_})



def two_outputs(link_) -> bool:
    """True when the commands ever made Digital IO 1 and 2 outputs at the same time."""
    r = {1: 1, 2: 1}
    for f in link_.sent:
        if f[0] == 0xAC:
            r[f[1]] = f[2]
            if r[1] >= 2 and r[2] >= 2:
                return True
    return False



def accepted(reply: bytes) -> bytes:
    return bytes([reply[0], 0]) if reply[1] else reply



class DeadAfter:
    """Opcodes that get no reply from the first time `trigger` is sent."""

    def __init__(self, trigger: int, opcodes: set) -> None:
        self.trigger, self.opcodes, self.on = trigger, opcodes, False

    def __contains__(self, op: int) -> bool:
        if op == self.trigger:
            self.on = True
        return self.on and op in self.opcodes



def other_mode(p: bytearray) -> None:
    p[1] = 1



# the PWM check
def slow_reads(p: bytearray) -> None:
    time.sleep(0.025)  # every edge of the 100 ms period is still seen, with fewer reads than the check asks for



def no_periods(p: bytearray) -> None:
    p[10:14] = bytes(4)



def wave(cycle, step=0.002, took=0.0005, seconds=2.0, start=0.002, skip=()):
    """Reads of a line whose periods are `cycle`, (high s, low s), taken in turn. `skip`: times of reads to leave out."""
    parts, at, k = [], 0.0, 0
    while at <= seconds + 1:
        high, low = cycle[k % len(cycle)]
        parts.append((at, at + high))
        at, k = at + high + low, k + 1
    out, when, i = [], start, 0
    while when <= seconds + 1e-9:
        while i + 1 < len(parts) and parts[i + 1][0] <= when + 1e-12:
            i += 1
        level = int(parts[i][0] <= when + 1e-12 < parts[i][1] - 1e-12)
        if not any(abs(when - x) < step / 4 for x in skip):
            out.append((when, level, level, when - took))
        when += step
    return out


one_short = [(0.05, 0.05)] * 5 + [(0.03, 0.07)] + [(0.05, 0.05)] * 30  # one short pulse in the whole watch


def n93(link_) -> int:
    return len([f for f in link_.sent if f[0] == 0x93])


PWM_STEPS = {cmd.set_dio34_pwm(3, 500, 100000): 1, cmd.set_dio34_pwm(4, 250): 2, cmd.set_dio34_pwm(3, 500, 1000): 3}


def where(link_) -> tuple[int, str, int]:
    """Which request for the PWM record this is: (step 1 to 3 or 0, "before" or "after"
    the watch, which watch of the step: 2 is the repeat). Told by the last PWM command, so
    a watch that this computer repeats by itself does not move the place."""
    at = max((i for i, f in enumerate(link_.sent) if f[0] == 0x92), default=None)
    if at is None:
        return (0, "", 0)
    n = len([f for f in link_.sent[at + 1 :] if f[0] == 0x93])  # this request is one of them
    return (PWM_STEPS.get(bytes(link_.sent[at]), 0), "before" if n % 2 else "after", (n + 1) // 2)



def late_count(p: bytearray, link_) -> None:
    if where(link_) == (1, "after", 1):
        time.sleep(0.5)  # this computer stops before it gets the count of periods after the first watch



def field(at: int, size: int, value: int):
    return lambda p: p.__setitem__(slice(at, at + size), value.to_bytes(size, "little"))



# the up-time of the controller
def restarted_late(p: bytearray, link_) -> None:
    if len([f for f in link_.sent if f[0] == 0xCA]) >= 2:
        p[2:6] = (300).to_bytes(4, "little")



def uptime_frozen(p: bytearray) -> None:
    p[2:6] = (5000).to_bytes(4, "little")


@section(1, real_rate=True)
def catalog() -> None:
    # ── 1. the catalog ──
    print("== checks.toml")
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
    check("no built check needs an AD3 yet", all(c["kit"] != "ad3" for c in cat["checks"] if c["built"]))
    kit_built = sorted(c["id"] for c in cat["checks"] if c["built"] and c["kit"] == "any")
    check(
        "the built checks of the test kit are the cabling, analog, Digital IO and Stop checks, and each says what it drives",
        kit_built == sorted(["cabling", "analog-out", "analog-in", "dio-12-out", "dio-12-in", "dio-34", "dio-34-pwm", "dio-roles-end", "stop"]) and all(c["drives"] for c in cat["checks"] if c["id"] in kit_built),
        str(kit_built),
    )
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


@section(1, real_rate=True)
def wire_and_records() -> None:
    # ── 2. the library's requests and records.py against the JavaScript wire ──
    print("== arena_interface and records.py against js/g6/wire.js")
    steps = [
        (cmd.get_controller_info(), "G6Wire.decodeControllerInfo", records.decode_controller_info),
        (cmd.get_firmware_version(), "G6Wire.decodeFirmwareVersion", records.decode_firmware_version),
        (cmd.get_panel_inventory(), "G6Wire.decodePanelInventory", records.decode_panel_inventory),
        (cmd.get_health(), "G6Wire.decodeHealth", records.decode_health),
        (cmd.get_panel_reply_stats(), "G6Wire.decodePanelReplySummary", records.decode_panel_reply_summary),
        (cmd.get_panel_tail(), "G6Wire.decodePanelTailTable", records.decode_panel_tail_table),
        (cmd.get_operating_mode(), "G6Wire.decodeOperatingMode", records.decode_operating_mode),
        (cmd.get_metronome(), "G6Wire.decodeMetronome", records.decode_metronome),
        (cmd.get_power_input(), "G6Wire.decodePowerInput", power_input_as_on_the_page),
        (cmd.get_panel_identity(), "G6Wire.decodeIdentitySummary", records.decode_identity_summary),
        (cmd.identity_sweep(), "G6Wire.decodePanelInventory", records.decode_panel_inventory),
        (cmd.get_panel_identity(), "G6Wire.decodeIdentitySummary", records.decode_identity_summary),
        (cmd.get_panel_identity(1), "G6Wire.decodePanelIdentity", records.decode_panel_identity),
        (cmd.get_panel_identity(8), "G6Wire.decodePanelIdentity", records.decode_panel_identity),
        (cmd.get_panel_identity(20), "G6Wire.decodePanelIdentity", records.decode_panel_identity),
        (cmd.get_analog_samples(count=5), "G6Wire.decodeAnalogSamples", records.decode_analog_samples),
        (cmd.get_analog_samples(5100, 26), "G6Wire.decodeAnalogSamples", records.decode_analog_samples),
        (cmd.get_frame_position(), "G6Wire.decodeFramePosition", records.decode_frame_position),
    ]
    job = [{"command": f, "decoder": d, "waitMs": 100} for f, d, _ in steps]
    helper = run_helper(node, {"absent": [8]}, job)
    for (frame, decoder, py_decode), reply in zip(steps, helper["replies"]):
        py = py_decode(bytes.fromhex(reply["hex"]))
        diffs: list[str] = []
        if py is None or reply["decoded"] is None:
            diffs.append(f"Python {'None' if py is None else 'record'}, JavaScript {'null' if reply['decoded'] is None else 'record'}")
        else:
            same(py, reply["decoded"], "reply", diffs)
        check(f"0x{frame[0]:02X} {decoder.split('.')[1]} decodes the same in Python", not diffs, "; ".join(diffs[:4]))
        if decoder == "G6Wire.decodePowerInput":
            on_page = {snake(k) for k in reply["decoded"] or {}}
            whole = records.decode_power_input(bytes.fromhex(reply["hex"])) or {}
            check(
                "the power input fields left out of that comparison are in the Python record and not on the page (when the page gets one, compare it there)",
                all(k in whole and k not in on_page for k in POWER_INPUT_NOT_ON_THE_PAGE) and set(whole) - set(POWER_INPUT_NOT_ON_THE_PAGE) <= on_page,
                f"python {sorted(whole)} page {sorted(on_page)}",
            )
    # The row setting, the card and the Qwiic jack.
    more = [
        (cmd.get_active_rows(), "G6Wire.decodeActiveRows"),
        (cmd.get_file_count(), "G6Wire.decodeFileCount"),
        (cmd.get_pattern_filename(2), "G6Wire.decodePatternFilename"),
        (cmd.get_pattern_info(2), "G6Wire.decodePatternInfo"),
        (cmd.get_pattern_info(CARD_FILES), "G6Wire.decodePatternInfo"),  # the last file of the card
        (cmd.get_pattern_block(2, 16, 100), "G6Wire.decodeBlock"),
        (cmd.get_i2c_scan(), "G6Wire.decodeI2cScan"),
        (cmd.get_pattern_filename(99), "G6Wire.decodePatternFilename"),
        (cmd.get_pattern_info(99), "G6Wire.decodePatternInfo"),
    ]
    try:
        card_js, why = run_helper(node, {"rows": 2}, [{"command": f, "decoder": d} for f, d in more])["replies"], ""
    except RuntimeError as e:
        card_js, why = [], str(e)
    check("the wire helper decodes the replies to the card commands", bool(card_js), why[-300:])
    rep_ = [(bytes.fromhex(r["hex"]), r["decoded"]) for r in card_js]
    if rep_:
        diffs = []
        rows_py = records.decode_active_rows(rep_[0][0])
        same(rows_py, rep_[0][1], "active rows", diffs)
        check("0xD2 decodeActiveRows decodes the same in Python, and a stored count of 2 of 4 reads as stored", not diffs and rows_py == {"rows": 2, "build_rows": 4, "cols": 10, "source": 1, "source_name": "stored", "stored": True}, f"{diffs} {rows_py}")
        check("0x80 decodeFileCount decodes the same in Python", records.decode_file_count(rep_[1][0]) == rep_[1][1] and rep_[1][1] > 0, str(rep_[1][1]))
        check("0x82 decodePatternFilename decodes the same in Python", records.decode_pattern_filename(rep_[2][0]) == rep_[2][1] and rep_[2][1], str(rep_[2][1]))
        info_py = records.decode_pattern_info(rep_[3][0])
        diffs = []
        same(info_py, rep_[3][1], "pattern info", diffs)
        check("0x88 decodePatternInfo decodes the same in Python, with the stored byte and the mark of an old file", not diffs and info_py["file_size"] > 116 and info_py["stored_byte"] == rep_[3][1]["storedByte"], "; ".join(diffs))
        last_py, diffs = records.decode_pattern_info(rep_[4][0]), []
        same(last_py, rep_[4][1], "pattern info", diffs)
        check(
            "0x88 of the last file of the card decodes the same too, and the two files differ in the mark of an old file (both states of the flag are read)",
            not diffs and last_py is not None and {info_py["old_file"], last_py["old_file"]} == {True, False},
            f"{diffs[:3]} file 2: {info_py['old_file']} {info_py['stored_byte']}, last: {last_py and (last_py['old_file'], last_py['stored_byte'])}",
        )
        blk_py = records.decode_pattern_block(rep_[5][0])
        blk_js = rep_[5][1]
        check(
            "0x8C decodeBlock decodes the same in Python: size, offset, generation, index and the bytes",
            blk_py is not None
            and (blk_py["file_size"], blk_py["offset"], blk_py["generation"], blk_py["index"], list(blk_py["data"])) == (blk_js["fileSize"], blk_js["offset"], blk_js["generation"], blk_js["index"], blk_js["data"])
            and (blk_py["offset"], blk_py["index"], len(blk_py["data"])) == (16, 2, 100)
            and blk_py["file_size"] == info_py["file_size"],
            str(blk_js)[:200],
        )
        check("0xB0 decodeI2cScan decodes the same in Python", records.decode_i2c_scan(rep_[6][0]) == rep_[6][1]["addresses"] == [], str(rep_[6][1]))
        check("a refused card request decodes to nothing in both", records.decode_pattern_filename(rep_[7][0]) is None and rep_[7][1] is None and records.decode_pattern_info(rep_[8][0]) is None and rep_[8][1] is None)
    old_file = [records.decode_pattern_info(bytes([0x88, 0]) + bytes([0, 0, 1]) + bytes(8) + bytes([b]))["old_file"] for b in (6, 7)]
    check("a 12-byte pattern info (no flags byte): a stored byte above the largest range is an old file, as on the page", old_file == [False, True], str(old_file))
    check("a bus scan whose count does not fit its bytes decodes to nothing", records.decode_i2c_scan(bytes([0xB0, 0, 2, 0x39])) is None and records.decode_i2c_scan(bytes([0xB0, 0, 2, 0x39, 0x44])) == [0x39, 0x44])
    check("a row setting no controller reports decodes to nothing", records.decode_active_rows(bytes([0xD2, 0, 5, 4, 10, 1])) is None and records.decode_active_rows(bytes([0xD2, 0, 0, 4, 10, 1])) is None and records.decode_active_rows(bytes([0xD2, 0, 2, 4, 0, 1])) is None)
    for bad_args, what in (((0, 0), "index 0"), ((1, -1), "a negative offset"), ((1, 0, BLOCK + 1), f"{BLOCK + 1} bytes")):
        try:
            cmd.get_pattern_block(*bad_args)
            ok = False
        except ValueError:
            ok = True
        check(f"a block request with {what} is refused before it is sent", ok)
    enc = helper["encoders"]
    # The checks build their commands with the lab's Python interface. The JavaScript
    # modules stay the one description of the wire: every request is compared with them.
    lib = {
        "controller_info": m.get_controller_info(),
        "firmware_version": m.get_firmware_version(),
        "panel_inventory": m.get_panel_inventory(),
        "panel_inventory_32": m.get_panel_inventory(32),
        "health": m.get_health(),
        "panel_reply_stats": m.get_panel_reply_stats(),
        "panel_tail": m.get_panel_tail(),
        "operating_mode": m.get_operating_mode(),
        "metronome": m.get_metronome(),
        "power_input": m.get_power_input(),
        "identity_sweep": m.panel_inventory_scan(m.PanelScan.IDENTITY),
        "identity_summary": m.get_panel_identity(),
        "identity_5": m.get_panel_identity(5),
        "active_rows": m.get_active_rows(),
        "file_count": m.get_file_count(),
        "pattern_filename_3": m.get_pattern_filename(3),
        "pattern_info_3": m.get_pattern_info(3),
        "pattern_block": m.get_pattern_block(3, 70000, 100),
        "pattern_block_whole": m.get_pattern_block(3, 0),
        "i2c_scan": m.get_i2c_scan(),
        "all_on_2": m.all_on(2),
        "all_off": m.all_off(),
        "stop": m.stop_display(),
        "trial_play": m.trial_params(m.TrialMode.OPEN_LOOP, 8, frame_rate=20, duration=4.0),
        "trial_back": m.trial_params(m.TrialMode.OPEN_LOOP, 300, frame_rate=-100, initial_frame=7, gain=-3, duration=2.5),
        "trial_range_2": m.trial_params(m.TrialMode.OPEN_LOOP, 8, frame_rate=20, duration=4.0, brightness_range=2),
        "frame_position": m.get_frame_position(),
        "analog_samples_latest": m.get_analog_samples(),
        "analog_samples_1": m.get_analog_samples(None, 1),
        "analog_samples_at": m.get_analog_samples(70000, 5),
        "stream_frame": m.stream_frame(bytes(i & 0xFF for i in range(4 + 20 * 203))),
        "set_operating_mode_0": m.set_operating_mode(0),
        "set_operating_mode_1": m.set_operating_mode(1),
        "set_ao_0": m.set_ao_voltage(0),
        "set_ao_5000": m.set_ao_voltage(5000),
        "get_ao": m.get_ao_voltage(),
        "set_ao_mode_0": m.set_ao_mode(0),
        "set_ao_mode_1": m.set_ao_mode(1),
        "get_analog_in": m.get_analog_in(),
        "get_analog_cal": m.get_analog_cal(),
        "digital_out_1_high": m.set_digital_out(1, 1),
        "digital_out_4_low": m.set_digital_out(4, 0),
        "dio_role_1_in": m.set_dio_role(1, records.ROLE_IN),
        "dio_role_2_out": m.set_dio_role(2, records.ROLE_OUT),
        "get_dio_role": m.get_dio_role(),
        "dio34_inputs": m.set_dio34(records.DIO34_INPUTS),
        "dio34_outputs": m.set_dio34(records.DIO34_OUTPUTS),
        "get_dio34": m.get_dio34(),
        "get_dio34_pwm": m.get_dio34_pwm(),
        "pwm_duty_3_250": m.set_dio34_pwm(3, 250),
        "pwm_4_500_100ms": m.set_dio34_pwm(4, 500, 100000),
        "get_crash_report": m.get_crash_report(),
        "get_sd_info": m.get_sd_info(),
    }
    # A whole block: the library asks for the most the controller gives (4096 bytes), the page
    # for what it reads at a time (480). Those two requests are compared up to the length.
    # A trial with no range named: the library ends the command after the duration, the page
    # adds the byte 0. Both mean the byte stored in the pattern (contract: TRIAL_PARAMS
    # param 11). With a range named the two are the same bytes (trial_range_2).
    def but_length(k: str, command: str) -> str:
        return command[: -len("00 00")] if k == "pattern_block_whole" else command

    def as_page(k: str, command: str) -> str:
        return command + " 00" if k in ("trial_play", "trial_back") else but_length(k, command)

    wrong = [k for k, v in lib.items() if as_page(k, v.command.hex(" ")) != but_length(k, enc.get(k, ""))]
    check(
        "the trials of the bring-up last a whole number of 10 ms steps (half a step is rounded to the even step by the library and upward by the page: 5 ms is 'until stopped' in the library and one step on the page)",
        all(float(100 * s).is_integer() for s in (checks.PLAY_S, checks.STOPPED_TRIAL_S)),
        f"{checks.PLAY_S} {checks.STOPPED_TRIAL_S}",
    )
    check("a trial that names range 2 ends in the byte 3 in the library and on the page (0 = the stored byte, 1 to 7 = range 0 to 6)", lib["trial_range_2"].command[-1] == 3 == bytes.fromhex(enc["trial_range_2"])[-1], enc["trial_range_2"])
    check(
        "the length of a block request, in 2 bytes: the library asks for 100 and for 4096 bytes (the most in one reply), the page for 100 and for 480 (what it reads at a time)",
        [lib[k].command[-2:] for k in ("pattern_block", "pattern_block_whole")] == [(100).to_bytes(2, "little"), (4096).to_bytes(2, "little")]
        and [bytes.fromhex(enc[k])[-2:] for k in ("pattern_block", "pattern_block_whole")] == [(100).to_bytes(2, "little"), (480).to_bytes(2, "little")],
        f"{lib['pattern_block_whole'].command.hex(' ')} / {enc['pattern_block_whole']}",
    )
    check("every request the library builds (arena_interface.messages) is the same bytes as the JavaScript encoder (a whole block: but for its length; a trial with no range: but for the page's last byte 0)", not wrong and set(lib) == set(enc), str(wrong) + str(set(lib) ^ set(enc)))
    check(
        "the refresh rate setter is the library's alone (js/g6/wire.js has none: the operating mode sets the rate): opcode 0x16 and the rate in 2 bytes",
        m.set_refresh_rate(200).command == bytes([0x16, 200, 0]),
        m.set_refresh_rate(200).command.hex(" "),
    )
    echo = {k: (v.command[0], int(v.opcode)) for k, v in lib.items()}
    check("the library's opcode of each request is the first byte of its command (0x32 for a streamed frame)", all(a == b for a, b in echo.values()) and int(lib["stream_frame"].opcode) == 0x32, str({k: v for k, v in echo.items() if v[0] != v[1]}))
    # The records of the outputs and inputs, from a controller whose inputs were calibrated.
    # The page's decoders read the same bytes. 1250 mV is a level the converter of Analog Out
    # gives exactly (1024 of its 4096 steps).
    kit_link = SimLink({"uniform": True, "kit": "plain", "tee": True, "cal": "both", "upMs": 1000})
    try:
        for f in (cmd.set_dio34(records.DIO34_INPUTS), cmd.set_dio_role(2, records.ROLE_IN), cmd.set_dio_role(1, records.ROLE_OUT), cmd.set_digital_out(1, 1), cmd.set_ao_voltage(1250)):
            kit_link.request(f)
        time.sleep(0.1)  # the inputs are averages of 1 ms samples
        kit_steps = [
            (cmd.get_ao_voltage(), "G6Wire.decodeAoVoltage", records.decode_ao_voltage),
            (cmd.get_analog_in(), "G6Wire.decodeAnalogIn", records.decode_analog_in),
            (cmd.get_analog_cal(), "G6Wire.decodeAnalogCal", records.decode_analog_cal),
            (cmd.get_dio_role(), "G6Wire.decodeDioRole", records.decode_dio_role),
            (cmd.get_dio34(), "G6Wire.decodeDio34", records.decode_dio34),
            (cmd.get_dio34_pwm(), "G6Wire.decodeDio34Pwm", records.decode_dio34_pwm),
            (cmd.get_crash_report(), "G6Wire.decodeCrashReport", records.decode_crash_report),
            (cmd.get_sd_info(), "G6Wire.decodeSdInfo", records.decode_sd_info),
        ]
        kit_replies = [kit_link.request(f) for f, _d, _p in kit_steps]
    finally:
        kit_link.close()
    kit_js = run_helper(node, {}, [{"raw": r.hex(" "), "decoder": d} for r, (_f, d, _p) in zip(kit_replies, kit_steps)])["replies"]
    kit_py = {}
    for (frame, decoder, py_decode), raw_reply, reply in zip(kit_steps, kit_replies, kit_js):
        py, js = py_decode(raw_reply), reply["decoded"]
        kit_py[frame[0]] = py
        diffs = []
        if py is None or js is None:
            diffs.append(f"Python {'None' if py is None else 'record'}, JavaScript {'null' if js is None else 'record'}")
        elif frame[0] == 0xA1:  # the page gives the level alone
            if py["mv"] != js:
                diffs.append(f"{py['mv']} != {js}")
        else:
            # Python only: ch2_repeat (the page's decoder gives the flags as a number; G6Wire.ai2CalRepeat reads the bit, see below). The page calls the capacity capacityGB.
            same({k: v for k, v in py.items() if k not in ("ch2_repeat", "capacity_gb")} if isinstance(py, dict) else py, js, "reply", diffs)
            if isinstance(py, dict) and "capacity_gb" in py and py["capacity_gb"] != js["capacityGB"]:
                diffs.append(f"capacity {py['capacity_gb']} != {js['capacityGB']}")
        check(f"0x{frame[0]:02X} {decoder.split('.')[1]} decodes the same in Python", not diffs, "; ".join(diffs[:4]))
    check(
        "those records hold what was set: Analog Out 1250 mV (within 2 mV: the level its converter holds), Digital IO 1 an output and high, Digital IO 3 reads it over the kit's cable, and the calibrated Analog In 1 reads Analog Out within 10 mV",
        kit_py[0xA1] and abs(kit_py[0xA1]["mv"] - 1250) <= 2 and kit_py[0xAD][0] == {"port": 1, "role": "out_programmable", "role_code": 2, "level": 1} and kit_py[0xAF]["level3"] == 1 and kit_py[0xAF]["level4"] == 0 and abs(kit_py[0xA4]["ain1_mv"] - 1250) <= 10 and kit_py[0xA4]["cal1"],
        f"{kit_py[0xA1]} {kit_py[0xAD]} {kit_py[0xAF]} {kit_py[0xA4]}",
    )
    cal_py, crash_py, sd_py = kit_py[0xA7], kit_py[0xCC], kit_py[0xCD]
    check(
        "the calibration record of inputs that the firmware calibrated against Analog Out: two points per input (0 V at the nominal count within 1, and 5 V), the method, a copy on the card, and nothing to repeat",
        cal_py and not cal_py["ch2_repeat"] and cal_py["sd_copy_written"] and [c["valid"] for c in cal_py["channels"]] == [True, True] and cal_py["channels"][0]["mv_b"] == 5000 and cal_py["channels"][0]["method"] == 3 and abs(cal_py["channels"][0]["raw_a"] - records.AI_NOMINAL_ZERO_COUNTS) < 1,
        str(cal_py),
    )
    check("the crash record of a controller that did not stop on a fault: none present, and no fault named", crash_py and not crash_py["present"] and crash_py["fault_name"] is None and crash_py["len"] == 0, str(crash_py))
    # The same two records, changed on the line: a flag set, a fault written in.
    changed = SimLink({"uniform": True, "cal": "both", "calRepeat": True, "crash": "fault"})
    try:
        cal_raw, crash_raw = changed.request(cmd.get_analog_cal()), changed.request(cmd.get_crash_report())
        changed.line.clear()  # the same controller, as the firmware gives the records
        cal_as_is = changed.request(cmd.get_analog_cal())
        cal_py, crash_as_is = records.decode_analog_cal(cal_as_is), records.decode_crash_report(changed.request(cmd.get_crash_report()))
    finally:
        changed.close()
    cal_flag, crash_fault = records.decode_analog_cal(cal_raw), records.decode_crash_report(crash_raw)
    check("that controller's own records: nothing to repeat, and no fault", cal_py and not cal_py["ch2_repeat"] and crash_as_is and not crash_as_is["present"], f"{cal_py} {crash_as_is}")
    check(
        "a calibration record with the flag 'Analog In 2 must be repeated' set on the line: the flag is read, and the rest is as the firmware stored it",
        cal_flag and cal_flag["ch2_repeat"] and {k: v for k, v in cal_flag.items() if k != "ch2_repeat"} == {k: v for k, v in cal_py.items() if k != "ch2_repeat"},
        str(cal_flag),
    )
    page_cal = run_helper(node, {}, [{"raw": raw.hex(" "), "decoder": "G6Wire.decodeAnalogCal", "then": "G6Wire.ai2CalRepeat"} for raw in (cal_raw, cal_as_is)])["replies"]
    check(
        "the page decodes both records and reads the same flag from the same bytes: set on the changed record, not set on the firmware's",
        all(isinstance(r["decoded"], dict) for r in page_cal) and [r["then"] for r in page_cal] == [True, False],
        str([(type(r["decoded"]).__name__, r["then"]) for r in page_cal]),
    )
    crash_js = run_helper(node, {}, [{"raw": crash_raw.hex(" "), "decoder": "G6Wire.decodeCrashReport"}])["replies"][0]["decoded"]
    crash_diffs: list = []
    if crash_fault is None or crash_js is None:
        crash_diffs.append("a decoder gave nothing")
    else:
        same(crash_fault, crash_js, "reply", crash_diffs)
    check(
        "a crash record with a fault written in on the line: the fault and its address, and the page's decoder reads the same",
        crash_fault and crash_fault["present"] and crash_fault["fault_name"] == "HardFault" and crash_fault["ret_addr"] == 0x6000ABCD and not crash_diffs,
        f"{crash_fault} {crash_diffs[:4]}",
    )
    check("the SD card record: mounted, type, size, file system, product name", sd_py and sd_py["mounted"] and sd_py["card_type_name"] == "SDHC/SDXC" and sd_py["capacity_gb"] == 17.18 and sd_py["fat_type_name"] == "FAT32" and sd_py["pnm"] == "MCARD", str(sd_py))
    check("a record of the wrong length decodes to nothing", records.decode_analog_cal(kit_replies[2][:-1]) is None and records.decode_dio_role(bytes([0xAD, 0, 1, 0])) is None and records.decode_dio34(bytes([0xAF, 0, 1, 0, 0])) is None)
    check("the reset cause is named by its bits", records.reset_cause_text(0x01) == "power-on" and records.reset_cause_text(0x11) == "power-on, watchdog" and "not named" in records.reset_cause_text(0))
    for what, call in (
        ("Analog Out above 5 V", lambda: cmd.set_ao_voltage(5001)),
        ("a negative level of Analog Out", lambda: cmd.set_ao_voltage(-1)),
        ("a role for Digital IO 3", lambda: cmd.set_dio_role(3, 1)),
        ("role 4", lambda: cmd.set_dio_role(1, 4)),
        ("a level for port 5", lambda: cmd.set_digital_out(5, 1)),
        ("direction 2 of Digital IO 3 and 4", lambda: cmd.set_dio34(2)),
        ("edges to record on outputs", lambda: cmd.set_dio34(1, 1)),
        ("a PWM duty above 1000", lambda: cmd.set_dio34_pwm(3, 1001)),
        ("PWM on Digital IO 1", lambda: cmd.set_dio34_pwm(1, 500)),
        ("a PWM period of 50 us", lambda: cmd.set_dio34_pwm(3, 500, 50)),
        ("an operating mode that is not in the table", lambda: cmd.set_operating_mode(2)),
        ("an Analog Out mode 2", lambda: cmd.set_ao_mode(2)),
    ):
        try:
            call()
            ok = False
        except ValueError:
            ok = True
        check(f"{what} is refused before it is sent", ok)
    const = helper["constants"]
    diffs = []
    same(records.MODES, const["modes"], "MODES", diffs)
    check("the mode table equals the page's", not diffs and len(records.MODES) == len(const["modes"]), "; ".join(diffs))
    check("mode record version and the custom value equal the page's", m.OPERATING_MODE_RECORD_VERSION == const["modeVersion"] and records.MODE_CUSTOM == const["modeCustom"])
    check(
        "the row source names, the largest range and the largest block (4096 bytes) equal the page's; the page reads 480 bytes at a time",
        [source.name.lower() for source in m.RowsSource] == const["activeRowsSourceNames"] and records.PATTERN_BLOCK_MAX == m.PATTERN_BLOCK_MAX == const["blockBytesLimit"] == 4096 and const["blockBytes"] == 480 and records.RANGE_MAX == const["rangeMax"],
        f"{const['activeRowsSourceNames']} {const['blockBytes']} {const['blockBytesLimit']} {const['rangeMax']}",
    )
    check(
        "the sample request limits and the playing mode equal the page's",
        (records.SAMPLES_MAX, int.from_bytes(cmd.get_analog_samples()[1:5], "little"), OPEN_LOOP) == (const["samplesMax"], const["samplesLatest"], const["modeOpenLoop"]),
        f"{const['samplesMax']} {const['samplesLatest']} {const['streamBlockBytes']} {const['modeOpenLoop']}",
    )
    samples = records.decode_analog_samples(bytes.fromhex(helper["replies"][15]["hex"]))
    check(
        "0x97: 5 samples asked give 5, each with the supply current, and the record says the board measures it",
        samples is not None and samples["count"] == 5 and len(samples["samples"]) == 5 and samples["supply_present"] and all(x["supply_ma"] > 0 for x in samples["samples"]),
        str(samples)[:200],
    )
    check("0x97: a reply cut inside a sample decodes to nothing", records.decode_analog_samples(bytes.fromhex(helper["replies"][15]["hex"])[:-3]) is None)
    check("0xD5 (no JavaScript encoder), as the library builds it: [D5 flags], bit 0 the check, bit 1 the clear", [m.set_panel_reply_check(c, clear=k).command.hex(" ") for c, k in ((True, True), (True, False), (False, True))] == ["d5 03", "d5 01", "d5 02"])
    for bad_range in (-1, 7):
        try:
            cmd.all_on(bad_range)
            ok = False
        except ValueError:
            ok = True
        check(f"all-on with range {bad_range} is refused before it is sent", ok)
    levels_file = (BRINGUP / "patterns" / "10-10" / "card" / "bringup_07_levels_16f.pat").read_bytes()
    body = patfile.stream_payload(levels_file, 3, 20)
    check(
        "a streamed frame cut from a pattern file: FR, the frame number, the first 20 blocks as in the file, each ending in the file's range",
        body[:4] == b"FR\x03\x00" and len(body) == 4 + 20 * 203 and body == levels_file[18 + 3 * (4 + 40 * 203 + 2) :][: 4 + 20 * 203] and all(body[4 + 203 * i + 202] == 3 for i in range(20)) and body[4 + 2] == 0x33,
        body[:8].hex(" "),
    )
    for bad_args, what in (((levels_file, 16, 20), "a frame past the end"), ((levels_file, 0, 41), "more positions than the file holds"), ((levels_file, 0, 0), "no position"), ((b"G6PX" + levels_file[4:], 0, 20), "a file that is no pattern"), ((levels_file[:-1], 0, 20), "a cut file")):
        try:
            patfile.stream_payload(*bad_args)
            ok = False
        except ValueError:
            ok = True
        check(f"a streamed frame from {what} is refused before it is sent", ok)
    check("the board table equals the page's", {str(k): v for k, v in records.BOARDS.items()} == const["boards"], str(const["boards"]))
    # Bit 20 has one name everywhere: the firmware's (constants.h: feature_bit_framed_link),
    # the library's (Feature.FRAMED_LINK), the page's and records.py's.
    check("the page names bit 20 (the command frame) as the firmware does", const["feature"].get("FRAMED_LINK") == records.FEATURE["framed_link"] == 20, str(const["feature"]))
    # Four bits have a longer name on the page than in records.py.
    page_name = {"qwiic_i2c": "qwiic", "panel_bank_windows": "panel_windows", "range_byte": "range", "modes_metronome": "modes"}
    js_feature = {page_name.get(k.lower(), k.lower()): v for k, v in const["feature"].items()}
    check("no two names of the page fall on one name here, and the page uses no bit twice", len(js_feature) == len(const["feature"]) == len(set(const["feature"].values())), str(const["feature"]))
    off = {k: v for k, v in js_feature.items() if records.FEATURE.get(k) != v}
    check("the feature bits equal the page's", not off, str(off))
    check(
        "the page names every feature bit that records.py names (21, bits 0 to 20), and no bit is used twice",
        set(js_feature) == set(records.FEATURE) and sorted(records.FEATURE.values()) == list(range(21)) and set(records.FEATURE_TEXT) == set(records.FEATURE.values()),
        str(set(js_feature) ^ set(records.FEATURE)),
    )
    check("panel display and USB-C state names equal the page's", records.PANEL_DISPLAY_NAMES == const["panelDisplayNames"] and records.PD_STATE_NAMES == const["pdStateNames"])
    # records.py holds names and limits of its own beside the library's: they must be the library's
    one_bit = lambda flags: {f.name.lower(): f.value for f in flags if f.value & (f.value - 1) == 0}  # noqa: E731
    check(
        "the feature bits of records.py are the library's, name by name, and each has a text",
        records.FEATURE == {name: value.bit_length() - 1 for name, value in one_bit(m.Feature).items()} and set(records.FEATURE_TEXT) == set(records.FEATURE.values()),
        str(set(records.FEATURE.items()) ^ {(name, value.bit_length() - 1) for name, value in one_bit(m.Feature).items()}),
    )
    check(
        "the capability bits, the scan flags, the panel statuses, the port roles and the modes of records.py are the library's",
        (records.CAP_HEALTH, records.CAP_IO_EXT) == (int(m.Capability.HEALTH), int(m.Capability.IO_EXT))
        and records.INVENTORY_FLAGS == one_bit(m.PanelInventoryFlag)
        and records.PANEL_STATUS_NAMES == [status.name.lower() for status in m.PanelStatus]
        and (records.ROLE_OFF, records.ROLE_IN, records.ROLE_OUT, records.ROLE_FRAMESCAN) == tuple(int(role) for role in m.DioRole)
        and (records.DIO34_INPUTS, records.DIO34_OUTPUTS) == (int(m.Dio34Mode.INPUTS), int(m.Dio34Mode.OUTPUTS))
        and [mode["value"] for mode in records.MODES] == [int(mode) for mode in m.OperatingMode],
    )
    check(
        "the limits of records.py are the library's: the largest range, the block of a file, the samples of one reply, the calibration record version",
        (records.RANGE_MAX, records.PATTERN_BLOCK_MAX, records.SAMPLES_MAX, records.ANALOG_CAL_VERSION) == (m.RANGE_MAX, m.PATTERN_BLOCK_MAX, m.ANALOG_SAMPLES_MAX, m.ANALOG_CAL_VERSION),
    )
    # a record the library does not read: nothing, and the library's words for it
    mode_reply = SimLink({"uniform": True})
    try:
        good_mode = mode_reply.request(cmd.get_operating_mode())
    finally:
        mode_reply.close()
    cut_mode = good_mode[:-4]
    old_mode = good_mode[:2] + bytes([1]) + good_mode[3:]
    why_cut, why_old = records.reason(records.decode_operating_mode, cut_mode), records.reason(records.decode_operating_mode, old_mode)
    check(
        "a mode record that is cut, or of another version, decodes to nothing, and reason() gives the library's words; a good one gives none",
        records.decode_operating_mode(good_mode) is not None and records.reason(records.decode_operating_mode, good_mode) == "" and records.decode_operating_mode(cut_mode) is None and why_cut != "" and records.decode_operating_mode(old_mode) is None and "version 1;" in why_old,
        f"cut: {why_cut!r}; version 1: {why_old!r}",
    )
    c = known(checks.Context(RawLink(lambda fr: old_mode), {}))
    rec = c.read(records.decode_operating_mode, m.get_operating_mode(), "operating mode")
    check(
        "a reply the library does not read stops the run, and the fault names the library's reason",
        rec is None and c.state.get("link_failed") == f"operating mode: the reply does not decode ({why_old})" and "version 1;" in why_old,
        str(c.state.get("link_failed")),
    )
    refused_mode = bytes([good_mode[0], 1]) + b"no"
    c = known(checks.Context(RawLink(lambda fr: refused_mode), {}))
    check(
        "a refused reply is a whole answer: it decodes to nothing and does not stop the run",
        c.read(records.decode_operating_mode, m.get_operating_mode(), "operating mode") is None and not c.state.get("link_failed") and records.refusal_text(refused_mode) == "no",
        str(c.state.get("link_failed")),
    )
    check("a cut reply decodes to nothing", records.decode_response(bytes([0xC2])) is None and records.decode_controller_info(bytes([0xC2, 0])) is None)
    check("a refused reply gives its reason", records.refusal_text(bytes([0x1D, 1]) + b"no!") == "no!" and records.decode_operating_mode(bytes([0x1D, 1]) + b"no!") is None)

    # where the library and the JavaScript read a reply differently (see the head of records.py)

    own = SimLink({"uniform": True, "kit": "plain"})
    try:
        crash_good = own.request(cmd.get_crash_report())
        info_good = own.request(cmd.get_controller_info())
        fw_good = own.request(cmd.get_firmware_version())
        pat_good = own.request(cmd.get_pattern_info(2))
        pwm_good = own.request(cmd.get_dio34_pwm())
        dio34_good = own.request(cmd.get_dio34())
        ain_good = own.request(cmd.get_analog_in())
        ao_good = own.request(cmd.get_ao_voltage())
        sd_good = own.request(cmd.get_sd_info())
    finally:
        own.close()
    def unread(why: str) -> bool:
        """The library said that it does not read the reply (its ProtocolError), and did not fail on it."""
        return bool(why) and "the library failed" not in why

    cuts = {n: (records.decode_crash_report(cut_to(crash_good, n)), records.reason(records.decode_crash_report, cut_to(crash_good, n))) for n in (40, 43, 44, 127)}
    check(
        "a crash record that is cut is no record, at 40 bytes and at 127 (the JavaScript reads one from 44); all 128 bytes decode",
        len(crash_good) - 2 == m.CRASH_REPORT_SIZE == 128 and records.decode_crash_report(crash_good) is not None and all(rec is None and unread(why) for rec, why in cuts.values()),
        f"{len(crash_good) - 2} bytes; {cuts}",
    )
    # The line options of a test's link (LINE_OPTIONS): `features` is a mask over the list the
    # firmware gives, bit 20 (the frame) follows `framedLink` alone, and no other bit moves.
    all_21, no_20 = (1 << 21) - 1, ((1 << 21) - 1) & ~(1 << 20)
    listed = {}
    for key, options in (("listed, taken away", {"features": all_21, "framedLink": False}), ("not listed, added", {"features": no_20}), ("the model's own list, taken away", {"framedLink": False}), ("the model's own list", {}), ("a mask of 14 bits", {"features": 0x3FFF})):
        one = SimLink({"uniform": True, **options})
        try:
            listed[key] = records.decode_controller_info(one.request(cmd.get_controller_info()))["feature_bits"]
        finally:
            one.close()
    check(
        "a test's link changes the feature list on the line: {'framedLink': false} takes bit 20 away, every other bit stays; without it bit 20 stays also when the mask `features` leaves it out; a mask takes away every bit it does not name, and adds none",
        listed["listed, taken away"] == no_20 and listed["not listed, added"] == all_21 and listed["the model's own list, taken away"] == listed["the model's own list"] & ~(1 << 20) and listed["the model's own list"] & (1 << 20) and listed["a mask of 14 bits"] == (listed["the model's own list"] & 0x3FFF) | (1 << 20),
        str({k: hex(v) for k, v in listed.items()}),
    )
    lists = [cut_to(info_good, 8) + tail for tail in (b"", bytes([0]), bytes([2, 0, 0]), bytes([2, 0x01, 0x40]))]
    check(
        "controller info: no feature list and a list of no bytes read None, a list that names no feature reads 0 (the library's `features` is the same for all three), a list reads its bits",
        [records.decode_controller_info(r)["feature_bits"] for r in lists] == [None, None, 0, 0x4001] and len({m.decode_controller_info(r[2:]).features for r in lists[:3]}) == 1,
        str([records.decode_controller_info(r) for r in lists]),
    )
    dirty_text = fw_good[:6] + b"ab\x00\x07cd\xff " + fw_good[14:]
    odd_text = fw_good[:6] + b"06a\xff6f25" + fw_good[14:]
    check(
        "firmware version: a text ends at its first zero byte, and a byte that is not printing ASCII reads '?', so a damaged commit does not read as a clean one and no control character reaches the report",
        records.decode_firmware_version(dirty_text)["sha"] == "ab" and records.decode_firmware_version(odd_text)["sha"] == "06a?6f25" and len(records.decode_firmware_version(fw_good)["sha"]) >= 7,
        repr((records.decode_firmware_version(dirty_text)["sha"], records.decode_firmware_version(odd_text)["sha"])),
    )
    odd_levels = pat_good[:4] + bytes([7]) + pat_good[5:]
    levels = {code: records.decode_pattern_info(pat_good[:4] + bytes([code]) + pat_good[5:]) for code in (0, 1, 2, 7)}
    check(
        "pattern info: levels code 1 reads 1 and code 2 reads 2; codes 0 and 7 do not decode, and the reason names the code",
        levels[1]["gs_val"] == 1 and levels[2]["gs_val"] == 2 and levels[0] is None and levels[7] is None and "7" in records.reason(records.decode_pattern_info, odd_levels) and unread(records.reason(records.decode_pattern_info, odd_levels)),
        f"{levels} {records.reason(records.decode_pattern_info, odd_levels)!r}",
    )
    other_version = sd_good[:2] + bytes([2]) + sd_good[3:]  # a whole record of a mounted card, status 0, that says version 2
    check(
        "SD card record: a whole record that says another version does not decode, by its version alone",
        records.decode_sd_info(sd_good) is not None and records.decode_sd_info(sd_good)["mounted"] and sd_good[2] == m.SD_INFO_VERSION and records.decode_sd_info(other_version) is None and "version 2" in records.reason(records.decode_sd_info, other_version),
        f"{records.decode_sd_info(sd_good)} / {records.reason(records.decode_sd_info, other_version)!r}",
    )
    js_differs = run_helper(node, {}, [{"raw": dirty_text.hex(" "), "decoder": "G6Wire.decodeFirmwareVersion"}, {"raw": odd_levels.hex(" "), "decoder": "G6Wire.decodePatternInfo"}, {"raw": cut_to(crash_good, 44).hex(" "), "decoder": "G6Wire.decodeCrashReport"}])["replies"]
    check(
        "where the library is stricter than the JavaScript, the difference is the one records.py names: the page drops the bytes of a damaged commit, reads levels code 7 as a record, and reads a crash record of 44 bytes",
        js_differs[0]["decoded"]["sha"] == "abcd" and js_differs[1]["decoded"] is not None and js_differs[2]["decoded"] is not None,
        str([r["decoded"] for r in js_differs])[:300],
    )
    # Two records for the decoders, made here from the empty one: a length and a fault number without a name; a named fault number with no length.
    odd_fault = crash_good[:2] + (11).to_bytes(4, "little") + (7).to_bytes(4, "little") + crash_good[10:]
    no_length = crash_good[:6] + (3).to_bytes(4, "little") + crash_good[10:]  # a fault number in a record that is not a crash record
    altered = [(r, "G6Wire.decodeControllerInfo", records.decode_controller_info) for r in lists]
    altered += [(r, "G6Wire.decodeCrashReport", records.decode_crash_report) for r in (odd_fault, no_length)]
    js_altered = run_helper(node, {}, [{"raw": r.hex(" "), "decoder": d} for r, d, _ in altered])["replies"]
    diffs = []
    for (r, d, py_decode), reply in zip(altered, js_altered):
        py = py_decode(r)
        if py is None or reply["decoded"] is None:
            diffs.append(f"{d}: Python {'None' if py is None else 'record'}, JavaScript {'null' if reply['decoded'] is None else 'record'}")
        else:
            same(py, reply["decoded"], d.split(".")[1], diffs)
    check(
        "replies that are altered (feature lists, fault numbers) decode the same as in JavaScript",
        not diffs and records.decode_crash_report(odd_fault)["fault_name"] == "exception_7" and records.decode_crash_report(no_length)["present"] is False and records.decode_crash_report(no_length)["fault_name"] is not None,
        "; ".join(diffs[:5]),
    )
    older = {
        "PWM record without its time limit (14 bytes)": (records.decode_dio34_pwm, pwm_good, 14),
        "Analog Out record without its status (2 bytes)": (records.decode_ao_voltage, ao_good, 2),
        "Analog In reading without its flags (4 bytes)": (records.decode_analog_in, ain_good, 4),
    }
    for name, (dec, good_reply, n) in older.items():
        check(
            f"no older records: a {name} does not decode, and the reason is the library's",
            dec(good_reply) is not None and dec(cut_to(good_reply, n)) is None and unread(records.reason(dec, cut_to(good_reply, n))),
            f"{len(good_reply) - 3} bytes; {records.reason(dec, cut_to(good_reply, n))!r}",
        )
    lib_modes = {int(k): v for k, v in m.OPERATING_MODES.items()}
    check(
        "the bring-up's table of the operating modes says what the library's says (panel display mode, refresh rate, dark on error)",
        {mo["value"]: (mo["panel_display"], mo["refresh_hz"], mo["dark_on_error"]) for mo in records.MODES} == {k: (int(v.panel_display_mode), v.refresh_rate, v.dark_on_error) for k, v in lib_modes.items()},
        str(lib_modes),
    )

    # a decoder never raises: the library itself failing on a reply is "does not decode", with what failed
    real_dio34 = m.decode_dio34

    def library_breaks(payload):
        raise RuntimeError("the library broke (test)")

    raised, c = "", None
    try:
        m.decode_dio34 = library_breaks
        broke, broke_why = records.decode_dio34(dio34_good), records.reason(records.decode_dio34, dio34_good)
        c = known(checks.Context(SimLink({"uniform": True, "kit": "plain"}), {}))
        try:
            c.state["own_outputs"] = True
            c.last_outputs_off()
        finally:
            c.link.close()
    except Exception as e:
        raised = f"{type(e).__name__}: {e}"
    finally:
        m.decode_dio34 = real_dio34
    check(
        "a library decoder that fails with another error gives no record and its reason, never an exception",
        raised == "" and broke is None and broke_why == "the library failed on this reply (RuntimeError: the library broke (test))" and records.decode_dio34(dio34_good) is not None,
        f"{raised} {broke_why!r}",
    )
    last_sent = [bytes.fromhex(e["tx"])[0] for e in c.trace] if c else []
    check(
        "the last resort for the outputs goes on past such a failure: all seven requests are sent, the outputs are not confirmed, and the run is not whole",
        raised == "" and len(last_sent) == 7 and all(e["rx"] for e in c.trace) and c.state.get("outputs_left_on") is True and c.state.get("own_outputs") is True and "could not be confirmed off" in (c.state.get("link_failed") or ""),
        f"{raised} {[hex(o) for o in last_sent]} {c.state if c else None}",
    )

    # one reply is decoded once, whoever reads it
    calls = {"n": 0}

    def counted(payload):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("fails the first time only (test)")
        return real_dio34(payload)

    try:
        m.decode_dio34 = counted
        split = records.decode_response(dio34_good)
        first, why_first, again = records.decode_dio34(split), records.reason(records.decode_dio34, split), records.decode_dio34(split)
        fresh = records.decode_dio34(records.decode_response(dio34_good))
    finally:
        m.decode_dio34 = real_dio34
    check(
        "one reply is decoded once: a library that fails on the first call and not on the second gives the same answer to every reader of that reply (no record, with the reason); another reply is decoded for itself",
        first is None and again is None and "fails the first time only" in why_first and fresh is not None and calls["n"] == 2 and isinstance(split, dict) and split == dict(split),
        f"{first} {again} {why_first!r} {calls}",
    )
    real_ao_status, raised = m.decode_ao_status, ""
    try:
        del m.decode_ao_status
        checks.last_resorts()
    except Exception as e:
        raised = f"{type(e).__name__}: {e}"
    finally:
        m.decode_ao_status = real_ao_status
    check(
        "a library without a decoder that confirms a last resort: found before the port is opened, with the same advice as a command that cannot be built",
        raised.startswith("LinkError") and "decode_ao_status" in raised and "pixi install" in raised and checks.last_resorts(),
        raised,
    )

    # the installed library must be the commit that pixi.toml pins
    with tempfile.TemporaryDirectory(prefix="bringup-pin-") as pin_dir:
        toml = Path(pin_dir) / "pixi.toml"
        toml.write_text('[pypi-dependencies]\narena-interface = { git = "https://github.com/reiserlab/arena-interface.git", rev = "' + "a" * 40 + '" }\n', encoding="utf-8")
        other_pin = bringup.library_problem(toml)
        toml.write_text('[pypi-dependencies]\narena-interface = { path = "../arena-interface", editable = true }\n', encoding="utf-8")
        path_pin = bringup.library_problem(toml)
        no_file = bringup.library_problem(Path(pin_dir) / "none.toml")
    check(
        "the installed arena_interface is the commit the repository pins; another pin gives the advice to run pixi install; a pin without a commit (a path) and a missing pixi.toml are not checked",
        bringup.library_problem() == "" and "aaaaaaa" in other_pin and "pixi install" in other_pin and path_pin == "" and no_file == "",
        f"{bringup.library_problem()!r} / {other_pin!r}",
    )
    real_problem, opened = bringup.library_problem, []
    real_sim = bringup.SimLink
    try:
        bringup.library_problem = lambda *a: "The Python package arena_interface is not the commit that the repository pins (test)."
        bringup.SimLink = lambda *a, **k: opened.append(1) or real_sim(*a, **k)
        with tempfile.TemporaryDirectory(prefix="bringup-pin-") as pin_dir:
            rc, out = run_main(["--sim", "--yes", "--no-open", "--rigs-dir", pin_dir])
    finally:
        bringup.library_problem, bringup.SimLink = real_problem, real_sim
    check("a run with another commit of the library than the pinned one ends before the link is opened, with status 2 and what to do", rc == 2 and "not the commit that the repository pins" in out and not opened and "Traceback" not in out, f"rc {rc} opened {opened} {out[-200:]}")


@section(12, real_rate=True)
def sim_runs() -> None:
    # ── 3. whole runs against the simulated controller ──
    print("== pixi run bringup -- --sim")
    built = [c for c in cat["checks"] if c["built"]]
    tmp = Path(tempfile.mkdtemp(prefix="bringup-test-"))
    try:
        rc, out, run_dir = run_bringup(["--sim", "--by", "tester"], tmp / "a")
        check("a default simulated run exits 0", rc == 0, out[-400:])
        st = statuses(run_dir) if run_dir else {}
        # The firmware checked the panels' replies while it started (the 20 positions of the rows
        # it does not drive gave none: explained). The simulator has no processor load.
        want = {
            "connect": "pass", "features": "pass", "board": "pass", "mode-after-boot": "pass",
            "panels-present": "pass", "panel-identity": "pass", "panels-same": "check", "panel-replies": "pass", "panel-replies-end": "not_run", "dio-roles-end": "not_run",
            "panel-temperature": "pass", "metronome-rest": "pass", "power-input": "pass", "controller-load": "pass",
            "hardware-record": "pass", "active-rows": "pass", "sd-demo-patterns": "pass", "qwiic": "pass",
            "panel-map": "not_run", "all-on-off": "not_run", "colors-gray": "not_run", "range": "not_run", "play-pattern": "not_run",
            # the display checks of the second batch, and the checks of the test kit: not allowed in a default run
            "range-refused": "not_run", "mode-standard": "not_run", "mode-locks": "not_run", "stop": "not_run",
            "cabling": "not_run", "analog-out": "not_run", "analog-in": "not_run", "dio-12-out": "not_run", "dio-12-in": "not_run", "dio-34": "not_run", "dio-34-pwm": "not_run",
            # the demo patterns on the card of the simulated arena are old files; no calibration is stored
            "sd-card": "pass", "old-patterns": "check", "sd-readback": "pass", "analog-cal-check": "check", "health": "pass",
        }  # fmt: skip
        firmware_result = st.pop("firmware", None)
        check("every built check has the expected result (the simulated arena has two panel versions, and its card holds the test patterns)", st == want, str({k: v for k, v in st.items() if want.get(k) != v}))
        check("Controller firmware passes, or is to check when the simulator was built from changed code (no release build)", firmware_result in ("pass", "check"), str(firmware_result))
        if run_dir:
            html_text = (run_dir / "report.html").read_text(encoding="utf-8")
            check("the report starts with the checklist", 0 < html_text.find('id="checklist"') < html_text.find('id="detail"'))
            check("the report says the run was simulated", "Simulated controller." in html_text)
            check("the report names every built function", all(c["function"] in html_text for c in built))
            check("the report teaches: what it is, what proves it, what it means", all(h in html_text for h in ("What it is", "What proves it", "What the result means")))
            check("the report lists the planned checks", 'id="planned"' in html_text and "Analog In calibration" in html_text)
            check("the report holds the wire trace", "&gt; c2\n" in html_text)
            data_trace = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8"))["trace"]
            lines = (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
            check("every command is also in trace.jsonl, written as it was sent", len(lines) == 1 + 2 * len(data_trace) and json.loads(lines[1])["tx"] == "c2", f"{len(lines)} lines")
            head = json.loads(lines[0])
            check("the first line of trace.jsonl says what its rows hold (trace_format 2) and which run and script wrote them: a stopped run leaves no other file", head.get("trace_format") == 2 and head.get("run") == run_dir.name and bool(head.get("script")), str(head))
            data = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8"))
            check(
                "bringup.json names its run (the folder, as the hardware record does) and says how the run went",
                data["meta"]["run"] == run_dir.name and data["meta"]["outcome"] == {"exit_status": rc, "fault": "", "stopped_early": False, "record_asked": False, "record_replaced": False},
                f"{data['meta'].get('run')} {data['meta'].get('outcome')}",
            )
            numbers = [t.get("rn") for t in data["trace"]]
            check(
                "every row of the trace names the request number its frame carried (1 to 255, each the one after the last), and the run says which form its trace has",
                data["meta"].get("trace_format") == 2 and all(isinstance(n, int) and 1 <= n <= 255 for n in numbers) and all(b == (a % 255) + 1 for a, b in zip(numbers, numbers[1:], strict=False)),
                f"format {data['meta'].get('trace_format')}, {numbers[:6]}",
            )
            check("the report says whether the panel identity query was allowed, and what it does to the outputs", "Panel identity query" in html_text and "the controller turns its outputs off, as Stop does" in html_text)
            rc2, out2, run_dir2 = run_bringup_here(["--sim", "--by", "tester", "--display", "--kit", "plain", "--sim-options", '{"framedLink": false}'], tmp / "noframe")
            st2 = statuses(run_dir2) if run_dir2 else {}
            trace2 = json.loads((run_dir2 / "bringup.json").read_text(encoding="utf-8"))["trace"] if run_dir2 else []
            check(
                "a controller that answers a frame and does not list the frame (feature bit 20): Connect fails, nothing more is asked, and no other check runs",
                rc2 != 0 and st2.get("connect") == "fail" and "feature bit 20" in out2 and all(v == "not_run" for k, v in st2.items() if k != "connect") and [t["tx"] for t in trace2] == ["c2"],
                f"exit {rc2}, {st2.get('connect')}, {[t['tx'] for t in trace2][:5]}, {sorted(k for k, v in st2.items() if v != 'not_run')}",
            )
            sent = [t["tx"].split() for t in data["trace"]]
            bad = [" ".join(s) for s in sent if s[0] not in READ_ONLY and s != ["d0", "02"]]
            check("the run sent only read requests", not bad and len(sent) > 20, str(bad))
            check(
                "without --display the run says that it shows no frame, and each display check says how to allow it",
                "This run shows no frame" in out and all("--display" in r["summary"] for r in data["results"] if r["id"] in ("panel-map", "all-on-off", "colors-gray", "range", "play-pattern")) and "not allowed (--display)" in html_text,
                out[:300],
            )
            check(
                "without --kit the report says that the script drove no output, and each check of the kit says how to allow it",
                "not allowed (--kit): the script drove no output" in html_text and all("--kit plain" in r["summary"] for r in data["results"] if r["id"] in ("cabling", "analog-out", "dio-12-out", "dio-34-pwm")),
            )
            blocks = [t for t in data["trace"] if t["what"] == "pattern block"]
            check(
                "the blocks of the card read are in the trace, each with its header and the count of its bytes, not the bytes",
                len(blocks) > 80 and all(t.get("many") and not t.get("error") and len(t["rx"]) < 100 for t in blocks) and sum(f"and {BLOCK} more bytes" in t["rx"] for t in blocks) > 60,
                f"{len(blocks)} {blocks[0]['rx'] if blocks else ''}",
            )
            check("the report shows a run of block requests as one line and stays small", "more requests of this kind" in html_text and len(html_text) < 250_000, str(len(html_text)))
            check("the hardware record says how many rows the run judged against, and that the scan found them", "rows_fitted: 2" in (run_dir / "hardware.yaml").read_text(encoding="utf-8") and "rows_fitted_from: scan" in (run_dir / "hardware.yaml").read_text(encoding="utf-8"))
            yaml_text = (run_dir / "hardware.yaml").read_text(encoding="utf-8")
            check("the hardware record names the board and is marked simulated", 'board: "10-10 v2"' in yaml_text and "simulated: true" in yaml_text, yaml_text[:300])
            check("the hardware record lists 20 panels with a chip id", yaml_text.count("chip_id:") == 20 and "panels_missing: []" in yaml_text)
            check("a simulated run does not write a rig's own record", not (tmp / "a" / "simulated-rig" / "hardware.yaml").exists())
            keys = report.read_record_keys(yaml_text)
            check("the record carries its kind, its schema, its run and the controller id", {k: v for k, v in keys.items() if k != "run_utc"} == {"kind": report.RECORD_KIND, "schema": report.RECORD_SCHEMA, "controller_id": "02:02:02:02:02:02", "run": run_dir.name} and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", keys["run_utc"] or "") is not None and f'run: "{run_dir.name}"' in yaml_text and "complete: true" in yaml_text, str(keys))

        rc, out, run_dir = run_bringup(["--sim", "--sim-options", '{"uniform": true, "absent": [7]}'], tmp / "b")
        st = statuses(run_dir) if run_dir else {}
        check("a missing panel fails the run and is named", rc == 1 and st.get("panels-present") == "fail" and "position: 7" in out, out[-300:])
        check("a uniform arena passes 'same on every panel'", st.get("panels-same") == "pass")

        rc, out, run_dir = run_bringup_here(["--sim", "--sim-options", '{"features": 16383}'], tmp / "c")
        st = statuses(run_dir) if run_dir else {}
        check(
            "firmware without the range byte and the modes: the feature check fails, the new checks are not run",
            rc == 1 and st.get("features") == "fail" and all(st.get(k) == "not_run" for k in ("board", "mode-after-boot", "metronome-rest", "power-input")),
            str(st),
        )
        data = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8")) if run_dir else {"trace": []}
        new_cmds = [t["tx"] for t in data["trace"] if t["tx"].split()[0] in ("1e", "95", "9b")]
        check("no command is sent to firmware that does not have it", not new_cmds, str(new_cmds))

        rc, out, run_dir = run_bringup(["--sim", "--board", "10-14"], tmp / "d")
        check("a build for another board than the one named fails", rc == 1 and statuses(run_dir).get("board") == "fail", out[-300:])
        rc, out, run_dir = run_bringup_here(["--sim", "--board", "10-14", "--sim-options", json.dumps(BOARD_10_14)], tmp / "e")
        st = statuses(run_dir)
        check(
            "the 10-14 (its board id and feature list on the line) on a rig named 10-14: the board check passes, no check fails, and the power input check is not run",
            rc == 0 and st.get("board") == "pass" and "fail" not in st.values() and st.get("power-input") == "not_run",
            f"{rc} {({k: v for k, v in st.items() if v in ('fail', 'not_run')})} {out[-300:]}",
        )
        st.pop("firmware", None)
        differs = {k: v for k, v in st.items() if want.get(k) != v}
        check("that run differs from the run of the 10-10 v2 only in what the 10-14 lacks", differs == WANT_10_14, str(differs))
        rc, out, run_dir = run_bringup_here(["--sim", "--sim-options", '{"boardId": 1}'], tmp / "f")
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


@section(20)
def the_server() -> None:
    """sim_server.js itself: what it refuses, where it finds the simulator, its settings, its clock."""
    server = str(ROOT / "rig" / "bringup" / "sim_server.js")

    def start(options: str, env: dict | None = None, cwd: Path | None = None):
        """The server with no input: it starts the firmware, then ends. Returns (exit code, its error text)."""
        done = subprocess.run(["node", server, options], input=b"", capture_output=True, timeout=60, env={**os.environ, **(env or {})}, cwd=cwd)
        return done.returncode, done.stderr.decode("utf-8", "replace")

    tmp = Path(tempfile.mkdtemp(prefix="bringup-test-"))
    try:
        rc, out, run_dir = run_bringup(["--sim", "--sim-options", '{"features": 16383}'], tmp / "a")
        check(
            "the command line with an option that asks for other firmware: the run fails at the connection, with the server's reason",
            rc == 1 and statuses(run_dir).get("connect") == "fail" and "asks for other firmware" in out,
            out[-400:],
        )
        wrong = {}
        for bad_options in ({"crash": "hardfault"}, {"calRepeat": 1, "cal": "both"}, {"calRepeat": True}):
            try:
                SimLink(bad_options).close()
                wrong[str(bad_options)] = "taken"
            except ValueError:
                pass
        check("the test's own link refuses a crash it does not know, a calRepeat that is no True or False, and a calRepeat with no stored calibration", not wrong, str(wrong))
        line_values = {"features": 16383, "framedLink": False, "boardId": 3, "buildRows": 2, "crash": "fault", "calRepeat": True}
        refused = {k: start(json.dumps({k: line_values[k]})) for k in LINE_OPTIONS}
        check(
            "each option that is a change on the line is refused by the server, by name",
            set(line_values) == set(LINE_OPTIONS) and all(rc != 0 and f'"{k}" asks for other firmware' in err for k, (rc, err) in refused.items()),
            str({k: v for k, v in refused.items() if v[0] == 0 or f'"{k}" asks for other firmware' not in v[1]}),
        )
        rc, err = start('{"speed": 2}')
        check("an option the server does not have ends it, with the name", rc == 2 and '"speed" is no option' in err, err)

        sim_dir = Path(os.environ.get("G6_ARENA_SIM_DIR") or ROOT / "sim").resolve()
        rc, err = start("{}", env={"G6_ARENA_SIM_DIR": sim_dir.name}, cwd=sim_dir.parent)
        check("a simulator folder named relative to the working directory is found", rc == 0, err)
        own = "the repository's own copy: the server starts with no other folder named"
        no_other = {k: v for k, v in os.environ.items() if k != "G6_ARENA_SIM_DIR"}
        done = subprocess.run(["node", server, "{}"], input=b"", capture_output=True, timeout=60, env=no_other)
        check(own, done.returncode == 0, done.stderr.decode("utf-8", "replace"))
        (tmp / "none").mkdir()
        rc, err = start("{}", env={"G6_ARENA_SIM_DIR": str(tmp / "none")})
        check("a folder without the simulator ends the server, and it says where it looked", rc == 2 and "is not there" in err and str(tmp / "none") in err, err)

        rc, err = start('{"world": ["host-pause 10", "power no-chip"]}')
        check("a setting for before the start and one for the run are both taken", rc == 0, err)
        rc, err = start('{"world": ["wind 3"]}')
        check("a setting the simulator does not know ends the server, with the simulator's words", rc == 2 and "refuses the setting" in err and "wind 3" in err, err)
        one = BRINGUP / "patterns" / "10-10" / "card" / "bringup_01_bank0.pat"
        rc, err = start(json.dumps({"card": [str(one)]}))
        check("a second file of a name for the card is refused", rc == 2 and "two files for the card" in err and one.name in err, err)
        said = [start(o)[1] for o in ('{"uniform": "false"}', '{"aoMode": 2}', '{"upMs": 3600000}')]
        check("an option of the wrong kind is refused, not read as something else", all(w in t for w, t in zip(("uniform must be", "aoMode must be", "upMs must be"), said)), str(said))
        (tmp / "folder.pat").mkdir()
        rc, err = start(json.dumps({"card": [str(tmp / "folder.pat")]}))
        check("a card file that is no file is refused before it is read", rc == 2 and "is not a file" in err, err)
        done = subprocess.run(["node", server, "{}"], input=b"\xf5\x03", capture_output=True, timeout=60)
        check("input that ends inside a frame: the server says so and does not end as if all were done", done.returncode == 1 and b"inside a frame" in done.stderr, f"{done.returncode} {done.stderr!r}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    res, link, ctx = display_run(["sd-card"], sim_options={"uniform": True, "world": ["card none"]})
    check("the setting `card none` is given before the start: the firmware has no card, and the card check fails", res["sd-card"].status == "fail" and "no SD card" in res["sd-card"].summary, res["sd-card"].summary)

    # an analog input that a setting unplugs stays unplugged through the calibration of the start-up
    for cal in ("none", "both"):
        res, link, ctx = kit_run(["cabling"], sim={"uniform": True, "kit": "plain", "tee": True, "cal": cal, "world": ["unplug ai1"]})
        check(f"Analog In 1 unplugged by a setting, calibration {cal}: the cabling check does not pass", res["cabling"].status != "pass" and "Analog In 1" in res["cabling"].summary, res["cabling"].summary)

    # the clock: a process that the computer held up makes the time up, so the up-time stays with the clock
    sim = SimLink({"uniform": True})
    try:
        ctx = known(checks.Context(sim, dict(ANSWERS)))
        up_time = lambda: (time.monotonic(), ctx.read(records.decode_health, m.get_health(), "controller health")["uptime_ms"])  # noqa: E731
        held = "the simulator's process was held for 2.6 s: its up-time grew with the clock, and the run sees no restart"
        if hasattr(signal, "SIGSTOP"):
            first = up_time()
            os.kill(sim._proc.pid, signal.SIGSTOP)
            time.sleep(2.6)
            os.kill(sim._proc.pid, signal.SIGCONT)
            second = up_time()
            check(held, second[1] - first[1] >= 2500 and not checks._went_back(first, second), f"{first} {second}")
        else:
            skip(held, NO_SIGSTOP)
        # a restart is not simulated: the server ends with its reason, and the next request says it
        said = ""
        try:
            sim.request(bytes([0x01]), timeout=1.0)
            up_time()
        except (LinkError, OSError) as exc:
            said = str(exc)
        check("the restart command ends the simulated controller, and the link says that a restart is not simulated", "A restart is not simulated" in said, said)
    finally:
        sim.close()


@section(30)
def verdicts() -> None:
    # ── 4. the verdict of each check when the controller reports a fault ──
    print("== verdicts")

    def verdict(cid: str, **kw) -> str:
        res, _link, _ctx = run_patched(cat, **kw)
        return res[cid].status

    res, link, _ = run_patched(cat)
    check("a uniform simulated arena: nothing fails", all(r.status != "fail" for r in res.values()), str({k: r.summary for k, r in res.items() if r.status == "fail"}))

    res, link, _ = run_patched(cat, patches={0x1E: or_byte(7, 0x01)})
    check(
        "a running display: the identity sweep is not sent and the check is NOT RUN",
        res["panel-identity"].status == "not_run" and res["panels-same"].status == "not_run" and bytes([0xD0, 2]) not in link.sent,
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
        res["board"].status == "check" and res["panel-identity"].status == "not_run" and bytes([0xD0, 2]) not in link.sent,
        res["panel-identity"].summary,
    )
    res, link, _ = run_patched(cat, dead={0x1E})
    check(
        "a mode record that does not come: the board check fails, and no panel query is sent",
        res["board"].status == "fail" and res["panel-identity"].status == "not_run" and bytes([0xD0, 2]) not in link.sent,
        res["panel-identity"].summary,
    )
    res, link, _ = run_patched(cat, sim_options={"uniform": True, "features": 16383})
    check(
        "firmware that cannot report its board: no panel query is sent",
        res["board"].status == "not_run" and res["panel-identity"].status == "not_run" and bytes([0xD0, 2]) not in link.sent,
        res["panel-identity"].summary,
    )
    check("a firmware built from changed code is CHECK", verdict("firmware", patches={0xCB: or_byte(3, 0x01)}) == "check")
    # The metronome verdict is about the time between its two readings. What the counters
    # held before is CHECK (the panel scan and the identity query can add to them).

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
        second = sum(1 for f in link.sent if f[0] == 0x95) >= 2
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

    def flag_without_state(p: bytearray) -> None:
        p[2] = 0  # state "USB-C default power", contract flag still set

    def state_without_flag(p: bytearray) -> None:
        p[1] &= ~0x10  # contract flag clear, state still "contract"

    def contract_with_pd_off(p: bytearray) -> None:
        p[1] &= ~0x20  # a contract, and the flag "Power Delivery on" clear

    check(
        "the three states the checks name are the library's",
        (records.PD_STATE_OFF, records.PD_STATE_CONTRACT, records.PD_STATE_BUS_ERROR) == (int(checks.m.PdState.DEFAULT_POWER), int(checks.m.PdState.CONTRACT), int(checks.m.PdState.BUS_ERROR)),
    )
    for name, fn in (
        ("the contract flag without the contract state", flag_without_state),
        ("the contract state without the contract flag", state_without_flag),
        ("a contract while Power Delivery is off", contract_with_pd_off),
    ):
        res, _, _ = run_patched(cat, patches={0x9B: fn})
        check(f"a power input record with {name} fails: it contradicts itself", res["power-input"].status == "fail" and "contradicts itself" in res["power-input"].summary, res["power-input"].summary)

    # Two power input records read on the bench 10-10 v2 (the payloads, whole).
    # 2026-12-31 after a power cycle, build eea938a9: the supply advertises 3 A, Power
    # Delivery is off, no message came, no offer, no contract.
    BENCH_NO_CONTRACT = bytes.fromhex("01 0f 00 02 03 91 2b 22 7f 03 00 00 00 00 00 00 00 00 00 00 00 00 00 00")
    # 2026-12-30, build 4e666984: a contract of 5 V at 3 A, 5 offers, 6 messages.
    BENCH_CONTRACT = bytes.fromhex("01 7f 04 02 03 91 cf 21 76 03 88 13 b8 0b 01 05 06 00 00 00 00 00 00 06 2c 91 01 0a 2c d1 02 00 2c c1 03 00 2c b1 04 00 45 41 06 00")

    def power_record(payload: bytes, change: dict | None = None) -> dict | None:
        body = bytearray(payload)
        for at, value in (change or {}).items():
            body[at] = value
        return records.decode_power_input(bytes([0x9B, 0]) + bytes(body))

    def fields(rec: dict | None) -> tuple:
        return tuple((rec or {}).get(k) for k in ("cc_line", "type_c_current", "offers_received", "messages_received", "i2c_errors", "pd_on", "contract", "supply_ma"))

    none, made = power_record(BENCH_NO_CONTRACT), power_record(BENCH_CONTRACT)
    check("the fields the page does not decode, from a bench record with no contract", fields(none) == (2, 3, False, 0, 0, False, False, 895), str(none))
    check(
        "the same fields from a bench record with a contract: offers received, 6 messages, 5 offers",
        fields(made) == (2, 3, True, 6, 0, True, True, 886) and (made["contract_mv"], made["contract_ma"], len(made["sources"])) == (5000, 3000, 5),
        str(made),
    )
    wide = power_record(BENCH_NO_CONTRACT, {16: 0x23, 17: 0x01, 20: 0x34, 21: 0x02})
    check("the count of messages and the count of bus errors are read from both of their bytes", wide is not None and (wide["messages_received"], wide["i2c_errors"]) == (0x0123, 0x0234), str(wide))

    def as_on_the_bench(p: bytearray) -> None:
        p[:] = BENCH_NO_CONTRACT

    res, _, ctx_ = run_patched(cat, patches={0x9B: as_on_the_bench})
    r = res["power-input"]
    check(
        "a supply that advertises 3 A and has no contract is CHECK: the summary says what the record shows, and does not tell the supply to offer 3 A",
        r.status == "check"
        and r.summary.startswith("No USB-C contract. The supply advertises 3 A at 5 V. Power Delivery is off, and the controller has received no Power Delivery message since it started.")
        and "normal for a supply that does not speak Power Delivery" in r.summary
        and "report it with the bringup.json if it stays" in r.summary
        and "3 A or more" not in r.summary,
        r.summary,
    )
    check(
        "the details name what the supply advertises, the messages and the bus errors",
        all(row in r.details for row in (("Supply advertises without a contract", "3 A (as last read)"), ("Power Delivery messages since start-up", "0"), ("Errors on the bus to the USB-C chip", "0"))),
        str(r.details),
    )
    blank_meta = {"rig": "r", "by": "b", "when": "w", "link": "l", "simulated": True, "board": None, "rows": None, "have": [], "script": "s"}
    page = report.build_html(blank_meta, cat, res, ctx_.trace, ctx_.state)
    card = report._controller_card(blank_meta, ctx_.state)
    check(
        "the report's controller card names what the supply advertises and the messages, and the card is in the report",
        "<dt>Supply advertises without a contract</dt><dd>3 A</dd>" in card and "<dt>Power Delivery messages since start-up</dt><dd>0</dd>" in card and card in page,
        card[-500:],
    )

    # The words for the other records with no contract, from the same bench record.
    said = {
        "1.5 A": checks._no_contract_text(dict(none, type_c_current=2)),
        "default": checks._no_contract_text(dict(none, type_c_current=1)),
        "nothing": checks._no_contract_text(dict(none, type_c_current=0, cc_line=0)),  # as the bench read on 2026-12-31: no level, no line
        "nothing, line named": checks._no_contract_text(dict(none, type_c_current=0)),
        "nothing, errors": checks._no_contract_text(dict(none, type_c_current=0, cc_line=0, i2c_errors=5)),
        "nothing, on": checks._no_contract_text(dict(power_record(BENCH_NO_CONTRACT, {1: 0x2F, 2: 5}), type_c_current=0, cc_line=0)),
        "unknown": checks._no_contract_text(dict(none, type_c_current=9)),
        "on": checks._no_contract_text(power_record(BENCH_NO_CONTRACT, {1: 0x2F, 2: 5})),
        "after": checks._no_contract_text(power_record(BENCH_NO_CONTRACT, {16: 4})),
        "one": checks._no_contract_text(power_record(BENCH_NO_CONTRACT, {16: 1})),
        "full": checks._no_contract_text(power_record(BENCH_NO_CONTRACT, {16: 0xFF, 17: 0xFF})),
        "errors": checks._no_contract_text(power_record(BENCH_NO_CONTRACT, {20: 50})),
    }
    check("no contract at 1.5 A names 1.5 A", "The supply advertises 1.5 A at 5 V." in said["1.5 A"], said["1.5 A"])
    check("no contract at the default current says so", "The supply advertises the default USB current at 5 V." in said["default"], said["default"])
    check("no contract and no advertised current says so", "The controller reads no advertised current from the supply." in said["nothing"], said["nothing"])
    check(
        "no contract, Power Delivery off, no CC line named and no advertised current, no bus error: the summary says that no supply is seen on a CC line, and names turning the USB-C plug over after the run as the next test; it calls no contact faulty, and the supply is not called one without Power Delivery",
        "sees no supply on a CC line" in said["nothing"]
        and "After this run has finished" in said["nothing"]
        and "turn the USB-C plug over" in said["nothing"]
        and "points to a CC contact" in said["nothing"]
        and "is at fault" not in said["nothing"]
        and "does not speak" not in said["nothing"],
        said["nothing"],
    )
    for key, why in (("nothing, line named", "the record names a CC line"), ("nothing, errors", "the bus to the USB-C chip had errors, so the reading may be old"), ("nothing, on", "Power Delivery is on, so only the chosen line is read")):
        check(
            f"no advertised current, and {why}: nothing is said about the plug or the CC lines, and the supply is not called one without Power Delivery",
            "plug" not in said[key] and "CC line" not in said[key] and "does not speak" not in said[key] and "The controller reads no advertised current from the supply." in said[key],
            said[key],
        )
    check("after bus errors that reading is still given as one that may be old", "may be old" in said["nothing, errors"], said["nothing, errors"])
    check("with a supply seen on a CC line (3 A, 1.5 A, the default current) nobody is told to turn the plug over", not any("plug" in said[k] for k in ("1.5 A", "default", "after", "one", "errors", "on")), said["default"])
    check("a level the script does not know is named by its number, not guessed", "does not say what the supply advertises (level 9)" in said["unknown"] and "plug" not in said["unknown"], said["unknown"])
    check(
        "no contract while Power Delivery is on names the state, and does not call the supply one without Power Delivery",
        "Power Delivery is on and there is no contract (state: no answer from the source; the controller has received no Power Delivery message since it started)" in said["on"] and "does not speak" not in said["on"],
        said["on"],
    )
    check("one message is one message", "has received 1 Power Delivery message since it started" in said["one"], said["one"])
    check("a count of messages at its limit is 'at least'", "has received at least 65535 Power Delivery messages since it started" in said["full"], said["full"])
    check(
        "Power Delivery off with errors on the bus to the USB-C chip: what the supply advertises is given as a reading that may be old",
        "The supply advertises 3 A at 5 V. That reading may be old: the bus to the USB-C chip had 50 errors since the controller started." in said["errors"] and "may be old" not in said["after"],
        said["errors"],
    )
    check(
        "Power Delivery off after messages: the count is given as 'since it started', with no word on who failed or why",
        "Power Delivery is off. The controller has received 4 Power Delivery messages since it started." in said["after"] and "does not speak" not in said["after"] and "agree" not in said["after"],
        said["after"],
    )

    # A bus error is the controller's fault, not the supply's. The firmware clears "Power
    # Delivery on" in that state and keeps the last Type-C level and the count of messages.
    def bus_error(messages: int):
        def fn(p: bytearray) -> None:
            as_on_the_bench(p)
            p[2], p[16], p[20] = 7, messages, 5

        return fn

    for messages in (0, 4):
        res, _, ctx_ = run_patched(cat, patches={0x9B: bus_error(messages)})
        r = res["power-input"]
        check(
            f"a bus error to the USB-C chip ({messages} messages before it) fails, names the 5 errors, and says nothing about the supply's Power Delivery",
            r.status == "fail" and "cannot talk to the USB-C chip" in r.summary and "5 errors" in r.summary and "No USB-C contract" not in r.summary and "does not speak" not in r.summary,
            r.summary,
        )
    card = report._controller_card(blank_meta, ctx_.state)
    check("the report's card marks what the supply advertises as possibly old after a bus error", "<dd>3 A (may be old: 5 errors on the bus to the USB-C chip)</dd>" in card, card[-500:])

    def bus_error_and_power_low(p: bytearray) -> None:
        bus_error(0)(p)
        p[1] &= ~0x02

    r = run_patched(cat, patches={0x9B: bus_error_and_power_low})[0]["power-input"]
    check("power that is not good is named before a bus error (the nearer danger first)", r.status == "fail" and "Power is not good" in r.summary, r.summary)
    check("the words for the Type-C level cover the library's four levels and an unknown one", [records.type_c_current_text(n) for n in (0, 1, 2, 3, 4)] == ["nothing", "the default USB current", "1.5 A", "3 A", "unknown (level 4)"])

    def stale_current(p: bytearray) -> None:
        p[1] &= ~0x04

    res, _, _ = run_patched(cat, patches={0x9B: stale_current})
    check("a supply current with no fresh reading is CHECK and is not quoted", res["power-input"].status == "check" and "mA" not in res["power-input"].summary, res["power-input"].summary)

    # The draw of the arena against what the supply allows. Nothing is limited by it: the
    # display checks show what they show, and Supply power says afterwards whether each
    # supply current the run measured was inside what the supply allowed around it (the
    # contract, or without one what the supply advertises).
    def draw(rec: dict, *events, before: dict | None = None) -> tuple:
        """Supply power's words for a run that read the power record `before` (default: the
        same as at the end), then had `events` in this order, and reads `rec` at Supply
        power. An event is a reading of a display check, (mA or None, label), or a power
        record the run read in between (a dict). The records in between carry no current of
        their own here."""
        ctx_ = types.SimpleNamespace(state={})
        checks._note_power(ctx_, dict(before or rec, current_fresh=False), "before the display")
        for e in events:
            if isinstance(e, dict):
                checks._note_power(ctx_, dict(e, current_fresh=False), "after the display")
            else:
                checks._note_draw(ctx_, e[0], e[1])
        return checks._draw_verdict(ctx_, rec)

    HIGHEST, ALLOWS, JUDGED = "Highest supply current measured in this run", "What the supply allows", "The draw against what the supply allows"
    AT_END = "the power input's own value, at Supply power"
    ADVICE = "check the current with a USB-C meter. If it holds, the arena needs a supply and cable that allow more current (USB-C gives 5 A at most), or a dimmer display."
    check(
        "what the supply allows: the contract's current, else the advertised 3 A, 1.5 A, or for the default USB current the 900 mA it gives at most",
        [(checks._supply_allows(r)["ma"], checks._supply_allows(r)["kind"]) for r in (made, none, dict(none, type_c_current=2), dict(none, type_c_current=1))]
        == [(3000, "contract"), (3000, "advertised"), (1500, "advertised"), (900, "default")],
    )
    check(
        "what the supply allows is not known with no advertised current, with a level the script does not know, after errors on the bus to the USB-C chip with no contract, and with a contract of 0 A or of more than 5 A",
        [checks._supply_allows(r) for r in (dict(none, type_c_current=0), dict(none, type_c_current=9), dict(none, i2c_errors=3), dict(made, contract_ma=0), dict(made, contract_ma=65535))] == [None] * 5,
    )
    check("a contract is taken as read also after errors on the bus to the USB-C chip: only the advertised current may be old", checks._supply_allows(dict(made, i2c_errors=5))["ma"] == 3000)
    text, judged, rows = draw(made, (1313.4, "all-on"))
    check(
        "a contract of 3 A and 1313 mA at all-on: the draw is inside the contract, and the details name both and the verdict",
        judged == "inside"
        and text == " The highest supply current this run measured is 1313 mA (all-on): inside the contract's 3.00 A at 5.0 V."
        and rows == [(HIGHEST, "1313 mA (all-on; not calibrated)"), (ALLOWS, "3000 mA: the contract's 3.00 A at 5.0 V"), (JUDGED, "inside")],
        f"{text} {rows}",
    )
    text, judged, rows = draw(made, (3200.0, "range 2"))
    check(
        "a contract of 3 A and 3200 mA measured: MORE than the contract; a meter is named first, and no part is called faulty",
        judged == "above" and "3200 mA (range 2): MORE than the contract's 3.00 A at 5.0 V." in text and ADVICE in text and rows[0] == (HIGHEST, "3200 mA (range 2; not calibrated)") and rows[-1] == (JUDGED, "above"),
        f"{text} {rows}",
    )
    text, judged, _ = draw(dict(made, contract_ma=5000), (5200.0, "range 2"))
    check("above a contract of 5 A nobody is told to find a supply that offers more: USB-C gives 5 A at most", judged == "above" and "offers more" not in text and "USB-C gives 5 A at most" in text, text)
    text, judged, _ = draw(made, (3000.4, "range 2"))
    check("a reading is compared as it is shown: 3000.4 mA is 3000 mA, inside a contract of 3 A", judged == "inside" and "3000 mA (range 2): inside" in text, text)
    text, judged, rows = draw(made)
    check(
        "a contract and no reading of a display check: the power input's own value is the one compared, and the summary and the details say that no display check measured the supply current",
        judged == "inside"
        and text == f" The highest supply current this run measured is 886 mA ({AT_END}; no display check measured the supply current): inside the contract's 3.00 A at 5.0 V."
        and rows[0] == (HIGHEST, f"886 mA ({AT_END}; no display check measured the supply current; not calibrated)"),
        f"{text} {rows}",
    )
    text, judged, rows = draw(dict(made, supply_ma=3300), (1300.0, "range 2"))
    check(
        "a value of the power input above every reading of the display checks: the summary and the details name the same highest reading, and it is MORE than the contract",
        judged == "above" and f"3300 mA ({AT_END}): MORE than the contract's 3.00 A at 5.0 V." in text and rows[0] == (HIGHEST, f"3300 mA ({AT_END}; not calibrated)"),
        f"{text} {rows}",
    )
    text, judged, _ = draw(none, (1313.0, "all-on"))
    check("no contract and 3 A advertised: 1313 mA is inside the 3 A the supply advertises", judged == "inside" and text.endswith("(all-on): inside the 3 A the supply advertises."), text)
    text, judged, _ = draw(dict(none, type_c_current=2), (1600.0, "range 2"))
    check("no contract and 1.5 A advertised: 1600 mA is MORE than that", judged == "above" and "MORE than the 1.5 A the supply advertises." in text and ADVICE in text, text)

    # "The default USB current" is not one number: 500 mA from a USB 2 port, 900 mA from a
    # USB 3 port at most, and the controller cannot tell what the port gives.
    default_only = dict(none, type_c_current=1)
    text, judged, rows = draw(default_only, (1313.0, "all-on"))
    check(
        "only the default USB current and 1313 mA: MORE than the 900 mA it gives at most; the arena needs a supply and cable that allow more, and no part is called faulty",
        judged == "above"
        and "1313 mA (all-on): MORE than the 900 mA that the default USB current gives at most." in text
        and ADVICE in text
        and "not made for" not in text
        and rows[1] == (ALLOWS, "900 mA: the 900 mA that the default USB current gives at most"),
        f"{text} {rows}",
    )
    for ma in (895, 420):  # 895 mA: the bench record, with no display running
        text, judged, _ = draw(dict(default_only, supply_ma=ma))
        check(
            f"only the default USB current and {ma} mA: not judged, because the controller cannot tell what the port gives; the supply is not called wrong and not called good",
            judged == "not judged" and f"is {ma} mA" in text and "500 mA from a USB 2 port, 900 mA from a USB 3 port at most" in text and "cannot tell what this port gives" in text and "MORE" not in text and "inside" not in text,
            text,
        )

    for name, rec in (("no advertised current", dict(none, type_c_current=0, cc_line=0)), ("errors on the bus to the USB-C chip and no contract", dict(none, i2c_errors=4)), ("a contract of 65.5 A", dict(made, contract_ma=65535))):
        text, judged, rows = draw(rec, (1313.0, "all-on"))
        check(
            f"{name}: the draw is named and not compared",
            judged == "not compared" and text == " The highest supply current this run measured is 1313 mA (all-on). It is not compared with what the supply allows: the record does not show that." and rows[1] == (ALLOWS, "not known"),
            text,
        )
    text, judged, rows = draw(dict(made, current_fresh=False))
    check("no fresh supply current and no reading of a display check: nothing is compared, and no value is quoted", judged == "not compared" and "mA" not in text and "no supply current was measured" in text and rows[0][1] == "none measured", text)
    text, judged, _ = draw(dict(made, current_fresh=False), (1313.0, "all-on"))
    check("no fresh supply current now, and a reading of a display check: that reading is compared", judged == "inside" and "1313 mA (all-on): inside the contract's 3.00 A at 5.0 V." in text, text)

    # A reading of a display check that could not be taken: the highest reading may then
    # not be the highest draw (the dark readings came, the one under load did not).
    text, judged, rows = draw(made, (183.0, "dark"), (None, "all-on"), (181.0, "after all-off"))
    check(
        "the reading at all-on could not be taken: Supply power does not call 183 mA 'inside'; the draw is not judged, and the lost reading is named in the summary and in the details",
        judged == "not judged"
        and "1 reading of the display checks could not be taken (all-on), so the highest reading may not be the highest draw" in text
        and "inside" not in text
        and ("Readings of the display checks that could not be taken", "1: all-on") in rows,
        f"{text} {rows}",
    )
    text, judged, rows = draw(made, (183.0, "dark"), *[(None, f"range {n}") for n in (6, 5, 4, 3, 2)])
    check(
        "five lost readings: four are named, and the rest is 'and more'",
        judged == "not judged" and "5 readings of the display checks could not be taken (range 6, range 5, range 4, range 3 and more)" in text and rows[2][1] == "5: range 6, range 5, range 4, range 3 and more",
        f"{text} {rows}",
    )
    text, judged, _ = draw(made, (3200.0, "range 3"), (None, "range 2"))
    check("a lost reading does not hide a reading that was above the contract", judged == "above" and "3200 mA (range 3): MORE than" in text, text)

    # A contract can change during a run. Each reading is compared with what the supply
    # allowed around it: the power record before it and the next one after it.
    one_amp, five_amp = dict(made, contract_ma=1000), dict(made, contract_ma=5000)
    text, judged, rows = draw(five_amp, (1290.0, "range 2"), one_amp, before=one_amp)
    check(
        "1290 mA between two records of a 1 A contract, and a contract of 5 A at the end: MORE than the 1 A of that time, not 'inside the 5 A'",
        judged == "above"
        and "1290 mA (range 2): MORE than the contract's 1.00 A at 5.0 V." in text
        and "inside" not in text
        and rows[1] == (ALLOWS, "changed during this run: the contract's 1.00 A at 5.0 V, then the contract's 5.00 A at 5.0 V"),
        f"{text} {rows}",
    )
    text, judged, _ = draw(one_amp, (1290.0, "range 2"), five_amp, before=five_amp)
    check(
        "1290 mA between two records of a 5 A contract, and a contract of 1 A at the end: the reading is not called above the 1 A, and the draw is not judged because the contract changed",
        judged == "not judged"
        and "MORE" not in text
        and "What the supply allows changed during this run (the contract's 5.00 A at 5.0 V, then the contract's 1.00 A at 5.0 V), so the draw is not judged" in text
        and "a change between two records is not seen" in text,
        text,
    )
    for first, later in ((one_amp, five_amp), (five_amp, one_amp)):
        text, judged, _ = draw(later, (1290.0, "range 2"), later, before=first)
        check(
            f"1290 mA between a record of {first['contract_ma'] / 1000:g} A and the next one of {later['contract_ma'] / 1000:g} A: nobody knows which contract held, so the reading is laid on neither, and the draw is not judged",
            judged == "not judged" and "MORE" not in text and "inside" not in text and "changed during this run" in text,
            text,
        )
    text, judged, _ = draw(dict(one_amp, supply_ma=1290), before=five_amp)
    check("the power input's own value lags: a value read with the first record of a smaller contract is not laid on that contract", judged == "not judged" and "MORE" not in text, text)
    text, judged, rows = draw(five_amp, (1290.0, "range 2"), five_amp, one_amp, (1100.0, "range 3"), one_amp, before=five_amp)
    check(
        "a reading that is not the highest of the run, and above what the supply allowed around it: it is named next to the highest one, with no word on which came first, and it has its own row in the details",
        judged == "above"
        and "is 1290 mA (range 2). Another reading (range 3) was 1100 mA: MORE than the contract's 1.00 A at 5.0 V, which is what the supply allowed then." in text
        and "before it" not in text
        and ("A reading above what the supply allowed", "1100 mA (range 3): more than the contract's 1.00 A at 5.0 V") in rows,
        f"{text} {rows}",
    )
    text, judged, _ = draw(dict(made, contract_mv=5250), (1313.0, "all-on"), before=made)
    check("a contract that changes its voltage and keeps its current is a change too", judged == "not judged" and "the contract's 3.00 A at 5.0 V, then the contract's 3.00 A at 5.2 V" in text, text)
    text, judged, _ = draw(made, (1313.0, "all-on"), none, before=none)
    check("no contract at the start and a contract at the end, every reading inside both: still not judged, and the change is named", judged == "not judged" and "the 3 A the supply advertises, then the contract's 3.00 A at 5.0 V" in text, text)
    flip = [one_amp, five_amp] * 4
    text, judged, rows = draw(five_amp, *flip, before=five_amp)
    check("a supply that changes its contract many times: the list in the summary is cut", judged == "not judged" and "6 more changes" in text and text.count("the contract's") == 3, text)

    # A reading above what the supply allowed is said with a FAIL of Supply power too: it
    # may be why the supply dropped out.
    def dropped_under_a_small_contract(p: bytearray) -> None:
        p[12], p[13] = 100, 0  # a contract of 0.1 A: the simulated arena draws more with no display
        p[22] = 1  # one power-good drop

    r = run_patched(cat, patches={0x9B: dropped_under_a_small_contract})[0]["power-input"]
    check(
        "a power-good drop under a contract that the draw was above: Supply power fails for the drop, and the summary also names the reading above the contract",
        r.status == "fail" and "Power good went low 1 times" in r.summary and "MORE than the contract's 0.10 A at 5.0 V." in r.summary and (JUDGED, "above") in r.details,
        r.summary,
    )

    # The same through a run: the range check reads the supply current at each step.
    res, _, ctx_ = display_run(["range", "power-input"])
    r, j = res["power-input"], checks._judge_draw(ctx_.state["draw_log"])
    check(
        "after the range check, Supply power passes and names the highest supply current of the run as inside the contract; the readings of the range check are in it, and none was lost",
        res["range"].status == "pass"
        and r.status == "pass"
        and j["display_readings"] >= 7  # dark, ranges 6 to 2, after Stop
        and not j["missed"]
        and j["over"] is None
        and f"The highest supply current this run measured is {j['peak']['reading']} mA ({j['peak']['what']}): inside the contract's 5.00 A at 5.0 V." in r.summary,
        f"{res['range'].summary} / {r.summary}",
    )
    check("the highest reading is the one the range check took at range 2, its brightest step", j["peak"]["what"] == "range 2" and j["peak"]["display_check"], str(j["peak"]))
    check(
        "the details of Supply power carry the highest reading, what the supply allows, and the verdict",
        (ALLOWS, "5000 mA: the contract's 5.00 A at 5.0 V") in r.details and (JUDGED, "inside") in r.details and (HIGHEST, f"{j['peak']['reading']} mA (range 2; not calibrated)") in r.details,
        str(r.details),
    )

    # The 1 ms samples do not come while the arena is lit (as a controller that is too busy
    # under load): the readings at each range are lost, the dark ones come.
    def no_fresh_samples_when_lit(p: bytearray, link) -> None:
        if any(f[0] == 0xFF and len(f) == 2 for f in link.sent) and 0x30 not in ops(link):
            for i in range(p[10]):
                p[11 + 7 * i + 6] |= 0x04  # every sample repeats the one before: no fresh value

    res, _, ctx_ = display_run(["range", "power-input"], patches={0x97: no_fresh_samples_when_lit})
    r, j = res["power-input"], checks._judge_draw(ctx_.state["draw_log"])
    check(
        "the supply current cannot be read while the arena is lit: the range check ends at its first step, and Supply power does not call the dark readings 'inside': the draw is not judged, and the lost reading is named",
        res["range"].status != "pass"
        and r.status == "check"
        and j["missed"] == ["range 6"]
        and "1 reading of the display checks could not be taken (range 6), so the highest reading may not be the highest draw" in r.summary
        and "inside" not in r.summary
        and ("Readings of the display checks that could not be taken", "1: range 6") in r.details
        and (JUDGED, "not judged") in r.details,
        f"{res['range'].summary} / {r.summary}",
    )


    def default_current_only(p: bytearray) -> None:
        as_on_the_bench(p)
        p[4] = 1  # the supply advertises the default USB current

    res, _, ctx_ = display_run(["range", "power-input"], patches={0x9B: default_current_only})
    r = res["power-input"]
    check(
        "a supply with no contract that advertises only the default USB current: the range check still shows range 2 (nothing is limited), and Supply power is CHECK and says the draw was MORE than the default USB current",
        res["range"].status == "pass"
        and r.status == "check"
        and r.summary.startswith("No USB-C contract. The supply advertises the default USB current at 5 V.")
        and "MORE than the 900 mA that the default USB current gives at most." in r.summary
        and "the arena needs a supply and cable that allow more current" in r.summary,
        f"{res['range'].summary} / {r.summary}",
    )

    def small_contract(p: bytearray) -> None:
        p[12], p[13] = 1000 & 0xFF, 1000 >> 8  # a contract of 1 A

    res, _, _ = display_run(["range", "power-input"], patches={0x9B: small_contract})
    r = res["power-input"]
    check("a contract of 1 A and more than 1 A at range 2: Supply power is CHECK, not PASS and not FAIL", r.status == "check" and "MORE than the contract's 1.00 A at 5.0 V." in r.summary and r.summary.startswith("Contract 5.0 V at 1.00 A"), r.summary)

    # The contract changes between the display and Supply power, and no counter of the power
    # input moves: 1 A while the range check shows light, 5 A afterwards; and the other way.
    def contract_by_time(first_ma: int, later_ma: int):
        def fn(p: bytearray, link) -> None:
            ma = later_ma if ops(link).count(0x9B) > reads_in_range[0] else first_ma  # the read in hand is counted
            p[12], p[13] = ma & 0xFF, ma >> 8

        return fn

    reads_in_range = [10**9]
    res, link_, _ = display_run(["range", "power-input"], patches={0x9B: contract_by_time(1000, 1000)})
    reads_in_range[0] = ops(link_).count(0x9B) - 1  # every read of the power input but the one at Supply power
    for first_ma, later_ma, want, word in ((1000, 5000, "MORE than the contract's 1.00 A at 5.0 V", "the false PASS of a comparison with the last contract alone"), (5000, 1000, "so the draw is not judged", "no overload is laid on a contract that was not there")):
        res, _, _ = display_run(["range", "power-input"], patches={0x9B: contract_by_time(first_ma, later_ma)})
        r = res["power-input"]
        check(
            f"a contract of {first_ma / 1000:g} A during the range check and of {later_ma / 1000:g} A at Supply power: CHECK ({word})",
            r.status == "check" and want in r.summary and r.summary.startswith(f"Contract 5.0 V at {later_ma / 1000:.2f} A") and ("MORE than" in r.summary) == (first_ma == 1000),
            r.summary,
        )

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

    res, _, _ = run_patched(cat, patches={0xD4: during_run(bad_replies)})
    check("bad panel replies fail and name the panel", res["panel-replies"].status == "fail" and "panel: 5" in res["panel-replies"].summary, res["panel-replies"].summary)

    def good_replies(p: bytearray) -> None:
        p[4] = 100
        p[8] = 100

    check("checked replies with none bad pass", verdict("panel-replies", patches={0xD4: good_replies}) == "pass")
    # The load is a setting of the simulator: the firmware reports it in its health record.
    check("a load of 95 % fails", verdict("controller-load", sim_options={"uniform": True, "world": ["load 95 1"]}) == "fail")
    check("a load of exactly 90 % fails (the limit is below 90 %)", verdict("controller-load", sim_options={"uniform": True, "world": ["load 90 1"]}) == "fail")
    check("a load of 89 % passes", verdict("controller-load", sim_options={"uniform": True, "world": ["load 89 1"]}) == "pass")
    res, link, ctx = run_patched(cat, dead={0xD8})
    check("a command with no answer fails that check, and the run goes on", res["panel-temperature"].status == "fail" and res["power-input"].status == "pass", res["panel-temperature"].summary)
    lost = [t for t in ctx.trace if t["tx"] == "d8"]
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
            c.ask(m.get_controller_info(), "controller info")
        after_lines = (Path(tdir) / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        check(
            "a request is in trace.jsonl before its reply comes, and the reply follows with the same number",
            '"tx": "c2"' in seen.get("during", "") and len(after_lines) == 2 and json.loads(after_lines[1])["n"] == json.loads(after_lines[0])["n"] and json.loads(after_lines[1])["rx"],
            str(after_lines),
        )
    res, link, _ = run_patched(cat, late={0xD8})
    after = {k: res[k].status for k in ("metronome-rest", "power-input", "health")}
    check(
        "a reply that comes too late fails its own check only: the link finds the frame boundary again",
        res["panel-temperature"].status == "fail" and set(after.values()) == {"pass"} and link.resyncs == 1,
        str(after),
    )


@section(86)
def review_cases() -> None:
    # ── 4b. the cases of the review of 2026-12-21 ──
    print("== review cases")

    def no_health(p: bytearray) -> None:
        p[1] &= ~records.CAP_HEALTH

    res, link, _ = run_patched(cat, patches={0xC2: no_health})
    sent_ops = {f[0] for f in link.sent}
    check(
        "firmware without the health record: 0xCB and 0xCA are never sent, and the firmware check fails",
        0xCB not in sent_ops and 0xCA not in sent_ops and res["connect"].status == "pass" and res["firmware"].status == "fail" and res["controller-load"].status == "not_run",
        str({k: r.status for k, r in res.items()}),
    )
    res, link, ctx = run_patched(cat, answers={"board": "10-10-v2", "rows": None, "panel_query": False})
    check(
        "the panel query is not sent unless the tester allows it",
        res["panel-identity"].status == "not_run" and bytes([0xD0, 2]) not in link.sent and "PE04" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def vanish_after_sweep(p: bytearray, link) -> None:
        if bytes([0xD0, 2]) in link.sent:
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
        if len(p) == 62 and link.sent[-1][1] == 7:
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
        res["board"].status == "fail" and res["panel-identity"].status == "not_run" and bytes([0xD0, 2]) not in link.sent,
        res["panel-identity"].summary,
    )

    def no_inventory_bit(p: bytearray) -> None:
        p[9] &= ~0x01

    res, link, _ = run_patched(cat, patches={0xC2: no_inventory_bit})
    check(
        "firmware with the identity bit but without the inventory bit: 0xD1 and the sweep are never sent",
        res["panel-identity"].status == "not_run" and not {0xD0, 0xD1} & {f[0] for f in link.sent},
        str({k: r.status for k, r in res.items()}),
    )
    # ── the firmware of 2026-12-30: a command the build lacks lights the error sign and ends a display ──
    read_ops = {int(x, 16) for x in READ_ONLY} | {0xD0}
    res_all, link, ctx_all = run_patched(cat)
    sent_ops = {f[0] for f in link.sent}
    check("a whole run sends only the read commands of the built checks", sent_ops <= read_ops, str(sorted(hex(o) for o in sent_ops - read_ops)))
    sweeps = [bytes(f) for f in link.sent if f[0] == 0xD0]
    check("the one panel command of a run is one identity sweep (0xD0, action 2)", sweeps == [bytes([0xD0, 2])], str(sweeps))
    all_bits = ctx_all.state["info"]["feature_bits"]
    gated = {
        0: {0xD0, 0xD1, 0xDE},  # no inventory: no sweep either
        3: {0xD4, 0xD5},
        8: {0xD8},
        11: {0xD0, 0xDE},
        15: {0x1D, 0x1E, 0x94, 0x95, 0x97},
        16: {0x9A, 0x9B},
        1: {0xB0},
        13: {0x80, 0x82, 0x8C, 0x88},
    }
    for bit, ops in gated.items():
        res, link, ctx = run_patched(cat, sim_options={"uniform": True, "features": all_bits & ~(1 << bit)})
        got = {f[0] for f in link.sent} & ops
        check(
            f"feature bit {bit} clear: the run connects, none of that bit's commands is sent, the others still are",
            res["connect"].status == "pass" and not records.has_feature(ctx.state["info"], bit) and not got and {0xD4, 0xD8, 0x1E, 0x95, 0x9B} - ops <= {f[0] for f in link.sent},
            f"connect {res['connect'].status}; sent of the bit: {sorted(hex(o) for o in got)}; all sent: {sorted(hex(o) for o in {f[0] for f in link.sent})}",
        )

    FRAME_ONLY = 1 << records.FEATURE["framed_link"]

    def bare(p: bytearray) -> None:  # no capability, and no feature but the frame itself
        p[1] = 0
        p[9:13] = FRAME_ONLY.to_bytes(4, "little")

    res, link, ctx = run_patched(cat, patches={0xC2: bare})
    check(
        "firmware with no feature but the frame, and no health record: the run connects and sends one command, the info request",
        res["connect"].status == "pass" and ctx.state["info"]["feature_bits"] == FRAME_ONLY and [bytes(f) for f in link.sent] == [cmd.get_controller_info()],
        f"connect {res['connect'].status}: {res['connect'].summary}; sent {[bytes(f).hex() for f in link.sent]}",
    )

    def no_frame_listed(p: bytearray) -> None:  # every feature but the frame
        p[9:13] = (int.from_bytes(p[9:13], "little") & ~FRAME_ONLY).to_bytes(4, "little")

    res, link, ctx = run_patched(cat, patches={0xC2: no_frame_listed})
    check(
        "firmware that answers a frame and lists every feature but the frame: Connect fails, one command was sent, and every other check is NOT RUN",
        res["connect"].status == "fail" and "feature bit 20" in res["connect"].summary and [bytes(f) for f in link.sent] == [cmd.get_controller_info()] and all(r.status == "not_run" for cid, r in res.items() if cid != "connect"),
        f"connect {res['connect'].status}: {res['connect'].summary}; sent {[bytes(f).hex() for f in link.sent]}",
    )
    def no_list(p: bytearray) -> None:  # the record ends before the feature list
        del p[8:]

    def empty_list(p: bytearray) -> None:  # a feature list of no bytes
        p[8:] = bytes([0])

    for name, patch in (("no feature list", no_list), ("a feature list of no bytes", empty_list)):
        res, link, ctx = run_patched(cat, patches={0xC2: patch})
        check(
            f"firmware that answers a frame and gives {name}: Connect fails, one command was sent, and every other check is NOT RUN",
            res["connect"].status == "fail" and "feature bit 20" in res["connect"].summary and [bytes(f) for f in link.sent] == [cmd.get_controller_info()] and all(r.status == "not_run" for cid, r in res.items() if cid != "connect"),
            f"connect {res['connect'].status}: {res['connect'].summary}; sent {[bytes(f).hex() for f in link.sent]}",
        )
    refusing = PatchLink(SimLink({"uniform": True}), raw={0xD0: refuse("Not started: Analog Out did not answer (I2C)")})
    try:
        ctx = checks.Context(refusing, dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        refusing.close()
    said = report._query_said({"panel_query": True}, ctx.state)
    check(
        "a scan of the panels that the controller did not start because Analog Out did not answer: Panel identity fails and says that Analog Out may still be on, the report's run table says it too, and the script does not call that output its own",
        res["panel-identity"].status == "fail"
        and "ANALOG OUT MAY STILL BE ON" in res["panel-identity"].summary
        and "something else is using" not in res["panel-identity"].summary
        and "ANALOG OUT" in said
        and not ctx.state.get("own_outputs")
        and not ctx.state.get("outputs_left_on")
        and "Analog Out may still be on" in (ctx.state.get("link_failed") or ""),
        f"{res['panel-identity'].summary[:200]} / {said}",
    )
    check(
        "the report's run table says whether a scan of the panels was started: started, refused, or not sent",
        "started the scan" in report._query_said({"panel_query": True}, {"panel_scan": "started"})
        and "refused the scan" in report._query_said({"panel_query": True}, {"panel_scan": "refused"})
        and "sent no scan command" in report._query_said({"panel_query": True}, {})
        and "not allowed" in report._query_said({"panel_query": False}, {"panel_scan": "started"}),
    )
    check(
        "feature bit 17 (a larger pattern is played) is known and listed",
        records.FEATURE["larger_pattern"] == 17 and any(r[0] == "17" and r[2] == "yes" for r in res_all["features"].table["rows"]) and not any("does not know" in n for n in res_all["features"].notes),
        str(res_all["features"].notes),
    )
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "features": all_bits & ~(1 << 17)})
    check("firmware without bit 17 lists it as not present and still passes the feature check", res["features"].status == "pass" and any(r[0] == "17" and r[2] == "no" for r in res["features"].table["rows"]))
    # Rows with no panel (rule of the page, js/g6/checks.js emptyRowsText): by position.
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
        p[2] &= ~records.INVENTORY_FLAGS["fp_valid"]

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
        if bytes([0xD0, 2]) in link.sent:
            p[2:6] = bytes(4)  # up for 0 ms: the controller started again

    res, _, ctx = run_patched(cat, patches={0xCA: restarted})
    check(
        "a controller that restarts during the panel scan fails Panel identity",
        res["panel-identity"].status == "fail" and "restarted" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        res["panel-identity"].summary,
    )

    def still_fingerprinting(p: bytearray) -> None:
        p[2] |= records.INVENTORY_FLAGS["fp_in_progress"]

    t_wait = time.monotonic()
    res, _, _ = run_patched(cat, patches={0xD1: still_fingerprinting, 0xCA: or_byte(1, 0x04), 0x1E: or_byte(7, 0x01)})
    check(
        "a display that is running: Connect does not wait for the fingerprints, and says so",
        res["connect"].status == "pass" and any("display is running" in n for n in res["connect"].notes) and time.monotonic() - t_wait < 20,
        res["connect"].summary,
    )

    # The question for the panel query: only a typed yes allows it.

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
            got["board"] is None and res["board"].status == "check" and res["panel-identity"].status == "not_run" and bytes([0xD0, 2]) not in link.sent,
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
    check("a commit id is 7 to 40 hex digits; the word `unknown` is not one", records.is_commit("51a0c0de") and records.is_commit("a" * 40) and not any(records.is_commit(x) for x in ("unknown", "", None, "51a0c0", "51a0c0dg")))
    check("a controller address: six bytes, not all zero", records.is_mac("04:E9:E5:51:10:10") and not any(records.is_mac(x) for x in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF", "04:E9:E5", "", None)))

    def commit_unknown(p: bytearray) -> None:
        p[4:12] = b"unknown\x00"

    res, _, ctx = run_patched(cat, patches={0xCB: commit_unknown})
    check(
        "a build whose commit reads `unknown` fails, and the record is not complete",
        res["firmware"].status == "fail" and "unknown" in res["firmware"].summary and not report.record_complete(ctx.state),
        res["firmware"].summary,
    )

    def prefix_only(p: bytearray) -> None:
        p[2] = (p[2] | records.INVENTORY_FLAGS["fp_prefix"]) & ~records.INVENTORY_FLAGS["ref_present"]

    res, _, ctx = run_patched(cat, patches={0xD1: prefix_only, 0xD0: prefix_only})
    y = report.hardware_yaml({"rig": "r", "by": "b", "when": "w", "simulated": True}, ctx.state)
    check(
        "fingerprints of the first 64 KiB only: 'same on every panel' is CHECK, and the record says so and names no reference",
        res["panels-same"].status == "check" and "64 KiB" in res["panels-same"].summary and "panel_firmware_reference: null" in y and 'panel_firmware_compared: "first 64 KiB only"' in y,
        res["panels-same"].summary,
    )

    # Two panel versions, each with its own firmware image (the bench of 2026-12-31, once its
    # card held a reference image): the firmware splits the panels as the tables do.
    def images(first_image_on: set):
        def patch(p: bytearray) -> None:
            p[2] = (p[2] | records.INVENTORY_FLAGS["ref_present"] | records.INVENTORY_FLAGS["fp_valid"]) & ~records.INVENTORY_FLAGS["fp_prefix"]
            for k in range(p[4]):
                if p[18 + 5 * k] in records.PANEL_FINGERPRINTED:
                    on_card = p[3] + k + 1 in first_image_on
                    p[18 + 5 * k] = 3 if on_card else 4  # fw_match, fw_differs
                    p[19 + 5 * k : 23 + 5 * k] = bytes(p[5:9]) if on_card else bytes([0x11, 0x22, 0x33, 0x44])

        return patch

    def same_with(sim: dict, first_image_on: set):
        pt = images(first_image_on)
        res_, _, ctx_ = run_patched(cat, sim_options=sim, patches={0xD0: pt, 0xD1: pt})
        return res_, ctx_

    res, ctx = same_with({"uniform": False}, set(range(1, 11)))
    s_ = res["panels-same"].summary
    rows_ = res["panels-same"].table["rows"]
    check(
        "two panel versions, each with its own image: CHECK, the summary says that firmware and tables split the panels into the same 2 groups, and which panels run the card's image",
        res["panels-same"].status == "check" and "The firmware and the window tables split the panels into the same 2 groups" in s_ and "That fits an arena with 2 panel versions" in s_ and "cannot read the panel version" in s_
        and "At the controller's last firmware scan, panel 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 ran the image on its SD card" in s_ and "should run one image" not in s_
        and ["Against the image on the SD card (at the controller's last firmware scan)", "the same image", "1, 2, 3, 4, 5, 6, 7, 8, 9, 10"] in rows_
        and ["Against the image on the SD card (at the controller's last firmware scan)", "another image", "11, 12, 13, 14, 15, 16, 17, 18, 19, 20"] in rows_
        and res["panel-identity"].status == "pass" and res["panels-present"].status == "pass",
        s_,
    )
    rec = report.hardware_record({"rig": "r", "by": "b", "when": "w", "simulated": True}, ctx.state)
    states_ = {pn["panel"]: pn["firmware_state"] for pn in rec["panels"]}
    check("the record of that run names both states: fw_match on panels 1 to 10, fw_differs on 11 to 20", all(states_[n] == ("fw_match" if n <= 10 else "fw_differs") for n in range(1, 21)), str(states_))
    res, _ = same_with({"uniform": True}, set(range(1, 11)))
    s_ = res["panels-same"].summary
    check(
        "one panel version with two images: CHECK, and the summary says that panels with the same tables run different images",
        res["panels-same"].status == "check" and "Not the same on every panel: panel firmware." in s_ and "Panels with the same window tables run different firmware images" in s_ and "update the panels" in s_ and "That fits" not in s_,
        s_,
    )
    res, _ = same_with({"uniform": False}, set(range(1, 6)))
    s_ = res["panels-same"].summary
    check(
        "two panel versions whose images split the panels otherwise than the tables: CHECK, and the summary says that panels of one version run different images",
        res["panels-same"].status == "check" and "does not split the panels into the same groups as the window tables" in s_ and "should run one image" in s_ and "That fits" not in s_,
        s_,
    )
    real_same = checks.CHECKS["panels-same"]

    def edges_differ(ctx_):  # the trigger edge of panels 11 to 20 is another: a setting of a panel, not a window table
        for n, rec_ in ctx_.state["identity"].items():
            if n > 10 and rec_["trig"]:
                rec_["trig"]["rising_edge"] = not rec_["trig"]["rising_edge"]
        return real_same(ctx_)

    checks.CHECKS["panels-same"] = edges_differ
    try:
        res, _ = same_with({"uniform": True}, set(range(1, 11)))
    finally:
        checks.CHECKS["panels-same"] = real_same
    s_ = res["panels-same"].summary
    check(
        "two images on panels with the same window tables and another trigger edge: the trigger edge is no sign of two panel versions",
        res["panels-same"].status == "check" and "panel firmware, trigger edge" in s_ and "Panels with the same window tables run different firmware images" in s_ and "That fits" not in s_,
        s_,
    )

    def only_edges(ctx_):  # no other difference: the trigger edge of panels 11 to 20
        for n, rec_ in ctx_.state["identity"].items():
            if n > 10 and rec_["trig"]:
                rec_["trig"]["rising_edge"] = not rec_["trig"]["rising_edge"]
        return real_same(ctx_)

    checks.CHECKS["panels-same"] = only_edges
    try:
        res, _, _ = run_patched(cat)
    finally:
        checks.CHECKS["panels-same"] = real_same
    s_ = res["panels-same"].summary
    check(
        "only the trigger edge differs: CHECK, and it is not put down to two panel versions",
        res["panels-same"].status == "check" and "Not the same on every panel: trigger edge." in s_ and "settings of a single panel" in s_ and "two panel versions" not in s_,
        s_,
    )

    def modes_differ(ctx_):  # the same windows, another mode in force on panels 11 to 20
        for n, rec_ in ctx_.state["identity"].items():
            if n > 10 and rec_["scan"]:
                rec_["scan"]["active_mode"] += 1
        return real_same(ctx_)

    checks.CHECKS["panels-same"] = modes_differ
    try:
        res, _ = same_with({"uniform": True}, set(range(1, 11)))
    finally:
        checks.CHECKS["panels-same"] = real_same
    s_ = res["panels-same"].summary
    check(
        "two images on panels with the same windows and another mode in force: the mode is no window table, so this does not 'fit' two panel versions",
        res["panels-same"].status == "check" and "Panels with the same window tables run different firmware images" in s_ and "That fits" not in s_,
        s_,
    )

    def fp_not_valid(p: bytearray) -> None:
        p[2] = (p[2] | records.INVENTORY_FLAGS["ref_present"]) & ~records.INVENTORY_FLAGS["fp_valid"]

    res, _, _ = run_patched(cat, patches={0xD0: fp_not_valid, 0xD1: fp_not_valid})
    check(
        "fingerprints that are not marked valid: no panel is said to run the card's image",
        not [r for r in res["panels-same"].table["rows"] if "SD card" in r[0]] and "SD card" not in res["panels-same"].summary,
        f"{res['panels-same'].summary} {res['panels-same'].table['rows']}",
    )

    def images_with_one_failed(p: bytearray) -> None:
        images(set(range(1, 11)))(p)
        for k in range(p[4]):
            if p[3] + k + 1 == 4:
                p[18 + 5 * k] = 6  # fw_failed: no fingerprint of panel 4
                p[19 + 5 * k : 23 + 5 * k] = bytes(4)

    res, _, _ = run_patched(cat, sim_options={"uniform": False}, patches={0xD0: images_with_one_failed, 0xD1: images_with_one_failed})
    s_ = res["panels-same"].summary
    check(
        "a fingerprint that was not read on one panel: the groups are not compared, and nobody is told to update panels",
        res["panels-same"].status == "check" and "was not read on every panel, so the script cannot say" in s_ and "update the panels" not in s_ and "That fits" not in s_ and "Not read on every panel: panel firmware" in s_,
        s_,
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
            sum(1 for f in link.sent if f[0] == 0xCA) == 1 and bytes([0xD0, 2]) not in link.sent and "health" in ctx.state.get("link_failed", "")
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
            if bytes([0xD0, 2]) in link.sent:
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
        if len(p) == 62 and link.sent[-1][1] == 4:
            p[42:62] = bytes([p[42]]) + bytes(19)  # page 2 of panel 4: its format byte, then nothing

    res, _, ctx = run_patched(cat, patches={0xDE: chip_id_zero})
    check("a chip id of all zeros is no identity", res["panel-identity"].status == "fail" and not report.record_complete(ctx.state), res["panel-identity"].summary)
    res, link, _ = run_patched(cat, patches={0x1E: set_byte(0, 1)})
    check(
        "a mode record of a version this script does not know: the board is not passed and no panel query is sent",
        res["board"].status == "fail" and res["panel-identity"].status == "not_run" and bytes([0xD0, 2]) not in link.sent,
        res["board"].summary,
    )

    def slow_second_reply(p: bytearray, link) -> None:
        if sum(1 for f in link.sent if f[0] == 0x95) >= 2:
            time.sleep(0.2)  # the counters are read; the computer gets them late

    res, _, _ = run_patched(cat, patches={0x95: slow_second_reply})
    check(
        "a reply that the computer gets late is CHECK (run again), not a fault of the metronome",
        res["metronome-rest"].status == "check" and "timed" in res["metronome-rest"].summary,
        f"{res['metronome-rest'].status}: {res['metronome-rest'].summary}",
    )

    def rescan_not_valid(p: bytearray) -> None:
        p[2] &= ~records.INVENTORY_FLAGS["presence_valid"]

    res, _, ctx = run_patched(cat, patches={0xD0: rescan_not_valid, 0xD1: after_start(rescan_not_valid)})
    check(
        "a panel scan that the controller does not mark valid after the sweep fails, and the record is not complete",
        res["panel-identity"].status == "fail" and "valid" in res["panel-identity"].summary and not report.record_complete(ctx.state),
        f"{res['panel-identity'].status}: {res['panel-identity'].summary}",
    )

    def first_scan_not_valid(p: bytearray, link) -> None:
        if bytes([0xD0, 2]) not in link.sent:
            p[2] &= ~records.INVENTORY_FLAGS["presence_valid"]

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

    res, _, _ = run_patched(cat, patches={0xD4: during_run(psram_only)})
    check(
        "a reply that did not match after a PSRAM frame fails (an error count for the block this firmware sends), and does not say 'on panel: none'",
        res["panel-replies"].status == "fail" and "1 bad replies after a frame from panel memory (PSRAM)" in res["panel-replies"].summary and "on panel: none" not in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )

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
    res, _, ctx = run_bench(bad_on(range(21, 41)), old=True)
    s_ = res["panel-replies"].summary
    check(
        "missing replies from before the run, only from positions beyond the rows the tester named, all accounted for, pass and point to Arena shape",
        res["panel-replies"].status == "pass" and "No bad reply from a panel" in s_ and "40 missing replies" in s_ and "beyond the 2 rows you named" in s_ and "See Arena shape" in s_ and failed(res) == [],
        f"{failed(res)} {s_}",
    )
    why_ = bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)
    check("that run does not become the rig's record: Arena shape needs a person's look, and it is the only check named", "(active-rows)" in why_ and "row setting" in why_, why_)
    res, _, _ = run_bench(bad_on(range(21, 41)), answers=dict(ANSWERS), old=True)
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
    res, _, _ = run_bench(totals(101, 99, 2), old=True)
    check("the same counters when they add up, as a count from before the run, pass", res["panel-replies"].status == "pass" and "2 missing replies" in res["panel-replies"].summary, res["panel-replies"].summary)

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

    res, _, ctx = run_bench(none_good_mixed, old=True)
    check(
        "42 checked and not one good, from before the run: named before any explanation by empty positions, not a PASS (CHECK), and the run is no record",
        res["panel-replies"].status == "check" and "not one good" in res["panel-replies"].summary and "panel-replies" in str(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        f"{failed(res)} {res['panel-replies'].summary}",
    )
    res, _, ctx = run_bench(none_good_mixed)
    check(
        "the same 42 replies counted during a run in which the script showed nothing: FAIL, somebody else's frames, and the run is no record",
        failed(res) == ["panel-replies"] and "The controller checked 42 replies during this run" in res["panel-replies"].summary and "another program is using this arena" in res["panel-replies"].summary
        and bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET) == "a check of this run failed",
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
    res, _, _ = run_patched(cat, sim_options=bench, patches={0xD4: during_run(bad_on([], total=5))})
    check("bad replies that no panel is named for fail", res["panel-replies"].status == "fail" and "names no panel" in res["panel-replies"].summary, res["panel-replies"].summary)
    res, _, _ = run_patched(cat, patches={0xD4: during_run(bad_on([7]))})
    check("on a full arena a bad reply still fails", res["panel-replies"].status == "fail" and "on panel: 7." in res["panel-replies"].summary, res["panel-replies"].summary)
    # A count that was there before the run is old: CHECK, with the count and the panel named.
    # Bad replies that came during the run are FAIL. (The bench of 2026-12-31: panel 16 had 95
    # bad replies from hours before, none new, and the run failed.)
    res, link, ctx = run_patched(cat, patches={0xD4: bad_on([7])})
    s_ = res["panel-replies"].summary
    check(
        "a count of bad replies that was there at the start of the run is CHECK: the count and the panel are named, no check fails, and the run is no record",
        res["panel-replies"].status == "check" and "2 bad replies since start-up or the last clear. Bad replies on panel: 7." in s_ and "The count is old" in s_ and "No reply was checked in this run up to this check" in s_
        and "With --display" in s_ and failed(res) == [] and "(panel-replies)" in bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET),
        f"{failed(res)} {s_}",
    )
    sent_ = [f[0] for f in link.sent]
    before_first = sent_[: sent_.index(0xD4)]
    check(
        "the counters are read once early in the run, before the panels are scanned (0xD0), once by the check, and once at the end of the run",
        0xD0 not in before_first and sent_.count(0xD4) == 3 and res["panel-replies-end"].status == "not_run" and "panel: 7" not in res["panel-replies-end"].summary,
        f"{sent_[:12]} {res['panel-replies-end'].summary}",
    )
    res, link, _ = run_patched(cat, sim_options={"uniform": True, "features": 0x1FFFFF & ~(1 << 3)})
    check("a build without the reply check is never asked for the counters", 0xD4 not in [f[0] for f in link.sent] and res["panel-replies"].status == "not_run", res["panel-replies"].summary)

    def put32_(p: bytearray, at: int, value: int) -> None:
        p[at : at + 4] = value.to_bytes(4, "little")

    def bench_1231(p: bytearray) -> None:  # the counters of the bench on 2026-12-31, 22:56 (they add up)
        put32_(p, 4, 45994980)
        put32_(p, 8, 22997485)
        put32_(p, 12, 1)
        put32_(p, 16, 1422794)
        put32_(p, 36, 21574700)
        p[69 + 2 * 15 : 71 + 2 * 15] = (95).to_bytes(2, "little")  # panel 16
        for q in range(21, 41):
            p[69 + 2 * (q - 1) : 71 + 2 * (q - 1)] = (65535).to_bytes(2, "little")  # at their limit

    def then(base, more):
        """`base` on every reading, `more` as well from the second reading on."""
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            base(p)
            if len(seen) > 1:
                more(p)

        return patch

    def gains(checked: int, match: int, none: int = 0, panel: int = 0):
        def fn(p: bytearray) -> None:
            put32_(p, 4, int.from_bytes(p[4:8], "little") + checked)
            put32_(p, 8, int.from_bytes(p[8:12], "little") + match)
            put32_(p, 16, int.from_bytes(p[16:20], "little") + none)
            if panel:
                at = 69 + 2 * (panel - 1)
                p[at : at + 2] = (int.from_bytes(p[at : at + 2], "little") + none).to_bytes(2, "little")

        return fn

    res, _, _ = run_bench(bench_1231, old=True)
    s_ = res["panel-replies"].summary
    check(
        "the bench of 2026-12-31 (95 old bad replies on panel 16, counts at their limit on the empty positions, none new): CHECK, not FAIL, and panel 16 is named",
        res["panel-replies"].status == "check" and "1422795 bad replies since start-up or the last clear. Bad replies on panel: 16. Counts: panel 16: 95." in s_ and "The count is old" in s_ and failed(res) == [],
        f"{failed(res)} {s_}",
    )
    res, _, _ = run_bench(then(bench_1231, gains(120, 120)), old=True)
    s_ = res["panel-replies"].summary
    check(
        "the same with 120 good replies during the run, in which the script showed nothing: FAIL, they are of somebody else's frames (replies are counted only while frames are sent)",
        res["panel-replies"].status == "fail" and "The controller checked 120 replies during this run" in s_ and "another program is using this arena" in s_ and ("Bad replies during this run", "0") in [(k.split(" (")[0], v) for k, v in res["panel-replies"].details],
        s_,
    )
    res, _, _ = run_bench(then(bench_1231, gains(121, 120, 1, panel=16)), old=True)
    s_ = res["panel-replies"].summary
    check(
        "the same with one more bad reply on panel 16 during the run: FAIL, that one reply is named apart from the old count, and the frames are somebody else's",
        res["panel-replies"].status == "fail" and s_.startswith("1 bad replies during this run") and "Bad replies on panel: 16." in s_ and "another program is using this arena" in s_ and "21" not in s_.split("The controller checked")[0],
        s_,
    )
    res, _, _ = run_bench(then(bench_1231, gains(103, 100, 3)), old=True)
    check(
        "3 more bad replies during the run that no count per panel shows (the counts are at their limit): FAIL, not accounted for",
        res["panel-replies"].status == "fail" and "3 bad replies during this run" in res["panel-replies"].summary and "names no panel" in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )

    def cleared_in_run():
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 1:
                bench_1231(p)
            else:  # lower than before: another program cleared the counters, and 2 bad replies came after that
                put32_(p, 4, 50)
                put32_(p, 8, 48)
                put32_(p, 16, 2)
                p[69 + 2 * 2 : 71 + 2 * 2] = (2).to_bytes(2, "little")

        return patch

    res, _, ctx = run_bench(cleared_in_run(), old=True)
    s_ = res["panel-replies"].summary
    check(
        "counters that are lower than at the start of the run were set back during it: FAIL, a fault of the run, and the summary says what they hold now",
        res["panel-replies"].status == "fail" and "lower than at the start of this run" in s_ and "The counters now hold 50 checked replies, 2 of them bad." in s_ and "set back during the run" in str(ctx.state.get("link_failed")),
        f"{s_} / {ctx.state.get('link_failed')}",
    )

    def set_back_clean():
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 1:
                bad_on([7])(p)
                put32_(p, 4, int.from_bytes(p[4:8], "little") + 1000)
                put32_(p, 8, int.from_bytes(p[8:12], "little") + 1000)
            else:  # the 2 bad replies on panel 7 are gone, and 20 good ones came
                put32_(p, 4, 20)
                put32_(p, 8, 20)
                put32_(p, 16, 0)
                p[69:] = bytes(len(p) - 69)

        return patch

    res, _, ctx = run_patched(cat, patches={0xD4: set_back_clean()})
    check(
        "counters that were set back and are clean since do not pass: FAIL, and the run is no record",
        res["panel-replies"].status == "fail" and "lower than at the start of this run" in res["panel-replies"].summary and bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET) is not None,
        res["panel-replies"].summary,
    )
    res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0xD4: set_back_clean()}, simulated=False)
    sent_ = [f[0] for f in link.sent]
    check(
        "on a real port, with the display checks allowed: counters that were set back end the run before anything is cleared or shown",
        res["panel-replies"].status == "fail" and "cleared nothing and showed no test frame" in res["panel-replies"].summary and 0xD5 not in sent_ and 0xFF not in sent_
        and res["all-on-off"].status == "not_run" and "failed earlier" in res["all-on-off"].summary,
        f"{res['panel-replies'].summary} / {res['all-on-off'].summary} {[hex(o) for o in sent_[-6:]]}",
    )

    def wraps():  # 2 old bad replies on panel 7; then 40 good replies carry the 32-bit counters past their end
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            first = len(seen) == 1
            put32_(p, 4, 2**32 - 10 if first else 30)
            put32_(p, 8, 2**32 - 12 if first else 28)
            put32_(p, 16, 2)
            p[69 + 2 * 6 : 71 + 2 * 6] = (2).to_bytes(2, "little")

        return patch

    res, _, _ = run_patched(cat, patches={0xD4: wraps()})
    s_ = res["panel-replies"].summary
    check(
        "32-bit counters that wrap during the run are not taken for a clear: 40 replies are counted for the run (and are somebody else's frames: FAIL), and the 2 old bad replies are not called new",
        res["panel-replies"].status == "fail" and "The controller checked 40 replies during this run" in s_ and "another program is using this arena" in s_ and "lower than" not in s_ and "panel: 7" not in s_,
        s_,
    )

    def cut_short(p: bytearray) -> None:
        del p[20:]

    def first_readings(n: int, fn):
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) <= n:
                fn(p)

        return patch

    def reading(n: int, fn):
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == n:
                fn(p)

        return patch

    def cut_then_good():  # the first reading does not decode; later the counters hold 100 good replies
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 1:
                cut_short(p)
            else:
                put32_(p, 4, 100)
                put32_(p, 8, 100)

        return patch

    res, _, ctx = run_patched(cat, patches={0xD4: cut_then_good()})
    s_ = res["panel-replies"].summary
    check(
        "a reading at the start of the run that does not decode is a fault of the run, and clean counters later are not a PASS: CHECK, and the run is no record",
        res["panel-replies"].status == "check" and "100 replies checked since start-up or the last clear, none bad." in s_ and "at the start of this run failed" in s_ and "does not decode" in str(ctx.state.get("link_failed")) and bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET) is not None,
        f"{s_} / {ctx.state.get('link_failed')}",
    )
    res, link, ctx = display_run(["panel-replies"], patches={0xD4: reading(1, cut_short)}, simulated=False)
    check(
        "on a real port that reading ends the run: Panel reply errors is NOT RUN and nothing is cleared or shown",
        res["panel-replies"].status == "not_run" and "failed earlier" in res["panel-replies"].summary and 0xD5 not in [f[0] for f in link.sent] and 0xFF not in [f[0] for f in link.sent],
        res["panel-replies"].summary,
    )

    # With the test frame the script clears the counters itself. What it clears is still judged.
    res, link, _ = display_run(["panel-replies"], patches={0xD4: first_readings(2, bad_on([7]))})
    s_ = res["panel-replies"].summary
    check(
        "with the test frame: an old count that the script clears is CHECK, names the panel, and the details hold what was cleared",
        res["panel-replies"].status == "check" and "no bad reply from a panel" in s_ and "which the script has cleared" in s_ and "Bad replies on panel: 7." in s_ and "the count is old" in s_
        and ("Before the script cleared the counters: bad replies", "2") in res["panel-replies"].details and [f[0] for f in link.sent if f[0] in (0xD4, 0xD5, 0xFF, 0x30)] == [0xD4, 0xD4, 0xD5, 0xFF, 0x30, 0xD4],
        f"{s_} {res['panel-replies'].details}",
    )
    res, link, _ = display_run(["panel-replies"], patches={0xD4: reading(2, bad_on([7]))})
    s_ = res["panel-replies"].summary
    check(
        "with --display: bad replies that came during the run, before the script showed anything, are FAIL and somebody else's frames: nothing is cleared and no test frame is shown",
        res["panel-replies"].status == "fail" and "2 bad replies during this run, before the test frame. Bad replies on panel: 7." in s_ and "another program is using this arena" in s_
        and "cleared nothing and showed no test frame" in s_ and not {0xD5, 0xFF} & {f[0] for f in link.sent},
        s_,
    )
    res, _, _ = display_run(["panel-replies"], patches={0xD4: reading(3, bad_on([7]))})
    check("with the test frame: a bad reply in the test frame is FAIL as before", res["panel-replies"].status == "fail" and "in a test frame" in res["panel-replies"].summary and "panel: 7." in res["panel-replies"].summary, res["panel-replies"].summary)
    res, _, _ = display_run(["panel-replies"], sim_options=bench, patches={0xD4: first_readings(2, bad_on(range(21, 41)))}, answers={**DISPLAY_ANSWERS, "rows": 2})
    check(
        "with the test frame: an old count that is explained (missing replies from positions beyond the rows) stays a PASS",
        res["panel-replies"].status == "pass" and ("Before the script cleared the counters: bad replies", "40") in res["panel-replies"].details,
        f"{res['panel-replies'].summary} {res['panel-replies'].details}",
    )

    # After its scan the controller counts the silence of an empty position apart. A missing
    # reply from such a position during the run is no left-over of the start.
    res, _, _ = run_bench(bad_on([21]))
    s_ = res["panel-replies"].summary
    check(
        "missing replies that came during the run from a position beyond the fitted rows are not explained by the start: FAIL",
        res["panel-replies"].status == "fail" and "where the scan found no panel (21)" in s_ and "answered at some time after the scan and then stopped" in s_,
        s_,
    )
    res, _, _ = display_run(["panel-replies"], sim_options=bench, patches={0xD4: reading(3, bad_on([21]))}, answers={**DISPLAY_ANSWERS, "rows": 2})
    s_ = res["panel-replies"].summary
    check(
        "the same in the test frame, after the script's own clear: FAIL",
        res["panel-replies"].status == "fail" and "where the scan found no panel (21)" in s_ and "answered at some time after the scan and then stopped" in s_,
        s_,
    )

    res, link, _ = display_run(["panel-replies"], patches={0xD4: first_readings(2, bad_on([7]))}, raw={0xFF: refuse("Not now (test)")})
    s_ = res["panel-replies"].summary
    check(
        "the test frame is refused after the script cleared an old count: FAIL for the refusal, and the result still holds what was cleared",
        res["panel-replies"].status == "fail" and "refused the test frame" in s_ and "The counters that the script cleared held 2 bad replies" in s_ and "on position: 7." in s_
        and ("Before the script cleared the counters: positions with bad replies", "7") in res["panel-replies"].details,
        f"{s_} {res['panel-replies'].details}",
    )

    def old_then_frame():
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) <= 2:
                bad_on([7])(p)  # before the clear
            else:
                bad_on([9])(p)  # in the test frame

        return patch

    res, _, _ = display_run(["panel-replies"], patches={0xD4: old_then_frame()})
    s_ = res["panel-replies"].summary
    check(
        "an old count on panel 7 and a bad reply on panel 9 in the test frame: FAIL for panel 9, and panel 7's cleared count is named too",
        res["panel-replies"].status == "fail" and "in a test frame" in s_ and "Bad replies on panel: 9." in s_ and "The counters that the script cleared held 2 bad replies" in s_ and "on position: 7." in s_,
        s_,
    )

    # The continuity of the counters is judged whatever the state of the reply check.
    def check_off_and_back():
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 1:
                bad_on([7])(p)
            else:  # another program cleared the counters and switched the check off
                p[1] &= ~0x01
                put32_(p, 4, 0)
                put32_(p, 8, 0)
                put32_(p, 16, 0)
                p[69:] = bytes(len(p) - 69)

        return patch

    res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0xD4: check_off_and_back()}, simulated=False)
    sent_ = [f[0] for f in link.sent]
    check(
        "on a real port: the reply check switched off and the counters set back during the run end the run, and no light is shown",
        res["panel-replies"].status == "fail" and "At the start of this run it was on" in res["panel-replies"].summary and bool(ctx.state.get("link_failed")) and 0xD5 not in sent_ and 0xFF not in sent_ and res["all-on-off"].status == "not_run",
        f"{res['panel-replies'].summary} / {res['all-on-off'].summary}",
    )

    def unchecked_falls():
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            put32_(p, 4, 100 if len(seen) == 1 else 120)
            put32_(p, 8, 100 if len(seen) == 1 else 120)
            put32_(p, 40, 20 if len(seen) == 1 else 0)  # the counter of unchecked replies

        return patch

    res, link, ctx = display_run(["panel-replies"], patches={0xD4: unchecked_falls()})
    check(
        "the counter of unchecked replies falls while the others grow: set back, FAIL, and nothing is cleared or shown",
        res["panel-replies"].status == "fail" and "lower than at the start of this run" in res["panel-replies"].summary and 0xD5 not in [f[0] for f in link.sent] and 0xFF not in [f[0] for f in link.sent],
        res["panel-replies"].summary,
    )

    def once(fn):
        seen = []

        def raw_(reply: bytes) -> bytes:
            seen.append(1)
            return fn(reply) if len(seen) == 1 else reply

        return raw_

    link_ = PatchLink(SimLink({"uniform": True}), raw={0xD4: once(refuse("Busy (test)"))})
    try:
        ctx = checks.Context(link_, dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        link_.close()
    s_ = res["panel-replies"].summary
    check(
        "the controller refuses the reading at the start of the run, and no reply is checked later: CHECK (not NOT RUN), so the run is no record",
        res["panel-replies"].status == "check" and "at the start of this run failed" in s_ and "(panel-replies)" in str(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        f"{res['panel-replies'].status} {s_} / {bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)}",
    )

    def do_not_add_up(p: bytearray) -> None:
        put32_(p, 4, 100)
        put32_(p, 8, 80)

    res, link, _ = display_run(["panel-replies"], patches={0xD4: first_readings(2, do_not_add_up)})
    check(
        "counters that do not add up before the test frame: FAIL, and the script clears nothing and shows no test frame",
        res["panel-replies"].status == "fail" and "The counters do not add up: 100 replies checked, 80 good" in res["panel-replies"].summary and "cleared nothing" in res["panel-replies"].summary
        and 0xD5 not in [f[0] for f in link.sent] and 0xFF not in [f[0] for f in link.sent],
        res["panel-replies"].summary,
    )

    def only_start_wrong():  # 100 checked and 80 good at the start; 120 checked and 120 good later
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            put32_(p, 4, 100 if len(seen) == 1 else 120)
            put32_(p, 8, 80 if len(seen) == 1 else 120)

        return patch

    res, _, ctx = run_patched(cat, patches={0xD4: only_start_wrong()})
    s_ = res["panel-replies"].summary
    check(
        "a reading at the start of the run that does not add up is no reading: clean counters later are CHECK, not PASS, and the run is no record",
        res["panel-replies"].status == "check" and "at the start of this run failed (it does not fit: The counters do not add up: 100 replies checked, 80 good" in s_
        and "(panel-replies)" in str(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        s_,
    )

    def ack_check_off(p: bytearray) -> None:
        p[1] &= ~0x01

    res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0xD5: ack_check_off}, simulated=False)
    sent_ = [f[0] for f in link.sent]
    check(
        "on a real port: the answer to the clear says that the reply check is off: FAIL, no test frame, and the run ends",
        res["panel-replies"].status == "fail" and "does not fit what the script asked for" in res["panel-replies"].summary and 0xFF not in sent_ and res["all-on-off"].status == "not_run",
        f"{res['panel-replies'].summary} / {res['all-on-off'].summary}",
    )

    def ack_with_bad(p: bytearray) -> None:
        put32_(p, 16, 2)

    res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0xD5: ack_with_bad}, simulated=False)
    check(
        "on a real port: the answer to the clear holds 2 missing replies and 0 checked: FAIL, no test frame, and no later check shows light (frames are being sent: the arena is in use)",
        res["panel-replies"].status == "fail" and "still hold counts (2 bad replies, 0 replies not judged). No test frame was shown." in res["panel-replies"].summary
        and 0xFF not in [f[0] for f in link.sent] and bool(ctx.state.get("link_failed")) and res["all-on-off"].status == "not_run",
        res["panel-replies"].summary,
    )

    def half_the_positions(p: bytearray) -> None:
        p[2] = 10

    res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0xD4: reading(3, half_the_positions)}, simulated=False)
    check(
        "on a real port: the counters are for 10 positions after the test frame and were for 20 before: FAIL, a fault of the run, and no later check shows light",
        res["panel-replies"].status == "fail" and "for 10 positions after the test frame" in res["panel-replies"].summary and bool(ctx.state.get("link_failed")) and res["all-on-off"].status == "not_run",
        f"{res['panel-replies'].summary} / {res['all-on-off'].summary}",
    )

    def ack_off_and_counting(p: bytearray) -> None:
        p[1] &= ~0x01
        put32_(p, 4, 20)
        put32_(p, 8, 20)

    res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0xD5: ack_off_and_counting}, simulated=False)
    check(
        "on a real port: the answer to the clear says that the check is off and that 20 replies were checked: a fault of the run whatever the counts, and no later check shows light",
        res["panel-replies"].status == "fail" and "does not fit what the script asked for" in res["panel-replies"].summary and bool(ctx.state.get("link_failed"))
        and 0xFF not in [f[0] for f in link.sent] and res["all-on-off"].status == "not_run",
        f"{res['panel-replies'].summary} / {res['all-on-off'].summary}",
    )

    def ack_with_unchecked(p: bytearray) -> None:
        put32_(p, 40, 17)

    res, link, _ = display_run(["panel-replies"], patches={0xD5: ack_with_unchecked})
    check(
        "the answer to the clear holds 17 replies that were not judged and nothing else: the counters are not clear, FAIL, no test frame",
        res["panel-replies"].status == "fail" and "still hold counts (0 bad replies, 17 replies not judged)" in res["panel-replies"].summary and 0xFF not in [f[0] for f in link.sent],
        res["panel-replies"].summary,
    )

    def ten_positions(p: bytearray, link) -> None:  # from the first reading of the counters on: the row setting was changed after it
        if 0xD4 in [f[0] for f in link.sent]:
            p[1] = 10

    def ten_counted(p: bytearray) -> None:
        p[2] = 10

    res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0xD0: ten_positions, 0xD1: ten_positions, 0xD4: during_run(ten_counted)}, simulated=False)
    sent_ = [f[0] for f in link.sent]
    check(
        "on a real port: the counters were for 20 positions at the start, and now they and the inventory are for 10: the first reading is kept, "
        "the change is a fault of the run, nothing is cleared and no light is shown",
        res["panel-replies"].status == "fail" and "At the start of this run they were for 20" in res["panel-replies"].summary and bool(ctx.state.get("link_failed"))
        and 0xD5 not in sent_ and 0xFF not in sent_ and res["all-on-off"].status == "not_run",
        f"{res['panel-replies'].summary} / {res['all-on-off'].summary}",
    )

    def wraps_and_does_not_add_up():
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            put32_(p, 4, 2**32 - 16 if len(seen) == 1 else 0)
            put32_(p, 8, 2**32 - 16 if len(seen) == 1 else 1)

        return patch

    res, _, _ = run_patched(cat, patches={0xD4: wraps_and_does_not_add_up()})
    check(
        "counters that wrap to 0 checked replies and 1 good one: the sums do not agree, so no PASS",
        res["panel-replies"].status == "check" and "The counters do not add up: 0 replies checked, 1 good" in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )

    def start_wrong_then_old():  # a first reading that does not add up; then 2 bad replies on position 7 before the test frame; a clean test frame
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 1:
                put32_(p, 4, 100)
                put32_(p, 8, 80)
            elif len(seen) == 2:
                bad_on([7])(p)

        return patch

    res, _, _ = display_run(["panel-replies"], patches={0xD4: start_wrong_then_old()})
    s_ = res["panel-replies"].summary
    check(
        "with the test frame and no reading from the start: a count that the script cleared is of unknown age, and is not called old",
        res["panel-replies"].status == "check" and "a count of unknown age, which the script has cleared" in s_ and "Bad replies on panel: 7." in s_ and "older count" not in s_ and "the count is old" not in s_,
        s_,
    )

    # ── the cases the fifth review found ──
    def supply_not_good(p: bytearray) -> None:
        p[1] &= ~0x02  # the power-good flag: the script shows no test frame

    def seen_then_gone():  # before the test frame: 2 bad replies on position 7. Then another program clears, and 1000 good replies follow.
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 2:
                bad_on([7])(p)
            elif len(seen) > 2:
                put32_(p, 4, int.from_bytes(p[4:8], "little") + 1000)
                put32_(p, 8, int.from_bytes(p[8:12], "little") + 1000)

        return patch

    # (no reading from the start: the controller refused it. With one, the 2 bad replies would be seen as new at the second reading.)
    res, link, ctx = display_run(["panel-replies"], patches={0x9B: supply_not_good, 0xD4: seen_then_gone()}, raw={0xD4: once(refuse("Busy (test)"))}, simulated=False)
    check(
        "bad replies that the script read before a test frame it could not show, and that are gone at the next reading: not a PASS, a fault of the run "
        "(every reading must continue the one before it)",
        res["panel-replies"].status == "fail" and "lower than at an earlier reading of this run" in res["panel-replies"].summary and bool(ctx.state.get("link_failed"))
        and 0xD5 not in [f[0] for f in link.sent],
        res["panel-replies"].summary,
    )

    def start_wrong_off_and_ten():  # the first reading: sums wrong, check off, 10 positions. Later: as the controller is.
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 1:
                p[1] &= ~0x01
                p[2] = 10
                put32_(p, 4, 100)
                put32_(p, 8, 80)

        return patch

    res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0xD4: start_wrong_off_and_ten()}, simulated=False)
    sent_ = [f[0] for f in link.sent]
    check(
        "on a real port: a first reading whose sums are wrong still says that the check was off: the check is on later, a fault of the run, nothing cleared, no light",
        res["panel-replies"].status == "fail" and "The panel reply check is on. At the start of this run it was off" in res["panel-replies"].summary and bool(ctx.state.get("link_failed"))
        and 0xD5 not in sent_ and 0xFF not in sent_ and res["all-on-off"].status == "not_run",
        f"{res['panel-replies'].summary} / {res['all-on-off'].summary}",
    )

    def start_wrong_and_ten():
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 1:
                p[2] = 10
                put32_(p, 4, 100)
                put32_(p, 8, 80)

        return patch

    res, link, ctx = display_run(["panel-replies"], patches={0xD4: start_wrong_and_ten()}, simulated=False)
    check(
        "on a real port: a first reading whose sums are wrong still says that it was for 10 positions: 20 later is a fault of the run, nothing cleared",
        res["panel-replies"].status == "fail" and "At the start of this run they were for 10" in res["panel-replies"].summary and bool(ctx.state.get("link_failed")) and 0xD5 not in [f[0] for f in link.sent],
        res["panel-replies"].summary,
    )

    def good_count_wraps():  # the count of good replies wraps to 0 during the run; 20 replies from empty positions keep "checked" above 0
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            put32_(p, 36, 20)
            put32_(p, 8, 2**32 - 10 if len(seen) == 1 else 0)
            put32_(p, 4, 10 if len(seen) == 1 else 20)

        return patch

    res, _, _ = run_patched(cat, patches={0xD4: good_count_wraps()})
    check(
        "the count of good replies wraps to 0 during the run, which saw 10 good ones: not 'not one good' (FAIL for the frames, which are somebody else's)",
        res["panel-replies"].status == "fail" and "not one good" not in res["panel-replies"].summary and "The controller checked 10 replies during this run" in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )

    def old_and_all_bad(p: bytearray) -> None:  # there from the start: 2 replies checked, both missing, on position 7
        put32_(p, 4, 2)
        put32_(p, 8, 0)
        put32_(p, 16, 2)
        p[69 + 12 : 71 + 12] = (2).to_bytes(2, "little")

    res, _, _ = run_patched(cat, patches={0xD4: old_and_all_bad})
    s_ = res["panel-replies"].summary
    check(
        "an old count with not one good reply: CHECK, and the panel and its count are still named",
        res["panel-replies"].status == "check" and "and not one good." in s_ and "Bad replies on panel: 7." in s_ and "Counts: panel 7: 2." in s_,
        s_,
    )

    PatchLink.not_sent = {0xD5}
    try:
        res, link, _ = display_run(["panel-replies"], patches={0xD4: bad_on([7])})
    finally:
        PatchLink.not_sent = set()
    s_ = res["panel-replies"].summary
    check(
        "a clear that never left this computer: the result does not say that the script sent a clear or cleared a count, and no test frame is shown",
        res["panel-replies"].status == "fail" and "not sent" in s_ and "sent a clear" not in s_ and "script cleared" not in s_ and 0xFF not in [f[0] for f in link.sent],
        s_,
    )

    # ── the cases the sixth review found ──
    res, link, ctx = display_run(["panel-replies"], patches={0x9B: supply_not_good})
    s_ = res["panel-replies"].summary
    check(
        "with --display and a supply that is not good: no test frame, so clean counters are CHECK, not PASS or NOT RUN, and the run is no record",
        res["panel-replies"].status == "check" and "The script showed no test frame" in s_ and "These are the counters as they are, not the replies of a test frame." in s_
        and 0xD5 not in [f[0] for f in link.sent] and "(panel-replies)" in str(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        s_,
    )

    def two_billion(p: bytearray) -> None:
        put32_(p, 4, 2 * 10**9)
        put32_(p, 8, 2 * 10**9)

    res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0xD4: reading(3, two_billion)}, simulated=False)
    check(
        "on a real port: two billion replies after a test frame of 4 s are not the counters that the script cleared: FAIL, a fault of the run",
        res["panel-replies"].status == "fail" and "cannot check that many" in res["panel-replies"].summary and bool(ctx.state.get("link_failed")) and res["all-on-off"].status == "not_run",
        res["panel-replies"].summary,
    )

    res, _, _ = display_run(["panel-replies"], patches={0x9B: supply_not_good, 0xD4: reading(3, bad_on([7]))}, raw={0xD4: once(refuse("Busy (test)"))})
    s_ = res["panel-replies"].summary
    check(
        "no reading from the start, a clean reading before a test frame that could not be shown, then 2 bad replies on panel 7: they came during this run, FAIL",
        res["panel-replies"].status == "fail" and "Bad replies on panel: 7." in s_ and "after the script's reading before the test frame" in s_,
        s_,
    )

    def good_count_wraps_before_the_frame():
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) <= 2:
                put32_(p, 36, 20)
                put32_(p, 8, 2**32 - 10 if len(seen) == 1 else 0)
                put32_(p, 4, 10 if len(seen) == 1 else 20)

        return patch

    res, _, _ = display_run(["panel-replies"], patches={0xD4: good_count_wraps_before_the_frame()})
    check(
        "with --display: the count of good replies wraps to 0 before the clear, in a run that saw 10 good ones: not 'not one good' (FAIL for the frames, which are somebody else's; nothing cleared)",
        res["panel-replies"].status == "fail" and "not one good" not in res["panel-replies"].summary and "The controller checked 10 replies during this run, before the test frame" in res["panel-replies"].summary
        and "cleared nothing" in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )

    def old_then_frame_unaccounted():  # 2 old bad replies on position 7; after the test frame 60 replies that no counter accounts for
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) <= 2:
                bad_on([7])(p)
            else:
                put32_(p, 4, int.from_bytes(p[4:8], "little") + 60)

        return patch

    res, _, _ = display_run(["panel-replies"], patches={0xD4: old_then_frame_unaccounted()})
    s_ = res["panel-replies"].summary
    check(
        "with the test frame: an old count, and sums that are wrong after the frame: CHECK, and the result does not say that the frame or the run was clean",
        res["panel-replies"].status == "check" and "The counters do not add up" in s_ and "Bad replies on panel: 7." in s_ and "no bad reply from a panel" not in s_ and "No bad reply from a panel came" not in s_,
        s_,
    )

    def nth_raw(n: int, fn):
        seen = []

        def raw_(reply: bytes) -> bytes:
            seen.append(1)
            return fn(reply) if len(seen) == n else reply

        return raw_

    res, link, ctx = display_run(["panel-replies"], raw={0xD4: nth_raw(2, refuse("Busy (test)"))})
    s_ = res["panel-replies"].summary
    check(
        "with --display: the reading before the test frame is refused, so no test frame is shown: CHECK, not PASS or NOT RUN, and the run is no record",
        res["panel-replies"].status == "check" and "The script showed no test frame: The controller refused the reading of the counters before it. These are the counters as they are" in s_
        and 0xD5 not in [f[0] for f in link.sent] and "(panel-replies)" in str(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        s_,
    )

    def old_then_unaccounted():  # 2 old bad replies on position 7; at the last reading 50 more checked and only 10 more good
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            bad_on([7])(p)
            if len(seen) > 1:
                put32_(p, 4, int.from_bytes(p[4:8], "little") + 50)
                put32_(p, 8, int.from_bytes(p[8:12], "little") + 10)

        return patch

    res, _, _ = run_patched(cat, patches={0xD4: old_then_unaccounted()})
    s_ = res["panel-replies"].summary
    check(
        "an old count, and a last reading whose sums are wrong: CHECK, and the script does not say that no bad reply came during the run",
        res["panel-replies"].status == "check" and "Bad replies on panel: 7." in s_ and "The counters do not add up" in s_ and "cannot say what came during this run" in s_ and "No bad reply from a panel came" not in s_,
        s_,
    )

    def wraps_to_zero():
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            put32_(p, 4, 2**32 - 16 if len(seen) == 1 else 0)
            put32_(p, 8, 2**32 - 16 if len(seen) == 1 else 0)

        return patch

    res, _, _ = run_patched(cat, patches={0xD4: wraps_to_zero()})
    check(
        "counters that wrap to exactly 0 during the run: the 16 replies of the run are counted (and are somebody else's frames: FAIL), not 'no reply has been checked'",
        res["panel-replies"].status == "fail" and "The controller checked 16 replies during this run" in res["panel-replies"].summary and "No reply has been checked" not in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )

    def pixel_and_stored(p: bytearray) -> None:
        bad_on([7])(p)
        put32_(p, 32, 3)  # 3 bad replies after a frame from panel memory: no panel is named for them
        put32_(p, 4, int.from_bytes(p[4:8], "little") + 3)

    res, _, _ = display_run(["panel-replies"], patches={0xD4: first_readings(2, pixel_and_stored)}, raw={0xFF: refuse("Not now (test)")})
    s_ = res["panel-replies"].summary
    check(
        "what the script cleared: 2 bad replies on position 7 and 3 after frames from panel memory are told apart (no position is named for the 3)",
        res["panel-replies"].status == "fail" and "held 2 bad replies since start-up or the last clear, on position: 7, and 3 bad replies after a frame from panel memory." in s_,
        s_,
    )
    res, _, _ = display_run(["panel-replies"], patches={0xD4: first_readings(2, bad_on([7]))}, raw={0xD5: refuse("Busy (test)")})
    s_ = res["panel-replies"].summary
    check(
        "the controller refuses the clear: FAIL for that, and the result does not say that the script cleared anything",
        res["panel-replies"].status == "fail" and "refused to clear" in s_ and "script cleared" not in s_ and not [d for d in res["panel-replies"].details if "cleared" in d[0]],
        f"{s_} {res['panel-replies'].details}",
    )
    res, _, _ = display_run(["panel-replies"], patches={0xD4: first_readings(2, bad_on([7]))}, dead={0xFF})
    s_ = res["panel-replies"].summary
    check(
        "the reply to the test frame is lost after the script cleared an old count: the failed result still says what was cleared",
        res["panel-replies"].status == "fail" and "The counters that the script cleared held 2 bad replies" in s_ and "on position: 7." in s_,
        s_,
    )

    # What two readings differ by.
    def counts(checked=0, match=0, none=0, per=(0, 0, 0), panels=3, unchecked=0):
        return {"panels": panels, "checked": checked, "match": match, "absent": 0, "empty": 0, "none": none, "mismatch": 0, "psram_empty": 0, "psram_none": 0, "psram_mismatch": 0, "unchecked": unchecked, "bad_per_panel": list(per)}

    d, why = checks._replies_since(counts(100, 98, 2, (2, 0, 0)), counts(150, 147, 3, (2, 1, 0)), 1000)
    check("what the counters gained between two readings: 50 checked, 49 good, 1 bad, on panel 2", why == "" and (d["checked"], d["match"], d["none"], d["bad_per_panel"], d["at_limit"]) == (50, 49, 1, [0, 1, 0], []), str(d))
    check("a counter that went down between two readings was set back", checks._replies_since(counts(100, 98, 2, (2, 0, 0)), counts(10, 10), 1000) == (None, "set back"))
    check("counters that went down to a clean state were set back too", checks._replies_since(counts(1102, 1100, 2, (2, 0, 0)), counts(20, 20), 10**6) == (None, "set back"))
    check("a count per panel that went down: set back (it stops at 65535 and never wraps)", checks._replies_since(counts(100, 98, 2, (2, 0, 0)), counts(100, 98, 2, (0, 2, 0)), 1000) == (None, "set back"))
    check("a counter that gained more than the controller can check in the time was set back", checks._replies_since(counts(100, 100), counts(5000, 5000), 1000) == (None, "set back"))
    check("the counter of unchecked replies that went down while the others grew: set back", checks._replies_since(counts(100, 100, unchecked=20), counts(120, 120, unchecked=0), 1000) == (None, "set back"))
    check("readings for another number of positions do not continue each other", checks._replies_since(counts(panels=3), counts(panels=2), 1000) == (None, "positions"))
    d, why = checks._replies_since(counts(2**32 - 10, 2**32 - 12, 2, (2, 0, 0)), counts(30, 28, 2, (2, 0, 0)), 1000)
    check("32-bit counters that wrapped between two readings: 40 checked, 40 good, no bad reply gained", why == "" and (d["checked"], d["match"], checks._bad_count(d), d["bad_per_panel"]) == (40, 40, 0, [0, 0, 0]), str(d))
    d, why = checks._replies_since(counts(100, 0, 100, (65000, 0, 0)), counts(1100, 0, 1100, (65535, 0, 0)), 10**6)
    check("a count per panel that reached its limit between two readings is marked: what it gained is a lower bound", d["at_limit"] == [1] and d["bad_per_panel"][0] == 535, str(d))
    d, why = checks._replies_since(counts(100, 0, 100, (65535, 0, 0)), counts(100, 0, 100, (65535, 0, 0)), 1000)
    check("a count per panel that was at its limit before and gained nothing is not marked", d["at_limit"] == [] and checks._bad_count(d) == 0, str(d))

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
    res, _, ctx = run_patched(cat, sim_options={"uniform": True, "rows": 4})
    check(
        "a full arena (4 rows of a build of 4): Arena shape passes, and the run judges against every row",
        res["active-rows"].status == "pass" and "panels answer in every row" in res["active-rows"].summary and ctx.state["shape"]["fitted"] == 4 and ctx.state["shape"]["named"] is None,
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
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "buildRows": 2}, answers={**ANSWERS, "rows": 4})  # on the line: the row record says that the build drives 2 rows at most
    check(
        "the tester names more rows than the firmware build has: fail, and no setting is advised that the controller would refuse",
        res["active-rows"].status == "fail" and "You named 4 rows, and this firmware build drives at most 2" in res["active-rows"].summary and "Set the controller" not in res["active-rows"].summary,
        res["active-rows"].summary,
    )
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "rows": 2}, answers={**ANSWERS, "rows": 4})
    check(
        "the tester names 4 rows, the controller is set to 2 of a build of 4: fail, with the setting to change",
        res["active-rows"].status == "fail" and "You named 4 rows, and the controller drives 2 (the firmware build can drive 4)" in res["active-rows"].summary and "Set the controller to drive 4 rows" in res["active-rows"].summary,
        res["active-rows"].summary,
    )
    res, _, ctx = run_patched(cat, sim_options={"uniform": True, "rows": 2})
    check(
        "a controller set to 2 rows of a build of 4, all 20 answer: PASS, with a note that rows beyond the setting are not scanned",
        res["active-rows"].status == "pass" and ctx.state["active_rows"]["stored"] and any("A row beyond those is not scanned" in n and "can drive 4 rows" in n for n in res["active-rows"].notes),
        f"{res['active-rows'].summary} {res['active-rows'].notes}",
    )
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "rows": 4})
    check("a controller that drives every row of its build gets no such note", res["active-rows"].status == "pass" and not res["active-rows"].notes, str(res["active-rows"].notes))
    res, _, _ = run_patched(cat, sim_options={"uniform": True, "rows": 3, "absent": list(range(21, 31))})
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

    res, _, ctx = run_patched(cat, sim_options=bench)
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
    res, _, ctx = run_patched(cat, sim_options={**bench, "absent": [5] + list(range(21, 41))})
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
    res, _, ctx = run_patched(cat, sim_options=bench, patches={0xD1: set_byte(2, 0)})
    rec_ = report.hardware_record(meta_, ctx.state)
    check(
        "a scan that is not valid: no fitted rows or positions in the record, and every empty position is listed as missing",
        (rec_["rows_fitted"], rec_["positions_fitted"], rec_["rows_with_panels"]) == (None, None, None) and rec_["panels_missing"] == list(range(21, 41)) and rec_["positions_beyond_fitted_rows"] == [],
        str({k: rec_.get(k) for k in ("rows_fitted", "positions_fitted", "panels_missing")}),
    )

    def invalid_after_sweep(p: bytearray, link_) -> None:
        if bytes([0xD0, 2]) in link_.sent:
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

    # ── the last reading of the reply counters, at the end of the run (panel-replies-end) ──
    END = "panel-replies-end"

    def from_reading_(n: int, fn):  # the change is there from the n-th reading of the counters on
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) >= n:
                fn(p)

        return patch

    def zeroed(p: bytearray) -> None:  # as after a clear by another program
        for at in range(4, 44, 4):
            put32_(p, at, 0)
        p[69:] = bytes(len(p) - 69)

    # With --display the counters are read 4 times: at the start, before the test frame, after it, at the end.
    res, link, ctx = display_run(["panel-replies", "all-on-off", "health", END])
    s_ = res[END].summary
    last_d4 = max(i for i, f in enumerate(link.sent) if f[0] == 0xD4)
    check(
        "the last reading runs after every other check but the two last ones (here: Controller health), and after the last display command",
        list(res)[-2:] == [END, "health"] and last_d4 > max(i for i, f in enumerate(link.sent) if f[0] == 0xFF) and sum(1 for f in link.sent if f[0] == 0xD4) == 4,
        f"{list(res)[-3:]}",
    )
    check(
        "a clean run with display checks: the replies after the test frame are counted and pass",
        res[END].status == "pass" and "after the test frame of Panel reply errors" in s_ and "none bad" in s_ and res["panel-replies"].status == "pass" and dict(res[END].details)["Display commands that the controller accepted in that time"].split()[0] != "0",
        s_,
    )

    res, link, ctx = display_run(["panel-replies", "all-on-off", END], patches={0xD4: from_reading_(4, bad_on([7]))})
    s_ = res[END].summary
    check(
        "2 bad replies on panel 7 that come after the test frame: Panel reply errors passes, the last reading fails and names the panel, and the run is no record",
        res["panel-replies"].status == "pass" and res[END].status == "fail" and "Bad replies on panel: 7." in s_ and "Counts: panel 7: 2." in s_ and "after the test frame of Panel reply errors" in s_
        and "They came during this run." in s_ and bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET) == "a check of this run failed",
        s_,
    )

    res, link, ctx = display_run(["panel-replies", "all-on-off", END, "health"], patches={0xD4: from_reading_(4, zeroed)}, simulated=False)
    s_ = res[END].summary
    check(
        "on a real port: counters that are lower at the end than after the test frame were cleared by another program: FAIL, a fault of the run, and nothing more is sent",
        res[END].status == "fail" and "lower than after the test frame" in s_ and bool(ctx.state.get("link_failed")) and res["health"].status == "not_run" and link.sent[-1][0] == 0xD4,
        f"{s_} / {res['health'].summary}",
    )

    def check_off_at_the_end(p: bytearray) -> None:
        p[1] &= ~0x01

    res, link, ctx = display_run(["panel-replies", END], patches={0xD4: from_reading_(4, check_off_at_the_end)}, simulated=False)
    s_ = res[END].summary
    check(
        "the reply check is off at the end, and the script had switched it on: FAIL, a fault of the run",
        res[END].status == "fail" and "The panel reply check is off. After the test frame it was on" in s_ and bool(ctx.state.get("link_failed")),
        s_,
    )

    def frozen_after_the_frame():  # the counters stand still after the test frame, while the script shows displays
        seen, kept = [], []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 3:
                kept.append(bytes(p))
            elif len(seen) > 3:
                p[:] = kept[0]

        return patch

    res, link, ctx = display_run(["panel-replies", "all-on-off", END], patches={0xD4: frozen_after_the_frame()})
    s_ = res[END].summary
    check(
        "displays were shown after the test frame and the controller checked no reply: CHECK, and the run is no record",
        res[END].status == "check" and "checked no reply in that time" in s_ and "(panel-replies-end)" in str(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        s_,
    )

    def sums_wrong_at_the_end(p: bytearray) -> None:
        put32_(p, 4, int.from_bytes(p[4:8], "little") + 60)  # 60 checked replies that no counter accounts for

    res, _, _ = display_run(["panel-replies", "all-on-off", END], patches={0xD4: from_reading_(4, sums_wrong_at_the_end)})
    check(
        "counters that do not add up at the end: CHECK, not PASS",
        res[END].status == "check" and "The counters do not add up" in res[END].summary and "cannot say what came after the test frame" in res[END].summary,
        res[END].summary,
    )

    res, _, ctx = display_run(["panel-replies", "all-on-off", END], raw={0xD4: nth_raw(4, refuse("Busy (test)"))})
    check(
        "the controller refuses the last reading: FAIL, and the text does not claim a record that does not decode only",
        res[END].status == "fail" and "refused the reading of the reply counters at the end of the run" in res[END].summary,
        res[END].summary,
    )

    # Without --display the counters are read 3 times: at the start, in Panel reply errors, at the end.
    res, link, ctx = display_run(["panel-replies", END], answers={**DISPLAY_ANSWERS, "display": False})
    check(
        "without --display nothing is shown after Panel reply errors: the last reading is NOT RUN, says why, and sends no clear",
        res[END].status == "not_run" and "With --display the display checks run in that time" in res[END].summary and 0xD5 not in [f[0] for f in link.sent] and sum(1 for f in link.sent if f[0] == 0xD4) == 3
        and "panel-replies-end" not in str(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        res[END].summary,
    )

    res, link, ctx = display_run(["panel-replies", END], patches={0xD4: bad_on([7])}, answers={**DISPLAY_ANSWERS, "display": False})
    check(
        "an old count on panel 7 and nothing new: Panel reply errors is CHECK for it, and the last reading does not report it a second time",
        res["panel-replies"].status == "check" and "The count is old" in res["panel-replies"].summary and res[END].status == "not_run" and "panel: 7" not in res[END].summary
        and ("In all, since start-up or the last clear: bad replies", "2") in res[END].details,
        f"{res['panel-replies'].summary} / {res[END].summary}",
    )

    res, link, ctx = display_run(["panel-replies", END], patches={0xD4: from_reading_(3, bad_on([7]))}, answers={**DISPLAY_ANSWERS, "display": False})
    s_ = res[END].summary
    check(
        "without --display: 2 bad replies on panel 7 that come after Panel reply errors read the counters: the last reading fails",
        res["panel-replies"].status == "not_run" and res[END].status == "fail" and "Bad replies on panel: 7." in s_ and "after the last reading of the counters in Panel reply errors" in s_,
        s_,
    )

    def old_count_gone_at_the_end():  # 2 bad replies on panel 7 at the first two readings, none at the last
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) <= 2:
                bad_on([7])(p)

        return patch

    res, link, ctx = display_run(["panel-replies", END, "health"], patches={0xD4: old_count_gone_at_the_end()}, answers={**DISPLAY_ANSWERS, "display": False}, simulated=False)
    s_ = res[END].summary
    check(
        "on a real port, without --display: counters that are lower at the end than before: FAIL, a fault of the run",
        res[END].status == "fail" and "lower than at the start of this run" in s_ and bool(ctx.state.get("link_failed")) and res["health"].status == "not_run",
        s_,
    )

    # The empty positions of the bench (rows 3 and 4): a missing reply from one of them after the controller's scan is not excused.
    res, _, ctx = run_patched(cat, sim_options=bench, patches={0xD4: from_reading_(3, bad_on([25]))}, answers=two_rows)
    s_ = res[END].summary
    check(
        "missing replies from an empty position that come after Panel reply errors: FAIL, the exemption for empty positions does not hold at the end of the run",
        res[END].status == "fail" and "Once it has scanned its panels" in s_ and res["panel-replies"].status != "fail",
        f"{res['panel-replies'].status}: {s_}",
    )

    # ── the cases the review of the last reading found ──
    def sixty_good(p: bytearray) -> None:
        put32_(p, 4, int.from_bytes(p[4:8], "little") + 60)
        put32_(p, 8, int.from_bytes(p[8:12], "little") + 60)

    no_light = {**DISPLAY_ANSWERS, "display": False}
    res, link, ctx = display_run(["panel-replies", END, "health"], patches={0xD4: from_reading_(3, sixty_good)}, answers=no_light, simulated=False)
    s_ = res[END].summary
    check(
        "on a real port, without --display: 60 good replies that were checked while the script showed nothing are somebody else's frames: FAIL, the arena is in use, and the run is no record",
        res[END].status == "fail" and "the script has shown nothing in this run and sent no Stop" in s_ and "another program is using this arena" in s_ and "frames are being sent" in (ctx.state.get("link_failed") or "")
        and res["health"].status == "not_run" and link.sent[-1][0] == 0xD4 and bool(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        s_,
    )

    res, link, ctx = display_run(["panel-replies", END, "health"], patches={0xD4: from_reading_(3, bad_on([7]))}, answers=no_light, simulated=False)
    s_ = res[END].summary
    check(
        "on a real port, without --display: the same with 2 bad replies among them: the panel is named AND the arena is in use, so nothing more is sent (whatever the replies were)",
        res[END].status == "fail" and "Bad replies on panel: 7." in s_ and "another program is using this arena" in s_ and "frames are being sent" in (ctx.state.get("link_failed") or "")
        and res["health"].status == "not_run" and link.sent[-1][0] == 0xD4,
        s_,
    )

    res, link, ctx = display_run(["panel-replies", END, "health"], patches={0xD4: from_reading_(2, sixty_good)}, answers=no_light, simulated=False)
    s_ = res["panel-replies"].summary
    check(
        "on a real port, without --display: 60 good replies between the start and Panel reply errors, and none after: Panel reply errors fails for somebody else's frames, the run ends, and it is no record",
        res["panel-replies"].status == "fail" and "The controller checked 60 replies during this run" in s_ and "another program is using this arena" in s_ and "frames are being sent" in (ctx.state.get("link_failed") or "")
        and res[END].status == "not_run" and res["health"].status == "not_run" and bool(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        f"{s_} / {res[END].summary}",
    )

    def twenty_unjudged(p: bytearray) -> None:
        put32_(p, 40, int.from_bytes(p[40:44], "little") + 20)

    res, link, ctx = display_run(["panel-replies", END], patches={0xD4: from_reading_(3, twenty_unjudged)}, answers=no_light, simulated=False)
    s_ = res[END].summary
    check(
        "on a real port, without --display: 20 replies that the controller counted and did not judge are frames too: FAIL, the arena is in use",
        res[END].status == "fail" and "left 20 more unjudged" in s_ and "another program is using this arena" in s_ and bool(ctx.state.get("link_failed")),
        s_,
    )

    res, link, ctx = display_run(["panel-replies", "all-on-off", END], patches={0x9B: supply_not_good, 0xD4: from_reading_(4, sixty_good)}, simulated=False)
    s_ = res[END].summary
    check(
        "on a real port, with --display and a supply that is not good (so the script showed nothing): 60 good replies at the end are somebody else's frames, whatever was allowed",
        not {0xFF, 0x32, 0x08, 0x30, 0x00} & {f[0] for f in link.sent} and res[END].status == "fail" and "another program is using this arena" in s_ and bool(ctx.state.get("link_failed")),
        f"{res['panel-replies'].summary} / {s_}",
    )

    def forty_from_empty_positions(p: bytearray) -> None:  # 40 replies, all from positions known to be empty: checked, and not one good
        put32_(p, 4, 40)
        put32_(p, 8, 0)
        put32_(p, 36, 40)

    def only_those_after_the_frame():
        seen, kept = [], []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) == 3:
                kept.append(bytes(p))
            elif len(seen) > 3:
                p[:] = kept[0]
                put32_(p, 4, int.from_bytes(p[4:8], "little") + 40)
                put32_(p, 36, int.from_bytes(p[36:40], "little") + 40)

        return patch

    res, link, ctx = display_run(["panel-replies", "all-on-off", END], patches={0xD4: only_those_after_the_frame()})
    check(
        "the script's own displays after the test frame, and 40 replies that are all from empty positions: checked and not one good, FAIL",
        res[END].status == "fail" and "40 replies checked after the test frame of Panel reply errors" in res[END].summary and "not one good" in res[END].summary,
        res[END].summary,
    )

    def check_off(p: bytearray) -> None:
        p[1] &= ~0x01

    def off_and_growing(n: int, grow):  # the reply check reads off at every reading; from the n-th on the counters hold more
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            check_off(p)
            if len(seen) >= n:
                grow(p)

        return patch

    res, link, ctx = display_run(["panel-replies", END, "health"], patches={0xD4: off_and_growing(3, sixty_good)}, answers=no_light, simulated=False)
    s_ = res[END].summary
    check(
        "on a real port: the reply check reads off at both readings and the counters grew by 60 in between: FAIL, a fault of the run (it counts nothing while it is off), not NOT RUN",
        res["panel-replies"].status == "check" and res[END].status == "fail" and "The reply check is off at this reading and at the one before" in s_ and "60 replies checked" in s_
        and bool(ctx.state.get("link_failed")) and res["health"].status == "not_run",
        s_,
    )
    res, link, ctx = display_run(["panel-replies", "all-on-off", END], patches={0xD4: off_and_growing(2, twenty_unjudged)}, simulated=False)
    s_ = res["panel-replies"].summary
    check(
        "on a real port, with --display: the check reads off and 20 unjudged replies were counted before Panel reply errors: FAIL there, the run ends, and no light is shown",
        res["panel-replies"].status == "fail" and ("another program" in s_) and bool(ctx.state.get("link_failed")) and not {0xD5, 0xFF} & {f[0] for f in link.sent} and res["all-on-off"].status == "not_run",
        s_,
    )
    res, link, ctx = display_run(["panel-replies", END], patches={0xD4: check_off}, answers=no_light)
    check(
        "the reply check reads off and nothing grew: as before, CHECK in Panel reply errors and NOT RUN at the end",
        res["panel-replies"].status == "check" and "switched off" in res["panel-replies"].summary and res[END].status == "not_run" and "switched off" in res[END].summary and not ctx.state.get("link_failed"),
        f"{res['panel-replies'].summary} / {res[END].summary}",
    )

    def old_on_7_then_new_on_9():  # 2 bad replies on panel 7 before the run; 2 on panel 9 after the test frame
        seen = []

        def patch(p: bytearray) -> None:
            seen.append(1)
            if len(seen) <= 2:
                bad_on([7])(p)
            elif len(seen) >= 4:
                bad_on([9])(p)

        return patch

    res, link, ctx = display_run(["panel-replies", "all-on-off", END], patches={0xD4: old_on_7_then_new_on_9()})
    s_ = res["panel-replies"].summary
    check(
        "an old count on panel 7 and a new one on panel 9 after the test frame: Panel reply errors speaks only for the time up to its test frame, and the last reading fails for panel 9",
        res["panel-replies"].status == "check" and "up to the end of the test frame" in s_ and "during this run: the count is old" not in s_ and res[END].status == "fail" and "Bad replies on panel: 9." in res[END].summary,
        f"{s_} / {res[END].summary}",
    )

    res, link, ctx = display_run(["panel-replies", END], patches={0xD4: from_reading_(4, sixty_good)})
    s_ = res[END].summary
    check(
        "with --display and no display command after the test frame: 60 good replies are not a PASS: CHECK, and the run is no record",
        res[END].status == "check" and "accepted no display command of the script in that time (0 sent)" in s_ and not ctx.state.get("link_failed") and "(panel-replies-end)" in str(bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET)),
        s_,
    )

    res, link, ctx = display_run(["panel-replies", END], patches={0xD4: from_reading_(4, sums_wrong_at_the_end)})
    check(
        "60 checked replies at the end that no counter accounts for, and no good one: CHECK for the sums, not FAIL 'not one good'",
        res[END].status == "check" and "The counters do not add up" in res[END].summary and "not one good" not in res[END].summary,
        res[END].summary,
    )

    res, link, ctx = display_run(["panel-replies", "all-on-off", END, "health"], patches={0xD4: reading(3, sums_wrong_at_the_end)}, simulated=False)
    s_ = res[END].summary
    check(
        "the reading after the test frame does not add up, and the last one does: no impossible count and no false 'set back'; the last reading is judged from the script's clear on",
        res["panel-replies"].status == "check" and res[END].status == "pass" and "after the script cleared the counters in Panel reply errors" in s_
        and not ctx.state.get("link_failed") and res["health"].status == "pass"
        and int(dict(res[END].details)["Good"]) <= int(s_.split()[0]),
        f"{res['panel-replies'].summary} / {s_}",
    )

    res, link, ctx = display_run(["panel-replies", END, "health"], patches={0xD4: reading(2, sums_wrong_at_the_end)}, answers=no_light, simulated=False)
    s_ = res[END].summary
    check(
        "without --display: the reading of Panel reply errors does not add up, and the last one does: compared with the reading from the start, no false 'set back'",
        res[END].status == "not_run" and "after the reading at the start of this run" in s_ and not ctx.state.get("link_failed") and res["health"].status == "pass",
        f"{res['panel-replies'].summary} / {s_}",
    )

    res, link, ctx = display_run(["panel-replies", "range-refused", END])
    accepted, _, sent_n = dict(res[END].details)["Display commands that the controller accepted in that time"].partition(" of ")
    check(
        "a display command that the controller refused (Range limits sends two on purpose) is not counted as a display that was shown",
        res["range-refused"].status == "pass" and int(accepted) < int(sent_n.split()[0]) and int(accepted) >= 1 and res[END].status == "pass",
        f"{accepted} of {sent_n}: {res[END].summary}",
    )

    # The script's clear took effect and Panel reply errors took no reading after it: the last reading continues the answer to the clear.
    res, link, ctx = display_run(["panel-replies", "all-on-off", END], raw={0xFF: once(refuse("Busy (test)"))})
    s_ = res[END].summary
    check(
        "the test frame is refused after the clear: the last reading counts from the script's clear on",
        res["panel-replies"].status == "fail" and "refused the test frame" in res["panel-replies"].summary and res[END].status == "pass" and "after the script cleared the counters in Panel reply errors" in s_
        and int(s_.split()[0]) > 0,
        f"{res['panel-replies'].summary} / {s_}",
    )

    res, link, ctx = display_run(["panel-replies", END], patches={0xD5: ack_check_off})
    s_ = res[END].summary
    check(
        "the answer to the script's clear does not fit what was asked: it is not known whether the counters were cleared, so the last reading is CHECK and compares nothing",
        res[END].status == "check" and "does not know whether it took effect" in s_ and "lower than" not in s_,
        f"{res['panel-replies'].summary} / {s_}",
    )


@section(65)
def review_cases_card() -> None:
    # ── Test patterns on the card ──
    # These cases are about the check of the test patterns alone: the other checks that read the
    # card (the card as a whole, old files, the read-back) have their own cases further down.
    print("== review cases: the test patterns on the card, the Qwiic jack")
    tp_cat = copy.deepcopy(cat)
    for c in tp_cat["checks"]:
        c["built"] = c["built"] and c["id"] not in ("sd-card", "old-patterns", "sd-readback")
    def card(res_):
        return res_["sd-demo-patterns"]

    def rows_of(res_) -> dict:
        return {r[0]: r[3] for r in card(res_).table["rows"]}

    res, link, ctx = run_patched(tp_cat)
    tp = ctx.state.get("test_patterns") or {}
    check(
        "the simulated card holds the test patterns: PASS, every file equal, and the run remembers where each one is",
        card(res).status == "pass" and "All 9 test patterns are on the card, byte for byte" in card(res).summary and set(rows_of(res).values()) == {"equal, byte for byte"} and tp.get("complete") is True and tp.get("range") == 3 and sorted(tp["on_card"].values()) == list(range(DEMO_FILES + 1, CARD_FILES + 1)),
        f"{card(res).summary} {tp}",
    )
    check("the other files on the card are listed and not judged", any(k == "Other files on the card" and v.startswith(f"{DEMO_FILES}: ") for k, v in card(res).details), str(card(res).details))
    blocks = [f for f in link.sent if f[0] == 0x8C]
    want_bytes = sum(len(b) for b in checks._pattern_set(ctx)[2].values())
    spans: dict[int, list] = {}
    for f in blocks:
        if blen(f):
            spans.setdefault(int.from_bytes(f[1:3], "little"), []).append((int.from_bytes(f[3:7], "little"), blen(f)))
    sizes_ = {tp["on_card"][n]: len(b) for n, b in checks._pattern_set(ctx)[2].items()}
    tiled = set(spans) == set(sizes_) and all(
        [o for o, _ in spans[i]] == [sum(n for _, n in spans[i][:k]) for k in range(len(spans[i]))] and sum(n for _, n in spans[i]) == sizes_[i] for i in spans
    )
    check(f"every byte of every test pattern was asked for exactly once, in order, in blocks of at most {BLOCK}", tiled and sum(blen(f) for f in blocks) == want_bytes and max(blen(f) for f in blocks) == BLOCK, f"{sum(blen(f) for f in blocks)} of {want_bytes}")
    heads = [int.from_bytes(f[1:3], "little") for f in blocks if blen(f) == 0]
    check("the list is one header per file, and the first file's header once more after the second count", heads == list(range(1, CARD_FILES + 1)) + [1] and [f[0] for f in link.sent if f[0] in (0x80,)] == [0x80, 0x80], str(heads))
    res, link, ctx = run_patched(tp_cat, sim_options={"uniform": True, "testPatterns": False})
    check(
        "a card without the test patterns: CHECK, each file is named, the tester is told how to load them, and no file is read",
        card(res).status == "check"
        and "9 of the 9 test patterns are not on the card" in card(res).summary
        and "bringup_09_panel_map.pat" in card(res).summary
        and "rig/bringup/patterns/10-10/card" in card(res).summary
        and "Load them with Arena Studio" in card(res).summary
        and "Delete" not in card(res).summary
        and ctx.state["test_patterns"]["complete"] is False
        and not [f for f in link.sent if f[0] == 0x8C and blen(f) > 0]  # the headers of the other files (the demo patterns), and no bytes
        and len([f for f in link.sent if f[0] == 0x8C]) == DEMO_FILES + 1,  # one per file, and the first one again to close the list
        card(res).summary,
    )
    res, _, ctx = run_patched(tp_cat, sim_options={"uniform": True, "patterns": False, "testPatterns": False})
    check("an empty card: CHECK, every test pattern is missing", card(res).status == "check" and "9 of the 9" in card(res).summary and ("Pattern files on the card", "0") in card(res).details, card(res).summary)
    res, _, _ = run_patched(tp_cat, sim_options={"uniform": True, "patterns": False})
    check("a card with only the test patterns passes, with no list of other files", card(res).status == "pass" and not any(k == "Other files on the card" for k, _ in card(res).details), card(res).summary)

    def other_byte(index: int, offset: int):
        def fn(p: bytearray) -> None:
            if int.from_bytes(p[10:12], "little") == index and int.from_bytes(p[4:8], "little") == offset:
                p[12 + 3] ^= 0x01

        return fn

    res, _, ctx = run_patched(tp_cat, patches={0x8C: other_byte(DEMO_FILES + 1, BLOCK)})
    check(
        "one changed bit in one file on the card: CHECK, that file is named with the byte, the others are equal",
        card(res).status == "check"
        and "1 file has the name of a test pattern and other content: bringup_01_bank0.pat." in card(res).summary
        and rows_of(res)["bringup_01_bank0.pat"] == f"other content from byte {BLOCK + 3}"
        and "Delete this file from the card in Arena Studio first" in card(res).summary
        and "stores a second copy under another name" in card(res).summary
        and list(rows_of(res).values()).count("equal, byte for byte") == 8
        and ctx.state["test_patterns"]["complete"] is False
        and "bringup_01_bank0.pat" not in ctx.state["test_patterns"]["on_card"],
        f"{card(res).summary} {rows_of(res)}",
    )

    def size_plus_one(p: bytearray) -> None:
        p[0:4] = (int.from_bytes(p[0:4], "little") + 1).to_bytes(4, "little")

    res, link, _ = run_patched(tp_cat, patches={0x8C: size_plus_one})
    check(
        "a file with the name of a test pattern and another size is not read: CHECK, 'another file of this name', and the advice is to delete it first",
        card(res).status == "check"
        and "9 files have the name of a test pattern and other content" in card(res).summary
        and all("another file of this name" in v for v in rows_of(res).values())
        and "Delete these files from the card in Arena Studio first" in card(res).summary
        and not [f for f in link.sent if f[0] == 0x8C and blen(f) > 0],
        card(res).summary,
    )

    def block_field(at: int, offset_from: int, value: int):
        def fn(p: bytearray) -> None:
            if int.from_bytes(p[4:8], "little") >= offset_from:
                p[at] = value

        return fn

    res, link, ctx = run_patched(tp_cat, patches={0x8C: block_field(8, BLOCK, 9)})
    def data_blocks(link_) -> list:
        return [f for f in link_.sent if f[0] == 0x8C and blen(f) > 0]

    check(
        "the card's generation changes while a file is read: FAIL, 'changed while they were read', the read stops, and the run is no longer whole",
        card(res).status == "fail" and "The files on the card changed while they were read" in card(res).summary and len(data_blocks(link)) == 2 and "files on the card changed" in ctx.state.get("link_failed", ""),
        f"{card(res).summary} / {ctx.state.get('link_failed')}",
    )

    def generation_of_file(index_from: int):  # from this file on the card is of another generation (the one after the firmware's)
        def fn(p: bytearray) -> None:
            if int.from_bytes(p[10:12], "little") >= index_from:
                p[8:10] = ((int.from_bytes(p[8:10], "little") + 1) & 0xFFFF).to_bytes(2, "little")

        return fn

    res, link, ctx = run_patched(tp_cat, patches={0x8C: generation_of_file(7)})
    check(
        "the generation differs between two files (not inside one): FAIL already while the card is listed, and no file is compared",
        card(res).status == "fail" and "The files on the card changed while they were read" in card(res).summary and not data_blocks(link) and ctx.state["test_patterns"]["complete"] is False and "files on the card changed" in ctx.state.get("link_failed", ""),
        card(res).summary,
    )

    def data_generation_of_file(index_from: int):
        def fn(p: bytearray) -> None:
            if len(p) > 12 and int.from_bytes(p[10:12], "little") >= index_from:
                p[8:10] = ((int.from_bytes(p[8:10], "little") + 1) & 0xFFFF).to_bytes(2, "little")

        return fn

    third = DEMO_FILES + 3  # the test patterns come after the demo patterns on the card
    res, link, ctx = run_patched(tp_cat, patches={0x8C: data_generation_of_file(third)})
    done_files = {int.from_bytes(f[1:3], "little") for f in data_blocks(link)}
    check(
        "the generation changes between two files that are read (after the first two test patterns were read whole): FAIL at the first block of the third, never PASS",
        card(res).status == "fail" and "The files on the card changed" in card(res).summary and done_files == {third - 2, third - 1, third} and len([f for f in data_blocks(link) if int.from_bytes(f[1:3], "little") == third]) == 1 and ctx.state["test_patterns"]["complete"] is False,
        f"{card(res).summary} {sorted(done_files)}",
    )

    def last_header_generation(p: bytearray, link_) -> None:
        if len([f for f in link_.sent if f[0] == 0x80]) >= 2:  # after the second count: the header that closes the list
            p[8:10] = (77).to_bytes(2, "little")

    res, link, ctx = run_patched(tp_cat, sim_options={"uniform": True, "testPatterns": False}, patches={0x8C: last_header_generation})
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

    res, link, ctx = run_patched(tp_cat, patches={0x8C: size_at(DEMO_FILES + 1, BLOCK)})
    odd = [t for t in ctx.trace if t["what"] == "pattern block" and t.get("error")]
    html_ = report.build_html({"rig": "r", "by": "b", "when": "w", "simulated": True, "link": "sim", "run": "x"}, cat, res, ctx.trace, ctx.state)
    check(
        "a block inside a file that reports another file size: FAIL, and that reply is in the trace whole with its reason, shown by itself in the report",
        card(res).status == "fail"
        and len(odd) == 1
        and "had 8144 when the card was listed" in odd[0]["error"]
        and "more bytes" not in odd[0]["rx"]
        and len(odd[0]["rx"].split()) == 2 + 12 + 8144 - BLOCK
        and not odd[0].get("many")
        and "had 8144 when the card was listed" in html_,
        f"{card(res).summary} {str(odd)[:200]}",
    )

    def count_then(n_first: int, later: int):
        def fn(p: bytearray, link_) -> None:
            if len([f for f in link_.sent if f[0] == 0x80]) > n_first:
                p[0:2] = later.to_bytes(2, "little")

        return fn

    res, link, ctx = run_patched(tp_cat, patches={0x80: count_then(1, 14)})
    check("the file count changes while the card is listed: FAIL, and no file is compared", card(res).status == "fail" and "The files on the card changed" in card(res).summary and not data_blocks(link), card(res).summary)

    def one_name(p: bytearray) -> None:
        p[:] = bytes([5]) + b"a.pat"

    res, link, ctx = run_patched(tp_cat, patches={0x82: one_name})
    check(
        "two files of one name on the card: FAIL, the list cannot be used, and the run is no longer whole",
        card(res).status == "fail" and "Two files on the card have the name a.pat (patterns 1 and 2)" in card(res).summary and not data_blocks(link) and "pattern name" in ctx.state.get("link_failed", ""),
        card(res).summary,
    )

    def name_with_tail(p: bytearray) -> None:
        p[0] -= 1  # the length says one character less than the reply holds

    res, link, ctx = run_patched(tp_cat, patches={0x82: name_with_tail})
    check(
        "a name reply whose length does not fit its bytes: FAIL, no file is called missing, and the run is no longer whole",
        card(res).status == "fail" and f"no usable name for pattern 1 of {CARD_FILES}" in card(res).summary and "not on the card" not in card(res).summary and "pattern name" in ctx.state.get("link_failed", ""),
        card(res).summary,
    )

    def no_name(p: bytearray) -> None:
        p[:] = bytes([0])

    res, link, ctx = run_patched(tp_cat, patches={0x82: no_name})
    check(
        "an accepted name reply with no name: FAIL, the list cannot be used, and no file is called missing",
        card(res).status == "fail" and f"no usable name for pattern 1 of {CARD_FILES}" in card(res).summary and "not on the card" not in card(res).summary and "pattern name" in ctx.state.get("link_failed", ""),
        card(res).summary,
    )

    def card_out(p: bytearray) -> None:
        p[1] &= 0xFE

    res, link, _ = run_patched(tp_cat, patches={0xCA: card_out})
    check(
        "the health record says no card is mounted: FAIL 'no SD card', and the tester is not told to load files",
        card(res).status == "fail" and "no SD card that it can read" in card(res).summary and "Load" not in card(res).summary and not [f for f in link.sent if f[0] in (0x80, 0x8C)],
        card(res).summary,
    )

    def refused_block(status: int, text: bytes, offset: int = BLOCK):
        def fn(fr: bytes) -> bytes:
            if int.from_bytes(fr[6:10], "little") != offset or len(fr) <= 14:
                return fr
            return bytes([0x8C, status]) + text

        return fn

    def real_run(raw=None, patches=None):
        """A run on a link that says it is a real port: after a fault nothing more is sent."""
        link_ = PatchLink(SimLink({"uniform": True}), patches=patches, raw=raw, simulated=False)
        try:
            ctx_ = checks.Context(link_, dict(ANSWERS))
            res_ = checks.run_checks(ctx_, tp_cat)
        finally:
            link_.close()
        return res_, link_, ctx_

    res, link, ctx = real_run(raw={0x8C: refused_block(10, b"Stop display first")})
    check(
        "a real port: the controller refuses a block because a display runs: the check is NOT RUN, the run stops, and no command is sent after it (no Qwiic scan)",
        card(res).status == "not_run" and "A display is running" in card(res).summary and link.sent[-1][0] == 0x8C and res["qwiic"].status == "not_run" and "display is running" in ctx.state.get("link_failed", ""),
        f"{card(res).summary} / last sent 0x{link.sent[-1][0]:02X} / {res['qwiic'].status}",
    )
    whole = [t for t in ctx.trace if t["what"] == "pattern block" and t.get("error")]
    check(
        "the refused block is in the trace whole, with what was wrong, and is not one of a run",
        len(whole) == 1 and whole[0]["error"] == "refused" and "more bytes" not in whole[0]["rx"] and whole[0]["rx"].startswith("8c 0a") and not whole[0].get("many"),
        str(whole)[:300],
    )
    html_ = report.build_html({"rig": "r", "by": "b", "when": "w", "simulated": False, "link": "port", "run": "x"}, cat, res, ctx.trace, ctx.state)
    check("the report shows the refused block by itself, with its reason", "! refused" in html_ and "8c 0a 53 74 6f 70" in html_, "")
    res, link, ctx = real_run(raw={0x8C: refused_block(1, b"SD transfer in progress")})
    check(
        "a real port: a block refused because a file transfer is going on: FAIL, the tester is told to close other programs, and no command is sent after it",
        card(res).status == "fail" and "A file transfer is going on, or the card changed" in card(res).summary and "refused to read a file it had listed" in ctx.state.get("link_failed", "") and "SD transfer in progress" in card(res).summary and link.sent[-1][0] == 0x8C and res["qwiic"].status == "not_run",
        card(res).summary,
    )

    def cut_block(fr: bytes) -> bytes:
        if int.from_bytes(fr[6:10], "little") != BLOCK or len(fr) <= 14:
            return fr
        return bytes([0x8C, 0]) + fr[2:7]  # accepted, and shorter than a block header

    res, link, ctx = real_run(raw={0x8C: cut_block})
    check(
        "a real port: an accepted block reply that is cut short: FAIL, and no command is sent after it",
        card(res).status == "fail" and "a block did not fit its request" in card(res).summary and link.sent[-1][0] == 0x8C and res["qwiic"].status == "not_run" and "does not decode" in ctx.state.get("link_failed", ""),
        f"{card(res).summary} / {ctx.state.get('link_failed')}",
    )
    def refused_name(fr: bytes, n=[0]) -> bytes:
        n[0] += 1
        return fr if n[0] < 3 else bytes([0x82, 1]) + b"Index out of range"

    res, link, ctx = real_run(raw={0x82: refused_name})
    check(
        "a real port: the controller refuses the name of a file it has just listed: FAIL, and no command is sent after it (no Qwiic scan)",
        card(res).status == "fail" and f"no usable name for pattern 3 of {CARD_FILES} (status 1: Index out of range)" in card(res).summary and link.sent[-1][0] == 0x82 and res["qwiic"].status == "not_run",
        f"{card(res).summary} / last sent 0x{link.sent[-1][0]:02X} / {res['qwiic'].status}",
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
        card(res).status == "fail" and "no SD card that it can read" in card(res).summary and not ctx.state.get("link_failed") and res["qwiic"].status == "pass" and 0xB0 in [f[0] for f in link.sent],
        f"{card(res).summary} / {res['qwiic'].status}",
    )
    real_limit = checks.CARD_READ_LIMIT_S
    try:
        checks.CARD_READ_LIMIT_S = -1.0
        res, link, _ = run_patched(tp_cat)
        check("a card read that takes longer than its limit ends: FAIL, with where it stopped", card(res).status == "fail" and "took longer than" in card(res).summary and len([f for f in link.sent if f[0] == 0x8C]) == 0, card(res).summary)
        checks.CARD_READ_LIMIT_S = 0.5

        names_seen = [0]

        def slow_name(p: bytearray) -> None:
            names_seen[0] += 1
            if names_seen[0] == 2:
                time.sleep(0.7)

        res, link, _ = run_patched(tp_cat, patches={0x82: slow_name})
        check(
            "the limit is watched during the listing too: a slow reply in the list ends the check at the next request",
            card(res).status == "fail" and "took longer than" in card(res).summary and f"pattern 3 of {CARD_FILES}" in card(res).summary and len([f for f in link.sent if f[0] == 0x82]) == 2,
            card(res).summary,
        )
    finally:
        checks.CARD_READ_LIMIT_S = real_limit
    res, link, ctx = run_patched(tp_cat, patches={0x8C: block_field(10, BLOCK, 7)})
    check(
        "a block that is for another file: FAIL, the link is no longer trusted, and the read stops",
        card(res).status == "fail" and "a block did not fit its request" in card(res).summary and "pattern block" in ctx.state.get("link_failed", "") and len(data_blocks(link)) == 2,
        f"{card(res).summary} / {ctx.state.get('link_failed')}",
    )

    def short_block(p: bytearray) -> None:
        if int.from_bytes(p[4:8], "little") == BLOCK:
            del p[-1]

    res, _, ctx = run_patched(tp_cat, patches={0x8C: short_block})
    check("a block one byte short of its request: FAIL, never taken for the file", card(res).status == "fail" and "a block did not fit its request" in card(res).summary, card(res).summary)
    res, _, _ = run_patched(tp_cat, dead={0x80})
    check("no answer to the pattern count fails the card check", card(res).status == "fail", card(res).summary)
    real_board_sets = dict(checks.PATTERN_SET_OF_BOARD)
    try:
        checks.PATTERN_SET_OF_BOARD[2] = "no-such-folder"
        res, link, _ = run_patched(tp_cat)
        check("a board whose pattern set is named and whose folder is missing: FAIL as a fault of the script, not 'no patterns for this board'", card(res).status == "fail" and "set.json is missing" in card(res).summary and "fault of the script's files" in card(res).summary, card(res).summary)
    finally:
        checks.PATTERN_SET_OF_BOARD.clear()
        checks.PATTERN_SET_OF_BOARD.update(real_board_sets)
    res, _, _ = run_patched(tp_cat, sim_options=BOARD_10_14, answers={**ANSWERS, "board": "10-14"})
    check("a board with no test pattern set yet (the 10-14, by its board id on the line): NOT RUN, and it says so", card(res).status == "not_run" and "no test patterns for this board yet" in card(res).summary, card(res).summary)
    real_sets = checks.PATTERN_SETS
    broken = Path(tempfile.mkdtemp(prefix="bringup-set-"))
    try:
        shutil.copytree(real_sets / "10-10", broken / "10-10")
        victim = broken / "10-10" / "card" / "bringup_05_all_banks.pat"
        data = bytearray(victim.read_bytes())
        data[200] ^= 0x10
        victim.write_bytes(data)
        checks.PATTERN_SETS = broken
        res, link, _ = run_patched(tp_cat)
        check(
            "a test pattern in the script's own folder that is not the file set.json names: FAIL as a fault of the script, and the card is not read",
            card(res).status == "fail" and "bringup_05_all_banks.pat" in card(res).summary and "fault of the script's files, not of the arena" in card(res).summary and not [f for f in link.sent if f[0] in (0x80, 0x8C)],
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
        res, _, _ = run_patched(tp_cat)
        check("a set.json that names no file: FAIL as a fault of the script, never 'all 0 test patterns are on the card'", card(res).status == "fail" and "names no file" in card(res).summary, card(res).summary)
    finally:
        checks.PATTERN_SETS = real_sets
        shutil.rmtree(empty_set, ignore_errors=True)
    with SimLink({"uniform": True, "rows": 4}) as forty:
        pages = [records.decode_panel_inventory(forty.request(cmd.get_panel_inventory(first))) for first in (None, 32, 40)]
        longest = max(len(forty.request(fr)) for fr in (cmd.get_panel_inventory(), cmd.identity_sweep(), cmd.get_panel_tail(), cmd.get_panel_reply_stats(), cmd.get_health()))
    check(
        "the simulated controller gives the panel inventory of 40 positions in the firmware's pages of 32 (32, 8, then none), and no reply is longer than the firmware's 199 bytes",
        [(p_["first"], p_["n"], p_["panel_count"]) for p_ in pages] == [(0, 32, 40), (32, 8, 40), (40, 0, 40)] and longest <= 199,
        f"{[(p_['first'], p_['n']) for p_ in pages]} {longest}",
    )
    bad_sim = SimLink({"testPatterns": "no-such-set"})
    try:
        bad_sim.request(cmd.get_controller_info())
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
    link = PatchLink(SimLink({"uniform": True}), raw={0xB0: lambda fr: bytes([0xB0, 4])})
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
    after = link.sent[max(i for i, f in enumerate(link.sent) if f[0] == 0xD8) + 1 :]
    check(
        "a real port: after a reply that came too late the script sends no more commands",
        res["panel-temperature"].status == "fail" and not after and all(res[k].status == "not_run" and "failed earlier" in res[k].summary for k in ("metronome-rest", "power-input", "controller-load")),
        f"{[f.hex() for f in after]} {res['metronome-rest'].summary}",
    )
    # The same rule for a reply with the wrong echo and for a reply without a status byte.
    def wrong_echo(reply: bytes) -> bytes:
        return bytes([0xD4]) + reply[1:]

    def cut_frame(reply: bytes) -> bytes:
        return reply[:1]  # the opcode alone

    for name, mangle in (("a reply with the wrong echo", wrong_echo), ("a reply without a status byte", cut_frame)):
        link = PatchLink(SimLink({"uniform": True}), simulated=False, raw={0xD8: mangle})
        try:
            ctx = checks.Context(link, dict(ANSWERS))
            res = checks.run_checks(ctx, cat)
        finally:
            link.close()
        after = link.sent[max(i for i, f in enumerate(link.sent) if f[0] == 0xD8) + 1 :]
        check(
            f"a real port: after {name} the script sends no more commands",
            res["panel-temperature"].status == "fail" and not after and all(res[k].status == "not_run" and "failed earlier" in res[k].summary for k in ("metronome-rest", "power-input", "controller-load")),
            f"{[f.hex() for f in after]} {res['panel-temperature'].summary}",
        )

    # Inside one check too: an identity record that does not decode ends the series of requests.
    cut_at = []

    def third_record_short(p: bytearray, link_) -> None:
        if len(link_.sent[-1]) == 2 and link_.sent[-1][1] == 3 and not cut_at:  # the request names panel 3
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
        return [f.hex() for f in link_.sent[max(i for i, f in enumerate(link_.sent) if f[0] == opcode) + 1 :]]

    def asked(link_, opcode: int) -> int:
        return sum(1 for f in link_.sent if f[0] == opcode)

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
        if len(sent) == 2 and sent[1] >= 3:
            p[1] = (p[1] + 1) & 0xFF  # the sweep id of a panel's record

    res, link, ctx = run_real({0xDE: other_sweep_from_panel_3})
    s_ = res["panel-identity"].summary
    check(
        "a real port: a panel record of another sweep ends the run there; panels 1 and 2 are kept, panel 4 on is not asked",
        res["panel-identity"].status == "fail" and "another sweep" in s_ and sorted(ctx.state.get("identity", {})) == [1, 2] and link.sent[-1] == bytes([0xDE, 3]) and res["panel-replies"].status == "not_run",
        f"{s_} {link.sent[-1].hex()} {sorted(ctx.state.get('identity', {}))}",
    )

    def refuse_sweep(reply: bytes) -> bytes:  # the controller refuses the sweep: a status that is not "display active"
        return bytes([0xD0, 1])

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
        "a display is running" in ctx.state.get("link_failed", "") and bytes([0xD0, 2]) not in link.sent and asked(link, 0xCA) == 1 and after_last(link, 0xCA) == [],
        f"{ctx.state.get('link_failed')} {asked(link, 0xCA)} {[f.hex() for f in link.sent[-4:]]}",
    )

    def sweep_of_another(p: bytearray, link_) -> None:
        if len(link_.sent[-1]) == 1 and any(f == bytes([0xD0, 2]) for f in link_.sent):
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
        if len(sent) == 2 and sent[1] == 3:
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
    check("the same on a record with no counts per panel fails (the library does not read it)", res["panel-replies"].status == "fail" and "do not decode" in res["panel-replies"].summary, res["panel-replies"].summary)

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
    check("the simulated controller goes on after a late reply, so the other checks are still shown", res["metronome-rest"].status != "not_run" and any(f[0] == 0x95 for f in link.sent))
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
    after_mode = link.sent[max(i for i, f in enumerate(link.sent) if f[0] == 0x1E) + 1 :]
    check(
        "a display that runs on a real arena: the script sends no more commands, and does not send Stop",
        not after_mode and all(res[k].status == "not_run" for k in ("panels-present", "panel-identity", "metronome-rest", "power-input", "controller-load")),
        f"{[f.hex() for f in after_mode]} {res['power-input'].summary}",
    )
    rc, out = run_main(["--sim", "--save-record"])
    check("--sim with --save-record is refused", rc == 2 and "real controller" in out, out[-200:])
    rc, out = run_main(["--cabling"])
    check(
        "--cabling says how the kit without an AD3 is allowed, that the ports are made inputs first, and not to connect the AD3 kit yet",
        "--kit plain" in out and "makes all four Digital IO ports inputs" in out and "DO NOT CONNECT THE KIT WITH AN AD3 YET" in out and "DO NOT CONNECT A KIT YET" not in out,
        out[-600:],
    )

    def sweep_ack_empty(p: bytearray) -> None:
        del p[:]

    res, _, ctx = run_patched(cat, patches={0xD0: sweep_ack_empty})
    check("an empty answer to the sweep command fails Panel identity", res["panel-identity"].status == "fail" and not report.record_complete(ctx.state), res["panel-identity"].summary)

    def replies_none_good(p: bytearray) -> None:
        p[4:8] = (42).to_bytes(4, "little")
        p[28:32] = (42).to_bytes(4, "little")  # all 42 missing while a stored pattern played

    res, _, _ = run_patched(cat, patches={0xD4: replies_none_good})
    check(
        "42 replies checked, none good (missing after PSRAM frames), from before the run: named, and not a PASS (CHECK)",
        res["panel-replies"].status == "check" and "not one good" in res["panel-replies"].summary and "42 bad replies after a frame from panel memory" in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )
    res, _, _ = run_patched(cat, patches={0xD4: during_run(replies_none_good)})
    check(
        "the same 42 replies counted during a run in which the script showed nothing: FAIL, the PSRAM count is named and the frames are somebody else's",
        res["panel-replies"].status == "fail" and "42 bad replies after a frame from panel memory" in res["panel-replies"].summary and "another program is using this arena" in res["panel-replies"].summary,
        res["panel-replies"].summary,
    )

    def replies(checked: int, match: int, absent: int = 0):
        def fn(p: bytearray) -> None:
            p[4:8] = checked.to_bytes(4, "little")
            p[8:12] = match.to_bytes(4, "little")
            p[36:40] = absent.to_bytes(4, "little")

        return fn

    res, _, _ = run_patched(cat, patches={0xD4: during_run(replies(42, 0))})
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
        return checks._read_inventory(known(checks.Context(ScriptLink(answer), {})))

    inv = read_inv(lambda f: inventory_page(40, f[1] if len(f) > 1 else 0, 32 if (f[1] if len(f) > 1 else 0) == 0 else 8))
    check("an inventory of 40 positions is read in two pages", inv is not None and len(inv["entries"]) == 40 and [e["panel"] for e in inv["entries"]] == list(range(1, 41)))
    check("an inventory whose second page repeats the first is refused", read_inv(lambda f: inventory_page(40, 0, 32)) is None)
    check("an inventory whose pages disagree on the count is refused", read_inv(lambda f: inventory_page(40 if len(f) == 1 else 39, f[1] if len(f) > 1 else 0, 32 if len(f) == 1 else 7)) is None)


@section(116)
def display_checks() -> None:
    # ── 4b. the display checks (section C of checks.py) ──
    print("== display checks")
    check("the supply current is read only after the display has been as it is for longer than the mean reaches back", checks.SETTLE_S * 1000 > checks.SUPPLY_WINDOW_MS)
    tmp = Path(tempfile.mkdtemp(prefix="bringup-display-"))
    try:
        rc, out, run_dir = run_bringup(["--sim", "--display", "--by", "tester", "--sim-options", '{"uniform": true}'], tmp / "a")
        st = statuses(run_dir) if run_dir else {}
        want = {"panel-replies": "pass", "panel-temperature": "pass", "panel-map": "check", "all-on-off": "pass", "colors-gray": "pass", "range": "pass", "play-pattern": "pass", "metronome-rest": "pass", "sd-demo-patterns": "pass"}
        check("a simulated run with --display exits 0: the measured display checks pass, and Panel order waits for a look", rc == 0 and {k: st.get(k) for k in want} == want, f"{rc} {({k: st.get(k) for k in want})} {out[-300:]}")
        check("the run says at its start that it shows light and ends every display it starts", "You allowed the display checks" in out and "ends every display it starts" in out, out[:400])
        data = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8")) if run_dir else {"trace": [], "results": [], "meta": {}}
        trace = data["trace"]
        all_on = [t["tx"] for t in trace if t["tx"].split()[:1] == ["ff"]]
        seven = [t for t in trace if t["tx"] == "ff 07"]  # the range limit check: sent to be refused
        check(
            "every all-on names its range, and none is brighter than range 2; the one with range 7 is the range limit check's, and it was refused",
            len(all_on) >= 8 and all(re.fullmatch(r"ff 0[2-6]", tx) for tx in all_on if tx != "ff 07") and len(seven) == 1 and seven[0]["rx"].split()[1] == "01",
            str(all_on),
        )
        streamed = [t for t in trace if t["tx"].startswith("32 46 52")]
        check("23 frames were streamed (the panel numbers, a dark frame, 4 banks, all banks, 15 levels, and one with range 7 that must be refused), and the trace keeps their first bytes only", len(streamed) == 23 and all("and 4058 more bytes" in t["tx"] and not t.get("error") for t in streamed), f"{len(streamed)}")
        shows = [i for i, t in enumerate(trace) if t["tx"].split()[0] in ("32", "ff", "08")]
        ends = [i for i, t in enumerate(trace) if t["tx"] == "30"]  # Stop; all-off leaves the outputs as they are
        modes = [t for t in trace if t["tx"] == "1e" and t["rx"]]
        check(
            "after the last frame the script sent Stop, and the last mode record says that no display runs",
            shows and ends and ends[-1] > shows[-1] and modes and int(modes[-1]["rx"].split()[9], 16) & 1 == 0 and trace.index(modes[-1]) > ends[-1],
            f"{shows[-1:]} {ends[-1:]}",
        )
        dark = [i for i, t in enumerate(trace) if t["what"] == "supply current (dark)" and trace[i - 1]["what"] != t["what"]]
        check(
            "the dark current is read 0.3 s or more after the command before it (the display of the check before has ended by then)",
            len(dark) == 3 and all(trace[i]["t"] - trace[i - 1]["t"] >= 0.29 for i in dark),
            str([(trace[i - 1]["what"], round(trace[i]["t"] - trace[i - 1]["t"], 3)) for i in dark]),
        )
        html_text = (run_dir / "report.html").read_text(encoding="utf-8") if run_dir else ""
        check("the report says that the display checks were allowed, and stays small", re.search(r"allowed: the script sent \d+ display commands, and the controller confirmed that the last display ended", html_text) and len(html_text) < 400_000, str(len(html_text)))
        check("the report shows the table of the range steps and of the gray levels", "Added by this step (mA)" in html_text and "Supply current above a dark frame (mA)" in html_text and "Level 15" in html_text)
        by_result = {r["id"]: r for r in data["results"]}
        check("with nobody at the terminal the results say what a look would add", all(any("Nobody was asked to look" in n for n in by_result[k]["notes"]) for k in ("all-on-off", "colors-gray", "play-pattern")) and "nobody confirmed" in by_result["panel-map"]["summary"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # The verdicts, on the simulated controller with short waits for a person's look and for a
    # trial. The wait before the supply current is read stays: the firmware's reading is the
    # mean of its 1 ms samples, as on the board.
    slow = {k: getattr(checks, k) for k in ("TEST_FRAME_S", "LOOK_S", "BANK_LOOK_S", "PLAY_S", "PLAY_WATCH_S", "STOPPED_TRIAL_S")}
    checks.TEST_FRAME_S, checks.LOOK_S, checks.BANK_LOOK_S, checks.PLAY_S, checks.PLAY_WATCH_S, checks.STOPPED_TRIAL_S = 0.3, 0.0, 0.0, 2.0, 1.5, 0.4

    def set_supply(payload, ma) -> None:
        for i in range(payload[10]):
            payload[11 + 7 * i + 4 : 11 + 7 * i + 6] = int(ma).to_bytes(2, "little")

    def stop_then_mode(link) -> bool:
        """The run's last display command is followed by Stop and the mode record that confirms it."""
        seq = ops(link)
        last = max(i for i, o in enumerate(seq) if o in (0xFF, 0x08, 0x32))
        return seq[last + 1 : last + 3] == [0x30, 0x1E]

    DISPLAY_IDS = ["panel-map", "all-on-off", "colors-gray", "range", "play-pattern"]
    DISPLAY_OPS = {0x32, 0xFF, 0x08, 0x00, 0x30, 0xD5}

    res, link, ctx = display_run(DISPLAY_IDS + ["panel-replies"], answers={"board": "10-10-v2", "rows": None, "panel_query": False, "display": False})
    check("without the tester's OK no display check runs and no display command is sent", all(res[k].status == "not_run" for k in DISPLAY_IDS) and not DISPLAY_OPS & set(ops(link)), str(sorted(DISPLAY_OPS & set(ops(link)))))
    res, link, ctx = display_run(DISPLAY_IDS + ["panel-replies"], answers={"board": None, "rows": None, "panel_query": False, "display": True})
    check(
        "with the OK and no board named nothing is shown: the board check comes first",
        all(res[k].status == "not_run" and "board check" in res[k].summary for k in DISPLAY_IDS) and not DISPLAY_OPS & set(ops(link)) and res["panel-replies"].status != "fail",
        str({k: res[k].summary[:60] for k in DISPLAY_IDS}),
    )
    res, link, ctx = display_run(DISPLAY_IDS + ["panel-replies"], sim_options=BOARD_10_14)
    check(
        "a controller that says it is a 10-14 (on the line) and a tester who names the 10-10 v2: the board check fails and nothing is shown",
        res["board"].status == "fail" and all(res[k].status == "not_run" and "board check" in res[k].summary for k in DISPLAY_IDS) and not DISPLAY_OPS & set(ops(link)),
        f"{res['board'].status} {({k: res[k].summary[:60] for k in DISPLAY_IDS})} {sorted(DISPLAY_OPS & set(ops(link)))}",
    )

    def two_p(p):  # the mode record of 2P imaging
        p[1], p[2], p[3], p[7] = 1, 1, 2, p[7] | 2

    res, link, ctx = display_run(DISPLAY_IDS + ["panel-replies"], patches={0x1E: two_p})
    check(
        "in 2P imaging mode nothing is shown: this version shows its frames in Standard mode only",
        all(res[k].status == "not_run" and "2P imaging" in res[k].summary for k in DISPLAY_IDS) and not DISPLAY_OPS & set(ops(link)),
        str({k: res[k].summary[:70] for k in DISPLAY_IDS}),
    )
    res, link, ctx = display_run(["all-on-off"], sim_options={"uniform": True, "absent": list(range(1, 21))})
    check("with no panel found nothing is shown", res["all-on-off"].status == "not_run" and 0xFF not in ops(link), res["all-on-off"].summary)

    # all-on, all-off
    res, link, ctx = display_run(["all-on-off"])
    seq = [o for o in ops(link) if o in DISPLAY_OPS]
    check("all-on, all-off: passes on the supply current, sends all-on at range 2 and all-off, and leaves no display", res["all-on-off"].status == "pass" and bytes([0xFF, 2]) in link.sent and seq == [0xFF, 0x00] and not ctx.state.get("own_display") and not ctx.state.get("link_failed"), f"{res['all-on-off'].summary} {seq}")
    res, link, ctx = display_run(["all-on-off"], patches={0x97: lambda p: set_supply(p, 900)})
    check("all-on that adds no supply current fails", res["all-on-off"].status == "fail" and "raised the supply current by 0 mA" in res["all-on-off"].summary, res["all-on-off"].summary)
    res, link, ctx = display_run(["all-on-off"], patches={0x97: lambda p, link: set_supply(p, 900 if 0xFF not in ops(link) else 1300)})
    check("a current that stays up after all-off fails: the arena did not go dark", res["all-on-off"].status == "fail" and "did not go dark" in res["all-on-off"].summary, res["all-on-off"].summary)

    def not_running_after_all_on(p, link):
        if 0xFF in ops(link) and 0x00 not in ops(link):
            p[7] &= 0xFE

    res, link, ctx = display_run(["all-on-off"], patches={0x1E: not_running_after_all_on})
    check("all-on that the mode record does not show as a running display fails", res["all-on-off"].status == "fail" and "no display runs" in res["all-on-off"].summary, res["all-on-off"].summary)

    def running_after_all_off(p, link):
        if 0x00 in ops(link):
            p[7] |= 1

    res, link, ctx = display_run(["all-on-off"], patches={0x1E: running_after_all_off})
    check(
        "a display that still runs after all-off fails, the script sends Stop, and the arena is reported as maybe still lit",
        res["all-on-off"].status == "fail" and ops(link).count(0x30) >= 1 and ctx.state.get("display_left_on") and "MAY STILL SHOW LIGHT" in res["all-on-off"].summary,
        res["all-on-off"].summary,
    )
    res, link, ctx = display_run(["all-on-off"], raw={0xFF: refuse("range must be 0 to 6")})
    check(
        "a refused all-on fails with the controller's reason, and Stop is still sent (a refusal can show the error sign)",
        res["all-on-off"].status == "fail" and "range must be 0 to 6" in res["all-on-off"].summary and stop_then_mode(link) and not ctx.state.get("own_display"),
        f"{res['all-on-off'].summary} {ops(link)[-3:]}",
    )

    def restarted_after_all_on(p, link):
        if 0xFF in ops(link):
            p[2:6] = (50).to_bytes(4, "little")

    res, link, ctx = display_run(["all-on-off"], patches={0xCA: restarted_after_all_on})
    check("a controller whose up-time goes back during all-on restarted: the check fails", res["all-on-off"].status == "fail" and "restarted" in res["all-on-off"].summary, res["all-on-off"].summary)
    asked: list[str] = []

    def says(answer):
        def person(question: str):
            asked.append(question)
            return answer

        return person

    res, link, ctx = display_run(["all-on-off"], person=says(True))
    check("a person who says yes is asked once, while all-on is shown, and the note about nobody looking is gone", res["all-on-off"].status == "pass" and len(asked) == 1 and "every panel lit" in asked[0] and not res["all-on-off"].notes, str(res["all-on-off"].notes))
    res, link, ctx = display_run(["all-on-off"], person=says(False))
    check("a person who saw a dark panel fails the check, whatever the current says", res["all-on-off"].status == "fail" and "stayed dark" in res["all-on-off"].summary, res["all-on-off"].summary)
    res, link, ctx = display_run(["all-on-off", "range"], sim_options=BOARD_10_14, answers=DISPLAY_ANSWERS_10_14)
    check(
        "a board without a supply current reading (the 10-14, by its board id and feature list on the line), and nobody to look: all-on, all-off is for a person to check, and the range check shows nothing",
        res["all-on-off"].status == "check" and "not confirmed" in res["all-on-off"].summary and res["range"].status == "not_run" and not {0x97, 0x9B, 0xDA, 0xDB} & set(ops(link)) and [o for o in ops(link) if o in DISPLAY_OPS - {0xD5}] == [0xFF, 0x00] and not ctx.state.get("own_display"),
        f"{res['all-on-off'].summary} / {res['range'].summary} / {sorted({0x97, 0x9B, 0xDA, 0xDB} & set(ops(link)))} {[hex(o) for o in ops(link) if o in DISPLAY_OPS]}",
    )
    bits_10_14 = ctx.state["info"]["feature_bits"]
    check(
        "the feature list that run read: no power input (bit 16), no LED scan (bit 18); the PSRAM range (bit 5) and the command frame (bit 20) are listed",
        not bits_10_14 & (1 << 16 | 1 << 18) and bits_10_14 & (1 << 5) and bits_10_14 & (1 << 20),
        f"{bits_10_14:#x}",
    )
    asked.clear()
    res, link, ctx = display_run(["all-on-off"], sim_options=BOARD_10_14, answers=DISPLAY_ANSWERS_10_14, person=says(True))
    check("on that board a person's yes is the proof: the person is asked once", res["all-on-off"].status == "pass" and "You confirmed" in res["all-on-off"].summary and len(asked) == 1 and "every panel lit" in asked[0], f"{res['all-on-off'].summary} {asked}")
    asked.clear()
    res, link, ctx = display_run(["all-on-off"], sim_options=BOARD_10_14, answers=DISPLAY_ANSWERS_10_14, person=says(False))
    check("on that board a person's no fails the check", res["all-on-off"].status == "fail" and len(asked) == 1, f"{res['all-on-off'].summary} {asked}")

    # the brightness ranges
    res, link, ctx = display_run(["range"])
    sent_ranges = [f[1] for f in link.sent if f[0] == 0xFF and len(f) == 2]
    check("range: all-on at 6, 5, 4, 3, 2 in that order, never 1 or 0, then Stop; passes with each step about twice the one before", res["range"].status == "pass" and sent_ranges == [6, 5, 4, 3, 2] and "2.0, 2.0, 2.0 times" in res["range"].summary and not ctx.state.get("own_display"), f"{sent_ranges} {res['range'].summary}")

    def by_range(values: dict, dark: int = 900):
        def patch(p, link):
            shown = [f[1] for f in link.sent if f[0] == 0xFF and len(f) == 2]
            set_supply(p, dark if not shown or 0x30 in ops(link) else values[shown[-1]])

        return patch

    res, link, ctx = display_run(["range"], patches={0x97: by_range({6: 1000, 5: 1010, 4: 1010, 3: 1050, 2: 1130})})
    check("a range that draws no more than the one before fails and is named", res["range"].status == "fail" and "Range 4 draws no more" in res["range"].summary, res["range"].summary)
    res, link, ctx = display_run(["range"], patches={0x97: by_range({6: 1000, 5: 1050, 4: 1100, 3: 1150, 2: 1200})})
    check("ranges whose steps are all the same size (not doubling) fail", res["range"].status == "fail" and "about twice" in res["range"].summary and "1.0 times" in res["range"].summary, res["range"].summary)
    res, link, ctx = display_run(["range"], patches={0x97: by_range({6: 1000, 5: 1002, 4: 1006, 3: 1013, 2: 1027})})
    check("steps too small to judge (a small arena) are for a person to check, not a pass", res["range"].status == "check" and "too small" in res["range"].summary, res["range"].summary)
    res, link, ctx = display_run(["range"], patches={0x97: by_range({6: 900, 5: 1010, 4: 1030, 3: 1070, 2: 1150})})
    check("all-on at range 6 that draws no more than the dark arena fails", res["range"].status == "fail" and "range 6 draws no more current than the dark arena" in res["range"].summary, res["range"].summary)

    def drop_after_stop(p, link):
        if 0x30 in ops(link):
            p[22] = (p[22] + 1) & 0xFF

    res, link, ctx = display_run(["range"], patches={0x9B: drop_after_stop})
    check("a power-good drop counted while the ranges were shown fails the check", res["range"].status == "fail" and "power-good drop" in res["range"].summary, res["range"].summary)

    def all_on_range_wrong(p, link):
        if 0xFF in ops(link):
            p[13] = 0

    res, link, ctx = display_run(["range"], patches={0x1E: all_on_range_wrong})
    check("a mode record that does not hold the all-on range fails the check", res["range"].status == "fail" and "all-on range 2" in res["range"].summary, res["range"].summary)

    # color banks and gray levels: frame 0 is the dark frame, 1 to 4 the banks, 5 all banks, 6 to 20 levels 1 to 15
    def by_frame(fn):
        def patch(p, link):
            n = ops(link).count(0x32)
            if n:
                set_supply(p, fn(n - 1))

        return patch

    good = [1000, 1040, 1040, 1050, 1060, 1190] + [1000 + round(190 * n / 15) for n in range(1, 16)]
    res, link, ctx = display_run(["colors-gray"])
    check("color banks and gray levels: 21 frames are streamed, the check passes, and Stop ends it", res["colors-gray"].status == "pass" and ops(link).count(0x32) == 21 and [o for o in ops(link) if o in DISPLAY_OPS][-1] == 0x30 and len(res["colors-gray"].table["rows"]) == 21, res["colors-gray"].summary)
    res, link, ctx = display_run(["colors-gray"], patches={0x97: by_frame(lambda i: good[i])})
    check("the bench shape of the currents passes", res["colors-gray"].status == "pass", res["colors-gray"].summary)
    res, link, ctx = display_run(["colors-gray"], patches={0x97: by_frame(lambda i: 1000 if i == 3 else good[i])})
    check("an LED bank that adds no current to a dark frame fails and is named", res["colors-gray"].status == "fail" and "LED bank 2 adds less" in res["colors-gray"].summary, res["colors-gray"].summary)
    res, link, ctx = display_run(["colors-gray"], patches={0x97: by_frame(lambda i: 1190 if i >= 6 else good[i])})
    check("panels that show two levels only (every level as bright as level 15) fail", res["colors-gray"].status == "fail" and "do not show gray levels" in res["colors-gray"].summary, res["colors-gray"].summary)
    res, link, ctx = display_run(["colors-gray"], patches={0x97: by_frame(lambda i: good[i] - 40 if i == 6 + 9 else good[i])})
    check("a gray level that draws less than a darker one fails and is named", res["colors-gray"].status == "fail" and "Gray level 10 draws less" in res["colors-gray"].summary, res["colors-gray"].summary)
    res, link, ctx = display_run(["colors-gray"], patches={0x97: by_frame(lambda i: 1500 if i == 5 else good[i])})
    check("all banks together that draw far more than the four one by one fail", res["colors-gray"].status == "fail" and "should be about equal" in res["colors-gray"].summary, res["colors-gray"].summary)
    plateau = list(good)
    plateau[6 + 5] = plateau[6 + 4]  # level 6 as level 5: the bench panels do this
    res, link, ctx = display_run(["colors-gray"], patches={0x97: by_frame(lambda i: plateau[i])})
    check("two neighbor levels that draw the same current pass, with a note that names them", res["colors-gray"].status == "pass" and any("5/6" in n for n in res["colors-gray"].notes), str(res["colors-gray"].notes))
    res, link, ctx = display_run(["colors-gray"], raw={0x32: refuse("frame size")})
    check("a refused frame fails with the controller's reason, and Stop is sent", res["colors-gray"].status == "fail" and "frame size" in res["colors-gray"].summary and 0x30 in ops(link) and ops(link).count(0x32) == 1, res["colors-gray"].summary)
    res, link, ctx = display_run(["colors-gray"], sim_options=BOARD_10_14, answers=DISPLAY_ANSWERS_10_14)
    check(
        "a board with no test frames yet (the 10-14, by its board id and feature list on the line): the check is not run and shows nothing",
        res["colors-gray"].status == "not_run" and "no test frames" in res["colors-gray"].summary and not DISPLAY_OPS & set(ops(link)),
        f"{res['colors-gray'].summary} {sorted(DISPLAY_OPS & set(ops(link)))}",
    )
    res, link, ctx = display_run(["colors-gray", "panel-map"], sim_options={"uniform": True, "rows": 4})
    check("a controller that drives 4 rows gets frames of 40 positions", res["colors-gray"].status == "pass" and all(len(f) == 1 + 4 + 40 * 203 for f in link.sent if f[0] == 0x32), res["colors-gray"].summary)

    # the panel numbers
    res, link, ctx = display_run(["panel-map"])
    check("panel order with nobody to ask: shown, stopped, and left for a person (CHECK)", res["panel-map"].status == "check" and [o for o in ops(link) if o in DISPLAY_OPS] == [0x32, 0x30], res["panel-map"].summary)
    asked.clear()
    res, link, ctx = display_run(["panel-map"], person=says(True))
    check("a yes confirms the panel order; the question says what to look for", res["panel-map"].status == "pass" and len(asked) == 1 and "bottom left" in asked[0] and "row 1" in asked[0], str(asked))
    res, link, ctx = display_run(["panel-map"], person=says(False))
    check("a no fails the panel order and says what to check", res["panel-map"].status == "fail" and "column cable" in res["panel-map"].summary, res["panel-map"].summary)
    res, link, ctx = display_run(["panel-map"], person=says(None))
    check("Enter (did not look) leaves the panel order for a person", res["panel-map"].status == "check")

    # play a pattern
    res, link, ctx = display_run(["play-pattern", "sd-demo-patterns"])
    trials = [f for f in link.sent if f[0] == 0x08]
    check(
        "play a pattern: the ramp plays at 20 frames per second, the trial ends by itself, all-on after a stopped trial stays on",
        res["play-pattern"].status == "pass" and len(trials) == 2 and trials[0][4:6] == bytes([20, 0]) and trials[0][1] == OPEN_LOOP and bytes([0xFF, 6]) in link.sent and not ctx.state.get("own_display"),
        res["play-pattern"].summary,
    )
    check("the card is read once in the run: the play check reads it, and Test patterns on the card reports that read", res["sd-demo-patterns"].status == "pass" and ops(link).count(0x80) == 2, str(ops(link).count(0x80)))
    res, link, ctx = display_run(["play-pattern"], sim_options={"uniform": True, "testPatterns": False})
    check("without the test pattern on the card the play check is not run and starts no trial", res["play-pattern"].status == "not_run" and 0x08 not in ops(link), res["play-pattern"].summary)

    def frozen(p):
        p[0:2] = bytes([3, 0])

    res, link, ctx = display_run(["play-pattern"], patches={0x72: frozen})
    check(
        "a frame position that does not move fails; the trial ended by itself, so the script has no display left to stop",
        res["play-pattern"].status == "fail" and "moved at 0.0 frames per second" in res["play-pattern"].summary and not ctx.state.get("own_display") and 0x30 not in ops(link),
        f"{res['play-pattern'].summary} {[hex(o) for o in ops(link)[-4:]]}",
    )

    def sixteen(p):
        p[2:4] = bytes([16, 0])

    res, link, ctx = display_run(["play-pattern"], patches={0x72: sixteen})
    check("a frame count that is not the file's fails", res["play-pattern"].status == "fail" and "16 frames" in res["play-pattern"].summary, res["play-pattern"].summary)

    def never_ends(p, link):
        if 0x08 in ops(link) and 0x30 not in ops(link):
            p[7] |= 1

    res, link, ctx = display_run(["play-pattern"], patches={0x1E: never_ends})
    check("a trial that does not end by itself fails, and the script stops it", res["play-pattern"].status == "fail" and "did not end by itself" in res["play-pattern"].summary and 0x30 in ops(link) and not ctx.state.get("own_display"), res["play-pattern"].summary)
    res, link, ctx = display_run(["play-pattern"], raw={0x08: refuse("TRIAL_PARAMS: load failed")})
    check("a refused trial fails with the controller's reason, and Stop is sent", res["play-pattern"].status == "fail" and "load failed" in res["play-pattern"].summary and stop_then_mode(link), res["play-pattern"].summary)

    def dark_after_stopped_trial(p, link):
        if bytes([0xFF, 6]) in link.sent:
            p[7] &= 0xFE

    res, link, ctx = display_run(["play-pattern"], patches={0x1E: dark_after_stopped_trial})
    check("all-on that goes dark at the end time of a stopped trial fails", res["play-pattern"].status == "fail" and "went dark at the end time" in res["play-pattern"].summary, res["play-pattern"].summary)
    res, link, ctx = display_run(["play-pattern"], person=says(False))
    check("a person who saw the ramp move the other way fails the check", res["play-pattern"].status == "fail" and "other way" in res["play-pattern"].summary, res["play-pattern"].summary)

    # the test frame of the reply check
    res, link, ctx = display_run(["panel-replies", "panel-temperature"])
    seq = [o for o in ops(link) if o in DISPLAY_OPS]
    check(
        "panel reply errors with the OK: counters cleared, all-on at range 6, Stop, then the counters of the test frame are judged",
        res["panel-replies"].status == "pass" and seq == [0xD5, 0xFF, 0x30] and bytes([0xD5, 3]) in link.sent and bytes([0xFF, 6]) in link.sent and "in a test frame" in res["panel-replies"].summary,
        f"{seq} {res['panel-replies'].summary}",
    )

    def few(p):
        p[4:8] = (40).to_bytes(4, "little")
        p[8:12] = (40).to_bytes(4, "little")

    res, link, ctx = display_run(["panel-replies"], patches={0xD4: few})
    check("a test frame after which far too few replies were checked fails", res["panel-replies"].status == "fail" and "checked 40 replies" in res["panel-replies"].summary, res["panel-replies"].summary)

    def check_off(p):
        p[1] &= 0xFE

    res, link, ctx = display_run(["panel-replies"], patches={0xD4: check_off})
    check("a reply check that is switched off is not switched on: no clear, no test frame", res["panel-replies"].status == "check" and "switched off" in res["panel-replies"].summary and not DISPLAY_OPS & set(ops(link)), res["panel-replies"].summary)
    res, link, ctx = display_run(["panel-replies"], raw={0xD5: refuse("busy")})
    check("a refused clear fails the check, and no test frame is shown", res["panel-replies"].status == "fail" and "refused to clear" in res["panel-replies"].summary and 0xFF not in ops(link), res["panel-replies"].summary)

    # ── the cases the review of 2026-12-30 found ──
    full = 0xFFFFF

    # A display command that is refused before the port must not end in Stop: the display that
    # was seen is somebody else's.
    res, link, ctx = display_run(["all-on-off"], simulated=False)
    health_reads = ops(link)[: ops(link).index(0xFF)].count(0xCA)

    for real in (True, False):
        res, link, ctx = display_run(["all-on-off", "range"], patches={0xCA: display_at(health_reads)}, simulated=not real)
        check(
            f"somebody's display seen just before the script's first display command ({'a real port' if real else 'the simulated controller'}): nothing is shown and no Stop is sent",
            "a display is running" in ctx.state.get("link_failed", "") and not DISPLAY_OPS & set(ops(link)) and not ctx.state.get("own_display") and not ctx.state.get("display_left_on") and res["all-on-off"].status == "fail" and res["range"].status == "not_run",
            f"{ctx.state.get('link_failed')} {sorted(DISPLAY_OPS & set(ops(link)))} {res['all-on-off'].summary[:120]} / {res['range'].summary[:80]}",
        )

    res, link, ctx = display_run(DISPLAY_IDS + ["panel-replies"], sim_options={"uniform": True, "features": full & ~(1 << 14)})
    check(
        "firmware that does not list the brightness range: nothing is shown, the counters are not cleared, and Panel reply errors judges them as they are",
        not DISPLAY_OPS & set(ops(link)) and all(res[k].status == "not_run" for k in DISPLAY_IDS) and res["panel-replies"].status != "fail" and "in a test frame" not in res["panel-replies"].summary and "brightness range" in res["panel-replies"].summary,
        f"{sorted(DISPLAY_OPS & set(ops(link)))} {res['panel-replies'].summary[:120]}",
    )

    def triggered_panels(p):  # Standard mode with the panels in another display mode: the record does not fit itself
        p[3] = 2

    res, link, ctx = display_run(DISPLAY_IDS + ["panel-replies"], patches={0x1E: triggered_panels})
    check(
        "a mode record that fails its check: nothing is shown",
        res["mode-after-boot"].status == "fail" and not DISPLAY_OPS & set(ops(link)) and all(res[k].status == "not_run" and "Operating mode record" in res[k].summary for k in DISPLAY_IDS),
        f"{res['mode-after-boot'].status} {sorted(DISPLAY_OPS & set(ops(link)))} {res['all-on-off'].summary[:100]}",
    )

    def held_after_stop(p, link):  # after Stop every sample repeats the one before: no fresh value
        if 0x30 in ops(link):
            for i in range(p[10]):
                p[11 + 7 * i + 6] |= 0x04

    res, link, ctx = display_run(["range"], patches={0x97: held_after_stop})
    check("range: a supply current that cannot be read after Stop is not a pass", res["range"].status == "check" and "could not be read after Stop" in res["range"].summary, res["range"].summary)
    res, link, ctx = display_run(["range", "all-on-off"], raw={0x9B: refuse("busy")})
    check(
        "a power input that cannot be read before a display: nothing is shown",
        res["all-on-off"].status == "not_run" and res["range"].status == "not_run" and "good supply" in res["range"].summary and not DISPLAY_OPS & set(ops(link)),
        f"{res['all-on-off'].summary[:100]} / {res['range'].summary[:100]}",
    )
    power_reads = {"n": 0}

    def refused_after_the_first(reply):
        power_reads["n"] += 1
        return reply if power_reads["n"] == 1 else refuse("busy")(reply)

    res, link, ctx = display_run(["range", "all-on-off"], raw={0x9B: refused_after_the_first})
    check(
        "a power input that cannot be read after a display is not a pass: the check fails, and nothing more is shown",
        res["all-on-off"].status == "fail" and "not ruled out" in res["all-on-off"].summary and res["range"].status == "not_run" and "power input" in res["range"].summary and ops(link).count(0xFF) == 1,
        f"{res['all-on-off'].summary[:100]} / {res['range'].summary[:100]}",
    )

    def page_repeats(p, link):  # while all-on is shown, every page of samples starts before the sample asked for
        if 0xFF in ops(link) and p[10] > 1:
            p[6:10] = (int.from_bytes(p[6:10], "little") - 5).to_bytes(4, "little")

    res, link, ctx = display_run(["all-on-off"], patches={0x97: page_repeats}, simulated=False)
    after = ops(link)[ops(link).index(0xFF) + 1 :]
    check(
        "a page of samples that starts before the sample asked for ends the reading at once: the check fails, and Stop is sent",
        res["all-on-off"].status == "fail" and after.count(0x97) == 2 and after[-2:] == [0x30, 0x1E] and "out of order" in ctx.state.get("link_failed", "") and not ctx.state.get("own_display"),
        f"{[hex(o) for o in after]} {ctx.state.get('link_failed')}",
    )

    res, link, ctx = display_run(DISPLAY_IDS + ["panel-replies", "sd-demo-patterns"], dead={0x30}, simulated=False)
    check(
        "Stop that gets no answer is tried twice by the check that showed light, and not again after every later check",
        ops(link).count(0x30) == 2 and ctx.state.get("display_left_on") and ops(link).count(0xFF) == 1,
        f"{ops(link).count(0x30)} Stops, {ops(link).count(0xFF)} all-on",
    )

    res, link, ctx = display_run(["all-on-off", "range", "play-pattern"], patches={0xCA: restarted_after_all_on})
    check(
        "after a restart of the controller during a display no later check shows anything",
        res["all-on-off"].status == "fail" and all(res[k].status == "not_run" and "restarted" in res[k].summary for k in ("range", "play-pattern")) and ops(link).count(0xFF) == 1 and 0x08 not in ops(link),
        f"{res['range'].summary[:100]} {ops(link).count(0xFF)}",
    )

    def backward(p):
        n = int.from_bytes(p[2:4], "little")
        p[0:2] = ((n - int.from_bytes(p[0:2], "little")) % n).to_bytes(2, "little")

    res, link, ctx = display_run(["play-pattern"], patches={0x72: backward})
    check("a frame position that goes backward fails; it is not taken for a slow reading", res["play-pattern"].status == "fail" and "went backward" in res["play-pattern"].summary, res["play-pattern"].summary)
    res, link, ctx = display_run(["play-pattern"], patches={0x72: backward}, person=says(False))
    check("with that, a person's no is the verdict", res["play-pattern"].status == "fail" and "other way" in res["play-pattern"].summary, res["play-pattern"].summary)
    res, link, ctx = display_run(["play-pattern"], sim_options={"uniform": True, "features": full & ~(1 << 17)})
    check(
        "firmware that plays a pattern of its own rows only: the 4-row test pattern is not played on a controller that drives 2",
        res["play-pattern"].status == "not_run" and "made for 4 rows" in res["play-pattern"].summary and 0x08 not in ops(link),
        res["play-pattern"].summary,
    )

    def not_decodable(reply):  # accepted, and too short to be a frame position
        return bytes([reply[0], 0, 1])

    res, link, ctx = display_run(["play-pattern", "sd-demo-patterns"], raw={0x72: not_decodable}, simulated=False)
    check(
        "a frame position that is accepted and does not decode stops the run on a real port, after Stop",
        res["play-pattern"].status == "fail" and "does not decode" in ctx.state.get("link_failed", "") and ops(link)[-2:] == [0x30, 0x1E] and not ctx.state.get("own_display"),
        f"{ctx.state.get('link_failed')} {[hex(o) for o in ops(link)[-3:]]}",
    )

    def not_cleared(p):
        p[4:8] = (100_000).to_bytes(4, "little")

    res, link, ctx = display_run(["panel-replies"], patches={0xD5: not_cleared})
    check("a clear after which the counters still count fails, and no test frame is shown", res["panel-replies"].status == "fail" and "still read 100000 checked replies" in res["panel-replies"].summary and 0xFF not in ops(link), res["panel-replies"].summary)

    res, link, ctx = display_run(["range", "play-pattern"], raw={0x30: refuse("Display stopped; Analog Out did not answer (I2C)")})
    check(
        "Stop answered with an error while the display is dark: the check fails with the controller's words, and the arena is not reported as lit",
        res["range"].status == "fail" and "answered Stop with an error" in res["range"].summary and "Analog Out did not answer" in res["range"].summary and not ctx.state.get("display_left_on") and not ctx.state.get("own_display"),
        res["range"].summary,
    )

    said = [report._display_said({"display": False}, {}), report._display_said({"display": True, "display_commands": 0}, {}), report._display_said({"display": True, "display_commands": 31}, {}), report._display_said({"display": True, "display_commands": 3}, {"display_left_on": True})]
    check(
        "the report keeps apart what was allowed, what was sent, and whether its end was confirmed",
        "not allowed" in said[0] and "no display command" in said[1] and "sent 31 display commands" in said[2] and "confirmed that the last display ended" in said[2] and "NOT CONFIRMED" in said[3],
        str(said),
    )
    counted = checks.display_commands([{"tx": "ff 06"}, {"tx": "32 46 52 00 00 00 00 ... and 4058 more bytes"}, {"tx": "08 02 01 00 14 00 00 00 00 00 90 01"}, {"tx": "30"}, {"tx": "00"}, {"tx": "ff"}, {"tx": "97 ff ff ff ff 01"}])
    check("display commands are counted from the trace: all-on, streamed frames and trials, not Stop or all-off", counted == 4, str(counted))

    # ── the cases the second review found ──
    def dark_and_restarted(p, link):  # the restart also ended the display
        if 0xFF in ops(link):
            p[7] &= 0xFE

    res, link, ctx = display_run(["all-on-off", "range"], patches={0xCA: restarted_after_all_on, 0x1E: dark_and_restarted})
    check(
        "a restart that also ends the display is reported as a restart, and no later check shows anything",
        res["all-on-off"].status == "fail" and "restarted" in res["all-on-off"].summary and res["range"].status == "not_run" and ops(link).count(0xFF) == 1,
        f"{res['all-on-off'].summary[:100]} / {res['range'].status}",
    )

    def drop_while_streaming(p, link):
        if 0x32 in ops(link):
            p[22] = (p[22] + 1) & 0xFF

    res, link, ctx = display_run(["colors-gray", "range", "play-pattern"], patches={0x9B: drop_while_streaming})
    check(
        "a power-good drop while the test frames are streamed fails that check, and no later check shows anything",
        res["colors-gray"].status == "fail" and "power-good drop" in res["colors-gray"].summary and res["range"].status == "not_run" and res["play-pattern"].status == "not_run" and 0xFF not in ops(link) and 0x08 not in ops(link),
        f"{res['colors-gray'].summary[:100]} / {res['range'].status}",
    )
    def restarted_after(mark: int):
        def patch(p, link):
            if mark in ops(link):
                p[2:6] = (50).to_bytes(4, "little")

        return patch

    for cid, mark in (("panel-map", 0x32), ("play-pattern", 0x08), ("panel-replies", 0xFF)):
        res, link, ctx = display_run([cid], patches={0xCA: restarted_after(mark)})
        check(f"a restart during {cid} fails it: every check that shows light watches the up-time", res[cid].status == "fail" and "restarted" in res[cid].summary and ctx.state.get("no_more_display"), res[cid].summary[:120])

    def supply_not_good(p, link):  # flags: no chip, power not good (after the display)
        if 0xFF in ops(link):
            p[1] = 0

    res, link, ctx = display_run(["all-on-off"], patches={0x9B: supply_not_good})
    check("a power input that does not report a good supply after the display is not a pass", res["all-on-off"].status == "fail" and "supply" in res["all-on-off"].summary, res["all-on-off"].summary)

    def weak_and_no_after(p, link):  # all-on adds 6 mA per panel; after all-off no sample is fresh
        if 0x00 in ops(link):
            for i in range(p[10]):
                p[11 + 7 * i + 6] |= 0x04
        else:
            set_supply(p, 900 if 0xFF not in ops(link) else 1020)

    res, link, ctx = display_run(["all-on-off"], patches={0x97: weak_and_no_after}, person=says(True))
    check("all-on that adds too little current fails also when the current after all-off is missing and a person says yes", res["all-on-off"].status == "fail" and "raised the supply current by 120 mA" in res["all-on-off"].summary, res["all-on-off"].summary)

    def beyond(p):
        p[0:2] = (int.from_bytes(p[0:2], "little") + 20).to_bytes(2, "little")

    res, link, ctx = display_run(["play-pattern"], patches={0x72: beyond})
    check("a frame position beyond the pattern's frames fails", res["play-pattern"].status == "fail" and "The pattern has 20 frames" in res["play-pattern"].summary, res["play-pattern"].summary)
    reads_seen = {"n": 0}

    def one_step_back(p):
        reads_seen["n"] += 1
        if reads_seen["n"] == 10:
            p[0:2] = ((int.from_bytes(p[0:2], "little") + 10) % 20).to_bytes(2, "little")

    res, link, ctx = display_run(["play-pattern"], patches={0x72: one_step_back})
    check("one frame position far from its neighbors, read 40 ms apart, is a step backward: FAIL, not CHECK", res["play-pattern"].status == "fail" and "went backward" in res["play-pattern"].summary, res["play-pattern"].summary)

    def clear_too_short(reply):
        return bytes([reply[0], 0, 1])

    res, link, ctx = display_run(["panel-replies", "all-on-off"], raw={0xD5: clear_too_short}, simulated=False)
    check(
        "a clear that is accepted and does not decode stops the run on a real port: nothing is shown after it",
        res["panel-replies"].status == "fail" and "does not decode" in ctx.state.get("link_failed", "") and not DISPLAY_OPS - {0xD5} & set(ops(link)) and res["all-on-off"].status == "not_run",
        f"{ctx.state.get('link_failed')} {sorted(set(ops(link)) & DISPLAY_OPS)}",
    )
    stops_seen = {"n": 0}

    def first_stop_in_error(reply):
        stops_seen["n"] += 1
        return refuse("Display stopped; Analog Out did not answer (I2C)")(reply) if stops_seen["n"] == 1 else reply

    res, link, ctx = display_run(["panel-replies", "all-on-off"], raw={0xFF: lambda reply: refuse("busy")(reply) if reply[0] == 0xFF and stops_seen["n"] == 0 else reply, 0x30: first_stop_in_error})
    check(
        "a refused test frame whose Stop was answered with an error: that check fails, and the next check is judged on its own",
        res["panel-replies"].status == "fail" and "refused the test frame" not in res["all-on-off"].summary and "Analog Out" not in res["all-on-off"].summary and res["all-on-off"].status == "pass",
        f"{res['panel-replies'].summary[:100]} / {res['all-on-off'].summary[:100]}",
    )

    # Stop that fails twice and then works: the last Stop of the run is confirmed, and the alarm is taken back.
    fails = {"n": 0}

    def no_answer_twice(reply):
        fails["n"] += 1
        if fails["n"] <= 2:
            raise LinkError("no answer (test)")
        return reply

    sub = copy.deepcopy(cat)
    for c in sub["checks"]:
        c["built"] = c["built"] and c["id"] in SHOWN | {"range"}
    link = PatchLink(SimLink({"uniform": True, "upMs": 1000}), raw={0x30: no_answer_twice}, simulated=False)
    try:
        ctx = checks.Context(link, dict(DISPLAY_ANSWERS))
        res = checks.run_checks(ctx, sub)
        left = ctx.state.get("display_left_on") and ctx.state.get("own_display")
        ctx.last_stop()  # what the command does at the end of every run
    finally:
        link.close()
    check(
        "Stop that works at the end of the run, after two tries without an answer: the mode record confirms it, and the arena is no longer reported as lit",
        bool(left) and res["range"].status == "fail" and not ctx.state.get("display_left_on") and not ctx.state.get("own_display") and ops(link)[-2:] == [0x30, 0x1E] and ops(link).count(0x30) == 3,
        f"{left} {[hex(o) for o in ops(link)[-3:]]} {ctx.state.get('display_left_on')}",
    )

    # ── the cases the third review found ──
    def supply_bad_before(p, link):  # power not good before the display, good after it, counters unchanged
        if not DISPLAY_OPS & set(ops(link)):
            p[1] &= ~0x02  # the power-good flag only: a record with every flag clear and the state "contract" contradicts itself

    res, link, ctx = display_run(["all-on-off", "panel-replies"], patches={0x9B: supply_bad_before})
    check(
        "a power input that does not report a good supply before a display: nothing is shown",
        res["all-on-off"].status == "not_run" and "good supply" in res["all-on-off"].summary and not DISPLAY_OPS & set(ops(link)) and res["panel-replies"].status != "fail",
        f"{res['all-on-off'].summary[:100]} {sorted(DISPLAY_OPS & set(ops(link)))}",
    )

    # A bus error to the USB-C chip of the power input, as the firmware reports it: state 7,
    # the contract and "Power Delivery on" flags clear, the count of bus errors up.
    def chip_bus_error(p) -> None:
        p[1] &= ~0x30
        p[2], p[20] = 7, 5

    def first_reading_only(change):
        seen = []

        def patch(p, link):
            seen.append(1)
            if len(seen) == 1:
                change(p)

        return patch

    res, link, ctx = display_run(["all-on-off", "range", "play-pattern", "power-input"], patches={0x9B: first_reading_only(chip_bus_error)})
    check(
        "a bus error to the USB-C chip in the one reading before the first display: nothing is shown, and no later check shows anything although the chip answers again",
        res["all-on-off"].status == "not_run" and "cannot talk to the USB-C chip" in res["all-on-off"].summary and res["range"].status == "not_run" and res["play-pattern"].status == "not_run" and not DISPLAY_OPS & set(ops(link)),
        f"{res['all-on-off'].summary[:140]} / {res['range'].status} {res['play-pattern'].status} {sorted(DISPLAY_OPS & set(ops(link)))}",
    )
    check(
        "and Supply power fails for it at the end of the run, although its own reading is good: a run that showed nothing for a fault is not a run without a failure",
        res["power-input"].status == "fail" and res["power-input"].summary.startswith("Earlier in this run. Before a display:") and "cannot talk to the USB-C chip" in res["power-input"].summary,
        res["power-input"].summary,
    )

    def bus_error_and_power_low(p) -> None:
        chip_bus_error(p)
        p[1] &= ~0x02

    res, link, ctx = display_run(["all-on-off", "range", "power-input"], patches={0x9B: first_reading_only(bus_error_and_power_low)})
    check(
        "a bus error together with power that is not good, in the one reading before the first display: the same, and both are named",
        res["all-on-off"].status == "not_run" and "cannot talk to the USB-C chip" in res["all-on-off"].summary and "Power is not good either" in res["all-on-off"].summary and res["range"].status == "not_run" and not DISPLAY_OPS & set(ops(link)) and res["power-input"].status == "fail",
        f"{res['all-on-off'].summary[:200]} / {res['range'].status} {res['power-input'].status} {sorted(DISPLAY_OPS & set(ops(link)))}",
    )

    def bus_error_and_no_chip(p) -> None:  # a record damaged in two places
        chip_bus_error(p)
        p[1] &= ~0x01

    res, link, ctx = display_run(["all-on-off", "range", "power-input"], patches={0x9B: first_reading_only(bus_error_and_no_chip)})
    check(
        "a bus error in a record that also says 'no chip', in the one reading before the first display: the same; the chip flag does not take the fault away",
        res["all-on-off"].status == "not_run" and "cannot talk to the USB-C chip" in res["all-on-off"].summary and res["range"].status == "not_run" and not DISPLAY_OPS & set(ops(link)) and res["power-input"].status == "fail",
        f"{res['all-on-off'].summary[:200]} / {res['range'].status} {res['power-input'].status} {sorted(DISPLAY_OPS & set(ops(link)))}",
    )

    def bus_error_after_all_on(p, link):
        if 0xFF in ops(link):
            chip_bus_error(p)

    def bus_error_in_one_reading_after_all_on():
        seen = []

        def patch(p, link):
            if 0xFF in ops(link):
                seen.append(1)
                if len(seen) == 1:
                    chip_bus_error(p)

        return patch

    res, link, ctx = display_run(["all-on-off", "range", "power-input"], patches={0x9B: bus_error_in_one_reading_after_all_on()})
    check(
        "a bus error in the one reading after a display, gone in the next: that check fails, no later check shows anything, and Supply power fails for it too (its tile cannot say that the contract held)",
        res["all-on-off"].status == "fail" and res["range"].status == "not_run" and res["power-input"].status == "fail" and res["power-input"].summary.startswith("Earlier in this run. At a display:"),
        f"{res['all-on-off'].status} {res['range'].status} {res['power-input'].summary[:200]}",
    )

    res, link, ctx = display_run(["all-on-off", "range", "play-pattern"], patches={0x9B: bus_error_after_all_on})
    check(
        "a bus error to the USB-C chip after a display fails that check, and no later check shows anything",
        res["all-on-off"].status == "fail" and "After the display: The controller cannot talk to the USB-C chip" in res["all-on-off"].summary and res["range"].status == "not_run" and res["play-pattern"].status == "not_run" and 0x08 not in ops(link),
        f"{res['all-on-off'].summary[:160]} / {res['range'].status} {res['play-pattern'].status}",
    )
    all_on_alone = ops(link).count(0xFF)

    def errors_during_all_on(p, link):  # the bus failed for a time and is back: only the count shows it
        if 0xFF in ops(link):
            p[20] = 5

    res, link, ctx = display_run(["all-on-off", "range", "play-pattern"], patches={0x9B: errors_during_all_on})
    check(
        "bus errors to the USB-C chip that came and went during a display fail that check too, and no later check shows anything",
        res["all-on-off"].status == "fail" and "counted 5 errors on the bus to the USB-C chip" in res["all-on-off"].summary and res["range"].status == "not_run" and res["play-pattern"].status == "not_run" and ops(link).count(0xFF) == all_on_alone and 0x08 not in ops(link),
        f"{res['all-on-off'].summary[:160]} / {res['range'].status} {res['play-pattern'].status} {ops(link).count(0xFF)} vs {all_on_alone}",
    )

    def reset_and_errors_during_all_on(p, link):  # two faults in the one record after the display
        if 0xFF in ops(link):
            p[19], p[20] = 1, 5

    res, link, ctx = display_run(["all-on-off", "range", "power-input"], patches={0x9B: reset_and_errors_during_all_on})
    check(
        "a hard reset of the supply and bus errors in the same record after a display: the check names both, no later check shows anything, and Supply power fails for it (the reset does not hide the bus errors)",
        res["all-on-off"].status == "fail"
        and res["all-on-off"].summary.startswith("The USB-C supply was reset during this check")
        and "Also: The controller counted 5 errors on the bus" in res["all-on-off"].summary
        and res["range"].status == "not_run"
        and res["power-input"].status == "fail"
        and res["power-input"].summary.startswith("Earlier in this run. At a display: The USB-C supply was reset")
        and "5 errors on the bus" in res["power-input"].summary,
        f"{res['all-on-off'].summary[:240]} / {res['range'].status} / {res['power-input'].summary[:240]}",
    )

    def reset_during_all_on(p, link):
        if 0xFF in ops(link):
            p[19] = 1

    res, link, ctx = display_run(["all-on-off", "power-input"], patches={0x9B: reset_during_all_on})
    check(
        "a hard reset of the supply during a display, and a good record at the end: Supply power fails for it and does not say that the contract held",
        res["all-on-off"].status == "fail" and res["power-input"].status == "fail" and res["power-input"].summary.startswith("Earlier in this run. At a display: The USB-C supply was reset"),
        f"{res['all-on-off'].status} / {res['power-input'].summary[:200]}",
    )

    def from_reading(n: int, change):
        """Changes the power input record from its nth reading of the run on (counts stay)."""
        seen = []

        def patch(p, link):
            seen.append(1)
            if len(seen) >= n:
                change(p)

        return patch

    def reset_and_errors(p) -> None:
        p[19], p[20] = 1, 5

    # all-on-off reads the record twice (before and after its display): the third reading is the one before the next display
    res, link, ctx = display_run(["all-on-off", "range", "play-pattern", "power-input"], patches={0x9B: from_reading(3, reset_and_errors)})
    check(
        "a hard reset and bus errors counted BETWEEN two displays (after one check ended, before the next began): the next check shows nothing, no later check shows anything, and Supply power fails for it",
        res["all-on-off"].status == "pass"
        and res["range"].status == "not_run"
        and "The power input counted a hard reset of the USB-C supply and 5 errors on the bus to the USB-C chip" in res["range"].summary
        and res["play-pattern"].status == "not_run"
        and ops(link).count(0xFF) == all_on_alone
        and 0x08 not in ops(link)
        and res["power-input"].status == "fail"
        and res["power-input"].summary.startswith("Earlier in this run. The power input counted a hard reset"),
        f"{res['all-on-off'].status} / {res['range'].summary[:200]} / {ops(link).count(0xFF)} vs {all_on_alone} / {res['power-input'].summary[:200]}",
    )

    def drop(p) -> None:
        p[19] = 1

    res, link, ctx = display_run(["all-on-off", "power-input"], patches={0x9B: from_reading(3, drop)})
    check(
        "a hard reset counted after the last display, before Supply power reads: Supply power fails for it",
        res["all-on-off"].status == "pass" and res["power-input"].status == "fail" and "The power input counted a hard reset of the USB-C supply since the last display" in res["power-input"].summary,
        f"{res['all-on-off'].status} / {res['power-input'].summary[:200]}",
    )

    def reset_after_first_step(p, link):  # the supply is reset at the first, dimmest step of the range check
        if 0xFF in ops(link):
            p[19] = 1

    res, link, ctx = display_run(["range", "power-input"], patches={0x9B: reset_after_first_step})
    check(
        "a hard reset counted at the first step of the brightness range check: no brighter step is shown, the check fails, and Supply power fails for it",
        res["range"].status == "fail" and ops(link).count(0xFF) == 1 and "reset" in res["range"].summary and res["power-input"].status == "fail",
        f"{res['range'].summary[:200]} / {ops(link).count(0xFF)} all-on / {res['power-input'].status}",
    )
    res, link, ctx = display_run(["range", "power-input"])
    check(
        "with a quiet power input the range check shows its five steps and reads the power input before each brighter one",
        res["range"].status == "pass" and ops(link).count(0xFF) == 5 and ops(link).count(0x9B) >= 2 + 4 + 1,
        f"{res['range'].status} {res['range'].summary[:120]} / {ops(link).count(0xFF)} all-on, {ops(link).count(0x9B)} power reads",
    )

    def at_reading(n: int, change):
        """Changes the power input record at its nth reading of the run only: the reading after it is good again."""
        seen = []

        def patch(p, link):
            seen.append(1)
            if len(seen) == n:
                change(p)

        return patch

    def not_good(p) -> None:
        p[1] &= ~0x02

    def no_chip(p) -> None:
        p[1] &= ~0x01

    def contradicts(p) -> None:
        p[1] ^= 0x10

    def refused_at(n: int):
        seen = []

        def raw(reply: bytes) -> bytes:
            seen.append(1)
            return bytes([0x9B, 1]) + b"busy (test)" if len(seen) == n else reply

        return raw

    # The range check reads the record before its display (reading 1), then before each brighter step: reading 2 is the one before range 5.
    for name, how, words in (
        ("power good low", {"patches": {0x9B: at_reading(2, not_good)}}, "supply is not good"),
        ("no answer from the USB-C chip", {"patches": {0x9B: at_reading(2, no_chip)}}, "chip did not answer"),
        ("a record that contradicts itself", {"patches": {0x9B: at_reading(2, contradicts)}}, "contradicts itself"),
        ("a refused read of the power input", {"raw": {0x9B: refused_at(2)}}, "could not be read"),
    ):
        res, link, ctx = display_run(["range", "play-pattern", "power-input"], **how)
        check(
            f"{name} at ONE reading between two steps of the range check, and a good record after it: no brighter step is shown, no later check shows anything, and Supply power fails for it",
            res["range"].status == "fail"
            and words in res["range"].summary
            and ops(link).count(0xFF) == 1
            and res["play-pattern"].status == "not_run"
            and 0x08 not in ops(link)
            and res["power-input"].status == "fail"
            and res["power-input"].summary.startswith("Earlier in this run. Between two displays of one check:"),
            f"{res['range'].summary[:200]} / {ops(link).count(0xFF)} all-on / {res['play-pattern'].status} / {res['power-input'].summary[:160]}",
        )

    def reset_after_first_trial(p, link):  # the supply is reset while the first trial of Play pattern runs
        if 0x08 in ops(link):
            p[19] = 1

    res, link, ctx = display_run(["play-pattern", "power-input"], patches={0x9B: reset_after_first_trial})
    check(
        "a hard reset counted during the first trial of Play pattern: the second trial and the all-on after it are not sent, the check fails, and Supply power fails for it",
        res["play-pattern"].status == "fail" and ops(link).count(0x08) == 1 and 0xFF not in ops(link) and "reset" in res["play-pattern"].summary and res["power-input"].status == "fail",
        f"{res['play-pattern'].summary[:200]} / {ops(link).count(0x08)} trials, {ops(link).count(0xFF)} all-on / {res['power-input'].status}",
    )
    res, link, ctx = display_run(["play-pattern"])
    check(
        "with a quiet power input Play pattern shows its two trials and the all-on, and reads the power input before the second trial and before the all-on",
        res["play-pattern"].status in ("pass", "check") and (res["play-pattern"].status == "check" or (ops(link).count(0x08) == 2 and ops(link).count(0xFF) == 1 and ops(link).count(0x9B) >= 2 + 2)),
        f"{res['play-pattern'].status} {res['play-pattern'].summary[:120]} / {ops(link).count(0x08)} trials, {ops(link).count(0xFF)} all-on, {ops(link).count(0x9B)} power reads",
    )
    res, link, ctx = display_run(["all-on-off", "range"], sim_options={"uniform": True, "features": ((1 << 21) - 1) & ~(1 << 16)})
    check(
        "a 10-10 v2 whose firmware does not list the power input record (feature bit 16): a drop of the supply could not be seen, so nothing is shown",
        res["all-on-off"].status == "not_run" and "feature bit 16" in res["all-on-off"].summary and res["range"].status == "not_run" and not DISPLAY_OPS & set(ops(link)) and 0x9B not in ops(link),
        f"{res['all-on-off'].status}: {res['all-on-off'].summary[:160]} / {sorted(DISPLAY_OPS & set(ops(link)))}",
    )

    def old_errors(p, link):  # errors counted before the run, none during it
        p[20] = 5

    res, link, ctx = display_run(["all-on-off"], patches={0x9B: old_errors})
    check("bus errors counted before the run, and none during a display, do not fail the display", res["all-on-off"].status == "pass", res["all-on-off"].summary[:160])

    def count_full(p, link):  # the firmware's count stops at 65535
        p[20:22] = b"\xff\xff"

    res, link, ctx = display_run(["all-on-off", "range", "power-input"], patches={0x9B: count_full})
    check(
        "a full count of bus errors: one more error could not be seen, so nothing is shown, and Supply power fails",
        res["all-on-off"].status == "not_run" and "count of errors on the bus to the USB-C chip is full" in res["all-on-off"].summary and res["range"].status == "not_run" and not DISPLAY_OPS & set(ops(link)) and res["power-input"].status == "fail",
        f"{res['all-on-off'].summary[:140]} {sorted(DISPLAY_OPS & set(ops(link)))} {res['power-input'].status}",
    )
    bench = records.decode_power_input(bytes([0x9B, 0]) + bytes.fromhex("01 0f 00 02 03 91 2b 22 7f 03 00 00 00 00 00 00 00 00 00 00 00 00 00 00"))
    check(
        "the counts that are full are named, each one, and a record with none full gives nothing",
        checks._power_counts_full(bench) == ""
        and "power-good drops and of hard resets is full" in checks._power_counts_full(dict(bench, power_good_drops=255, hard_resets=255))
        and "errors on the bus to the USB-C chip is full" in checks._power_counts_full(dict(bench, i2c_errors=65535)),
        checks._power_counts_full(dict(bench, power_good_drops=255, hard_resets=255)),
    )
    check(
        "the one rule for a record that cannot be trusted: the bench record passes it; a state the script does not know, and a contract of 0 V, do not",
        checks._power_record_fault(bench) == ""
        and "does not know (200)" in checks._power_record_fault(dict(bench, pd_state=200, pd_on=True))
        and "That is not a contract" in checks._power_record_fault(dict(bench, pd_state=4, pd_on=True, contract=True, contract_mv=0, contract_ma=3000)),
    )

    def no_volts_after_all_on(p, link):
        if 0xFF in ops(link):
            p[10:12] = b"\x00\x00"

    res, link, ctx = display_run(["all-on-off", "range"], patches={0x9B: no_volts_after_all_on})
    check(
        "a contract of 0 V in the reading after a display fails that check, and no later check shows anything",
        res["all-on-off"].status == "fail" and "That is not a contract" in res["all-on-off"].summary and res["range"].status == "not_run",
        f"{res['all-on-off'].summary[:200]} / {res['range'].status}",
    )

    def count_went_back(p, link):
        if 0xFF not in ops(link):
            p[20] = 5

    res, link, ctx = display_run(["all-on-off", "range"], patches={0x9B: count_went_back})
    check(
        "a count of bus errors that went back during a display is not a count of 65531 errors: the check fails and says that it cannot tell",
        res["all-on-off"].status == "fail" and "went back during this check" in res["all-on-off"].summary and "65" not in res["all-on-off"].summary and res["range"].status == "not_run",
        res["all-on-off"].summary[:200],
    )

    def contradiction_after_all_on(p, link):
        if 0xFF in ops(link):
            p[1] &= ~0x20  # a contract, and "Power Delivery on" clear

    res, link, ctx = display_run(["all-on-off", "range"], patches={0x9B: contradiction_after_all_on})
    check(
        "a power input record that contradicts itself after a display fails that check, and no later check shows anything",
        res["all-on-off"].status == "fail" and "contradicts itself" in res["all-on-off"].summary and res["range"].status == "not_run" and ops(link).count(0xFF) == all_on_alone,
        f"{res['all-on-off'].summary[:200]} / {res['range'].status}",
    )

    def running_after_first_stop(p, link):  # the first Stop leaves the display on, the second ends it
        if ops(link).count(0x30) == 1:
            p[7] |= 1

    res, link, ctx = display_run(["colors-gray"], patches={0x1E: running_after_first_stop})
    check(
        "a display that only the second Stop ended: the check fails, and the arena is not reported as lit",
        res["colors-gray"].status == "fail" and "still runs after Stop" in res["colors-gray"].summary and not ctx.state.get("display_left_on") and not ctx.state.get("own_display") and ops(link).count(0x30) == 2,
        f"{res['colors-gray'].summary[:140]} {ops(link).count(0x30)}",
    )

    res, link, ctx = display_run(DISPLAY_IDS + ["panel-replies"])
    ctx_caps = (ctx.state.get("info") or {}).get("capability", 0)
    sub = copy.deepcopy(cat)
    for c in sub["checks"]:
        c["built"] = c["built"] and c["id"] in SHOWN | set(DISPLAY_IDS)
    link = PatchLink(SimLink({"uniform": True, "upMs": 1000}))
    try:
        ctx = checks.Context(link, dict(DISPLAY_ANSWERS))

        class NoHealth(dict):  # the state as it is, with the health capability taken away once the firmware record is read
            def __setitem__(self, k, v):
                super().__setitem__(k, v)
                if k == "fw" and isinstance(v, dict):  # the firmware record is asked for only with that capability
                    info = self["info"]
                    super().__setitem__("info", dict(info, capability=info.get("capability", 0) & ~records.CAP_HEALTH))

        ctx.state = NoHealth(ctx.state)
        res = checks.run_checks(ctx, sub)
    finally:
        link.close()
    check(
        "firmware without a health record (the test ran with it first): nothing is shown, because a restart could not be seen",
        bool(ctx_caps & records.CAP_HEALTH) and all(res[k].status == "not_run" for k in DISPLAY_IDS) and "health record" in res["range"].summary and not DISPLAY_OPS & set(ops(link)),
        f"{ctx_caps:#x} {res['range'].summary[:100]} {sorted(DISPLAY_OPS & set(ops(link)))}",
    )
    reads_seen["n"] = 0

    def far_and_slow(p, link):  # the 10th read comes 0.31 s after the 9th and is 19 frames on: not possible at 40 frames per second
        reads_seen["n"] += 1
        if reads_seen["n"] == 10:
            time.sleep(0.27)
            p[0:2] = ((int.from_bytes(link.last_pos, "little") + 19) % 20).to_bytes(2, "little")
        link.last_pos = bytes(p[0:2])

    res, link, ctx = display_run(["play-pattern"], patches={0x72: far_and_slow})
    check("a step of 19 frames between two reads 0.3 s apart is a step backward: FAIL, not CHECK", res["play-pattern"].status == "fail" and "went backward" in res["play-pattern"].summary, res["play-pattern"].summary)

    def lit_missing_and_stays(p, link):  # no fresh sample while all-on is shown; 1320 mA after all-off
        if 0x00 in ops(link):
            set_supply(p, 1320)
        elif 0xFF in ops(link):
            for i in range(p[10]):
                p[11 + 7 * i + 6] |= 0x04
        else:
            set_supply(p, 900)

    res, link, ctx = display_run(["all-on-off"], patches={0x97: lit_missing_and_stays}, person=says(True))
    check("a current that stays up after all-off fails also when the all-on reading is missing and a person says yes", res["all-on-off"].status == "fail" and "did not go dark" in res["all-on-off"].summary, res["all-on-off"].summary)

    def lit_missing(p, link):
        if 0xFF in ops(link) and 0x00 not in ops(link):
            for i in range(p[10]):
                p[11 + 7 * i + 6] |= 0x04

    res, link, ctx = display_run(["all-on-off"], patches={0x97: lit_missing}, person=says(True))
    check("all-on, all-off with one reading missing is for a person to check, also after a yes", res["all-on-off"].status == "check" and "at every step" in res["all-on-off"].summary, res["all-on-off"].summary)

    def one_level_missing(p, link):  # the frame of bank 2 gives no fresh sample
        if ops(link).count(0x32) == 4:
            for i in range(p[10]):
                p[11 + 7 * i + 6] |= 0x04

    res, link, ctx = display_run(["colors-gray"], patches={0x97: one_level_missing}, person=says(True))
    check("color banks with one reading missing are not judged by the rest: CHECK, also after a yes", res["colors-gray"].status == "check" and "for every frame" in res["colors-gray"].summary, res["colors-gray"].summary)

    # what the script starts it also ends
    def link_dies_after_all_on(p, link):
        link.dead.add(0x97)

    for real in (False, True):
        res, link, ctx = display_run(["all-on-off", "range"], patches={0xFF: link_dies_after_all_on}, dead=set(), simulated=not real)
        after = ops(link)[ops(link).index(0xFF) + 1 :]
        check(
            f"a link that fails while all-on is shown ({'a real port: after it only Stop and the mode record that confirms it are sent' if real else 'the simulated controller goes on'}): the check fails and Stop is sent",
            res["all-on-off"].status == "fail" and 0x30 in after and not ctx.state.get("own_display") and not ctx.state.get("display_left_on") and (after == [0x97, 0x30, 0x1E] and res["range"].status == "not_run" if real else True),
            f"{[hex(o) for o in after[:6]]} {res['all-on-off'].summary}",
        )
    res, link, ctx = display_run(["range", "play-pattern"], dead={0x30}, simulated=False)
    check(
        "Stop that gets no answer on a real port: the check fails, says that the arena may still show light, and the next display check is not run",
        res["range"].status == "fail" and "MAY STILL SHOW LIGHT" in res["range"].summary and ctx.state.get("display_left_on") and res["play-pattern"].status == "not_run" and 0x08 not in ops(link) and ops(link).count(0x30) >= 2,
        f"{res['range'].summary[:160]} {ops(link).count(0x30)}",
    )

    def still_running_after_stop(p, link):
        if 0x30 in ops(link):
            p[7] |= 1

    res, link, ctx = display_run(["range", "play-pattern"], patches={0x1E: still_running_after_stop})
    check(
        "Stop that is taken while the mode record still shows a display: the check fails and says that the arena may still show light",
        res["range"].status == "fail" and "MAY STILL SHOW LIGHT" in res["range"].summary and ctx.state.get("display_left_on") and "a display still runs after Stop" in (ctx.state.get("link_failed") or ""),
        f"{res['range'].summary[:160]} {ctx.state.get('link_failed')}",
    )
    res, link, ctx = display_run(["range", "play-pattern"], patches={0x1E: still_running_after_stop}, simulated=False)
    check("after that, on a real port, no other display check shows anything", res["play-pattern"].status == "not_run" and 0x08 not in ops(link), res["play-pattern"].summary)

    # Ctrl-C while the script stops its display. Once: the end of the check stops it. Twice: that
    # Stop is interrupted too, and the runner's own last step sends Stop.
    for times in (1, 2):
        interrupted = {"n": 0}

        def ctrl_c_at_stop(reply, times=times, interrupted=interrupted):
            interrupted["n"] += 1
            if interrupted["n"] <= times:
                raise KeyboardInterrupt
            return reply

        tmp = Path(tempfile.mkdtemp(prefix="bringup-display-"))
        try:
            sub = copy.deepcopy(cat)
            for c in sub["checks"]:
                c["built"] = c["built"] and c["id"] in SHOWN | {"range", "hardware-record"}
            link = PatchLink(SimLink({"uniform": True, "upMs": 1000}), raw={0x30: ctrl_c_at_stop})
            args = bringup.argparse.Namespace(rigs_dir=tmp, save_record=False, yes=True, no_open=True)
            answers = dict(DISPLAY_ANSWERS, rig="r", by="b", have=[], person=False)
            stopped_by = None
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                try:
                    bringup.run(args, sub, answers, link)
                except KeyboardInterrupt:
                    stopped_by = "ctrl-c"
            tail = ops(link)[-2:]
            trace_lines = [json.loads(ln) for run in (tmp / "r" / "reports").iterdir() for ln in (run / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
            stops = sum(1 for ln in trace_lines if ln.get("tx") == "30")
            if times == 1:
                check(
                    "Ctrl-C while the check sends Stop: the run ends, and before it does the check sends Stop again and reads that no display runs",
                    stopped_by == "ctrl-c" and ops(link).count(0x30) == 2 and tail == [0x30, 0x1E] and stops == 2,
                    f"{stopped_by} {[hex(o) for o in ops(link)[-4:]]} {stops}",
                )
            else:
                check(
                    "Ctrl-C again at that Stop: on its way out the script sends Stop once more and reads that no display runs, and the trace file has both",
                    stopped_by == "ctrl-c" and ops(link).count(0x30) == 3 and tail == [0x30, 0x1E] and stops == 3 and "at the end" in trace_lines[-4].get("what", "") and "after that Stop" in trace_lines[-2].get("what", ""),
                    f"{stopped_by} {[hex(o) for o in ops(link)[-4:]]} {stops} {trace_lines[-4:]}",
                )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # the request of a streamed frame: its echo is 0x32
    stream_ctx = known(checks.Context(RawLink(lambda f: bytes([0x30, 0])), {}))
    try:
        stream_ctx.ask(m.stream_frame(bytes(4 + 20 * 203)), "frame")
        echo_ok = False
    except LinkError as e:
        echo_ok = "not 0x32" in str(e)
    check("a reply to a streamed frame that echoes another command is refused (the library says what the reply echoes)", echo_ok and stream_ctx.trace[0]["tx"].endswith("and 4058 more bytes"), str(stream_ctx.trace[0])[:200])
    # a request of the library that is not one frame for one reply is not taken
    taken = []
    named = checks._request(m.set_pattern_filename(1, "a.pat"))
    check("a request gives its command (the opcode first), and the opcode the reply must echo", named[1] == 0x83 and named[0][0] == 0x83, str(named))
    not_requests = []
    for what_, thing in (("bytes", bytes([0xFF, 3])), ("the command bytes of a request", m.set_dio34_pwm(3, 500).command)):
        raw_ctx = known(checks.Context(ScriptLink(lambda f: taken.append(bytes(f)) or b""), {}), features=0)
        try:
            raw_ctx.ask(thing, what_)
            not_requests.append(what_)
        except TypeError:
            pass
    check("bytes are not taken in place of a request of the library (they would carry no requirement), and nothing is written", not_requests == [] and taken == [], f"{not_requests} {taken}")

    # what the library says a command needs, at the one place every request passes
    def needs_ctx(features: int, capability: int = 0xE3, flags: int = 0xAC, ver: int = 2):
        sent_ = []
        c = known(checks.Context(ScriptLink(lambda f: sent_.append(bytes(f)) or bytes(16)), {}), features, capability, flags, ver)
        return c, sent_

    def held(c, request) -> str:
        try:
            c.ask(request, "a command")
            return ""
        except checks.Unsupported as e:
            return str(e)

    all_features = (1 << 20) - 1
    c, sent_ = needs_ctx(all_features & ~(1 << 14))
    why = [held(c, m.get_dio34_pwm()), held(c, m.set_dio34_pwm(3, 500)), held(c, m.all_on(3)), held(c, m.stream_frame(bytes(4 + 20 * 203)))]
    check(
        "firmware without the range byte: the PWM commands, all-on and a streamed frame are not sent (the library requires the feature), and the reason names it",
        all("feature RANGE" in w for w in why) and sent_ == [],
        f"{why} {sent_}",
    )
    c, sent_ = needs_ctx(all_features & ~(1 << 9) & ~(1 << 14))
    check("both features of a command missing: both are named", "DIO34_PWM" in held(c, m.get_dio34_pwm()) and "RANGE" in held(c, m.get_dio34_pwm()) and sent_ == [], held(c, m.get_dio34_pwm()))
    c, sent_ = needs_ctx(all_features, capability=0xE3 & ~0x20)
    check("a capability the controller does not report: the command is not sent", "capability IO_EXT" in held(c, m.get_dio_role()) and sent_ == [], held(c, m.get_dio_role()))
    c, sent_ = needs_ctx(all_features, flags=0xAC & ~0x80)
    check("a flag of the firmware version record that is not set: the command is not sent", "firmware flag DIO34" in held(c, m.get_dio34()) and sent_ == [], held(c, m.get_dio34()))
    c, sent_ = needs_ctx(all_features, ver=1)
    check("a firmware version record of an older version: the command that came with version 2 is not sent", "version 2" in held(c, m.get_active_rows()) and sent_ == [], held(c, m.get_active_rows()))
    c, sent_ = needs_ctx(all_features)
    c.state["fw"] = None
    check("no firmware version record at all: a command that needs one of its flags is not sent", "firmware flag DIO34" in held(c, m.get_dio34()) and sent_ == [], held(c, m.get_dio34()))
    c, sent_ = needs_ctx(all_features)
    ok_all = [held(c, r) for r in (m.get_dio34_pwm(), m.all_on(3), m.get_dio_role(), m.get_dio34(), m.get_active_rows(), m.get_health(), m.stop_display())]
    check("a controller that reports everything: nothing is held back", ok_all == [""] * 7 and len(sent_) == 7, f"{ok_all} {len(sent_)}")
    bad = checks._bad_argument(m.all_on(3), bytes([7]))
    c, sent_ = needs_ctx(all_features)
    c.ask(bad, "all-on with range 7 (must be refused)")
    c2, sent2_ = needs_ctx(all_features & ~(1 << 14))
    check(
        "a command with an argument the library does not build (range 7) is made from bytes and keeps the requirement of its command: sent with the range feature, held back without it",
        sent_ == [bytes([0xFF, 7])] and bad.command == bytes([m.Opcode.ALL_ON, 7]) and "feature RANGE" in held(c2, bad) and sent2_ == [],
        f"{sent_} {held(c2, bad)} {sent2_}",
    )
    c, sent_ = needs_ctx(all_features)
    c.state.pop("info")
    before = [held(c, m.get_dio34_pwm()), held(c, m.get_operating_mode()), held(c, m.get_controller_info())]
    check(
        "before the controller info is read: a command that requires something is not sent, the controller info itself is",
        "was not read" in before[0] and "was not read" in before[1] and before[2] == "" and sent_ == [bytes([0xC2])],
        f"{before} {sent_}",
    )
    c, sent_ = needs_ctx(0, capability=0, flags=0)
    c.state["own_display"] = c.state["own_outputs"] = c.state["own_mode"] = True
    c.last_stop()
    c.last_outputs_off()
    c.last_standard()
    check(
        "the last resorts are sent whatever the firmware reports: Stop, the seven requests of the outputs, Standard, each with its read-back",
        [f[0] for f in sent_] == [0x30, 0x1E, 0xAE, 0xAC, 0xAC, 0xA0, 0xAF, 0xAD, 0xA1, 0x1D, 0x1E],
        str([hex(f[0]) for f in sent_]),
    )
    # the last resorts do not build their commands when they are needed
    c, sent_ = needs_ctx(all_features)
    c.state["own_display"] = c.state["own_outputs"] = c.state["own_mode"] = True
    real_builders = {name: getattr(m, name) for name in ("stop_display", "get_operating_mode", "set_operating_mode", "set_dio34", "set_dio_role", "set_ao_voltage", "get_dio34", "get_dio_role", "get_ao_voltage")}

    def broken(*a, **k):
        raise RuntimeError("a builder of the library fails (test)")

    try:
        for name in real_builders:
            setattr(m, name, broken)
        c.last_stop()
        c.last_outputs_off()
        c.last_standard()
        raised = ""
    except RuntimeError as e:
        raised = str(e)
    finally:
        for name, fn in real_builders.items():
            setattr(m, name, fn)
    check(
        "builders of the library that fail at the end of a run: the last resorts still send all eleven requests (they were built when the run began)",
        raised == "" and [f[0] for f in sent_] == [0x30, 0x1E, 0xAE, 0xAC, 0xAC, 0xA0, 0xAF, 0xAD, 0xA1, 0x1D, 0x1E],
        f"{raised} {[hex(f[0]) for f in sent_]}",
    )

    # the questions at the start
    def display_answer(reply, **kw) -> dict:
        return typed({"arena idle": "y", "show light": reply}, lambda: bringup.gather_answers(namespace(**kw)))

    check("Enter alone at the display question means no", display_answer("")["display"] is False and display_answer(EOFError())["display"] is False)
    check("a typed y allows the display checks, and a person at the terminal can be asked what the arena shows", display_answer("y")["display"] is True and display_answer("y")["person"] is True)
    check("--display allows them without the question", display_answer(EOFError(), display=True)["display"] is True)
    with contextlib.redirect_stdout(io.StringIO()):
        not_asked = bringup.gather_answers(namespace(yes=True, display=True))
    check("with --yes nobody is asked what the arena shows", not_asked["display"] is True and not_asked["person"] is False)
    looks = [typed({"did not look": reply}, lambda: bringup.ask_look("Is every panel lit?")) for reply in ("y", "n", "", EOFError())]
    check("a look question: y is yes, n is no, Enter or no answer is 'did not look'", looks == [True, False, None, None], str(looks))
    rc, out, _ = run_bringup(["--help"], Path(tempfile.gettempdir()) / "bringup-help-unused")
    check("--help names --display and says what it allows", rc == 0 and "--display" in out and "ends each display it starts" in out, out[-500:])
    for k, v in slow.items():
        setattr(checks, k, v)


@section(75, timed=True)
def test_kit() -> None:
    # ── 4e. the checks of the test kit, Stop, the range limits, the mode rules, health and the card ──
    print("== the test kit: outputs and inputs")

    # consent, and what comes first
    res, link, ctx = kit_run(KIT_IDS + ["stop"], answers={**KIT_ANSWERS, "kit": None})
    check(
        "without --kit no check of the kit runs, each says how to allow it, and no output command is sent",
        all(res[k].status == "not_run" and "--kit plain" in res[k].summary for k in KIT_IDS + ["stop"]) and not {0xA0, 0xA3, 0xAA, 0xAC, 0xAE, 0x92} & set(ops(link)),
        summaries(res, KIT_IDS),
    )
    res, link, ctx = kit_run(KIT_IDS, answers={**KIT_ANSWERS, "board": None})
    check(
        "with --kit and no board named nothing is driven: the board check comes first",
        all(res[k].status == "not_run" and "board check" in res[k].summary for k in KIT_IDS) and not {0xA0, 0xA3, 0xAA, 0xAC, 0xAE, 0x92} & set(ops(link)),
        summaries(res, KIT_IDS),
    )

    def no_port_roles(p: bytearray) -> None:
        p[1] &= ~0x20

    res, link, ctx = kit_run(KIT_IDS, patches={0xC2: no_port_roles})
    check(
        "firmware that does not list the port roles: nothing is driven, because the ports cannot be made inputs first",
        all(res[k].status == "not_run" for k in KIT_IDS) and "cannot make every port an input" in res["cabling"].summary and not {0xA0, 0xAA, 0xAC, 0xAE, 0x92} & set(ops(link)),
        summaries(res, KIT_IDS),
    )

    # the whole kit, a tee on Analog In 2
    res, link, ctx = kit_run(KIT_IDS + ["health"])
    check("with the kit and a tee every check of the kit passes", all(res[k].status == "pass" for k in KIT_IDS), summaries(res, KIT_IDS))
    first = [bytes(f) for f in link.sent if f[0] in (0xA0, 0xA3, 0xAA, 0xAC, 0xAE, 0x92)][:4]
    check(
        "the first commands that touch an output make Digital IO 3 and 4 inputs, then ports 1 and 2, then Analog Out 0 V",
        first == [cmd.set_dio34(records.DIO34_INPUTS), cmd.set_dio_role(1, records.ROLE_IN), cmd.set_dio_role(2, records.ROLE_IN), cmd.set_ao_voltage(0)],
        str([f.hex(" ") for f in first]),
    )
    check("the run leaves all four ports as inputs and Analog Out at 0 V, and knows it", left(link) == SAFE and not ctx.state.get("own_outputs") and not ctx.state.get("outputs_left_on"), str(left(link)))
    check("the two ends of a cable are never outputs at the same time", not both_ends(link))
    check("the cabling check records what it found", ctx.state.get("kit") == {"ao_ai1": True, "ao_ai2": True, "d1_d3": True, "d2_d4": True}, str(ctx.state.get("kit")))
    check("the health check runs last, after the checks of the kit", list(res)[-1] == "health" and res["health"].status == "pass", f"{list(res)[-3:]} {res['health'].summary}")
    ao_levels = sorted({int.from_bytes(f[1:3], "little") for f in link.sent if f[0] == 0xA0})
    check("Analog Out is set to each of its five levels and to the 4.5 V of the cabling check, and to no level above 5 V", ao_levels == [0, 1000, 2500, 3000, 4000, 4500, 5000], str(ao_levels))
    pwm_table = res["dio-34-pwm"].table["rows"]
    check("the PWM check times the pulses of a 100 ms period on the other end of each cable, and sees the port with duty 0 stay low", len(pwm_table) == 4 and all(row[-1] == "ok" for row in pwm_table) and "pulses of" in pwm_table[0][2] and "Digital IO 2 low" in pwm_table[0][2] and re.search(r"Digital IO 2: \d+ pulses of", pwm_table[1][2]) is not None, str(pwm_table))

    # the kit as it can be connected
    res, link, ctx = kit_run(KIT_IDS[:3], sim={"tee": False})
    check(
        "no tee: the cabling check passes and says that Analog In 2 does not follow, and the analog checks judge Analog In 1 only",
        res["cabling"].status == "pass" and ctx.state["kit"]["ao_ai2"] is False and any("light sensor" in n for n in res["cabling"].notes) and res["analog-out"].status == "pass" and res["analog-out"].table["rows"][0][3] == "not connected to Analog Out" and res["analog-in"].status == "pass" and res["analog-in"].summary.startswith("Analog In 1 read"),
        summaries(res, KIT_IDS[:3]),
    )
    res, link, ctx = kit_run(KIT_IDS[:5], sim={"noCable": "d2"})
    check(
        "the cable from Digital IO 2 to 4 is missing: the cabling check fails and names it, the Digital IO checks do not run, the analog checks still do",
        res["cabling"].status == "fail" and "1 of the 3 connections" in res["cabling"].summary and "Digital IO 2 to Digital IO 4" in res["cabling"].summary and all(res[k].status == "not_run" and "from Digital IO 2 to Digital IO 4" in res[k].summary for k in ("dio-12-out", "dio-12-in")) and res["analog-out"].status == "pass" and left(link) == SAFE,
        summaries(res, KIT_IDS[:5]),
    )
    res, link, ctx = kit_run(KIT_IDS[:4], sim={"noCable": "ao"})
    check(
        "the cable from Analog Out is missing: the cabling check names it, and no check of the kit runs (the script does not know where Analog Out goes)",
        res["cabling"].status == "fail" and "Analog Out to Analog In 1" in res["cabling"].summary and all(res[k].status == "not_run" for k in ("analog-out", "analog-in", "dio-12-out")),
        summaries(res, KIT_IDS[:4]),
    )
    res, link, ctx = kit_run(KIT_IDS[:4], sim={"swap": True})
    check(
        "the two Digital IO cables swapped: the cabling check says so, and no Digital IO check runs",
        res["cabling"].status == "fail" and "swapped" in res["cabling"].summary and res["dio-12-out"].status == "not_run" and left(link) == SAFE,
        summaries(res, KIT_IDS[:4]),
    )
    res, link, ctx = kit_run(["cabling"], sim={"aoMode": 1})
    check(
        "Analog Out left in frame-number mode by another program: the script sets it to programmable, says so, and goes on",
        res["cabling"].status == "pass" and cmd.set_ao_mode(0) in [bytes(f) for f in link.sent] and any("followed the frame number" in v for _k, v in res["cabling"].details),
        f"{res['cabling'].summary} {res['cabling'].details}",
    )
    res, link, ctx = kit_run(["cabling"])
    check("Analog Out in programmable mode: its mode is not touched", res["cabling"].status == "pass" and 0xA3 not in ops(link))

    # a person at the terminal
    asked: list[str] = []

    def says(answer: bool):
        def person(question: str) -> bool:
            asked.append(question)
            return answer

        return person

    res, link, ctx = kit_run(KIT_IDS[:3], person=says(False))
    check(
        "a person who does not confirm the kit: the ports were made safe before the question, nothing is driven, and the other checks do not run",
        res["cabling"].status == "not_run" and "did not confirm" in res["cabling"].summary and len(asked) == 1 and "Digital IO 1" in asked[0] and "Analog Out" in asked[0] and not drove(link) and left(link) == SAFE and all(res[k].status == "not_run" and "cabling check did not finish" in res[k].summary for k in KIT_IDS[1:3]),
        f"{summaries(res, KIT_IDS[:3])} {drove(link)}",
    )
    del asked[:]
    res, link, ctx = kit_run(["cabling"], person=says(True))
    check("a person who confirms the kit: the cabling check goes on and passes", res["cabling"].status == "pass" and len(asked) == 1 and drove(link), res["cabling"].summary)

    # the safe state cannot be made, or cannot be read
    def role1_stuck(p: bytearray) -> None:
        p[0] = 2

    res, link, ctx = kit_run(KIT_IDS[:4], patches={0xAD: role1_stuck})
    check(
        "a port that still reads as an output after it was made an input: the cabling check fails, nothing is driven, and no later check drives",
        res["cabling"].status == "fail" and "reads back as out_programmable after it was made an input" in res["cabling"].summary and "drove nothing" in res["cabling"].summary and not drove(link) and all(res[k].status == "not_run" for k in KIT_IDS[1:4]),
        f"{summaries(res, KIT_IDS[:4])} {drove(link)}",
    )
    res, link, ctx = kit_run(["cabling"], raw={0xA1: refuse("I2C read failed (boot status 0x80)")})
    check(
        "the converter of Analog Out does not answer: the cabling check fails before anything is set",
        res["cabling"].status == "fail" and "could not be read back" in res["cabling"].summary and "I2C read failed" in res["cabling"].summary and not drove(link),
        res["cabling"].summary,
    )

    def no_pair(p: bytearray) -> None:
        p[0] &= ~0x01

    res, link, ctx = kit_run(["cabling"], patches={0xAF: no_pair})
    check("a board that says it has no Digital IO 3 and 4: the cabling check fails, and nothing is driven", res["cabling"].status == "fail" and "no Digital IO 3 and 4" in res["cabling"].summary and not drove(link), res["cabling"].summary)

    # Analog Out
    def ao_reads_high(p: bytearray, link_) -> None:
        if last_ao(link_) == 4000:
            p[0:2] = (4050).to_bytes(2, "little")

    res, link, ctx = kit_run(["cabling", "analog-out"], patches={0xA1: ao_reads_high})
    check("Analog Out that reads back 50 mV off fails, with the level", res["analog-out"].status == "fail" and "4000 mV reads back as 4050 mV" in res["analog-out"].summary and left(link) == SAFE, res["analog-out"].summary)

    def powered_down(p: bytearray, link_) -> None:
        if last_ao(link_) > 0 and len(p) >= 6:
            p[5] = 1

    res, link, ctx = kit_run(["cabling", "analog-out"], patches={0xA1: powered_down})
    check("a converter of Analog Out that reports its output switched off fails", res["analog-out"].status == "fail" and "switched off" in res["analog-out"].summary, res["analog-out"].summary)
    # `aiScale` is the cable: the level at the input's pin, as offset and slope of Analog Out. The
    # firmware reads an input that is not calibrated on its nominal scale (about 100 mV + 1.01 x the pin).
    res, link, ctx = kit_run(["cabling", "analog-out"], sim={"aiScale": [50, 1.035]})
    line = re.search(r"Analog In 1 reads (\d+) mV \+ (\d\.\d+) x Analog Out", res["analog-out"].summary)
    check(
        "an input that is not calibrated and reads as on the bench (about 151 mV + 1.046 x the output) passes, and the line is reported",
        res["analog-out"].status == "pass" and line is not None and abs(int(line.group(1)) - 151) <= 5 and abs(float(line.group(2)) - 1.046) <= 0.005 and "(not calibrated)" in res["analog-out"].summary,
        res["analog-out"].summary,
    )
    res, link, ctx = kit_run(["cabling", "analog-out"], sim={"aiScale": [0, 1.3]})
    check("an input with a slope of 1.3 and more fails", res["analog-out"].status == "fail" and re.search(r"slope of 1\.3\d\d \(expected 0\.90 to 1\.20\)", res["analog-out"].summary) is not None, res["analog-out"].summary)
    res, link, ctx = kit_run(["cabling", "analog-out"], sim={"aiScale": [700, 1.0]})
    check("an input that reads 700 mV and more at 0 V fails", res["analog-out"].status == "fail" and re.search(r"reads [78]\d\d mV with Analog Out at 0 V \(limit 500 mV\)", res["analog-out"].summary) is not None, res["analog-out"].summary)
    res, link, ctx = kit_run(["cabling", "analog-out"], sim={"cal": "both"})
    check("a calibrated input that reads Analog Out passes, and is called calibrated", res["analog-out"].status == "pass" and "(calibrated)" in res["analog-out"].summary, res["analog-out"].summary)
    res, link, ctx = kit_run(["cabling", "analog-out"], sim={"cal": "both", "aiScale": [150, 1.0]})
    check("a calibrated input that reads 150 mV off fails: the limits of a calibrated input are in mV", res["analog-out"].status == "fail" and "is calibrated and reads" in res["analog-out"].summary, res["analog-out"].summary)

    def bent(p: bytearray, link_) -> None:
        if last_ao(link_) == 2500:
            for i in range(p[10]):
                at = 11 + 7 * i
                p[at : at + 2] = (int.from_bytes(p[at : at + 2], "little", signed=True) + 80).to_bytes(2, "little", signed=True)

    res, link, ctx = kit_run(["cabling", "analog-out"], patches={0x97: bent})
    check("readings that do not lie on a line fail", res["analog-out"].status == "fail" and "do not lie on a line" in res["analog-out"].summary, res["analog-out"].summary)

    def clipped(p: bytearray, link_) -> None:
        if last_ao(link_) == 5000:
            for i in range(p[10]):
                p[11 + 7 * i + 6] |= 0x08

    res, link, ctx = kit_run(["cabling", "analog-out"], patches={0x97: clipped})
    check("samples at an end of the converter's range with 5 V on the input fail: the input clips", res["analog-out"].status == "fail" and "The input clips" in res["analog-out"].summary, res["analog-out"].summary)

    # Analog In
    def single_off(p: bytearray) -> None:
        p[0:2] = (int.from_bytes(p[0:2], "little", signed=True) + 300).to_bytes(2, "little", signed=True)

    res, link, ctx = kit_run(["cabling", "analog-in"], patches={0xA4: single_off})
    check("a single reading 300 mV from the mean of the 1 ms samples fails", res["analog-in"].status == "fail" and "do not agree" in res["analog-in"].summary, res["analog-in"].summary)

    def no_flags(p: bytearray) -> None:
        del p[4:]

    res, link, ctx = kit_run(["cabling", "analog-in"], patches={0xA4: no_flags})
    check(
        "a reading of Analog In without its flags does not decode: FAIL, never a PASS as 'not calibrated'",
        res["analog-in"].status == "fail" and "analog inputs: payload too short (4 bytes)" in (ctx.state.get("link_failed") or ""),
        f"{res['analog-in'].summary} / {ctx.state.get('link_failed')}",
    )

    def over(p: bytearray) -> None:
        p[4] |= 0x08

    res, link, ctx = kit_run(["cabling", "analog-in"], patches={0xA4: over})
    check("an input at an end of its range with 0 to 2.5 V on it fails", res["analog-in"].status == "fail" and "at an end of its converter's range" in res["analog-in"].summary, res["analog-in"].summary)

    # the stored calibration (read only: needs no kit)
    res, link, ctx = display_run(["analog-cal-check"])
    check("no calibration stored: CHECK, and it says what to do", res["analog-cal-check"].status == "check" and "Analog In 1 has no stored calibration" in res["analog-cal-check"].summary and "Calibrate in Arena Studio" in res["analog-cal-check"].summary and "Until then Analog In 1 and 2 read on the nominal scale of the board." in res["analog-cal-check"].summary, res["analog-cal-check"].summary)
    res, link, ctx = display_run(["analog-cal-check"], sim_options={"uniform": True, "cal": "both"})
    check("a calibration on the nominal scale passes", res["analog-cal-check"].status == "pass" and res["analog-cal-check"].table["rows"][0][-1] == "within the limits", f"{res['analog-cal-check'].summary} {res['analog-cal-check'].table}")
    res, link, ctx = display_run(["analog-cal-check"], sim_options={"uniform": True, "cal": "both", "calRepeat": True})
    decode_cal = records.decode_analog_cal

    def ch1_not_stored(reply):
        rec = decode_cal(reply)
        if rec:
            rec["channels"][0]["valid"] = False
        return rec

    records.decode_analog_cal = ch1_not_stored
    try:
        res_one, _, _ = display_run(["analog-cal-check"], sim_options={"uniform": True, "cal": "both", "calRepeat": True})
    finally:
        records.decode_analog_cal = decode_cal
    check(
        "the same record read as if Analog In 1 had no stored calibration: CHECK, and only Analog In 1 is said to read on the nominal scale",
        res_one["analog-cal-check"].status == "check" and "repeat its calibration" in res_one["analog-cal-check"].summary and "Until then Analog In 1 reads on the nominal scale of the board." in res_one["analog-cal-check"].summary,
        res_one["analog-cal-check"].summary,
    )
    check("a calibration of Analog In 2 that must be repeated (the flag set on the line): CHECK", res["analog-cal-check"].status == "check" and "repeat its calibration" in res["analog-cal-check"].summary and "the stored calibration stays in force" in res["analog-cal-check"].summary and "nominal scale" not in res["analog-cal-check"].summary, res["analog-cal-check"].summary)

    def gain_off(p: bytearray) -> None:
        p[11:13] = (5600).to_bytes(2, "little")  # Analog In 1, point B: 5.6 V where 5 V was read

    res, link, ctx = display_run(["analog-cal-check"], sim_options={"uniform": True, "cal": "both"}, patches={0xA7: gain_off})
    check("a stored gain 12 % from the nominal one fails", res["analog-cal-check"].status == "fail" and "the gain of Analog In 1 is +12.0 %" in res["analog-cal-check"].summary, res["analog-cal-check"].summary)

    def zero_off(p: bytearray) -> None:
        for at in (5, 9):  # both points of Analog In 1, 150 counts higher
            p[at : at + 2] = (int.from_bytes(p[at : at + 2], "little") + 150 * 16).to_bytes(2, "little")

    res, link, ctx = display_run(["analog-cal-check"], sim_options={"uniform": True, "cal": "both"}, patches={0xA7: zero_off})
    check("a stored zero 150 counts from the nominal one fails", res["analog-cal-check"].status == "fail" and "the zero of Analog In 1 is +150 counts" in res["analog-cal-check"].summary, res["analog-cal-check"].summary)

    def cal_v3(p: bytearray) -> None:
        p[0] = 3

    res, link, ctx = display_run(["analog-cal-check"], patches={0xA7: cal_v3})
    check("a calibration record of another version: CHECK, not a guess", res["analog-cal-check"].status == "check" and "not the one this script knows" in res["analog-cal-check"].summary, res["analog-cal-check"].summary)

    res, link, ctx = display_run(["analog-cal-check"], raw={0xA7: lambda reply: bytes([0xA7, 0])})
    check(
        "an accepted calibration reply with no record is not 'another version': FAIL, the run stops, and it does not become the rig's record",
        res["analog-cal-check"].status == "fail" and "is empty" in res["analog-cal-check"].summary and "does not decode" in (ctx.state.get("link_failed") or "") and bringup.why_not_promote(res, ctx.state, None, NO_RECORD_YET) != "",
        f"{res['analog-cal-check'].status}: {res['analog-cal-check'].summary} / {ctx.state.get('link_failed')}",
    )
    real_cal = m.decode_analog_cal

    def cal_breaks(payload):
        raise RuntimeError("the library broke (test)")

    try:
        m.decode_analog_cal = cal_breaks
        res, link, ctx = display_run(["analog-cal-check"])
    finally:
        m.decode_analog_cal = real_cal
    check(
        "a library that fails on a whole calibration record: FAIL with what failed, not a length that is right called wrong",
        res["analog-cal-check"].status == "fail" and "the library failed on this reply (RuntimeError" in res["analog-cal-check"].summary and "not the 34" not in res["analog-cal-check"].summary and "library failed" in (ctx.state.get("link_failed") or ""),
        f"{res['analog-cal-check'].status}: {res['analog-cal-check'].summary}",
    )

    def no_cal_bit(p: bytearray) -> None:
        p[1] &= ~0x40

    res, link, ctx = display_run(["analog-cal-check"], patches={0xC2: no_cal_bit})
    check("firmware that does not list the calibration: NOT RUN, and the record is not asked for", res["analog-cal-check"].status == "not_run" and 0xA7 not in ops(link), res["analog-cal-check"].summary)

    # Digital IO
    def shorted(p: bytearray) -> None:
        if p[3]:
            p[4] = 1  # Digital IO 4 reads high whenever Digital IO 3 does

    res, link, ctx = kit_run(["cabling", "dio-12-out"], patches={0xAF: shorted})
    check(
        "Digital IO 4 that follows Digital IO 3: cabling fails, and the outputs check does not set the two ports to different levels",
        res["cabling"].status == "fail" and "the port of the other cable" in res["cabling"].summary and res["dio-12-out"].status == "not_run" and not two_outputs(link) and left(link) == SAFE,
        summaries(res, ["cabling", "dio-12-out"]),
    )

    def port2_low(p: bytearray) -> None:
        p[3] = 0

    res, link, ctx = kit_run(["cabling", "dio-12-in"], patches={0xAD: port2_low})
    check(
        "Digital IO 2 that never reads high: the inputs check fails and names the step",
        res["dio-12-in"].status == "fail" and "Digital IO 3, 4 driven low, high: Digital IO 1, 2 read low, low" in res["dio-12-in"].summary and left(link) == SAFE,
        res["dio-12-in"].summary,
    )

    res, link, ctx = kit_run(["cabling", "dio-34"], raw={0xAA: accepted})
    check(
        "a level for Digital IO 3 that is accepted while the pair is inputs fails, and nothing more is driven in the check",
        res["dio-34"].status == "fail" and "took a level for Digital IO 3" in res["dio-34"].summary and left(link) == SAFE,
        res["dio-34"].summary,
    )

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x93: no_periods})
    check(
        "a PWM whose periods the controller does not count fails, and the PWM is off after the check",
        res["dio-34-pwm"].status == "fail" and "counted 0 periods" in res["dio-34-pwm"].summary and left(link) == SAFE,
        res["dio-34-pwm"].summary,
    )

    def no_pwm_bit(p: bytearray) -> None:
        p[10] &= ~0x02  # feature bit 9

    # a library that fails once on a reply of a polling loop: the trace and the check must say the same
    for name, only, cid, nth in (("decode_dio_role", ["cabling", "dio-34-pwm"], "dio-34-pwm", 60), ("decode_analog_samples", ["all-on-off"], "all-on-off", 1)):
        real_dec, seen = getattr(m, name), {"n": 0}

        def once(payload, real_dec=real_dec, seen=seen, nth=nth):
            seen["n"] += 1
            if seen["n"] == nth:
                raise RuntimeError("fails once (test)")
            return real_dec(payload)

        try:
            setattr(m, name, once)
            res, link, ctx = (kit_run if "cabling" in only else display_run)(only, simulated=False)
        finally:
            setattr(m, name, real_dec)
        in_trace = [e for e in ctx.trace if "does not decode" in str(e.get("error", ""))]
        check(
            f"a library decoder that fails once ({name}, call {nth}) during {cid}: the reply is 'does not decode' for the trace and for the check alike, so no PASS, and the run is not whole",
            seen["n"] >= nth and bool(in_trace) and res[cid].status != "pass" and "not decode" in (ctx.state.get("link_failed") or "") and link.end is not None and link.end["d34"] == 0 and not link.end["running"],
            f"{seen} trace errors {len(in_trace)} {res[cid].status}: {res[cid].summary[:120]} / {ctx.state.get('link_failed')} / {link.end}",
        )

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xC2: no_pwm_bit})
    check("firmware without PWM on Digital IO 3 and 4: the PWM check is NOT RUN, and no PWM command is sent", res["dio-34-pwm"].status == "not_run" and not {0x92, 0x93} & set(ops(link)), res["dio-34-pwm"].summary)

    def no_range_bit(p: bytearray) -> None:
        p[10] &= ~0x40  # feature bit 14

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xC2: no_range_bit})
    check(
        "firmware with PWM and without the range byte (older firmware had the two PWM commands the other way round): the PWM check is NOT RUN, and no PWM command is sent",
        res["dio-34-pwm"].status == "not_run" and "brightness range" in res["dio-34-pwm"].summary and not {0x92, 0x93} & set(ops(link)),
        res["dio-34-pwm"].summary,
    )
    # the net under the catalog: a check that the catalog lets start, and a command the library holds back
    pwm_entry = next(c for c in cat["checks"] if c["id"] == "dio-34-pwm")
    real_needs = pwm_entry["needs_bits"]
    pwm_entry["needs_bits"] = [9]
    try:
        res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xC2: no_range_bit})
    finally:
        pwm_entry["needs_bits"] = real_needs
    check(
        "the same firmware with a catalog that lets the PWM check start: its first PWM command is held back, the check FAILS as run in part (it had sent other commands), no PWM command is sent, and the ports are left as inputs",
        res["dio-34-pwm"].status == "fail" and "feature RANGE" in res["dio-34-pwm"].summary and "ran in part" in res["dio-34-pwm"].summary and not {0x92, 0x93} & set(ops(link)) and left(link) == SAFE and not ctx.state.get("own_outputs"),
        f"{res['dio-34-pwm'].status}: {res['dio-34-pwm'].summary} {left(link)}",
    )

    # the link fails while an output is on

    res, link, ctx = kit_run(KIT_IDS[:4], dead=DeadAfter(0xAA, {0xAA}), simulated=False)
    check(
        "a real port: no reply to a level while a port is an output: the check fails, the ports are made inputs all the same, and nothing more is driven",
        res["cabling"].status == "fail" and left(link) == SAFE and not ctx.state.get("outputs_left_on") and not ctx.state.get("own_outputs") and ctx.state.get("link_failed") and all(res[k].status == "not_run" for k in KIT_IDS[1:4]),
        f"{summaries(res, KIT_IDS[:4])} {left(link)}",
    )
    res_left, link, ctx_left = kit_run(KIT_IDS[:4], dead=DeadAfter(0xAA, {0xAA, 0xAE, 0xAC, 0xA0}), simulated=False)
    check(
        "a real port: the commands that turn the outputs off get no reply: the check says in capitals that an output may still be driven, and no later check drives",
        res_left["cabling"].status == "fail" and "MAY STILL BE DRIVEN" in res_left["cabling"].summary and ctx_left.state.get("outputs_left_on") and all(res_left[k].status == "not_run" for k in KIT_IDS[1:4]),
        summaries(res_left, KIT_IDS[:4]),
    )
    tried = [bytes(f) for f in link.sent[-7:]]
    check(
        "the last commands of that run are the ones that turn the outputs off, and their read-backs",
        [f[0] for f in tried] == [0xAE, 0xAC, 0xAC, 0xA0, 0xAF, 0xAD, 0xA1] and tried[0] == cmd.set_dio34(records.DIO34_INPUTS) and tried[3] == cmd.set_ao_voltage(0),
        str([f.hex(" ") for f in tried]),
    )
    check("a run that may have left an output on exits with status 1", bringup.exit_status(0, False, {"outputs_left_on": True}) == 1 and bringup.exit_status(0, False, {"own_outputs": True}) == 1 and bringup.exit_status(0, False, {}) == 0)
    check(
        "the report says what the kit checks left, in each case",
        "COULD NOT CONFIRM" in report._kit_said({"kit": "plain"}, {"outputs_left_on": True}) and "not allowed (--kit)" in report._kit_said({"kit": ""}, {}) and "left as inputs" in report._kit_said({"kit": "plain"}, {"kit": {}}) and "did not finish" in report._kit_said({"kit": "plain"}, {}),
    )
    page = report.build_html({"rig": "r", "by": "b", "when": "w", "link": "l", "simulated": False, "board": "10-10-v2", "rows": None, "have": [], "script": "s", "kit": "plain"}, cat, res_left, ctx_left.trace, ctx_left.state)
    check("the report of that run starts with a card that says an output may still be driven", 0 < page.find("An output may still be driven") < page.find('id="checklist"'))


@section(46)
def stop_range_mode() -> None:
    # ── Stop, the range limits and the mode rules ──
    print("== Stop, range limits, mode rules")
    res, link, ctx = kit_run(["cabling", "stop"])
    stop_rows = res["stop"].table["rows"] if res["stop"].table else []
    check(
        "Stop passes with the kit: display, Analog Out, Digital IO and PWM off, directions kept; all-off leaves the outputs",
        res["stop"].status == "pass" and {r[0] for r in stop_rows} == {"Stop", "Stop with PWM", "All-off"} and all(r[-1] == "ok" for r in stop_rows) and left(link) == SAFE and not ctx.state.get("own_display") and not both_ends(link),
        f"{res['stop'].summary} {[r for r in stop_rows if r[-1] != 'ok']}",
    )
    res, link, ctx = kit_run(["cabling", "stop"], answers={**KIT_ANSWERS, "display": False})
    check("Stop needs the display OK too", res["stop"].status == "not_run" and "--display" in res["stop"].summary and 0x30 not in ops(link), res["stop"].summary)
    res, link, ctx = display_run(["stop"])
    check("Stop needs the kit: without --kit it does not run", res["stop"].status == "not_run" and "--kit plain" in res["stop"].summary, res["stop"].summary)

    def after_stop(link_, op: int) -> bool:
        """True when Stop was sent after the last command `op`."""
        seq = ops(link_)
        return 0x30 in seq and (op not in seq or len(seq) - 1 - seq[::-1].index(0x30) > len(seq) - 1 - seq[::-1].index(op))

    def ao_stays(p: bytearray, link_) -> None:
        if after_stop(link_, 0xA0) and last_ao(link_) > 0:
            p[0:2] = (2500).to_bytes(2, "little")

    res, link, ctx = kit_run(["cabling", "stop"], patches={0xA1: ao_stays})
    check(
        "Analog Out that stays at 2.5 V after Stop fails the Stop check, and the script sets it to 0 V itself",
        res["stop"].status == "fail" and "Stop, Analog Out: reads back 2500 mV" in res["stop"].summary and left(link) == SAFE,
        res["stop"].summary,
    )

    def pwm_stays(p: bytearray, link_) -> None:
        if after_stop(link_, 0x92):
            p[1] |= 0x04
            p[2:4] = (500).to_bytes(2, "little")

    res, link, ctx = kit_run(["cabling", "stop"], patches={0x93: pwm_stays})
    check("a PWM that still runs after Stop fails the Stop check", res["stop"].status == "fail" and "Stop with PWM, PWM: running" in res["stop"].summary and left(link) == SAFE, res["stop"].summary)

    def ended(link_) -> bool:
        """After the run's last display command the script sent Stop, and read the mode record after it."""
        seq = ops(link_)
        last = max(i for i, o in enumerate(seq) if o in (0xFF, 0x08, 0x32))
        return 0x30 in seq[last + 1 :] and 0x1E in seq[last + 1 + seq[last + 1 :].index(0x30) :]

    res, link, ctx = display_run(["range-refused"])
    check(
        "range 7 is refused for all-on and for a streamed frame, with the display unchanged, and the check ends its display",
        res["range-refused"].status == "pass" and bytes([0xFF, 7]) in [bytes(f) for f in link.sent] and ended(link) and not ctx.state.get("own_display"),
        res["range-refused"].summary,
    )
    res, link, ctx = display_run(["range-refused"], raw={0xFF: accepted})
    check("an all-on with range 7 that is accepted fails", res["range-refused"].status == "fail" and "all-on with range 7 was accepted" in res["range-refused"].summary, res["range-refused"].summary)
    res, link, ctx = display_run(["range-refused"], raw={0x32: accepted})
    check("a streamed frame with range 7 that is accepted fails", res["range-refused"].status == "fail" and "a streamed frame whose range byte is 7 was accepted" in res["range-refused"].summary, res["range-refused"].summary)

    res, link, ctx = display_run(["mode-standard"])
    counted = re.search(r"The controller sent (\d+\.\d) frames per second", res["mode-standard"].summary)
    check("Standard mode: the record and 400 frames per second, counted by the controller", res["mode-standard"].status == "pass" and counted and abs(float(counted.group(1)) - 400) <= 4 and ended(link), res["mode-standard"].summary)

    res, link, ctx = display_run(["mode-standard"], patches={0x1D: other_mode})
    check("a controller that answers the selection of Standard with another mode fails, and nothing is shown", res["mode-standard"].status == "fail" and "After Standard was selected" in res["mode-standard"].summary and 0xFF not in ops(link), res["mode-standard"].summary)

    first_frames: list[int] = []

    def half_rate(p: bytearray) -> None:
        # the frame counter of the metronome record moves at half its rate
        frames = int.from_bytes(p[12:16], "little")
        first_frames.append(frames)
        p[12:16] = (first_frames[0] + (frames - first_frames[0]) // 2).to_bytes(4, "little")

    res, link, ctx = display_run(["mode-standard"], patches={0x95: half_rate})
    check("Standard at half the frame rate fails, with the rate", res["mode-standard"].status == "fail" and "It must send 400" in res["mode-standard"].summary, res["mode-standard"].summary)

    res, link, ctx = display_run(["mode-locks"])
    modes_set = [bytes(f) for f in link.sent if f[0] == 0x1D]
    check(
        "the mode rules pass: a change during a display is refused, a low-level change reads custom, Standard comes back, a mode that does not exist is refused",
        res["mode-locks"].status == "pass" and len(res["mode-locks"].table["rows"]) == 4 and cmd.set_refresh_rate(200) in [bytes(f) for f in link.sent] and bytes([0x1D, 2]) in modes_set,
        res["mode-locks"].summary,
    )
    check("the mode check leaves Standard selected and confirmed", modes_set[-1] == cmd.set_operating_mode(0) and not ctx.state.get("own_mode") and not ctx.state.get("no_more_display") and ops(link)[len(ops(link)) - ops(link)[::-1].index(0x1D)] == 0x1E, f"{[f.hex(' ') for f in modes_set]} {[hex(o) for o in ops(link)[-6:]]}")
    # a command that the library holds back, in a check that the catalog let start
    full_bits = (1 << 20) - 1

    def held_first(c):
        c.ask(m.get_power_input(), "power input")
        return checks.Result("metronome-rest", checks.PASS, "not reached")

    def held_later(c):
        c.ask(m.get_operating_mode(), "operating mode")
        c.ask(m.all_on(3), "all LEDs on", starts_display=True)
        c.ask(m.get_power_input(), "power input")
        return checks.Result("metronome-rest", checks.PASS, "not reached")

    real_check = checks.CHECKS["metronome-rest"]
    try:
        checks.CHECKS["metronome-rest"] = held_first
        res, link, ctx = display_run(["metronome-rest"], sim_options={"uniform": True, "features": full_bits & ~(1 << 16)})
        check(
            "a check whose first command the library holds back (the firmware lacks its feature): NOT RUN with the reason, and the command is not sent",
            res["metronome-rest"].status == "not_run" and "first command" in res["metronome-rest"].summary and "feature POWER_INPUT" in res["metronome-rest"].summary and 0x9B not in ops(link),
            res["metronome-rest"].summary,
        )
        checks.CHECKS["metronome-rest"] = held_later
        res, link, ctx = display_run(["metronome-rest"], sim_options={"uniform": True, "features": full_bits & ~(1 << 16)})
        after_on = ops(link)[ops(link).index(0xFF) :]
        check(
            "a check that lit the arena and then meets a command the library holds back: FAIL as run in part (never NOT RUN), the command is not sent, and the display is stopped and read back",
            res["metronome-rest"].status == "fail" and "ran in part" in res["metronome-rest"].summary and 0x9B not in ops(link) and after_on[:3] == [0xFF, 0x30, 0x1E] and not ctx.state.get("own_display") and not ctx.state.get("display_left_on"),
            f"{res['metronome-rest'].status}: {res['metronome-rest'].summary[:160]} {[hex(o) for o in after_on[:4]]}",
        )
    finally:
        checks.CHECKS["metronome-rest"] = real_check

    # a builder of the library that fails in the middle of a check that changed the mode
    armed = {"on": False}
    real_rate, real_mode = m.set_refresh_rate, m.set_operating_mode

    def rate_then_arm(hz):
        armed["on"] = True
        return real_rate(hz)

    def mode_fails(value):
        if armed["on"]:
            raise RuntimeError("a builder of the library fails (test)")
        return real_mode(value)

    raised = ""
    try:
        m.set_refresh_rate, m.set_operating_mode = rate_then_arm, mode_fails
        res, link, ctx = display_run(["mode-locks"])
    except Exception as e:  # the runner must not let it out
        raised = f"{type(e).__name__}: {e}"
    finally:
        m.set_refresh_rate, m.set_operating_mode = real_rate, real_mode
    modes_set = [bytes(f) for f in link.sent if f[0] == 0x1D]
    check(
        "a builder of the library that fails after the check changed the refresh rate: the runner gives a FAIL (no exception gets out), Standard is selected with the command built at the start and read back, and the run is marked as not whole",
        raised == "" and res["mode-locks"].status == "fail" and "script failed" in res["mode-locks"].summary and modes_set[-1:] == [bytes([0x1D, 0])] and not ctx.state.get("own_mode") and not ctx.state.get("mode_left") and "select Standard" in (ctx.state.get("link_failed") or ""),
        f"{raised} {res['mode-locks'].status if not raised else ''}: {res['mode-locks'].summary[:160] if not raised else ''} {ctx.state.get('link_failed')}",
    )

    # the builder of Stop fails after the run has started (the Stop of the last resort was built before)
    real_stop, real_show = m.stop_display, checks._show

    def show_then_arm(c, frame, what):
        armed["on"] = True
        return real_show(c, frame, what)

    def stop_fails():
        if armed["on"]:
            raise RuntimeError("the builder of Stop fails (test)")
        return real_stop()

    for only, name in ((["range", "play-pattern"], "range"), (["mode-locks", "play-pattern"], "mode-locks")):
        armed["on"], raised = False, ""
        try:
            m.stop_display, checks._show = stop_fails, show_then_arm
            res, link, ctx = display_run(only, simulated=False)
        except Exception as e:
            raised = f"{type(e).__name__}: {e}"
        finally:
            m.stop_display, checks._show = real_stop, real_show
        seen = ops(link)
        first_on = min(seen.index(o) for o in (0xFF, 0x32, 0x08, 0x1D) if o in seen)
        after = seen[first_on:]
        # after the script's Stop: nothing is shown, and no mode is selected before it
        stop_at = after.index(0x30) if 0x30 in after else -1
        check(
            f"the builder of Stop fails in {name} on a real port: the Stop built at the start ends the display and is read back, the run is marked as not whole, and no later check shows anything",
            raised == ""
            and res[name].status == "fail"
            and stop_at > 0
            and after[stop_at + 1] == 0x1E
            and not {0xFF, 0x32, 0x08} & set(after[stop_at:])
            and not ctx.state.get("own_display")
            and not ctx.state.get("display_left_on")
            and "Stop: the script failed" in (ctx.state.get("link_failed") or "")
            and res[only[1]].status == "not_run",
            f"{raised} {res[name].status if not raised else ''} {[hex(o) for o in after[:12]]} {ctx.state.get('link_failed')}",
        )
        if name == "mode-locks":
            check(
                "the same in the mode check: Stop goes out before Standard is selected again (the controller refuses a mode change while a display runs)",
                raised == "" and 0x1D in after[stop_at:] and bytes([0x1D, 0]) == [bytes(f) for f in link.sent if f[0] == 0x1D][-1] and not ctx.state.get("mode_left"),
                f"{[hex(o) for o in after]}",
            )

    # a check that ends by an exception while it shows light: the supply is still judged
    def drop_while_lit(p, link_):
        if 0xFF in ops(link_):
            p[22] = (p[22] + 1) & 0xFF

    def shown_then_held(c):
        def body():
            c.ask(m.all_on(3), "all LEDs on", starts_display=True)
            c.ask(m.get_dio34_pwm(), "PWM record")  # held back: the firmware of this test lacks bit 9
            return checks.Result("all-on-off", checks.PASS, "not reached")

        return checks._shown(c, "all-on-off", body)

    def shown_then_fails(c):
        def body():
            c.ask(m.all_on(3), "all LEDs on", starts_display=True)
            raise RuntimeError("the script fails while the arena is lit (test)")

        return checks._shown(c, "all-on-off", body)

    real_all_on = checks.CHECKS["all-on-off"]
    try:
        for fn, word in ((shown_then_held, "ran in part"), (shown_then_fails, "script failed")):
            checks.CHECKS["all-on-off"] = fn
            res, link, ctx = display_run(["all-on-off", "range"], patches={0x9B: drop_while_lit}, sim_options={"uniform": True, "features": full_bits & ~(1 << 9)})
            check(
                f"a check that ends by an exception while the arena is lit ({word}), with a power-good drop in that time: the drop is in the result, and no later check shows anything",
                res["all-on-off"].status == "fail" and word in res["all-on-off"].summary and "power-good drop" in res["all-on-off"].summary and res["range"].status == "not_run" and ops(link).count(0xFF) == 1 and not ctx.state.get("own_display"),
                f"{res['all-on-off'].status}: {res['all-on-off'].summary[:220]} / {res['range'].status}",
            )
            res, link, ctx = display_run(["all-on-off", "range"], sim_options={"uniform": True, "features": full_bits & ~(1 << 9)})
            check(
                f"the same without a drop ({word}): the check fails alone, and the next check runs",
                res["all-on-off"].status == "fail" and "power" not in res["all-on-off"].summary and res["range"].status != "not_run" and not ctx.state.get("no_more_display"),
                f"{res['all-on-off'].summary[:160]} / {res['range'].status}: {res['range'].summary[:80]}",
            )
    finally:
        checks.CHECKS["all-on-off"] = real_all_on

    # the Stop check fails in a way that its own code does not mark (a fault of the script)
    real_stop_check = checks.CHECKS["stop"]
    try:
        checks.CHECKS["stop"] = lambda c: 1 / 0
        res, link, ctx = kit_run(["cabling", "stop", "play-pattern", "analog-out"])
        check(
            "the Stop check fails by a fault of the script: no later check shows light or drives an output",
            res["stop"].status == "fail" and res["play-pattern"].status == "not_run" and res["analog-out"].status == "not_run" and "Stop check failed" in res["play-pattern"].summary and "Stop check failed" in res["analog-out"].summary,
            f"{res['stop'].summary[:80]} / {res['play-pattern'].summary} / {res['analog-out'].summary}",
        )
    finally:
        checks.CHECKS["stop"] = real_stop_check

    # a library that cannot build the commands of the last resorts
    real_pair = m.set_dio34

    def pair_fails(mode):
        raise RuntimeError("no such command (test)")

    try:
        m.set_dio34 = pair_fails
        try:
            checks.Context(ScriptLink(lambda fr: b""), {})
            said = ""
        except LinkError as e:
            said = str(e)
        with tempfile.TemporaryDirectory(prefix="bringup-nolast-") as nolast_dir:
            rc, out = run_main(["--sim", "--yes", "--no-open", "--rigs-dir", nolast_dir])
    finally:
        m.set_dio34 = real_pair
    check(
        "a library that cannot build the commands that end a run: no context is made, and the script exits with status 2 and says what to do (no traceback, nothing is sent)",
        "cannot build the commands that end a run" in said and rc == 2 and "pixi install" in out and "Traceback" not in out,
        f"{said[:100]} / rc {rc}: {out[-200:]}",
    )

    # the command that must be refused keeps the requirement of its template, and needs one
    refused_templates = []
    for template in (m.all_on(), m.get_controller_info(), b"\xff\x07"):
        try:
            checks._bad_argument(template, bytes([7]))
            refused_templates.append(False)
        except ValueError:
            refused_templates.append(True)
    check(
        "a command with a bad argument is made only from a request that requires something (all-on without a range, a read that requires nothing and plain bytes are refused as templates)",
        refused_templates == [True, True, True] and checks._bad_argument(m.all_on(3), bytes([7])).requires == m.all_on(3).requires,
        str(refused_templates),
    )

    # the PWM check: the way back to the period it found does not depend on a builder
    real_pwm_builder, pwm_calls = m.set_dio34_pwm, {"n": 0, "periods": 0}

    def pwm_builder_fails_later(port, duty, period_us=None):
        pwm_calls["n"] += 1
        if period_us is not None and pwm_calls["n"] > 2:
            pwm_calls["periods"] += 1
            if pwm_calls["periods"] > 1:
                raise RuntimeError("the PWM builder fails (test)")
        return real_pwm_builder(port, duty) if period_us is None else real_pwm_builder(port, duty, period_us)

    raised = ""
    try:
        m.set_dio34_pwm = pwm_builder_fails_later
        res, link, ctx = kit_run(["cabling", "dio-34-pwm"])
    except Exception as e:
        raised = f"{type(e).__name__}: {e}"
    finally:
        m.set_dio34_pwm = real_pwm_builder
    period_sets = [int.from_bytes(f[4:8], "little") for f in link.sent if f[0] == 0x92 and len(f) > 4]
    check(
        "the PWM builder fails after the check changed the period: the period is set back with the command built before anything was changed, both duties are 0, and the ports are inputs",
        raised == "" and res["dio-34-pwm"].status == "fail" and "script failed" in res["dio-34-pwm"].summary and pwm_calls["periods"] == 2 and 100000 in period_sets and link.end["period"] == 1000 and link.end["duty"] == (0, 0) and link.end["d34"] == 0 and ctx.state.get("pwm_period_found") is None,
        f"{raised} {res['dio-34-pwm'].status if not raised else ''}: {res['dio-34-pwm'].summary[:140] if not raised else ''} periods sent {period_sets} end {link.end}",
    )

    # the readings after a display fail by a fault of the script, in a check that ended normally
    real_power_now = checks._power_now

    def power_now_fails(c, what):
        if what == "after the display":
            raise RuntimeError("the power input cannot be asked (test)")
        return real_power_now(c, what)

    try:
        checks._power_now = power_now_fails
        res, link, ctx = display_run(["all-on-off", "range"])
    finally:
        checks._power_now = real_power_now
    check(
        "the reading after a display fails by a fault of the script: the check fails (a supply fault is not ruled out), and no later check shows anything",
        res["all-on-off"].status == "fail" and "could not be checked after the display" in res["all-on-off"].summary and res["range"].status == "not_run" and ops(link).count(0xFF) == 1,
        f"{res['all-on-off'].summary[:160]} / {res['range'].status}",
    )

    # the test frame of Panel reply errors has the same protection as every other display
    def show_then_fail(c, frame, what):
        r = real_show(c, frame, what)
        if what.startswith("test frame"):
            raise RuntimeError("the script fails after the test frame was sent (test)")
        return r

    try:
        checks._show = show_then_fail
        res, link, ctx = display_run(["panel-replies", "all-on-off"], patches={0x9B: drop_while_lit})
    finally:
        checks._show = real_show
    check(
        "the script fails while the test frame of Panel reply errors is shown, with a power-good drop in that time: the frame is stopped, the drop is in the result, and no later check shows anything",
        res["panel-replies"].status == "fail" and "script failed" in res["panel-replies"].summary and "power-good drop" in res["panel-replies"].summary and res["all-on-off"].status == "not_run" and ops(link).count(0xFF) == 1 and not ctx.state.get("own_display"),
        f"{res['panel-replies'].summary[:220]} / {res['all-on-off'].status}",
    )

    def restart_at_the_test_frame(p, link_):
        if len(link_.sent) >= 2 and link_.sent[-2][0] == 0xD4:
            p[2:6] = bytes(4)  # up for 0 ms, at the reading just before the test frame

    # the cabling check reads the first up-time of this run, so the reading before the test frame has one to go back from
    res, link, ctx = kit_run(["cabling", "panel-replies", "all-on-off"], patches={0xCA: restart_at_the_test_frame})
    check(
        "a restart seen at the reading just before the test frame: the counters are not cleared, nothing is shown, and no later check shows anything",
        res["panel-replies"].status == "fail" and "restarted" in res["panel-replies"].summary and 0xFF not in ops(link) and 0xD5 not in ops(link) and res["all-on-off"].status == "not_run",
        f"{res['panel-replies'].summary[:160]} / {res['all-on-off'].status} {[hex(o) for o in ops(link)[-6:]]}",
    )

    # the end of a check that drives outputs: a builder that fails there
    real_ao, real_pair = m.set_ao_voltage, m.set_dio34

    def ao_then_arm(mv):
        if mv > 0:
            armed["on"] = True
        return real_ao(mv)

    def pair_fails_armed(mode):
        if armed["on"]:
            raise RuntimeError("the builder for Digital IO 3 and 4 fails (test)")
        return real_pair(mode)

    armed["on"], raised = False, ""
    try:
        m.set_ao_voltage, m.set_dio34 = ao_then_arm, pair_fails_armed
        res, link, ctx = kit_run(["cabling", "analog-out"], simulated=False)  # the cabling check is the first that drives Analog Out
    except Exception as e:
        raised = f"{type(e).__name__}: {e}"
    finally:
        m.set_ao_voltage, m.set_dio34 = real_ao, real_pair
    check(
        "a builder fails where a check makes its ports inputs again, on a real port: the commands built at the start do it, the run is marked as not whole, and no later check drives anything",
        raised == ""
        and res["cabling"].status == "fail"
        and "outputs off: the script failed" in (ctx.state.get("link_failed") or "")
        and link.end["d34"] == 0
        and link.end["ao"] == 0
        and (link.end["r1"], link.end["r2"]) == (1, 1)
        and not ctx.state.get("own_outputs")
        and not ctx.state.get("outputs_left_on")
        and res["analog-out"].status == "not_run",
        f"{raised} {res['cabling'].summary[:140] if not raised else ''} / {ctx.state.get('link_failed')} / {link.end}",
    )

    holder = {}

    def interrupted(c):
        holder["ctx"] = c

        def body():
            checks._set_ao(c, 1000)
            armed["on"] = True  # from here on the builder for Digital IO 3 and 4 fails
            raise KeyboardInterrupt

        return checks._driven(c, "analog-out", body)

    real_ao_check = checks.CHECKS["analog-out"]
    armed["on"], got = False, "returned"
    try:
        checks.CHECKS["analog-out"] = interrupted
        m.set_dio34 = pair_fails_armed
        kit_run(["cabling", "analog-out", "analog-in"])
    except KeyboardInterrupt:
        got = "KeyboardInterrupt"
    except Exception as e:
        got = f"{type(e).__name__}: {e}"
    finally:
        checks.CHECKS["analog-out"] = real_ao_check
        m.set_ao_voltage, m.set_dio34 = real_ao, real_pair
    c = holder["ctx"]
    ao_sets = [int.from_bytes(f[1:3], "little") for f in c.link.sent if f[0] == 0xA0]
    check(
        "Ctrl-C while an output is driven, and a builder that fails on the way out: the interrupt is not lost (no later check runs), and the ports are inputs and Analog Out is 0 V",
        got == "KeyboardInterrupt" and not c.state.get("own_outputs") and not c.state.get("outputs_left_on") and ao_sets[-1] == 0 and 1000 in ao_sets and 2500 not in ao_sets[ao_sets.index(1000) :],
        f"{got} own_outputs {c.state.get('own_outputs')} left on {c.state.get('outputs_left_on')} Analog Out sets {ao_sets[-4:]}",
    )

    # a builder that fails only where the mode check selects Standard again
    mode_calls = {"n": 0, "fail_at": None}

    def mode_counted(value):
        mode_calls["n"] += 1
        if mode_calls["n"] == mode_calls["fail_at"]:
            raise RuntimeError("the builder fails on the way back (test)")
        return real_mode(value)

    raised = ""
    try:
        m.set_operating_mode = mode_counted
        display_run(["mode-locks"])
        mode_calls.update(n=0, fail_at=mode_calls["n"])  # the last one of a good run: Standard, selected again
        res, link, ctx = display_run(["mode-locks"])
    except Exception as e:
        raised = f"{type(e).__name__}: {e}"
    finally:
        m.set_operating_mode = real_mode
    modes_set = [bytes(f) for f in link.sent if f[0] == 0x1D]
    check(
        "a builder that fails only where the mode check selects Standard again: Standard is selected with the command built at the start, and the check fails (the run is not whole), never a PASS",
        raised == "" and res["mode-locks"].status == "fail" and "run was stopped during this check" in res["mode-locks"].summary and modes_set[-1:] == [bytes([0x1D, 0])] and not ctx.state.get("own_mode") and not ctx.state.get("mode_left"),
        f"{raised} {res['mode-locks'].status if not raised else ''}: {res['mode-locks'].summary[:160] if not raised else ''}",
    )

    # the commands of the last resorts are built once, and a request is made by hand in one place only
    last_built = checks.last_resorts()
    built_calls = {"n": 0}
    real_last = checks.last_resorts

    def last_counted():
        built_calls["n"] += 1
        return real_last()

    try:
        checks.last_resorts = last_counted
        c = checks.Context(ScriptLink(lambda fr: b""), {}, last_built)
        with tempfile.TemporaryDirectory(prefix="bringup-once-") as once_dir:
            rc, out = run_main(["--sim", "--yes", "--no-open", "--rigs-dir", once_dir, "--sim-options", '{"uniform": true}'])
    finally:
        checks.last_resorts = real_last
    made = {path.name: path.read_text(encoding="utf-8").count("m.Request(") for path in BRINGUP.glob("*.py")}
    check(
        "the commands of the last resorts are built once in a run (the script hands them to the context), and the checks make a request by hand in one place only (the command that must be refused)",
        c._last == last_built and built_calls["n"] == 1 and rc == 0 and made.pop("checks.py") == 1 and not any(made.values()),
        f"built {built_calls['n']} times, rc {rc}, m.Request( in {made}",
    )

    res, link, ctx = display_run(["mode-locks"], raw={0x16: refuse("no")})
    modes_set = [bytes(f) for f in link.sent if f[0] == 0x1D]
    check(
        "a refresh rate that is refused fails the mode rules, and Standard is selected again all the same",
        res["mode-locks"].status == "fail" and "A mode rule does not hold" in res["mode-locks"].summary and modes_set[-1] == cmd.set_operating_mode(0) and not ctx.state.get("own_mode"),
        res["mode-locks"].summary,
    )

    def odd_selected(p: bytearray, link_) -> None:
        # the accepted reply to "select Standard again": it names a mode that does not exist, and says a display runs
        if 0x16 in ops(link_) and link_.sent[-1] == cmd.set_operating_mode(0) and not odd["done"]:
            odd["done"] = True
            p[2] = 99
            p[7] |= 1

    odd = {"done": False}
    res, link, ctx = display_run(["mode-locks", "play-pattern"], patches={0x1D: odd_selected})
    after = ops(link)[max(i for i, f in enumerate(link.sent) if bytes(f) == cmd.set_refresh_rate(200)) :]
    check(
        "an accepted reply to a mode selection that does not decode stops the run, though the check looks only at whether it was accepted: no PASS, and nothing is played after it",
        odd["done"] and res["mode-locks"].status == "fail" and "does not decode" in (ctx.state.get("link_failed") or "") and "select Standard again" in ctx.state["link_failed"] and res["play-pattern"].status == "not_run" and 0x08 not in after and not ctx.state.get("own_mode"),
        f"{res['mode-locks'].status}: {res['mode-locks'].summary[:120]} / {ctx.state.get('link_failed')} / play-pattern {res['play-pattern'].status} / {[hex(o) for o in after]}",
    )

    def empty_first(reply: bytes) -> bytes:
        # the reply to the selection while the display runs: accepted, and with no record
        if not empty["done"]:
            empty["done"] = True
            return bytes([0x1D, 0])
        return reply

    empty = {"done": False}
    res, link, ctx = display_run(["mode-locks", "play-pattern"], raw={0x1D: empty_first}, simulated=False)
    at = next(i for i, f in enumerate(link.sent) if f[0] == 0x1D)
    check(
        "an accepted mode reply with no record while the script's own display is on stops the run too (a real port): the display is stopped and confirmed, Standard stays, and nothing is played after it",
        empty["done"] and res["mode-locks"].status == "fail" and "does not decode" in (ctx.state.get("link_failed") or "") and res["play-pattern"].status == "not_run" and not {0x08, 0xFF, 0x32} & set(ops(link)[at + 1 :]) and link.end == {**link.end, "standard": True, "running": False} and not ctx.state.get("display_left_on"),
        f"{res['mode-locks'].status}: {res['mode-locks'].summary[:120]} / {ctx.state.get('link_failed')} / play-pattern {res['play-pattern'].status} / {[hex(o) for o in ops(link)[at + 1:]]} / {link.end}",
    )

    def stays_custom(p: bytearray, link_) -> None:
        if 0x16 in ops(link_):
            p[1] = 0xFF

    res, link, ctx = display_run(["mode-locks", "play-pattern"], patches={0x1E: stays_custom})
    check(
        "a mode that still reads custom after Standard was selected: the check fails and says so, and nothing more is shown in the run",
        res["mode-locks"].status == "fail" and "could not confirm that Standard is selected again" in res["mode-locks"].summary and res["play-pattern"].status == "not_run" and 0x08 not in ops(link),
        f"{res['mode-locks'].summary} / {res['play-pattern'].summary}",
    )


@section(55, timed=True)
def first_review() -> None:
    # ── what the review of 2026-12-30 found ──
    print("== the kit, the modes and the card: faults the review found")
    DIO_IDS = ["dio-12-out", "dio-12-in", "dio-34", "dio-34-pwm"]
    res, link, ctx = kit_run(KIT_IDS + ["stop"], sim={"join": True})
    check(
        "two Digital IO lines that are joined: cabling fails and says so, no Digital IO check and no Stop check runs, the analog checks still do",
        res["cabling"].status == "fail"
        and "the port of the other cable" in res["cabling"].summary
        and all(res[k].status == "not_run" for k in DIO_IDS + ["stop"])
        and res["analog-out"].status == "pass"
        and res["analog-in"].status == "pass"
        and left(link) == SAFE,
        summaries(res, KIT_IDS + ["stop"]),
    )
    check(
        "with joined lines no two ports are ever outputs together: Digital IO 1 and 2 one at a time, Digital IO 3 and 4 never, no PWM",
        not two_outputs(link) and not both_ends(link) and not any(f[0] == 0xAE and f[1] == 1 for f in link.sent) and 0x92 not in ops(link),
        str(drove(link)),
    )
    joined_row = res["cabling"].table["rows"][2]
    check("the cabling table names the port that is reached by mistake", "REACHES DIGITAL IO 4" in joined_row[-1] and "Digital IO 4 read high, then low" in joined_row[2], str(joined_row))

    def stuck_output(p: bytearray, link_) -> None:
        if any(f[0] == 0xAC and f[2] >= 2 for f in link_.sent):
            p[0] = 2  # Digital IO 1 reads back as an output, whatever is sent

    after = ["range-refused", "mode-standard", "mode-locks", "stop"]
    res, link, ctx = kit_run(["cabling"] + after, patches={0xAD: stuck_output})
    check(
        "an output that cannot be confirmed off ends the run for all that shows light or changes the mode: no display, no refresh rate, no mode command",
        res["cabling"].status == "fail" and "MAY STILL BE DRIVEN" in res["cabling"].summary and all(res[k].status == "not_run" for k in after) and not {0xFF, 0x32, 0x08, 0x16, 0x1D} & set(ops(link)) and "could not be confirmed off" in ctx.state.get("link_failed", ""),
        summaries(res, ["cabling"] + after),
    )
    res, link, ctx = kit_run(["cabling"] + after + ["sd-card"], patches={0xAD: stuck_output}, simulated=False)
    check(
        "on a real port that run sends nothing after its try to turn the outputs off, and is no whole run",
        all(res[k].status == "not_run" for k in after + ["sd-card"]) and ops(link)[-3:] == [0xAF, 0xAD, 0xA1] and bringup.exit_status(0, False, ctx.state) == 1 and bringup.why_not_promote(res, ctx.state, None, "2026-12-30T00:00:00.000000Z") != "",
        f"{summaries(res, after + ['sd-card'])} {[hex(o) for o in ops(link)[-5:]]}",
    )

    # Analog Out that was not at 0 V when the run started
    res, link, ctx = kit_run(["cabling"], sim={"aoStartMv": 3000})
    check(
        "Analog Out that another program left at 3 V: the 1 ms samples of before are not taken for the reading at 0 V",
        res["cabling"].status == "pass" and "Analog Out 3000 mV" in dict(res["cabling"].details)["As found"],
        f"{res['cabling'].summary} {res['cabling'].details}",
    )
    real_settle = checks.AO_SETTLE_S
    try:
        checks.AO_SETTLE_S = 0.0
        res, link, ctx = kit_run(["cabling"], sim={"aoStartMv": 3000})
    finally:
        checks.AO_SETTLE_S = real_settle
    check("the simulated samples are of the moment they were taken: without the wait that same run does not find the cable", res["cabling"].status == "fail" and "Analog Out to Analog In 1" in res["cabling"].summary, res["cabling"].summary)

    # the cabling question
    asked_kit = []

    def kit_person(question: str) -> bool:
        asked_kit.append(question)
        return True

    def output_after_question(p: bytearray) -> None:
        if asked_kit:
            p[0] = 2

    res, link, ctx = kit_run(["cabling"], patches={0xAD: output_after_question}, person=kit_person)
    check(
        "a port that reads as an output from the cabling question on (a restart while the tester connected the kit): nothing is driven, and the run ends with the warning",
        res["cabling"].status == "fail" and "MAY STILL BE DRIVEN" in res["cabling"].summary and drove(link) == [] and len(asked_kit) == 1 and ctx.state.get("outputs_left_on"),
        f"{res['cabling'].summary} {drove(link)}",
    )
    asked_kit.clear()
    once = []

    def output_once_after_question(p: bytearray) -> None:
        if asked_kit and not once:
            once.append(1)
            p[0] = 2

    res, link, ctx = kit_run(["cabling"], patches={0xAD: output_once_after_question}, person=kit_person)
    check(
        "a port that reads as an output once after the cabling question and is an input at the end: the cabling check fails, nothing is driven, no warning",
        res["cabling"].status == "fail" and "are not now" in res["cabling"].summary and drove(link) == [] and len(asked_kit) == 1 and not ctx.state.get("outputs_left_on") and {k: link.end[k] for k in SAFE} == SAFE,
        f"{res['cabling'].summary} {drove(link)} {link.end}",
    )

    # Analog Out: the power-down bits now and the stored ones
    def stored_bits(p: bytearray) -> None:
        p[5] = 0x10

    def live_bits(p: bytearray) -> None:
        p[5] = 0x01

    res, link, ctx = kit_run(["cabling", "analog-out"], patches={0xA1: stored_bits})
    res_live, link, ctx = kit_run(["cabling", "analog-out"], patches={0xA1: live_bits})
    check(
        "power-down bits of the Analog Out converter: the stored ones (bits 5:4) do not fail the check, the ones in use (bits 1:0) do",
        res["analog-out"].status == "pass" and res_live["analog-out"].status == "fail" and "power-down" in res_live["analog-out"].summary,
        f"{res['analog-out'].summary} / {res_live['analog-out'].summary}",
    )

    # calibration record
    def same_voltage(p: bytearray) -> None:
        p[4 + 7 : 4 + 9] = p[4 + 3 : 4 + 5]  # the second point of Analog In 1 has the voltage of the first

    def method_9(p: bytearray) -> None:
        p[4] = 9

    res, link, ctx = display_run(["analog-cal-check"], sim_options={"uniform": True, "cal": "both"}, patches={0xA7: same_voltage})
    check(
        "a calibration whose two points have one voltage fails as a fault of the record, not of the script",
        res["analog-cal-check"].status == "fail" and "same voltage" in res["analog-cal-check"].summary and "fault of the script" not in res["analog-cal-check"].summary,
        res["analog-cal-check"].summary,
    )
    res, link, ctx = display_run(["analog-cal-check"], sim_options={"uniform": True, "cal": "both"}, patches={0xA7: method_9})
    check("a calibration method the script does not know: CHECK, with its number", res["analog-cal-check"].status == "check" and "method 9" in res["analog-cal-check"].summary, res["analog-cal-check"].summary)

    # PWM

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xAD: slow_reads})
    check(
        "a computer that reads too slowly to see every edge: CHECK, and the check says that the controller's own values are in limits",
        res["dio-34-pwm"].status == "check" and "too slowly" in res["dio-34-pwm"].summary and "nothing that could be judged is wrong" in res["dio-34-pwm"].summary and left(link) == SAFE,
        res["dio-34-pwm"].summary,
    )
    paused = []

    def one_pause(p: bytearray, link_) -> None:
        if not paused and any(f[0] == 0x92 for f in link_.sent):
            paused.append(1)
            time.sleep(0.5)  # this computer stops for five periods, once, while it watches the PWM

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xAD: one_pause})
    check(
        "one long pause of this computer in the first watch: the watch is repeated, and the check passes with a note that says so",
        res["dio-34-pwm"].status == "pass"
        and [r[4] for r in res["dio-34-pwm"].table["rows"]] == ["ok", "ok", "ok", "ok"]
        and len([n for n in res["dio-34-pwm"].notes if "was made again" in n and "Digital IO 3: duty 50 %, period 100 ms: watch 1" in n]) == 1
        and {k: link.end[k] for k in SAFE} == SAFE
        and link.end["duty"] == (0, 0),
        f"{res['dio-34-pwm'].summary} {res['dio-34-pwm'].notes} {res['dio-34-pwm'].table['rows']} {link.end}",
    )
    many = []

    def pause_often(p: bytearray, link_) -> None:
        many.append(1)
        if len(many) % 100 == 0:
            time.sleep(0.03)  # this computer stops for 30 ms at every hundredth read: every watch has such a pause

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xAD: pause_often})
    r_often = res["dio-34-pwm"]
    n_reads = int(re.search(r"\((\d+) reads in", r_often.table["rows"][0][2]).group(1))  # the reads of the first slow watch
    check(
        "a pause of 30 ms in every watch, also in the repeated one: CHECK, not FAIL and not PASS, though hundreds of reads were made in each watch",
        r_often.status == "check"
        and "too slowly or with a pause, in each of up to 3 watches" in r_often.summary
        and "nothing that could be judged is wrong" in r_often.summary
        and "the limit is 10 ms" in r_often.summary
        and n_reads > 300
        and "not judged" in r_often.table["rows"][0][4]
        and "not judged" in r_often.table["rows"][1][4]
        and r_often.table["rows"][2][4] == "ok"
        and {k: link.end[k] for k in SAFE} == SAFE
        and link.end["duty"] == (0, 0),
        f"{r_often.summary} {n_reads} {r_often.table['rows']} {link.end}",
    )

    # the judgment of the waveform alone, on made-up reads: a 100 ms period at 50 %, read every 2 ms for 2 s
    def reads(duty=500, period=0.1, missing=(), holes=(), start=0.002, stuck=None, step=0.002, seconds=2.0, took=0.0005, drop=None, widths=None):
        """(time of the reply, level, level, time the request left) samples of a line with
        `duty` and `period`. `missing`: periods (by number) with no pulse. `holes`: (from, to)
        times with no read. `stuck`: a level the line never leaves. `took`: request to reply.
        `drop`: fn(place in the period 0..1, level, number of the period), true for a read to
        leave out. `widths`: duties that the pulses take in turn."""
        out, t = [], start
        while t <= seconds + 1e-9:
            if not any(a <= t < b for a, b in holes):
                n, phase = int(t / period), (t % period) / period
                this = (widths[n % len(widths)] if widths else duty) / 1000
                level = stuck if stuck is not None else int(phase < this and n not in missing)
                if not (drop and drop(phase, level, n)):
                    out.append((t, level, level, t - took))
            t += step
        return out

    def judged(samples, duty=500):
        """Judged as a PWM that was set to `duty` at 100 ms and watched for 2 s (the line itself is what `reads` was given)."""
        return checks._edge_verdict(samples, 1, duty, 100000, 2.0)

    def pulses_gone(*periods):
        return lambda phase, level, n: bool(level) and n in periods

    def all_three(*cases) -> bool:
        """Every (samples, duty, verdict) gives that verdict."""
        return all(judged(smp, duty)["verdict"] == want for smp, duty, want in cases)

    v = judged(reads())
    check(
        "pwm: a good 50 % read without a pause is ok: 19 whole pulses of about 50 ms, 19 periods of 100 ms",
        v["verdict"] == "ok" and v["qualified"] and not v["rough"] and v["pulses"] == 19 and 46 < v["high_ms"][0] < 50 < v["high_ms"][1] < 54 and 99.8 < v["period_ms"][0] < 100 < v["period_ms"][1] < 100.2 and not v["why"],
        str(v),
    )
    v = judged(reads(duty=250), duty=250)
    check("pwm: so is a good 25 %", v["verdict"] == "ok" and 20 < v["high_ms"][0] < 25 < v["high_ms"][1] < 30 and 0.15 < v["share_lo"] < 0.25 < v["share_hi"] < 0.35, str(v))
    v = judged(reads(step=0.0025, took=0.001))
    check("pwm: reads as on the bench (2.5 ms apart, 1 ms from request to reply): ok, each pulse known to about 8 ms", v["verdict"] == "ok" and 6 < v["high_ms"][1] - v["high_ms"][0] < 9, str(v))
    v, w = judged(reads()), judged([x[:3] for x in reads()])
    check("pwm: reads without the time of the request are taken as sent as early as can be: wider bounds, never narrower", w["verdict"] == "ok" and w["high_ms"][0] < v["high_ms"][0] and w["high_ms"][1] > v["high_ms"][1] and w["share_lo"] < v["share_lo"] and w["share_hi"] > v["share_hi"], f"{v} {w}")
    check("pwm: the first read taken away from a good watch changes nothing", judged(reads(seconds=2.001)[1:])["verdict"] == "ok")
    # what ends the judgment of a good line: not ok, not wrong
    v = judged(reads(holes=[(0.6, 0.63)]))
    check("pwm: one pause of 30 ms is longer than the 10 ms the check resolves: not judged, and it says that a repeat can help", v["verdict"] == "unsure" and not v["qualified"] and v["rough"] and 30 < v["longest_ms"] < 34, str(v))
    v = judged(reads(holes=[(0.71, 1.215)]))
    check("pwm: one pause of 505 ms: not judged; the edges before it and after it are two chains, and nothing is concluded across it", v["verdict"] == "unsure" and 500 < v["longest_ms"] < 512 and v["periods"] < 10, str(v))
    v = judged(reads(start=0.505))
    check("pwm: a first read that comes 505 ms late: the watch is not the 2 s that were asked for, so it is not judged", v["verdict"] == "unsure" and not v["qualified"] and v["window_s"][1] < 1.5, str(v))
    check(
        "pwm: a good line is never wrong because reads are missing: pauses in a high part, in a low part, across an edge, a late start, sparse reads, late replies, one read",
        all_three(
            (reads(holes=[(0.045, 0.105), (1.045, 1.105)]), 500, "unsure"),
            (reads(holes=[(0.070, 0.130), (1.070, 1.130)]), 500, "unsure"),
            (reads(holes=[(0.6, 0.71)]), 500, "unsure"),
            (reads(start=1.2), 500, "unsure"),
            (reads(step=0.03), 500, "unsure"),
            (reads(duty=250, step=0.1 / 3, drop=lambda phase, level, n: not (0.3 <= phase < 0.95)), 250, "unsure"),
            ([(t, a, b, sent - 0.060) if i % 10 == 0 else (t, a, b, sent) for i, (t, a, b, sent) in enumerate(reads())], 500, "unsure"),
            (reads()[:1], 500, "unsure"),
            (reads(seconds=0.02), 500, "unsure"),
        ),
    )
    check(
        "pwm: a duty that is in tolerance is never wrong because reads are missing: 45 % for 50 % and 20 % for 25 %, whole and with the reads of three pulses taken away",
        all_three(
            (reads(duty=450), 500, "ok"),
            (reads(duty=450, drop=pulses_gone(3, 9, 15)), 500, "unsure"),
            (reads(duty=200), 250, "ok"),
            (reads(duty=200, drop=pulses_gone(3, 9, 15)), 250, "unsure"),
            (reads(widths=(420, 580)), 500, "ok"),
        ),
    )
    # faults
    v = judged(reads(missing=(3,)))
    check("pwm: one pulse that is not there is wrong: the line was low for 148 ms or more, and 63 ms is the longest in tolerance (60 % of a period 5 % long)", v["verdict"] == "wrong" and any("low for 14" in w and "longest low part in tolerance is 63 ms" in w for w in v["why"]), str(v))
    two = reads(start=0.0006, step=0.002001, seconds=2.002, missing=(3, 8))
    check("pwm: two missing pulses are wrong, with and without the first read", judged(two)["verdict"] == "wrong" and judged(two[1:])["verdict"] == "wrong")
    check(
        "pwm: missing pulses stay wrong with pauses elsewhere in the reads (reads taken away never make a fault pass)",
        all_three((reads(missing=(3, 8, 14), holes=[(0.070, 0.130), (1.070, 1.130)]), 500, "wrong"), (reads(missing=(3, 8, 14), holes=[(0.045, 0.105), (1.045, 1.105)]), 500, "wrong"), (reads(missing=(3, 8, 14), start=0.2), 500, "wrong")),
    )
    v = judged(reads(period=0.087))
    check("pwm: a period of 87 ms where 100 ms was set is wrong, by the time between the first rising edge and the last", v["verdict"] == "wrong" and 86.5 < v["period_ms"][0] < 87 < v["period_ms"][1] < 87.5 and any("100 ms set" in w for w in v["why"]), str(v))
    check(
        "pwm: that period is not ok with its first 43 reads taken away, with one gap of 46.5 ms, or (80 ms) with the reads of three pulses taken away",
        all(judged(x)["verdict"] != "ok" for x in (reads(period=0.087)[43:], reads(period=0.087, holes=[(0.6, 0.6465)]), reads(period=0.08, drop=pulses_gone(3, 9, 15)))),
    )
    check("pwm: the period has 5 %: 96 ms is ok, 94 ms is wrong", judged(reads(period=0.096))["verdict"] == "ok" and judged(reads(period=0.094))["verdict"] == "wrong")
    v = judged(reads(duty=700))
    check("pwm: 70 % where 50 % was set is wrong: every pulse is longer than the longest in tolerance", v["verdict"] == "wrong" and v["high_ms"][0] > 60 and v["share_lo"] > 0.6, str(v))
    v = judged(reads(duty=620))
    check("pwm: 62 % where 50 % was set, 2 points over the limit, is not ok; the reads do not measure it closely enough to call it wrong, and a repeat would not help", v["verdict"] == "unsure" and v["qualified"] and not v["rough"] and v["share_lo"] < 0.6 < v["share_hi"], str(v))
    check(
        "pwm: a duty over the limit is never ok: 62 % with pauses in its high parts, 62 % with the first 16 ms of high reads of every pulse taken away, 61 % with a late start",
        all(
            judged(x)["verdict"] != "ok"
            for x in (reads(duty=620, holes=[(0.102, 0.160), (1.002, 1.060)]), reads(duty=620, drop=lambda phase, level, n: level and phase < 0.16), reads(duty=610, start=0.9615, seconds=2.002, took=0.0001))
        ),
    )
    v = judged(reads(widths=(200, 800)))
    check("pwm: pulses of 20 ms and 80 ms in turn have the right mean and the right count, and are wrong", v["verdict"] == "wrong" and 0.45 < v["share_lo"] < v["share_hi"] < 0.55 and v["pulses"] == 19, str(v))
    check(
        "pwm: a line that never moves is wrong: read without a pause, low or high with a long pause, and with few reads (100 in 2 s) when no 40 ms pulse fits between two",
        all_three((reads(stuck=0), 500, "wrong"), (reads(stuck=0, holes=[(0.71, 1.215)]), 500, "wrong"), (reads(stuck=1, holes=[(0.71, 1.215)]), 500, "wrong"), (reads(stuck=0, step=0.02), 500, "wrong")),
    )
    check("pwm: a line that never moves, read too rarely for a 15 ms pulse of the 25 % step, is not judged", judged(reads(stuck=0, step=0.033), duty=250)["verdict"] == "unsure")
    v = judged([(0.02 * (i + 1), i % 2, i % 2, 0.02 * (i + 1) - 0.001) for i in range(100)])
    check("pwm: 100 reads that change every time show a period of 40 ms: wrong, though the reads are few", v["verdict"] == "wrong" and 39 < v["period_ms"][0] < 40 < v["period_ms"][1] < 41, str(v))

    v = judged(wave([(0.045, 0.045), (0.055, 0.055)]))
    check("pwm: periods of 90 ms and 110 ms in turn have the right mean, and are wrong: each period is judged alone too", v["verdict"] == "wrong" and any(w.startswith("one period of") for w in v["why"]) and 99 < v["period_ms"][0] < 101, str(v))
    v, w = judged(wave(one_short)), judged(wave(one_short, skip=(0.530, 0.532, 0.534)))
    check(
        "pwm: one pulse of 30 ms among pulses of 50 ms is wrong; with the three reads after it taken away (no gap over 10 ms) the pulse can be 38 ms, so it is not judged: not ok",
        v["verdict"] == "wrong" and any("high for less than" in x for x in v["why"]) and w["verdict"] == "unsure" and w["qualified"] and w["at_limit"] >= 1 and w["marginal"] >= 1 and w["longest_ms"] < 10,
        f"{v} {w}",
    )
    check(
        "pwm: duty and period at the far ends of their tolerances together are not wrong: 16 % at 104.5 ms for 25 %, and 59.9 % at 104.9 ms for 50 % read as on the bench",
        judged(reads(period=0.1045, duty=160), duty=250)["verdict"] != "wrong" and judged(reads(period=0.1049, duty=599, step=0.0025, took=0.001))["verdict"] != "wrong",
    )
    check("pwm: 45 % at a period of 103 ms where 50 % at 100 ms was set: both in tolerance, ok", judged(reads(period=0.103, duty=450))["verdict"] == "ok")
    # period errors that add up: each period alone and the mean of all fit, a few together do not
    for cycle, what in (([(0.046, 0.046)] * 3 + [(0.054, 0.054)] * 3, "three periods of 92 ms, then three of 108 ms"), ([(0.046, 0.046)] * 5 + [(0.054, 0.054)] * 5, "five periods of 92 ms, then five of 108 ms")):
        every, half = judged(wave(cycle)), judged(wave(cycle)[1::2])
        check(
            f"pwm: {what}, again and again: wrong, and still wrong with every second read taken away (the mean period is 100 ms)",
            every["verdict"] == "wrong" and half["verdict"] == "wrong" and half["qualified"] and any("periods that took" in x or x.startswith("one period of") for x in half["why"]) and 99 < half["period_ms"][0] < 101,
            f"{every} {half}",
        )
    check("pwm: a period that changes by 2 % (98 ms and 102 ms in turn) is ok", judged(wave([(0.049, 0.049), (0.051, 0.051)]))["verdict"] == "ok")
    v = judged(reads(duty=580, holes=((0.51, 0.53),)))
    check(
        "pwm: 58 % where 50 % was set, with a pause of 20 ms inside one pulse: not judged, and the high time counts as at the edge of its limits (the pause did not make it)",
        v["verdict"] == "unsure" and not v["qualified"] and v["marginal"] >= 1 and v["share_hi"] - v["share_lo"] < 0.1,
        str(v),
    )


@section(48, timed=True)
def first_review_pwm_counts() -> None:
    print("== the kit, the modes and the card: faults the review found (PWM: counts and samples)")
    cv = checks._count_verdict
    check("count: 20 periods in a time known to 20.0 to 20.1 periods is ok; 23 is wrong", cv(20, 20.0, 20.1, absolute=2) == "ok" and cv(23, 20.0, 20.1, absolute=2) == "wrong")
    check("count: 23 periods when a pause makes the time 20 to 21.5 periods is not ok and not wrong", cv(23, 20.0, 21.5, absolute=2) == "unsure")
    check("count: 0 periods is wrong whatever the pause", cv(0, 20.0, 25.0, absolute=2) == "wrong")
    check("count: 20 periods with a pause of 5 periods is not judged (22 could be the right number)", cv(20, 20.0, 25.0, absolute=2) == "unsure")
    check("count: the fast period, 1002 periods in 1.00 to 1.16 s: not judged, not wrong; in 1.000 to 1.005 s: ok", cv(1002, 1000, 1160, relative=0.05) == "unsure" and cv(1002, 1000, 1005, relative=0.05) == "ok")
    sv = checks._sample_verdict
    check(
        "the fast period, the share of high reads as a sample: 40 to 60 % ok, under 30 % or over 70 % wrong, between them and with fewer than 150 reads not judged",
        [sv(x, 400) for x in (0.40, 0.50, 0.60)] == ["ok"] * 3
        and [sv(x, 400) for x in (0.30, 0.39, 0.61, 0.70)] == ["unsure"] * 4
        and [sv(x, 400) for x in (0.0, 0.29, 0.71, 1.0)] == ["wrong"] * 4
        and [sv(x, 149) for x in (0.5, 1.0)] == ["unsure"] * 2
        and sv(0.5, 150) == "ok",
    )
    quiet = lambda step, n, high=None: [(step * (i + 1), int(i == high), 0, step * (i + 1) - 0.0005) for i in range(n)]  # noqa: E731
    check(
        "the lines after duty 0: low needs 20 reads or more, no two further apart than 25 ms; one high read is high; one late read says nothing",
        checks._stayed_low(quiet(0.002, 150)) == "low"
        and checks._stayed_low(quiet(0.002, 150, high=70)) == "high"
        and checks._stayed_low(quiet(0.03, 10)) == "unsure"
        and checks._stayed_low(quiet(0.002, 19)) == "unsure"
        and checks._stayed_low([(0.35, 0, 0, 0.0)]) == "unsure"
        and checks._stayed_low([(0.35, 1, 0, 0.0)]) == "high",
    )

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x93: late_count})
    check(
        "one pause of this computer while it reads the controller's count of periods: the watch is repeated, and the check passes with a note",
        res["dio-34-pwm"].status == "pass" and any("was made again" in n and "the count read within 5" in n for n in res["dio-34-pwm"].notes) and n93(link) >= 10,
        f"{res['dio-34-pwm'].summary} {res['dio-34-pwm'].notes} {n93(link)}",
    )

    def late_counts(p: bytearray, link_) -> None:
        if where(link_)[0] and where(link_)[1] == "after":
            time.sleep(0.5)  # ... and at every count after a watch

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x93: late_counts})
    check(
        "such a pause at every count: the time between two counts is never known well, so no count is judged: CHECK, not FAIL",
        res["dio-34-pwm"].status == "check" and "while it read the controller's count of periods (Digital IO 3: duty 50 %" in res["dio-34-pwm"].summary and "count of periods at the 1000 us period" in res["dio-34-pwm"].summary and n93(link) >= 13,
        f"{res['dio-34-pwm'].summary} {n93(link)}",
    )

    def three_more_late(p: bytearray, link_) -> None:
        if where(link_)[0] and where(link_)[1] == "after":
            p[10:14] = (int.from_bytes(p[10:14], "little") + 3).to_bytes(4, "little")
            time.sleep(0.15)

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x93: three_more_late})
    r3 = res["dio-34-pwm"]
    check(
        "a count that is 3 periods too high at every watch does not pass because its reply came 150 ms late: that step is not ok, and the result names the count",
        r3.table["rows"][0][4] != "ok"
        and ((r3.status == "check" and "while it read the controller's count of periods (Digital IO 3: duty 50 %" in r3.summary) or (r3.status == "fail" and "the controller counted" in r3.summary)),  # which step says so depends on where in a period the watch began
        f"{r3.summary} {r3.table['rows'][0]}",
    )


@section(87, timed=True)
def first_review_pwm_record() -> None:
    # the PWM record must stay as the check set it, both ports, at both counts of every watch
    print("== the kit, the modes and the card: faults the review found (PWM: the record stays as set)")
    def not_as_set(step: int, when: str, change):
        def patch(p: bytearray, link_) -> None:
            if where(link_)[:2] == (step, when):
                change(p)

        return patch

    def flag_off(bit: int):
        return lambda p: p.__setitem__(1, p[1] & ~bit)

    for rows_run, when, change, what in (
        (1, "after", flag_off(0x04), "no longer runs after the first watch"),
        (1, "before", flag_off(0x04), "does not run before the first watch"),
        (1, "after", field(4, 2, 750), "has another duty on the other port (Digital IO 4) after the first watch"),
        (1, "after", field(6, 4, 50000), "has another period after the first watch"),
        (1, "after", lambda p: p.__setitem__(1, p[1] | 0x08), "has timed out after the first watch"),
        (2, "after", field(2, 2, 0), "has duty 0 on the other port (Digital IO 3) after the second watch"),
        (2, "after", flag_off(0x02), "says that the pair is not outputs after the second watch"),
        (3, "after", field(4, 2, 750), "has another duty on Digital IO 4 after the watch of the fast period"),
    ):
        res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x93: not_as_set(rows_run, when, change)})
        rp = res["dio-34-pwm"]
        cmds = [f for f in link.sent if f[0] == 0x92]
        with_duty = [i for i, f in enumerate(cmds) if int.from_bytes(f[2:4], "little")]  # the PWM commands with a duty: one for each step that ran
        check(
            f"a PWM record that {what}: FAIL, the count of periods does not save it, and the check sets no more PWM, only duty 0 and the period as found",
            rp.status == "fail"
            and "did not stay as it was set" in rp.summary
            and len(rp.table["rows"]) == rows_run + 1
            and rp.table["rows"][rows_run - 1][4] == "WRONG"
            and with_duty == list(range(1, rows_run + 1))
            and link.end["duty"] == (0, 0)
            and {k: link.end[k] for k in SAFE} == SAFE,
            f"{rp.summary} {[bytes(f).hex() for f in cmds]} {rp.table['rows']} {link.end}",
        )

    def reply_says(to: bytes, change):
        def patch(p: bytearray, link_) -> None:
            if bytes(link_.sent[-1]) == to:
                change(p)

        return patch

    for to, change, at_row, what in (
        (cmd.set_dio34_pwm(4, 250), field(2, 2, 100), 1, "the reply to the duty of Digital IO 4 says that Digital IO 3 now has 10 %"),
        (cmd.set_dio34_pwm(3, 500, 100000), field(4, 2, 750), 0, "the reply to the first step says that Digital IO 4 runs at 75 %"),
        (cmd.set_dio34_pwm(4, 0), field(4, 2, 750), 0, "the reply to duty 0 for Digital IO 4, before the first step, says 75 %"),
        (cmd.set_dio34_pwm(3, 500, 100000), flag_off(0x01), 0, "the reply to the first step says that the board has no PWM"),
    ):
        res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x92: reply_says(to, change)})
        rp = res["dio-34-pwm"]
        cmds = [bytes(f) for f in link.sent if f[0] == 0x92]
        after = cmds[cmds.index(to) + 1 :]
        check(
            f"{what}: FAIL at that step, nothing is watched, and no PWM command with a duty follows",
            rp.status == "fail"
            and "the reply to the command is not what was commanded" in rp.summary
            and rp.table["rows"][at_row][4] == "WRONG"
            and len(rp.table["rows"]) == at_row + 2
            and all(int.from_bytes(f[2:4], "little") == 0 for f in after)
            and link.end["duty"] == (0, 0)
            and {k: link.end[k] for k in SAFE} == SAFE,
            f"{rp.summary} {[f.hex() for f in cmds]} {rp.table['rows']}",
        )

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x92: reply_says(cmd.set_dio34_pwm(3, 0), field(2, 2, 500))})
    rp = res["dio-34-pwm"]
    check(
        "the reply to duty 0 for Digital IO 3, at the end, says 50 %: FAIL, though the last reply and the lines say that all is off",
        rp.status == "fail" and "the replies: duty of Digital IO 3 500, not 0" in rp.summary and rp.table["rows"][3][4] == "WRONG" and [r[4] for r in rp.table["rows"][:3]] == ["ok", "ok", "ok"],
        f"{rp.summary} {rp.table['rows']}",
    )

    def thin_after_stop(p: bytearray, link_) -> None:
        before = next((f[0] for f in reversed(link_.sent[:-1]) if f[0] != 0xAD), None)
        if before == 0x93:
            time.sleep(0.035)  # the reads of the lines that follow a read of the PWM record: about 8 in 0.3 s

    res, link, ctx = kit_run(["cabling", "stop"], patches={0xAD: thin_after_stop})
    stop_rows = [" ".join(str(c) for c in r) for r in res["stop"].table["rows"]]
    check(
        "Stop: the lines after Stop were read too rarely to show that they stayed low, three times: FAIL, not PASS, and all is left safe",
        res["stop"].status == "fail" and any("too few or too far apart" in r for r in stop_rows) and left(link) == SAFE,
        f"{res['stop'].summary} {stop_rows}",
    )

    # the two commands that set the period back, at the very end: their replies are judged whole too
    back_3, off_4 = cmd.set_dio34_pwm(3, 0, 1000), cmd.set_dio34_pwm(4, 0)

    def last_off_4(change):
        def patch(p: bytearray, link_) -> None:
            if bytes(link_.sent[-1]) == off_4 and len([f for f in link_.sent if bytes(f) == off_4]) == 3:
                change(p)

        return patch

    for patch, what, said in (
        (reply_says(back_3, field(2, 2, 500)), "the reply to the command that sets the period back says duty 50 % on Digital IO 3", "duty of Digital IO 3 500, not 0"),
        (reply_says(back_3, field(6, 4, 2000)), "the reply to the command that sets the period back says another period", "period 2000, not 1000"),
        (last_off_4(lambda p: p.__setitem__(1, p[1] | 0x04)), "the last reply of the check says that the PWM runs", "running 1, not 0"),
        (reply_says(back_3, lambda p: (field(4, 2, 250)(p), p.__setitem__(1, p[1] | 0x04))), "the reply to the command that sets the period back says that Digital IO 4 runs at 25 % (a record that agrees with itself)", "duty of Digital IO 4 250, not 0"),
        (last_off_4(lambda p: p.__setitem__(1, p[1] | 0x08)), "the last reply of the check says that the PWM timed out", "timed out 1, not 0"),
    ):
        res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x92: patch})
        rp = res["dio-34-pwm"]
        check(
            f"{what}: FAIL 'could not be set back', though every step before it is ok",
            rp.status == "fail" and "could not be set back" in rp.summary and said in rp.summary and [r[4] for r in rp.table["rows"]] == ["ok", "ok", "ok", "ok"] and link.end["duty"] == (0, 0),
            f"{rp.summary} {[r[4] for r in rp.table['rows']]}",
        )


@section(64, timed=True)
def first_review_pwm_as_found() -> None:
    # two reads of the record before the first PWM command that give two periods
    print("== the kit, the modes and the card: faults the review found (PWM: the record as found, Stop)")
    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], sim={"pwmPeriodUs": 2000})
    first_92 = next(i for i, f in enumerate(link.sent) if f[0] == 0x92)
    as_found = len([f for f in link.sent[:first_92] if f[0] == 0x93]) - 1  # the read "as found" is the one before the last of these

    def found_says_1000(p: bytearray, link_) -> None:
        if n93(link_) == as_found:
            field(6, 4, 1000)(p)

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], sim={"pwmPeriodUs": 2000}, patches={0x93: found_says_1000})
    rp = res["dio-34-pwm"]
    check(
        "the PWM record read twice before the first command gives 1000 us, then 2000 us: FAIL, no PWM command is sent, and the period stays the 2000 us the controller has",
        as_found >= 1 and rp.status == "fail" and "two periods: 1000 us, then 2000 us" in rp.summary and not [f for f in link.sent if f[0] == 0x92] and link.end["period"] == 2000 and {k: link.end[k] for k in SAFE} == SAFE,
        f"{rp.summary} {link.end} {as_found}",
    )
    seen_93 = []

    def refuse_the_next(reply: bytes) -> bytes:
        seen_93.append(1)
        return refuse("Busy")(reply) if len(seen_93) == as_found + 1 else reply

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], sim={"pwmPeriodUs": 2000}, patches={0x93: found_says_1000}, raw={0x93: refuse_the_next})
    rp = res["dio-34-pwm"]
    check(
        "the first read of the PWM record gives a wrong period and the second is refused: FAIL, no PWM command is sent, and the wrong period is not written",
        rp.status == "fail" and not [f for f in link.sent if f[0] == 0x92] and link.end["period"] == 2000 and {k: link.end[k] for k in SAFE} == SAFE,
        f"{rp.summary} {link.end}",
    )

    def base_not_present(p: bytearray, link_) -> None:
        if n93(link_) == as_found + 1:
            p[1] &= ~0x03
            field(4, 2, 65535)(p)

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x93: base_not_present})
    rp = res["dio-34-pwm"]
    check(
        "the PWM record after the pair was made outputs says 'no PWM', 'not outputs' and a duty of 65535: FAIL, and no PWM command is sent",
        rp.status == "fail" and "is not one the firmware can give" in rp.summary and "duty of Digital IO 4 65535" in rp.summary and not [f for f in link.sent if f[0] == 0x92] and {k: link.end[k] for k in SAFE} == SAFE,
        f"{rp.summary} {link.end}",
    )
    for bad_period in (99, 1000001):
        res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x93: field(6, 4, bad_period)})
        rp = res["dio-34-pwm"]
        check(
            f"a PWM record that gives a period of {bad_period} us: FAIL before anything is driven, and no PWM command is sent",
            rp.status == "fail" and f"a period of {bad_period} us, which the firmware cannot have" in rp.summary and not [f for f in link.sent if f[0] == 0x92] and {k: link.end[k] for k in SAFE} == SAFE,
            f"{rp.summary} {link.end}",
        )

    # a pulse at the edge of its limits in a watch that also had too few reads: the watch made again does not undo it
    real_watch, calls = checks._watch_12, []

    def short_pulse_once(ctx_, seconds, what):
        calls.append(what)
        if "while PWM runs (Digital IO 3: duty 50 %" in what and len([c for c in calls if c == what]) == 1:
            time.sleep(seconds)
            return [(at, level, 0, left_at) for at, level, _, left_at in wave(one_short, skip=(0.530, 0.532, 0.534))]
        return real_watch(ctx_, seconds, what)

    checks._watch_12 = short_pulse_once
    try:
        res, link, ctx = kit_run(["cabling", "dio-34-pwm"])
    finally:
        checks._watch_12 = real_watch
    rp = res["dio-34-pwm"]
    check(
        "a pulse of 30 ms that the reads cannot tell from 38 ms, in a watch that was made again: CHECK 'at the edge of its limits' with that watch named, not PASS",
        rp.status == "check" and "A value is at the edge of its limits" in rp.summary and "watch 1" in rp.summary and any("was made again" in n for n in rp.notes) and [r[4] for r in rp.table["rows"]] == ["ok", "ok", "ok", "ok"],
        f"{rp.status} {rp.summary} {rp.notes[-1]} {[r[4] for r in rp.table['rows']]}",
    )

    # Stop: the record after Stop says that the PWM still runs, and the read of the lines is then refused
    def runs_after_stop(p: bytearray, link_) -> None:
        seq = [f[0] for f in link_.sent if f[0] in (0x30, 0x92)]
        if 0x92 in seq and seq[-1] == 0x30:  # the Stop that follows the PWM commands of the Stop check
            p[1] |= 0x04
            field(2, 2, 500)(p)
            field(4, 2, 500)(p)

    watched = []
    real_watch_12 = checks._watch_12

    def refused_watch(ctx_, seconds, what):
        if "after Stop" in what:
            watched.append(what)
            if len(watched) == 2:
                raise checks._Refused("Digital IO 1 and 2 after Stop: refused (status 1: Busy)")
            time.sleep(seconds)
            return [(seconds, 0, 0, 0.0)]  # one read: too few to show that the lines stayed low
        return real_watch_12(ctx_, seconds, what)

    checks._watch_12 = refused_watch
    try:
        res, link, ctx = kit_run(["cabling", "stop"], patches={0x93: runs_after_stop})
    finally:
        checks._watch_12 = real_watch_12
    stop_rows = [" ".join(str(c) for c in r) for r in res["stop"].table["rows"]] if res["stop"].table else []
    check(
        "Stop: the PWM record after Stop says 'running', and the second read of the lines is refused: FAIL as a failed Stop (nothing more is shown or driven), not as a refused read",
        res["stop"].status == "fail" and "Stop or all-off did not do what it must" in res["stop"].summary and any("Stop with PWM" in r and "running" in r for r in stop_rows) and len(watched) == 2 and left(link) == SAFE,
        f"{res['stop'].summary} {stop_rows} {watched}",
    )

    def step_now(link_) -> int:
        pwm = [f for f in link_.sent if f[0] == 0x92]
        return PWM_STEPS.get(bytes(pwm[-1]), 0) if pwm else 0

    def io2_high_in_step_1(p: bytearray, link_) -> None:
        if step_now(link_) == 1:
            p[3] = 1  # Digital IO 2 reads high while only port 3 has a duty

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xAD: io2_high_in_step_1})
    check(
        "Digital IO 2 reads high in the first step, where port 4 has duty 0: FAIL (the other cable is judged too)",
        res["dio-34-pwm"].status == "fail" and "Digital IO 2 read high though its port has duty 0" in res["dio-34-pwm"].summary and res["dio-34-pwm"].table["rows"][0][4] == "WRONG",
        res["dio-34-pwm"].summary,
    )

    def io1_low_in_step_2(p: bytearray, link_) -> None:
        if step_now(link_) == 2:
            p[1] = 0  # Digital IO 1 no longer sees port 3 while both ports run

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xAD: io1_low_in_step_2})
    check(
        "Digital IO 1 stays low in the second step, where both ports run: FAIL, though Digital IO 2 sees its 25 %",
        res["dio-34-pwm"].status == "fail" and "Digital IO 1: low for" in res["dio-34-pwm"].summary and res["dio-34-pwm"].table["rows"][1][4] == "WRONG" and res["dio-34-pwm"].table["rows"][0][4] == "ok",
        res["dio-34-pwm"].summary,
    )
    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x93: lambda p, link_: (late_count(p, link_), no_periods(p))[0]})
    check(
        "that pause does not hide a period counter that stands still: FAIL",
        res["dio-34-pwm"].status == "fail" and "the controller counted 0 periods" in res["dio-34-pwm"].summary,
        res["dio-34-pwm"].summary,
    )
    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xAD: slow_reads, 0x93: no_periods})
    check(
        "slow reads do not hide a fault of the controller: a period counter that stands still fails",
        res["dio-34-pwm"].status == "fail" and "the controller counted 0 periods" in res["dio-34-pwm"].summary,
        res["dio-34-pwm"].summary,
    )
    res, link, ctx = kit_run(["cabling", "dio-34-pwm", "stop"], sim={"pwmPeriodUs": 2000})
    pwm_sent = [bytes(f) for f in link.sent if f[0] == 0x92]
    with_period = [f for f in pwm_sent if len(f) > len(cmd.set_dio34_pwm(3, 0))]
    check(
        "the PWM check sets the period back to the one it found, with both duties 0, and the Stop check sets no period",
        res["dio-34-pwm"].status == "pass" and res["stop"].status == "pass" and with_period[-1] == cmd.set_dio34_pwm(3, 0, 2000) and len(with_period) == 3 and ("Period as found", "2000 us; the script sets it back at the end, with both duties 0") in res["dio-34-pwm"].details,
        f"{summaries(res, ['dio-34-pwm', 'stop'])} {[f.hex(' ') for f in with_period]}",
    )

    def cut_pwm(reply: bytes) -> bytes:
        return reply[:6]  # accepted, with 4 bytes of the record

    res, link, ctx = kit_run(["cabling", "dio-34-pwm", "sd-card"], raw={0x92: cut_pwm}, simulated=False)
    check(
        "a real port: a PWM reply that is accepted and cut short stops the run, like every reply that does not decode; the ports are made inputs",
        res["dio-34-pwm"].status == "fail" and "does not decode" in ctx.state.get("link_failed", "") and res["sd-card"].status == "not_run" and left(link) == SAFE and not ctx.state.get("own_outputs") and not ctx.state.get("outputs_left_on"),
        f"{summaries(res, ['dio-34-pwm', 'sd-card'])} {ctx.state.get('link_failed')}",
    )


@section(5)
def first_review_modes_card() -> None:
    # range limits without a current reading
    print("== the kit, the modes and the card: faults the review found (range limits, the mode, the card)")
    def supply_held(p: bytearray) -> None:
        for i in range(p[10]):
            p[11 + 7 * i + 6] |= 0x04

    res, link, ctx = display_run(["range-refused"], patches={0x97: supply_held})
    check(
        "range limits with no reading of the supply current: CHECK, because the light itself was not judged",
        res["range-refused"].status == "check" and "was not judged" in res["range-refused"].summary and "not judged by the current" in res["range-refused"].table["rows"][0][-1],
        res["range-refused"].summary,
    )

    # the mode, on every way out
    def custom_after_select(p: bytearray, link_) -> None:
        if 0x1D in ops(link_):
            p[1] = 0xFF

    res, link, ctx = display_run(["mode-standard", "mode-locks", "play-pattern"], patches={0x1D: other_mode, 0x1E: custom_after_select})
    check(
        "Standard that the Standard check cannot confirm: the check says so, and nothing is shown in the rest of the run",
        res["mode-standard"].status == "fail" and "could not confirm that Standard is selected again" in res["mode-standard"].summary and res["mode-locks"].status == "not_run" and res["play-pattern"].status == "not_run" and not {0xFF, 0x08, 0x32} & set(ops(link)) and ctx.state.get("mode_left"),
        summaries(res, ["mode-standard", "mode-locks", "play-pattern"]),
    )
    res, link, ctx = display_run(["mode-locks", "play-pattern"], late={0x16}, simulated=False)
    check(
        "a real port: the reply to the refresh rate is lost after the controller took it: Standard is selected again all the same, and read back",
        res["mode-locks"].status == "fail" and ops(link)[-3:] == [0x16, 0x1D, 0x1E] and bytes(link.sent[-2]) == cmd.set_operating_mode(0) and not ctx.state.get("own_mode") and not ctx.state.get("mode_left") and res["play-pattern"].status == "not_run",
        f"{res['mode-locks'].summary} {[hex(o) for o in ops(link)[-4:]]} {ctx.state.get('own_mode')} {ctx.state.get('mode_left')}",
    )
    res, link, ctx = display_run(["mode-locks", "play-pattern"], late={0x16}, dead=DeadAfter(0x16, {0x1D, 0x1E}), simulated=False)
    check(
        "the same, and no answer after it: the check says that Standard is not confirmed, and the run exits with status 1",
        res["mode-locks"].status == "fail" and "could not confirm that Standard is selected again" in res["mode-locks"].summary and ctx.state.get("mode_left") and bringup.exit_status(0, False, {"mode_left": True}) == 1 and bringup.exit_status(0, False, {"own_mode": True}) == 1,
        res["mode-locks"].summary,
    )
    page = report.build_html({"rig": "r", "by": "b", "when": "w", "link": "l", "simulated": False, "board": "10-10-v2", "rows": None, "have": [], "script": "s", "display": True}, cat, res, ctx.trace, ctx.state)
    check("the report of that run starts with a card that says the controller may not be in Standard mode", 0 < page.find("may not be in Standard mode") < page.find('id="checklist"'))
    ctx_end = known(checks.Context(PatchLink(SimLink({"uniform": True, "upMs": 1000})), dict(DISPLAY_ANSWERS)))
    try:
        ctx_end.ask(m.set_refresh_rate(200), "a rate set by a check that then failed")
        ctx_end.state["own_mode"] = True
        first_try = ctx_end.last_standard()
        rec_end = records.decode_operating_mode(ctx_end.ask(m.get_operating_mode(), "mode"))
        second_try_sent = len(ctx_end.link.sent)
        ctx_end.last_standard()
    finally:
        ctx_end.link.close()
    check(
        "the last resort of the run selects Standard and reads it back, and sends nothing when the mode is not the script's",
        first_try is True and not rec_end["custom"] and rec_end["refresh_hz"] == 400 and "own_mode" not in ctx_end.state and len(ctx_end.link.sent) == second_try_sent,
        str(rec_end),
    )

    # the card
    res, link, ctx = display_run(["sd-card"], patches={0xD1: set_byte(2, 0)})
    check(
        "a card on an arena whose shape is not known: CHECK, the fit of the files is not judged",
        res["sd-card"].status == "check" and "was not judged" in res["sd-card"].summary and all(r[-1] == "not judged" for r in res["sd-card"].table["rows"]),
        res["sd-card"].summary,
    )
    real_max = checks.CARD_INFO_MAX
    try:
        checks.CARD_INFO_MAX = 3
        res, link, ctx = display_run(["sd-card"])
    finally:
        checks.CARD_INFO_MAX = real_max
    check("a card with more files than the check reads: CHECK, with how many were read", res["sd-card"].status == "check" and f"The first 3 of its {CARD_FILES} pattern files" in res["sd-card"].summary, res["sd-card"].summary)

    list_changed = {"on": False}

    def new_generation(p: bytearray) -> None:
        if list_changed["on"]:
            p[8:10] = ((int.from_bytes(p[8:10], "little") + 1) & 0xFFFF).to_bytes(2, "little")

    real_readback = checks.CHECKS["sd-readback"]

    def readback_after_change(ctx_):
        list_changed["on"] = True
        return real_readback(ctx_)

    checks.CHECKS["sd-readback"] = readback_after_change
    try:
        res, link, ctx = display_run(["sd-demo-patterns", "sd-readback"], patches={0x8C: new_generation})
    finally:
        checks.CHECKS["sd-readback"] = real_readback
    check(
        "a file list that changed between the first read of the test patterns and the read-back: the read-back fails and the run stops",
        res["sd-demo-patterns"].status == "pass" and res["sd-readback"].status == "fail" and "changed while they were read" in res["sd-readback"].summary and "changed" in ctx.state.get("link_failed", ""),
        f"{res['sd-demo-patterns'].summary} / {res['sd-readback'].summary}",
    )


@section(44, timed=True)
def second_review() -> None:
    # ── what the second review of 2026-12-30 found ──
    print("== the kit, the modes and the card: faults the second review found")

    def really(link_) -> dict:
        """The four values of SAFE as the simulated controller itself gives them after the run."""
        return {k: link_.end[k] for k in SAFE} if link_.end else {}

    res, link, ctx = kit_run(KIT_IDS + ["stop"])
    check(
        "after a whole run of the kit checks the simulated controller itself has all four ports as inputs, Analog Out at 0 V, both duties 0, the period it had, Standard, no display",
        really(link) == SAFE and link.end["duty"] == (0, 0) and link.end["period"] == 1000 and link.end["standard"] and not link.end["running"],
        str(link.end),
    )

    def never_input(p: bytearray) -> None:
        p[0] = 2  # Digital IO 1 reads back as an output from the first read on

    after_unsafe = ["range-refused", "mode-locks", "analog-out", "dio-12-out"]
    res, link, ctx = kit_run(["cabling"] + after_unsafe, patches={0xAD: never_input})
    check(
        "a safe state that is not reached before anything was driven: the run ends like after an output left on, and the report does not say that the ports are inputs",
        res["cabling"].status == "fail"
        and "MAY STILL BE DRIVEN" in res["cabling"].summary
        and all(res[k].status == "not_run" for k in after_unsafe)
        and drove(link) == []
        and not {0xFF, 0x32, 0x16, 0x1D} & set(ops(link))
        and ctx.state.get("outputs_left_on")
        and "COULD NOT CONFIRM" in report._kit_said({"kit": "plain"}, ctx.state),
        f"{summaries(res, ['cabling'] + after_unsafe)} {drove(link)}",
    )

    def no_pair(p: bytearray, link_) -> None:
        if any(f[0] == 0xAC and f[2] >= 2 for f in link_.sent):
            p[0] &= ~0x01  # the record of Digital IO 3 and 4 says that the board has none

    res, link, ctx = kit_run(["cabling", "analog-out"], patches={0xAF: no_pair})
    check(
        "the last resort does not take a record that says the board has no Digital IO 3 and 4 for inputs",
        res["cabling"].status == "fail" and ctx.state.get("outputs_left_on") and res["analog-out"].status == "not_run",
        summaries(res, ["cabling", "analog-out"]),
    )

    # Analog Out on a Digital IO port
    for port in (1, 3):
        res, link, ctx = kit_run(KIT_IDS, sim={"aoOn": port, "noCable": "ao"})
        check(
            f"Analog Out connected to Digital IO {port} by mistake: cabling says so, no Digital IO port is made an output, and no kit check runs",
            res["cabling"].status == "fail"
            and f"Analog Out moves Digital IO {port}" in res["cabling"].summary
            and all(res[k].status == "not_run" for k in KIT_IDS[1:])
            and not any((f[0] == 0xAC and f[2] >= 2) or (f[0] == 0xAE and f[1] == 1) or f[0] in (0xAA, 0x92) for f in link.sent)
            and really(link) == SAFE,
            f"{summaries(res, KIT_IDS)} {drove(link)}",
        )

    def not_released(p: bytearray, link_) -> None:
        if any(f[0] == 0xAC and f[1] == 1 and f[2] >= 2 for f in link_.sent):
            p[0] = 2  # Digital IO 1 stays an output after it was made an input again

    res, link, ctx = kit_run(["cabling", "dio-12-out"], patches={0xAD: not_released})
    check(
        "cabling: Digital IO 1 that is not an input again is found before Digital IO 2 is made an output",
        res["cabling"].status == "fail" and not any(f[0] == 0xAC and f[1] == 2 and f[2] >= 2 for f in link.sent) and not two_outputs(link) and res["dio-12-out"].status == "not_run",
        f"{summaries(res, ['cabling', 'dio-12-out'])} {drove(link)}",
    )

    def pair_turns_output(p: bytearray, link_) -> None:
        r = {1: 1, 2: 1}
        for f in link_.sent:
            if f[0] == 0xAC:
                r[f[1]] = f[2]
        if r[1] >= 2 and r[2] >= 2:
            p[1] = 1  # somebody else made Digital IO 3 and 4 outputs while ports 1 and 2 drive

    res, link, ctx = kit_run(["cabling", "dio-12-out", "dio-12-in"], patches={0xAF: pair_turns_output})
    levels_sent = [f for f in link.sent if f[0] == 0xAA]
    check(
        "both ends of a cable found as outputs in the middle of a check: the check stops at that step, the run ends, and the ports are made inputs",
        res["dio-12-out"].status == "fail" and "both ends of a cable drive" in res["dio-12-out"].summary and "both ends of a cable drive" in ctx.state.get("link_failed", "") and res["dio-12-in"].status == "not_run" and len(levels_sent) == 4 + 2 and really(link) == SAFE,
        f"{summaries(res, ['dio-12-out', 'dio-12-in'])} {len(levels_sent)} {link.end}",
    )

    # a restart of the controller during a display: nothing more is driven either
    def restart_in_display(p: bytearray, link_) -> None:
        if 0xFF in ops(link_):
            p[2:6] = (300).to_bytes(4, "little")

    res, link, ctx = kit_run(["cabling", "range-refused", "analog-out", "dio-12-out"], patches={0xCA: restart_in_display})
    check(
        "a restart of the controller during a display: the kit checks after it do not run, and nothing is driven after it",
        res["cabling"].status == "pass" and res["range-refused"].status == "fail" and all(res[k].status == "not_run" and "Nothing more is driven either" in res[k].summary for k in ("analog-out", "dio-12-out")),
        summaries(res, ["cabling", "range-refused", "analog-out", "dio-12-out"]),
    )

    # PWM
    meta_real = {"rig": "r", "by": "b", "when": "w", "link": "l", "simulated": False, "board": "10-10-v2", "rows": None, "have": [], "script": "s", "kit": "plain"}
    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], sim={"pwmPeriodUs": 2000}, late={0x92}, simulated=False)
    page = report.build_html(meta_real, cat, res, ctx.trace, ctx.state)
    check(
        "a real port: the reply to the first PWM command (port 4 to duty 0, no period) is lost: the ports are made inputs, and nothing says that the period was changed, because no period was sent",
        res["dio-34-pwm"].status == "fail"
        and not any("could not set it back" in n for n in res["dio-34-pwm"].notes)
        and "The PWM period of Digital IO 3 and 4 may be changed" not in page
        and really(link) == SAFE
        and link.end["period"] == 2000
        and link.end["duty"] == (0, 0)
        and len([f for f in link.sent if f[0] == 0x92]) == 1
        and not ctx.state.get("outputs_left_on"),
        f"{res['dio-34-pwm'].summary} {res['dio-34-pwm'].notes} {link.end}",
    )
    second = []

    def cut_second_pwm(reply: bytes) -> bytes:
        second.append(1)
        return reply[:6] if len(second) == 2 else reply

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], sim={"pwmPeriodUs": 2000}, raw={0x92: cut_second_pwm}, simulated=False)
    page = report.build_html(meta_real, cat, res, ctx.trace, ctx.state)
    check(
        "a real port: the reply to the first PWM command with a period is cut short: the ports are made inputs, and the check and the report say that the period may be changed",
        res["dio-34-pwm"].status == "fail"
        and any("could not set it back to the 2000 us" in n for n in res["dio-34-pwm"].notes)
        and "The PWM period of Digital IO 3 and 4 may be changed" in page
        and really(link) == SAFE
        and link.end["period"] == 100000
        and link.end["duty"] == (0, 0)
        and not ctx.state.get("outputs_left_on"),
        f"{res['dio-34-pwm'].summary} {res['dio-34-pwm'].notes} {link.end}",
    )

    def fast_reads_off(p: bytearray, link_) -> None:
        if bytes(link_.sent[-1]) == cmd.set_dio34_pwm(3, 500, 1000):
            p[1] &= ~0x04
            p[2:4] = bytes(2)

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0x92: fast_reads_off})
    check(
        "a PWM record that reads back duty 0 and not running at the fast period fails, whatever the other end saw",
        res["dio-34-pwm"].status == "fail" and "the reply to the command is not what was commanded" in res["dio-34-pwm"].summary and "running 0, not 1" in res["dio-34-pwm"].summary and "duty of Digital IO 3 0, not 500" in res["dio-34-pwm"].summary,
        res["dio-34-pwm"].summary,
    )

    # the fast period: the share of high reads is a sample of the duty
    def in_fast_watch(link_) -> bool:
        pwm = [f for f in link_.sent if f[0] == 0x92]
        return bool(pwm) and bytes(pwm[-1]) == cmd.set_dio34_pwm(3, 500, 1000)

    def always_high_fast(p: bytearray, link_) -> None:
        if in_fast_watch(link_):
            p[1] = 1

    fast_reads = []

    def more_high_fast(p: bytearray, link_) -> None:
        if in_fast_watch(link_):
            fast_reads.append(1)
            p[1] = int(len(fast_reads) % 3 != 0)  # two reads of three are high, whatever the line does: 67 %

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xAD: always_high_fast})
    check(
        "the fast period: a line that reads high every time fails",
        res["dio-34-pwm"].status == "fail" and "high in 100 % of the reads" in res["dio-34-pwm"].summary and res["dio-34-pwm"].table["rows"][2][4] == "WRONG",
        res["dio-34-pwm"].summary,
    )
    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xAD: more_high_fast})
    row = res["dio-34-pwm"].table["rows"][2]
    check(
        "the fast period: a share of high reads between the limit and twice the limit is not judged (a sample): CHECK, and the result gives the share",
        res["dio-34-pwm"].status == "check" and "not judged" in row[4] and "Digital IO 1 high in 67 % of the reads (50 % set)" in res["dio-34-pwm"].summary and "oscilloscope or an AD3" in res["dio-34-pwm"].summary and "fewer programs" not in res["dio-34-pwm"].summary,
        f"{res['dio-34-pwm'].summary} {row}",
    )

    # refusals for the right reason
    def busy(reply: bytes) -> bytes:
        return bytes([reply[0], 1]) + b"busy" if reply[1] else reply

    res, link, ctx = display_run(["range-refused"], raw={0xFF: busy})
    check(
        "a range 7 that is refused with an answer that does not name the range: CHECK, the refusal may have another cause",
        res["range-refused"].status == "check" and "does not name the range" in res["range-refused"].summary and "busy" in res["range-refused"].summary,
        res["range-refused"].summary,
    )

    def display_gone(p: bytearray, link_) -> None:
        if len(link_.sent) >= 2 and bytes(link_.sent[-2]) == cmd.set_operating_mode(1):
            p[7] &= ~0x01

    res, link, ctx = display_run(["mode-locks"], patches={0x1E: display_gone})
    check(
        "a refused mode change that stops the display fails the mode rules",
        res["mode-locks"].status == "fail" and "the display STOPPED" in res["mode-locks"].summary and link.end["standard"],
        res["mode-locks"].summary,
    )

    # calibration record of the known version, cut short
    res, link, ctx = display_run(["analog-cal-check", "sd-card"], raw={0xA7: lambda reply: bytes([0xA7, 0, 2, 12, 0])}, simulated=False)
    check(
        "a real port: a calibration record of the known version that is cut short stops the run, like every reply that does not decode",
        res["analog-cal-check"].status == "fail" and "does not decode" in ctx.state.get("link_failed", "") and res["sd-card"].status == "not_run",
        f"{res['analog-cal-check'].summary} / {res['sd-card'].summary}",
    )

    # the card: the number of files between two checks
    emptied = {"on": False}

    def no_files(p: bytearray) -> None:
        if emptied["on"]:
            p[:] = bytes(len(p))

    real_patterns = checks.CHECKS["sd-demo-patterns"]

    def patterns_after_change(ctx_):
        emptied["on"] = True
        return real_patterns(ctx_)

    checks.CHECKS["sd-demo-patterns"] = patterns_after_change
    try:
        res, link, ctx = display_run(["sd-card", "sd-demo-patterns"], patches={0x80: no_files})
    finally:
        checks.CHECKS["sd-demo-patterns"] = real_patterns
    check(
        "a card that held 13 files in one check and none in the next: the second check fails, and the run stops",
        res["sd-card"].status == "pass" and res["sd-demo-patterns"].status == "fail" and "changed while they were read" in res["sd-demo-patterns"].summary and "holds 0 now" in ctx.state.get("link_failed", ""),
        f"{res['sd-card'].summary} / {res['sd-demo-patterns'].summary} / {ctx.state.get('link_failed')}",
    )


@section(7)
def health_and_card() -> None:
    # ── health, and the card as a whole ──
    print("== health and the SD card")
    res, link, ctx = display_run(["health"])
    check(
        "health passes when the up-time grows with the clock and the crash record is empty; the record is asked for",
        res["health"].status == "pass" and ("Crash record", "none") in res["health"].details and 0xCC in ops(link),
        f"{res['health'].summary} {res['health'].details}",
    )
    res, link, ctx = display_run(["health"], sim_options={"uniform": True, "crash": "fault"})
    check("a crash record with a fault (written in on the line) fails, with the fault and its address", res["health"].status == "fail" and "HardFault at 0x6000ABCD" in res["health"].summary, res["health"].summary)
    res, link, ctx = display_run(["health"], raw={0xCC: lambda reply: cut_to(reply, 40)})
    check(
        "a crash record that was cut fails the health check and stops the run: what it held is not read as none",
        res["health"].status == "fail" and "could not be read" in res["health"].summary and "crash report: payload too short (40 bytes" in (ctx.state.get("link_failed") or ""),
        f"{res['health'].status}: {res['health'].summary} / {ctx.state.get('link_failed')}",
    )

    res, link, ctx = display_run(["health"], patches={0xCA: restarted_late})
    check("an up-time that goes back during the run fails: the controller restarted", res["health"].status == "fail" and "restarted during this run" in res["health"].summary, res["health"].summary)

    real_slack = checks.UPTIME_SLACK_MS
    try:
        checks.UPTIME_SLACK_MS = -1  # any reading that did not grow with the clock counts
        res, link, ctx = display_run(["health"], patches={0xCA: uptime_frozen})
    finally:
        checks.UPTIME_SLACK_MS = real_slack
    check("an up-time that does not grow with the clock is taken as a restart", res["health"].status == "fail" and "restarted during this run" in res["health"].summary, res["health"].summary)

    # A card with the nine test patterns and one old file: a demo pattern of the repository,
    # which stores a duty (made before 2026-12-21).
    old = ROOT / "patterns" / "g6_2x10" / "patterns" / "001_all_on.pat"
    check("the demo pattern 001_all_on.pat is an old file (it stores a duty); a file made again needs another old file here", bool(patfile.read(old.read_bytes(), pixels=False)["duty"]))
    res, link, ctx = display_run(["sd-card", "old-patterns", "sd-readback"], sim_options={"uniform": True, "patterns": False, "card": [str(old)]})
    check(
        "the card check lists every pattern with its info, and names the card",
        res["sd-card"].status == "pass" and "all 10 pattern files" in res["sd-card"].summary and ("Card", "SDHC/SDXC, 17.2 GB, FAT32, MCARD") in res["sd-card"].details and len(res["sd-card"].table["rows"]) == 10,
        f"{res['sd-card'].summary} {res['sd-card'].details}",
    )
    check("the old file on the simulated card is found: CHECK, with its name", res["old-patterns"].status == "check" and "001_all_on.pat" in res["old-patterns"].summary and len(res["old-patterns"].table["rows"]) == 1, res["old-patterns"].summary)
    check("the list of the card is read once for the two checks that use it", len([f for f in link.sent if f[0] == 0x88]) == 10, str(len([f for f in link.sent if f[0] == 0x88])))
    check("a test pattern is read back a second time, byte for byte", res["sd-readback"].status == "pass" and "byte for byte" in res["sd-readback"].summary and "bringup_08_ramp_move_20f.pat" in res["sd-readback"].summary, res["sd-readback"].summary)
    def third_levels(p: bytearray, link_) -> None:
        if len([f for f in link_.sent if f[0] == 0x88]) == 3:
            p[2] = 7

    res, link, ctx = display_run(["old-patterns", "sd-card", "health"], patches={0x88: third_levels}, simulated=False)
    check(
        "a pattern info that the controller accepts and that does not decode (levels code 7), on a real port: the check that lists the card first FAILS with the file and the library's reason, the run stops, and it is not a run with no failed check",
        res["old-patterns"].status == "fail" and "does not decode" in res["old-patterns"].summary and "7" in res["old-patterns"].summary and "(file " in res["old-patterns"].summary and "pattern info of" in (ctx.state.get("link_failed") or "") and [f for f in link.sent if f[0] == 0x88][3:] == [],
        f"{res['old-patterns'].status}: {res['old-patterns'].summary} / {ctx.state.get('link_failed')}",
    )

    res, link, ctx = display_run(["sd-card", "old-patterns"], sim_options={"uniform": True, "patterns": False, "testPatterns": False})
    check("an empty card: CHECK for the card, and no old file", res["sd-card"].status == "check" and "holds no pattern file" in res["sd-card"].summary and res["old-patterns"].status == "pass", f"{res['sd-card'].summary} / {res['old-patterns'].summary}")
    res, link, ctx = display_run(["old-patterns"], sim_options={"uniform": True, "patterns": False})
    check("a card with the test patterns only holds no old file", res["old-patterns"].status == "pass" and "all 9 pattern files store a brightness range" in res["old-patterns"].summary, res["old-patterns"].summary)

    def not_mounted(reply: bytes) -> bytes:
        b = bytearray(reply)
        b[1], b[3] = 1, b[3] & ~0x01  # as the firmware sends it: status 1, and the record with the mounted flag clear
        return bytes(b)

    res, link, ctx = display_run(["sd-card"], raw={0xCD: not_mounted})
    check("a card record that says no card is mounted fails, and the list is not read", res["sd-card"].status == "fail" and "no SD card" in res["sd-card"].summary and 0x88 not in ops(link), res["sd-card"].summary)

    def flag_only(p: bytearray) -> None:
        p[1] &= ~0x01

    res, link, ctx = display_run(["sd-card"], patches={0xCD: flag_only})
    check("a card record whose mounted flag and status do not agree is not taken as a record", res["sd-card"].status == "fail" and "does not decode" in res["sd-card"].summary and 0x88 not in ops(link), res["sd-card"].summary)

    def twelve_columns(p: bytearray, link_) -> None:
        if link_.sent[-1][1] == 2:
            p[4] = 12

    res, link, ctx = display_run(["sd-card"], patches={0x88: twelve_columns})
    check(
        "a pattern made for another arena: CHECK, with the file and why",
        res["sd-card"].status == "check" and f"1 of its {CARD_FILES} pattern files is made for another arena" in res["sd-card"].summary and "12 columns, and this arena has 10" in res["sd-card"].table["rows"][1][-1],
        f"{res['sd-card'].summary}",
    )

    def third_refused(reply: bytes, n=[0]) -> bytes:
        n[0] += 1
        return reply if n[0] != 3 else bytes([0x88, 1]) + b"File error"

    res, link, ctx = display_run(["sd-card", "old-patterns"], raw={0x88: third_refused}, sim_options={"uniform": True, "patterns": False})  # the test patterns only: no file stores a duty
    check(
        "a pattern whose info the controller cannot read: the card check fails and names it; the old-file check says that one was not read",
        res["sd-card"].status == "fail" and "could not read 1 of the pattern files" in res["sd-card"].summary and res["old-patterns"].status == "check" and "1 more were not read" in res["old-patterns"].summary,
        f"{res['sd-card'].summary} / {res['old-patterns'].summary}",
    )

    def second_read_differs(p: bytearray, link_) -> None:
        req = link_.sent[-1]
        if blen(req) and req[3:7] == bytes(4):
            starts = [f for f in link_.sent if f[0] == 0x8C and f[1:3] == req[1:3] and blen(f) and f[3:7] == bytes(4)]
            if len(starts) >= 2:
                p[-1] ^= 0xFF  # the last byte of the first block of the second read

    res, link, ctx = display_run(["sd-readback"], patches={0x8C: second_read_differs})
    check("a file that reads back with other content the second time fails, with the byte", res["sd-readback"].status == "fail" and f"other content from byte {BLOCK - 1}" in res["sd-readback"].summary, res["sd-readback"].summary)
    res, link, ctx = display_run(["sd-readback"], sim_options={"uniform": True, "testPatterns": False})
    check("no test pattern on the card: the read-back is NOT RUN and says why", res["sd-readback"].status == "not_run" and "No test pattern is on the card" in res["sd-readback"].summary, res["sd-readback"].summary)


@section(41)
def third_review() -> None:
    # ── what the third review of 2026-12-30 found ──
    print("== the kit, the modes and the card: faults the third review found")

    def now_out_12(link_) -> bool:
        r = {1: 1, 2: 1}
        for f in link_.sent:
            if f[0] == 0xAC:
                r[f[1]] = f[2]
        return r[1] >= 2 or r[2] >= 2

    def pair_out_while_a_port_drives(p: bytearray, link_) -> None:
        if now_out_12(link_):
            p[1] = 1  # Digital IO 3 and 4 read as outputs while port 1 or 2 drives

    res, link, ctx = kit_run(["cabling", "dio-12-out"], patches={0xAF: pair_out_while_a_port_drives})
    check(
        "cabling: Digital IO 3 and 4 found as outputs while port 1 drives: one level was sent and no more, the run ends, the ports are inputs",
        res["cabling"].status == "fail"
        and "both ends of a cable drive" in res["cabling"].summary
        and "both ends of a cable drive" in ctx.state.get("link_failed", "")
        and len([f for f in link.sent if f[0] == 0xAA]) == 1
        and ctx.state.get("kit") is None
        and res["dio-12-out"].status == "not_run"
        and {k: link.end[k] for k in SAFE} == SAFE,
        f"{summaries(res, ['cabling', 'dio-12-out'])} {len([f for f in link.sent if f[0] == 0xAA])} {link.end}",
    )

    def port1_out_while_pwm(p: bytearray, link_) -> None:
        d34 = [f[1] for f in link_.sent if f[0] == 0xAE]
        if d34 and d34[-1] == 1 and any(f[0] == 0x92 for f in link_.sent):
            p[0] = 2  # Digital IO 1 reads as an output while PWM runs on ports 3 and 4

    res, link, ctx = kit_run(["cabling", "dio-34-pwm"], patches={0xAD: port1_out_while_pwm})
    zero_pwm = (cmd.set_dio34_pwm(3, 0, 1000), cmd.set_dio34_pwm(3, 0), cmd.set_dio34_pwm(4, 0))
    with_duty = [f for f in link.sent if f[0] == 0x92 and bytes(f) not in zero_pwm]
    check(
        "PWM: Digital IO 1 found as an output while ports 3 and 4 drive: no PWM command with a duty follows, the run ends, the ports are inputs",
        res["dio-34-pwm"].status == "fail" and "both ends of a cable drive" in res["dio-34-pwm"].summary and "both ends of a cable drive" in ctx.state.get("link_failed", "") and len(with_duty) == 1 and {k: link.end[k] for k in SAFE} == SAFE and link.end["duty"] == (0, 0),
        f"{res['dio-34-pwm'].summary} {[bytes(f).hex(' ') for f in with_duty]} {link.end}",
    )

    once_after_stop = []

    def pair_out_after_stop(p: bytearray, link_) -> None:
        o = [f[0] for f in link_.sent]
        if 0xFF in o and 0x30 in o[o.index(0xFF) :] and not once_after_stop:
            once_after_stop.append(1)
            p[1] = 1  # read once as outputs after Stop, while Digital IO 1 and 2 are still outputs

    res, link, ctx = kit_run(["cabling", "stop"], patches={0xAF: pair_out_after_stop})
    check(
        "Stop check: Digital IO 3 and 4 found as outputs while ports 1 and 2 are outputs: the check stops there, the run ends, the ports are inputs",
        res["stop"].status == "fail" and "both ends of a cable drive" in res["stop"].summary and "both ends of a cable drive" in ctx.state.get("link_failed", "") and ops(link).count(0xFF) == 1 and {k: link.end[k] for k in SAFE} == SAFE and not link.end.get("running"),
        f"{res['stop'].summary} {ops(link).count(0xFF)} {link.end}",
    )

    # A display of another program, seen by the readings before a display: nothing of the
    # check is sent, and no last resort changes what the script never set.
    writes = {0xAE, 0xAC, 0xA0, 0xA3, 0xAA, 0x92, 0x1D, 0x16, 0x30, 0xFF}
    for ids in (["cabling", "stop"], ["mode-standard"]):
        res, link, ctx = kit_run(ids)
        n_health = ops(link)[: ops(link).index(0xFF)].count(0xCA)
        for real in (True, False):
            res, link, ctx = kit_run(ids, patches={0xCA: display_at(n_health)}, simulated=not real)
            o = ops(link)
            after = o[[i for i, x in enumerate(o) if x == 0xCA][n_health - 1] + 1 :]
            check(
                f"{ids[-1]}: somebody's display seen by the reading before the display ({'a real port' if real else 'the simulated controller'}): no port, mode or display command follows, also not at the end",
                res[ids[-1]].status == "fail" and "changed nothing" in res[ids[-1]].summary and not writes & set(after) and not ctx.state.get("own_outputs") and not ctx.state.get("own_mode") and not ctx.state.get("own_display") and not ctx.state.get("outputs_left_on"),
                f"{res[ids[-1]].summary[:160]} {[hex(x) for x in after]}",
            )

    # Stop comes before the outputs when the script's display may be on
    res, link, ctx = kit_run(["cabling", "stop"], dead={0xFF}, simulated=False)
    o = ops(link)
    check(
        "a real port: no reply to all-on in the Stop check: Stop is the next command, before the seven requests of the outputs",
        res["stop"].status == "fail" and o[o.index(0xFF) + 1] == 0x30 and 0xAE in o[o.index(0xFF) + 2 :] and {k: link.end[k] for k in SAFE} == SAFE and not ctx.state.get("outputs_left_on") and not ctx.state.get("display_left_on"),
        f"{res['stop'].summary[:160]} {[hex(x) for x in o[o.index(0xFF) : o.index(0xFF) + 12]]} {link.end}",
    )

    # the two replies that set the PWM period back go through the decode rule
    res, link, ctx = kit_run(["cabling", "dio-34-pwm"])
    n92 = ops(link).count(0x92)

    def cut_nth_pwm(n: int):
        seen = []

        def cut(reply: bytes) -> bytes:
            seen.append(1)
            return reply[:6] if len(seen) == n else reply

        return cut

    for n, what in ((n92 - 1, "the period"), (n92, "the duty of Digital IO 4")):
        res, link, ctx = kit_run(["cabling", "dio-34-pwm", "sd-card"], raw={0x92: cut_nth_pwm(n)}, simulated=False)
        check(
            f"a real port: the reply that sets {what} back is accepted and cut short: the check fails and the run stops",
            res["dio-34-pwm"].status == "fail" and "does not decode" in ctx.state.get("link_failed", "") and res["sd-card"].status == "not_run" and {k: link.end[k] for k in SAFE} == SAFE,
            f"{res['dio-34-pwm'].summary[:200]} {ctx.state.get('link_failed')} {link.end}",
        )

    # a restart: seen when the up-time is read, and the report does not say that the ports were left as inputs
    res, link, ctx = kit_run(["mode-standard", "cabling", "dio-12-out", "health"], patches={0xCA: restarted_late})
    said = report._kit_said({"kit": "plain"}, ctx.state)
    check(
        "a restart between two checks: the checks after it show nothing and drive nothing, and the report says that the ports are as after a start",
        all(res[k].status == "not_run" for k in ("mode-standard", "cabling", "dio-12-out")) and res["health"].status == "fail" and ctx.state.get("restarted") and drove(link) == [] and 0xFF not in ops(link) and 0x1D not in ops(link) and "RESTARTED" in said and "left as inputs" not in said,
        f"{summaries(res, ['mode-standard', 'cabling', 'dio-12-out', 'health'])} {drove(link)} {said}",
    )

    # health: an up-time that stands still
    real_span = checks.UPTIME_MIN_SPAN_S
    try:
        checks.UPTIME_MIN_SPAN_S = 0.0  # this run is shorter than a second
        res, link, ctx = display_run(["health"], patches={0xCA: uptime_frozen})
    finally:
        checks.UPTIME_MIN_SPAN_S = real_span
    check("an up-time that stands still through the run fails, with the tolerance of a real run", res["health"].status == "fail" and "did not grow" in res["health"].summary, res["health"].summary)
    res, link, ctx = display_run(["health"])
    check("the firmware gives its crash record, and it is empty: the health check passes and says that there is none", res["health"].status == "pass" and bool((ctx.state.get("fw") or {}).get("crash_report")) and "No crash record" in res["health"].summary, res["health"].summary)

    # the card record: a refusal is not a record
    def busy_card(reply: bytes) -> bytes:
        text = b"controller busy: try again in a moment, please"
        return bytes([0xCD, 1]) + text  # status 1, like every refusal, and as long as the record

    res, link, ctx = display_run(["sd-card"], raw={0xCD: busy_card})
    check("a refusal of the card record that is as long as the record is not taken for a mounted card", res["sd-card"].status == "fail" and "did not give the SD card record" in res["sd-card"].summary and 0x88 not in ops(link), res["sd-card"].summary)

    def refused_info(reply: bytes) -> bytes:
        text = b"busy"
        return bytes([0x88, 3]) + text

    res, link, ctx = display_run(["sd-card"], raw={0x88: refused_info})
    check("pattern info that is refused: the card check fails with the controller's answer and does not call the card damaged on one run", res["sd-card"].status == "fail" and "busy" in res["sd-card"].summary and "When a second run says the same" in res["sd-card"].summary, res["sd-card"].summary)


@section(55, timed=True)
def fourth_review() -> None:
    # ── what the fourth review of 2026-12-30 found ──
    print("== the kit, the modes and the card: faults the fourth review found")

    def pair_out_while_ao_up(p: bytearray, link_) -> None:
        ao = [int.from_bytes(f[1:3], "little") for f in link_.sent if f[0] == 0xA0]
        if ao and ao[-1] > 0:
            p[1] = 1  # Digital IO 3 and 4 read as outputs at the first step of the cabling check

    res, link, ctx = kit_run(["cabling", "dio-12-out"], patches={0xAF: pair_out_while_ao_up})
    check(
        "cabling: Digital IO 3 and 4 found as outputs before any port was driven: no port is made an output, the run ends",
        res["cabling"].status == "fail"
        and "did not read as an input" in res["cabling"].summary
        and "not an input in the cabling check" in ctx.state.get("link_failed", "")
        and not [f for f in link.sent if (f[0] == 0xAC and f[2] >= 2) or f[0] == 0xAA or (f[0] == 0xAE and f[1] == 1)]
        and res["dio-12-out"].status == "not_run"
        and {k: link.end[k] for k in SAFE} == SAFE,
        f"{summaries(res, ['cabling', 'dio-12-out'])} {drove(link)} {link.end}",
    )
    for port in (1, 3):
        res, link, ctx = kit_run(["cabling", "dio-12-out"], sim={"aoOn": port, "noCable": "ao", "dioHighMv": 3500})
        check(
            f"Analog Out on Digital IO {port}, and an input that reads high only from 3.5 V on (5 V logic): found at the 4.5 V step, and no port is made an output",
            res["cabling"].status == "fail" and "Analog Out is connected to a Digital IO port" in res["cabling"].summary and not [f for f in link.sent if (f[0] == 0xAC and f[2] >= 2) or f[0] == 0xAA or (f[0] == 0xAE and f[1] == 1)] and res["dio-12-out"].status == "not_run",
            f"{summaries(res, ['cabling', 'dio-12-out'])} {drove(link)}",
        )
    res, link, ctx = kit_run(["cabling", "dio-12-out", "dio-34"], sim={"noCable": "ao"})
    check(
        "the cable from Analog Out to Analog In 1 is not found: the script does not know where Analog Out goes, so no Digital IO port is made an output",
        res["cabling"].status == "fail"
        and "does not know where Analog Out is connected" in res["cabling"].summary
        and not [f for f in link.sent if (f[0] == 0xAC and f[2] >= 2) or f[0] == 0xAA or (f[0] == 0xAE and f[1] == 1)]
        and res["dio-12-out"].status == "not_run"
        and res["dio-34"].status == "not_run",
        f"{summaries(res, ['cabling', 'dio-12-out', 'dio-34'])} {drove(link)}",
    )

    # the reply to a mode selection says whether a display runs
    def says_running(p: bytearray) -> None:
        p[7] |= 0x01

    for real in (True, False):
        res, link, ctx = display_run(["mode-standard"], patches={0x1D: says_running}, simulated=not real)
        check(
            f"the reply to the selection of Standard says that a display runs ({'a real port' if real else 'the simulated controller'}): the display is not the script's, so no all-on and no Stop follow",
            res["mode-standard"].status == "fail" and "a display is running" in ctx.state.get("link_failed", "") and not {0xFF, 0x30, 0x32, 0x08} & set(ops(link)) and not ctx.state.get("own_display"),
            f"{res['mode-standard'].summary[:160]} {ctx.state.get('link_failed')} {[hex(x) for x in ops(link)[-6:]]}",
        )

    def cut_mode(reply: bytes) -> bytes:
        return reply[:5]  # accepted, with 3 bytes of the record

    res, link, ctx = display_run(["mode-standard", "mode-locks"], raw={0x1D: cut_mode}, simulated=False)
    check(
        "a real port: the reply to the selection of Standard is accepted and cut short: the run stops, and nothing is shown",
        res["mode-standard"].status == "fail" and "does not decode" in ctx.state.get("link_failed", "") and res["mode-locks"].status == "not_run" and 0xFF not in ops(link),
        f"{res['mode-standard'].summary[:160]} {ctx.state.get('link_failed')}",
    )

    # Stop: a step that is wrong ends the check and what shows light or drives
    def duty4_zero(p: bytearray, link_) -> None:
        if bytes(link_.sent[-1]) == cmd.set_dio34_pwm(4, 500):
            p[4:6] = bytes(2)  # the controller says that Digital IO 4 has no duty

    res, link, ctx = kit_run(["cabling", "stop", "dio-12-out"], patches={0x92: duty4_zero})
    check(
        "Stop check: PWM that did not start on both ports before Stop is not credited; the last step is not run, and nothing more is shown or driven in the run",
        res["stop"].status == "fail" and "PWM or all-on does not run" in res["stop"].summary and ops(link).count(0xFF) == 2 and res["dio-12-out"].status == "not_run" and "Stop or all-off did not do what it must" in res["dio-12-out"].summary and {k: link.end[k] for k in SAFE} == SAFE,
        f"{summaries(res, ['stop', 'dio-12-out'])} {ops(link).count(0xFF)} {link.end}",
    )

    # a refusal for another reason is not the rule that the check looks for
    def busy_refusal(op: int):
        def fn(reply: bytes) -> bytes:
            text = b"busy"
            return bytes([op, 1]) + text if reply[1] else reply

        return fn

    res, link, ctx = kit_run(["cabling", "dio-34"], raw={0xAA: busy_refusal(0xAA)})
    check(
        "Digital IO 3 and 4: a level refused with an answer that does not name the direction is CHECK, not PASS",
        res["dio-34"].status == "check" and "does not name the direction" in res["dio-34"].summary and {k: link.end[k] for k in SAFE} == SAFE,
        f"{res['dio-34'].summary} {link.end}",
    )
    res, link, ctx = display_run(["mode-locks"], raw={0x1D: busy_refusal(0x1D)})
    check(
        "mode rules: a refusal that does not name the display is CHECK, not PASS, and Standard is selected at the end",
        res["mode-locks"].status == "check" and "does not name the display" in res["mode-locks"].summary and link.end["standard"] and not link.end["running"],
        f"{res['mode-locks'].summary} {link.end}",
    )

    # ── the kit through the command line ──
    tmp = Path(tempfile.mkdtemp(prefix="bringup-kit-"))
    try:
        rc, out, run_dir = run_bringup(["--sim", "--display", "--kit", "plain", "--by", "tester", "--sim-options", '{"uniform": true}'], tmp / "a")
        st = statuses(run_dir) if run_dir else {}
        want = {k: "pass" for k in KIT_IDS + ["stop", "range-refused", "mode-standard", "mode-locks", "health", "sd-card", "sd-readback", "dio-roles-end"]}
        check("a simulated run with --display and --kit plain exits 0, and every check of the kit passes", rc == 0 and {k: st.get(k) for k in want} == want, f"{rc} {({k: v for k, v in st.items() if want.get(k, v) != v})} {out[-300:]}")
        check("the run says at its start what the kit checks do", "You allowed the checks of the test kit" in out and "makes the ports inputs and Analog Out 0 V after each check" in out and "At the end it gives Digital IO 1 and 2 the roles it found" in out, out[:600])
        html_text = (run_dir / "report.html").read_text(encoding="utf-8") if run_dir else ""
        data = json.loads((run_dir / "bringup.json").read_text(encoding="utf-8")) if run_dir else {"trace": [], "meta": {}}
        check("the report says what the kit checks left, and shows no warning card", "Digital IO 3 and 4 were left as inputs and Analog Out at 0 V. Digital IO 1 and 2 have the roles of the start of the run again" in html_text and "NOT PUT BACK" not in html_text and "An output may still be driven" not in html_text and data["meta"].get("kit") == "plain")
        end = {"d34": None, "r1": None, "r2": None, "ao": None}
        for t in data["trace"]:
            b = [int(x, 16) for x in t["tx"].split()[:3]]
            if b[0] == 0xAE:
                end["d34"] = b[1]
            elif b[0] == 0xAC:
                end[f"r{b[1]}"] = b[2]
            elif b[0] == 0xA0:
                end["ao"] = b[1] | b[2] << 8
        check(
            "the whole run ends with Digital IO 1 and 2 in the roles of the start (as after a start: an output and an input), Digital IO 3 and 4 inputs and Analog Out at 0 V",
            end == {"d34": 0, "r1": 2, "r2": 1, "ao": 0},
            str(end),
        )
        last_out = max(i for i, t in enumerate(data["trace"]) if t["tx"].split()[0] in ("a0", "aa", "ac", "ae", "92"))
        check("the health check is the last one that talks to the controller", data["trace"][-1]["tx"] in ("ca", "cc") and last_out < len(data["trace"]) - 1, data["trace"][-1]["tx"])
        rc, out, run_dir = run_bringup(["--sim", "--kit", "plain", "--by", "tester", "--sim-options", '{"uniform": true, "kit": "plain", "swap": true}'], tmp / "b")
        st = statuses(run_dir) if run_dir else {}
        check("swapped cables through the command line: the cabling check fails and the run exits 1", rc == 1 and st.get("cabling") == "fail" and st.get("dio-12-out") == "not_run", f"{rc} {st.get('cabling')}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    def kit_asked(reply):
        return typed({"arena idle": "y", "drive Analog Out": reply}, lambda: bringup.gather_answers(namespace()))["kit"]

    check("Enter alone at the kit question means no", kit_asked("") is None and kit_asked(EOFError()) is None)
    check("a typed y allows the kit checks, and --kit plain is not asked again", kit_asked("y") == "plain" and typed({"arena idle": "y"}, lambda: bringup.gather_answers(namespace(kit="plain")))["kit"] == "plain")


@section(70)
def ports_as_found() -> None:
    # ── the roles of Digital IO 1 and 2 at the end of a run (2027-01-01: a bench run left Digital IO 1 an input) ──
    print("== the roles of Digital IO 1 and 2, put back at the end of the run (dio-roles-end)")
    ENDS = ["cabling", "dio-12-in", "dio-roles-end"]

    def role_sets(link_) -> list:
        return [(f[1], f[2]) for f in link_.sent if f[0] == 0xAC]

    def put_back(ctx_) -> list:
        return [t["tx"] for t in ctx_.trace if "as at the start of the run" in t["what"]]

    END_READS = [0xCA, 0xAD, 0xAF, 0xA1]  # the last check: the up-time, then the roles, Digital IO 3 and 4, Analog Out

    def at_the_end(link_, n: int) -> bool:
        """The reply being patched is read n of the last check (1: the roles, 2: Digital IO 3 and 4, 3: Analog Out), after a kit check changed the ports."""
        return [f[0] for f in link_.sent[-(n + 1) :]] == END_READS[: n + 1] and any(f[0] == 0xAE for f in link_.sent)

    def after_put_back(link_, n: int) -> bool:
        """The reply being patched is read n after the put-back (1: the roles, 2: Digital IO 3 and 4, 3: Analog Out)."""
        ops_ = [f[0] for f in link_.sent]  # ... the reads of the last check, one role command (Digital IO 1 in these tests), the reads again
        return ops_[-n - 5 :] == END_READS + [0xAC] + END_READS[1 : n + 1] and link_.sent[-n - 1][2] != 1

    res, link, ctx = kit_run(ENDS)
    r = res["dio-roles-end"]
    check(
        "a controller as after a start (Digital IO 1 a programmable output): the kit checks make it an input, and the last check makes it an output again and reads that back",
        r.status == "pass"
        and res["cabling"].status == "pass"
        and res["dio-12-in"].status == "pass"
        and link.end["r1"] == 2
        and link.end["r2"] == 1
        and link.end["d34"] == 0
        and link.end["ao"] == 0
        and (1, 1) in role_sets(link)
        and role_sets(link)[-1] == (1, 2)
        and put_back(ctx) == ["ac 01 02"]
        and "gave Digital IO 1 the role of the start of the run again" in r.summary
        and "out_programmable (low)" in dict(r.details)["At the start of the run"]
        and "Digital IO 1 in_trigger" in dict(r.details)["At the end of the run, before anything was put back"]
        and "Digital IO 1 out_programmable (low)" in dict(r.details)["After the roles were put back"]
        and "Analog Out 0 mV" in dict(r.details)["After the roles were put back"]
        and ctx.state["kit_status"] == {"cabling": "pass", "dio-12-in": "pass"}
        and ctx.state.get("ports_back") is True
        and not ctx.state.get("own_outputs")
        and not ctx.state.get("outputs_left_on")
        and not both_ends(link),
        f"{r.status}: {r.summary} {link.end} {role_sets(link)[-3:]}",
    )
    check(
        "the report says that Digital IO 1 and 2 have the roles of the start again",
        "have the roles of the start of the run again" in report._kit_said({"kit": "plain"}, ctx.state) and "NOT PUT BACK" not in report._kit_said({"kit": "plain"}, ctx.state),
        report._kit_said({"kit": "plain"}, ctx.state),
    )
    res, link, ctx = kit_run(ENDS[:2])
    check(
        "the kit checks alone leave every port an input: the role is put back by the last check only, when no check drives a port any more",
        link.end["r1"] == 1 and link.end["r2"] == 1 and put_back(ctx) == [] and ctx.state["ports_found"]["roles"][0]["role_code"] == 2,
        f"{link.end} {put_back(ctx)}",
    )
    check(
        "... and a report of such a run says in capitals that the roles were not put back",
        "NOT PUT BACK" in report._kit_said({"kit": "plain"}, ctx.state),
        report._kit_said({"kit": "plain"}, ctx.state),
    )

    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [1, 1]})
    r = res["dio-roles-end"]
    check(
        "both ports were inputs at the start: nothing is put back, and the check passes",
        r.status == "pass" and "Nothing had to be put back" in r.summary and put_back(ctx) == [] and link.end["r1"] == 1 and link.end["r2"] == 1 and ctx.state.get("ports_back") is True,
        f"{r.status}: {r.summary} {link.end}",
    )
    check(
        "... and the report does not shout: the ports are as at the start",
        "NOT PUT BACK" not in report._kit_said({"kit": "plain"}, {**ctx.state, "ports_back": False}),
        report._kit_said({"kit": "plain"}, {**ctx.state, "ports_back": False}),
    )
    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [2, 2]})
    r = res["dio-roles-end"]
    check(
        "both ports were programmable outputs at the start: both are outputs again, and Digital IO 3 and 4 are inputs",
        r.status == "pass" and sorted(put_back(ctx)) == ["ac 01 02", "ac 02 02"] and "Digital IO 1 and Digital IO 2" in r.summary and link.end["r1"] == 2 and link.end["r2"] == 2 and link.end["d34"] == 0 and not both_ends(link),
        f"{r.status}: {r.summary} {link.end} {summaries(res, ENDS)}",
    )
    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [3, 0]})
    r = res["dio-roles-end"]
    check(
        "the frame-scan role and the off role at the start are put back as they were",
        r.status == "pass" and sorted(put_back(ctx)) == ["ac 01 03", "ac 02 00"] and link.end["r1"] == 3 and link.end["r2"] == 0,
        f"{r.status}: {r.summary} {link.end} {summaries(res, ENDS)}",
    )

    def high_at_first(p: bytearray, link_) -> None:
        if sum(1 for f in link_.sent if f[0] == 0xAD) == 1:
            p[1] = 1  # Digital IO 1 is a high output when the script first reads it

    res, link, ctx = kit_run(ENDS, patches={0xAD: high_at_first})
    r = res["dio-roles-end"]
    check(
        "an output that was high at the start is an output again, and low: to check, because the script sets no level",
        r.status == "check" and "Digital IO 1 was high at the start of the run and is low now" in r.summary and link.end["r1"] == 2 and 0xAA not in [f[0] for f in link.sent[-6:]],
        f"{r.status}: {r.summary} {link.end}",
    )

    def edges_at_first(p: bytearray, link_) -> None:
        if sum(1 for f in link_.sent if f[0] == 0xAF) == 1:
            p[2] = 0x05  # Digital IO 3 and 4 record edges when the script first reads them

    res, link, ctx = kit_run(ENDS, patches={0xAF: edges_at_first})
    r = res["dio-roles-end"]
    check(
        "Digital IO 3 and 4 that recorded edges at the start are plain inputs at the end: to check, and the check says that it does not put that back",
        r.status == "check" and ctx.state["ports_found"]["pair"]["edges"] == 5 and "with edges recorded" in r.summary and "does not put that back" in r.summary and link.end["r1"] == 2 and link.end["d34"] == 0,
        f"{r.status}: {r.summary} {link.end}",
    )

    res, link, ctx = display_run(["dio-roles-end"])
    r = res["dio-roles-end"]
    check(
        "a run without the kit changes no port: the check is not run, sends nothing, and Digital IO 1 stays the output it was",
        r.status == "not_run" and "changed no Digital IO port" in r.summary and "--kit plain" in r.summary and not {0xAC, 0xAE, 0xAD} & set(ops(link)) and link.end["r1"] == 2,
        f"{r.status}: {r.summary} {link.end}",
    )

    # the put-back goes wrong: the ports end as inputs, and the check says so
    seen: list = []

    def note(p: bytearray, link_) -> None:
        seen.append([f[0] for f in link_.sent[-4:-1]] == END_READS[1:])

    res, link, ctx = kit_run(ENDS, patches={0xAC: note}, raw={0xAC: lambda reply: refuse("not now (test)")(reply) if seen[-1] else reply})
    r = res["dio-roles-end"]
    check(
        "the controller refuses the put-back: FAIL, and both ports are made inputs again and read back",
        r.status == "fail"
        and "refused" in r.summary
        and "makes all four Digital IO ports inputs again" in r.summary
        and "Digital IO 1 was out_programmable at the start of the run" in r.summary
        and role_sets(link)[-2:] == [(1, 1), (2, 1)]
        and link.end["r1"] == 1
        and not ctx.state.get("ports_back")
        and not ctx.state.get("own_outputs")
        and not ctx.state.get("outputs_left_on"),
        f"{r.status}: {r.summary} {link.end} {role_sets(link)[-3:]}",
    )

    def still_input(p: bytearray, link_) -> None:
        if after_put_back(link_, 1):
            p[0] = 1  # the read-back after the put-back: Digital IO 1 is still an input

    res, link, ctx = kit_run(ENDS, patches={0xAD: still_input})
    r = res["dio-roles-end"]
    check(
        "the read-back after the put-back says input: FAIL, the role is not taken as put back, and the ports are made inputs again",
        r.status == "fail"
        and "Digital IO 1 in_trigger after the script gave" in r.summary
        and "inputs again" in r.summary
        and role_sets(link)[-2:] == [(1, 1), (2, 1)]
        and link.end["r1"] == 1
        and not ctx.state.get("ports_back")
        and not ctx.state.get("own_outputs"),
        f"{r.status}: {r.summary} {link.end} {role_sets(link)[-3:]}",
    )
    class AtPutBack:
        """The role command that follows the reads of the last check (`nth`: the first or the second such command)."""

        def __init__(self, nth: int = 1) -> None:
            self.ops: list = []
            self.before = END_READS + ([0xAC] + END_READS[1:]) * (nth - 1)  # each port is read back before the next role command

        def __contains__(self, op: int) -> bool:
            hit = op == 0xAC and self.ops[-len(self.before) :] == self.before and 0xAE in self.ops
            self.ops.append(op)
            return hit

    res, link, ctx = kit_run(ENDS, dead=AtPutBack())
    r = res["dio-roles-end"]
    check(
        "no answer to the put-back: FAIL, a fault of the run, and the last resort makes the ports inputs",
        r.status == "fail" and "did not answer as expected while the roles were put back" in r.summary and bool(ctx.state.get("link_failed")) and link.end["r1"] == 1 and not ctx.state.get("ports_back") and not ctx.state.get("outputs_left_on"),
        f"{r.status}: {r.summary} {link.end} {ctx.state.get('link_failed')}",
    )

    res, link, ctx = kit_run(ENDS, late=AtPutBack())
    r = res["dio-roles-end"]
    check(
        "the controller makes the port an output and its answer is lost: FAIL, a fault of the run, and the last resort makes the port an input again",
        r.status == "fail"
        and "did not answer as expected while the roles were put back" in r.summary
        and bool(ctx.state.get("link_failed"))
        and role_sets(link)[-3:] == [(1, 2), (1, 1), (2, 1)]
        and link.end["r1"] == 1
        and not ctx.state.get("ports_back")
        and not ctx.state.get("outputs_left_on")
        and "LAST CHECK OF THE PORTS FAILED" in report._kit_said({"kit": "plain"}, ctx.state),
        f"{r.status}: {r.summary} {link.end} {role_sets(link)[-4:]}",
    )
    second: list = []

    def note_second(p: bytearray, link_) -> None:
        second.append([f[0] for f in link_.sent[-9:-1]] == END_READS + [0xAC] + END_READS[1:])  # the first port was read back before this one

    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [2, 2]}, patches={0xAC: note_second}, raw={0xAC: lambda reply: refuse("not now (test)")(reply) if second[-1] else reply})
    r = res["dio-roles-end"]
    check(
        "both ports were outputs at the start, and the controller refuses the second put-back: FAIL, and the first port is made an input again too",
        r.status == "fail" and "refused" in r.summary and "Digital IO 2" in r.summary and role_sets(link)[-4:] == [(1, 2), (2, 2), (1, 1), (2, 1)] and link.end["r1"] == 1 and link.end["r2"] == 1 and not ctx.state.get("ports_back"),
        f"{r.status}: {r.summary} {link.end} {role_sets(link)[-4:]}",
    )

    # somebody else changed a port: nothing is put back
    def pair_out_at_end(p: bytearray, link_) -> None:
        if at_the_end(link_, 2):
            p[1] = 1

    res, link, ctx = kit_run(ENDS, patches={0xAF: pair_out_at_end})
    r = res["dio-roles-end"]
    check(
        "Digital IO 3 and 4 read as outputs at the end, and the script left them as inputs: FAIL, a fault of the run, and Digital IO 1 is not made an output against them",
        r.status == "fail"
        and "another program is using the controller" in r.summary
        and "No role was put back" in r.summary
        and put_back(ctx) == []
        and bool(ctx.state.get("link_failed"))
        and link.end["r1"] == 1
        and ops(link)[-1] == 0xAF  # judged at once: Analog Out is not read after that, and no later read can hide it
        and "LAST CHECK OF THE PORTS FAILED" in report._kit_said({"kit": "plain"}, ctx.state)
        and "left as inputs" not in report._kit_said({"kit": "plain"}, ctx.state),
        f"{r.status}: {r.summary} {link.end}",
    )

    def framescan_at_end(p: bytearray, link_) -> None:
        if at_the_end(link_, 1):
            p[0] = 3

    res, link, ctx = kit_run(ENDS, patches={0xAD: framescan_at_end})
    r = res["dio-roles-end"]
    check(
        "a port has a role at the end that the script did not set: FAIL, a fault of the run, nothing is put back",
        r.status == "fail" and "Digital IO 1 out_debug_framescan at the end of the run. The script left every Digital IO port an input" in r.summary and "No role was put back" in r.summary and put_back(ctx) == [] and bool(ctx.state.get("link_failed")),
        f"{r.status}: {r.summary} {link.end}",
    )

    # the gates: after a restart, a fault or outputs that are not confirmed off, nothing is sent
    WHOLE_KIT = {"ao_ai1": True, "ao_ai2": True, "d1_d3": True, "d2_d4": True}

    def gate(found=True, changed=True, **state):
        sent: list = []

        def answer(frame: bytes) -> bytes:
            sent.append(bytes(frame))
            return b""

        ctx_ = known(checks.Context(ScriptLink(answer), dict(KIT_ANSWERS)), capability=0x63)  # no health record: the gates read nothing
        ctx_.state.update(board_verified=True, kit=dict(WHOLE_KIT), kit_status={"cabling": "pass", "dio-12-out": "pass"}, catalog=cat)
        ctx_.state["fw"]["dio34"] = True  # the firmware lists Digital IO 3 and 4, as every kit check needs
        if changed:
            ctx_.state["ports_changed"] = True  # a kit check before this one wrote a role or a direction
        if found:
            ctx_.state["ports_found"] = {
                "roles": [{"port": 1, "role": "out_programmable", "role_code": 2, "level": 0}, {"port": 2, "role": "in_trigger", "role_code": 1, "level": 0}],
                "pair": {"present": True, "mode": "inputs", "mode_code": 0, "edges": 0},
                "ao_mv": 0,
            }
        ctx_.state.update(state)
        return checks.check_dio_roles_end(ctx_), sent

    was_out = "Digital IO 1 was out_programmable at the start of the run and may be an input now"
    gates = {
        "the controller restarted": (dict(restarted=True), "what they are now was not read. Nothing was put back."),
        "the outputs are not confirmed off": (dict(outputs_left_on=True), f"No role was put back. {was_out}"),
        "an output of the script is still its own": (dict(own_outputs=True), f"No role was put back. {was_out}"),
        "the run was stopped earlier": (dict(link_failed="the arena is in use (test)"), f"was stopped earlier (the arena is in use (test)). Nothing more is driven. No role was put back. {was_out}"),
        "nothing more is driven": (dict(no_more_display="The Stop check failed (see Stop)."), f"Nothing more is driven either. No role was put back. {was_out}"),
        "the cabling check did not finish": (dict(kit=None), f"The cabling check did not finish (see Cabling of the test kit), so the script does not know what is connected. Nothing is driven. No role was put back. {was_out}"),
        "the cable of Digital IO 1 was not found": (dict(kit={**WHOLE_KIT, "d1_d3": False}), f"did not find the cable from Digital IO 1 to Digital IO 3. This check needs it. No role was put back. {was_out}"),
        "the cable of Digital IO 2 was not found": (dict(kit={**WHOLE_KIT, "d2_d4": False}), f"did not find the cable from Digital IO 2 to Digital IO 4. This check needs it. No role was put back. {was_out}"),
        "the cable of Analog Out was not found": (dict(kit={**WHOLE_KIT, "ao_ai1": False}), f"did not find the cable from Analog Out to Analog In 1. This check needs it. No role was put back. {was_out}"),
        "the board is not verified": (dict(board_verified=False), f"Nothing is driven until the firmware is known to be the build for the board you named. No role was put back. {was_out}"),
        "a kit check failed after a cabling check that passed": (dict(kit_status={"cabling": "pass", "dio-12-out": "fail"}), f"A check of the test kit did not go well (Digital IO 1 and 2 as outputs). The script makes no port an output at the end of such a run. No role was put back. {was_out}"),
        "the cabling check failed and every cable was found": (dict(kit_status={"cabling": "fail"}), f"A check of the test kit did not go well (Cabling of the test kit). The script makes no port an output at the end of such a run. No role was put back. {was_out}"),
        "the cabling check has no result": (dict(kit_status={}), f"(Cabling of the test kit did not pass). The script makes no port an output at the end of such a run. No role was put back. {was_out}"),
    }
    got = {name: gate(**state) for name, (state, _text) in gates.items()}
    check(
        "after a restart, unconfirmed outputs, a stopped run, a failed Stop, a kit check that failed, or a cabling check that did not find every cable, the check sends nothing, is not run, and says what the port was",
        all(got[name][0].status == "not_run" and text in got[name][0].summary and got[name][1] == [] for name, (_state, text) in gates.items()),
        str({name: (r_.status, r_.summary[:230], len(sent_)) for name, (r_, sent_) in got.items() if not (r_.status == "not_run" and gates[name][1] in r_.summary and sent_ == [])}),
    )
    r, sent = gate(found=False)
    check(
        "with the kit allowed and no port read (no kit check got that far) the check is not run and sends nothing",
        r.status == "not_run" and "No check of the test kit got as far as a port" in r.summary and sent == [],
        f"{r.status}: {r.summary}",
    )

    # the cabling check did not pass: the kit checks made the ports inputs, and no role is put back onto a line that is not known
    asked: list = []

    def says_no(question: str) -> bool:
        asked.append(question)
        return False

    adverse = {
        "a person who does not confirm the kit": (dict(person=says_no), "not_run", "did not finish"),
        "Analog Out is on Digital IO 1 by mistake": (dict(sim={"aoOn": 1, "noCable": "ao"}), "fail", ""),
        "the two Digital IO lines are joined, and the ports were an output and a frame-scan output at the start": (dict(sim={"join": True, "dioRoles": [2, 3]}), "fail", ""),
        "the cable of Digital IO 1 is missing": (dict(sim={"noCable": "d1"}), "", "did not find the cable from Digital IO 1 to Digital IO 3"),
        "the two Digital IO cables are swapped": (dict(sim={"swap": True}), "fail", ""),
    }
    for name, (how, cabling, text) in adverse.items():
        res, link, ctx = kit_run(["cabling", "dio-roles-end"], **how)
        r = res["dio-roles-end"]
        check(
            f"{name}: the ports were made inputs, and the last check makes no port an output again",
            r.status == "not_run"
            and (not cabling or res["cabling"].status == cabling)
            and text in r.summary
            and "No role was put back" in r.summary
            and put_back(ctx) == []
            and link.end["r1"] == 1
            and link.end["r2"] == 1
            and link.end["d34"] == 0
            and link.end["ao"] == 0
            and not ctx.state.get("ports_back")
            and "NOT PUT BACK" in report._kit_said({"kit": "plain"}, ctx.state),
            f"cabling {res['cabling'].status}: {res['cabling'].summary[:120]} | {r.status}: {r.summary[:260]} {link.end}",
        )
    # ... and in a whole run on a real port, with every check of the catalog
    res, link, ctx = display_run([c["id"] for c in cat["checks"]], sim_options={"uniform": True, "kit": "plain", "tee": True, "aoOn": 1, "noCable": "ao"}, answers=dict(KIT_ANSWERS), simulated=False)
    check(
        "a whole run on a real port with Analog Out on Digital IO 1: cabling fails, and no later check makes Digital IO 1 an output",
        res["cabling"].status == "fail" and res["dio-roles-end"].status == "not_run" and put_back(ctx) == [] and link.end["r1"] == 1 and link.end["ao"] == 0,
        f"{summaries(res, ['cabling', 'dio-roles-end'])} {link.end}",
    )

    # what the read-backs must say before the role may stay
    def high_after(p: bytearray, link_) -> None:
        if after_put_back(link_, 1):
            p[1] = 1  # Digital IO 1 reads high after it was made a programmable output again

    res, link, ctx = kit_run(ENDS, patches={0xAD: high_after})
    r = res["dio-roles-end"]
    check(
        "the port reads high after the put-back, and the script set no level: FAIL, and the ports are made inputs again",
        r.status == "fail" and "Digital IO 1 (out_programmable) reads high after the script gave" in r.summary and "inputs again" in r.summary and role_sets(link)[-2:] == [(1, 1), (2, 1)] and link.end["r1"] == 1 and not ctx.state.get("ports_back") and not ctx.state.get("own_outputs"),
        f"{r.status}: {r.summary} {link.end} {role_sets(link)[-3:]}",
    )

    def ao_up_after(p: bytearray, link_) -> None:
        if after_put_back(link_, 3):
            p[0:2] = (2500).to_bytes(2, "little")

    res, link, ctx = kit_run(ENDS, patches={0xA1: ao_up_after})
    r = res["dio-roles-end"]
    check(
        "Analog Out reads 2.5 V after the put-back: FAIL, not a pass with a report that says 0 V, and the ports are made inputs again",
        r.status == "fail" and "Analog Out 2500 mV after the script gave" in r.summary and role_sets(link)[-2:] == [(1, 1), (2, 1)] and link.end["r1"] == 1 and not ctx.state.get("ports_back"),
        f"{r.status}: {r.summary} {link.end}",
    )

    def pair_out_after(p: bytearray, link_) -> None:
        if after_put_back(link_, 2):
            p[1] = 1

    res, link, ctx = kit_run(ENDS, patches={0xAF: pair_out_after})
    r = res["dio-roles-end"]
    check(
        "Digital IO 3 and 4 read as outputs after the put-back: FAIL, and the ports are made inputs again",
        r.status == "fail" and "Digital IO 3 and 4 outputs after the script gave" in r.summary and role_sets(link)[-2:] == [(1, 1), (2, 1)] and link.end["r1"] == 1 and not ctx.state.get("ports_back"),
        f"{r.status}: {r.summary} {link.end}",
    )

    def port_2_already_back(p: bytearray, link_) -> None:
        if at_the_end(link_, 1):
            p[2] = 2  # somebody else made Digital IO 2 an output again before the script did

    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [2, 2]}, patches={0xAD: port_2_already_back})
    r = res["dio-roles-end"]
    check(
        "a port that has the role of the start again before the script put it back was set by somebody else: FAIL, a fault of the run, and the other port is not made an output",
        r.status == "fail" and "Digital IO 2 out_programmable (low) at the end of the run" in r.summary and "another program" in r.summary and put_back(ctx) == [] and bool(ctx.state.get("link_failed")) and ctx.state.get("ports_end_failed") is True,
        f"{r.status}: {r.summary} {link.end}",
    )
    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [1, 1]}, patches={0xAF: pair_out_at_end})
    r = res["dio-roles-end"]
    check(
        "both ports were inputs at the start, and Digital IO 3 and 4 read as outputs at the end: FAIL, not 'nothing had to be put back', and the report does not say that they were left as inputs",
        r.status == "fail" and "Digital IO 3 and 4 outputs at the end of the run" in r.summary and not ctx.state.get("ports_back") and "left as inputs" not in report._kit_said({"kit": "plain"}, ctx.state),
        f"{r.status}: {r.summary} {report._kit_said({'kit': 'plain'}, ctx.state)}",
    )

    def ao_up_at_end(p: bytearray, link_) -> None:
        if at_the_end(link_, 3):
            p[0:2] = (2500).to_bytes(2, "little")

    res, link, ctx = kit_run(ENDS, patches={0xA1: ao_up_at_end})
    r = res["dio-roles-end"]
    check(
        "Analog Out reads 2.5 V at the end, and the script left it at 0 V: FAIL, a fault of the run, nothing is put back",
        r.status == "fail" and "Analog Out 2500 mV at the end of the run" in r.summary and put_back(ctx) == [] and bool(ctx.state.get("link_failed")),
        f"{r.status}: {r.summary} {link.end}",
    )
    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [3, 1]}, patches={0xAD: high_after})
    r = res["dio-roles-end"]
    check(
        "a frame-scan output that reads high after the put-back, with no display running: FAIL, and the ports are made inputs again",
        r.status == "fail" and "Digital IO 1 (out_debug_framescan) reads high after the script gave" in r.summary and role_sets(link)[-3:] == [(1, 3), (1, 1), (2, 1)] and link.end["r1"] == 1 and not ctx.state.get("ports_back"),
        f"{r.status}: {r.summary} {link.end} {role_sets(link)[-3:]}",
    )

    def far_end_high_after(p: bytearray, link_) -> None:
        if after_put_back(link_, 2):
            p[3] = 1  # Digital IO 3 reads high while Digital IO 1, at the other end of its cable, drives low

    res, link, ctx = kit_run(ENDS, patches={0xAF: far_end_high_after})
    r = res["dio-roles-end"]
    check(
        "the other end of the cable reads high after the port was made a low output: something else drives the line, FAIL, and the ports are made inputs again",
        r.status == "fail" and "Digital IO 3 reads high" in r.summary and role_sets(link)[-2:] == [(1, 1), (2, 1)] and link.end["r1"] == 1 and not ctx.state.get("ports_back"),
        f"{r.status}: {r.summary} {link.end}",
    )

    def edges_at_end(p: bytearray, link_) -> None:
        if at_the_end(link_, 2):
            p[2] = 0x05  # another program switched edge recording on after the script's last safe state

    res, link, ctx = kit_run(ENDS, patches={0xAF: edges_at_end})
    r = res["dio-roles-end"]
    check(
        "Digital IO 3 and 4 record edges at the end, and the script left them as plain inputs: FAIL, a fault of the run, nothing is put back",
        r.status == "fail" and "with edges recorded at the end of the run" in r.summary and put_back(ctx) == [] and bool(ctx.state.get("link_failed")),
        f"{r.status}: {r.summary} {link.end}",
    )

    def ao_reads_high(p: bytearray, link_) -> None:
        if last_ao(link_) == 4000:
            p[0:2] = (4050).to_bytes(2, "little")

    res, link, ctx = kit_run(["cabling", "analog-out", "dio-roles-end"], patches={0xA1: ao_reads_high})
    r = res["dio-roles-end"]
    check(
        "a kit check that fails after a cabling check that passed: the last check makes no port an output again",
        res["cabling"].status == "pass" and res["analog-out"].status == "fail" and r.status == "not_run" and "did not go well (Analog Out)" in r.summary and put_back(ctx) == [] and link.end["r1"] == 1 and "NOT PUT BACK" in report._kit_said({"kit": "plain"}, ctx.state),
        f"{summaries(res, ['cabling', 'analog-out'])} | {r.status}: {r.summary[:200]} {link.end}",
    )
    said = report._kit_said({"kit": "plain"}, {"kit": dict(WHOLE_KIT), "ports_back": True, "ports_found": {"roles": []}, "link_failed": "health: no answer (test)"})
    check(
        "a run with a fault after the roles were put back: the report says what was last read, for all four ports and Analog Out, not that they are so at the end",
        "Digital IO 3 and 4 were inputs, Analog Out was at 0 V, and Digital IO 1 and 2 had the roles of the start of the run again, when the script last read them" in said
        and "not confirmed for the end of the run" in said
        and "health: no answer (test)" in said
        and "were left" not in said,
        said,
    )
    out_was = {"roles": [{"port": 1, "role": "out_programmable", "role_code": 2, "level": 0}, {"port": 2, "role": "in_trigger", "role_code": 1, "level": 0}]}
    said = report._kit_said({"kit": "plain"}, {"kit": dict(WHOLE_KIT), "ports_found": out_was, "ports_changed": True, "link_failed": "stop: no answer (test)"})
    check(
        "a run with a fault before the roles were put back: the report says what was last read, that it is not confirmed, and in capitals that the roles were not put back",
        "all four Digital IO ports were inputs and Analog Out was at 0 V, when the script last read them" in said and "not confirmed for the end of the run" in said and "NOT PUT BACK" in said and "were left" not in said,
        said,
    )

    # two roles to put back, and the reading after the second gets no answer: the record keeps the reading after the first, not an older one
    class AfterSecond:
        def __init__(self) -> None:
            self.ops: list = []

        def __contains__(self, op: int) -> bool:
            hit = op == 0xAD and self.ops[-5:] == [0xAC, 0xAD, 0xAF, 0xA1, 0xAC]
            self.ops.append(op)
            return hit

    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [2, 2]}, dead=AfterSecond())
    r = res["dio-roles-end"]
    record = checks.ports_record(ctx.state)
    check(
        "no answer to the reading after the second role: FAIL, both ports are made inputs, and the record keeps the reading after the first role and the reading after the last resort",
        r.status == "fail"
        and role_sets(link)[-4:] == [(1, 2), (2, 2), (1, 1), (2, 1)]
        and link.end["r1"] == 1
        and link.end["r2"] == 1
        and [x["role"] for x in record["end_read"]["dio_1_2"]] == ["out_programmable", "in_trigger"]
        and [x["role"] for x in record["after_last_resort"]["dio_1_2"]] == ["in_trigger", "in_trigger"]
        and record["roles_put_back"] is False
        and record["end_check_failed"] is True
        and "Digital IO 1 out_programmable (low), Digital IO 2 in_trigger" in dict(r.details)["After the roles were put back"],
        f"{r.status}: {r.summary[:200]} {role_sets(link)[-4:]} {record}",
    )

    # a wrong read-back after the put-back on a real port: the run ends there, and only the last resort is sent after it
    LAST_RESORT = [0xAE, 0xAC, 0xAC, 0xA0, 0xAF, 0xAD, 0xA1]
    for name, patch, reads in (
        ("Digital IO 3 and 4 read as outputs", {0xAF: pair_out_after}, [0xAD, 0xAF]),
        ("Analog Out reads 2.5 V", {0xA1: ao_up_after}, [0xAD, 0xAF, 0xA1]),
        ("the port reads high", {0xAD: high_after}, [0xAD]),
    ):
        res, link, ctx = kit_run(ENDS + ["health"], patches=patch, simulated=False)
        r = res["dio-roles-end"]
        ops_ = ops(link)
        at = max(i for i, f in enumerate(link.sent) if f[0] == 0xAC and f[2] == 2)
        check(
            f"a real port, and {name} after the put-back: a fault of the run, the ports are made inputs by the last resort, and nothing else is sent (no Controller health)",
            r.status == "fail"
            and "another program is using this controller" in ctx.state.get("link_failed", "")
            and ops_[at + 1 :] == reads + LAST_RESORT
            and res["health"].status == "not_run"
            and link.end["r1"] == 1
            and link.end["r2"] == 1
            and link.end["d34"] == 0
            and link.end["ao"] == 0
            and not ctx.state.get("ports_back")
            and not ctx.state.get("own_outputs")
            and not ctx.state.get("outputs_left_on")
            and "LAST CHECK OF THE PORTS FAILED" in report._kit_said({"kit": "plain"}, ctx.state),
            f"{r.status}: {r.summary[:200]} | health {res['health'].status} | {[hex(o) for o in ops_[at + 1 :]]} {link.end} {ctx.state.get('link_failed')}",
        )

    # a reading of the ports at the end that gets no answer: nothing is put back, and the report claims no state
    class AtEndRead:
        """Read `n` of the last check (1: the roles, 2: Digital IO 3 and 4, 3: Analog Out), after a kit check changed the ports."""

        def __init__(self, n: int) -> None:
            self.ops: list = []
            self.n = n

        def __contains__(self, op: int) -> bool:
            self.ops.append(op)
            return self.ops[-(self.n + 1) :] == END_READS[: self.n + 1] and 0xAE in self.ops

    for n, what_read in ((1, "nothing could be read"), (2, "Digital IO 1 in_trigger, Digital IO 2 in_trigger"), (3, "Digital IO 3 and 4 inputs")):
        for real in (False, True):
            res, link, ctx = kit_run(ENDS + ["health"], dead=AtEndRead(n), simulated=not real)
            r = res["dio-roles-end"]
            said = report._kit_said({"kit": "plain"}, ctx.state)
            record = checks.ports_record(ctx.state)
            check(
                f"no answer to read {n} of the ports at the end ({'a real port' if real else 'the simulated controller'}): FAIL, a fault of the run, no role is put back, and the report does not say what the ports are",
                r.status == "fail"
                and "did not answer as expected when the script read the ports at the end of the run" in r.summary
                and "No role was put back" in r.summary
                and "Digital IO 1 was out_programmable at the start of the run" in r.summary
                and dict(r.details)["At the end of the run, before anything was put back"].endswith(what_read)
                and put_back(ctx) == []
                and bool(ctx.state.get("link_failed"))
                and ctx.state.get("ports_end_failed") is True
                and link.end["r1"] == 1
                and "LAST CHECK OF THE PORTS FAILED" in said
                and "inputs" not in said
                and record["end_check_failed"] is True
                and record["roles_put_back"] is False
                and (not real or (res["health"].status == "not_run" and ops(link)[-1] == END_READS[n])),
                f"{r.status}: {r.summary[:240]} | {dict(r.details).get('At the end of the run, before anything was put back')} | {said} | health {res['health'].status} {[hex(o) for o in ops(link)[-4:]]}",
            )

    # the level of an input that nothing drives says nothing (on the bench it reads high about as often as low): it does not hold the put-back
    def inputs_high_at_end(p: bytearray, link_) -> None:
        if at_the_end(link_, 1):
            p[1] = p[3] = 1  # Digital IO 1 and 2 read high as inputs

    def far_inputs_high_at_end(p: bytearray, link_) -> None:
        if at_the_end(link_, 2):
            p[3] = p[4] = 1  # ... and so do Digital IO 3 and 4

    res, link, ctx = kit_run(ENDS, patches={0xAD: inputs_high_at_end, 0xAF: far_inputs_high_at_end})
    r = res["dio-roles-end"]
    check(
        "all four ports read high as inputs before the put-back: that is no fault (a line that nothing drives), the role is put back, and the read-back after it must be low",
        r.status == "pass" and put_back(ctx) == ["ac 01 02"] and link.end["r1"] == 2 and "Digital IO 1 out_programmable (low)" in dict(r.details)["After the roles were put back"],
        f"{r.status}: {r.summary} {link.end}",
    )

    # what a program reads in bringup.json
    res, link, ctx = kit_run(ENDS)
    n_ca = sum(1 for f in link.sent if f[0] == 0xCA)  # the last of them is the up-time reading of the last check
    record = checks.ports_record(ctx.state)
    check(
        "the run's record has the ports at the start and at the end as names and numbers",
        record
        == {
            "port_commands_written": True,
            "at_start": {
                "dio_1_2": [{"port": 1, "role": "out_programmable", "level": 0}, {"port": 2, "role": "in_trigger", "level": record["at_start"]["dio_1_2"][1]["level"]}],
                "dio_3_4": {"present": True, "mode": "inputs", "edges_recorded": False, "levels": record["at_start"]["dio_3_4"]["levels"]},
                "analog_out_mv": 0,
            },
            "end_read": {
                "dio_1_2": [{"port": 1, "role": "out_programmable", "level": 0}, {"port": 2, "role": "in_trigger", "level": record["end_read"]["dio_1_2"][1]["level"]}],
                "dio_3_4": {"present": True, "mode": "inputs", "edges_recorded": False, "levels": [0, record["end_read"]["dio_3_4"]["levels"][1]]},
                "analog_out_mv": 0,
            },
            "after_last_resort": None,
            "roles_put_back": True,
            "end_check_failed": False,
            "outputs_not_confirmed_off": False,
            "controller_restarted": False,
            "run_fault": "",
        }
        and json.loads(json.dumps(record)) == record,
        str(record),
    )
    res, link, ctx = kit_run(ENDS[:2])
    record = checks.ports_record(ctx.state)
    check(
        "... and after a run without the last check: the start, no end reading, and roles that were not put back",
        record["port_commands_written"] is True and record["at_start"]["dio_1_2"][0]["role"] == "out_programmable" and record["end_read"] is None and record["roles_put_back"] is False,
        str(record),
    )
    check("... and a run that read no port says only that", checks.ports_record({}) == {"port_commands_written": False, "at_start": None}, str(checks.ports_record({})))

    # a reading alone is not a change: a run that read the ports and wrote no port command left them as they were
    read_only = {"kit": None, "ports_found": {**out_was, "pair": {"present": True, "mode": "inputs", "mode_code": 0, "edges": 0, "level3": 0, "level4": 1}, "ao_mv": 0}}
    record = checks.ports_record(read_only)
    r, sent = gate(changed=False)
    check(
        "the ports were read and no port command was written: the record says not changed, the report does not say NOT PUT BACK, and the last check is not run and sends nothing",
        record
        == {
            "port_commands_written": False,
            "at_start": {"dio_1_2": [{"port": 1, "role": "out_programmable", "level": 0}, {"port": 2, "role": "in_trigger", "level": 0}], "dio_3_4": {"present": True, "mode": "inputs", "edges_recorded": False, "levels": [0, 1]}, "analog_out_mv": 0},
        }
        and "NOT PUT BACK" not in report._kit_said({"kit": "plain"}, read_only)
        and r.status == "not_run"
        and "changed no Digital IO port" in r.summary
        and sent == [],
        f"{record} | {report._kit_said({'kit': 'plain'}, read_only)} | {r.status}: {r.summary}",
    )
    res, link, ctx = kit_run(ENDS)
    res2, link2, ctx2 = display_run(["dio-roles-end"])
    check("a run with the kit checks says that it wrote a port command, and a run without them does not", ctx.state.get("ports_changed") is True and not ctx2.state.get("ports_changed"), f"{ctx.state.get('ports_changed')} {ctx2.state.get('ports_changed')}")
    res, link, ctx = kit_run(ENDS, raw={0xAD: refuse("not now (test)")})
    r = res["dio-roles-end"]
    check(
        "the controller refuses the first reading of the roles: the script writes no port command, Digital IO 1 stays the output it was, and nothing says that a role was not put back",
        res["cabling"].status != "pass" and not ctx.state.get("ports_changed") and not {0xAC, 0xAE} & set(ops(link)) and link.end["r1"] == 2 and r.status == "not_run" and "changed no Digital IO port" in r.summary and "NOT PUT BACK" not in report._kit_said({"kit": "plain"}, ctx.state),
        f"cabling {res['cabling'].status}: {res['cabling'].summary[:160]} | {r.status}: {r.summary[:160]} {link.end}",
    )
    res, link, ctx = kit_run(["cabling"], dead={0xAE})
    check(
        "a port command that was written and got no answer counts as written: the controller may have done it",
        ctx.state.get("ports_changed") is True and checks.ports_record(ctx.state)["port_commands_written"] is True,
        f"{ctx.state.get('ports_changed')} {res['cabling'].status}: {res['cabling'].summary[:160]}",
    )
    said = report._kit_said({"kit": "plain"}, {"kit": dict(WHOLE_KIT), "restarted": True, "ports_found": out_was, "ports_changed": True})
    check(
        "after a restart the report says that the ports were not read: it does not say that Digital IO 1 is an output (a check may have made it an input after the restart)",
        "RESTARTED" in said and "was not read" in said and "is an output)" not in said and "left as inputs" not in said,
        said,
    )
    check(
        "Digital IO 3 and 4 that the controller does not report are named so, not as inputs",
        "not there" in checks._pair_text({"present": False, "mode": "inputs", "mode_code": 0, "edges": 0}) and checks._pair_text({"present": True, "mode": "inputs", "mode_code": 0, "edges": 0}) == "Digital IO 3 and 4 inputs",
        checks._pair_text({"present": False, "mode": "inputs", "mode_code": 0, "edges": 0}),
    )

    # both ports were inputs at the start, and another program made one an output: the summary claims no inputs
    def port_1_out_at_end(p: bytearray, link_) -> None:
        if at_the_end(link_, 1):
            p[0] = 2

    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [1, 1]}, patches={0xAD: port_1_out_at_end})
    r = res["dio-roles-end"]
    check(
        "both ports were inputs at the start and Digital IO 1 reads as an output at the end: FAIL, and neither the check nor the report says that the ports are inputs now",
        r.status == "fail"
        and "Digital IO 1 out_programmable (low) at the end of the run" in r.summary
        and "had no role to put back" in r.summary
        and "leaves them" not in r.summary
        and "LAST CHECK OF THE PORTS FAILED" in report._kit_said({"kit": "plain"}, ctx.state)
        and checks.ports_record(ctx.state)["end_read"]["dio_1_2"][0]["role"] == "out_programmable"
        and checks.ports_record(ctx.state)["end_check_failed"] is True,
        f"{r.status}: {r.summary}",
    )

    # the up-time reading of the last check gets no answer: the check fails in the runner, and the record and the report still say so
    class LastUptime:
        def __init__(self, nth: int) -> None:
            self.left = nth

        def __contains__(self, op: int) -> bool:
            self.left -= op == 0xCA
            return op == 0xCA and self.left == 0

    res, link, ctx = kit_run(ENDS, dead=LastUptime(n_ca))
    r = res["dio-roles-end"]
    check(
        "no answer to the up-time reading of the last check: FAIL, nothing is put back, and the record and the report say that the last check of the ports failed",
        r.status == "fail" and put_back(ctx) == [] and ctx.state.get("ports_end_failed") is True and checks.ports_record(ctx.state)["end_check_failed"] is True and "LAST CHECK OF THE PORTS FAILED" in report._kit_said({"kit": "plain"}, ctx.state) and link.end["r1"] == 1,
        f"{r.status}: {r.summary} {link.end}",
    )

    # two roles to put back: the first is read back before the second is set, and a wrong first read-back keeps the second port an input
    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [2, 2]})
    tail = ops(link)[-8:]
    check(
        "with two roles to put back each port is read back before the next one is set",
        res["dio-roles-end"].status == "pass" and tail == [0xAC, 0xAD, 0xAF, 0xA1, 0xAC, 0xAD, 0xAF, 0xA1] and role_sets(link)[-2:] == [(1, 2), (2, 2)],
        f"{res['dio-roles-end'].status} {[hex(o) for o in tail]}",
    )
    res, link, ctx = kit_run(ENDS, sim={"dioRoles": [2, 2]}, patches={0xAD: high_after})
    r = res["dio-roles-end"]
    record = checks.ports_record(ctx.state)
    check(
        "... and when the first port reads high after it was set, the second is never made an output, and the record has the reading that failed and the reading after the last resort",
        r.status == "fail"
        and put_back(ctx) == ["ac 01 02"]
        and (2, 2) not in role_sets(link)[-4:]
        and link.end["r1"] == 1
        and link.end["r2"] == 1
        and record["end_read"]["dio_1_2"][0] == {"port": 1, "role": "out_programmable", "level": 1}
        and [x["role"] for x in record["after_last_resort"]["dio_1_2"]] == ["in_trigger", "in_trigger"]
        and record["after_last_resort"]["dio_3_4"]["mode"] == "inputs"
        and record["after_last_resort"]["analog_out_mv"] == 0
        and record["roles_put_back"] is False
        and record["end_check_failed"] is True
        and bool(record["run_fault"]),
        f"{r.status}: {r.summary[:200]} {role_sets(link)[-4:]} {record}",
    )

    # the gates again in a whole run, with the health record read: a restart that the last check itself finds

    def restart_at_last(p: bytearray, link_) -> None:
        if sum(1 for f in link_.sent if f[0] == 0xCA) == n_ca:
            p[2:6] = (300).to_bytes(4, "little")  # the up-time: 0.3 s, so the controller started again

    res, link, ctx = kit_run(ENDS, patches={0xCA: restart_at_last})
    r = res["dio-roles-end"]
    check(
        "the controller restarted before the last check, which reads the up-time itself: not run, and no port is read or set after that reading",
        r.status == "not_run" and "restarted" in r.summary and ops(link)[-1] == 0xCA and put_back(ctx) == [] and "RESTARTED" in report._kit_said({"kit": "plain"}, ctx.state),
        f"{r.status}: {r.summary} {[hex(o) for o in ops(link)[-4:]]}",
    )
    rc_bad = subprocess.run(["node", str(ROOT / "rig" / "bringup" / "sim_server.js"), '{"dioRoles": [2, 7]}'], input=b"", capture_output=True, timeout=30)
    check("the simulated controller refuses start roles that are not roles", rc_bad.returncode == 2 and b"dioRoles" in rc_bad.stderr, f"{rc_bad.returncode} {rc_bad.stderr[-200:]!r}")

    # the safe state keeps what it finds when nothing was kept before it
    inner = SimLink({"upMs": 1000, "uniform": True, "kit": "plain", "tee": True})
    link = PatchLink(inner)
    try:
        ctx = known(checks.Context(link, dict(KIT_ANSWERS)))
        problem = checks._kit_safe(ctx)
        first = [f[0] for f in link.sent[:3]]
    finally:
        link.close()
    check(
        "the safe state reads the roles before its first command when the cabling check kept none",
        problem == "" and first == [0xAD, 0xAF, 0xAE] and [x["role_code"] for x in ctx.state["ports_found"]["roles"]] == [2, 1] and ctx.state["ports_found"]["ao_mv"] is None,
        f"{problem!r} {first} {ctx.state.get('ports_found')}",
    )


@section(9)
def serial_link() -> None:
    # ── 4c. SerialLink against a stand-in for pyserial (no port is opened) ──
    print("== SerialLink (stand-in for pyserial)")
    real_resync = (link_mod.RESYNC_QUIET_S, link_mod.RESYNC_MAX_S)
    link_mod.RESYNC_QUIET_S, link_mod.RESYNC_MAX_S = 0.02, 0.2  # put back at the end of this section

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
    reply = bytes([0xC2, 0, 1, 0x80])  # a reply as the link gives it: the opcode it echoes, status, payload
    info_request = cmd.get_controller_info()
    STRANGER = 77  # the request number of a frame that answers somebody else's request

    def wire(answer: bytes, number: int) -> bytes:
        """A reply as the frame that carries it, with this request number."""
        return lib_frame.encode_frame(number, answer[0], answer[1:])

    def text(line: bytes) -> bytes:
        """An unasked text frame, as a debug build of the firmware prints them."""
        return lib_frame.encode_frame(lib_frame.UNASKED, lib_frame.UNASKED_TEXT, line)

    def written(tx) -> list[tuple[int, bytes]]:
        """The whole frames in what was written to a port: request number and command of each."""
        reader = lib_frame.FrameReader(max_length=lib_frame.MAX_COMMAND_LENGTH)
        reader.feed(bytes(tx))
        out = []
        while (frame := reader.next()) is not None:
            out.append((frame.request, bytes([frame.opcode]) + frame.body))
        return out

    def commands(tx) -> bytes:
        return b"".join(command for _, command in written(tx))

    def opcode_of(data) -> int:
        """The opcode of the frame in one write (-1: no whole frame)."""
        got = written(data)
        return got[-1][1][0] if got else -1

    class Mine:
        """An answer to the request that is being written: it gets that request's number
        (`off`: the number after it instead, so the frame answers another request)."""

        def __init__(self, answer: bytes, off: int = 0) -> None:
            self.answer, self.off = bytes(answer), off

    def on_wire(answer, number: int) -> bytes:
        """What a fake port puts on the line for one request: bytes as they are, Mine with
        the request's number, a function of the number, or a list of those."""
        if isinstance(answer, (bytes, bytearray)):
            return bytes(answer)
        if isinstance(answer, Mine):
            for _ in range(answer.off):
                number = lib_frame.next_request_number(number)
            return wire(answer.answer, number)
        if callable(answer):
            return bytes(answer(number))
        return b"".join(on_wire(part, number) for part in answer)

    stale = wire(bytes([0x1E, 0, 7]), STRANGER)

    class AnswerSerial(FakeSerialModule):
        """Puts the next entry of `answers` on the line when a request is written."""

        def __init__(self, *a, **k) -> None:
            super().__init__(*a, **k)
            self.answers: list[bytes] = []
            self.fail_reads = 0  # this many reads fail, then the port works again
            self.fail_waiting = 0  # this many looks at what is waiting fail
            self.most_read = 0  # the largest read that was asked for
            self.due: list[tuple[float, bytes]] = []  # bytes that come onto the line at a time

        def later(self, delay: float, data: bytes) -> None:
            self.due.append((time.monotonic() + delay, bytes(data)))

        def _arrive(self) -> None:
            now = time.monotonic()
            for item in [d for d in self.due if d[0] <= now]:
                self.due.remove(item)
                self.rx += item[1]

        @property
        def in_waiting(self) -> int:
            if self.fail_waiting:
                self.fail_waiting -= 1
                raise OSError("device not configured (test)")
            self._arrive()
            return len(self.rx)

        def write(self, data) -> int:
            n = super().write(data)
            if self.answers:
                asked_now = written(data)
                self.rx += on_wire(self.answers.pop(0), asked_now[-1][0] if asked_now else 0)
            return n

        def read(self, n: int = 1) -> bytes:
            if self.fail_reads:
                self.fail_reads -= 1
                raise OSError("device not configured (test)")
            self._arrive()
            self.most_read = max(self.most_read, n)
            return super().read(n)

    def asked(port, link, answer, timeout: float = 0.3, before: bytes = b"", last: bool = False) -> str:
        """One controller-info request; `before` is on the line already, `answer` comes after the write."""
        port.rx += before
        if answer is not None:
            port.answers.append(answer)
        try:
            return "returned " + (link.request_last if last else link.request)(info_request, timeout=timeout).hex(" ")
        except LinkError as e:
            return f"{type(e).__name__}: {e}"

    fake = AnswerSerial()
    ser = SerialLink("/dev/fake-port", serial_module=fake)
    check("opening the port wrote nothing to it", not fake.tx and fake.opened == ["/dev/fake-port"])
    check("the port is opened for this program alone (exclusive)", fake.exclusive is True)
    said = asked(fake, ser, [text(b"boot: hello"), Mine(reply)])
    check("an unasked text frame before a reply is passed over", said == "returned " + reply.hex(" ") and commands(fake.tx) == info_request and ser.text_lines == 1, said)
    check("what was written is one frame: marker, length, request number, opcode, check sum", bytes(fake.tx) == lib_frame.encode_frame(ser.number, 0xC2) and bytes(fake.tx[:3]) == b"\xf5\x01\x00", bytes(fake.tx).hex(" "))
    cut = text(b"loop 2")
    fake.later(0.1, cut[4:])
    t0 = time.monotonic()
    said = asked(fake, ser, Mine(reply), before=text(b"loop 1") + cut[:4])
    took = time.monotonic() - t0
    check("text frames on the line before a request, also one whose end comes 0.1 s later, are no fault: the request waits for that end", said == "returned " + reply.hex(" ") and ser.text_lines == 3 and took >= 0.09, f"{said} after {took:.2f} s")

    class ComesInRead(AnswerSerial):
        """What is due comes while a read waits for it, as on a real port: that read returns
        its first byte, and the rest waits on the line."""

        @property
        def in_waiting(self) -> int:
            return len(self.rx)

        def read(self, n: int = 1) -> bytes:
            if not self.rx and self.due:
                self.rx += self.due.pop(0)[1]
            return FakeSerialModule.read(self, n)

    slow = ComesInRead()
    sser = SerialLink("/dev/fake-port", serial_module=slow)
    cut = text(b"loop 4")
    slow.rx += cut[:-1]
    slow.later(0, cut[-1:] + stale)
    said = asked(slow, sser, None)
    check(
        "a reply right behind the last byte of a text frame that had begun (both come while the link waits for that byte): it is found before the write, and nothing is sent",
        said == f"NotSent: not sent: a reply came before the request was sent ({stale.hex(' ')})" and not slow.tx and sser.text_lines == 1,
        said,
    )
    slow.rx += cut[:-1]
    slow.later(0, cut[-1:] + stale)
    left = sser.leftover(0)
    check("the same after the last request of a run: that reply is found", left == f"a reply came after the last request ({stale.hex(' ')})", left)
    slow.rx += cut[:-1]
    slow.later(0, cut[-1:] + text(b"loop 5") + text(b"loop 6")[:-1])
    slow.later(0, text(b"loop 6")[-1:])
    said = asked(slow, sser, Mine(reply))
    check("text frames behind it, one of them begun again, are still no fault: the request is written", said == "returned " + reply.hex(" ") and sser.text_lines == 5, f"{said}, {sser.text_lines} text frames")
    sser.close()
    said = asked(fake, ser, [text(b"\xf5\xf6 raw \xff\n"), Mine(reply)])
    check("a text frame whose text holds the marker and the escape byte is still one frame", said == "returned " + reply.hex(" ") and ser.text_lines == 4, said)
    said = asked(fake, ser, [lib_frame.encode_frame(lib_frame.UNASKED, 0x7E, b"new"), Mine(reply)])
    check("an unasked frame of a kind this script does not know is passed over and counted", said == "returned " + reply.hex(" ") and ser.unasked_other == 1, said)
    late = bytes([0x1E, 0, 7])
    t0 = time.monotonic()
    said = asked(fake, ser, Mine(late), timeout=5.0)
    took = time.monotonic() - t0
    check("a reply with this request's number and another opcode comes back as the reply, at once (not after the time limit), so the caller sees it", said == "returned " + late.hex(" ") and took < 1.0, f"{said} after {took:.2f} s")
    t0 = time.monotonic()
    said = asked(fake, ser, Mine(reply, off=1), timeout=5.0)
    took = time.monotonic() - t0
    other = lib_frame.next_request_number(ser.number)
    check(
        "a good reply with another request number is not this request's reply: a LinkError at once that names both numbers and shows the frame",
        said == f"LinkError: a reply to request number {other} came, and this request has number {ser.number}: it answers another request ({wire(reply, other).hex(' ')})" and took < 1.0 and not fake.rx,
        f"{said} after {took:.2f} s",
    )
    said = asked(fake, ser, Mine(reply))
    check("that frame was taken off the line: the request after it gets its own reply", said == "returned " + reply.hex(" "), said)
    said = asked(fake, ser, [Mine(late), Mine(reply)])
    check(
        "two numbered frames in one read: one request has one reply, so this is a LinkError that shows the second frame, and the first is not used",
        said == f"LinkError: a second reply came with the reply ({wire(reply, ser.number).hex(' ')}); the reply to this request was read and not used" and not fake.rx,
        said,
    )
    said = asked(fake, ser, [Mine(reply), b"\x05\x00"])
    check("a reply with bytes that are no frame in the same read: LinkError", said.startswith("LinkError: with the reply, the controller sent 2 byte(s) that are not a frame (05 00)"), said)
    ser.resync()
    said = asked(fake, ser, [Mine(reply), text(b"loop 1"), cut[:4]])
    check("a reply with text frames in the same read, also one that has not ended, is a good reply", said == "returned " + reply.hex(" "), said)
    said = asked(fake, ser, Mine(reply), before=cut[4:])
    check("and the rest of that frame before the next request is no fault", said == "returned " + reply.hex(" "), said)
    wrote = len(fake.tx)
    said = asked(fake, ser, None, before=wire(reply, STRANGER))
    check(
        "a numbered frame that is on the line before a request cannot answer it, whatever its number: NotSent that shows it, and nothing is written",
        said == f"NotSent: not sent: a reply came before the request was sent ({wire(reply, STRANGER).hex(' ')})" and len(fake.tx) == wrote and ser.wrote is False and not fake.rx,
        said,
    )
    fake.answers.clear()
    said = asked(fake, ser, Mine(reply))
    check("that frame was taken off the line, so the request after it is clean", said == "returned " + reply.hex(" ") and ser.wrote is True, said)
    said = asked(fake, ser, Mine(late), timeout=0.1)
    check("a reply to another command with nothing after it also comes back as the reply, not as 'no answer'", said == "returned " + late.hex(" "), said)

    wrote = len(fake.tx)
    said = asked(fake, ser, Mine(reply), before=stale, last=True)
    check(
        "the last resort on such a line: the request IS written, its reply is read, and the result is still a LinkError (that reply confirms nothing)",
        said == f"LinkError: a reply came before the request was sent ({stale.hex(' ')}); the reply to this request was read and not used" and commands(fake.tx[wrote:]) == info_request and not fake.rx,
        said,
    )
    said = asked(fake, ser, Mine(reply), before=stale + stale + stale, last=True)
    check("three old frames on the line: all three are taken off, and the reply is read", "3 replies came before the request was sent" in said and "read and not used" in said and not fake.rx, said)
    said = asked(fake, ser, Mine(reply), last=True)
    check("the last-resort request after that is clean and returns its own reply", said == "returned " + reply.hex(" "), said)

    def refused(answer, timeout: float = 0.3, before: bytes = b"", last: bool = False) -> str:
        try:
            return asked(fake, ser, answer, timeout, before, last)
        finally:
            ser.resync()
            fake.rx.clear()
            fake.answers.clear()

    said = refused([b"\xf5\x88\x13", Mine(reply)])  # a length of 5000: no reply is that long
    check("the start of a frame with a length no reply has, and a good reply after it: a LinkError that shows those bytes, not that reply", "3 byte(s) that are not a frame (f5 88 13)" in said and "returned" not in said, said)
    said = refused(lambda n: wire(reply, n)[:5] + wire(reply, n))  # a frame cut by the marker of the next one
    check("a frame that the next marker cuts, and a good reply after it: the reply is not taken (what follows lost bytes is not trusted)", "5 byte(s) that are not a frame (f5 04 00" in said and "returned" not in said, said)
    said = refused(lambda n: wire(reply, n)[:-2] + bytes(b ^ 0x5A for b in wire(reply, n)[-2:]))
    check("a reply whose check sum is wrong is not a reply: LinkError", ("not a frame (f5 04 00" in said or "did not end as a frame" in said) and "returned" not in said, said)
    said = refused([b"\xffboot: hello\n", Mine(reply)])
    check("a text line of the form before the frame (0xFF, text, newline) is not a frame: LinkError", "13 byte(s) that are not a frame (ff 62 6f 6f 74" in said, said)
    said = refused(bytes([4, 0, 0xC2, 1, 0x80]))
    check("a reply of the form before the frame (length, status, opcode: firmware older than the frame) is not a frame: LinkError", "5 byte(s) that are not a frame (04 00 c2 01 80)" in said, said)
    wrote = len(fake.tx)
    said = refused(Mine(reply), before=bytes([0xFF, 0x00, 0xC8]))
    check("bytes that are no frame on the line before a request: NotSent, nothing is written", said.startswith("NotSent: not sent: before the request was sent, the controller sent 3 byte(s) that are not a frame (ff 00 c8)") and len(fake.tx) == wrote, said)
    fake.most_read = 0
    fake.answers.append(bytes([0xF0]) * 100_000)
    try:
        said = "returned " + ser.request(info_request, timeout=5.0).hex(" ")
    except LinkError as e:
        said = str(e)
    left_unread = len(fake.rx)
    ser.resync()
    fake.rx.clear()
    check(
        "a flood of 100,000 bytes that are no frame is a LinkError after one read of 4096 bytes at most, not after the flood was read",
        "not a frame (f0" in said and fake.most_read <= 4096 and left_unread >= 100_000 - 4096,
        f"{said}; largest read {fake.most_read}, {left_unread} bytes left unread",
    )
    said = refused(bytes([0xF5, 0x04, 0x00]), timeout=0.1)
    check("the start of a frame that never ends: the LinkError says no answer and shows the bytes", "did not answer in time" in said and "3 byte(s) that did not end as a frame came (f5 04 00)" in said, said)
    wrote = len(fake.tx)
    t0 = time.monotonic()
    said = refused(Mine(reply), before=bytes([0xF5, 0x04, 0x00]))
    took = time.monotonic() - t0
    check(
        "the start of a frame on the line before the request, and its end does not come: NotSent after 0.3 s, nothing is written",
        said == "NotSent: not sent: the start of a frame came before the request was sent and did not end (f5 04 00)" and len(fake.tx) == wrote and 0.25 < took < 1.5,
        f"{said} after {took:.2f} s",
    )
    wrote = len(fake.tx)
    fake.fail_waiting = 1
    said = refused(Mine(reply))
    check("the line cannot be looked at before the request: NotSent, nothing is written", "NotSent: not sent: the line could not be read before the request was sent" in said and len(fake.tx) == wrote, said)
    said = refused(None, timeout=0.1)
    check("no reply in time is a LinkError", said == "LinkError: the controller did not answer in time", said)
    before_tx = len(fake.tx)
    said = asked(fake, ser, Mine(reply))
    check("after such faults and a resync the next request is written and answered", said == "returned " + reply.hex(" ") and commands(fake.tx[before_tx:]) == info_request, said)
    fake.rx += bytes([0xF5, 0x04, 0x00])  # the start of a late reply
    ser.resync()
    said = asked(fake, ser, Mine(reply))
    check("resync throws away what was still on the line, also the start of a frame: the next request is clean", len(fake.rx) == 0 and said == "returned " + reply.hex(" "), said)
    numbers = [n for n, _ in written(fake.tx)]
    check(
        "every request that was written has the number after the one before it (1 follows 255; 0 is never used)",
        len(numbers) > 10 and all(b == lib_frame.next_request_number(a) for a, b in zip(numbers, numbers[1:], strict=False)) and 0 not in numbers,
        str(numbers),
    )
    check("the look after the last request of a run: an empty line is clean", ser.leftover(0) == "", ser.leftover(0))
    fake.rx += text(b"loop 9")
    check("text frames there are clean too", ser.leftover(0) == "", ser.leftover(0))
    cut = text(b"loop 9")
    fake.rx += cut[:4]
    t0 = time.monotonic()
    left = ser.leftover(0)
    took = time.monotonic() - t0
    check("a frame that has begun and does not end is found (it gets 0.3 s to end)", left == "the start of a frame came after the last request and did not end (f5 07 00 00)" and 0.25 < took < 1.5, f"{left} after {took:.2f} s")
    fake.rx += cut[:4]
    fake.later(0.1, cut[4:])
    check("when its end comes in that time, the line is clean", ser.leftover(0) == "", ser.leftover(0))
    said = asked(fake, ser, [Mine(reply), stale[:5]])
    before_count = ser.unasked
    quiet = ser.resync()
    check(
        "the start of a numbered frame that came with a reply, and never ends: the wait for a quiet line throws it away and counts it as traffic nobody waited for",
        said == "returned " + reply.hex(" ") and quiet and ser.unasked == before_count + 1 and ser.leftover(0) == "",
        f"{said}, quiet {quiet}, {ser.unasked - before_count} counted",
    )
    said = asked(fake, ser, [Mine(reply), stale[:5]])
    fake.later(0.005, stale[5:])
    before_count = ser.unasked
    quiet = ser.resync()
    check("when its end comes during that wait it is a late reply: counted too", quiet and ser.unasked == before_count + 1 and ser.leftover(0) == "", f"quiet {quiet}, {ser.unasked - before_count} counted")
    cut = text(b"loop 7")
    said = asked(fake, ser, [Mine(reply), cut[:5]])
    fake.later(0.005, cut[5:])
    before_count, texts = ser.unasked, ser.text_lines
    quiet = ser.resync()
    check("the start of a text frame that ends during that wait is text: not counted", quiet and ser.unasked == before_count and ser.text_lines == texts + 1, f"quiet {quiet}, {ser.unasked - before_count} counted")
    fake.rx += stale
    before_count = ser.unasked
    quiet = ser.resync()
    fake.rx += stale
    left = ser.leftover(0)
    check(
        "the wait for a quiet line does not empty the port's buffer: a reply that comes after its last read is found by the next look",
        quiet and ser.unasked == before_count + 2 and left == f"a reply came after the last request ({stale.hex(' ')})",
        f"quiet {quiet}, {ser.unasked - before_count} counted, {left}",
    )
    class AfterEmptyRead(AnswerSerial):
        """Bytes that reach the port's buffer while a read that found nothing returns: that
        read does not give them, and they wait in the buffer."""

        armed: tuple | None = None

        def read(self, n: int = 1) -> bytes:
            out = super().read(n)
            if not out and self.armed:
                wait = self.armed[0] - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self.rx += self.armed[1]
                self.armed = None
            return out

    late_port = AfterEmptyRead()
    lser = SerialLink("/dev/fake-port", serial_module=late_port)
    late_port.armed = (time.monotonic() + link_mod.RESYNC_QUIET_S + 0.05, stale)
    before_count = lser.unasked
    quiet = lser.resync()
    in_buffer = bytes(late_port.rx)
    left = lser.leftover(0)
    lser.close()
    check(
        "a reply that reaches the port's buffer while the last read of the wait for a quiet line returns: it is still in the buffer when that wait ends, and the next look finds it",
        quiet and lser.unasked == before_count + 1 and in_buffer == stale and left == f"a reply came after the last request ({stale.hex(' ')})",
        f"quiet {quiet}, in the buffer {in_buffer.hex(' ')}, {left}",
    )
    before_count = ser.unasked
    said = asked(fake, ser, stale[:5])
    check(
        "the start of a numbered frame that comes in place of a reply, and never ends: the request times out, and those bytes are counted as traffic nobody waited for (as when they come before a request)",
        said.startswith("LinkError: the controller did not answer in time; 5 byte(s) that did not end as a frame came") and ser.unasked == before_count + 1 and ser.leftover(0) == "",
        f"{said}, {ser.unasked - before_count} counted",
    )

    class WaitsInRead(AnswerSerial):
        """What is due comes while a read waits for it, at its time: that read returns its
        first byte, and the rest waits on the line."""

        wrote_at = 0.0

        @property
        def in_waiting(self) -> int:
            return len(self.rx)

        def read(self, n: int = 1) -> bytes:
            if not self.rx and self.due:
                wait = self.due[0][0] - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self.rx += self.due.pop(0)[1]
            return FakeSerialModule.read(self, n)

        def write(self, data) -> int:
            self.wrote_at = time.monotonic()
            return super().write(data)

    drip = WaitsInRead()
    dser = SerialLink("/dev/fake-port", serial_module=drip)
    pieces = [text(b"loop %d" % i) for i in range(10, 15)]
    drip.rx += pieces[0][:-1]
    for i in range(4):  # each frame ends 0.25 s after the one before, and the next one has begun by then
        drip.later(0.25 * (i + 1), pieces[i][-1:] + pieces[i + 1][:-1])
    t0 = time.monotonic()
    said = asked(drip, dser, None, timeout=0.1, last=True)
    wrote_after = drip.wrote_at - t0
    dser.close()
    check(
        "text frames that come in pieces, each begun when the one before ends: a command of the last resort is written after the ONE time limit of the look (0.5 s), not after one limit for each frame",
        0.45 <= wrote_after < 0.75 and "text kept coming before the request was sent" in said,
        f"written after {wrote_after:.2f} s; {said}",
    )
    fake.rx += b"\xf0"
    left = ser.leftover(0)
    check("one byte that is no frame, after the last reply of a run, is found", left == "after the last request, the controller sent 1 byte(s) that are not a frame (f0)", left)
    fake.rx += stale
    left = ser.leftover(0)
    check("a numbered frame that nobody asked for, after the last reply of a run, is found", left == f"a reply came after the last request ({stale.hex(' ')})", left)
    lctx = checks.Context(ser, dict(DISPLAY_ANSWERS))
    lctx.last_look()
    clean_look = lctx.state.get("link_failed")
    fake.rx += b"\xf0"
    lctx.last_look()
    check("Context.last_look makes that a fault of the run (the run is then not whole, and not the rig's record); a clean line is none", clean_look is None and "at the end of the run, after the last request, the controller sent 1 byte(s)" in (lctx.state.get("link_failed") or ""), f"{clean_look} / {lctx.state.get('link_failed')}")
    ser.resync()

    class TalkingSerial(FakeSerialModule):
        """A debug build that prints text frames without end. The stream is cut into reads of
        any size, and it starts in the middle of a frame."""

        def __init__(self, start: int = 0, other: bytes = b"", said: bytes | None = None) -> None:
            super().__init__()
            self.at = start
            self.other = other  # put between two frames, once per round
            self.text = text(b"loop 123 us") + text(b"sd read 4 ms") if said is None else said
            self.talking = True
            self.answer = b""  # put on the line when a request is written

        def write(self, data) -> int:
            self.rx += on_wire(self.answer, written(data)[-1][0])
            return super().write(data)

        def read(self, n: int = 1) -> bytes:
            if not self.talking:
                return super().read(n)
            stream = self.text + self.other
            out = bytes(stream[(self.at + i) % len(stream)] for i in range(n))
            self.at += n
            return out

    def opens(port, quiet: float | None = None) -> str:
        """Open a link on this port. `quiet`: wait this long for a quiet line (and five times
        as long at most). The checks that expect a refusal use 0.1 s: these ports answer a
        read at once, so with the 0.02 s of this section one pause of the test process (a
        garbage collection, a busy machine) between two reads looks like a quiet line."""
        short = (link_mod.RESYNC_QUIET_S, link_mod.RESYNC_MAX_S)
        if quiet is not None:
            link_mod.RESYNC_QUIET_S, link_mod.RESYNC_MAX_S = quiet, 5 * quiet
        try:
            tlink = SerialLink("/dev/fake-port", serial_module=port)
            lines = tlink.text_lines
            tlink.close()
            return f"opened, {lines} lines" if lines else "opened, no lines"
        except LinkError as e:
            return str(e)[:60]
        finally:
            link_mod.RESYNC_QUIET_S, link_mod.RESYNC_MAX_S = short

    check("a debug build that prints text frames all the time counts as a quiet line: the port opens", opens(TalkingSerial()).startswith("opened, "), opens(TalkingSerial()))
    check("also when the first read starts in the middle of a frame (reads of 256 bytes cut the frames anywhere)", opens(TalkingSerial(start=5)).startswith("opened, "), opens(TalkingSerial(start=5)))
    eight, seven = text(b"a"), text(b"")  # 8 and 7 bytes a frame: a read of 256 bytes ends between two frames, or inside one
    check("those two text frames are 8 and 7 bytes long", (len(eight), len(seven)) == (8, 7), f"{eight.hex(' ')} / {seven.hex(' ')}")
    check("frames of 8 bytes, first read one byte into a frame: the port opens", opens(TalkingSerial(start=1, said=eight)).startswith("opened, "), opens(TalkingSerial(start=1, said=eight)))
    def after_talk(port, size: int) -> tuple[str, int]:
        """Open on a port that prints frames of `size` bytes, stop them, put the rest of the
        frame that the last read cut on the line, and ask. Returns what the request gave and
        the byte of a frame at which the last read ended."""
        tlink = None
        try:
            tlink = SerialLink("/dev/fake-port", serial_module=port)
            cut = port.at % size
            port.talking = False
            port.rx += port.text[cut:] if cut else b""
            port.answer = Mine(reply)
            try:
                return "returned " + tlink.request(info_request, timeout=0.3).hex(" "), cut
            except LinkError as e:
                return str(e), cut
        except LinkError as e:
            return f"not opened: {e}", -1
        finally:
            if tlink:
                tlink.close()

    said, cut = after_talk(TalkingSerial(start=1, said=eight), 8)
    check(
        "frames of 8 bytes, every read ends one byte into a frame: the half frame is kept, so its rest ends it, and the next request gets its reply",
        said == "returned " + reply.hex(" ") and cut == 1,
        f"{said} (cut at byte {cut} of a frame)",
    )
    said, cut = after_talk(TalkingSerial(start=3, said=seven), 7)  # 7 bytes a frame: the reads end at a different byte each time
    check("frames of 7 bytes, the reads end anywhere in a frame: the port opens and the next request gets its reply", said == "returned " + reply.hex(" ") and cut >= 0, f"{said} (cut at byte {cut} of a frame)")

    class ChattySerial(FakeSerialModule):
        """A debug build that never stops printing: there is always more to read, and a
        reply comes between two frames."""

        def __init__(self) -> None:
            super().__init__()
            self.out = bytearray(text(b"loop 3")[5:])  # the first read starts inside a frame
            self.answer = b""
            self.pending = b""
            self.reads = 0

        @property
        def in_waiting(self) -> int:
            return 64

        def write(self, data) -> int:
            self.pending = on_wire(self.answer, written(data)[-1][0])
            return super().write(data)

        def read(self, n: int = 1) -> bytes:
            self.reads += 1
            while len(self.out) < n:
                self.out += self.pending + text(b"loop 123 us")
                self.pending = b""
            data = bytes(self.out[:n])
            del self.out[:n]
            return data

    chatty = ChattySerial()
    try:
        clink = SerialLink("/dev/fake-port", serial_module=chatty)
        chatty.answer = Mine(reply)
        t0 = time.monotonic()
        try:
            said = "returned " + clink.request(info_request, timeout=1.0).hex(" ")
        except LinkError as e:
            said = f"{type(e).__name__}: {e}"
        took = time.monotonic() - t0
        clink.close()
    except LinkError as e:
        said, took = f"not opened: {e}", 0.0
    check(
        "text frames that never stop (the line never becomes empty): a reply may wait behind them, so the request is NOT written, and the look takes about 0.5 s at most",
        said.startswith("NotSent: not sent: text kept coming before the request was sent") and not chatty.tx and took < 1.5,
        f"{said} after {took:.2f} s",
    )
    chatty = ChattySerial()
    try:
        clink = SerialLink("/dev/fake-port", serial_module=chatty)
        chatty.answer = Mine(reply)
        try:
            said = "returned " + clink.request_last(info_request, timeout=1.0).hex(" ")
        except LinkError as e:
            said = f"{type(e).__name__}: {e}"
        clink.close()
    except LinkError as e:
        said = f"not opened: {e}"
    check("a last-resort command on that line is written all the same, and its reply confirms nothing", said.startswith("LinkError: text kept coming") and "read and not used" in said and commands(chatty.tx) == info_request, said)
    check("text frames with a numbered frame between them (somebody's replies keep coming) are not a quiet line: the port is refused", "did not become quiet" in opens(TalkingSerial(other=stale), 0.1), opens(TalkingSerial(other=stale), 0.1))
    check("text frames with other bytes between them are not a quiet line: the port is refused", "did not become quiet" in opens(TalkingSerial(other=b"\x05\x00\x1e"), 0.1), opens(TalkingSerial(other=b"\x05\x00\x1e"), 0.1))
    check("text lines of the form before the frame are not a quiet line: the port is refused", "did not become quiet" in opens(TalkingSerial(said=b"\xffloop 123 us\n"), 0.1), opens(TalkingSerial(said=b"\xffloop 123 us\n"), 0.1))

    # The last resort on a real port, through the real link: every command is written, also
    # on a line that keeps sending and after a read that failed, and only a whole, fresh mode
    # record clears the display.
    class NoisySerial(FakeSerialModule):
        """Answers nothing; keeps sending bytes that are no frame once `noisy` is set."""

        noisy = False

        @property
        def in_waiting(self) -> int:
            return 8 if self.noisy else len(self.rx)

        def read(self, n: int = 1) -> bytes:
            return b"\xf0" * n if self.noisy else super().read(n)  # 240: no frame can start with it

    with SimLink({"uniform": True}) as sim:
        idle_mode = sim.request(cmd.get_operating_mode())
    with SimLink({"uniform": True, "aoStartMv": 2500}) as sim:
        sim._port.write(lib_frame.encode_frame(lib_frame.UNASKED, 0xFF, bytes([3])))  # all-on with request number 0
        time.sleep(0.3)
        nothing = sim.leftover(0)
        mode_now = records.decode_operating_mode(records.decode_response(sim.request(cmd.get_operating_mode())))
        old_form = records.decode_response(sim.request(bytes([0x8C, 0, 0, 0, 0, 0, 0, 184])))  # a 1-byte length, the form before the frame
        ao_before = records.decode_ao_voltage(records.decode_response(sim.request(cmd.get_ao_voltage())))
        scan = records.decode_response(sim.request(bytes([0xD0, 2])))
        ao_after = records.decode_ao_voltage(records.decode_response(sim.request(cmd.get_ao_voltage())))
    check(
        "the simulated controller does not run a command with request number 0 and sends no reply to it, as the firmware",
        nothing == "" and mode_now is not None and not mode_now["running"],
        f"{nothing!r}, running {mode_now and mode_now['running']}",
    )
    check("it refuses a block read in the form before the frame (a 1-byte length), as the firmware", old_form is not None and old_form["status"] == 1, str(old_form))
    check(
        "it turns its outputs off before a scan of the panels (Analog Out at 2.5 V, within 2 mV as its converter holds it, is at 0 V after the panel identity query)",
        ao_before is not None and abs(ao_before["mv"] - 2500) <= 2 and scan is not None and scan["ok"] and ao_after is not None and ao_after["mv"] == 0,
        f"{ao_before and ao_before['mv']} mV, then {ao_after and ao_after['mv']} mV",
    )
    with SimLink({"uniform": True, "kit": "plain", "aoStartMv": 2500, "upMs": 1000}) as sim:
        sctx = known(checks.Context(sim, dict(DISPLAY_ANSWERS)), features=(1 << 21) - 1)

        def said_back(command: bytes):
            return records.decode_response(sim.request(command))

        said_back(cmd.set_dio34(records.DIO34_OUTPUTS))
        said_back(cmd.set_dio34_pwm(3, 500))
        time.sleep(0.15)
        ai_on = checks._ai_mv(sctx, "before the scan", 50)["ai1"]
        wrong_action = said_back(bytes([0xD0, 3]))
        ao_kept = records.decode_ao_voltage(said_back(cmd.get_ao_voltage()))
        pwm_kept = records.decode_dio34_pwm(said_back(cmd.get_dio34_pwm()))
        scan = said_back(bytes([0xD0, 2]))
        pwm_a = records.decode_dio34_pwm(said_back(cmd.get_dio34_pwm()))
        time.sleep(0.2)
        pwm_b = records.decode_dio34_pwm(said_back(cmd.get_dio34_pwm()))
        ai_off = checks._ai_mv(sctx, "after the scan", 50)["ai1"]
    check(
        "it refuses a scan with an action it does not know before it changes an output, as the firmware (Analog Out and PWM stay on)",
        wrong_action is not None and wrong_action["status"] == 1 and ao_kept is not None and abs(ao_kept["mv"] - 2500) <= 2 and pwm_kept is not None and pwm_kept["running"],
        f"{wrong_action}, {ao_kept and ao_kept['mv']} mV, PWM running {pwm_kept and pwm_kept['running']}",
    )
    check(
        "PWM ends at the scan: it is not running, both duties are 0, and its count of periods stands still from then on",
        scan is not None and scan["ok"] and pwm_a is not None and pwm_b is not None and not pwm_a["running"] and (pwm_a["duty3"], pwm_a["duty4"]) == (0, 0) and pwm_a["periods"] >= pwm_kept["periods"] > 0 and pwm_b["periods"] == pwm_a["periods"],
        f"{pwm_kept and pwm_kept['periods']} periods before, {pwm_a and pwm_a['periods']} at the scan, {pwm_b and pwm_b['periods']} 0.2 s later",
    )
    check(
        "the 1 ms samples of Analog In follow: they read the level of Analog Out before the scan and 0 V after it",
        ai_on > 2000 and ai_off < 300,
        f"{ai_on:.0f} mV before, {ai_off:.0f} mV 0.2 s after",
    )
    stop_ok = bytes([0x30, 0])
    stale_mode = wire(idle_mode, STRANGER)  # a mode record that answers somebody else's request
    want_outputs = b"".join(
        [
            cmd.set_dio34(records.DIO34_INPUTS),
            cmd.set_dio_role(1, records.ROLE_IN),
            cmd.set_dio_role(2, records.ROLE_IN),
            cmd.set_ao_voltage(0),
            cmd.get_dio34(),
            cmd.get_dio_role(),
            cmd.get_ao_voltage(),
        ]
    )
    want_mode = cmd.set_operating_mode(records.MODES[0]["value"]) + cmd.get_operating_mode()
    real_last = checks.LAST_TIMEOUT_S
    checks.LAST_TIMEOUT_S = 0.2
    try:

        def last_resorts(port):
            """The three last resorts of a run that lit the arena, drove outputs and changed the mode."""
            llink = SerialLink("/dev/fake-port", serial_module=port)
            lctx = checks.Context(llink, dict(DISPLAY_ANSWERS))
            lctx.state.update({"own_display": True, "own_outputs": True, "own_mode": True, "link_failed": "all LEDs on: the controller did not answer in time"})
            return llink, lctx

        def run_last(lctx, port) -> tuple[bytes, bytes, bytes]:
            lctx.last_stop()
            a = len(port.tx)
            lctx.last_outputs_off()
            b = len(port.tx)
            lctx.last_standard()
            return commands(port.tx[:a]), commands(port.tx[a:b]), commands(port.tx[b:])

        noisy = NoisySerial()
        nlink, ctx = last_resorts(noisy)
        noisy.noisy = True
        wrote_stop, wrote_outputs, wrote_mode = run_last(ctx, noisy)
        nlink.close()
        check(
            "a real port that keeps sending after the script lit the arena: Stop is still WRITTEN to the port, and the arena is reported as lit",
            wrote_stop == cmd.stop_display() and ctx.state.get("display_left_on") and ctx.state.get("own_display"),
            wrote_stop.hex(" "),
        )
        check(
            "on that port all seven commands that take the outputs back are written, and the outputs are reported as on",
            wrote_outputs == want_outputs and ctx.state.get("outputs_left_on") and ctx.state.get("own_outputs"),
            wrote_outputs.hex(" "),
        )
        check("on that port Standard is selected and read back on the wire, and the mode is reported as left", wrote_mode == want_mode and ctx.state.get("mode_left"), wrote_mode.hex(" "))
        errors = [e.get("error", "") for e in ctx.trace]
        check("the trace says for each of the ten that there was no reply, with the bytes that came instead", len(errors) == 10 and all("not a frame (f0" in e for e in errors), str(errors[:2]))

        once = AnswerSerial()
        olink, ctx = last_resorts(once)
        once.fail_reads = 2  # the wait for a quiet line fails, then the read of the reply to Stop; after that the port works, and nothing answers
        wrote_stop, wrote_outputs, wrote_mode = run_last(ctx, once)
        stayed_open = not once.closed
        olink.close()
        check(
            "a real port whose read fails while the reply to Stop is awaited: the port stays open, and the seven output commands and the two mode commands are still written",
            stayed_open and once.fail_reads == 0 and wrote_stop == cmd.stop_display() and wrote_outputs == want_outputs and wrote_mode == want_mode and "serial port failed" in ctx.trace[0].get("error", ""),
            (wrote_stop + wrote_outputs + wrote_mode).hex(" ") + " / " + str(ctx.trace[0].get("error")),
        )
        check("and with no answer to them the arena is reported as lit, the outputs as on, the mode as left", bool(ctx.state.get("display_left_on") and ctx.state.get("outputs_left_on") and ctx.state.get("mode_left")))

        begun = AnswerSerial()
        blink, ctx = last_resorts(begun)
        begun.answers = [Mine(stop_ok), [Mine(idle_mode), stale_mode[:5]]]
        ctx.last_stop()
        confirmed = not ctx.state.get("display_left_on") and not ctx.state.get("own_display")
        ctx.last_outputs_off()  # waits for a quiet line first: the start of that frame is thrown away there
        blink.close()
        check(
            "Stop is confirmed, and the start of another numbered frame came with the mode record: when the next last resort throws those bytes away, the confirmation no longer counts (the arena is reported as lit)",
            confirmed and bool(ctx.state.get("display_left_on")) and bool(ctx.state.get("unasked_traffic")),
            f"confirmed {confirmed}, left on {ctx.state.get('display_left_on')}, unasked {ctx.state.get('unasked_traffic')}",
        )

        timed_out = AnswerSerial()
        tlink, ctx = last_resorts(timed_out)
        timed_out.answers = [Mine(stop_ok), Mine(idle_mode), stale_mode[:5]]
        ctx.last_stop()
        confirmed = not ctx.state.get("display_left_on") and not ctx.state.get("own_display")
        ctx.last_outputs_off()  # its first command gets the start of another numbered frame in place of a reply, and times out
        tlink.close()
        check(
            "the same when the start of that frame comes later, in the wait for the reply to the next command: the confirmation no longer counts either (the verdict does not depend on when the bytes came)",
            confirmed and bool(ctx.state.get("display_left_on")) and bool(ctx.state.get("unasked_traffic")),
            f"confirmed {confirmed}, left on {ctx.state.get('display_left_on')}, unasked {ctx.state.get('unasked_traffic')}",
        )

        def stop_with(stop_answer, mode_answer, fail_waiting_at_mode: bool = False, before_mode: bytes = b"", after: bytes = b""):
            """last_stop on a fake port. `before_mode` comes onto the line after the reply to
            Stop was read and before the mode request is written. `after` comes when both are
            answered, and then the line is looked at as at the end of a run."""
            port = AnswerSerial()
            slink = SerialLink("/dev/fake-port", serial_module=port)
            sctx = checks.Context(slink, dict(DISPLAY_ANSWERS))
            sctx.state["own_display"] = True
            port.answers = [stop_answer, mode_answer]
            real_request_last = slink.request_last

            def request_last(frame, timeout=2.0):
                if bytes(frame) == cmd.get_operating_mode():
                    port.rx += before_mode
                    if fail_waiting_at_mode:
                        port.fail_waiting = 1  # the look at the line before this request fails
                return real_request_last(frame, timeout)

            slink.request_last = request_last
            sctx.last_stop()
            if after:
                port.rx += after
                sctx.last_look()
            wrote_all = commands(port.tx)
            slink.close()
            return sctx, wrote_all

        both = cmd.stop_display() + cmd.get_operating_mode()
        sctx, wrote_all = stop_with(Mine(stop_ok), Mine(idle_mode))
        check("Stop answered and a whole mode record that says no display runs: the display counts as off (the fake port works)", not sctx.state.get("own_display") and not sctx.state.get("display_left_on") and wrote_all == both)
        sctx, wrote_all = stop_with(Mine(stop_ok), [Mine(idle_mode), Mine(idle_mode)])
        check(
            "two mode records in one read after Stop (one of them is not the script's): the display is NOT confirmed off",
            sctx.state.get("own_display") and sctx.state.get("display_left_on") and "a second reply came with the reply" in sctx.trace[-1].get("error", ""),
            str(sctx.trace[-1].get("error")),
        )
        sctx, wrote_all = stop_with(Mine(stop_ok), Mine(idle_mode), after=stale_mode)
        check(
            "a second mode record that comes in a later read, after Stop was confirmed: the look at the end of the run finds it, and the confirmation no longer counts (the arena is reported as lit)",
            sctx.state.get("own_display") and sctx.state.get("display_left_on") and "a reply came after the last request" in (sctx.state.get("link_failed") or ""),
            str(sctx.state.get("link_failed")),
        )
        sctx, wrote_all = stop_with(Mine(stop_ok), Mine(idle_mode), after=text(b"loop 1"))
        check("a text frame there changes nothing: the display stays confirmed off", not sctx.state.get("own_display") and not sctx.state.get("display_left_on") and not sctx.state.get("link_failed"), str(sctx.state.get("link_failed")))
        sctx, wrote_all = stop_with(Mine(stop_ok), lambda n: wire(idle_mode, n)[:6] + wire(idle_mode, n))
        check(
            "the same record behind a frame that its marker cut: the display is NOT confirmed off, and the arena is reported as lit",
            sctx.state.get("own_display") and sctx.state.get("display_left_on") and "not a frame" in sctx.trace[-1].get("error", ""),
            str(sctx.trace[-1].get("error")),
        )
        sctx, wrote_all = stop_with(Mine(stop_ok), Mine(idle_mode, off=1))
        check(
            "the same record with another request number (it answers somebody else's request): the display is NOT confirmed off",
            sctx.state.get("own_display") and sctx.state.get("display_left_on") and "it answers another request" in sctx.trace[-1].get("error", ""),
            str(sctx.trace[-1].get("error")),
        )
        sctx, wrote_all = stop_with(Mine(stop_ok), Mine(reply))
        check(
            "a reply to another command in place of that record: the display is NOT confirmed off",
            sctx.state.get("own_display") and sctx.state.get("display_left_on") and sctx.trace[-1].get("error") == "the reply is not for this command",
            str(sctx.trace[-1].get("error")),
        )
        sctx, wrote_all = stop_with(Mine(stop_ok), [Mine(reply), Mine(idle_mode)])
        check(
            "a reply to another command and then that record, in one read: the display is NOT confirmed off (one request has one reply)",
            sctx.state.get("own_display") and sctx.state.get("display_left_on") and "a second reply came with the reply" in sctx.trace[-1].get("error", ""),
            str(sctx.trace[-1].get("error")),
        )
        sctx, wrote_all = stop_with([Mine(stop_ok), Mine(idle_mode)], b"")
        check(
            "a mode record that came WITH the reply to Stop: the display is NOT confirmed off (that record is nobody's reply)",
            sctx.state.get("own_display") and sctx.state.get("display_left_on") and "a second reply came with the reply" in sctx.trace[-1].get("error", "") and wrote_all == cmd.stop_display(),
            str(sctx.trace[-1].get("error")),
        )
        sctx, wrote_all = stop_with(Mine(stop_ok), b"", before_mode=stale_mode)
        check(
            "a mode record that came after the reply to Stop and before the mode request, and none after it: the display is NOT confirmed off (that record is older than the request), and both commands were written",
            sctx.state.get("own_display") and sctx.state.get("display_left_on") and "came before the request was sent" in sctx.trace[-1].get("error", "") and wrote_all == both,
            str(sctx.trace[-1].get("error")),
        )
        sctx, wrote_all = stop_with(Mine(stop_ok), b"", fail_waiting_at_mode=True, before_mode=stale_mode)
        check(
            "the same, and the look at the line before the mode request fails: the old record is read as the reply, and the display is still NOT confirmed off",
            sctx.state.get("own_display") and sctx.state.get("display_left_on") and "could not be read before the request was sent" in sctx.trace[-1].get("error", "") and wrote_all == both,
            str(sctx.trace[-1].get("error")),
        )

        # The same through whole checks: the simulated controller behind a fake serial port,
        # and somebody else's reply on the line just before the first command that changes
        # something. That command must not go out, and nothing of its kind after it.
        class SimSerial(FakeSerialModule):
            """A fake serial port with the simulated controller behind it."""

            def __init__(self, options: dict) -> None:
                super().__init__()
                self.sim = SimLink(options)

            def write(self, data) -> int:
                n = super().write(data)
                for number, command in written(data):
                    self.rx += wire(self.sim.request(command, 10.0), number)
                return n

            def close(self) -> None:
                super().close()
                self.sim.close()

        def run_with_stranger(only: set, before_opcode: int, answers: dict):
            """run_checks on a real link; just before the first request with `before_opcode`
            a reply to another program's request is on the line. Then the three last resorts,
            as bringup.main calls them. Returns the opcodes written from that request on."""
            sub = copy.deepcopy(cat)
            for c in sub["checks"]:
                c["built"] = c["built"] and c["id"] in SHOWN | only
            port = SimSerial({"upMs": 1000, "uniform": True, "kit": "plain", "tee": True})
            rlink = SerialLink("/dev/fake-port", serial_module=port)
            real_exchange = rlink._exchange
            mark = {"at": None}

            def exchange(frame, timeout, always):
                if mark["at"] is None and bytes(frame)[0] == before_opcode:
                    mark["at"] = len(port.tx)
                    port.rx += stale_mode
                return real_exchange(frame, timeout, always)

            rlink._exchange = exchange
            try:
                rctx = checks.Context(rlink, dict(answers))
                res = checks.run_checks(rctx, sub)
                rctx.last_stop()
                rctx.last_outputs_off()
                rctx.last_standard()
            finally:
                rlink.close()
            after = [command[0] for _, command in written(port.tx[mark["at"] or 0 :])] if mark["at"] is not None else []
            return res, rctx, after, mark["at"] is not None

        res, rctx, after, met = run_with_stranger({"cabling"}, 0xAE, KIT_ANSWERS)
        check(
            "Test kit cabling, with a stranger's reply on the line before its first command: that command is not written, and neither the check nor the last resort writes one output command after it",
            met and res["cabling"].status == checks.FAIL and not set(after) & {0xAE, 0xAC, 0xA0, 0xAA, 0xA3} and not rctx.state.get("own_outputs") and "not sent" in rctx.state.get("link_failed", ""),
            f"{res['cabling'].status}: {res['cabling'].summary[:160]}; written after it: {[hex(o) for o in after]}",
        )
        res, rctx, after, met = run_with_stranger({"mode-standard"}, 0x1D, DISPLAY_ANSWERS)
        check(
            "Standard mode, with a stranger's reply on the line before the mode command: it is not written, and the last resort does not select a mode",
            met and res["mode-standard"].status == checks.FAIL and 0x1D not in after and not rctx.state.get("own_mode") and "not sent" in rctx.state.get("link_failed", ""),
            f"{res['mode-standard'].status}: {res['mode-standard'].summary[:160]}; written after it: {[hex(o) for o in after]}",
        )

        # A command that would light the arena or drive an output, on a line that is not clean
        own = AnswerSerial()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        own.rx += stale_mode  # somebody else's reply is on the line
        try:
            wctx.ask(m.all_on(records.RANGE_MAX), "all LEDs on", starts_display=True)
            went = "no error"
        except LinkError as e:
            went = str(e)
        wctx.last_stop()
        check(
            "All on, on a line that holds somebody else's reply: nothing is written, the display is not the script's, and the last resort sends no Stop",
            went.startswith("not sent: a reply came before the request was sent") and not own.tx and not wctx.state.get("own_display") and bool(wctx.state.get("link_failed")),
            f"{went}; wrote {bytes(own.tx).hex(' ')}",
        )
        check("that All on is in the trace as not sent, and the report does not count it as a display command", wctx.trace[0].get("sent") is False and checks.display_commands(wctx.trace) == 0, str(wctx.trace[0]))
        wlink.close()

        # Ctrl-C in the short time between "this display is mine now" and the link's write.
        class Interrupted(SerialLink):
            def request(self, frame, timeout=2.0):
                raise KeyboardInterrupt

        own = AnswerSerial()
        wlink = Interrupted("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        own.answers.append(Mine(reply))
        SerialLink.request(wlink, info_request, 0.3)  # the request before this one was written: `wrote` is True
        try:
            wctx.ask(m.all_on(records.RANGE_MAX), "all LEDs on", starts_display=True)
            went = "no error"
        except KeyboardInterrupt:
            went = "interrupted"
        sent_before = len(own.tx)
        wctx.last_stop()
        check(
            "All on, interrupted before the link wrote it (the request before it was written): the display is not the script's, the trace says not sent, and the last resort sends no Stop",
            went == "interrupted" and not wctx.state.get("own_display") and wctx.trace[0].get("sent") is False and len(own.tx) == sent_before,
            f"{went}; own_display {wctx.state.get('own_display')}; trace {wctx.trace[0]}; wrote {len(own.tx) - sent_before} byte(s) after it",
        )
        wlink.close()

        # Ctrl-C inside the write: two bytes of All on's frame are out. Stop follows at once:
        # the marker of its frame starts a frame, always, and the controller gives up the one
        # it had begun. (Before the frame, Stop had to wait until the controller dropped the
        # half command.)
        class CutWrite(AnswerSerial):
            def __init__(self) -> None:
                super().__init__()
                self.cut = True
                self.short = False  # True: the write returns after two bytes; False: Ctrl-C after two bytes
                self.times: list[float] = []

            def write(self, data) -> int:
                if self.cut and opcode_of(data) == ALL_ON:
                    self.cut = False
                    self.tx += bytes(data)[:2]
                    self.times.append(time.monotonic())  # the last byte that went out
                    if self.short:
                        return 2
                    raise KeyboardInterrupt
                self.times.append(time.monotonic())
                return super().write(data)

        own = CutWrite()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        try:
            wctx.ask(m.all_on(records.RANGE_MAX), "all LEDs on", starts_display=True)
            went = "no error"
        except KeyboardInterrupt:
            went = "interrupted"
        owned = wctx.state.get("own_display")
        own.fail_reads = 2  # and the line cannot be read afterwards (the resync before Stop fails)
        own.answers = [Mine(stop_ok), Mine(idle_mode)]
        wctx.last_stop()
        gap = own.times[1] - own.times[0] if len(own.times) > 1 else -1.0
        check(
            "All on, interrupted inside its write (two bytes of its frame are out), and the reads fail after it: the display is the script's, and Stop is written at once, as a whole frame behind those two bytes",
            went == "interrupted" and owned and bytes(own.tx[:2]) == b"\xf5\x02" and commands(own.tx) == cmd.stop_display() and 0 <= gap < 0.3 and wctx.state.get("display_left_on"),
            f"{went}; own_display {owned}; wrote {bytes(own.tx).hex(' ')}; Stop came {gap:.2f} s after the cut write",
        )
        wlink.close()
        own = CutWrite()
        own.short = True
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        try:
            wctx.ask(m.all_on(records.RANGE_MAX), "all LEDs on", starts_display=True)
            went = "no error"
        except LinkError as e:
            went = str(e)
        own.answers = [Mine(stop_ok), Mine(idle_mode)]
        wctx.last_stop()
        gap = own.times[1] - own.times[0] if len(own.times) > 1 else -1.0
        check(
            "a write that returns after two bytes of the frame is a LinkError; Stop and the mode request follow at once, and their replies confirm that the display is off",
            went.startswith("only 2 of ") and "bytes of the request were written" in went and wctx.state.get("link_failed") and commands(own.tx) == both and 0 <= gap < 0.3 and not wctx.state.get("display_left_on"),
            f"{went}; wrote {bytes(own.tx).hex(' ')}; Stop came {gap:.2f} s after the short write",
        )
        wlink.close()

        # A write of which the port says that no byte went out: nothing was sent.
        class NoWrite(AnswerSerial):
            def write(self, data) -> int:
                return 0 if opcode_of(data) == ALL_ON else super().write(data)

        own = NoWrite()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        try:
            wctx.ask(m.all_on(records.RANGE_MAX), "all LEDs on", starts_display=True)
            went = "no error"
        except LinkError as e:
            went = f"{type(e).__name__}: {e}"
        wctx.last_stop()
        check(
            "All on, and the port takes none of its bytes: not sent, the display is not the script's, it is no display command, and the last resort sends no Stop",
            went == "NotSent: not sent: the port took none of the request's bytes" and not wctx.state.get("own_display") and wctx.trace[0].get("sent") is False and checks.display_commands(wctx.trace) == 0 and not own.tx,
            f"{went}; wrote {bytes(own.tx).hex(' ')}",
        )
        wlink.close()

        # A last resort that goes wrong is a fault of the run, also when its read-back is good.
        own = AnswerSerial()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        wctx.state["own_mode"] = True
        own.answers = [[Mine(bytes([0x1D, 0])), Mine(late)], Mine(idle_mode)]  # a stranger's reply comes with the reply to "select Standard"
        back = wctx.last_standard()
        why = bringup.why_not_promote({}, wctx.state, None)
        check(
            "the last resort for the mode: a second reply comes with the reply to 'select Standard', and the read-back says Standard: the run still has a fault, and does not become the rig's record",
            back is True and "select Standard" in (wctx.state.get("link_failed") or "") and "a second reply came with the reply" in wctx.state["link_failed"] and "the run was not whole" in why,
            f"{back}; {wctx.state.get('link_failed')}; {why[:80]}",
        )
        wlink.close()

        # A reply that nobody asked for, between two last resorts: the wait for a quiet line
        # of the second throws it away, and what the first confirmed no longer counts.
        own = AnswerSerial()
        wlink, wctx = last_resorts(own)
        wctx.state.pop("own_mode")
        own.answers = [Mine(stop_ok), Mine(idle_mode)]
        wctx.last_stop()
        confirmed = not wctx.state.get("own_display") and not wctx.state.get("display_left_on")
        own.rx += stale_mode
        wctx.last_outputs_off()
        check(
            "Stop is confirmed by the last resort, then a mode record that nobody asked for arrives, then the outputs' last resort runs: the display is reported as possibly lit again, and the report does not say that the display ended",
            confirmed and wctx.state.get("own_display") and wctx.state.get("display_left_on") and "NOT CONFIRMED" in report._display_said({"display": True, "display_commands": 1}, wctx.state),
            f"confirmed first: {confirmed}; own_display {wctx.state.get('own_display')}; {report._display_said({'display': True, 'display_commands': 1}, wctx.state)}",
        )
        wlink.close()

        # A line that never becomes quiet: one wait of 3 s after the failed command, and none
        # more before Stop.
        class NoisyAfter(NoisySerial):
            def __init__(self) -> None:
                super().__init__()
                self.wrote_at: list[float] = []

            def write(self, data) -> int:
                self.wrote_at.append(time.monotonic())
                n = super().write(data)
                self.noisy = self.noisy or opcode_of(data) == ALL_ON
                return n

        own = NoisyAfter()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        try:
            wctx.ask(m.all_on(records.RANGE_MAX), "all LEDs on", starts_display=True)
            went = "no error"
        except LinkError as e:
            went = str(e)
        t0 = time.monotonic()
        wctx.last_stop()
        to_stop = own.wrote_at[1] - t0 if len(own.wrote_at) > 1 else -1.0
        check(
            "All on, then bytes that never stop: the wait for a quiet line (3 s) is made once, after the failed command; Stop is then written within a second, not after a second wait",
            "not a frame" in went and commands(own.tx) == cmd.all_on(records.RANGE_MAX) + cmd.stop_display() and 0 <= to_stop < 1.0 and wctx.state.get("display_left_on"),
            f"{went}; Stop was written {to_stop:.2f} s after the last resort began; wrote {bytes(own.tx).hex(' ')}",
        )
        wlink.close()

        # A write that failed, and the reply of a request of before arrives while the next
        # request waits for its own. Its number is not this request's, so it cannot answer it.
        # (Before the frame, the next request had to wait and look at the line first.)
        class LateAfterFail(AnswerSerial):
            def __init__(self) -> None:
                super().__init__()
                self.failed = False

            def write(self, data) -> int:
                if not self.failed:
                    self.failed = True
                    self.later(0.2, wire(idle_mode, written(data)[-1][0]))  # the reply to this request, late
                    raise OSError("write timeout (test)")
                return super().write(data)

        own = LateAfterFail()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        first = asked(own, wlink, None)
        t0 = time.monotonic()
        second = asked(own, wlink, None, timeout=2.0)
        took = time.monotonic() - t0
        check(
            "a write that failed, and 0.2 s later the reply to that request arrives while the next request waits for its own: the number is not this request's, so it is a LinkError and not the reply",
            "while the request was written" in first and "it answers another request" in second and len(written(own.tx)) == 1 and 0.15 < took < 1.5,
            f"{first} / {second} after {took:.2f} s",
        )
        wlink.close()

        # Ctrl-C while the script waits for the reply to All on. The reply comes while the
        # script is on its way out; Stop must still be confirmed.
        class CutWait(AnswerSerial):
            def __init__(self) -> None:
                super().__init__()
                self.cut = False
                self.cut_number = 0

            def write(self, data) -> int:
                n = super().write(data)
                if opcode_of(data) == ALL_ON:
                    self.cut, self.cut_number = True, written(data)[-1][0]
                return n

            def read(self, n: int = 1) -> bytes:
                if self.cut:
                    self.cut = False
                    self.rx += wire(bytes([ALL_ON, 0]), self.cut_number)
                    raise KeyboardInterrupt
                return super().read(n)

        own = CutWait()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        try:
            wctx.ask(m.all_on(records.RANGE_MAX), "all LEDs on", starts_display=True)
            went = "no error"
        except KeyboardInterrupt:
            went = "interrupted"
        failed = wctx.state.get("link_failed")
        own.answers = [Mine(stop_ok), Mine(idle_mode)]
        wctx.last_stop()
        check(
            "All on, interrupted while its reply was awaited: the run is marked as not whole, the late reply is thrown away first, and Stop is written and CONFIRMED (the arena is not reported as lit)",
            went == "interrupted" and "interrupted before the reply was read" in (failed or "") and not wctx.state.get("own_display") and not wctx.state.get("display_left_on") and commands(own.tx) == cmd.all_on(records.RANGE_MAX) + both,
            f"{went}; {failed}; own_display {wctx.state.get('own_display')}; wrote {bytes(own.tx).hex(' ')}; {wctx.trace[-1].get('error')}",
        )
        wlink.close()

        # Ctrl-C before the first command of a kit check was written: the end of the check
        # changes no port (it used to make the safe state again: seven commands).
        sub = copy.deepcopy(cat)
        for c in sub["checks"]:
            c["built"] = c["built"] and c["id"] in SHOWN | {"cabling"}
        port = SimSerial({"upMs": 1000, "uniform": True, "kit": "plain", "tee": True})
        rlink = SerialLink("/dev/fake-port", serial_module=port)
        real_exchange = rlink._exchange
        mark = {"at": None}

        def interrupted(frame, timeout, always):
            if mark["at"] is None and bytes(frame)[0] == 0xAE:
                mark["at"] = len(port.tx)
                raise KeyboardInterrupt  # before the link reached its write
            return real_exchange(frame, timeout, always)

        rlink._exchange = interrupted
        rctx = checks.Context(rlink, dict(KIT_ANSWERS))
        try:
            checks.run_checks(rctx, sub)
            went = "no interrupt"
        except KeyboardInterrupt:
            went = "interrupted"
        rctx.last_stop()
        rctx.last_outputs_off()
        rctx.last_standard()
        after = bytes(port.tx[mark["at"] or 0 :])
        rlink.close()
        check(
            "Test kit cabling, interrupted before its first command was written: nothing is written after it, by the check's own end or by the last resort",
            went == "interrupted" and mark["at"] is not None and not after and not rctx.state.get("own_outputs"),
            f"{went}; written after it: {after.hex(' ')}",
        )
        own = AnswerSerial()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        own.rx += stale_mode
        try:
            wctx.ask(m.set_ao_voltage(2500), "Analog Out 2.5 V", drives_output=True)
            went = "no error"
        except LinkError as e:
            went = str(e)
        wctx.last_outputs_off()
        check("the same for a command that drives an output: nothing is written, and the last resort sends nothing", went.startswith("not sent:") and not own.tx and not wctx.state.get("own_outputs"), f"{went}; wrote {bytes(own.tx).hex(' ')}")
        wlink.close()
        own = AnswerSerial()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        own.rx += stale_mode
        try:
            said_safe = checks._kit_safe(wctx)
        except Exception as e:  # LinkError: the first command was not sent
            said_safe = f"{type(e).__name__}: {e}"
        wctx.last_outputs_off()
        check(
            "the kit's safe state (all ports inputs, 0 V) on such a line: its first command is not written, the outputs are not the script's, and the last resort writes none of its seven commands",
            "not sent" in said_safe and not own.tx and not wctx.state.get("own_outputs"),
            f"{said_safe}; wrote {bytes(own.tx).hex(' ')}",
        )
        wlink.close()
        own = AnswerSerial()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        own.rx += stale_mode
        try:
            wctx.ask(m.set_operating_mode(records.MODES[1]["value"]), "select another mode", changes_mode=True)
            went = "no error"
        except LinkError as e:
            went = str(e)
        wctx.last_standard()
        check("the same for a mode command: nothing is written, the mode is not the script's, and the last resort does not select Standard", went.startswith("not sent:") and not own.tx and not wctx.state.get("own_mode"), f"{went}; wrote {bytes(own.tx).hex(' ')}")
        wlink.close()
        own = AnswerSerial()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        try:
            wctx.ask(m.set_operating_mode(records.MODES[1]["value"]), "select another mode", changes_mode=True, timeout=0.1)
        except LinkError:
            pass
        check("a mode command that was written and not answered: the mode IS the script's to set back", wctx.state.get("own_mode") is True and wctx.trace[0].get("sent") is None)
        wlink.close()
        own = AnswerSerial()
        wlink = SerialLink("/dev/fake-port", serial_module=own)
        wctx = known(checks.Context(wlink, dict(DISPLAY_ANSWERS)))
        try:
            wctx.ask(m.all_on(records.RANGE_MAX), "all LEDs on", starts_display=True, timeout=0.1)
            went = "no error"
        except LinkError as e:
            went = str(e)
        check("All on that was written and not answered: the display IS the script's (the old rule holds)", went == "the controller did not answer in time" and commands(own.tx) == cmd.all_on(records.RANGE_MAX) and wctx.state.get("own_display") is True, went)
        wlink.close()
    finally:
        checks.LAST_TIMEOUT_S = real_last

    fake.fail_read = True
    try:
        ser.request(cmd.get_controller_info(), timeout=0.1)
        wrapped = False
    except LinkError as e:
        wrapped = "serial port failed" in str(e)
    check("a port that fails while reading is a LinkError, not a crash, and the port is not closed by it", wrapped and not fake.closed)
    ser.close()
    check("close closes the port", fake.closed)
    try:
        ser.request(info_request, timeout=0.1)
        said = "no error"
    except LinkError as e:
        said = f"{type(e).__name__}: {e}"
    check("a request on a closed link is NotSent", said == "NotSent: not sent: the link is closed", said)
    try:
        SerialLink("/dev/fake-port", serial_module=FakeSerialModule(fail_open=True))
        refused = False
    except LinkError as e:
        refused = "could not open" in str(e)
    check("a port that cannot be opened is a LinkError that names it", refused)

    # Firmware older than the frame: it reads the marker as the length of a command, waits
    # for the rest and answers nothing. A debug build of it prints text lines.
    real_first = checks.FIRST_REQUEST_TIMEOUT_S
    checks.FIRST_REQUEST_TIMEOUT_S = 0.2
    try:
        said_old = []
        for answer in (None, b"\xffAI cal: none stored\n"):
            old_fw = AnswerSerial()
            olink = SerialLink("/dev/fake-port", serial_module=old_fw)
            octx = checks.Context(olink, {})
            if answer is not None:
                old_fw.answers.append(answer)
            res = checks.check_connect(octx)
            said_old.append((res.status, res.summary, octx.state.get("link_failed"), commands(old_fw.tx)))
            olink.close()
        check(
            "a controller that does not answer the first request, or answers with a text line of the form before the frame: Connect fails, says that the script speaks the frame only and that older firmware does not answer it, and the run has a fault",
            all(st == checks.FAIL and "host link version 2" in summary and "Install the current controller firmware" in summary and failed and wrote == info_request for st, summary, failed, wrote in said_old)
            and "did not answer in time" in said_old[0][1]
            and "not a frame (ff 41 49" in said_old[1][1],
            str([(st, summary[:150]) for st, summary, _, _ in said_old]),
        )
        stranger = AnswerSerial()
        olink = SerialLink("/dev/fake-port", serial_module=stranger)
        stranger.rx += stale
        try:
            went = checks.check_connect(checks.Context(olink, {})).summary
        except LinkError as e:
            went = f"{type(e).__name__}: {e}"
        olink.close()
        check("somebody else's reply on the line before the first request is not that case: NotSent goes on to the runner, and nothing is written", went.startswith("NotSent: not sent: a reply came before") and not stranger.tx, went)
    finally:
        checks.FIRST_REQUEST_TIMEOUT_S = real_first
    link_mod.RESYNC_QUIET_S, link_mod.RESYNC_MAX_S = real_resync


@section(16)
def hardware_record() -> None:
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
        res_ok, _, ctx_ok = run_patched(cat)  # a complete reading of the same controller
        older = "2026-01-01T00:00:00.000000Z"
        check(
            "a whole run without --display: the last reading of the reply counters is NOT RUN, and that does not keep the run from becoming the record",
            res_ok["panel-replies-end"].status == "not_run" and bringup.why_not_promote(res_ok, ctx_ok.state, first, "2099-01-01T00:00:00.000000Z") == "",
            f"{res_ok['panel-replies-end'].summary} / {bringup.why_not_promote(res_ok, ctx_ok.state, first, '2099-01-01T00:00:00.000000Z')}",
        )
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


@section(1)
def report_and_imports() -> None:
    # ── 5. report helpers, and what the module scope imports ──
    print("== report and imports")
    check("text is escaped and backticks become code", report.rich("a <b> `x<y`") == "a &lt;b&gt; <code>x&lt;y</code>")
    y = report.to_yaml({"a": "10-10 v2", "b": [1, 2], "c": {"d": True, "e": None}, "f": [{"g": "yes"}], "h": "plain"})
    check("a line break in a name stays inside its quotes in the record", report.to_yaml({"by": "Ana\nschema: 99"}) == 'by: "Ana\\nschema: 99"', report.to_yaml({"by": "Ana\nschema: 99"}))
    check("the YAML writer quotes what is not a plain word", 'a: "10-10 v2"' in y and "b: [1, 2]" in y and "d: true" in y and "e: null" in y and '- g: "yes"' in y and "h: plain" in y, y)
    # The library loads pyserial when it is imported. What matters is that nothing is opened.
    probe = (
        f"import sys; sys.path.insert(0, {str(BRINGUP)!r}); import serial; opened = []; "
        "serial.Serial = lambda *a, **k: opened.append(a) or (_ for _ in ()).throw(OSError('a port was opened')); "
        "import bringup; print(len(opened))"
    )
    proc = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=60)
    check("importing the script opens no serial port", proc.returncode == 0 and proc.stdout.strip() == "0", proc.stdout + proc.stderr)
    # Without the library (-S: no installed packages) the catalog and the cabling can still be shown.
    script = str(BRINGUP / "bringup.py")
    got = {}
    for name, flags in (("help", ["--help"]), ("list", ["--list"]), ("cabling", ["--cabling"]), ("sim", ["--sim", "--yes", "--no-open"])):
        proc = subprocess.run([sys.executable, "-E", "-S", script, *flags], capture_output=True, text=True, timeout=60)
        got[name] = (proc.returncode, proc.stderr)
    check(
        "without the lab's Python interface installed: --help, --list and --cabling work (exit 0), and a run ends with exit 2 and says what to install",
        [got[n][0] for n in ("help", "list", "cabling", "sim")] == [0, 0, 0, 2] and "arena_interface" in got["sim"][1] and "Traceback" not in got["sim"][1],
        str({n: (rc, err[-300:]) for n, (rc, err) in got.items()}),
    )


SECTION_TIMEOUT_S = 900  # the longest takes about 2 minutes
DRAIN_S = 10.0  # after a section was stopped: how long to wait for the rest of its output
START_GAP_S = 1.0  # between two starts: a process that starts (Python, the library, Node.js) is busy for a moment, and several at once make the watches of a PWM output miss reads
LOOK_S = 0.5  # how often the wait for a section looks whether the run is interrupted
STOPPING = threading.Event()  # the run is interrupted: no section starts, and the ones that run are stopped
ACTIVE: set = set()  # the processes of the sections that run now
ACTIVE_LOCK = threading.Lock()


def setup() -> str:
    """What every section needs: Node.js and the catalog. Returns what is missing, or ""."""
    global cat, node
    node = shutil.which("node") or ""
    if not node:
        return "Node.js is needed for this test (the simulated controller is JavaScript)."
    cat = checks.load_catalog()
    return ""


def run_here(names: list[str], result_file: str | None = None) -> int:
    """These sections in this process, one after another, each with the metronome interval
    it is written for (see REAL_RATE). `result_file`: where to write the number of checks and
    the ones that failed, for the process that started this one."""
    for name in names:
        fn, _seconds, real_rate = SECTIONS[name]
        checks.RATE_INTERVAL_S, checks.RATE_TOLERANCE = REAL_RATE if real_rate else SHORT_RATE
        before = len(results)
        fn()
        if len(results) == before:  # a section that ends early must not look like a pass
            results.append((f"the section {name} runs at least one check", False, "it ran none"))
            print(f"  FAIL  {results[-1][0]} -- {results[-1][2]}")
    bad = [r for r in results if not r[1]]
    if result_file:
        Path(result_file).write_text(json.dumps({"checks": len(results), "failed": [[r[0], str(r[2])] for r in bad]}), encoding="utf-8")
    if skipped:
        print(f"\n{len(skipped)} skipped (each with its reason)")
    if len(names) == len(SECTIONS):  # a whole run (--serial)
        print_line_only()
    print(f"\n{len(results) - len(bad)} of {len(results)} checks pass")
    return 1 if bad or not results else 0


def kill_tree(proc) -> None:
    """Stop a section's process and the processes it started (a simulated controller is a
    Node.js process). Where the system has process groups, a section is the head of one (see
    own_group) and the whole group is stopped. On Windows only the section's own process
    is. The group is stopped also when the section itself has ended and a program it started
    goes on: until the wait for the section is over (proc.returncode is set), its number
    cannot belong to another process."""
    if proc.returncode is not None:
        return  # waited for: its number may belong to another process by now
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:  # no group of its own
        with contextlib.suppress(OSError):
            proc.kill()


def own_group() -> dict:
    """For subprocess.Popen: the process is the head of a process group of its own."""
    return {"start_new_session": True} if os.name == "posix" else {}


def stop_all() -> None:
    """The run is interrupted: no section starts from now, and the ones that run are stopped
    at once. (A section is in a process group of its own, so Ctrl-C at the terminal does not
    reach it by itself, and the program that started this file may not wait for it.)"""
    STOPPING.set()
    with ACTIVE_LOCK:
        for proc in list(ACTIVE):
            kill_tree(proc)


def wait_for(proc, timeout: float, drain: float = DRAIN_S) -> tuple[bytes, bytes, int | None]:
    """A section's process, to its end: (its output, its error output, its exit status, or None
    when it was stopped). The process does not outlive this call. It is stopped, with the
    processes it started, when it takes longer than `timeout`, when the run is interrupted
    (by stop_all at once; and this wait looks at STOPPING every LOOK_S, for a process that
    stop_all did not see or could not stop), and when this wait itself is interrupted
    (Ctrl-C). "Too long" counts until its output ends: a section that has ended while a
    program it started still holds its output is not over. A program that left the section's
    process group is not stopped; then the output read so far is given after `drain` more
    seconds, so this call always ends."""
    try:
        with ACTIVE_LOCK:
            ACTIVE.add(proc)
        end = time.monotonic() + timeout
        while not STOPPING.is_set() and time.monotonic() < end:
            try:
                out, err = proc.communicate(timeout=min(LOOK_S, max(0.0, end - time.monotonic())))
                return out, err, proc.returncode
            except subprocess.TimeoutExpired:
                pass  # look again
        kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=drain)
        except subprocess.TimeoutExpired as still:  # something outside the group holds the output
            out, err = still.stdout or b"", still.stderr or b""
        return out, err, None
    finally:
        with ACTIVE_LOCK:
            ACTIVE.discard(proc)
        if proc.returncode is None:
            kill_tree(proc)
            proc.wait()
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None and not pipe.closed:
                pipe.close()


def run_section(name: str) -> tuple[str, str, int | None, float, dict | None]:
    """One section in a process of its own: (its output, its error output, its exit status or
    None when it was stopped, the seconds it took, its result or None when it wrote none).
    The result is {"checks": how many, "failed": [[name, info], ...]}."""
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="bringup-test-") as tmp:
        result_file = Path(tmp) / "result.json"
        command = [sys.executable, str(Path(__file__).resolve()), "--section", name, "--result-file", str(result_file)]
        scratch = Path(tmp) / "tmp"  # the section's temporary files: removed with `tmp`, also when the section is stopped and cannot clean up
        scratch.mkdir()
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "TMPDIR": str(scratch), "TEMP": str(scratch), "TMP": str(scratch)}
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, **own_group())
        out, err, rc = wait_for(proc, SECTION_TIMEOUT_S)
        try:
            result = json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = None
    text = [b.decode("utf-8", "replace").replace("\r\n", "\n") for b in (out, err)]
    return text[0], text[1], rc, time.monotonic() - t0, result


def judge(rc: int | None, result) -> tuple[int, list[str], str]:
    """What a section's process gave: (the number of its checks, its failed checks as lines,
    what is wrong with the process itself or ""). The process is wrong when it was stopped,
    wrote no result or one that is not whole (a count, and the failed checks as a list of
    [name, info], no more of them than checks), ran no check, or ended with an exit status
    that does not agree with its result. A section like that is a failure whatever its
    checks say."""
    if rc is None:
        return 0, [], f"was stopped (it may take {SECTION_TIMEOUT_S} s)"
    try:
        n, raw = result["checks"], result["failed"]
        whole = isinstance(n, int) and not isinstance(n, bool) and isinstance(raw, list) and len(raw) <= n
        if not whole or not all(isinstance(f, list) and len(f) == 2 and isinstance(f[0], str) for f in raw):
            raise ValueError
        failed = [f"  FAIL  {name} -- {info}" for name, info in raw]
    except (TypeError, KeyError, ValueError):
        return 0, [], f"ended with exit status {rc} and no result"
    if n == 0:
        return 0, [], "ran no check"
    if rc not in (0, 1) or (rc == 0) != (not failed):
        return n, failed, f"ended with exit status {rc}, and {len(failed)} of its {n} checks failed"
    return n, failed, ""


def run_side_by_side(names: list[str], jobs: int, run=run_section, gap: float = START_GAP_S, alone: set[str] | None = None) -> int:
    """Every section in a process of its own, `jobs` at a time. As a section ends, one line
    says so, with its failures. At the end the output of each section is printed whole, in the
    order of the file. Every failure counts, and no section runs twice.

    `alone` (default: TIMED): with more than one job these sections run after the others, one
    at a time, so nothing of this file runs beside a check that times this computer. Other
    programs on the computer can still disturb such a check.

    With `jobs` 1 (the default) the sections run in the order of the file. The checks wait on
    the real clock, so with more `jobs` the run takes a fraction of the time (the longest
    section starts first). But some checks time this computer: a watch of a PWM output must
    not pause for 10 ms, and when it does the bring-up says "not judged" where a test wants a
    verdict. Sections that run side by side make such pauses (measured 2026-12-31, with other
    programs busy: 4 at a time, 3 runs of 5 failed one or two PWM checks; 8 at a time, 9 runs
    passed and 2 failed two PWM checks each, at a load average of 8 to 17; each failed
    section then passed alone). So a side-by-side run can fail with no fault. When it fails,
    the end names, for each failed section, the command that runs it again alone."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # a console that cannot show a character of a section's output
    t0 = time.monotonic()
    STOPPING.clear()
    gate, started = threading.Lock(), []

    def one(name: str):
        with gate:  # one start at a time, `gap` apart when sections run side by side
            wait = started[-1] + gap - time.monotonic() if started and jobs > 1 else 0.0
            if wait > 0:
                STOPPING.wait(wait)
            if STOPPING.is_set():
                return None  # the run was interrupted: this section does not start
            started.append(time.monotonic())
        try:
            return run(name)
        except Exception as e:  # its process could not be started
            return e

    def outcome(name: str, given) -> tuple[int, list[str], str, str, float]:
        """(checks, failed lines, what is wrong with the process, its output, seconds)"""
        if given is None:
            return 0, [], "did not start", "", 0.0
        if isinstance(given, Exception):
            return 0, [], f"could not be run ({type(given).__name__}: {given})", "", 0.0
        out, err, rc, seconds, result = given
        n, failed, wrong = judge(rc, result)
        return n, failed, wrong, out.rstrip("\n") + ("\n" + err.rstrip("\n") if err.strip() else ""), seconds

    solo = [n for n in names if n in (TIMED if alone is None else alone)] if jobs > 1 else []
    print(f"== {len(names)} sections, {jobs} at a time" + (f"; then {len(solo)} that time this computer, one at a time" if solo else ""), flush=True)
    got: dict[str, tuple[int, list[str], str, str]] = {}  # name: (checks, failed lines, what is wrong with the process, output)

    def ended(name: str, given) -> None:
        n, failed, wrong, text, seconds = outcome(name, given)
        got[name] = (n, failed, wrong, text)
        print("\n".join([f"  .. {name}: {n - len(failed)} of {n} checks pass, {seconds:.0f} s" + (f"; the section {wrong}" if wrong else ""), *failed]), flush=True)

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=jobs)
    try:
        order = names if jobs == 1 else sorted(names, key=lambda n: -SECTIONS[n][1] if n in SECTIONS else 0)
        waiting = {pool.submit(one, name): name for name in order if name not in solo}
        for done in concurrent.futures.as_completed(waiting):
            ended(waiting[done], done.result())
        for name in solo:  # after the others, and one at a time: nothing of this file runs beside them
            ended(name, pool.submit(one, name).result())
    except BaseException:  # Ctrl-C, or a fault of this runner: start nothing more, stop what runs
        stop_all()
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()
    for name in names:
        print(got[name][3])
    failures = [f for name in names for f in got[name][1]] + [f"  FAIL  section {name} {got[name][2]}" for name in names if got[name][2]]
    total = sum(g[0] for g in got.values()) + len([g for g in got.values() if g[2]])  # a section whose process was wrong counts as one failed check more
    if failures:
        print("\nFailed:")
        print("\n".join(failures))
        if jobs > 1:
            print("Some checks time this computer and can fail when sections run side by side. To run a failed section alone, at the repository root:")
            for name in names:
                if got[name][1] or got[name][2]:
                    print(f"  pixi run python tests/{Path(__file__).name} --section {name}")
    skips = [line for name in names for line in got[name][3].splitlines() if line.startswith("  SKIP  ")]
    if skips:
        print(f"\nSkipped, {len(skips)} (each with its reason; they are no checks):")
        print("\n".join(skips))
    print_line_only()
    print(f"\n{len(names)} sections, {jobs} at a time, {time.monotonic() - t0:.0f} s")
    print(f"\n{total - len(failures)} of {total} checks pass")
    return 1 if failures else 0


@section(16)
def the_runner() -> None:
    # ── 8. this file's own runner: a section that fails, stops or lies is not a pass ──
    print("== the runner of this file")

    def gave(n: int, failed=(), rc="as the result says", err: str = "", result="as given") -> tuple:
        """What run_section gives for a made-up section with n checks."""
        res = {"checks": n, "failed": [[f, "why"] for f in failed]} if result == "as given" else result
        return ("== made up", err, (1 if failed else 0) if rc == "as the result says" else rc, 0.05, res)

    GOOD, BAD = gave(2), gave(2, failed=["two"])

    def runs(script: dict, names=None, slow=(), meet=None, times=None, **kw) -> tuple[int, str, dict]:
        """run_side_by_side on made-up sections. script: name -> what its process gives, one for
        each time it runs (an exception is raised). `slow`: the sections that take longer than
        the others. `meet`: a barrier that every section waits at. Returns (exit status, what
        was printed, how often each ran and the most that ran at a time). `times`: a dict to
        count the runs in, for a run that does not return."""
        times = {} if times is None else times
        busy, most = [0], [0]
        beside: dict[str, int] = {}  # name: how many sections ran when it started, itself counted
        lock = threading.Lock()

        def run(name: str):
            with lock:
                times[name] = times.get(name, 0) + 1
                busy[0] += 1
                most[0] = max(most[0], busy[0])
                beside[name] = busy[0]
                given = script[name][min(times[name], len(script[name])) - 1]
            try:
                if meet:
                    meet.wait()
                time.sleep(0.4 if name in slow else 0.05)
            finally:
                with lock:
                    busy[0] -= 1
            if isinstance(given, BaseException):
                raise given
            return given() if callable(given) else given

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = run_side_by_side(names or list(script), kw.pop("jobs", 3), run=run, gap=0.0, **kw)
        times["most at a time"], times["ran at its start"] = most[0], beside
        return rc, out.getvalue(), times

    rc, out, times = runs({"a": [GOOD], "b": [GOOD], "c": [GOOD]})
    check("the runner: three sections that pass give exit 0, the sum of their counts, and each ran once", rc == 0 and out.rstrip().endswith("6 of 6 checks pass") and [times[k] for k in "abc"] == [1, 1, 1], f"{rc} {times} {out[-200:]}")
    with_skip = ("== made up\n  PASS  one\n  SKIP  three -- cannot run here\n  PASS  two", "", 0, 0.05, {"checks": 2, "failed": []})
    rc, out, times = runs({"a": [with_skip], "b": [GOOD]})
    check(
        "the runner: a test that a section skipped is listed at the end with its reason; it is no check and no failure",
        rc == 0 and "\nSkipped, 1 (" in out and out.count("  SKIP  three -- cannot run here") == 2 and out.rstrip().endswith("4 of 4 checks pass"),
        f"{rc} {out[-300:]}",
    )
    rc, out, times = runs({k: [GOOD] for k in "abcd"}, jobs=4, slow=("a", "b"), alone={"c", "d"})
    check(
        "the runner: sections that time this computer run after the others, one at a time (nothing runs beside them), each once, and the first line says so",
        rc == 0 and times["ran at its start"]["c"] == 1 and times["ran at its start"]["d"] == 1 and times["most at a time"] == 2 and all(times[k] == 1 for k in "abcd") and "== 4 sections, 4 at a time; then 2 that time this computer, one at a time" in out,
        f"{rc} {times} {out[:120]}",
    )
    rc, out, times = runs({k: [GOOD] for k in "abc"}, jobs=1, alone={"c"})
    check("the runner: one at a time, they run in the order of the file like every other section", rc == 0 and "then" not in out.splitlines()[0] and all(times[k] == 1 for k in "abc"), f"{rc} {times} {out[:120]}")
    rc, out, times = runs({"a": [GOOD], "b": [BAD, GOOD], "c": [GOOD]})
    check(
        "the runner: a failed check is a failure: exit 1, the check is named at the end, and no section runs twice (a second run would pass)",
        rc == 1 and times["b"] == 1 and times["a"] == 1 and "\nFailed:\n  FAIL  two -- why" in out and out.rstrip().endswith("5 of 6 checks pass"),
        f"{rc} {times} {out[-300:]}",
    )
    alone = runs({"a": [GOOD], "b": [BAD], "c": [GOOD]}, jobs=1)[1]
    both = runs({"a": [GOOD], "b": [BAD], "c": [gave(0, rc=1, result=None)]})[1]
    check(
        "the runner: after a failure side by side, the end names for each failed section, and for no other, the command that runs it alone; with one section at a time it does not",
        out.count("--section") == 1 and "\n  pixi run python tests/test-rig-bringup.py --section b\n" in out and "--section" not in alone and both.count("--section") == 2 and "--section c\n" in both and (ROOT / "tests" / "test-rig-bringup.py").samefile(__file__),
        f"{out[-300:]} // {alone[-200:]} // {both[-300:]}",
    )
    wrong = {
        "ends with no result (a crash)": gave(0, rc=1, err="Traceback (most recent call last):\nNameError: name 'x' is not defined", result=None),
        "was stopped": gave(2, rc=None),
        "was ended by a signal": gave(2, rc=-9),
        "exit 0 with a failed check": gave(2, failed=["two"], rc=0),
        "exit 1 with every check passing": gave(2, rc=1),
        "ran no check": gave(0),
        "a count that is not a number": gave(0, rc=0, result={"checks": "many", "failed": []}),
        "a count that is yes": gave(0, rc=0, result={"checks": True, "failed": []}),
        "a count that is not whole": gave(0, rc=0, result={"checks": 1.5, "failed": []}),
        "no list of failed checks": gave(0, rc=0, result={"checks": 1}),
        "the failed checks are not a list": gave(0, rc=0, result={"checks": 1, "failed": {}}),
        "the failed checks are a text": gave(0, rc=0, result={"checks": 1, "failed": ""}),
        "a failed check that is a text": gave(0, rc=1, result={"checks": 1, "failed": ["ab"]}),
        "a failed check whose name is a number": gave(0, rc=1, result={"checks": 1, "failed": [[1, "why"]]}),
        "a result that is a list": gave(0, rc=0, result=[1, []]),
        "more failed checks than checks": gave(1, failed=["one", "two"]),
    }
    got, said = {}, {}
    for what, given in wrong.items():
        rc, out, times = runs({"a": [GOOD], "x": [given, GOOD]})
        got[what], said[what] = (rc, times["x"], "FAIL  section x " in out, out.rstrip().split("\n")[-1]), out
    check(
        "the runner: a section whose process is wrong (no result or one that is not whole, stopped, a signal, an exit status against its result, no check) is a failure and counts as one failed check",
        all(rc == 1 and ran == 1 and named for rc, ran, named, _ in got.values()) and got["ends with no result (a crash)"][3] == "2 of 3 checks pass" and "FAIL  section x was stopped" in said["was stopped"],
        str(got),
    )
    rc, out, times = runs({"a": [GOOD], "x": [wrong["ends with no result (a crash)"]]})
    check("the runner: the error output of such a section is shown", "NameError: name 'x' is not defined" in out and "FAIL  section x ended with exit status 1 and no result" in out, out[-400:])
    rc, out, times = runs({"a": [GOOD], "x": [OSError("no such program")], "c": [GOOD]})
    check(
        "the runner: a section whose process cannot be started is a failure, and the others still run",
        rc == 1 and "FAIL  section x could not be run (OSError: no such program)" in out and times["a"] == 1 and times["c"] == 1 and out.rstrip().endswith("4 of 5 checks pass"),
        f"{rc} {times} {out[-300:]}",
    )
    rc, out, times = runs({k: [GOOD] for k in "abcdef"}, jobs=2, meet=threading.Barrier(2, timeout=10))
    check("the runner: with --jobs 2 two sections do run at the same time (each waits for another), and never three", rc == 0 and times["most at a time"] == 2 and all(times[k] == 1 for k in "abcdef"), str(times))
    rc, out, times = runs({"a": [GOOD], "b": [GOOD], "c": [GOOD]}, names=["c", "b", "a"], slow=("c",))
    ended = [ln.split(":")[0].strip(" .") for ln in out.split("\n") if ln.startswith("  .. ")]
    check("the runner: a section is named as it ends (the slow one last), with the count of its checks", rc == 0 and ended[-1] == "c" and sorted(ended) == ["a", "b", "c"] and "  .. c: 2 of 2 checks pass" in out, str(ended))

    def interrupts():
        _thread.interrupt_main()  # Ctrl-C, while this section runs
        time.sleep(0.3)
        return GOOD

    # Ctrl-C must reach this process as KeyboardInterrupt for the next checks, also when the
    # program that started the test has it ignored (a shell does that for a job in the background).
    sigint_as_found = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        ran: dict = {}
        try:
            rc, out, _ = runs({"a": [interrupts], "b": [GOOD], "c": [GOOD], "d": [GOOD], "e": [GOOD]}, jobs=1, slow="bcde", times=ran)
            went_on = f"no KeyboardInterrupt, exit {rc}"
        except KeyboardInterrupt:
            went_on = ""
        time.sleep(1.0)  # a section that was not stopped would start in this time
        check("the runner: Ctrl-C ends the run, and the sections that wait are not started (at most the one that was next)", went_on == "" and set(ran) <= {"a", "b"} and STOPPING.is_set(), f"{went_on} {ran}")

        # A section's process, for real: it does not outlive the wait for it.
        STOPPING.clear()
        me = str(os.getpid())
        # What the made-up sections below run: it lasts 30 s at most, and ends by itself when
        # this section's process is gone (so nothing is left when this section is stopped).
        lives = "import os, sys, time\nt0 = time.monotonic()\nwhile time.monotonic() - t0 < 30:\n    if os.name == 'posix':\n        try:\n            os.kill(int(sys.argv[1]), 0)\n        except OSError:\n            break\n    time.sleep(0.2)\n"
        only_lives = "import sys\nexec(sys.argv[2])\n"
        starts_one = "import subprocess, sys\nkid = subprocess.Popen([sys.executable, '-c', sys.argv[2], sys.argv[1]], start_new_session=len(sys.argv) > 3)\nprint(kid.pid, flush=True)\n"

        def made_up(code: str, *more: str):
            return subprocess.Popen([sys.executable, "-c", code, me, lives, *more], stdout=subprocess.PIPE, stderr=subprocess.PIPE, **own_group())

        def alive(pid: int) -> bool:
            """True for a process that runs (not for one that has ended and waits to be collected,
            where `ps` can be asked)."""
            try:
                os.kill(pid, 0)
            except OSError:
                return False
            try:
                state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            except OSError:
                return True  # no `ps` here: it has a number, that is all that can be said
            return not state.startswith("Z")

        def gone(pid: int) -> bool:
            """True when that process runs no more (waits up to 5 s for that)."""
            for _ in range(50):
                if not alive(pid):
                    return True
                time.sleep(0.1)
            return False

        def number(out: bytes) -> int:
            return int(out.split()[0]) if out.split() else 0

        def stops_after(seconds: float) -> threading.Timer:
            timer = threading.Timer(seconds, stop_all)
            timer.start()
            return timer

        proc = made_up(starts_one + "exec(sys.argv[2])\n")
        t0 = time.monotonic()
        out_b, _err_b, rc = wait_for(proc, 5.0)  # long enough for it to start its own process and print the number
        kid = number(out_b)
        check(
            "the runner: a section that takes too long is stopped (no exit status), and so is the process it had started",
            rc is None and proc.returncode is not None and time.monotonic() - t0 < 15 and not ACTIVE and (os.name != "posix" or (kid > 0 and gone(kid))),
            f"{rc} {proc.returncode} {time.monotonic() - t0:.1f} s, the process it started: {kid}",
        )
        if os.name == "posix":
            proc = made_up(starts_one)  # ends at once; the process it started goes on and holds its output
            t0 = time.monotonic()
            out_b, _err_b, rc = wait_for(proc, 3.0)
            kid = number(out_b)
            check(
                "the runner: a section that has ended while a process it started still holds its output is stopped as too long, and that process with it",
                rc is None and time.monotonic() - t0 < 10 and kid > 0 and gone(kid),
                f"{rc} {time.monotonic() - t0:.1f} s, the process it started: {kid}",
            )
            got = []
            for what, limit, stop in (("too long", 3.0, None), ("the run is interrupted", 30.0, 0.4)):
                proc = made_up(starts_one, "in a group of its own")  # the same, but the process it started has left the section's group
                timer = stops_after(stop) if stop else None
                t0 = time.monotonic()
                out_b, _err_b, rc = wait_for(proc, limit, drain=1.0)
                took, kid = time.monotonic() - t0, number(out_b)
                if timer:
                    timer.join()
                STOPPING.clear()
                there = kid > 0 and alive(kid)
                if there:
                    os.kill(kid, signal.SIGKILL)
                got.append((what, rc, round(took, 1), kid > 0, there, proc.returncode is not None, proc.stdout.closed))
            check(
                "the runner: a process that left the section's group and holds its output cannot be stopped, and the wait still ends (too long, or the run interrupted): the output so far, no exit status",
                all(rc is None and took < 8 and numbered and there and waited and closed for _what, rc, took, numbered, there, waited, closed in got) and got[1][2] < 4,
                str(got),
            )
        # A run of two real processes that is interrupted. The waits look at the stop only every
        # 20 s here, so that an end within 2 s shows that the stop itself ended the processes.
        look_as_set, began, ended = LOOK_S, [], []

        def real(name: str):
            proc = made_up(only_lives)
            began.append(proc)
            out_b, err_b, rc = wait_for(proc, 60.0)
            ended.append(time.monotonic())
            return "", "", rc, 0.0, None

        sent = []

        def ctrl_c() -> None:
            """Ctrl-C as the system sends it (a real signal to the main thread, where it can be sent so)."""
            sent.append(time.monotonic())
            if hasattr(signal, "pthread_kill"):
                signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
            else:
                _thread.interrupt_main()

        globals()["LOOK_S"] = 20.0
        timer = threading.Timer(1.5, ctrl_c)
        timer.start()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = run_side_by_side(["a", "b"], 2, run=real, gap=0.0)
            went_on = f"no KeyboardInterrupt, exit {rc}"
        except KeyboardInterrupt:
            went_on = ""
        finally:
            globals()["LOOK_S"] = look_as_set
        timer.join()
        while len(ended) < len(began) and time.monotonic() - sent[0] < 2.0:
            time.sleep(0.02)
        took = [round(t - sent[0], 2) for t in ended]
        check(
            "the runner: Ctrl-C ends a run of real processes at once: within 2 s of the signal both have been stopped (not ended by themselves), by the stop itself and not at the next look of the thread that waits",
            went_on == "" and len(began) == 2 and len(ended) == 2 and all(0 <= t < 2.0 for t in took) and all(p.returncode not in (None, 0) for p in began) and not ACTIVE,
            f"{went_on} began {len(began)}, ended {took} s after the signal, exit statuses {[p.returncode for p in began]}",
        )
        STOPPING.clear()
        proc = made_up(only_lives)
        timer = threading.Timer(0.3, STOPPING.set)  # the stop flag alone, as for a process that stop_all did not see
        timer.start()
        t0 = time.monotonic()
        _out_b, _err_b, rc = wait_for(proc, 30.0)
        timer.join()
        check("the runner: a section that the stop did not see is stopped at the next look of the thread that waits for it", rc is None and proc.returncode is not None and time.monotonic() - t0 < 5, f"{rc} {time.monotonic() - t0:.1f} s")
        proc = made_up(only_lives)  # started just as the run was interrupted: STOPPING is still set
        t0 = time.monotonic()
        _out_b, _err_b, rc = wait_for(proc, 30.0)
        check("the runner: a section whose process starts just as the run is interrupted is stopped too", rc is None and proc.returncode is not None and time.monotonic() - t0 < 5, f"{rc} {time.monotonic() - t0:.1f} s")
        STOPPING.clear()
        proc = made_up(only_lives)
        timer = threading.Timer(0.3, _thread.interrupt_main)  # Ctrl-C while this process itself waits for a section
        timer.start()
        t0 = time.monotonic()
        try:
            wait_for(proc, 30.0)
            went_on = "no KeyboardInterrupt"
        except KeyboardInterrupt:
            went_on = ""
        timer.join()
        check("the runner: Ctrl-C during the wait for a section stops that section before the wait ends", went_on == "" and proc.returncode is not None and time.monotonic() - t0 < 5, f"{went_on} {proc.returncode} {time.monotonic() - t0:.1f} s")
    finally:
        signal.signal(signal.SIGINT, sigint_as_found)
        STOPPING.clear()
    real = run_section("catalog")
    check(
        "the runner: a real section in a process of its own gives its output, exit status 0 and its result (the count of its checks, none failed)",
        real[2] == 0 and "== checks.toml" in real[0] and isinstance(real[4], dict) and real[4].get("failed") == [] and real[4].get("checks", 0) >= 20 and judge(real[2], real[4]) == (real[4]["checks"], [], ""),
        f"{real[2]} {real[4]} {real[1][-300:]}",
    )
    # A section that runs no check is a failure also in a run of several sections in this process.
    SECTIONS["made-up-empty"], SECTIONS["made-up-one"] = (lambda: None, 0, False), (lambda: results.append(("made up", True, "")), 0, False)
    rate_as_set, before = (checks.RATE_INTERVAL_S, checks.RATE_TOLERANCE), len(results)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            rc = run_here(["made-up-one", "made-up-empty"])
    finally:
        del SECTIONS["made-up-empty"], SECTIONS["made-up-one"]
        checks.RATE_INTERVAL_S, checks.RATE_TOLERANCE = rate_as_set
        added = results[before:]
        del results[before:]
    check("a section that runs no check is a failure, also beside a section that passes: one failed check that names it", rc == 1 and [(r[0], r[1]) for r in added] == [("made up", True), ("the section made-up-empty runs at least one check", False)], f"{rc} {added}")
    # Options that do not go together are refused. If main() does not refuse, it must not start sections from inside one.
    real_runners = (globals()["run_side_by_side"], globals()["run_here"])
    globals()["run_side_by_side"] = globals()["run_here"] = lambda *a, **k: 0
    got = {}
    try:
        for options in (["--section", "catalog", "--jobs", "2"], ["--serial", "--jobs", "2"], ["--section", "catalog", "--serial"], ["--jobs", "0"], ["--section", "no-such-section"]):
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                try:
                    main(options)
                    got[" ".join(options)] = ("main() returned", "")
                except SystemExit as e:
                    got[" ".join(options)] = (e.code, errors.getvalue().strip().split("\n")[-1])
    finally:
        globals()["run_side_by_side"], globals()["run_here"] = real_runners
    check("the runner: options that do not go together are refused (exit 2) with the reason: --jobs or --serial with --section, --jobs with --serial, --jobs 0, a section that does not exist", all(code == 2 and why for code, why in got.values()), str(got))
    # Every section of this file is known to the runner: a function that calls check() has the decorator.
    source = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    checking = [f.name for f in source.body if isinstance(f, ast.FunctionDef) and any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == "check" for n in ast.walk(f))]
    known = [entry[0].__name__ for entry in SECTIONS.values()]
    check("every function of this file that calls check() is a section the runner knows, once", sorted(checking) == sorted(known) and len(set(known)) == len(known) and len(known) >= 22, f"{sorted(set(checking) ^ set(known))}")


def positive(text: str) -> int:
    n = int(text)
    if n < 1:
        raise ValueError(text)
    return n


def ended_from_outside(*_) -> None:
    raise KeyboardInterrupt  # a request to end (SIGTERM), or a closed terminal (SIGHUP), stops the sections like Ctrl-C does


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="The tests of the G6 arena bring-up. No hardware. With no option: every section, one after another, each in a process of its own (about 15 minutes). Every failure counts, with every option.")
    ap.add_argument("--section", action="append", metavar="NAME", help="run only this section, in this process (may be given more than once; they run in the order of the file; see --list)")
    ap.add_argument("--serial", action="store_true", help="every section in this one process, one after another (for a debugger; the default gives each section a process of its own)")
    ap.add_argument("--jobs", type=positive, help="how many sections run at a time, each in a process of its own (default 1). 8 takes about 6 minutes: the sections whose checks time this computer run after the others, one at a time. On a busy computer such a check can still fail with no fault; the run names the command that runs the failed sections alone")
    ap.add_argument("--list", action="store_true", help="name the sections and about how many seconds each takes")
    ap.add_argument("--result-file", help=argparse.SUPPRESS)  # with --section: where the result goes, for run_section()
    args = ap.parse_args(argv)
    names = list(SECTIONS)
    if args.list:
        for name in names:
            print(f"{name:28s} {SECTIONS[name][1]:4d} s")
        return 0
    unknown = [n for n in args.section or [] if n not in SECTIONS]
    if unknown:
        ap.error(f"no section named {', '.join(unknown)} (--list names them)")
    if args.section and args.serial:
        ap.error("--section and --serial do not go together: --section already runs in this one process")
    if args.jobs is not None and (args.section or args.serial):
        ap.error("--jobs goes with a run of all sections, not with --section or --serial")
    missing = setup()
    if missing:
        print("FAIL: " + missing)
        return 1
    if args.section:
        return run_here([n for n in names if n in args.section], args.result_file)
    if args.serial:
        return run_here(names)
    for name in ("SIGTERM", "SIGHUP"):  # a section is in a process group of its own, so these do not reach it by themselves
        with contextlib.suppress(ValueError, OSError, AttributeError):  # not in the main thread, or no such signal here
            signal.signal(getattr(signal, name), ended_from_outside)
    try:
        return run_side_by_side(names, args.jobs or 1)
    except KeyboardInterrupt:
        print("\nStopped. The sections that ran are stopped too" + ("." if os.name == "posix" else " (a program that a section started may still run)."))
        return 130


if __name__ == "__main__":
    sys.exit(main())
