/**
 * For the G6 tests: the controller that is built from the firmware (sim/README.md), and
 * that controller behind a fake serial port with a G6Link or G6Session on it.
 */
'use strict';
const Firmware = require('../sim/arena-sim-page.js');
const createArenaSim = require('../sim/arena-sim-wasm.js');
const Card = require('../sim/card.js');
const PatEncoder = require('../js/pat-encoder.js');
const Sim = require('./g6-fake-port.js');

const patterns = (rows = 2, cols = 10) => Card.patterns(PatEncoder, rows, cols);

// The page file runs the firmware 15 s ahead before the page sees it, which is past the
// whole start-up. With this the page meets a controller `ms` after the end of its setup().
// The panel scan is over 15 ms later and the read of the panels' firmware 200 ms after
// that, so a test that wants to see them gives a `speed` below 1.
const startedFor = (ms) => async () => {
    const m = await createArenaSim();
    const step = m._sim_step;
    m._sim_step = () => {
        m._sim_step = step;
        return step(ms * 1000);
    };
    return m;
};

/**
 * A controller. Options: those of createController (sim/arena-sim-page.js), and
 *   sinceReset  ms since the end of its setup() (default: it is long past its start-up)
 *   speed       its clock runs so many times as fast
 */
async function controller(opts) {
    const { sinceReset, speed, ...o } = opts || {};
    const given = { uniform: true, patterns: patterns(o.rows || 2) };
    if (sinceReset !== undefined) given.calibrated = false; // storing one takes a started controller
    if (speed) given.now = () => performance.now() * speed;
    const ctl = Firmware.createController(
        Object.assign(given, o),
        sinceReset === undefined ? createArenaSim : startedFor(sinceReset)
    );
    await ctl.ready;
    if (ctl.untranslated.length)
        throw new Error('the simulator cannot be this: ' + ctl.untranslated.join(', '));
    return ctl;
}

/** A controller behind a fake port that is navigator.serial. */
async function plugged(opts) {
    const ctl = await controller(opts);
    const port = new Sim.Port(ctl);
    const serial = Sim.installSerial([port]);
    return { ctl, port, serial };
}

module.exports = { controller, plugged, patterns, Sim };
