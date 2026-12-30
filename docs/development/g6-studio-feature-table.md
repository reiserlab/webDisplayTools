# G6 Studio: feature table (2026-12-21)

**Status: revision 8. The page is built (`g6_studio.html`) and checked against a simulated controller, and
it ran once on the bench arena with the firmware that was on it (without the new modes and range). What was
checked and what was not is in "Built and checked". Revision 3 was reviewed by Michael on 2026-12-21 (see
"Review").**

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
| 4 | Supply power and current | Status line: supply current. Inputs and outputs: one row with mA, the USB-C contract (volts, amps) and power-good, and the current in the strip chart of row 17. | `P`: all-on at range 0 raises the current, all-off lowers it; the value agrees with a USB-C meter within its stated accuracy (the reading is not calibrated). | `0x9B`; `0x97` for the 1 kHz record | wire, gate bit 16; `0x97` is contract (bit 15) |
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
| 17 | Analog In 1 and 2 | One row each: live voltage; one strip chart of the last seconds at 1 kHz for both inputs and the supply current; a mark when a channel is not calibrated or at the end of its range. | `P`: a known voltage on the BNC reads correctly. `A`: with a cable from Analog Out, the reading follows the level set; no samples lost in the record. | `0x97`, read 50 times a second and again at once while a reply is full (26 samples); `0xA4` at 10 per second on firmware without bit 15 | `0xA4` ready; `0x97` contract (bit 15) |
| 18 | Qwiic sensors | **Inputs and outputs**, below the connectors: **Scan** finds the sensors on the jack; one line per sensor with its live values, read twice a second, and a strip chart of one chosen value. Read only; an output device on the jack is listed, not driven. | `A`: the sensors fitted are found and give plausible values that change when the sensor is touched or tilted. `N`: `tests/test-qwiic-drivers.js`. | `0xB0`, `0xB1` | ready (bit 1; the 10-10 v2 and the 10-14 both have the jack) |
| 19 | Panels summary | **Panels**: one cell per panel, laid out like the arena: present, chip id and label, panel firmware, temperature, bad replies. **Read panels** refreshes it (the display stops first). | `A`: every fitted panel has a cell with a chip id; an empty position is marked. `P`: a warmed panel reads warmer. | `0xD0` action 2, `0xD1`, `0xDE`, `0xD8`, `0xD4` | wire for `0xDE` and `0xD0` action 2 (bit 11); rest ready |
| 20 | Same on every panel | Below the grid, a verdict and one line each: firmware, standard window table, Triggered table, trigger edge and configuration checksum are the same on all panels, or which panels differ. | `A`: "all the same" on a uniform arena. `P`: on the mixed bench arena (v0.4 and v0.5) the line names the panels that differ. `N`: a test of the comparison. | `0xDE` | wire (bit 11) |
| 21 | Window-table test | **Panels → Window test**: choose panels, enter four on-times in ns, **Apply for this session**, look at a test frame, **Revert**. Nothing is stored on a panel. | `A`: the active table read back equals the entry; after Revert the active table equals the stored one. `P`: each bank's light follows its on-time. | `0xDC`, `0xDD` action 0 | wire (bit 10) |
| 22 | Open a protocol and run it | **Run → Open** a protocol file, then **Run**. The page lists the patterns the protocol needs and refuses to run when one is not on the card, or while the mode reads `custom`. It shows the step number and the time left. The run uses the selected mode; it is not recorded. | `P`: the trials appear in order on the arena. `A`: the log has one line per trial; after the last trial the display is stopped. | `0x08`, `0x70`, `0x30` and the output commands above, through `session.runSequence` | ready; mode and range as rows 7 and 8 |
| 23 | Pattern rate above the mode's refresh | Checked when a protocol is opened and when a pattern is played: a warning beside the item (the controller skips frames, it does not refuse). | `N`: a test of the check. `A`: the log has the event. | `0x1E` (refresh in force) | contract (bit 15) |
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
| Controller commands the page can send | 119 | 39 opcodes (40 on Windows and Linux, where the session reads a pattern file as a stream) |

The 39: `0x00 0x08 0x1D 0x1E 0x30 0x32 0x70 0x72 0x80 0x82 0x88 0x8C 0x92 0x93 0x94 0x95 0x97 0x9B 0xA0 0xA1
0xA4 0xAA 0xAC 0xAD 0xAE 0xAF 0xB0 0xB1 0xC2 0xCA 0xCB 0xD0 0xD1 0xD4 0xD8 0xDC 0xDD 0xDE 0xFF`. Of these,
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
| `tests/test-g6-studio.js` (Node, in `pixi run test`): request bytes against the contract, every decoder, the page logic, the simulator's replies decoded by the real decoders, the page's wiring | 338 checks pass |
| `scripts/studio-smoke/g6_studio_smoke.py` (headless Chrome, `g6_studio.html?sim=1`): every row of the table through the real session, link and runner, with the result read from the simulated controller's state; layout at 760, 1024, 1440 and 1920 px; tooltips; console errors | 118 checks pass |
| `pixi run test` | 86 of 86 files pass |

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
