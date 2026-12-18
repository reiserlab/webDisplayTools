#!/usr/bin/env python3
"""Build rig/foxglove/arena-daq-demo.json: the G6 controller as a DAQ (guide: ARENA-DAQ-DEMO.md).

The Studio reads the controller's Analog In and its processor load over USB; with the rig bridge
connected it streams them, and nodes/daq_viz_node.py turns them into the `/viz/daq/*` topics.

Tab "Demo" (the lab's arena-display extension only: "Arena Scope", "Arena Text", "Arena Dial"):
  top     four texts: the Analog In stream (LIVE 10 Hz), what the controller is doing
          (DISPLAYING / IDLE), the panel temperature range, the controller's uptime
  scope   Analog In 1 (green), Analog In 2 (blue) and the confirmed Analog Out level (orange),
          volts, the last 10 s
  dials   processor busy %, main loop rate, slowest loop pass, display frames per second,
          Analog In readings per second
  bottom  the busy time split into input, commands, display and background (the fifth part,
          output, is on the "Foxglove plots" tab); the panel temperatures over 5 minutes;
          two texts: Analog In readings streamed (live only), and the run log
          (LOGGING 1,234 rows sent / NOT LOGGING)
  last    this PC: processor (% of all cores), memory, network
Tab "Foxglove plots": the same signals in Foxglove's own Plot panels. On the live rig these
stayed empty on 2026-12-08 (their time range froze), so the demo tab does not depend on them.

    python rig/foxglove/build_arena_daq_demo.py rig/foxglove/arena-daq-demo.json
"""
import json
import sys

def series(path, label, color, **kw):
    return {"value": path, "enabled": True, "timestampMethod": "receiveTime", "label": label, "color": color, **kw}


def plot(title, paths, legend=True, **kw):
    return {"foxglovePanelTitle": title, "paths": paths, "showXAxisLabels": True, "showYAxisLabels": True,
            "showLegend": legend, "legendDisplay": "floating", "showPlotValuesInLegend": False,
            "isSynced": True, "xAxisVal": "timestamp", "followingViewWidth": 60, **kw}


def split(direction, first, second, pct):
    return {"direction": direction, "first": first, "second": second, "splitPercentage": pct}


def tab(tabs):
    return {"activeTabIdx": 0, "tabs": [{"title": t, "layout": l} for t, l in tabs]}


def ids(node):
    if isinstance(node, str):
        yield node
    else:
        yield from ids(node["first"])
        yield from ids(node["second"])


NS = "/viz/daq"
AI1, AI2 = "#00e676", "#4fa8ff"                      # the Studio's Analog In trace colors
PARTS = [("input", "#56B4E9"), ("commands", "#E69F00"), ("display", "#009E73"), ("background", "#CC79A7")]   # Okabe-Ito
SCOPE, TEXT, DIAL = "arena-display.Arena Scope", "arena-display.Arena Text", "arena-display.Arena Dial"

C = {}


def scope(title, topics, labels, colors, unit, window, lo="", hi="", decimals=2, gap=1.5):
    return {"foxglovePanelTitle": title, "topics": ",".join(topics), "labels": ",".join(labels), "colors": ",".join(colors),
            "unit": unit, "windowSec": window, "min": lo, "max": hi, "decimals": decimals, "staleSec": 3, "gapSec": gap}


def text(title, topic, good="", bad="", stale=3):
    return {"foxglovePanelTitle": title, "topic": topic, "label": "", "good": good, "bad": bad, "staleSec": stale}


def dial(title, topic, unit, lo, hi, color, decimals=1):
    return {"foxglovePanelTitle": title, "topic": topic, "label": "", "unit": unit, "min": lo, "max": hi,
            "decimals": decimals, "color": color, "historySec": 120, "staleSec": 4}


# ---- tab 1: the demo ----
C[TEXT + "!stream"] = text("Analog In stream", f"{NS}/status", good="LIVE", bad="NO")
C[TEXT + "!activity"] = text("Controller", f"{NS}/activity", good="DISPLAYING", bad="NO", stale=4)
C[SCOPE + "!ai"] = scope("Analog In (V): input 1 green, input 2 blue. Analog Out orange (loopback: Out to In 2)",
                         [f"{NS}/analog_in_1_v", f"{NS}/analog_in_2_v", f"{NS}/analog_out_v"],
                         ["Analog In 1", "Analog In 2", "Analog Out"], [AI1, AI2, "#E69F00"], "V", 10, decimals=3, gap=2.5)
C[DIAL + "!busy"] = dial("Processor busy", f"{NS}/load/busy_pct", "% busy", 0, 100, "#E69F00")
C[DIAL + "!loop"] = dial("Main loop rate", f"{NS}/load/loop_hz", "loops/s", 0, 600000, "#56B4E9", 0)
C[DIAL + "!rate"] = dial("Analog In readings", f"{NS}/analog_in_rate_hz", "readings/s", 0, 60, AI1)
C[SCOPE + "!parts"] = scope("Where the busy time goes (% of each second)", [f"{NS}/load/{k}_pct" for k, _ in PARTS],
                            [k for k, _ in PARTS], [c for _, c in PARTS], "%", 120, lo="0", decimals=1, gap=5)
C[TEXT + "!rec"] = text("Run log: rows the Studio sent", f"{NS}/logging", good="LOGGING", bad="NO DATA", stale=4)
C[TEXT + "!streamed"] = text("Analog In readings streamed (live only, not logged)", f"{NS}/streamed", stale=4)
C[TEXT + "!temp"] = text("Panel temperature range", f"{NS}/panels/temp", bad="NO", stale=4)
C[TEXT + "!up"] = text("Controller uptime", f"{NS}/controller/text", good="UP", bad="NO", stale=4)
C[DIAL + "!frames"] = dial("Display frames", f"{NS}/controller/frames_per_s", "frames/s", 0, 1000, "#009E73", 0)
C[DIAL + "!loopmax"] = dial("Slowest loop pass (last second)", f"{NS}/controller/loop_max_ms", "ms", 0, 5, "#D55E00", 2)
# this PC, from the rig's host monitor (/rig/host → /viz/host/*, daq_viz_node.py)
C[DIAL + "!cpu"] = dial("Mac processor", "/viz/host/cpu_pct", "% of all cores", 0, 100, "#E69F00")
C[DIAL + "!mem"] = dial("Mac memory", "/viz/host/mem_pct", "% used", 0, 100, "#009E73")
C[DIAL + "!net"] = dial("Mac network", "/viz/host/net_mb_s", "MB/s", 0, 10, "#CC79A7", 2)
C[SCOPE + "!temp"] = scope("Panel temperature (°C): coolest, mean, warmest", [f"{NS}/panels/temp_{k}_c" for k in ("min", "mean", "max")],
                           ["coolest", "mean", "warmest"], ["#56B4E9", "#e6edf3", "#D55E00"], "°C", 300, decimals=1, gap=5)


def row(*panels):
    """Panels side by side, equal widths."""
    return panels[0] if len(panels) == 1 else split("row", panels[0], row(*panels[1:]), 100.0 / len(panels))


texts = row(TEXT + "!stream", TEXT + "!activity", TEXT + "!temp", TEXT + "!up")
dials = row(DIAL + "!busy", DIAL + "!loop", DIAL + "!loopmax", DIAL + "!frames", DIAL + "!rate")
bottom = row(SCOPE + "!parts", SCOPE + "!temp", split("column", TEXT + "!streamed", TEXT + "!rec", 50))
pc = row(DIAL + "!cpu", DIAL + "!mem", DIAL + "!net")
controller = split("column", dials, bottom, 45)
demo = split("column", texts, split("column", SCOPE + "!ai", split("column", controller, pc, 72), 36), 9)

# ---- tab 2: Foxglove's own plots ----
C["Plot!ai"] = plot("Analog In (V)", [series(f"{NS}/analog_in_1_v.data", "Analog In 1", AI1), series(f"{NS}/analog_in_2_v.data", "Analog In 2", AI2),
                                     series(f"{NS}/analog_out_v.data", "Analog Out", "#E69F00")],
                    followingViewWidth=20)
C["Plot!load"] = plot("Processor load (% of each second)",
                      [series(f"{NS}/load/busy_pct.data", "busy", "#E69F00"), series(f"{NS}/load/isr_pct.data", "interrupts", "#D55E00")]
                      + [series(f"{NS}/load/{k}_pct.data", k, c) for k, c in PARTS] + [series(f"{NS}/load/output_pct.data", "output", "#F0E442")],
                      followingViewWidth=120)
C["Plot!loop"] = plot("Main loop rate (loops/s)", [series(f"{NS}/load/loop_hz.data", "loops/s", "#56B4E9")], legend=False, followingViewWidth=120)
C["RawMessages!browser"] = {"foxglovePanelTitle": "What the Studio sends (/arena/browser)", "topicPath": "/arena/browser", "diffEnabled": False,
                            "diffMethod": "custom", "diffTopicPath": "", "showFullMessageForDiff": False}
C["Plot!temp"] = plot("Panel temperature (°C)", [series(f"{NS}/panels/temp_{k}_c.data", l, c) for k, l, c in
                                                 (("min", "coolest", "#56B4E9"), ("mean", "mean", "#e6edf3"), ("max", "warmest", "#D55E00"))],
                      followingViewWidth=300)
C["Plot!ctl"] = plot("Display frames per second, slowest loop pass (ms)",
                     [series(f"{NS}/controller/frames_per_s.data", "frames/s", "#009E73"), series(f"{NS}/controller/loop_max_ms.data", "slowest loop (ms)", "#D55E00")],
                     followingViewWidth=120)
native = split("column", "Plot!ai", split("column", "Plot!load", split("column", split("row", "Plot!loop", "Plot!ctl", 50), split("row", "Plot!temp", "RawMessages!browser", 50), 50), 40), 30)

C["Tab!main"] = tab([("Demo", demo), ("Foxglove plots", native)])
layout = "Tab!main"
doc = {"configById": C, "globalVariables": {}, "userNodes": {}, "playbackConfig": {"speed": 1}, "layout": layout}

used = set(ids(layout))
for t in C["Tab!main"]["tabs"]:
    used |= set(ids(t["layout"]))
assert used == set(C), used ^ set(C)
json.dump(doc, open(sys.argv[1], "w"), indent=2)
print(len(C), "panel configs ->", sys.argv[1])
