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

**⚠ Prettier is scoped to `**/*.js` ONLY — never run `prettier --write` on the `*.html` tools.** The `format`/`format-check` tasks target JS by design. The HTML tools are hand-formatted; their embedded `<script>` blocks do NOT match Prettier's HTML-indentation rules, so `prettier --write some_tool.html` reflows the entire file (e.g. ~8,800-line churn on `experiment_designer_v3.html`). Edit HTML by hand and match the surrounding style. (No CI workflow runs Prettier, so a stray HTML format won't be caught automatically.)

### Shared Modules

Some JavaScript modules are shared between multiple tools and must support different loading patterns:

**Arena Session — the single connection broker** (`js/arena-session.js`, Stage A of the Arena Studio unification):
- Owns ONE `ArenaLink` + ONE `ArenaRunner` per page and multicasts the link callbacks (`log`/`error`/`disconnect`) to subscribers via `on(event, fn)`. Run mechanism: `runTrial` / `runSequence` / `stop` / `running`; lifecycle: `connect` / `disconnect` / `connected` / `send`. Page-wide singleton via `ArenaSession.shared()`.
- **Must stay a classic `<script src>` module** (window-global + CommonJS dual-export, **no bare ES `export`**), loaded AFTER `arena-wire-g6.js` / `arena-link.js` / `arena-runner-g6.js` and BEFORE any `<script type="module">` that reads `window.ArenaSession`. This keeps Connect/STOP/run-state alive even if a stale ES-module import fails (the catastrophic-cache gotcha) — never move connection ownership into the module block.
- **Link lanes + read buffer (`js/arena-link.js`, 2026-10-07):** the port opens with a 1 MiB `bufferSize` (Chrome's 255-byte default loses bulk bytes or ends in "Break received" on macOS), and sends have two FIFO lanes: `{ background: true }` waits while any foreground send is queued. Connect-time sweeps and prefetches (GET_PATTERN_INFO frame counts, picker thumbnails) MUST use the background lane. Nothing on the wire is preempted, so a background bulk read must stay small (thumbnails: `PatPreview.liveFetchVerdict`, ≤ 1 MiB). A bulk body fails after `idleTimeoutMs` (5 s) without a byte instead of waiting out `timeoutMs`. Tests: `tests/test-arena-link.js`, `tests/test-studio-link-priority.js`.
- **Pattern files and the SD archive are read in blocks on macOS (`session.readPatternFile`, `session.readSdArchive`, 2026-12-21):** Chrome's Web Serial on macOS reads the port in a tty mode whose kernel input queue holds about 1 KB and drops what does not fit, whatever `bufferSize` is. A raw stream from the controller (0x84 pattern download, 0x8A SD archive) loses bytes there: next to 0xFF they read as "Break received" and the link closes, elsewhere the download is silently short. Python tools do not see it. With firmware feature bit 13 (`pattern_block_read`) a file is read with GET_PATTERN_BLOCK 0x8C: one framed reply of at most 184 data bytes per request, each naming its index, offset and the card's pattern-list generation; a mismatch or a generation change stops the read. Indexes 0xFF00 / 0xFF01 are the card's MANIFEST.bin / MANIFEST.txt, so `readSdArchive` reads both manifests and every pattern by blocks and builds the ZIP itself (`Wire.buildSdArchiveZip`), byte for byte the firmware's 0x8A archive (same content hash on every host). `session.usesBlockReads()` decides: only on a host that loses stream bytes (macOS; Windows and Linux keep the faster streams) and only with the firmware feature, asked once per connection through 0xC2; never probe the 0x8C opcode (old firmware shows an error on the arena). `localStorage['arena.blockReads'] = 'on' | 'off'` overrides the host choice for bench tests. No page calls `sendBulkRead` itself (pinned in `tests/test-studio-link-priority.js`). New controller-to-browser traffic must be framed replies, one per request. Tests: `tests/test-pattern-block-read.js`, `tests/test-studio-link-priority.js`; the ZIP layout is tied to the firmware by a shared sample hash (firmware `tests/test_pattern_block.py`).
- **Boot gate (`ArenaSession.enableBootGate()`, opt-in; the Studio turns it on):** after a reset the controller is silent for seconds, then scans its panels (firmware with 0xC2 feature bit 12 reports it: GET_PANEL_INVENTORY flag `BOOT_SCAN_PENDING` 0x20). With the gate on, `connect()` / `reconnect()` **resolve only when the controller is ready**; until then the session is *starting* (`connected` false: startup never announces a connected session, though `'state'` can fire, for example on `stop()`), only the gate's own read-only requests use the link, and `send` / `sendBulkRead` / `runTrial` / `runSequence` are **refused** (`ARENA_STARTING_UP`). Nothing is queued: do not add a hold or a deferred send (a queued run started after its STOP). `connect()` rejects with `ARENA_NO_REPLY` (nothing from the controller for 25 s in a row at any point of the wait, 29 s for a request under way; port closed), `ARENA_NOT_READY` (below), `ARENA_CONNECT_CANCELLED` (`disconnect()` meanwhile: no error banner), `ARENA_CONNECTION_LOST`, `ARENA_WRONG_CONTROLLER` (the caller named a unit with `expectMac` and another one answered: port closed, never connected; only the post-mortem's automatic reconnect passes a MAC) or `ARENA_OPEN_TIMEOUT` (the port did not open within 10 s; until that open settles a new connect is refused with `ARENA_OPEN_PENDING`). A controller that answers but does not report ready by its limit (the panel scan still pending 25 s after the port opened, or the panel firmware check still running at 120 s: a sweep with every panel failing takes up to 102 s on 30 panels; the three numbers and their reasons are in `BOOT_GATE_DEFAULTS`) is a **refused connect**: `connect()` rejects with `ARENA_NOT_READY`, the port is closed through the shared teardown (a later Connect works), and the session never was `connected`. The session has **three states only**: disconnected, starting, ready (`connected`). There is no "connected but not ready" state, no allowlist of commands and no deferred configuration: do not add them back. The Studio shows ONE message for that refusal (`#bootAlert`, with a link to `arena_console.html`, which does not use the gate); callers of `connect()` show no banner of their own for it (`Studio.connectQuiet`). The gate reads 0xC2 / 0xD1 through ONE function (`readBootReply`); the feature, capability and inventory bit numbers are defined once, in `js/arena-wire-g6.js`. No gate request has a short timeout; one that fails while the link stays connected is asked again (a desync counts as an answer that cannot be read, a failed write as no answer). So a page just awaits `connect()` and needs no startup check of its own; a caller must allow for a connect that takes up to about 2 minutes. The Studio's wait dialog is **modal** (everything else `inert`; its only control is Disconnect). **No run starts as the continuation of that wait:** a run request made while the session is starting is refused with a message (`Studio.runRefused()`), and a run handler connects through `Studio.readyForRun()`, which **never goes on to the run after its own connect**, waited or not ("Connected. Start the run again."): a run starts only from a request made while already connected. A remote run request is refused in the step it arrives (`Studio.runRefusal()`, status `rejected` over the bridge). A Console display handler that awaits before it writes asks `displayGuard()` at the click and again before each write after an `await` (it refuses while starting, on another connection: `session.connectionCount`, and after a STOP or All off from any sender: `session.stopCount`). Do not call `session.connect()` from a run handler. **Automatic recovery** (`js/studio-postmortem.js`) is "recovered" only when the reset was really sent (`ARENA_NOT_SENT` from the link = never written), the reconnect found the same MAC, and no display was still running at that reconnect (gate outcome `display_active` = the controller did not reset). Detail: `docs/development/arena-studio-rules-detail.md` ("Controller boot gate"). Tests: `tests/test-arena-boot-gate.js` (real runner and the page's real handlers), `tests/test-arena-link.js`.
- **Link connections (`js/arena-link.js`, 2026-12-20):** a request belongs to its connection: a send on a link that is closed, closing or lost is refused at once, and when a connection ends the request in flight and every queued request (both lanes) are rejected; nothing queued for one connection is written on the next. `close()` and a lost connection share ONE teardown (`open()` / `reconnect()` wait for it) that closes the port, once, and gives up after 2 s (that port is then refused until its close settles, and never closed a second time). One port at a time: a `connect()` / `open()` / `reconnect()` on a connected link returns the port in use, one made during an open joins it, and `requestPort()` is refused in both cases, so the port in use is never replaced. **Any serial read error ends the connection** (Break, overrun, framing, parity, device lost): requests are rejected, nothing more is read or written, the port is closed, the session reports an involuntary disconnect, and Connect on the same port works without a reload. Do not restart the reader after a read error. **Known limits:** replies carry no request id, so a reply that arrives after its request timed out is told apart only by opcode and a 5 s window (a late reply with the same opcode as the request in flight is accepted as its answer), and a pattern file body that is still arriving after its download was given up can be read as frames; the planned fix is a request tag in the firmware's replies. Detail: same section of the rules file. Tests: `tests/test-arena-link-recovery.js`, `tests/test-arena-link.js`.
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
- **Controller-fault lifecycle (fw #50, v0.76) — THE fail-closed rule:** a Mode-3 controller wedge is
  detected in `js/fictrac-bridge-client.js` (≥ 3 failed applies in the last 10, NOT "3 consecutive") →
  latched `fault`, apply forced OFF → `runner.fault()` → outcome `CONTROLLER_FAULT`, which auto-commits.
  After the run unwinds, `Studio.handleControllerFault(summary)` runs the post-mortem
  (`js/studio-postmortem.js`), which OWNS the link: quiet period, confirm, probes, then `halt` or
  `reset-continue`. Rules: runner sends go through `session.send`; a new wire command used by a probe is
  exported + golden-tested; **never send 0xCA or 0xCB blind** (gate on the `health` capability bit — an
  unknown opcode draws an error glyph on the arena); `GET_FIRMWARE_VERSION` 0xCB is read on every link-up
  (`Studio.refreshFirmwareVersion()` → `Studio.firmware`); firmware `main` is a 4×10 build, CSHL 2×10
  controllers run `arena-2x10-local`. Telemetry ring: `js/arena-telemetry.js` (the record schema lives in
  its header comment — mirror firmware changes there and in `scripts/wedge-scan.py`); never drain while the
  post-mortem owns the link. Soak driver: `Studio.startSoak` (advanced-only). Detail:
  `docs/development/arena-studio-rules-detail.md`, `docs/development/mode3-wedge-soak-plan.md`.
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
- **Closed-loop bias (LAB-185) + coupling:** the bias waveform is authored per condition on the `fictrac`
  plugin's `startClosedLoop` (`bias_type`/`bias_amplitude`/`bias_frequency`) — NOT in `configFields`, NOT a
  Console input. The math lives in the bridge (`bias_angle_deg`, `fictrac-bridge/bridge.py`); the runner only
  validates (`normalizeBias`). Rules: (1) the `none|constant|sine|square` vocabulary is declared in THREE
  places (bridge, runner, registry) and a test pins them equal; (2) every teardown path calls
  `_disarmClosedLoop()` (setApply(false) + bias none) and `startClosedLoop` always carries an explicit bias
  — call it from any NEW teardown path; (3) every epoch tares the heading (`heading_tare`); offline analysis
  MUST apply it; (4) the mapping is `round((coupling·Δh + offset + b)/deg_per_frame) mod n` with
  `deg_per_frame` = the PATTERN pitch from the rig (`Studio.rigDegPerFrame()`), never 360/frame_count;
  `gain` is retired (±1.8 runs as coupling ±1 with a warning, anything else is refused); (5) never widen
  `BEHAVIOR_V1_COLS` to log bias — reconstruction uses the `bias_config` log event; (6) **the frame modulus
  must reach the bridge**: resolve it with `ArenaRunner._resolveFrameModulus()` (hook, else GET_PATTERN_INFO
  0x88, else the step FAILS) from any new closed-loop entry point — a wrong modulus makes firmware reject
  frames and can wedge the Console. Detail: `docs/development/closed-loop-bias.md`,
  `docs/development/arena-studio-rules-detail.md`.
- **Closed-loop start position = the trialParams `frame_index` (v0.91) + epoch gate (bridge 3.4):** the
  runner records each trialParams' wire `init_pos` and pushes it as the bridge config `start_frame` with
  every `startClosedLoop` (one-shot, never stored). The protocol `params.start_frame` is deprecated
  (accepted; wins with a warning when it differs). The bridge stamps frames with `epoch` and the client
  withholds pre-tare frames. Any NEW closed-loop entry point must send the start frame the same way.
  Detail: `docs/development/closed-loop-start-frame.md`.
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
  is single-flight; Digital IO 1/2 selector `keep` ("leave as is", also what a rig file's `off` selects) means "send nothing" and `off` sends role off (0xAC); LOW / HIGH read the role fresh and drive only when the controller reports `out_programmable` (`StudioIo.canDrive`). The roles are NOT in the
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
- **Run-log replay (v0.88) — `js/studio-replay.js`** (pure core, dual-export, `tests/test-studio-replay.js`;
  `install()` is called from the classic "(2c) RUN-LOG REPLAY" glue script, which owns the interlock). Rules:
  (1) `enterShell` latches `session.setOutputInhibited` + `inert` BEFORE any file is read and refuses while a
  run or FicTrac apply is active — never add a replay entry point that skips it; (2) ONE projection
  (`applyStatus`/`applyItem`) serves playback AND seek-priming — replay semantics go there, never in the UI
  loop or the viewer (ball orientation and the fly's gait, `js/fly-gait.js`, are integrated in the core in
  LOG time); (3) protocol lookup matches `run_metadata.protocol_sha256` = the sha of the DESIGNER
  SERIALIZATION, not the raw bytes; (4) signed-out reads of public repos use `GH.rawUrl`; (5) an active
  repo-backed replay owns the URL (`?repo=&replay=`, no `p`) and lands PAUSED; (6) the popup's entry `?v=`
  token must equal the ThreeViewer import token — bump them together; (7) `install()` refuses on
  `html.arena-alt`. Detail: `docs/development/arena-studio-rules-detail.md`.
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
  on its OWN 0xCB flag (bit 3, `crashReport`), not the telemetry bit; `Studio.readCrashReport()` logs a `crash_report` event.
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

### 3D viewer rules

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

- Three.js r182 with OrbitControls (ES modules from the CDN import map).
- The renderer needs `preserveDrawingBuffer: true` for screenshots.
- LED meshes live in `ledMeshes[]`; animation updates colors only. Pattern rotation shifts
  `state.phaseOffset`, not the world.
- Grating and sine wavelengths must be integer divisors of the total azimuth pixels so patterns tile
  seamlessly (`getIntegerDivisors()` fills the options).
- URL parameters: `gen` (G3, G4, G4.1, G6; default G6), `cols` (default 10), `rows` (default 3), `active`
  (comma-separated 0-based column indices; omitted when all are active).
- Loads `.pat` files through `js/pat-parser.js` (`PatParser.parsePatFile()`); `window.testLoadPattern(url)`
  loads one programmatically and logs generation, dimensions, frames and grayscale mode.
- Orientation: row 0 is at the bottom; vertical stripes must look vertical.

## Browser testing

- Serve the repo with the no-cache server in `.claude/launch.json` (the preview tools start it); a plain
  `python -m http.server` needs a hard refresh after every change.
- `pixi run studio-smoke` is the headless layout, theme and console-error check for the Studio.
- `window.testLoadPattern(url)` in the 3D viewer loads a pattern for inspection.

### Testing gotchas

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

## v3 designer — D4 import and rig-aware plugins

These rules bind the Studio's embedded designer (Edit view) and the standalone
`experiment_designer_v3.html` (maintenance mode). Design docs: `docs/development/v3-d4-design.md` (rev 3),
`v3-d4-implementation-handoff.md`, `v3-d4-design-reviews.md`.

### D4 cross-library import (`js/v3-import.js`, dual-export)

- A user opens a second v3 protocol and copies selected conditions, with the anchors and plugin
  declarations they depend on, into the loaded protocol; comments and aliases are preserved. Node-based
  inserters live in `js/protocol-yaml-v3.js` (`ensureTopLevelSection`, `docInsertConditionNode`,
  `docInsertVariableNode`, `docInsertPluginNode`).
- **Anchors namespace by default** (`&dur_short` → `&prefix__dur_short`). **Plugins MERGE by default** when
  `matlab.class` + `config` match, and are prefixed only on a mismatch: a duplicated camera or controller is
  a real runtime bug. The built-in `log` plugin is left as is. Imported nodes are comment-stamped
  `# imported from <source>`.
- Resolve aliases with `alias.resolve(doc)`, never by name lookup.
- **`commitStaging` is atomic and does NOT call `pushUndo`.** The UI wrapper validates first (a blocked
  attempt leaves no undo entry), pushes ONE snapshot, and on a `COMMIT_FAILED` throw pops it.
- **Import mode locks the target document:** every target-doc mutation entry point guards on
  `if (importMode) return` and the controls are disabled on enter — never a global `pushUndo` suppression.
  A new mutation handler needs the same guard. Entering import mode must not `setDirty(true)`.
- `renderConditionList(listEl, conditions, opts)` is the shared row renderer for the library, the locked
  "yours" pane and the read-only source pane.
- Out of scope (design §12): sequence/block-membership import, multi-doc YAML streams, pattern-path
  validation, a per-anchor "merge with existing" toggle.

### Rig-aware plugins (#91) and canonical import binding (#89)

- The designer reads the rig YAML's `plugins:` block (`parseRigYAMLText` in `js/protocol-yaml-v3.js`) and
  maps it with the pure helpers in `js/plugin-registry.js`: `mapRigPluginToBuiltin` (well-known KEY first,
  then a normalized `type`, else `null`), `deriveRigPlugins` (never throws on partial input),
  `diffRigVsProtocol` (name-based).
- `WELL_KNOWN_RIG_PLUGIN_NAMES = ['backlight', 'camera', 'temperature']`. A plugin inherits rig config only
  when its declared name equals the rig key. The DAQ thermometer's key is **`temperature`** (class
  `DAQThermometerPlugin`); the legacy `thermometer` key is tolerated on read.
- `loadedRig = { path, derived }` is used only while `rigIsCurrent()` (`loadedRig.path ===
  experiment.rig_path`); a manual path edit makes it stale.
- **Canonical names are never prefixed on import:** `_computePluginAction()` merges into a same-named
  target plugin or adds under the canonical name, and such an entry is not renamable. Any new entry point
  that prefixes plugin names must go through that check.
- Tests: `tests/test-protocol-roundtrip-v3.js` suites N1–N10 (import), N12 (rig parse + map), N13
  (canonical binding). Run `pixi run test` after any change to `v3-import.js` or `protocol-yaml-v3.js`.

## Closing out work

Follow the Linear sync rule in the user's global instructions: find the LAB ticket, propose the status
change or comment with the exact text, and apply it only after the user's OK. Update this file only for
rules a future session needs: a gotcha, a gate, or a convention. Roadmap and status belong in Linear.
