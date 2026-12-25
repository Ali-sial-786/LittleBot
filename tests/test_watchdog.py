"""The watchdog (littlebot/core/watchdog.py): systemd hears that LittleBot is alive, and nothing when it hangs."""

from __future__ import annotations

import configparser
import logging
import socket
import threading
import time
from pathlib import Path

import pytest

from littlebot.core import stall_watch as sw
from littlebot.core import watchdog
from littlebot.core.runtime import AsyncRuntime

ROOT = Path(__file__).resolve().parents[1]


class Systemd:
    """Collects what LittleBot says; the time is set by hand."""

    def __init__(self) -> None:
        self.said: list[str] = []
        self.t = 1000.0

    def send(self, state: str) -> bool:
        self.said.append(state)
        return True

    @property
    def signs(self) -> int:
        return sum(s == "WATCHDOG=1" for s in self.said)


def test_systemd_is_told_over_its_socket(tmp_path):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("needs unix sockets")
    path = str(tmp_path / "notify")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(path)
        s.settimeout(2)
        assert watchdog.notify("WATCHDOG=1", {"NOTIFY_SOCKET": path})
        assert s.recv(100) == b"WATCHDOG=1"
    assert not watchdog.notify("WATCHDOG=1", {"NOTIFY_SOCKET": path + "-gone"})  # nobody there: no error


def test_without_systemd_nothing_happens(caplog):
    assert not watchdog.notify("WATCHDOG=1", {})
    dog = watchdog.Watchdog(send=lambda _s: False)
    assert not dog.start()
    dog.alive()
    dog.stop()
    assert not caplog.records


def test_a_sign_of_life_every_few_seconds_until_it_stops():
    sd = Systemd()
    dog = watchdog.Watchdog(send=sd.send, now=lambda: sd.t)
    dog.alive()
    assert not sd.said  # not before LittleBot runs: starting may take long
    assert dog.start()
    assert f"WATCHDOG_USEC={int(watchdog.SILENT_S * 1e6)}" in sd.said[0].split("\n")
    for _ in range(60):  # the main loop answers once a second
        sd.t += 1.0
        dog.alive()
    assert sd.signs == 60 / watchdog.EVERY_S
    dog.stop()
    assert sd.said[-1].startswith("STOPPING=1")
    sd.t += 100
    dog.alive()
    assert sd.said[-1].startswith("STOPPING=1")


def test_starting_again_in_the_same_process_is_no_end():
    """Into deep sleep and out of it (littlebot/app/restart.py): systemd gives it time, and doesn't count it as a stop."""
    sd = Systemd()
    dog = watchdog.Watchdog(send=sd.send, now=lambda: sd.t)
    dog.start()
    dog.stop(again=True)
    dog.stop()
    assert sd.said[-1] == watchdog.BUSY and not [s for s in sd.said if "STOPPING" in s]
    seconds = int(watchdog.BUSY.split("WATCHDOG_USEC=")[1].split()[0]) / 1e6
    assert seconds > watchdog.SILENT_S and watchdog.BUSY.endswith("WATCHDOG=1")


def test_a_stuck_face_counts_as_hanging_but_not_one_that_waits_for_the_screen(caplog):
    caplog.set_level(logging.INFO, logger="littlebot.core.watchdog")
    sd = Systemd()
    face: dict[str, float | None] = {"at": sd.t}
    dog = watchdog.Watchdog(lambda: face["at"], send=sd.send, now=lambda: sd.t)
    dog.start()

    def run(seconds: float, moving: bool) -> int:
        before = sd.signs
        for _ in range(int(seconds)):
            sd.t += 1.0
            if moving:
                face["at"] = sd.t
            dog.alive()
        return sd.signs - before

    assert run(100, moving=True) == 10
    signs = run(200, moving=False)
    assert signs <= watchdog.FACE_SILENT_S / watchdog.EVERY_S  # then silence: systemd starts it again
    assert "the face hasn't moved" in caplog.text
    assert run(20, moving=True) >= 2 and "the face moves again" in caplog.text
    face["at"] = None  # the screen is off, or a video covers the window
    assert run(1000, moving=False) == 100


def test_the_main_loop_gives_the_signs_and_none_while_it_is_stuck(monkeypatch):
    monkeypatch.setattr(sw, "PING_EVERY_S", 0.01)
    monkeypatch.setattr(sw, "STUCK_AFTER_S", 0.05)
    rt = AsyncRuntime(name="test-loop")
    rt.start()
    alive: list[float] = []
    watch = sw.StallWatch(rt, sample=dict, on_alive=lambda: alive.append(time.monotonic()))
    go_on = threading.Event()
    try:
        watch.start()
        deadline = time.monotonic() + 5
        while len(alive) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(alive) >= 3
        stuck = threading.Event()

        def hang() -> None:
            stuck.set()
            go_on.wait(5)

        rt.call_soon(hang)
        assert stuck.wait(2)
        time.sleep(0.05)
        n = len(alive)
        time.sleep(0.2)
        assert len(alive) == n
        go_on.set()
        deadline = time.monotonic() + 5
        while len(alive) == n and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(alive) > n
    finally:
        go_on.set()
        watch.stop()
        rt.stop()


@pytest.mark.parametrize("unit", ["scripts/systemd/littlebot.service", "scripts/littlebot.service"])
def test_the_services_let_littlebot_speak_to_systemd(unit):
    cp = configparser.RawConfigParser(strict=False, delimiters=("=",), comment_prefixes=("#", ";"))
    cp.optionxform = str  # type: ignore[assignment,method-assign]
    cp.read_string((ROOT / unit).read_text())
    svc = cp["Service"]
    assert svc["NotifyAccess"] == "main" and svc["Restart"] == "on-failure"
    assert "WatchdogSec" not in svc  # LittleBot switches it on itself, so an older LittleBot isn't ended for silence
