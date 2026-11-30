"""The one serial connection to v5's RP2040 base (firmware/base_controller/main.py) on the Pi's UART.

The base drives the two wheels AND the three servos, so both talk through the same ``RP2040Link``: the wheels
(``RP2040Wheels`` in drive.py) send ``D <left %> <right %>`` / ``STOP`` and the servos (``RP2040Servos`` in
drivers.py) send ``S <n> <deg> <deg/s>`` / ``OFF``. ``create_drive`` opens the link once; the motion controller
reaches it through the drive (``drive.wheels.link``), so the port is never opened twice.

Each line is written whole under a lock (a wheel line can never land in the middle of a servo line). The replies the
firmware sends ("OK" for STOP / CENTER / OFF) are read and dropped before each write, so they never pile up.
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
            self._drain(fd)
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

    def close(self) -> None:
        with self._lock:
            fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def describe(self) -> dict[str, Any]:
        return {"port": self.port, "open": not self.closed, "lines_sent": self.lines_sent}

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


__all__ = ["LinkError", "RP2040Link", "open_uart"]
