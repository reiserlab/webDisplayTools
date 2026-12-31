"""link.py: how the bring-up reaches a controller.

Two links with the same methods: request(frame) -> reply frame, and request_last(frame) for
the commands of the last resort.

  SimLink     the simulated controller of G6 Studio (js/g6-studio-sim.js), run by Node behind
              sim_server.js. No hardware. This is what the tests and `--sim` use.
  SerialLink  a real controller on a serial port. It opens ONLY the port it is given: nothing
              in this module looks for a port or opens one by itself.

What comes back is split into frames and text lines by the frame parser of the lab's Python
interface, `arena_interface` (its `FrameReader`): one place knows the firmware's frame limits.
The exchange itself (write, time limit, which frame is the reply) is this module's, not the
library's `Transport`. The library is made for a program that keeps going: it skips a reply
to another command and waits on, throws away bytes that are no frame, and closes the port
after a failed read. A bring-up run is a judgment of the hardware, and it must be able to
send Stop at the end, so the rules here are stricter:

  - the reply is the FIRST frame after the request, at once, also when it answers another
    command: the caller sees that and stops the run;
  - bytes that are no frame and no text line are a fault of the link, at the first of them;
  - what is on the line BEFORE a request is written cannot answer it. Replies carry no
    request number, so such a frame would pass for the reply. request() then sends NOTHING
    (NotSent): something else talks to this controller, and a command could disturb it;
  - request_last() ALWAYS writes: after a lost reply, on a line that is not clean, after a
    failed read. It is for Stop, the outputs' way back and Standard. When the line was not
    clean it still raises, after the write and after it read the reply, so that no reply
    of doubtful age confirms anything.

Opening a link sends nothing. `arena_interface` and pyserial are imported when a link is
made, not when this module is imported. A link is used by one thread.
"""

from __future__ import annotations

import codecs
import json
import logging
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIM_SERVER = HERE / "sim_server.js"


# After a lost reply: the line counts as quiet after this long with nothing on it but whole
# text lines of the firmware, and the wait for quiet ends after RESYNC_MAX_S whatever arrives.
RESYNC_QUIET_S = 0.3
RESYNC_MAX_S = 3.0
TEXT_LINE = 0xFF  # a text line of the firmware (a debug build prints them): 0xFF, text, newline
TEXT_LINE_MAX = 512  # a "line" longer than this is not text
READ_MAX = 4096  # bytes taken from the port in one read: bad bytes are found after this many at most
BEFORE_READS = 64  # reads of what is on the line before a request (a debug build may have printed for minutes)
BEFORE_MAX_S = 0.5  # and the longest that look takes: the last Stop of a run waits behind it
# The firmware drops a command that is still not whole 250 ms after its last byte
# (SerialManager.h, partial_cmd_timeout_ms). After a write that did not end (Ctrl-C, a port
# error) the next request waits this long: its first bytes would else be read as the rest of
# the cut one. `02 FF` of an All on followed by `01 30` of a Stop is All on at range 1.
PARTIAL_COMMAND_S = 0.4
LEFTOVER_LINE_S = 0.3  # at the end of a run, a text line that has begun gets this long to end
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


def _is_text(body: bytes, whole: bool = True) -> bool:
    """What stands between 0xFF and the newline of a text line: printable text in UTF-8 (the
    firmware prints a dash and a plus-minus sign), tab, CR. No other control byte. `whole`
    False: the line has not ended yet, and may stop inside a character of several bytes."""
    if any((b < 0x20 and b not in (0x09, 0x0D)) or b == 0x7F for b in body):
        return False
    try:
        codecs.getincrementaldecoder("utf-8")().decode(bytes(body), final=whole)
    except UnicodeDecodeError:
        return False
    return True


class _Link:
    """One exchange at a time over a port object: `in_waiting`, read, write,
    reset_input_buffer, close (a pyserial port, or the pipes of the simulated controller)."""

    name = "link"
    simulated = False
    _port = None
    wrote = True  # False while a request has written nothing (see request)
    unasked = 0  # how often something was on the line that was not the awaited reply (frames, other bytes)

    def _open(self, port) -> None:
        """Take an open port object. Sends nothing, reads nothing."""
        try:
            from arena_interface.framing import FrameReader, Response
        except ImportError:
            raise LinkError(NEEDS_LIBRARY) from None
        self._frame_type = Response
        # The library's parser logs each byte it throws away. The bring-up reports those
        # itself (a LinkError with the bytes, in the trace of the run), so without a handler
        # of the caller's these lines go nowhere instead of into the middle of the run's output.
        log = logging.getLogger("arena_interface")
        if not log.handlers:
            log.addHandler(logging.NullHandler())
        self._junk = bytearray()  # the first bytes the parser threw away since the last look
        self._junk_count = 0
        self._reader = FrameReader(on_drop=self._dropped)
        self.text_lines = 0  # text lines of the firmware seen so far
        self._cut_at = None  # when a write began that did not end: a part of a request may be out
        self._port = port

    def _dropped(self, data: bytes) -> None:
        self._junk_count += len(data)
        if len(self._junk) < SHOWN_BYTES:
            self._junk += data[: SHOWN_BYTES - len(self._junk)]

    def _lost(self, exc: Exception) -> str:
        return f"the link failed: {exc}"

    def _read_some(self) -> bytes:
        try:
            waiting = self._port.in_waiting
            return self._port.read(min(waiting, READ_MAX) if waiting > 0 else 1)
        except Exception as e:  # the port went away (cable, reset). It stays open: a later request may still go out.
            raise LinkError(self._lost(e)) from None

    def _next_frame(self) -> bytes | None:
        """The next whole frame the parser holds, or None. Text lines are counted and passed
        over. Bytes that are no frame are a LinkError at once: what follows them cannot be
        trusted, also when it looks like a reply."""
        while True:
            item = self._reader.next()
            if self._junk_count:
                text = f"the controller sent {self._junk_count} byte(s) that are not a reply ({_shown(self._junk, self._junk_count)})"
                self._junk, self._junk_count = bytearray(), 0
                self.unasked += 1
                raise LinkError(text)
            if item is None:
                # What the parser holds now is the start of a frame or of a text line. The
                # library takes anything from 0xFF to the next newline for text, with no
                # limit, so the start of a "line" is judged here.
                held = self._reader.take_raw(len(self._reader))
                if held and held[0] == TEXT_LINE and (len(held) > TEXT_LINE_MAX or not _is_text(held[1:], whole=False)):
                    raise LinkError(f"the controller sent {len(held)} byte(s) that are not a reply ({_shown(held)})")
                self._reader.feed(held)
                return None
            if isinstance(item, self._frame_type):
                return item.frame
            if len(item.raw) > TEXT_LINE_MAX or not _is_text(item.raw[1:-1]):  # 0xFF ... newline, too long or with other bytes between: not a line of the firmware
                raise LinkError(f"the controller sent {len(item.raw)} byte(s) that are not a reply ({_shown(item.raw)})")
            self.text_lines += 1

    def _before(self, when: str = "before the request was sent") -> str:
        """Look at what is on the line before a request is written. '' when nothing is, or
        only text lines. Else what was found: a frame that is here now would be taken for the
        reply to the request that is about to go out. Whole frames found here are taken off
        the line, so the request after this one can start clean.

        The look has a bound in reads and in time. When the line is not empty at that bound,
        the look has seen only a part of what waits there, also when all of it was text: a
        reply may wait behind it. That is not a clean line."""
        problem = ""
        frames, first = 0, b""
        empty = False
        end = time.monotonic() + BEFORE_MAX_S
        try:
            for _ in range(BEFORE_READS):
                waiting = self._port.in_waiting
                if waiting <= 0:
                    empty = True
                    break
                self._reader.feed(self._port.read(min(waiting, READ_MAX)))
                while (frame := self._next_frame()) is not None:
                    frames, first = frames + 1, first or frame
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
                frames, first = frames + 1, first or frame
        except LinkError as e:
            problem = problem or f"{when}, {e}"
        if frames:
            self.unasked += 1
            return ("a reply" if frames == 1 else f"{frames} replies") + f" came {when} ({_shown(first)})"
        if problem:
            return problem
        held = self._reader.take_raw(len(self._reader))
        if held and held[0] != TEXT_LINE:
            self.unasked += 1
            return f"the start of a reply came {when} ({_shown(held)})"
        self._reader.feed(held)  # the start of a text line: its end comes before the reply
        if not empty:
            return f"text lines kept coming {when}, and the line did not become empty: what waits behind them was not seen"
        return ""

    def _with_reply(self) -> str:
        """What the parser holds right after a reply was taken, without a read: '' when
        nothing, or text. The controller answers one request with one frame, so anything more
        that came in the same read is another program's reply, or the line is broken."""
        try:
            frame = self._next_frame()
        except LinkError as e:
            return f"with the reply, {e}"
        if frame is not None:
            self.unasked += 1
            return f"a second reply came with the reply ({_shown(frame)})"
        held = self._reader.take_raw(len(self._reader))
        if held and held[0] != TEXT_LINE:
            self.unasked += 1
            return f"more bytes came with the reply ({_shown(held)})"
        self._reader.feed(held)
        return ""

    def leftover(self, wait: float = 0.05) -> str:
        """At the end of a run: what is on the line that no request asked for. '' when
        nothing but text lines. A request looks at the line before it writes; after the last
        request of a run nothing would look."""
        if self._port is None:
            return ""
        when = "after the last request"
        time.sleep(wait)
        left = self._before(when)
        end = time.monotonic() + LEFTOVER_LINE_S
        while not left and len(self._reader) and time.monotonic() < end:
            time.sleep(0.01)  # a text line has begun: it may end
            left = self._before(when)
        if not left and len(self._reader):
            held = self._reader.take_raw(len(self._reader))
            self._reader.feed(held)
            left = f"a text line that did not end was left {when} ({_shown(held)})"
        return left

    def request(self, frame: bytes, timeout: float = 2.0) -> bytes:
        """Send one request frame; return the reply frame [length, status, echo, payload].

        The reply is the first frame that comes after the request, whatever command it
        answers; the caller compares the echo. When the line is not clean before the write,
        nothing is sent (NotSent). `wrote` says, also after an interrupt, whether this
        request reached the write."""
        return self._exchange(frame, timeout, always=False)

    def request_last(self, frame: bytes, timeout: float = 2.0) -> bytes:
        """request() for a command of the last resort: the frame is written in every case.
        When the line was not clean before the write, this raises after the reply was read."""
        return self._exchange(frame, timeout, always=True)

    def _exchange(self, frame: bytes, timeout: float, always: bool) -> bytes:
        frame = bytes(frame)
        self.wrote = False
        if len(frame) < 2:
            raise NotSent("not sent: a request frame has two bytes or more")
        if self._port is None:
            raise NotSent("not sent: the link is closed")
        if self._cut_at is not None:
            # The write before this one did not end. The controller may hold the start of
            # that request; it drops it after PARTIAL_COMMAND_S without a byte. The look at
            # the line comes after this wait: what arrives during it is seen.
            time.sleep(max(0.0, self._cut_at + PARTIAL_COMMAND_S - time.monotonic()))
        early = self._before()
        if early and not always:
            raise NotSent(f"not sent: {early}")
        self.wrote = True
        whole, count = False, None
        try:
            # No flush(): draining the output can block with no limit on a stalled device.
            # A serial port has its own time limit for the write (write_timeout).
            count = self._port.write(frame)
            whole = count is None or count == len(frame)
        except Exception as e:
            raise LinkError(f"{self._lost(e)} (while the request was written; the controller may hold a part of it)") from None
        finally:
            # Also on Ctrl-C: the time is taken when the write ends, not when it began.
            self._cut_at = None if whole or count == 0 else time.monotonic()
        if count == 0:
            self.wrote = False  # the port says that no byte went out: nothing was sent
            raise NotSent("not sent: the port took none of the request's bytes")
        if not whole:
            raise LinkError(f"only {count} of {len(frame)} bytes of the request were written; the controller may hold a part of it")
        end = time.monotonic() + timeout
        while True:
            try:
                reply = self._next_frame()
                if reply is not None:
                    break
                if time.monotonic() >= end:
                    held = self._reader.take_raw(len(self._reader))
                    text = "the controller did not answer in time"
                    if held:
                        text += f"; {len(held)} byte(s) that did not end as a reply came ({_shown(held)})"
                    raise LinkError(text)
                self._reader.feed(self._read_some())
            except LinkError as e:
                raise LinkError(f"{early}; then {e}" if early else str(e)) from None
        if early:
            raise LinkError(f"{early}; the reply to this request was read and not used")
        more = self._with_reply()
        if more:
            raise LinkError(f"{more}; the reply to this request was read and not used")
        return reply

    def resync(self) -> bool:
        """After a reply that did not come or did not fit: throw away what is still on its
        way, so the next request starts at a frame boundary. True when the line became quiet:
        nothing but whole text lines of the firmware for RESYNC_QUIET_S (a debug build may
        print all the time). False when other bytes kept coming for RESYNC_MAX_S, or the
        port cannot be read."""
        if self._port is None:
            return False
        self._reader.clear()
        self._junk, self._junk_count = bytearray(), 0
        start = time.monotonic()
        quiet_since = last_byte = start
        line = bytearray()  # a text line that has not ended yet
        dropped = False  # bytes that are not text were thrown away
        try:
            while True:
                now = time.monotonic()
                if dropped:
                    self.unasked += 1  # the caller can see that something was there (Context._unasked)
                    dropped = False
                if now - quiet_since >= RESYNC_QUIET_S:
                    if line and now - last_byte >= RESYNC_QUIET_S:
                        line.clear()  # a line that never ended
                    break
                if now - start >= RESYNC_MAX_S:
                    return False
                data = self._port.read(256)
                if not data:
                    continue
                now = last_byte = time.monotonic()
                line += data
                while line:
                    if line[0] != TEXT_LINE:  # not text: drop up to the next place a text line can start
                        at = line.find(bytes([TEXT_LINE]))
                        del line[: at if at >= 0 else len(line)]
                        quiet_since = now
                        dropped = True
                        continue
                    end = line.find(b"\n")
                    if end < 0:
                        if len(line) > TEXT_LINE_MAX or not _is_text(line[1:], whole=False):
                            del line[:1]
                            quiet_since = now
                            dropped = True
                            continue
                        break  # the rest of this line comes with the next read
                    if end < TEXT_LINE_MAX and _is_text(line[1:end]):
                        self.text_lines += 1
                        del line[: end + 1]
                    else:
                        del line[:1]
                        quiet_since = now
                        dropped = True
            if line:
                # Text lines are still coming, and the last read ended inside one. Its start
                # goes to the parser, so the rest of it is read as text and not as a frame.
                self._reader.feed(bytes(line))
            else:
                self._port.reset_input_buffer()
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
    reset_input_buffer, close. A read waits `timeout` seconds at most for the first byte. A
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

    def reset_input_buffer(self) -> None:
        self._take(block=False)
        self._buf.clear()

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
    """The simulated controller, as a Node child process. `options` go to createController()."""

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
            # Replies carry no request number: a run must start on a line with nothing on it.
            self.close()
            raise LinkError(
                f"{port} did not become quiet: the controller keeps sending, or the port cannot be read. "
                "Close every other program that uses the arena, stop a running stream or scan, then run again."
            )

    def _lost(self, exc: Exception) -> str:
        return f"the serial port failed: {exc}"
