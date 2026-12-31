"""G6 Studio hardware pass: the serial device and the bridge to the page.

The serial device (or the simulated controller as a process), the wire trace, and the
`Bridge` that carries the page's `navigator.serial` over a localhost WebSocket, with the
guard between the page and the device. The pass is `g6_studio_hw.py`.
"""
import asyncio
import os
import queue
import shutil
import subprocess
import threading
import time

import websockets

from g6_studio_hw_guard import STOP, Frames, HeldBack

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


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

    rechecks = True  # `write` asks `recheck` again while the device has taken no byte

    async def write(self, data, timeout=3.0, recheck=None):
        """All of `data`, or TimeoutError when the device takes no byte for `timeout` s.
        `recheck()` → a reason: asked each time the device takes nothing and no byte of
        the request is out yet; with a reason the request is not written (HeldBack)."""
        view = memoryview(bytes(data))
        total = len(view)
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
                # The event loop ran meanwhile, and a reply may have ended what this request
                # needs. With no byte out it can still be held back whole.
                why = recheck() if recheck is not None and len(view) == total else None
                if why:
                    raise HeldBack(why) from None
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
                        elif self.guard and await self._grant_ended(frame):
                            # Let through when it was judged, and a reply of the controller has
                            # ended the grant it needs since then.
                            self.blocked = True
                            self.trace.line('!!', 'NOT FORWARDED, %s: %s' % (self.guard.closed, frame[:32].hex(' ')))
                            self.violation.set()
                        elif self.blocked:
                            # The script took the port while this request waited for a reply.
                            self.dropped += 1
                            self.trace.line('--', 'a request of the page (%d bytes) is dropped: the script took the port while it waited' % len(frame))
                        else:
                            if tag is not None:
                                self.guard.sent(tag)  # counted before it is written: an attempt counts
                            self.trace.line('tx', frame)
                            try:
                                if self.guard and getattr(self.dev, 'rechecks', False):
                                    await self.dev.write(frame, recheck=lambda f=frame: self.guard.at_write(f))
                                else:
                                    await self.dev.write(frame)
                            except HeldBack as e:
                                # The device had taken no byte of it, and its grant ended meanwhile.
                                if tag is not None:
                                    self.guard.unsent(tag)
                                self.blocked = True
                                self.trace.line('!!', 'NOT WRITTEN, %s: %s' % (e, frame[:32].hex(' ')))
                                self.violation.set()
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

    async def _grant_ended(self, frame):
        """At the moment a request of the page is written: wait (1 s at most) for the reply
        to a read of the other side that is under way, then ask the guard again."""
        op = self.guard.waits_for(frame)
        if op is not None:
            end = time.monotonic() + 1.0
            while self.guard.open.get(op) and time.monotonic() < end:
                await asyncio.sleep(0.005)
        return self.guard.at_write(frame)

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
