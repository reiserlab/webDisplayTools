#!/usr/bin/env python3
"""daq_demo_sim.py — a stand-in for the Studio + controller of the DAQ demo (foxglove/ARENA-DAQ-DEMO.md).

Connects to the rig gateway like the Studio does (ws://127.0.0.1:8765) and streams the same rows
the Studio's Analog In tool and controller-load line send: a sine on Analog In 1, Analog Out
stepping every 5 s with Analog In 2 following it (a loopback), and a load that steps up every 20 s as if a pattern started (with
it: display frames, panel temperatures, the controller's uptime and slowest loop pass). For
checking the layout and the ROS side with no controller connected. The rows go as `live`
messages, which the gateway never records (also not into a log another client has open).

    pixi run daq-sim                    # 10 readings/s, 0.5 Hz sine, until Ctrl-C
    pixi run daq-sim -- --rate 50 --sine-hz 2 --seconds 30
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import time

import websockets


def ai_row(t: float, sine_hz: float, amp_mv: float) -> list:
    # Analog In 2 follows Analog Out, as with a loopback cable (plus a little ripple)
    return ["ai", int(time.time() * 1000), round(amp_mv * math.sin(2 * math.pi * sine_hz * t)), ao_mv(t) + round(8 * math.sin(40 * t)), 3]


def ao_mv(t: float) -> int:
    return (1000, 2500, 4000, 2500)[int(t // 5) % 4]   # a new level every 5 s


def cl_row(t: float) -> list:
    showing = int(t // 20) % 2 == 1
    display = 180 if showing else 0
    parts = [4, 12 if showing else 3, display, 6, 2]          # input, commands, display, background, output
    return ["cl", int(time.time() * 1000), sum(parts), 25 if showing else 8, *parts, 60000 if showing else 410000, 1000, int(t), 0]


async def run(args) -> int:
    async with websockets.connect(args.url) as ws:
        await ws.send(json.dumps({"type": "hello", "client": "daq_demo_sim", "v": 1}))
        t0 = time.monotonic()
        n, next_cl, frames = 0, 0.0, 0
        print(f"[daq-sim] streaming to {args.url}: {args.rate:g} readings/s, sine {args.sine_hz:g} Hz (Ctrl-C to stop)")
        while args.seconds <= 0 or time.monotonic() - t0 < args.seconds:
            t = time.monotonic() - t0
            rows = [ai_row(t, args.sine_hz, args.amp_mv)]
            if t >= next_cl:
                now, showing = int(time.time() * 1000), int(t // 20) % 2
                frames += 500 * showing                       # 500 display frames/s while "a pattern plays"
                warm = min(1.0, (t % 40) / 40) * 4            # the panels warm up, then start again
                rows += [cl_row(t), ["act", now, showing], ["rec", now, 0, ""], ["ao", now, ao_mv(t)],
                         ["hl", now, 3_600_000 + int(t * 1000), 900 if showing else 180, frames, frames // 10, frames % 96],
                         ["pt", now, round(30.5 + warm, 1), round(34.0 + warm, 1), round(32.4 + warm, 1), 18, 20] if showing
                         else ["pt", now, None, None, None, 0, 20]]
                next_cl += 1.0
            await ws.send(json.dumps({"type": "live", "rows": rows}, separators=(",", ":")))
            n += 1
            await asyncio.sleep(max(0.0, t0 + n / args.rate - time.monotonic()))
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="ws://127.0.0.1:8765")
    p.add_argument("--rate", type=float, default=10.0, help="Analog In readings per second (default: 10)")
    p.add_argument("--sine-hz", type=float, default=0.5, help="sine frequency on Analog In 1 (default: 0.5)")
    p.add_argument("--amp-mv", type=float, default=2000.0, help="sine amplitude in mV (default: 2000)")
    p.add_argument("--seconds", type=float, default=0.0, help="stop after this many seconds (default: run until Ctrl-C)")
    args = p.parse_args()
    if not 0.1 <= args.rate <= 200:
        p.error("--rate must be between 0.1 and 200 readings per second")
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
