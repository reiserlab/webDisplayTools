#!/usr/bin/env python3
"""G6 Studio browser check: every part of g6_studio.html against the simulated controller.

    pixi run python scripts/studio-smoke/g6_studio_smoke.py
    pixi run python scripts/studio-smoke/g6_studio_smoke.py --out /some/dir   # keep screenshots there

Serves the repo on a free localhost port, opens `g6_studio.html?sim=1` in a throwaway
headless Chrome/Edge profile and works through the feature table
(docs/development/g6-studio-feature-table.md): connect, status line, mode, range, all on,
test frame, patterns, every output, the inputs, panels, the window-table test, a protocol
run, Stop. What the page sent is checked in the simulated controller's own state
(js/g6-studio-sim.js), so a control that only changes the page does not pass.

No serial port is opened: `?sim=1` replaces navigator.serial with a fake port. Needs a
local Chrome or Edge, so it is not part of `pixi run test`.
"""
import argparse
import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp import find_chrome, open_page  # noqa: E402
from static_server import serve  # noqa: E402

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
IGNORE_ERR = ('favicon.ico', 'fonts.googleapis.com', 'fonts.gstatic.com')

PROTOCOL = """version: 3
experiment_info:
  name: "G6 Studio smoke"
  date_created: "2026-12-21"
  author: "g6_studio_smoke.py"
rig: "./configs/rigs/cshl_g6_2x10.yaml"
experiment:
  - name: "block"
    trials: ["grating", "bar_fast"]
    repetitions: 1
conditions:
  - name: "grating"
    commands:
      - type: "controller"
        command_name: "trialParams"
        pattern: "grating_20px"
        pattern_ID: 1
        duration: 1
        mode: 2
        frame_index: 0
        frame_rate: 20
        gain: 0
        range: 3
      - type: "wait"
        duration: 1
  - name: "bar_fast"
    commands:
      - type: "controller"
        command_name: "trialParams"
        pattern: "bar_4px"
        pattern_ID: 2
        duration: 1
        mode: 2
        frame_index: 0
        frame_rate: 500
        gain: 0
      - type: "wait"
        duration: 1
"""


class Report:
    def __init__(self):
        self.failures = []
        self.n = 0

    def check(self, ok, msg, detail=''):
        self.n += 1
        print(('  ok    ' if ok else '  FAIL  ') + msg + ('' if ok or detail == '' else ' — ' + str(detail)[:400]))
        if not ok:
            self.failures.append(msg)


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def wait_for(p, expr, timeout=15.0, step=0.1):
    """Poll a JS expression until it is truthy. Returns its last value."""
    t = 0.0
    v = None
    while t < timeout:
        v = await p.js(expr)
        if v:
            return v
        await asyncio.sleep(step)
        t += step
    return v


async def set_value(p, sel, value, event='change'):
    await p.js("(()=>{const e=document.querySelector(%s); e.value=%s; e.dispatchEvent(new Event(%s,{bubbles:true})); return true;})()"
               % (json.dumps(sel), json.dumps(str(value)), json.dumps(event)))
    await asyncio.sleep(0.25)


# Where an element is on the page (its corner and size), for "did the page move it".
AT = ("(()=>{ const e = document.querySelector(%s); if (!e) return ''; const r = e.getBoundingClientRect();"
      " return [Math.round(r.left + window.scrollX), Math.round(r.top + window.scrollY), Math.round(r.width), Math.round(r.height)].join(' '); })()")
# Note what the next click reaches: the element itself (or something inside it), another
# element, or nothing. The listener is on the document and in the capture phase, so it
# sees the click before any handler of the page. Only the FIRST click after it is armed
# counts. Another element is noted with "act:" when a click on it can do something (a
# control, a link, a label, or anything with an id: the page puts its handlers on ids).
ARM = ("(()=>{ const sel = %s; window.__clickGot = null; if (window.__clickSeen) document.removeEventListener('click', window.__clickSeen, true);"
       " window.__clickSeen = (e) => { if (window.__clickGot) return; const el = document.querySelector(sel); const t = e.target;"
       " if (el && (t === el || el.contains(t))) { window.__clickGot = 'hit'; return; }"
       " const act = t && t.closest && t.closest('button, input, select, textarea, a, label, summary, [role=button], [id]');"
       " const name = (x) => (x.id ? '#' + x.id : x.tagName.toLowerCase());"
       " window.__clickGot = act && act !== document.body && act !== document.documentElement ? 'act:' + name(act) : 'other:' + (t ? name(t) : '?'); };"
       " document.addEventListener('click', window.__clickSeen, true); return true; })()")
GOT = ("(()=>{ document.removeEventListener('click', window.__clickSeen, true); const e = document.querySelector(%s);"
       " return (window.__clickGot || 'nothing') + '|' + (e && e.disabled ? 'off' : 'on'); })()")
CLICKS_AGAIN = []
CLICKS_FAILED = []


async def click(p, sel):
    """A real click; the element is scrolled into view first.

    The click is sent to where the element is at that moment. The page moves its rows when
    a note ends or a pattern's preview arrives, and a click that is sent in that moment
    reaches nothing (press and release on two elements), without any error: one browser
    run in about fifty lost the "Set" of Analog Out that way (2027-01-01). So the script
    notes what the click reached:

      - the element: done.
      - nothing, and the element is switched off: done (a click on a button that is off
        reaches nothing, and that is what such a check wants).
      - nothing, or a part of the page on which a click does nothing, AND the page moved
        the element meanwhile: the script waits until the element stands still and clicks
        again (three clicks at most), and says so in its output.
      - anything else is a FAILURE of the run (`CLICKS_FAILED`; the script goes on, and
        ends with a failure): another control took the click (it may have acted), the
        click reached something else though the element did not move (something covers
        it), or three clicks did not reach it.
    """
    q = json.dumps(sel)

    def failed(why):
        CLICKS_FAILED.append('%s: %s' % (sel, why))
        print('  FAIL  the click on %s: %s' % (sel, why))

    for attempt in (1, 2, 3):
        await p.js("document.querySelector(%s).scrollIntoView({block:'center'}); true" % q)
        await asyncio.sleep(0.05)
        was = await p.js(AT % q)
        await p.js(ARM % q)
        await p.click(sel)
        got, state = (await p.js(GOT % q)).split('|')
        if got == 'hit' or (got == 'nothing' and state == 'off'):
            return
        now = await p.js(AT % q)
        where = 'the element was at [%s] and is at [%s]' % (was, now)
        if got.startswith('act:'):
            return failed('it reached %s, which may have acted on it (%s)' % (got[4:], where))
        if now == was:
            return failed('it reached %s though the page did not move the element (%s)' % (got, where))
        if attempt == 3:
            return failed('three clicks did not reach it; the last one reached %s (%s)' % (got, where))
        CLICKS_AGAIN.append(sel)
        print('  note  the click on %s reached %s: %s; clicking again' % (sel, got, where))
        for _ in range(20):
            await asyncio.sleep(0.1)
            then = await p.js(AT % q)
            if then == now:
                break
            now = then


SIM = 'window.G6SimController.state'
PAT_1_READ = 'window.G6Studio.st.patBytes && window.G6Studio.st.patBytes.index === 1 && !!window.G6Studio.st.pat'
TEXT = "document.querySelector(%s).textContent"
LOG = "document.getElementById('log').textContent"


async def run(args):
    rep = Report()
    out = args.out or tempfile.mkdtemp(prefix='g6-studio-smoke-')
    os.makedirs(out, exist_ok=True)
    chrome = find_chrome(args.chrome)
    port = free_port()
    base = f'http://127.0.0.1:{port}'
    server = b = None
    profile = tempfile.mkdtemp(prefix='g6-studio-smoke-chrome-')
    try:
        server = serve(REPO, port)
        b, p = await open_page(chrome, free_port(), profile)
        errors = lambda: [e for e in p.errors if not any(s in e for s in IGNORE_ERR)]  # noqa: E731
        text = lambda sel: p.js(TEXT % json.dumps(sel))  # noqa: E731

        # ── the page without the simulator: loads, and waits for the user ──
        print('\n== page, no simulator ==')
        await p.size(1440, 1100)
        await p.goto(f'{base}/g6_studio.html', settle=1.5)
        rep.check(not errors(), 'no console errors on load', errors())
        rep.check(await p.js('!!window.G6Studio && !window.G6SimController'), 'the simulator is not loaded without ?sim=1')
        rep.check(await p.js('!!window.G6Parsers'), 'the module block loaded (protocol and pattern readers)')
        rep.check(await p.js("document.getElementById('btnAllOn').disabled && document.getElementById('btnStop').disabled"),
                  'controls are disabled while not connected')
        rep.check(await p.js("document.getElementById('simBanner').hidden"), 'no simulator banner')

        # ── with the simulator ──
        print('\n== connect and status line (rows 1 to 5) ==')
        p.errors.clear()
        await p.goto(f'{base}/g6_studio.html?sim=1', settle=1.5)
        await p.js('window.confirm = () => true; true')
        rep.check(await p.js("!document.getElementById('simBanner').hidden && navigator.serial.simulated === true"),
                  'the simulator banner is shown and navigator.serial is the fake')
        await click(p, '#btnConnect')
        ok = await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
        rep.check(ok, 'Connect: connected and the card list is read')
        rep.check(await p.js(f"{SIM}.allOnRange === 2 && document.getElementById('rangeSel').value === '2' && window.G6Studio.st.range === 2"),
                  'the Range control starts at the controller\'s all-on range (2 after a start, a quarter of full)',
                  await p.js("document.getElementById('rangeSel').value"))
        c2_at_connect = await p.js(f'{SIM}.log.filter((c) => c === 0xc2).length')
        rep.check(await p.js("document.getElementById('log').innerText.includes('Firmware build arena-10-10-v2') && document.getElementById('stBoard').title.includes('arena-10-10-v2')"),
                  'the build is named in the log and in the board\'s tooltip (bits 18 and 19 of the feature list)',
                  await p.js("document.getElementById('stBoard').title"))
        await asyncio.sleep(1.6)  # one status poll
        status = await text('#status')
        for want in ('connected', '10-10 v2, 10 columns x 2 rows', '51a0c0de', '19 of 20 panels', 'Standard (400 per second)', ' A, about ', 'busy'):
            rep.check(want in status, f'status line shows "{want}"', status)
        rep.check('inferred' not in status and 'not reported' not in status,
                  'the board name is the one the controller reports', status)
        await p.shot(os.path.join(out, '01-connected.jpg'))

        print('\n== mode and range (rows 7 to 10) ==')
        opts = await p.js("[...document.getElementById('modeSel').options].map(o => o.textContent)")
        rep.check(len(opts) == 3 and opts[0].startswith('Standard') and opts[1].startswith('2P imaging') and opts[2] == 'custom',
                  'the mode picker has two modes (and the read-only custom)', opts)
        await set_value(p, '#modeSel', 1)
        await asyncio.sleep(0.3)
        rep.check(await p.js(f'{SIM}.selected === 1 && {SIM}.panelDisplay === 2 && {SIM}.refreshHz === 400'),
                  'mode 2P imaging reached the controller (panels triggered)')
        await asyncio.sleep(1.2)
        rep.check('2P imaging (400 per second)' in await text('#stMode'), 'the status line reads 2P imaging back')
        await set_value(p, '#rangeSel', 3)
        await click(p, '#btnAllOn')
        rep.check(await p.js(f'{SIM}.displayActive && {SIM}.allOnRange === 3'), 'All on at range 3')
        rep.check('halvings' not in await text('#rangeNote'), 'range 3 in 2P imaging: no limit note', await text('#rangeNote'))
        await set_value(p, '#rangeSel', 5)
        await asyncio.sleep(0.3)
        rep.check(await p.js(f'{SIM}.allOnRange === 5'), 'a new range is applied to the all-on that is showing')
        rep.check('not exact halvings' in await text('#rangeNote'), 'range 5 in 2P imaging: the limit is named', await text('#rangeNote'))
        opts = await p.js("Array.from(document.querySelectorAll('#rangeSel option')).map((o) => o.textContent).join('|')")
        rep.check('5 · 1/32*' in opts and '6 · 1/64*' in opts and '4 · 1/16|' in opts,
                  '2P imaging: ranges 5 and 6 keep their names with an asterisk, range 4 has none', opts)
        rep.check((await text('#rangeNote')).count('*') >= 2, 'and the note beside the control is the legend of the asterisk', await text('#rangeNote'))
        await set_value(p, '#modeSel', 0)
        await asyncio.sleep(0.4)
        rep.check(await p.js(f'{SIM}.selected === 0 && !{SIM}.displayActive'),
                  'a mode change while the display runs: the page darkens the display first, then the mode changes')
        rep.check('halvings' not in await text('#rangeNote'), 'range 5 in Standard: no limit note', await text('#rangeNote'))
        opts = await p.js("Array.from(document.querySelectorAll('#rangeSel option')).map((o) => o.textContent).join('|')")
        rep.check('1/32' in opts and '1/64' in opts and '*' not in opts, 'Standard: ranges 5 and 6 are 1/32 and 1/64, no asterisk', opts)
        await p.js('window.G6SimController.handle(Uint8Array.from([2, 0xff, 0])); true')  # another tool starts the display
        await set_value(p, '#modeSel', 1)
        await asyncio.sleep(0.4)
        note = await text('#modeNote')
        rep.check('stop the display first' in note and await p.js(f'{SIM}.selected === 0'),
                  'a refusal by the controller is shown with its reason', note)
        await asyncio.sleep(1.2)  # the next status read sees the running display
        await set_value(p, '#modeSel', 1)
        await asyncio.sleep(0.4)
        rep.check(await p.js(f'{SIM}.selected === 1'), 'and the mode changes once the page knows the display runs')
        # Firmware whose mode record is another version: its mode values are not this page's.
        await p.js(f'{SIM}.modeVersion = 1; true')
        await asyncio.sleep(1.4)
        rep.check('mode record version 1' in await text('#stMode'), 'a mode record of another version is named in the status line', await text('#stMode'))
        rep.check(await p.js("document.getElementById('modeSel').disabled"), 'and the mode picker is off')
        await click(p, '#btnAllOn')
        await asyncio.sleep(0.4)
        rep.check(await p.js(f'!{SIM}.displayActive') and 'version 1' in await text('#notice'),
                  'no display is started while the mode record is not the page\'s', await text('#notice'))
        await p.js(f'{SIM}.modeVersion = 2; true')
        await asyncio.sleep(1.4)
        rep.check(await p.js("!document.getElementById('modeSel').disabled") and '2P imaging' in await text('#stMode'),
                  'with a version 2 record the picker is back', await text('#stMode'))
        await click(p, '#btnAllOn')
        await click(p, '#btnAllOff')
        rep.check(await p.js(f'!{SIM}.displayActive'), 'All off')
        for key in ('numbers', 'checker', 'gray', 'banks', 'one'):
            await set_value(p, '#testSel', key)
            await click(p, '#btnShowFrame')
            await asyncio.sleep(0.2)
            rep.check(await p.js(f'{SIM}.displayActive && {SIM}.range === 5'), f'test frame "{key}" is taken at range 5')
        await p.shot(os.path.join(out, '02-display.jpg'))

        print('\n== patterns (rows 11, 12, 23) ==')
        # The last test frame still shows. The controller reads no pattern file while a
        # display runs, so the page does not ask, and says what to do.
        asked = f'(({SIM}.blockReads || 0) + ({SIM}.blockRefused || 0))'
        n8c = await p.js(asked)
        await set_value(p, '#patList', 2)
        ok = await wait_for(p, "document.getElementById('patInfo').textContent.includes('No preview while the display is on')", 5)
        info = await text('#patInfo')
        rep.check(ok and '16 frames' in info and 'Press All off, then click the pattern again' in info,
                  'with the display on, a selected pattern shows its record and a plain line, not a preview', info)
        rep.check(await p.js(asked) == n8c and await p.js('!window.G6Studio.st.pat') and 'failed' not in info,
                  'and the page asks the controller for no pattern file', await p.js(asked) - n8c)
        await click(p, '#btnAllOff')
        await asyncio.sleep(0.5)
        rep.check(await p.js(asked) == n8c and await p.js('!window.G6Studio.st.pat'),
                  'All off alone reads no preview: the page reads nothing on its own')
        await p.js("document.getElementById('patList').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
        ok = await wait_for(p, 'window.G6Studio.st.pat && window.G6Studio.st.pat.frames.length === 16')
        rep.check(ok, 'the preview of pattern 2 is read through the session (16 frames)', await text('#patInfo'))
        rep.check(await p.js("document.getElementById('patCanvas').width === 200 && document.getElementById('patCanvas').height === 40"),
                  'the preview canvas has the pattern size')
        lit = await p.js("(()=>{const c=document.getElementById('patCanvas'); const d=c.getContext('2d').getImageData(0,0,c.width,c.height).data; let n=0; for(let i=0;i<d.length;i+=4) if(d[i]+d[i+1]+d[i+2]>0) n++; return n;})()")
        rep.check(lit and lit > 100, 'the preview draws lit pixels', lit)
        await set_value(p, '#patRate', 500, 'input')
        await click(p, '#btnPlay')
        await asyncio.sleep(0.3)
        rep.check(await p.js(f'{SIM}.pattern === 2 && {SIM}.displayActive && {SIM}.range === 5'), 'Play: pattern 2 at range 5')
        note = await text('#patNote')
        rep.check('400' in note and 'skips frames' in note, 'a rate above the refresh rate is warned about', note)
        rep.check('skips frames' in await p.js(LOG), 'and the warning is in the log')
        await set_value(p, '#patRate', 133, 'input')
        await click(p, '#btnPlay')
        await asyncio.sleep(0.3)
        note = await text('#patNote')
        rep.check('7.5 ms and 10 ms, by design' in note and await p.js("!document.getElementById('patNote').classList.contains('warn')"),
                  'a rate that does not divide the refresh rate gets a note, not a warning', note)
        rep.check('7.5 ms and 10 ms, by design' in await p.js(LOG), 'and the note is in the log')
        await set_value(p, '#patList', 3)
        await wait_for(p, "document.getElementById('patInfo').textContent.includes('old file')", 5)
        rep.check('old file' in await text('#patInfo'), 'an old file that stores a duty is named as one')
        await click(p, '#btnShowOne')
        await asyncio.sleep(0.3)
        rep.check(await p.js(f'{SIM}.pattern === 3 && {SIM}.displayActive'), 'the old file plays because the page names a range')
        await set_value(p, '#patFrame', 2, 'input')
        await asyncio.sleep(0.4)
        rep.check(await p.js(f'{SIM}.frameIndex === 2'), 'the frame slider steps a held pattern')
        await click(p, '#btnFrameNext')
        await asyncio.sleep(0.4)
        rep.check(await p.js(f'{SIM}.frameIndex === 3') and 'arena: frame 3 of 4' in await text('#patFrameNote'),
                  'one frame forward, and the position is read back from the controller', await text('#patFrameNote'))
        # Stop while Show frame or a step of the slider is under way: nothing of the hold may
        # follow the Stop (a frame position then shows the file at its stored range).
        after_stop = f'(() => {{ const l = {SIM}.log; return l.slice(l.lastIndexOf(0x30) + 1).filter((c) => c === 0x70 || c === 0x08 || c === 0x32).length; }})()'
        await p.js("document.getElementById('btnShowOne').click(); document.getElementById('btnStop').click(); true")
        await asyncio.sleep(1.0)
        rep.check(await p.js(f'!{SIM}.displayActive && !window.G6Studio.st.showing') and await p.js(after_stop) == 0,
                  'Stop pressed while Show frame is under way: the display stays dark, no request of the hold follows the Stop',
                  await p.js(f'{SIM}.log.slice(-6)'))
        await click(p, '#btnShowOne')
        await asyncio.sleep(0.4)
        held = await p.js(f'{SIM}.displayActive && window.G6Studio.st.showing === "hold"')
        await p.js("(() => { const s = document.getElementById('patFrame'); for (const v of ['0', '1', '2']) { s.value = v; s.dispatchEvent(new Event('input', {bubbles: true})); } document.getElementById('btnStop').click(); })(); true")
        await asyncio.sleep(1.0)
        rep.check(held and await p.js(f'!{SIM}.displayActive && !window.G6Studio.st.showing') and await p.js(after_stop) == 0,
                  'Stop pressed while the slider steps: the positions that waited are not sent after the Stop',
                  await p.js(f'{SIM}.log.slice(-6)'))

        # A display that the page did not start (another program): the controller refuses
        # the read, and the page shows the same plain line, not the refusal.
        # (The page's status poll, once a second, can see the display first; then the page
        # does not ask at all. So the step is made until the controller's refusal was seen.)
        refused = 0
        for k in range(4):
            await click(p, '#btnAllOff')
            await asyncio.sleep(0.3)
            r0 = await p.js(f'{SIM}.blockRefused || 0')
            await p.js(f"(()=>{{ {SIM}.displayActive = true; const s = document.getElementById('patList'); s.value = '{1 + k % 2}'; s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
            ok = await wait_for(p, "document.getElementById('patInfo').textContent.includes('No preview while the display is on')", 5)
            info = await text('#patInfo')
            refused = await p.js(f'({SIM}.blockRefused || 0) - {r0}')
            if not ok or refused:
                break
        rep.check(ok and refused == 1 and 'failed at byte' not in info and await p.js('!window.G6Studio.st.pat'),
                  'a display started behind the page: the controller refuses the read, and the page shows the same plain line, not the refusal',
                  '%s (refused block reads: %s)' % (info, refused))
        await p.js("(()=>{ const s = document.getElementById('patList'); s.value = '1'; return true; })()")
        await click(p, '#btnAllOff')
        await asyncio.sleep(0.3)
        await p.js("document.getElementById('patList').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
        ok = await wait_for(p, 'window.G6Studio.st.patBytes && window.G6Studio.st.patBytes.index === 1 && window.G6Studio.st.pat')
        rep.check(ok, 'after All off a click on the same pattern reads its preview', await text('#patInfo'))

        print('\n== a pattern with more panel rows than the controller drives (feature bit 17) ==')
        await set_value(p, '#patList', 4)
        ok = await wait_for(p, 'window.G6Studio.st.patBytes && window.G6Studio.st.patBytes.index === 4 && window.G6Studio.st.pat')
        warn = await text('#patWarn')
        rep.check(ok and await p.js("!document.getElementById('patWarn').hidden") and '4 x 10 panels' in warn
                  and 'drives 2 x 10' in warn and 'rows 1 to 2 of 4' in warn and 'controller leaves out' in warn and 'browser' not in warn,
                  'a larger pattern gets a warning that names both sizes and the rows that reach the arena', warn)
        n0 = await p.js(f'{SIM}.streamed || 0')
        await set_value(p, '#patRate', 20, 'input')
        await click(p, '#btnPlay')
        await asyncio.sleep(0.4)
        rep.check(await p.js(f'{SIM}.pattern === 4 && {SIM}.displayActive && {SIM}.rowsSkipped === 2 && ({SIM}.streamed || 0) === {n0}'),
                  'Play: the controller plays it and leaves out 2 rows; the page streams nothing')
        rep.check('Only panel rows 1 to 2 of 4 reach the arena' in await p.js(LOG), 'and the warning is in the log')
        await click(p, '#btnAllOff')
        await set_value(p, '#patList', 1)
        # Wait for the pattern's preview, not for the warning to go: the warning is gone
        # since the display started, and the page moves its rows when the preview arrives.
        ok = await wait_for(p, PAT_1_READ, 8)
        rep.check(ok and await p.js("document.getElementById('patWarn').hidden"), 'a pattern of the right size has no warning')

        print('\n== outputs and Stop (rows 6, 13 to 16) ==')
        await set_value(p, '#aoMv', 2500, 'input')
        await click(p, '#btnAoSet')
        rep.check(await p.js(f'{SIM}.aoMv === 2500'), 'Analog Out 2500 mV')
        rep.check('2500 mV' in await text('#aoNow'), 'and the read-back shows it')
        await set_value(p, '#d1Role', 'out_programmable')
        await asyncio.sleep(0.3)
        await click(p, '#btnD1High')
        rep.check(await p.js(f'{SIM}.dioRole[0] === 2 && {SIM}.dioLevel[0] === 1'), 'Digital IO 1: Output, HIGH')
        await set_value(p, '#d2Role', 'out_debug_framescan')
        await asyncio.sleep(0.3)
        rep.check(await p.js(f'{SIM}.dioRole[1] === 3'), 'Digital IO 2: Frame start')
        rep.check(await p.js("document.getElementById('btnD2High').disabled"), 'Low / High are off for a port that is not an Output')
        rep.check(await p.js("document.getElementById('btnD4High').disabled"), 'Digital IO 3 / 4 cannot be driven as inputs')
        await set_value(p, '#d34Mode', 'outputs')
        await asyncio.sleep(0.4)
        await click(p, '#btnD4High')
        rep.check(await p.js(f'{SIM}.d34Mode === 1 && {SIM}.d34Level[1] === 1'), 'Digital IO 3 / 4: outputs, 4 HIGH')
        await click(p, '#btnPwmSet')
        await asyncio.sleep(0.3)
        rep.check(await p.js(f'{SIM}.pwmDuty[0] === 250 && {SIM}.pwmPeriodUs === 1000'), 'PWM 25 % at 1 kHz on Digital IO 3')
        rep.check('PWM 25.0 % at 1 kHz' in await text('#pwmNow'), 'and the read-back shows it', await text('#pwmNow'))
        await asyncio.sleep(1.5)
        ai1 = await text('#ai1Val')
        rep.check(ai1.startswith('2.4') or ai1.startswith('2.5'), 'Analog In 1 shows the looped-back 2.5 V', ai1)
        rep.check('1000 samples a second' in await text('#aiNote'), 'the 1 kHz record is in use', await text('#aiNote'))
        rep.check(await p.js('window.G6Studio.st && true') and ' A' in await text('#supVal'), 'supply current is shown', await text('#supVal'))
        rep.check('repeat the calibration' not in await text('#aiNote'), 'a calibration record without the mark adds nothing', await text('#aiNote'))
        # The supply current is a mean: with all LEDs on, single 1 ms values of the
        # simulated controller differ by tens of mA from one to the next.
        await click(p, '#btnAllOn')
        await asyncio.sleep(1.3)
        level = await p.js('window.G6SimController.supplyLevelMa() / 1000')
        seen = []
        for _ in range(6):
            seen.append(float((await text('#supVal')).split()[0]))
            await asyncio.sleep(0.13)
        rep.check(all(abs(v - level) < 0.011 for v in seen), 'the supply value is the mean over the frame, not one 1 ms value', (level, seen))
        rep.check('mean over 35 ms' in await text('#supNote'), 'and the page says which mean', await text('#supNote'))
        chip = await text('#stPower')
        rep.check(abs(float(chip.replace('supply', '').split()[0]) - level) < 0.011, 'the status line shows the same mean', (level, chip))
        await p.shot(os.path.join(out, '03-io.jpg'))
        await click(p, '#btnStop')
        await asyncio.sleep(0.6)
        rep.check(await p.js(f'!{SIM}.displayActive && {SIM}.aoMv === 0 && {SIM}.dioLevel[0] === 0 && {SIM}.d34Level[1] === 0 && {SIM}.pwmDuty[0] === 0'),
                  'STOP: display dark, Analog Out 0 V, digital outputs low, PWM off')
        rep.check('0 mV' in await text('#aoNow'), 'the page shows the outputs as the controller reports them after Stop', await text('#aoNow'))

        print('\n== panels (rows 19 to 21) ==')
        await click(p, '#btnReadPanels')
        ok = await wait_for(p, 'window.G6Studio.st.panels.length === 20 && !window.G6Studio.st.busy', 30)
        rep.check(ok, 'Read panels finished', await text('#panelsNote'))
        rep.check(await p.js("document.querySelectorAll('#panelGrid .pcell').length === 20"), 'the grid has one cell per panel')
        rep.check(await p.js("document.querySelectorAll('#panelGrid .pcell.absent').length === 1"), 'the absent panel is marked')
        rep.check('Not the same on every panel.' == await text('#panelVerdict'), 'the mixed arena is reported as not the same', await text('#panelVerdict'))
        rep.check(await p.js("[...document.querySelectorAll('#panelLines > *')].some(e => e.textContent.startsWith('Panel replies: no bad reply from a panel that is present.'))"),
                  'Read panels shows a line for the panel reply counts',
                  await p.js("[...document.querySelectorAll('#panelLines > *')].map(e => e.textContent).join(' / ')"))
        lines = await text('#panelLines')
        rep.check('Panel firmware' in lines and 'Standard window table' in lines, 'the lines name what differs', lines)
        await p.js("document.querySelectorAll('#panelGrid .pcell')[2].click(); true")  # the top row is drawn first: its third cell is panel 13
        det = await text('#panelDetail')
        rep.check('Panel 13' in det and 'chip ' in det and 'table in use 3200' in det, 'a click shows one panel\'s identity', det)
        await set_value(p, '#winPanels', '1-3', 'input')
        for i, v in enumerate((1000, 2000, 3000, 4000)):
            await set_value(p, f'#win{i}', v, 'input')
        await click(p, '#btnWinApply')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js('JSON.stringify(window.G6SimController.panels[1].windows) === "[1000,2000,3000,4000]" && window.G6SimController.panels[1].stored === null'),
                  'Apply: panels 1 to 3 have the table, nothing is stored')
        rep.check(await p.js('JSON.stringify(window.G6SimController.panels[3].windows) === "[7700,9900,16100,11300]"'), 'panel 4 is untouched')
        await click(p, '#btnWinRevert')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js('JSON.stringify(window.G6SimController.panels[1].windows) === "[7700,9900,16100,11300]"'), 'Revert puts the earlier table back')
        # A panel whose table in use cannot be read gets no test table: Revert could not put it back.
        v05 = '"[7700,9900,16100,11300]"'
        await p.js('window.G6SimController.state.inject.windowRead = [2]; true')
        n_log = await p.js('window.G6SimController.state.log.length')
        await click(p, '#btnWinApply')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js(f'JSON.stringify(window.G6SimController.panels[1].windows) === {v05}'), 'Apply leaves out a panel whose table could not be read')
        seq = await p.js(f'window.G6SimController.state.log.slice({n_log}).filter(c => c === 0xdd || c === 0x30 || c === 0xdc).join(",")')
        rep.check(seq == '48,220,220,48,220,221,221', 'after the read that got no valid reply the page sends Stop before the next panel is read (Stop, read 1, read 2, Stop, read 3, two table requests)', seq)
        rep.check(await p.js('JSON.stringify(window.G6SimController.panels[0].windows) === "[1000,2000,3000,4000]" && JSON.stringify(window.G6SimController.panels[2].windows) === "[1000,2000,3000,4000]"'),
                  'the panels on both sides of it have the test table')
        note = await text('#winNote')
        rep.check('2 of 2 panels' in note and 'Panel 2: the table in use could not be read' in note and '2 kept for Revert' in note, 'the note names the panel that was left out', note)
        await click(p, '#btnWinRevert')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js(f'[0,1,2].every(i => JSON.stringify(window.G6SimController.panels[i].windows) === {v05})'), 'after Revert every panel has its earlier table')
        await p.js('window.G6SimController.state.inject.windowRead = [1, 2, 3]; true')
        n_dd = await p.js("window.G6SimController.state.log.filter(l => l === 0xdd).length")
        await click(p, '#btnWinApply')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js(f'[0,1,2].every(i => JSON.stringify(window.G6SimController.panels[i].windows) === {v05})') and 'nothing was applied' in await text('#notice'),
                  'no table could be read: nothing is applied, and the page says so', await text('#notice'))
        rep.check(n_dd == await p.js("window.G6SimController.state.log.filter(l => l === 0xdd).length"), 'and no table request was sent', n_dd)
        rep.check(await p.js('window.G6Studio.st.winBefore.size === 0'), 'and no table is kept for Revert: none was changed')
        # The Stop that must follow a table read with no valid reply is refused: the panel
        # may still wait for a read, so no display starts until a Stop is acknowledged.
        SIMLOG = 'window.G6SimController.state.log'
        await p.js('window.G6SimController.state.inject.windowRead = [2]; window.G6SimController.state.inject.stopSkip = 1; window.G6SimController.state.inject.stopRefuse = 1; true')
        n_dd = await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length')
        await click(p, '#btnWinApply')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check('refused Stop' in await text('#notice') and n_dd == await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length') and await p.js('!!window.G6Studio.st.stopOwed'),
                  'the Stop after a table read with no valid reply is refused: Apply ends, no table request is sent', await text('#notice'))
        n_on = await p.js(f'{SIMLOG}.filter(l => l === 0xff).length')
        await click(p, '#btnAllOn')
        await asyncio.sleep(0.6)
        rep.check('Press STOP first' in await text('#notice') and n_on == await p.js(f'{SIMLOG}.filter(l => l === 0xff).length'),
                  'and All on is refused until a Stop is acknowledged', await text('#notice'))
        await click(p, '#btnStop')
        await asyncio.sleep(0.6)
        rep.check(await p.js('window.G6Studio.st.stopOwed === "" && window.G6Studio.st.winBefore.size === 0'), 'STOP, acknowledged, ends that')
        # A table request that a panel answers with "no valid reply": the page stops the
        # display and reads that panel right after its range, and keeps its table for Revert.
        await p.js('window.G6SimController.state.inject.windowRead = []; true')
        await click(p, '#btnWinApply')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js('window.G6Studio.st.winBefore.size === 3 && [0,1,2].every(i => JSON.stringify(window.G6SimController.panels[i].windows) === "[1000,2000,3000,4000]")'),
                  'Apply to panels 1 to 3 again: three tables are kept for Revert')
        await p.js('window.G6SimController.state.inject.windowSet = {2: 1}; true')
        n_log = await p.js(f'{SIMLOG}.length')
        mark = await p.js('window.G6Studio.logMark()')
        await click(p, '#btnWinRevert')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        seq = await p.js(f'(() => {{ const l = {SIMLOG}.slice({n_log}); return l.slice(l.indexOf(0xdd)).filter(c => c === 0xdd || c === 0x30 || c === 0xdc).join(","); }})()')
        rep.check(seq == '221,48,220', 'Revert, and panel 2 gives no valid reply to the request: the page sends Stop and then reads that panel (0xDD, 0x30, 0xDC)', seq)
        since = await p.js(f'window.G6Studio.logSince({mark})')
        rep.check('panel 2 after the Stop: it answers a read of its table.' in since, 'and the log says what the read after the Stop gave', since[-400:])
        note = await text('#winNote')
        rep.check(await p.js('JSON.stringify([...window.G6Studio.st.winBefore.keys()]) === "[2]"') and '2 of 3 panels' in note and '1 still kept for Revert' in note,
                  'the two panels that report their earlier table are forgotten, panel 2 is still kept', note)
        # Which table panel 2 runs is not known now: no display starts until Revert has put it back.
        n_on = await p.js(f'{SIMLOG}.filter(l => l === 0xff).length')
        await click(p, '#btnAllOn')
        await asyncio.sleep(0.6)
        rep.check('Which window table the panels run is not known' in await text('#notice') and n_on == await p.js(f'{SIMLOG}.filter(l => l === 0xff).length'),
                  'after a table request that did not end with every panel reporting its table, All on is refused', await text('#notice'))
        await p.js('window.G6SimController.state.inject.windowSet = {}; true')
        await click(p, '#btnWinRevert')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js(f'[0,1,2].every(i => JSON.stringify(window.G6SimController.panels[i].windows) === {v05})') and await p.js('window.G6Studio.st.winBefore.size === 0 && window.G6Studio.st.winUnsure === ""'),
                  'a second Revert puts panel 2\'s table back and forgets it, and displays are allowed again')

        connects = [1]

        async def reconnect():
            connects[0] += 1
            await click(p, '#btnConnect')
            await asyncio.sleep(0.8)
            await click(p, '#btnConnect')
            return await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')

        # A read that gets no answer at all ends Apply: a reply has no panel number, and one that
        # comes late would be read as the next panel's table. No table request is sent on
        # that connection after it, and the tables kept for Revert stay through the reconnect.
        await set_value(p, '#winPanels', '1', 'input')
        await click(p, '#btnWinApply')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js('window.G6Studio.st.winBefore.size === 1 && JSON.stringify(window.G6SimController.panels[0].windows) === "[1000,2000,3000,4000]"'),
                  'Apply to panel 1 alone: it has the test table, and its own is kept')
        await set_value(p, '#winPanels', '1-3', 'input')
        await p.js('window.G6SimController.state.inject.windowSilent = [2]; true')
        n_dd = await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length')
        await click(p, '#btnWinApply')
        await asyncio.sleep(1.0)
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check('the read of panel 2\'s table failed' in await text('#notice') and n_dd == await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length')
                  and await p.js('window.G6Studio.st.winBefore.size === 1 && !!window.G6Studio.st.tableOpen && window.G6Studio.st.tableOpen.panels === " 2"'),
                  'a table read that gets no answer ends Apply: no table is sent to any panel, and the table kept before stays kept', await text('#notice'))
        rep.check('then press Revert' in await text('#notice'), 'the notice says how to get the kept table back: connect again, then Revert', await text('#notice'))
        await p.js('window.G6SimController.state.inject.windowSilent = []; true')
        n_dc = await p.js(f'{SIMLOG}.filter(l => l === 0xdc).length')
        n_dd = await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length')
        await click(p, '#btnWinApply')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        refused_apply = 'Disconnect and connect again' in await text('#notice')
        await click(p, '#btnWinRevert')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(refused_apply and 'Disconnect and connect again' in await text('#notice') and n_dc == await p.js(f'{SIMLOG}.filter(l => l === 0xdc).length')
                  and n_dd == await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length'),
                  'after it Apply and Revert are refused on this connection, and no table request is sent', await text('#notice'))
        rep.check(await reconnect() and await p.js('window.G6Studio.st.tableOpen === null && window.G6Studio.st.winBefore.size === 1'),
                  'after Disconnect and Connect to the same controller table requests are on again, and the table of panel 1 is still kept for Revert')
        await click(p, '#btnWinRevert')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js(f'JSON.stringify(window.G6SimController.panels[0].windows) === {v05} && window.G6Studio.st.winBefore.size === 0'),
                  'Revert on the new connection gives panel 1 its table back')
        # A table request that gets no answer: what the panels have is not known. The tables
        # stay kept, no table request follows on this connection, and Revert works after a
        # new connection (an answer that comes late cannot be taken for Revert's).
        await p.js('window.G6SimController.state.inject.windowSetSilent = true; true')
        await click(p, '#btnWinApply')
        await asyncio.sleep(8.0)
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js('window.G6Studio.st.winBefore.size === 3 && !!window.G6Studio.st.tableOpen && window.G6Studio.st.tableOpen.write === true')
                  and await p.js('[0,1,2].every(i => JSON.stringify(window.G6SimController.panels[i].windows) === "[1000,2000,3000,4000]")'),
                  'a table request that gets no answer: the three tables stay kept (the panels have the test table)', await text('#notice'))
        await p.js('window.G6SimController.state.inject.windowSetSilent = false; true')
        # Which table the panels run is not known: no display starts, Stop still works.
        n_on = await p.js(f'{SIMLOG}.filter(l => l === 0xff).length')
        await click(p, '#btnAllOn')
        await asyncio.sleep(0.6)
        rep.check('Disconnect and connect again' in await text('#notice') and n_on == await p.js(f'{SIMLOG}.filter(l => l === 0xff).length')
                  and not await p.js('window.G6SimController.state.displayActive'),
                  'while a table request has no answer All on is refused: no display with tables that are not known', await text('#notice'))
        n_stop = await p.js(f'{SIMLOG}.filter(l => l === 0x30).length')
        await click(p, '#btnStop')
        await asyncio.sleep(0.6)
        rep.check(n_stop < await p.js(f'{SIMLOG}.filter(l => l === 0x30).length'), 'and Stop is still sent')
        n_dd = await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length')
        await click(p, '#btnWinRevert')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check('Disconnect and connect again' in await text('#notice') and n_dd == await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length'),
                  'Revert is refused on that connection: no table request goes out that a late answer could be taken for', await text('#notice'))
        rep.check(await reconnect() and await p.js('window.G6Studio.st.winBefore.size === 3'), 'Connect again: the three tables are still kept')
        n_on = await p.js(f'{SIMLOG}.filter(l => l === 0xff).length')
        await click(p, '#btnAllOn')
        await asyncio.sleep(0.6)
        rep.check('Which window table the panels run is not known' in await text('#notice') and n_on == await p.js(f'{SIMLOG}.filter(l => l === 0xff).length'),
                  'the new connection does not make the tables known: All on is still refused before Revert', await text('#notice'))
        await click(p, '#btnWinRevert')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js(f'[0,1,2].every(i => JSON.stringify(window.G6SimController.panels[i].windows) === {v05})') and await p.js('window.G6Studio.st.winBefore.size === 0 && window.G6Studio.st.winUnsure === ""'),
                  'Revert on the new connection gives all three panels their tables back, and displays are allowed again')
        # Panels 10 and 11 have different tables. Panel 10's reply comes 5.3 s late (the page
        # waits 2 s). It must not become panel 11's table for Revert, also not in a later Apply.
        v04 = '"[3200,4500,10200,29900]"'
        rep.check(await p.js(f'JSON.stringify(window.G6SimController.panels[9].windows) === {v05} && JSON.stringify(window.G6SimController.panels[10].windows) === {v04}'),
                  'panels 10 and 11 start with different tables')
        await set_value(p, '#winPanels', '10-11', 'input')
        await p.js('window.G6SimController.state.inject.windowLate = {panel: 10, ms: 5300}; true')
        await click(p, '#btnWinApply')
        await asyncio.sleep(1.0)
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check('the read of panel 10\'s table failed' in await text('#notice') and await p.js('window.G6Studio.st.winBefore.size === 0'),
                  'a table reply that comes late ends Apply; no table is kept from it', await text('#notice'))
        await p.js('window.G6SimController.state.inject.windowLate = null; true')
        n_dc = await p.js(f'{SIMLOG}.filter(l => l === 0xdc).length')
        n_dd = await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length')
        await click(p, '#btnWinApply')  # while the late reply is still on its way
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        await asyncio.sleep(4.5)  # the late reply has come by now
        await click(p, '#btnWinApply')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(n_dc == await p.js(f'{SIMLOG}.filter(l => l === 0xdc).length') and n_dd == await p.js(f'{SIMLOG}.filter(l => l === 0xdd).length')
                  and await p.js('window.G6Studio.st.winBefore.size === 0 && window.G6Studio.session.connected'),
                  'Apply before and after the reply that comes 5.3 s late: no table is read or sent, the late reply becomes no panel\'s table', await text('#notice'))
        rep.check(await reconnect() and await p.js('window.G6Studio.st.tableOpen === null'), 'Connect again after the late reply')
        await click(p, '#btnWinApply')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js('JSON.stringify([...window.G6Studio.st.winBefore.values()].map(b => b.windows)) === "[[7700,9900,16100,11300],[3200,4500,10200,29900]]"'),
                  'on the new connection Apply keeps each panel\'s own table',
                  await p.js('JSON.stringify([...window.G6Studio.st.winBefore.values()])'))
        await click(p, '#btnWinRevert')
        await wait_for(p, '!window.G6Studio.st.busy', 15)
        rep.check(await p.js(f'JSON.stringify(window.G6SimController.panels[9].windows) === {v05} && JSON.stringify(window.G6SimController.panels[10].windows) === {v04}')
                  and await p.js('window.G6Studio.st.winBefore.size === 0'),
                  'Revert gives panels 10 and 11 their own, different tables back, and forgets them')
        await set_value(p, '#win0', 46000, 'input')
        rep.check('45000' in await text('#winNote'), 'an on-time above the limit is refused on the page', await text('#winNote'))
        await set_value(p, '#win0', 7700, 'input')
        await p.shot(os.path.join(out, '04-panels.jpg'))

        print('\n== protocol run (rows 22, 23) ==')
        await set_value(p, '#modeSel', 0)
        await asyncio.sleep(1.2)
        await p.js('window.G6Studio.openProtocol(%s, "smoke.yaml"); true' % json.dumps(PROTOCOL))
        lines = await text('#protoLines')
        rep.check('2 trials' in lines, 'the protocol is opened and checked against the card', lines)
        rep.check('skips frames' in lines, 'its 500 frames/s trial is warned about before the run', lines)
        tall = PROTOCOL.replace('pattern: "grating_20px"', 'pattern: "tall_4x10"').replace('pattern_ID: 1', 'pattern_ID: 4')
        await p.js('window.G6Studio.openProtocol(%s, "tall.yaml"); true' % json.dumps(tall))
        await wait_for(p, "document.getElementById('protoLines').textContent.includes('reach the arena')", 5)
        lines = await text('#protoLines')
        rep.check('004_tall_4x10.pat is 4 x 10 panels' in lines and 'rows 1 to 2 of 4 reach the arena' in lines,
                  'a protocol with a larger pattern: the rows that reach the arena are named before the run', lines)
        # A level on a Digital IO port that is no output: the controller refuses it, so the
        # page says so when the protocol is opened and refuses the run. Digital IO 2 is the
        # frame-start output here, Digital IO 1 an output.
        ttl = PROTOCOL.replace('        range: 3\n', '        range: 3\n      - type: "controller"\n        command_name: "setDigitalOut"\n'
                               '        channel: 2\n        state: 1\n      - type: "controller"\n        command_name: "setDigitalOut"\n'
                               '        channel: 1\n        state: 1\n')
        await p.js('window.G6Studio.openProtocol(%s, "ttl.yaml"); true' % json.dumps(ttl))
        lines = await text('#protoLines')
        rep.check('Digital IO 2 is the frame-start output now: the controller refuses such a level' in lines and 'Digital IO 1 is' not in lines,
                  'a protocol that sets a level on a port that is no output: the port is named before the run, the output port is not', lines)
        n_aa = await p.js(f'{SIM}.log.filter((c) => c === 0xaa).length')
        n_08 = await p.js(f'{SIM}.log.filter((c) => c === 0x08).length')
        await click(p, '#btnRun')
        await asyncio.sleep(0.6)
        note = await text('#notice')
        rep.check(await p.js('!window.G6Studio.session.running') and 'Run refused' in note and 'Digital IO 2' in note
                  and await p.js(f'{SIM}.log.filter((c) => c === 0xaa).length') == n_aa
                  and await p.js(f'{SIM}.log.filter((c) => c === 0x08).length') == n_08 and await p.js(f'!{SIM}.displayActive'),
                  'Run is refused: the notice names the port, no level and no trial is sent', note)
        await set_value(p, '#d2Role', 'out_programmable')
        gone = await wait_for(p, "!document.getElementById('protoLines').textContent.includes('refuses such a level')", 5)
        rep.check(gone, 'with the port set to Output the line is gone', await text('#protoLines'))
        # What the controller got from the click on: the runner asks for the capabilities
        # (0xC2) and the roles (0xAD), and only then come the levels.
        n_log = await p.js(f'{SIM}.log.length')
        await click(p, '#btnRun')
        ran = await wait_for(p, 'window.G6Studio.session.running', 4)
        got = await wait_for(p, f'{SIM}.dioLevel[1] === 1 && {SIM}.dioLevel[0] === 1', 4)
        rep.check(ran and got and not errors(), 'and the run starts and drives both ports', [ran, got, errors()])
        since = await p.js(f'{SIM}.log.slice({n_log})')
        first_aa = since.index(0xaa) if 0xaa in since else -1
        rep.check(first_aa > 0 and 0xc2 in since[:first_aa] and 0xad in since[since.index(0xc2):first_aa] and await p.js(f'{SIM}.unknown === 0'),
                  'the runner read the capabilities and then the roles before the first level, and no unknown command was sent',
                  [hex(c) for c in since[:first_aa + 1]])
        await click(p, '#btnStop')
        await wait_for(p, '!window.G6Studio.session.running', 5)
        await asyncio.sleep(0.5)
        # The role changes on the controller and the page has not read it yet: the page's
        # own check passes, and the RUNNER refuses the run (it reads the roles itself).
        n_aa = await p.js(f'{SIM}.log.filter((c) => c === 0xaa).length')
        n_08 = await p.js(f'{SIM}.log.filter((c) => c === 0x08).length')
        await p.js(f"{SIM}.dioRole[1] = 3; document.getElementById('btnRun').click(); true")
        ok = await wait_for(p, "document.getElementById('runNote').textContent === 'Run refused.'", 6)
        note = await text('#notice')
        rep.check(ok and 'Run refused: The run is not started' in note and 'Digital IO 2 is the frame-start output' in note
                  and await p.js('!window.G6Studio.session.running')
                  and await p.js(f'{SIM}.log.filter((c) => c === 0xaa).length') == n_aa
                  and await p.js(f'{SIM}.log.filter((c) => c === 0x08).length') == n_08 and await p.js(f'!{SIM}.displayActive'),
                  'a role the page has not read yet: the runner refuses the run, the page says why, no level and no trial is sent', note)
        rep.check('Run: The run is not started: the protocol sets a level on a port that is not an output (Digital IO 2 is the frame-start output)' in await p.js(LOG),
                  'and the log has the runner\'s reason, once', await p.js(LOG + '.slice(-400)'))
        await asyncio.sleep(0.5)
        await set_value(p, '#d2Role', 'out_debug_framescan')
        back = await wait_for(p, "document.getElementById('protoLines').textContent.includes('refuses such a level')", 5)
        rep.check(back and await p.js(f'{SIM}.dioRole[1] === 3'), 'and the line is back when the port is the frame-start output again', await text('#protoLines'))
        await p.js('window.G6Studio.openProtocol(%s, "smoke.yaml"); true' % json.dumps(PROTOCOL))
        await click(p, '#btnRun')
        ran = await wait_for(p, 'window.G6Studio.session.running', 3)
        rep.check(ran, 'Run started')
        rep.check(await p.js("document.getElementById('btnAllOn').disabled && document.getElementById('modeSel').disabled && !document.getElementById('btnStop').disabled"),
                  'while it runs the display and mode controls are off and STOP is on')
        seen = await wait_for(p, f'{SIM}.pattern === 1 && {SIM}.range === 3', 3)
        rep.check(seen, 'trial 1 plays pattern 1 at the range the protocol names (3)')
        # A pattern selected during the run: no file is read, and a click after the run reads it.
        n8c = await p.js(f'(({SIM}.blockReads || 0) + ({SIM}.blockRefused || 0))')
        await set_value(p, '#patList', 1)
        ok = await wait_for(p, "document.getElementById('patInfo').textContent.includes('No preview while a protocol runs')", 5)
        sel_run = ok and await p.js('window.G6Studio.session.running && !window.G6Studio.st.pat')
        rep.check(sel_run and await p.js(f'(({SIM}.blockReads || 0) + ({SIM}.blockRefused || 0))') == n8c,
                  'a pattern selected while a protocol runs shows its record and no preview, and no file is asked for', await text('#patInfo'))
        await p.shot(os.path.join(out, '05-run.jpg'))
        done = await wait_for(p, "!window.G6Studio.session.running && document.getElementById('runNote').textContent.startsWith('Run finished')", 20)
        rep.check(done, 'the run finishes', await text('#runNote'))
        rep.check(await p.js(f'!{SIM}.displayActive'), 'and the display is dark afterward')
        log = await p.js(LOG)
        rep.check('Step 1 of' in log and 'Step 2 of' in log, 'each step is in the log')
        # At once, without waiting for the next status poll: the run's own Stop was acknowledged.
        await p.js("document.getElementById('patList').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}))")
        ok = await wait_for(p, 'window.G6Studio.st.pat && window.G6Studio.st.patBytes && window.G6Studio.st.patBytes.index === 1', 8)
        rep.check(ok, 'right after the run, Enter on the same pattern reads its preview (also on a card with one pattern)', await text('#patInfo'))
        await set_value(p, '#modeSel', 1)
        await asyncio.sleep(0.4)
        await p.js('window.G6SimController.handle(Uint8Array.from([2, 0x1b, 3])); true')  # another tool changes a low-level setting
        await asyncio.sleep(1.4)
        rep.check('custom' in await text('#stMode'), 'custom settings are read back', await text('#stMode'))
        await click(p, '#btnRun')
        await asyncio.sleep(0.5)
        rep.check(await p.js('!window.G6Studio.session.running') and 'custom' in await text('#notice'), 'a run is refused in custom', await text('#notice'))
        await click(p, '#btnRun')
        await asyncio.sleep(0.3)

        await p.js('window.G6SimController.state.inject.late = 7; true')
        await asyncio.sleep(1.3)
        rep.check('7 late' in await text('#stTiming'), 'late frames show in the status line', await text('#stTiming'))
        await click(p, '#stTiming')
        await asyncio.sleep(0.4)
        rep.check('0 late' in await text('#stTiming'), 'a click clears the counts', await text('#stTiming'))

        print('\n== layout, tooltips, errors ==')
        missing = await p.js("[...document.querySelectorAll('button,select,input:not([type=file]),canvas')].filter(e=>!e.title).map(e=>e.id||e.className)")
        rep.check(not missing, 'every control has a tooltip, the ones made by the page too', missing)
        for w in (760, 1024, 1440, 1920):
            await p.size(w, 1100)
            await asyncio.sleep(0.3)
            over = await p.js('document.documentElement.scrollWidth - innerWidth')
            rep.check(over <= 0, f'no horizontal overflow at {w} px', over)
            off = await p.js("[...document.querySelectorAll('.top > *')].filter(e=>{const r=e.getBoundingClientRect(); return r.right>innerWidth+1||r.left<-1;}).map(e=>e.id)")
            rep.check(not off, f'the top bar fits at {w} px', off)
            await p.shot(os.path.join(out, f'06-width-{w}.jpg'))
        await p.size(1440, 1100)
        counts = await p.js("({buttons: document.querySelectorAll('button').length, selects: document.querySelectorAll('select').length, inputs: document.querySelectorAll('input:not([type=file])').length})")
        print('  controls on the page: %(buttons)d buttons, %(selects)d selects, %(inputs)d inputs' % counts,
              '(of the buttons, 20 are panel cells)')
        rep.check(not errors(), 'no console errors in the whole pass', errors())
        rep.check(await p.js(f'{SIM}.unknown === 0'), 'the page sent no command the controller does not know, in the whole pass',
                  await p.js(f'{SIM}.unknown'))
        c2_now = await p.js(f'{SIM}.log.filter((c) => c === 0xc2).length')
        # The runner asks it once more before a run whose protocol sets a Digital IO level
        # (it reads the roles of the ports only from a controller that has role commands):
        # two such runs so far, both with "ttl.yaml" above (one ran, one was refused by it).
        rep.check(c2_at_connect >= 1 and c2_now == c2_at_connect * connects[0] + 2,
                  f'in the simulator the controller info (0xC2) is asked at Connect ({c2_at_connect} times at each of {connects[0]} connects) '
                  'and once before each of the two runs that set a Digital IO level, never else', (c2_at_connect, c2_now))

        print('\n== disconnect ==')
        await click(p, '#btnConnect')
        await asyncio.sleep(0.8)
        rep.check('not connected' in await text('#stConn') and await p.js("document.getElementById('btnAllOn').disabled"),
                  'Disconnect: the status says so and the controls are off')
        await click(p, '#btnConnect')
        ok = await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
        rep.check(ok, 'Connect works again without a reload')
        with open(os.path.join(out, 'log.txt'), 'w') as f:
            f.write(await p.js(LOG.replace('textContent', 'innerText')))

        print('\n== a build of 4 rows that drives 2 ==')
        await p.goto(f'{base}/g6_studio.html?sim=1&build=4&bit17=0', settle=1.5)
        await p.js('window.confirm = () => true; true')
        await click(p, '#btnConnect')
        ok = await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.rows')
        await asyncio.sleep(0.5)
        rep.check(ok and '4 rows, 2 driven' in await text('#stBoard'), 'the status line names the rows of the build and the rows driven', await text('#stBoard'))
        rep.check('19 of 20 panels' in await text('#stPanels'), 'the panel count is of the driven rows', await text('#stPanels'))
        rep.check('drives 2 of its 4 panel rows' in await p.js(LOG), 'and the log says so')
        print('\n== firmware without feature bit 17: the page sends the driven rows ==')
        await set_value(p, '#patList', 4)
        ok = await wait_for(p, 'window.G6Studio.st.patBytes && window.G6Studio.st.patBytes.index === 4 && window.G6Studio.st.pat')
        warn = await text('#patWarn')
        rep.check(ok and await p.js("!document.getElementById('patWarn').hidden") and '4 x 10 panels' in warn
                  and 'drives 2 x 10' in warn and 'rows 1 to 2 of 4' in warn and 'browser' in warn,
                  'a larger pattern is not refused: a warning names both sizes, the rows that reach the arena and the timing', warn)
        box = await p.js("(()=>{const r=document.getElementById('patWarn').getBoundingClientRect(); const c=getComputedStyle(document.getElementById('patWarn')); return {h:r.height, w:r.width, weight:c.fontWeight, border:c.borderLeftWidth};})()")
        rep.check(box['h'] > 20 and box['w'] > 200 and int(box['weight']) >= 600, 'the warning is a block of its own in bold', box)
        dim = await p.js("(()=>{const c=document.getElementById('patCanvas'); const x=c.getContext('2d'); const top=x.getImageData(100,5,1,1).data, bot=x.getImageData(100,75,1,1).data; return {h:c.height, top:top[0]+top[1]+top[2], bot:bot[0]+bot[1]+bot[2]};})()")
        rep.check(dim['h'] == 80, 'the preview shows all 4 rows of the file', dim)
        n0 = await p.js(f'{SIM}.streamed || 0')
        await set_value(p, '#patRate', 20, 'input')
        await click(p, '#btnPlay')
        await asyncio.sleep(1.5)
        n1 = await p.js(f'{SIM}.streamed || 0')
        rep.check(n1 - n0 >= 15 and await p.js(f'{SIM}.displayActive && {SIM}.lastStream.length === 4 + 20 * 203'),
                  'Play: the page sends rows 1 and 2 of each frame as streamed frames at about the rate', n1 - n0)
        rep.check(await p.js(f'{SIM}.lastStream[4 + 202] === window.G6Studio.st.range'), 'each block carries the selected range')
        rep.check('from the browser' in await text('#patNote'), 'the note says the frames come from the browser', await text('#patNote'))
        rep.check('load failed' not in await p.js(LOG), 'the controller was not asked to play the file itself')
        await click(p, '#btnStop')
        await asyncio.sleep(0.3)
        n2 = await p.js(f'{SIM}.streamed || 0')
        await asyncio.sleep(0.6)
        rep.check(await p.js(f'({SIM}.streamed || 0) === {n2} && !{SIM}.displayActive'), 'Stop ends it: no frame follows the STOP')
        await click(p, '#btnShowOne')
        await asyncio.sleep(0.3)
        rep.check(await p.js(f'({SIM}.streamed || 0) === {n2} + 1 && {SIM}.displayActive'), 'Show frame holds one frame of the larger pattern')
        await click(p, '#btnFrameNext')
        await asyncio.sleep(0.4)
        rep.check(await p.js(f'({SIM}.streamed || 0) === {n2} + 2') and 'browser' in await text('#patFrameNote'),
                  'the frame slider steps it', await text('#patFrameNote'))
        await p.shot(os.path.join(out, '05-larger-pattern-from-browser.jpg'))
        # The held frame comes from the browser. Another pattern is selected and then this one
        # again, with the display on: the page has no file now. Show frame is refused before
        # the hold is touched, and the slider never becomes a frame position on the card.
        pos0 = await p.js(f'{SIM}.log.filter((c) => c === 0x70).length')
        r0 = await p.js(f'({SIM}.blockReads || 0) + ({SIM}.blockRefused || 0)')
        held_at = await p.js("document.getElementById('patFrame').value")
        held_frame = await p.js(f'JSON.stringify(Array.from({SIM}.lastStream))')
        await set_value(p, '#patList', 2)
        await wait_for(p, "document.getElementById('patInfo').textContent.includes('No preview while the display is on')", 5)
        await set_value(p, '#patList', 4)
        await wait_for(p, "document.getElementById('patInfo').textContent.includes('4 x 10 panels') && document.getElementById('patInfo').textContent.includes('No preview while the display is on')", 5)
        rep.check(await p.js("document.getElementById('patFrame').value") == held_at and held_at != '0',
                  'the frame slider comes back at the frame that is held, not at 0', held_at)
        rep.check(await p.js('!window.G6Studio.st.patBytes') and await p.js(f'({SIM}.blockReads || 0) + ({SIM}.blockRefused || 0)') == r0,
                  'with the browser-held frame showing, selecting patterns reads no file', await text('#patInfo'))
        n3 = await p.js(f'{SIM}.streamed || 0')
        await click(p, '#btnShowOne')
        await asyncio.sleep(0.4)
        rep.check('has not read the file' in await text('#notice') and await p.js(f'({SIM}.streamed || 0) === {n3} && {SIM}.displayActive'),
                  'Show frame without the file is refused, and nothing is sent', await text('#notice'))
        await click(p, '#btnFrameNext')
        await asyncio.sleep(0.5)
        rep.check(await p.js(f'{SIM}.log.filter((c) => c === 0x70).length') == pos0 and await p.js(f'({SIM}.streamed || 0) === {n3} + 1'),
                  'the slider still steps the held frame from the browser: no frame position goes to the card pattern',
                  await text('#patFrameNote'))
        rep.check(await p.js(f'JSON.stringify(Array.from({SIM}.lastStream))') != held_frame, 'and the frame sent is the next one, not the held one again')
        # Show frame waits for the player's last frame. A reconnect during that wait: the
        # frame is not sent to the new connection.
        await click(p, '#btnAllOff')
        await p.js("document.getElementById('patList').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
        await wait_for(p, 'window.G6Studio.st.patBytes && window.G6Studio.st.patBytes.index === 4 && window.G6Studio.st.pat', 8)
        await set_value(p, '#patRate', 0.5, 'input')
        await click(p, '#btnPlay')
        await asyncio.sleep(0.4)
        playing = await p.js(f'{SIM}.displayActive && window.G6Studio.st.showing === "stream"')
        await p.js("document.getElementById('btnShowOne').click(); document.getElementById('btnConnect').click(); true")
        gone = await wait_for(p, '!window.G6Studio.session.connected', 5)
        await click(p, '#btnConnect')
        back = await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.rows', 10)
        n4 = await p.js(f'{SIM}.streamed || 0')
        await asyncio.sleep(2.6)
        rep.check(playing and gone and back and await p.js(f'({SIM}.streamed || 0) === {n4}') and await p.js('!window.G6Studio.st.showing'),
                  'a Show frame that was waiting when the page reconnected sends nothing on the new connection',
                  [playing, gone, back, await p.js(f'({SIM}.streamed || 0) - {n4}')])
        await set_value(p, '#patRate', 20, 'input')
        await click(p, '#btnAllOff')
        await set_value(p, '#patList', 1)
        # Wait for the pattern's preview, not for the warning to go: the warning is gone
        # since the display started, and the page moves its rows when the preview arrives.
        ok = await wait_for(p, PAT_1_READ, 8)
        rep.check(ok and await p.js("document.getElementById('patWarn').hidden"), 'a pattern of the right size has no warning')
        tall = PROTOCOL.replace('pattern: "grating_20px"', 'pattern: "tall_4x10"').replace('pattern_ID: 1', 'pattern_ID: 4')
        await p.js('window.G6Studio.openProtocol(%s, "tall.yaml"); true' % json.dumps(tall))
        await wait_for(p, "document.getElementById('protoLines').textContent.includes('another size')", 5)
        lines = await text('#protoLines')
        rep.check('004_tall_4x10.pat is 4 x 10 panels' in lines and 'refuses one of another size' in lines,
                  'a protocol with a larger pattern: the refusal to come is named before the run', lines)
        rep.check(not errors(), 'no console errors', errors())
        rep.check(await p.js(f'{SIM}.unknown === 0'), 'and no command the controller does not know', await p.js(f'{SIM}.unknown'))

        print('\n== a calibration record with the mark for Analog In 2 ==')
        await p.goto(f'{base}/g6_studio.html?sim=1&cal=64', settle=1.5)
        await click(p, '#btnConnect')
        ok = await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.cal')
        await wait_for(p, "document.getElementById('aiNote').textContent.includes('repeat')", 5)
        note = await text('#aiNote')
        rep.check(ok and 'Analog In 2: calibrated, repeat the calibration' in note and 'not calibrated' not in note
                  and await p.js("document.getElementById('aiNote').classList.contains('warn')"),
                  'Analog In 2 is shown as "calibrated, repeat the calibration"', note)
        rep.check('Analog In 2: calibrated, repeat the calibration' in await p.js(LOG), 'and the log says so at connect')
        rep.check(not errors() and await p.js(f'{SIM}.unknown === 0'), 'no console errors, no unknown command', errors())

        print('\n== firmware without the calibration commands, and a record that cannot be read ==')
        await p.goto(f'{base}/g6_studio.html?sim=1&cal=none', settle=1.5)
        await click(p, '#btnConnect')
        ok = await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
        await asyncio.sleep(1.2)
        rep.check(ok and await p.js(f'{SIM}.unknown === 0 && !{SIM}.log.includes(0xa7)'),
                  'firmware without the ai_cal capability gets no request for the record', await p.js(f'{SIM}.unknown'))
        note = await text('#aiNote')
        rep.check('repeat' not in note and 'could not be read' not in note, 'and the page says nothing about a record', note)
        for kind in ('refused', 'v3'):
            await p.goto(f'{base}/g6_studio.html?sim=1&cal={kind}', settle=1.5)
            await click(p, '#btnConnect')
            await wait_for(p, "document.getElementById('aiNote').textContent.includes('could not be read')", 6)
            note = await text('#aiNote')
            rep.check('Analog In 2: calibrated; its calibration record could not be read' in note
                      and await p.js("document.getElementById('aiNote').classList.contains('warn')"),
                      f'a record that is {kind}: the page says it could not be read', note)
            rep.check('whether the calibration of Analog In 2 must be repeated is not known' in await p.js(LOG),
                      'and the log says what that leaves open')
            rep.check(await p.js("window.G6Studio.session.connected && !document.getElementById('btnAllOn').disabled"),
                      'the rest of the page works')

        print('\n== link counters of the controller ==')
        await p.goto(f'{base}/g6_studio.html?sim=1', settle=1.5)
        await click(p, '#btnConnect')
        await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
        ok = await wait_for(p, "window.G6Studio.st.link && window.G6Studio.st.link.run > window.G6Studio.st.linkBase.run", 6)
        chip = await text('#stLink')
        rep.check(ok and chip.startswith('link clean') and 'commands' in chip
                  and not await p.js("document.getElementById('stLink').classList.contains('warn')"),
                  'the link chip shows a clean link and the commands the controller ran since Connect', chip)
        tip = await p.js("document.getElementById('stLink').title")
        rep.check('replies dropped: 0 since Connect' in tip and 'bad frames: 0 since Connect' in tip
                  and len(tip.split('\n')) == 8, 'its hover text has every count', tip)
        rep.check(await p.js(f'{SIM}.unknown === 0 && !{SIM}.log.includes(0x9c)'),
                  'the read is answered by the link, not by the controller model')
        await p.js('window.G6SimLinkCounters.repliesDropped += 1; true')
        ok = await wait_for(p, "document.getElementById('stLink').classList.contains('warn')", 5)
        chip = await text('#stLink')
        rep.check(ok and '1 reply dropped' in chip, 'a dropped reply turns the chip into a warning', chip)
        said = await p.js(LOG)
        rep.check('USB link: the controller counted 1 reply dropped since Connect.' in said
                  and 'takes nothing from the port for 1 s' in said, 'and the log says it')
        await asyncio.sleep(2.2)
        rep.check((await p.js(LOG)).count('USB link: the controller counted') == 1, 'once, not at every read')
        await click(p, '#stLink')
        await wait_for(p, "!document.getElementById('stLink').classList.contains('warn')", 3)
        chip = await text('#stLink')
        rep.check(chip.startswith('link clean'), 'a click starts the counts from now', chip)
        tip = await p.js("document.getElementById('stLink').title")
        rep.check('replies dropped: 0 since the counts were started here' in tip and ': 0 since Connect' not in tip,
                  'and the hover text says what the counts are counted from, not "since Connect"', tip)
        # the controller's counts go back: it restarted. Every count is then taken from 0,
        # and a fault count that comes back up to the old base is still shown.
        await p.js('window.G6SimLinkCounters.repliesDropped += 2; true')
        await wait_for(p, "document.getElementById('stLink').textContent.includes('2 replies dropped')", 5)
        await p.js('Object.keys(window.G6SimLinkCounters).forEach((k) => { window.G6SimLinkCounters[k] = 0; }); true')
        ok = await wait_for(p, "window.G6Studio.st.linkFrom === 'restart'", 5)
        rep.check(ok and 'counts went back (its counts were cleared or ran over, or it restarted)' in await p.js(LOG)
                  and 'so it has restarted' not in await p.js(LOG),
                  'counts that went back: the page says that they went back, and does not say that the controller restarted')
        await p.js('window.G6SimLinkCounters.repliesDropped += 3; true')
        ok = await wait_for(p, "document.getElementById('stLink').textContent.includes('3 replies dropped')", 5)
        tip = await p.js("document.getElementById('stLink').title")
        rep.check(ok and 'replies dropped: 3 since the counts went back' in tip,
                  'and the counts are shown from there: 3 dropped replies, not 0', (await text('#stLink'), tip))
        # A status read that gets no reply (fourth review, 2027-01-01): the chip kept the
        # sample before it ("clean"), and a click started the counts from that old sample.
        await click(p, '#stLink')
        await wait_for(p, "window.G6Studio.st.linkFrom === 'click'", 3)
        said0 = (await p.js(LOG)).count('USB link: the counts start from now.')
        await p.js('window.G6SimPort.faults.dropReplyOps.push(0x9c); true')
        ok = await wait_for(p, "document.getElementById('stLink').textContent.includes('not read')", 6)
        tip = await p.js("document.getElementById('stLink').title")
        rep.check(ok and await p.js('window.G6Studio.st.link === null') and 'The last read of the counts failed.' in tip,
                  'a status read with no reply: the link chip says "not read", not the counts of the read before', (await text('#stLink'), tip))
        rep.check('Status read failed' in await p.js(LOG), 'and the log says that the status read failed')
        await click(p, '#stLink')
        await asyncio.sleep(0.3)
        said = await p.js(LOG)
        rep.check('the counts were not read, so they cannot be started from now' in said
                  and said.count('USB link: the counts start from now.') == said0,
                  'a click then starts nothing: there is no read to start from')
        await p.js('window.G6SimPort.faults.dropReplyOps.length = 0; true')
        ok = await wait_for(p, "window.G6Studio.st.link !== null && !document.getElementById('stLink').textContent.includes('not read')", 6)
        rep.check(ok and await p.js('window.G6Studio.session.connected'),
                  'when the reads work again the counts are shown again, on the same connection', await text('#stLink'))
        rep.check(not errors(), 'no console errors', errors())

        print('\n== a controller that has not checked which panels answer ==')
        for bits, what in (('', 'with the identity read'), ('&bit11=0', 'without the identity read')):
            await p.goto(f'{base}/g6_studio.html?sim=1&scan=0{bits}', settle=1.5)
            await click(p, '#btnConnect')
            await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
            chip = await text('#stPanels')
            rep.check(chip == 'panels not scanned' and await p.js("document.getElementById('stPanels').classList.contains('warn')"),
                      f'{what}: the chip says "panels not scanned", as a warning', chip)
            rep.check('has not checked which panels answer' in await p.js("document.getElementById('stPanels').title")
                      and 'has not checked which panels answer' in await p.js(LOG)
                      and 'No panel answers' not in await p.js(LOG),
                      'the hover text and the log say what it means; no row is called empty')
            d0 = await p.js(f'{SIM}.log.filter((c) => c === 0xd0).length')
            await click(p, '#btnReadPanels')
            ok = await wait_for(p, 'window.G6Studio.st.panels.length === 20 && !window.G6Studio.st.busy', 30)
            chip = await text('#stPanels')
            rep.check(ok and chip == '19 of 20 panels', 'Read panels makes the controller check: 19 of 20 panels', chip)
            rep.check(await p.js(f'{SIM}.log.filter((c) => c === 0xd0).length') == d0 + 1
                      and await p.js("document.querySelectorAll('#panelGrid .pcell.absent').length === 1"),
                      'with one scan request; the absent panel is marked')
            # The check of which panels answer takes no check sums of the panel firmware:
            # the firmware line has nothing to compare, and that is not a difference.
            FWL = "[...document.querySelectorAll('#panelLines > *')].find(e => e.textContent.startsWith('Panel firmware'))"
            line = await p.js(FWL + '.textContent')
            rep.check(line.startswith('Panel firmware: not read.') and 'takes them when it starts' in line
                      and await p.js(FWL + ".className === ''"),
                      'the firmware line says that the controller has no check sums, and is not marked as a difference', line)
            rep.check('has not checked which panels answer' not in await p.js("document.getElementById('stPanels').title"),
                      'the hover text of the chip no longer says "not scanned"')
            rep.check(not errors() and await p.js(f'{SIM}.unknown === 0'), 'no console errors, no unknown command', errors())
        # every panel answers and agrees in what was read: neither "the same" nor a warning
        await p.goto(f'{base}/g6_studio.html?sim=1&scan=0&absent=none&uniform=1', settle=1.5)
        await click(p, '#btnConnect')
        await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
        await click(p, '#btnReadPanels')
        ok = await wait_for(p, 'window.G6Studio.st.panels.length === 20 && !window.G6Studio.st.busy', 30)
        verdict = await text('#panelVerdict')
        rep.check(ok and verdict == 'No difference found in what was read. Not read on every panel: Panel firmware.'
                  and await p.js("document.getElementById('panelVerdict').className") == 'verdict',
                  'a comparison that is not complete is not reported as a difference', verdict)
        said = await p.js(LOG)
        rep.check('No difference found in what was read.' in said and 'The controller has no check sums of the panel firmware' in said
                  and 'Not the same on every panel' not in said, 'the log says the same, and why')
        tip = await p.js("document.getElementById('stPanels').title")
        rep.check(await text('#stPanels') == '20 panels' and '\n' not in tip,
                  'with every panel found the chip says "20 panels" and its hover text has no warning left', tip)
        rep.check(not errors() and await p.js(f'{SIM}.unknown === 0'), 'no console errors, no unknown command', errors())
        await p.goto(f'{base}/g6_studio.html?sim=1&bit11=0', settle=1.5)
        await click(p, '#btnConnect')
        await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
        await click(p, '#btnReadPanels')
        await wait_for(p, 'window.G6Studio.st.panels.length === 20 && !window.G6Studio.st.busy', 30)
        rep.check(await p.js(f'!{SIM}.log.includes(0xd0)'),
                  'a list that is checked, on firmware without the identity read: no scan request')

        print('\n== a card without a panel firmware image ==')
        FW_LINE = "[...document.querySelectorAll('#panelLines > *')].find(e => e.textContent.startsWith('Panel firmware'))"
        for bits, verdict, level in (('', 'Not the same on every panel.', 'warn'),
                                     ('&uniform=1', 'No difference found. Panel firmware was compared on the first 64 KB only.', '')):
            await p.goto(f'{base}/g6_studio.html?sim=1&image=0{bits}', settle=1.5)
            await click(p, '#btnConnect')
            await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
            await click(p, '#btnReadPanels')
            ok = await wait_for(p, 'window.G6Studio.st.panels.length === 20 && !window.G6Studio.st.busy', 30)
            line = await p.js(FW_LINE + '.textContent')
            what = 'panels that differ in their tables' if not bits else 'panels that agree in everything read'
            rep.check(ok and line.startswith('Panel firmware: no difference found in the first 64 KB (9DF5BF79).')
                      and 'compared only the first 64 KB' in line and 'the same on every panel' not in line,
                      f'{what}: the firmware line says what was compared, not "the same on every panel"', line)
            rep.check(await p.js(FW_LINE + ".className === ''"), 'the line is neither marked as the same nor as a difference')
            rep.check(await text('#panelVerdict') == verdict
                      and await p.js("document.getElementById('panelVerdict').className") == ('verdict ' + level).strip(),
                      f'the verdict: {verdict}', await text('#panelVerdict'))
            rep.check('Panel firmware: no difference found in the first 64 KB' in await p.js(LOG), 'the log has the line too')
            await p.js("document.querySelectorAll('#panelGrid .pcell')[12].click(); true")  # bottom row, third cell: panel 3
            det = await text('#panelDetail')
            rep.check('Panel 3' in det and 'firmware 9DF5BF79 (check sum of the first 64 KB only)' in det,
                      'the panel detail says what its sum covers', det)
            rep.check(not errors() and await p.js(f'{SIM}.unknown === 0'), 'no console errors, no unknown command', errors())

        # Fourth review (2027-01-01): a list whose second page was refused was shown as
        # "32 panels" and compared as "every panel"; pages of two checks were joined.
        print('\n== a panel list that cannot be read in full (40 panels, two pages) ==')
        LF = 'window.G6SimController.state.listFault'
        await p.goto(f'{base}/g6_studio.html?sim=1&rows=4&absent=none&uniform=1', settle=1.5)
        await p.js(f'{LF}.refuseFrom = 32; true')
        await click(p, '#btnConnect')
        await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
        chip = await text('#stPanels')
        tip = await p.js("document.getElementById('stPanels').title")
        rep.check(chip == 'panels not read' and await p.js("document.getElementById('stPanels').classList.contains('warn')")
                  and 'not read in full: the page from panel 33 on was refused or not understood' in tip,
                  'a second page that is refused: the chip says "panels not read", as a warning, with the reason', (chip, tip))
        rep.check('The panel list was not read in full: the page from panel 33 on was refused or not understood' in await p.js(LOG),
                  'and the log says so')
        await click(p, '#btnReadPanels')
        await wait_for(p, "!window.G6Studio.st.busy && document.getElementById('panelsNote').textContent.startsWith('Not read')", 30)
        said = await p.js(LOG)
        rep.check(await p.js('window.G6Studio.st.panels.length') == 0 and 'The same on every panel' not in said
                  and (await text('#panelsNote')) == 'Not read: the panel list was not read in full.',
                  'Read panels stops there: nothing is compared, and the note says why', await text('#panelsNote'))
        await p.js(f'{LF}.refuseFrom = null; {LF}.rescanOnRead = 1; true')
        d1 = await p.js(f'{SIM}.log.filter((c) => c === 0xd1).length')
        await click(p, '#btnReadPanels')
        ok = await wait_for(p, 'window.G6Studio.st.panels.length === 40 && !window.G6Studio.st.busy', 40)
        chip = await text('#stPanels')
        rep.check(ok and chip == '40 panels' and not await p.js("document.getElementById('stPanels').classList.contains('warn')"),
                  'with every page read the list is whole: 40 panels', chip)
        rep.check(await p.js(f'{SIM}.log.filter((c) => c === 0xd1).length') == d1 + 4,
                  'a check of the panels between the two pages: the list is read again (4 page reads), not joined from two checks')
        # After a good read, a read that fails: what the good read showed is gone (review of
        # 2027-01-01: the old grid and the old "the same on every panel" stayed).
        had = await p.js("document.getElementById('panelGrid').children.length")
        await p.js(f'{LF}.refuseFrom = 32; true')
        await click(p, '#btnReadPanels')
        await wait_for(p, "!window.G6Studio.st.busy && document.getElementById('panelsNote').textContent.startsWith('Not read')", 30)
        rep.check(had == 40 and await p.js("document.getElementById('panelGrid').children.length") == 0
                  and await p.js("document.getElementById('panelVerdict').textContent") == ''
                  and await p.js('window.G6Studio.st.panels.length') == 0 and (await text('#stPanels')) == 'panels not read',
                  'a read that fails after a good one: the grid, the verdict and the count of the good read are gone',
                  (had, await text('#panelsNote'), await text('#stPanels')))
        # The FIRST page refused: the same "not read", not "every position has a panel".
        await p.js(f'{LF}.refuseFrom = 0; true')
        await click(p, '#btnReadPanels')
        await wait_for(p, "!window.G6Studio.st.busy && document.getElementById('panelsNote').textContent.startsWith('Not read')", 30)
        tip = await p.js("document.getElementById('stPanels').title")
        rep.check(await p.js('window.G6Studio.st.panels.length') == 0 and 'the controller refused the list' in tip,
                  'a first page that is refused: nothing is read from the panels, and the chip says why', tip)
        await p.js(f'{LF}.refuseFrom = null; true')
        rep.check(not errors() and await p.js(f'{SIM}.unknown === 0'), 'no console errors, no unknown command', errors())

        print('\n== Stop while Run is still reading the patterns ==')
        await p.goto(f'{base}/g6_studio.html?sim=1', settle=1.5)
        await click(p, '#btnConnect')
        await wait_for(p, 'window.G6Studio.session.connected && window.G6Studio.st.patterns.length === 4')
        await p.js('window.G6Studio.openProtocol(%s, "run.yaml"); true' % json.dumps(PROTOCOL))
        await asyncio.sleep(1.0)
        # The pattern headers are read again at Run, and each read takes 0.9 s.
        await p.js("""(() => { const s = window.G6Studio.session; const send = s.send.bind(s);
            s.send = (b, o) => (b[1] === 0x88 ? new Promise((r) => setTimeout(r, 900)).then(() => send(b, o)) : send(b, o));
            window.G6Studio.st.patterns.forEach((x) => { x.info = null; }); return true; })()""")
        trials0 = await p.js(f'{SIM}.log.filter((c) => c === 0x08).length')
        await click(p, '#btnRun')
        await asyncio.sleep(0.3)
        rep.check(await p.js('!window.G6Studio.session.running'), 'Run is still reading the patterns (not running yet)')
        await click(p, '#btnStop')
        await asyncio.sleep(2.5)
        rep.check(await p.js(f'!window.G6Studio.session.running && !{SIM}.displayActive && {SIM}.log.filter((c) => c === 0x08).length === {trials0}'),
                  'Stop pressed meanwhile: no trial is sent after the STOP and the display stays dark',
                  await p.js(f'{SIM}.log.slice(-12)'))
        rep.check('Run: not started, the display was stopped meanwhile' in await p.js(LOG), 'and the log says why the run did not start')
        await click(p, '#btnRun')
        ok = await wait_for(p, 'window.G6Studio.session.running', 6)
        rep.check(ok, 'a new Run after that starts')
        await click(p, '#btnStop')
        await asyncio.sleep(0.8)
        rep.check(await p.js(f'!window.G6Studio.session.running && !{SIM}.displayActive && {SIM}.unknown === 0') and not errors(),
                  'and Stop ends it; no console errors', errors())
    finally:
        if b:
            b.close()
        if server:
            server.shutdown()
        shutil.rmtree(profile, ignore_errors=True)
    if CLICKS_AGAIN:
        print('\n%d click(s) were sent again because the page had moved the element: %s'
              % (len(CLICKS_AGAIN), ', '.join(CLICKS_AGAIN)))
    if CLICKS_FAILED:
        print('\n%d click(s) FAILED (see click()):\n  %s' % (len(CLICKS_FAILED), '\n  '.join(CLICKS_FAILED)))
    print(f'\n=== Summary ===\n{rep.n - len(rep.failures)} / {rep.n} checks passed'
          f'{", " + str(len(CLICKS_FAILED)) + " click(s) failed" if CLICKS_FAILED else ""} · screenshots in {out}')
    return 1 if rep.failures or CLICKS_FAILED else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--out', help='screenshot directory (default: a new temp dir)')
    ap.add_argument('--chrome', help='Chrome/Edge executable (default: auto-detect or $CHROME)')
    sys.exit(asyncio.run(run(ap.parse_args())))


if __name__ == '__main__':
    main()
