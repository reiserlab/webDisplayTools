# G6 Studio prototype: history until 2027-01-01

This is the feature table as it stood on 2027-01-01, unchanged, with every revision, hardware pass and review of the
prototype. The prototype page is now `g6_bench.html`. The table that is kept up to date is
[`../g6-studio-feature-table.md`](../g6-studio-feature-table.md).

---

# G6 Studio: feature table (2026-12-21)

**2027-01-01: this prototype page is now `g6_bench.html`, a bench tool, and runs on the new stack in `js/g6/`**
(stage 1 of the G6 Studio plan). What follows is its history, with the file names of the time:

| In the text below | Now |
|---|---|
| `g6_studio.html` | `g6_bench.html` |
| `js/g6-studio-frame.js`, `js/g6-studio-wire.js` (and `js/arena-wire-g6.js` under it) | `js/g6/frame.js`, `js/g6/wire.js` |
| `js/g6-studio-link.js` and its generator | `js/g6/link.js`, written by hand |
| `js/arena-session.js`, `js/arena-runner-g6.js` | `js/g6/session.js`, `js/g6/runner.js` |
| `js/g6-studio-core.js` | `js/g6/checks.js` |
| The hand-written simulator | The controller firmware built for the browser: `sim/README.md` |
| `g6_studio_smoke.py`, `g6_studio_hw*.py` | `g6_bench_smoke.py`, `g6_bench_hw*.py` |
| `tests/test-g6-studio*` | `tests/test-g6-{frame,wire,link,link-recovery,session,runner,checks,stop,bench}.js`, `tests/test-g6-bench-*.py` |

What changed for somebody who uses the page: firmware before the command frame, or without a feature that the
supported controllers have, is no longer handled (no grayed-out controls for it). With it went the playback of a
larger pattern from the browser, which was there for controllers without feature bit 17: the controller plays such
a pattern itself and leaves out the rows it does not drive. A run refuses a protocol with a duty; it names a range.
Also new: the trials of a block with `randomize: true` run in a random order (the prototype ran them in the order of
the file); the `range` of an `allOn` in a protocol is used (it was dropped); every press of STOP counts, also while the
page still works on the one before; nothing can be shown before the page has read the mode and the range; a run whose
last Stop was not confirmed is not called finished without errors.

**2026-12-31: a second branch (`claude/g6-studio-frame-86bf13`) moves the page, its simulated controller and its hardware pass to the
command frame (wire format version 2). It is checked without hardware only; see "The command frame". What follows
describes the page in today's wire form (`4eb357f`).**

**Status: revision 13. The page is built (`g6_studio.html`), checked against a simulated controller, and
checked on the bench controller with the firmware of 2026-12-30 (modes and ranges) by an unattended hardware
pass: 111 checks passed, 0 failed (see "Bench runs of 2026-12-30"). What was checked and what was not is in
"Built and checked". Revision 3 was reviewed by Michael on 2026-12-21 (see "Review").**

Revision 13 changes the script of the hardware pass (commit `9acc469`): the rule that keeps two outputs
off one loop cable (Digital IO 1 to 3, 2 to 4) is now one path in the bridge, for the page's requests and
for the script's own. It was built and checked against the simulated controller and a model of the bench.
Two plain hardware passes ran with it (2026-12-31: one on the build of `4e66698`, one on the build of
`eea938a` with the final page; each 107 passed, 0 failed, the three opt-ins skipped: no digital port was
made an output, so the rule itself gave no pass on hardware). `--dio` and `--d34` ran with it once
each on the morning of 2026-12-31 with Michael at the arena, on the build of `eea938a` (118 and 117
passed, 0 failed; the ordinary path only, see "Runs 8 and 9"); both still need `--attended` on a real
controller. **Eight
Codex reviews of it all ended with "request changes"; what each found is fixed with a test as far as
"Revision 13" says, and what stays open is listed there. The rule is made on the host from replies
that carry no request number: it narrows the risk and does not close it.** See "Revision 13".

The same night the page changed in one point, found by the simulator session on the simulator that is
built from the firmware: the controller reads no pattern file while a display runs, so the page reads a
pattern's preview only with the display off and says so in a plain line. It stops nothing and reads
nothing on its own. See "Pattern preview and a running display".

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
| 11 | Patterns on the SD card: list and preview | **Display → Patterns**: the list of the card's patterns with frame count and size; click one for a preview. The preview is read only while the display is off and no protocol runs (the controller reads no pattern file while a display runs); otherwise the page shows the pattern's record and a line that says to press All off (or to wait for the run) and click the pattern again (or press Enter in the list). An old file that stores a duty is marked. Read only. | `A`: the list equals the card's manifest; a preview is drawn from the bytes read. `N`: `tests/test-pattern-block-read.js`. | `0x80`, `0x82`, `0x88`, `0x8C` (through `session.readPatternFile` in today's form; on the frame branch through G6 Studio's own block reader, see "The command frame") | ready; the old-file mark is contract (bit 14) |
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
`0x30` goes out through `session.stop()`, `0x8C` through `session.readPatternFile()` (on the frame branch: `GW.readFileBlocks`) and `0xB0` / `0xB1`
through `js/qwiic-drivers.js`. A protocol run sends only commands of this list (`trialParams`, `allOn`,
`allOff`, `stopDisplay`, `setPositionX`, `setAnalogOut`, `setDigitalOut`, `ledDrive`). `0xDD` is sent with
action 0 only; `0xD0` with action 2 only.

## Built and checked (2026-12-21)

Files: `g6_studio.html`; `js/g6-studio-wire.js` (the encoders and decoders the contract adds),
`js/g6-studio-core.js` (the page's logic, no DOM), the hand-written simulator (deleted 2027-01-01) (a simulated 2 x 10 controller,
loaded only with `?sim=1`, which replaces `navigator.serial` with a fake port). No shared module was changed.

| Check | Result |
|---|---|
| `tests/test-g6-studio.js` (Node, in `pixi run test`): request bytes against the contract, every decoder, the page logic, the simulator's replies decoded by the real decoders, the page's wiring | 502 checks pass |
| `scripts/studio-smoke/g6_studio_smoke.py` (headless Chrome, `g6_studio.html?sim=1`): every row of the table through the real session, link and runner, with the result read from the simulated controller's state; layout at 760, 1024, 1440 and 1920 px; tooltips; console errors; no command the simulated controller does not know; the window-table test with reads and requests that fail, are refused, get no answer or get a late one; a pattern selected while a display or a protocol runs; a frame held from the browser when the page no longer has the file; Stop and a reconnect while Show frame or a slider step is under way | 197 checks pass |
| `tests/test-g6-studio-hw-bridge.py` (Python, in `pixi run test`): the serial bridge of the hardware pass with a fake device. Its guard, on requests built by the page's own encoders in Node: reads only until the pass is armed; the range floor for all on, a pattern and each panel block of a streamed frame; the requests that are never forwarded; a sweep over all 256 commands against the allow list; a frame position only inside an accepted held pattern; digital outputs only while granted; Qwiic only on request; arming and output grants only on replies the bridge read itself; a refused request ends the trial. The end of a pass against a fake controller with a mode record: Stop first, Stop again while the record says "running" and nothing put back then, a dead terminal, a terminal that blocks, a lost device, a write error. The watchdog thread (time limit, and an event loop that gives no sign of life). No page write after the script took the port, the acknowledgment as a reply frame, the token of the run. What the end of the pass puts back (PWM period, direction of Digital IO 3 / 4, the panel table). The script starts as a program; every name in its four files is defined or imported | 640 checks pass |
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
"Simulated" means: checked against the hand-written simulator (deleted 2027-01-01) only, never on a controller.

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
the device; what the reviews found and is not closed is in "Left open" below. (Revision 13 keeps this
rule in another way: the bridge reads the other side itself. The grants described here remain as the
pass's permission.)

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
requests (built in revision 13; whether the requirement below stays is said there). The script now enforces this: on a real controller it refuses `--dio` and `--d34` on the command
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

From the twelfth and thirteenth reviews (reproduced by Codex against the fake device, not fixed in
revision 12; what revision 13 did with each is at the end of "Revision 13"):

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

## Revision 13: the output rule of the hardware pass is one path (2026-12-31, night)

Asked for through the planning session (01:28: "rebuilding the hardware pass's output rule is work on your
own script on your own branch ... do it tonight if you judge it the right fix"). Only the script of the
hardware pass and its test changed (commit `9acc469`); the page's change of the same night is another
commit and has its own section below. That night the output rule was checked against the simulated
controller only. Two plain passes ran on the bench controller afterwards without a request under the
rule; runs 8 and 9 the next morning, with Michael at the arena, had such requests on hardware, `--dio`
and `--d34` each in its own pass (all below).

**The rule.** Digital IO 1 may be cabled to 3, and 2 to 4. Two outputs on one cable drive against each
other. Until revision 12 the rule "a port becomes an output only on the controller's word about the other
side" was in three places, and each used replies that the page had asked for. Five reviews found a race in
that each time. Now every request that makes a digital port an output or drives it goes one way, whoever
sends it (the page, or the script at the end of the pass). `Bridge._gate` gives a pass for one request,
and `Bridge._write`, the only function that writes to the device, takes such a request only with that
pass. Under the bridge's lock:

1. The bridge waits until every request written before has its reply, no reply is half read, and the
   controller has sent nothing for 50 ms. It keeps the list of open requests itself and takes each reply
   as the answer to the oldest one. A request is open from the moment the device has taken its last byte.
2. The bridge writes its own read of the other side: the roles of Digital IO 1 / 2 before a request for
   3 / 4; the direction of 3 / 4 before a request for 1 / 2; on a build without Digital IO 3 / 4 the
   firmware record, again. Before every write to the device for this read (its first byte, and each
   further part when the device took only a part of it), the serial write takes in what already waits
   in the system's serial input queue: such bytes came before the read was out whole, and they close
   the rule (see below). The answer is the reply that came for this request (each request has a
   ticket, and a reply goes to the oldest open one). It is not passed to the page. It must be exactly
   one reply, with no second one and no half one in the 50 ms after it.
3. That one reply decides: both roles of 1 / 2 are not outputs; or 3 / 4 are there and inputs; or the
   firmware record is the one the pass read first (every field but the active rows) and still says that
   the build has no such ports. A record counts only with its exact length, the record version this
   script knows, and field values the firmware has. The firmware record is asked again only when the
   pass has read such a record before: the reply to the bridge's own read is never the record it is
   compared with.
4. The request is written at once, under the same lock. Before its first byte, and again each time the
   serial device has taken no byte yet, the write takes in what waits in the serial input queue and
   asks: is the pass for exactly this request, is the device there, can replies still be matched, and
   has the controller sent nothing (not one byte) since the pass. For a request of the page it also
   asks whether the pass's grant still stands, whether the script has taken the port, and whether the
   page still waits (0.4 s after the request came in).

Anything else holds the request back: a refused or short reply, no reply in 1.5 s, an output on the other
side, a lost device, and replies that can no longer be matched to requests. That last state stays for the
rest of the pass. It begins with a reply that is not the answer to the oldest open request, bytes while no
request is open (also: before the device has taken the bridge's own read), bytes that are no frame, or a
write that failed. A request that is held back is not written, and the report says why. A request of
the page under the rule must reach the device within 0.4 s after its message came in at the bridge (the
page gives a request up after 0.5 s). That time is taken when the message arrives, from the first moment
of the page's connection: also while an earlier request still waits for the device, and while the bridge
still waits for replies to an earlier connection. It is one time for all requests of a message, and a
request that comes in two messages keeps the time of its first part. The limit holds through the read
and through the write: later, the request is held back and not written behind the page's back. When
the page closes its port, what it sent before and the device has not yet taken is dropped, whatever it
is; only a Stop that still waits is written. No more than 64 messages of the page wait for the device,
and no more than 16 requests come in one message (the page writes one); with more, the page is cut
off and the pass ends. The bridge's clock starts when the message reaches it,
the page's own clock a little earlier, when it writes: the 0.1 s between 0.4 and 0.5 s is for that.

The requests under the rule are: a role of Digital IO 1 / 2 that is an output; every level request (the
firmware makes a port with the role "off" an output on a level request); the direction "outputs" of 3 / 4;
PWM with a duty. The way back (a role that is an input or off, the direction "inputs", PWM off) is never
held back by the rule. A request under the rule is written once: when its reply is lost, the script does
not send it again, and the report says that the device took it and no acknowledgment came. For such a
request of the script only the reply of its own ticket counts; a second reply right after it makes the
result "not known", not "done".

The grants of the pass (`grant_dio`, `grant_d34`) stay. A grant says when the page may touch a port, and
the write asks for it again. A grant is not the rule: the rule holds also with every grant given.

**What the rule rests on.** (a) The controller answers each request once, in order, and sends nothing by
itself. In the five hardware wire logs of runs 1 to 5 of 2026-12-31 that held for all 29,364 requests: every reply was the
answer to the oldest open request, the queue was never longer than 1, nothing came unasked. (b) Only three
requests make a digital port an output (read in the firmware at `2852a17`: `0xAC`, `0xAA` on a port with
the role "off", `0xAE`), and Stop changes no role and no direction.

**What the rule cannot see.**

- A frame that nobody asked for, with the command of the bridge's own read, that comes on a wire silent
  for 50 ms, after the device has taken that read and before its answer, while the real answer is lost
  or later than 50 ms.
- A controller that restarts between the read and the write: a restart makes Digital IO 1 an output (the
  firmware's default). A restart drops the USB device, and the bridge writes nothing to a lost device.
- Bytes that have left the controller and are not yet in the system's input queue at the moment of the
  write. They are the first case: they arrive after the read is out.
- The requests under the rule are 2 to 9 bytes. The system usually takes one whole; when it takes a
  part, the input queue is read again before each further part, so an old reply that came in between
  is read while the request is not yet open and is not its answer. For a request under the rule the
  write asks everything again before each further part (its pass, the grant, the page's time limit,
  the page's connection, the script taking the port) and gives the rest up when one of them no
  longer holds (the controller drops the unfinished request). Bytes that arrive between
  that look and the system call that writes the part (microseconds) are not seen. A request that
  has a part out and then pauses for 0.15 s (the device takes no byte, or the script did not run;
  counted from before the write that took the last bytes) is given up, its rest is not sent, and
  nothing is written for 0.4 s: the firmware drops an unfinished request 0.25 s after its last byte
  and would read a late rest as new requests. The 0.15 s is set against that firmware constant and
  has not run on hardware. A pause between the script's last look at the clock and the write itself
  is not seen.
- For the script's own Stop and reads, after replies got out of step: an old reply with the same
  command that comes more than 1 s late, alone, with nothing else after it (see "More that changed").
- Another program, or a person at the arena, that changes a port between the read and the write.
- The watchdog thread (the last resort when the event loop hangs) writes Stop outside this path. Stop
  makes no port an output. The serial write asks, with each write to the device and under one lock
  with it, whether the watchdog has taken the device. The watchdog waits up to 0.5 s for that lock
  and then goes on without it: a system call that hangs longer than that could still write after the
  watchdog's Stops. When a part of a request is out at that moment, the watchdog waits 0.35 s before
  its first Stop, until the controller has dropped that part: `02 FF` and then `01 30` would be read
  as "all on at range 1". What the system took of that part and has not yet given to the device is
  thrown away.
- The guard and the bridge each count the requests they let through. When the bridge finds replies
  out of step, it tells the guard, and from then on nothing is armed or granted on what the
  controller said. One list of requests for both would be simpler; this revision does not have it.
- A build with Digital IO 3 / 4 on a board without them: the rule then asks for their direction, the
  reply says "not there", and the request for Digital IO 1 / 2 is held back. That is a refusal that is
  not needed, not a risk.

The rule is made on the host, from replies that carry no request number. It lowers the risk of two
outputs on one cable and cannot rule it out. What would: a request tag in the firmware's replies, an
interlock in the firmware for boards with loop cables, or passes that give each port one fixed direction.

**More that changed with it.** A PWM record that says Digital IO 3 / 4 are there and outputs ends a grant
for Digital IO 1 / 2. `direct` (the script's own requests) says how a request ended (acknowledged,
refused, no reply, write failed, held back, not known), and the end of the pass uses that, not the text.
A reply belongs to its request there too: a late acknowledgment of an earlier request with the same
command is not taken for the answer to the next one, and a frame that only has the same command is
never taken. When replies are out of step with requests at the end of a pass, the script waits for a
pause of 1 s before its own request and starts afresh: replies that were still on their way have come
by then, and the requests that were open are no longer waited for. Stop is then sent twice, and both
must be acknowledged. (Before, the script took the first frame with the command of its request; an old
acknowledgment of Stop and an old mode record could then stand for "no display is running".) The
script has one request open at a time. A try that gets no reply in time puts replies out of step
(its answer may still come), so the next request, a new try or another command, is written only
after a fresh start, and only the answer to that try counts. For every request of the script, a
reply is taken as the answer only when replies were in step while it was asked: a second frame or
half a frame within 50 ms after the reply makes it "not known", and a Stop or a read is then asked
again after a fresh start. So an old mode record that says "stopped", with the real one behind it
within those 50 ms, does not stand for the state after a Stop, also when an earlier read got no reply.
(A real record that comes later than the waits of the end still gives a false "stopped": round 8,
point 2, open.) At the end, a
panel's table is written again only when the read of it got an answer that could be told (the
table, or a refusal); with no reply, or replies out of step, the read is made once more, and then
the table is left and the report says that what the panel has is not known. A controller that does not stop
sending for 1 s within 4 s is not in step: Stop is still written, its acknowledgment is not taken as
proof, and the report says that the state of the arena is not known. The output rule stays closed
after a fresh start. After the script has set the roles of Digital IO 1 / 2 again, it reads them and
compares (as it did for the direction of 3 / 4). What the pass found before it changed it (mode,
all-on range, roles, direction, PWM period, panel table) is written to `as-found.json` in the output
folder, on a thread of its own; the pass waits up to 0.5 s for the file before it goes on, without
holding the event loop up. It is a note for the person who looks afterwards, not a guarantee: a
write that fails or is late does not stop the pass (it is a note in the report), and the file does
not name the controller (it lies in the output folder of its run). The watchdog thread takes the
serial device before it writes its Stop (see above).

After the sixth review:

- The pause of a fresh start (1 s) counts from the later of the last byte and the moment replies went
  out of step. After a write that failed, the last byte can be seconds old and an old reply still on
  its way. A request of the page that is still open when the script takes the port is waited for
  (1.5 s); then replies are read afresh.
- A trial stands behind a frame position only when its request was written to the device and
  acknowledged, in order. The guard keeps one entry for each trial request that is written and not
  yet answered. A trial that was judged and then dropped (the page closed its port, the script took
  the port, the write was held back) is no trial.
- The firmware record counts only with rows, columns, a sha, a build date and a branch that a build
  can have. A record of zeros, or one of a build made without git, says nothing about the ports.
- A table read that is acknowledged with less than a table page in it is no answer about the panel:
  it is asked once more, and then the table is left.
- When replies go out of step within 2 s after a request that makes a digital port an output or
  drives it, the pass ends at once and its end puts the ports back (Stop alone changes no role). The
  reply the request rested on may have been an old one. The two outputs can be on one cable for the
  time the end needs for its Stop and the role request, about 2 s in the test with a fake controller.
  (When the same happens while the end itself puts an output role back, nothing takes it back: both
  ends stay outputs after the script has ended. Round 8, point 1, open.)
- The end of the pass waits 0.25 s after its reading of the mode record. When a reply came after
  the reading that no open request had asked for, the record is read once more after a fresh start,
  Stop is sent again when it says "running", and the later reading is the one reported.

After the seventh review:

- What ends a trial (Stop, all on, a streamed frame, another trial) ends it at the moment that request
  is written, in the order of the wire. The page's requests of one message are judged before any of
  them is written, so the order of judging is not the order on the wire. Once replies are out of
  step, no trial request that is still open makes a trial.
- A panel's table is written again only when its read gave a table page of the format this script
  knows (or a refusal), and only while replies stayed in step from that read to the request.
- When replies went out of step after the end's reading of the display, and the end put something
  back or read something back (roles, direction, PWM, a panel's table), the report has a failed
  check: what was read back may be the answer to another request.

**Tests.** `tests/test-g6-studio-hw-bridge.py` has 640 checks (501 before). New:

- The guard's three functions that name the side, the read and the verdict, each refusal.
- The bridge on a fake device: the read comes before the request on the wire; its reply does not reach
  the page; "outputs" at the moment of the request; two requests in one message; no reply to the read; a
  reply nobody asked for; replies out of order; the script taking the port meanwhile; a grant that ends
  between a read and a request of one message; the 0.4 s of the page.
- The serial port's backpressure (a device that takes no byte for a while, as the real write loop can):
  a reply "inputs" that comes before the device has taken the bridge's read is not its answer; half a
  reply, a lost device or the script taking the port before the first byte of the request; the same for
  the script's own request at the end of the pass. The write function refuses an output request without
  a pass, and with a pass for another request.
- The real serial write on a pseudo-terminal, with the test as the controller: a reply "inputs" that
  waits in the serial input queue when the bridge writes its read is not taken as the answer, and the
  role is not written. With a serial write that does not look into the queue, the same test shows the
  role written (the fault of the second version, found by the review). On a pipe: a request the device
  stops taking halfway is given up after 0.15 s and its rest is not sent.
- The page's 0.4 s through a write that waits; a late acknowledgment and a refusal with the same
  command; an acknowledgment and a refusal right after it; a Stop acknowledged on its second try; the
  pause after a write that failed; a role that is acknowledged and not taken; records with a wrong
  length or field.
- After the third review: a request with a part out, a pause of 0.3 s, and a device that takes bytes
  again (the rest is not sent); seven output requests in one message, and one that waited behind a
  slow request (none is written later than 0.4 s after it came in); an acknowledgment with the start
  of a second reply in the same bytes; reserved bits, a first firmware record that is too long, a
  record version the script does not know; the end of a pass after replies got out of step, with an
  old acknowledgment of Stop and an old mode record still on their way and the script's first Stop
  dropped (the old replies are waited out, Stop is sent again, and "stopped" is what the controller
  says to the script's own read); the watchdog's word to the serial write.
- After the fourth review: on a pseudo-terminal, the device takes the bridge's read one byte at a time
  and an old reply "inputs" comes in between (it is not the answer, the role is not written; with a
  write that looks into the queue only before the first byte, the same test shows the role written);
  the end of a pass with an old "stopped" record in front of the real "running" one, at every read
  (the end does not say that no display is running), at the first read only (the read is made again
  and says "running"), and with a Stop that works; a controller that never stops sending (Stop is
  written, its acknowledgment is not proof); the real watchdog thread taking the device while a
  write is under way (its three Stops are the last bytes; with a write that does not ask, the same
  test shows the display request after them); a first firmware record that is too long, with a
  second record of another build (no read is made on it); an output request that came in during the
  wait for an earlier connection's reply, and one in two parts 0.6 s apart (not written); the page
  closing its port during the bridge's read and with requests still waiting; more than 64 waiting
  messages; the as-found wait with a disk that does not answer (the event loop keeps running).
- After the fifth review: a mode read without a reply, then an old "stopped" record and the real
  "running" one for its retry (the end does not say "stopped"); the read after a Stop that needed
  two tries gets its own reply; a late answer to a first try is not the answer to the second;
  someone else's panel table after one lost mode reply (left as it is), and a table read without
  any reply (nothing is written over the panel); a "stopped" record that comes before the device
  has taken the mode read (the pass is not armed, all on is held back); a stop of the process
  right after the system took 7 bytes of a request (the rest is not sent); two of three bytes out
  when the watchdog takes the device (it waits 0.35 s; with no wait, the same test shows the Stop
  at once); an output role the device takes one byte at a time while the controller says
  "outputs" (the rest is not sent); what waits when the page closes its port (only Stop is
  written); 17 requests in one message.
- After the sixth review: an old "stopped" record at once and the real "running" one 85 ms later
  (the end reads once more, sends Stop again and says that a display runs); the fresh start after
  a long silence and a failed write (it waits its second, also after an old reply 0.6 s later); a
  page request still open when the script asks; an output request with one byte out when the
  page's time limit ends (the rest is not sent); a held trial that is dropped when the page closes
  its port, with the acknowledgment of the trial before it (no frame position after it); two held
  trials, a held and a timed one, a held one the device took no byte of; firmware records of zeros,
  without rows, sha, date or branch, and the record of the bench controller; an acknowledged table
  read with no page in it; an old "inputs" reply and the real "outputs" one 85 ms later after the
  role was written (the pass ends at once, nothing more of the page is written); two of three
  bytes out when the watchdog takes the device (the unsent rest is thrown away).
- After the seventh review: a held trial and Stop (or all on) after it in one message (no frame
  position is forwarded after them), and Stop with a held trial after it (the trial stands); an
  acknowledgment that comes before the device has taken the trial request; a table page of another
  format; an old reply with the test table and the panel's real table 85 ms later (no table
  request, and a failed check); a role that is acknowledged and not taken, with an old "input"
  record at the read after it (a failed check).
- A model of the controller with the two loop cables on a virtual clock, with the firmware's rule that a
  level request makes an "off" port an output. 400 sequences without faults and 2,500 with faults: a
  refused, slow, late, lost, doubled or cut reply; a request the controller never got; a frame nobody
  asked for; bytes that are no frame; a device that takes no byte for up to 80 ms; a frame nobody asked
  for in that time. Every grant of the pass is given, so that only the rule stands between a request and
  the cable. In no run were both ends of a cable outputs. The test can fail: with the bridge's read taken
  out, the same model finds such runs; so it does when a request counts as open before the device has
  taken it (the fault of the first version, found by the review).
- Outside the suite, 44,000 more sequences with heavier faults, run again on the final tree: none with
  both ends of a cable as outputs. With the fault of the first version put back, 21 of 1,500
  sequences had it. The model takes a request whole and answers after that, so it says nothing about
  the serial write itself; the tests on a pipe and a pseudo-terminal are for that.

| Check (simulated controller only) | Result |
|---|---|
| `tests/test-g6-studio.js` | 502 checks pass (497 before the page's preview change) |
| `tests/test-g6-studio-hw-bridge.py` | 640 checks pass |
| `scripts/studio-smoke/g6_studio_smoke.py` | 197 checks pass (182 before the page's preview change) |
| Simulated pass, every option (`--range 4 --tee --dio 12 --dio-loop --d34 --windows --qwiic`) | 115 passed, 0 failed, 0 skipped (the bridge made 10 reads of its own; replies were never out of order) |
| Simulated pass, the bench options (`--range 3 --strict --tee --dio 12 --dio-loop --no-trigger --expect-build arena-10-10-v2`) | 110 passed, 0 failed, the 3 opt-ins skipped |
| `pixi run test` | 87 of 87 files pass |

**On hardware (2026-12-31, 05:54 and 06:30, nobody at the arena, overnight rules).** Run 6: one plain pass with the
script at `9acc469` and the page with the first preview change (before the fixes of review rounds 9
and 10), on the bench controller (10-10 v2, build
`arena-10-10-v2` of `4e666984`, 20 of 40 panels): `--range 3 --strict --tee --no-trigger --expect-build
arena-10-10-v2 --expect-sha 4e66698 --pattern 6 --expect-qwiic AS7343`. **107 passed, 0 failed, 3 skipped**
(digital outputs, Digital IO 3 / 4 with PWM, the window-table test: not asked for), the same counts as
run 2 of that night with the script before the rebuild. 5,150 reads and 476 other requests of the page before the reconnect check,
none brighter than range 3 (6 all on, 4 patterns, 3 streamed frames); no line in the wire log about
replies out of step, a held request or a doubt. As left: Stop acknowledged, no display, Analog Out 0 V,
mode, range and roles as found (Digital IO 1 and 2 `in_trigger`, 3 / 4 inputs); the controller did not
restart. What this shows: the rebuilt bridge and end of the pass work on the ordinary path of a plain
pass. What it does not show: the output rule (no request under it was sent), the window table, any of
the fault cases of the reviews. Record: `g6-studio-hw-10-10-2026-12-31-run6-rule` in the notes folder
(`report.md` SHA-256 `172b4d6b06dcd159…`, `wire.log` `66a2f1e2a55050a6…`).

Run 7 (06:30): the same pass with the final page of that night (the hold mark, the source check, the
retry), after the firmware session had flashed the controller: build `arena-10-10-v2` of `eea938a9`
(2026-12-31), `--expect-sha eea938a`. **107 passed, 0 failed, 3 skipped**, the same checks as run 6;
5,137 reads and 429 other requests of the page before the reconnect check, none brighter than range 3; holding and stepping a frame from the
card is in it; no line about replies out of step. As left: as after run 6. Record:
`g6-studio-hw-10-10-2026-12-31-run7-eea938a` (`report.md` `cb129920fc8998b5…`, `wire.log`
`c76b9d56e2239076…`).

**Runs 8 and 9 (2026-12-31, 09:19 to 09:23, Michael at the arena, `--attended`).** The same script and
page (`4eb357f`), the same build (`arena-10-10-v2` of `eea938a9`) and the options of run 7, each with one
opt-in. The cabling was as on 2026-12-30 (Digital IO 1 to 3, 2 to 4, the tee, the AS7343), with the
board's jumper from Digital IO 2 to the panels' trigger line in place.

| Run | Opt-in | Result | What it did |
|---|---|---|---|
| 8 | `--dio 12 --dio-loop` | 118 passed, 0 failed, 2 skipped | Digital IO 1, then 2, as output: HIGH, then LOW, accepted and read back; Digital IO 3 and 4 (inputs) followed through the cables; both roles back to `in_trigger`. The bridge made 6 reads of its own (the other end of the cable, before each request that makes a port an output or drives it). The page sent 6,176 reads and 682 other requests. |
| 9 | `--d34` | 117 passed, 0 failed, 2 skipped | Digital IO 3 / 4 as outputs; Digital IO 3 HIGH, then LOW; then PWM 25 % at 500 Hz on Digital IO 3 (the port cabled to Digital IO 1) and Digital IO 4 LOW, as the controller's PWM record reports them: the waveform was not measured at a connector. PWM off again with the period as found (1000 us); direction back to inputs. The bridge made 4 reads of its own. The page sent 5,789 reads and 580 other requests. |

The request counts in this table are the page's requests, from the guard's final counters in
`observations.json` (reconnect check included). They are not all requests on the wire: the bridge's own
reads (6 and 4) and the script's requests after it took the port (its Stop and the reads of the end
check) are not in them. Counted in the wire logs by the review, the totals are 6,183 reads and 683
other requests in run 8, and 5,795 and 581 in run 9. The report's own check line is written before the
reconnect check and is 49 reads lower than the page's final count (6,127 and 5,740). The figures given
above for runs 6 and 7 are of that earlier kind: the page's final counts are 5,198 and 5,187 reads (476
and 429 other requests), and the wire totals 5,199 and 477, and 5,188 and 430.

In both: no display request on the wire was brighter than range 3, no line in the wire log about
replies out of step, a held request or a doubt, the controller did not restart, and at the end Stop was acknowledged, Analog Out
was at 0 V and the mode, the all-on range (6, as the bring-up session had left it) and the roles were as
found. All on in 2P imaging with the jumper in place and nothing connected to give a trigger (Digital
IO 2 and its cable partner Digital IO 4 were both inputs): the median of the sampled supply current,
after settling, was within the pass's limit above the stopped level. The limit was 254 mA in run 8 and
256 mA in run 9 (the running display's share plus 15 % of the LEDs' share plus 20 mA); these are the
limits, the report of a passed check does not give the measured rise. The check bounds that median, not
a short rise, and the pass does not record edges on the trigger line, so "no trigger" means that none
was given on purpose. Nobody measured the light. What this
shows: the output rule lets the ordinary sequence through on hardware, ten requests under it in two
passes, and reads the other end of the cable before each request of these classes (`Guard.output_side`): for
Digital IO 1 / 2 an output role (`0xAC` with a role code of 2 or more) and a level (`0xAA` on port 1
or 2); for Digital IO 3 / 4 the direction "outputs" (`0xAE` with 1), a level (`0xAA` on port 3 or 4)
and a PWM duty that is not 0 (`0x92`). It makes no read before a role that is no output, the direction
"inputs", PWM off or the period alone. **PWM off is in that second list and is not "released":** with
a duty of 0 Digital IO 3 / 4 stay outputs and drive LOW until their direction is changed, so the rule
as built treats a driven LOW as no output there. In run 9 the two requests were 0.3 s apart (PWM off
written at 75.63 s, direction to inputs at 75.94 s: the host's times in the wire log, not a
measurement at the pins). The script's own put-back at the end of the pass had nothing to do in either
run: `put_back` and `not_put_back` are empty in both `observations.json`, and the end checks passed
(roles, direction, PWM off and its period as found), because the page had put everything back. So
putting outputs back after a pass that was interrupted has no evidence on hardware. What it does not show: that the rule keeps two outputs off one cable. None of the fault cases
of the reviews was in these passes (a reply out of step, a restart, a port changed behind the pass), and
the five open points of round 8 stay open. The firmware's own README at `eea938a9` ("Replies, and what
ends a pattern upload") says that a reply can be lost when the host does not read. The measurement behind it was made on
this controller on 2026-12-31 with the build of `4e666984` and a flood of queries written in one piece,
which is not the traffic of these passes: it shows that the limit is real, not how often it occurs
here. That bears on (a) under "What the rule rests on" more than another pass
without a fault does. Records in the notes folder:
`g6-studio-hw-10-10-2026-12-31-run8-dio-eea938a` (`report.md` SHA-256 `648d371d88b2d3fb…`, `wire.log`
`2cce452095b7093d…`) and `-run9-d34-eea938a` (`b2e80c482b949446…`, `62bc6ef1673f0d2a…`).

**Which pass ran on which build.** 2026-12-30 ("Bench runs of 2026-12-30"): the firmware of that day,
named there. 2026-12-31 runs 1 to 6: `arena-10-10-v2` of `4e666984`. Runs 7 to 9: `arena-10-10-v2` of
`eea938a9`, whose one change is that an LED scan is refused during the start-up panel scan; the page
offers no LED scan. With `--windows`, and with `--dio` and `--d34` in one pass, nothing has run on
`eea938a`.

**Review.** Codex reviewed the working tree (standard and adversarial). Round 1 was on the first version
of the one path: "request changes" in both, with two cases reproduced against a fake serial device in
which both ends of a cable became outputs. Both were at the serial write under backpressure: a reply that
came before the device had taken the bridge's read was taken for its answer, and the script's own request
at the end of the pass skipped the check before the first byte. It also found that a grant that ended no
longer stopped a write, that a firmware record of zeros was accepted, that the report said "written" for a
write that failed, and that the model applied every write at once. All of these are changed as described
above, each with a test.

Round 2, on those fixes: "request changes" in both again, with three cases reproduced on the real serial
write. (1) Bytes that waited in the system's serial input queue when the bridge wrote its read were taken
as its answer: a stale "inputs" there, and the real "outputs" 120 ms later, made Digital IO 1 an output.
(2) The page's 0.4 s ended with the read; the write could still wait and go out at 0.65 s. (3) The
script's own requests took any frame with the same command as the answer, so a late acknowledgment hid a
refusal. It also found that a request the device stops taking halfway could have its rest read as new
requests, that `as-found.json` was written in the event loop with failures hidden, and that records
longer than expected were accepted. All of these are changed as described above, each with a test.

Round 3, on those fixes: "request changes" in both again. Reproduced: (1) the limit for a request with a
part out was asked only when the device took no byte, so a rest could still go out after a pause in
which the script did not run; (2) the page's 0.4 s started when the bridge got to a request, not when it
came in, so a request that waited behind another one, or the later ones of a long message, went out
after the page had given up; (3) the look into the input queue after the last byte of a request (added
after round 2) could throw away a prompt, real reply, also a Stop acknowledgment: that one was a fault
this revision had added, and it is taken out; (4) an acknowledgment with the start of a second reply
in the same bytes counted as done; (5) reserved bits and an unknown record version were accepted; (6)
at the end of a pass, after replies had got out of step, an old Stop acknowledgment and an old mode
record could be taken for the answers to the script's own requests, and the report then said "no
display is running" while one ran. That last one was in the script before this revision; it matters
for every pass, also without `--dio` and `--d34`. All six are changed as described above, each with a
test.

Round 4, on those fixes: "request changes" in both again. Reproduced, with fake devices, a pipe and a
pseudo-terminal: (1) the device took the bridge's two-byte read one byte at a time, an old "inputs"
came into the input queue between the bytes, and Digital IO 1 became an output while 3 / 4 were
outputs (the queue was read only before the first byte); (2) at the end of a pass an old "stopped"
record and the real "running" record came together, the script took the first, and the report said
"no display is running" with zero failures (the check for a second frame was made for output requests
only): this one is in the script since before this revision and matters for every pass; (3) the
watchdog's latch was asked before the look into the input queue, so a write that was under way could
still go out after the watchdog's three Stops; (4) a first firmware record that was too long said "no
such ports" without being kept, and the reply to the bridge's own read then became the record it was
compared with; (5) the page's 0.4 s started only after the bridge's wait for an earlier connection,
and a request in two messages took the time of the second; (6) the script counted as in step again
when its 4 s ran out without the pause of 1 s; (7) the wait for `as-found.json` held the event loop
for up to 0.5 s; (8) requests of a page that had closed its port were still written, and the list of
waiting messages had no limit. All eight are changed as described above, each with a test.

Round 5, on those fixes: "request changes" in both again. Reproduced, with fake devices and a pipe:
(1) a mode read without a reply left its request open, and at its retry an old "stopped" record and
the real "running" one each matched one open request, so the end again said "no display is running"
with a display on; (2) such a left-over request put the reply to the next command out of step, a
panel's table then counted as "not readable", and the end wrote the pass's table over someone
else's; (3) the guard counted a mode record that came before the device had taken the read, so the
pass could be armed on it (the bridge had seen that it was out of step and did not say so to the
guard); (4) the time a part of a request was out was taken after the write, so a stop of the process
right after it was not seen; (5) the watchdog's Stop, written right after two bytes of "all on at
range 3", was read by the firmware as "all on at range 1"; (6) an output request whose pass ended
while the device had taken a part of it was still finished; (7) all on and Analog Out that waited
when the page closed its port were still written; (8) one message could hold half a million
requests. (1), (2), (3) and (5) matter for every pass, also without `--dio` and `--d34`; (1) and (5)
are older than this revision. All eight are changed as described above, each with a test.

Round 6, on those fixes: "request changes" in both again. Reproduced with fake devices: (1) with a
part of an output request out, only the bridge's own pass was asked again, so the rest was still
written after the page's time limit, after the page had closed its port and after the grant had
ended; (2) the pause of a fresh start was counted from the last byte, which can be seconds before a
failed write, so an old "stopped" record that came 0.96 s after the failure stood for the state
after Stop; (3) a held trial that was judged and then dropped (the page had closed its port) counted
as asked, the acknowledgment of the trial before it made it "live", and a frame position was let
through with no trial of the pass behind it (the controller shows such a frame at the range stored
in the file); (4) two equal firmware records of version 2 and zeros were taken as "this build has
no Digital IO 3 / 4"; (5) an acknowledged table read with no page in it counted as an answer, and
the end wrote the table found over someone else's; (6) an old reply at once and the real one 85 ms
later (after the 50 ms in which a second reply is waited for): Digital IO 1 became an output with
3 / 4 as outputs, and the end said "no display is running" with a display on. (2), (3) and the
second half of (6) matter for every pass. (1) to (5) are changed as described above, each with a
test. (6) is narrowed, not closed: the pass now ends at once when replies go out of step within
2 s after an output request, and the end reads the mode record once more when a reply nobody asked
for came after its reading; a reply that is more than a second late, with no request open and
nothing after it, can still stand for an answer. That is the limit of replies without a request
number.

Round 7, on those fixes and on the page's pattern preview (see "Pattern preview and a running
display"): "request changes" in both. Reproduced: (1) a fault that the fix for (3) of round 6 had
brought in, not in `a691838`: a held trial and Stop in one message left the trial standing (the
whole message was judged before its first request was written), and the frame position after them
was forwarded; the simulated controller then showed the pattern at the range stored in the file,
range 0, with a floor of 3; (2) an acknowledgment that came before the device had taken the trial
request made the trial stand; (3) an old reply with the pass's test table at once and the real
table 85 ms later, or a full table page of another format: the end wrote the table found over
someone else's and reported no failure; (4) a role that was acknowledged and not taken, with an
old "input" record at the read after it: reported as put back; (5) the page did not tell the
refusal of the stream read ("status=10", the read path of Windows and Linux), and the browser
check did not require that the refusal itself was seen. All five are changed, each with a test.
Named and not changed: after an old "inputs" reply has let an output through, both ends of a
cable are outputs until the end has sent its Stop and the role (1.8 s in the review's
measurement); an old "stopped" record with the real one 0.4 s later still gives "no display is
running" (later than every wait of the end); the watchdog goes on after 0.5 s without the lock of
the serial write; the list of open requests has no limit.

Round 8 (the last of that night; the tree of round 7 with its fixes, 4,493 lines of diff): "request
changes" in both. **Nothing of round 8 is changed in the script; all of it is open.** Reproduced with
fake devices and the real bridge and end of the pass:

1. While the end of the pass puts an output role back (Digital IO 1, with Digital IO 3 / 4 still
   outputs), an old "inputs" reply at once and the real "outputs" one 85 ms later: the bridge sees it
   and the pass reports two failed checks, but nothing takes the role back. Both ends of the cable
   stay outputs after the script has ended. Only with `--dio` or `--d34`.
2. A Stop that does not work, an old "stopped" record at once and the real "running" one 0.4 s
   later: the end reports "no display is running" and no failed check. The end waits 50 ms for a
   second reply and reads once more after 0.25 s; the bridge's own limit for a reply is 1.5 s. This
   is in a plain pass too. It needs a controller that sends an old reply twice, which the hardware
   logs do not show (29,364 requests, never more than one open).
3. A table request that rests on a read is held when replies go out of step before the write, but
   not when the serial write itself takes in the contradicting reply right before the first byte.
   And a full table page with a failed panel status still counts as "heard", so the table found
   is written over a table the pass did not set. Only with `--windows`.
4. A frame position with one byte out is finished after the refusal of the position before it has
   ended its trial: the "give up the rest" check is on output requests only. The pattern then
   shows at the range stored in the file. In a plain pass too.
5. The lists of open requests (bridge and guard) have no limit, and the guard copies its list of
   trials at every trial; the model's stray replies come within 30 ms, inside the bridge's 50 ms
   wait, so its 44,000 sequences say little about (1) and (2); `as-found.json` names no controller.

None of the five is new against `a691838` (the commit before this revision): that script wrote
without any of these checks. The review's advice stands as after round 5: one request on the wire
at a time with one list of requests, passes with one fixed direction a port, a table put back only
over the pass's own test table read just now, and in the firmware an interlock for boards with
loop cables and a request number in every reply. That choice is Michael's (morning queue,
2026-12-31).

Not changed after round 4 (the review's words, shortened): `direct` gives its result in a return value
and a state field (one result would be cleaner); the bridge keeps related facts in several fields with
different lifetimes; the time constants (50 ms, 0.15 s, 0.4 s, 1 s) stand for assumptions about the
firmware, the system and USB that have not run on hardware; the model with the virtual clock takes
requests whole and uses a page limit of 5 s, so it says nothing about writes in parts; the end of the
pass has one time limit of 40 s for everything it puts back; `as-found.json` is a note, not a
guarantee. The review's own view: a firmware interlock for boards with loop cables is the strongest
answer, and passes with one fixed direction a port until then. Round 5 adds: the bridge should allow
one request on the wire at a time for the page too (the hardware logs never had more than one), with
one list of requests for bridge and guard; the page's 0.5 s and the bridge's 0.4 s are two clocks,
and a stop of the script's process between them is not seen. Round 6 adds: the end still writes
the table the pass found over a panel whose table read is refused or says "not in force" (the review
would write it only over the pass's own test table, read just now); the lists of open requests and
of trace lines have no limit; a part of a request that was given up is in the trace as an error
text, not as bytes.

**`--attended`.** Still required for `--dio` and `--d34` on a real controller, each on its own. Michael's
answer for the night of 2026-12-31 allowed digital outputs with nobody at the arena, and the planning
session left it to this session whether the script is safe enough for that. It is not: the first, the
second, the fourth, the sixth and the eighth round of review each found a way to two outputs on one cable, the
third, the fifth and the seventh found more faults around it, and the rule cannot rule that out from the host (see above). `--dio` and `--d34` were not run that
night (the plain passes of 05:54 and 06:30 sent no request under the rule). They ran once each the next
morning with Michael at the arena (runs 8 and 9 above), which is the first time the rule had requests
to pass on hardware.

**What became of "Left open" items 11 to 17 of revision 12.**

- 11 (a second reply at the end of the pass was not used), 12 (an unanswered read of the firmware record
  did not hold a request back) and 13 (the script noted the build before it took the port): closed. The
  end of the pass uses the same path as the page, the bridge waits for every open reply before its own
  read, and it reads the record at the moment of the request.
- 14 (a refused request and a frame position after it in one message): open, unchanged. A frame position
  is not under this rule.
- 15: a PWM record that says "outputs" now ends a grant for Digital IO 1 / 2, and the serial write now
  asks whether the script has taken the port. A grant still does not end with time; the rule does not
  rest on it.
- 16 (the watchdog puts nothing back): open. New: `as-found.json` says what the controller had.
- 17 (the note "the pass sent a table"): open, unchanged.

## Pattern preview and a running display (2026-12-31)

Found by the simulator session on the simulator that is built from the firmware (planning session,
03:28; `overnight-findings-2026-12-31.md`, point 1): with a test frame or a pattern showing, a click on
a pattern made the page read the file with `0x8C`. The firmware refuses that while a display runs
(status 10, "Stop display first"; the stream read `0x84` is refused the same way), and the page showed
"No preview: pattern read failed at byte 0: Stop display first". The page's own simulated controller
always answered `0x8C`, so the checks here did not see it: with the page at `a691838`, 3 of the 182
browser checks failed on the firmware-built simulator.

What changed:

- the hand-written simulator (deleted 2027-01-01): the simulated controller refuses `0x8C` while a display runs, with the
  firmware's status and text, and counts the refusals.
- `g6_studio.html`: while the page knows that a display is on (its own frame or pattern, or
  "running" in the mode record), a selected pattern shows its record (frames, levels, size, range)
  and the line "No preview while the display is on: the controller reads a pattern file only with
  the display stopped. Press All off, then click the pattern again (or press Enter in the list)." No
  file request is sent. A
  display the page did not know of (another program) is told by the refusal itself, from the block
  read ("Stop display first") and from the stream read ("status=10"), with the same line. A pattern
  selected while a protocol runs shows "No preview while a protocol runs. Click the pattern again
  after the run (or press Enter in the list)."
- **The page stops nothing and reads nothing on its own**: no automatic Stop, and no automatic read
  after All off. A display that is on when the pattern is selected and is stopped while the
  pattern's record is still being read does not start a read either. Whether the page should read
  the preview by itself when the display stops is asked of Michael (morning queue, 2026-12-31, the
  simulator session's line of 03:56).
- The retry is a click on the selected pattern or Enter in the list. It reads again whenever the
  selected pattern has no preview and no read is under way (so also after a record read that
  failed). After a Stop or All off that the controller acknowledged, and after a protocol run whose
  last Stop was acknowledged, the page takes the display as dark at once and does not wait for the
  next status poll. On firmware without modes the page uses the health record's "display active".
- A pattern with more panel rows than the controller drives is streamed from the bytes of the
  preview (firmware without feature bit 17). When the preview was not read for this reason, Play
  and Show frame are refused with a line that names it.

**A fault that this uncovered, older than the change (found by the review of the page change, fixed).**
With a frame held from the browser, the user selects another pattern and then the held one again
while the display is on: the page has no file. Show frame then ended the browser's hold first and
was refused afterwards, and the next move of the frame slider sent a frame position (`0x70`) to
the controller. The controller has no trial then (a streamed frame ends it), so it showed the
pattern it had opened last at the range stored in that file, range 0 in the review's run: another
pattern, brighter than selected. The page at `a691838` has this fault; its simulated controller
answered the read and hid it. Now Play and Show frame check their source before anything is
touched, and a hold remembers where its frames come from: a hold from the browser is never
stepped with a frame position (the slider says so when the source is gone). The browser check
for it fails with the old order put back.

**A held pattern ends with the next display request (found by the last review, round 10; changed).**
Two faults that the page at `a691838` has too, and one that the first fix above had brought in:

- Stop pressed while Show frame was under way: the page sent the trial, the Stop went out, and the
  frame position followed it (`0x08`, `0x30`, `0x70`). The controller then showed the file at its
  stored range, with the page saying "no display". The same with Stop while positions of the
  slider were waiting.
- The first fix read the browser's source before it waited for the player's last frame. A
  disconnect and a new connection during that wait sent the frame to the new connection.
- A click on the held pattern for its preview set the frame slider to 0 while the arena held
  another frame.

Now a hold carries a mark: the connection and the session's count of display requests right after
its last request was queued (`session.displayCommandCount`, which counts Stop, All off, all on, a
trial, a streamed frame and a frame position from every sender). A request of the hold (a frame
position, or a frame from the browser) is checked against the mark, queued and counted in one
step; when anything else changed the display or the connection, it is not sent and the slider says
so. Show frame checks after every wait (Stop count, connection, then the mark after the trial)
and takes its route and its source after the wait, not before; it and Play refuse a pattern whose
record is not read. The slider keeps its frame for the same pattern and comes back at the held
frame. Of the three new browser checks for this, the one for Stop during Show frame fails with
the mark taken out; the ones for Stop during slider steps and for the reconnect pass either way on
the simulated controller (it answers too fast for the race), so they show the ordinary case only.
**These last changes were not reviewed again** (ten review runs that night).

Checked: `tests/test-g6-studio.js` 502 of 502 (the refusal and the answer after All off on the
simulated controller; the page's test for the refusal against the error texts of both read paths);
`scripts/studio-smoke/g6_studio_smoke.py` 197 of 197 (selection with a test frame showing: record,
line, no file request; All off alone reads nothing; the click reads the preview; a display started
behind the page: exactly one refusal, the line, and the preview after All off and a click; a
pattern selected during a protocol run, and Enter right after the run; the frame held from the
browser as above: no file request, Show frame refused with nothing sent, the slider steps from the
browser, sends the next frame and no frame position; Stop pressed while Show frame is under way;
Stop pressed while the slider steps; a reconnect while Show frame waits for the player).

**Review.** Codex reviewed the change with the hardware script in rounds 7 and 8 (the stream read's
"status=10" and the pattern selected during a protocol came from there) and on its own (round 9,
825 lines of diff): "request changes" in both. Round 9 found the held-frame fault above, a download
that started without a second click when All off came while the record was read, a first click
after a run that did nothing until the next status poll, a retry lost after a failed record read,
"Press All off" shown when a run had started during the read, and no retry by keyboard. These are
changed. Round 10 (1,004 lines of diff, the tree with those fixes): "request changes" in both, with
the three points of "A held pattern ends with the next display request" above; changed, not
reviewed again. Named and not changed: a preview read that is under way is not ended when another pattern
is selected or a run starts (the session has no way to cancel a read; a file of 1 MiB is 5,699
block requests); on Windows and Linux a stream read holds the link for its length, also before a
Stop; the refusal is told from the error text, because the session's error carries no status
number (`js/arena-session.js` is a shared module); the unit checks for it read the page's source;
the size limit of 1 MiB rests on the pattern's record; the bytes of a file whose preview could not
be drawn can still be streamed; what the page takes as "display on" is its own memory plus a poll
once a second, so a display that another program stops is "on" for the page until All off; the
hold is kept in several fields (one record would be cleaner); a button "Read preview" would be plainer
than the second click (a layout change, left for Michael's layout review). The review also asked
to move the history of the hardware script (revisions 12 and 13) out of this table into a report
of its own; not done here.

On hardware: run 7 above used this page (a plain pass: the preview is read with the display off, a
frame is held and stepped from the card). Not checked: the refusal on the board. No pass selects a
pattern while a display runs, and no bench slot was used for it; the firmware's own test
`tests/test_pattern_block.py::test_block_refused_while_display_active` has the case. The stream
read path (Windows and Linux hosts) is checked by its error text only: the simulated controller
answers block reads only. Arena Studio reads pattern files through the same session calls;
whether it stops the display before a read was not looked at, and it was not changed.

## The command frame (wire format version 2), 2026-12-31

Decided on 2026-12-31: the new boards get a new wire form (the command frame), and G6 Studio has its
own copy of the code that writes a command and reads a reply. Arena Studio is not changed. The work is
on the branch `claude/g6-studio-frame-86bf13`, in two steps. **The page of this branch speaks the frame
only: it cannot talk to a controller on today's wire form. The fall-back in today's form is `4eb357f`
(the page) and `ecf2900` (the same page with its own link, today's bytes).**

### Step 1: its own link, and one place for the wire form (`ecf2900`, today's form)

- `js/g6-studio-frame.js` (page) and `scripts/studio-smoke/g6_studio_hw_frame.py` (hardware pass) are the
  only two files that know how a command and a reply look on the wire. Everything above them (the shared
  wire encoders, the session, the runner, the simulated controller, the guard of the pass, the tests)
  passes commands and replies around in one fixed layout, the "command form" `[length, opcode,
  arguments]` and the "reply form" `[length, status, opcode, payload]`.
- `js/g6-studio-link.js` is G6 Studio's own link. It is made from the shared `js/arena-link.js` by
  `scripts/make-g6-studio-link.js` (the shared file is not changed; the text of the part that is replaced
  is pinned by a check sum, so a change of the shared link there stops the generator until somebody has
  looked at it). The shared session takes it through its `LinkClass` option.
- No change of behavior. Hardware run 10 (2026-12-31 09:59, build `arena-10-10-v2` of `eea938a`, today's
  form, range 3, no digital port made an output): 112 passed, 0 failed, 3 skipped (the three options not
  asked for). Record: `g6-studio-hw-10-10-2026-12-31-run10-own-link` in the planning notes folder.

### Step 2: wire format version 2

Built from `command-frame-spec-v2-2026-12-31.md` (firmware session; Michael's decision of 12:03, text of
12:30). Versions 1 and 1a were built here first and never ran on a controller; nothing of them is left.

A frame, both ways, before escaping: `F5`, length (2 bytes), request number, opcode, body,
CRC-16/CCITT-FALSE. Behind the marker every `F5` is sent as `F6 01` and every `F6` as `F6 02`, so an
`F5` on the wire is always the start of a frame. Reading has three rules and none has a time in it: drop
bytes until an `F5` (an `F5` also ends an unfinished frame); `F6` before a byte other than `01` and `02`
ends the frame; a length of 0 or above the limit ends the frame, and a whole frame is taken when its
check sum is right. A reply is the answer to a command when its request number and its opcode are that
command's; every other frame is dropped.

| What | Where | How it is checked |
|---|---|---|
| The frame: build, escape, read, limits (8125 / 255 / 4110), retired commands (`84`, `8A`, `85`, `E0`) | `js/g6-studio-frame.js`, `g6_studio_hw_frame.py` | The spec's vector file is a test in both languages (`tests/fixtures/g6-command-frame-vectors-v2.json`, pinned by its SHA-256): 24 frames, 19 sequences for a controller's reader, 6 byte streams for a host's reader, each also a byte at a time. The two builders are compared request by request |
| The link: request numbers 1 to 255 from a random start, one command at a time, a reply with another number or opcode dropped and counted. The bytes received go to one reader that keeps the unfinished frame (no receive buffer; 1 MiB of markers in front of a reply is read in well under a second). Old input is forgotten at the open: the open is done when 20 ms brought no byte, at the latest after 2 s. Until then the link is not connected, nothing is sent, a second Connect waits for the first, and half an old reply is dropped with the rest | `js/g6-studio-link.js` (generated) | `tests/test-g6-studio-link.js` |
| The simulated controller: reads frames by the three rules, answers with the request's number, refuses the retired commands, a command of more than 255 bytes, a block read whose body is not 8 bytes and one that starts past the end of the file, does not run a command with number 0, counts as `9C` says, gives at most 4096 bytes for a block read with a 16-bit length | `js/g6-studio-frame.js` (`byteStream`), the hand-written simulator (deleted 2027-01-01) | `tests/test-g6-studio-frame.js`, `tests/test-g6-studio.js`, the browser smoke |
| Structured replies: the frame file gives every reply as its fields (status, opcode, payload of any length up to the reply limit), and a request sent with `{ structured: true }` gets them. Without it a request gets the reply form as before, and a reply above 253 payload bytes is rejected | `js/g6-studio-frame.js` (`replyFromFrame`), `js/g6-studio-link.js` (generated) | `tests/test-g6-studio-link.js` (a 492-byte payload, the 16-bit length on the wire, a refusal with its text, a long reply with another number or opcode) |
| G6 Studio's own block reader (`GW.readFileBlocks`): a file in blocks of `GW.BLOCK_BYTES` = 480 (the most a request may ask for is `GW.BLOCK_BYTES_LIMIT` = 4096; the reply limit of the reader stays 4110), each reply checked for its index, its offset and the card's generation. A size limit that is checked on the first block, before any memory is taken; a question before every request and after every reply whether the read is still wanted; a time limit a request | `js/g6-studio-wire.js` | `tests/test-g6-studio.js` (whole files at 480 and 4096 against the simulated controller through the frame file both ways; the limit, the cancel, a wrong index, a wrong offset, a changed card, a short block, a refusal, no reply) |
| The page: a pattern preview is read with that reader on every computer, and only when the controller's feature list has the block read (bit 13). It is limited to 1 MiB, and a click on another pattern ends the read of the first at its next block. A notice when the controller does not answer in this form, and nothing else is sent then | `g6_studio.html`, `js/g6-studio-core.js` | `tests/test-g6-studio.js`, browser smoke |
| The hardware pass: the request numbers on the controller's side are the bridge's. A page request is written with the bridge's next number (1 to 127), and its reply goes back to the page with the page's own number. The bridge's own reads for the output rule, every request of the script, and Stop and a trial of the page have the numbers 128 to 255, each one once with one opcode in a pass. The guard takes the page's block read in both lengths of the command form (8: a block of at most 255 bytes; 9: the 16-bit length), and a reply of 492 bytes goes to the page whole | `g6_studio_hw_bridge.py`, `g6_studio_hw_guard.py` | `tests/test-g6-studio-hw-bridge.py` |

Checked on 2026-12-31 (the last full run: 14:03 to 14:14, on the tree with the block reader), **without hardware**. The bench build is in today's form; the firmware session
ran its new-frame build (`a67f2ce`) on the bench for its own tests from 12:24 to 12:28 and flashed
`eea938a` back. The first pass of G6 Studio on a controller in this form is hardware run 11, below.

| Check | Result |
|---|---|
| `tests/test-g6-studio-frame.js` (the vectors, the reading rules, the simulated controller's reader) | 323 of 323 |
| `tests/test-g6-studio-link.js` | 113 of 113 |
| `tests/test-g6-studio.js` | 534 of 534 |
| `tests/test-g6-studio-hw-bridge.py` (guard, bridge, end of a pass, the random model of the bench) | 752 of 752 |
| Browser smoke (`g6_studio_smoke.py`) | 197 of 197 |
| Simulated hardware pass, every option (`--range 4 --tee --dio 12 --dio-loop --d34 --windows --qwiic`) | 116 passed, 0 failed, 0 skipped |
| Simulated hardware pass, the bench options (`--range 3 --strict --tee --dio 12 --dio-loop --no-trigger --expect-build arena-10-10-v2`) | 111 passed, 0 failed, 3 skipped |
| `pixi run test` | 89 of 89 files (326.5 s) |

**Against the firmware itself, without a controller** (2026-12-31 13:00 and 13:45; at 14:01 with the block reader, the numbers below): the simulator session built the
firmware (`c4102ae`, host link version 2) to WebAssembly (`arena-sim-c4102ae` in the shared notes folder).
The page's link, its frame file and the shared session with the boot gate ran against it in Node: Connect
ends ready; feature bits 20 and 13 are set; firmware version and mode record decode; all on at range 3 and
Stop; a refused command with its text; a command with `F5` and `F6` in its body; pattern 1 read in 443
blocks of 184 by the shared session's reader, every one of its 81,338 bytes equal to the file; the same
file with G6 Studio's own reader in 170 blocks of 480 and in 20 blocks of 4096; a file above the size
limit refused after one request; a file the card does not have, with the firmware's own text; a streamed
frame with every block byte `F5`; the link counters (version 2: 648 commands run, no bad or unfinished
frame, no refused command, no byte and no reply dropped); the retired raw download refused by the link
before anything is written. 23 of 23.
The script is `g6-studio-frame-v2-2026-12-31/page-stack-vs-firmware-sim.js` in the planning notes folder
(it needs the simulator's folder, so it is not a test of this repo). This is the first check in which the
other side was not written by the author of the page's side.

What these do not show: Chrome's own Web Serial path with the new link, and the page itself (its
buttons and views) against the firmware simulator: the browser smoke and the simulated hardware pass
use this repo's own simulated controller. A real controller over USB: hardware run 11, next.

**Hardware run 11** (2026-12-31 14:15 to 14:17, Michael's bench offer of 14:00 and his "Yes leave both"
of 14:05; nobody asked to stay, so the limits for an empty room applied): the first time the page talked
to a controller in this form. Board 10-10 v2, 20 of 40 panels, firmware `5f83de0` (branch
`claude/fw-command-frame`, feature list `0x1FFFFF`, bit 20 set), page at `6f4cf49`. Options:
`--range 3 --strict --tee --no-trigger --expect-build arena-10-10-v2 --expect-sha 5f83de0`.
**105 passed, 0 failed, 4 skipped** (the opt-ins not asked for: Qwiic, Digital IO 1 / 2 as outputs,
Digital IO 3 / 4 with PWM, window tables). Run 10 had 112 checks: its Qwiic sensor (2) is not asked for
here, and the all-on range found was 3 already, so the 5 checks of putting it back did not apply.

| What | Read |
|---|---|
| Connect | the session reports ready; build named `arena-10-10-v2` from the board id and features; bit 13 and bit 20 seen |
| On the wire | 5122 reads and 33 other requests of the page. No request without a reply, no reply that answered no open request, no byte that was not part of a frame, no frame the controller sent unasked |
| Displays | 6 x all on, 4 x pattern, 3 x streamed frame; none brighter than range 3; no late or skipped frame |
| Pattern preview | `bringup_06_bank_cycle_4f.pat`, 32,522 bytes, read with G6 Studio's own reader in 68 blocks of 480 (0.31 s), drawn with lit pixels |
| Analog Out to Analog In 1 and 2 (tee) | five levels, both inputs on a straight line within 3 mV |
| A protocol run | finished, every step in the log, none refused |
| End | Stop acknowledged; no display running; supply current at the stopped level; Analog Out 0 V; mode, all-on range and Digital IO roles as found (Digital IO 1 was an output when the pass began and was left so); the controller did not restart; Disconnect and Connect again work |

Record: `g6-studio-hw-10-10-2026-12-31-run11-frame-v2` in the planning notes folder. What it does not
show: Chrome's own Web Serial path (the page talks to the pass's bridge), any digital port as an output,
window tables, Qwiic, an upload, and the link under faults (a lost byte, a restart of the controller).

**Hardware run 12** (2026-12-31 17:21:57 to 17:23:29; Michael at 17:17: "bench is open", his "Yes, allow
it" of 15:14 for the outputs; nobody at the arena, no `--attended`): the first digital outputs on the
frame. Same board and firmware `5f83de0` (the controller had not restarted since about 14:03), page at
`ae5556c`. Options: `--range 3 --strict --no-trigger --dio 12 --dio-loop --expect-build arena-10-10-v2
--expect-sha 5f83de0`. **106 passed, 0 failed, 4 skipped** (not asked for: Qwiic, Analog Out, Digital IO
3 / 4 with PWM, window tables).

| What | Read |
|---|---|
| The gate | "nobody is at the arena": the feature list the script read on the wire has bit 20, so the outputs rest on the request number of each reply |
| Digital IO 1 | Output, HIGH then LOW accepted; the page reads back "output, HIGH" and "output, LOW"; Digital IO 3 (input, loop cable) follows HIGH, then LOW; the role is put back as found |
| Digital IO 2 | the same, with Digital IO 4; the role is put back as found (trigger input) |
| The bridge's own reads | 7: the other end of the cable, right before each request that makes a port an output or drives it |
| On the wire | 5079 reads and 35 other requests of the page. No request without a reply, no reply that answered no open request, no byte that was not part of a frame, no unasked frame |
| Displays | 6 x all on, 4 x pattern, 3 x streamed frame; none brighter than range 3; no late or skipped frame |
| End | Stop acknowledged; no display running; supply current at the stopped level; Analog Out 0 V (not set); mode, all-on range and roles as found; the controller did not restart; Disconnect and Connect again work |

Digital IO 1 was an output (`out_programmable`) when the pass began, as in run 11, and is one now, at LOW;
its level before the pass was not read. For that reason the second pass (`--d34`) was not run: the pass
does not make Digital IO 3 / 4 outputs while 1 or 2 is an output on the same cable, so it would have
skipped that part. (Run 13 below: Digital IO 1 is an output after a restart too.)
Record: `g6-studio-hw-10-10-2026-12-31-run12-dio-frame-v2` in the planning notes folder. What it does not
show: Digital IO 3 / 4 as outputs and PWM on the frame; the rule under faults (every reply came, in
order); Chrome's own Web Serial path.

**Hardware run 13** (2026-12-31 18:05:16 to 18:06:23; nobody at the arena as far as this session was
told, no `--attended`): the `--d34` pass, on firmware `9884f90` (flashed 17:55; the same wire format),
with the working tree after the link and frame fixes of the fourth review. Options: `--range 3 --strict
--no-trigger --d34 --expect-build arena-10-10-v2 --expect-sha 9884f90`. **74 passed, 3 failed, 3
skipped; the pass ended early.** Digital IO 3 / 4 were not driven and no PWM ran.

| Failure | What it is |
|---|---|
| "the controller gave no panel list" | On `9884f90` the panel inventory says `unknown` for all 40 positions (20 present on `5f83de0`). The panels work: displays drew current as before, temperatures of positions 1 to 20 were under 2 s old, reply counts were clean for 1 to 15 and 17 to 20. A firmware finding, passed on (`frame-findings-2026-12-31.md`, 18:10). The page shows "0 of 40 panels" and reads no identity |
| "Digital IO 1 and 2 are not known to be inputs or off" | Digital IO 1 was found as an output (`out_programmable`) again, 591 s after a restart. The pass does not make 3 / 4 outputs against it on the loop cable, and it does not change the role of 1. The `--d34` check needs Digital IO 1 as an input or off first |
| "the pass ended early" | A fault of the pass script: with no cell of the panel grid marked present, the step that opens one panel clicked nothing. Fixed (it notes "none was opened") |

Everything before these passed, on Chrome's side through the changed link: Connect, modes, all on, a
pattern from the card, streamed frames, Stop (3793 reads and 23 other requests, none without a reply,
no reply that answered no open request, no stray byte). Left: the script's own Stop acknowledged, no
display running, Analog Out 0 V (not set), roles and direction as found, all-on range in force 3 (found
6, a session value), no restart. Record: `g6-studio-hw-10-10-2026-12-31-run13-d34-frame-v2`.

**Hardware run 14** (2026-12-31 18:27:39 to 18:29:05; the planning session's order of 18:14, relaying
Michael: "let other sessions use the bench", with "Digital IO 1 set to input or off first and put back";
no `--attended`): the same pass with the new option `--d34-free`, after the firmware session's rescan of
the panels (18:14). Firmware `9884f90`, no restart since run 13. **107 passed, 0 failed, 4 skipped** (not
asked for: Qwiic, Analog Out, Digital IO 1 / 2 as outputs, window tables). **The first Digital IO 3 / 4
as outputs and the first PWM on the frame.**

| What | Read |
|---|---|
| Digital IO 1 | Found as an output. Set to off through the page on a grant (a read, made then, that 3 / 4 are inputs); off confirmed by a read; the grant is taken back while 3 / 4 are driven |
| Digital IO 3 / 4 | Outputs accepted; PWM on Digital IO 3 read back from the controller: 25.0 % at 500 Hz (the period set, 2000 us); PWM off again and the period back at the 1000 us found; direction back to inputs |
| Digital IO 1, after | Granted again on a new read of 3 / 4, set back to the output it was, the role confirmed by a read. Its level was not read by the pass, before or after (LOW before, by the firmware session's read at 18:22) |
| The bridge's own reads | 5: the other end of the cable, right before each request that makes a port an output or drives it |
| On the wire | 4832 reads and 35 other requests of the page. No request without a reply, no reply that answered no open request, no byte that was not part of a frame, no unasked frame |
| Panels | 20 of 40 in the list; reply counts at the start and after the displays: no mismatch, no bad reply from a present panel in 218,000 matched; panel 16 has 95 bad replies from before, none new |
| Displays | 6 x all on, 4 x pattern, 3 x streamed frame, none brighter than range 3; no late or skipped frame |
| End | The script's own Stop acknowledged; no display running; no PWM, period as found; roles and direction as found; Analog Out 0 V (not set); the controller did not restart |

`--d34-free` (`g6_studio_hw.py`): with `--d34`, a Digital IO 1 or 2 that is an output is set to off for
the check and put back after it. It uses the pass's grants as `--dio` does (the role found is noted before
the change, so the end of the pass puts it back too), and it never makes 1 / 2 an output while 3 / 4 may
be one. Shown first on the simulated controller with Digital IO 1 as an output (`G6_SIM_DIO1_OUT=1`: 106
passed, 0 failed, 4 skipped). Record: `g6-studio-hw-10-10-2026-12-31-run14-d34-free-frame-v2`. What it
does not show: Chrome's own Web Serial path; window tables and Qwiic on the frame; the rule under faults.

What the page's side of the frame does not do, each a limit that is named, not a fault found in a test:

- **A reply of more than 253 payload bytes** has no place in the reply form that the shared session and
  the shared decoders read. Only a request sent with `{ structured: true }` gets one; today that is the
  block read alone. Every other request with such a reply is rejected (`ARENA_REPLY_TOO_LONG`).
- **480 bytes a block is a choice, not a measured limit.** With every byte escaped, the reply to such a
  request is 999 bytes on the wire, under the 1 KB that Chrome's serial input holds on macOS. No real
  port in Chrome has shown that 480 is safe there, or how much faster a larger block would be.
- **A command of 255 bytes at most** (the spec's limit since 12:56, firmware `c4102ae`). It was 67 for an hour, which cut an I2C write
  (`B1`) from 64 data bytes to 63: finding 8 in `frame-findings-2026-12-31.md`, answered by the firmware session. The shared
  encoder's longest I2C write fits again; 255 is also the most the command form holds.
- **Status 15** (a file upload is open, from another program): the page shows the controller's text for
  the refused command. It does not send the cancel (`8D`) that the spec asks of a host with no upload of
  its own. The upload ends by itself after 30 s, and Stop runs in any case. The simulated controller has
  no upload and never answers 15.
- **The 1 s after which the controller drops a reply that USB did not take** is not in the simulated
  controller. The page's link reads all the time, so the case needs a browser that stops reading.
- **The hardware pass does not show how Chrome hands over a reply in pieces.** The bridge reads the
  controller's bytes itself and gives the page whole replies. The link's own tests feed a reply a byte at
  a time; a real USB port in Chrome is the open check.
- **The next request is never written before the port has said what became of the one before**
  (since the third and fourth reviews). Three cases end the connection, and the page then shows a lost
  connection:
  the time limit of a request comes before the port reports its write done (`ARENA_WRITE_STALLED`); a
  reply is read and the port still does not report the write within the time limit (the same code: the
  reply is not taken as the answer); the port reports the write as failed (`ARENA_WRITE_FAILED`, not
  "not sent", because part of the command may have gone out). In the first two the writer is aborted in
  the same step, before the teardown waits for the reader, so the port drops the bytes it still holds.
  What is shown: the link's tests, with a fake port that holds a write, counts aborts and closes, and
  lets the write go afterwards (it does not reach the device). What is NOT shown: Chrome's own port in
  any of the three cases, and that Connect works again after them on a real port.
- **The link is generated from the shared link's text**, not written against an interface of the shared
  session. The second review asks for an explicit transport interface; that is a change of the shared
  session and was not made (no shared module is changed on this branch).
- **The shared session's recovery tests no longer run against G6 Studio's link.** In step 1 they ran
  against it through an alias file; with the frame the shared tests' fake controller speaks the wrong
  form, and the alias file is removed. `tests/test-g6-studio-link.js` has its own cases for a read error,
  a lost connection, a timed-out request and a reconnect, not the shared file's full list.

### The output rule on the frame

The rule that keeps two outputs off one loop cable ("Revision 13") had one gap that the host could not
close: an old reply could be read as the answer to the bridge's own read of the other side. A reply now
carries the number of its request, and the bridge uses it:

- **The numbers are the bridge's.** The bridge owns the request numbers on the controller's side. A
  request of the page is read as a frame, written again with the bridge's next number, and the page's
  own number is kept with it and put back into the reply. So a number of the page can never be the
  number of a request of the script.
- **A read for the rule has a number that was never used.** The ordinary requests of the page
  get 1 to 127, one up a request. The bridge's own reads of the other side get 128 to 255, and no number
  twice with one opcode in a pass. Since the third review (17:20) the same holds for every request of
  the script itself (the Stop at the end, the read of the mode record that confirms it, what is put
  back) and for Stop and a trial of the page; since the fourth (17:45) also for a frame position of
  the page and for the one read of the mode record the pass is armed on (`Bridge.protect`; the guard
  arms only on a record read that way). For THESE requests a second copy of an old reply cannot be the
  answer, however many requests lie between. Of Stop's 128 numbers the last 32 are the script's: a
  Stop of the page beyond its 96 is still written, with a number of the page's sequence, the guard
  does not count its acknowledgment, and the pass ends there with the script's own Stop, which has a
  number of its own. Any other such request with none left is not written.
  **What the request number does not rule out:** every other request of the page (the status reads
  above all, about 50 a second) goes round 1 to 127. If the controller sent a reply twice, or an old
  one late, with the real one missing, the copy would be read as the answer to a later request with the
  same number and opcode. The guard reads role, direction and PWM records from such replies. No pass has
  seen such a copy (every run counts 0 replies that answer no open request). The number has 8 bits in
  the wire format, so a host cannot close this for all requests; the doubt is with the firmware session
  (`frame-findings-2026-12-31.md`, 18:10). (With one sequence of 255 numbers the 256th request had the number of
  the first again, and a second copy of an old "inputs" reply could be read as the answer to a new read:
  the blocking finding of the second review.) After 128 such reads with one opcode the next output
  request is held back; a pass makes a few dozen. A reply that carries the number of an earlier read of
  the bridge's own, with that read not open, puts replies out of step.
  **Answered by the firmware session (18:45, commit `a72a323` of the firmware, wire format section 5):**
  the controller has room for one reply, so it sends at most one reply for a command, never one twice,
  never a dropped one later, and always in the order the commands ran. A reply can come late, but
  before the reply to any later command. So the copy above cannot come from this firmware, and a
  number is free again when the reply to it or to a later command has come; a timeout alone does not
  free it. What is left for a host that sends one command at a time: 255 commands in a row without any
  reply. See "The request number after the firmware's answer" below.
- **A reply is an answer** only when its number and opcode are those of the oldest open request, and its
  first byte came at or after the moment the device had taken that request whole. A reply with a number
  that is not open and was not answered lately is dropped, counted and written into the wire trace; the
  guard, the rule and the script do not see it.
- **Out of step, on purpose strict:** a reply to an open request that is not the oldest, a second reply
  to a request that was answered (the last 64 are remembered), and bytes that are no frame each mean
  that replies are out of step. From then on no output request is written in that pass, and a running
  trial of the rule ends.
- **One reply that never comes does not leave the page without replies.** When the controller answers a
  later request, the earlier ones will get no reply (it answers in order). They are no longer waited
  for, the later reply goes to whoever asked, and the pass counts them ("requests that got no reply").
  Replies are out of step all the same, so the output rule stays closed. Before, such a request stayed
  in front for the rest of the pass, and every later reply was dropped.
- **The bridge's own read:** its answer must be the reply with the number of that read, and from the
  write of the read until 50 ms after the answer the controller must have sent exactly that one frame's
  bytes. One byte more and the output request is not written.
- **A frame position (`70`) is held back** while an earlier request has no reply. A refused or unread
  controller info (`C2`) empties the guard's feature list; with nobody at the arena that ends the grants
  for the digital ports, and the requirement is asked again at the bridge's own read and at the write.
- **A command of 50 bytes** starts with the byte `32`, as a streamed frame does (an I2C write of 46 data
  bytes). The guard tells the two by the length, in one function of the frame file; before, it judged
  such a write as a display frame and held it back.
- **What the page writes must be a frame of this form.** Bytes that are no frame, a frame that a new
  marker ended, a frame with number 0 and a frame that this page's code would not write (a block read
  with a 1-byte length) are refused by the guard and not passed on. A whole frame inside a file chunk is
  not seen as a command: its marker is escaped.
- The summary record holds the number of dropped replies, of bytes that were no frame, and of frames the
  controller sent unasked (`observations.json`, `wire`).

With version 2 the two limits that version 1 left (a cut reply waited for without a time limit; the rest
of a cut reply holding a whole frame) are gone: the next marker ends a cut frame, and a marker inside
data is escaped. No waiting time is left in the bridge's writing; the pause before a request of the
script after replies went out of step is the bridge's own caution, not a rule of the format.

### The reviews

Two Codex reviews of the working tree ran on 2026-12-31 (the 1a state, and the version 2 state at
13:02). Both ended with "request changes". The findings of the second one and what was done:

| Finding | Done |
|---|---|
| After 255 requests the bridge reuses a request number, so an old reply can pass the output check (blocking) | Fixed: numbers 128 to 255 for the bridge's own reads, once each with one opcode. Tests: the exact case (300 requests, the old reply 85 ms before the real one), 128 reads and the 129th, and 60 long passes of the model, which find the fault with the old numbering |
| One missing reply leaves the page without replies for the rest of a pass | Fixed (above) |
| The link kept half an old reply after the wait at the open, and was "connected" during the wait | Fixed |
| The guard kept a grant after a failed read of the feature list | Fixed |
| A 46-byte I2C write was judged as a streamed frame | Fixed |
| The simulated controller took a 7-byte block read and an offset past the end | Fixed |
| The command limit was 67 | Fixed (255) |
| Old comments ("a reply carries no request number") | Fixed |
| The preview is not cancelled between blocks and has no size limit; the 253-byte reply form | Closed after the review by G6 Studio's own block reader with structured replies (the second commit of this section; no review of it, see below) |
| The recovery tests; whole replies from the bridge; the generated link | Open, named above |
| Keep a person at the arena for digital outputs | Kept until 15:14, then Michael's yes to outputs with nobody there (below) |

Codex reviews were on hold from 13:10 to 17:17 (Michael, for every session). The fixes above, the block
reader with structured replies, run 11's record and the open gate were committed in that time without a
review.

**The third review** (17:20, after Michael's "codex reviews are back") covered the whole branch,
`2b891d6...ae5556c`, in one run. The standard pass ended with "request changes"; the adversarial pass
gave no review (the provider's content filter ended it). Its findings and what was done:

| Finding | Done |
|---|---|
| The bridge's numbers 1 to 127 come round: with the real answer missing, a second copy of an answer from 127 requests before is taken. Shown with the fake controller for the end's "no display is running" after a Stop that did nothing, and for a trial's acknowledgment that let a frame position through (blocking) | Fixed: numbers of their own (128 to 255, once with one opcode in a pass) for every request of the script and for Stop and a trial of the page. A second copy of an answered one puts replies out of step. Tests at 127 and 254 requests, the trial case, 128 Stops and the 129th |
| An upload of the old form that also fits the command form goes out as another command: a pattern upload of 123 bytes as opcode `0x01`, a reset (significant) | Fixed in both codecs: the three old forms are recognized by their own length fields first, and refused also when both fit. The page has no upload, so the case did not occur |
| A write the port does not take: the request timed out, the next command was written behind it, and both went out when the port took bytes again (significant; inherited from the shared link) | Fixed in G6 Studio's link: the request fails with `ARENA_WRITE_STALLED`, the connection ends, queued requests are rejected, the port is closed. The shared link is not changed (follow-up) |
| A command body of 254 bytes was refused on the reading side (minor) | Fixed (the length byte counts the opcode and the body) |
| A comment about a raw download above the method that refuses it (minor) | Fixed in the generator |

Hardware run 12 ran while that review was still running, on the code before these fixes. On its wire
record every request was answered once and in order, so none of the cases occurred in it.

**The fourth review** (17:45, both passes ran) covered those fixes: the one further round the planning
session allowed. Both passes ended with "request changes"; the adversarial one would block a merge. No
round ended with "approve", so the branch is not pushed. Findings and what was done, with no further
round on it:

| Finding | Done |
|---|---|
| Frame positions and the read the pass is armed on still had numbers that come round: an old acknowledgment, or an old "stopped" record, could be taken with the real reply missing (blocking, standard pass) | Fixed for these two: a frame position has a number of its own (128 a pass); the arming read is given one (`Bridge.protect`), and the guard arms only on a record read that way. NOT fixed for the page's other requests: see "What the request number does not rule out" above. The adversarial pass says a rule by opcode is the wrong axis and asks for a wider number or a connection number in the wire format; passed to the firmware session |
| After 128 Stops the next one put replies out of step, so the end's own Stop and what it puts back were blocked; the guard counted the acknowledgment of such a Stop | Fixed: 32 of Stop's numbers are the script's; a Stop of the page beyond its 96 ends the pass and is not counted |
| The stalled write: the teardown aborted nothing while the reader's cancel was pending, so the command could still go out; a reply read before the write's report let the next request be written behind it | Fixed in G6 Studio's link (see "The next request is never written…" above). The tests now let the held write go and count aborts and closes |
| A write the port reports as failed was "not sent" and left the connection usable | Fixed: `ARENA_WRITE_FAILED`, the connection ends |
| An old-form upload cut short (124 bytes less its last byte) is no whole old form and went out as command `0x01` | Fixed in both codecs: every command that starts with `0x83`, `0x85` or `0xE0` is refused. An ordinary command with 131, 133 or 224 bytes after its length byte is refused with it; the page builds none |
| The feature table said more than was shown (reconnect after a stalled write, "cannot be the answer however many requests lie between") | Rewritten |
| Stale comments about one number sequence | Fixed |
| Cost: the generated link is becoming a second transport, and the numbering state is spread over many fields | Not changed. An explicit transport interface is a change of the shared session (open since the second review) |

Checks on the tree with these fixes (2026-12-31 18:40, no hardware): link test 132 / 132, frame test
349 / 349, unit test 535 / 535, bridge test 763 / 763, browser smoke 197 / 197, `pixi run test` 89 of 89
files. The pass against the simulated controller: every option 116 passed, 0 failed, 0 skipped; `--d34`
alone 104 / 0 / 4; `--d34 --d34-free` with Digital IO 1 started as an output 106 / 0 / 4. On hardware:
runs 13 and 14 below. The page stack against the firmware's own simulator (the script named above),
run after the commit of these fixes: 23 of 23 with the simulator folders `arena-sim-9884f90` and
`arena-sim-c4102ae`. These fixes have had no review.

### `--dio` and `--d34` with nobody at the arena

Michael's rule of 2026-12-31 09:52: on today's form they stay attended only; on the frame, with the
request-number rule, they may run without him, and the pass itself must be the gate. The gate
(`outputs_without_person` in `g6_studio_hw.py`, `OUTPUT_RULE` and `OUTPUT_RULE_OPEN` in the bridge,
`Guard.need_frame`):

- The script refuses `--dio` and `--d34` on a real controller without `--attended` unless: it writes the
  frame, the bridge's rule is the request-number one, and no point of the rule is listed as open.
- In the pass, with nobody there, no digital port is granted unless the controller's feature list
  (`C2`), read on the wire by the script, has bit 20 ("speaks the command frame"). The pass checks this
  before it shows anything and ends when it is not so.
- **The gate is open since 2026-12-31 15:14.** Two points were open. "No pass has run against a controller that speaks the frame" was taken out after hardware run 11. The other: both reviews said that a plain pass does not show the rule under faults (the controller can restart or change state between the read of the other side and the output request), and asked that a person stays until the controller itself refuses two outputs on one cable or the test wiring has a fixed direction. Michael was asked "May the hardware pass drive Digital IO 1 to 4 as outputs through the loop cables with nobody at the arena?" and answered "Yes, allow it". The reviews' point is not disproved; the risk is accepted. `--dio` / `--d34` now run without `--attended` on a controller that says it speaks the frame. `--attended` is still given only when somebody is at the arena. Hardware run 12 (17:21) is the first such pass: Digital IO 1 and 2 as outputs, 106 passed. Digital IO 3 / 4 as outputs have not run on the frame.

### For the hands-on session: link counters and a panel list that is not scanned (2026-12-31, evening)

Asked by the planning session for Michael's first session with the page in Chrome's own Web Serial, and
by the firmware session after hardware run 13.

- **Link counters (`9C`).** A chip "link" at the end of the status line shows what the controller
  counted on its side of the USB link since Connect: "clean · N commands", or the counts that must stay
  0 (bad frames, unfinished frames, commands refused before they ran, bytes dropped, replies dropped)
  as a warning. Its hover text has all seven counts, since Connect and since the controller's restart.
  A rise of a count that must stay 0 is said once in the Log. A click starts the counts from now. The
  read is part of the status poll (once a second, not logged), behind feature bit 20. The first read of
  a connection is the base: the controller counts since its restart, and other programs' tests leave
  counts behind.
- **"Panels not scanned".** A controller that has not checked which panels answer (its list has no
  "presence valid" flag and every entry reads "unknown": after a change of the number of panel rows, as
  in run 13) is shown as "panels not scanned", as a warning, with the cure in the hover text and in the
  Log. Before, the page showed "0 of 40 panels", as if no panel answered. No row is called empty then.
- **Read panels makes the controller check.** The identity read (`D0` action 2) starts with a check of
  which panels answer; the page now reads the list after it, not before it, so a list that was not
  scanned no longer leaves the grid empty. Firmware without the identity read (no feature bit 11) is
  asked for the check alone (`D0` action 0) when its list has none. With the display stopped, as before.
- The simulated controller has the state (`scanned: false`, `?sim=1&scan=0` on the page;
  `?sim=1&bit11=0` for firmware without the identity read), refuses a `D0` action above 2 as the
  firmware does, and its port's counters can be raised by a test.
- The hardware pass's guard knows `9C` as a read.

Checks: unit test 574 / 574, browser smoke 216 / 216 (19 new: the chip, a dropped reply, the click,
both firmware kinds with a list that is not scanned), bridge test 763 / 763, the simulated pass with
every option 116 / 0 / 0 and with the bench options 106 / 0 / 4, `pixi run test` 88 of 89 files in one
run (the bridge test failed on its own list of reads, which had no `9C`; 763 / 763 after that line was
added, run alone). The page's decoder read the firmware's own `9C` reply in the firmware's simulator
(the script above, now 26 of 26, with `arena-sim-9884f90` and `arena-sim-c4102ae`). **Not run on the
controller**: the bench was Michael's after run 14. No review.

Not done here, from section 12 of `frame-findings-2026-12-31.md` ("after the controller has dropped a
reply, read first, then ask"): the page's link reads all the time and Chrome's serial buffer is 1 MiB,
so a tab held in the background should not stop the port from being read; this is not shown. The
"replies dropped" count on the page would show it.

**Michael's hands-on session (2026-12-31, 19:08 to 19:16):** the page at `628d5f7`, served by this
session, in his own Chrome with Web Serial on the bench controller (10-10 v2, firmware `9884f90`). His
report, in the planning session's window at 19:16: "I ran the hands on test -- all works!!! I have
issues with the UI, but this is not the session to fix it in!" This is the first use of Chrome's own
serial path with wire format version 2, and the first run of the link chip and of `628d5f7` on the
board. It is his report: no page log was saved, and this session did not read the state he left. The
UI issues are not named yet and nothing of the look was changed for them. `ad154b5` (the link's rule
for 254 unanswered commands) came after his session and has not run on the board.

### The request number after the firmware's answer (2026-12-31, 19:20)

The doubt of 18:10 ("a request number of 8 bits cannot make a reply unique") is answered: no byte
changes. The rule for every host: **a request number is free again when the reply to it or to a later
command has come; a timeout alone does not free it.** Checked against that sentence:

- **The page's link** writes one command at a time, with numbers 1 to 255 in order, and takes a reply
  only with the number and opcode of the request in flight. After a timeout the number stays in use
  until it comes round, 254 commands later. So it was wrong in one case only: 255 commands in a row
  without any reply, then the late reply to the first of them with the opcode of the request in flight.
  **Closed now:** the link counts the commands written since a reply was last taken as an answer. At
  254 it writes no more: the request fails with `ARENA_NO_FREE_NUMBER` ("the controller answered none
  of the last 254 commands"), nothing is written, and the connection ends. Connect again reads until
  the port is quiet and starts at a random number. A late reply that is dropped does not lower the
  count (its number is not trusted). In use this means: a controller that has said nothing for a few
  minutes of status reads ends the connection in place of an endless row of "Status read failed".
- **The test bridge** gives the page's ordinary requests the numbers 1 to 127 in order. It gives up no
  request on a timeout: a request stays open until its reply comes or until a later request is
  answered (those before it are then closed as "no reply", and the output rule is closed for the rest of
  the pass). A reply is matched to the oldest open request with its number and opcode. With replies that
  come once and in order this is right however many requests wait: of two open requests with one
  number, the older one's reply comes first. So the bridge needs no change for the sentence above.
  **Wrong, corrected 2027-01-01:** replies need not come twice or out of order for this to fail; it
  is enough that earlier replies are missing. See "Third review" below.
- **The numbers 128 to 255, once per opcode in a pass** (the bridge's own reads, the script's requests,
  Stop, a trial, a frame position, the arming read): by the promise they are no longer needed. **Kept**:
  with them the pass's output gate does not rest on a promise of the firmware that the pass is there to
  check. If the planning session wants the bridge simpler, they can go. ("They cost nothing" stood here
  and was wrong: they are a ceiling. A pass has 128 such numbers, so 128 trials or frame positions at
  most, and 96 Stops of the page. See "Third review" below.)

Checks with the link's new rule (19:25, no hardware): link test 144 / 144 (12 new; they fail without
the rule), unit 574 / 574, browser smoke 216 / 216, simulated passes 116 / 0 / 0 and 106 / 0 / 4,
`pixi run test` 89 of 89 files, the page stack against the firmware's own simulator 26 of 26. No review.

### The page's name for feature bit 20 (2026-12-31, 20:30)

The page named feature bit 20 `COMMAND_FRAME`; the firmware (`feature_bit_framed_link`), the library
and the bring-up name it `framed_link`. The plan's rule is one name per feature, the firmware's, so
the page now says `FRAMED_LINK` (`js/g6-studio-wire.js`, one use in `js/g6-studio-core.js`). Nothing
on the wire changes, and no text on the page shows the name. Bits 18 and 19 already had the
firmware's names. Four older names of the page still differ from the firmware's and are left as they
are: `QWIIC` (`qwiic_i2c`), `PANEL_WINDOWS` (`panel_bank_windows`), `RANGE` (`range_byte`), `MODES`
(`modes_metronome`). The bring-up's test failed on the merge with this branch for this name (pull
request 318); it now reads the page's name through an alias.

The merge of pull request 312's branch (`c0552a6`) into this one (`aa3a831`) changed
`js/arena-link.js`, so `js/g6-studio-link.js` was generated again (`24651ec`): the two changes of
the shared link, nothing else. The same is needed after every change of the shared link on the base.

### Two checks of the bridge test that depended on a random number (2026-12-31, 21:10)

The bridge starts its two ranges of request numbers at random places. Two checks of
`tests/test-g6-studio-hw-bridge.py` failed for a few of those starts; one of them failed pull
request 317's check once (third attempt at `24651ec`). Both were faults of the test, not of the
bridge:

- `other_no()` (the number an old reply carries) gave 255 for 128, which is the number of the
  request before it when the start is one of the last two of the range. The bridge then sees a
  second answer to an answered request and gives up the order, as it should. Now the number is half
  a round away in the same range. (2 starts of 128.)
- The damaged refusal of a frame position was made by flipping a bit of the last byte on the wire.
  For request numbers 201, 217, 238 and 254 that byte becomes a marker or an escape byte, or is
  part of an escape, and the bytes are no frame at all instead of a frame with a wrong check sum.
  Now `wrong_sum()` builds a whole frame with a wrong sum for every number (checked for all 255).

Checked with the starts pinned to 0, 64, 126 and 127 and as the suite runs it: 763 / 763 each.

### Read panels without a panel firmware image on the card (2027-01-01, 00:00)

Row 20 compares the panels with each other; the firmware line uses each panel's check sum from the
panel list (`0xD1`). With a panel firmware image on the card (`/firmware/panel.bin`) the controller
takes the sum over the length of that image. Without one it takes the sum over the first 64 KB only
and sets list flag 0x10 ("prefix"); the firmware's own note says that equal sums then only suggest
the same firmware. The page did not read the flag. On the bench (no image on the card until
2026-12-31 23:04) all 20 panels gave 9DF5BF79 and the page said "Panel firmware: the same on every
panel" while the panels ran two images.

Now, when the list has the flag:

- `Core.firmwareStartBytes(inv)` gives the bytes covered (`fp_len` of the list), `null` with an image.
- The firmware line reads "Panel firmware: no difference found in the first 64 KB (9DF5BF79). The
  card has no panel firmware image, so the controller compared only the first 64 KB of each panel's
  firmware." It is marked neither as the same nor as a difference. Sums that differ still read
  "2 different …" (different sums do show different firmware), with the same second sentence.
- `comparePanels().allSame` is false for it. When nothing else differs the verdict is "No difference
  found. Panel firmware was compared on the first 64 KB only." in the normal color
  (`Core.compareVerdict`), not "The same on every panel".
- A panel's detail says "firmware 9DF5BF79 (check sum of the first 64 KB only)".

Nothing changes with an image on the card. The page still does not show the controller's own
`fw_match` / `fw_differs`, it still marks the smaller group of a line, and an arena of two panel
versions still reads as a warning: those wait for Michael's points on the page's look.

Simulated controller: `noImage` (`?sim=1&image=0`), and `?sim=1&uniform=1` for panels that agree in
everything. Checks: 15 in `tests/test-g6-studio.js`, 12 in the browser smoke test. Not read on the
board: its card has an image now.

### Third review: what it found, and what was changed (2027-01-01, 01:20)

One Codex run, both passes, over the 17 files of this branch since `c3c3e00` (without pull request
312's files). Both passes asked for changes. What was wrong, and what is different now:

**The page's link (`js/g6-studio-link.js`, through its generator).**

- A command that the link refused before it was written (`ARENA_NOT_SENT`: one that has no frame form,
  such as the pattern file download) still took a request number. After 254 such refusals the numbers had gone round without one
  byte on the wire, and a late reply to an old Stop could be taken as the answer to a new one. Now a
  number counts as used only when its command is written.
- A reply can come before the port reports the command as written. The link then waited for that
  report. If the connection ended during the wait, two things went wrong: the old writer's later
  failure ended the NEXT connection, or the command was reported as answered although the port never
  reported it as written. Now the wait ends with the connection, and the command fails with
  `ARENA_WRITE_STALLED` ("the connection ended before the port reported the command as written"); the
  reply that came is not taken as its answer, and the new connection is left alone.
- A reply that was too long went round that wait. It now takes the same way.

**The test bridge and the pass scripts.**

- The end of a pass put the roles of Digital IO 1 / 2 back before the direction of 3 / 4. A pass that
  was ended while 3 / 4 were outputs and Digital IO 1 was off for it (`--d34-free`) left Digital IO 1
  off: its output role was held back by the output rule (3 / 4 were still outputs), then 3 / 4 became
  inputs, and nothing asked again. Now the requests that take an output away go first, whichever ports
  they are, and the ones that make an output go last. Two behavior checks (both directions).
- The page's 97th Stop of a pass was written (a Stop always is) and noted as a fault, but the page was
  not closed off: an all-on in the same message still went to the controller. Now the bridge is closed
  for the page from that Stop on.
- The guard refused the page's own check of which panels answer (`02 D0 00`). It is allowed now; a scan
  with check sums (action 1) is still refused.
- The ordinary numbers 1 to 127 went round while earlier requests were open. With 127 reads that got no
  reply and one more of the same opcode, its reply was passed to the page under the number of the
  first. Now a number whose request is still open is not given again: the order is declared lost, the
  request is held back, and only Stop still goes out.

**Read panels.**

- A comparison that was not complete was reported as "Not the same on every panel". The verdict now has
  three outcomes: the same; a difference that was found (warning); and "No difference found in what was
  read. Not read on every panel: …", which is neither. A line is marked as a difference only when it
  has more than one value.
- The case on a real controller: after a change of the panel rows the list is not scanned. The page's
  check of which panels answer, and the identity read, take no check sums of the panel firmware (the
  controller takes them when it starts, and on scan action 1, which the page does not send). The
  firmware line then says "not read" and why. The simulated controller gave such panels check sums at
  once, which hid this; it now keeps presence and check sums apart.
- The hover text of the panels chip kept "has not checked which panels answer" after a scan that found
  every panel. It starts from its first line every time now.
- The page has no second encoder for `02 D0 00`: it uses the shared `Wire.encodePanelInventoryScan(0)`.

**The link chip.**

- After a restart of the controller (its counts go back) the page took each count from 0 only while
  that count was below its old base, so a fault count went back to "clean" when it reached the old
  base (base 2, then 0, 1, 2, 3 read 0, 1, 0, 1). Now the base moves for good, for every count, the log
  says that the controller restarted, and the hover text says "since the controller restarted".
- A read of the counts that fails shows "not read" in place of the last good read.
- After a click the hover text and the log say "since the counts were started here", not "since
  Connect".

**Not changed, for Michael** (design, in `frame-findings-2026-12-31.md`): the link as a generated copy
of the shared one; a request-number allocator that knows its open requests in place of two fixed
ranges; the ceilings above (96 Stops of the page, 128 trials or frame positions in a pass: 6.4 s of
stepping at 20 Hz); commands known by their bytes, not by a type. Not shown anywhere: what Chrome does
with a write that stalls on a real USB port. Not done: a Read panels that asks for check sums itself
when the list has none (scan action 1 takes the controller up to about 100 s).

Checks (01:20, no hardware): link test 159 / 159 (15 new; 10 fail on the link before), unit 610 / 610,
frame 349 / 349, browser smoke 239 / 239, bridge test 769 / 769, simulated passes 116 / 0 / 0 and
106 / 0 / 4. These fixes have had no review: one run was given.

### Hardware run 15: the link after the third review, on the board (2027-01-01, 01:44)

Asked for by the planning session: the link of `ad154b5` and `448ae49` had not run on the board.
One run from the committed `448ae49` on the bench controller (build `9884f90`, frame version 2, 20 of
40 panels), nobody at the arena, range 3, `--d34 --d34-free --strict --no-trigger`, no `--attended`: the
same pass as run 14. **107 passed, 0 failed, 4 skipped** (not asked for: Qwiic, Analog Out, Digital IO
1 / 2 as outputs, window tables). Record: `g6-studio-hw-10-10-2027-01-01-run15-448ae49`.

| | |
|---|---|
| On the wire | 4911 reads and 35 other requests of the page, 5 reads of the bridge itself. No request without a reply, no reply that answered no open request, no byte that was not part of a frame, no unasked frame; the reply order was never lost |
| The link | No command refused or held back; no `ARENA_WRITE_STALLED`, `ARENA_NOT_SENT` or `ARENA_NO_FREE_NUMBER` in the page's log; 5 Stops, 5 acknowledged; Disconnect, then Connect again without a reload |
| The controller's link counts (`9C`) | Between the first and the last read of the pass: 4921 commands run, 4921 replies sent whole; bad frames, unfinished frames, refused commands, dropped bytes and dropped replies unchanged |
| Panels | Reply counts at the start and after the displays: no mismatch, no bad reply on any position, 217,940 replies matched from the 20 present panels. Read panels: "Panel firmware: 2 different" (panels 1 to 10 and 11 to 20; the card has an image now) |
| Displays | 6 x all on, 4 x pattern, 3 x streamed frame, none brighter than range 3; no late or skipped frame |
| Digital IO 3 / 4 | Digital IO 1 (found as an output) off on a grant, 3 / 4 outputs, PWM 25 % at 500 Hz read back, all put back by the pass itself |
| End | The script's own Stop acknowledged; no display running; Analog Out 0 V; roles, direction, mode and all-on range as found; the controller did not restart |

What this run does not show: the faults the third review fixed. A command refused before it is written,
a connection that ends while the link waits for the write report, the page's 97th Stop and an ended
pass that must put Digital IO 1 back after 3 / 4 did not occur, and a healthy board does not make them
occur: they are shown on fake devices only. The pass itself put everything back, so the script's end
had nothing to put back. The page ran in headless Chrome through the serial bridge: the write report
is the bridge's, not the one of Chrome's own Web Serial.

### Fourth review: what it found, and what was changed (2027-01-01, 02:30)

One more Codex run (standard and adversarial, `gpt-6.3-astra`) over `448ae49`, the fixes after the
third review. Both passes: request changes. My own review, written first, found no blocking point;
Codex found one in the generated link and reproduced every finding on the fake devices of the
repository. The full comparison is in `.codex-review/report-20270101-0230.md` (not in git). No
further round was run on the fixes below.

**The link (`js/g6-studio-link.js`, made by `scripts/make-g6-studio-link.js`).**

- **Blocking: a command the port still holds could go out after its caller was told it failed.**
  The time limit of a request aborted the writer (the port drops what it holds). `close()` and a
  read error did not: the teardown lets the writer go only after the reader's cancel, which can
  take long, and until then the command stayed in the port's queue. With a port that holds its
  writes, an all-on command was delivered after its caller had the error. Now every end of a
  connection aborts the writer at once when the port has not reported the command in flight (or
  the one whose reply was read first) as written. A command the port has reported is not touched.
  **What this shows, and what it does not (fifth review, 2027-01-01):** the test's fake port drops a
  held write when its writer is aborted, so the test shows that the link asks for the abort at the
  right moment, not that an abort stops a write. On a native stream whose write has begun, the
  caller got its error, the write was still delivered, and the abort came after. What Chrome does
  with a write on a real USB port is not shown anywhere. So the abort makes a late delivery less
  likely, and the errors of these cases say "whether the command reached the controller is not
  known": a page must not take them as "not sent".
- **A Stop that was written and answered was reported as a stalled write** when the connection
  ended between the port's report and the link's next step. The port's report now clears what is
  owed for the request, so that Stop keeps its answer. A write the port reports as failed at that
  moment is told as a failed write, not as "no report came".
- Checks: 15 new in `tests/test-g6-studio-link.js` (a port that holds writes and drops them on
  abort, a reader whose cancel is held); 8 of them fail on the link of `448ae49`.

**The page.**

- **A status read with no reply left the link chip as it was** ("clean · N commands"), and a click
  started the counts from that old sample. The chip now shows "not read" until a read works again,
  and a click then changes nothing.
- **Half a panel list was taken as the list.** On a controller with more than 32 panels the list
  has two pages. With the second page refused, the chip said "32 panels" and Read panels said "The
  same on every panel." for 32 of 40. A change of the controller's scan number between the pages
  was not looked at. The list is now read whole or not at all (`Core.readPanelList`): every page
  must be there and all pages must have the same scan number, count and state. A list that changed
  under the read is read again, three times at most. Without the whole list the chip says "panels
  not read" as a warning with the reason, and Read panels stops with "the panel list was not read
  in full" and compares nothing.
- **Counts that go back are not called a restart.** A controller that restarts drops its USB
  connection, so inside one connection counts that fall are more likely cleared or run over. The
  log says "the controller's counts went back (its counts were cleared or ran over, or it
  restarted)", the hover text says "since the counts went back", and the second number of each
  line is "in the controller's count".
- Simulator: the scan number changes with every check of the panels, as on the controller. New
  switches for tests: `?sim=1&rows=4` (40 panels), a list page that is refused, a check of the
  panels between two pages, a reply that is lost on the way.

**The hardware pass (bridge, guard).**

- **The end of the pass could be left without a request number.** The bridge gives a read of the
  other side a number of its own, 128 for each opcode in a pass. A page that used all 128 of one
  opcode left none for the end's own read, and a digital port that was found as an output was not
  put back (the request was refused, which is the safe side). The last 16 numbers of every opcode
  are now kept until the script has taken the port (`END_RESERVE`; Stop keeps its own 32). The
  page's share is 112 trials, 112 frame positions and 112 reads of the other side for each opcode
  in a pass.
- **The report counted a request that was not written.** With 127 requests unanswered the 128th is
  held back; it stayed in "reads on the wire", and the list of what was held back was empty. It is
  now taken out of the count and is in the list, with the reason.
- The guard's description names the check of which panels answer (allowed since the third review).

**Checks after the changes (Mac, no hardware):** link test 174 / 174 (15 new; 8 fail on
the link of `448ae49`), unit test 620 / 620, frame test 349 / 349, browser smoke 249 / 249, bridge test
772 / 772, the pass against the simulated controller 116 / 0 / 0 (every option) and 106 / 0 / 4 (bench
options), `pixi run test` 89 of 89 files, Prettier clean on the changed JS. The new bridge, unit and
browser checks were not run against the code before (Codex reproduced those faults); the link checks
were. **Not reviewed by Codex.** On the board: run 16, below.

**Not changed, for Michael** (design, in `frame-findings-2026-12-31.md`): one object for the life of
a request in place of `_inflight`, `_reportOwed` and the flags; the link as a generated copy; a number
allocator that knows its open requests; the ceilings of the pass (now 112 frame positions: 5.6 s of
stepping at 20 Hz); a late reply of an old connection that has the number and opcode of a new
request. Not shown anywhere: what Chrome does with `writer.abort()` on a real USB port that has
stalled. The simulator still gives check sums at once.

### Hardware run 16: the page and the link after the fourth review, on the board (2027-01-01, 02:52)

Asked for by the planning session: `f674042` had not run on the board. One run from the pushed
`f674042` on the bench controller (build `9884f90`, read at Connect; frame version 2, 20 of 40
panels), in a gap of the firmware session's overnight soak, nobody at the arena, range 3,
`--d34 --d34-free --strict --no-trigger`, no `--attended`: the same pass as runs 14 and 15.
**105 passed, 0 failed, 4 skipped** (not asked for: Qwiic, Analog Out, Digital IO 1 / 2 as outputs,
window tables). Record: `g6-studio-hw-10-10-2027-01-01-run16-f674042`.

Two checks fewer than run 15, and not because of the page: the controller reported Digital IO 1 as a
trigger input this time (an output in run 15), so the pass had no output to switch off for the
Digital IO 3 / 4 check and none to put back. Every other check is the one of run 15.

| | |
|---|---|
| On the wire | 4788 reads and 33 other requests of the page, 4 reads of the bridge itself. No request without a reply, no reply that answered no open request, no byte that was not part of a frame, no unasked frame; the reply order was never lost |
| The link | No command refused or held back; no `ARENA_WRITE_STALLED`, `ARENA_NOT_SENT` or `ARENA_NO_FREE_NUMBER` in the page's log; 5 Stops, 5 acknowledged; Disconnect, then Connect again without a reload |
| The controller's link counts (`9C`) | Between the first and the last read of the pass: 4794 commands run, 4794 replies sent whole; the other five counts unchanged |
| Panels | No mismatch, no bad reply on any position, 218,180 replies matched from the 20 present panels. Read panels: "Panel firmware: 2 different" (panels 1 to 10 and 11 to 20), with the panel list read whole |
| Displays | 6 x all on, 4 x pattern, 3 x streamed frame, none brighter than range 3; no late or skipped frame; the protocol run finished in 4 s |
| Digital IO 3 / 4 | Outputs, PWM 25 % at 500 Hz read back, then inputs and no PWM again, by the pass itself |
| End | The script's own Stop acknowledged; no display running; Analog Out 0 V; roles (both trigger inputs), direction, mode and all-on range as found; the controller did not restart (up for 32,266 s) |

What this run does not show: the faults the fourth review fixed. A connection that ends with a write
the port has not reported, a panel list that changes between its pages, a status read that fails, and
a pass that uses up its request numbers did not occur, and a healthy board does not make them occur:
they are shown on fake devices only. The page ran in headless Chrome through the serial bridge: the
write report is the bridge's, not the one of Chrome's own Web Serial. `f674042` is not reviewed by
Codex.

### The smoke script's click, and the Digital IO roles (2027-01-01)

Three changes after run 16. None changes the link. The third one changes the shared runner (below).

**The smoke script's click (`7c273c8`).** One browser run in about a hundred lost the **Set** of
Analog Out: three checks failed, and the page logged no Analog Out command. The page shows an error in
its notice bar for 8 s; when the bar goes, every row below it moves up by its height (47 px). The
script read where the button was and then pressed there, 0.22 to 0.28 s before the bar went; in a
slower run the press went to where the button had been. Sent on purpose within 2 ms before the bar
went, 3 of 15 clicks reached nothing. The script's click now notes what it reached and is sent again
when the page moved the element (6 of 20 first clicks were sent again, and the level was set 20 times
of 20), and two places wait for the pattern's preview. The hardware pass script has its own click of
the old kind and is not changed. On the page itself a notice that ends moves the controls under the
pointer; that belongs to the look of the page and is open.

**The simulated controller's start roles.** the hand-written simulator (deleted 2027-01-01) started Digital IO 1 and 2 as
trigger inputs. The firmware starts Digital IO 1 as an output that drives low and Digital IO 2 as the
trigger input (`CommandProcessor::begin()`; the board answers `ad 00 02 00 01 01` after a start; found
by the bring-up session). The simulated controller now starts so. `dioRoles` starts it otherwise,
and the simulated controller of the hardware pass's bridge keeps both as trigger inputs, as the bench
controller is after a program that left Digital IO 1 an input (`G6_SIM_DIO1_OUT=1` gives the roles
after a start).

**A level on a Digital IO port that is no output (row 22).** The controller refuses a level
(`0xAA`) for Digital IO 1 or 2 when the port is a trigger input or the frame-start output. Until
2027-01-01 the runner set no role and did not look at the reply: on the simulated controller with
Digital IO 1 as an input, a protocol with two levels got two refusals, and the run ended with 0
errors. Michael's decision of 2027-01-01 (09:00): the runner refuses such a run, and a refused level
is an error of the run. It does not set the role by itself: the port may be cabled to a signal source.

**The runner (`js/arena-runner-g6.js`, a SHARED module: Arena Studio and the standalone designer use
it too).** Only a protocol that sets a Digital IO level is affected (first form `4c060d4`; the form
below is the one after the fifth review):

- At the start of a run whose trial order sets a level on Digital IO 1 or 2, the runner asks the
  controller for its capabilities (`0xC2`) and, when it has role commands (`io_ext`), for the roles
  (`0xAD`). When a port is a trigger input or the frame-start output, the run runs no step: it ends
  with one error (`summary.refused` with the code `ARENA_DIO_NOT_OUTPUT`, an `error` event that names
  the port), the final STOP and the last event of a run. So a page closes its record as for any run
  (Arena Studio: outcome `ERRORED`, the reason in its run log). A port that is off passes (its first
  level makes it an output). A protocol without a level asks nothing.
- Roles that cannot be read (no reply, a reply that is not understood) do not stop the run: the run
  says so (`warn` event) and starts.
- A level the controller refuses during the run (`setDigitalOut`) is an error of the run
  (`summary.errors`, an `error` event with the reply and the controller's text in `controllerText`,
  no `command` event). The run goes on, as after a refused trial.
- Everything a Stop, a controller fault or a lost bridge needs is set before the roles are read. A
  Stop, a fault or a lost bridge while they are read ends the run as that (stopped, fault, bridge
  lost), whatever the roles say. Every start (a sequence or a single trial) marks the runner as its
  own; a run that finds another start after its role read sends and reports nothing more.
- The runner does not set the role by itself.

Arena Studio is not edited on this branch, and was not run with this runner in a browser. Its copy of
the runner has a cache token (`?v=`) that is not changed, so a browser that holds the old file keeps
the old behavior until its cache is renewed.

**The page.** It says so in the protocol's lines when a protocol is opened and when a role changes
(the status read every second included), and refuses **Run** itself: "The protocol sets a level on
Digital IO 1, and Digital IO 1 is an input now: the controller refuses such a level, so the run is
not started. Set Digital IO 1 to Output first." A port that is off gets no line. Which ports those
are is the runner's rule (`sequenceDigitalOutPorts`, `digitalOutBlocked`); the page has only the
text. When the runner refuses a run that the page let through (a role the page had not read yet),
the page shows "Run refused" with the runner's reason.

### Fifth review (Codex, 2027-01-01, on `4c060d4`, range `448ae49...4c060d4`)

Both passes ended **"request changes"**. The full comparison is in
`.codex-review/report-20270101-1000-round5.md` (not in git). What was found, and what was done:

**The runner, both blocking, both reproduced by Codex through the real session, link and simulated
controller, both my faults in `4c060d4`.**

- **A stopped run could go on beside the run that replaced it.** The role read is an `await` at the
  start of a run; the mark that told a run "another run has started" was set only by a run that sets
  a level. Stop during the read, then a run without a level (or a single trial): the first run went
  on, sent its level after the STOP, and cleared the new run's state. My test used a replacement
  that also sets a level. Now every start sets the mark; tested with a replacement with a level,
  without one, and a single trial.
- **A recorded run could go on after its bridge was lost during the role read**, and a controller
  fault in that moment lost its reason: the role read came before the run's own state (bridge
  needed, fault) was set. Now that state is set first. Tested: bridge lost and fault during the read.
- Stop during the read, and roles that then say "input", ended as a refusal with no "stopped"
  event. Now it ends as a stopped run.
- A refused run was a thrown error before any event. Arena Studio closes a recorded run's record
  out of band in that case (outcome `DISCONNECTED`, the bridge log not closed). Now the refusal
  ends through the usual end of a run (above).
- The controller's refusal text was in the event's reason and shown a second time by the page. It
  is in its own field now.

**The page.**

- **A panel list that could not be read could still give a panel status.** A FIRST page that is
  refused gave no reason, and "Read panels" then took every position as a panel; after a good read,
  a read that failed left the old grid and the old "the same on every panel". Now a refused first
  page is "not read" with its reason, "Read panels" clears what the read before showed before it
  reads, and a page with no reply clears the list.
- `?sim=1&rows=Infinity` built panels without end. The simulated controller takes whole numbers in
  a small range only.
- The status read updated the shown role without checking the open protocol again. It does now.
- The page and the runner each had the rule "which ports, which roles". The rule is the runner's now.

**The test scripts.**

- **The smoke script's click was sent again even when it had reached another control**, and after
  three misses it printed a note and went on. Now a click that reaches another control, a click
  that misses though the page did not move the element, and three misses are failures of the run;
  only a click that reached nothing (or a part of the page that does nothing) while the page moved
  the element is sent again. The hardware pass script still has its own, old click.
- The check "the runner read the roles" was true from Connect alone. It now looks at what the
  controller got from the click on Run to the first level.
- The hardware pass's counts: a read of the other side that had no request number left was counted
  as made; a request refused at the write was counted twice as held back; a trial the device took
  no byte of stayed in "shown" and "brightest". All three are corrected, with checks.

**Not changed, open.**

- **Writer abort is not proof of "not delivered".** Codex showed, on a native stream, a write
  delivered after its caller had the error and before the abort. The text above in this file and
  the test's comment now say what the test shows. The link's behavior is not changed.
- The start check reads the protocol as written. A runtime control that changes `channel` at a
  trial boundary passes the check and is then caught as a refused level (an error, the run goes on).
- Roles that cannot be read let the run start (with a warning). Codex would refuse such a run on
  firmware that has role commands. A decision for Michael.
- A port that is off becomes an output with its first level (the firmware's rule). Whether a run
  should ask for the role first is a decision for Michael.
- The hardware pass gives out at most 112 numbers of its own for frame positions in one pass.
- Arena Studio: the runner's cache token, and a browser run with this runner.
- No further Codex round was run on these fixes.

Checked after the fixes (simulated controller only, not on the board): see the pull request text.

### What G6 Studio does not have, of the operations in `command-frame-operations-2026-12-31.md`

Pattern upload, replace, rename, delete and format of the card; the Analog In calibration; storing rows;
panel firmware; recorded experiments; the card backup; telemetry. None of them
was in the scope of this page. (Michael, 12:16: uploads through the Python library count for the gate of
decision 2; upload from the G6 Studio page comes later.)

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
