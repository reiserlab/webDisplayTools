"""G6 Studio hardware pass: the serial device and the bridge to the page.

The serial device (or the simulated controller as a process), the wire trace, and the
`Bridge` that carries the page's `navigator.serial` over a localhost WebSocket, with the
guard between the page and the device. The pass is `g6_studio_hw.py`.
"""
import asyncio
import collections
import os
import queue
import random
import shutil
import subprocess
import threading
import time

import websockets

import g6_studio_hw_frame as wire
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
// Digital IO 1 and 2 are trigger inputs, as the bench controller was found on 2026-12-30 and
// since 2027-01-01 02:06 (a program had left Digital IO 1 an input). G6_SIM_DIO1_OUT=1: the
// roles after a start of the firmware (Digital IO 1 an output driving low), as the bench
// controller was found on 2026-12-31; for a test of the pass's --d34-free.
const dioRoles = process.env.G6_SIM_DIO1_OUT === '1' ? [2, 1] : [1, 1];
const ctl = Sim.createController({ rows: 4, cols: 10, patterns: Sim.defaultPatterns(PatEncoder, 4, 10), absent, tee: true, dioLoop: true, dioRoles });
// The wire form is the simulated controller's business (js/g6-studio-frame.js), not this script's.
const stream = Sim.byteStream(ctl);
process.stdin.on('data', (chunk) => {
    for (const out of stream.feed(chunk)) if (out.bytes.length) process.stdout.write(Buffer.from(out.bytes));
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
        self.halted = False  # set by the watchdog thread before it writes Stop itself (`halt`)
        self.wlock = threading.Lock()  # held for "is it halted?" and the write that follows, as one step
        self.part_out = False  # a part of a request is out, and its rest is not (set with each write that left a rest)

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
        """What the device has sent, to `on_data`. → the number of bytes (0: nothing is
        waiting)."""
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return 0
        except OSError as e:
            asyncio.get_event_loop().remove_reader(self.fd)
            if self.on_data:
                self.on_data(None, e)
            return 0
        if data and self.on_data:
            self.on_data(data, None)
        return len(data)

    def _take_in(self):
        """What the device has sent and the event loop has not yet read, now (up to 64
        reads: a device that never stops sending must not hold up the event loop)."""
        for _ in range(64):
            if not self._readable():
                break

    def flush_input(self):
        import termios
        termios.tcflush(self.fd, termios.TCIFLUSH)

    def halt(self):
        """Called by the watchdog thread before it writes Stop itself: from here on the
        event loop writes nothing more to the device. The latch is set under the lock
        that `write` holds for its check and the system call after it, so a write that
        has passed the check is over before this returns. (A lock that is not free
        within 0.5 s does not keep the watchdog from its Stop: the latch is set all the
        same.)

        → seconds the watchdog must wait before it writes: none (0.0). When a part of
        a request is out, the marker of the Stop frame ends that unfinished frame (wire
        format, reading rule 1: a marker always starts a new frame), and the Stop runs
        at once. What the system took of that part and has not yet given to the device
        is thrown away all the same (`_drop_unsent`): bytes of a request that was given
        up are not meant to reach the controller."""
        got = self.wlock.acquire(timeout=0.5)
        self.halted = True
        if self.part_out:
            self._drop_unsent()
        if got:
            self.wlock.release()
        return 0.0

    def _put(self, view):
        """One write to the device, unless the watchdog has taken it. → bytes taken."""
        with self.wlock:
            if self.halted:
                raise RuntimeError('the watchdog has taken the serial device: nothing more is written')
            n = self._sys_write(view)
            self.part_out = n < len(view)
            return n

    def _sys_write(self, view):
        return os.write(self.fd, view)

    rechecks = True  # `write` asks `recheck` again while the device has taken no byte
    PART_STALL = 0.15  # s without a byte taken, with a part of a request out, after which the rest is not sent

    async def write(self, data, timeout=3.0, recheck=None, sent=None, abandon=None):
        """All of `data`, or TimeoutError when the device takes no byte for `timeout` s.

        Before EVERY attempt to write (the first byte, and each further part when the
        device took only a part): everything the device has already sent is read.
        Bytes that wait in the serial input queue came before this request was out
        whole, whatever the event loop has seen of them, so they are read while the
        request is not yet open, and are not taken for its answer. Before the first
        byte `recheck()` is asked too (→ a reason: the request is not written,
        HeldBack, and no byte of it is out).

        With a part of the request out, the rest must follow without a pause of
        `PART_STALL`, whatever the pause comes from (a device that takes no byte, or
        this process not running). The controller would wait for the rest as long as it
        must (no reading rule has a time in it), and a rest that came late would finish
        the request: it would run at a moment nobody chose. So this is asked before
        every further attempt; after such a pause the rest is NOT sent (TimeoutError),
        and the marker of the next request ends the unfinished one, which never runs.
        The pause is counted from BEFORE the write that took
        the last bytes, so a stop of this process right after that write counts too.
        `abandon()` is asked before every further attempt as well (→ a reason: the rest
        is not sent, TimeoutError): for a request under the output rule, whose pass no
        longer holds when the controller has sent something meanwhile.

        `sent()` is called right after the device has taken the last byte, before
        anything else is read and before the event loop runs again: from then on a
        reply can be the answer. After the watchdog thread has taken the device
        (`halt`) nothing is written: that is asked together with each write (`_put`)."""
        view = memoryview(bytes(data))
        total = len(view)
        end = time.monotonic() + timeout
        last = time.monotonic() + max(10.0, 3 * timeout)  # a device that takes a byte now and then
        mark = None  # when the device took the last bytes so far
        while view:
            if self.halted:  # (asked again, under the lock, with each write: `_put`)
                raise RuntimeError('the watchdog has taken the serial device: nothing more is written')
            self._take_in()
            if len(view) == total:
                why = recheck() if recheck is not None else None
                if why:
                    raise HeldBack(why)
            elif time.monotonic() - mark > self.PART_STALL:
                self._drop_unsent()
                raise TimeoutError('%.2f s passed with %d of %d bytes of a request out (the limit is %.2f s): the rest is not sent '
                                   '(the next request ends the unfinished one, and it never runs)'
                                   % (time.monotonic() - mark, total - len(view), total, self.PART_STALL))
            else:
                why = abandon() if abandon is not None else None
                if why:
                    self._drop_unsent()
                    raise TimeoutError('with %d of %d bytes of a request out: %s. The rest is not sent (the next request ends the unfinished one, and it never runs)'
                                       % (total - len(view), total, why))
            try:
                before = time.monotonic()
                n = self._put(view)
                view = view[n:]
                mark = before  # (not the time after the write: a stop of this process in between must count)
                end = time.monotonic() + timeout
            except BlockingIOError:
                if len(view) == total and time.monotonic() > end:
                    raise TimeoutError('the serial device took no byte for %.1f s' % timeout) from None
                await asyncio.sleep(0.002)
            if view and time.monotonic() > last:
                if len(view) != total:
                    self._drop_unsent()
                raise TimeoutError('the serial device took the bytes too slowly')
        self.part_out = False
        if sent is not None:
            sent()

    def _drop_unsent(self):
        """Bytes the system took and has not yet given to the device are thrown away
        (as far as the system does that): they are the middle of a request that is
        given up."""
        try:
            import termios
            termios.tcflush(self.fd, termios.TCOFLUSH)
        except Exception:  # noqa: BLE001 — not a terminal (a pipe in a test), or the device is gone
            pass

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


class Asked:
    """One request the device has taken whole: its opcode, the request number it was
    written with, the number the page gave it (None: a request of the script or of the
    bridge), how many bytes the controller had sent when the device had taken its last
    byte (`rx_at`), and the reply that answered it. A reply is the answer when its
    request number and its opcode are both this request's (the controller answers in the
    order it is asked, so it is the oldest open one) and its first byte came after
    `rx_at`."""
    __slots__ = ('op', 'req_no', 'page_no', 'rx_at', 'reply', 'proof')

    def __init__(self, op, req_no, page_no=None):
        self.op, self.req_no, self.page_no, self.rx_at, self.reply = op, req_no, page_no, None, None
        self.proof = False  # its number was no earlier request's with this opcode in this pass (`Bridge._write`)


# How the bridge tells the answer to its own read of the other side (`Bridge._gate`):
# 'request-number' = by the request number and the opcode of the reply frame, with nothing
# else from the controller around it. (Before the command frame it was 'order': the
# next reply on a silent wire, which an old reply could stand in for.)
OUTPUT_RULE = 'request-number' if wire.HAS_REQUEST_NUMBER else 'order'
# Points of that rule a review left open, a sentence each. While there is one, a pass
# makes no digital port an output on a real controller with nobody at the arena
# (`outputs_without_person` in g6_studio_hw.py).
# Taken out on 2026-12-31: "no pass has run against a controller that speaks the command
# frame". A plain pass ran at 14:15 on the new-frame build 5f83de0 (run 11 of the feature
# table: 105 passed, 0 failed, every reply matched by number and opcode).
# Taken out on 2026-12-31 15:14, on Michael's yes: "the review of 2026-12-31 said that a
# plain pass does not show the rule under faults (the controller can restart or change
# state between the read of the other side and the output request), and asked that a
# person stays until the controller itself refuses two outputs on one cable or the test
# wiring has a fixed direction". Asked "May the hardware pass drive Digital IO 1 to 4 as
# outputs through the loop cables with nobody at the arena?", he answered "Yes, allow it".
# The review's point is not disproved: the risk it names is accepted, not removed.
OUTPUT_RULE_OPEN = ()


class Bridge:
    """One WebSocket client at a time <-> the device, with a wire trace.

    Two writers exist: the page (through the WebSocket) and this script (`direct`). They
    never write at the same time (`lock`). Every request of the page passes the `guard`
    first; one it does not allow is not forwarded, `violation` is set, and from that
    moment nothing the page writes reaches the device. The same holds once the script
    has taken the port (`take`); a new connection of the page is refused then. Only a
    client that knows the `token` of this run (it is in the address the page is given)
    is taken as the page.

    Every request to the device goes out through `_write`, in one order, each with a
    request number, and the bridge keeps that order (`asked`). The numbers on the
    device's side are the bridge's, not the page's: 1 to 127, one more for each
    request, from a random start, for the ordinary requests of the page; and 128 to 255,
    each number once with one opcode in a pass, for the requests whose answer the pass
    rests on (see ORDINARY_MAX and ONCE_OPS: the reads of the other side the bridge
    makes itself for the output rule, every request of the script, and Stop and a trial
    of the page). The page's own number is put back into the reply the page gets. A request is open from the moment
    the device has taken its last byte. A reply is the answer to a request when it
    carries that request's number AND its opcode, the request is the oldest open one
    (the controller answers in the order it is asked, one reply a request), and its
    first byte came after the device had taken the request. A frame that answers no
    open request and no request that was answered a short while ago is dropped, as the
    wire format says (the late answer to a request that was given up, a frame the
    controller sends unasked): it is counted and written to the trace (`stale`), and
    neither the guard nor the output rule nor the script ever sees it. What means that
    replies can no longer be matched to requests (`order_lost`, for the rest of the
    pass; the guard is told, and it ends every grant and trial): a reply that answers
    an open request that is not the oldest one (it is still given to whoever asked,
    and the older requests are no longer waited for: one reply that never comes must
    not leave the page without replies for the rest of the pass), a second reply to a
    request that was already answered (which of the two is the answer is not known), a
    reply with the number of an earlier read of the bridge's own, bytes that are no
    frame or have a wrong check sum (`noise`: what the controller said in them is not
    known), a write the device took only a part of, a request of the script without a
    reply, a stream that had to be read afresh.

    A request that makes a digital port an output or drives it reaches the device on
    one path only, whoever sends it (the page, or this script at the end of the pass):
    `_gate` reads the other side and gives a pass for that one request, and `_write`
    writes it only with that pass, and only while nothing has come from the controller
    since. See both."""

    HELD = 'held back by the output rule: '  # the start of the reason when the output rule kept a request from the device
    TAKEN = 'the script took the port'       # for a request of the page: it is dropped, not held back
    GATE_QUIET = 2.0   # s to wait for the replies to earlier requests before a read of the bridge's own
    GATE_REPLY = 1.5   # s to wait for the reply to that read
    GATE_SETTLE = 0.05  # s without a byte before that read, and after its reply (the controller answers within a few ms)
    PAGE_WAIT = 0.4    # s after a request of the page came in within which the output rule lets it reach the device (the page gives a request up after 0.5 s)
    GONE = 'the page closed its port'        # for an output request of the page that still waited: it is dropped, not held back
    # Request numbers. An ordinary request of the page gets one of 1 to ORDINARY_MAX, one
    # up a request, so the 128th has the number of the first again. A request whose answer
    # the pass rests on gets one of the numbers above, and no number twice with one opcode
    # in a pass: a reply that is taken as its answer cannot be the answer to any earlier
    # request, however many requests lie between, and not a second copy of an earlier
    # answer either (with one sequence the 128th request had the number of the first
    # again: an old "no display is running", or an old acknowledgment of a trial, with
    # that number read as the answer when the real one did not come; review of
    # 2026-12-31). These are: the bridge's own reads of the other side (`_gate`), every
    # request of the script itself (`direct`: the Stop at the end and the reads that
    # confirm it, what is put back), and of the page's requests those in ONCE_OPS. With
    # none left the request is not written. Stop alone still is, with an ordinary number,
    # and its acknowledgment then proves nothing: the guard does not count it.
    # The last STOP_RESERVE numbers of Stop are the script's: the page cannot use them
    # up, so the Stop at the end of the pass, and what the end reads and puts back after
    # it, always has a number of its own. A Stop of the page beyond its share goes out
    # with an ordinary number and ENDS THE PASS (`stops_spent`, `violation`); replies stay
    # in step, so the end can do its work. Only when the script itself has no number
    # left do replies count as out of step.
    # The same holds for every other opcode, with END_RESERVE: while the page has the port
    # (until `take`), the last END_RESERVE numbers of an opcode are not given out, whoever
    # asks (the page's trials and frame positions, a protected read, the bridge's own reads
    # of the other side before a request of the page). They are for the end of the pass:
    # to put a digital port back as an output the script reads the other side first, and
    # that read needs a number of its own. (Before, a page that used all 128 numbers of
    # 0xAF left none for it, and the port was not put back. Review of 2027-01-01.)
    # `protect(op)`: the next request of the page with that opcode gets a number of its
    # own too (the read of the mode record the pass is armed on).
    # What stays as it is: every other request of the page (the status reads above all)
    # goes round 1 to 127. A second copy of an old reply to one of those, with the real
    # one missing, would be read as the answer. The wire format has 8 bits for the
    # number; see the feature table, "what the request number does not rule out".
    ORDINARY_MAX = 127
    OWN_NUMBERS = 255 - ORDINARY_MAX
    STOP_RESERVE = 32
    END_RESERVE = 16
    # Stop; a trial (a frame position may follow its acknowledgment); a frame position (a
    # refused one ends the trial, so an old acknowledgment in its place would keep it live)
    ONCE_OPS = frozenset((0x30, 0x08, 0x70))
    INBOX_MAX = 64     # messages of the page that may wait for the device (the page sends one request and waits for its reply)
    MSG_MAX = 16       # requests in one message of the page (the page writes one a message)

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
        self.next_no = random.randrange(1, self.ORDINARY_MAX + 1)  # the number the next ORDINARY request of the page gets (1 to ORDINARY_MAX, round and round)
        self.own_from = random.randrange(self.OWN_NUMBERS)  # where the numbers above ORDINARY_MAX start (the same place for every opcode)
        self.own_used = {}      # opcode → how many numbers of their own requests with this opcode have used up (bridge reads, script requests, ONCE_OPS, protected)
        self.no_reply = 0       # requests that got no reply: the controller answered a later one
        self.last_no = None     # the request number of the last request written to the device
        self.answered = collections.deque(maxlen=64)  # the numbers (1 to ORDINARY_MAX) of the last requests that got their reply
        self.own_answered = set()  # (opcode, number) of every request with a number of its own that got its reply
        self.gate_nos = set()      # (opcode, number) of every read of the other side the bridge made itself
        self.protected = set()     # opcodes whose next request of the page gets a number of its own (`protect`)
        self.stops_spent = None    # why, when the page has sent more Stops than it has numbers for: the pass ends
        self.stale = 0          # replies dropped because they answer no open request (another number, or another opcode)
        self.noise = 0          # bytes of the controller that were no frame, as far as they were traced
        self.unasked = 0        # frames the controller sent unasked (request number 0: debug text): traced, and no reply
        self.frames = []  # reply frames since the script's last request
        self.asked = collections.deque()  # the requests (`Asked`) the device has taken whole and that have no reply yet, oldest first
        self.rx_bytes = 0       # bytes read from the device so far
        self.passed = None      # (request, rx_bytes): `_gate` let this one request through when the device had sent this much
        self.direct_state = None  # how the last `direct` ended: 'ok', 'refused', 'no reply', 'write failed', 'held'
        self.order_lost = None  # why replies can no longer be matched to requests (None: they can). It stays for the rest of the pass: the output rule is closed
        self.unsynced = False   # replies are not in step with requests now; `_boundary` starts afresh after a pause (for the script's own requests only)
        self.own = None         # a list while the bridge waits for the reply to a read of its own: the frames go there, not to the page
        self.own_reads = 0      # reads of the other side the bridge made itself (`_gate`)
        self.lost_at = 0.0      # when replies last went out of step (`_lose_order`): the pause of a fresh start counts from there
        self.lose_count = 0     # how often that happened (the end of the pass asks whether it did after its reading of the display)
        self.out_last = None    # when the last request under the output rule was written whole
        self.out_doubt = asyncio.Event()  # replies went out of step within OUT_DOUBT after such a request: the pass ends
        self.out_doubt_why = None
        self.page_gone = False  # the page's connection has ended: of what it sent before, only a Stop is still written
        self.gone_dropped = 0   # requests dropped for that reason (they are counted in `dropped` too)
        self.part_came = None   # when the first bytes of a request of the page came that is not yet whole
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
        base = self.rx_bytes - self.rx.partial  # the place in the stream of the first byte that is not yet read as a frame
        self.rx_bytes += len(data)
        self.trace.line('rx', data)
        # A reply is the answer to a request when its request number and its opcode are
        # that request's, and its first byte came after the device had taken the request
        # whole (a frame that began before that was not caused by it, whatever its number).
        # A frame that answers nothing is dropped here (wire format, section 2): it is
        # proof of nothing. The guard, the output rule and the script see the answers only.
        got, to_page, gone, weak = [], b'', [], set()
        for reply in self.rx.feed(data):
            echo, first = reply[1], self.asked[0] if self.asked else None
            mine = first is not None and first.op == echo and first.req_no == reply.req_no
            later = None if mine else next((t for t in self.asked if t.op == echo and t.req_no == reply.req_no), None)
            if mine and base + reply.at >= first.rx_at:
                self.asked.popleft().reply = reply
                self._answered(echo, reply.req_no)
                got.append(reply)
                if not first.proof:
                    weak.add(len(got) - 1)
                if first.page_no is not None:
                    to_page += wire.reply_to_wire(reply[0], echo, reply[2], first.page_no)  # with the number the page gave its request
            elif mine:
                self.stale += 1
                self.trace.line('..', 'dropped a reply with the number and opcode of the open request (number %d, opcode 0x%02X) whose first byte came before the device '
                                'had taken that request: it is not its answer' % (reply.req_no, echo))
            elif later is not None and base + reply.at >= later.rx_at:
                # The controller answers in the order it is asked, so the requests before
                # this one will get no reply (the controller did not read one as a frame,
                # or its reply was lost). The output rule is closed for the rest of the
                # pass, and nothing is armed or granted any more (`_lose_order`). But the
                # reply is the answer to ITS request (its number, its opcode, after the
                # device had taken it), and whoever asked gets it: the requests without a
                # reply are no longer waited for. (Before, they stayed in front for good,
                # and the page got no reply to anything it asked after them.)
                self._lose_order('a reply (request number %d, opcode 0x%02X) answers an open request that is not the oldest one (0x%02X)'
                                 % (reply.req_no, echo, self.asked[0].op))
                while self.asked[0] is not later:
                    lost = self.asked.popleft()
                    self.no_reply += 1
                    self.trace.line('..', 'no reply came to the request with the number %d (opcode 0x%02X), and a later one is answered: it is no longer waited for'
                                    % (lost.req_no, lost.op))
                    if lost.page_no is not None:
                        gone.append((len(got), lost.op))  # for the guard, in the order of the wire
                self.asked.popleft().reply = reply
                self._answered(echo, reply.req_no)
                got.append(reply)
                if not later.proof:
                    weak.add(len(got) - 1)
                if later.page_no is not None:
                    to_page += wire.reply_to_wire(reply[0], echo, reply[2], later.page_no)
            elif later is not None:
                self._lose_order('a reply (request number %d, opcode 0x%02X) has the number of an open request that is not the oldest one (0x%02X), and its first byte '
                                 'came before the device had taken that request' % (reply.req_no, echo, self.asked[0].op))
            elif self._was_answered(echo, reply.req_no):
                # Two replies with one request number: one of them is not the controller's
                # answer to that request, and the first one was taken. (A number of 128
                # and above belongs to one request with this opcode in the whole pass, so
                # a second copy of its answer is known as one however late it comes.)
                self._lose_order('a second reply came with the number of a request that was already answered (request number %d, opcode 0x%02X): '
                                 'which of the two is the answer is not known' % (reply.req_no, echo))
            elif self._own_had(echo, reply.req_no):
                # A number the bridge used for a read of the other side, and that read is
                # not open: it was given up. Whatever this is, a reply about the other
                # side is on the wire that nobody asked for now. (The late answer to a
                # request of the script or of the page that was given up is dropped
                # below, as the wire format says: it is the answer to nothing open.)
                self._lose_order('a reply came with the number of a read of the other side the bridge made earlier in this pass (request number %d, opcode 0x%02X), '
                                 'and that read is not open: what it is the answer to is not known' % (reply.req_no, echo))
            else:
                self.stale += 1
                self.trace.line('..', 'dropped a reply that answers no open request: request number %d, opcode 0x%02X, status %d (%s)'
                                % (reply.req_no, echo, reply[0],
                                   'open: number %d, opcode 0x%02X' % (self.asked[0].req_no, self.asked[0].op) if self.asked else 'none is open'))
        for kind, body in self.rx.unasked:
            self.unasked += 1
            self.trace.line('..', 'a frame the controller sent unasked (kind 0x%02X): %s' % (kind, bytes(body[:120]).decode('utf-8', 'replace') if kind == 0x01 else bytes(body[:32]).hex(' ')))
            to_page += wire.build_frame(wire.UNASKED, kind, body)
        self.rx.unasked.clear()
        if self.rx.stray != self.noise:
            n, self.noise = self.rx.stray - self.noise, self.rx.stray
            self.trace.line('..', '%d byte(s) from the controller were no frame (%d with a wrong check sum so far): dropped' % (n, self.rx.bad_sums))
            # What the controller said in them is not known: a refusal (which ends a
            # trial), a record about a port. Nothing is armed, granted or shown on it.
            self._lose_order('the controller sent %d byte(s) that are no frame, or a frame with a wrong check sum: what it said in them is not known' % n)
        if self.guard:
            for k, (status, echo, payload) in enumerate(got):
                for _, op in (g for g in gone if g[0] == k):
                    self.guard.no_reply(op)
                self.guard.reply(status, echo, payload, proof=k not in weak)
            for _, op in (g for g in gone if g[0] >= len(got)):
                self.guard.no_reply(op)
        if self.own is not None:
            # The reply to a read the bridge made itself (`_gate`: nothing else is open on
            # the wire then). The page did not ask, so it does not get these bytes.
            self.own += got
        elif self.blocked:
            self.frames += got
        elif self.ws and to_page:
            # The page gets the answers to its own requests (and what the controller sent
            # unasked), each as a frame of its own, never a part of one.
            asyncio.ensure_future(self._send(to_page))

    def upcoming_no(self, own=None, page=False):
        """The request number the next ordinary request written to the device gets.
        `own` = an opcode: the number the next request with that opcode gets that has a
        number of its own (a read of the bridge's own, a request of the script, an
        opcode in ONCE_OPS), or None when none is left for it in this pass. `page`: the
        request is the page's; of Stop's numbers the last STOP_RESERVE are not for it.
        Of every other opcode's numbers the last END_RESERVE are given out only after
        the script has taken the port (`kept_back`)."""
        if own is None:
            return self.next_no
        used = self.own_used.get(own, 0)
        most = self.OWN_NUMBERS - self.kept_back(own, page)
        return None if used >= most else self.ORDINARY_MAX + 1 + (self.own_from + used) % self.OWN_NUMBERS

    def kept_back(self, op, page=False):
        """How many of this opcode's own numbers are not given out now: they are kept
        for the end of the pass."""
        if op == 0x30:
            return self.STOP_RESERVE if page else 0
        return 0 if self.taken else self.END_RESERVE

    def protect(self, op):
        """The next request of the page with this opcode gets a request number of its own
        (no request with that opcode has had it in this pass), so the reply that is taken
        as its answer cannot be a second copy of an earlier one. With none left it is not
        written, which ends the pass."""
        self.protected.add(op)

    def _number_used(self, op, req_no, own):
        """A byte of a request with this number may be out: the number is not given again
        (a number of its own: never again with this opcode in this pass)."""
        if own:
            self.own_used[op] = self.own_used.get(op, 0) + 1
        else:
            self.next_no = req_no % self.ORDINARY_MAX + 1

    def _own_had(self, op, no):
        """Did a read of the other side the bridge made itself have this number?"""
        return (op, no) in self.gate_nos

    def _answered(self, op, no):
        """The request with this opcode and number got its reply."""
        if no > self.ORDINARY_MAX:
            self.own_answered.add((op, no))
        else:
            self.answered.append(no)

    def _was_answered(self, op, no):
        """Did a request with this number get its reply before? 1 to ORDINARY_MAX: one of
        the last 64 answered (the number comes round again). Above: THE request that had
        this number with this opcode, at any time in the pass."""
        return (op, no) in self.own_answered if no > self.ORDINARY_MAX else no in self.answered

    def _lose_order(self, why):
        """Replies are not in step with requests. The guard keeps its own count of the
        reads it let through, and it is told here: what the controller said is no
        longer proof of anything (nothing is armed or granted on it), whatever frames
        still reach it."""
        self.unsynced = True
        self.lost_at = time.monotonic()
        self.lose_count += 1
        if self.guard is not None:
            self.guard.unsure()
        if self.out_last is not None and time.monotonic() - self.out_last < self.OUT_DOUBT and self.out_doubt_why is None:
            # A request that makes a digital port an output or drives it was written on
            # the strength of a reply, and now replies are out of step with requests: the one
            # it rested on may have been an old one. The pass ends here; its end puts the
            # ports back as it found them (Stop alone does not change a role).
            self.out_doubt_why = why
            self.blocked = True
            self.trace.line('!!', 'replies went out of step %.2f s after an output request was written (%s): the pass ends, the ports are put back'
                            % (time.monotonic() - self.out_last, why))
            self.out_doubt.set()
        if self.order_lost is None:
            self.order_lost = why
            self.trace.line('!!', 'replies can no longer be matched to requests: ' + why)

    async def _write(self, frame, recheck=None, own=False, once=False):
        """One request to the device: the only place the bridge writes one. The caller
        holds `lock`. Its command is open (`asked`: the controller answers in order) from
        the moment the device has taken its last byte; until then what the controller
        sends is not its answer, whatever number it has.

        The second half of the output rule is here, for every caller: a request that
        makes a digital port an output or drives it is written only with the pass that
        `_gate` gave for exactly this request, and only while the device is there,
        replies can be matched to requests, and the controller has sent NOTHING since
        the pass (not one byte: nothing was open then, so whatever comes was not asked
        for). This is asked before the first byte, and again each time the device has
        taken no byte yet (`recheck` of the caller after it). Not so: HeldBack, and no
        byte of the request is out. Once the device has taken a first byte the request
        is finished, unless the device stops taking it (`SerialDevice.write`): then the
        rest is not sent. The marker of the next request that is written ends the
        unfinished one (wire format, reading rule 1), so nothing has to be waited for.

        → the request's ticket (`Asked`): the reply that answers it is put there."""
        op = wire.opcode_of(frame)
        # The request number is the bridge's, whoever asked. (The page's own numbers and
        # numbers of the bridge side by side could meet: a request of the bridge with the
        # number of a page request of a moment ago, whose late reply would then read as
        # its answer.) The page's number is kept on the ticket, for the reply the page
        # gets. The number is used up as soon as a byte of the request may be out.
        # `own`: a read of the other side the bridge makes itself. `once`: a request of
        # the script. Both, and the page's Stop and trial (ONCE_OPS), get a number no
        # request with that opcode has had in this pass (see ORDINARY_MAX); with none
        # left the request is not written.
        gate = own  # a read of the other side: a late answer to one that was given up puts replies out of step
        page = not (own or once)  # a request of the page (not the bridge's own read, not the script's)
        own = own or once or op in self.ONCE_OPS or op in self.protected
        if page:
            self.protected.discard(op)
        req_no = self.upcoming_no(op if own else None, page=page)
        if req_no is None and op == 0x30:
            # Stop is never held back. It goes out with an ordinary number, which an
            # earlier request has had: its acknowledgment is proof of nothing (the guard
            # does not count it: `Asked.proof`).
            own, req_no = False, self.upcoming_no()
            if page:
                # The page's share is used up. The numbers that are left are the script's,
                # for the end of the pass, which comes now.
                if self.stops_spent is None:
                    self.stops_spent = ('the page has sent Stop %d times in this pass, each with a request number of its own; the %d numbers that are left '
                                        'are kept for the script\'s own Stop at the end. This Stop is written, with a number that earlier requests have had'
                                        % (self.own_used.get(op, 0), self.OWN_NUMBERS - self.own_used.get(op, 0)))
                    self.trace.line('!!', self.stops_spent)
                    self.violation.set()
                # This Stop is written (nothing below asks `blocked`). Nothing else of the
                # page is, from this moment: not the rest of its message, not a request
                # that waits for the lock. (Set by `violation` alone, an All-on in the
                # same message as this Stop still went out. Review of 2027-01-01.)
                self.blocked = True
            else:
                self._lose_order('Stop has been sent %d times in this pass, each with a request number of its own, and none is left: this one has a number '
                                 'that earlier requests have had' % self.own_used[op])
        if not own and req_no is not None and any(t.req_no == req_no for t in self.asked):
            # The ordinary numbers have come round to a request that is still open: the
            # controller answered none of the last ORDINARY_MAX ordinary requests. A reply
            # with this number would go to the OLD request (the oldest open one with that
            # number), and every reply after it to the wrong one too, with no reply sent
            # twice or out of order. So the replies count as out of step from here. Stop is
            # written all the same; anything else is not.
            self._lose_order('the last %d ordinary requests have no reply, and the next request number (%d) is the one of a request that is '
                             'still open: a reply with it could not be told from the answer to that one' % (self.ORDINARY_MAX, req_no))
            if op != 0x30:
                raise HeldBack('no request number is free: the controller answered none of the last %d requests' % self.ORDINARY_MAX)
        if req_no is None:
            kept = self.kept_back(op, page)
            raise HeldBack('%d requests with the command 0x%02X had a request number of their own in this pass (the bridge\'s reads of the other side, the '
                           'script\'s requests, Stop and trials of the page): none is left%s'
                           % (self.own_used.get(op, 0), op, ' (the last %d are kept for the end of the pass)' % kept if kept else ''))

        def used_up(done=[]):  # noqa: B006 — once for this request, whoever calls first
            if not done:
                done.append(True)
                self._number_used(op, req_no, own)
                if gate:
                    self.gate_nos.add((op, req_no))
        ticket = Asked(op, req_no, getattr(frame, 'req_no', None))
        ticket.proof = req_no > self.ORDINARY_MAX  # a number no request with this opcode had before in this pass
        on_wire = wire.command_to_wire(frame, req_no)
        rule = None
        if self.guard is not None and self.guard.output_side(frame) is not None:
            passed, self.passed = self.passed, None

            def rule():
                if passed is None or passed[0] != bytes(frame):
                    return 'no read of the other side was made for this request'
                if self.lost is not None:
                    return 'the device is lost'
                if self.order_lost is not None:
                    return 'what the controller says can no longer be matched to what it was asked (%s)' % self.order_lost
                if self.rx_bytes != passed[1]:
                    return 'the controller sent something after the read of the other side, before the device had taken a byte of the request'
                return None

        def ask():
            why = rule() if rule is not None else None
            if why:
                return self.HELD + why
            return recheck() if recheck is not None else None

        def out():
            if rule is not None:
                self.out_last = time.monotonic()
            ticket.rx_at = self.rx_bytes  # its answer begins after this many bytes of the controller
            self.asked.append(ticket)
            self.last_no = req_no
            used_up()
            if self.taken:
                self.frames.clear()  # for the script: the frames since its last request
            self.trace.line('tx', on_wire)

        why = ask()
        if why:
            raise HeldBack(why)
        try:
            if getattr(self.dev, 'rechecks', False):
                # (With a part out, a request under the output rule asks everything again:
                # its pass, and what the caller asks, the grant, the page's time limit, the
                # page's connection, the script taking the port. Any of them ends it.)
                await self.dev.write(on_wire, recheck=ask, sent=out, **({'abandon': ask} if rule is not None else {}))
            else:
                out()  # a device of this kind takes a request whole, at once
                await self.dev.write(on_wire)
        except HeldBack:  # the device took no byte of it: it was not asked
            raise
        except Exception:
            used_up()  # a part of it may be out under this number
            self.trace.line('!!', 'a write to the device failed; how much of this request it took is not known: ' + bytes(frame[:32]).hex(' '))
            self._lose_order('a write to the device failed: how much of the request it took is not known')
            raise
        return ticket

    def _matched(self):
        """For a read of the bridge's own that the device has not yet taken: is it still
        worth writing? → None, or the reason it is not."""
        if self.lost is not None:
            return 'the device is lost'
        if self.order_lost is not None:
            return 'what the controller says can no longer be matched to what it was asked (%s)' % self.order_lost
        return None

    def _too_late(self):
        return ('the output rule could not let this request of the page reach the device within %.1f s after it came in: '
                'the page no longer waits for it' % self.PAGE_WAIT)

    async def _gate(self, frame, page=False, until=None):
        """THE one way a request that makes a digital port an output, or drives one,
        reaches the device (Digital IO 1 / 2 may be cabled to 3 / 4, and two outputs on
        one cable must not happen). The caller holds `lock` and writes `frame` right
        after this returns None, without giving the lock up: nothing else is written
        between the read and the request. `_write` takes such a request only with the
        pass given here (`passed`), and only while the controller has sent nothing
        since.

          1. Wait until every earlier request has its reply, no reply is half read, and
             no byte has come for `GATE_SETTLE`. Not within `GATE_QUIET`, or replies can
             no longer be matched to requests: the request is held back.
          2. The bridge sends ITS OWN read of the other side (`Guard.output_read`), with
             a request number of its own. The answer is the reply that carries that
             number and the opcode of the read. No such reply within `GATE_REPLY`: held
             back. And from the moment the read is handed to the device until
             `GATE_SETTLE` after its answer, the controller must have sent that one
             frame and NOT ONE BYTE more: a reply with another number, a second answer,
             an unasked frame, half a frame, bytes that are no frame, all hold the
             request back (the wire was quiet before, so nothing else has a reason to
             come, and the rule does not guess what it was).
          3. `Guard.output_ok` decides on that reply alone.

        What this rests on: the request number. A reply that is taken as the answer
        names the bridge's own read by number and opcode, and that read has a number
        no request with its opcode has had in this pass (`_write`, `own`), however
        many requests lie between: the late answer to an earlier read, of the page or
        of the bridge, is never taken for this one. A reply that carries the number of
        an earlier read of the bridge's own puts replies out of step, which closes the
        rule. What it cannot know: a controller that restarts between the read and the
        request.

        → None (write it now), or the reason it is held back. A request that needs no
        read → None at once. `page`: a request of the page. It must reach the device
        before `until` (`PAGE_WAIT` after it came in: the page gives a request up after
        0.5 s, and a request written later than that would change a port behind its
        back); the same time limit holds in the write that follows (`_recheck`). And
        when the script takes the port while the request waits here, it is given up
        (→ TAKEN) and the caller drops it; the same when the page's connection ends
        while it waits (→ GONE: nobody waits for it any more)."""
        self.passed = None
        if self.guard is None:
            return None
        side, read, why = self.guard.output_read(frame)
        if side is None:
            return None
        if why:
            return why
        t0 = time.monotonic()
        until = (until if until is not None else t0 + self.PAGE_WAIT) if page else None

        def late():
            return until is not None and time.monotonic() >= until

        too_late = self._too_late
        end = t0 + self.GATE_QUIET
        while ((self.asked or self.rx.partial or time.monotonic() - self.last_rx < self.GATE_SETTLE) and self.order_lost is None
               and self.lost is None and not (page and (self.taken or self.page_gone)) and time.monotonic() < end and not late()):
            await asyncio.sleep(0.002)
        if page and self.taken:
            return self.TAKEN
        if page and self.page_gone:
            return self.GONE
        why = self._matched()
        if why:
            return why
        if late():
            return too_late()
        if self.asked or self.rx.partial:
            return ('after %.1f s the reply to an earlier request (%s) is still missing or half read: a read of the other side made now '
                    'could not be told from it' % (time.monotonic() - t0, ', '.join('0x%02X' % t.op for t in list(self.asked)[:4]) or 'half a reply'))
        if time.monotonic() - self.last_rx < self.GATE_SETTLE:
            return 'the controller did not stop sending for %.2f s within %.1f s: a read of the other side could not be told from what else comes' % (self.GATE_SETTLE, time.monotonic() - t0)
        if late():
            return too_late()
        self.own = []
        self.own_reads += 1
        self.trace.line('--', 'the bridge reads the other side itself (0x%02X) before %s' % (read[1], frame[:8].hex(' ')))
        before = self.rx_bytes  # everything the controller sends from here on is counted
        try:
            try:
                ticket = await self._write(read, recheck=self._matched, own=True)
            except Exception as e:  # noqa: BLE001
                # It was not written: it is not one of the bridge's reads. (Before, a read
                # that had no request number left was counted. Review of 2027-01-01.)
                self.own_reads -= 1
                return 'the read of the other side could not be written: %s' % (e if isinstance(e, HeldBack) else repr(e))
            # The answer is the frame that came for THIS request (its ticket), after the
            # device had taken it whole: nothing that was read before counts.
            end = time.monotonic() + self.GATE_REPLY
            while ticket.reply is None and self._matched() is None and time.monotonic() < end and not late():
                await asyncio.sleep(0.002)
            if ticket.reply is not None:
                end = time.monotonic() + self.GATE_SETTLE
                while len(self.own) == 1 and self._matched() is None and time.monotonic() < end:
                    await asyncio.sleep(0.002)
            got, half, came = list(self.own), self.rx.partial, self.rx_bytes - before
        finally:
            self.own = None
        why = self._matched()
        if why:
            return why
        if ticket.reply is None:
            return 'the read of the other side (0x%02X, request number %d) got no reply within %.1f s%s' % (
                read[1], ticket.req_no, time.monotonic() - t0, ' (%d bytes came that are not its answer)' % came if came else '')
        if len(got) != 1 or got[0] is not ticket.reply or half or came != ticket.reply.size:
            return ('besides the answer to the read of the other side (0x%02X, request number %d) the controller sent %d byte(s) more%s: '
                    'what they are is not asked, the request is not written' % (read[1], ticket.req_no, came - ticket.reply.size, ', half a frame among them' if half else ''))
        why = self.guard.output_ok(read, got[0][0], got[0][2])
        if why:
            return why
        if page and self.taken:
            return self.TAKEN
        if page and self.page_gone:
            return self.GONE
        if late():
            return too_late()
        self.passed = (bytes(frame), self.rx_bytes)
        return None

    async def _held(self, frame, until=None):
        """A request of the page that `judge` let through, at the moment it is written:
        the output rule (`_gate`), then what else may have ended since it was judged
        (`Guard.at_write`: a grant of the pass, a trial). → None, or the reason it is
        not written (the guard is closed)."""
        why = await self._gate(frame, page=True, until=until)
        if why is self.TAKEN or why is self.GONE:
            return None  # the caller finds `blocked` or `page_gone` set and drops the request
        if why:
            self.guard.held_back(why, frame)
            return why
        why = self.guard.at_write(frame, len(self.asked))
        if why:
            self.passed = None
        return why

    def _recheck(self, frame, until=None):
        """Asked by the serial write each time the device has not yet taken a byte of a
        request of the page (after the output rule, which `_write` asks itself): may it
        still be written? → None, or the reason it is not (TAKEN: it is dropped). A
        request under the output rule is not written after `until` (see `_gate`)."""
        if self.taken:
            return self.TAKEN
        if self.page_gone and bytes(frame) != STOP:
            return self.GONE
        if self.guard.output_side(frame) is not None:
            if until is not None and time.monotonic() >= until:
                return self.HELD + self._too_late()
        return self.guard.at_write(frame, len(self.asked))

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
        inbox = asyncio.Queue()
        state = {'mine': False}  # True once this connection is the page's port

        async def pump():
            # Every message gets the time it came in, from the first moment of the
            # connection and also while an earlier one still waits for the device: the
            # page's own time limit runs from there. No more than INBOX_MAX wait.
            try:
                async for msg in ws:
                    if inbox.qsize() >= self.INBOX_MAX:
                        self.blocked = True
                        self.trace.line('!!', 'NOT FORWARDED: more than %d messages of the page wait for the device; nothing more of the page is read' % self.INBOX_MAX)
                        if self.guard:
                            self.guard.held_back('more than %d messages of the page waited for the device' % self.INBOX_MAX, bytes(msg[:32]) if not isinstance(msg, str) else b'')
                        self.violation.set()
                        break
                    inbox.put_nowait((time.monotonic(), msg))
            except websockets.ConnectionClosed:
                pass
            finally:
                if state['mine']:
                    self.page_gone = True  # before anything that still waits is looked at again
                inbox.put_nowait(None)
        pumping = asyncio.ensure_future(pump())
        # Replies to what was asked before (an earlier connection of the page) are read
        # to their end first: bytes that are thrown away here would leave requests open.
        end = time.monotonic() + 1.0
        while (self.asked or self.rx.partial) and time.monotonic() < end:
            await asyncio.sleep(0.01)
        if self.asked or self.rx.partial:
            self._lose_order('the page opened the port while the reply to an earlier request was missing or half read')
        if self.ws is not None or self.blocked:
            pumping.cancel()
            await ws.close(code=1013, reason='the port is in use')
            return
        self.dev.flush_input()
        self.rx.reset()
        if self.guard:
            self.guard.buf.clear()
        self.ws = ws
        self.page_gone, self.part_came = pumping.done(), None
        state['mine'] = True
        self.trace.line('--', 'page opened the port')
        try:
            while True:
                item = await inbox.get()
                if item is None:
                    break
                came, msg = item
                if isinstance(msg, str):
                    continue
                if self.blocked:
                    # Not even read: the page has no way to the device any more.
                    self.dropped += 1
                    self.trace.line('--', 'a write of the page (%d bytes) is dropped: the page no longer reaches the controller' % len(msg))
                    continue
                # The time limit of a request under the output rule runs from the moment
                # its FIRST bytes came (see `_gate`). A message can end a request that an
                # earlier message began: that one keeps the earlier time.
                began = self.part_came if (self.guard and self.guard.buf and self.part_came is not None) else came
                judged = self.guard.feed(msg) if self.guard else [(msg, None, None)]
                if self.guard:
                    self.part_came = (began if not judged else came) if self.guard.buf else None
                if len(judged) > self.MSG_MAX:
                    self.blocked = True
                    self.trace.line('!!', 'NOT FORWARDED: %d requests in one message of the page (the limit is %d)' % (len(judged), self.MSG_MAX))
                    if self.guard:
                        self.guard.held_back('%d requests came in one message of the page' % len(judged), judged[0][0])
                    self.violation.set()
                    continue
                for k, (frame, why, tag) in enumerate(judged):
                    until = (began if k == 0 else came) + self.PAGE_WAIT
                    async with self.lock:
                        if self.blocked:
                            self.dropped += 1
                            self.trace.line('--', 'a request of the page (%d bytes) is dropped: the page no longer reaches the controller' % len(frame))
                        elif self.page_gone and bytes(frame) != STOP:
                            # The page's connection has ended: nobody waits for this request,
                            # and nothing is shown or driven behind a page that is gone. Only
                            # a Stop that still waited is written.
                            self.dropped += 1
                            self.gone_dropped += 1
                            if self.guard:
                                self.guard.not_written(frame)
                            self.trace.line('--', 'a request of the page (%d bytes) is dropped: the page closed its port before it was written' % len(frame))
                        elif why:
                            # Held back, and the way of the page to the device is closed for good.
                            self.blocked = True
                            self.trace.line('!!', 'NOT FORWARDED, %s: %s' % (why, frame[:32].hex(' ')))
                            self.violation.set()
                        elif self.guard and await self._held(frame, until):
                            # Let through when it was judged, and held back now: by the output
                            # rule (the bridge's own read of the other side), or because a reply
                            # of the controller has ended what it needs since then.
                            self.blocked = True
                            self.trace.line('!!', 'NOT FORWARDED, %s: %s' % (self.guard.closed, frame[:32].hex(' ')))
                            self.violation.set()
                        elif self.blocked:
                            # The script took the port while this request waited (for the lock,
                            # or in the output rule's read).
                            self.dropped += 1
                            if self.guard:
                                self.guard.not_written(frame)
                            self.trace.line('--', 'a request of the page (%d bytes) is dropped: the script took the port while it waited' % len(frame))
                        elif self.page_gone and bytes(frame) != STOP:
                            # The page's connection ended while the request waited in the output rule.
                            self.dropped += 1
                            self.gone_dropped += 1
                            if self.guard:
                                self.guard.not_written(frame)
                            self.trace.line('--', 'a request of the page (%d bytes) is dropped: the page closed its port while it waited' % len(frame))
                        else:
                            if tag is not None:
                                self.guard.sent(tag)  # counted before it is written: an attempt counts
                            try:
                                await self._write(frame, recheck=(lambda f=frame, u=until: self._recheck(f, u)) if self.guard else None)
                            except HeldBack as e:
                                # The device had taken no byte of it, and meanwhile the output
                                # rule no longer held, a grant or a trial ended, or the script
                                # took the port.
                                if tag is not None:
                                    self.guard.unsent(tag)
                                if self.guard:
                                    self.guard.not_written(frame)
                                if str(e) in (self.TAKEN, self.GONE):
                                    self.dropped += 1
                                    self.gone_dropped += str(e) == self.GONE
                                    self.trace.line('--', 'a request of the page (%d bytes) is dropped: %s before the device had taken a byte of it' % (len(frame), str(e)))
                                else:
                                    # Every request that is not written here is in the
                                    # guard's list of what was held back, with the reason
                                    # (before, only those of the output rule were: 127
                                    # requests with no reply ended the pass with "0 held
                                    # back". Review of 2027-01-01).
                                    if self.guard:
                                        self.guard.held_back(str(e)[len(self.HELD):] if str(e).startswith(self.HELD) else str(e), frame)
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
        finally:
            pumping.cancel()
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
        """Before a request of the script: wait for the replies to what was asked last.
        When the stream did not read as frames, half a reply stays unfinished, or
        replies are not in step with requests (`unsynced`), what belongs to what is
        known again only after a pause of 1 s (every reply that was still on its way
        has come by then, or is lost): then the reader starts afresh, and the requests
        that were open are no longer waited for. The script's own requests are in step
        again from there (`resynced` stays set: one acknowledgment is then not taken
        as proof of a Stop). A controller that does not stop sending for 1 s within 4 s
        is NOT in step (`unsynced` stays): the script's request is still written (a
        Stop must go out), and `direct` does not take its reply as an answer. The
        output rule stays closed (`order_lost`)."""
        end = time.monotonic() + 1.5
        while time.monotonic() < end and (time.monotonic() - self.last_rx < 0.25 or self.rx.partial or (self.asked and not self.unsynced)):
            await asyncio.sleep(0.02)
        if self.rx.partial or self.rx.suspect or (self.guard and self.guard.raw) or self.unsynced or self.asked:
            # (`asked`: a request is still open after 1.5 s. Its answer would stand in
            # front of the answer to the script's request.) The pause counts from the
            # last byte AND from the moment replies went out of step: after a write
            # that failed, the last byte can be seconds old, and an old reply still on
            # its way.
            def since():
                return max(self.last_rx, self.lost_at)
            end = time.monotonic() + 4.0
            while time.monotonic() < end and time.monotonic() - since() < 1.0:
                await asyncio.sleep(0.05)
            quiet = time.monotonic() - since() >= 1.0
            self.trace.line('--', 'the reply stream is read afresh %s (%d bytes of an unfinished reply dropped, %d open requests no longer waited for)'
                            % ('after a pause' if quiet else 'WITHOUT the pause of 1 s: the controller did not stop sending within 4 s, so replies stay out of step',
                               self.rx.partial, len(self.asked)))
            self.rx.reset()
            self.resynced = True  # the rest of that reply may still come, and may look like a reply
            self._lose_order('the reply stream was read afresh after a pause')
            self.asked.clear()
            self.unsynced = not quiet
            if self.guard:
                self.guard.raw = False

    TRIES, WAIT = 3, 1.5  # of a request the script sends itself
    OUT_DOUBT = 2.0       # s after an output request in which a reply out of step ends the pass

    async def direct(self, frame, what, tries=None, wait=None, rests=None):
        """One request sent by this script itself, after `take`. → (acknowledged, payload,
        text of what came back). Acknowledged = a complete reply frame with this command's
        echo and status 0. The reply is the frame that answered THIS try of the request
        (its ticket: the request number and the opcode of this try). A frame that only
        has the same command is not taken, and neither is the answer to an earlier
        try. One request is open at a time: a try that gets no reply in time puts
        replies out of step (its answer may still come), so the next request, a new
        try or another command, is written only after a fresh start (`_boundary`: a
        pause of 1 s, after which the old request is no longer waited for).

        A request that makes a digital port an output or drives it passes `_gate` first,
        under the same hold of the lock as its write. Held back there, it is not written:
        → (False, b'', HELD + the reason). Such a request is written ONCE: with its reply
        missing, what the controller did with it is not known, and a second one would
        need a second read of the other side. Only the reply of its own ticket counts
        (its request number and its opcode), and from the write until `GATE_SETTLE`
        after that reply the controller must have sent nothing else: a second frame,
        half a frame, any byte more, and the reply is not taken ('unclear').

        For EVERY request: the answer is the reply with the request number and the
        opcode of THIS try. A reply with another number (the late answer to an earlier
        try, or to a request the page gave up) is dropped where it is read; this is
        what keeps an old "no display is running" from standing for the state after a
        Stop. A reply is not taken ('unclear') when replies were out of step before
        the request was written (no pause, see `_boundary`), or when half a frame
        came right after it. A request that can be repeated is then asked again after
        a fresh start.

        `direct_state` says how it ended: 'ok', 'refused' (a reply with another status),
        'no reply', 'write failed' (how much the device took is not known), 'held' (the
        output rule: no byte of it reached the device), 'unclear' (a reply came, and
        replies could not be matched to requests while it was asked)."""
        await self.take()
        tries = self.TRIES if tries is None else tries
        wait = self.WAIT if wait is None else wait
        once = self.guard is not None and self.guard.output_side(frame) is not None
        if once:
            tries = 1
        seen = ''
        self.direct_state = None
        for k in range(tries):
            await self._boundary()
            if rests is not None and self.lose_count != rests:
                # The request rests on something the script read before (`rests`: the
                # count of losses of order at that read). Replies went out of step since:
                # what it read may have been the answer to another request.
                self.direct_state = 'held'
                why = self.HELD + 'replies went out of step after the read this request rests on: what was read is not known to be the answer'
                self.trace.line('!!', 'NOT WRITTEN, %s: %s' % (why, frame[:32].hex(' ')))
                return False, b'', why
            self.trace.line('--', what + (' (try %d)' % (k + 1) if k else ''))
            try:
                async with self.lock:
                    why = await self._gate(frame)
                    if why:
                        raise HeldBack(self.HELD + why)
                    before = self.rx_bytes  # (nothing can come between the pass of `_gate` and the write: `_write` asks)
                    ticket = await self._write(frame, once=True)  # `frames` starts afresh at the moment it is out; a number no request with this opcode has had
            except HeldBack as e:
                self.trace.line('!!', 'NOT WRITTEN, %s: %s' % (e, frame[:32].hex(' ')))
                self.direct_state = 'held'
                return False, b'', str(e)
            except Exception as e:  # noqa: BLE001 — a write that fails is tried again, like a missing reply
                self.write_failed = e
                self.direct_state = 'write failed'
                seen = 'the write to the device failed: %r' % (e,)
                self.trace.line('!!', seen)
                await asyncio.sleep(0.2)
                continue
            end = time.monotonic() + wait
            while time.monotonic() < end and ticket.reply is None:
                await asyncio.sleep(0.005)
            got = ticket.reply
            if got is None:
                # Its answer may still come, and would then stand in front of the answer
                # to whatever is asked next.
                self._lose_order('no reply to 0x%02X of the script within %.1f s' % (ticket.op, wait))
            else:
                end = time.monotonic() + self.GATE_SETTLE
                while (time.monotonic() < end and not self.unsynced and not self.rx.partial
                       and not (once and (self.lost is not None or self.rx_bytes - before != got.size))):
                    await asyncio.sleep(0.002)
            seen = ' / '.join('status %d, echo 0x%02X, %d bytes' % (f[0], f[1], len(f[2])) for f in self.frames) or 'no reply'
            # (A device that was reported lost and still answers in step: its replies count
            # for a Stop or a read. Not for a request under the output rule. And for such a
            # request the controller must have sent its one answer and not one byte more.)
            more = once and got is not None and self.rx_bytes - before != got.size
            if more:
                seen += ' / and %d byte(s) more' % (self.rx_bytes - before - got.size)
            if got is not None and (self.unsynced or self.rx.partial or more or (once and (self.order_lost is not None or self.lost is not None))):
                self.direct_state = 'unclear'
                seen += ' (a reply came, and replies could not be matched to requests while it was asked: it is not taken as the answer'
                if once:
                    return False, b'', seen + '; what the controller did with the request is not known, and it is not asked again: the output rule)'
                seen += ')'
                self.trace.line('!!', what + ': ' + seen)
                continue
            if got is not None and got[0] == 0:
                self.direct_state = 'ok'
                return True, got[2], seen
            self.direct_state = 'refused' if got is not None else 'no reply'
        if once:
            seen += (' (the device took the request; it is not asked again: the output rule)' if self.direct_state != 'write failed'
                     else ' (not tried again: the output rule; how much of the request the device took is not known)')
        return False, b'', seen

    async def direct_stop(self):
        """Stop sent by this script itself: the arena is left dark, every output off."""
        return await self.direct(STOP, 'script sends Stop (0x30)')
