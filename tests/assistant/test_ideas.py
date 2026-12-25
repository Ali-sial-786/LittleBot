""""What can you do?": what works on this robot, on a card whose ideas can be tapped."""

from __future__ import annotations

import random
from collections import deque
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("pygame")

from test_session import Scripted, _service, _wait  # noqa: E402  (tests/assistant is on the path)

from littlebot.assistant import ideas, intents  # noqa: E402
from littlebot.chatgpt.tools import RobotToolbox  # noqa: E402
from littlebot.screens import base, preview  # noqa: E402
from littlebot.screens.cards.ideas import SAMPLES, IdeasCard  # noqa: E402
from littlebot.screens.service import ScreenService  # noqa: E402
from littlebot.skills.hub import SkillHub  # noqa: E402
from littlebot.testing import make_test_context  # noqa: E402


@pytest.fixture
def ctx():
    c = make_test_context()
    c.skills = SkillHub(c)
    yield c
    c.db.close()


@pytest.mark.parametrize("words", [
    "What can you do?", "what can I ask you", "So what can you do for me?", "What else can you do?", "what can LittleBot do",
    "Tell me what you can do.", "what are you able to do", "What kind of things can I ask you?", "How do I use you?",
    "what can we do", "What things can you help me with?", "Okay, what can you do?",
])
def test_the_question(words: str) -> None:
    hit = intents.match(words)
    assert (hit is not None and hit.name == "ideas") is (words != "what can we do"), words


@pytest.mark.parametrize("words", ["What can you do with leftover rice?", "What can you do about a cold?",
                                   "What did you do today?", "what can I do for Zayn's birthday", "Can you do a dance?"])
def test_other_questions_are_the_brains(words: str) -> None:
    hit = intents.match(words)
    assert hit is None or hit.name != "ideas"


def test_only_what_is_set_up_here(ctx: Any) -> None:
    says = {i.label for i in ideas.available(ctx)}
    assert {"Timers", "Lists", "Reminders", "Messages", "Dark mode"} <= says
    assert not says & {"Smart home", "Calendar", "Baby camera", "Front door"}  # none of them set up here
    ctx.config.skills.messages = False
    assert "Messages" not in {i.label for i in ideas.available(ctx)}
    ctx.skills = None
    ctx.config.mode = type(ctx.config.mode)("offline")
    assert {i.label for i in ideas.available(ctx)} == {"Timers", "Homework", "Dark mode"}


def test_every_idea_belongs_to_a_part_that_exists(ctx: Any) -> None:
    names = {s.name for s in ctx.skills.skills} | {"", "cloud", "games", "media"}
    assert {i.needs for i in ideas.IDEAS} <= names
    assert len({i.say for i in ideas.IDEAS}) == len(ideas.IDEAS)


def test_other_ideas_every_time_until_all_were_shown() -> None:
    shown: deque[str] = deque(maxlen=len(ideas.IDEAS))
    first = ideas.pick(ideas.IDEAS, shown)
    assert [i.label for i in first] == ["Timers", "Reminders", "Lists", "Calendar", "Music", "Weather"]
    seen = {i.say for i in first}
    rng = random.Random(4)
    for _ in range(3):
        some = ideas.pick(ideas.IDEAS, shown, rng=rng)
        assert len(some) == 6 and not seen & {i.say for i in some}
        parts = [i.needs for i in some if i.needs not in ("", "cloud")]
        assert len(set(parts)) == len(parts)  # six kinds, not three voice games
        seen |= {i.say for i in some}
    for _ in range(6):
        assert len(ideas.pick(ideas.IDEAS, shown, rng=rng)) == 6
    few = ideas.IDEAS[:2]
    assert ideas.pick(few, deque(maxlen=9)) == list(few)


def test_the_words(ctx: Any) -> None:
    assert ideas.spoken(ideas.IDEAS) == (
        "I can set timers, remind you of things, keep your lists, play music and games, tell stories, and answer almost "
        "any question. Tap one of these to try it, or just ask me.")
    bare = [i for i in ideas.IDEAS if not i.needs]
    assert ideas.spoken(bare, card=False) == "I can set timers and do sums. Just ask me."


async def test_the_brain_and_gpt_live_know_it_too(ctx: Any) -> None:
    about = await RobotToolbox(ctx, mode="chat", defer=True).run("describe_yourself", {})
    assert "Add milk to the shopping list" in about and "Tell Dad lunch is in the fridge" in about
    assert "kitchen lights" not in about


async def test_the_card() -> None:
    asked: list[str] = []
    host = base.RecordingHost()
    card = IdeasCard(SAMPLES[0], host, ask=asked.append)
    preview.surface(card, seconds=0.5)
    assert card.tap(*card.tile_rect(3).center) and asked == ["Play some jazz"] and host.sounds == ["pop"]
    assert card.tap(*card.tile_rect(0).center) and asked == ["Play some jazz"]  # one at a time
    assert not card.done
    card.update(0.5)
    assert card.done  # it makes room for the answer
    assert not IdeasCard(SAMPLES[0], host, ask=asked.append).tap(500, 40)  # the title
    longest = sorted(ideas.IDEAS, key=lambda i: -len(i.say))[:6]
    built = await base.build({"card": "ideas", "ideas": [{"label": i.label, "say": i.say} for i in longest]}, None, host)
    assert [say for _l, say in built.ideas] == [i.say for i in longest]  # nothing cut off
    assert preview.surface(built, seconds=0.5).get_size() == (base.W, base.H)
    assert await base.build({"card": "ideas"}, None, host) is None


async def test_a_tap_never_leaves_anything_behind() -> None:
    """A child tapping "Remember that Grandma's birthday is May 3rd" must not teach LittleBot a wrong birthday."""
    asked: list[str] = []
    told: list[str] = []
    reminder = {"label": "Reminders", "say": "Remind me at 5 to call Grandma", "try_it": False}
    card = IdeasCard({"card": "ideas", "ideas": [reminder, {"label": "Riddles", "say": "Tell me a riddle"}]},
                     base.RecordingHost(), ask=asked.append, tell=told.append)
    card.tap(*card.tile_rect(0).center)
    assert told == ["Say it like this, in your own words: Remind me at 5 to call Grandma."] and asked == []
    card.update(1.0)
    assert not card.done and card.asked == 0
    card.update(3.0)
    assert card.asked is None  # the next tap counts again
    card.tap(*card.tile_rect(1).center)
    assert asked == ["Tell me a riddle"]
    for label in ("Reminders", "Alarms", "Lists", "Messages", "Memory", "Smart home", "Routines"):
        assert not next(i for i in ideas.IDEAS if i.label == label).try_it, label


async def test_asked_and_tapped_in_a_conversation() -> None:
    asked = Scripted(["The moon is far away.", "It is very far."])
    svc, stt, tts, _audio = _service(asked, follow_up_seconds=5.0)
    svc.ctx.screens = ScreenService(svc.ctx)
    svc.ctx.skills = SkillHub(svc.ctx)
    svc.ctx.assistant = svc
    ideas.SHOWN.clear()
    await svc.start()
    try:
        assert (await svc.start_session(parent_present=True))["ok"]
        await _wait(lambda: stt.stream is not None and svc.status().get("phase") == "listening")
        stt.say("What can you do?")
        await _wait(lambda: "just ask me" in " ".join(tts.said))
        assert asked.questions == []  # at once, without the brain
        card = svc.ctx.screens.current
        assert card.kind == "ideas" and card.ideas[0] == ("Timers", "Set a pasta timer for 8 minutes")
        how = next(n for n, (_label, say) in enumerate(card.ideas) if say in card.only_said)
        card.tap(*card.tile_rect(how).center)
        await _wait(lambda: "in your own words" in " ".join(tts.said))  # in the same conversation, at once
        assert asked.questions == [] and svc.ctx.screens.current is card
        await _wait(lambda: svc.status().get("phase") == "listening")
        card.update(4.0)
        card.tap(*card.tile_rect(0).center)
        await _wait(lambda: bool(asked.questions))
        assert "Set a pasta timer for 8 minutes" in str(asked.questions[0])
        await _wait(lambda: "far away" in " ".join(tts.said))
    finally:
        await svc.stop()
        svc.ctx.screens.close("the test is over")


async def test_tapped_outside_a_conversation_starts_one() -> None:
    asked = Scripted(["Here is a riddle."])
    svc, _stt, tts, _audio = _service(asked)
    await svc.start()
    try:
        assert (await svc.ask("Tell me a riddle"))["ok"]
        await _wait(lambda: "Here is a riddle." in " ".join(tts.said))
        assert "riddle" in str(asked.questions[0]) and svc.status()["active"]
    finally:
        await svc.stop()


async def test_without_a_screen_it_just_says_it(ctx: Any) -> None:
    ctx.screens = SimpleNamespace(show=None)
    assert (await ideas.answer(ctx, shown=deque(maxlen=9))).endswith("Just ask me.")
