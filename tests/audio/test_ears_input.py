"""The microphone for the wake word through LittleBot's own ears (littlebot/audio/ears_input.py), with a pretend sound
process: when it is used, what it knows about the room, and what happens when it doesn't work. And its place in the
AudioService (``audio.ears``)."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import numpy as np
import pytest

from littlebot.audio import devices as dev
from littlebot.audio.devices import SoundDeviceInput, SoundDeviceOutput
from littlebot.audio.duplex import Piece
from littlebot.audio.ears_input import AGAIN_S, GRACE_S, EarsInput, turned_up
from littlebot.audio.errors import AudioDeviceError
from littlebot.audio.service import EARS_MEMORY, AudioService
from littlebot.audio.stt import MockSTT
from littlebot.audio.tts import MockTTS
from littlebot.testing import make_test_context


class Sound:
    """The sound process, as far as the microphone needs it."""

    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []
        self.error: Exception | None = None
        self.user: Any = None
        self.closed = self.quits = self.looks = 0
        self.strayed = False
        self.gains: list[float] = []
        self.info = {"mic": "ReSpeaker Lite", "speaker": "UACDemoV1.0"}
        self.listened: dict[str, Any] = {}

    def listen(self, mic: Any, speaker: Any, user: Any, **kw: Any) -> dict[str, Any]:
        self.asked.append({"mic": mic, "speaker": speaker, **kw})
        if self.error is not None:
            raise self.error
        self.user, self.piece, self.event = user, kw["on_piece"], kw["on_event"]
        return self.info

    def close(self, user: Any = None) -> None:
        assert user is not None
        self.closed += user is self.user
        self.listened = {"delay": 900, "drift": 1e-5, "names": "ReSpeaker Lite / UACDemoV1.0"}

    def quit(self) -> None:
        self.quits += 1

    def turn_up(self, mic_gain: float) -> None:
        self.gains.append(mic_gain)

    def astray(self, mic: Any, speaker: Any) -> bool:
        self.looks += 1
        return self.strayed

    def hear(self, n: int = 1, *, playing: bool = False, talking: bool = False, level: int = 3277,
             words: np.ndarray | None = None, at: float = 0.0) -> None:
        for _ in range(n):
            room = np.full(320, level, dtype=np.int16)
            self.piece(Piece(send=room, room=room, at=at, sent=False, voice_on=playing, talking=talking, level=0.1,
                             words=words))


class Time:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def sound() -> Sound:
    return Sound()


@pytest.fixture
def clock() -> Time:
    return Time()


@pytest.fixture
def mic(sound, clock, fake_sd):
    m = EarsInput(None, 16000, 1, sound=lambda: sound, speaker="UACDemo", now=clock)
    yield m
    m.close()


def test_what_the_ears_hear_is_what_is_read(mic, sound, clock):
    mic.open()
    assert mic.is_open and mic.own_ears and mic.device_name == "ReSpeaker Lite" and mic.info()["own_ears"]
    assert (sound.asked[0]["mic"], sound.asked[0]["speaker"]) == (None, "UACDemo")
    sound.hear(3)
    chunk = mic.read(0.1)
    assert chunk is not None and chunk.dtype == np.float32 and len(chunk) == 320
    assert chunk[0] == pytest.approx(0.1, abs=1e-3)
    mic.flush()
    assert mic.read(0.0) is None  # nothing yet, and nothing wrong
    mic.close()
    assert not mic.is_open and sound.closed == 1 and not mic.own_ears


def test_the_words_the_ears_know_come_with_the_sound_they_were_heard_in(mic, sound):
    mic.open()
    sound.hear(2)
    words = np.array([0.9, 0.0, 0.0, 0.0], dtype=np.float32)
    sound.hear(words=words)
    sound.hear()
    seen = []
    for _ in range(5):
        mic.read(0.0)
        seen.append(mic.words)
    assert [w is words for w in seen] == [False, False, True, False, False] and seen[0] is None and seen[-1] is None


def test_every_piece_says_when_it_was_heard_and_whether_somebody_talked(mic, sound):
    mic.open()
    assert mic.heard_until is None and mic.talking is None
    sound.hear(at=50.01, talking=True)  # (the middle of its 20 ms)
    sound.hear(at=50.03)
    mic.read(0.0)
    assert mic.heard_until == pytest.approx(50.02) and mic.talking is True
    mic.read(0.0)
    assert mic.heard_until == pytest.approx(50.04) and mic.talking is False
    assert mic.read(0.0) is None and mic.heard_until is None and mic.talking is None


def test_the_microphone_level_is_set_before_the_ears_listen_and_not_again_behind_them(sound, clock, fake_sd):
    level = {"now": 2.0}
    mic = EarsInput(None, 16000, 1, sound=lambda: sound, now=clock, gain=lambda: level["now"])
    mic.open()
    assert sound.asked[0]["mic_gain"] == 2.0
    sound.hear(2)
    chunk = mic.read(0.0)
    assert turned_up(mic, chunk, 2.0) is chunk and sound.gains == []
    level["now"] = 3.0  # the slider on the dashboard
    mic.read(0.0)
    mic.read(0.0)
    assert sound.gains == [3.0]
    mic.close()
    plain = turned_up(mic, np.array([0.1, 0.6], dtype=np.float32), 2.0)  # the ordinary microphone, as ever
    assert plain == pytest.approx([0.2, 1.0])


def test_it_knows_who_is_playing_and_who_is_talking(mic, sound, clock):
    mic.open()
    sound.hear(50)
    assert not mic.playing and mic.talked(4.0) == 0.0
    sound.hear(20, playing=True)
    sound.hear(10, playing=True, talking=True)
    assert mic.playing and mic.talked(4.0) == pytest.approx(0.2) and mic.talked(0.1) == pytest.approx(0.1)
    sound.hear(15)
    assert mic.talked(0.24) == 0.0
    clock.now += 2.0
    assert not mic.playing


def test_it_knows_whether_there_was_a_pause_before(mic, sound):
    mic.open()
    sound.hear(10, talking=True)  # 0.2 s
    assert mic.pause(1.0, 0.1) == pytest.approx(0.8)  # nothing was heard before that
    sound.hear(50, talking=True)
    assert mic.pause(1.0, 0.1) == 0.0
    sound.hear(12)
    sound.hear(30, talking=True)
    assert mic.pause(1.0, 0.1) == pytest.approx(0.24) and mic.pause(1.0, 0.7) == pytest.approx(0.14)
    assert mic.pause(0.5, 0.1) == 0.0


def test_it_knows_whether_anybody_talked_before_that(mic, sound):
    """... for "Hey LittleBot": is there company in the room?"""
    mic.open()
    sound.hear(40, talking=True)
    assert mic.talked_before(0.0, 4.0) is None  # it has hardly listened yet
    sound.hear(60)
    assert mic.talked_before(0.0, 4.0) is None  # (nothing of that was read)
    while mic.read(0.0) is not None:
        pass
    assert mic.talked_before(0.0, 4.0) == pytest.approx(0.4)
    assert mic.talked_before(1.0, 1.0) == pytest.approx(0.8)
    assert mic.talked_before(1.2, 4.0) is None and mic.talked_before(5.0, 4.0) is None
    sound.hear(500, talking=True)  # 10 s
    while mic.read(0.0) is not None:
        pass
    assert mic.talked_before(1.0, 4.0) == 1.0 and mic.talked_before(10.0, 1.0) == 0.0


def test_what_is_played_counts_as_taken_out_only_when_the_ears_hear_it(mic, sound, clock):
    """A speaker the ears can't listen to (or none): LittleBot must not hear itself through the microphone."""
    assert not mic.through(clock.now)  # not listening at all
    mic.open()
    began = clock.now
    assert mic.through(began)  # it has only just begun
    clock.now += GRACE_S + 0.1
    assert not mic.through(began)  # it plays, and the ears don't notice
    sound.hear(playing=True)
    assert mic.through(began)


def test_what_was_measured_is_kept_for_the_next_time(sound, clock, fake_sd):
    kept: list[dict[str, Any]] = [{"delay": 700, "drift": 2e-6, "loud": 0.7, "names": "a / b"}]
    mic = EarsInput(None, 16000, 1, sound=lambda: sound, now=clock, memory=lambda: kept[-1], remember=kept.append)
    mic.open()
    asked = sound.asked[0]
    assert (asked["delay"], asked["drift"], asked["loud"], asked["names"]) == (700, 2e-6, 0.7, "a / b")
    mic.close()
    assert kept[-1] == {"delay": 900, "drift": 1e-5, "names": "ReSpeaker Lite / UACDemoV1.0"}


def test_without_the_ears_it_is_the_microphone_it_always_was(mic, sound, clock, fake_sd, caplog):
    sound.error = AudioDeviceError("what the speaker plays can't be listened to here (no PipeWire)")
    with caplog.at_level(logging.INFO):
        mic.open()
    assert mic.is_open and not mic.own_ears and not mic.playing and not mic.through(clock.now)
    assert "can't hear the wake word while it plays something (what the speaker plays" in caplog.text
    assert mic.read(1.0) is not None  # the USB microphone (fake PortAudio)
    mic.close()
    mic.open()
    assert len(sound.asked) == 1  # not tried again right away
    mic.close()
    clock.now += AGAIN_S[0]
    sound.error = None
    mic.open()
    assert mic.own_ears and len(sound.asked) == 2


def test_the_ears_are_tried_again_while_the_plain_microphone_is_in_use(mic, sound, clock, fake_sd):
    """The wake word keeps the microphone open for hours: one bad moment (PipeWire was just starting) must not leave
    LittleBot deaf to people while it plays until the next conversation."""
    sound.error = AudioDeviceError("PipeWire is still starting")
    mic.open()
    waited = []
    for _ in range(7):
        since = clock.now
        while not mic.better():
            clock.now += 1.0
        waited.append(clock.now - since)
        mic.close()
        mic.open()
        assert mic.is_open and not mic.own_ears
    assert waited == pytest.approx([30, 60, 120, 300, 600, 600, 600])
    sound.error = None
    clock.now += 600
    assert mic.better()
    mic.close()
    assert not mic.better()  # (closed there is nothing to say)
    mic.open()
    assert mic.own_ears and not mic.better() and len(sound.asked) == 9
    sound.error = AudioDeviceError("again")
    mic.close()
    mic.open()
    clock.now += 30
    assert mic.better()  # a new trouble begins with a short wait


def test_devices_that_were_unplugged_for_a_while(mic, sound, clock):
    """PipeWire has moved the ears to another microphone, and leaves them there when the right one is back."""
    mic.open()
    assert not mic.better() and sound.looks == 0
    clock.now += AGAIN_S[0]
    assert not mic.better() and not mic.better() and sound.looks == 1  # looks now and then
    sound.strayed = True
    clock.now += AGAIN_S[0]
    assert mic.better()
    mic.close()
    mic.open()
    assert mic.own_ears and len(sound.asked) == 2
    clock.now += AGAIN_S[0]
    assert not mic.better() and sound.looks == 2  # it didn't help: not every 30 s
    clock.now += AGAIN_S[1] - AGAIN_S[0]
    assert mic.better() and sound.looks == 3
    sound.strayed = False
    clock.now += AGAIN_S[2]
    assert not mic.better()
    clock.now += AGAIN_S[0]
    sound.strayed = True
    assert mic.better()  # all was well in between


def test_whoever_took_the_microphone_from_a_slow_one_keeps_it(mic, sound):
    """The first opening may take seconds. Push-to-talk waits two for the wake word, and then opens it itself: the
    wake word, done at last, must not close it under them."""
    opening, go = threading.Event(), threading.Event()
    listen = sound.listen

    def slowly(*a: Any, **kw: Any) -> dict[str, Any]:
        opening.set()
        go.wait(5)
        return listen(*a, **kw)

    sound.listen = slowly
    done: list[bool] = []

    def wake_word() -> None:
        mic.open()
        done.append(mic.is_open)
        time.sleep(0.1)
        mic.give_back()

    def push_to_talk() -> None:
        mic.open()
        done.append(mic.is_open)

    threads = [threading.Thread(target=wake_word), threading.Thread(target=push_to_talk)]
    threads[0].start()
    assert opening.wait(5)
    threads[1].start()
    time.sleep(0.05)
    go.set()
    for t in threads:
        t.join(5)
    assert done == [True, True] and mic.is_open and len(sound.asked) == 1
    mic.open()
    mic.give_back()  # this thread wanted it last
    assert not mic.is_open


def test_littlebots_own_sound_going_past_the_ears_means_the_plain_microphone(sound, clock, fake_sd):
    mic = EarsInput(None, 16000, 1, sound=lambda: sound, now=clock, usable=lambda: False)
    mic.open()
    assert mic.is_open and not mic.own_ears and sound.asked == []
    mic.close()


def test_a_conversation_takes_the_microphone(mic, sound, clock):
    mic.open()
    sound.hear(3)
    sound.event("taken", {})
    assert not mic.is_open and mic.status == dev.STATUS_OK
    mic.close()
    assert sound.closed == 0  # it isn't its to close any more


@pytest.mark.parametrize("what", ["gone", "deaf"])
def test_a_sound_process_that_fails_is_an_error_like_any_other(mic, sound, what):
    mic.open()
    sound.event(what, {})
    with pytest.raises(AudioDeviceError, match="the sound process ended"):
        mic.read(0.1)
    assert not mic.is_open
    mic.open()  # and it is opened again
    assert mic.own_ears


def test_a_microphone_that_goes_quiet_was_unplugged(mic, sound, clock):
    mic.open()
    sound.hear()
    assert mic.read(0.1) is not None
    clock.now += mic.stall_seconds + 0.1
    with pytest.raises(AudioDeviceError, match="unplugged"):
        mic.read(0.0)
    assert mic.status == dev.STATUS_DISCONNECTED and not mic.is_open


# ------------------------------------------------------------------ in the AudioService
EC = [dict(name="littlebot_ec_mic", max_input_channels=1, max_output_channels=0, default_samplerate=48000.0),
      dict(name="littlebot_ec_speaker", max_input_channels=0, max_output_channels=2, default_samplerate=48000.0)]


@pytest.fixture
async def service(fake_sd, monkeypatch, sound):
    monkeypatch.setattr(dev, "_ec_mode", "auto")
    made: list[AudioService] = []

    async def _make(**audio: Any) -> AudioService:
        for d in EC:  # scripts/setup_echo_cancel.sh was run
            i = len(fake_sd.devices)
            fake_sd.devices.append({"index": i, "hostapi": 0, **d})
            fake_sd.rates[i] = {44100, 48000}
        ctx = make_test_context(fakes=False, audio={
            "microphone": {"backend": "real"}, "speaker": {"backend": "sounddevice"}, **audio})
        svc = AudioService(ctx, tts=MockTTS(), stt=MockSTT())
        monkeypatch.setattr("littlebot.audio.duplex_process.DuplexProcess", lambda **kw: sound)
        await svc.start()
        made.append(svc)
        return svc

    yield _make
    for svc in made:
        await svc.stop()


async def test_the_wake_word_gets_the_ears_and_shares_their_process(service, sound):
    svc = await service()
    inp = svc.background_input()
    assert isinstance(inp, EarsInput)
    inp.open()
    assert inp.own_ears and svc.sound_process() is sound
    inp.close()
    assert svc.ctx.settings.get(EARS_MEMORY)["delay"] == 900
    await svc.stop()
    assert sound.quits == 1


async def test_only_in_conversations(service, sound):
    svc = await service(ears="calls")
    assert type(svc.background_input()) is SoundDeviceInput and svc.sound_process() is sound


async def test_switched_off(service):
    svc = await service(ears="off")
    assert type(svc.background_input()) is SoundDeviceInput and svc.sound_process() is None


async def test_the_speaker_opened_directly_is_not_heard_by_the_ears(service, sound):
    """audio.echo_cancel: off plays straight to the sound card, past PipeWire."""
    svc = await service(echo_cancel="off")
    inp = svc.background_input()
    inp.open()
    assert not inp.own_ears and sound.asked == []
    inp.close()


async def test_its_own_sound_mutes_the_microphone_only_without_the_ears(service, sound):
    svc = await service()
    assert isinstance(svc._out, SoundDeviceOutput)
    inp = svc.background_input()
    inp.open()
    svc._current, svc._item_at = object(), inp._now()  # something plays
    assert svc.making_sound and not svc.mic_muted()
    svc._item_at -= GRACE_S + 0.1  # it has been playing for a while, and the ears haven't heard any of it
    assert svc.mic_muted()
    sound.hear(playing=True)
    assert not svc.mic_muted()
    inp.close()
    assert svc.mic_muted()
    svc._current = None
