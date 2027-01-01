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

The page, the bridge and this script speak wire format version 2 (the command frame:
`g6_studio_hw_frame.py`). A controller on the older wire form does not answer them.

Safety (the pass is made to run with nobody at the arena. `--dio` and `--d34` on a real
controller run without `--attended` only when `outputs_without_person` says so: the
wire form is the command frame, the bridge tells the answer to its own read by the
request number, no point of that rule is left open by a review, and the controller's
feature list, read on the wire, says that it speaks the frame. Else they need
`--attended`; see docs/development/g6-studio-feature-table.md):
  - `--device` is required; nothing is discovered. The port is refused when another
    process holds it (lsof) and is opened exclusively.
  - Every display is at `--range` (default 3) or dimmer, and the script refuses a range
    brighter than 2: all LEDs on at range 0 or 1 is a load that, released at once, can
    restart a controller on a USB-C contract. On firmware without ranges the pass shows
    NOTHING. `--expect-sha` / `--expect-build` end the pass before any display when the
    controller runs another firmware; so do a display that is already running and a custom
    mode. All off that is refused ends the pass.
  - Outputs that reach a BNC are opt-in: `--ao`, `--tee`, `--dio`, `--d34`. Digital IO 1 / 2
    may share a cable with 3 / 4, and two outputs on one cable must not happen. ONE rule
    keeps that, in the bridge (`Bridge._gate` and `Bridge._write`): every request that
    makes a digital port an output or drives it, from the page or from this script at
    the end, is written only right after a read of the other side that the bridge made
    itself on a silent wire, that says "no output" in the reply with the request number
    of that read, and around which the controller has sent nothing else. A read that
    fails, a reply that is missing, a byte more than that one reply, or replies that can
    no longer be matched to requests count as "do not drive". The
    option alone lets no output through either: the pass grants a port for the one
    check and takes the grant back when the port is an input again.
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
    Pattern files are read in blocks (0x8C); a raw file stream (0x84) is retired in
    this wire form and is held back. After arming: Stop, All off, all on / a pattern / a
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

It writes to --out: screenshots, `report.md`, `observations.json`, the page log, the
wire trace (`wire.log`: every byte to and from the controller, with times) and
`as-found.json` (what the pass found before it changed it, written at that moment: it
is there also when the script ends without its own end).

The script is in five files: this one (the pass, its report, the command line),
`g6_studio_hw_frame.py` (how a command and a reply are written on the wire),
`g6_studio_hw_guard.py` (the allow list on the wire, the readers of the controller's
records), `g6_studio_hw_bridge.py` (the serial device, the bridge to the page, the wire
trace) and `g6_studio_hw_end.py` (the script's own Stop and what it puts back, the watchdog).
"""
import argparse
import asyncio
import json
import os
import secrets
import shutil
import signal
import sys
import tempfile
import threading
import time

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp import find_chrome, open_page  # noqa: E402
from static_server import serve  # noqa: E402
# The parts of this script: what the pass uses itself.
from g6_studio_hw_guard import RANGE_MAX, RANGE_MIN, Guard  # noqa: E402
from g6_studio_hw_bridge import (OUTPUT_RULE, OUTPUT_RULE_OPEN, REPO, SHIM_JS, Bridge, SerialDevice, SimDevice, Trace, Writer,  # noqa: E402
                                 free_port)
import g6_studio_hw_frame as wire  # noqa: E402
from g6_studio_hw_end import Watchdog, own_stop  # noqa: E402
# Names that tests/test-g6-studio-hw-bridge.py reads from this module (it loads the script
# by its path). Not an interface for other programs: the parts are internal to the pass.
from g6_studio_hw_guard import (  # noqa: E402,F401
    GET_D34, GET_MODE, GET_ROLES, STOP, Frames, HeldBack, panel_table_frame, read_mode_record, read_panel_table,
    read_pwm_record)
from g6_studio_hw_end import leave_dark  # noqa: E402,F401

IGNORE_ERR = ('favicon.ico', 'fonts.googleapis.com', 'fonts.gstatic.com')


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


def end_state(left, found, floor):
    """The state at the end of a pass against the state it found → (ok, the words of the
    check). An all-on range the pass may not show (brighter than `floor`, or none it
    knows) is never put back, so it is left out of the comparison, and the words say that
    and give both values: such a line must not read as "all as found"."""
    was = found.get('all_on_range')
    if was is not None and not floor <= was <= RANGE_MAX:
        now = left.get('all_on_range')
        rest = lambda d: {k: v for k, v in d.items() if k != 'all_on_range'}  # noqa: E731
        return rest(left) == rest(found), ('the mode and the roles of the digital ports are as the pass found them (read now); the all-on range '
                                           'is not compared, because the pass does not put back a range it may not show (found %s, read now %s)'
                                           % (was, 'not available' if now is None else now))
    return left == found, 'the mode, the all-on range and the roles of the digital ports are as the pass found them (read now)'


class FoundFile:
    """`as-found.json`, written on a thread of its own, in order: a disk that blocks
    holds up that thread, not the event loop that sends the Stop. `failed`: what the
    writes that did not succeed said."""

    def __init__(self, out):
        self.out, self.w, self.failed = out, Writer(), []

    def write(self, text):
        self.w.put(lambda: self._write(text))

    def _write(self, text):
        try:
            tmp = os.path.join(self.out, 'as-found.json.tmp')
            with open(tmp, 'w') as f:
                f.write(text)
            os.replace(tmp, os.path.join(self.out, 'as-found.json'))
        except Exception as e:  # noqa: BLE001 — said in the report; the pass does not end on a disk that is full
            self.failed.append(repr(e)[:200])

    def drain(self, timeout=5.0):
        """→ False when what was noted so far is not on the disk in time."""
        return self.w.drain(timeout)


def note_found(out, fl, wait=0.5):
    """What the pass found before it changed it, written to `as-found.json` in the
    output folder when it is noted (on a thread of its own: `FoundFile`, which is
    returned). The end of the pass puts these values back; when the script ends
    without its end (the watchdog, a kill), this file says what the controller had,
    as far as the disk took it: it is a note for the person who looks afterwards,
    not a guarantee (a write that fails or is late does not stop the pass; it is
    said in the report). A value is added and never taken out.

    `wait`: this call waits up to that long for the file, ON THE CALLING THREAD. The
    pass itself runs on the event loop and uses `note_found_soon`, which waits
    without holding the loop up."""
    ff = fl.get('found_file')
    if ff is None:
        ff = fl['found_file'] = FoundFile(out)
    ever = fl.setdefault('ever_found', {})
    for key, name in (('mode_before', 'mode'), ('allon_found', 'all_on_range'), ('d34', 'digital_io_3_4_mode_code_and_edges_byte'),
                      ('pwm', 'pwm_period_us'), ('win', 'window_table_panel_mode_on_times_ns')):
        if fl.get(key) is not None:
            ever.setdefault(name, fl[key])
    for port, code in (fl.get('roles') or {}).items():
        ever.setdefault('role_codes_of_digital_io_1_2', {}).setdefault(str(port), code)
    try:
        ff.write(json.dumps(dict(ever, schema=1, written=time.strftime('%Y-%m-%d %H:%M:%S')), indent=1))
    except (TypeError, ValueError) as e:
        ff.failed.append(repr(e)[:200])
        return ff
    if wait and not ff.drain(wait):
        ff.failed.append('not on the disk within %.1f s' % wait)
    return ff


async def note_found_soon(out, fl, wait=0.5):
    """`note_found` for the pass: the file is given up to `wait` s to reach the disk
    before the pass goes on to change what it noted, and the event loop runs
    meanwhile (the bridge, the serial device and the watchdog's sign of life do not
    wait for a disk)."""
    ff = note_found(out, fl, wait=0)
    done = threading.Event()
    ff.w.put(done.set)
    end = time.monotonic() + wait
    while not done.is_set() and time.monotonic() < end:
        await asyncio.sleep(0.005)
    if not done.is_set():
        ff.failed.append('not on the disk within %.1f s' % wait)
    return ff


def fit_line(xs, ys):
    """Least squares y = a + b x. → (a, b, largest residual)."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else 0.0
    a = my - b * mx
    return a, b, max(abs(y - (a + b * x)) for x, y in zip(xs, ys))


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
    # Digital outputs with nobody at the arena: only on a controller that says it speaks the command frame.
    # (Asked of the simulated controller too: the same lines run in a pass without hardware.)
    alone = bool(args.dio or args.d34) and not args.attended
    guard = Guard(args.range, ao=bool(args.ao or args.tee), dio=[c for c in args.dio if c in '12'], d34=args.d34, windows=args.windows,
                  qwiic=bool(args.qwiic or args.expect_qwiic), need_frame=alone)
    if args.d34 and args.d34_free:
        # The role of Digital IO 1 / 2 may change for the check of 3 / 4: to off, and back to
        # the output that was found. Each change needs a grant on a read made then, as for --dio.
        guard.dio = guard.dio | frozenset((1, 2))
    obs['outputs'] = {'attended': bool(args.attended), 'wire_form': wire.FORM, 'output_rule': OUTPUT_RULE, 'controller_must_say_frame': alone}
    # Only the page of this run may use the bridge: its origin, and a token in the address.
    token = secrets.token_hex(16)
    bridge = Bridge(dev, trace, guard, token=token)
    # Outside the event loop: Stop and exit when the pass is not over well after its limit.
    dog = Watchdog(args.max_seconds + 90, fd=lambda: getattr(dev, 'fd', None), armed=lambda: guard.armed,
                   note=os.path.join(out, 'WATCHDOG.txt'), halt=getattr(dev, 'halt', None), stall=30.0)
    dog.start()

    async def alive_sign():
        while True:
            dog.beat()
            await asyncio.sleep(0.5)
    beat_task = asyncio.ensure_future(alive_sign())
    ws_port = free_port()
    http_port = free_port()
    base = f'http://127.0.0.1:{http_port}'
    ws_server = await websockets.serve(bridge.handler, '127.0.0.1', ws_port, max_size=1 << 16, origins=[base])  # the largest request of the page is a streamed frame of a few kB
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

        async def settled(op):
            """Wait (1 s at most) until no read of this record is unanswered on the wire. The
            page's status poll reads the same records once a second, and a reply carries no
            request number: the guard arms and grants only when none is open."""
            end = time.monotonic() + 1.0
            while guard.open[op] and time.monotonic() < end:
                await asyncio.sleep(0.01)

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
            await note_found_soon(out, fl)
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
        if guard.need_frame:
            # Asked for digital outputs and nobody is at the arena. The output rule rests on
            # replies with a request number, so the controller itself must have said that it
            # speaks the command frame, in a feature list this script read on the wire.
            if not rep.check(guard.says_frame(), 'nobody is at the arena (no --attended): the controller says, in the feature list this script read on the wire, '
                             'that it speaks the command frame (bit %d): digital outputs rest on the request number of each reply' % wire.FEATURE_BIT,
                             'feature list read on the wire: %s' % ('0x%08X' % guard.features if guard.features is not None else 'none')):
                raise RuntimeError('digital outputs were asked for with nobody at the arena, and the controller has not said that it speaks the command frame: nothing is shown or driven')
        # The state the pass starts from must be known, from the controller itself: its mode
        # record, read now, says that no display is running. Without that record the pass
        # cannot know it, and it changes nothing (it ends here, having only read).
        if not rep.check(bool(st['mode']) and bool(g.get('modes')), 'the controller gives its mode record (what runs, which mode)', board):
            raise RuntimeError('this firmware has no mode record: the pass cannot know that the display is stopped, so it changes nothing')
        mode0 = st['mode']
        fl['allon_found'] = fl['allon_now'] = mode0.get('allOnRange')
        await note_found_soon(out, fl)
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
        await settled(0xAD)
        await settled(0xAF)
        seen_pre = (guard.roles_n, guard.d34_n)  # only replies that come after this point count
        io_pre = await dio_fresh()
        await settled(0xAD)
        await settled(0xAF)
        obs['io_found'] = io_pre
        rep.note('outputs as found', 'Digital IO 1 / 2 roles %s, Digital IO 3 / 4 %s, Analog Out %s mV' % (io_pre['roles'], io_pre['d34'], io_pre['ao']))
        # Decided on what the controller said on the wire (read by this script), not on
        # what the page made of it. A read that was due and did not come = not known.
        # That this build has no Digital IO 3 / 4 is taken from the firmware record as the
        # script read it on the wire, not from the page.
        roles_wire, d34_wire = guard.outputs_seen(since=seen_pre)
        known = (roles_wire is not None or not io_pre['hasRoles']) and (d34_wire in ('inputs', 'outputs', 'none') or guard.d34_build() is False)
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
        await settled(0x1E)
        seen0, proof0 = guard.mode_n, guard.mode_proof_n  # only a reply that comes after this point arms the pass
        # This read gets a request number that no read of the mode record has had in this
        # pass: the reply taken as its answer cannot be a second copy of an old record
        # (the page's ordinary numbers come round after 127 requests).
        bridge.protect(0x1E)
        await mode_rec()
        await settled(0x1E)
        why_not = guard.arm(displays=show_ok, since=seen0, proof_since=proof0)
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
                    rep.note('pattern file read in blocks (0x8C), bytes a block and blocks', await p.js(f'JSON.stringify({ST}.patRead ? [{ST}.patRead.blockBytes, {ST}.patRead.blocks, {ST}.patRead.bytes] : null)'))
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
                    await settled(0xAF)
                    seen0 = guard.d34_n  # only a reply that comes after this point grants the port
                    at = await dio_fresh()
                    await settled(0xAF)
                    why = guard.grant_dio(n, d34_absent=(at['d34'] == 'none' and not at['hasD34']), since=seen0)
                    if why:
                        rep.skip(f'Digital IO {n}', why)
                        continue
                    fl['roles'][n] = io0['codes'][n - 1]  # before the first change: the end puts it back
                    await note_found_soon(out, fl)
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
            # --d34-free: a Digital IO 1 or 2 that is an output (as the bench controller of
            # 2026-12-31 had Digital IO 1) is set to off for this check, and put back after
            # it. Off drives nothing, so the cable to 3 / 4 then has one output at most. The
            # role found is noted before the change: the end of the pass puts it back too.
            freed = []  # (port, the role found, the page's selector before)
            if args.d34_free:
                io0 = await dio_fresh()
                for n in (1, 2):
                    role = io0['roles'][n - 1] if io0['roles'] else None
                    if not (isinstance(role, str) and role.startswith('out')):
                        continue
                    sel_before = await p.js(f"document.getElementById('d{n}Role').value")
                    await settled(0xAF)
                    seen0 = guard.d34_n  # only a reply that comes after this point grants the port
                    at = await dio_fresh()
                    await settled(0xAF)
                    why = guard.grant_dio(n, d34_absent=(at['d34'] == 'none' and not at['hasD34']), since=seen0)
                    if why:
                        rep.skip(f'Digital IO {n} off for the Digital IO 3 / 4 check', why)
                        continue
                    fl['roles'][n] = io0['codes'][n - 1]  # before the change: the end puts it back
                    await note_found_soon(out, fl)
                    n0 = await log_len()
                    done = await set_value(f'#d{n}Role', 'off')
                    await asyncio.sleep(0.6)
                    now = await dio_fresh()
                    guard.revoke_dio(n)  # while 3 / 4 are driven, 1 / 2 may not become outputs again
                    if rep.check(bool(done) and bool(now['roles']) and now['roles'][n - 1] == 'off' and not refused(await log_since(n0)),
                                 f'Digital IO {n} was an output ("{role}") and is off for the Digital IO 3 / 4 check (--d34-free)', now['roles']):
                        freed.append((n, role, sel_before))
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
                await settled(0xAD)
                seen0 = guard.roles_n  # only a reply that comes after this point grants the ports
                await dio_fresh()  # the guard grants on the controller's own reply about 1 / 2, read just now
                await settled(0xAD)
                why34 = guard.grant_d34(since=seen0)  # on the wire too: only from now may 3 / 4 be outputs
                if why34:
                    # Not granted: the pass has changed nothing here, so it puts nothing back.
                    rep.skip('Digital IO 3 and 4', why34)
                else:
                    fl['d34'] = (io1['d34Code'], io1['edges'])  # before the first change: the end puts it back
                    await note_found_soon(out, fl)
                    await p.js('window.confirm = () => true; true')  # the page asks before it makes them outputs
                    try:
                        if await set_value('#d34Mode', 'outputs'):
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
                                await note_found_soon(out, fl)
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
            for n, role, sel_before in freed:
                # Back to the output it was: granted again on a read, made now, that says
                # 3 / 4 are inputs. Not granted (3 / 4 still outputs): the end of the pass
                # puts the role back with the script's own request, after its Stop.
                await settled(0xAF)
                seen0 = guard.d34_n
                at = await dio_fresh()
                await settled(0xAF)
                why = guard.grant_dio(n, d34_absent=(at['d34'] == 'none' and not at['hasD34']), since=seen0)
                if why:
                    rep.note(f'Digital IO {n}', 'not put back through the page (%s): the script puts it back after its Stop' % why)
                    continue
                await put_back(role_back(n, role, sel_before), f'Digital IO {n} is put back to the role the pass found')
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
                # (A controller whose panel list names no panel as present leaves no cell to open:
                # hardware run 13, where the scan at start had judged no position.)
                if await p.js("(()=>{const c=document.querySelector('#panelGrid .pcell:not(.absent)'); if(!c) return false; c.click(); return true;})()"):
                    await asyncio.sleep(0.3)
                    rep.note('one panel', await text('#panelDetail'))
                else:
                    rep.note('one panel', 'no cell of the grid is marked present: none was opened')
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
                            await note_found_soon(out, fl)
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
                # Setting it again would mean all on at that range: one this pass does not show.
                rep.note('NOT PUT BACK: the all-on range', 'the pass found range %s, which is %s. The controller now remembers range %s for an all on that names no range (until its next start)'
                         % (found_allon, 'brighter than --range %d' % args.range if found_allon < args.range else 'not a range this pass knows (%d to %d)' % (RANGE_MIN, RANGE_MAX), fl['allon_now']))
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
        ok_end, what_end = end_state(left, found, args.range)
        rep.check(ok_end, what_end, '%s, found %s' % (left, found))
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
    doubt_task = asyncio.ensure_future(bridge.out_doubt.wait())
    doubt_said = False
    try:
        done, _ = await asyncio.wait({body_task, refused_task, gone_task, doubt_task}, timeout=args.max_seconds, return_when=asyncio.FIRST_COMPLETED)
        if doubt_task in done:
            doubt_said = True
            rep.check(False, 'replies of the controller went out of step right after a request that makes a digital port an output or drives it. '
                             'The reply it rested on may have been an old one, so the pass ends here and puts the ports back', bridge.out_doubt_why)
        elif body_task in done:
            body_task.result()
        elif gone_task in done:
            rep.check(False, 'the serial device was lost during the pass, which ends here', repr(bridge.lost))
        elif refused_task in done and bridge.stops_spent is not None and not guard.refused:
            rep.check(False, 'the page sent more Stops than this pass has request numbers for. The Stop was written; the pass ends here, with the script\'s own Stop',
                      bridge.stops_spent)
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
        doubt_task.cancel()
        # 1. The device first: the script's own Stop, whatever the page did and whatever
        #    happened to the terminal or the disk. Nothing else comes before it.
        left = await own_stop(bridge, guard, fl, rep)
        obs['own_stop'] = left
        if bridge.out_doubt_why is not None and not doubt_said:
            rep.check(False, 'replies of the controller went out of step right after a request of the end of the pass that makes a digital port an output: '
                             'the reply it rested on may have been an old one. LOOK AT WHAT THE PORTS ARE', bridge.out_doubt_why)
        ff = fl.get('found_file')
        if ff is not None and (not ff.drain(5.0) or ff.failed):
            rep.note('as-found.json is not complete', 'a write of what the pass found did not succeed or did not end in time (%s); the end of the pass used the values it had in memory'
                     % ('; '.join(ff.failed[:3]) or 'no error, still writing'))
        if bridge.dropped:
            rep.note('requests of the page that did not reach the controller', '%d: %d after the script took the port, %d after the page closed its port'
                     % (bridge.dropped, bridge.dropped - bridge.gone_dropped, bridge.gone_dropped))
        if bridge.own_reads:
            rep.note('reads the bridge made itself', '%d: the other side of a possible loop cable, right before each request that makes a digital port an output or drives it'
                     % bridge.own_reads)
        if bridge.no_reply:
            rep.note('requests that got no reply', '%d: the controller answered a later request, so these are no longer waited for (the page got the later replies)' % bridge.no_reply)
        if bridge.order_lost:
            rep.note('replies could not be matched to requests from some point on', bridge.order_lost + '. From then on no request that makes a digital port an output or drives it was written')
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
                       'armed': guard.armed, 'reads': guard.reads, 'requests_that_are_not_reads': guard.writes,
                       'reads_of_the_bridge_itself': bridge.own_reads, 'reply_order_lost': bridge.order_lost, 'requests_without_a_reply': bridge.no_reply,
                       'replies_dropped_that_answer_no_open_request': bridge.stale, 'bytes_dropped_that_are_no_frame': bridge.noise,
                       'frames_the_controller_sent_unasked': bridge.unasked}
        if bridge.stale or bridge.noise:
            rep.note('dropped on the wire', '%d repl%s that answered no open request (another request number or opcode), %d byte(s) that were no frame; see wire.log'
                     % (bridge.stale, 'y' if bridge.stale == 1 else 'ies', bridge.noise))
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


def outputs_without_person(form=None, rule=None, open_points=None):
    """May `--dio` / `--d34` run on a real controller with nobody at the arena? → None, or
    why not. They may when this script writes the command frame (wire format version 2),
    the bridge tells the answer to its read of the other side by the request number, and
    no point of that rule is left open by a review. The pass then asks one thing more of
    the controller, on the wire: its feature list must say that it speaks the frame
    (`Guard.need_frame`)."""
    form = wire.FORM if form is None else form
    rule = OUTPUT_RULE if rule is None else rule
    open_points = OUTPUT_RULE_OPEN if open_points is None else open_points
    if form != 'frame-v2' or rule != 'request-number':
        return ('on this wire form (%s) the check that keeps two outputs off one cable cannot tell an old reply from the answer to its own read (rule: %s): '
                'it lowers that risk and cannot rule it out from the host' % (form, rule))
    if open_points:
        return 'the check that keeps two outputs off one cable has points a review left open: ' + '; '.join(open_points)
    return None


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
    ap.add_argument('--d34-free', action='store_true', help='with --d34: a Digital IO 1 or 2 that is an output is set to off for the check and put back after it '
                                                            '(the loop cables of the bench: without it the check is skipped when 1 or 2 is an output)')
    ap.add_argument('--attended', action='store_true', help='somebody is at the arena and can pull a cable. Without it, --dio and --d34 on a real controller run only on the '
                    'command frame (replies with a request number) and a controller that says it speaks it')
    ap.add_argument('--windows', action='store_true', help='apply and revert a session-only window table on one panel (off by default)')
    ap.add_argument('--strict', action='store_true', help='a check that cannot be made (a missing measurement, a control that is switched off) fails the pass; only the opt-ins that were not asked for are still skipped')
    ap.add_argument('--chrome', help='Chrome/Edge executable (default: auto-detect or $CHROME)')
    args = ap.parse_args()
    if os.path.exists(os.path.join(args.out, 'wire.log')):
        ap.error('--out %s already holds a pass (its wire.log): name a new directory, so that the record of that pass is kept' % args.out)
    if args.device != 'sim' and (args.dio or args.d34) and not args.attended:
        why = outputs_without_person()
        if why:
            ap.error('--dio and --d34 on a real controller need --attended: Digital IO 1 / 2 may be cabled to 3 / 4, and ' + why +
                     ' (docs/development/g6-studio-feature-table.md). Give --attended only when somebody is at the arena')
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
