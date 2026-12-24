"""The one serial connection to v5's RP2040 base (firmware/base_controller/main.py) on the Pi's UART.

The base drives the two wheels AND the three servos, so both talk through the same ``RP2040Link``: the wheels
(``RP2040Wheels`` in drive.py) send ``D <left %> <right %>`` / ``STOP`` and the servos (``RP2040Servos`` in
drivers.py) send ``S <n> <deg> <deg/s>`` / ``OFF``. ``create_drive`` opens the link once; the motion controller
reaches it through the drive (``drive.wheels.link``), so the port is never opened twice.

Each line is written whole under a lock (a wheel line can never land in the middle of a servo line). The replies the
firmware sends ("OK" for STOP / CENTER / OFF) are read before each write, so they never pile up; the ones about the
motor pack are kept: ``B <volts>`` (the answer to ``read_pack()``), ``T ... <volts>`` and ``LOWBAT <volts>`` (sent
every 5 s while the base holds the wheels still because the pack is under its ``low_v``).
Nothing else on the Pi may hold the port meanwhile (``scripts/base_test.py`` needs LittleBot stopped).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Callable

log = logging.getLogger("littlebot.motion.rp2040")

PONG = b"PONG littlebot-base"
WRITE_TIMEOUT_S = 0.2


class LinkError(RuntimeError):
    """The base's port could not be opened, did not answer, or would not take a line."""


def open_uart(path: str) -> int:
    """The UART read-write, raw (the battery monitor's raw set-up), non-blocking."""
    from littlebot.power.monitor import _make_raw

    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        if os.isatty(fd):
            _make_raw(fd)
    except Exception:
        os.close(fd)
        raise
    return fd


class RP2040Link:
    """The base's port: ``send(line)``, ``ping()``, ``close()``. Safe from any thread.

    ``opener(path) -> fd`` opens the port (tests pass a pty). ``probe_s`` > 0: the constructor sends ``PING`` and
    raises ``LinkError`` unless ``PONG littlebot-base`` comes back within that long (the base switched off, a loose
    wire, the wrong port).
    """

    def __init__(self, port: str, *, opener: Callable[[str], int] | None = None, probe_s: float = 1.5) -> None:
        self.port = str(port)
        self._lock = threading.Lock()
        self.lines_sent = 0
        self._rx = b""
        self.pack_volts: float | None = None  # the motor pack's last reading from the base (None: no reading)
        self.pack_read_at = -1e18             # time.monotonic() of that reading
        self.lowbat_at = -1e18                # time.monotonic() of the base's last LOWBAT
        try:
            self.fd: int | None = (opener or open_uart)(self.port)
        except OSError as e:
            raise LinkError(f"can't open {self.port}: {e}") from e
        if probe_s > 0 and not self.ping(probe_s):
            self.close()
            raise LinkError(f"no answer from the base on {self.port} (is its switch on?)")

    @property
    def closed(self) -> bool:
        return self.fd is None

    def send(self, line: str) -> None:
        """Write one command line (the newline is added). A closed link drops it silently."""
        import select

        data = (line.rstrip("\n") + "\n").encode()
        with self._lock:
            fd = self.fd
            if fd is None:
                return
            self._take(self._drain(fd))
            view = memoryview(data)
            while view:
                try:
                    _, w, _ = select.select([], [fd], [], WRITE_TIMEOUT_S)
                    if not w:
                        raise LinkError(f"the base's port {self.port} won't take more bytes")
                    n = os.write(fd, view)
                except (OSError, ValueError) as e:
                    raise LinkError(f"writing to {self.port} failed: {e}") from e
                view = view[n:]
            self.lines_sent += 1

    def ping(self, timeout_s: float = 1.0) -> bool:
        """True when the base answers ``PING`` within ``timeout_s``."""
        import select

        try:
            self.send("PING")
        except LinkError:
            return False
        end, buf = time.monotonic() + timeout_s, b""
        while time.monotonic() < end:
            fd = self.fd
            if fd is None:
                return False
            r, _, _ = select.select([fd], [], [], max(0.0, end - time.monotonic()))
            if r:
                try:
                    buf += os.read(fd, 1024)
                except (BlockingIOError, OSError):
                    pass
                if PONG in buf:
                    return True
        return False

    def read_pack(self, timeout_s: float = 0.5) -> float | None:
        """Ask the base for the motor pack's voltage (``B``): the volts, or None when the base has no reading (its
        sense wires) or didn't answer within ``timeout_s``."""
        import select

        asked = time.monotonic()
        try:
            self.send("B")
        except LinkError:
            return None
        end = asked + timeout_s
        while time.monotonic() < end:
            if self.pack_read_at >= asked:  # another thread's send() may have read the answer first
                return self.pack_volts
            fd = self.fd
            if fd is None:
                return None
            r, _, _ = select.select([fd], [], [], min(0.05, max(0.0, end - time.monotonic())))
            if r:
                with self._lock:
                    if self.fd is not None:
                        self._take(self._drain(self.fd))
        return self.pack_volts if self.pack_read_at >= asked else None

    def lowbat_recent(self, within_s: float = 12.0) -> bool:
        """True when the base said LOWBAT lately (it repeats it every 5 s while it holds the wheels still)."""
        return time.monotonic() - self.lowbat_at <= within_s

    def _take(self, data: bytes) -> None:
        """Keep what the base's replies say about the motor pack; the rest ("OK", "PONG") is dropped."""
        if not data:
            return
        self._rx = (self._rx + data)[-4096:]
        *lines, self._rx = self._rx.split(b"\n")
        now = time.monotonic()
        for raw in lines:
            parts = raw.decode("ascii", "replace").strip().split()
            if not parts or parts[0] not in ("B", "T", "LOWBAT") or len(parts) < 2:
                continue
            v = _volts(parts[-1])
            if parts[0] == "LOWBAT":
                self.lowbat_at = now
            if parts[0] == "B" or v is not None:
                self.pack_volts, self.pack_read_at = v, now

    def close(self) -> None:
        with self._lock:
            fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def describe(self) -> dict[str, Any]:
        return {"port": self.port, "open": not self.closed, "lines_sent": self.lines_sent,
                "pack_volts": self.pack_volts}

    @staticmethod
    def _drain(fd: int) -> bytes:
        """Replies the firmware sent ("OK" for STOP): read and dropped, so they never pile up."""
        out = b""
        while True:
            try:
                chunk = os.read(fd, 1024)
            except (BlockingIOError, OSError):
                return out
            if not chunk:
                return out
            out += chunk


def _volts(text: str) -> float | None:
    try:
        v = float(text)
    except ValueError:
        return None  # "null": the base has no reading
    return v if 0.0 < v < 30.0 else None


__all__ = ["LinkError", "RP2040Link", "open_uart"]
