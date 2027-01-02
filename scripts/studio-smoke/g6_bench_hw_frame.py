"""G6 bench page hardware pass: how a command and a reply are written on the wire.

THE one place in the hardware pass that knows it; the twin of js/g6/frame.js (read
its header: decision of 2026-12-31, command frame for the new boards, choice 8).

THE WIRE FORM IS "G6 controller link: wire format, version 2" (firmware session,
2026-12-31, command-frame-spec-v2-2026-12-31.md; Michael's decision of 12:03: the marker
is escaped inside a frame). Its test vectors
(tests/fixtures/g6-command-frame-vectors-v2.json) are a test of this file and of the
JavaScript twin: tests/test-g6-bench-hw-bridge.py.

The fields of a frame, before escaping:

  byte 0      marker            F5
  bytes 1-2   length N          little-endian; the opcode and the body, so N >= 1
  byte 3      request number    1 to 255 from a host; 0 = sent by the controller unasked
  byte 4      opcode
  bytes 5..   body              command: the arguments. reply: status, then the payload
  last 2      check sum         CRC-16/CCITT-FALSE over bytes 1 to 3+N, low byte first

Behind the marker every F5 is sent as F6 01 and every F6 as F6 02 (the check sum
included), so an F5 on the wire is always the start of a frame. Reading (both sides, no
rule has a time in it): drop bytes until an F5; an F5 always starts a new frame, also in
the middle of one; F6 before a byte other than 01 and 02 ends the frame; a length of 0 or
above the limit ends the frame; with N + 5 bytes behind the marker the check sum decides.
A frame that failed is never searched for another one inside.

Two forms are kept apart:

  The COMMAND FORM and the REPLY FORM are what the rest of the pass passes around (the
  guard judges a command in the command form, the script's own requests are constants in
  it, a reply is a (status, opcode, payload) triple). They are the layouts of the old wire
  form and do not change with the wire:
    command:        [n, opcode, arguments…]          n = number of bytes that follow
    streamed frame: [0x32, len_lo, len_hi, bytes…]
    part of an upload: [0x00, 0x89, offset u32, bytes…]     its length is that of the bytes
    reply:          (status, opcode, payload)

  The WIRE FORM is the frame above. A command read from the wire is a `Command`: the bytes
  of the command form, with the request number it came with (`req_no`). A reply read from
  the wire is a `Reply`: the triple, with the request number of the command it answers.

What does not fit, as in the JavaScript twin: the block read 0x8C has a 16-bit length on
the wire and an 8-bit one in the command form (widened and narrowed here); 0x84, 0x8A,
0x85 and 0xE0 are retired and are not written.

No device, no browser and no file is touched here.
"""
import binascii
import collections

FORM = 'frame-v2'            # the wire form this file writes
VERSION = 2
HAS_REQUEST_NUMBER = True    # a reply carries the number of its command
FEATURE_BIT = 20             # 0xC2 feature bit of a controller that speaks this form
MARKER = 0xF5
ESCAPE = 0xF6                # F5 → F6 01, F6 → F6 02, behind the marker
STREAM_FRAME = 0x32
UPLOAD_CHUNK = 0x89
BLOCK_READ = 0x8C
UNASKED = 0                  # request number of a frame the controller sends by itself
MAX_N_TO_CONTROLLER = 8125   # a 16-level frame of 40 panels
MAX_N_COMMAND = 255          # every command but a streamed frame and an upload chunk (also the most the command form holds)
MAX_N_REPLY = 4110           # a block read of 4096 bytes
RETIRED = (0x84, 0x8A, 0x85, 0xE0)
OPCODE_FIRST_FORMS = (0x83, 0x85, 0xE0)  # old forms that start with their opcode

Span = collections.namedtuple('Span', 'n opcode stream')
Frame = collections.namedtuple('Frame', 'used req_no opcode body')
Dropped = collections.namedtuple('Dropped', 'used why')  # why: outside, unfinished, escape, length, sum


class BadFrame(ValueError):
    """Bytes that are not a whole frame with a good check sum."""


class Command(bytes):
    """A command in the command form, with the request number it came with on the wire."""
    req_no = None


class Reply(tuple):
    """(status, opcode, payload), with the request number of the command it answers, the
    number of bytes its frame had on the wire, and where its first byte was: `at` bytes
    behind the first byte the reader had not yet read as a frame when `feed` was called."""
    req_no = None
    size = 0
    at = 0


def crc16(data):
    """CRC-16/CCITT-FALSE: polynomial 0x1021, start 0xFFFF ("123456789" gives 0x29B1)."""
    return binascii.crc_hqx(bytes(data), 0xFFFF)


def build_frame(req_no, opcode, body=b''):
    """One frame as it goes over the wire: marker, then length, request number, opcode,
    body and check sum with their F5 and F6 escaped."""
    body = bytes(body)
    n = 1 + len(body)
    if n > 0xFFFF:
        raise ValueError('a frame of %d bytes has no length field' % n)
    core = bytes([n & 0xFF, n >> 8, req_no & 0xFF, opcode & 0xFF]) + body
    crc = crc16(core)
    core += bytes([crc & 0xFF, crc >> 8])
    # The order matters: the escape byte first, or the F6 of an escaped F5 is escaped again.
    return bytes([MARKER]) + core.replace(b'\xF6', b'\xF6\x02').replace(b'\xF5', b'\xF6\x01')


def take_frame(buf, max_n):
    """What is at the front of a byte stream, by rules 1 to 3 of the wire format.

    → None (a frame may be under way: wait),
      Frame(used, req_no, opcode, body) (`used` bytes on the wire), or
      Dropped(used, why): `used` bytes at the front that are no frame, because they are
        'outside'     before a marker;
        'unfinished'  a frame that the next marker ended, also when the byte before that
                      marker was an F6 (`used` stops before that marker);
        'escape'      a frame with F6 before a byte other than 01, 02 and the marker (that
                      byte is dropped with it);
        'length'      a frame with a length of 0 or above `max_n`;
        'sum'         a whole frame with a wrong check sum (all of it: a frame that failed
                      is not searched for another one inside)."""
    size = len(buf)
    if not size:
        return None
    if buf[0] != MARKER:
        at = buf.find(MARKER)
        return Dropped(size if at < 0 else at, 'outside')
    core = bytearray()
    need = n = None
    i = 1
    while i < size:
        b = buf[i]
        if b == MARKER:
            return Dropped(i, 'unfinished')
        if b == ESCAPE:
            if i + 1 >= size:
                return None
            nxt = buf[i + 1]
            if nxt == MARKER:
                return Dropped(i + 1, 'unfinished')
            if nxt not in (1, 2):
                return Dropped(i + 2, 'escape')
            b = MARKER if nxt == 1 else ESCAPE
            i += 2
        else:
            i += 1
        core.append(b)
        if len(core) == 2:
            n = core[0] | (core[1] << 8)
            if n == 0 or n > max_n:
                return Dropped(i, 'length')
            need = n + 5
        elif len(core) == need:
            if crc16(core[:n + 3]) != (core[n + 3] | (core[n + 4] << 8)):
                return Dropped(i, 'sum')
            return Frame(i, core[2], core[3], bytes(core[4:n + 3]))
    return None


# ───────────────────────── commands ─────────────────────────

def is_stream(command):
    """Is this (command form) a streamed frame? Its first byte alone does not say: a
    command of 50 bytes after its length byte starts with 0x32 too (an I2C write of 46
    data bytes). A streamed frame is as long as its 16-bit byte count says; such a
    command is not (its second and third bytes are an opcode and an argument)."""
    return len(command) >= 3 and command[0] == STREAM_FRAME and len(command) == 3 + (command[1] | (command[2] << 8))


def old_form(command):
    """Do these bytes read as one of the old forms that start with their opcode? Each
    carries its own length: [0x83, index u16, name length, name], [0x85, index u16, file
    length u64, file], [0xE0, file length u64, file]. Asked BEFORE the command form: an
    upload of 123 bytes ([0x85, 1, 0, 123, …], 134 bytes) also fits "a length byte and 133
    bytes that follow" and would go out as command 0x01, a reset."""
    c = bytes(command)
    if not c:
        return False
    if c[0] == 0x83:
        return len(c) >= 4 and len(c) == 4 + c[3]
    if c[0] == 0x85:
        return len(c) >= 11 and len(c) == 11 + int.from_bytes(c[3:11], 'little')
    if c[0] == 0xE0:
        return len(c) >= 9 and len(c) == 9 + int.from_bytes(c[1:9], 'little')
    return False


def opcode_of(command):
    """The opcode of a command in the command form."""
    return STREAM_FRAME if is_stream(command) else command[1]


def _fields(command):
    """A command (command form) → (opcode, body) as its frame has them. ValueError for a
    command the wire format does not have, or one that is not in the command form."""
    c = bytes(command)
    if len(c) < 2:
        raise ValueError('a command has a length and an opcode at least')
    if old_form(c):
        # Also when the bytes fit the command form as well: which of the two was meant is
        # not known, and one of them is an upload.
        raise ValueError('command 0x%02X in its old form: it is not sent on this wire form' % c[0])
    if c[0] in OPCODE_FIRST_FORMS:
        # Not a whole old form, but it starts like one: an old form cut short or damaged (an
        # upload of 124 bytes less its last byte fits "a length byte 0x85 and 133 bytes that
        # follow"), or an ordinary command with 131, 133 or 224 bytes after its length byte.
        # The bytes do not say which, and no command of the bench page has such a length.
        raise ValueError('a command that starts with 0x%02X: the old form of that command cut short, or a command with %d bytes '
                         'after its length byte, which the bytes do not tell apart. It is not sent on this wire form' % (c[0], c[0]))
    if is_stream(c):
        opcode, body = STREAM_FRAME, c[3:]
    elif c[0] == 0 and c[1] == UPLOAD_CHUNK:
        opcode, body = UPLOAD_CHUNK, c[2:]
    elif len(c) == 1 + c[0]:
        opcode, body = c[1], c[2:]
    else:
        raise ValueError('a command whose length does not match its bytes')
    if opcode in RETIRED:
        raise ValueError('command 0x%02X is retired in wire format version 2' % opcode)
    if opcode == BLOCK_READ and len(body) == 7:
        body += b'\x00'  # index u16, offset u32, length u8 → length u16
    n = 1 + len(body)
    limit = MAX_N_TO_CONTROLLER if opcode in (STREAM_FRAME, UPLOAD_CHUNK) else MAX_N_COMMAND
    if n > limit:
        raise ValueError('command 0x%02X is %d bytes, more than the %d the controller takes' % (opcode, n, limit))
    return opcode, body


def command_to_wire(command, req_no):
    """A command (command form) as the frame to write, with the request number 1 to 255.
    ValueError for a command the wire format does not have, or one that is not in the
    command form."""
    if not isinstance(req_no, int) or not 1 <= req_no <= 255:
        raise ValueError('request number must be 1 to 255, got %r' % (req_no,))
    opcode, body = _fields(command)
    return build_frame(req_no, opcode, body)


def command_span(buf):
    """The command whose frame starts at the front of the bytes a host wrote, as soon as
    its length and its opcode can be told (before all of its bytes are there, so that a
    command that may not go out is held back without waiting for the rest of it).

    → None (too few bytes to tell, or these bytes are no start of a frame: `take_frame`
    says which), or Span(n, opcode, stream): `n` is the length the command has in the
    command form (of a streamed frame: its 16-bit byte count)."""
    if not buf or buf[0] != MARKER:
        return None
    head = bytearray()
    i = 1
    while i < len(buf) and len(head) < 4:
        b = buf[i]
        if b == MARKER:
            return None
        if b == ESCAPE:
            if i + 1 >= len(buf) or buf[i + 1] not in (1, 2):
                return None
            b = MARKER if buf[i + 1] == 1 else ESCAPE
            i += 1
        i += 1
        head.append(b)
    if len(head) < 4:
        return None
    n = head[0] | (head[1] << 8)
    if n == 0 or n > MAX_N_TO_CONTROLLER:
        return None
    opcode = head[3]
    if opcode == STREAM_FRAME:
        return Span(n - 1, STREAM_FRAME, True)
    return Span(n - 1 if (opcode == BLOCK_READ and n == 9) else n, opcode, False)


def command_from_frame(got):
    """A `Frame` a host wrote, as a `Command`: the command form, with its request number.
    BadFrame when it has no command form, has the request number 0, or is not the frame
    this file writes for its command."""
    body = got.body
    if got.opcode == STREAM_FRAME:
        out = Command(bytes([STREAM_FRAME, len(body) & 0xFF, len(body) >> 8]) + body)
    else:
        if got.opcode == BLOCK_READ and len(body) == 8 and body[7] == 0:
            body = body[:7]  # length u16 → u8, when it fits
        chunk = got.opcode == UPLOAD_CHUNK  # of any length: a length byte could read as an old form
        if len(body) > MAX_N_COMMAND - 1 and not chunk:  # the length byte counts the opcode and the body
            raise BadFrame('a command of %d bytes has no command form' % len(body))
        out = Command(bytes([0 if chunk else 1 + len(body), got.opcode]) + body)
    if got.req_no == UNASKED:
        raise BadFrame('a command with the request number 0 (the controller does not run it)')
    try:
        again = _fields(out)
    except ValueError:
        again = None  # a command this form does not write (retired, too long): the caller refuses it by its opcode
    if again is not None and again != (got.opcode, got.body):
        raise BadFrame('not the frame this wire format writes for command 0x%02X (%d bytes of arguments)' % (got.opcode, len(got.body)))
    out.req_no = got.req_no
    return out


def command_from_wire(wire):
    """The bytes of ONE whole frame a host wrote, as a `Command`. BadFrame when they are
    not one frame with a good check sum and nothing else, or as `command_from_frame`."""
    got = take_frame(wire, MAX_N_TO_CONTROLLER)
    if not isinstance(got, Frame) or got.used != len(wire):
        raise BadFrame('not a whole frame with a good check sum')
    return command_from_frame(got)


# ───────────────────────── replies ─────────────────────────

def reply_to_wire(status, opcode, payload=b'', req_no=1):
    """A reply as the frame a controller writes (for a simulated one, and for tests)."""
    return build_frame(req_no, opcode, bytes([status]) + bytes(payload))


class Replies:
    """The controller's byte stream as replies.

    One instance reads EVERY byte from the moment the page opens the port, so a reply that
    is half sent when the script takes the port is still finished as that reply. What is no
    reply is dropped by the rules of the wire format and counted: `stray` bytes that were
    not part of a good frame, of them `bad_sums` frames with a wrong check sum and `cut`
    frames that the next marker ended; `unasked` frames (request number 0: debug text of
    a debug build). `suspect` says that bytes were dropped since the last `reset`: every
    reply that IS read has a good check sum and names its command, so this is a note for
    the record, not a doubt about the replies."""

    def __init__(self):
        self.buf = bytearray()
        self.stray = 0
        self.bad_sums = 0
        self.cut = 0
        self.unasked = []
        self.suspect = False

    def feed(self, data):
        """→ the replies that `data` completes, each a `Reply` (status, opcode, payload)
        with `req_no`."""
        self.buf += data
        out = []
        pos = 0  # bytes taken off the front of the buffer in this call
        while self.buf:
            got = take_frame(self.buf, MAX_N_REPLY)
            if got is None:
                break
            del self.buf[:got.used]
            at, pos = pos, pos + got.used
            if isinstance(got, Dropped):
                self.suspect = True
                self.stray += got.used
                self.bad_sums += 1 if got.why == 'sum' else 0
                self.cut += 1 if got.why == 'unfinished' else 0
                continue
            if got.req_no == UNASKED:
                self.unasked.append((got.opcode, got.body))
                continue
            if not got.body:  # a reply has a status
                self.suspect = True
                self.stray += got.used
                continue
            reply = Reply((got.body[0], got.opcode, got.body[1:]))
            reply.req_no, reply.size, reply.at = got.req_no, got.used, at
            out.append(reply)
        return out

    @property
    def partial(self):
        """Bytes of a frame that is under way (its marker included)."""
        return len(self.buf)

    def reset(self):
        self.buf.clear()
        self.suspect = False
