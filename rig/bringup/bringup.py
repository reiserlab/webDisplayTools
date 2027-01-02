#!/usr/bin/env python3
"""bringup.py: test a G6 arena and learn what it can do (`pixi run bringup`, LAB-391).

    pixi run bringup                                  asks what to test, then asks what you have
    pixi run bringup -- --sim                         a simulated controller, no hardware
    pixi run bringup -- --port /dev/cu.usbmodemXXXX   a real controller
    pixi run bringup -- --list                        the checks, one line each
    pixi run bringup -- --list --markdown             the check table for review

The script asks what you have, runs every check it can, and writes into the rig's folder:

    <rigs dir>/<rig>/reports/<date_time>/report.html     checklist first, detail below
    <rigs dir>/<rig>/reports/<date_time>/bringup.json    the same results as data
    <rigs dir>/<rig>/reports/<date_time>/hardware.yaml   the hardware record of this run
    <rigs dir>/<rig>/reports/<date_time>/trace.jsonl     every command, written as it is sent
    <rigs dir>/<rig>/hardware.yaml                       the rig's hardware record: written
                                                         only with --save-record, and only by
                                                         a complete run with no failure

WITHOUT --display AND WITHOUT --kit THIS VERSION ONLY READS FROM THE CONTROLLER. It shows no
frame, drives no output and changes no setting, calibration or file. (The controller notes
every command it gets in its own log, in memory.) One check talks to the panels (the panel
identity query): on a real controller it runs only when you allow it, because a panel with old
firmware shows the code PE04 when it gets the query.

WITH --display (or a yes to the question at the start) the display checks run: the script
shows all-on at a dim range, its own test frames, and a test pattern from the SD card. It ends
every display (with Stop or all-off) and clears the panel reply counters. For the mode checks
it selects Standard, sets the refresh rate to 200 per second for a moment, and selects
Standard again. Nothing is stored. A display the script started is stopped on every way out,
also after Ctrl-C or a failed link, and Standard is selected again.
An output that is set to follow the display (Analog Out in frame-number mode, a Digital IO
port that gives a pulse per frame) follows these displays too.

WITH --kit plain (or a yes to the question at the start) the checks of the test kit without an
AD3 run, with or without --display: the script drives Analog Out (0 to 5 V) and the Digital IO
ports and reads them back over the kit's cables. Before and after each of these checks it
makes all four Digital IO ports inputs and sets Analog Out to 0 V, and reads that back; it
does the same on every way out. When it cannot confirm that, the run ends there. At the end
of a run in which no check of the kit failed and every cable was found, it gives Digital IO 1
and 2 the roles they had at the start (after a controller start: Digital IO 1 an output, low)
and reads all ports back; otherwise it puts no role back, and the ports that it made inputs
stay inputs. `--cabling` shows the cables.

The checks that need an AD3, calibrate or store are in the catalog (checks.toml) as planned.

It opens a serial port only when you name one with --port or pick one from the list it
shows. It never picks a port itself. It tests a real controller only after you say that the
arena is idle: it asks on a terminal, and without a terminal it needs --yes.

On a terminal the report opens in the browser when the run ends (--no-open: do not).

Exit status: 0 = no check failed and the run was whole, 1 = a check failed, or the run was
stopped early (the link failed or the arena was found in use), or --save-record was asked and
the rig's record could not be replaced, 2 = the script could not run.
Needs the lab's Python interface to the controller, arena_interface, and pyserial for a real
controller; `pixi run bringup` has both. Everything else is the standard library.
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import json
import os
import socket
import subprocess
import sys
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import checks  # noqa: E402
import report  # noqa: E402
import records  # noqa: E402
from link import LinkError, SerialLink, SimLink, list_serial_ports  # noqa: E402

EQUIPMENT = {
    "ad3": "an Analog Discovery 3 (AD3): recommended, it lets the script measure every output",
    "cable": "three BNC cables (to connect outputs to inputs)",
    "tee": "a BNC tee",
    "terminators": "two 50 ohm terminators or shorting caps",
    "meter": "a multimeter",
    "qwiic": "sensors on the Qwiic jack",
    "light-sensor": "a light sensor or a photodiode",
    "2p": "a 2P microscope (line clock)",
    "closed-loop": "FicTrac for closed loop",
}
DEFAULT_RIGS_DIR = Path.home() / "g6-rigs"


def script_version() -> str:
    try:
        sha = subprocess.run(["git", "-C", str(HERE), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        sha = ""
    return "bring-up, third version" + (f" (webDisplayTools {sha})" if sha else "")


def interface_version() -> str:
    """The Python interface this run talks through: its version and, when it was installed
    from git, the commit. The report names it, so a record says which library read the bytes."""
    try:
        from importlib import metadata

        dist = metadata.distribution("arena-interface")
        commit = ""
        try:
            commit = (json.loads(dist.read_text("direct_url.json") or "{}").get("vcs_info") or {}).get("commit_id") or ""
        except (ValueError, AttributeError):
            pass
        return f"arena_interface {dist.version}" + (f" ({commit})" if commit else "")
    except Exception:
        return ""


def library_problem(pixi_toml: Path | None = None) -> str:
    """'' when the installed arena_interface is the commit the repository pins, else what to
    do. Two commits of the library have one version number, and an older one can build the
    commands and then read a reply differently. A pin that names no commit (a path, for work
    on the library) is not checked."""
    import re

    try:
        text = (pixi_toml or HERE.parent.parent / "pixi.toml").read_text(encoding="utf-8")
    except OSError:
        return ""  # not run from the repository: nothing to compare with
    pin = re.search(r'^arena-interface\s*=\s*\{[^}\n]*\brev\s*=\s*"([0-9a-f]{40})"', text, re.M)
    if not pin:
        return ""
    have = interface_version()
    if pin.group(1) in have:
        return ""
    return (
        f"The Python package arena_interface is not the commit that the repository pins ({pin.group(1)[:7]}; installed: {have or 'not found'}). "
        "Run `pixi install` in the repository, then start the script with `pixi run bringup`."
    )


def safe_name(text: str) -> str:
    out = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in text.strip())
    return out.strip("-.") or "rig"


def ask(prompt: str, default: str = "") -> str:
    shown = f"{prompt} [{default}]: " if default else f"{prompt}: "
    try:
        answer = input(shown).strip()
    except EOFError:
        answer = ""
    return answer or default


IDLE_NOTE = (
    "Use an arena that is idle. Stop any experiment or display on it and disconnect G6 Studio first.\n"
    "Nothing else may be going on: no LED scan, no PWM on Digital IO 3 or 4, no upload or download of a pattern.\n"
    "Without --display and --kit this script only reads, but any command to the controller counts as activity: an output that another\n"
    "program left on will not time out while the script runs, the first command ends a running LED scan\n"
    "and closes a pattern that is being read, and an upload that is not finished takes the script's bytes\n"
    "for file data. The controller notes every command in its own log (telemetry, in memory), as for any program."
)


def ask_look(question: str) -> bool | None:
    """A question about what the arena shows. True = yes, False = no, None = no answer
    (Enter, or the end of the input): the look is then not confirmed."""
    answer = ask(f"\n  {question}\n  y = yes, n = no, Enter = I did not look").lower()
    if answer in ("y", "yes"):
        return True
    if answer in ("n", "no"):
        return False
    return None


def choose_target(ports=None) -> tuple[str, str | None] | None:
    """Ask what to test: ("sim", None), ("port", device), or None to stop. Shows the serial
    ports of this computer and opens none of them; the person picks.

    `ports` is for the tests (a list as list_serial_ports returns it).
    """
    note = ""
    if ports is None:
        try:
            ports = list_serial_ports()
        except LinkError as e:
            ports, note = [], str(e)
    print("\nWhat do you want to test?\n")
    print("  1  A simulated controller. No hardware is touched. Shows what the bring-up does.")
    for n, p in enumerate(ports, start=2):
        hint = "  <- looks like an arena controller" if p["controller"] else ""
        print(f"  {n}  The controller on {p['device']}  ({p['description'] or 'no description'}){hint}")
    if note:
        print(f"\n  {note}")
    elif not ports:
        print("\n  This computer shows no serial port. Plug in the controller's USB cable and start again to test an arena.")
    print("  q  Stop\n")
    while True:
        answer = ask("Your choice").lower()
        if answer in ("", "q", "quit"):
            return None
        if answer == "1":
            return ("sim", None)
        if answer.isdigit() and 2 <= int(answer) < 2 + len(ports):
            return ("port", ports[int(answer) - 2]["device"])
        print("  Type one of the numbers above, or q.")


def gather_answers(args) -> dict:
    """What the tester has. Asked on a terminal; taken from the flags with --yes or --sim."""
    interactive = sys.stdin.isatty() and not args.yes and not args.sim
    have = [h.strip() for h in (args.have or "").split(",") if h.strip()]
    unknown = [h for h in have if h not in EQUIPMENT]
    if unknown:
        raise SystemExit(f"--have: not known: {', '.join(unknown)}. Known: {', '.join(EQUIPMENT)}.")
    rig = args.rig
    by = args.by
    board = args.board
    rows = args.rows
    if rows is not None and rows < 1:
        raise SystemExit("--rows: give 1 or more.")
    panel_query = bool(args.panel_query or args.sim)
    display = bool(args.display)
    kit = args.kit
    if interactive:
        print("\n" + IDLE_NOTE)
        if ask("Is the arena idle (y or n)", "n").lower() not in ("y", "yes"):
            raise SystemExit("Stopped: make the arena idle first, then start again.")
        print("\nA few questions first. Press Enter to take the answer in [brackets].\n")
        rig = rig or ask("Name of this rig", socket.gethostname().split(".")[0])
        by = by or ask("Your name", getpass.getuser())
        # No answer is taken for the board: only a board that the tester names is compared
        # with the firmware, and only then may the script talk to the panels.
        while not board:
            board = ask("Which controller board: " + " or ".join(records.SUPPORTED_BOARDS) + " (Enter if you do not know)")
            if not board:
                print("  No board named. The script will not compare it, and it will not query the panels.")
                break
            if board not in records.SUPPORTED_BOARDS:
                print(f"  '{board}' is not one of: {', '.join(records.SUPPORTED_BOARDS)}.")
                board = None
        if not rows:
            answer = ask("How many rows of panels are fitted (Enter: the script finds the rows with panels)", "")
            rows = int(answer) if answer.isdigit() and int(answer) >= 1 else None
        if not args.have:
            print("\nWhat do you have at the rig? Answer y or n.")
            for key, text in EQUIPMENT.items():
                if ask(f"  {text}", "n").lower().startswith("y"):
                    have.append(key)
        if not panel_query:
            print("\n" + checks.PANEL_QUERY_NOTE)
            # Only a typed yes allows it. Enter, or no answer at all, means no.
            panel_query = ask("Send the panel identity query (y or n)", "n").lower() in ("y", "yes")
        if not display:
            print("\n" + checks.DISPLAY_NOTE.replace("With --display the script", "The display checks need your OK. With it the script"))
            # Only a typed yes allows it. Enter, or no answer at all, means no.
            display = ask("May the script show light on the arena (y or n)", "n").lower() in ("y", "yes")
        if not kit:
            print("\n" + checks.KIT_NOTE.replace("With --kit plain the script", "The checks of the test kit need your OK. With it the script"))
            print("Do not connect the kit yet if it is not connected: the script asks for it after it has made the ports inputs.")
            # Only a typed yes allows it. Enter, or no answer at all, means no.
            if ask("May the script drive Analog Out and the Digital IO ports through this kit (y or n)", "n").lower() in ("y", "yes"):
                kit = "plain"
    board = board or None
    if args.sim:
        rig = rig or "simulated-rig"
        board = board or "10-10-v2"
    if board and board not in records.SUPPORTED_BOARDS:
        raise SystemExit(f"--board: '{board}' is not supported. Supported: {', '.join(records.SUPPORTED_BOARDS)}.")
    return {
        "rig": safe_name(rig or socket.gethostname().split(".")[0]),
        "by": by or getpass.getuser(),
        "board": board,
        "rows": rows,
        "have": have,
        "panel_query": panel_query,
        "display": display,
        "kit": kit,
        "person": interactive,  # someone is at the terminal and can be asked what the arena shows
    }


def make_run_dir(rig_dir: Path, stamp: str) -> Path:
    """A new folder for this run. Made in one step, so two runs can never share one."""
    (rig_dir / "reports").mkdir(parents=True, exist_ok=True)
    for n in range(1, 100):
        run_dir = rig_dir / "reports" / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            run_dir.mkdir()
            return run_dir
        except FileExistsError:
            continue
    raise SystemExit(f"Could not make a run folder under {rig_dir / 'reports'}.")


def write_atomic(path: Path, text: str) -> None:
    """Write the whole file or nothing: a temporary file in the same folder, then a rename."""
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def exit_status(failed: int, refused: bool, state: dict) -> int:
    """0 only for a whole run with no failed check. A run that was stopped early (the link
    failed, or the arena was found in use) is 1 also when no check is marked FAIL."""
    left = state.get("outputs_left_on") or state.get("own_outputs") or state.get("mode_left") or state.get("own_mode")
    return 1 if failed or refused or state.get("link_failed") or left else 0


def why_not_promote(results: dict, state: dict, existing: str | None, run_utc: str = "") -> str:
    """Why this run must not replace the rig's hardware record. Empty when it may.

    The guard fails closed: a file there that is not a record of this kind, or that names no
    controller, or another controller, is never replaced.
    """
    failed = [r.id for r in results.values() if r.status == checks.FAIL]
    if failed:
        return "a check of this run failed"
    # A CHECK is for a person to judge. For the checks that say which panels the arena has,
    # whether they reply and whether the row setting fits them, that judgment comes before
    # the run may become the rig's record.
    look = [r.id for r in results.values() if r.status == checks.CHECK and r.id in ("active-rows", "panels-present", "panel-replies", "panel-replies-end")]
    if look:
        return "a check about the panels needs a person's look first (" + ", ".join(look) + "): the record is for an arena whose panels all answer and reply, with a row setting that fits them"
    if state.get("link_failed"):
        return f"the run was not whole: the link failed or the arena was found in use ({state['link_failed']})"
    if state.get("lost_ticks_unknown"):
        return "the controller's lost-tick counter was full before the measurement, so the metronome was not judged whole (restart the controller, then run again)"
    rate = (state.get("mode") or {}).get("metronome_hz")
    if rate is None:
        return "this run did not read the controller's metronome rate (the operating mode record)"
    if rate != checks.METRONOME_HZ:
        # Such a run has no FAIL (the limits are for the supported rate), and is still not a
        # reading of the supported firmware.
        return f"the controller's metronome runs at {rate} ticks per second, not the {checks.METRONOME_HZ} of the supported firmware"
    if state.get("trace_lost"):
        return f"the log of this run's commands could not be written ({state['trace_lost']})"
    if not report.record_complete(state):
        return (
            "this run did not read everything the record holds (the controller's id and build, the panels found, "
            "and a firmware fingerprint and the identity of every panel)"
        )
    if existing is not None:
        keys = report.read_record_keys(existing)
        if keys["kind"] != report.RECORD_KIND or keys["schema"] is None:
            return "the file in the rig's folder is not a hardware record that this script wrote"
        if keys["schema"] > report.RECORD_SCHEMA:
            return "the record in the rig's folder was written by a newer version of this script"
        mine = (state.get("info") or {}).get("mac")
        if not keys["controller_id"]:
            return "the record in the rig's folder names no controller, so it cannot be compared with this one"
        if keys["controller_id"] != mine:
            return f"the record in the rig's folder is of another controller ({keys['controller_id']}). Use another rig name for this controller"
        # A run that started earlier than the one that wrote the record must not put its older
        # reading on top. The start times are in UTC, in one fixed layout, so they sort as text.
        if not keys["run"] or not keys["run_utc"]:
            return "the record in the rig's folder does not say which run wrote it, so it cannot be compared with this one"
        if not run_utc or keys["run_utc"] >= run_utc:
            return f"the record in the rig's folder is of a later run ({keys['run']})"
    return ""


def promote_record(rig_dir: Path, run_dir: Path, record_text: str, results: dict, state: dict, run_utc: str) -> tuple[bool, str]:
    """Replace the rig's hardware record with this run's, if it may. Returns (done, why not).

    The check of the record that is there and the replacement happen under one lock, so two
    runs on one rig name cannot both decide and then overwrite each other. The record that
    was there is copied into this run's folder first.
    """
    target = rig_dir / "hardware.yaml"
    lock = rig_dir / "hardware.yaml.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False, f"another bring-up run is writing this rig's record (or one stopped while it did: delete {lock.name} in the rig's folder)"
    except OSError as e:
        return False, f"the rig's folder cannot be written ({e})"
    try:
        os.close(fd)
        existing = None
        if target.exists():
            try:
                existing = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                existing = ""
        why = why_not_promote(results, state, existing, run_utc)
        if why:
            return False, why
        try:
            if existing is not None:
                write_atomic(run_dir / "hardware-before.yaml", existing)
            write_atomic(target, record_text)
        except OSError as e:
            return False, f"the rig's record could not be written ({e})"
        return True, ""
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def list_checks(cat: dict, markdown: bool) -> int:
    if markdown:
        sys.stdout.write(report.check_table_md(cat))
        return 0
    group = None
    for c in cat["checks"]:
        if c["group"] != group:
            group = c["group"]
            print(f"\n{cat['groups'][group]}")
        state = "built  " if c["built"] else "planned"
        print(f"  {state}  {c['function']:<44} {checks.run_text(c):<44} {c['equipment']}")
    built = sum(1 for c in cat["checks"] if c["built"])
    print(f"\n{len(cat['checks'])} checks, {built} built.\n")
    print(report.run_plan_text(cat).split("\n\n")[0])
    print("The cables of the two test kits: --cabling")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Test a G6 arena and write a report.", epilog="Without --display this version shows no frame. Without --kit it drives no output. It changes no stored setting, calibration or file on the arena.", allow_abbrev=False)
    ap.add_argument("--sim", action="store_true", help="use a simulated controller (no hardware)")
    ap.add_argument("--port", help="serial port of a real controller, for example /dev/cu.usbmodem1234 or COM5")
    ap.add_argument("--rig", help="name of the rig (the folder the record and the reports go to)")
    ap.add_argument("--by", help="your name, for the report")
    ap.add_argument("--board", help="the controller board: 10-10-v2 or 10-14")
    ap.add_argument("--rows", type=int, help="rows of panels fitted")
    ap.add_argument("--have", help="what you have, comma separated: " + ", ".join(EQUIPMENT))
    ap.add_argument("--rigs-dir", type=Path, default=DEFAULT_RIGS_DIR, help=f"where rig folders live (default {DEFAULT_RIGS_DIR})")
    ap.add_argument("--yes", action="store_true", help="ask no questions; use the flags and the defaults. With --port this is your statement that the arena is idle: no display, no LED scan, no upload or download, no other program on the port")
    ap.add_argument("--no-open", action="store_true", help="do not open the report in the browser when the run ends")
    ap.add_argument("--panel-query", action="store_true", help="allow the panel identity query (a panel with old firmware shows the code PE04). Before its scan the controller turns its outputs off, as Stop does: a level on Analog Out, an Analog Out table and PWM end")
    ap.add_argument("--display", action="store_true", help="allow the checks that show light: all-on at a dim range, test frames, a test pattern from the card. The script ends each display it starts; the panel reply counters are cleared. Two of these checks also change the operating mode and the refresh rate for a moment (not stored) and select Standard again")
    ap.add_argument(
        "--kit",
        choices=["plain"],
        help="the test kit that is connected. plain: Analog Out to Analog In 1, Digital IO 1 to 3, Digital IO 2 to 4 (see --cabling). It allows the checks that drive Analog Out (up to 5 V) and the Digital IO ports; the script makes the ports inputs and Analog Out 0 V before and after each, and at the end of a run in which none of them failed and every cable was found it gives Digital IO 1 and 2 the roles they had at the start. Give it only when nothing but the kit is on these connectors: what is connected to them gets these signals",
    )
    ap.add_argument("--save-record", action="store_true", help="make this run's hardware record the rig's record (only a complete run with no failure, on a controller whose metronome runs at 8000 ticks per second, does)")
    ap.add_argument("--list", action="store_true", help="list the checks and stop")
    ap.add_argument("--markdown", action="store_true", help="with --list: the check table as Markdown")
    ap.add_argument("--cabling", action="store_true", help="show what to connect to what (the two test kits) and how long each run takes, and stop")
    ap.add_argument("--sim-options", help='with --sim: options of the simulated controller as JSON, for example {"absent":[7],"uniform":true}')
    args = ap.parse_args(argv)

    cat = checks.load_catalog()
    problems = checks.catalog_problems(cat)
    if problems:
        print("The check catalog (checks.toml) has problems:", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        return 2
    if args.list:
        return list_checks(cat, args.markdown)
    if args.cabling:
        sys.stdout.write(report.run_plan_text(cat))
        return 0
    if args.sim and args.port:
        print("Give --sim or --port, not both.", file=sys.stderr)
        return 2
    if args.sim and args.save_record:
        print("--save-record is for a real controller: a simulated run never becomes a rig's record.", file=sys.stderr)
        return 2
    if not args.sim and not args.port:
        if not sys.stdin.isatty() or args.yes:
            print(
                "Name the controller's serial port with --port, or use --sim for a simulated controller.\n"
                "This script does not pick a port by itself. See rig/BRINGUP.md.",
                file=sys.stderr,
            )
            return 2
        choice = choose_target()
        if choice is None:
            return 2
        args.sim, args.port = choice[0] == "sim", choice[1]

    if args.port and not args.yes and not sys.stdin.isatty():
        # Nobody is there to say that the arena is idle, and --yes (which states it) was not given.
        print("A real controller is tested only after you say that the arena is idle: on a terminal the script asks; without one, give --yes.\n\n" + IDLE_NOTE, file=sys.stderr)
        return 2
    try:
        answers = gather_answers(args)
    except SystemExit as e:  # a flag with a value that cannot be used
        print(e, file=sys.stderr)
        return 2
    try:
        sim_options = json.loads(args.sim_options) if args.sim_options else {}
    except json.JSONDecodeError as e:
        print(f"--sim-options is not JSON: {e}", file=sys.stderr)
        return 2
    if not isinstance(sim_options, dict):
        print('--sim-options must be a JSON object, for example {"absent":[7]}.', file=sys.stderr)
        return 2
    if args.sim:
        # A real controller has been up for seconds when a program talks to it: its 1 ms
        # samples reach back further than any window a check reads.
        sim_options.setdefault("upMs", 2000)
    if args.sim and answers.get("kit") == "plain" and "kit" not in sim_options:
        # The simulated controller gets the cables the tester says are connected, and a tee.
        sim_options["kit"] = "plain"
        sim_options.setdefault("tee", True)
    try:
        # --list and --cabling work without the library; a run does not. A library that
        # cannot build the commands that end a run stops here too, before a port is opened.
        last = checks.last_resorts()
        wrong_library = library_problem()
        if wrong_library:
            raise LinkError(wrong_library)
        link = SimLink(sim_options) if args.sim else SerialLink(args.port)
    except LinkError as e:
        print(str(e), file=sys.stderr)
        return 2
    with link:  # closed on every way out
        return run(args, cat, answers, link, last)


def run(args, cat: dict, answers: dict, link, last: dict | None = None) -> int:
    now = dt.datetime.now().astimezone()
    meta = {
        "rig": answers["rig"],
        "by": answers["by"],
        "when": now.strftime("%Y-%m-%d %H:%M:%S %z"),
        "link": link.name,
        "simulated": link.simulated,
        "board": answers["board"],
        "rows": answers["rows"],
        "have": answers["have"],
        "script": script_version(),
        "interface": interface_version(),
        # What a row of the trace holds. 2: `tx` and `rx` are a command and a reply without
        # the frame (opcode first; a reply's status second), and `rn` is the request number
        # the frame carried. Before the frame (no mark): the bytes of the old link form.
        # The first line of trace.jsonl carries the same mark.
        "trace_format": 2,
    }
    rig_dir = args.rigs_dir.expanduser() / meta["rig"]
    run_dir = make_run_dir(rig_dir, now.strftime("%Y-%m-%d_%H%M%S"))
    meta["run"] = run_dir.name
    # The order of two runs is decided by this, not by the folder name (local time repeats
    # an hour when the clocks go back).
    meta["run_utc"] = now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    print(f"\nG6 arena bring-up: {meta['rig']} ({link.name})")
    if answers.get("display"):
        print("You allowed the display checks: the script shows light on the arena, ends every display it starts, and clears the panel reply counters.")
    if answers.get("kit"):
        print("You allowed the checks of the test kit: the script drives Analog Out and the Digital IO ports, and makes the ports inputs and Analog Out 0 V after each check. At the end it gives Digital IO 1 and 2 the roles it found, when no check of the kit failed and every cable was found.")
    if answers.get("display") or answers.get("kit"):
        print("It drives no other output and changes no stored setting, calibration or file.")
    else:
        print("This run shows no frame, drives no output and changes no setting, calibration or file on an arena that is idle.")
    if answers.get("panel_query") and not link.simulated:
        print("You allowed the panel identity query: before its scan the controller turns its outputs off, as Stop does.")
    print()

    def show(check: dict, res: checks.Result) -> None:
        print(f"  {checks.STATUS_WORD[res.status]:<8} {check['function']}: {res.summary}")

    ctx = checks.Context(link, answers, last)
    ctx.progress = lambda text: print(f"           {text}")
    if answers.get("person"):
        ctx.person = ask_look
    # Every command goes to trace.jsonl as it is sent: a run that is stopped still leaves it.
    with open(run_dir / "trace.jsonl", "w", encoding="utf-8") as trace_file:
        # The first line says what the rows hold: a run that is stopped leaves this file
        # and no bringup.json, and the rows of the old link form look the same.
        trace_file.write(json.dumps({"trace_format": meta["trace_format"], "run": meta["run"], "script": meta["script"], "interface": meta["interface"]}) + "\n")
        trace_file.flush()
        ctx.trace_file = trace_file
        try:
            results = checks.run_checks(ctx, cat, on_result=show)
        finally:
            # On every way out, Ctrl-C included: a display that the script started is stopped,
            # and outputs that it set are turned off.
            # and Standard is selected again when the script changed the mode or the refresh rate
            # (after Stop: the controller refuses a mode change while a display runs).
            try:
                try:
                    ctx.last_stop()
                finally:
                    try:
                        ctx.last_outputs_off()
                    finally:
                        ctx.last_standard()
                ctx.last_look()  # what came after the last reply: a run with stray bytes is not whole
            finally:
                ctx.trace_file = None
                link.close()
                if ctx.state.get("display_left_on") or ctx.state.get("own_display"):
                    print("\n" + checks.DISPLAY_LEFT_ON, file=sys.stderr)
                if ctx.state.get("outputs_left_on") or ctx.state.get("own_outputs"):
                    print("\n" + checks.OUTPUTS_LEFT_ON, file=sys.stderr)
                if ctx.state.get("mode_left") or ctx.state.get("own_mode"):
                    print("\n" + checks.MODE_LEFT, file=sys.stderr)
                if ctx.state.get("pwm_period_found") is not None:
                    print("\n" + checks.PWM_PERIOD_LEFT.format(found=ctx.state["pwm_period_found"]), file=sys.stderr)

    # The hardware record. Every run keeps its own copy in its run folder, written first.
    # The rig's record (<rig>/hardware.yaml) is replaced only when the tester asks
    # (--save-record), and then only by a real, complete run with no failed check, of the
    # same controller. The report is written last, so it says what was done, not what was meant.
    record_check = next(c for c in cat["checks"] if c["id"] == "hardware-record")
    snapshot_path = run_dir / "hardware.yaml"
    rig_record_path = rig_dir / "hardware.yaml"
    promoted = False
    refused = False
    meta["failed"] = [r.id for r in results.values() if r.status == checks.FAIL]
    meta["display"] = bool(answers.get("display"))
    meta["panel_query"] = bool(answers.get("panel_query"))
    meta["display_commands"] = checks.display_commands(ctx.trace)
    meta["kit"] = answers.get("kit") or ""
    if ctx.state.get("trace_lost"):
        print(f"\nNOTE: the log of this run's commands (trace.jsonl) is not whole: {ctx.state['trace_lost']}")
    if not ctx.state.get("connected"):
        res = checks.Result("hardware-record", checks.NOT_RUN, "There is no connection to the controller, so there is nothing to record.")
    else:
        record_text = report.hardware_yaml(meta, ctx.state)
        write_atomic(snapshot_path, record_text)
        if link.simulated:
            res = checks.Result(
                "hardware-record", checks.PASS, "Written next to this report (a simulated run does not write a rig's record).", [("File", str(snapshot_path))]
            )
        elif not args.save_record:
            res = checks.Result(
                "hardware-record",
                checks.PASS,
                "Written to the run folder. The rig's own record was not touched: give --save-record to make this run's record the rig's record.",
                [("Record of this run", str(snapshot_path))],
            )
        else:
            had_record = rig_record_path.exists()
            promoted, why = promote_record(rig_dir, run_dir, record_text, results, ctx.state, meta["run_utc"])
            refused = not promoted
            note = [("Record of this run", str(snapshot_path)), ("The rig's record", str(rig_record_path))]
            if promoted:
                res = checks.Result("hardware-record", checks.PASS, "Written to the run folder and to the rig's folder.", note)
                if had_record:
                    res.notes.append("The record that was there before is kept in this run's folder as `hardware-before.yaml`.")
            else:
                kept = "The rig's record was left as it was" if had_record else "The rig has no record yet"
                res = checks.Result("hardware-record", checks.CHECK, f"The record of this run is in the run folder. {kept}, because {why}.", note)
    results["hardware-record"] = res
    show(record_check, res)

    n = report.counts(results)
    status = exit_status(n[checks.FAIL], refused, ctx.state)
    fault = ctx.state.get("link_failed") or ""
    # The run as a whole, for a program that reads bringup.json: a run can be stopped with no
    # check marked FAIL, so the list of failed checks alone does not say how it went.
    meta["outcome"] = {
        "exit_status": status,
        "fault": fault,  # why a run on a real controller stops sending; empty for a whole run
        "stopped_early": bool(fault) and not link.simulated,
        "record_asked": bool(args.save_record),
        "record_replaced": promoted,
    }
    html_path = run_dir / "report.html"
    write_atomic(html_path, report.build_html(meta, cat, results, ctx.trace, ctx.state))
    write_atomic(
        run_dir / "bringup.json",
        json.dumps({"meta": meta, "ports": checks.ports_record(ctx.state), "results": [r.as_dict() for r in results.values()], "trace": ctx.trace}, indent=1),
    )

    planned = sum(1 for c in cat["checks"] if not c["built"])
    print(f"\n{n[checks.PASS]} passed, {n[checks.FAIL]} failed, {n[checks.CHECK]} to check, {n[checks.NOT_RUN]} not run. {planned} more checks are planned.")
    print(f"Report: {html_path}")
    if ctx.state.get("connected"):
        print(f"Hardware record of this run: {snapshot_path}")
    if promoted:
        print(f"The rig's hardware record: {rig_record_path}")
    if refused:
        print("The rig's hardware record was NOT replaced (see Hardware record above).")
    if fault and link.simulated:
        print(f"A FAULT THAT STOPS A RUN ON A REAL CONTROLLER: {fault}. (The simulated controller went on.)")
    elif fault:
        print(f"THE RUN WAS STOPPED EARLY: {fault}. It is not a whole run.")
    if sys.stdin.isatty() and sys.stdout.isatty() and not args.yes and not args.no_open:
        try:
            webbrowser.open(html_path.as_uri())
        except Exception:
            pass  # the path is printed above
    return status


if __name__ == "__main__":
    sys.exit(main())
