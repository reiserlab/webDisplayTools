"""G6 bench page hardware pass: its end.

The script's own Stop and what it puts back after it (`leave_dark`, `own_stop`), and
the watchdog that ends a pass that hangs. The pass is `g6_bench_hw.py`.
"""
import asyncio
import os
import threading
import time

import g6_bench_hw_frame as wire
from g6_bench_hw_guard import (GET_D34, GET_MODE, GET_PWM, GET_ROLES, STOP, Guard, panel_table_frame, read_mode_record,
                                read_panel_table, read_pwm_record)


class Watchdog(threading.Thread):
    """The last resort, outside the event loop. Everything else in this script runs on one
    event loop, and something that blocks it would stop the time limit and the Stop with
    it. This thread only looks at the clock. When the pass is not over `limit` seconds
    after its start, or when the event loop has not given a sign of life (`beat`) for
    `stall` seconds, it writes Stop to the serial device itself (when the pass was armed)
    and ends the process with code 3."""

    def __init__(self, limit, fd=lambda: None, armed=lambda: False, leave=os._exit, note=None, stall=None, halt=None):
        super().__init__(daemon=True)
        self.halt = halt  # called before the Stop is written: the event loop's own writes end there (→ seconds to wait first, or None)
        self.deadline = time.monotonic() + limit
        self.stall = stall
        self.last = time.monotonic()
        self.fd, self.armed, self.leave, self.note = fd, armed, leave, note
        self.done = threading.Event()
        self.fired = False
        self.why = ''
        self.sent = 0
        # The bytes of Stop as they go on the line, made now: when the watchdog fires,
        # nothing may be left that can fail before the write.
        # (Request number 255: nobody reads the reply, the process ends.)
        self.stop_bytes = bytes(wire.command_to_wire(STOP, 255))

    def beat(self):
        """The event loop is alive."""
        self.last = time.monotonic()

    def _leave_note(self):
        try:
            with open(self.note, 'w') as f:
                f.write('%s The watchdog thread wrote Stop (0x30) to the serial device %d times and ended the process. '
                        'No reply was read: LOOK AT THE ARENA.\n' % (self.why, self.sent))
        except Exception:  # noqa: BLE001
            pass

    def run(self):
        while not self.done.wait(0.25):
            now = time.monotonic()
            if now >= self.deadline:
                self.why = 'The pass did not end in time.'
            elif self.stall is not None and now - self.last > self.stall:
                self.why = 'The event loop of the pass gave no sign of life for %.0f s.' % self.stall
            else:
                continue
            self.fired = True
            if self.halt is not None:
                try:
                    rest = self.halt()
                    if isinstance(rest, (int, float)) and rest > 0:
                        # (A device that asks for a pause before the Stop. The serial
                        # device asks for none: the marker of the Stop frame ends a
                        # request that is out in part.)
                        time.sleep(min(float(rest), 1.0))
                except Exception:  # noqa: BLE001
                    pass
            fd = self.fd()
            if fd is not None and self.armed():
                for _ in range(3):
                    try:
                        self.sent += 1 if os.write(fd, self.stop_bytes) == len(self.stop_bytes) else 0
                    except OSError:
                        pass
                    time.sleep(0.3)
            if self.note:
                # On a thread of its own: a disk that blocks must not keep the process alive.
                t = threading.Thread(target=self._leave_note, daemon=True)
                t.start()
                t.join(2.0)
            self.leave(3)
            return


def nothing_left():
    """What the end of a pass has done, before it has done anything."""
    return {'stop': False, 'reply': '', 'stopped': None, 'put_back': [], 'not_put_back': [], 'twice': False, 'record': None, 'stops': 0}


TABLE_REPLY_BYTES = 21  # a table read's payload: the panel's status byte and page 0 (`read_panel_table`)
END_SETTLE = 0.25  # s after the last reading of the display in which replies that go out of step put it in doubt


async def leave_dark(bridge, fl, res=None):
    """The script takes the port from the page and sends Stop itself, reads the mode
    record, then puts back what the page did not, and reads again what the opt-in tests
    changed (the PWM period, a panel's table). → what happened. It is written into `res`
    step by step, so a caller that gives up waiting still has what was done until then.
    No word is printed here and nothing is written to a file: the Stop depends on the
    device alone."""
    res = nothing_left() if res is None else res
    await bridge.take()
    # Also with a device that looks lost: the attempt costs nothing, and a write that fails
    # is reported by the caller.
    now = None
    for _ in range(3):
        ok, _, seen = await bridge.direct_stop()
        res['stops'] += 1
        res['reply'] = (res['reply'] + ' / asked again: ' if res['reply'] else '') + seen
        if ok and bridge.resynced and not res['twice']:
            # The reply stream had lost its framing, and the rest of an old reply may have
            # come late and looked like the acknowledgment. Stop can be repeated: a second
            # one, asked after the stream is quiet, must be acknowledged too.
            res['twice'] = True
            continue
        res['stop'] = ok
        if not ok:
            return res
        # Not only "Stop was accepted": the controller's own record of the display.
        ok, rec, seen = await bridge.direct(GET_MODE, 'script reads the mode record (0x1E)')
        now = read_mode_record(rec) if ok else None
        res['mode_record'] = rec.hex(' ') or seen
        res['record'] = now
        res['stopped'] = None if now is None else not now['running']
        if now is None or not now['running']:
            break
        # Acknowledged, and the record says that a display still runs: Stop again.
    n_lost = getattr(bridge, 'lose_count', 0)  # replies out of step, counted at the reading of the display
    todo = []
    before = fl.get('mode_before')
    if before is not None:
        # Decided on the record read just now. Without it: set the mode when the pass
        # ever changed it (setting the mode it found a second time changes nothing).
        if (now is not None and now['selected'] != before) or (now is None and fl.get('mode_touched')):
            todo.append(('the mode the pass found (%d)' % before, bytes([0x02, 0x1D, before])))
    # Digital IO 1 / 2 and 3 / 4 are put back further down, after the PWM, in an order
    # that follows the hardware: what takes an output away first, what makes one last.
    confirmed = res['stopped'] is True

    async def put(what, frame, accepted=None, wait=None, tries=None, rests=None):
        # While a display still runs, nothing is put back. Without the record, nothing
        # that makes a port an output (a "frame start" output would pulse with a display).
        # And no port becomes an output while the other side of a possible cable is one,
        # or is not known: that is the bridge's output rule (`Bridge._gate`, the same
        # path as for the page's requests). The port stays as it is, and that is reported.
        enables = Guard.output_side(frame) is not None  # the one definition of such a request (the bridge's output rule uses it too)
        if res['stopped'] is False or (enables and not confirmed):
            res['not_put_back'].append('%s (the display is not known to be stopped)' % what)
            return False
        ok, payload, seen = await bridge.direct(frame, 'script sets ' + what, wait=wait, tries=tries, **({'rests': rests} if rests is not None else {}))
        if not ok and bridge.direct_state == 'held':
            # The output rule: no byte of the request reached the device.
            res['not_put_back'].append('%s (%s)' % (what, seen[len(bridge.HELD):] if seen.startswith(bridge.HELD) else seen))
            return False
        if ok and accepted is not None and not accepted(payload):
            ok, seen = False, seen + ' (acknowledged, but not as asked: %s)' % payload.hex(' ')
        res['put_back'].append((what, ok, seen))
        return ok

    for what, frame in todo:
        await put(what, frame)
    roles = fl.get('roles')

    # The PWM of Digital IO 3 / 4, before their direction: the controller takes a duty
    # and a period only while the ports are outputs. Read first; set only what differs.
    pwm = fl.get('pwm')  # the period the pass found before its PWM test, in us
    pwm_now = pwm_seen = None
    if pwm is not None:
        ok, rec, seen = await bridge.direct(GET_PWM, 'script reads the PWM record (0x93)', tries=2)
        pwm_now, pwm_seen = (read_pwm_record(rec) if ok else None), (rec.hex(' ') or seen)
        res['pwm'] = {'found': pwm, 'now': pwm_now, 'seen': pwm_seen}
        if pwm_now and pwm_now['outputs']:
            for port in (3, 4):
                if pwm_now['duty%d' % port]:
                    await put('PWM off on Digital IO %d' % port, bytes([0x04, 0x92, port, 0, 0]))
            # Read again while the ports are still outputs (as inputs the controller takes no
            # period): a request that was acknowledged and not taken is sent once more.
            for _ in range(2):
                if not pwm_now or pwm_now['period'] == pwm:
                    break
                if not await put('the PWM period the pass found (%d us)' % pwm, bytes([0x05, 0x92]) + pwm.to_bytes(4, 'little')):
                    break
                ok, rec, seen = await bridge.direct(GET_PWM, 'script reads the PWM record after the period (0x93)', tries=2)
                pwm_now, pwm_seen = (read_pwm_record(rec) if ok else None), (rec.hex(' ') or seen)
        elif pwm_now is None:
            # The record could not be read. The period is set all the same, before the
            # ports become inputs (after that the controller takes none): setting the
            # period it already has changes nothing, and Stop has ended every duty.
            await put('the PWM period the pass found (%d us), set without the record' % pwm, bytes([0x05, 0x92]) + pwm.to_bytes(4, 'little'))
    # Digital IO 1 / 2 (roles) and 3 / 4 (direction), after the PWM. A request that takes
    # an output away goes before one that makes a port an output: the output rule holds
    # back a port that would become an output while the other side of a possible cable
    # still is one, and nothing asks a second time. (With the roles first, a pass that
    # was ended while 3 / 4 were outputs and Digital IO 1 was set to off for it
    # (--d34-free) left Digital IO 1 off: its role was held back, then 3 / 4 became
    # inputs, and the role was not asked again. Review of 2027-01-01.)
    d34 = fl.get('d34')
    ports = [('the role of Digital IO %d the pass found (code %d)' % (port, code), bytes([0x03, 0xAC, port, code]))
             for port, code in sorted((roles or {}).items())]
    if d34 and d34[0] is not None:
        ports.append(('the direction and edge recording of Digital IO 3 / 4 the pass found', bytes([0x03, 0xAE, d34[0], d34[1] or 0])))
    ports.sort(key=lambda item: Guard.output_side(item[1]) is not None)  # stable: those that make no output first
    for what, frame in ports:
        await put(what, frame)
    if roles:
        # Not only "accepted": what the controller says the roles are now. (The pass has
        # read the roles before, so the build has this command.)
        ok, rec, seen = await bridge.direct(GET_ROLES, 'script reads the roles of Digital IO 1 / 2 (0xAD)', tries=2)
        res['roles'] = {'found': dict(roles), 'now': {1: rec[0], 2: rec[2]} if ok and len(rec) == 4 else None, 'seen': rec.hex(' ') or seen}
    if d34 and d34[0] is not None:
        # Not only "accepted": what the controller says the ports are now.
        ok, rec, seen = await bridge.direct(GET_D34, 'script reads the direction of Digital IO 3 / 4 (0xAF)', tries=2)
        res['d34'] = {'found': (d34[0], d34[1] or 0), 'now': (rec[1], rec[2]) if ok and len(rec) >= 7 and rec[0] & 0x01 else None, 'seen': rec.hex(' ') or seen}
    if pwm is not None:
        if res['put_back'] or res['not_put_back']:
            ok, rec, seen = await bridge.direct(GET_PWM, 'script reads the PWM record again (0x93)', tries=2)
            pwm_now, pwm_seen = (read_pwm_record(rec) if ok else None), (rec.hex(' ') or seen)
        res['pwm'] = {'found': pwm, 'now': pwm_now, 'seen': pwm_seen}

    # The table of the panel the window-table test changed: read, and set again when it
    # is not the one the pass read before the test (session only, nothing is stored).
    win = fl.get('win')  # (panel, mode, on-times) read before the test
    if win is not None:
        panel, mode, times = win[0], win[1], list(win[2])
        get = bytes([0x02, 0xDC, panel])
        quiet = True  # False once a Stop after a failed panel request was not acknowledged: nothing more goes to the panel

        async def stop_after():
            # The firmware's rule after a table read or request that a panel did not answer
            # as asked: the panel may still wait for a read. Stop before the next request.
            nonlocal quiet
            ok, _, seen = await bridge.direct_stop()
            res['stops'] += 1
            if quiet:
                res['win_stop'] = (ok, seen)
            quiet = quiet and ok

        read_at = [None]  # losses of reply order, counted at the last table read: the table request rests on that read
        heard = True  # False: the last table read got no answer that can be told (no reply, or replies out of step), which is not "the panel has no table"

        async def read(what):
            # One try (a panel answers within 2 s or not at all): the end has a time limit.
            # A second one only when the first got no reply that can be told as its answer.
            nonlocal heard
            for _ in range(2):
                ok, rec, seen = await bridge.direct(get, what, wait=3.0, tries=1)
                # Heard: a refusal, or an acknowledged reply with a table page of the
                # format this script knows. An acknowledged reply that is shorter, or a
                # page of another format, is no answer about the panel: it is asked for
                # once more.
                heard = bridge.direct_state == 'refused' or (ok and len(rec) >= TABLE_REPLY_BYTES and rec[1] == 1)
                read_at[0] = getattr(bridge, 'lose_count', 0)
                if not ok and res['stopped'] is not False:
                    await stop_after()
                if heard or not quiet:
                    break
            return (read_panel_table(rec) if ok else None), (rec.hex(' ') or seen)

        table, table_seen = await read('script reads the table of panel %d (0xDC)' % panel)
        res['win'] = {'panel': panel, 'found': (mode, times), 'now': table, 'seen': table_seen}
        what = 'the table panel %d had before the window-table test (%s ns)' % (panel, ', '.join(map(str, times)))
        if table == (mode, times):
            pass
        elif not fl.get('win_changed') or (table is not None and fl.get('win_test') is not None and table != (mode, list(fl['win_test']))):
            # The pass sent no table request, or the panel has a table that is neither the
            # one the pass read nor its test table: not the pass's own change. It is left,
            # and reported.
            res['win_conflict'] = table is not None
        elif not quiet:
            res['not_put_back'].append(what + ' (the Stop after its failed read was not acknowledged)')
        elif table is None and not heard:
            # Not "the panel gives no table" (a refusal: the controller says that the
            # panel did not answer): the controller's answer could not be told (no
            # reply, replies out of step, or an acknowledged reply that is too short for
            # a table page, twice). What the panel has is not known, so nothing is written
            # over it.
            res['not_put_back'].append(what + ' (the read of the panel\'s table got no answer that could be told as a table or a refusal: what the panel has is not known)')
        else:
            took = await put(what, panel_table_frame(panel, mode, times), accepted=lambda p: len(p) == 4 and p[0] == p[1] == panel and p[2] == 1 and p[3] == 0, wait=5.0, tries=1,
                             rests=read_at[0])
            if res['stopped'] is not False:
                if not took:
                    await stop_after()
                if quiet:
                    # Read again whatever the request's result says: what the panel has now.
                    table, table_seen = await read('script reads the table of panel %d again (0xDC)' % panel)
                else:
                    table, table_seen = None, 'not read: the Stop before the read was not acknowledged (%s)' % res['win_stop'][1]
        res['win'] = {'panel': panel, 'found': (mode, times), 'now': table, 'seen': table_seen}

    if res['put_back']:
        ok, rec, seen = await bridge.direct(GET_MODE, 'script reads the mode record again (0x1E)')
        res['record_after'] = read_mode_record(rec) if ok else None
    if res['stopped'] is True:
        # "No display is running" rests on one reply. Replies that go out of step with
        # requests right after it (a write that failed, a request without a reply) put it
        # in doubt: the record is read once more after a fresh start, Stop is sent again
        # when it says "running", and what is read then stands. Still out of step after
        # that: not confirmed.
        await asyncio.sleep(END_SETTLE)
        if getattr(bridge, 'lose_count', 0) != n_lost:
            res['doubt'] = getattr(bridge, 'order_lost', None)
            ok, rec, seen = await bridge.direct(GET_MODE, 'script reads the mode record once more: replies went out of step after its first reading (0x1E)')
            again = read_mode_record(rec) if ok else None
            if again is not None and again['running']:
                await bridge.direct_stop()
                res['stops'] += 1
                ok, rec, seen = await bridge.direct(GET_MODE, 'script reads the mode record after that Stop (0x1E)')
                again = read_mode_record(rec) if ok else None
            n_now = getattr(bridge, 'lose_count', 0)
            await asyncio.sleep(END_SETTLE)
            if getattr(bridge, 'lose_count', 0) != n_now:
                again = None
            res['mode_record'] = rec.hex(' ') or seen
            res['record'] = again
            res['stopped'] = None if again is None else not again['running']
    if getattr(bridge, 'lose_count', 0) != n_lost and (res['put_back'] or any(k in res for k in ('roles', 'pwm', 'd34', 'win'))):
        # What the end read back (roles, direction, PWM, a panel's table) was read while
        # replies were out of step, or before they went out of step: it may be the
        # answer to another request. It is reported, and it is not taken as proof.
        res['out_of_step'] = getattr(bridge, 'order_lost', None) or 'replies went out of step'
    return res


async def own_stop(bridge, guard, fl, rep, limit=40.0):
    """The end of every pass. First the device: the script takes the port and, when the
    pass was armed, sends its own Stop. Only then the words about it. → what happened
    (None when the pass only read and no Stop was sent)."""
    left = None
    if not guard.armed:
        # The pass has only read (the guard let nothing else through). A controller it
        # turned away from is left as it is.
        try:
            await asyncio.wait_for(bridge.take(), 5)
        except BaseException:  # noqa: BLE001
            pass
    else:
        left = nothing_left()
        # A panel's table is the pass's to set again only when the bridge wrote a table
        # request to the device (also one whose reply was lost), and then only when the
        # panel has the test table of this pass or none that can be read.
        if guard.table_sent:
            fl['win_changed'] = True
        if guard.table_test is not None:
            fl['win_test'] = list(guard.table_test)
        try:
            await asyncio.wait_for(leave_dark(bridge, fl, left), limit)
        except BaseException as e:  # noqa: BLE001 — a failed Stop is reported, not raised
            # What was done until here stays in `left`: a Stop that was acknowledged
            # before a later step ran out of time is still an acknowledged Stop.
            left['error'] = ('the end of the pass took longer than %.0f s' % limit) if isinstance(e, asyncio.TimeoutError) else repr(e)[:300]
    rep.head('The script\'s own Stop')
    if left is None:
        rep.note('no Stop sent', 'the pass only read from the controller: the guard on the wire let no other request through (%d reads, %d held back)' % (guard.reads, guard.held))
        return left
    trouble = bridge.lost if bridge.lost is not None else bridge.write_failed
    if not rep.check(left['stop'], 'the script\'s own Stop (0x30), sent after it took the port from the page, is acknowledged (a reply frame with status 0 and echo 0x30)',
                     (left.get('error') or '') + ' ' + left['reply']):
        if trouble is not None:
            rep.check(False, 'the serial device was lost or took no bytes: the script\'s Stop did not get through. THE STATE OF THE ARENA IS NOT KNOWN', repr(trouble))
        else:
            rep.check(False, 'THE STATE OF THE ARENA IS NOT KNOWN: Stop was not acknowledged', 'look at the arena, or connect and press STOP')
    else:
        if trouble is not None:
            rep.note('the serial device had failed before', 'and the script\'s Stop still got through: %r' % (trouble,))
        if left['twice']:
            rep.note('Stop was sent twice', 'the reply stream was not readable as frames when the script took the port, so one acknowledgment was not taken as proof: ' + left['reply'])
        if left.get('doubt'):
            rep.note('the mode record was read once more', 'replies went out of step with requests after its first reading (%s); what is said below is the later reading' % left['doubt'])
        if left['stopped'] is None:
            rep.check(False, 'after Stop the controller\'s mode record could be read. It could not: Stop was acknowledged, but THAT NO DISPLAY IS RUNNING IS NOT CONFIRMED', left.get('mode_record'))
        else:
            rep.check(left['stopped'], 'after it, the controller\'s mode record (read by the script) says that no display is running'
                      + ('' if left['stopped'] else '. IT SAYS THAT A DISPLAY RUNS, after %d Stops' % left['stops']), left.get('mode_record'))
    if left['stop'] and left.get('error'):
        open_ = [what for key, what in (('pwm', 'the PWM period of Digital IO 3 / 4'), ('d34', 'the direction of Digital IO 3 / 4'), ('win', 'the table of the panel of the window-table test'))
                 if fl.get(key) is not None and key not in left]
        if fl.get('roles') or fl.get('d34') or fl.get('mode_touched'):
            open_.append('the mode, the roles and the direction of the digital ports, as far as they are not listed below as set again')
        rep.check(False, 'the end of the pass ran to its end. It did not: what follows is what was done until then', left['error']
                  + ('. Not read again, so not known to be as found: ' + '; '.join(open_) if open_ else ''))
    if left.get('out_of_step'):
        rep.check(False, 'replies of the controller stayed in step while the end of the pass put things back and read them again. They did not: '
                         'what is listed below as read back may be the answer to another request. LOOK AT THE ARENA, or read the settings again', left['out_of_step'])
    for what, ok, seen in left['put_back']:
        rep.check(ok, 'the script sets again: ' + what, seen)
    for what in left.get('not_put_back', []):
        rep.check(False, 'NOT put back: ' + what)
    if left['put_back']:
        after = left.get('record_after')
        before = fl.get('mode_before')
        rep.check(bool(after) and not after['running'] and (before is None or after['selected'] == before),
                  'after that the mode record says: no display is running, and the mode is the one the pass found', after)
    pw = left.get('pwm')
    if pw:
        now = pw['now']
        why = ''
        if now and now['period'] != pw['found'] and not now['outputs']:
            why = ('. IT IS %d us: the controller takes a period only while Digital IO 3 / 4 are outputs, and the pass leaves them as inputs; '
                   'a restart of the controller sets its own' % now['period'])
        rep.check(bool(now) and now['period'] == pw['found'] and not now['duty3'] and not now['duty4'],
                  'at the end the PWM record (read by the script) says: the period is the one the pass found (%d us), and no PWM runs%s' % (pw['found'], why), pw['seen'])
    rl = left.get('roles')
    if rl:
        same = rl['now'] is not None and all(rl['now'].get(port) == code for port, code in rl['found'].items())
        rep.check(same, 'at the end the controller says (read by the script): Digital IO 1 / 2 have the roles the pass found'
                  + ('' if same else '. THEY DO NOT: found %s, now %s' % (rl['found'], rl['now'])), rl['seen'])
    d3 = left.get('d34')
    if d3:
        rep.check(d3['now'] == d3['found'], 'at the end the controller says (read by the script): Digital IO 3 / 4 have the direction and the edge recording the pass found'
                  + ('' if d3['now'] == d3['found'] else '. THEY DO NOT: found %s, now %s' % (d3['found'], d3['now'])), d3['seen'])
    ws = left.get('win_stop')
    if ws:
        rep.check(ws[0], 'after a table read or request that the panel did not answer as asked, the script\'s Stop is acknowledged before the next request to the panel', ws[1])
    wn = left.get('win')
    if left.get('win_conflict'):
        rep.check(False, 'panel %d has a table that is not the one the pass read and not one the pass set (it sent %s): it is left as it is'
                  % (wn['panel'], 'a table request' if fl.get('win_changed') else 'no table request'), wn['seen'])
    if wn:
        rep.check(wn['now'] == wn['found'], 'at the end panel %d has the table it had before the window-table test (read by the script: %s ns)'
                  % (wn['panel'], ', '.join(map(str, wn['found'][1]))), wn['seen'])
    return left
