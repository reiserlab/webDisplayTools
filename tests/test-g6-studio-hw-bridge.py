#!/usr/bin/env python3
"""The serial bridge of the G6 Studio hardware pass, without hardware and without a browser.

scripts/studio-smoke/g6_studio_hw.py runs unattended against a real arena. What makes that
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
script = root / 'scripts' / 'studio-smoke' / 'g6_studio_hw.py'
spec = importlib.util.spec_from_file_location('g6_studio_hw', script)
hw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hw)

passed = failed = 0


def check(ok, what, detail=''):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
        print('  FAIL  %s%s' % (what, (': %r' % (detail,)) if detail != '' else ''))


# Requests as the page builds them: its encoders, run in Node.
NODE_JS = r"""
const path = require('path');
const root = process.argv[1];
const Wire = require(path.join(root, 'js/arena-wire-g6.js'));
const GW = require(path.join(root, 'js/g6-studio-wire.js'));
const Core = require(path.join(root, 'js/g6-studio-core.js'));
const PatEncoder = require(path.join(root, 'js/pat-encoder.js'));
const hex = (u8) => Buffer.from(u8).toString('hex');
// The first set of arguments an encoder takes; null when it takes none of them.
const build = (f, ...sets) => { for (const a of sets.length ? sets : [[]]) { try { return hex(f(...a)); } catch (_) {} } return null; };
const out = { allOn: [], trial: [], frame16: [], frame2: [] };
// A test frame, as showFrame() in g6_studio.html sends it.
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
    out.allOn.push(hex(GW.encodeAllOnRange(r)));
    // Play, as the page sends it: the range is named in the request.
    out.trial.push(hex(Wire.encodeTrialParams({ mode: 2, patternId: 1, frameRate: 20, duty: GW.trialRangeParam(r) })));
    out.frame16.push(frame(4, 10, 16, r));
    out.frame2.push(frame(2, 10, 2, r));
}
out.trialHold = hex(Wire.encodeTrialParams({ mode: 3, patternId: 1, frameRate: 0, duty: GW.trialRangeParam(3) }));
out.trialMode4 = build(Wire.encodeTrialParams, [{ mode: 4, patternId: 1, frameRate: 0, gain: 10, duty: GW.trialRangeParam(3) }]);
out.trialStored = hex(Wire.encodeTrialParams({ mode: 2, patternId: 1, frameRate: 20, duty: GW.trialRangeParam(null) }));
// Every read the page and its session make.
out.reads = {
    'controller info': Wire.encodeGetControllerInfo(), 'panel inventory': Wire.encodeGetPanelInventory(),
    'panel inventory, second part': Wire.encodeGetPanelInventory(32),
    'firmware version': Wire.encodeGetFirmwareVersion(), 'active rows': Wire.encodeGetActiveRows(),
    'mode record': GW.encodeGetOperatingMode(), 'frame counters': GW.encodeGetMetronome(), 'power input': GW.encodeGetPowerInput(),
    'Digital IO 3 / 4': Wire.encodeGetDio34(), 'PWM': Wire.encodeGetDio34Pwm(), 'Analog Out': Wire.encodeGetAoVoltage(),
    'Digital IO roles': Wire.encodeGetDioRole(), 'Analog In calibration': Wire.encodeGetAnalogCal(), 'health': Wire.encodeGetHealth(),
    'file count': Wire.encodeGetFileCount(), 'pattern file name': Wire.encodeGetPatternFilename(1),
    'analog samples': GW.encodeGetAnalogSamples(0xffffffff, 26), 'panel reply counts': Wire.encodeGetPanelReplyStats(),
    'pattern info': Wire.encodeGetPatternInfo(1), 'pattern block': Wire.encodeGetPatternBlock(1, 0, 184),
    'frame position': Wire.encodeGetFramePosition(),
    'identity read, state': GW.encodeGetPanelIdentity(), 'identity of a panel': GW.encodeGetPanelIdentity(1),
    'panel tail': Wire.encodeGetPanelTail(), 'panel windows': GW.encodeGetPanelWindows(1), 'Analog In': Wire.encodeGetAnalogIn()
};
for (const k of Object.keys(out.reads)) out.reads[k] = hex(out.reads[k]);
// Changes every armed pass makes.
out.changes = {
    'Stop': hex(Wire.encodeStop()), 'All off': hex(Wire.encodeAllOff()), 'all on at range 3': out.allOn[3],
    'a pattern at range 3': out.trial[3], 'a held pattern at range 3': out.trialHold, 'a streamed frame at range 3': out.frame16[3],
    'mode 2P imaging': hex(GW.encodeSetOperatingMode(1)), 'mode Standard': hex(GW.encodeSetOperatingMode(0)),
    'the panel identity read': hex(GW.encodeStartIdentitySweep())
};
// Allowed only at a moment the pass has made for it.
out.framePos = hex(Wire.encodeSetFramePosition(3));
out.trialTimed = hex(Wire.encodeTrialParams({ mode: 3, patternId: 1, frameRate: 0, duration: 2, duty: GW.trialRangeParam(3) }));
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
out.windows = hex(GW.encodeApplyPanelWindows(1, 1, 0, [0, 100, 200, 300]));
out.windowsRange = hex(GW.encodeApplyPanelWindows(1, 3, 0, [0, 100, 200, 300]));
// Never: whatever the options of the pass.
out.never = {
    'all on that names no range': build(Wire.encodeAllOn),
    'a pattern file as a raw stream': build(Wire.encodeGetPatternFile, [1]),
    'a controller reset': build(Wire.encodeSystemReset),
    'erase the SD card': build(Wire.encodePurgeMemory),
    'delete a pattern file': build(Wire.encodeDeletePatternFile, [1]),
    'write a pattern file': build(Wire.encodeSetPatternFile, [1, new Uint8Array(300)]),
    'name a pattern file': build(Wire.encodeSetPatternFilename, [1, 'a.pat'], ['a.pat'], [1]),
    'a panel firmware file': build(Wire.encodeSetFirmwareFile, [new Uint8Array(300)]),
    'program a panel': build(Wire.encodeG6ProgramPanel, [1]),
    'verify a panel': build(Wire.encodeG6VerifyPanel, [1]),
    'stored active rows': build(Wire.encodeSetActiveRows, [2, 4], [2, 2], [2]),
    'the refresh rate': build(Wire.encodeSetRefreshRate, [400]),
    'the panel display mode': build(Wire.encodeSetPanelDisplayMode, [1], [0]),
    'the SPI clock': build(Wire.encodeSetSpiClock, [10], [4], [1]),
    'reset the frame count': build(Wire.encodeResetFramesSent),
    'SD diagnostics': build(Wire.encodeSetSdDiag, [1], [0], [true]),
    'telemetry': build(Wire.encodeSetTelemetry, [1, 100], [1], [0]),
    'the Analog Out mode': build(Wire.encodeSetAoMode, [0], [1], ['dc'], ['off']),
    'a calibration sample': build(Wire.encodeAnalogCalSample, [1, 'A', 1000], [0, 'A', 1000]),
    'a calibration deadband': build(Wire.encodeAnalogCalDeadband, [1, 10], [0, 10]),
    'a calibration commit': build(Wire.encodeAnalogCalCommit, [1, 1700000000], [0, 1700000000], [1, 1700000000, 1]),
    'a calibration discard': build(Wire.encodeAnalogCalDiscard, [1], [0]),
    'a calibration clear': build(Wire.encodeAnalogCalClear, [1], [0]),
    'the analog sampler': build(Wire.encodeSetAnalogInConfig, [3, 100], [[1, 2], 100], [1, 100]),
    'a panel scan (action 0)': build(Wire.encodePanelInventoryScan, [0]),
    'a panel scan (action 1)': build(Wire.encodePanelInventoryScan, [1]),
    'clear the frame-timing counts': build(GW.encodeClearMetronome),
    'a pattern in mode 4': out.trialMode4,
    'a pattern at the range stored in its file': out.trialStored,
    'the SD archive': build(Wire.encodeGetSdArchive),
    'a telemetry block': build(Wire.encodeGetTelemetryBlock, [0xffffffff, 178, 0], [0, 100, 0], [0]),
    'the crash report': build(Wire.encodeGetCrashReport),
    'a stopped panel read': build(Wire.encodeGetPanelDiag, [1]),
    'the PWM period': build(Wire.encodeSetDio34PwmPeriod, [1000], [3, 1000]),
    'the PWM timeout': build(Wire.encodeSetDio34PwmTimeout, [10], [3, 10])
};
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


class FakeDevice:
    """Records what is written. `answer(frame)` gives the bytes the device sends back."""

    def __init__(self, answer=None, slow=0.0):
        self.on_data = None
        self.writes = []
        self.answer = answer
        self.slow = slow

    def flush_input(self):
        pass

    def say(self, data, after=0.0):
        """The device sends `data` (after `after` seconds)."""
        loop = asyncio.get_running_loop()
        if after:
            loop.call_later(after, self.on_data, bytes(data), None)
        else:
            loop.call_soon(self.on_data, bytes(data), None)

    async def write(self, data):
        if self.slow:
            await asyncio.sleep(self.slow)
        self.writes.append(bytes(data))
        back = self.answer(bytes(data)) if self.answer else b''
        if back:
            self.say(back)


class FakeWS:
    """The page's end of the WebSocket: an async iterator over what the page writes."""

    def __init__(self, path=None):
        self.q = asyncio.Queue()
        self.closed = False
        self.sent = []
        if path is not None:
            self.path = path

    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.q.get()
        if msg is None:
            raise StopAsyncIteration
        return msg

    async def send(self, data):
        self.sent.append(bytes(data))

    async def close(self, code=1000, reason=''):
        self.closed = True
        await self.q.put(None)


STOP_OK = bytes([0x02, 0x00, 0x30])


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


def fed(g, frame):
    """The request through the guard as the bridge feeds it. → the reason it is held back,
    None when it goes to the device."""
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
    check(g.writes == 0 and g.reads == len(fr['reads']) and not g.refused, 'reads are counted as reads, not as changes', (g.reads, g.writes))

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
    check(g.feed(bytes(f[:3])) and g.closed, 'a streamed frame whose size is not whole panel blocks is held back at its length, before its body')
    check(fed(armed(), h(fr['trial'][3])[:13]) is not None, 'trial parameters too short to hold a range are held back')

    # ── never, whatever the options of the pass ──
    for name, frame in fr['never'].items():
        if not frame:
            continue
        g = armed(3, ao=True, dio=[1, 2], d34=True, windows=True)
        out = g.feed(h(frame))
        check(bool(out) and out[-1][1] is not None and all(w is not None for _, w, _ in out), 'never forwarded: %s' % name, frame[:24])
        check(g.closed is not None and g.writes == 0, 'and the guard is closed by it: %s' % name)
    # An upload is not a length-prefixed request: it is held back at its first two bytes.
    for name in ('write a pattern file', 'a panel firmware file'):
        if fr['never'][name]:
            g = armed()
            out = g.feed(h(fr['never'][name])[:2])
            check(len(out) == 1 and out[0][1] is not None, '%s is held back at its first two bytes, not after a wait for the rest' % name, out)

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
    both = g.feed(pos + hw.STOP)  # one message of the page: both are judged before the first is written
    check([why for _, why, _ in both] == [None, None] and g.at_write(pos) is None and g.at_write(hw.STOP) is None and not g.closed,
          'a frame position and a Stop in one message: the position is written, the Stop after it ended the trial for later ones only')
    check(fed(g, pos) is not None, 'and a frame position after that Stop is held back')
    g = armed()
    fed(g, h(fr['trialHold']))
    g.reply(0, 0x08)
    g.feed(pos + hw.STOP)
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
             0x8C: (8,), 0x72: (1,), 0xDE: (1, 2), 0xD8: (1,), 0xDC: (2,), 0xA4: (1,)}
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
    got = g.feed(a[:1]) + g.feed(a[1:] + b[:100]) + g.feed(b[100:] + c + a)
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
    check(dev.writes == [hw.STOP, hw.GET_MODE, bytes([0x03, 0xAC, 1, 0]), bytes([0x03, 0xAC, 2, 1]), hw.GET_ROLES, bytes([0x03, 0xAE, 0, 0x05]), hw.GET_D34, hw.GET_MODE],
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
    # An old reply with the pass's test table at once, and the panel's real table (someone else's) 85 ms later.
    class TableLate(Arena):
        def __call__(self, frame):
            back = super().__call__(frame)
            if frame[1] == 0xDC and not getattr(self, 'once', False):
                self.once = True
                self.dev.say(back, after=0.085)
                old = Arena(running=False)
                old.table = (1, [7600, 9800, 16000, 11200])
                return old(frame)
            return back
    arena = TableLate()
    arena.table = (1, [5000, 5000, 5000, 5000])
    dev, g, bridge = setup(arena)
    arena.dev = dev
    g.table_sent, g.table_test = 1, [7600, 9800, 16000, 11200]
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, win=(7, 1, V05)), rep)
    check(SET_T not in dev.writes and arena.table == (1, [5000, 5000, 5000, 5000]) and rep.count('fail') >= 2
          and any(k == 'fail' and m.startswith('NOT put back') for k, m in report_rows(rep)) and any(k == 'fail' and 'stayed in step' in m for k, m in report_rows(rep)),
          'an old reply with the test table, and the panel\'s real table 85 ms later: the table request is not written (it rests on a read that is in doubt), and the end does not report success',
          (dev.writes, report_rows(rep)))
    # The roles read back at the end: an old "input" record at once, the real "output" one 85 ms later.
    class RolesLate(Arena):
        def __call__(self, frame):
            if frame[1] == 0xAC:
                return bytes([0x02, 0x00, 0xAC])  # acknowledged, and not taken
            back = super().__call__(frame)
            if frame[1] == 0xAD and not getattr(self, 'once', False):
                self.once = True
                self.dev.say(back, after=0.085)
                return bytes([2 + 4, 0, 0xAD, 1, 0, 0, 0])
            return back
    arena = RolesLate()
    arena.roles = {1: 2}
    dev, g, bridge = setup(arena)
    arena.dev = dev
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(fl0, roles={1: 1}), rep)
    check(arena.roles == {1: 2} and left.get('out_of_step') and any(k == 'fail' and 'stayed in step' in m for k, m in report_rows(rep)),
          'a role that is acknowledged and not taken, an old "input" record at the read after it and the real "output" one 85 ms later: the end does not report the role as put back without a failure',
          report_rows(rep))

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
    check(tried == [hw.STOP] * 3, 'and Stop is tried three times, as with a missing reply', tried)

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
                check(codes == [3] and got == hw.STOP * 3 and os.path.exists(note), 'the watchdog: past its limit it writes Stop three times to the device and ends the process with code 3', (codes, got))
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

    # ── the late rest of a reply whose framing was lost ──
    # Half a reply stays unfinished when the script takes the port; the reader starts
    # afresh; then the rest comes late, and it reads 02 00 30. The device answers nothing.
    for answers in (False, True):
        arena = Arena()
        dev, g, bridge = setup(arena if answers else None)
        dev.say(bytes([0x05, 0x00, 0x8C]))
        await asyncio.sleep(0.02)
        loop = asyncio.get_running_loop()
        loop.call_later(1.60, dev.on_data, bytes([0x02, 0x00, 0x30]), None)
        res = await hw.leave_dark(bridge, dict(fl0))
        if not answers:
            check(bridge.resynced and res['twice'] and not res['stop'], 'the late rest of an old reply (02 00 30) is not taken as the acknowledgment of Stop: Stop is asked again, and no answer comes', res)
        else:
            check(res['twice'] and res['stop'] and res['stopped'] is True and dev.writes.count(hw.STOP) == 2, 'with a controller that answers, the second Stop and the mode record confirm it', res)

    check(hw.read_mode_record(bytes(16)) is None and hw.read_mode_record(bytes([2] + [0] * 14)) is None and hw.read_mode_record(bytes([3] + [0] * 15)) is None,
          'a mode record of another length or version is not read as one')
    check(hw.read_mode_record(bytes([2, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 4, 6, 2])) == {'selected': 1, 'running': True, 'all_on_range': 4}, 'the mode record gives the mode, the display and the all-on range')
    hw.Bridge.WAIT = 1.5


def cli_tests():
    """The script as a program. It is in four files: a name that one of them does not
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
    for opt in (('--dio', '1'), ('--d34',)):
        rc, out = cli('--device', os.path.join(nowhere, 'no-such-port'), '--out', nowhere, *opt)
        check(rc == 2 and '--attended' in out and not os.path.exists(nowhere),
              '%s on a real controller without --attended is refused on the command line, before anything is opened' % opt[0], (rc, out[-300:]))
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
    for name in ('g6_studio_hw_guard.py', 'g6_studio_hw_bridge.py', 'g6_studio_hw_end.py', 'g6_studio_hw.py'):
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

    # ── Frames: reply frames, not a byte search ──
    f = hw.Frames()
    check(f.feed(STOP_OK) == [(0, 0x30, b'')], 'a Stop reply is one frame')
    check(f.feed(bytes([0x05, 0x00, 0x95, 0x00, 0x30, 0x07])) == [(0, 0x95, bytes([0x00, 0x30, 0x07]))], 'the bytes 00 30 inside another reply stay inside it')
    check(f.feed(bytes([0x05, 0x00, 0x95])) == [] and f.partial == 3, 'half a reply is not a reply yet')
    check(f.feed(bytes([0x02, 0x00, 0x30])) == [(0, 0x95, bytes([0x02, 0x00, 0x30]))] and f.partial == 0, 'its last bytes finish that reply, whatever they are')
    check(f.feed(bytes([0x00])) == [] and f.suspect, 'a byte that cannot start a reply marks the stream as not read')

    # ── the wire form is in one file (g6_studio_hw_frame.py), in today's form ──
    import g6_studio_hw_frame as wire  # on sys.path once the pass is loaded
    check(wire.FORM == 'length-prefix' and wire.HAS_REQUEST_NUMBER is False, "the wire form is today's: a length prefix, no request number")
    check(hw.Frames is wire.Replies, 'the reply reader of the pass is the one of the frame file')
    check(wire.command_to_wire(bytes([0x01, 0x30]), 7) == bytes([0x01, 0x30]), 'a command is written as it is')
    check(wire.opcode_of(bytes([0x01, 0x30])) == 0x30 and wire.opcode_of(bytes([0x32, 0x02, 0x00, 1, 2])) == 0x32, 'the opcode of a command, and of a streamed frame')
    check(wire.command_span(b'') is None and wire.command_span(bytes([0x03])) is None, 'one byte of a command: its opcode cannot be told yet')
    check(tuple(wire.command_span(bytes([0x03, 0xAC]))) == (4, 3, 0xAC, False), 'the length and the opcode of a command are told from its first two bytes')
    check(tuple(wire.command_span(bytes([0x00, 0x30]))) == (1, 0, None, False), 'a command of length 0 has no opcode')
    check(wire.command_span(bytes([0x32, 0x04])) is None and tuple(wire.command_span(bytes([0x32, 0x04, 0x01]))) == (3 + 260, 260, 0x32, True), 'a streamed frame is told from its three first bytes')
    check(wire.command_from_wire(bytearray([0x01, 0x30])) == bytes([0x01, 0x30]), 'a complete command comes off the wire in the command form')
    js = (root / 'js' / 'g6-studio-frame.js').read_text()
    check("const FORM = '%s';" % wire.FORM in js and 'const HAS_REQUEST_NUMBER = false;' in js, 'the JavaScript twin (js/g6-studio-frame.js) writes the same form')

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
    # A reply nobody asked for: from then on no output request reaches the device.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, dio=[1])
    await asks(ws, dev, GET_FW, lambda: g.reads)
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    dev.say(frame(0, 0xAF, D34_INPUTS))  # a second reply to the one read
    await until(lambda: bridge.order_lost is not None)
    refused = g.grant_dio(1)  # the guard is told: nothing is granted on what came out of step
    check(refused is not None and not g.may_drive, 'a reply that no request asked for ends the grants of the pass, and no new one is given', refused)
    g.framing_lost = False  # ... and with a grant given all the same, the rule holds on its own:
    g.reply(0, 0xAF, D34_INPUTS)
    ok = ok and g.grant_dio(1) is None
    await ws.q.put(AC_IN1)
    await until(lambda: AC_IN1 in dev.writes)
    n_w = len(dev.writes)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and AC_IN1 in dev.writes and dev.writes[n_w:] == [] and 'no longer be matched' in g.closed,
          'a reply that no request asked for: the way back still goes through, an output request does not, and no read is made for it', (dev.writes[n_w:], g.closed))
    await ws.close()
    await page
    # A reply out of order does the same.
    arena = loop_arena()
    dev, g, bridge, ws, page = await paged(arena, d34=True)
    await asks(ws, dev, GET_ROLES, lambda: g.roles_n)
    ok = g.grant_d34() is None
    dev.answer = lambda req: frame(0, 0x9B) if req == bytes([0x01, 0x95]) else arena(req)
    await asks(ws, dev, bytes([0x01, 0x95]))
    await until(lambda: bridge.order_lost is not None)
    n_w = len(dev.writes)
    await ws.q.put(AE_OUT)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes[n_w:] == [] and bridge.order_lost and '0x9B' in bridge.order_lost,
          'a reply with another echo than the oldest open request: Digital IO 3 / 4 as outputs are held back', (dev.writes[n_w:], bridge.order_lost))
    await ws.close()
    await page
    # The device takes no byte of the request, and a reply nobody asked for comes meanwhile.
    class Stuck(FakeDevice):
        rechecks = True

        def __init__(self, answer, bridge_of):
            super().__init__(answer)
            self.bridge_of = bridge_of

        async def write(self, data, recheck=None, sent=None, abandon=None):
            if bytes(data) == AC_OUT1:
                await asyncio.sleep(0.01)  # the device takes nothing; the event loop runs
                self.bridge_of()._from_device(frame(0, 0xAF, D34_OUTPUTS), None)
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
            f = bytes(data)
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
            await super().write(f)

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

    # A reply "inputs" comes before the device has taken the bridge's own read, and the answer to the read says "outputs".
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    arena.outputs = True  # behind the page's back
    dev.hold, dev.on_hold = [GET_D34], lambda f: dev.say(frame(0, 0xAF, D34_INPUTS))
    n_w = len(dev.writes)
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes[n_w:] == [] and arena.roles.get(1) != 2 and 'not yet out' in (bridge.order_lost or ''),
          'a reply that comes before the device has taken the bridge\'s own read is not its answer: the read is given up, the role is not written, the pass is told',
          (dev.writes[n_w:], bridge.order_lost, g.closed))
    await ws.close()
    await page
    # Half a reply comes while the device has not yet taken the page's output request.
    arena = loop_arena()
    dev, g, bridge, ws, page = await slow_paged(arena, dio=[1])
    ok = g.grant_dio(1) is None
    dev.hold, dev.on_hold = [AC_OUT1], lambda f: dev.say(frame(0, 0xAF, D34_OUTPUTS)[:4])
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and AC_OUT1 not in dev.writes and dev.writes[-1] == GET_D34 and arena.roles.get(1) != 2 and g.writes == 0 and g.closed and 'not yet out' in g.closed,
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
            if bytes(data) == AC_OUT1:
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
              'a request the device stops taking halfway is given up after %.2f s, and its rest is not sent (the controller would read a late rest as new requests)' % hw.SerialDevice.PART_STALL,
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

        class Wire:
            def __init__(self, cls=hw.SerialDevice):
                self.master, slave = os.openpty()
                tty.setraw(slave)
                os.set_blocking(slave, False)
                os.set_blocking(self.master, False)
                self.dev = cls('pty')
                self.dev.fd = slave
                self.buf, self.reqs, self.answer = b'', [], None
                self.loop = asyncio.get_running_loop()
                self.loop.add_reader(slave, self.dev._readable)
                self.loop.add_reader(self.master, self._read)

            def _read(self):
                try:
                    self.buf += os.read(self.master, 65536)
                except OSError:
                    return
                while self.buf and len(self.buf) >= 1 + self.buf[0]:
                    req, self.buf = self.buf[:1 + self.buf[0]], self.buf[1 + self.buf[0]:]
                    self.reqs.append(req)
                    for after, back in (self.answer(req) if self.answer else []):
                        self.loop.call_later(after, self.say, back)

            def say(self, data):
                try:
                    os.write(self.master, data)
                except OSError:
                    pass

            async def close(self):
                self.loop.remove_reader(self.master)
                await self.dev.close()
                os.close(self.master)

        class Sneaky(hw.SerialDevice):
            """Right before the bridge's read of the other side is written, a reply
            "inputs" is already in the serial input queue: the event loop has not seen
            it."""
            pre = None

            async def write(self, data, **kw):
                if bytes(data) == GET_D34 and self.pre:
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
            w.dev.pre = lambda: w.say(frame(0, 0xAF, D34_INPUTS))
            await ws.q.put(AC_OUT1)
            await until(lambda: bridge.violation.is_set() or AC_OUT1 in w.reqs, 1.5)
            await asyncio.sleep(0.3)
            res = (ok, AC_OUT1 in w.reqs, bridge.violation.is_set(), bridge.order_lost)
            await ws.close()
            await page
            await w.close()
            return res
        ok, wrote, told, lost = await stale_in_queue(Sneaky)
        check(ok and not wrote and told and 'not yet out' in (lost or ''),
              'a reply "inputs" that waits in the serial input queue when the bridge writes its read is not taken as the answer: the read is given up, the role is not written (real serial write, pseudo-terminal)',
              (ok, wrote, told, lost))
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
            self.writes.append(bytes(data))
            self.at.append(time.monotonic())
            for after, back in (self.plan.pop(0) if self.plan else []):
                self.say(back, after)
    # The acknowledgment of a first role comes late; the second role is refused.
    IN1, IN2 = bytes([0x03, 0xAC, 0x01, 0x01]), bytes([0x03, 0xAC, 0x02, 0x01])
    dev = Planned([[(0.3, frame(0, 0xAC))], [(0.35, frame(3, 0xAC))]])
    bridge = hw.Bridge(dev, FakeTrace())
    got1, _, _ = await bridge.direct(IN1, 'the script sets a role', tries=1, wait=0.1)
    got2, _, seen2 = await bridge.direct(IN2, 'the script sets a second role', tries=1, wait=0.8)
    check(not got1 and not got2 and bridge.direct_state == 'refused' and dev.writes == [IN1, IN2],
          'a late acknowledgment of an earlier request with the same command is not taken for the answer to the next one: its refusal is seen', (got1, got2, bridge.direct_state, seen2))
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
    # After a write that failed nothing is written for a while (the controller may hold a part of that request).
    class Once(Planned):
        async def write(self, data):
            if not self.writes:
                self.writes.append(bytes(data))
                self.at.append(time.monotonic())
                raise TimeoutError('the serial device took no byte for 0.15 s with 512 of 8127 bytes of a request out')
            await super().write(data)
    dev = Once([[(0.0, frame(0, 0x30))]])
    bridge = hw.Bridge(dev, FakeTrace())
    got, _, seen = await bridge.direct(hw.STOP, 'the script sends Stop', tries=2, wait=0.3)
    check(got and len(dev.at) == 2 and dev.at[1] - dev.at[0] >= hw.Bridge.WRITE_REST - 0.01,
          'after a write that failed, the next request is written %.1f s later at the earliest' % hw.Bridge.WRITE_REST, (got, [round(t - dev.at[0], 2) for t in dev.at]))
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
    dev = FakeDevice(lambda r: frame(0, 0xAF, D34_INPUTS) if r == GET_D34 else frame(0, 0xAC) + frame(3, 0xAC)[:2])
    g = armed(dio=[1])
    g.reply(0, 0xCB, FW_D34)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    got, _, seen = await bridge.direct(AC_OUT1, 'the script sets the role', wait=0.3)
    check(not got and bridge.direct_state == 'unclear', 'an output request that gets an acknowledgment and the start of a second reply is not reported as done', (got, bridge.direct_state, seen))

    # The page's time limit is one for the whole message, from the moment it came in.
    class Timed(FakeDevice):
        async def write(self, data):
            self.at = getattr(self, 'at', []) + [(time.monotonic(), bytes(data))]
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

    # The end of a pass after replies got out of step: old replies that are still on
    # their way (an acknowledgment of Stop, a mode record that says "stopped") are
    # waited out before the script's own Stop, and are not taken for its answers.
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
    dev.on_data(frame(0, 0x9B), None)  # a reply nobody asked for
    dev.say(STOP_OK, after=0.3)
    dev.say(stale_mode, after=0.6)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, {'mode_before': 0, 'mode_touched': False, 'roles': {}, 'd34': None}, rep)
    kinds = [(k, d) for k, d in bridge.trace.lines if k in ('rx', 'tx')]
    first_tx = next((i for i, (k, d) in enumerate(kinds) if k == 'tx'), -1)
    check(bridge.order_lost is not None and kinds.index(('rx', stale_mode)) < first_tx and dev.writes[:3] == [hw.STOP] * 3,
          'after replies got out of step the script waits for a pause before its own Stop: the old replies come first, and the Stop the controller dropped is sent again',
          (first_tx, dev.writes[:4]))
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
    bridge._from_device(frame(0, 0xAF, D34_INPUTS), None)  # the reply comes after the script has the port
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
    # Its last bytes are 02 00 30 and arrive late; the device never answers Stop.
    dev = FakeDevice(None)
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await asyncio.sleep(0.01)
    dev.say(bytes([0x05, 0x00, 0x8C]))
    dev.say(bytes([0x02, 0x00, 0x30]), after=0.32)
    await asyncio.sleep(0.02)
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.6)
    check(not ok and bridge.resynced, 'the late last bytes of another reply (02 00 30) do not acknowledge Stop (bytes nobody asked for: the script starts afresh after a pause first)', seen)
    await page
    # The same, and then the device does answer: that reply is the acknowledgment.
    dev = FakeDevice(lambda fr_: STOP_OK if fr_ == hw.STOP else b'')
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await asyncio.sleep(0.01)
    dev.say(bytes([0x05, 0x00, 0x8C]))
    dev.say(bytes([0x02, 0x00, 0x30]), after=0.32)
    await asyncio.sleep(0.02)
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.6)
    check(ok, 'a Stop reply that follows the finished one is the acknowledgment', seen)
    await page
    # Half a reply that is never finished: after a pause the stream is read afresh.
    dev = FakeDevice(lambda fr_: STOP_OK if fr_ == hw.STOP else b'')
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    dev.say(bytes([0x40, 0x00, 0x8C, 0x01]))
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

    # ── what the fourth review found ──
    # The end of a pass: an old mode record ("no display is running") and the real one
    # ("a display runs") come together, and Stop does not stop the display.
    class TwoModes(Arena):
        stale = None  # how many mode reads get the old record in front (None: every one)

        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0x1E and (self.stale is None or self.stale > 0):
                if self.stale is not None:
                    self.stale -= 1
                return Arena(running=False)(hw.GET_MODE) + back
            return back
    arena = TwoModes(stop_works=False)
    dev = FakeDevice(arena)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, {'mode_before': 0, 'mode_touched': False, 'roles': {}, 'd34': None}, rep)
    rows = report_rows(rep)
    check(arena.running and left['stop'] and left['stopped'] is None and rep.count('fail') >= 1 and any('NOT CONFIRMED' in t for _, t in rows),
          'a display that still runs, with an old "stopped" record in front of the real one at every read: the end does NOT say that no display is running', (left['stopped'], rows))
    arena = TwoModes(stop_works=False)
    arena.stale = 1
    dev = FakeDevice(arena)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, {'mode_before': 0, 'mode_touched': False, 'roles': {}, 'd34': None}, rep)
    rows = report_rows(rep)
    check(arena.running and left['stopped'] is False and left['stops'] == 3 and rep.count('fail') >= 1 and any('A DISPLAY RUNS' in t for _, t in rows),
          'the same with the old record at the first read only: the read is made again after a pause, says "running", and the end says so after three Stops', (left['stopped'], left['stops'], rows))
    arena = TwoModes()  # Stop works; the old record came once
    arena.stale = 1
    dev = FakeDevice(arena)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, {'mode_before': 0, 'mode_touched': False, 'roles': {}, 'd34': None}, rep)
    check(not arena.running and left['stopped'] is True and rep.count('fail') == 0 and dev.writes.count(hw.GET_MODE) == 2,
          'and with a Stop that works: the two records are not taken, the read made again after a pause says "stopped"', (left['stopped'], dev.writes, report_rows(rep)))

    # The fifth review: the first mode read gets no reply, and its retry gets an old "stopped" record with the real "running" one behind it.
    class LateModes(Arena):
        n = 0

        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0x1E:
                self.n += 1
                if self.n == 1:
                    return None
                if self.n == 2:
                    return Arena(running=False)(hw.GET_MODE) + back
            return back
    arena = LateModes(stop_works=False)
    dev = FakeDevice(arena)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, {'mode_before': 0, 'mode_touched': False, 'roles': {}, 'd34': None}, rep)
    rows = report_rows(rep)
    check(arena.running and left['stopped'] is not True and rep.count('fail') >= 1,
          'a mode read without a reply, then an old "stopped" record and the real "running" one for its retry: the end does NOT say that no display is running', (left['stopped'], rows))
    # ---- after the sixth review ----
    hwb, hwg = sys.modules['g6_studio_hw_bridge'], sys.modules['g6_studio_hw_guard']
    FL0 = {'mode_before': 0, 'mode_touched': False, 'roles': {}, 'd34': None}

    # An old "stopped" record answers the mode read at once, the real "running" one comes 85 ms later
    # (after the 50 ms in which a second reply is waited for): the reading is made again.
    class LateReal(Arena):
        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0x1E and not getattr(self, 'once', False):
                self.once = True
                self.dev.say(back, after=0.085)
                return Arena(running=False)(hw.GET_MODE)
            return back
    arena = LateReal(stop_works=False)
    dev = FakeDevice(arena)
    arena.dev = dev
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    rep = quiet_report()
    left = await hw.own_stop(bridge, g, dict(FL0), rep)
    rows = report_rows(rep)
    check(arena.running and left['stopped'] is False and left.get('doubt') and rep.count('fail') >= 1 and any('A DISPLAY RUNS' in t for _, t in rows),
          'an old "stopped" record at once and the real "running" one 85 ms later: the end reads the record once more, sends Stop again, and does NOT say that no display is running',
          (left['stopped'], left.get('doubt'), rows))
    arena = LateReal()  # Stop works: the late record says "stopped" too
    dev = FakeDevice(arena)
    arena.dev = dev
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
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
    bridge.asked.append(hwb.Asked(0xAD))  # a request of the page that is still open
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
            self.writes.append(bytes(data))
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
            check(isinstance(err, TimeoutError) and dev.got == AC_O1[:1] and AC_O1 not in dev.writes and not bridge.asked and bridge.order_lost,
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
    # An acknowledgment that comes before the device has taken the trial request is not its answer.
    dev = Slow(acks)
    g = armed()
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    dev.hold, dev.wait = [hold], 0.15
    waiting = []
    dev.on_hold = waiting.append
    await ws.q.put(hold)
    await until(lambda: waiting)
    dev.say(frame(0, 0x08))  # nobody asked yet: the device has not taken a byte of the trial
    await asyncio.sleep(0.4)
    check(g.trial != 'live' and bridge.order_lost and g.judge(pos)[0] is not None,
          'an acknowledgment of a trial that comes before the device has taken the trial request makes no trial: no frame position after it', (g.trial, bridge.order_lost, dev.writes))
    await ws.close()
    await page

    # A reply nobody asked for right after an output request was written: the pass ends.
    class StaleD34(Arena):
        stale_on = False

        def __call__(self, fr_):
            back = super().__call__(fr_)
            if fr_[1] == 0xAF and self.stale_on:
                self.dev.say(back, after=0.085)    # the real answer: outputs
                return frame(0, 0xAF, D34_INPUTS)  # an old one in front of it: inputs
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
    ended = await until(lambda: bridge.out_doubt.is_set(), 1.5)
    n_w = len(dev.writes)
    await ws.q.put(bytes([0x03, 0xAA, 0x01, 0x01]))
    await asyncio.sleep(0.2)
    check(ok and ended and bridge.blocked and bridge.out_doubt_why and len(dev.writes) == n_w,
          'an old "inputs" reply to the bridge\'s read and the real "outputs" one 85 ms later, after the role was written (the limit of a rule made on the host): '
          'the pass is ended at once, and nothing more of the page is written', (ok, ended, bridge.out_doubt_why, dev.writes[-3:]))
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

    # A mode record nobody asked for, before the device has taken the read made for arming: the pass is not armed on it.
    dev = Slow(scripted({0x1E: [None]}))
    g = hw.Guard(3)
    bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    dev.hold, dev.wait = [hw.GET_MODE], 0.1
    dev.on_hold = lambda f: dev.say(frame(0, 0x1E, mode_record()))
    n0 = g.mode_n
    await ws.q.put(hw.GET_MODE)
    await until(lambda: g.mode_n > n0)
    await asyncio.sleep(0.2)
    why = g.arm(since=n0)
    ALL_ON_3 = bytes([0x02, 0xFF, 0x03])
    await ws.q.put(ALL_ON_3)
    told = await until(bridge.violation.is_set)
    check(why is not None and not g.armed and bridge.order_lost is not None and told and ALL_ON_3 not in dev.writes,
          'a "stopped" mode record that comes before the device has taken the mode read does not arm the pass, and all on is held back', (why, bridge.order_lost, dev.writes))
    await ws.close()
    await page

    # A controller that never stops sending: replies stay out of step. Stop is still written, and its reply is not proof.
    dev = FakeDevice(controller)
    bridge = hw.Bridge(dev, FakeTrace(), armed())
    going = True

    async def chatter():
        while going:
            dev.on_data(frame(0, 0x9B), None)
            await asyncio.sleep(0.3)
    chat = asyncio.create_task(chatter())
    await asyncio.sleep(0.05)
    ok, _, seen = await bridge.direct(hw.STOP, 'stop', tries=1, wait=0.3)
    going = False
    await chat
    check(not ok and bridge.direct_state == 'unclear' and dev.writes == [hw.STOP] and bridge.unsynced,
          'a controller that does not stop sending for 1 s: the script is not in step again after its wait, Stop is written all the same, and its acknowledgment is not taken as proof', (ok, bridge.direct_state, dev.writes, seen))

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
    await ws.q.put(AC_OUT1[:2])
    await asyncio.sleep(0.6)
    await ws.q.put(AC_OUT1[2:])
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
    await ws.q.put(AC_OUT1[:2])
    await asyncio.sleep(0.05)
    await ws.q.put(AC_OUT1[2:])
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
                if self.mid is not None and bytes(view) == GET_D34:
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
            w.dev.mid = lambda: w.say(frame(0, 0xAF, D34_INPUTS))
            await ws.q.put(AC_OUT1)
            await until(lambda: bridge.violation.is_set() or AC_OUT1 in w.reqs, 1.5)
            await asyncio.sleep(0.3)
            res = (ok, AC_OUT1 in w.reqs, bridge.violation.is_set(), bridge.order_lost)
            await ws.close()
            await page
            await w.close()
            return res
        ok, wrote, told, lost = await stale_between_bytes(Split)
        check(ok and not wrote and told and 'not yet out' in (lost or ''),
              'the device takes the bridge\'s read one byte at a time and an old reply "inputs" comes in between: it is read before the second byte goes out, is not the answer, and the role is not written (real serial write, pseudo-terminal)',
              (ok, wrote, told, lost))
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
        check(err is not None and 'watchdog' in err and seen == hw.STOP * 3 and codes == [3],
              'the watchdog takes the device while a write of the event loop is under way: its three Stops are the last bytes, the display request is not written after them', (err, seen.hex(' '), codes))
        err, seen, codes = await taken_mid_write(Unlatched)
        check(seen == hw.STOP * 3 + ALL_ON_3, 'the same with a write that does not ask right before it writes: the display request DOES follow the Stops (the test can fail)', (err, seen.hex(' ')))
        # A part of a request is out when the watchdog takes the device: it waits until the controller has dropped that part.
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
        check(n == 2 and sd.halted and 0.25 < rest <= hw.SerialDevice.PART_DROP,
              'with two of three bytes of a request out, the watchdog is told to wait until the controller has dropped them (0.25 s and its 0.02 s of silence)', (n, round(rest, 3)))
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
                if self.mid is not None and bytes(view) == AC_OUT1:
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
        check(ok and AC_OUT1 not in w.reqs and w.buf in (b'', AC_OUT1[:1]) and bridge.gone.is_set() and bridge.blocked and 'rest is not sent' in repr(bridge.write_failed),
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


class Cabled:
    """A controller with Digital IO 1 cabled to 3 and 2 to 4, as on the bench. It notes
    the first moment both ends of a cable are outputs (`clash`).

    A request changes the controller when it is written. Its reply comes as `kind` says:
      ok       at once                      refuse   refused, nothing changed
      slow     5 ms later                   late     1.2 s later (later than every wait of the bridge)
      lost     the change, and no reply     dropped  no change and no reply (the controller never got it)
      twice    the reply, and a copy of it up to 30 ms later
      stray    the reply, and up to 30 ms later a frame nobody asked for that says the best
               about a port ("inputs", "no output")
      junk     a byte that is no frame, then the reply
      half     the first half of the reply, and no more
      stall    the device takes no byte of the request for up to 80 ms (the serial port's
               backpressure), then all is as with "ok"
      ambush   the same, and in that time a frame nobody asked for comes that says the best
               about a port; then the request is taken, and its reply comes, comes late or
               is lost
    Replies come in the order of the requests (a late one keeps the ones after it back).
    As in the firmware, a level request makes a port of Digital IO 1 / 2 whose role is
    "off" an output.
    Not in the model, because no rule can see it on a wire without request numbers: a
    frame that no request brought (it comes by itself, on a silent wire) after the device
    has taken a read and before its answer.

    `early` (a fault put into the test device on purpose): the request counts as out
    before the device has taken it."""

    rechecks = True
    early = False

    def __init__(self, loop, rng, weights, state):
        self.loop, self.rng = loop, rng
        self.kinds, self.weights = list(weights), list(weights.values())
        self.role = {1: state[0], 2: state[1]}
        self.out34 = state[2]
        self.on_data = None
        self.writes = []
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

    def _best(self):
        return self.rng.choice([bytes([0x09, 0, 0xAF]) + D34_INPUTS, bytes([0x06, 0, 0xAD]) + bytes(4), bytes([2 + len(FW_D34), 0, 0xCB]) + FW_D34[:3] + b'\x00' + FW_D34[4:]])

    async def write(self, data, recheck=None, sent=None, abandon=None):
        f = bytes(data)
        now = self.loop.time()
        kind = 'ok' if self.calm > 0 else self.rng.choices(self.kinds, self.weights)[0]
        self.calm -= 1
        self.kinds_seen[kind] += 1
        if kind in ('stall', 'ambush'):
            wait = self.rng.choice([0.001, 0.02, 0.08])
            if kind == 'ambush':
                at = self.free_at = max(now + wait * self.rng.random(), self.free_at + 1e-6)
                self.loop.call_at(at, self.on_data, self._best(), None)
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
        self.writes.append(f)
        if kind == 'dropped':
            return
        status, payload = (1, b'') if kind == 'refuse' else self._apply(f)
        if (self.role[1] >= 2 or self.role[2] >= 2) and self.out34 and self.clash is None:
            self.clash = 'request %d (%s, %s): roles %s, Digital IO 3 / 4 outputs' % (len(self.writes), f.hex(' '), kind, self.role)
        if kind == 'lost':
            return
        reply = bytes([2 + len(payload), status, f[1]]) + payload
        # One byte stream: each frame comes after the one before it (two timers of the
        # same moment could run in either order).
        at = self.free_at = max(now + {'slow': 0.005, 'late': 1.2}.get(kind, 0.0), self.free_at + 1e-6)
        if kind == 'junk':
            reply = b'\x00' + reply
        elif kind == 'half':
            reply = reply[:max(1, len(reply) // 2)]
        self.loop.call_at(at, self.on_data, reply, None)
        if kind == 'twice':
            self.loop.call_at(at + self.rng.choice([1e-7, 0.001, 0.004, 0.03]), self.on_data, reply, None)
        elif kind == 'stray':
            self.loop.call_at(at + self.rng.choice([1e-7, 0.001, 0.004, 0.03]), self.on_data, self._best(), None)


MODEL_POOL = [bytes([0x03, 0xAC, 1, 2]), bytes([0x03, 0xAC, 2, 2]), bytes([0x03, 0xAC, 1, 3]), bytes([0x03, 0xAC, 1, 1]), bytes([0x03, 0xAC, 2, 0]),
              bytes([0x03, 0xAA, 1, 1]), bytes([0x03, 0xAA, 2, 0]), bytes([0x03, 0xAA, 3, 1]), bytes([0x03, 0xAA, 4, 0]),
              bytes([0x03, 0xAE, 1, 0]), bytes([0x03, 0xAE, 1, 0]), bytes([0x03, 0xAE, 0, 0]),
              bytes([0x08, 0x92, 3, 250, 0, 0xD0, 0x07, 0, 0]), bytes([0x04, 0x92, 4, 0, 0]),
              bytes([0x01, 0xAD]), bytes([0x01, 0xAF]), bytes([0x01, 0xCB]), bytes([0x01, 0x1E]), bytes([0x01, 0x95])]
MODEL_STATES = [(0, 0, False), (1, 0, False), (2, 1, False), (1, 3, False), (2, 2, False), (0, 1, True), (1, 1, True)]
MODEL_FAULTS = {'ok': 60, 'refuse': 6, 'slow': 8, 'late': 4, 'lost': 4, 'dropped': 3, 'twice': 5, 'stray': 5, 'junk': 3, 'half': 2, 'stall': 6, 'ambush': 5}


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


def model_tests():
    bmod, gmod = sys.modules['g6_studio_hw_bridge'], sys.modules['g6_studio_hw_guard']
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
        check(not clashes, 'model with faults (refused, slow, late, lost and dropped requests, double and stray replies, junk, half replies, a device that takes no byte for a while, '
              'a frame nobody asked for in that time), 2500 random orders: never two outputs on one cable', clashes[:3])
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
