#!/usr/bin/env python3
"""The harness's own process bookkeeping (tests/test_ros2_poc.py: Proc, report_dead), without a graph.

The harness kills and restarts processes on purpose, so "this one exited on its own" has to
survive a restart, must not fire for a kill the harness made, and must come with the right part
of a log file that several launches share. Real subprocesses, about two seconds.

    pixi run test-harness-procs
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_ros2_poc as H  # noqa: E402

PY = sys.executable
SLEEP = [PY, "-c", "import time; print('running', flush=True); time.sleep(60)"]
failed = 0


def ok(name: str, cond: bool, info: object = "") -> None:
    global failed
    failed += 0 if cond else 1
    print(f"{'PASS' if cond else 'FAIL'}  {name}{'' if cond else f' — {info}'}")


def exits(code: int, say: str = "") -> list[str]:
    return [PY, "-c", f"import sys; {'print(' + repr(say) + ', flush=True); ' if say else ''}sys.exit({code})"]


def wait_exit(pr: "H.Proc", timeout: float = 10.0) -> None:
    pr.p.wait(timeout)


def quiet_report(procs: list, when: str) -> tuple[str, str]:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        detail = H.report_dead(procs, when)
    return detail, err.getvalue()


def main() -> int:
    started: list = []

    def proc(name: str, argv: list[str]) -> "H.Proc":
        pr = H.Proc(name, argv, logdir)
        started.append(pr)
        return pr.start()

    with tempfile.TemporaryDirectory(prefix="harness-procs-") as d:
        logdir = Path(d)
        try:
            run_cases(proc, logdir)
        finally:  # also after an exception: no sleeping children, no open logs under the temp dir
            for pr in started:
                pr.stop()
                pr.log.close()

    print(f"\n{'all passed' if not failed else f'{failed} FAILED'}")
    return 1 if failed else 0


def run_cases(proc, logdir: Path) -> None:
    # 1. an exit on its own is reported once, with its code and its log
    a = proc("a", exits(17, "first launch failed"))
    wait_exit(a)
    deaths = a.take_deaths()
    ok("an exit on its own is reported with its code and log", deaths == [(17, ["first launch failed"])], deaths)
    ok("and only once", a.take_deaths() == [], "reported again")

    # 2. the restart case: the first launch dies unreported, the harness restarts the process
    b = proc("b", exits(17, "first launch failed"))
    wait_exit(b)
    ok("kill9() on a process that already exited returns False", b.kill9() is False)
    b.argv = SLEEP
    b.start()
    time.sleep(0.5)
    deaths = b.take_deaths()
    ok("a restart does not erase the earlier unexpected exit", deaths == [(17, ["first launch failed"])], deaths)
    ok("kill9() on a running process returns True", b.kill9() is True)
    ok("a kill the harness made is not a death", b.take_deaths() == [], "reported")

    # 3. a relaunch that dies silently is not given the previous launch's log lines
    c = proc("c", exits(3, "old launch said this"))
    wait_exit(c)
    c.take_deaths()
    c.argv = exits(5)
    c.start()
    wait_exit(c)
    deaths = c.take_deaths()
    ok("a silent relaunch reports an empty log, not the earlier launch's", deaths == [(5, [])], deaths)

    # 4. stop() is the harness's doing too
    e = proc("e", SLEEP)
    time.sleep(0.3)
    e.stop()
    ok("a process the harness stopped is not a death", e.take_deaths() == [], "reported")

    # 5. a log that cannot be read is said so; nothing raises
    f = proc("f", exits(9, "x"))
    wait_exit(f)
    real_log = f.log

    class Gone:
        name = str(logdir / "missing" / "f.log")

        def flush(self) -> None: ...
        def close(self) -> None: ...

    f.log = Gone()
    try:
        deaths = f.take_deaths()
    except Exception as exc:  # the report must never be the thing that fails
        deaths = [("raised", [repr(exc)])]
    f.log = real_log
    ok("an unreadable log does not raise and is said so",
       len(deaths) == 1 and deaths[0][0] == 9 and len(deaths[0][1]) == 1 and deaths[0][1][0].startswith("(log unavailable: "), deaths)

    # 5b. the process exits by itself just before the harness's signal reaches it (POSIX can tell)
    if H.os.name == "posix":
        r = proc("r", [PY, "-c", "import sys, time; time.sleep(0.4); sys.exit(17)"])
        r._signal = lambda sig: r.p.wait(10)  # the signal arrives too late: the child is gone by then
        ok("kill9() that lost the race to a natural exit returns False", r.kill9() is False)
        deaths = r.take_deaths()
        ok("and that exit is reported", [rc for rc, _ in deaths] == [17], deaths)

    # 6. a large log: only its end is read, and the last line is there
    big = [PY, "-c", "import sys\nfor i in range(20000): print('line %06d ' % i + 'x' * 40)\nprint('the cause', flush=True); sys.exit(2)"]
    g = proc("g", big)
    wait_exit(g, 30)
    deaths = g.take_deaths()
    tail = deaths[0][1] if deaths else []
    ok("a large log: the tail ends with the last line and is bounded",
       bool(tail) and tail[-1] == "the cause" and sum(len(l) + 1 for l in tail) <= H.DEAD_LOG_BYTES + 64, (len(tail), tail[-1:] if tail else None))

    # 7. report_dead: names and codes first, the log printed, nothing when nobody died
    h1 = proc("h1", exits(1, "OSError: no port"))
    h2 = proc("h2", exits(4, "ImportError: nothing"))
    h3 = proc("h3", SLEEP)
    wait_exit(h1)
    wait_exit(h2)
    detail, printed = quiet_report([h1, h2, h3], "during start-up")
    ok("report_dead names every dead process before the log lines",
       detail.startswith("h1 (code 1), h2 (code 4) — ") and "OSError: no port" in detail and "h3" not in detail, detail)
    ok("report_dead prints each log under a DEAD line",
       printed.count("  DEAD  ") == 2 and "| OSError: no port" in printed and "| ImportError: nothing" in printed, printed)
    detail, printed = quiet_report([h1, h2, h3], "later")
    ok("report_dead is silent when nothing new died", detail == "" and printed == "", (detail, printed))


if __name__ == "__main__":
    raise SystemExit(main())
