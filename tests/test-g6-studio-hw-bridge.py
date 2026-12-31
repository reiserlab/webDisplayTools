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
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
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
FW_NO_D34 = bytes([2, 2, 10, 0x00]) + bytes(42)  # the firmware record: a build without Digital IO 3 / 4
FW_D34 = bytes([2, 2, 10, 0x80]) + bytes(42)     # a build with them (flags bit 7)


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
    g = granted([1], dio=[1])
    g.sent(('read', 0xAF))
    check(g.waits_for(h(fr['role'][0])) == 0xAF and g.waits_for(h(fr['level'][0])) == 0xAF and g.waits_for(h(fr['d34'])) == 0xAD and g.waits_for(pos) is None,
          'a request that drives Digital IO 1 waits for a read of 3 / 4 that is under way, one for 3 / 4 waits for a read of the roles')
    check(g.at_write(h(fr['role'][0])) is not None, 'while that read is unanswered, the output role is not written')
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
    check(dev.writes == [hw.STOP, hw.GET_MODE, bytes([0x03, 0xAC, 1, 0]), bytes([0x03, 0xAC, 2, 1]), bytes([0x03, 0xAE, 0, 0x05]), hw.GET_D34, hw.GET_MODE],
          'after Stop the script sets the roles of Digital IO 1 / 2 and the direction and edges of 3 / 4 it found, and reads the direction again', dev.writes)
    check(rep.count('fail') == 0 and any(k == 'ok' and 'Digital IO 3 / 4 have the direction and the edge recording the pass found' in m for k, m in report_rows(rep)),
          'each of them is a passed check, and so is the direction the controller reports', report_rows(rep))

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
    check(set(dev.writes) == {hw.STOP, hw.GET_MODE, hw.GET_D34} and len(left['not_put_back']) == 4, 'a display that still runs after three Stops: no mode, no role and no direction is written (the direction is only read)', dev.writes)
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
        if fw is not None:
            g.reply(0, 0xCB, fw)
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
    # A read of the other side and an output request in one message: the request waits for
    # the reply, and the reply says that the other side is an output.
    dev, g, bridge, ws, page = await paged(scripted({0xAF: [(0, D34_INPUTS), (0, D34_OUTPUTS)]}), dio=[1])
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    await ws.q.put(GET_D34 + AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and AC_OUT1 not in dev.writes and dev.writes == [GET_D34, GET_D34],
          'a read of Digital IO 3 / 4 and "Digital IO 1 output" in one message, and the reply says "outputs": the role is not written', dev.writes)
    await ws.close()
    await page
    dev, g, bridge, ws, page = await paged(scripted({0xAF: [(0, D34_INPUTS), (0, D34_INPUTS)]}), dio=[1])
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    await ws.q.put(GET_D34 + AC_OUT1)
    wrote = await until(lambda: AC_OUT1 in dev.writes)
    check(ok and wrote and not bridge.violation.is_set(), 'when the reply says "inputs" again, the role is written after it', dev.writes)
    await ws.close()
    await page
    # The device takes no byte, and the grant ends meanwhile: the request is not written.
    class Stuck(FakeDevice):
        rechecks = True

        def __init__(self, bridge_of):
            super().__init__(lambda r: frame(0, r[1]))
            self.bridge_of = bridge_of

        async def write(self, data, recheck=None):
            if bytes(data) == AC_OUT1:
                await asyncio.sleep(0.01)  # the device takes nothing; the event loop runs
                self.bridge_of()._from_device(frame(0, 0xAF, D34_OUTPUTS), None)
                why = recheck()
                if why:
                    raise hw.HeldBack(why)
            await super().write(data)

    holder = {}
    dev = Stuck(lambda: holder['b'])
    g = armed(dio=[1])
    g.reply(0, 0xAF, D34_INPUTS)
    ok = g.grant_dio(1) is None
    holder['b'] = bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    await ws.q.put(AC_OUT1)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes == [] and bridge.blocked and not bridge.gone.is_set(),
          'the device takes no byte and a reply ends the grant meanwhile: the request is not written, the pass is told, the device is not taken for lost', dev.writes)
    check(g.writes == 0, 'and the guard does not count it as a request the bridge wrote', g.writes)
    await ws.close()
    await page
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
        os.close(r)
        os.close(w)
    # Two requests in one message of the page; a reply ends the grant while the first is written.
    class Mid(FakeDevice):
        def __init__(self, bridge_of):
            super().__init__(lambda r: frame(0, r[1]))
            self.bridge_of = bridge_of

        async def write(self, data):
            await super().write(data)
            if bytes(data) == AE_OUT:
                self.bridge_of()._from_device(frame(0, 0xAD, ROLES_OUT1), None)  # Digital IO 1 is an output now

    holder = {}
    dev = Mid(lambda: holder['b'])
    g = armed(d34=True)
    g.reply(0, 0xAD, ROLES_IN)
    ok = g.grant_d34() is None
    holder['b'] = bridge = hw.Bridge(dev, FakeTrace(), g)
    ws = FakeWS()
    page = asyncio.create_task(bridge.handler(ws))
    HIGH3 = bytes([0x03, 0xAA, 0x03, 0x01])
    await ws.q.put(AE_OUT + HIGH3)
    told = await until(bridge.violation.is_set)
    check(ok and told and dev.writes == [AE_OUT] and g.closed is not None,
          'two requests in one message, and the grant ends while the first is written: the second (a level on Digital IO 3) is not written', dev.writes)
    await ws.close()
    await page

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
    # The script takes the port while a request of the page waits for a reply about the other side.
    dev, g, bridge, ws, page = await paged(scripted({0xAF: [(0, D34_INPUTS), None]}), dio=[1])
    await asks(ws, dev, GET_D34, lambda: g.d34_n)
    ok = g.grant_dio(1) is None
    await ws.q.put(GET_D34 + AC_OUT1)
    asked = await until(lambda: dev.writes == [GET_D34, GET_D34])
    taking = asyncio.create_task(bridge.take())
    await until(lambda: bridge.taken)
    bridge._from_device(frame(0, 0xAF, D34_INPUTS), None)  # the reply comes: the wait ends, the grant holds
    await asyncio.wait_for(taking, 3)
    check(ok and asked and dev.writes == [GET_D34, GET_D34] and bridge.dropped == 1 and not bridge.violation.is_set() and not g.closed,
          'the script takes the port while a role of the page waits for a reply: the role is dropped, not written after the script has the port', dev.writes)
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
    check(not ok and not bridge.resynced, 'the late last bytes of another reply (02 00 30) do not acknowledge Stop', seen)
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


asyncio.run(main())
print('%d / %d checks passed' % (passed, passed + failed))
sys.exit(1 if failed else 0)
