# Arena Studio — release notes

The Studio's footer used to carry the full changelog inline; it now shows one line and the
history lives here. Newest first. (Per-session engineering detail stays in
`arena-studio-handover.md` and the design docs — this file is the user-facing what-changed list.)

## v0.103 (2026-12-21) · Analog In calibration, Panels info, PWM on Digital IO 3/4, rig applied on change (LAB-390) · The Lyrical rehearsal jobs no longer gate a candidate or a release · G6_2x10_v2 draft for the arena 10-10 v2 board · Studio link: start-up gate, recovery, and block reads on macOS

<!-- #308 -->
- **Analog In can be calibrated from the Console.** Use a bench supply or a cable from Analog Out, and save the result to the rig's folder in the repo. The calibration in use is recorded with every run.
- **Panels info shows every panel at a glance.** The tool that replaces Panel temps shows temperature, health and any error code per panel, live while a pattern runs, and marks panels whose firmware differs.
- **Panel firmware can be programmed from the Panels info grid.** In advanced mode, Program… lets you pick the panels on the grid; "All present" selects only the panels a scan found.
- **Digital IO 3 and 4 can output PWM.** In output mode, set a duty cycle per port and a shared period from the Console.
- **Changing the session rig while connected updates the controller at once.** No disconnect is needed. The change is refused during a run, a calibration or panel programming.
- **The 10-14 controller gets its own rig by default.** With no rig picked by hand, a 10-14 board selects the 10-of-14 rig.
- **Digital IO 3/4 show the direction the controller is in,** in amber when it differs from the rig file.

<!-- #307 -->
None (tooling).

🤖 Generated with [Claude Code](https://claude.com/claude-code)

<!-- #309 -->
New draft rig file for the 2×10 arena on the 10-10 v2 controller board (Digital IO 3/4, Qwiic). Not confirmed on the board yet.
🤖 Generated with [Claude Code](https://claude.com/claude-code)

<!-- #312 -->
- **Pattern previews and downloads no longer drop the link on a Mac.** Chrome on macOS loses bytes in long serial streams, so Studio now reads pattern files and the SD archive in small blocks there. This needs controller firmware with block reads (arena firmware `main` from 2026-12-21 on). Windows and Linux keep the faster stream.
- **Studio waits for the controller to finish starting up.** After Connect, a dialog blocks the page while the controller scans its panels, so an early click on a pattern can no longer lock the link.
- **A late reply or a read error no longer freezes the page.** The link closes cleanly and can be connected again, and automatic recovery checks that the same controller came back.
- **Automatic recovery in a soak no longer continues while the old display still runs.** A controller that answers again but did not reset is reported as not recovered.

## v0.102 (2026-12-16) · Fetch firmware from reiserlab.org to avoid CORS-blocked redirect (#301) · Align comments, names and the telemetry request size with the firmware (LAB-360) · Digital IO 3/4 edge logging, controller load, active panel rows, analog-in wire layer (LAB-367) · Remote-control mode, run requests over ROS 2 or WebSocket

<!-- #302 -->
- Flasher and Arena Studio: the published firmware list and firmware downloads work again after the site moved to reiserlab.org.

<!-- #304 -->
- **Digital IO 3 and 4 are in the Console.** On boards that have them, set the pair to inputs or outputs, drive them as outputs, and log input edges into the run log. The rig file declares them under `io: dio:`.
- **The Studio checks the controller's active panel rows against the rig.** A mismatch shows at Connect with an offer to fix it, and a run does not start while they disagree.
- **Controller load is visible.** The Console shows the controller's CPU load, and each recorded run gets a load summary.
- **Panel temperatures are in the Console.** The new Panel temps tool shows every panel's temperature in a grid laid out like the arena. It needs controller and panel firmware with the temperature query, and reads only while the display is stopped.
- **You can choose how often controller events are collected** (⚙ Settings → Run logging → Controller events).

<!-- #295 -->
- **Studio can now be driven by a program.** Turn on Remote control in the Run view (or open with `?remote=1`) and a Python script or ROS 2 node can start and stop protocols. The page shows the run and offers one action, STOP, which asks for confirmation.
- **Remote experiment runs follow the Run experiment rules.** A remote run marked as an experiment is refused unless the arena and bridge are connected, the protocol is saved, Experimenter and Fly genotype are filled, and every pattern is on the SD card.

## v0.101 (2026-10-29) · Experiments move to the private repo; pixi run qc on rig PCs; rig-nodes 0.4.0; Studio overwrite-guard fix

<!-- #288 -->
- Rig-specific protocols and the per-rig records moved to the lab's private repos (`reiserlab/arena-experiments`, `reiserlab/scanimage-2026-bergamo`); `protocols/MOVED.md` says where each one went. The site library keeps the validation and demo protocols.

<!-- #289 -->
- **Saving over an existing repo protocol always asks first.** A browser-cache collision could skip the "Overwrite?" prompt after opening or promoting a protocol; it no longer can.
- **The telemetry stats line now separates in-session evictions from the controller's lifetime counter**, so a large number after connecting to a long-running controller no longer looks like data loss.

## v0.100 (2026-10-28) · rig/ installs rig-nodes 0.3.0 with the host monitor; okey-cokey rig; imaging code moves to the private 2P repo

<!-- #281 -->
none (nothing user-visible in the web tools; rig-side only).

<!-- #282 -->
none (rig-PC ROS graph only; no web tool changes)

<!-- #284 -->
none (rig-side only)

## v0.99 (2026-10-27) · rig/ installs the rig-nodes v0.2.1 package set; closed-loop-report applies start_frame; tiff2mcap --runlog

<!-- #274 -->
none (no user-visible change; rig PCs: `cd rig && pixi install` re-locks onto the rig-nodes channel — the Studio's `hello_ack` now carries `packages`).

<!-- #273 -->
none (offline analysis tool)

## v0.98 (2026-10-26) · Ros2-poc: the FicTrac record in the bag — one /arena/frame message per frame with 10 columns (LAB-303) · Assert sticky controller settings before every run: controller: block, rig defaults, run header (LAB-230) · Rename ros2-poc/ → rig/ and arena_interfaces → rig_interfaces (LAB-303 cleanup, no behavior change)

<!-- #264 -->
none (bridge-node / ROS 2 record format; no Studio change)

<!-- #219 -->
- **Panel display mode, refresh rate and panel firmware are now checked and recorded before every run.** A rig file can set the panel mode it expects (`defaults.panel_mode`), a refresh-rate limit and the panel firmware it needs. A protocol that depends on a mode declares it in a `controller:` block. Before each Run or Test the Studio reads the controller, sets whatever differs, reads it back, and refuses to run if it can't get the arena into the required state: wrong rig, unreadable setting, wrong panel firmware, or failed panel verification. The before/after settings go into the run log.
- **Course rigs reset the panel mode to persistent at connect and before each run**, so a bench left in triggered mode by an earlier session is put right automatically. Course protocols need no changes.
- **New rig `bergamo_g6_2x10_2p`** for the two-photon setup (triggered mode, 300 Hz limit, "2p" panel firmware, strict). Its three protocols (diagnostics, duty sweep, color LED-intensity sweep) use the new block, so the four manual Console steps before a Bergamo run are gone.
- **Settings → Controller** shows the declaration, the live controller settings, the verdict, and a **Verify panels** button (checks every panel's firmware; about 1 s per panel).

## v0.97 (2026-10-16) · A lost bridge ends the run (BRIDGE_LOST) · Shared `?p=` links load without waiting on GitHub (LAB-303 S1/S2)

<!-- #254 -->
- **Losing the FicTrac bridge mid-run now ends the run** instead of carrying on in silence. When the bridge's connection drops during a run that depends on it (a closed loop is armed, the protocol drives a camera or another connector, or the bridge is recording the run), the Studio shows a banner, stops the display, and records the run with the outcome **BRIDGE_LOST** (distinct from a controller fault, so no controller post-mortem runs). Restart the bridge, reconnect, and **⇪ Push log** to collect its record of the run. A user Disconnect, or a bridge the run never used, does not end the run.
- **A `?p=` link loads its protocol first.** Opening a shared protocol link no longer waits for the course repo's pattern listing from GitHub; on a slow or walled network that wait could leave the Run view empty until a refresh. A protocol key that is not in this site's index now says so in a banner.
- **Run-log pushes can no longer commit the wrong file after a bridge restart.** ⇪ Push log checks that the bridge serves this run's own log file and refuses otherwise, telling you where the file is on the bridge PC.
- **Protocols that list their variables (`- &name value`) no longer trigger a false "Variable … is defined more than once" warning.** The check read the wrong field on list-style variables; the warning named a JavaScript function instead of a variable.
- **Camera and microscope steps wait a little longer than their own `timeout_s`** before being called unknown, so a reply that lands right at the deadline counts as the outcome it was.

## v0.96 (2026-10-16) · ScanImage as a protocol plugin (two-photon rigs, ROS bridge node) · Run file and MCAP bag close when the run ends (LAB-303)

<!-- #254 -->
- **A protocol can drive ScanImage.** Declare a `scanimage` plugin (class `ScanImagePlugin`) and use its commands in conditions: **Set file stem** (the TIFF name for the next grab), **Grab**, **Wait until idle**, **Abort**, and **Set property** for a few allowlisted settings (frames per grab, logging on/off, file path/stem/counter). The commands go through the bridge's ScanImage node to the microscope's own JSON server; every command and reply is in the run log, and the Grab reply names the TIFF stem and counter. Web runner only (MATLAB has no such plugin). First protocol: `g6_2p_color_led_sweep`.
- **The bridge's run file closes when the run ends,** not when the next run starts. On the ROS bridge node this also closes the MCAP bag, so a run without a course commit (no token, a Test run, an aborted run) no longer leaves its bag open indefinitely. "⇪ Push log" still exports the most recent file. The FicTrac panel's Log checkbox now reads off between runs; turn it on by hand to log Console work outside a run.

## v0.95 (2026-10-13) · ISP time estimate ~5 s/panel, not ~20 s (#244) · Pattern Designer + Studio: partial-arena °/px and 3D/2D mapping, unmirrored icons, short SD-safe filenames, upload name checks (LAB-295) · First command after Connect no longer waits ~60 s behind the thumbnail download (LAB-298) · Console → Qwiic peripherals, rig peripherals:, live Console sliders, firmware-sized test display + color banks (LAB-214)

<!-- #245 -->
- The panel firmware **Program set** dialog now estimates the time correctly (about 2 minutes for a full 20-panel arena, not 8).

🤖 Generated with [Claude Code](https://claude.com/claude-code)

<!-- #246 -->
- **A pattern name the arena can't store is refused before the upload starts,** with the reason, instead of failing after the file has been sent. Names with spaces or parentheses still upload.
- **The upload warns when the arena would reject a pattern:** the session rig is a partial arena, or the pattern's panel grid doesn't match the rig.
- **Re-uploading a pattern that's already on the card is flagged.** The arena keeps both copies (the new one as `X001_…`); the Studio now shows them as duplicates instead of quietly playing the old one.
- **Pattern thumbnails are no longer mirrored.** The gap behind the fly is now at the bottom, as in the 3D view. This is the same fix as in the Pattern Designer and also covers the Console's thumbnails.
- **The run-log replay's 3D view maps G6 2×8of10 patterns to the right columns.** This is the same fix as the Pattern Designer's 3D view.

<!-- #248 -->
- **Commands respond right after Connect.** The first command after connecting no longer waits up to a minute behind the pattern picker's thumbnail download; background reads at connect now step aside for anything you send.
- **Pattern downloads from the SD card arrive complete.** Studio opens the arena's serial port with a larger read buffer, so downloads no longer come up short or drop the connection, and a download that stalls gives up after 5 s instead of 60 s.
- **Thumbnails for patterns that are only on the SD card.** Studio downloads one for a thumbnail only if it is 1 MB or smaller; while a pattern is displaying, the tooltip explains that the controller can't send files until you stop it.

<!-- #250 -->
- **Console → Qwiic: find and try the sensors on the arena's Qwiic / STEMMA QT connector.** Scan lists every device on the bus with its category (Temp / humidity, Accel / tilt / bump, Light, Servo / PWM) and checks it against the rig file. Click one to see its readings in real units, once or live. The motion sensor has a bump check and the servo board a position slider. This panel is for testing; nothing in it is written to run logs.
- **Rig files can list their Qwiic peripherals (`peripherals:`).** On connect the Studio scans once and shows a Qwiic chip in the top bar: green when every listed device is there, red when one is missing, amber when something is plugged in that the rig file doesn't list. **Copy as rig YAML** gives you the lines to add. Controllers without a Qwiic connector are unaffected.
- **Console sliders act as you move them.** Test display level and duty re-send the last test figure, and LED power sets the LED, while you drag (never during a run).
- **Test display works on more arenas.** Figures are sent at the controller's own frame size, so the 1×12 bench arena can show full-field, panel map, orientation and checker.
- **Test display → color: light one LED bank at a time (A–D).** For color panels: each button lights only that bank, one LED in four per panel, at the chosen level.
- **Two new rigs in ⚙ Settings:** the arena_12-18 bench (one panel high, its six Qwiic boards listed) and the 10-of-14 ring (three panels high).

## v0.94 (2026-09-30) · LAB-158 ports (Protocol ▾, ⚙ Settings, two-column Console) + visibility themes · Multi-color G6 panels V1 — Panel LEDs layout, ON color, per-bank preview (LAB-228) · Flasher + Studio picker: one production build from the published catalog; legacy images hashed, never default (panel-fw-v1.3.1)

<!-- #238 -->
- **File ▾ is now Protocol ▾.** It holds everything you do with a protocol (open, save, share, reset, replay, soak), grouped under headings.
- **Bench setup moved to ⚙ Settings (top right).** The bench rig, GitHub sign-in, repo, bench id and run-log format live there. The bench rig stays visible next to the connection status; click it to change it. Connect's hover names it too.
- **Choose how the Studio looks.** ⚙ Settings → Display offers Dark (standard), Light, High contrast, Night (dim red, for darkened rigs), Color-blind safe, or Match this computer. The choice is remembered on this computer and never changes what the Studio does.
- **Console tools are a checklist, and use two columns on wide screens.** Tick the tools you want to see; on a wide window Step frames sits beside LED, and I/O beside Panel firmware.
- **The Run view uses more of a wide screen** (up to 1500 px), so the Scope shows a longer stretch of the trace.
- **Clearer Scope controls.** auto-Y and sound show "on"/"off", a new "labels: full / clean" switch controls trial names on the trace, and the sound options are labeled "sound settings ▾".
- **Replay keeps your place.** The current step stays in view when you resize the Scope, and Display stays usable during a replay.
- **Edit's settings button now reads "⚙ Protocol settings"**, to separate the protocol's own settings from the Studio's.
- **A notice asks you to update the browser** (Chrome or Edge 111+) if it's too old for the Studio's display styles.
- **Fixed:** "Sign out" no longer appears while you are signed out.

<!-- #242 -->
- **Console → Panel firmware → Choose… lists the published production build and the legacy image, each with its fingerprint**, and refuses to upload an image whose bytes don't match the catalog.

## v0.93 (2026-09-29) · Panel inventory in every run log; Digital IO 1 trigger fix

<!-- #233 -->
- **The Studio now records which panels are present and what firmware each one runs.** On connect it asks the controller for its panel inventory (controller firmware with the panel-inventory feature) and shows it in the Run view's Auto-captured box ("20/20 present · fw 0x9BE0D3C7 ×20 …"). It reads it again at the start of every run, so the run log's `panels` record (next to `firmware`) describes the panels at that run's start: a missing panel or one on different firmware is on record for that run.
- **Console → Panel firmware → Inventory / Rescan.** Inventory lists the panels grouped by firmware fingerprint and names any that differ from the image on the SD card (or from the majority when there is none); Rescan probes the panels again.
- **The record always says what it is** — `status` ok / pending / failed / unsupported — so an absent inventory is never mistaken for "no panels". On older controller firmware the box says "firmware without panel inventory" and nothing is sent.

<!-- #234 -->
- **Digital IO 1 can no longer be set as the trigger input.** Only Digital IO 2 is wired to the panels' trigger. A rig file that declares it on Digital IO 1 gets a warning at connect instead of a trigger that silently does nothing.

## v0.92 (2026-09-28) · Release tiers on the page; SD purge timeout

<!-- #227 -->
- **The top bar shows which build you're on.** A grey "beta" badge on the regular site, an orange "NEXT" badge on the testing build at `/next/`. Hover it for the exact build.
- **Runs on the testing build ask once for confirmation** and are marked as such in the run log, so they're never confused with regular experiment data.
- **Switching between the regular site and the testing build no longer resets your scope and dock preferences.**

<!-- #228 -->
- **Formatting the SD card (Console → Patterns → Purge…) no longer gives up after 30 seconds.** A full-card format can take longer on large cards; the Studio now waits up to 2 minutes for the controller to finish.

## v0.91 (2026-09-26) · A closed-loop trial opens where `frame_index` puts it

- **The closed loop now starts from the trial's `frame_index`.** Before, the display showed the
  `frame_index` frame only until the first FicTrac frame, then jumped to frame 0. Now the closed loop
  carries on from the frame already on the arena, so one number sets where a trial starts. Protocols
  that start on frame 0 behave exactly as before. The P3 conditioning protocols that alternate starts
  on frames 25 and 75 now really start there. They had all been opening on frame 0 since v0.85.
- **`start_frame` is no longer needed.** A protocol written for v0.89 still runs unchanged. If its
  `start_frame` differs from the trial's `frame_index`, `start_frame` is used and the run shows a
  warning, because the display jumps between the two.
- **An out-of-date bridge is now flagged.** The start position needs FicTrac bridge 3.4 or later; an
  older bridge silently opens every trial on frame 0. The run now says so once, with the fix (restart
  the bridge from the current repo).
## v0.90 (2026-09-26) · The replay fly walks

- **The fly in the replay 3D window now walks with the recorded data.** Its legs step in a
  tripod gait (front and hind legs on one side move together with the middle leg on the
  other side, the two groups alternating), driven by the fly's forward speed and turning rate
  averaged over the last 100 ms. Faster walking means quicker steps. While a leg is on the
  ball its foot moves with the ball's surface, so the feet stay planted as the ball rolls
  under them. Turning changes each leg's stroke the way real flies' strokes change: in a
  gentle turn the outer legs take longer strides, and in a sharp turn on the spot the inner
  legs step backward. When the fly stops, it stands still. The model follows the Ramdya lab's
  NeuroMechFly v2 (tripod oscillators steered by left/right drive asymmetry).
- **The fly is tethered, as on the rigs:** a steel pin glued on the middle of the thorax (a
  quarter of the way back from its front), held by a brass rod that leans back and leaves the
  arena through its open top.

## v0.89 (2026-09-24) · Per-trial closed-loop start position; no stale frame at epoch start — bridge 3.4

Why this exists, the bench evidence and the alternatives considered: `docs/development/closed-loop-start-frame.md`.

- **`startClosedLoop` accepts `params: { start_frame: N }`.** Since bridge 3.3 every closed-loop epoch
  re-tares the heading, so the display always opened on frame 0. `start_frame` becomes the bridge's
  `offset` (N × pitch) for that epoch, so the trial opens on frame N and the fly's turning moves away from
  it with the protocol's coupling. This is how a place-learning protocol starts every trial a fixed
  distance outside the safe zone, alternating sides (the MATLAB p058 rig). Set the trial's `frame_index`
  to the same N so the display shows it before the first FicTrac frame. A non-integer or negative value
  fails the step with a message. Needs the matching bridge; an older bridge ignores the key.
- **No more stale frame at closed-loop start (bridge 3.4).** The runner pushes `epoch: true` and then
  turns apply on; a frame the bridge had computed just before it processed that config could still
  arrive afterwards and was applied, flashing a wrong index for one frame period (rig03 bout 6,
  2026-09-23: frame 0 instead of 108, 1 epoch in 22). The bridge now stamps every frame with an
  `epoch` counter (+1 per tare) and the client withholds frames still carrying the pre-tare id until
  the first post-tare frame (or 1 s). Withheld frames show as `stale` in the bridge stats. An older
  bridge without the stamp is unaffected.

## v0.88 (2026-09-24) · Replay a recorded run — from its log alone, or from a link

- **↺ Replay a run** (Run view, next to Test experiment; also File ▾ → *Replay a recorded
  run…*) plays a recorded experiment back through the Run view: the sequence highlights the
  step that was running, the Scope redraws the fly's turning / forward / heading with the
  trial, closed-loop and LED annotations, and optional **sound** follows the fly. Play /
  Pause (Space), a seek slider (← / → jump 5 s), 0.5× / 1× / 2× / 4×. **The arena is never
  driven** — the page's hardware-output interlock is on for the whole replay and every live
  control is locked; **■ Stop replay** returns to the live Run view.
- **Only the log is needed.** Pick one of the course repo's **Recent runs** (every bench,
  newest first, filterable by protocol / person / genotype / rig / date / run id) or open a
  `.jsonl` / `.jsonl.gz` from this computer. The protocol is **found for you** from the log's
  metadata: the open protocol if it is the same version, else the course repo (the rig's
  folder, `shared/`, every other bench), else this site's library — and if the file has been
  edited since the run, the repo history is searched for the **exact version that ran**
  (the replay bar says "Protocol ✓ exact version … @ <commit>"). A run whose protocol was
  never committed still replays from the log alone (steps from the log, patterns matched by
  their SD number). Advanced ▸ lets you supply the YAML or `.pat` files by hand.
- **Links.** A replay of a repo run puts itself in the address bar —
  `arena_studio.html?repo=reiserlab/cshl-2026-course&replay=runlogs/<bench>/<file>.jsonl.gz`
  (or `&replay=<run id>`) — and **🔗 Copy link** copies it. Opening such a link loads the run
  paused at its first step; the first ▶ Play also opens the 3D window.
- **3D arena window** (🧊 3D view): a separate, movable window in step with the replay — the
  pattern and frame the arena showed, the LED glow, and now a **cartoon fly** (drawn 2× life
  size — 4.6 mm on the 9 mm ball — so it reads at arena scale) standing on the ball and facing
  the front of the display, with the
  ball sitting in a **black Ø 12 mm holder** that rises to just below its equator, as on the
  rigs. The window **opens behind the fly**, slightly above it, looking past it at the front of
  the display (most of the display in view, not all); **Reset** returns there and **Overview**
  shows the whole arena from outside. New **Fly** camera: a close-up from just behind the fly.
  (The fly hides itself in the Fly eye view, whose camera is where its head is.) The window
  opens **small and out of the way** — beside the Studio if the screen has room, otherwise over
  the greyed-out Run-details column — so it never covers the replay bar, sequence or Scope; in a
  small window its info bar collapses to one slim row.
- **Run view no longer spills over the Scope.** On a short window (the Scope dock at half the
  screen plus the SD-pattern warning or the replay bar), the Run column's cards used to paint
  over the dock; the column now scrolls inside its own area instead. The **Runtime variables**
  card is hidden when the open protocol declares none (it only said "None declared"), giving
  that height back to the sequence.
- **The ball rolls with the fly.** In the 3D window the ball now carries FicTrac-style
  markings — large black blobs plus a few sharp-edged shapes (triangles, a quad, a pentagon,
  an L), easy to follow from frame to frame — and it turns exactly as the recorded FicTrac
  data says: it yaws with the fly's turns and rolls under its forward and sideways steps
  (the fly stays fixed, facing the display, as on the rig). Seeking lands on the same ball
  orientation as playing through. Reloading the 3D window keeps it in sync.
- Repo pattern previews are now read from `raw.githubusercontent.com` when signed out, which
  does not use the GitHub API's 60-requests/hour anonymous allowance.

## v0.87 (2026-09-23) · The scope shows a trial whose LED is on from the first frame

- **Lit-baseline trials now emit their LED events.** A `led_activation` whose zone covers every frame
  (the course "uniform heat" baseline/probe trials, `level: 3, on_ranges: [[0, 199]]`) or whose
  `baseline` is above 0 lit the LED at trial start but never emitted a `led-activation` event, because
  nothing "changed" on any later frame — so the scope drew no pink LED box and the run log (and the
  dashboard's LED trace) read the whole trial as LED off (rig03, 2026-09-23, `2zo017ag`). The runner
  now emits `on: true` (`baseline: true`, no frame index) when a trial starts lit, and `on: false`
  (`teardown: true`) when a trial ends with the LED lit, so the box also closes at the trial boundary
  instead of bleeding into the next trial. Dark starts and dark teardowns stay silent. Readers already
  tolerate the null index (`run-log.js`, `arena-studio-alt.js`, dashboard `analysis-core.js`).

## v0.86 (2026-09-22) · LED activation: graded zones with linear ramps replace hysteresis

- **Why:** the closed-loop LED (`led_activation` on a Mode-3 `trialParams`) could only be
  ON or OFF inside hard-edged frame bands, with `hysteresis` as the anti-chatter — and a
  common request was a dim baseline with a brighter probe zone, and soft edges.
- **Now:** `led_activation` takes a **`baseline`** level (% outside every zone, default 0)
  and a list of **`zones`**, each with its own **`level`** and linear **`ramp_in: [a, b]`** /
  **`ramp_out: [c, d]`** edges (baseline at `a` → level at `b`; level at `c` → baseline at
  `d`; `a == b` or `c == d` is a hard edge; one index means a hard edge). Zones may wrap
  through frame 0; where they overlap the brighter one wins; a level below the baseline
  is a dip. Levels are fractional (0.1 % steps in the designer); anything below 1 % is
  raised to 1 % because the driver is dark down there.
- **The LED follows the displayed frame** — after any bias waveform — so a zone marks where
  the stimulus is on the arena, whatever the fly or the bias did.
- **Old protocols keep working:** `level` + `on_ranges` are still accepted (each inclusive
  band is a hard-edged zone). `hysteresis` is accepted and **ignored**, with a warning in
  the run log and the Edit pane; delete it and give the zone a few-frame ramp instead.
- **Stimulus-safe sending:** the LED voltage is re-sent only when it moves by ≥ 4 mV (about
  one write per frame *while ramping*, none on a plateau) and never ahead of a frame the
  closed loop is about to send, so ramps don't cost closed-loop latency.
- **Designer:** the LED activation pane shows *baseline*, a *zones* list (**+ zone**, per-zone
  level / in from–to / out from–to, ✕) and the legacy range rows only when present. Every
  number is anchor-bindable (🔗). `validate-protocol.mjs` lints leftovers.
- **Run log:** each LED write is a `led-activation` event with the level that took effect
  (`ledPercent`) and the commanded `mv`, so ramps are reconstructable step by step.
- Library protocol `led_activation_quadrant_test` gained a ramped condition and a
  baseline + wrapping-probe condition. **Bench check still needed:** a photodiode on the
  LED through a ramp (monotone, no flicker) and unchanged `req_age_us` with ramps active.

## v0.85 (2026-09-21) · Closed-loop `coupling` replaces `gain`; fractional couplings no longer jump

**Restart the FicTrac bridge** — `pixi run bridge` must report **3.3**.

- **Why:** the old closed-loop `gain` was a display pitch in degrees per frame (1.8 = 360°/200
  pixels) pretending to be a coupling strength — and it was applied to a heading that wraps at
  0/360°, so any value other than ±1.8 made the display **jump once per ball revolution** (for
  example 2.4 jumped 90°, 1.44 jumped −88°). That is why "any gain but −1.8 did odd things".
- **Now:** `startClosedLoop` takes a dimensionless **`coupling`** — `1` = the display follows the
  ball 1:1 (the default), `0.75` / `1.25` = the world turns less / more than the ball, `-1` =
  reversed, `0` = the display ignores the fly (a pure-bias control condition). The bridge keeps
  the fly's turn *unwrapped*, so every coupling is seamless through any number of revolutions.
  The display pitch comes from the session rig automatically (360° over the arena's azimuth
  pixels); a `deg_per_frame` override exists for patterns that step more than one pixel per frame.
- **A bias is no longer reversed by a negative coupling** — the disturbance is defined in display
  degrees, so `coupling: -1` reverses the fly, not the waveform. (Isabel's docs used to say the
  opposite for `gain`; they are updated.)
- **`gain` is retired — gently for the common case.** The legacy `gain: 1.8` / `-1.8` (the only
  values that meant an exact coupling of ±1) still run, as coupling ±1, with a deprecation warning
  in the run log; any other value (`1.2`, `0.18` …) meant a fractional coupling that used to jump,
  so it is **refused** with the migration recipe (banner names the equivalent coupling). All
  library protocols are updated (`soak_mode3_stress`'s `gain: 0.18` became `coupling: 10`), and a
  companion PR migrates the 37 course-repo protocols. `validate-protocol.mjs` flags leftovers.
- **Console:** the FicTrac panel's *gain* box is now **coupling** (presets 1 · −1 · 0.75 · 1.25)
  next to a read-only "°/frame" from the rig. The Run view's bias readout is unchanged.
- **Reports:** `closed-loop-report.py` reconstructs `idx` with the new formula on bridge-3.3 logs
  (and the old one on older logs) and prints the coupling and pitch per epoch. A FicTrac restart
  mid-epoch now re-tares the heading and is logged (`heading_tare` `reason: ft_reset`).

## v0.84 (2026-09-21) · Runtime variables — adjust opto intensity (or any exposed variable) during a run

- **New "Runtime variables" panel in the Run view.** A protocol can expose a few of its variables to
  the operator by declaring them under `runtime_controls:` (type, allowed range or values, units).
  Those — and only those — appear in the panel with their allowed range, the value currently in
  force, an input, and a state chip. Protocols that declare none show "None declared". The first
  use is optogenetic LED intensity: see the new library protocol *Opto intensity as a runtime
  variable* (`opto_intensity_runtime_test.yaml`, Mode 2, no FicTrac needed).
- **Apply is explicit and takes effect at the next trial.** Type a value, press **Apply**: the
  panel validates it against the declared bounds first (out-of-range or non-integer values are
  refused inline), then the change is *pending* (amber, pulsing) until the next trial boundary,
  where every pending change takes effect at once and the chip turns green **applied · from
  trial N**. Nothing changes mid-trial; the new value stays until you Apply again. If the run ends
  before another trial starts, the chip turns red **not applied** and the log says so.
- **Fully logged, YAML untouched.** Each Apply is written to the run log with who (the Experimenter
  field), when, an optional reason, old → new values and the first affected trial; every trial's
  fully resolved parameters are recorded too, and `run_metadata` lists the exposed controls. The
  protocol file is never rewritten. Available in safe mode — the protocol author bounds what can
  change.
- **Protocols that need features the web runner lacks are refused, not run wrong.** A protocol
  listing `requires: [flow_control]` (the coming trial-check / repeat-until constructs) still
  opens for editing, but ▶ Run / ▶ Test refuse with a clear banner — MATLAB may run it. The
  validator (`validate-protocol.mjs`) also reports `requires:` and checks `runtime_controls:`.

## v0.83 (2026-09-19) · Closed-loop bias (disturbance) waveforms, heading tare, any-length closed loop

Isabel's closed-loop work (PR #175, built against v0.71) merged onto the current Studio.
Three user-visible changes, described in the sections below as they were written; the
version numbers inside them refer to that branch. **Restart the FicTrac bridge** —
`pixi run bridge` must report **3.2** for the bias and the tare to take effect.

### Closed-loop trials start in front of the fly (bridge)

A **FicTrac bridge** change — no Studio update needed, but the bridge must be
restarted to pick it up. Protocols are unchanged.

- **Fixed: a closed-loop trial no longer jumps the display away from the fly on its
  first frame.** The pattern would appear centred in front of the fly (`frame_index:
  0`) and then immediately snap somewhere else — frequently out of the fly's field of
  view — because the frame index was computed from the fly's *absolute* accumulated
  heading. Measured across 12 real fly recordings (bench03): a median **55–156 frame
  jump, up to 189 of 200 = 340° of arena**, and up to the whole pattern on a 20-frame
  grating. Reported by Isabel from real experiments.
- Each closed-loop trial now **zeroes ("tares") the heading at its start**, so the
  display opens where the pattern was loaded and the fly's turns — plus any bias —
  move it from there. Every condition tares, including a `bias_type: none` baseline.
- The fly's turn is now read **relative to the trial start**, wrapped to ±180°, so a
  fly that crosses the 0/360° heading boundary reads as a small turn rather than a
  large one. This also matters for short tiled patterns, where the two are not
  equivalent.
- `offset` still applies on top, so it can deliberately start the display somewhere
  other than dead ahead.
- **Analysis note:** the bridge logs a `heading_tare` event per trial carrying the
  zeroed heading. Offline reconstruction of the displayed frame must apply it —
  without it every recomputed index is off by up to most of the pattern. The Studio's
  replay parser surfaces it alongside the bias epochs.
- Unchanged: the plain Console closed loop (no protocol) still maps absolute heading
  exactly as before. The tare applies to protocol-driven trials.

### Closed loop works with any pattern length, not just 200-frame ones

- **Fixed: a closed-loop trial on a pattern with fewer than 200 frames drove the
  arena to frames that did not exist.** The display showed a flickering diagnostic
  glyph with the real pattern flashing through, and afterwards the arena could stop
  responding to Console commands until it was power-cycled. Reported by Isabel
  running a 20-frame grating where the same protocol had worked with a 200-frame
  bar; 91% of the frame commands in that run were rejected by the controller.
- The cause was the frame count never reaching the FicTrac bridge, which then
  assumed 200. The Studio now reads the true count **from the controller** when it
  is not already known from the pattern file, so any pattern length works.
- **A closed loop will no longer start on a guessed frame count.** If neither the
  pattern file nor the controller can supply it, that step fails with an explanation
  in the run log and the rest of the run continues — instead of silently streaming
  out-of-range frames for the whole trial.
- No protocol changes needed. In particular a short pattern is perfectly valid: a
  20-pixel-period grating only needs 20 frames, and the closed loop tiles it around
  the arena. Keep the usual `gain: 1.8` on a 10-column G6 — do not rescale it to the
  frame count.
- If you hit the old symptom before updating: **Disconnect → Connect** in the
  Studio is worth trying before a power cycle.

### Closed-loop bias — add a disturbance to a fly-on-ball trial

- **A closed-loop condition can now add a smooth disturbance to the visual
  display**, so the arena keeps moving even when the fly holds still. This is
  the stimulus for disturbance-rejection experiments: impose a known motion and
  see how the fly counter-turns to null it. Set it per condition in Edit → the
  condition's **Start closed-loop** command, which grows three fields:
  - **Bias waveform** — None, Constant (steady drift), Sine, or Square.
  - **Bias amplitude (deg/s, peak)** — how fast the display is pushed. A
    **positive** amplitude turns the display **clockwise** (equivalently, the
    pattern sweeps rightward across the fly's view); negative turns it
    counter-clockwise. Confirmed on the arena.
  - **Bias frequency (Hz)** — for Sine and Square only; Constant ignores it.
- **Constant** drifts the display steadily in one direction. **Sine** and
  **Square** push it equally left and right around the frame it started on, so
  they add no net rotation over a trial. Because the amplitude is a *speed*, how
  far the display travels shrinks as the frequency rises: at 90 deg/s a sine
  covers ±28.6° at 0.5 Hz but only ±14.3° at 1 Hz.
- **The Run view shows the live bias** next to the closed-loop indicator — the
  waveform the running protocol asked for, plus the angle it is adding right now
  — so you can confirm at the bench that it took effect. It is read-only there;
  the protocol is the only place it is set.
- **Stop closed-loop clears the bias**, so a disturbance never leaks into
  following trials — and so does **pressing STOP mid-run**, which skips the
  protocol's own Stop closed-loop entirely. Without that, the next run started
  with the previous run's disturbance still going (and the bridge kept driving
  the arena after STOP). Bench-reported and fixed before release.
- A ready-made sweep of all four waveforms ships as **FicTrac closed-loop
  bias/disturbance test** in File ▾ → Open from library.
- Needs an updated FicTrac bridge (`pixi run bridge`, reports version 3.2 or
  later) — the bias is computed there. An older bridge simply ignores it (verified:
  a stale bridge keeps streaming normally, it just applies no disturbance).
- **Validated on arena hardware.** A full 8-condition run drove a real controller
  and the recorded log matches the intended frame index on every one of its 328,733
  frames; the rotation direction was checked by eye. Not yet used in an experiment
  with a behaving fly.
## v0.82 (2026-09-17) · LED activation fields can be bound to variables

- **The LED activation pane now has the 🔗 button on every value.** Level, hysteresis, and both ends of each ON
  range are edited on their own YAML path, exactly like the other trialParams fields, so each one can be bound to an
  existing anchor, given a new one ("Create & bind"), rebound, or unbound, and shows the `→ &name = value` chip
  when bound. Before, the pane had no binding controls at all.
- **Editing the pane no longer flattens existing bindings.** Every change used to rewrite the whole
  `led_activation` object with resolved numbers, so adding a range silently replaced a hand-written `level: *led_level`
  with the literal. Ranges are now appended and removed in place and scalars are written one at a time. (Shared fix:
  a plain object written through `docSet` is stored as a real YAML node, so fields beneath it stay addressable.)
- **Block `repetitions` gets the 🔗 button too.** The sequence inspector's repetitions field can now be bound to an
  anchor (or created as one) like any command parameter; a bound block shows the chip with the resolved count.

## v0.81 (2026-09-15) · Watching the Run log no longer slows the experiment

- **The Run view's Log dock no longer throttles closed loop.** Every command appended two lines to the visible log,
  each with a forced layout — on the Windows lab PC that cut the closed-loop apply rate from 175 Hz to 51 Hz whenever
  the dock showed the Log (found by Isabel, 2026-09-15; the Scope and Console views were unaffected because the log box
  is hidden there). Log lines are now queued and rendered 20 times a second in one batch, with one layout read and one
  scroll. Nothing changes in what is logged or recorded.

## v0.80 (2026-09-15) · Slow host no longer fails a recovered controller

- **After a link drop or reset, slow replies from a healthy controller no longer halt the soak.** The post-mortem
  used to declare `self-reset-failed` / `reset-failed` whenever any post-reconnect probe took longer than 50 ms,
  even with the controller identity verified and every probe answered ok. On the Windows lab PC (2026-09-15) the
  host itself added 36–80 ms per round trip, so a perfectly recovered controller was judged dead and the soak
  stopped. The verdict now asks the controller: if GET_HEALTH's loop-max over the last second is fast, slow replies
  are host-side latency — recovery stands, the log row carries `hostSlow: true`, and the Console message says so.
  A controller that is slow by its own account (or an old firmware with no health reading) is judged as before.

## v0.79 (2026-09-13) · Session rig follows the controller

- **A fresh Studio no longer starts on the wrong arena.** With no explicit rig (no `?rig=`, no user pick) the
  session rig used to be the first entry of the rig index (`g6_3x10`), whatever controller was plugged in. It now
  follows the geometry the controller reports at connect (`GET_FIRMWARE_VERSION` rows × cols): on a 2×10
  controller that is the CSHL fly-on-ball rig. Explicit choices are never overridden; the derived rig's I/O
  power-on defaults are applied.
- **Frame counts come from the card.** After the SD listing the Studio reads every pattern's header
  (`GET_PATTERN_INFO`), so the closed-loop heading→index modulus is right for patterns whose thumbnail
  was never rendered (an 8 MB pattern used to fall back to 200 frames and wrap).
- **A link drop mid-run is a controller fault even when the runner's terminal event beats the disconnect
  listener** (the link being down at an abort nobody requested is the evidence; forced-watchdog drill, bench).
- **The stimulus-quality verdict is bound to its run.** A late terminal event from a previous, aborted run
  can no longer finalize the next run's trials (it did once on the bench, one second into a drill, and
  the real stall went unjudged).
- **Banner when the SD diagnostic switches are on at connect** (`SET_SD_DIAG` readback ≠ 0): the switches persist
  until a controller reboot and silently degrade every trial; the banner names the arm and how to clear it.

## v0.78 (2026-09-13) · Whole-stack review fixes: the verdict lands in the log

- **The stimulus-quality verdict is written before the run log is exported.** The final telemetry
  drain and the `trial_quality` event used to run after the export had closed the bridge's file, so
  committed logs lost the run's last records and the verdict. Both now run first, on normal runs and on
  controller-fault runs (after the post-mortem, before the deferred commit).
- **Missing telemetry can no longer produce a `pass`.** A drain error, a refused batch, a sequence gap
  or an incomplete final drain marks the open trial `unknown`; a batch the bridge socket failed to send
  is no longer acknowledged (the controller keeps those records for the next poll).
- **Slow reads visible only in a FRAME record count.** A read over 10 ms flags the trial even without
  an `sd_slow` event (ring-v1 firmware only emits those above 20 ms); counted once per read. Same rule
  in `scripts/telemetry-report.py`.
- **A watchdog self-reset mid-run is recorded as a controller fault** (outcome `CONTROLLER_FAULT`,
  auto-committed) instead of `ABORTED_BY_USER`.
- Stress protocol gain corrected to 0.18 °/frame for the 2000-frame sine (the bridge divides heading
  by gain; 18 moved 5 frames per 90° jump instead of 500). Wire-comment fixes (crash report gate = flag
  bit 3, SD diag gate = bit 6, FRAME `sd_load_us` is u32).

## v0.77 (2026-09-13) · SD-card stall visibility: per-trial stimulus quality, card identity, request→display latency

- **Display freezes are now flagged per trial.** The controller's SD card stalls for 30–90 ms every
  ~24 k reads of a large pattern (card-internal housekeeping; the display holds the last frame and
  the queued closed-loop commands are coalesced). With firmware that reports it (`sdfast` in the
  firmware label), the Studio classifies every trial **pass / flagged / unknown** from the controller
  telemetry ring: any SD read or request→display age over **10 ms** (Michael's worst-case acceptable
  freeze; 5 ms is the target) flags the trial; incomplete telemetry coverage is `unknown`, never
  `pass`. Each gap is a `display_gap` event in the run log, the per-trial table is a
  `trial_quality` event at run end, and a banner names the flagged trials. Flag only — excluding or
  repeating a trial stays the experimenter's decision.
- **Which SD card ran the experiment** is recorded: the Studio reads the card's identity (maker,
  product name, serial, manufacture date, capacity, FAT type, cluster size) at connect and writes
  it into `run_metadata.sd_card`, so card comparisons are attributable.
- **Request→display latency in the log.** Frame rows now carry how long the request waited before
  the panels got it (`req_age_us`), how many loads were replaced before being shown, and whether the
  pattern file is on the fast (contiguous) seek path. Readers treat the new columns as optional.
- Telemetry drain keeps up in a background tab (per-poll budget raised 5×); new analysis script
  `scripts/telemetry-report.py` (SD read cost by step, stall clusters, per-trial verdicts).
- Bench A/B helper `Studio.setSdDiag(flags)` (firmware with `SET_SD_DIAG` 0xCE): forces the legacy FAT-chain
  seek and/or disables the same-index read skip per iteration for the causal test of the card stalls
  (`docs/development/archive/mode3-2026-09/sd-stall-causal-test-plan-2026-09-13.md`); the arm is recorded in `run_metadata.sd_card.sd_diag`.
- **Open-loop soak.** The soak driver accepts protocols without a FicTrac plugin (e.g. the Mode-2
  SD control `protocols/soak_mode2_open_loop.yaml`): the bridge is still the logger, but the
  "simulator frames arriving" gate and the 0x70 exposure test are skipped. New campaign protocols
  `soak_mode3_stress.yaml` (8 MB sine + 813 KB bar at 286 Hz) and the generator
  `scripts/make-stress-patterns.js`.

## v0.76 (2026-09-11) · Controller-fault detection, post-mortem probes, soak driver (fw #50)

- **2026-09-12 review fixes (Codex gpt-6-astra, see `.codex-review/report-20260912-status.md`):**
  a faulted run's log is committed only after the post-mortem (probes + controller ring dump) has
  finished; "recovered" now requires the same controller (MAC) and every required probe answering
  fast; the controller ring drain acknowledges records only once the bridge stored them; the ring is
  enabled only when the firmware declares it (no blind 0xA8 on older builds) and has an on/off
  switch in Console → Debug ▾ for a telemetry-off control arm; replay and dashboard readers ignore
  the new `cc`/`cf`/`cs` rows; soak iterations that streamed almost nothing are marked
  `unexercised`; the wedge analyzer reports runner-declared faults (`fault-declared`).

- **A frozen controller now stops the run instead of finishing it.** During Mode-3 closed loop the
  Studio used to ignore every frame-command timeout and let a run "complete" (and auto-commit) with
  the arena dead. Now 3 failed frame commands out of the last 10 trip a fault: closed loop stops, the
  run aborts with outcome **CONTROLLER_FAULT** (never "aborted by user"), and the run log is still
  committed — the record of a run the controller killed is evidence. A timed-out trial command is
  labelled the same way.
- **Post-mortem probes after a fault.** The Studio waits a moment, confirms the controller is really
  unresponsive, then for about a minute asks it a fixed set of questions (controller info, frame
  counters, an SD read, the new health counters) with long timeouts, so the run log records how
  slow it actually is — not just "timed out". Everything lands in the run log as `probe` rows.
- **Soak (repeat protocol)…** (File ▾, advanced only, or `?soak=1`): repeats the open protocol
  unattended — N times or for H hours with a gap — to reproduce the rare freeze overnight with the
  FicTrac simulator. Refuses to start unless the bridge confirms `behavior_v2` logging and frames
  are arriving. On a fault: first fault halts (controller left as-is for inspection) by default;
  later faults can reset the controller, reconnect without a click, verify it is the same
  controller, and continue. Soak runs are never auto-committed; scan them with
  `scripts/wedge-scan.py`. Ships with `protocols/soak_mode3_closed_loop.yaml`.
- **Console → Debug ▾ → Controller health**: reads the controller's loop timing, SD-read stats,
  counters and what it was doing before its last restart (firmware with GET_HEALTH, capability
  bit 7). The runner's own commands (trial start, STOP) now appear in the run log too.
- **Controller telemetry ring (first cut).** With firmware that has the ring, the Studio drains
  the controller's own event log ten times a second while connected and writes it into the run
  log as compact `cc` (command received + status), `cf` (frame displayed, SD load time, SPI time)
  and `cs` (state changes, error glyphs, slow SD reads, boots) rows next to the FicTrac frames.
  The ring survives a controller reset, so after a fault the post-mortem pulls the controller's
  last seconds as a crash dump. `scripts/wedge-scan.py` reports the counts, worst SD read, state
  events and, with `--verbose`, the records before a wedge. Needs bridge ≥ 3.1.
- **Firmware build identity in every run log.** On connect (and after any automatic reconnect)
  the Studio reads the controller's build — git commit, branch, build date, arena size — and
  records it as `firmware` in the run details and in `run_metadata` of every committed log, so a
  problem can be pinned to a build. Needs firmware with GET_FIRMWARE_VERSION (ships with the
  health capability); older builds still show the legacy "v1".

## v0.74 (2026-09-07) · Console "Analog In" panel — live readout + loopback self-test

- **New Console tool: Analog In.** A left-rail button opens a live readout of both
  "Analog In (±10V)" connectors — value, a ±10 V bar, min/max, and a 30 s trace —
  polled at 10 Hz (or 5 / 2 Hz) while the panel is open. Polling pauses by itself
  during a run, when the link is down, or when the controller lacks the io_ext
  firmware, and it never floods the Console log. Readings are on the nominal scale;
  per-board calibration arrives with a later firmware, and the panel shows the
  controller's own report of its ADC resolution and calibration state.
- **Loopback self-test.** Cable "Analog Out (0-5V)" to an input and run the sweep:
  the Studio steps the output 0 → 5000 mV, reads the input at each step, fits slope
  and offset, shows the table, copies it as CSV, and restores the previous output
  level. A flat reading near +10 V at every step is the signature of a board that
  still has the swapped front-end resistors (LAB-209).
- **Mode 4 gain field** now says what the number means: ×10, so 10 is unity = 100
  frames/s per volt (the G3 convention), and 2–5 gives the everyday 20–50 fps/V.
- Loopback sweep: a refused `SET_AO_VOLTAGE` (e.g. Analog Out in `frame_number` mode) now aborts the sweep with a hint instead of recording readings against an unapplied level; a refused restore is reported. The live poller also pauses while the Console's FicTrac closed loop is active (it owns the link). The sweep verdict now also requires |offset| ≤ 150 mV — a linear reading 1 V high is `check`, not `ok`.

## v0.73 (2026-09-06) · Replay opens gzipped and `behavior_v2` run logs

- **Replay reads the new log files.** The Alt replay picker lists and opens `.jsonl.gz`
  files (from the repo or a local file) and understands the compact `behavior_v2`
  arena echoes, so runs recorded by a v0.72 Studio replay exactly like older ones.
  The shared decoder (`js/runlog-format.js`) is the same code the analysis dashboard
  now uses, which also opens `.jsonl.gz` and `behavior_v2` from the repo, a local
  server, a URL or a dropped file and shows the committed size in its catalog.

## v0.72 (2026-09-06) · Run logs commit gzipped; compact `behavior_v2` log format; the bridge confirms the log level

- **Run logs now commit as `.jsonl.gz`.** The Studio gzips the exported log in the
  browser before committing it to the course repo (lossless, 6–8× smaller), so 40 s
  and hour-long runs no longer hit GitHub's ~35 MiB per-file ceiling (the rig03-sr
  40 s run that failed to auto-commit was 51 MB raw → about 6 MB gzipped). Anything
  still over 30 MiB after compression goes through GitHub's Git Database API
  instead of the Contents API. The run summary and the upload dialog show the
  committed size and, when used, the large-file path. **Readers must inflate:**
  the analysis dashboard and the replay viewer learn to open `.jsonl.gz` in the
  next release; until then open new logs with `gunzip` or the bridge's
  `--convert`. Old `.jsonl` files are untouched.
- **New default log format `behavior_v2`** (File ▾ → Run logging). Same frame
  rows as before; the per-command arena echoes (three quarters of a log's bytes)
  are written compactly by the bridge. `behavior_v1` stays selectable for one
  release; `full` is unchanged. Needs bridge 3.0 — benches `git pull` and restart
  `pixi run bridge`.
- **The bridge now confirms the log level it writes.** The run-start banner names
  the confirmed level and warns "bridge too old for behavior_v2 — logging
  behavior_v1" when the running bridge cannot write the chosen format (an old
  bridge used to fall back silently). The Console's read-only level mirror shows
  the confirmed level. `run_metadata` gains `log_format`.

## v0.71 (2026-09-04) · Closed-loop apply is reset at run start and abort

- **No more error floods at the start of a run.** If FicTrac closed-loop "apply"
  had been left on (Console use, or a run that aborted mid-trial), the next run
  pushed ball-tracking frames into its opening Mode-2 step and the controller
  rejected every one — hundreds of error lines in the first seconds (seen on
  rig03-sr, 2026-09-04). The runner now forces apply off at sequence start, at
  sequence end, and whenever a run aborts or the link drops. Protocol data and
  timing are unchanged.

## v0.70 (2026-09-04) · Metadata pick-lists restored; course age/sex/fly# lists load; token guidance

- **The Experimenter dropdown is populated again when no data repo is signed in.**
  A GitHub-UI edit to the site library's `configs/metadata/people.yaml` (2026-08-27)
  left an indentation error; the Studio swallowed the parse failure and showed an
  empty list, which blocked recorded runs. Fixed, and the metadata files are now
  parsed in the test suite and CI so a bad edit fails loudly.
- **Fly age / sex / fly-number lists now really load from the connected repo.** The
  read allowlist only permitted `roster.yaml` and `genotypes.yaml`, so the three other
  root vocab files were refused and the site list was silently kept. The opt-in
  post-run SD pattern archive (`pattern-sets/…`) was blocked by the write allowlist the
  same way; both are allowed now.
- **Sign-in text explains which token to use.** Org members: a fine-grained token
  scoped to the one repo (Contents read/write). Shared course account / outside
  collaborators: a classic token (`public_repo` for a public repo) — GitHub does not let
  a non-member own a fine-grained token for an org repo. Also says what an expired token
  looks like and where the renewal runbook is
  (`docs/development/data-repo-token-runbook.md`).
## v0.69 (2026-07-21) · ISP batch retries a failed panel twice

- **A failed panel flash now gets up to two retries** (was one) before being
  marked failed/skipped, with the attempt number shown in the log and report
  ("retry 1", "retry 2"). Paired with a controller-firmware change that
  varies its receipt-poll timing between attempts, so a retry re-rolls
  timing-related failures instead of replaying them exactly.

## v0.68 (2026-07-21) · Clearer ISP batch summary

- **The ISP batch summary now leads with the total.** A run where every panel
  flashed and CRC-verified used to end with "20 verified, 0 flashed, 0
  failed/skipped of 20", which read as if nothing had been flashed ("flashed"
  meant flashed-without-verify). It now reads "Done: 20/20 flashed (20
  verified, 0 unverified, 0 failed/skipped)".

## v0.67 — 2026-07-21 · Console picker previews any connected SD-card pattern

- **The Console pattern picker now shows a thumbnail for patterns already on
  the SD card from a prior session.** When a pattern's bytes are not in memory
  (this-session upload, built-in library, loaded course-repo protocol, or the
  linked repo's shared `patterns/`), the preview falls back to a live
  `GET_PATTERN_FILE` (0x84) fetch, the same call the SD table's Download
  button makes. Safe on firmware with the chunked, non-blocking 0x84 handler
  (reiserlab/LED-Display_G6_Firmware_Arena#16); an older controller can still
  wedge the link on this fetch.

## v0.66 — 2026-07-10 · Crisp edges applied consistently across all frames

- **The crisper-border treatment now applies throughout, not just the main
  boxes.** Two-tier, centralized in CSS vars: `--border` (every edge/divider,
  lifted from the old dim grey to a soft-white tint so the whole UI reads
  crisper in a lit room) and `--edge` (the brighter 1.5px treatment for
  structural frame boxes). Frames now on `--edge`: Console tool-rail buttons,
  the SD/log boxes, the run-view metadata card + scope/log dock, the console
  command group, the editor command cards, and the sequence/block rows — on top
  of the panels/cards already done. Internal dividers stay a single subtle line.

## v0.65 — 2026-07-10 · Linked course-repo patterns preview without a protocol

- **Fixed: shared course patterns now preview without first opening their
  associated protocol.** Linking a course repo now wires its root `patterns/`
  directory into the Console thumbnail system during page load, repo changes,
  and sign-in. The listing is eager but `.pat` bytes remain lazy: only the
  selected pattern is downloaded for rendering. A loaded protocol's colocated
  `_patterns/` files still take precedence over same-named shared files.
- Public course repos can supply these read-only previews while signed out;
  private repos continue to use the configured GitHub token.

## v0.64 — 2026-07-10 · Panel edges readable in a lit room; File-menu lock trim

- **Panels/cards now have a crisper edge.** The box borders (Console tool panels
  and the Run/Edit cards) went from a dim grey to a soft near-white 1.5px edge,
  so panels stay visually distinct on a dark monitor in a bright room. Internal
  dividers stay subtle so it doesn't get loud. (Chose a lighter border over a
  drop-shadow — shadows read as depth on light backgrounds but disappear into a
  dark theme under ambient light.)
- **Fixed the File-menu lock's spilling dark box.** The 🔒 GitHub-settings lock
  was picking up the generic full-width menu-item styling (width:100% + a dark
  hover fill), so clicking/hovering it drew a wide dark box that spilled past the
  menu's rounded corner. The lock is now its own compact size with a contained
  hover.

## v0.63 — 2026-07-10 · Scope shows conditional-LED activation as pink boxes

- **The oscilloscope now draws the conditional-LED (`led_activation`) ON periods**
  as pink boxes, the same style as the LED-drive overlay but **without a label**
  (the level is constant per trial and the gate toggles densely, so a label per
  box would be noise). Previously these didn't show at all — the closed-loop
  gate toggles the LED via a direct analog-out write, not a `setAnalogOut`
  command, so the scope's existing LED overlay never saw them.

## v0.62 — 2026-07-10 · Run log records the LED on/off state (not just times)

- **Fixed: conditional-LED (`led_activation`) transitions were logged with their
  time + frame index but WITHOUT the on/off flag or brightness**, and the trial's
  `led_activation` spec wasn't recorded either — so the committed run log showed
  *when/where* the LED toggled but not *whether* it went on or off. The run-status
  sanitizer that builds the bridge/course-repo log dropped those keys (`on`,
  `ledPercent`, `ledActivation`) because they weren't on its allowlist. Now they're
  kept, so the run log is self-contained: each `led-activation` event carries its
  ON/OFF state + level, and the `trial-running` event carries the activation spec
  (level / hysteresis / on_ranges). (Bench-confirmed against rig 6's first run.)

## v0.61 — 2026-07-10 · Course-repo pattern thumbnails survive a reload

- **Fixed: after a page reload, patterns from a course-repo protocol's colocated
  `_patterns/` set lost their preview GIF** (library patterns were fine). Their
  byte-sources were wired only when the protocol was opened and didn't survive a
  reload, so the Console picker showed "no preview." Now the last-opened course
  protocol is remembered (per tab) and its colocated preview sources are re-wired
  automatically on load — matching how the site library already re-wires itself.
  (Needs GitHub sign-in + the same course repo, same as opening the protocol.)
- Also made the Console thumbnail lookup **logical-name tolerant**, so an SD row
  like `004_frame2_h_ccw_200f.pat` matches a source keyed `frame2_h_ccw_200f.pat`
  (course-repo sets store unprefixed names; the SD lists them prefixed).

## v0.60 — 2026-07-09 · File menu: "Open experimental protocol" header

- **The File ▾ menu now labels its Open items.** A small accent-coloured
  "Open experimental protocol" header sits directly above Open local file… /
  Open from Library… / Open from Repo…, so it's clear those three open a
  *protocol* (not some other kind of file). Cosmetic only.

## v0.59 — 2026-07-09 · Conditional LED activation (index-gated LED in closed loop)

A closed-loop (Mode 3, FicTrac) trial can now turn the BuckPuck LED on **only
while the pattern is displaying certain frame indices** — e.g. LED on for frames
50–100 and 150–180, off elsewhere — driven live by the fly's behavior.

- **New `led_activation` on a trialParams command** (in the Designer: on a
  trialParams card, **+ add → led_activation**). It shows a small editor with:
  **LED level (%)**, **hysteresis** (frames of overshoot past a band edge before
  the LED switches off — set 0 for none, higher to stop chatter when the fly
  dithers on a boundary), and a list of **on-ranges** (`start – end`, 0-based
  frame indices, inclusive; **+ range** to add more). A ✕ removes the whole thing.
- **How it runs:** the browser watches each frame the arena actually receives
  from the bridge and flips the LED **only when it crosses into / out of** an
  active band — never per frame, so it doesn't disturb the closed-loop frame
  updates. The activation config is recorded on the trial, and each LED on/off
  transition is logged (with the frame index) in the run log for analysis.
- **Mode 3 only** (that's where the frame index is computed on the host). The
  editor shows a warning if you add it to a non-Mode-3 trial; the runner ignores
  it there. The LED is forced off at trial end, on Stop, and on disconnect.

## v0.58 — 2026-07-09 · Duplicate SD pattern names: surfaced, pickable, and gated

Two same-named patterns on the SD card (e.g. `002_grating.pat` + `005_grating.pat`
from two protocols' sets) used to be resolved silently — the picker showed one
entry and whichever file the name lookup happened to keep is what ran,
"regardless of which version you choose" (reported by Hannah-Marie). Now:

- **Duplicates are visible**: the Patterns status line shows `⚠ N duplicate
  names`, and the bench log lists exactly which files collide.
- **You can pick a specific copy**: each same-named file gets its own picker
  entry (`5 · grating ⚠ dup — 005_grating.pat`), and clicking its SD row selects
  that exact file — index-precise, no more guessing. Thumbnails show the right
  file's preview too.
- **Protocols can't silently play the wrong file**: name-based resolution
  refuses ambiguous names, and the Run gate says why — "matches multiple SD
  files — delete or rename the extra copy" — instead of running a coin-flip.
  (Names that fall back to an explicit numeric pattern_ID still run, with a
  warning naming the duplicate.)

The real fix at the bench remains: don't keep two patterns with the same name on
one card — but now the Studio tells you when it happens instead of picking one
silently.

## v0.57 — 2026-07-09 · `?advanced=0` forces safe mode

- **A link with `?advanced=0` now forces safe mode** and forgets any remembered
  unlock on that browser — so a bookmarked `?advanced=0` link guarantees a
  student/kiosk machine opens locked, even if it was previously unlocked. It then
  stays safe on later loads. (Also fixed a latent scope bug where the `?advanced=1`
  URL request called an out-of-scope helper; both now use the exposed `Studio.*`
  refs.)

## v0.56 — 2026-07-08 · Advanced-mode password default → `2026`

- The built-in advanced-mode password is now **`2026`** (was `reiser`). A per-bench
  override via `localStorage['studio_advanced_pw']` still takes precedence.

## v0.55 — 2026-07-08 · Safe mode: true view-only editor + no pattern writes

- **The editor is now genuinely read-only in safe mode.** Previously you could type
  into command-card fields, settings, and the YAML box and the edits would silently
  revert (the model was locked, but the inputs weren't). Now those input surfaces are
  inert / read-only, so nothing accepts edits — you can still browse conditions,
  switch the Designer/YAML tabs, scroll, and read/copy the YAML.
- **Adding and deleting SD patterns is blocked in safe mode.** The Console's Add ▾
  menu (all six upload sources) and the per-row delete are now greyed and refused —
  they were the last write actions a student could reach. Unlock advanced mode
  (🛡 chip) to use them.

## v0.54 — 2026-07-08 · Sonification: chords & scales

- **The Notes dropdown gains chords and scales.** Alongside continuous / chromatic /
  pentatonic, you can now pick **major** and **minor** scales, **whole tone**, the
  **G major / C major / D minor / A minor** chords, a **Cmaj7** arpeggio, and stark
  **power 5ths**. Notes are now built on absolute 12-TET pitches, so a named chord
  really lands on its notes (C major = C-E-G) across whatever Freq lo↔hi range you set.

## v0.53 — 2026-07-08 · Repo open/save clarity, non-linear sound, test-mode scope

- **Open-from-repo is now grouped by source.** The picker (File ▾ → Open from Repo…)
  shows two clearly-titled sections — **This bench — `<id>` (rig-specific)** first,
  then a divider and **Shared protocols (class-wide)** — instead of one flat gray
  list. A protocol that exists in both is flagged (`⚠ also on your bench`), and empty
  sections say so. The window title reads **"Open protocol — choose a source"**.
- **Save no longer silently forks a shared protocol onto your bench.** If you open a
  **shared** protocol and hit Save, you now get an explicit confirm that a
  bench-specific copy is being made (the shared copy is left untouched) — with the
  option to pick a different name. Same-name overwrites in your own bench already
  prompted; this closes the one remaining silent-copy path.
- **Non-linear sound response.** The ▾ sound popover gains **Pitch curve** and **Vol
  curve** dropdowns — linear, **log** (low-end emphasis), **exp** (high-end emphasis),
  or **squared** — shaping how behavior maps to pitch and volume.
- **The oscilloscope now runs during Test experiment** (and single-condition tests):
  starting a run or test switches the dock to the live scope so you can watch trial
  parsing, annotations, and the LED indicator go by.
- **CLOSED LOOP marker.** When a closed-loop trial (Mode 3/4) starts, a bright-green
  **CLOSED LOOP** tag appears at the top of the heading row of the scope.

## v0.52 — 2026-07-08 · Sonification: editable pitch frequency range

- **The tone's frequency range is now editable** in the ▾ popover — a **Freq lo → hi
  (Hz)** row (default 196–1568). It sets the pitch span for both the continuous glide
  and the quantised note scales (pentatonic/chromatic notes are generated across it).

## v0.51 — 2026-07-08 · Sonification tracks behavior

- **Sound defaults now match the behavioral channels:** tone = **turning speed**
  (|turning|), volume = **overall speed** (was forward). The pitch/volume min–max
  defaults come from the channel's own range (tied to the scope axis limits), and
  **snap to the new channel when you change the source** — no more a fixed tone-range
  default that stays put.
- **Pitch low↔high tracks the metric low↔high** — low turning speed → low note, high →
  high note.
- **New "signed" option for the tone** (in the ▾ popover): off (default) = turning
  speed; on = signed turning (direction sets low vs high about the middle), with the
  range flipping to ±limit.

## v0.50 — 2026-07-08 · BuckPuck recalibration + scope defaults/polish

- **BuckPuck LED transfer function recalibrated.** Bench-tested: with the old curve
  input 1–4 % left the LED dark, 5 % flickered, 6 % was solid. The dead zone is gone —
  input **1 % now maps to the just-on level** (old raw 5 %) and 100 % stays full, so the
  whole 0.1–100 % scale is usable. Documented in
  `configs/calibration/buckpuck_g6.json`; the protocol `ledDrive` intensity inherits it
  automatically (shared `ledPercentToMv`). Rig-config-driven loading is tracked in #156.
- **Console LED tool: slider + type-in number in lockstep** (0.0–100.0, **0.1** steps),
  like the Test-display duty control, with a live control-voltage readout.
- **Oscilloscope defaults:** smoothing window **0.5 s**, span **1 min**, turning axis
  **±200 °/s**, forward **±20 mm/s**. Ball-diameter control removed (fixed 9 mm; moving
  to rig config, #156). A one-time reset adopts these on existing browsers too.
- **auto-Y is now a master toggle** — it autoscales every trace, overriding the fixed
  ± limits while on (fixes: auto-Y did nothing once you'd typed a fixed limit).
- **Scope polish:** trial-boundary lines ~33 % thinner; the FicTrac rate / sample-count
  readout is a compact two-line stack (no sphere diameter), hidden on narrow screens.

## v0.49 — 2026-07-08 · LED tool: brightness slider

- **The Console LED tool now has a brightness slider** (like the Test-display
  level/duty sliders) instead of a number box, with a live readout showing the
  power **%** and the resolved BuckPuck control voltage (e.g. `50% · 3000 mV`). Set
  applies it; OFF still drops to 0% / 5000 mV.

## v0.48 — 2026-07-08 · Scope lines under data + pre-run estimate

- **Scope trial-boundary lines now draw underneath the traces** instead of on top, so
  they mark where trials start without obscuring the data.
- **The Run button shows the experiment length before you run it** — e.g. `58 steps ·
  ~5:36` (flattened step count + estimated wall-clock, same math the run timer uses).
  Shown whether or not you're connected, alongside any "why can't I run yet" reason.

## v0.47 — 2026-07-08 · Console: LED as a proper tool panel

- **The LED control is now an 8th Console tool** (rail toggle + panel), alongside
  Patterns / Arena Trial / Step / Test / I/O / Panel firmware / FicTrac — replacing
  the fixed top bar from v0.46. Toggle it open/closed from the left rail like any other
  tool. Panel has a **power %** field + **Set** and a pink **OFF** (5000 mV dark);
  maps % → Analog Out mV via the shared BuckPuck curve (`ledPercentToMv`). Connect-
  gated like the other tools.

## v0.46 — 2026-07-08 · Console: slim LED bar

- (superseded by v0.47) A thin one-row LED bar at the top of the Console; replaced by
  the LED tool panel so it can be toggled from the rail like the other tools.

## v0.45 — 2026-07-08 · Run view: TURN OFF LED button

- **A small pink "TURN OFF LED" button** in the Run view's bridge strip drives the
  stimulus LED dark immediately — sets Analog Out to 5000 mV (the BuckPuck "off"
  level). Always available, including mid-run.

## v0.44 — 2026-07-08 · Scope sound settings popover

- **A ▾ next to ♪ sound opens a compact settings popover.** Choose which channel
  drives **pitch** (turning / forward / heading / none) and which drives **volume**
  (forward / turning / heading / **speed** / none), set the **min/max** input range for
  each, pick the **waveform** (triangle / sine / square / saw) and **note scale**
  (pentatonic / chromatic / continuous), and set a **master volume**. All settings
  persist. "speed" = combined turning+forward magnitude (overall activity).

## v0.43 — 2026-07-08 · Scope sonification (optional ♪ sound)

- **Optional "♪ sound" toggle on the scope** turns the fly's movement into music
  (Web Audio, no plugins). **Turning → pitch** (quantised to a pentatonic scale so it
  stays consonant) and **activity = forward speed → volume**. Both scale to the fixed
  `turn ±` / `fwd ±` limits when set, otherwise a sensible default range. Silent when
  data is stale/absent, and it stops when you leave the scope view. Off by default.

## v0.42 — 2026-07-08 · File ▾ menu opens on-screen

- **The File ▾ dropdown now opens to the right of the button** (it kept its old
  right-side alignment from when File lived at the other end of the top bar, so it
  slid off the left edge of the screen). If a future layout ever puts it where
  opening rightward would overflow, it flips back automatically.

## v0.41 — 2026-07-08 · Per-trial brightness (duty) in protocols + Run view

- **`duty` is now a first-class protocol field.** A `trialParams` command can carry
  `duty: 0–255` (per-trial brightness override; 0 = the pattern's own stored
  brightness). It round-trips through load/edit/save, shows up in the command card,
  and the Run view sends it to the arena. New commands created in the designer start
  at duty 0 — the card says "(0 = pattern's own)" right next to the field — so adding
  a trialParams never changes brightness until you dial it in.
- **The runner always declares duty on the wire** — trials that don't set it send 0
  ("use the pattern's stored brightness"), so one trial's override can never leak
  into the next. Each trial's duty lands in `runlog.json` automatically as part of
  the recorded trial params.
- **Protocol trials stay host-timed (compat).** The runner sends wire-duration 0
  (no controller auto-stop) so existing protocols behave exactly as before — the
  pattern keeps playing until the next command, and the browser remains the trial
  clock. Controller-timed trials will be adopted deliberately later, together with
  the run-complete event. The Console bench form still sends a real duration, so
  firmware timing stays testable there.
- **Optional params can be added/removed on command cards.** Controller commands now
  have the same "+ add:" row plugin commands already had — add `duty` to an existing
  trialParams, or ✕ it off to go back to the pattern's own brightness.
- **Gain limits updated to the new firmware range** (±32767, was ±127) in the
  designer's field clamps — matching the int16 gain that shipped in v0.40's wire
  re-layout.

## v0.40 — 2026-07-08 · Console trial panel speaks the new TRIAL_PARAMS layout

- **New wire format for trials** (firmware #4 / #39 re-layout, via webDisplayTools
  [#155](https://github.com/reiserlab/webDisplayTools/pull/155)): gain is now a full
  ±32767 range, and the trial duration is sent to the controller so **the arena stops
  itself** when the trial ends — the browser's own STOP now fires 2 s later as a
  backup only (the log says which one fired). Requires the matching new firmware; an
  arena on older firmware will misread trial parameters, so flash first.
- **Per-trial brightness (duty) in the Arena Trial panel.** A new optional `duty`
  field (0–255) dims just that trial; leave it blank to use the pattern's own stored
  brightness. Cleared by ALL_OFF / pattern re-select on the controller side.
- **Full trial provenance in the console log** — the TRIAL_PARAMS log line now records
  rate, start frame, gain, duration, and duty (when sent), so a bench session's log
  is a complete record of what each trial actually ran with.
- **Fixed: Console buttons were dead in safe mode.** The console's click dispatcher
  referenced two helpers (`SAFE_BLOCKED_CMDS`, `showBanner`) that live in a different
  script scope, so in safe mode (the student default) every console button threw a
  silent ReferenceError instead of working — advanced-mode machines never saw it.
  Blocked ops now show the "Locked in safe mode" banner again and everything else
  dispatches normally.
## v0.39 — 2026-07-08 · Scope opens bigger, dead gap trimmed

- **The scope now opens at half the viewport** (was ~1/3) and sits directly under the
  sequence card — the empty band above it (row gap + strip margin) is trimmed to a few
  pixels. Still resizable via the drag handle. Net effect: a noticeably larger
  oscilloscope with almost no wasted space between it and the controls above.

## v0.38 — 2026-07-07 · Scope: fixed-axis limits for turning / forward

- **Type a ± limit for the turning and forward rows** (`turn ±` / `fwd ±` boxes on the
  scope header). Enter a magnitude and that row's Y axis fixes to ±value; leave it
  blank to auto-scale as before. Values persist across reloads. **Heading is always
  fixed at ±180** (unchanged).

## v0.37 — 2026-07-07 · Scope: per-trial direction glyph + live trial shading

- **Direction glyph on the scope.** Open-loop trials now show a large ►/◄ centered in
  their span, driven by the trial's `frame_rate` **sign** (Mode 2) — so ± variants read
  at a glance without reading the name. Blanks and closed-loop trials show none. The
  direction also appears in the hover tooltip.
- **Live "pattern displaying" shading fixed.** The green trial-span underlay listened
  for an event the runner only emits on log replay (`command`/`trialParams`); it now
  also handles the live `trial-running` event, so the shading (and the new glyph)
  appear during real FicTrac runs.

## v0.36 — 2026-07-07 · Scope: hover to reveal full trial name

- **Hover the scope to reveal the full condition name** for whichever trial the cursor
  is over — the header labels are truncated/thinned for space, so this recovers the
  complete name on demand without cluttering the plot.

## v0.35 — 2026-07-07 · Scope label layout polish

- **Live value readouts (turning / forward / heading) moved to the bottom of each
  trace row.** They used to sit at the top of row 0 and collide with the stim/LED
  overlay labels; the top of the plot is now reserved for those.
- **Condition (trial-name) labels are smaller and dimmer** — 9 px, non-bold, in a
  tighter two-row header lane — so they annotate the traces without dominating them.

## v0.34 — 2026-07-07 · Clean duration display (no float artifacts)

- **Durations no longer show IEEE float noise.** A condition whose waits summed to,
  say, `0.74 × 3` used to display as `2.2199999999999998 s` in the Run view; the
  duration math now rounds to millisecond precision (→ `2.22 s`). This flows to the
  Run chips, the finish estimate, and the Edit timeline (actual arena timing is
  unchanged — it uses each command's own duration, not this display value).
- **Editor number fields strip float noise too**, so a value stored with a long
  floating tail (e.g. from another tool) shows cleanly in the inspector.

## v0.33 — 2026-07-07 · Readable scope overlay labels

- **LED label is just the level** — the pink opto-stim box now reads `25%` instead of
  `LED 25%` (the box already says it's the LED).
- **Trial-name labels no longer collide.** At longer spans (30 s, 1/2/5 min) the
  condition names used to overlap into an unreadable smear. Now: the white boundary
  line always marks where each trial starts; names are drawn in a **two-row header
  lane** and **only when they won't overlap the previous name**, so they thin out
  gracefully as the span grows. Long names are truncated with an ellipsis and get a
  dark backing for contrast.

## v0.32 — 2026-07-07 · Run-time estimate self-calibrates

- **The projected finish time now learns from your runs.** v0.31 added a fixed
  0.03 s/command serial overhead, which fit a command-light protocol but overshot a
  command-heavy one by ~18 s. The overhead is now **learned**: after each clean run,
  the Studio solves `(actual − duration-sum) / command-count` and folds it into a
  stored moving average, so the estimate converges on your rig's real timing over a
  run or two. Seeded conservatively, clamped to a sane band, and only trained by
  completed runs (aborts/errors don't skew it).

## v0.31 — 2026-07-07 · Console pattern-picker step, sharper previews, runner fixes

Batch of post-bench fixes:

- **Console "upload a set" now asks which patterns.** Choosing **Upload ▾ → From
  course repo / library (whole set)** and picking a protocol now opens a **checkbox
  picker** of that set's `.pat` files (all selected by default, with a Select-all
  toggle and live count) before anything is written to the SD card. A colocated set
  can be dozens of files and the card can't hold every protocol's set at once — this
  replaces the old "pick a set → dump all of it" behaviour.
- **Pattern previews render at HiDPI.** Thumbnails/animations now supersample the
  canvas by `devicePixelRatio` (capped 3×), so they're crisp on Retina screens
  instead of pixelated/upscaled.
- **Multi-frame previews autoplay.** Pattern thumbnails now loop automatically as a
  lightweight GIF (Console picker, stream preview, and the Edit inspector) instead of
  only animating on hover. The loop self-stops when the thumbnail leaves the screen.
- **"W · web" patterns preview in the Edit inspector.** A loaded course/library
  protocol's colocated patterns now show their animated thumbnail (and read as
  **W · web** with a coherent source dropdown) in the condition inspector — previously
  only patterns loaded into the SD-bundle builder previewed there, so repo patterns
  showed a W badge but no image.
- **Run-time estimate counts per-command overhead.** The projected finish time added
  only display/wait durations and ran short (~8 s over a ~10 min run); it now includes
  an estimate of the serial round-trip each wire command costs, so the projection
  tracks wall-clock more closely.
- **Runner highlights the right block.** The "you are here" row in the Run view now
  matches by sequence position (and trial index within a block) instead of by
  condition name, so a condition reused across blocks (e.g. `blank_1s`) lights the
  occurrence that's actually running, not the first one in the list.

## v0.30 — 2026-07-07 · Course-repo quick-links moved into the footer

- The **course repo ↗ protocols / logs / patterns** links moved from the fixed
  bottom-left box (which overlapped the timeline preview) to the **right side of the
  footer**, on the same row as the version / timestamp / GitHub link.

## v0.29 — 2026-07-07 · Metadata vocabs come from the connected course repo

- **The connected course repo is now the source of truth for all metadata
  vocabularies.** When signed in to the configured repo, fly **age / sex / fly-number**
  load from its root-level `ages.yaml` / `sexes.yaml` / `fly_numbers.yaml` (joining
  experimenter `roster.yaml` and `genotypes.yaml`, which already did this), and each
  ↗ source link repoints to the repo. **Offline / not signed in → the webDisplayTools
  site library** (`configs/metadata/*.yaml`) is the fallback. The rule is documented
  in CLAUDE.md; new controlled vocabs must follow it (`fetchCourseVocab`).
- Seeded the three vocab files into `reiserlab/cshl-2026-course` so instructors curate
  the pick-lists there.

## v0.28 — 2026-07-07 · Scope mode maximizes the canvas

- **Scope controls (win / span / ball / auto-Y / clear) now ride the dock header
  row** in Scope mode, and the **STOP / All-on / All-off** buttons hide there (they
  live in the Console) — so the scope canvas gets the whole dock.
- **The "waiting for FicTrac…" message is now large, centered on the scope** instead
  of a small line in the controls; the live rate/samples status sits on the header
  when data is flowing.
- **LED intervals are labeled with the commanded power** (e.g. "LED 50%") at the top
  of the pink box — the % rides from `ledDrive` through the run-status to the scope.

## v0.27 — 2026-07-07 · Course-repo quick-links (bottom corner)

- A small **course repo ↗** widget in the bottom-left opens the configured repo's
  **protocols**, **logs** (`runlogs/`), and **patterns** folders on GitHub in a new
  tab. Links namespace to the current **bench id** when one is set (e.g.
  `protocols/bench02`, `runlogs/bench02`) and update live when the repo/bench change.

## v0.26 — 2026-07-07 · Run-details: fly age / sex / fly number

- Three new controlled-vocabulary dropdowns in Run details — **Fly age**
  (1-2 / 3-4 / 5-6 / 7-14 / 14+ days), **Sex** (M / F), and **Fly number**
  (N/A or 1–100) — each backed by a repo YAML (`configs/metadata/ages.yaml`,
  `sexes.yaml`, `fly_numbers.yaml`) with an ↗ source link, same as experimenter
  and genotype. Extend a list via a PR. Optional (not required for a recorded run).
- All three are written into the run-log `run_metadata` line (`age`, `sex`,
  `fly_number`), so recorded runs carry them for the analysis dashboard.

## v0.25 — 2026-07-07 · Oscilloscope readability pass

- **New 2-minute span** option (10 s / 30 s / 1 min / 2 min / 5 min).
- **Larger labels** (~25%) across the scope — axis ticks, condition labels, and the
  per-row value readouts (now bold) — easier to read from across the rig.
- **Trial-boundary lines are now bright white and thicker** (solid), so trial starts
  stand out clearly.
- **The LED (opto) interval is now a translucent pink box spanning all three traces**,
  drawn *under* the data — replacing the thin band that used to sit below the plot.

## v0.24 — 2026-07-07 · Run-log metadata version was stuck at "v0.5"

`tool_version` in every run-log's `run_metadata` was a hardcoded constant
(`Arena Studio v0.5`) that never got bumped with the footer — so all logs, even at
v0.23, were stamped v0.5. It now derives from the footer at load, so it can't drift
again. (Discovered while diagnosing a bench run whose bridge was an old build; the
metadata mislabel is unrelated to that bridge issue.)

## v0.23 — 2026-07-07 · Safe-mode fixes: GitHub padlock + File-menu Run-logging

- **The GitHub padlock is back in safe mode.** It was hidden, so bench setup looked
  unlocked; it now shows a 🔒 (locked) indicator, sign-in/out + repo/bench stay disabled,
  and clicking the padlock in safe mode explains it's instructor-only instead of unlocking.
  Returning to safe mode from advanced now re-locks GitHub automatically.
- **The Run-logging dropdown works.** Selecting it no longer slams the File menu shut — the
  menu now closes only on a click *outside* it, so its controls (the Run-logging `<select>`,
  checkboxes, inputs) are usable.
- Reminder: **enter advanced mode** by clicking the **🛡 Safe mode** chip (top bar) and
  entering the password (default `reiser`).

## v0.22 — 2026-07-07 · Run view opens on the Scope (≈⅓ screen); smaller Notes

- The Run view now **opens with the oscilloscope** by default, sized to about a third
  of the screen. (A one-time migration flips existing browsers to Scope once; a
  deliberate Log choice is kept, and you can still collapse it.)
- The **Notes** field in Run details is much shorter by default (it was ~⅓-screen tall) —
  still resizable.

## v0.21 — 2026-07-07 · Scope colors: readable, saturated traces

The turning trace (formerly light green) was invisible against the green trial
underlay. Traces are now saturated and distinct — **turning = bright blue,
forward = bright red, heading = bright green** — and the overlays are backed off
to faint underlays (the trial block is a very light green tint; the LED band is a
light pink) so they never wash out the traces.

## v0.20 — 2026-07-07 · Scope velocities: fix FicTrac timestamp units (ns→ms)

Testing the scope against a real recorded run (bench02, 2026-07-06) exposed a
units bug in the behavior stream: FicTrac's col-22 timestamp is the camera's
**nanosecond** hardware clock on our rigs, but the bridge treated it as
milliseconds. That inflated the velocity time-base ~1,000,000×, so **turning /
forward / side / speed collapsed to ≈0** on real data (heading, a position, was
unaffected). The bridge now normalizes col-22 to milliseconds
(`FT_TS_NS_PER_MS`), so `behavior_v1`'s `ft` is genuinely ms and the scope shows
real velocities again (turning up to hundreds of °/s, forward in mm/s). Per-frame
`ft` differencing is unchanged, so variable frame rates are still handled without
any calibration. Fixes the same bug for the offline analysis dashboard, which
shares the contract. (Bridge + `js/kinematics.js` docs; no UI change.)

## v0.19 — 2026-07-07 · Safe mode: view-everything, block-only-the-destructive

Safe mode was a blunt whole-view lockout — Edit and Console were unreachable behind
a password. It's now the guardrail it was meant to be: **every view is reachable; only
destructive actions are blocked.**

- **Edit is read-only** in safe mode (not hidden). Students can open and inspect any
  protocol; the §6 `canMutate` chokepoint turns every edit into a silent no-op, and a
  one-line "viewing read-only" notice explains why.
- **The Console is usable** — connect, query, run test trials, step frames, and drive
  the analog/digital outputs all work. Only the destructive/config ops are greyed and
  refused: pattern add/delete (SD purge/archive, load .pat/.bin, raw-hex send, ISP
  copy), panel + firmware programming (ISP batch, firmware pick/flash), and controller
  settings (panel mode, frame rate, SPI, system reset).
- **Bench setup** (GitHub token / repo / bench-id) stays visible but its unlock padlock
  is hidden, and the session-rig selector stays hard-locked — instructor-only, as before.
- Unlock advanced mode from the **🛡 Safe mode** chip (soft password); the Edit/Console
  tabs are now ordinary view switches.

## v0.18 — 2026-07-07 · Scope fixes: LED overlay on/off + working auto-Y

- **The scope's LED band now reads the BuckPuck driver correctly.** The LED (BuckPuck)
  drive is inverted — full dark is ≈5 V, brighter is a *lower* voltage — so a `ledDrive 0%`
  used to (wrongly) show the LED as on. The overlay now uses the driver's own "LED dark"
  threshold (`LED_OFF_MV`, shared from the runner) to tell on from off, so an LED turned
  off mid-run correctly closes the red band.
- **The scope's `auto-Y` button now does something.** With auto-Y on (default) each trace
  auto-scales to its data; turning it off **freezes** the current Y range so the trace stops
  rescaling as new data streams in. (Previously the button toggled but had no effect.)

## v0.17 — 2026-07-07 · Run-logging level is a File-menu setting

- **Pick the FicTrac frame-logging level from File ▾ → Run logging** — `behavior_v1`
  (compact, the default) or `full` (the whole 25-column record, for a debug/archival run).
  It's a **runtime/session setting** (remembered on the browser), not something baked into
  each protocol, and it sits with the other data-pipeline settings (next to "Archive SD
  patterns after each run"). Advanced-only — hidden in safe mode, so students always get the
  compact default.
- **The Console keeps its manual `log` toggle** for ad-hoc use — when you're just trying
  things out without a protocol, flip it on to capture data. The Console shows the *level*
  read-only next to it (change it in File ▾).
- **A recorded experiment run is deterministic:** it asserts the File-menu level + logging-on
  at run start, overriding whatever the Console toggle was doing.
- (Replaces the interim v0.16 approach of a per-protocol `log_level` plugin field — logging
  verbosity is a capture decision, not part of the experiment definition.)

## v0.16 — 2026-07-07 · Full-width scope + behavior_v1 logging is the runner default

- **The oscilloscope now spans the full width of the Run view** — edge to edge, matching
  the metadata column's right edge — instead of only the left column. The Log shares the
  same wider dock. (The dock moved to a full-width row below the two columns; it's still
  drag-resizable.)
- **Recorded runs log the compact `behavior_v1` frame by default.** The web runner now
  *asserts* that level to the bridge when it starts logging, so every run is captured as the
  compact `[ms, fc, idx, ft, x, y, hd]` row regardless of how `pixi run bridge` was launched
  — the same data the scope and analysis dashboard use.
- (The logging level was briefly a per-protocol plugin field here; v0.17 moved it to a
  File-menu runtime setting — see above.)

## v0.15 — 2026-07-07 · Live oscilloscope (watch the fly's behavior during a run)

- **The Run-view dock now offers a live oscilloscope.** A `Log | Scope | —` switch in
  the dock header flips the bottom pane between the run log and a scrolling, 3-channel
  scope: **turning rate** (°/s), **forward velocity** (mm/s) and **heading** (°),
  built up in real time from the FicTrac bridge. It replaces squinting at numbers
  flying by in the log during closed loop. Read-only, so it's fully available to
  students in safe mode.
- **Overlays line up with the traces:** condition boundaries (dashed lines + labels),
  the visual-stimulus interval (green band), and the LED/opto interval (red band under
  the traces) — all on the shared time axis.
- **Controls:** smoothing window (default 0.25 s), time span (10 s / 30 s / 1 min /
  5 min), fly-on-ball diameter (defaults from the rig's `ball_diameter_mm`, else 9 mm),
  auto-Y, and clear. Heading is fixed to ±180°; the velocity rows auto-scale.
- **Same numbers the analysis dashboard will plot.** The live scope and the offline
  dashboard share one derivation module (`js/kinematics.js`) and one compact data
  contract (`behavior_v1` = `[ms, fc, idx, ft, x, y, hd]`), so what you watch live is
  what you'll analyze later — same channels, units, and sign conventions. Forward
  velocity is computed by projecting the ball's motion onto heading; timing uses the
  FicTrac frame timestamp (robust to dropped frames).
- **Bridge:** `pixi run bridge` now forwards those behavioral fields to the browser
  and logs the compact `behavior_v1` row by default (the full 25-column record stays
  available via `--log-frames`). Restart the bridge from the current version to get
  the scope data.

## v0.14 — 2026-07-07 · Safe mode (student-friendly default; advanced behind a password)

- **The Studio now opens in a locked-down "safe mode" by default.** A plain load shows a
  **🛡 Safe mode** chip and keeps only the student-safe surfaces reachable: **▶ Run** and
  **▶ Test** the loaded protocol, enter run metadata, **Open a protocol to run it
  (read-only, from any source — local file / library / course repo)**, and connect/disconnect
  the arena. Editing, the Console (patterns/panels/ISP/SD/raw hex), the session-rig selector,
  and all GitHub save/setup are hidden or locked — so a student can't wander into a surface
  that could disrupt the rig.
- **Advanced (the full Studio) is one click + a password away.** Click the 🛡 chip (or a
  locked ✎ Edit / ⛭ Console tab) and enter the instructor password to unlock everything; the
  unlock is **remembered on that browser** so the instructor's machine stays in advanced mode
  across reloads. A **🔓 Advanced · lock** chip returns to safe mode. The default password is
  `reiser`; an instructor can set a per-bench one by storing `studio_advanced_pw` in the
  browser. This is a **guardrail, not security** (it's all client-side) — it just keeps
  students on the rails.
- **Link into advanced mode with `?advanced=1`** (still password-gated). The flag is kept in
  the URL only when you arrived with it; a remembered-unlocked browser keeps a clean URL.
- **Run-lock is now standard for everyone:** while a run is active, the ✎ Edit / ⛭ Console
  tabs are disabled, so a stray view switch can't perturb a running experiment. Press **STOP**
  first.

## v0.12 — 2026-07-07 · Pattern-set redundancy (archive the SD card after a run)

- **After a completed recorded run, the patterns actually on the SD card are snapshotted to
  the course repo** for safekeeping (requested by Frank). The Studio pulls the whole card
  (GET_SD_ARCHIVE) and commits it to `pattern-sets/<content-hash>/patterns.zip`, so a
  student's on-card renames or edits are captured even though the repo→SD half of the
  registry can't see them. Deduped by **content hash** — identical card contents are stored
  exactly once. It's best-effort and needs the arena connected + a firmware build with the
  SD-archive command. **Known issue (bench, 2026-07-07):** on a large (~1.7 MB) card the
  `GET_SD_ARCHIVE` bulk download aborts with a serial "Break received" and drops the arena
  connection — under investigation (see `docs/development/bench-testing-2026-07-08.md`). So the
  auto-archive is **OFF by default**; opt in via File ▾ → "Archive SD patterns to repo after
  each run" (an advanced course-pipeline checkbox) once the transfer is fixed.

## v0.11 — 2026-07-07 · Run log: paired two-color TX/RX lines

- **The run log pairs each command with its reply on one line, in two colors.** Data sent
  to the controller (TX, ›) is cyan and the reply coming back (RX, ‹) is green, shown
  together on a single line — more compact and the direction of flow is obvious at a glance.
  A command with no reply stays on its own line, and non-transport lines (bridge, errors,
  run events) are unchanged. (Closed-loop FicTrac frames don't flood this log — they go to
  the bridge's data file; the live oscilloscope view, planned separately, is where you'll
  watch that stream.)

## v0.10 — 2026-07-07 · BuckPuck LED-drive command (author LED brightness in %)

- **New `LED drive (% intensity)` protocol command.** Instead of programming the LED with a
  raw analog-output voltage, a condition can drive an LED (via a BuckPuck current driver on
  the "Analog Out (0-5V)" BNC) as a **percentage of full brightness** (0 = off, 100 = max,
  0.1% steps) — far easier for students to calibrate. The runner maps % to the control
  voltage using the BuckPuck datasheet transfer curve (so % ≈ % of light output) and sends
  SET_AO_VOLTAGE under the hood; 0% parks safely past the driver's shutoff. It's a G6-only
  controller command (like Set Analog/Digital Out) and appears in the Commands and Table
  editors with a Brightness (%) field. The datasheet curve is approximate — a measured
  per-rig calibration can refine it later.

## v0.9 — 2026-07-06 · Closed-loop frame-count fix (correct FicTrac modulus)

- **Fixed: closed-loop (FicTrac) runs used the wrong frame modulus.** The bridge needs the
  pattern's *true* frame count as the index modulus (e.g. 200 for a 200-frame pattern), but
  the Console thumbnail renderer was overwriting the pattern's stored frame count with the
  number of *preview thumbnails* it sampled (≤10). A run could therefore push `frames=10` to
  the bridge for a 200-frame pattern, wrapping the closed-loop heading→frame mapping every 10
  frames instead of 200 — silently corrupting the visual feedback. The preview now keeps the
  true parsed frame count. Reported from a bench run whose log showed
  `{"type":"config","gain":1.8,"frames":10}` for `frame2_h_ccw_200f`. (The standalone
  `experiment_designer_v3.html` had the same class of bug via a different field — its
  closed-loop frame resolver read a nonexistent `it.frames` and always got null — fixed too,
  v0.41.)

## v0.8 — 2026-07-06 · Constrained run metadata + run log collapsed by default

- **Experimenter and genotype are now controlled pick-lists**, not free-text fields. Both
  are `<select>` dropdowns fed from the controlled vocabulary (the course `roster.yaml` /
  `genotypes.yaml`, or the lab `configs/metadata/*.yaml` when no course repo is set). No
  free text means no typos leak into the recorded run data, so runs merge cleanly later. A
  genotype that isn't on the list is pre-registered by adding it to `genotypes.yaml` (the
  "↗ source" link). This also fixes the bench report that a picked value got **stuck and
  couldn't be changed** — the old `<datalist>` inputs could wedge Chrome's native
  autocomplete when the list rebuilt on connect; a `<select>` is always re-selectable, and
  the vocabulary is now cached so a reconnect no longer churns the options. (The Edit view's
  protocol *author* field is unchanged — it stays free text with roster suggestions.)
- **The run log starts collapsed** so a first look isn't a wall of transport hex. One click
  on the ▸ chevron opens it, and that choice is remembered per browser.

## v0.7 — 2026-07-05 · Edit toolbar + Settings diet (wireframe v6 issues 6/7/8)

- **Edit toolbar** is now just: Designer | YAML tabs · ● edited · ↶ ↷ · Settings ▾.
  Everything else moved into **File ▾**: Open demo… (picker over the 13 bundled demos),
  Save copy (download)… (was Export YAML), Copy conditions from another protocol… (was
  Import from YAML…), Reset protocol…. **Save = Ctrl+S / Cmd+S or File ▾ → Save** (the
  toolbar 💾 was removed); the toolbar "Import YAML" button was dropped as redundant with
  File ▾ → Open local file… (which also carries provenance + lands in the editor).
  Build pattern set… moved into Settings; Quick Start moved to the ? Help card.
- **Settings drawer, repo-connected**: three small sections — Experiment (name ·
  experimenter with the course-roster suggestions · date, auto-set on first save) · Rig
  (read-only "uses bench rig …" with a ≠ bench warning when the protocol differs, the
  arena line, and "rig provides" plugin chips) · Pattern set (Build pattern set… + the
  colocated-folder hint). Everything else — built-in rig dropdown, rig path + Browse…,
  pattern_library, an editable date, and the full plugin editor — lives under
  **Advanced…**, which auto-opens when the Studio is not repo-connected
  (standalone / local-MATLAB use).
- **New protocols pre-fill from the session rig**: File ▾ → New seeds `rig:` with the
  bench rig's path, declares the rig's enabled plugins, and stamps `date_created` with
  today. Opened protocols are never rewritten (the top-bar mismatch chip still owns
  disagreement); an empty `date_created` is stamped on first save.
- **Top bar slimmed**: the arena/firmware device line moved onto the status-dot hover;
  the ⚡ Plugins chip is gone (declared plugins → Settings; run-time skipped/executed
  lines were always in the run log); the "N cond · M blk" summary moved onto the Run
  view's sequence card (and no longer disappears on narrow windows).
- **? Help mode covers the editor**: hover tips on the toolbar, all three zones,
  Variables, the YAML tab, the Settings sections, and the relocated File ▾ items.
- Footer link now points at the **GitHub repo** (this release-notes file lives there
  under docs/development/). The Pattern Designer lost its orange top banner — it has
  the same one-line version/date/GitHub footer as the other tools now.
- **Save as… + repo overwrite guard**: File ▾ → *Save as…* saves under a new filename, and
  **any course-repo save that would overwrite an existing file now confirms first — even
  the file you opened.** A plain Save over an existing protocol stops and makes you choose
  (Overwrite it / pick another name / Cancel); only a brand-new filename saves without a
  prompt. No more silent clobbering of a repo protocol. *Save as…* names its destination
  (course repo / Pull Request / local file) in both the menu label and the prompt, and its
  filename defaults to the protocol's own name (`experiment_info.name`).
- **Build pattern set… knows the course repo** (#150): a "Course repo" source lists the
  shared `patterns/` library and this protocol's `_patterns/` folder; **Add referenced**
  seeds the set from the protocol's own pattern names (unresolved names reported loudly);
  **Commit set → repo** direct-commits the set into `protocols/<bench>/<name>_patterns/`
  with the Promote-style guard (identical files skipped, a different file under an
  existing name refused) and refreshes the W badges live. This is the one-click
  library → colocation path.
- **Studio ⇄ Designer are first-class neighbors**: an always-visible
  "Pattern Designer ↗" in the Studio's top bar and "Arena Studio ↗" in the Designer's
  header. The links reuse each other's tab — clicking focuses the existing tab instead
  of opening duplicates, so the Studio keeps its arena connection and the Designer
  keeps unsaved work; only a first click opens a tab (handing over arena + repo).
  The ⚙ gear menu is gone — replaced by an "Other tools" link on both pages (one
  reused index tab); its glyph moved onto the Editor's "⚙ Settings ▾" button.
- **Run confirms on a bench ≠ protocol rig mismatch** (2026-07-05): ▶ Run experiment and
  ▶ Test experiment now pop a one-time confirm when the session (bench) rig name differs from
  the loaded protocol's `rig:` — the bench geometry still wins and the protocol document is
  unchanged, but you acknowledge before driving the arena with the whole sequence. It does
  **not** hard-block (a protocol authored on a sibling bench with the same arena still runs),
  and single-condition ▶ Test is unaffected. The top-bar mismatch chip already surfaced this
  passively; this makes a full run an explicit choice. Keys on the rig *name* (cheap); a
  geometry-aware version would need to resolve the protocol's rig YAML.
- **Cross-tool links moved to the left** (2026-07-06): "Pattern Designer ↗" and "Other tools"
  now sit together on the left of the top bar (right after the brand) in all three views —
  previously "Pattern Designer ↗" was mid-bar and "Other tools" was at the far right.
- **Runner: active step stays visible + resizable run log** (2026-07-06): during a run the
  highlighted step now auto-scrolls into view (it used to drop below the fold on long
  sequences), and the Run-view log gained a drag divider that snaps to a few heights — the
  same behavior as the Console log.
- **Console log "hide" collapses to the bottom** (2026-07-06): the ▾ hide-log control now lets
  the panels expand and drops the "▴ show log" strip to the bottom of the window, instead of
  leaving a blanked drawer where the log used to be.

## v0.6 — 2026-07-04 · Console de-clutter (tool rail)

- **Console re-laid-out for bench use** (wireframe v6.2 made real): a left rail of 7 tool
  buttons — Patterns · Arena Trial · Step frames · Test display · I/O · Panel firmware ·
  FicTrac — opens compact one-row panels in the stage (several at once, each with ✕).
  Default layout opens everything except I/O and Panel firmware and fits a 1280×800 laptop.
- **Patterns panel = device memory + picker merged.** The SD (or built-in library) listing IS
  the picker: click a row to select (green highlight + ▸), with a large preview and the
  pattern-info line on the right. Toolbar: Refresh · ↻ info · Add ▾ · Download ZIP · Purge….
  The separate name dropdown and raw pat-idx box are gone; Debug ▾ raw-hex still covers
  arbitrary bytes.
  - Fix over the first slice: connected SD rows list raw filenames (`001_all_on.pat`) while
    the picker keys logical names (`all_on`) — row clicks now normalize through
    `sdLogicalName`, so picking works on real hardware, and the auto-picked row is
    highlighted after every SD refresh.
- **Arena Trial** — the one trial-params box (Modes 2/3/4 all send TRIAL_PARAMS); the mode
  picker dims fields that don't apply (rate = mode 2, gain = mode 4, start frame = 3/4;
  auto-stop works in any mode). ▶ Start / ■ Stop right-aligned. **Step frames** keeps the
  Mode-3 stepping workflow ("Load (mode 3)" → "Load pattern").
- **Bench strip + always-visible log**: Controller ▾ / Debug ▾ / All on / All off / ■ STOP on
  one strip; the timestamped bench log is pinned below the panels, fills the remaining
  height, and has a drag divider that snaps (~30/46/62/80%); collapsible only on demand.
  Raw-hex moved into Debug ▾.
- **? Help mode** (top-bar ?): hover any control for a plain-language explanation, plus a
  dismissible "first steps" card per view. Written for end users — no opcodes or internals
  (those stay on the regular engineer hovers when Help is off).
- **Opening a protocol lands in the Editor** (inspect before running); shared `?p=`/`?repo=`
  links still open in Run. File ▾ labels standardized: Open local file… / Open from Library… /
  Open from Repo….
- **W/C pattern badges fixed for repo protocols**: a condition now badges W when its pattern
  resolves on the SD card, in the pattern library, or in the opened protocol's colocated
  `_patterns/` folder (previously only a hand-loaded Pattern Set counted, so repo protocols
  showed C everywhere).
- **"Commit directly to default branch" stays visibly green when the kiosk lock disables it**
  (custom-drawn checkbox — the native disabled checkbox was nearly invisible).
- **"Patterns ↗" top-bar link** opens the Pattern Designer in a new tab with this session's
  arena + repo handed over (`?arena=` + `?repo=`); the GitHub sign-in carries over via
  same-origin storage.
- **Footer changelog** replaced by this document (one-line footer).

First bench-review fixes (2026-07-05):

- **Bench log never squeezes the panels**: the log scrolls inside whatever space is
  below the panels (flex-basis 0); only the drag divider changes the split.
- **GitHub repo defaults to the course repo** (`reiserlab/cshl-2026-course`) on a
  never-configured bench — sign-in is all a fresh bench needs. An explicit clear of
  the field sticks (falls back to PR-saves on reiserlab/webDisplayTools).
- **Pattern Designer "Save to Repo → shared library" fixed**: `patterns/` added to
  the GitHub path allowlist (it refused the new destination).
- **Panel-number overlays are row-major for G6** in all three places that draw them —
  the Pattern Designer's 2D grid, its 3D view, and the standalone Arena 3D View —
  matching the arena's own Panel map figure (bench-confirmed): 1–10 along the bottom
  panel row, 11–20 across the top.
- **Console Add ▾ → From course repo… now offers the shared pattern library** as its
  leading source (patterns/, where the Pattern Designer saves) alongside the protocol
  sets — pick one pattern or upload the whole folder. Bare directory listings
  (`patterns`, `protocols`) are now readable through the token guard.

## v0.5 — 2026-07-04 · course data pipeline

Course data pipeline: repo/bench-id settings (visible-but-locked in all views, GitHub
sign-in/out) + direct commit (protocols/<bench-id>/ + runlogs/<bench-id>/), universal bridge
run-logging (gated recorded runs, run_metadata line, auto-commit of the exported JSONL),
course roster.yaml + genotypes.yaml + dynamic source links (load on sign-in, no arena
needed), MAC cross-check chip, missing-pattern preflight (block) + name-mismatch warning, SD
pattern names matched by logical name (NNN_ index prefix + .pat tolerated, so one card holds
several protocols' sets), Console SD Upload ▾ (single pattern or whole set — from local
file/folder, library, or course repo, picked by protocol; uploaded bytes feed picker
previews, so "Load set…" is retired; per-file confirm log + settle pause + 1 retry for
reliability), manual "⇪ Push log" to re-commit a run log the auto-commit skipped/failed
(with a screen-greying upload modal that holds the exact error on failure; export timeout
now names a stale bridge build), io_ext caps resolved before the rig-I/O apply (no
first-connect race) + role options re-gate on GET_CONTROLLER_INFO + "Apply I/O roles" honors
session overrides, File ▾ in all views (Open pickers everywhere; write/settings Edit-only),
Console Debug ▾ + Controller ▾ advanced (panel mode / rig I/O) locked by default, Run view
has a FicTrac bridge strip (connect + live counts mirrored from the Console, one shared
connection; closed-loop indicator pulses green while active; gain/config stay in Console), a
live elapsed/estimated-total run timer under the step counter, and hides the per-condition
"▶ Test" buttons during a run, Run-view log is capped at 40vh (bottom-anchored, never
squeezes the launch card + sequence; sequence takes the flexible middle) and Notes defaults
roomy (~38vh, meta-panel scrolls), Open from library/course repo pickers, promote-to-shared
with hash guard, ?repo= links.

## v0.4 and earlier

- **v0.4** — session rig (top bar, locked) + mismatch chip + `?rig=` + rig `io:` power-on
  defaults incl. roles via SET_DIO_ROLE/SET_AO_MODE on io_ext firmware, capability-gated
  (#135; I/O names match the board silkscreen — Digital IO 1/2, ports 1-based) · negative
  frame_rate = Mode-2 reverse (int16, fw #4).
- **v0.3** — URL state read/write (#107) · Edit 💾 Save.
- **v0.2** — full three-zone Edit (embedded v3 designer + YAML tab, §6 canMutate chokepoint).
- **v0.1** — Run + unified run-log + metadata · full Console (bench).
