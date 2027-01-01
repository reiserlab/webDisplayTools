# Arena Studio ↔ standalone tools — parity ledger & retirement plan

**Policy (2026-07-02, agreed):** `arena_studio.html` is the **primary development
path**. The standalone twins it absorbed — `arena_console.html` and
`experiment_designer_v3.html` — are in **maintenance mode**: bug fixes and
safety fixes only, **no new features**. We do NOT attempt per-feature parity by
discipline (it fails silently); instead this ledger makes the delta explicit,
and the endgame is retiring the standalones behind redirects once the Studio
clears the gate below.

Fixes that land in shared `js/` modules (wire, session, runner, pattern-set,
bin-classifier, run-log, …) flow to every page automatically — prefer pushing
logic down there whenever a feature is touched (see CLAUDE.md → Arena Studio).

## Ledger — Studio features NOT in the standalones

Update this list when a Studio feature intentionally skips the twins.
(2026-07-02 baseline, Studio v0.2:)

| Studio feature | Standalone console | Standalone designer |
|---|---|---|
| SD-first pattern picker (picker follows the live SD listing; web library = thumbnails only) | ✗ (manifest-driven picker) | n/a |
| Auto pattern info (quiet 0x88 on pick/idx change; info row above params) | ✗ (button-driven card) | n/a |
| Connect-time init from controller (refresh/SPI/panel-mode/AO GETs) | ✗ | n/a |
| Firmware chooser modal (official ISP .bins: same-origin + published catalog, refreshed per open; G6PANFW footer validation) | ✗ (bare file picker) | n/a |
| Frame stepper wraparound at 0/max | ✗ (clamps) | n/a |
| Duty slider + synced 0–255 value box | ✗ (slider only) | n/a |
| Always-open page-filling raw+log group | ✗ (own layout) | n/a |
| Firmware error text «…» in send log | already had (run()) | n/a |
| dur(s) host-timed auto-stop | already had | n/a |
| Bidirectional YAML tab | n/a | ✗ |
| §6 canMutate() chokepoint (read-only Run/Console lock) | n/a | ✗ (importMode guards only) |
| Unified run path (Studio.runCondition; run-log.js recording; metadata panel) | ✗ | ✗ (own #runStatusLog) |
| URL state read+write (#107: `?p`/`?mode`; push-view/replace-doc history, popstate, own-refresh via history.state) | ✗ | ✗ |
| Edit-toolbar 💾 Save = the real save path (marks saved, opens run gate; Export YAML ≠ Save) | n/a | ✗ (Export only, never marks saved) |
| Session rig (#135, Studio v0.4): ONE rig selector (locked, 🔒 unlock; top bar until the LAB-158 port, now in ⚙ Settings) shared by Run/Edit/Console; mismatch chip vs the protocol's `rig:`; `?rig=` URL bookmark; rig `io:` power-on defaults applied at connect + Controller ▾ session-role overrides (fw-gated roles grayed) | ✗ (own caption `arena` picker; no io: defaults) | ✗ (Settings→Rig edits the doc only) |
| "+ add / ✕ remove" optional CONTROLLER params on command cards (Studio v0.41; first user: trialParams `duty`). The standalone designer renders/edits a `duty` present in the YAML or seeded by the shared schema default (detailKeys synced), but can't add it to or remove it from an existing command | n/a | ✗ (render/edit only) |
| Conditional LED activation editor — the `led_activation` nested-object sub-editor on a trialParams card (level / hysteresis / on-ranges list; Studio v0.59). The runner engine + parser + schema are SHARED (flow everywhere), so a `led_activation` authored in Studio round-trips and RUNS from the standalone; it's just not editable there (kept out of the standalone's detailKeys — the scalar field renderer can't show a nested object) | n/a | ✗ (preserved on export, not editable) |
| Runtime variables (Studio v0.84) — the Run view panel for `runtime_controls:` (bounded operator changes, explicit Apply, next-trial activation, logged provenance; `js/runtime-controls.js` + `js/studio-runtime-vars.js`) and the `requires:` capability gate that refuses to run protocols needing `flow_control`. The parser preserves both keys on round trip, so a protocol authored with them still opens/exports in the standalone — it just has no panel and no gate there | ✗ | ✗ (preserved, not shown; no run gate) |
| Qwiic peripherals (LAB-214) — Console → Qwiic (scan, identify, one device's readout, bump check, servo go-to-position, Copy as rig YAML), the connect-time scan + top-bar chip, and rig `peripherals:`. Drivers are shared modules (`js/qwiic-drivers.js`, `js/studio-qwiic.js`) — Studio only, by policy | ✗ | n/a |

| Alt-study shell ports (LAB-158, ported from Arena Studio Alt into Classic): **Protocol ▾** menu (renamed from File; protocol actions only, section heads) + **⚙ Settings** menu (session rig, GitHub + storage, Run logging — browser settings, not the YAML); Edit's drawer renamed "⚙ Protocol settings"; Console **Tools** rail as an accessible checklist + a 2-column Console stage on wide screens; Run view widened to 1500 px; Scope `labels: full/clean` pill + toggle state in text/`aria-pressed`; replay re-pins the current step when the Scope is resized; visibility themes in ⚙ Settings → Display (Dark / Light / High contrast / Night / Color-blind safe / Match this computer). Guarded by `tests/test-studio-shell.js` | ✗ | ✗ |

| Run-log replay (Studio v0.88, ported from Arena Studio Alt into Classic): Run-view replay bar + "Recent runs" chooser (course repo `runlogs/<bench>/index.json`), protocol found from the log's run_metadata (sha-matched, incl. git history), log-only fallback, `?repo=…&replay=…` links, synchronized 3D window with the cartoon fly + ball holder. Pure core in `js/studio-replay.js` (dual-export, `tests/test-studio-replay.js`); hardware-output interlock for the whole replay. Alt keeps its own reference replay (`js/arena-studio-alt.js`, gated to `#alt`) | ✗ | ✗ |
| Controller boot wait: Connect (and the fault post-mortem's reconnect) finishes only when the controller has started up (it answers, and firmware with the `boot_scan_flag` feature has finished its boot panel scan). Until then the page is not connected, a dialog covers it, and nothing is sent or queued. A running display is not waited for; a controller that does not answer for 25 s in a row fails the connect with a banner; one that answers but does not report ready (panel scan still pending after 25 s, or the panel firmware check still running after 120 s) is refused too (the port is closed; one message says so and points to the Arena Console page); the dialog is modal and Disconnect in it cancels the connect; a run request that had to connect first is not started ("Connected. Start the run again.") (`ArenaSession.enableBootGate()`, shared module, opt-in; `tests/test-arena-boot-gate.js`). The standalones do not turn the gate on: they connect as before | ✗ (gate off) | ✗ (gate off) |

Backported to both (the safety class): display-quiesce before ISP/SD-write ops
(`e79007f`), batch show-on-arena blink pattern, `decodeRefreshRate`/`encodeGetRefreshRate`
exports (shared module — healed all pages at once).

## Retirement gate — "we're happy with the Studio" means ALL of:

1. **Bench parity checklist passes on hardware** — ✅ **largely PASSED
   2026-07-02** (user bench session: Tier 1 fix re-tests, Tier 2 Run path
   end-to-end incl. STOP mid-sequence + recorded run + run-log save, Tier 3
   firmware/ISP round incl. batch + show-on-arena blink). Still open from
   Tier 4: stream-frame suite / paste / .bin-.pat play, SD download + ZIP,
   AO/DO from the Studio, FicTrac bridge, Purge.
2. **At least one real recorded experiment** — ✅ covered by the Tier-2 pass.
3. **Colleague sign-off** (circulate like the wireframes; #panels).
4. `?mode=console` honored in URL state (✅ done 2026-07-02) so redirect
   deep-links land correctly; write side (URL tracks state, back/forward)
   ✅ shipped 2026-07-02 (Studio v0.3).
5. One soak cycle with both available (Studio promoted on index.html — done;
   standalones marked "legacy — features land in Studio").

## Retirement mechanics (when the gate passes)

- Replace `arena_console.html` with a ~10-line stub that forwards to
  `arena_studio.html?mode=console` (preserving query params) and says where it
  went; likewise `experiment_designer_v3.html` → `arena_studio.html?mode=edit`.
- Keep the stubs indefinitely (old Slack links, quickstarts, bookmarks).
- Same commit: update `index.html`, the quickstart pages, and CLAUDE.md
  (collapse the standalone-specific sections).
- Do NOT delete the files or invest in HTML diff/sync tooling in the interim —
  effort goes to shortening the overlap, not making it comfortable.

Related: GitHub [#107](https://github.com/reiserlab/webDisplayTools/issues/107)
(URL state; read+write shipped in Studio v0.3 — `lib`/`set` params reserved,
`dock` removed), design doc `arena-studio-unification-design.md` §10 phase 5 /
§12 Stage C (on the `docs/arena-studio-wireframes` branch), memory note
`arena-studio-unification`.

**Direction (2026-07-02, user):** eventual save target is a **per-user GitHub
repo** associated with the Studio session (holding that user's protocol YAMLs,
pattern sets, etc.), with merge/PR back — generalizing today's hardcoded
`reiserlab/webDisplayTools` `saveViaPR`. Needs its own design round (auth
model, repo picker, content layout, private-repo API access; `?p=` grows a
repo dimension — `encodeApp` extends, the registry fetch is already
pluggable). Tracked as a future arc, NOT part of #107. **Lean proposal to
review: `docs/development/studio-github-save-proposal.md`.** The session-rig +
`?rig=` + rig I/O-defaults arc is specced in
[#135](https://github.com/reiserlab/webDisplayTools/issues/135) (addendum
comment, 2026-07-03 — sized for one session).
