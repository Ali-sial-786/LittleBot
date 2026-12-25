"""LittleBot tells systemd that it is alive, and is started again when it hangs.

A crash is easy: the service (scripts/systemd/littlebot.service) starts LittleBot again. A hang is worse: the face
is frozen or nobody answers, but from outside everything looks fine, until somebody pulls the plug. So the stall
watch (littlebot/core/stall_watch.py), which asks the main loop every second whether it still answers, passes every
answer on to systemd ("WATCHDOG=1"). When none came for :data:`SILENT_S`, systemd ends LittleBot and starts it again;
Python writes down first what every thread was doing (faulthandler, littlebot/app/main.py), so the journal says why.

The face counts too: when its loop is stuck for :data:`FACE_SILENT_S`, that is as bad as a stuck main loop. Waiting
for the screen itself doesn't count (it may be off, or a video covers the window): starting again wouldn't help.

LittleBot switches the watchdog on itself, once it runs, instead of the service file doing it: an older LittleBot
started by a newer service file, or the other way round, still works, without one. Without systemd nothing happens.
"""

from __future__ import annotations

import logging
import os
import socket
import time
from typing import Any, Callable, Mapping

log = logging.getLogger(__name__)

SILENT_S = 90.0  # no sign of life for this long: systemd starts LittleBot again
EVERY_S = 10.0  # one is sent this often
FACE_SILENT_S = 60.0  # the face's loop goes round at least once a second, whatever it shows
# LittleBot starts again in the same process (littlebot/app/restart.py): systemd hears nothing until it runs.
BUSY = "WATCHDOG_USEC=300000000\nWATCHDOG=1"


def notify(state: str, env: Mapping[str, str] | None = None) -> bool:
    """Tell systemd something (sd_notify(3)). False when nobody listens."""
    path = (os.environ if env is None else env).get("NOTIFY_SOCKET", "")
    if not path or path[0] not in "/@" or not hasattr(socket, "AF_UNIX"):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | getattr(socket, "SOCK_CLOEXEC", 0)) as s:
            s.sendto(state.encode(), "\0" + path[1:] if path[0] == "@" else path)
        return True
    except OSError as e:
        log.debug("systemd couldn't be told %r: %s", state.split("\n")[0], e)
        return False


def under_systemd(env: Mapping[str, str] | None = None) -> bool:
    """Whether a service manager started this process (and starts it again)."""
    return bool((os.environ if env is None else env).get("INVOCATION_ID"))


class Watchdog:
    """``start()`` once LittleBot runs, ``alive()`` whenever the main loop answered, ``stop()`` before it ends.

    ``face_at()``: when the face's loop was last seen running (None: there is no window, or it waits for the
    screen)."""

    def __init__(self, face_at: Callable[[], float | None] = lambda: None, *,
                 send: Callable[[str], bool] = notify, now: Callable[[], float] = time.monotonic) -> None:
        self._face_at, self._send, self._now = face_at, send, now
        self.on = False
        self._sent = float("-inf")
        self._frozen = False

    def start(self) -> bool:
        self.on = self._send(f"READY=1\nSTATUS=LittleBot is running\nWATCHDOG_USEC={int(SILENT_S * 1e6)}\nWATCHDOG=1")
        if self.on:
            self._sent = self._now()
            log.info("watchdog: systemd starts LittleBot again if it hangs for %.0f s", SILENT_S)
        return self.on

    def alive(self) -> None:
        now = self._now()
        if not self.on or now - self._sent < EVERY_S:
            return
        moved = self._face_at()
        frozen = moved is not None and now - moved > FACE_SILENT_S
        if frozen != self._frozen:
            self._frozen = frozen
            if frozen:
                log.error("the face hasn't moved for %.0f s although LittleBot runs; if it stays like that, systemd "
                          "starts LittleBot again", now - moved)
            else:
                log.info("the face moves again")
        if not frozen:
            self._sent = now
            self._send("WATCHDOG=1")

    def stop(self, *, again: bool = False) -> None:
        """LittleBot is ending: from here on systemd waits as long as for any service that stops, then ends it.
        ``again``: it starts again in the same process, which is no end to systemd."""
        if self.on:
            self.on = False
            self._send(BUSY if again else "STOPPING=1\nSTATUS=LittleBot is stopping")


def of(robot: Any) -> Watchdog:
    """The watchdog for ``robot`` (littlebot/app/robot.py); the face's window keeps ``robot.face_alive_at``."""
    return Watchdog(lambda: getattr(robot, "face_alive_at", None))
