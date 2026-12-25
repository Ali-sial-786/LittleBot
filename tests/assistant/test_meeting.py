"""Meeting somebody new (littlebot/assistant/meeting.py): the answer first, then "what's your name?", and the next time
LittleBot knows them. ``talkers.Room`` says who talks."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
from made_up_voices import voiceprint  # tests/ is on the path
from talkers import Room, begin, until_over  # tests/assistant is on the path, as for test_lipsync
from test_session import Scripted

from littlebot.assistant import people
from littlebot.assistant.meeting import (
    AGAIN, AM_I, ANOTHER_TIME, ARE_YOU, BETTER, FINE, FULL, GOT_IT, JUST_NICE, KNOWN, MAY_I, NICE, QUESTIONS, RENAMED,
    SEVERAL, TAKEN, WHO_ELSE, Meeting, Strangers, wording,
)
from littlebot.games.voice.base import Reply
from littlebot.games.voice.skill import VoiceGames
from littlebot.skills.hub import SkillHub
from littlebot.voices.likeness import Sketch
from littlebot.voices.naming import claimed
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


async def test_a_question_goes_through_the_brain_word_for_word() -> None:
    """"Yes" to "is it you, or another Ali?" wouldn't mean anything: LittleBot understands the answers to its own words."""
    room = Room()
    question = ARE_YOU.format(name="Ali")
    brain = Scripted(["It is sunny."], [("remember_person", '{"name": "Ali"}'), question])
    svc, _tts = room.robot(brain, ask_names=True)
    room.knows(svc, SAM, "Ali", "dad")
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "Ali from next door", then=1.5)
    room.says(TOM, "yes", then=1.0)
    await _conversation(svc, room, TOM)
    assert brain.results == [f'ok. Say exactly this: "{question}"'] and len(brain.questions) == 2
    assert _on_the_list(svc) == {"Ali": 2}
    assert wording(FINE) == f'Say it like this, in your own words: "{FINE}"'


async def test_a_name_said_with_something_else_reaches_the_brain() -> None:
    """Names are taken out of what goes to the cloud ("I'm [name]"), but not when LittleBot has just asked for one."""
    room = Room()
    brain = Scripted(["It is sunny."], [("remember_person", '{"name": "Tom", "role": "the neighbour"}'), "Hi Tom!"], ["Rain."])
    svc, _tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "well I'm Tom from next door", then=1.5)
    room.says(TOM, "and what about the day after", then=1.0)
    await _conversation(svc, room, TOM)
    assert brain.questions[1] == "well I'm Tom from next door"
    (tom,) = svc.ctx.voices.store.people.people()
    assert (tom["name"], tom["role"], tom["met"]) == ("Tom", "the neighbour", True)


async def test_a_name_the_brain_forgot_to_keep_is_kept() -> None:
    room, brain = Room(), Scripted(["It is sunny."], ["Oh, how nice!"])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "well I'm Tom from next door", then=1.0)
    await _conversation(svc, room, TOM)
    said = " ".join(tts.said)
    assert _asked(tts) == 1 and _on_the_list(svc) == {"Tom": 1}
    assert said.index("Oh, how nice.") < said.rindex("Tom")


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


@pytest.mark.parametrize(("name", "answers", "kept"), [
    ("Tom", ["yes please"], {"Tom": 1}), ("Tom", ["okay sure"], {"Tom": 1}), ("Tom", ["it's Tim"], {"Tim": 1}),
    ("Elsa", ["no thanks"], {}), ("Elsa", ["no I'm Mia"], {"Mia": 1}),  # (a child who plays)
    ("Elsa", ["and is it warm outside", "yes"], {}),  # once is enough
])
async def test_somebody_who_says_their_name_unasked_is_asked_whether_to_remember_them(
        name: str, answers: list[str], kept: dict[str, int]) -> None:
    room, brain = Room(), Scripted(["Hello! It is sunny."], ["Warm."], ["Good."])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, f"I'm {name}", seconds=2.5, then=1.5)
    for words in answers:
        room.says(TOM, words, then=1.5)
    await _conversation(svc, room, TOM)
    said = " ".join(tts.said)
    assert _asked(tts) == 0 and said.count(MAY_I.format(name=name)) == 1
    assert said.index("It is sunny.") < said.index(MAY_I.format(name=name))
    assert _on_the_list(svc) == kept


async def test_a_child_it_has_met_is_talked_to_as_a_child_until_a_grown_up_says_otherwise(monkeypatch: Any) -> None:
    """(Whether somebody is a child, only their voice tells as long as nobody has looked at Who's who.)"""
    monkeypatch.setattr("littlebot.assistant.floor.TRUST_LEVEL", 0.02)  # (people in this room aren't loud)
    room, brain = Room(), Scripted(*[["OK."]] * 5)
    svc, _tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(KIM, "what is the weather today", then=1.5)  # (Kim's voice is a high one)
    room.says(KIM, "I'm Kim", then=1.0)
    await _conversation(svc, room, KIM)
    store = svc.ctx.voices.store.people
    kim = store.people()[0]
    assert kim["name"] == "Kim" and kim["met"] and not kim["child"]
    for grown_up in (False, True):
        if grown_up:
            store.update_person(kim["id"], met=False)
        room.says(KIM, "tell me something about the sea please", then=1.5)
        room.says(KIM, "and where does all the salt come from", then=1.0)
        await _conversation(svc, room, KIM)
        assert "the person talking is Kim" in brain.asked[-1]
        assert (people.CHILD_VOICE in brain.asked[-1]) is not grown_up


async def test_with_only_the_people_on_the_list_nobody_new_is_answered_asked_or_kept() -> None:
    room, brain = Room(), Scripted(["It is sunny."], ["Yes."])
    svc, tts = room.robot(brain, ask_names=True, listen_to="family")
    room.knows(svc, SAM, "Sam", "dad")
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "I'm Tom", then=1.0)
    await _conversation(svc, room, TOM)
    assert brain.questions == [] and tts.said == [] and _on_the_list(svc) == {"Sam": 1}
    room.says(SAM, "what is the weather today", then=1.0)
    await _conversation(svc, room, SAM)
    assert brain.questions == ["what is the weather today"] and _asked(tts) == 0


async def test_the_brain_may_ask_for_their_name_as_well() -> None:
    """(The rule that LittleBot never asks a child for personal details made "Let's play a game!" of it.)"""
    room, brain = Room(), Scripted(["It is sunny. And what's your name?"], ["What's your address?"])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "why would you like to know that", then=1.0)
    await _conversation(svc, room, TOM)
    said = " ".join(tts.said)
    assert "And what's your name?" in said and "address" not in said


async def test_the_log_has_no_names_in_it(caplog: Any) -> None:
    room, brain = Room(), Scripted(["It is sunny."], ["Hi!"], ["Yes."])
    svc, _tts = room.robot(brain, ask_names=True)
    room.knows(svc, SAM, "Samuel", "granddad")
    svc.ctx.voices.store.people.add_person("Kimberley", "aunt")
    await svc.start()
    with caplog.at_level("INFO", "littlebot"):
        room.says(TOM, "what is the weather today", then=1.5)
        room.says(TOM, "I'm Tomas", then=1.0)
        await _conversation(svc, room, TOM)
        for who, words in ((SAM, "what is a tiger"), (KIM, "Hello, I'm Kimberley. How are you"), (TOM, "tell me a joke")):
            room.says(who, words, then=1.0)
            await _conversation(svc, room, who)
    assert set(_on_the_list(svc)) == {"Samuel", "Kimberley", "Tomas"} and all(_on_the_list(svc).values())
    assert caplog.text.count("of Who's who") >= 2
    for name in ("Samuel", "granddad", "Kimberley", "aunt", "Tomas"):
        assert name not in caplog.text


async def test_somebody_elses_mum_isnt_the_mum_of_the_family() -> None:
    room = Room()
    brain = Scripted(["It is sunny."], ["Hello! And what's your own name?"])
    svc, _tts = room.robot(brain, ask_names=True)
    svc.ctx.voices.store.people.add_person("Kim", "mum")
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "I'm Leo's mum", then=1.5)
    room.says(TOM, "I'm Rosa", then=1.0)
    await _conversation(svc, room, TOM)
    assert "If they only say whose mum or friend they are" in brain.asked[1] and "Leo's mum" in brain.questions[1]
    assert _on_the_list(svc) == {"Kim": 0, "Rosa": 1}


async def test_nobody_is_asked_for_a_name_when_somebody_may_need_help() -> None:
    room, brain = Room(), Scripted(["Call for help right now."], ["Stay with her."])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "my grandma fell down the stairs and she is not breathing", then=1.5)
    room.says(TOM, "okay what do I do now then", then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 0 and tts.said == ["Call for help right now.", "Stay with her."]


async def test_a_move_in_a_game_is_no_name() -> None:
    room, brain = Room(), Scripted(["It is sunny."])
    svc, tts = room.robot(brain, ask_names=True)
    svc.ctx.voices.store.people.add_person("Paris", "aunt")
    games = VoiceGames(svc.ctx)
    games.ask_players = False
    moves, handle = [], games.handle_utterance

    async def handled(text: str) -> Any:  # the quiz asks for a name (it was pleased to meet Rudolph)
        moves.append(text)
        reply = await handle(text)
        return Reply("What is the name of the city with the Eiffel Tower?") if text == "let's play trivia" else reply

    games.handle_utterance = handled
    svc.ctx.skills = SkillHub(svc.ctx, [games])
    await svc.ctx.skills.start()
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "let's play trivia", then=1.5)
    room.says(TOM, "it's Paris", then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 1 and moves[1:] == ["let's play trivia", "it's Paris"] and games.active is not None
    assert _on_the_list(svc) == {"Paris": 0} and len(brain.questions) == 1


@pytest.mark.parametrize("riddle", ["What's the name of the toy cowboy in Toy Story?", "I wear a hat and a star. Who am I?"])
async def test_the_answer_to_a_riddle_is_no_name(riddle: str) -> None:
    room, brain = Room(), Scripted(["It is sunny."], [riddle], ["Yes, well done!"])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "ask me a riddle please", then=1.5)
    room.says(TOM, "it's Woody", then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 1 and brain.questions[1:] == ["ask me a riddle please", "it's Woody"] and _on_the_list(svc) == {}


async def test_no_to_something_else_doesnt_mean_id_rather_not_say() -> None:
    """LittleBot does what they said instead of a name by itself: from then on nothing waits for one any more."""
    room, brain = Room(), Scripted(["It is sunny."], ["All right."])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "volume 40", then=1.5)
    room.says(TOM, "no", then=1.0)
    await _conversation(svc, room, TOM)
    assert _asked(tts) == 1 and brain.questions == ["what is the weather today", "no"] and FINE not in " ".join(tts.said)


async def test_whoever_changes_their_mind_is_forgotten_again() -> None:
    room = Room()
    brain = Scripted(["It is sunny."], [("remember_person", '{"name": "", "declined": true}'), "All right."], ["Rain."])
    svc, tts = room.robot(brain, ask_names=True)
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "I'm Tom", then=1.5)
    room.says(TOM, "oh please do not remember me after all", then=1.5)
    room.says(TOM, "and what about the day after", then=1.0)
    await _conversation(svc, room, TOM)
    assert "if they don't want you to remember them after all" in brain.asked[1]
    assert _asked(tts) == 1 and _on_the_list(svc) == {} and not svc.ctx.voices.store.has_samples()
    assert "Tom" not in brain.asked[2]


async def test_somebody_it_has_known_for_longer_is_only_taken_off_the_list_by_a_grown_up() -> None:
    room = Room()
    brain = Scripted([("remember_person", '{"name": "", "declined": true}'), "Ask a grown-up."])
    svc, _tts = room.robot(brain, ask_names=True)
    room.knows(svc, SAM, "Sam", "dad")
    await svc.start()
    room.says(SAM, "please forget everything about me now thanks", then=1.0)
    await _conversation(svc, room, SAM)
    assert list(_on_the_list(svc)) == ["Sam"]
    assert "Only a grown-up can take them off it" in str(brain.results[-1])


async def test_somebody_on_the_list_who_says_who_they_are_gets_a_voice_and_is_told_so() -> None:
    room, brain = Room(), Scripted(["It is sunny."])
    svc, tts = room.robot(brain, ask_names=True)
    svc.ctx.voices.store.people.add_person("Kim", "mum")
    await svc.start()
    room.says(KIM, "I'm Kim", seconds=2.5, then=1.0)
    await _conversation(svc, room, KIM)
    assert _asked(tts) == 0 and tts.said[-2:] == ["Hi Kim.", "Now I know your voice too."]
    assert _on_the_list(svc) == {"Kim": 1}


async def test_im_dad_is_dad_and_nobody_new() -> None:
    room, brain = Room(), Scripted(["It is sunny."])
    svc, tts = room.robot(brain, ask_names=True)
    svc.ctx.voices.store.people.add_person("Ali", "dad")
    await svc.start()
    room.says(SAM, "what is the weather today", then=1.5)
    room.says(SAM, "it's her dad", then=1.0)
    await _conversation(svc, room, SAM)
    assert tts.said[-2:] == ["Hi Ali.", "Now I know your voice too."] and _on_the_list(svc) == {"Ali": 1}


async def test_this_is_kim_is_checked_before_a_voice_is_taken_for_kims() -> None:
    room, brain = Room(), Scripted(["Hello!"])
    svc, tts = room.robot(brain, ask_names=True)
    svc.ctx.voices.store.people.add_person("Kim", "mum")
    await svc.start()
    room.says(TOM, "this is Kim", seconds=2.5, then=1.5)
    room.says(TOM, "no", then=1.5)
    room.says(TOM, "I'm Tom", then=1.0)
    await _conversation(svc, room, TOM)
    said = " ".join(tts.said)
    assert AM_I.format(name="Kim") in said and WHO_ELSE in said and _on_the_list(svc) == {"Kim": 0, "Tom": 1}


@pytest.mark.parametrize(("answers", "kept"), [
    (["yes"], {"Ali": 2}),  # a cold, say
    (["no", "I'm Ali Khan"], {"Ali": 1, "Ali Khan": 1}),
    (["no I'm Ali Khan"], {"Ali": 1, "Ali Khan": 1}),
    (["no", "no thanks"], {"Ali": 1}),
])
async def test_a_known_name_with_another_voice(answers: list[str], kept: dict[str, int]) -> None:
    room, brain = Room(), Scripted(["It is sunny."])
    svc, tts = room.robot(brain, ask_names=True)
    room.knows(svc, SAM, "Ali", "dad")
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "I'm Ali", then=1.5)
    for words in answers:
        room.says(TOM, words, then=1.5)
    await _conversation(svc, room, TOM)
    assert ARE_YOU.format(name="Ali") in " ".join(tts.said) and _on_the_list(svc) == kept
    assert brain.questions == ["what is the weather today"]


@pytest.mark.parametrize(("answers", "kept"), [
    (["yes"], {"Ali": 2}),
    (["no", "never mind", "and what about the day after"], {"Ali": 1}),  # (it leaves it at that)
])
async def test_im_ali_in_another_voice_is_checked_at_once(answers: list[str], kept: dict[str, int]) -> None:
    room, brain = Room(), Scripted(["It is sunny."], ["Rain."])
    svc, tts = room.robot(brain, ask_names=True)
    room.knows(svc, SAM, "Ali", "dad")
    await svc.start()
    room.says(TOM, "I'm Ali", seconds=2.5, then=1.5)
    for words in answers:
        room.says(TOM, words, then=1.5)
    await _conversation(svc, room, TOM)
    said = " ".join(tts.said)
    assert _asked(tts) == 0 and said.count(ARE_YOU.format(name="Ali")) == 1 and _on_the_list(svc) == kept
    assert said.count(TAKEN) == len(answers) // 2
    assert brain.questions == ["I'm [name]", *answers[2:]]  # (nobody had asked: names stay out of the cloud)


async def test_whoever_was_taken_for_somebody_on_the_list_gets_an_entry_of_their_own() -> None:
    """"I'm Ollie" is written down as "I'm Ali", and Ali is on the list. Ali's entry stays as it was."""
    room = Room()
    brain = Scripted(["It is sunny."], [("remember_person", '{"name": "Ollie"}'), "Oh, Ollie!"], ["Bye."])
    svc, _tts = room.robot(brain, ask_names=True)
    svc.ctx.voices.store.people.add_person("Ali", "dad")
    await svc.start()
    room.says(TOM, "what is the weather today", then=1.5)
    room.says(TOM, "I'm Ali", then=1.5)
    room.says(TOM, "no my name is Ollie O L L I E", then=1.5)
    room.says(TOM, "thank you for the weather", then=1.0)
    await _conversation(svc, room, TOM)
    assert _on_the_list(svc) == {"Ali": 0, "Ollie": 1}
    assert "you have only just met Ali" in brain.asked[1] and "Ollie" in brain.asked[2]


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
    assert tom.name == "Tom" and np.dot(tom.centre, voiceprint(TOM)) > 0.999


# ------------------------------------------------------------ what they say
def _meeting() -> Meeting:
    return Meeting(Strangers(lambda: 0.0))


@pytest.mark.parametrize(("text", "name"), [
    ("I'm Sam.", "Sam"), ("My name is Sam", "Sam"), ("Hi, I’m Sam Miller!", "Sam Miller"), ("It's Zoë", "Zoë"),
    ("You can call me Mia, please.", "Mia"), ("Oh, sorry, my name's O'Neil", "O'Neil"), ("Everyone calls me Jo", "Jo"),
    ("I'm Sam, nice to meet you too", "Sam"), ("The name is Abdul Rahman", "Abdul Rahman"),
    ("Sam", ""), ("I'm tired", ""), ("I'm Fine", ""), ("It's Monday", ""), ("I'm LittleBot", ""), ("Why do you ask?", ""),
    ("I'm Sam and that's my brother Leo over there", ""), ("I'm Sam's dad", ""), ("", ""),
])
def test_a_name_and_nothing_else_is_understood(text: str, name: str) -> None:
    assert _meeting().name_in(text) == name


@pytest.mark.parametrize(("text", "name"), [
    ("I'm Tom from next door", "Tom"), ("Hi! My name is Tom and this is my friend Leo.", "Tom"),
    ("Why? Well, I'm called Zoë Miller by everybody", "Zoë Miller"), ("Guess! No, call me Jo please", "Jo"),
    ("This is Tom and I'm Leo", "Leo"), ("I'm tired and I want to go", ""), ("I'm Italian", ""), ("I'm Tom's dad", ""),
    ("It's Netflix, no?", ""), ("Tom", ""), ("", ""),
])
def test_a_name_among_other_words(text: str, name: str) -> None:
    assert _meeting().name_among(text) == name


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


def _asked_meeting() -> Meeting:
    m = _meeting()
    m.was_asked(Sketch(np.eye(8)[0], 3.0))
    return m


def test_what_it_says_to_a_name() -> None:
    tom = {"id": 1, "name": "Tom", "role": ""}
    m = _asked_meeting()
    assert m.met("Tom", {"ok": False, "reason": "same_name", "person": tom}) == ARE_YOU.format(name="Tom")
    assert m.waiting and "whether they are the Tom on your list" in m.note()
    assert m.not_them() == TAKEN and m.waiting  # for another name
    assert m.met("Tom", {"ok": False, "reason": "taken"}) == TAKEN and m.waiting
    assert m.met("Tom", {"ok": False, "reason": "taken"}) == ANOTHER_TIME.format(name="Tom")  # enough
    assert not m.waiting
    assert _meeting().met("Tom", {"ok": False, "reason": "several", "person": tom}) == SEVERAL.format(name="Tom")
    assert _meeting().met("x", {"ok": False, "reason": "name"}) == AGAIN
    assert _meeting().met("Tom", {"ok": False, "reason": "full"}) == FULL.format(name="Tom")
    assert _meeting().met("Mia", {"ok": False, "reason": "child"}) == JUST_NICE.format(name="Mia")
    m = _meeting()
    assert m.met("Tom", {"ok": True, "new": True, "person": tom}) in [n.format(name="Tom") for n in NICE]
    assert m.person == tom and "just met Tom" in m.note()
    assert _meeting().met("Tom", {"ok": True, "new": False, "first": True, "person": tom}) == KNOWN.format(name="Tom")
    assert _meeting().met("Tom", {"ok": True, "new": False, "first": False, "person": tom}) == BETTER.format(name="Tom")


FAMILY = [{"id": 1, "name": "Ali", "role": "dad"}, {"id": 2, "name": "Sara Khan", "role": "Amara's mum"}]
NEW_VOICE = Heard("nobody", new=0.95)


@pytest.mark.parametrize(("text", "what"), [
    ("Yes.", ("yes", "Tom")), ("Sure, go ahead!", ("yes", "Tom")), ("Okay", ("yes", "Tom")), ("Yes please, thank you", ("yes", "Tom")),
    ("That would be great", ("yes", "Tom")), ("Yes, you can.", ("yes", "Tom")), ("I'm Tom", ("yes", "Tom")),
    ("No.", ("no", "")), ("No, thanks.", ("no", "")), ("I'd rather not", ("no", "")), ("Please don't", ("no", "")),
    ("No, I'm Tim", ("name", "Tim")), ("It's Tim, actually", None), ("Will you tell anybody?", None),
    ("Okay, what about tomorrow", None),
])
def test_what_a_turn_says_to_shall_i_remember_your_voice(text: str, what: tuple[str, str] | None) -> None:
    m, voice = _meeting(), Sketch(np.eye(8)[0], 3.0)
    m.heard("Hi, I'm Tom!", claimed("Hi, I'm Tom!", FAMILY))
    assert not m.to_meet(NEW_VOICE, voice, FAMILY)  # (nobody has said yes to that yet)
    assert m.question(NEW_VOICE, voice) == MAY_I.format(name="Tom") and m.asks(MAY_I.format(name="Tom"))
    m.was_asked(voice)
    assert m.answer(text, FAMILY) == what and "whether you may remember their voice" in m.note()


def test_a_name_that_is_on_the_list_is_gone_into_at_once() -> None:
    m, voice = _meeting(), Sketch(np.eye(8)[0], 3.0)
    m.another_voice("Ali")
    assert m.to_meet(NEW_VOICE, voice, FAMILY) == "Ali" and not m.to_meet(Heard("ok", new=0.1), voice, FAMILY)
    m.strangers.add(voice)  # (they were asked in the last conversation)
    assert not m.to_meet(NEW_VOICE, voice, FAMILY)


@pytest.mark.parametrize(("said", "asks"), [
    ("So, what's your name?", True), ("And what should I call you?", True), ("Who am I talking with?", True),
    ("Shall I remember your voice, then?", True), ("Sorry, what was the name again?", True), ("May I ask who you are?", True),
    ("Could you tell me your first name?", True), ("What name shall I write down?", True), ("It is sunny.", False),
    ("What is the name.", False), ("Would you like a story?", False), ("Can you name a red fruit?", False),
    ("What's the name of Santa's reindeer with the red nose?", False), ("What are the names of the dwarfs?", False),
    ("I'm yellow and live under the sea. Who am I?", False), ("Which of the reindeer's names comes last?", False),
])
def test_its_own_words_ask_for_a_name(said: str, asks: bool) -> None:
    m = _asked_meeting()
    m.went_on(said)
    assert m.waiting is asks


def test_it_doesnt_ask_for_a_name_for_ever() -> None:
    m = _asked_meeting()
    assert [m.went_on("What's your name?") or m.waiting for _ in range(5)] == [True, True, True, False, False]


@pytest.mark.parametrize(("text", "what"), [
    ("I'm Tom.", ("name", "Tom")), ("It's her dad", ("name", "Ali")), ("I'm Amara's mum.", ("name", "Sara Khan")),
    ("No thanks", ("no", "")), ("No.", ("no", "")), ("I'm Tom. Why do you ask?", None), ("Tom", None), ("Yes", None),
])
def test_what_a_turn_says_to_whats_your_name(text: str, what: tuple[str, str] | None) -> None:
    assert _asked_meeting().answer(text, FAMILY) == what


@pytest.mark.parametrize(("text", "what"), [
    ("Yes.", ("yes", "Ali")), ("Yeah, that's me!", ("yes", "Ali")), ("Yes, I'm Ali", ("yes", "Ali")), ("It's me", ("yes", "Ali")),
    ("Yes of course", ("yes", "Ali")), ("I am", ("yes", "Ali")), ("Uh-huh.", ("yes", "Ali")), ("That's right, LittleBot", ("yes", "Ali")),
    ("No.", ("else", "")), ("No, I'm not", ("else", "")), ("Nope, somebody else", ("else", "")), ("No, I'm Ali", ("else", "")),
    ("No, a different one", ("else", "")), ("I'm not him", ("else", "")), ("I'm another Ali", ("else", "")),
    ("No, not that Ali.", ("else", "")), ("Sorry, I'm a different Ali", ("else", "")),
    ("No, I'm Ali Khan", ("name", "Ali Khan")), ("I'm Tom", ("name", "Tom")), ("I'd rather not say", ("no", "")),
    ("Why, do I sound funny?", None), ("Right now I want to know the weather", None), ("Not telling you", None),
])
def test_what_a_turn_says_to_are_you_the_ali_i_know(text: str, what: tuple[str, str] | None) -> None:
    m = _asked_meeting()
    m.met("Ali", {"ok": False, "reason": "same_name", "person": FAMILY[0]})
    assert m.answer(text, FAMILY) == what


class _Voices:
    """``voices.service``: remembers what it was asked to keep."""

    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []
        self.back: list[Any] = []

    def meet(self, name: str, _voiceprint: Any, _seconds: float, **how: Any) -> dict[str, Any]:
        self.asked.append({"name": name, **how})
        return {"ok": True, "new": False, "first": False, "person": FAMILY[0], "since": 0}

    def take_back(self, met: Any) -> None:
        self.back.append(met)


@pytest.mark.parametrize(("said", "them"), [("Sure, I fixed your wheel", 1), ("No, my brother told me about you", None)])
def test_the_same_name_from_the_brain_means_them_unless_they_began_with_no(said: str, them: int | None) -> None:
    m, voices = _asked_meeting(), _Voices()
    m.met("Ali", {"ok": False, "reason": "same_name", "person": FAMILY[0]})
    assert m.answer(said, FAMILY) is None  # (for the brain, which calls remember_person with the name alone)
    m.meet(voices, Sketch(np.eye(8)[0], 3.0), "Ali")
    assert voices.asked[0]["them"] == them and voices.asked[0]["not_them"] == (set() if them else {1})


def test_the_question_once_more_doesnt_forget_whom_it_was_about() -> None:
    m, voice = _asked_meeting(), Sketch(np.eye(8)[0], 3.0)
    m.met("Ali", {"ok": False, "reason": "same_name", "person": FAMILY[0]})
    m.waiting = False  # "why do you ask?"
    m.was_asked(voice)
    assert m.waiting and m.answer("Yes") == ("yes", "Ali")


def test_what_was_kept_goes_when_they_say_no_after_all() -> None:
    m, voices, voice = _asked_meeting(), _Voices(), Sketch(np.eye(8)[0], 3.0)
    m.meet(voices, voice, "Ali")
    assert m.person == FAMILY[0]
    assert m.said_no(voice, voices) == FINE and voices.back and m.person is None and not m.note()
    m.said_no(voice, voices)
    assert len(voices.back) == 1


def test_this_is_tom_may_be_said_by_somebody_else() -> None:
    m, voice = _meeting(), Sketch(np.eye(8)[0], 3.0)
    m.maybe = "Tom"
    assert m.question(Heard("nobody", new=0.95), voice) == AM_I.format(name="Tom")
    m.was_asked(voice)
    assert m.answer("Yes") == ("yes", "Tom") and m.answer("No, that's my brother") is None
    assert m.answer("No") == ("else", "") and m.not_them() == WHO_ELSE and m.waiting
    assert m.answer("No") == ("no", "")
