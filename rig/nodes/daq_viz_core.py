"""daq_viz_core.py — the controller-as-a-DAQ rows the Studio streams, turned into plottable values.

NO ROS imports: daq_viz_node.py publishes what this returns, and tests/test_daq_viz.py runs it
offline. The input is the text of one `/arena/browser` message, the gateway's envelope
`{"rx_ms": …, "raw": "<the Studio's message>"}`. Two message types carry rows: `live` (dashboard
rows the gateway never records, FicTracBridgeClient.sendLive) and `rows` (run-log rows, so the
load of a recorded run shows too). Of their rows these tags matter:

  ["ai", epoch_ms, analog_in_1_mV, analog_in_2_mV, flags]
      one reading of the Studio's Analog In tool (GET_ANALOG_IN, calibrated when the board is)
  ["cl", epoch_ms, busy, isr, input, commands, display, background, output,
         loops_per_s, window_ms, windows, windows_dropped]
      controller load, one row per completed ~1 s window (js/studio-load.js ROW_SCHEMA);
      the first seven values are thousandths of the window
  ["act", epoch_ms, 0|1]
      the controller's own "display running" flag (GET_HEALTH), once a second

  ["ao", epoch_ms, analog_out_mV]
      the Analog Out level the controller confirmed to the Studio's I/O tool (GET_AO_VOLTAGE)
  ["hl", epoch_ms, uptime_ms, loop_max_1s_us, frames_sent, sd_reads, frame_index]
      more of the same GET_HEALTH reply: uptime, the slowest loop pass of the last second,
      the display-frame and SD-read counters since boot, the frame being shown
  ["pt", epoch_ms, min_c, max_c, mean_c, reporting, panels]
      the panels' temperatures (GET_PANEL_TAIL table, the Panels info tool): the range over
      the panels that reported in the last 3 s; the three values are null when none did
  ["rec", epoch_ms, 0|1, file]
      1 = the gateway acknowledged a run log for the Studio, and its file name

The log counter is "rows SENT": the tagged rows of the `rows` messages seen since that file was
acknowledged. It is what the Studio handed to the gateway, not the gateway's own count of what it
wrote (it can refuse a row, and its writer can fail). `live` rows are never written to a log: the
Analog In readings are counted as streamed only.

Every other row and message is ignored without an error, and a malformed one never raises.
"""

from __future__ import annotations

import json
import math
from collections import deque

NS = "/viz/daq"
AI_TOPICS = (f"{NS}/analog_in_1_v", f"{NS}/analog_in_2_v")
AO_TOPIC = f"{NS}/analog_out_v"                    # the confirmed Analog Out level, volts
AO_MAX_MV = 10000
AI_RATE_TOPIC = f"{NS}/analog_in_rate_hz"
# cl row columns 2..8, in row order (thousandths → percent)
LOAD_PCT_TOPICS = tuple(f"{NS}/load/{k}_pct" for k in ("busy", "isr", "input", "commands", "display", "background", "output"))
LOOP_TOPIC = f"{NS}/load/loop_hz"
STATUS_TOPIC = f"{NS}/status"      # "LIVE 10 Hz" | "NO DATA"   (Analog In stream)
ACTIVITY_TOPIC = f"{NS}/activity"  # "DISPLAYING" | "IDLE" | "NO DATA"   (the controller's flag; else the load's display share)
AI_COUNT_TOPIC = f"{NS}/analog_in_streamed"        # Analog In readings streamed since this node started (never logged)
AI_COUNT_TEXT_TOPIC = f"{NS}/streamed"             # "1,234 samples"
REC_ROWS_TOPIC = f"{NS}/log_rows_sent"             # tagged rows the Studio sent for the acknowledged run log (0 with none)
REC_TOPIC = f"{NS}/logging"                        # "1,234 rows written" | "NOT LOGGING" | "NO DATA" (the count is rows the Studio SENT for the log)
# hl row → controller numbers
UPTIME_TOPIC = f"{NS}/controller/uptime_s"
LOOP_MAX_TOPIC = f"{NS}/controller/loop_max_ms"    # slowest main-loop pass of the last second
FRAMES_TOPIC = f"{NS}/controller/frames_per_s"     # display frames sent to the panels, per second
SD_READS_TOPIC = f"{NS}/controller/sd_reads_per_s"
FRAME_INDEX_TOPIC = f"{NS}/controller/frame_index"
CONTROLLER_TOPIC = f"{NS}/controller/text"         # "UP 2 h 13 min" | "NO DATA"
# pt row → panel temperatures
PT_TOPICS = tuple(f"{NS}/panels/temp_{k}_c" for k in ("min", "max", "mean"))
PT_COUNT_TOPIC = f"{NS}/panels/reporting"          # panels that reported a temperature in the last 3 s
PT_TEXT_TOPIC = f"{NS}/panels/temp"                # "31.2 to 36.8 °C (18 panels)" | "NO PANEL REPORTS" | "NO DATA"
FLOAT_TOPICS = (AI_TOPICS + (AO_TOPIC, AI_RATE_TOPIC, AI_COUNT_TOPIC, REC_ROWS_TOPIC) + LOAD_PCT_TOPICS + (LOOP_TOPIC,)
                + (UPTIME_TOPIC, LOOP_MAX_TOPIC, FRAMES_TOPIC, SD_READS_TOPIC, FRAME_INDEX_TOPIC) + PT_TOPICS + (PT_COUNT_TOPIC,)
                + tuple(f"/viz/host/{k}" for k in ("cpu_pct", "mem_pct", "net_mb_s", "disk_mb_s")))
TEXT_TOPICS = (STATUS_TOPIC, ACTIVITY_TOPIC, AI_COUNT_TEXT_TOPIC, REC_TOPIC, CONTROLLER_TOPIC, PT_TEXT_TOPIC)

# The PC's load: the rig's host monitor publishes one JSON text on /rig/host, which a dial cannot read.
HOST_TOPIC_IN = "/rig/host"
HOST_KEYS = ("cpu_pct", "mem_pct", "net_mb_s", "disk_mb_s")
HOST_TOPICS = tuple(f"/viz/host/{k}" for k in HOST_KEYS)   # the names last week's demo used


def host_sample_values(h) -> list[tuple[str, float]]:
    """One host-monitor sample (its field names, as a dict) → [(topic, value)]: CPU as % of all
    cores, memory % used, network and disk MB/s. [] if it cannot be read; a value that is not
    finite (the monitor's NaN for "not measured") is left out or counted as 0 in a sum."""
    def f(v) -> float:
        v = float(v or 0)
        return v if math.isfinite(v) else 0.0
    try:
        cores = len(h.get("core_busy_mean") or []) or 1
        vals = (
            100.0 * float(h["cpu_busy_cores_mean"]) / cores,
            100.0 * float(h["mem_used_mb"]) / float(h["mem_total_mb"]),
            sum(f(n.get("rx_mb_per_s")) + f(n.get("tx_mb_per_s")) for n in h.get("nets") or []),
            sum(f(d.get("read_mb_per_s")) + f(d.get("write_mb_per_s")) for d in h.get("disks") or []),
        )
        return [(t, v) for t, v in zip(HOST_TOPICS, vals) if math.isfinite(v)]
    except (ValueError, TypeError, KeyError, ZeroDivisionError, AttributeError, OverflowError):
        return []


def host_values(text: str) -> list[tuple[str, float]]:
    """The JSON text form of a /rig/host sample → host_sample_values; [] if it is not JSON."""
    try:
        return host_sample_values(json.loads(text))
    except (ValueError, TypeError):
        return []


AI_MAX_MV = 15000  # ±10 V inputs; anything far outside is not a reading
LOOPS_MAX = 0xFFFFFFFF  # the controller's counter is a uint32


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


def message_of(envelope_text: str):
    """One /arena/browser message → (type, rows): "live" or "rows" and EVERY list row in it
    (behavior samples too), or (None, []) for anything else."""
    try:
        env = json.loads(envelope_text)
        raw = env.get("raw") if isinstance(env, dict) else None
        obj = json.loads(raw) if isinstance(raw, str) else None
    except (json.JSONDecodeError, TypeError, ValueError):
        return None, []
    if not isinstance(obj, dict) or obj.get("type") not in ("live", "rows") or not isinstance(obj.get("rows"), list):
        return None, []
    return obj["type"], [r for r in obj["rows"] if isinstance(r, list) and r]


def rows_of(envelope_text: str) -> list:
    """The tagged rows of one /arena/browser message, or [] (not a rows message, or not parseable)."""
    return [r for r in message_of(envelope_text)[1] if isinstance(r[0], str)]


def ai_values(row: list):
    """An "ai" row → (analog_in_1_V, analog_in_2_V), or None."""
    if len(row) < 4 or row[0] != "ai" or not (_num(row[2]) and _num(row[3])):
        return None
    if abs(row[2]) > AI_MAX_MV or abs(row[3]) > AI_MAX_MV:
        return None
    return row[2] / 1000.0, row[3] / 1000.0


def load_values(row: list):
    """A "cl" row → ([busy, isr, input, commands, display, background, output] in percent, loops per second), or None."""
    if len(row) < 10 or row[0] != "cl" or not all(_num(v) for v in row[2:10]):
        return None
    if any(v < 0 or v > 1000 for v in row[2:9]) or not 0 <= row[9] <= LOOPS_MAX:
        return None
    return [v / 10.0 for v in row[2:9]], float(row[9])


U32 = 0xFFFFFFFF
TEMP_RANGE_C = (-40.0, 150.0)


def _count(v) -> bool:
    return _num(v) and 0 <= v <= U32 and v == int(v)


def health_values(row: list):
    """An "hl" row → (uptime_ms, loop_max_1s_us, frames_sent, sd_reads, frame_index), or None."""
    if len(row) < 7 or row[0] != "hl" or not all(_count(v) for v in row[2:7]):
        return None
    return tuple(int(v) for v in row[2:7])


def panel_temp_values(row: list):
    """A "pt" row → (min_c, max_c, mean_c, reporting, panels); the temperatures are None when no
    panel reported. None for a malformed row (also min > mean, mean > max, reporting > panels)."""
    if len(row) < 7 or row[0] != "pt" or not (_count(row[5]) and _count(row[6])) or row[5] > row[6] or row[6] > 4096:
        return None
    t = row[2:5]
    if row[5] == 0:
        return (None, None, None, 0, int(row[6])) if all(v is None for v in t) else None
    if not all(_num(v) and TEMP_RANGE_C[0] <= v <= TEMP_RANGE_C[1] for v in t) or not t[0] <= t[2] <= t[1]:
        return None
    return float(t[0]), float(t[1]), float(t[2]), int(row[5]), int(row[6])


def format_uptime(s: float) -> str:
    s = int(s)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60} s"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return f"{s // 86400} d {s % 86400 // 3600} h"


class DaqViz:
    """State across messages: the measured Analog In rate, the counters and the status texts.

    `on_browser(text, now_s)` → [(topic, value)] to publish now; `tick(now_s)` → the status
    texts (call it about once a second). `now_s` is any monotonic clock in seconds.
    """

    def __init__(self, stale_s: float = 2.0, load_stale_s: float = 4.0, display_on_pct: float = 1.0, rate_window_s: float = 2.0):
        self.stale_s = stale_s
        self.load_stale_s = load_stale_s
        self.display_on_pct = display_on_pct
        self.rate_window_s = rate_window_s
        self._ai_times: deque[float] = deque()
        self._ai_seen: float | None = None
        self._load_seen: float | None = None
        self._display_pct: float | None = None
        self._act: bool | None = None       # the controller's own flag, when the Studio sends it
        self._act_seen: float | None = None
        self.counts = {"ai": 0, "cl": 0, "bad": 0}
        self.rate_gap_s = 5.0               # two hl rows further apart than this give no per-second rate
        self.pt_stale_s = 5.0               # the Studio reads the panel table once a second
        self._hl: tuple | None = None       # (uptime_ms, frames_sent, sd_reads) of the last hl row
        self._uptime_s: float | None = None
        self._hl_seen: float | None = None
        self._pt: tuple | None = None
        self._pt_seen: float | None = None
        self._rec: bool | None = None       # the gateway acknowledged a run log for the Studio
        self._rec_file: str | None = None   # that log's file name: a new name starts the count again
        self._rec_seen: float | None = None
        self._rec_rows = 0                  # tagged rows of `rows` messages since that file was first seen

    def ai_rate_hz(self) -> float:
        """Readings per second over the last `rate_window_s`, from the STUDIO's time of each reading
        (row[1]), so a batch or a delayed delivery does not change the number."""
        t = self._ai_times
        while t and t[-1] - t[0] > self.rate_window_s:
            t.popleft()
        if len(t) < 2 or t[-1] <= t[0]:
            return 0.0
        return (len(t) - 1) / (t[-1] - t[0])

    def on_browser(self, envelope_text: str, now_s: float) -> list[tuple[str, float]]:
        out: list[tuple[str, float]] = []
        kind, all_rows = message_of(envelope_text)
        if kind == "rows" and self._rec:     # what the Studio hands to the gateway for the open log
            self._rec_rows += sum(1 for r in all_rows if isinstance(r[0], str) and r[0])
        for row in all_rows:
            if not isinstance(row[0], str):
                continue
            if row[0] == "ai":
                v = ai_values(row)
                if v is None:
                    self.counts["bad"] += 1
                    continue
                self.counts["ai"] += 1
                self._ai_seen = now_s
                src_s = row[1] / 1000.0 if _num(row[1]) and abs(row[1]) < 1e15 else now_s
                if self._ai_times and src_s < self._ai_times[-1]:
                    self._ai_times.clear()   # the source clock went back (another Studio page)
                self._ai_times.append(src_s)
                out += [(AI_TOPICS[0], v[0]), (AI_TOPICS[1], v[1])]
            elif row[0] == "cl":
                v = load_values(row)
                if v is None:
                    self.counts["bad"] += 1
                    continue
                self.counts["cl"] += 1
                self._load_seen = now_s
                self._display_pct = v[0][4]
                out += list(zip(LOAD_PCT_TOPICS, v[0])) + [(LOOP_TOPIC, v[1])]
            elif row[0] == "act":
                if len(row) >= 3 and row[2] in (0, 1) and not isinstance(row[2], bool):
                    self._act, self._act_seen = bool(row[2]), now_s
                else:
                    self.counts["bad"] += 1
            elif row[0] == "ao":
                if len(row) >= 3 and _num(row[2]) and 0 <= row[2] <= AO_MAX_MV:
                    out.append((AO_TOPIC, row[2] / 1000.0))
                else:
                    self.counts["bad"] += 1
            elif row[0] == "rec":
                if len(row) >= 3 and row[2] in (0, 1) and not isinstance(row[2], bool):
                    on = bool(row[2])
                    file = row[3] if on and len(row) >= 4 and isinstance(row[3], str) else ""
                    if not on or file != self._rec_file:
                        self._rec_rows = 0   # no log, or another file: its rows start from zero
                    self._rec, self._rec_file, self._rec_seen = on, (file if on else None), now_s
                else:
                    self.counts["bad"] += 1
            elif row[0] == "hl":
                v = health_values(row)
                if v is None:
                    self.counts["bad"] += 1
                    continue
                uptime_ms, loop_max_us, frames, sd_reads, frame_index = v
                out += [(UPTIME_TOPIC, uptime_ms / 1000.0), (LOOP_MAX_TOPIC, loop_max_us / 1000.0), (FRAME_INDEX_TOPIC, float(frame_index))]
                last = self._hl
                # Per-second rates from two readings of the same boot, on the CONTROLLER's clock
                # (its uptime), 0.2 to 5 s apart, counters not wrapped.
                dt = (uptime_ms - last[0]) / 1000.0 if last else 0.0
                if last and 0.2 <= dt <= self.rate_gap_s and frames >= last[1] and sd_reads >= last[2]:
                    out += [(FRAMES_TOPIC, (frames - last[1]) / dt), (SD_READS_TOPIC, (sd_reads - last[2]) / dt)]
                self._hl = (uptime_ms, frames, sd_reads)
                self._uptime_s, self._hl_seen = uptime_ms / 1000.0, now_s
            elif row[0] == "pt":
                v = panel_temp_values(row)
                if v is None:
                    self.counts["bad"] += 1
                    continue
                self._pt, self._pt_seen = v, now_s
                if v[3]:
                    out += list(zip(PT_TOPICS, v[:3]))
                out.append((PT_COUNT_TOPIC, float(v[3])))
        return out

    def tick(self, now_s: float) -> list[tuple[str, object]]:
        """Once a second: the measured Analog In rate (a number) and the two status texts."""
        ai_live = self._ai_seen is not None and now_s - self._ai_seen <= self.stale_s
        rate = self.ai_rate_hz() if ai_live else 0.0
        if not ai_live:
            self._ai_times.clear()
        status = f"LIVE {rate:.0f} Hz" if ai_live else "NO DATA"
        if self._act_seen is not None and now_s - self._act_seen <= self.load_stale_s:
            activity = "DISPLAYING" if self._act else "IDLE"          # the controller says so itself
        elif self._load_seen is None or now_s - self._load_seen > self.load_stale_s or self._display_pct is None:
            activity = "NO DATA"
        else:                                                         # a Studio without the flag: guess from the load
            activity = "DISPLAYING" if self._display_pct >= self.display_on_pct else "IDLE"
        rec_live = self._rec_seen is not None and now_s - self._rec_seen <= self.load_stale_s
        if not rec_live:
            recording, rec_rows = "NO DATA", 0
            self._rec, self._rec_file, self._rec_rows = None, None, 0
        elif self._rec:
            recording, rec_rows = f"{self._rec_rows:,} row{'' if self._rec_rows == 1 else 's'} written", self._rec_rows
        else:
            recording, rec_rows = "NOT LOGGING", 0
        if self._hl_seen is not None and now_s - self._hl_seen <= self.load_stale_s:
            controller = "UP " + format_uptime(self._uptime_s)
        else:
            controller, self._hl = "NO DATA", None
        if self._pt_seen is None or now_s - self._pt_seen > self.pt_stale_s:
            panels = "NO DATA"
        elif not self._pt[3]:
            panels = "NO PANEL REPORTS"      # panels report only while a pattern is shown
        else:
            lo, hi, _mean, n, _total = self._pt
            panels = f"{lo:.1f} to {hi:.1f} °C ({n} panel{'' if n == 1 else 's'})"
        return [(AI_RATE_TOPIC, rate), (AI_COUNT_TOPIC, float(self.counts["ai"])), (REC_ROWS_TOPIC, float(rec_rows)),
                (STATUS_TOPIC, status), (ACTIVITY_TOPIC, activity), (REC_TOPIC, recording),
                (AI_COUNT_TEXT_TOPIC, f"{self.counts['ai']:,} sample{'' if self.counts['ai'] == 1 else 's'}"),
                (CONTROLLER_TOPIC, controller), (PT_TEXT_TOPIC, panels)]
