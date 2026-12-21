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

Safety:
  - `--device` is required; nothing is discovered. The port is refused when another
    process holds it (lsof) and is opened exclusively.
  - Outputs that reach a BNC are opt-in: `--ao`, `--dio`, `--d34`. The session-only
    window-table test on panels is opt-in too: `--windows`. Nothing is stored on a panel,
    nothing is written to the SD card, nothing is flashed.
  - A control that the firmware's feature bits switch off is skipped, never forced.
  - If the pass ends early, the script itself sends Stop (0x30) before it closes the port.

It writes to --out: screenshots, `report.md`, `observations.json`, the page log and the
wire trace (`wire.log`: every byte to and from the controller, with times).
"""
import argparse
import asyncio
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import termios
import time

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp import find_chrome, open_page  # noqa: E402
from static_server import serve  # noqa: E402

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
IGNORE_ERR = ('favicon.ico', 'fonts.googleapis.com', 'fonts.gstatic.com')
STOP = bytes([0x01, 0x30])

# The simulated controller as a byte-stream process, to try the bridge without hardware.
SIM_JS = r"""
const path = require('path');
const root = process.argv[1];
const PatEncoder = require(path.join(root, 'js/pat-encoder.js'));
const Sim = require(path.join(root, 'js/g6-studio-sim.js'));
const ctl = Sim.createController({ patterns: Sim.defaultPatterns(PatEncoder, 2, 10), absent: [8] });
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


class Trace:
    def __init__(self, path):
        self.f = open(path, 'w')
        self.t0 = time.monotonic()
        self.tx = self.rx = 0

    def line(self, kind, data):
        if kind == 'tx':
            self.tx += len(data)
        elif kind == 'rx':
            self.rx += len(data)
        text = data.hex(' ') if isinstance(data, (bytes, bytearray)) else str(data)
        if len(text) > 600:
            text = text[:600] + ' … (' + str(len(data)) + ' bytes)'
        self.f.write('%9.3f %s %s\n' % (time.monotonic() - self.t0, kind, text))
        self.f.flush()

    def close(self):
        self.f.close()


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
        termios.tcflush(self.fd, termios.TCIFLUSH)

    async def write(self, data):
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.fd, view)
                view = view[n:]
            except BlockingIOError:
                await asyncio.sleep(0.002)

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
                return
            if self.on_data:
                self.on_data(data, None)

    def flush_input(self):
        pass

    async def write(self, data):
        self.proc.stdin.write(bytes(data))
        await self.proc.stdin.drain()

    async def close(self):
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
    """One WebSocket client at a time <-> the device, with a wire trace."""

    def __init__(self, dev, trace):
        self.dev, self.trace = dev, trace
        self.ws = None
        self.lost = None
        self.tail = bytearray()  # bytes that arrived with no client (kept for the final Stop)
        dev.on_data = self._from_device

    def _from_device(self, data, err):
        if err is not None:
            self.lost = err
            self.trace.line('!!', 'device read error: %r' % (err,))
            if self.ws:
                asyncio.ensure_future(self.ws.close())
            return
        self.trace.line('rx', data)
        if self.ws:
            asyncio.ensure_future(self._send(data))
        else:
            self.tail += data

    async def _send(self, data):
        try:
            await self.ws.send(data)
        except Exception:  # noqa: BLE001 — the page closed its port meanwhile
            pass

    async def handler(self, ws, _path=None):
        if self.ws is not None:
            await ws.close(code=1013, reason='the port is in use')
            return
        self.dev.flush_input()
        self.ws = ws
        self.trace.line('--', 'page opened the port')
        try:
            async for msg in ws:
                if isinstance(msg, str):
                    continue
                self.trace.line('tx', msg)
                await self.dev.write(msg)
        except websockets.ConnectionClosed:
            pass
        finally:
            self.ws = None
            self.trace.line('--', 'page closed the port')

    async def direct_stop(self):
        """Stop sent by this script itself (the pass ended early)."""
        self.tail.clear()
        self.trace.line('--', 'script sends Stop (0x30)')
        self.trace.line('tx', STOP)
        await self.dev.write(STOP)
        await asyncio.sleep(1.0)
        return bytes(self.tail)


class Report:
    def __init__(self):
        self.rows = []  # (kind, text, detail)
        self.section = ''

    def head(self, title):
        self.section = title
        print('\n== ' + title + ' ==')
        self.rows.append(('head', title, ''))

    def _add(self, kind, mark, msg, detail):
        d = '' if detail in ('', None) else str(detail)
        print('  %-6s%s%s' % (mark, msg, (' — ' + d[:500]) if d else ''))
        self.rows.append((kind, msg, d))

    def check(self, ok, msg, detail=''):
        self._add('ok' if ok else 'fail', 'ok' if ok else 'FAIL', msg, detail if not ok else '')
        return bool(ok)

    def note(self, msg, detail=''):
        self._add('note', 'note', msg, detail)

    def skip(self, msg, why=''):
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


async def run(args):
    rep = Report()
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    trace = Trace(os.path.join(out, 'wire.log'))
    obs = {'device': args.device, 'started': time.strftime('%Y-%m-%d %H:%M:%S')}
    sim = args.device == 'sim'
    dev = SimDevice() if sim else SerialDevice(args.device)
    if sim:
        await dev.start()
    else:
        dev.open()
    bridge = Bridge(dev, trace)
    ws_port = free_port()
    ws_server = await websockets.serve(bridge.handler, '127.0.0.1', ws_port, max_size=None)
    http_port = free_port()
    base = f'http://127.0.0.1:{http_port}'
    server = b = None
    profile = tempfile.mkdtemp(prefix='g6-studio-hw-chrome-')
    clean = False  # True once the page's own Stop was acknowledged at the end
    connected = False
    try:
        server = serve(REPO, http_port)
        b, p = await open_page(find_chrome(args.chrome), free_port(), profile)
        await p.send('Page.addScriptToEvaluateOnNewDocument',
                     {'source': SHIM_JS % json.dumps(f'ws://127.0.0.1:{ws_port}')})
        errors = lambda: [e for e in p.errors if not any(s in e for s in IGNORE_ERR)]  # noqa: E731

        async def text(sel):
            return await p.js("(()=>{const e=document.querySelector(%s); return e ? e.textContent : null;})()" % json.dumps(sel))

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

        async def log_len():
            return await p.js("document.getElementById('log').innerText.length")

        async def log_since(n):
            return await p.js("document.getElementById('log').innerText.slice(%d)" % n)

        async def shot(name):
            await p.js('window.scrollTo(0, 0); true')
            await p.shot(os.path.join(out, name))

        ST = 'window.G6Studio.st'

        # ───────────── connect ─────────────
        rep.head('Connect and status line (rows 1 to 5)')
        await p.size(1440, 1100)
        await p.goto(f'{base}/g6_studio.html', settle=1.5)
        await p.js('window.confirm = () => true; true')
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
        connected = True
        t_conn = time.monotonic()
        await wait_for(p, f'{ST}.g && {ST}.patterns.length > 0', 20, 0.25)
        await asyncio.sleep(2.5)  # two status polls
        st = await p.js("""(()=>{const s=window.G6Studio.st; return {info:s.info, fw:s.fw, g:s.g, mode:s.mode, power:s.power,
            health:s.health && s.health.load ? s.health.load : null, patterns:s.patterns, inv: s.inv ? {count: s.inv.entries ? s.inv.entries.length : null} : null};})()""")
        obs['state_after_connect'] = st
        status = await text('#status')
        obs['status_line'] = status
        rep.note('status line', ' '.join(status.split()))
        rep.note('feature gates of this firmware', json.dumps(st['g']))
        fw = st['fw'] or {}
        rep.check(bool(fw.get('sha')), 'the firmware commit is shown', fw)
        rep.note('firmware', '%s %s %s%s, %s rows x %s columns' % (fw.get('sha'), fw.get('date'), fw.get('branch'),
                                                                  ' (dirty)' if fw.get('dirty') else '', fw.get('rows'), fw.get('cols')))
        board = await text('#stBoard')
        if st['mode']:
            rep.check(st['mode'].get('boardId', 0) > 0, 'the controller reports a board id', st['mode'].get('boardId'))
            rep.check('not reported' not in board, 'the status line names the board', board)
        else:
            rep.check('not reported' in board, 'firmware without the mode record: "board not reported"', board)
        rep.check('panel' in (await text('#stPanels') or ''), 'the panel count is shown', await text('#stPanels'))
        rep.note('panels', await text('#stPanels'))
        rep.note('mode', await text('#stMode'))
        rep.note('supply', await text('#stPower'))
        rep.note('controller load', await text('#stLoad'))
        rep.note('frame timing', await text('#stTiming'))
        rep.note('card', '%d patterns: %s' % (len(st['patterns']), ', '.join(x['name'] for x in st['patterns'][:12])))
        await shot('hw-01-connected.jpg')

        # ───────────── display ─────────────
        rep.head('Mode, range, all on, test frame (rows 7 to 10)')
        g = st['g'] or {}
        if g.get('range'):
            await set_value('#rangeSel', args.range)
            rep.note('range used for the display checks', args.range)
        else:
            rep.skip('brightness range', 'this firmware has no range (feature bit 14): the display is at full brightness')
        if st['mode']:
            before = st['mode']['selected']
            other = 1 if before != 1 else 0
            n0 = await log_len()
            if await set_value('#modeSel', other):
                await asyncio.sleep(1.5)
                now = await p.js(f'{ST}.mode && {ST}.mode.selected')
                rep.check(now == other, 'a mode change is read back from the controller', await text('#stMode'))
                await set_value('#modeSel', before)
                await asyncio.sleep(1.5)
                rep.check(await p.js(f'{ST}.mode && {ST}.mode.selected') == before, 'and the first mode is restored', await text('#stMode'))
                obs['mode_log'] = await log_since(n0)
            else:
                rep.skip('mode change', (await usable('#modeSel'))['why'])
        else:
            rep.skip('mode change', 'this firmware has no operating modes (feature bit 15)')

        async def display_running():
            # The mode record says so on new firmware; else there is no read-back.
            return await p.js(f'{ST}.mode ? {ST}.mode.running : null')

        n0 = await log_len()
        # Without the range feature the FIRMWARE picks the last byte of an all-on block, and
        # panel firmware that reads that byte as a range may show full power. Send it only
        # on a firmware commit that was checked by hand (--allon-sha).
        allon_ok = bool(g.get('range')) or (args.allon_sha and not fw.get('dirty') and str(fw.get('sha', '')).startswith(args.allon_sha))
        if not allon_ok:
            rep.skip('All on', 'firmware without ranges, and its commit %s is not the one named with --allon-sha' % fw.get('sha'))
        elif await act('#btnAllOn', 'All on'):
            await asyncio.sleep(1.6)
            bad = 'failed' in (await log_since(n0)).lower() or 'refused' in (await log_since(n0)).lower()
            rep.check(not bad, 'All on is accepted', await log_since(n0))
            r = await display_running()
            if r is not None:
                rep.check(r, 'the controller reports the display as running')
            obs['supply_all_on'] = await text('#stPower')
            rep.note('supply with all on', obs['supply_all_on'])
            await shot('hw-02-all-on.jpg')
        n0 = await log_len()
        if await act('#btnAllOff', 'All off'):
            await asyncio.sleep(1.6)
            rep.check('failed' not in (await log_since(n0)).lower(), 'All off is accepted', await log_since(n0))
            r = await display_running()
            if r is not None:
                rep.check(not r, 'the controller reports the display as stopped')
            rep.note('supply with all off', await text('#stPower'))
        for key in ('numbers', 'checker', 'gray'):
            n0 = await log_len()
            if not await set_value('#testSel', key):
                rep.skip('test frame ' + key, (await usable('#testSel'))['why'])
                continue
            if await act('#btnShowFrame', 'test frame ' + key):
                await asyncio.sleep(0.8)
                since = await log_since(n0)
                rep.check('Test frame' in since and 'failed' not in since.lower() and 'refused' not in since.lower(),
                          'test frame "%s" is accepted by the controller' % key, since)
        await act('#btnAllOff', 'All off after the test frames')
        await asyncio.sleep(0.5)

        # ───────────── patterns ─────────────
        rep.head('Patterns on the card (rows 11, 12)')
        pats = st['patterns']
        play_ok = False
        pick = None
        if pats and args.pattern:
            pick = pats[min(args.pattern, len(pats)) - 1]
        elif pats:
            # A pattern a protocol can name (its name without the X001_ prefix is unique on the
            # card), built for this controller's display size, small enough for a preview.
            import re
            logical = lambda nm: re.sub(r'^X\d{3}_', '', nm)  # noqa: E731
            names = [logical(x['name']) for x in pats]
            for cand in [x for x in pats if names.count(logical(x['name'])) == 1] + pats[:1]:
                await set_value('#patList', cand['index'])
                await wait_for(p, f"(()=>{{const q={ST}.patterns.find(x=>x.index==={cand['index']}); return q && q.info && !document.getElementById('patInfo').textContent.includes('Reading');}})()", 30, 0.2)
                ci = await p.js(f"(()=>{{const q={ST}.patterns.find(x=>x.index==={cand['index']}); return q && q.info ? {{rows:q.info.rows, cols:q.info.cols, text: document.getElementById('patInfo').textContent}} : null;}})()")
                fits = ci and ci['rows'] == fw.get('rows') and ci['cols'] == fw.get('cols') and 'No preview' not in ci['text']
                rep.note('card pattern %d %s' % (cand['index'], cand['name']), (ci or {}).get('text', 'no reply') + ('' if fits else '  (not used)'))
                if fits:
                    pick = cand
                    break
            pick = pick or pats[0]
        if not pick:
            rep.skip('pattern preview and play', 'the card lists no pattern')
        else:
            t0 = time.monotonic()
            await set_value('#patList', pick['index'])
            got = await wait_for(p, f"({ST}.pat && {ST}.pat.frames && {ST}.pat.frames.length > 0) || document.getElementById('patInfo').textContent.includes('No preview')", 60, 0.25)
            dt = time.monotonic() - t0
            info = await text('#patInfo')
            has_preview = bool(await p.js(f'!!({ST}.pat && {ST}.pat.frames && {ST}.pat.frames.length)'))
            if rep.check(got, 'the pattern "%s" is read through the session (%.1f s)' % (pick['name'], dt), info or await log_tail()):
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
                byte = args.range if g.get('range') else (pw or {}).get('stored')
                scale = 0.0 if byte is None or byte > 6 else 0.5 ** byte
                power = None if not pw else pw['lit'] * scale
                obs['pattern_power'] = {'byte': byte, 'lit_fraction': pw and pw['lit'], 'power_fraction': power}
                rep.note('light of this pattern', 'last byte %s, brightest frame is %.0f %% of all LEDs at their brightest: %.1f %% of full arena power'
                         % (byte, 100 * (pw or {'lit': 0})['lit'], 100 * (power or 0)))
                play_ok = power is not None and power <= args.max_power
                await set_value('#patRate', 20, 'input')
                n0 = await log_len()
                if not play_ok:
                    rep.skip('Play, hold and the protocol run', 'above the power limit of this pass (--max-power %.2f)' % args.max_power)
                elif await act('#btnPlay', 'Play'):
                    await asyncio.sleep(2.5)
                    since = await log_since(n0)
                    rep.check('failed' not in since.lower() and 'refused' not in since.lower(), 'Play is accepted', since)
                    r = await display_running()
                    if r is not None:
                        rep.check(r, 'the controller reports the display as running while the pattern plays')
                    rep.note('frame timing while playing', await text('#stTiming'))
                    await shot('hw-03-pattern.jpg')
                n0 = await log_len()
                if play_ok and await act('#btnShowOne', 'Show one frame'):
                    await asyncio.sleep(0.8)
                    if await act('#btnFrameNext', 'one frame forward'):
                        await asyncio.sleep(0.8)
                        rep.note('held frame, as the page reads it back', await text('#patFrameNote'))
                    since = await log_since(n0)
                    rep.check('failed' not in since.lower() and 'refused' not in since.lower(), 'holding and stepping a frame is accepted', since)
                await act('#btnAllOff', 'All off after the pattern')
                await asyncio.sleep(0.5)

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
        if await act('#btnQwScan', 'Qwiic scan'):
            await asyncio.sleep(3.0)
            since = await log_since(n0)
            rep.check('failed' not in since.lower(), 'the Qwiic scan is answered', since)
            rep.note('Qwiic', '%s %s' % (await text('#qwNote'), ' / '.join(ln for ln in since.split('\n') if 'Qwiic:' in ln)))
            rep.note('Qwiic sensors listed', await text('#qwList'))
        await shot('hw-04-inputs.jpg')

        # ───────────── outputs (opt-in) ─────────────
        rep.head('Outputs on the BNCs (rows 13 to 16)')
        if args.ao:
            ao_before = await text('#aoNow')
            n0 = await log_len()
            await set_value('#aoMv', args.ao, 'input')
            if await act('#btnAoSet', 'Analog Out'):
                await asyncio.sleep(0.8)
                now = await text('#aoNow')
                import re
                got = re.search(r'(-?\d+) mV', now or '')
                # the controller reports the level its 12-bit converter holds: a few mV off is right
                rep.check(got and abs(int(got.group(1)) - args.ao) <= 5, 'Analog Out %d mV is read back (within 5 mV)' % args.ao, now)
                rep.note('Analog Out as the controller reports it', now)
                await asyncio.sleep(1.2)
                rep.note('Analog In 1 / 2 with Analog Out at %d mV' % args.ao, '%s / %s' % (await text('#ai1Val'), await text('#ai2Val')))
                rep.note('Analog Out before', ao_before)
                m = re.search(r'(-?\d+) mV', ao_before or '')
                if m:
                    await set_value('#aoMv', int(m.group(1)), 'input')
                    await act('#btnAoSet', 'Analog Out back to its level')
                    await asyncio.sleep(0.8)
                    rep.check(('%s mV' % m.group(1)) in await text('#aoNow'), 'Analog Out is put back to %s mV' % m.group(1), await text('#aoNow'))
        else:
            rep.skip('Analog Out', 'not asked for (--ao MV)')
        if args.dio:
            for n in sorted(set(int(c) for c in args.dio if c in '12')):
                role_before = await p.js(f"document.getElementById('d{n}Role').value")
                if not await set_value(f'#d{n}Role', 'out_programmable'):
                    rep.skip(f'Digital IO {n}', (await usable(f'#d{n}Role'))['why'])
                    continue
                await asyncio.sleep(0.5)
                n0 = await log_len()
                if await act(f'#btnD{n}High', f'Digital IO {n} HIGH'):
                    await asyncio.sleep(0.5)
                    hi = await text(f'#d{n}Now')
                    await act(f'#btnD{n}Low', f'Digital IO {n} LOW')
                    await asyncio.sleep(0.5)
                    lo = await text(f'#d{n}Now')
                    since = await log_since(n0)
                    rep.check('failed' not in since.lower() and 'refused' not in since.lower(),
                              f'Digital IO {n}: Output, HIGH then LOW are accepted', since)
                    rep.note(f'Digital IO {n} read back', 'after HIGH: %s; after LOW: %s' % (hi, lo))
                await set_value(f'#d{n}Role', role_before)
                await asyncio.sleep(0.5)
                rep.note(f'Digital IO {n} role put back to "{role_before}"', await text(f'#d{n}Now'))
        else:
            rep.skip('Digital IO 1 and 2', 'not asked for (--dio 1, --dio 2 or --dio 12)')
        if args.d34:
            if await set_value('#d34Mode', 'outputs'):
                await asyncio.sleep(0.6)
                n0 = await log_len()
                await act('#btnD3High', 'Digital IO 3 HIGH')
                await asyncio.sleep(0.4)
                await act('#btnD3Low', 'Digital IO 3 LOW')
                if await act('#btnPwmSet', 'PWM'):
                    await asyncio.sleep(0.6)
                    rep.note('PWM read back', await text('#pwmNow'))
                since = await log_since(n0)
                rep.check('failed' not in since.lower() and 'refused' not in since.lower(), 'Digital IO 3 / 4 as outputs are accepted', since)
            else:
                rep.skip('Digital IO 3 and 4', (await usable('#d34Mode'))['why'])
        else:
            rep.skip('Digital IO 3 and 4, PWM', 'not asked for (--d34)')

        # ───────────── Stop ─────────────
        rep.head('Stop (row 6)')
        n0 = await log_len()
        await click('#btnStop')
        await asyncio.sleep(1.5)
        since = await log_since(n0)
        rep.check('failed' not in since.lower(), 'STOP is acknowledged', since)
        rep.note('log after STOP', ' / '.join(since.strip().split('\n')[-4:]))
        r = await display_running()
        if r is not None:
            rep.check(not r, 'the controller reports the display as stopped after STOP')
        rep.note('Analog Out after STOP, as the controller reports it', await text('#aoNow'))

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
            if cells:
                await p.js("document.querySelector('#panelGrid .pcell:not(.absent)').click(); true")
                await asyncio.sleep(0.3)
                rep.note('one panel', await text('#panelDetail'))
            await shot('hw-05-panels.jpg')
            if args.windows:
                first = await p.js(f'(()=>{{const x={ST}.panels.find(q=>q && q.identity); return x ? x.panel : null;}})()')
                if first is None:
                    rep.skip('window-table test', 'no panel reported its identity')
                else:
                    await set_value('#winPanels', str(first), 'input')
                    n0 = await log_len()
                    if await act('#btnWinApply', 'window table: Apply'):
                        await wait_for(p, f'!{ST}.busy', 30, 0.25)
                        rep.note('Apply on panel %s' % first, await text('#winNote'))
                        await act('#btnWinRevert', 'window table: Revert')
                        await wait_for(p, f'!{ST}.busy', 30, 0.25)
                        since = await log_since(n0)
                        rep.check('failed' not in since.lower(), 'Apply and Revert on panel %s are accepted' % first, since)
                        rep.note('after Revert', await text('#winNote'))
            else:
                rep.skip('window-table test', 'not asked for (--windows)')

        # ───────────── protocol run ─────────────
        rep.head('Protocol run (rows 22, 23)')
        if not pats or not play_ok:
            rep.skip('protocol run', 'the card lists no pattern' if not pats else 'the pattern was not played (see above)')
        else:
            a = bpat = pick  # both trials use the pattern whose light was checked
            import re as _re
            base = _re.sub(r'^X\d{3}_', '', a['name'])
            same = sum(1 for x in pats if _re.sub(r'^X\d{3}_', '', x['name']) == base)
            # A name that several files on the card share cannot be used: the page refuses it.
            # Then the protocol names the card index (pattern_ID) and a name the card does not have.
            pname = a['name'].replace('.pat', '') if same == 1 else 'by_card_index_%d' % a['index']
            if same > 1:
                rep.note('protocol addresses the pattern by its card index', '%d files on the card are named %s' % (same, base))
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
                    await asyncio.sleep(1.5)
                    await shot('hw-06-run.jpg')
                    done = await wait_for(p, "!window.G6Studio.session.running", 30, 0.25)
                    await asyncio.sleep(0.8)
                    note = await text('#runNote')
                    rep.check(done and note.startswith('Run finished'), 'the run finishes', note)
                    since = await log_since(n0)
                    bad = [ln for ln in since.split('\n') if 'rejected' in ln or 'refused' in ln or 'failed' in ln.lower()]
                    rep.check('Step 1 of' in since and not bad and 'error(s)' not in note, 'each step is in the log, none was refused', ' / '.join(bad) or note)
                    rep.note('run result', note)
                    r = await display_running()
                    if r is not None:
                        rep.check(not r, 'the display is stopped after the run')
                    rep.note('frame timing after the run', await text('#stTiming'))

        # ───────────── end state ─────────────
        rep.head('End: Stop, errors, disconnect')
        n0 = await log_len()
        await click('#btnStop')
        await asyncio.sleep(1.5)
        since = await log_since(n0)
        clean = rep.check('failed' not in since.lower() and bridge.lost is None, 'the final STOP is acknowledged', since)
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
    except Exception as e:  # noqa: BLE001 — report it, then leave the arena dark
        rep.check(False, 'the pass ended early', repr(e)[:600])
        try:
            with open(os.path.join(out, 'page-log.txt'), 'w') as f:
                f.write(await p.js("document.getElementById('log').innerText"))
            await p.shot(os.path.join(out, 'hw-99-ended-early.jpg'))
        except Exception:  # noqa: BLE001
            pass
    finally:
        if b:
            try:
                p.task.cancel()
            except Exception:  # noqa: BLE001
                pass
            b.close()
        await asyncio.sleep(0.3)
        if connected and not clean and bridge.lost is None:
            reply = await bridge.direct_stop()
            rep.note('the script sent Stop itself', 'reply bytes: ' + (reply.hex(' ') or 'none'))
        ws_server.close()
        await dev.close()
        if server:
            server.shutdown()
        shutil.rmtree(profile, ignore_errors=True)
        obs['bytes_to_controller'] = trace.tx
        obs['bytes_from_controller'] = trace.rx
        obs['finished'] = time.strftime('%Y-%m-%d %H:%M:%S')
        trace.close()
        with open(os.path.join(out, 'observations.json'), 'w') as f:
            json.dump(obs, f, indent=1, default=str)
        with open(os.path.join(out, 'report.md'), 'w') as f:
            f.write(rep.markdown('G6 Studio hardware pass, ' + obs['started'],
                                 'Device: `%s`. Page: `g6_studio.html` in headless Chrome through the serial bridge of '
                                 '`scripts/studio-smoke/g6_studio_hw.py` (not Chrome\'s own Web Serial).' % args.device))
    print('\n=== Summary ===\n%d passed, %d failed, %d skipped · files in %s' % (rep.count('ok'), rep.count('fail'), rep.count('skip'), out))
    return 1 if rep.count('fail') else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--device', required=True, help='serial device of the controller, or "sim" for the simulated controller')
    ap.add_argument('--out', required=True, help='directory for the report, the screenshots and the wire trace')
    ap.add_argument('--range', type=int, default=3, help='brightness range for the display checks, 0 to 6 (default 3; needs firmware with ranges)')
    ap.add_argument('--pattern', type=int, default=0, help='card index of the pattern to preview and play (default: the first one a protocol can name that fits the controller)')
    ap.add_argument('--listen', type=float, default=5.0, help='seconds to watch the inputs (default 5)')
    ap.add_argument('--connect-timeout', type=float, default=130.0, help='seconds to wait for the controller to be ready (default 130)')
    ap.add_argument('--ao', type=int, default=0, metavar='MV', help='set Analog Out to MV millivolts (off by default)')
    ap.add_argument('--dio', default='', metavar='PORTS', help='drive these of Digital IO 1 and 2 as outputs: 1, 2 or 12 (off by default)')
    ap.add_argument('--allon-sha', default='', metavar='SHA', help='on firmware WITHOUT ranges, send All on only when the firmware commit starts with SHA')
    ap.add_argument('--max-power', type=float, default=0.25, help='do not play a pattern above this fraction of full arena power (default 0.25)')
    ap.add_argument('--d34', action='store_true', help='switch Digital IO 3 / 4 to outputs and set PWM (off by default)')
    ap.add_argument('--windows', action='store_true', help='apply and revert a session-only window table on one panel (off by default)')
    ap.add_argument('--chrome', help='Chrome/Edge executable (default: auto-detect or $CHROME)')
    sys.exit(asyncio.run(run(ap.parse_args())))


if __name__ == '__main__':
    main()
