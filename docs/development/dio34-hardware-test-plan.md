# Digital IO 3/4 and input edge logging: hardware test plan

Status 2026-12-11: written with the feature, **not run yet**. Neither the firmware branch nor the
Studio controls have been on hardware.

This plan covers the whole feature:

- **Firmware:** `LED-Display_G6_Firmware_Arena`, branch `feat/dio34-edge-events` (contract:
  `src/DioPair.h`; commands SET_DIO34 0xAE, GET_DIO34 0xAF, 0xAA channel 3 | 4; telemetry STATE
  kind 15).
- **Studio:** the Console I/O panel's Digital IO 3/4 controls, ⚙ Settings → Run logging →
  Controller events (drain interval), and the `cs` rows in the run log (format:
  `telemetry-logging-reference.md` § 2.5.1).

## What runs without a bench

| Check | Command | State |
|---|---|---|
| Wire encoders / decoder, capability bit | `pixi run test -- arena-wire` | passes |
| Record decoding, edge events, drain interval, Worker timer chain | `pixi run test -- arena-telemetry` | passes |
| Show / hide rules, rig plan, "not recorded" wording, readout, page wiring | `pixi run test -- studio-dio34` | passes |
| Rig `io:` schema for ports 3/4 | `pixi run test -- roundtrip-v3` (suite N12io34) | passes |
| Rig Python path (`stimulus_core`) | `cd rig && pixi run test-stimulus` | passes |
| Bench script's own decoder | `pixi run test -- dio34-bench` | passes |
| Load: GET_HEALTH ver 5 / ver 6 / short reply, summary math, live line, 1 Hz reader | `pixi run test -- studio-load`, `pixi run test -- arena-wire` | passes |
| Page layout, themes, contrast, replay freeze | `pixi run studio-smoke` | passes |
| Firmware codec | firmware repo: `pixi run pytest tests/test_telemetry_codec.py` | passes (firmware session) |

Everything below needs a controller.

## Equipment

- One arena_10-14 controller flashed with `feat/dio34-edge-events` (USB serial, for example
  `/dev/cu.usbmodem216096301`). Panels are not needed except for the running-pattern checks.
- An SD card with at least one multi-frame pattern, for the running-pattern checks. Note its
  slot number (1-based).
- 1 BNC tee and 3 BNC cables (loopback stage).
- Digilent Analog Discovery 3 with the BNC adapter or 2 BNC-to-clip leads (scope and generator
  stages). Close the WaveForms app first; it holds the device.
- Two 330 Ω resistors for the generator leads (recommended, not required).
- For the last section: a controller with firmware **without** the capability bit (any current
  `main` build), and, if one is at hand, an arena_10-10 **v1** board.

On this Mac the AD3 needs Homebrew Python: `/opt/homebrew/bin/python3.14` with `pyserial`
installed (`/opt/homebrew/bin/python3.14 -m pip install pyserial`).

**Never run the firmware repo's `pixi run test-serial`: the whole suite formats the SD card.**
Run single files only.

## The rate cap

The firmware accepts at most **10 edges per 10 ms on both ports together (1000 per second)**:
`kWindowBudget` and `kThrottleMs` in `src/DioPair.h` (lowered from 32 on 2026-12-11, firmware commit
8f14286). The script takes the same number as `--window-budget` (default 10) and derives its test rates
and the pacing of its own pulses from it, so a later change needs only that option. A burst of more
than 10 edges inside 10 ms writes an overflow marker; the loopback stage paces Digital IO 1 at one
level change per 3 ms for that reason.

## Safety rule for the cables

The two ports can be outputs. An output wired to another output (Digital IO 1, a generator)
fights it. So:

1. Plug a signal source in **only when the script asks**. It puts the pair in input mode first.
2. The stages that drive the ports as outputs (`nocable`, `scope`) must have no source connected.
3. In the Studio, switching to Outputs asks for confirmation for the same reason.

## Part A: firmware over serial (scripted)

Script: `scripts/dio34-bench/dio34_bench.py`. It talks to the controller directly (no Studio, no
bridge), prints PASS / FAIL per check, and writes a JSON report. It drains and frees the
controller's telemetry ring, and it never writes to the SD card.

```bash
/opt/homebrew/bin/python3.14 scripts/dio34-bench/dio34_bench.py --port /dev/cu.usbmodem216096301 --stage nocable --report dio34-nocable.json
```

Run the stages in this order. Stop at the first stage that fails and report it.

### A0. Firmware repo's own tests (no cables)

In the firmware worktree:

```bash
pixi run pytest tests/test_dio34.py --transport=serial --port /dev/cu.usbmodem216096301
```

With the loopback cable of stage A3 in place (Digital IO 1 → Digital IO 3):

```bash
DIO34_LOOPBACK=1 pixi run pytest tests/test_dio34.py --transport=serial --port /dev/cu.usbmodem216096301
```

### A1. `--stage nocable` — nothing connected to Digital IO 3/4

| ID | Check | Pass |
|---|---|---|
| T1a | State after "inputs, logging off" | mode 0, edges 0 |
| T1b | Pair mode and edge selection round trip (5 combinations, inputs ↔ outputs ↔ inputs) | every GET equals the SET |
| T1c | Open inputs read a level | reported, not judged |
| T3a–d | Refusals: mode 2, reserved bits 7:4, outputs with edges, short command | each refused |
| T3e–f | 0xAA channel 3 and 4 while inputs | refused; the text names SET_DIO34 |
| T3g | A refused command changes nothing | mode and edges unchanged |
| T4a–c | Recording flag follows SET_TELEMETRY | set, clear, set |
| T2 | Output drive on 3 and 4 reads back (1, 0, 1 on each) | level equals the command |
| T2b | A new output session after a HIGH one starts LOW | both 0 |
| T2c | Driving outputs logs no edges | 0 events |

### A2. `--stage scope` — AD3 scope only

**Cables:** AD3 scope **1+** on the center pin of Digital IO 3, scope **2+** on the center pin
of Digital IO 4, **1−**, **2−** and AD3 **GND** on a BNC shell. W1 and W2 **not** connected.

| ID | Check | Pass |
|---|---|---|
| T2d | Output levels on each port | HIGH ≥ 4.0 V, LOW ≤ 0.4 V |
| T2e | Glitch check: HIGH session → inputs → outputs, 10 times, 1 MS/s for 32.8 ms around each switch | both ports stay below 0.8 V |

Limit: 1 MS/s cannot see a glitch shorter than about 1 µs. If T2e passes and a faster look is
wanted, repeat by hand on a bench scope with a rising-edge trigger at 1 V on Digital IO 3 while
running `--stage nocable`.

### A3. `--stage loopback` — self-generated edges, exact counts

**Cables:** BNC cable from **Digital IO 1** to a **BNC tee**; the tee's other two ends to
**Digital IO 3** and **Digital IO 4**. The script sets Digital IO 1 to a programmable output
and pulses it over USB, so the edge count is exact.

**No tee?** Two variants cover everything except T6b (the same edge stamped on both ports):
`--two-cables` (one cable Digital IO 1 → Digital IO 3, a second Digital IO 2 → Digital IO 4; the
script pulses both outputs, so "other port silent" tests the edge selection itself) or
`--single-port 3` / `--single-port 4` (one cable from Digital IO 1, run once per port; the open
port must log nothing). Use an SD slot whose pattern matches the firmware's arena size for
`--pattern-id` (a 2×10 pattern is refused by a 4×10 build).

```bash
/opt/homebrew/bin/python3.14 scripts/dio34-bench/dio34_bench.py --port /dev/cu.usbmodem216096301 --stage loopback --pattern-id 1 --report dio34-loopback.json
```

| ID | Check | Pass |
|---|---|---|
| T5 | Each port × each choice (rising, falling, both, off), 10 pulses | exact count, right polarity, counts consecutive, the other port silent (8 checks) |
| T6a | Both ports logging both edges | 20 edges on each, counts consecutive per port |
| T6b | The same physical edge on both ports | timestamps within 100 µs |
| T9 | Reconfigure during capture: both → rising → off → falling, 5 pulses each, no drain between | exactly `[1,0]×5, 1×5, (none), 0×5` |
| T11 | Delivery lag with a poll every 10, 25, 50, 100, 500 ms | every edge arrives within the interval + 20 ms; median and max are recorded |
| T10a | 50 pulses while pattern `--pattern-id` plays at 100 fps | 100 edges per port, none lost, no overflow |

T11 here measures the controller and USB side: the age of each edge (controller clock) when the
reply that carries it is built. Part B repeats it through the Studio.

### A4. `--stage ad3gen` — known pulse trains

**Cables, step 1 (the script checks the generator before the controller is connected):** W1 to
scope 1+, W2 to scope 2+, 1− and 2− to AD3 GND.
**Step 2, when the script asks:** add W1 (with 1+) to the center pin of **Digital IO 3** and W2
(with 2+) to the center pin of **Digital IO 4**, AD3 GND to a BNC shell; a 330 Ω resistor in
series with each signal lead is recommended.

```bash
/opt/homebrew/bin/python3.14 scripts/dio34-bench/dio34_bench.py --port /dev/cu.usbmodem216096301 --stage ad3gen --pattern-id 1 --report dio34-ad3gen.json
```

| ID | Check | Pass |
|---|---|---|
| T0 | Generator levels before connecting | 0 to 5 V (min ≥ −0.4 V, max 4.0 to 5.4 V) |
| T7a | Timestamp accuracy at 100 Hz and 400 Hz (both edges logged, 80 % of the cap), 2 s each: mean period | within 200 ppm of the generator (two crystals) |
| T7b | Every rising edge against the fitted line | within 50 µs |
| T7c | High time | reported |
| T7d | Accepted-edge counts | consecutive |
| T6d | Both ports at once, 100 Hz and 70 Hz, rising | about 200 and 140 edges in 2 s, no overflow |
| T8a | 400 Hz, both edges = 800 edges/s (cap 1000/s) | about 800 edges, no overflow, counts consecutive |
| T8b | 5 kHz, both edges = 10 000 edges/s | overflow markers are written |
| T8c | Accepted edges in any 10 ms window | more than 0, never more than 10 |
| T8d | GET_DIO34 overflow count | equals the last marker's episode number |
| T8e | Marker episode numbers | increase by one |
| T8f | Controller after the burst | answers within 100 ms |
| T8g | Recovery: 100 Hz afterwards | about 200 edges, no new overflow |
| T10b | 200 Hz for 5 s while pattern `--pattern-id` plays (SD reads) | about 1000 edges, none lost, no overflow |
| T10c | Period during SD reads | within 100 µs of 5000 µs |

The 50 µs and 100 µs limits are first guesses: `DioPair.h` says the timestamp is late by the
interrupt latency, "normally about 1 µs, more while another interrupt runs". Record the measured
maxima; if they are well inside the limits, tighten them, and if not, report the numbers to the
firmware session before changing anything.

### A5. Not covered by the script

- **Crash-history interaction.** Edge records share the 64 KiB ring. After stage A4, read
  GET_HEALTH / the ring `dropped` counter in the Studio and note whether the burst evicted
  older records. At the cap (1000 records/s) the ring fills in about 4.7 s if nothing drains it; the
  script drains throughout, so also repeat stage A4 once with the Studio connected but **not** logging.
- **Edges lost at a reset.** Not tested; documented limit.

## Part B: Arena Studio (manual, about 20 minutes)

Serve this branch (`pixi run serve`, open `http://127.0.0.1:8000/arena_studio.html`), start the
bridge (`pixi run bridge`), use the rig **g6_3x10of14** (it lists ports 3 and 4), unlock advanced
mode, and connect. Keep the loopback cabling of stage A3 for B3 to B6.

| ID | Step | Expect |
|---|---|---|
| B1 | Connect; open Console → I/O | A "digital io 3/4" block with Inputs selected; both levels shown; the log has no error line and the arena shows no error glyph |
| B2 | Read | One log line: mode, edges, levels, overflows |
| B3 | With **no** bridge logging: set Digital IO 3 "log edges" to both | The note turns amber: "Edges are NOT reaching a log …"; SET_DIO34 appears in the log with status ok |
| B4 | Start Console logging (FicTrac panel → log on). In Controller ▾ set Digital IO 1 to out_programmable, Apply. Toggle Digital IO 1 HIGH / LOW a few times | The note reads "Recording edges … collected every 50 ms"; each toggle adds a line to "recent edges" with the right arrow and a plausible interval; the Digital IO 3 level follows |
| B5 | Set Digital IO 4 to rising; toggle again | Lines for both ports; port 4 only on LOW→HIGH |
| B6 | ⚙ Settings → Run logging → Controller events: step through 10, 25, 50, 100, 500 ms, toggling Digital IO 1 about 20 times at each (Clear between) | "delivery lag" max stays below the interval + about 20 ms at each setting; the log says "collecting controller events every N ms" |
| B7 | Hidden window: at 50 ms, run the AD3 at 10 Hz into Digital IO 3 and 4 (command below, stage A4 cabling; log rising edges) with Console logging on, then cover the Studio window completely with another window for 60 s | The connect-time log line names the timer ("… worker timer"). In the downloaded log the kind-15 rows keep arriving in batches about 50 ms apart (`rx` column) for the whole minute, not once per second |
| B8 | Record a short run (any protocol) with edge logging on while the AD3 runs at 10 Hz | The run log has `cs` rows of kind 15 for the whole run; trial quality verdicts are unchanged by them |
| B9 | Stop logging; download the log | the `stream_schema` event lists `cs` kind `15: dio_edge`; a `dio34_config` event per configuration; `run_metadata` controller snapshot has `dio34` |
| B10 | **Unplug the loopback cables.** Click Outputs, confirm | The input rows are replaced by two LOW / HIGH toggles; note says "Outputs: no edge logging" |
| B11 | With the scope leads of stage A2: toggle each output | The BNC follows (≥ 4.0 V / ≤ 0.4 V); the pressed button matches the level |
| B12 | Click Inputs | Back to inputs, edge logging off on both |
| B13 | Switch the rig to one that does not list ports 3/4 (for example `cshl_g6_2x10`), reconnect | Controls hidden; one dim line: "Digital IO 3/4: not listed in this rig's file …" |
| B14 | Debug ▾ → telemetry off; rig back to g6_3x10of14; select edges | Amber note: "Edges are NOT being recorded: the controller's event recording is off" |
| B15 | Edit a copy of the rig file: port 3 `role: in`, `edges: rising`; port 4 `role: in`, `edges: both`; reconnect | Log line "rig io defaults applied … Digital IO 3/4→inputs (edges rising / both)"; the selects show it |
| B16 | Rig file with port 3 `in` and port 4 `out_programmable`; then with only port 4 `out_programmable` | Warning "… not applied" each time; nothing sent; the pair stays inputs |
| B16b | Rig file with ports 3 and 4 both `out_programmable` (port 4 `default: 1`), **nothing plugged into the connectors**; reconnect | The same "Make Digital IO 3 and 4 both OUTPUTS?" question appears; Cancel leaves inputs and logs "left as inputs"; OK gives outputs with Digital IO 4 HIGH and the log line "Digital IO 3/4→outputs (LOW, HIGH)" |
| B16c | In input mode, change the two "log edges" selectors quickly one after the other | Both selectors end on what the controller reads back (Read agrees) |
| B17 | Replay a run log (Protocol ▾ → Replay) | ⚙ Settings → Controller events is greyed out with the other logging rows |

For B7 and B8 the signal comes from the AD3 alone (the Studio holds the serial port); the script
checks the levels, then asks for the cables:

```bash
/opt/homebrew/bin/python3.14 scripts/dio34-bench/dio34_bench.py --gen 10
```

To check B8 offline:

```bash
gzip -dc run.jsonl.gz | grep -c '"cs",[0-9]*,[0-9]*,[0-9]*,15,'
```

## Part C: firmware without the feature, and a v1 arena_10-10 board

| ID | Setup | Step | Expect |
|---|---|---|---|
| C1 | Controller with a firmware build without 0xCB bit 7 | `dio34_bench.py --port … --stage absent` | T12a passes; the script sends nothing else; no error glyph on the arena |
| C2 | Same controller, Studio, rig g6_3x10of14 (lists the ports) | Connect, open Console → I/O | No Digital IO 3/4 controls, no hint line, no error glyph, no failed command in the log; "rig io: Digital IO 3/4 not applied — this controller firmware does not have them" appears only if the rig asks for a mode |
| C3 | Same | Connect a controller with the new firmware, disconnect, then connect the old-firmware controller in the same page | Controls disappear and stay hidden (the gate needs a firmware read from the current connection) |
| C4 | arena_10-10 **v1** board with the new firmware, rig that does **not** list ports 3/4 | Connect | Hint line only; nothing is sent beyond GET_DIO34 |
| C5 | Same board, rig that lists the ports (wrong on purpose) | Connect, select edges | Controls show, levels read LOW, no edges ever arrive, nothing breaks |
| C6 | arena_10-10 **v2** board, rig that lists the ports | Repeat A1 and A3 | As on the arena_10-14 |

## Part D: controller load estimate (GET_HEALTH ver 6)

Firmware: branch `feat/cpu-load-monitor` (contract: `src/Health.h`, "CPU load ESTIMATE"). It is
independent of the Digital IO 3/4 branch; D1 needs only the load firmware, D2 needs **one build with
both** features. "Busy" is an estimate of loop time above the idle floor, not a frame-timing check, so
the limits below are first guesses: record the numbers.

### D0. Firmware repo's own tests (no cables)

```bash
pixi run pytest tests/test_health.py --transport=serial --port /dev/cu.usbmodem216096301 --pat 1
```

### D1. `--stage load` — nothing connected to the BNCs

```bash
/opt/homebrew/bin/python3.14 scripts/dio34-bench/dio34_bench.py --port /dev/cu.usbmodem216096301 --stage load --pattern-id 1 --fps 500 --report load.json
```

| ID | Check | Pass |
|---|---|---|
| L1 | Idle value, display stopped, 4 s | reported: busy, five sections, interrupts, loops/s |
| L1a–f | Windows complete once per second (900 to 1200 ms); sections add up to busy; idle under 30 %; over 1000 loops/s; since-boot peak ≥ current | each holds |
| L2 | Pattern `--pattern-id` at `--fps` (500 for the high-rate case; repeat at 100 and at the rig's usual rate), 6 s | reported |
| L2a–d | Display share above idle; loop slower than idle; no window dropped; back to the idle value within 5 points after STOP | each holds |
| L3 | Cost of reading the event ring: every 100 ms against every 10 ms, display stopped, 5 s each | reported per arm |
| L3a | The 10 ms preset costs less than 20 points over the 100 ms one | holds |

On a firmware without the load estimate the stage reports SKIP and sends nothing beyond GET_HEALTH
(and not even that without the health capability bit).

### D2. `--stage loadedges` — AD3 on Digital IO 3 (cabling of stage A4)

```bash
/opt/homebrew/bin/python3.14 scripts/dio34-bench/dio34_bench.py --port /dev/cu.usbmodem216096301 --stage loadedges --report loadedges.json
```

| ID | Check | Pass |
|---|---|---|
| L4 | Edge logging on Digital IO 3 (both edges), no signal, ring drained every 20 ms | reported (baseline) |
| L4 | 5 kHz square (10 000 edges/s, over the 1000/s cap) for 5 s | reported: busy, interrupts, loops/s |
| L4a | The input really was over the cap | overflow count rose |
| L4b | The loop keeps running | over 1000 passes/s |
| L4c | Windows stay about 1 s | ≤ 1500 ms |
| L4d | Load returns to the baseline within 5 points after the signal stops | holds |

The Digital IO edge interrupt is not one of the wrapped interrupts, so its time shows up as busy time
in whichever section it interrupted, not in the interrupt share.

### D3. Arena Studio (manual)

| ID | Step | Expect |
|---|---|---|
| D3a | Connect a controller with the load firmware, Console view | A "load" line in the top strip within 2 s: busy %, a five-part bar, the since-boot peak; in a wide window also loops/s and interrupts %. It changes about once per second |
| D3b | Hover the bar and the numbers | The tooltip names the five sections with their shares and says it is an estimate |
| D3c | Play a pattern from the Console at a high frame rate | The display part of the bar grows; STOP brings it back |
| D3d | ⚙ Settings → Run logging → Controller events: 100 ms, then 10 ms, with Console logging on | The change in busy % matches L3 roughly |
| D3e | Record a short run with at least two conditions | At run end one log line "controller load (estimate, N windows): busy mean … 95th … max … display … slowest loop rate …"; the run log has `cl` rows about 1 s apart, a `stream_schema` event naming `cl`, and one `controller_load_summary` with `trials[]` and `conditions[]` |
| D3f | Cover the Studio window during a recorded run | `cl` rows keep arriving once per second |
| D3g | Connect a controller with older firmware (health ver ≤ 5) | No load line, no zeros; exactly one GET_HEALTH is sent for it per connection; no `cl` rows |
| D3h | Start a replay (Protocol ▾ → Replay) while connected | The load line stops updating and says "not updating" after 3 s; nothing is sent |

## Part E: active panel rows (GET_ACTIVE_ROWS / SET_ACTIVE_ROWS)

One firmware build drives 1 to N of its panel rows; the count is stored in the
controller's EEPROM (firmware `src/ArenaRows.h`). Frames and SD patterns must match
it exactly. The firmware reports the setting only when `GET_FIRMWARE_VERSION` says
`ver` >= 2; the script and the Studio send nothing to older firmware.

### E0. Firmware repo's own test (no cables)

```bash
pixi run pytest tests/test_active_rows.py --transport=serial --port <device>
```

One file only. Never `pixi run test-serial`: the whole suite formats the SD card.

### E1. `--stage rows` — nothing connected

```bash
pixi run python scripts/dio34-bench/dio34_bench.py --port <device> --stage rows --report rows.json
```

Runs alone. It changes the stored setting and puts back what it found (it erases the
setting again when nothing was stored). `--rows N` picks the row count to test; the
default is 3 on a 4-row build, otherwise one row fewer than the build.

| Check | Pass when |
|---|---|
| R1 | `GET_ACTIVE_ROWS` is valid and 0xCB `rows` equals the active rows |
| R2 | set N: the reply and a new read both say N rows, stored; 0xCB `rows` = N |
| R3 | an N-row dark frame is shown, at 16 levels and at 2 levels |
| R5 | a frame of the build's full row count is refused |
| R4 | the setting is refused while the display runs (all-on) |
| R6 | a row count above the build is refused and changes nothing |
| R7 | the setting found at the start is back |

If R7 fails the script says so on stderr: set the rows by hand in the Studio
(Console → Controller ▾ → Panel rows).

### E2. Arena Studio (manual, about 10 minutes)

Connect, open Console → Controller ▾, unlock "advanced".

1. "Panel rows" shows the rows in use, the rows of the build and where the value
   comes from. On firmware without the setting the controls are greyed out and the
   line says so; the log shows no error and the arena no error display.
2. Pick 3, Set. A dialog names the panel count and says the value is stored in the
   controller. Cancel: nothing is sent. Set again and accept: the display stops, the
   log shows the command and the read-back, the status line says "3 of 4 rows · stored".
3. Without reconnecting: the firmware line in the provenance box reads `3x10`, and a
   Test display figure appears on the three rows (a non-explicit session rig follows
   the controller to a 3-row rig).
4. Pick a 4-row session rig by hand (⚙ Settings, advanced mode): a dialog offers to set
   the controller to 4 rows. Decline: the status line and the log warn that the rig has
   4 rows, Test display refuses to stream, a run is refused with a banner, and the
   dialog does not come back for the same rig and setting. Pick the 3-row rig again
   (no dialog, they agree). In safe mode there is no dialog, only the warning.
   Batch programming: the range field starts as every panel of the rig (1-30 for a
   3×10 rig); "Program set" with 1-40 at 3 rows is refused before anything is sent.
5. Patterns: select a 4×10 pattern and press "Send trial params": the Console refuses
   and names both geometries; the arena shows no error display. Upload a 4×10 pattern:
   it uploads, with a warning in the log.
6. Run a protocol that uses a 4×10 pattern: the run is refused with a banner before
   anything is sent.
7. Record a short run with matching patterns: the log's `run_metadata` line has
   `controller_rows: {active: 3, build: 4, cols: 10, source: "stored"}`.
8. Erase: after the dialog, the line reads "4 of 4 rows · nothing stored".
9. Power-cycle the controller between steps 2 and 8 once: the setting is still there.

## Part F: panel temperatures (GET_PANEL_DIAG 0xD6)

Needs controller firmware with the `panel_diag` feature and panel firmware with the query on
**every** panel (a panel without it shows PE04 until the next picture). No cables.

1. Connect, open Console → Panel temps. On firmware without the feature the buttons are greyed
   out and the status says so; nothing is sent.
2. Read: a dialog names the panel count and PE04. Cancel: nothing is sent. Read again and accept:
   the display stops, the grid fills with one temperature per panel in arena positions (panel 1
   bottom left), and the log has one summary line. No panel shows an error code.
3. Hover a cell: average, last sample, sample count and the counters.
4. Repeat: the numbers refresh every 5 seconds and settle as each panel's average fills
   (one sample per read, eight in the average). Read again does not ask a second time.
5. With Repeat on, play a pattern from Arena Trial: Repeat turns itself off with
   "stopped: the display is running" and the pattern keeps playing.
6. Touch or warm one panel: its cell gets the strongest tint within a few repeats.
7. Start a run with Repeat on: Repeat turns off, the run is not disturbed.
8. Disconnect and reconnect: the grid is empty and Read asks again.
9. On an arena with empty positions (for example 20 panels on a 3×10 ring): the empty
   positions show ✕, the rest show temperatures, and Repeat keeps running.

## Part G: I/O tool, rig bridge names, temperature read (manual, about 10 minutes)

Cables: none for steps 1 to 9. Step 10 needs one BNC cable from Digital IO 1 to a scope
or a meter and is optional. Start in advanced mode (the 🛡 chip).

**I/O tool (Console → I/O)**

1. Connect. Each row (Analog Out, Digital IO 1, Digital IO 2) shows "now: …" within a
   second. The Controller ▾ menu has no I/O roles.
2. Digital IO 1: set the role to `out_programmable`, press **Apply rig I/O**. The row shows
   "now: out_programmable · LOW" (or the rig's default level).
3. Press **HIGH** on Digital IO 1. The button lights and the row shows "· HIGH". Press
   **LOW**: the same for LOW. There is no Set button.
4. Digital IO 2: leave the role on "leave as is". Its "now" text shows the role the
   controller has (for example `in_trigger`) and is not amber. While that role is not
   `out_programmable`, its LOW / HIGH are greyed; a click is refused with a log line.
5. Set the Digital IO 2 selector to `out_programmable` and do NOT apply. The "now" text
   turns amber: the controller's role is not the one asked for. Set it back to "leave as
   is": the amber goes.
5a. Digital IO 1 (an output from step 2): set the selector to "off" and do NOT apply. The
   "now" text turns amber and LOW / HIGH still work (the controller is still an output).
   Press **Apply rig I/O**: the row shows "now: off · …", not amber, LOW / HIGH are
   greyed and a click is refused with a log line. Set the role to `out_programmable` and
   apply: LOW / HIGH work again.
6. Analog Out: type 2500, press **Set**. The row shows "now: 2500 mV". Press **Apply rig
   I/O**: it goes back to the rig's default (5000 mV on the lab rigs).
6a. Console → LED: press **Set** (or **OFF**). The Analog Out row in the I/O tool changes to "was: … mV"
   (another control changed the output). Press **Read state**: it reads "now: …" again.
   Hover a "now" text: the tooltip ends with the time of the read.
6b. Optional, with a protocol loaded: start a run. All three rows show "was: …" and no
   level button is lit; LOW / HIGH are refused with a log line. A moment after the run
   ends the rows read "now: …" again.
7. Lock advanced mode (safe mode). The four role selectors are disabled and **Apply rig
   I/O** is greyed; LOW / HIGH still work. Unlock again.

**Names**

8. Run view: the strip reads "rig bridge" with a Connect button. Console: the tool is
   "Closed loop", its first row is "rig bridge", and the checkbox reads "log Console
   session". Connect the bridge in one view; the other shows it connected.

**Temperature read and a display command (Console → Panel temps)**

9. Press **Read**. While it runs, press **All on** in the bench strip. The arena stays
   lit, the read ends, and the log says "another display command was sent". Press **All
   off**, then **Read** again: it completes as before (✕ on empty positions).

**Optional, one cable**

10. Scope or meter on Digital IO 1: HIGH reads about 5 V, LOW about 0 V.

## Part H: Analog In calibration, Panels info, PWM on Digital IO 3/4 (manual, about 15 minutes)

Arena: arena_10-14 with all 20 panels, controller firmware with feature bits 7 to 10
(`ai_cal_short_span`, `panel_tail`, `dio34_pwm`). Start in advanced mode (the 🛡 chip).
Cables: none for steps 1 to 6 and 11 to 15. Steps 7 to 10 need one BNC cable from Analog
Out to Analog In 1 (unplug the LED driver from Analog Out first). Step 16 needs a scope or
a meter on Digital IO 3 and is optional. Have one short protocol loaded for steps 4 and 9
(any open-loop protocol of a few trials).

**Panels info (Console → Panels info)**

1. Connect and open the tool. Press **Read**. All 20 cells show a temperature; the status
   reads "read hh:mm:ss". No cell shows ✕.
2. Press **All on** in the bench strip (or start a pattern in the Trial tool at 10 frames a
   second or more). Within a few seconds the line under the grid reads "Live: 20 panels
   reporting while the display runs." Click a cell: its details show a temperature age
   under 3 s.
3. Press **All off**. Within about 5 s the line changes to "Not live: …" and the cells
   look dimmed (old values). They must not stay "Live".
4. With the tool still open, go to the Run view and run the protocol to its end. The Studio
   stays in the Run view during a run, so the grid cannot be watched then (the tool reads
   only while the Console is visible). After the run, open the Console again: within a few
   seconds the line under the grid is current again ("Live: …" while a pattern plays,
   "Not live: …" otherwise), and the Console log shows no line from this tool for the
   time of the run.
5. No bench step. The slower read during a run and the pause during the closed loop cannot
   be seen on the screen (see step 4); `tests/test-studio-panels-info.js` checks that plan.
6. Advanced: press **Program…**. The grid becomes a selector; **Differ from image**,
   **All present** and **None** change the selection and the count text. Leave without
   programming.

**Analog In calibration (Console → Analog In)**

7. With the loopback cable in place: method **Analog Out loopback**, channel Analog In 1,
   press **Start** and confirm both questions. The message reads "Analog Out is at 500 mV
   …". Press **Sample** twice (second point at 4500 mV), then **Commit**. The state line
   ends with "stored". Then set Analog Out to 2500 mV in the I/O tool, type `2.5` in the
   "true voltage" field and press **Check**: the row says "pass".
8. Cancel restores the output: in the I/O tool set Analog Out to 1800 mV. **Start** the
   loopback method again, then **Cancel**. The message reads "cancelled: the stored
   calibration is unchanged" and the I/O tool's Analog Out row reads 1800 mV after **Read
   state**.
9. A run is refused while a calibration is open: **Start** again, then go to the Run view
   and press Run. A banner reads "An Analog In calibration is open in the Console. Commit
   or Cancel it, then run." Nothing starts. Go back and press **Cancel**.
10. Disconnect during a calibration: **Start** again (Analog Out goes to 500 mV), then
    press **Disconnect** in the top bar. The log shows "analog cal: cancelled (held points
    dropped)" before the link closes. Connect again: the I/O tool reads Analog Out at the
    level it had before Start and **Start** is enabled. The Check rows of this controller
    are still listed (they are kept per controller address).
11. No cable needed: press **Read** in the calibration row. The table shows the record;
    **Copy record** puts the JSON on the clipboard. Its `note` says the file is a copy
    and the controller holds the calibration in force.
12. Lock advanced mode (safe mode): **Start**, **Sample**, **Commit**, the deadband **Set**
    and **Clear calibration** are refused; **Read**, **Check** and **Cancel** still work.
    Unlock again.

**PWM on Digital IO 3/4 (Console → I/O, Digital IO 3/4 rows; the session rig must list ports 3 and 4)**

13. Press **Outputs** and confirm. Each port shows a duty field and **Set PWM**; the line
    under the controls says the controller sets a duty to 0 % after 10 s without a
    command.
14. Type 25 for Digital IO 3, press **Set PWM**. The row reads "now: PWM 25.0 % at 1 kHz".
    Wait 30 s: it still reads 25 % (the Studio keeps the controller awake) and the log
    shows no line per read.
15. Press **Disconnect**. The log shows "Digital IO 3 0 % (disconnecting)" before the link
    closes. Connect again: Digital IO 3 reads LOW.
16. Optional, with a scope on Digital IO 3: set 25 % at 1000 Hz and check the waveform
    (250 µs HIGH per 1 ms). Set the frequency field to 100, press **Set**: 2.5 ms HIGH per
    10 ms. Then close the browser tab instead of disconnecting: the output goes LOW within
    about 10 s.

What these steps check from the 2026-12-16 review: step 3 (a stalled live table goes stale
on the screen), step 4 (the tool is current again after a run and logs nothing during
it), steps 8 to 10 (Cancel, a run and Disconnect with an open calibration),
steps 14 to 16 (keep-alive, Disconnect and the controller's host timeout).

## Part I: a session rig changed while connected (manual, about 3 minutes)

A rig picked in ⚙ Settings while connected is applied to the controller at once. The serial
port stays open. Use advanced mode. No cable is needed.

1. Connect. Open the Console, I/O tool. Note the "now:" readings and the Analog Out level.
2. ⚙ Settings → unlock the rig (padlock) → pick another rig with the same arena size and a
   different `io:` block.
   **Expected:** the Console log shows "session rig → … applying it to the connected
   controller", then the "rig io defaults applied" line of the new rig, then "applied to the
   controller". The role selectors and the "now:" readings in the I/O tool match the new rig.
   The controller stays connected.
3. Look at the Qwiic tool (or the log).
   **Expected:** a new scan ran; the devices are compared with the new rig's `peripherals:`.
4. Start a test run. During the run, pick another rig.
   **Expected:** the selector goes back to the rig in force; a banner says the rig was not
   changed because a run owns the controller. Nothing is sent.
5. Pick the first rig again and lock the padlock.
   **Expected:** the I/O tool shows the first rig's roles and levels again.

## Part J: the Program… selector in Panels info (manual, about 2 minutes)

Advanced mode. Nothing is programmed in these steps.

1. Console → Panels info → tick "Program…".
   **Expected:** the temperatures are gone; each box shows its panel number in large type.
2. Press "All present".
   **Expected:** only the panels the scan found are outlined (positions 1 to 20 on a rig with
   20 panels); no box of an empty row is outlined. The log names the count and the range.
3. Untick "Program…".
   **Expected:** the temperatures are back.

## Part K: Digital IO 3/4 direction against the rig file (manual, about 1 minute)

Advanced mode, session rig `g6_3x10of14` (its file asks for inputs). Unplug anything that
drives Digital IO 3 or 4 first.

1. Console → I/O. **Expected:** beside the Inputs / Outputs buttons: "now: Inputs", not amber.
2. Press Outputs and confirm. **Expected:** "now: Outputs (rig: Inputs)" in amber; the hover
   text names Apply rig I/O.
3. Press "Apply rig I/O". **Expected:** the pair is inputs again; "now: Inputs", not amber.

## Results

Fill in after each session (date, firmware label from the script's first line, who).

| Date | Firmware | Stage | Result | Notes |
|---|---|---|---|---|
| 2026-12-13 | d777c514 3x10 soak/ai-plus-replay | `load` (D1), pattern 17 at 500 fps | 11/11 pass | idle 5.7 % busy; playing 43.3 % (display 38.1 %); 10 ms vs 100 ms event reads +0.0 points |
| 2026-12-13 | same | `rows` (E1), 3 rows then `--rows 2` | 12/12 pass, twice | the stored 3 rows were restored both times |
| 2026-12-13 | same | `nocable` (A1) | 24/24 pass | open inputs read 3 = HIGH, 4 = LOW before the output test, both LOW after |
| 2026-12-13 | same | `loopback --two-cables` (A3) | 16/16 pass, T6b skipped (needs a tee) | lag median 7.3 / 13.8 / 24.7 / 37.5 / 347 ms at 10 / 25 / 50 / 100 / 500 ms polls |
| 2026-12-13 | same | Studio by hand (parts B, D3, E2, F, cut down), M. Reiser | works | 20 panels on a 3×10 ring: Panel temps stopped at the empty row; changed to mark those positions ✕ and go on; rechecked on the arena the same evening |
| | | `scope`, `ad3gen`, `loadedges`, Part C | not run | need the Analog Discovery 3; second controller not available |

## Proposed additions to the firmware repo's `tests/test_dio34.py`

Not applied (the firmware repo belongs to another session). The bench script already covers
these; moving them into the firmware suite would let them run with its transport and markers:

1. Loopback, every edge choice on port 3 and, with a tee, port 4 (T5), and "other port silent".
2. Reconfigure during capture (T9).
3. An `ad3`-marked test for the rate cap (T8b to T8g) using the suite's `debugad3` environment.
4. A check that an edge record's `t_us` may precede the previous record's, so no host decoder
   in that repo sorts or validates by `t_us`.
