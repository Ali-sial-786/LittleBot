"""A call's sound with LittleBot's own ears (littlebot/chatgpt/full_duplex.py): both devices open all the time.

The real engine (littlebot/audio/duplex.py) with a fake PortAudio, driven 20 ms at a time on a fake clock, and
pretend ears that say what a test wants them to hear. How well the real ears hear is tested in tests/audio.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any

import numpy as np
import pytest

pytest.importorskip("av")

from littlebot.audio import devices as dev  # noqa: E402
from littlebot.audio.duplex import FRAME, RATE  # noqa: E402
from littlebot.audio.duplex_process import DuplexHere  # noqa: E402
from littlebot.audio.ears.front import Heard  # noqa: E402
from littlebot.audio.errors import AudioDeviceError  # noqa: E402
from littlebot.chatgpt.full_duplex import EarsMemory, FullDuplexAudio  # noqa: E402
from littlebot.chatgpt.live_audio import BargeInSettings  # noqa: E402

DEVICES = [
    {"index": 0, "name": "ReSpeaker Lite", "hostapi": 0, "max_input_channels": 2, "max_output_channels": 2,
     "default_samplerate": 16000.0},
    {"index": 1, "name": "UACDemoV1.0", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2,
     "default_samplerate": 48000.0},
]
TICK = FRAME / RATE


class FakeStream:
    latency = 0.08

    def __init__(self, **kw: Any) -> None:
        self.kw = kw
        self.started = self.closed = False

    def start(self) -> None:
        self.started = True

    def abort(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class FakeSD:
    def __init__(self) -> None:
        self.streams: list[FakeStream] = []
        self.busy = 0  # opening fails this many times

    def check_input_settings(self, **kw: Any) -> None:
        if kw["samplerate"] != 16000:
            raise ValueError("rate")

    def check_output_settings(self, **kw: Any) -> None:
        if kw["samplerate"] != 48000:
            raise ValueError("rate")

    def OutputStream(self, **kw: Any) -> FakeStream:  # noqa: N802
        if self.busy:
            self.busy -= 1
            raise AudioDeviceError("Device unavailable")
        self.streams.append(FakeStream(**kw))
        return self.streams[-1]

    def InputStream(self, **kw: Any) -> FakeStream:  # noqa: N802
        self.streams.append(FakeStream(**kw))
        return self.streams[-1]


class Clock:
    t = 100.0

    def __call__(self) -> float:
        return self.t


class PretendEars:
    """Hears what the test says: ``person`` = (likely, pitch in Hz) while somebody talks, else None."""

    def __init__(self) -> None:
        self.delay: int | None = None
        self.moved = 0
        self.person: tuple[float, float] | None = None
        self.loud = 0.05  # how loud they are at the microphone (RMS, about)
        self._phase = 0.0
        self._silent = 99.0

    def step(self, ref: np.ndarray, mic: np.ndarray) -> Heard:
        self.delay = 1000
        self._silent = 0.0 if float(np.abs(ref).max()) > 1e-4 else self._silent + 0.01
        if self.person is None:
            return Heard(audio=mic * 0.0, talk=0.02, level=0.0, echo=0.0, since_played=self._silent)
        likely, f0 = self.person
        ph = self._phase + 2 * np.pi * f0 * np.arange(1, len(mic) + 1) / 16000
        self._phase = float(ph[-1])
        audio = (self.loud * sum(np.sin(k * ph) / k for k in range(1, 6))).astype(np.float32)
        return Heard(audio=audio, talk=likely, level=self.loud, echo=0.0, since_played=self._silent)


class PretendStopWords:
    def __init__(self) -> None:
        self.hit: tuple[str, float] | None = None
        self.pushed = self.quiets = 0
        self.closed = False

    def push(self, frame: np.ndarray, at: float | None = None) -> None:
        assert frame.dtype == np.int16 and len(frame) == 320  # 20 ms at 16 kHz
        self.pushed += 1

    def quiet(self) -> None:
        self.quiets += 1

    def take(self) -> tuple[str, float] | None:
        hit, self.hit = self.hit, None
        return hit

    def close(self) -> None:
        self.closed = True


@dataclasses.dataclass
class Match:
    person_id: int
    name: str
    is_child: bool = False


VOICE = (0.2 * np.sin(2 * np.pi * 220 * np.arange(RATE * 2) / RATE)).astype(np.float32)


class Talk:
    """One conversation: what arrives from the network, what the speaker plays, what goes to ChatGPT."""

    def __init__(self, audio: FullDuplexAudio, clock: Clock, ears: PretendEars, sd: FakeSD) -> None:
        self.audio, self.clock, self.ears, self.sd = audio, clock, ears, sd
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.sent: list[np.ndarray] = []
        self.played: list[np.ndarray] = []
        self.at = 0

    def hooks(self, **kw: Any) -> None:
        self.audio.setup_barge_in(on_change=lambda what, info: self.events.append((what, info)), **kw)

    @property
    def what(self) -> list[str]:
        return [w for w, _ in self.events]

    async def tick(self, voice: bool = True, silence: bool = False) -> np.ndarray:
        a = self.audio
        if voice or silence:
            i = self.at % len(VOICE)
            a.play_pcm(VOICE[i:i + FRAME] if voice else np.zeros(FRAME, dtype=np.float32))
            self.at += FRAME
        out = np.zeros((FRAME, 1), dtype=np.float32)
        a.engine._play_cb(out, FRAME, None, None)
        self.played.append(out[:, 0].copy())
        a.engine._record_cb(np.zeros((320, 1), dtype=np.int16), 320, None, None)
        self.sent.append(await asyncio.wait_for(a.read_frame(), 1))
        for _ in range(3):
            await asyncio.sleep(0)
        self.clock.t += TICK
        return self.sent[-1]

    async def ticks(self, seconds: float, **kw: Any) -> None:
        for _ in range(round(seconds / TICK)):
            await self.tick(**kw)

    async def until_held(self, most: int = 60) -> float:
        for i in range(most):
            await self.tick()
            if self.audio.interrupted:
                return i * TICK
        raise AssertionError("nobody stopped it")


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setattr(dev, "query_devices", lambda: [dict(d) for d in DEVICES])
    monkeypatch.setattr(dev, "_ec_mode", "off")
    clock = Clock()

    def build(memory: EarsMemory | None = None, remember: Any = None, volume: Any = lambda: 0.5,
              prepare: Any = lambda audio: None, **barge: Any) -> Talk:
        ears, sd = PretendEars(), FakeSD()
        engine = DuplexHere(ears=ears, sd=sd, now=clock, threaded=False)
        audio = FullDuplexAudio(engine, memory=memory, remember=remember, mic="ReSpeaker", speaker="UACDemo",
                                volume=volume, now=clock, barge_in=BargeInSettings(**{"mode": "auto", **barge}))
        prepare(audio)
        audio.open(asyncio.get_running_loop())
        return Talk(audio, clock, ears, sd)

    return build


def loud(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))


async def test_only_littlebot_talking_sends_silence_and_the_room_is_heard_as_soon_as_it_is_quiet(make):
    t = make()
    t.hooks()
    await t.ticks(1.0)
    assert t.audio.speaking and not np.any(np.concatenate(t.sent[-25:]))  # its own voice never goes to ChatGPT
    assert loud(t.played[-1]) > 0.05
    await t.ticks(0.6, voice=False)
    t.ears.person = (0.95, 130.0)
    assert np.any(await t.tick(voice=False))  # nobody else is talking: they are heard at once
    assert not t.audio.interrupted and t.events == []
    t.audio.close()
    assert all(s.closed for s in t.sd.streams)


async def test_somebody_talking_turns_the_voice_down_at_once_and_then_stops_it(make, caplog):
    t = make()
    t.hooks()
    await t.ticks(1.0)
    full = loud(t.played[-1])
    t.ears.person = (0.95, 130.0)
    with caplog.at_level(logging.INFO, logger="littlebot.chatgpt.live"):
        await t.ticks(0.14)
        assert loud(t.played[-1]) < 0.3 * full and not t.audio.interrupted  # softer already, still talking
        held = 0.14 + await t.until_held()
    assert held < 0.4
    await t.ticks(0.1)
    assert loud(t.played[-1]) == 0.0 and not t.audio.speaking and t.audio.mouth == (0.0, "closed")
    assert t.what == ["interrupted"] and t.events[0][1]["pitch_hz"] == pytest.approx(130, abs=4)
    assert "interrupted after" in caplog.text
    # everything they said is on its way, from their first word on: a moment late, then caught up
    await t.ticks(0.9)
    assert sum(1 for f in t.sent[50:] if np.any(f)) * TICK > 0.9
    t.audio.close()


async def test_their_words_drop_the_rest_of_that_turn_and_the_next_one_plays(make):
    t = make()
    t.hooks()
    await t.ticks(1.0)
    t.ears.person = (0.95, 130.0)
    await t.until_held()
    assert t.audio.barge_in_heard("what about", False) is None
    assert t.what == ["interrupted", "heard"]
    await t.ticks(0.5)  # the old turn still arrives from the network: dropped
    assert not any(np.any(p) for p in t.played[-10:])
    t.ears.person = None
    t.audio.barge_in_heard("what about the moon", True)
    await t.ticks(0.5, voice=False, silence=True)
    assert t.audio.interrupted  # a pause, but nothing new yet
    await t.ticks(0.4)  # the next turn
    assert not t.audio.interrupted and loud(t.played[-1]) > 0.05 and t.audio.speaking
    t.audio.close()


async def test_a_false_alarm_lets_the_voice_go_on_from_the_pause_before(make, caplog):
    t = make(false_alarm_s=1.0)
    t.hooks()
    await t.ticks(1.0)
    t.ears.person = (0.95, 130.0)
    await t.until_held()
    t.ears.person = None
    with caplog.at_level(logging.INFO, logger="littlebot.chatgpt.live"):
        await t.ticks(1.3)
    assert t.what == ["interrupted", "carried_on"] and not t.audio.interrupted
    assert "false alarm (no words within" in caplog.text
    await t.ticks(0.3)
    assert loud(t.played[-1]) > 0.05 and t.audio.speaking and not np.any(t.sent[-1])
    assert t.audio.engine.voice.queued_s > 1.0  # what it said while it was stopped waited for it
    t.audio.close()


async def test_a_moment_of_noise_only_softens_the_voice(make):
    t = make()
    t.hooks()
    await t.ticks(1.0)
    t.ears.person = (0.95, 0.0)
    await t.ticks(0.06)
    t.ears.person = None
    await t.ticks(0.12)
    assert min(loud(p) for p in t.played[-6:]) < 0.04  # turned down ...
    await t.ticks(0.5)
    assert loud(t.played[-1]) > 0.06 and t.what == [] and t.audio.ducks == 1  # ... and back; nobody was told
    t.audio.close()


async def test_a_small_childs_babble_does_not_stop_it_but_a_stop_word_of_a_grown_up_does(make):
    t = make()
    words = PretendStopWords()
    t.hooks(stop_words=words)
    await t.ticks(1.0)
    assert words.pushed >= 40 and words.quiets <= 5
    t.ears.person = (0.95, 420.0)
    await t.ticks(2.0)
    assert t.what == [] and not t.audio.interrupted
    t.ears.person = None
    await t.ticks(0.6)
    t.ears.person = (0.95, 140.0)
    await t.ticks(0.12)  # a very short "stop"
    t.ears.person = None
    assert t.what == []
    await t.ticks(0.3)
    words.hit = ("stop", t.clock.t - 0.35)  # recognised a third of a second later
    await t.tick()
    assert t.what == ["interrupted", "stop_word"] and t.events[1][1] == {"said": "stop"}
    t.audio.close()
    assert words.closed


async def test_a_stop_word_nobody_said_is_littlebots_own(make, caplog):
    t = make()
    words = PretendStopWords()
    t.hooks(stop_words=words, voice_said=lambda: "Please stop at the red light.")
    await t.ticks(1.0)
    words.hit = ("stop", t.clock.t)
    with caplog.at_level(logging.INFO, logger="littlebot.chatgpt.live"):
        await t.tick()
    assert t.what == [] and "nobody was talking then" in caplog.text
    # the same word from a person who is clearly talking stops it, although the voice said it too
    t.ears.person = (0.97, 140.0)
    await t.ticks(0.2)
    words.hit = ("stop", t.clock.t)
    await t.ticks(0.04)
    assert "stop_word" in t.what
    t.audio.close()


async def test_a_childs_high_hang_on_carries_on(make):
    t = make()
    words = PretendStopWords()
    t.hooks(stop_words=words)
    await t.ticks(1.0)
    t.ears.person = (0.95, 420.0)
    await t.ticks(0.4)
    words.hit = ("hang on", t.clock.t)
    await t.ticks(0.1)
    assert "stop_word" not in t.what and not t.audio.interrupted
    t.audio.close()


async def test_voice_recognition_saying_child_or_someone_else_lets_it_carry_on(make):
    for match, partner in ((Match(3, "Ira", True), None), (Match(2, "Sara"), 1)):
        async def identify(samples: np.ndarray, rate: int, match: Match = match) -> Match:
            assert rate == 16000 and samples.dtype == np.float32 and 0.3 < len(samples) / rate < 1.3
            return match

        t = make(speech_s=0.3)
        t.hooks(identify=identify, talking_with=lambda partner=partner: partner)
        await t.ticks(1.0)
        t.ears.person = (0.95, 200.0)
        await t.ticks(0.8)
        assert t.what == ["interrupted", "carried_on"], match
        assert not t.audio.interrupted
        await t.ticks(1.0)
        assert t.what == ["interrupted", "carried_on"]  # and they don't stop it again in the same breath
        t.audio.close()


async def test_voice_recognition_trouble_never_matters(make):
    async def identify(samples: np.ndarray, rate: int) -> None:
        raise RuntimeError("no model")

    t = make()
    t.hooks(identify=identify)
    await t.ticks(1.0)
    t.ears.person = (0.95, 130.0)
    await t.ticks(0.8)
    assert t.what == ["interrupted"] and t.audio.interrupted
    t.audio.close()


async def test_talking_over_it_can_be_switched_off(make):
    t = make(mode="off")
    t.hooks()
    assert not t.audio.barge_in_on
    await t.ticks(1.0)
    t.ears.person = (0.95, 130.0)
    await t.ticks(1.0)
    assert t.what == [] and not t.audio.interrupted and not np.any(np.concatenate(t.sent[-25:]))
    t.audio.close()


async def test_mute_is_silence_at_once_and_a_new_call_is_heard_again(make):
    t = make()
    await t.ticks(1.0)
    t.audio.mute()
    await t.ticks(0.1)
    assert loud(t.played[-1]) == 0.0 and t.audio.mouth == (0.0, "closed")
    t.audio.close()
    t.audio.engine.open("ReSpeaker", "UACDemo")  # the engine is kept for the next call
    assert not t.audio.engine._muted
    t.audio.engine.close()


async def test_what_the_ears_learned_is_remembered_for_the_next_call(make):
    kept: list[EarsMemory] = []
    t = make(remember=kept.append)
    t.hooks()
    await t.ticks(1.0)
    t.ears.person = (0.95, 130.0)
    await t.until_held()
    t.audio.barge_in_heard("hello there", True)
    t.audio.close()
    assert len(kept) == 1 and kept[0].delay == 1000 and kept[0].devices == "ReSpeaker Lite / UACDemoV1.0"
    assert kept[0].usual_level == pytest.approx(0.05, rel=0.3)
    again = EarsMemory.from_dict(kept[0].as_dict())
    assert again == kept[0]
    assert EarsMemory.from_dict(None) == EarsMemory() and EarsMemory.from_dict({"delay": "x"}) == EarsMemory()


async def test_the_volume_is_followed_and_the_thinking_sound_never_covers_a_voice(make):
    now = {"volume": 0.5}
    t = make(volume=lambda: now["volume"])
    await t.ticks(0.6)
    before = loud(t.played[-1])
    now["volume"] = 0.25
    await t.ticks(0.4)
    assert loud(t.played[-1]) == pytest.approx(before / 2, rel=0.1)
    assert not t.audio.play_thinking()
    await t.ticks(1.0, voice=False)
    assert t.audio.play_thinking()
    await t.ticks(0.1, voice=False)
    assert loud(t.played[-1]) > 0.01
    t.audio.close()


async def test_a_busy_device_is_tried_again_and_a_stalled_one_is_noticed(make, monkeypatch):
    t = make()
    t.audio.close()
    t.sd.busy = 2
    t.audio.open(asyncio.get_running_loop())
    assert t.sd.busy == 0 and t.audio.stalled() is None
    await t.ticks(0.2)
    t.clock.t += 5.0
    assert t.audio.stalled() == "microphone"
    t.audio.reopen()
    assert t.audio.stalled() is None
    t.audio._event("gone", {})  # the sound process ended
    assert t.audio.stalled() == "speaker"
    t.audio.reopen()
    assert t.audio.stalled() is None
    t.audio.close()


async def test_ears_that_break_leave_a_conversation_one_at_a_time(make, caplog):
    t = make()
    t.hooks()

    def broken(ref: np.ndarray, mic: np.ndarray) -> Any:
        raise ValueError("broken")

    t.ears.step = broken  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING):
        await t.ticks(1.0)
    assert "ears stopped working" in caplog.text
    assert not np.any(np.concatenate(t.sent[-10:])) and t.audio.speaking  # its own voice isn't sent
    await t.ticks(1.0, voice=False)
    assert not t.audio.speaking and t.what == []
    t.audio.close()


async def test_the_voice_it_follows_is_kept_when_the_devices_are_opened_again(make, monkeypatch):
    t = make()
    t.hooks()
    a, got = t.audio, []
    monkeypatch.setattr(a.engine, "follow", lambda moment, voiceprint=None, *, more=False, likely=None: got.append(
        (None if moment is None else len(moment), voiceprint is not None, more)))
    moment, voiceprint = np.full(12000, 0.1, dtype=np.float32), np.ones(512, dtype=np.float32) / np.sqrt(512)
    assert a.follows and not a.following
    a.follow(moment)
    a.follow(moment, voiceprint, more=True)  # they said more, and there is a voiceprint now
    assert a.following and got == [(12000, False, False), (12000, True, True)]
    a.reopen()
    assert got[2:] == [(24000, True, False)]  # all that is known of them, from the start
    for _ in range(9):
        a.follow(moment, more=True)
    del got[:]
    a.reopen()
    assert got == [(6 * 16000, True, False)]  # (never more than six seconds are kept)
    a.follow(None)
    del got[:]
    a.reopen()
    assert not a.following and got == []
    a.close()


@pytest.mark.parametrize("fails", [0, 1])
async def test_what_is_learned_of_the_voice_while_the_devices_open_reaches_the_ears(make, fails: int):
    """The voiceprint of "Hey LittleBot" is often there before the devices are open. The ears kept it for the next
    conversation, which then followed somebody who may not even be in the room."""
    moment, voiceprint = np.full(12000, 0.1, dtype=np.float32), np.ones(512, dtype=np.float32) / np.sqrt(512)
    told: list[Any] = []

    def prepare(audio: FullDuplexAudio) -> None:
        opens, tries = audio.engine.open, iter(range(9))

        def slow(*a: Any) -> None:
            told.append("opening")
            if next(tries) < fails:
                raise AudioDeviceError("busy")
            audio.follow(moment, voiceprint, more=True)
            opens(*a)
            told.append("open")

        audio.engine.open = slow
        audio.engine.follow = lambda moment, voiceprint=None, *, more=False, likely=None: told.append(
            (len(moment), voiceprint is not None, more))
        audio.follow(moment)

    t = make(prepare=prepare)
    assert told == [*[(12000, False, False), "opening"] * (fails + 1), "open", (24000, True, False)]
    t.audio.follow(moment, more=True)
    assert told[-1] == (12000, False, True)
    t.audio.close()
    n = len(told)
    t.audio.follow(moment, more=True)  # a voiceprint that comes when it is over
    assert len(told) == n


async def test_somebody_who_says_its_name_is_the_one_it_follows_then(make, caplog):
    t = make()
    t.hooks()
    a = t.audio
    a.follow(np.full(12000, 0.1, dtype=np.float32), np.ones(512, dtype=np.float32) / np.sqrt(512))
    said = np.full(9600, 0.2, dtype=np.float32)
    with caplog.at_level(logging.INFO):
        a._event("named", {"samples": said, "them": False})  # noqa: SLF001 - (what the sound process says)
        await t.tick()
    assert t.what == ["named"] and t.events[0][1]["them"] is False and t.events[0][1]["samples"] is said
    assert "somebody else said LittleBot's name" in caplog.text
    got = []
    a.engine.follow = lambda moment, voiceprint=None, *, more=False, likely=None: got.append((moment, voiceprint, more))
    a.reopen()
    assert len(got) == 1 and np.allclose(got[0][0], said) and got[0][1] is None  # (not the other one's voiceprint)
    a.close()


async def test_their_own_hey_littlebot_is_another_moment_of_their_voice(make, monkeypatch):
    t = make()
    t.hooks()
    a, voiceprint, got = t.audio, np.ones(512, dtype=np.float32) / np.sqrt(512), []
    a.follow(np.full(12000, 0.1, dtype=np.float32), voiceprint)
    a._event("named", {"samples": np.full(9600, 0.2, dtype=np.float32), "them": True, "alike": 4.5})  # noqa: SLF001
    await t.tick()
    assert t.events[-1][0] == "named" and t.events[-1][1]["them"] is True and t.events[-1][1]["alike"] == 4.5
    monkeypatch.setattr(a.engine, "follow", lambda moment, voiceprint=None, *, more=False, likely=None: got.append(
        (moment, voiceprint, more)))
    a.reopen()
    (moment, kept, more), = got
    assert len(moment) == 12000 + 9600 and moment[0] == np.float32(0.1) and moment[-1] == np.float32(0.2)
    assert kept is voiceprint and not more
    a.close()


async def test_who_is_expected_to_talk_is_kept_when_the_devices_are_opened_again(make, monkeypatch):
    """... and is known from the first moment on: whoever begins to talk right then would be taken for them."""
    expected: list[tuple[str, float | None]] = []

    def prepare(audio: FullDuplexAudio) -> None:
        opens = audio.engine.open

        def opening(*a: Any) -> None:
            opens(*a)
            expected.append(("open", 0.0))

        audio.engine.open = opening
        audio.engine.expect = lambda likely: expected.append(("expect", likely))
        audio.engine.follow = lambda *_a, likely=None, **_kw: expected.append(("follow", likely))
        audio.follow(np.full(12000, 0.1, dtype=np.float32), likely=0.5)
        audio.expect(-1.5)
        assert expected == []  # (the ears aren't open: they would forget it)

    t = make(prepare=prepare)
    assert expected == [("follow", -1.5), ("open", 0.0), ("expect", -1.5)]
    t.audio.expect(2.0)
    t.audio.reopen()
    assert expected[3:] == [("expect", 2.0), ("follow", 2.0), ("open", 0.0), ("expect", 2.0)]
    t.audio.follow(np.full(12000, 0.2, dtype=np.float32), likely=1.0)  # somebody else has it now
    t.audio.reopen()
    assert expected[7:] == [("follow", 1.0), ("follow", 1.0), ("open", 0.0), ("expect", 1.0)]
    t.audio.close()


# ------------------------------------------------------------------ as the assistant uses it (littlebot/assistant)
def assistant(**switches: Any) -> Any:
    """What AssistantService sets before it is opened."""
    def prepare(audio: FullDuplexAudio) -> None:
        audio.paced = audio.burst_preroll = True
        for name, value in switches.items():
            setattr(audio, name, value)
    return prepare


async def test_what_they_said_over_the_voice_comes_in_one_go_as_the_ears_have_it(make):
    t = make(prepare=assistant())
    t.hooks()
    assert t.audio.frame_rate == 16000  # (speech-to-text wants that too: nothing is converted twice)
    await t.ticks(1.0)
    assert all(len(f) == 320 for f in t.sent) and t.audio.frame_talking is False
    t.ears.person = (0.95, 130.0)
    held = await t.until_held()
    burst = next(f for f in t.sent[50:] if np.any(f))
    assert held < len(burst) / 16000 < held + 0.4  # all of it, from their first word on, at once
    assert t.audio.frame_talking is True
    await t.ticks(0.1)
    assert all(len(f) == 320 and np.any(f) for f in t.sent[-4:])  # and then as they say it
    assert t.audio.input_behind_s() == 0.0
    t.audio.close()


async def test_with_words_only_the_voice_talks_on_softer_until_theirs_come(make, caplog):
    t = make(prepare=assistant(listen_through=True))
    t.hooks()
    await t.ticks(1.0)
    full = loud(t.played[-1])
    t.ears.person = (0.95, 130.0)
    with caplog.at_level(logging.INFO, logger="littlebot.chatgpt.live"):
        await t.until_held()
        await t.ticks(0.5)
    assert 0.0 < loud(t.played[-1]) < 0.3 * full and t.audio.speaking and t.what == []  # nothing has stopped
    assert np.any(t.sent[-1]) and "until their words come" in caplog.text  # speech-to-text hears them meanwhile
    t.audio.barge_in_heard("what about the moon", False)
    await t.ticks(0.1)
    assert t.what == ["interrupted", "heard"] and loud(t.played[-1]) == 0.0
    t.audio.close()


async def test_with_words_only_a_noise_costs_a_softer_moment(make):
    t = make(prepare=assistant(listen_through=True))
    t.hooks()
    await t.ticks(1.0)
    full = loud(t.played[-1])
    t.ears.person = (0.95, 130.0)
    await t.until_held()
    t.ears.person = None
    await t.ticks(4.0)
    assert t.what == ["carried_on"] and loud(t.played[-1]) == pytest.approx(full, rel=0.1)
    assert min(loud(p) for p in t.played[20:]) > 0.0  # it was never silent
    t.audio.close()


async def test_with_stop_word_only_a_stop_ends_it(make):
    t = make(prepare=assistant(stop_words_only=True))
    words = PretendStopWords()
    t.hooks(stop_words=words)
    await t.ticks(1.0)
    full = loud(t.played[-1])
    t.ears.person = (0.95, 130.0)
    await t.ticks(1.5)
    assert t.what == [] and loud(t.played[-1]) == pytest.approx(full, rel=0.1)  # talked over: it talks on
    words.hit = ("stop", t.clock.t)
    await t.ticks(0.1)
    assert t.what == ["interrupted", "stop_word"] and loud(t.played[-1]) == 0.0
    t.audio.close()


async def test_a_turn_speech_to_text_is_in_the_middle_of_is_waited_for(make):
    open_turn = {"yes": True}
    t = make(prepare=assistant())
    t.hooks(turn_open=lambda: open_turn["yes"])
    await t.ticks(1.0)
    t.ears.person = (0.95, 130.0)
    await t.until_held()
    t.ears.person = None
    await t.ticks(2.5)
    assert t.audio.interrupted and t.what == ["interrupted"]  # their words come when the turn ends
    open_turn["yes"] = False  # it ended without any
    await t.ticks(0.2)
    assert t.what == ["interrupted", "carried_on"]
    t.audio.close()


async def test_nobodys_turn_is_not_waited_for_long(make):
    t = make(prepare=assistant(), false_alarm_s=4.0)
    t.hooks(turn_open=lambda: False)
    await t.ticks(1.0)
    t.ears.person = (0.95, 130.0)
    await t.until_held()
    t.ears.person = None
    await t.ticks(1.0)
    assert t.audio.interrupted
    await t.ticks(0.4)
    assert t.what == ["interrupted", "carried_on"]
    t.audio.close()


async def test_words_speech_to_text_doesnt_have_yet_are_waited_for(make):
    """Whose words they are takes a moment to see, and speech-to-text gets them after that: the voice went on right before
    they came (12 of 102 times)."""
    kept = {"yes": True}
    t = make(prepare=assistant(kept_back=lambda: kept["yes"]))
    t.hooks(turn_open=lambda: False)
    await t.ticks(1.0)
    t.ears.person = (0.95, 130.0)
    await t.until_held()
    t.ears.person = None
    await t.ticks(2.5)
    assert t.audio.interrupted and t.what == ["interrupted"]
    kept["yes"] = False  # it has them now, or silence
    await t.ticks(1.0)
    assert t.audio.interrupted
    await t.ticks(0.4)
    assert t.what == ["interrupted", "carried_on"]
    t.audio.close()


async def test_whose_words_they_are_is_not_waited_for_for_ever(make):
    t = make(prepare=assistant(kept_back=lambda: True))
    t.hooks(turn_open=lambda: False)
    await t.ticks(1.0)
    t.ears.person = (0.95, 130.0)
    await t.until_held()
    await t.ticks(3.5)
    assert t.audio.interrupted
    await t.ticks(2.0)  # (somebody talks on and on)
    assert t.what[:2] == ["interrupted", "carried_on"]
    t.audio.close()


async def test_a_voice_that_is_not_the_familys_does_not_get_its_way(make):
    for family, end in ((False, "carried_on"), (True, "heard")):
        asked: list[float] = []

        async def whose(samples: np.ndarray, rate: int, family: bool = family) -> bool:
            asked.append(len(samples) / rate)
            return family

        t = make(prepare=assistant(family_only=True))
        t.hooks(family_voice=whose, turn_open=lambda: True)
        await t.ticks(1.0)
        t.ears.person = (0.95, 130.0)
        await t.until_held()
        t.audio.barge_in_heard("give me that", False)
        assert t.what == ["interrupted"]  # their words wait for the answer
        await t.ticks(2.6)
        assert t.what == ["interrupted", end] and 0.5 < asked[0] < 1.6 and max(asked) < 3.0
        t.audio.close()


async def test_a_small_childs_stop_counts_when_it_is_certain(make):
    t = make(prepare=assistant())
    words = PretendStopWords()
    t.hooks(stop_words=words)
    await t.ticks(1.0)
    t.ears.person = (0.95, 420.0)
    await t.ticks(0.5)
    words.hit = ("stop", t.clock.t)  # type: ignore[assignment]
    await t.ticks(0.06)
    assert "stop_word" not in t.what  # babble sounds like that now and then
    await t.ticks(1.2)
    words.hit = ("stop", t.clock.t, 0.99)  # type: ignore[assignment]
    await t.ticks(0.06)
    assert t.what[-1] == "stop_word"
    t.audio.close()


async def test_a_sound_that_is_no_voice_leaves_the_microphone_open(make):
    t = make(prepare=assistant())
    t.hooks()
    t.audio.play_cue(np.full(24000, 0.2, dtype=np.float32), 48000)  # "I'm listening": half a second
    t.ears.person = (0.95, 130.0)
    await t.ticks(0.3, voice=False)
    assert loud(t.played[-1]) > 0.05 and all(np.any(f) for f in t.sent[3:])  # they are heard while it plays
    assert t.what == [] and not t.audio.speaking
    t.audio.close()


async def test_quiet_until_it_may_talk_again(make):
    t = make(prepare=assistant())
    await t.ticks(0.5)
    t.audio.mute()
    await t.ticks(0.2)
    assert loud(t.played[-1]) == 0.0 and t.audio.queued_s == 0.0
    t.audio.unmute()
    await t.ticks(0.5)
    assert loud(t.played[-1]) > 0.05
    t.audio.close()


async def test_how_much_of_the_voice_is_waiting_is_known(make):
    t = make(prepare=assistant())
    for _ in range(200):  # 4 s at once: a whole answer (whoever is paced asks before giving more)
        t.audio.play_pcm(VOICE[:FRAME])
    assert t.audio.queued_s == pytest.approx(4.0, abs=0.05)
    await t.ticks(1.0, voice=False)
    assert t.audio.queued_s == pytest.approx(3.0, abs=0.1) and t.audio.engine.voice.dropped_s == 0.0
    t.audio.drop_voice()
    assert t.audio.queued_s == 0.0
    t.audio.close()


async def test_what_the_wake_word_had_already_is_left_out_by_when_it_was_heard(make):
    t = make(prepare=assistant())
    a = t.audio
    assert a.heard_since is None
    for _ in range(50):  # a second nobody has read yet
        a.engine._play_cb(np.zeros((FRAME, 1), dtype=np.float32), FRAME, None, None)
        a.engine._record_cb(np.zeros((320, 1), dtype=np.int16), 320, None, None)
        t.clock.t += TICK
    await asyncio.sleep(0)
    began = a.heard_since
    assert began is not None and began <= 100.0 and a.input_behind_s() == pytest.approx(1.0)
    a.hear_from(began + 0.4)
    assert a.input_behind_s() == pytest.approx(0.6, abs=0.021)
    a.flush_input(keep_s=t.clock.t - began - 0.7)
    assert a.input_behind_s() == pytest.approx(0.3, abs=0.021)
    a.flush_input()
    assert a.input_behind_s() == 0.0
    a.close()


async def test_the_ears_learn_how_loud_people_are_when_they_mean_it(make):
    t = make(prepare=assistant())
    t.hooks()
    t.ears.loud = 0.11
    t.ears.person = (0.95, 130.0)
    await t.ticks(1.0, voice=False)
    t.audio.understood()  # a question in a quiet room: nothing was interrupted
    assert t.audio.engine.usual_level == pytest.approx(0.11, rel=0.1)
    t.audio.close()


async def test_people_come_out_equally_loud_whatever_the_microphone(make):
    """The robot's turns every voice up until it clips: six times louder than what the assistant's thresholds for
    "is it quiet?" and "are they done?" were made with."""
    kept: list[EarsMemory] = []
    t = make(prepare=assistant(), remember=kept.append)
    t.ears.loud, t.ears.person = 0.6, (0.95, 130.0)
    await t.ticks(2.5, voice=False)
    assert loud(t.sent[-1] / 32768.0) == pytest.approx(0.15 * 0.86, rel=0.1)  # (0.86: PretendEars' waveform)
    t.audio.close()
    assert kept[0].loud == pytest.approx(0.6, rel=0.05)
    again = make(memory=EarsMemory.from_dict(kept[0].as_dict()), prepare=assistant())
    again.ears.loud, again.ears.person = 0.6, (0.95, 130.0)
    await again.ticks(0.2, voice=False)
    assert loud(again.sent[-1] / 32768.0) == pytest.approx(0.15 * 0.86, rel=0.1)  # from the first word on
    again.audio.close()


async def test_whether_speech_to_text_could_have_heard_the_voice_itself(make):
    talk = make(prepare=assistant())
    assert talk.audio.without_own_voice
    talk.audio._event("deaf", {})
    await talk.tick(voice=False)
    assert not talk.audio.without_own_voice and talk.audio.frame_talking is None
    talk.audio.close()
    words = make(prepare=assistant(listen_through=True))  # it talks on while they are heard
    assert not words.audio.without_own_voice
    words.audio.close()


async def test_what_counts_as_sent_is_what_the_call_took(make):
    """live.py notices by it that a call has stopped taking the microphone, and starts over."""
    t = make()
    await t.ticks(0.2, voice=False)
    assert t.audio.frames_in == 10
    for _ in range(5):  # the microphone goes on, and nobody reads it
        t.audio.engine._record_cb(np.zeros((320, 1), dtype=np.int16), 320, None, None)
        await asyncio.sleep(0)
    assert t.audio.frames_in == 10 and t.audio.input_behind_s() == pytest.approx(0.1)
    for _ in range(5):
        await t.audio.read_frame()
    assert t.audio.frames_in == 15 and t.audio.input_behind_s() == 0.0


async def test_it_is_still_speaking_in_a_breath_between_two_words(make):
    """However short the tail is that the way before needs after the voice (chatgpt.live_echo_tail_ms)."""
    t = make(prepare=lambda audio: setattr(audio, "echo_tail_s", 0.05))
    await t.ticks(1.0)
    await t.ticks(0.2, voice=False)
    assert t.audio.speaking
    await t.ticks(0.4, voice=False)
    assert not t.audio.speaking
