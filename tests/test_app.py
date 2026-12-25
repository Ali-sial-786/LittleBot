"""Composition root + behaviour glue tests (with fakes, no real subsystems)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from littlebot.app import main as main_mod
from littlebot.app import robot as robot_mod
from littlebot.app.behaviours import Behaviours
from littlebot.app.main import build_parser, overrides_from_args
from littlebot.app.robot import LittleBot
from littlebot.core.events import Topics
from littlebot.core.state import RobotState
from littlebot.testing import make_test_context


def _robot(**cfg):
    ctx = make_test_context(dashboard={"enabled": False}, **cfg)
    bot = LittleBot(ctx)
    bot.build_subsystems(only=set())  # glue only; fakes are pre-injected on ctx
    return bot


def test_cli_overrides():
    args = build_parser().parse_args(["--headless", "--lan", "--port", "9001", "--debug", "--scale", "1.5"])
    o = overrides_from_args(args)
    assert o["display"] == {"headless": True, "show_debug": True, "scale": 1.5}
    assert o["dashboard"] == {"port": 9001, "lan_access": True}
    assert o["logging"] == {"level": "DEBUG"}
    assert overrides_from_args(build_parser().parse_args(["--port", "0"]))["dashboard"] == {"port": 0}  # any free one


def test_robot_start_stop_lifecycle():
    bot = _robot()
    bot.start()
    try:
        assert bot.runtime.running
        st = bot.status()
        assert st["state"]["state"] == "IDLE"
        assert st["mode"] == "simulation"
        assert st["face"]["expression"] == "neutral"
    finally:
        bot.shutdown("test")
    assert not bot.runtime.running
    # Motion made safe on shutdown.
    assert bot.ctx.motion.estop is True


def test_state_changes_drive_face():
    bot = _robot()
    bot.start()
    try:
        ctx = bot.ctx
        ctx.state.transition(RobotState.LISTENING, "test")
        assert ctx.face.state == "listening"
        ctx.state.transition(RobotState.SLEEPING, "test", force=True)
        assert ctx.face.state == "sleeping" and ctx.face.expression == "sleepy"
        ctx.state.transition(RobotState.IDLE, "wake")
        assert ctx.face.state == "idle"
        assert ("open_eyes", (), {}) in ctx.face.calls
    finally:
        bot.shutdown("test")


def test_camera_faces_drive_gaze_and_presence_wakes():
    bot = _robot()
    bot.start()
    try:
        ctx = bot.ctx
        ctx.bus.publish(Topics.VISION_FACES, {"faces": [
            {"x": 0, "y": 0, "w": 10, "h": 10, "gaze_x": 0.2, "gaze_y": 0.4},
            {"x": 0, "y": 0, "w": 50, "h": 50, "gaze_x": 0.8, "gaze_y": 0.6},
        ]})
        assert ctx.face.gaze == (0.8, 0.6)  # follows the biggest (closest) face
        ctx.settings.set("vision.follow_faces", False)
        ctx.bus.publish(Topics.VISION_FACES, {"faces": [{"w": 5, "h": 5, "gaze_x": 0.1, "gaze_y": 0.1}]})
        assert ctx.face.gaze == (0.8, 0.6)
        bot.sleep()
        assert ctx.state.state == RobotState.SLEEPING
        ctx.bus.publish(Topics.VISION_PERSON_PRESENT, {"gaze_x": 0.5, "gaze_y": 0.5})
        assert ctx.state.state == RobotState.IDLE
    finally:
        bot.shutdown("test")


def test_stop_all_calms_everything():
    bot = _robot()
    bot.start()
    try:
        ctx = bot.ctx
        lease = ctx.arbiter.acquire("something", ["face"], 50)
        ctx.state.transition(RobotState.PLAYING_ACTIVITY, "test")
        bot.runtime.run(bot.stop_all("test"))
        assert ctx.state.state == RobotState.IDLE
        assert lease is not None and not lease.active
        assert ("stop_output", (), {}) in ctx.audio.calls
        assert ("cancel", (), {}) in ctx.motion.calls
        assert any(e.topic == Topics.STOP_ALL for e in ctx.bus.recent(50))
    finally:
        bot.shutdown("test")


def test_missing_subsystems_do_not_crash_status():
    ctx = make_test_context(fakes=False, dashboard={"enabled": False})
    from littlebot.testing import FakeFace

    ctx.face = FakeFace(ctx.bus)
    bot = LittleBot(ctx)
    bot.build_subsystems(only={"face"})
    st = bot.status()
    for name in ("audio", "vision", "motion", "media", "activities"):
        assert st[name] == {"status": "unavailable"}
    bot.runtime.start()
    bot.runtime.run(bot.stop_all("test"))
    bot.runtime.stop()


async def test_idle_watch_gets_sleepy(monkeypatch):
    ctx = make_test_context()
    ctx.settings.set("system.sleep_after_idle_minutes", 0.0001)
    b = Behaviours(ctx)
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def fast_sleep(s):
        sleeps.append(s)
        await real_sleep(0.01)

    monkeypatch.setattr("littlebot.app.behaviours.asyncio.sleep", fast_sleep)
    await b.start()
    try:
        for _ in range(100):
            if ctx.state.state == RobotState.SLEEPING:
                break
            await real_sleep(0.01)
        assert ctx.state.state == RobotState.SLEEPING
    finally:
        await b.stop()


async def test_a_talk_through_the_dashboard_keeps_it_awake():
    """Typed answers change no state: without this the quiet minutes ran on through a whole chat."""
    from littlebot.assistant.events import ASKED

    ctx = make_test_context()
    b = Behaviours(ctx)
    await b.start()
    try:
        b._last_activity -= 599.0
        ctx.bus.publish(ASKED, {"source": "dashboard"})
        assert time.monotonic() - b._last_activity < 1.0
    finally:
        await b.stop()


async def test_greeting_a_dozing_face_wakes_it_gently():
    ctx = make_test_context()
    b = Behaviours(ctx)
    await b.start()
    try:
        face = ctx.face
        ctx.bus.publish(Topics.VISION_PERSON_PRESENT, {"gaze_x": 0.5, "gaze_y": 0.5})
        assert face.called("play_animation")[-1] == (("bounce",), {})  # awake: the usual happy bounce
        face.calls.clear()
        b._greeted_at = 0.0
        face.dozing = True  # the real face (littlebot/face/doze.py) dozes when nothing happens
        ctx.bus.publish(Topics.VISION_PERSON_PRESENT, {"gaze_x": 0.5, "gaze_y": 0.5})
        assert face.called("set_expression")[-1] == (("happy",), {"hold": 2.5})
        assert not face.called("play_animation")  # its own stretch and blink, not a jump
        face.calls.clear()
        ctx.bus.publish(Topics.VISION_PERSON_LEFT, {})
        assert not face.called("set_expression")  # someone leaving doesn't wake it
        assert face.called("clear_gaze")
    finally:
        await b.stop()


def test_parts_that_are_not_there_are_named(monkeypatch):
    """One that can't be loaded, one that can't be built and one that doesn't start: LittleBot runs without them, and
    says which (the self-check, and scripts/update.py when it tries a new version)."""
    class Bad(robot_mod.Service):
        name = "bad"

        async def start(self):
            raise RuntimeError("no such device")

    parts = {"littlebot.activities": None, "littlebot.games": lambda ctx: 1 / 0, "littlebot.info": lambda ctx: Bad(),
             "littlebot.dashboard": None}
    monkeypatch.setattr(robot_mod, "SUBSYSTEMS", [("activities", "littlebot.activities"), ("games", "littlebot.games"),
                                                  ("info", "littlebot.info")])
    monkeypatch.setattr(robot_mod, "_load_factory", parts.__getitem__)
    ctx = make_test_context(dashboard={"enabled": True})
    ctx.activities = ctx.games = ctx.info = None
    bot = LittleBot(ctx)
    bot.build_subsystems()
    bot.start()
    try:
        assert bot.broken() == ["activities", "dashboard", "games", "info"]
        services = bot.status()["services"]
        assert {n: s["status"] for n, s in services.items()} == dict.fromkeys(bot.broken(), "failed")
        assert services["games"]["detail"] == "can't be built" and services["info"]["detail"] == "start failed"
    finally:
        bot.shutdown("test")


def _program(tmp_path: Path, bot: str) -> subprocess.CompletedProcess[str]:
    """LittleBot as a program of its own, with a pretended robot; what it wrote and how it ended."""
    code = textwrap.dedent("""
        import threading, time
        from littlebot.app import main, robot
        from littlebot.testing import make_test_context
        main.END_WITHIN_S, main.EXIT_WITHIN_S = 0.5, 0.5

        class Bot:
            restart_requested = poweroff_requested = False
            def __init__(self):
                self.ctx, self.shutdown_event = make_test_context(), threading.Event()
            def start(self): pass
            def broken(self): return []
            def request_shutdown(self, reason, restart=False): self.shutdown_event.set()
            def shutdown(self, reason): print("stopped", flush=True)
        """) + textwrap.dedent(bot) + textwrap.dedent(f"""
        robot.LittleBot.create = classmethod(lambda cls, cfg: Bot2())
        import sys
        sys.argv = ["littlebot", "--headless", "--mode", "offline", "--data-dir", {str(tmp_path)!r}, "--run-for", "0.1"]
        main.run()
        """)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          cwd=Path(__file__).resolve().parents[1])


def test_shutting_down_ends_as_asked_whatever_hangs(tmp_path):
    """A part that never stops, and a library's thread that never ends: systemd would end LittleBot after 20 s and, as
    after a crash, start it again."""
    done = _program(tmp_path, """
        class Bot2(Bot):
            def shutdown(self, reason):
                time.sleep(60)
        """)
    assert done.returncode == 0 and "something hangs while LittleBot ends" in done.stdout + done.stderr
    assert "time.sleep(60)" in done.stderr or "in shutdown" in done.stderr  # where it hung
    done = _program(tmp_path, """
        class Bot2(Bot):
            restart_requested = True
            def start(self):
                threading.Thread(target=time.sleep, args=(60,)).start()
        """)
    assert done.returncode == robot_mod.RESTART_EXIT_CODE and "stopped" in done.stdout and "hangs" not in done.stderr


def test_a_trial_start_says_which_parts_are_missing(tmp_path):
    done = _program(tmp_path, """
        class Bot2(Bot):
            def broken(self):
                return ["dashboard", "media"]
        """)
    assert done.returncode == main_mod.NOT_ALL_PARTS
    assert done.stderr.rstrip().endswith(main_mod.PARTS + "dashboard, media")


def test_the_wheels_stop_even_when_the_end_hangs(monkeypatch):
    stopped, ended = [], []
    monkeypatch.setattr(main_mod.os, "_exit", ended.append)
    monkeypatch.setattr(main_mod.faulthandler, "dump_traceback", lambda **_: None)
    robot = SimpleNamespace(shutdown_event=threading.Event(),
                            ctx=SimpleNamespace(motion=SimpleNamespace(emergency_stop=stopped.append)))
    robot.shutdown_event.set()
    main_mod._end_in_time(robot, threading.Event(), lambda: 7, within=0.01)
    assert stopped == ["shutdown"] and ended == [7]
    done = threading.Event()
    done.set()
    main_mod._end_in_time(robot, done, lambda: 8, within=0.01)  # it ended by itself: nothing to do
    assert ended == [7]


def test_restart_request_sets_flag_and_exit_code(monkeypatch):
    from littlebot.app.robot import RESTART_EXIT_CODE

    bot = _robot()
    bot.request_shutdown("dashboard restart", restart=True)
    assert bot.shutdown_event.is_set() and bot.restart_requested
    bot.request_shutdown("later plain shutdown")
    assert bot.restart_requested  # a pending restart is not cancelled

    class _Bot:
        def __init__(self):
            self.ctx = bot.ctx
            self.shutdown_event = bot.shutdown_event
            self.restart_requested = True

        def start(self):
            pass

        def shutdown(self, reason=""):
            pass

        def request_shutdown(self, *a, **k):
            pass

    monkeypatch.setattr("littlebot.app.robot.LittleBot.create", classmethod(lambda cls, cfg: _Bot()))
    assert main_mod.main(["--headless", "--no-dashboard", "--mode", "offline", "--data-dir", "/tmp/claude-0/lb-restart"]) == RESTART_EXIT_CODE
