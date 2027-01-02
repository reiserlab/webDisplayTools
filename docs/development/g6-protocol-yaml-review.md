# G6 protocol YAML: what changes, and how it is built

**Status: approved by Michael, 2027-01-01. Nothing here is built yet.** His answers to the twelve
questions are in section 1. The rest follows from them and from the plan
(LAB-220, stage 6 builds it).

Code was read at `31b5650` (the start of `g6-studio`). "Arena Studio" is the frozen page; "G6 Studio"
is the new one. They read the same protocol format, `version: 3`.

## 1. Decided by Michael, 2027-01-01

| # | Question | Answer |
|---|---|---|
| 1 | Mode names, and a protocol that names no mode | `standard` and `2p_imaging`. Absent = `standard`. On a 2P rig an absent mode is refused |
| 2 | Brightness of `allOn` | `allOn` takes its own `range`, 0 to 6. Absent = 2 (a quarter). The page always sends a range |
| 3 | `stopDisplay` before the last trial | Allowed, with a warning that it also turns every output off |
| 4 | Unknown keys | Refused in a command, in a block and in `controller:`. A warning everywhere else. The file always opens for editing |
| 5 | `panel_firmware` and the rig's `strict` | `panel_firmware` is retired. `strict: true` keeps one meaning: a protocol written for another rig is refused |
| 6 | `frame_index` | Counted from 0, in every document. A new trial starts at 0 |
| 7 | A marker for G6 protocols | G6 Studio writes `requires: [g6_studio]` when it saves a file that uses the new keys |
| 8 | `ledDrive` and `led_activation` | Refused until the LED runs from PWM. The reason is below |
| 9 | Sample protocols | The originals are rewritten; no separate G6 copies |
| 10 | Do refusals stop a save? | No. They stop runs only, so that work in progress can be saved |
| 11 | 2P imaging (400 frames per second) on a rig whose file sets a lower limit (Bergamo: 300) | Runs, with a warning at every run that names both numbers, until 400 has been measured there |
| 12 | Nobody picked the rig, and one of the possible rigs is a 2P rig | A protocol without a mode is refused until the user picks the rig, once per browser |

**The LED (8).** The driver (BuckPuck) is inverted: 0 V is full light, 5 V is dark. Every run ends with
Stop, and Stop sets 0 V, so the LED would stay at full power after each run and after an abort. Refusing
the commands does not make a connected driver safe: **any** G6 run ends with Stop. The driver must be
unplugged or moved to PWM before G6 Studio is used on that rig. Arena Studio still runs these protocols.

Decided earlier and used here: one mode per protocol (d36); `duty` refused, no conversion (M12); a
refused command during a run is counted and the run goes on (M19); a run that needs a port in another
role is refused (M20); ranges 5 and 6 are allowed in 2P imaging, with a mark (O9); `version:` stays 3
(O13); Stop sets Analog Out to 0 V, and nothing writes the LED's off level after it (d52, M4).

## 2. What a G6 protocol looks like

```yaml
version: 3
requires: [g6_studio]        # written by G6 Studio on save

experiment_info:
  name: "Dim grating, then all on"

rig: "./configs/rigs/bergamo_g6_2x10_2p.yaml"

controller:
  mode: 2p_imaging           # standard (the default) or 2p_imaging

variables:
  trial_dur: &trial_dur 5

experiment:
  - grating_dim

conditions:
  - name: grating_dim
    commands:
      - type: controller
        command_name: trialParams
        pattern: grating_20deg
        pattern_ID: 3
        mode: 2              # the play mode, as before: not the operating mode
        frame_index: 0       # counted from 0
        frame_rate: 60
        gain: 0
        duration: *trial_dur
        range: 2             # 0 = full, 1 = 1/2, 2 = 1/4 ... 6 = 1/64. Absent = as stored in the pattern
      - type: wait
        duration: *trial_dur
      - type: controller
        command_name: allOn
        range: 3             # absent = 2
      - type: wait
        duration: 2
```

## 3. Every key, and what G6 Studio does with it

"Refused" means: the file opens and can be edited and saved, but neither a recorded run nor a test run
starts. Each message names the line.

### 3.1 Top level and `controller:`

| Key | G6 Studio |
|---|---|
| `version: 3` | unchanged. 1 and 2 are refused, as today |
| `experiment_info`, `variables`, `plugins`, `experiment`, `conditions`, `runtime_controls` | unchanged |
| `rig` | unchanged. If it is not the session's rig: a warning, or a refusal when the session's rig file says `strict: true` |
| `requires` | `g6_studio` is the one known entry. `controller_block` is refused as retired. Any other entry is refused, as today. An entry that is not text (`- flow_control: true`) is refused too; today it is dropped without a word |
| `controller.mode` | **new.** `standard` or `2p_imaging`, lower case. Any other value is refused |
| `controller.panel_mode`, `refresh_hz`, `refresh_policy`, `panel_firmware` | **refused** as retired |
| any other key in `controller:` | **refused** as unknown (today: a warning) |
| any other top-level key | warning |

When the controller is in the other mode, the page sets the protocol's mode before the run, while the
display is stopped, and reads it back. The run is refused when the read fails, when the record has a
version the page does not know, or when a setting differs from the page's table (`modeProblem()` in
`js/g6-studio-wire.js` checks this today and moves to the new stack). When the controller reads `custom` (someone changed a private
setting), a recorded run is refused (d36) and a test run starts with a warning (O8). The page does not
leave `custom` on its own: the mode picker does.

"2P rig" means that the session's rig **or** the rig the protocol names is marked as one. The session's
rig alone is not enough: when nobody picks a rig, the page takes the first one with the right rows and
columns, and for a 2x10 that is a course rig, not Bergamo. One case is
left: nobody picked the rig at Bergamo, and the protocol names a course rig. So when nobody
picked a rig, and one of the rigs with these rows and columns is a 2P rig, a protocol without a mode is
refused until the user picks the rig once (question 12). The page remembers the choice. When a rig file cannot be read,
the page warns that it cannot tell.

### 3.2 `trialParams`

| Key | G6 Studio |
|---|---|
| `pattern`, `pattern_ID`, `mode`, `frame_rate`, `gain`, `duration` | unchanged |
| `led_activation` | **refused** until the LED runs from PWM (question 8) |
| `frame_index` | unchanged on the wire (the controller counts from 0). New trials in the Edit tab start at 0, not 1 |
| `duty` | **refused** as retired, whatever its value. That includes `duty: 0` and a `duty` fed by a variable |
| `range` | **new.** A whole number 0 to 6. Absent = the brightness stored in the pattern. There is no other way to write "as stored" |
| any other key | **refused** as unknown |

On the wire `range` is the 12th parameter byte: 0 when the key is absent, otherwise the range plus 1.
The YAML never shows that byte.

`range` may be fed by a variable and by a `runtime_controls:` entry. Such an entry must be an integer with
a minimum and a maximum inside 0 to 6, or an enum of such values; otherwise the run is refused. So an
operator cannot enter a wrong value during a run.

An old pattern file (its stored byte is a duty) plays only in a trial that names a `range`. Without one
the run is refused. **Known limit:** the controller calls a file old when its stored byte is above 6. An
old file with a duty of 0 to 6 (the encoder's default was once 1) cannot be told from a new one. It
plays at that range.

### 3.3 The other commands

| Command | G6 Studio |
|---|---|
| `allOn` | takes `range` (0 to 6, absent = 2). Sent with the range every time, so it does not depend on what the Console did earlier. Arena Studio sends none, so an `allOn` without a range can differ between the two pages |
| `allOff` | unchanged: it blanks the display and leaves the outputs |
| `stopDisplay` | unchanged to write. It now also sets Analog Out to 0 V, every digital output low and PWM to 0. Warning when a trial step follows it |
| `setPositionX` (`posX`) | unchanged, counted from 0. Warning when `allOn`, `allOff` or `stopDisplay` came after the last trial step: the trial's `range` has ended, and the frame shows at the brightness stored in the pattern. With an old pattern file the controller refuses the frame |
| `setAnalogOut` (`mv`) | unchanged. No write after Stop |
| `ledDrive` (`percent`) | **refused** until the LED runs from PWM (question 8) |
| `setDigitalOut` (`channel` 1 or 2, `state`) | unchanged to write. The run is refused when the port is an input or the frame-start output. `channel` cannot be a runtime control: the ports are checked before the run |
| `setColorDepth`, any other command name | **refused** before the run (today: skipped, counted as an error) |
| `wait` | unchanged |
| a command `type` the page does not know | **refused** before the run |
| a known key on the wrong command (`range` on `allOff`, `mv` on `trialParams`) | **refused**: each command has its own list of keys. Today one list serves all controller commands. No sample or fixture has such a key |
| plugin commands | unchanged. Keys inside `params:` are not checked, as today |

Not part of this work: `logging:`, the loop input, and levels and PWM on Digital IO 3/4. They follow
after the port.

### 3.4 Blocks and conditions

| Key | G6 Studio |
|---|---|
| block: `name`, `trials`, `repetitions`, `randomize`, `intertrial` | unchanged |
| any other key in a block (`abort_if`, `retry_on_fail`, a typo) | **refused** as unknown: such a key asks for something the run would not do |
| any other key in a condition, beside `name` and `commands` | warning |

### 3.5 The rig file

The rig files are not edited: Arena Studio uses them.

| Key | G6 Studio |
|---|---|
| `io:` roles and defaults, `arena`, `plugins` | unchanged |
| `defaults.panel_mode` | not applied. Read for one purpose: `triggered` (or 2) marks a 2P rig. Today that is only `bergamo_g6_2x10_2p.yaml`; six other files say `persistent` |
| `limits.max_refresh_hz`, `requires.panel_firmware` | ignored, with one notice per rig. A limit below the mode's 400 frames per second also gives a warning at each 2P run (question 11) |
| `strict: true` | a protocol whose `rig:` is another rig is refused |

## 4. The exact texts

`«…»` is filled in. A condition is named when there is one. When several problems exist, all are listed.

**Refusals**

| Case | Text |
|---|---|
| `duty` | Line «42», condition «grating_cw»: `duty` is retired. Write `range` instead (0 = full, each step halves the light, 6 = 1/64), or remove the key to use the brightness stored in the pattern. |
| bad `range` | Line «42», condition «grating_cw»: `range` is «9». It must be a whole number from 0 (full) to 6 (1/64). |
| bad `range` on `allOn` | Line «42», condition «arena_check»: `allOn` has `range` «9». It must be a whole number from 0 (full) to 6 (1/64). |
| old pattern file, no `range` | Condition «grating_cw»: the pattern «grating_20deg» is an old file that stores a duty, not a range. Write a `range` in this trial, or save the pattern again. |
| `panel_mode` | Line «12»: `controller.panel_mode` is retired. Write `controller.mode`: `standard` or `2p_imaging`. |
| `refresh_hz`, `refresh_policy` | Line «13»: `controller.«refresh_hz»` is retired. The mode sets the refresh rate. Remove the key. |
| `panel_firmware` | Line «14»: `controller.panel_firmware` is retired. One panel firmware does every mode. Remove the key. |
| `requires: [controller_block]` | Line «9»: `requires: controller_block` is retired. Remove it. |
| other `requires` entry | Line «9»: this protocol requires «trial_check», which G6 Studio does not have. |
| bad mode | Line «12»: `controller.mode` is «2P». It must be `standard` or `2p_imaging`. |
| no mode on a 2P rig | «bergamo_g6_2x10_2p» is a 2P rig, and this protocol names no mode. Without one it would run in Standard mode, with the LEDs lit during imaging. Write `controller.mode`: `2p_imaging` or `standard`. |
| mode not confirmed | The controller did not take the mode «2P imaging»: «reason». The run was not started. |
| LED commands | Line «74», condition «opto_pulse»: `«ledDrive»` is not available in G6 Studio. Every run ends with Stop, and Stop leaves this LED driver at full light. |
| runtime control on `range` | Runtime control «brightness» feeds a `range`. It must be an integer with a minimum and a maximum from 0 to 6, or a list of such values. |
| runtime control on `channel` | Runtime control «port» feeds the `channel` of `setDigitalOut`. A port cannot change during a run. |
| `requires` entry that is not text | Line «9»: an entry of `requires:` is not a plain word. Write for example `requires: [g6_studio]`. |
| no mode, rig not picked | Two or more rigs have 2 rows and 10 columns, and «bergamo_g6_2x10_2p» is a 2P rig. Pick this bench's rig, or write `controller.mode` in the protocol. |
| unknown key in a command | Line «42», condition «grating_cw»: `«rnage»` is not a key of `«trialParams»`. Correct it or remove it. |
| … when a known key is close | Line «42», condition «grating_cw»: `«rnage»` is not a key of `«trialParams»`. Did you mean `«range»`? |
| unknown key in a block | Line «31», block «main»: `«abort_if»` is not a key of a block. Correct it or remove it. |
| unknown key in `controller:` | Line «12»: `«speed»` is not a key of `controller:`. Its one key is `mode`. |
| unknown command | Line «42», condition «grating_cw»: `«setColorDepth»` is not a command of this controller. |
| unknown command type | Line «42», condition «grating_cw»: `type: «branch»` is not a command type G6 Studio knows. |
| other rig, `strict: true` | This protocol is written for the rig «cshl_g6_2x10», and this is «bergamo_g6_2x10_2p». Choose the right rig, or correct the `rig:` line. |
| wrong port role | the text that is there today (`digitalOutBlockers`, `js/g6-studio-core.js`) |

**Warnings** (the run starts; the warning goes into the run log)

| Case | Text |
|---|---|
| `stopDisplay` before the last trial | Line «131», condition «frame_jump»: `stopDisplay` also turns every output off (Analog Out to 0 V, digital outputs low). Use `allOff` to blank the display only. |
| `setPositionX` with no trial running | Line «140», condition «frame_jump»: `setPositionX` comes after `«allOff»`. The frame shows at the brightness stored in the pattern, not at the trial's `range`, and not at all when the pattern is an old file. |
| refresh limit of the rig | The rig «bergamo_g6_2x10_2p» sets a limit of «300» frames per second. 2P imaging runs at 400. |
| rig file not readable | The rig file «cshl_g6_2x10» could not be read, so G6 Studio cannot tell whether this is a 2P rig. |
| unknown key elsewhere | Line «7»: `«experimenter»` is not a key G6 Studio uses. It is kept in the file. |
| new keys without the marker | This protocol uses `«range»` but does not say `requires: [g6_studio]`. Arena Studio would run it at the wrong brightness. Save it once in G6 Studio to add the line. |
| other rig, not strict | This protocol is written for the rig «cshl_g6_2x8», and this is «cshl_g6_2x10». |
| ranges 5 and 6 in 2P imaging | Condition «sweep_f»: in 2P imaging the ranges 5 and 6 are brighter than 1/32 and 1/64. Use 0 to 4 for exact steps. |
| `2p_imaging` on a rig that is not a 2P rig | This protocol asks for 2P imaging, and «cshl_g6_2x10» is not marked as a 2P rig. Without a line clock the panels stay dark. |
| imported conditions, other mode | «file.yaml» is written for «2p_imaging», and this protocol runs in «standard». Check the brightness of the imported trials. |

**Notice, once per rig**

> G6 Studio does not use these lines of the rig file «bergamo_g6_2x10_2p»: `defaults.panel_mode`,
> `limits.max_refresh_hz`, `requires.panel_firmware`. The mode comes from the protocol.

(Only the keys the file has are named.)

In Arena Studio a file with the marker gives the refusal that is there today: *This protocol requires
"g6_studio" — not implemented in the web runner yet (MATLAB may run it). Run refused.*

**Known gap: import into Arena Studio.** Its importer copies conditions and does not look at `requires:`.
A G6 condition imported into an Arena Studio protocol brings its `range` along as an unknown key, and
plays at the stored brightness. Arena Studio is frozen, so this stays as it is and goes into the spec.

## 5. When the marker is written

G6 Studio adds `g6_studio` to `requires:` when it saves or exports a file that has `controller.mode`,
or a `range` on `trialParams` or `allOn`. It creates `requires:` above `controller:` if needed. A file
that never had new keys is saved without it and still runs in Arena Studio.

The line is added to the open document, not only to the text that is written. So the saved file, the YAML
tab, the hash in the run log and the "unsaved" mark all describe the same text.

The page never removes the line, also not when the last new key is deleted. Someone who wants the file
back in Arena Studio deletes the line in the YAML tab.

Refusals do not stop a save or an export (question 10). The export dialog lists them as warnings.

A protocol written by hand or by a script without the line runs in G6 Studio, with the warning.

## 6. Sample protocols and fixtures

Every file was parsed with today's parser to make these lists.

**The originals are rewritten** (question 9), on the branch `g6-studio`. Production and Next serve the files
of `main`, so nothing changes there until the branch joins the tiers (stage 9). On the branch, Arena Studio
refuses the files that get the marker, with today's message. Files that need no new key get no marker and
run in both pages.

| File | Change | Marker |
|---|---|---|
| `g6_color_optomotor_smoke.yaml` | 8 trials: `duty` 255 → `range: 0`. Variable, block and comments renamed | yes |
| `g6_color_optomotor_test.yaml` | 24 trials: `duty` 64, 128, 255 → `range` 2, 1, 0. These are exactly 1/4, 1/2 and full. The condition names (`violet_pair_d25` …) stay: a test uses them | yes |
| `g6_2x10_smoke.yaml` | `stopDisplay` in `frame_jump` → `allOff`. Every trial gets `range: 1`, and `allOn` gets `range: 2`: the four patterns that come with it (`patterns/g6_2x10/`) store a duty of 128, so without a range the run would be refused | yes |
| `soak_mode2_open_loop.yaml`, `soak_mode3_closed_loop.yaml`, `soak_mode3_stress.yaml` | `- block: "…"` → `- name: "…"`. Today the key is unknown and the block's name is lost; the new rule would refuse it | no |
| `fictrac_closed_loop.yaml`, `validation/bench_closed_loop_2x10.yaml` | none | no |
| `opto_intensity_runtime_test.yaml` | none. G6 Studio refuses it until the LED runs from PWM | no |
| `full_experiment.yaml` | none: it is a G4.1 experiment with G4 patterns and a backlight | no |
| **new** `g6_2p_range_sweep.yaml` | `controller.mode: 2p_imaging`, per-trial `range` 0 to 4: the "done when" of stage 6 | yes |

`protocols/index.json` stays one list. An entry may say `"pages": ["arena"]` or `["g6"]`; G6 Studio leaves
out the two files it cannot run, and Arena Studio ignores the field. The labels that say "duty" are
corrected.

**Patterns.** The folder `g6_color_optomotor_test_patterns` stays as it is. Its files store a duty, and every
trial of the two protocols names a `range`, so they play.

**Old patterns on the card.** The soak, FicTrac and bench protocols name no brightness, so each
plays its pattern's stored byte. A card with patterns saved before the range change has duties there, and
those runs are refused until the patterns are saved again. Today's Pattern Designer still writes a duty, so
"save the pattern again" helps only once it stores a range (plan section 5.3). That change must land
before, or together with, this one.

`examples/simple_optomotor_protocol.yaml` is version 1 and cannot be opened by either page. It is left
alone here; whether it is deleted is asked at stage 6.

**Fixtures.** The existing ones pin Arena Studio's behavior and stay. New ones in `tests/fixtures/g6/`:

| Fixture | Pins |
|---|---|
| `g6_mode_range.yaml` | every new key, the marker, `range` through a variable |
| `g6_2p_color_led_sweep.yaml` | copy of `v3_g6_2p_color_led_sweep.yaml`: `controller:` becomes `mode: 2p_imaging`; `requires: [controller_block]` becomes `[g6_studio]`; `duty` 7, 15, 31, 63, 127, 255 → `range` 5 to 0 (24 trials). Pins: no refusal, one 2P warning for the 5 |
| `g6_retired_keys.yaml` | `duty`, the four `controller:` keys, `controller_block`: one refusal each |
| `g6_unknown_keys.yaml` | a typo in a command, in a block, in `controller:`, in a condition and at the top level |
| `g6_wrong_command_keys.yaml` | `range` on `allOff`, `mv` on `trialParams`, a `requires` entry that is not text |
| `g6_runtime_range.yaml` | a runtime control on `range`; variants with bad bounds and with one on `channel` are refused |
| `g6_stop_between_trials.yaml` | the `stopDisplay` warning, and no warning at the end |

**Tests that run, not only parse.** Parsing can be right and the light still wrong. These go through the
real runner to the simulated controller and compare the bytes sent:

- `range` absent, 0 and 6 send 0, 1 and 7 as the 12th byte; `allOn` without a range sends 2.
- A runtime change from range 2 to range 5 sends 6 in the next trial.
- Mode: read fails, unknown version, other settings: no trial is sent. Stop pressed between any two
  steps of the preparation: no trial is sent.
- After Stop, no Analog Out command is sent.
- Rig not picked (question 12), for a recorded run and a test run: refused; then a course rig picked, a 2P
  rig picked, and a 2P rig file that cannot be read.
- Every command's reply is read. A refused `setPositionX`, `allOn` or `setAnalogOut` counts as an error of
  the run; today's runner ignores those replies.
- Open, undo, Apply in the YAML tab, import and a failed import each keep a `range`.
- The marker: added once, existing entries and comments stay, and the saved text has the hash of the log.

Two existing fixtures are also read with the G6 profile, to show that the same file is refused there
and accepted without it: `v3_controller_block.yaml` and `v3_future_keys.yaml`.

Protocols in the private lab repositories are not part of this list. `g6_2x10_2p_duty_sweep.yaml` is
one that will be refused until it is rewritten.

## 7. How the G6 profile is passed in

One parser and one registry, used by both pages. G6 Studio hands them a profile; Arena Studio hands
them nothing and gets exactly what it gets today.

**New file `js/g6/protocol-profile.js`** (an ES module, no page access):

```js
export const G6_PROFILE = Object.freeze({
    id: 'g6_studio',
    capabilities: ['g6_studio'],                 // known entries of `requires:`
    controllerCommandKeys: [ /* today's list, minus duty, plus range: what the model carries */ ],
    readControllerBlock(raw) { /* { declared, mode, errors, warnings, raw } */ },
    controllerCommands: G6_CONTROLLER_COMMANDS   // the Edit tab's schema, below
});
export function checkG6Protocol(experiment, { rig, sessionRig }) { /* { errors, warnings } */ }
```

`checkG6Protocol` produces every text of section 4 that needs only the file and the rig. What needs the
card or the controller (old pattern file, port roles, the mode read back) stays in `js/g6/checks.js`.
It compares each command with that command's own keys in `G6_CONTROLLER_COMMANDS`; the parser's list
cannot do this, because it is one list for all controller commands.

**`js/protocol-yaml-v3.js`, additive:**

| Place | Change |
|---|---|
| `parseV3Protocol(text)` (`:154`) | `parseV3Protocol(text, { profile } = {})`. With a profile the model gets one more field, `_profile`. Without one the model is the same as today, field for field |
| `extractCondition`, `extractCommand` (`:468`, `:488`) | take the profile, for the key list. They are called as `.map(extractCondition)` and `.map(extractCommand)`, and `map` passes the index as the second argument: both calls must become arrow functions |
| `extractControllerBlock` (`:321`) | the profile's `readControllerBlock` is used when there is one |
| `unsupportedRequires` (`:298`) | reads `experiment._profile.capabilities` when present. `extractRequires` (`:288`) drops entries that are not text, so `checkG6Protocol` reads the original list from `_doc` |
| `docInsertConditionNode` (`:2315`) | passes `experiment._profile`. Without this an imported trial would lose its `range` into `_unknownKeys` |
| `collectExportWarnings` (`:784`) | the `controller_block` warning is skipped with a profile |

**`js/v3-import.js`, additive:** `_restoreExperimentInPlace` (`:899`) parses again after a failed
import. It must pass the profile it finds on the experiment, or the page silently turns into the old
format after an import error.

**The page: one place.** `arena_studio.html` calls `parseV3Protocol` in six places (`:10982`, `:13326`,
`:16155`, `:16245`, `:16325`, `:21557`: open, undo, import, YAML tab). One forgotten argument would bring
the old rules back without a sign. So the copied page has one function `parseProtocol(text)` that passes
the profile, and a page-text test checks that `parseV3Protocol(` appears in it exactly once.

**The runner: `range` becomes a byte when the command is sent.** Today's prototype writes the byte into a
copy of the command before the run (`js/g6-studio-core.js:1518`). With runtime controls the trial's
commands are built again from the YAML at each trial (`js/runtime-controls.js:777`), and the copy is
lost: a change to range 4 sends 0, the stored brightness. So in the G6 runner:

- `trialParams` turns `range` into the 12th byte with `trialRangeParam()`, as the last step;
- `allOn` is sent with `encodeAllOnRange()`; today its keys are dropped;
- there is no `duty` in the G6 runner at all.

The page connects only to firmware with the framed link (feature bit 20), which also has the range and the
modes. So an old controller never gets a range byte that it would read as a duty.

**`js/plugin-registry.js`, additive:** the G6 schema is a separate object in
`js/g6/controller-commands.js`, built from `CONTROLLER_COMMANDS`: without `ledDrive`, `trialParams` without `duty` and `led_activation`, with an
optional `range` that has no default (so a new trial does not write one) and starts at 2 when the user adds
it (without this the editor writes 0, which is full brightness), `frame_index` with default 0,
and `allOn` with an optional `range`. Four functions get an optional last argument, `commands`, which
defaults to `CONTROLLER_COMMANDS`: `isKnownControllerCommand`, `getCommandParams`,
`getAllCommandOptions`, `getV3CommandParams`. G6 Studio's own two direct uses
(`arena_studio.html:19570` and `:20290` in the copied code) name the G6 object. The Edit tab also has a
list of its own of the fields it draws (`detailKeys`, `:20484`): in the copied page it is taken from the
schema, or an existing `range` would not be shown.

**Line numbers.** The check finds the line from the document the parser already keeps (`_doc`), the way
`collectBlockingErrors` does for anchors. After an edit it runs on the edited text, so the line is the
one the user sees.

**How "Arena Studio is unchanged" is proven:**

- Its tests stay as they are and stay green.
- One new test parses every existing fixture without a profile and compares the whole model with a
  snapshot taken before the change. The samples are not in it, because they are rewritten.
- The same test checks that no file outside `js/g6/`, `g6_studio.html`, the tests and the protocol validator
  (section 8) imports the profile.

## 8. Documents to correct at stage 6

- `docs/development/v3-spec.md`: the new keys and the retired ones, `frame_index` from 0, `allOn` with a
  range, what `stopDisplay` does, unknown keys; a column "G6 Studio" in the runner table.
- The comment at `frameIndexToInitPos` in the G6 runner: the open question is settled. The firmware
  reads the value as "initial frame index, 0-based" (`src/CommandProcessor.cpp`).
- `.agents/skills/protocol-yaml/` (the skill and its `validate-protocol.mjs`): it checks with today's rules
  and recommends `controller_block`, which G6 Studio refuses. It gets a `--g6` option that passes
  the profile, runs `checkG6Protocol`, and ends with an error when there is a refusal.
- The Edit tab's Controller card (`arena_studio.html:16860-16902` in the copied code) shows the retired
  keys and recommends `controller_block`: it becomes one `mode` field (plan, section 3, item 9).
- The Edit tab's hint for brightness: "as stored in the pattern" when empty; 0 = full; each step halves.

## 9. Found on the way, not part of this work

- **To ask Michael at stage 6 (question 12):** "once per browser" does not cover a laptop that moves from a
  course bench to Bergamo: the remembered course rig would let a protocol without a mode run in Standard.
  Remembering the rig per controller (its MAC address is known) would close this. A link with `?rig=` counts
  as a pick today; that needs an answer too.
- Arena Studio's export dialog shows "[object Object]" for a bad `controller:` block:
  `collectBlockingErrors` adds objects for that case and text for all others
  (`js/protocol-yaml-v3.js:682`, `arena_studio.html:16502`). Read in the code, not tried. Arena Studio
  is frozen; G6 Studio's check returns text only.
- A command with `type: constructor` (or another name every JavaScript object has) stops the parser with
  "known is not iterable" instead of being kept as an unknown type (`js/protocol-yaml-v3.js:493`). Tried.
  The G6 profile looks names up safely.
- Saving to GitHub takes the text first and, when the upload is done, marks whatever is open then as saved
  (`arena_studio.html:14628`, `:21605`). An edit made during the upload can lose its "unsaved" mark. Read
  in the code, not tried. To fix in the copied page.
- Keys inside a plugin's `params:` and inside `led_activation:` are not checked for typos by either
  page's parser. The registry knows the names for the built-in plugins, so a warning is possible later.
