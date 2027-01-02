#!/usr/bin/env python3
"""Does the bring-up ever reach a command that the firmware does not report?

The lab's Python interface (arena_interface) says, for each command, what the controller
must report before the command may be sent: a feature bit, a capability, a flag or a
version of the firmware version record. The bring-up gates its checks in two ways: the
catalog (`needs_bits` in rig/bringup/checks.toml) and the code of a check (`ctx.has(...)`).
`Context.ask` is the net under both: it does not send a request whose requirement the
controller did not report, and a check that is held back in the middle fails.

This scan runs every built check against the simulated controller once with everything
reported, and then 27 times, each time with one thing taken away ON THE LINE (the simulated
controller is the arena firmware itself, which reports everything; the scan changes the
reply in which the firmware reports the thing): each of the feature bits 0
to 19, three capabilities, three flags of the firmware version record, and an older version
of that record. Feature bit 20 (the command frame) is not taken away: the bring-up speaks the
frame only, and a controller that does not list it fails Connect (the test file has that case). It fails when a check was
held back by the net (a gap in the catalog or in the code's own gates), when the script
itself failed, when the run did not connect or its link failed, or when the thing that was
to be taken away was not taken away (the run then proves nothing).

It takes about 15 minutes, so it is not one of the tests that `scripts/run-tests.py` finds
(its name does not start with `test-`). Run it after a check gets a new command, and after
the pin of the library changes:

    pixi run python tests/rig-bringup-requirements-scan.py

No hardware. Exit status 0 when nothing was held back.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "rig" / "bringup"))

import checks  # noqa: E402
from link import SimLink  # noqa: E402

ANSWERS = {"board": "10-10-v2", "rows": None, "panel_query": True, "display": True, "kit": "plain"}
ALL_FEATURES = (1 << 21) - 1  # bits 0 to 20; bit 20 is the command frame, which every run needs


class Patched:
    """The simulated controller with one reply changed: fn(request frame, reply bytearray)."""

    simulated = True
    name = "simulated controller, one thing taken away"

    def __init__(self, inner: SimLink, fn) -> None:
        self.inner, self.fn = inner, fn

    def request(self, frame: bytes, timeout: float = 2.0) -> bytes:
        reply = bytearray(self.inner.request(frame, timeout))
        self.fn(frame, reply)
        return bytes(reply)

    def request_last(self, frame: bytes, timeout: float = 2.0) -> bytes:
        return self.inner.request_last(frame, timeout)

    def resync(self) -> bool:
        return self.inner.resync()


def run(cat: dict, label: str, fn, taken, features: int | None = None) -> bool:
    """One whole run. `taken(ctx)`: True when the controller, as the run read it, lacks the
    thing this case takes away."""
    # the simulated controller is the firmware: it reports everything a real one can
    link = SimLink({"uniform": True, "kit": "plain", "tee": True, "upMs": 2000})

    def change(frame: bytes, reply: bytearray) -> None:
        if features is not None and frame[0] == 0xC2 and len(reply) >= 15 and reply[1] == 0:
            # controller info. The reply: [echo, status, version, capabilities, id (6), feature bytes, feature bits (4)]
            reply[11:15] = (int.from_bytes(reply[11:15], "little") & features).to_bytes(4, "little")
        fn(frame, reply)

    t0 = time.monotonic()
    try:
        ctx = checks.Context(Patched(link, change), dict(ANSWERS))
        res = checks.run_checks(ctx, cat)
    finally:
        link.close()
    wrong = [f"held back: {text}" for text in ctx.held]
    wrong += [f"{cid}: {r.summary}" for cid, r in res.items() if "script failed" in r.summary]
    if not ctx.state.get("connected"):
        wrong.append("the run did not connect")
    if ctx.state.get("link_failed"):
        wrong.append(f"the run was stopped: {ctx.state['link_failed']}")
    if not isinstance(ctx.state.get("info"), dict) or not taken(ctx):
        wrong.append("the controller, as the run read it, still reports what this case takes away")
    if len(res) < len([c for c in cat["checks"] if c["built"] and c["id"] != "hardware-record"]):
        wrong.append("not every built check has a result")
    counts: dict[str, int] = {}
    for r in res.values():
        counts[r.status] = counts.get(r.status, 0) + 1
    print(f"  {'ok  ' if not wrong else 'WRONG'}  {label:28} {time.monotonic() - t0:5.1f} s  {counts}", flush=True)
    for text in wrong:
        print(f"        {text}")
    return not wrong


def main() -> int:
    cat = checks.load_catalog()

    def nothing(frame: bytes, reply: bytearray) -> None:
        pass

    def without_capability(mask: int):
        def fn(frame: bytes, reply: bytearray) -> None:
            if frame[0] == 0xC2:  # controller info. The reply: [echo, status, version, capabilities, ...]
                reply[3] &= ~mask

        return fn

    def without_flag(mask: int):
        def fn(frame: bytes, reply: bytearray) -> None:
            if frame[0] == 0xCB:  # firmware version. The reply: [echo, status, version, rows, cols, flags, ...]
                reply[5] &= ~mask

        return fn

    def record_version_1(frame: bytes, reply: bytearray) -> None:
        if frame[0] == 0xCB:
            reply[2] = 1

    ok = True
    print("== one thing taken away at a time: is a command ever held back?")
    def info(ctx) -> dict:
        return ctx.state.get("info") or {}

    def fw(ctx) -> dict:
        return ctx.state.get("fw") or {}

    whole = run(cat, "nothing taken away", nothing, lambda ctx: info(ctx).get("feature_bits") == ALL_FEATURES and info(ctx).get("capability", 0) & 0xE0 == 0xE0 and fw(ctx).get("flags", 0) & 0xA8 == 0xA8 and fw(ctx).get("ver") == 2, ALL_FEATURES)
    if not whole:
        # every case below takes one thing from this controller: when it does not report
        # everything to begin with, taking a thing away proves nothing
        print("\nThe simulated controller does not report everything, or a whole run on it fails: the scan proves nothing.")
        return 1
    for bit in range(20):
        ok &= run(cat, f"without feature bit {bit}", nothing, lambda ctx, bit=bit: info(ctx).get("feature_bits") == ALL_FEATURES & ~(1 << bit), ALL_FEATURES & ~(1 << bit))
    for mask, name in ((0x20, "IO_EXT"), (0x40, "AI_CAL"), (0x80, "HEALTH")):
        ok &= run(cat, f"without capability {name}", without_capability(mask), lambda ctx, mask=mask: not info(ctx).get("capability", 0xFF) & mask)
    for mask, name in ((0x08, "CRASH_REPORT"), (0x20, "SD_FAST_PATH"), (0x80, "DIO34")):
        # without the HEALTH capability the firmware version record is not read at all, so "no record" counts as taken away
        ok &= run(cat, f"without firmware flag {name}", without_flag(mask), lambda ctx, mask=mask: not fw(ctx).get("flags", 0) & mask)
    ok &= run(cat, "firmware record version 1", record_version_1, lambda ctx: fw(ctx).get("ver") == 1)
    print("\nnothing was held back" if ok else "\nA check reached a command that the controller did not report, or a run was not whole: see WRONG above.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
