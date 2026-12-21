# G6 Studio: feature table (draft for review, 2026-12-21)

**Status: draft. Waits for Michael's review before the tools are built.**

G6 Studio (`g6_studio.html`) is a new page with thin page code on the shared `js/` modules. This table is
the specification of the page and the seed of the later feature map. It was built from two lists: the
controller's command list (`src/commands.h` on the firmware branch `feat/panel-trig-identity`, 54cf220)
and the current Studio Console (11 tools, 129 buttons, 42 inputs, 18 selects).

Console principle (Michael, 2026-12-21): a user can exercise every output and see every input by hand.
Not on the page: calibration, recorded experiments, panel firmware update.

## How to read the table

- **Proof level:** `N` = no hardware (Node test or the page on a fake link); `A` = on an arena, read back by
  the page, no person needed; `P` = a person at the bench (eye, meter or scope).
- **State today:**
  - `ready`: the shared modules on this branch already have the encoders and decoders.
  - `wire`: the firmware has the command, the web side has no encoder yet. It goes into a new module for
    this page (`js/g6-studio-wire.js`), not into `js/arena-wire-g6.js`.
  - `firmware`: waits for the firmware session's contract
    (`controller-modes-range-contract-2026-12-21.md`). Until then the control is disabled and says why.

## The table

| # | Feature | How a user reaches it in G6 Studio | What proves it works | Controller commands | State today |
|---|---|---|---|---|---|
| 1 | Connect and disconnect | **Connect** in the top bar. A wait dialog shows while the controller starts up; its only control is Disconnect. | `A`: the status line fills in. A controller that is not ready gives one message and no connection. `N`: the session's boot-gate tests. | `0xC2`, `0xD1`, `0xCB` | ready |
| 2 | Status line: board, controller firmware, panel count | Always visible in the top bar after Connect. Read only. | `A`: firmware commit and date equal the flashed build; panel count equals the panels fitted. `P`: remove one panel, reconnect, the count drops by one. | `0xCB`, `0xC2`, `0xD1` | ready; the board name waits for a board id (`firmware`) |
| 3 | Status line: mode | Same line. Shows the mode name, or `custom` in amber. | `A`: equals the mode last selected; `custom` after a low-level change made by another tool. | mode read (new) | firmware |
| 4 | Supply power and current | Status line: power in W. Inputs and outputs: one row with volts, mA, the USB-C contract and power-good. Updated once per second. | `P`: all-on at range 0 raises the current, all-off lowers it; the value agrees with a USB-C meter within its stated accuracy (the reading is not calibrated). | `0x9B` | wire; needs a feature bit (open point 5) |
| 5 | Controller load | Status line: busy share in percent, once per second, also during a run. | `A`: low when stopped, higher while a pattern plays. `N`: `tests/test-studio-load.js`. | `0xCA` | ready |
| 6 | Stop | One red **Stop** in the top bar, always enabled while connected. Ends a run, a played pattern and a test frame. | `P`: panels dark; Analog Out, Digital IO and PWM off on a meter or scope. `A`: every output row reads back off. | `0x30` | ready for the display; all outputs off is `firmware` |
| 7 | Mode picker | **Display → Mode**: Standard, Dim, High brightness, 2P imaging. Changes only while the display is stopped. Disabled with a reason on firmware without the mode command. | `A`: read-back equals the choice. `P`: frame-start output at 400 or 100 per second on a scope; Dim is visibly dimmer than Standard. | mode set and read (new) | firmware |
| 8 | Brightness range | **Display → Range**: 0 to 6 (0 = full, each step half). Used by all-on, the test frame and a played pattern. | `P`: each step halves the light (photodiode) and the supply current falls. `N`: the range encoding tests. | last byte of `0xFF`, `0x32`; `0x08` param 11 | firmware (per-trial encoding 0 = stored, 1 to 7 = range 0 to 6) |
| 9 | All on, all off | **Display → All on** and **All off**. All-on is sent in the selected mode at the current range. | `P`: every LED lit, then dark. `A`: supply current rises and falls. | `0xFF`, `0x00` | ready; mode and range are `firmware` |
| 10 | Test frame | **Display → Test frame**: pick one of a few built-in frames (panel numbers, checkerboard, gray steps, one panel at a time), then **Show**. | `P`: the frame on the arena matches the preview on the page, with panel numbers in the right places. `N`: `tests/test-studio-stream-geometry.js`. | `0x32` | ready |
| 11 | Patterns on the SD card: list and preview | **Display → Patterns**: the list of the card's patterns with frame count and size; click one for a preview. Read only. | `A`: the list equals the card's manifest; a preview is drawn from the bytes read. `N`: `tests/test-pattern-block-read.js`. | `0x80`, `0x82`, `0x88`, `0x8C` (through `session.readPatternFile`) | ready |
| 12 | Play a pattern | Select a pattern, set frames per second, **Play**; or **Step** one frame back or forward. | `P`: the pattern moves at the set rate; a step moves one frame. `A`: frame position read-back follows. | `0x08`, `0x70`, `0x72` | ready; range is `firmware` |
| 13 | Analog Out | **Inputs and outputs → Analog Out**: a voltage field and **Set**. The row shows the level the controller confirms. | `P`: meter on the BNC. `A`: read-back equals the value set; with a cable to Analog In 1, that row follows. | `0xA0`, `0xA1`, `0xA3` | ready |
| 14 | Digital IO 1 and 2 | One row each: live level; a choice of Input, Output or Frame start; **Low** and **High** when it is an output. | `P`: scope or meter on the BNC; Frame start shows one pulse per frame. `A`: the level read-back follows Low and High; an input row follows a driven signal. | `0xAA`, `0xAC`, `0xAD` | ready |
| 15 | Digital IO 3 and 4 | One row each, one direction choice for the pair (a confirmation before they become outputs); live level; **Low** and **High** as outputs; edge count as inputs. | `P`: as row 14. `A`: level read-back; edges counted when a signal is applied. | `0xAE`, `0xAF`, `0xAA` | ready |
| 16 | PWM on Digital IO 3 and 4 | In the same rows, as outputs: duty in percent for each port, one period for both. | `P`: scope shows the duty and the period. `A`: read-back equals the values set; the page shows when the controller dropped a duty. | `0x92`, `0x93` | ready |
| 17 | Analog In 1 and 2 | One row each: live voltage and a short strip chart; a mark when the channel is not calibrated. | `P`: a known voltage on the BNC reads correctly. `A`: with a cable from Analog Out, the reading follows the level set. | `0xA4`; the 1 kHz averages come with the contract | ready; averages are `firmware` |
| 18 | Qwiic sensors | **Inputs and outputs**, below the connectors: one row per sensor found, with live values. Read only. Shown only on a board with the jack. | `A`: the sensors fitted are found and give plausible values. `N`: `tests/test-qwiic-drivers.js`. | `0xB0`, `0xB1` | ready; proposed for later (open point 6) |
| 19 | Panels summary | **Panels**: one cell per panel, laid out like the arena: present, chip id and label, panel firmware, temperature, bad replies. **Read panels** refreshes it (the display stops first). | `A`: every fitted panel has a cell with a chip id; an empty position is marked. `P`: a warmed panel reads warmer. | `0xD0` action 2, `0xD1`, `0xDE`, `0xD8`, `0xD4` | wire for `0xDE` and `0xD0` action 2; rest ready |
| 20 | Same on every panel | One line above the grid: firmware, standard window table, Triggered table and configuration checksum are the same on all panels, or which panels differ. | `A`: "all the same" on a uniform arena. `P`: on the mixed bench arena (v0.4 and v0.5) the line names the panels that differ. `N`: a test of the comparison. | `0xDE` | wire |
| 21 | Window-table test | **Panels → Window test**: choose panels, enter four on-times in ns, **Apply for this session**, look at a test frame, **Revert**. Nothing is stored on a panel. | `A`: the active table read back equals the entry; after Revert the active table equals the stored one. `P`: each bank's light follows its on-time. | `0xDC`, `0xDD` action 0 | wire |
| 22 | Open a protocol and run it | **Run → Open** a protocol file, then **Run**. The page lists the patterns the protocol needs and refuses to run when one is not on the card. It shows the trial number and the time left. The run uses the selected mode; it is not recorded. | `P`: the trials appear in order on the arena. `A`: the log has one line per trial; after the last trial the display is stopped. | `0x08`, `0x70`, `0x30` and the output commands above, through `session.runSequence` | ready; mode and range are `firmware` |
| 23 | Pattern rate above the mode's refresh | Checked when a protocol is opened and when a pattern is played: a warning beside the item. | `N`: a test of the check. `A`: the log has the event. | none | firmware (needs the refresh of the selected mode) |
| 24 | Log | Always visible at the bottom: every command with its result, the controller's own error text, warnings. **Save log** writes a local file. | `A`: a refused command shows the controller's reason. `P`: the saved file opens and holds the session. | none | ready |

## Not on the page

| Left out | Where it goes |
|---|---|
| Calibration of Analog In | the bring-up script |
| Recorded runs, rig bridge, closed loop with FicTrac, GitHub save | Arena Studio for now; later stages of G6 Studio |
| Panel firmware update | a bench utility or a later stage (plan decision 39) |
| Storing a window table or a Triggered table; the panel label (`0xDD` actions 1 and 2, `0xDF`, `0xD9`) | the bring-up script |
| Loading, deleting and formatting patterns on the SD card (`0x85`, `0x86`, `0x8F`) | stage 2 |
| Panel display mode, refresh rate, SPI clock, active rows, telemetry switch, raw hex, controller reset | off the page; the mode owns the first two |
| Closed loop from Analog In (Mode 4), Analog Out waveform (`0xA2`) | later; no control today either |
| Rig picker, safe mode, the five locks, replay, scope, post-mortem, themes | not in the prototype |

## Size (estimate; counted again when the page is built)

| | Arena Studio Console | G6 Studio, this table |
|---|---|---|
| Controls (buttons, inputs, selects) | 189 | about 45 |
| Controller commands the page can send | 119 | about 35 opcodes |

## Open points, with the default used if nobody objects

1. **Window-table test (row 21).** Read as: apply a table for this session only to chosen panels, look, revert.
   Storing stays off the page. Default: as written.
2. **Patterns (rows 11 and 12)** are not in the six scope items of the brief, but a pattern from the card is
   the main display output. Default: list, preview and play are on the page; load and delete wait for stage 2.
3. **Digital IO direction (rows 14 and 15).** The plan takes role selectors off the page, but a port cannot be
   both seen as an input and driven as an output without a choice. Default: one small choice per port (1 and 2)
   and one for the pair (3 and 4).
4. **What Stop does to Analog Out.** On a rig whose LED driver is dark at 5 V, 0 V is full light. This is the
   firmware's decision. Default on the page: show the level read back after Stop, whatever it is.
5. **Supply power has no feature bit.** Firmware without `0x9B` answers with an error glyph on the arena, so the
   page must not ask blind. Proposal for the firmware contract: a feature bit for the power input. Default
   until then: ask only when the mode feature is present.
6. **Qwiic (row 18).** The 10-10 v2 has no jack. Default: the row is built when the 10-14 is the target.
7. **Board name (row 2).** The controller reports rows, columns and a build branch, no board id. Default: show
   "10 columns x 2 rows" and the branch; show the board name when the firmware reports an id.
