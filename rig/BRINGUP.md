# Bring-up: test your G6 arena (`pixi run bringup`)

The bring-up is one script. It asks what you have, runs every check it can, and writes a report.
You do not need a coding agent to run it.

**State, 2026-12-21: first version.** It reads from the controller. It shows no frame, drives no
output and changes no setting, calibration or file. One check talks to the panels, and only when you allow it (see "The
panel identity query"). 14 of 63 checks are built. It has run against a simulated controller
only, not on an arena. The other checks are in the catalog as planned, with the two test kits
and the time each check may take.

## What you get

| File | What it is |
|---|---|
| `<rigs dir>/<rig>/reports/<date_time>/report.html` | The report. Summary tiles and a pass/fail checklist first, then the controller, the panels as a grid, and every check. |
| `<rigs dir>/<rig>/reports/<date_time>/bringup.json` | The same results as data, with every command sent. |
| `<rigs dir>/<rig>/reports/<date_time>/hardware.yaml` | The hardware record of this run: board, firmware, panels and their settings. |
| `<rigs dir>/<rig>/reports/<date_time>/trace.jsonl` | Every command, written as it is sent. It is there even when a run is stopped. |
| `<rigs dir>/<rig>/hardware.yaml` | The rig's hardware record. Written only when you give `--save-record` (see "The rig's hardware record"). |

`<rigs dir>` is `~/g6-rigs` unless you give `--rigs-dir`.

## Run it

Open a terminal in your `webDisplayTools` checkout and type:

```
pixi run bringup
```

No web page is needed. The script asks what to test:

```
What do you want to test?

  1  A simulated controller. No hardware is touched. Shows what the bring-up does.
  2  The controller on /dev/cu.usbmodem1234  (USB Serial)  <- looks like an arena controller
  q  Stop
```

Pick 1 to see what the bring-up does and what the report looks like. Pick your controller to test
an arena. The script lists the serial ports of the computer and opens none of them: it opens only
the one you pick. When the run ends, the report opens in your browser (`--no-open`: it does not).

The first run installs what the script needs (Python, Node.js, pyserial). This takes a minute.

You can also say what to test on the command line:

```
pixi run bringup -- --sim
pixi run bringup -- --port /dev/cu.usbmodem1234
```

On Windows the port is a name like `COM5`.

### Before you test an arena: make it idle

- Stop any experiment or display on the arena.
- Disconnect G6 Studio and close every other program that is connected to the arena. Only one
  program can hold the port.

The script only reads in this version. But any command to the controller counts as activity: an
output that another program left on does not time out while the script runs, the first command
ends a running LED scan and closes a pattern that is being read, and an upload that is not
finished takes the script's bytes for file data. So also make sure that no LED scan runs, no PWM
is on at Digital IO 3 or 4, and no upload or download is going. The script asks you to confirm that the
arena is idle. Enter alone means no.

### The questions

1. Is the arena idle.
2. The name of the rig.
3. Your name.
4. The controller board: `10-10-v2` or `10-14`. There is no default. If you name no board, the
   script does not compare it and does not query the panels.
5. How many rows of panels are fitted.
6. What you have at the rig: an AD3 (recommended), BNC cables, a light sensor, Qwiic sensors, a
   2P microscope, FicTrac, and so on.
7. If it may send the panel identity query.

To skip the questions, give the answers as flags and add `--yes`:

```
pixi run bringup -- --port COM5 --rig rig03 --by Ana --board 10-10-v2 --rows 2 --have ad3,light-sensor --panel-query --save-record --yes
```

With `--yes` you state that the arena is idle. The script cannot check that statement before it
sends its first command: a controller with an upload that is not finished takes the script's
bytes for file data, so the promise that nothing is changed holds for an idle arena only. A real
controller is never tested without that statement: when there is no terminal to ask on (a script, a scheduled job), `--port` alone is
refused and `--yes` is needed.

## The two runs and the two test kits (planned)

The full bring-up will take 15 minutes. With an AD3 there is also an extended run of 25 minutes.
You connect one test kit, once, before the run. No cable is moved during a run.

```
pixi run bringup -- --cabling
```

shows what to connect to what, and how long each run takes.

| Kit | Connections | What it gives |
|---|---|---|
| With an AD3 (recommended) | AD3 W1 to Analog In 1. Analog Out to a tee: Analog In 2 and AD3 scope 1. Light sensor to AD3 scope 2. Digital IO 1 to 4 to AD3 DIO 0 to 3. | Every level and time is measured by the AD3. This is also the lab's standard regression test. |
| Without an AD3 | Analog Out to Analog In 1. Light sensor to Analog In 2. Digital IO 1 to Digital IO 3. Digital IO 2 to Digital IO 4. | The arena tests itself: each output goes to an input. Times are not measured. |

Performance is measured in two steps. First each part alone, on a quiet controller: the
metronome, the frame timing in each mode, the Analog In noise, the frame-start output. Then
everything at once: a pattern, Analog Out, Analog In logged, the frame-start output, digital
inputs logged, and telemetry together. The report shows both, side by side.

In the kit without an AD3 a cable joins two ports of the controller. The two ends are never
outputs at the same time. Digital IO 3 and 4 change direction together, so in every step either
Digital IO 1 and 2 are the outputs, or Digital IO 3 and 4 are. Each planned check lists what it
drives (`drives` in `checks.toml`), and the catalog is refused when a step would break this rule.

The times are a plan, not a measurement: the script does not yet cut a check off at its time.

**Do not connect a kit yet.** Stop does not change the direction of a Digital IO port, so a port
that an earlier program left as an output would drive against the other end of the cable. The
planned cabling check makes all four ports inputs first, reads that back, and only then asks you
to connect the kit.

The cabled checks are in the catalog as planned. This version of the script does not run them.

## The rig's hardware record

Every run writes the record of what it read into its own run folder. Nothing else happens
unless you ask.

With `--save-record` the run's record also becomes the rig's record (`<rig>/hardware.yaml`).
That happens only when all of this is true:

- No check failed.
- Panels present and Panel reply errors are not CHECK. Those two say which panels the arena has,
  and a person decides first.
- The link did not fail, and nothing showed that the arena was in use during the run.
- The lost-tick counter was not full (255) before the metronome was measured.
- The run read the controller's metronome rate, and it is 8000 ticks per second (the supported
  firmware).
- The run read the controller's id and build, and a firmware fingerprint and the identity of
  every panel.
- The record in the rig's folder, if there is one, is of the same controller and is not of a
  later run or a newer script.
- The log of the run's commands (`trace.jsonl`) was written whole.

The record says `complete: true` when everything it holds was read. That does not say the arena
is good: `checks_failed` lists the checks of that run that failed.

Otherwise the rig's record stays as it was, "Hardware record" is CHECK, the report says why, and
the script exits with status 1.
The record that was replaced is kept in the run folder as `hardware-before.yaml`.

## The panel identity query

The check "Panel identity" asks every panel for its chip id, label and settings. The controller
scans every position for a panel again and reads three pages from each panel that answers. No
setting is changed. While it scans, the controller does nothing else for about a second.

A panel with firmware older than the query shows the code PE04 on its LEDs. So on a real
controller the check runs only when you allow it: type `y` at the question, or give
`--panel-query`. Enter alone means no. Without it the check is NOT RUN.

The check also runs only after "Board id" has passed: no panel query goes through firmware that
is not known to be the build for the board you named. So name your board (`--board`).

The firmware fingerprints in the record are the ones the controller took when it started. A
panel that got new firmware since then shows its old fingerprint until the controller restarts.

## Read the report

Each check has one of four results.

| Result | Meaning |
|---|---|
| PASS | The check ran, and what proves the function was seen. |
| FAIL | The check ran, and the proof was not seen. Read "What to do next". |
| CHECK | The check ran, and a person has to decide. The report says what to look at. |
| NOT RUN | The check could not run. The reason is given: the firmware lacks a feature, or a part is missing. |

For each check the report says what the function is, what the script did, what proves it, and what
the result means for your arena.

The script exits with status 0 when no check failed, 1 when a check failed, when the run was
stopped early (the link failed or the arena was found in use), or when `--save-record` was asked
and the rig's record was not replaced, and 2 when it could not run.

## The checks

```
pixi run bringup -- --list
```

lists every check with what it needs and the time it may take. The catalog is
`rig/bringup/checks.toml`: one entry per check, in plain text, and the run plan at its end.
`pixi run bringup -- --list --markdown` prints it as one table.

## Test patterns for the SD card

`rig/bringup/patterns/10-10/card/` holds nine small pattern files for the SD card: one per LED
bank, all LEDs, the 16 levels, a moving ramp and a panel map. `rig/bringup/patterns/README.md`
says what each shows and which LED color each bank is on each panel version. The script does
not load them yet (the check "Test patterns on the card" is planned).

## What the script never does (this version)

- It never opens a serial port that you did not name or pick.
- It never shows a frame, drives an output, or changes a mode.
- It never talks to the panels unless you allow the panel identity query.
- It never sends a command that the firmware does not list. Old firmware shows an error on the
  arena when it gets a command it does not know.
- It never changes a setting, a calibration or a file on the controller, the panels or the SD
  card. The controller notes every command it gets in its own log (telemetry, in memory), as it
  does for any program, and counts it as activity.
- It never formats the SD card.

Later versions will show frames, drive outputs, calibrate and store. Each stored change will ask
first.

## If something goes wrong

| What you see | What to do |
|---|---|
| `could not open <port>` | Another program holds the port. Close the Studio tab, then run again. |
| `A real controller needs pyserial` | Start the script with `pixi run bringup` from the checkout. That environment has pyserial. |
| `The simulated controller needs Node.js` | Start the script with `pixi run bringup` from the checkout. That environment has Node.js. |
| Controller firmware fails: the commit reads `unknown` | The firmware was built without its Git history. Install a release build. |
| The list shows no serial port | Plug in the controller's USB cable, wait 10 s, start again. |
| Connect fails | Check the USB cable. Unplug the controller, plug it in, wait 10 s, run again. |
| Hardware record is CHECK | You gave `--save-record`, and the rig's record was not replaced. The report says why. The record of the run is in its run folder. |
| Panel identity is NOT RUN | Allow the panel query, name your board, and stop a running display. The report says which. |
| `delete hardware.yaml.lock` | A run stopped while it wrote the rig's record. Check that no other run is going, then delete that file in the rig's folder. |
| Many checks are NOT RUN: "The link to the controller failed earlier" | One reply was lost, wrong or could not be read, so the script stopped sending. Check the cable, close every other program on the port, run again. |
| Panel reply errors is CHECK: "beyond the rows you named" | Positions that are meant to be empty give missing replies until the controller has scanned its panels after a start. The result rests on the rows you named: a row without power looks the same. |
| Panel reply errors is FAIL and names positions where the scan found no panel | Either you named no rows (`--rows`), or the position is in a row you named, or the counters do not account for every bad reply. For a position in a named row: check the panel's power and connector. Otherwise restart the controller, run again with `--rows`, and report it if it stays. |
| Metronome at rest: "Lost ticks in that time are not known" | The lost-tick counter was full (255) before the measurement. Restart the controller, then run again. |
| Metronome at rest: "The fault counters were cleared while they were measured" | Another program cleared the counters during the measurement. Close it, then run again. |
| Panels present fails: "No panel answers in row ..." | Check the power and the cables of that row first. Only when the empty rows are the last ones (above the highest row that answers) and have no panels fitted: the controller drives more rows than are fitted. Then set the active panel rows in Arena Studio (Controller, Panel rows). That setting is stored in the controller. For an empty row below a row that answers, do not change the setting: find the fault. |
| Metronome is CHECK: "could not be timed" | A reply was slow. In the first 12 s after the controller starts, a reply can take more than a second when positions have no panel. Wait and run again. |
| A panel shows PE04 after the run | Its panel firmware is older than the identity query. Update the panel firmware. |
| Many checks are NOT RUN with "This firmware does not have" | The controller firmware is older than the bring-up expects. Install the current release. |

For unusual setups and for faults the report does not explain, use a coding agent with this file,
`rig/bringup/checks.toml` and the `bringup.json` of the failed run.

## For developers

| File | Role |
|---|---|
| `bringup/bringup.py` | The command: questions, the run, the files. |
| `bringup/checks.toml` | The catalog: every check, what it does, what proves it, what it needs. |
| `bringup/checks.py` | The code of the built checks, and the runner. The limits are at the top. |
| `bringup/wire.py` | The controller commands in Python: a port of `js/arena-wire-g6.js` and `js/g6-studio-wire.js`. |
| `bringup/link.py` | The link to a simulated controller (`SimLink`) or a real one (`SerialLink`). |
| `bringup/sim_server.js` | Puts the page's simulated controller (`js/g6-studio-sim.js`) behind stdin and stdout. |
| `bringup/report.py` | The HTML report, the hardware record, the review table. |
| `tests/test-rig-bringup.py` (repository root) | The tests. No hardware. Part of `pixi run test`. |
| `bringup/patfile.py` | Reads a pattern file and checks every byte of it. |
| `bringup/patterns/` | The test patterns for the SD card and the script that makes them. |
| `tests/test-rig-bringup-patterns.py` (repository root) | The tests of the patterns. No hardware. |

Rules:

- There is one description of the wire: the JavaScript modules. `wire.py` is a port, and the test
  runs both on the same bytes. Change the JavaScript first, then the port. One exception: the
  list of feature bits is the firmware contract's. The pages name only the bits they use.
- There is one simulated controller: `js/g6-studio-sim.js`. A check that needs a reply the
  simulated controller does not give gets that reply added there.
- A new check is one entry in `checks.toml` and one function in `checks.py`.
- `SerialLink` has not run on hardware. The tests run it against a stand-in for pyserial.
- The simulated controller counts panel pairs from the panels that answer; the firmware counts
  them from the positions it drives. A simulated run with two or more panels missing therefore
  fails "Operating mode record". The fix belongs in `js/g6-studio-sim.js`.
- The command is a task of the repository's root `pixi.toml`, whose environment has Python,
  Node.js and pyserial. `pixi run bringup` in the `rig` folder passes on to it.
- The run plan is the `[plan]` table of `checks.toml`. The catalog is refused when a run takes
  longer than its limit (15 and 25 minutes), or when a kit uses a connector twice.
