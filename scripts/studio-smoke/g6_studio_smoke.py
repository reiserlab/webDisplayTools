#!/usr/bin/env python3
"""G6 Studio browser check: g6_studio.html against the simulated controller.

    pixi run g6-studio-smoke                    # every part, at the same time
    pixi run g6-studio-smoke -- --part runs     # one part
    pixi run g6-studio-smoke -- --out DIR       # keep the screenshots there

The controller is the firmware built for the browser (sim/README.md), and the bridge is the
real one (relay_gateway.py: bridge.py with the remote-control relay). What the page sent is
checked in the state of the controller and in the run logs. No serial port is opened. Needs
a local Chrome or Edge. `pixi run test` runs it through tests/test-g6-studio-smoke.py.
"""
import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import g6_bench_smoke as G  # noqa: E402
from cdp import find_chrome, open_page  # noqa: E402
from g6_bench_smoke import IGNORE_ERR, PROTOCOL, REPO, SIM, Report, click, free_port, set_value, wait_for  # noqa: E402
from static_server import serve  # noqa: E402

sys.path.insert(0, os.path.join(REPO, 'rig', 'nodes'))

READY = 'window.Studio && Studio.bench && Studio.bench.ready && Studio.bench.state.listed && Studio.bench.state.infos.size === 4'
SHOWN = ("[...document.querySelectorAll('#statusRow .sr-row > .sr-item')].filter((e) => e.offsetWidth)"
         ".map((e) => e.innerText.replace(/\\s+/g, ' ').trim())")
ALERT = "(document.getElementById('runAlert').classList.contains('show') ? document.getElementById('runAlertTxt').textContent : '')"
BANNER = "(document.getElementById('banner').classList.contains('show') ? document.getElementById('banner').textContent : '')"
MODE_STANDARD, MODE_2P = 0, 1


class Ctx:
    """One part: its page, its report, its bridge."""

    def __init__(self, p, rep, base, out, ws, logs, udp):
        self.p, self.rep, self.base, self.out, self.ws, self.logs, self.udp = p, rep, base, out, ws, logs, udp
        self.check = rep.check

    async def js(self, e):
        return await self.p.js(e)

    async def wait(self, e, t=15):
        return await wait_for(self.p, e, t)

    async def open(self, query='', protocol=PROTOCOL, bridge=True, connect=True):
        await self.p.goto(f'{self.base}/g6_studio.html?sim=1{query}', 0.6)
        await self.wait('window.Studio && Studio.editor && Studio.loadProtocol')
        await self.js('window.confirm = () => true; true')
        if bridge:
            await set_value(self.p, '#rigBridgeUrl', f'ws://127.0.0.1:{self.ws}')
        if protocol:
            await self.load(protocol)
        if connect:
            await click(self.p, '#connectBtn')
            self.check(await self.wait(READY, 25), 'connected, and the controller and its card are read')

    async def load(self, text, name='smoke.yaml'):
        await self.js("Studio.loadProtocol(%s, %s, 'committed', { landIn: 'run' })" % (json.dumps(text), json.dumps(name)))
        await self.wait('Studio.currentDoc && Studio.currentDoc.sha256 && !Studio.currentDoc.followRig')

    async def details(self):
        """The fields a recorded run needs, and the bridge."""
        for sel, v in (('#mExp', 'smoke'), ('#mGeno', 'simulated')):
            await self.js("(()=>{ const e = document.querySelector(%s); if (e.tagName === 'SELECT') e.add(new Option(%s, %s)); return true; })()"
                          % (json.dumps(sel), json.dumps(v), json.dumps(v)))
            await set_value(self.p, sel, v)
        # A UDP port of its own: the page names one when it connects, and the parts run at the same time.
        await self.js('Studio.session.bridge.setConfig({ fictrac_port: %d }); true' % self.udp)
        if not await self.js('Studio.session.bridge.connected'):
            await click(self.p, '#rbConnBtn')
        return await self.wait('Studio.session.bridge.connected && Studio.session.bridge.supportsRemote() !== null')

    async def ended(self, before, t=30):
        """Wait for the end of the run that came after `before` (a run id); its log's meta."""
        return await self.wait("(()=>{ const l = Studio.activeRunLog; return l && l.meta.run_id !== %s && l.meta.controller_end && l.closed && !Studio.session.running"
                               " ? JSON.parse(JSON.stringify({ meta: l.meta, events: l.events, summary: l.summary })) : null; })()" % json.dumps(before), t)

    async def run_id(self):
        return await self.js("Studio.activeRunLog ? Studio.activeRunLog.meta.run_id : ''")

    def errors(self):
        """The errors of the page's console. GitHub may be out of reach: its answers are no part of this."""
        return [e for e in self.p.page_errors() if 'api.github.com' not in e]

    def files(self):
        out = []
        for n in sorted(os.listdir(self.logs)):
            with open(os.path.join(self.logs, n), encoding='utf-8') as f:
                out.append([json.loads(line) for line in f if line.strip()])
        return out


def events(doc, kind):
    return [e for e in doc if isinstance(e, dict) and (e.get('event') == kind or e.get('kind') == kind)]


def with_controller(block):
    return PROTOCOL.replace('experiment:\n', f'controller:\n{block}\nexperiment:\n', 1)


async def page(c):
    """The page without a controller, its three looks, and the status row."""
    p, rep = c.p, c.rep
    await p.size(1440, 900)
    await p.goto(f'{c.base}/g6_studio.html', 1.5)
    rep.check(not c.errors(), 'no console errors on load', c.errors())
    rep.check(await c.js('!window.G6SimController && document.getElementById("simBanner").hidden'), 'no simulator without ?sim=1')
    old = await c.js("[...document.scripts].map((s) => s.src).filter((s) => /arena-wire-g6|arena-link|arena-session|arena-runner-g6|alt-/.test(s))")
    rep.check(old == [], 'none of the old stack is loaded', old)
    rep.check(await c.js("document.fonts.load('12px \"IBM Plex Mono\"').then((a) => a.length > 0)")
              and await c.js("document.fonts.load('12px \"JetBrains Mono\"').then((a) => a.length > 0)"), 'both fonts come from the repository')
    rep.check(await c.js("document.getElementById('statusRow').innerText.trim()") == 'Not connected', 'the status row says that nothing is connected')
    rep.check(await c.js("document.getElementById('btnRunExp').disabled && document.getElementById('stripAllOn').disabled"), 'run and display buttons are off')

    print('\n== the looks ==')
    want = {'dark': 'rgb(23, 27, 30)'}
    seen = set()
    for look in ('dark', 'light', 'night'):
        await set_value(p, '#uiTheme', look)
        bg = await c.js('getComputedStyle(document.body).backgroundColor')
        rep.check(bg not in seen and bg == want.get(look, bg), f'look {look}', bg)
        seen.add(bg)
        await p.shot(f'{c.out}/look-{look}.jpg')
    rep.check(await c.js("document.getElementById('uiTheme').options.length") == 3, 'there are three looks')
    await set_value(p, '#uiTheme', 'dark')

    print('\n== the status row ==')
    await c.open('&absent=none', bridge=False)
    await c.js("window.G6SimController.setting('load 5 1'); true")
    await c.wait("Studio.bench.state.power && Studio.bench.state.load && Studio.bench.state.link")
    await asyncio.sleep(1.2)
    rows = await c.js(SHOWN)
    rep.check([r.split(' ')[0] for r in rows] == ['MODE', 'BOARD', 'PANELS', 'POWER', 'LOAD', 'LINK'] and '5.0 %' in rows[4], 'six items in their order', rows)
    rep.check('Standard' in rows[0] and '10-10' in rows[1] and '20 of 20' in rows[2], 'mode, board and panels', rows)
    for tab in ('console', 'edit', 'run'):
        await click(p, f'[data-mode={tab}]')
        box = await c.js("(()=>{ const r = document.getElementById('statusRow').getBoundingClientRect(); return [r.height > 10, Math.abs(r.bottom - innerHeight) < 60]; })()")
        rep.check(box == [True, True], f'the row is at the bottom of the tab {tab}', box)
        await p.shot(f'{c.out}/tab-{tab}.jpg')
    at = await c.js("(()=>{ const r = document.querySelector('#statusRow .sr-power').getBoundingClientRect(); return [r.left + 20, r.top + 8]; })()")
    await p.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': at[0], 'y': at[1]})
    await asyncio.sleep(0.3)
    await p.shot(f'{c.out}/power-card.jpg')
    card = await c.js("document.querySelector('#statusRow .sr-power .sr-card').textContent")
    rep.check('CC line' in card and 'Supply current' in card, 'the power card holds the contract and the graph', card)

    print('\n== the row on a narrow page ==')
    widths = {}
    for w in (1440, 1000, 800, 640, 420):
        await p.size(w, 800)
        await asyncio.sleep(0.4)
        rows = await c.js(SHOWN)
        widths[w] = rows
        over = await c.js("document.documentElement.scrollWidth - innerWidth")
        rep.check(over <= 0, f'{w} px: the page is not wider than the window', over)
        await p.shot(f'{c.out}/width-{w}.jpg')
    text = {w: ' '.join(r) for w, r in widths.items()}
    rep.check('fw ' in text[1440] and 'fw ' not in text[1000], 'the firmware build goes first', text[1000])
    rep.check('10-10' in text[1000] and '10-10' not in text[800], 'then the board', text[800])
    rep.check('Standard' in text[420] and '20 of 20' in text[420] and 'USB-C' in text[420], 'mode, panels and power stay', text[420])
    rep.check('clean' not in text[420], 'a clean link goes', text[420])
    await click(p, '#statusRow .sr-more summary')
    everything = await c.js("document.querySelector('#statusRow .sr-all').innerText")
    rep.check(all(k in everything for k in ('10-10', 'Load', 'Link')), '"all" shows every item', everything)
    await click(p, '#statusRow .sr-more summary')
    shown = await c.js("(()=>{ const St = Studio.bench.state; const now = Object.assign({}, St.link, { badFrames: St.link.badFrames + 3 });"
                       " const items = G6StatusRow.items({ connected: true, now: Date.now(), link: now, linkBase: St.linkBase, linkAt: Date.now(), linkFrom: 'connect' }, G6StatusRow.createHistory());"
                       " const i = items.find((x) => x.key === 'link'); return [i.stays, i.level, i.text]; })()")
    rep.check(shown[:2] == [True, 'warn'], 'a link with faults is marked to stay', shown)
    await p.size(1440, 900)
    rep.check(not c.errors(), 'no console errors', c.errors())


async def power(c):
    """Every display of the power section."""
    p, rep = c.p, c.rep
    await p.size(1440, 900)
    for setting, text, level in (('power contract 5000', 'USB-C 5 V 5 A', ''),
                                 ('power contract 3000', 'USB-C 5 V 3 A', ''),
                                 ('power no-contract', 'USB-C: no contract', 'warn'),
                                 ('power no-source', 'USB-C 5 V, PD off', ''),
                                 ('power off', 'USB-C 5 V, PD off', ''),
                                 ('power no-answer', 'USB-C: no answer', 'warn')):
        print(f'\n== {setting} ==')
        await c.open(protocol=None, bridge=False)
        await c.js('window.G6SimController.setting(%s); true' % json.dumps(setting))
        at = await c.js('Date.now()')
        await c.wait(f'Studio.bench.state.powerAt > {at}', 15)
        ok = await c.wait("document.querySelector('#statusRow .sr-power .sr-text').textContent.startsWith(%s)" % json.dumps(text), 20)
        got = await c.js("(()=>{ const e = document.querySelector('#statusRow .sr-power'); return [e.innerText.replace(/\\s+/g, ' '), e.className]; })()")
        rep.check(ok, f'{setting}: "{text}"', got)
        rep.check(('sr-is-warn' in got[1]) == (level == 'warn'), f'{setting}: ' + ('a warning' if level else 'no warning'), got)
        if setting == 'power no-source':
            cc = await c.js("(()=>{ const p = Studio.bench.state.power; return [p.pdOn, p.ccLine]; })()")
            rep.check(cc == [False, 0], 'its record names no CC line', cc)
        if setting == 'power no-contract':
            rep.check('plug it in again' in got[0], 'without a contract the row says what to do', got)
            await p.shot(f'{c.out}/power-no-contract.jpg')
    print('\n== a reading that stops ==')
    await c.open(protocol=None, bridge=False)
    await c.wait('Studio.bench.state.power')
    old = await c.js("(()=>{ const St = Studio.bench.state; const t = Date.now(); const i = G6StatusRow.items({ connected: true, now: t, hasPower: true, power: St.power, powerAt: t - 60000 }, G6StatusRow.createHistory())"
                     ".find((x) => x.key === 'power'); return [i.text, i.level, JSON.stringify(i.card.facts)]; })()")
    rep.check('(old)' in old[0] and old[1] == 'old' and 'no fresh reading' in old[2], 'an old reading is shown as old', old)


async def strip(c):
    """The Console tab: mode, range, all on, all off, STOP, the log, the upload, the archive."""
    p, rep = c.p, c.rep
    await p.size(1440, 900)
    await c.open(bridge=False)
    await click(p, '[data-mode=console]')
    AT_END = "(()=>{ const e = document.getElementById('cLog'); return e.childElementCount > 5 && e.scrollTop + e.clientHeight >= e.scrollHeight - 2; })()"
    rep.check(await c.wait(AT_END, 5), 'the log shows its newest line, also of what came while the tab was hidden')
    await c.js("document.getElementById('cLog').scrollTop = 0; true")
    await asyncio.sleep(0.2)
    notice = "document.getElementById('stripNotice').textContent"
    await click(p, '#stripRange [data-range="3"]')
    await click(p, '#stripAllOn')
    rep.check(await c.wait(f'{SIM}.allOnRange === 3 && {SIM}.displayActive'), 'All on at the chosen range', await c.js(notice))
    await click(p, '#stripRange [data-range="5"]')
    rep.check(await c.wait(f'{SIM}.allOnRange === 5'), 'a new range is sent while all on is shown')
    await click(p, '#stripMode [data-mode="2p_imaging"]')
    rep.check(await c.wait(f'{SIM}.selected === {MODE_2P} && !{SIM}.displayActive'), 'the mode changes, and the display is off', await c.js(notice))
    rep.check(await c.wait("document.querySelector('#statusRow .sr-mode').innerText.includes('2P imaging')"), 'the status row shows the mode')
    await click(p, '#stripMode [data-mode="standard"]')
    rep.check(await c.wait(f'{SIM}.selected === {MODE_STANDARD}'), 'and back')
    await click(p, '#stripAllOn')
    await c.wait(f'{SIM}.displayActive')
    await click(p, '#stripAllOff')
    rep.check(await c.wait(f'!{SIM}.displayActive'), 'All off')
    await click(p, '#stripAllOn')
    await c.wait(f'{SIM}.displayActive')
    await click(p, '#stripStop')
    rep.check(await c.wait(f"!{SIM}.displayActive && {notice} === 'Stopped.'"), 'STOP', await c.js(notice))
    log = await c.js("document.getElementById('cLog').innerText")
    rep.check('All on, range 3' in log and 'STOP' in log, 'the log names the commands')
    rep.check(await c.js("document.getElementById('cLog').scrollTop") == 0, 'and it does not move for somebody who scrolled up')

    print('\n== a mode that is not read, a range that is refused, a replay ==')
    await click(p, '#stripRange [data-range="3"]')
    await click(p, '#stripAllOn')
    await c.wait(f'{SIM}.allOnRange === 3 && {SIM}.displayActive')
    rep.check('shows something' in await c.js('Studio.replayRefusal()'), 'no replay opens over a display that is on: it would lock STOP')
    await c.js("(()=>{ const s = Studio.session; const send = s.constructor.prototype.send; const W = G6Wire; window.lose = W.encodeAllOn(1).opcode;"
               " s.send = function (q, o) { return q.opcode === window.lose ? Promise.reject(new Error('lost')) : send.call(this, q, o); }; return true; })()")
    await click(p, '#stripRange [data-range="6"]')
    rep.check(await c.wait(f"{notice}.includes('lost')") and await c.js("document.querySelector('#stripRange [data-range=\"3\"]').getAttribute('aria-checked') === 'true'"),
              'the strip keeps the range that is shown', await c.js(notice))
    pressed = "document.querySelectorAll('#stripMode [aria-pressed=true]').length"
    await c.js('window.lose = G6Wire.encodeGetOperatingMode().opcode; true')
    rep.check(await c.wait(pressed + ' === 0', 10), 'a mode that was not read is not shown as selected', await c.js(notice))
    await c.js("window.lose = -1; true")
    rep.check(await c.wait(pressed + ' === 1', 10), 'and it is back with the next reading')
    await click(p, '#stripStop')
    await c.wait(f'!{SIM}.displayActive')
    rep.check(await c.js('Studio.replayRefusal()') == '', 'after STOP a replay can open')
    rep.check('not known' in await c.js("(()=>{ const B = Studio.bench.state; B.modeBad = true; const t = Studio.replayRefusal(); B.modeBad = false; return t; })()"), 'not while the state of the display is unknown')

    print('\n== a refused STOP ==')
    await click(p, '#stripAllOn')
    await c.wait(f'{SIM}.displayActive')
    await c.js("window.G6SimController.setting('stop-fault 0 5'); true")
    await click(p, '#stripStop')
    rep.check(await c.wait(ALERT + ".includes('STOP was not confirmed')"), 'a STOP that is refused stays on the page', await c.js(ALERT))
    await c.js("window.G6SimController.setting('stop-fault 0 0'); true")
    await click(p, '#stripStop')
    await c.wait(f'!{SIM}.displayActive')

    print('\n== upload and archive ==')
    before = await c.js('Studio.bench.state.names.length')
    r = await c.js("""(async () => {
        const bytes = new Uint8Array(await (await fetch('sim/world.txt')).arrayBuffer());
        const src = Studio.bench.state.names[0];
        const bad = await Studio.sdUploadFiles([{ name: 'bad name?.pat', bytes }], 'check');
        const zip = await Studio.session.readSdArchive({ timeoutMs: 60000 });
        return { bad, zip: zip.length, pk: String.fromCharCode(zip[0], zip[1]), src };
    })()""")
    rep.check(r['bad'] == {'done': 0, 'failed': 1}, 'a file with a bad name is not uploaded', r)
    rep.check(r['pk'] == 'PK' and r['zip'] > 1000, 'the archive of the card is read in blocks', r)
    r = await c.js("""(async () => {
        const P = (await import('./js/pat-encoder.js')).default || window.PatEncoder;
        const data = { generation: 'G6', gs_val: 16, numFrames: 2, rowCount: 2, colCount: 10, pixelRows: 40, pixelCols: 200,
            frames: [new Uint8Array(8000).fill(3), new Uint8Array(8000).fill(9)], stretchValues: [1, 1] };
        const bytes = new Uint8Array(P.encode(data));
        return await Studio.sdUploadFiles([{ name: 'smoke_up.pat', bytes }], 'check');
    })()""")
    rep.check(r == {'done': 1, 'failed': 0} and await c.js('Studio.bench.state.names.length') == before + 1,
              'a pattern is uploaded, and the card is listed again', r)
    two = "const two = [1, 2].map((n) => ({ name: 'full_' + n + '.pat', bytes: new Uint8Array(100) }));"
    r = await c.js("(async () => { " + two + " const B = Studio.bench.state; const n = B.names.length; B.lookup = { byName: new Map(), ambiguous: new Set(), count: 256 };"
                   " const r = await Studio.sdUploadFiles(two, 'check'); return [r, B.names.length - n]; })()")
    rep.check(r == [{'done': 0, 'failed': 2}, 0] and 'at most 256 files' in await c.js('Studio.bench.log.text()'), 'nothing is written to a card whose list is full', r)
    r = await c.js("(async () => { " + two + " const s = Studio.session; const N = G6Wire.encodeSetPatternFilename(0, 'x').opcode; let n = 0; const was = s.send;"
                   " s.send = async function (q, o) { const a = await was.call(this, q, o); return q.opcode === N && ++n ? { status: 0, ok: true, opcode: N, payload: new Uint8Array(2) } : a; };"
                   " try { return [await Studio.sdUploadFiles(two, 'check'), n]; } finally { s.send = was; } })()")
    rep.check(r == [{'done': 0, 'failed': 2}, 1] and 'not in the list' in await c.js('Studio.bench.log.text()'), 'a file that the controller did not list is not uploaded, and the rest is not tried', r)
    rep.check(not c.errors(), 'no console errors', c.errors())


async def runs(c):
    """Test run, recorded run, one condition, a refused command, and the replay of a log."""
    p, rep = c.p, c.rep
    await p.size(1440, 900)
    await c.open()
    print('\n== test run ==')
    await click(p, '#btnTestExp')
    await c.wait('Studio.session.running')
    rep.check(await c.wait("document.getElementById('rpLeadTxt').textContent.includes('Record: behavior log')"), 'the run banner names the record',
              await c.js("document.getElementById('rpLeadTxt').textContent"))
    await p.shot(f'{c.out}/run.jpg')
    log = await c.ended('')
    rep.check(bool(log), 'the run ends')
    m = log['meta']
    a, z = m['controller'], m['controller_end']
    rep.check(log['summary']['outcome'] == 'COMPLETED' and z['result'] == 'completed', 'as completed', log['summary'])
    rep.check(a['protocol_mode'] == 'standard' and a['protocol_mode_named'] is False and a['operating_mode']['label'] == 'Standard', 'its log holds the mode', a['operating_mode'])
    rep.check([(r['range'], r['range_byte']) for r in a['ranges']] == [(3, 4), (None, 0)], 'the ranges, as written and as sent', a['ranges'])
    rep.check(z['refused_count'] == 0 and z['stop_confirmed'] is True, 'no refusal, and a confirmed Stop', z)
    rep.check(a['power_start']['contract'] and z['power_end']['contract_ma'] == 5000 and z['power_changes'] == [], 'the power record', [a['power_start'], z['power_end']])
    rep.check(a['driven_rows'] == 2 and all(x['file_rows'] == 2 and x['old_file'] is False for x in a['patterns']), 'file rows and driven rows', a['patterns'])
    rep.check(z['link_during_run']['run'] > 0 and z['metronome_during_run'] is not None and a['board_id'] and a['port_roles']['digital_io_1'], 'board, ports and counters', a['port_roles'])
    rep.check(m['record'] == 'behavior_v2', 'and the record type', m.get('record'))

    print('\n== recorded run ==')
    rep.check(await c.js("document.getElementById('btnRunExp').disabled"), 'a recorded run waits for its details')
    await c.details()
    rep.check(await c.wait("!document.getElementById('btnRunExp').disabled"), 'and is possible with them', await c.js("document.getElementById('runHint').textContent"))
    was = await c.run_id()
    await click(p, '#btnRunExp')
    log = await c.ended(was)
    rep.check(bool(log) and log['summary']['outcome'] == 'COMPLETED', 'a recorded run completes', log and log['summary'])
    await c.wait('!Studio.session.bridge.logging')
    await asyncio.sleep(0.3)
    f = c.files()[-1]
    meta = events(f, 'run_metadata')
    end = events(f, 'g6_run_end')
    rep.check(len(meta) == 1 and meta[0].get('controller', {}).get('operating_mode', {}).get('label') == 'Standard' and meta[0].get('record') == 'behavior_v2',
              'the file of the bridge holds the record of the start', meta and list(meta[0]))
    rep.check(len(end) == 1 and end[0]['result'] == 'completed' and end[0]['power_end']['contract'], 'and that of the end', end)
    rep.check([e['range_byte'] for e in events(f, 'trial_range')] == [4, 0], 'and the range byte of each trial')

    print('\n== one condition ==')
    was = await c.run_id()
    await click(p, '.seqrow[data-cond="grating"] .play')
    log = await c.ended(was)
    rep.check(bool(log) and log['meta']['controller_end']['result'] == 'completed' and [r['condition'] for r in log['meta']['controller']['ranges']] == ['grating'],
              'the ▶ of a row runs that condition alone', log and log['meta']['controller']['ranges'])

    print('\n== a command that the controller refuses ==')
    dio = PROTOCOL.replace('      - type: "wait"\n        duration: 1\n', '      - type: "wait"\n        duration: 1\n      - type: "controller"\n'
                           '        command_name: "setDigitalOut"\n        channel: 2\n        state: 1\n', 1)
    await c.load(dio)
    await c.js("(async () => { const W = G6Wire; await Studio.session.send(W.encodeSetDioRole(2, 'out_programmable'), { silent: true }); await Studio.bench.readOutputs(); Studio.updateRunGate(); return true; })()")
    await c.details()
    ok = await c.wait("!document.getElementById('btnRunExp').disabled", 5)
    rep.check(ok, 'an output port is no reason to refuse', await c.js("document.getElementById('runHint').textContent"))
    was = await c.run_id()
    await click(p, '#btnRunExp')
    await c.wait(f'Studio.session.running && {SIM}.displayActive')
    await c.js("window.G6SimController.handle(Uint8Array.from([3, 0xac, 2, 1])); true")
    log = await c.ended(was)
    z = log['meta']['controller_end']
    rep.check(z['refused_count'] == 1 and z['refused'][0]['controller_text'] and z['refused'][0]['condition'] == 'grating', 'the log holds the refusal with the controller\'s text', z['refused'])
    rep.check(z['result'] == 'finished with 1 error' and log['summary']['outcome'] == 'ERRORED', 'the run ends "finished with 1 error"', [z['result'], log['summary']])
    rep.check(await c.js("document.getElementById('rlSaved').classList.contains('warn')") and 'finished with 1 error' in await c.js(ALERT), 'in the warning color', await c.js(ALERT))
    rep.check(await c.wait("document.getElementById('runlogBox').innerText.includes('NOT auto-committed (ERRORED)')", 5), 'and it is not committed as a clean run')
    await p.shot(f'{c.out}/run-with-error.jpg')
    await c.wait('!Studio.session.bridge.logging')
    await asyncio.sleep(0.3)
    rep.check(len(events(c.files()[-1], 'command_refused')) == 1, 'the file of the bridge holds the refusal')

    print('\n== replay of a log of this page ==')
    path = os.path.join(c.logs, sorted(os.listdir(c.logs))[1])
    p.errors.clear()
    await click(p, '#fileMenuBtn')
    await click(p, '#fmReplay')
    doc = await p.send('DOM.getDocument', {})
    node = await p.send('DOM.querySelector', {'nodeId': doc['root']['nodeId'], 'selector': '#rpdLocalInput'})
    await p.send('DOM.setFileInputFiles', {'nodeId': node['nodeId'], 'files': [path]})
    ok = await c.wait("(()=>{ const e = document.getElementById('replayCard'); return e && e.offsetWidth > 0; })()")
    rep.check(ok, 'the replay opens it', await c.js("document.getElementById('rpdStatus').textContent"))
    rep.check(await c.js("document.getElementById('btnStopDock').hasAttribute('inert')") == ok, 'and the STOP of the dock, which does nothing in a replay, is shown so')
    if ok:
        rep.check(await c.js("Studio.session.outputInhibited && document.getElementById('stripAllOn').disabled"), 'the arena is locked meanwhile')
        rep.check('smoke' in await c.js("document.getElementById('replayCard').innerText"), 'and it names the run', await c.js("document.getElementById('replayCard').innerText"))
        await p.shot(f'{c.out}/replay.jpg')
        await click(p, '#rplStop')
        rep.check(await c.wait('!Studio.session.outputInhibited'), 'and is free after it')
    # The replay looks for the protocol of the log in the course repository.
    errors = [e for e in c.errors() if 'raw.githubusercontent.com' not in e and 'api.github.com' not in e]
    rep.check(not errors, 'no console errors', errors)


async def refusals(c):
    """What is refused before a run, for the recorded run and for the test."""
    p, rep = c.p, c.rep
    await p.size(1440, 900)
    await c.open()
    await c.details()
    why = "document.getElementById('runPatWarn').innerText + ' ' + document.getElementById('runHint').textContent"

    async def refused(title, text, want, rig=None):
        print(f'\n== {title} ==')
        await c.load(text)
        ok = await c.wait("document.getElementById('btnRunExp').disabled && (%s).includes(%s)" % (why, json.dumps(want)), 6)
        rep.check(ok, f'{title}: the page says why', await c.js(why))
        was = await c.run_id()
        started = await c.js('Studio.runOnce(false).then((r) => r !== null)')
        msg = await c.js(ALERT + ' + ' + BANNER)
        rep.check(not started and await c.run_id() == was and want in msg, f'{title}: and a start is refused', msg)
        # The play button of a row takes the same way.
        await c.js("document.getElementById('runAlertClose').click(); true")
        one = await c.js("Studio.runOnce(false, 'grating').then((r) => r !== null)")
        rep.check(not one, f'{title}: and that of one condition')

    await refused('an old duty', PROTOCOL.replace('range: 3', 'duty: 128'), '`duty` is retired')
    rep.check('grating' in await c.js(ALERT), 'the trial is named', await c.js(ALERT))
    await refused('a retired key', with_controller('  panel_mode: "triggered"'), '`controller.panel_mode` is retired')
    await refused('an unknown mode', with_controller('  mode: "fast"'), 'It must be `standard` or `2p_imaging`')
    await refused('a port that is no output', PROTOCOL.replace('    commands:\n', '    commands:\n      - type: "controller"\n        command_name: "setDigitalOut"\n'
                                                            '        channel: 2\n        state: 1\n', 1), 'Digital IO 2')
    await refused('a 2P rig without a mode', PROTOCOL.replace('cshl_g6_2x10.yaml', 'bergamo_g6_2x10_2p.yaml'), 'is a 2P rig')
    await c.load(PROTOCOL)

    print('\n== 2P imaging by the protocol ==')
    await c.load(with_controller('  mode: "2p_imaging"').replace('range: 3', 'range: 5'))
    rep.check(await c.wait("(%s).includes('not exact halvings')" % why, 5), 'range 5 in 2P imaging: the page warns', await c.js(why))
    was = await c.run_id()
    await c.wait("!document.getElementById('btnTestExp').disabled")
    await c.js('Studio.runOnce(false); true')
    log = await c.ended(was)
    rep.check(bool(log) and log['meta']['controller']['operating_mode']['label'] == '2P imaging' and await c.js(f'{SIM}.selected') == MODE_2P, 'the mode is put in force and recorded',
              log and log['meta']['controller']['operating_mode'])

    print('\n== custom settings ==')
    await c.load(PROTOCOL)
    await c.js('window.G6SimController.handle(Uint8Array.from([2, 0x1b, 3])); true')  # another tool changes a low-level setting
    ok = await c.wait("(%s).includes('custom settings') && document.getElementById('btnRunExp').disabled" % why, 15)
    rep.check(ok, 'a recorded run is refused', await c.js(why))
    rep.check(await c.js("!document.getElementById('btnTestExp').disabled"), 'a test is not')
    rep.check(await c.wait("document.querySelector('#statusRow .sr-mode').className.includes('sr-is-warn')", 5), 'the status row warns')

    print('\n== patterns with more rows than are driven ==')
    await c.open('&rows=4', bridge=False, connect=False)
    await click(p, '#connectBtn')
    await c.wait(READY, 25)
    await c.js("(async () => { await Studio.session.send(G6Wire.encodeSetActiveRows(2), { silent: true, quiet: true }); await Studio.session.disconnect(); return true; })()")
    await click(p, '#connectBtn')
    await c.wait(READY, 25)
    text = await c.js(why)
    rep.check('rows' in text and await c.js("!!document.querySelector('#runPatWarn .rw-warn') && !document.querySelector('#runPatWarn .rw-err')"), 'are allowed, with a warning', text)
    was = await c.run_id()
    await c.js('Studio.runOnce(false); true')
    log = await c.ended(was)
    rows = log and [(x['file_rows'], x['driven_rows']) for x in log['meta']['controller']['patterns']]
    rep.check(rows == [(4, 2), (4, 2)], 'and the log holds both row counts', rows)
    rep.check(not c.errors(), 'no console errors', c.errors())


async def remote(c):
    """Remote control: one run from Python, the loop of 20 runs, a stop, a lost link."""
    p, rep = c.p, c.rep
    import studio_loop
    from studio_remote import StudioRemote
    await p.size(1440, 900)
    await c.open()
    await c.details()
    rep.check(await c.js("document.getElementById('rbRecord').textContent") == 'Record: MCAP', 'the page names the MCAP record of a rig gateway',
              await c.js("document.getElementById('rbRecord').textContent"))
    await click(p, '#remoteEnterBtn')
    rep.check(await c.wait('Studio.remote.on'), 'remote control is on', await c.js(BANNER))
    await p.shot(f'{c.out}/remote.jpg')
    url = f'ws://127.0.0.1:{c.ws}'
    short = PROTOCOL.replace('duration: 1\n', 'duration: 0.2\n')
    yaml = os.path.join(c.logs, 'loop.yaml')
    with open(yaml, 'w', encoding='utf-8') as f:
        f.write(short)
    summary = os.path.join(c.logs, 'loop-runs.jsonl')

    def one():
        return StudioRemote('ws', url).run(yaml, intent='experiment', metadata={'experimenter': 'smoke', 'genotype': 'simulated'})
    r = await asyncio.to_thread(one)
    rep.check(r['state'] == 'done' and r['summary']['completed'], 'a recorded run is started from Python', r)
    rep.check(await c.js("Studio.activeRunLog.meta.record") == 'mcap', 'its log names the MCAP record')

    print('\n== 20 runs in a row ==')
    code = await asyncio.to_thread(studio_loop.main, [yaml, '--ws', url, '--runs', '20', '--log', summary])
    with open(summary, encoding='utf-8') as f:
        lines = [json.loads(x) for x in f]
    done = [x for x in lines if x.get('state') == 'done']
    rep.check(code == 0 and len(done) == 20, 'the loop runs 20 times', [code, lines[-1] if lines else None])

    print('\n== stop ==')
    slow = PROTOCOL.replace('duration: 1\n', 'duration: 20\n')
    s = StudioRemote('ws', url)
    job = asyncio.create_task(asyncio.to_thread(s.run, slow))
    await c.wait(f'Studio.session.running && {SIM}.displayActive')
    await asyncio.to_thread(s.stop)
    r = await job
    rep.check(r['state'] == 'aborted' and await c.js(f'!{SIM}.displayActive'), 'a stop from Python ends the run and the display', r)

    print('\n== a protocol that is refused ==')
    bad = short.replace('range: 3', 'duty: 128')
    r = await asyncio.to_thread(s.run, bad)
    rep.check(r['state'] == 'rejected' and 'duty' in r['detail'], 'a refused protocol is rejected with the reason', r)

    print('\n== the link ends during a run ==')
    job = asyncio.create_task(asyncio.to_thread(s.run, slow))
    await c.wait(f'Studio.session.running && {SIM}.displayActive')
    await c.js("navigator.serial.getPorts().then((l) => { l[0].close(); return true; })")
    r = await job
    rep.check(r['state'] == 'failed', 'a lost controller is a failed run', r)
    log = await c.js("({ outcome: Studio.activeRunLog.summary.outcome, end: Studio.activeRunLog.meta.controller_end })")
    rep.check(log['outcome'] == 'CONTROLLER_FAULT' and log['end']['result'] == 'ended by a fault: link_dropped' and log['end']['stop_confirmed'] is False,
              'and its log says so', log)
    rep.check(await c.wait(READY, 25), 'the page connects again by itself')
    await c.js('Studio.session.disconnect().then(() => true)')
    rep.check(await c.wait("document.getElementById('statusRow').innerText.trim() === 'Not connected'"), 'after Disconnect the status row shows no old values')


# Every command of the page waits this long, and `window.sent` lists them: a run takes a
# while to prepare, and something can come between.
SLOW = ("(()=>{ const s = Studio.session; const send = s.constructor.prototype.send; window.sent = [];"
        " s.send = async function (c, o) { window.sent.push(c.opcode); await new Promise((r) => setTimeout(r, window.slow || 0));"
        " if (window.before) await window.before(c); return send.call(this, c, o); }; return true; })()")
CLOSED = "(Studio.activeRunLog && Studio.activeRunLog.closed)"


async def races(c):
    """What comes between: a Stop, a mode, a lost listing, a missing bridge."""
    p, rep = c.p, c.rep
    await p.size(1440, 900)
    await c.open()
    await c.details()
    await c.js(SLOW)

    async def start(recorded='false'):
        await c.js("document.getElementById('runAlertClose').click(); window.sent = []; window.res = undefined;"
                   f" Studio.runOnce({recorded}).then((r) => {{ window.res = r; }}); true")

    print('\n== Stop while a run is prepared ==')
    await c.js('window.slow = 60; true')
    was = await c.run_id()
    await start()
    await c.wait('window.sent.length > 2')
    held = await c.js("[Studio.bench.held, document.querySelector('#stripMode button').disabled, document.getElementById('stripAllOn').disabled, document.getElementById('stripStop').disabled, document.getElementById('btnTestExp').disabled]")
    rep.check(held == ['A run is being prepared.', True, True, False, True], 'nothing else gets the controller meanwhile, and Stop works', held)
    await click(p, '#rbConnBtn')
    rep.check(await c.js('Studio.session.bridge.connected') and 'writes the record' in await c.js(BANNER), 'the bridge is not disconnected meanwhile', await c.js(BANNER))
    up = await c.js("Studio.sdUploadFiles([{ name: 'x.pat', bytes: new Uint8Array(10) }])")
    rep.check(up == {'done': 0, 'failed': 1}, 'and no upload starts', up)
    await c.js("document.getElementById('remoteEnterBtn').click(); true")
    rep.check(await c.wait(BANNER + ".includes('being prepared')", 5) and not await c.js('Studio.remote.on'), 'nor the remote control', await c.js(BANNER))
    await c.js("Studio.setDockView('scope'); true")
    await click(p, '#btnStopDock')
    rep.check(await c.wait('window.res === null') and 'Stop was pressed' in await c.js(ALERT), 'a Stop cancels the start', await c.js(ALERT))
    rep.check(await c.run_id() == was and not await c.js(f'{SIM}.displayActive') and await c.js('!window.sent.includes(0x08)'), 'no trial was sent')
    rep.check(await c.js("!Studio.bench.held && !document.getElementById('stripAllOn').disabled"), 'and the controller is free')

    print('\n== what is run or recorded changes while it is prepared ==')
    for what, change, want in (
            ('the genotype', "(()=>{ const e = document.getElementById('mGeno'); const v = e.value; e.value = ''; window.undo = () => { e.value = v; }; })()", 'enotype'),
            ('the protocol', "(()=>{ const d = Studio.currentDoc.experiment._doc; d.set('note', 'new'); window.undo = () => d.delete('note'); })()", 'protocol was changed')):
        await start('true')
        await c.wait('window.sent.length > 2')
        await c.js(change + '; true')
        rep.check(await c.wait('window.res === null') and want in await c.js(ALERT), f'{what}: no run', await c.js(ALERT))
        await c.js('window.undo(); true')
    rep.check(await c.run_id() == was, 'and no log was begun')
    r = await c.js("Studio.sdUploadFiles([{ name: 'x.pat', bytes: new Uint8Array(10) }], 'check', Studio.session.connectionCount - 1)")
    rep.check(r == {'done': 0, 'failed': 1} and 'connected again' in await c.js(BANNER), 'files chosen for another connection are not written', [r, await c.js(BANNER)])

    print('\n== Stop while All on reads the mode ==')
    await c.wait('!Studio.bench.blocked()')
    ON, MODE = "G6Wire.encodeAllOn(1).opcode", "G6Wire.encodeGetOperatingMode().opcode"
    arm = f"window.sent = []; window.before = (q) => {{ if (q.opcode === {MODE}) {{ window.before = null; window.stopped = Studio.doStop(); }} }}; "
    await c.js(arm + 'Studio.bench.allOn().then(() => window.stopped).then(() => true)')
    got = await c.js(f"[window.sent.includes({ON}), {SIM}.displayActive, document.getElementById('stripNotice').textContent]")
    rep.check(got[:2] == [False, False], 'All on does not follow the Stop', got)
    await c.js('Studio.bench.allOn().then(() => true)')
    rep.check(await c.js(f'{SIM}.displayActive'), 'the next All on works')
    await c.js(arm + "document.querySelector('#stripRange [data-range=\"4\"]').click(); true")
    await c.wait("window.stopped && !window.before && !Studio.bench.blocked()")
    await asyncio.sleep(0.5)
    got = await c.js(f"[window.sent.includes({ON}), {SIM}.displayActive, Studio.bench.state.allOn]")
    rep.check(got == [False, False, False], 'nor does another range', got)

    print('\n== Stop while a rig that was picked is applied ==')
    await c.js("document.getElementById('sessionRig').value = 'cshl_g6_2x10_ball'; document.getElementById('sessionRig').dispatchEvent(new Event('change')); window.sent = []; true")
    rep.check(await c.wait('Studio.rigApply.busy'), 'the rig is being applied')
    await c.js('Studio.doStop(); true')
    await c.wait('!Studio.rigApply.busy')
    await asyncio.sleep(0.5)
    await c.js('Studio.bench.readOutputs().then(() => true)')
    log = await c.js('Studio.bench.log.text()')
    rep.check(await c.js('Studio.bench.state.aoMv') == 0 and 'not applied further' in log, 'its 5 V at Analog Out do not come behind the Stop', [await c.js('Studio.bench.state.aoMv'), log[-500:]])
    await c.js("document.getElementById('sessionRig').value = 'cshl_g6_2x10'; document.getElementById('sessionRig').dispatchEvent(new Event('change')); true")
    await c.wait('!Studio.rigApply.busy')
    await c.js('window.slow = 0; true')

    print('\n== another mode after the check ==')
    await c.js("window.before = (q) => { if (q.opcode === G6Wire.encodeGetPanelInventory().opcode) window.G6SimController.handle(Uint8Array.from([2, 0x1b, 3])); }; true")
    await start()
    rep.check(await c.wait('window.res === null') and 'reports custom' in await c.js(ALERT), 'custom settings that come in the last moment are seen', await c.js(ALERT))
    await c.js("window.before = null; document.querySelector('#stripMode [data-mode=standard]').click(); true")
    await c.wait("Studio.bench.state.mode && !Studio.bench.state.mode.custom && !Studio.bench.blocked()")

    print('\n== a card that is not listed ==')
    await c.js("window.before = (q) => { if (q.opcode === G6Wire.encodeGetFileCount().opcode) throw new Error('lost'); }; Studio.sdRefresh().then(() => Studio.updateRunGate()); true")
    warn = "document.getElementById('runPatWarn').innerText"
    rep.check(await c.wait(warn + ".includes('was not listed')"), 'the page says so', await c.js(warn))
    await start()
    rep.check(await c.wait('window.res === null') and 'was not listed' in await c.js(ALERT), 'a run is refused', await c.js(ALERT))
    await c.js('window.before = null; true')
    was = await c.run_id()
    await start()
    log = await c.ended(was)
    rep.check(bool(log) and log['summary']['outcome'] == 'COMPLETED', 'the next one lists the card again, and runs', log and log['summary'])

    print('\n== names on the card, an upload whose first reading fails ==')
    got = await c.js("(()=>{ const was = Studio.bench.state.names; Studio.onSdListing(['001_constructor.pat', '002_toString.pat', '003_toString.pat', '004___proto__.pat']);"
                     " const m = Studio.patternSet; const r = [m.patterns.constructor.index, m.duplicates.toString.length, Object.keys(m.patterns).length, Studio.patternDuplicates('valueOf')]; Studio.onSdListing(was); return r; })()")
    rep.check(got == [1, 2, 3, None], 'a file may be named like a property of every object', got)
    await c.js("window.before = (q) => { if (q.opcode === G6Wire.encodeGetOperatingMode().opcode) throw new Error('lost'); }; true")
    up = await c.js("Studio.sdUploadFiles([{ name: 'x.pat', bytes: new Uint8Array(10) }])")
    await c.js('window.before = null; true')
    rep.check(up == {'done': 0, 'failed': 1} and 'nothing was written' in await c.js('Studio.bench.log.text()'), 'the log says why no file was uploaded', up)
    await c.wait('!Studio.bench.state.modeBad')

    print('\n== the log of a run that is not closed ==')
    was = await c.run_id()
    await start('true')
    await c.wait(f'Studio.session.running && {SIM}.displayActive')
    rep.check(await c.js("document.getElementById('btnLogPush').disabled && document.getElementById('btnLogSave').disabled"), 'Save and Push wait for it')
    await c.js('Studio.commitRunLogNow(); true')
    rep.check('still being written' in await c.js(BANNER) and await c.js('Studio.session.bridge.logging'), 'a push is refused', await c.js(BANNER))

    print('\n== the last Stop is refused ==')
    await c.js("window.G6SimController.setting('stop-fault 0 1'); true")
    log = await c.ended(was)
    z = log['meta']['controller_end']
    await c.js("window.G6SimController.setting('stop-fault 0 0'); true")
    rep.check(z['stop_confirmed'] is False and [x['command'] for x in z['refused']] == ['stopDisplay'] and z['refused'][0]['status'], 'the record holds it with its status', z['refused'])
    rep.check(await c.js("!document.getElementById('btnLogPush').disabled && !document.getElementById('btnLogSave').disabled"), 'Save and Push work now')
    await c.js('Studio.doStop(); true')

    print('\n== the bridge goes away when the last trial is over ==')
    for what, when in (('the last Stop', "q.opcode === G6Wire.encodeStop().opcode"), ('the closing of the record', "!Studio.session.running && q.opcode === G6Wire.encodeGetMetronome().opcode")):
        await c.wait(f'Studio.session.bridge.connected && !Studio.bench.blocked() && !{SIM}.displayActive')
        was = await c.run_id()
        await c.js("document.getElementById('runAlertClose').click(); true")
        await start('true')
        await c.wait('Studio.session.running')
        await c.js("window.before = (q) => { if (%s) { window.before = null; Studio.session.bridge._ws.close(); return new Promise((r) => setTimeout(r, 300)); } }; true" % when)
        log = await c.ended(was)
        rep.check(bool(log) and log['summary']['outcome'] == 'BRIDGE_LOST' and await c.js('!!window.res.bridgeLost') and 'bridge was lost' in await c.js(ALERT),
                  f'{what}: the run is not a clean one', [log and log['summary'], await c.js(ALERT)])
        await click(p, '#rbConnBtn')
    await c.wait(f'Studio.session.bridge.connected && !Studio.bench.blocked() && !{SIM}.displayActive')
    was = await c.run_id()
    await c.js("document.getElementById('runAlertClose').click(); true")
    await start('true')
    await c.wait('Studio.session.running')
    await c.js("(()=>{ const w = Studio.session.bridge._ws; const send = w.send; w.send = function (t) {"
               " if (/log_control/.test(t) && /false/.test(t)) { setTimeout(() => w.close(), 400); return; } return send.call(this, t); }; return true; })()")
    log = await c.ended(was)
    rep.check(bool(log) and log['summary']['outcome'] == 'BRIDGE_LOST', 'nor one whose file was not confirmed to be closed', log and log['summary'])
    await click(p, '#rbConnBtn')
    await c.wait(f'Studio.session.bridge.connected && !Studio.bench.blocked() && !{SIM}.displayActive')
    was = await c.run_id()
    await start('true')
    await c.wait('Studio.session.running && Studio.activeRunLog.bridgeFile')
    await c.js("Studio.activeRunLog.bridgeFile = 'another.jsonl'; true")
    log = await c.ended(was)
    rep.check(bool(log) and log['summary']['outcome'] == 'BRIDGE_LOST', 'nor one for which the bridge closed another file', log and log['summary'])
    await click(p, '#rbConnBtn')
    await c.wait('!Studio.session.bridge.connected')
    rep.check(await c.js("Studio.session.bridge._handlers.status.size") < 12, 'the closed runs do not watch the bridge any more', await c.js("Studio.session.bridge._handlers.status.size"))
    await click(p, '#rbConnBtn')

    print('\n== a recorded run without its bridge ==')
    await c.wait('Studio.session.bridge.connected')
    await click(p, '#rbConnBtn')
    await c.wait('!Studio.session.bridge.connected')
    await set_value(p, '#rigBridgeUrl', f'ws://127.0.0.1:{free_port()}')
    await c.wait(f'!{SIM}.displayActive')
    was = await c.run_id()
    await start('true')
    rep.check(await c.wait('window.res && ' + CLOSED), 'it ends at once')
    got = await c.js("[Studio.activeRunLog.summary.outcome, window.res.completed, window.sent.includes(0x08), Studio.bench.held]")
    rep.check(got == ['NOT_STARTED', False, False, ''] and 'bridge is not connected' in await c.js(ALERT), 'no trial is shown, and the page says why', [got, await c.js(ALERT)])
    rep.check(await c.js("document.getElementById('btnLogPush').disabled"), 'and there is nothing to push')

    print('\n== runtime variables ==')
    await c.js("document.getElementById('runAlertClose').click(); Studio.session.bridge.disconnect(); true")
    rate = PROTOCOL.replace('experiment:\n', 'variables:\n  speed: &speed 20\nruntime_controls:\n  speed:\n    type: number\n    minimum: 1\n    maximum: 50\nexperiment:\n', 1).replace('frame_rate: 20', 'frame_rate: *speed').replace('repetitions: 1', 'repetitions: 2')
    await c.load(rate)
    was = await c.run_id()
    await start()
    await c.wait("Studio.session.running && Studio.runtimeControlSession && window.sent.includes(0x08)")
    await c.js("Studio.runtimeControlSession.stageApply({ speed: 40 }, { operator: 'smoke', reason: 'check' }); true")
    log = await c.ended(was)
    rep.check(bool(log) and 'speed' in json.dumps(log['meta'].get('runtime_controls')), 'the run has them', log and log['meta'].get('runtime_controls'))
    rep.check('"speed": 40' in json.dumps(log['events']), 'and a new value is used at the next trial')

    print('\n== Stop while the page connects ==')
    await c.load(PROTOCOL.replace('cshl_g6_2x10.yaml', 'cshl_g6_2x10_ball.yaml'))
    await c.js("Studio.session.disconnect().then(() => true)")
    await c.js("window.slow = 40; window.before = (q) => { if (q.opcode === G6Wire.encodeGetPanelInventory().opcode && !window.once) { window.once = 1; Studio.doStop(); } }; true")
    await click(p, '#connectBtn')
    await c.wait('Studio.bench.ready', 25)
    await c.js('window.before = null; window.slow = 0; true')
    log = await c.js("Studio.bench.log.text()")
    rep.check('not completed (Stop was pressed)' in log and await c.js('Studio.bench.state.aoMv') == 0, 'the outputs of the rig are not switched on behind it', [await c.js('Studio.bench.state.aoMv'), log[-600:]])
    errors = [e for e in c.errors() if 'WebSocket connection' not in e]  # the bridge that is not there
    rep.check(not errors, 'no console errors', errors)

    print('\n== the simulator does not load ==')
    await p.send('Network.enable', {})
    await p.send('Network.setBlockedURLs', {'urls': ['*arena-sim-page.js*']})
    await p.goto(f'{c.base}/g6_studio.html?sim=1', 1.5)
    await c.wait('window.Studio')
    rep.check(await c.js('Studio.session === null') and 'did not load' in await c.js("document.getElementById('simBanner').textContent"), 'no real port can be opened in its place')

    print('\n== the list of rigs does not load ==')
    await p.send('Network.setBlockedURLs', {'urls': ['*configs/rigs/index.json*']})
    await c.open('&rig=cshl_g6_2x10_ball', bridge=False, connect=False)
    rep.check('rig=cshl_g6_2x10_ball' in await c.js('location.search'), 'the rig of the address stays in it')
    rep.check(await c.wait("document.getElementById('runPatWarn').innerText.includes('list of rigs was not read')"), 'a protocol without a mode does not run: the bench may be a 2P rig', await c.js("document.getElementById('runPatWarn').innerText"))
    await c.load(with_controller('  mode: standard'))
    rep.check(await c.js("!document.getElementById('runPatWarn').innerText.includes('list of rigs')"), 'one with a mode is not stopped by it')
    await p.send('Network.setBlockedURLs', {'urls': []})


async def loop(c):
    """A closed loop: FicTrac frames over UDP, through the bridge, to the display."""
    import math
    import socket
    import threading
    p, rep = c.p, c.rep
    await p.size(1440, 900)
    plug = ('plugins:\n  - name: "fictrac"\n    type: "class"\n    matlab:\n      class: "FicTracPlugin"\n    config:\n      fictrac_port: %d\n' % c.udp)
    trial = '''  - name: "%s"
    commands:
      - type: "controller"
        command_name: "trialParams"
        pattern: "%s"
        pattern_ID: %d
        duration: 1
        mode: 3
        frame_index: 0
        frame_rate: 0
        gain: 0
      - type: "plugin"
        plugin_name: "fictrac"
        command_name: "startClosedLoop"
      - type: "wait"
        duration: 1
      - type: "plugin"
        plugin_name: "fictrac"
        command_name: "stopClosedLoop"
      - type: "plugin"
        plugin_name: "fictrac"
        command_name: "disconnect"
'''
    text = PROTOCOL.replace('experiment:\n', plug + 'experiment:\n', 1)
    text = text[:text.index('conditions:\n')].replace('repetitions: 1', 'repetitions: 4') + 'conditions:\n' + trial % ('grating', 'grating_20px', 1) + trial % ('bar_fast', 'bar_4px', 2)
    stop = threading.Event()

    def fictrac():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        n = 0
        while not stop.wait(0.01):
            n += 1
            v = [0.0] * 25
            v[0], v[16], v[22], v[21] = n, (n * 0.05) % (2 * math.pi), n, n * 10
            s.sendto(('FT, ' + ', '.join(str(x) for x in v) + '\n').encode(), ('127.0.0.1', c.udp))
    sender = threading.Thread(target=fictrac, daemon=True)
    sender.start()
    try:
        await c.open(protocol=text)
        await c.details()
        await c.wait("!document.getElementById('btnRunExp').disabled")
        await c.js("(()=>{ window.per = []; Studio.session.on('runstatus', (s) => { if (s.phase === 'step-start') window.per[s.index] = 0; window.step = s.phase === 'step-start' ? s.index : window.step; });"
                   " Studio.session.bridge.on('applied', () => { if (Studio.session.running) window.per[window.step]++; }); return true; })()")

        def told():  # the end of the run in the bridge's file
            f = [e for e in events(c.files()[-1], 'runner') if e.get('phase') == 'sequence-complete']
            return [f[-1]['summary']['errors'] if f else None, len(events(c.files()[-1], 'g6_run_end'))]
        was = await c.run_id()
        await click(p, '#btnRunExp')
        log = await c.ended(was)
        stats = await c.js('Studio.session.bridge.stats')
        rep.check(bool(log) and log['summary']['outcome'] == 'COMPLETED' and stats['applied'] > 100, 'eight short closed-loop trials complete', [log and log['summary'], stats])
        z = log['meta']['controller_end']
        rep.check(z['refused_count'] == 0 and z['unanswered_count'] == 0, 'with no refused frame at the changes of trial', z['refused'])
        per = await c.js('window.per')
        rep.check(len(per) == 8 and min(per) > 10, 'frames move the pattern in each of them', per)
        rep.check(await c.js('Studio.session.bridge.connected') and told() == [0, 1], 'the `disconnect` of the protocol leaves the record open to its end', told())

        print('\n== frames that the controller refuses ==')
        was = await c.run_id()
        await click(p, '#btnRunExp')
        await c.wait('Studio.session.running && Studio.session.bridge.apply')
        # Two positions beyond the pattern. (Three within the window of the fault detector end a run.)
        await c.js("(()=>{ const s = Studio.session; const send = s.constructor.prototype.send; let n = 0; const F = G6Wire.encodeSetFramePosition(0).opcode;"
                   " s.send = function (q, o) { return q.opcode === F && n++ < 2 ? send.call(this, G6Wire.encodeSetFramePosition(60000), o) : send.call(this, q, o); }; return true; })()")
        log = await c.ended(was)
        z = log['meta']['controller_end']
        rep.check(z['refused_count'] == 2 and len(z['refused']) == 1 and z['refused'][0]['count'] == 2 and z['refused'][0]['status'], 'are counted in the record', z['refused'])
        rep.check(z['result'] == 'finished with 2 errors' and log['summary']['outcome'] == 'ERRORED', 'and the run is not a clean one', [z['result'], log['summary']])
        rep.check(told() == [2, 1], 'the file of the bridge says the same', told())

        print('\n== the last frame is refused behind the final Stop ==')
        was = await c.run_id()
        await c.js("(()=>{ const s = Studio.session; const send = s.constructor.prototype.send; const F = G6Wire.encodeSetFramePosition(0).opcode; let held = false;"
                   " s.send = async function (q, o) { if (q.opcode !== F || held || window.step !== 7 || !window.per[7]) return send.call(this, q, o);"
                   " held = true; while (s.running) await new Promise((r) => setTimeout(r, 5)); return send.call(this, G6Wire.encodeSetFramePosition(60000), o); }; window.per = []; window.step = 0; return true; })()")
        await click(p, '#btnRunExp')
        log = await c.ended(was)
        z = log['meta']['controller_end']
        rep.check(z['refused_count'] == 1 and log['summary']['outcome'] == 'ERRORED' and log['summary']['errors'] == 1, 'it is an error of the run', [z['refused'], log['summary']])
        rep.check(told() == [1, 1], 'in the file of the bridge too', told())

        print('\n== the third failure comes behind the final Stop ==')
        was = await c.run_id()
        await c.js("(()=>{ const s = Studio.session; const send = s.constructor.prototype.send; const F = G6Wire.encodeSetFramePosition(0).opcode; let n = 0;"
                   " s.send = async function (q, o) { if (q.opcode !== F || n > 2 || window.step !== 7 || !(window.per[7] > 5)) return send.call(this, q, o);"
                   " if (++n === 3) while (s.running) await new Promise((r) => setTimeout(r, 5)); return send.call(this, G6Wire.encodeSetFramePosition(60000), o); };"
                   " window.per = []; window.step = 0; Studio._lastPostmortem = null; return true; })()")
        await click(p, '#btnRunExp')
        log = await c.ended(was, 60)
        rep.check(bool(log) and log['summary']['outcome'] == 'CONTROLLER_FAULT' and await c.js('!!Studio._lastPostmortem'), 'it is a controller fault, and the controller is examined', log and log['summary'])
    finally:
        stop.set()
    rep.check(not c.errors(), 'no console errors', c.errors())


async def repo(c):
    """Saving a protocol to a repository, and the log of a run. GitHub is replaced in the page."""
    p, rep = c.p, c.rep
    await p.size(1440, 900)
    await c.open()
    await c.details()
    await c.js("""(() => {
        for (const [k, v] of [['gh_repo', 'lab/data'], ['gh_direct', '1'], ['bench_id', 'bench9']]) localStorage.setItem('g6studio_' + k, v);
        sessionStorage.setItem('g6studio_gh_pat', 'not-a-token');
        document.body.classList.add('ghauth'); Studio.advanced = true;
        window.puts = []; window.local = 0; window.there = 404;
        HTMLAnchorElement.prototype.click = function () { window.local++; };
        const real = window.fetch;
        const say = (status, data) => new Response(JSON.stringify(data), { status });
        window.fetch = async (url, init) => {
            url = String(url);
            if (!url.startsWith('https://api.github.com/')) return real(url, init);
            if (init && init.method === 'PUT') { const b = JSON.parse(init.body); window.puts.push({ path: decodeURIComponent(url.split('/contents/')[1]), sha: b.sha || null }); return say(201, {}); }
            if (/\\/repos\\/lab\\/data$/.test(url)) return say(200, { default_branch: 'main' });
            return window.there === 200 ? say(200, { sha: 'OLD' }) : say(window.there, { message: 'no' });
        };
        return true; })()""")
    for what, there, puts, local in (('a new file', 404, [{'path': 'protocols/bench9/smoke.yaml', 'sha': None}], 0),
                                     ('a file that is there, after the question', 200, [{'path': 'protocols/bench9/smoke.yaml', 'sha': 'OLD'}], 0),
                                     ('GitHub does not say whether it is there', 503, [], 1)):
        await c.js(f"window.puts = []; window.local = 0; window.there = {there}; Studio.saveCurrent(); true")
        ok = await c.wait('window.puts.length + window.local === 1')
        await asyncio.sleep(0.3)
        got = await c.js('[window.puts, window.local]')
        rep.check(bool(ok) and got == [puts, local], f'save: {what}', got)

    print('\n== the log of a run ==')
    await c.js('window.puts = []; window.there = 404; true')
    await c.wait("!document.getElementById('btnRunExp').disabled")
    was = await c.run_id()
    await click(p, '#btnRunExp')
    log = await c.ended(was)
    rep.check(bool(log) and await c.wait('window.puts.length === 1'), 'a clean recorded run is committed')
    path = (await c.js('window.puts'))[0]['path']
    rep.check(path.startswith('runlogs/bench9/') and log['meta']['run_id'] in path, 'under its name', path)
    await c.wait("getComputedStyle(document.getElementById('rlUploadOverlay')).display === 'none'", 6)
    await c.js("window.puts = []; Studio.activeRunLog.meta.run_id = 'another'; Studio.commitRunLogNow(); true")
    msg = "document.getElementById('rlUploadMsg').textContent"
    rep.check(await c.wait(msg + ".includes('served the log of the run')") and await c.js('window.puts.length') == 0, 'the file of another run is not', await c.js(msg))
    await c.js("Studio.session.bridge.exportLog = async () => ({ name: Studio.activeRunLog.bridgeFile, content: ['one', 'another'].map((r) => JSON.stringify({ event: 'run_metadata', run_id: r })).join('\\n') }); Studio.commitRunLogNow(); true")
    rep.check(await c.wait(msg + ".includes('all runs into one file')") and await c.js('window.puts.length') == 0, 'nor one that holds several runs', await c.js(msg))
    rep.check(not c.errors(), 'no console errors', c.errors())


async def patterns(c):
    """The Patterns tool of the Console, and the rail that opens the tools."""
    p, rep = c.p, c.rep
    await p.size(1440, 820)
    await c.open()
    await click(p, '[data-mode=console]')
    await c.js("""(() => { window.saved = []; Studio.saveFile = (d, name) => window.saved.push([name, d.length, d[0], d[1]]);
        window.asked = []; window.answer = false; window.confirm = (t) => { window.asked.push(t); return window.answer; }; return true; })()""")
    notice = "document.getElementById('stripNotice').textContent"
    LIST = "[...document.querySelectorAll('#patList tr')].map((t) => t.innerText.replace(/\\s+/g, ' ').trim())"
    SUB = "document.querySelector('[data-tool=patterns] .con-sub').textContent"
    FACTS = "document.getElementById('patFacts').textContent"
    WARN = "document.getElementById('patWarn').textContent"
    LIT = ("(()=>{ const v = document.getElementById('patView'); const d = v.getContext('2d').getImageData(0, 0, v.width, v.height).data;"
           " let n = 0; for (let i = 0; i < d.length; i += 4) n += d[i] + d[i + 1] + d[i + 2] > 60; return n; })()")

    def pick(i):
        return click(p, f'#patList tr[data-index="{i}"] [data-act=pick]')

    async def free():
        await c.wait("!Studio.bench.blocked() && !document.getElementById('patZip').disabled")

    print('\n== the list ==')
    await free()
    got = await c.js(LIST)
    rep.check(len(got) == 4 and got[1].startswith('2 002_bar_4px.pat 16 GS16 ↓'), 'one row per file, with frames and levels', got)
    rep.check([' old ' in r for r in got] == [False, False, True, False], 'the old file is marked', got)
    rep.check(await c.js(SUB) == 'card · 4 files', 'the rail says how many', await c.js(SUB))
    rep.check(await c.js("document.body.scrollWidth <= innerWidth && document.getElementById('consoleView').scrollHeight <= document.getElementById('consoleView').clientHeight"), 'the Console fits its window')

    print('\n== the selected pattern ==')
    await pick(2)
    # A bar of 4 columns in every 64: 12 or 16 lit columns of 40 pixels, by the frame.
    rep.check(await c.wait(f'[480, 640].includes({LIT})'), 'its preview is read from the card and drawn', [await c.js(LIT), await c.js(WARN)])
    text = await c.js(FACTS)
    rep.check('16 frames · GS16 · 2 × 10 panels' in text and 'stored range 2 (1/4)' in text, 'with what it holds', text)
    await p.shot(f'{c.out}/patterns.jpg')
    await pick(3)
    rep.check(await c.wait(FACTS + ".includes('stores a duty (128) and no range')"), 'an old file says that it stores a duty', await c.js(FACTS))
    await pick(4)
    rep.check(await c.wait("document.getElementById('patView').height === 80") and 'Only panel rows 1 to 2' in await c.js(WARN), 'a taller one is drawn whole, and warned about', await c.js(WARN))
    await click(p, '#stripAllOn')
    await c.wait(f'{SIM}.displayActive')
    await free()
    await pick(1)
    rep.check(await c.wait(WARN + ".includes('No preview while the display is on')") and await c.js(f'{SIM}.displayActive') and '20 frames' in await c.js(FACTS),
              'while the display is on there is no preview, and it stays on', await c.js(WARN))
    await click(p, '#stripAllOff')
    await c.wait(f'!{SIM}.displayActive')
    await free()
    rep.check(await c.js(LIT) == 0, 'nothing is read by itself after All off')
    await pick(1)
    rep.check(await c.wait(LIT + ' > 3000') and await c.js(WARN) == '', 'the next click reads it', await c.js(WARN))

    print('\n== download ==')
    await click(p, '#stripAllOn')
    await c.wait(f'{SIM}.displayActive')
    await free()
    await click(p, '#patList tr[data-index="2"] [data-act=save]')
    size = await c.js('Studio.bench.state.infos.get(2).fileSize')
    rep.check(await c.wait('window.saved.length === 1') and (await c.js('window.saved'))[0][:2] == ['002_bar_4px.pat', size], 'one pattern', await c.js('window.saved'))
    rep.check(await c.js(f'!{SIM}.displayActive'), 'the display went dark for it')
    await free()
    await click(p, '#patZip')
    rep.check(await c.wait('window.saved.length === 2') and (await c.js('window.saved'))[1][2:] == [0x50, 0x4b], 'the whole card as ZIP', await c.js('window.saved'))
    rep.check(await c.wait(notice + ".startsWith('Read sd_card.zip')"), 'the strip says so', await c.js(notice))

    print('\n== during a run ==')
    await free()
    await c.js("(()=>{ window.reads = 0; const r = Studio.session.readPatternFile.bind(Studio.session); Studio.session.readPatternFile = (...a) => { window.reads++; return r(...a); }; return true; })()")
    await click(p, '[data-mode=run]')
    await click(p, '#btnTestExp')
    await c.wait('Studio.session.running')
    await c.js("Studio.bench.state.mode.running = false; Studio.bench.state.allOn = false; document.querySelector('#patList tr[data-index=\"4\"] [data-act=pick]').click(); true")  # as between two trials
    rep.check('A run is active' in await c.js(WARN) and await c.js('window.reads') == 0 and '8 frames' in await c.js(FACTS), 'no file is read for a preview, also not between two trials',
              [await c.js(WARN), await c.js('window.reads')])
    await c.ended('')
    await click(p, '[data-mode=console]')
    await free()
    await pick(4)
    rep.check(await c.wait(LIT + ' > 0') and await c.js('window.reads') == 1, 'after the run a click reads it', await c.js(WARN))

    print('\n== delete ==')
    await free()
    DEL = "document.querySelector('#patList tr[data-index=\"2\"] [data-act=delete]')"
    await c.js('Studio.advanced = false; Studio.applyModeGating(); true')
    rep.check(await c.js(DEL + '.offsetWidth') == 0, 'locked: no × on the page')
    await c.js(DEL + '.click(); true')
    rep.check('unlock Advanced' in await c.js(notice) and await c.js('window.asked.length') == 0, 'nor does it work', await c.js(notice))
    await c.js('Studio.advanced = true; Studio.applyModeGating(); true')
    await pick(3)
    await c.wait(LIT + ' > 0')
    await free()
    await click(p, '#patList tr[data-index="2"] [data-act=delete]')
    rep.check('002_bar_4px.pat' in (await c.js('window.asked'))[0] and await c.js('Studio.bench.state.names.length') == 4, 'it asks first, and a No deletes nothing', await c.js('window.asked'))
    await c.js('window.answer = true; true')
    await click(p, '#patList tr[data-index="2"] [data-act=delete]')
    rep.check(await c.wait("document.querySelectorAll('#patList tr').length === 3"), 'a Yes deletes it', await c.js(notice))
    rep.check(await c.wait("document.querySelector('#patList tr.sel').innerText.includes('003_old_duty_file.pat')") and await c.js("document.querySelector('#patList tr.sel').dataset.index") == '2',
              'the selection follows its file to the new number', await c.js(LIST))
    rep.check(await c.wait(notice + ".startsWith('Deleted 002')"), 'the strip says so', await c.js(notice))
    await free()
    await c.js("window.G6SimController.handle(Uint8Array.from([3, 0x86, 1, 0])); true")  # the card changes behind the page
    await c.js('window.saved = []; true')
    await click(p, '#patList tr[data-index="2"] [data-act=save]')
    rep.check(await c.wait(notice + ".includes('number 2 on the card is now')") and await c.js('window.saved.length') == 0, 'a file with another number by now is not downloaded under the old name', await c.js(notice))
    await free()
    await pick(1)
    rep.check(await c.wait(WARN + ".includes('number 1 on the card is now')") and await c.js(LIT) == 0, 'nor shown', await c.js(WARN))
    await free()
    await click(p, '#patList tr[data-index="2"] [data-act=delete]')
    rep.check(await c.wait(notice + ".includes('Not deleted: number 2')"), 'a file with another number by now is not deleted', await c.js(notice))
    got = await c.js(LIST)
    rep.check(len(got) == 2 and '003_old' in got[0] and '004_tall' in got[1], 'and the card is listed again', got)

    print('\n== add ==')
    await free()
    await click(p, '#patAdd summary')
    await p.shot(f'{c.out}/patterns-add.jpg')
    await click(p, '#patAdd [data-from=library][data-what=file]')
    rep.check('Sign in to GitHub' in await c.js(BANNER) and not await c.js("document.getElementById('patAdd').open"), 'the library asks for the sign-in', await c.js(BANNER))
    made = os.path.join(c.logs, 'made.pat')
    with open(made, 'wb') as f:
        f.write(bytes(await c.js("Array.from(G6SimCard.patterns(PatEncoder, 2, 10)[1].bytes)")))
    await click(p, '#patAdd summary')
    await click(p, '#patAdd [data-from=local][data-what=file]')
    doc = await p.send('DOM.getDocument', {})
    node = await p.send('DOM.querySelector', {'nodeId': doc['root']['nodeId'], 'selector': '#upFiles'})
    await p.send('DOM.setFileInputFiles', {'nodeId': node['nodeId'], 'files': [made]})
    rep.check(await c.wait("document.querySelectorAll('#patList tr').length === 3") and any('made.pat 16 GS16' in r for r in await c.wait(LIST + ".every((r) => /GS/.test(r)) && " + LIST)),
              'a local file is written to the card and listed', await c.js(LIST))

    print('\n== the rail ==')
    await free()
    await click(p, '[data-panel=patterns] .con-x')
    rep.check(await c.js("document.querySelector('[data-panel=patterns]').hidden && !document.getElementById('conEmpty').hidden"), 'a closed tool leaves room, and the page says what to do')
    await c.open(bridge=False, protocol=None, connect=False)
    await click(p, '[data-mode=console]')
    rep.check(await c.js("document.querySelector('[data-panel=patterns]').hidden"), 'the page remembers it')
    await click(p, '[data-tool=patterns]')
    rep.check(await c.js("!document.querySelector('[data-panel=patterns]').hidden && document.querySelector('[data-tool=patterns]').getAttribute('aria-pressed') === 'true'"), 'the rail opens it again')
    rep.check(await c.js(SUB) == '—' and await c.js("document.getElementById('patZip').disabled && document.getElementById('patAdd').inert"), 'without a controller its buttons are off')
    await c.js("document.getElementById('conGrip').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp' })); true")
    rep.check(await c.js("document.getElementById('cLog').offsetHeight === 69 && localStorage.getItem('g6studio_console_log_h') === '69'"), 'the grip changes the height of the log',
              await c.js("document.getElementById('cLog').offsetHeight"))
    await p.size(390, 800)
    rep.check(await c.js('document.documentElement.scrollWidth <= innerWidth'), 'nothing is cut off at phone width', await c.js('document.documentElement.scrollWidth'))
    await p.shot(f'{c.out}/patterns-phone.jpg')
    rep.check(not c.errors(), 'no console errors', c.errors())


PARTS = {'patterns': patterns, 'races': races, 'loop': loop, 'page': page, 'power': power, 'strip': strip, 'runs': runs, 'refusals': refusals, 'repo': repo, 'remote': remote}


async def run(args):
    """One part, in a browser of its own and with a bridge of its own."""
    rep = Report()
    out = args.out or tempfile.mkdtemp(prefix='g6-studio-smoke-')
    os.makedirs(out, exist_ok=True)
    port, ws, udp = free_port(), free_port(), free_port()
    profile = tempfile.mkdtemp(prefix='g6-studio-smoke-chrome-')
    logs = tempfile.mkdtemp(prefix='g6-studio-smoke-logs-')
    server = b = bridge = None
    try:
        server = serve(REPO, port)
        with open(os.path.join(out, args.part + '-bridge.txt'), 'w', encoding='utf-8') as f:
            bridge = subprocess.Popen([sys.executable, os.path.join(REPO, 'scripts', 'studio-smoke', 'relay_gateway.py'),
                                       *(['--record', 'mcap'] if args.part == 'remote' else []), '--ws-port', str(ws), '--in-port', str(udp), '--log-dir', logs],
                                      stdout=f, stderr=subprocess.STDOUT)
        b, p = await open_page(find_chrome(args.chrome), free_port(), profile)
        p.page_errors = lambda: [e for e in p.errors if not any(s in e for s in IGNORE_ERR)]
        try:
            await PARTS[args.part](Ctx(p, rep, f'http://127.0.0.1:{port}', out, ws, logs, udp))
        except BaseException:
            print('  console:', p.errors[:5])
            await p.shot(f'{out}/{args.part}-failed.jpg')
            raise
    finally:
        if b:
            b.close()
        if bridge:
            bridge.terminate()
            bridge.wait()
        if server:
            server.shutdown()
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(logs, ignore_errors=True)
    bad = len(rep.failures) + len(G.CLICKS_FAILED)
    print(f'\n=== {args.part}: {rep.n - len(rep.failures)} of {rep.n} checks passed'
          + (f', {len(G.CLICKS_FAILED)} click(s) failed' if G.CLICKS_FAILED else '') + f' · screenshots in {out}')
    return 1 if bad else 0


def run_all(args):
    """Every part at the same time; the output part by part."""
    out = args.out or tempfile.mkdtemp(prefix='g6-studio-smoke-')
    extra = ['--chrome', args.chrome] if args.chrome else []
    parts = [(n, subprocess.Popen([sys.executable, os.path.abspath(__file__), '--part', n, '--out', out, *extra],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)) for n in PARTS]
    bad = []
    for n, proc in parts:
        print(f'\n######## {n}\n' + proc.communicate()[0])
        if proc.returncode:
            bad.append(n)
    print('=== All parts ===\n' + ('FAILED: ' + ', '.join(bad) if bad else 'passed') + f' · screenshots in {out}')
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--out', help='screenshot directory (default: a new temp dir)')
    ap.add_argument('--chrome', help='Chrome/Edge executable (default: auto-detect or $CHROME)')
    ap.add_argument('--part', choices=list(PARTS), help='only this part (default: all of them, at the same time)')
    args = ap.parse_args()
    sys.exit(asyncio.run(run(args)) if args.part else run_all(args))


if __name__ == '__main__':
    main()
