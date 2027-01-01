# The simulated controller

The controller that `g6_bench.html?sim=1`, the unit tests, the browser smoke and the simulated hardware passes
talk to is the G6 controller firmware itself, built for the browser and for Node. Its replies are the firmware's.
No controller behavior is written by hand in this repository.

| File | What it is |
|---|---|
| `arena-sim-wasm.js` | The firmware's code with stand-ins for the hardware (WebAssembly) |
| `arena-sim-page.js` | The page's side: `createController()`, `installFakeSerial()`, the faults |
| `world.txt` | Every setting of what is connected, explained |
| `firmware.json` | The firmware commit, and the SHA-256 of the three files above |
| `card.js` | Ours: the small pattern files on the simulated card |

The first three are copies from [the firmware repository](https://github.com/reiserlab/LED-Display_G6_Firmware_Arena/tree/main/sim).
Do not edit them here: change them there and refresh. `tests/test-g6-sim-copy.js` checks them against `firmware.json`.
What the simulator cannot do is listed in the README there.

## Refresh

The checks of the firmware repository keep the web build of each commit of its `main` for 90 days. Get the newest one
into a new folder (the command is in `sim/README.md` there, "Get the web build without Emscripten"), then

    pixi run refresh-sim -- --firmware ../LED-Display_G6_Firmware_Arena --build FOLDER
    pixi run test -- g6

It refuses a build whose files are not those of a commit of `main`. With Emscripten it can also be built here:
`--ref COMMIT --emcc PATH/em++` in place of `--build`.

## In a test

    const { controller, plugged } = require('./g6-sim-controller.js');
    const { ctl, port } = await plugged({ rows: 4, absent: [8] });

A test that needs something the simulator does not have is left out, with the reason, and the gap is reported in
LAB-399. It is not replaced by a model written here.
