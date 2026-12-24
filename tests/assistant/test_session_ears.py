"""The assistant's conversation through LittleBot's own ears (audio.ears): which sound it uses, the hand-over from the
wake word without a hole, and what happens when the ears can't be used. Speech-to-text, the brain, the voice and the
sound process are pretended."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from littlebot.assistant import events as ev
from littlebot.assistant.agent import Brain
from littlebot.assistant.service import AssistantService
from littlebot.audio.carry import SpeechCarry
from littlebot.audio.wakeword import CATCH_UP_SECONDS, WakeWordService
from littlebot.chatgpt import live_audio
from littlebot.chatgpt.full_duplex import FullDuplexAudio
from littlebot.testing import FakeCallAudio, FakeSTT, FakeTTS, make_test_context
from tests.assistant.test_session import Scripted, _wait
from tests.audio.pretend_process import PretendProcess

pytestmark = pytest.mark.timeout(60)


class Room:
    """What can be heard in it is the time: every 20 ms (counted from the start) is a little louder than the last."""

    def __init__(self) -> None:
        self.first = int(time.monotonic() / 0.02)

    def __call__(self, when: float) -> float:
        return 0.1 + 0.001 * (round(when / 0.02) - self.first)

    @staticmethod
    def numbers(sound: np.ndarray) -> list[int]:
        """Which 20 ms these are."""
        return [round((float(np.mean(x)) - 0.1) / 0.001) for x in sound[:len(sound) // 320 * 320].reshape(-1, 320)]


class Hearing:
    """The wake word's microphone in ``room``, ``late`` seconds behind; ``knows``: it says when it heard what."""

    sample_rate = 16000
    is_open = True

    def __init__(self, room: Room, late: float, knows: bool) -> None:
        self.room, self.late, self.knows = room, late, knows
        self.own_ears = knows
        self.n = int((time.monotonic() - late) / 0.02)
        self.heard_until: float | None = None
        self.talking: bool | None = None

    def read(self, timeout: float) -> np.ndarray:
        start = self.n * 0.02
        time.sleep(max(0.0, start + 0.02 + self.late - time.monotonic()))
        self.n += 1
        if self.knows:
            self.heard_until, self.talking = start + 0.02, True
        return np.full(320, self.room(start), dtype=np.float32)


def _service(sound: Any, *, stt: FakeSTT | None = None, brain: Any = None, ears: str = "auto",
             **cfg: Any) -> tuple[AssistantService, FakeSTT, list[np.ndarray]]:
    """The service with its own way of making the sound, and what speech-to-text was sent."""
    ctx = make_test_context(assistant={"pipeline": "cascade", "follow_up_seconds": 5, "first_words_seconds": 5, **cfg},
                            audio={"ears": ears})
    ctx.privacy.set(cloud_enabled=True)
    ctx.audio.sound_process = lambda: sound
    stt, got = stt or FakeSTT(), []
    opened = stt.open

    async def open_and_keep(on_event: Any) -> Any:
        stream = await opened(on_event)

        async def feed(samples: Any) -> None:
            got.append(np.array(samples, dtype=np.float32))
            stream.fed += len(samples)

        stream.feed = feed
        return stream

    stt.open = open_and_keep  # type: ignore[method-assign]
    svc = AssistantService(ctx, stt_factory=lambda: stt, tts_factory=FakeTTS,
                           brain=Brain(ctx, provider=brain or Scripted()))
    ctx.assistant = svc
    return svc, stt, got


@pytest.mark.parametrize("ears_too", [True, False])
async def test_from_the_wake_word_to_the_conversation_no_word_is_lost_or_heard_twice(ears_too: bool):
    """The wake word's ears are ~0.2 s behind the room (they wait for what the speaker played), and the
    conversation's microphone hears from the moment it is open: between the two there was a hole."""
    room = Room()
    sound = PretendProcess(room, slow=0.12)
    svc, stt, got = _service(sound)
    wake = WakeWordService(svc.ctx, recognizer_factory=lambda _rate: SimpleNamespace())
    carry = SpeechCarry(16000, phrase="hey little bot")
    inp = Hearing(room, 0.2, True) if ears_too else Hearing(room, 0.03, False)
    listening = threading.Thread(target=wake._carry_on, args=(inp, 16000, carry), daemon=True)
    took: list[float] = []
    why: list[str] = []

    async def suspend(owner: str) -> None:
        asked = time.monotonic()
        wake._busy_reason, wake._audio_busy = "lent", True
        await asyncio.to_thread(listening.join, 3)
        took.append(time.monotonic() - asked)
        why.append(carry.why)

    svc.ctx.audio.suspend = suspend
    svc.ctx.audio.resume = lambda owner: None
    await svc.start()
    listening.start()
    await asyncio.sleep(0.25)
    assert (await svc.start_session(carry=carry))["ok"]
    await _wait(lambda: sum(map(len, got)) > 1.2 * 16000, timeout=6)
    await svc.stop_session("test")
    numbers = room.numbers(np.concatenate(got))
    steps = np.diff(numbers)
    assert steps.max() == 1, f"a hole: {numbers}"
    back = steps[steps < 1]
    assert len(back) <= 1 and (back >= (-2 if ears_too else -6)).all(), f"heard twice: {numbers}"
    assert took[0] < CATCH_UP_SECONDS and why[0].endswith("(the call's microphone was open already)")
    await svc.stop()


async def test_it_uses_the_ears_with_its_own_settings():
    sound = PretendProcess()
    svc, stt, got = _service(sound, interrupt="words", interrupt_voices="family")
    await svc.start()
    await svc.start_session()
    await _wait(lambda: got and svc.status().get("phase") == "listening")
    audio = svc._session.audio
    assert isinstance(audio, FullDuplexAudio) and audio.engine is sound and sound.opened == [(None, None)]
    s = sound.settings
    assert s.paced and s.burst and s.send_rate == 16000 and s.talk_over.through and s.can_stop and s.words_stop
    assert audio.family_only and svc.status()["barge_in"] and svc.status()["ears_failed"] is None
    assert len(got[0]) == 320  # as the ears have it: nothing is converted on the way to speech-to-text
    await svc.stop_session("test")
    svc.cfg.interrupt = "stop_word"
    assert svc._default_audio()._settings().can_stop is False
    svc.cfg.barge_in = False
    s = svc._default_audio()._settings()
    assert not s.can_stop and not s.words_stop
    await svc.stop()


async def test_switched_off_it_is_as_it_was_before_them():
    svc, _stt, _got = _service(PretendProcess(), ears="off", interrupt="stop_word", voice_peak_ratio=3.0)
    audio = svc._default_audio()
    assert type(audio) is live_audio.LiveAudio
    assert audio.stop_words_only and audio.voice_peak_ratio == 3.0 and audio.paced and audio.burst_preroll
    assert audio.setup_note.startswith("interrupt:stop_word")
    nowhere, _stt, _got = _service(None)  # no sound process on this system
    assert type(nowhere._default_audio()) is live_audio.LiveAudio


@pytest.mark.parametrize("called", [True, False])
async def test_ears_that_do_not_start_leave_a_conversation_without_them(monkeypatch, caplog, called: bool):
    before: list[Any] = []

    class Before(FakeCallAudio):
        def __init__(self, **kw: Any) -> None:
            super().__init__()
            before.append(self)

    monkeypatch.setattr(live_audio, "LiveAudio", Before)
    monkeypatch.setattr(live_audio, "OPEN_RETRY_STEP_S", 4.0)  # (busy devices are tried again: not in this test)
    sound = PretendProcess()
    sound.broken = 1000
    svc, stt, got = _service(sound)
    svc.ctx.audio.suspend = lambda owner: asyncio.sleep(0)
    svc.ctx.audio.resume = lambda owner: None
    carry = None
    if called:  # then it is opened beside the wake word first
        carry = SpeechCarry(16000, phrase="hey little bot")
        carry.seal("test")
    await svc.start()
    with caplog.at_level(logging.WARNING, logger="littlebot.chatgpt.live"):
        await svc.start_session(carry=carry)
        await _wait(lambda: got)
    assert svc._session.audio is before[-1] and before[-1].opened and before[-1].paced
    assert "assistant: LittleBot's own ears could not start" in caplog.text
    assert "Device unavailable" in svc.status()["ears_failed"]  # littlebot/core/health.py tells the parent
    await svc.stop_session("test")
    sound.broken = 0
    await svc.start_session(carry=carry)
    await _wait(lambda: svc._session is not None and isinstance(svc._session.audio, FullDuplexAudio) and sound.user)
    await _wait(lambda: svc.status()["ears_failed"] is None)
    await svc.stop()


async def test_whoever_repeats_its_words_is_no_echo_and_the_ears_learn_how_loud_they_are():
    """Heard through its own ears nothing of LittleBot's voice is left, so words it has just said come from a person."""
    brain = Scripted(["Would you like the story about the dragon, or the one about the moon?"], ["The dragon it is."])
    sound = PretendProcess()
    svc, stt, got = _service(sound, brain=brain)
    svc.brain.talked_today()
    await svc.start()
    await svc.start_session()
    await _wait(lambda: got)
    stt.say("can I have a story")
    await _wait(lambda: len(svc.history) == 1 and svc.status().get("phase") == "listening", timeout=6)
    assert sound.calls.count("understood") == 1
    stt.say("the one about the dragon")
    await _wait(lambda: len(brain.questions) == 2, timeout=6)
    assert brain.questions[1] == "the one about the dragon" and sound.calls.count("understood") == 2
    await svc.stop()


async def test_the_ears_say_who_talks_and_when(monkeypatch):
    """A quiet child counts as talking, and a noise as loud as a voice doesn't."""
    sound = PretendProcess()
    svc, stt, got = _service(sound)
    await svc.start()
    await svc.start_session()
    await _wait(lambda: got)
    session = svc._session
    assert session._voice_at is None and session._loud_at is None
    sound.person = 0.008  # under every level
    await _wait(lambda: session._voice_at is not None)
    assert session._loud_at is None
    sound.person = 0.2
    await _wait(lambda: session._loud_at is not None)
    carry = SpeechCarry(16000)
    carry.seal("test")
    carry.levels_wanted, session.carry = True, carry
    await _wait(lambda: carry.speech_seconds > 0.1)
    noise, session._voice_at, session._loud_at = sound.on_piece, None, None

    def nobody(piece: Any) -> None:
        piece.talking = False
        noise(piece)

    sound.on_piece = nobody
    await asyncio.sleep(0.1)
    session._voice_at = session._loud_at = None
    await _wait(lambda: carry.quiet_s > 0.1)
    assert session._voice_at is None and session._loud_at is None
    await svc.stop()


async def test_the_end_of_a_conversation_says_whether_anybody_was_there():
    svc, stt, got = _service(PretendProcess())
    ended: list[dict[str, Any]] = []
    svc.ctx.bus.subscribe(ev.SESSION, lambda e: ended.append(dict(e.data)))
    await svc.start()
    await svc.start_session()
    await _wait(lambda: svc.status().get("connect_ms") is not None)
    await svc.stop_session("test")
    await _wait(lambda: len(ended) == 2)
    assert ended[0]["active"] is True
    assert ended[1] == {"active": False, "reason": "test", "connected": True, "heard_user": False}
    await svc.stop()
