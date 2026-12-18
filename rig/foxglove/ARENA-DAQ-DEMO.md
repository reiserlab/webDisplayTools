# The controller as a DAQ (`arena-daq-demo.json`)

The G6 controller reads two analog inputs and measures its own processor load. Arena Studio reads
both over USB. With the rig bridge connected, the Studio also streams them to the rig, and
Foxglove shows them live: the Analog In voltage as a scope trace, and the processor load as dials
and a second trace.

| Piece | File |
|---|---|
| Studio: the Analog In tool and the controller-load line send their readings to the gateway | `arena_studio.html`, `FicTracBridgeClient.sendLive` |
| The node that turns the rows into numbers (`/viz/daq/*`) | `rig/nodes/daq_viz_node.py`, `daq_viz_core.py` (`pixi run test-daq-viz`) |
| The Foxglove layout and the script that builds it | `rig/foxglove/arena-daq-demo.json`, `build_arena_daq_demo.py` |
| The scope panel ("Arena Scope", in the lab's Foxglove extension) | `rig/foxglove/extensions/arena-display/` |
| A stand-in for the Studio and the controller | `rig/tools/daq_demo_sim.py` (`pixi run daq-sim`) |

## The data path and its rate

```
controller ──USB──> Arena Studio ──WebSocket──> bridge_node ──/arena/browser──> daq_viz_node ──/viz/daq/*──> Foxglove
```

- **Analog In** is one reading for each request of the Studio's Analog In tool. The trace shows
  **10 readings per second** by default. The tool's rate selector also has 20 and 50 Hz (and 5 and 2).
  Use a sine of 0.5 to 1 Hz at 10 readings/s, or up to about 5 Hz at 50 readings/s. This is not the
  controller's own 1 kHz sampler.
- **Processor load** is one value per second (the controller publishes one per one-second window).
- **Analog Out** (orange in the scope) is the level the controller confirmed to the Studio's I/O
  tool, sent when it changes and then once a second. It is the commanded level read back from
  the controller, not a measurement: the measurement is Analog In 2 through the loopback cable.
  After another part of the Studio changed the output (the LED controls, a run) the I/O tool
  shows "was: …" and the orange trace stops until the next Read state or Set.
- **Controller numbers** come from the same once-a-second health reply: uptime, the slowest
  main-loop pass of the last second, display frames per second, SD-card reads per second, the
  frame being shown. The firmware does not report free memory, so there is no memory value.
- **Panel temperatures** are the coolest, mean and warmest of the panels that reported in the
  last 3 s. They arrive only while the Studio's **Panels info** tool is open, and the panels
  report only while a pattern is shown. The tool reads in the Console view only, so there are no
  temperatures during a protocol run (the Run view).
- **Logging.** "Run log" reads `1,234 rows written` once the gateway has acknowledged a run
  log for the Studio, and counts the rows the Studio then sends for it (controller load, and
  controller events when the firmware has them). It is the Studio's count of what it sent, not
  the gateway's count of what it wrote. The Analog In readings of this demo are NOT in that
  count and not in any log: "Analog In samples shown (live)" says how many were shown.
- **This Mac** (processor as % of all cores, memory, network): from the rig's host monitor, which
  `pixi run rig` starts by default (`/rig/host` → `/viz/host/*`), as in the demo of 2026-12-08.
- The readings are live only. They go to the gateway as `live` messages, which it publishes and
  never records, also when a run log is open. Only the rig gateway takes them (`pixi run rig`);
  the older bridge (`pixi run bridge` at the repository root) gets nothing.
- The Analog In tool stops reading while a protocol runs. Start the pattern for the load step
  from the Console.

## One-time setup

1. Foxglove extension: copy `rig/foxglove/extensions/arena-display/` over
   `~/.foxglove-studio/extensions/reiserlab.arena-display-0.1.0/` (the folder must hold
   `package.json` and `dist/extension.js`), then quit and start Foxglove. The layout needs the
   "Arena Scope" panel of this version.
2. Foxglove: Layouts → Import from file → `rig/foxglove/arena-daq-demo.json`.
3. Cable: the signal source (Analog Discovery 3, W1 and ground) to the BNC "Analog In 1 (±10V)".
   A sine of 0.5 Hz, 2 V amplitude, is a good start.
4. Loopback: a BNC cable from "Analog Out" to "Analog In 2 (±10V)". Unplug an LED driver from
   Analog Out first (on a rig, 5000 mV is LED dark and a lower level lights the LED).

## Running it

Terminal 1, the rig (the gateway, the `/viz/daq` node and the Foxglove bridge). On a computer
that never ran it, `pixi install` and `pixi install -e viz` in `rig/` come first:

```bash
cd rig
pixi run rig -- --no-fictrac --foxglove
```

Terminal 2, the Studio from this checkout:

```bash
PORT=8091 python3 .claude/nocache-server.py
```

Then:

1. Chrome: `http://localhost:8091/arena_studio.html`. Only one page can hold the controller's
   serial port: close or disconnect any other Studio page first.
2. Studio: **Connect** (the controller). Console → **Closed loop** tool → Connect (the rig bridge).
3. Studio: Console → open the **Analog In** tool. Its status reads `live · 10 Hz`. Open the
   **Panels info** tool too, for the panel temperatures.
4. Foxglove: Open connection → `ws://localhost:8766`, layout `arena-daq-demo`, tab **Demo**.

Without a controller: `pixi run daq-sim` (in `rig/`) in place of steps 1 to 3. It sends a sine, a
loopback (Analog Out steps every 5 s and Analog In 2 follows), and a load that steps up every 20 s with display frames and panel temperatures. It
sends `live` rows only, so it can never put a row into a run log; "Run log" reads `NOT LOGGING`.

## What to show

1. **The sine.** "Analog In stream" reads `LIVE 10 Hz` in green, and the scope shows the sine from
   the signal source. Change its amplitude or frequency at the source: the trace follows.
2. **The rate.** In the Studio's Analog In tool, set the rate to 50 Hz. The text reads about
   `LIVE 50 Hz`, the "Analog In samples per second" dial moves, and the trace becomes smooth.
3. **The processor at rest.** "Processor busy" is a few percent and the main loop runs several
   hundred thousand times a second.
4. **Start a pattern.** Studio Console: select a pattern in Patterns, then Arena Trial → ▶ Start. The busy
   dial rises, the loop rate falls, the green "display" line in "Where the busy time goes" rises,
   and "Controller" changes from `IDLE` to `DISPLAYING`. "Display frames" shows the frame rate,
   and with the Panels info tool open "Panel temperature range" fills in and the temperature
   trace starts. ■ Stop: they return, and the temperature text reads `NO PANEL REPORTS`.
5. **Loopback: the controller as output and input.** Studio Console → I/O tool → Analog Out:
   type a level in mV (for example 1000, then 4000) → Set. The orange Analog Out trace steps,
   and the blue Analog In 2 trace follows it through the cable.
6. **Log.** Closed loop tool → tick **log Console session**. "Run log" turns to
   `… rows written` and the number rises (at least the load row each second). Untick it:
   `NOT LOGGING`. The Analog In trace is not part of the log.

## If something is missing

- **"Analog In stream" shows a dash or `NO DATA`:** the Analog In tool is closed or paused, the
  bridge is not connected, or a protocol runs. A dash means the node itself is silent (the rig is
  not running, or Foxglove is not connected).
- **The trace has gaps of one second:** the Studio page is older than this checkout (its reader
  slows down when the window is covered). Reload the page from `localhost:8091`.
- **"Panel temperature range" reads `NO DATA`:** the Panels info tool is closed, the Studio is not
  in the Console view, or the controller's firmware has no live panel values. `NO PANEL REPORTS`
  means the tool reads, but no pattern is shown.
- **"Run log", "Controller uptime" and the new dials show a dash:** the rig was started before
  this version of the node. Stop it and start `pixi run rig -- --no-fictrac --foxglove` again.
- **The panels read "unknown panel":** the extension was not updated, or Foxglove was not started
  again after the update.
- **The trace has a break:** no reading arrived for more than 1.5 s. The scope leaves the break
  open; it does not draw a line across it.
- The tab **Foxglove plots** shows the same signals in Foxglove's own Plot panels. On the live rig
  these panels stayed empty on 2026-12-08, so the Demo tab does not use them.

## Topics

`std_msgs/Float64`: `/viz/daq/analog_in_1_v`, `/viz/daq/analog_in_2_v`, `/viz/daq/analog_out_v`, `/viz/daq/analog_in_rate_hz`,
`/viz/daq/load/busy_pct`, `isr_pct`, `input_pct`, `commands_pct`, `display_pct`, `background_pct`,
`output_pct`, `/viz/daq/load/loop_hz`, `/viz/daq/analog_in_streamed`, `/viz/daq/log_rows_sent`,
`/viz/daq/controller/uptime_s`, `loop_max_ms`, `frames_per_s`, `sd_reads_per_s`, `frame_index`,
`/viz/daq/panels/temp_min_c`, `temp_max_c`, `temp_mean_c`, `/viz/daq/panels/reporting`.
`std_msgs/String`: `/viz/daq/status`, `/viz/daq/activity`, `/viz/daq/streamed`, `/viz/daq/logging`,
`/viz/daq/controller/text`, `/viz/daq/panels/temp`.

The rows the Studio sends, in `{"type":"live","rows":[...]}` messages:
`["ai", epoch_ms, analog_in_1_mV, analog_in_2_mV, flags]`, the run log's `"cl"` row
(`js/studio-load.js`), `["ao", epoch_ms, analog_out_mV]` (the confirmed Analog Out level),
`["act", epoch_ms, 0|1]` (the controller's "display running" flag),
`["rec", epoch_ms, 0|1, file]` (the gateway acknowledged a run log, and its file name),
`["hl", epoch_ms, uptime_ms, loop_max_1s_us, frames_sent, sd_reads, frame_index]` and
`["pt", epoch_ms, min_c, max_c, mean_c, reporting, panels]`.
During a recorded run the `"cl"` rows go into the run log as before (`{"type":"rows"}`), and the
node reads them there too. "Analog In readings" is counted from the Studio's time of each reading.
