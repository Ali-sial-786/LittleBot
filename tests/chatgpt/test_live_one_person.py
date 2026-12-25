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
from made_up_voices import usual_engine, voiceprint  # noqa: E402 (tests/ is on the path)
from test_live_voices import LendingAudio, connect, hear, instructions, notes, wait_for  # noqa: E402

from littlebot.audio.carry import SpeechCarry  # noqa: E402
from littlebot.chatgpt import one_person  # noqa: E402
from littlebot.chatgpt.live import LiveVoiceService  # noqa: E402
from littlebot.chatgpt.live_audio import CarryFeed  # noqa: E402
from littlebot.chatgpt.one_person import OnePersonMic  # noqa: E402
from littlebot.testing import SPEAKER_HZ, speaker_tone  # noqa: E402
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

    def follow(self, moment: Any, voiceprint: Any = None, *, more: bool = False,
               likely: float | None = None) -> None:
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
    # ... and what they said next came (almost) in time again: 30 steps late at first, a busy computer adds a few of its own
    assert 30 <= got.index(1) <= 45 and got.index(81) <= 80 + 20


# ------------------------------------------------------------ a whole call
@pytest.fixture
async def call(ctx, tmp_path):
    """A call in a room with several people; Sam (dad) is on Who's who, Kim isn't."""
    ctx.privacy.set(cloud_enabled=True, voice_recognition_enabled=True)
    ctx.audio = LendingAudio()
    voices = ctx.voices = VoiceRecognition(ctx, engine=usual_engine())
    await voices.start()
    sam = voices.store.people.add_person("Sam", "dad")["id"]
    voices.store.add(sam, voiceprint(SAM, 1, 9.0, day=1), "dashboard", 9.0)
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


async def test_a_call_started_with_a_button_is_with_whoever_says_something_first(call) -> None:
    svc, server, audio, _voices = call
    server.voice_quiet = True
    await connect(svc, server, None)
    one = svc._call.one  # noqa: SLF001
    await _talk(audio, SAM, 1.2)
    await asyncio.sleep(0.5)
    hear(server, "")  # (as the baby's babbling would)
    await asyncio.sleep(0.2)
    assert not one.begun and not one.partner.turn
    await _talk(audio, KIM, 1.5)
    hear(server, "What's a big cat with stripes?")
    await wait_for(lambda: audio.whom == KIM and one.partner.known)
    await _talk(audio, SAM, 1.5)
    await asyncio.sleep(0.6)
    await _talk(audio, KIM, 1.2)
    await wait_for(lambda: whose(server.heard, 2).get(KIM, 0) > 2.3)
    assert whose(server.heard, 2).get(SAM, 0.0) < 1.4  # (only what was said before)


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


def _says(server: FakeOpenAI, text: str) -> None:
    """The voice says it."""
    server.send({"type": "turn.done", "turn": {"role": "assistant", "transcript": text}})


async def test_somebody_new_is_asked_for_their_name_and_remembered(call) -> None:
    svc, server, audio, voices = call
    await connect(svc, server, called_by(KIM))
    await _talk(audio, KIM, 2.0)
    hear(server, "What's a big cat with stripes?")
    await wait_for(lambda: any("ask for their name" in n for n in notes(server)))
    _says(server, "That's a tiger! By the way, I'd love to remember your voice. What's your name?")
    await _talk(audio, KIM, 1.0)
    hear(server, "I'm Kim.")
    await wait_for(lambda: any("They told you their name" in n and "Kim" in n for n in notes(server)))
    kim = next(v for v in voices.store.known() if v.name == "Kim")
    assert np.dot(kim.centre, voiceprint(KIM)) > 0.99


async def test_no_is_only_an_answer_to_what_the_voice_has_asked(call) -> None:
    svc, server, audio, voices = call
    await connect(svc, server, called_by(KIM))
    meeting = svc._call._voices.meeting  # noqa: SLF001
    await _talk(audio, KIM, 2.0)
    hear(server, "What's a big cat with stripes?")
    await wait_for(lambda: any("ask for their name" in n for n in notes(server)))
    _says(server, "That's a tiger! Do you want to hear more about tigers?")
    await _talk(audio, KIM, 1.0)
    hear(server, "No.")
    await wait_for(lambda: svc._call._voices.turns == 2)  # noqa: SLF001
    await asyncio.sleep(0.5)
    assert not any("rather not say" in n for n in notes(server)[1:] if "ask for their name" not in n) and not meeting.asked
    _says(server, "All right. And what's your name? I'd like to know your voice next time.")
    await wait_for(lambda: meeting.waiting)
    await _talk(audio, KIM, 1.0)
    hear(server, "Why do you want to know that?")
    await wait_for(lambda: not meeting.waiting)  # (the voice explains, and may ask once more)
    _says(server, "So that I know who I'm talking with. Who are you, then?")
    await wait_for(lambda: meeting.waiting)
    await _talk(audio, KIM, 1.0)
    hear(server, "No thanks.")
    await wait_for(lambda: any(n.startswith("They'd rather not say their name") for n in notes(server)))
    assert sum("ask for their name" in n for n in notes(server)) == 1
    assert {v.name for v in voices.store.known()} == {"Sam"}


async def test_the_answer_to_a_quiz_is_no_name(call) -> None:
    svc, server, audio, voices = call
    voices.store.people.add_person("Paris", "aunt")
    games = SimpleNamespace(active=None, status=dict, hear=lambda text: False)
    svc.ctx.skills = SimpleNamespace(get=lambda name: games if name == "voice_games" else None)
    await connect(svc, server, called_by(KIM))
    here = svc._call._voices  # noqa: SLF001
    await _talk(audio, KIM, 2.0)
    hear(server, "What's a big cat with stripes?")
    await wait_for(lambda: any("ask for their name" in n for n in notes(server)))
    _says(server, "That's a tiger! By the way, what's your name?")
    await wait_for(lambda: here.meeting.waiting)
    games.active = object()  # "let's play a quiz"
    for turn, answer in enumerate(("It's Rudolph!", "It's Paris!"), 2):
        await _talk(audio, KIM, 1.0)
        hear(server, answer)
        await wait_for(lambda n=turn: here.turns == n)
        await asyncio.sleep(0.3)
        _says(server, "Well done! And what's your name, said the wolf?")
        await asyncio.sleep(0.1)
        assert not here.meeting.waiting
    assert not any("told you their name" in n or "Rudolph" in n for n in notes(server))
    assert {v.name for v in voices.store.known()} == {"Sam"}


@pytest.mark.parametrize(("answer", "sams"), [("Yes, that's me.", 2), ("No.", 1)])
async def test_a_name_on_the_list_in_another_voice_is_checked(call, answer: str, sams: int) -> None:
    svc, server, audio, voices = call
    await connect(svc, server, called_by(KIM))
    await _talk(audio, KIM, 2.0)
    hear(server, "I'm Sam.")
    await wait_for(lambda: any("Are you the Sam I know?" in n and "their name is: <name>" in n for n in notes(server)))
    await _talk(audio, KIM, 1.0)
    hear(server, answer)
    await wait_for(lambda: any(("I'll know your voice better" if sams == 2 else "What else can I call you") in n
                               for n in notes(server)))
    (sam,) = voices.store.people.people()
    assert voices.store.count(sam["id"]) == sams


@pytest.mark.parametrize(("answer", "known"), [("Yes, please.", {"Sam", "Kim"}), ("No thanks.", {"Sam"})])
async def test_whoever_says_their_name_unasked_is_asked_whether_to_remember_their_voice(call, answer: str,
                                                                                        known: set[str]) -> None:
    svc, server, audio, voices = call
    await connect(svc, server, called_by(KIM))
    await _talk(audio, KIM, 2.0)
    hear(server, "Hi, I'm Kim! What's a big cat with stripes?")
    await wait_for(lambda: any("whether you may remember their voice" in n and "Kim" in n for n in notes(server)))
    assert {v.name for v in voices.store.known()} == {"Sam"}
    _says(server, "Hi Kim! That's a tiger. Would it be all right if I remember your voice for next time?")
    await wait_for(lambda: svc._call._voices.meeting.waiting)  # noqa: SLF001
    await _talk(audio, KIM, 1.0)
    hear(server, answer)
    await wait_for(lambda: any(n.startswith(("They told you their name", "They'd rather not")) for n in notes(server)))
    assert {v.name for v in voices.store.known()} == known


async def test_nobody_is_asked_for_a_name_when_somebody_may_need_help(call) -> None:
    svc, server, audio, _voices = call
    await connect(svc, server, called_by(KIM))
    await _talk(audio, KIM, 2.0)
    hear(server, "My grandma fell down the stairs and she's not breathing!")
    await _talk(audio, KIM, 1.0)
    hear(server, "What do I do now?")
    await wait_for(lambda: svc._call._voices.turns == 2)  # noqa: SLF001
    await asyncio.sleep(0.5)
    assert not any("ask for their name" in n for n in notes(server))


async def test_a_name_the_voice_understood_is_handed_over(call) -> None:
    svc, server, audio, voices = call
    await connect(svc, server, called_by(KIM))
    await _talk(audio, KIM, 2.0)
    hear(server, "What's a big cat with stripes?")
    await wait_for(lambda: any("ask for their name" in n for n in notes(server)))
    answer = await svc._call._voices.told_name("their name is: Kim")  # noqa: SLF001
    assert "Kim" in answer and {v.name for v in voices.store.known()} == {"Sam", "Kim"}
    assert await svc._call._voices.told_name("remember: Kim likes tea") is None  # noqa: SLF001


async def test_a_call_for_the_family_only_isnt_with_anybody_else(call) -> None:
    """(assistant.listen_to: family. The voice answers by itself, so the call has to end.)"""
    svc, server, audio, voices = call
    svc.ctx.config.assistant.listen_to = "family"
    await connect(svc, server, called_by(SAM))
    await _talk(audio, SAM, 2.5)
    hear(server, "What's a big cat with stripes?")
    await asyncio.sleep(0.5)
    ending = svc._call  # noqa: SLF001
    assert ending.end_reason is None and ending._voices.meeting is None  # noqa: SLF001
    await svc.stop_session("test")
    server.channel_ready.clear()
    await connect(svc, server, called_by(KIM))
    ending = svc._call  # noqa: SLF001
    audio.speaker = KIM
    await wait_for(lambda: ending.end_reason is not None)
    assert ending.end_reason == "not one of the family"
    assert {v.name for v in voices.store.known()} == {"Sam"}


@pytest.mark.parametrize("ask_names", [True, False])
async def test_the_voice_may_ask_for_a_name_if_littlebot_may(call, ask_names: bool) -> None:
    svc, server, _audio, _voices = call
    svc.ctx.config.assistant.ask_names = ask_names
    await connect(svc, server, called_by(KIM))
    _says(server, "Hi there! What's your name?")
    await asyncio.sleep(0.3)
    assert any("safety rules" in n for n in notes(server)) is not ask_names
    _says(server, "And what's your address?")
    await wait_for(lambda: any("safety rules" in n for n in notes(server)))


async def test_a_child_on_the_list_is_no_grown_up(call) -> None:
    svc, server, _audio, voices = call
    voices.store.people.update_person(voices.store.known()[0].id, role="Ali's nephew", child=True)
    await connect(svc, server, called_by(SAM))
    assert "The person who woke you sounds like Sam (Ali's nephew, a child), by voice." in instructions(server)


async def test_somebody_known_isnt_asked(call) -> None:
    svc, server, audio, _voices = call
    await connect(svc, server, called_by(SAM))
    await _talk(audio, SAM, 2.0)
    hear(server, "What's a big cat with stripes?")
    await wait_for(lambda: svc._call._voices.latest is not None)  # noqa: SLF001
    await asyncio.sleep(0.5)
    assert not any("ask for their name" in n for n in notes(server))
