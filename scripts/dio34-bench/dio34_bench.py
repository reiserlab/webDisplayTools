#!/usr/bin/env python3
"""dio34_bench.py — hardware checks for "Digital IO 3 (5V)" / "Digital IO 4 (5V)" on a G6
arena controller: the pair mode, output drive, refusal paths, input edge logging, timestamps,
the rate cap and delivery lag.

Plan, wiring and pass criteria: docs/development/dio34-hardware-test-plan.md.
Firmware contract: src/DioPair.h in LED-Display_G6_Firmware_Arena (branch feat/dio34-edge-events).

Self-contained: pyserial for the controller, and for the AD3 stages the Digilent WaveForms
runtime through ctypes (no dwfpy / pydwf). On macOS use the Homebrew Python the AD3 needs:

    /opt/homebrew/bin/python3.14 scripts/dio34-bench/dio34_bench.py --port /dev/cu.usbmodemXXXX --stage nocable

Stages (run them in this order; each one says what to plug in and waits for Enter):

    absent    a firmware WITHOUT the capability bit: checks the gate and sends nothing else
    nocable   nothing on Digital IO 3/4: mode round trip, refusals, recording flag, outputs read back
    scope     AD3 scope 1+ on Digital IO 3, 2+ on Digital IO 4: output levels, no HIGH glitch
    loopback  Digital IO 1 -> BNC tee -> Digital IO 3 and Digital IO 4: exact edge counts,
              every edge choice, both ports, reconfiguring, delivery lag per poll preset
    ad3gen    AD3 W1 -> Digital IO 3, W2 -> Digital IO 4 (0-5 V): timestamp accuracy,
              the 32-edges-per-10-ms cap and overflow marker, edges during a running pattern

The script puts the pair in INPUT mode before it asks for any cable, and never switches to
outputs in a stage that has a signal source connected (two outputs wired together fight).

    --selftest   decode a synthetic telemetry block; no hardware

It drains (and frees) the controller's telemetry ring, so run it on a bench controller, not
during an experiment. It never writes to the SD card.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import struct
import sys
import time

# ── wire (mirrors js/arena-wire-g6.js and the firmware's src/commands.h) ──────────────────
STOP_DISPLAY = 0x30
ALL_ON = 0xFF
TRIAL_PARAMS = 0x08
SET_TELEMETRY = 0xA8
GET_TELEMETRY_BLOCK = 0xA9
SET_DIGITAL_OUT = 0xAA
SET_DIO_ROLE = 0xAC
SET_DIO34 = 0xAE
GET_DIO34 = 0xAF
GET_FIRMWARE_VERSION = 0xCB
GET_CONTROLLER_INFO = 0xC2
GET_HEALTH = 0xCA
STREAM_FRAME = 0x32        # [32 lenLo lenHi] + "FR\0\0" + one block per panel (53 B at 2 levels, 203 B at 16)
GET_ACTIVE_ROWS = 0xD2     # [01 D2] -> [active rows, rows of this build, cols, source]  (gate: 0xCB ver >= 2)
SET_ACTIVE_ROWS = 0xD3     # [02 D3 rows] rows 0 = erase the setting; refused while the display runs
ROWS_SOURCE = ("nothing stored", "stored", "damaged record")
CAP_HEALTH = 0x80          # GET_CONTROLLER_INFO capability bit 7: never send 0xCA without it
HEALTH_V6_BYTES = 140      # GET_HEALTH ver 6: CPU load estimate at offsets 114..139 (fw src/Health.h)
LOAD_SECTIONS = ("input", "commands", "display", "background", "output")

FW_FLAG_TELEMETRY = 0x04
FW_FLAG_DIO34 = 0x80
MODE_INPUTS, MODE_OUTPUTS = 0, 1
EDGE = {"off": 0, "rising": 1, "falling": 2, "both": 3}
ROLE_OUT_PROGRAMMABLE = 2

NO_ACK = 0xFFFFFFFF
HEADER_BYTES = 18
REC_STATE = 3
ST_DIO_EDGE = 15
EDGE_LEVEL, EDGE_OVERFLOW = 0x80, 0x40
WINDOW_BUDGET = 10      # DioPair::kWindowBudget: edges accepted per window, BOTH ports together (--window-budget)
THROTTLE_US = 10_000    # DioPair::kThrottleMs
POLL_PRESETS_MS = (10, 25, 50, 100, 500)  # js/arena-telemetry.js POLL_PRESETS_MS
U32 = 1 << 32


def cap_per_s() -> float:
    """Accepted edges per second at the cap (1000 with the firmware defaults)."""
    return WINDOW_BUDGET * 1e6 / THROTTLE_US


def under_cap_hz() -> float:
    """A square-wave frequency whose BOTH edges stay at 80 % of the cap on one port (400 Hz by default)."""
    return 0.8 * cap_per_s() / 2


def pace_s() -> float:
    """Gap after each self-generated level change so a burst never trips the cap: one change can
    log 2 records (ports 3 and 4 on a tee), and the window must hold fewer than the budget."""
    return 1.5 * 2 * THROTTLE_US / 1e6 / WINDOW_BUDGET


def edges_byte(e3: str, e4: str) -> int:
    return EDGE[e3] | (EDGE[e4] << 2)


def parse_block(payload: bytes) -> dict:
    """A GET_TELEMETRY_BLOCK payload -> {t_now_us, first_seq, more, flags, records:[…]}.
    Record: len u8 · type u8 · seq u32 · t_us u32 · payload. STATE payload: kind · code · arg u16."""
    if len(payload) < HEADER_BYTES:
        raise ValueError(f"telemetry block too short ({len(payload)} B)")
    t_now, first_seq, n, dropped, more, flags, boot = struct.unpack_from("<IIHIBBH", payload, 0)
    recs, o = [], HEADER_BYTES
    while o < len(payload):
        ln = payload[o]
        if ln < 2 or o + ln > len(payload):
            break
        typ = payload[o + 1]
        if typ != 0 and ln >= 10:
            seq, t_us = struct.unpack_from("<II", payload, o + 2)
            r = {"type": typ, "seq": seq, "t_us": t_us}
            if typ == REC_STATE and ln >= 14:
                kind, code, arg = struct.unpack_from("<BBH", payload, o + 10)
                r.update(kind=kind, code=code, arg=arg)
            recs.append(r)
        o += ln
    return {"t_now_us": t_now, "first_seq": first_seq, "n": n, "dropped": dropped, "more": bool(more & 1),
            "flags": flags, "boot": boot, "records": recs}


def parse_load(payload: bytes) -> dict | None:
    """GET_HEALTH payload -> the ver 6 load tail, or None for an older / shorter reply."""
    if len(payload) < HEALTH_V6_BYTES or payload[0] < 6:
        return None
    v = struct.unpack_from("<HHH5HIHHH", payload, 114)
    out = {"busy": v[0], "busy_max": v[1], "isr": v[2], "loops": v[8], "window_ms": v[9], "windows": v[10], "dropped": v[11]}
    out.update(zip(LOAD_SECTIONS, v[3:8]))
    return out


def dio_events(block: dict) -> list[dict]:
    """The dio_edge records of a block as events (the Python twin of ArenaTelemetry.dioEdges)."""
    out = []
    for r in block["records"]:
        if r["type"] != REC_STATE or r.get("kind") != ST_DIO_EDGE:
            continue
        lag = (block["t_now_us"] - r["t_us"]) % U32
        if r["code"] & EDGE_OVERFLOW:
            out.append({"seq": r["seq"], "t_us": r["t_us"], "overflow": True, "episodes": r["arg"], "lag_us": lag})
        else:
            out.append({"seq": r["seq"], "t_us": r["t_us"], "port": r["code"] & 7,
                        "level": 1 if r["code"] & EDGE_LEVEL else 0, "count": r["arg"], "lag_us": lag})
    return out


def dark_frame(n_panels: int, gs16: bool = True) -> bytes:
    """A dark STREAM_FRAME body: "FR\\0\\0" + n_panels panel blocks with a valid parity bit."""
    b = bytearray(203 if gs16 else 53)
    b[0], b[1] = 0x01, 0x30 if gs16 else 0x10
    if (bin(b[0] & 0x7F).count("1") + sum(bin(x).count("1") for x in b[1:])) & 1:
        b[0] |= 0x80
    return b"FR\x00\x00" + bytes(b) * n_panels


class Controller:
    """Length-prefixed binary framing over USB serial: [len, cmd, params…] -> [len, status, echo, payload…]."""

    def __init__(self, port: str):
        import serial  # pyserial

        self.ser = serial.Serial(port, baudrate=115200, timeout=0.2)
        time.sleep(0.3)
        self.ser.reset_input_buffer()

    def close(self):
        self.ser.close()

    def _read(self, n: int, deadline: float) -> bytes:
        buf = b""
        while len(buf) < n:
            if time.monotonic() > deadline:
                raise TimeoutError(f"controller: wanted {n} B, got {len(buf)}")
            buf += self.ser.read(n - len(buf))
        return buf

    def command(self, cmd: int, params: bytes = b"", timeout: float = 2.0):
        body = bytes([cmd]) + bytes(params)
        self.ser.write(bytes([len(body)]) + body)
        self.ser.flush()
        deadline = time.monotonic() + timeout
        while True:
            first = self._read(1, deadline)[0]
            if first == 0xFF:  # diagnostic text line, ends with \n
                while self._read(1, deadline) != b"\n":
                    pass
                continue
            frame = self._read(first, deadline)
            return frame[0], frame[1], bytes(frame[2:])  # status, echo, payload

    def ok(self, cmd: int, params: bytes = b"") -> bytes:
        st, echo, payload = self.command(cmd, params)
        if st != 0:
            raise RuntimeError(f"command 0x{cmd:02X} refused (status {st}): {payload!r}")
        return payload

    # ── helpers ──
    def firmware_flags(self) -> int:
        return self.ok(GET_FIRMWARE_VERSION)[3]

    def firmware_label(self) -> str:
        p = self.ok(GET_FIRMWARE_VERSION)
        txt = lambda a, n: bytes(p[a:a + n]).decode("ascii", "replace").strip("\x00 ")
        return f"{txt(4, 8)} {p[1]}x{p[2]} {txt(12, 10)} {txt(22, 24)} flags 0x{p[3]:02X}"

    def telemetry(self, on: bool):
        self.ok(SET_TELEMETRY, bytes([1 if on else 0, 0, 0]))

    def get_dio34(self) -> dict:
        p = self.ok(GET_DIO34)
        if len(p) != 7:
            raise RuntimeError(f"GET_DIO34: expected 7 bytes, got {len(p)}")
        return {"present": bool(p[0] & 1), "recording": bool(p[0] & 2), "mode": p[1], "edges": p[2],
                "level3": p[3], "level4": p[4], "overflow": p[5] | (p[6] << 8)}

    def set_dio34(self, mode: int, edges: int):
        return self.command(SET_DIO34, bytes([mode, edges]))

    def configure(self, mode: int, e3: str = "off", e4: str = "off"):
        st, _, payload = self.set_dio34(mode, edges_byte(e3, e4))
        if st != 0:
            raise RuntimeError(f"SET_DIO34({mode}, {e3}/{e4}) refused: {payload!r}")

    def dout(self, channel: int, state: int):
        return self.command(SET_DIGITAL_OUT, bytes([channel, state]))

    def poll(self, ack: int) -> dict:
        req = struct.pack("<IHB", ack, 178, 0)
        return parse_block(self.ok(GET_TELEMETRY_BLOCK, req))

    def drain(self) -> list[dict]:
        """Read the ring until empty, freeing it. Returns every dio event, with lag_us."""
        events, ack = [], NO_ACK
        for _ in range(4096):
            b = self.poll(ack)
            events += dio_events(b)
            if b["records"]:
                ack = b["records"][-1]["seq"]
            if not b["more"]:
                break
        if ack != NO_ACK:
            self.poll(ack)  # ack-only request frees the last block
        return events

    def load(self) -> dict | None:
        """The CPU load estimate of the last completed ~1 s window (GET_HEALTH ver 6), shares in
        permille; None when this firmware has no health command or no load tail."""
        info = self.ok(GET_CONTROLLER_INFO)
        if len(info) < 2 or not info[1] & CAP_HEALTH:
            return None
        return parse_load(self.ok(GET_HEALTH))

    def trial(self, pattern_id: int, fps: int):
        # mode 2 (open loop) · pattern u16 · frame rate i16 · init pos u16 · gain i16 · duration u16 (0 = until STOP)
        self.ok(TRIAL_PARAMS, struct.pack("<BHhHhH", 2, pattern_id, fps, 0, 0, 0))

    def stop(self):
        self.command(STOP_DISPLAY)

    # ── active panel rows (firmware src/ArenaRows.h) ──
    def firmware_ver(self) -> int:
        return self.ok(GET_FIRMWARE_VERSION)[0]

    def firmware_geometry(self) -> tuple:
        p = self.ok(GET_FIRMWARE_VERSION)
        return p[1], p[2]  # rows (the ACTIVE rows from ver 2), cols

    def get_rows(self) -> tuple:
        p = self.ok(GET_ACTIVE_ROWS)
        if len(p) != 4:
            raise RuntimeError(f"GET_ACTIVE_ROWS: expected 4 bytes, got {len(p)}")
        return tuple(p)  # (active, build rows, cols, source)

    def set_rows(self, rows: int):
        return self.command(SET_ACTIVE_ROWS, bytes([rows]))

    def stream_dark(self, n_panels: int, gs16: bool = True) -> int:
        """One dark streamed frame of n_panels blocks. Returns the status byte (0 = shown)."""
        frame = dark_frame(n_panels, gs16)
        self.ser.write(bytes([STREAM_FRAME, len(frame) & 0xFF, len(frame) >> 8]) + frame)
        self.ser.flush()
        deadline = time.monotonic() + 5.0
        while True:
            first = self._read(1, deadline)[0]
            if first == 0xFF:
                while self._read(1, deadline) != b"\n":
                    pass
                continue
            return self._read(first, deadline)[0]


# ── AD3 through the WaveForms runtime (ctypes; see the `instruments` notes) ───────────────
class AD3:
    def __init__(self):
        import ctypes

        self.c = ctypes
        lib = None
        for path in ("/Library/Frameworks/dwf.framework/dwf", "libdwf.so", "dwf.dll", "dwf"):
            try:
                lib = ctypes.cdll.LoadLibrary(path)
                break
            except OSError:
                continue
        if lib is None:
            raise RuntimeError("Digilent WaveForms runtime (libdwf) not found")
        self.dwf = lib
        self.h = ctypes.c_int()
        lib.FDwfDeviceConfigOpen(ctypes.c_int(-1), ctypes.c_int(1), ctypes.byref(self.h))  # config 1 = 32k scope buffer
        if self.h.value == 0:
            raise RuntimeError("no AD3 found (close the WaveForms app; it holds the device)")

    def close(self):
        self.gen_off(0)
        self.gen_off(1)
        self.dwf.FDwfDeviceClose(self.h)

    def square(self, ch: int, hz: float, run_s: float = 0.0):
        """0-5 V square on W<ch+1>. DWF amplitude is the PEAK around the offset: 2.5 ± 2.5 V.
        run_s > 0 = stop by itself after that long and idle at the offset's low level."""
        c, d, h = self.c, self.dwf, self.h
        ch_, node = c.c_int(ch), c.c_int(0)
        d.FDwfAnalogOutNodeEnableSet(h, ch_, node, c.c_int(1))
        d.FDwfAnalogOutNodeFunctionSet(h, ch_, node, c.c_ubyte(2))  # square
        d.FDwfAnalogOutNodeFrequencySet(h, ch_, node, c.c_double(hz))
        d.FDwfAnalogOutNodeAmplitudeSet(h, ch_, node, c.c_double(2.5))
        d.FDwfAnalogOutNodeOffsetSet(h, ch_, node, c.c_double(2.5))
        d.FDwfAnalogOutNodeSymmetrySet(h, ch_, node, c.c_double(50.0))
        d.FDwfAnalogOutRunSet(h, ch_, c.c_double(run_s))
        d.FDwfAnalogOutRepeatSet(h, ch_, c.c_int(1 if run_s > 0 else 0))
        d.FDwfAnalogOutConfigure(h, ch_, c.c_int(1))

    def gen_off(self, ch: int):
        c = self.c
        self.dwf.FDwfAnalogOutConfigure(self.h, c.c_int(ch), c.c_int(0))
        self.dwf.FDwfAnalogOutNodeEnableSet(self.h, c.c_int(ch), c.c_int(0), c.c_int(0))
        self.dwf.FDwfAnalogOutConfigure(self.h, c.c_int(ch), c.c_int(0))

    def capture(self, rate_hz: float = 1e6, n: int = 32768, during=None):
        """Both scope channels, untriggered, n samples at rate_hz. `during()` runs right after arming."""
        c, d, h = self.c, self.dwf, self.h
        for ch in (0, 1):
            d.FDwfAnalogInChannelEnableSet(h, c.c_int(ch), c.c_int(1))
            d.FDwfAnalogInChannelRangeSet(h, c.c_int(ch), c.c_double(25.0))
            d.FDwfAnalogInChannelOffsetSet(h, c.c_int(ch), c.c_double(0.0))
        d.FDwfAnalogInAcquisitionModeSet(h, c.c_int(0))  # single
        d.FDwfAnalogInFrequencySet(h, c.c_double(rate_hz))
        d.FDwfAnalogInBufferSizeSet(h, c.c_int(n))
        d.FDwfAnalogInTriggerSourceSet(h, c.c_ubyte(0))  # none: start at once
        d.FDwfAnalogInConfigure(h, c.c_int(1), c.c_int(1))
        if during:
            during()
        sts = c.c_ubyte()
        t_end = time.monotonic() + n / rate_hz + 3.0
        while True:
            d.FDwfAnalogInStatus(h, c.c_int(1), c.byref(sts))
            if sts.value == 2:
                break
            if time.monotonic() > t_end:
                raise TimeoutError("AD3 scope capture did not finish")
            time.sleep(0.001)
        out = []
        for ch in (0, 1):
            buf = (c.c_double * n)()
            d.FDwfAnalogInStatusData(h, c.c_int(ch), buf, c.c_int(n))
            out.append(list(buf))
        return out


# ── reporting ─────────────────────────────────────────────────────────────────────────────
class Report:
    def __init__(self):
        self.rows = []

    def check(self, name: str, ok: bool, detail: str = "", **data):
        self.rows.append({"name": name, "result": "PASS" if ok else "FAIL", "detail": detail, **data})
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))
        return ok

    def note(self, name: str, detail: str, **data):
        self.rows.append({"name": name, "result": "INFO", "detail": detail, **data})
        print(f"  INFO  {name} — {detail}")

    def skip(self, name: str, why: str):
        self.rows.append({"name": name, "result": "SKIP", "detail": why})
        print(f"  SKIP  {name} — {why}")

    @property
    def failures(self):
        return sum(1 for r in self.rows if r["result"] == "FAIL")


def ask(text: str, assume_yes: bool):
    print("\n" + text)
    if not assume_yes:
        input("  Press Enter when ready (Ctrl-C to stop)… ")


def per_port(events, port):
    return [e for e in events if e.get("port") == port]


def consecutive(counts) -> bool:
    return all((b - a) & 0xFFFF == 1 for a, b in zip(counts, counts[1:]))


def unwrap(ts):
    out, base, last = [], 0, None
    for t in ts:
        if last is not None and t < last - U32 // 2:
            base += U32
        last = t
        out.append(t + base)
    return out


def max_in_window(ts, window_us) -> int:
    """Largest number of timestamps inside any window of that length."""
    ts = sorted(ts)
    best, lo = 0, 0
    for hi in range(len(ts)):
        while ts[hi] - ts[lo] >= window_us:
            lo += 1
        best = max(best, hi - lo + 1)
    return best


def pulse(ctl: Controller, n: int, gap_s: float | None = None):
    """n pulses on Digital IO 1, paced to stay under the edge-logging cap (see pace_s)."""
    gap = (pace_s() * len(PULSE_PORTS)) if gap_s is None else gap_s  # two sources = twice the edges
    for _ in range(n):
        for src in PULSE_PORTS:
            ctl.dout(src, 1)
        time.sleep(gap)
        for src in PULSE_PORTS:
            ctl.dout(src, 0)
        time.sleep(gap)


PULSE_PORTS = [1]  # [1, 2] with --two-cables (Digital IO 1 -> 3 and Digital IO 2 -> 4, no tee)


def start_state(ctl: Controller):
    """Inputs, logging off, telemetry events on, display stopped, ring empty."""
    ctl.stop()
    ctl.telemetry(True)
    ctl.configure(MODE_INPUTS)
    ctl.drain()


# ── stages ────────────────────────────────────────────────────────────────────────────────
def stage_absent(ctl, rep, a):
    flags = ctl.firmware_flags()
    rep.check("T12a 0xCB flags bit 7 is clear on this firmware", not flags & FW_FLAG_DIO34, f"flags 0x{flags:02X}")
    rep.note("T12b", "nothing else was sent: a host must not send 0xAE / 0xAF (or 0xAA channel 3|4) here. "
                     "Check by eye that the arena showed no error glyph, then run the Studio check in the plan.")


def stage_nocable(ctl, rep, a):
    ask("STAGE nocable — unplug everything from Digital IO 3 and Digital IO 4.", a.yes)
    start_state(ctl)
    s = ctl.get_dio34()
    rep.check("T1a boot-like state reads back", (s["mode"], s["edges"]) == (0, 0), str(s))
    for mode, e3, e4 in ((0, "off", "off"), (0, "both", "rising"), (0, "falling", "both"), (1, "off", "off"), (0, "off", "off")):
        ctl.configure(mode, e3, e4)
        s = ctl.get_dio34()
        rep.check(f"T1b round trip mode {mode} edges {e3}/{e4}", (s["mode"], s["edges"]) == (mode, edges_byte(e3, e4)), str(s))
    # refusals: nothing may change
    ctl.configure(MODE_INPUTS, "rising", "off")
    before = ctl.get_dio34()
    rep.check("T3a mode 2 refused", ctl.set_dio34(2, 0)[0] != 0)
    rep.check("T3b reserved edges bits 7:4 refused", ctl.set_dio34(0, 0x10)[0] != 0)
    rep.check("T3c outputs with edge logging refused", ctl.set_dio34(1, 0x01)[0] != 0)
    rep.check("T3d short command refused", ctl.command(SET_DIO34, bytes([0]))[0] != 0)
    st, _, payload = ctl.dout(3, 1)
    rep.check("T3e 0xAA channel 3 refused in input mode, naming SET_DIO34", st != 0 and b"SET_DIO34" in payload, repr(payload))
    st, _, payload = ctl.dout(4, 1)
    rep.check("T3f 0xAA channel 4 refused in input mode", st != 0, repr(payload))
    after = ctl.get_dio34()
    rep.check("T3g a refused command changes nothing", (after["mode"], after["edges"]) == (before["mode"], before["edges"]), str(after))
    # recording flag
    rep.check("T4a recording flag set while telemetry events are on", ctl.get_dio34()["recording"])
    ctl.telemetry(False)
    rep.check("T4b recording flag clears with telemetry events off", not ctl.get_dio34()["recording"])
    ctl.telemetry(True)
    rep.check("T4c …and comes back", ctl.get_dio34()["recording"])
    # outputs (nothing connected, so driving is safe)
    ctl.configure(MODE_OUTPUTS)
    for port in (3, 4):
        for state in (1, 0, 1):
            st, _, payload = ctl.dout(port, state)
            s = ctl.get_dio34()
            rep.check(f"T2 output Digital IO {port} -> {state} reads back", st == 0 and s[f"level{port}"] == state, str(s))
    ctl.configure(MODE_INPUTS)
    ctl.configure(MODE_OUTPUTS)
    s = ctl.get_dio34()
    rep.check("T2b a new output session starts LOW on both ports (after a HIGH one)", (s["level3"], s["level4"]) == (0, 0), str(s))
    ev = ctl.drain()
    rep.check("T2c driving outputs logs no edges", not ev, f"{len(ev)} events")
    ctl.configure(MODE_INPUTS)
    lv = [ctl.get_dio34() for _ in range(20)]
    rep.note("T1c open inputs", f"level3 {sorted({x['level3'] for x in lv})} level4 {sorted({x['level4'] for x in lv})} "
                                "(an unconnected input may read either; a steady value is expected with the board's pull)")


def stage_scope(ctl, rep, a):
    ask("STAGE scope — AD3 scope 1+ on Digital IO 3, scope 2+ on Digital IO 4 (BNC center), 1- and 2- and AD3 GND "
        "on the BNC shell. NOTHING else on those two connectors: W1 / W2 must NOT be connected.", a.yes)
    start_state(ctl)
    ad3 = AD3()
    try:
        ctl.configure(MODE_OUTPUTS)
        mean = lambda v: sum(v) / len(v)
        for port, ch in ((3, 0), (4, 1)):
            ctl.dout(port, 1)
            time.sleep(0.05)
            hi = mean(ad3.capture(1e5, 4096)[ch])
            ctl.dout(port, 0)
            time.sleep(0.05)
            lo = mean(ad3.capture(1e5, 4096)[ch])
            rep.check(f"T2d Digital IO {port} drives HIGH >= 4.0 V and LOW <= 0.4 V", hi >= 4.0 and lo <= 0.4, f"HIGH {hi:.2f} V, LOW {lo:.2f} V", high_v=hi, low_v=lo)
        worst = [0.0, 0.0]
        for i in range(10):
            ctl.configure(MODE_OUTPUTS)
            ctl.dout(3, 1)
            ctl.dout(4, 1)
            ctl.configure(MODE_INPUTS)
            time.sleep(0.02)
            data = ad3.capture(1e6, 32768, during=lambda: ctl.configure(MODE_OUTPUTS))  # 32.8 ms window around the switch
            for ch in (0, 1):
                worst[ch] = max(worst[ch], max(data[ch]))
        rep.check("T2e no HIGH glitch when entering output mode after a HIGH session (10 switches, 1 MS/s)",
                  worst[0] < 0.8 and worst[1] < 0.8, f"max Digital IO 3 {worst[0]:.2f} V, Digital IO 4 {worst[1]:.2f} V",
                  max_v=worst)
    finally:
        ctl.configure(MODE_INPUTS)
        ad3.close()


def stage_loopback(ctl, rep, a):
    start_state(ctl)  # inputs BEFORE any cable goes on
    ctl.ok(SET_DIO_ROLE, bytes([1, ROLE_OUT_PROGRAMMABLE]))
    ctl.dout(1, 0)
    single = getattr(a, "single_port", None)  # no tee: one cable, Digital IO 1 to this port only
    two = bool(getattr(a, "two_cables", False)) and not single
    if two:
        PULSE_PORTS[:] = [1, 2]
        ctl.ok(SET_DIO_ROLE, bytes([2, ROLE_OUT_PROGRAMMABLE]))
        ctl.dout(2, 0)
        ask("STAGE loopback (two cables) — one BNC cable from Digital IO 1 to Digital IO 3, a second from Digital IO 2 "
            "to Digital IO 4. Nothing else on Digital IO 1, 2, 3 or 4.", a.yes)
    elif single:
        ask(f"STAGE loopback (single port) — BNC cable from Digital IO 1 to Digital IO {single}. Nothing on Digital IO "
            f"{7 - single}, nothing else on Digital IO 1.", a.yes)
    else:
        ask("STAGE loopback — BNC cable from Digital IO 1 to a BNC tee; the tee's two other ends to Digital IO 3 and "
            "Digital IO 4. Nothing else on Digital IO 1, 3 or 4.", a.yes)
    n = 10
    P = single or 3  # the port the single-port checks below read

    def on(choice):  # edge selection for port P alone
        return (choice, "off") if P == 3 else ("off", choice)

    # every port × every edge choice
    for port in ((single,) if single else (3, 4)):
        for choice, want in (("rising", [1] * n), ("falling", [0] * n), ("both", [1, 0] * n), ("off", [])):
            ctl.configure(MODE_INPUTS, choice if port == 3 else "off", choice if port == 4 else "off")
            ctl.drain()
            pulse(ctl, n)
            ev = ctl.drain()
            mine, other = per_port(ev, port), per_port(ev, 7 - port)
            ok = [e["level"] for e in mine] == want and not other and not any(e.get("overflow") for e in ev) \
                and consecutive([e["count"] for e in mine])
            rep.check(f"T5 Digital IO {port} edges={choice}: {len(want)} edges, right polarity, counts consecutive, other port silent",
                      ok, f"got {[e['level'] for e in mine]} (+{len(other)} on the other port)")
    # both ports at once
    ctl.configure(MODE_INPUTS, "both", "both")
    ctl.drain()
    pulse(ctl, n)
    ev = ctl.drain()
    p3, p4 = per_port(ev, 3), per_port(ev, 4)
    if single:
        mine, other = per_port(ev, single), per_port(ev, 7 - single)
        rep.check(f"T6s both ports logging, cable on Digital IO {single} only: 20 edges there, the open port logs none",
                  len(mine) == 2 * n and not other and consecutive([e["count"] for e in mine]), f"{len(mine)} / {len(other)}")
        rep.skip("T6a/T6b both ports on one signal", "needs a BNC tee")
        widths = [(y["t_us"] - x["t_us"]) % U32 for x, y in zip(mine[0::2], mine[1::2])]
        if widths:
            rep.note(f"T6c pulse widths seen on Digital IO {single}", f"{min(widths)}–{max(widths)} us (one USB command apart)")
        p3 = p4 = []
    ok = len(p3) == 2 * n and len(p4) == 2 * n and consecutive([e["count"] for e in p3]) and consecutive([e["count"] for e in p4])
    if not single:
        rep.check("T6a both ports logging: 20 edges each, counts consecutive per port", ok, f"{len(p3)} / {len(p4)}")
    if two:
        rep.skip("T6b same edge stamped on both ports", "two separate sources (one USB command apart); needs a BNC tee")
    elif len(p3) == len(p4) and p3:
        skew = [abs(((x["t_us"] - y["t_us"] + U32 // 2) % U32) - U32 // 2) for x, y in zip(p3, p4)]
        rep.check("T6b the same edge is stamped within 100 us on both ports", max(skew) <= 100, f"max {max(skew)} us, median {statistics.median(skew)} us", skew_us=skew)
        widths = [(y["t_us"] - x["t_us"]) % U32 for x, y in zip(p3[0::2], p3[1::2])]
        rep.note("T6c pulse widths seen on Digital IO 3", f"{min(widths)}–{max(widths)} us (one USB command apart)")
    # reconfigure during capture (no drain between the steps)
    ctl.configure(MODE_INPUTS, *on("both"))
    ctl.drain()
    pulse(ctl, 5)
    ctl.configure(MODE_INPUTS, *on("rising"))
    pulse(ctl, 5)
    ctl.configure(MODE_INPUTS, "off", "off")
    pulse(ctl, 5)
    ctl.configure(MODE_INPUTS, *on("falling"))
    pulse(ctl, 5)
    ev = ctl.drain()
    levels = [e["level"] for e in per_port(ev, P)]
    want = [1, 0] * 5 + [1] * 5 + [0] * 5
    rep.check("T9 reconfiguring during capture: both -> rising -> off -> falling gives exactly the selected edges",
              levels == want and consecutive([e["count"] for e in per_port(ev, P)]) and not any(e.get("overflow") for e in ev),
              f"got {levels}")
    # delivery lag at each poll preset (what the Studio's drain interval implies)
    ctl.configure(MODE_INPUTS, *on("both"))
    ctl.drain()
    for preset in POLL_PRESETS_MS:
        period = preset / 1000.0
        lags, ack, rounds = [], NO_ACK, max(8, int(3.0 / period)) if preset < 500 else 8
        next_poll = time.monotonic() + period
        for _ in range(rounds):
            time.sleep(random.uniform(0, max(0.0, next_poll - time.monotonic() - 0.004)))
            ctl.dout(1 if P == 3 else PULSE_PORTS[-1], 1)
            ctl.dout(1 if P == 3 else PULSE_PORTS[-1], 0)
            time.sleep(max(0.0, next_poll - time.monotonic()))
            next_poll += period
            while True:
                b = ctl.poll(ack)
                lags += [e["lag_us"] / 1000.0 for e in dio_events(b) if "port" in e]
                if b["records"]:
                    ack = b["records"][-1]["seq"]
                if not b["more"]:
                    break
        ok = bool(lags) and max(lags) <= preset + 20
        rep.check(f"T11 delivery lag at a {preset} ms poll: every edge arrives within the interval + 20 ms", ok,
                  f"n {len(lags)}, median {statistics.median(lags):.1f} ms, max {max(lags):.1f} ms" if lags else "no edges",
                  preset_ms=preset, lag_ms=lags)
        ctl.drain()
    # during a running pattern
    if a.pattern_id:
        ctl.configure(MODE_INPUTS, "both", "both")
        ctl.drain()
        ctl.trial(a.pattern_id, a.fps)
        time.sleep(0.3)
        pulse(ctl, 50)
        ctl.stop()
        ev = ctl.drain()
        p3, p4 = per_port(ev, 3), per_port(ev, 4)
        want3, want4 = (0 if single == 4 else 100), (0 if single == 3 else 100)
        rep.check(f"T10a 100 edges per connected port while pattern {a.pattern_id} plays at {a.fps} fps, none lost, no overflow",
                  len(p3) == want3 and len(p4) == want4 and consecutive([e["count"] for e in p3]) and consecutive([e["count"] for e in p4])
                  and not any(e.get("overflow") for e in ev), f"{len(p3)} / {len(p4)}")
    else:
        rep.skip("T10a edges during a running pattern", "pass --pattern-id N (an SD pattern slot) to run it")
    ctl.configure(MODE_INPUTS)
    for src in PULSE_PORTS:
        ctl.dout(src, 0)
    PULSE_PORTS[:] = [1]  # a later stage in the same run pulses Digital IO 1 only


def stage_ad3gen(ctl, rep, a):
    start_state(ctl)  # inputs BEFORE any cable goes on
    ad3 = AD3()
    try:
        ask("STAGE ad3gen, step 1 of 2 — do NOT connect the controller yet. Wire AD3 W1 to scope 1+ and W2 to scope 2+ "
            "(1- and 2- to AD3 GND). The script checks the generator levels first.", a.yes)
        ad3.square(0, 1000)
        ad3.square(1, 1000)
        time.sleep(0.1)
        data = ad3.capture(1e5, 8192)
        ad3.gen_off(0)
        ad3.gen_off(1)
        lo, hi = min(min(d) for d in data), max(max(d) for d in data)
        safe = lo >= -0.4 and hi <= 5.4 and hi >= 4.0
        rep.check("T0 AD3 generator levels are 0–5 V on both channels", safe, f"min {lo:.2f} V, max {hi:.2f} V")
        if not safe:
            print("  Not connecting: the generator would exceed the input range. Stopping this stage.")
            return
        ask("STAGE ad3gen, step 2 of 2 — keep the scope leads on, and now connect W1 (with 1+) to Digital IO 3 and "
            "W2 (with 2+) to Digital IO 4, BNC center; AD3 GND to the BNC shell. A 330 ohm series resistor in each "
            "signal lead is recommended.", a.yes)
        s = ctl.get_dio34()
        if s["mode"] != MODE_INPUTS:
            raise RuntimeError("the pair is not in input mode — refusing to drive it")

        def capture(e3, e4, hz3, hz4, seconds):
            ctl.configure(MODE_INPUTS, e3, e4)
            ctl.drain()
            if hz3:
                ad3.square(0, hz3)
            if hz4:
                ad3.square(1, hz4)
            events, t_end = [], time.monotonic() + seconds
            while time.monotonic() < t_end:
                events += ctl.drain()
                time.sleep(0.02)
            ad3.gen_off(0)
            ad3.gen_off(1)
            time.sleep(0.05)
            return events + ctl.drain()

        # timestamp accuracy
        for hz in (100.0, under_cap_hz()):  # both edges are logged: stay under the cap
            ev = capture("both", "off", hz, 0, 2.0)
            rising = unwrap([e["t_us"] for e in per_port(ev, 3) if e["level"] == 1])
            falling = unwrap([e["t_us"] for e in per_port(ev, 3) if e["level"] == 0])
            if len(rising) < 20 or any(e.get("overflow") for e in ev):
                rep.check(f"T7 timestamp accuracy at {hz:.0f} Hz", False, f"{len(rising)} rising edges, overflow {any(e.get('overflow') for e in ev)}")
                continue
            period = (rising[-1] - rising[0]) / (len(rising) - 1)
            ppm = (period - 1e6 / hz) / (1e6 / hz) * 1e6
            resid = [t - (rising[0] + i * period) for i, t in enumerate(rising)]
            dev = max(abs(r) for r in resid)
            step = [b - a for a, b in zip(rising, rising[1:])]
            rep.check(f"T7a {hz:.0f} Hz: mean period within 200 ppm of the generator", abs(ppm) <= 200, f"{period:.3f} us ({ppm:+.0f} ppm), {len(rising)} periods", ppm=ppm)
            rep.check(f"T7b {hz:.0f} Hz: every rising edge within 50 us of the fitted line", dev <= 50, f"max deviation {dev:.1f} us, period min/max {min(step)}/{max(step)} us", max_dev_us=dev)
            if falling:
                first = next((f for f in falling if f > rising[0]), None)
                if first is not None:
                    rep.note(f"T7c {hz:.0f} Hz high time", f"{first - rising[0]} us (nominal {5e5 / hz:.0f} us)")
            rep.check(f"T7d {hz:.0f} Hz: accepted-edge counts consecutive", consecutive([e["count"] for e in per_port(ev, 3)]))
        # both ports at different rates
        ev = capture("rising", "rising", 100.0, 70.0, 2.0)
        n3, n4 = len(per_port(ev, 3)), len(per_port(ev, 4))
        rep.check("T6d both ports at once (100 Hz and 70 Hz, rising): about 200 and 140 edges, no overflow",
                  abs(n3 - 200) <= 6 and abs(n4 - 140) <= 6 and not any(e.get("overflow") for e in ev), f"{n3} / {n4}")
        # under the cap: both edges at 80 % of the budget
        under = under_cap_hz()
        before = ctl.get_dio34()["overflow"]
        ev = capture("both", "off", under, 0, 1.0)
        n3 = len(per_port(ev, 3))
        rep.check(f"T8a {2 * under:.0f} edges/s (under the {cap_per_s():.0f}/s cap): all logged, no overflow, nothing dropped",
                  abs(n3 - 2 * under) <= 0.03 * 2 * under and not any(e.get("overflow") for e in ev) and ctl.get_dio34()["overflow"] == before and consecutive([e["count"] for e in per_port(ev, 3)]),
                  f"{n3} edges")
        # over the cap: 5 kHz both edges = 10 000 edges/s (the firmware accepts cap_per_s() of them)
        t0 = time.monotonic()
        ev = capture("both", "off", 5000.0, 0, 1.0)
        resp_ms = None
        t1 = time.monotonic()
        after = ctl.get_dio34()
        resp_ms = (time.monotonic() - t1) * 1000
        markers = [e for e in ev if e.get("overflow")]
        ts = unwrap([e["t_us"] for e in per_port(ev, 3)])
        worst = max_in_window(ts, THROTTLE_US) if ts else 0
        rep.check("T8b 10 000 edges/s: overflow markers are written", len(markers) > 0, f"{len(markers)} markers, {len(ts)} edges accepted in {time.monotonic() - t0:.1f} s")
        rep.check(f"T8c edges are still accepted, never more than {WINDOW_BUDGET} in any 10 ms", 0 < worst <= WINDOW_BUDGET, f"worst window {worst}")
        rep.check("T8d GET_DIO34 overflow count equals the last marker's episode number", bool(markers) and after["overflow"] == markers[-1]["episodes"], f"{after['overflow']} vs {markers[-1]['episodes'] if markers else None}")
        rep.check("T8e marker episode numbers increase by one", all((b["episodes"] - a["episodes"]) & 0xFFFF == 1 for a, b in zip(markers, markers[1:])))
        rep.check("T8f the controller still answers within 100 ms afterwards", resp_ms is not None and resp_ms < 100, f"{resp_ms:.1f} ms")
        ev = capture("both", "off", 100.0, 0, 1.0)
        rep.check("T8g logging recovers: 100 Hz afterwards gives about 200 edges, no new overflow",
                  abs(len(per_port(ev, 3)) - 200) <= 6 and not any(e.get("overflow") for e in ev) and consecutive([e["count"] for e in per_port(ev, 3)]),
                  f"{len(per_port(ev, 3))} edges")
        # during a running pattern (SD reads)
        if a.pattern_id:
            ctl.configure(MODE_INPUTS, "rising", "off")
            ctl.drain()
            ctl.trial(a.pattern_id, a.fps)
            time.sleep(0.3)
            ad3.square(0, 200.0)
            events, t_end = [], time.monotonic() + 5.0
            while time.monotonic() < t_end:
                events += ctl.drain()
                time.sleep(0.02)
            ad3.gen_off(0)
            ctl.stop()
            events += ctl.drain()
            ts = unwrap([e["t_us"] for e in per_port(events, 3)])
            step = [b - a for a, b in zip(ts, ts[1:])]
            ovf = any(e.get("overflow") for e in events)
            rep.check(f"T10b 200 Hz edges for 5 s while pattern {a.pattern_id} plays at {a.fps} fps: about 1000 edges, no overflow, none lost",
                      abs(len(ts) - 1000) <= 10 and not ovf and consecutive([e["count"] for e in per_port(events, 3)]), f"{len(ts)} edges, overflow {ovf}")
            if step:
                dev = max(abs(s - 5000) for s in step)
                rep.check("T10c period stays within 100 us of 5000 us during SD reads", dev <= 100, f"max deviation {dev} us", max_dev_us=dev)
        else:
            rep.skip("T10b edges during a running pattern", "pass --pattern-id N (an SD pattern slot) to run it")
    finally:
        try:
            ad3.close()
        finally:
            ctl.configure(MODE_INPUTS)


def sample_load(ctl, seconds: float, tick=None, tick_s: float = 0.25) -> list[dict]:
    """Every NEW load window published during `seconds` (the firmware publishes one per ~1 s).
    `tick()` is called every `tick_s` meanwhile (the work whose cost is being measured)."""
    out, last, t_end, t_read = [], None, time.monotonic() + seconds, 0.0
    while time.monotonic() < t_end:
        if tick:
            tick()
        now = time.monotonic()
        if now - t_read >= 0.25:
            t_read = now
            s = ctl.load()
            if s and s["windows"] and s["windows"] != last:
                if last is not None:  # the first read is a window that started before this measurement
                    out.append(s)
                last = s["windows"]
        time.sleep(tick_s if tick else 0.05)
    return out


def load_line(samples: list[dict]) -> str:
    if not samples:
        return "no window completed"
    mean = lambda k: sum(s[k] for s in samples) / len(samples) / 10
    return (f"busy mean {mean('busy'):.1f} % max {max(s['busy'] for s in samples) / 10:.1f} % · "
            + " · ".join(f"{k} {mean(k):.1f} %" for k in LOAD_SECTIONS)
            + f" · interrupts {mean('isr'):.1f} % · loops/s min {min(s['loops'] for s in samples)} · {len(samples)} windows")


def load_data(samples: list[dict]) -> dict:
    if not samples:
        return {}
    mean = lambda k: round(sum(s[k] for s in samples) / len(samples) / 10, 2)
    return {"busy_mean_pct": mean("busy"), "busy_max_pct": max(s["busy"] for s in samples) / 10, "display_mean_pct": mean("display"),
            "commands_mean_pct": mean("commands"), "background_mean_pct": mean("background"), "isr_mean_pct": mean("isr"),
            "loops_min": min(s["loops"] for s in samples), "windows": len(samples)}


def stage_load(ctl, rep, a):
    """Controller CPU load ESTIMATE (firmware feat/cpu-load-monitor). Nothing connected to the BNCs."""
    first = ctl.load()
    if first is None:
        rep.skip("L0 load estimate", "this firmware has no GET_HEALTH ver 6 load tail; nothing sent beyond GET_HEALTH")
        return
    ctl.stop()
    time.sleep(1.2)
    idle = sample_load(ctl, 4.0)
    rep.note("L1 idle (display stopped)", load_line(idle), **load_data(idle))
    rep.check("L1a at least two windows completed in 4 s", len(idle) >= 2, f"{len(idle)}")
    if not idle:
        return
    rep.check("L1b idle windows are about 1 s long", all(900 <= s["window_ms"] <= 1200 for s in idle), str([s["window_ms"] for s in idle]))
    rep.check("L1c the five sections add up to busy (within 0.5 %)", all(abs(sum(s[k] for k in LOAD_SECTIONS) - s["busy"]) <= 5 for s in idle))
    rep.check("L1d idle controller is under 30 % busy", max(s["busy"] for s in idle) < 300, f"max {max(s['busy'] for s in idle) / 10:.1f} %")
    rep.check("L1e the idle loop spins freely (over 1000 passes/s)", min(s["loops"] for s in idle) > 1000, f"{min(s['loops'] for s in idle)}")
    rep.check("L1f the since-boot peak is at least the current value", all(s["busy_max"] >= s["busy"] for s in idle))
    idle_disp = sum(s["display"] for s in idle) / len(idle)
    idle_loops = sum(s["loops"] for s in idle) / len(idle)

    if a.pattern_id:
        try:
            ctl.trial(a.pattern_id, a.fps)
            time.sleep(1.2)
            run = sample_load(ctl, 6.0)
        finally:
            ctl.stop()  # the trial has no duration: never leave it running
        rep.note(f"L2 pattern {a.pattern_id} at {a.fps} fps", load_line(run), **load_data(run))
        rep.check("L2a a running pattern raises the display share", bool(run) and sum(s["display"] for s in run) / len(run) > idle_disp,
                  f"{sum(s['display'] for s in run) / max(1, len(run)) / 10:.1f} % vs idle {idle_disp / 10:.1f} %")
        rep.check("L2b and slows the loop", bool(run) and min(s["loops"] for s in run) < idle_loops)
        rep.check("L2c no window was dropped", bool(run) and run[-1]["dropped"] == idle[-1]["dropped"])
        time.sleep(1.2)
        back = sample_load(ctl, 3.0)
        rep.check("L2d load returns to the idle value after STOP (within 5 points)",
                  bool(back) and abs(back[-1]["busy"] - idle[-1]["busy"]) <= 50, f"{back[-1]['busy'] / 10:.1f} %" if back else "no window")
    else:
        rep.skip("L2 running pattern", "no --pattern-id (use --fps 500 for the high-rate case)")

    if ctl.firmware_flags() & FW_FLAG_TELEMETRY:
        # What does draining the event ring cost? Same health reads in both arms; only the 0xA9 rate differs.
        ctl.telemetry(True)
        ctl.drain()
        arms = {}
        for ms in (100, 10):
            state = {"ack": NO_ACK}

            def tick():
                b = ctl.poll(state["ack"])
                if b["records"]:
                    state["ack"] = b["records"][-1]["seq"]

            time.sleep(1.2)
            arms[ms] = sample_load(ctl, 5.0, tick=tick, tick_s=ms / 1000)
            rep.note(f"L3 event ring read every {ms} ms (display stopped)", load_line(arms[ms]), **load_data(arms[ms]))
        if arms[100] and arms[10]:
            d = (sum(s["busy"] for s in arms[10]) / len(arms[10]) - sum(s["busy"] for s in arms[100]) / len(arms[100])) / 10
            rep.check("L3a the 10 ms preset costs less than 20 points of load over the 100 ms one", d < 20, f"{d:+.1f} points", delta_points=d)
    else:
        rep.skip("L3 event-ring polling cost", "firmware has no telemetry ring")


def stage_loadedges(ctl, rep, a):
    """Load and loop rate with Digital IO 3 edge logging at the rate cap. Needs BOTH firmware
    features in one build (load estimate + Digital IO 3/4) and the AD3 on Digital IO 3."""
    if ctl.load() is None:
        rep.skip("L4 edge logging at the rate cap", "this firmware has no load estimate")
        return
    start_state(ctl)  # inputs BEFORE any cable goes on
    ad3 = AD3()
    try:
        if not ad3_checked_connect(ad3, a.yes):
            rep.check("T0 AD3 generator levels are 0–5 V", False)
            return
        if ctl.get_dio34()["mode"] != MODE_INPUTS:
            raise RuntimeError("the pair is not in input mode — refusing to drive it")
        ctl.configure(MODE_INPUTS, "both", "off")
        ctl.drain()
        time.sleep(1.2)
        base = sample_load(ctl, 4.0, tick=ctl.drain, tick_s=0.02)
        rep.note("L4 edge logging on, no signal", load_line(base), **load_data(base))
        before = ctl.get_dio34()["overflow"]
        ad3.square(0, 5000.0)  # 10 000 edges/s: the firmware accepts cap_per_s() of them and marks the rest
        time.sleep(1.2)
        capped = sample_load(ctl, 5.0, tick=ctl.drain, tick_s=0.02)
        ad3.gen_off(0)
        rep.note("L4 edge logging at the rate cap (5 kHz, both edges)", load_line(capped), **load_data(capped))
        rep.check("L4a the input really was over the cap (overflow episodes counted)", ctl.get_dio34()["overflow"] > before)
        rep.check("L4b the loop keeps running (over 1000 passes/s)", bool(capped) and min(s["loops"] for s in capped) > 1000,
                  f"{min(s['loops'] for s in capped) if capped else 0}/s vs {min(s['loops'] for s in base) if base else 0}/s without signal")
        rep.check("L4c windows stay about 1 s", bool(capped) and all(s["window_ms"] <= 1500 for s in capped), str([s["window_ms"] for s in capped]))
        time.sleep(1.2)
        after = sample_load(ctl, 3.0, tick=ctl.drain, tick_s=0.02)
        rep.check("L4d load returns to the no-signal value (within 5 points)", bool(after) and bool(base) and abs(after[-1]["busy"] - base[-1]["busy"]) <= 50,
                  f"{after[-1]['busy'] / 10:.1f} % vs {base[-1]['busy'] / 10:.1f} %" if after and base else "no window")
    finally:
        ad3.close()
        ctl.configure(MODE_INPUTS)


def stage_rows(ctl, rep, a):
    """Active panel rows: set, verify, stream, refuse, restore. Changes the controller's stored
    setting and puts back what it found (rows 0 = erase when nothing was stored)."""
    ver = ctl.firmware_ver()
    if ver < 2:
        rep.check("R0 firmware reports the row setting (0xCB ver >= 2)", False, f"ver {ver}: nothing else sent")
        return
    ctl.stop()
    before = ctl.get_rows()
    active, build, cols, source = before
    rep.check("R1a GET_ACTIVE_ROWS is valid", 1 <= active <= build and cols > 0 and source in (0, 1, 2),
              f"{active} of {build} rows x {cols} cols, {ROWS_SOURCE[source] if source < 3 else source}")
    rep.check("R1b 0xCB rows = the active rows", ctl.firmware_geometry() == (active, cols), str(ctl.firmware_geometry()))
    if build < 2:
        rep.skip("R2-R6", "this build has one panel row")
        return
    want = a.rows if a.rows else (3 if build >= 4 else build - 1)
    if not 1 <= want < build:
        rep.check("R2 --rows is below the build rows", False, f"--rows {want}, build {build}")
        return
    other = build  # a frame size that must be refused at `want` rows
    ask(f"STAGE rows — this stores {want} of {build} panel rows in the controller, streams dark frames, "
        f"then restores {'the stored ' + str(active) if source == 1 else 'no stored setting (' + str(active) + ' rows)'}. "
        "Nothing needs to be connected.", a.yes)
    try:
        st, _, payload = ctl.set_rows(want)
        rep.check(f"R2a SET_ACTIVE_ROWS {want} accepted, reply names the new state", st == 0 and tuple(payload) == (want, build, cols, 1), f"status {st} {tuple(payload)}")
        rep.check("R2b GET_ACTIVE_ROWS reads it back as stored", ctl.get_rows() == (want, build, cols, 1), str(ctl.get_rows()))
        rep.check(f"R2c 0xCB rows = {want}", ctl.firmware_geometry() == (want, cols), str(ctl.firmware_geometry()))
        rep.check(f"R3a a {want}-row frame ({want * cols} panels, 16 levels) is shown", ctl.stream_dark(want * cols) == 0)
        ctl.stop()
        rep.check(f"R3b a {want}-row frame at 2 levels is shown", ctl.stream_dark(want * cols, gs16=False) == 0)
        ctl.stop()
        rep.check(f"R5 a {other}-row frame ({other * cols} panels) is refused", ctl.stream_dark(other * cols) != 0)
        ctl.stop()
        ctl.ok(ALL_ON)  # lights the active rows; the setting must not change while the display runs
        st, _, payload = ctl.set_rows(want)
        rep.check("R4 SET_ACTIVE_ROWS refused while the display runs (all-on)", st != 0, repr(payload))
        ctl.stop()
        st, _, payload = ctl.set_rows(build + 1)
        rep.check(f"R6a rows {build + 1} refused", st != 0, repr(payload))
        rep.check("R6b a refused command changes nothing", ctl.get_rows() == (want, build, cols, 1), str(ctl.get_rows()))
    finally:
        ctl.stop()
        st, _, payload = ctl.set_rows(active if source == 1 else 0)
        now = ctl.get_rows()
        good = st == 0 and (now == before if source != 2 else now[:3] == before[:3])
        rep.check("R7 the setting found at the start is restored", good, f"before {before}, now {now}")
        if not good:
            print(f"!! the controller is NOT as it was: before {before}, now {now}. Fix it in the Studio (Controller ▾ → Panel rows).", file=sys.stderr)


STAGES = {"rows": stage_rows, "load": stage_load, "loadedges": stage_loadedges, "absent": stage_absent, "nocable": stage_nocable, "scope": stage_scope, "loopback": stage_loopback, "ad3gen": stage_ad3gen}


def selftest() -> int:
    def rec(seq, t, kind, code, arg):
        body = struct.pack("<BIIBBH", REC_STATE, seq, t, kind, code, arg)
        return bytes([len(body) + 1]) + body

    recs = rec(5, 4_999_960, 15, 0x83, 41) + rec(6, 5_000_460, 15, 0x03, 42) + rec(7, 5_000_500, 15, 0x84, 65535) \
        + rec(8, 5_010_000, 15, 0x40, 2) + rec(9, 5_010_100, 7, 0, 3)
    payload = struct.pack("<IIHIBBH", 5_050_000, 5, 5, 0, 0, 1, 0) + recs
    ev = dio_events(parse_block(payload))
    want = [
        {"seq": 5, "t_us": 4_999_960, "port": 3, "level": 1, "count": 41, "lag_us": 50_040},
        {"seq": 6, "t_us": 5_000_460, "port": 3, "level": 0, "count": 42, "lag_us": 49_540},
        {"seq": 7, "t_us": 5_000_500, "port": 4, "level": 1, "count": 65535, "lag_us": 49_500},
        {"seq": 8, "t_us": 5_010_000, "overflow": True, "episodes": 2, "lag_us": 40_000},
    ]
    health6 = bytes([6]) + bytes(113) + struct.pack("<HHH5HIHHH", 137, 612, 41, 9, 20, 95, 11, 2, 70123, 1004, 3600, 1)
    checks = [
        ("decoder: three edges and one overflow marker", ev == want),
        ("edges byte packing", edges_byte("both", "rising") == 0x07 and edges_byte("off", "falling") == 0x08),
        ("consecutive counts across the u16 wrap", consecutive([65534, 65535, 0, 1]) and not consecutive([1, 3])),
        ("window count", max_in_window([0, 1, 2, 9_999, 10_000, 10_001], 10_000) == 4),
        ("clock unwrap", unwrap([U32 - 10, 5]) == [U32 - 10, U32 + 5]),
        ("cap, test rate and pacing follow the window budget", (cap_per_s(), under_cap_hz(), round(pace_s() * 1000, 3)) == (1000.0, 400.0, 3.0)),
        ("load tail of a GET_HEALTH ver 6 reply", parse_load(health6) == {
            "busy": 137, "busy_max": 612, "isr": 41, "input": 9, "commands": 20, "display": 95, "background": 11,
            "output": 2, "loops": 70123, "window_ms": 1004, "windows": 3600, "dropped": 1}),
        ("ver 5 reply, short reply, and 140 B with ver 5 have no load",
         parse_load(health6[:114]) is None and parse_load(health6[:139]) is None and parse_load(bytes([5]) + health6[1:]) is None),
        ("dark stream frame: size and parity", len(dark_frame(30)) == 4 + 30 * 203 and len(dark_frame(40, gs16=False)) == 4 + 40 * 53
         and sum(bin(x).count("1") for x in dark_frame(1)[4:]) % 2 == 0 and sum(bin(x).count("1") for x in dark_frame(1, False)[4:]) % 2 == 0),
        ("load summary line", "busy mean 13.7 % max 13.7 %" in load_line([parse_load(health6)]) and load_line([]) == "no window completed"),
    ]
    bad = 0
    for name, ok in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
        bad += 0 if ok else 1
    return 1 if bad else 0


def ad3_checked_connect(ad3, yes: bool) -> bool:
    """Check the generator is 0-5 V on the scope BEFORE the controller is connected, then ask for the cables."""
    ask("Do NOT connect the controller yet. Wire AD3 W1 to scope 1+ and W2 to scope 2+ (1- and 2- to AD3 GND). "
        "The script checks the generator levels first.", yes)
    ad3.square(0, 1000)
    ad3.square(1, 1000)
    time.sleep(0.1)
    data = ad3.capture(1e5, 8192)
    ad3.gen_off(0)
    ad3.gen_off(1)
    lo, hi = min(min(d) for d in data), max(max(d) for d in data)
    print(f"  generator levels: min {lo:.2f} V, max {hi:.2f} V")
    if not (lo >= -0.4 and 4.0 <= hi <= 5.4):
        print("  Not 0-5 V: do not connect it to the controller.")
        return False
    ask("Now connect W1 (with 1+) to Digital IO 3 and W2 (with 2+) to Digital IO 4, BNC center; AD3 GND to the BNC "
        "shell. A 330 ohm series resistor in each signal lead is recommended.", yes)
    return True


def generator(hz: float, yes: bool) -> int:
    """AD3 only (the Studio owns the serial port): a 0-5 V square on W1 and W2 for the Studio checks."""
    ad3 = AD3()
    try:
        ask("GENERATOR — in the Studio, Digital IO 3/4 must show Inputs. Wire AD3 W1 to scope 1+ and W2 to scope 2+ "
            "(1- and 2- to AD3 GND), controller NOT connected yet. The script checks the levels first.", yes)
        ad3.square(0, 1000)
        ad3.square(1, 1000)
        time.sleep(0.1)
        data = ad3.capture(1e5, 8192)
        ad3.gen_off(0)
        ad3.gen_off(1)
        lo, hi = min(min(d) for d in data), max(max(d) for d in data)
        print(f"  generator levels: min {lo:.2f} V, max {hi:.2f} V")
        if not (lo >= -0.4 and 4.0 <= hi <= 5.4):
            print("  Not 0-5 V: do not connect it to the controller.")
            return 1
        ask("Now connect W1 (with 1+) to Digital IO 3 and W2 (with 2+) to Digital IO 4, BNC center; AD3 GND to the "
            "BNC shell.", yes)
        ad3.square(0, hz)
        ad3.square(1, hz)
        input(f"  {hz:g} Hz running on both ports. Press Enter to stop. ")
    finally:
        ad3.close()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", help="controller USB serial device, e.g. /dev/cu.usbmodem216096301")
    ap.add_argument("--stage", choices=list(STAGES), action="append", help="stage to run (repeatable)")
    ap.add_argument("--pattern-id", type=int, default=0, help="SD pattern slot (1-based) for the running-pattern checks")
    ap.add_argument("--fps", type=int, default=100, help="frame rate for the running-pattern checks (default 100; use 500 with --stage load)")
    ap.add_argument("--window-budget", type=int, default=WINDOW_BUDGET,
                    help=f"firmware DioPair::kWindowBudget, edges accepted per 10 ms on both ports together (default {WINDOW_BUDGET})")
    ap.add_argument("--rows", type=int, default=0,
                    help="--stage rows: the row count to test (default 3 on a 4-row build, else build rows - 1)")
    ap.add_argument("--single-port", type=int, choices=(3, 4),
                    help="loopback stage without a BNC tee: the cable goes from Digital IO 1 to this port only (run once per port)")
    ap.add_argument("--two-cables", action="store_true",
                    help="loopback stage without a BNC tee: Digital IO 1 -> Digital IO 3 and Digital IO 2 -> Digital IO 4")
    ap.add_argument("--report", help="write the results as JSON to this file")
    ap.add_argument("--yes", action="store_true", help="do not wait for Enter at the wiring prompts (cables already in place)")
    ap.add_argument("--selftest", action="store_true", help="decoder self-check, no hardware")
    ap.add_argument("--gen", type=float, metavar="HZ", help="AD3 only: 0-5 V square at HZ on W1 and W2 until Enter (for the Studio checks; no --port)")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.single_port and a.two_cables:
        ap.error("--single-port and --two-cables are different wirings; give one")
    if not 2 <= a.window_budget <= 64:
        ap.error("--window-budget must be 2 to 64")
    globals()["WINDOW_BUDGET"] = a.window_budget  # every rate and pace below derives from it
    if a.gen:
        if not 0 < a.gen <= 20000:
            ap.error("--gen takes 0 < HZ <= 20000")
        return generator(a.gen, a.yes)
    if not a.port or not a.stage:
        ap.error("--port and at least one --stage are required (or --selftest)")
    try:
        ctl = Controller(a.port)
    except ImportError:
        print("pyserial is not installed for this Python (pip install pyserial).", file=sys.stderr)
        return 2
    rep = Report()
    label, flags, crashed = "unknown", 0, None
    try:
        label = ctl.firmware_label()
        flags = ctl.firmware_flags()
        print(f"controller: {label}")
        if "absent" in a.stage:
            if a.stage != ["absent"]:
                print("--stage absent must be run alone.", file=sys.stderr)
                return 2
            stage_absent(ctl, rep, a)
        elif "rows" in a.stage:
            if a.stage != ["rows"]:
                print("--stage rows must be run alone.", file=sys.stderr)
                return 2
            print("\n=== stage rows ===")  # needs only 0xCB ver >= 2, not Digital IO 3/4
            stage_rows(ctl, rep, a)
        elif a.stage == ["load"]:
            print("\n=== stage load ===")  # needs only GET_HEALTH ver 6, not Digital IO 3/4
            stage_load(ctl, rep, a)
        elif not flags & FW_FLAG_DIO34:
            print("This firmware does not advertise Digital IO 3/4 (0xCB flags bit 7). Nothing sent. Use --stage absent.", file=sys.stderr)
            return 2
        elif not flags & FW_FLAG_TELEMETRY:
            print("This firmware has no telemetry ring (0xCB flags bit 2).", file=sys.stderr)
            return 2
        else:
            s = ctl.get_dio34()
            if not s["present"]:
                print("GET_DIO34 says this board build has no Digital IO 3/4 (present = 0). Nothing to test.", file=sys.stderr)
                return 2
            for name in a.stage:
                print(f"\n=== stage {name} ===")
                STAGES[name](ctl, rep, a)
    except KeyboardInterrupt:
        crashed = "interrupted"
    except Exception as e:  # keep the report: it is most useful when a stage dies
        crashed = f"{type(e).__name__}: {e}"
        rep.check("stage ran to the end", False, crashed)
    finally:
        if "absent" not in (a.stage or []):
            cleanups = [ctl.stop]  # no pattern left running, whatever the firmware has
            if flags & FW_FLAG_DIO34:
                cleanups.append(lambda: ctl.set_dio34(MODE_INPUTS, 0))  # pair back to inputs
            for cleanup in cleanups:
                try:
                    cleanup()
                except Exception:
                    pass
        ctl.close()
    if crashed:
        print(f"\nSTOPPED: {crashed}", file=sys.stderr)
    print(f"\n{sum(1 for r in rep.rows if r['result'] == 'PASS')} passed, {rep.failures} failed, "
          f"{sum(1 for r in rep.rows if r['result'] == 'SKIP')} skipped")
    if a.report:
        with open(a.report, "w") as f:
            json.dump({"controller": label, "stages": a.stage, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "results": rep.rows}, f, indent=1)
        print(f"report: {a.report}")
    return 1 if rep.failures or crashed else 0


if __name__ == "__main__":
    sys.exit(main())
