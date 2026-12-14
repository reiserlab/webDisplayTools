# Arena Studio rules — full text of the long entries

The project `CLAUDE.md` keeps a short rule for each of these topics. This file holds the full text
that was in `CLAUDE.md` until 2026-12-13, unchanged, for the reasons and the history behind each rule.
When a rule changes, update `CLAUDE.md` first and this file second.

## Controller-fault lifecycle

- **Controller-fault lifecycle (fw #50, v0.76) — THE fail-closed rule:** a Mode-3 controller
  wedge is detected in `js/fictrac-bridge-client.js` (`_recordApply`: ≥ `faultThreshold` (3) failed
  applies in the last `faultWindow` (10) — NOT "3 consecutive", a late same-opcode reply can satisfy
  the next request) → latched `fault` event, apply forced OFF → `ArenaSession` calls
  `runner.fault(reason, detail)` (wakes the wait, `summary.fault`, `summary.stopAcked`) → the
  run's outcome is `CONTROLLER_FAULT` (`run-log.js` `deriveOutcome`, adapter) and it **auto-commits**
  (only `ABORTED_BY_USER`/`DISCONNECTED` skip). A timed-out protocol command (`isTimeoutError`) is
  labelled the same. After the run unwinds, `runSteps` (module block) calls
  `Studio.handleControllerFault(summary)` → `js/studio-postmortem.js` (`createPostmortem().run`):
  quiet ≥ 1 s + `session.flushRx()` → confirm 0xC2 (2 s) → probe window (5 s timeouts; typed
  `probe` rows with decoded + raw hex, because `["a",…]` rows carry no payload) → policy `halt` |
  `reset-continue` (0x01 → `session.reconnect()` via `ArenaLink.reconnect()`/`getPorts()`, VID/PID
  match, ambiguity refused → MAC verified → post-reset probe). Runner sends go through
  `session.send` (a link facade) so trialParams/STOP are logged. New wire commands used by probes
  MUST be exported + golden-tested (`GET_HEALTH` 0xCA decodes 55 B + optional 11 B slowest-op tail;
  `GET_FRAME_POSITION` 0x72). **Soak driver** (`Studio.startSoak`, Protocol ▾ → Soak…, `?soak=1`,
  advanced-only) loops `Studio.runOnce(false)` (the no-dialog half of `beginRun`), refuses without
  a `behavior_v2` ack or without bridge frames, halts on the first fault by default, never
  auto-commits. Analyzer: `scripts/wedge-scan.py` (+ `tests/test-wedge-scan.py`, standalone
  harness, no pytest). Design + campaign spec: `docs/development/mode3-wedge-soak-plan.md`.
  **Firmware build identity (permanent):** `GET_FIRMWARE_VERSION` 0xCB (`encodeGetFirmwareVersion` /
  `decodeFirmwareVersion` → `label` "sha[*] RxC date branch") is read by `Studio.refreshFirmwareVersion()`
  on every link-up (Connect button AND the `identityOnConnect` state hook that covers gesture-free
  `session.reconnect()`), stored as `Studio.firmware` → `run_metadata.firmware`. **Gate it on the
  `health` capability bit**: this firmware answers an unknown opcode with `CE_UNKNOWN_CMD` and an
  error GLYPH on the arena, so never send 0xCB (or 0xCA) blind. Firmware `main` is compiled for a
  **4×10** arena (`panel_count_per_frame_row = 4`); the CSHL 2×10 controllers run `arena-2x10-local` —
  a build from `main` rejects every 2×10 pattern (`TRIAL_PARAMS: load failed`, CE_ARENA_MISMATCH).
  **Telemetry ring (T4):** `js/arena-telemetry.js` decodes 0xA9 blocks (18 B header + records) and
  runs the ack-cursor drainer; `Studio.initTelemetry()` starts the 10 Hz poller on link-up (gated on
  GET_FIRMWARE_VERSION `flags` bit 2 — NOT on `health` — then a SET_TELEMETRY 0xA8 ack; Debug ▾
  toggle `studio_telemetry`); rows go to the bridge as `{type:'rows'}` (bridge ≥ 3.1
  `write_rows`, verbatim `["cc"|"cf"|"cs", …]`). The record schema lives in ONE place — the header
  comment of `js/arena-telemetry.js` — mirror any firmware change there + in `wedge-scan.py`
  (`CTL_TAGS`/`CTL_STATE_KINDS`). Never drain while the post-mortem owns the link (its `canPoll`).

## Closed-loop bias

- **Closed-loop bias (LAB-185):** a disturbance waveform added to the FicTrac
  closed loop so the display moves even when the fly is still. Authored
  per-condition on the `fictrac` plugin's `startClosedLoop`
  (`bias_type`/`bias_amplitude`/`bias_frequency`) — deliberately NOT in the
  plugin's `configFields` and NOT a Console input, so there is one source of
  truth. The MATH lives in the bridge (`bias_angle_deg` in
  `fictrac-bridge/bridge.py`, pure + Python-tested); the runner only validates
  (`normalizeBias` → `{bias, warning}`) and pushes it as bridge config. GOTCHAS:
  (1) the `none|constant|sine|square` vocabulary is declared in THREE places —
  bridge `BIAS_TYPES`, runner `BIAS_TYPES`, registry `bias_type.options` — and a
  registry test pins them equal; (2) `stopClosedLoop` MUST push
  `bias:{type:'none'}` or the waveform keeps accumulating into the frame index
  through later trials — and because a mid-trial STOP never REACHES it, the loop
  is torn down twice over: `_disarmClosedLoop()` (setApply(false) + bias none — ONE
  helper, shared with the fw #50 fail-closed work) is called from ALL teardown paths
  (sequence start, `runSequence` finally, `stop()`, `_clear()`/`abort()`, symmetric
  with `_clearLedActivator()`) and `startClosedLoop` ALWAYS carries an explicit bias
  so an epoch can never inherit a stale one. Call `_disarmClosedLoop()` from any NEW
  teardown path;
  (3) `bias` is the one OBJECT-valued key in
  `FicTracBridgeClient.setConfig`, whose scalar keys gate on `Number.isFinite`;
  (4a) every epoch also TARES THE HEADING (`hd0`, latched on the epoch's first frame,
  logged as `heading_tare`) — FicTrac heading is absolute, so without it an epoch
  opened by jumping the display up to 340° away (bench03, real flies). Since bridge 3.3
  the turn since the tare is UNWRAPPED (Σ wrap180(Δhd) per frame, never wrapped itself) and
  the mapping is `round((coupling·Δh + offset + b)/deg_per_frame) mod n` — `coupling`
  dimensionless (1 = 1:1, 0 = bias-only replay, negative = reversed; the bias is OUTSIDE
  it), `deg_per_frame` the PATTERN pitch from the rig (`Studio.rigDegPerFrame()` =
  360/(num_cols×pixels_per_panel); NOT 360/frame_count). The pre-3.3 `gain` (deg/frame on a
  WRAPPED heading) jumped the display (k−1)·360° once per revolution for any value but
  ±1.8 — it is RETIRED with a SOFT edge: `gain: ±1.8` (= coupling ±1, 37 course protocols on
  ship day) runs with a deprecation warning (runner: legacy param → `coupling` ±1 + `warning`;
  Studio `refuseRetiredGain`: plugin-config ±1.8 → `Studio._legacyDefaultCoupling` →
  `runSequence({defaultCoupling})`), any other value is refused (runner error step / run banner). The
  runner pushes `{coupling, deg_per_frame, epoch:true, bias, frames}` per startClosedLoop;
  `epoch` re-tares (bias presence still does too). Armed by epochs ONLY, not at bridge
  startup. Offline analysis MUST apply `heading_tare` (+ `reason`, `ft_reset` on a FicTrac
  restart) or every index is off by round(hd0/deg_per_frame); `closed-loop-report.py`
  picks the 3.3 vs ≤3.2 formula from whether the config echo carries `coupling`;
  (4) never widen `BEHAVIOR_V1_COLS` to log it — the per-frame `bias` on the
  WebSocket is display-only, and offline reconstruction uses the `bias_config`
  log event, which `js/runlog-replay.js` surfaces as a status event
  (`status.phase === 'bias_config'`, spec on `status.bias`) so `buildTimeline`
  and every `status.phase === '…'` consumer keep working untouched;
  (5) **the FRAME MODULUS must reach the bridge.** It wraps every index with
  `% n_frames`, and firmware REJECTS `index >= frame_count_` with
  `showError(CE_BAD_PARAM)`. Bench 2026-08-12 (Isabel): a 20-frame grating ran
  against the bridge's `--frames` default of 200 (the runner pushed none) → 91% of
  0x70s rejected, a flickering error glyph with the pattern flashing through, and a
  Console left unresponsive until a power cycle (single-slot `resp_buf_` overrun →
  request↔response desync). The 200-frame validation pattern had hidden this by
  matching the default. `ArenaRunner._resolveFrameModulus()` now resolves it: the
  `resolvePatternFrames` hook (Studio-side, only knows patterns whose Console
  thumbnail rendered — `onSdListing` sets `preview: null`), else **GET_PATTERN_INFO
  (0x88)** on the controller (cached per pattern per run), else the step FAILS
  rather than starting the loop on a guess. `FicTracBridgeClient` also defaults
  `clampFrame` to wrap on the last pushed count. Resolve the modulus this way from
  any NEW closed-loop entry point. A short pattern is legitimate — a 20-px grating
  needs 20 frames and the modulus tiles it; the pitch stays 360/azimuth_pixels.
  Full spec: `docs/development/closed-loop-bias.md`.

## Closed-loop start position

- **Closed-loop start position = the trialParams `frame_index` (v0.91) + epoch gate (bridge 3.4):**
  since the 3.3 tare every epoch would open on `round(offset / pitch)` = frame 0, so the runner records
  each trialParams' wire `init_pos` (`acc.fictracInitPos`) and pushes it as the bridge config
  `start_frame` (mod the resolved frame count) with every `startClosedLoop`; the bridge sets
  `offset = start × pitch` — one-shot in the client, never stored. ONE field in YAML: the protocol
  `params.start_frame` (v0.89) is deprecated (accepted; wins with a warning when it differs from
  `frame_index`). Bridge < 3.4 ignores the key → one warning per run (`supportsStartFrame()`). The
  bridge stamps frames with `epoch` (+1 per tare) and the client withholds pre-tare frames after an
  epoch request (`stats.stale`). Any NEW closed-loop entry point must send the start frame the same
  way. Why, evidence, alternatives: `docs/development/closed-loop-start-frame.md`.

## Run-log replay

- **Run-log replay (v0.88) — `js/studio-replay.js`** (pure core, dual-export, Node-tested in
  `tests/test-studio-replay.js`; `install()` is the Run-view controller, called from the classic
  "(2c) RUN-LOG REPLAY" glue script — classic on purpose, it owns the interlock). Rules:
  (1) `enterShell` latches `session.setOutputInhibited` + `inert` BEFORE any file is read, and
  refuses while a run or FicTrac apply is active — never add a replay entry point that skips it;
  `stop()`/pagehide release it. (2) ONE projection (`applyStatus`/`applyItem`) serves playback AND
  seek-priming (`primeProjection`) — put replay semantics there, never in the UI loop; the display
  changes only on display commands (an ITI that only waits HOLDS the previous pattern, as the
  controller does). (3) Protocol lookup matches `run_metadata.protocol_sha256`, which is the sha of
  the DESIGNER SERIALIZATION (`exp._doc.toString()`), not the raw bytes — compare both
  (`Studio.protocolDocSha` = same parser); order: open doc → repo `protocols/<rig_id>|<log
  bench>|shared|<every dir>/` → site `protocols/index.json` → the file's git history
  (`GH.reqListCommits`) → HEAD-with-warning → log-only. (4) Signed-out reads of public repos go
  through `GH.rawUrl` (raw.githubusercontent.com — CORS `*`, outside the 60/h anonymous API quota);
  directory listings + commit lists still use the API. (5) URL: an active repo-backed replay owns
  the link — `encodeApp({replayRepo, replayPath})` → `?repo=&replay=` with NO `p`; `initFromUrl`
  calls `Studio.replay.openFromUrl` un-awaited (its sync prefix records the pending link so the
  canonical write keeps it) and lands PAUSED (no gesture → the first ▶ Play opens the 3D popup).
  (6) The 3D popup is sized/placed by the pure `viewerPlacement()` (beside the Studio window →
  over the greyed-out Run-details column → screen corner; outer metrics sanitized), and the viewer
  has a compact `@media (max-width: 680px), (max-height: 500px)` layout for that small window.
  (6a) The ball's orientation is integrated IN THE CORE per FicTrac sample (`ballDelta`/`ballStep`,
  kinematics.js conventions; +Δh about +Y, −fwd about +Z, +side about +X in the viewer's frame —
  fly faces −X; `BALL_SIGNS` is the one knob if a rig is mirrored) and sent as `state.ball`
  (quaternion, validated by `normalizeReplayState`) — seek-priming integrates the same path, so
  never integrate it in the viewer. The markings are drawn in the ball material's shader
  (`applyFicTracSpots`: discs + convex polygons from a fixed seed), not a texture.
  (6c) The fly WALKS (v0.90) from **`js/fly-gait.js`** (pure, dual-export, classic `<script>`
  loaded before studio-replay.js in the Studio AND before the module in
  `arena_replay_viewer.html`; both sides tolerate it missing → the fly just stands). The 2-D
  drive is (forward mm/s, yaw rad/s), a 100 ms sliding average of the SAME `ballDelta` the ball
  integrates; `stepGait` runs in `applyItem` beside `ballStep` and integrates the tripod phase
  in LOG time (so seek == walk and 4× plays 4× faster), and `state.gait` = `gaitState()`
  (validated by `normalizeGait`). The viewer only poses: `footPosition` puts stance feet on the
  ball moving with ω × r (no slip — per-leg stride = surface velocity × stance time, which
  yields NeuroMechFly v2's left/right drive regimes), knees by two-bone IK (`poseFlyLegs`).
  Keep gait semantics in fly-gait.js; tune the cadence law there (`gaitDrive`).
  (6b) The tick uses rAF, and a timer while `document.hidden` (a minimized Studio would otherwise
  freeze the 3D window). (7) Alt keeps its own reference replay; `install()` refuses on
  `html.arena-alt`. **3D viewer** (`js/arena-replay-viewer.js`): the ball, its Ø12 mm holder and
  the cartoon fly (drawn at `FLY_DISPLAY_SCALE` = 2× life size; `buildFly` solves the legs against
  the ball radius in model units so the feet stay on the ball at any scale) and the tether
  (steel pin in the fly model, so it scales with the fly; real-size brass rod leaning back out of
  the arena's open top) are one depth domain on top of the cutaway — the ball's `onBeforeRender` sets
  the depth mask then clears depth (three's `clear()` does not force the mask on). The popup's
  entry `?v=` token must equal the ThreeViewer import token (tests pin it) — bump them together.
