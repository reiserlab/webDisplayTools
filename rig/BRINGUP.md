# Bring-up: test your G6 arena (`pixi run bringup`)

The bring-up is one script. It asks what you have, runs every check it can, and writes a report.
You do not need a coding agent to run it.

**This branch, 2026-12-31: the command frame.** The script speaks host link version 2 only:
every request and every reply is one frame with a request number and a check sum. The
controller needs firmware with the frame (feature bit 20). Firmware older than that does not
answer, and Connect says so. A controller that answers a frame and does not list the frame
(bit 20 not set, or no feature list at all) fails Connect too, and nothing more is asked of
it. With the frame the script has run against two simulated controllers and twice on a bench
arena (2026-12-31, build `5f83de0`): once without light and without the kit, and once with the
panel identity query, the display checks and the kit without an AD3.

Arena Studio in this branch still speaks the link form before the frame, so it cannot talk to
this firmware. Where a text says "in Arena Studio", it means the Studio page of the release
that speaks the frame. To end a display in an emergency, switch the arena's power off.

**State, 2026-12-30: third version.** Without your OK it only reads from the controller: it
shows no frame, drives no output and changes no setting, calibration or file. Three things need
your OK, each with its own question: the panel identity query (see "The panel identity query"),
the display checks, which show light on the arena (see "The display checks"), and the checks of
the test kit, which drive Analog Out and the Digital IO ports (see "The checks of the test
kit"). 40 of 66 checks are built. It has run on one bench arena (a 10-10 v2 with 2 rows of
panels) and against a simulated controller. The other checks are in the catalog as planned: they
need an AD3, a light sensor, or a part of the firmware that is not there yet.

## What you get

| File | What it is |
|---|---|
| `<rigs dir>/<rig>/reports/<date_time>/report.html` | The report. Summary tiles and a pass/fail checklist first, then the controller, the panels as a grid, and every check. |
| `<rigs dir>/<rig>/reports/<date_time>/bringup.json` | The same results as data, with every command sent. |
| `<rigs dir>/<rig>/reports/<date_time>/hardware.yaml` | The hardware record of this run: board, firmware, panels and their settings. |
| `<rigs dir>/<rig>/reports/<date_time>/trace.jsonl` | Every command, written as it is sent. It is there even when a run is stopped. `tx` and `rx` are a command and its reply without the frame (opcode first). `rn` is the request number the frame carried. The first line is not a command: it says `trace_format` 2 for this form, the run and the script. The run's `bringup.json` says `trace_format` 2 too. |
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

The first run installs what the script needs (Python, Node.js, pyserial, and the lab's Python
interface to the controller, `arena_interface`). This takes a minute.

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

Without the display checks and the kit checks the script only reads. But any command to the controller counts as activity: an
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
5. How many rows of panels are fitted. Enter alone is fine: the script finds the rows with
   panels (see "The shape of the arena").
6. What you have at the rig: an AD3 (recommended), BNC cables, a light sensor, Qwiic sensors, a
   2P microscope, FicTrac, and so on.
7. If it may send the panel identity query.
8. If it may show light on the arena (the display checks). Enter alone means no.
9. If it may drive Analog Out and the Digital IO ports through the test kit (the kit checks).
   Enter alone means no.

To skip the questions, give the answers as flags and add `--yes`:

```
pixi run bringup -- --port COM5 --rig rig03 --by Ana --board 10-10-v2 --rows 2 --have ad3,light-sensor --panel-query --display --kit plain --save-record --yes
```

With `--yes` you state that the arena is idle. The script cannot check that statement before it
sends its first command: a controller with an upload that is not finished takes the script's
bytes for file data, so the promise that nothing is changed holds for an idle arena only. A real
controller is never tested without that statement: when there is no terminal to ask on (a script, a scheduled job), `--port` alone is
refused and `--yes` is needed.

## The two runs and the two test kits

The kit without an AD3 is used by this version (see "The checks of the test kit"). The kit with
an AD3, and the times below, are the plan.

The full bring-up will take 15 minutes. With an AD3 there is also an extended run of 25 minutes.
You connect one test kit, once. At a terminal the script tells you when (see "The checks of
the test kit"). With `--yes` nobody is asked, so connect it before the run, to an arena that was
just switched on. No cable is moved during a run.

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

**Do not connect the kit with an AD3 yet.** This version of the script does not run its checks.

## The checks of the test kit

Eight checks drive Analog Out or a Digital IO port and read the result on another connector of
the controller, through the kit without an AD3:

| From | To |
|---|---|
| Analog Out | Analog In 1 (and Analog In 2, when you use a tee in place of the light sensor) |
| Digital IO 1 | Digital IO 3 |
| Digital IO 2 | Digital IO 4 |

They run only when you allow it: type `y` at the question "May the script drive Analog Out and
the Digital IO ports through this kit", or give `--kit plain`. Enter alone means no. Without it
the eight checks are NOT RUN, and the script drives nothing and changes no port.

A ninth check ends them: "Digital IO roles, end of run". It gives Digital IO 1 and 2 the roles
they had at the start of the run (see the list below).

| Check | What the script drives | What proves it |
|---|---|---|
| Cabling of the test kit | Analog Out 0 V, then 3 V and 4.5 V. Digital IO 1 high and low, then Digital IO 2. | Each input follows its output, and no other input does. A missing cable is named. Two swapped cables are named. Two lines that are joined are named, and then no Digital IO check runs. A Digital IO port that goes high with Analog Out is named (Analog Out is on a Digital IO port), and then no port is made an output. |
| Analog Out | 0, 1, 2.5, 4 and 5 V. | Each level reads back from the output's converter within 3 mV. Analog In 1 follows as a line. |
| Analog In 1 and 2 | Analog Out 0 V and 2.5 V. | The single reading and the 1 ms samples agree. No input is at an end of its range. |
| Digital IO 1 and 2 as outputs | All four pairs of levels. | Each level reads back, and Digital IO 3 and 4 read it. |
| Digital IO 1 and 2 as inputs | Digital IO 3 and 4, all four pairs of levels. | Digital IO 1 and 2 read each level. |
| Digital IO 3 and 4 | Both directions. | They follow as inputs and drive as outputs. A level sent while they are inputs is refused. |
| PWM on Digital IO 3 and 4 | 10 Hz at 50 % and 25 %, then 1 kHz at 50 %. | The other end of the cable sees the edges and the duty. The controller counts the periods. At the end both duties are 0 and the period is the one the check found. After a lost reply the script sends no more PWM command: the report then says that the period may be changed. |
| Stop | Analog Out 2.5 V, Digital IO 1 and 2 high, PWM, and all LEDs on at range 6. | Stop turns all of them off and keeps the directions. All-off ends the display and leaves the outputs. This check needs the display OK too. |

What the script does around them:

- Before it drives anything it makes all four Digital IO ports inputs and sets Analog Out to
  0 V, and reads that back. Digital IO 3 and 4 come first. It does the same after each check
  and on every way out: a failed check, a lost reply, Ctrl-C. (One step at the very end of
  the run is the exception: it gives Digital IO 1 and 2 the roles of the start again. See
  below.)
- At a terminal the cabling check asks you to connect the kit only after the ports are inputs.
  With `--yes` it cannot ask, so the kit must be connected before. Stop does not change the
  direction of a port: a port that an earlier program left as an output drives against the
  other end of its cable until the script's first commands. So connect the kit to an arena that
  was just switched on. After a start only Digital IO 1 is an output, and it is low.
- At a terminal, after you answer the cabling question, the script reads the ports again
  before it drives anything.
- The two ends of a cable are never outputs at the same time. Digital IO 3 and 4 become outputs
  only after Digital IO 1 and 2 read back as inputs.
- The cabling check drives one port at a time, and reads that the port is an input again
  before it drives the next. When a port also moves the port of the other cable, the two lines
  are joined. The check fails, and no check sets two outputs to different levels.
- Before the cabling check makes any Digital IO port an output, it sets Analog Out to 3 V and
  then to 4.5 V and reads all four ports. A port that goes high has Analog Out on it. The check
  fails there. (The Digital IO ports are 5 V logic: an input is sure to read high only from
  3.5 V on.)
- When the cable from Analog Out to Analog In 1 is not found, the script does not know where
  Analog Out is connected. It makes no Digital IO port an output, and no kit check runs.
- Every read in the cabling check also reads the directions. A port that is not an input before
  the script made it one ends the check and the run.
- A check that drives one end of the cables reads the direction of the other end at every step:
  the cabling check, the Digital IO checks, the PWM check (at every read of its watch) and the
  Stop check. When the other end is an output too, the script did not set that: another program
  is using the controller, or it restarted. The check stops at that step and the run ends.
- When the script finds the arena in use before it has set anything (a display of another
  program), it changes nothing: no port, no mode, no Stop.
- The Stop check shows light and drives outputs. When it goes wrong, Stop is sent first, then
  the ports are made inputs.
- When the controller restarted during the run, the report says that its ports are as after a
  start (Digital IO 1 is an output), not as the script left them.
- After a restart of the controller or a fault of its supply during a display, no kit check
  runs either. A restart is seen at every reading of the up-time, and each kit check and each
  display check reads it before it starts.
- When the Stop check fails, no later check shows light or drives an output: Stop is how every
  display and output is ended.
- The kit checks leave all four ports as inputs and Analog Out at 0 V. At the end of the run
  the check "Digital IO roles, end of run" gives Digital IO 1 and 2 the roles they had when
  the script first read them, and reads that back. After a start that is: Digital IO 1 a
  programmable output (low), Digital IO 2 the trigger input. The controller refuses a level for
  a port that is an input, so a run that left Digital IO 1 an input would leave an arena that
  refuses the next program's level.
- It does that only when no check of the kit failed and the cabling check found every
  cable. When a kit check failed, the cabling check did not finish, or you did
  not confirm the kit, the script does not know what is on the connectors: it puts no role
  back, and the ports that it made inputs stay inputs. The report then says "DIGITAL IO 1 AND 2 WERE
  NOT PUT BACK". Running again does not bring the role back: the next run finds the ports as
  inputs and leaves them so. Put the cabling right, then restart the controller.
- Before it puts a role back, it reads Digital IO 1 and 2, then Digital IO 3 and 4, then
  Analog Out, and judges each reading before it sends the next request. They must be as the
  script left them: plain inputs, and 0 V. Anything else was set by another program: the check
  fails, the run ends, and nothing is put back. After it has put the roles back it reads
  them again in the same way. A role that does not read back, a port that drives and reads
  high, a high level at the other end of its cable, Digital IO 3 and 4 that are not plain
  inputs, or Analog Out above 0 V fail the check and end the run. All four ports are then made
  inputs and Analog Out is set to 0 V (the last resort: also for a port that another program
  set). With two roles to put back, the first is read back before the second is set.
  The readings and the commands are separate requests: a program that writes between them is
  seen at the next reading at the earliest, and one that writes after the last reading is not
  seen.
- What the script cannot know before it makes a port an output: whether something else
  drives that line. A port that is an input with nothing driving it reads high about as often
  as low on the bench arena, so a level read before says nothing. That is so for every check
  of the kit, and it is why the kit is allowed only when nothing else is on these connectors.
  The first reading after the command says it: the port and the other end of its cable must
  read low, or the port is made an input again and the run ends.
- After the roles are back the script does not take them away again: a run that is stopped
  in the very last check (Controller health), or by Ctrl-C after this step, leaves Digital
  IO 1 and 2 with the roles of the start.
- `bringup.json` has the same as numbers and names, under `ports`: the ports at the start,
  the last reading of the last check, the reading after a last resort, and whether the
  roles were put back. Each reading is what was read then, not the state now.
- The script puts back roles only. It sets no level: a port that was a high output at the start
  is low at the end. Digital IO 3 and 4 stay inputs and Analog Out stays at 0 V, whatever they
  were at the start: each is at the other end of a cable of the kit. The check says so (to
  check).
- The roles are not put back either when the run was stopped early, when the controller
  restarted, or when the script could not confirm that its outputs are off. The check and the
  report say which of these happened. One limit: Controller health runs after this check, so
  a restart that only that last check finds comes after the roles were put back.
- When Analog Out was left in frame-number mode, the script sets it to programmable and says
  so. That stays until the controller restarts.
- "Cannot confirm" also means a safe state that is not read back before anything was driven:
  the script then does not know what the ports do.
- When the script cannot confirm that its outputs are off, the check fails, the run prints
  **ANALOG OUT OR A DIGITAL IO PORT MAY STILL BE DRIVEN**, and the report shows it in red. The
  run ends there: no later check shows light, changes the mode or drives anything, and on a
  real controller the script sends no more commands. It exits with status 1.
- The PWM check reads the other end of each cable about 400 times a second. The controller
  reads a level at some moment between the request and the reply. So the script knows the
  least and the most time that each pulse and each gap took, and when each rising edge was,
  to within the time between two reads. Both cables are judged in every step: a port with
  duty 0 must stay low. What the check can say at the 100 ms period:
  - FAIL needs reads that no PWM in tolerance gives. In tolerance is a duty within 10 points
    and a period within 5 %, both at once: at 50 % and 100 ms a pulse of 38 to 63 ms. So: a
    pulse or a gap that is longer than the longest in tolerance or shorter than the shortest
    (a missing pulse is a long gap), rising edges that no periods in tolerance fit (each
    edge is known to lie between two reads; the edges of a run are taken together, so
    errors that add up over a few periods show), a high time out of tolerance whatever the line did in the time not known, or a count of
    periods that is wrong for every time the controller's two counts can be apart. A gap in
    the reads that can hold a whole pulse ends what the script concludes there: nothing is
    concluded across it.
  - PASS needs a watch of the whole 2 s with no two reads more than 10 ms apart. Then every
    pulse and every gap longer than 10 ms was read at least once. Nothing in it is a FAIL,
    every whole pulse and gap is inside its limits for all the time it can have taken, the
    period between the first rising edge and the last is in tolerance, and the high time
    is in tolerance with the time between a low and a high read counted as not known. A
    pulse or a gap shorter than 10 ms may not be seen: that is the resolution of this check.
    A single period is known only to about two read times. So single periods that are out
    by less than that, and cancel over a few periods, can pass: the mean period and the
    high time are still right then. An AD3 or an oscilloscope measures more closely.
  - Everything between is CHECK, and the result names what was not judged. A watch that
    cannot be judged because this computer paused is made again, up to three watches; a note
    says so. What an earlier watch showed at the edge of its limits is kept, also when that
    watch had a pause elsewhere. Reads that are missing do not turn a fault into PASS or a good PWM into FAIL.
  - A pulse, a gap or a duty that can be on either side of its limit is CHECK too: the reads
    do not measure it that closely.
- At the 1 ms period the reads are slower than the period. The share of high reads is then a
  sample of the duty: within 10 points passes, more than 20 points out fails, and between
  them the check is CHECK. The controller's count of periods is the measurement there.
- The PWM record (both duties, the period, running, outputs, not timed out) must be what the
  check commanded: in the reply to every command, and before and after every watch. If it
  is not, something else changed it or the controller did not do as told: the check fails
  and sets no more PWM. It still sets both duties to 0 and the period back, and the replies
  to those commands are judged whole too. The row shows the record that was wrong. A period
  that the firmware cannot have (the record at the start says less than 100 us or more than
  1 s) fails the check before anything is driven. The record is read twice before the first
  PWM command. If the two reads give two periods, or the second is not a record the firmware
  can give, the check fails, sets no PWM and does not write a period. The period is set
  back only when this check sent a command with a period.
- The Stop check passes its PWM row only when the reads show that the lines stayed low: 20
  reads or more, no two more than 25 ms apart, in one of up to three watches.
- Nothing is stored. No check of the kit writes a calibration.

Without an AD3 no voltage and no time is measured against an outside reference. The checks show
that each output moves its input and that each input follows. They do not show that 2.5 V is
2.5 V: that needs a meter or an AD3.

What the bench arena showed (10-10 v2, kit with a tee on Analog Out, 2026-12-30), for
comparison. Every check of this section passed on its first run on hardware. That run was
before the changes that three code reviews asked for (joined lines, the PWM period, the mode on
every way out, the direction of the other end at every read); the code after them has run
against the simulated controller only.

| What | Bench value |
|---|---|
| Analog Out read back | 0, 1000, 2499, 4000, 5000 mV |
| Analog In 1, not calibrated | 148 mV + 1.045 x Analog Out, each reading within 4 mV of that line |
| Analog In 2, not calibrated (tee) | 156 mV + 1.045 x Analog Out, within 5 mV |
| Single reading against the mean of the 1 ms samples | within 3 mV |
| PWM, period 100 ms | 20 rising edges in 2.0 s, high in 50 % and 25 % of the reads, 20 periods counted |
| PWM, period 1 ms | 1000 periods in 1.00 s, high in 51 % of the reads |
| Standard mode | 801 frames in 2.00 s of the controller's clock: 399.6 per second |
| Read a pattern back | 162538 bytes at 1258 kB per second |

The check "Analog In calibration check" needs no kit. It reads the stored calibration and
compares it with the nominal scale of the board. With no calibration stored it is CHECK.

## Stop, range limits and mode rules

Three more checks show light and need the display OK only:

| Check | What it does | What proves it |
|---|---|---|
| Range limits | All LEDs on at range 6. Then all-on with range 7, and a frame with range 7. | Both are refused, and the display does not change. |
| Standard mode | Selects Standard and shows all LEDs on at range 6 for 2 s. | The mode record says Standard, and the controller counts 400 frames per second. |
| Mode rules | Tries to change the mode during a display. Sets the refresh rate to 200. Selects Standard again. Selects a mode that does not exist. | The first and the last are refused. After the refresh rate the mode reads custom. Standard comes back by name. |

"Mode rules" changes the refresh rate for a moment. Neither the rate nor the mode is stored.
"Standard mode" and "Mode rules" select Standard again on every way out, after their display
has ended. After a lost reply the script still sends that selection and reads the mode, as it
does with Stop. When it cannot confirm Standard, the check fails, no later check shows
anything, the report says in red that **the controller may not be in Standard mode**, and the
script exits with status 1.

"Range limits" is CHECK when the supply current cannot be read: the refusals and the mode
record are right, and the light itself was not judged. It is also CHECK when the controller
refuses range 7 with an answer that does not name the range: the refusal may have another cause.
"Mode rules" fails when the display stops after the refused mode change.

## Controller health and the SD card

- "Controller health" runs last. It compares every up-time the run read with the clock: an
  up-time that went back means that the controller restarted during the run. It reads the crash
  record when the firmware gives it. A crash record fails the check.
- "SD card and pattern list" reads the card's type and size and the info of every pattern file.
  A pattern made for another arena is CHECK. A file whose info cannot be read fails. When the
  shape of the arena is not known, the fit of the files is not judged: CHECK.
- Every read of the card in one run must see the same file list (the card's generation
  number, and the number of files). A list that changed between two checks means that another
  program wrote to the card: the check fails and the run stops.
- "Old pattern files" lists the files that store a duty in place of a brightness range.
- "Read a pattern back" reads one test pattern a second time and compares every byte.

## The shape of the arena

The script does not need to be told how many rows of panels the arena has. The controller scans
every position after a start. The script reads that scan and the number of rows the controller
drives, and works out the shape once, in the check "Arena shape: rows in use". Every later check
uses it.

- Panels answer in every row the controller drives: PASS.
- Panels answer in rows 1 to n, and the rows after n are empty: the run treats the arena as n
  rows. The empty positions are not listed as missing panels, and their missing replies are not
  counted as faults. "Arena shape" is the one CHECK. It says to set the controller to drive n
  rows (active panel rows, in Arena Studio). A pattern made for n rows does not play while the
  controller drives more, and the start is slower.
- An empty row before a row with panels is a fault, not a shape: FAIL.

A row without power looks the same as a row that is not fitted. The CHECK says so. If you name
the rows (`--rows`), the script compares your number with what it found, and a difference
fails.

The scan covers the rows the controller drives, and no others. When the controller is set to
drive fewer rows than its firmware can, the check says so in a note: panels in a row beyond
the setting would not be seen.

The report's "Panels found" tile and the hardware record count against the rows the run judged
against. The record keeps the empty positions of the rows beyond them in their own list
(`positions_beyond_fitted_rows`).

## The rig's hardware record

Every run writes the record of what it read into its own run folder. Nothing else happens
unless you ask.

With `--save-record` the run's record also becomes the rig's record (`<rig>/hardware.yaml`).
That happens only when all of this is true:

- No check failed.
- Arena shape, Panels present and the two Panel reply errors checks are not CHECK. They say which
  panels the arena has, whether they reply and whether the row setting fits them, and a person
  decides first.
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
Before the scan the controller turns its outputs off, as Stop does: a level on Analog Out, a
running Analog Out table and PWM on a Digital IO port end. Set them again afterwards if another
program needs them. The report's table "This run" says whether the controller started the scan.
When the controller cannot switch Analog Out off, it does not start the scan. The check then
fails and says **ANALOG OUT MAY STILL BE ON**: the script did not set that output, so it does
not turn it off.

A panel with firmware older than the query shows the code PE04 on its LEDs. So on a real
controller the check runs only when you allow it: type `y` at the question, or give
`--panel-query`. Enter alone means no. Without it the check is NOT RUN.

The check also runs only after "Board id" has passed: no panel query goes through firmware that
is not known to be the build for the board you named. So name your board (`--board`).

The firmware fingerprints in the record are the ones the controller took when it started. A
panel that got new firmware since then shows its old fingerprint until the controller restarts.

## The display checks

Five checks show light on the arena, and "Panel reply errors" shows a test frame first. (Four
more are in "The checks of the test kit" and "Stop, range limits and mode rules".) They do
so only when you allow it: type `y` at the question "May the script show light on the arena", or
give `--display`. Enter alone means no. A simulated run needs the same OK. Without it the five
checks are NOT RUN, and "Panel reply errors" judges the counters as they are. In both cases
the script reads the counters once at the start of the run, so it can tell a bad reply that
came during the run (FAIL) from a count that was there before (CHECK). "Panel reply errors"
covers the time from that reading to its own end. The display checks come after it. At the
end of the run "Panel reply errors, end of run" reads the counters once more: a bad reply
that came with one of those displays is FAIL there. Without `--display` nothing is shown in
that time: that check is NOT RUN when the counters did not change, and FAIL when they did
(another program sent frames). Its PASS says that replies were checked and none was
bad. It does not say that every display was checked: the counters give one total.

| Check | What the arena shows | What proves it |
|---|---|---|
| Panel reply errors | All LEDs on at range 6 (the dimmest) for 4 s. | The controller checks every panel reply in that time. None may be bad. A count from before the run is named and is CHECK. |
| Panel order | The panel-map frame: each panel shows its own number. | You. With nobody to ask the check is CHECK. |
| All on, all off | All LEDs on at range 2, then all off. | The supply current rises and comes back. The mode record follows. |
| Color banks and gray levels | One frame per LED bank, then all banks, then the 16 gray levels. | Each bank adds current. The current does not fall from one level to the next. |
| Brightness range 6 to 2 | All LEDs on at range 6, 5, 4, 3, 2. | Each step adds about twice the current of the step before. |
| Play a pattern from the card | The ramp from the SD card, at 20 frames per second for 4 s. | The frame position moves at that rate. The trial ends by itself. |

What the script does around them:

- It shows its frames in Standard mode only. In another mode the checks are NOT RUN.
- It shows nothing until "Board id" and "Operating mode record" have passed, the firmware lists
  the brightness range and has a health record, the power input reports a good supply, and the
  scan has found a panel. On a 10-10 v2 the firmware must also list the power input record
  (feature bit 16): without it a drop of the supply could not be seen.
- All LEDs on is never brighter than range 2. Ranges 1 and 0 are not shown: with a USB-C PD
  supply, the load that all LEDs release at once when they go off at those ranges can restart
  the controller. The test frames are streamed at range 3.
- It ends every display it starts, and then reads that no display runs. "All on, all off" ends
  its display with all-off. Every other check ends with Stop, which also sets Analog Out to 0 V
  and the Digital IO outputs low.
- Stop is sent on every way out: a failed check, a lost reply, Ctrl-C. When the script cannot
  confirm it, the check fails, the run prints **THE ARENA MAY STILL SHOW LIGHT**, the report shows
  it in red, and no later check shows anything. The script cannot send Stop when its own
  process is killed or the USB cable comes off: the controller then keeps the last display on.
- It sends Stop only after a display command of its own went out. When it finds a display that
  it did not start, it sends nothing more: that display may be somebody's experiment.
- When the controller restarts during a display, or its power input reports a fault, the check
  fails and no later check shows anything.
- The power input is watched over the whole run, not only inside one check. Each reading is
  compared with the one before it: before a check shows light, before every further display
  command of the same check (each brighter step of "Brightness range 6 to 2", each streamed
  frame, the second trial of "Play a pattern"), after the check's display has ended, and at
  Supply power. A power-good drop, a hard reset or errors on the bus to the USB-C chip that
  were counted between two readings keep every later check from showing light, and Supply
  power fails for them. So does a fault at ONE reading between two display commands of a
  check (the supply not good, no answer from the USB-C chip, a record that contradicts
  itself, a read that was refused), also when the next reading is good again: the next
  display command is not sent, and no later check shows light.
- "Panel reply errors" clears the panel reply counters before its test frame. Nothing is stored.
  It reads them first: a count of bad replies that it clears is in the report.
  The controller keeps the range of the last all-on until it restarts.
- These checks set no output. But an output that an earlier program set to follow the display
  follows these displays too: Analog Out in frame-number mode, or a Digital IO port that gives a
  pulse per frame. Disconnect what must not get such a signal, or set those outputs back first.
- The frames are the script's own test pattern files (`rig/bringup/patterns`), streamed from the
  computer. Only "Play a pattern from the card" plays a file from the SD card, and it is NOT RUN
  when the ramp file is not on the card (see "Test patterns for the SD card").

At a terminal the script asks what you saw: "Is every panel lit?", "Are the numbers in that
order, upright, with the square at the bottom left?", and so on. A frame that you are asked
about stays on until you answer. Answer `y` or `n`, or press Enter when you did not look. A `n`
fails the check. With `--yes`, or with no terminal, nobody is asked: "Panel order" is then CHECK,
and the other checks pass on the supply current alone, with a note that nobody looked.

The supply current is the controller's own reading (the 10-10 v2 with the PD power input has
one). On a board without it, a check that needs the current is CHECK or NOT RUN, and your answer
is the proof.

What the bench arena showed (10-10 v2, 20 panels, 2026-12-30), for comparison:

| Display | Supply current above the dark arena |
|---|---|
| All LEDs on, range 6 to 2 | 237, 247, 269, 317, 423 mA |
| One LED bank, range 3 | 162 to 190 mA (a frame of zeros: 122 mA) |
| All banks, range 3 | 316 mA |

The current of all LEDs on has a part that does not change with the range, so the current itself
does not double from range to range. The steps do. Gray levels 5 and 6, 10 and 11, and 14 and 15
drew the same current on that arena. The check notes such pairs and does not fail them.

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
stopped early (the link failed or the arena was found in use), when it could not confirm that
its outputs are off, or when `--save-record` was asked and the rig's record was not replaced,
and 2 when it could not run.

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
says what each shows and which LED color each bank is on each panel version.

The check "Test patterns on the card" lists the card and compares each of the nine files byte
for byte. It is CHECK when a file is missing or has other content. This version loads and
deletes nothing. Load a missing file with Arena Studio. For a file with other content, delete
it from the card in Arena Studio first: Arena Studio does not replace a file, it stores a
second copy under another name. Other files on the card are listed and left alone.

The whole check must see one state of the card. When a file is added, deleted or rewritten
while it runs, the check fails and the run stops: another program is using the controller.

## Qwiic sensors

The check "Qwiic sensors" scans the Qwiic jack and lists every address that answers, with the
likely part. An address is not a proof of the part, and one part can answer at two addresses.
The check does not read the sensors yet. Give `--have qwiic` when parts are fitted: then an
empty bus fails. An empty bus with no part listed passes, but it does not prove the jack.

## What the script never does (this version)

- It never opens a serial port that you did not name or pick.
- It never shows a frame unless you allow the display checks. With them it never shows all LEDs
  on brighter than range 2, and it never leaves a display on.
- It never sets Analog Out or a Digital IO port unless you allow the checks of the test kit.
  With them its own commands never drive both ends of a cable (it cannot stop another
  program that writes to the same controller), and it never leaves an output on, but for a
  role of Digital IO 1 or 2 that it found at the start of the run and puts back at the end (an
  output that is low, as after a controller start). (Stop, at
  the end of a display, sets Analog Out to 0 V and the Digital IO outputs low. An output that
  was set to follow the display follows the script's displays: see "The display checks".)
- It never leaves a mode or a refresh rate changed. Only "Standard mode" and "Mode rules" set
  them, with the display OK, and they select Standard again.
- It never talks to the panels unless you allow the panel identity query or the display checks.
- It never sends a command that the firmware does not list. Old firmware shows an error on the
  arena when it gets a command it does not know.
- It never changes a stored setting, a calibration or a file on the controller, the panels or
  the SD card. The controller notes every command it gets in its own log (telemetry, in memory), as it
  does for any program, and counts it as activity.
- It never formats the SD card.

Later versions will measure with an AD3, show frames in every mode, calibrate and store. Each
stored change will ask first.

## If something goes wrong

| What you see | What to do |
|---|---|
| `could not open <port>` | Another program holds the port. Close the Studio tab, then run again. |
| `The bring-up needs the Python package arena_interface (and pyserial)` | Start the script with `pixi run bringup` from the checkout. That environment has both. |
| `The simulated controller needs Node.js` | Start the script with `pixi run bringup` from the checkout. That environment has Node.js. |
| Controller firmware fails: the commit reads `unknown` | The firmware was built without its Git history. Install a release build. |
| The list shows no serial port | Plug in the controller's USB cable, wait 10 s, start again. |
| Connect fails with `the controller did not answer in time`, and the cable is good | The controller may run firmware older than the command frame. It does not answer a frame. Install the current controller firmware, then run again. |
| A check fails with `not sent: a reply came before the request was sent`, `byte(s) that are not a frame`, or `it answers another request` | Something else talks to the controller, or the USB link lost bytes. The run stops there. When the message starts with `not sent`, the command did not go out. Close every other program that uses the arena (a Studio tab, a terminal), check the cable, then run again. |
| Connect fails: "does not name the frame (feature bit 20)" | The controller answered a frame, and its feature list does not name the frame. The script knows no such firmware and asks nothing more. Install the current controller firmware. |
| Connect fails | Check the USB cable. Unplug the controller, plug it in, wait 10 s, run again. |
| Hardware record is CHECK | You gave `--save-record`, and the rig's record was not replaced. The report says why. The record of the run is in its run folder. |
| Panel identity is NOT RUN | Allow the panel query, name your board, and stop a running display. The report says which. |
| `delete hardware.yaml.lock` | A run stopped while it wrote the rig's record. Check that no other run is going, then delete that file in the rig's folder. |
| Many checks are NOT RUN: "The link to the controller failed earlier" | One reply was lost, wrong or could not be read, so the script stopped sending. Check the cable, close every other program on the port, run again. |
| Arena shape is CHECK: "The controller is set to drive ... rows" | Panels answer in fewer rows than the controller drives. If the other rows have no panels, set the active panel rows in Arena Studio (Controller, Panel rows), then run again. That setting is stored in the controller. If those rows have panels, they have no power: check their power and cables. |
| Arena shape fails: "and a later row has panels" | A row with no panel lies before a row with panels. Do not change the row setting: check the power and the cables of that row. |
| Panel reply errors names positions "beyond the ... rows" and passes | Positions that are meant to be empty give missing replies until the controller has scanned its panels after a start. They are counted and not judged. See Arena shape. |
| Panel reply errors is CHECK: "the count is old" | The counters held bad replies before the run started, and none came during the run. The counters keep a fault until they are cleared or the controller restarts. Look at the panel that is named: its connector, its power. Run again with `--display`: the script then clears the counters and shows a test frame, so the old count is gone and a count in a later run is newer. If the count comes back, the panel or its connector has a fault that comes and goes. |
| Panel reply errors is FAIL: "lower than at the start of this run" (or "than at an earlier reading") | Another program cleared the panel reply counters during the run, or the controller restarted. The script cleared nothing and showed no test frame, and on a real port the run ends there. Close every other program on the port, check the controller's power, run again. |
| Panel reply errors, end of run is FAIL and names a panel | The panel gave bad replies during this run, in the time that the summary names. Look at that panel's connector and power, and run again. The counters do not say which display the bad replies came with. If "Panel reply errors" passed in the same run, its test frame was clean and the fault came with a later display. If it comes back, report it with the run folder. |
| Panel reply errors, end of run is CHECK: "checked no reply in that time" | The controller accepted display commands and counted no reply. Another program may have switched the reply check or cleared the counters. Close every other program on the port and run again. |
| Panel reply errors (or Panel reply errors, end of run) is FAIL: "the script has shown nothing in this run" | The controller counted panel replies, and it does that only while it sends frames. The script had sent none, so another program shows a display on this arena. On a real port the run ends there. Close that program, then run again. |
| Digital IO roles, end of run is FAIL, or the report says "DIGITAL IO 1 AND 2 WERE NOT PUT BACK" | The kit checks made Digital IO 1 and 2 inputs, and the script did not give them the roles of the start again. The check says why: most often the cabling check did not find every cable. The controller refuses a level for a port that is an input. Running again does not bring the role back: the next run finds the port as an input and leaves it so. Put right what the check names, then restart the controller, or set the role of the port again in Arena Studio, before an experiment uses the port as an output. (NOT RUN with "changed no Digital IO port" is a run without the kit: nothing to do.) |
| Panel reply errors is FAIL and names positions where the scan found no panel | The position is in a row with panels, or the counters do not account for every bad reply. For a position in a row with panels: check the panel's power and connector. Otherwise restart the controller, run again, and report it if it stays. |
| Test patterns on the card is CHECK | A test pattern is missing on the SD card or has other content. Missing: load it with Arena Studio from `rig/bringup/patterns/10-10/card`. Other content: delete that file from the card in Arena Studio first, then load the test pattern. Run again. |
| Test patterns on the card fails: "no SD card that it can read" | Put a card in the controller or seat it again, restart the controller, run again. |
| Qwiic sensors fails: "No part answers" | You listed sensors and none answered. Check the cable, and that the part is a 3.3 V Qwiic part. |
| Metronome at rest: "Lost ticks in that time are not known" | The lost-tick counter was full (255) before the measurement. Restart the controller, then run again. |
| Metronome at rest: "The fault counters were cleared while they were measured" | Another program cleared the counters during the measurement. Close it, then run again. |
| Panels present fails: "No panel answers in row ..." | Check the power and the cables of that row. See Arena shape for what the script found. |
| Metronome is CHECK: "could not be timed" | A reply was slow. In the first 12 s after the controller starts, a reply can take more than a second when positions have no panel. Wait and run again. |
| A display check is NOT RUN: "You did not allow it" | Run again with `--display`, or answer `y` to the question about light. |
| A display check is NOT RUN: "The controller is in ... mode" | This version shows its frames in Standard mode only. Select Standard in Arena Studio, then run again. |
| **THE ARENA MAY STILL SHOW LIGHT** | The script could not confirm that its display stopped. Switch the arena's power off and on. Then check the USB cable and run again. (A Studio page can send Stop only when it speaks the command frame. Arena Studio of this branch does not.) |
| A display check fails: "answered Stop with an error" | The display is dark, and Analog Out did not answer the controller. Restart the controller and run again. Report it if it stays. |
| Supply power is CHECK: "No USB-C contract" | The arena runs without a contract. The summary names what the supply advertises without one (3 A, 1.5 A or the default USB current), as the controller read it; the script does not limit the arena to that: it says afterwards whether the draw was inside it (see the row "MORE than"). It also says whether Power Delivery is on and how many Power Delivery messages the controller got since it started. After errors on the bus to the controller's USB-C chip the summary says that the reading may be old. A supply that does not speak USB Power Delivery gives no contract: that is not a fault. If the supply does speak it, switch the arena's power off and on and run again; report it with the `bringup.json` if it stays. |
| Supply power is CHECK: "sees no supply on a CC line" | Power is good, Power Delivery is off, and the controller reads no advertised current and names no CC line: no CC line of the USB-C jack shows a supply. Let the run finish. Then switch the arena off, turn the USB-C plug over at the arena, switch it on and run again. A USB-C cable has one CC wire, and it meets the jack's other CC contact that way. If there is a contract then, turn the plug back once: no contract again points to a CC contact of the jack or of the plug. Check the jack, and keep the plug the way round that works. If nothing changes, try another cable and supply. A power meter or an adapter in the cable, or power that does not come through the USB-C jack, gives the same reading. (Bench 10-10 v2, 2026-12-31: no supply on CC one way round in 14 of 14 starts, a contract the other way in 6 of 6; the plug was not turned back.) The summary says nothing about the plug while Power Delivery is on (the controller then reads only the line it chose) or after errors on the bus to the USB-C chip (the reading may be old). |
| A display check is NOT RUN or fails: "the USB-C chip of the power input" | The controller could not talk to its own USB-C chip before or after the display, or counted errors on the bus to it during the display, so a reset of the supply is not ruled out. No later check shows light. Switch the arena's power off and on and run again. Report it with the `bringup.json` if it stays. |
| Supply power is CHECK: "MORE than", "not judged", "not compared" | Supply power compares the supply currents the run measured with what the supply allowed: the contract's current, or without a contract the current the supply advertises (3 A, 1.5 A, or the default USB current). No display is limited by this comparison: it is said afterwards. Only a draw that is "inside" lets Supply power pass. The readings are of two kinds. A display check takes the mean of the 1 ms samples of the last 210 ms or less: dark, at a frame, at each range (the brightest all-on step is range 2). And every power input record the run reads carries the power input's own filtered value: before and after a display, before each further step, and at Supply power. A check that shows light and takes no reading (a pattern that plays, the long run) is not in it. Both kinds are the arena's own monitor, not calibrated. So "MORE than" is CHECK, not FAIL: check the current with a USB-C meter. If it holds, the arena needs a supply and cable that allow more current (USB-C gives 5 A at most), or a dimmer display. When Supply power fails for another reason, a reading above what the supply allowed is named in the same summary. Each reading is compared with what the supply allowed around it: the power input record before it and the next one after it. When the two differ, the reading is laid on neither. The draw is "not judged" when what the supply allows changed during the run (a change between two records is not seen), when a reading of a display check could not be taken (the highest reading may then not be the highest draw), and on the default USB current up to 900 mA: that is 500 mA from a USB 2 port and 900 mA from a USB 3 port at most, and the controller cannot tell what the port gives. Above 900 mA it is "MORE than". A supply and cable that make a contract leave no doubt. The draw is "not compared" when the record does not show what the supply allows: no advertised current, no contract and errors on the bus to the USB-C chip (the advertised current may be old), a contract current of 0 or of more than 5 A. |
| Supply power or a display check: "contradicts itself" | The power input record names a contract, a Power Delivery flag and a state that do not fit together. A display check then shows nothing more. Run again. Report it with the `bringup.json` if it stays. |
| Supply power fails: "Earlier in this run" | A display check found a fault of the power input before or after it showed light (a power-good drop, a hard reset of the supply, a bus error to the USB-C chip, a record that contradicts itself, a count that is full, errors on the bus during the display), or the power input counted such an event between two displays or after the last one. No display was shown after that. Supply power fails for it also when its own reading is good. Switch the arena's power off and on and run again. |
| Supply power fails: "cannot talk to the USB-C chip" | The controller lost the connection to its own USB-C chip, so nothing it says about the supply can be trusted. Switch the arena's power off and on and run again. Report it with the `bringup.json` if it stays. |
| A display check fails: "Before the next display of this check" | The check shows more than one display. Before each one but the first it reads the power input. That reading was not good (the supply not good, no answer from the USB-C chip, a record that contradicts itself, a refused read, or a counted event). The next display was not sent, and no later check shows light, also when the next reading is good again. Read "Supply power" in the report. |
| A display check is NOT RUN: "does not list its record (feature bit 16)" | The board is a 10-10 v2, and its firmware does not give the power input record. A drop of the supply during a display could not be seen, so nothing is shown. Install the current controller firmware. |
| Panel identity fails: **ANALOG OUT MAY STILL BE ON** | The controller turns its outputs off before it scans the panels. Analog Out did not answer, so the controller did not start the scan. The script did not set Analog Out and sent nothing more. Check what Analog Out drives. Switch the arena's power off and on if you are not sure. |
| A display check is NOT RUN: "does not report a good supply" | The power input does not answer, or says the supply is not good. Read "Supply power" in the report, fix the supply, run again. |
| A display check is CHECK: "could not be read at every step" or "for every frame" | A reading of the supply current was missing, so the current proves nothing. Run again. Report it with the `bringup.json` if it stays. |
| A display check is NOT RUN: "Nothing more is shown in this run" | The controller restarted during an earlier display check, or its power input reported a fault. Read that check first. |
| All on, all off fails: "raised the supply current by ..." | The LEDs took too little current. Look at the arena during the check. If the panels are lit, report it with the `bringup.json`. If they are dark, check the panel power. |
| A display check fails: "the controller restarted" | The power supply did not hold the change of load. Use the supply the arena came with. With a USB-C PD supply, report it with the `bringup.json`. |
| Panel order fails | A panel shows another panel's number. Check the order of the columns and the row cables. |
| Color banks and gray levels fails and names a bank | That LED bank added no current on the whole arena. Look at the arena during the check, and run the LED scan when it is built. |
| Play a pattern from the card is NOT RUN: "is not on the card" | Load the test patterns on the SD card (see "Test patterns for the SD card"). |
| A kit check is NOT RUN: "You did not say that the kit is connected" | Connect the kit without an AD3 (`pixi run bringup -- --cabling`), then run again with `--kit plain`, or answer `y` to the question about the kit. |
| Cabling of the test kit fails and names a connection | That cable does not carry its signal. Check the cable and both connectors, then run again. The checks that need it did not run. |
| Cabling of the test kit fails: "The two Digital IO cables are swapped" | Digital IO 1 must go to Digital IO 3, and Digital IO 2 to Digital IO 4. Move one end of each. |
| Cabling of the test kit fails: "the port of the other cable" | One port moves both inputs. The two Digital IO lines touch, or a cable is on a wrong connector. Check the kit against `pixi run bringup -- --cabling`. No Digital IO check ran. |
| Cabling of the test kit fails: "Analog Out moves Digital IO" | Analog Out is connected to a Digital IO connector. Move that cable to Analog In 1. No port was made an output. |
| Cabling fails: "does not know where Analog Out is connected" | The cable from Analog Out to Analog In 1 is missing or bad. No Digital IO port was driven. Fix that cable first, then run again. |
| Digital IO 3 and 4 or Mode rules is CHECK: "does not name" | The controller refused the command for another reason than the rule under test (busy, for one). Run again. |
| A check is NOT RUN: "Stop or all-off did not do what it must" | The Stop check failed. Read it first. Nothing more is shown or driven in that run. |
| A Digital IO check fails: "both ends of a cable drive" | A port changed direction, and the script did not do it. Another program is using the controller, or it restarted. Close other programs and run again. |
| The report says: "The PWM period of Digital IO 3 and 4 may be changed" | A reply was lost during the PWM check. Set the period together with the duty, or restart the controller. |
| PWM on Digital IO 3 and 4 is CHECK: "Not judged: This computer read too slowly or with a pause" | This computer was busy or stopped for a moment in each of the three watches. The check names what it could not judge; nothing that it could judge was wrong. Close other programs and run again. |
| PWM on Digital IO 3 and 4 is CHECK: "A value is at the edge of its limits" | A pulse, a gap or the duty that the script saw can be on either side of its limit. Measure it with an oscilloscope or an AD3. |
| Range limits is CHECK: "was not judged" | The supply current could not be read, so the script did not see the light. See Supply power. |
| **The controller may not be in Standard mode** | The script changed the refresh rate or the mode and could not confirm Standard. Select Standard in Arena Studio, or restart the controller. |
| A kit check fails: "did not get every port to a safe state" | A port did not read back as an input, or Analog Out did not read back as 0 V. Nothing was driven. Restart the controller and run again. Report it with the `bringup.json` if it stays. |
| **ANALOG OUT OR A DIGITAL IO PORT MAY STILL BE DRIVEN** | The script could not confirm that its outputs are off. Switch the arena's power off and on before you connect anything else to these connectors. Then check the USB cable and run again. |
| Analog Out fails: "slope" or "do not lie on a line" | Analog In 1 does not follow Analog Out as it should. Check the cable. If Analog Out reads back right, the input stage or the output stage is at fault: report it with the `bringup.json`. |
| Analog In calibration check is CHECK: "has no stored calibration" | The input that is named reads on the nominal scale of the board. Calibrate in Arena Studio when you need readings in volts. |
| Analog In calibration check is CHECK: "repeat its calibration" | The stored points of Analog In 2 were taken on the other converter. They stay in force and are a few millivolts off. Repeat the calibration of Analog In 2 in Arena Studio. |
| Stop fails | Stop left an output or the display on. This is a firmware fault: report it with the `bringup.json`. One case is not a firmware fault: the row "Stop with PWM" says that the reads were "too few or too far apart to show that the lines stayed low". Then this computer was too slow in three watches. Close other programs and run again. |
| Mode rules fails: "could not confirm that Standard is selected again" | Select Standard in Arena Studio, or restart the controller. |
| Controller health fails: "up-time did not grow" | The health record gives the same up-time through the whole run. Send the report to the firmware's authors. |
| SD card fails: "did not give the SD card record" or names files with "When a second run says the same" | The controller refused a request (it names why). Close other programs and run again. Only when a second run says the same: copy what you need, then format the card in Arena Studio. |
| Controller health fails: "restarted during this run" | The controller lost power or reset. Check the supply and the USB cable. With a USB-C PD supply, report it with the `bringup.json`. |
| Controller health fails: "holds a crash record" | The firmware stopped on a fault at some time before the run. Send the report to the firmware's authors. The record stays until the power is switched off. |
| SD card and pattern list is CHECK: "made for another arena" | Those patterns cannot be played on this arena. Delete them in Arena Studio, or leave them. |
| Old pattern files is CHECK | Those files store a duty in place of a brightness range. Make them again in Arena Studio. |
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
| `bringup/records.py` | The controller's records as the checks and the report read them. Every record is decoded by `arena_interface`; this file turns the result into the fields the checks use and holds the bring-up's own words and limits (the texts of the feature bits, the mode table, the boards). It holds no record layout and looks at no byte of a payload. The head of the file lists the two things that are the bring-up's own (the SD record against the reply's status, and "no feature list" against "a list that names nothing") and the replies the library reads more strictly than the JavaScript (the bring-up keeps the library's rule). A decoder never raises: a reply that the library cannot read, or fails on, is "does not decode" with the reason. |
| `bringup/link.py` | The link to a simulated controller (`SimLink`) or a real one (`SerialLink`). Each request goes out as one frame of host link version 2, and what comes back is split into frames by the frame parser of `arena_interface` (`arena_interface.frame`). The exchange itself is the link's own, and stricter than the library's `Transport`: see the rules below. |
| `bringup/sim_server.js` | Starts the simulated controller and puts it behind stdin and stdout. The simulated controller is the arena firmware itself, built as a WebAssembly program by the firmware repository (`sim/arena-sim-wasm.js`; `sim/firmware.json` names the firmware commit). The server holds no model of the controller: it turns its options into the simulator's settings (panels, cables, inputs, the card) and passes bytes in and out. Its header lists the options. |
| `bringup/report.py` | The HTML report, the hardware record, the review table. |
| `tests/test-rig-bringup.py` (repository root) | The tests. No hardware. Part of `pixi run test`, which runs the file with no option: the sections one after another, each in a process of its own (about 15 minutes). To run it by itself, at the repository root: `pixi run python tests/test-rig-bringup.py`, with `--list` to name the sections and `--section NAME` to run one. `--jobs 8` runs 8 sections at a time (about 10 minutes). Every failure counts, however the sections run. Some checks time this computer; the seven sections that hold them run after the others, one at a time. When other programs keep the computer busy, such a check can still fail with no fault; the run then names, for each failed section, the command that runs it alone. |
| `bringup/patfile.py` | Reads a pattern file and checks every byte of it. |
| `bringup/patterns/` | The test patterns for the SD card and the script that makes them. |
| `tests/test-rig-bringup-patterns.py` (repository root) | The tests of the patterns. No hardware. |

Rules:

- There is one description of the wire: the JavaScript module of the G6 pages
  (`js/g6/wire.js`). The test runs the library's command builders, `records.py` and the
  JavaScript on the same bytes: every request must be the same bytes, and every field
  `records.py` gives must equal the page's. A difference is
  fixed in the JavaScript or in the library (`arena_interface`), not by bytes of the
  bring-up's own. Where the library reads a reply more strictly than the page (a cut crash
  record, an older PWM or Analog Out record, a damaged commit text), the bring-up keeps the
  library's rule; the head of `records.py` lists these, and the test asserts each one. The exceptions, each asserted by the test. Five fields of the power input record are not on the
  page (`decode_power_input` names them): the test compares those with the bytes of two
  records read on the bench. A trial that names no range ends after the duration in the
  library; the page adds the byte 0 (both mean the byte stored in the pattern). The page reads
  a file 480 bytes at a time, the library 4096 (the most in one reply). The page has no command
  for the refresh rate (the operating mode sets it) and none that sets the check of the panel
  replies; the library's are checked by their bytes. Of the Analog Out record the page gives
  the level alone. The page gives the flags of the calibration record as a number and reads
  "must be repeated" with a function of its own. A trial whose duration is not a whole number
  of 10 ms steps is rounded differently by the two (the bring-up's trials are whole steps).
- The bring-up uses the lab's Python interface, `arena_interface`
  (`github.com/reiserlab/arena-interface`), pinned to one commit in the root `pixi.toml`. A newer
  commit of the library is used only when that line names it: a run whose installed library
  is another commit ends before the port is opened, with the advice to run `pixi install`
  (two commits of the library can have one version number). The link uses the
  library's frame parser, the checks build every command with the library
  (`arena_interface.messages`, as `m.all_on(3)`), and every reply is decoded by the library
  (through `records.py`). `Context.ask` takes such a request and
  nothing else: bytes carry no requirement (next point). A command that must be refused,
  which the library does not build (a range of 7), is made by `_bad_argument` from the
  command it stands for, and keeps that command's requirement (a template without a
  requirement is refused). The report names the library and its commit under "This run".
  The time limit of a request is the check's own; the library's is not used.
- One reply is decoded once. The trace, the watch for a running display and the check all
  read the same reply, and get the same record or the same reason (`records.Reply`). A
  reply that the controller accepts and that does not decode stops the run when it is read
  with `Context.read`, and always when it is one that says whether a display runs or which
  mode is in force (health, the mode record, the metronome), whoever asked and whether the
  script's own display is on or not.
- The library says, for each command, what the controller must report before the command
  may be sent (a capability, a feature bit, a flag or a version of the firmware version
  record). Older firmware can take the same bytes for another command: the two PWM commands
  were the other way round before the range byte. The catalog gates a check on its feature
  bits (`needs_bits`), or the check's code asks first (`ctx.has(...)`). `Context.ask` is the
  net under both: a request whose requirement the controller did not report is not sent.
  Before the controller info is read, only a command that requires nothing is sent. A check
  whose first command is held back is NOT RUN with the reason. A check that is held back in
  the middle FAILS: it ran in part, and what it found on its way out is lost. That FAIL
  means a gap in the script, so when a check uses a new command, put what the library
  requires for it into `needs_bits`, or ask in the code before the command.
  `tests/rig-bringup-requirements-scan.py` looks for such gaps: it runs the whole bring-up on
  the simulated controller once for each thing a firmware can lack (28 runs, about 15
  minutes). It fails when a command was held back, when a run was not whole, or when the
  thing was not really taken away. Run it by hand after a check gets a new
  command; the test suite does not run it.
  The last resorts (Stop, the outputs, Standard) are not held back, and their commands are
  built once when the run begins, not when they are needed (`checks.last_resorts`; the
  script hands them to the context). A library that cannot build them ends the run before
  a port is opened (exit 2). The same rule holds
  inside a check: the commands of its way back are built before the check changes anything
  (the PWM check builds the two commands that set the period back first).
- A fault of the script is handled like a fault of the arena where safety hangs on it. The
  functions that end a display, make the ports inputs, select Standard and set the PWM
  period back catch every exception, not only a link fault. When one of them cannot build
  its command, or the command is held back, the command of the last resort is sent at once
  (Stop before the mode is set back, the ports before anything else is asked), and the run
  is marked as not whole: on a real port nothing more is sent, and the check fails. When a
  display check ends by an exception, the up-time and the power input are still read, and
  a restart or a supply fault is added to the result and keeps every later check from
  showing light. When those readings themselves fail, nothing more is shown. The test frame
  of Panel reply errors has the same protection as a check that runs through `_shown`. When
  the Stop check fails for any reason, the runner itself keeps the later checks from
  showing light or driving an output. Ctrl-C is not swallowed by a fault on the way out.
- `Context.ask` takes a request of the library (`messages.Request`): one frame for one
  reply. A file goes over the link in many such requests (block reads, upload chunks).
- `--help`, `--list` and `--cabling` work without the library. A run does not (exit 2).
  The test of this starts Python with `-E -S`, so a library on `PYTHONPATH` does not count.
- `link.py` does not use the library's `Transport`. The library is made for a program that
  keeps going after a fault: it drops a reply with another request number and waits on, throws
  away bytes that are no frame, and closes the port after a failed read. A bring-up run is a
  judgment, and it must be able to send Stop at the end. So the link keeps its own exchange,
  with these rules. Keep them.
  - Every request and every reply is one frame of host link version 2: the marker `F5`, the
    length, the request number, the opcode, the body, the check sum. The link makes the frame
    and takes it off. The checks, the trace and the report see a command as opcode and
    arguments, and a reply as opcode, status and payload. Request numbers run from 1 to 255;
    the first of a run is drawn at random. 0 marks a frame that the controller sends unasked.
  - The reply is the first numbered frame after the request, at once. It must carry the
    request's number. A frame with another number is a `LinkError`: it answers another
    program's request, or a request of before. When the reply has the number and another
    opcode, `Context.ask` sees that and stops the run.
  - Bytes that are no frame are a `LinkError` at the first look that finds them: bytes with
    no marker before them, a frame with a wrong check sum or a length no reply has, a frame
    that the next marker cut. A good reply behind such bytes is not taken for the reply.
    An unasked frame is no fault. A debug build sends its text in such frames at any time;
    the link counts them (`text_lines`, `unasked_other`).
  - One request has one reply. A second numbered frame, or bytes that are no frame, in the
    same read as the reply are a `LinkError`. After the last command of a run the line is
    looked at once more (`Context.last_look`); a numbered frame, other bytes or a frame that
    does not end make the run not whole. What a last resort confirmed before that (display
    off, outputs off, Standard) then no longer counts, and the tester is told.
  - A frame that has begun when the line is looked at (before a request, at the end of a
    run) gets 0.3 s to end, and is then judged as a whole frame. When it does not end, the
    request is not written.
  - The look at the line before a request takes 0.5 s at most, all in all: every look again
    and every wait for a frame to end are inside that one limit, because the last Stop of a
    run waits behind it. A debug build whose text comes so fast that the line never becomes
    empty in that time cannot be tested: a reply may wait behind the text, so the request
    is not written.
  - What is on the line before a request is written cannot answer it, whatever its number.
    `request()` then writes nothing (`NotSent`): something else talks to the controller. When
    a command that would start a display or drive an output was not written, `Context.ask`
    does not mark the display or the outputs as the script's own, so the last resort sends no
    Stop for it.
  - `request_last()` always writes: after a lost reply, on a line that is not clean, after a
    failed read. Only the three last resorts use it (`Context._send_last`). When the line was
    not clean it raises after the write and after it read the reply, so a reply of doubtful
    age confirms nothing. A port that is gone cannot be written to; the run then says that
    the arena may still show light. What goes wrong in a last resort is a fault of the run
    (`Context.fault`), also when the read-back after it is good. The wait for a quiet line
    before a last resort (3 s at most) is made once: on a line that never becomes quiet,
    Stop goes out without a second wait.
  - The link counts what was on the line that no request waited for (`unasked`). When that
    count grows, another program talks to the controller, or the line lost bytes. What a
    last resort confirmed before no longer counts (`Context._unasked`), and the report does
    not say that the display ended.
  - A write of which the port says that no byte went out is `NotSent`.
  - After a write that did not end (Ctrl-C, a port error, fewer bytes written than asked)
    the next request is written at once. The marker of its frame starts a frame, always, and
    the controller gives up the frame it had begun. No rule of the frame has a time in it.
  - A late reply that arrives after the look at the line and before the reply has, as a
    rule, another request number, and then does not pass for the reply. A request number is
    one of 255, so this is not proof: a frame of another program can carry the number of a
    request of this run. The port is opened for this program alone, a real run stops after
    any lost reply (what the controller did with that request is not known), and traffic
    that nobody waited for takes back what a last resort confirmed.
  - A frame that has begun when the line is looked at gets 0.3 s to end. When it ends as
    text, the line is looked at again: a reply can wait right behind its last byte.
  - The wait for a quiet line keeps what the parser holds and judges it like what comes
    then. The start of a frame that never ends is thrown away and counted as traffic that
    nobody waited for. One place does that (`_Link._forget`), whenever the bytes came:
    before a request, in the wait for a reply that then times out, or in the wait for a
    quiet line. So what a last resort confirmed stops counting in each of the three cases.
    The port's buffer is not emptied: what comes after the last read is seen by the look
    before the next request.
- There is one simulated controller: the arena firmware, built to run on the computer (the
  firmware repository's simulator; the repository's copy is in `sim/`). Nothing here changes
  it, and `sim_server.js` refuses an option that asks for other firmware or another board. A
  test that needs a reply the firmware does not give changes that reply on the line, in its
  own link (`SimLink` and `PatchLink` in the test file). That holds for what the simulator
  cannot do yet too: a crash record with a fault, a calibration that must be repeated, and the
  10-14 (its board id, and a feature list without the power input and the LED scan). Such a
  test shows how the script reads that reply. It does not show that such a controller works:
  the 10-14 of the tests is the 10-10 v2 firmware in everything else. Not yet tested on the
  firmware itself (LAB-399): a 10-14 build, a crash record after a fault, a stored calibration
  that must be repeated. A test that cannot run where the tests
  run is skipped with the reason, and the run lists it. The processor load is a setting of
  the simulator (`load`), not a measurement.
- A check that shows light runs its body through `_shown` (`checks.py`, section C). `_show` marks
  the display as the script's own before the command is sent, and the mark is cleared only when
  the controller says that no display runs. `Context.last_stop` sends Stop and the mode record that
  confirms it also after the link has failed (the other two last resorts do the same for the
  outputs and the mode). `_shown`
  also reads the up-time and the power input before and after: a restart or a supply fault
  fails the check and keeps every later check from showing anything. A new display check uses
  these and nothing else.
- A check that drives an output runs its body through `_driven` (`checks.py`, section E), and
  sends every command that drives with `drives_output=True`. `_driven` starts from the safe
  state (`_kit_safe`: all four ports inputs, Analog Out 0 V, each read back) and makes it again
  after the body. `Context.last_outputs_off` sends the same commands after the link has failed.
  A check that also shows light wraps the two: `_shown(ctx, cid, lambda: _driven(ctx, cid, body))`.
  A new check of the kit uses these and nothing else.
- One check is the exception, and there must be no second one: `check_dio_roles_end` ends with
  Digital IO 1 or 2 as an output when that was its role at the start. It runs after every
  check that drives, passes `_no_kit` with all three cables, runs only when no kit check failed
  (`state["kit_status"]`, kept by `run_checks`), starts from the safe state as it reads it (it
  does not make it), sends the role with `drives_output=True`, and clears `own_outputs` only
  after every port read back as expected (`_ports_not_as`, which judges each reading before the
  next request).
- A check that changes the mode or the refresh rate sends each such command with
  `changes_mode=True` (never sets `state["own_mode"]` itself) and runs through `_mode_owned`,
  outside `_shown`:
  `_mode_owned(ctx, cid, lambda: _shown(ctx, cid, body))`. Standard is then selected and read
  back after the display ended, on every way out. `Context.last_standard` sends the same after
  the link has failed. A mode that is not confirmed sets `state["mode_left"]`.
- The three last resorts (`last_stop`, `last_outputs_off`, `last_standard`) wait 3 s for each
  reply, not 10 s. An output that cannot be confirmed off is a fault of the run
  (`Context.fault`): nothing more is shown, driven or, on a real port, sent.
- The cabling check is the only place that learns how the kit is connected. A check that makes
  two ports outputs must name both cables in `_no_kit`, so it does not run when a line is
  missing or joined.
- The limits of the analog checks come from one arena (bench, 2026-12-30: an input that is not
  calibrated reads 151 mV + 1.046 x the output). An input that is not calibrated is judged
  against a line fitted to its own readings.
- The dark supply current is read `SETTLE_S` after the display before it ended. The mean reaches
  back `SUPPLY_WINDOW_MS`; without the wait the dark value held the light of the check before
  (bench, 2026-12-30). The simulated controller has that mean too, so the tests keep the wait.
- A new check is one entry in `checks.toml` and one function in `checks.py`.
- `SerialLink` first ran on a controller on 2026-12-30 (10-10 v2). The tests run it against a
  stand-in for pyserial.
- The shape of the arena is worked out once (`_shape` in `checks.py`) and kept in the run's
  state. A check that judges panels asks `_fitted` for the rows, and never the tester's answer
  or the controller's setting alone.
- A check that reads a file sends many block requests. It asks with `keep`, so the trace
  holds the header of each good reply and the report shows the run as one line.
- The simulated card holds the repository's demo patterns (`patterns/g6_2x10/patterns`) and the
  bring-up's test patterns (`sim_server.js`, options `patterns`, `testPatterns` and `card`).
- The command is a task of the repository's root `pixi.toml`, whose environment has Python,
  Node.js and pyserial. `pixi run bringup` in the `rig` folder passes on to it.
- The run plan is the `[plan]` table of `checks.toml`. The catalog is refused when a run takes
  longer than its limit (15 and 25 minutes), or when a kit uses a connector twice.
