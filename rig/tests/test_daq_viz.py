#!/usr/bin/env python3
"""test_daq_viz.py — nodes/daq_viz_core.py, the rows → plottable values conversion (no ROS).

    pixi run test-daq-viz        (or: python rig/tests/test_daq_viz.py with any Python ≥ 3.10)
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nodes"))
import daq_viz_core as C  # noqa: E402

failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def env(obj) -> str:
    """The gateway's /arena/browser envelope around one Studio message."""
    return json.dumps({"rx_ms": 1, "raw": obj if isinstance(obj, str) else json.dumps(obj)})


def rows(*r, kind="live") -> str:
    return env({"type": kind, "rows": list(r)})


CL = ["cl", 1766000000000, 250, 30, 5, 40, 180, 20, 5, 41000, 1000, 77, 0]

# ---- parsing ----
check("ai row → volts", C.ai_values(["ai", 1, 2500, -1250, 3]) == (2.5, -1.25))
check("ai row: short / non-numeric / bool / NaN / out of range → None",
      all(C.ai_values(r) is None for r in (["ai", 1, 2500], ["ai", 1, "x", 0], ["ai", 1, True, 0], ["ai", 1, float("nan"), 0], ["ai", 1, 99999, 0])))
lv = C.load_values(CL)
check("cl row → percent + loop rate", lv == ([25.0, 3.0, 0.5, 4.0, 18.0, 2.0, 0.5], 41000.0), str(lv))
check("cl sections sum to busy", math.isclose(sum(lv[0][2:]), lv[0][0]))
check("cl row: short / out of range → None", C.load_values(CL[:9]) is None and C.load_values(["cl", 1, 1200, 0, 0, 0, 0, 0, 0, 5]) is None)
check("rows_of: not JSON, no raw, other type, rows not a list → []",
      C.rows_of("nope") == [] and C.rows_of("{}") == [] and C.rows_of(env({"type": "log", "event": "x"})) == []
      and C.rows_of(env({"type": "rows", "rows": 5})) == [] and C.rows_of(env("not json")) == [] and C.rows_of("[1]") == [])
check("rows_of drops non-row items", C.rows_of(rows(["ai", 1, 2, 3], 5, [], [7, 1], "x")) == [["ai", 1, 2, 3]])

# ---- the stream ----
d = C.DaqViz()
out = d.on_browser(rows(["ai", 1, 1000, -2000, 3]), 10.0)
check("ai message → two volt topics", out == [(C.AI_TOPICS[0], 1.0), (C.AI_TOPICS[1], -2.0)], str(out))
out = dict(d.on_browser(rows(CL), 10.1))
check("cl message → 7 percent topics + loop rate", len(out) == 8 and out[C.NS + "/load/busy_pct"] == 25.0
      and out[C.NS + "/load/display_pct"] == 18.0 and out[C.LOOP_TOPIC] == 41000.0, str(out))
check("every published topic is declared", set(out) <= set(C.FLOAT_TOPICS))
out = d.on_browser(rows(["cc", 1, 2, 3], ["cf", 1, 2, 3, 4, 5, 6, 7], ["a", 1, 2], ["q", 1, "env", "sht4x", {"temp_c": 21}]), 10.2)
check("other streams are ignored", out == [] and d.counts["bad"] == 0)
out = d.on_browser(rows(["ai", 1, "x", 0], ["ai", 2, 500, 500, 0]), 10.3)
check("a bad row is counted and skipped, the good one in the same message is used", len(out) == 2 and d.counts == {"ai": 2, "cl": 1, "bad": 1}, str(d.counts))
check("garbage never raises", d.on_browser("\x00garbage", 10.4) == [] and d.on_browser(env({"type": "rows"}), 10.4) == [])

# ---- rate and status ----
d = C.DaqViz(stale_s=2.0)
t = dict(d.tick(0.0))
check("before any data: NO DATA twice, rate 0", t[C.STATUS_TOPIC] == "NO DATA" and t[C.ACTIVITY_TOPIC] == "NO DATA" and t[C.AI_RATE_TOPIC] == 0.0)
for i in range(31):   # 10 Hz for 3 s
    d.on_browser(rows(["ai", 1766000000000 + 100 * i, 100 * i, 0, 0]), 100.0 + i * 0.1)
t = dict(d.tick(103.05))
check("10 Hz stream → rate 10, LIVE 10 Hz", abs(t[C.AI_RATE_TOPIC] - 10.0) < 0.01 and t[C.STATUS_TOPIC] == "LIVE 10 Hz", str(t))
t = dict(d.tick(105.5))
check("silence > stale_s → NO DATA, rate 0", t[C.STATUS_TOPIC] == "NO DATA" and t[C.AI_RATE_TOPIC] == 0.0, str(t))
# the rate is from the Studio's time of each reading, not from when the messages arrive
b = C.DaqViz()
b.on_browser(rows(*[["ai", 5000 + 100 * i, 0, 0, 0] for i in range(11)]), 50.0)          # 11 readings in ONE message
check("a batch of 10 Hz readings still reads 10 Hz", abs(dict(b.tick(50.1))[C.AI_RATE_TOPIC] - 10.0) < 0.01)
b = C.DaqViz()
for i in range(11):
    b.on_browser(rows(["ai", 5000 + 100 * i, 0, 0, 0]), 60.0 + i * 0.001)                   # delivered 1 ms apart
check("a burst of delayed 10 Hz readings still reads 10 Hz", abs(dict(b.tick(60.1))[C.AI_RATE_TOPIC] - 10.0) < 0.01)
b.on_browser(rows(["ai", 1000, 0, 0, 0]), 60.2)                                             # the source clock went back
check("a source clock that goes back restarts the rate, no negative or huge value", dict(b.tick(60.3))[C.AI_RATE_TOPIC] == 0.0)

# both message types carry rows; anything else does not
check("a `rows` message (a recorded run's load) is read too", len(C.DaqViz().on_browser(rows(CL, kind="rows"), 1.0)) == 8)
check("another message type with rows is ignored", C.DaqViz().on_browser(rows(CL, kind="log"), 1.0) == [])
huge = list(CL)
huge[9] = 10 ** 400
check("a loop count no uint32 can hold is refused, not an OverflowError", C.load_values(huge) is None and C.DaqViz().on_browser(rows(huge), 1.0) == [])

d.on_browser(rows(CL), 200.0)
check("display share 18 % → DISPLAYING", dict(d.tick(200.5))[C.ACTIVITY_TOPIC] == "DISPLAYING")
idle = list(CL)
idle[6] = 2   # display 0.2 %
d.on_browser(rows(idle), 201.0)
check("display share 0.2 % → IDLE", dict(d.tick(201.5))[C.ACTIVITY_TOPIC] == "IDLE")
check("load silent > 4 s → NO DATA", dict(d.tick(206.0))[C.ACTIVITY_TOPIC] == "NO DATA")
# the controller's own flag wins over the guess from the load
a = C.DaqViz()
a.on_browser(rows(idle, ["act", 1, 1]), 300.0)
check("act 1 with a display share of 0.2 % → DISPLAYING", dict(a.tick(300.5))[C.ACTIVITY_TOPIC] == "DISPLAYING")
a.on_browser(rows(CL, ["act", 2, 0]), 301.0)
check("act 0 with a display share of 18 % → IDLE", dict(a.tick(301.5))[C.ACTIVITY_TOPIC] == "IDLE")
a.on_browser(rows(CL), 310.0)
check("flag silent > 4 s, load still arriving → back to the load's guess", dict(a.tick(310.5))[C.ACTIVITY_TOPIC] == "DISPLAYING")
a.on_browser(rows(["act", 3, 7], ["act", 4, True], ["act"]), 311.0)
check("a bad act row is counted, not used", a.counts["bad"] == 3 and dict(a.tick(311.5))[C.ACTIVITY_TOPIC] == "DISPLAYING")
check("tick topics are declared", set(dict(d.tick(0)).keys()) <= set(C.FLOAT_TOPICS) | set(C.TEXT_TOPICS))

# ---- the Studio's own row builder (js/studio-load.js) against this parser, when Node is on PATH ----
import shutil  # noqa: E402
import subprocess  # noqa: E402

node = shutil.which("node")
if node:
    js = ("const LD=require(process.argv[1]);"
          "const s={busy:250,busyMax:300,isr:30,sections:[5,40,180,20,5],loops:41000,windowMs:1000,windows:77,dropped:0};"
          "console.log(JSON.stringify({row:LD.toRow(s,123),sections:LD.SECTIONS,cols:LD.ROW_SCHEMA.cols}))")
    r = subprocess.run([node, "-e", js, str(Path(__file__).resolve().parents[2] / "js" / "studio-load.js")], capture_output=True, text=True)
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    check("js toRow → load_values", C.load_values(got.get("row", [])) == ([25.0, 3.0, 0.5, 4.0, 18.0, 2.0, 0.5], 41000.0), r.stderr or str(got))
    check("js section order = the topic order", ["busy", "isr"] + got.get("sections", []) == [t.rsplit("/", 1)[1][:-4] for t in C.LOAD_PCT_TOPICS])
    check("js column 9 is loops per second", got.get("cols", [None] * 9)[8] == "loops_per_s")
else:
    print("SKIP  js toRow cross-check (no node on PATH)")

print("\n%s" % ("ALL PASS" if not failures else f"{failures} FAILED"))
sys.exit(1 if failures else 0)
