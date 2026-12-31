"""G6 Studio hardware pass: how a command and a reply are written on the wire.

THE one place in the hardware pass that knows it; the twin of js/g6-studio-frame.js
(read its header for why this file exists: decision of 2026-12-31, command frame for the
new boards, choice 8). When the new envelope comes (marker, 16-bit length, request number,
opcode, body, CRC-16), it is a change in these two files plus the request-number rule in
the page's link and in the bridge.

TODAY THIS FILE WRITES TODAY'S FORM. Nothing on the wire changes with it.

Two forms are kept apart:

  The COMMAND FORM and the REPLY FORM are what the rest of the pass passes around (the
  guard judges a command in the command form, the script's own requests are constants in
  it, a reply is a (status, opcode, payload) triple). They do not change when the wire does.
    command:        [n, opcode, arguments…]          n = number of bytes that follow
    streamed frame: [0x32, len_lo, len_hi, bytes…]
    reply:          (status, opcode, payload)

  The WIRE FORM is the bytes on the serial line. Today a command's wire form is its
  command form, and a reply's is [n, status, opcode, payload…].

No device, no browser and no file is touched here.
"""
import collections

FORM = 'length-prefix'       # the wire form this file writes
HAS_REQUEST_NUMBER = False   # a reply names its request only by the opcode
STREAM_FRAME = 0x32

Span = collections.namedtuple('Span', 'total n opcode stream')


def opcode_of(command):
    """The opcode of a command in the command form."""
    return STREAM_FRAME if command[0] == STREAM_FRAME else command[1]


def command_to_wire(command, req_no=None):
    """A command (command form) as the bytes to write. `req_no` is not on the wire in this
    form."""
    return bytes(command)


def command_span(buf):
    """The command at the front of the bytes a host wrote, as soon as its length and its
    opcode can be told (before all of its bytes are there, so that a command that may not
    go out is held back without waiting for the rest of it).

    → None (too few bytes to tell), or Span(total, n, opcode, stream): `total` bytes on the
    wire; `n` is the length the command gives (of a streamed frame: its 16-bit byte count);
    `opcode` is None for a command so short that it has none."""
    if not buf:
        return None
    if buf[0] == STREAM_FRAME:
        if len(buf) < 3:
            return None
        n = buf[1] | (buf[2] << 8)
        return Span(3 + n, n, STREAM_FRAME, True)
    if len(buf) < 2:
        return None
    return Span(1 + buf[0], buf[0], buf[1] if buf[0] >= 1 else None, False)


def command_from_wire(wire):
    """The complete command of `Span.total` bytes at the front of the wire bytes, in the
    command form."""
    return bytes(wire)


class Replies:
    """The controller's byte stream as replies.

    One instance reads EVERY byte from the moment the page opens the port, so a reply that
    is half sent when the script takes the port is still finished as that reply: its last
    bytes are never read as the start of another one. `suspect` says that the bytes did
    not read as replies at some point (or a raw stream was asked for): then the start of a
    reply is known again only after a pause in the stream (`reset`)."""

    def __init__(self):
        self.buf = bytearray()
        self.suspect = False

    def feed(self, data):
        """→ the replies that `data` completes, as (status, opcode, payload)."""
        self.buf += data
        out = []
        while self.buf:
            n = self.buf[0]
            if n < 2:  # a reply has a status and an opcode at least
                self.suspect = True
                del self.buf[0]
                continue
            if len(self.buf) < 1 + n:
                break
            out.append((self.buf[1], self.buf[2], bytes(self.buf[3:1 + n])))
            del self.buf[:1 + n]
        return out

    @property
    def partial(self):
        return len(self.buf)

    def reset(self):
        self.buf.clear()
        self.suspect = False
