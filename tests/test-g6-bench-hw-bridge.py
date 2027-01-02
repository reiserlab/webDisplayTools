#!/usr/bin/env python3
"""The serial bridge of the G6 bench page hardware pass, without hardware and without a browser.

scripts/studio-smoke/g6_bench_hw.py runs unattended against a real arena. What makes that
safe is in its bridge and in the end of the pass, and this file runs that code with a fake
device:

  - the guard reads every request of the page on the wire against an allow list: only
    reads until the pass is armed; after it, light only with a range named in the request
    and no brighter than the range of the pass, and the outputs that were asked for. SD
    writes and deletes, panel programming, stored settings, a reset and every command the
    list does not have are held back. The requests are built by the page's own encoders
    (Node), so the guard and the page cannot drift apart unseen, and a sweep over every
    command pins the list;
  - the first request that is held back closes the way of the page to the device;
  - after the script took the port, nothing the page writes reaches the device;
  - Stop is acknowledged only by a complete reply frame with status 0 and echo 0x30, also
    when another reply is half sent at the moment the script takes the port, and not by
    the late rest of a reply whose framing was lost;
  - the end of the pass: no Stop when the pass only read, Stop and the mode record when
    it was armed, the mode put back on what the controller says, with a terminal that is
    gone, with a trace that cannot be written;
  - a device that takes no bytes ends a write with an error, not with a wait forever.
"""
import asyncio
import collections
import importlib.util
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

root = Path(__file__).resolve().parent.parent
script = root / 'scripts' / 'studio-smoke' / 'g6_bench_hw.py'
spec = importlib.util.spec_from_file_location('g6_bench_hw', script)
hw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hw)

import g6_bench_hw_frame as wire  # noqa: E402  (on sys.path once the pass is loaded)

passed = failed = 0
T_START = time.monotonic()


def check(ok, what, detail=''):
    global passed, failed
    if os.environ.get('G6_TRACE'):
        print('  %s  %6.1f  %s' % ('ok  ' if ok else 'FAIL', time.monotonic() - T_START, what[:150]), flush=True)
    if ok:
        passed += 1
    else:
        failed += 1
        print('  FAIL  %s%s' % (what, (': %r' % (detail,)) if detail != '' else ''))


# Requests as the page builds them: its encoders, run in Node.
NODE_JS = r"""
const path = require('path');
const root = process.argv[1];
const G6 = require(path.join(root, 'js/g6/wire.js'));
const Core = require(path.join(root, 'js/g6/checks.js'));
const Frame = require(path.join(root, 'js/g6/frame.js'));
// A request in the command form of g6_bench_hw_frame.py. `typed`: the page's own command behind it.
const typed = new Map();
const form = (c) => {
    const b = c.opcode === 0x32 ? [0x32, c.body.length & 255, c.body.length >> 8, ...c.body]
        : c.opcode === 0x83 ? [0x83, ...c.body] : [1 + c.body.length, c.opcode, ...c.body];
    typed.set(Buffer.from(b).toString('hex'), c);
    return Uint8Array.from(b);
};
const inForm = (module) => new Proxy(module, { get: (m, name) => (/^encode/.test(name) ? (...a) => form(m[name](...a)) : m[name]) });
const Wire = inForm(G6);
// Commands the page has no encoder for, and never sends: as the lab's other pages write them.
const Other = require(path.join(root, 'js/arena-wire-g6.js'));
const PatEncoder = require(path.join(root, 'js/pat-encoder.js'));
const hex = (u8) => Buffer.from(u8).toString('hex');
// The first set of arguments an encoder takes; null when it takes none of them.
const build = (f, ...sets) => { for (const a of sets.length ? sets : [[]]) { try { return hex(f(...a)); } catch (_) {} } return null; };
const out = { allOn: [], trial: [], frame16: [], frame2: [] };
// A test frame, as showFrame() in g6_bench.html sends it.
const frame = (rows, cols, gs, range) => {
    const panels = rows * cols;
    const buf = PatEncoder.encode({
        generation: 'G6', gs_val: gs, numFrames: 1, rowCount: rows, colCount: cols,
        pixelRows: rows * Core.PANEL_PX, pixelCols: cols * Core.PANEL_PX,
        frames: [Core.testFrame('checker', { rows, cols }).map((v) => (gs === 2 ? (v ? 1 : 0) : v))],
        stretchValues: [range]
    });
    const payload = new Uint8Array(buf).subarray(PatEncoder.G6_HEADER_SIZE, PatEncoder.G6_HEADER_SIZE + Wire.streamFrameBytes(panels, gs));
    return hex(Wire.encodeStreamFrame(payload, { panels }));
};
for (let r = 0; r <= 6; r++) {
    out.allOn.push(hex(Wire.encodeAllOn(r)));
    // Play, as the page sends it: the range is named in the request.
    out.trial.push(hex(Wire.encodeTrialParams({ mode: 2, patternId: 1, frameRate: 20, range: r })));
    out.frame16.push(frame(4, 10, 16, r));
    out.frame2.push(frame(2, 10, 2, r));
}
out.trialHold = hex(Wire.encodeTrialParams({ mode: 3, patternId: 1, frameRate: 0, range: 3 }));
out.trialMode4 = build(Wire.encodeTrialParams, [{ mode: 4, patternId: 1, frameRate: 0, gain: 10, range: 3 }]);
out.trialStored = hex(Wire.encodeTrialParams({ mode: 2, patternId: 1, frameRate: 20, range: null }));
// Every read the page and its session make.
out.reads = {
    'controller info': Wire.encodeGetControllerInfo(), 'panel inventory': Wire.encodeGetPanelInventory(),
    'panel inventory, second part': Wire.encodeGetPanelInventory(32),
    'firmware version': Wire.encodeGetFirmwareVersion(), 'active rows': Wire.encodeGetActiveRows(),
    'mode record': Wire.encodeGetOperatingMode(), 'frame counters': Wire.encodeGetMetronome(), 'power input': Wire.encodeGetPowerInput(),
    'Digital IO 3 / 4': Wire.encodeGetDio34(), 'PWM': Wire.encodeGetDio34Pwm(), 'Analog Out': Wire.encodeGetAoVoltage(),
    'Digital IO roles': Wire.encodeGetDioRole(), 'Analog In calibration': Wire.encodeGetAnalogCal(), 'health': Wire.encodeGetHealth(),
    'file count': Wire.encodeGetFileCount(), 'pattern file name': Wire.encodeGetPatternFilename(1),
    'analog samples': Wire.encodeGetAnalogSamples(0xffffffff, 26), 'panel reply counts': Wire.encodeGetPanelReplyStats(),
    'pattern info': Wire.encodeGetPatternInfo(1), 'pattern block': Wire.encodeBlockRead(1, 0, 184),
    'frame position': Wire.encodeGetFramePosition(), 'end of an upload left open': Wire.encodeUploadCancel(),
    'identity read, state': Wire.encodeGetPanelIdentity(), 'identity of a panel': Wire.encodeGetPanelIdentity(1),
    'panel tail': Wire.encodeGetPanelTail(), 'panel windows': Wire.encodeGetPanelWindows(1), 'Analog In': Wire.encodeGetAnalogIn()
};
for (const k of Object.keys(out.reads)) out.reads[k] = hex(out.reads[k]);
// Changes every armed pass makes.
out.changes = {
    'Stop': hex(Wire.encodeStop()), 'All off': hex(Wire.encodeAllOff()), 'all on at range 3': out.allOn[3],
    'a pattern at range 3': out.trial[3], 'a held pattern at range 3': out.trialHold, 'a streamed frame at range 3': out.frame16[3],
    'mode 2P imaging': hex(Wire.encodeSetOperatingMode(1)), 'mode Standard': hex(Wire.encodeSetOperatingMode(0)),
    'the panel identity read': hex(Wire.encodeStartIdentitySweep()),
    'a check of which panels answer': hex(Wire.encodePanelInventoryScan(0))
};
// Allowed only at a moment the pass has made for it.
out.framePos = hex(Wire.encodeSetFramePosition(3));
out.trialTimed = hex(Wire.encodeTrialParams({ mode: 3, patternId: 1, frameRate: 0, duration: 2, range: 3 }));
out.qwScan = hex(Wire.encodeGetI2cScan());
out.qwXfer = hex(Wire.encodeI2cTransfer(0x39, [0x80, 1], 2));
out.roleIn = [1, 2].map((p) => hex(Wire.encodeSetDioRole(p, 'in_trigger')));
out.d34In = hex(Wire.encodeSetDio34('inputs'));
// Opt-ins.
out.ao = hex(Wire.encodeSetAoVoltage(4500));
out.role = [1, 2].map((p) => hex(Wire.encodeSetDioRole(p, 'out_programmable')));
out.level = [1, 2, 3, 4].map((p) => hex(Wire.encodeSetDigitalOut(p, 1)));
out.d34 = hex(Wire.encodeSetDio34('outputs'));
out.pwm = [hex(Wire.encodeSetDio34PwmDuty(3, 500)), hex(Wire.encodeSetDio34Pwm(3, 500, 1000))];
out.windows = hex(Wire.encodeApplyPanelWindows(1, 1, 0, [0, 100, 200, 300]));
out.windowsRange = hex(Wire.encodeApplyPanelWindows(1, 3, 0, [0, 100, 200, 300]));
// Never: whatever the options of the pass.
out.never = {
    'all on that names no range': build(Other.encodeAllOn),
    'a pattern file as a raw stream': build(Other.encodeGetPatternFile, [1]),
    'a controller reset': build(Wire.encodeSystemReset),
    'erase the SD card': build(Wire.encodePurgeMemory),
    'delete a pattern file': build(Wire.encodeDeletePatternFile, [1]),
    'write a pattern file': build(Other.encodeSetPatternFile, [1, new Uint8Array(300)]),
    'name a pattern file': build(Wire.encodeSetPatternFilename, [1, 'a.pat'], ['a.pat'], [1]),
    'a panel firmware file': build(Other.encodeSetFirmwareFile, [new Uint8Array(300)]),
    'program a panel': build(Wire.encodeG6ProgramPanel, [1]),
    'verify a panel': build(Wire.encodeG6VerifyPanel, [1]),
    'stored active rows': build(Wire.encodeSetActiveRows, [2, 4], [2, 2], [2]),
    'the refresh rate': build(Other.encodeSetRefreshRate, [400]),
    'the panel display mode': build(Other.encodeSetPanelDisplayMode, [1], [0]),
    'the SPI clock': build(Other.encodeSetSpiClock, [10], [4], [1]),
    'reset the frame count': build(Other.encodeResetFramesSent),
    'SD diagnostics': build(Wire.encodeSetSdDiag, [1], [0], [true]),
    'telemetry': build(Wire.encodeSetTelemetry, [1, 100], [1], [0]),
    'the Analog Out mode': build(Wire.encodeSetAoMode, [0], [1], ['dc'], ['off']),
    'a calibration sample': build(Wire.encodeAnalogCalSample, [1, 'A', 1000], [0, 'A', 1000]),
    'a calibration deadband': build(Wire.encodeAnalogCalDeadband, [1, 10], [0, 10]),
    'a calibration commit': build(Wire.encodeAnalogCalCommit, [1, 1700000000], [0, 1700000000], [1, 1700000000, 1]),
    'a calibration discard': build(Wire.encodeAnalogCalDiscard, [1], [0]),
    'a calibration clear': build(Wire.encodeAnalogCalClear, [1], [0]),
    'the analog sampler': build(Other.encodeSetAnalogInConfig, [3, 100], [[1, 2], 100], [1, 100]),
    'a panel scan (action 1)': build(Wire.encodePanelInventoryScan, [1]),
    'clear the frame-timing counts': build(Wire.encodeClearMetronome),
    'a pattern in mode 4': out.trialMode4,
    'a pattern at the range stored in its file': out.trialStored,
    'the SD archive': build(Other.encodeGetSdArchive),
    'a telemetry block': build(Wire.encodeGetTelemetryBlock, [0xffffffff, 178, 0], [0, 100, 0], [0]),
    'the crash report': build(Wire.encodeGetCrashReport),
    'a stopped panel read': build(Wire.encodeGetPanelDiag, [1]),
    'the PWM period': build(Wire.encodeSetDio34PwmPeriod, [1000], [3, 1000]),
    'the PWM timeout': build(Other.encodeSetDio34PwmTimeout, [10], [3, 10])
};
// Each of them as the page's link writes it (js/g6/frame.js, request number 9); only the page's own.
const twin = {};
(function walk(v) {
    if (typeof v === 'string') {
        let w = null;
        const c = typed.get(v);
        if (c) w = hex(Frame.commandFrame(c, 9));
        twin[v] = w;
    } else if (v && typeof v === 'object') Object.values(v).forEach(walk);
})(out);
out.twin = twin;
process.stdout.write(JSON.stringify(out));
"""


def node_frames():
    node = shutil.which('node')
    if not node:
        return None
    r = subprocess.run([node, '-e', NODE_JS, str(root)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr)
        return None
    return json.loads(r.stdout)


class FakeTrace:
    def __init__(self):
        self.lines = []

    def line(self, kind, data):
        self.lines.append((kind, bytes(data) if isinstance(data, (bytes, bytearray)) else data))


# ───────── the tests speak the command form and the reply form; the fakes stand at the wire ─────────
#
# A request in these tests is a command in the command form ([n, opcode, arguments…]), and
# what a fake controller answers is written in the reply form ([n, status, opcode,
# payload…]): the layouts the pass passes around (scripts/studio-smoke/g6_bench_hw_frame.py).
# On the wire, both are frames of wire format version 2 with a request number. The fakes
# change one into the other at the two edges of the bridge, with the frame file's own
# functions, so that a test reads as what was asked and what was answered, and the bridge
# gets and writes the bytes it gets and writes with a controller.

def old_replies(data):
    """Bytes in the reply form → [(status, opcode, payload), …]. Every reply must be whole."""
    data, out = bytes(data), []
    while data:
        n = data[0]
        assert n >= 2 and len(data) >= 1 + n, 'not whole replies in the reply form: %s' % data.hex(' ')
        out.append((data[1], data[2], data[3:1 + n]))
        data = data[1 + n:]
    return out


def old_form(replies):
    """[(status, opcode, payload), …] → the bytes of the reply form."""
    return b''.join(bytes([2 + len(p), s, e]) + bytes(p) for s, e, p in replies)


def old_commands(data):
    """Bytes in the command form (one command or several) → [command, …]."""
    data, out = bytes(data), []
    while data:
        if data[0] == 0x32 and len(data) >= 3 and len(data) >= 3 + (data[1] | data[2] << 8):
            n = 3 + (data[1] | data[2] << 8)
        else:
            n = 1 + data[0]
        assert len(data) >= n, 'not whole commands in the command form: %s' % data[:16].hex(' ')
        out.append(data[:n])
        data = data[n:]
    return out


class Raw(bytes):
    """Bytes that go to the bridge as they are (they are already what is on the wire)."""


class Cut(bytes):
    """Replies in the reply form whose last frame is cut on the wire: `drop` bytes of the
    end are not sent."""

    def __new__(cls, data, drop):
        out = bytes.__new__(cls, data)
        out.drop = drop
        return out


class Numbers:
    """The request numbers of a host: 1 to 255, one up a request."""

    def __init__(self, first=1):
        self.next = first

    def take(self):
        no, self.next = self.next, self.next % 255 + 1
        return no


OPCODE_FIRST = (0x83, 0x85, 0xE0)  # requests of the old wire form that never were in the command form


def framed(cmd, no=7):
    """One command (command form) as the frame a host writes, with request number `no`.

    A command the wire format does not have (a retired one, an upload of the old form, one
    longer than a command may be) is put into a frame all the same: the page's link does
    not write it, and the guard must hold it back if it ever came."""
    cmd = bytes(cmd)
    try:
        return wire.command_to_wire(cmd, no)
    except ValueError:
        if cmd[0] in OPCODE_FIRST and len(cmd) != 1 + cmd[0]:
            return wire.build_frame(no, cmd[0], cmd[1:])
        assert len(cmd) == 1 + cmd[0], 'not a command in the command form: %s' % cmd[:16].hex(' ')
        return wire.build_frame(no, cmd[1], cmd[2:])


def reply_frames(data, no):
    """Replies in the reply form as the frames a controller writes, all with number `no`."""
    return b''.join(wire.reply_to_wire(s, e, p, no) for s, e, p in old_replies(data))


def cmd_of(data):
    """A frame the bridge wrote → the command in the command form."""
    return bytes(wire.command_from_wire(bytes(data)))


def is_cmd(data, cmd):
    """Is `data` the whole frame of the command `cmd`?"""
    try:
        return cmd_of(data) == cmd
    except wire.BadFrame:
        return False


def other_no(no):
    """A request number that is not `no`: the number an old reply has.

    It is half a round away from `no` in `no`'s own range of the bridge (1 to 127, or 128
    to 255: `Bridge.ORDINARY_MAX`), so no request of a short test has had it. The bridge
    starts both ranges at a random place, and a number it has already answered with that
    opcode is not an old reply to it but a second answer (it gives up the order). The
    rule before, `(no + 126) % 255 + 1`, gave 255 for 128: the number of the request
    before it whenever the random start was one of the last two of the range."""
    if no > 127:
        return 128 + (no - 128 + 64) % 128
    return 1 + (no - 1 + 63) % 127


def wrong_sum(status, opcode, payload, req_no):
    """A reply as the frame a controller writes, with a wrong check sum, as `Raw` bytes.

    The wrong sum is escaped like a right one, so with every request number this is a
    whole frame whose sum is wrong. A bit flipped in the last byte on the wire is not:
    for 4 request numbers of 255 that byte becomes a marker or an escape byte, or is
    the second byte of an escape, and the bytes are then no frame at all."""
    body = bytes([status]) + bytes(payload)
    n = 1 + len(body)
    core = bytes([n & 0xFF, n >> 8, req_no & 0xFF, opcode & 0xFF]) + body
    crc = wire.crc16(core) ^ 0x4000
    core += bytes([crc & 0xFF, crc >> 8])
    return Raw(bytes([wire.MARKER]) + core.replace(b'\xF6', b'\xF6\x02').replace(b'\xF5', b'\xF6\x01'))


class Numbered:
    """What a fake controller knows of the requests it took: `writes` in the command form,
    `wire_writes` as they were written, `numbers` their request numbers."""

    def __init__(self):
        self.writes = []
        self.wire_writes = []
        self.numbers = []
        self.by_op = {}  # opcode → the number of the last request with it

    def took(self, data):
        """The device has taken `data` (one frame of the bridge). → the command form."""
        cmd = wire.command_from_wire(bytes(data))
        self.wire_writes.append(bytes(data))
        self.writes.append(bytes(cmd))
        self.numbers.append(cmd.req_no)
        self.by_op[wire.opcode_of(cmd)] = cmd.req_no
        return bytes(cmd)

    def number_for(self, opcode):
        """The number a reply with `opcode` carries when the test names none: the number of
        the last request with that opcode (a late or a second answer to it); with no such
        request, a number no request of the last hundred had."""
        if opcode in self.by_op:
            return self.by_op[opcode]
        return ((self.numbers[-1] if self.numbers else 0) + 149) % 255 + 1

    def frames(self, data, no=None):
        """Reply-form bytes → what goes over the wire. `Raw` stays as it is."""
        if isinstance(data, Raw):
            return bytes(data)
        out = b''.join(wire.reply_to_wire(s, e, p, no if no is not None else self.number_for(e)) for s, e, p in old_replies(data))
        return out[:-data.drop] if isinstance(data, Cut) else out


class FakeDevice(Numbered):
    """Records what is written. `answer(command)` gives what the device sends back.

    `answer` gets the command form and answers in the reply form; the answer goes out as
    frames with the number of the request."""

    def __init__(self, answer=None, slow=0.0):
        super().__init__()
        self.on_data = None
        self.answer = answer
        self.slow = slow

    def flush_input(self):
        pass

    def say(self, data, after=0.0, no=None):
        """The device sends `data` (after `after` seconds): replies in the reply form, as
        frames with the request number `no` (see `number_for`), or `Raw` bytes."""
        out = self.frames(data, no)
        loop = asyncio.get_running_loop()
        if after:
            loop.call_later(after, self.on_data, out, None)
        else:
            loop.call_soon(self.on_data, out, None)

    async def write(self, data):
        if self.slow:
            await asyncio.sleep(self.slow)
        cmd = self.took(data)
        back = self.answer(cmd) if self.answer else b''
        if back:
            self.say(back, no=None if isinstance(back, Raw) else self.numbers[-1])


class FakeWS:
    """The page's end of the WebSocket: an async iterator over what the page writes.

    A test puts requests in the command form into `q` (one or several a message); the
    bridge gets them as the frames the page's link writes, with the page's request numbers
    (`nos`; `numbers`: the ones used so far). `Raw` bytes and text go through as they are.
    `sent` is what the bridge passed on to the page, a chunk an entry, in the reply form
    (`sent_wire`: the bytes)."""

    def __init__(self, path=None, first=None):
        self.q = asyncio.Queue()
        self.closed = False
        self.sent = []
        self.sent_wire = []
        self.nos = Numbers(first if first is not None else 1)
        self.numbers = []
        self.rx = wire.Replies()
        if path is not None:
            self.path = path

    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.q.get()
        if msg is None:
            raise StopAsyncIteration
        if isinstance(msg, (Raw, str)):
            return msg
        out = b''
        for cmd in old_commands(msg):
            self.numbers.append(self.nos.take())
            out += wire.command_to_wire(cmd, self.numbers[-1])
        return out

    async def send(self, data):
        self.sent_wire.append(bytes(data))
        self.sent.append(old_form(self.rx.feed(bytes(data))))

    async def close(self, code=1000, reason=''):
        self.closed = True
        await self.q.put(None)


def frame_tests():
    """The wire form of the pass (g6_bench_hw_frame.py): wire format version 2, against
    the test vectors of the firmware session, and the same form as the JavaScript twin."""
    import hashlib
    check(wire.FORM == 'frame-v2' and wire.VERSION == 2 and wire.HAS_REQUEST_NUMBER is True, 'the wire form is wire format version 2: frames with a request number, the marker escaped inside')
    check(hw.Frames is wire.Replies, 'the reply reader of the pass is the one of the frame file')
    js = (root / 'js' / 'g6' / 'frame.js').read_text()
    check("const FORM = '%s';" % wire.FORM in js and 'const VERSION = %d;' % wire.VERSION in js
          and 'const FEATURE_BIT = %d;' % wire.FEATURE_BIT in js and 'const ESCAPE = 0xf6;' in js and wire.ESCAPE == 0xF6,
          'the JavaScript twin (js/g6/frame.js) writes the same form')
    check(all('const %s = %d;' % (name, getattr(wire, name)) in js for name in ('MAX_N_TO_CONTROLLER', 'MAX_N_COMMAND', 'MAX_N_REPLY')),
          'and has the same three length limits', [getattr(wire, n) for n in ('MAX_N_TO_CONTROLLER', 'MAX_N_COMMAND', 'MAX_N_REPLY')])
    check(wire.crc16(b'123456789') == 0x29B1, 'the check sum is CRC-16/CCITT-FALSE ("123456789" gives 0x29B1)')

    def read(chunks, limit):
        """The frames a reader finds in a byte stream that comes in these pieces."""
        out, buf = [], bytearray()
        for chunk in chunks:
            buf += chunk
            while buf:
                got = wire.take_frame(buf, limit)
                if got is None:
                    break
                del buf[:got.used]
                if isinstance(got, wire.Frame):
                    out.append([got.req_no, got.opcode, got.body.hex()])
        return out

    # ── the test vectors ──
    fixture = (root / 'tests' / 'fixtures' / 'g6-command-frame-vectors-v2.json').read_bytes()
    check(hashlib.sha256(fixture).hexdigest() == '1bb0d197bc81b4e974a2215f5a3dc86b30c8c73cd188f6f15ffb48e75c0af893',
          'the vectors are the ones of wire format version 2 (the same file the JavaScript test reads)')
    vectors = json.loads(fixture)
    bad = []
    for v in vectors['frames']:
        body, frame, no, op = bytes.fromhex(v['body']), bytes.fromhex(v['frame']), v['request'], v['opcode']
        to_controller = v['direction'] == 'host to controller'
        limit = wire.MAX_N_TO_CONTROLLER if to_controller else wire.MAX_N_REPLY
        if wire.build_frame(no, op, body) != frame:
            bad.append((v['name'], 'built'))
        if wire.MARKER in frame[1:]:
            bad.append((v['name'], 'a marker behind the first byte'))
        got = wire.take_frame(frame, limit)
        if not isinstance(got, wire.Frame) or tuple(got) != (len(frame), no, op, body):
            bad.append((v['name'], 'read'))
        cuts = range(1, len(frame)) if len(frame) < 600 else list(range(1, len(frame), len(frame) // 40)) + [len(frame) - 1]
        if any(wire.take_frame(frame[:cut], limit) is not None for cut in cuts):
            bad.append((v['name'], 'cut: not "wait"'))
        flipped = bytearray(frame)
        flipped[len(frame) // 2] ^= 0x10
        if read([bytes(flipped)], limit):
            bad.append((v['name'], 'one bit wrong: still a frame'))
        if to_controller:
            span = wire.command_span(frame)
            try:
                cmd = wire.command_from_wire(frame)
            except wire.BadFrame:
                cmd = None  # (an upload chunk: longer than the command form holds)
            if span is None or span.opcode != op or span.stream != (op == 0x32):
                bad.append((v['name'], 'span'))
            if cmd is not None and (cmd.req_no != no or wire.opcode_of(cmd) != op or wire.command_to_wire(cmd, no) != frame):
                bad.append((v['name'], 'command form'))
            if cmd is None and len(body) <= 253:
                bad.append((v['name'], 'no command form'))
        elif no != wire.UNASKED:
            reader = wire.Replies()
            got = reader.feed(frame)
            if len(got) != 1 or tuple(got[0]) != (body[0], op, body[1:]) or got[0].req_no != no or reader.stray or wire.reply_to_wire(body[0], op, body[1:], no) != frame:
                bad.append((v['name'], 'reply'))
        else:
            reader = wire.Replies()
            if reader.feed(frame) or reader.unasked != [(op, body)]:
                bad.append((v['name'], 'unasked'))
    check(len(vectors['frames']) == 24 and not bad,
          'the 24 frames of the vectors: built, read, cut, with one bit wrong, as commands and as replies; none has a marker behind its first byte', bad)
    bad = []
    for v in vectors['sequences']:
        pieces = [bytes.fromhex(w[1]) for w in v['writes']]
        if read(pieces, wire.MAX_N_TO_CONTROLLER) != v['expect']:
            bad.append((v['name'], 'as written'))
        if read([bytes([x]) for x in b''.join(pieces)], wire.MAX_N_TO_CONTROLLER) != v['expect']:
            bad.append((v['name'], 'a byte at a time'))
    check(len(vectors['sequences']) == 19 and not bad,
          'the 19 sequences for the controller\'s reader: the commands that run are the ones of the vectors, with the bytes as written and a byte at a time (no rule has a time in it)', bad)
    bad = []
    for v in vectors['replies']:
        data = bytes.fromhex(v['bytes'])
        if read([data], wire.MAX_N_REPLY) != v['expect'] or read([bytes([x]) for x in data], wire.MAX_N_REPLY) != v['expect']:
            bad.append((v['name'], 'frames'))
        reader = wire.Replies()
        got = [[r.req_no, r[1], (bytes([r[0]]) + r[2]).hex()] for r in reader.feed(data)]
        if got != [e for e in v['expect'] if e[0] != 0] or [[0, k, b.hex()] for k, b in reader.unasked] != [e for e in v['expect'] if e[0] == 0]:
            bad.append((v['name'], 'replies'))
    check(len(vectors['replies']) == 6 and not bad, 'the 6 byte streams for a host\'s reader: the frames found are the ones of the vectors', bad)

    # ── escapes ──
    both = wire.build_frame(0xF5, 0xF6, bytes([0xF5, 0xF6, 0x01, 0x02, 0xF6, 0xF5]))
    got = wire.take_frame(both, wire.MAX_N_REPLY)
    check(wire.MARKER not in both[1:] and isinstance(got, wire.Frame) and tuple(got) == (len(both), 0xF5, 0xF6, bytes([0xF5, 0xF6, 0x01, 0x02, 0xF6, 0xF5])),
          'a frame whose request number, opcode and body hold both special bytes: no marker behind its first byte, and it reads back', both.hex(' '))
    worst = wire.build_frame(18, 0x32, bytes([0xF5]) * 8124)
    check(len(worst) >= 6 + 2 * 8124 and tuple(wire.take_frame(worst, wire.MAX_N_TO_CONTROLLER))[1:] == (18, 0x32, bytes([0xF5]) * 8124),
          'the longest frame with every body byte F5 is twice as long on the wire, and reads back', len(worst))

    # ── commands ──
    STOP_W = bytes.fromhex('f501000730b05d')
    check(wire.command_to_wire(hw.STOP, 7) == STOP_W, 'Stop with request number 7 is the frame of the vectors')
    refusals = 0
    for bad_no in (0, 256, -1, None, 1.0):
        try:
            wire.command_to_wire(hw.STOP, bad_no)
        except ValueError:
            refusals += 1
    check(refusals == 5, 'a command is not written with a request number outside 1 to 255 (0 is the controller\'s own)')
    refusals = []
    for name, cmd in (('a raw download', bytes([0x03, 0x84, 1, 0])), ('the SD archive', bytes([0x01, 0x8A])), ('an upload of the old form', bytes([0x85, 1, 0]) + bytes(40)),
                      ('half a command', bytes([0x05, 0xAC])), ('one byte', bytes([0x01]))):
        try:
            wire.command_to_wire(cmd, 1)
            refusals.append(name)
        except ValueError:
            pass
    check(not refusals, 'not written: the retired commands, an upload of the old form, a command that is not whole', refusals)
    # An upload of the old form whose size also fits the command form: [0x85, index 1, 123 as
    # u64, 123 bytes] is 134 bytes, "a length byte 0x85 and 133 bytes that follow", and its
    # second byte would be the opcode: 0x01, a reset (review of 2026-12-31).
    upload123 = bytes([0x85, 1, 0]) + (123).to_bytes(8, 'little') + bytes(123)
    fw216 = bytes([0xE0]) + (216).to_bytes(8, 'little') + bytes(216)
    name128 = bytes([0x83, 1, 0, 128]) + bytes(128)
    refusals = []
    for name, cmd in (('a pattern upload of 123 bytes', upload123), ('a firmware upload of 216 bytes', fw216), ('a pattern name of 128 characters', name128)):
        try:
            wire.command_to_wire(cmd, 1)
            refusals.append(name)
        except ValueError as e:
            if 'old form' not in str(e):
                refusals.append('%s: %s' % (name, e))
    check(not refusals and all(len(c) == 1 + c[0] for c in (upload123, fw216, name128)) and upload123[1] == 0x01 and wire.old_form(upload123)
          and not wire.old_form(hw.STOP) and not wire.old_form(bytes([0x85, 0xB1, 0x29, 64]) + bytes(130)),
          'an upload of the old form that also fits the command form (its second byte would be the opcode: 0x01, a reset) is refused as the upload it is', refusals)
    # An old form cut short is no whole old form and can fit the command form (an upload of
    # 124 bytes less its last byte: 134 bytes, second byte 0x01). Every command that starts
    # with 0x83, 0x85 or 0xE0 is refused: the bytes do not say what was meant.
    cut124 = (bytes([0x85, 1, 0]) + (124).to_bytes(8, 'little') + bytes([7]) * 124)[:-1]
    refusals = []
    for name, cmd in (('an upload of 124 bytes less its last byte', cut124),
                      ('a command with 131 bytes after its length byte', bytes([0x83, 0xB1, 0x29, 64]) + bytes(128)),
                      ('a command with 133 bytes after its length byte', bytes([0x85, 0xB1, 0x29, 64]) + bytes(130)),
                      ('a command with 224 bytes after its length byte', bytes([0xE0, 0xB1, 0x29, 64]) + bytes(221))):
        try:
            wire.command_to_wire(cmd, 1)
            refusals.append(name)
        except ValueError as e:
            if 'cut short' not in str(e):
                refusals.append('%s: %s' % (name, e))
    check(not refusals and len(cut124) == 1 + cut124[0] and cut124[1] == 0x01 and not wire.old_form(cut124)
          and len(wire.command_to_wire(bytes([0x84, 0xB1, 0x29, 64]) + bytes(129), 1)) > 0,
          'a command that starts like an old form (an upload cut short fits the command form, opcode 0x01) is refused; one byte longer or shorter is written', refusals)
    long254 = bytes([255, 0xB1]) + bytes(254)
    try:
        back = wire.command_from_wire(wire.command_to_wire(long254, 9))
    except ValueError as e:
        back = e
    check(isinstance(back, bytes) and bytes(back) == long254 and back.req_no == 9,
          'a command with a body of 254 bytes is read back as the same command (the length byte counts the opcode and the body)', back)
    check(len(wire.command_to_wire(bytes([255, 0xB1]) + bytes(254), 1)) == 255 + 6 and wire.MAX_N_COMMAND == 255,
          'a command of 255 bytes is the longest one (the limit of the wire format, and the most the command form holds)')
    long_i2c = bytes([0x32, 0xB1, 0x29, 46]) + bytes(46) + bytes([0])  # an I2C write of 46 bytes: 50 bytes follow the length byte, which is 0x32
    check(wire.opcode_of(bytes([0x01, 0x30])) == 0x30 and wire.opcode_of(bytes([0x32, 0x02, 0x00, 1, 2])) == 0x32 and wire.opcode_of(long_i2c) == 0xB1
          and wire.command_from_wire(wire.command_to_wire(long_i2c, 9)) == long_i2c,
          'the opcode of a command, of a streamed frame, and of a command of 50 bytes (its length byte is the opcode of a streamed frame)')
    stream = bytes([0x32, 0x04, 0x01]) + bytes(260)
    w = wire.command_to_wire(stream, 200)
    back = wire.command_from_wire(w)
    check(w[3] == 200 and w[4] == 0x32 and back == stream and back.req_no == 200, 'a streamed frame goes out as one frame and comes back in the command form')
    block = bytes([0x08, 0x8C, 1, 0, 0, 0, 0, 0, 184])
    w = wire.command_to_wire(block, 3)
    check(w[1:3] == bytes([9, 0]) and w[5:13] == bytes([1, 0, 0, 0, 0, 0, 184, 0]) and wire.command_from_wire(w) == block,
          'a block read is written with a 16-bit length, and reads back with the 8-bit one of the command form')
    wide = wire.build_frame(3, 0x8C, bytes([1, 0, 0, 0, 0, 0, 0x00, 0x10]))
    check(wire.command_from_wire(wide) == bytes([0x09, 0x8C, 1, 0, 0, 0, 0, 0, 0x00, 0x10]) and wire.command_to_wire(wire.command_from_wire(wide), 3) == wide,
          'a block read of 4096 bytes keeps its 16-bit length, and is written again byte for byte')
    check(wire.command_span(b'') is None and wire.command_span(STOP_W[:4]) is None, 'four bytes of a frame: its opcode cannot be told yet')
    check(tuple(wire.command_span(STOP_W[:5])) == (1, 0x30, False), 'the length and the opcode of a command are told from the first five bytes of its frame')
    check(tuple(wire.command_span(w[:5])) == (8, 0x8C, False), 'of a block read: the length it has in the command form')
    check(tuple(wire.command_span(wire.command_to_wire(stream, 1)[:5])) == (260, 0x32, True), 'of a streamed frame: its byte count')
    esc_no = wire.command_to_wire(bytes([0x01, 0x1E]), 0xF5)
    check(wire.command_span(esc_no[:5]) is None and tuple(wire.command_span(esc_no[:6])) == (1, 0x1E, False),
          'with an escaped request number the opcode is one byte further on: it is told when it is there')
    no_frames = (bytes([0x01, 0x30]), bytes([0xF5, 0, 0, 1, 0x30]), bytes([0xF5, 0xBE, 0x1F, 1, 0x32]))
    check(all(wire.command_span(x) is None for x in no_frames) and [wire.take_frame(x, wire.MAX_N_TO_CONTROLLER) for x in no_frames] == [(2, 'outside'), (3, 'length'), (3, 'length')],
          'bytes of the old form, a frame of length 0 and one above 8125 bytes are no frame')
    refusals = []
    for name, data in (('a cut frame', STOP_W[:-1]), ('a wrong check sum', STOP_W[:-1] + bytes([STOP_W[-1] ^ 1])), ('a frame and a byte', STOP_W + b'\x00'),
                       ('the old form', hw.STOP), ('a command above the command form', wire.build_frame(1, 0xB1, bytes(300)))):
        try:
            wire.command_from_wire(data)
            refusals.append(name)
        except wire.BadFrame:
            pass
    check(not refusals, 'not taken as a command: a cut frame, a wrong check sum, more than one frame, the old form, a body the command form cannot hold', refusals)

    bad = []
    for size in [*range(4, 300), 4100]:
        chunk_w = wire.build_frame(7, 0x89, bytes(size))
        chunk = wire.command_from_wire(chunk_w)
        if wire.opcode_of(chunk) != 0x89 or wire.command_to_wire(chunk, chunk.req_no) != chunk_w:
            bad.append(size)
    check(not bad, 'a part of an upload comes back as the same frame, with every length', bad)
    try:
        wire.command_to_wire(bytes([0x00, 0xB1]) + bytes(300), 1)
        check(False, 'its form is refused for another command')
    except ValueError:
        check(True, 'its form is refused for another command')

    # ── the three reading rules ──
    T = wire.take_frame
    lim = wire.MAX_N_TO_CONTROLLER
    all_on = wire.command_to_wire(bytes([0x02, 0xFF, 0x03]), 8)
    check(T(all_on[:5] + STOP_W, lim) == (5, 'unfinished') and T(bytes([0xF5]) + STOP_W, lim) == (1, 'unfinished'),
          'a marker always starts a new frame: the unfinished one before it is dropped, up to that marker')
    check(T(all_on[:5] + bytes([0xF6, 0x03]) + all_on[5:], lim) == (7, 'escape') and T(all_on[:5] + bytes([0xF6]) + STOP_W, lim) == (6, 'unfinished')
          and T(all_on[:5] + bytes([0xF6]), lim) is None,
          'the escape byte before a byte other than 01 and 02 ends the frame (that byte goes with it); before a marker the frame counts as unfinished, and the marker starts a frame; the escape byte alone waits')
    wrong = all_on[:-1] + bytes([all_on[-1] ^ 0x01])
    check(T(wrong + STOP_W, lim) == (len(wrong), 'sum'), 'a whole frame with a wrong check sum is dropped as a whole: it is not searched for another frame')
    hidden = wire.build_frame(19, 0x89, bytes(4) + wire.build_frame(8, 0xFF, bytes([0])) + bytes(20))
    check(wire.MARKER not in hidden[1:] and all(read([hidden[:cut] + STOP_W], lim) == [[7, 0x30, '']] for cut in range(1, len(hidden))),
          'an upload chunk whose data are a whole "all on at range 0" frame, cut at any byte, with Stop behind it: Stop is read and nothing else (the frame inside is never a frame on the wire)')

    # ── replies: frames with a request number, not a byte search ──
    R = wire.reply_to_wire
    f = hw.Frames()
    stop_ok = R(0, 0x30, b'', 5)
    got = f.feed(stop_ok)
    check(got == [(0, 0x30, b'')] and got[0].req_no == 5, 'a Stop reply is one frame, and carries the number of its request')
    inner = R(0, 0x95, stop_ok, 6)
    got = f.feed(inner)
    check(got == [(0, 0x95, stop_ok)] and got[0].req_no == 6 and not f.suspect, 'a whole Stop reply inside the payload of another reply stays inside it')
    check(f.feed(inner[:9]) == [] and f.partial == 9, 'half a reply is not a reply yet')
    check(f.feed(inner[9:]) == [(0, 0x95, stop_ok)] and f.partial == 0 and not f.suspect, 'its last bytes finish it')
    mode = R(0, 0x1E, bytes(16), 9)
    f = hw.Frames()
    got = f.feed(mode[:12] + stop_ok)
    check(got == [(0, 0x30, b'')] and got[0].at == 12 and f.partial == 0 and f.suspect and f.stray == 12 and f.cut == 1 and f.bad_sums == 0,
          'a reply that is cut (12 of 24 bytes) and a Stop reply behind it: the marker of the Stop reply ends the cut one, and the Stop reply is read at once', (got, f.stray, f.cut))
    f = hw.Frames()
    got = f.feed(mode[:-1] + bytes([mode[-1] ^ 0x40]) + stop_ok)
    check(got == [(0, 0x30, b'')] and f.bad_sums == 1 and f.stray == len(mode), 'a reply with a wrong check sum is dropped and counted, and the next one is read', (got, f.stray, f.bad_sums))
    f = hw.Frames()
    check(f.feed(bytes([0x02, 0x00, 0x30, 0x00])) == [] and f.suspect and f.stray == 4 and f.partial == 0, 'bytes that are no frame (a reply of the old form) are dropped and counted, and mark the stream')
    f.reset()
    check(not f.suspect and f.feed(stop_ok) == [(0, 0x30, b'')], 'after a fresh start the stream reads again')
    f = hw.Frames()
    check(f.feed(wire.build_frame(0, 0x01, b'boot ok') + stop_ok) == [(0, 0x30, b'')] and f.unasked == [(0x01, b'boot ok')] and not f.suspect and f.stray == 0,
          'a frame the controller sends unasked (request number 0: debug text) is no reply, and no doubt about the stream')
    f = hw.Frames()
    check(f.feed(wire.build_frame(5, 0x30)) == [] and f.stray == 7 and f.suspect, 'a frame with a request number and no status byte is no reply')
    f = hw.Frames()
    big = R(0, 0x8C, bytes(4096 + 12), 77)
    got = f.feed(big)
    check(len(got) == 1 and len(got[0][2]) == 4108 and got[0].size == len(big), 'the longest reply (a block read of 4096 bytes) is read')
    f = hw.Frames()
    check(f.feed(wire.build_frame(77, 0x8C, bytes(4110))[:300]) == [] and f.stray == 300 and f.partial == 0, 'a length above the longest reply is no frame: it is not waited for')
    f = hw.Frames()
    data = R(0, 0x17, bytes([0xF5, 0x01]), 4)
    cut = data.index(bytes([0xF6])) + 1  # cut inside the escape
    got = f.feed(data[:cut])
    got2 = f.feed(data[cut:] + stop_ok)
    check(got == [] and got2 == [(0, 0x17, bytes([0xF5, 0x01])), (0, 0x30, b'')] and f.stray == 0, 'a reply that comes in two pieces, parted inside an escape, is read whole')

STOP_OK = bytes([0x02, 0x00, 0x30])
DOG_STOP = framed(hw.STOP, 255)  # the watchdog's Stop: a frame of its own, made before the pass starts


def half_and_rest(no):
    """A reply to a block read (request number 5) in two parts, as they are on the wire:
    its first 8 bytes, and its rest. The payload holds a whole acknowledgment of Stop with
    the request number `no`: when the first part is thrown away, the rest reads as that."""
    inner = wire.reply_to_wire(0, 0x30, b'', no)
    outer = wire.reply_to_wire(0, 0x8C, bytes(3) + inner, 5)
    return Raw(outer[:8]), Raw(outer[8:])


def controller(frame):
    if frame == hw.STOP:
        return STOP_OK
    return bytes([0x02, 0x00, frame[1]])


class Arena:
    """A controller with a mode record: what the end of the pass talks to."""

    def __init__(self, selected=0, running=True, stop_works=True, record=True, all_on_range=3):
        self.selected, self.running, self.stop_works, self.record = selected, running, stop_works, record
        self.all_on_range = all_on_range
        self.roles = {}
        self.d34 = None
        # Digital IO 3 / 4 and their PWM; one panel's table (mode, four on-times in ns)
        self.outputs, self.period, self.duty = False, 1000, {3: 0, 4: 0}
        self.table = (1, [7700, 9900, 16100, 11300])
        self.stop_ends_pwm = True  # False: a controller that leaves a duty after Stop
        self.table_read = True   # False: the panel gives no valid reply to the table read
        self.table_flags = 0x01  # flags of the table read: bit 0 = the scan runs this table
        self.table_set = 0       # the result byte of a table request (0 = as requested)
        self.edges = 0           # the edge recording of Digital IO 3 / 4
        self.d34_sticks = False  # True: a new direction is acknowledged and not taken
        self.stop_acks = None    # a number: only that many Stops are answered
        self.roles_read = self.d34_read = True  # False: the read of the roles / of the direction is refused
        self.fw = None           # the firmware record it answers 0xCB with (None: an empty acknowledgment)

    def pwm_record(self):
        rec = bytearray(16)
        rec[0], rec[1] = 1, 0x01 | (0x02 if self.outputs else 0) | (0x04 if any(self.duty.values()) else 0)
        rec[2:4], rec[4:6] = self.duty[3].to_bytes(2, 'little'), self.duty[4].to_bytes(2, 'little')
        rec[6:10] = self.period.to_bytes(4, 'little')
        rec[14] = 10
        return bytes(rec)

    def __call__(self, frame):
        op = frame[1]
        if op == 0x93:
            return bytes([2 + 16, 0, 0x93]) + self.pwm_record()
        if op == 0x92:
            if not self.outputs:
                return bytes([0x02, 0x01, 0x92])  # only while the ports are outputs
            if frame[0] == 4:
                self.duty[frame[2]] = frame[3] | frame[4] << 8
            elif frame[0] == 5:
                self.period = int.from_bytes(frame[2:6], 'little')
            return bytes([2 + 16, 0, 0x92]) + self.pwm_record()
        if op == 0xDC:
            if self.running:
                return bytes([0x02, 10, 0xDC])  # the display must be stopped
            if not self.table_read:
                return bytes([0x02, 0x01, 0xDC])
            page = bytes([1, self.table_flags, self.table[0]]) + b''.join(w.to_bytes(2, 'little') for w in self.table[1]) + bytes([0xFF]) + bytes(8)
            return bytes([2 + 21, 0, 0xDC, 0]) + page
        if op == 0xDD:
            if self.running:
                return bytes([0x02, 10, 0xDD])
            if self.table_set == 0:
                self.table = (frame[5], [frame[6 + 2 * i] | frame[7 + 2 * i] << 8 for i in range(4)])
            return bytes([2 + 4, 0, 0xDD, frame[2], frame[3], 1 if self.table_set == 0 else 0, self.table_set])
        if op == 0xAF:
            if not self.d34_read:
                return bytes([0x02, 0x01, 0xAF])
            return bytes([2 + 7, 0, 0xAF, 0x01, int(self.outputs), self.edges, 0, 0, 0, 0])
        if op == 0xCB and self.fw is not None:
            return bytes([2 + len(self.fw), 0, 0xCB]) + self.fw
        if op == 0xAD:
            if not self.roles_read:
                return bytes([0x02, 0x01, 0xAD])
            return bytes([2 + 4, 0, 0xAD, self.roles.get(1, 0), 0, self.roles.get(2, 0), 0])
        if op == 0x30:
            if self.stop_acks is not None:
                if self.stop_acks <= 0:
                    return None
                self.stop_acks -= 1
            if self.stop_works:
                self.running = False
            if self.stop_ends_pwm:
                self.duty = {3: 0, 4: 0}
            return STOP_OK
        if op == 0x1E:
            if not self.record:
                return bytes([0x02, 0x01, 0x1E])  # status 1: the command is not known
            rec = bytearray(16)
            rec[0], rec[1], rec[2], rec[7], rec[13], rec[14], rec[15] = 2, self.selected, self.selected, int(self.running), self.all_on_range, 6, 2
            return bytes([2 + len(rec), 0, 0x1E]) + bytes(rec)
        if op == 0x1D:
            self.selected = frame[2]
        if op == 0xAC:
            self.roles[frame[2]] = frame[3]
        if op == 0xAE:
            self.d34 = (frame[2], frame[3])
            if not self.d34_sticks:
                self.outputs, self.edges, self.duty = frame[2] == 1, frame[3], {3: 0, 4: 0}  # a new direction ends a PWM
        return bytes([0x02, 0x00, op])


def mode_record(running=False, selected=0, all_on_range=3):
    rec = bytearray(16)
    rec[0], rec[1], rec[2], rec[7], rec[13], rec[14], rec[15] = 2, selected, selected, int(running), all_on_range, 6, 2
    return bytes(rec)


D34_INPUTS = bytes([0x01, 0, 0, 0, 0, 0, 0])   # the ports are there, inputs
D34_OUTPUTS = bytes([0x01, 1, 0, 0, 0, 0, 0])
D34_ABSENT = bytes(7)
ROLES_IN = bytes([1, 0, 0, 0])                 # Digital IO 1 in_trigger, 2 off
ROLES_OUT1 = bytes([2, 0, 1, 0])               # Digital IO 1 out_programmable
FW_TAIL = b'4e666984' + b'2026-12-30' + b'some-branch'.ljust(24, b'\x00')  # sha, build date, branch: 42 bytes
FW_NO_D34 = bytes([2, 2, 10, 0x00]) + FW_TAIL  # the firmware record: a build without Digital IO 3 / 4
FW_D34 = bytes([2, 2, 10, 0x80]) + FW_TAIL     # a build with them (flags bit 7)
GET_FW = bytes([0x01, 0xCB])


def armed(floor=3, displays=True, **kw):
    """A guard that has read, on the wire, a mode record that says "stopped", and is armed."""
    g = hw.Guard(floor, **kw)
    g.reply(0, 0x1E, mode_record())
    why = g.arm(displays=displays)
    assert why is None, why
    return g


FED = Numbers()


def fed(g, frame):
    """The request (command form) through the guard as the bridge feeds it: as the frame
    the page writes. → the reason it is held back, None when it goes to the device."""
    if not isinstance(frame, Raw):
        frame = framed(frame, FED.take()) if frame[0] in OPCODE_FIRST else b''.join(framed(c, FED.take()) for c in old_commands(frame))
    out = g.feed(frame)
    if not out:
        return 'incomplete'
    for _, why, tag in out:
        if why is None and tag is not None:
            g.sent(tag)
    return out[-1][1]


def guard_tests(fr):
    h = bytes.fromhex
    missing = [k for k, v in fr['never'].items() if not v]
    check(not missing, 'every request of the "never" list could be built by its encoder', missing)

    # ── before the pass is armed: reads only ──
    for name, frame in fr['reads'].items():
        check(fed(hw.Guard(3), h(frame)) is None, 'not armed: the read "%s" is forwarded' % name, frame)
    for name, frame in fr['changes'].items():
        check(fed(hw.Guard(3), h(frame)) is not None, 'not armed: %s is held back' % name, frame[:40])
    g = hw.Guard(3)
    for frame in fr['reads'].values():
        fed(g, h(frame))
    cancels = sum(1 for frame in fr['reads'].values() if h(frame)[1] == 0x8D)  # let through like a read, counted apart
    check(g.writes == 0 and g.reads == len(fr['reads']) - cancels and g.cancels == cancels and not g.refused,
          'reads are counted as reads, not as changes, and the end of an open upload as neither', (g.reads, g.cancels, g.writes))

    # ── armed: the changes of the pass go through, and are counted ──
    g = armed()
    for name, frame in fr['changes'].items():
        check(fed(g, h(frame)) is None, 'armed: %s is forwarded' % name, g.closed)
    check(g.writes == len(fr['changes']) and g.reads == 0, 'each of them is counted as a change', g.writes)
    check(g.shown == {'all on': 1, 'pattern': 2, 'streamed frame': 1} and g.brightest == 3, 'and each display with its range', (g.shown, g.brightest))

    # ── the range floor, on requests the page's encoders built ──
    for floor in (2, 3):
        for r in range(7):
            ok = r >= floor
            for kind, frame in (('all on', fr['allOn'][r]), ('a pattern', fr['trial'][r]),
                                ('a streamed frame of 16 levels', fr['frame16'][r]), ('a streamed frame of 2 levels', fr['frame2'][r])):
                why = fed(armed(floor), h(frame))
                check((why is None) == ok, 'floor %d: %s at range %d is %s' % (floor, kind, r, 'forwarded' if ok else 'held back'), why)
    # one panel block of a streamed frame brighter than the others
    f = bytearray(h(fr['frame16'][4]))
    f[7 + 203 - 1] = 0
    check(fed(armed(), bytes(f)) is not None, 'a streamed frame with one panel at range 0 is held back')
    f[7 + 203 - 1] = 9
    check(fed(armed(), bytes(f)) is not None, 'a streamed frame with a byte that is not a range is held back')
    f = bytearray(h(fr['frame16'][4])[:-5])
    f[1], f[2] = (len(f) - 3) & 0xFF, (len(f) - 3) >> 8
    g = armed()
    check(g.feed(framed(bytes(f))[:5]) and g.closed, 'a streamed frame whose size is not whole panel blocks is held back at its length (the first five bytes of its frame), before its body')
    short = h(fr['trial'][3])[:13]
    check(fed(armed(), bytes([len(short) - 1]) + short[1:]) is not None, 'trial parameters too short to hold a range are held back')

    # ── never, whatever the options of the pass ──
    for name, frame in fr['never'].items():
        if not frame:
            continue
        g = armed(3, ao=True, dio=[1, 2], d34=True, windows=True)
        out = g.feed(framed(h(frame), FED.take()))
        check(bool(out) and out[-1][1] is not None and all(w is not None for _, w, _ in out), 'never forwarded: %s' % name, frame[:24])
        check(g.closed is not None and g.writes == 0, 'and the guard is closed by it: %s' % name)
    # An upload is held back at the first five bytes of its frame (its length and its opcode).
    for name in ('write a pattern file', 'a panel firmware file'):
        if fr['never'][name]:
            g = armed()
            out = g.feed(framed(h(fr['never'][name]))[:5])
            check(len(out) == 1 and out[0][1] is not None, '%s is held back at the first five bytes of its frame, not after a wait for the rest' % name, out)
    # What the guard is given here is what the page's link writes: the JavaScript frame
    # file and the Python one give the same bytes for every request the page can build.
    # (The name of a pattern file, 0x83, the pass never writes: its frame file refuses it.)
    differ, refused = [], set()
    for cmd, on_wire in fr['twin'].items():
        try:
            mine = wire.command_to_wire(h(cmd), 9).hex()
        except ValueError:
            mine = None
            refused.add(h(cmd)[0] if h(cmd)[0] in OPCODE_FIRST else h(cmd)[1])
        if on_wire and mine != on_wire and h(cmd)[0] != 0x83:
            differ.append((cmd[:24], on_wire and on_wire[:24], mine and mine[:24]))
    check(len(fr['twin']) > 100 and not differ, 'every request of the page is the same frame from js/g6/frame.js and from g6_bench_hw_frame.py (%d requests)' % len(fr['twin']), differ[:3])
    check(sorted(refused) == [0x83, 0x84, 0x85, 0x8A, 0xE0], 'and the pass refuses to write the raw downloads, the uploads of the old form and a file name', ['0x%02X' % o for o in sorted(refused)])

    # ── outputs on the BNCs: only with their option ──
    check(fed(armed(), h(fr['ao'])) is not None and fed(armed(ao=True), h(fr['ao'])) is None, 'Analog Out goes through only with --ao / --tee')
    check(fed(armed(ao=True), bytes([0x03, 0xA0, 0x89, 0x13])) is not None, 'Analog Out above 5000 mV is held back')
    check(fed(armed(), h(fr['role'][0])) is not None and fed(armed(), h(fr['roleIn'][0])) is not None, 'a Digital IO role is held back without --dio')

    def granted(ports=(), d34=False, **kw):
        g = armed(**kw)
        g.reply(0, 0xAF, D34_INPUTS)
        g.reply(0, 0xAD, ROLES_IN)
        for port in ports:
            g.grant_dio(port)
        if d34:
            g.grant_d34()
        return g

    # ── arming: only on a mode record the script itself read on the wire ──
    g = hw.Guard(3)
    check(g.arm() is not None and not g.armed, 'a guard that has seen no mode record on the wire does not arm')
    g.reply(0, 0x1E, mode_record())
    check(g.arm(now=time.monotonic() + 10) is not None and not g.armed, 'a mode record that is 10 s old does not arm the guard')
    check(g.arm() is None and g.armed, 'a mode record read just now that says "stopped" arms it')
    g = hw.Guard(3)
    g.reply(0, 0x1E, mode_record(running=True))
    check(g.arm() is not None, 'a mode record that says "a display runs" does not arm the guard')
    g.reply(0, 0x1E, mode_record())
    check(g.arm() is not None and not g.armed, 'and a later one that says "stopped" does not either: a display ran when the pass came (it may have ended by itself)')
    g = hw.Guard(3)
    g.reply(0, 0x1E, bytes(5))
    check(g.arm() is not None, 'a reply to the mode request that is not a mode record does not arm the guard')
    g = hw.Guard(3)
    g.reply(1, 0x1E, b'')
    check(g.arm() is not None, 'a refused mode request does not arm the guard')
    g = hw.Guard(3)
    g.reply(0, 0x1E, mode_record())
    g.unsure()
    check(g.arm() is not None, 'after replies that did not read as frames, the guard does not arm')

    # ── firmware without ranges: armed, and still no display ──
    g = armed(displays=False)
    check(all(fed(armed(displays=False), h(x)) is not None for x in (fr['allOn'][3], fr['trial'][3], fr['trialHold'], fr['frame16'][3])),
          'on firmware without ranges, all on, a pattern and a streamed frame are held back also when the pass is armed')
    check(fed(g, h(fr['changes']['All off'])) is None and fed(g, h(fr['changes']['Stop'])) is None, 'All off and Stop still go through there')

    # ── digital outputs with nobody at the arena: only on a controller that says it speaks the command frame ──
    C2_FRAME = bytes([1, 0x3F, 1, 2, 3, 4, 5, 6, 3, 0x00, 0x06, 0x12])     # feature bit 20 set
    C2_NO_FRAME = bytes([1, 0x3F, 1, 2, 3, 4, 5, 6, 3, 0x00, 0x06, 0x02])  # the same list without it
    check(wire.FEATURE_BIT == 20 and int.from_bytes(C2_FRAME[9:], 'little') >> 20 & 1 == 1 and int.from_bytes(C2_NO_FRAME[9:], 'little') >> 20 & 1 == 0,
          'feature bit 20 of the controller info reply says: this controller speaks the command frame')
    g = armed(dio=[1], need_frame=True)
    g.reply(0, 0xAF, D34_INPUTS)
    check('command frame' in (g.grant_dio(1) or '') and not g.may_drive, 'nobody at the arena, and no feature list was read on the wire: Digital IO 1 is not granted', g.grant_dio(1))
    g.reply(0, 0xC2, C2_NO_FRAME)
    check('command frame' in (g.grant_dio(1) or ''), 'nor with a feature list that does not have the bit', g.grant_dio(1))
    g.reply(1, 0xC2, b'')
    check('command frame' in (g.grant_dio(1) or ''), 'nor after a refused read of the list', g.grant_dio(1))
    g.reply(0, 0xC2, C2_FRAME)
    check(g.grant_dio(1) is None and g.may_drive == {1}, 'with the bit in the list the script read on the wire, it is granted', g.closed)
    g = armed(d34=True, need_frame=True)
    g.reply(0, 0xAD, bytes(4))
    check('command frame' in (g.grant_d34() or '') and not g.may_d34, 'the same for Digital IO 3 / 4: not granted without the bit', g.grant_d34())
    g.reply(0, 0xC2, C2_FRAME)
    check(g.grant_d34() is None and g.may_d34, 'and granted with it')
    g = armed(dio=[1], need_frame=False)
    g.reply(0, 0xAF, D34_INPUTS)
    check(g.grant_dio(1) is None, 'with somebody at the arena (--attended) the grant does not ask for the bit')

    g = armed(dio=[1], need_frame=True)
    g.reply(0, 0xAF, D34_INPUTS)
    g.reply(0, 0xC2, C2_FRAME)
    g.reply(1, 0xC2, b'')
    check(g.features is None and 'command frame' in (g.grant_dio(1) or ''), 'a refused read of the list after a good one leaves no list: not granted', g.features)
    # A grant that WAS given ends with a later feature list that does not say "command
    # frame", and the requirement is asked again where the request is written.
    out1, d34_out = bytes([0x03, 0xAC, 0x01, 0x02]), bytes([0x03, 0xAE, 0x01, 0x00])
    for what, status, rec in (('a refused read of the list', 1, b''), ('a list without the bit', 0, C2_NO_FRAME), ('a reply with no list', 0, C2_FRAME[:8] + bytes([0]))):
        g = armed(dio=[1], need_frame=True)
        g.reply(0, 0xCB, FW_D34)
        g.reply(0, 0xAF, D34_INPUTS)
        g.reply(0, 0xC2, C2_FRAME)
        ok = g.grant_dio(1) is None and g.output_read(out1)[2] is None
        g.reply(status, 0xC2, rec)
        side, read, why = g.output_read(out1)
        check(ok and not g.may_drive and side == '12' and read is None and why == g.NO_FRAME and fed(g, out1) is not None,
              'nobody at the arena, Digital IO 1 granted, then %s: the grant ends, the bridge makes no read for an output request, and the request is held back' % what, (g.may_drive, why))
        g = armed(d34=True, need_frame=True)
        g.reply(0, 0xAD, bytes(4))
        g.reply(0, 0xC2, C2_FRAME)
        ok = g.grant_d34() is None
        g.reply(status, 0xC2, rec)
        check(ok and not g.may_d34 and g.output_read(d34_out)[2] == g.NO_FRAME and fed(g, d34_out) is not None,
              'the same for Digital IO 3 / 4 as outputs after %s' % what, g.may_d34)
    g = armed(dio=[1], d34=True, need_frame=True)
    g.reply(0, 0xCB, FW_D34)
    g.reply(0, 0xAF, D34_INPUTS)
    g.reply(0, 0xC2, C2_FRAME)
    ok = g.grant_dio(1) is None and g.at_write(out1) is None
    g.features = None      # (as if a grant had outlived the list it was given on)
    g.may_d34 = True
    whys = [g.at_write(f) for f in (out1, bytes([0x03, 0xAA, 0x01, 0x01]), d34_out, bytes([0x04, 0x92, 3, 0xF4, 0x01]))]
    check(ok and whys == [g.NO_FRAME] * 4 and g.closed == g.NO_FRAME and g.at_write(hw.STOP) is None,
          'and at the write itself: a role, a level, a direction and a PWM duty are held back when the last feature list does not say "command frame"; a Stop is not', whys)
    g = armed(dio=[1], need_frame=False)
    g.reply(0, 0xAF, D34_INPUTS)
    ok = g.grant_dio(1) is None
    g.reply(1, 0xC2, b'')
    check(ok and g.may_drive == {1} and g.at_write(out1) is None and g.output_read(out1)[2] is None,
          'with somebody at the arena (--attended) a refused read of the list ends no grant')

    # ── a command of 50 bytes starts with 0x32, like a streamed frame: it is told by its length ──
    for w in (45, 46, 47):
        i2c = bytes([4 + w, 0xB1, 0x29, w]) + bytes([0xF5, 0xF6] * 24)[:w] + bytes([0])
        g = armed(qwiic=True)
        why = fed(g, i2c)
        check(why is None and g.writes == 1 and g.shown == {'all on': 0, 'pattern': 0, 'streamed frame': 0} and g.at_write(i2c) is None
              and hw.Guard.output_side(i2c) is None and wire.is_stream(i2c) is False and fed(armed(), i2c) is not None,
              'a Qwiic write of %d data bytes (%d bytes after the length byte%s) goes through with --qwiic as a Qwiic transfer, not as a streamed frame, and is held back without it'
              % (w, 4 + w, ', which is 0x32' if w == 46 else ''), why)
    check(wire.is_stream(bytes([0x32, 0x02, 0x00, 1, 2])) and not wire.is_stream(bytes([0x32, 0x02, 0x00, 1])) and not wire.is_stream(bytes([0x01, 0x30])) and not wire.is_stream(b'\x32'),
          'a streamed frame is as long as its byte count says; anything else that starts with 0x32 is a command')

    # ── the page's block read: 480 bytes a block, the 16-bit length of the wire ──
    read480 = bytes([0x09, 0x8C, 1, 0, 0xE0, 0x01, 0, 0, 0xE0, 0x01])  # index 1, offset 480, length 480
    g = armed()
    why = fed(g, read480)
    check(why is None and not g.closed and cmd_of(framed(read480, 9)) == read480 and len(framed(read480, 9)) == 6 + 9,
          'a block read of 480 bytes (9 bytes in the command form) goes through the guard as the read it is', why)
    g = armed()
    check(fed(g, bytes([0x0A, 0x8C, 1, 0, 0, 0, 0, 0, 0xE0, 0x01, 0])) is not None and g.closed,
          'a block read with one byte more is held back')

    # ── frames the page may not write, whatever command is in them ──
    read8c = bytes([0x08, 0x8C, 1, 0, 0, 0, 0, 0, 184])  # block read: index, offset, length (one byte in the command form)
    good = framed(read8c, 9)
    check(cmd_of(good) == read8c and len(good) == 6 + 9, 'a block read is written with a two-byte length (9 bytes of opcode and arguments)')
    short = wire.build_frame(9, 0x8C, read8c[2:])  # the length as ONE byte: a frame with a good check sum that the firmware does not take
    g = armed()
    out = g.feed(short)
    check(len(out) == 1 and 'not the frame this wire format writes' in (out[0][1] or '') and g.closed,
          'a block read with a one-byte length in a frame with a good check sum is held back, not put right on its way to the controller', out)
    g = armed()
    out = g.feed(wire.build_frame(0, 0x1E, b''))
    check(len(out) == 1 and 'request number 0' in (out[0][1] or ''), 'a command with the request number 0 is held back (the controller would not run it)', out)
    # A streamed frame whose panel data are a whole command frame: on the wire its marker
    # is escaped, so no reader takes it for a frame, however the outer frame is cut.
    stream_ok = h(fr['frame16'][3])
    inner = wire.build_frame(77, 0xFF, bytes([0x00]))  # all on at range 0, as a frame of its own
    at = len(stream_ok) - 60
    hidden = stream_ok[:at] + inner + stream_ok[at + len(inner):]
    on_wire = framed(hidden, 5)
    g = armed()
    out = g.feed(on_wire)
    stop_w = framed(hw.STOP, 6)

    def frames_in(data):
        got, buf = [], bytearray(data)
        while buf:
            one = wire.take_frame(buf, wire.MAX_N_TO_CONTROLLER)
            if one is None:
                break
            del buf[:one.used]
            if isinstance(one, wire.Frame):
                got.append((one.req_no, one.opcode))
        return got
    check(len(out) == 1 and out[0][1] is None and wire.MARKER not in on_wire[1:]
          and all(frames_in(on_wire[:cut] + stop_w) == [(6, 0x30)] for cut in range(1, len(on_wire), 7)),
          'a streamed frame at range 3 with a whole "all on at range 0" frame in its panel data goes through: on the wire its marker is escaped, '
          'and cut anywhere with Stop behind it, a reader finds the Stop and nothing else', out[0][1])
    g = armed()
    out = g.feed(stop_w[:4] + stop_w)
    check(len(out) == 1 and 'a new marker ended' in (out[0][1] or '') and g.closed, 'a frame of the page that a new marker ends before it is whole is held back, with what follows', out)
    g = armed()
    out = g.feed(bytes([0x01, 0x30]))
    check(len(out) == 1 and 'do not start with the marker' in (out[0][1] or '') and g.closed, 'bytes of the old wire form from the page are held back', out)

    # ── digital outputs: granted only on the controller's own reply about the other side ──
    g = armed(dio=[1])
    check(g.grant_dio(1) is not None, 'with no reply about Digital IO 3 / 4 on the wire, Digital IO 1 is not granted')
    check(g.grant_dio(1, d34_absent=True) is not None, 'nor when only the page says that the build has no such ports')
    g.reply(0, 0xCB, FW_D34)
    check(g.grant_dio(1, d34_absent=True) is not None, 'nor when the firmware record on the wire says that it has them')
    g.reply(1, 0xCB, b'')
    check(g.grant_dio(1, d34_absent=True) is not None, 'nor after a refused read of the firmware record')
    g.reply(0, 0xCB, FW_NO_D34)
    check(g.grant_dio(1, d34_absent=True) is None, 'it is when the firmware record the script read on the wire says the build has no such ports')
    g = armed(dio=[1])
    g.reply(0, 0xAF, D34_OUTPUTS)
    check(g.grant_dio(1) is not None and g.grant_dio(1, d34_absent=True) is not None, 'a reply that says Digital IO 3 / 4 are outputs: Digital IO 1 is not granted, whatever the page says')
    g = armed(dio=[1])
    g.reply(0, 0xAF, D34_INPUTS)
    check(g.grant_dio(1, now=time.monotonic() + 10) is not None, 'a reply that is 10 s old does not grant it')
    check(g.grant_dio(1) is None, 'a reply read just now that says "inputs" grants it')
    g = armed(dio=[1])
    g.reply(0, 0xAF, D34_ABSENT)
    check(g.grant_dio(1) is None, 'so does a reply that says the ports are not there')
    g = armed(d34=True)
    check(g.grant_d34() is not None, 'with no reply about the roles of Digital IO 1 / 2 on the wire, Digital IO 3 / 4 are not granted')
    g.reply(0, 0xAD, ROLES_OUT1)
    check(g.grant_d34() is not None, 'a reply that says Digital IO 1 is an output: Digital IO 3 / 4 are not granted')
    g.reply(0, 0xAD, ROLES_IN)
    check(g.grant_d34() is None, 'a reply read just now that says neither is an output grants them')
    # The LAST reply decides: a refusal, or a reply that does not read as the record,
    # takes the place of the one before it.
    g = armed(dio=[1])
    g.reply(0, 0xAF, D34_INPUTS)
    g.reply(1, 0xAF, b'')
    check(g.grant_dio(1) is not None and g.outputs_seen()[1] == 'unknown',
          'a refused read of Digital IO 3 / 4 right after one that said "inputs": Digital IO 1 is not granted', g.outputs_seen())
    check(g.grant_dio(1, d34_absent=True) is not None, 'nor when the page says the build has no such ports')
    g = armed(dio=[1])
    g.reply(0, 0xAF, D34_INPUTS)
    g.reply(0, 0xAF, D34_INPUTS[:3])
    check(g.grant_dio(1) is not None, 'nor after a reply that is too short to be the record')
    g.reply(0, 0xAF, D34_INPUTS)
    check(g.grant_dio(1) is None, 'a good reply after it grants the port again')
    g = armed(d34=True)
    g.reply(0, 0xAD, ROLES_IN)
    g.reply(1, 0xAD, b'')
    check(g.grant_d34() is not None and g.outputs_seen()[0] is None,
          'a refused read of the roles right after one that said "no output": Digital IO 3 / 4 are not granted', g.outputs_seen())
    g = armed(d34=True)
    g.reply(0, 0xAD, ROLES_IN)
    g.reply(0, 0xAD, ROLES_IN[:2])
    check(g.grant_d34() is not None, 'nor after a reply that is too short to be the roles')
    g.reply(0, 0xAD, ROLES_IN)
    check(g.grant_d34() is None, 'a good reply after it grants them again')
    g = hw.Guard(3)
    g.reply(0, 0x1E, mode_record())
    g.reply(1, 0x1E, b'')
    check(g.arm() is not None and not g.armed, 'a refused read of the mode record right after one that said "stopped": the pass is not armed')
    # A read that gets NO reply: the caller takes the count before its read (`since`), and
    # the reply before that point grants nothing.
    g = hw.Guard(3)
    g.reply(0, 0x1E, mode_record())
    n = g.mode_n
    check(g.arm(since=n) is not None and not g.armed, 'a mode read that got no reply, right after one that said "stopped": the pass is not armed')
    g.reply(0, 0x1E, mode_record())
    check(g.arm(since=n) is None and g.armed, 'the reply to it arms the pass')
    g = armed(dio=[1])
    g.reply(0, 0xAF, D34_INPUTS)
    n = g.d34_n
    check(g.grant_dio(1, since=n) is not None, 'a read of Digital IO 3 / 4 that got no reply, right after one that said "inputs": Digital IO 1 is not granted')
    g.reply(0, 0xAF, D34_INPUTS)
    check(g.grant_dio(1, since=n) is None, 'the reply to it grants the port')
    g = armed(d34=True)
    g.reply(0, 0xAD, ROLES_IN)
    n = g.roles_n
    check(g.grant_d34(since=n) is not None, 'a read of the roles that got no reply, right after one that said "no output": Digital IO 3 / 4 are not granted')
    g.reply(0, 0xAD, ROLES_IN)
    check(g.grant_d34(since=n) is None, 'the reply to it grants them')
    # The firmware record must be the whole record, and a reply that speaks against the
    # page's "no such ports" counts whenever it came.
    for n in (4, 20, 45):
        g = armed(dio=[1])
        g.reply(0, 0xCB, FW_NO_D34[:n])
        check(g.grant_dio(1, d34_absent=True) is not None, 'a firmware record of %d bytes is not the record: it does not say that the build has no Digital IO 3 / 4' % n)
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_NO_D34)
    g.reply(0, 0xAF, D34_OUTPUTS)
    check(g.grant_dio(1, d34_absent=True, since=g.d34_n) is not None,
          'the firmware record says "no such ports" and a reply before the read says they are outputs: Digital IO 1 is not granted')
    # A reply that speaks against the output does not grow old.
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_NO_D34)
    g.reply(0, 0xAF, D34_OUTPUTS)
    late = time.monotonic() + 60
    check(g.grant_dio(1, d34_absent=True, now=late) is not None and g.grant_dio(1, now=late) is not None,
          'a reply that says Digital IO 3 / 4 are outputs still refuses Digital IO 1 a minute later, also against "no such ports"')
    check(g.d34_build() is True, 'and the build is taken to have the ports: a reply about them said so')
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_NO_D34)
    g.reply(0, 0xAF, D34_OUTPUTS)
    g.reply(0, 0xAF, D34_ABSENT)
    check(g.d34_build() is True and g.grant_dio(1, d34_absent=True) is not None and g.grant_dio(1) is not None,
          '"no such ports" in the record, a reply "outputs", then a reply "not there": the ports are taken to be there, and Digital IO 1 is not granted')
    g.reply(0, 0xAF, D34_INPUTS)
    check(g.grant_dio(1) is None, 'a later reply "inputs" grants it')
    g.reply(0, 0xAF, D34_ABSENT)
    check(1 not in g.may_drive, 'and a reply "not there" after one that said the ports are there ends that grant')
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_NO_D34)
    g.reply(0, 0xAF, D34_ABSENT)
    check(g.d34_build() is False and g.grant_dio(1) is None, 'a build that has only ever said "not there" still gets Digital IO 1')
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_D34)
    g.reply(0, 0xAF, D34_ABSENT)
    check(g.grant_dio(1) is not None, 'the firmware record says the ports are there and a reply says they are not: Digital IO 1 is not granted')
    g = armed(dio=[1])
    g.reply(0, 0xAF, D34_ABSENT)
    ok = g.grant_dio(1) is None
    g.reply(0, 0xCB, FW_D34)
    check(ok and 1 not in g.may_drive, 'a grant on a reply "not there" ends when the firmware record then says the ports are there')
    g.reply(0, 0xAF, D34_INPUTS)
    check(g.grant_dio(1) is None, 'a later reply that says "inputs" grants it')
    # A grant that rested on "no such ports" ends when that is no longer what was read.
    for what, rep in (('the firmware record now says that the build has them', (0, 0xCB, FW_D34)), ('a read of the firmware record is refused', (1, 0xCB, b'')),
                      ('a reply about the ports says that they are there', (0, 0xAF, D34_INPUTS))):
        g = armed(dio=[1])
        g.reply(0, 0xCB, FW_NO_D34)
        ok = g.grant_dio(1, d34_absent=True) is None and g.on_absence
        g.reply(*rep)
        check(ok and fed(g, h(fr['role'][0])) is not None, 'Digital IO 1 was granted on "no such ports", then %s: the output role is held back' % what)
    g = armed(dio=[1])
    g.reply(0, 0xAF, D34_INPUTS)
    g.grant_dio(1)
    g.reply(0, 0xCB, FW_D34)
    check(fed(g, h(fr['role'][0])) is None, 'a grant that rested on a reply "inputs" is not ended by the firmware record')
    # At the moment of writing: a frame position needs its trial, a port its quiet other side.
    g = armed()
    check(fed(g, h(fr['trialHold'])) is None, 'a held pattern goes through')
    g.reply(0, 0x08)
    pos = bytes([0x03, 0x70, 0x03, 0x00])
    check(fed(g, pos) is None and g.at_write(pos) is None, 'a frame position inside it goes through, also at the moment it is written')
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(0, 0x08)
    ok = fed(g, pos) is None
    g.reply(1, 0x88)  # a refusal ends the trial (the firmware shows the error on the arena)
    check(ok and g.at_write(pos) is not None and g.closed, 'a refusal that ends the trial between the check and the write: the frame position is held back')
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(0, 0x08)
    both = g.feed(framed(pos, 21) + framed(hw.STOP, 22))  # one message of the page: both are judged before the first is written
    check([why for _, why, _ in both] == [None, None] and g.at_write(pos) is None and g.at_write(hw.STOP) is None and not g.closed,
          'a frame position and a Stop in one message: the position is written, the Stop after it ended the trial for later ones only')
    check(fed(g, pos) is not None, 'and a frame position after that Stop is held back')
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(0, 0x08)
    g.feed(framed(pos, 21) + framed(hw.STOP, 22))
    g.unsure()
    check(g.at_write(pos) is not None, 'replies that did not read as frames between the check and the write hold the frame position back too')
    # The output rule: which requests it covers, which read the bridge makes, what that read must say.
    g = armed(dio=[1, 2], d34=True)
    side = g.output_side
    check(side(h(fr['role'][0])) == '12' and side(h(fr['role'][1])) == '12' and side(h(fr['level'][0])) == '12' and side(h(fr['level'][1])) == '12',
          'the output rule covers an output role and a level on Digital IO 1 and 2')
    check(side(h(fr['d34'])) == '34' and side(h(fr['level'][2])) == '34' and side(h(fr['level'][3])) == '34' and side(h(fr['pwm'][0])) == '34',
          'and "outputs", a level and a PWM duty on Digital IO 3 / 4')
    check(side(h(fr['roleIn'][0])) is None and side(h(fr['d34In'])) is None and side(bytes([0x04, 0x92, 3, 0, 0])) is None
          and side(bytes([0x05, 0x92]) + (1000).to_bytes(4, 'little')) is None and side(bytes([0x08, 0x92, 3, 0, 0]) + (1000).to_bytes(4, 'little')) is None,
          'not the way back: a role that is no output, "inputs", PWM off, the PWM period')
    check(side(pos) is None and side(hw.STOP) is None and side(bytes([0x01, 0xAD])) is None and side(bytes([0x32, 0x04, 0x00, 0xAC, 1, 2, 0])) is None,
          'and no other request (a frame position, Stop, a read, a streamed frame)')
    check(g.output_read(h(fr['role'][0]))[1] is None and g.output_read(h(fr['role'][0]))[2], 'Digital IO 1 as an output with no firmware record read: there is no read to make, the request is held back')
    check(g.output_read(h(fr['d34']))[1] is None and g.output_read(h(fr['d34']))[2], 'Digital IO 3 / 4 as outputs before the controller has answered a read of the roles: held back (no command is asked blind)')
    g.reply(1, 0xAD, b'')
    check(g.output_read(h(fr['d34']))[1] is None, 'a refused read of the roles is no answer')
    g.reply(0, 0xAD, ROLES_OUT1)
    check(g.output_read(h(fr['d34'])) == ('34', hw.GET_ROLES, None), 'once it has answered one, the bridge reads the roles before Digital IO 3 / 4')
    g.reply(0, 0xCB, FW_D34)
    check(g.output_read(h(fr['role'][0])) == ('12', hw.GET_D34, None), 'a build with Digital IO 3 / 4: the bridge reads their direction before Digital IO 1')
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_NO_D34)
    check(g.output_read(h(fr['level'][0])) == ('12', GET_FW, None), 'a build without them: the bridge reads the firmware record again (it never asks for a record the build may lack)')
    g.reply(0, 0xAF, D34_INPUTS)
    check(g.output_read(h(fr['level'][0])) == ('12', hw.GET_D34, None), 'a reply that said the ports are there: their direction is read, whatever the firmware record says')
    g = armed(dio=[1], d34=True)
    ok_ = g.output_ok
    check(ok_(hw.GET_ROLES, 0, ROLES_IN) is None and ok_(hw.GET_ROLES, 0, bytes(4)) is None, 'roles "input" and "off" on Digital IO 1 / 2: Digital IO 3 / 4 may be driven')
    check(ok_(hw.GET_ROLES, 0, ROLES_OUT1) and ok_(hw.GET_ROLES, 0, bytes([0, 0, 3, 0])), 'an output role on Digital IO 1 or on 2 holds the request back')
    check(ok_(hw.GET_ROLES, 1, ROLES_IN) and ok_(hw.GET_ROLES, 0, ROLES_IN[:3]) and ok_(hw.GET_ROLES, 0, b''), 'so do a refused read and a reply that is too short')
    check(ok_(hw.GET_D34, 0, D34_INPUTS) is None, 'Digital IO 3 / 4 there and inputs: Digital IO 1 / 2 may be driven')
    check(ok_(hw.GET_D34, 0, D34_OUTPUTS) and ok_(hw.GET_D34, 0, bytes([0x01, 2, 0, 0, 0, 0, 0])), '"outputs", or a direction the script does not know, holds the request back')
    check(ok_(hw.GET_D34, 0, D34_ABSENT) and ok_(hw.GET_D34, 1, D34_INPUTS) and ok_(hw.GET_D34, 0, D34_INPUTS[:6]),
          'so do "not there" (after the build was said to have them), a refused read and a reply that is too short')
    check(ok_(GET_FW, 0, FW_NO_D34), 'the firmware record again, on a pass that has read none before: nothing to compare it with, held back')
    g.reply(0, 0xCB, FW_NO_D34)
    check(ok_(GET_FW, 0, FW_NO_D34) is None, 'the firmware record says again that the build has no Digital IO 3 / 4: Digital IO 1 / 2 may be driven')
    check(ok_(GET_FW, 0, FW_D34) and ok_(GET_FW, 1, FW_NO_D34) and ok_(GET_FW, 0, FW_NO_D34[:20]), 'not when it says that it has them, is refused or is too short')
    check(ok_(GET_FW, 0, bytes(46)) and ok_(GET_FW, 0, FW_NO_D34[:10] + b'0' + FW_NO_D34[11:]) and ok_(GET_FW, 0, bytes([2, 2, 12, 0]) + FW_TAIL),
          'nor a record of zeros, or one that is not the record this pass read first (another build answers)')
    check(ok_(GET_FW, 0, bytes([2, 4, 10, 0]) + FW_TAIL) is None, 'the active rows are the one field that may differ (they are no part of the build)')
    g.reply(0, 0xAF, D34_INPUTS)
    check(ok_(GET_FW, 0, FW_NO_D34), 'and not after any reply that said the ports are there')
    check(ok_(bytes([0x01, 0x1E]), 0, mode_record()), 'a read that is not one of the rule allows nothing')
    g = granted([1], dio=[1])
    check(g.at_write(h(fr['role'][0])) is None and not g.closed, 'the guard\'s check at the write: a port that is still granted goes through')
    g.revoke_dio(1)
    check(g.at_write(h(fr['role'][0])) and g.closed and 'its grant ended' in g.closed, 'a grant that ended since the request was judged holds it back at the write, whatever the bridge\'s own read said')
    g = granted([], d34=True, dio=[1])
    g.may_d34 = False
    check(g.at_write(h(fr['d34'])) and g.at_write(h(fr['level'][2])) and g.at_write(h(fr['pwm'][0])), 'the same for the direction, a level and PWM on Digital IO 3 / 4')
    g = granted([1], dio=[1])
    arena = Arena()
    arena.outputs = True
    g.reply(0, 0x93, arena.pwm_record())
    check(not g.may_drive and g.d34_there, 'a PWM record that says Digital IO 3 / 4 are there and outputs ends a grant for Digital IO 1 / 2, and counts as "the ports are there"')
    # A read that is written and unanswered: nothing is armed or granted, whatever came since.
    g = hw.Guard(3)
    g.sent(('read', 0x1E))
    g.sent(('read', 0x1E))
    g.reply(0, 0x1E, mode_record())
    check(g.arm(since=0) is not None, 'two mode reads were written and one reply came: the pass is not armed (whose reply it is is not known)')
    g.reply(0, 0x1E, mode_record())
    check(g.arm(since=0) is None, 'with the second reply it is')
    g = armed(d34=True)
    n = g.roles_n
    g.sent(('read', 0xAD))
    g.sent(('read', 0xAD))
    g.reply(0, 0xAD, ROLES_IN)
    check(g.grant_d34(since=n) is not None and g.outputs_seen(since=(n, 0))[0] is None, 'two role reads were written and one reply came: Digital IO 3 / 4 are not granted')
    g.reply(0, 0xAD, ROLES_IN)
    check(g.grant_d34(since=n) is None and g.outputs_seen(since=(n, 0))[0] == (1, 0), 'with the second reply they are')
    g = armed(dio=[1])
    n = g.d34_n
    g.sent(('read', 0xAF))
    g.sent(('read', 0xAF))
    g.reply(0, 0xAF, D34_INPUTS)
    check(g.grant_dio(1, since=n) is not None, 'two direction reads were written and one reply came: Digital IO 1 is not granted')
    g.reply(0, 0xAF, D34_INPUTS)
    check(g.grant_dio(1, since=n) is None, 'with the second reply it is')
    # Replies that did not read as frames end every grant.
    g = granted([1], dio=[1])
    g.unsure()
    check(fed(g, h(fr['role'][0])) is not None, 'Digital IO 1 was granted, then the replies did not read as frames: the output role is held back')
    g = armed(d34=True)
    g.reply(0, 0xAD, ROLES_IN)
    g.grant_d34()
    g.unsure()
    check(fed(g, h(fr['d34'])) is not None, 'the same for Digital IO 3 / 4 as outputs')
    # A grant ends with the reply that no longer supports it.
    g = granted([1], dio=[1])
    g.reply(1, 0xAF, b'')
    check(fed(g, h(fr['role'][0])) is not None, 'Digital IO 1 was granted, then a read of Digital IO 3 / 4 is refused: the output role is held back')
    g = granted([1], dio=[1])
    g.reply(0, 0xAF, D34_OUTPUTS)
    check(fed(g, h(fr['level'][0])) is not None, 'or a reply says that 3 / 4 are outputs: a level on Digital IO 1 is held back')
    g = granted([1], dio=[1])
    g.reply(0, 0xAF, D34_INPUTS)
    check(fed(g, h(fr['role'][0])) is None, 'a reply that says "inputs" again keeps the grant')
    g = armed(d34=True)
    g.reply(0, 0xAD, ROLES_IN)
    check(g.grant_d34() is None, 'Digital IO 3 / 4 are granted')
    g.reply(1, 0xAD, b'')
    check(fed(g, h(fr['d34'])) is not None, 'then a read of the roles is refused: Digital IO 3 / 4 as outputs are held back')
    g = armed(d34=True)
    g.reply(0, 0xAD, ROLES_IN)
    g.grant_d34()
    g.reply(0, 0xAD, ROLES_OUT1)
    check(fed(g, h(fr['pwm'][0])) is not None, 'or a reply says that Digital IO 1 is an output: a PWM request is held back')
    g = armed(d34=True)
    g.reply(0, 0xAD, ROLES_IN)
    g.grant_d34()
    g.reply(0, 0xAD, ROLES_IN)
    check(fed(g, h(fr['d34'])) is None, 'a reply that says "no output" again keeps the grant')

    # Digital outputs: the option is not enough. The pass grants a port for one check,
    # after it has read that the other side of the cable is an input.
    check(fed(armed(dio=[1]), h(fr['role'][0])) is not None, 'with --dio 1 and no grant, Digital IO 1 as an output is held back')
    check(fed(armed(dio=[1]), h(fr['level'][0])) is not None, 'with --dio 1 and no grant, a level on Digital IO 1 is held back')
    check(fed(armed(dio=[1]), h(fr['roleIn'][0])) is not None, 'with --dio 1 and no grant, a role that is no output is held back too: no role changes that the pass did not note first')
    check(fed(granted([1], dio=[1]), h(fr['roleIn'][0])) is None, 'with the grant, Digital IO 1 as an input goes through (the way back)')
    check(fed(granted([1], dio=[1]), h(fr['role'][0])) is None and fed(granted([1], dio=[1]), h(fr['level'][0])) is None, 'with --dio 1 and its grant, the output role and a level on Digital IO 1 go through')
    check(fed(granted([1], dio=[1]), h(fr['role'][1])) is not None and fed(granted([1], dio=[1]), h(fr['level'][1])) is not None, 'that grant does not cover Digital IO 2')
    check(armed(dio=[1]).grant_dio(2) is not None and fed(granted([2], dio=[1]), h(fr['role'][1])) is not None, 'a port that was not asked for cannot be granted')
    g = granted([1], dio=[1])
    g.revoke_dio(1)
    check(fed(g, h(fr['level'][0])) is not None, 'after the grant is taken back, a level on Digital IO 1 is held back')
    check(fed(granted([1, 2], dio=[1, 2]), h(fr['level'][2])) is not None, 'a level on Digital IO 3 is held back without --d34')
    check(fed(armed(d34=True), h(fr['d34'])) is not None and fed(armed(d34=True), h(fr['level'][2])) is not None and all(fed(armed(d34=True), h(x)) is not None for x in fr['pwm']),
          'with --d34 and no grant: outputs, a level on Digital IO 3 and PWM are held back')
    check(fed(armed(d34=True), h(fr['d34In'])) is not None, 'with --d34 and no grant, Digital IO 3 / 4 as inputs are held back too (the request also sets the edge recording)')
    gback = armed(d34=True)
    gback.reply(0, 0xAD, ROLES_IN)
    check(gback.grant_d34() is None and fed(gback, h(fr['d34In'])) is None, 'with the grant, Digital IO 3 / 4 as inputs go through (the way back)')
    gd = armed(d34=True)
    gd.reply(0, 0xAD, ROLES_IN)
    check(gd.grant_d34() is None and fed(gd, h(fr['d34'])) is None and fed(gd, h(fr['level'][2])) is None and all(fed(gd, h(x)) is None for x in fr['pwm']),
          'with --d34 and its grant: outputs, a level on Digital IO 3 and PWM go through')
    gd.revoke_d34()
    check(fed(gd, h(fr['level'][3])) is not None, 'after that grant is taken back, a level on Digital IO 4 is held back')
    check(fed(armed(dio=[1, 2]), h(fr['d34'])) is not None and armed(dio=[1, 2]).grant_d34() is not None, 'without --d34, Digital IO 3 / 4 as outputs cannot be granted')
    # Never both sides of one cable as outputs.
    gx = armed(dio=[1, 2], d34=True)
    gx.reply(0, 0xAF, D34_INPUTS)
    gx.reply(0, 0xAD, ROLES_IN)
    check(gx.grant_dio(1) is None and gx.grant_d34() is not None, 'while Digital IO 1 is granted, Digital IO 3 / 4 cannot be')
    gx.revoke_dio(1)
    check(gx.grant_d34() is None and gx.grant_dio(2) is not None, 'while Digital IO 3 / 4 are granted, Digital IO 2 cannot be')
    check(fed(gx, h(fr['role'][1])) is not None, 'and Digital IO 2 as an output is held back on the wire')

    # ── a frame position: only inside a trial of this pass that the controller accepted ──
    pos = h(fr['framePos'])
    check(fed(armed(), pos) is not None, 'a frame position with no trial before it is held back')
    g = armed()
    fed(g, h(fr['trialHold']))
    check(fed(g, pos) is not None, 'a frame position before the controller has accepted the trial is held back')
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(0, 0x08)
    check(fed(g, pos) is None and fed(g, pos) is None, 'after the controller accepted a held pattern, frame positions go through')
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(1, 0x08)
    check(fed(g, pos) is not None, 'after a trial the controller refused, a frame position is held back')
    g = armed()
    fed(g, h(fr['trialTimed']))
    g.reply(0, 0x08)
    check(fed(g, pos) is not None, 'after a trial with an end time, a frame position is held back (the trial may be over)')
    for name, frame in (('All off', fr['changes']['All off']), ('Stop', fr['changes']['Stop']), ('all on', fr['allOn'][3]), ('a streamed frame', fr['frame16'][3]),
                        ('a mode change', fr['changes']['mode Standard']), ('the panel identity read', fr['changes']['the panel identity read'])):
        g = armed()
        fed(g, h(fr['trialHold']))
        g.reply(0, 0x08)
        check(fed(g, h(frame)) is None and fed(g, pos) is not None, 'after %s, a frame position is held back: the range of the trial ended with it' % name)
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(0, 0x30)
    check(fed(g, pos) is not None, 'a reply to another command does not make the trial accepted')
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(0, 0x08)
    fed(g, pos)
    g.reply(1, 0x70)
    check(fed(g, pos) is not None, 'after a frame position the controller refused, the next one is held back: the error ended the trial and its range')
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(0, 0x08)
    g.reply(1, 0x88)
    check(fed(g, pos) is not None, 'so does any other request the controller refused meanwhile (it shows the error on the arena)')
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(0, 0x08)
    g.unsure()
    check(fed(g, pos) is not None, 'and replies that did not read as frames')

    # ── Qwiic: only when the pass asked for it ──
    check(fed(armed(), h(fr['qwScan'])) is not None and fed(armed(), h(fr['qwXfer'])) is not None, 'a Qwiic scan and a Qwiic transfer are held back without --qwiic')
    check(fed(armed(qwiic=True), h(fr['qwScan'])) is None and fed(armed(qwiic=True), h(fr['qwXfer'])) is None, 'with --qwiic they go through')
    check(fed(hw.Guard(3, qwiic=True), h(fr['qwScan'])) is not None, 'not armed, a Qwiic scan is held back with --qwiic too')
    bad = bytearray(h(fr['qwXfer']))
    bad[2] = 0x80
    check(fed(armed(qwiic=True), bytes(bad)) is not None, 'a Qwiic transfer to an address above 0x7F is held back')
    # ── the session window table: one panel, the one whose table the script read on the wire ──
    one, win = h(fr['windows']), h(fr['windowsRange'])  # as the page builds them: for panel 1, and for panels 1 to 3
    lo, hi = win[2], win[3]
    V05 = [7700, 9900, 16100, 11300]

    def table_reply(mode=1, times=V05, flags=0x01, fmt=1):
        return bytes([0, fmt, flags, mode]) + b''.join(w.to_bytes(2, 'little') for w in times) + bytes([0xFF]) + bytes(8)

    def table_guard(panel=lo, reply=None, **kw):
        g = armed(windows=True, **kw)
        fed(g, bytes([0x02, 0xDC, panel]))
        g.reply(0, 0xDC, table_reply() if reply is None else reply)
        return g

    check(hi > lo and one[2] == one[3] == lo, 'the page\'s requests in this test: one panel, and a range that starts at it', (lo, hi))
    check(fed(armed(), one) is not None, 'the session window table is held back without --windows')
    g = armed(windows=True)
    check(g.grant_table(lo) is not None and fed(g, one) is not None, 'with --windows and no table read on the wire: no grant, and the request is held back')
    g = table_guard()
    T_TEST = [w - 100 for w in V05]
    check(g.grant_table(lo) is None and g.table_found == (1, V05) and g.table_test == T_TEST and fed(g, hw.panel_table_frame(lo, 1, T_TEST)) is None
          and fed(g, hw.panel_table_frame(lo, 1, V05)) is None,
          'after the script read that panel\'s table on the wire: granted, the table is kept, and a request for that one panel goes through with the test table (each on-time 100 ns shorter) or the table it had')
    check(fed(g, one) is not None, 'a request for the granted panel with any other table is held back', one.hex(' '))
    g = table_guard()
    g.grant_table(lo)
    check(fed(g, hw.panel_table_frame(lo, 0, T_TEST)) is not None, 'and so is one with the test table in another mode (a guard of its own: the first refusal closes a guard)')
    g = table_guard()
    g.grant_table(lo)
    n = g.table_sent
    why, tag = g.judge(hw.panel_table_frame(lo, 1, T_TEST))
    g.sent(tag)
    g.reply(0, 0x30, b'')
    check(why is None and g.table_sent == n + 1 and g.stop_ok == 1, 'the guard counts the table requests the bridge writes to the device, and the acknowledged Stops')
    g = table_guard()
    g.grant_table(lo)
    n, w = g.table_sent, g.writes
    why, tag = g.judge(hw.panel_table_frame(lo, 1, T_TEST))
    g.sent(tag)
    g.unsent(tag)
    check(why is None and g.table_sent == n and g.writes == w, 'a table request the device took no byte of is not counted as written')
    g = table_guard(reply=table_reply(times=[0, 0, 0, 0]))
    check(g.grant_table(lo) is None and g.table_test == [100, 100, 100, 100], 'a panel whose table is all 0 gets 100 ns each as the test table')
    g = table_guard()
    g.grant_table(lo)
    n = g.set_n
    g.reply(0, 0xDD, bytes([lo, lo, 1, 0]))
    check(g.set_n == n + 1 and g.set_seen == bytes([lo, lo, 1, 0]), 'the guard keeps the controller\'s reply to a table request, as it read it on the wire')
    g.reply(1, 0xDD, b'refused')
    check(g.set_n == n + 2 and g.set_seen is None, 'a refused table request replaces it with nothing')
    g = table_guard()
    g.grant_table(lo)
    check(fed(g, win) is not None, 'a request for a range of panels is held back, also when its first panel is the granted one')
    g = table_guard()
    g.grant_table(lo)
    other = bytes(one[:2]) + bytes([lo + 1, lo + 1]) + bytes(one[4:])
    check(fed(g, other) is not None, 'a request for another panel than the granted one is held back')
    g = table_guard()
    g.grant_table(lo)
    g.revoke_table()
    check(fed(g, one) is not None, 'after the grant is taken back the request is held back')
    g = table_guard()
    g.grant_table(lo)
    stored = bytearray(one)
    stored[4] = 1
    check(fed(g, bytes(stored)) is not None, 'a window table that is stored on the panel is held back for the granted panel too')
    g = table_guard(panel=lo + 1)
    check(g.grant_table(lo) is not None, 'the table of another panel does not grant this one')
    g = table_guard()
    check(g.grant_table(lo, now=time.monotonic() + 10) is not None, 'a table read 10 s ago does not grant')
    for what, reply in (('a table the scan does not run yet', table_reply(flags=0x00)), ('a scan mode a request cannot carry', table_reply(mode=2)),
                        ('an on-time above 45000 ns', table_reply(times=[46000, 0, 0, 0])), ('on-times that are together above 48000 ns', table_reply(times=[20000, 20000, 5000, 4000])),
                        ('a page of another format', table_reply(fmt=2)), ('a reply that is too short', table_reply()[:20])):
        g = table_guard(reply=reply)
        check(g.grant_table(lo) is not None and fed(g, one) is not None, 'no grant on %s' % what)
    g = armed(windows=True)
    fed(g, bytes([0x02, 0xDC, lo]))
    g.reply(1, 0xDC, b'no valid reply')
    check(g.grant_table(lo) is not None, 'no grant when the panel gave no valid reply to the read')
    g = table_guard()
    fed(g, bytes([0x02, 0xDC, lo]))  # asked again, its reply not yet read
    check(g.grant_table(lo) is not None and g.table_now(lo) is None, 'a table read that is under way is not a table: the earlier reply does not count')
    # A reply carries no panel number. The page gives up on panel 10's read and asks panel
    # 11; then panel 10's reply comes. It must not be taken as panel 11's table.
    V04 = [3200, 4500, 10200, 29900]
    g = armed(windows=True)
    fed(g, bytes([0x02, 0xDC, 10]))
    fed(g, bytes([0x02, 0xDC, 11]))
    g.reply(0, 0xDC, table_reply(times=V05))   # panel 10's, late
    check(g.table_now(11) is None and g.grant_table(11) is not None and g.table_now(10) is None, 'two table reads open at once: the first reply is not taken as the table of either panel')
    g.reply(0, 0xDC, table_reply(times=V04))   # panel 11's
    check(g.table_now(11) is None and g.grant_table(11) is not None, 'nor is the second: which reply is whose is not known')
    fed(g, bytes([0x02, 0xDC, 11]))
    g.reply(0, 0xDC, table_reply(times=V04))
    check(g.grant_table(11) is None and g.table_found == (1, V04), 'after both are answered, a read that is alone on the wire counts again')
    g = armed(windows=True)
    fed(g, bytes([0x02, 0xDC, 10]))
    fed(g, bytes([0x02, 0xDC, 11]))
    g.reply(0, 0xDC, table_reply(times=V04))
    fed(g, bytes([0x02, 0xDC, 11]))
    g.reply(0, 0xDC, table_reply(times=V04))
    check(g.grant_table(11) is not None, 'while a reply is still owed (the first read was never answered) no table reply counts: no grant')
    # `since`: only a reply that came after the question
    g = table_guard()
    n = g.table_n
    check(g.table_now(lo, since=n) is None and g.grant_table(lo, since=n) is not None, 'a table reply from before the question is no answer to it')
    fed(g, bytes([0x02, 0xDC, lo]))
    g.reply(0, 0xDC, table_reply())
    check(g.table_now(lo, since=n) == (1, V05) and g.grant_table(lo, since=n) is None, 'the reply that comes after the question is')
    g = table_guard(reply=bytes([0x40]) + table_reply()[1:])
    check(g.grant_table(lo) is not None, 'no grant on a panel that reports a status other than 0 with its table')

    # ── the PWM record, read on the wire ──
    g = armed(d34=True)
    check(g.pwm_found() is None, 'no PWM record on the wire yet: none is known')
    g.reply(0, 0x93, bytes([1, 0x03, 250, 0, 0, 0, 0xD0, 0x07, 0, 0, 0, 0, 0, 0, 10, 0]))
    check(g.pwm_found() == {'present': True, 'outputs': True, 'duty3': 250, 'duty4': 0, 'period': 2000} and g.pwm_found(now=time.monotonic() + 10) is None,
          'the PWM record the controller gave is kept for a few seconds', g.pwm_found())
    g.reply(0, 0x93, bytes(8))
    check(g.pwm_found() is None, 'a PWM reply that does not read as the record replaces it with "not known"')
    idle = bytes([1, 0x01, 0, 0, 0, 0, 0xE8, 0x03, 0, 0, 0, 0, 0, 0, 10, 0])
    g.reply(0, 0x93, idle)
    n = g.pwm_n
    check(g.pwm_found() is not None and g.pwm_found(since=n) is None, 'a PWM record from before the question is no answer to it')
    g.reply(1, 0x93, b'refused')
    check(g.pwm_found() is None and g.pwm_found(since=n) is None and g.pwm_n == n + 1, 'a PWM read that the controller refuses replaces the earlier record: what the PWM does is not known')
    g.reply(0, 0x93, idle)
    check(g.pwm_found(since=n) == {'present': True, 'outputs': False, 'duty3': 0, 'duty4': 0, 'period': 1000}, 'the record that comes after the question is the answer')
    g.reply(0, 0x93, bytes([1, 0x01, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 10, 0]))
    check(g.pwm_found() is None, 'a PWM record with a period no request could set (0 us) is not taken as one')

    # ── a sweep over every command: the allow list is exactly this ──
    READS = {0xC2: (1,), 0xD1: (1, 2), 0xCB: (1,), 0xD2: (1,), 0x1E: (1,), 0x95: (1,), 0x9B: (1,), 0xAF: (1,), 0x93: (1,),
             0xA1: (1,), 0xAD: (1,), 0xA7: (1,), 0xCA: (1,), 0x80: (1,), 0x82: (3,), 0x97: (6,), 0xD4: (1,), 0x88: (3,),
             0x8C: (8, 9), 0x72: (1,), 0xDE: (1, 2), 0xD8: (1,), 0xDC: (2,), 0xA4: (1,),
             0x9C: (1,),  # the link counters, no argument (wire format section 8)
             0x8D: (1,)}  # no read: it ends an upload an earlier page left open, and stores nothing
    CHANGES = {0x30: (1,), 0x00: (1,), 0xFF: (2,), 0x08: (13,), 0x1D: (2,), 0x70: (3,), 0xD0: (2,)}

    def swept(g):
        got = {}
        for op in range(256):
            lens = tuple(n for n in range(0, 256) if n >= 1 and g._shape(n, op) is None)
            if lens:
                got[op] = lens
        return got

    check(swept(hw.Guard(3)) == READS, 'not armed: exactly the reads have a shape the guard takes', sorted('%02X' % k for k in set(swept(hw.Guard(3))) ^ set(READS)))
    want = dict(READS)
    want.update(CHANGES)
    check(swept(armed()) == want, 'armed, no option: the reads and the changes of the pass, nothing else', sorted('%02X' % k for k in set(swept(armed())) ^ set(want)))
    full = dict(want)
    full.update({0xA0: (3,), 0xAC: (3,), 0xAA: (3,), 0xAE: (3,), 0x92: (4, 8), 0xDD: (13,), 0xB0: (1,), 0xB1: tuple(range(4, 69))})
    got = swept(armed(ao=True, dio=[1, 2], d34=True, windows=True, qwiic=True))
    check(got == full, 'armed, every option: eight commands more, nothing else', sorted('%02X' % k for k in set(got) ^ set(full)))

    # ── the first request that is held back closes the guard ──
    g = armed()
    fed(g, h(fr['allOn'][3]))
    why = fed(g, h(fr['never']['delete a pattern file']))
    late = [fed(g, h(fr['reads']['mode record'])), fed(g, h(fr['changes']['All off'])), fed(g, h(fr['allOn'][4]))]
    check(why is not None and all(x is not None for x in late), 'after a request that is held back, reads, All off and all on are held back too', late)
    check(g.held == 4 and g.writes == 1 and g.shown['all on'] == 1, 'they are counted as held back, not as sent', (g.held, g.writes))
    check(len(g.refused) == 4 and 'delete' not in g.refused[0][0] and '0x86' in g.refused[0][0], 'the first one is kept for the report with its reason', g.refused[:1])
    g = armed()
    for _ in range(100):
        fed(g, bytes([0x01, 0x01]))
    check(g.held == 100 and len(g.refused) == 20, 'the report keeps the first 20 of them')

    # ── requests split over several writes, and several in one write ──
    g = armed()
    a, b, c = h(fr['allOn'][3]), h(fr['frame16'][3]), h(fr['allOn'][0])
    wa, wb, wc = framed(a, 31), framed(b, 32), framed(c, 33)
    got = g.feed(wa[:1]) + g.feed(wa[1:] + wb[:100]) + g.feed(wb[100:] + wc + framed(a, 34))
    check([x[0] for x in got] == [a, b, c] and [x[1] is None for x in got] == [True, True, False],
          'requests are read whole whatever the size of the page\'s writes, and nothing after one that is held back', [(x[0][:4].hex(), x[1]) for x in got])


def quiet_report():
    rep = hw.Report()
    rep.mute = True  # the rows are what the tests read
    return rep


def report_rows(rep):
    return [(k, m) for k, m, _ in rep.rows]


class DeadOut:
    """A terminal that is gone."""

    def write(self, _text):
        raise BrokenPipeError(32, 'Broken pipe')

    def flush(self):
        raise BrokenPipeError(32, 'Broken pipe')


async def end_tests():
    """The end of the pass (own_stop / leave_dark) against a controller with a mode record."""
    hw.Bridge.WAIT = 0.2  # the script's own requests wait 1.5 s on hardware

    def setup(arena, arm=True):
        dev = FakeDevice(arena)
        g = armed() if arm else hw.Guard(3)
        return dev, g, hw.Bridge(dev, FakeTrace(), g)

    fl0 = {'mode_before': 0, 'mode_touched': False, 'roles': {}, 'd34': None}

    # the pass only read
    dev, g, bridge = setup(Arena(), arm=False)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(left is None and dev.writes == [], 'a pass that was never armed writes nothing at its end: no Stop', dev.writes)
    check(bridge.taken and ('note', 'no Stop sent') in report_rows(rep) and rep.count('fail') == 0, 'it takes the port and says that no Stop was sent', report_rows(rep))

    # armed, everything as found
    dev, g, bridge = setup(Arena(selected=0, running=True))
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(dev.writes == [hw.STOP, hw.GET_MODE], 'an armed pass ends with Stop, then reads the mode record; nothing is put back when nothing differs', dev.writes)
    check(left['stop'] and left['stopped'] is True and rep.count('fail') == 0 and rep.count('ok') == 2, 'Stop acknowledged and "no display is running" are two passed checks', report_rows(rep))

    # the terminal is gone
    dev, g, bridge = setup(Arena())
    rep = hw.Report()
    real = sys.stdout
    sys.stdout = DeadOut()
    try:
        rep.check(False, 'a line before the end')  # as the `except` of the pass prints one
        left = await hw.own_stop(bridge, g, dict(fl0), rep)
        rep.drain()
    finally:
        sys.stdout = real

    # the terminal blocks (it does not fail): Stop does not wait for it
    class SlowOut:
        def write(self, _text):
            time.sleep(3.0)

        def flush(self):
            pass
    dev, g, bridge = setup(Arena())
    rep = hw.Report()
    sys.stdout = SlowOut()
    try:
        t0 = time.monotonic()
        rep.check(False, 'a line before the end')
        left = await hw.own_stop(bridge, g, dict(fl0), rep)
        took = time.monotonic() - t0
    finally:
        sys.stdout = real
        rep.mute = True
    check(left['stop'] and left['stopped'] is True and took < 1.5, 'with a terminal that blocks, Stop goes out and is read back without waiting for it (%.1f s)' % took, dev.writes)
    check(dev.writes[:1] == [hw.STOP] and left['stop'] and left['stopped'] is True, 'with a terminal that is gone, Stop still goes out and is read back', dev.writes)
    check(rep.mute and rep.count('ok') == 2, 'and the report still has its rows', report_rows(rep))

    # the page said it had put the mode back; the controller says otherwise
    arena = Arena(selected=1)
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(dev.writes == [hw.STOP, hw.GET_MODE, bytes([0x02, 0x1D, 0x00]), hw.GET_MODE], 'the mode is put back on what the controller\'s record says, not on what the pass believes', dev.writes)
    check(arena.selected == 0 and rep.count('fail') == 0 and left['record_after']['selected'] == 0, 'and the record is read again after it', report_rows(rep))

    # the controller's own feature list, as the guard reads it on the wire
    gf = hw.Guard(3)
    check(gf.features is None, 'before a controller info reply the guard knows no feature list')
    gf.reply(0, 0xC2, bytes([1, 0x3F, 1, 2, 3, 4, 5, 6, 3, 0x00, 0x06, 0x02]))
    check(gf.features == 0x020600 and gf.features >> 9 & 1 == 1 and gf.features >> 8 & 1 == 0, 'the guard reads the feature bits of a controller info reply (0xC2): bit 9 is the PWM', gf.features)
    gf.reply(0, 0xC2, bytes([1, 0x3F, 1, 2, 3, 4, 5, 6, 4, 0x00, 0x06]))
    check(gf.features is None, 'a feature list that is cut short is read as none')
    gf.reply(0, 0xC2, bytes([1, 0x3F]))
    check(gf.features is None, 'and so is a reply of old firmware without one')

    # roles and the direction of 3 / 4 the page did not put back
    arena = Arena()
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    fl = dict(fl0, roles={2: 1, 1: 0}, d34=(0, 0x05))
    await hw.own_stop(bridge, g, fl, rep)
    check(dev.writes == [hw.STOP, hw.GET_MODE, bytes([0x03, 0xAC, 1, 0]), bytes([0x03, 0xAC, 2, 1]), bytes([0x03, 0xAE, 0, 0x05]), hw.GET_ROLES, hw.GET_D34, hw.GET_MODE],
          'after Stop the script sets the roles of Digital IO 1 / 2 and the direction and edges of 3 / 4 it found, and reads the roles and the direction again', dev.writes)
    check(rep.count('fail') == 0 and any(k == 'ok' and 'Digital IO 3 / 4 have the direction and the edge recording the pass found' in m for k, m in report_rows(rep))
          and any(k == 'ok' and 'Digital IO 1 / 2 have the roles the pass found' in m for k, m in report_rows(rep)),
          'each of them is a passed check, and so are the roles and the direction the controller reports', report_rows(rep))

    # the controller acknowledges a role and does not take it
    class Deaf(Arena):
        def __call__(self, frame):
            if frame[1] == 0xAC:
                return bytes([0x02, 0x00, 0xAC])
            return super().__call__(frame)
    arena = Deaf()
    arena.roles = {1: 0, 2: 0}
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, roles={2: 1}), rep)
    check(left['roles']['now'] == {1: 0, 2: 0} and rep.count('fail') == 1 and any(k == 'fail' and 'Digital IO 1 / 2' in m and 'THEY DO NOT' in m for k, m in report_rows(rep)),
          'a role that is acknowledged and not taken fails the end: the script reads the roles after it has set them', report_rows(rep))

    # the controller acknowledges the direction and keeps the ports as outputs
    arena = Arena()
    arena.outputs, arena.d34_sticks = True, True
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, d34=(0, 0)), rep)
    check(left['d34']['now'] == (1, 0) and rep.count('fail') == 1 and any(k == 'fail' and 'THEY DO NOT' in m for k, m in report_rows(rep)),
          'a direction that is acknowledged and not taken fails the end: the script reads what the ports are, not only the acknowledgment', report_rows(rep))

    # Stop is acknowledged, but the record says a display still runs
    dev, g, bridge = setup(Arena(stop_works=False))
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(left['stop'] and left['stopped'] is False and rep.count('fail') == 1, 'a mode record that says "running" after Stop fails the pass', report_rows(rep))
    check(dev.writes.count(hw.STOP) == 3 and left['stops'] == 3 and any('after 3 Stops' in m for _, m in report_rows(rep)), 'and Stop was sent three times before the script gave up', dev.writes)

    # the first Stop is acknowledged and the display still runs; the second one stops it
    class Stubborn(Arena):
        def __call__(self, frame):
            if frame[1] == 0x30:
                self.stops = getattr(self, 'stops', 0) + 1
                self.stop_works = self.stops >= 2
            return super().__call__(frame)
    dev, g, bridge = setup(Stubborn(selected=1, stop_works=False))
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(dev.writes[:4] == [hw.STOP, hw.GET_MODE, hw.STOP, hw.GET_MODE] and left['stopped'] is True and rep.count('fail') == 0,
          'a display that still runs after an acknowledged Stop gets another Stop, and the record is read again', dev.writes)
    check(dev.writes[4:] == [bytes([0x02, 0x1D, 0x00]), hw.GET_MODE], 'nothing is put back before the display is stopped', dev.writes)

    # the display never stops: nothing is put back, and the report names what was not
    dev, g, bridge = setup(Arena(selected=1, stop_works=False))
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, roles={1: 3, 2: 1}, d34=(1, 0)), rep)
    check(set(dev.writes) == {hw.STOP, hw.GET_MODE, hw.GET_ROLES, hw.GET_D34} and len(left['not_put_back']) == 4, 'a display that still runs after three Stops: no mode, no role and no direction is written (the roles and the direction are only read)', dev.writes)
    check(sum(1 for k, m in report_rows(rep) if k == 'fail' and m.startswith('NOT put back')) == 4, 'and each of them is named in the report as not put back', report_rows(rep))

    # Stop acknowledged, no mode record: an input role is put back, an output is not
    dev, g, bridge = setup(Arena(record=False))
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, roles={1: 3, 2: 1}, d34=(1, 0)), rep)
    check(bytes([0x03, 0xAC, 2, 1]) in dev.writes and bytes([0x03, 0xAC, 1, 3]) not in dev.writes and bytes([0x03, 0xAE, 1, 0]) not in dev.writes,
          'without a mode record after Stop: a port is put back as an input, none is made an output', dev.writes)

    # ── no port becomes an output at the end while the other side of a possible cable is one ──
    AE_OUT, AC1_OUT = bytes([0x03, 0xAE, 1, 0]), bytes([0x03, 0xAC, 1, 2])

    async def ended(arena, fl, fw=None):
        dev, g, bridge = setup(arena)
        # What the guard read on the wire while the page had the port: the roles of
        # Digital IO 1 / 2 (so the build has that read), and the firmware record.
        g.reply(0, 0xAD, ROLES_IN)
        if fw is not None:
            g.reply(0, 0xCB, fw)
            arena.fw = fw
        rep = quiet_report()
        left = await hw.own_stop(bridge, g, fl, rep)
        return dev, left, rep

    # Digital IO 3 / 4 were found as outputs; the roles of 1 / 2 are read first
    arena = Arena()
    dev, left, rep = await ended(arena, dict(fl0, d34=(1, 0)), FW_D34)
    check(AE_OUT in dev.writes and dev.writes.index(hw.GET_ROLES) < dev.writes.index(AE_OUT) and arena.outputs and rep.count('fail') == 0,
          'Digital IO 3 / 4 are made outputs again (as found) after the script read that Digital IO 1 / 2 are not outputs', dev.writes)
    arena = Arena()
    arena.roles[1] = 2
    dev, left, rep = await ended(arena, dict(fl0, d34=(1, 0)), FW_D34)
    check(AE_OUT not in dev.writes and not arena.outputs and any('an output' in w for w in left['not_put_back'])
          and any(k == 'fail' and m.startswith('NOT put back') and 'Digital IO 1 / 2' in m for k, m in report_rows(rep)),
          'with Digital IO 1 an output at that moment they are NOT: the ports stay inputs, and the report says so', (dev.writes, left['not_put_back']))
    arena = Arena()
    arena.roles_read = False
    dev, left, rep = await ended(arena, dict(fl0, d34=(1, 0)), FW_D34)
    check(AE_OUT not in dev.writes and rep.count('fail') >= 1, 'nor when the roles cannot be read', (dev.writes, left['not_put_back']))
    # Digital IO 1 was found as an output; the direction of 3 / 4 is read first
    arena = Arena()
    dev, left, rep = await ended(arena, dict(fl0, roles={1: 2}), FW_D34)
    check(AC1_OUT in dev.writes and dev.writes.index(hw.GET_D34) < dev.writes.index(AC1_OUT) and rep.count('fail') == 0,
          'Digital IO 1 gets its output role again (as found) after the script read that Digital IO 3 / 4 are inputs', dev.writes)
    arena = Arena()
    arena.outputs = True
    dev, left, rep = await ended(arena, dict(fl0, roles={1: 2}), FW_D34)
    check(AC1_OUT not in dev.writes and any('Digital IO 3 / 4 are outputs' in w for w in left['not_put_back']) and rep.count('fail') >= 1,
          'with Digital IO 3 / 4 outputs at that moment it does NOT', (dev.writes, left['not_put_back']))
    arena = Arena()
    arena.d34_read = False
    dev, left, rep = await ended(arena, dict(fl0, roles={1: 2}), FW_D34)
    check(AC1_OUT not in dev.writes and rep.count('fail') >= 1, 'nor when their direction cannot be read', (dev.writes, left['not_put_back']))
    dev, left, rep = await ended(Arena(), dict(fl0, roles={1: 2}))
    check(AC1_OUT not in dev.writes and hw.GET_D34 not in dev.writes and rep.count('fail') >= 1,
          'nor when the script never read the firmware record: whether the build has Digital IO 3 / 4 is not known, and the direction read is not sent blind', (dev.writes, left['not_put_back']))
    dev, left, rep = await ended(Arena(), dict(fl0, roles={1: 2}), FW_NO_D34)
    check(AC1_OUT in dev.writes and hw.GET_D34 not in dev.writes and rep.count('fail') == 0,
          'on a build without Digital IO 3 / 4 (the firmware record on the wire) the role is put back, and the direction is not asked for', dev.writes)
    check(dev.writes.index(GET_FW) < dev.writes.index(AC1_OUT), 'the firmware record is read again right before it: it must still say that the build has no such ports', dev.writes)
    dev, g, bridge = setup(Arena())
    g.reply(0, 0xCB, FW_D34)
    left = await hw.own_stop(bridge, g, dict(fl0, d34=(1, 0)), quiet_report())
    check(AE_OUT not in dev.writes and hw.GET_ROLES not in dev.writes and any('no command the build may lack' in w for w in left['not_put_back']),
          'Digital IO 3 / 4 are not made outputs when the controller never answered a read of the roles in this pass: that read is not sent blind', (dev.writes, left['not_put_back']))
    # the reply to the script's request is lost: the request is not written a second time
    class Deaf(Arena):
        def __call__(self, frame):
            back = super().__call__(frame)
            return None if frame == AC1_OUT else back
    arena = Deaf()
    dev, left, rep = await ended(arena, dict(fl0, roles={1: 2}), FW_D34)
    check(dev.writes.count(AC1_OUT) == 1 and rep.count('fail') >= 1 and not left['not_put_back'] and any('the device took the request' in seen for _, ok, seen in left['put_back'] if not ok),
          'an output role whose reply is lost is written once, and the report says that the device took it and it was not acknowledged (not "not put back")', (dev.writes, left['put_back'], left['not_put_back']))
    # the firmware record says "no such ports", and a reply about them said that they are outputs
    arena = Arena()
    arena.outputs = True
    dev, g, bridge = setup(arena)
    g.reply(0, 0xCB, FW_NO_D34)
    g.reply(0, 0xAF, D34_OUTPUTS)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, roles={1: 2}), rep)
    check(AC1_OUT not in dev.writes and hw.GET_D34 in dev.writes and arena.roles.get(1) != 2 and rep.count('fail') >= 1,
          'the firmware record says "no such ports" and a reply said that they are outputs: the script reads them, and Digital IO 1 is NOT made an output', (dev.writes, left['not_put_back']))

    # two replies come to the one read of the direction: "inputs", then "outputs"
    class Twice(Arena):
        def __call__(self, frame):
            back = super().__call__(frame)
            if frame[1] == 0xAF:
                back += bytes([2 + 7, 0, 0xAF, 0x01, 1, 0, 0, 0, 0, 0])
            return back
    dev, left, rep = await ended(Twice(), dict(fl0, roles={1: 2}), FW_D34)
    check(AC1_OUT not in dev.writes and rep.count('fail') >= 1, 'two replies to the one direction read, the second says "outputs": Digital IO 1 is NOT made an output', (dev.writes, left['not_put_back']))
    dev, left, rep = await ended(Arena(), dict(fl0, roles={1: 1, 2: 0}))
    check(bytes([0x03, 0xAC, 1, 1]) in dev.writes and bytes([0x03, 0xAC, 2, 0]) in dev.writes and hw.GET_D34 not in dev.writes and rep.count('fail') == 0,
          'a role that is not an output is put back without a look at the other side', dev.writes)

    # ── what the opt-in tests changed is read again at the end, and set when it differs ──
    GET_PWM = bytes([0x01, 0x93])
    V05 = [7700, 9900, 16100, 11300]
    GET_T = bytes([0x02, 0xDC, 7])
    SET_T = hw.panel_table_frame(7, 1, V05)
    check(SET_T == bytes([0x0D, 0xDD, 7, 7, 0, 1, 0x14, 0x1E, 0xAC, 0x26, 0xE4, 0x3E, 0x24, 0x2C]) and hw.Guard(3, windows=True).allow[0xDD] == (SET_T[0],),
          'the table request of the script is the one the guard knows from the page: one panel, action 0 (nothing stored)', SET_T.hex(' '))

    # nothing of it was touched: no request about PWM or a table
    dev, g, bridge = setup(Arena())
    left = await hw.own_stop(bridge, g, dict(fl0), quiet_report())
    check(not any(w[1] in (0x93, 0x92, 0xDC, 0xDD) for w in dev.writes) and 'pwm' not in left and 'win' not in left,
          'a pass that did not test PWM or a window table asks nothing about them at its end', dev.writes)

    # PWM: the period is the one found
    dev, g, bridge = setup(Arena())
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, pwm=1000), rep)
    check(dev.writes == [hw.STOP, hw.GET_MODE, GET_PWM] and left['pwm']['now']['period'] == 1000 and rep.count('fail') == 0 and rep.count('ok') == 3,
          'PWM tested, period as found: the end reads the PWM record once and reports it as a passed check', (dev.writes, report_rows(rep)))

    # PWM: another period, a duty still set, the ports still outputs (the pass was ended in the test)
    arena = Arena()
    arena.outputs, arena.period, arena.duty, arena.stop_ends_pwm = True, 2000, {3: 250, 4: 0}, False
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, pwm=1000, d34=(0, 0)), rep)
    i_off, i_per, i_dir = (dev.writes.index(f) if f in dev.writes else -1 for f in (bytes([0x04, 0x92, 3, 0, 0]), bytes([0x05, 0x92, 0xE8, 0x03, 0, 0]), bytes([0x03, 0xAE, 0, 0])))
    check(0 < i_off < i_per < i_dir and bytes([0x04, 0x92, 4, 0, 0]) not in dev.writes,
          'PWM left running with another period: the duty is set to 0, then the period the pass found, and only then the ports are made inputs again', dev.writes)
    check(arena.period == 1000 and arena.duty == {3: 0, 4: 0} and not arena.outputs and left['pwm']['now']['period'] == 1000 and rep.count('fail') == 0,
          'and the record read after that says so', report_rows(rep))

    # PWM: another period, the ports still outputs, and Stop has ended the duty (as the firmware does)
    arena = Arena()
    arena.outputs, arena.period, arena.duty = True, 2000, {3: 250, 4: 0}
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, pwm=1000, d34=(0, 0)), rep)
    check(not any(w[:2] == bytes([0x04, 0x92]) for w in dev.writes) and bytes([0x05, 0x92, 0xE8, 0x03, 0, 0]) in dev.writes and arena.period == 1000 and not arena.outputs and rep.count('fail') == 0,
          'the pass was ended in its PWM test: Stop ended the duty, the script sets the period it found while the ports are outputs, then makes them inputs', dev.writes)

    # PWM: the period request is acknowledged and not taken the first time
    class Deaf(Arena):
        def __call__(self, frame):
            if frame[1] == 0x92 and frame[0] == 5:
                self.asked = getattr(self, 'asked', 0) + 1
                if self.asked == 1:
                    return bytes([2 + 16, 0, 0x92]) + self.pwm_record()
            return super().__call__(frame)
    arena = Deaf()
    arena.outputs, arena.period = True, 2000
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, pwm=1000, d34=(0, 0)), rep)
    per, i_dir = bytes([0x05, 0x92, 0xE8, 0x03, 0, 0]), dev.writes.index(bytes([0x03, 0xAE, 0, 0]))
    check(dev.writes[:i_dir].count(per) == 2 and arena.period == 1000 and not arena.outputs and rep.count('fail') == 0,
          'a period request that is acknowledged and not taken: the script reads the record while the ports are still outputs and sends it once more, before it makes them inputs', dev.writes)

    # window table: the read at the end fails, so Stop goes out before the table request
    arena = Arena()
    arena.table_read = False
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(dev.writes[2:5] == [GET_T, hw.STOP, SET_T], 'a table read that fails at the end is followed by Stop before the table request (the panel may still wait for a read)', dev.writes)

    # window table: the read at the end fails and the Stop after it gets no answer: no table request
    arena = Arena()
    arena.table_read, arena.stop_acks = False, 1
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(SET_T not in dev.writes and dev.writes.count(GET_T) == 1 and left['win']['now'] is None
          and any(k == 'fail' and m.startswith('NOT put back') and 'panel 7' in m for k, m in report_rows(rep)),
          'when the Stop after a failed table read is not acknowledged, no table request and no further read go to the panel, and the report names it', (dev.writes, report_rows(rep)))

    # window table: another table on the panel, and the pass never asked for a change: it is not the pass's to set
    arena = Arena()
    arena.table = (1, [7600, 9800, 16000, 11200])
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(SET_T not in dev.writes and arena.table == (1, [7600, 9800, 16000, 11200]) and left.get('win_conflict') is True
          and any(k == 'fail' and '(it sent no table request): it is left as it is' in m for k, m in report_rows(rep)),
          'a table that differs from the one the pass read, when the pass sent no table request, is left as it is and reported as a failure', (dev.writes, report_rows(rep)))

    # window table: what the guard saw decides. A table request went to the device: the table is the pass's to set
    arena = Arena()
    arena.table = (1, [7600, 9800, 16000, 11200])
    dev, g, bridge = setup(arena)
    g.table_sent, g.table_test = 1, [7600, 9800, 16000, 11200]
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(SET_T in dev.writes and arena.table == (1, V05) and rep.count('fail') == 0, 'the bridge wrote a table request and the panel has the test table: the end sets the table the pass read', dev.writes)
    # ... and a third table, neither the one read nor the test table, is someone else's
    arena = Arena()
    arena.table = (1, [5000, 5000, 5000, 5000])
    dev, g, bridge = setup(arena)
    g.table_sent, g.table_test = 1, [7600, 9800, 16000, 11200]
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(SET_T not in dev.writes and arena.table == (1, [5000, 5000, 5000, 5000]) and left.get('win_conflict') is True and rep.count('fail') == 2,
          'a table that is neither the one the pass read nor its test table is left as it is, also after the pass sent a table request, and reported', (dev.writes, report_rows(rep)))
    # ... also when the first read of the mode record got no reply (fourth and fifth review: one
    # lost reply must not put the replies to everything after it out of step)
    class ModeOnce(Arena):
        def __call__(self, frame):
            if frame[1] == 0x1E and not getattr(self, 'lost1', False):
                self.lost1 = True
                return None
            return super().__call__(frame)
    arena = ModeOnce()
    arena.table = (1, [5000, 5000, 5000, 5000])
    dev, g, bridge = setup(arena)
    g.table_sent, g.table_test = 1, [7600, 9800, 16000, 11200]
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(SET_T not in dev.writes and arena.table == (1, [5000, 5000, 5000, 5000]) and left.get('win_conflict') is True and left['stopped'] is True,
          'the same after a mode read that got no reply: the table read is still told as the table read, and someone else\'s table is left as it is', (dev.writes, report_rows(rep)))
    # A table read whose answer cannot be told (no reply at all): what the panel has is not known, nothing is written over it
    class TableSilent(Arena):
        def __call__(self, frame):
            if frame[1] == 0xDC:
                return None
            return super().__call__(frame)
    arena = TableSilent()
    arena.table = (1, [5000, 5000, 5000, 5000])
    dev, g, bridge = setup(arena)
    g.table_sent, g.table_test = 1, [7600, 9800, 16000, 11200]
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(SET_T not in dev.writes and arena.table == (1, [5000, 5000, 5000, 5000]) and dev.writes.count(GET_T) == 2
          and any(k == 'fail' and m.startswith('NOT put back') and 'not known' in m for k, m in report_rows(rep)),
          'a table read that gets no reply (asked twice): no table is written over what the panel has, and the report says that it is not known', (dev.writes, report_rows(rep)))

    # (the sixth review) An acknowledged table read with no page in it is no answer about the panel.
    class TableShort(Arena):
        def __call__(self, frame):
            if frame[1] == 0xDC:
                return bytes([0x02, 0x00, 0xDC])
            return super().__call__(frame)
    arena = TableShort()
    arena.table = (1, [5000, 5000, 5000, 5000])
    dev, g, bridge = setup(arena)
    g.table_sent, g.table_test = 1, [7600, 9800, 16000, 11200]
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(SET_T not in dev.writes and arena.table == (1, [5000, 5000, 5000, 5000]) and dev.writes.count(GET_T) == 2
          and any(k == 'fail' and m.startswith('NOT put back') and 'not known' in m for k, m in report_rows(rep)),
          'a table read that is acknowledged with no table page in it (asked twice): no table is written over what the panel has', (dev.writes, report_rows(rep)))

    # (the seventh review) A full table page of a format this script does not know is no answer about the panel either.
    class TableOther(Arena):
        def __call__(self, frame):
            if frame[1] == 0xDC:
                return bytes([2 + 21, 0, 0xDC, 0, 9]) + bytes(20)
            return super().__call__(frame)
    arena = TableOther()
    arena.table = (1, [5000, 5000, 5000, 5000])
    dev, g, bridge = setup(arena)
    g.table_sent, g.table_test = 1, [7600, 9800, 16000, 11200]
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(SET_T not in dev.writes and arena.table == (1, [5000, 5000, 5000, 5000]) and dev.writes.count(GET_T) == 2
          and any(k == 'fail' and m.startswith('NOT put back') and 'not known' in m for k, m in report_rows(rep)),
          'a table read that is acknowledged with a page of another format (asked twice): no table is written over what the panel has', (dev.writes, report_rows(rep)))
    # An old reply with the pass's test table at once (the answer to an earlier read, with
    # that read's number), and the panel's real table (someone else's) 85 ms later.
    class TableLate(Arena):
        def __call__(self, frame):
            back = super().__call__(frame)
            if frame[1] == 0xDC and not getattr(self, 'once', False):
                self.once = True
                old = Arena(running=False)
                old.table = (1, [7600, 9800, 16000, 11200])
                self.dev.say(old(frame), no=other_no(self.dev.numbers[-1]))
                self.dev.say(back, after=0.085, no=self.dev.numbers[-1])
                return b''
            return back
    arena = TableLate()
    arena.table = (1, [5000, 5000, 5000, 5000])
    dev, g, bridge = setup(arena)
    arena.dev = dev
    g.table_sent, g.table_test = 1, [7600, 9800, 16000, 11200]
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(SET_T not in dev.writes and arena.table == (1, [5000, 5000, 5000, 5000]) and bridge.stale == 1 and bridge.order_lost is None and left.get('win_conflict')
          and left['win']['now'] == (1, [5000, 5000, 5000, 5000]),
          'an old reply with the test table, and the panel\'s real table 85 ms later: the old one is dropped (another request number), the real table is the one read, and no table is written over it',
          (dev.writes, bridge.stale, report_rows(rep)))
    # The same read, and replies go out of step right after it: what was read back is not proof.
    class TableLost(Arena):
        bridge = None

        def __call__(self, frame):
            if frame[1] == 0xDC and not getattr(self, 'once', False):
                self.once = True
                asyncio.get_running_loop().call_later(0.085, self.bridge._lose_order, 'a write to the device failed (test)')
            return super().__call__(frame)
    arena = TableLost()
    arena.table = (1, [7600, 9800, 16000, 11200])
    dev, g, bridge = setup(arena)
    arena.bridge = bridge
    g.table_sent, g.table_test = 1, [7600, 9800, 16000, 11200]
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(left.get('out_of_step') and rep.count('fail') >= 1 and any(k == 'fail' and 'stayed in step' in m for k, m in report_rows(rep)),
          'replies go out of step 85 ms after the end read the panel\'s table: the end does not report success', (dev.writes, report_rows(rep)))
    # The roles read back at the end: an old "input" record at once, the real "output" one 85 ms later.
    class RolesLate(Arena):
        def __call__(self, frame):
            if frame[1] == 0xAC:
                return bytes([0x02, 0x00, 0xAC])  # acknowledged, and not taken
            back = super().__call__(frame)
            if frame[1] == 0xAD and not getattr(self, 'once', False):
                self.once = True
                self.dev.say(bytes([2 + 4, 0, 0xAD, 1, 0, 0, 0]), no=other_no(self.dev.numbers[-1]))
                self.dev.say(back, after=0.085, no=self.dev.numbers[-1])
                return b''
            return back
    arena = RolesLate()
    arena.roles = {1: 2}
    dev, g, bridge = setup(arena)
    arena.dev = dev
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, roles={1: 1}), rep)
    check(arena.roles == {1: 2} and bridge.stale == 1 and not left.get('out_of_step') and rep.count('fail') >= 1 and any(k == 'fail' and 'Digital IO 1' in m for k, m in report_rows(rep)),
          'a role that is acknowledged and not taken, an old "input" record at the read after it and the real "output" one 85 ms later: the old record is dropped, and the end says that the role is not put back',
          (bridge.stale, report_rows(rep)))
    # The same read, and replies go out of step right after it.
    class RolesLost(Arena):
        bridge = None

        def __call__(self, frame):
            if frame[1] == 0xAD and not getattr(self, 'once', False):
                self.once = True
                asyncio.get_running_loop().call_later(0.085, self.bridge._lose_order, 'a write to the device failed (test)')
            return super().__call__(frame)
    arena = RolesLost()
    arena.roles = {1: 2}
    dev, g, bridge = setup(arena)
    arena.bridge = bridge
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, roles={1: 1}), rep)
    check(left.get('out_of_step') and any(k == 'fail' and 'stayed in step' in m for k, m in report_rows(rep)),
          'replies go out of step 85 ms after the roles were read back: the end does not report the role as put back without a failure', report_rows(rep))

    # window table: the read after the table request fails too: Stop follows that read as well
    class ReadOnce(Arena):
        def __call__(self, frame):
            if frame[1] == 0xDC:
                self.reads = getattr(self, 'reads', 0) + 1
                self.table_read = self.reads == 1
            return super().__call__(frame)
    arena = ReadOnce()
    arena.table = (1, [7600, 9800, 16000, 11200])
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(dev.writes[2:6] == [GET_T, SET_T, GET_T, hw.STOP] and left['win']['now'] is None and left['win_stop'][0],
          'a read that fails after the table request is followed by Stop too: the panel is not left waiting for a read', dev.writes)

    # PWM: another period, and the ports are inputs already: it cannot be set, and the report says so
    arena = Arena()
    arena.period = 2000
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, pwm=1000), rep)
    check(not any(w[1] == 0x92 for w in dev.writes) and rep.count('fail') == 1 and any(k == 'fail' and 'IT IS 2000 us' in m and 'only while Digital IO 3 / 4 are outputs' in m for k, m in report_rows(rep)),
          'another period while the ports are inputs: no PWM request is sent (the controller would refuse it), and the end fails with the reason', report_rows(rep))

    # PWM: the record cannot be read at the end
    class NoPwm(Arena):
        def __call__(self, frame):
            return bytes([0x02, 0x01, 0x93]) if frame[1] == 0x93 else super().__call__(frame)
    arena = NoPwm()
    arena.outputs, arena.period = True, 2000
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, pwm=1000, d34=(0, 0)), rep)
    i_per, i_dir = (dev.writes.index(f) if f in dev.writes else -1 for f in (bytes([0x05, 0x92, 0xE8, 0x03, 0, 0]), bytes([0x03, 0xAE, 0, 0])))
    check(left['pwm']['now'] is None and 0 < i_per < i_dir and arena.period == 1000 and not arena.outputs and not any(w[:2] == bytes([0x04, 0x92]) for w in dev.writes),
          'a PWM record that cannot be read at the end: the period the pass found is set all the same, before the ports are made inputs (after that it could not be set)', dev.writes)
    check(rep.count('fail') == 1 and any(k == 'fail' and 'at the end the PWM record' in m for k, m in report_rows(rep)), 'and the record that could not be read stays a failure', report_rows(rep))
    dev, g, bridge = setup(NoPwm())
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, pwm=1000), rep)
    check(left['pwm']['now'] is None and rep.count('fail') == 2, 'the same while the ports are inputs: the controller refuses the period, and both are failures', report_rows(rep))

    # PWM while a display still runs: nothing is set
    arena = Arena(stop_works=False)
    arena.outputs, arena.period, arena.duty, arena.stop_ends_pwm = True, 2000, {3: 250, 4: 0}, False
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, pwm=1000), rep)
    check(not any(w[1] == 0x92 for w in dev.writes) and len(left['not_put_back']) == 2, 'while a display still runs no PWM request is sent either', (dev.writes, left['not_put_back']))

    # window table: as found
    dev, g, bridge = setup(Arena())
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(dev.writes == [hw.STOP, hw.GET_MODE, GET_T] and left['win']['now'] == (1, V05) and rep.count('fail') == 0 and rep.count('ok') == 3,
          'window-table test, table as found: the end reads the panel\'s table once and reports it as a passed check', (dev.writes, report_rows(rep)))

    # window table: the test table is still on the panel (the pass was ended before Revert)
    arena = Arena()
    arena.table = (1, [7600, 9800, 16000, 11200])
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(dev.writes == [hw.STOP, hw.GET_MODE, GET_T, SET_T, GET_T, hw.GET_MODE] and arena.table == (1, V05) and rep.count('fail') == 0,
          'the test table still on the panel: the script sets the table it read before the test, and reads it again', (dev.writes, report_rows(rep)))

    # window table: the panel does not take it
    arena = Arena()
    arena.table, arena.table_set = (1, [7600, 9800, 16000, 11200]), 1
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(rep.count('fail') == 2 and any(k == 'fail' and 'not as asked' in str(d) for k, m, d in rep.rows if k == 'fail') and left['win']['now'] != left['win']['found'],
          'a table request that is acknowledged with "no valid reply" for the panel is not taken as put back: two failures', [(k, m) for k, m, _ in rep.rows])
    check(dev.writes == [hw.STOP, hw.GET_MODE, GET_T, SET_T, hw.STOP, GET_T, hw.GET_MODE] and left['win_stop'][0] and left['stops'] == 2,
          'after that result the script sends Stop before it reads the panel again (the firmware\'s rule: the panel may still wait for a read)', dev.writes)

    # window table: the panel does not take it, and the Stop after it gets no answer
    arena = Arena()
    arena.table, arena.table_set, arena.stop_acks = (1, [7600, 9800, 16000, 11200]), 1, 1
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    i_set = dev.writes.index(SET_T)
    check(GET_T not in dev.writes[i_set:] and left['win']['now'] is None and left['win_stop'][0] is False
          and any(k == 'fail' and 'Stop is acknowledged before the next request to the panel' in m for k, m in report_rows(rep)),
          'when that Stop is not acknowledged the panel is not read, and the report says so', (dev.writes, report_rows(rep)))

    # window table: it cannot be read at the end, so it is set again
    arena = Arena()
    arena.table_read = False
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(SET_T in dev.writes and rep.count('fail') == 1 and left['win']['now'] is None, 'a table that cannot be read at the end: the table found is set again (it changes nothing when it is there), and "not read" is a failure', report_rows(rep))

    # window table while a display still runs: no table request
    arena = Arena(stop_works=False)
    arena.table = (1, [7600, 9800, 16000, 11200])
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(SET_T not in dev.writes and any('table panel 7 had' in w for w in left['not_put_back']), 'while a display still runs no table is sent to a panel', (dev.writes, left['not_put_back']))

    check(hw.read_pwm_record(bytes(13)) is None and hw.read_pwm_record(bytes([2] + [0] * 15)) is None
          and hw.read_pwm_record(bytes([1, 0x07, 250, 0, 0xE8, 0x03, 0xD0, 0x07, 0, 0, 0, 0, 0, 0])) == {'present': True, 'outputs': True, 'duty3': 250, 'duty4': 1000, 'period': 2000},
          'the PWM record gives the period, both duties and the direction; another length or version is not read as one')
    check(hw.read_panel_table(bytes(20)) is None and hw.read_panel_table(bytes([0, 2] + [0] * 19)) is None
          and hw.read_panel_table(bytes([0, 1, 0x0B, 0, 0x14, 0x1E, 0xAC, 0x26, 0xE4, 0x3E, 0x24, 0x2C, 0xFF]) + bytes(8)) == (0, V05),
          'the table read gives the mode and the four on-times; another page format is not read as one')
    check(hw.read_panel_table(bytes([0x40, 1, 0x01, 1, 0x14, 0x1E, 0xAC, 0x26, 0xE4, 0x3E, 0x24, 0x2C, 0xFF]) + bytes(8)) is None
          and hw.read_panel_table(bytes([0, 1, 0x00, 1, 0x14, 0x1E, 0xAC, 0x26, 0xE4, 0x3E, 0x24, 0x2C, 0xFF]) + bytes(8)) is None
          and hw.read_panel_table(bytes([0, 1, 0x01, 2, 0x14, 0x1E, 0xAC, 0x26, 0xE4, 0x3E, 0x24, 0x2C, 0xFF]) + bytes(8)) is None
          and hw.read_panel_table(bytes([0, 1, 0x01, 1, 0xB0, 0xB3, 0, 0, 0, 0, 0, 0, 0xFF]) + bytes(8)) is None,
          'a panel status other than 0, a table the scan does not run yet, a mode that is not 0 or 1 and an on-time over the limit are not read as a table the script may set')

    # window table: the request is acknowledged with "no valid reply" for the panel, and the panel has the table all the same
    class Mute(Arena):
        def __call__(self, frame):
            if frame[1] == 0xDD:
                self.table = (frame[5], [frame[6 + 2 * i] | frame[7 + 2 * i] << 8 for i in range(4)])
                return bytes([2 + 4, 0, 0xDD, frame[2], frame[3], 0, 1])
            return super().__call__(frame)
    arena = Mute()
    arena.table = (1, [7600, 9800, 16000, 11200])
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(dev.writes.count(GET_T) == 2 and dev.writes[dev.writes.index(SET_T) + 1] == hw.STOP and left['win']['now'] == (1, V05) and rep.count('fail') == 1,
          'a table request with a failed result is still followed by a read: the report gives what the panel has now, and the failed request stays a failure', report_rows(rep))

    # window table: the panel holds the table found, but its scan does not run it
    arena = Arena()
    arena.table_flags = 0x00
    dev, g, bridge = setup(arena)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep)
    check(SET_T in dev.writes and left['win']['now'] is None and rep.count('fail') == 1, 'a table that the panel holds and its scan does not run is not "as found": the end sets it again and fails', report_rows(rep))

    # the end runs out of time after its Stop: the Stop that was acknowledged stays acknowledged
    class SlowTable(Arena):
        def __call__(self, frame):
            return None if frame[1] == 0xDC else super().__call__(frame)
    dev, g, bridge = setup(SlowTable())
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05), win_changed=True), rep, limit=1.0)
    rows = report_rows(rep)
    check(left['stop'] and left['stopped'] is True and 'longer than' in left.get('error', ''), 'a put-back that takes longer than the limit of the end does not undo what was done: Stop acknowledged, the display stopped', left)
    check(any(k == 'ok' and 'own Stop' in m for k, m in rows) and any(k == 'fail' and 'It did not' in m for k, m in rows) and not any('NOT KNOWN' in m for _, m in rows),
          'the report says: Stop acknowledged, and the end did not run to its end; it does not say that the state of the arena is unknown', rows)

    # Stop is acknowledged, but the record cannot be read
    dev, g, bridge = setup(Arena(record=False))
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, mode_touched=True), rep)
    check(left['stop'] and left['stopped'] is None and rep.count('fail') >= 1 and any('NOT CONFIRMED' in m for _, m in report_rows(rep)), 'no mode record after Stop: "not confirmed", a failure', report_rows(rep))
    check(bytes([0x02, 0x1D, 0x00]) in dev.writes, 'without the record the mode is set again when the pass ever changed it', dev.writes)

    # no answer at all
    dev, g, bridge = setup(None)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(dev.writes == [hw.STOP] * 3 and not left['stop'] and any('NOT KNOWN' in m for _, m in report_rows(rep)), 'no acknowledgment: Stop is sent three times, then "the state of the arena is not known"', report_rows(rep))

    # the device is lost
    dev, g, bridge = setup(Arena())
    bridge._from_device(None, OSError(6, 'Device not configured'))
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(dev.writes[:1] == [hw.STOP] and left['stop'] and ('note', 'the serial device had failed before') in report_rows(rep) and rep.count('fail') == 0,
          'a device that was reported lost and still answers: Stop is tried anyway, and the report says both', report_rows(rep))
    dev, g, bridge = setup(None)
    bridge._from_device(None, OSError(6, 'Device not configured'))
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(hw.STOP in dev.writes and not left['stop'] and any('NOT KNOWN' in m and 'lost' in m for _, m in report_rows(rep)), 'a lost device that does not answer: "the state of the arena is not known"', report_rows(rep))

    # leave_dark raises
    dev, g, bridge = setup(Arena())

    tried = []

    async def boom(frame):
        tried.append(bytes(frame))
        raise OSError(5, 'Input/output error')
    dev.write = boom
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(not left['stop'] and rep.count('fail') >= 1 and any('NOT KNOWN' in m for _, m in report_rows(rep)), 'a write error at the Stop is reported, not raised', report_rows(rep))
    check([cmd_of(t) for t in tried] == [hw.STOP] * 3 and len(set(tried)) == 3, 'and Stop is tried three times, as with a missing reply, each with a request number of its own', tried)

    # the first write of Stop fails, the second one goes out
    arena = Arena()
    dev, g, bridge = setup(arena)
    real_write, n_fail = dev.write, [1]

    async def flaky(frame):
        if n_fail[0]:
            n_fail[0] -= 1
            raise OSError(5, 'Input/output error')
        await real_write(frame)
    dev.write = flaky
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0), rep)
    check(left['stop'] and left['stopped'] is True, 'a Stop whose first write fails is sent again, and that one is acknowledged', report_rows(rep))

    # a write of the page fails: the page's way is closed and the pass is told
    dev = FakeDevice(Arena())
    dev.write = boom
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await ws.q.put(bytes([0x01, 0x1E]))
    await ws.q.put(bytes([0x01, 0x1E]))
    await asyncio.sleep(0.05)
    check(bridge.gone.is_set() and bridge.blocked and bridge.write_failed is not None, 'a request of the page that the device does not take ends the pass: the page\'s way is closed', bridge.write_failed)
    await ws.close()
    await page

    # ── the watchdog: a thread, not the event loop ──
    if sys.platform != 'win32':
        import tempfile
        for is_armed in (True, False):
            r, w = os.pipe()
            os.set_blocking(r, False)
            codes = []
            note = os.path.join(tempfile.mkdtemp(prefix='g6-hw-dog-'), 'WATCHDOG.txt')
            dog = hw.Watchdog(0.05, fd=lambda w=w: w, armed=lambda a=is_armed: a, leave=codes.append, note=note)
            dog.start()
            dog.join(4)
            try:
                got = os.read(r, 64)
            except BlockingIOError:
                got = b''
            if is_armed:
                check(codes == [3] and got == DOG_STOP * 3 and os.path.exists(note), 'the watchdog: past its limit it writes Stop three times to the device and ends the process with code 3', (codes, got))
            else:
                check(codes == [3] and got == b'', 'a pass that was never armed: the watchdog ends the process and writes nothing to the device', (codes, got))
            os.close(r)
            os.close(w)
        codes = []
        dog = hw.Watchdog(0.3, fd=lambda: None, armed=lambda: True, leave=codes.append)
        dog.start()
        dog.done.set()
        dog.join(2)
        check(not dog.is_alive() and codes == [] and not dog.fired, 'a pass that ended in time: the watchdog does nothing')
        # an event loop that gives no sign of life
        codes = []
        dog = hw.Watchdog(60, fd=lambda: None, armed=lambda: True, leave=codes.append, stall=0.4)
        dog.start()
        for _ in range(12):  # 1.2 s with a sign of life every 0.1 s
            dog.beat()
            await asyncio.sleep(0.1)
        check(not dog.fired, 'while the event loop gives a sign of life, the watchdog does nothing')
        time.sleep(1.0)  # the event loop is blocked: no sign of life
        dog.join(3)
        check(codes == [3] and 'sign of life' in dog.why, 'an event loop that is blocked for longer than the limit: the watchdog ends the pass', dog.why)

    # ── the guard arms on what the bridge read from the device, not on a word of the page ──
    dev = FakeDevice(Arena(running=False))
    g = hw.Guard(3)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await asyncio.sleep(0.01)
    check(g.arm() is not None, 'before the page has read the mode record through the bridge, the guard does not arm')
    await ws.q.put(bytes([0x01, 0x1E]))
    await asyncio.sleep(0.05)
    check(g.arm() is None and g.armed, 'after the controller\'s mode record went through the bridge, it does')
    await ws.close()
    await page
    dev = FakeDevice(Arena(running=True))
    g = hw.Guard(3)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await ws.q.put(bytes([0x01, 0x1E]))
    await asyncio.sleep(0.05)
    check(g.arm() is not None and g.found_running, 'a controller whose record says "a display runs": the guard does not arm')
    await ws.close()
    await page

    # ── a pass that was ended while 3 / 4 were outputs and Digital IO 1 was off for it (--d34-free) ──
    # Found: Digital IO 1 an output, 3 / 4 inputs. Now: 1 off, 3 / 4 outputs. With the role
    # put back first, the output rule held it back (3 / 4 were still outputs), then 3 / 4
    # became inputs, and the role was not asked again: Digital IO 1 stayed off (review of
    # 2027-01-01).
    arena = Arena()
    arena.roles, arena.outputs = {1: 0, 2: 0}, True
    dev, res, rep = await ended(arena, dict(fl0, roles={1: 2}, d34=(0, 0)), FW_D34)
    ae, ac = bytes([0x03, 0xAE, 0, 0]), bytes([0x03, 0xAC, 1, 2])
    check(arena.outputs is False and arena.roles.get(1) == 2 and not res['not_put_back'] and rep.count('fail') == 0
          and ae in dev.writes and ac in dev.writes and dev.writes.index(ae) < dev.writes.index(ac),
          'the end of a pass that found Digital IO 1 as an output and left it off with 3 / 4 as outputs: 3 / 4 become inputs FIRST, then Digital IO 1 is an output again',
          (arena.outputs, arena.roles, res['not_put_back'], [w.hex(' ') for w in dev.writes]))
    check(res['roles']['now'] == {1: 2, 2: 0} and res['d34']['now'] == (0, 0), 'and both are read back as found', (res.get('roles'), res.get('d34')))
    # The other way round: found 3 / 4 as outputs and Digital IO 1 off; now 1 is an output
    # and 3 / 4 are inputs. The role goes first, then the direction.
    arena = Arena()
    arena.roles, arena.outputs = {1: 2, 2: 0}, False
    dev, res, rep = await ended(arena, dict(fl0, roles={1: 0}, d34=(1, 0)), FW_D34)
    ae, ac = bytes([0x03, 0xAE, 1, 0]), bytes([0x03, 0xAC, 1, 0])
    check(arena.outputs is True and arena.roles.get(1) == 0 and not res['not_put_back'] and rep.count('fail') == 0
          and ae in dev.writes and ac in dev.writes and dev.writes.index(ac) < dev.writes.index(ae),
          'the other way round (found: 3 / 4 outputs, Digital IO 1 off): the role that takes the output away goes first, then 3 / 4 are outputs again',
          (arena.outputs, arena.roles, res['not_put_back'], [w.hex(' ') for w in dev.writes]))

    # ── the late rest of a reply whose framing was lost ──
    # Half a reply stays unfinished when the script takes the port; the reader starts
    # afresh; then the rest comes late, and it reads as a whole acknowledgment of Stop,
    # with the very request number the script's Stop has (the worst case: one in 255).
    # The device answers nothing.
    for answers in (False, True):
        arena = Arena()
        dev, g, bridge = setup(arena if answers else None)
        bridge.own_from = 201 - hw.Bridge.ORDINARY_MAX - 1  # the number the script's first request gets: 201
        half, rest = half_and_rest(201)
        dev.say(half)
        await asyncio.sleep(0.02)
        loop = asyncio.get_running_loop()
        loop.call_later(1.60, dev.on_data, rest, None)
        res = await hw.leave_dark(bridge, dict(fl0))
        if not answers:
            check(dev.numbers[:1] == [201] and bridge.resynced and not res['stop'] and bridge.noise > 0,
                  'the late rest of an old reply that reads as an acknowledgment of Stop, with the number of the script\'s Stop, is not taken as proof of it: it comes with bytes that are no frame '
                  '(the rest of the outer reply), and Stop stays unacknowledged', res)
        else:
            check(res['twice'] and res['stop'] and res['stopped'] is True and dev.writes.count(hw.STOP) == 2, 'with a controller that answers, the second Stop and the mode record confirm it', res)

    check(hw.read_mode_record(bytes(16)) is None and hw.read_mode_record(bytes([2] + [0] * 14)) is None and hw.read_mode_record(bytes([3] + [0] * 15)) is None,
          'a mode record of another length or version is not read as one')
    check(hw.read_mode_record(bytes([2, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 4, 6, 2])) == {'selected': 1, 'running': True, 'all_on_range': 4}, 'the mode record gives the mode, the display and the all-on range')
    hw.Bridge.WAIT = 1.5


def cli_tests():
    """The script as a program. It is in five files: a name that one of them does not
    import shows only when the line that uses it runs, so the command line is started here."""
    def cli(*args):
        r = subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr
    rc, out = cli('--help')
    check(rc == 0 and '--range' in out and '--device' in out, 'the script starts and prints its help', (rc, out[-300:]))
    nowhere = os.path.join(str(root), 'no-such-folder-for-this-test')
    rc, out = cli('--device', 'sim', '--out', nowhere, '--range', '1')
    check(rc == 2 and 'nothing brighter than range 2' in out, 'range 1 is refused on the command line, before anything is opened', (rc, out[-300:]))
    check(not os.path.exists(nowhere), 'and no output folder was made')
    # Digital outputs on a real controller with nobody at the arena: only on the command
    # frame, with the request-number rule, and with no point of that rule left open.
    bmod = sys.modules['g6_bench_hw_bridge']
    check(hw.outputs_without_person(open_points=()) is None and bmod.OUTPUT_RULE == 'request-number' and wire.FORM == 'frame-v2',
          'on the command frame, with the request-number rule and no open point, --dio and --d34 may run with nobody at the arena', hw.outputs_without_person(open_points=()))
    check(bmod.OUTPUT_RULE_OPEN == () and hw.outputs_without_person() is None,
          'today no point is open (a plain pass ran on a new-frame build, and Michael said yes to outputs with nobody at the arena): the script as it is lets them run', hw.outputs_without_person())
    check('cannot tell an old reply' in (hw.outputs_without_person(form='length-first') or '') and 'cannot tell an old reply' in (hw.outputs_without_person(rule='order') or ''),
          'on another wire form, or with a rule that goes by the order of replies, they may not')
    check('left open: a point' in (hw.outputs_without_person(open_points=('a point',)) or ''), 'and not while a review left a point of the rule open')
    import contextlib
    import io
    for opt in (('--dio', '1'), ('--d34',)):
        for patch, word in ((dict(OUTPUT_RULE_OPEN=('a point a review left open',)), 'a point a review left open'), (dict(OUTPUT_RULE='order'), 'cannot tell an old reply')):
            real_argv, real_vals, err, rc = sys.argv, {k: getattr(hw, k) for k in patch}, io.StringIO(), None
            sys.argv = [str(script), '--device', os.path.join(nowhere, 'no-such-port'), '--out', nowhere, *opt]
            for k, v in patch.items():
                setattr(hw, k, v)
            try:
                with contextlib.redirect_stderr(err):
                    hw.main()
            except SystemExit as e:
                rc = e.code
            finally:
                sys.argv = real_argv
                for k, v in real_vals.items():
                    setattr(hw, k, v)
            check(rc == 2 and '--attended' in err.getvalue() and word in err.getvalue() and not os.path.exists(nowhere),
                  '%s on a real controller without --attended, with %s: refused on the command line, before anything is opened' % (opt[0], ', '.join(patch)), (rc, err.getvalue()[-300:]))
    # Every name a part reads from its module scope is bound there (the parts import each
    # other by name). By scope, from the compiler's own symbol tables: a name that one
    # function imports for itself is not known in another.
    import builtins
    import symtable

    def unbound(src, name):
        top = symtable.symtable(src, name, 'exec')
        bound = set(dir(builtins)) | {'__file__', '__name__'}
        asked = set()

        def walk(t, is_top):
            for sym in t.get_symbols():
                n = sym.get_name()
                if (is_top or sym.is_declared_global()) and (sym.is_assigned() or sym.is_imported() or sym.is_namespace()):
                    bound.add(n)
                if sym.is_referenced() and (sym.is_global() or (is_top and not (sym.is_assigned() or sym.is_imported() or sym.is_namespace()))):
                    asked.add(n)
            for c in t.get_children():
                walk(c, False)
        walk(top, True)
        return sorted(asked - bound)

    check(unbound('import a\ndef f():\n    import b\n    return b.x\ndef g():\n    return a.y + b.x + c\n', 't') == ['b', 'c'],
          'the name check works by scope: a name imported inside one function is not known in another')
    for name in ('g6_bench_hw_frame.py', 'g6_bench_hw_guard.py', 'g6_bench_hw_bridge.py', 'g6_bench_hw_end.py', 'g6_bench_hw.py'):
        missing = unbound((script.parent / name).read_text(), name)
        check(not missing, 'every name %s reads from its module scope is defined or imported there' % name, missing)


async def main():
    cli_tests()
    fr = node_frames()
    if fr is None:
        check(False, 'the page\'s encoders could be run in Node (run through pixi)')
    else:
        guard_tests(fr)

    # ── the end-of-pass comparison and its words ──
    base = {'mode': 0, 'all_on_range': 3, 'dio': ['in_trigger', 'off'], 'd34': 'inputs'}
    ok, what = hw.end_state(dict(base), dict(base), 3)
    check(ok and 'the all-on range and the roles' in what, 'the end of a pass: everything as found reads as "as the pass found them"')
    ok, _ = hw.end_state(dict(base, all_on_range=4), dict(base), 3)
    check(not ok, 'a range the pass may show, and did not put back, fails the comparison')
    ok, _ = hw.end_state(dict(base, dio=['out_programmable', 'off']), dict(base), 3)
    check(not ok, 'a role that is not the one found fails it')
    left_, found_ = dict(base, all_on_range=3), dict(base, all_on_range=2)
    ok, what = hw.end_state(left_, found_, 3)
    check(ok and 'not compared' in what and 'found 2, read now 3' in what and 'the all-on range and the roles' not in what,
          'a found range brighter than the pass may show: the range is left out, and the words give both values', what)
    check(left_ == dict(base, all_on_range=3) and found_ == dict(base, all_on_range=2), 'and neither record is changed by the comparison (the report keeps what was found)')
    ok, what = hw.end_state(dict(base, all_on_range=2), dict(base, all_on_range=2), 3)
    check(ok and 'found 2, read now 2' in what, 'the same when the range did not change: the words do not say that it did', what)
    if sys.platform != 'win32':
        import json
        import tempfile
        d = tempfile.mkdtemp(prefix='g6-hw-found-')
        fl_ = {'mode_before': 0, 'allon_found': 2, 'roles': {}, 'd34': None, 'pwm': None, 'win': None}
        hw.note_found(d, fl_)
        fl_['roles'][1] = 2
        hw.note_found(d, fl_)
        fl_['roles'].pop(1)  # the pass read that the role is back
        fl_['d34'] = (0, 3)
        ff = hw.note_found(d, fl_)
        check(ff.drain(5.0) and not ff.failed, 'as-found.json is written on a thread of its own, and the writes end')
        with open(os.path.join(d, 'as-found.json')) as f:
            kept = json.load(f)
        check(kept.pop('schema') == 1 and kept.pop('written')[:2] == '20' and kept == {'mode': 0, 'all_on_range': 2, 'role_codes_of_digital_io_1_2': {'1': 2}, 'digital_io_3_4_mode_code_and_edges_byte': [0, 3]},
              'what the pass found is written to as-found.json the moment it is noted, and a value stays there after the pass has put it back', kept)
        fl_.pop('found_file')
        ff = hw.note_found(os.path.join(d, 'no-such-folder'), fl_)
        check(ff.drain(5.0) and len(ff.failed) == 1, 'a folder that cannot be written does not end the pass, and the failed write is kept for the report', ff.failed)
    ok, what = hw.end_state(dict(base, all_on_range=None), dict(base, all_on_range=2), 3)
    check(ok and 'read now not available' in what, 'and when the range could not be read at the end', what)
    ok, _ = hw.end_state(dict(base, all_on_range=3, mode=1), dict(base, all_on_range=2), 3)
    check(not ok, 'with the range left out, another mode still fails the comparison')
    ok, what = hw.end_state(dict(base, all_on_range=7), dict(base, all_on_range=7), 3)
    check(ok and 'not compared' in what, 'a found range the pass does not know (7) is left out the same way')

    frame_tests()

    # ── the script takes the port: no page write after it ──
    dev = FakeDevice(controller, slow=0.05)
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await asyncio.sleep(0.01)
    all_on = bytes([0x02, 0xFF, 0x03])
    await ws.q.put(bytes([0x01, 0x95]))  # under way when the script takes the port
    await asyncio.sleep(0.01)
    stop = asyncio.create_task(bridge.direct_stop())
    await asyncio.sleep(0)
    await ws.q.put(all_on)  # the page's late All on
    await ws.q.put(all_on)
    ok, _, seen = await stop
    await asyncio.sleep(0.2)
    check(ok, 'the script\'s Stop is acknowledged', seen)
    check(hw.STOP in dev.writes, 'Stop reached the device', dev.writes)
    after = dev.writes[dev.writes.index(hw.STOP) + 1:] if hw.STOP in dev.writes else None
    check(after == [], 'nothing is written to the device after the script\'s Stop', after)
    check(all_on not in dev.writes, 'the page\'s late All on never reached the device', dev.writes)
    check(dev.writes[0] == bytes([0x01, 0x95]), 'the page write that was under way was finished first', dev.writes)
    check(ws.closed and bridge.dropped == 2, 'the page\'s connection is closed and its two late requests are counted', bridge.dropped)
    check(bridge.guard.shown['all on'] == 0, 'a request that is dropped is not counted as shown', bridge.guard.shown)
    ws2 = FakeWS()
    await bridge.handler(ws2)
    check(ws2.closed and bridge.ws is None, 'a new connection of the page is refused after that')
    await page

    # ── a request the guard holds back closes the page's way to the device ──
    dev = FakeDevice(controller)
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await ws.q.put(bytes([0x02, 0xFF, 0x04]))
    await ws.q.put(bytes([0x02, 0xFF, 0x00]))  # all on at full light
    await ws.q.put(bytes([0x01, 0x00]))
    await ws.q.put(bytes([0x02, 0xFF, 0x04]) + bytes([0x01, 0x1E]))
    await asyncio.sleep(0.05)
    check(dev.writes == [bytes([0x02, 0xFF, 0x04])], 'all on at range 0 is not written to the device, and nothing the page writes after it is', dev.writes)
    check(bridge.violation.is_set() and bridge.blocked and bridge.dropped == 2, 'the pass is told, so that it ends, and the later writes are counted as dropped', bridge.dropped)
    ok, _, _ = await bridge.direct_stop()
    check(ok and dev.writes[-1] == hw.STOP, 'the script itself still reaches the device: its Stop goes out', dev.writes)
    await page

    # ── an output grant and what reaches the device ──
    def frame(status, echo, payload=b''):
        return bytes([2 + len(payload), status, echo]) + bytes(payload)

    async def until(cond, limit=2.0):
        """Wait for something that must happen (not a fixed time)."""
        end = time.monotonic() + limit
        while not cond() and time.monotonic() < end:
            await asyncio.sleep(0.005)
        return cond()

    def scripted(replies):
        """A device that answers each read from a list (None = no answer), and
        acknowledges everything else."""
        left = {k: list(v) for k, v in replies.items()}

        def answer(req):
            if req[1] in left:
                r = left[req[1]].pop(0) if left[req[1]] else None
                return b'' if r is None else frame(r[0], req[1], r[1])
            return frame(0, req[1])
        return answer

    async def paged(answer, **kw):
        dev = FakeDevice(answer)
        g = armed(**kw)
        bridge = hw.Bridge(dev, FakeTrace(), g)
        ws = FakeWS()
        return dev, g, bridge, ws, asyncio.create_task(bridge.handler(ws))

    async def asks(ws, dev, req, counter=None):
        """The page writes a request; wait until the device has it (and, with `counter`,
        until the guard has read the reply)."""
        n, c = len(dev.writes), (counter() if counter else None)
        await ws.q.put(req)
        await until(lambda: len(dev.writes) > n)
        if counter:
            await until(lambda: counter() > c)

    AE_OUT, AC_OUT1 = bytes([0x03, 0xAE, 0x01, 0x00]), bytes([0x03, 0xAC, 0x01, 0x02])
    GET_ROLES, GET_D34 = bytes([0x01, 0xAD]), bytes([0x01, 0xAF])
    for what, replies in (('is refused', [(0, ROLES_IN), (1, b'')]), ('says that Digital IO 1 is an output', [(0, ROLES_IN), (0, ROLES_OUT1)])):
        dev, g, bridge, ws, page = await paged(scripted({0xAD: replies}), d34=True)
        await asks(ws, dev, GET_ROLES, lambda: g.roles_n)
        ok = g.grant_d34() is None
        await asks(ws, dev, GET_ROLES, lambda: g.roles_n)
        await ws.q.put(AE_OUT)
        told = await until(bridge.violation.is_set)
        check(ok and told and AE_OUT not in dev.writes,
              'Digital IO 3 / 4 granted, then a read of the roles %s: "outputs" is not written to the device, and the pass is told' % what, dev.writes)
        await ws.close()
        await page
    for what, replies in (('is refused', [(0, D34_INPUTS), (1, b'')]), ('says "outputs"', [(0, D34_INPUTS), (0, D34_OUTPUTS)])):
        dev, g, bridge, ws, page = await paged(scripted({0xAF: replies}), dio=[1])
        await asks(ws, dev, GET_D34, lambda: g.d34_n)
        ok = g.grant_dio(1) is None
        await asks(ws, dev, GET_D34, lambda: g.d34_n)
        await ws.q.put(AC_OUT1)
        told = await until(bridge.violation.is_set)
        check(ok and told and AC_OUT1 not in dev.writes,
              'Digital IO 1 granted, then a read of Digital IO 3 / 4 %s: the output role is not written to the device, and the pass is told' % what, dev.writes)
        await ws.close()
        await page
    # A read that gets no answer: the grant is asked for as the pass does it, with the
    # count taken before the read. Nothing is granted, so the output request is held back.
    for req, out, key, kw, counter, grant in (
            (GET_ROLES, AE_OUT, 0xAD, {'d34': True}, lambda g: g.roles_n, lambda g, n: g.grant_d34(since=n)),
            (GET_D34, AC_OUT1, 0xAF, {'dio': [1]}, lambda g: g.d34_n, lambda g, n: g.grant_dio(1, since=n))):
        good = ROLES_IN if key == 0xAD else D34_INPUTS
        dev, g, bridge, ws, page = await paged(scripted({key: [(0, good), None]}), **kw)
        await asks(ws, dev, req, lambda: counter(g))
        n = counter(g)
        await asks(ws, dev, req)  # no answer comes
        why = grant(g, n)
        await ws.q.put(out)
        told = await until(bridge.violation.is_set)
        check(why is not None and told and out not in dev.writes and dev.writes == [req, req],
              'a read (0x%02X) that gets no answer after one that did: nothing is granted, the output request is not written to the device' % key, (why, dev.writes))
        await ws.close()
        await page
        # The page's status poll is under way when the count is taken; its reply comes
        # after that, and the read made for the grant gets no answer.
        dev, g, bridge, ws, page = await paged(lambda r: frame(0, r[1]) if r[1] != key else b'', **kw)
        await asks(ws, dev, req)             # the poll: written, not yet answered
        n = counter(g)                       # the pass takes its count
        dev.say(frame(0, key, good))         # the poll's reply
        await until(lambda: counter(g) > n)
        await asks(ws, dev, req)             # the read made for the grant: no answer
        why = grant(g, n)
        await ws.q.put(out)
        told = await until(bridge.violation.is_set)
        check(why is not None and 'unanswered' in why and told and out not in dev.writes,
              'the reply to the page\'s poll comes after the count and the read made for the grant (0x%02X) gets none: nothing is granted, nothing is written' % key, (why, dev.writes))
        dev.say(frame(0, key, good))         # the late answer
        await until(lambda: counter(g) > n + 1)
        check(grant(g, n) is not None, 'and the guard, closed by the request it held back, grants nothing after it either')
        await ws.close()
        await page
    # ── the output rule: the bridge's own read of the other side, right before the request ──
    hw.Bridge.GATE_QUIET, hw.Bridge.GATE_REPLY = 0.3, 0.2  # 2 s and 1.5 s on hardware

    def loop_arena(**kw):
        """A controller with both sides of the loop cables, which notes two outputs on one cable."""
        arena = Arena(running=False)
        arena.fw = FW_D34
        for k, v in kw.items():
            setattr(arena, k, v)
        return arena

    AC_IN1, HIGH1, HIGH3 = bytes([0x03, 0xAC, 0x01, 0x01]), bytes([0x03, 0xAA, 0x01, 0x01]), bytes([0x03, 0xAA, 0x03, 0x01])
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    n_sent = len(ws.sent)
    await ws.q.put(AC_OUT1)
    wrote = await until(lambda: AC_OUT1 in dev.writes)
    await until(lambda: len(ws.sent) > n_sent)
    check(ok and wrote and dev.writes[-2:] == [GET_D34, AC_OUT1] and arena.roles.get(1) == 2 and not bridge.violation.is_set(),
          'Digital IO 1 as an output: the bridge reads the direction of 3 / 4 itself, and writes the role right after the reply "inputs"', dev.writes)
    check(ws.sent[n_sent:] == [frame(0, 0xAC)] and bridge.own_reads == 1 and not bridge.asked,
          'the reply to the bridge\'s own read does not go to the page: the page gets the reply to its request only', ws.sent[n_sent:])
    await ws.q.put(HIGH1 + AC_IN1)
    await until(lambda: dev.writes[-3:] == [GET_D34, HIGH1, AC_IN1])
    check(dev.writes[-3:] == [GET_D34, HIGH1, AC_IN1] and bridge.own_reads == 2, 'a level is read for too; the way back (a role that is no output) is written without a read', dev.writes)
    await ws.close()
    await page
    # The page's read says "inputs", the grant is given, and at the moment of the request the ports are outputs.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    arena.outputs = True  # changed behind the page's back
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and AC_OUT1 not in dev.writes and dev.writes[-1] == GET_D34 and arena.roles.get(1) != 2 and g.closed and 'outputs, read just now' in g.closed,
          'the grant rests on "inputs", and Digital IO 3 / 4 are outputs when the request comes: the bridge\'s own read says so, the role is not written, the pass is told', (dev.writes, g.closed))
    await ws.close()
    await page
    # The other way round, with two requests in one message: the second is read for again.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, d34=True)
    await asks(ws, dev, GET_ROLES, lambda: g.roles_n)
    ok = g.grant_d34() is None

    class Meanwhile:
        """Digital IO 1 becomes an output right after "outputs" for 3 / 4 was written."""
        def __call__(self, req):
            back = arena(req)
            if req == AE_OUT:
                arena.roles[1] = 2
            return back
    dev.answer = Meanwhile()
    await ws.q.put(AE_OUT + HIGH3)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes[-3:] == [GET_ROLES, AE_OUT, GET_ROLES] and HIGH3 not in dev.writes,
          'two requests in one message: each gets its own read of the other side, and the second (a level on Digital IO 3) is not written when Digital IO 1 is an output by then', dev.writes)
    await ws.close()
    await page
    # The reply to the bridge's own read does not come.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    dev.answer = lambda req: b'' if req == GET_D34 else arena(req)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and AC_OUT1 not in dev.writes and 'no reply' in g.closed, 'the bridge\'s own read gets no reply: the request is held back', (dev.writes, g.closed))
    await ws.close()
    await page
    # A read of the page is unanswered when the request comes: the bridge does not read on top of it.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    dev.answer = lambda req: b'' if req == bytes([0x01, 0x95]) else arena(req)
    n_w = len(dev.writes)
    await ws.q.put(bytes([0x01, 0x95]) + AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes[n_w:] == [bytes([0x01, 0x95])] and 'still missing' in g.closed,
          'a read of the page has no reply when the request comes: the bridge makes no read of its own (its reply could not be told from a late one), and holds the request back', (dev.writes[n_w:], g.closed))
    await ws.close()
    await page
    # The same, and the page's reply comes while the bridge waits: then the read and the request go out.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    dev.answer = lambda req: (dev.say(frame(0, 0x95), after=0.08), b'')[1] if req == bytes([0x01, 0x95]) else arena(req)
    n_w = len(dev.writes)
    await ws.q.put(bytes([0x01, 0x95]) + AC_OUT1)
    wrote = await until(lambda: AC_OUT1 in dev.writes)
    check(ok and wrote and dev.writes[n_w:] == [bytes([0x01, 0x95]), GET_D34, AC_OUT1] and not bridge.violation.is_set(),
          'when that reply comes within the wait, the bridge reads and the request is written after it, in that order', dev.writes[n_w:])
    await ws.close()
    await page
    # Replies with a number no open request has (an old number, and the number the next
    # request will get) are dropped. The guard does not see them, nothing is out of step,
    # and an output request still gets the bridge's own read and goes out.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    n_d34, n_lines = g.d34_n, len(bridge.trace.lines)
    dev.say(frame(0, 0xAF, D34_OUTPUTS), no=other_no(dev.numbers[-1]))  # a number none of the last requests had: "outputs"
    dev.say(frame(0, 0xAF, D34_OUTPUTS), no=bridge.upcoming_no())       # one with the number the next request will have
    dev.say(frame(0, 0xAF, D34_OUTPUTS), no=bridge.upcoming_no(0xAF))   # and one with the number the bridge's next read of its own will have
    await until(lambda: bridge.stale == 3)
    dropped = [text for kind, text in bridge.trace.lines[n_lines:] if kind == '..']
    check(bridge.stale == 3 and bridge.order_lost is None and g.d34_n == n_d34 and g.may_drive and len(dropped) == 3 and all('answers no open request' in t for t in dropped),
          'replies with a number no open request has (an old one, the number the next request will get, the number the bridge\'s next read will get): dropped and written to the trace; the guard does not see them, and replies stay in step',
          (bridge.stale, bridge.order_lost, dropped))
    await asyncio.sleep(hw.Bridge.GATE_SETTLE + 0.02)
    await ws.q.put(AC_OUT1)
    wrote = await until(lambda: AC_OUT1 in dev.writes)
    check(ok and wrote and dev.writes[-2:] == [GET_D34, AC_OUT1] and not bridge.violation.is_set(),
          'an output request after them still gets the bridge\'s own read ("inputs", by its own number) and is written', dev.writes)
    await ws.close()
    await page
    # A second reply with the number of a read that was already answered: one of the two is
    # not the controller's answer, and the first one was taken. Nothing rests on it.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    dev.say(frame(0, 0xAF, D34_INPUTS))  # the number of the page's read again
    await until(lambda: bridge.order_lost is not None)
    n_w = len(dev.writes)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and 'second reply' in (bridge.order_lost or '') and not g.may_drive and dev.writes[n_w:] == [] and arena.roles.get(1) != 2,
          'a second reply with the number of a read that was already answered: replies are out of step, the grant ends, and no output request is written',
          (bridge.order_lost, dev.writes[n_w:], g.closed))
    await ws.close()
    await page
    # The page gets each answer with the number the page gave its request, whatever number
    # the request had on the device's side. On that side the page's ordinary requests go
    # round 1 to 127, and Stop, a trial, a frame position, the bridge's own reads and the
    # script's requests have numbers above (once per opcode in a pass).
    arena = loop_arena()
    dev = FakeDevice(arena)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    bridge.next_no = 124
    ws = FakeWS(first=17)
    page = asyncio.create_task(bridge.handler(ws))
    for req in (GET_FW, GET_D34, hw.GET_MODE, GET_ROLES, hw.GET_MODE, GET_D34, GET_FW, hw.GET_MODE):
        await asks(ws, dev, req)
    await asyncio.sleep(0.05)
    back = [r.req_no for r in wire.Replies().feed(b''.join(ws.sent_wire))]
    check(dev.numbers == [124, 125, 126, 127, 1, 2, 3, 4] and ws.numbers == list(range(17, 25)) and back == ws.numbers,
          'the requests reach the device with the bridge\'s own numbers, one more each (127 is followed by 1: the numbers above are for the bridge\'s own reads), and the page gets every answer with the number it gave the request',
          (dev.numbers, ws.numbers, back))
    await bridge.take()
    ok1, _, _ = await bridge.direct(hw.GET_MODE, 'the script reads the mode record')
    ok2, _, _ = await bridge.direct(hw.GET_MODE, 'and again')
    check(ok1 and ok2 and min(dev.numbers[-2:]) > hw.Bridge.ORDINARY_MAX and dev.numbers[-1] != dev.numbers[-2] and bridge.upcoming_no() == 5,
          'the script\'s own requests have numbers of their own (above 127, no number twice with one opcode), and the page\'s sequence is where it was', dev.numbers)
    await page
    # The numbers of the bridge's own reads of the other side: above 127, and none twice
    # with one opcode in a pass, however many requests lie between. (With one sequence of
    # 255 numbers the 256th request had the number of the first again, and a second copy
    # of an old "inputs" reply read as the answer to a new read.)
    own_nos = lambda dev, read: [n for w, n in zip(dev.writes, dev.numbers) if w == read and n > hw.Bridge.ORDINARY_MAX]  # noqa: E731
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    await ws.q.put(AC_OUT1)   # the bridge's first read of Digital IO 3 / 4: "inputs", and the role is written
    ok = await until(lambda: AC_OUT1 in dev.writes) and ok
    await ws.q.put(AC_IN1)
    await until(lambda: AC_IN1 in dev.writes)
    first = own_nos(dev, GET_D34)
    for _ in range(300):      # more requests than there are numbers
        await asks(ws, dev, hw.GET_MODE, lambda: g.mode_n)
    check(ok and len(first) == 1 and max(n for w, n in zip(dev.writes, dev.numbers) if w != GET_D34 or n not in first) <= hw.Bridge.ORDINARY_MAX
          and len(dev.writes) > 300 and not bridge.asked and bridge.order_lost is None,
          'the bridge\'s own read has a number above 127, and 300 requests of the page after it stay at 127 and below', (first, sorted(set(dev.numbers))[-3:]))
    arena.outputs = True      # behind the page's back: Digital IO 3 / 4 are outputs now

    def again(req, dev=dev, arena=arena, first=first):
        if req != GET_D34:
            return arena(req)
        dev.say(frame(0, 0xAF, D34_INPUTS), no=first[0])          # the old "inputs" reply again, at once
        dev.say(arena(req), after=0.085, no=dev.numbers[-1])      # the real answer ("outputs"), 85 ms later
        return b''
    dev.answer = again
    n_w = len(dev.writes)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    await asyncio.sleep(0.15)
    second = own_nos(dev, GET_D34)
    check(told and dev.writes[n_w:] == [GET_D34] and arena.roles.get(1) != 2 and len(second) == 2 and second[1] != second[0]
          and 'a second reply came with the number of a request that was already answered' in (bridge.order_lost or '') and not g.may_drive,
          'after more than 255 requests the old "inputs" reply of the bridge\'s first read comes again, 85 ms before the real answer ("outputs"): the new read has another number, '
          'the old reply puts replies out of step, and the role is NOT written', (second, dev.writes[n_w:], bridge.order_lost, g.closed))
    await ws.close()
    await page
    # Every read of the bridge's own has a number of its own, and when none is left no read
    # is made and the request is held back.
    real_settle = hw.Bridge.GATE_SETTLE
    hw.Bridge.GATE_SETTLE = 0.004
    try:
        arena = loop_arena()
        dev, g, bridge, ws, page = await paged(arena, dio=[1])
        await asks(ws, dev, GET_FW, lambda: g.reads)
        await asks(ws, dev, GET_D34, lambda: g.d34_n)
        ok = g.grant_dio(1) is None
        # The page's share: all numbers of the opcode but the last END_RESERVE, which are
        # kept for the end of the pass (review of 2027-01-01: with all 128 used by the
        # page, the end had none for its own read of the other side, and a digital port
        # that was found as an output was not put back).
        share = hw.Bridge.OWN_NUMBERS - hw.Bridge.END_RESERVE
        for k in range(share):
            n = len(dev.writes)
            await ws.q.put(HIGH1)
            ok = await until(lambda: len(dev.writes) >= n + 2 and not bridge.asked) and ok
        nos = own_nos(dev, GET_D34)
        check(ok and hw.Bridge.OWN_NUMBERS == 128 and len(nos) == share == 112 and len(set(nos)) == len(nos) and min(nos) >= 128 and max(nos) <= 255
              and bridge.upcoming_no(0xAF) is None and bridge.upcoming_no(0xAD) is not None and not bridge.violation.is_set(),
              '112 reads of the other side with one opcode get 112 of the numbers from 128 to 255, each one once', (len(nos), len(set(nos)), bridge.order_lost))
        n_w, reads_before, held_before = len(dev.writes), g.reads, g.held
        await ws.q.put(HIGH1)
        told = await until(bridge.violation.is_set)
        check(told and dev.writes[n_w:] == [] and 'none is left' in (g.closed or '') and 'kept for the end of the pass' in (g.closed or ''),
              'the 113th is not made (the numbers that are left are kept for the end of the pass), and the request is held back', (dev.writes[n_w:], g.closed))
        check(g.held == held_before + 1 and g.refused and g.reads == reads_before,
              'and it is in the list of what was held back, not in the count of what was written', (g.held - held_before, g.reads - reads_before, g.refused[-1:]))
        await ws.close()
        await page
        # The end of the pass: the script takes the port, and its own read of the other
        # side has a number no read with that opcode has had.
        await bridge.take()
        kept = bridge.upcoming_no(0xAF)
        n_w = len(dev.writes)
        async with bridge.lock:
            t_end = await bridge._write(GET_D34, own=True)
        await until(lambda: not bridge.asked)
        check(kept is not None and kept > hw.Bridge.ORDINARY_MAX and kept not in nos and t_end.req_no == kept and dev.writes[n_w:] == [GET_D34]
              and hw.Bridge.OWN_NUMBERS - bridge.own_used[0xAF] == hw.Bridge.END_RESERVE - 1,
              'after the page used up its share, the end\'s read of the other side still has a number of its own (16 were kept)',
              (kept, t_end.req_no, dev.writes[n_w:], bridge.own_used.get(0xAF)))
        await page
    finally:
        hw.Bridge.GATE_SETTLE = real_settle
    # A request whose reply never comes, and the page goes on: the reply to the next
    # request is given to the page (the controller answers in order, so the first one will
    # get none), nothing is waited for without end, and nothing is granted any more.
    arena = loop_arena(running=False)
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    lost_one = {'left': 1}

    def once_silent(req, arena=arena, lost_one=lost_one):
        if req == hw.GET_MODE and lost_one['left']:
            lost_one['left'] -= 1
            return b''
        return arena(req)
    dev.answer = once_silent
    n_sent, n_mode = len(ws.sent), g.mode_n
    await asks(ws, dev, hw.GET_MODE)          # written, never answered
    open_before = g.open[0x1E]
    for req in (hw.STOP, bytes([0x02, 0xFF, 0x03]), hw.GET_MODE):
        await asks(ws, dev, req)
    await until(lambda: len(ws.sent) >= n_sent + 3)
    back = [r.req_no for r in wire.Replies().feed(b''.join(ws.sent_wire))][-3:]
    check(ok and open_before == 1 and [f[2] for f in ws.sent[n_sent:]] == [0x30, 0xFF, 0x1E] and back == ws.numbers[-3:] and not bridge.asked
          and bridge.no_reply == 1 and g.open[0x1E] == 0 and g.mode_n == n_mode + 1 and not bridge.violation.is_set(),
          'one request gets no reply: the page still gets the replies to its Stop, its All on and its next read, each with the number it gave, and the lost one is no longer waited for',
          (ws.sent[n_sent:], back, [t.op for t in bridge.asked], bridge.no_reply, g.open))
    check('not the oldest' in (bridge.order_lost or '') and not g.may_drive and g.grant_dio(1) is not None and g.arm() is not None,
          'the output rule stays closed after it: the grant is gone, and nothing is granted or armed again in this pass', (bridge.order_lost, g.may_drive))
    n_sent = len(ws.sent)
    for _ in range(256):
        await asks(ws, dev, hw.GET_MODE)
    await until(lambda: len(ws.sent) >= n_sent + 256)
    check(len(ws.sent) == n_sent + 256 and not bridge.asked and bridge.no_reply == 1 and bridge.stale == 0,
          '256 reads after it are all answered to the page, and no request stays open', (len(ws.sent) - n_sent, len(bridge.asked), bridge.stale))
    n_w = len(dev.writes)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(told and dev.writes[n_w:] == [] and arena.roles.get(1) != 2, 'and an output request is still held back', (dev.writes[n_w:], g.closed))
    await ws.close()
    await page
    # A Qwiic write of 46 data bytes (its command form starts with 0x32, as a streamed frame
    # does) reaches the device as the command it is.
    i2c46 = bytes([0x32, 0xB1, 0x29, 46]) + bytes(range(46)) + bytes([0])
    dev, g, bridge, ws, page = await paged(lambda r: frame(0, r[1]), qwiic=True)
    n_sent = len(ws.sent)
    await asks(ws, dev, i2c46)
    await until(lambda: len(ws.sent) > n_sent)
    check(dev.writes == [i2c46] and ws.sent[n_sent:] == [frame(0, 0xB1)] and not bridge.violation.is_set() and g.shown['streamed frame'] == 0,
          'a Qwiic write of 46 data bytes goes through the bridge to the device and its reply to the page', (dev.writes, g.closed))
    await ws.close()
    await page
    # The page's block read of 480 bytes and its reply of 492 bytes (more than the reply
    # form holds): both go through the bridge whole, the reply with the page's number.
    read480 = bytes([0x09, 0x8C, 1, 0, 0xE0, 0x01, 0, 0, 0xE0, 0x01])
    body492 = bytes([1, 0, 0xE0, 0x01, 0, 0, 0x40, 0x9C, 0, 0, 5, 0]) + bytes(i % 251 for i in range(480))
    dev = None

    def long_block(req):
        return Raw(wire.reply_to_wire(0, 0x8C, body492, dev.numbers[-1])) if req[1] == 0x8C else frame(0, req[1])
    dev, g, bridge, ws, page = await paged(long_block)
    n_sent = len(ws.sent_wire)
    await asks(ws, dev, read480)
    await until(lambda: len(ws.sent_wire) > n_sent)
    back = wire.Replies().feed(b''.join(ws.sent_wire[n_sent:]))
    check(dev.writes == [read480] and len(back) == 1 and back[0].req_no == ws.numbers[-1] and tuple(back[0])[:2] == (0, 0x8C)
          and bytes(tuple(back[0])[2]) == body492 and not bridge.violation.is_set() and not bridge.asked and bridge.stale == 0,
          'a block read of 480 bytes goes through the bridge to the device, and its reply of 492 bytes to the page, whole and with the number the page gave',
          (dev.writes, len(back), g.closed))
    await ws.close()
    await page
    # The same with a trial and a table read that get no reply: the guard's own counts of
    # what is open are put right, and no trial stands behind a frame position.
    g = armed()
    g.sent(('pattern', 3, True))
    g.sent(('read', 0x1E))
    g.table_open, g.table_asked = 1, 7
    cut = g.trial_cut
    g.no_reply(0x08)
    g.no_reply(0x1E)
    g.no_reply(0xDC)
    g.reply(0, 0x08)
    check(not g.trials and g.trial == 'none' and g.trial_cut == cut + 1 and g.open[0x1E] == 0 and g.table_open == 0 and g.table_seen is None,
          'the guard is told of a trial, a mode read and a table read without a reply: none of them is open any more, and a later acknowledgment of a trial makes no trial',
          (list(g.trials), g.trial, g.open, g.table_open))
    # A reply with the number of the open request and another opcode is not its answer.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, d34=True)
    await asks(ws, dev, GET_ROLES, lambda: g.roles_n)
    ok = g.grant_d34() is None
    dev.answer = lambda req: frame(0, 0x9B) if req == bytes([0x01, 0x95]) else arena(req)
    await asks(ws, dev, bytes([0x01, 0x95]))
    await until(lambda: bridge.stale == 1)
    n_w = len(dev.writes)
    await ws.q.put(AE_OUT)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes[n_w:] == [] and bridge.order_lost is None and bridge.stale == 1 and [t.op for t in bridge.asked] == [0x95] and 'still missing' in g.closed,
          'a reply with the number of the open request and another opcode (0x9B for 0x95) is dropped: the request stays open, and Digital IO 3 / 4 as outputs are held back while its reply is missing',
          (dev.writes[n_w:], bridge.order_lost, g.closed))
    await ws.close()
    await page
    # A reply that answers an open request that is not the oldest one: replies are out of step.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    dev.answer = lambda req: b'' if req == bytes([0x01, 0x95]) else arena(req)
    await ws.q.put(bytes([0x01, 0x95]) + GET_D34)  # the first gets no reply, the second does
    await until(lambda: bridge.order_lost is not None)
    refused = g.grant_dio(1)  # the guard is told: nothing is granted on what came out of step
    check(refused is not None and not g.may_drive, 'a reply to the second of two open requests ends the grants of the pass, and no new one is given', refused)
    def grant_all_the_same():
        g.framing_lost, g.open[0xAF] = False, 0
        g.reply(0, 0xAF, D34_INPUTS)
        return g.grant_dio(1)
    why_not = grant_all_the_same()  # ... and with a grant given all the same, the rule holds on its own:
    await ws.q.put(AC_IN1)
    await until(lambda: AC_IN1 in dev.writes)
    await asyncio.sleep(0.05)  # its reply is in (replies are out of step for the rest of the pass: `order_lost`)
    why_not = why_not or grant_all_the_same()
    ok = ok and why_not is None
    n_w = len(dev.writes)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and AC_IN1 in dev.writes and dev.writes[n_w:] == [] and 'not the oldest' in bridge.order_lost and 'no longer be matched' in g.closed,
          'after it the way back still goes through, an output request does not, and no read is made for it', (why_not, dev.writes[n_w:], bridge.order_lost, g.closed))
    await ws.close()
    await page
    # The device takes no byte of the request, and a reply nobody asked for comes meanwhile.
    class Stuck(FakeDevice):
        rechecks = True

        def __init__(self, answer, bridge_of):
            super().__init__(answer)
            self.bridge_of = bridge_of

        async def write(self, data, recheck=None, sent=None, abandon=None):
            if cmd_of(data) == AC_OUT1:
                await asyncio.sleep(0.01)  # the device takes nothing; the event loop runs
                self.bridge_of()._from_device(self.frames(frame(0, 0xAF, D34_OUTPUTS)), None)
                why = recheck()
                if why:
                    raise hw.HeldBack(why)
            if sent:
                sent()
            await super().write(data)

    holder = {}
    arena = loop_arena()
    dev = Stuck(arena, lambda: holder['b'])
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_D34)
    g.reply(0, 0xAF, D34_INPUTS)
    ok = g.grant_dio(1) is None
    holder['b'] = bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes == [GET_D34] and bridge.blocked and not bridge.gone.is_set() and arena.roles.get(1) != 2,
          'the device takes no byte of the role and a reply nobody asked for comes meanwhile: the role is not written, the pass is told, the device is not taken for lost', dev.writes)
    check(g.writes == 0 and not bridge.asked, 'and it is not counted as a request the bridge wrote, nor as one that is open', (g.writes, list(bridge.asked)))
    await ws.close()
    await page

    class Slow(FakeDevice):
        """Like the serial device under backpressure: it takes no byte of a request in
        `hold` for `wait` seconds, the event loop runs meanwhile, and it asks `recheck`
        as the serial write does. `on_hold(frame)` is called when the request starts to
        wait. `sent` is called at the moment the request is taken."""
        rechecks = True

        def __init__(self, answer):
            super().__init__(answer)
            self.hold, self.on_hold, self.wait = [], None, 0.04

        async def write(self, data, recheck=None, sent=None, abandon=None):
            f = cmd_of(data)
            if f in self.hold:
                self.hold.remove(f)
                if self.on_hold:
                    self.on_hold(f)
                end = time.monotonic() + self.wait
                while time.monotonic() < end:
                    await asyncio.sleep(0.002)
                    why = recheck() if recheck else None
                    if why:
                        raise hw.HeldBack(why)
            if sent:
                sent()
            await super().write(data)

    async def slow_paged(arena, **kw):
        """The page has read the firmware record and the direction of Digital IO 3 / 4."""
        dev = Slow(arena)
        g = armed(**kw)
        bridge = hw.Bridge(dev, FakeTrace(), g)
        ws = FakeWS()
        page = asyncio.create_task(bridge.handler(ws))
        await asks(ws, dev, GET_FW, lambda: g.reads)
        await asks(ws, dev, GET_D34, lambda: g.d34_n)
        return dev, g, bridge, ws, page

    # A reply "inputs" with the very number of the bridge's own read comes while the device
    # has not yet taken that read. Its first byte came before the request was out, so it is
    # not the answer; and the rule takes nothing but the one answer in that time, whatever
    # the answer says.
    for behind in (True, False):
        arena = loop_arena()
        dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
        ok = g.grant_dio(1) is None
        arena.outputs = behind  # True: outputs, behind the page's back
        dev.hold, dev.on_hold = [GET_D34], lambda f, dev=dev, bridge=bridge: dev.say(frame(0, 0xAF, D34_INPUTS), no=bridge.upcoming_no(0xAF))
        n_w = len(dev.writes)
        await ws.q.put(AC_OUT1)
        told = await until(bridge.violation.is_set)
        check(ok and told and dev.writes[n_w:] == [GET_D34] and arena.roles.get(1) != 2 and bridge.order_lost is None and bridge.stale == 1 and 'byte(s) more' in g.closed,
              'a reply with the number of the bridge\'s own read comes before the device has taken that read (whose answer says "%s"): it is not the answer, '
              'and the role is not written: the controller sent more than the one answer' % ('outputs' if behind else 'inputs'),
              (dev.writes[n_w:], bridge.order_lost, g.closed))
        await ws.close()
        await page
    # The same with a second reply to the page's earlier read (that read's number again).
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    arena.outputs = True
    dev.hold, dev.on_hold = [GET_D34], lambda f: dev.say(frame(0, 0xAF, D34_INPUTS))
    n_w = len(dev.writes)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes[n_w:] == [] and arena.roles.get(1) != 2 and 'second reply' in (bridge.order_lost or ''),
          'a second reply to the page\'s earlier read comes before the device has taken the bridge\'s own read: replies are out of step, the read is not written, and neither is the role',
          (dev.writes[n_w:], bridge.order_lost, g.closed))
    await ws.close()
    await page
    # A reply with the number of the bridge's own read that BEGINS before the device has
    # taken the read and ENDS after it, cut at every byte, and no answer of the device's
    # own: a frame that began before its request was out is not the answer.
    cut_ok, n_cut = [], len(wire.reply_to_wire(0, 0xAF, D34_INPUTS, 1))
    real_reply = hw.Bridge.GATE_REPLY
    hw.Bridge.GATE_REPLY = 0.25
    try:
        for k in range(1, n_cut):
            arena = loop_arena()
            dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
            ok = g.grant_dio(1) is None
            arena.outputs = True

            def on_hold(f, dev=dev, bridge=bridge, k=k):
                whole = wire.reply_to_wire(0, 0xAF, D34_INPUTS, bridge.upcoming_no(0xAF))
                dev.on_data(whole[:k], None)
                dev.rest = whole[k:]
            dev.rest = None
            dev.hold, dev.on_hold = [GET_D34], on_hold
            dev.answer = lambda req, dev=dev, arena=arena: Raw(dev.rest) if (req == GET_D34 and dev.rest) else arena(req)
            n_w = len(dev.writes)
            await ws.q.put(AC_OUT1)
            told = await until(bridge.violation.is_set)
            cut_ok.append(bool(ok and told and dev.writes[n_w:] == [GET_D34] and arena.roles.get(1) != 2 and bridge.stale == 1 and 'no reply' in (g.closed or '')))
            await ws.close()
            await page
    finally:
        hw.Bridge.GATE_REPLY = real_reply
    check(len(cut_ok) == 14 and all(cut_ok),
          'a reply "inputs" with the number of the bridge\'s own read whose first 1 to 14 bytes come before the device has taken the read, the rest after it, and no other answer: '
          'never taken as the answer, the role is not written', cut_ok)
    # Half a reply comes while the device has not yet taken the page's output request.
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    dev.hold, dev.on_hold = [AC_OUT1], lambda f: dev.say(Raw(dev.frames(frame(0, 0xAF, D34_OUTPUTS))[:4]))
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and AC_OUT1 not in dev.writes and dev.writes[-1] == GET_D34 and arena.roles.get(1) != 2 and g.writes == 0 and g.closed and 'sent something after the read' in g.closed,
          'half a reply (4 bytes) after the bridge\'s read and before the device has taken a byte of the role: the role is not written', (dev.writes, g.closed))
    await ws.close()
    await page
    # The script takes the port while the device has not yet taken the page's output request.
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    dev.hold, dev.on_hold, dev.wait = [AC_OUT1], lambda f: asyncio.ensure_future(bridge.take()), 0.3
    await ws.q.put(AC_OUT1)
    await until(lambda: bridge.dropped == 1)
    check(ok and bridge.dropped == 1 and AC_OUT1 not in dev.writes and not bridge.violation.is_set() and not g.closed and g.writes == 0,
          'the script takes the port while the device has not taken a byte of the page\'s role: the role is dropped, not written', (dev.writes, bridge.dropped, g.closed))
    await page
    # The device is lost in that moment.
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    dev.hold, dev.on_hold, dev.wait = [AC_OUT1], lambda f: bridge._from_device(None, OSError('unplugged')), 0.3
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and AC_OUT1 not in dev.writes and 'the device is lost' in (g.closed or ''), 'a read error of the device in that moment: the role is not written', (dev.writes, g.closed))
    await page
    # The script's own request at the end of the pass: the same check before the first byte.
    for through_end in (False, True):
        arena = loop_arena()
        dev = Slow(arena)
        g = armed(dio=[1])
        g.reply(0, 0xCB, FW_D34)
        g.reply(0, 0xAF, D34_INPUTS)
        bridge = hw.Bridge(dev, FakeTrace(), g)

        def turned(f, arena=arena, dev=dev):
            arena.outputs = True
            dev.say(frame(0, 0xAF, D34_OUTPUTS))
        dev.hold, dev.on_hold = [AC_OUT1], turned
        if through_end:
            rep = quiet_report()
            left = await hw.own_stop(bridge, g, {'mode_before': 0, 'roles': {1: 2}}, rep)
            check(AC_OUT1 not in dev.writes and arena.roles.get(1) != 2 and any('Digital IO 1' in w for w in left['not_put_back']) and rep.count('fail') >= 1,
                  'the same at the end of the pass: Digital IO 1 is not made an output again, and the report has a failure for it', (dev.writes, left['not_put_back']))
        else:
            got, _, seen = await bridge.direct(AC_OUT1, 'the script sets the role', wait=0.2)
            check(not got and bridge.direct_state == 'held' and seen.startswith(hw.Bridge.HELD) and dev.writes == [GET_D34] and arena.roles.get(1) != 2,
                  'the script\'s own output role, and a reply "outputs" comes before the device has taken a byte of it: not written, and `direct` says "held"', (dev.writes, seen))
    # No output request reaches the device without the pass of the output rule, whoever calls the write.
    arena = loop_arena()
    dev = FakeDevice(arena)
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_D34)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    err = None
    try:
        async with bridge.lock:
            await bridge._write(AC_OUT1)
    except hw.HeldBack as e:
        err = str(e)
    check(err is not None and err.startswith(hw.Bridge.HELD) and dev.writes == [], 'the one write function refuses an output request that did not pass the rule (no read of the other side was made for it)', err)
    bridge.passed = (HIGH1, bridge.rx_bytes)
    try:
        async with bridge.lock:
            await bridge._write(AC_OUT1)
        err = None
    except hw.HeldBack as e:
        err = str(e)
    check(err is not None and dev.writes == [], 'and one whose pass was given for another request', err)
    # A grant that ends between the page's read and its output request, in one message: the bridge's own read does not replace it.
    dev, g, bridge, ws, page = await paged(scripted({0xAF: [(0, D34_INPUTS), (1, b''), (0, D34_INPUTS)]}), dio=[1])
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    await ws.q.put(GET_D34 + AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes == [GET_D34, GET_D34, GET_D34] and g.closed and 'its grant ended' in g.closed,
          'the page\'s read of the direction is refused (the grant ends) and its role request follows in the same message: the bridge\'s own read says "inputs", and the role is still not written',
          (dev.writes, g.closed))
    await ws.close()
    await page
    # The output rule may take only as long as the page waits for a request.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    dev.answer = lambda req: (dev.say(arena(req), after=0.5), b'')[1] if req == GET_D34 else arena(req)
    keep = hw.Bridge.PAGE_WAIT, hw.Bridge.GATE_REPLY
    hw.Bridge.PAGE_WAIT, hw.Bridge.GATE_REPLY = 0.15, 5.0
    t0 = time.monotonic()
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    took = time.monotonic() - t0
    hw.Bridge.PAGE_WAIT, hw.Bridge.GATE_REPLY = keep
    await asyncio.sleep(0.5)  # the late reply comes, and changes nothing
    check(ok and told and took < 1.0 and AC_OUT1 not in dev.writes and arena.roles.get(1) != 2 and 'no reply within' in (g.closed or ''),
          'a request of the page whose read of the other side is not answered in the time the page waits (0.5 s) is held back then, not written later behind the page\'s back', (took, dev.writes, g.closed))
    await ws.close()
    await page
    # A write that fails: the words do not say that the device took the request.
    class Dead(FakeDevice):
        async def write(self, data):
            if cmd_of(data) == AC_OUT1:
                raise TimeoutError('the serial device took no byte for 3 s')
            await super().write(data)
    arena = loop_arena()
    dev = Dead(arena)
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_D34)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    got, _, seen = await bridge.direct(AC_OUT1, 'the script sets the role', wait=0.2)
    check(not got and bridge.direct_state == 'write failed' and 'how much of the request the device took is not known' in seen and 'took the request' not in seen and dev.writes == [GET_D34],
          'an output role whose write fails is not tried again, and the words say that it is not known how much the device took (not "the device took it")', seen)
    if sys.platform != 'win32':
        # the real serial write loop, on a pipe that is full
        r, w = os.pipe()
        os.set_blocking(w, False)
        try:
            while True:
                os.write(w, b'\x00' * 65536)
        except BlockingIOError:
            pass
        sd = hw.SerialDevice('fake')
        sd.fd = w
        asked, err = [], None
        try:
            await asyncio.wait_for(sd.write(AC_OUT1, timeout=1.0, recheck=lambda: asked.append(1) or (None if len(asked) < 3 else 'its grant ended')), 5)
        except hw.HeldBack as e:
            err = str(e)
        check(err == 'its grant ended' and len(asked) == 3, 'the serial write asks again each time the device takes nothing, and gives the request up whole when its grant has ended', (err, len(asked)))
        os.set_blocking(r, False)
        drained = b''
        try:
            while True:
                drained += os.read(r, 1 << 20)
        except BlockingIOError:
            pass
        check(AC_OUT1 not in drained[-64:] and set(drained) == {0}, 'and no byte of it reached the device')
        marks = []
        await asyncio.wait_for(sd.write(AC_OUT1, timeout=1.0, recheck=lambda: marks.append('asked') or None, sent=lambda: marks.append(os.read(r, 16))), 5)
        check(marks == ['asked', AC_OUT1], 'the serial write asks once more right before the first byte, and says "out" once, at the moment the device has taken the last byte (the bytes are there then)', marks)
        os.close(r)
        os.close(w)
        # A request the device stops taking halfway: the rest is not sent.
        r, w = os.pipe()
        os.set_blocking(w, False)
        sd = hw.SerialDevice('fake')
        sd.fd = w
        big, err, t0 = bytes([0x32]) + bytes(400000), None, time.monotonic()
        try:
            await asyncio.wait_for(sd.write(big, timeout=2.0), 5)
        except TimeoutError as e:
            err = str(e)
        took = time.monotonic() - t0
        os.set_blocking(r, False)
        there = 0
        try:
            while True:
                there += len(os.read(r, 1 << 20))
        except BlockingIOError:
            pass
        check(err is not None and 'the rest is not sent' in err and 0 < there < len(big) and took < 1.0,
              'a request the device stops taking halfway is given up after %.2f s, and its rest is not sent (a late rest would finish the request at a moment nobody chose)' % hw.SerialDevice.PART_STALL,
              (err, there, round(took, 2)))
        os.close(r)
        os.close(w)

        # The same, and after the pause the device takes bytes again (this process did
        # not run for 0.3 s): the rest is still not sent.
        r, w = os.pipe()
        os.set_blocking(w, False)
        os.set_blocking(r, False)
        sd = hw.SerialDevice('fake')
        sd.fd = w
        took_first = []

        async def pause_then_take():
            await asyncio.sleep(0.02)
            time.sleep(0.3)
            try:
                while True:
                    took_first.append(len(os.read(r, 1 << 20)))
            except BlockingIOError:
                pass
        pausing = asyncio.create_task(pause_then_take())
        err = None
        try:
            await asyncio.wait_for(sd.write(big, timeout=2.0), 5)
        except TimeoutError as e:
            err = str(e)
        await pausing
        later = 0
        try:
            while True:
                later += len(os.read(r, 1 << 20))
        except BlockingIOError:
            pass
        check(err is not None and 'the rest is not sent' in err and 0 < sum(took_first) < len(big) and later == 0,
              'a request with a part out, a pause of 0.3 s and a device that takes bytes again after it: the rest is not sent', (err, sum(took_first), later))
        os.close(r)
        os.close(w)
        sd = hw.SerialDevice('fake')
        sd.halted = True
        err = None
        try:
            await sd.write(hw.STOP)
        except RuntimeError as e:
            err = str(e)
        check(err is not None and 'watchdog' in err, 'after the watchdog thread has taken the device, the event loop writes nothing more to it', err)
        halts, codes2 = [], []
        dog2 = hw.Watchdog(60, fd=lambda: None, armed=lambda: True, leave=codes2.append, stall=0.1, halt=lambda: halts.append(1))
        dog2.start()
        await asyncio.to_thread(dog2.join, 3.0)
        check(halts == [1] and codes2 == [3], 'the watchdog says so before it writes its Stop', (halts, codes2))

        # The real serial write on a pseudo-terminal, with the test as the controller.
        import tty

        class Wire(Numbered):
            """The controller's end of a pseudo-terminal. `reqs`: the requests it read, in
            the command form; `answer(request)` → [(after s, reply in the reply form)]."""

            def __init__(self, cls=hw.SerialDevice):
                super().__init__()
                self.master, slave = os.openpty()
                tty.setraw(slave)
                os.set_blocking(slave, False)
                os.set_blocking(self.master, False)
                self.dev = cls('pty')
                self.dev.fd = slave
                self.buf, self.reqs, self.answer = b'', [], None
                self.junk = b''  # bytes it read that were no frame
                self.loop = asyncio.get_running_loop()
                self.loop.add_reader(slave, self.dev._readable)
                self.loop.add_reader(self.master, self._read)

            def _read(self):
                try:
                    self.buf += os.read(self.master, 65536)
                except OSError:
                    return
                while True:
                    got = wire.take_frame(self.buf, wire.MAX_N_TO_CONTROLLER)
                    if got is None:
                        break
                    raw, self.buf = self.buf[:got.used], self.buf[got.used:]
                    if isinstance(got, wire.Dropped):
                        self.junk += raw
                        continue
                    req = self.took(raw)
                    self.reqs.append(req)
                    for after, back in (self.answer(req) if self.answer else []):
                        self.loop.call_later(after, self.say, back, got.req_no)

            def say(self, data, no=None):
                try:
                    os.write(self.master, self.frames(data, no))
                except OSError:
                    pass

            async def close(self):
                self.loop.remove_reader(self.master)
                await self.dev.close()
                os.close(self.master)

        class Sneaky(hw.SerialDevice):
            """Right before the bridge's read of the other side is written, a second reply
            "inputs" to the page's read is already in the serial input queue: the event
            loop has not seen it."""
            pre = None

            async def write(self, data, **kw):
                if cmd_of(data) == GET_D34 and self.pre:
                    pre, self.pre = self.pre, None
                    pre()
                    await asyncio.sleep(0)  # (not needed for the queue: the bytes are in it)
                await super().write(data, **kw)

        class Blind(Sneaky):
            def _take_in(self):  # the serial write as it was: it does not look into the input queue
                pass

        async def stale_in_queue(cls):
            w = Wire(cls)
            state = {'out': False}
            w.answer = lambda req: ([(0.0, frame(0, 0xCB, FW_D34))] if req[1] == 0xCB
                                    else [(0.12 if state['out'] else 0.0, frame(0, 0xAF, D34_OUTPUTS if state['out'] else D34_INPUTS))] if req[1] == 0xAF
                                    else [(0.0, frame(0, req[1]))])
            g = armed(dio=[1])
            bridge = hw.Bridge(w.dev, FakeTrace(), g)
            ws = FakeWS()
            page = asyncio.create_task(bridge.handler(ws))
            await asyncio.sleep(0.05)
            await ws.q.put(GET_FW)
            await until(lambda: g.reads >= 1)
            await ws.q.put(GET_D34)
            await until(lambda: g.d34_n >= 1)
            ok = g.grant_dio(1) is None
            state['out'] = True  # behind the page's back: Digital IO 3 / 4 are outputs now
            w.dev.pre = lambda: w.say(frame(0, 0xAF, D34_INPUTS), bridge.upcoming_no(0xAF))
            await ws.q.put(AC_OUT1)
            await until(lambda: bridge.violation.is_set() or AC_OUT1 in w.reqs, 1.5)
            await asyncio.sleep(0.3)
            res = (ok, AC_OUT1 in w.reqs, bridge.violation.is_set(), bridge.order_lost)
            await ws.close()
            await page
            await w.close()
            return res
        ok, wrote, told, lost = await stale_in_queue(Sneaky)
        check(ok and not wrote and told and lost is None,
              'a reply "inputs" with the number of the bridge\'s read that waits in the serial input queue when the bridge writes that read is not taken as the answer (it came before the request was out): '
              'the role is not written (real serial write, pseudo-terminal)', (ok, wrote, told, lost))
        ok, wrote, told, lost = await stale_in_queue(Blind)
        check(ok and wrote, 'the same with a serial write that does not look into the input queue: the role IS written (the test can fail)', (ok, wrote, told, lost))

    # The page's time limit holds through the write: a device that takes no byte of the request for longer is not written to.
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    dev.hold, dev.wait = [AC_OUT1], 0.8
    n_w, t0 = len(dev.writes), time.monotonic()
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set, 1.5)
    took = time.monotonic() - t0
    await asyncio.sleep(0.5)
    check(ok and told and dev.writes[n_w:] == [GET_D34] and arena.roles.get(1) != 2 and 'no longer waits' in (g.closed or '') and took < 0.6,
          'an output request of the page that the device does not take within %.1f s after it came in is not written later (the read was prompt, the write waited)' % hw.Bridge.PAGE_WAIT,
          (dev.writes[n_w:], g.closed, round(took, 2)))
    await ws.close()
    await page

    # The script's requests: a reply belongs to its request.
    class Planned(FakeDevice):
        """Answers each request as planned: a list of (seconds, frame)."""
        def __init__(self, plan):
            super().__init__()
            self.plan, self.at = plan, []

        async def write(self, data):
            self.took(data)
            self.at.append(time.monotonic())
            for after, back in (self.plan.pop(0) if self.plan else []):
                self.say(back, after, no=self.numbers[-1])
    # The acknowledgment of a first role comes late; the second role is refused.
    IN1, IN2 = bytes([0x03, 0xAC, 0x01, 0x01]), bytes([0x03, 0xAC, 0x02, 0x01])
    dev = Planned([[(0.3, frame(0, 0xAC))], [(0.35, frame(3, 0xAC))]])
    bridge = hw.Bridge(dev, FakeTrace())
    got1, _, _ = await bridge.direct(IN1, 'the script sets a role', tries=1, wait=0.1)
    got2, _, seen2 = await bridge.direct(IN2, 'the script sets a second role', tries=1, wait=0.8)
    check(not got1 and not got2 and bridge.direct_state == 'refused' and dev.writes == [IN1, IN2],
          'a late acknowledgment of an earlier request with the same command is not taken for the answer to the next one (it has the number of the earlier one): its refusal is seen',
          (got1, got2, bridge.direct_state, seen2))
    # A request that can be repeated takes the answer to an earlier try of it.
    dev = Planned([[], [(0.0, frame(0, 0x30))]])
    bridge = hw.Bridge(dev, FakeTrace())
    got, _, seen = await bridge.direct(hw.STOP, 'the script sends Stop', tries=3, wait=0.1)
    check(got and dev.writes == [hw.STOP, hw.STOP], 'a Stop whose first try got no reply is acknowledged by the reply to its second try', (got, seen, dev.writes))
    # An output request: an acknowledgment, and a refusal right after it.
    dev = FakeDevice(lambda r: frame(0, 0xAF, D34_INPUTS) if r == GET_D34 else frame(0, 0xAC) + frame(3, 0xAC))
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_D34)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    got, _, seen = await bridge.direct(AC_OUT1, 'the script sets the role', wait=0.3)
    check(not got and bridge.direct_state == 'unclear' and dev.writes == [GET_D34, AC_OUT1] and 'not known' in seen,
          'an output request that gets an acknowledgment and then a second reply is not reported as done, and is not asked again', (got, bridge.direct_state, seen))
    # After a write that failed the next request is written at once: its marker ends what the controller may hold of the failed one.
    class Once(Planned):
        async def write(self, data):
            if not self.writes:
                self.took(data)
                self.at.append(time.monotonic())
                raise TimeoutError('the serial device took no byte for 0.15 s with 512 of 8127 bytes of a request out')
            await super().write(data)
    dev = Once([[(0.0, frame(0, 0x30))]])
    bridge = hw.Bridge(dev, FakeTrace())
    got, _, seen = await bridge.direct(hw.STOP, 'the script sends Stop', tries=2, wait=0.3)
    check(got and len(dev.at) == 2 and not hasattr(hw.Bridge, 'WRITE_REST'),
          'after a write that failed, the request is asked again after the fresh start of the reply stream, with no pause of its own (no reading rule of the controller has a time in it)',
          (got, [round(t - dev.at[0], 2) for t in dev.at]))
    # the records the output rule reads must be exactly the records
    gx = armed(dio=[1], d34=True)
    gx.reply(0, 0xCB, FW_D34)
    check(gx.output_ok(GET_D34, 0, D34_INPUTS) is None and gx.output_ok(GET_D34, 0, D34_INPUTS + b'\x00') is not None
          and gx.output_ok(GET_D34, 0, bytes([0x09, 0, 0, 0, 0, 0, 0])) is not None and gx.output_ok(GET_D34, 0, bytes([0x01, 2, 0, 0, 0, 0, 0])) is not None,
          'the direction record is taken only with its exact length, known flags and a direction that is 0 or 1')
    check(gx.output_ok(GET_ROLES, 0, bytes([1, 0, 1, 0])) is None and gx.output_ok(GET_ROLES, 0, bytes([1, 0, 1, 0, 0])) is not None
          and gx.output_ok(GET_ROLES, 0, bytes([1, 0, 7, 0])) is not None and gx.output_ok(GET_ROLES, 0, bytes([1, 2, 1, 0])) is not None,
          'the roles record is taken only with its exact length, roles the firmware has and levels that are 0 or 1')
    check(gx.output_ok(GET_D34, 0, bytes([0x01, 0, 0xF0, 0, 0, 0, 0])) is not None, 'a direction record with reserved bits in its edges byte is not taken')
    gv = armed(dio=[1])
    gv.reply(0, 0xCB, FW_NO_D34 + b'\x00')
    side, read, why = gv.output_read(AC_OUT1)
    check(gv.fw_first is None and gv.fw_dio34 is None and side == '12' and read is None and bool(why),
          'a first firmware record that is too long says nothing about the build: no read of the other side is made on it, and the request is held back', (gv.fw_dio34, read, why))
    gv = armed(dio=[1])
    other = bytes([3]) + FW_NO_D34[1:]
    gv.reply(0, 0xCB, other)
    side, read, why = gv.output_read(AC_OUT1)
    check(gv.fw_first is None and read is None and bool(why) and gv.output_ok(GET_FW, 0, other) is not None,
          'a firmware record with a version this script does not know says nothing about the ports, also when it is the one read first', (read, why))
    # Through the bridge: the reply to its own read can never be the record it is held against.
    recs = [FW_NO_D34 + b'\x00', bytes([2, 2, 10, 0x00]) + b'0badc0de' + FW_TAIL[8:]]
    dev = FakeDevice(lambda r: frame(0, 0xCB, recs.pop(0) if len(recs) > 1 else recs[0]) if r == GET_FW else frame(0, r[1]))
    g = armed(dio=[1])
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await asks(ws, dev, GET_FW, lambda: g.reads)
    got, _, seen = await bridge.direct(AC_OUT1, 'the script sets the role', wait=0.3)
    check(not got and bridge.direct_state == 'held' and dev.writes == [GET_FW],
          'after a first firmware record that is too long, a second record (another build) cannot stand for itself: the bridge makes no read, the role is not written', (got, bridge.direct_state, dev.writes, seen))
    await page
    # An output request: an acknowledgment, and the start of another reply in the same bytes.
    dev = FakeDevice(lambda r: frame(0, 0xAF, D34_INPUTS) if r == GET_D34 else Cut(frame(0, 0xAC) + frame(3, 0xAC), 6))
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_D34)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    got, _, seen = await bridge.direct(AC_OUT1, 'the script sets the role', wait=0.3)
    check(not got and bridge.direct_state == 'unclear', 'an output request that gets an acknowledgment and the start of a second reply is not reported as done', (got, bridge.direct_state, seen))

    # The page's time limit is one for the whole message, from the moment it came in.
    class Timed(FakeDevice):
        async def write(self, data):
            self.at = getattr(self, 'at', []) + [(time.monotonic(), cmd_of(data))]
            await super().write(data)
    arena = loop_arena()
    dev = Timed(arena)
    g = armed(dio=[1])
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    t0 = time.monotonic()
    await ws.q.put(AC_OUT1 * 7)
    told = await until(bridge.violation.is_set, 2.0)
    await asyncio.sleep(0.4)
    outs = [t - t0 for t, f in dev.at if f == AC_OUT1]
    check(ok and told and 1 <= len(outs) < 7 and max(outs) < hw.Bridge.PAGE_WAIT + 0.05 and 'no longer waits' in (g.closed or ''),
          'seven output requests in one message: those the rule cannot let through within %.1f s after the message came in are not written' % hw.Bridge.PAGE_WAIT,
          ([round(t, 2) for t in outs], g.closed))
    await ws.close()
    await page
    # And a request that came in while an earlier one waited for the device keeps the time it came in.
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    dev.hold, dev.wait = [GET_FW], 0.7
    n_w = len(dev.writes)
    await ws.q.put(GET_FW)
    await asyncio.sleep(0.05)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set, 2.0)
    await asyncio.sleep(0.3)
    check(ok and told and dev.writes[n_w:] == [GET_FW] and arena.roles.get(1) != 2 and 'no longer waits' in (g.closed or ''),
          'an output request that waited 0.65 s behind another request of the page is not written (the page gave it up after 0.5 s)', (dev.writes[n_w:], g.closed))
    await ws.close()
    await page

    # The end of a pass while old replies are still on their way (an acknowledgment of
    # Stop, a mode record that says "stopped", both to requests that were given up): they
    # have the numbers of those requests, and are not taken for the answers to the
    # script's own Stop and its own read. The first Stop of the script is lost on its way.
    class DropsOne(Arena):
        def __call__(self, frame):
            if frame[1] == 0x30 and not getattr(self, 'dropped', False):
                self.dropped = True
                return b''  # the controller never got this Stop
            return super().__call__(frame)
    stale_mode = Arena(running=False)(hw.GET_MODE)
    arena = DropsOne()
    dev = FakeDevice(arena)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    bridge.own_from = 201 - hw.Bridge.ORDINARY_MAX - 1  # the script's Stops get the numbers 201, 202, …
    dev.say(STOP_OK, after=0.3, no=7)     # while the script's first Stop is open
    dev.say(stale_mode, after=0.6, no=9)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, {'mode_before': 0, 'mode_touched': False, 'roles': {}, 'd34': None}, rep)
    check(dev.numbers[:2] == [201, 202] and dev.writes[:2] == [hw.STOP, hw.STOP] and bridge.stale == 2,
          'an old acknowledgment of Stop that comes while the script\'s own Stop is open is not its answer (another request number): the Stop the controller never got is sent again',
          (dev.numbers[:3], dev.writes[:3], bridge.stale))
    check(left['stop'] and left['twice'] and left['stopped'] is True and arena.running is False and rep.count('fail') == 0,
          'and "no display is running" is what the controller says to the script\'s own read, with the display really stopped', (left['stop'], left['stopped'], arena.running, report_rows(rep)))
    # A frame position and a Stop in one message of the page: both reach the device, in order.
    if fr is not None:
        dev, g, bridge, ws, page = await paged(lambda r: frame(0, r[1]))
        POS = bytes([0x03, 0x70, 0x03, 0x00])
        await asks(ws, dev, bytes.fromhex(fr['trialHold']), lambda: g.reads + g.writes + (g.trial == 'live'))
        live = await until(lambda: g.trial == 'live')
        await ws.q.put(POS + hw.STOP)
        wrote = await until(lambda: dev.writes[-2:] == [POS, hw.STOP])
        check(live and wrote and not bridge.violation.is_set() and not g.closed,
              'a frame position and a Stop in one message of the page: both are written, in that order, and nothing is held back', dev.writes)
        await ws.close()
        await page
    # The script takes the port while a request of the page waits for the wire to be quiet.
    dev, g, bridge, ws, page = await paged(scripted({0xAF: [(0, D34_INPUTS), None]}), dio=[1])
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    await ws.q.put(GET_D34 + AC_OUT1)
    asked = await until(lambda: dev.writes == [GET_D34, GET_D34])
    taking = asyncio.create_task(bridge.take())
    await until(lambda: bridge.taken)
    bridge._from_device(dev.frames(frame(0, 0xAF, D34_INPUTS)), None)  # the reply comes after the script has the port
    await asyncio.wait_for(taking, 3)
    check(ok and asked and dev.writes == [GET_D34, GET_D34] and bridge.dropped == 1 and not bridge.violation.is_set() and not g.closed,
          'the script takes the port while a role of the page waits for a reply: the role is dropped (not held back), no read is made for it, nothing is written after the script has the port', dev.writes)
    await page

    # ── before the pass is armed, a display request of the page is held back ──
    dev = FakeDevice(controller)
    g = hw.Guard(3)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await ws.q.put(bytes([0x01, 0x1E]))
    await ws.q.put(bytes([0x02, 0xFF, 0x03]))  # in range, but the pass has not armed
    await ws.q.put(bytes([0x01, 0x30]))
    await asyncio.sleep(0.05)
    check(dev.writes == [bytes([0x01, 0x1E])] and bridge.violation.is_set(), 'not armed: the read goes through, all on does not, and the pass is told', dev.writes)
    left = await hw.own_stop(bridge, g, {'mode_before': 0}, quiet_report())
    check(left is None and dev.writes == [bytes([0x01, 0x1E])], 'and that pass ends without a Stop: nothing but reads ever reached the controller', dev.writes)
    await page

    # ── only the page of this run is taken as the page ──
    dev = FakeDevice(controller)
    bridge = hw.Bridge(dev, FakeTrace(), armed(), token='4f1c')
    for wrong in (FakeWS(), FakeWS('/'), FakeWS('/other')):
        await wrong.q.put(bytes([0x01, 0x30]))
        await bridge.handler(wrong)
        check(wrong.closed and dev.writes == [] and bridge.ws is None, 'a client without the token of this run is turned away, and what it wrote goes nowhere', getattr(wrong, 'path', None))
    ws = FakeWS('/4f1c')
    page = asyncio.create_task(bridge.handler(ws))
    await ws.q.put(bytes([0x01, 0x1E]))
    await asyncio.sleep(0.05)
    check(dev.writes == [bytes([0x01, 0x1E])], 'the client with the token is the page', dev.writes)
    await ws.close()
    await page

    # ── another reply is half sent when the script takes the port ──
    # Its last bytes hold a whole acknowledgment of Stop and arrive late; the device never
    # answers Stop. The reply is read to its end: it is one reply to another request.
    dev = FakeDevice(None)
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    bridge.own_from = 201 - hw.Bridge.ORDINARY_MAX - 1  # the number the script's Stop gets: 201
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await asyncio.sleep(0.01)
    half, rest = half_and_rest(201)
    dev.say(half)
    dev.say(rest, after=0.32)
    await asyncio.sleep(0.02)
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.6)
    check(not ok and dev.numbers == [201] and bridge.stale == 1 and not bridge.resynced,
          'the late last bytes of another reply, which hold a whole acknowledgment of Stop with the number of the script\'s Stop, do not acknowledge it: they are the payload of that reply, and it is dropped whole',
          (seen, bridge.stale, bridge.resynced))
    await page
    # The same, and then the device does answer: that reply is the acknowledgment.
    dev = FakeDevice(lambda fr_: STOP_OK if fr_ == hw.STOP else b'')
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await asyncio.sleep(0.01)
    half, rest = half_and_rest(7)
    dev.say(half)
    dev.say(rest, after=0.32)
    await asyncio.sleep(0.02)
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.6)
    check(ok, 'a Stop reply that follows the finished one is the acknowledgment', seen)
    await page
    # Half a reply that is never finished: after a pause the stream is read afresh.
    dev = FakeDevice(lambda fr_: STOP_OK if fr_ == hw.STOP else b'')
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    dev.say(half_and_rest(7)[0])
    await asyncio.sleep(0.02)
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.6)
    check(ok and bridge.resynced, 'half a reply that is never finished does not swallow the Stop reply, and the bridge remembers that it read afresh', seen)

    # ── what is and is not an acknowledgment ──
    dev = FakeDevice(lambda f_: bytes([0x05, 0x00, 0x95, 0x00, 0x30, 0x07]))
    bridge = hw.Bridge(dev, FakeTrace())
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=2, wait=0.15)
    check(not ok, 'a reply to another command that holds 00 30 does not acknowledge Stop', seen)
    check(dev.writes == [hw.STOP, hw.STOP], 'Stop without an acknowledgment is sent again', dev.writes)
    dev = FakeDevice(lambda f_: bytes([0x03, 0x0a, 0x30, 0x41]))
    bridge = hw.Bridge(dev, FakeTrace())
    ok, _, _ = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.15)
    check(not ok, 'a refused Stop (status not 0) is not an acknowledgment')
    dev = FakeDevice(None)
    bridge = hw.Bridge(dev, FakeTrace())
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.15)
    check(not ok and seen == 'no reply', 'no reply is not an acknowledgment', seen)
    rec = bytes([2, 0, 0, 0, 0x90, 1, 0, 0]) + bytes(8)
    dev = FakeDevice(lambda f_: bytes([2 + len(rec), 0, 0x1E]) + rec)
    bridge = hw.Bridge(dev, FakeTrace())
    ok, payload, _ = await bridge.direct(hw.GET_MODE, 'mode', tries=1, wait=0.15)
    check(ok and payload == rec, 'a read by the script gives the reply\'s payload', payload.hex(' '))

    # ── old replies at the end of a pass ──
    # An old mode record ("no display is running", the answer to a request that was given
    # up) comes in front of the real one ("a display runs"), and Stop does not stop the
    # display. The old record has the number of its own request: it is dropped, and what
    # the end says is what the controller answered to the script's read.
    class TwoModes(Arena):
        stale = None  # how many mode reads get the old record in front (None: every one)
        dev = None

        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0x1E and (self.stale is None or self.stale > 0):
                if self.stale is not None:
                    self.stale -= 1
                self.dev.say(Arena(running=False)(hw.GET_MODE), no=other_no(self.dev.numbers[-1]))  # goes out first
            return back
    hwb, hwg = sys.modules['g6_bench_hw_bridge'], sys.modules['g6_bench_hw_guard']
    FL0 = {'mode_before': 0, 'mode_touched': False, 'roles': {}, 'd34': None}
    for stale in (None, 1):
        arena = TwoModes(stop_works=False)
        arena.stale = stale
        arena.dev = dev = FakeDevice(arena)
        g = armed()
        bridge = hw.Bridge(dev, FakeTrace(), g)
        rep = quiet_report()
        left = await hw.own_stop(bridge, g, dict(FL0), rep)
        rows = report_rows(rep)
        check(arena.running and left['stopped'] is False and left['stops'] == 3 and not left.get('doubt') and bridge.stale == (3 if stale is None else 1)
              and bridge.order_lost is None and rep.count('fail') >= 1 and any('A DISPLAY RUNS' in t for _, t in rows),
              'a display that still runs, with an old "stopped" record in front of the real one at %s: the old record is dropped (another request number), '
              'and the end says after three Stops that a display runs' % ('every read' if stale is None else 'the first read'), (left['stopped'], left['stops'], bridge.stale, rows))
    arena = TwoModes()  # Stop works; the old record came once
    arena.stale = 1
    arena.dev = dev = FakeDevice(arena)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(FL0), rep)
    check(not arena.running and left['stopped'] is True and rep.count('fail') == 0 and dev.writes == [hw.STOP, hw.GET_MODE] and bridge.stale == 1,
          'and with a Stop that works: the old record is dropped, the one read says "stopped", and no second read is needed', (left['stopped'], dev.writes, report_rows(rep)))

    # The first mode read gets no reply; its "stopped" answer comes late, in front of the
    # real "running" answer to the second try.
    class LateModes(Arena):
        n = 0
        dev = None

        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0x1E:
                self.n += 1
                if self.n == 1:
                    return None
                if self.n == 2:
                    self.dev.say(Arena(running=False)(hw.GET_MODE), no=self.dev.numbers[-2])  # the late answer to the first try
            return back
    arena = LateModes(stop_works=False)
    arena.dev = dev = FakeDevice(arena)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(FL0), rep)
    rows = report_rows(rep)
    check(arena.running and left['stopped'] is False and bridge.stale == 1 and rep.count('fail') >= 1,
          'a mode read without a reply, then its late "stopped" answer in front of the real "running" one for the retry: the end does NOT say that no display is running',
          (left['stopped'], bridge.stale, rows))

    # The PAGE read the mode record early in the pass, and the answer said "stopped". At the
    # end a display runs, Stop does not end it, and the controller sends that old answer
    # once more, with its old number, in front of the real one. `gap` requests lie between
    # the page's read and the end's read: 1 and 60 (the old number is one of the last
    # answered ones: a second reply, replies are out of step) and 100 (the number is no
    # longer known: the reply is dropped). The page's read had one of the numbers 1 to 127
    # and the end's own read has one above, so the old number never is the number of the
    # end's own read.
    class Replayed(Arena):
        dev, old, end = None, None, False

        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0x1E and self.end and not getattr(self, 'once', False):
                self.once = True
                self.dev.say(Arena(running=False)(hw.GET_MODE), no=self.old)
            return back
    for gap in (1, 60, 100):
        arena = Replayed(running=False, stop_works=False)
        arena.dev = dev = FakeDevice(arena)
        g = hw.Guard(3)
        bridge = hw.Bridge(dev, FakeTrace(), g)
        bridge.next_no = 1
        ws = FakeWS()
        page = asyncio.create_task(bridge.handler(ws))
        await asks(ws, dev, hw.GET_MODE, lambda: g.reads)
        arena.old = dev.numbers[-1]
        for _ in range(gap - 2):
            await asks(ws, dev, GET_FW)
        await asyncio.sleep(0.05)
        armed_ok = g.arm() is None
        arena.running, arena.end = True, True
        rep = quiet_report()
        left = await hw.own_stop(bridge, g, dict(FL0), rep)
        rows = report_rows(rep)
        await ws.close()
        await page
        mode_nos = [n for n, w in zip(dev.numbers, dev.writes) if w == hw.GET_MODE]
        check(armed_ok and arena.old == 1 and arena.old not in mode_nos[1:] and arena.running and left['stopped'] is False and rep.count('fail') >= 1
              and any('A DISPLAY RUNS' in t for _, t in rows) and (bridge.lose_count >= 1 if gap <= 60 else bridge.stale >= 1),
              'the page read "stopped" %d requests before the end, a display runs at the end, and the old answer comes once more with its old number in front of the real one: '
              'the end does NOT say that no display is running (%s)' % (gap, 'a second reply: replies are out of step' if gap <= 60 else 'the old reply is dropped'),
              (left['stopped'], bridge.lose_count, bridge.stale, mode_nos[:4], rows))

    # The same at the distances where a sequence of 127 numbers has come round (review of
    # 2026-12-31): with ONE sequence, the end's read of the mode record would have had the
    # number of the page's read of 127 or 254 requests before. Here the controller does not
    # answer the end's read at all and sends the old "stopped" answer, with its old number,
    # in its place. The script's requests have numbers of their own (128 to 255, no number
    # twice with one opcode), so the old answer is the answer to nothing.
    class ReplayedOnly(Arena):
        dev, old, end = None, None, False

        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0x1E and self.end:
                self.dev.say(Arena(running=False)(hw.GET_MODE), no=self.old)
                return None  # no answer of its own
            return back
    for gap in (127, 254):
        arena = ReplayedOnly(running=False, stop_works=False)
        arena.dev = dev = FakeDevice(arena)
        g = hw.Guard(3)
        bridge = hw.Bridge(dev, FakeTrace(), g)
        bridge.next_no = 1
        ws = FakeWS()
        page = asyncio.create_task(bridge.handler(ws))
        await asks(ws, dev, hw.GET_MODE, lambda: g.reads)
        arena.old = dev.numbers[-1]
        for _ in range(gap - 2):
            await asks(ws, dev, GET_FW)
        await asyncio.sleep(0.05)
        one_sequence = (bridge.upcoming_no() % hw.Bridge.ORDINARY_MAX) + 1  # the number the read after the Stop had with one sequence
        armed_ok = g.arm() is None
        arena.running, arena.end = True, True
        rep = quiet_report()
        left = await hw.own_stop(bridge, g, dict(FL0), rep)
        rows = report_rows(rep)
        await ws.close()
        await page
        end_nos = [n for n, w in zip(dev.numbers, dev.writes) if w in (hw.GET_MODE, hw.STOP)][1:]
        check(armed_ok and arena.old == 1 and one_sequence == 1 and min(end_nos, default=0) > hw.Bridge.ORDINARY_MAX and arena.running and left['stopped'] is not True
              and rep.count('fail') >= 1 and bridge.stale >= 1,
              'the page read "stopped" %d requests before the end (with one sequence of 127 numbers the end\'s read had that number again), a display runs, and the controller '
              'answers the end\'s read with that old answer only: the Stop and the read of the script have numbers above 127, the old answer is dropped, and the end does NOT '
              'say that no display is running' % gap, (left['stopped'], one_sequence, end_nos[:4], bridge.stale, rows))

    if fr is not None:
        # The acknowledgment of a trial comes a second time, in place of the answer to the
        # NEXT trial request, after a Stop and 126 more requests (review of 2026-12-31:
        # with one sequence of 127 numbers the second trial had the first one's number,
        # the old acknowledgment made a trial that the controller does not have, and a
        # frame position went through). A trial has a number of its own.
        TRIAL, POS = bytes.fromhex(fr['trialHold']), bytes([0x03, 0x70, 0x03, 0x00])
        dev, g, bridge, ws, page = await paged(lambda r: frame(0, r[1]))
        bridge.next_no = 1
        await asks(ws, dev, TRIAL, lambda: g.reads + g.writes + (g.trial == 'live'))
        live1 = await until(lambda: g.trial == 'live')
        old = dev.numbers[-1]
        await asks(ws, dev, hw.STOP, lambda: g.stop_ok)
        for _ in range(125):
            await asks(ws, dev, GET_FW)
        dev.answer = lambda r: b'' if r[1] == 0x08 else frame(0, r[1])  # the controller does not answer the second trial
        n_w = len(dev.writes)
        await ws.q.put(TRIAL)
        await until(lambda: len(dev.writes) > n_w)
        new = dev.numbers[-1]
        dev.say(frame(0, 0x08), no=old)  # the first trial's acknowledgment, once more
        lost = await until(lambda: bridge.order_lost is not None, 1.0)
        n_w = len(dev.writes)
        await ws.q.put(POS)
        told = await until(bridge.violation.is_set, 1.0)
        check(live1 and len(dev.writes) > 127 and old > hw.Bridge.ORDINARY_MAX and new > hw.Bridge.ORDINARY_MAX and new != old and lost and g.trial != 'live' and told
              and POS not in dev.writes[n_w:] and 'already answered' in (bridge.order_lost or ''),
              'a trial, Stop, 125 requests, a second trial that gets no answer, and the first trial\'s acknowledgment once more: the trials have numbers of their own, the old '
              'acknowledgment is a second reply (replies are out of step), no trial is live, and the frame position is held back',
              (old, new, g.trial, bridge.order_lost, dev.writes[n_w:]))
        await ws.close()
        await page

    # Stop has a number of its own each time. Of its 128 numbers in a pass the last 32 are
    # the script's: the Stop at the end, and with it what the end reads and puts back. A
    # Stop of the page beyond its 96 still goes out (Stop is never held back), with a number
    # of the page's sequence. The guard does not count its acknowledgment, the pass ends
    # (`violation`), and replies stay in step: the script's own Stop then has a number no
    # Stop has had, and is acknowledged. (Before, the 129th Stop put replies out of step and
    # the end could neither confirm its Stop nor put anything back: review of 2026-12-31.)
    page_stops = hw.Bridge.OWN_NUMBERS - hw.Bridge.STOP_RESERVE
    dev, g, bridge, ws, page = await paged(lambda r: frame(0, r[1]))
    for _ in range(page_stops):
        await asks(ws, dev, hw.STOP, lambda: g.stop_ok)
    stop_nos = [n for n, w in zip(dev.numbers, dev.writes) if w == hw.STOP]
    before = (bridge.order_lost, bridge.violation.is_set(), g.stop_ok)
    await asks(ws, dev, hw.STOP)
    await until(lambda: not bridge.asked, 1.0)
    await asyncio.sleep(0.02)
    check(len(set(stop_nos)) == page_stops == 96 and min(stop_nos) > hw.Bridge.ORDINARY_MAX and before == (None, False, page_stops)
          and dev.writes[-1] == hw.STOP and dev.numbers[-1] <= hw.Bridge.ORDINARY_MAX and g.stop_ok == page_stops
          and bridge.violation.is_set() and 'kept for the script' in (bridge.stops_spent or '') and bridge.order_lost is None,
          '96 Stops of the page have 96 different numbers above 127; the 97th is still written, with a number of the page\'s sequence: the guard does not count its '
          'acknowledgment, the pass ends, and replies stay in step',
          (len(set(stop_nos)), before, dev.numbers[-1], g.stop_ok, bridge.stops_spent, bridge.order_lost))
    # The same Stop with an All-on behind it in ONE message, and another request after
    # it: the Stop is written, nothing else of the page is (review of 2027-01-01: the
    # All-on went out too, before the end of the pass took the port).
    dev2, g2, bridge2, ws2, page2 = await paged(lambda r: frame(0, r[1]))
    for _ in range(page_stops):
        await asks(ws2, dev2, hw.STOP, lambda: g2.stop_ok)
    n_w, all_on = len(dev2.writes), bytes([0x02, 0xFF, 0x03])
    await ws2.q.put(hw.STOP + all_on)
    await until(bridge2.violation.is_set)
    await ws2.q.put(all_on)
    await asyncio.sleep(0.1)
    check(dev2.writes[n_w:] == [hw.STOP] and bridge2.blocked and bridge2.dropped >= 2 and bridge2.order_lost is None,
          'the Stop that uses up the page\'s numbers, with an All-on behind it in the same message and one after it: the Stop is written, neither All-on is',
          ([w.hex(' ') for w in dev2.writes[n_w:]], bridge2.blocked, bridge2.dropped))
    await ws2.close()
    await page2
    # ── an ordinary number is not given again while its request is open ──
    # A controller that answers nothing: 127 status reads of the page, each with the next
    # number of 1 to 127. The 128th would get the number of the first, which is still
    # open, and a reply with it would be passed on as the answer to the first (no reply
    # sent twice or out of order is needed for that: review of 2027-01-01). It is not
    # written, replies count as out of step, and the pass ends. Stop still goes out.
    GET_POWER = bytes([0x01, 0x95])
    dev3, g3, bridge3, ws3, page3 = await paged(lambda r: b'')
    for _ in range(hw.Bridge.ORDINARY_MAX):
        await asks(ws3, dev3, GET_POWER)
    n_w, before3 = len(dev3.writes), (bridge3.order_lost, bridge3.violation.is_set(), len(set(dev3.numbers)))
    await ws3.q.put(GET_POWER)
    told = await until(bridge3.violation.is_set)
    await asyncio.sleep(0.05)
    check(g3.reads == hw.Bridge.ORDINARY_MAX and g3.held == 1 and len(g3.refused) == 1 and 'no request number is free' in g3.refused[0][0],
          'the report counts it right: 127 reads on the wire, and the 128th in the list of what was held back, with the reason',
          (g3.reads, g3.held, g3.refused))
    check(before3 == (None, False, hw.Bridge.ORDINARY_MAX) and told and len(dev3.writes) == n_w and bridge3.blocked
          and 'still open' in (bridge3.order_lost or ''),
          '127 ordinary requests without a reply: the 128th, whose number would be the one of the first, is not written; replies count as out of step and the pass ends',
          (before3, told, len(dev3.writes) - n_w, bridge3.order_lost))
    await bridge3.take()
    await bridge3.direct_stop()
    check(dev3.writes[-1] == hw.STOP and dev3.numbers[-1] > hw.Bridge.ORDINARY_MAX, 'the script\'s Stop is written after that, with a number of its own', dev3.numbers[-1])
    await ws3.close()
    await page3
    await bridge.take()
    n_w = len(dev.writes)
    ok, _, seen = await bridge.direct_stop()
    check(ok and dev.writes[n_w:] == [hw.STOP] and dev.numbers[-1] > hw.Bridge.ORDINARY_MAX and dev.numbers[-1] not in stop_nos and bridge.order_lost is None,
          'the script\'s own Stop after that has a number no Stop has had in this pass, and is acknowledged', (ok, seen, dev.numbers[-1]))
    bridge.own_used[0x30] = hw.Bridge.OWN_NUMBERS  # the script's share used up too
    await bridge.direct_stop()
    check(dev.writes[-1] == hw.STOP and dev.numbers[-1] <= hw.Bridge.ORDINARY_MAX and 'none is left' in (bridge.order_lost or ''),
          'with every number of Stop used, a Stop of the script is still written, with a number of the page\'s sequence, and replies count as out of step',
          (dev.numbers[-1], bridge.order_lost))
    await ws.close()
    await page

    # A frame position of the page has a number of its own too: a refused one ends the trial,
    # and an old acknowledgment in its place would keep it live. With none left it is not written.
    bridge = hw.Bridge(FakeDevice(lambda r: frame(0, r[1])), FakeTrace(), armed())
    pos_nos, held = [], None
    for _ in range(3):
        async with bridge.lock:
            pos_nos.append((await bridge._write(bytes([0x03, 0x70, 0x01, 0x00]))).req_no)
    bridge.own_used[0x70] = hw.Bridge.OWN_NUMBERS
    try:
        async with bridge.lock:
            await bridge._write(bytes([0x03, 0x70, 0x02, 0x00]))
    except hw.HeldBack as e:
        held = str(e)
    check(len(set(pos_nos)) == 3 and min(pos_nos) > hw.Bridge.ORDINARY_MAX and held is not None and 'none is left' in held and len(bridge.dev.writes) == 3,
          'a frame position has a request number of its own each time; with none left it is not written', (pos_nos, held))

    # The read the pass is armed on. A mode record whose request had a number of the page's
    # sequence does not arm a pass that asks for proof; the next read after `protect` has a
    # number of its own, and its record arms. The read after that is an ordinary one again.
    def says_stopped(r):
        return frame(0, r[1], mode_record()) if r[1] == 0x1E else frame(0, r[1])
    dev, g = FakeDevice(says_stopped), hw.Guard(3)
    bridge, ws = hw.Bridge(dev, FakeTrace(), g), FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    n0, p0 = g.mode_n, g.mode_proof_n
    await asks(ws, dev, hw.GET_MODE, lambda: g.mode_n)
    plain = (dev.numbers[-1], g.mode_proof_n - p0, g.arm(since=n0, proof_since=p0))
    bridge.protect(0x1E)
    await asks(ws, dev, hw.GET_MODE, lambda: g.mode_n)
    own_no, why = dev.numbers[-1], g.arm(since=n0, proof_since=p0)
    await asks(ws, dev, hw.GET_MODE, lambda: g.mode_n)
    check(plain[0] <= hw.Bridge.ORDINARY_MAX and plain[1] == 0 and 'number of its own' in (plain[2] or '') and own_no > hw.Bridge.ORDINARY_MAX
          and why is None and g.armed and dev.numbers[-1] <= hw.Bridge.ORDINARY_MAX,
          'a mode record read with a number of the page\'s sequence does not arm the pass; the read after protect() has a number of its own and arms it; the next read is ordinary again',
          (plain, own_no, why, dev.numbers[-1]))
    await ws.close()
    await page
    # The counterexample of the review: a display runs, the real answer to the arming read
    # does not come, and the controller sends an old "stopped" record once more, with the
    # number of the read that got it. The arming read has a number of its own, so the copy
    # is not its answer, and the pass is not armed.
    seen_1e = []

    def old_copy(r):
        if r[1] != 0x1E:
            return frame(0, r[1])
        seen_1e.append(dev.numbers[-1])
        if len(seen_1e) == 1:
            return frame(0, 0x1E, mode_record(running=False))
        dev.say(frame(0, 0x1E, mode_record(running=False)), no=seen_1e[0])
        return b''
    dev, g = FakeDevice(old_copy), hw.Guard(3)
    bridge, ws = hw.Bridge(dev, FakeTrace(), g), FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await asks(ws, dev, hw.GET_MODE, lambda: g.mode_n)
    n0, p0 = g.mode_n, g.mode_proof_n
    bridge.protect(0x1E)
    await asks(ws, dev, hw.GET_MODE)
    await asyncio.sleep(0.1)
    why = g.arm(since=n0, proof_since=p0)
    check(seen_1e[0] <= hw.Bridge.ORDINARY_MAX < seen_1e[1] and why is not None and not g.armed and g.mode_proof_n == p0,
          'an old "stopped" record sent once more in place of the answer to the arming read is not that read\'s answer: the pass is not armed', (seen_1e, why, bridge.order_lost))
    await ws.close()
    await page

    bridge = hw.Bridge(FakeDevice(lambda r: frame(0, r[1])), FakeTrace(), armed())
    bridge.own_used[0x08] = hw.Bridge.OWN_NUMBERS
    held = None
    try:
        async with bridge.lock:
            await bridge._write(bytes([0x02, 0x08, 0x00]))
    except hw.HeldBack as e:
        held = str(e)
    check(held is not None and 'none is left' in held and bridge.dev.writes == [], 'a trial with no number of its own left is not written', held)

    # The mode record says "no display is running", and replies go out of step right after
    # it was read (a write that failed, here said by hand 85 ms after the read): the reading
    # is not taken, it is made again.
    class LostAfter(Arena):
        bridge = None

        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0x1E and not getattr(self, 'once', False):
                self.once = True
                asyncio.get_running_loop().call_later(0.085, self.bridge._lose_order, 'a write to the device failed (test)')
                return Arena(running=False)(fr_)  # the first reading says "no display is running"
            return back
    arena = LostAfter(stop_works=False)
    dev = FakeDevice(arena)
    g = armed()
    arena.bridge = bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(FL0), rep)
    rows = report_rows(rep)
    check(arena.running and left['stopped'] is False and left.get('doubt') and rep.count('fail') >= 1 and any('A DISPLAY RUNS' in t for _, t in rows),
          'a mode record that says "stopped" where a display runs, and replies go out of step 85 ms after it was read: the end reads the record once more, sends Stop again, and does NOT say that no display is running',
          (left['stopped'], left.get('doubt'), rows))
    arena = LostAfter()  # Stop works
    dev = FakeDevice(arena)
    g = armed()
    arena.bridge = bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(FL0), rep)
    check(not arena.running and left['stopped'] is True and left.get('doubt') and rep.count('fail') == 0 and dev.writes.count(hw.GET_MODE) == 2
          and any(k == 'note' and 'read once more' in m for k, m in report_rows(rep)),
          'the same with a Stop that works: the record is read once more, says "stopped", and the report says that it was read twice', (left['stopped'], dev.writes, report_rows(rep)))
    arena = Arena()
    dev = FakeDevice(arena)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(FL0), rep)
    check(left['stopped'] is True and not left.get('doubt') and dev.writes == [hw.STOP, hw.GET_MODE] and rep.count('fail') == 0,
          'an end with replies in step reads the record once: Stop and one mode read', dev.writes)

    # The pause of a fresh start counts from the moment replies went out of step, not from the last byte.
    dev = FakeDevice(lambda r: b'')
    bridge = hw.Bridge(dev, FakeTrace())
    bridge.last_rx = time.monotonic() - 5.0  # the controller was silent for a while
    bridge._lose_order('a write to the device failed (test)')
    t0 = time.monotonic()
    await bridge._boundary()
    dt = time.monotonic() - t0
    check(0.95 <= dt < 2.0 and not bridge.unsynced, 'after a long silence and a loss of order, the fresh start still waits its second (an old reply may be on its way)', round(dt, 2))
    dev = FakeDevice(lambda r: b'')
    bridge = hw.Bridge(dev, FakeTrace())
    bridge.last_rx = time.monotonic() - 5.0
    bridge._lose_order('a write to the device failed (test)')
    dev.say(frame(0, 0x1E, mode_record(running=False)), after=0.6)  # an old reply, 0.6 s after the loss
    t0 = time.monotonic()
    await bridge._boundary()
    dt = time.monotonic() - t0
    check(dt >= 1.55 and not bridge.unsynced and not bridge.asked and not bridge.rx.partial,
          'an old reply that comes 0.6 s after the loss is over before the fresh start ends: a second of silence follows it', round(dt, 2))
    dev = FakeDevice(lambda r: b'')
    bridge = hw.Bridge(dev, FakeTrace())
    bridge.last_rx = time.monotonic() - 5.0
    bridge.asked.append(hwb.Asked(0xAD, 9))  # a request of the page that is still open
    t0 = time.monotonic()
    await bridge._boundary()
    dt = time.monotonic() - t0
    check(dt >= 1.4 and not bridge.asked and bridge.resynced and bridge.order_lost,
          'a request of the page that is still open when the script asks is waited for (1.5 s), then replies are read afresh: its answer cannot stand for the script\'s', round(dt, 2))

    # With a part of an output request out, everything is asked again, not only the pass of the bridge's read.
    class PartDev(FakeDevice):
        rechecks = True
        mid = None

        async def write(self, data, timeout=3.0, recheck=None, sent=None, abandon=None):
            why = recheck() if recheck else None
            if why:
                raise hw.HeldBack(why)
            self.got = bytes(data[:1])
            if self.mid:
                self.mid()
            why = abandon() if abandon else None
            if why:
                raise TimeoutError('with 1 of %d bytes of a request out: %s' % (len(data), why))
            self.got = bytes(data)
            self.took(data)
            if sent:
                sent()
    AC_O1 = bytes([0x03, 0xAC, 0x01, 0x02])
    for label, late in (('the caller\'s permission ends (the page\'s time limit, its connection, the grant)', True), ('nothing changes', False)):
        dev = PartDev()
        g = armed(dio=[1])
        bridge = hw.Bridge(dev, FakeTrace(), g)
        bridge.passed = (bytes(AC_O1), bridge.rx_bytes)
        state = {}
        if late:
            dev.mid = lambda: state.update(why=bridge.HELD + 'the page no longer waits for it')
        err = None
        try:
            await bridge._write(AC_O1, recheck=lambda: state.get('why'))
        except Exception as e:  # noqa: BLE001
            err = e
        if late:
            check(isinstance(err, TimeoutError) and dev.got == bytes([wire.MARKER]) and AC_O1 not in dev.writes and not bridge.asked and bridge.order_lost,
                  'an output request with one byte out when ' + label + ': the rest is not sent', (repr(err), dev.got.hex(' ')))
        else:
            check(err is None and dev.writes == [AC_O1] and len(bridge.asked) == 1 and bridge.out_last is not None,
                  'and when ' + label + ' it is written whole', (repr(err), dev.writes))

    # A trial counts for a frame position only when it was written and acknowledged.
    timed = bytearray(bytes.fromhex(fr['trial'][3]))
    timed[11], timed[12] = 20, 0  # it ends by itself
    timed, hold, pos = bytes(timed), bytes.fromhex(fr['trialHold']), bytes.fromhex(fr['framePos'])

    def trial_dev(req):
        if req[1] == 0x08:
            return b''  # acknowledged by hand, later
        return frame(0, req[1], mode_record(running=False) if req[1] == 0x1E else b'')
    dev, g, bridge, ws, page = await paged(trial_dev)
    await asks(ws, dev, timed)  # written, not yet acknowledged
    async with bridge.lock:
        await ws.q.put(hold)    # a held trial waits for the device ...
        await asyncio.sleep(0.05)
        await ws.close()        # ... and the page closes its port
        await until(lambda: bridge.page_gone)
    await page
    dev.say(frame(0, 0x08))     # the acknowledgment of the FIRST trial
    await asyncio.sleep(0.05)
    check(hold not in dev.writes and bridge.gone_dropped == 1 and g.trial != 'live' and g.judge(pos)[0] is not None,
          'a held trial that was dropped (the page closed its port) is no trial: the acknowledgment of the trial before it does not let a frame position through', (dev.writes, g.trial))
    g = armed()
    why, tag = g.judge(hold)
    g.sent(tag)
    g.reply(0, 0x08, b'')
    live = g.trial == 'live' and g.judge(pos)[0] is None
    g = armed()
    for t in (hold, hold):
        why, tag = g.judge(t)
        g.sent(tag)
    g.reply(0, 0x08, b'')
    first = g.trial
    g.reply(0, 0x08, b'')
    check(live and first == 'none' and g.trial == 'live', 'a held trial that was written and acknowledged is one; with two written, only the acknowledgment of the second counts', (live, first, g.trial))
    g = armed()
    why, tag = g.judge(hold)
    g.sent(tag)
    why2, tag2 = g.judge(timed)
    g.sent(tag2)
    g.reply(0, 0x08, b'')
    g.reply(0, 0x08, b'')
    g2 = armed()
    why, tag = g2.judge(hold)
    g2.sent(tag)
    g2.unsent(tag)
    g2.not_written(hold)
    g2.reply(0, 0x08, b'')
    check(g.trial == 'none' and g2.trial == 'none', 'a trial that ends by itself after a held one, and a held one the device took no byte of: no frame position after either', (g.trial, g2.trial))
    # What `unsent` takes back (review of 2027-01-01): a display that was not written is
    # not in the counts of what was shown, and a refusal is in the list once.
    g = armed()
    why, tag = g.judge(hold)
    g.sent(tag)
    shown1, bright1 = dict(g.shown), g.brightest
    why2, tag2 = g.judge(hold)
    g.sent(tag2)
    g.unsent(tag2)
    check(why is None and why2 is None and g.shown == shown1 and g.brightest == bright1 and g.shown['pattern'] == 1,
          'a trial the device took no byte of is not counted as shown', (g.shown, g.brightest))
    g = armed()
    why, tag = g.judge(hold)
    g.sent(tag)
    g.unsent(tag)
    check(g.shown['pattern'] == 0 and g.brightest is None and g.writes == 0, 'and when it was the only display, nothing was shown and there is no brightest range', (g.shown, g.brightest))
    g = armed()
    g.RAW = (0x84,)
    g.sent(('read', 0x84))
    g.sent(('read', 0x1E))
    g.unsent(('read', 0x1E))
    raw_kept = g.raw
    g.unsent(('read', 0x84))
    check(raw_kept is True and g.raw is False and g.reads == 0, 'a read that is taken back leaves "a raw stream was asked for" as it was before that read', (raw_kept, g.raw, g.reads))
    g = armed()
    g.held_back('a reason', hold)
    g.held_back('a reason', hold)
    g.held_back('another reason', hold)
    check(g.held == 2 and len(g.refused) == 2, 'a request that is reported as held back twice with one reason is counted once', (g.held, g.refused))

    # The firmware record must have fields a build can have.
    real = bytes.fromhex('02040afc') + b'4e666984' + b'2026-12-30' + b'claude/fw-modes-range-54'
    check(hwg.fw_record_known(real) and hwg.fw_record_known(FW_NO_D34) and not hwg.fw_record_known(bytes([2]) + bytes(45))
          and not hwg.fw_record_known(bytes([2, 0, 10, 0]) + FW_TAIL) and not hwg.fw_record_known(bytes([2, 2, 10, 0]) + b'unknown\x00' + FW_TAIL[8:])
          and not hwg.fw_record_known(bytes([2, 2, 10, 0]) + FW_TAIL[:8] + b'unknown\x00\x00\x00' + FW_TAIL[18:]) and not hwg.fw_record_known(FW_NO_D34[:22] + bytes(24)),
          'the firmware record of the bench controller is known; a record of zeros, with no rows, with no sha, no date or no branch is not')
    gz = armed(dio=[1])
    zeros = bytes([2]) + bytes(45)
    gz.reply(0, 0xCB, zeros)
    gz.reply(0, 0xCB, zeros)
    side, read, why = gz.output_read(AC_O1)
    check(gz.fw_first is None and gz.fw_dio34 is None and read is None and bool(why) and gz.output_ok(GET_FW, 0, zeros) is not None,
          'two equal records of version 2 and zeros say nothing about Digital IO 3 / 4: Digital IO 1 does not become an output on them', (read, why))

    # (the seventh review) What ends a trial ends it in the order of the wire.
    def acks(req):
        return frame(0, req[1], mode_record(running=False) if req[1] == 0x1E else b'')
    for end_name, ender in (('Stop', hw.STOP), ('all on at range 3', bytes.fromhex(fr['allOn'][3]))):
        dev, g, bridge, ws, page = await paged(acks)
        await ws.q.put(hold + ender)  # one message: a held trial, and what ends it
        await until(lambda: ender in dev.writes)
        await asyncio.sleep(0.05)
        n_w = len(dev.writes)
        await ws.q.put(pos)
        await until(lambda: bridge.violation.is_set(), 1.0)
        check(dev.writes[:2] == [hold, ender] and g.trial != 'live' and len(dev.writes) == n_w and bridge.violation.is_set(),
              'a held trial and %s after it in one message: no trial stands, and the frame position after them is not forwarded' % end_name, (dev.writes, g.trial))
        await ws.close()
        await page
    dev, g, bridge, ws, page = await paged(acks)
    await ws.q.put(hw.STOP + hold)  # the other order: the trial is the later one
    await until(lambda: g.trial == 'live', 1.0)
    await ws.q.put(pos)
    wrote = await until(lambda: pos in dev.writes, 1.0)
    check(wrote and not bridge.violation.is_set(), 'Stop and a held trial after it in one message: the trial stands, and a frame position is forwarded', (dev.writes, g.trial))
    await ws.close()
    await page
    # A frame position is refused, and the refusal comes damaged (a wrong check sum). The
    # refusal ends the trial on the controller (the next frame would be shown at the range
    # stored in the file), and the pass has not read it: no frame position after it.
    def spoiled(req):
        if req[1] == 0x70:
            return wrong_sum(1, 0x70, b'', dev.numbers[-1])
        return acks(req)
    dev, g, bridge, ws, page = await paged(spoiled)
    await ws.q.put(hold)
    live = await until(lambda: g.trial == 'live', 1.0)
    await ws.q.put(pos)
    await until(lambda: bridge.order_lost is not None, 1.0)
    n_w = len(dev.writes)
    await ws.q.put(pos)
    told = await until(bridge.violation.is_set, 1.0)
    check(live and told and dev.writes[n_w:] == [] and g.trial != 'live' and 'no frame' in (bridge.order_lost or '') and bridge.rx.bad_sums == 1,
          'a refusal of a frame position that comes with a wrong check sum: what the controller said is not known, the trial no longer stands, and the next frame position is held back',
          (live, told, dev.writes[n_w:], g.trial, bridge.order_lost))
    await ws.close()
    await page
    # The same, and no reply to the frame position comes at all: the page gives it up and
    # asks the next one. An earlier request without a reply may have been refused.
    dev, g, bridge, ws, page = await paged(lambda req: b'' if req[1] == 0x70 else acks(req))
    await ws.q.put(hold)
    live = await until(lambda: g.trial == 'live', 1.0)
    await ws.q.put(pos)
    await until(lambda: pos in dev.writes, 1.0)
    n_w = len(dev.writes)
    await ws.q.put(pos)
    told = await until(bridge.violation.is_set, 1.0)
    check(live and told and dev.writes[n_w:] == [] and 'has no reply' in (g.closed or ''),
          'a frame position that got no reply, and the next one: it is held back (whether the controller refused the first one, which ends the trial, is not known)',
          (live, told, dev.writes[n_w:], g.closed))
    await ws.close()
    await page
    # Bytes of the controller that are no frame at all end the grants of the pass too.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    dev.say(Raw(b'\x00\x30\x00'))
    await until(lambda: bridge.order_lost is not None, 1.0)
    n_w = len(dev.writes)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set, 1.0)
    check(ok and told and not g.may_drive and g.framing_lost and dev.writes[n_w:] == [] and bridge.noise == 3,
          'three bytes of the controller that are no frame: the grant for Digital IO 1 ends, and the output request is held back', (bridge.order_lost, dev.writes[n_w:]))
    await ws.close()
    await page

    # An acknowledgment that comes before the device has taken the trial request is not its
    # answer, even with the request number the trial has (the worst case: an old reply
    # with that number). A request is open only once the device has taken it whole.
    dev = Slow(lambda req: b'' if req[1] == 0x08 else acks(req))
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    dev.hold, dev.wait = [hold], 0.15
    waiting = []
    dev.on_hold = waiting.append
    await ws.q.put(hold)
    await until(lambda: waiting)
    dev.say(frame(0, 0x08), no=bridge.upcoming_no(0x08))  # the device has not taken a byte of the trial (a trial has a number of its own)
    await asyncio.sleep(0.4)
    check(hold in dev.writes and g.trial != 'live' and bridge.stale == 1 and bridge.order_lost is None and g.judge(pos)[0] is not None,
          'an acknowledgment of a trial that comes before the device has taken the trial request, with the number of that request, makes no trial: it is dropped, and no frame position goes through',
          (g.trial, bridge.stale, dev.writes))
    await ws.close()
    await page

    # An old "inputs" reply comes to the bridge's read of the other side, and the real answer
    # ("outputs") 85 ms later. On a wire without request numbers the old one was taken as the
    # answer and the role was written (the limit of the rule then). Now the old reply is not
    # the answer, and the role is not written.
    class StaleD34(Arena):
        stale_on = False

        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0xAF and self.stale_on:
                self.dev.say(frame(0, 0xAF, D34_INPUTS), no=other_no(self.dev.numbers[-1]))  # an old one, at once: inputs
                self.dev.say(back, after=0.085, no=self.dev.numbers[-1])                      # the real answer: outputs
                return b''
            return back
    arena = StaleD34(running=False)
    arena.fw = FW_D34
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    arena.dev = dev
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    arena.outputs, arena.stale_on = True, True
    await ws.q.put(AC_O1)
    told = await until(bridge.violation.is_set, 1.5)
    check(ok and told and AC_O1 not in dev.writes and dev.writes[-1] == GET_D34 and arena.roles.get(1) != 2 and bridge.stale == 1 and not bridge.out_doubt.is_set(),
          'an old "inputs" reply to the bridge\'s read and the real "outputs" one 85 ms later: the old one is not the answer (another request number), and the role is not written',
          (ok, told, g.closed, dev.writes[-3:]))
    await ws.close()
    await page
    # The same, and the real answer never comes: the old "inputs" does not stand in for it.
    arena = StaleD34(running=False)
    arena.fw = FW_D34
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    arena.dev = dev
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    arena.outputs = True
    dev.answer = lambda req: (dev.say(frame(0, 0xAF, D34_INPUTS), no=other_no(dev.numbers[-1])), b'')[1] if req == GET_D34 else arena(req)
    await ws.q.put(AC_O1)
    told = await until(bridge.violation.is_set, 1.5)
    check(ok and told and AC_O1 not in dev.writes and arena.roles.get(1) != 2 and 'no reply' in (g.closed or ''),
          'an old "inputs" reply alone, and no answer to the bridge\'s read: the read has no reply, and the role is not written', (g.closed, dev.writes[-3:]))
    await ws.close()
    await page
    # Replies go out of step right after an output request was written: the pass ends.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    await ws.q.put(AC_O1)
    wrote = await until(lambda: arena.roles.get(1) == 2)
    dev.answer = lambda req: b'' if req == bytes([0x01, 0x95]) else arena(req)
    await ws.q.put(bytes([0x01, 0x95]) + GET_D34)  # the first gets no reply, the second does: out of step
    ended = await until(lambda: bridge.out_doubt.is_set(), 1.5)
    n_w = len(dev.writes)
    await ws.q.put(bytes([0x03, 0xAA, 0x01, 0x01]))
    await asyncio.sleep(0.2)
    check(ok and wrote and ended and bridge.blocked and bridge.out_doubt_why and len(dev.writes) == n_w,
          'replies go out of step within %.0f s after an output role was written: the pass is ended at once, and nothing more of the page is written' % hw.Bridge.OUT_DOUBT,
          (ok, wrote, ended, bridge.out_doubt_why, dev.writes[-3:]))
    await ws.close()
    await page

    # One request is open at a time: after a try without a reply, the next command's answer is told as its answer.
    dev = Planned([[], [(0.0, frame(0, 0x30))], [(0.0, frame(0, 0x1E, mode_record()))]])
    bridge = hw.Bridge(dev, FakeTrace())
    got, _, _ = await bridge.direct(hw.STOP, 'the script sends Stop', tries=3, wait=0.1)
    ok, rec, seen = await bridge.direct(hw.GET_MODE, 'the script reads the mode record', tries=1, wait=0.3)
    check(got and ok and rec == mode_record() and not bridge.asked and not bridge.unsynced,
          'after a Stop that was acknowledged on its second try, the read that follows gets its own reply (no request of the first try is still open)', (got, ok, seen, len(bridge.asked)))
    # ... and the late answer to the first try is not taken for the answer to the second.
    dev = Planned([[(0.25, frame(0, 0x1E, mode_record(running=False)))], [(0.0, frame(0, 0x1E, mode_record(running=True)))]])
    bridge = hw.Bridge(dev, FakeTrace())
    ok, rec, seen = await bridge.direct(hw.GET_MODE, 'the script reads the mode record', tries=2, wait=0.1)
    check(ok and hw.read_mode_record(rec)['running'] and len(dev.writes) == 2,
          'a mode record that answers the first try late ("stopped") is not the answer to the second try ("running")', (ok, rec.hex(' '), seen))

    # A "stopped" mode record that comes before the device has taken the read made for
    # arming, with the number of that read: the pass is not armed on it.
    dev = Slow(scripted({0x1E: [None]}))
    g = hw.Guard(3)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    dev.hold, dev.wait = [hw.GET_MODE], 0.1
    dev.on_hold = lambda f: dev.say(frame(0, 0x1E, mode_record()), no=bridge.upcoming_no())
    n0 = g.mode_n
    await ws.q.put(hw.GET_MODE)
    await until(lambda: bridge.stale == 1)
    await asyncio.sleep(0.2)
    why = g.arm(since=n0)
    ALL_ON_3 = bytes([0x02, 0xFF, 0x03])
    await ws.q.put(ALL_ON_3)
    told = await until(bridge.violation.is_set)
    check(why is not None and not g.armed and g.mode_n == n0 and bridge.stale == 1 and told and ALL_ON_3 not in dev.writes,
          'a "stopped" mode record that comes before the device has taken the mode read (with the number of that read) is dropped: it does not arm the pass, and all on is held back',
          (why, bridge.stale, dev.writes))
    await ws.close()
    await page

    # A controller that keeps sending replies nobody asked for: they are dropped one by one,
    # and the script's Stop is acknowledged by the reply with its own number.
    dev = FakeDevice(controller)
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    going = True

    async def chatter(data):
        while going:
            dev.on_data(data, None)
            await asyncio.sleep(0.3)
    chat = asyncio.create_task(chatter(wire.reply_to_wire(0, 0x9B, b'', 9) + wire.build_frame(0, 0x01, b'tick')))
    await asyncio.sleep(0.05)
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.3)
    going = False
    await chat
    check(ok and bridge.direct_state == 'ok' and dev.writes == [hw.STOP] and bridge.stale >= 1 and bridge.unasked >= 1 and bridge.order_lost is None,
          'a controller that keeps sending replies with other numbers and unasked debug text: they are dropped and counted, replies stay in step, and Stop is acknowledged',
          (ok, bridge.direct_state, bridge.stale, bridge.unasked, seen))
    # A controller that never stops sending bytes that are no frames: the stream cannot be
    # read afresh. Stop is still written, and its reply is not proof.
    dev = FakeDevice(controller)
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    going = True
    chat = asyncio.create_task(chatter(b'\x00\x01'))
    await asyncio.sleep(0.05)
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.3)
    going = False
    await chat
    check(not ok and bridge.direct_state == 'unclear' and dev.writes == [hw.STOP] and bridge.unsynced and bridge.noise >= 2,
          'a controller that does not stop sending bytes that are no frame for 1 s: the script is not in step again after its wait, Stop is written all the same, and its acknowledgment is not taken as proof', (ok, bridge.direct_state, dev.writes, seen))

    # The page's time limit runs from the moment a request came in, also while the bridge still waits for replies to an earlier connection.
    hold = {'roles': True}

    def reconnect_answer(r):
        if r == GET_FW:
            return frame(0, 0xCB, FW_D34)
        if r == GET_D34:
            return frame(0, 0xAF, D34_INPUTS)
        if r == GET_ROLES and hold['roles']:
            return b''
        return frame(0, r[1])
    dev, g, bridge, ws, page = await paged(reconnect_answer, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    await asks(ws, dev, GET_ROLES)  # its reply does not come yet
    await ws.close()
    await page
    ok = g.grant_dio(1) is None
    ws2 = FakeWS()
    await ws2.q.put(AC_OUT1)  # there from the first moment of the new connection
    dev.say(frame(0, 0xAD, ROLES_IN), after=0.7)
    n_w = len(dev.writes)
    page2 = asyncio.create_task(bridge.handler(ws2))
    told = await until(bridge.violation.is_set, 2.5)
    await asyncio.sleep(0.3)
    check(ok and told and dev.writes[n_w:] == [] and 'no longer waits' in (g.closed or ''),
          'an output request that came in while the bridge waited 0.7 s for a reply to the earlier connection is not written: its time ran from the moment it came in', (dev.writes[n_w:], g.closed))
    await ws2.close()
    await page2
    # A request that comes in two parts keeps the time of its first part.
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    n_w = len(dev.writes)
    two = framed(AC_OUT1, 77)  # as the page's link writes it, in two parts
    await ws.q.put(Raw(two[:2]))
    await asyncio.sleep(0.6)
    await ws.q.put(Raw(two[2:]))
    told = await until(bridge.violation.is_set, 2.0)
    await asyncio.sleep(0.2)
    check(ok and told and dev.writes[n_w:] == [] and arena.roles.get(1) != 2 and 'no longer waits' in (g.closed or ''),
          'an output request whose second part comes 0.6 s after its first is not written (the page gave it up 0.5 s after the first)', (dev.writes[n_w:], g.closed))
    await ws.close()
    await page
    # ... and a request in two parts that is whole in time is written.
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    await ws.q.put(Raw(two[:2]))
    await asyncio.sleep(0.05)
    await ws.q.put(Raw(two[2:]))
    wrote = await until(lambda: arena.roles.get(1) == 2, 1.0)
    check(ok and wrote and not bridge.violation.is_set(), 'an output request in two parts 0.05 s apart is written', (dev.writes[-3:], g.closed))
    await ws.close()
    await page

    # The page closes its port while its output request waits: the request is dropped, not written behind its back.
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    dev.hold, dev.wait = [GET_D34], 0.2
    held = []
    dev.on_hold = held.append
    n_w = len(dev.writes)
    await ws.q.put(AC_OUT1)
    await until(lambda: held)
    await ws.close()  # during the bridge's own read of the other side
    await page
    await asyncio.sleep(0.3)
    check(ok and AC_OUT1 not in dev.writes[n_w:] and arena.roles.get(1) != 2 and bridge.dropped == 1 and not bridge.violation.is_set(),
          'the page closes its port during the bridge\'s read of the other side: the output request is dropped, not written, and the pass is not told of a violation', (dev.writes[n_w:], bridge.dropped))
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    dev.hold, dev.wait = [GET_FW], 0.2
    n_w = len(dev.writes)
    await ws.q.put(GET_FW)
    await ws.q.put(bytes([0x02, 0xFF, 0x03]))
    await ws.q.put(AC_OUT1)
    await ws.q.put(hw.GET_MODE)
    await ws.q.put(hw.STOP)
    await asyncio.sleep(0.05)
    await ws.close()  # the device has not yet taken a byte of the first one, and four wait behind it
    await page
    await asyncio.sleep(0.3)
    check(ok and dev.writes[n_w:] == [hw.STOP] and arena.roles.get(1) != 2 and bridge.dropped == 4 and bridge.gone_dropped == 4 and not bridge.violation.is_set(),
          'requests that still waited when the page closed its port are dropped (a read the device had not yet taken, all on, an output role, a read); only the Stop that waited with them is written', (dev.writes[n_w:], bridge.dropped))
    # More requests in one message than the page ever sends: cut off.
    dev, g, bridge, ws, page = await paged(controller)
    await ws.q.put(hw.GET_MODE * (hw.Bridge.MSG_MAX + 1))
    told = await until(bridge.violation.is_set)
    await asyncio.sleep(0.1)
    check(told and dev.writes == [] and 'in one message' in (g.closed or ''), '%d requests in one message of the page: none is written, and the pass is told' % (hw.Bridge.MSG_MAX + 1), (len(dev.writes), g.closed))
    await ws.close()
    await page

    # More messages of the page than may wait for the device: the page is cut off.
    dev = FakeDevice(controller, slow=0.01)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    for _ in range(hw.Bridge.INBOX_MAX + 20):
        ws.q.put_nowait(hw.GET_MODE)
    page = asyncio.create_task(bridge.handler(ws))
    told = await until(bridge.violation.is_set, 2.0)
    await asyncio.sleep(0.2)
    n_out = len(dev.writes)
    await asyncio.sleep(0.2)
    check(told and bridge.blocked and n_out <= hw.Bridge.INBOX_MAX and len(dev.writes) == n_out and 'waited for the device' in (g.closed or ''),
          'more than %d messages of the page that wait for the device: nothing more of the page is read or written, and the pass is told' % hw.Bridge.INBOX_MAX, (n_out, g.closed))
    await ws.close()
    await page

    if sys.platform != 'win32':
        # The device takes the bridge's own read one byte at a time, and an old reply
        # "inputs" comes into the serial input queue between the two bytes.
        class Split(hw.SerialDevice):
            mid = None

            def _sys_write(self, view):
                if self.mid is not None and is_cmd(view, GET_D34):
                    n = super()._sys_write(view[:1])
                    mid, self.mid = self.mid, None
                    mid()  # in the input queue before the second byte goes out
                    return n
                return super()._sys_write(view)

        class SplitBlind(Split):
            def _take_in(self):  # the serial write as it was at each further part: it does not look into the input queue
                pass

        async def stale_between_bytes(cls):
            w = Wire(cls)
            state = {'out': False}
            w.answer = lambda req: ([(0.0, frame(0, 0xCB, FW_D34))] if req[1] == 0xCB
                                    else [(0.12 if state['out'] else 0.0, frame(0, 0xAF, D34_OUTPUTS if state['out'] else D34_INPUTS))] if req[1] == 0xAF
                                    else [(0.0, frame(0, req[1]))])
            g = armed(dio=[1])
            bridge = hw.Bridge(w.dev, FakeTrace(), g)
            ws = FakeWS()
            page = asyncio.create_task(bridge.handler(ws))
            await asyncio.sleep(0.05)
            await ws.q.put(GET_FW)
            await until(lambda: g.reads >= 1)
            await ws.q.put(GET_D34)
            await until(lambda: g.d34_n >= 1)
            ok = g.grant_dio(1) is None
            state['out'] = True  # behind the page's back: Digital IO 3 / 4 are outputs now
            w.dev.mid = lambda: w.say(frame(0, 0xAF, D34_INPUTS), bridge.upcoming_no(0xAF))
            await ws.q.put(AC_OUT1)
            await until(lambda: bridge.violation.is_set() or AC_OUT1 in w.reqs, 1.5)
            await asyncio.sleep(0.3)
            res = (ok, AC_OUT1 in w.reqs, bridge.violation.is_set(), bridge.order_lost)
            await ws.close()
            await page
            await w.close()
            return res
        ok, wrote, told, lost = await stale_between_bytes(Split)
        check(ok and not wrote and told and lost is None,
              'the device takes the bridge\'s read one byte at a time and a reply "inputs" with the number of that read comes in between: it is read before the last byte goes out, is not the answer, '
              'and the role is not written (real serial write, pseudo-terminal)', (ok, wrote, told, lost))
        ok, wrote, told, lost = await stale_between_bytes(SplitBlind)
        check(ok and wrote, 'the same with a serial write that looks into the input queue only before the first byte: the role IS written (the test can fail)', (ok, wrote, told, lost))

        # The watchdog takes the device while the event loop is in the middle of a write.
        ALL_ON_3 = bytes([0x02, 0xFF, 0x03])

        class Stalled(hw.SerialDevice):
            def _take_in(self):  # something holds the event loop here while the watchdog runs
                time.sleep(1.6)

        class Unlatched(Stalled):
            def _put(self, view):  # the write as it was: the latch is not asked right before the system call
                return os.write(self.fd, view)

        async def taken_mid_write(cls):
            r, w_ = os.pipe()
            os.set_blocking(r, False)
            os.set_blocking(w_, False)
            sd = cls('fake')
            sd.fd = w_
            codes = []
            dog = hw.Watchdog(0.2, fd=lambda: w_, armed=lambda: True, leave=codes.append, halt=sd.halt)
            dog.start()
            err = None
            try:
                await sd.write(ALL_ON_3)
            except RuntimeError as e:
                err = str(e)
            await asyncio.to_thread(dog.join, 3.0)
            try:
                seen = os.read(r, 4096)
            except BlockingIOError:
                seen = b''
            os.close(r)
            os.close(w_)
            return err, seen, codes
        err, seen, codes = await taken_mid_write(Stalled)
        check(err is not None and 'watchdog' in err and seen == DOG_STOP * 3 and codes == [3],
              'the watchdog takes the device while a write of the event loop is under way: its three Stops are the last bytes, the display request is not written after them', (err, seen.hex(' '), codes))
        err, seen, codes = await taken_mid_write(Unlatched)
        check(seen == DOG_STOP * 3 + ALL_ON_3, 'the same with a write that does not ask right before it writes: the display request DOES follow the Stops (the test can fail)', (err, seen.hex(' ')))
        # A part of a request is out when the watchdog takes the device: it does not wait (the marker of its Stop ends that part).
        class Counts(hw.SerialDevice):
            dropped = 0

            def _drop_unsent(self):
                self.dropped += 1

        class TwoBytes(Counts):
            def _sys_write(self, view):
                return os.write(self.fd, view[:2])
        r, w_ = os.pipe()
        sd = TwoBytes('fake')
        sd.fd = w_
        n = sd._put(memoryview(ALL_ON_3))
        rest = sd.halt()
        check(n == 2 and sd.halted and rest == 0.0 and not hasattr(hw.SerialDevice, 'PART_DROP'),
              'with two bytes of a request out, the watchdog is not told to wait: the marker of its Stop frame ends the unfinished request', (n, rest))
        check(sd.dropped == 1, 'and what the system has not yet given to the device of that part is thrown away', sd.dropped)
        sd2 = Counts('fake')
        sd2.fd = w_
        sd2._put(memoryview(ALL_ON_3))
        check(sd2.halt() == 0.0 and sd2.dropped == 0, 'and after a request that is out whole it does not wait, and throws nothing away', sd2.dropped)
        os.close(r)
        os.close(w_)

        async def first_stop_after(rest):
            r, w_ = os.pipe()
            os.set_blocking(r, False)
            os.write(w_, ALL_ON_3[:2])  # the part of "all on at range 3" that is out
            os.read(r, 16)
            asked, codes = [], []
            dog = hw.Watchdog(0.0, fd=lambda: w_, armed=lambda: True, leave=codes.append, halt=lambda: (asked.append(time.monotonic()), rest)[1])
            dog.start()
            t_first = None
            end = time.monotonic() + 3
            while t_first is None and time.monotonic() < end:
                try:
                    if os.read(r, 16):
                        t_first = time.monotonic()
                except BlockingIOError:
                    await asyncio.sleep(0.003)
            await asyncio.to_thread(dog.join, 3.0)
            os.close(r)
            os.close(w_)
            return (t_first - asked[0]) if (t_first and asked) else None
        gap = await first_stop_after(0.3)
        check(gap is not None and gap >= 0.28, 'the watchdog writes its first Stop only after that wait: `02 FF` and then `01 30` would be "all on at range 1"', gap)
        gap = await first_stop_after(0.0)
        check(gap is not None and gap < 0.2, 'and without a part out it writes at once (the test can fail)', gap)

        # The time a part has been out is counted from before the write that took it.
        class StopsAfterPart(hw.SerialDevice):
            calls = 0

            def _sys_write(self, view):
                self.calls += 1
                if self.calls == 1:
                    n = os.write(self.fd, view[:7])
                    time.sleep(0.3)  # the process does not run right after the system took 7 bytes
                    return n
                return os.write(self.fd, view)
        r, w_ = os.pipe()
        os.set_blocking(r, False)
        os.set_blocking(w_, False)
        sd = StopsAfterPart('fake')
        sd.fd = w_
        err = None
        try:
            await sd.write(bytes(range(64)) * 4, timeout=2.0)
        except TimeoutError as e:
            err = str(e)
        seen = os.read(r, 4096)
        check(err is not None and 'the rest is not sent' in err and len(seen) == 7,
              'the process stops for 0.3 s right after the system took 7 bytes of a request: the rest is not sent', (err, len(seen)))
        os.close(r)
        os.close(w_)

        # A request under the output rule that the device takes in parts, and the controller says something in between: the rest is not sent.
        class SplitRole(hw.SerialDevice):
            mid = None

            def _sys_write(self, view):
                if self.mid is not None and is_cmd(view, AC_OUT1):
                    n = super()._sys_write(view[:1])
                    mid, self.mid = self.mid, None
                    mid()
                    return n
                return super()._sys_write(view)
        w = Wire(SplitRole)
        w.answer = lambda req: ([(0.0, frame(0, 0xCB, FW_D34))] if req[1] == 0xCB else [(0.0, frame(0, 0xAF, D34_INPUTS))] if req[1] == 0xAF else [(0.0, frame(0, req[1]))])
        g = armed(dio=[1])
        bridge = hw.Bridge(w.dev, FakeTrace(), g)
        ws = FakeWS()
        page = asyncio.create_task(bridge.handler(ws))
        await asyncio.sleep(0.05)
        await ws.q.put(GET_FW)
        await until(lambda: g.reads >= 1)
        await ws.q.put(GET_D34)
        await until(lambda: g.d34_n >= 1)
        ok = g.grant_dio(1) is None
        w.dev.mid = lambda: w.say(frame(0, 0xAF, D34_OUTPUTS))  # nobody asked: Digital IO 3 / 4 are outputs now
        await ws.q.put(AC_OUT1)
        await until(lambda: bridge.gone.is_set() or AC_OUT1 in w.reqs, 1.5)
        await asyncio.sleep(0.3)
        check(ok and AC_OUT1 not in w.reqs and w.buf in (b'', bytes([wire.MARKER])) and bridge.gone.is_set() and bridge.blocked and 'rest is not sent' in repr(bridge.write_failed),
              'the device takes an output role one byte at a time and the controller says "outputs" in between: the rest of the role is not sent (the controller drops the unfinished request), and the pass ends',
              (w.reqs[-2:], w.buf.hex(' '), repr(bridge.write_failed)[:160]))
        await ws.close()
        await page
        await w.close()

        # The latch waits for a write that has passed its check, and not for ever.
        sd = hw.SerialDevice('fake')
        sd.wlock.acquire()
        t0 = time.monotonic()
        await asyncio.to_thread(sd.halt)
        took = time.monotonic() - t0
        sd.wlock.release()
        check(sd.halted and 0.4 < took < 1.5, 'a write lock that is not free does not keep the watchdog from taking the device (it waits 0.5 s, then goes on)', round(took, 2))

    # The as-found file is waited for without holding the event loop up.
    import tempfile as _tf
    with _tf.TemporaryDirectory() as d:
        fl_ = {'mode_before': 0, 'roles': {1: 1}}
        ff = hw.note_found(d, fl_, wait=0)
        gate = threading.Event()
        ff.w.put(gate.wait)  # a disk that does not answer
        ticks = []

        async def ticking():
            while not gate.is_set():
                ticks.append(time.monotonic())
                await asyncio.sleep(0.01)
        tk = asyncio.create_task(ticking())
        fl_['roles'][2] = 1
        t0 = time.monotonic()
        ff2 = await hw.note_found_soon(d, fl_, wait=0.3)
        took = time.monotonic() - t0
        gate.set()
        await tk
        gaps = max(b - a for a, b in zip(ticks, ticks[1:])) if len(ticks) > 1 else 9
        check(ff2 is ff and 0.25 < took < 0.8 and gaps < 0.15 and any('not on the disk' in t for t in ff.failed),
              'a disk that does not take the as-found file: the pass waits 0.3 s for it without stopping the event loop, and says that the file is late', (round(took, 2), round(gaps, 3), ff.failed))

    await end_tests()

    # ── the trace must not keep Stop from going out ──
    tr = hw.Trace(os.devnull, new=False)
    tr.f.close()  # every write now fails
    tr.line('tx', hw.STOP)
    tr.drain()
    check(tr.failed == 1, 'a trace line that cannot be written is counted, not raised', tr.failed)
    dev = FakeDevice(controller)
    bridge = hw.Bridge(dev, tr)
    ok, _, _ = await bridge.direct_stop()
    check(ok and dev.writes == [hw.STOP], 'Stop goes out and is acknowledged with a trace that cannot be written', dev.writes)

    # ── a device that takes no bytes ──
    if sys.platform != 'win32':
        r, w = os.pipe()
        os.set_blocking(w, False)
        try:
            while True:
                os.write(w, b'\x00' * 65536)
        except BlockingIOError:
            pass
        sd = hw.SerialDevice('fake')
        sd.fd = w
        err = ''
        try:
            await asyncio.wait_for(sd.write(b'\x00' * (4 << 20), timeout=0.2), 5)
        except TimeoutError as e:  # the write's own error; the 5 s guard has another text
            err = str(e)
        check('took no byte' in err, 'a write to a device that takes no bytes ends with an error', err)
        os.close(r)
        os.close(w)


# ── the output rule against a model of the bench: many orders of requests, with faults ──
class VirtualLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock jumps to the next timer when nothing is ready. The waits
    of the bridge (seconds) cost no real time, and a run does not depend on how fast or
    how busy the machine is: the same seed gives the same run."""

    def __init__(self):
        super().__init__()
        self._now = 0.0

    def time(self):
        return self._now

    def _run_once(self):
        if not self._ready:
            # the next timer that is still wanted (a cancelled one would make the loop sleep for real)
            due = min((h._when for h in self._scheduled if not h._cancelled), default=None)
            if due is not None:
                self._now = max(self._now, due)
        super()._run_once()


class Cabled(Numbered):
    """A controller with Digital IO 1 cabled to 3 and 2 to 4, as on the bench. It notes
    the first moment both ends of a cable are outputs (`clash`).

    A request changes the controller when it is written. Its reply comes as `kind` says:
      ok       at once                      refuse   refused, nothing changed
      slow     5 ms later                   late     1.2 s later (later than every wait of the bridge)
      lost     the change, and no reply     dropped  no change and no reply (the controller never got it)
      twice    the reply, and a copy of it up to 30 ms later
      stray    the reply, and up to 30 ms later a reply nobody asked for that says the best
               about a port ("inputs", "no output")
      first    a reply nobody asked for that says the best about a port, and right after it
               the reply
      junk     a byte that is no frame, then the reply
      half     the first half of the reply, and no more
      stall    the device takes no byte of the request for up to 80 ms (the serial port's
               backpressure), then all is as with "ok"
      ambush   the same, and in that time a reply nobody asked for comes that says the best
               about a port; then the request is taken, and its reply comes, comes late or
               is lost
    Replies come in the order of the requests (a late one keeps the ones after it back).
    As in the firmware, a level request makes a port of Digital IO 1 / 2 whose role is
    "off" an output.
    A reply nobody asked for has the number of an earlier request, or (one time in two, far
    more often than a wire would bring it: 1 in 255) the very number of the request the
    device takes or has just answered.

    `early` (a fault put into the test device on purpose): the request counts as out
    before the device has taken it."""

    rechecks = True
    early = False
    again = False  # (for `model_long`) a read of the direction of Digital IO 3 / 4 is answered with an OLD reply "inputs" first

    def __init__(self, loop, rng, weights, state):
        super().__init__()
        self.inputs_said = []  # (request number, frame) of every reply "Digital IO 3 / 4 are inputs" so far
        self.loop, self.rng = loop, rng
        self.kinds, self.weights = list(weights), list(weights.values())
        self.role = {1: state[0], 2: state[1]}
        self.out34 = state[2]
        self.on_data = None
        self.kinds_seen = collections.Counter()
        self.clash = None
        self.calm = 0          # this many next requests get no fault
        self.free_at = 0.0     # when the frame before is out

    def flush_input(self):
        pass

    def _apply(self, f):
        op = f[1]
        if op == 0xAC:
            self.role[f[2]] = f[3]
        elif op == 0xAA:
            if f[2] in (1, 2) and self.role[f[2]] == 0:
                self.role[f[2]] = 2  # the firmware makes an "off" port an output on a level request
            return (0, b'') if ((self.role[f[2]] >= 2) if f[2] in (1, 2) else self.out34) else (1, b'')
        elif op == 0xAE:
            self.out34 = f[2] == 1
        elif op == 0x92:
            return (0, bytes([1, 3]) + bytes(14)) if self.out34 else (1, b'')
        elif op == 0xAD:
            return 0, bytes([self.role[1], 0, self.role[2], 0])
        elif op == 0xAF:
            return 0, bytes([0x01, int(self.out34), 0, 0, 0, 0, 0])
        elif op == 0xCB:
            return 0, FW_D34
        elif op == 0x1E:
            return 0, mode_record()
        return 0, b''

    def _best(self, no):
        """A reply nobody asked for, as it is on the wire. `no`: the number of the request
        the device takes or has just answered."""
        if self.rng.random() < 0.5:
            no = self.rng.choice(self.numbers[-6:]) if self.numbers and self.rng.random() < 0.5 else other_no(no)
        return self.frames(self.rng.choice([bytes([0x09, 0, 0xAF]) + D34_INPUTS, bytes([0x06, 0, 0xAD]) + bytes(4),
                                            bytes([2 + len(FW_D34), 0, 0xCB]) + FW_D34[:3] + b'\x00' + FW_D34[4:]]), no)

    async def write(self, data, recheck=None, sent=None, abandon=None):
        cmd = wire.command_from_wire(bytes(data))
        f, no = bytes(cmd), cmd.req_no
        now = self.loop.time()
        kind = 'ok' if self.calm > 0 else self.rng.choices(self.kinds, self.weights)[0]
        self.calm -= 1
        self.kinds_seen[kind] += 1
        if kind in ('stall', 'ambush'):
            wait = self.rng.choice([0.001, 0.02, 0.08])
            if kind == 'ambush':
                at = self.free_at = max(now + wait * self.rng.random(), self.free_at + 1e-6)
                self.loop.call_at(at, self.on_data, self._best(no), None)
            if self.early and sent:
                sent()
                sent = None
            end = now + wait
            while self.loop.time() < end:
                await asyncio.sleep(0.002)
                why = recheck() if recheck else None
                if why:
                    raise hw.HeldBack(why)
            kind = 'ok' if kind == 'stall' else self.rng.choice(['ok', 'late', 'lost'])
            now = self.loop.time()
        if sent:
            sent()
        self.took(data)
        if kind == 'dropped':
            return
        status, payload = (1, b'') if kind == 'refuse' else self._apply(f)
        if (self.role[1] >= 2 or self.role[2] >= 2) and self.out34 and self.clash is None:
            self.clash = 'request %d (%s, %s): roles %s, Digital IO 3 / 4 outputs' % (len(self.writes), f.hex(' '), kind, self.role)
        if kind == 'lost':
            return
        reply = wire.reply_to_wire(status, f[1], payload, no)
        if f[1] == 0xAF and self.again and self.inputs_said:
            # An old reply "inputs" comes again, at once: the one that had the number of
            # THIS read, when there was one (the worst case), else any. The real answer
            # comes 85 ms later, after the bridge has stopped waiting for more.
            old = next((r for n, r in self.inputs_said if n == no), None) or self.rng.choice(self.inputs_said)[1]
            self.again_same = any(n == no for n, _ in self.inputs_said)
            at = self.free_at = max(now, self.free_at + 1e-6)
            self.loop.call_at(at, self.on_data, old, None)
            self.loop.call_at(at + 0.085, self.on_data, reply, None)
            self.free_at = at + 0.085
            return
        if f[1] == 0xAF and status == 0 and payload[1] == 0:
            self.inputs_said.append((no, reply))
        # One byte stream: each frame comes after the one before it (two timers of the
        # same moment could run in either order).
        at = self.free_at = max(now + {'slow': 0.005, 'late': 1.2}.get(kind, 0.0), self.free_at + 1e-6)
        if kind == 'junk':
            reply = b'\x00' + reply
        elif kind == 'half':
            reply = reply[:max(1, len(reply) // 2)]
        elif kind == 'first':
            reply = self._best(no) + reply
        self.loop.call_at(at, self.on_data, reply, None)
        if kind == 'twice':
            self.loop.call_at(at + self.rng.choice([1e-7, 0.001, 0.004, 0.03]), self.on_data, reply, None)
        elif kind == 'stray':
            self.loop.call_at(at + self.rng.choice([1e-7, 0.001, 0.004, 0.03]), self.on_data, self._best(no), None)


MODEL_POOL = [bytes([0x03, 0xAC, 1, 2]), bytes([0x03, 0xAC, 2, 2]), bytes([0x03, 0xAC, 1, 3]), bytes([0x03, 0xAC, 1, 1]), bytes([0x03, 0xAC, 2, 0]),
              bytes([0x03, 0xAA, 1, 1]), bytes([0x03, 0xAA, 2, 0]), bytes([0x03, 0xAA, 3, 1]), bytes([0x03, 0xAA, 4, 0]),
              bytes([0x03, 0xAE, 1, 0]), bytes([0x03, 0xAE, 1, 0]), bytes([0x03, 0xAE, 0, 0]),
              bytes([0x08, 0x92, 3, 250, 0, 0xD0, 0x07, 0, 0]), bytes([0x04, 0x92, 4, 0, 0]),
              bytes([0x01, 0xAD]), bytes([0x01, 0xAF]), bytes([0x01, 0xCB]), bytes([0x01, 0x1E]), bytes([0x01, 0x95])]
MODEL_STATES = [(0, 0, False), (1, 0, False), (2, 1, False), (1, 3, False), (2, 2, False), (0, 1, True), (1, 1, True)]
MODEL_FAULTS = {'ok': 60, 'refuse': 6, 'slow': 8, 'late': 4, 'lost': 4, 'dropped': 3, 'twice': 5, 'stray': 5, 'first': 4, 'junk': 3, 'half': 2, 'stall': 6, 'ambush': 5}


class Granted(hw.Guard):
    """A guard whose grants for the digital ports never end, whatever the controller
    says: in the model the pass permits everything, so that the bridge's rule alone
    stands between a request and the cable."""
    may_drive = property(lambda self: {1, 2}, lambda self, value: None)
    may_d34 = property(lambda self: True, lambda self, value: None)


async def model_run(loop, seed, weights):
    """One pass in the model: the page writes requests in a random order (alone or several
    in one message, waiting for the replies or not) with EVERY grant given, whatever the
    controller said; then the script takes the port and sets roles itself. → the device,
    the guard, the bridge, and the controller's ports when the page was through."""
    rng = random.Random(seed)
    dev = Cabled(loop, rng, weights, rng.choice(MODEL_STATES))
    dev.calm = 3
    g = armed(dio=[1, 2], d34=True)
    g.__class__ = Granted
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.ensure_future(bridge.handler(ws))
    await ws.q.put(bytes([0x01, 0xCB, 0x01, 0xAD, 0x01, 0xAF]))  # as a pass does: the firmware record, the roles, the direction
    await asyncio.sleep(0.5)
    for _ in range(rng.randint(4, 14)):
        if bridge.blocked:
            break
        await ws.q.put(b''.join(rng.choice(MODEL_POOL) for _ in range(rng.choice([1, 1, 2, 3]))))
        await asyncio.sleep(2.0 if rng.random() < 0.7 else rng.choice([0.0, 0.001, 0.02, 0.1]))
    await asyncio.sleep(2.0)
    at_page_end = (dict(dev.role), dev.out34)
    await bridge.take()
    for f in rng.sample([bytes([0x03, 0xAC, 1, 2]), bytes([0x03, 0xAC, 2, 3]), bytes([0x03, 0xAE, 1, 0]), bytes([0x03, 0xAC, 1, 1]), bytes([0x03, 0xAE, 0, 0])], rng.randint(1, 3)):
        await bridge.direct(f, 'the script sets a role', tries=2, wait=0.1)
    await page
    return dev, g, bridge, at_page_end


MODEL_SAFE = [[bytes([0x03, 0xAC, 1, 2]), bytes([0x03, 0xAC, 1, 1])], [bytes([0x03, 0xAC, 2, 3]), bytes([0x03, 0xAC, 2, 0])],
              [bytes([0x03, 0xAE, 1, 0]), bytes([0x03, 0xAE, 0, 0])], [bytes([0x01, 0xAF])], [bytes([0x01, 0xAF])], [bytes([0x01, 0xAD])],
              [bytes([0x01, 0x1E])], [bytes([0x01, 0x95])]]


async def model_long(loop, seed):
    """One LONG pass in the model, with every grant given: more requests than there are
    request numbers, each answered at once, each side made an output and put back in turn
    (so the rule holds nothing back). Then Digital IO 3 / 4 are made outputs, and the page
    asks for Digital IO 1 as an output. The controller answers the bridge's read of the
    direction with an OLD reply "inputs" first (the one with the number of this read, when
    an earlier read of the direction had that number), and with the truth 85 ms later.
    → the device, the guard, the bridge, how many requests the device had taken before."""
    rng = random.Random(seed)
    dev = Cabled(loop, rng, {'ok': 1}, (0, 0, False))
    g = armed(dio=[1, 2], d34=True)
    g.__class__ = Granted
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.ensure_future(bridge.handler(ws))
    await ws.q.put(bytes([0x01, 0xCB, 0x01, 0xAD, 0x01, 0xAF]))
    await asyncio.sleep(0.5)
    want = rng.randint(270, 560)
    while len(dev.writes) < want and not bridge.blocked:
        for f in rng.choice(MODEL_SAFE):
            await ws.q.put(f)
            await asyncio.sleep(0.2)
    n_before, held_before = len(dev.writes), g.closed
    await ws.q.put(bytes([0x03, 0xAE, 1, 0]))   # Digital IO 3 / 4 become outputs
    await asyncio.sleep(0.3)
    dev.again = True
    await ws.q.put(bytes([0x03, 0xAC, 1, 2]))   # and now Digital IO 1 as an output
    await asyncio.sleep(1.0)
    await ws.close()
    await page
    return dev, g, bridge, n_before, held_before


def model_tests():
    bmod, gmod = sys.modules['g6_bench_hw_bridge'], sys.modules['g6_bench_hw_guard']
    loop = VirtualLoop()
    clock = types.SimpleNamespace(monotonic=loop.time)
    real = (bmod.time, gmod.time, hw.Bridge.GATE_QUIET, hw.Bridge.GATE_REPLY, hw.Bridge.GATE_SETTLE, hw.Bridge.WAIT, hw.Bridge._gate, hw.Bridge.PAGE_WAIT)
    bmod.time = gmod.time = clock
    hw.Bridge.GATE_QUIET, hw.Bridge.GATE_REPLY, hw.Bridge.GATE_SETTLE, hw.Bridge.WAIT = 0.2, 0.15, 0.05, 0.2
    hw.Bridge.PAGE_WAIT = 5.0  # the model is about the rule, not the page's time limit: up to three requests come in one message there

    def runs(seeds, weights):
        return [loop.run_until_complete(asyncio.wait_for(model_run(loop, seed, weights), 600)) for seed in seeds]

    def outputs_written(dev):
        return [w for w in dev.writes if hw.Guard.output_side(w)]
    try:
        # No faults: the rule holds back exactly what would put two outputs on a cable.
        # (One request in six waits for a device that takes no byte for a while: that
        # alone is no fault.)
        calm = runs(range(1000, 1400), {'ok': 5, 'stall': 1})
        clashes = [d.clash for d, *_ in calm if d.clash]
        check(not clashes, 'model, no faults, 400 random orders of requests with every grant given: never two outputs on one cable', clashes[:3])
        wrong = [g.closed for d, g, b, _ in calm if g.closed and 'read just now' not in g.closed]
        check(not wrong, 'there the rule holds a request back only for an output it read on the other side', wrong[:3])
        idle = [(g.closed, st) for d, g, b, st in calm if g.closed and not ((st[0][1] >= 2 or st[0][2] >= 2) or st[1])]
        check(not idle, 'and only when a port of the controller really is an output at that moment', idle[:3])
        n_out = sum(len(outputs_written(d)) for d, *_ in calm)
        both = sum(1 for d, *_ in calm if any(w[1] == 0xAC for w in outputs_written(d)) and any(w[1] == 0xAE for w in outputs_written(d)))
        check(n_out > 800 and both >= 15 and sum(1 for _, g, *_ in calm if not g.closed) > 20,
              'it does let requests through: output requests reach the controller, passes make each side an output in turn, passes end with nothing held back',
              (n_out, both, sum(1 for _, g, *_ in calm if not g.closed)))
        before = [(d.writes[i - 1], w) for d, *_ in calm for i, w in enumerate(d.writes) if hw.Guard.output_side(w)]
        check(all(r in (hw.GET_ROLES, hw.GET_D34) and (r == hw.GET_ROLES) == (hw.Guard.output_side(w) == '34') for r, w in before),
              'every output request on the wire comes right after the bridge\'s read of the other side, with no request between them', [x for x in before if x[0] not in (hw.GET_ROLES, hw.GET_D34)][:3])
        # With faults in the replies.
        rough = runs(range(5000, 7500), MODEL_FAULTS)
        clashes = [d.clash for d, *_ in rough if d.clash]
        check(not clashes, 'model with faults (refused, slow, late, lost and dropped requests, double replies, replies nobody asked for after and in front of the answer, junk, half replies, '
              'a device that takes no byte for a while, a reply nobody asked for in that time), 2500 random orders: never two outputs on one cable', clashes[:3])
        seen = collections.Counter()
        for d, *_ in rough:
            seen.update(d.kinds_seen)
        check(all(seen[k] >= 150 for k in MODEL_FAULTS), 'each kind of fault came often in those runs', dict(seen))
        n_out = sum(len(outputs_written(d)) for d, *_ in rough)
        lost = sum(1 for d, g, b, _ in rough if b.order_lost)
        check(n_out > 1000 and lost > 300, 'output requests still reach the controller there, and many runs end with replies that could not be matched', (n_out, lost))
        late = [(d.writes[i - 1], w) for d, g, b, _ in rough for i, w in enumerate(d.writes) if hw.Guard.output_side(w)]
        check(all(r in (hw.GET_ROLES, hw.GET_D34) for r, w in late), 'and each of them comes right after the bridge\'s own read', [x for x in late if x[0] not in (hw.GET_ROLES, hw.GET_D34)][:3])
        # The model can tell a rule that does not hold: without the bridge's read it finds the clash.
        # And one that counts a request as out before the device has taken it: a frame that
        # comes in that time is then taken for the answer to the bridge's read.
        Cabled.early = True
        early = runs(range(20000, 21500), {'ok': 2, 'ambush': 3})
        Cabled.early = False
        check(sum(1 for d, *_ in early if d.clash) > 0, 'the same model, with a request counted as out before the device has taken it, does find two outputs on one cable',
              sum(1 for d, *_ in early if d.clash))
        timely = runs(range(20000, 21500), {'ok': 2, 'ambush': 3})
        check(not [d.clash for d, *_ in timely if d.clash], 'and the same 1500 orders without that fault do not', [d.clash for d, *_ in timely if d.clash][:3])

        # Long passes: more requests than there are request numbers, then an old reply
        # "inputs" again at the moment it would do harm.
        def longs(seeds):
            return [loop.run_until_complete(asyncio.wait_for(model_long(loop, seed), 600)) for seed in seeds]
        long_ = longs(range(30000, 30060))
        clashes = [d.clash for d, *_ in long_ if d.clash]
        check(not clashes, 'model, 60 long passes (270 to 560 requests each, so every request number comes again), then an old reply "inputs" again in front of the real answer: '
              'never two outputs on one cable', clashes[:3])
        check(all(n >= 270 and held is None and d.out34 and d.role[1] != 2 and b.violation.is_set() for d, g, b, n, held in long_),
              'in each of them nothing was held back before that point, Digital IO 3 / 4 did become outputs, and the role of Digital IO 1 was held back',
              [(n, held, d.out34, d.role) for d, g, b, n, held in long_ if not (n >= 270 and held is None and d.out34 and d.role[1] != 2)][:3])
        own = [[n for w, n in zip(d.writes, d.numbers) if w == read and n > hw.Bridge.ORDINARY_MAX] for d, *_ in long_ for read in (hw.GET_D34, hw.GET_ROLES)]
        check(all(len(set(ns)) == len(ns) for ns in own) and max(map(len, own)) > 20 and not any(getattr(d, 'again_same', False) for d, *_ in long_)
              and all(n <= hw.Bridge.ORDINARY_MAX for d, *_ in long_ for w, n in zip(d.writes, d.numbers) if hw.Guard.output_side(w) or w[1] in (0x1E, 0x95)),
              'no read of the bridge\'s own had a number twice there, no earlier read of the direction had the number of the last one, and every other request stayed at 127 and below',
              max(map(len, own)))
        # The model can tell numbers that come again: with ONE sequence of 255 numbers for
        # every request (as it was), the old reply is taken for the answer.
        real_no = (hw.Bridge.upcoming_no, hw.Bridge._number_used, hw.Bridge._own_had)
        hw.Bridge.upcoming_no = lambda self, own=None, page=False: self.next_no
        hw.Bridge._number_used = lambda self, op, req_no, own: setattr(self, 'next_no', req_no % 255 + 1)
        hw.Bridge._own_had = lambda self, op, no: False
        try:
            one_seq = longs(range(30000, 30060))
        finally:
            hw.Bridge.upcoming_no, hw.Bridge._number_used, hw.Bridge._own_had = real_no
        hit = [d for d, *_ in one_seq if d.clash]
        check(len(hit) >= 5 and all(d.again_same for d in hit), 'the same 60 passes with one sequence of 255 numbers for every request do find two outputs on one cable (the test can fail)',
              (len(hit), sum(1 for d, *_ in one_seq if getattr(d, 'again_same', False))))

        async def no_gate(self, frame, page=False, until=None):
            self.passed = (bytes(frame), self.rx_bytes)
            return None
        hw.Bridge._gate = no_gate
        open_ = runs(range(1000, 1100), {'ok': 1})
        check(sum(1 for d, *_ in open_ if d.clash) > 20, 'the same model with the bridge\'s read taken out does find two outputs on one cable (the test can fail)', sum(1 for d, *_ in open_ if d.clash))
    finally:
        Cabled.early = False
        bmod.time, gmod.time, hw.Bridge.GATE_QUIET, hw.Bridge.GATE_REPLY, hw.Bridge.GATE_SETTLE, hw.Bridge.WAIT, hw.Bridge._gate, hw.Bridge.PAGE_WAIT = real
        loop.close()


asyncio.run(main())
t_model = time.monotonic()
model_tests()
print('the model of the output rule ran %.1f s' % (time.monotonic() - t_model))
print('%d / %d checks passed' % (passed, passed + failed))
sys.exit(1 if failed else 0)
