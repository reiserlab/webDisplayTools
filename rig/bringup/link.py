"""link.py: how the bring-up reaches a controller.

Two links with the same methods: request(command) -> reply, and request_last(command) for
the commands of the last resort. A command is its opcode and its arguments; a reply is the
opcode it echoes, its status, and its payload. Those are the bytes that a frame's length
counts. The frame around them (marker, length, request number, check sum; host link
version 2) is made and taken off here, with the frame code of the lab's Python interface,
`arena_interface.frame`: one place knows the frame.

  SimLink     the simulated controller: the arena firmware itself, built to run on this
              computer (the firmware repository's simulator, in `sim/`), started by Node
              behind sim_server.js. No hardware. This is what the tests and `--sim` use.
  SerialLink  a real controller on a serial port. It opens ONLY the port it is given: nothing
              in this module looks for a port or opens one by itself.

The exchange itself (write, time limit, which frame is the reply) is this module's, not the
library's `Transport`. The library is made for a program that keeps going: it drops a reply
to another request and waits on, drops what came before a command, and skips bytes that are
no frame. A bring-up run is a judgment of the hardware, and it must be able to send Stop at
the end, so the rules here are stricter:

  - the reply is the FIRST numbered frame after the request, at once. When it carries
    another request's number, that is a fault of the link here. When it carries this
    request's number and another opcode, the caller sees that and stops the run;
  - bytes that are no frame (also a frame with a wrong check sum, and one that did not end
    before the next began) are a fault of the link, at the first of them;
  - a numbered frame that is on the line BEFORE a request is written answers a request that
    this run did not make, or one whose time was over. request() then sends NOTHING
    (NotSent): something else talks to this controller, and a command could disturb it;
  - request_last() ALWAYS writes: after a lost reply, on a line that is not clean, after a
    failed read. It is for Stop, the outputs' way back and Standard. When the line was not
    clean it still raises, after the write and after it read the reply, so that no reply
    of doubtful age confirms anything.

A frame with request number 0 was sent unasked. One kind is defined: text of a debug build.
Those are counted and passed over, at any place.

Opening a link sends nothing. `arena_interface` and pyserial are imported when a link is
made, not when this module is imported. A link is used by one thread.
"""

from __future__ import annotations

import json
import logging
import queue
import random
import shutil
import subprocess
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIM_SERVER = HERE / "sim_server.js"


# After a lost reply: the line counts as quiet after this long with nothing on it but whole
# unasked frames (text of a debug build), and the wait for quiet ends after RESYNC_MAX_S
# whatever arrives.
RESYNC_QUIET_S = 0.3
RESYNC_MAX_S = 3.0
READ_MAX = 4096  # bytes taken from the port in one read: bad bytes are found after this many at most
BEFORE_READS = 64  # reads of what is on the line before a request (a debug build may have printed for minutes)
BEFORE_MAX_S = 0.5  # and the longest that look takes, all in all: the last Stop of a run waits behind it
HELD_FRAME_S = 0.3  # a frame that has begun when the line is looked at gets this long to end (inside BEFORE_MAX_S)
BEFORE_LOOKS = 4  # and after it ended as text the line is looked at again, this often at most
SHOWN_BYTES = 16  # how many bytes of a fault a message shows
NEEDS_LIBRARY = (
    "The bring-up needs the Python package arena_interface (and pyserial). "
    "Start the script with `pixi run bringup` from the repository: that environment has them."
)


class LinkError(Exception):
    """The link is gone, the controller did not answer in time, or what came cannot be trusted."""


class NotSent(LinkError):
    """Nothing was written for this request."""


def _shown(data: bytes, total: int | None = None) -> str:
    total = len(data) if total is None else total
    return bytes(data[:SHOWN_BYTES]).hex(" ") + (f" ... and {total - SHOWN_BYTES} more" if total > SHOWN_BYTES else "")


class _Link:
    """One exchange at a time over a port object: `in_waiting`, read, write, close (a
    pyserial port, or the pipes of the simulated controller)."""

    name = "link"
    simulated = False
    _port = None
    wrote = True  # False while a request has written nothing (see request)
    unasked = 0  # how often something was on the line that was not the awaited reply (numbered frames, other bytes)
    number = 0  # the request number of the request written last (0: none yet)

    def _open(self, port) -> None:
        """Take an open port object. Sends nothing, reads nothing."""
        try:
            from arena_interface import frame as f
        except ImportError:
            raise LinkError(NEEDS_LIBRARY) from None
        self._f = f
        # The library's parser logs each byte it skips. The bring-up reports those itself
        # (a LinkError with the bytes, in the trace of the run), so without a handler of the
        # caller's these lines go nowhere instead of into the middle of the run's output.
        log = logging.getLogger("arena_interface")
        if not log.handlers:
            log.addHandler(logging.NullHandler())
        self._junk = bytearray()  # the first bytes the parser skipped since the last look
        self._junk_count = 0
        self._reader = f.FrameReader(on_drop=self._dropped)
        self.text_lines = 0  # unasked text frames of the firmware seen so far (a debug build)
        self.unasked_other = 0  # unasked frames of a kind this script does not know: passed over
        # The first number is drawn, as the library does: a reply still owed to the program
        # that had the port before then seldom carries the number of a request of this run.
        self.number = random.randint(f.FIRST_REQUEST, f.LAST_REQUEST)
        self._port = port

    def _dropped(self, data: bytes) -> None:
        self._junk_count += len(data)
        if len(self._junk) < SHOWN_BYTES:
            self._junk += data[: SHOWN_BYTES - len(self._junk)]

    def _lost(self, exc: Exception) -> str:
        return f"the link failed: {exc}"

    def _forget(self) -> bytes:
        """Throw away what the parser holds (the start of a frame that did not end) and
        return it. The one place where such bytes leave: they are counted in `unasked`,
        whenever they came (before a request, in the wait for a reply, in resync). Nobody
        knows whose frame it was, so what a last resort confirmed before no longer counts
        (Context._unasked). The parser reports those bytes as skipped; they are not a fault
        that a later look must find again."""
        held = bytes(self._reader.held)
        self._reader.clear()
        self._junk, self._junk_count = bytearray(), 0
        if held:
            self.unasked += 1
        return held

    def _read_some(self) -> bytes:
        try:
            waiting = self._port.in_waiting
            return self._port.read(min(waiting, READ_MAX) if waiting > 0 else 1)
        except Exception as e:  # the port went away (cable, reset). It stays open: a later request may still go out.
            raise LinkError(self._lost(e)) from None

    def _next_frame(self):
        """The next whole numbered frame the parser holds (a reply), or None. Unasked frames
        are counted and passed over. Bytes that are no frame are a LinkError at once: what
        follows them cannot be trusted, also when it looks like a reply."""
        f = self._f
        while True:
            frame = self._reader.next()
            if self._junk_count:
                text = f"the controller sent {self._junk_count} byte(s) that are not a frame ({_shown(self._junk, self._junk_count)})"
                self._junk, self._junk_count = bytearray(), 0
                self.unasked += 1
                raise LinkError(text)
            if frame is None:
                return None
            if frame.request != f.UNASKED:
                return frame
            if frame.opcode == f.UNASKED_TEXT:
                self.text_lines += 1
            else:
                self.unasked_other += 1

    def _before(self, when: str = "before the request was sent") -> str:
        """Look at what is on the line before a request is written. '' when nothing is, or
        only unasked frames. Else what was found. Whole frames found here are taken off the
        line, so the request after this one can start clean. A frame that has begun gets
        HELD_FRAME_S to end, and is then judged as a whole one: only its request number says
        whether it is text or a reply. One that does not end is not a clean line, and is
        thrown away. After one that ended as an unasked frame the line is looked at again:
        a reply can wait right behind it.

        The look has a bound in reads and in time (BEFORE_MAX_S for all of it, also for
        every look again and every wait for a frame to end: a Stop waits behind it). When
        the line is not empty at that bound, the look has seen only a part of what waits
        there, also when all of it was text: a reply may wait behind it. That is not a
        clean line."""
        end = time.monotonic() + BEFORE_MAX_S
        for _ in range(BEFORE_LOOKS):
            found = self._look(when, end)
            if found is not None:
                return found
            if time.monotonic() >= end:
                break
        return f"text kept coming {when}, and the line did not become empty: what waits behind it was not seen"

    def _look(self, when: str, end: float) -> str | None:
        """One look of _before: what was found, '' for a clean line, or None when a frame
        that had begun ended as an unasked frame. Then the line is looked at again: a reply
        can wait right behind the last byte of that frame. `end`: when _before ends."""
        problem = ""
        frames, first = 0, b""
        empty = False
        try:
            for _ in range(BEFORE_READS):
                waiting = self._port.in_waiting
                if waiting <= 0:
                    empty = True
                    break
                self._reader.feed(self._port.read(min(waiting, READ_MAX)))
                while (frame := self._next_frame()) is not None:
                    frames, first = frames + 1, first or frame.encoded
                if frames or time.monotonic() >= end:
                    break
            if not empty and not frames:
                empty = self._port.in_waiting <= 0
        except LinkError as e:
            problem = f"{when}, {e}"
        except Exception as e:
            # What the parser still holds from the exchange before is looked at below all the same.
            problem = f"the line could not be read {when} ({self._lost(e)})"
        try:
            while (frame := self._next_frame()) is not None:
                frames, first = frames + 1, first or frame.encoded
        except LinkError as e:
            problem = problem or f"{when}, {e}"
        if frames:
            self.unasked += 1
            return ("a reply" if frames == 1 else f"{frames} replies") + f" came {when} ({_shown(first)})"
        if problem:
            return problem
        if not empty:
            return f"text kept coming {when}, and the line did not become empty: what waits behind it was not seen"
        if not len(self._reader):
            return ""
        hold = time.monotonic() + HELD_FRAME_S
        try:
            while len(self._reader) and time.monotonic() < min(hold, end):
                self._reader.feed(self._read_some())
                if (frame := self._next_frame()) is not None:
                    self.unasked += 1
                    return f"a reply came {when} ({_shown(frame.encoded)})"
        except LinkError as e:
            return f"{when}, {e}"
        if len(self._reader) and hold > end:
            # the time of the whole look ran out before this frame had its own time to end:
            # it stays with the parser, and nothing is said about whose it is
            return f"text kept coming {when}, and the line did not become empty: what waits behind it was not seen"
        if len(self._reader):
            return f"the start of a frame came {when} and did not end ({_shown(self._forget())})"
        return None  # it ended as an unasked frame: look again

    def _with_reply(self) -> str:
        """What the parser holds right after a reply was taken, without a read: '' when
        nothing, or text. The controller answers one request with one frame, so a second
        numbered frame that came in the same read is another program's reply, or the line
        is broken."""
        try:
            frame = self._next_frame()
        except LinkError as e:
            return f"with the reply, {e}"
        if frame is not None:
            self.unasked += 1
            return f"a second reply came with the reply ({_shown(frame.encoded)})"
        return ""

    def leftover(self, wait: float = 0.05) -> str:
        """At the end of a run: what is on the line that no request asked for. '' when
        nothing but unasked frames. A request looks at the line before it writes; after the
        last request of a run nothing would look."""
        if self._port is None:
            return ""
        time.sleep(wait)
        return self._before("after the last request")

    def request(self, command: bytes, timeout: float = 2.0) -> bytes:
        """Send one command (its opcode, then its arguments); return the reply: the opcode
        it echoes, its status, its payload.

        The reply is the first numbered frame that comes after the request. It must carry
        this request's number; the caller compares the opcode. When the line is not clean
        before the write, nothing is sent (NotSent). `wrote` says, also after an interrupt,
        whether this request reached the write."""
        return self._exchange(command, timeout, always=False)

    def request_last(self, command: bytes, timeout: float = 2.0) -> bytes:
        """request() for a command of the last resort: it is written in every case. When
        the line was not clean before the write, this raises after the reply was read."""
        return self._exchange(command, timeout, always=True)

    def _exchange(self, command: bytes, timeout: float, always: bool) -> bytes:
        command = bytes(command)
        self.wrote = False
        if not command:
            raise NotSent("not sent: a command has an opcode")
        if self._port is None:
            raise NotSent("not sent: the link is closed")
        f = self._f
        number = f.next_request_number(self.number)
        try:
            f.check_command(command[0], command[1:])
            frame = f.encode_frame(number, command[0], command[1:])
        except ValueError as e:  # longer than the controller takes for this command
            raise NotSent(f"not sent: {e}") from None
        early = self._before()
        if early and not always:
            raise NotSent(f"not sent: {early}")
        # A write that did not end leaves the start of a frame with the controller. That
        # needs no wait: the marker of the next frame starts a frame, always, and the
        # controller gives up the one it had begun.
        self.wrote = True
        self.number = number
        count = None
        try:
            # No flush(): draining the output can block with no limit on a stalled device.
            # A serial port has its own time limit for the write (write_timeout).
            count = self._port.write(frame)
        except Exception as e:
            raise LinkError(f"{self._lost(e)} (while the request was written; the controller may hold a part of it)") from None
        if count == 0:
            self.wrote = False  # the port says that no byte went out: nothing was sent
            raise NotSent("not sent: the port took none of the request's bytes")
        if count is not None and count != len(frame):
            raise LinkError(f"only {count} of {len(frame)} bytes of the request were written; the controller does not carry out a part of one")
        end = time.monotonic() + timeout
        while True:
            try:
                reply = self._next_frame()
                if reply is not None:
                    break
                if time.monotonic() >= end:
                    held = self._forget()  # counted: see _forget
                    text = "the controller did not answer in time"
                    if held:
                        text += f"; {len(held)} byte(s) that did not end as a frame came ({_shown(held)})"
                    raise LinkError(text)
                self._reader.feed(self._read_some())
            except LinkError as e:
                raise LinkError(f"{early}; then {e}" if early else str(e)) from None
        if early:
            raise LinkError(f"{early}; the reply to this request was read and not used")
        if reply.request != number:
            self.unasked += 1
            raise LinkError(f"a reply to request number {reply.request} came, and this request has number {number}: it answers another request ({_shown(reply.encoded)})")
        if not reply.body:
            raise LinkError(f"the reply has no status byte ({_shown(reply.encoded)})")
        more = self._with_reply()
        if more:
            raise LinkError(f"{more}; the reply to this request was read and not used")
        return bytes([reply.opcode]) + reply.body

    def resync(self) -> bool:
        """After a reply that did not come or did not fit: throw away what is still on its
        way, so the next request starts on a line with no reply on it. True when the line
        became quiet: nothing but whole unasked frames for RESYNC_QUIET_S (a debug build may
        print all the time). False when other bytes kept coming for RESYNC_MAX_S, or the
        port cannot be read. What is thrown away and was not an unasked frame is counted in
        `unasked`, also the start of a frame that the parser held when this began."""
        if self._port is None:
            return False
        f = self._f
        # What the parser holds is kept and judged like what comes now: the start of a frame
        # that came with a reply is evidence of other traffic, and must not be lost here.
        if self._junk_count:
            self._junk, self._junk_count = bytearray(), 0
            self.unasked += 1
        start = time.monotonic()
        quiet_since = last_byte = start
        seen = 0  # whole frames read so far
        begun = None  # `seen` when the line was quiet long enough and a frame had begun
        try:
            while True:
                # The line is judged right after a read, on what that read gave. A pause of
                # this program between two reads (a busy computer) then cannot pass for a
                # quiet line: the read after the pause brings what came in that time.
                data = self._port.read(256)
                if data:
                    last_byte = time.monotonic()
                    self._reader.feed(data)
                    dropped = False
                    while (frame := self._reader.next()) is not None:
                        seen += 1
                        if frame.request != f.UNASKED:
                            dropped = True  # a late reply
                        elif frame.opcode == f.UNASKED_TEXT:
                            self.text_lines += 1
                        else:
                            self.unasked_other += 1
                    if self._junk_count:
                        self._junk, self._junk_count = bytearray(), 0
                        dropped = True
                    if dropped:
                        self.unasked += 1  # the caller can see that something was there (Context._unasked)
                        quiet_since, begun = time.monotonic(), None
                now = time.monotonic()
                if now - quiet_since >= RESYNC_QUIET_S:
                    if not len(self._reader):
                        break
                    if not data and now - last_byte >= RESYNC_QUIET_S:
                        self._forget()  # the start of a frame that never ended: nobody knows whose (counted there)
                        break
                    # A frame has begun and bytes still come. A debug build prints all the
                    # time, and a read can end inside a frame: when the frame that was begun
                    # ends, the line counts as quiet, and what is begun then ends the same way.
                    if begun is None:
                        begun = seen
                    elif seen > begun:
                        break
                if now - start >= RESYNC_MAX_S:
                    return False
            # The port's buffer is not emptied here: what came after the last read is for
            # the look before the next request, which counts it.
        except Exception:
            return False  # the next request reports a dead port
        return True

    def close(self) -> None:
        port, self._port = self._port, None
        if port is not None:
            try:
                port.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def find_node() -> str | None:
    return shutil.which("node")


class _PipePort:
    """The pipes of a child process as a port object: `timeout`, `in_waiting`, read, write,
    close. A read waits `timeout` seconds at most for the first byte. A
    child that has stopped is an OSError, as a failed serial port is."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self._proc = proc
        self.timeout: float | None = 0.01
        self._rx: queue.Queue[bytes | None] = queue.Queue()
        self._buf = bytearray()
        self._ended = False
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        out = self._proc.stdout
        while True:
            chunk = out.read1(4096) if out else b""
            self._rx.put(chunk or None)
            if not chunk:
                return

    def _take(self, block: bool) -> None:
        """Move what the reader thread has into the buffer; wait for the first piece when asked to."""
        try:
            chunk = self._rx.get(timeout=self.timeout) if block else self._rx.get_nowait()
            while True:
                if chunk is None:
                    self._ended = True
                    return
                self._buf += chunk
                chunk = self._rx.get_nowait()
        except queue.Empty:
            return

    def _check(self) -> None:
        if self._ended and not self._buf:
            err = b""
            try:
                # Its output has ended. A child that still runs would keep the read of its
                # error text waiting with no limit, so it is ended first.
                try:
                    self._proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=2)
                if self._proc.stderr:
                    err = self._proc.stderr.read() or b""
            except (OSError, ValueError):
                pass
            raise OSError(("the simulated controller stopped: " + err.decode("utf-8", "replace").strip()).rstrip(": "))

    @property
    def in_waiting(self) -> int:
        self._take(block=False)
        self._check()
        return len(self._buf)

    def read(self, size: int = 1) -> bytes:
        self._take(block=not self._buf)
        self._check()
        out = bytes(self._buf[:size])
        del self._buf[:size]
        return out

    def write(self, data: bytes, /) -> int:
        stdin = self._proc.stdin
        if self._proc.poll() is not None or stdin is None:
            raise OSError("the simulated controller is not running")
        stdin.write(bytes(data))
        stdin.flush()
        return len(data)

    def close(self) -> None:
        proc = self._proc
        try:
            if proc.stdin:
                proc.stdin.close()  # the child ends when its input ends
        except (OSError, ValueError):
            pass
        try:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        finally:
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except (OSError, ValueError):
                    pass


class SimLink(_Link):
    """The simulated controller, as a Node child process. `options` go to sim_server.js (its head lists them)."""

    simulated = True

    def __init__(self, options: dict | None = None, node: str | None = None) -> None:
        node = node or find_node()
        if not node:
            raise LinkError(
                "The simulated controller needs Node.js (`node` was not found). "
                "Run from the repository root environment (`pixi run`), or install Node.js."
            )
        self.name = "simulated controller"
        self.options = dict(options or {})
        self._proc = subprocess.Popen(
            [node, str(SIM_SERVER), json.dumps(self.options)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        pipes = _PipePort(self._proc)
        try:
            self._open(pipes)
        except BaseException:
            self._proc.kill()
            pipes.close()  # waits for the child and closes its pipes
            raise

    def _lost(self, exc: Exception) -> str:
        text = str(exc)
        at = text.find("the simulated controller")
        return text[at:] if at >= 0 else f"the simulated controller failed: {text}"


TEENSY_USB_VENDOR = 0x16C0  # the controller's processor board (a Teensy 4.1)


def list_serial_ports(list_ports_module=None) -> list[dict]:
    """The serial ports of this computer, for the person to pick from: device, description,
    and whether it looks like an arena controller. Only asks the operating system for its
    list; opens no port. Raises LinkError without pyserial.

    `list_ports_module` is for the tests (a stand-in for serial.tools.list_ports).
    """
    lp = list_ports_module
    if lp is None:
        try:
            from serial.tools import list_ports as lp
        except ImportError:
            raise LinkError("Listing the serial ports needs pyserial. Start the script with `pixi run bringup` from the repository: that environment has it.") from None
    out = []
    for p in lp.comports():
        out.append({"device": p.device, "description": (getattr(p, "description", "") or "").strip(), "controller": getattr(p, "vid", None) == TEENSY_USB_VENDOR})
    return sorted(out, key=lambda d: (not d["controller"], d["device"]))


class SerialLink(_Link):
    """A controller on a serial port.

    Opens the one port named by the caller. The bring-up passes the port the person gave
    with `--port` or picked from the list, and nothing else: it never picks a port itself.

    `serial_module` is for the tests (a stand-in for pyserial); leave it out otherwise.
    """

    def __init__(self, port: str, serial_module=None) -> None:
        if not port:
            raise LinkError("no serial port was named")
        serial = serial_module
        if serial is None:
            try:
                import serial  # pyserial; imported here so that importing this module opens and loads nothing
            except ImportError:
                raise LinkError(NEEDS_LIBRARY) from None
        self.name = port
        try:
            try:
                # exclusive: a second program that asks for the port the same way is refused,
                # so two readers cannot take each other's replies (POSIX; Windows always is).
                ser = serial.Serial(port, 115200, timeout=0.2, write_timeout=2.0, exclusive=True)
            except TypeError:  # a pyserial too old to know `exclusive`
                ser = serial.Serial(port, 115200, timeout=0.2, write_timeout=2.0)
        except Exception as e:  # serial.SerialException, or the OS refusing the port
            raise LinkError(f"could not open {port}: {e}") from None
        try:
            self._open(ser)
            quiet = self.resync()
        except BaseException:  # Ctrl-C while the line is drained, or no library: the port is open, close it
            try:
                ser.close()
            except Exception:
                pass
            raise
        if not quiet:
            # A run starts on a line with nothing on it: what keeps coming belongs to
            # another program's requests, or to a stream or scan that still runs.
            self.close()
            raise LinkError(
                f"{port} did not become quiet: the controller keeps sending, or the port cannot be read. "
                "Close every other program that uses the arena, stop a running stream or scan, then run again."
            )

    def _lost(self, exc: Exception) -> str:
        return f"the serial port failed: {exc}"
