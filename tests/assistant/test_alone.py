"""With the internet (or Claude) down LittleBot still sets timers, tells the time, changes its volume and does sums."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("pygame")

from test_session import _service, _wait  # noqa: E402  (tests/assistant is on the path)

from littlebot.assistant import alone  # noqa: E402
from littlebot.brain.providers.base import ProviderError  # noqa: E402
from littlebot.chatgpt.tools import RobotToolbox  # noqa: E402
from littlebot.screens.service import ScreenService  # noqa: E402
from littlebot.testing import make_test_context  # noqa: E402


class Down:
    """A brain that can't be reached."""

    name, model = "claude", "fake"

    def __init__(self, kind: str = "network") -> None:
        self.kind = kind
        self.asked = 0

    async def reply(self, *_a: Any, **_kw: Any) -> Any:
        self.asked += 1
        raise ProviderError("down", kind=self.kind)


@pytest.fixture
def ctx():
    c = make_test_context()
    c.screens = ScreenService(c)
    yield c
    c.screens.close("the test is over")
    c.screens.detach()


async def say(ctx: Any, words: str) -> str | None:
    return await alone.answer(words, RobotToolbox(ctx, mode="chat", defer=True), ctx)


@pytest.mark.parametrize("words, said", [
    ("What's 12 times 14?", "That's 168."),
    ("what is the square root of seventeen sixty four", "That's 42."),
    ("Switch to dark mode.", "Dark mode."),
    ("Tell me a story about a dragon.", None),
    ("Play some music.", None),
    ("What's the capital of France?", None),
    ("Why do we have timers?", None),
    ("", None),
])
async def test_what_it_can_do_by_itself(ctx: Any, words: str, said: str | None) -> None:
    assert await say(ctx, words) == said


async def test_the_time_and_the_date(ctx: Any) -> None:
    clock = await say(ctx, "What time is it?")
    assert clock.startswith("It's ") and clock.endswith("m.") and ":" in clock
    day = await say(ctx, "What day is it today?")
    assert any(d in day for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"))


async def test_timers_are_set_asked_about_and_stopped(ctx: Any) -> None:
    assert await say(ctx, "How long is left on the timer?") == "There's no timer running."
    assert await say(ctx, "Set a timer for ten minutes.") == "Okay, 10 minutes on the timer."
    assert await say(ctx, "Set a pasta timer for 8 minutes please") == "Okay, 8 minutes on the pasta timer."
    left = await say(ctx, "how much time is left on the pasta timer")
    assert left.startswith("The pasta timer has ") and ("7 minutes" in left or "8 minutes" in left)
    assert await say(ctx, "Cancel the pasta timer.") == "Okay, the timer is off."
    assert "pasta" not in ctx.screens.timers_now().lower() and "left" in ctx.screens.timers_now()
    assert await say(ctx, "stop the timer") == "Okay, the timer is off."
    assert ctx.screens.timers_now() == "" and await say(ctx, "cancel the timer") == "There's no timer running."


async def test_two_timers_without_a_name_go_by_their_length(ctx: Any) -> None:
    await say(ctx, "Set a timer for ten minutes.")
    await say(ctx, "Set a timer for 3 minutes.")
    left = await say(ctx, "How long is left on the 3 minute timer?")
    assert left.startswith("The timer has ") and ("3 minutes" in left or "2 minutes" in left)
    assert await say(ctx, "Cancel the 3 minute timer.") == "Okay, the timer is off."
    assert "9:" in ctx.screens.timers_now() or "10:00" in ctx.screens.timers_now()


async def test_the_volume(ctx: Any) -> None:
    said = await say(ctx, "Can you turn the volume to 40 percent?")
    assert said == "Volume 40."
    assert "40" in await say(ctx, "What's your volume?")


async def test_the_weather_without_the_brain(ctx: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its key was refused, or its credit is used up: the weather service still answers."""
    from littlebot.info import weather

    async def report(place: Any, days: int = 2) -> dict[str, Any]:
        return {"now": {"temperature": -3, "conditions": "Light snow"}, "forecast": [
            {"day": "today", "high": 1, "low": -6, "conditions": "Snow", "chance_of_rain_or_snow_percent": 80},
            {"day": "tomorrow", "high": 4, "low": -1, "conditions": "Partly cloudy", "chance_of_rain_or_snow_percent": 0}]}

    monkeypatch.setattr(weather, "get_weather", lambda _ctx: SimpleNamespace(report=report))
    assert await say(ctx, "What's the weather like?") == (
        "It's minus 3 degrees and light snow. It goes up to 1 today, with an 80 percent chance of rain or snow.")
    assert await say(ctx, "What will the weather be tomorrow?") == (
        "Tomorrow: partly cloudy, between minus 1 and 4 degrees.")

    async def none(place: Any, days: int = 2) -> dict[str, Any]:
        raise weather.WeatherError("no internet")

    monkeypatch.setattr(weather, "get_weather", lambda _ctx: SimpleNamespace(report=none))
    assert await say(ctx, "What's the weather like?") is None


async def test_in_a_conversation_without_the_internet() -> None:
    down = Down()
    svc, stt, tts, _audio = _service(down, follow_up_seconds=5.0)
    svc.ctx.screens = ScreenService(svc.ctx)

    async def ask(words: str, answer: str, times: int = 1) -> None:
        await _wait(lambda: stt.stream is not None and svc.status().get("phase") == "listening")
        stt.say(words)
        await _wait(lambda: " ".join(tts.said).count(answer) == times)

    await svc.start()
    try:
        assert (await svc.start_session(parent_present=True))["ok"]
        await ask("Set a timer for five minutes.", "Okay, 5 minutes on the timer.")
        assert "left" in svc.ctx.screens.timers_now()
        await ask("Who was the first person on the moon?", alone.STILL_CAN)
        await ask("Who was the second one?", alone.NO_INTERNET, times=2)
        assert " ".join(tts.said).count(alone.STILL_CAN) == 1  # once a conversation
        assert down.asked == 3  # the brain first, every time: it says it better
    finally:
        await svc.stop()
        svc.ctx.screens.close("the test is over")
        svc.ctx.screens.detach()


def test_other_failures_keep_their_own_words() -> None:
    assert alone.sorry("auth_error", first=True) is None and alone.sorry("refused", first=True) is None
