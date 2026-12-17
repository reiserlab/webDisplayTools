# Claude Code Guidelines for webDisplayTools

## Project Skills

Claude discovers project-skill wrappers under `.claude/skills/`. The maintained, cross-model
skill bodies live under `.agents/skills/` and are also used directly by Codex:

- `g6-orientation` — repository map and G6 system conventions.
- `protocol-yaml` — v3 protocol authoring and validation.
- `g6-pattern-maker` — reproducible G6 pattern generation and comparison.
- `g6-release` — shipping web-tool changes through the Production and Next tiers.

Follow the wrapper into the canonical skill before working. Do not duplicate substantive skill
instructions in `CLAUDE.md` or inside the wrappers. See
`docs/development/project-skills.md` for the cross-model organization and validation contract.

## Scope of This File

**CLAUDE.md** is for **how to work with the code** — architecture, patterns, gotchas, testing procedures, and coding conventions. It should NOT contain roadmap items, feature wishlists, or project planning.

Roadmap and planning content belongs in:
- **`docs/development/ROADMAP.md`** — roadmap, milestones, changelog, and open items

**Review needed (future session):** Audit existing CLAUDE.md sections for roadmap content that has leaked in (e.g., "Future Improvements" lists, "Testing Required (Next Session)" checklists). Move planning items to the roadmap file and keep CLAUDE.md focused on technical reference.

## Versioning

Use simple two-digit versions for all web tools (e.g., `v1`, `v2`, `v6`). No semantic versioning (1.0.0) needed.

Format in footer: `Tool Name vX | YYYY-MM-DD HH:MM ET · GitHub` — ONLY the tool name/version, an ET timestamp, and a GitHub repo link. NEVER put a changelog, release-notes summary, or "what changed" keywords in the footer (that content lives only in the release-notes file).

Example: `Arena Editor v2 | 2026-01-16 14:30 ET · GitHub`

**Versions and ET timestamps are bumped at RELEASE time, never in a feature PR** (since
2026-09-28 — see "Release tiers" below). The release commit built by `pixi run candidate`
bumps each touched tool's footer (`vX` last component + 1) with the ET stamp and folds the
PRs' release notes in. A feature PR leaves the footer version/timestamp, the top of every
release-notes file, and the footer tests alone.

**Timestamps are computed by the tooling** (`scripts/tiers/tierlib.py`, Python `zoneinfo` with a
built-in US-DST fallback — correct on Windows too). If you ever need one by hand: on macOS/Linux
`TZ='America/New_York' date "+%Y-%m-%d %H:%M ET"`; **on Windows do NOT use that** — Git Bash has no
tzdata, so it silently prints UTC labelled "ET" (this stamped #190's footer four hours off). Never
guess or make up timestamps.

## Release tiers — Production + Next (THE shipping rule)

Authority: **`docs/development/release-process.md`** (+ `.agents/skills/g6-release/SKILL.md`).
- **Production** = the root URLs = the tree of `main` (rigs run experiments here; tagged "beta").
  **Next** = `/next/` = ONE frozen release candidate (main + an explicit list of pinned PR heads +
  a release commit), or a placeholder. One Pages artifact built by `deploy-pages.yml` via
  `scripts/tiers/stamp.py`, which stamps every page with `<meta name="wdt-build">` + `build.json`.
- **Ask the tier question at three decision points (AskUserQuestion, never assume):** opening a PR
  (next candidate / hotfix / docs-only), building a candidate (which ≤ 4 PRs), promoting (go? window?).
  Routine pushes to a feature branch never prompt.
- **Code reaches `main` only through a release PR** from `pixi run candidate`, merged with a MERGE
  COMMIT by `pixi run release` (never squash — constituent PRs close as indirectly merged).
  Docs/skills-only PRs are the exception. Hotfix (safety/data-loss only, reason required):
  `pixi run candidate -- --hotfix "why" N`.
- **Feature PRs never bump versions;** user-facing notes go in the PR body's `## Release notes`
  (template: `.github/pull_request_template.md`).
- **Same-origin coexistence:** migration markers compare typed + monotonic (never `!== current`);
  a storage key's format never changes meaning (new key instead); window names are tier-suffixed;
  never open `/next/` on a rig PC mid-experiment (the FicTrac bridge takes several clients).
- **`next/` is a reserved top-level path.** Never use `pull_request_target` for the deploy (blocked
  by default on public repos from 2026-11-02); `workflow_dispatch` on main publishes candidates.

## Design System

All tools use a consistent dark theme:
- Background: `#0f1419`
- Surface: `#1a1f26`
- Border: `#2d3640`
- Text: `#e6edf3`
- Text dim: `#8b949e`
- Accent: `#00e676` (green)
- Hover: `#00c853`
- Fonts: JetBrains Mono (headings), IBM Plex Mono (body)

## Tooltip Guidelines

When editing web tools, audit all buttons and controls in the modified code sections:

1. **Every interactive element needs a tooltip** - buttons, tabs, inputs, sliders
2. **Use the `title` attribute** for simple tooltips
3. **Be descriptive but concise** - explain what happens when clicked/changed
4. **Include keyboard shortcuts** if applicable (e.g., "Save pattern (Ctrl+S)")
5. **Update tooltips when behavior changes** - stale tooltips are worse than none

**Standard tooltip patterns:**
- Buttons: "Action description" (e.g., "Capture current frame to clipboard")
- Toggles: "Enable/disable feature" (e.g., "Show panel boundaries")
- Inputs: "Parameter name: valid range" (e.g., "Wavelength: 10-360 pixels")
- Tabs: "View name" (e.g., "3D arena preview")

**Audit checklist when touching UI code:**
- [ ] All buttons have tooltips
- [ ] All tabs have tooltips
- [ ] All sliders/inputs have tooltips with valid ranges
- [ ] Tooltips match current behavior (not outdated)

## Architecture

- All web tools are standalone single-page HTML files
- No build process required
- Vanilla JavaScript preferred
- Dependencies via CDN or vendored under `js/vendor/` (e.g. `yaml`); no runtime npm
- Web outputs must match MATLAB outputs exactly

**Repository boundaries (decision 2026-10-26; extraction done the same day):**
`docs/development/rig-software-repos-and-runners.md` is the record. The browser tools, their rig-side
gateway (`rig/nodes/bridge_node.py`), the arena composition (`rig/nodes/rig.py`, `rig/pixi.toml`) and the
arena visualization stay here; the Python arena library + headless runner go to
`LED-Display_pyDisplayTools` (LAB-337); shared ROS 2 infrastructure lives in **`reiserlab/rig-nodes`**
(`rig_interfaces`, the device adapters + simulators, `rig_nodes.recorder` / `mcap_index` / `cdr` /
`foxglove_json`, `rig_nodes.supervise`, the Zenoh configs; contract: its `CONTRACT.md`) and is INSTALLED
into `rig/` as the pinned `rig_nodes` + `rig_interfaces` packages from that repo's channel. The ROS distribution is one
switch (2026-11-05): `[feature.jazzy]` / `[feature.lyrical]` in `rig/pixi.toml` and in rig-nodes carry the
RoboStack channel + mutex + Python pins; never spell `ros-jazzy-*` outside a distro feature (rig-nodes
`docs/ros-distro-switch.md`). A node fix
is tested here with `pixi install -e dev` (rig-nodes `main` built from source — git source dependencies,
NEVER path dependencies on a sibling checkout: pixi validates every environment's source paths before
installing any environment, which broke `pixi install` on rig PCs on 2026-10-27); a release of the set
re-pins `rig/pixi.toml`. Never re-add a device node or recorder copy under `rig/`.

### Dev environment (pixi — the only tool you install)

Dev tooling is managed by **pixi** (`pixi.toml` at the repo root). pixi provides
Node, Prettier, Python, and `websockets` from conda-forge — **there is no npm,
`package.json`, or `node_modules`.** A contributor only installs pixi.

```bash
pixi install          # one-time: provisions Node + Prettier + Python
pixi run test         # full suite: every tests/test-*.js|py + tests/validate-*.js (scripts/run-tests.py)
pixi run test -- wire # only files whose name contains "wire"
pixi run format       # Prettier --write over **/*.js
pixi run format-check # Prettier --check (matches the old CI check)
pixi run bridge       # FicTrac closed-loop bridge (see fictrac-bridge/)
pixi run sim          # FicTrac data simulator
```

The test suite's only third-party JS dep, `yaml`, is **vendored** (browser build
only) at `js/vendor/yaml/browser/` and serves both the browser (via the import
map in `experiment_designer_v3.html`) and Node — no Node-specific build is
committed. The v3 modules `import 'yaml'` (a bare specifier); under Node that's
resolved to the vendored browser build by `tests/vendor-yaml.register.mjs` (a
`--import` resolve hook), which `scripts/run-tests.py` passes to every Node test.
A new test file only needs the `tests/test-*` (or `tests/validate-*`) name to be run; there is
no list to edit, so parallel PRs no longer conflict in `pixi.toml`.
`require()`-ing that ESM build is why `nodejs >= 22.12` is pinned. When bumping
the vendored `yaml`, replace only `js/vendor/yaml/browser/` (+ `LICENSE`).

### Code Formatting

This project uses **Prettier** for consistent JavaScript formatting. Configuration is in `.prettierrc`.

**Style rules:**
- Single quotes (`'string'`)
- No trailing commas
- 4-space indentation
- 100 character print width
- Semicolons required

**Commands:**
```bash
pixi run format       # Format all JS files
pixi run format-check # Check formatting
pixi run prettier --write path/to/file.js  # Format a single file
```

**Before committing:** Run `pixi run format` on any modified JavaScript files to ensure consistent style.

**⚠ Prettier is scoped to `**/*.js` ONLY — never run `prettier --write` on the `*.html` tools.** The `format`/`format:check` scripts target JS by design. The HTML tools are hand-formatted; their embedded `<script>` blocks do NOT match Prettier's HTML-indentation rules, so `prettier --write some_tool.html` reflows the entire file (e.g. ~8,800-line churn on `experiment_designer_v3.html`). Edit HTML by hand and match the surrounding style. (No CI workflow runs Prettier, so a stray HTML format won't be caught automatically.)

### Shared Modules

Some JavaScript modules are shared between multiple tools and must support different loading patterns:

**Arena Session — the single connection broker** (`js/arena-session.js`, Stage A of the Arena Studio unification):
- Owns ONE `ArenaLink` + ONE `ArenaRunner` per page and multicasts the link callbacks (`log`/`error`/`disconnect`) to subscribers via `on(event, fn)`. Run mechanism: `runTrial` / `runSequence` / `stop` / `running`; lifecycle: `connect` / `disconnect` / `connected` / `send`. Page-wide singleton via `ArenaSession.shared()`.
- **Must stay a classic `<script src>` module** (window-global + CommonJS dual-export, **no bare ES `export`**), loaded AFTER `arena-wire-g6.js` / `arena-link.js` / `arena-runner-g6.js` and BEFORE any `<script type="module">` that reads `window.ArenaSession`. This keeps Connect/STOP/run-state alive even if a stale ES-module import fails (the catastrophic-cache gotcha) — never move connection ownership into the module block.
- **Link lanes + read buffer (`js/arena-link.js`, 2026-10-07):** the port opens with a 1 MiB `bufferSize` (Chrome's 255-byte default loses bulk bytes or ends in "Break received" on macOS), and sends have two FIFO lanes: `{ background: true }` waits while any foreground send is queued. Connect-time sweeps and prefetches (GET_PATTERN_INFO frame counts, picker thumbnails) MUST use the background lane. Nothing on the wire is preempted, so a background bulk read must stay small (thumbnails: `PatPreview.liveFetchVerdict`, ≤ 1 MiB). A bulk body fails after `idleTimeoutMs` (5 s) without a byte instead of waiting out `timeoutMs`. Tests: `tests/test-arena-link.js`, `tests/test-studio-link-priority.js`.
- Both `arena_console.html` and `experiment_designer_v3.html` use `window.ArenaSession.shared()` instead of constructing their own `ArenaLink` (the console uses only connect/send/events; the designer uses the run mechanism). On involuntary disconnect the broker calls `runner.abort()` (public, added to `arena-runner-g6.js`) — falling back to the legacy private `_clear()` to tolerate a stale-cache runner. Tests: `tests/test-arena-session.js` (`pixi run test` runs the full suite; run a single file with `pixi run node tests/test-arena-session.js`).

**Pat-Parser Dual Export Pattern** (`js/pat-parser.js`):
- Icon generator loads via `<script src="js/pat-parser.js">` → requires `window.PatParser`
- Pattern editor loads via `import PatParser from './js/pat-parser.js'` → requires ES6 export
- Solution: Export both ways with clear comments explaining the dual export strategy

```javascript
// Export for browser (global) - for <script> tags (icon generator)
if (typeof window !== 'undefined') {
    window.PatParser = PatParser;
}

// ES module export - for import statements (pattern editor)
export default PatParser;
```

**Important**: When modifying shared modules, test with ALL tools that depend on them.

**Arena Config Helper Functions** (`js/arena-configs.js`):

The `getConfigsByGeneration()` function returns objects, NOT simple strings:

```javascript
// CORRECT - configs is array of { name, label, description, arena } objects
const configsByGen = getConfigsByGeneration();
for (const [gen, configs] of Object.entries(configsByGen)) {
    configs.forEach(config => {
        console.log(config.name);   // "G6_2x10"
        console.log(config.label);  // "G6 (2×10) - 360°"
        console.log(config.arena);  // { generation, num_rows, num_cols, ... }
    });
}

// WRONG - treating config objects as strings will break dropdown population
configs.forEach(name => {
    option.value = name;  // BUG: name is an object, not a string!
});
```

This pattern has caused bugs multiple times. Always use `config.name` for the value and `config.label` for display text.

## Arena Studio (`arena_studio.html`) — the primary tool

**Current redesign direction (2026-07-17):** before changing the Studio's visual
shell, read
**`docs/development/arena-studio-claude-redesign-handoff.md`**. The next design
candidate must be derived from the Classic/Claude Studio, with selected Alt
functionality ported through shared modules; Alt is a reference implementation,
not the new visual base.

**Policy (2026-07-02):** the Studio is the **primary development path**. The
standalone tools it absorbed — `arena_console.html` and
`experiment_designer_v3.html` — are in **maintenance mode**: bug/safety fixes
only, no new features. Do NOT dual-implement features for parity; record the
delta in **`docs/development/arena-studio-parity.md`** (the ledger + the
retirement gate — the standalones eventually become redirect stubs to
`arena_studio.html?mode=console` / `?mode=edit`). Prefer pushing logic into
shared dual-export `js/` modules whenever a feature is touched — a shared-module
fix flows to every page automatically; two hand-written HTML pages never will.

### Architecture (one page, three script layers)

1. **Classic substrate** (`<script src>`): wire/link/runner/session/run-log/
   pattern-set/pat-encoder/pat-preview/bin-classifier + `js/studio-*.js`
   helpers. Connection + STOP must stay here (ES-import-failure gotcha).
2. **Classic Studio shell + ConsoleView** (inline classic scripts): `window.Studio`
   (`session` = the ONE `ArenaSession.shared()`, `mode`, `importMode`,
   `canMutate()`, `rawLog`/`clog`, `onRunStatus` — the single runstatus sink),
   plus all Console bench handlers.
3. **ONE `<script type="module">` block**: shared imports at top (duplicate
   import bindings are a module-level SyntaxError — there is exactly one import
   set for the spine AND the embedded designer), Studio run/file/GitHub code,
   the **embedded v3 designer as an IIFE** (`(function EditView() {...})()`),
   then `initFromUrl()` last.

### Rules when editing the Studio

- **§6 chokepoint:** `pushUndo()` returns `Studio.canMutate()` (= Edit mode and
  not importMode) and every designer mutation site is `if (!pushUndo()) return;`.
  Any NEW protocol-mutation entry point must go through it (or `_pushUndoSnapshot()`
  + an explicit Edit-mode gate, as `commitImport` does). Never add a mutation
  path that skips the gate; the tripwire `console.warn` is the audit.
- **Doc state has one source of truth:** the embedded designer's `experiment`
  (`_doc`). `Studio.syncFromEditor` (called from `renderAll`, `loadYamlText`,
  and `setDirty`) recomputes `Studio.currentDoc` (sha over `_doc.toString()`,
  rig, source), the top-bar chips, and the Run-view sequence. `dirty` means
  "text ≠ last load/save" (`savedText` baseline), NOT a snapshot-captured flag.
- **Display quiesce:** firmware refuses SD-write + ISP commands
  (0x85/0xE0/0x8A/0xC8/0xC9) unless the display is stopped (`CE_DISPLAY_ACTIVE`,
  status 10). Any new handler for a guarded op must `await quiesceDisplay()`
  first. STOP also blanks panels (they latch frames) — a persistent on-arena
  display during ISP is impossible on current firmware; progress maps blink.
- **Console conventions:** SD listing owns the pattern picker once connected
  (`Studio.onSdListing`); the web library is thumbnails-only. `send()` logs the
  firmware's ASCII error payload on non-ok status — keep that for new ops.
  New `.cmenu` popups: the document click-away closer ignores clicks inside
  `.cmenu-pop`; one-shot `.cmenu-item`s (not in a `.cmenu-row`) auto-close.
  **Periodic reads (the Analog In panel's 10 Hz poller, `js/studio-analog-in.js`)
  go through `session.send` directly, NOT `send()`** — `send()` logs every command
  and would flood the Console log; log state transitions instead. Any new poller must
  be single-flight and gated on `session.running` (a run owns the link) — reuse
  `StudioAnalogIn.createPoller` rather than adding another `setInterval`.
- **Metadata / controlled-vocab sourcing (THE rule):** when a **course repo is
  configured AND signed in**, ALL metadata vocabularies load from that repo (its
  root-level YAML) and their ↗ source links repoint there — the connected repo is
  the source of truth. When not (offline / not signed in), fall back to the
  **webDisplayTools site library** at `configs/metadata/*.yaml`. Today this covers
  experimenter (`roster.yaml`), genotype (`genotypes.yaml`), and fly age/sex/number
  (`ages.yaml`/`sexes.yaml`/`fly_numbers.yaml`). Wiring: `populateMetaDatalists()`
  loads the site fallback at page start; `Studio.refreshCourseMeta()` (on sign-in /
  repo change / connect) overrides from the repo via `fetchCourseRoster` /
  `fetchCourseGenotypes` / the generic `fetchCourseVocab(file, key, srcId, apply)`.
  **Any NEW controlled vocab MUST follow this course-first, site-fallback pattern:**
  add a site YAML under `configs/metadata/`, load it in `populateMetaDatalists`, AND
  add a `fetchCourseVocab(...)` call in `refreshCourseMeta`, ADD THE FILENAME TO
  `READABLE_EXACT` in `js/studio-github.js` (the read allowlist — a miss throws inside
  the loader's try/catch and the override silently falls back; that is exactly how
  ages/sexes/fly_numbers were broken until v0.70), + seed the file into the repo root.
  The course override runs only when a token is stored (token + repo = "course-repo
  mode") even though `reiserlab/cshl-2026-course` has been PUBLIC since 2026-08; the
  site files are same-origin (always work). `configs/metadata/*.yaml` are parsed by
  `tests/test-metadata-yaml.js` (pixi + CI) because they get edited in the GitHub UI.
  Token types: org members use a fine-grained PAT scoped to the one repo; the shared
  course guest account (`cshl-2026`, an outside collaborator) can only use a CLASSIC
  token — see `docs/development/data-repo-token-runbook.md`.
- **Session rig (#135, v0.4):** `Studio.currentRig` (`{name, arenaConfig,
  explicit}`) is THE bench rig for all three views — one selector (in the top bar's
  ⚙ Settings menu), locked by default. Always change it via the module block's
  `setSessionRig(name, {explicit})`, never by assigning `Studio.currentRig`:
  it enforces explicit-beats-derived (a protocol load never overrides a
  user/`?rig=` choice — the mismatch chip surfaces disagreement instead),
  invalidates the rig-`io:` cache, and mirrors explicit picks into the URL
  (`encodeApp`'s `rigKey`; derived rigs stay out — clean-URL rule). Console
  geometry consumers read `Studio.currentRig.arenaConfig`. Rig `io:` power-on
  defaults: `parseRigIo` (js/plugin-registry.js, tolerant, suite N12io) +
  `Studio.applyRigIo()` (module block; called from `initFromController`,
  optional-guarded so connect survives a failed module load). fw-gated roles
  come from `RIG_IO_ROLES.fwGated` — grey them in UI, never send them.
  **DIO naming convention:** the board BNC silkscreen is the vocabulary —
  "Digital IO 1 (5V)" / "Digital IO 2 (5V)" — and rig `io:` `port` is 1-BASED,
  equal to both the silkscreen number and the 0xAA wire channel (one number
  everywhere; `parseRigIo` rejects `port: 0` with a warning). Label new I/O UI
  with the silkscreen names, not DO1/DO2/J3/J4 refdes.
  **A rig picked by hand while connected is applied to the controller at once** (no port
  close): `setSessionRig` (explicit + changed + connected) asks `StudioIo.rigChangeBlocked`
  FIRST (run, soak, post-mortem, batch program, open calibration, replay → the pick is refused
  and the selector goes back), then `Studio.rigApply.request(name)` runs `applyRigToController`:
  role selectors → `applyRigIo` (sets Analog Out, as Connect does) → `readControllerFields` →
  run gate → `qwiicSetup` (a real scan). `StudioIo.createRigApply` is one-at-a-time, latest rig
  wins; a pick during the connect-time setup waits for its end (`Studio.controllerInitBusy`,
  `initFromController` calls `rigApply.kick()`); a run is refused while `rigApply.busy`. The
  queue stays busy until the apply has RETURNED: the time limit and `reset()` only cancel its
  token, and `applyRigIo({ stop })` asks before every write (never release the queue on a timer).
  A loopback sweep, a calibration, panel programming, soak and "Apply rig I/O" also wait for it. A
  DERIVED rig change (protocol load) is not applied. Rig-dependent connect-time setup added
  later must also go into `applyRigToController`.
  **Rig that follows the controller** (no rig picked by hand): `StudioIo.rigForController`.
  The controller reports no board name; 10 columns + the `qwiic_i2c` feature = the arena_10-14
  board → the `…of14` rig, 12 columns → `…of18`, else the full-circle rig with those rows.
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
- **Bridge-loss lifecycle (LAB-303 S1, ww18 2026-10-15) — the other fail-closed rule:** an OPEN
  bridge socket that closes without `disconnect()` asking is a LOSS (`disconnect()` clears `_ws`
  BEFORE `close()` — that is the discriminator; keep it). `FicTracBridgeClient` then forces apply
  OFF, calls `_failPending('bridge lost')` (THE one place every request/reply waiter settles —
  register any NEW request type there, e.g. #254's connector_command waiters) and only then emits
  `'lost'`. `ArenaSession` → `runner.onBridgeLost(info)`: it STOPS the run when apply was on, when
  `sequenceUsesBridge` finds a bridge-routed plugin command (today `fictracPluginNames`; add any new
  bridge-routed plugin set there), or with `runSequence({bridgeRequired})` (the Studio passes it for
  recorded runs) — via the ordinary `stop()` (serial link is fine → real STOP), never a controller
  fault (no post-mortem). Otherwise a test run continues with a `bridge-lost` event. Outcome
  `BRIDGE_LOST` (`summary.bridgeLost`; `run-log.js` + adapter) is NOT auto-committed, and a push
  refuses a `log_export` whose name ≠ the run's `log.bridgeFile` (a restarted bridge serves another
  file). Studio: persistent `#runAlert` (`Studio.showRunAlert`), not the auto-hiding `#banner`.
- **Never await a remote call before the `?p=` load (LAB-303 S2).** `initFromUrl` awaited the course
  repo's GitHub `patterns/` listing first, so a stalled api.github.com request left `?p=` links
  empty until a refresh. Best-effort listings are now fire-and-forget; that is safe because
  pattern-preview byte sources are LAYERED (`js/studio-preview-sources.js`: builtin < shared <
  colocated < uploaded — every write names its layer, arrival order never decides). The awaits
  before the load are allowlisted in `tests/test-studio-preview-sources.js`.
- **ROS 2 bridge = the bridge going forward (LAB-303, decided 2026-10-16/17).** Rig PCs run
  `cd rig && pixi run rig` (its own pixi workspace: Zenoh router + FicTrac adapter + bridge node
  + optional `--bias` / `--foxglove`; the 2P rig's ScanImage and SiPM nodes are private, in
  reiserlab/scanimage-2026-bergamo `2p-rig-nodes/`). Bridge 3.4 (`pixi run bridge` at the root) is
  the legacy path for course rigs, BUT `fictrac-bridge/bridge.py` is STILL IMPORTED by
  `rig/nodes/bridge_node.py` and `mcap_convert.py` (Hub, LogWriter, Pipeline, the pure
  encoders): a change there changes ROS acquisition and the conversion of every historical bag.
  **MCAP bag = the record**; the `behavior_v2` JSONL is DERIVED (converter), transitional and
  FicTrac-only — new plugin streams go into the bag, never into a new `behavior_vN`. Bags are
  archived on the group share (later a bucket), never pushed to GitHub, so `--max-bag-mb` (rosbag2
  splitting) is an optional knob, off by default. `mcap_index.reindex` replaces the bag ATOMICALLY
  (`os.replace`); never reintroduce an unlink-then-rename on the record of truth. Row encoders shared
  by the live writer and the converter live in `rig/nodes/_rows.py` (NO ROS imports — the
  converter must run without a ROS process; `converted == live` depends on ONE encoder).
- **Connector plugins (LAB-303):** a protocol plugin whose class is `BiasPlugin` → connector `bias`,
  `ScanImagePlugin` → `scanimage` (`connectorPluginNames(exp)` in the Studio). The runner turns their
  commands into the `connectorCommand` op; `FicTracBridgeClient.connectorCommand()` NEVER rejects
  (`outcome: ok | error | unknown`), its timeout is the step's `timeout_s` + `CONNECTOR_TIMEOUT_MARGIN_MS`
  (the node's own deadline plus poll/reconcile/hops; a reply at the deadline is an outcome, not an
  unknown); `_failPending` settles connector waiters; `sequenceUsesBridge` counts connector plugin
  instances as bridge-routed steps (a loss before a camera step stops the run). Adding a connector =
  `bridge_node.CONNECTOR_TOPICS` + `mcap_convert.CONNECTOR_TOPIC_SRC` + a `rig.py` flag + the Studio map.
  A `≤ 3.4` bridge advertises no connectors → visible skip, never silent.
- **The bridge log closes at run end** (`onRunFinished` → `Studio.session.bridge.setLogging(false)`,
  after trial-quality / post-mortem, BEFORE the upload, and only while `Studio.activeRunLog === log`).
  On the ROS node that closes the MCAP bag. The commit path's `log_export` works on a closed file.
  The first version of this fix referenced an undeclared `bridge` inside a `catch` and was a silent
  no-op — a `try { … } catch (_) {}` around a one-liner hides exactly this; test the wiring.
- **v3 `variables:` has TWO shapes** — mapping pairs (`key: &anchor value`) and anchored scalar
  ITEMS (`- &anchor value`, what the 2P protocols use). Every identity helper (`extractVariables`,
  `_findVariablePair`, the unused-anchor check) must handle both; never read `.anchor` off a value
  that may be a primitive (`'str'.anchor` is `String.prototype.anchor`, a function — the source of
  the "Variable "function anchor() …" is defined more than once" warning on 2026-10-16).
- **Wire module exports:** `js/arena-wire-g6.js` defines more than it exports —
  when adding encoders/decoders, add them to the export list AND a test; audit
  with `Object.keys(require('./js/arena-wire-g6.js'))` vs the page's `Wire.*`
  uses (a missing export throws silently inside async handlers).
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
- URL state ([#107](https://github.com/reiserlab/webDisplayTools/issues/107),
  read+write): `js/studio-url-state.js` (`mode` ∈ run|edit|console; a shared
  `p` forces `edit`→Run on fresh loads, never `console`). Write side:
  `Studio.updateUrl` mirrors `{mode, currentDoc.protocolKey}` — user mode
  switches PUSH (Back/forward = view history), doc-identity changes REPLACE
  (one call in `syncFromEditor`); popstate restores MODE ONLY, then
  canonicalizes the visited entry (doc identity never time-travels). `p` =
  registry provenance (`protocolKey` set only by a validated `?p=` load, kept
  across edits/saves); `history.state.mode` marks an own-refresh and may
  override the shared-`p` force. `initFromUrl` + popstate wrap `setMode` in
  `Studio._urlSuppress`. URL writing is NOT a protocol mutation — never route
  it through `pushUndo`. Any NEW shareable state must flow through
  `encodeApp()` + `Studio.updateUrl` (never hand-build `location.search`).
- **Top bar: Protocol ▾ vs ⚙ Settings.** `Protocol ▾` (`#fileMenu`, renamed from File)
  holds protocol ACTIONS only (new/open/replay/save/promote/copy/reset/soak). `⚙ Settings`
  (`#settingsMenu`) holds the Studio/bench settings kept in the browser, not the YAML: the
  session rig, the GitHub block, Run logging, Display. The rig SELECTOR has no top-bar
  slot, but a read-only rig tag (`#rigTag`, beside the status; click → ⚙ Settings) keeps the
  bench rig always visible; `syncRigContext()` (called from `updateDeviceLine`) fills it and
  names the rig in Connect's hover + Help text. A NEW app-wide setting goes in ⚙ Settings,
  never back into Protocol ▾; Edit's YAML-backed drawer is labeled "⚙ Protocol settings".
  Replay freezes Protocol ▾ and the rig / GitHub / Run-logging parts of ⚙ Settings
  (`FREEZE_SELECTORS`) — NOT the whole menu, so Display stays usable. Because the menu itself
  is not frozen, a NEW bench / repo / logging control added to ⚙ Settings must ALSO be added
  to `FREEZE_SELECTORS` (js/studio-replay.js), or it stays live during a replay. User copy says "Protocol ▾ → …" / "⚙ Settings → …" —
  `tests/test-studio-shell.js` fails on any stale "File ▾".
- **Visibility themes (⚙ Settings → Display).** Dark (default) / Light / High contrast / Night (dim
  red for darkened rigs — cuts most green/blue; not a measured spectral guarantee) / Color-blind safe (Okabe–Ito) / Match this computer — pure CSS-token
  swaps on `html[data-ui-theme]`, stored per browser in `studio_ui_theme` and applied by the `<head>`
  script before first paint (skipped on the Alt route, which keeps its own `data-theme`). THE rule:
  **no hard-coded colors in stylesheet rules** — every color is a token defined in `:root` (Dark =
  the original values) and in each `:root[data-ui-theme="…"]` block; tints are
  `color-mix(in srgb,var(--tok) N%,transparent)`. Canvases can't read CSS, so they read tokens
  (`scopePalette()` keyed on the theme attribute; `aiChartColors()`); pattern previews keep a dark
  surround (`--preview-bg`) and Night maps them to red with the `#uiNightRed` SVG filter, OPT-IN
  by container (`.thumb` / `.pat-preview` — a new preview surface uses one of those classes; never a
  blanket img/canvas rule, a live canvas, or a whole-page ancestor: per-frame re-filtering and
  stacking-context bugs for menus). The Edit view's token island only overrides its own few colors (`--ed-*`).
  A NEW color = a token in all five blocks; `tests/test-studio-shell.js` enforces the full token set,
  WCAG contrast (AA; AAA for High contrast), a blue-free Night palette, and no stray literals.
- **Browser smoke (`pixi run studio-smoke`, `scripts/studio-smoke/`).** Headless Chrome/Edge via
  CDP (pixi's `websockets`; no npm): layout at 5 widths (overflow, off-screen, overlapping/clipped
  Console panels, menus on screen), console errors, every theme applied + axe-core contrast, the
  replay interlock, the old-browser notice; `--compare origin/main` diffs Dark computed colors.
  Run it after any change to `arena_studio.html` layout, menus or colors — it needs a local
  browser, so it is NOT in `pixi run test` / CI.
- **Console v6 layout (v0.6):** left rail of 9 tool panels (`data-panel` =
  patterns/trial/step/test/io/ai/led/fw/fictrac) + bench strip + always-visible resizable log.
  The rail is a show/hide CHECKLIST (`role="checkbox"`, `setOpen` keeps `aria-checked`);
  at ≥ 1280 px the stage is a 2-column dense grid — compact panels (step/led, io/fw) take
  one column and are paired by `order`, the rest span both. A NEW compact panel needs
  `grid-column:auto` + an `order`; Scope toggles show state in text + `aria-pressed`.
  The SD/library **listing IS the pattern picker** (row click drives the hidden `cPatName`).
  GOTCHA: connected SD rows carry RAW filenames in `data-name` while picker options key
  LOGICAL names — always normalize row↔option comparisons through `Studio.sdLogicalName`
  (offline mirrored rows use option values, so offline tests pass without it).
- **I/O tool = every controller connector (2026-12-14).** One row per BNC in silkscreen order
  (Analog Out, Digital IO 1, 2, 3/4, Analog In): the session role selector, the rig default and the
  controls sit together. "Apply rig I/O" (top row) is `Studio.applyRigIo({manual})`: it also resets
  default levels, Digital IO 3/4 and the rig's panel display mode, so it is refused during a run and
  is single-flight; role `off` means "send nothing". The roles are NOT in the
  Controller ▾ menu any more. Safe mode gates them (`cioapply` in `SAFE_BLOCKED_CMDS`, selectors
  disabled in `applyConsoleSafeGating`). Each Digital IO 1/2 row and Analog Out shows the
  controller's CONFIRMED state ("now: …") apart from the requested role; the reads go through
  `StudioIo.createReader` (js/studio-io.js: one read at a time, nothing published once a run starts
  or the link changes). Any OTHER writer of these outputs calls `Studio.ioTool.markStale('ao'|'dio')`
  (a run does it through `onRunStatus`), which turns the reading into "was: …". LOW / HIGH / Set act
  at once, wait while the rig I/O is being applied, and every rig I/O write is checked with
  `StudioIo.checkReply` (a reply that arrives is not an acceptance). A new connector gets a row here; Analog In's live readout,
  and later its calibration, stay in the separate Analog In tool.
- **Naming: "rig bridge", not "FicTrac bridge".** The program on the rig PC (records runs, passes
  FicTrac in, drives the camera) is the "rig bridge" in every user-facing string, in the Run view
  strip and in the Console. The Console tool that holds the connection and the closed-loop settings
  is "Closed loop" (`data-panel="fictrac"` and the `cFt*` ids are unchanged). Both views keep a
  Connect button for the same connection (a recorded run needs the bridge, and the Run view is
  where a run starts).
  `tests/test-studio-shell.js` fails on the old names.
- **Open lands in Edit:** `Studio.loadProtocol(text, name, source, opts)` switches to Edit
  after a successful load unless `opts.landIn === 'run'` (only the `initFromUrl` `?p=`/
  `?repo=` loads pass that). Never re-add an unconditional force-to-Run.
- **Runtime variables (v0.84) + the `requires:` gate.** The mechanism is `js/runtime-controls.js`
  (counter-proposal Extension 1: only `runtime_controls:`-declared variables change; explicit Apply
  stages; ALL pending changes activate atomically at the next trial boundary via the runner's
  `resolveCondition` hook; the YAML is never rewritten; provenance events
  `runtime_control_apply_requested` / `_apply` / `_trial_parameters` + `run_metadata.runtime_controls`).
  The Run view panel is `js/studio-runtime-vars.js` (pure helpers + `createPanel`), wired by the
  classic "(2b) RUNTIME VARIABLES" glue script (`Studio.prepareRuntimeControls`,
  `Studio.resolveRuntimeCondition`, `Studio.runtimeVars.{render,onRunStatus}`) — classic on purpose,
  like Connect/STOP. Bindings may only target command PARAMETERS (never `pattern`/`command_name`);
  the module validates every alias use, so a protocol author can expose `ledDrive.percent`,
  `led_activation.level`, a `wait.duration`, … by anchoring them. Allowed in safe mode (the author
  bounds what can change). **`requires:`** (v3-flow-control-design.md §7): the parser keeps the
  list; `unsupportedRequires(exp)` vs `WEB_RUNNER_CAPABILITIES` (empty today) gates `runOnce` /
  `runCondition` via `refuseUnsupportedRequires` — a `flow_control` protocol OPENS for editing but is
  REFUSED to run (a `repeat_until` block would otherwise flatten to a plain block and run wrong).
  When the web runner implements a capability, add its token to `WEB_RUNNER_CAPABILITIES`.
  Tests: `tests/test-studio-runtime-vars.js`, `tests/test-runtime-controls.js`.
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
- **? Help mode:** top-bar `?` toggles `body.helpmode`; a managed tooltip shows curated
  `data-help` text (applied from the `HELP` map in the v6 glue classic script — extend the
  map, don't scatter attributes) and suppresses the native engineer `title=` while shown.
  Content rule: end-user voice, shipped features only, no opcodes/issue refs/design history.
  Per-view "first steps" cards are created by `helpCard()` in the same script.
- **Footer is ONE line and carries ONLY** the tool name/version + ET timestamp + a GitHub
  repo link (e.g. `Arena Studio v0.9 | 2026-07-07 00:03 ET · GitHub`). NEVER put a
  changelog, release-notes summary, or "what changed" keywords in the footer — this is a
  recurring mistake. The changelog lives ONLY in
  `docs/development/arena-studio-release-notes.md` — but a feature PR does NOT edit it:
  write user-visible notes in the PR body's `## Release notes`; the release commit folds them
  in (and `tests/test-studio-replay.js` checks footer version = newest notes entry).
- **Run logs are `.jsonl.gz` (v0.72+, `docs/development/runlog-behavior-v2-plan.md`).**
  `commitRunLog` gzips the bridge export (`GH.gzipBytes`) and commits
  `runlogs/<bench>/<name>.jsonl.gz` via `GH.commitFile`, which routes >30 MiB payloads
  through the Git Database API (`GH.directCommitLarge`) because the Contents API
  rejects ~35 MiB+ files. Every reader must go through **`js/runlog-format.js`**
  (`readRunlogText` to inflate on the gzip magic, `createNormalizer().normalize(rec)` per
  parsed line so `behavior_v2` `["a",…]` echoes become the v1 `arena_command` object) —
  the dashboard uses an exact vendored copy at `dashboard/data-browser/vendor/`, and
  `tests/test-runlog-format.js` fails when the copies diverge (re-copy after editing). The
  log level is a runtime setting (⚙ Settings → Run logging, localStorage `studio_log_level`,
  default `behavior_v2`); the runner asserts it via `log_control` and the bridge ACKS
  the level it will actually write (`bridge.waitForLogLevelAck`) — a pre-3.0 bridge
  never acks, so treat "no ack" as behavior_v1. Never write `log_format` into
  `run_metadata` from anything but the acked/inferred level. **The format authority for every
  row and event (FicTrac rows, `a`, controller `cc`/`cf`/`cs`, all `{type:"log"}` events), the
  three-clock model and the round-trip recipe is `docs/development/telemetry-logging-reference.md`.**
- **Controller telemetry rows + stimulus quality (v0.77, fw `sdfast`):** `cf` rows carry three OPTIONAL trailing fields
  (`req_age_us`, `superseded`, `flags`) from ring-v2 firmware (0xCB flags bit 5) — readers must accept 8- or
  11-element `cf` rows and STATE kinds 11–13 (`sd_layout`/`sd_slow_ctx`/`sd_reads`, reads = arg << code). `GET_SD_INFO`
  0xCD is gated on 0xCB bit 5 only. Per-trial pass/flagged/unknown verdicts come from `js/trial-quality.js` (fed from
  the drainer in ring order, dedup by seq; fail = any read or request age > 10 ms; `unknown` never becomes `pass`) →
  `display_gap` + `trial_quality` run-log events; the Studio flags, never auto-excludes. Offline analysis:
  `scripts/telemetry-report.py` (also reads the firmware repo's `scripts/sd_stall_test.py` logs). The 30–90 ms card stalls were
  firmware FAT access (chain-walking seeks + `fatGet` at cluster crossings), proven by the 4-arm causal test on 2026-09-13 and
  removed by the contiguous-seek fast path — never re-introduce per-seek chain walks; see
  `docs/development/mode3-reliability-handoff-2026-09-14.md`.
- Never bump the footer version/timestamp in a feature PR (the release commit does — see
  "Release tiers"); never Prettier the HTML.
- **Nested protocol objects are edited BY PATH, never rewritten wholesale (v0.82).** `docSet` wraps a
  plain object/array in `doc.createNode` before `setIn` (yaml would otherwise store the raw JS object,
  after which `getIn(path, true)` beneath it is undefined and a nested `setIn` throws "Expected YAML
  collection"). Sub-fields of `trialParams.led_activation` (level / hysteresis / `on_ranges[i][0|1]`)
  go through `renderEditableField` on their own paths so they carry the 🔗 anchor button; ranges are
  appended with `docSet(..., ['on_ranges', len], [0, 0])` and removed with `docDelete`. Rewriting the
  whole object flattens every `*alias` inside it to a literal — suite 37 guards this.
- **LED activation = graded zones (v0.86).** `led_activation: {baseline, zones:[{level, ramp_in:[a,b],
  ramp_out:[c,d]}]}`; `level`+`on_ranges` stay as sugar (`[s,e]` ≡ hard edges `[s,s]`/`[e+1,e+1]`);
  `hysteresis` is accepted + warned (`ir.warning` → `{phase:'warn'}`) + IGNORED. ONE code path: `normalizeLedActivation`
  unrolls sugar into `zones`, `buildLedLevelVector(spec, n)` is the per-frame % vector (unroll modulo n so
  zones wrap, overlap → max, sub-1 % → `LED_MIN_LEVEL_PCT`), `makeLedActivator(spec, n).step(i)` returns
  `{level, mv, on, changed}` with `changed` = ≥ `LED_MIN_STEP_MV` (4) from the last intended mV. The runner
  installs at trialParams with `acc.fictracFrames` (may be null) and MUST `setModulus(frames)` in the
  startClosedLoop path before the first apply. Sends are single-flight latest-wins in `_drainLed()`, skip a
  no-op (`_ledSentMv`), and **never go out while `bridge.hasPending`** (a 0x70 queued) — any new AO/LED
  writer in the loop must respect the same yield. Teardown sends OFF, not baseline. Docs:
  `docs/development/conditional-led-activation.md`.

- **Telemetry ring — four rules from the 2026-09-12 Codex review (all tested):** (1) the ONLY gate
  for SET_TELEMETRY 0xA8 is GET_FIRMWARE_VERSION `flags` bit 2 (`decodeFirmwareVersion().telemetry`);
  never infer it from the `health` capability (the 0xC2 capability byte is full; health-only builds
  answer 0xA8 with CE_UNKNOWN_CMD + an error glyph). (2) **Ack means stored**: the drainer advances
  its cursor only when `onRecords` returned non-false; the Studio sink returns the bridge's
  acceptance (`FicTracBridgeClient.logRows` → boolean) — never ack rows that went nowhere.
  (3) Run-log readers must treat ANY string-tagged array row (`"cc"/"cf"/"cs"`, future streams) as a
  stream, not a behavior sample; only `"a"` is decoded (`js/runlog-replay.js`, dashboard
  `analysis-core.js`). (4) A controller-fault run's export/auto-commit is DEFERRED until
  `Studio.handleControllerFault` finishes (the export closes the bridge's file); the runner emits its
  terminal event from `finally`, after the best-effort STOP, so `stopAcked` is in the serialized
  summary. Post-mortem owns the link: stop the poller, `await drainer.idle()`, then go quiet;
  capability-gated probes are skipped (and recorded) when 0xC2 gave no capabilities.
- **Hardware-watchdog world (fw fb11681+, 2026-09-12):** the controller resets itself ~2 s into a
  hang, so after a fault the link DROPS. `studio-postmortem.js run()` checks `session.connected`
  after the quiet period and after the confirm probe; a dropped link takes the **self-reset path**
  (`resetAndReconnect({skipReset:true})`: reconnect → MAC → GET_HEALTH → `afterReconnect` ring dump
  + crash report → post probes) regardless of policy, outcome `self-reset` (soak continues, counts
  as a reset) or `self-reset-failed`. GET_HEALTH ver 2 = 89 B (`HEALTH_PAYLOAD_BYTES_V2`): previous
  boot's ISR (`prevIsrLastName`), watchdog-captured PC/LR (`prevWdogPcHex`, valid when
  `prevPcCaptured`), `wdogFlags` (armed / prev reset was watchdog / suspended / starving / config
  failed). `GET_CRASHREPORT` 0xCC (128 B raw PJRC record, `decodeCrashReport().present`) is gated
  like 0xA8 on the 0xCB telemetry flag; `Studio.readCrashReport()` logs a `crash_report` event.
  Breadcrumb ops 6–9 are the SET_FRAME_POSITION sub-steps (disarm timer / preload / arm / respond).

- **Qwiic peripherals (LAB-214):** the controller exposes only a sensor-agnostic I2C bridge
  (`GET_I2C_SCAN` 0xB0, `I2C_TRANSFER` 0xB1; 0xB2–0xBF stay reserved), advertised by the 0xC2
  feature bit `qwiic_i2c` — **gate EVERY I2C send on it** (jack-less 10-10 / 2x10 builds answer
  CE_UNKNOWN_CMD + an error glyph). All register maps are host-side in `js/qwiic-drivers.js`
  (port of the firmware repo's `tests/qwiic_sensors.py` + `qwiic_peripherals.py`); the `KINDS`
  registry there is THE one place to add/drop a part (category, role env|tilt|light|actuator,
  display fields, log columns) — consumers pick by role, never by part. `js/studio-qwiic.js` holds
  the rig `peripherals:` parser (tolerant, parseRigIo contract), the scan-vs-YAML check in BOTH
  directions (declared-but-missing = error, never retried; attached-but-undeclared = amber flag,
  never logged), setup, chip and "Copy as rig YAML". Rules: (1) ONE page-wide bus
  (`Studio.qwiicBus()`) — its `exclusive()` mutex orders whole sequences (mux select + reads,
  SHT4x's two legs); never nest `exclusive()`. (2) Scan only at SETUP (connect, the Scan button,
  run start): ~10 ms controller loop stall; refused during runs. (3) The LSM6DSOX bump flag is
  read-to-clear: one owner (the trial logger during runs; Console "Check" is disabled then);
  connect-time setup never arms it. (4) Bench quirks are load-bearing (SHT4x two-leg read; LIR +
  INT_CLR_ON_READ + INT1 routing; PCA9685 ALLCALL shadow at 0x70 decided from MODE1, cleared by
  configure). The rig fetch (`fetchRigSections`) parses `io:` and `peripherals:` from one read.
- **Digital IO 3/4 (fw `src/DioPair.h`) — a PAIR with input edge logging.** "Digital IO 3 (5V)" / "Digital IO 4
  (5V)" (arena_10-14, arena_10-10 v2) share one direction line: both inputs or both outputs (`SET_DIO34` 0xAE,
  `GET_DIO34` 0xAF, 0xAA channel 3|4 only in output mode). THE gate is `decodeFirmwareVersion().dio34` (0xCB flags
  bit 7) read on THIS connection (`d34.fwFresh`): never send 0xAE/0xAF blind. The controls show only when the
  firmware has the bit, GET_DIO34 says `present`, AND the session rig lists port 3 or 4 under `io: dio:` (an
  arena_10-10 build cannot tell a v1 board from a v2; `parseRigIo().dio34.declared`). Rig roles for these ports are
  `off | in | out_programmable` + `edges: off|rising|falling|both`; in + out is a conflict and is not applied.
  Edges are telemetry STATE kind 15: `t_us` is the time of the EDGE and can precede the record before it, so no
  consumer may treat `t_us` as monotonic across kinds (`trial-quality.js` skips kinds 15 and 18 for its trial clock:
  `ArenaTelemetry.isBackdated`).
  They reach the log as ordinary `cs` rows, so they follow the ack-means-stored rule: no bridge logging → not
  collected, and the Console says so (`StudioDio34.recordingState`). Pure logic lives in `js/studio-dio34.js`;
  never switch the pair to outputs without the confirm (`d34ConfirmOutputs`, rig files included; a signal source on the BNC would fight the driver), and a rig file makes them outputs only when it lists BOTH ports as `out_programmable`. Every configuration goes through `d34Configure` (checks each reply, reads back, queues the latest request). A
  later per-port "trigger" action sits BESIDE edge logging (edges-byte bits 7:4, rig key `trigger:`, both reserved).
  **PWM (0x93 get / 0x92 set, Console only):** gate on the 0xC2 feature `dio34_pwm` (bit 9) AND the `present` flag
  of the 0x93 reply, and show the controls only in output mode. Duty is in thousandths (0 = LOW, 1000 = HIGH); the
  period (100 µs to 1 s) is shared by both ports. The controller drops a duty when it gets no command for its
  host timeout (10 s after a reset; the 14-byte reply of the first build has none → `timeoutS: null`), so
  `d34PwmKeepAlive` (the tested ticker `D34.createPwmKeepAlive`; a failed read keeps the last state and retries after 1 s, never `d34.pwm = null`) reads 0x93 at a third of that timeout (`pwmKeepAliveMs`, 5 s at most) while a duty is set (Worker timer, background lane, also during a run)
  and shows a drop (`timedOut`). `Studio.dio34.stopPwm()` still sets a switching port to 0 % before Disconnect
  (call it from any new path that lets go of the link). Not in rig YAML and not in run metadata.
- **Telemetry drain interval** = ⚙ Settings → Run logging → Controller events (`studio_telemetry_poll_ms`,
  `ArenaTelemetry.POLL_PRESETS_MS` 10/25/50/100/500, default 50; `Studio.telemetryPollMs()`). Start the poller
  with that value, never a literal. The poller ticks on the runner's Worker-backed `sleepTimer()` (a page
  `setInterval` is clamped to 1 s in a hidden or covered window); `#fmPollRow` is in `FREEZE_SELECTORS`.
- **Active panel rows (fw 0xD2/0xD3).** Pure logic in `js/studio-active-rows.js`; state in `Studio.activeRows`.
  Gate every send on `StudioActiveRows.supported(firmwareVersion)`. At Connect, `rigCheck(rig, state)` compares
  the controller with the session rig: a mismatch warns and offers the fix, a run is refused while they
  disagree, and batch programming follows the rig rows (`batchDefaultRange`, `batchCheck`). The rig is the
  authority; never change the controller's rows without the offer.
- **Controller load.** `js/studio-load.js` samples GET_HEALTH through `createPoller` (single-flight, direct
  `session.send`, never `send()`), writes `cl` run-log rows and a per-run summary (`createRunRecorder`). `cl` is
  one more string-tagged stream row: readers skip it like `cc`/`cf`/`cs`.
- **Panels info (Console tool; it replaced "Panel temps", and its `data-panel` is still `ptemp`).** One cell per
  panel, laid out like the arena: temperature, health, the error code a panel shows, a ≠ mark when its firmware
  differs. Pure logic in `js/studio-panels-info.js` (`cellInfo` decides a cell from every source; add a new
  source there, never in the page). Three sources, each behind its own 0xC2 feature: live values
  `GET_PANEL_TAIL` 0xD8 (`panel_tail`, bit 8) and reply counts `GET_PANEL_REPLY_STATS` 0xD4
  (`panel_reply_check`, bit 3), and the stopped read below (`panel_diag`). The live poller (`piPoller`, 1 Hz)
  is the second poller that keeps reading DURING a run (the controller load line is the first): the panels
  report only while a pattern runs. It sends with `{ silent, background }`, only while the tool is open and
  the Console is visible, and yields to a post-mortem, a replay, a batch program and a stopped read. Status
  During a run a pass is one table + one count summary every 5 s with a 400 ms reply timeout, and nothing
  while the closed loop is on (`PI.livePlan`); a pass that does not ask returns `AI.POLL_SKIPPED` (not a
  sample, the poller keeps its error state). Rows are aged by the time since the table arrived
  (`piLive.row(panel, now)`); the controller's age byte at its limit (25.4 s) means "unknown" and never
  outranks a stopped read. Status
  flags have no age of their own: a newer stopped read that the panel answered outranks them. "Program…"
  (advanced only) turns the grid into the target selector for panel firmware and calls the batch programmer
  with a set (`Studio.ispBatchRun({ panels, verify })`, `Studio.ispVerifySet(panels)`); in that mode the
  grid shows panel numbers, not temperatures, and "All present" selects ONLY what a finished scan
  found (`PI.selectPresent` returns nothing without one; `PI.presentProblem` says why); the old "Panel firmware"
  tool stays until this one is checked on a real arena. The stopped read: pure logic + the read loop in
  `js/studio-panel-temps.js`.
  Gate on the 0xC2 feature `panel_diag` (bit 6; bit 5 is `psram_duty`). A panel on firmware without the query
  shows PE04 and the controller cannot tell, so the first read for a set of panel firmware asks (`ptPanelsKey`);
  positions the inventory reports empty are never asked. The display must be stopped: Read stops it, Repeat
  never does. A position that gives no valid reply is drawn as ✕ and the read goes on (bench arenas are often
  not fully populated); Repeat leaves out the positions that gave no reply to the last Read (`pt.skip`; only a Read decides, a panel that fails later is asked again and logged). After a failed query the loop sends STOP before the
  next one, but only after re-checking the gate (a run may have started). A multi-step Console operation that sends a STOP of its own makes `PT.displayGuard(session)` BEFORE its first request and sends its own requests inside `guard.own()`: the session counts display requests from every sender (`displayCommandCount`, `Wire.isDisplayCommand`; add a new display opcode there), and the STOP is skipped when anyone else moved the count or the page cannot count. Not written to run logs.
- **Analog In calibration (Console → Analog In tool).** The controller samples and stores the two points
  (0xA6, record version 2); `StudioAnalogIn.createCalFlow` drives discard → sample A → sample B → commit and
  shows the controller's own refusal text. Gate every calibration write on the `ai_cal` capability AND a
  version-2 record read on THIS connection; the Analog Out loopback method also needs feature bit 7
  `ai_cal_short_span` (commit with a method byte; driven-point commits go WITHOUT it, the frame every
  firmware knows). "Calibrated" is `valid !== 0` (the byte holds the method 1–3). Writes are advanced-only
  (`SAFE_BLOCKED_CMDS`), refused during a run, and Start stops the display first. Any Analog Out write
  restores the previous level (5000 mV = LED dark) and calls `Studio.ioTool.markStale('ao')`.
  An open calibration (`Studio.analogCalOpen()`, true from the first moment of Start) and a run exclude
  each other: `refuseOpenCalibration()` runs at the run entry points AND right before `runSequence`;
  Cancel during a run leaves Analog Out alone (`AI.cancelPlan`); Disconnect calls `Studio.analogCalClose()`
  first. The gates are pure (`AI.calBlocked` / `AI.checkBlocked`, fed by `aiCalGateState()`): add a new
  condition there, with a test. Sessions and checks carry their controller's address (`aiCalMine`). The record is
  read on every link-up (`Studio.refreshAnalogCal`, background lane) → `run_metadata.analog_cal`. "Save to
  repo" writes `rigs/<rig-id>/calibration/*.json`, the ONLY writable path under `rigs/`
  (`RIG_CALIBRATION_PATH` in js/studio-github.js).
- **Analog-in wire layer (sampler and Mode 4 input: no UI yet).** Sampler config 0x90 set / 0x91 get (decided
  2026-12-13; 0xB2–0xBF stay reserved for Qwiic), Mode 4 loop input = optional 13th trial-params byte. Feature
  bits: 2 `ai_sampler`, 3 `panel_reply_check`, 4 `mode4_input`, 7 `ai_cal_short_span` (8 is set aside for the
  per-panel reply table); gate each command on its bit. STATE kinds 16–19; kind 18 is backdated like kind 15.
- **Test display streams at the CONTROLLER's frame geometry** (0xCB rows × cols = fw
  `panel_count_per_frame`), not a fixed 20 panels. The mapping lives in `js/studio-stream-geometry.js`
  (Node-tested): figures are drawn on the rig's FULL arena grid (`activeArenaGeom()` = num_rows ×
  num_cols — NEVER installed-columns-only: G6_2x8of10's panels are physical columns 1–8), grid column
  c → firmware column c (only installed columns must fit), rig rows repeated up the frame; no 0xCB →
  the legacy 20-panel rule. Live Console sliders go through `liveSender()` (single-flight, latest
  wins) and pause during runs, ISP batches and post-mortems.

## Pattern Designer (`pattern_editor.html`)

Renamed from "Pattern Editor" (v0.10, 2026-07-04); the FILENAME stays `pattern_editor.html`
(bookmarks/links). It shares the Studio's GitHub settings via same-origin storage
(`studio_gh_pat` in sessionStorage/localStorage, `studio_gh_repo` + `studio_bench_id` in
localStorage) — no auth UI of its own. Repo layout: free-standing patterns in `patterns/`
(shared library) or protocol-colocated `protocols/<bench-id>/<proto>_patterns/`.

- **URL state:** `?arena=<config>` (validated via `getConfig`, applies + LOCKS the arena
  selector) and `?repo=owner/name` (validated via `StudioUrlState.isSafeRepo`, session-only
  override — never written to localStorage). Written back via `updateUrlState()`
  (replaceState) on arena change / pattern load. The Studio's top-bar **Patterns ↗** link
  builds this URL at click time from `Studio.currentRig.arenaConfig` + the stored repo.
- **File ops:** LOAD ▾ menu = Open local file… / Open from Library… (site
  `patterns/<config-lowercase>/MANIFEST.txt` via `window.PatternSet.parseManifestTxt`) /
  Open from Repo… (two-step picker: `patterns/` + every `*_patterns/` dir under
  `protocols/<bench-id>|shared/`). All three sources funnel into `loadPatternBuffer()`.
  ⇪ Save to Repo… = destination modal (library vs protocol) → `GH.directCommit` with an
  exists-check overwrite confirm.
- Classic deps added for this: `js/pattern-set.js`, `js/studio-url-state.js` (both
  dual-export; same files the Studio loads).
- **Pattern filenames must fit the controller's SD rules** (`PatternSet.checkSdFilename`, js/pattern-set.js):
  plain ASCII `[A-Za-z0-9._-]`, ends `.pat`, ≤ 63 characters (firmware 64-byte buffer), and keep
  ≤ 58 — a same-name re-upload is stored as `X001_<name>` and past 58 that cuts off `.pat`. The
  Designer keeps generated names short (`grat`/`star`/`edge`/`sine`/`offon`/`anim`, `rot`/`exp`/
  `trans`) and fits every saved/renamed name (`fitPatternFilename`: shortens the middle, keeps the
  arena prefix + color tag); the Studio refuses a bad name BEFORE sending bytes (`sdUploadOne`)
  and `sdLogicalName` strips `X001_`, so a re-upload shows as a duplicate. Upload opcode = 0x85.
- **Partial arenas (LAB-295) — three rules every view and helper follows.** (1) Angular pitch is
  the FULL circle: `PatternGenerator.getDegreesPerPixel(arena)` = 360 / (num_cols × px/panel)
  (G4_3x12of18 = 1.25°/px), never the installed width; the generators read the same
  `getArenaDimensions().circleCols`. (2) A partial PAT stores only the installed columns, in
  order: pattern block k = physical column `columns_installed[k]` (G6_2x8of10: block 0 = column 1
  = panels 2/12) — ThreeViewer `_getPatternColumnMap()`, the 2D `physicalPanelNumber()`, the icon.
  (3) 0° = straight ahead = the middle of the pattern (MATLAB `arena_coordinates`, Mollweide, the 2D
  azimuth axis). The icon draws math angles negated on the canvas (`toCanvas`; y points down).
  Hardware does NOT play partial G6 patterns yet (firmware ignores the panel mask) — LAB-296.
- **Multi-color G6 panels (v0.12, LAB-228) — color is a PANEL property, not a generation.**
  `js/panel-color.js` (classic dual-export, also read as `globalThis.PanelColor` by the ES-module
  viewers) is the ONLY place color logic lives: the layouts table (`g6-green` default,
  `four-color`, `red-ir-v0.4r2`, `red-ir-v0.4r1`), `bankAt(row, col) = 2·((row+1)%2)+(col%2)` in host
  coordinates (row 0 = bottom; `ROW_PARITY_FLIP = 1`, BENCH-VERIFIED 2026-09-29: host row 0 lights T2/T3
  because pat-encoder packs rows as 19−row — never "fix" it back to the spec's even/even), `applyOnOffColor`
  (the ONE recolor call at the end of `handleGenerate` — ON mix for ON pixels, OFF mix for OFF pixels,
  blend in between; generators stay monochrome; `applyOnColor` is the OFF=Dark special case), `paintCell`
  (2×2 cell brush), and `pixelCss`/`pixelHex` (mono = the legacy ramps byte for byte: 2D rounds,
  3D floors). Rules: every pixel color in every view goes through `PanelColor` (never add a new
  inline green ramp); NEVER write color into the `.pat` (header is full; the tag is LAB-229);
  never add a color generation/arena config; a layout change re-renders only (never rewrites
  frames); 3D color belongs to the physical LED (`py`, CCW-mirrored `px`, NO phase offset). URL:
  `?panel=<key>`, omitted for the default. Spec + recipe:
  `docs/development/pattern-designer-color-panels.md`.

## CI/CD Validation

Web calculations are validated against MATLAB reference data:
1. MATLAB generates `reference_data.json`
2. Copy to `data/` directory
3. GitHub Actions runs validation on push
4. Tolerance: 0.0001

## Panel Specifications

Standard panel generations:
- G3: 32mm width, 8x8 pixels (circle LEDs)
- G4: 40.45mm width, 16x16 pixels (circle LEDs)
- G4.1: 40mm width, 16x16 pixels (rotated rectangle LEDs)
- G6: 45.4mm width, 20x20 pixels (rotated rectangle LEDs)
Note: G5 is deprecated and no longer supported.

Arena radius formula: `cRadius = panelWidth / (tan(alpha/2)) / 2` where `alpha = 2*PI/numPanels`

### LED Specifications
- G4.1, G6 use SMD LED packages with rectangular shapes rotated 45° on the panel
- G3, G4 use circular LED visualization

## Arena 3D Viewer (`arena_3d_viewer.html`)

### Key Implementation Details
- Uses Three.js r182 with OrbitControls (ES6 modules)
- Renderer requires `preserveDrawingBuffer: true` for screenshot functionality
- LED meshes stored in `ledMeshes[]` array for efficient animation (color-only updates)
- Pattern rotation uses `state.phaseOffset` to shift pattern, not world rotation
- Controls disabled during auto-rotate for performance

### State Object
```javascript
state = {
    panelType: 'G6',      // G3, G4, G4.1, G6
    numCols: 12,          // panels around (from 2D editor URL params)
    numRows: 3,           // panels vertically
    activePanels: null,   // array of active column indices, null = all
    pattern: 'allOn',     // 'allOn', 'grating', 'sine'
    gratingPixels: 20,    // pixels on/off (must be integer divisor)
    sineWavelength: 120,  // wavelength in pixels (must be integer divisor)
    phaseOffset: 0        // current phase for rotation animation
}
```

### Pattern Constraints
- Grating and sine wavelengths must be integer divisors of total azimuth pixels
- This ensures patterns tile seamlessly around the arena
- Use `getIntegerDivisors()` to populate valid options

### Screenshot Filenames
Format: `arena_{gen}_{cols}c{rows}r_{pattern}[_stats]_{timestamp}.png`
Example: `arena_G6_12c3r_sine120_stats_2026-01-17T10-30-45.png`

### URL Parameters
- `gen`: Panel generation (G3, G4, G4.1, G6) - defaults to G6
- `cols`: Number of columns (panels around) - defaults to 10
- `rows`: Number of rows (panels vertically) - defaults to 3
- `active`: Comma-separated 0-based indices of active panels (omitted if all active)

When accessed from the Arena Layout Editor, all parameters are passed through. When accessed directly from the index page, defaults are used (G6, 10 columns, 3 rows, all active).

## TODO / Future Improvements

### Angular Resolution Display
The current 3D viewer shows "average" angular resolution, which is simply total field of view divided by number of pixels. This is not accurate because each pixel subtends a different angle depending on its position.

A proper implementation should:
- Calculate per-pixel angular resolution
- Show a histogram of resolution values
- Display min, max, and median resolution
- Consider both azimuth (constant) and vertical (varies with elevation) components

The azimuth resolution is constant (360° / total_azimuth_pixels), but vertical resolution varies based on viewing angle from center - pixels near the vertical center subtend smaller angles than those at the top/bottom edges.

### Icon Generator Arena Mapping
**Status:** ✅ FIXED as of 2026-02-02

The regex in `inferArenaFromPath()` was updated to handle partial arena names like `G6_2x8of10`:
```javascript
const arenaPattern = /G(6|4\.1|4|3)[_-](\d+)[x×](\d+)(?:of(\d+))?/i;
```

### Spherical Pattern Generation
**Status:** ✅ VERIFIED WORKING as of 2026-02-03

Detailed byte-for-byte comparison with MATLAB confirmed the JavaScript implementation is correct:
- `cart2sphere`, `sphere2cart`, and `rotateCoordinates` match MATLAB exactly
- All motion types (rotation, expansion, translation) with rotated poles produce identical output

**Bug Fix (2026-02-03):** A JavaScript falsy-value bug in the UI was causing `poleElevation = 0` to be silently converted to `-90`. The expression `parseFloat(value) || -90` evaluates to `-90` when value is `0` because `0` is falsy. Fixed by adding `parseFloatWithDefault()` helper using `Number.isFinite()`. Pattern Editor v0.9.7 now correctly handles Pole El = 0 and produces concentric rings matching MATLAB.

### Load Pattern Feature
The 3D viewer supports loading `.pat` files directly:

**Supported Formats:**
- G6: 17-byte header with "G6PT" magic, 20x20 panels, GS2 (binary) and GS16 (4-bit grayscale)
- G4: 7-byte header, 16x16 panels, subpanel addressing

**UI Controls:**
- "Load .pat File" button opens file picker
- Pattern info displays filename, dimensions, frames, grayscale mode
- Frame slider scrubs through multi-frame patterns
- Play/Pause button with FPS dropdown (5, 10, 15, 20, 30 FPS)
- "Clear Pattern" button returns to synthetic patterns

**Implementation Files:**
- `js/pat-parser.js` - Pattern file parser module (use `PatParser.parsePatFile()` method)
- Pattern loading integrated into `arena_3d_viewer.html`

## Pattern Validation

### Programmatic Testing
Use `window.testLoadPattern(url)` for automated pattern validation:

```javascript
// In browser console or via Claude Chrome extension
await testLoadPattern('/test_patterns/grating_G6.pat');
// Logs: Generation, dimensions, frames, grayscale mode
// Returns true if load succeeded
```

### Verification Checklist
After loading a pattern, verify in console output:
- ✓ Generation detected correctly (G6 vs G4)
- ✓ Panel dimensions match expected (20×20 for G6, 16×16 for G4)
- ✓ Total pixels = rows × cols × panelSize²
- ✓ Frame count matches expected
- ✓ Pixel values in valid range (0-1 for GS2, 0-15 for GS16)

### Orientation Verification
Patterns should display with:
- Row 0 at bottom (not flipped vertically)
- Column 0 at correct azimuth position
- Gratings aligned properly (vertical stripes appear vertical)

Use corner marker test patterns to verify:
```javascript
// Bottom-left corner should be brightest
console.log('Pixel (0,0):', patternData.frames[0][0]);
console.log('Pixel (0,max):', patternData.frames[0][totalCols-1]);
```

## Browser Testing with Claude Chrome Extension

The Claude in Chrome extension enables automated browser testing without manual interaction.

### Setup
1. Start local HTTP server: `python -m http.server 8080`
2. Use Chrome extension tools to navigate and interact

### Available Tools
| Tool | Purpose |
|------|---------|
| `tabs_context_mcp` | List open tabs |
| `navigate` | Go to URL |
| `read_page` | Get page content |
| `javascript_tool` | Execute JS in page context |
| `read_console_messages` | Get console output |
| `computer` (screenshot) | Capture visual state |

### Testing Workflow

**1. Navigate to test page:**
```
navigate to http://localhost:8080/arena_3d_viewer.html
```

**2. Execute test JavaScript:**
```javascript
// Load pattern
await testLoadPattern('/test_patterns/grating_G6.pat');

// Verify playback controls
document.getElementById('frameSlider').max;
document.getElementById('playPauseButton').textContent;
```

**3. Capture and verify screenshot:**
- Take screenshot with `computer` tool (action: screenshot)
- Use Read tool to view screenshot image
- Verify UI elements render correctly

**4. Check console for errors:**
- Use `read_console_messages` to check for JavaScript errors
- Verify pattern validation output

### Example Test Session
```
1. Start server: python -m http.server 8080
2. navigate → http://localhost:8080/arena_3d_viewer.html
3. javascript_tool → await testLoadPattern('/test_patterns/grating_G6.pat')
4. read_console_messages → verify no errors, check pattern info
5. computer screenshot → capture visual state
6. Read screenshot → verify pattern displays correctly
```

### UI Element IDs for Testing
| Element | ID | Purpose |
|---------|-----|---------|
| Pattern load button | `loadPatternBtn` | Trigger file picker |
| Pattern info display | `patternInfo` | Shows loaded pattern details |
| Frame slider | `frameSlider` | Multi-frame navigation |
| Frame label | `frameLabel` | Current frame display |
| Play/Pause button | `playPauseButton` | Playback control |
| FPS dropdown | `fpsSelect` | Playback speed |
| FOV slider | `fovSlider` | Camera field of view |
| Clear button | `clearPatternBtn` | Reset to synthetic patterns |

### Testing Gotchas

**Browser Caching with GitHub Pages:**
- GitHub Pages and browser caching can prevent updated JS files from loading
- Symptoms: "X is not defined" errors for recently added exports/functions
- Solutions:
  - Hard refresh: Ctrl+Shift+R (Windows/Linux) or Cmd+Shift+R (Mac)
  - Clear browser cache for localhost:8080 or GitHub Pages domain
  - Add cache-busting query params: `<script src="file.js?v=2">`
  - For local testing, use `python -m http.server` with hard refresh
- Always verify changes are visible in browser DevTools → Sources tab before debugging

**CRITICAL: ES6 Module Import Failures are Catastrophic:**

When an ES6 `import` statement fails, the **entire** `<script type="module">` block stops executing. This is different from regular script errors - there's no partial execution.

**How this breaks the Pattern Editor:**
1. Developer adds new import: `import { newFunction } from './module.js'`
2. Developer adds `newFunction` to module.js exports
3. Local testing works (fresh files loaded)
4. Push to GitHub
5. GitHub Pages serves **cached old** module.js (without new export)
6. Import fails silently → entire module stops → arena dropdown empty, no events attached

**Symptoms:**
- Arena dropdown is empty (most obvious)
- No JavaScript functionality works at all
- Console shows: `SyntaxError: The requested module does not provide an export named 'X'`

**Prevention rules:**
1. **Never add new imports without testing on GitHub Pages** after deployment
2. **Wait for cache to clear** (or use hard refresh) before declaring success
3. **Test Pattern Editor loads** after any change to shared modules (icon-generator.js, pat-parser.js, arena-configs.js)
4. **If adding new exports to shared modules**, consider whether they're truly needed in the importing file

**Recovery:**
- Remove the failing import
- Push fix immediately
- Hard refresh on GitHub Pages to verify

## Pattern Editor 3D Viewer Rules

**CRITICAL: The 3D viewer MUST fully rebuild its geometry whenever the arena configuration changes or a new pattern is loaded.** This means:

1. **Arena config changes** (dropdown selection, pattern load auto-detect) → call `threeViewer.reinit(config, specs)` to rebuild all panel/LED geometry
2. **`_buildArena()` must NEVER reset the camera position** — only the initial `init()` call sets the camera to top-down. Rebuilds preserve the user's current view.
3. **Track which arena config the 3D viewer was last built with** using `threeViewerArenaConfig`. Compare on every `init3DViewer()` call and reinit if stale.
4. **If `init()` fails** (scene is null), destroy the viewer and retry on next attempt — never leave a half-initialized viewer that silently ignores all controls.
5. **CSHL G6_2x10 previews intentionally omit physical panels 8 and 18.** They
   are the two rows of zero-based column 7 in G6 row-major numbering. Keep this
   visual-only in `ThreeViewer`: do not mutate `columns_installed`, the 200×40
   pattern address map, or configured arena statistics. Partial G6_2x8of10 and
   other arena shapes must remain unchanged.

These rules prevent stale geometry bugs where the 3D viewer shows an old arena after config changes.

Shared LED glow architecture, tuning, performance budget, and reuse checklist:
`docs/development/three-viewer-led-glow.md`.

## Pattern Editor Migration Plan

The Pattern Editor is being developed in phases. The full migration plan is saved at:

**Plan file:** `~/.claude/plans/fuzzy-waddling-harbor.md`

This plan covers:
- Two-pane layout (tools left, viewer right)
- Tool tabs: Generate, Frame to Pattern, Combine
- Viewer tabs: Grid/Edit, 3D, Mercator, Mollweide
- Frame clipboard for capturing and sequencing frames
- 7 implementation phases over ~6-7 weeks

**Current status:** Pattern Editor v0.9 complete. All major features implemented: Grid/Edit mode, 3D viewer, pattern generation, tabbed clipboard (frames/patterns), frame animation mode, sequence builder, pattern combiner. Pending: MATLAB reference validation, manual testing, polish.

### Testing Required (Next Session)

The following UI improvements were made on 2026-02-02 and need testing on GitHub Pages:

1. **Pattern Editor v0.9**:
   - [ ] GENERATE button visually larger and bolder
   - [ ] Clipboard tabs switch between Frames and Patterns view
   - [ ] "↓ Frame" capture button works, switches to Frames tab
   - [ ] "↓ Pat" capture button works, switches to Patterns tab
   - [ ] Clipboard clears when arena dropdown changes
   - [ ] Clipboard clears when arena unlocked (with confirmation)
   - [ ] Animate tab mode toggle works (Frame Shifting vs Frame Animation)
   - [ ] Frame Animation: "Add All Clipboard Frames" populates sequence
   - [ ] Frame Animation: Preview button generates pattern
   - [ ] Frame Animation: Save .pat downloads file
   - [ ] Image tab shows placeholder

2. **Icon Generator v0.9** (was v0.8):
   - [x] No arena dropdown visible (removed)
   - [x] Loading `G6_2x10_*.pat` file shows "✓ Detected: G6 (2×10)"
   - [x] Loading file without arena in name shows error AND manual dropdown
   - [x] Manual arena dropdown allows selection when auto-detect fails
   - [ ] "Select Folder..." button opens folder picker
   - [ ] Selecting folder with .pat files loads them with arena from folder name
   - [x] Test patterns still work (use G6_2x10 default)

**GitHub Issue:** [#6 - additional web tools for making patterns](https://github.com/reiserlab/webDisplayTools/issues/6)

## Experiment Designer

### Architecture (v0.9 — 2026-04-10)
- 3-zone layout: settings panel (280px left), editor with tab bar (flex right), filmstrip with lane view (bottom)
- Single `<script type="module">` importing from `js/arena-configs.js`, `js/protocol-yaml.js`, `js/plugin-registry.js`
- Data model: `experiment` object with `experiment_info`, `arena_info`, `rig_path`, `plugins[]`, `experiment_structure`, phases with `commands[]`, and `conditions[]` with `commands[]`
- Undo/redo: snapshot-based history stack (JSON.stringify/parse of `experiment`, max 50 entries)

### Shared Modules
- **`js/protocol-yaml.js`** — YAML parser (`simpleYAMLParse` with inline comment stripping), v1/v2 generators, string helpers. Dual-export (window.ProtocolYAML + ES6 module). Used by HTML, both test files.
  - `yamlStr(str)` — double-quotes strings for YAML
  - `yamlPath(str)` — single-quotes paths (no escape sequences, safe for Windows backslashes)
- **`js/plugin-registry.js`** — Built-in plugin definitions (LEDControllerPlugin: 7 commands, BiasPlugin: 7 commands incl. connect), controller command definitions (6 commands), lookup functions for dropdown population. Dual-export.
  - Plugin config fields use `rigDefined: true` for fields already in rig YAML (ip, port) — these are NOT auto-included in exports
  - `createPluginEntry()` skips fields with empty string defaults

### Data Model (v2 commands)
Conditions and phases use **command arrays** as the primary data model:
```javascript
condition = {
    id: "string",
    commands: [
        { type: "plugin", plugin_name: "camera", command_name: "getTimestamp" },
        { type: "controller", command_name: "trialParams", pattern: "...",
          duration: 10, mode: 2, frame_index: 1, frame_rate: 10, gain: 0 },
        { type: "wait", duration: 3 },
        { type: "plugin", plugin_name: "backlight", command_name: "setRedLEDPower",
          params: { power: 5, panel_num: 0, pattern: "1010" } },
    ]
}
phase = { include: true/false, commands: [ ...same format... ] }
experiment.plugins = [
    { name: "backlight", type: "class", matlab: { class: "LEDControllerPlugin" }, config: { ... } },
    { name: "camera", type: "class", matlab: { class: "BiasPlugin" }, config: { ... } }
]
experiment.rig_path = "./configs/rigs/test_rig_1.yaml"
```
Helper functions: `cmdFindTrialParams(commands)`, `condGetDuration(cond)`, `condGetPattern(cond)`, `phaseGetDuration(phase)`.

**Duration formula**: `max(trialParams.duration, sum_of_waits)` — shows the actual wall-clock time. If waits exceed trialParams duration, the condition runs longer than the pattern display (visible to the user as a mismatch).

**Shared command helpers** (used by Commands tab, Table view, and phase editor):
- `buildAddCommandOptions()` — returns HTML `<option>`/`<optgroup>` string for add-command dropdowns
- `createCommandFromSelectValue(value)` — parses `"controller:trialParams"` / `"wait:wait"` / `"plugin:backlight:setRedLEDPower"` into a command object
- `createPluginCommand(pluginName, commandName)` — builds plugin command with default params from registry schema

### YAML Export (v2)
- Generates protocol v2 via `generateV2Protocol()` from `js/protocol-yaml.js`
- `rig:` field replaces inline `arena_info`
- **All string values use single quotes** via `yamlPath()` — pattern filenames, paths, plugin string params — prevents Windows backslash escape issues
- **Empty optional plugin params are omitted** — e.g., an empty `pattern` field is not exported (would cause MATLAB errors)
- **Plugin param types respected**: input handlers consult `getCommandParams()` schema — string-typed params like `pattern: "1010"` are kept as strings, not coerced to numbers
- `plugins:` section lists enabled plugins with class/config — only user-set config values are exported (empty = omit)
- Conditions export full command arrays including plugin commands with params
- Phases export command arrays directly

### Editor Tabs
Two tabs in the right panel, both views of the same data model:
1. **Commands** (was "Visual" in v0.6) — Command card editor with color-coded cards (green=controller, gray=wait, blue=plugin), inline field editing, "Add Command" dropdown, up/down reorder arrows, delete buttons
2. **Table** — Fully editable spreadsheet view with collapsible sections, inline field editing, add/move/delete commands, condition reorder/remove, Expand All/Collapse All buttons

### Bottom Filmstrip + Lane View
The bottom timeline area is a unified scroll container:
- **Block strip**: Colored blocks (green=condition, gray=phase, dark=ITI) with drag-to-reorder conditions
- **Lane view**: Always-visible SVG showing controller spans (green bars), plugin events (blue dots), and wait bars (gray) across all blocks
- **Fixed lane labels**: Left column (70px) with lane names stays visible during scroll
- Block strip and lane SVG share the same scroll parent for perfect alignment
- Block widths use `Math.max(48, duration * pxPerSecond)` — lane SVG must match this + account for 2px CSS gap between blocks
- Clicking any filmstrip block switches to the Commands tab

### Undo/Redo System (v0.9)
- **Snapshot stack**: `undoStack[]` and `redoStack[]` store `JSON.stringify(experiment)` snapshots (max 50)
- **`saveSnapshot()`**: Called before every mutation. Pushes current state to undoStack, clears redoStack.
- **`_restoring` guard**: Boolean flag set during `restoreSnapshot()` (wrapped in try/finally). Prevents focus events on re-rendered inputs from calling `saveSnapshot()` and clearing the redo stack.
- **Selection clamping**: `restoreSnapshot()` clamps `selection.index` to valid bounds after restoring, since the restored state may have fewer conditions.
- **Text inputs**: Snapshot on `focus` (not `input`) — one undo step per field visit, not per keystroke. Browser native Ctrl+Z still works inside inputs.
- **Reset button**: Clears conditions/phases/plugins to defaults, keeps settings (experiment_info, arena, rig_path). Clears both undo/redo stacks. Shows confirm dialog.
- **Keyboard**: Ctrl+Z/Cmd+Z (undo), Ctrl+Y/Cmd+Y/Ctrl+Shift+Z (redo) — only fires when focus is not in INPUT/TEXTAREA/SELECT.

**When adding new mutation sites**: Always call `saveSnapshot()` before the mutation. For new text inputs, add a `focus` event listener that calls `saveSnapshot`.

### Key Implementation Notes
- **Must use `<script type="module">`** to import shared modules
- Mode 2 (Constant Rate): `gain` fixed at 0, `frame_rate` editable
- Mode 4 (Closed-Loop): `frame_rate` fixed at 0, `gain` editable
- `handleTrackClick` calls `switchEditorTab('commands')` then `renderEditor()` — always shows Commands tab on block click
- `computeLaneData()`: trialParams fires controller autonomously (doesn't advance clock), wait advances clock, plugin commands are instantaneous
- **Phase initialization must deep-clone**: `{ include: false, commands: JSON.parse(JSON.stringify(DEFAULT_PHASE.commands)) }` — shallow spread shares the commands array reference
- Plugin config uses `setPluginConfig()` helper that deletes empty values and removes config object when empty

### Related Files
- `experiment_designer.html` — Main tool (v0.9)
- `experiment_designer_quickstart.html` — Step-by-step guide (v0.9)
- `js/protocol-yaml.js` — Shared YAML parser/generator (added `yamlPath`)
- `js/plugin-registry.js` — Plugin definitions + command schemas (BiasPlugin: connect command added)
- `tests/test-protocol-roundtrip.js` — 137 CI checks (10 suites, v1+v2 + bug regression)
- `tests/generate-roundtrip-protocol.js` — YAML + manifest generator for MATLAB
- `tests/fixtures/v2_*.yaml` — V2 YAML test fixtures from maDisplayTools
- `docs/development/experiment-designer-v06-testing.md` — Manual testing checklist
- `docs/development/protocol-roundtrip-testing.md` — Roundtrip testing architecture
- GitHub Issues: [#33](https://github.com/reiserlab/webDisplayTools/issues/33), [#53–60 closed](https://github.com/reiserlab/webDisplayTools/issues?q=is%3Aissue+is%3Aclosed) (tooltips, bugs, undo/redo, connect cmd, param backfill)

### Testing & Validation (v0.9)

**Automated:** `node tests/test-protocol-roundtrip.js` — 137 checks across 10 suites (v1+v2 parse/generate roundtrips + bug #55-58 regressions). Run after any change to `protocol-yaml.js` or the data model.

**Manual testing checklist (import a v2 YAML like `full_experiment_test.yaml` to populate):**

Phase independence:
- [ ] Edit pretrial commands → intertrial/posttrial must NOT change
- [ ] Each phase independently editable with different commands

Plugin commands:
- [ ] Adding `setRedLEDPower` shows power, panel_num, pattern fields with defaults
- [ ] Adding `turnOffLED` shows NO parameter fields
- [ ] Plugin params appear in exported YAML

YAML export:
- [ ] Paths use single quotes (check with Windows-style path like `C:\Users\lab\patterns`)
- [ ] `critical` does NOT appear in backlight config
- [ ] Camera ip/port/frame_rate/video_format NOT in export unless user-set
- [ ] Backlight port NOT in export unless user-set

Table view:
- [ ] All fields editable inline (duration, mode, FR/gain, pattern, plugin params)
- [ ] Add Command dropdown works for conditions and phases
- [ ] Up/down arrows reorder commands
- [ ] Up/down arrows in section headers reorder conditions
- [ ] X button removes conditions (only when >1)
- [ ] Expand All / Collapse All buttons work

Filmstrip + lane view:
- [ ] Clicking a block switches to Commands tab
- [ ] Lane view labels stay fixed on left during scroll
- [ ] Lane SVG aligns with blocks above (check across zoom levels)
- [ ] White separator lines in gaps between blocks
- [ ] Zoom in/out and Fit update both blocks and lanes
- [ ] Selected block highlighted in lane view

**Known issues from 2026-04-08 session:**
- **Last-block lane alignment**: Minor drift may still be visible at certain zoom levels on the last block. Root cause was `totalWidth` not accounting for min-width clamping (`Math.max(48, ...)`) — fixed, but may need further tuning with complex experiments.
- **GitHub Pages caching**: After pushing, the arena dropdown appeared empty until hard refresh (`Cmd+Shift+R`). This is the standard ES6 module caching issue — always hard refresh after deploy.
- **CSS `content: '\u2807'` escape**: Unicode escapes in CSS `content` property rendered as literal text on some browsers. Fixed by using the literal character `⠇` instead.
- **Filmstrip delete button removed**: Was too easy to accidentally delete a condition when double-clicking to select. Conditions can now only be removed from the Table view or the Commands tab's "Remove" button.
- **Phase shallow copy bug**: `{ ...DEFAULT_PHASE }` shares the `commands` array reference between pretrial/intertrial/posttrial. Must use `JSON.parse(JSON.stringify(...))` for deep clone.
- **Visual editor first-click alert**: The table view's `.btn-row-delete` class overlapped with visual editor delete buttons, causing a "Phase 3" alert on first click. Fixed by giving visual editor buttons a separate `.cmd-delete-btn` class.

## v3 Experiment Designer — D4 Cross-Library Import

`experiment_designer_v3.html` (the v3 editor) lets a user open a **second** v3
protocol YAML and copy selected conditions — with the anchors and plugin
declarations they transitively depend on — into the currently-loaded protocol,
preserving comments/aliases. This is "D4" (the library-copy feature). The v3
editor's general architecture lives in the handoff docs (see below); this section
documents D4 specifically.

### Module split
- **`js/v3-import.js`** (new in D4) — the cross-doc substrate + staging buffer +
  commit pipeline. **Dual-export** (window global `V3Import` + ES named exports +
  CommonJS for tests), mirroring `js/protocol-yaml-v3.js`.
- **`js/protocol-yaml-v3.js`** — D4 added node-based inserters
  `ensureTopLevelSection`, `docInsertConditionNode`, `docInsertVariableNode`,
  `docInsertPluginNode` (preserve comments/aliases, unlike the JS-object-building
  `docInsertCondition`).

### v3-import.js API (what the UI drives)
- **Primitives:** `collectAliasReferences`, `resolveAlias` (via
  `alias.resolve(doc)` — **not** name lookup), `cloneNodeAcrossDocs` (one shared
  `aliasRewriteMap`), `yamlNodeStructuralEquals` + `sortedJson` (recursive key
  sort, used only on the plugin-merge path).
- **Staging:** `createStagingBuffer` (duplicate-anchor preflight; filename-derived
  prefix), `addToStaging` (visited-set transitive anchor closure + per-batch
  dependency registry), `removeFromStaging`, `setStagingPrefix` (recompute planned
  names; per-item overrides persist), `setItemTargetName`, `setAnchorPlannedName`,
  `setPluginPlannedName`, `refreshStagingValidation`, `commitStaging`.

### The anchor/plugin asymmetry (the core product rule)
- **Anchors namespace by default** (`&dur_short` → `&prefix__dur_short`). They're
  data aliases — safe to prefix.
- **Plugins MERGE by default** when `matlab.class` + `config` match (identity =
  all plugin fields except `name`, plus same `rig` when both are config-less);
  namespace only on mismatch. Plugins are runtime resources (cameras, controllers)
  — duplicating one is a real runtime bug. The built-in `log` plugin is always
  left as-is.
- Imported nodes are **comment-stamped** `# imported from <source>` for provenance.

### `commitStaging` contract (important for UI wiring)
- **Atomic:** validates first (throws `V3ImportError` `COMMIT_BLOCKED` with
  `.blocking`), snapshots `yours._doc.toString()`, and rolls back on any
  mid-commit throw (`COMMIT_FAILED`). All-or-nothing.
- **Does NOT call `pushUndo`** — the UI wrapper does, once, so the whole batch is
  a single undo step. Validate *before* `pushUndo` so a blocked attempt leaves no
  spurious undo entry; on a `COMMIT_FAILED` throw, `undoStack.pop()` (nothing
  changed).
- Handles bare-ref appending internally when `staging.addBareRefs` is true.

### Import-mode UI (in `experiment_designer_v3.html`)
- `enterImportMode` / `exitImportMode` / `commitImport` swap the three-zone layout:
  `#libraryZone` → "yours" locked, `#sequenceZone` → read-only "import source"
  pane, `#inspectorZone` → staging-item detail / source preview. A top
  `#importBanner` carries the editable prefix, staged count, "append bare refs"
  toggle, and Cancel/Commit.
- **`renderConditionList(listEl, conditions, opts)`** is the shared row renderer
  extracted from `renderLibrary`; reused by the locked "yours" pane and the
  read-only "theirs" pane. `opts`: `getUsage`, `isSelected`, `onRowClick`,
  `extraButtons`, `draggable`, `rowClass`, `emptyText`.
- **Locking (D4 design fix #8):** every target-doc mutation entry point guards on
  `if (importMode) return` **and** the controls are disabled on enter — never a
  global `pushUndo` suppression (commit itself pushes the one snapshot). When
  adding a new mutation handler to the v3 editor, **add an `importMode` guard.**
- Entering import mode must **not** `setDirty(true)` (cancelling mutates nothing);
  only a successful commit does. The `beforeunload` guard fires on `dirty ||
  importMode`.

### Tests + scope
- `tests/test-protocol-roundtrip-v3.js` suites **N1–N10** cover the whole
  substrate in Node (no browser). Run `pixi run test` after any `v3-import.js` or
  `protocol-yaml-v3.js` change.
- **Out of scope for D4 v1** (design §12): sequence/block-membership import,
  multi-doc YAML streams, pattern-path validation, a per-anchor "merge with
  existing" toggle. Imported conditions are *runnable* (bare ref appended), not
  behaviorally identical to how the sibling ran them.
- Authoritative docs: `docs/development/v3-d4-design.md` (rev 3),
  `docs/development/v3-d4-implementation-handoff.md`,
  `docs/development/v3-d4-design-reviews.md`.

## v3 Experiment Designer — Rig-Aware Plugins (#91) + #89 import fix

`experiment_designer_v3.html` (v0.21+) reads the **rig YAML** the user picks via
Settings → Rig → Browse… and uses its `plugins:` block to drive the plugin UI, and
D4 import binds **canonical** rig plugin names instead of prefixing them (closes #89).

### The rig→class mapping (in `js/plugin-registry.js`, pure, no YAML dep)
- `WELL_KNOWN_RIG_PLUGIN_NAMES = ['backlight', 'camera', 'temperature']` — the
  canonical rig plugin names. The DAQ thermometer's registry key is **`temperature`**
  (class `DAQThermometerPlugin`), matching the rig + experiment YAML — adding it in the
  designer produces `name: temperature` so the rig's config inherits (name-based match).
  Fixed 2026-06-11 (reported by Lisa F.): it used to be keyed `thermometer`, which
  exported as `name: thermometer` and silently broke config inheritance. The legacy
  `thermometer` rig key is still tolerated (`RIG_PLUGIN_KEY_MAP`/`TYPE_MAP` map it to
  the `temperature` built-in). v3 command lookup is by `matlab.class`, so import is
  name-agnostic regardless.
- `mapRigPluginToBuiltin(rigKey, rigType)` — **tolerant**: match the well-known
  KEY first (`RIG_PLUGIN_KEY_MAP`), then a normalized `type` (`RIG_PLUGIN_TYPE_MAP`,
  handles `"LED Controller"`, `"Bias"`/`"BIAS"`), else `null` ("unknown plugin type").
- `deriveRigPlugins(rigData)` → `{ plugins:[{key,enabled,type,builtinName,matlabClass,mapped}], unmapped }`.
  Never throws on null/partial input.
- `diffRigVsProtocol(derived, experiment.plugins)` → `{ unsupported, unused }`,
  **name-based** (a plugin's declared name must equal the rig key to inherit config).
- `createPluginEntry(builtinName, overrideName)` — the optional override lets a rig
  plugin be added under its canonical rig key (e.g. `temperature`) while reusing the
  built-in's class/defaults. `rigDefined` fields (ip/port) already have empty defaults,
  so rig-added plugins come out **config-less** by design.

### Rig YAML entry point
- `parseRigYAMLText(text)` in `js/protocol-yaml-v3.js` — thin `YAML.parse` wrapper;
  malformed/non-mapping input throws a clean `V3ParseError('RIG_PARSE_ERROR')`. The
  HTML imports this because it doesn't import the `yaml` package directly.

### HTML wiring
- Module state `loadedRig = { path, derived }`; `rigIsCurrent()` gates everything on
  `loadedRig.path === experiment.rig_path` (a manual path edit makes it stale → ignored).
- The Browse handler is `async` (reads `await f.text()`), then **must call
  `renderSettings()` itself** — `onRigEdit` doesn't re-render on success and re-picking
  the same path is a no-op there.
- Add-plugin dropdown option values are namespaced: `rig:<key>` (canonical add) vs
  `registry:<builtinName>`. `onAddPlugin(value)` parses the prefix.
- Mismatch warnings render **inline in Settings → Plugins** (only when `rigIsCurrent()`).

### #89 — canonical import binding (in `js/v3-import.js`)
- `_computePluginAction()` has a **canonical-name branch at the top**: if the source
  plugin name is in `WELL_KNOWN_RIG_PLUGIN_NAMES` or `staging.rigPluginNames`, never
  prefix — merge into an existing same-named target plugin, else add under the
  canonical name (`{ action:'add', canonical:true }`). The well-known names are an
  **always-on baseline**, so #89 is fixed even when no rig is loaded.
- `createStagingBuffer(src, file, { rigPluginNames })` threads extra loaded-rig names
  (the HTML passes them from `loadedRig` when `rigIsCurrent()`).
- A `canonical` entry is **non-renamable** — `setPluginPlannedName` and
  `setStagingPrefix` skip it; the import inspector renders "→ binds to rig plugin X".
- **When adding a new entry-point that prefixes plugin names, route through the
  canonical-name check** so #89 doesn't regress.

### Tests
- `tests/test-protocol-roundtrip-v3.js` suites **N12** (rig parse + tolerant map +
  `diffRigVsProtocol`, using `tests/fixtures/rigs/*`) and **N13** (#89 canonical
  import binding). Existing **N9** was updated to assert `camera` is added unprefixed.

## Planning Best Practices

### Project Size Assessment

Before starting work, assess whether the request is a **big project** or a **small task**:

**Small tasks** (no formal planning needed):
- Single file changes
- Bug fixes with clear scope
- Adding a single feature to existing code
- Documentation updates
- Running tests or validation

**Big projects** (use EnterPlanMode):
- Multi-file changes across different modules
- New features requiring architecture decisions
- Implementing multiple related features
- Refactoring that touches >3 files
- Work estimated to take >30 minutes of focused effort

### Parallel Agent Strategy

When a big project involves **multiple independent features**, evaluate whether they would benefit from parallelization:

**When to parallelize:**
- Features don't depend on each other's output
- Each feature can be tested independently
- Different expertise areas (e.g., frontend + backend + tests)

**How to coordinate parallel agents:**
1. Create a shared plan document outlining the work split
2. Launch agents simultaneously with clear scope boundaries
3. Use the TodoWrite tool to track progress across agents
4. Merge results and resolve any integration issues

**Example: Implementing 3 independent features**
```
Agent 1: Implement feature A (generator module)
Agent 2: Implement feature B (viewer module)
Agent 3: Write tests for both A and B
```

### Codebase Exploration

When starting a new task or entering plan mode, consider using **parallel Explore agents** to efficiently understand the codebase:

- **Use 1 agent** when the task is isolated to known files or making a small targeted change
- **Use 2-3 agents in parallel** when:
  - The scope is uncertain or spans multiple areas
  - You need to understand existing patterns before planning
  - Multiple subsystems are involved (e.g., parser + encoder + viewer)

**Example parallel exploration:**
```
Agent 1: Search for existing pattern generation implementations
Agent 2: Explore viewer integration patterns
Agent 3: Investigate testing/validation approaches
```

Launch all agents in a single message with multiple Task tool calls for maximum parallelism. This significantly reduces planning time for complex tasks.

## Close Session Protocol

When the user says **"close session"**, enter plan mode and prepare documentation updates:

1. **Summarize session work**
   - List files modified/created
   - Describe features added, bugs fixed, or refactors completed

2. **Review CLAUDE.md for updates**
   - New testing patterns or best practices discovered
   - Browser quirks or gotchas encountered
   - New utility functions that should be documented
   - Any corrections to existing documentation

3. **Review maDisplayTools docs/G4G6_ROADMAP.md for updates**
   - This is the unified roadmap for both MATLAB and web tools
   - Add a one-line entry to the changelog table in `G4G6_ROADMAP.md`
   - Append detailed session notes to `G4G6_ROADMAP_SESSIONS.md`
   - Mark completed tasks as done
   - Add any new issues discovered during the session
   - Note deferred items or future improvements identified

4. **Present plan for approval**
   - Show all proposed documentation changes
   - Wait for user approval before making edits

5. **After approval**
   - Make the documentation updates
   - Optionally offer to create a git commit summarizing the session
