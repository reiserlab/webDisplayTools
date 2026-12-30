"""link.py: how the bring-up reaches a controller.

Two links with one method, request(frame) -> reply frame:

  SimLink     the simulated controller of G6 Studio (js/g6-studio-sim.js), run by Node behind
              sim_server.js. No hardware. This is what the tests and `--sim` use.
  SerialLink  a real controller on a serial port. It opens ONLY the port it is given: nothing
              in this module looks for a port or opens one by itself. Not run on hardware yet.

Standard library only at module scope (pyserial is imported when a SerialLink is opened).
"""

from __future__ import annotations

import json
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIM_SERVER = HERE / "sim_server.js"


# After a lost reply: the line counts as quiet after this long without a byte, and the wait
# for quiet ends after RESYNC_MAX_S whatever arrives.
RESYNC_QUIET_S = 0.3
RESYNC_MAX_S = 3.0
DIAGNOSTIC_PREFIX = 0xFF  # a text line of the firmware, not a reply: 0xFF ... "\n"


class LinkError(Exception):
    """The link is gone or the controller did not answer in time."""


class _Link:
    name = "link"
    simulated = False

    def request(self, frame: bytes, timeout: float = 2.0) -> bytes:
        raise NotImplementedError

    def resync(self) -> bool:
        """After a reply that did not come or did not fit: throw away what is still on its
        way, so the next request starts at a frame boundary. True when the line became quiet."""
        return True

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def find_node() -> str | None:
    return shutil.which("node")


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
        self._rx: queue.Queue[bytes | None] = queue.Queue()
        self._buf = b""
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _pump(self) -> None:
        out = self._proc.stdout
        while True:
            chunk = out.read1(4096) if out else b""
            if not chunk:
                self._rx.put(None)
                return
            self._rx.put(chunk)

    def _read_exact(self, n: int, timeout: float) -> bytes:
        while len(self._buf) < n:
            try:
                chunk = self._rx.get(timeout=timeout)
            except queue.Empty:
                raise LinkError("the simulated controller did not answer") from None
            if chunk is None:
                err = b""
                if self._proc.stderr:
                    err = self._proc.stderr.read() or b""
                raise LinkError("the simulated controller stopped: " + err.decode("utf-8", "replace").strip())
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def request(self, frame: bytes, timeout: float = 2.0) -> bytes:
        if self._proc.poll() is not None or not self._proc.stdin:
            raise LinkError("the simulated controller is not running")
        self._proc.stdin.write(bytes(frame))
        self._proc.stdin.flush()
        head = self._read_exact(1, timeout)
        return head + self._read_exact(head[0], timeout)

    def resync(self) -> bool:
        self._buf = b""
        end = time.monotonic() + RESYNC_MAX_S
        while time.monotonic() < end:
            try:
                chunk = self._rx.get(timeout=RESYNC_QUIET_S)
            except queue.Empty:
                return True
            if chunk is None:
                self._rx.put(None)  # the child stopped: the next request says so
                return False
        return False

    def close(self) -> None:
        if self._proc.poll() is None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.wait(timeout=2)
            except Exception:
                self._proc.kill()
                self._proc.wait(timeout=2)
        for stream in (self._proc.stdout, self._proc.stderr):
            if stream:
                stream.close()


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
    """A controller on a serial port. NOT RUN ON HARDWARE YET (2026-12-21).

    Opens the one port named by the caller. The bring-up passes the port the person gave
    with `--port` or picked from the list, and nothing else: it never picks a port itself.

    `serial_module` is for the tests (a stand-in for pyserial); leave it out otherwise.
    """

    not_run_on_hardware = True

    def __init__(self, port: str, serial_module=None) -> None:
        if not port:
            raise LinkError("no serial port was named")
        serial = serial_module
        if serial is None:
            try:
                import serial  # pyserial; imported here so the module stays standard library only
            except ImportError:
                raise LinkError("A real controller needs pyserial. Start the script with `pixi run bringup` from the repository: that environment has it.") from None
        self.name = port
        try:
            try:
                # exclusive: a second program that asks for the port the same way is refused,
                # so two readers cannot take each other's replies (POSIX; Windows always is).
                self._ser = serial.Serial(port, 115200, timeout=0.2, write_timeout=2.0, exclusive=True)
            except TypeError:  # a pyserial too old to know `exclusive`
                self._ser = serial.Serial(port, 115200, timeout=0.2, write_timeout=2.0)
        except Exception as e:  # serial.SerialException, or the OS refusing the port
            raise LinkError(f"could not open {port}: {e}") from None
        try:
            quiet = self.resync()
        except BaseException:  # Ctrl-C while the line is drained: the port is open, close it
            self.close()
            raise
        if not quiet:
            # Replies carry no request number: a run must start on a line with nothing on it.
            self.close()
            raise LinkError(
                f"{port} did not become quiet: the controller keeps sending, or the port cannot be read. "
                "Close every other program that uses the arena, stop a running stream or scan, then run again."
            )

    def _read(self, n: int) -> bytes:
        try:
            return self._ser.read(n)
        except Exception as e:  # the port went away (cable, reset)
            raise LinkError(f"the serial port failed: {e}") from None

    def _read_exact(self, n: int, end: float) -> bytes:
        out = b""
        while len(out) < n:
            if time.monotonic() > end:
                raise LinkError("the controller did not answer in time")
            out += self._read(n - len(out))
        return out

    def request(self, frame: bytes, timeout: float = 2.0) -> bytes:
        try:
            # No flush(): draining the output can block with no limit on a stalled device.
            # The write has its own time limit (write_timeout).
            self._ser.write(bytes(frame))
        except Exception as e:
            raise LinkError(f"the serial port failed: {e}") from None
        end = time.monotonic() + timeout
        while True:
            head = self._read_exact(1, end)
            if head[0] == DIAGNOSTIC_PREFIX:  # a text line of the firmware: skip it
                while self._read_exact(1, end) != b"\n":
                    pass
                continue
            if head[0] == 0:
                raise LinkError("the controller sent an empty frame")
            return head + self._read_exact(head[0], end)

    def resync(self) -> bool:
        """Read and drop bytes until the line has been quiet for RESYNC_QUIET_S. True when it
        became quiet; False when bytes kept coming for RESYNC_MAX_S or the port could not be read."""
        end = time.monotonic() + RESYNC_MAX_S
        quiet_since = time.monotonic()
        try:
            while time.monotonic() - quiet_since < RESYNC_QUIET_S:
                if time.monotonic() >= end:
                    return False
                if self._ser.read(256):
                    quiet_since = time.monotonic()
            self._ser.reset_input_buffer()
        except Exception:
            return False  # the next request reports a dead port
        return True

    def close(self) -> None:
        try:
            self._ser.close()
        except Exception:
            pass
