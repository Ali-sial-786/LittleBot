"""LittleBot starts again in the same process: into its deep sleep, and out of it (littlebot/app/deep_sleep.py).

It could also end and leave the rest to systemd, like the dashboard's Restart button. But systemd takes such an end for
a failure: it waits longer every time (up to a minute), and after five of them in ten minutes it doesn't start LittleBot
again at all. Somebody who tries the deep sleep out a few times, away from home, would be left without a LittleBot to
talk to. And one that was started by hand wouldn't come back in the first place.

So LittleBot ends the way it always does (everything stopped, the database closed), and then the process turns into a
fresh LittleBot: exec, with the arguments, the folder and the environment it was started with. All its memory is given
back, and to systemd it is still the same LittleBot.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
from pathlib import Path
from typing import Any

from littlebot.core import watchdog

log = logging.getLogger("littlebot.restart")

AGAIN = -1  # what main() returns when LittleBot is to start again right away (no exit code)
FAILED = 75  # littlebot/app/robot.py, RESTART_EXIT_CODE: systemd is to do it
UNIT = "littlebot.service"
LEFT_S = 2.0  # programs LittleBot started, and that are still there, have this long to end by themselves

# As LittleBot was started. (littlebot/app/main.py imports this before anything changes the environment.)
_ENV = dict(os.environ)
_FOLDER = os.getcwd()


def settle(code: int) -> int:
    """The exit code for the program's end. AGAIN: it starts again right here, and this returns only if it can't."""
    return again() if code == AGAIN else code


def again() -> int:
    end_leftovers()
    command = [sys.executable, *sys.orig_argv[1:]]
    logging.shutdown()
    for out in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            out.flush()
    close_on_exec()
    watchdog.notify(watchdog.BUSY, _ENV)
    try:
        with contextlib.suppress(OSError):
            os.chdir(_FOLDER)
        os.execve(sys.executable, command, _ENV)
    except OSError as e:
        with contextlib.suppress(Exception):
            print(f"LittleBot couldn't start again by itself: {e}", file=sys.stderr, flush=True)
    return FAILED


def close_on_exec() -> None:
    """Nothing that is still open goes along: Python's own files don't anyway, those of some libraries would."""
    try:
        fds = [int(name) for name in os.listdir("/proc/self/fd")]
    except OSError:
        return
    for fd in fds:
        if fd > 2:
            with contextlib.suppress(OSError):
                os.set_inheritable(fd, False)


def end_leftovers() -> None:
    """Programs that LittleBot started and that didn't end with it. (When it ends for good, systemd does this.)"""
    try:
        import psutil

        left = _leftovers(psutil)
        if not left:
            return
        log.info("still running, and ended now: %s", ", ".join(sorted({p.info["name"] or "?" for p in left})))
        for p in left:
            with contextlib.suppress(psutil.Error):
                p.terminate()
        _gone, stubborn = psutil.wait_procs(left, timeout=LEFT_S)
        for p in stubborn:
            with contextlib.suppress(psutil.Error):
                p.kill()
        psutil.wait_procs(stubborn, timeout=LEFT_S)
    except Exception:  # noqa: BLE001 - starting again matters more
        log.warning("what LittleBot started couldn't be ended", exc_info=True)


def _leftovers(psutil: Any) -> list[Any]:
    """In the service: everything in its control group, which is exactly what LittleBot started. Else: what descends
    from this process."""
    me = psutil.Process()
    pids = _group_pids()
    found = me.children(recursive=True) if pids is None else [
        p for pid in pids if pid != me.pid for p in _process(psutil, pid)]
    for p in found:
        p.info = {"name": None}
        with contextlib.suppress(psutil.Error):
            p.info["name"] = p.name()
    return found


def _process(psutil: Any, pid: int) -> list[Any]:
    try:
        return [psutil.Process(pid)]
    except psutil.Error:
        return []


def _group_pids(proc: Path = Path("/proc/self/cgroup"), sys_fs: Path = Path("/sys/fs/cgroup")) -> list[int] | None:
    """The processes of LittleBot's own service. None: it doesn't run as one."""
    try:
        for line in proc.read_text().splitlines():
            number, _, group = line.split(":", 2)
            if number == "0" and group.rsplit("/", 1)[-1] == UNIT:
                return [int(x) for x in (sys_fs / group.lstrip("/") / "cgroup.procs").read_text().split()]
    except (OSError, ValueError):
        pass
    return None


def reap() -> None:
    """A fresh start in the same process: children of the one before are still this process's to say goodbye to."""
    with contextlib.suppress(OSError, AttributeError):  # (none; not on Windows)
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
