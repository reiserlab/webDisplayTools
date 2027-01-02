# G6 Studio as a parallel reimplementation of Arena Studio: plan (2027-01-01)

**Status: approved by Michael on 2027-01-01** ("plan is good, soak to python, yes use LAB-220"), after
two interview rounds (28 answers, section 1.2). Tracked in Linear as LAB-220 (section 9).

**Where it stands (2027-01-01, evening).**

- Stage 0 is done: the G6 side tier is on `main`
  ([319](https://github.com/reiserlab/webDisplayTools/pull/319)), the branch `g6-studio` exists, pull
  request 317 is closed and 318 is re-pointed at `g6-studio`.
- The YAML review is approved and merged
  ([320](https://github.com/reiserlab/webDisplayTools/pull/320)):
  `docs/development/g6-protocol-yaml-review.md`. **Where it differs from section 4 of this plan, the
  review wins.**
- Stage 1 (the stack) is done and merged
  ([322](https://github.com/reiserlab/webDisplayTools/pull/322)): all checks pass with the controller
  simulated, and the pass on the bench 10-10 v2 had 0 failed. Not tested on hardware: a write that
  stalls, Chrome's own serial connection, Qwiic sensors.
- Stage 3 (the Console mock-up) is done: reviewed by Michael and merged ([323](https://github.com/reiserlab/webDisplayTools/pull/323)). His
  answers are in section 2.
- Stage 2 (Run and Edit) is in review: draft pull request
  [324](https://github.com/reiserlab/webDisplayTools/pull/324) into `g6-studio`. Checked on the simulated
  controller only; a demo protocol on the bench 10-10 v2 is still owed.
- Stages 4 to 9 are not started.
- This file is the copy for the repository. Paths on the planning computer were taken out; what is not
  in a repository yet is marked so.

The next section is the one-page summary. Everything after it is reference for whoever builds a stage.

## Read this first (one page)

- **What.** A new `g6_studio.html`: a copy of Arena Studio (v0.103) on a G6 stack of its own in `js/g6/`
  (wire format 2 only). Arena Studio is frozen and not edited.
- **Where.** Branch `g6-studio`, served at `https://reiserlab.github.io/webDisplayTools/g6/` and kept there
  by every deploy. A change needs the test check and a Codex review, no candidate. One tooling-only pull
  request goes to `main` by a one-time direct merge.
- **Look.** Marisa's design from the first page stage (dark, mint accent), so G6 Studio cannot be taken for
  Arena Studio. A status row at the bottom of every tab: mode, board, panels, power, load, link.
- **Console.** 11 tools to 7, 2 menus to none, 3 locks to 1, 207 controls to about 140. New: Mode and
  Range, one merged Play tool, "Show on arena" from the Pattern Designer. Analog In keeps a Check with two
  methods: a known voltage, and the Analog Out loopback sweep. Calibration itself is in the bring-up.
- **Run and Edit.** Copied as they are. The Edit tab stays in the page (single-trial test on the open
  connection). Twelve changes, eleven of them forced by the new protocol (section 3).
- **Tests.** One simulator: the one built from the firmware code. It runs in the check of every pull
  request; then the bench 10-10 v2. **The JavaScript simulator is retired** in stage 1, and its file is
  deleted (section 8.7).
- **Cuts.** What the lists mark is decided (Alt skin, old wire and link, dead code, the removed Console
  controls). Anything else is put to you before it is cut.
- **Order.** Two sessions now: A builds the stack and brings the simulator into the tests; B builds the
  `/g6/` path and writes the YAML review. Then one session for the page: Run and Edit, a Console mock-up
  for you, the Console tool by tool, the Designer push, YAML. The 10-14 is parked until the board is here.
- **Settled at the approval.** Soak leaves the page and is run from Python (section 2.15). LAB-220 is the
  G6 Studio issue (section 9). The simulator's missing items went to the simulator session as a request
  (section 8.7).

---

**Reference from here on.**

Decision record this plan continues: the modes-and-pages plan of 2026-12-20 (decisions 1 to 57 and the
direction of 2027-01-01). "d39" below means decision 39 of that table. It is not in a repository; this
plan restates what it uses.

The four inventories this plan rests on (line numbers, opcodes, evidence) are **not in this repository
yet**: `console-inventory.md`, `module-map.md`, `yaml-runner-review.md`, `link-session-review.md`.

Contents: 0 facts checked · 1 decisions · 2 Console cut list · 3 Run and Edit · 4 YAML · 5 module map ·
6 cleanup candidates · 7 release process · 8 stages, tests, briefs, simulator · 9 Linear.

---

## 0. Facts checked against the files

Read from `webDisplayTools` with `git show` and `git archive`; no branch was switched. Firmware facts are
from branch `claude/fw-command-frame` at `a72a323` of the firmware repository
(`LED-Display_G6_Firmware_Arena`).

| Claim in the brief | Result |
|---|---|
| Branch `claude/g6-studio-frame-86bf13` at `c8c9b44` is draft pull request 317 | true; its base is `fix/boot-scan-gate-v2` (pull request 312), not `main` |
| `arena_studio.html` 22,063 lines, `arena_console.html` 4,129, `g6_studio.html` 2,621, `js/arena-runner-g6.js` 2,596 | true on that branch |
| "about 45 modules" | 49 own files (48 JS, 1 CSS), 39,021 lines; with the page 61,084 lines of own code |
| `js/arena-session.js` takes its link class as an option | true (`opts.LinkClass`, `:272-300`); but `isSupported` reads `window.ArenaLink` directly (`:421-424`), so the unchanged session says "not supported" on a page that has only a G6 link |
| `g6-studio-link.js` is generated | true (`scripts/make-g6-studio-link.js`, 893 lines) |
| Link prototype branch `claude/g6-studio-link-lifecycle-proto` at `d1e0e16` | true, local only; the link still comes out of the generator there; its link test passes 187 of 187 |
| The repo already publishes a third path beside the two tiers | only partly: `/ros/` is published when a deploy is started by hand with a commit, and **every push to `main` publishes without it** |

Facts the brief did not state and the plan depends on:

1. **The Arena Studio to copy is not on `main`.** `main` is the release of 2026-12-03 (Studio v0.102). The
   page on the 317 branch also has pull requests 308 and 312, both in the open candidate `2026-12-18` rc4
   (Studio v0.103, draft pull request 310, not released). "Arena Studio frozen" therefore means frozen at
   v0.103 once that candidate is promoted.
2. **The test check runs on every pull request, whatever its base** (`.github/workflows/ci.yml`).
3. **The new firmware retired four raw transfer commands:** `0x84` (download), `0x85` (pattern upload),
   `0x8A` (ZIP of the card), `0xE0` (panel firmware upload). Arena Studio's Patterns tool, card archive and
   firmware picker use all four. Upload is now `0x87` / `0x89` / `0x8B` / `0x8D`, and **no encoder for it
   exists in any web module**: upload is new work, for patterns and for the panel firmware image.
4. **The runner's gap is wider than Digital IO.** Only the trial command checks its reply. All on, All off,
   Stop, frame position, Analog Out and Digital IO level discard theirs (`js/arena-runner-g6.js:2262-2300`);
   a run with refused commands ends COMPLETED and is committed like a clean one.
5. **The Run tab has no mode selector and no duty field.** Those are in the Console. What must change in Run
   and Edit is short (section 3).

---

## 1. Summary

### 1.1 The plan in one page

Moved to the top of this file ("Read this first").

**Size, estimated.** Page 22,063 lines → about 16,000 after the Console stage → about 8,000 if Run and
Edit code moves to module files. Left out at the copy: the Alt skin (3,779 lines and about 30 hooks), the
old wire and link (3,919 lines), about 500 lines of capability gating, the second panel firmware tool,
calibration, both menus.

### 1.2 Decided by Michael on 2027-01-01

| # | Question | Answer |
|---|---|---|
| 1 | "Private mode?" | **No private mode on the page.** Private firmware commands are off the page (Python library, bring-up). One Advanced unlock in the Console for things that destroy data or change stored state |
| 2 | Panel firmware update | One path: "Program…" inside Panels info, in the Advanced area. The older Panel firmware tool is deleted |
| 3 | Analog In | Live values and chart, the calibration record read-only, Check against a known voltage. Calibration steps, deadband and Clear go to the bring-up. **Changed by M21: the loopback sweep stays, inside Check** |
| 4 | LED at Stop | Follow Stop = 0 V (d52). The LED tool and "TURN OFF LED" are removed; the runner writes no 5000 mV. A rig whose file declares an LED on Analog Out gets a warning at Connect that Stop drives it to full power |
| 5 | Port roles | Advanced area. His words: "keep in advanced area, but let's make sure to bundle DIO3/4 also. we want this simple!" **My reading:** one "Port roles" block in Advanced holds the role of every port: Analog Out, Digital IO 1, 2, and the 3/4 pair with its edge logging. The I/O tool is one row per port: role (read-only), live level, and a level or PWM control when the port is an output |
| 6 | Arena Trial, Step frames, Test display | **Merged into one Play tool** |
| 7 | Paste and the file stream | Removed. His words: "we do need to give users a quick way to push a pattern from a pattern editor tab onto the display … Need something slick (ideally without github)" |
| 8 | Controller health, Reset controller | Both in Advanced. Health becomes "Save diagnostics". Get IP, frame counters and raw hex are removed |
| 9 | Pattern push | Tab to tab, one button: "Show on arena" in the Pattern Designer sends the pattern to an open G6 Studio tab |
| 10 | Where G6 lives | His words: "I want the G6 tools accesible via github pages by next week, and if that requires them being on main, then I think we need B, but if we can serve pages over web via A, then A is preferred." It does not require `main`: **own branch, `/g6/` path** |
| 11 | Tooling change to `main` | One-time direct merge of the tooling-only pull request, after the test and tiers checks are green; candidate `2026-12-18` is rebuilt afterwards |
| 12 | Old `duty` key | Refused, with the trial named. No conversion. The two sample protocols are rewritten |
| 13 | What rides along in the copy | All four: replay and scope, remote control, GitHub save and course pipeline, soak and post-mortem kit. The Alt skin is left out. **Reopened by M23: soak, default off the page** |
| 14 | Restructuring | A module per Console tool at the moment it is ported. Run and Edit stay inline until the Console is done |
| 15 | Prototype page | Renamed, kept unlinked as the test harness for the new stack, deleted when the new page passes the same hardware pass |
| 16 | Stage order | Run and Edit first, then the Console tool by tool, with a mock-up for review before the Console code |
| 17 | Review per stage | Cleanup list of the touched area applied, lines before and after, Codex review before the commit, feature table row updated |
| 18 | Sessions | Two in parallel (stack; tooling plus YAML review), then one for the page stages |
| 19 | A refusal during a run | Counted and logged with the controller's text; the run goes on, ends "finished with N errors" in the warning color, and is not committed as a clean run |
| 20 | Role check before a run | The run is refused; the message names the port and points to the rig file and "Apply rig I/O". The page never changes a role on its own. Test runs too |

Also his, earlier the same day: the power section in the status row (section 2.14), and "I won't have a
10-14 board until next week, so that needs to be parked."

**Second round, after he read the plan** ("read the plan, I like it, but long!!"):

| # | His words | What the plan does |
|---|---|---|
| 21 | "loopback sweep -- shouldn't this be part of calib check? so I think we'd keep it (if this is AO to AI), no?" | It is Analog Out to Analog In (`arena_studio.html:8441-8501`): Analog Out steps from 0 to 5000 mV, the input is read 3 times per step, Analog Out is put back. **Kept, inside Check** (section 2.8) |
| 22 | "can status bar -- power and teensy load be visible in the Run view? we can move these to bottom row (in both views) if top is too busy (it is, right?)" | Yes, the top bar is full. **A status row at the bottom of every tab** (section 2.2) |
| 23 | "I'm not sure we need soak visible in the studio. let's review the options...but why not have soak moved only to python tools (does it use the runner somehow)?" | It does: the soak loop calls the page's own run path (page, session, runner) and needs the rig bridge. **The loop leaves the page and soak is run from Python, two ways** (section 2.15). Confirmed by him: "soak to python" |
| 24 | "we need to keep the designer in the page since it's the only way to test single trials directly (while holding the connection open)" | **The Edit tab stays in the page.** Cleanup candidate 1 is rewritten (section 6) |
| 25 | "altskin can go and sounds like much else can go to, but when we get there, ask me about anything non-obvious to cut" | **Rule for every stage** (section 6): the decided cuts are in the lists; any other cut is asked first |
| 26 | "to what extent is using the simulator being enforced now in the development and testing? I think it should be central" | Today it is not enforced for the web tools (section 8.7). **The firmware-built simulator becomes the main test target**, in the check of every pull request |
| 27 | "can we restyle the page now following the design templates from Marisa -- visually distinguishing the pages would be helpful" | **Yes, at the copy (stage 2).** Her hand-off covers Run and Edit; it marks the Console design as pending, so the Console mock-up is drawn in the same design for his review (section 3, item 12) |

| 28 | "I want to make sure the plan includes the goal of retiring the javascript simualtor and ONLY using the new firmware-based simualtor!" (after the approval) | **Yes, as a goal with a date: stage 1.** No G6 file loads `js/g6-studio-sim.js` after stage 1, the file is deleted, and no `js/g6/sim.js` is written (section 8.7) |

And: "as soon as we start, let's add notes to linear G6 studio issue saying in progress and explaining the
plan and what stage we're at" (section 9).

### 1.3 Still open, each with a default

The implementation follows the default unless Michael says otherwise.

| # | Open point | Default |
|---|---|---|
| O1 | Names | Branch `g6-studio`; modules in `js/g6/`; the new page is `g6_studio.html`; the prototype page becomes `g6_bench.html` |
| O2 | Pull requests 317 and 318 | The branch `g6-studio` is created at 317's head (`c8c9b44`); 317 is closed with a note that its commits are the base of the line; 318 (bring-up) is re-pointed at `g6-studio`. 312 goes through the normal release |
| O3 | When candidate `2026-12-18` is rebuilt after the tooling merge | Michael's call; nothing in this plan waits for it |
| O4 | Where "Save diagnostics" and "Reset controller" sit | In the Advanced area, beside the log |
| O5 | Window-table test | Advanced area (it changes panel state for the session); d39 keeps it on the Console |
| O6 | Pattern "Add" sources | All six kept (local file, local folder, library, course repo); one new upload path underneath |
| O7 | GS2 (binary) test figures | Kept if the new firmware still plays GS2 frames; stage 1 checks it on the simulated controller and the board |
| O8 | A Test run while the mode reads `custom` | Allowed with a warning; a recorded run is refused (d36) |
| O9 | Ranges 5 and 6 in 2P imaging | Allowed, with the mark and a line in the run log (documented limit) |
| O10 | A pattern with more rows than the controller drives | Plays with a prominent warning; the run log stores file rows and driven rows (d55) |
| O11 | Link timeouts | A table by command as the frame spec suggests (1 s default; longer for card, scan and panel programming commands) |
| O12 | Browser storage and window names | G6 Studio uses its own key prefix and its own window names, so it never shares settings with Arena Studio on the same origin |
| O13 | YAML `version:` | Stays 3; the G6 profile refuses retired keys. The YAML review (section 4) confirms or changes this, and Michael approves the review before it is built |
| O14 | Telemetry module | Shared if the new firmware's telemetry records are unchanged; stage 1 checks. Otherwise a G6 copy |
| O15 | "Fully featured" (when G6 joins the tiers) | Every row of the feature table proven on the 10-10 v2 and the 10-14, and the "done when" of the 2026-12-20 plan run by someone other than Michael |
| O16 | The mock-up | **Done 2027-01-01:** `docs/g6-console-mockup.html`, reviewed by Michael in two rounds and merged ([pull request 323](https://github.com/reiserlab/webDisplayTools/pull/323)). His answers are in section 2 |
| O17 | Linear | **Decided and applied 2027-01-01:** LAB-220 is the G6 Studio issue (section 9) |
| O18 | Soak (M23) | **Decided: option A.** Off the page; run from Python (section 2.15) |
| O19 | Where the web tests get the firmware-built simulator | A pinned copy on the branch, in `sim/`: the WebAssembly build, its page file, `world.txt`, and a file naming the firmware commit it was built from. A pixi task refreshes it |
| O20 | `g6_studio.html?sim=1` | The served page can run on the simulated controller, under a banner "simulated controller". Anyone can try the page at `/g6/` with no board |
| O21 | Light theme | Dropped: one look. Asked at stage 2, by the rule of M25 |
| O22 | Power read during a run | Every 10 s on the background lane, if session A measures no effect on frame timing; otherwise only at run start and end |
| O23 | The Pattern Designer's look | Unchanged until G6 joins the tiers (it is a shared page) |
| O24 | Panel readings for the Panels card (section 2.2) | Read only while no run is active, once a minute; during a run the card shows the last reading with its time. Stage 4 measures the cost before it is switched on |

Not verified anywhere, to be tested on the bench in stage 1: that `writer.abort()` in Chrome drops the
queued bytes of a real stalled USB port.

---

## 2. The Console cut list

Inventory: every control of the Console tab of `arena_studio.html` (HTML lines 3113-3596) at `c8c9b44`,
checked by script (223 ids, 119 Console actions, all listed). Line numbers and opcodes per control:
`console-inventory.md` (not in this repository yet).

**Numbers today.** 11 tools, 2 menus, 207 fixed controls (219 with the two dialogs), 3 locks inside the
Console. The page can send 62 controller commands, 60 of them from the Console. ("119 commands" in the
earlier inventory was the count of Console actions.)

**Marks.** K = keep. A = keep, in the Advanced area. R = not on the G6 page; the row says where the
function lives afterwards. N = new. "d" = decision number of the 2026-12-20 plan; "M" = Michael's answer
number in section 1.2.

**Rules the marks follow.**

1. Every output can be exercised and every input can be seen from the Console (d39). No R removes the only
   way to drive an output or see an input.
2. Stop turns everything off (d40, d52).
3. Settings that the operating mode owns are not on the page (d9, d51, M1).
4. Calibration is done outside the web pages (d12, d13, M3).
5. We want this simple (M5).
6. Explanations go into tooltips. Warnings and refusals stay visible on the page (R8).

**Reviewed on the mock-up.** Michael reviewed the Console mock-up in two rounds on 2027-01-01
(`docs/g6-console-mockup.html`, [pull request 323](https://github.com/reiserlab/webDisplayTools/pull/323), merged into `g6-studio` as `e3ee4ea`). His
nine answers, R1 to R9, are written into the sections named here. Where the mock-up and this section
differ in layout, the mock-up is what stage 4 builds.

| # | Answer | Section |
|---|---|---|
| R1 | Play is compact: three short rows. A click on a test figure shows it at once | 2.6 |
| R2 | Two columns of tools; each tool always in the same column | 2.4 |
| R3 | One Range for the Console, in the top strip | 2.4, 2.6 |
| R4 | Advanced as drawn | 2.1 |
| R5 | What the status row drops when the window is narrow | 2.2 |
| R6 | A card on each item of the status row, with a short history (new) | 2.2, 2.14 |
| R7 | One status row, at the bottom | 2.2 |
| R8 | Explanations in tooltips | rule 6 |
| R9 | Open at the first start: Patterns, Play, I/O, Analog In | 2.4 |

**Behavior that a static page cannot show, for stage 4** (from the Codex reviews of the mock-up):

- STOP during the loopback sweep also cancels putting Analog Out back. During a sweep, Analog Out cannot
  be set by hand.
- STOP while a pattern is still loading prevents the start.
- Ports 3 and 4 show the direction that the controller reports, not the one asked for. A change to
  outputs asks first.
- Revert of the window-table test stays reachable after Advanced is locked again.
- Program… names the panels and the image before it starts, and shows partial success and failed checks.
- A power reading that is missing or old does not look like a good one.
- At phone width a link with faults stays in the status row.
- With several warnings at once, none is cut off without a way to read it in full.

### 2.1 The three places (M1)

| Place | What is there | Who |
|---|---|---|
| Console | Exercise outputs, see inputs, load patterns, play, read panels | every user |
| Advanced area | One unlock (today's Safe mode / Advanced mode) in place of three locks: format the card, delete a pattern, port roles, panel firmware update, window-table test, Save diagnostics, Reset controller | a user who unlocks it |
| Not on the page | Panel display mode, refresh rate, SPI clock, raw bytes, panel rows, calibration, telemetry switch, card diagnostics, LED scan, raw panel message, PD control. They stay in the firmware and are reached from the Python library `arena_interface` and the bring-up script | developers, bring-up |

**As drawn in the mock-up (R4).** The one unlock is in the top bar. An Advanced entry under the tools
holds Port roles, Format the card, Save diagnostics and Reset controller. Delete a pattern (×) shows
inside Patterns, and Program… and the window-table test show inside Panels, once unlocked.

### 2.2 Top bar and status row (M22)

The top bar is full today: status, rig, four chips, the tab switch, Connect, Settings. The read-outs go
to a **status row at the bottom of every tab**, above the footer's build stamp: the same row in Run, Edit
and Console.

| Where | Control or read-out | Mark | Reason |
|---|---|---|---|
| Top bar | Connect | K | Refuses a controller without feature bit 20 and says so; never tries the old form (d2) |
| Top bar | Status dot and text | K | |
| Top bar | Rig tag, rig mismatch chip, Qwiic chip | K | |
| Top bar | Run / Edit / Console switch | K | the open tab carries the mint underline of Marisa's design |
| Top bar | Safe mode chips | K, as the one unlock | M1 |
| Top bar | MAC chip | R as a chip | in the status row's details panel |
| Status row | Mode (Standard / 2P imaging), or `custom` in amber | N | d5, d51; read with `0x1E` |
| Status row | Board and firmware build | N | d44 |
| Status row | Panels found (n of m); "panels not scanned" warning | N | from the prototype |
| Status row | **Power section** | N | Michael, 2027-01-01. Section 2.14 |
| Status row | Load (controller busy share) | K | d44. Moves from the Console strip, so it shows on every tab. Read about once a second, also during a run, as today |
| Status row | Link chip ("link clean · N commands"; counts on hover) | N | from the prototype (`0x9C`) |
| Page | Notice bars | K, fixed height | The prototype's notice moved every control 47 px when it ended; a press could land on the wrong button |
| Page | Start-up wait overlay with Disconnect | K | the start-up gate is still needed on the framed link |
| Settings | Rig picker and its lock, GitHub block and its lock, log level | K, unchanged | not Console |
| Settings | Theme | R (O21) | one look |
| Settings | "Controller events" poll interval | R | one fixed interval |

**From the mock-up review.**

- **One status row, at the bottom only (R7).** Its items, in order: mode, board, panels, power, load,
  link.
- **When the window is narrow (R5),** the row drops in this order: firmware build and command count,
  board, load, link. Mode, panels and power always stay. An "all" entry at the end of the row lists
  every item in full.
- **A card on each item (R6, new).** Michael: "a mouse over each items in bottom row could pop up a
  small card with full info and a bit of time history". Mode and power list their changes. Power,
  load, panels and link show the last 10 minutes as a small graph: supply current, load, warmest
  panel, commands per second. The history is kept in the page's memory since Connect and is not
  stored.
- **No separate details panel.** What this section and section 2.3 put into a "details panel" is on
  the card of the item it belongs to. The Board card has the size and the driven panel rows, the
  firmware build and date, the MAC address and the running time. The Link card has the counts.
- **Open (O24):** the graph of the warmest panel needs a panel read at intervals, which the page does
  not make today.

### 2.3 Controller menu and Debug menu (26 controls): both menus go

| Control | Mark | Where it lives afterwards |
|---|---|---|
| Get info | R as a button | read at Connect; details panel of the status row |
| Get IP | R | Ethernet is not a supported link; the command is a stub |
| Get frames sent, Reset frames sent | R | Python, bring-up; the metronome counters are in Save diagnostics |
| Panel display mode: select, Set, Get | R | rule 3; replaced by the Mode picker |
| Panel rows: field, Set, Erase | R | stored by the bring-up; the page shows the rows read-only |
| Panel rows: read-out | K | details panel |
| SPI MHz: field, Set, Get | R | rule 3 |
| Refresh Hz: field, Set, Get | R | rule 3 |
| Raw hex field and Send | R | Python library (M8) |
| Telemetry ring on / off | R | always on |
| Controller health (with crash report) | A | "Save diagnostics" (M8) |
| Reset controller | A | with a confirm (M8) |
| Controller lock, Debug lock | R | one unlock |

### 2.4 Console strip, Mode and Range

| Control | Mark | Reason |
|---|---|---|
| Mode picker: Standard, 2P imaging | N | d5, d51. Only while the display is stopped |
| Range 0 to 6 | N | d26, d37. One value for the Console, in the top strip (R3): All on, test figures, and Play unless "the pattern's own" is chosen. Ranges 5 and 6 carry a mark in 2P imaging |
| All on | K | at the Console's range (d38) |
| All off | K | |
| STOP | K | always available; every output off (d40); the page shows the Stop reply's status |
| Console hint, rig caption | K | |
| Busy chip | R | dead: nothing writes to it |
| Tool rail | K, 7 tools | Patterns, Play, I/O, Analog In, Qwiic, Panels, Closed loop |

**Layout, from the mock-up review.**

- **One strip above the tools:** Mode, Range, notices, All on, All off, STOP.
- **Two columns of compact tools (R2).** Left: Patterns, Play, Qwiic, Closed loop. Right: I/O, Analog
  In, Panels. A tool is always in the same column. Its buttons are in its title line, and a row shows
  only when it applies. Six tools fit at 1440 × 820.
- **Open at the first start (R9):** Patterns, Play, I/O, Analog In. Afterwards the page remembers what
  was open.

### 2.5 Patterns (14 controls plus 3 per row)

| Control | Mark | Reason |
|---|---|---|
| Card list, Refresh, file count | K | |
| PS-RAM view, Read PS-RAM | R | a placeholder that sends nothing (d21) |
| Info and preview of the selected pattern | K | shows the stored range; marks an old file that stores a duty |
| Add: local file, local folder, library (file, folder), course repo (file, folder) | K | **new upload code** (fact 3) |
| Download ZIP | K | block reads only |
| Purge (format the card) | A | wipes the card, the panel firmware image included |
| Row: select, D (download one) | K | |
| Row: × (delete one) | A, with a confirm | today it has no confirm |

### 2.6 Play: one tool in place of Arena Trial (8), Step frames (5) and Test display (16 + 5) (M6)

Michael reviewed the mock-up (d23, M16). His words on the first one: "I like the design, but the two
rows seem a bit bulky, can we try to make it more compact, ideally 3-4 tools can fit on screen at
once". Accepted in the second (R1): **three short rows**, which are the source, "play as", and the
range with Start and Stop. A click on a test figure shows it at once, without Start. The content:

| Part | Content | From |
|---|---|---|
| Source | the pattern selected in Patterns · a test figure (Full-field with level, Panel map, Orientation, Checker, color bank A to D) · "From the Designer" (section 2.13) | Arena Trial, Test display |
| Play as | open loop (rate, start frame, duration) · show frame (previous, frame number, Go, next) · closed loop (gain) | Arena Trial modes 2, 3, 4; Step frames |
| Range | "the pattern's own" (preselected) or the Console's Range in the top strip (R3). Play has no 0 to 6 field of its own | replaces three duty fields (d26) |
| Grayscale for figures | GS16 / GS2 | Test display (O7) |
| Start, Stop, state line | | |

Removed: the duty fields, the hidden pattern index field, "Load pattern" as a separate step, the Paste dialog
and "Load .bin/.pat" (M7). 34 controls become about 20.

### 2.7 I/O (31 controls): one row per port (M5)

| Row | Shows | Control when the port is an output |
|---|---|---|
| Analog Out | role, level in mV | mV field, Set |
| Digital IO 1, 2 | role, live level | LOW, HIGH. A refused level is shown as refused |
| Digital IO 3, 4 | direction, live level, edges seen (when edge logging is on), Clear | LOW, HIGH; PWM duty, Set; frequency for both, Set; Both off |

| Other control | Mark | Reason |
|---|---|---|
| Apply rig I/O | K | roles and start levels come from the rig file; its panel-mode part is deleted |
| Read state, Get, Read | R as buttons | the rows are live |
| Role selects: Analog Out, Digital IO 1, Digital IO 2; Digital IO 3/4 Inputs / Outputs; edge selects | A | one "Port roles" block (M5) |
| "analog in role" select | R | dead: its only other option is always disabled |
| Analog In "Read" in this tool | R | duplicate of the Analog In tool |

### 2.8 Analog In (23 controls) (M3, M21)

| Control | Mark | Reason |
|---|---|---|
| Live, rate, Reset, values, bars, 30 s chart, flags | K | |
| Supply current | N | d44 (mean over 35 ms, as in the prototype) |
| Calibration record: state line | K, read-only | "calibrated on …" or "repeat the calibration" |
| Check, method 1, a known voltage: V, Check, Copy CSV | K | "the page only checks" (d13) |
| Check, method 2, the Analog Out loopback sweep (4 controls) | K | M21. Needs the cable from Analog Out to the input. Analog Out steps from 0 to 5000 mV, the input is read 3 times per step, the result is shown against the stored calibration, and Analog Out is put back. Refused while a run is active |
| Calibration: Read, Copy record, Save to repo, channel, method, Start, Cancel, V, Sample, Commit, deadband, Set, Clear (13) | R | bring-up (rule 4) |

### 2.9 Qwiic (17), Closed loop (6 + 4): unchanged

| Control | Mark |
|---|---|
| Qwiic: Scan, device table, pick, Read, Live, rate, Download CSV, device options, Copy as rig YAML | K |
| Qwiic: bump threshold, Arm, Check | K |
| Qwiic: servo channel, pulse slider and number, wide, Go, Center, Release, All off | K (an output) |
| Closed loop: bridge address, Connect, activate, FicTrac port, coupling, presets, log Console session | K (d53) |

The Qwiic tool's title and note say "arena_12-18"; the text is corrected.

### 2.10 LED (4 controls): removed (M4)

The tool is Analog Out under another name, and its OFF writes 5000 mV. On G6, Stop means 0 V. A rig whose
file declares an LED on Analog Out gets a warning at Connect: Stop drives this LED to full power. The same
applies to "TURN OFF LED" in the Run view.

### 2.11 Panels (Panels info 15, Panel firmware 13 + 3) (M2)

| Control | Mark | Reason |
|---|---|---|
| Read (temperatures), Repeat, color by, Count from now, grid, panel detail, Rescan | K | |
| Identity and window tables of every panel, with the verdict "the same on every panel" | N | d42; from the prototype's Read panels |
| Window-table test (this session only) | N, A | d39 (O5) |
| Program…: select (differ / all / none), Choose image, Info, check each, Program selected, Verify selected, Stop, Copy report | A | one path. The image upload is new code (`0x87` with target `0xFF02`) |
| Panel firmware tool (13 controls and the picker dialog) | R | the older twin; limited to panels 1 to 20 |

### 2.12 Log strip

| Control | Mark |
|---|---|
| Resize, Copy, Clear, hide | K |
| Save to a file | N (from the prototype) |
| Save diagnostics: health, crash report, link and metronome counters, in one file | N, A |
| Reset controller | A |

### 2.13 New: "Show on arena" from the Pattern Designer (M7, M9)

- A button in the Pattern Designer sends the open pattern to a G6 Studio tab of the same browser and the
  same site path. No file, no GitHub.
- In G6 Studio the Play tool shows the source "From the Designer" with the pattern's name. The current
  frame appears on the arena at once (streamed). Start plays the whole pattern, streamed from the computer.
  "Add to card" stores it with the upload path.
- If no G6 Studio tab is connected, the Designer says so.
- The two tabs talk over a browser channel whose name carries the site path, so a Designer on Production
  never reaches a G6 Studio tab.
- A pattern whose size does not fit the controller is refused with the reason, as for a card pattern.

### 2.14 New: power section in the status row

Michael, 2027-01-01 about 09:39, relayed by the planning session: "for now I would request that the
G6-studio should compactly show whether there is a PD contract or not, and what it is. We should have a
very small power section of the status bar". Reason: USB-C PD is flaky on the bench and is cured by
unplugging and plugging in again. Checked against the firmware (`src/commands.h:88`,
`src/PowerInput.h:56-71, 125-133`, `src/constants.h:311`).

- **Fields used** of the status record: byte 1 flags (`0x02` power good, `0x08` input voltage present,
  `0x10` contract, `0x20` PD on), byte 2 PD state (0 off, 1 to 3 negotiating, 4 contract, 5 no answer,
  6 rejected, 7 bus error), byte 3 CC line, bytes 8-9 supply current in mA, bytes 10-11 contract mV,
  bytes 12-13 contract mA.

- **Read:** `0x9B` in its plain form, only when feature bit 16 is set.
- **With a contract:** `USB-C 5 V 5 A`, normal color. Hover: CC line, supply current now, PD messages.
- **Input voltage, no contract:** `USB-C: no contract`, warning color, with the hint "unplug the supply and
  plug it in again". When no source is seen on either CC line, the hover says so.
- **PD off:** `USB-C 5 V, PD off`. **Chip not answering:** `USB-C: no answer`, warning color.
- **A board without the PD input (feature bit 16 clear):** the section is not shown.
- **Where:** in the status row at the bottom, so it shows in the Run view too (M22).
- **Card (R6):** the supply current of the last 10 minutes as a small graph, the value now, and the
  list of contract changes since Connect with their times. It takes the place of the hover texts
  above. A reading that is missing or old is marked as such.
- **How often:** at Connect, then every 5 s on the background lane while no run is active. During a run
  every 10 s on the same lane, which gives way to run commands (O22; the load read-out already asks once
  a second there). The record is the firmware's own copy (`PowerInput::status`), so a read starts no
  traffic to the PD chip. The readings at run start and run end go into the run log, and so does a change
  of the contract during a run, with its time.
- **Test:** a unit test of the record decoder with four records (contract, no contract, PD off, refused);
  one step of the browser smoke for each display; one read-only step in the hardware pass. The
  firmware-built simulator always reports a 5 V 5 A contract today (section 8.7, row 2), so until it has a
  setting the other displays are tested on the decoder only.

### 2.15 Outside the Console, touched by the same decisions

| Control | Mark | Reason |
|---|---|---|
| Run view: All on, All off, Stop | K | they show the reply's status |
| Run view: "TURN OFF LED" | R | M4 |
| Edit view: "Verify panels" | K | unchanged command |
| Protocol menu: Soak | R from the page (decided, O18) | below |
| `Studio.setSdDiag()` typed in the browser's developer console | R | Python |
| `arena_console.html` | not copied | it stays with Arena Studio |

**Soak: option A, decided (M23).** Facts: the soak loop (`arena_studio.html:13646` on, about 225 lines) calls
`Studio.runOnce`, the page's own run path, so it soaks page, link, session, runner and controller
together. It needs the rig bridge, is hidden in safe mode, and cannot run together with remote control
(both drive `runOnce`).

| Option | What | For and against |
|---|---|---|
| **A (chosen)** | The loop leaves the page. Soak is run from Python, two ways: the controller alone with `arena_interface` (exists; used for the overnight runs), and the whole page stack by a Python loop over remote control, which starts runs through the same `runOnce` | Nothing to see in the Studio; one place for soak logic; about 225 lines fewer. The Python loop over remote control is new and small |
| B | It stays, in the Advanced area | No new work; one more thing on the page |
| C | The code stays with no menu entry, started by a URL flag | Not visible, but the code is still in the page |

With every option the fault capture stays (`studio-postmortem.js`: what the page does when the controller
restarts during a run). It is not soak.

### 2.16 What the cut comes to (estimate)

| | Arena Studio | G6 Studio |
|---|---|---|
| Tools on the rail | 11 | 7 |
| Menus | 2 | 0 |
| Locks in the Console | 3 | 1 |
| Fixed controls in the Console | 207 | about 140, of which about 25 in the Advanced area |
| Controller commands the Console can send | 60 | about 45 |

---

## 3. Run and Edit tabs: only what must change

Both tabs are copied as they are, and the Edit tab stays in the page (M24). Line numbers are
`arena_studio.html` at `c8c9b44`; detail in `yaml-runner-review.md`, item 4.

| # | Where | Change | Why |
|---|---|---|---|
| 1 | Connect (`4715-4773`) | Require feature bit 20; read mode, board, power; no rig I/O apply of the panel mode | framed link only; mode replaces panel mode |
| 2 | `assertPanelMode`, `assertRefreshHz` (`11476-11510`), `js/controller-settings.js` | Deleted. One mode assertion in their place: select the protocol's mode with `0x1D`, check the `0x1E` record, refuse a recorded run while the mode reads `custom` | each old setter would put the controller in `custom` (d36) |
| 3 | Run preflight (`13597-13644`), single-condition test (`14064-14079`) | Add the role check (M20), the old-`duty` refusal (M12), the old-pattern flag of `0x88`; allow a pattern with more rows (O10) | new refusals exist |
| 4 | Capability gating (`11239-11394` and about 500 lines elsewhere) | Removed: one firmware generation | d2 |
| 5 | All on, All off, Stop buttons (`5080-5099`); run events (`3917-3938`) | Show the reply's status and the controller's text | a refusal is now possible |
| 6 | "TURN OFF LED" (`5102-5107`); runner's 5000 mV after Stop | Removed (M4) | d52 |
| 7 | Run end and commit (`4175-4191`) | "finished with N errors" in the warning color; not committed as a clean run (M19) | the runner now counts refusals |
| 8 | Card archive after a run (`4208-4241`); pattern upload for a protocol | Block reads and the new upload | retired commands (fact 3) |
| 9 | Edit: Controller card (`16860-16902`) | `mode` in place of panel mode and refresh | section 4 |
| 10 | Edit: `duty` field of a trial (`18833`, `20484`, `20530-20556`; schema `js/plugin-registry.js:93-107`) | `range`: "the pattern's own" or 0 to 6 | d26 |
| 11 | Edit: commands hidden by arena generation (`15973-15982`, `20291-20293`) | Removed | G6 only |
| 12 | Whole page | Marisa's design in place of the page's theme block (colors, fonts, the tab underline); the bottom status row (section 2.2). Run and Edit move toward her mock-ups only where no behavior changes | M22, M27 |

**Run log, new fields:** the protocol's mode and the `0x1E` record; range per trial (YAML value and byte
sent); each refused command with the controller's text, and the count; the Stop status; link and metronome
counters at start and end; file rows and driven rows; the old-pattern flag; board id; port roles; the power
record at start and end. **Side finding:** runner warnings never reach the browser log
(`js/studio-runlog-adapter.js:21-36`); fixed with item 7.

**The look (M27).** Source: Marisa's design hand-off of 2026-11-11: `design-handoff.md`, mock-ups and
exported HTML and CSS for Run, Edit and the Pattern Designer. These files are not in this repository; it
is public, so they come in only with her OK. Tokens (`global.css`): page `#171B1E`, panel `#20262B`, border `#343B40`, text `#E5E9ED`,
secondary text `#AAB5BC`, accent `#85B99A`, hover `#A4CEB3`, warning `#FF9800`; fonts IBM Plex Mono and
JetBrains Mono, served from the repo and not from a font service. Her hand-off says: keep every function,
add no experiment behavior; the Console design is "pending". So stage 2 applies the tokens and the tab
bar, and the Console mock-up of stage 3 is drawn in the same design.

**Protocol-independent, untouched:** trial order editing, variables, the YAML pane, condition import,
runtime variables, the metadata form, remote control, the bridge, replay, the scope, GitHub save.

---

## 4. YAML: what the new protocol changes

**Done and approved on 2027-01-01: `docs/development/g6-protocol-yaml-review.md`
([320](https://github.com/reiserlab/webDisplayTools/pull/320)). Stage 6 builds from that document, not
from this section.** It differs from this section in two points: `ledDrive` and `led_activation` are
refused until the LED runs from PWM, and a 2P run on a rig with a lower refresh limit warns at every run.

What follows is the proposal as the plan had it. Detail: `yaml-runner-review.md`.

| Key | Today | G6 |
|---|---|---|
| `controller.panel_mode`, `controller.refresh_hz`, `controller.refresh_policy` | parsed (`js/protocol-yaml-v3.js:348-391`), asserted before a run | **refused**, line named |
| rig `defaults.panel_mode` (7 of 9 rig files), `limits.max_refresh_hz` | read | ignored by G6 Studio with one notice; the rig files are not edited (Arena Studio uses them) |
| `controller.mode` | not parsed | **new**: `standard` (default when absent) or `2p_imaging`; one mode per protocol (d36) |
| per trial `duty` | 12th byte of the trial command (`js/arena-runner-g6.js:166-172`) | **refused**, trial named (M12) |
| per trial `range` | not parsed | **new**: 0 to 6; absent = the byte stored in the pattern. On the wire 0 = stored, 1 to 7 = range 0 to 6 |
| `allOn` command | sent with no range | sent with a range: the trial's, else the pattern default (the review proposes the rule) |
| `stopDisplay` between trials | blanks the display | now also drops every output: the review lists protocols that use it between trials and proposes `allOff` there |
| `setDigitalOut` | ports 1 and 2; never refused | can be refused; checked before the run (M20) |
| pattern, play mode, `frame_rate`, `gain`, `frame_index`, `setPositionX`, `setAnalogOut`, FicTrac | | unchanged |
| `ledDrive` on Analog Out | sets a level; 5000 mV after Stop | level commands unchanged; no write after Stop; warning at Connect (M4) |
| Unknown keys | kept and silently ignored | the review proposes a warning |
| `logging:`, loop input, level and PWM on Digital IO 3/4 | not in YAML | **not in this plan**: they are item 12 of the 2026-12-20 plan (YAML parity) and follow after the port |

**`js/v3-import.js`** copies conditions between version 3 files. It is not compatibility code and stays
shared. There is no version 1 or 2 importer in the Studio, only a refusal.

**Samples:** 2 of 11 sample protocols use `duty`; none uses `panel_mode` or `refresh_hz`. Two test
fixtures use `duty` and `panel_mode`. One example is version 1 and cannot be opened.

**How it is built (default O13):** one YAML module shared by both pages, with a G6 profile that the G6
page passes in. The profile refuses the retired keys and accepts the new ones; Arena Studio's behavior is
unchanged and its tests must stay green.

**Questions the review answers with a proposal for Michael:** names of the mode values; which range
`allOn` uses; `stopDisplay` between trials; whether unknown keys warn or fail; what becomes of
`panel_firmware` and the rig's `strict`; whether `frame_index` is 0- or 1-based in the documents.

---

## 5. Module map

All modules `arena_studio.html` loads: 49 own files, 39,021 lines (table with purpose, users and tests per
module: `module-map.md`, part A). Three groups.

### 5.1 G6 versions, in `js/g6/`

| G6 module | Lines today | Comes from |
|---|---|---|
| `wire.js` | 2,624 + 1,014 | One module from the prototype's `g6-studio-wire.js` and the parts of `arena-wire-g6.js` still needed. Commands become typed (no guessing from bytes). Upload encoders are new |
| `frame.js` | 636 | Prototype's `g6-studio-frame.js`. The wire core (frame build, reader, CRC, limits) as is; the translation from old command layouts goes once commands are typed |
| `link.js` | 1,475 generated | **Hand-written**, about 1,200 lines, on the design of the link prototype branch (`requestStep`, `_after`). Web Serial handling (port choice, open with roll-back, reconnect, teardown, two lanes) is taken over from `arena-link.js`. Dropped: length-prefix de-framing, echo matching, the 5 s late-reply window, the receive flush, the raw bulk path |
| `session.js` | 1,953 | **Trimmed copy** of `arena-session.js`. Kept: start-up gate, open limit, reconnect to the expected controller, stuck-port handling, block reads as the only file read. Dropped: stream reads, the macOS switch. New: upload |
| `runner.js` | 2,596 | Copy of `arena-runner-g6.js` with the fixes of M4, M19, M20, range in place of duty, and a preflight step that remote control also passes through |
| (no `sim.js`) | 1,178 today | **Retired (M26, M28).** The simulated controller is the firmware-built one (`sim/` of the firmware repo, as WebAssembly). Its page file `arena-sim-page.js` already gives the fake serial port, the line faults (`state.inject`) and the pause of the host (`host-pause`). `js/g6-studio-sim.js` is deleted in stage 1 and nothing takes its place in `js/g6/` (section 8.7) |
| `checks.js` | 1,727 | Prototype's `g6-studio-core.js`: it has no connection state; it is the library of checks before a run (mode, range, roles, pattern) |
| `tools/*.js` | about 2,600 inline | One module per Console tool, written when the tool is ported: patterns, play, io, analog-in, qwiic, panels, closed-loop, advanced |
| Console helpers that lose content | 1,194 + 371 + 548 | `studio-analog-in.js` (calibration and sweep deleted), `studio-io.js` (old-firmware path deleted), `studio-dio34.js` (firmware-flag gates deleted): G6 copies, trimmed |
| `studio-postmortem.js` | 675 | G6 copy (reset, probes and identity go through the G6 session) |

Why a trimmed session and not the unchanged one with a G6 link class: the unchanged session already runs
on the framed link (hardware runs 11 to 17), but `isSupported` is false without `window.ArenaLink`, its
file reads fall back to stream reads on Windows and Linux (which the new firmware no longer has), and it
reads 184-byte blocks. Why not grow it from the prototype's core: the core has no connection state; the
gate, open limit and reconnect (pinned today by a 4,777-line test) would be written again.

### 5.2 Dropped

| Module | Lines | Why |
|---|---|---|
| `js/arena-studio-alt.js`, `css/arena-studio-alt.css` | 3,739 | Alt skin, retired 2026-07-17 (M13) |
| `js/arena-wire-g6.js`, `js/arena-link.js` | 3,919 | replaced (they stay in the repo for Arena Studio) |
| `js/controller-settings.js` | 419 | rests on panel mode and refresh rate |
| `js/studio-active-rows.js` | 233 | rows are read-only on the page |
| `js/g6-studio-link.js`, `scripts/make-g6-studio-link.js` | 2,368 | the generated link and its generator |

### 5.3 Shared as is

The rule: a shared module is never edited in a way that changes Arena Studio. Additive changes only, and
Arena Studio's tests stay green on the G6 branch.

| Group | Modules (lines) |
|---|---|
| Patterns | `pat-encoder` 725 · `pattern-set` 613 · `pat-preview` 179 · `pat-parser` 792 · `panel-color` 444 · `icon-generator` 614 · `bin-classifier` 166 · `studio-stream-geometry` 129 · `studio-preview-sources` 100 |
| YAML and editor | `protocol-yaml-v3` 2,566 · `plugin-registry` 1,629 · `v3-import` 967 · `runtime-controls` 942 · `studio-runtime-vars` 498 · vendored `yaml` |
| Geometry | `arena-configs` 402 |
| Run log, replay, scope | `run-log` 350 · `studio-runlog-adapter` 103 · `runlog-format` 486 · `runlog-replay` 549 · `studio-replay` 2,383 · `arena-replay-viewer-protocol` 299 · `fly-gait` 242 · `kinematics` 279 · `trial-quality` 341 |
| Bridge and remote | `fictrac-bridge-client` 1,262 · `studio-remote-control` 544 |
| Console helpers that work unchanged on the G6 wire (the prototype page loads them) | `studio-load` 467 · `qwiic-drivers` 1,237 · `studio-qwiic` 632 · `studio-panel-inventory` 195 · `studio-panel-temps` 391 · `studio-panels-info` 768 |
| Page plumbing | `build-channel` 237 · `studio-meta` 159 · `studio-url-state` 383 · `studio-github` 599 |
| To check in stage 1 | `arena-telemetry` 702 (O14) |

Four shared modules get an additive change: `protocol-yaml-v3` and `plugin-registry` (the G6 profile,
section 4), `pat-encoder` and `pattern-set` (the stored byte is a range for G6 patterns), and
`build-channel` (the channel name "g6").

### 5.4 The page itself

`arena_studio.html` by area (approximate): Edit 7,274 lines (33 %), Console 5,559 (25 %), Run 4,174
(19 %), shared plumbing 5,056 (23 %). Classic scripts and one module block talk through the `Studio`
object, with 101 "is the other side loaded" guard sites.

---

## 6. Cleanup candidates

Named here, cleaned in the stage that touches them (section 8). Evidence with line numbers: `module-map.md`
part C, `console-inventory.md` section 6. Line counts marked "about" are estimates.

| # | Candidate | Lines | Stage |
|---|---|---|---|
| 1 | Edit tab code, 80 % identical to `experiment_designer_v3.html`. **The Edit tab stays in the page (M24).** The candidate is only where its code lives: a module file that the same page loads (same tab, same connection, single-trial test unchanged). Sharing that module with the standalone designer is asked first | 7,274 | 7, asked first |
| 2 | Alt skin and its about 30 hooks in the page, 720 lines of tests | 3,779 | 2 (left out at the copy) |
| 3 | Old wire and link; capability, feature-bit and reply-version gating | 3,919 + about 500 | 1, 2 |
| 4 | Console tools written inline: one module per tool | about 2,600 | 4 |
| 5 | GitHub and course pipeline in four scattered ranges: one module | about 1,500 | 7 |
| 6 | Post-mortem, card A/B switches, crash report (kept, M13): one module. The soak loop (about 225 lines) leaves the page (O18) | about 1,100 | 4, 7 |
| 7 | Remote control (kept, M13): already mostly a module; the page part moves with Run | about 1,150 | 7 |
| 8 | Oscilloscope, inline and self-contained | 831 | 7 |
| 9 | Duty to range, over 9 files. The word also means PWM duty and a grating's duty cycle; those stay | about 260 | 1, 2, 6 |
| 10 | Two script worlds and 101 guard sites: one script world in G6 Studio | | 7 |
| 11 | Geometry that is going away: 9 of 14 registry entries, 12-column rigs, G4 and G3 branches, the "arena_12-18" Qwiic text, 20-panel-only code (file stream, programming map, the 1-to-20 limit). The 10-14 is itself a partial arena in this code, so `columns_installed` stays | about 400 | 2, 4, 8 |
| 12 | Other back-compat: retired gain, legacy LED sugar, `setColorDepth`, legacy firmware catalog, `behavior_v1`, stale-cache guards and `?v=` comments about old incidents, one-time migrations | about 450 | 2, 7 |
| 13 | Duplicated helpers: sha256 five times, crc32 twice, CRC-8/16 three times, HTML escape five times, sleep, download, footer parse | about 190 | 4, 7 |
| 14 | 282-line help table keyed by element id; hidden proxy-clicked toolbar; demo loader pointing at `tests/fixtures`; PS-RAM placeholder | about 400 | 2, 4 |
| 15 | Dead code: `notPorted`, `condDuration`, `cBusyChip`, `cExpandAll` / `cCollapseAll`, about 120 lines of CSS for the old Console layout, 7 write-only properties, 7 unused wire functions, 6 defined and never tested capability bits, 6 never-sent opcodes | about 220 | 1, 2 |
| 16 | A default soft password for Advanced mode in the page source; row delete with no confirm; the raw hex field not disabled by its lock | | 4 |
| 17 | `docs/development/g6-studio-feature-table.md`: 25 rows and about 2,000 lines of history. The rows become the acceptance list; the history moves to a dated archive file | 2,162 | 2 |

Nothing found where it was expected: no version 1 or 2 YAML importer and no blocking-build path in the
Studio or its modules; no window-table tool in Arena Studio (it exists only in the prototype).

**Decided, and asked first (M25).** Decided: rows 2, 3 and 15, and everything marked R in section 2.
Every other row that removes something a user can see or use (rows 1, 5, 11, 12, 14, 16, and the light
theme) is put to Michael as a short list at the start of the stage that touches it, each item with a
default; the stage does not cut it before he has answered. Code that only moves, with no change in
behavior (rows 4, 7, 8, 10, 13), is not asked.

**How review is built into each stage (M17).** Every stage's pull request:

1. applies the candidates of this table that lie in the area it touches, and says which it left and why;
2. reports lines before and after for the files it touched;
3. gets a Codex review of the working tree **before** the commit; findings are fixed or listed;
4. updates the feature table row it proves (what was run, on what, with which result);
5. cuts nothing beyond the decided lists without Michael's answer (M25).

---

## 7. Release process

### 7.1 How G6 is published

- **Branch.** `g6-studio`, long-lived, started at pull request 317's head. Changes are pull requests into
  it. `main` is merged into it after each release, so it does not drift.
- **Path.** `https://reiserlab.github.io/webDisplayTools/g6/`, the whole tree of the branch's tip, with a
  G6 banner and the build stamp (channel "g6"). The page is `…/g6/g6_studio.html`; the Pattern Designer
  with "Show on arena" is `…/g6/pattern_editor.html`.
- **It stays up.** Unlike `/ros/`, the deploy resolves the `g6-studio` branch on **every** deploy (as it
  does for the `next` branch), so a push to `main` does not remove it.
- **Publishing a new tip.** After a pull request is merged into `g6-studio`: `pixi run g6-publish` starts
  the deploy workflow from `main`. (The Pages environment allows deploys from `main` only, so the branch
  cannot deploy itself.) A small workflow on the branch that does this on every push can follow.
- **Not linked from the index** until G6 joins the tiers.

### 7.2 The one change on `main` (one-time direct merge, M11)

A tooling-only pull request, base `main`, no served page touched:

| File | Change |
|---|---|
| `scripts/tiers/stamp.py` | a G6 side tier: `--g6 auto|none|REF` beside `--ros`; `auto` = the `g6-studio` branch; `g6/` reserved like `next/`; a problem there never blocks Production or Next |
| `.github/workflows/deploy-pages.yml` | input `g6`, default `auto`, also on a push to `main` |
| `js/build-channel.js` | not in this pull request (a served file): the channel name comes on the branch |
| `tests/test-tiers-candidate.py` and the stamp tests | the side tier, the reserved path, the "stays up on a push" case |
| `pixi.toml` | `g6-preview` (local) and `g6-publish` |
| `docs/development/release-process.md` | a section "G6 side tier": what it is, that it is not a tier, what gates it, when it joins |

It merges after the test and tiers checks are green on all three systems. The release tool will then see
`main` moved beyond docs, so candidate `2026-12-18` must be rebuilt (rc5) before it can be validated (O3).

### 7.3 What still gates a G6 change

- The `test` check (`pixi run test`, every test file) on each pull request into `g6-studio`. Arena
  Studio's tests run there too: a G6 change that breaks a shared module fails.
- The G6 suites (section 8.3) are part of `pixi run test`; the browser smoke gets a pixi task and runs in
  the check.
- The firmware-built simulator: every G6 suite that needs a controller runs against the pinned copy
  (O19) inside `pixi run test` (M26).
- The Codex review and the cleanup report of section 6.
- For stages that touch the board: the hardware pass on the bench 10-10 v2, recorded in the feature table.
- **Not required:** candidate, `/next/`, validation note, release notes in the pull request body, version
  bumps. G6 Studio's footer shows the build stamp, not a version.

### 7.4 Rules while both pages exist

- **Arena Studio is frozen at v0.103:** fixes only, through candidate and release as before.
- **Shared modules:** additive changes only on the G6 branch (section 5.3).
- **Same origin as Production:** own storage key prefix and own window and channel names (O12); the GitHub
  token is readable by G6 code, as it is by Next code.
- **A rig runs one page at a time on one port.** G6 Studio refuses a controller without the framed link;
  Arena Studio cannot talk to one with it. The start-up message says which page to use.

### 7.5 When G6 joins the tiers

When it is fully featured (O15): the branch goes to `main` as a candidate (one large pull request, or
two: shared-module changes first), is validated on a rig and released. Then: a card on the index, version
numbers and release notes for G6 Studio, `/g6/` becomes a redirect, and Arena Studio and `arena_console.html`
retire to redirect stubs in a later release.

---

## 8. Stages, tests, briefs

### 8.1 Stages

| Stage | Content | Done when |
|---|---|---|
| **0. Path** (session B) | Section 7.2 pull request; create `g6-studio`; re-point 318 | `/g6/` serves the branch tip with the banner; it is still there after a push to `main`; tiers tests green on three systems |
| **1. Stack** (session A) | `js/g6/` wire, frame, link, session, runner, checks. The firmware-built simulator comes into the branch (O19), the suites run against it, and the JavaScript simulator is deleted (M28). The prototype page becomes `g6_bench.html` on this stack. Generator and `js/g6-studio-*.js` deleted | Section 8.3 rows marked "1" green against the firmware-built simulator inside `pixi run test`, and every test it cannot serve is named in a list; `git grep g6-studio-sim` finds nothing on the branch (the bring-up of pull request 318 included, section 8.7); hardware pass on the bench 10-10 v2 through `g6_bench.html`: 0 failed; a refused level gives a run "finished with 1 error"; a port that is not an output refuses the run; `writer.abort()` on a stalled port tested on the bench or recorded as not testable; `git diff` shows no change in `arena-*.js` |
| **B. YAML review** (session B, parallel to 1) | The proposal of section 4, as a document | Michael has approved it |
| **2. Run and Edit** | Copy the page at v0.103 to `g6_studio.html`; leave out the Alt skin; Marisa's design and the bottom status row (mode, board, panels, power, load, link) on every tab; Console reduced to Connect, Mode, Range, All on, All off, Stop, log; section 3 items 1 to 8 and 12; run-log fields; own storage prefix; the soak loop is not copied, and a small Python loop over remote control takes its place (O18) | The page is in the new look and the Run view shows power and load; the Python soak loop starts 20 runs in a row on the simulated controller; a demo protocol runs in Standard on the bench 10-10 v2 from `/g6/`, and the run log holds mode, range, refusal count and the power record; replay opens that log; remote control starts a run on the simulated controller; page-text tests and browser smoke green |
| **3. Mock-up** (parallel to 2) | Static page in the same design: Play tool, I/O rows, Analog In with the two Check methods, Port roles and the rest of the Advanced area, status row with the power section | **Done 2027-01-01** ([pull request 323](https://github.com/reiserlab/webDisplayTools/pull/323)): Michael has reviewed it; his answers are in section 2 |
| **4. Console** | One pull request per tool, in this order: Patterns (upload), Play, I/O and Port roles, Analog In, Panels (identity, window-table test, Program… with image upload), Qwiic, Closed loop, Advanced (diagnostics, reset). Each tool a module with a unit test, a smoke step and a hardware-pass step | Every row of section 2 is on the page as marked or absent; the hardware pass exercises every output and reads every input through the loop cables with 0 failed; `g6_bench.html` and its page-bound tests are deleted |
| **5. Designer push** | Section 2.13: button in `pattern_editor.html`, receiver in Play | From a Designer tab, the current frame is on the bench arena within about 1 s; Start plays the pattern; "Add to card" stores it; nothing reaches a Production tab |
| **6. YAML** | Build the approved review; section 3 items 9 to 11; sample protocols and fixtures rewritten; documents | A protocol with `controller.mode: 2p_imaging` and per-trial `range` runs; each retired key is refused with its line; Arena Studio's YAML tests unchanged and green |
| **7. Code into module files** (each part asked first, M24, M25) | Edit tab code, run view, scope, GitHub pipeline and post-mortem kit into module files that the same page loads; one script world; no change in behavior; the Edit tab stays in the page | Page-text tests, browser smoke and hardware pass unchanged and green; the page is about 8,000 lines |
| **8. 10-14** (parked until the board is here, week of 2027-01-04) | Hardware pass on the 10-14; 20-panel assumptions; partial-arena paths | Hardware pass 0 failed on the 10-14; a demo protocol with a run log |
| **9. Join the tiers** | Section 7.5 | released; Arena Studio retired |

Stages 5 and 6 do not depend on each other; stage 8 can start whenever the board arrives after stage 2.

### 8.2 What the new page must not lose from the prototype

The prototype proved these on the board; each becomes a row of the acceptance list: the status row filled
within about a second of Connect; the link chip and its counts; "panels not scanned"; block reads of 480
bytes for previews; a pattern preview only while the display is off, with a plain line saying so; the end
of a connection after 254 unanswered commands and Connect again without a reload; the log lines for stray
bytes, unsolicited frames, timeouts and failed writes; Save log.

### 8.3 Tests

| Test | Today | Carries over | Stage |
|---|---|---|---|
| Frame: `tests/test-g6-studio-frame.js` (349 checks, spec vectors) | green | as is, for the wire core | 1 |
| Link: `tests/test-g6-studio-link.js` on the prototype branch (187 checks, every order of events for the decision function) | green | without its generator section; plus fake-port tests for each event source | 1 |
| Link recovery: `tests/test-arena-link-recovery.js` (1,756 lines) | old link only | **G6 twin to write**; named open by the reviews | 1 |
| Start-up gate: `tests/test-arena-boot-gate.js` (4,777 lines) | old session | G6 twin (the gate is kept) | 1 |
| Session, block read, lane priority: `test-arena-session`, `test-pattern-block-read`, `test-studio-link-priority` | old stack | G6 twins | 1 |
| Runner: `test-arena-runner-g6` | old runner | G6 twin, plus: refusal counted, role check, range, no 5000 mV, preflight on the remote-control path | 1 |
| Unit: `tests/test-g6-studio.js` (4,095 lines, 631 checks) | green | wire, core and simulator sections carry over; the page-wiring sections go with `g6_bench.html` | 1, then 4 |
| Bridge: `tests/test-g6-studio-hw-bridge.py` (5,348 lines, 772 checks) | green | as is; request-number ranges of the bridge are still an open review point | 1 |
| Simulated passes (116 / 0 / 0 and 106 / 0 / 4) | green | on `g6_bench.html` in stage 1; rewritten against the new page in stages 2 and 4 | 1, 2, 4 |
| Browser smoke: `scripts/studio-smoke/g6_studio_smoke.py` (252 checks) | green, no pixi task | steps rewritten for the new page; gets a pixi task and runs in the check; clicks note what they reached | 2, 4 |
| Hardware pass on the bench 10-10 v2: `g6_studio_hw.py` and helpers (guard, frame, end) | run 17: 105 / 0 / 4 | helpers as is; steps rewritten for the new page, one per Console tool | 1, 2, 4 |
| **Firmware-built simulator** (`sim/` on firmware `main` since `c0cf9b8`; its CI is draft pull request 95, green) | not in `webDisplayTools`; nothing there runs against it | **the main test target (M26):** pinned copy on the branch; every G6 suite that needs a controller runs on it inside `pixi run test` (section 8.7) | 1 |
| 26 page-text tests that read `arena_studio.html` (`test-studio-*`, `test-arena-boot-gate`, and others) | green | each takes the page as a parameter, or gets a G6 twin when its tool changed; deleted for removed tools | 2, 4 |
| 23 unit tests of shared modules | green | unchanged | every stage |
| Not in `pixi run test` today: `studio_smoke.py`, `rig/qc/qc.py`, `rig/tests/studio_emulator.py` | | `rig/qc` and the emulator are checked against G6 Studio in stage 2 (remote control) | 2 |

### 8.4 Brief: session A, the G6 stack (stage 1)

> **Goal.** Build the G6 controller stack for the web tools in `webDisplayTools`, branch `g6-studio`
> (created by session B at `c8c9b44`; if it does not exist yet, work on a branch cut from
> `claude/g6-studio-frame-86bf13` and say so). No page work beyond renaming the prototype page.
>
> **Read first.** This plan (sections 1.2, 5.1, 8.3); `link-session-review.md` and
> `yaml-runner-review.md` (inventories, not in this repository yet); `command-frame-spec-v2-2026-12-31.md`
> and the entries of 2027-01-01 01:25, 02:27, 03:27, 07:35 and 08:55 in `frame-findings-2026-12-31.md`
> (notes of the firmware work, not in a repository yet); the link on local branch
> `claude/g6-studio-link-lifecycle-proto` (`d1e0e16`; read with `git show`, do not enter its worktree).
>
> **Build, in `js/g6/`:** `frame.js`, `wire.js` (one module, typed commands, upload encoders `0x87`,
> `0x89`, `0x8B`, `0x8D`), `link.js` (hand-written, one request object, the ten design points of
> `link-session-review.md` 2e; no generator), `session.js` (trimmed copy of `js/arena-session.js`: keep the
> start-up gate, open limit, reconnect, two lanes; block reads only; upload), `runner.js` (copy of
> `js/arena-runner-g6.js`; every reply read; a refusal is an error of the run and the run ends "finished
> with N errors"; a preflight step that refuses a run when a Digital IO port the protocol drives is not
> an output, also on the remote-control path; range in place of duty; no 5000 mV after Stop),
> `checks.js`. No `sim.js`: the JavaScript simulator is retired (M28, section 8.7). Rename `g6_studio.html` to `g6_bench.html` and
> move it onto this stack. Delete `js/g6-studio-*.js` and `scripts/make-g6-studio-link.js`.
>
> **Simulator (M26, section 8.7).** The simulated controller for every test is the one built from the
> firmware: `sim/` on `main` of `LED-Display_G6_Firmware_Arena` (read `sim/README.md` and
> `sim/gap-list-2026-12-31.md`). Bring a pinned copy of its WebAssembly build, its page file and
> `world.txt` into the branch under `sim/`, with a file naming the firmware commit, and a pixi task that
> refreshes it (the web build needs the Emscripten image named in the firmware's CI; if you cannot build
> it, take the fixed copy `arena-sim-9884f90` that the simulator work left on the planning computer, and
> say so).
> The unit tests, the simulated passes and the browser smoke run against it inside `pixi run test`. Write
> no controller behavior by hand, and delete `js/g6-studio-sim.js`: the fake serial port and the line
> faults come from the simulator's page file. A test that needs something the simulator lacks is skipped
> with its reason and listed in your report, for LAB-399; it is not kept on a hand-written model.
>
> **Do not touch** `js/arena-*.js`, `arena_studio.html`, `arena_console.html`, or any shared module except
> additively. Do not bump versions. Do not open the bench controller's port without Michael's word in your
> own window and a line in the bench port log (`BENCH-PORT.md`, on the bench computer).
>
> **Tests.** Section 8.3, every row marked stage 1, inside `pixi run test`.
>
> **Review.** Before each commit a Codex review of the working tree; apply the cleanup candidates 3, 9 and
> 15 of section 6 where you touch them; report lines before and after.
>
> **Done when.** The "done when" of stage 1 in section 8.1. Report as a pull request into `g6-studio`.

### 8.5 Brief: session B, the path and the YAML review (stages 0 and B)

> **Goal 1, the `/g6/` path.** In `webDisplayTools`, a tooling-only pull request with base `main`:
> section 7.2 of the plan, file by file. Read `docs/development/release-process.md`,
> `scripts/tiers/stamp.py` (`build_ros_tier` is the model) and `.github/workflows/deploy-pages.yml` first.
> Michael allowed a one-time direct merge of this pull request after the test and tiers checks are green;
> ask him in your window before merging, and before creating the branch `g6-studio` at `c8c9b44`,
> closing 317 and re-pointing 318. After the merge, publish once and check: `/g6/` shows the branch tip
> with the banner, and it is still there after the next push to `main`. Tell Michael that candidate
> `2026-12-18` must be rebuilt.
>
> **Goal 2, the YAML review (a document, no code).** Section 4 of the plan and `yaml-runner-review.md`.
> Write `docs/development/g6-protocol-yaml-review.md` on `g6-studio`: each key, what G6 does with it, the
> exact refusal texts, the answers proposed for the six questions at the end of section 4, the list of
> sample protocols and fixtures to rewrite, and how the G6 profile is passed into
> `js/protocol-yaml-v3.js` and `js/plugin-registry.js` without changing Arena Studio. Interview Michael
> on the six questions (two to four a turn, each with a default).
>
> **Do not touch** any served page or module on `main`. No version bumps. No Linear change without
> Michael's OK.
>
> **Done when.** `/g6/` is up and stays up; the review document has Michael's approval.

### 8.6 Brief: session C, the page (stages 2 to 7; starts when A and stage 0 are done)

> **Goal.** Make `g6_studio.html` on branch `g6-studio` in `webDisplayTools`: a copy of
> `arena_studio.html` as it is on that branch, on the stack in `js/g6/`, in the stages 2 to 7 of the plan
> (section 8.1), one pull request per stage and, in stage 4, one per Console tool.
>
> **Read first.** The whole plan; `console-inventory.md` and `module-map.md` (not in this repository yet).
> The Console cut list (section 2) is decided: build what is marked K, A and N, leave out what is marked R.
>
> **Look and status row (stage 2).** Marisa's design (section 3, "The look") from the first page stage,
> and the status row at the bottom of every tab (section 2.2) with power and load.
>
> **Stage 3 comes before stage 4:** a static mock-up in the same design of the Play tool, the I/O rows,
> Analog In with its two Check methods, the Advanced area and the status row with the power section, for
> Michael's review. Do not write Console code before he has answered.
>
> **Ask before you cut (M25).** The decided cuts are the rows marked R in section 2 and rows 2, 3 and 15
> of section 6. At the start of each stage, put every other cut you want to make to Michael as a short
> list with a default, and wait. The Edit tab stays in the page (M24). The soak loop is not copied (O18);
> the Python loop over remote control that replaces it is part of stage 2.
>
> **Tests.** Every test with a simulated controller runs on the firmware-built simulator (section 8.7).
>
> **Rules.** Arena Studio and its modules are not edited. Shared modules change only additively. Own
> storage key prefix and window names. Each Console tool becomes a module in `js/g6/tools/` with a unit
> test, a browser-smoke step and a hardware-pass step. Every stage follows the four review points of
> section 6. The bench controller is opened only with Michael's word in your window and a line in the
> bench port log (`BENCH-PORT.md`, on the bench computer). The 10-14 is parked.
>
> **Done when.** Each stage's "done when" in section 8.1; after stage 4 the prototype page and its
> page-bound tests are gone.

### 8.7 The simulator: where it stands and what it lacks (M26)

**Today.** There are two. (1) `js/g6-studio-sim.js`, a model written by hand: every web test with a
simulated controller uses it. (2) The firmware-built one: `sim/` in the firmware repo, on `main` since
`c0cf9b8` (2026-12-31), compiled from the firmware's own command code for the 10-10 v2; a Mac program
with a software serial port for Python, and WebAssembly for pages. Its CI is draft pull request
[95](https://github.com/reiserlab/LED-Display_G6_Firmware_Arena/pull/95), all five checks green.
**Nothing in `webDisplayTools` runs against it, so for web work it is not enforced today.** The G6 Studio
browser check was run on it once by hand: 160 of 182, and no failure was a fault of the simulator
(`sim/gap-list-2026-12-31.md`).

**The goal (M28): one simulator.** The JavaScript simulator is retired and only the firmware-built one
is used.

| When | Where | What |
|---|---|---|
| Stage 1 (session A, started 2027-01-01) | `webDisplayTools`, branch `g6-studio` | A pinned copy of the firmware-built simulator under `sim/` (O19). `tests/test-g6-studio.js`, the simulated passes, the browser smoke and `?sim=1` of the page run on it, in the check of every pull request. `js/g6-studio-sim.js` is deleted; no `js/g6/sim.js` is written |
| Before pull request 318 merges into `g6-studio` | the bring-up (`rig/bringup/sim_server.js`, `rig/bringup/link.py`, `tests/test-rig-bringup.py`) | It moves to the firmware simulator (the firmware repo has `sim/old-names-server.js` for this; in the trial 807 of 871 checks passed, and the rest asked for other firmware). This is the bring-up session's work and needs a request to it |
| Done when | | `git grep g6-studio-sim` finds nothing on `g6-studio`. `main` never had the file, so nothing is left when G6 joins the tiers |

A test that needs something the firmware simulator lacks is skipped with its reason and listed; it is
proven on the board until the simulator has it. It is not kept on a hand-written model.

What stays, and is not a controller simulator: the fake serial port inside the link's unit tests, which
makes port events (a failed write, a lost port) and has no controller behavior; and Arena Studio's own
test doubles, which retire with Arena Studio in stage 9.

**What it lacks, most important for this port first** (LAB-399). Sent as a request on 2027-01-01, at
Michael's word, to the session that owns the simulator and its CI (firmware pull request 95):

| # | Missing | What cannot be tested on it |
|---|---|---|
| 1 | Start-up and restart: after Reset (`0x01`) it stays silent; over the serial port it has already run for 15 s | the start-up gate, reconnect, Reset controller, the fault capture |
| 2 | USB-C power: it always reports a 5 V 5 A contract | "no contract", "PD off" and "no answer" of the power section; wants a `world.txt` setting |
| 3 | USB timing; a write that stalls. (Dropped replies exist: the setting `host-pause`, over the port and in a page) | a stalled write; timeouts that depend on real USB timing |
| 4 | CPU load and watchdog | the load read-out |
| 5 | The Qwiic bus is empty | the Qwiic tool, the bump sensor, the servo |
| 6 | SD and SPI take no time | upload and card timing, the longer timeouts |
| 7 | The panels are a model written by hand, not the panel firmware | panel programming and identity are only as good as that model |
| 8 | Frames for 4 rows fail; no debug text; the feature list (`0xC2`) still names what is not modeled | |

**State on 2027-01-01, as the simulator session reports it** (draft pull request
[96](https://github.com/reiserlab/LED-Display_G6_Firmware_Arena/pull/96), `cf4fbc8`, not merged; tested
on the simulator only): row 2 done (setting `power …`, can change while it runs); row 3 done
(`host-pause MS`, `busy MS`; a write in a page waits and can be aborted); row 4 done as a fixed value
(`load PERCENT`), no watchdog; row 1 not done, next when Michael says so; row 5 not done, one SHT4x planned
after the restart; row 6 not done, optional; row 7 still a model, with eight files of the panel firmware
compiled in; row 8: 4-row frames need `--rows 4`, no debug text. Each run of the firmware checks keeps the
web build (`arena-sim-web`, 90 days, firmware commit in `built-from.json`); the download is not tried yet.

Rows 1 to 3 matter most: without them the session's start-up gate, the power section and the link's
failure paths are proven only by line faults and on the board.

---

## 9. Linear

**Applied on 2027-01-01 with Michael's OK ("yes use LAB-220"): items 1 to 3 below.** Item 4 is the rule
for every stage from here on. Checked before that in the Reiser Lab workspace: **there was no issue named
G6 Studio.** LAB-401 is the wire format (firmware project). The nearest is **LAB-220**, "Studio: explain or
hide every control the connected firmware can't do (capability gating)", Backlog, in "Arena Software
Control - towards Web-based V1.0", which got a G6 Studio block on 2026-12-30 and whose retitle was
proposed on 2026-12-31 and not applied.

**The change:**

1. LAB-220, title: **G6 Studio: Arena Studio rebuilt on the G6 stack (modes, range, simpler Console)**
2. LAB-220, status: **In Progress**; milestone **Studio 1.0**.
3. LAB-220, this block at the top of the description:

> **Status 2027-01-01: in progress. Stages 0 and 1 are starting.**
>
> G6 Studio is rebuilt as a copy of Arena Studio (v0.103) on a G6 stack of its own (wire format 2 only,
> LAB-401). It lives on the branch `g6-studio` of webDisplayTools and is served at
> https://reiserlab.github.io/webDisplayTools/g6/. Arena Studio is frozen until G6 Studio replaces it.
>
> * Console: 11 tools to 7, no menus, one Advanced unlock; Mode and Range; one Play tool; power and load
>   in a status row on every tab.
> * Run and Edit: copied, with the changes the new protocol forces. The look follows Marisa's design.
> * Tests: the simulator built from the firmware (LAB-399) in the check of every pull request, then the
>   bench 10-10 v2.
> * Stages: 0 the `/g6/` path · 1 the stack · 2 Run and Edit · 3 Console mock-up · 4 Console, tool by
>   tool · 5 "Show on arena" from the Pattern Designer · 6 YAML (mode, range) · 7 code into module files ·
>   8 the 10-14 (parked until the board is here) · 9 join the release tiers, Arena Studio retires.
> * Now: stages 0 and 1 in two sessions, and the YAML review.
>
> The gating scope below shrinks with this: G6 Studio supports one firmware generation, so only what
> differs between boards (for example the power input) still gates a control.

4. After each stage's pull request is merged: one comment on LAB-220 with the stage, the link to the pull
   request, and what remains. The "Now" line of the block is updated.

If Michael prefers a new issue to reusing LAB-220: same title and text, project "Arena Software Control -
towards Web-based V1.0", milestone Studio 1.0, owner Michael, In Progress, related to LAB-220, LAB-399 and
LAB-401.
