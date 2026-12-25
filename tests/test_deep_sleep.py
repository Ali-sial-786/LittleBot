"""LittleBot's deep sleep (littlebot/app/deep_sleep.py), and starting again in the same process (littlebot/app/restart.py)."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from littlebot.app import deep_sleep, restart
from littlebot.app.deep_sleep import DeepSleep, Sockets, at_start
from littlebot.app.robot import LittleBot
from littlebot.core import watchdog
from littlebot.core.state import RobotState
from littlebot.hardware.usb_power import UsbPowerError
from littlebot.testing import make_test_context

ROOT = Path(__file__).resolve().parents[1]
posix = pytest.mark.skipif(os.name == "nt", reason="needs a POSIX system")


class Usb:
    """The USB sockets, pretended."""

    def __init__(self, why: str | None = None, off: bool = False) -> None:
        self.why, self._off = why, off
        self.calls: list[Any] = []

    def is_off(self) -> bool:
        return self._off

    def off(self) -> list[str]:
        self.calls.append("off")
        if self.why:
            raise UsbPowerError(self.why)
        self._off = True
        return ["2886:0019", "32e4:9415"]

    def on(self) -> bool:
        self.calls.append("on")
        self._off = False
        return True

    def restore(self, devices=(), wait_s: float = 15.0) -> None:
        self.calls.append(("restore", list(devices)))


# ---------------------------------------------------------------- the note, and how LittleBot starts
def start(folder: Path, usb: Usb | None = None, boot: str = "b1", now: float = 1000.0) -> DeepSleep | None:
    return at_start(folder, usb=usb or Usb(), boot=lambda: boot, now=lambda: now)


def test_the_note_keeps_everything_and_a_broken_one_is_none(tmp_path, caplog):
    note = DeepSleep(since=1.5, why="battery", boot="b1", percent=41, watts=6.9, devices=["2886:0019"], starts=[3.0])
    note.write(tmp_path)
    assert DeepSleep.read(tmp_path) == note and not list(tmp_path.glob("*.part"))
    data = json.loads((tmp_path / "deep_sleep.json").read_text())
    (tmp_path / "deep_sleep.json").write_text(json.dumps({**data, "from_a_newer_version": 1}))
    assert DeepSleep.read(tmp_path) == note
    for bad in ("", "{", "[]", "{}", '{"since": "x"}', '{"since": 1, "starts": 5}'):
        (tmp_path / "deep_sleep.json").write_text(bad)
        assert DeepSleep.read(tmp_path) is None, bad
        assert start(tmp_path) is None and not (tmp_path / "deep_sleep.json").exists()
    assert "can't be read" in caplog.text


def test_an_ordinary_start(tmp_path):
    usb = Usb()
    assert start(tmp_path, usb) is None and usb.calls == [("restore", [])] and not list(tmp_path.iterdir())


def test_it_starts_in_deep_sleep_until_it_is_woken(tmp_path):
    DeepSleep(since=1.0, boot="b1", devices=["2886:0019"]).write(tmp_path)
    usb = Usb(off=True)
    first = start(tmp_path, usb, now=1000.0)
    assert first is not None and first.starts == [1000.0] and usb.calls == []  # the sockets stay as they are
    again = start(tmp_path, usb, now=1200.0)  # after a crash, or an update
    assert again is not None and again.starts == [1000.0, 1200.0] and DeepSleep.read(tmp_path) == again
    again.waking = True
    again.write(tmp_path)
    assert start(tmp_path, usb, now=1210.0) is None
    assert usb.calls == [("restore", ["2886:0019"])] and not (tmp_path / "deep_sleep.json").exists()


def test_switching_the_raspberry_pi_off_and_on_wakes_it(tmp_path):
    DeepSleep(since=1.0, boot="b1").write(tmp_path)
    assert start(tmp_path, boot="b2") is None and not (tmp_path / "deep_sleep.json").exists()


def test_a_deep_sleep_that_keeps_failing_ends(tmp_path, caplog):
    """A LittleBot nobody can reach is of no use. Starts that lie far apart are no reason (an update now and then)."""
    DeepSleep(since=1.0, boot="b1").write(tmp_path)
    assert all(start(tmp_path, now=1000.0 + 700 * i) is not None for i in range(6))
    DeepSleep(since=1.0, boot="b1").write(tmp_path)
    assert all(start(tmp_path, now=1000.0 + 20 * i) is not None for i in range(3))
    assert start(tmp_path, now=1070.0) is None and "4 times in deep sleep within 10 minutes" in caplog.text
    assert start(tmp_path, now=1080.0) is None


def test_a_memory_card_that_cannot_be_written_to(tmp_path, monkeypatch, caplog):
    DeepSleep(since=1.0, boot="b1").write(tmp_path)
    monkeypatch.setattr(DeepSleep, "write", lambda self, folder: (_ for _ in ()).throw(OSError(30, "read-only")))
    assert start(tmp_path) is None and "doesn't stay in deep sleep" in caplog.text


# ---------------------------------------------------------------- the USB sockets
def test_the_sockets_go_off_and_what_was_plugged_in_is_noted(tmp_path):
    note, usb = DeepSleep(since=1.0), Usb()
    s = Sockets(note, tmp_path, usb=usb)
    s.switch_off()
    assert s.off and s.why_on is None and DeepSleep.read(tmp_path).devices == ["2886:0019", "32e4:9415"]
    s.end()
    s.end()
    assert usb.calls == ["off", "on"] and not s.off


def test_after_a_crash_in_deep_sleep_they_are_off_already(tmp_path):
    note, usb = DeepSleep(since=1.0, devices=["2886:0019"]), Usb(off=True)
    s = Sockets(note, tmp_path, usb=usb)
    s.switch_off()
    assert s.off and usb.calls == [] and note.devices == ["2886:0019"]  # (nothing is plugged in now, to look at)
    s.end()
    assert usb.calls == ["on"]


def test_sockets_that_cannot_go_off_say_why(tmp_path):
    s = Sockets(DeepSleep(since=1.0), tmp_path, usb=(usb := Usb(why="a USB drive is in use")))
    s.switch_off()
    s.end()
    assert not s.off and s.why_on == "a USB drive is in use" and usb.calls == ["off"]
    s = Sockets(DeepSleep(since=1.0), tmp_path, usb=(usb := Usb()), allowed=False)
    s.switch_off()
    assert not s.off and "deep_sleep_usb_off" in s.why_on and usb.calls == []


def test_woken_up_before_the_sockets_went_off(tmp_path):
    s = Sockets(DeepSleep(since=1.0), tmp_path, usb=(usb := Usb()))
    s.end()
    s.switch_off()  # (its thread comes late)
    assert usb.calls == [] and not s.off


# ---------------------------------------------------------------- the robot
class Dashboard:
    port = 1

    def __init__(self, status: str = "running") -> None:
        self._status = status

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def health(self) -> dict[str, Any]:
        return {"status": self._status}


@pytest.fixture
def bots(tmp_path, monkeypatch):
    made: list[LittleBot] = []
    usb = Usb()
    monkeypatch.setattr(deep_sleep, "UsbPower", lambda: usb)

    def make(note: DeepSleep | None = None, *, dashboard: Any = "running", **cfg: Any) -> LittleBot:
        ctx = make_test_context(dashboard={"enabled": False}, data_dir=str(tmp_path), **cfg)
        bot = LittleBot(ctx)
        bot.deep_sleep = note
        bot.build_subsystems(only=set())
        bot.dashboard = Dashboard(dashboard) if dashboard else None
        made.append(bot)
        return bot

    yield SimpleNamespace(make=make, usb=usb, folder=tmp_path)
    for bot in made:
        bot.shutdown("test end")


def _until(what, seconds: float = 5.0) -> None:
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_the_robot_goes_into_deep_sleep(bots):
    bot = bots.make()
    bot.start()
    bot.ctx.power = SimpleNamespace(status=lambda: {"percent": 41, "uses_watts": 7.1})
    assert bot.can_deep_sleep and bot.status()["deep_sleep"] is None and not bot.again
    assert bot.request_deep_sleep("test") is True
    assert bot.shutdown_event.is_set() and bot.again and not bot.restart_requested
    assert bot.status()["deep_sleep"] == {"state": "falling_asleep"}
    note = DeepSleep.read(bots.folder)
    assert (note.percent, note.watts, note.why, note.waking) == (41, 7.1, "parent", False)
    assert note.boot == deep_sleep.boot_id() and abs(note.since - time.time()) < 5
    assert "right now" in bot.why_no_deep_sleep() and bot.request_deep_sleep("once more") is False


def test_without_the_dashboard_nothing_could_wake_it(bots):
    for dashboard in (None, "failed"):
        bot = bots.make(dashboard=dashboard)
        assert "Only the dashboard" in bot.why_no_deep_sleep() and bot.request_deep_sleep("test") is False
        assert not bot.shutdown_event.is_set() and DeepSleep.read(bots.folder) is None


def test_no_deep_sleep_when_it_cannot_be_noted(bots, monkeypatch, caplog):
    bot = bots.make()
    monkeypatch.setattr(DeepSleep, "write", lambda self, folder: (_ for _ in ()).throw(OSError(28, "no space left")))
    assert bot.request_deep_sleep("test") is False and not bot.shutdown_event.is_set() and "no space left" in caplog.text


def test_the_robot_in_deep_sleep_and_woken_up(bots):
    note = DeepSleep(since=5.0, percent=41, watts=7.0, boot="b1")
    bot = bots.make(note)
    assert bot.behaviours is None  # nobody opens its eyes, nobody looks at the clock for the night
    bot.start()
    _until(lambda: bot.sockets.off)
    assert bot.ctx.state.state == RobotState.SLEEPING
    assert bot.deep_sleep_view() == {"state": "asleep", "since": 5.0, "why": "parent", "percent_before": 41,
                                     "watts_before": 7.0, "usb_off": True, "usb_why_on": None}
    assert "already" in bot.why_no_deep_sleep() and bot.request_deep_sleep("again") is False
    assert bot.request_wake() is True and bot.again and bot.shutdown_event.is_set()
    assert bot.deep_sleep_view()["state"] == "waking" and DeepSleep.read(bots.folder).waking is True
    assert bot.request_wake() is False
    bot.shutdown("exit")
    assert bots.usb.calls == ["off", "on"]  # the power is back before LittleBot starts again
    assert start(bots.folder) is None


def test_waking_up_with_a_full_memory_card(bots, monkeypatch):
    bot = bots.make(DeepSleep(since=5.0))
    bot.start()
    _until(lambda: bot.sockets.off)
    monkeypatch.setattr(DeepSleep, "write", lambda self, folder: (_ for _ in ()).throw(OSError(28, "no space left")))
    assert bot.request_wake() is True and not (bots.folder / "deep_sleep.json").exists()


def test_deep_sleep_without_a_dashboard_ends_at_once(bots, caplog):
    bot = bots.make(DeepSleep(since=5.0), dashboard="failed")
    bot.start()
    assert bot.again and bot.shutdown_event.is_set() and "would have no end" in caplog.text and bots.usb.calls == []


@pytest.mark.parametrize("how", ["switched off in the settings", "the battery's monitor is on USB"])
def test_when_the_sockets_must_keep_their_power(bots, how):
    settings = "settings" in how
    bot = bots.make(DeepSleep(since=5.0), power={"deep_sleep_usb_off": not settings})
    if not settings:  # (without it nobody would notice an empty battery)
        bot.ctx.power = SimpleNamespace(status=lambda: {"kind": "serial"})
    bot.start()
    _until(lambda: bot.sockets.why_on is not None)
    assert bots.usb.calls == [] and bot.deep_sleep_view()["usb_off"] is False


def test_told_to_end_it_ends_and_to_switch_off_it_switches_off(bots):
    """What systemd says (an update, a restart) comes before the way into deep sleep, and so does an empty battery."""
    bot = bots.make()
    bot.start()
    bot.request_deep_sleep("test")
    bot.request_shutdown("SIGTERM")
    assert not bot.again and not bot.restart_requested
    asleep = bots.make(DeepSleep(since=5.0))
    asleep.start()
    _until(lambda: asleep.sockets.off)
    asleep.request_poweroff("battery empty")
    asleep.shutdown("exit")
    assert asleep.poweroff_requested and not asleep.again and bots.usb.calls == ["off"]  # no need for the power now


# ---------------------------------------------------------------- starting again in the same process
def test_only_again_starts_again(monkeypatch):
    monkeypatch.setattr(restart, "again", lambda: 42)
    assert [restart.settle(c) for c in (0, 1, 75, restart.AGAIN)] == [0, 1, 75, 42]


def test_it_starts_the_way_it_was_started(monkeypatch, tmp_path):
    """The arguments, the environment and the folder from the start, whatever changed them since."""
    did: dict[str, Any] = {}
    monkeypatch.setattr(restart, "end_leftovers", lambda: did.update(ended=True))
    monkeypatch.setattr(restart, "close_on_exec", lambda: None)
    monkeypatch.setattr(restart.logging, "shutdown", lambda: None)
    monkeypatch.setattr(restart.watchdog, "notify", lambda state, env: did.update(told=state) or True)
    monkeypatch.setattr(restart, "_ENV", {"A": "1"})
    monkeypatch.setattr(restart, "_FOLDER", str(tmp_path))
    monkeypatch.setattr(sys, "orig_argv", ["python3", "-m", "littlebot", "--mode", "pi"])

    def execve(program, args, env):
        did.update(program=program, args=args, env=env, folder=os.getcwd())
        raise OSError(12, "out of memory")

    monkeypatch.setattr(restart.os, "execve", execve)
    monkeypatch.chdir("/")
    assert restart.again() == 75  # it can't: systemd is to do it
    assert did["program"] == sys.executable and did["args"] == [sys.executable, "-m", "littlebot", "--mode", "pi"]
    assert did["env"] == {"A": "1"} and did["folder"] == str(tmp_path) and did["ended"]
    assert did["told"] == watchdog.BUSY and "WATCHDOG_USEC=" in watchdog.BUSY


@posix
def test_open_files_do_not_go_along():
    r, w = os.pipe()
    try:
        os.set_inheritable(w, True)
        restart.close_on_exec()
        assert not os.get_inheritable(w) and os.get_inheritable(1)
    finally:
        os.close(r)
        os.close(w)


@posix
def test_programs_littlebot_started_end_with_it(caplog):
    psutil = pytest.importorskip("psutil")
    stubborn = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(60)"
    code = textwrap.dedent(f"""
        import subprocess, sys
        from littlebot.app import restart
        restart.LEFT_S = 0.5
        a = subprocess.Popen(["sleep", "60"])
        b = subprocess.Popen([sys.executable, "-c", {stubborn!r}], stdout=subprocess.PIPE)
        b.stdout.readline()
        restart.end_leftovers()
        print(a.pid, b.pid, flush=True)
        """)
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert not any(psutil.pid_exists(int(pid)) for pid in done.stdout.split())


def test_in_the_service_its_control_group_says_what_littlebot_started(tmp_path):
    proc, group = tmp_path / "cgroup", "user.slice/user-1000.slice/user@1000.service/app.slice/littlebot.service"
    (tmp_path / "sys" / group).mkdir(parents=True)
    (tmp_path / "sys" / group / "cgroup.procs").write_text("812\n990\n")
    proc.write_text(f"0::/{group}\n")
    assert restart._group_pids(proc, tmp_path / "sys") == [812, 990]
    proc.write_text("0::/user.slice/user-1000.slice/session-3.scope\n")  # started by hand: others are in there too
    assert restart._group_pids(proc, tmp_path / "sys") is None
    assert restart._group_pids(tmp_path / "nothing", tmp_path / "sys") is None


# ---------------------------------------------------------------- the whole program
@posix
def test_the_program_goes_into_deep_sleep_wakes_up_and_ends(tmp_path):
    """LittleBot as the service runs it: the same process all the time, and only the last end is one for systemd."""
    log = tmp_path / "log.txt"
    (tmp_path / "extra.yaml").write_text("power: {monitor: simulated, simulated_percent: 64}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("LITTLEBOT")}
    with log.open("wb") as out:
        bot = subprocess.Popen([sys.executable, "-m", "littlebot", "--mode", "offline", "--headless", "--port", "0",
                                "--data-dir", str(tmp_path / "data"), "--config", str(tmp_path / "extra.yaml")],
                               cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
    cookie = csrf = ""

    def words() -> str:
        return log.read_text(errors="replace")

    def port() -> int | None:
        found = re.findall(r"http://127\.0\.0\.1:(\d+)", words())
        return int(found[-1]) if found else None

    def ask(path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
        nonlocal cookie, csrf
        request = urllib.request.Request(f"http://127.0.0.1:{port()}/api{path}", headers={
            "Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf},
            data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                if r.headers.get("Set-Cookie"):
                    cookie = r.headers["Set-Cookie"].split(";")[0]
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
        except OSError:
            return 0, {}

    def state() -> str:
        code, st = ask("/status")
        return "?" if code != 200 else (st["deep_sleep"] or {"state": "awake"})["state"]

    try:
        _until(lambda: re.search(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b", words()) and port(), 40)
        setup = {"setup_code": re.search(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b", words())[1], "password": "a-good-parent-password"}
        _until(lambda: ask("/health")[0] == 200, 20)
        code, answer = ask("/setup", setup)
        assert code == 200, answer
        csrf = answer["csrf_token"]
        assert state() == "awake"
        assert ask("/deep-sleep", {"confirm": True})[0] == 200
        _until(lambda: state() == "asleep", 40)
        code, st = ask("/status")
        assert st["state"]["state"] == "SLEEPING" and st["audio"] == {"status": "unavailable"}
        assert st["deep_sleep"]["usb_off"] is False and "Raspberry Pi 5" in st["deep_sleep"]["usb_why_on"]
        assert ask("/activities")[1]["code"] == "deep_sleep"
        assert ask("/deep-sleep/wake", {})[0] == 200
        _until(lambda: state() == "awake", 40)
        assert ask("/activities")[0] == 200 and not (tmp_path / "data" / "deep_sleep.json").exists()
        assert bot.poll() is None  # the same process since the beginning
        bot.send_signal(signal.SIGTERM)
        assert bot.wait(30) == 0
    finally:
        if bot.poll() is None:
            bot.kill()
            bot.wait()
    assert "Traceback" not in words() and " ERROR " not in words(), words()[-3000:]
