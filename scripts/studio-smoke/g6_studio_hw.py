#!/usr/bin/env python3
"""G6 Studio hardware pass: the Console tools of g6_studio.html against a REAL controller.

    pixi run python scripts/studio-smoke/g6_studio_hw.py --device /dev/cu.usbmodemXXXX --out DIR
    pixi run python scripts/studio-smoke/g6_studio_hw.py --device sim --out DIR
    … --only patterns        # one tool
    … --card                 # also writes one small pattern to the card, and deletes it again

One step per tool (STEPS). The page runs in headless Chrome; this script opens the serial
device itself (exclusively) and gives the page a `navigator.serial` whose one port is that
device (g6_bench_hw_bridge.py). Everything above the port is the page's own code. What this
does not check: Chrome's own serial port. A person must connect once in a real Chrome.

Safety:
  - `--device` is required; nothing is discovered. A port that another program has is refused.
  - An allow list on the wire (`StudioGuard`): a request of the page that no step uses is not
    forwarded, and the pass ends. No display is brighter than `--range` (default 3, never
    brighter than 2). Until the script has read on the wire that no display runs, only reads
    and what the page sets up at every Connect go through.
  - It changes nothing on a controller without brightness ranges, in a custom mode, with
    outputs on both sides of the digital ports, or with a PWM that runs.
  - The outputs of the rig file are not switched on at Connect (Digital IO 1 and 2 may be
    cabled to 3 and 4), and the Qwiic jack is not scanned: a scan writes to its devices.
  - `--card` writes one file with a name of its own, and deletes it only when it read it back
    unchanged. One deletion, of that number.
  - The pass ends with the script's own Stop, and puts the mode back.

It writes report.md, wire.log, the page's log and screenshots to --out.
"""
import argparse
import asyncio
import base64
import io
import json
import os
import secrets
import shutil
import signal
import sys
import tempfile
import zipfile
import zlib

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp import find_chrome, open_page  # noqa: E402
from static_server import serve  # noqa: E402
import g6_bench_hw_frame as wire  # noqa: E402
from g6_bench_hw import IGNORE_ERR, Report, wait_for  # noqa: E402
from g6_bench_hw_bridge import REPO, SHIM_JS, Bridge, SerialDevice, SimDevice, Trace, free_port  # noqa: E402
from g6_bench_hw_end import Watchdog, own_stop  # noqa: E402
from g6_bench_hw_guard import RANGE_MIN, Guard  # noqa: E402
CARD_FILES = 256  # the most the controller lists


class StudioGuard(Guard):
    """The allow list of the bench pass, with what G6 Studio sends besides."""
    READS = {**Guard.READS,
             0xCC: (1,), 0xCD: (1,), 0xE3: (1,), 0xA9: (1, 5, 6),
             # Not a read: at every Connect the page switches the event store on (`judge`
             # lets nothing else through). No display and no output.
             0xA8: (4,)}
    USED = {0xFF, 0x00, 0x30}  # what the steps change: all on, all off, Stop
    CARD = {0x87: (11,), 0x8B: (1,), 0x83: tuple(range(5, 70)), 0x86: (3,)}

    def __init__(self, floor, card=False):
        super().__init__(floor)
        self.card = card
        self.allow = {op: n for op, n in self.allow.items() if op in self.USED}
        self.card_file = '999_hw_%s.pat' % secrets.token_hex(3)  # the one file that --card writes
        self.made = None  # its bytes: nothing else is written
        self.upload = ''  # 'begun', 'complete', 'named'
        self.have = 0  # so many of its bytes went out, from the first on
        self.may_delete = None  # its number, for ONE deletion, set by the step
        if card:
            self.allow.update(self.CARD)

    def _shape(self, n, op):
        if op == 0x89:  # a part of an upload: its length is that of the data
            return None if self.card and self.armed else 'a part of an upload: this pass writes no file'
        return super()._shape(n, op)

    def judge(self, frame):
        if wire.is_stream(frame):
            return 'a streamed frame: no step of this pass sends one', None
        op = frame[1]
        if op == 0xA8 and bytes(frame[2:]) != b'\x01\0\0':
            return 'a setting of the event store that is not "on"', None
        if self.card and op in (0x87, 0x89, 0x8B, 0x83) and not self._of_upload(op, bytes(frame[2:])):
            return 'a write to the card that is not the one file of this pass, step by step', None
        if self.card and op == 0x86 and (frame[2] | frame[3] << 8) != self.may_delete:
            return 'the deletion of a file that is not the one of this pass', None
        why, tag = super().judge(frame)
        if op == 0x86 and why is None:
            self.may_delete = None  # the numbers change with a deletion: it is not repeated
        if why is None and op in (0x87, 0x8B, 0x83):
            self.upload = {0x87: 'begun', 0x8B: 'complete', 0x83: 'named'}[op]
            self.have = 0 if op == 0x87 else self.have
        if why is None and op == 0x89:
            at, end = int.from_bytes(frame[2:6], 'little'), int.from_bytes(frame[2:6], 'little') + len(frame) - 6
            self.have = max(self.have, end) if at <= self.have else self.have
        return why, tag

    def _of_upload(self, op, body):
        """Is this the next request of the upload of `made` as `card_file`? An upload that was
        begun may begin again, until the file has its name."""
        made, name = self.made, self.card_file.encode()
        if made is None or self.upload == 'named':
            return False
        if op == 0x87:
            return body == b'\0\0' + len(made).to_bytes(4, 'little') + zlib.crc32(made).to_bytes(4, 'little')
        if op == 0x89:
            at, data = int.from_bytes(body[:4], 'little'), body[4:]
            return self.upload == 'begun' and 1 <= len(data) <= 4096 and made[at:at + len(data)] == data
        if op == 0x8B:
            return self.upload in ('begun', 'complete') and self.have == len(made)  # again after a lost reply
        return self.upload == 'complete' and body == b'\0\0' + bytes([len(name)]) + name


class Pass:
    """What a step gets: the page, the report, the options."""

    def __init__(self, p, rep, guard, args, out):
        self.p, self.rep, self.guard, self.args, self.out = p, rep, guard, args, out
        self.js = p.js

    async def wait(self, e, t=15):
        return await wait_for(self.p, e, t)

    async def click(self, sel):
        await self.js("document.querySelector(%s).scrollIntoView({ block: 'nearest' }); true" % json.dumps(sel))
        await self.p.click(sel)

    async def free(self, t=15):
        """The page has nothing under way."""
        return await self.wait('!Studio.bench.blocked()', t)

    async def notice(self):
        return await self.js("document.getElementById('stripNotice').textContent")

    async def open_tool(self, key):
        await self.js("Studio.setMode('console'); Studio.tools.open(%s); true" % json.dumps(key))

    async def all_on(self, at=None):
        """At --range. → is it on, by the controller's own record?"""
        await self.free()
        await self.click('#stripRange [data-range="%d"]' % (self.args.range if at is None else at))
        await self.free()
        await self.click('#stripAllOn')
        return await self.wait('Studio.bench.state.mode && Studio.bench.state.mode.running', 5)

    async def all_off(self):
        await self.click('#stripAllOff')
        return await self.wait('Studio.bench.state.mode && !Studio.bench.state.mode.running', 5)


async def patterns(s):
    """The card: list, preview, one file, the ZIP; with --card a file written and deleted."""
    rep = s.rep
    await s.open_tool('patterns')
    await s.js("(()=>{ window.saved = []; Studio.saveFile = (d, name) => window.saved.push({ name, d }); window.confirm = () => true; return true; })()")
    WARN = "document.getElementById('patWarn').textContent"
    LIT = ("(()=>{ const v = document.getElementById('patView'); const d = v.getContext('2d').getImageData(0, 0, v.width, v.height).data;"
           " let n = 0; for (let i = 0; i < d.length; i += 4) n += d[i] + d[i + 1] + d[i + 2] > 0; return n; })()")
    COUNT = '(async () => G6Wire.decodeFileCount(await Studio.session.send(G6Wire.encodeGetFileCount(), { silent: true, quiet: true })))()'
    n = await s.js(COUNT)
    full = await s.wait("[...document.querySelectorAll('#patList tr')].every((t) => t.cells[2].textContent && t.cells[3].textContent)", 30)
    rows = await s.js("document.querySelectorAll('#patList tr').length")
    whole = rep.check(n is not None and rows == n and full and await s.js('Studio.bench.state.names.every((x) => x)'),
                      'the list has every file of the card, with its name, frames and levels (%s)' % n, rows)
    size = await s.js('[...Studio.bench.state.infos.values()].reduce((a, i) => a + i.fileSize, 0)')
    one = await s.js("(()=>{ for (const [i, r] of Studio.bench.state.infos) if (r.fileSize <= G6PatternsMax) return { i, size: r.fileSize, name: Studio.bench.state.names[i - 1] }; return null; })()"
                     .replace('G6PatternsMax', str(1 << 20)))
    if not one:
        rep.skip('preview and download', 'no pattern of 1 MB or less is on the card')
    else:
        pick = '#patList tr[data-index="%d"] [data-act=pick]' % one['i']
        if await s.all_on():
            await s.free()
            await s.click(pick)
            rep.check(await s.wait(WARN + ".includes('No preview while the display is on')", 5) and await s.js('Studio.bench.state.mode.running'),
                      'while the display is on there is no preview, and it stays on', await s.js(WARN))
            rep.check(await s.all_off(), 'All off')
        else:
            rep.check(False, 'All on at range %d' % s.args.range, await s.notice())
        await s.free()
        await s.click(pick)
        drawn = await s.wait("!%s.includes('review')" % WARN, 60)
        await s.p.shot(os.path.join(s.out, 'patterns.jpg'))
        for k in (1, 2):
            await s.free()
            await s.click(pick.replace('pick', 'save'))
            await s.wait('window.saved.length === %d' % k, 120)
        bright = await s.js('window.saved[0] ? Studio.parsePat(window.saved[0].d.slice().buffer).frames.some((f) => f.some((v) => v > 0)) : null')
        lit = bool(await s.wait(LIT + ' > 0', 60 if bright else 3))
        rep.check(drawn and lit == bright, 'the preview of %s is read and drawn (%s)' % (one['name'], 'lit' if bright else 'its frames are all dark'), [await s.js(WARN), lit, bright])
        got = await s.js("(()=>{ const [a, b] = window.saved; return a && b ? [a.d.length, a.name, a.d.length === b.d.length && a.d.every((v, i) => v === b.d[i])] : null; })()")
        rep.check(got == [one['size'], one['name'], True], 'two downloads of it are the same, and as long as its record says (%d bytes)' % one['size'], got)
    if not whole:
        rep.skip('the whole card as ZIP, and a written file', 'what is on the card is not known')
        return
    if size > s.args.zip_max_mb * 1e6:
        rep.skip('the whole card as ZIP', 'its patterns have %.1f MB (--zip-max-mb %g)' % (size / 1e6, s.args.zip_max_mb), optional=True)
    else:
        await s.free()
        await s.js('window.saved = []; true')
        await s.click('#patZip')
        await s.wait('window.saved.length === 1 || !Studio.bench.blocked()', 600)
        data = await s.js("new Promise((done) => { if (!window.saved.length) return done(null); const f = new FileReader(); f.onload = () => done(f.result.split(',')[1]); f.readAsDataURL(new Blob([window.saved[0].d])); })")
        got = None
        if data:
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(data))) as z:
                inside = {os.path.basename(x) for x in z.namelist()} if z.testzip() is None else set()
            got = [x for x in await s.js('Studio.bench.state.names') if x not in inside]
        rep.check(got == [], 'the ZIP of the card opens and has every pattern', got if got is not None else await s.notice())
    if not s.args.card:
        rep.skip('a pattern written to the card and deleted again', '--card was not given', optional=True)
        return
    names = await s.js('Studio.bench.state.names')
    mine = s.guard.card_file
    made = bytes(await s.js("""(() => { const g = Studio.bench.geom(); const R = g.rows * 20, C = g.cols * 20; const f = (k) => Uint8Array.from({ length: R * C }, (_, i) => ((i % C) + k) % 20 < 10 ? 15 : 0);
        return Array.from(new Uint8Array(PatEncoder.encode({ generation: 'G6', gs_val: 16, numFrames: 2, rowCount: g.rows, colCount: g.cols, pixelRows: R, pixelCols: C, frames: [f(0), f(10)], stretchValues: [4, 4] }))); })()"""))
    if len(names) >= CARD_FILES:
        rep.skip('a pattern written to the card and deleted again', 'the card is full (%d files)' % len(names))
        return
    s.guard.made = made
    path = os.path.join(s.out, mine)
    with open(path, 'wb') as f:
        f.write(made)
    await s.free()
    await s.js("Studio.addPatterns('local', 'file'); true")
    doc = await s.p.send('DOM.getDocument', {})
    node = await s.p.send('DOM.querySelector', {'nodeId': doc['root']['nodeId'], 'selector': '#upFiles'})
    await s.p.send('DOM.setFileInputFiles', {'nodeId': node['nodeId'], 'files': [path]})
    at = await s.wait('Studio.bench.state.names.indexOf(%s) + 1' % json.dumps(mine), 60)
    now = await s.js('Studio.bench.state.names')
    if not rep.check(at and sorted(x or '' for x in now) == sorted([*names, mine]), 'a pattern of %d bytes is written to the card and listed' % len(made), await s.notice()):
        return
    await s.free()
    await s.js('window.saved = []; true')
    await s.click('#patList tr[data-index="%d"] [data-act=save]' % at)
    await s.wait('window.saved.length === 1', 60)
    if not rep.check(bytes(await s.js('window.saved.length ? Array.from(window.saved[0].d) : []')) == made, 'read back, it is the same', 'not deleted: DELETE %s BY HAND' % mine):
        return
    await s.free()
    s.guard.may_delete = at
    await s.js('Studio.advanced = true; Studio.applyModeGating(); true')
    await s.click('#patList tr[data-index="%d"] [data-act=delete]' % at)
    gone = await s.wait('Studio.bench.state.listed && !Studio.bench.state.names.includes(%s)' % json.dumps(mine), 30)
    rep.check(gone and await s.js('Studio.bench.state.names') == names, 'deleted again, the card has the files that the pass found',
              'DELETE %s BY HAND: %s' % (mine, await s.notice()))


STEPS = {'patterns': patterns}


async def connect(s, bridge):
    """Connect, and arm the allow list when no display runs. → the mode that was found."""
    p, rep, guard = s.p, s.rep, s.guard
    if not await s.wait('!!(window.Studio && Studio.bench && Studio.setMode && Studio.parsePat)'):
        raise RuntimeError('the page did not load')
    await s.js("Studio.applyRigIo = async () => undefined; StudioQwiic.discover = async () => ({ error: new Error('left out by the hardware pass') }); true")
    await s.click('#connectBtn')
    ok = await s.wait('Studio.bench.ready && Studio.bench.state.listed', s.args.connect_timeout)
    if not rep.check(ok, 'the page connects and reads the controller and its card', await s.js('[Studio.bench.why, document.getElementById("banner").textContent].join(" ")')):
        raise RuntimeError('not connected')
    fw = await s.js('Studio.firmware')
    rep.note('controller', fw)
    sha = await s.js("((f) => f && !f.dirty ? f.sha : '')(Studio.bench.state.fw) || ''")
    if s.args.expect_sha and not rep.check(sha.startswith(s.args.expect_sha), 'it runs the firmware that was asked for (%s)' % s.args.expect_sha, fw):
        raise RuntimeError('another firmware')

    async def settled(*ops):
        for _ in range(50):
            if not any(guard.open[op] for op in ops or (0x1E,)):
                return
            await asyncio.sleep(0.1)

    async def read(*encoders):
        for name in encoders:
            await s.js("Studio.session.send(G6Wire.%s(), { silent: true, quiet: true }).then(() => true, () => false)" % name)

    # What the Stop of this pass would end, or a display could disturb: as the script reads it on the wire.
    def must(ok, what, detail):
        if not rep.check(ok, what, detail):
            raise RuntimeError('the pass changes nothing on this controller')
    must((guard.features or 0) >> 14 & 1, 'the controller says that it has brightness ranges (feature bit 14)', guard.features)
    must(not await s.js('!Studio.bench.state.mode || Studio.bench.state.mode.custom'), 'it is in one of the two named modes', await s.js('Studio.bench.state.mode'))
    await settled(0xAD, 0xAF)
    since, pwm = (guard.roles_n, guard.d34_n), guard.pwm_n
    await read('encodeGetDioRole', 'encodeGetDio34', 'encodeGetDio34Pwm')
    await settled(0xAD, 0xAF)
    roles, d34 = guard.outputs_seen(since=since)
    must(roles is not None and d34 in ('inputs', 'outputs', 'none') and not (d34 == 'outputs' and any(r >= 2 for r in roles)),
         'Digital IO 1 / 2 and 3 / 4 are not both outputs (they may share a cable)', 'roles %s, 3 / 4 %s' % (roles, d34))
    pw = guard.pwm_found(since=pwm)
    must(d34 == 'none' or (pw and not (pw['duty3'] or pw['duty4'])), 'no PWM runs on Digital IO 3 / 4', pw)
    await settled()
    seen, proof = guard.mode_n, guard.mode_proof_n
    bridge.protect(0x1E)
    await s.js("Studio.session.send(G6Wire.encodeGetOperatingMode(), { silent: true, quiet: true }).then(() => true)")
    await settled()
    why = guard.arm(since=seen, proof_since=proof)
    if not rep.check(why is None, 'no display runs (read on the wire by this script)', why):
        raise RuntimeError('the pass changes nothing on this controller')
    return guard.mode_seen[1]['selected']


async def run(args):
    rep = Report(strict=args.strict)
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    trace = Trace(os.path.join(out, 'wire.log'))
    dev = SimDevice() if args.device == 'sim' else SerialDevice(args.device)
    if args.device == 'sim':
        await dev.start()
    else:
        dev.open()
    guard = StudioGuard(args.range, card=args.card)
    token = secrets.token_hex(16)  # only the page of this run may use the bridge
    bridge = Bridge(dev, trace, guard, token=token)
    dog = Watchdog(args.max_seconds + 90, fd=lambda: getattr(dev, 'fd', None), armed=lambda: guard.armed,
                   note=os.path.join(out, 'WATCHDOG.txt'), halt=getattr(dev, 'halt', None), stall=30.0)
    dog.start()

    async def alive():
        while True:
            dog.beat()
            await asyncio.sleep(0.5)
    beat = asyncio.ensure_future(alive())
    ws_port, http_port = free_port(), free_port()
    base = f'http://127.0.0.1:{http_port}'
    ws = await websockets.serve(bridge.handler, '127.0.0.1', ws_port, max_size=1 << 16, origins=[base])
    profile = tempfile.mkdtemp(prefix='g6-studio-hw-chrome-')
    fl = {'mode_before': None, 'mode_touched': False, 'server': None, 'browser': None, 'page': None}

    async def body():
        fl['server'] = serve(REPO, http_port)
        fl['browser'], p = await open_page(find_chrome(args.chrome), free_port(), profile)
        fl['page'] = p
        await p.send('Page.addScriptToEvaluateOnNewDocument', {'source': SHIM_JS % json.dumps(f'ws://127.0.0.1:{ws_port}/{token}')})
        await p.size(1440, 900)
        rep.head('Connect')
        await p.goto(f'{base}/g6_studio.html', 1.0)
        s = Pass(p, rep, guard, args, out)
        fl['mode_before'] = await connect(s, bridge)
        found = guard.mode_seen[1]['all_on_range']
        for name in args.only or STEPS:
            rep.head(name)
            await STEPS[name](s)
        rep.head('End')
        # An all on at another range changed the range the controller remembers.
        await s.free()
        now = await s.js('Studio.session.send(G6Wire.encodeGetOperatingMode(), { silent: true, quiet: true }).then((r) => G6Wire.decodeOperatingMode(r).allOnRange)')
        if now != found and args.range <= found <= 6:
            rep.check(await s.all_on(found) and await s.all_off(), 'the all-on range that the pass found (%d) is set again' % found, await s.notice())
        elif now != found:
            rep.note('NOT PUT BACK: the all-on range', 'found %s, brighter than --range. The controller remembers %s until its next start' % (found, now))
        await s.free()
        n = guard.stop_ok
        await s.click('#stripStop')
        rep.check(await s.wait("document.getElementById('stripNotice').textContent === 'Stopped.'", 5) and guard.stop_ok > n, 'the STOP of the page is acknowledged', await s.notice())
        errors = [e for e in p.errors if not any(x in e for x in (*IGNORE_ERR, 'api.github.com'))]
        rep.check(not errors, 'no console errors', errors)

    task = asyncio.ensure_future(body())
    refused, gone = asyncio.ensure_future(bridge.violation.wait()), asyncio.ensure_future(bridge.gone.wait())
    loop = asyncio.get_running_loop()

    def on_signal(fn):
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, fn)
            except NotImplementedError:  # Windows
                signal.signal(sig, lambda *_: loop.call_soon_threadsafe(fn))
    on_signal(task.cancel)
    try:
        done, _ = await asyncio.wait({task, refused, gone}, timeout=args.max_seconds, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            task.result()
        else:
            rep.check(False, 'the serial device was lost' if gone in done else 'the pass took longer than %d s' % args.max_seconds if refused not in done
                      else 'the page sent a request this pass does not allow; it was not forwarded', guard.refused[:3] or repr(bridge.lost))
    except asyncio.CancelledError:
        rep.check(False, 'the pass was interrupted')
    except Exception as e:  # noqa: BLE001 — reported, then the arena is left dark
        rep.check(False, 'the pass ended early', repr(e)[:600])
    finally:
        on_signal(lambda: None)  # the Stop is not interrupted
        for t in (task, refused, gone):
            t.cancel()
        await own_stop(bridge, guard, fl, rep)
        rep.check(not guard.refused, 'every request of the page was one this pass allows (%d reads, %d others)' % (guard.reads, guard.writes), guard.refused[:3])
        rep.check(guard.brightest is None or guard.brightest >= args.range, 'no display was brighter than range %d (on the wire)' % args.range, guard.brightest)
        await asyncio.gather(task, refused, gone, return_exceptions=True)
        if fl['page']:
            try:
                with open(os.path.join(out, 'page-log.txt'), 'w', encoding='utf-8') as f:
                    f.write(await asyncio.wait_for(fl['page'].js('Studio.bench.log.text()'), 5) or '')
                if rep.count('fail'):
                    await asyncio.wait_for(fl['page'].shot(os.path.join(out, 'at-the-end.jpg')), 5)
            except Exception:  # noqa: BLE001 — only an aid for the reader
                pass
        if fl['page']:
            fl['page'].task.cancel()  # or its end is reported as an error
        for close in (lambda: fl['browser'] and fl['browser'].close(), ws.close, lambda: fl['server'] and fl['server'].shutdown()):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
        await dev.close()
        shutil.rmtree(profile, ignore_errors=True)
        trace.close()
        with open(os.path.join(out, 'report.md'), 'w', encoding='utf-8') as f:
            f.write(rep.markdown('G6 Studio hardware pass', 'Device: `%s`. Steps: %s. Page: `g6_studio.html` through the serial bridge of this script, not Chrome\'s own serial port.'
                                 % (args.device, ', '.join(args.only or STEPS))))
    dog.done.set()
    beat.cancel()
    rep.say('\n=== Summary ===\n%d passed, %d failed, %d skipped · files in %s' % (rep.count('ok'), rep.count('fail'), rep.count('skip'), out))
    rep.drain(10.0)
    return 1 if rep.count('fail') else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--device', required=True, help='serial device of the controller, or "sim" for the simulated one')
    ap.add_argument('--out', required=True, help='directory for the report, the wire trace and the screenshots (a new one)')
    ap.add_argument('--only', action='append', choices=list(STEPS), help='only this tool (may be given more than once)')
    ap.add_argument('--range', type=int, default=3, choices=range(RANGE_MIN, 7), help='brightness range of every display (default 3)')
    ap.add_argument('--card', action='store_true', help='write one small pattern to the card and delete it again')
    ap.add_argument('--zip-max-mb', type=float, default=8, help='read the whole card only when its patterns have no more than this (default 8)')
    ap.add_argument('--expect-sha', default='', metavar='SHA', help='end the pass when the controller runs another firmware')
    ap.add_argument('--connect-timeout', type=float, default=130)
    ap.add_argument('--max-seconds', type=float, default=900)
    ap.add_argument('--strict', action='store_true', help='a check that could not be made fails the pass')
    ap.add_argument('--chrome', help='Chrome/Edge executable (default: auto-detect or $CHROME)')
    args = ap.parse_args()
    if os.path.exists(os.path.join(args.out, 'wire.log')):
        ap.error('--out %s already holds a pass: name a new directory' % args.out)
    sys.exit(asyncio.run(run(args)))


if __name__ == '__main__':
    main()
