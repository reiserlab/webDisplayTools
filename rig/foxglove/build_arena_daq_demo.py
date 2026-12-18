#!/usr/bin/env python3
"""Build rig/foxglove/arena-daq-demo.json: the G6 controller as a DAQ (guide: ARENA-DAQ-DEMO.md).

The Studio reads the controller's Analog In and its processor load over USB; with the rig bridge
connected it streams them, and nodes/daq_viz_node.py turns them into the `/viz/daq/*` topics.

Tab "Demo" (the lab's arena-display extension only: "Arena Scope", "Arena Text", "Arena Dial"):
  top     two texts: the Analog In stream (LIVE 10 Hz) and what the controller is doing
          (DISPLAYING / IDLE)
  middle  the scope: Analog In 1 (green) and Analog In 2 (blue), volts, the last 10 s
  bottom  three dials (processor busy %, main loop rate, Analog In readings per second) and a
          second scope: the busy time split into input, commands, display and background
          (the fifth part, output, is on the "Foxglove plots" tab)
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
C[SCOPE + "!ai"] = scope("Analog In (V): input 1 green, input 2 blue", [f"{NS}/analog_in_1_v", f"{NS}/analog_in_2_v"],
                         ["Analog In 1", "Analog In 2"], [AI1, AI2], "V", 10, decimals=3)
C[DIAL + "!busy"] = dial("Processor busy", f"{NS}/load/busy_pct", "% busy", 0, 100, "#E69F00")
C[DIAL + "!loop"] = dial("Main loop rate", f"{NS}/load/loop_hz", "loops/s", 0, 600000, "#56B4E9", 0)
C[DIAL + "!rate"] = dial("Analog In readings", f"{NS}/analog_in_rate_hz", "readings/s", 0, 60, AI1)
C[SCOPE + "!parts"] = scope("Where the busy time goes (% of each second)", [f"{NS}/load/{k}_pct" for k, _ in PARTS],
                            [k for k, _ in PARTS], [c for _, c in PARTS], "%", 120, lo="0", decimals=1, gap=5)
texts = split("row", TEXT + "!stream", TEXT + "!activity", 50)
dials = split("row", DIAL + "!busy", split("row", DIAL + "!loop", DIAL + "!rate", 50), 33.3)
demo = split("column", texts, split("column", SCOPE + "!ai", split("row", dials, SCOPE + "!parts", 55), 55), 11)

# ---- tab 2: Foxglove's own plots ----
C["Plot!ai"] = plot("Analog In (V)", [series(f"{NS}/analog_in_1_v.data", "Analog In 1", AI1), series(f"{NS}/analog_in_2_v.data", "Analog In 2", AI2)],
                    followingViewWidth=20)
C["Plot!load"] = plot("Processor load (% of each second)",
                      [series(f"{NS}/load/busy_pct.data", "busy", "#E69F00"), series(f"{NS}/load/isr_pct.data", "interrupts", "#D55E00")]
                      + [series(f"{NS}/load/{k}_pct.data", k, c) for k, c in PARTS] + [series(f"{NS}/load/output_pct.data", "output", "#F0E442")],
                      followingViewWidth=120)
C["Plot!loop"] = plot("Main loop rate (loops/s)", [series(f"{NS}/load/loop_hz.data", "loops/s", "#56B4E9")], legend=False, followingViewWidth=120)
C["RawMessages!browser"] = {"foxglovePanelTitle": "What the Studio sends (/arena/browser)", "topicPath": "/arena/browser", "diffEnabled": False,
                            "diffMethod": "custom", "diffTopicPath": "", "showFullMessageForDiff": False}
native = split("column", "Plot!ai", split("column", "Plot!load", split("row", "Plot!loop", "RawMessages!browser", 50), 50), 45)

C["Tab!main"] = tab([("Demo", demo), ("Foxglove plots", native)])
layout = "Tab!main"
doc = {"configById": C, "globalVariables": {}, "userNodes": {}, "playbackConfig": {"speed": 1}, "layout": layout}

used = set(ids(layout))
for t in C["Tab!main"]["tabs"]:
    used |= set(ids(t["layout"]))
assert used == set(C), used ^ set(C)
json.dump(doc, open(sys.argv[1], "w"), indent=2)
print(len(C), "panel configs ->", sys.argv[1])
