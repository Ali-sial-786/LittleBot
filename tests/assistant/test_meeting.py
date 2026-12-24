"""Meeting somebody new (littlebot/assistant/meeting.py): the answer first, then "what's your name?", and the next time
LittleBot knows them. ``talkers.Room`` says who talks."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
from talkers import Room, begin, until_over  # tests/assistant is on the path, as for test_lipsync
from test_session import Scripted

from littlebot.assistant.meeting import AGAIN, FINE, FULL, JUST_NICE, KNOWN, NICE, QUESTIONS, TAKEN, Meeting, Strangers
from littlebot.voices.likeness import Sketch
from littlebot.voices.service import Heard

SAM, TOM, KIM = 0, 1, 2


async def _conversation(svc: Any, room: Room, who: int) -> None:
    """The conversation, begun by ``who``, until everything was said and answered."""
    await begin(svc, room, who)
    await until_over(svc, room)


def _asked(tts: Any) -> int:
    """How often it asked for a name."""
    said = " ".join(tts.said)
    return sum(said.count(q.split(". ")[0]) for q in QUESTIONS)


def _on_the_list(svc: Any) -> dict[str, int]:
    """Who's who: {name: how many voiceprints}."""
    store = svc.ctx.voices.store
    counts = store.counts()
    return {p["name"]: counts.get(p["id"], {}).get("samples", 0) for p in store.people.people()}


# ------------------------------------------------------------ whole conversations
async def test_a_new_voice_gets_the_answer_then_is_asked_for_a_name_and_known_the_next_time() -> None:
    room, brain = Room(), Scripted(["It is sunny."], ["Hello again!"])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "I'm Tom", then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 1
    said = " ".join(tts.said)
    assert said.index("It is sunny.") < said.index("What's your name?") < said.index("Tom")
    assert NICE[0].format(name="Tom").split("! ")[0] in said or NICE[1].format(name="Tom").split(", ")[0] in said
    assert _on_the_list(svc) == {"Tom": 1}
    assert brain.questions == ["what is the weather today"]  # (a name and nothing else needs no brain)

    room.says(TOM, "do you remember who I am", then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 1  # not again
    assert "Tom" in brain.asked[-1]


async def test_a_bare_name_goes_to_the_brain_which_was_told_about_the_question() -> None:
    room = Room()
    brain = Scripted(["It is sunny."], [("remember_person", '{"name": "Tom", "role": "the neighbour"}'), "Hi Tom!"])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "Tom from next door", then=1.0)
    await _conversation(svc, room, TOM)
    assert "you have just asked the person talking for their name" in brain.asked[1]
    assert _on_the_list(svc) == {"Tom": 1}
    assert svc.ctx.voices.store.people.people()[0]["role"] == "the neighbour"


async def test_a_name_written_down_wrong_is_corrected() -> None:
    room = Room()
    brain = Scripted(["It is sunny."], [("remember_person", '{"name": "Tomas"}'), "Oh, Tomas!"])
    svc, _tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "I'm Tom", then=1.5)
    room.says(TOM, "no it is Tomas with an s", then=1.0)
    await _conversation(svc, room, TOM)
    assert "you have only just met Tom" in brain.asked[1]
    assert _on_the_list(svc) == {"Tomas": 1}


async def test_whoever_would_rather_not_say_isnt_remembered_nor_asked_again() -> None:
    room, brain = Room(), Scripted(["It is sunny."], ["Rain."])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "no thanks", then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 1 and FINE in " ".join(tts.said) and _on_the_list(svc) == {}
    room.says(TOM, "and what about the day after", then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 1


async def test_somebody_known_isnt_asked_and_somebody_on_the_list_without_a_voice_gets_one() -> None:
    room, brain = Room(), Scripted(["It is sunny."], ["It is noon."])
    svc, tts = room.robot(brain, ask_names=True)
    room.knows(svc, SAM, "Sam", "dad")
    svc.ctx.voices.store.people.add_person("Kim", "mum")
    await svc.start()
    room.says(SAM, "what is the weather today", then=1.0)
    await _conversation(svc, room, SAM)
    assert _asked(tts) == 0
    room.says(KIM, "what time is it please then tell me", then=1.5)
    room.says(KIM, "my name is Kim", then=1.0)
    await _conversation(svc, room, KIM)
    assert _asked(tts) == 1 and KNOWN.format(name="Kim").split("! ")[0] in " ".join(tts.said)
    assert _on_the_list(svc)["Kim"] == 1 and len(_on_the_list(svc)) == 2  # (nobody was put on the list twice)


async def test_somebody_who_says_their_name_unasked_is_remembered_without_a_question() -> None:
    room, brain = Room(), Scripted(["Hi Tom! It is sunny."])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "hi I'm Tom", then=1.0)
    room.steps.clear()
    room.says(TOM, "I'm Tom", seconds=2.5, then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 0
    assert _on_the_list(svc) == {"Tom": 1}


@pytest.mark.parametrize("off", [{"voices": False}, {"ask_names": False}])
async def test_nobody_is_asked_when_it_is_switched_off(off: dict[str, bool]) -> None:
    room, brain = Room(), Scripted(["It is sunny."])
    svc, tts = room.robot(brain, **{"ask_names": True, **off})
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 0 and brain.questions


async def test_it_doesnt_ask_on_top_of_a_question_of_its_own() -> None:
    room, brain = Room(), Scripted(["Sunny. Are you going out?"], ["Take a hat."])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "yes we are going to the park", then=1.0)
    await _conversation(svc, room, TOM)
    said = " ".join(tts.said)
    assert _asked(tts) == 1 and said.index("Take a hat.") < said.index("What's your name?")


async def test_the_voice_that_is_saved_is_theirs_alone() -> None:
    """Somebody else talks in between: neither their words nor their voice get in."""
    room, brain = Room(), Scripted(["It is sunny."])
    svc, _tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(KIM, "did you feed the cat this morning or not", then=0.5)
    room.says(TOM, "I'm Tom", then=1.0)
    await _conversation(svc, room, TOM)
    tom = svc.ctx.voices.store.known()[0]
    assert tom.name == "Tom" and tom.centre[TOM] > 0.99 and abs(tom.centre[KIM]) < 0.01


# ------------------------------------------------------------ what they say
def _meeting(people: list[dict[str, Any]] | None = None) -> Meeting:
    return Meeting(Strangers(lambda: 0.0), people=lambda: people or [])


@pytest.mark.parametrize(("text", "name"), [
    ("I'm Sam.", "Sam"), ("My name is Sam", "Sam"), ("Hi, I’m Sam Miller!", "Sam Miller"), ("It's Zoë", "Zoë"),
    ("You can call me Mia, please.", "Mia"), ("Oh, sorry, my name's O'Neil", "O'Neil"), ("Everyone calls me Jo", "Jo"),
    ("I'm Sam, nice to meet you too", "Sam"), ("The name is Abdul Rahman", "Abdul Rahman"),
    ("Sam", ""), ("I'm tired", ""), ("I'm Fine", ""), ("It's Monday", ""), ("I'm LittleBot", ""), ("Why do you ask?", ""),
    ("I'm Sam and that's my brother Leo over there", ""), ("I'm Sam's dad", ""), ("", ""),
])
def test_a_name_and_nothing_else_is_understood(text: str, name: str) -> None:
    assert _meeting().name_in(text) == name


@pytest.mark.parametrize(("text", "no"), [
    ("No.", True), ("No, thanks", True), ("Nope!", True), ("I'd rather not say", True), ("Maybe later", True),
    ("Please don't", True), ("Don't remember my voice", True), ("That's private.", True), ("Never mind", True),
    ("Noah", False), ("No, it's Sam", False), ("Not telling you, guess!", False), ("Tom", False), ("", False),
])
def test_saying_no(text: str, no: bool) -> None:
    assert _meeting().declines(text) is no


def test_when_it_asks() -> None:
    m, voice = _meeting(), Sketch(np.eye(8)[0], 3.0)
    new = Heard("nobody", new=0.95)
    assert m.question(new, voice).endswith("What's your name?")
    assert not m.question(Heard("nobody", new=0.6), voice)  # it may well be somebody it knows
    assert not m.question(new, Sketch(np.eye(8)[0], 0.9))  # not enough of the voice yet
    assert not m.question(None, voice)
    m.was_asked(voice)
    assert m.waiting and not m.question(new, voice)  # once in a conversation
    m.begin()  # another conversation, soon after: they didn't answer the last time
    assert not m.question(new, voice)
    assert m.question(new, Sketch(np.eye(8)[1], 3.0))  # (somebody else may be asked)


def test_strangers_are_asked_again_another_day_but_not_who_said_no() -> None:
    now = [0.0]
    s = Strangers(lambda: now[0])
    a, b = Sketch(np.eye(8)[0], 3.0), Sketch(np.eye(8)[1], 3.0)
    s.add(a)
    s.add(b, float("inf"))
    assert s.asked(a) and s.asked(b) and not s.asked(Sketch(np.eye(8)[2], 3.0)) and not s.asked(Sketch())
    now[0] = 2 * 3600.0
    assert not s.asked(a) and s.asked(b)


def test_what_it_says_to_a_name() -> None:
    m = _meeting()
    m.was_asked(Sketch(np.eye(8)[0], 3.0))
    tom = {"id": 1, "name": "Tom", "role": ""}
    assert m.met("Tom", {"ok": False, "reason": "same_name", "person": tom}) == TAKEN.format(name="Tom")
    assert m.waiting  # for another name
    assert m.met("Tom", {"ok": False, "reason": "same_name", "person": tom}) == JUST_NICE.format(name="Tom")  # enough
    assert not m.waiting
    assert _meeting().met("x", {"ok": False, "reason": "name"}) == AGAIN
    assert _meeting().met("Tom", {"ok": False, "reason": "full"}) == FULL.format(name="Tom")
    assert _meeting().met("Mia", {"ok": False, "reason": "child"}) == JUST_NICE.format(name="Mia")
    m = _meeting()
    assert m.met("Tom", {"ok": True, "new": True, "person": tom}) in [n.format(name="Tom") for n in NICE]
    assert m.person == tom and "just met Tom" in m.note()
