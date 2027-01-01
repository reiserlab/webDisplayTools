"""G6 bench page hardware pass: what goes on the wire, and what may.

The requests the script sends itself (in the command form), the readers of the
controller's records and the allow list between the page and the controller (`Guard`).
How a command and a reply are written on the wire is in `g6_bench_hw_frame.py`, and
nowhere else: `Frames` here is its reply reader under the name the pass has always used.
No device, no browser and no file is touched here. The pass is `g6_bench_hw.py`; its
header says what the guard is for.
"""
import collections
import time

import g6_bench_hw_frame as wire

Frames = wire.Replies  # the controller's byte stream as replies (status, opcode, payload)

STOP = bytes([0x01, 0x30])
GET_MODE = bytes([0x01, 0x1E])  # the mode record: byte 7 bit 0 = a display is running
GET_PWM = bytes([0x01, 0x93])   # the PWM record of Digital IO 3 / 4
GET_D34 = bytes([0x01, 0xAF])   # their direction and edge recording
GET_ROLES = bytes([0x01, 0xAD])  # the roles and levels of Digital IO 1 / 2
GET_FW = bytes([0x01, 0xCB])    # the firmware record
FW_RECORD_BYTES = 46            # the firmware record (0xCB); byte 3 bit 7 = this build has Digital IO 3 / 4
FW_RECORD_VERSION = 2           # the version of that record (its byte 0) this script knows (read on the bench controller, 2026-12-31)
FW_ROWS_MAX, FW_COLS_MAX = 6, 24  # more panel rows or columns than any G6 build has


def fw_record_known(payload):
    """Is this the firmware record this script knows (its length and version), with
    fields a build can have? [version, active rows, columns, flags, sha (8 hex digits),
    build date (YYYY-MM-DD), branch (24 bytes of text, padded with zeros)]. A record of
    zeros, or one of a build made without git ("unknown"), says nothing about the build.
    (The bench controller on 2026-12-31: 02 04 0a fc, 4e666984, 2026-12-30,
    claude/fw-modes-range-54.)"""
    p = bytes(payload)
    if len(p) != FW_RECORD_BYTES or p[0] != FW_RECORD_VERSION:
        return False
    if not (1 <= p[1] <= FW_ROWS_MAX and 1 <= p[2] <= FW_COLS_MAX):
        return False
    if any(c not in b'0123456789abcdef' for c in p[4:12]):
        return False
    d = p[12:22]
    if not (d[4:5] == b'-' and d[7:8] == b'-' and (d[:4] + d[5:7] + d[8:]).isdigit()):
        return False
    branch = p[22:46].rstrip(b'\x00')
    return bool(branch) and all(0x20 < c < 0x7F for c in branch)
RANGE_MIN = 2  # nothing in this pass is brighter (range 0 = full light)
RANGE_MAX = 6


class HeldBack(Exception):
    """A request that was let through, and whose grant ended before the device took its
    first byte: it is not written."""


class Guard:
    """What the page may write to the controller in this pass, read on the wire.

    The page is what the pass tests, so the pass does not trust it with the arena: every
    request of the page is read here BEFORE it goes to the device. This is an allow
    list: a request goes through only when its command, its length and its arguments are
    ones this pass uses. Everything else is held back, whatever it is (a write to the SD
    card, panel programming, a stored setting, a command this script has never heard of).

    Two phases. Until the pass calls `arm()` only reads go through. After it, also:
    Stop, All off, all on / a pattern / a streamed frame with a range named in the
    request and no brighter than `floor`, the mode, the panel identity read (0xD0
    action 2) and the check of which panels answer (0xD0 action 0). The third action
    of that command, the check sums of the panel firmware (action 1), is held back.

    Some requests are safe only after others, so the guard keeps state:
      - a frame position (0x70) shows a frame of the open pattern. Inside a trial it has
        the trial's range; after All off, Stop or all on it has the range STORED IN THE
        FILE, which this pass does not control. So it goes through only while a trial
        that named a range, has no end time and was acknowledged by the controller is
        the display in force;
      - Digital IO 1 / 2 may be cabled to 3 / 4. THE rule against two outputs on one
        cable is in one place: every request that makes a port an output or drives it
        (`output_read` says which) is written by the bridge only right after a read of
        the other side that the bridge made itself, on a wire with no reply open, and
        that `output_ok` accepts (`Bridge._gate`; the same path for the page's requests
        and for the script's own at the end of the pass). Before that, the pass must
        have granted the port for one check (`grant_dio`, `grant_d34`): the grant says
        WHEN the page may touch a port, and it looks at the replies read so far, so that
        the pass can skip a check instead of ending on a held-back request. The grant
        is not the rule;
      - a session-only window table goes to ONE panel, the one the pass has granted
        (`grant_table`: after the script read that panel's table on the wire, so it is
        known what to set again), and never to a range of panels;
      - the Qwiic bus, Analog Out, the digital ports and the window table go through
        only with their option.

    The first request that is held back closes the guard for good: nothing the page
    writes after it reaches the device."""

    # Reads: command -> the length bytes it may have. They change nothing on the controller.
    READS = {0xC2: (1,), 0xD1: (1, 2), 0xCB: (1,), 0xD2: (1,), 0x1E: (1,), 0x95: (1,), 0x9B: (1,), 0xAF: (1,),
             0x93: (1,), 0xA1: (1,), 0xAD: (1,), 0xA7: (1,), 0xCA: (1,), 0x80: (1,), 0x82: (3,), 0x97: (6,),
             0xD4: (1,), 0x88: (3,), 0x8C: (8, 9), 0x72: (1,), 0xDE: (1, 2), 0xD8: (1,), 0xDC: (2,), 0xA4: (1,),
             0x9C: (1,),
             # Not a read: the session sends it once at Connect, to end an upload that an
             # earlier page left open. It stores nothing and changes no display or output.
             0x8D: (1,)}
    # A block read (0x8C) has two lengths in the command form: 8 when the block is at most
    # 255 bytes (the length narrowed to one byte), 9 with the 16-bit length of the wire
    # (the page's own reader asks for 480 bytes a block).
    # Not a read of this pass: a pattern file as a raw stream (0x84). Its answer is not
    # reply frames, and the guard reads the replies. The page reads pattern files in
    # blocks (0x8C); on firmware without them it reads no file.
    RAW = ()
    FRESH = 3.0  # seconds for which a reply read on the wire counts as "read at this moment"
    # Changes of an armed pass: command -> the length bytes it may have.
    CHANGES = {0x30: (1,), 0x00: (1,), 0xFF: (2,), 0x08: (13,), 0x1D: (2,), 0x70: (3,), 0xD0: (2,)}
    ENDS_TRIAL = (0x30, 0x00, 0xFF, 0x1D, 0xD0, 0xDD)  # after these a frame position has no trial behind it
    QWIIC = {0xB0: (1,), 0xB1: tuple(range(4, 4 + 65))}
    AO = {0xA0: (3,)}
    DIO = {0xAC: (3,), 0xAA: (3,)}
    D34 = {0xAE: (3,), 0x92: (4, 8)}
    WINDOWS = {0xDD: (13,)}
    BLOCKS = (203, 53)  # bytes of one panel in a streamed frame, at 16 and at 2 levels
    PANELS_MAX = 48

    def __init__(self, floor, ao=False, dio=(), d34=False, windows=False, qwiic=False, need_frame=False):
        self.floor = floor
        # Nobody is at the arena: a digital port becomes an output only when the controller
        # itself said, in a feature list this script read on the wire, that it speaks the
        # command frame (what the output rule rests on: replies with a request number).
        self.need_frame = bool(need_frame)
        self.dio = frozenset(int(x) for x in dio)
        self.d34 = bool(d34)
        self.may_drive = set()  # of Digital IO 1 / 2: granted by the pass for one check
        self.on_absence = False  # that grant rests on "this build has no Digital IO 3 / 4"
        self.may_d34 = False    # Digital IO 3 / 4 may be outputs: granted by the pass for one check
        self.may_table = None   # the one panel that may get a session-only window table
        self.table_found = None  # (mode, on-times) of that panel, read on the wire before the grant
        self.trial_cut = 0      # times a reply (a refusal, replies that did not read as frames) ended a trial
        self.pos_cut = 0        # `trial_cut` when the last frame position was let through
        self.trial = 'none'     # 'live': a trial a frame position may follow was written and acknowledged
        self.trials = collections.deque()  # one entry a trial request written and not yet answered: True = it does not end by itself
        self.allow = dict(self.CHANGES)
        if qwiic:
            self.allow.update(self.QWIIC)
        if ao:
            self.allow.update(self.AO)
        if self.dio or self.d34:
            self.allow.update(self.DIO)
        if self.d34:
            self.allow.update(self.D34)
        if windows:
            self.allow.update(self.WINDOWS)
        self.armed = False
        self.displays = True    # False: this firmware has no ranges, so no display request goes through
        # What the controller itself said, read on the wire by this script (not by the page):
        self.mode_seen = None   # (time, mode record or None) of the last 0x1E reply
        self.roles_seen = None  # (time, (role of Digital IO 1, of 2) or None) of the last 0xAD reply
        self.d34_seen = None    # (time, 'inputs' | 'outputs' | 'none' | 'unknown') of the last 0xAF reply
        self.features = None    # the feature bits of the last 0xC2 reply (None: it reported none)
        self.fw_dio34 = None    # the last 0xCB reply: does this build have Digital IO 3 / 4 (None: not read)
        # Replies so far to the mode read, the role read and the direction read (also a
        # refusal). "A reply after this point": the caller takes the count before its read
        # and gives it as `since`; a read that got no answer then grants nothing.
        self.mode_n = self.roles_n = self.d34_n = 0
        self.mode_proof_n = 0   # mode records whose request had a number of its own (see `reply`)
        self.mode_proof = None  # the last of them
        # Reads of these three records that the page asked, that were written to the
        # device and have no reply yet. The bridge gives the guard only the reply that
        # carries the number and the opcode of the oldest open request. While a read of
        # a record is open, what the guard last saw of that record is older than a
        # question that is already out (the page's status poll asks the same once a
        # second), so nothing is armed or granted then. A read whose reply never comes
        # is taken off here when a later request is answered (`no_reply`).
        self.open = {0x1E: 0, 0xAD: 0, 0xAF: 0}
        self.d34_there = False  # a reply about Digital IO 3 / 4 has said that the ports are there (never taken back)
        self.roles_answered = False  # the controller has answered a read of the roles of Digital IO 1 / 2 (the build has 0xAD)
        self.fw_first = None    # the first firmware record (0xCB) read in this pass: the build does not change in a pass
        self.pwm_seen = None    # (time, PWM record or None) of the last 0x93 reply
        self.pwm_n = 0          # replies to 0x93 so far (also a refusal): "a reply after this point"
        self.table_asked = None  # the panel of the last table read (0xDC) that went to the device
        self.table_seen = None  # (time, panel, (mode, on-times) or None) of the last 0xDC reply
        self.table_n = 0        # replies to 0xDC so far
        self.table_open = 0     # table reads that went out and have no reply yet
        self.table_test = None  # the test table of the granted panel (on-times)
        self.may_tables = ()    # the (mode, on-times) a table request for the granted panel may carry
        self.set_n = 0          # replies to a table request (0xDD) so far
        self.table_sent = 0     # table requests (0xDD) the bridge wrote to the device
        self.stop_ok = 0        # acknowledged Stops (status 0, echo 0x30) so far
        self.set_seen = None    # the payload of the last one with status 0, None after a refusal
        self.table_mixed = False  # two were open at once: whose reply is whose is not known
        self.found_running = False  # a mode record before the pass was armed said "a display runs"
        self.framing_lost = False   # the replies did not read as frames at some point
        self.closed = None  # the reason the guard closed, once it has
        self.buf = bytearray()
        self.reads = 0
        self.cancels = 0    # 0x8D: an upload left open is ended
        self.writes = 0     # forwarded requests that are not reads
        self.raw = False    # a raw stream was asked for
        self._raw_was = []  # `raw` before each read that `sent` counted (for `unsent`)
        self._ranges = []   # the range of each display that `sent` counted (for `unsent`)
        self._last_refused = None  # (reason, frame) of the last request in `refused`
        self.shown = {'all on': 0, 'pattern': 0, 'streamed frame': 0}
        self.brightest = None
        self.refused = []   # (reason, first bytes), the first 20
        self.held = 0       # requests and writes of the page that were held back

    def _fresh(self, seen, now):
        return seen is not None and (time.monotonic() if now is None else now) - seen[0] <= self.FRESH

    def arm(self, displays=True, since=None, now=None, proof_since=None):
        """From here the pass changes things on the controller, and it ends with Stop.
        → None, or the reason the pass may not be armed: the script itself must have read
        on the wire, in the last seconds, a mode record of the controller that says that
        no display is running, and none before it that said one was. `since` = a value of
        `mode_n` taken before a read: only a reply that came after it counts.
        `proof_since` = a value of `mode_proof_n` taken before a read that was given a
        request number of its own (`Bridge.protect`): the pass is armed only when such a
        record came after it and says the same. A record read with a number of the page's
        sequence could be a second copy of an old one (the numbers come round)."""
        if self.framing_lost:
            return 'the replies of the controller did not read as frames at some point: what it said is not known'
        if self.found_running:
            return 'a mode record of the controller, read on the wire before this point, said that a display was running'
        if not self._fresh(self.mode_seen, now):
            return 'no mode record of the controller was read on the wire in the last %.0f s' % self.FRESH
        if since is not None and self.mode_n <= since:
            return 'the read of the mode record that was made for this got no reply'
        if self.open[0x1E]:
            return 'a read of the mode record is still unanswered: whose reply the last one was is not known'
        rec = self.mode_seen[1]
        if rec is None:
            return 'the last mode record on the wire did not read as one'
        if rec['running']:
            return 'the last mode record on the wire says that a display is running'
        if proof_since is not None:
            if self.mode_proof_n <= proof_since:
                return ('no mode record came whose request had a request number of its own: one with a number of the page\'s sequence '
                        'could be a second copy of an old record')
            if self.mode_proof is None or self.mode_proof['running']:
                return 'the mode record read with a request number of its own does not say that the display is stopped'
        self.displays = bool(displays)
        self.armed = True
        return None

    def outputs_seen(self, since=None, now=None):
        """→ (roles of Digital IO 1 / 2 or None, direction of 3 / 4 or None): what the
        controller said in the last seconds, None for what it did not say. `since` =
        (a value of `roles_n`, a value of `d34_n`) taken before a read: only a reply that
        came after it counts, and none while a read of that record is unanswered."""
        roles = self._fresh(self.roles_seen, now) and (since is None or (self.roles_n > since[0] and not self.open[0xAD]))
        d34 = self._fresh(self.d34_seen, now) and (since is None or (self.d34_n > since[1] and not self.open[0xAF]))
        return (self.roles_seen[1] if roles else None, self.d34_seen[1] if d34 else None)

    def d34_build(self):
        """Does this build have Digital IO 3 / 4? → False only when the firmware record the
        script read on the wire says no AND no reply about the ports has ever said that
        they are there; True when the record or such a reply says they are; None: not known."""
        said = self.d34_seen[1] if self.d34_seen else None
        if self.fw_dio34 or self.d34_there:
            return True
        if self.fw_dio34 is False and said in (None, 'none'):
            return False
        return None

    def grant_dio(self, port, d34_absent=False, since=None, now=None):
        """`port` (1 or 2) may be an output until `revoke_dio`, or until a reply about
        Digital IO 3 / 4 that does not say "inputs" or "not there". → None, or the reason
        it is not granted. Needed: a reply of the controller, read on the wire in the last
        seconds, that Digital IO 3 / 4 are inputs or not there. `since` = a value of
        `d34_n` taken before a read: only a reply that came after it counts. `d34_absent`:
        the page does not ask, because this build has no such ports; that counts only when
        the firmware record the script read on the wire itself says the same."""
        if self.closed:
            return 'a request of the page was held back before this: nothing is granted any more'
        if port not in self.dio:
            return 'Digital IO %d was not asked for' % port
        if self.need_frame and not self.says_frame():
            return self.NO_FRAME
        if self.may_d34:
            return 'Digital IO 3 / 4 may be outputs at this moment'
        if self.framing_lost:
            return 'the replies of the controller did not read as frames at some point'
        if self.open[0xAF]:
            return 'a read of Digital IO 3 / 4 is still unanswered: whose reply the last one was is not known'
        # A reply that speaks against it counts however old it is, and whatever the page
        # says: it stands until a later reply says "inputs" or "not there". Only a reply
        # that allows the output must be a new one.
        if self.d34_seen is not None and self.d34_seen[1] not in ('inputs', 'none'):
            return 'the controller\'s last reply about Digital IO 3 / 4 says that they are %s' % self.d34_seen[1]
        if self.d34_seen is not None and self.d34_seen[1] == 'none' and (self.d34_there or self.fw_dio34):
            return ('the controller\'s last reply says that Digital IO 3 / 4 are not there, and an earlier one or the '
                    'firmware record said that they are: which of the two holds is not known')
        absent = False
        if self._fresh(self.d34_seen, now) and (since is None or self.d34_n > since):
            pass
        elif not d34_absent:
            return ('no reply of the controller about Digital IO 3 / 4 was read on the wire in the last %.0f s'
                    '%s' % (self.FRESH, '' if since is None else ', or the read that was made for this got no reply'))
        elif self.d34_build() is not False:
            return ('the page does not ask about Digital IO 3 / 4, and the script has not read on the wire that this build '
                    'has none (the firmware record: %s; the last reply about the ports: %s)'
                    % ({None: 'not read', True: 'it has them', False: 'it has none'}[self.fw_dio34], self.d34_seen[1] if self.d34_seen else 'none came'))
        else:
            absent = True
        self.may_drive.add(port)
        self.on_absence = absent
        return None

    def revoke_dio(self, port):
        self.may_drive.discard(port)

    NO_FRAME = ('nobody is at the arena (no --attended), and the controller has not said, in a feature list read on the wire, '
                'that it speaks the command frame (bit %d of its 0xC2 reply): no digital port becomes an output' % wire.FEATURE_BIT)

    def says_frame(self):
        """Did the controller's last feature list (0xC2), read on the wire by this script,
        say that it speaks the command frame?"""
        return self.features is not None and bool(self.features >> wire.FEATURE_BIT & 1)

    def grant_d34(self, since=None, now=None):
        """Digital IO 3 / 4 may be outputs until `revoke_d34`, or until a reply about the
        roles of Digital IO 1 / 2 that does not say "no output". → None, or the reason it
        is not granted. Needed: a reply of the controller, read on the wire in the last
        seconds, that Digital IO 1 and 2 are not outputs. `since` = a value of `roles_n`
        taken before a read: only a reply that came after it counts."""
        if self.closed:
            return 'a request of the page was held back before this: nothing is granted any more'
        if not self.d34:
            return 'Digital IO 3 / 4 were not asked for'
        if self.need_frame and not self.says_frame():
            return self.NO_FRAME
        if self.may_drive:
            return 'Digital IO %s may be an output at this moment' % ' and '.join(map(str, sorted(self.may_drive)))
        if self.framing_lost:
            return 'the replies of the controller did not read as frames at some point'
        if not self._fresh(self.roles_seen, now):
            return 'no reply of the controller about the roles of Digital IO 1 / 2 was read on the wire in the last %.0f s' % self.FRESH
        if since is not None and self.roles_n <= since:
            return 'the read of the roles of Digital IO 1 / 2 that was made for this got no reply'
        if self.open[0xAD]:
            return 'a read of the roles of Digital IO 1 / 2 is still unanswered: whose reply the last one was is not known'
        if self.roles_seen[1] is None:
            return 'the controller\'s last reply about the roles of Digital IO 1 / 2 was a refusal or did not read as roles'
        if any(code >= 2 for code in self.roles_seen[1]):
            return 'the controller\'s last reply says that Digital IO 1 / 2 have the roles %s: an output' % (self.roles_seen[1],)
        self.may_d34 = True
        return None

    def revoke_d34(self):
        self.may_d34 = False

    def pwm_found(self, since=None, now=None):
        """→ the PWM record of Digital IO 3 / 4 as the controller's LAST reply gave it
        (period, duties, direction), or None: no reply in the last seconds, a refusal, a
        reply that does not read as the record. `since` = a value of `pwm_n` taken before
        a read: only a reply that came after it counts (an older record is no answer)."""
        if since is not None and self.pwm_n <= since:
            return None
        return self.pwm_seen[1] if self._fresh(self.pwm_seen, now) else None

    def table_now(self, panel, since=None, now=None):
        """→ (mode, on-times) of `panel` as the controller's last table reply gave it, or
        None: none in the last seconds, not for this panel, not a table the script can
        set again, or a reply that cannot be told from that of another read (two reads
        were open at once). `since` = a value of `table_n` taken before a read."""
        if since is not None and self.table_n <= since:
            return None
        seen = self.table_seen
        return seen[2] if self._fresh(seen, now) and seen[1] == panel else None

    def grant_table(self, panel, since=None, now=None):
        """`panel` may get a session-only window table until `revoke_table`. → None, or the
        reason it is not granted. Needed: the table this panel uses, read on the wire in
        the last seconds, in a form the script can set again. It is kept in `table_found`."""
        if self.closed:
            return 'a request of the page was held back before this: nothing is granted any more'
        if 0xDD not in self.allow:
            return 'the window-table test was not asked for'
        if self.framing_lost:
            return 'the replies of the controller did not read as frames at some point'
        table = self.table_now(panel, since, now)
        if table is None:
            return ('no table of panel %s that could be set again was read on the wire in the last %.0f s '
                    '(not read, not the table the scan runs, or outside the limits of a request)' % (panel, self.FRESH))
        self.may_table, self.table_found = panel, table
        # The test table is not the panel's own, so Revert has something to give back:
        # each on-time 100 ns shorter (never longer, so never over a limit). The panel
        # may get this one and the one it had, and no other.
        test = [max(0, w - 100) for w in table[1]]
        self.table_test = [100, 100, 100, 100] if test == list(table[1]) else test
        self.may_tables = ((table[0], tuple(table[1])), (table[0], tuple(self.table_test)))
        return None

    def revoke_table(self):
        self.may_table, self.may_tables = None, ()

    def reply(self, status, echo, payload=b'', now=None, proof=True):
        """A reply frame of the controller, as the bridge reads it. `proof`: its request
        had a request number that no request with this opcode had before in this pass (the
        bridge says so), so the reply cannot be a second copy of an earlier answer. Without
        it an acknowledged Stop is not counted and a mode record does not arm the pass.

        What the controller said last about a record replaces what it said before, also
        when it refused or the reply does not read as the record: the older one is no
        answer to the newer question. And a grant that was given ends with the reply that
        no longer supports it: the next output request for that side is held back, which
        ends the pass."""
        now = time.monotonic() if now is None else now
        ok = status == 0
        if echo in self.open:
            self.open[echo] = max(0, self.open[echo] - 1)
        if echo == 0x93:
            self.pwm_n += 1
            self.pwm_seen = (now, read_pwm_record(payload) if ok else None)
            if self.pwm_seen[1] and self.pwm_seen[1]['present']:
                # Also the PWM record says that Digital IO 3 / 4 are there, and whether
                # they are outputs.
                self.d34_there = True
                if self.pwm_seen[1]['outputs']:
                    self.may_drive.clear()
        elif echo == 0xDC:
            # A table reply carries no panel number. It is the answer to the one read that
            # is open; with two open at once (the page gave up on one, and its reply may
            # still come) no reply is taken as a panel's table until all are answered.
            self.table_n += 1
            clear = self.table_open == 1 and not self.table_mixed
            self.table_open = max(0, self.table_open - 1)
            self.table_seen = (now, self.table_asked, read_panel_table(payload) if ok else None) if clear else None
            if self.table_open == 0:
                self.table_mixed = False
        elif echo == 0xDD:
            self.set_n += 1
            self.set_seen = bytes(payload) if ok else None
        elif echo == 0x1E:
            self.mode_n += 1
            rec = read_mode_record(payload) if ok else None
            self.mode_seen = (now, rec)
            if proof:
                self.mode_proof_n += 1
                self.mode_proof = rec
            if rec and rec['running'] and not self.armed:
                self.found_running = True
        elif echo == 0xAD:  # [role 1, level 1, role 2, level 2]
            self.roles_n += 1
            roles = (payload[0], payload[2]) if ok and len(payload) >= 4 else None
            self.roles_seen = (now, roles)
            if roles is not None:
                self.roles_answered = True
            if roles is None or any(code >= 2 for code in roles):
                self.may_d34 = False
        elif echo == 0xAF:  # [flags (bit 0: the ports are there), direction, edges, …]
            self.d34_n += 1
            if not ok or len(payload) < 7:
                d = 'unknown'
            elif not payload[0] & 0x01:
                d = 'none'
            else:
                d = {0: 'inputs', 1: 'outputs'}.get(payload[1], 'unknown')
            if ok and len(payload) >= 7 and payload[0] & 0x01:
                self.d34_there = True
            self.d34_seen = (now, d)
            if d != 'inputs' and (d != 'none' or self.d34_there or self.fw_dio34) or (self.on_absence and self.d34_build() is not False):
                self.may_drive.clear()
        elif echo == 0xCB:  # the firmware record: [version, rows, columns, flags (bit 7: Digital IO 3 / 4), …]
            # Only a record this script knows (its length, its version) says anything about
            # the build; any other one leaves "not known". The first such record is the one
            # later reads are held against (`output_ok`), and it is never replaced.
            known = ok and fw_record_known(payload)
            self.fw_dio34 = bool(payload[3] & 0x80) if known else None
            if known and self.fw_first is None:
                self.fw_first = bytes(payload)
            if (self.on_absence and self.d34_build() is not False) or (self.fw_dio34 and self.d34_seen and self.d34_seen[1] == 'none'):
                self.may_drive.clear()  # the grant rested on "no such ports", and that is no longer what was read
        elif echo == 0xC2:  # [version, capability, MAC (6), N, N feature bytes]; a refusal leaves no list
            n = payload[8] if ok and len(payload) >= 9 else 0
            self.features = int.from_bytes(payload[9:9 + min(n, 4)], 'little') if n and len(payload) >= 9 + n else None
            if self.need_frame and not self.says_frame():
                # Nobody is at the arena, and the last feature list does not say "command
                # frame" (a refusal, no list, the bit clear): what was granted on an
                # earlier list ends here.
                self.may_drive.clear()
                self.may_d34 = False
        if not ok:
            # The firmware shows the error on the arena, and that ends a trial: the range
            # the trial named is no longer in force (a refused frame position, a failed
            # read of the card, a command it does not know).
            self.trial = 'none'
            self.trial_cut += 1
        elif echo == 0x30 and proof:
            self.stop_ok += 1
        if echo == 0x08:
            # The answer to the oldest trial request that was WRITTEN (`sent`). A trial
            # counts only once the controller has accepted it, only when it is one that
            # does not end by itself, and only when no later trial request is still open.
            held = self.trials.popleft() if self.trials else False
            self.trial = 'live' if (ok and held and not self.trials) else 'none'

    def no_reply(self, op):
        """A request of the page with this opcode, written to the device, will get no
        reply: the controller has answered a later one (it answers in the order it is
        asked). The bridge has called `unsure` for it. Here the counts of what is still
        open are put right, so that later replies are not taken for its answer."""
        if op in self.open:
            self.open[op] = max(0, self.open[op] - 1)
        if op == 0xDC:
            self.table_open = max(0, self.table_open - 1)
            self.table_seen = None
            if self.table_open == 0:
                self.table_mixed = False
        elif op == 0x08:
            if self.trials:
                self.trials.popleft()
            self.trial = 'none'
            self.trial_cut += 1

    def unsure(self):
        """The replies did not read as frames: what the controller accepted is not known,
        and what it said about its ports is not either. Every output grant ends, and no
        trial request that is still open will make a trial (its acknowledgment cannot be
        told from another one)."""
        self._trial_off()
        self.trial_cut += 1
        self.framing_lost = True
        self.may_drive.clear()
        self.may_d34 = False
        self.revoke_table()

    @staticmethod
    def output_side(frame):
        """A request → '12' or '34' when it makes that side of a possible loop cable an
        output or drives it, else None. Digital IO 1 / 2: an output role (code 2 or
        more), a level. Digital IO 3 / 4: the direction "outputs", a level, a PWM duty
        that is not 0. Not: a role that is no output, the direction "inputs", PWM off,
        the PWM period alone (they drive nothing, and they are the way back)."""
        if wire.is_stream(frame) or len(frame) < 4:
            return None
        n, op, a = frame[0], frame[1], frame[2]
        if (op == 0xAC and frame[3] >= 2) or (op == 0xAA and a in (1, 2)):
            return '12'
        if (op == 0xAE and a == 1) or (op == 0xAA and a in (3, 4)):
            return '34'
        if op == 0x92 and n in (4, 8) and len(frame) >= 5 and (frame[3] | frame[4] << 8):
            return '34'
        return None

    def output_read(self, frame):
        """→ (side, read, why not). `side` None: the request needs no read. Else `read`
        is the request the bridge sends itself, right before `frame`, to ask the
        controller about the OTHER side; with `why not` there is no such read and the
        request is held back. Only a command the controller has answered in this pass
        is asked (never one the build may lack):
          - before Digital IO 3 / 4: the roles of 1 / 2 (0xAD);
          - before Digital IO 1 / 2: the direction of 3 / 4 (0xAF) on a build that has
            them (its firmware record, or a reply about the ports, said so), else the
            firmware record again (0xCB), which must still say that it has none."""
        side = self.output_side(frame)
        if side is None:
            return None, None, None
        if self.need_frame and not self.says_frame():
            return side, None, self.NO_FRAME  # asked again right before the write, whoever writes (the page or the script)
        if side == '34':
            if not self.roles_answered:
                return side, None, ('the controller has not answered a read of the roles of Digital IO 1 / 2 in this pass, '
                                    'and the bridge asks no command the build may lack')
            return side, GET_ROLES, None
        if self.fw_dio34 or self.d34_there:
            return side, GET_D34, None
        if self.fw_dio34 is False and self.fw_first is not None:
            # The record to compare with was read BEFORE this read is made: the reply to
            # the bridge's own read can never be the one it is held against.
            return side, GET_FW, None
        return side, None, 'whether this build has Digital IO 3 / 4 is not known: no firmware record this script knows was read on the wire'

    def output_ok(self, read, status, payload):
        """THE rule against two outputs on one cable. `read` = the read of the other side
        the bridge made itself (`output_read`), `status` and `payload` = the one reply
        that came to it, on a wire where no other reply was open. → None when that reply
        says that the other side is no output, else the reason the request is held back.
        Everything that is not a clear "no output" holds it back."""
        op = read[1]
        if status != 0:
            return 'the controller refused the read of the other side (0x%02X, status %d)' % (op, status)
        if op == 0xAD:  # [role 1, level 1, role 2, level 2], and nothing else
            if len(payload) != 4 or payload[0] > 3 or payload[2] > 3 or payload[1] > 1 or payload[3] > 1:
                return 'the reply about the roles of Digital IO 1 / 2 does not read as roles'
            if payload[0] >= 2 or payload[2] >= 2:
                return 'Digital IO 1 / 2 have the roles (%d, %d), read just now: an output' % (payload[0], payload[2])
            return None
        if op == 0xAF:  # [flags (bit 0: the ports are there, bit 1: edges are recorded), direction, edges, level 3, level 4, overflow u16]
            if len(payload) != 7 or payload[0] & ~0x03 or payload[1] > 1 or payload[2] & 0xF0 or payload[3] > 1 or payload[4] > 1:
                return 'the reply about Digital IO 3 / 4 does not read as their record'  # (the high half of the edges byte is reserved)
            if not payload[0] & 0x01:
                return ('the reply says that Digital IO 3 / 4 are not there, and the firmware record or an earlier reply '
                        'said that they are: which of the two holds is not known')
            if payload[1] != 0:
                return 'Digital IO 3 / 4 are outputs, read just now (direction %d)' % payload[1]
            return None
        if op == 0xCB:  # the firmware record: [version, active rows, columns, flags (bit 7: Digital IO 3 / 4), sha, date, branch]
            if not fw_record_known(payload):
                return ('the reply does not read as the firmware record (version %d, %d bytes, with rows, columns, sha, date and branch a build can have) this script knows'
                        % (FW_RECORD_VERSION, FW_RECORD_BYTES))
            # Every field but the active rows is fixed when the firmware is built, so the
            # record must be the one this pass read first: "no such ports" is taken only
            # from the build that said so then.
            first = self.fw_first
            if first is None or payload[0] != first[0] or bytes(payload[2:FW_RECORD_BYTES]) != first[2:]:
                return 'the firmware record, read just now, is not the one this pass read first: which build answers is not known'
            if payload[3] & 0x80 or self.d34_there:
                return 'the firmware record, read just now, or an earlier reply says that this build has Digital IO 3 / 4'
            return None
        return 'the read 0x%02X is not one of the output rule' % op

    def held_back(self, why, frame):
        """The bridge did not write a request that `judge` had let through: the guard is
        closed, as after any request that is held back. A request the guard itself has
        just refused with this reason (`at_write`) is in the list already: it is counted
        once. (Before, a grant that ended at the write was counted twice.)"""
        if self._last_refused == (why, bytes(frame)):
            return
        self._refuse(why, frame)

    def at_write(self, frame, waiting=0):
        """Asked by the bridge at the moment it writes a request that `judge` let through
        (and again when the device has not yet taken a byte of it): is what the request
        needs still there? A reply of the controller can end a grant or a trial between
        the two (several requests can come in one message of the page, and the reply to
        the bridge's own read of the other side is a reply too). For the digital ports
        this is the pass's permission only: the rule against two outputs on one cable
        is `output_ok`, at the bridge's own read, and it is asked first. `waiting`:
        requests the device has taken that have no reply yet.
        → None, or the reason it is held back (the guard is closed then)."""
        why = None
        if not wire.is_stream(frame) and len(frame) >= 4:
            op, a = frame[1], frame[2]
            if self.need_frame and not self.says_frame() and op in (0xAC, 0xAA, 0xAE, 0x92):
                # (Asked again here: a feature list read after the grant may have said
                # something else, and nobody is at the arena.)
                why = self.NO_FRAME
            elif op == 0xAC and a not in self.may_drive:
                why = 'a role of Digital IO %d: its grant ended before the request was written' % a
            elif op == 0xAA and ((a in (1, 2) and a not in self.may_drive) or (a in (3, 4) and not self.may_d34)):
                why = 'a level on Digital IO %d: its grant ended before the request was written' % a
            elif op in (0xAE, 0x92) and not self.may_d34:
                why = 'Digital IO 3 / 4 (direction or PWM): their grant ended before the request was written'
            elif op == 0xDD and a != self.may_table:
                why = 'a window table for panel %d: its grant ended before the request was written' % a
            elif op == 0x70 and self.trial_cut != self.pos_cut:
                # Only a reply counts here. A later request of the same message that ends the
                # trial (Stop) was judged before this one is written, and is written after it.
                why = 'a frame position: a reply of the controller ended its trial before the request was written'
            elif op == 0x70 and waiting:
                # The page asks one command at a time, so an earlier request without a
                # reply is one the page gave up. The controller may have refused it, and
                # a refusal ends the trial (the next frame would be shown at the range
                # stored in the file).
                why = ('a frame position while %d earlier request%s no reply: whether the controller refused one (which ends the trial) is not known'
                       % (waiting, ' has' if waiting == 1 else 's have'))
        if why:
            self._refuse(why, frame)
        return why

    def _stream_block(self, n):
        """Bytes of one panel block in a streamed frame of `n` payload bytes, or None."""
        body = n - 4
        return next((b for b in self.BLOCKS if body > 0 and body % b == 0 and body // b <= self.PANELS_MAX), None)

    def _shape(self, n, op):
        """Is a request of this length byte and command one the pass uses at all?"""
        lens = self.READS.get(op) or self.allow.get(op)
        if lens is None:
            return 'the command 0x%02X is not one this pass uses' % op
        if n not in lens:
            return 'the command 0x%02X with a length of %d is not a request this pass uses' % (op, n)
        if op not in self.READS and not self.armed:
            return 'the command 0x%02X changes the controller, and the pass has not yet found it stopped and ready' % op
        return None

    def _range(self, r, what):
        if not self.floor <= r <= RANGE_MAX:
            return None, '%s at range %d: this pass shows range %d to %d only' % (what, r, self.floor, RANGE_MAX)
        return (what, r), None

    def judge(self, frame):
        """One complete request → (why not, tag). `why not` is None when it may go to the
        device; then `tag` is given to `sent` at the moment it is written."""
        if wire.is_stream(frame):  # STREAM_FRAME: 4 bytes, then one block a panel; its last byte is the range
            if not self.armed:
                return 'a streamed frame before the pass has found the controller stopped and ready', None
            if not self.displays:
                return 'a streamed frame on firmware without ranges: this pass shows nothing on it', None
            block = self._stream_block(len(frame) - 3)
            if block is None:
                return 'a streamed frame of %d bytes: its panel blocks cannot be told' % (len(frame) - 3), None
            last = [frame[7 + (k + 1) * block - 1] for k in range((len(frame) - 7) // block)]
            if max(last) > RANGE_MAX:
                return 'a streamed frame with the byte %d where a range is' % max(last), None
            tag, why = self._range(min(last), 'streamed frame')
            if why is None:
                self._trial_off()
            return why, tag
        n, op = frame[0], frame[1]
        why = self._shape(n, op)
        if why:
            return why, None
        if op in self.READS:
            if op == 0xDC:
                if self.table_open:
                    self.table_mixed = True  # the reply of the earlier read may still come
                self.table_open += 1
                self.table_asked = frame[2]
                self.table_seen = None  # until its reply is read
            return None, ('read', op)
        tag = ('change', op)
        if not self.displays and op in (0xFF, 0x08, 0x70):
            why = 'a display request (0x%02X) on firmware without ranges: this pass shows nothing on it' % op
        elif op == 0xFF:
            tag, why = self._range(frame[2], 'all on')
        elif op == 0x08:  # trial parameters: byte 2 = the mode, 11 and 12 = its end time, 13 = range + 1 (0 = the byte stored in the file)
            if frame[2] not in (2, 3):
                why = 'a pattern in mode %d: this pass plays and holds patterns only (modes 2 and 3)' % frame[2]
            elif frame[13] == 0:
                why = 'a pattern without a range in the request'
            else:
                tag, why = self._range(frame[13] - 1, 'pattern')
            if why is None:
                # A frame position may follow only a trial that does not end by itself,
                # and only once that trial was written and acknowledged (`sent`, `reply`).
                # Judging it ends the trial before it and says nothing for this one.
                self._trial_off()
                tag = tag + ((frame[11] | frame[12] << 8) == 0,)
        elif op == 0x70 and self.trial != 'live':
            why = ('a frame position with no trial of this pass behind it: the controller would show the frame at the range '
                   'stored in the pattern file, not at a range this pass named')
        elif op == 0x1D and frame[2] not in (0, 1):
            why = 'mode %d: this pass sets Standard and 2P imaging only' % frame[2]
        elif op == 0xD0 and frame[2] not in (0, 2):
            # 0: the controller checks which panels answer (what the page asks of firmware
            # without the identity read when its panel list is not scanned). 2: that check,
            # then the identity read. Not 1: it starts the firmware check sums of every panel.
            why = ('a panel scan with the action %d: this pass asks only which panels answer (0) and for the identity read (2)'
                   % frame[2])
        elif op == 0xB1 and (frame[2] > 0x7F or n != 4 + frame[3]):
            why = 'a Qwiic transfer that does not read as one'
        elif op == 0xA0 and (frame[2] | frame[3] << 8) > 5000:
            why = 'Analog Out above 5000 mV'
        elif op == 0xAC:
            if frame[2] not in self.dio or frame[3] > 3:
                why = 'the role of Digital IO %d: this pass may change %s only' % (frame[2], ' and '.join(map(str, sorted(self.dio))) or 'none')
            elif frame[3] >= 2 and frame[2] not in self.may_drive:
                why = 'Digital IO %d as an output at a moment the pass has not read that Digital IO 3 / 4 are inputs' % frame[2]
            elif frame[2] not in self.may_drive:
                # Also a role that is no output: the pass notes what it found (to put it
                # back) when it asks for the grant, so no role changes without one.
                why = 'a role of Digital IO %d at a moment the pass has not granted the port' % frame[2]
        elif op == 0xAA:
            ch = frame[2]
            if frame[3] > 1 or ch not in (1, 2, 3, 4):
                why = 'a level on Digital IO %d that does not read as one' % ch
            elif ch in (1, 2) and ch not in self.may_drive:
                why = 'a level on Digital IO %d at a moment the pass has not granted it' % ch
            elif ch in (3, 4) and not self.may_d34:
                why = 'a level on Digital IO %d at a moment the pass has not granted Digital IO 3 / 4 as outputs' % ch
        elif op == 0xAE:
            if frame[2] not in (0, 1):
                why = 'a direction of Digital IO 3 / 4 that does not read as one'
            elif frame[2] == 1 and not self.may_d34:
                why = 'Digital IO 3 / 4 as outputs at a moment the pass has not read that Digital IO 1 / 2 are inputs'
            elif not self.may_d34:
                # Also "inputs": the request sets the edge recording too, and the pass notes
                # what it found only when it asks for the grant.
                why = 'a direction of Digital IO 3 / 4 at a moment the pass has not granted the ports'
        elif op == 0x92 and not self.may_d34:
            why = 'PWM on Digital IO 3 / 4 at a moment the pass has not granted them as outputs'
        elif op == 0xDD:
            if frame[4] != 0:
                why = 'a panel window table that is stored or erased on the panel (action %d)' % frame[4]
            elif frame[2] != frame[3] or frame[2] != self.may_table:
                why = ('a window table for panel%s: the pass has granted %s, the one whose table it has read'
                       % (' %d' % frame[2] if frame[2] == frame[3] else 's %d to %d' % (frame[2], frame[3]),
                          'none' if self.may_table is None else 'panel %d only' % self.may_table))
            elif (frame[5], tuple(frame[6 + 2 * i] | frame[7 + 2 * i] << 8 for i in range(4))) not in self.may_tables:
                why = 'a window table for panel %d that is neither the one it had nor the test table of this pass' % frame[2]
        if why is None and op in self.ENDS_TRIAL:
            self._trial_off()
        if why is None and op == 0x70:
            self.pos_cut = self.trial_cut
        return why, (None if why else tag)

    def _trial_off(self):
        """No trial stands behind a frame position, and none of the trial requests that
        are written and not yet answered will make one."""
        self.trial = 'none'
        self.trials = collections.deque(False for _ in self.trials)

    def not_written(self, frame):
        """A request that `feed` let through never reached the device (dropped, or held
        back at the write). What judging it promised is taken back to the closed side."""
        if frame and not wire.is_stream(frame) and len(frame) > 1 and frame[1] == 0x08:
            self._trial_off()

    def sent(self, tag):
        """The bridge writes this request to the device now."""
        # What ends a trial ends it in the order of the wire: here, where the request is
        # written. (`judge` sees a whole message of the page before any of it is written:
        # a held trial and a Stop after it in one message must leave no trial.)
        if tag[0] in ('all on', 'streamed frame', 'pattern') or (tag[0] == 'change' and tag[1] in self.ENDS_TRIAL):
            self._trial_off()
        if tag[0] == 'pattern':
            self.trials.append(bool(tag[2]) if len(tag) > 2 else False)
        if tag == ('read', 0x8D):
            self.cancels += 1  # no read: told apart in the report
        elif tag[0] == 'read':
            self.reads += 1
        if tag[0] == 'read':
            if tag[1] in self.open:
                self.open[tag[1]] += 1
            self._raw_was.append(self.raw)  # for `unsent`
            if tag[1] in self.RAW:
                self.raw = True
            return
        self.writes += 1
        if tag == ('change', 0xDD):
            self.table_sent += 1
        if tag[0] in self.shown:
            self.shown[tag[0]] += 1
            self._ranges.append(tag[1])  # for `unsent`: the brightest is the least of these
            self.brightest = min(self._ranges)

    def unsent(self, tag):
        """The device took no byte of a request that `sent` had counted (it was held back
        at the write): it is not one the bridge wrote. (A read is taken out of the
        counts too: before, a read that was not written stayed in "reads on the wire".)"""
        if tag[0] == 'read':
            if tag[1] == 0x8D:
                self.cancels -= 1
            else:
                self.reads -= 1
            if tag[1] in self.open:
                self.open[tag[1]] = max(0, self.open[tag[1]] - 1)
            if self._raw_was:
                self.raw = self._raw_was.pop()
            return
        if tag[0] == 'pattern' and self.trials:
            self.trials.pop()
        self.writes -= 1
        if tag == ('change', 0xDD):
            self.table_sent -= 1
        # A display the device took no byte of was not shown: it is not in the report's
        # counts of what was shown, and its range is not "the brightest shown". (Before,
        # a trial that was held back at the write stayed in both. Review of 2027-01-01.)
        if tag[0] in self.shown and self.shown[tag[0]] > 0:
            self.shown[tag[0]] -= 1
            if tag[1] in self._ranges:
                self._ranges.reverse()
                self._ranges.remove(tag[1])
                self._ranges.reverse()
            self.brightest = min(self._ranges) if self._ranges else None

    def _refuse(self, why, frame):
        self.closed = self.closed or why
        self._last_refused = (why, bytes(frame))
        self.held += 1
        if len(self.refused) < 20:
            self.refused.append((why, bytes(frame[:16]).hex(' ')))
        self.buf.clear()

    NOT_A_FRAME = {'outside': 'they do not start with the marker', 'unfinished': 'a frame that a new marker ended before it was whole',
                   'escape': 'the escape byte before a byte other than 01 and 02', 'length': 'a length of 0 or above the limit',
                   'sum': 'a wrong check sum'}

    def feed(self, data):
        """Bytes of the page → [(frame, why not, tag)] for each request that is complete,
        in order. A request is judged as soon as its length byte and command are there:
        one this pass does not use is held back without waiting for the rest of it. After
        the first one that is held back, everything is."""
        if self.closed:
            self._refuse('held back, because an earlier request was', data)
            return [(bytes(data), self.closed, None)]
        self.buf += data
        out = []
        while self.buf:
            got = wire.take_frame(self.buf, wire.MAX_N_TO_CONTROLLER)  # the wire form is that file's business
            tag = None
            if isinstance(got, wire.Dropped):
                # The page's link writes whole frames and nothing else.
                why, frame = 'bytes that are not a frame of the wire format (%s)' % self.NOT_A_FRAME[got.why], bytes(self.buf[:got.used])
            else:
                span = wire.command_span(self.buf)
                if span is None:  # its length and its command are not there yet
                    break
                if span.stream:
                    why = None if self._stream_block(span.n) else 'a streamed frame of %d bytes: its panel blocks cannot be told' % span.n
                else:
                    why = self._shape(span.n, span.opcode)
                if why is not None:  # refused by its first bytes: what there is of it, as it was written
                    frame = bytes(self.buf if got is None else self.buf[:got.used])
                elif got is None:
                    break
                else:
                    try:
                        frame = wire.command_from_frame(got)  # the command form, from here on
                    except wire.BadFrame as err:
                        why, frame = 'a request that is not a frame of the wire format (%s)' % err, bytes(self.buf[:got.used])
                    else:
                        why, tag = self.judge(frame)
            if why:
                self._refuse(why, frame)
                out.append((frame, why, None))
                break
            del self.buf[:got.used]
            out.append((frame, None, tag))
        return out


MODE_RECORD_BYTES = 16


def read_mode_record(rec):
    """The payload of the mode record (0x1E) → what the end of the pass needs, or None
    when it is not that record (exact length, a version this script knows)."""
    if len(rec) != MODE_RECORD_BYTES or rec[0] not in (1, 2):
        return None
    return {'selected': rec[2], 'running': bool(rec[7] & 0x01), 'all_on_range': rec[13]}


PWM_RECORD_BYTES = 14


def read_pwm_record(rec):
    """The payload of the PWM record of Digital IO 3 / 4 (0x93) → the shared period, both
    duties and whether the ports are outputs, or None when it is not that record."""
    if len(rec) < PWM_RECORD_BYTES or rec[0] != 1:
        return None
    if not 100 <= int.from_bytes(rec[6:10], 'little') <= 1000000:
        return None  # not a period a request could set again
    return {'present': bool(rec[1] & 0x01), 'outputs': bool(rec[1] & 0x02), 'duty3': rec[2] | rec[3] << 8, 'duty4': rec[4] | rec[5] << 8,
            'period': int.from_bytes(rec[6:10], 'little')}


TABLE_MAX_NS, TABLE_SUM_MAX_NS = 45000, 48000  # the limits of a table request (one on-time, the four together)


def read_panel_table(rec):
    """The payload of one panel's table read (0xDC: the panel's status byte, then page 0)
    → (mode, four on-times in ns), or None. None also for a table the script could not
    set again with a request, or that is not what the panel shows with: a panel status
    other than 0 (the controller counts that as a failed read-back), a page of another
    format, a table the scan does not run yet (flags bit 0 clear), a mode that is not 0
    or 1, on-times over the limits of a request."""
    if len(rec) < 21 or rec[0] != 0 or rec[1] != 1 or not rec[2] & 0x01 or rec[3] not in (0, 1):
        return None
    times = [rec[4 + 2 * i] | rec[5 + 2 * i] << 8 for i in range(4)]
    if max(times) > TABLE_MAX_NS or sum(times) > TABLE_SUM_MAX_NS:
        return None
    return rec[3], times


def panel_table_frame(panel, mode, times):
    """[0D DD first last 00 mode 4 x u16]: this table on one panel until it restarts
    (action 0: nothing is stored on the panel)."""
    return bytes([0x0D, 0xDD, panel, panel, 0x00, mode]) + b''.join(int(w).to_bytes(2, 'little') for w in times)
