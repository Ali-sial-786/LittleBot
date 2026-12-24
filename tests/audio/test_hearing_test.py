"""The hearing test (littlebot/audio/hearing_test.py) with the real ears in the pretend room (tests/audio/room.py)."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from littlebot.audio.errors import AudioDeviceError
from littlebot.audio.hearing_test import HearingTest, Result, Try, in_the_way, test_voice
from littlebot.testing import make_test_config
from tests.audio.room import EARS, Room, voices

VOICES = voices()
VOICE, WHO = test_voice()


class Sound:
    """The room, behind what the test uses of the sound process; time passes while the test sleeps."""

    def __init__(self, room: Room, error: str = "") -> None:
        self.room, self.error = room, error
        room._pos = len(room._voice)  # the voice comes from the test
        self.info = {"names": "Pretend mic / Pretend speaker"}
        self.settings: Any = None
        self.on_piece: Any = None
        self.on_event: Any = None
        self.volume = self.mic_gain = 1.0
        self.user: Any = None
        self.closed = 0

    def open(self, mic: Any, speaker: Any, user: Any = None) -> None:
        if self.error:
            raise AudioDeviceError(self.error)
        self.user = user
        engine = self.room.engine
        engine.settings, engine._on_piece, engine._on_event = self.settings, self.on_piece, self.on_event

    def close(self, user: Any = None) -> None:
        assert user is self.user
        self.closed += 1

    def __getattr__(self, name: str) -> Any:  # play, drop, carry_on, delay, drift
        return getattr(self.room.engine, name)


def run(room: Room, *, says: bool = True, level_db: float = -24.0, **kw: Any) -> tuple[Result, list[tuple[str, str]], Sound]:
    """The whole test; ``says``: the person does what they are told."""
    told: list[tuple[str, str]] = []
    sound = Sound(room)

    def say(step: str, text: str) -> None:
        told.append((step, text))
        if step == "talk" and says:
            room.say(VOICES["person"][:2 * EARS], room.t + 1.5, level_db)

    async def sleep(seconds: float) -> None:
        room.run(max(0.02, round(seconds * 50) / 50))

    test = HearingTest(sound, mic=None, speaker=None, voice=VOICE, who=WHO, say=say, now=lambda: room.t, sleep=sleep, **kw)
    return asyncio.run(test.run()), told, sound


def test_somebody_who_is_heard_gets_a_good_result():
    result, told, sound = run(Room(VOICES["reader"], echo_db=-26.0))
    verdict, found, tips = result.summary()
    assert verdict == "good" and not tips, (found, tips)
    assert [t.heard for t in result.tries] == [True] * 3 and all(0.2 < t.after_s < 1.2 for t in result.tries)
    assert -30 < result.voice_db < -22 and result.removed_db > 25 and result.mistakes == 0
    assert result.delay_ms is not None and 0 < result.delay_ms < 200
    assert any("heard you 3 times" in line for line in found)
    steps = [s for s, _ in told]
    assert steps == ["quiet", "alone", "talk", "heard", "talk", "heard", "talk", "heard", "done"]
    assert sound.closed == 1 and result.ok and result.as_dict()["numbers"]["tries"][0]["heard"] is True


def test_nobody_talks_over_it():
    result, told, _ = run(Room(VOICES["reader"]), says=False, tries=2)
    verdict, found, tips = result.summary()
    assert verdict == "poor" and [t.heard for t in result.tries] == [False, False]
    assert any("not once" in line for line in found) and tips
    assert [s for s, _ in told].count("missed") == 2


def test_a_silent_speaker_is_found_out():
    result, _, _ = run(Room(VOICES["reader"], echo_db=-75.0), tries=1)
    verdict, found, tips = result.summary()
    assert verdict == "poor" and "hardly reached" in found[0] and "volume up" in tips[0]


def test_devices_that_cannot_be_opened_are_told():
    room = Room(VOICES["reader"])
    sound = Sound(room, error="no microphone")
    result = asyncio.run(HearingTest(sound, mic=None, speaker=None, voice=VOICE).run())
    assert not result.ok and "no microphone" in result.error and result.summary()[0] == "failed"
    assert sound.closed == 0


def test_cancelled_it_gives_the_devices_back():
    room = Room(VOICES["reader"])
    sound = Sound(room)

    async def main() -> None:
        async def sleep(seconds: float) -> None:
            room.run(0.1)
            await asyncio.sleep(0)

        task = asyncio.create_task(HearingTest(sound, mic=None, speaker=None, voice=VOICE, now=lambda: room.t,
                                               sleep=sleep).run())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert sound.closed == 1


def test_stopped_while_the_devices_are_still_being_opened_it_gives_them_back_too():
    """Opening can take seconds the first time; it goes on in its thread, and nobody would close them afterwards."""
    sound = Sound(Room(VOICES["reader"]))
    opening, go, happened = threading.Event(), threading.Event(), []
    really_open, really_close, busy = sound.open, sound.close, threading.Lock()  # (as DuplexProcess: one at a time)

    def slowly(*a: Any) -> None:
        with busy:
            opening.set()
            go.wait(5)
            really_open(*a)
            happened.append("open")

    def close(user: Any = None) -> None:
        with busy:
            really_close(user)
            happened.append("closed")

    sound.open, sound.close = slowly, close  # type: ignore[method-assign]

    async def main() -> None:
        task = asyncio.create_task(HearingTest(sound, mic=None, speaker=None, voice=VOICE).run())
        await asyncio.to_thread(opening.wait, 5)
        task.cancel()
        asyncio.get_running_loop().call_later(0.1, go.set)
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert happened == ["open", "closed"]


@pytest.mark.parametrize(("result", "verdict", "words"), [
    (Result(voice_db=-20, left_db=-60, room_db=-60, tries=[Try(True, 0.4, -36)] * 3), "good", "16 dB quieter"),
    (Result(voice_db=-20, left_db=-35, room_db=-60, tries=[Try(True, 0.4, -20)] * 3), "fair", "only partly"),
    (Result(voice_db=-20, left_db=-60, room_db=-60, mistakes=3, tries=[Try(True, 0.4, -20)] * 3), "poor", "stopped 3 times"),
    (Result(voice_db=-20, left_db=-60, room_db=-35, tries=[Try(True, 0.4, -20)] * 3), "good", "loud"),
    (Result(voice_db=-20, left_db=-60, room_db=-60, tries=[Try(True, 0.4, -20), Try(False, turned_down=True)] * 2),
     "fair", "twice"),
])
def test_the_result_in_words(result: Result, verdict: str, words: str):
    got, found, _ = result.summary()
    assert got == verdict and words in " ".join(found), found


def test_usual_settings_are_not_in_the_way():
    assert in_the_way(make_test_config()) == [] and in_the_way(make_test_config(), between=True) == []


@pytest.mark.parametrize(("changed", "between", "command"), [
    ({"audio": {"ears": "off"}}, None, "set_config.py audio.ears auto"),
    ({"audio": {"ears": "calls"}}, None, "set_config.py audio.ears auto"),
    ({"chatgpt": {"live_barge_in": "off"}}, None, "set_config.py chatgpt.live_barge_in auto"),
    ({"chatgpt": {"live_stop_words": False}}, None, "set_config.py chatgpt.live_stop_words true"),
    ({"chatgpt": {"live_half_duplex": False}}, None, "set_config.py chatgpt.live_half_duplex true"),
    ({"chatgpt": {"live_barge_in_max_pitch_hz": 200}}, None, "set_config.py chatgpt.live_barge_in_max_pitch_hz 260"),
    ({"audio": {"echo_cancel": "off"}}, False, "set_config.py audio.echo_cancel auto"),
    ({"audio": {"speaker": {"device": "UACDemo"}}}, False, "set_config.py --unset audio.speaker.device"),
])
def test_settings_that_keep_it_from_hearing_are_named_with_the_way_back(changed, between, command):
    found = in_the_way(make_test_config(**changed), between)
    assert len(found) == 2 and command in found[0] and "restart littlebot" in found[1], found


def test_without_pipewire_it_says_what_to_run():
    found = in_the_way(make_test_config(), between=False)
    assert len(found) == 1 and "scripts/setup_echo_cancel.sh" in found[0]


def test_it_talks_with_its_own_recorded_voice_when_there_is_enough_of_it():
    clip = np.tile(VOICES["person"], 2)[:4 * EARS]
    store = SimpleNamespace(entries=lambda: {"a": {"text": "one"}, "b": {"text": "two"}},
                            get=lambda text: (clip, EARS, {}))
    voice, who = test_voice(store, seconds=12.0)
    assert who == "its own recorded voice" and len(voice) == 12 * 48000 and voice.dtype == np.float32
    voice, who = test_voice(SimpleNamespace(entries=lambda: {}, get=lambda text: None))
    assert who == "a person reading" and 0.05 < float(np.sqrt(np.mean(voice * voice))) < 0.15
