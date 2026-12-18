"""daq_viz_core.py — the controller-as-a-DAQ rows the Studio streams, turned into plottable values.

NO ROS imports: daq_viz_node.py publishes what this returns, and tests/test_daq_viz.py runs it
offline. The input is the text of one `/arena/browser` message, the gateway's envelope
`{"rx_ms": …, "raw": "<the Studio's message>"}`. Two message types carry rows: `live` (dashboard
rows the gateway never records, FicTracBridgeClient.sendLive) and `rows` (run-log rows, so the
load of a recorded run shows too). Of their rows only three tags matter:

  ["ai", epoch_ms, analog_in_1_mV, analog_in_2_mV, flags]
      one reading of the Studio's Analog In tool (GET_ANALOG_IN, calibrated when the board is)
  ["cl", epoch_ms, busy, isr, input, commands, display, background, output,
         loops_per_s, window_ms, windows, windows_dropped]
      controller load, one row per completed ~1 s window (js/studio-load.js ROW_SCHEMA);
      the first seven values are thousandths of the window
  ["act", epoch_ms, 0|1]
      the controller's own "display running" flag (GET_HEALTH), once a second

Every other row and message is ignored without an error, and a malformed one never raises.
"""

from __future__ import annotations

import json
from collections import deque

NS = "/viz/daq"
AI_TOPICS = (f"{NS}/analog_in_1_v", f"{NS}/analog_in_2_v")
AI_RATE_TOPIC = f"{NS}/analog_in_rate_hz"
# cl row columns 2..8, in row order (thousandths → percent)
LOAD_PCT_TOPICS = tuple(f"{NS}/load/{k}_pct" for k in ("busy", "isr", "input", "commands", "display", "background", "output"))
LOOP_TOPIC = f"{NS}/load/loop_hz"
STATUS_TOPIC = f"{NS}/status"      # "LIVE 10 Hz" | "NO DATA"   (Analog In stream)
ACTIVITY_TOPIC = f"{NS}/activity"  # "DISPLAYING" | "IDLE" | "NO DATA"   (the controller's flag; else the load's display share)
FLOAT_TOPICS = AI_TOPICS + (AI_RATE_TOPIC,) + LOAD_PCT_TOPICS + (LOOP_TOPIC,)
TEXT_TOPICS = (STATUS_TOPIC, ACTIVITY_TOPIC)

AI_MAX_MV = 15000  # ±10 V inputs; anything far outside is not a reading
LOOPS_MAX = 0xFFFFFFFF  # the controller's counter is a uint32


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


def rows_of(envelope_text: str) -> list:
    """The rows of one /arena/browser message, or [] (not a rows message, or not parseable)."""
    try:
        env = json.loads(envelope_text)
        raw = env.get("raw") if isinstance(env, dict) else None
        obj = json.loads(raw) if isinstance(raw, str) else None
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    if not isinstance(obj, dict) or obj.get("type") not in ("live", "rows") or not isinstance(obj.get("rows"), list):
        return []
    return [r for r in obj["rows"] if isinstance(r, list) and r and isinstance(r[0], str)]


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


class DaqViz:
    """State across messages: the measured Analog In rate and the two status texts.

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
        for row in rows_of(envelope_text):
            if row[0] == "ai":
                v = ai_values(row)
                if v is None:
                    self.counts["bad"] += 1
                    continue
                self.counts["ai"] += 1
                self._ai_seen = now_s
                src_s = row[1] / 1000.0 if _num(row[1]) else now_s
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
        return [(AI_RATE_TOPIC, rate), (STATUS_TOPIC, status), (ACTIVITY_TOPIC, activity)]
