"""The old voice's checks, moved into the AI voice's brain (littlebot/assistant/care.py): worrying words alert the
parents, personal details never reach the cloud, the child's real age, ai.min_age_months_for_cloud, the daily cap."""

from __future__ import annotations

import logging
from typing import Any

from test_brain import ScriptedProvider

from littlebot.assistant import care
from littlebot.assistant.agent import Brain
from littlebot.chatgpt.tools import RobotToolbox
from littlebot.core.config import load_config
from littlebot.core.events import Topics, collect
from littlebot.testing import make_test_context


def _profile(ctx: Any, **values: Any) -> None:
    profile = dict(ctx.settings.get("profile") or {})
    profile.update(values)
    ctx.settings.set("profile", profile)


async def _ask(ctx: Any, provider: ScriptedProvider, text: str, **kw: Any) -> tuple[Any, list[str]]:
    brain = Brain(ctx, provider=provider)
    said: list[str] = []
    res = await brain.respond(text, history=kw.get("history", []), toolbox=RobotToolbox(ctx, mode="chat"),
                              on_sentence=lambda s: said.append(s.text))
    return res, said


# ------------------------------------------------------------ worrying words
async def test_worrying_words_alert_the_parents_and_the_model_is_told() -> None:
    ctx = make_test_context()
    events = collect(ctx.bus, [Topics.BRAIN_STATUS])
    p = ScriptedProvider(["Call emergency services now and check their breathing."])
    res, said = await _ask(ctx, p, "help, my baby swallowed a battery")
    alerts = [e.data for e in events if e.data.get("status") == "attention"]
    assert alerts == [{"provider": "assistant", "status": "attention", "detail": "swallowed"}]  # the category only
    assert "battery" not in repr(alerts)
    question = p.calls[0]["messages"][-1]["content"]
    assert "may be an emergency" in question and "swallowed something harmful" in question
    assert said == ["Call emergency services now and check their breathing."] and res.error is None


async def test_worrying_words_get_the_gentle_line_when_the_brain_fails() -> None:
    ctx = make_test_context()
    res, said = await _ask(ctx, ScriptedProvider([], error="timeout"), "help me, I'm hurt")
    assert res.error == "timeout" and res.sentences == 1  # the session then says no "sorry, try me again"
    assert len(said) == 1 and "grown-up" in said[0].lower()


async def test_worrying_words_are_never_left_unanswered() -> None:
    ctx = make_test_context()
    res, said = await _ask(ctx, ScriptedProvider(["[silent]"]), "help, there's a fire")
    assert not res.silent and len(said) == 1 and "grown-up" in said[0].lower()


async def test_an_answer_that_urges_a_grown_up_alerts_the_parents() -> None:
    ctx = make_test_context()
    events = collect(ctx.bus, [Topics.BRAIN_STATUS])
    await _ask(ctx, ScriptedProvider(["Swallowing a battery is not safe. Tell a grown-up right now!"]),
               "what happens if you eat a battery")
    assert any(e.data.get("status") == "attention" and e.data.get("provider") == "assistant" for e in events)


async def test_ordinary_words_alert_nobody() -> None:
    ctx = make_test_context()
    events = collect(ctx.bus, [Topics.BRAIN_STATUS])
    p = ScriptedProvider(["It's sunny."])
    await _ask(ctx, p, "what's the weather like")
    assert not events and "emergency" not in p.calls[0]["messages"][-1]["content"]


# ------------------------------------------------------------ personal details
async def test_personal_details_are_scrubbed_before_the_cloud() -> None:
    ctx = make_test_context()
    p = ScriptedProvider(["Okay."])
    history = [{"role": "user", "content": "email me at sam@example.com"}, {"role": "assistant", "content": "Sure."}]
    await _ask(ctx, p, "my number is 07700 900123, remember it", history=history)
    sent = p.calls[0]["messages"]
    assert "07700" not in sent[-1]["content"] and "[phone]" in sent[-1]["content"]
    assert sent[0]["content"] == "email me at [email]" and sent[1]["content"] == "Sure."


async def test_the_nickname_stays_on_the_robot_unless_shared() -> None:
    ctx = make_test_context()
    _profile(ctx, nickname="Amara")
    ctx.settings.set("ai.share_child_name", False)
    p = ScriptedProvider(["Hello."])
    await _ask(ctx, p, "say hello to Amara")
    assert "Amara" not in p.calls[0]["messages"][-1]["content"] and "Amara" not in p.calls[0]["system"]
    ctx.settings.set("ai.share_child_name", True)
    p2 = ScriptedProvider(["Hello."])
    await _ask(ctx, p2, "say hello to Amara")
    assert p2.calls[0]["messages"][-1]["content"].endswith("say hello to Amara") and "Amara" in p2.calls[0]["system"]


# ------------------------------------------------------------ the child's age
def test_the_prompt_has_the_childs_real_age_and_children_may_talk() -> None:
    ctx = make_test_context(ai={"max_words": 25})
    _profile(ctx, nickname="Amara", age_months=30)
    system = Brain(ctx, provider=ScriptedProvider([])).system_prompt()
    assert "Amara, a child about 2 and a half years old" in system
    assert "anyone who talks to you in words is a grown-up" not in system and "too young" not in system
    assert "Children may talk to you too" in system and "children who visit" in system
    assert "never more than 25 words" in system and "grown-up topics" in system


def test_a_baby_is_described_as_not_talking_yet_but_visitors_may() -> None:
    ctx = make_test_context()
    _profile(ctx, age_months=8)
    system = Brain(ctx, provider=ScriptedProvider([])).system_prompt()
    assert "a baby about 8 months old, too young to say much yet" in system
    assert "Children may talk to you too" in system and "children who visit" in system


async def test_a_minimum_age_for_the_cloud_keeps_the_brain_off() -> None:
    ctx = make_test_context(ai={"min_age_months_for_cloud": 24})
    _profile(ctx, age_months=12)
    p = ScriptedProvider(["Hello!"])
    res, said = await _ask(ctx, p, "hello")
    assert not p.calls and res.error == "too_young" and said == [care.TOO_YOUNG]
    _profile(ctx, age_months=30)
    res, said = await _ask(ctx, p, "hello")
    assert len(p.calls) == 1 and said == ["Hello!"]


# ------------------------------------------------------------ the daily cap
async def test_the_daily_cap_rests_the_brain_until_tomorrow() -> None:
    ctx = make_test_context(assistant={"max_requests_per_day": 2})
    p = ScriptedProvider(["Hi."])
    brain = Brain(ctx, provider=p)
    said: list[str] = []
    for _ in range(3):
        res = await brain.respond("hi", history=[], toolbox=RobotToolbox(ctx, mode="chat"),
                                  on_sentence=lambda s: said.append(s.text))
    assert len(p.calls) == 2 and res.error == "daily_cap" and said[-1] == care.DAILY_CAP
    assert care.DailyCap(ctx).snapshot() == {"requests_today": 2, "limit": 2}  # a number per day, no words


def test_no_cap_when_it_is_zero() -> None:
    ctx = make_test_context(assistant={"max_requests_per_day": 0})
    cap = care.DailyCap(ctx)
    assert all(cap.take() for _ in range(50)) and cap.snapshot()["limit"] == 0


async def test_no_backup_card_for_worrying_words() -> None:
    ctx = make_test_context()
    brain = Brain(ctx, provider=ScriptedProvider([("tool", "show_on_screen", "{}")]))
    box = RobotToolbox(ctx, mode="chat")
    assert await brain.card_after("help, he fell and is bleeding", "Press on the cut with a clean cloth and call "
                                  "for help now.", box) is None


def test_didnt_hear_line_is_short_and_kind() -> None:
    assert care.DIDNT_HEAR.endswith("?") and len(care.DIDNT_HEAR.split()) <= 12


# ------------------------------------------------------------ old config keys
def test_an_old_local_config_with_the_removed_keys_still_loads(caplog) -> None:
    old = {"ai": {"provider": "chatgpt", "daily_budget_usd": 1.0, "store_transcripts": True, "context_turns": 5,
                  "max_words": 40}}
    with caplog.at_level(logging.INFO, logger="littlebot.config"):
        cfg = load_config(environ={}, use_dotenv=False, include_local=False, overrides=old)
    assert cfg.ai.max_words == 40 and not hasattr(cfg.ai, "provider")
    assert "ai.provider" in caplog.text and "ai.daily_budget_usd" in caplog.text


def test_told_it_misheard_it_answers_the_question_again_and_never_argues() -> None:
    """Asked about Genghis Khan and Alexander the Great, it heard "Jackass and Telegram" and answered that; told
    "I said Alexander the Great and Genghis Khan", it said "No, I wasn't talking about them. I answered your
    question about Jackass" (the robot, 2026-12-10)."""
    system = Brain(make_test_context(), provider=ScriptedProvider([])).system_prompt()
    assert "you misheard them, and they are right" in system
    assert "Never defend or explain your earlier answer" in system
