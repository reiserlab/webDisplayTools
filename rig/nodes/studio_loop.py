#!/usr/bin/env python3
"""studio_loop.py: a soak of the whole Studio. It starts runs one after another.

The Studio page must be in remote-control mode (Run tab, "Remote control"). Every run goes
through the page's own run path, as a run from its button does; this program only asks for
the next one when the last has ended, and keeps one line per run.

    pixi run remote-loop -- protocols/short_test.yaml --runs 200
    pixi run remote-loop -- a.yaml b.yaml --hours 12 --log soak.jsonl      # a, b, a, b, …
    pixi run remote-loop -- a.yaml --hours 1 --ws                          # without ROS

It ends after --runs or --hours, whichever comes first, and with Ctrl-C (the active run is
stopped). A run that is not `done`, or that is done with step errors, is a failure: the loop
ends there, unless --keep-going is given. Exit code: 0 when every run was clean, 1 when one
was not, 2 when the gateway could not be reached, 130 after Ctrl-C.

For a soak of the controller alone, without the page, use the Python library arena_interface.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from itertools import cycle

from studio_remote import DEFAULT_URL, StudioRemote, StudioRemoteError, _ws_flag


def run_line(n: int, name: str, status: dict, seconds: float) -> dict:
    """What is kept of one run."""
    summary = status.get("summary") or {}
    errors = summary.get("errors") or 0
    return {"n": n, "t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "protocol": name, "state": status.get("state"),
            "clean": status.get("state") == "done" and not errors, "errors": errors, "seconds": round(seconds, 1),
            "detail": status.get("detail"), "bag": status.get("bag")}


def loop(studio, protocols, runs=None, hours=None, pause_s=1.0, keep_going=False, intent="test", metadata=None, on_run=None) -> list[dict]:
    """Start runs until `runs` or `hours` is reached, or one is not clean. → one dict per run."""
    lines: list[dict] = []
    end = None if hours is None else time.monotonic() + hours * 3600
    for protocol in cycle(protocols):
        if runs is not None and len(lines) >= runs:
            break
        if lines:
            time.sleep(pause_s if end is None else max(0.0, min(pause_s, end - time.monotonic())))
        if end is not None and time.monotonic() >= end:
            break
        t0 = time.monotonic()
        status = studio.run(protocol, intent=intent, metadata=metadata)
        line = run_line(len(lines) + 1, str(protocol), status, time.monotonic() - t0)
        lines.append(line)
        if on_run:
            on_run(line)
        if not line["clean"] and not keep_going:
            break
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("protocol", nargs="+", help="protocol YAML file(s), run in turn")
    ap.add_argument("--runs", type=int, help="how many runs")
    ap.add_argument("--hours", type=float, help="for how long; the last run is finished")
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between two runs (default 1)")
    ap.add_argument("--keep-going", action="store_true", help="go on after a run that was not clean")
    ap.add_argument("--experiment", action="store_true", help="recorded runs (need --experimenter and --genotype); default: test runs")
    ap.add_argument("--experimenter")
    ap.add_argument("--genotype")
    ap.add_argument("--log", help="a file that gets one JSON line per run (appended)")
    ap.add_argument("--ws", metavar="URL", help=f"the gateway's WebSocket instead of ROS 2 (URL optional; default {DEFAULT_URL})")
    a = ap.parse_args(_ws_flag(list(sys.argv[1:] if argv is None else argv)))
    if a.runs is None and a.hours is None:
        ap.error("give --runs or --hours")
    metadata = {k: v for k, v in (("experimenter", a.experimenter), ("genotype", a.genotype)) if v is not None}
    log = open(a.log, "a", encoding="utf-8") if a.log else None  # noqa: SIM115 (open for the whole loop)
    bad = 0
    count = 0

    def on_run(line: dict) -> None:
        nonlocal bad, count
        count += 1
        bad += not line["clean"]
        print(f"run {line['n']}: {line['state']}" + ("" if line["clean"] else f" ({line['detail'] or 'not clean'})") + f", {line['seconds']} s, {line['protocol']}", flush=True)
        if log:
            log.write(json.dumps(line) + "\n")
            log.flush()

    studio = StudioRemote(transport="ws" if a.ws else "ros", url=a.ws or DEFAULT_URL, client="studio_loop.py")
    code = None
    try:
        loop(studio, a.protocol, a.runs, a.hours, a.pause, a.keep_going, "experiment" if a.experiment else "test", metadata, on_run)
    except KeyboardInterrupt:
        code = 130
    except (StudioRemoteError, TimeoutError, FileNotFoundError, ValueError) as exc:
        print(f"[studio_loop] {exc}", file=sys.stderr)
        code = 2
    finally:
        studio.close()
        if log:
            log.close()
    print(f"{count} runs, {bad} not clean")
    return code if code is not None else (1 if bad else 0)


if __name__ == "__main__":
    raise SystemExit(main())
