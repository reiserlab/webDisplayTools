#!/usr/bin/env python3
"""G6 Studio hardware pass: g6_studio.html in headless Chrome against a REAL controller.

    pixi run python scripts/studio-smoke/g6_studio_hw.py --device /dev/cu.usbmodemXXXX --out DIR
    pixi run python scripts/studio-smoke/g6_studio_hw.py --device sim --out DIR      # try the bridge

A headless browser cannot answer Chrome's serial-port chooser, so the page does not use
Web Serial here. This script opens the serial device itself (exclusively), serves it on a
localhost WebSocket, and gives the page a `navigator.serial` whose one port is that socket.
Everything above the port is the page's real code: session, boot gate, link, runner.

What this does NOT check: Chrome's own Web Serial path (on macOS the page reads pattern
files in blocks because of it). That needs a person to pick the port in a real Chrome.

Safety (the pass is made to run with nobody at the arena):
  - `--device` is required; nothing is discovered. The port is refused when another
    process holds it (lsof) and is opened exclusively.
  - Every display is at `--range` (default 3) or dimmer, and the script refuses a range
    brighter than 2: all LEDs on at range 0 or 1 is a load that, released at once, can
    restart a controller on a USB-C contract. On firmware without ranges the pass shows
    NOTHING. `--expect-sha` / `--expect-build` end the pass before any display when the
    controller runs another firmware; so do a display that is already running and a custom
    mode. All off that is refused ends the pass.
  - Outputs that reach a BNC are opt-in: `--ao`, `--tee`, `--dio`, `--d34`. Digital IO 1 / 2
    are driven only when a read made at that moment says that 3 / 4 are inputs, and the
    other way round (they may share a cable); a read that fails counts as "do not drive".
    The option alone lets no output through on the wire: the pass grants a port for the
    one check, after that read, and takes the grant back when the port is an input again.
    A controller found with Digital IO 1 / 2 and 3 / 4 both as outputs is left alone.
    The Qwiic bus is opt-in (`--qwiic`, `--expect-qwiic`): a scan and a sensor read
    write to whatever is on the bus. The session-only window-table test on panels is
    opt-in too: `--windows`. Nothing is stored on a panel, nothing is written to the
    SD card, nothing is flashed.
  - A control that the firmware's feature bits switch off is skipped, never forced.
    With `--strict` such a skip fails the pass (a missing measurement is not a pass).
  - The page is what the pass tests, so the pass does not trust it with the arena: the
    bridge reads every request of the page on the wire BEFORE it reaches the controller,
    against an allow list. A request goes through only when its command, its length and
    its arguments are ones this pass uses; anything else is held back, whatever it is
    (an SD write or delete, panel programming, a stored setting, a reset, a command the
    script does not know). Until the controller's mode record, read at that moment,
    says that no display is running, only reads go through; firmware without that
    record is read and left alone. That record, and the replies about the digital
    ports before one is made an output, are read ON THE WIRE BY THIS SCRIPT: what the
    page makes of them does not count. A record that said "a display runs" at any
    time before, or replies that did not read as frames, keep the pass from arming.
    Pattern files are read in blocks (0x8C); a raw file stream (0x84) is held back,
    because its answer is not reply frames. After arming: Stop, All off, all on / a pattern / a
    streamed frame with a range named in the request and no brighter than `--range`,
    the mode, the panel identity read, and what was asked for (BNC outputs, Qwiic). A
    frame position goes through only inside a held pattern of this pass that the
    controller accepted: after All off, Stop or all on the controller would show the
    frame at the range stored in the file. A request the controller refuses ends the
    trial too (it shows the error on the arena), so a frame position after it is held
    back. The first request that is held back closes the way of the page to the
    controller for good and ends the pass.
  - A pass that got as far as changing anything ends with the script's own Stop (0x30):
    at the end, after a failure, after `--max-seconds` and on SIGINT / SIGTERM. The
    script first takes the port from the page (from then on nothing the page writes
    reaches the controller), sends Stop, reads the framed reply (status 0, echo 0x30)
    and then the controller's mode record: no display is running. This comes before any
    word is printed or written, so a closed terminal or a full disk cannot keep it from
    going out, and the words themselves (terminal, wire trace) are written on a
    thread of their own, so one that blocks does not hold up the Stop either. A record
    that says a display still runs gets another Stop (three in all); a write that
    fails is tried again. No acknowledgment, or no mode record = the report says that
    the state of the arena is not known. A second signal does not interrupt this. A pass that only
    read (other firmware, a display that already runs) sends no Stop: it leaves that
    controller as it is.
  - All of that runs on one event loop. A thread outside it watches the clock: when the
    pass is not over 90 s after `--max-seconds`, or when the event loop has given no
    sign of life for 30 s, it writes Stop to the serial device itself (when the pass
    had changed anything), leaves `WATCHDOG.txt` in --out and ends the process with
    exit code 3.
  - `--out` must be a directory that holds no earlier pass: a record is not overwritten.
  - The pass puts back what it changed: the mode, the roles of Digital IO 1 / 2, the
    direction of 3 / 4 (the script itself after its Stop, when the page did not), and
    the all-on range when the one it found is not brighter than `--range`. It says what
    it does not put back: a brighter all-on range, and Analog Out (Stop leaves 0 V).
    While a display still runs after three Stops nothing is put back, and without a
    mode record no port is made an output again: the report names each of them.

Measured, not only "the command was accepted" (each needs what the bench has):
  - supply current (`0x9B` / the 1 ms samples, boards with the power input): all on raises
    it, one range dimmer halves the light (three ranges, so the LEDs' share is known
    apart from what a running display costs), All off and Stop bring it back, a frame
    with more light draws more, 2P imaging without a trigger stays dark (`--no-trigger`);
  - `--tee`: Analog Out on a tee to both analog inputs, five levels, a straight line;
  - `--dio 12 --dio-loop`: Digital IO 1 cabled to 3 and 2 to 4;
  - the controller's panel reply counts and frame counters while the displays run;
  - uptime, power-good drops and USB-C hard resets: the controller did not restart.

It writes to --out: screenshots, `report.md`, `observations.json`, the page log and the
wire trace (`wire.log`: every byte to and from the controller, with times).
"""
import argparse
import asyncio
import json
import os
import queue
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp import find_chrome, open_page  # noqa: E402
from static_server import serve  # noqa: E402

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
IGNORE_ERR = ('favicon.ico', 'fonts.googleapis.com', 'fonts.gstatic.com')
STOP = bytes([0x01, 0x30])
GET_MODE = bytes([0x01, 0x1E])  # the mode record: byte 7 bit 0 = a display is running
GET_PWM = bytes([0x01, 0x93])   # the PWM record of Digital IO 3 / 4
GET_D34 = bytes([0x01, 0xAF])   # their direction and edge recording
RANGE_MIN = 2  # nothing in this pass is brighter (range 0 = full light)
RANGE_MAX = 6

# The simulated controller as a byte-stream process, to try the bridge without hardware.
SIM_JS = r"""
const path = require('path');
const root = process.argv[1];
const PatEncoder = require(path.join(root, 'js/pat-encoder.js'));
const Sim = require(path.join(root, 'js/g6-studio-sim.js'));
// As the bench arena of 2026-12-30: the controller drives 4 rows, 2 are fitted, Analog Out
// is on a tee to both analog inputs, Digital IO 1 is cabled to 3 and 2 to 4.
const absent = [];
for (let n = 21; n <= 40; n++) absent.push(n);
const ctl = Sim.createController({ rows: 4, cols: 10, patterns: Sim.defaultPatterns(PatEncoder, 4, 10), absent, tee: true, dioLoop: true });
let rx = Buffer.alloc(0);
process.stdin.on('data', (chunk) => {
    rx = Buffer.concat([rx, chunk]);
    for (;;) {
        if (rx.length < 2) return;
        let total;
        if (rx[0] === 0x32) {
            if (rx.length < 3) return;
            total = 3 + (rx[1] | (rx[2] << 8));
        } else total = 1 + rx[0];
        if (rx.length < total) return;
        const frame = Uint8Array.from(rx.subarray(0, total));
        rx = rx.subarray(total);
        process.stdout.write(Buffer.from(ctl.handle(frame)));
    }
});
process.stdin.on('end', () => process.exit(0));
"""

# navigator.serial for the page: one port, carried by the WebSocket of this script.
SHIM_JS = r"""
(() => {
    const URL_ = %s;
    // Pattern files in blocks (0x8C), on every host: the bridge reads the controller's
    // replies as frames, and a raw file stream (0x84) is not frames.
    try { window.localStorage.setItem('arena.blockReads', 'on'); } catch (_) {}
    let ws = null, reader = null, open = false;
    const listeners = {};
    const port = {
        getInfo: () => ({ usbVendorId: 0x16c0, usbProductId: 0x0483 }),
        async open() {
            if (open) throw new Error('port already open');
            ws = new WebSocket(URL_);
            ws.binaryType = 'arraybuffer';
            await new Promise((res, rej) => {
                ws.onopen = res;
                ws.onerror = () => rej(new Error('the serial bridge did not answer'));
            });
            open = true;
            port.readable = new ReadableStream({
                start(c) { reader = c; },
                cancel() { reader = null; }
            });
            port.writable = new WritableStream({
                write(chunk) {
                    if (!ws || ws.readyState !== 1) throw new Error('the serial bridge is closed');
                    ws.send(chunk instanceof Uint8Array ? chunk : new Uint8Array(chunk));
                }
            });
            ws.onmessage = (e) => { if (open && reader) reader.enqueue(new Uint8Array(e.data)); };
            ws.onclose = () => {
                if (open && reader) { try { reader.error(new Error('The device has been lost.')); } catch (_) {} }
            };
        },
        async close() {
            open = false;
            reader = null;
            port.readable = null;
            port.writable = null;
            if (ws) { try { ws.close(); } catch (_) {} ws = null; }
        },
        readable: null,
        writable: null
    };
    const serial = {
        bridged: true,
        requestPort: async () => port,
        getPorts: async () => [port],
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter((f) => f !== fn); }
    };
    Object.defineProperty(navigator, 'serial', { value: serial, configurable: true });
})();
"""


def free_port():
    import socket
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def port_holders(path):
    """Processes that have the device open (lsof); [] when none."""
    r = subprocess.run(['lsof', path], capture_output=True, text=True)
    return [ln for ln in r.stdout.splitlines()[1:] if ln.strip()]


class Writer(threading.Thread):
    """Words for the terminal and lines for the wire trace are written on a thread of
    their own, in order. A terminal or a disk that blocks (not fails: blocks) then holds
    up this thread, not the event loop that sends the Stop."""

    def __init__(self):
        super().__init__(daemon=True)
        self.q = queue.SimpleQueue()
        self.start()

    def put(self, fn):
        self.q.put(fn)

    def run(self):
        while True:
            fn = self.q.get()
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def drain(self, timeout=5.0):
        """Wait until everything put so far is written. → False when it is not, in time."""
        done = threading.Event()
        self.q.put(done.set)
        return done.wait(timeout)


class Frames:
    """The controller's byte stream as reply frames [len, status, echo, payload…].

    One instance reads EVERY byte from the moment the page opens the port, so a reply that
    is half sent when the script takes the port is still finished as that reply: its last
    bytes are never read as the start of another one. `suspect` says that the bytes did
    not read as frames at some point (or a raw stream was asked for): then a frame start
    is known again only after a pause in the stream (`reset`)."""

    def __init__(self):
        self.buf = bytearray()
        self.suspect = False

    def feed(self, data):
        """→ the frames that `data` completes, as (status, echo, payload)."""
        self.buf += data
        out = []
        while self.buf:
            n = self.buf[0]
            if n < 2:  # a reply has a status and an echo at least
                self.suspect = True
                del self.buf[0]
                continue
            if len(self.buf) < 1 + n:
                break
            out.append((self.buf[1], self.buf[2], bytes(self.buf[3:1 + n])))
            del self.buf[:1 + n]
        return out

    @property
    def partial(self):
        return len(self.buf)

    def reset(self):
        self.buf.clear()
        self.suspect = False


class Guard:
    """What the page may write to the controller in this pass, read on the wire.

    The page is what the pass tests, so the pass does not trust it with the arena: every
    request of the page is read here BEFORE it goes to the device. This is an allow
    list: a request goes through only when its command, its length and its arguments are
    ones this pass uses. Everything else is held back, whatever it is (a write to the SD
    card, panel programming, a stored setting, a command this script has never heard of).

    Two phases. Until the pass calls `arm()` only reads go through. After it, also:
    Stop, All off, all on / a pattern / a streamed frame with a range named in the
    request and no brighter than `floor`, the mode, and the panel identity read.

    Some requests are safe only after others, so the guard keeps state:
      - a frame position (0x70) shows a frame of the open pattern. Inside a trial it has
        the trial's range; after All off, Stop or all on it has the range STORED IN THE
        FILE, which this pass does not control. So it goes through only while a trial
        that named a range, has no end time and was acknowledged by the controller is
        the display in force;
      - Digital IO 1 / 2 may be cabled to 3 / 4. A port is made an output or driven only
        while the pass has granted it (`grant_dio`, `grant_d34`: after a read, made at
        that moment, that the other side is an input), and never both sides at once;
      - a session-only window table goes to ONE panel, the one the pass has granted
        (`grant_table`: after the script read that panel's table on the wire, so it is
        known what to set again), and never to a range of panels;
      - the Qwiic bus, Analog Out, the digital ports and the window table go through
        only with their option.

    The first request that is held back closes the guard for good: nothing the page
    writes after it reaches the device."""

    # Reads: command -> the length bytes it may have. They change nothing on the controller.
    READS = {0xC2: (1,), 0xD1: (1, 2), 0xCB: (1,), 0xD2: (1,), 0x1E: (1,), 0x95: (1,), 0x9B: (1,), 0xAF: (1,),
             0x93: (1,), 0xA1: (1,), 0xAD: (1,), 0xA7: (1,), 0xCA: (1,), 0x80: (1,), 0x82: (3,), 0x97: (6,),
             0xD4: (1,), 0x88: (3,), 0x8C: (8,), 0x72: (1,), 0xDE: (1, 2), 0xD8: (1,), 0xDC: (2,), 0xA4: (1,)}
    # Not a read of this pass: a pattern file as a raw stream (0x84). Its answer is not
    # reply frames, and the guard reads the replies. The page is told to read pattern
    # files in blocks (0x8C); on firmware without them the pass ends at the first file.
    RAW = ()
    FRESH = 3.0  # seconds for which a reply read on the wire counts as "read at this moment"
    # Changes of an armed pass: command -> the length bytes it may have.
    CHANGES = {0x30: (1,), 0x00: (1,), 0xFF: (2,), 0x08: (13,), 0x1D: (2,), 0x70: (3,), 0xD0: (2,)}
    ENDS_TRIAL = (0x30, 0x00, 0xFF, 0x1D, 0xD0, 0xDD)  # after these a frame position has no trial behind it
    QWIIC = {0xB0: (1,), 0xB1: tuple(range(4, 4 + 65))}
    AO = {0xA0: (3,)}
    DIO = {0xAC: (3,), 0xAA: (3,)}
    D34 = {0xAE: (3,), 0x92: (4, 8)}
    WINDOWS = {0xDD: (13,)}
    BLOCKS = (203, 53)  # bytes of one panel in a streamed frame, at 16 and at 2 levels
    PANELS_MAX = 48

    def __init__(self, floor, ao=False, dio=(), d34=False, windows=False, qwiic=False):
        self.floor = floor
        self.dio = frozenset(int(x) for x in dio)
        self.d34 = bool(d34)
        self.may_drive = set()  # of Digital IO 1 / 2: granted by the pass for one check
        self.may_d34 = False    # Digital IO 3 / 4 may be outputs: granted by the pass for one check
        self.may_table = None   # the one panel that may get a session-only window table
        self.table_found = None  # (mode, on-times) of that panel, read on the wire before the grant
        self.trial = 'none'     # 'asked': a trial a frame position may follow was forwarded; 'live': acknowledged
        self.allow = dict(self.CHANGES)
        if qwiic:
            self.allow.update(self.QWIIC)
        if ao:
            self.allow.update(self.AO)
        if self.dio or self.d34:
            self.allow.update(self.DIO)
        if self.d34:
            self.allow.update(self.D34)
        if windows:
            self.allow.update(self.WINDOWS)
        self.armed = False
        self.displays = True    # False: this firmware has no ranges, so no display request goes through
        # What the controller itself said, read on the wire by this script (not by the page):
        self.mode_seen = None   # (time, mode record or None) of the last 0x1E reply
        self.roles_seen = None  # (time, (role of Digital IO 1, of 2)) of the last 0xAD reply
        self.d34_seen = None    # (time, 'inputs' | 'outputs' | 'none' | 'unknown') of the last 0xAF reply
        self.features = None    # the feature bits of the last 0xC2 reply (None: it reported none)
        self.pwm_seen = None    # (time, PWM record or None) of the last 0x93 reply
        self.pwm_n = 0          # replies to 0x93 so far (also a refusal): "a reply after this point"
        self.table_asked = None  # the panel of the last table read (0xDC) that went to the device
        self.table_seen = None  # (time, panel, (mode, on-times) or None) of the last 0xDC reply
        self.table_n = 0        # replies to 0xDC so far
        self.table_open = 0     # table reads that went out and have no reply yet
        self.table_test = None  # the test table of the granted panel (on-times)
        self.may_tables = ()    # the (mode, on-times) a table request for the granted panel may carry
        self.set_n = 0          # replies to a table request (0xDD) so far
        self.table_sent = 0     # table requests (0xDD) the bridge wrote to the device
        self.stop_ok = 0        # acknowledged Stops (status 0, echo 0x30) so far
        self.set_seen = None    # the payload of the last one with status 0, None after a refusal
        self.table_mixed = False  # two were open at once: whose reply is whose is not known
        self.found_running = False  # a mode record before the pass was armed said "a display runs"
        self.framing_lost = False   # the replies did not read as frames at some point
        self.closed = None  # the reason the guard closed, once it has
        self.buf = bytearray()
        self.reads = 0
        self.writes = 0     # forwarded requests that are not reads
        self.raw = False    # a raw stream was asked for
        self.shown = {'all on': 0, 'pattern': 0, 'streamed frame': 0}
        self.brightest = None
        self.refused = []   # (reason, first bytes), the first 20
        self.held = 0       # requests and writes of the page that were held back

    def _fresh(self, seen, now):
        return seen is not None and (time.monotonic() if now is None else now) - seen[0] <= self.FRESH

    def arm(self, displays=True, now=None):
        """From here the pass changes things on the controller, and it ends with Stop.
        → None, or the reason the pass may not be armed: the script itself must have read
        on the wire, in the last seconds, a mode record of the controller that says that
        no display is running, and none before it that said one was."""
        if self.framing_lost:
            return 'the replies of the controller did not read as frames at some point: what it said is not known'
        if self.found_running:
            return 'a mode record of the controller, read on the wire before this point, said that a display was running'
        if not self._fresh(self.mode_seen, now):
            return 'no mode record of the controller was read on the wire in the last %.0f s' % self.FRESH
        rec = self.mode_seen[1]
        if rec is None:
            return 'the last mode record on the wire did not read as one'
        if rec['running']:
            return 'the last mode record on the wire says that a display is running'
        self.displays = bool(displays)
        self.armed = True
        return None

    def outputs_seen(self, now=None):
        """→ (roles of Digital IO 1 / 2 or None, direction of 3 / 4 or None): what the
        controller said in the last seconds, None for what it did not say."""
        return (self.roles_seen[1] if self._fresh(self.roles_seen, now) else None,
                self.d34_seen[1] if self._fresh(self.d34_seen, now) else None)

    def grant_dio(self, port, d34_absent=False, now=None):
        """`port` (1 or 2) may be an output until `revoke_dio`. → None, or the reason it is
        not granted. Needed: a reply of the controller, read on the wire in the last
        seconds, that Digital IO 3 / 4 are inputs or not there. `d34_absent`: the firmware
        record says that this build has no such ports, so the page does not ask for them."""
        if port not in self.dio:
            return 'Digital IO %d was not asked for' % port
        if self.may_d34:
            return 'Digital IO 3 / 4 may be outputs at this moment'
        if self.framing_lost:
            return 'the replies of the controller did not read as frames at some point'
        if self._fresh(self.d34_seen, now):
            if self.d34_seen[1] not in ('inputs', 'none'):
                return 'the controller\'s last reply says that Digital IO 3 / 4 are %s' % self.d34_seen[1]
        elif not d34_absent:
            return 'no reply of the controller about Digital IO 3 / 4 was read on the wire in the last %.0f s' % self.FRESH
        self.may_drive.add(port)
        return None

    def revoke_dio(self, port):
        self.may_drive.discard(port)

    def grant_d34(self, now=None):
        """Digital IO 3 / 4 may be outputs until `revoke_d34`. → None, or the reason it is
        not granted. Needed: a reply of the controller, read on the wire in the last
        seconds, that Digital IO 1 and 2 are not outputs."""
        if not self.d34:
            return 'Digital IO 3 / 4 were not asked for'
        if self.may_drive:
            return 'Digital IO %s may be an output at this moment' % ' and '.join(map(str, sorted(self.may_drive)))
        if self.framing_lost:
            return 'the replies of the controller did not read as frames at some point'
        if not self._fresh(self.roles_seen, now):
            return 'no reply of the controller about the roles of Digital IO 1 / 2 was read on the wire in the last %.0f s' % self.FRESH
        if any(code >= 2 for code in self.roles_seen[1]):
            return 'the controller\'s last reply says that Digital IO 1 / 2 have the roles %s: an output' % (self.roles_seen[1],)
        self.may_d34 = True
        return None

    def revoke_d34(self):
        self.may_d34 = False

    def pwm_found(self, since=None, now=None):
        """→ the PWM record of Digital IO 3 / 4 as the controller's LAST reply gave it
        (period, duties, direction), or None: no reply in the last seconds, a refusal, a
        reply that does not read as the record. `since` = a value of `pwm_n` taken before
        a read: only a reply that came after it counts (an older record is no answer)."""
        if since is not None and self.pwm_n <= since:
            return None
        return self.pwm_seen[1] if self._fresh(self.pwm_seen, now) else None

    def table_now(self, panel, since=None, now=None):
        """→ (mode, on-times) of `panel` as the controller's last table reply gave it, or
        None: none in the last seconds, not for this panel, not a table the script can
        set again, or a reply that cannot be told from that of another read (two reads
        were open at once). `since` = a value of `table_n` taken before a read."""
        if since is not None and self.table_n <= since:
            return None
        seen = self.table_seen
        return seen[2] if self._fresh(seen, now) and seen[1] == panel else None

    def grant_table(self, panel, since=None, now=None):
        """`panel` may get a session-only window table until `revoke_table`. → None, or the
        reason it is not granted. Needed: the table this panel uses, read on the wire in
        the last seconds, in a form the script can set again. It is kept in `table_found`."""
        if 0xDD not in self.allow:
            return 'the window-table test was not asked for'
        if self.framing_lost:
            return 'the replies of the controller did not read as frames at some point'
        table = self.table_now(panel, since, now)
        if table is None:
            return ('no table of panel %s that could be set again was read on the wire in the last %.0f s '
                    '(not read, not the table the scan runs, or outside the limits of a request)' % (panel, self.FRESH))
        self.may_table, self.table_found = panel, table
        # The test table is not the panel's own, so Revert has something to give back:
        # each on-time 100 ns shorter (never longer, so never over a limit). The panel
        # may get this one and the one it had, and no other.
        test = [max(0, w - 100) for w in table[1]]
        self.table_test = [100, 100, 100, 100] if test == list(table[1]) else test
        self.may_tables = ((table[0], tuple(table[1])), (table[0], tuple(self.table_test)))
        return None

    def revoke_table(self):
        self.may_table, self.may_tables = None, ()

    def reply(self, status, echo, payload=b'', now=None):
        """A reply frame of the controller, as the bridge reads it."""
        now = time.monotonic() if now is None else now
        # What the controller said last about the PWM and about a panel's table, also when
        # it refused: a refusal replaces an older record (the older one is no answer to
        # the newer question).
        if echo == 0x93:
            self.pwm_n += 1
            self.pwm_seen = (now, read_pwm_record(payload) if status == 0 else None)
        elif echo == 0xDC:
            # A table reply carries no panel number. It is the answer to the one read that
            # is open; with two open at once (the page gave up on one, and its reply may
            # still come) no reply is taken as a panel's table until all are answered.
            self.table_n += 1
            clear = self.table_open == 1 and not self.table_mixed
            self.table_open = max(0, self.table_open - 1)
            self.table_seen = (now, self.table_asked, read_panel_table(payload) if status == 0 else None) if clear else None
            if self.table_open == 0:
                self.table_mixed = False
        elif echo == 0xDD:
            self.set_n += 1
            self.set_seen = bytes(payload) if status == 0 else None
        if status != 0:
            # The firmware shows the error on the arena, and that ends a trial: the range
            # the trial named is no longer in force (a refused frame position, a failed
            # read of the card, a command it does not know).
            self.trial = 'none'
            return
        if echo == 0x30:
            self.stop_ok += 1
        if echo == 0x08 and self.trial == 'asked':
            self.trial = 'live'  # a trial counts only once the controller has accepted it
        elif echo == 0x1E:
            rec = read_mode_record(payload)
            self.mode_seen = (now, rec)
            if rec and rec['running'] and not self.armed:
                self.found_running = True
        elif echo == 0xC2:  # [version, capability, MAC (6), N, N feature bytes]
            n = payload[8] if len(payload) >= 9 else 0
            self.features = int.from_bytes(payload[9:9 + min(n, 4)], 'little') if n and len(payload) >= 9 + n else None
        elif echo == 0xAD and len(payload) >= 4:  # [role 1, level 1, role 2, level 2]
            self.roles_seen = (now, (payload[0], payload[2]))
        elif echo == 0xAF and len(payload) >= 7:  # [flags (bit 0: the ports are there), direction, edges, …]
            self.d34_seen = (now, 'none' if not payload[0] & 0x01 else {0: 'inputs', 1: 'outputs'}.get(payload[1], 'unknown'))

    def unsure(self):
        """The replies did not read as frames: what the controller accepted is not known."""
        self.trial = 'none'
        self.framing_lost = True

    def _stream_block(self, n):
        """Bytes of one panel block in a streamed frame of `n` payload bytes, or None."""
        body = n - 4
        return next((b for b in self.BLOCKS if body > 0 and body % b == 0 and body // b <= self.PANELS_MAX), None)

    def _shape(self, n, op):
        """Is a request of this length byte and command one the pass uses at all?"""
        lens = self.READS.get(op) or self.allow.get(op)
        if lens is None:
            return 'the command 0x%02X is not one this pass uses' % op
        if n not in lens:
            return 'the command 0x%02X with a length of %d is not a request this pass uses' % (op, n)
        if op not in self.READS and not self.armed:
            return 'the command 0x%02X changes the controller, and the pass has not yet found it stopped and ready' % op
        return None

    def _range(self, r, what):
        if not self.floor <= r <= RANGE_MAX:
            return None, '%s at range %d: this pass shows range %d to %d only' % (what, r, self.floor, RANGE_MAX)
        return (what, r), None

    def judge(self, frame):
        """One complete request → (why not, tag). `why not` is None when it may go to the
        device; then `tag` is given to `sent` at the moment it is written."""
        if frame[0] == 0x32:  # STREAM_FRAME: 4 bytes, then one block a panel; its last byte is the range
            if not self.armed:
                return 'a streamed frame before the pass has found the controller stopped and ready', None
            if not self.displays:
                return 'a streamed frame on firmware without ranges: this pass shows nothing on it', None
            block = self._stream_block(len(frame) - 3)
            if block is None:
                return 'a streamed frame of %d bytes: its panel blocks cannot be told' % (len(frame) - 3), None
            last = [frame[7 + (k + 1) * block - 1] for k in range((len(frame) - 7) // block)]
            if max(last) > RANGE_MAX:
                return 'a streamed frame with the byte %d where a range is' % max(last), None
            tag, why = self._range(min(last), 'streamed frame')
            if why is None:
                self.trial = 'none'
            return why, tag
        n, op = frame[0], frame[1]
        why = self._shape(n, op)
        if why:
            return why, None
        if op in self.READS:
            if op == 0xDC:
                if self.table_open:
                    self.table_mixed = True  # the reply of the earlier read may still come
                self.table_open += 1
                self.table_asked = frame[2]
                self.table_seen = None  # until its reply is read
            return None, ('read', op)
        tag = ('change', op)
        if not self.displays and op in (0xFF, 0x08, 0x70):
            why = 'a display request (0x%02X) on firmware without ranges: this pass shows nothing on it' % op
        elif op == 0xFF:
            tag, why = self._range(frame[2], 'all on')
        elif op == 0x08:  # trial parameters: byte 2 = the mode, 11 and 12 = its end time, 13 = range + 1 (0 = the byte stored in the file)
            if frame[2] not in (2, 3):
                why = 'a pattern in mode %d: this pass plays and holds patterns only (modes 2 and 3)' % frame[2]
            elif frame[13] == 0:
                why = 'a pattern without a range in the request'
            else:
                tag, why = self._range(frame[13] - 1, 'pattern')
            if why is None:
                # A frame position may follow only a trial that does not end by itself.
                self.trial = 'asked' if (frame[11] | frame[12] << 8) == 0 else 'none'
        elif op == 0x70 and self.trial != 'live':
            why = ('a frame position with no trial of this pass behind it: the controller would show the frame at the range '
                   'stored in the pattern file, not at a range this pass named')
        elif op == 0x1D and frame[2] not in (0, 1):
            why = 'mode %d: this pass sets Standard and 2P imaging only' % frame[2]
        elif op == 0xD0 and frame[2] != 2:
            why = 'a panel scan with the action %d: this pass starts the identity read only' % frame[2]
        elif op == 0xB1 and (frame[2] > 0x7F or n != 4 + frame[3]):
            why = 'a Qwiic transfer that does not read as one'
        elif op == 0xA0 and (frame[2] | frame[3] << 8) > 5000:
            why = 'Analog Out above 5000 mV'
        elif op == 0xAC:
            if frame[2] not in self.dio or frame[3] > 3:
                why = 'the role of Digital IO %d: this pass may change %s only' % (frame[2], ' and '.join(map(str, sorted(self.dio))) or 'none')
            elif frame[3] >= 2 and frame[2] not in self.may_drive:
                why = 'Digital IO %d as an output at a moment the pass has not read that Digital IO 3 / 4 are inputs' % frame[2]
        elif op == 0xAA:
            ch = frame[2]
            if frame[3] > 1 or ch not in (1, 2, 3, 4):
                why = 'a level on Digital IO %d that does not read as one' % ch
            elif ch in (1, 2) and ch not in self.may_drive:
                why = 'a level on Digital IO %d at a moment the pass has not granted it' % ch
            elif ch in (3, 4) and not self.may_d34:
                why = 'a level on Digital IO %d at a moment the pass has not granted Digital IO 3 / 4 as outputs' % ch
        elif op == 0xAE:
            if frame[2] not in (0, 1):
                why = 'a direction of Digital IO 3 / 4 that does not read as one'
            elif frame[2] == 1 and not self.may_d34:
                why = 'Digital IO 3 / 4 as outputs at a moment the pass has not read that Digital IO 1 / 2 are inputs'
        elif op == 0x92 and not self.may_d34:
            why = 'PWM on Digital IO 3 / 4 at a moment the pass has not granted them as outputs'
        elif op == 0xDD:
            if frame[4] != 0:
                why = 'a panel window table that is stored or erased on the panel (action %d)' % frame[4]
            elif frame[2] != frame[3] or frame[2] != self.may_table:
                why = ('a window table for panel%s: the pass has granted %s, the one whose table it has read'
                       % (' %d' % frame[2] if frame[2] == frame[3] else 's %d to %d' % (frame[2], frame[3]),
                          'none' if self.may_table is None else 'panel %d only' % self.may_table))
            elif (frame[5], tuple(frame[6 + 2 * i] | frame[7 + 2 * i] << 8 for i in range(4))) not in self.may_tables:
                why = 'a window table for panel %d that is neither the one it had nor the test table of this pass' % frame[2]
        if why is None and op in self.ENDS_TRIAL:
            self.trial = 'none'
        return why, (None if why else tag)

    def sent(self, tag):
        """The bridge writes this request to the device now."""
        if tag[0] == 'read':
            self.reads += 1
            if tag[1] in self.RAW:
                self.raw = True
            return
        self.writes += 1
        if tag == ('change', 0xDD):
            self.table_sent += 1
        if tag[0] in self.shown:
            self.shown[tag[0]] += 1
            self.brightest = tag[1] if self.brightest is None else min(self.brightest, tag[1])

    def _refuse(self, why, frame):
        self.closed = self.closed or why
        self.held += 1
        if len(self.refused) < 20:
            self.refused.append((why, bytes(frame[:16]).hex(' ')))
        self.buf.clear()

    def feed(self, data):
        """Bytes of the page → [(frame, why not, tag)] for each request that is complete,
        in order. A request is judged as soon as its length byte and command are there:
        one this pass does not use is held back without waiting for the rest of it. After
        the first one that is held back, everything is."""
        if self.closed:
            self._refuse('held back, because an earlier request was', data)
            return [(bytes(data), self.closed, None)]
        self.buf += data
        out = []
        while self.buf:
            if self.buf[0] == 0x32:
                if len(self.buf) < 3:
                    break
                n = self.buf[1] | (self.buf[2] << 8)
                total = 3 + n
                why = None if self._stream_block(n) else 'a streamed frame of %d bytes: its panel blocks cannot be told' % n
            else:
                if len(self.buf) < 2:
                    break
                total = 1 + self.buf[0]
                why = 'a request without a command' if self.buf[0] < 1 else self._shape(self.buf[0], self.buf[1])
            if why is None:
                if len(self.buf) < total:
                    break
                why, tag = self.judge(bytes(self.buf[:total]))
            frame = bytes(self.buf[:total])
            if why:
                self._refuse(why, frame)
                out.append((frame, why, None))
                break
            del self.buf[:total]
            out.append((frame, None, tag))
        return out


class Trace:
    """The wire trace. Writing it never stops the pass and never makes it wait: the lines
    are written on a thread of their own, and one that cannot be written is counted, not
    raised (the Stop at the end must go out with a full or a blocked disk too). A trace
    that exists is not overwritten."""

    def __init__(self, path, new=True):
        self.f = open(path, 'x' if new else 'w')
        self.t0 = time.monotonic()
        self.tx = self.rx = self.failed = 0
        self.w = Writer()

    def _write(self, text):
        try:
            self.f.write(text)
            self.f.flush()
        except Exception:  # noqa: BLE001
            self.failed += 1

    def line(self, kind, data):
        try:
            if kind == 'tx':
                self.tx += len(data)
            elif kind == 'rx':
                self.rx += len(data)
            text = data.hex(' ') if isinstance(data, (bytes, bytearray, memoryview)) else str(data)
            self.w.put(lambda t='%9.3f %s %s\n' % (time.monotonic() - self.t0, kind, text): self._write(t))
        except Exception:  # noqa: BLE001
            self.failed += 1

    def drain(self, timeout=5.0):
        return self.w.drain(timeout)

    def close(self):
        if not self.w.drain(5.0):
            self.failed += 1  # the disk did not take the lines in time
            return

        def shut():
            try:
                self.f.close()
            except Exception:  # noqa: BLE001
                self.failed += 1
        self.w.put(shut)
        self.w.drain(3.0)


class SerialDevice:
    """A USB serial device, raw, exclusive, non-blocking."""

    def __init__(self, path):
        self.path = path
        self.fd = None
        self.on_data = None

    def open(self):
        held = port_holders(self.path)
        if held:
            raise RuntimeError('the port is in use by another process:\n  ' + '\n  '.join(held))
        import fcntl  # POSIX only, and only for a real device: the bridge itself runs anywhere
        import termios
        self.fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(self.fd, termios.TIOCEXCL)
            a = termios.tcgetattr(self.fd)
            a[0] = 0  # iflag
            a[1] = 0  # oflag
            a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # cflag
            a[3] = 0  # lflag
            a[4] = a[5] = termios.B115200
            a[6][termios.VMIN] = 0
            a[6][termios.VTIME] = 0
            termios.tcsetattr(self.fd, termios.TCSANOW, a)
            termios.tcflush(self.fd, termios.TCIOFLUSH)
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise
        asyncio.get_event_loop().add_reader(self.fd, self._readable)

    def _readable(self):
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError as e:
            asyncio.get_event_loop().remove_reader(self.fd)
            if self.on_data:
                self.on_data(None, e)
            return
        if data and self.on_data:
            self.on_data(data, None)

    def flush_input(self):
        import termios
        termios.tcflush(self.fd, termios.TCIFLUSH)

    async def write(self, data, timeout=3.0):
        """All of `data`, or TimeoutError when the device takes no byte for `timeout` s."""
        view = memoryview(bytes(data))
        end = time.monotonic() + timeout
        last = time.monotonic() + max(10.0, 3 * timeout)  # a device that takes a byte now and then
        while view:
            try:
                n = os.write(self.fd, view)
                view = view[n:]
                end = time.monotonic() + timeout
            except BlockingIOError:
                if time.monotonic() > end:
                    raise TimeoutError('the serial device took no byte for %.0f s' % timeout) from None
                await asyncio.sleep(0.002)
            if view and time.monotonic() > last:
                raise TimeoutError('the serial device took the bytes too slowly')

    async def close(self):
        if self.fd is not None:
            try:
                asyncio.get_event_loop().remove_reader(self.fd)
            except Exception:  # noqa: BLE001
                pass
            os.close(self.fd)
            self.fd = None


class SimDevice:
    """js/g6-studio-sim.js in a Node process, as a byte stream."""

    def __init__(self):
        self.proc = None
        self.on_data = None
        self.task = None
        self.closing = False

    async def start(self):
        node = shutil.which('node')
        if not node:
            raise RuntimeError('node not found (run through pixi)')
        self.proc = await asyncio.create_subprocess_exec(
            node, '-e', SIM_JS, REPO, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        self.task = asyncio.create_task(self._pump())

    async def _pump(self):
        while True:
            data = await self.proc.stdout.read(65536)
            if not data:
                if self.on_data and not self.closing:
                    self.on_data(None, EOFError('the simulated controller ended'))
                return
            if self.on_data:
                self.on_data(data, None)

    def flush_input(self):
        pass

    async def write(self, data):
        self.proc.stdin.write(bytes(data))
        await self.proc.stdin.drain()

    async def close(self):
        self.closing = True
        if self.proc:
            try:
                self.proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                await asyncio.wait_for(self.proc.wait(), 3)
            except Exception:  # noqa: BLE001
                self.proc.kill()


class Bridge:
    """One WebSocket client at a time <-> the device, with a wire trace.

    Two writers exist: the page (through the WebSocket) and this script (`direct`). They
    never write at the same time (`lock`). Every request of the page passes the `guard`
    first; one it does not allow is not forwarded, `violation` is set, and from that
    moment nothing the page writes reaches the device. The same holds once the script
    has taken the port (`take`); a new connection of the page is refused then. Only a
    client that knows the `token` of this run (it is in the address the page is given)
    is taken as the page."""

    def __init__(self, dev, trace, guard=None, token=None):
        self.dev, self.trace = dev, trace
        self.guard = guard
        self.token = token
        self.ws = None
        self.lost = None
        self.blocked = False   # nothing the page writes reaches the device any more
        self.taken = False     # the script has taken the port
        self.resynced = False  # the reply stream lost its framing at some point of the take-over
        self.dropped = 0
        self.lock = asyncio.Lock()
        self.violation = asyncio.Event()
        self.gone = asyncio.Event()  # the device was lost, or did not take a request
        self.write_failed = None
        self.last_rx = time.monotonic()
        self.rx = Frames()
        self.frames = []  # reply frames since the script's last request
        dev.on_data = self._from_device

    def _from_device(self, data, err):
        if err is not None:
            self.lost = err
            self.gone.set()
            self.trace.line('!!', 'device read error: %r' % (err,))
            if self.ws:
                asyncio.ensure_future(self._close_ws(self.ws))
            return
        self.last_rx = time.monotonic()
        self.trace.line('rx', data)
        got = self.rx.feed(data)
        if self.guard:
            for status, echo, payload in got:
                self.guard.reply(status, echo, payload)
            if self.rx.suspect:
                self.guard.unsure()
        if self.blocked:
            self.frames += got
        elif self.ws:
            asyncio.ensure_future(self._send(data))

    async def _send(self, data):
        try:
            await self.ws.send(data)
        except Exception:  # noqa: BLE001 — the page closed its port meanwhile
            pass

    @staticmethod
    async def _close_ws(ws):
        try:
            await asyncio.wait_for(ws.close(), 2)
        except Exception:  # noqa: BLE001
            pass

    async def handler(self, ws, path=None):
        if self.token is not None:
            req = getattr(ws, 'request', None)
            asked = getattr(req, 'path', None) or getattr(ws, 'path', None) or path or ''
            if asked != '/' + self.token:
                self.trace.line('!!', 'a client that is not the page of this run was turned away')
                await ws.close(code=1008, reason='not the page of this run')
                return
        if self.ws is not None or self.blocked:
            await ws.close(code=1013, reason='the port is in use')
            return
        self.dev.flush_input()
        self.rx.reset()
        if self.guard:
            self.guard.buf.clear()
        self.ws = ws
        self.trace.line('--', 'page opened the port')
        try:
            async for msg in ws:
                if isinstance(msg, str):
                    continue
                if self.blocked:
                    # Not even read: the page has no way to the device any more.
                    self.dropped += 1
                    self.trace.line('--', 'a write of the page (%d bytes) is dropped: the page no longer reaches the controller' % len(msg))
                    continue
                for frame, why, tag in (self.guard.feed(msg) if self.guard else [(msg, None, None)]):
                    async with self.lock:
                        if self.blocked:
                            self.dropped += 1
                            self.trace.line('--', 'a request of the page (%d bytes) is dropped: the page no longer reaches the controller' % len(frame))
                        elif why:
                            # Held back, and the way of the page to the device is closed for good.
                            self.blocked = True
                            self.trace.line('!!', 'NOT FORWARDED, %s: %s' % (why, frame[:32].hex(' ')))
                            self.violation.set()
                        else:
                            if tag is not None:
                                self.guard.sent(tag)  # counted before it is written: an attempt counts
                            self.trace.line('tx', frame)
                            try:
                                await self.dev.write(frame)
                            except Exception as e:  # noqa: BLE001
                                # The device did not take the request, or only a part of it.
                                # Nothing more of the page goes out; the pass ends, with Stop.
                                self.blocked = True
                                self.write_failed = e
                                self.trace.line('!!', 'a write to the device failed: %r' % (e,))
                                self.gone.set()
        except websockets.ConnectionClosed:
            pass
        finally:
            if self.ws is ws:
                self.ws = None
            self.trace.line('--', 'page closed the port')

    async def take(self):
        """The script takes the port. A page write under way is finished first (the device
        never sees half a request); every later one is dropped."""
        if self.taken:
            return
        self.taken = self.blocked = True
        self.trace.line('--', 'the script takes the port from the page')
        async with self.lock:
            pass
        ws, self.ws = self.ws, None
        if ws is not None:
            await self._close_ws(ws)

    async def _boundary(self):
        """Wait for the replies to what the page asked last. When the stream did not read
        as frames, or half a reply stays unfinished, a frame start is known again only
        after a pause of 1 s: then the reader starts afresh."""
        end = time.monotonic() + 1.5
        while time.monotonic() < end and (time.monotonic() - self.last_rx < 0.25 or self.rx.partial):
            await asyncio.sleep(0.02)
        if self.rx.partial or self.rx.suspect or (self.guard and self.guard.raw):
            end = time.monotonic() + 4.0
            while time.monotonic() < end and time.monotonic() - self.last_rx < 1.0:
                await asyncio.sleep(0.05)
            self.trace.line('--', 'the reply stream is read afresh after a pause (%d bytes of an unfinished reply dropped)' % self.rx.partial)
            self.rx.reset()
            self.resynced = True  # the rest of that reply may still come, and may look like a reply
            if self.guard:
                self.guard.raw = False

    TRIES, WAIT = 3, 1.5  # of a request the script sends itself

    async def direct(self, frame, what, tries=None, wait=None):
        """One request sent by this script itself, after `take`. → (acknowledged, payload,
        text of what came back). Acknowledged = a complete reply frame with this command's
        echo and status 0. The controller answers in the order it is asked, so a reply
        with this echo that follows the request is its answer or that of the same request
        made by the page just before. With no such reply the request is sent again (Stop,
        a mode, a role and a read can be repeated)."""
        await self.take()
        tries = self.TRIES if tries is None else tries
        wait = self.WAIT if wait is None else wait
        seen = ''
        for k in range(tries):
            await self._boundary()
            self.frames.clear()
            self.trace.line('--', what + (' (try %d)' % (k + 1) if k else ''))
            try:
                async with self.lock:
                    self.trace.line('tx', frame)
                    await self.dev.write(frame)
            except Exception as e:  # noqa: BLE001 — a write that fails is tried again, like a missing reply
                self.write_failed = e
                seen = 'the write to the device failed: %r' % (e,)
                self.trace.line('!!', seen)
                await asyncio.sleep(0.2)
                continue
            end = time.monotonic() + wait
            got = None
            while time.monotonic() < end and got is None:
                got = next((f for f in self.frames if f[1] == frame[1]), None)
                if got is None:
                    await asyncio.sleep(0.02)
            seen = ' / '.join('status %d, echo 0x%02X, %d bytes' % (f[0], f[1], len(f[2])) for f in self.frames) or 'no reply'
            if got is not None and got[0] == 0:
                return True, got[2], seen
        return False, b'', seen

    async def direct_stop(self):
        """Stop sent by this script itself: the arena is left dark, every output off."""
        return await self.direct(STOP, 'script sends Stop (0x30)')


class Report:
    def __init__(self, strict=False):
        self.rows = []  # (kind, text, detail)
        self.section = ''
        self.strict = strict  # a check that could not be made is a failure, not a skip
        self.mute = False     # the terminal is gone: the report still goes to its file
        self.w = Writer()

    def _print(self, text):
        if self.mute:
            return
        try:
            print(text)
            sys.stdout.flush()
        except Exception:  # noqa: BLE001
            self.mute = True

    def say(self, text):
        """A line for the terminal. It never raises and never waits: a closed or a blocked
        terminal must not stand between the pass and its Stop. The line is printed on a
        thread of its own."""
        if not self.mute:
            self.w.put(lambda: self._print(text))

    def drain(self, timeout=5.0):
        """Wait until the lines said so far are on the terminal (at the end of the pass)."""
        return self.w.drain(timeout)

    def head(self, title):
        self.section = title
        self.rows.append(('head', title, ''))
        self.say('\n== ' + title + ' ==')

    def _add(self, kind, mark, msg, detail):
        d = '' if detail in ('', None) else str(detail)
        self.rows.append((kind, msg, d))
        self.say('  %-6s%s%s' % (mark, msg, (' — ' + d[:500]) if d else ''))

    def check(self, ok, msg, detail=''):
        self._add('ok' if ok else 'fail', 'ok' if ok else 'FAIL', msg, detail if not ok else '')
        return bool(ok)

    def note(self, msg, detail=''):
        self._add('note', 'note', msg, detail)

    def skip(self, msg, why='', optional=False):
        """A check that was not made. `optional`: it was not asked for (an opt-in). With
        --strict any other skip fails the pass: a measurement that is missing is not a pass."""
        if self.strict and not optional:
            self._add('fail', 'FAIL', msg + ' (not checked, and --strict asks for it)', why)
        else:
            self._add('skip', 'skip', msg, why)

    def count(self, kind):
        return sum(1 for r in self.rows if r[0] == kind)

    def markdown(self, title, intro):
        out = ['# ' + title, '', intro, '']
        out.append('%d checks passed, %d failed, %d skipped.' % (self.count('ok'), self.count('fail'), self.count('skip')))
        mark = {'ok': 'pass', 'fail': '**FAIL**', 'note': 'note', 'skip': 'skipped'}
        for kind, msg, d in self.rows:
            if kind == 'head':
                out += ['', '## ' + msg, '', '| Result | What | Detail |', '|---|---|---|']
            else:
                out.append('| %s | %s | %s |' % (mark[kind], msg.replace('|', '\\|'), d.replace('|', '\\|').replace('\n', ' ')[:700]))
        return '\n'.join(out) + '\n'


async def wait_for(p, expr, timeout=15.0, step=0.1):
    t = 0.0
    v = None
    while t < timeout:
        v = await p.js(expr)
        if v:
            return v
        await asyncio.sleep(step)
        t += step
    return v


def fit_line(xs, ys):
    """Least squares y = a + b x. → (a, b, largest residual)."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else 0.0
    a = my - b * mx
    return a, b, max(abs(y - (a + b * x)) for x, y in zip(xs, ys))


class Watchdog(threading.Thread):
    """The last resort, outside the event loop. Everything else in this script runs on one
    event loop, and something that blocks it would stop the time limit and the Stop with
    it. This thread only looks at the clock. When the pass is not over `limit` seconds
    after its start, or when the event loop has not given a sign of life (`beat`) for
    `stall` seconds, it writes Stop to the serial device itself (when the pass was armed)
    and ends the process with code 3."""

    def __init__(self, limit, fd=lambda: None, armed=lambda: False, leave=os._exit, note=None, stall=None):
        super().__init__(daemon=True)
        self.deadline = time.monotonic() + limit
        self.stall = stall
        self.last = time.monotonic()
        self.fd, self.armed, self.leave, self.note = fd, armed, leave, note
        self.done = threading.Event()
        self.fired = False
        self.why = ''
        self.sent = 0

    def beat(self):
        """The event loop is alive."""
        self.last = time.monotonic()

    def _leave_note(self):
        try:
            with open(self.note, 'w') as f:
                f.write('%s The watchdog thread wrote Stop (0x30) to the serial device %d times and ended the process. '
                        'No reply was read: LOOK AT THE ARENA.\n' % (self.why, self.sent))
        except Exception:  # noqa: BLE001
            pass

    def run(self):
        while not self.done.wait(0.25):
            now = time.monotonic()
            if now >= self.deadline:
                self.why = 'The pass did not end in time.'
            elif self.stall is not None and now - self.last > self.stall:
                self.why = 'The event loop of the pass gave no sign of life for %.0f s.' % self.stall
            else:
                continue
            self.fired = True
            fd = self.fd()
            if fd is not None and self.armed():
                for _ in range(3):
                    try:
                        self.sent += 1 if os.write(fd, STOP) == len(STOP) else 0
                    except OSError:
                        pass
                    time.sleep(0.3)
            if self.note:
                # On a thread of its own: a disk that blocks must not keep the process alive.
                t = threading.Thread(target=self._leave_note, daemon=True)
                t.start()
                t.join(2.0)
            self.leave(3)
            return


MODE_RECORD_BYTES = 16


def read_mode_record(rec):
    """The payload of the mode record (0x1E) → what the end of the pass needs, or None
    when it is not that record (exact length, a version this script knows)."""
    if len(rec) != MODE_RECORD_BYTES or rec[0] not in (1, 2):
        return None
    return {'selected': rec[2], 'running': bool(rec[7] & 0x01), 'all_on_range': rec[13]}


PWM_RECORD_BYTES = 14


def read_pwm_record(rec):
    """The payload of the PWM record of Digital IO 3 / 4 (0x93) → the shared period, both
    duties and whether the ports are outputs, or None when it is not that record."""
    if len(rec) < PWM_RECORD_BYTES or rec[0] != 1:
        return None
    if not 100 <= int.from_bytes(rec[6:10], 'little') <= 1000000:
        return None  # not a period a request could set again
    return {'present': bool(rec[1] & 0x01), 'outputs': bool(rec[1] & 0x02), 'duty3': rec[2] | rec[3] << 8, 'duty4': rec[4] | rec[5] << 8,
            'period': int.from_bytes(rec[6:10], 'little')}


TABLE_MAX_NS, TABLE_SUM_MAX_NS = 45000, 48000  # the limits of a table request (one on-time, the four together)


def read_panel_table(rec):
    """The payload of one panel's table read (0xDC: the panel's status byte, then page 0)
    → (mode, four on-times in ns), or None. None also for a table the script could not
    set again with a request, or that is not what the panel shows with: a panel status
    other than 0 (the controller counts that as a failed read-back), a page of another
    format, a table the scan does not run yet (flags bit 0 clear), a mode that is not 0
    or 1, on-times over the limits of a request."""
    if len(rec) < 21 or rec[0] != 0 or rec[1] != 1 or not rec[2] & 0x01 or rec[3] not in (0, 1):
        return None
    times = [rec[4 + 2 * i] | rec[5 + 2 * i] << 8 for i in range(4)]
    if max(times) > TABLE_MAX_NS or sum(times) > TABLE_SUM_MAX_NS:
        return None
    return rec[3], times


def panel_table_frame(panel, mode, times):
    """[0D DD first last 00 mode 4 x u16]: this table on one panel until it restarts
    (action 0: nothing is stored on the panel)."""
    return bytes([0x0D, 0xDD, panel, panel, 0x00, mode]) + b''.join(int(w).to_bytes(2, 'little') for w in times)


def nothing_left():
    """What the end of a pass has done, before it has done anything."""
    return {'stop': False, 'reply': '', 'stopped': None, 'put_back': [], 'not_put_back': [], 'twice': False, 'record': None, 'stops': 0}


async def leave_dark(bridge, fl, res=None):
    """The script takes the port from the page and sends Stop itself, reads the mode
    record, then puts back what the page did not, and reads again what the opt-in tests
    changed (the PWM period, a panel's table). → what happened. It is written into `res`
    step by step, so a caller that gives up waiting still has what was done until then.
    No word is printed here and nothing is written to a file: the Stop depends on the
    device alone."""
    res = nothing_left() if res is None else res
    await bridge.take()
    # Also with a device that looks lost: the attempt costs nothing, and a write that fails
    # is reported by the caller.
    now = None
    for _ in range(3):
        ok, _, seen = await bridge.direct_stop()
        res['stops'] += 1
        res['reply'] = (res['reply'] + ' / asked again: ' if res['reply'] else '') + seen
        if ok and bridge.resynced and not res['twice']:
            # The reply stream had lost its framing, and the rest of an old reply may have
            # come late and looked like the acknowledgment. Stop can be repeated: a second
            # one, asked after the stream is quiet, must be acknowledged too.
            res['twice'] = True
            continue
        res['stop'] = ok
        if not ok:
            return res
        # Not only "Stop was accepted": the controller's own record of the display.
        ok, rec, seen = await bridge.direct(GET_MODE, 'script reads the mode record (0x1E)')
        now = read_mode_record(rec) if ok else None
        res['mode_record'] = rec.hex(' ') or seen
        res['record'] = now
        res['stopped'] = None if now is None else not now['running']
        if now is None or not now['running']:
            break
        # Acknowledged, and the record says that a display still runs: Stop again.
    todo = []
    before = fl.get('mode_before')
    if before is not None:
        # Decided on the record read just now. Without it: set the mode when the pass
        # ever changed it (setting the mode it found a second time changes nothing).
        if (now is not None and now['selected'] != before) or (now is None and fl.get('mode_touched')):
            todo.append(('the mode the pass found (%d)' % before, bytes([0x02, 0x1D, before])))
    for port, code in sorted(fl.get('roles', {}).items()):
        todo.append(('the role of Digital IO %d the pass found (code %d)' % (port, code), bytes([0x03, 0xAC, port, code])))
    confirmed = res['stopped'] is True

    async def put(what, frame, accepted=None, wait=None, tries=None):
        # While a display still runs, nothing is put back. Without the record, nothing
        # that makes a port an output (a "frame start" output would pulse with a display).
        enables = (frame[1] == 0xAC and frame[3] >= 2) or (frame[1] == 0xAE and frame[2] == 1)
        if res['stopped'] is False or (enables and not confirmed):
            res['not_put_back'].append(what)
            return False
        ok, payload, seen = await bridge.direct(frame, 'script sets ' + what, wait=wait, tries=tries)
        if ok and accepted is not None and not accepted(payload):
            ok, seen = False, seen + ' (acknowledged, but not as asked: %s)' % payload.hex(' ')
        res['put_back'].append((what, ok, seen))
        return ok

    for what, frame in todo:
        await put(what, frame)

    # The PWM of Digital IO 3 / 4, before their direction: the controller takes a duty
    # and a period only while the ports are outputs. Read first; set only what differs.
    pwm = fl.get('pwm')  # the period the pass found before its PWM test, in us
    pwm_now = pwm_seen = None
    if pwm is not None:
        ok, rec, seen = await bridge.direct(GET_PWM, 'script reads the PWM record (0x93)', tries=2)
        pwm_now, pwm_seen = (read_pwm_record(rec) if ok else None), (rec.hex(' ') or seen)
        res['pwm'] = {'found': pwm, 'now': pwm_now, 'seen': pwm_seen}
        if pwm_now and pwm_now['outputs']:
            for port in (3, 4):
                if pwm_now['duty%d' % port]:
                    await put('PWM off on Digital IO %d' % port, bytes([0x04, 0x92, port, 0, 0]))
            # Read again while the ports are still outputs (as inputs the controller takes no
            # period): a request that was acknowledged and not taken is sent once more.
            for _ in range(2):
                if not pwm_now or pwm_now['period'] == pwm:
                    break
                if not await put('the PWM period the pass found (%d us)' % pwm, bytes([0x05, 0x92]) + pwm.to_bytes(4, 'little')):
                    break
                ok, rec, seen = await bridge.direct(GET_PWM, 'script reads the PWM record after the period (0x93)', tries=2)
                pwm_now, pwm_seen = (read_pwm_record(rec) if ok else None), (rec.hex(' ') or seen)
        elif pwm_now is None:
            # The record could not be read. The period is set all the same, before the
            # ports become inputs (after that the controller takes none): setting the
            # period it already has changes nothing, and Stop has ended every duty.
            await put('the PWM period the pass found (%d us), set without the record' % pwm, bytes([0x05, 0x92]) + pwm.to_bytes(4, 'little'))
    d34 = fl.get('d34')
    if d34 and d34[0] is not None:
        await put('the direction and edge recording of Digital IO 3 / 4 the pass found', bytes([0x03, 0xAE, d34[0], d34[1] or 0]))
        # Not only "accepted": what the controller says the ports are now.
        ok, rec, seen = await bridge.direct(GET_D34, 'script reads the direction of Digital IO 3 / 4 (0xAF)', tries=2)
        res['d34'] = {'found': (d34[0], d34[1] or 0), 'now': (rec[1], rec[2]) if ok and len(rec) >= 7 and rec[0] & 0x01 else None, 'seen': rec.hex(' ') or seen}
    if pwm is not None:
        if res['put_back'] or res['not_put_back']:
            ok, rec, seen = await bridge.direct(GET_PWM, 'script reads the PWM record again (0x93)', tries=2)
            pwm_now, pwm_seen = (read_pwm_record(rec) if ok else None), (rec.hex(' ') or seen)
        res['pwm'] = {'found': pwm, 'now': pwm_now, 'seen': pwm_seen}

    # The table of the panel the window-table test changed: read, and set again when it
    # is not the one the pass read before the test (session only, nothing is stored).
    win = fl.get('win')  # (panel, mode, on-times) read before the test
    if win is not None:
        panel, mode, times = win[0], win[1], list(win[2])
        get = bytes([0x02, 0xDC, panel])
        quiet = True  # False once a Stop after a failed panel request was not acknowledged: nothing more goes to the panel

        async def stop_after():
            # The firmware's rule after a table read or request that a panel did not answer
            # as asked: the panel may still wait for a read. Stop before the next request.
            nonlocal quiet
            ok, _, seen = await bridge.direct_stop()
            res['stops'] += 1
            if quiet:
                res['win_stop'] = (ok, seen)
            quiet = quiet and ok

        async def read(what):
            # One try (a panel answers within 2 s or not at all): the end has a time limit.
            ok, rec, seen = await bridge.direct(get, what, wait=3.0, tries=1)
            if not ok and res['stopped'] is not False:
                await stop_after()
            return (read_panel_table(rec) if ok else None), (rec.hex(' ') or seen)

        table, table_seen = await read('script reads the table of panel %d (0xDC)' % panel)
        res['win'] = {'panel': panel, 'found': (mode, times), 'now': table, 'seen': table_seen}
        what = 'the table panel %d had before the window-table test (%s ns)' % (panel, ', '.join(map(str, times)))
        if table == (mode, times):
            pass
        elif not fl.get('win_changed') or (table is not None and fl.get('win_test') is not None and table != (mode, list(fl['win_test']))):
            # The pass sent no table request, or the panel has a table that is neither the
            # one the pass read nor its test table: not the pass's own change. It is left,
            # and reported.
            res['win_conflict'] = table is not None
        elif not quiet:
            res['not_put_back'].append(what + ' (the Stop after its failed read was not acknowledged)')
        else:
            took = await put(what, panel_table_frame(panel, mode, times), accepted=lambda p: len(p) == 4 and p[0] == p[1] == panel and p[2] == 1 and p[3] == 0, wait=5.0, tries=1)
            if res['stopped'] is not False:
                if not took:
                    await stop_after()
                if quiet:
                    # Read again whatever the request's result says: what the panel has now.
                    table, table_seen = await read('script reads the table of panel %d again (0xDC)' % panel)
                else:
                    table, table_seen = None, 'not read: the Stop before the read was not acknowledged (%s)' % res['win_stop'][1]
        res['win'] = {'panel': panel, 'found': (mode, times), 'now': table, 'seen': table_seen}

    if res['put_back']:
        ok, rec, seen = await bridge.direct(GET_MODE, 'script reads the mode record again (0x1E)')
        res['record_after'] = read_mode_record(rec) if ok else None
    return res


async def own_stop(bridge, guard, fl, rep, limit=40.0):
    """The end of every pass. First the device: the script takes the port and, when the
    pass was armed, sends its own Stop. Only then the words about it. → what happened
    (None when the pass only read and no Stop was sent)."""
    left = None
    if not guard.armed:
        # The pass has only read (the guard let nothing else through). A controller it
        # turned away from is left as it is.
        try:
            await asyncio.wait_for(bridge.take(), 5)
        except BaseException:  # noqa: BLE001
            pass
    else:
        left = nothing_left()
        # A panel's table is the pass's to set again only when the bridge wrote a table
        # request to the device (also one whose reply was lost), and then only when the
        # panel has the test table of this pass or none that can be read.
        if guard.table_sent:
            fl['win_changed'] = True
        if guard.table_test is not None:
            fl['win_test'] = list(guard.table_test)
        try:
            await asyncio.wait_for(leave_dark(bridge, fl, left), limit)
        except BaseException as e:  # noqa: BLE001 — a failed Stop is reported, not raised
            # What was done until here stays in `left`: a Stop that was acknowledged
            # before a later step ran out of time is still an acknowledged Stop.
            left['error'] = ('the end of the pass took longer than %.0f s' % limit) if isinstance(e, asyncio.TimeoutError) else repr(e)[:300]
    rep.head('The script\'s own Stop')
    if left is None:
        rep.note('no Stop sent', 'the pass only read from the controller: the guard on the wire let no other request through (%d reads, %d held back)' % (guard.reads, guard.held))
        return left
    trouble = bridge.lost if bridge.lost is not None else bridge.write_failed
    if not rep.check(left['stop'], 'the script\'s own Stop (0x30), sent after it took the port from the page, is acknowledged (a reply frame with status 0 and echo 0x30)',
                     (left.get('error') or '') + ' ' + left['reply']):
        if trouble is not None:
            rep.check(False, 'the serial device was lost or took no bytes: the script\'s Stop did not get through. THE STATE OF THE ARENA IS NOT KNOWN', repr(trouble))
        else:
            rep.check(False, 'THE STATE OF THE ARENA IS NOT KNOWN: Stop was not acknowledged', 'look at the arena, or connect and press STOP')
    else:
        if trouble is not None:
            rep.note('the serial device had failed before', 'and the script\'s Stop still got through: %r' % (trouble,))
        if left['twice']:
            rep.note('Stop was sent twice', 'the reply stream was not readable as frames when the script took the port, so one acknowledgment was not taken as proof: ' + left['reply'])
        if left['stopped'] is None:
            rep.check(False, 'after Stop the controller\'s mode record could be read. It could not: Stop was acknowledged, but THAT NO DISPLAY IS RUNNING IS NOT CONFIRMED', left.get('mode_record'))
        else:
            rep.check(left['stopped'], 'after it, the controller\'s mode record (read by the script) says that no display is running'
                      + ('' if left['stopped'] else '. IT SAYS THAT A DISPLAY RUNS, after %d Stops' % left['stops']), left.get('mode_record'))
    if left['stop'] and left.get('error'):
        open_ = [what for key, what in (('pwm', 'the PWM period of Digital IO 3 / 4'), ('d34', 'the direction of Digital IO 3 / 4'), ('win', 'the table of the panel of the window-table test'))
                 if fl.get(key) is not None and key not in left]
        if fl.get('roles') or fl.get('d34') or fl.get('mode_touched'):
            open_.append('the mode, the roles and the direction of the digital ports, as far as they are not listed below as set again')
        rep.check(False, 'the end of the pass ran to its end. It did not: what follows is what was done until then', left['error']
                  + ('. Not read again, so not known to be as found: ' + '; '.join(open_) if open_ else ''))
    for what, ok, seen in left['put_back']:
        rep.check(ok, 'the script sets again: ' + what, seen)
    for what in left.get('not_put_back', []):
        rep.check(False, 'NOT put back, because the display is not known to be stopped: ' + what)
    if left['put_back']:
        after = left.get('record_after')
        before = fl.get('mode_before')
        rep.check(bool(after) and not after['running'] and (before is None or after['selected'] == before),
                  'after that the mode record says: no display is running, and the mode is the one the pass found', after)
    pw = left.get('pwm')
    if pw:
        now = pw['now']
        why = ''
        if now and now['period'] != pw['found'] and not now['outputs']:
            why = ('. IT IS %d us: the controller takes a period only while Digital IO 3 / 4 are outputs, and the pass leaves them as inputs; '
                   'a restart of the controller sets its own' % now['period'])
        rep.check(bool(now) and now['period'] == pw['found'] and not now['duty3'] and not now['duty4'],
                  'at the end the PWM record (read by the script) says: the period is the one the pass found (%d us), and no PWM runs%s' % (pw['found'], why), pw['seen'])
    d3 = left.get('d34')
    if d3:
        rep.check(d3['now'] == d3['found'], 'at the end the controller says (read by the script): Digital IO 3 / 4 have the direction and the edge recording the pass found'
                  + ('' if d3['now'] == d3['found'] else '. THEY DO NOT: found %s, now %s' % (d3['found'], d3['now'])), d3['seen'])
    ws = left.get('win_stop')
    if ws:
        rep.check(ws[0], 'after a table read or request that the panel did not answer as asked, the script\'s Stop is acknowledged before the next request to the panel', ws[1])
    wn = left.get('win')
    if left.get('win_conflict'):
        rep.check(False, 'panel %d has a table that is not the one the pass read and not one the pass set (it sent %s): it is left as it is'
                  % (wn['panel'], 'a table request' if fl.get('win_changed') else 'no table request'), wn['seen'])
    if wn:
        rep.check(wn['now'] == wn['found'], 'at the end panel %d has the table it had before the window-table test (read by the script: %s ns)'
                  % (wn['panel'], ', '.join(map(str, wn['found'][1]))), wn['seen'])
    return left


async def run(args, flags=None):
    flags = flags if flags is not None else {}
    rep = Report(strict=args.strict)
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    trace = Trace(os.path.join(out, 'wire.log'))
    obs = {'schema': 2, 'device': args.device, 'started': time.strftime('%Y-%m-%d %H:%M:%S'), 'range': args.range}
    sim = args.device == 'sim'
    dev = SimDevice() if sim else SerialDevice(args.device)
    if sim:
        await dev.start()
    else:
        dev.open()
    guard = Guard(args.range, ao=bool(args.ao or args.tee), dio=[c for c in args.dio if c in '12'], d34=args.d34, windows=args.windows,
                  qwiic=bool(args.qwiic or args.expect_qwiic))
    # Only the page of this run may use the bridge: its origin, and a token in the address.
    token = secrets.token_hex(16)
    bridge = Bridge(dev, trace, guard, token=token)
    # Outside the event loop: Stop and exit when the pass is not over well after its limit.
    dog = Watchdog(args.max_seconds + 90, fd=lambda: getattr(dev, 'fd', None), armed=lambda: guard.armed,
                   note=os.path.join(out, 'WATCHDOG.txt'), stall=30.0)
    dog.start()

    async def alive_sign():
        while True:
            dog.beat()
            await asyncio.sleep(0.5)
    beat_task = asyncio.ensure_future(alive_sign())
    ws_port = free_port()
    http_port = free_port()
    base = f'http://127.0.0.1:{http_port}'
    ws_server = await websockets.serve(bridge.handler, '127.0.0.1', ws_port, max_size=None, origins=[base])
    profile = tempfile.mkdtemp(prefix='g6-studio-hw-chrome-')
    # What the end of the pass must know, whatever happened before it.
    fl = {'server': None, 'browser': None, 'page': None, 'connected': False,
          'mode_before': None, 'mode_touched': False,
          'allon_found': None, 'allon_now': None,
          # what the script itself puts back after its Stop when the page did not:
          'roles': {},      # Digital IO port -> the role code the pass found
          'd34': None,      # (mode code, edges byte) of Digital IO 3 / 4 as found
          # what the script reads again after its Stop, and sets when it differs:
          'win_changed': False,  # set at the end: the bridge wrote a table request to the device
          'pwm': None,      # the PWM period of Digital IO 3 / 4 as found, in us
          'win': None}      # (panel, mode, on-times) of the panel of the window-table test, as found

    async def body():
        fl['server'] = serve(REPO, http_port)
        b, p = await open_page(find_chrome(args.chrome), free_port(), profile)
        fl['browser'], fl['page'] = b, p
        await p.send('Page.addScriptToEvaluateOnNewDocument',
                     {'source': SHIM_JS % json.dumps(f'ws://127.0.0.1:{ws_port}/{token}')})
        errors = lambda: [e for e in p.errors if not any(s in e for s in IGNORE_ERR)]  # noqa: E731

        async def text(sel):
            return await p.js("(()=>{const e=document.querySelector(%s); return e ? e.textContent : null;})()" % json.dumps(sel))

        async def title(sel):
            return await p.js("(()=>{const e=document.querySelector(%s); return e ? e.title : null;})()" % json.dumps(sel))

        async def usable(sel):
            """The control exists, is shown and is enabled. Else the reason (its tooltip)."""
            return await p.js("""(()=>{const e=document.querySelector(%s); if(!e) return {ok:false, why:'no such control'};
                const hid = e.hidden || e.offsetParent === null;
                return {ok: !e.disabled && !hid, why: hid ? 'hidden' : (e.title || 'disabled')};})()""" % json.dumps(sel))

        async def click(sel):
            await p.js("document.querySelector(%s).scrollIntoView({block:'center'}); true" % json.dumps(sel))
            await asyncio.sleep(0.05)
            await p.click(sel)

        async def act(sel, what):
            """Click a control if the page allows it. → True when clicked."""
            u = await usable(sel)
            if not u['ok']:
                rep.skip(what, u['why'])
                return False
            await click(sel)
            return True

        async def set_value(sel, value, event='change'):
            u = await usable(sel)
            if not u['ok']:
                return False
            await p.js("(()=>{const e=document.querySelector(%s); e.value=%s; e.dispatchEvent(new Event(%s,{bubbles:true})); return true;})()"
                       % (json.dumps(sel), json.dumps(str(value)), json.dumps(event)))
            await asyncio.sleep(0.3)
            return True

        async def log_tail(n=6):
            return await p.js("document.getElementById('log').innerText.trim().split('\\n').slice(-%d).join(' / ')" % n)

        # A mark in the page's log and the lines after it: counted lines, not characters on
        # the screen (the page shows the last 800 lines and drops older ones).
        async def log_len():
            return await p.js('window.G6Studio.logMark()')

        async def log_since(n):
            return await p.js('window.G6Studio.logSince(%d)' % n)

        def refused(since):
            low = since.lower()
            return 'failed' in low or 'refused' in low or 'rejected' in low

        async def shot(name):
            await p.js('window.scrollTo(0, 0); true')
            await p.shot(os.path.join(out, name))

        ST = 'window.G6Studio.st'

        # ── measurements: what the bench shows without eyes ──
        async def supply(seconds=1.0, settle=0.7):
            """The supply current the page shows, in mA: the median of readings over
            `seconds`, after `settle`. None when this board does not report its supply."""
            await asyncio.sleep(settle)
            vals, rec, fs = [], None, 0
            for _ in range(max(3, int(seconds / 0.1))):
                v = await p.js("(()=>{const G=window.G6Studio; if(!G.st.g||!G.st.g.power) return null; const s=G.supplyNow(); return s ? {ma:s.ma, fs:s.fromSamples, rec:G.st.power ? G.st.power.supplyMa : null} : null;})()")
                if v:
                    vals.append(v['ma'])
                    fs += 1 if v['fs'] else 0
                    rec = v['rec']
                await asyncio.sleep(0.1)
            if not vals:
                return None
            if fs < len(vals) and await p.js(f'!!({ST}.g && {ST}.g.modes)') and not fl.get('stale_said'):
                # With the 1 ms samples the page shows their mean. A value from the status
                # record means that the samples have stopped: an old value would look steady.
                fl['stale_said'] = True
                rep.check(False, 'the supply current the page shows comes from the 1 ms samples (they flow)', '%d of %d readings came from the status record' % (len(vals) - fs, len(vals)))
            vals.sort()
            return {'ma': vals[len(vals) // 2], 'record': rec, 'from_samples': fs, 'n': len(vals)}

        def ma(s):
            return '%.0f mA' % s['ma'] if s else 'not read'

        async def inputs(seconds=1.0, settle=0.6):
            """Mean of Analog In 1 and 2 as the page has them, in mV."""
            await asyncio.sleep(settle)
            a, bb, seqs = [], [], set()
            for _ in range(max(5, int(seconds / 0.05))):
                v = await p.js("(()=>{const s=window.G6Studio.inputsNow(); return s ? {a:s.ai1Mv, b:s.ai2Mv, seq:s.seq} : null;})()")
                if v:
                    a.append(v['a'])
                    bb.append(v['b'])
                    seqs.add(v['seq'])
                await asyncio.sleep(0.05)
            if a and len(seqs) < 3:
                # The same sample again and again is not a reading: the samples have stopped.
                rep.check(False, 'the analog inputs give new samples while they are read', '%d different samples in %d looks' % (len(seqs), len(a)))
                return None
            return (sum(a) / len(a), sum(bb) / len(bb)) if a else None

        async def replies():
            """The controller's panel reply counts, read through the page's session."""
            return await p.js("""(async()=>{const G=window.G6Studio; if(!G.st.g||!G.st.g.replyCheck) return null;
                const W=window.ArenaWireG6;
                const s=W.decodePanelReplySummary(await G.session.send(W.encodeGetPanelReplyStats(), {silent:true, quiet:true, background:true}));
                return s ? {on:s.checkOn, checked:s.checked, match:s.match, none:s.none, empty:s.empty, mismatch:s.mismatch, absent:s.absent, bad:s.badPerPanel} : null;})()""")

        async def alive():
            """Uptime and the power counters: a restart of the controller shows here."""
            return await p.js("""(()=>{const s=window.G6Studio.st; return {uptimeMs: s.health ? s.health.uptimeMs : null,
                resetCause: s.health ? s.health.resetCause : null, drops: s.power ? s.power.powerGoodDrops : null,
                hardResets: s.power ? s.power.hardResets : null, conn: window.G6Studio.session.connectionCount, at: Date.now()};})()""")

        FRESH = '{silent:true, quiet:true, background:true}'

        async def mode_rec():
            """The controller's mode record, read now through the page's session (the page's
            own copy is up to a second old). → None on firmware without it."""
            return await p.js(f"""(async()=>{{const s={ST}; if(!s.g||!s.g.modes) return null; const GW=window.G6StudioWire;
                try {{ const m=GW.decodeOperatingMode(await window.G6Studio.session.send(GW.encodeGetOperatingMode(), {FRESH}));
                    return m ? {{selected:m.selected, custom:!!m.custom, running:!!m.running, allOnRange:m.allOnRange}} : null; }} catch(_) {{ return null; }}}})()""")

        async def running_is(want):
            """Does the controller report the display as running (or stopped)? Asked now, and
            again for up to 3 s. → None on firmware without the mode record."""
            if await p.js(f'{ST}.mode ? 1 : 0') != 1:
                return None
            for _ in range(15):
                m = await mode_rec()
                if m and m['running'] == want:
                    return True
                await asyncio.sleep(0.2)
            return False

        async def running_says(want, msg):
            """A check on the controller's own record of the display. A record that cannot
            be read is a check that was not made, and is said."""
            r = await running_is(want)
            if r is None:
                rep.skip(msg, 'the mode record could not be read')
            else:
                rep.check(r, msg)
            return r

        async def dio_fresh():
            """The roles of Digital IO 1 / 2 and the direction of 3 / 4, read now through the
            page's session. What could not be read stays None, and None never allows a
            port to be driven. d34 'none' = the firmware record was read on this connection
            and says that this build has no Digital IO 3 / 4 (or the ports are not there)."""
            return await p.js(f"""(async()=>{{const s={ST}; const W=window.ArenaWireG6; const send=(b)=>window.G6Studio.session.send(b, {FRESH});
                const out={{roles:null, codes:null, d34:null, d34Code:null, edges:null, ao:null, hasRoles:!!(s.g&&s.g.ioExt), hasD34:!!(s.g&&s.g.dio34)}};
                if(!s.g) return out;
                try {{ if(s.g.ioExt) {{ const d=W.decodeDioRole(await send(W.encodeGetDioRole())); if(d) {{ out.roles=d.map(x=>x.role); out.codes=d.map(x=>x.roleCode); }}
                    const a=W.decodeAoVoltage(await send(W.encodeGetAoVoltage())); if(typeof a==='number') out.ao=a; }} }} catch(_) {{}}
                try {{ if(!s.g.dio34) {{ if(s.fw) out.d34='none'; }} else {{ const d=W.decodeDio34(await send(W.encodeGetDio34()));
                    if(d) {{ out.d34 = d.present ? d.mode : 'none'; if(d.present) {{ out.d34Code=d.modeCode; out.edges=d.edges; }} }} }} }} catch(_) {{}}
                return out;}})()""")

        async def pwm_fresh():
            """The PWM record of Digital IO 3 / 4, read now through the page's session. → None
            on firmware without it, on a board without the ports, and when the read fails."""
            return await p.js(f"""(async()=>{{const s={ST}; const W=window.ArenaWireG6; if(!s.g||!s.g.pwm) return null;
                try {{ const d=W.decodeDio34Pwm(await window.G6Studio.session.send(W.encodeGetDio34Pwm(), {FRESH}));
                    return d && d.present ? {{period:d.periodUs, duty3:d.duty3, duty4:d.duty4, outputs:!!d.outputs}} : null; }} catch(_) {{ return null; }}}})()""")

        async def win_fresh(panel):
            """The table one panel uses now (mode, four on-times in ns), read from the panel
            through the page's own guarded read (after one that fails the page stops the
            display or switches table requests off). The display must be stopped. → None
            when it could not be read."""
            return await p.js(f"""(async()=>{{const GW=window.G6StudioWire; const s={ST}; if(!s.g||!s.g.windows) return null;
                try {{ const w=await window.G6Studio.readPanelTable({int(panel)});
                    return w ? {{mode:w.activeMode, windows:Array.from(w.activeWindows)}} : null; }} catch(_) {{ return null; }}}})()""")

        async def pwm_wire():
            """The PWM record as this script reads it on the wire, in a reply that comes
            after this moment. → None when no such reply reads as the record."""
            n = guard.pwm_n
            await pwm_fresh()
            return guard.pwm_found(since=n)

        async def table_wire(panel):
            """(mode, on-times) of one panel as this script reads it on the wire, in a reply
            that comes after this moment. → None when no such reply reads as its table."""
            n = guard.table_n
            await win_fresh(panel)
            return guard.table_now(panel, since=n)

        async def met():
            """The controller's frame counters, read now through the page's session (the page's
            own copy is up to a second old), as differences from the display's start."""
            return await p.js(f"""(async()=>{{const s={ST}; if(!s.g||!s.g.modes) return null; const GW=window.G6StudioWire;
                const now=GW.decodeMetronome(await window.G6Studio.session.send(GW.encodeGetMetronome(), {{silent:true, quiet:true, background:true}}));
                if(!now) return null; const m=window.G6StudioCore.metronomeSince(s.metBase, now);
                return {{frames:now.frames, late:m.late, skipped:m.skippedSlots+m.skippedFrames, lost:m.lostTicks, at:performance.now()}};}})()""")

        # ───────────── connect ─────────────
        rep.head('Connect and status line (rows 1 to 5)')
        await p.size(1440, 1100)
        await p.goto(f'{base}/g6_studio.html', settle=1.5)
        await p.js('window.confirm = () => false; true')  # the page's one question (Digital IO 3 / 4 to outputs) is answered No unless --d34
        rep.check(not errors(), 'the page loads without console errors', errors())
        rep.check(await p.js('navigator.serial.bridged === true && !window.G6SimController'),
                  'the page uses the serial bridge, not the simulator')
        t0 = time.monotonic()
        await click('#btnConnect')
        ok = await wait_for(p, 'window.G6Studio.session.connected', args.connect_timeout, 0.25)
        obs['connect_s'] = round(time.monotonic() - t0, 2)
        if not rep.check(ok, 'Connect: the session reports ready (%.1f s)' % obs['connect_s'],
                         await text('#notice') or await log_tail()):
            raise RuntimeError('the page did not connect')
        fl['connected'] = True
        t_conn = time.monotonic()
        if not await wait_for(p, f'{ST}.g && {ST}.patterns.length > 0', 20, 0.25):
            rep.note('pattern list', 'the page lists no pattern 20 s after Connect (an empty card, or a list that is still being read)')
        await asyncio.sleep(2.5)  # two status polls
        st = await p.js("""(()=>{const s=window.G6Studio.st; return {info:s.info, fw:s.fw, g:s.g, mode:s.mode, power:s.power, rows:s.rows, dio:s.dio, d34:s.d34, ao:s.ao,
            health:s.health && s.health.load ? s.health.load : null, patterns:s.patterns,
            inv: s.inv ? {count: s.inv.entries ? s.inv.entries.length : null, present: s.inv.entries.filter(e=>e.status>=2).map(e=>e.panel)} : null};})()""")
        obs['state_after_connect'] = st
        status = await text('#status')
        obs['status_line'] = status
        rep.note('status line', ' '.join(status.split()))
        rep.note('feature gates of this firmware', json.dumps(st['g']))
        g = st['g'] or {}
        fw = st['fw'] or {}
        bits = (st['info'] or {}).get('featureBits')
        rep.note('feature list (0xC2)', '0x%08X' % bits if isinstance(bits, int) else 'not reported')
        rep.check(bool(fw.get('sha')), 'the firmware commit is shown', fw)
        rep.note('firmware', '%s %s %s%s, %s rows x %s columns' % (fw.get('sha'), fw.get('date'), fw.get('branch'),
                                                                  ' (dirty)' if fw.get('dirty') else '', fw.get('rows'), fw.get('cols')))
        # A pass that was planned for one firmware does not light another one.
        planned = True
        if args.expect_sha:
            planned = rep.check(str(fw.get('sha', '')).startswith(args.expect_sha) and not fw.get('dirty'),
                                'the controller runs the firmware this pass was planned for (%s)' % args.expect_sha, fw.get('sha')) and planned
        board = await text('#stBoard')
        if st['mode']:
            fl['mode_before'] = st['mode']['selected']
            rep.check(st['mode'].get('boardId', 0) > 0, 'the controller reports a board id', st['mode'].get('boardId'))
            rep.check('not reported' not in board, 'the status line names the board', board)
        else:
            rep.check('not reported' in board, 'firmware without the mode record: "board not reported"', board)
        build_line = [ln for ln in (await log_since(0)).split('\n') if 'Firmware build' in ln]
        rep.note('build', build_line[-1].strip() if build_line else 'the controller\'s reply does not say which build it is')
        if args.expect_build:
            # The decision is on the name itself (board id and feature bits), not on text.
            named = await p.js(f"(()=>{{const s={ST}; return s.mode && s.info ? window.G6StudioWire.buildName(s.mode.boardId, s.info) : null;}})()")
            planned = rep.check(named == args.expect_build, 'the controller runs the build this pass was planned for (%s), by its board id and feature bits' % args.expect_build, named) and planned
            rep.check(bool(build_line) and args.expect_build in build_line[-1] and args.expect_build in (await title('#stBoard') or ''),
                      'the page names the build %s (log and the board\'s tooltip)' % args.expect_build, build_line or await title('#stBoard'))
        if not planned:
            raise RuntimeError('this is not the controller firmware the pass was planned for: nothing is shown on it')
        # The state the pass starts from must be known, from the controller itself: its mode
        # record, read now, says that no display is running. Without that record the pass
        # cannot know it, and it changes nothing (it ends here, having only read).
        if not rep.check(bool(st['mode']) and bool(g.get('modes')), 'the controller gives its mode record (what runs, which mode)', board):
            raise RuntimeError('this firmware has no mode record: the pass cannot know that the display is stopped, so it changes nothing')
        mode0 = st['mode']
        fl['allon_found'] = fl['allon_now'] = mode0.get('allOnRange')
        show_ok = bool(g.get('range'))
        if mode0.get('custom'):
            rep.check(False, 'the controller is in one of the two named modes', await text('#stMode'))
            raise RuntimeError('the controller is in a custom mode: this pass does not change it and shows nothing')
        if not rep.check(await running_is(False) is True, 'the display is stopped before the pass shows anything (the mode record, read now)', await text('#stMode')):
            raise RuntimeError('a display is running on the controller, or its mode record could not be read: the pass leaves it as it is')
        rep.check(guard.writes == 0 and not guard.refused, 'until here the page has only read from the controller (%d reads on the wire)' % guard.reads,
                  '%d requests that are not reads, held back: %s' % (guard.writes, guard.refused[:2]))
        # Outputs that are set already. A display drives a "frame start" output; with
        # Digital IO 1 / 2 cabled to 3 / 4, two outputs on one cable must not be there.
        io_pre = await dio_fresh()
        obs['io_found'] = io_pre
        rep.note('outputs as found', 'Digital IO 1 / 2 roles %s, Digital IO 3 / 4 %s, Analog Out %s mV' % (io_pre['roles'], io_pre['d34'], io_pre['ao']))
        # Decided on what the controller said on the wire (read by this script), not on
        # what the page made of it. A read that was due and did not come = not known.
        roles_wire, d34_wire = guard.outputs_seen()
        known = (roles_wire is not None or not io_pre['hasRoles']) and (d34_wire in ('inputs', 'outputs', 'none') or not io_pre['hasD34'])
        if not rep.check(known, 'the controller says which of its digital ports are outputs (its replies, read on the wire by the script)',
                         'roles of Digital IO 1 / 2: %s, direction of 3 / 4: %s' % (roles_wire, d34_wire)):
            raise RuntimeError('which digital ports are outputs is not known: the pass changes nothing on this controller')
        outs = [k + 1 for k, c in enumerate(roles_wire or ()) if c >= 2]
        if not rep.check(not (outs and d34_wire == 'outputs'), 'Digital IO 1 / 2 and Digital IO 3 / 4 are not both outputs (they may share a cable)',
                         'Digital IO %s and 3 / 4 are outputs' % outs):
            raise RuntimeError('outputs on both sides of the digital ports: the pass changes nothing on this controller')
        # A PWM on Digital IO 3 / 4 is kept going by a program that talks to this controller,
        # and every Stop ends it. A controller found with one is in use: the pass leaves it.
        # Whether this firmware has the PWM: the controller's own feature list as the script
        # read it on the wire (bit 9), not only the page's reading of it.
        pwm_wire_bit = None if guard.features is None else bool(guard.features >> 9 & 1)
        has_pwm = bool(g.get('pwm')) or bool(pwm_wire_bit)
        if pwm_wire_bit is not None:
            rep.check(pwm_wire_bit == bool(g.get('pwm')), 'the page and the controller\'s feature list (read on the wire by the script) agree on the PWM of Digital IO 3 / 4',
                      'page: %s, wire: %s' % (bool(g.get('pwm')), pwm_wire_bit))
        if has_pwm:
            pw = await pwm_wire()
            if not rep.check(pw is not None, 'the controller says what the PWM of Digital IO 3 / 4 does (its record, read on the wire by the script)', guard.pwm_seen and guard.pwm_seen[1]):
                raise RuntimeError('what the PWM of Digital IO 3 / 4 does is not known: the pass changes nothing on this controller')
            if not rep.check(not (pw['duty3'] or pw['duty4']), 'no PWM runs on Digital IO 3 / 4',
                             'Digital IO 3 at %.1f %%, 4 at %.1f %%' % (pw['duty3'] / 10, pw['duty4'] / 10)):
                raise RuntimeError('a PWM runs on Digital IO 3 / 4: the Stop of this pass would end it, so the pass leaves the controller as it is')
        gate = await p.js("(()=>{const r=window.G6Studio.session.bootGateResult; return r ? r.outcome : null;})()")
        if not rep.check(gate != 'display_active', 'no display was running when the page connected (the session\'s start-up check)', gate):
            raise RuntimeError('a display was running at Connect: the pass leaves the controller as it is')
        # From here the pass changes things on the controller. The guard on the wire lets
        # changes through only from this moment, and the pass ends with the script's Stop.
        # The guard arms only on a mode record it read on the wire itself, just now.
        await mode_rec()
        why_not = guard.arm(displays=show_ok)
        if not rep.check(why_not is None, 'the script itself has read on the wire that no display is running, and has seen none run since Connect', why_not):
            raise RuntimeError('the pass is not armed: it changes nothing on this controller')
        trace.line('--', 'the pass is armed: the display is stopped, changes go through from here, and the pass ends with the script\'s Stop')
        if mode0.get('selected') != 0:
            # Found in 2P imaging: the light checks need Standard. It is set again at the end.
            fl['mode_touched'] = True
            await set_value('#modeSel', 0)
            await asyncio.sleep(1.5)
            now = await mode_rec()
            if not rep.check(bool(now) and now['selected'] == 0, 'found in 2P imaging: Standard is set for the light checks (2P imaging is set again at the end)', await text('#stMode')):
                raise RuntimeError('Standard mode could not be set: nothing is shown')
        rep.check('panel' in (await text('#stPanels') or ''), 'the panel count is shown', await text('#stPanels'))
        rep.note('panels', await text('#stPanels'))
        # Rows the controller drives in which no panel answers (the bench: 4 driven, 2 fitted).
        drive_rows = (st['rows'] or {}).get('rows') or fw.get('rows') or 0
        cols = (st['rows'] or {}).get('cols') or fw.get('cols') or 0
        present = set((st['inv'] or {}).get('present') or [])
        empty_rows = []
        if st['inv'] and st['inv']['count'] == drive_rows * cols and present:
            empty_rows = [r + 1 for r in range(drive_rows) if not any((r * cols + c + 1) in present for c in range(cols))]
        obs['rows'] = {'driven': drive_rows, 'cols': cols, 'present': len(present), 'empty_rows': empty_rows}
        if empty_rows:
            tip = await title('#stPanels') or ''
            rep.check('No panel answers in row' in tip and 'drives %d rows' % drive_rows in tip,
                      'the page says that no panel answers in row %s of the %d the controller drives' % (', '.join(map(str, empty_rows)), drive_rows), tip)
            rep.note('positions without a panel', '%d of %d: not a fault of this pass' % (drive_rows * cols - len(present), drive_rows * cols))
        rep.note('mode', await text('#stMode'))
        rep.note('supply', '%s (%s)' % (await text('#stPower'), (await title('#stPower') or '').replace('\n', ' · ')))
        rep.note('controller load', await text('#stLoad'))
        rep.note('frame timing', await text('#stTiming'))
        rep.note('card', '%d patterns: %s' % (len(st['patterns']), ', '.join(x['name'] for x in st['patterns'][:12])))
        a0 = await alive()
        obs['alive_start'] = a0
        if a0['uptimeMs'] is not None:
            rep.note('controller uptime at connect', '%.0f s, reset cause 0x%X, power-good drops %s' % (a0['uptimeMs'] / 1000, a0['resetCause'] or 0, a0['drops']))
            if a0['uptimeMs'] < 15000:
                # With empty panel positions the replies of the first 12 s are slow.
                rep.note('waiting', 'the controller started %.0f s ago: the pass waits until 15 s' % (a0['uptimeMs'] / 1000))
                await asyncio.sleep(15 - a0['uptimeMs'] / 1000)
        r0 = await replies()
        obs['replies_start'] = r0
        i0 = await supply(2.0, 1.0)
        obs['supply_stopped'] = i0
        if i0:
            rep.note('supply current, display stopped', '%s (median of %d readings of the page; status record %s mA)' % (ma(i0), i0['n'], i0['record']))
            rep.check(i0['from_samples'] == i0['n'] or not g.get('modes'), 'the page shows the mean of the 1 ms samples, not one reading', i0)
            if i0['record'] is not None:
                rep.check(abs(i0['ma'] - i0['record']) <= 100, 'the page\'s supply current agrees with the controller\'s own filtered reading (within 100 mA)',
                          '%s against %s mA' % (ma(i0), i0['record']))
        else:
            rep.skip('supply current checks', 'this board or firmware does not report its supply (feature 16)')
        await shot('hw-01-connected.jpg')

        def lit_check(now, what, least):
            """The supply current is at least `least` mA above the stopped level."""
            if not i0:
                return  # said once, at Connect: this board does not report its supply
            if not now:
                rep.skip(what + ': the supply current rises', 'the supply current could not be read at this step')
                return
            rep.check(now['ma'] - i0['ma'] >= least, '%s: the supply current rises by at least %d mA' % (what, least),
                      '%s against %s stopped' % (ma(now), ma(i0)))
            rep.note(what + ', supply current', '%s: %+.0f mA from stopped' % (ma(now), now['ma'] - i0['ma']))

        # ───────────── display ─────────────
        rep.head('Mode, range, all on, test frame (rows 7 to 10)')
        NO_SHOW = 'this firmware has no brightness range (feature bit 14) or no mode record: without a range this pass shows nothing'

        async def set_range(r):
            """The Range control of the page. Every display after it uses this range."""
            if not args.range <= r <= RANGE_MAX:
                raise RuntimeError('range %s is outside what this pass may show (%d to %d)' % (r, args.range, RANGE_MAX))
            await set_value('#rangeSel', r)
            got = await p.js(f'{ST}.range')
            if got != r:
                rep.check(False, 'the Range control is at %d' % r, got)
                raise RuntimeError('the Range control did not take range %d: nothing more is shown' % r)

        if show_ok:
            await set_range(args.range)
            rep.check(True, 'the Range control is at %d (1/%d of full light)' % (args.range, 2 ** args.range))
        else:
            rep.skip('every display of this pass', NO_SHOW)

        async def all_on(what, rng=None):
            rng = args.range if rng is None else rng
            if not show_ok:
                rep.skip(what, NO_SHOW)
                return None
            if await p.js(f'{ST}.range') != rng:
                await set_range(rng)
            n0 = await log_len()
            if not await act('#btnAllOn', what):
                return None
            await asyncio.sleep(0.6)
            since = await log_since(n0)
            rep.check(not refused(since), what + ' is accepted', since)
            if not rep.check('[02 FF %02X]' % rng in since.upper(), what + ' names range %d on the wire' % rng, since):
                raise RuntimeError('All on did not name the range of this pass on the wire: the pass ends here, with Stop')
            fl['allon_now'] = rng
            await running_says(True, what + ': the controller reports the display as running')
            m = await mode_rec()
            if m:
                fl['allon_now'] = m['allOnRange']  # what the controller remembers, not what the pass meant
            return await supply(1.0, 0.9) or {}

        async def all_off(what):
            n0 = await log_len()
            if not await act('#btnAllOff', what):
                raise RuntimeError('All off is not available on the page: the pass ends here, with Stop')
            await asyncio.sleep(0.6)
            ok = rep.check(not refused(await log_since(n0)), what + ' is accepted', await log_since(n0))
            ok = rep.check(await running_is(False) is True, what + ': the controller reports the display as stopped (its mode record, read now)') and ok
            if not ok:
                raise RuntimeError('All off was not carried out: the pass ends here, with Stop')
            return await supply(1.0, 0.9) or {}

        # mA of the LEDs alone with all on at the range of the pass, and mA a running display
        # adds with every LED dark. Both come from three ranges: one range dimmer halves the
        # light and leaves the rest as it is.
        light = None
        run_base = 0.0

        def dark_limit():
            return max(run_base, 0.0) + 0.15 * light + 20

        on = await all_on('All on')
        if on is not None:
            lit_check(on or None, 'All on at range %d' % args.range, args.min_lit_ma)
            obs['supply_all_on'] = on
            await shot('hw-02-all-on.jpg')
            steps = [on]
            for r in (args.range + 1, args.range + 2):
                if r > 6 or not (i0 and on):
                    break
                cur = await all_on('All on at range %d' % r, r)
                if not cur:
                    break
                steps.append(cur)
                rep.note('All on at range %d, supply current' % r, '%s: %+.0f mA from stopped' % (ma(cur), cur['ma'] - i0['ma']))
            if len(steps) >= 2:
                half = steps[0]['ma'] - steps[1]['ma']
                rise = on['ma'] - i0['ma']
                if rep.check(half >= 0.1 * rise, 'one range dimmer: the supply current falls', '%+.0f mA of a rise of %.0f mA' % (-half, rise)):
                    light = 2 * half
                    run_base = rise - light
                    rep.note('light and the rest', 'the LEDs draw %.0f mA with all on at range %d; a running display adds %.0f mA with every LED dark' % (light, args.range, run_base))
                if len(steps) == 3:
                    quarter = steps[1]['ma'] - steps[2]['ma']
                    ratio = half / quarter if quarter > 0 else 0
                    rep.check(1.5 <= ratio <= 2.7, 'each range step halves the light (ranges %d, %d, %d by the supply current)' % (args.range, args.range + 1, args.range + 2),
                              'the steps are %.0f and %.0f mA: a ratio of %.2f' % (half, quarter, ratio))
                obs['light'] = {'ranges': [args.range + k for k in range(len(steps))], 'ma': [x['ma'] for x in steps], 'led_ma': light, 'running_ma': run_base}
            if i0 and on and len(steps) < 3:
                rep.skip('each range step halves the light (three ranges by the supply current)', 'only %d range(s) could be measured from range %d' % (len(steps), args.range))
        off = await all_off('All off')
        if on is not None and show_ok:
            # Only now, with the display stopped: the page sends all on again when its Range
            # control changes while all on is shown.
            await set_range(args.range)
        if i0 and on is not None and not (off and on):
            rep.skip('All off: the supply current is back near the stopped level', 'the supply current could not be read at this step')
        if off and on and i0:
            obs['supply_all_off'] = off
            if light:
                rep.check(off['ma'] - i0['ma'] <= args.dark_ma, 'All off: the supply current is back at the stopped level (no more than %d mA above it)' % args.dark_ma,
                          '%s after %s, stopped %s' % (ma(off), ma(on), ma(i0)))
            else:
                rep.check(on['ma'] - off['ma'] >= 0.3 * (on['ma'] - i0['ma']), 'All off: the supply current falls',
                          '%s after %s' % (ma(off), ma(on)))
            rep.note('All off, supply current', '%s: %+.0f mA from stopped' % (ma(off), off['ma'] - i0['ma']))

        before = 0  # Standard: found so, or set above
        other = 1
        n0 = await log_len()
        fl['mode_touched'] = True  # the end reads the mode from the controller and sets it back
        if await set_value('#modeSel', other):
            await asyncio.sleep(1.5)
            now = await p.js(f'{ST}.mode && {ST}.mode.selected')
            rep.check(now == other, 'a mode change is read back from the controller', await text('#stMode'))
            # 2P imaging lights the panels only on a trigger. With no trigger on
            # Digital IO 2, all on stays dark: the mode reached the panels.
            if args.no_trigger and not (now == 1 and before == 0 and on and i0):
                rep.skip('2P imaging without a trigger: the panels stay dark', '2P imaging was not set from Standard, or the supply current is not known')
            if now == 1 and before == 0 and on and i0 and args.no_trigger:
                dark = await all_on('All on in 2P imaging, no trigger')
                if not dark:
                    rep.skip('2P imaging without a trigger: the panels stay dark', 'the supply current could not be read at this step')
                if dark and light:
                    rep.check(dark['ma'] - i0['ma'] <= dark_limit(),
                              '2P imaging without a trigger: the panels stay dark (no more than %.0f mA above the stopped level)' % dark_limit(),
                              '%s against %s in Standard, stopped %s' % (ma(dark), ma(on), ma(i0)))
                elif dark:
                    rep.check(on['ma'] - dark['ma'] >= 0.4 * (on['ma'] - i0['ma']),
                              '2P imaging without a trigger: the panels stay dark (by the supply current)',
                              '%s against %s in Standard' % (ma(dark), ma(on)))
                    rep.note('All on in 2P imaging without a trigger, supply current', '%s: %+.0f mA from stopped' % (ma(dark), dark['ma'] - i0['ma']))
                await all_off('All off in 2P imaging')
            await set_value('#modeSel', before)
            await asyncio.sleep(1.5)
            now = await p.js(f'{ST}.mode && {ST}.mode.selected')
            rep.check(now == before, 'and the first mode is restored', await text('#stMode'))
            obs['mode_log'] = await log_since(n0)
        else:
            rep.skip('mode change', (await usable('#modeSel'))['why'])

        frames = {}
        if not show_ok:
            rep.skip('test frames', NO_SHOW)
        for key in ('numbers', 'checker', 'gray') if show_ok else ():
            n0 = await log_len()
            if not await set_value('#testSel', key):
                rep.skip('test frame ' + key, (await usable('#testSel'))['why'])
                continue
            if await act('#btnShowFrame', 'test frame ' + key):
                await asyncio.sleep(0.6)
                since = await log_since(n0)
                rep.check('Test frame' in since and not refused(since), 'test frame "%s" is accepted by the controller' % key, since)
                share = await p.js("(()=>{const g=window.G6StudioCore.testFrame(%s, {rows:%d, cols:%d}); let s=0; for(const v of g) s+=v; return s/(g.length*15);})()"
                                   % (json.dumps(key), drive_rows or 2, cols or 10))
                cur = await supply(1.0, 0.9)
                frames[key] = {'share': share, 'supply': cur}
                if cur and i0:
                    rep.note('test frame "%s"' % key, '%.0f %% of full light in the frame, supply %s: %+.0f mA from stopped' % (100 * share, ma(cur), cur['ma'] - i0['ma']))
        obs['test_frames'] = frames
        seen = [k for k in frames if frames[k]['supply']]
        if len(seen) >= 2 and on and off and i0:
            hi = max(seen, key=lambda k: frames[k]['share'])
            lo = min(seen, key=lambda k: frames[k]['share'])
            gap = frames[hi]['share'] - frames[lo]['share']
            swing = light if light else on['ma'] - off['ma']
            if gap < 0.15 or swing < 40:
                rep.skip('test frames told apart by the supply current', 'the frames differ by %.0f %% of full light and all on adds %.0f mA: too little to tell' % (100 * gap, swing))
            else:
                need = 0.25 * gap * swing
                diff = frames[hi]['supply']['ma'] - frames[lo]['supply']['ma']
                rep.check(diff >= need, 'the frame with more light ("%s") draws more current than "%s" (at least %.0f mA more)' % (hi, lo, need), '%+.0f mA' % diff)
        elif show_ok and i0:
            rep.skip('test frames told apart by the supply current', 'fewer than two test frames were shown and measured')
        await all_off('All off after the test frames')

        # ───────────── patterns ─────────────
        rep.head('Patterns on the card (rows 11, 12)')
        pats = st['patterns']
        play_ok = False
        pick = None
        if pats and args.pattern:
            pick = pats[min(args.pattern, len(pats)) - 1]
        elif pats:
            # A pattern a protocol can name (its name without the X001_ prefix is unique on the
            # card), built for the rows and columns the controller drives, small enough for a
            # preview. One with more than one frame is taken first.
            import re
            logical = lambda nm: re.sub(r'^X\d{3}_', '', nm)  # noqa: E731
            names = [logical(x['name']) for x in pats]
            fitting = []
            for cand in ([x for x in pats if names.count(logical(x['name'])) == 1] + pats[:1])[:12]:  # at most 12 files are asked
                await set_value('#patList', cand['index'])
                await wait_for(p, f"(()=>{{const q={ST}.patterns.find(x=>x.index==={cand['index']}); return q && q.info && !document.getElementById('patInfo').textContent.includes('Reading');}})()", 30, 0.2)
                ci = await p.js(f"(()=>{{const q={ST}.patterns.find(x=>x.index==={cand['index']}); return q && q.info ? {{rows:q.info.rows, cols:q.info.cols, frames:q.info.frameCount, text: document.getElementById('patInfo').textContent}} : null;}})()")
                fits = ci and ci['rows'] == drive_rows and ci['cols'] == cols and 'No preview' not in ci['text']
                rep.note('card pattern %d %s' % (cand['index'], cand['name']), (ci or {}).get('text', 'no reply') + ('' if fits else '  (not used)'))
                if fits:
                    fitting.append((cand, ci.get('frames') or 1))
                    if (ci.get('frames') or 1) > 1:
                        break
            many = [c for c, n in fitting if n > 1]
            pick = (many or [c for c, _ in fitting] or pats)[0]
        if not pick:
            rep.skip('pattern preview and play', 'the card lists no pattern')
        else:
            t0 = time.monotonic()
            await set_value('#patList', pick['index'])
            got = await wait_for(p, f"({ST}.pat && {ST}.pat.frames && {ST}.pat.frames.length > 0) || document.getElementById('patInfo').textContent.includes('No preview')", 60, 0.25)
            dt = time.monotonic() - t0
            info = await text('#patInfo')
            has_preview = bool(await p.js(f'!!({ST}.pat && {ST}.pat.frames && {ST}.pat.frames.length)'))
            if rep.check(bool(got) and (has_preview or 'larger than 1 MiB' in (info or '')), 'the pattern "%s" is read through the session (%.1f s)' % (pick['name'], dt), info or await log_tail()):
                rep.note('pattern', info)
                if has_preview:
                    pat = await p.js(f'({{frames: {ST}.pat.frames.length, rows: {ST}.pat.pixelRows || null, cols: {ST}.pat.pixelCols || null}})')
                    obs['pattern'] = {'name': pick['name'], 'index': pick['index'], **pat, 'read_s': round(dt, 2)}
                    rep.note('pattern file read in blocks (0x8C)', await p.js('Promise.resolve(window.G6Studio.session.usesBlockReads()).then(String)'))
                    lit = await p.js("(()=>{const c=document.getElementById('patCanvas'); const d=c.getContext('2d').getImageData(0,0,c.width,c.height).data; let n=0; for(let i=0;i<d.length;i+=4) if(d[i]+d[i+1]+d[i+2]>0) n++; return n;})()")
                    rep.check(lit and lit > 0, 'the preview draws lit pixels', lit)
                else:
                    rep.note('no preview', 'the page does not read a file above 1 MiB')
                # Power limit of a bench supply: on firmware without ranges the byte stored in
                # the file reaches the panels, and range panel firmware reads 0 as full power.
                pw = await p.js("""(()=>{const s=window.G6Studio.st; const q=s.patterns.find(x=>x.index===%d); const info=q&&q.info;
                    if(!info) return null; if(!s.pat) return {stored: info.dutyCycle, lit: 1};
                    let top=1, worst=0;
                    for(const fr of s.pat.frames) for(let i=0;i<fr.length;i++) if(fr[i]>top) top=fr[i];
                    for(const fr of s.pat.frames){let sum=0; for(let i=0;i<fr.length;i++) sum+=fr[i]; worst=Math.max(worst,sum/(fr.length*top));}
                    return {stored: info.dutyCycle, lit: worst};})()""" % pick['index'])
                byte = args.range if show_ok else None
                scale = 0.0 if byte is None else 0.5 ** byte
                power = None if not (pw and show_ok) else pw['lit'] * scale
                obs['pattern_power'] = {'byte': byte, 'lit_fraction': pw and pw['lit'], 'power_fraction': power}
                rep.note('light of this pattern', 'last byte %s, brightest frame is %.0f %% of all LEDs at their brightest: %.1f %% of full arena power'
                         % (byte, 100 * (pw or {'lit': 0})['lit'], 100 * (power or 0)))
                play_ok = power is not None and power <= args.max_power
                await set_value('#patRate', 20, 'input')
                n0 = await log_len()
                if not show_ok:
                    rep.skip('Play, hold and the protocol run', NO_SHOW)
                elif not play_ok:
                    rep.skip('Play, hold and the protocol run', 'above the power limit of this pass (--max-power %.2f)' % args.max_power)
                elif await act('#btnPlay', 'Play'):
                    await asyncio.sleep(1.5)
                    since = await log_since(n0)
                    rep.check(not refused(since), 'Play is accepted', since)
                    await running_says(True, 'the controller reports the display as running while the pattern plays')
                    m1 = await met()
                    cur = await supply(1.5, 0.2)
                    m2 = await met()
                    lit_check(cur, 'the pattern plays', args.min_display_ma)
                    if m1 and m2 and m2['at'] > m1['at']:
                        hz = await p.js(f'{ST}.mode ? {ST}.mode.refreshHz : 0') or 0
                        rate = 1000.0 * (m2['frames'] - m1['frames']) / (m2['at'] - m1['at'])
                        obs['frames_per_s'] = rate
                        rep.check(hz > 0 and 0.97 * hz <= rate <= 1.03 * hz, 'the controller\'s frame counter runs at its refresh rate (%d a second, within 3 %%)' % hz, '%.1f a second' % rate)
                        rep.note('frames a second while the pattern plays', '%.1f (the controller\'s counter over %.1f s)' % (rate, (m2['at'] - m1['at']) / 1000))
                        rep.check(m2['late'] == 0 and m2['skipped'] == 0 and not m2['lost'], 'no late or skipped frame since the pattern started (the controller\'s counters)', m2)
                    else:
                        rep.skip('the controller\'s frame counter runs at its refresh rate', 'the frame counters could not be read while the pattern played')
                    rep.note('frame timing while playing', await text('#stTiming'))
                    await shot('hw-03-pattern.jpg')
                n0 = await log_len()
                if play_ok and await act('#btnShowOne', 'Show one frame'):
                    import re
                    await asyncio.sleep(0.9)
                    held = nxt = None
                    if await act('#btnFrameNext', 'one frame forward'):
                        await asyncio.sleep(0.9)
                        held = await text('#patFrameNote')
                    if held and await act('#btnFrameNext', 'one more frame forward'):
                        await asyncio.sleep(0.9)
                        nxt = await text('#patFrameNote')
                    if held and nxt:
                        rep.note('held frame, as the page reads it back', '%s, then %s' % (held, nxt))
                        pat_re = r'^(\d+) · arena: frame (\d+) of (\d+)'
                        ma_, mb = re.search(pat_re, held or ''), re.search(pat_re, nxt or '')
                        if ma_ and mb:
                            n = int(mb.group(3))
                            asked = ma_.group(1) == ma_.group(2) and mb.group(1) == mb.group(2)
                            if n > 1:
                                rep.check(asked and (int(ma_.group(2)) + 1 - int(mb.group(2))) % n == 0,
                                          'one frame forward: the frame position the controller reports is the one asked for, and moves by one', '%s, then %s' % (held, nxt))
                            else:
                                rep.check(asked, 'a pattern of one frame: the frame position the controller reports is the one asked for', '%s, then %s' % (held, nxt))
                        elif 'sent from the browser' in (held + nxt):
                            rep.note('frame position', 'the browser sends this pattern itself (more rows than the controller plays): the controller has no position to report')
                        elif (obs.get('pattern') or {}).get('frames', 1) > 1:
                            rep.check(False, 'the page reads the frame position back from the controller', '%s, then %s' % (held, nxt))
                    else:
                        rep.skip('one frame forward: the frame position the controller reports', 'the held frame could not be stepped, or its position was not shown')
                    since = await log_since(n0)
                    rep.check(not refused(since), 'holding and stepping a frame is accepted', since)
                await all_off('All off after the pattern')

        # ───────────── panel replies while the displays ran ─────────────
        rep.head('Panel replies during the displays (row 19)')
        r1 = await replies()
        obs['replies_after_displays'] = r1
        if not (r0 and r1):
            rep.skip('panel reply counts', 'this firmware does not check panel replies (feature 3), or the counts could not be read')
        elif not r1['on']:
            rep.skip('panel reply counts', 'the reply check is switched off on this controller')
        elif not present:
            rep.skip('panel reply counts', 'the controller gave no panel list: which positions hold a panel is not known')
        else:
            rose = [(i + 1, r1['bad'][i] - r0['bad'][i]) for i in range(min(len(r0['bad']), len(r1['bad']))) if r1['bad'][i] != r0['bad'][i]]
            from_present = [(pn, d) for pn, d in rose if pn in present]
            from_empty = [(pn, d) for pn, d in rose if pn not in present]
            rep.check(r1['checked'] > r0['checked'], 'the controller checked panel replies while the displays ran', '%d replies checked' % (r1['checked'] - r0['checked']))
            rep.check(len(r0['bad']) == len(r1['bad']) and len(r1['bad']) >= max(present), 'the reply counts cover every panel that is present',
                      '%d and %d counts for panels up to %d' % (len(r0['bad']), len(r1['bad']), max(present)))
            full = [i + 1 for i in range(len(r1['bad'])) if (i + 1) in present and r1['bad'][i] >= 65535]
            rep.check(not full, 'no reply count of a present panel is at its limit (65535), where a new bad reply cannot be seen', full)
            rep.check(not from_present, 'no bad reply from a panel that is present (%d panels, %d replies matched)' % (len(present), r1['match'] - r0['match']),
                      ', '.join('panel %d: %+d' % x for x in from_present))
            gone = (r1.get('absent') or 0) - (r0.get('absent') or 0)
            if gone:
                rep.note('positions without a panel', '%d replies that the controller did not expect, because its panel list has the position as empty (its "absent" count): not bad replies' % gone)
            if from_empty:
                rep.note('bad replies counted on positions without a panel', '%d on %d positions (%d to %d)' % (sum(d for _, d in from_empty), len(from_empty), from_empty[0][0], from_empty[-1][0]))

        # ───────────── inputs ─────────────
        rep.head('Inputs: Analog In, supply, Qwiic (rows 4, 17, 18)')
        await asyncio.sleep(args.listen)
        rep.note('Analog In 1', await text('#ai1Val'))
        rep.note('Analog In 2', await text('#ai2Val'))
        rep.note('supply current', await text('#supVal'))
        note = await text('#aiNote')
        rep.note('Analog In note', note)
        if g.get('modes'):
            rep.check('1000 samples a second' in note, 'the 1 kHz record is in use', note)
            rep.check('lost' not in note, 'no samples lost since connect (%.0f s)' % (time.monotonic() - t_conn), note)
        n0 = await log_len()
        if not (args.qwiic or args.expect_qwiic):
            rep.skip('Qwiic scan', 'not asked for (--qwiic or --expect-qwiic NAME)', optional=True)
        elif await act('#btnQwScan', 'Qwiic scan'):
            await asyncio.sleep(3.0)
            since = await log_since(n0)
            rep.check('failed' not in since.lower(), 'the Qwiic scan is answered', since)
            rep.note('Qwiic', '%s %s' % (await text('#qwNote'), ' / '.join(ln for ln in since.split('\n') if 'Qwiic:' in ln)))
            listed = await text('#qwList')
            rep.note('Qwiic sensors listed', listed)
            if args.expect_qwiic:
                # Not the text: the entry of the scan. A sensor is named by its address
                # alone when it did not identify itself, and that is not "found".
                found_qw = await p.js("window.G6Studio.st.qw.map(e=>({kind:e.item.kind||'', label:e.K?e.K.label:'', addr:e.item.dev.addr, identified:!!(e.item.ident&&e.item.ident.ok), live:!!e.live, read:!!e.reading, error:e.error||''}))")
                obs['qwiic'] = found_qw
                want = args.expect_qwiic.lower()
                hit = [x for x in (found_qw or []) if want in (x['kind'] + ' ' + x['label']).lower()]
                rep.check(any(x['identified'] and x['live'] and x['read'] and not x['error'] for x in hit),
                          'the Qwiic sensor %s answers, identifies itself and gives a reading' % args.expect_qwiic, hit or found_qw)
        elif args.expect_qwiic:
            rep.check(False, 'the Qwiic sensor %s is found' % args.expect_qwiic, 'the Qwiic scan is not available on this controller')
        await shot('hw-04-inputs.jpg')

        # ───────────── outputs (opt-in) ─────────────
        rep.head('Outputs on the BNCs (rows 13 to 16)')
        import re

        async def ao_set(mv):
            await set_value('#aoMv', mv, 'input')
            if not await act('#btnAoSet', 'Analog Out %d mV' % mv):
                return None
            await asyncio.sleep(0.5)
            got = re.search(r'(-?\d+) mV', await text('#aoNow') or '')
            return int(got.group(1)) if got else None

        if args.ao or args.tee:
            ao_before = await text('#aoNow')
            m = re.search(r'(-?\d+) mV', ao_before or '')
            if args.tee:
                # Analog Out is on a tee to Analog In 1 and 2. The inputs may be uncalibrated,
                # so the check is a straight line, not a fixed level.
                levels = [500, 1500, 2500, 3500, 4500]
                xs, y1, y2, back = [], [], [], []
                for mv in levels:
                    got = await ao_set(mv)
                    if got is None:
                        break
                    v = await inputs(0.8, 0.5)
                    if not v:
                        break
                    xs.append(mv)
                    back.append(got)
                    y1.append(v[0])
                    y2.append(v[1])
                    rep.note('Analog Out %d mV' % mv, 'read back %d mV · Analog In 1 %.0f mV · Analog In 2 %.0f mV' % (got, v[0], v[1]))
                obs['tee'] = {'out': xs, 'read_back': back, 'ai1': y1, 'ai2': y2}
                if rep.check(len(xs) == len(levels), 'Analog Out is set to %d levels and both inputs are read' % len(levels), await log_tail()):
                    rep.check(all(abs(a - b) <= 5 for a, b in zip(xs, back)), 'each Analog Out level is read back from the controller (within 5 mV)', back)
                    for name, ys in (('Analog In 1', y1), ('Analog In 2', y2)):
                        a, b, res = fit_line(xs, ys)
                        rep.check(0.85 <= b <= 1.2 and res <= args.tee_mv, '%s follows Analog Out on a straight line (largest deviation %.0f mV, limit %d)' % (name, res, args.tee_mv),
                                  'gain %.3f, offset %.0f mV' % (b, a))
                        rep.note(name + ' against Analog Out', 'gain %.3f, offset %+.0f mV, largest deviation %.0f mV (the page says: %s)' % (b, a, res, 'not calibrated' if 'not calibrated' in (await text('#aiNote') or '') else 'calibrated'))
                    worst = max(abs(a - b) for a, b in zip(y1, y2))
                    rep.check(worst <= args.tee_mv, 'Analog In 1 and 2 read the same level (within %d mV)' % args.tee_mv, '%.0f mV apart at most' % worst)
            else:
                got = await ao_set(args.ao)
                # the controller reports the level its 12-bit converter holds: a few mV off is right
                rep.check(got is not None and abs(got - args.ao) <= 5, 'Analog Out %d mV is read back (within 5 mV)' % args.ao, await text('#aoNow'))
                await asyncio.sleep(1.2)
                rep.note('Analog In 1 / 2 with Analog Out at %d mV' % args.ao, '%s / %s' % (await text('#ai1Val'), await text('#ai2Val')))
            rep.note('Analog Out before', ao_before)
            if m:
                got = await ao_set(int(m.group(1)))
                rep.check(got is not None and abs(got - int(m.group(1))) <= 5, 'Analog Out is set to %s mV again, as before this check' % m.group(1), await text('#aoNow'))
        else:
            rep.skip('Analog Out', 'not asked for (--ao MV or --tee)', optional=True)

        async def role_back(n, role, sel_before):
            """Digital IO n back to the role the pass found, checked by a read made now."""
            has = await p.js("[...document.getElementById('d%dRole').options].some(o => o.value === %s)" % (n, json.dumps(role)))
            await set_value(f'#d{n}Role', role if has else sel_before)
            await asyncio.sleep(0.6)
            now = await dio_fresh()
            if rep.check(bool(now['roles']) and now['roles'][n - 1] == role, f'Digital IO {n} has the role the pass found ("{role}")', now['roles']):
                fl['roles'].pop(n, None)  # nothing left for the script to put back
                if not role.startswith('out'):
                    guard.revoke_dio(n)

        async def put_back(coro, what):
            """A restore through the page, 8 s at most. When the pass is being ended (signal,
            time limit, a refused request) the page no longer reaches the controller: then
            the script puts the value back itself, after its Stop."""
            if flags.get('cleanup'):
                coro.close()
                return
            try:
                await asyncio.wait_for(coro, 8)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                rep.check(False, what, repr(e)[:200])

        # Digital IO 1 and 2 may be cabled to 3 and 4: two outputs on one cable must not
        # happen. A port is driven only on a read, made now, that says the other side is
        # an input (or that this board has no such ports).
        if args.dio:
            io0 = await dio_fresh()
            if io0['d34'] not in ('inputs', 'none'):
                rep.skip('Digital IO 1 and 2', 'Digital IO 3 and 4 are not known to be inputs (read now: %s): this pass does not drive 1 and 2 against them' % io0['d34'])
            elif not io0['roles']:
                rep.skip('Digital IO 1 and 2', 'their roles could not be read: the pass does not change them')
            else:
                for n in sorted(set(int(c) for c in args.dio if c in '12')):
                    found_role = io0['roles'][n - 1]
                    sel_before = await p.js(f"document.getElementById('d{n}Role').value")
                    # On the wire too: only from now may this port be an output. The guard
                    # grants it on the controller's own reply about 3 / 4, read just now.
                    at = await dio_fresh()
                    why = guard.grant_dio(n, d34_absent=(at['d34'] == 'none' and not at['hasD34']))
                    if why:
                        rep.skip(f'Digital IO {n}', why)
                        continue
                    fl['roles'][n] = io0['codes'][n - 1]  # before the first change: the end puts it back
                    try:
                        if not await set_value(f'#d{n}Role', 'out_programmable'):
                            rep.skip(f'Digital IO {n}', (await usable(f'#d{n}Role'))['why'])
                            continue
                        await asyncio.sleep(0.5)
                        n0 = await log_len()
                        if await act(f'#btnD{n}High', f'Digital IO {n} HIGH'):
                            await asyncio.sleep(1.6 if args.dio_loop else 0.5)  # a status poll reads 3 and 4
                            hi, hi34 = await text(f'#d{n}Now'), await text('#d34Now')
                            await act(f'#btnD{n}Low', f'Digital IO {n} LOW')
                            await asyncio.sleep(1.6 if args.dio_loop else 0.5)
                            lo, lo34 = await text(f'#d{n}Now'), await text('#d34Now')
                            since = await log_since(n0)
                            rep.check(not refused(since), f'Digital IO {n}: Output, HIGH then LOW are accepted', since)
                            rep.note(f'Digital IO {n} read back', 'after HIGH: %s; after LOW: %s' % (hi, lo))
                            if args.dio_loop:
                                # Cabled Digital IO 1 to 3 and 2 to 4: the input shows what the output drives.
                                peer = n + 2
                                rep.check(('%d HIGH' % peer) in (hi34 or '') and ('%d LOW' % peer) in (lo34 or ''),
                                          f'Digital IO {peer} (input, cabled to {n}) follows: HIGH, then LOW', 'after HIGH: %s; after LOW: %s' % (hi34, lo34))
                    finally:
                        await put_back(role_back(n, found_role, sel_before), f'Digital IO {n} is put back to the role the pass found')
        else:
            rep.skip('Digital IO 1 and 2', 'not asked for (--dio 1, --dio 2 or --dio 12)', optional=True)
        if args.d34:
            io1 = await dio_fresh()
            pwm0 = await pwm_wire() if has_pwm else None  # the record as the script read it on the wire, just now
            roles = io1['roles']
            if not roles or any((not isinstance(r, str)) or r.startswith('out') or r.startswith('role') for r in roles):
                rep.skip('Digital IO 3 and 4', 'Digital IO 1 and 2 are not known to be inputs or off (read now: %s): this pass does not drive 3 and 4 against them' % (roles,))
            elif io1['d34'] not in ('inputs', 'outputs'):
                rep.skip('Digital IO 3 and 4', 'their direction could not be read, or this board has none (%s)' % io1['d34'])
            elif has_pwm and pwm0 is None:
                rep.skip('Digital IO 3 and 4', 'their PWM record could not be read on the wire: what the ports do now is not known, so the pass does not drive them')
            elif pwm0 and (pwm0['duty3'] or pwm0['duty4']):
                rep.skip('Digital IO 3 and 4', 'a PWM runs on them (Digital IO 3 at %.1f %%, 4 at %.1f %%), started since the pass began: this pass does not drive the ports'
                         % (pwm0['duty3'] / 10, pwm0['duty4'] / 10))
            else:
                found34 = io1['d34']
                fl['d34'] = (io1['d34Code'], io1['edges'])  # before the first change: the end puts it back
                await dio_fresh()  # the guard grants on the controller's own reply about 1 / 2, read just now
                why34 = guard.grant_d34()  # on the wire too: only from now may 3 / 4 be outputs
                await p.js('window.confirm = () => true; true')  # the page asks before it makes them outputs
                try:
                    if why34:
                        rep.skip('Digital IO 3 and 4', why34)
                    elif await set_value('#d34Mode', 'outputs'):
                        await asyncio.sleep(0.6)
                        n0 = await log_len()
                        await act('#btnD3High', 'Digital IO 3 HIGH')
                        await asyncio.sleep(0.4)
                        await act('#btnD3Low', 'Digital IO 3 LOW')
                        if not (await usable('#btnPwmSet'))['ok']:
                            rep.skip('PWM', (await usable('#btnPwmSet'))['why'])
                        elif pwm0 is None:
                            # The test changes the period both ports share, and it could not be put back.
                            rep.skip('PWM', 'the PWM record could not be read before the test: the period it changes could not be put back')
                        else:
                            fl['pwm'] = pwm0['period']  # before the first change: the end reads it again
                            # A frequency that is not the one found, so the period does change.
                            hz = 500 if pwm0['period'] != 2000 else 1000
                            await set_value('#pwmHz', hz, 'input')
                            # What the controller must report, worked out here and not by the page:
                            # the duty in thousandths, the period in us.
                            form = await p.js("[Number(document.getElementById('pwmPort').value), Number(document.getElementById('pwmDuty').value)]")
                            want = {'port': int(form[0]), 'duty': int(round(form[1] * 10)), 'us': int(round(1e6 / hz))}
                            if await act('#btnPwmSet', 'PWM'):
                                await asyncio.sleep(0.6)
                                rep.note('PWM read back', await text('#pwmNow'))
                                pw = await pwm_fresh()
                                rep.check(bool(pw) and pw['period'] == want['us'] and pw['duty%d' % want['port']] == want['duty'],
                                          'PWM on Digital IO %d: the controller reports the duty and the period that were set (%.1f %%, %d us)' % (want['port'], want['duty'] / 10, want['us']), pw)
                        since = await log_since(n0)
                        rep.check(not refused(since), 'Digital IO 3 / 4 as outputs are accepted', since)
                    else:
                        rep.skip('Digital IO 3 and 4', (await usable('#d34Mode'))['why'])
                finally:
                    back = {'pwm': fl['pwm'] is None}

                    async def pwm_back():
                        # While 3 / 4 are still outputs (the controller takes no period otherwise):
                        # duty 0 on the port of the test and the period the pass found, in one request.
                        port = await p.js("Number(document.getElementById('pwmPort').value)")
                        await p.js(f"""(async()=>{{const W=window.ArenaWireG6;
                            try {{ await window.G6Studio.session.send(W.encodeSetDio34Pwm({int(port)}, 0, {int(pwm0['period'])}), {{silent:true, quiet:true}}); }} catch(_) {{}} return true;}})()""")
                        await asyncio.sleep(0.3)
                        now = await pwm_wire()  # as the script reads it on the wire, in a reply that comes now
                        back['pwm'] = rep.check(bool(now) and now['period'] == pwm0['period'] and not now['duty3'] and not now['duty4'],
                                                'PWM is off again, and its period is the one the pass found (%d us)' % pwm0['period'], now)
                    if not back['pwm']:
                        await put_back(pwm_back(), 'PWM is off again, and its period is the one the pass found')
                    if not back['pwm'] and not flags.get('cleanup'):
                        # Not: make the ports inputs now. As inputs the controller takes no period,
                        # and the script could not set it after its Stop either.
                        raise RuntimeError('the PWM period of Digital IO 3 / 4 could not be put back through the page: the pass ends here, '
                                           'and the script sets it after its Stop, while the ports are still outputs')
                    async def d34_back():
                        await p.js('window.confirm = () => false; true')
                        await set_value('#d34Mode', found34)
                        await asyncio.sleep(0.8)
                        now = await dio_fresh()
                        rep.check(now['d34'] == found34, 'Digital IO 3 / 4 have the direction the pass found ("%s")' % found34, now['d34'])
                        # The page sets edge recording off whenever it changes the direction.
                        if now['d34'] == 'inputs':
                            guard.revoke_d34()
                        if now['d34'] == found34 and now['edges'] == io1['edges']:
                            fl['d34'] = None
                        elif now['d34'] == found34:
                            rep.note('edge recording of Digital IO 3 / 4', 'the page set it off with the direction (found 0x%02X, now 0x%02X): the script sets it again after its Stop' % (io1['edges'], now['edges'] or 0))
                    await put_back(d34_back(), 'Digital IO 3 / 4 are put back to the direction the pass found')
        else:
            rep.skip('Digital IO 3 and 4, PWM', 'not asked for (--d34)', optional=True)

        # ───────────── Stop ─────────────
        rep.head('Stop (row 6)')
        n0, n_stop = await log_len(), guard.stop_ok
        await click('#btnStop')
        await asyncio.sleep(1.5)
        since = await log_since(n0)
        rep.check(guard.stop_ok > n_stop and not refused(since), 'STOP is acknowledged (a reply with status 0 and echo 0x30, read on the wire by the script)', since)
        rep.note('log after STOP', ' / '.join(since.strip().split('\n')[-4:]))
        await running_says(False, 'the controller reports the display as stopped after STOP')
        rep.note('Analog Out after STOP, as the controller reports it', await text('#aoNow'))
        dark = await supply(1.5, 1.5)
        if dark and i0:
            rep.check(abs(dark['ma'] - i0['ma']) <= args.dark_ma, 'after STOP the supply current is back at the stopped level (within %d mA)' % args.dark_ma,
                      '%s against %s before any display' % (ma(dark), ma(i0)))
        elif i0:
            rep.skip('after STOP the supply current is back at the stopped level', 'the supply current could not be read at this step')

        # ───────────── panels ─────────────
        rep.head('Panels (rows 19 to 21)')
        if await act('#btnReadPanels', 'Read panels'):
            t0 = time.monotonic()
            await asyncio.sleep(0.5)
            done = await wait_for(p, f'!{ST}.busy', 90, 0.25)
            rep.check(done, 'Read panels finishes (%.1f s)' % (time.monotonic() - t0), await text('#panelsNote'))
            rep.note('panels note', await text('#panelsNote'))
            rep.note('verdict', await text('#panelVerdict'))
            lines = await p.js("[...document.querySelectorAll('#panelLines > *')].map(e=>e.textContent.trim()).filter(Boolean)")
            for ln in (lines or [])[:12]:
                rep.note('line', ln)
            cells = await p.js("document.querySelectorAll('#panelGrid .pcell').length")
            absent = await p.js("document.querySelectorAll('#panelGrid .pcell.absent').length")
            rep.note('grid', '%s cells, %s marked absent' % (cells, absent))
            obs['panels'] = await p.js(f'JSON.parse(JSON.stringify({ST}.panels))')
            recs = obs['panels'] or []
            if present:
                rep.check(sorted(x['panel'] for x in recs if x.get('present')) == sorted(present), 'Read panels finds the same panels as the list at Connect (%d)' % len(present),
                          [x['panel'] for x in recs if x.get('present')])
            if g.get('identity'):
                got_id = [x['panel'] for x in recs if x.get('present') and x.get('identity') and x['identity'].get('scan')]
                rep.check(len(got_id) == sum(1 for x in recs if x.get('present')), 'every panel that is present gives its identity', '%d of %d' % (len(got_id), sum(1 for x in recs if x.get('present'))))
            temps = [x['tempC'] for x in recs if x.get('present') and x.get('tempC') is not None]
            if temps:
                rep.note('panel temperatures', '%d panels, %.1f to %.1f C' % (len(temps), min(temps), max(temps)))
                rep.check(all(5 <= t <= 70 for t in temps), 'the panel temperatures are plausible (5 to 70 C)', temps)
            if g.get('replyCheck'):
                rep.check(any('Panel replies:' in ln for ln in lines or []), 'the page shows a line for the panel reply counts', lines)
            if cells:
                await p.js("document.querySelector('#panelGrid .pcell:not(.absent)').click(); true")
                await asyncio.sleep(0.3)
                rep.note('one panel', await text('#panelDetail'))
            await shot('hw-05-panels.jpg')
            if args.windows:
                first = await p.js(f'(()=>{{const x={ST}.panels.find(q=>q && q.identity); return x ? x.panel : null;}})()')
                if first is None:
                    rep.skip('window-table test', 'no panel reported its identity')
                elif not (await usable('#btnWinApply'))['ok']:
                    # Before any table request: firmware without window tables does not know the read either.
                    rep.skip('window-table test', (await usable('#btnWinApply'))['why'])
                else:
                    # Read before the page changes anything. The table that counts is the one the
                    # script reads on the wire: on it the guard grants this ONE panel, and the
                    # end of the pass sets it again when the page did not.
                    n_t = guard.table_n
                    before = await win_fresh(first)
                    why_t = guard.grant_table(first, since=n_t)
                    try:
                        if why_t:
                            rep.skip('window-table test', why_t)
                        else:
                            found = guard.table_found
                            fl['win'] = (first, found[0], found[1])  # with the grant, before anything changes: the end reads it again
                            rep.check(bool(before) and (before['mode'], before['windows']) == found, 'the page reads the same table of panel %s as the script reads on the wire (%s ns)'
                                      % (first, ', '.join(map(str, found[1]))), before)
                            test = guard.table_test  # the one other table the guard lets through for this panel
                            done_ok = bytes([first, first, 1, 0])  # a table request's reply: this panel, one panel as requested
                            await set_value('#winPanels', str(first), 'input')
                            await set_value('#winMode', found[0])
                            for i, w in enumerate(test):
                                await set_value(f'#win{i}', w, 'input')
                            form = await p.js("[document.getElementById('winPanels').value.trim(), Number(document.getElementById('winMode').value)]"
                                              ".concat([0,1,2,3].map(i => Number(document.getElementById('win'+i).value)))")
                            if form != [str(first), found[0]] + test:
                                rep.skip('window-table test', 'the page did not take the panel and the table of the test (it has %s)' % (form,))
                            else:
                                n0 = await log_len()
                                n_set = guard.set_n
                                await click('#btnWinApply')
                                await asyncio.sleep(0.3)
                                ended = [await wait_for(p, f'!{ST}.busy', 30, 0.25)]
                                rep.note('Apply on panel %s' % first, await text('#winNote'))
                                rep.check(guard.set_n == n_set + 1 and guard.set_seen == done_ok, 'Apply: the controller\'s reply to the table request (read on the wire by the script) reports panel %s as set' % first,
                                          (guard.set_n - n_set, guard.set_seen.hex(' ') if guard.set_seen else None))
                                during = await table_wire(first)
                                rep.check(during == (found[0], test), 'Apply: panel %s reports the test table (%s ns)' % (first, ', '.join(map(str, test))), during)
                                ended.append(False)
                                n_set = guard.set_n
                                if await act('#btnWinRevert', 'window table: Revert'):
                                    await asyncio.sleep(0.3)
                                    ended[1] = await wait_for(p, f'!{ST}.busy', 30, 0.25)
                                rep.check(guard.set_n == n_set + 1 and guard.set_seen == done_ok, 'Revert: the controller\'s reply to the table request (read on the wire by the script) reports panel %s as set' % first,
                                          (guard.set_n - n_set, guard.set_seen.hex(' ') if guard.set_seen else None))
                                since = await log_since(n0)
                                rep.check(all(ended) and not refused(since) and 'failed' not in since.lower(), 'Apply and Revert on panel %s finish and are accepted' % first,
                                          ('' if all(ended) else 'NOT FINISHED in 30 s (Apply, Revert): %s. ' % ended) + since)
                                rep.note('after Revert', await text('#winNote'))
                                after = await table_wire(first)
                                if not rep.check(after == found, 'after Revert panel %s reports the table it had before (%s ns)' % (first, ', '.join(map(str, found[1]))), after):
                                    # Nothing more is shown with a table that is not the panel's own.
                                    raise RuntimeError('panel %s does not have its earlier window table after Revert: the pass ends here, and the script sets it after its Stop' % first)
                    finally:
                        guard.revoke_table()
            else:
                rep.skip('window-table test', 'not asked for (--windows)', optional=True)

        # ───────────── protocol run ─────────────
        rep.head('Protocol run (rows 22, 23)')
        if not pats or not play_ok:
            rep.skip('protocol run', 'the card lists no pattern' if not pats else 'the pattern was not played (see above)')
        else:
            a = bpat = pick  # both trials use the pattern whose light was checked
            base_name = re.sub(r'^X\d{3}_', '', a['name'])
            same = sum(1 for x in pats if re.sub(r'^X\d{3}_', '', x['name']) == base_name)
            # A name that several files on the card share cannot be used: the page refuses it.
            # Then the protocol names the card index (pattern_ID) and a name the card does not have.
            pname = a['name'].replace('.pat', '') if same == 1 else 'by_card_index_%d' % a['index']
            if same > 1:
                rep.note('protocol addresses the pattern by its card index', '%d files on the card are named %s' % (same, base_name))
            rng = ('\n        range: %d' % args.range) if g.get('range') else ''
            cond = lambda nm, q, rate: (  # noqa: E731
                '  - name: "%s"\n    commands:\n      - type: "controller"\n        command_name: "trialParams"\n'
                '        pattern: "%s"\n        pattern_ID: %d\n        duration: 2\n        mode: 2\n        frame_index: 0\n'
                '        frame_rate: %d\n        gain: 0%s\n      - type: "wait"\n        duration: 2\n'
                % (nm, pname, q['index'], rate, rng))
            proto = ('version: 3\nexperiment_info:\n  name: "G6 Studio hardware pass"\n  date_created: "2026-12-21"\n'
                     '  author: "g6_studio_hw.py"\nrig: "./configs/rigs/cshl_g6_2x10.yaml"\nexperiment:\n  - name: "block"\n'
                     '    trials: ["first", "second"]\n    repetitions: 1\nconditions:\n' + cond('first', a, 20) + cond('second', bpat, 10))
            with open(os.path.join(out, 'hw-protocol.yaml'), 'w') as f:
                f.write(proto)
            await p.js('window.G6Studio.openProtocol(%s, "hw-pass.yaml"); true' % json.dumps(proto))
            await asyncio.sleep(0.5)
            lines = await text('#protoLines')
            rep.note('protocol check', ' '.join((lines or '').split()))
            n0 = await log_len()
            if await act('#btnRun', 'Run'):
                ran = await wait_for(p, 'window.G6Studio.session.running', 5)
                rep.check(ran, 'the run starts', await text('#notice') or await text('#runNote'))
                if ran:
                    cur = await supply(1.0, 0.8)
                    lit_check(cur, 'the first trial of the run', args.min_display_ma)
                    await shot('hw-06-run.jpg')
                    done = await wait_for(p, "!window.G6Studio.session.running", 30, 0.25)
                    await asyncio.sleep(0.8)
                    note = await text('#runNote')
                    rep.check(done and note.startswith('Run finished'), 'the run finishes', note)
                    since = await log_since(n0)
                    bad = [ln for ln in since.split('\n') if 'rejected' in ln or 'refused' in ln or 'failed' in ln.lower()]
                    rep.check('Step 1 of' in since and not bad and 'error(s)' not in note, 'each step is in the log, none was refused', ' / '.join(bad) or note)
                    rep.note('run result', note)
                    await running_says(False, 'the display is stopped after the run')
                    m3 = await met()
                    if m3:
                        rep.check(m3['late'] == 0 and m3['skipped'] == 0 and not m3['lost'], 'no late or skipped frame in the run (the controller\'s counters)', m3)
                    else:
                        rep.skip('no late or skipped frame in the run', 'the frame counters could not be read')
                    rep.note('frame timing after the run', await text('#stTiming'))

        # ───────────── end state ─────────────
        rep.head('End: what the pass changed is put back, Stop, the controller did not restart, disconnect')
        found_allon = fl['allon_found']
        m_now = await mode_rec()
        if not rep.check(bool(m_now), 'the mode record is read for the end of the pass'):
            raise RuntimeError('the mode record could not be read at the end: the script puts back what it can after its Stop')
        fl['allon_now'] = m_now['allOnRange']
        if not m_now['running'] and await p.js(f'{ST}.range') != args.range and show_ok:
            await set_range(args.range)
        if show_ok and found_allon is not None and fl['allon_now'] != found_allon:
            # All on at another range changed the range the controller remembers for all on.
            if args.range <= found_allon <= RANGE_MAX:
                await all_on('All on at range %d, the all-on range the pass found' % found_allon, found_allon)
                await all_off('All off')
                await set_range(args.range)  # with the display stopped: nothing is sent
            else:
                # Setting it again would mean all on at that range: brighter than this pass shows.
                rep.note('NOT PUT BACK: the all-on range', 'the pass found range %s, which is brighter than --range %d. The controller now remembers range %s for an all on that names no range (until its next start)'
                         % (found_allon, args.range, fl['allon_now']))
        m_now = await mode_rec()
        if fl['mode_before'] is not None and not (m_now and m_now['selected'] == fl['mode_before']):
            await set_value('#modeSel', fl['mode_before'])
            await asyncio.sleep(1.5)
            now = await mode_rec()
            rep.check(bool(now) and now['selected'] == fl['mode_before'], 'the mode the pass found is set again', await text('#stMode'))
        n0, n_stop = await log_len(), guard.stop_ok
        await click('#btnStop')
        await asyncio.sleep(1.5)
        since = await log_since(n0)
        rep.check(guard.stop_ok > n_stop and not refused(since) and bridge.lost is None, 'the final STOP is acknowledged (read on the wire by the script)', since)
        end = await supply(1.5, 1.0)
        if end and i0:
            rep.check(abs(end['ma'] - i0['ma']) <= args.dark_ma, 'at the end the supply current is at the stopped level (within %d mA)' % args.dark_ma,
                      '%s against %s before any display' % (ma(end), ma(i0)))
        elif i0:
            rep.skip('at the end the supply current is at the stopped level', 'the supply current could not be read at this step')
        a1 = await alive()
        obs['alive_end'] = a1
        if a0['uptimeMs'] is not None and a1['uptimeMs'] is not None:
            ran_ms = a1['at'] - a0['at']
            rep.check(a1['uptimeMs'] >= a0['uptimeMs'] + 0.8 * ran_ms, 'the controller did not restart during the pass (uptime %.0f s, %.0f s at Connect)' % (a1['uptimeMs'] / 1000, a0['uptimeMs'] / 1000),
                      'the pass took %.0f s' % (ran_ms / 1000))
        else:
            rep.skip('the controller did not restart during the pass', 'its uptime could not be read')
        if a0['drops'] is not None and a1['drops'] is not None:
            rep.check(a1['drops'] == a0['drops'] and a1['hardResets'] == a0['hardResets'], 'no power-good drop and no USB-C hard reset during the pass', '%s, was %s' % (a1, a0))
        else:
            rep.skip('no power-good drop and no USB-C hard reset during the pass', 'this board or firmware does not report its power input, or it could not be read')
        rep.check(a1['conn'] == a0['conn'], 'the connection was not lost during the pass')
        m_end, io_end = await mode_rec(), await dio_fresh()
        left = {'mode': m_end and m_end['selected'], 'all_on_range': m_end and m_end['allOnRange'], 'dio': io_end['roles'],
                'd34': io_end['d34'] if io_end['d34'] != 'none' else None}
        found = {'mode': (st['mode'] or {}).get('selected'), 'all_on_range': found_allon, 'dio': [x and x.get('role') for x in (st['dio'] or [])] or None,
                 'd34': (st['d34'] or {}).get('mode') if (st['d34'] or {}).get('present') else None}
        obs['state_found'], obs['state_left'] = dict(found), dict(left)
        if found_allon is not None and not args.range <= found_allon <= RANGE_MAX:
            found['all_on_range'] = left['all_on_range']  # not put back, as said above
        rep.check(left == found, 'the mode, the all-on range and the roles of the digital ports are as the pass found them (read now)', '%s, found %s' % (left, found))
        # Analog Out: Stop sets it to 0 V, and this pass ends with Stop.
        ao0 = (st.get('ao'))
        if g.get('ioExt'):
            rep.check(io_end['ao'] is not None and abs(io_end['ao']) <= 5, 'after the final STOP Analog Out is at 0 V (read now)', io_end['ao'])
        if isinstance(ao0, (int, float)) and abs(ao0) > 5:
            rep.note('NOT PUT BACK: Analog Out', 'the pass found %d mV; Stop leaves it at 0 V' % ao0)
        # What reached the controller, read on the wire by the bridge (not by the page's log).
        rep.check(not guard.refused, 'every request of the page was one this pass allows (%d reads and %d other requests on the wire)' % (guard.reads, guard.writes), guard.refused[:3])
        shown = ', '.join('%d x %s' % (v, k) for k, v in guard.shown.items() if v)
        if guard.brightest is not None:
            rep.check(guard.brightest >= args.range, 'no display request on the wire was brighter than range %d (%s)' % (args.range, shown), 'range %d' % guard.brightest)
        rep.note('Analog In note at the end', await text('#aiNote'))
        rep.check(not errors(), 'no console errors in the whole pass', errors())
        await shot('hw-07-end.jpg')
        with open(os.path.join(out, 'page-log.txt'), 'w') as f:
            f.write(await p.js("document.getElementById('log').innerText"))
        await click('#btnConnect')
        await asyncio.sleep(1.2)
        rep.check('not connected' in (await text('#stConn') or ''), 'Disconnect: the page says so', await text('#stConn'))
        await click('#btnConnect')
        ok = await wait_for(p, 'window.G6Studio.session.connected', args.connect_timeout, 0.25)
        rep.check(ok, 'Connect works again without a reload', await text('#notice') or await log_tail())
        if ok:
            await click('#btnConnect')
            await asyncio.sleep(1.0)

    body_task = asyncio.ensure_future(body())
    refused_task = asyncio.ensure_future(bridge.violation.wait())
    gone_task = asyncio.ensure_future(bridge.gone.wait())
    try:
        done, _ = await asyncio.wait({body_task, refused_task, gone_task}, timeout=args.max_seconds, return_when=asyncio.FIRST_COMPLETED)
        if body_task in done:
            body_task.result()
        elif gone_task in done:
            rep.check(False, 'the serial device was lost during the pass, which ends here', repr(bridge.lost))
        elif refused_task in done:
            rep.check(False, 'the page sent a request this pass does not allow. It was NOT forwarded to the controller, and the pass ends here',
                      '; '.join('%s [%s]' % x for x in guard.refused[:3]))
        else:
            rep.check(False, 'the pass did not finish in %d s (--max-seconds) and was ended' % args.max_seconds)
    except asyncio.CancelledError:
        rep.check(False, 'the pass was interrupted')
    except Exception as e:  # noqa: BLE001 — report it, then leave the arena dark
        rep.check(False, 'the pass ended early', repr(e)[:600])
    finally:
        flags['cleanup'] = True  # from here a signal does not interrupt: Stop comes first
        body_task.cancel()       # it may still be at a step; nothing it does reaches the device after take()
        refused_task.cancel()
        gone_task.cancel()
        # 1. The device first: the script's own Stop, whatever the page did and whatever
        #    happened to the terminal or the disk. Nothing else comes before it.
        left = await own_stop(bridge, guard, fl, rep)
        obs['own_stop'] = left
        if bridge.dropped:
            rep.note('requests of the page that did not reach the controller', '%d, after the script took the port' % bridge.dropped)
        rec_end = (left or {}).get('record_after') or (left or {}).get('record')
        allon_end = rec_end['all_on_range'] if rec_end else fl['allon_now']
        obs['all_on_range_left'] = allon_end
        if fl['allon_found'] is not None and allon_end != fl['allon_found']:
            rep.note('all-on range', 'the controller remembers range %s for an all on that names no range; the pass found %s (a session value, back at the next start of the controller)' % (allon_end, fl['allon_found']))
        try:
            await asyncio.wait_for(asyncio.gather(body_task, refused_task, gone_task, return_exceptions=True), 15)
        except BaseException:  # noqa: BLE001
            pass
        # 2. Only now what helps to read a failure.
        p = fl['page']
        if p:
            try:
                with open(os.path.join(out, 'page-log.txt'), 'w') as f:
                    f.write(await asyncio.wait_for(p.js("document.getElementById('log').innerText"), 5))
                if rep.count('fail'):
                    await asyncio.wait_for(p.shot(os.path.join(out, 'hw-99-at-the-end.jpg')), 5)
            except BaseException:  # noqa: BLE001
                pass
            try:
                p.task.cancel()
            except Exception:  # noqa: BLE001
                pass
        for close in (lambda: fl['browser'] and fl['browser'].close(), ws_server.close,
                      lambda: fl['server'] and fl['server'].shutdown()):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
        try:
            await asyncio.wait_for(dev.close(), 5)
        except BaseException:  # noqa: BLE001
            pass
        shutil.rmtree(profile, ignore_errors=True)
        obs['bytes_to_controller'] = trace.tx
        obs['bytes_from_controller'] = trace.rx
        obs['wire'] = {'shown': guard.shown, 'brightest_range': guard.brightest, 'refused': guard.refused, 'held_back': guard.held,
                       'armed': guard.armed, 'reads': guard.reads, 'requests_that_are_not_reads': guard.writes}
        obs['finished'] = time.strftime('%Y-%m-%d %H:%M:%S')
        trace.close()
        obs['trace_lines_not_written'] = trace.failed
        if trace.failed:
            rep.check(False, 'the wire trace is complete', '%d lines could not be written' % trace.failed)
        shown = ('No display request reached the controller.' if guard.brightest is None else
                 'No display request that reached the controller was brighter than range %d (1/%d of full light), read on the wire.' % (guard.brightest, 2 ** guard.brightest))
        written = True
        try:
            with open(os.path.join(out, 'observations.json'), 'w') as f:
                json.dump(obs, f, indent=1, default=str)
            with open(os.path.join(out, 'report.md'), 'w') as f:
                f.write(rep.markdown('G6 Studio hardware pass, ' + obs['started'],
                                     'Device: `%s`. Page: `g6_studio.html` in headless Chrome through the serial bridge of '
                                     '`scripts/studio-smoke/g6_studio_hw.py` (not Chrome\'s own Web Serial). %s' % (args.device, shown)) + NOT_COVERED)
        except Exception as e:  # noqa: BLE001
            written = False
            rep.say('  FAIL  the report could not be written: %r' % (e,))
    dog.done.set()
    beat_task.cancel()
    rep.say('\n=== Summary ===\n%d passed, %d failed, %d skipped · files in %s' % (rep.count('ok'), rep.count('fail'), rep.count('skip'), out))
    rep.drain(10.0)
    return 1 if rep.count('fail') or not written else 0


NOT_COVERED = """
## What this pass cannot show

- Chrome's own Web Serial path: the port chooser, and on macOS the reads in blocks that the
  page makes because of Chrome's serial input queue. The pass carries the bytes over its own
  bridge. A person must connect once in a real Chrome.
- How the display looks: which LEDs are lit, the order of the panels, flicker. The supply
  current says that light is on and how much, not where.
- Calibrated levels: the supply current is the board's nominal conversion, and the analog
  inputs are judged against a straight line, not against a voltmeter.
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--device', required=True, help='serial device of the controller, or "sim" for the simulated controller')
    ap.add_argument('--out', required=True, help='directory for the report, the screenshots and the wire trace')
    ap.add_argument('--range', type=int, default=3, help='brightness range for every display of the pass, %d to 6 (default 3; needs firmware with ranges)' % RANGE_MIN)
    ap.add_argument('--pattern', type=int, default=0, help='card index of the pattern to preview and play (default: the first one a protocol can name that fits the controller, one with several frames first)')
    ap.add_argument('--listen', type=float, default=5.0, help='seconds to watch the inputs (default 5)')
    ap.add_argument('--connect-timeout', type=float, default=130.0, help='seconds to wait for the controller to be ready (default 130)')
    ap.add_argument('--max-seconds', type=float, default=900.0, help='end the pass, with Stop, when it takes longer than this (default 900)')
    ap.add_argument('--expect-sha', default='', metavar='SHA', help='show nothing unless the firmware commit starts with SHA and is clean')
    ap.add_argument('--expect-build', default='', metavar='NAME', help='show nothing unless the page names this firmware build (for example arena-10-10-v2)')
    ap.add_argument('--qwiic', action='store_true', help='scan the Qwiic bus and read its sensors (off by default: the scan and the reads write to whatever is on the bus, so only with sensors there, no output device)')
    ap.add_argument('--expect-qwiic', default='', metavar='NAME', help='a Qwiic sensor the scan must find (for example AS7343); implies --qwiic')
    ap.add_argument('--min-lit-ma', type=float, default=100.0, help='all on must raise the supply current by at least this (default 100 mA)')
    ap.add_argument('--min-display-ma', type=float, default=30.0, help='a playing pattern must raise the supply current by at least this (default 30 mA)')
    ap.add_argument('--dark-ma', type=float, default=60.0, help='after Stop the supply current must be within this of the stopped level (default 60 mA)')
    ap.add_argument('--no-trigger', action='store_true', help='nothing gives a trigger on Digital IO 2: check that all on in 2P imaging stays dark')
    ap.add_argument('--ao', type=int, default=0, metavar='MV', help='set Analog Out to MV millivolts (off by default)')
    ap.add_argument('--tee', action='store_true', help='Analog Out is on a tee to Analog In 1 and 2: set five levels and check both inputs (off by default)')
    ap.add_argument('--tee-mv', type=int, default=40, help='limit for the tee check in mV (default 40)')
    ap.add_argument('--dio', default='', metavar='PORTS', help='drive these of Digital IO 1 and 2 as outputs: 1, 2 or 12 (off by default)')
    ap.add_argument('--dio-loop', action='store_true', help='Digital IO 1 is cabled to 3 and 2 to 4: check the level on the input (with --dio)')
    ap.add_argument('--max-power', type=float, default=0.25, help='do not play a pattern above this fraction of full arena power (default 0.25)')
    ap.add_argument('--d34', action='store_true', help='switch Digital IO 3 / 4 to outputs and set PWM (off by default)')
    ap.add_argument('--windows', action='store_true', help='apply and revert a session-only window table on one panel (off by default)')
    ap.add_argument('--strict', action='store_true', help='a check that cannot be made (a missing measurement, a control that is switched off) fails the pass; only the opt-ins that were not asked for are still skipped')
    ap.add_argument('--chrome', help='Chrome/Edge executable (default: auto-detect or $CHROME)')
    args = ap.parse_args()
    if os.path.exists(os.path.join(args.out, 'wire.log')):
        ap.error('--out %s already holds a pass (its wire.log): name a new directory, so that the record of that pass is kept' % args.out)
    if not RANGE_MIN <= args.range <= 6:
        ap.error('--range must be %d to 6: this pass shows nothing brighter than range %d (all LEDs on at range 0 or 1 is too much load to release at once on a USB-C contract)' % (RANGE_MIN, RANGE_MIN))

    async def amain():
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        flags = {'cleanup': False}

        def on_signal():
            # The first signal ends the pass through its own Stop. One that comes while that
            # Stop is under way changes nothing: the Stop is not interrupted.
            if not flags['cleanup']:
                flags['cleanup'] = True
                task.cancel()

        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, on_signal)
        return await run(args, flags)

    code = asyncio.run(amain())
    try:
        sys.stdout.flush()
    except Exception:  # noqa: BLE001 — the terminal is gone; the exit code still says how the pass went
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except Exception:  # noqa: BLE001
            pass
    sys.exit(code)


if __name__ == '__main__':
    main()
