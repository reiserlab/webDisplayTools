# G6 Studio: feature table (2026-12-21)

**Status: revision 12. The page is built (`g6_studio.html`), checked against a simulated controller, and
checked on the bench controller with the firmware of 2026-12-30 (modes and ranges) by an unattended hardware
pass: 111 checks passed, 0 failed (see "Bench runs of 2026-12-30"). What was checked and what was not is in
"Built and checked". Revision 3 was reviewed by Michael on 2026-12-21 (see "Review").**

Revision 12 closes the three points that were left open after the bench runs and need no hardware: the
window-table test can put a table back after a failed read or request (row 21), the hardware pass compares
the PWM period and the panel table at its end, and the script of the pass is in four files. It was built
and checked against the simulated controller. **Five hardware passes ran afterwards (2026-12-31, 0 failed
in each). Three changed no digital port (they read the roles and the direction only), one of them with
the window-table test on one panel. One drove Digital IO 1 and 2 through the loop cables, and one made
Digital IO 3 / 4 outputs with PWM. They show the ordinary path only; `--dio` and `--d34` still need
somebody at the arena, each on its own.** See "Revision 12".

Revision 11 is the hardware pass run on the bench (three runs), what it found, and a stricter guard on the
wire after a fourth and a fifth Codex review. One page fault was found and fixed: every Qwiic transfer wrote
a line to the log. **The changes after the fifth review (commit after `0456218`) are checked against the
simulated controller only:** the bench controller was no longer connected when they were ready. (That was
the state on 2026-12-30. On 2026-12-31 five passes ran on the bench, two of them with somebody at the
arena and requests to the digital ports: "Revision 12".)

Revision 10 follows the one-build-per-board firmware (`arena-10-10-v2` of `4e66698`, feature bits 18 and
19) and makes the hardware pass safe to run with nobody at the arena, with checks that measure (supply
current, the Analog Out tee, panel reply counts, frame counters). See "Bench build of 2026-12-30 and the
unattended hardware pass".

Revision 9 follows the firmware changes of 2026-12-30 (firmware branch `claude/fw-modes-range-54bd3d` at
`ff16816`): the page **shows the supply current as a mean over 35 ms**, never one 1 ms value; it reads the
Analog In calibration record and shows **"Analog In 2: calibrated, repeat the calibration"** when the record
has that mark; and a pattern rate that does not divide the refresh rate gets **a note, not a warning**. The
ten points and what the page does with each are in "Firmware changes of 2026-12-30".

Revision 8 follows section 10 of the wire contract (feature bit 17, asked for by Michael on 2026-12-21:
"controller should skip the uneccessary frames"): with the bit, **the controller plays a pattern with more
rows than it drives** and leaves out the other rows, also in a protocol run; the page keeps its warning.
Without the bit the page sends the driven rows from the browser, as in revision 7.

Revision 7 has Michael's answers of 2026-12-21, late evening: the page **reads the rows the controller
drives** (row 2), **a pattern with more panel rows than that is not refused** (row 12: the page sends the
driven rows itself, with a prominent warning), and ranges 5 and 6 **keep the names 1/32 and 1/64 with an
asterisk** when the panels are triggered (row 8).

Revision 6 has Michael's two decisions of 2026-12-21, evening: **two modes only** (Standard and 2P imaging;
Dim and High brightness are gone, the range is the one way to dim), and **Stop keeps Analog Out at 0 V**. It
also has the first hardware pass.

Revision 5 follows section 9 of the wire contract (changes after the firmware review): the board id is read
from the mode record (row 2), the 1 kHz record is read without falling behind (row 17), and the simulated
controller refuses a refresh rate of 0. No row was added or removed.

Revision 2 (same day) folds in the firmware session's wire contract
(`controller-modes-range-contract-2026-12-21.md`): the command numbers and feature bits are filled in, row 25
is new, and the open points are updated. Rows 1 to 24 keep their numbers. Revision 3 has Michael's review.

G6 Studio (`g6_studio.html`) is a new page with thin page code on the shared `js/` modules. This table is
the specification of the page and the seed of the later feature map. It was built from two lists: the
controller's command list (`src/commands.h` on the firmware branch `feat/panel-trig-identity`, 54cf220, plus
the contract) and the current Studio Console (11 tools, 129 buttons, 42 inputs, 18 selects).

Console principle (Michael, 2026-12-21): a user can exercise every output and see every input by hand.
Not on the page: calibration, recorded experiments, panel firmware update.

## How to read the table

- **Proof level:** `N` = no hardware (Node test or the page on a fake link); `A` = on an arena, read back by
  the page, no person needed; `P` = a person at the bench (eye, meter or scope).
- **State today:**
  - `ready`: the shared modules on this branch already have the encoders and decoders.
  - `wire`: the firmware on its base branch has the command, the web side has no encoder yet.
  - `contract (bit N)`: defined in the wire contract and advertised by bit N of the `0xC2` feature list; the
    firmware code is in progress and has not run on hardware.
  - New encoders and decoders go into a new module for this page (`js/g6-studio-wire.js`), not into
    `js/arena-wire-g6.js`.
- **Gate:** the page sends a command only when its feature bit is set (older firmware draws an error glyph
  for an unknown command). A control whose bit is clear is disabled and says why.

## The table

| # | Feature | How a user reaches it in G6 Studio | What proves it works | Controller commands | State today |
|---|---|---|---|---|---|
| 1 | Connect and disconnect | **Connect** in the top bar. A notice shows while the controller starts up; every control is off and the Connect button reads Cancel. | `A`: the status line fills in. A controller that is not ready gives one message and no connection. `N`: the session's boot-gate tests. | `0xC2`, `0xD1`, `0xCB` | ready |
| 2 | Status line: board, controller firmware, panel count | Always visible in the top bar after Connect. Read only. The board chip names the rows of the firmware build and, when fewer, the rows the controller drives ("4 rows, 2 driven"); the panel count is of the driven rows. When no panel answers in a whole row, the log and the panel chip's tooltip say so and name the row setting that would fit. | `A`: firmware commit and date equal the flashed build; panel count equals the panels fitted. `P`: remove one panel, reconnect, the count drops by one. | `0xCB`, `0xC2`, `0xD1`, `0xD2` (rows driven, when the version record says the firmware has the setting); board: byte 15 of the `0x1E` record | ready; the board id is contract (bit 15). It is the board the firmware was built for, not a reading of the hardware. `A`: the board named equals the board on the bench. |
| 3 | Status line: mode | Same line. Shows the mode name, or `custom` in amber, with the refresh rate in force. | `A`: equals the mode last selected; `custom` after another tool changes the panel display mode or the refresh rate. | `0x1E` | contract (bit 15) |
| 4 | Supply power and current | Status line: supply current. Inputs and outputs: one row with mA, the USB-C contract (volts, amps) and power-good, and the current in the strip chart of row 17. The value, the chart and the status line show the mean of the 1 ms samples over 35 ms (a single sample depends on where in the frame it was taken); the row says which value it is, and falls back to the status record's filtered reading when no samples arrive. | `P`: all-on at range 0 raises the current, all-off lowers it; the value agrees with a USB-C meter within its stated accuracy (the reading is not calibrated). | `0x9B`; `0x97` for the 1 kHz record | wire, gate bit 16; `0x97` is contract (bit 15) |
| 5 | Controller load | Status line: busy share in percent, once per second, also during a run. | `A`: low when stopped, higher while a pattern plays. `N`: `tests/test-studio-load.js`. | `0xCA` | ready |
| 6 | Stop | One red **Stop** in the top bar, always enabled while connected. Ends a run, a played pattern and a test frame, and turns every output off. | `P`: panels dark; Analog Out 0 V, Digital IO low, PWM off on a meter or scope. `A`: every output row reads back off. | `0x30` | ready for the display; outputs off is contract (bit 14) |
| 7 | Mode picker | **Display → Mode**: Standard or 2P imaging (the panels wait for the microscope's trigger). The page darkens the display (All off; outputs stay) before it changes the mode. It checks the record the controller returns against its own table (panel display mode, refresh rate, dark on error) and starts no display when they differ, or when the record is not version 2. | `A`: read-back equals the choice. `P`: in 2P imaging the panels light only on the trigger (scope on the trigger line and a photodiode). | `0x1D`, `0x1E` (record version 2) | contract (bit 15) |
| 8 | Brightness range | **Display → Range**: 0 to 6 (0 = full, each step half). One control; all-on, the test frame and a played pattern all use it. The largest value comes from the controller. With triggered panels (2P imaging) ranges 5 and 6 read "1/32*" and "1/64*"; the note beside the control is the legend (not exact halvings there, use 0 to 4 when the light level matters; a measured limit of the default Triggered table). | `P`: each step halves the light (photodiode) and the supply current falls. `A`: the all-on range read back equals the control. `N`: the range encoding tests. | `[02 FF range]`; last byte of each `0x32` block; `0x08` param 11 (range + 1) | contract (bit 14) |
| 9 | All on, all off | **Display → All on** and **All off**. All-on is sent in the selected mode at the current range. All off blanks the panels and leaves the outputs as they are (Stop is row 6). | `P`: every LED lit, then dark. `A`: supply current rises and falls. | `0xFF`, `0x00` | ready; mode and range as rows 7 and 8 |
| 10 | Test frame | **Display → Test frame**: pick one of a few built-in frames (panel numbers, checkerboard, gray steps, one color bank, one panel), then **Show**. | `P`: the frame on the arena matches the preview on the page, with panel numbers in the right places. `N`: `tests/test-studio-stream-geometry.js`. | `0x32` | ready |
| 11 | Patterns on the SD card: list and preview | **Display → Patterns**: the list of the card's patterns with frame count and size; click one for a preview. An old file that stores a duty is marked. Read only. | `A`: the list equals the card's manifest; a preview is drawn from the bytes read. `N`: `tests/test-pattern-block-read.js`. | `0x80`, `0x82`, `0x88`, `0x8C` (through `session.readPatternFile`) | ready; the old-file mark is contract (bit 14) |
| 12 | Play a pattern | Select a pattern, set frames per second, **Play**; or **Show frame** to hold one frame, then the slider or the two arrow buttons step it. **A pattern with more panel rows than the controller drives** (same columns) is not refused: a warning block names both sizes and the rows that reach the arena, and the preview dims the others. Firmware with feature bit 17 plays it and leaves out the other rows. On firmware without the bit, Play, Show frame and the slider send panel rows 1 to N of each frame from the browser as streamed frames; the frame timing is then the browser's. A pattern of any other size gets the same kind of warning; the controller refuses it. | `P`: the pattern moves at the set rate; a step moves one frame. `A`: frame position read-back follows. | `0x08`, `0x70`, `0x72`; a larger pattern without feature bit 17: `0x32` | ready; range as row 8. A larger pattern: contract (bit 17); without the bit it needs the file on the page (read for the preview, up to 1 MiB) |
| 13 | Analog Out | **Inputs and outputs → Analog Out**: a voltage field and **Set**. The row shows the level the controller confirms. | `P`: meter on the BNC. `A`: read-back equals the value set; with a cable to Analog In 1, that row follows. | `0xA0`, `0xA1` | ready |
| 14 | Digital IO 1 and 2 | One row each: live level; a choice of Input, Output or Frame start; **Low** and **High** when it is an output. | `P`: scope or meter on the BNC; Frame start rises at the first send of a frame and falls after the last. `A`: the level read-back follows Low and High; an input row follows a driven signal. | `0xAA`, `0xAC`, `0xAD` | ready |
| 15 | Digital IO 3 and 4 | One row each, one direction choice for the pair (a confirmation before they become outputs); live level; **Low** and **High** as outputs. (An edge count for inputs is not built: edges reach the host only through telemetry.) | `P`: as row 14. `A`: level read-back; edges counted when a signal is applied. | `0xAE`, `0xAF`, `0xAA` | ready |
| 16 | PWM on Digital IO 3 and 4 | One row, as outputs: a port choice, duty in percent, one frequency for both ports, **Set** and **Off**. | `P`: scope shows the duty and the period. `A`: read-back equals the values set; the page shows when the controller dropped a duty. | `0x92`, `0x93` | ready |
| 17 | Analog In 1 and 2 | One row each: live voltage; one strip chart of the last seconds at 1 kHz for both inputs and the supply current; a mark when a channel is not calibrated or at the end of its range, and "Analog In 2: calibrated, repeat the calibration" when the calibration record says its points were taken on the other converter. | `P`: a known voltage on the BNC reads correctly. `A`: with a cable from Analog Out, the reading follows the level set; no samples lost in the record. | `0x97`, read 50 times a second and again at once while a reply is full (26 samples); `0xA4` at 10 per second on firmware without bit 15; `0xA7` once per connection (capability `ai_cal`) | `0xA4` ready; `0x97` contract (bit 15) |
| 18 | Qwiic sensors | **Inputs and outputs**, below the connectors: **Scan** finds the sensors on the jack; one line per sensor with its live values, read twice a second, and a strip chart of one chosen value. Read only; an output device on the jack is listed, not driven. | `A`: the sensors fitted are found and give plausible values that change when the sensor is touched or tilted. `N`: `tests/test-qwiic-drivers.js`. | `0xB0`, `0xB1` | ready (bit 1; the 10-10 v2 and the 10-14 both have the jack) |
| 19 | Panels summary | **Panels**: one cell per panel, laid out like the arena: present, chip id and label, panel firmware, temperature, bad replies. **Read panels** refreshes it (the display stops first). | `A`: every fitted panel has a cell with a chip id; an empty position is marked. `P`: a warmed panel reads warmer. | `0xD0` action 2, `0xD1`, `0xDE`, `0xD8`, `0xD4` | wire for `0xDE` and `0xD0` action 2 (bit 11); rest ready |
| 20 | Same on every panel | Below the grid, a verdict and one line each: firmware, standard window table, Triggered table, trigger edge and configuration checksum are the same on all panels, or which panels differ. | `A`: "all the same" on a uniform arena. `P`: on the mixed bench arena (v0.4 and v0.5) the line names the panels that differ. `N`: a test of the comparison. | `0xDE` | wire (bit 11) |
| 21 | Window-table test | **Panels → Window test**: choose panels, enter four on-times in ns, **Apply for this session**, look at a test frame, **Revert**. Nothing is stored on a panel. A panel whose table cannot be read first is left out. The tables read before Apply are kept until Revert has put them back, also across Disconnect and Connect; while it is not known which table a panel runs, the display buttons are refused (revision 12). | `A`: the active table read back equals the entry; after Revert the active table equals the one read before Apply (the table the panel ran then, which need not be the stored one). `P`: each bank's light follows its on-time. | `0xDC`, `0xDD` action 0 | wire (bit 10) |
| 22 | Open a protocol and run it | **Run → Open** a protocol file, then **Run**. The page lists the patterns the protocol needs and refuses to run when one is not on the card, or while the mode reads `custom`. It shows the step number and the time left. The run uses the selected mode; it is not recorded. | `P`: the trials appear in order on the arena. `A`: the log has one line per trial; after the last trial the display is stopped. | `0x08`, `0x70`, `0x30` and the output commands above, through `session.runSequence` | ready; mode and range as rows 7 and 8 |
| 23 | Pattern rate above the mode's refresh | Checked when a protocol is opened and when a pattern is played: a warning beside the item (the controller skips frames, it does not refuse). A rate at or below the refresh rate that does not divide it gets a note with the two frame intervals (133 per second at 400: 7.5 ms and 10 ms, by design). | `N`: a test of the check. `A`: the log has the event. | `0x1E` (refresh in force) | contract (bit 15) |
| 24 | Log | Always visible at the bottom: every command with its result, the controller's own error text, warnings. **Save log** writes a local file. | `A`: a refused command shows the controller's reason. `P`: the saved file opens and holds the session. | none | ready |
| 25 | Frame timing | Status line, while a display runs: late and skipped sends since the display started, and the time one frame took to send. A click clears the counts. | `A`: zero late and skipped sends in each mode with 20 panels; the frame send time fits the frame period. `P`: agrees with the frame-start output on a scope. | `0x95`, `0x94` | contract (bit 15) |

## Not on the page

| Left out | Where it goes |
|---|---|
| Calibration of Analog In | the bring-up script |
| Recorded runs, rig bridge, closed loop with FicTrac, GitHub save | Arena Studio for now; later stages of G6 Studio |
| Panel firmware update | a bench utility or a later stage (plan decision 39) |
| Storing a window table, a Triggered table or the trigger edge; the panel label (`0xDD` actions 1 and 2, `0xDF`, `0xD9`) | the bring-up script |
| Loading, deleting and formatting patterns on the SD card (`0x85`, `0x86`, `0x8F`) | stage 2 |
| Panel display mode, refresh rate, SPI clock, active rows, telemetry switch, raw hex, controller reset | off the page; the mode owns the first two |
| USB-C power requests (`0x9A`) | off the page; the row only reads |
| Closed loop from Analog In (Mode 4), Analog Out waveform (`0xA2`), frames from PSRAM (`0x3A`) | later; no control today either |
| Rig picker, safe mode, the five locks, replay, scope, post-mortem, themes | not in the prototype |

## Look

Marisa Dreher's shared visual system (2026-11-11 handoff): dark charcoal surfaces, mint accent, IBM Plex Mono
for text and JetBrains Mono for headings, her header and tab treatment. Her Console design was never
delivered, so the layout of this page is new. The colors sit in one token block that uses Arena Studio's
token names (`--bg`, `--surface`, `--border`, `--text`, `--dim`, `--accent`); none of her generated
breakpoints or spacers are copied. The look does not hold up the function.

## Size (counted on the built page)

| | Arena Studio Console | G6 Studio |
|---|---|---|
| Controls (buttons, inputs, selects) | 189 | 52: 30 buttons, 11 selects, 11 inputs. Also a file chooser, one clickable status chip, and one cell per panel made after Read panels. |
| Controller commands the page can send | 119 | 41 opcodes (42 on Windows and Linux, where the session reads a pattern file as a stream) |

The 41: `0x00 0x08 0x1D 0x1E 0x30 0x32 0x70 0x72 0x80 0x82 0x88 0x8C 0x92 0x93 0x94 0x95 0x97 0x9B 0xA0 0xA1
0xA4 0xA7 0xAA 0xAC 0xAD 0xAE 0xAF 0xB0 0xB1 0xC2 0xCA 0xCB 0xD0 0xD1 0xD2 0xD4 0xD8 0xDC 0xDD 0xDE 0xFF`
(`0xA7` is new in revision 9; `0xD2`, read since revision 7, was missing from this list). Of these,
`0x30` goes out through `session.stop()`, `0x8C` through `session.readPatternFile()` and `0xB0` / `0xB1`
through `js/qwiic-drivers.js`. A protocol run sends only commands of this list (`trialParams`, `allOn`,
`allOff`, `stopDisplay`, `setPositionX`, `setAnalogOut`, `setDigitalOut`, `ledDrive`). `0xDD` is sent with
action 0 only; `0xD0` with action 2 only.

## Built and checked (2026-12-21)

Files: `g6_studio.html`; `js/g6-studio-wire.js` (the encoders and decoders the contract adds),
`js/g6-studio-core.js` (the page's logic, no DOM), `js/g6-studio-sim.js` (a simulated 2 x 10 controller,
loaded only with `?sim=1`, which replaces `navigator.serial` with a fake port). No shared module was changed.

| Check | Result |
|---|---|
| `tests/test-g6-studio.js` (Node, in `pixi run test`): request bytes against the contract, every decoder, the page logic, the simulator's replies decoded by the real decoders, the page's wiring | 497 checks pass |
| `scripts/studio-smoke/g6_studio_smoke.py` (headless Chrome, `g6_studio.html?sim=1`): every row of the table through the real session, link and runner, with the result read from the simulated controller's state; layout at 760, 1024, 1440 and 1920 px; tooltips; console errors; no command the simulated controller does not know; the window-table test with reads and requests that fail, are refused, get no answer or get a late one | 182 checks pass |
| `tests/test-g6-studio-hw-bridge.py` (Python, in `pixi run test`): the serial bridge of the hardware pass with a fake device. Its guard, on requests built by the page's own encoders in Node: reads only until the pass is armed; the range floor for all on, a pattern and each panel block of a streamed frame; the requests that are never forwarded; a sweep over all 256 commands against the allow list; a frame position only inside an accepted held pattern; digital outputs only while granted; Qwiic only on request; arming and output grants only on replies the bridge read itself; a refused request ends the trial. The end of a pass against a fake controller with a mode record: Stop first, Stop again while the record says "running" and nothing put back then, a dead terminal, a terminal that blocks, a lost device, a write error. The watchdog thread (time limit, and an event loop that gives no sign of life). No page write after the script took the port, the acknowledgment as a reply frame, the token of the run. What the end of the pass puts back (PWM period, direction of Digital IO 3 / 4, the panel table). The script starts as a program; every name in its four files is defined or imported | 501 checks pass |
| `pixi run test` | 87 of 87 files pass |

### Hardware pass, 2026-12-21 (arena_10-10 v2 on the bench)

Michael allowed the check once the arena was free. `scripts/studio-smoke/g6_studio_hw.py` ran the page in
headless Chrome against the controller through a local serial bridge (the script owns the port; the page's
session, boot gate, link and runner are the real ones). Last pass: 27 checks passed, 0 failed, 5 skipped;
999 requests, none refused. Report, screenshots and the wire trace are in the notes folder
(`g6-studio-hw-10-10-2026-12-21/`).

The arena as found: controller firmware `8b1ef693` (a modified build of `feat/panel-trig-identity`, built for
4 x 10 panels, 20 fitted), **without** feature bits 14, 15 and 16; panels on test images that read the last
byte of a display block as a range, so every display of this pass was dark by design. Nobody looked at the
arena.

| Row | Result on the arena |
|---|---|
| 1, 2, 3, 5 | Connect in 0.2 s; firmware commit, date, branch and the modified mark; "20 of 40 panels"; "board not reported" and "mode not on this firmware", as the gates say; controller load. |
| 6 | Stop is acknowledged by the controller; Analog Out reads 0 mV after it. This firmware has no read-back of the display state. |
| 7, 8, 4, 25 | Not on this firmware: the controls are off with the reason, and nothing was sent. |
| 9 | All off accepted. **All on was not sent:** the firmware picks the brightness byte, the build is modified, and the supply is limited to 5 A. |
| 10 | Three streamed test frames accepted (40 panel blocks). |
| 11, 12 | 18 files listed; a 4 x 10 file read as a stream in 0.3 s and drawn; Play, hold and one step accepted; the position read back (`0x72`) equals the frame sent. |
| 13 | Analog Out 1500 mV reads back 1499 mV (the converter's step); put back to 0 mV. |
| 14 | Digital IO 1: Output, HIGH and LOW read back. Digital IO 2 was not driven (an instrument is wired to it). |
| 15, 16 | Not driven. |
| 17 | Analog In at 10 readings a second (no 1 kHz record on this firmware); both inputs marked not calibrated. |
| 18 | An AS7343 light sensor found on the Qwiic jack and read twice a second. |
| 19, 20 | Read panels in 1.8 s: 20 present, firmware, window tables, Triggered tables, trigger edge, checksum and temperature per panel; "not the same on every panel", which is right for this arena (two panel firmware images). |
| 21 | Not run: the session that uses this arena asked that the session-only table command not be sent. |
| 22 | A two-trial protocol ran through the runner and finished; a trial the controller refuses is in the log with the controller's reason. |
| 24 | Disconnect, and Connect again without a reload. |

Found on the arena and fixed: a file was called "an old file" on firmware that has no ranges; a Qwiic value
showed its unit twice; a refused trial in a run did not show the controller's reason.

Found and not changed:

- **Active panel rows.** On a 4-row build with 2 rows fitted the page counted 40 positions and drew 4 rows.
  Changed in revision 7: the page reads the rows the controller drives (`0xD2`) and says when a whole row
  does not answer. The controller of that arena was set to drive all 4 rows, so the count of 40 was the
  controller's own; the page does not change the setting (Arena Studio does).
- **A pattern built for another display size.** Changed in revision 7 for a pattern with more rows (row 12).
  A pattern with fewer rows or other columns (2 x 10 on this 4 x 10 build) is still refused by the
  controller ("load failed"); the page now warns before Play.
- **Several files with one name** (`conftest.pat`, `X001_conftest.pat` ...): a protocol cannot name them (the
  page refuses, by design); `pattern_ID` with a name the card does not have works.

Not checked:

- **Everything the new firmware adds** (range, modes, board id, frame-timing counts, 1 kHz samples, supply
  power: contract sections 2 to 7) has still not run on a controller. The simulator was written from the
  same contract as the page, so it cannot show a misreading of the contract.
- **What the arena shows.** Every `P` proof in the table is still open: the arena was dark and nobody looked.
- **Chrome's own Web Serial path.** The hardware pass uses a serial bridge, because a headless browser cannot
  answer the port chooser. Reading a pattern file in blocks (`0x8C`) did not run either: this firmware does
  not have it.
- **All on, Digital IO 2 to 4, PWM and the window-table test** on hardware.
- **Pattern preview on Windows and Linux**, where the session reads the file as a stream (the simulator
  answers block reads only).
- **A larger pattern on an arena** (revisions 7 and 8): both paths are checked against the simulated
  controller only. The firmware with feature bit 17 (firmware commit 95c4eb3) is not flashed on a
  controller. For the browser path, the rate a real link reaches is open (20 of 20 frames a second on the
  simulated controller).
- **A run with a larger pattern.** A protocol run has the controller play the pattern from the card. With
  feature bit 17 the controller plays the driven rows; the page names the pattern and the rows when the
  protocol is opened and again at Run. Without the bit the controller refuses it in a run, and the page
  says that before the run; it does not block the run.
- **Run records.** The firmware session asks that a recorded run stores the file's rows (`0x88`) and the
  driven rows (`0xD2`): the controller's telemetry only says that rows were left out. This page does not
  record runs; it writes both numbers to its log at Run. The final page must put them in the run metadata.
- **The frame number a held pattern shows** (`0x70`): the page sends the slider's 0-based value.
- **The Browser pane** of the desktop app: its server could not start (a macOS folder-access prompt), so the
  browser check ran in headless Chrome.

- **The trigger edge of a panel** (`0xDE` page 1): the page reads offset 2 (active flags) and offset 11
  (stored flags) of the 20-byte page. The firmware session confirms this reading (the controller's reply has
  one status byte in front, which gives the contract's [3] and [12]). On the arena all 20 panels read
  "falling"; whether that is the edge these panels are set to is not confirmed.
- **The 1 kHz record in a real browser tab under load.** The reader was checked against the simulated
  controller: 50 reads a second lose nothing, and a stall is made up in one read. How many reads a second
  Chrome and the link reach on a real controller is not measured.
- **The simulated controller only copies the contract's rules** for the changes of section 9 (board id 2,
  refresh rate 0 refused). It does not model the frame in flight of a replaced display or the playback
  clock that starts at the first frame; the page has no code that depends on either.

- **The firmware changes of 2026-12-30** have not run with this page on a controller: the calibration
  mark, the supply current that depends on the frame phase and the uneven frame intervals are simulated from
  the firmware session's description.

## Firmware changes of 2026-12-30

From the planning session's message of 2026-12-30 (firmware `ff16816`, on the bench board, not pushed).
"Simulated" means: checked against `js/g6-studio-sim.js` only, never on a controller.

| # | Firmware change | Page |
|---|---|---|
| 1 | FRAME records: `flags` bit 2 = the frame was read from the card ahead of time | No change. The page reads no telemetry records. |
| 2 | `sd_reads` can be one higher than the frames shown; `sd_slow` can come with a short read time | No change. The page shows the controller's busy share and its peak from `0xCA`, not the read count. |
| 3 | The frame-number output on Analog Out leads the frame by a fixed time (changed again in firmware `44e694d`, 2026-12-30; the value is in the wire contract) | No change. The number is in no page file and no test (a unit check looks for both values and for the word). |
| 4 | `0xA7` flags bit 6: the Analog In 2 points were taken on the other converter | **Changed.** The page reads `0xA7` once per connection, behind the capability `ai_cal`, after the other connect-time reads. With the bit set and the input calibrated, the Analog In note reads "Analog In 2: calibrated, repeat the calibration" (amber) and the log says so at Connect. A record that is refused or is not version 2 gives "its calibration record could not be read" and a log line that the mark is not known; firmware without the capability gets no request. Simulated (`?sim=1&cal=64`, `cal=none`, `cal=refused`, `cal=v3`). |
| 5 | A single 1 ms supply-current value depends on the frame phase | **Changed.** The value, the strip chart and the status line show the mean of the measured values among the last 35 samples of `0x97` (35 ms: whole cycles of the 7 ms conversion pattern and of the 5 ms in which 1 ms samples and a 2.5 ms refresh repeat; at another refresh rate it is still 7 ms or more, not whole cycles). The window is of time: a held sample takes its millisecond and counts as no measurement, so a long hold (a bench build's LED scan) ends the mean. No mean with fewer than 7 measured values, after lost samples or a controller restart (the mean starts again at the gap, also at a gap inside one read), or when the newest sample is more than 0.5 s old (no sample came, or the page is behind the controller by that much). Then, and on firmware without `0x97`, the page shows the current of the `0x9B` status record and names it: the controller's filtered reading, one every 100 ms. The window form of `0x9B` is not used: its sum is in ADC counts, the page has no constant for mA, and a read empties the window for other readers. Weight: one per millisecond, not one per conversion as the controller's window. The chart shows the mean, so a change shorter than 35 ms is flattened. Simulated: the simulated supply changes by 30 % of the LED current from one millisecond to the next while a display is on, and its status record is filtered as in the firmware. |
| 6 | A frame rate that does not divide the refresh rate has long intervals by design | **Changed.** A note (not a warning) at Play and in the protocol check names the two intervals; one note per rate with its conditions; none for a pattern of one frame (at Play; in a protocol once the page has read the pattern's header) or for frames the browser sends. The note says "expected": late and skipped sends are counted apart. The frame-timing chip counts late and skipped sends of the refresh, not pattern intervals: no change there. The interval rule (the whole refresh periods below and above refresh / rate) is the page's reading of the one example given. |
| 7 | In the first 12 s after a controller start one reply can take more than a second | No change. The page connects through the session's boot gate, which waits for the end of the panel scan (feature bit 12) with no short timeout; the page's own requests start after it. |
| 8 | A trial's end time and per-trial range end with the trial | No change. Play sends a trial without a duration, the shared runner sends duration 0 and times the trial on the host, and the page had no workaround for the old behavior. The simulated controller has no timed trial. |
| 9 | The 20 pattern files on the bench card are in the old format; number 21 is the only new one | No change. The page marks an old file in the list, always names a range when it plays a pattern (an old duty file plays only then), and warns when a file is for another display size. Not run against that card. |
| 10 | An opcode the build lacks puts the error glyph on the panels and ends a display; `0xC2` ends a running LED scan on a bench build | No page change. Every command is behind its gate; the browser check now fails when the simulated controller receives an opcode it does not know (0 in every pass). **`0xC2` is sent at Connect** (once by the session's boot gate, once by the page) **and, on macOS, once more at the first pattern read of a connection** (`session.usesBlockReads()` in the shared `js/arena-session.js` asks for the feature list itself; the simulator forces block reads and does not show this). So connecting this page, or its first pattern preview on a Mac, ends an LED scan that runs on a bench build. Removing the two later requests needs a change in the shared session (reuse the feature list of the boot gate): not done here. |

Firmware `44e694d` (2026-12-30, later the same day; values from the wire contract, not flashed with this
page): **the all-on range after a controller start is 2 (a quarter of full), not 0.** No page change: the
page takes its Range control from the mode record at Connect (so it now starts at 2 on a freshly started
controller) and always names the range it sends (`[02 FF range]`); full brightness is Range 0. The
simulated controller starts at range 2. The other changes of that commit (conversion budget, zero block in
flash) have no wire change.

Found by the Codex review of this change and fixed in the page's own code:

- **Stop while Run was still reading the patterns did not cancel the run** (in the page since the first
  build): the trial went out after the STOP. Run and Play now note the session's stop and connection counts
  at the click and ask again right before the display request; a stopped display means "not started".
  Checked in the browser against the simulated controller with slow pattern reads.
- `Core.drainSamples`: a later read that failed dropped the samples already taken in that pass; they are now
  kept and the failure is reported with them. It also names where samples are missing inside one pass, a
  controller restart (also when its first reply is empty), and how far behind the controller the read ended.
- The page's three own modules are loaded with one cache token (`?v=`): the page and the modules are one
  set, and a cached older module would stop the page before Connect and Stop are wired.

Known and not changed:

- The strip charts mark lost samples with one empty point, whatever time was lost, and label their span
  from the number of points.
- The supply value without samples is the status record's last reading; when the status reads fail it stays
  on the page (the row says "current reading is old" only when the controller says so).
- The simulated controller computes every sample from its present state: a sample read again after the
  display changed has another value, and its status current follows a change at once in tests that step the
  clock. It cannot check transitions or the age of a measurement; those are unit-tested on the page logic
  with made-up replies.
- The mean gives each millisecond one weight; the controller's own window gives each conversion one weight
  (one millisecond in seven has two). Not compared with recorded samples or a meter.

Outside this page (shared modules, not changed here): Arena Studio's trial-quality verdicts and telemetry
readers (`js/trial-quality.js`, `js/arena-telemetry.js`, `scripts/telemetry-report.py`, `scripts/wedge-scan.py`) use `sd_load_us`,
FRAME flags and `sd_reads`; points 1 and 2 may need a change there.

Contract changes after the firmware review (section 9), and what the page does with each:

| Change | Page |
|---|---|
| Board id in the `0x1E` record, byte 15 | Shown in the status line. 0, or firmware without bit 15: "board not reported". A number the page does not know: "board N". The "(inferred)" text is gone. |
| `0x16` refuses rate 0 | The page never sends `0x16` (it selects a mode with `0x1D`). The simulated controller refuses 0 and a rate that does not fit the metronome. |
| `0x97`: 40 reads a second only just keep up | 50 reads a second (the shared poller's fastest tick), and each read asks again at once while a reply is full. |
| A replaced display finishes its frame in flight; playback takes its clock from the first frame | No page change. |
| Supply power, bit 16 | Unchanged. |
| Evening of 2026-12-21: two modes, values 0 (Standard) and 1 (2P imaging); `0x1E` record version 2 | The mode values are in one table (`MODES` in `js/g6-studio-wire.js`). A version 1 record is read for its other fields, its mode values get no name, the picker is off and no display is started. |
| Stop sets Analog Out to 0 V, by decision | No page change. |
| Section 10, feature bit 17: `0x08` plays a pattern with the build's columns and the driven rows or more; fewer rows or other columns stay refused, with both sizes in the text | Gate `largerPattern` (`js/g6-studio-wire.js`, `FEATURE.LARGER_PATTERN`): with it the page lets the controller play a larger pattern; without it the page sends the rows itself. The warning stays in both cases. |
| Ranges 5 and 6 in 2P imaging are not exact halvings (measured: range 6 is about 1/24 to 1/35 of range 0; `panel-triggered-range-limit-2026-12-21.md`) | Ranges 5 and 6 read "1/32*" and "1/64*" there (Michael, 2026-12-21: keep the names, add an asterisk); the note beside the range control is the legend and recommends 0 to 4. The page goes by the panel display mode the controller reports, so a `custom` mode with triggered panels reads the same. The page does not read the Triggered table, so it cannot tell when a rig has set a longer one. |

## Bench build of 2026-12-30 and the unattended hardware pass

Firmware: one build per board from commits `1fc197b` and `4e66698`. The bench board (10-10 v2) runs
`arena-10-10-v2`: feature list `0x000FFFFF`, bit 18 = LED scan (`0xDB` / `0xDA`), bit 19 = raw panel message
(`0xD7`). Source: the wire contract, section 11, and the firmware session's hand-over note.

What changed in the page:

| Point | Page |
|---|---|
| Build name | The controller does not send it. The page names the build from the board id and bits 18 and 19 (`arena-10-10-v2`: board 2 with both bits; `arena-10-14`: board 3 with bit 19 only) in the log at Connect and in the board's tooltip. Other firmware: no name. |
| Bits 18 and 19 | Named in the feature gates. **The page has no control for either and sends neither command.** The simulated controller sets both bits and does not answer the commands, so the browser check fails if the page ever sends one. Connecting the page still ends an LED scan another tool runs (its first request is `0xC2`; see point 10 above). |
| Positions without a panel (the bench: 4 rows driven, 2 fitted) | Already there since revision 7: "20 of 40 panels" in amber and "No panel answers in row 3 and 4, and the controller drives 4 rows …". New: after Read panels a line for the **panel reply counts**: bad replies of panels that are present are a warning; a count on a position without a panel is named apart and is not a warning; with the controller's reply check switched off, or with no reply checked yet, the line says that and not "no bad reply". (The controller does not count a position its panel list has as empty: those replies go to its `absent` count. The simulated controller counts the same way.) |
| The slow first 12 s after a start | No page change. The session's boot gate holds every request until the controller reports its panel scan done; the page's own reads start after that. The hardware pass waits until the controller has been up for 15 s. |

The hardware pass (`scripts/studio-smoke/g6_studio_hw.py`), for a run with nobody at the arena:

- **The page is not trusted with the arena.** The page is what the pass tests, so the script's serial
  bridge reads every request of the page on the wire **before** it reaches the controller, against an
  **allow list**: a request goes through only when its command, its length and its arguments are ones this
  pass uses. Everything else is held back, whatever it is (an SD write or delete, panel programming, a stored
  setting, a reset, a calibration write, the LED scan, the raw panel message, a command the script does not
  know). The first request that is held back closes the page's way to the controller for good and ends the
  pass. Only the page of this run reaches the bridge (its origin and a token in the address). The layouts
  the guard reads were compared with the firmware source (`CommandProcessor.cpp`).
- **Reads only, until the controller is known to be stopped.** Until the controller's mode record, read at
  that moment, says that no display is running, the guard lets only reads through ("not armed"). Firmware
  without that record, other firmware than `--expect-sha` / `--expect-build` name, a display that already
  runs and a custom mode end the pass there: it has only read, and it sends **no Stop**. The pass changes
  nothing on such a controller. (Connecting itself is not nothing on a bench build: the first request,
  `0xC2`, ends an LED scan another tool runs. See point 10 above.) A controller found with Digital IO 1 / 2
  and 3 / 4 both as outputs is turned away from too.
- **What the controller said is read by the script, not taken from the page** (after the fifth review). The
  guard arms only on a mode record that the bridge itself read on the wire in the last 3 s and that says
  "no display is running"; a record that said "running" at any time before (a display that ended by itself
  during Connect), the session's start-up result `display_active`, or replies that did not read as frames
  keep the pass from arming. A digital output is granted only on the controller's own reply about the other
  side of the cable, read the same way. Pattern files are read in blocks (`0x8C`) on every host; a raw file
  stream (`0x84`) is held back, because its answer is not reply frames.
- **After that:** Stop, All off, all on / a pattern / a streamed frame with a range named in the request and
  no brighter than `--range` (each panel block of a streamed frame is read), the two modes, the panel
  identity read, and what was asked for. On firmware without ranges no display request goes through at
  all. **A frame position** goes through only inside a held pattern of this pass that the controller
  accepted (the guard reads the replies): after All off, Stop, all on or a streamed frame the firmware
  shows a frame of the still-open pattern at the byte stored in its file, which this pass did not name. A
  request the controller refuses ends the trial too (it shows the error on the arena). The simulated
  controller does the same since this revision.
- **Light:** every display is at `--range` (default 3) or dimmer; the script refuses a range brighter than 2.
  **On firmware without ranges the pass shows nothing.** The report names the brightest range that reached
  the controller, counted on the wire.
- **A known start:** `--expect-sha` and `--expect-build` (the exact build name from the board id and the
  feature bits) end the pass before any display on other firmware. So do a display that is already running
  at Connect and a custom mode. Until that point the pass has only read, and it then sends **no Stop**: a
  controller it turns away from gets no request from it that is not a read. A controller found in 2P imaging
  is set to Standard for the light checks and back at the end.
- **Stop:** once the pass has changed anything it ends with the script's own Stop (`0x30`): at the end,
  after a failure, after `--max-seconds` (900) and on SIGINT / SIGTERM. The script first takes the port from
  the page: from then on nothing the page writes reaches the controller (a request on its way is dropped
  and counted), and a new connection of the page is refused. The acknowledgment is a complete reply frame
  with status 0 and echo `0x30`; the reply stream is read as frames from the moment the page opened the
  port, so the last bytes of a reply that was half sent at that moment are not taken for it. Then the
  script reads the mode record: no display is running. A record that says a display still runs gets
  another Stop (three in all) before anything is put back. Without an acknowledgment Stop is sent again (3
  times), and then the report says that the state of the arena is not known. Stop is tried also when the
  serial device looked lost, and again after a write that failed. Stop comes before any word is printed or
  written, has a time limit of its own, and a second signal does not interrupt it. The words themselves
  (terminal, wire trace) are written on a thread of their own, so a terminal or a disk that blocks does not
  hold up the Stop. An All off that is refused, or not available on the page, ends the pass. **A watchdog
  thread** outside the event loop writes Stop to the serial device itself and ends the process (exit code 3,
  `WATCHDOG.txt` in `--out`) when the pass is not over 90 s after `--max-seconds`, or when the event loop
  gives no sign of life for 30 s. Not covered: the script killed with SIGKILL, the Mac losing power, and a
  host that dies with a display running (the controller has no time limit of its own for a display: a
  point for the firmware).
- **Put back:** the mode, the roles of Digital IO 1 / 2, the direction and edge recording of 3 / 4 (through
  the page, and by the script itself after its Stop when the page did not get to it), and the all-on range
  the controller remembers when the one found is not brighter than `--range`. **Not put back, and said so
  in the report:** a brighter all-on range (it would need all on at that range), and Analog Out (Stop
  leaves 0 V). While a display still runs after three Stops nothing is put back, and without a mode record
  no port is made an output again; the report names each. The end state is read from the controller at
  that moment and compared with the one found.
- **Outputs:** opt-in as before. Digital IO 1 / 2 are driven only when a read made at that moment says that
  3 / 4 are inputs, or when the firmware record of this connection says the build has no such ports, and
  the other way round (on the bench 1 is cabled to 3 and 2 to 4). A read that fails counts as "do not
  drive". The page's question before it makes 3 / 4 outputs is answered No unless `--d34` was given. The
  option alone lets no output through on the wire: the pass **grants** a port for its one check, after that
  read, and takes the grant back when the port is an input again; the two sides of the cables exclude each
  other in the guard. **The Qwiic bus is an option** (`--qwiic`, `--expect-qwiic NAME`): a scan and a sensor
  read write to whatever is on the bus. Not readable, so not checked: whether Analog Out is set to follow
  the frame number, and a second client on Ethernet that changes a role between the read and the write.
- **`--out`** must hold no earlier pass: a record is not overwritten.
- **`--strict`:** a check that cannot be made (no supply reading, a control the firmware switches off)
  fails the pass. Only the opt-ins that were not asked for are still skipped. Samples that have stopped
  (the same value read again) fail the measured checks.
- **Measured, not only accepted:**

| Check | What it proves | Needs |
|---|---|---|
| All on at three ranges (the range of the pass and the two dimmer ones): the supply current rises by at least 100 mA, falls with each range, and the two steps have a ratio near 2 (1.5 to 2.7) | LEDs are lit, and the range reaches the panels. The three values also give the LEDs' share and what a running display costs with every LED dark | board with the power input (feature 16) |
| All off and Stop bring the supply current back to the stopped level | dark after All off and after Stop | same |
| The test frame with more light draws more current | the frame content reaches the panels | same |
| All on in 2P imaging stays within the running-display share plus 15 % of the LEDs' share (`--no-trigger`) | the mode reaches the panels | same; nothing may give a trigger on Digital IO 2 |
| The page's supply value against the controller's own filtered reading | the page's 35 ms mean | same |
| Five Analog Out levels, both inputs on a straight line, the two inputs equal (`--tee`) | Analog Out, Analog In 1 and 2, the 1 ms samples | Analog Out on a tee to both inputs |
| Digital IO 3 / 4 follow 1 / 2 (`--dio 12 --dio-loop`) | the digital outputs and inputs | cables 1 to 3 and 2 to 4 |
| No bad reply from a panel that is present while the displays ran; replies were checked; no count at its limit | the panels took the frames | firmware with the reply check |
| The frame counter runs at the refresh rate (within 3 %); no late or skipped frame; the held frame's position is the one asked for and moves by one (a pattern of one frame: only the first) | playback timing, by the controller's counters | firmware with the modes |
| Uptime, power-good drops, USB-C hard resets, the connection | the controller did not restart | health record, power input |
| `--expect-qwiic NAME` | the Qwiic bus and the sensor on it (a scan that is not available fails the check) | a sensor on the jack |

Tried against the simulated controller (set up as the bench: 4 rows driven, 2 fitted, the tee, the cables
1 to 3 and 2 to 4), with the options of the bench run and `--strict`: a clean run (107 pass, 0 failed, the
three opt-ins skipped); every option (103 pass); wrong firmware named (ends before any display, no Stop
sent, 172 reads and nothing else on the wire); a request the guard holds back (a copy of the script with
the floor one range dimmer: the all on is not forwarded, the pass ends, own Stop acknowledged, the mode
record says stopped); SIGINT sent twice while Digital IO 1 was an output (own Stop acknowledged, the role
set again by the script); `--max-seconds 34` (own Stop acknowledged); the simulated controller killed
during a pattern ("the state of the arena is not known"); range 1 (refused).

Codex reviewed the pass five times (`.codex-review/report-20261230-hwpass.md`): three times before the
first bench run, once between the runs, once on the commit after run 3. The blocking points of the fourth
and fifth review are closed. Left open from the fifth, both in opt-ins that were not run on the bench: the
window-table test applies a table also when the panel's first table could not be read (it cannot be put
back then), and the PWM check sets a period that the end of the pass does not compare. The pass is one
script of about 2,400 lines; the guard and the bridge should become a module of their own. **All three are
closed in revision 12.**

### Bench runs of 2026-12-30

Michael gave the OK in the session's window ("the bench is free"; Analog Out, the analog inputs and all
Digital IO may be used, cabled as the other sessions asked: a tee from Analog Out to both analog inputs,
Digital IO 1 to 3, 2 to 4). Nobody pressed anything: the script drives the page in headless Chrome through
its serial bridge. Controller: board 10-10 v2, build `arena-10-10-v2` of `4e66698`, USB-C contract 5 V / 3 A,
4 rows driven and 2 fitted, AS7343 on the Qwiic jack, pattern 8 of the bring-up card. Options:
`--range 3 --pattern 8 --strict --expect-sha 4e66698 --expect-build arena-10-10-v2 --expect-qwiic AS7343
--tee --dio 12 --dio-loop --no-trigger`. The records are in the notes folder.

| Run | Result | What it found |
|---|---|---|
| 1 (`…-run1-ended-at-connect/`) | ended at Connect after 6 reads; no Stop, nothing changed | **Script fault.** The guard's list did not have the second part of the panel list (`02 D1 20`: 40 positions come in two parts, the simulator had sent them in one). Fixed in the guard and in the simulator. The guard did what it is for: the pass ended, having only read. |
| 2 (`g6-studio-hw-10-10-2026-12-30/`) | 93 passed, 3 failed; own Stop acknowledged | **Page fault:** every Qwiic transfer wrote a line to the page log (one sensor reading is many transfers, twice a second), so the log filled with them. **Script fault:** it read the log by character offsets in the box on the page, which keeps 800 lines; two checks failed though the wire trace shows the requests went out and were accepted. Fixed: Qwiic transfers write no log line; the script reads the log by counted lines. |
| 3 (`…-run3/`) | **111 passed, 0 failed**, 2 opt-ins skipped (`--d34`, `--windows`); own Stop acknowledged, the mode record says no display is running | nothing |

Run 3, measured:

- **Supply current** (stopped: 904 mA; the page's 35 ms mean against the controller's filtered reading:
  within 2 mA). All on at range 3, 4, 5: +315, +267, +246 mA; each step halves the light; the LEDs draw 97 mA
  with all on at range 3, and a running display adds 219 mA with every LED dark. All off and Stop: back to
  904 mA. All on in 2P imaging with no trigger: dark. Test frames: "checker" (50 % light) +224 mA against
  "numbers" (21 %) +161 mA. Pattern 8 playing: +211 mA; the protocol run's first trial: +207 mA.
- **Frame timing:** 0 late, 0 skipped frames in every display; a frame is sent in 2.46 ms of 2.5 ms.
- **Analog Out tee:** five levels read back within 1 mV; both inputs on a straight line (largest deviation
  10 mV) and equal within 8 mV. The inputs are not calibrated on this controller: gain 1.044, offset
  +145 mV. The page says "not calibrated".
- **Digital IO:** 1 and 2 as outputs HIGH then LOW; 3 and 4 (inputs, on the cables) follow. Roles put back
  as found (1 `out_programmable`, 2 `in_trigger`).
- **Qwiic:** the AS7343 at 0x39 answers, identifies itself and is read twice a second.
- **Panels:** 20 of 40; the controller checked replies while the displays ran; no bad reply from a panel
  that is present.
- **The controller did not restart** (uptime 10908 s to 11010 s, no power-good drop, no USB-C hard reset).
- **On the wire:** 6842 reads and 664 other requests, none held back; 7 x all on, 4 x pattern, 3 x streamed
  frame, none brighter than range 3.

Not run on the bench: `--d34` (Digital IO 1 was found as an output and is cabled to 3: the pass would skip
it; it needs 1 and 2 as inputs or the cables off) and `--windows` (the bench hand-over note forbids panel
table requests). Both pass against the simulated controller. No firmware fault was found.

**Not yet run on the bench: the script as it is after the fifth review.** Run 3 used the script of commit
`0456218`. The later changes (arming and grants on replies read by the script, block reads forced, the
writer thread, the stricter checks) pass every simulated run and failure case; the next bench run is the
check that the real controller's replies arm the guard in time. (As of 2026-12-30. That bench run was
made on 2026-12-31: the guard armed, in each of five passes. See "Revision 12".)

**What a pass cannot show, and a person must:** Chrome's own Web Serial path (the port chooser, and on macOS
the block reads the page makes because of Chrome's serial input queue), and how the display looks (which
LEDs, the order of the panels, flicker).

## Revision 12: window tables that can be put back, and the pass in four files (2026-12-30, evening)

Asked for through the planning session ("Send it"), with the limit "the simulated controller only". The
serial port was not opened. Commits `3d8d334`, `c3a7a67` and the one after it on the page's branch.

**1. Window-table test (row 21).** Before, Apply sent a table also to a panel whose own table could not be
read, so Revert had nothing to give back. Now:

- Apply reads each chosen panel's table first and sends the test table only to the panels that answered
  with a table the page can set again. The others are named in the log and left as they are.
- The tables read before Apply are kept until Revert has put every one back. A lost connection, Disconnect
  and Connect do not drop them; Revert on the same controller still works after it.
- Three states are kept apart, and each one refuses All on, Test frame, Play, Show frame and Run with its
  own sentence:
  - *a table read or request got no answer:* no table request on this connection (a late answer could be
    taken for the answer to the next request). Disconnect and Connect end it.
  - *which table the panels run is not known* (a request went out and was not confirmed for every panel):
    ends when Revert has put the kept tables back.
  - *a Stop is owed* (the firmware asks for Stop, then a read, after "no valid reply" from a panel): ends
    with the next acknowledged Stop.
- A refused Stop is an error, not a success. The reply to a table request must have exactly one result
  per panel, and the count of "as requested" must agree with them.

**2. The end of the hardware pass.** After its own Stop the script now also: reads the PWM period of
Digital IO 3 / 4 and sets the one it found (while the pair is still outputs; twice at most); reads the
direction of the pair back after setting it; and for the window-table test reads the panel's table and
sets the one it found, but only when the pass itself sent a table and the panel does not hold a third one
(a table neither found nor set by the pass is left alone and reported). A failed table read or request is
followed by Stop before the next read. The guard allows the panel only the table that was found and the
test table (each on-time 100 ns shorter); the pass checks Apply and Revert by the controller's reply on
the wire, and a Stop counts only when the script read its acknowledgment.

**3. The script in four files.** `g6_studio_hw_guard.py` (the allow list on the wire, the reply-frame
reader, the readers of the controller's records; touches no device), `g6_studio_hw_bridge.py` (the serial
device, the simulated controller as a process, the wire trace, the bridge to the page),
`g6_studio_hw_end.py` (the watchdog, the script's own Stop and what it puts back), `g6_studio_hw.py` (the
pass, its report, the command line; about 1,630 lines, of which `run()` is about 1,300). The move changed
no line of code: every line of the old file is in one of the four.

**4. Stricter output grants (from the reviews of the split).** Digital IO 1 / 2 may be cabled to 3 / 4, so
the guard lets a port become an output only on the controller's own word that the other side is not one.
That rule had gaps. The ones below are closed, and tested through the real bridge on the bytes that reach
the device; what the reviews found and is not closed is in "Left open" below:

- The guard decides on the controller's LAST reply. A refused reply, or one that does not read as the
  record, replaces the older one (before, the older one counted for up to 3 s).
- A read that gets no reply grants nothing: the pass takes a count of replies before each read it makes
  for a grant, and only a reply after it counts. While a read of that record is written and unanswered,
  nothing is armed or granted (the page's status poll reads the same records once a second, and a reply
  carries no request number).
- A grant ends with the reply that no longer supports it (a refusal, the other side now an output), and
  when the replies stop reading as frames. The grant is asked again at the moment a request is written,
  and again while the serial device has not yet taken a byte of it, so a second request in the same
  message of the page, or one that waits for the device, does not slip through. A request that drives a
  port waits for a read of the other side that is under way; when the script takes the port during that
  wait, the request is dropped. A frame position is held back at the write when a reply of the controller
  has ended its trial since the request was judged (a Stop later in the same message of the page does not
  hold it back).
- "This build has no Digital IO 3 / 4" is taken from the firmware record as the script read it on the
  wire (the whole 46-byte record), not from the page, and only while no reply about the ports has said
  that they are there (such a reply is kept for the whole pass). A reply that says the ports are outputs
  does not grow old: it stands until a later reply says "inputs"; "not there" after it grants nothing.
- A role of Digital IO 1 / 2 and a direction of 3 / 4 change only for a side that is granted, also to
  "input" (the direction request sets the edge recording too). So nothing changes that the pass did not
  note first, and a refused grant changes nothing and puts nothing back.
- At the end of the pass the script makes a port an output again (as found) only after it has read,
  at that moment, that the other side is not one. Otherwise the port stays as it is and the report
  says so.
- A table request that was held back at the write (the device took no byte) does not count as sent, so
  the end of the pass does not set a table for it.

| Check (simulated controller only) | Result |
|---|---|
| `tests/test-g6-studio.js` | 497 checks pass |
| `tests/test-g6-studio-hw-bridge.py` | 501 checks pass |
| `scripts/studio-smoke/g6_studio_smoke.py` | 182 checks pass |
| Simulated pass, every option (`--range 4 --tee --dio 12 --dio-loop --d34 --windows --qwiic`) | 115 passed, 0 failed, 0 skipped |
| Simulated pass, the bench options (`--range 3 --strict --tee --dio 12 --dio-loop --no-trigger --expect-build arena-10-10-v2`) | 110 passed, 0 failed, the 3 opt-ins skipped |
| `pixi run test` | 87 of 87 files pass |

**Review.** Codex reviewed the working tree thirteen times in this task (standard and adversarial each
time). Rounds 1 to 7 were on the window tables and the end of the pass, each "request changes"; what they
found is fixed in `3d8d334`, but **the fixes of round 7 were not reviewed again**. Round 8 was on the
split: approved, no change of behavior found. Rounds 9 to 13 were on the output grants (point 4), and
**each of the five ended "request changes"**, with faults reproduced against the fake device. What rounds
9 to 11 found is fixed and has tests. Of round 12, four small faults are fixed and have tests (a frame
position and a Stop in one message was refused; the guard forgot a reply that said Digital IO 3 / 4 are
there; a waiting request of the page could be written after the script took the port; a table request
held back at the write counted as sent). Round 13 looked at those four fixes: it found no fault in them,
repeated the open items of round 12 and added item 17. **What was changed after round 13 was not
reviewed again:** the `--attended` rule below, and that a firmware record "the ports are there" counts
like a reply that said so. The rest of rounds 12 and 13 is in "Left open", items 11 to 17. The reconciled report is
`.codex-review/report-20261230-openpoints.md` (not in the repository).

**What follows for the bench.** Four rounds of patches each left a new path, because the rule "a port
becomes an output only on the controller's word about the other side" is written in three places (the
check of a request, the check at the write, the end of the pass). **A hardware pass must not use
`--dio` or `--d34` with nobody at the arena** until that rule is one function with one ordered path for
requests. The script now enforces this: on a real controller it refuses `--dio` and `--d34` on the command
line unless `--attended` is given (the simulated controller needs no such option). A pass without those
two options sends no role, direction or level request and does not depend on the rule.

**Hardware pass of 2026-12-31 (allowed by Michael in the page session's window).** The script at commit
`59c8d9c`, on the bench controller (board 10-10 v2, build `arena-10-10-v2` of firmware `4e66698`, 20 of 40
panels), with `--range 3 --strict --tee --no-trigger --expect-build arena-10-10-v2`: **104 passed, 0 failed,
4 skipped** (the opt-ins that were not asked for: Qwiic, Digital IO 1 / 2, Digital IO 3 / 4 with PWM, the
window-table test). The record (`report.md`, `observations.json`, `wire.log`, seven screenshots) is in
the folder `g6-studio-hw-10-10-2026-12-31` of the planning session's notes, outside the repository: the
numbers below are copied from it by hand. The pass was not pinned to a firmware commit (`--expect-sha`)
or a pattern (`--pattern`); the controller reported `4e666984`, and the pass chose card pattern 6,
`bringup_06_bank_cycle_4f.pat` (4 frames, stored range 3). The 104 checks are not the 111 of run 3 on
2026-12-30: that run also had `--dio 12 --dio-loop` and Qwiic.

- On the wire: 5,473 reads and 33 other requests of the page, every one on the allow list; no display
  request brighter than range 3 (6 all on, 4 patterns, 3 streamed frames). Counted in the wire log: no
  request that sets a role, a direction, a level, PWM or a panel table, and no Qwiic scan or transfer
  (`0xAC`, `0xAE`, `0xAA`, `0x92`, `0xDD`, `0xB0`, `0xB1`: none), and none of the commands the bench note
  forbids. The page did READ the roles (`0xAD`, 95 times), the direction (`0xAF`, 97) and the PWM record
  (`0x93`, 9); it read no panel table (`0xDC`: none).
- The guard armed on a mode record it read itself (displays went through, which they cannot before
  that). The script's own Stop got a reply frame with status 0, and the mode record the script read after
  it says that no display is running; that read is the stronger of the two, because a Stop reply can
  belong to an earlier Stop of the page. These are the parts of `6545191` that this pass can show. It
  shows nothing about a pass that is interrupted, or about two outputs on one cable.
- Analog Out on the tee: five levels, read back within 5 mV; Analog In 1 and 2 follow on a straight line
  (gain 1.049 and 1.048, offset +143 and +147 mV, largest deviation 2 mV; neither input is calibrated).
- A pattern played at a requested 20 frames a second. The controller refreshed the panels 400.2 times a
  second meanwhile (its own counter over 1.7 s; Standard mode is 400) and counted no late or skipped
  frame. The pass does not measure how fast the pattern's frames advanced. The protocol run finished; the
  controller did not restart; Connect worked again after Disconnect.
- Left changed, on purpose: the pass found the controller's all-on range at 2, which is brighter than
  this pass may show, so it did not put the range back. It is 3 until the controller's next start; an all
  on that names no range uses it. The check "the mode, the all-on range and the roles are as the pass
  found them" passed in that case by design, with words that did not say so. Changed after these runs:
  the check now says that the range is not compared, and gives the range found and the one read at the end.

**Four more passes on 2026-12-31** (Michael: "You can keep running on hw now"; he answered that somebody
is at the arena, and that the window-table test may send panel table requests; later: "run the Digital
IO 3 / 4 and PWM check too". That was his word for these passes, not a standing permission for panel
tables or outputs on this arena). All at commit `90cfb6b` (the script is the one of `59c8d9c`), with
`--expect-sha 4e66698`, `--expect-qwiic AS7343` and `--pattern 6` added to the options of the first pass.
`--pattern` asks for a card index; each run reports the file it played, `bringup_06_bank_cycle_4f.pat`:

| Run | Added option | Result | Hardware coverage with revision 12 |
|---|---|---|---|
| 2 | none | 107 passed, 0 failed, 3 skipped | The Qwiic scan and the AS7343 (1 scan, 392 transfers on the wire). |
| 3 | `--dio 12 --dio-loop --attended` | 113 passed, 0 failed, 2 skipped | Digital IO 1 and 2 as outputs under the stricter grants of point 4: each port was granted on a reply "Digital IO 3 / 4 are inputs" that came after the read made for it (by the order of replies on the wire; a reply carries no request number). On the wire, 4 role requests (`0xAC`) and 4 levels (`0xAA`); HIGH and LOW were read on Digital IO 3 and 4 through the loop cables; both roles are back as found. No direction or PWM request (`0xAE`, `0x92`: none). |
| 4 | `--windows` | 114 passed, 0 failed, 2 skipped | Row 21 for the first time on hardware. Panel 1: the page and the script read the same table (7700, 9900, 16100, 11300 ns); Apply set the test table (7600, 9800, 16000, 11200 ns) and the panel reported it; Revert set the earlier table and the panel reported it; at the end the script read the table itself and it is the one found. On the wire: 2 table requests (`0xDD`, panel 1 only, session-only) and 5 table reads (`0xDC`). Nothing was stored on a panel. |
| 5 | `--d34 --attended` | 112 passed, 0 failed, 2 skipped | Digital IO 3 / 4 as outputs and PWM for the first time on hardware. Before the pass, one role request outside it (`03 AC 01 01`, sent with the script's own serial device after reading that Digital IO 3 / 4 are inputs) made Digital IO 1 an input: it was `out_programmable` on the loop cable, and the pass does not grant 3 / 4 then. On the wire in the pass: direction to outputs (`03 AE 01 00`), Digital IO 3 HIGH and LOW, PWM 25 % at 500 Hz on Digital IO 3 (the controller reported 25.0 % and 2000 us), PWM off with the period found (1000 us), direction back to inputs (`03 AE 00 00`). At its end the script read the PWM record itself: the period is the one found, no PWM runs. No role request (`0xAC`: none). **Left changed: Digital IO 1 is `in_trigger` until the controller's next start.** |

Records: the folders `g6-studio-hw-10-10-2026-12-31-run2`, `-run3-dio`, `-run4-windows` and `-run5-d34`
beside the first one (outside the repository; the numbers here are copied by hand). In every run the script's own Stop was acknowledged, the mode record read after it says that
no display is running, and the controller did not restart.

| Record folder | `report.md` (SHA-256, first 16) | `wire.log` (SHA-256, first 16) |
|---|---|---|
| `g6-studio-hw-10-10-2026-12-31` | `3b10680ece9cfb80` | `c1f57b358ffbc29f` |
| `…-run2` | `fc7c11b08c58593e` | `a461e9cf6d2d6a3c` |
| `…-run3-dio` | `2cdba76ef7163368` | `45160afed5f848da` |
| `…-run4-windows` | `edf384df39a27b87` | `53ddf814e3a67bb5` |
| `…-run5-d34` | `14c72fabccffab24` | `88e63c412022a373` |

**State left on the bench after the five runs** (session values, back at the controller's next start):
the remembered all-on range is 3 (found 2); Digital IO 1 is `in_trigger` (found `out_programmable`, LOW).
Everything else is as found: Standard mode, Digital IO 2 `in_trigger`, Digital IO 3 / 4 inputs, PWM off
with a period of 1000 us, Analog Out 0 V, panel 1 with the window table it had, the card untouched,
nothing stored on a panel or in the controller.

What these runs show is the ordinary path. They do not show what the reviews found: an interrupted
pass, a lost reply during Apply, a late or contradicting reply, two outputs on one cable. None of that
was seen in these runs. In run 3 the page sent no direction request, and in run 5 no role request; that is what was
observed on the wire, not a proof that the other side could not have become an output. The window-table
test ran on one panel; Apply on many panels, with one that fails, has not run on hardware.

**`--dio` and `--d34` each need `--attended` on a real controller, also when used alone.** A pass with
only one of them can still put an output back at its end, and that step has the gap of item 11 below.

**Still not run on hardware:** `--dio` and `--d34` in one pass, and the window-table test on more than
one panel. `--d34` runs only when Digital IO 1 and 2 are inputs or off; this controller starts with
Digital IO 1 as `out_programmable`.

**Left open (found by the reviews, not fixed):**

1. Replies carry no request number (firmware and the shared link), so a late reply can only be told apart
   by its command and by time. The page's answer is to stop table requests on a connection where one got no
   answer. A reply that is still on its way across a reconnect on the real serial port is not tested.
2. The link's "never written" (`ARENA_NOT_SENT`) is trusted: the page then keeps the tables as they were.
3. The controller's address is not the panels' identity. A panel that was swapped or restarted, or another
   program that changes a table between Apply and Revert, is not seen.
4. "Which table is not known" ends only by Revert or by loading the page again. The panel detail lines
   are not read again after Apply or Revert.
5. The table reads of one Apply have no overall time limit (each read has its own).
6. The guard grants the PWM of Digital IO 3 / 4 with the output grant, with no limit on the values.
   An output that is already driving when its grant ends stays driven until the pass ends (the next
   request for that side ends the pass). That the build has the role read of Digital IO 1 / 2 is still
   the page's word.
7. The script's own requests are one at a time by convention, not by a lock around request and reply. The
   watchdog writes its Stop past that lock (on purpose: it must work when the event loop does not).
8. The end of the pass has one time limit (40 s) for Stop and everything it puts back; what is to be put
   back travels in a dictionary with free keys.
9. The trace queue and the WebSocket to the page have no size limit.
10. The wire layouts are written twice (page in JavaScript, pass in Python) with no shared sample data.
    Several checks of the pass are text checks of its source (order of lines, "the one bridge gets the
    guard"), not runs. `run()` is still one function.

From the twelfth and thirteenth reviews (reproduced by Codex against the fake device, not fixed):

11. At the end of the pass the script reads the other side and then waits for the line to be quiet before
    it writes; a second reply in that wait that says "output" is not used. Both sides of a cable can then
    be outputs, and the report shows no failure.
12. A read of the firmware record that is still unanswered does not hold a request back. A grant that
    rests on "this build has no such ports" can be used before the reply that takes it back.
13. The script notes whether the build has Digital IO 3 / 4 before it takes the port from the page; a
    reply after that moment is not used at the end.
14. A request that the controller refuses and a frame position after it in the same message of the page:
    the position is written (nothing waits for the reply to the first).
15. A PWM record that says Digital IO 3 / 4 are outputs does not end a grant for Digital IO 1 / 2, and a
    grant does not end with time. The serial write asks the guard again before its first byte, but not
    whether the script has taken the port.
16. The watchdog ends the script without putting anything back; what is to be put back is kept in memory
    only.
17. (Round 13.) The end of the pass notes "the pass sent a table" before it has taken the port from the
    page. A table request that is then held back at the write is not counted, but the note stays: when
    the panel's table cannot be read, the script sets the table it found once more (the same table the
    panel had).

## Review (Michael, 2026-12-21)

1. **Digital IO direction (rows 14 and 15):** the port choice control is needed. Kept: one choice per port
   (1 and 2) and one for the pair (3 and 4).
2. **Live streams (rows 17 and 18):** Analog In and the Qwiic sensors both show a live stream. Analog In: the
   1 kHz record. Qwiic: live values with a strip chart.
3. **Qwiic (row 18):** the 10-10 v2 has the jack (firmware `qwiic_present`, feature bit 1). The row is built
   now. Revision 2 was wrong on this.
4. **Board name (row 2):** the firmware can and should report a board id. Done in the contract (byte 15 of
   the `0x1E` record, from the build flags); the page shows it since revision 5.

## Open points, with the default used

1. **Window-table test (row 21).** Read as: apply a table for this session only to chosen panels, look, revert.
   Storing stays off the page.
2. **Patterns (rows 11 and 12)** are not in the six scope items of the brief, but a pattern from the card is
   the main display output. List, preview and play are on the page; load and delete wait for stage 2.
3. **What Stop does to Analog Out.** Decided by Michael on 2026-12-21: 0 V is the off level ("Keep 0V as off
   level"; the LEDs are to move to PWM). The page needs no per-rig level: it shows the level read back after
   Stop.
4. **Range of a played pattern (rows 8 and 12).** The page always names its range in the trial, so the one
   control decides and an old file that stores a duty still plays. A protocol run (row 22) uses the range in
   the protocol; a trial without one plays the byte stored in the pattern, and an old file is refused there.
5. **Run in `custom` (row 22).** The plan refuses a recorded run in `custom`; the run here is not recorded. It is
   refused all the same; selecting a mode in **Display → Mode** ends `custom`.
6. **Colors.** `CLAUDE.md` gives the repo's dark theme (green accent `#00e676`); the handoff gives charcoal and
   mint (`#85B99A`). The page uses the handoff's values in the one token block, so a change is one edit.
