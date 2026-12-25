"""Several people in the room, whole conversations: LittleBot listens to whoever started it (littlebot/assistant/one_to_one.py
and partner.py). ``talkers.Room`` says who talks."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from talkers import HearingSTT, Room, begin, until_over  # tests/assistant is on the path, as for test_lipsync
from test_session import Scripted, SlowTTS, _wait

from littlebot.assistant.speech import STTEvent

SAM, KIM, TV = 0, 1, 2


async def _talk(svc: Any, room: Room, who: int | None = SAM, company: float | None = None) -> None:
    """The conversation, begun by ``who``, until everything was said and answered. ``company``: people talked in the room
    before, for so much (0..1) of the time."""
    await svc.start()
    await begin(svc, room, who, company)
    await until_over(svc, room)


async def test_only_the_one_who_started_it_is_answered() -> None:
    room, brain = Room(), Scripted(["Sunny."], ["Rain."])
    svc, _tts = room.robot(brain)
    room.says(SAM, "what is the weather today", then=1.5)
    room.says(KIM, "did you feed the cat this morning", then=1.5)
    room.says(SAM, "and what about tomorrow", then=1.0)
    await _talk(svc, room)
    assert brain.questions == ["what is the weather today", "and what about tomorrow"]
    assert room.heard == brain.questions  # speech-to-text never got a word of the cat
    assert room.audio.followed[0] == (SAM, False) and room.audio.leave_out is False


async def test_the_ears_know_from_the_start_whether_somebody_else_may_talk() -> None:
    """Whoever talks right after "Hey LittleBot", even before a piece of the microphone was read, was taken for them."""
    first = {}
    for company in (0.0, 1.0):
        room = Room()
        svc, _tts = room.robot(Scripted(["Sunny."]))
        heard: list[int] = []
        follow = room.audio.follow
        room.audio.follow = lambda *a, room=room, heard=heard, follow=follow, **kw: (
            follow(*a, **kw), heard.append(len(room.audio.expected)))
        room.says(SAM, "what is the weather today", then=1.0)
        await _talk(svc, room, company=company)
        assert heard[0] == 1  # told with the voice itself
        first[company] = room.audio.expected[0]
    assert first[1.0] < first[0.0]


async def test_their_turn_ends_when_they_stop_though_somebody_talks_on() -> None:
    room, brain = Room(), Scripted(["Sunny."])
    svc, _tts = room.robot(brain)
    room.says(SAM, "what is the weather today")
    room.says(TV, "and now the news from around the world with all that happened since this morning", then=1.0)
    await _talk(svc, room)
    assert brain.questions == ["what is the weather today"]


async def test_they_are_understood_while_somebody_else_talks() -> None:
    """(The television was on before they said "Hey LittleBot".)"""
    room, brain = Room(), Scripted(["Sunny."])
    svc, _tts = room.robot(brain)
    room.says(TV, "and now the news from around the world")
    room.both((SAM, "what is the weather today"), (TV, "in the north it was cold all night long and windy"), then=1.0)
    await _talk(svc, room, company=1.0)
    assert len(brain.questions) == 1 and "what is the weather today" in brain.questions[0]
    assert "the news" not in brain.questions[0]


async def test_when_the_ears_dont_recognise_them_their_voiceprint_does() -> None:
    """... and the ears are told, so that they can talk over LittleBot's voice."""
    room, brain = Room(), Scripted(["Sunny."], ["Rain."])
    svc, _tts = room.robot(brain)
    room.says(SAM, "what is the weather today", then=1.5)
    room.says(SAM, "and what about tomorrow or the day after", ears="others", then=1.0)
    await _talk(svc, room)
    assert brain.questions == ["what is the weather today", "and what about tomorrow or the day after"]
    assert room.audio.told_ears and all(room.audio.told_ears)


@pytest.mark.parametrize("ears", ["them", "?"])
async def test_when_the_ears_take_somebody_else_for_them_a_voiceprint_tells(ears: str) -> None:
    """(Kim is on Who's who.)"""
    room, brain = Room(), Scripted(["Sunny."], ["Rain."])
    svc, _tts = room.robot(brain)
    room.knows(svc, KIM, "Kim")
    room.says(SAM, "what is the weather today", then=1.5)
    room.says(KIM, "did you feed the cat this morning or not", ears=ears, then=1.5)
    room.says(SAM, "and what about tomorrow or the day after", then=1.0)
    await _talk(svc, room)
    assert brain.questions == ["what is the weather today", "and what about tomorrow or the day after"]
    if ears == "them":
        assert room.audio.told_ears and not any(room.audio.told_ears)


async def test_without_voice_recognition_the_ears_tell() -> None:
    room, brain = Room(), Scripted(["Sunny."], ["Rain."])
    svc, _tts = room.robot(brain, voices=False)
    room.says(SAM, "what is the weather today", then=1.5)
    room.says(KIM, "did you feed the cat this morning", then=1.5)
    room.says(SAM, "and what about tomorrow", then=1.0)
    await _talk(svc, room)
    assert brain.questions == ["what is the weather today", "and what about tomorrow"]
    assert svc.ctx.voices._engine.first.calls == 0  # noqa: SLF001 - no voiceprint of anybody


async def test_when_nobody_can_tell_whose_words_those_were_the_brain_is_told_so() -> None:
    """In doubt they are heard: better a word too many than being deaf. (People were talking before "Hey LittleBot", the
    ears can't tell who this is, and there are no voiceprints.)"""
    room, brain = Room(), Scripted(["Sunny."], ["[silent]"], ["Rain."])
    svc, tts = room.robot(brain, voices=False)
    room.says(SAM, "what is the weather today", then=1.5)
    room.says(KIM, "did you feed the cat", ears="others?", then=1.5)
    room.says(SAM, "and what about tomorrow", then=1.0)
    await _talk(svc, room, company=1.0)
    assert brain.questions == ["what is the weather today", "did you feed the cat", "and what about tomorrow"]
    doubt = ["didn't quite sound like the one you are talking with" in asked for asked in brain.asked]
    assert doubt == [False, True, False]
    assert "silent" not in " ".join(tts.said)


@pytest.mark.parametrize(("ears", "speaking", "stopped", "counts"), [
    ("others?", True, False, False),  # the television, in a pause between two sentences
    ("others?", False, False, True),  # LittleBot is looking something up and says nothing: that may have been them
    ("others?", True, True, True),  # whoever it was, they stopped the voice
    ("them", True, False, True),  # clearly them
])
async def test_a_television_does_not_end_a_long_answer(ears: str, speaking: bool, stopped: bool, counts: bool) -> None:
    """In doubt they are heard, and a television talks in every pause of a long answer: many weren't said to their end."""
    room, brain = Room(), Scripted(["Once upon a time. ", "There was a dragon. ", "It was green."], ["What?"])
    svc, _tts = room.robot(brain, voices=False)
    svc._tts = SlowTTS()
    room.says(SAM, "tell me a story", then=1.0)
    await svc.start()
    await begin(svc, room, SAM, company=1.0)
    session = svc._session
    await _wait(lambda: session._voice is not None and bool(session._voice.heard))
    voice = session._voice
    room.audio.speaking, room.audio.interrupted = speaking, stopped
    room.says(TV, "and now the news from around the world", ears=ears, then=1.0)
    await _wait(lambda: len(room.heard) == 2)
    await asyncio.sleep(0.1)
    assert voice.more_to_say is not counts and (session._voice is voice) is not counts
    assert brain.questions == ["tell me a story", *["and now the news from around the world"] * counts]
    await svc.stop_session("test")


async def test_listening_to_anyone_is_a_setting() -> None:
    room, brain = Room(), Scripted(["Sunny."], ["Yes."])
    svc, _tts = room.robot(brain, listen_to="anyone", first_speaker=False)
    room.says(SAM, "what is the weather today", then=1.5)
    room.says(KIM, "did you feed the cat this morning", then=1.0)
    await _talk(svc, room)
    assert brain.questions == ["what is the weather today", "did you feed the cat this morning"]
    assert room.audio.followed == []


async def test_somebody_elses_hey_littlebot_makes_it_theirs() -> None:
    room, brain = Room(), Scripted(["Sunny."], ["A tiger."], ["Stripes."])
    svc, _tts = room.robot(brain)
    await svc.start()
    room.says(SAM, "what is the weather today", then=1.0)
    await begin(svc, room, SAM)
    await _wait(lambda: room.over and len(svc.history) == 1, timeout=10)
    room.audio.named(KIM)
    room.says(KIM, "what is a big cat with stripes", then=1.2)
    room.says(SAM, "no I was talking to it", then=1.2)
    room.says(KIM, "how do they get them", then=1.0)
    await until_over(svc, room)
    assert brain.questions == ["what is the weather today", "what is a big cat with stripes", "how do they get them"]
    assert "somebody else has most likely taken over the conversation" in brain.asked[1]
    assert "taken over" not in brain.asked[2]


async def test_somebody_elses_hey_littlebot_is_heard_though_the_ears_take_it_for_theirs() -> None:
    """... and go on listening to Sam: the voiceprint says that it is somebody else, and the ears are told so."""
    room, brain = Room(), Scripted(["Sunny."], ["A tiger."])
    svc, _tts = room.robot(brain)
    await svc.start()
    room.says(SAM, "what is the weather today", then=1.0)
    await begin(svc, room, SAM)
    await _wait(lambda: room.over and len(svc.history) == 1, timeout=10)
    room.audio.named(KIM, them=True, alike=2.5)
    room.says(KIM, "what is a big cat with stripes", then=1.2)
    room.says(SAM, "no I was talking to it", then=1.2)
    await until_over(svc, room)
    assert brain.questions == ["what is the weather today", "what is a big cat with stripes"]
    assert "most likely taken over the conversation" in brain.asked[1]
    assert room.audio.whom == KIM


@pytest.mark.parametrize(("alike", "theirs"), [(1.0, True), (-1.0, False)])
async def test_without_voice_recognition_the_ears_tell_whose_hey_littlebot_it_was(alike: float, theirs: bool) -> None:
    """(They follow whoever said it from now on: that they are heard is sure either way.)"""
    room, brain = Room(), Scripted(["Sunny."], ["Rain."])
    svc, _tts = room.robot(brain, voices=False)
    await svc.start()
    room.says(SAM, "what is the weather today", then=1.0)
    await begin(svc, room, SAM)
    await _wait(lambda: room.over and len(svc.history) == 1, timeout=10)
    room.audio.named(SAM, them=False, alike=alike)
    room.says(SAM, "and what about tomorrow", then=1.0)
    await until_over(svc, room)
    assert brain.questions == ["what is the weather today", "and what about tomorrow"]
    assert ("taken over the conversation" in brain.asked[1]) is not theirs


async def test_whoever_had_it_before_isnt_heard_any_more() -> None:
    """Whoever talks next is most likely who has just said the name, for the ears: the other one's words went through as
    theirs in the first second (19 of 40 times)."""
    room, brain = Room(), Scripted(["Sunny."], ["A tiger."], ["Stripes."])
    svc, _tts = room.robot(brain)
    await svc.start()
    room.says(SAM, "what is the weather today", then=1.0)
    await begin(svc, room, SAM)
    await _wait(lambda: room.over and len(svc.history) == 1, timeout=10)
    room.audio.named(KIM)
    room.says(SAM, "hey I was talking to it", ears="them", then=1.2)
    room.says(KIM, "what is a big cat with stripes", then=1.2)
    room.says(SAM, "and it was my turn to ask", ears="them", then=1.2)
    room.says(KIM, "how do they get them", then=1.0)
    await until_over(svc, room)
    assert brain.questions == ["what is the weather today", "what is a big cat with stripes", "how do they get them"]


async def test_their_own_hey_littlebot_changes_nothing() -> None:
    """... also when the ears take them for somebody else: the voiceprint says that it is them."""
    room, brain = Room(), Scripted(["Sunny."], ["Rain."])
    svc, _tts = room.robot(brain)
    await svc.start()
    room.says(SAM, "what is the weather today", then=1.0)
    await begin(svc, room, SAM)
    await _wait(lambda: room.over and len(svc.history) == 1, timeout=10)
    room.audio.whom = KIM
    room.audio.named(SAM)
    room.says(SAM, "and what about tomorrow", then=1.0)
    await until_over(svc, room)
    assert brain.questions == ["what is the weather today", "and what about tomorrow"]
    assert "taken over" not in brain.asked[1]


@pytest.mark.parametrize("voices", [True, False])
async def test_started_with_a_button_whoever_talks_first_has_it(voices: bool) -> None:
    room, brain = Room(), Scripted(["Sunny."], ["Rain."])
    svc, _tts = room.robot(brain, voices=voices)
    room.says(KIM, "what is the weather today", then=1.5)
    room.says(SAM, "did you feed the cat this morning", then=1.5)
    room.says(KIM, "and what about tomorrow", then=1.0)
    await _talk(svc, room, None)
    assert brain.questions == ["what is the weather today", "and what about tomorrow"]
    assert room.audio.followed[0] == (KIM, False)


@pytest.mark.parametrize("apart_s", [1.5, 0.3])
async def test_the_babys_babbling_doesnt_take_a_conversation_started_with_a_button(apart_s: float) -> None:
    """... neither in a turn of its own nor right before what Kim says."""
    room, brain = Room(), Scripted(*[["OK."]] * 4)
    svc, _tts = room.robot(brain)
    room.says(TV, "", seconds=1.4, then=apart_s)
    said = ["what is the weather like today", "and how will it be tomorrow", "can you hear me now", "tell me a joke"]
    for words in said:
        room.says(KIM, words, then=1.5)
    await _talk(svc, room, None)
    assert brain.questions == said
    if apart_s > 1:  # (else there is a moment of both in what is known of her voice)
        assert room.audio.whom == KIM


@pytest.mark.parametrize("voices", [True, False])
async def test_somebody_is_handed_the_conversation(voices: bool) -> None:
    room = Room()
    brain = Scripted([("talking_with", '{"name": "Kim", "next": true}'), "Hi Kim!"], ["Seven."], ["Twelve."])
    svc, _tts = room.robot(brain, voices=voices)
    room.says(SAM, "Kim wants to talk to you", then=1.5)
    room.says(KIM, "how many days has a week", then=1.5)
    room.says(SAM, "did you feed the cat this morning", then=1.5)
    room.says(KIM, "and how many months has a year", then=1.0)
    await _talk(svc, room)
    assert brain.questions == ["Kim wants to talk to you", "how many days has a week", "and how many months has a year"]


class _Eager(HearingSTT):
    """Speech-to-text that first says "they are probably done" (Deepgram, Cartesia)."""

    async def open(self, on_event: Any) -> Any:
        stream = await super().open(on_event)
        told = stream.on_event

        def early(event: STTEvent) -> None:
            if event.kind == "end_of_turn" and event.text:
                told(STTEvent("eager_end_of_turn", text=event.text))
                asyncio.get_running_loop().call_later(0.05, told, event)
            else:
                told(event)

        stream.on_event = early
        return stream


@pytest.mark.parametrize("eager", [True, False])
async def test_the_brain_is_told_once_that_somebody_else_has_it_now(eager: bool) -> None:
    room, brain = Room(), Scripted(*[["OK."]] * 4)
    if eager:
        room.stt = _Eager(room)
    svc, _tts = room.robot(brain)
    await svc.start()
    room.says(SAM, "what is the weather today", then=1.5)
    await begin(svc, room, SAM)
    await _wait(lambda: len(svc.history) == 1 and not svc._session._busy(), timeout=10)  # noqa: SLF001
    room.audio.named(KIM)
    said = ["tell me a joke please", "and another one if you can", "how tall is the Eiffel Tower"]
    for words in said:
        room.says(KIM, words, then=1.5)
    await until_over(svc, room)
    assert brain.questions == ["what is the weather today", *said]
    assert ["most likely taken over" in asked for asked in brain.asked] == [False, True, False, False]


async def test_a_voice_game_is_for_everybody(monkeypatch: Any) -> None:
    room, brain = Room(), Scripted(["Sunny."], ["Right."])
    svc, _tts = room.robot(brain)
    await svc.start()
    await begin(svc, room, SAM)
    session = svc._session  # noqa: SLF001
    playing = [True]
    monkeypatch.setattr(session, "_game_waiting", lambda: playing[0])
    await asyncio.sleep(0.3)
    room.says(KIM, "I think it is a strawberry", then=1.0)
    await _wait(lambda: room.over and len(svc.history) == 1, timeout=10)
    assert brain.questions == ["I think it is a strawberry"] and room.audio.whom is None
    playing[0] = False
    await _wait(lambda: room.audio.whom == SAM)  # only the one who started it again
    await svc.stop_session("test")


@pytest.mark.parametrize("ears", [True, False])
async def test_what_is_kept_back_when_a_game_begins_isnt_lost(ears: bool) -> None:
    """LittleBot is still finding out whose words those are, and from then on that doesn't matter any more. They were
    never handed over: an answer to the quiz, said quickly."""
    from littlebot.assistant.one_to_one import OneToOne
    from littlebot.testing import speaker_tone

    known = asyncio.Event()

    class SlowVoices:
        def saved(self) -> list[Any]:
            return []

        async def voiceprint(self, *_: Any) -> tuple[None, float]:
            await known.wait()
            return None, 0.0

    one = OneToOne(voices=SlowVoices, spawn=asyncio.ensure_future)
    one.begin(speaker_tone(SAM, 0.8), company=1.0)
    audio = Room().audio
    audio.follows = ears
    one.attach(audio)
    said = speaker_tone(KIM, 0.8)
    out = []
    for i in range(0, len(said), 320):
        if i == 320 * 25:
            assert sum(len(x) for x in out) < 320 * 3 and one.undecided_s > 0.4  # it isn't clear yet whether it is Sam
            one.everybody(True)
        block = said[i:i + 320]
        audio.piece = SimpleNamespace(room=(block * 32767).astype(np.int16), them=0.4, others=0.6, talking=True, sent=True,
                                      left_out=False) if ears else None
        x, talking = one.hear(block, True)
        out.append(x)
        assert talking or not len(x)
    assert np.allclose(np.concatenate(out), said, atol=1e-3)
    known.set()


async def test_somebody_else_talking_on_doesnt_keep_the_conversation_open() -> None:
    room, brain = Room(), Scripted(["Sunny."])
    svc, _tts = room.robot(brain, follow_up_seconds=0.6)
    room.says(SAM, "what is the weather today", then=1.0)
    await svc.start()
    await begin(svc, room, SAM)
    await _wait(lambda: len(svc.history) == 1, timeout=10)
    for _ in range(40):
        room.says(TV, "and now the news from around the world")
    await _wait(lambda: not svc.status()["active"], timeout=5)
    assert not room.over  # (they still talk)
    assert brain.questions == ["what is the weather today"]


async def test_what_was_said_in_one_breath_with_the_name_is_theirs() -> None:
    """"Hey LittleBot, what's the weather" with somebody else talking: the carried sound is theirs alone too."""
    import numpy as np
    from littlebot.assistant.one_to_one import OneToOne
    from littlebot.testing import speaker_tone

    room = Room()
    svc, _tts = room.robot(Scripted())
    tasks: list[Any] = []

    def spawn(coro: Any) -> Any:
        tasks.append(asyncio.ensure_future(coro))
        return tasks[-1]

    one = OneToOne(voices=lambda: svc.ctx.voices, spawn=spawn)
    phrase = speaker_tone(SAM, 0.8)
    one.begin(phrase)
    await asyncio.gather(*tasks)
    known = one.partner.voice.seconds
    said = np.concatenate([phrase, speaker_tone(SAM, 1.5)])
    assert len(await one.said_at_once(said, 16000)) == len(said)  # (this call audio has no ears of its own)
    await asyncio.gather(*tasks)
    assert one.partner.voice.seconds > known + 1.0  # ... and there is more of their voice to go by now
