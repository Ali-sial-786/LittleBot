"""A GPT-Live call with one person, however many are in the room (littlebot/chatgpt/one_person.py), and with somebody
LittleBot has never heard before (littlebot/voices/call.py). The far end is the local WebRTC peer of test_live.py."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest

pytest.importorskip("aiortc")

from chatgpt_helpers import FakeLiveAudio, FakeOpenAI, FakeProvider, signed_in_auth  # noqa: E402
from test_live_voices import LendingAudio, connect, hear, instructions, notes, wait_for  # noqa: E402

from littlebot.audio.carry import SpeechCarry  # noqa: E402
from littlebot.chatgpt import one_person  # noqa: E402
from littlebot.chatgpt.live import LiveVoiceService  # noqa: E402
from littlebot.chatgpt.live_audio import CarryFeed  # noqa: E402
from littlebot.chatgpt.one_person import OnePersonMic  # noqa: E402
from littlebot.testing import SPEAKER_HZ, FakeSpeakerEngine, speaker_tone  # noqa: E402
from littlebot.voices.service import VoiceRecognition  # noqa: E402

pytestmark = pytest.mark.timeout(60)

SAM, KIM = 0, 1
RATE = 16000


class RoomAudio(FakeLiveAudio):
    """The call's sound with LittleBot's own ears (full_duplex.py): ``speaker`` is talking, or nobody while it is None."""

    follows = True
    leave_out = True
    burst_preroll = False
    barge_in_on = True
    pace_s = 0.02

    def __init__(self) -> None:
        super().__init__()
        self.speaker: int | None = None
        self.whom: int | None = None
        self.piece: Any = None
        self.frame_talking: bool | None = None
        self.read = self._n = 0
        self.changed: Any = None

    def setup_barge_in(self, *, on_change: Any = None, same_voice: Any = None, **_: Any) -> None:
        self.changed, self.same_voice = on_change, same_voice

    def follow(self, moment: Any, voiceprint: Any = None, *, more: bool = False) -> None:
        if moment is None:
            self.whom = None
        elif not more:
            hz = np.argmax(np.abs(np.fft.rfft(moment))) * RATE / len(moment)
            self.whom = int(np.argmin(np.abs(np.array(SPEAKER_HZ) - hz)))

    def told(self, theirs: bool) -> None:
        pass

    def expect(self, likely: float) -> None:
        pass

    async def read_frame(self) -> np.ndarray:
        await asyncio.sleep(self.pace_s)
        self.read += 1
        who = self.speaker
        t = (np.arange(320) + self._n) / RATE
        self._n += 320
        x = (6000 * np.sin(2 * np.pi * SPEAKER_HZ[who] * t) if who is not None else np.zeros(320)).astype(np.int16)
        them = who is not None and who == self.whom
        self.piece = SimpleNamespace(room=x, them=0.97 if them else 0.03, others=0.97 if who is not None and not them
                                     else 0.03, talking=who is not None, sent=True, left_out=False)
        self.frame_talking = who is not None
        return x


def whose(frames: list[np.ndarray], channels: int = 1) -> dict[int, float]:
    """Who can be heard in what was sent (48 kHz): {speaker: seconds}."""
    out: dict[int, float] = {}
    for f in frames:
        x = f.reshape(-1, channels)[:, 0].astype(np.float32)
        t = np.arange(len(x)) / 48000
        for k in (SAM, KIM):
            if 2 * abs(np.dot(x, np.exp(-2j * np.pi * SPEAKER_HZ[k] * t))) / len(x) > 1500:
                out[k] = out.get(k, 0.0) + len(x) / 48000
    return out


def called_by(speaker: int, said_s: float = 0.0) -> SpeechCarry:
    """"Hey LittleBot" by ``speaker``, and ``said_s`` more in the same breath."""
    c = SpeechCarry(RATE, quiet_level=0.0105, keep_voice=True, phrase="hey little bot")
    c.keep_phrase([speaker_tone(speaker, 1.0)], 1.0)
    c.keep_wake_phrase([speaker_tone(speaker, 1.0)])
    if said_s:
        c.add(speaker_tone(speaker, said_s))
    c.seal("live voice took the microphone")
    return c


# ------------------------------------------------------------ the microphone alone
class _One:
    """Decides what the test says: ``fate`` per 20 ms: "t" theirs, "o" somebody else's, "?" not clear yet."""

    def __init__(self) -> None:
        self.kept: list[np.ndarray] = []

    @property
    def undecided_s(self) -> float:
        return len(self.kept) * 0.02

    def hear(self, y: np.ndarray, talking: Any) -> tuple[np.ndarray, bool]:
        self.kept.append(y)
        if talking == "?":
            return np.zeros(0, np.float32), False
        out = [k if talking == "t" else np.zeros(320, np.float32) for k in self.kept]
        self.kept = []
        return np.concatenate(out), talking == "t"


class _Script:
    """A microphone: ``fates`` one after the other, then quiet."""

    def __init__(self, fates: str, pace_s: float = 0.0) -> None:
        self.fates = list(fates)
        self.pace_s = pace_s
        self.frame_talking: Any = None
        self.n = 0

    async def read_frame(self) -> np.ndarray:
        await asyncio.sleep(self.pace_s)
        self.n += 1
        self.frame_talking = self.fates.pop(0) if self.fates else "o"
        return np.full(320, self.n * 100, dtype=np.int16)


async def _sent(fates: str, frames: int) -> list[int]:
    """What goes out, frame by frame: the number of the 20 ms it was heard in, 0 for silence."""
    mic = OnePersonMic(_Script(fates), _One())
    return [round(float(np.median(f)) / 100) for f in [await mic.read_frame() for _ in range(frames)]]


async def test_what_is_surely_theirs_goes_out_at_once_and_other_peoples_words_as_silence() -> None:
    assert await _sent("tttooottt", 9) == [1, 2, 3, 0, 0, 0, 7, 8, 9]


async def test_what_is_theirs_after_all_goes_out_late_and_whole() -> None:
    got = await _sent("tt???tt", 11)
    assert got[:5] == [1, 2, 0, 0, 0] and got[5:10] == [3, 4, 5, 6, 7]


async def test_silence_isnt_sent_twice_for_what_wasnt_theirs() -> None:
    assert await _sent("tt???ott", 8) == [1, 2, 0, 0, 0, 0, 7, 8]


async def test_the_call_catches_up_in_their_next_pause() -> None:
    """CarryFeed behind it: late words, then a pause cut short."""
    one = _One()
    feed = CarryFeed(OnePersonMic(_Script("?" * 30 + "t" * 10 + "o" * 40 + "t" * 10, pace_s=0.02), one), None)
    feed.quiet_level = 0.001
    feed.start()
    got = [round(float(np.median(await feed.read_frame())) / 100) for _ in range(110)]
    feed.close()
    assert [n for n in got if n] == [*range(1, 41), *range(81, 91)]  # nothing was lost ...
    assert 30 <= got.index(1) <= 34 and got.index(81) <= 90  # ... and what they said next came (almost) in time again


# ------------------------------------------------------------ a whole call
@pytest.fixture
async def call(ctx, tmp_path):
    """A call in a room with several people; Sam (dad) is on Who's who, Kim isn't."""
    ctx.privacy.set(cloud_enabled=True, voice_recognition_enabled=True)
    ctx.audio = LendingAudio()
    engine = FakeSpeakerEngine(table={k: np.eye(192)[k] for k in range(len(SPEAKER_HZ))})
    engine.name = "wespeaker_en_voxceleb_CAM++.onnx"  # (its voiceprints are weighed as the usual model's)
    voices = ctx.voices = VoiceRecognition(ctx, engine=engine)
    await voices.start()
    sam = voices.store.people.add_person("Sam", "dad")["id"]
    voices.store.add(sam, np.eye(192)[SAM], "dashboard", 9.0)
    server, audio = FakeOpenAI(), RoomAudio()
    svc = LiveVoiceService(ctx, auth=signed_in_auth(tmp_path), transport=httpx.MockTransport(server),
                           audio_factory=lambda: audio, provider=FakeProvider())
    await svc.start()
    yield svc, server, audio, voices
    await svc.stop()
    await server.close()
    await voices.stop()


async def _talk(audio: RoomAudio, speaker: int, seconds: float) -> None:
    start, audio.speaker = audio.read, speaker
    await wait_for(lambda: audio.read - start >= seconds * 50)
    audio.speaker = None


async def test_only_the_one_who_started_the_call_is_passed_on(call) -> None:
    svc, server, audio, _voices = call
    server.voice_quiet = True
    await connect(svc, server, called_by(SAM, 0.6))
    assert audio.whom == SAM and audio.burst_preroll and not audio.leave_out
    assert one_person.INTRO in instructions(server)
    await _talk(audio, SAM, 1.2)
    await asyncio.sleep(0.6)
    await _talk(audio, KIM, 1.5)
    await asyncio.sleep(0.6)
    await _talk(audio, SAM, 1.2)
    await wait_for(lambda: whose(server.heard, 2).get(SAM, 0) > 2.5)  # (with what came with the wake word)
    assert whose(server.heard, 2).get(KIM, 0.0) < 0.1


async def test_somebody_elses_hey_littlebot_hands_it_over(call) -> None:
    svc, server, audio, _voices = call
    await connect(svc, server, called_by(SAM))
    audio.whom = KIM
    audio.changed("named", {"samples": speaker_tone(KIM, 1.2), "them": False})
    await wait_for(lambda: one_person.SOMEBODY_ELSE in notes(server))
    await _talk(audio, SAM, 1.2)
    await asyncio.sleep(0.6)
    await _talk(audio, KIM, 1.2)
    await wait_for(lambda: whose(server.heard, 2).get(KIM, 0) > 0.8)
    assert whose(server.heard, 2).get(SAM, 0.0) < 0.1


async def test_its_name_over_the_voice_makes_it_listen_not_go_quiet_for_good(call) -> None:
    svc, server, audio, _voices = call
    await connect(svc, server, called_by(SAM))
    audio.changed("stop_word", {"said": "hey LittleBot"})
    await wait_for(lambda: one_person.CALLED in notes(server))
    assert audio.dropped == 1 and svc._call._quiet_at is None  # noqa: SLF001


async def test_somebody_new_is_asked_for_their_name_and_remembered(call) -> None:
    svc, server, audio, voices = call
    await connect(svc, server, called_by(KIM))
    await _talk(audio, KIM, 2.0)
    hear(server, "What's a big cat with stripes?")
    await wait_for(lambda: any("ask for their name" in n for n in notes(server)))
    await _talk(audio, KIM, 1.0)
    hear(server, "I'm Kim.")
    await wait_for(lambda: any("LittleBot knows their voice from now on" in n and "Kim" in n for n in notes(server)))
    kim = next(v for v in voices.store.known() if v.name == "Kim")
    assert kim.centre[KIM] > 0.99


async def test_a_name_the_voice_understood_is_handed_over(call) -> None:
    svc, server, audio, voices = call
    await connect(svc, server, called_by(KIM))
    await _talk(audio, KIM, 2.0)
    hear(server, "What's a big cat with stripes?")
    await wait_for(lambda: any("ask for their name" in n for n in notes(server)))
    answer = await svc._call._voices.told_name("their name is: Kim")  # noqa: SLF001
    assert "Kim" in answer and {v.name for v in voices.store.known()} == {"Sam", "Kim"}
    assert await svc._call._voices.told_name("remember: Kim likes tea") is None  # noqa: SLF001


async def test_somebody_known_isnt_asked(call) -> None:
    svc, server, audio, _voices = call
    await connect(svc, server, called_by(SAM))
    await _talk(audio, SAM, 2.0)
    hear(server, "What's a big cat with stripes?")
    await wait_for(lambda: svc._call._voices.latest is not None)  # noqa: SLF001
    await asyncio.sleep(0.5)
    assert not any("ask for their name" in n for n in notes(server))
