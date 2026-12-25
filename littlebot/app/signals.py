"""SIGTERM (systemd stops or restarts LittleBot) and Ctrl-C end LittleBot, whatever its main thread is doing.

Python runs a signal's handler on the main thread, between two steps of the program. That isn't enough for this one:

* a main thread that is about to wait for good (LittleBot without a screen) takes no further step, so a signal that comes
  at that moment is never heard;
* a handler that interrupts the main thread inside a lock and needs the same lock waits for ever: ``set()`` on the very
  ``threading.Event`` that the main thread is just beginning to wait for.

Both happen, and systemd kills LittleBot after 20 seconds then. So the handlers here do nothing, and a thread of its own
hears of every signal the moment it comes, from Python's C code (``signal.set_wakeup_fd``).
"""

from __future__ import annotations

import contextlib
import logging
import signal
import socket
import threading
from typing import Any, Callable

log = logging.getLogger("littlebot.signals")

ENDS = (signal.SIGINT, signal.SIGTERM)


class EndSignals:
    """From now until ``close()``: ``then("signal 15")`` for every one of them, on a thread of its own. Only the main
    thread can set this up; anywhere else (some tests) nothing changes."""

    def __init__(self, then: Callable[[str], Any]) -> None:
        self._then = then
        self._thread: threading.Thread | None = None
        self._before: dict[int, Any] = {}
        self._ears, self._mouth = socket.socketpair()
        self._mouth.setblocking(False)
        try:
            self._fd = signal.set_wakeup_fd(self._mouth.fileno(), warn_on_full_buffer=False)
        except ValueError:
            self._ears.close()
            self._mouth.close()
            return
        for sig in ENDS:
            with contextlib.suppress(OSError):
                self._before[sig] = signal.signal(sig, _nothing)
        self._thread = threading.Thread(target=self._listen, name="signals", daemon=True)
        self._thread.start()

    def _listen(self) -> None:
        with self._ears:
            while numbers := self._ears.recv(64):
                for number in numbers:
                    if number in ENDS:
                        try:
                            self._then(f"signal {number}")
                        except Exception:  # noqa: BLE001 - the next one may come through
                            log.exception("signal %d went wrong", number)

    def close(self) -> None:
        """They mean what they meant before (SIGTERM: the process ends at once), and all that came until now is done."""
        if self._thread is None:
            return
        for sig, before in self._before.items():
            signal.signal(sig, signal.SIG_DFL if before is None else before)
        signal.set_wakeup_fd(self._fd)
        self._mouth.close()
        self._thread.join(2.0)
        self._thread = None


def _nothing(_signum: int, _frame: Any) -> None:
    """(Without a handler of its own a signal would end the process on the spot.)"""
