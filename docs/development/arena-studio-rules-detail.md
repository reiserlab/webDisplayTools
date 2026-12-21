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

## Controller boot gate

Added 2026-12-20 (`js/arena-session.js` `enableBootGate()`, `_open`, `_runBootGate`,
`_finishBootGate`; the Studio's `bootWaitDialog`). The gate is opt-in: `arena_console.html` and
the designer do not turn it on and connect as before.

**Why.** After a reset the controller answers nothing for about 5.5 s after its USB port appears
(arena 10-10: port at 0.7 s uptime, first answer at 6.2 s). Then it blanks the panels and scans
them, and the scan blocks its command loop (about 50 ms for each absent panel, up to about 2.4 s,
and once more 4 s later when a panel is absent). A command sent in that time is answered late or
not at all. Firmware with 0xC2 feature bit 12 (`boot_scan_flag`) reports the state in the
GET_PANEL_INVENTORY flags: `BOOT_SCAN_PENDING` 0x20 and `FP_IN_PROGRESS` 0x04.

**Lifecycle: three states.** Disconnected, *starting*, ready (`connected`). With the gate on,
`connect()` and `reconnect()` resolve only for a controller that has started up, and reject
otherwise. There is no state in between (see "Refused: never ready").

- The session is *starting* from the call of `connect()` (before the port opens, so a subscriber
  to the link's `-- connected` trace line cannot send) until the gate ends. `starting` is true
  and `connected` is false: startup never announces a connected session. (`'state'` itself can
  fire while starting, for example on `stop()` or when the output interlock changes; a
  subscriber reads `connected` and `starting`, as the Studio's `refreshState()` does. The
  event carries the two as its payload.)
- **The open of the port has its own limit** (`openMs`, 10 s; `_openWithin`). The port chooser
  is the user's time and is not counted; `reconnect()` adds the link's own search time
  (`timeoutMs`, 10 s by default). A port that has not opened by then: `connect()` rejects with
  `ARENA_OPEN_TIMEOUT` and the session is no longer starting. Web Serial cannot cancel an
  open, so until that open settles `connected` stays false, sends are refused and a new
  `connect()` is refused with `ARENA_OPEN_PENDING`; a port that opens late is closed again.
  (Before, a stalled open left the session starting forever: the gate's backstop began only
  after the open.) The limit also ends a `disconnect()` during a stalled open.
- While starting, `send()`, `sendBulkRead()`, `runTrial()` and `runSequence()` are refused with
  code `ARENA_STARTING_UP`. **Nothing is queued.** The first design held the commands and released
  them at the end. That kept hardware intentions alive across a time in which a STOP, a bridge
  loss, a replay or a new run can cancel them: a run started after its STOP (wire `30 08`). Do not
  bring a hold or a deferred send back.
- `stop()` and `disconnect()` work while starting. `disconnect()` cancels the gate and the pending
  `connect()` rejects with `ARENA_CONNECT_CANCELLED` (a user cancel: the Studio shows no banner).
- A second `connect()` / `reconnect()` while starting joins the one in progress. `reconnect()` on a
  link that is connected already starts no gate. One gate for each new connection.
- `runTrial`, `runSequence`, `send` and `stop` have no added `await`: the start path is as before.

**The gate's requests.** Straight to the link, read-only, ONE at a time: GET_CONTROLLER_INFO,
then GET_PANEL_INVENTORY polls every 300 ms (`quiet`: the trace gets one line for each change of
status and none for each poll). Each request waits for its reply for the silence time that is
left (25 s without a frame, never beyond the total limit) plus the grace (4 s); a request that
runs out ends the gate. **No request has a short timeout, and none is sent again before its reply came**, so
no reply of the gate is still to come when `connect()` resolves (a late reply was taken for the
answer to the next command: desync). GET_HEALTH is sent only with the `health` capability bit.

One exception to "none is sent again": **a gate request that fails while the link stays
connected** is asked again after the 300 ms pause. Two cases, and they are not the same:

- An echo desync (the reply to a request that an earlier connection left unanswered came
  first; the link marks that error with code `ARENA_LINK_DESYNC`). Something answered, so it
  counts like a reply that cannot be read (status `bad_reply`, the failure text in the trace).
  The reply to the failed request normally arrives in that pause and is dropped (nobody waits
  for it); see "Known limits" for the case in which it does not.
- A failed write. Nothing came from the controller: that is **no answer**, not an answer that
  cannot be read (status `no_reply`). The gate remembers whether the controller was heard at
  all (`gate.heard`: any reply, or a desync).

**Three limits** (`BOOT_GATE_DEFAULTS`; split 2026-12-20, before that one limit of 25 s). Each
ends the gate with the port closed and `connect()` rejecting; the session never was connected.
All are looked at before EACH request of the gate, also after a pause, so no request starts
after one of them.

| Limit | Number | Counted from | Ends the gate as |
| --- | --- | --- | --- |
| Silence (`silenceMs`) | 25 s, rolling | the last frame from the controller (the open of the port before the first) | `no_reply` (`ARENA_NO_REPLY`): at any point of the gate, also after answers. A request under way gets the 4 s grace on top (29 s of quiet) |
| Panel scan (`scanMs`) | 25 s | the open of the port | `timeout` (`ARENA_NOT_READY`): it answers, but no reply has said yet that the boot scan is done (`BOOT_SCAN_PENDING` clear). Also: no 0xC2 or 0xD1 reply that decodes |
| Total (`maxMs`) | 120 s | the open of the port | `timeout` (`ARENA_NOT_READY`): it keeps answering, the scan is done, and the fingerprint sweep (`FP_IN_PROGRESS`) still runs |

Why 120 s: the firmware clears `BOOT_SCAN_PENDING` about 3.5 s after its reset
(`panel_late_boot_blank_ms`) plus the scan (`panel_boot_scan_timeout_ms` 50 ms for each absent
panel); when a panel is absent it waits 4 s (`panel_boot_inventory_retry_ms`), scans once more
and clears the flag then: about 9.5 s on 20 panels, 10.5 s on 30, at most about 14 s. The flag does not cover
the fingerprint sweep. A panel that answers the scan but not the sweep costs up to 3.4 s
(`kEnterRetryDelayMs` 400 ms + `kVerifyTimeoutMs` 3000 ms), and each such step blocks the
command loop: a sweep with every panel failing takes 68 s on the arena 10-10 (20 panels) and
102 s on the 10-14 (30), so 14 s + 102 s = 116 s. With the one limit of 25 s about seven
failing panels made the Studio refuse a controller that works. The silence limit stays far
above the longest quiet stretch (6.2 s after a reset, 3.4 s for one fingerprint step), so a
controller that has gone away is reported after 25 s of quiet, not at the total. The scan
limit keeps what the one limit did for a scan that never ends. Once a reply has said that the
scan is done the gate uses the total for the rest of that run, whatever later replies say.

A gate that never heard the controller (every write failed) ends `no_reply` at the silence
limit: `connect()` rejects with `ARENA_NO_REPLY`, the write error in the message. A link that
is no longer connected ends the gate as `no_reply` at once. A controller that answered and
whose writes all fail afterwards ends `no_reply` when 25 s have passed since its last frame,
or `timeout` when the scan or total limit comes first: the message differs, the result (port
closed, not connected) does not.

The feature bit is read only from a GET_CONTROLLER_INFO reply that DECODES. `decodeControllerInfo`
decodes the three shapes the firmware sends (a payload of 2 bytes, of 8 with the MAC, of 9 or
more with the feature bitmap). An error status, a payload of 3 to 7 bytes (too short for the
MAC: `null`) or a feature bitmap that was cut (`featuresTruncated`) is not "old firmware": the
request is made again 300 ms later (status `bad_reply`), like an inventory poll that cannot be
read, until one decodes or the limit (`timeout`).

**One reader.** `readBootReply()` in `js/arena-session.js` is the only code that interprets the
0xC2 and 0xD1 replies for readiness, and the gate (`_runBootGate`) is its only caller. Do not
decode either reply for readiness anywhere else. The bit numbers are defined once, in
`js/arena-wire-g6.js`: the reader asks the decoded reply for the names (`features` has
`boot_scan_flag`, `capabilities` has `health`) and uses `PANEL_INVENTORY_FLAGS`. The session
has no copy of a bit number; do not add one to `BOOT_GATE_DEFAULTS`.

**How it ends.**

| Outcome | When | `connect()` |
| --- | --- | --- |
| `ready` | ONE poll with `BOOT_SCAN_PENDING` and `FP_IN_PROGRESS` both clear. The firmware starts the fingerprint sweep in the same step that ends the scan, and only a host command starts either again | resolves |
| `display_active` | Only `FP_IN_PROGRESS` is left and GET_HEALTH says a display is running (the firmware pauses the sweep for as long as a display runs). Asked again at each such poll until a reply decodes | resolves |
| `not_needed` | Firmware without bit 12, read from a 0xC2 reply that decodes: at that reply | resolves |
| `timeout` | Answers, but the panel scan is still pending 25 s after the port opened (also: no 0xC2 reply that decodes), or not "ready" 120 s after it opened (the fingerprint sweep) | the port is closed, then rejects with `ARENA_NOT_READY` (below) |
| `no_reply` | Nothing from the controller for 25 s in a row at any point of the gate (29 s for a request under way; also when every write failed), a gate request that failed on a link that is no longer connected, or an exception inside the gate (fail closed, plus an `'error'` event) | the port is closed, then rejects with `ARENA_NO_REPLY` |
| `wrong_controller` | The caller named a unit (`expectMac`) and the first 0xC2 reply that decodes names another MAC, or none | the port is closed, then rejects with `ARENA_WRONG_CONTROLLER` |
| `cancelled` | `disconnect()`, or the port went away | rejects with `ARENA_CONNECT_CANCELLED` or `ARENA_CONNECTION_LOST` |

`'state'` is emitted when the gate ends, in each case. A failed gate emits no `'disconnect'`
event (the session never was connected); a lost port and `disconnect()` emit theirs as before.
`bootwait` events: `{phase: 'probe'}` (the port is open), `{phase: 'waiting', status, waited,
elapsedMs, limitMs, flags}` (one for each observation; `limitMs` is the "not ready" limit of the
phase, counted from the open of the port: the scan's, then the total), `{phase: 'done', outcome, …}`
(with `code` for a rejected connect, `limitMs` (the limit that was hit) and `lastStatus` for
`timeout`, `timedOut` and `quietMs` (the time since the last frame) for `no_reply`). `bootWait` is the run in progress, `bootGateResult` how the gate
of this connection ended (`null` after a rejected connect: there is no connection).

**Refused: never ready** (outcome `timeout`; decided 2026-12-20: refuse to connect). A
controller that answers but does not report ready by its limit (25 s with the panel scan
still pending, 120 s in all: "Three limits" above) is not connected to. The first design connected to it "for diagnostics only", with an allowlist of commands,
a slow poll for readiness and the page's configuration held back until then. That was a
fourth state with its own rules in the session, the wire module, the page and the
post-mortem, and each review found another way around it. It is gone: do not bring back a
"connected but not ready" state, an allowlist, or configuration that runs later.

- **The session.** `_finishBootGate` closes the port through the link's shared teardown and
  then rejects `connect()` / `reconnect()` with code `ARENA_NOT_READY`. The message names the
  limit that was hit (25 s or 120 s) and the last answer ("panel scan pending", "reading panel firmware", or a reply that
  could not be read). `connected` was never true, `bootGateResult` is `null`, no
  `'disconnect'` event is emitted, and `'state'` is emitted once (`connected: false,
  starting: false`). Only the readiness probes (0xC2, 0xD1) were written to that port.
  Nothing is asked afterwards: there is no poll. A later `connect()` opens the port again
  and runs a new gate.
- **The page.** The dialog closes and ONE message is shown (`#bootAlert`, `bootAlert()` in
  `bootWaitDialog`, at the gate's `done` event with outcome `timeout`): "The controller did
  not report ready within 25 s, so Studio did not connect. Power-cycle the arena and connect
  again. To look at the controller as it is, open the Arena Console page." The seconds are
  those of the limit that was hit (`limitMs` of the `done` event: 25 for a scan that stayed
  pending, 120 for a sweep that did not end); "Arena Console page" is a link to `arena_console.html`
  (built with DOM nodes). The same text goes to the run log, once. The message stays until
  its ✕, the start of the next connect, or a connected session. Every caller of `connect()`
  (the Connect button, `Studio.readyForRun`) shows no banner of its own for
  `ARENA_NOT_READY`, as for a cancel (`Studio.connectQuiet`): the message appears once.
- **The Arena Console page** (`arena_console.html`) does not turn the gate on, so it connects
  to such a controller as before. That is the way to look at it. Checked 2026-12-20 against
  a simulated controller with the flag stuck: after Connect, with no other click, the page
  sends GET_FILE_COUNT (0x80), GET_PANEL_DISPLAY_MODE (0x1C), one GET_PATTERN_FILENAME
  (0x82) for each file, and then GET_PATTERN_FILE (0x84) for the first file (the thumbnail
  of the pattern picker: a bulk read of that whole file). All four are reads; none is a
  display command or a write.
- **Console display actions that await before they write** (`ctrial`, `cframeload`: the
  pattern geometry check comes first) ask `displayGuard(what)` at the click and call what it
  returns immediately before each wire write that follows an `await`. An action begun while
  the session is starting is refused at the click, one prepared on one connection is not
  sent on another, and one that a STOP or All off overtook is not sent after it (a Mode 3
  load with a STOP during its geometry query: wire `C2 D1 88 30`, nothing after). The guard
  reads two numbers of the session: `connectionCount` (one more for each connect that
  succeeded) and `stopCount` (one more for each STOP_DISPLAY or ALL_OFF frame the session
  sent, whoever asked: the Console, the Stop button, the runner). Both are read-only. They
  are for this Console guard only; run handlers do not use them. A new Console handler that
  awaits before a display write does the same.
- **Mode 3 state.** Mode 3 is marked loaded only on a decoded acknowledgement with status
  OK, and only after the frame count read that follows has come back with the guard still
  saying yes: a read that fails, or a STOP or a new connection meanwhile, leaves it not
  loaded. An error status shows the error and leaves it not loaded. A disconnect unloads
  it and turns the Console's FicTrac application off (`stepperUnload()`, called from
  `syncEnabled()`): what was loaded belongs to the connection that is gone.

**Callers.** A page awaits `connect()` and needs no startup check of its own. It must allow for a
connect that takes up to about 2 minutes (124 s): the Studio's Connect button shows "Connecting…" and is disabled
while `session.starting`, and each caller of `connect()` shows no error banner for
`ARENA_CONNECT_CANCELLED` or `ARENA_NOT_READY` (`Studio.connectQuiet`: a cancel needs no
message, and the refused connect has its own, above).

**Run requests and the wait** (`Studio.runRefused`, `Studio.readyForRun` in the classic shell
of `arena_studio.html`). A run handler that awaits `connect()` through the wait (up to 2 minutes) would
start its run whatever happened meanwhile: two Test clicks joined one pending connect and both
started (wire `C2 D1 08 30 30 08`), and a STOP during the wait did not cancel the run that then
started. The rule: **no run starts as the continuation of a wait for the controller.**

- A run request made while the session is starting is refused with a message
  (`Studio.runRefused()`, synchronous). Every start asks it:
  `Studio.beginRun` (run, recorded run), `Studio.runCondition` (condition test),
  `Studio.startSoak`, and `Studio.runOnce` (each soak iteration and a remote-control start).
- A run handler that is not connected connects through `Studio.readyForRun(failPrefix)`, and
  **a handler that had to connect never continues to its run.** It shows "Connected. Start the
  run again." (`RUN_MESSAGES.connected`; the same text whether or not the gate waited) and
  returns. A handler whose connect fails starts nothing either (for `ARENA_NOT_READY` the
  one message above is all that is shown). A run starts only from a request made while the
  session is already connected. (Until 2026-12-20 a connect that did not wait went on to the run. A STOP during such
  a fast start-up, a probe under 500 ms with no dialog, did not cancel it: wire `C2 D1 08`.)
- A remote run request (`onRunRequest`) is refused in the same step it arrives when
  `Studio.runRefusal()` gives a text (the session is starting): status `rejected` with that
  text goes back over the bridge, before the protocol is loaded. It does not start later
  when the controller is ready.
- Only the Connect button and `Studio.readyForRun` call `session.connect()`. A new run handler
  starts with `Studio.readyForRun()`; it does not call `connect()` itself.
- Not covered here: a run request that is past this point (connected, in its own preflight)
  is not cancelled by a STOP, a Disconnect or a second request. That belongs to the run
  lifecycle work (run request tokens, one start at a time), which is a separate change.

The fault post-mortem
(`js/studio-postmortem.js`) needs no wait of its own: `reconnect()` resolves only for a
controller that has started up (a gate that had to wait goes into the record as `bootWait`),
and a rejected `reconnect()` ends the recovery as not recovered, with the error and its code
in the record (`reconnectCode`: `ARENA_NO_REPLY`, `ARENA_NOT_READY`,
`ARENA_WRONG_CONTROLLER`, `ARENA_CONNECT_CANCELLED`).

**Automatic recovery** (the post-mortem's reconnect, after a SYSTEM_RESET or after the link
dropped by itself). Four rules, each of which keeps a soak from going on with a controller
that was not reset or is not the one it was:

- **Identity before "connected".** The post-mortem passes the MAC of the connection it is
  recovering: `session.reconnect({ expectMac })`. The gate compares it with the first 0xC2
  reply that decodes, before anything else is sent. Another MAC, or a reply without one,
  ends the gate as `wrong_controller`: the port is closed and `reconnect()` rejects with
  `ARENA_WRONG_CONTROLLER`. The session never was connected, so no subscriber initializes
  that controller and only GET_CONTROLLER_INFO was written to it. The record has
  `identityOk: false` and the message. A manual Connect passes no MAC and connects to what
  is there. Without the gate the session does not ask; the post-mortem's own check after
  the reconnect is still there.
- **A reset that was not sent is no reset.** A SYSTEM_RESET that the controller answered
  with an error status (`resetRefused`), that the session refused to send (`resetUnsent`:
  `ARENA_STARTING_UP`, `ARENA_OUTPUT_INHIBITED`), or that the link rejected before any byte
  of it was written (`resetUnsent`: `ARENA_NOT_SENT`; refused because the link is not
  connected, still queued when the connection ended, or a write that failed) did not reset
  anything: the outcome is `reset-failed` whatever the probes say afterwards. A reset that
  was written and lost its acknowledgement (a timeout, or the port went away with the
  request in flight) is still judged by the probes.
- **A display that is still running means no reset.** When the gate of that reconnect ends
  `display_active`, the controller did not reset (one that has reset runs no display): the
  record has `displayActive: true`, the log says "a display is still running: the controller
  did not reset", and the outcome is `reset-failed` or `self-reset-failed`. This is for the
  automatic recovery only; a manual Connect to a controller with a running display still
  connects.
- **One message.** For `ARENA_NOT_READY` the page shows the message above (`#bootAlert`,
  from the gate) and `Studio.handleControllerFault` shows no banner of its own beside it.
  For `ARENA_WRONG_CONTROLLER` it shows one banner that says another controller answered.

**The dialog** (`#bootWaitOverlay`, `bootWaitDialog` in the classic shell) only shows the wait. It
opens once the controller has said "not ready" or has left a gate request unanswered for 500 ms
(`slowReplyMs`), on any firmware. **It is modal:** while it shows, every other child of `<body>`
is `inert` (no click, no focus, no key reaches it; the elements the dialog made inert are given
back when it closes, and the list is asked again every 250 ms), a capture-phase key handler
keeps the page's window-level shortcuts quiet and keeps Tab on its one control, and that
control is Disconnect. So no run, STOP or Console command can be clicked during the wait.
The wait always ends, and the dialog closes with it: ready, a running display, the refused
connect (at 25 s with the scan pending, at 120 s in the sweep), no answer for 25 s in a row
(29 s for a request under way), Disconnect, or the port going away. A wait can last two
minutes, so the dialog counts the seconds and names the limit of the phase from the wait event
("Reading panel firmware… 47 s (at most 120 s)"); it names none for "Waiting for the
controller to answer", which ends by the silence time.
Disconnect calls `session.disconnect()` directly (the Connect button's disconnect sends commands
first). Remote-control mode starts only on a connected session, so it starts after the gate. It
stays on across a disconnect, so during a fault recovery in that mode the dialog can show under
the page lock: its button is then inert, the remote-control banner and its STOP dialog stay
live (they are that lock's own controls, and the key handler leaves the keys to them), and the
gate ends by itself.

**Link** (`js/arena-link.js`). `connect()` / `open()` / `reconnect()` wait for a teardown in
progress, so the teardown of an old connection cannot clear the reader, writer and port of a new
one. `session.disconnect()` does not close a port that is still being opened (the link would
leave it open); `_open` closes it as soon as it is open, and the session stays *starting* until
then or until the open limit, whichever comes first.

- **A request belongs to its connection.** `send()` / `sendBulkRead()` on a link that is
  closed, closing or lost is refused at once ("not connected"): nothing is queued for a later
  connection. When a connection ends (`close()` or a lost port) the request in flight and every
  queued request, in both lanes, are rejected and the connection generation moves on; a
  request of an earlier generation is never written. The write of a bulk read is raced against
  its request, as an ordinary write is, so a write that stalls in the USB stack ends with its
  connection. A request rejected before any byte of it was written (refused at once, still
  queued when the connection ended, a request of an earlier generation, or a write that
  failed) carries the code `ARENA_NOT_SENT`, with the message it had before; a request that
  was written and then lost its reply does not. (A write that Web Serial rejects is taken as
  not written: at most part of a frame went out, which the controller does not act on.)
- **One teardown, with a limit.** `close()` and a lost connection (`_failConnection`) run the
  same teardown: the link is unusable at once, then the reader is cancelled, reader and writer
  are released and the port is CLOSED (a port left open makes every later Connect fail with
  "The port is already open" until the page is reloaded). A second `close()` returns the
  teardown in progress; a `close()` during the teardown of a lost connection runs after it,
  never beside it. The teardown that ends a connection closes the port that connection opened,
  once. Its port I/O gets 2 s (`closeTimeoutMs`). A reader cancel or `port.close()` that has
  not settled by then is given up: `close()` returns, `connect()` rejects with its own code,
  and that port is refused ("has not closed yet") until its close settles. When the I/O
  settles later, the same teardown still closes the port, and it can be opened again.
- **One port at a time.** `connect()` / `open()` / `reconnect()` on a link that is connected
  return the port in use and do not ask the port chooser; a call made while another one is
  opening a port joins that one; `requestPort()` is refused in both cases, before the chooser.
  So the port in use is never replaced before it is closed (two Connects with two ports leaked
  the first, open). A `close()` during an open closes the port as soon as it has opened. A
  `close()` also cancels a port selection and a reconnect discovery that are still waiting:
  `close()` moves the connection generation on at once, and `requestPort()`, `connect()`,
  `reconnect()` and `_open` compare it after every `await`. A chooser that resolves after
  `close()` does not open its port, `reconnect()` stops looking, and a standalone
  `requestPort()` that resolves late does not replace the port of a newer connection. In
  `reconnect()` a port whose close has not settled is no candidate, asked on every round, and
  a port whose close timed out is never closed a second time (four closes ran in parallel).
- **Any serial read error ends the connection.** `BreakError`, `BufferOverrunError`,
  `FramingError`, `ParityError`, `NetworkError`, any other error from `read()`, and a read
  stream that ends while the link is connected. Bytes were lost or the device is gone, and a
  reply carries no request id, so nothing that arrives afterwards can be matched to a request.
  The request in flight and a file body in progress are rejected, queued requests are rejected
  (a queued STOP is rejected, not acknowledged), nothing more is read or written, the port is
  closed through the shared teardown, and the session emits an involuntary `'disconnect'`.
  Connect on the same port then works without a page reload. Do not restart the reader on the
  port's new stream: what arrives there (the rest of a file body, for example) would be parsed
  as frames.
- **Lanes.** Two FIFO lanes, the foreground one served first; nothing is held and nothing
  overtakes inside a lane. Measured 2026-12-20 with a controller that answers nothing: a STOP
  after a position update that timed out, nothing queued: written at once; a STOP behind the
  next position update or behind a GET_PATTERN_INFO: after 0.5 s (that request's own
  timeout); SET_AO_VOLTAGE 0 after a SET_AO_VOLTAGE that timed out: at once.
- **Known limits.** A reply has no request id. A reply that arrives after its request timed
  out is told apart only by its opcode and a 5 s window (`LATE_REPLY_MS`), and only when the
  request in flight has ANOTHER opcode. A late reply with the SAME opcode as the request in
  flight is not detected: it is accepted as the answer. That includes a reply to a request
  that Disconnect left unanswered and that arrives on the next connection: with another
  opcode it fails the request in flight (the boot gate asks again, see "The gate's requests");
  with the same opcode it is taken for the answer (an old GET_CONTROLLER_INFO reply can decide
  `not_needed` for the new connection). After a gate request that failed this way, its own
  reply is still to come; when the controller takes longer than the 300 ms pause to send it,
  the same rule applies to it. A pattern file body that is still arriving after its download
  was given up, or when a port is opened again, can be read as frames. The planned fix is a
  request tag in the firmware's replies.

**Cache key.** `arena_studio.html` loads `js/arena-wire-g6.js`, `js/arena-link.js`,
`js/arena-session.js` and `js/studio-postmortem.js` with the same
`?v=` key (`tests/test-arena-boot-gate.js` checks it). Change all four when the gate's contract
between page, session, link, wire module and post-mortem changes, so that a cached module from
before cannot meet the new page.

**Not part of the gate.** The 8 s "reading SD card…" listing lock (`patScanLock`, issue 311) is
taken at every listing: "panels ready" says nothing about the SD card. The gate goes on polling
if replay takes the output interlock while the controller starts up (its requests only read).

Tests: `tests/test-arena-boot-gate.js` (the real link, session and runner over a fake port, and
the page's real Connect handler, run handlers, STOP and Console handlers cut out of
`arena_studio.html`), `tests/test-arena-link-recovery.js` (the connection rules: A requests and
their connection, B the teardown, its limit and one port at a time, C read errors),
`tests/test-arena-link.js` (framing, correlation, timeouts, lanes, bulk reads),
`tests/test-arena-wire-g6.js` (the reply shapes of 0xC2),
`tests/test-studio-postmortem.js`.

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
