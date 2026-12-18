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

# ---- logging: tagged rows of `rows` messages while the gateway has acknowledged a log for the Studio ----
r = C.DaqViz()
t = dict(r.tick(1.0))
check("before any rec row: NO DATA, 0 rows", t[C.REC_TOPIC] == "NO DATA" and t[C.REC_ROWS_TOPIC] == 0.0)
ROW3 = (CL, [5, 1, 2, 3, 4, 5, 6], ["cs", 1, 2, 3, 4, 5, 6])   # two tagged rows and one untagged
r.on_browser(rows(*ROW3, kind="rows"), 399.0)
r.on_browser(rows(["rec", 1, 0, ""]), 400.0)
check("rec 0 → NOT LOGGING; rows seen with no log are not counted", dict(r.tick(400.1))[C.REC_TOPIC] == "NOT LOGGING")
r.on_browser(rows(["ai", 1, 100, 200, 3], ["ai", 2, 100, 200, 3]), 400.2)
t = dict(r.tick(400.3))
check("live Analog In readings are streamed, never counted as logged",
      t[C.AI_COUNT_TOPIC] == 2.0 and t[C.AI_COUNT_TEXT_TOPIC] == "2 readings" and t[C.REC_ROWS_TOPIC] == 0.0, str(t))
r.on_browser(rows(["rec", 2, 1, "a.mcap"]), 401.0)
for i in range(3):
    r.on_browser(rows(*ROW3, kind="rows"), 401.1 + i)
t = dict(r.tick(403.5))
check("three `rows` messages, two tagged rows each → LOGGING 6 rows sent", t[C.REC_TOPIC] == "LOGGING 6 rows sent" and t[C.REC_ROWS_TOPIC] == 6.0, str(t))
r.on_browser(rows(["rec", 3, 1, "a.mcap"]), 403.6)
check("the same file again keeps the count", dict(r.tick(403.7))[C.REC_ROWS_TOPIC] == 6.0)
r._rec_rows = 1234
check("thousands separator", dict(r.tick(403.8))[C.REC_TOPIC] == "LOGGING 1,234 rows sent")
r.on_browser(rows(["rec", 4, 1, "b.mcap"]), 404.0)
r.on_browser(rows(CL, kind="rows"), 404.1)
check("another file with no rec 0 between (a run starts while the Console logs) starts from zero",
      dict(r.tick(404.2))[C.REC_TOPIC] == "LOGGING 1 rows sent")
r.on_browser(rows(["rec", 5, 0, ""]), 405.0)
r.on_browser(rows(["rec", 6, 1, "b.mcap"]), 406.0)
check("off and on again starts from zero", dict(r.tick(406.1))[C.REC_TOPIC] == "LOGGING 0 rows sent")
r.on_browser(rows(CL, kind="rows"), 406.2)
check("rec silent > 4 s → NO DATA", dict(r.tick(411.0))[C.REC_TOPIC] == "NO DATA")
r.on_browser(rows(["rec", 7, 1, "b.mcap"]), 412.0)
check("after the silence the old count does not come back", dict(r.tick(412.1))[C.REC_ROWS_TOPIC] == 0.0)
bad0 = r.counts["bad"]
r.on_browser(rows(["rec", 5, True], ["rec", 5], ["rec", 5, 2]), 412.2)
check("bad rec rows are counted, not used", r.counts["bad"] == bad0 + 3 and dict(r.tick(412.3))[C.REC_TOPIC] == "LOGGING 0 rows sent")
check("an ai row with an absurd time is used, not an OverflowError",
      len(C.DaqViz().on_browser(rows(["ai", 10**400, 100, 200, 3]), 1.0)) == 2)

# ---- controller numbers (hl) ----
check("hl row → values", C.health_values(["hl", 1, 5000, 210, 100, 7, 3]) == (5000, 210, 100, 7, 3))
check("hl row: short / negative / fraction / bool / too big → None",
      all(C.health_values(x) is None for x in (["hl", 1, 5, 2, 1, 1], ["hl", 1, -1, 2, 1, 1, 0], ["hl", 1, 1.5, 2, 1, 1, 0],
                                                ["hl", 1, True, 2, 1, 1, 0], ["hl", 1, 2**32, 2, 1, 1, 0])))
h = C.DaqViz()
out = dict(h.on_browser(rows(["hl", 10_000, 60_000, 250, 1000, 40, 12]), 500.0))
check("first hl: uptime, slowest loop, frame index; no rate yet",
      out == {C.UPTIME_TOPIC: 60.0, C.LOOP_MAX_TOPIC: 0.25, C.FRAME_INDEX_TOPIC: 12.0}, str(out))
out = dict(h.on_browser(rows(["hl", 11_000, 61_000, 250, 1500, 90, 13]), 501.0))
check("second hl 1 s later: 500 frames/s, 50 SD reads/s", out[C.FRAMES_TOPIC] == 500.0 and out[C.SD_READS_TOPIC] == 50.0, str(out))
check("controller text: UP 1 min 1 s", dict(h.tick(501.1))[C.CONTROLLER_TOPIC] == "UP 1 min 1 s")
out = dict(h.on_browser(rows(["hl", 12_000, 500, 250, 3, 0, 0]), 502.0))
check("a reset (uptime and counters went back) gives no rate", C.FRAMES_TOPIC not in out and C.SD_READS_TOPIC not in out)
out = dict(h.on_browser(rows(["hl", 30_000, 18_500, 250, 9000, 0, 0]), 520.0))
check("readings 18 s apart give no rate", C.FRAMES_TOPIC not in out)
check("two readings 50 ms apart on the controller's clock give no rate",
      C.FRAMES_TOPIC not in dict(h.on_browser(rows(["hl", 30_050, 18_550, 250, 9050, 0, 0]), 520.1)))
check("hl silent > 4 s → NO DATA, and the next row gives no rate",
      dict(h.tick(530.0))[C.CONTROLLER_TOPIC] == "NO DATA" and C.FRAMES_TOPIC not in dict(h.on_browser(rows(["hl", 31_000, 19_500, 250, 9100, 0, 0]), 531.0)))
check("uptime words", [C.format_uptime(x) for x in (5, 61, 3600 + 13 * 60, 2 * 86400 + 3 * 3600)] == ["5 s", "1 min 1 s", "1 h 13 min", "2 d 3 h"])

# ---- panel temperatures (pt) ----
check("pt row → values", C.panel_temp_values(["pt", 1, 31.2, 36.8, 34, 18, 20]) == (31.2, 36.8, 34.0, 18, 20))
check("pt row, no panel reported", C.panel_temp_values(["pt", 1, None, None, None, 0, 20]) == (None, None, None, 0, 20))
check("pt row: min > max / mean outside / reporting > panels / null with a count / a value with no count / absurd → None",
      all(C.panel_temp_values(x) is None for x in (["pt", 1, 40, 30, 35, 2, 20], ["pt", 1, 30, 40, 45, 2, 20], ["pt", 1, 30, 40, 35, 21, 20],
                                                   ["pt", 1, None, None, None, 2, 20], ["pt", 1, 30, None, None, 0, 20],
                                                   ["pt", 1, 30, 900, 35, 2, 20], ["pt", 1, 30, 40, 35, 2])))
p = C.DaqViz()
check("before any pt row: NO DATA", dict(p.tick(1.0))[C.PT_TEXT_TOPIC] == "NO DATA")
out = dict(p.on_browser(rows(["pt", 1, 31.2, 36.8, 34, 18, 20]), 600.0))
check("pt → min, max, mean, reporting", out == {C.PT_TOPICS[0]: 31.2, C.PT_TOPICS[1]: 36.8, C.PT_TOPICS[2]: 34.0, C.PT_COUNT_TOPIC: 18.0}, str(out))
check("panel text", dict(p.tick(600.5))[C.PT_TEXT_TOPIC] == "31.2 to 36.8 °C (18 panels)")
out = dict(p.on_browser(rows(["pt", 2, None, None, None, 0, 20]), 601.0))
check("no reports: count 0 only, text says so", out == {C.PT_COUNT_TOPIC: 0.0} and dict(p.tick(601.5))[C.PT_TEXT_TOPIC] == "NO PANEL REPORTS", str(out))
check("pt silent > 5 s → NO DATA", dict(p.tick(607.0))[C.PT_TEXT_TOPIC] == "NO DATA")
check("every topic of every row kind is declared",
      set(dict(h.on_browser(rows(["hl", 40_000, 20_500, 250, 9200, 5, 1]), 532.0))) | set(dict(p.tick(0))) <= set(C.FLOAT_TOPICS) | set(C.TEXT_TOPICS))

# ---- Analog Out (the loopback) ----
a = C.DaqViz()
check("ao row → volts", a.on_browser(rows(["ao", 1, 2500]), 1.0) == [(C.AO_TOPIC, 2.5)] and C.AO_TOPIC in C.FLOAT_TOPICS)
check("ao row: short / negative / too high / text → counted, not used",
      a.on_browser(rows(["ao", 1], ["ao", 1, -5], ["ao", 1, 20000], ["ao", 1, "x"]), 1.1) == [] and a.counts["bad"] == 4)

# ---- the PC's load (/rig/host) ----
HOST = {"cpu_busy_cores_mean": 2.0, "core_busy_mean": [0.5] * 8, "mem_used_mb": 8000, "mem_total_mb": 32000,
        "nets": [{"rx_mb_per_s": 0.5, "tx_mb_per_s": 0.25}, {"rx_mb_per_s": None}], "disks": [{"read_mb_per_s": 1, "write_mb_per_s": 2}]}
hv = dict(C.host_values(json.dumps(HOST)))
check("host sample → CPU 25 % of all cores, memory 25 %, network 0.75 MB/s, disk 3 MB/s",
      hv == {"/viz/host/cpu_pct": 25.0, "/viz/host/mem_pct": 25.0, "/viz/host/net_mb_s": 0.75, "/viz/host/disk_mb_s": 3.0}, str(hv))
check("a NaN rate (not measured) counts as 0, a NaN CPU value is left out",
      dict(C.host_sample_values(dict(HOST, cpu_busy_cores_mean=float("nan"), nets=[{"rx_mb_per_s": float("nan"), "tx_mb_per_s": 1}]))) ==
      {"/viz/host/mem_pct": 25.0, "/viz/host/net_mb_s": 1.0, "/viz/host/disk_mb_s": 3.0})
check("host topics are declared", set(hv) <= set(C.FLOAT_TOPICS))
check("host sample: garbage / a missing key / zero memory / a list → []",
      all(C.host_values(x) == [] for x in ("x", json.dumps({"cpu_busy_cores_mean": 1}), json.dumps(dict(HOST, mem_total_mb=0)), "[1]")))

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
