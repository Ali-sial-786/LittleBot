"""Night time (littlebot/core/night.py): quieter and darker between two times, and back in the morning."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, time

import pytest

from littlebot.chatgpt.tools import RobotToolbox
from littlebot.core.night import NightTime, between, clock_time
from littlebot.testing import make_test_context

LEVELS = ("audio.volume", "media.volume", "display.brightness")


class Clock:
    def __init__(self, at: str) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return datetime.fromisoformat(f"2026-12-24T{self.at}:00")


@pytest.fixture
def robot():
    ctx = make_test_context()
    s = ctx.settings
    s.set("audio.volume", 0.7)
    s.set("media.volume", 0.2)  # quieter than the night already
    s.set("display.brightness", 1.0)
    clock = Clock("18:00")
    ctx.night = NightTime(ctx, now=clock)
    return ctx, clock


def levels(ctx) -> tuple[float, ...]:
    return tuple(ctx.settings.get(k) for k in LEVELS)


@pytest.mark.parametrize(("now", "start", "end", "night"), [
    ("19:29", "19:30", "06:30", False), ("19:30", "19:30", "06:30", True), ("23:59", "19:30", "06:30", True),
    ("00:00", "19:30", "06:30", True), ("06:29", "19:30", "06:30", True), ("06:30", "19:30", "06:30", False),
    ("13:00", "12:30", "14:00", True), ("14:00", "12:30", "14:00", False), ("12:00", "12:00", "12:00", False)])
def test_between_also_past_midnight(now, start, end, night):
    assert between(time.fromisoformat(now), start, end) is night


def test_only_times_of_the_day():
    assert clock_time(" 7:05 ") == "07:05"
    for wrong in ("24:00", "7", "7:5", "19:60", "eight", "", None):
        with pytest.raises(ValueError):
            clock_time(wrong)


def test_off_until_a_parent_wants_it(robot):
    ctx, clock = robot
    clock.at = "23:00"
    assert ctx.night.tick() is False and levels(ctx) == (0.7, 0.2, 1.0) and not ctx.night.active


def test_quieter_and_darker_at_night_and_back_in_the_morning(robot):
    ctx, clock = robot
    ctx.night.change(enabled=True)
    assert levels(ctx) == (0.7, 0.2, 1.0)
    clock.at = "19:30"
    ctx.night.tick()
    assert levels(ctx) == (0.25, 0.2, 0.3) and ctx.night.active  # never louder than it was
    ctx.settings.set("audio.volume", 0.5)  # somebody turns it up in the night: that holds until morning
    clock.at = "03:00"
    ctx.night.tick()
    assert levels(ctx) == (0.5, 0.2, 0.3)
    clock.at = "06:30"
    ctx.night.tick()
    assert levels(ctx) == (0.7, 0.2, 1.0) and not ctx.night.active


def test_switched_off_in_the_night_everything_is_back_at_once(robot):
    ctx, clock = robot
    clock.at = "22:00"
    assert ctx.night.change(enabled=True)["active"] and levels(ctx) == (0.25, 0.2, 0.3)
    assert not ctx.night.change(enabled=False)["active"] and levels(ctx) == (0.7, 0.2, 1.0)


def test_other_values_count_at_once_and_leave_the_rest_alone(robot):
    ctx, clock = robot
    clock.at = "22:00"
    ctx.night.change(enabled=True)
    ctx.settings.set("audio.volume", 0.6)
    ctx.night.change(brightness=0.5)
    assert levels(ctx) == (0.6, 0.2, 0.5)
    ctx.night.change(volume=0.1)
    assert levels(ctx) == (0.1, 0.1, 0.5)
    ctx.night.change(volume=1.0, brightness=1.0)  # no more than by day
    assert levels(ctx) == (0.7, 0.2, 1.0)
    clock.at = "07:00"
    ctx.night.tick()
    assert levels(ctx) == (0.7, 0.2, 1.0)


def test_a_restart_in_the_night_loses_nothing(robot):
    ctx, clock = robot
    clock.at = "22:00"
    ctx.night.change(enabled=True)
    again = NightTime(ctx, now=clock)
    again.tick()
    assert levels(ctx) == (0.25, 0.2, 0.3)
    clock.at = "09:00"  # it was switched off until the morning
    NightTime(ctx, now=clock).tick()
    assert levels(ctx) == (0.7, 0.2, 1.0)


def test_a_wrong_time_changes_nothing(robot):
    ctx, _ = robot
    with pytest.raises(ValueError):
        ctx.night.change(enabled=True, start="20:00", end="late")
    st = ctx.night.status()
    assert (st["enabled"], st["start"], st["end"]) == (False, "19:30", "06:30")


async def test_it_watches_the_clock_and_the_settings(robot, monkeypatch):
    monkeypatch.setattr("littlebot.core.night.EVERY_S", 0.01)
    ctx, clock = robot
    await ctx.night.start()
    try:
        ctx.settings.set("night.enabled", True)
        assert levels(ctx)[0] == 0.7
        clock.at = "20:00"
        for _ in range(200):
            if ctx.night.active:
                break
            await asyncio.sleep(0.01)
        assert levels(ctx) == (0.25, 0.2, 0.3)
        ctx.settings.set("night.start", "21:00")  # not night yet, then
        assert levels(ctx) == (0.7, 0.2, 1.0)
    finally:
        await ctx.night.stop()


async def test_by_voice(robot):
    ctx, clock = robot
    box = RobotToolbox(ctx, mode="live")

    async def say(name: str, **args) -> str:
        return await box.run(name, json.dumps(args))

    assert await say("night_time") == "ok: night time is switched off"
    clock.at = "21:00"
    told = await say("night_time", start="20:00", end="7:00")
    assert told.startswith("ok: night time is every day from 20:00 until 07:00") and told.endswith("It is night time now")
    assert levels(ctx) == (0.25, 0.2, 0.3)
    assert (await say("night_time", start="eight")).startswith("error: expected a time like 19:30")
    assert await say("night_time", on=False) == "ok: night time is switched off" and levels(ctx) == (0.7, 0.2, 1.0)
    assert await say("set_brightness", percent=60) == "ok: the screen's brightness is now 60% (it was 100%)"
    assert "15%" in await say("set_brightness", percent=3)
    assert (await say("set_brightness", percent="dark")).startswith("error:")
