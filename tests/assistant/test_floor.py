"""Who has the floor (littlebot/assistant/floor.py): the first voice of a round is answered, in a busy room too.

The tracker alone on synthetic voices (harmonics at a speaking pitch, as the barge-in tests make them), then whole
sessions whose fake microphone plays them: the one who asked is answered when THEY stop although others talk on,
other people's words while it answers are left out, and once the answer was said anyone may ask.
"""

from __future__ import annotations

import asyncio
from typing import Any

import numpy as np

from littlebot.assistant.floor import Floor, Voice, profile
from littlebot.assistant.speech import STTEvent
from littlebot.testing import FakeCallAudio

from test_session import Scripted, _service, _wait  # noqa: E402 (tests/assistant is on the path, as for test_lipsync)

RATE = 16000


def voiced(f0: float, secs: float, level: float, *, rate: int = RATE, seed: int = 1) -> np.ndarray:
    """A voiced, speech-like sound: harmonics of ``f0``, a little vibrato and syllables, at ``level`` RMS."""
    rng = np.random.default_rng(seed)
    n = int(secs * rate)
    t = np.arange(n) / rate
    f = f0 * (1 + 0.03 * np.sin(2 * np.pi * 1.3 * t))
    ph = 2 * np.pi * np.cumsum(f) / rate
    x = sum((0.6 ** k) * np.sin((k + 1) * ph) for k in range(6))
    x = x * (0.7 + 0.3 * np.sin(2 * np.pi * 4.0 * t) ** 2) + 0.02 * rng.standard_normal(n)
    return (x / np.sqrt(np.mean(x * x)) * level).astype(np.float32)


def feed(floor: Floor, x: np.ndarray, t0: float) -> float:
    """Feed ``x`` 20 ms at a time from time ``t0``; returns the time after it."""
    t = t0
    for i in range(0, len(x) - 320 + 1, 320):
        t += 0.02
        floor.feed(x[i:i + 320], t)
    return t


# --------------------------------------------------------------------------- the tracker alone
def test_the_first_voice_is_learned_and_told_from_others() -> None:
    floor = Floor()
    t = feed(floor, voiced(120, 0.3, 0.15), 0.0)
    floor.begin(t)  # speech-to-text said a turn started: its first syllables count too
    t = feed(floor, voiced(120, 1.0, 0.15), t)
    assert floor.held and 105 <= floor.holder.pitch <= 135 and not floor.holder.child_like
    floor.start_turn()
    t = feed(floor, voiced(120, 0.6, 0.15), t)  # them
    assert floor.turn_own > 20 and floor.turn_other == 0 and floor.turn_is_holders()
    floor.start_turn()
    t = feed(floor, voiced(230, 0.6, 0.15, seed=2), t)  # someone at another pitch
    assert floor.turn_other > 20 and not floor.turn_is_holders()
    floor.start_turn()
    feed(floor, voiced(120, 0.6, 0.02, seed=3), t)  # the same pitch, far across the room (-17 dB)
    assert not floor.turn_is_holders()


def test_a_child_is_learned_as_a_child() -> None:
    floor = Floor()
    floor.begin(0.0)
    feed(floor, voiced(320, 1.2, 0.1), 0.0)
    assert floor.held and floor.holder.child_like and floor.holder.band()[0] < 320 < floor.holder.band()[1]


def test_their_voice_stopping_is_seen_while_others_go_on() -> None:
    floor = Floor()
    floor.begin(0.0)
    both = voiced(120, 1.5, 0.15) + voiced(240, 1.5, 0.03, seed=4)  # them close by, someone else further off
    t = feed(floor, both, 0.0)
    assert floor.holder_quiet_s(t) < 0.1
    t = feed(floor, voiced(240, 1.0, 0.03, seed=5), t)  # they stopped, the other one talks on
    assert floor.others_talking(t) and floor.holder_quiet_s(t) >= 0.9


def test_a_short_turn_is_learned_from_what_there_was_and_the_floor_frees() -> None:
    floor = Floor()
    floor.begin(0.0)
    t = feed(floor, voiced(150, 0.4, 0.1), 0.0)
    assert not floor.held and floor.learning
    assert floor.finish_learning_now(t) and floor.held
    floor.release("test")
    assert not floor.held and not floor.learning
    t += 1.0  # (a second later: what was heard before is no part of the new turn)
    floor.begin(t)
    t = feed(floor, voiced(150, 0.1, 0.1), t)
    assert not floor.finish_learning_now(t)  # under 0.3 s: not enough to tell anyone by


def test_voiceprints_decide_when_there_are_some() -> None:
    floor = Floor()
    floor.take(Voice(0.1, 120.0), 0.0)
    a = np.zeros(8, dtype=np.float32)
    a[0] = 1.0
    b = np.zeros(8, dtype=np.float32)
    b[1] = 1.0
    assert floor.same_voice(a) is None  # nobody's voiceprint yet
    floor.set_voiceprint(a * 3)
    assert floor.same_voice(a) is True and floor.same_voice(b) is False
    assert floor.same_voice(0.7 * a + 0.7 * b) is True  # cos 0.71
    assert floor.same_voice(0.33 * a + 0.94 * b) is None  # cos ~0.33: can't tell


def test_the_wake_phrase_gives_its_voice() -> None:
    v = profile(voiced(110, 1.0, 0.1, rate=48000), 48000, source="wake")
    assert v is not None and v.source == "wake" and 95 <= v.pitch <= 125
    assert profile(np.zeros(16000, dtype=np.float32)) is None  # silence: nobody


# --------------------------------------------------------------------------- whole sessions
class Mic(FakeCallAudio):
    """The call audio with a microphone that plays what the test queues (48 kHz), in real time."""

    def __init__(self) -> None:
        super().__init__()
        self.queue: list[np.ndarray] = []

    def play(self, x: np.ndarray) -> None:
        pcm = np.clip(x * 32767, -32768, 32767).astype(np.int16)
        self.queue += [pcm[i:i + 960] for i in range(0, len(pcm) - 960 + 1, 960)]

    async def read_frame(self) -> Any:
        await asyncio.sleep(0.02)
        return self.queue.pop(0) if self.queue else np.zeros(960, dtype=np.int16)


def _session(brain: Any, **cfg: Any) -> tuple[Any, Any, Any, Mic]:
    from littlebot.assistant.agent import Brain
    from littlebot.assistant.service import AssistantService
    from littlebot.testing import FakeSTT, FakeTTS, make_test_context

    ctx = make_test_context(assistant={"pipeline": "cascade", "follow_up_seconds": 0.4, "first_words_seconds": 2.0,
                                       **cfg})
    ctx.privacy.set(cloud_enabled=True)
    stt, tts, mic = FakeSTT(), FakeTTS(), Mic()
    svc = AssistantService(ctx, audio_factory=lambda: mic, stt_factory=lambda: stt, tts_factory=lambda: tts,
                           brain=Brain(ctx, provider=brain))
    ctx.assistant = svc
    return svc, stt, tts, mic


def ev(stt: Any, kind: str, text: str = "") -> None:
    stt.stream.on_event(STTEvent(kind, text))


async def _played(mic: Mic) -> None:
    await _wait(lambda: not mic.queue, timeout=8.0)


async def test_in_a_busy_room_their_turn_ends_when_they_stop_although_others_talk_on() -> None:
    brain = Scripted(["It's sunny."])
    svc, stt, tts, mic = _session(brain, follow_up_seconds=0.5)
    await svc.start()
    await svc.start_session()
    await _wait(lambda: stt.stream is not None)
    mic.play(voiced(120, 0.2, 0.15, rate=48000))
    ev(stt, "start_of_turn")
    mic.play(voiced(120, 1.4, 0.15, rate=48000) + voiced(240, 1.4, 0.03, rate=48000, seed=4))
    ev(stt, "partial", "what's the weather like today")
    mic.play(voiced(240, 2.5, 0.03, rate=48000, seed=5))  # they stopped; the room talks on (no pause ever)
    await _wait(lambda: stt.stream.finished >= 1, timeout=6.0)  # the floor ended their turn (Flux: ForceEndTurn)
    session = svc._session
    assert session is not None and session.floor.held and session.floor.holder_quiet_s(svc.now()) >= 0.5  # (a whole sentence: 0.7 x 800 ms)
    ev(stt, "end_of_turn", "what's the weather like today")  # speech-to-text's words for the ended turn
    await _wait(lambda: "It's sunny." in tts.said, timeout=4.0)
    assert brain.questions == ["what's the weather like today"]
    await _wait(lambda: not svc.status()["active"], timeout=8.0)
    await svc.stop()


async def test_someone_else_talking_while_it_thinks_is_left_out_then_anyone_may_ask() -> None:
    brain = Scripted(["Paris."], ["Madrid."], delay=2.0)  # (thinking outlasts the other voice's 1 s)
    svc, stt, tts, mic = _session(brain, follow_up_seconds=3.0)
    await svc.start()
    await svc.start_session()
    await _wait(lambda: stt.stream is not None)
    mic.play(voiced(120, 0.2, 0.15, rate=48000))
    ev(stt, "start_of_turn")
    mic.play(voiced(120, 1.2, 0.15, rate=48000))
    await _played(mic)
    ev(stt, "end_of_turn", "what's the capital of France")
    await _wait(lambda: brain.questions == ["what's the capital of France"])
    # while it thinks, someone else says something (before the floor it was added to the question and asked again)
    ev(stt, "start_of_turn")
    mic.play(voiced(260, 1.0, 0.12, rate=48000, seed=6))
    await _played(mic)
    ev(stt, "end_of_turn", "did you see the game last night")
    await _wait(lambda: "Paris." in tts.said, timeout=4.0)
    assert brain.questions == ["what's the capital of France"]
    session = svc._session
    await _wait(lambda: not session.floor.held, timeout=4.0)  # its answer was said: the floor is free
    ev(stt, "start_of_turn")  # now the other voice may ask
    mic.play(voiced(260, 1.2, 0.12, rate=48000, seed=7))
    await _played(mic)
    ev(stt, "end_of_turn", "and what about Spain")
    await _wait(lambda: "Madrid." in tts.said, timeout=4.0)
    assert brain.questions[-1] == "and what about Spain"
    await svc.stop()


async def test_stop_from_a_voice_that_is_not_the_floor_holders_still_stops_it(caplog: Any) -> None:
    """ "Stop" and "wait" work for anyone. And their own "stop talking" said over its voice often reads as someone
    else's (echo cancelling takes level and pitch off it): it was left out with the rest and the answer was said."""
    import logging

    caplog.set_level(logging.INFO, logger="littlebot.assistant")
    brain = Scripted(["Paris."], delay=2.0)
    svc, stt, tts, mic = _session(brain, follow_up_seconds=3.0)
    await svc.start()
    await svc.start_session()
    await _wait(lambda: stt.stream is not None)
    mic.play(voiced(120, 0.2, 0.15, rate=48000))
    ev(stt, "start_of_turn")
    mic.play(voiced(120, 1.2, 0.15, rate=48000))
    await _played(mic)
    ev(stt, "end_of_turn", "what's the capital of France")
    await _wait(lambda: brain.questions == ["what's the capital of France"])
    session = svc._session
    ev(stt, "start_of_turn")
    mic.play(voiced(260, 0.8, 0.03, rate=48000, seed=6))  # quieter and at another pitch: "someone else"
    await _played(mic)
    assert not session.floor.turn_is_holders()
    ev(stt, "end_of_turn", "Stop talking.")
    await _wait(lambda: not svc.status()["active"], timeout=4.0)
    assert "Paris." not in tts.said and session.end_reason == "said stop"
    assert "2 words from someone else while it answers, telling it to stop: taken" in caplog.text
    assert "left out" not in caplog.text
    await svc.stop()


async def test_the_answer_waits_only_for_the_one_who_asked() -> None:
    session_box: list[Any] = []
    brain = Scripted(["Seven."])
    svc, stt, tts, mic = _session(brain, follow_up_seconds=0.5)
    await svc.start()
    await svc.start_session()
    await _wait(lambda: stt.stream is not None)
    session_box.append(svc._session)
    mic.play(voiced(120, 0.2, 0.15, rate=48000))
    ev(stt, "start_of_turn")
    mic.play(voiced(120, 1.2, 0.15, rate=48000))
    await _played(mic)
    ev(stt, "end_of_turn", "what is three plus four")
    # someone else starts talking (a new turn that never ends: the room) - the answer must not wait for them
    ev(stt, "start_of_turn")
    ev(stt, "partial", "blah blah over there")
    mic.play(voiced(240, 3.0, 0.05, rate=48000, seed=8))
    await _wait(lambda: "Seven." in tts.said, timeout=3.0)
    await svc.stop()


def test_without_first_speaker_there_is_no_floor() -> None:
    from littlebot.assistant.session import VoiceSession

    svc, _stt, _tts, _audio = _service(Scripted(), first_speaker=False)
    assert VoiceSession(svc).floor is None


def test_a_voice_too_quiet_to_be_talking_to_it_gives_no_pitch_band():
    """Its own listening sound came back at 425 Hz, level 0.022, and became "the voice that woke it": the owner at
    151 Hz couldn't talk over the answer (the robot, 2026-12-12)."""
    from littlebot.assistant.floor import Floor, Voice

    floor = Floor()
    floor.take(Voice(0.022, 425.0), 0.0)
    assert floor.held and floor.holder.band() is None and not floor.holder.child_like
    floor = Floor()
    floor.take(Voice(0.19, 140.0), 0.0)  # someone talking to it
    assert floor.holder.band() == (100.0, 196.0)
