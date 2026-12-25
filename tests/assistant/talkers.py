"""A living room for the tests: several people talk, LittleBot's own ears hear it, and speech-to-text writes down what it is
given.

Everybody talks as a steady tone of their own (``littlebot.testing.speaker_tone``), so what reached speech-to-text can be
read from its sound: whose it was, and which sentence. Nothing here depends on how fast the computer is: the microphone
waits for the voiceprints that are being made, and speech-to-text counts the silence it is given, not the time.

    room = Room()
    room.says(0, "what's the weather")
    room.says(1, "did you feed the cat", ears="them")   # (the ears take them for the one LittleBot is talking with)
    svc, tts = room.robot(Scripted(["Sunny."]))
"""

from __future__ import annotations

import asyncio
import collections
from types import SimpleNamespace
from typing import Any

import numpy as np
from made_up_voices import usual_engine, voiceprint  # tests/ is on the path

from littlebot.audio.carry import SpeechCarry
from littlebot.testing import SPEAKER_HZ, FakeCallAudio, FakeSTT, FakeSTTStream, FakeTTS

RATE = 16000
STEP = 320  # 20 ms
PER_WORD_S = 0.4
TURN_ENDS_S = 0.7  # speech-to-text: silence that ends a turn
FIRST_LEVEL, PER_SENTENCE = 0.05, 0.002  # how loud a sentence is says which one it is
# How sure the ears are that the one they follow is talking, and somebody else, when they get it wrong (they are seldom
# quite sure then) or can't tell
WRONG = {"them": (0.8, 0.2), "others": (0.2, 0.8), "?": (0.8, 0.8), "others?": (0.4, 0.6)}


def tones(block: np.ndarray) -> dict[int, float]:
    """Who talks in 20 ms of sound, and how loud: {speaker: level}."""
    t = np.arange(len(block)) / RATE
    out = {}
    for k, hz in enumerate(SPEAKER_HZ):
        level = 2 * abs(np.dot(block, np.exp(-2j * np.pi * hz * t))) / max(1, len(block))
        if level > FIRST_LEVEL / 2:
            out[k] = float(level)
    return out


class Room:
    """What is said, in order (``says``, ``quiet``), and what became of it."""

    def __init__(self) -> None:
        self.sentences: list[tuple[int, str, int]] = []  # (who, words, steps)
        self.steps: collections.deque[tuple[np.ndarray, list[int], str]] = collections.deque()
        self.audio = EarsAudio(self)
        self.stt = HearingSTT(self)
        self.heard: list[str] = []  # every turn speech-to-text wrote down

    def _sound(self, who: int, words: str, seconds: float | None) -> np.ndarray:
        n = round((seconds or PER_WORD_S * len(words.split())) * RATE / STEP)
        level = FIRST_LEVEL + PER_SENTENCE * len(self.sentences)
        self.sentences.append((who, words, n))
        t = np.arange(n * STEP) / RATE
        return (level * np.sin(2 * np.pi * SPEAKER_HZ[who] * t)).astype(np.float32)

    def says(self, who: int, words: str, *, seconds: float | None = None, ears: str = "", then: float = 0.0) -> None:
        """``ears``: what LittleBot's ears take it for ("them": the one it is talking with, "others", "others?": rather
        somebody else, "?": they can't tell); "": what is true. ``then``: quiet for so long afterwards."""
        for block in self._sound(who, words, seconds).reshape(-1, STEP):
            self.steps.append((block, [who], ears))
        self.quiet(then)

    def both(self, a: tuple[int, str], b: tuple[int, str], then: float = 0.0) -> None:
        """Two people at once."""
        x, y = (self._sound(who, words, None) for who, words in (a, b))
        n = max(len(x), len(y))
        for i in range(0, n, STEP):
            p, q = (np.pad(z[i:i + STEP], (0, STEP - len(z[i:i + STEP]))) for z in (x, y))
            self.steps.append((p + q, [w for w, z in ((a[0], x), (b[0], y)) if i < len(z)], ""))
        self.quiet(then)

    def quiet(self, seconds: float) -> None:
        for _ in range(round(seconds * RATE / STEP)):
            self.steps.append((np.zeros(STEP, dtype=np.float32), [], ""))

    @property
    def over(self) -> bool:
        return not self.steps

    def wake_phrase(self, who: int, seconds: float = 0.8, company: float | None = None) -> SpeechCarry:
        """What the wake word hands over when ``who`` has said "Hey LittleBot". ``company``: somebody was talking there for
        so much (0..1) of the time before that."""
        t = np.arange(int(seconds * RATE)) / RATE
        carry = SpeechCarry(RATE, phrase="hey little bot", keep_voice=True)
        carry.keep_phrase([(0.1 * np.sin(2 * np.pi * SPEAKER_HZ[who] * t)).astype(np.float32)], seconds)
        carry.company = company
        carry.seal("test")
        return carry

    def robot(self, brain: Any, *, voices: bool = True, **cfg: Any) -> tuple[Any, FakeTTS]:
        """The assistant in this room, "Recognise family voices" on (``voices``). New people aren't asked who they are,
        unless a test wants that (``ask_names``)."""
        from littlebot.assistant.agent import Brain
        from littlebot.assistant.service import AssistantService
        from littlebot.testing import make_test_context
        from littlebot.voices.service import VoiceRecognition

        ctx = make_test_context(assistant={"pipeline": "cascade", "follow_up_seconds": 15.0, "first_words_seconds": 15.0,
                                           "card_backup": False, "ask_names": False, **cfg})
        ctx.privacy.set(cloud_enabled=True, voice_recognition_enabled=voices)
        ctx.voices = VoiceRecognition(ctx, engine=usual_engine())
        tts = FakeTTS()
        ctx.assistant = AssistantService(ctx, audio_factory=lambda: self.audio, stt_factory=lambda: self.stt,
                                         tts_factory=lambda: tts, brain=Brain(ctx, provider=brain))
        return ctx.assistant, tts

    @staticmethod
    def knows(svc: Any, who: int, name: str, role: str = "") -> int:
        """``name`` is on Who's who, and has recorded their voice."""
        store = svc.ctx.voices.store
        person = int(store.people.add_person(name, role)["id"])
        store.add(person, voiceprint(who, 1, 9.0, day=1), "dashboard", 9.0)
        return person


class EarsAudio(FakeCallAudio):
    """The call audio with LittleBot's own ears (``chatgpt/full_duplex.py``). They can tell the voice they follow from any
    other, unless the room says that they get it wrong."""

    follows = True
    frame_rate = RATE
    leave_out = True

    def __init__(self, room: Room) -> None:
        super().__init__()
        self.room = room
        self.piece: Any = None
        self.frame_talking: bool | None = None
        self.whom: int | None = None  # the voice the ears follow (None: everybody's)
        self.followed: list[tuple[int | None, bool]] = []  # each follow(): whose voice, and whether it was only more of it
        self.told_ears: list[bool] = []
        self.expected: list[float] = []
        self.session: Any = None

    def follow(self, moment: Any, voiceprint: Any = None, *, more: bool = False,
               likely: float | None = None) -> None:
        who = None
        if moment is not None:
            who = max(tones(np.asarray(moment)[:STEP]).items(), key=lambda t: t[1], default=(None, 0.0))[0]
        self.followed.append((who, more))
        if not more:
            self.whom = who
        if likely is not None:
            self.expect(likely)

    def told(self, theirs: bool) -> None:
        self.told_ears.append(theirs)

    def expect(self, likely: float) -> None:
        self.expected.append(likely)

    def named(self, who: int, them: bool | None = None, alike: float = 0.0) -> None:
        """Somebody said "Hey LittleBot" in the middle of the conversation: the ears follow them from now on. ``them``: what
        the ears take it for, when they get it wrong; ``alike``: how sure they are."""
        them = who == self.whom if them is None else them
        self.whom = self.whom if them else who
        t = np.arange(int(0.8 * RATE)) / RATE
        self.on_change("named", {"samples": (0.1 * np.sin(2 * np.pi * SPEAKER_HZ[who] * t)).astype(np.float32),
                                 "them": them, "alike": alike})

    async def read_frame(self) -> Any:
        await asyncio.sleep(0.001)
        one = getattr(self.session, "one", None)
        while one is not None and any(not t.done() for t in one._checks):  # noqa: SLF001 - voiceprints come in time
            await asyncio.sleep(0.001)
        block, who, ears = self.room.steps.popleft() if self.room.steps else (np.zeros(STEP, np.float32), [], "")
        them, others = WRONG[ears] if ears else (0.97 if self.whom in who else 0.03,
                                                 0.97 if any(w != self.whom for w in who) else 0.03)
        pcm = np.round(block * 32767).astype(np.int16)
        self.piece = SimpleNamespace(room=pcm, them=them, others=others, talking=bool(who), sent=True, voice_on=False,
                                     left_out=others >= 0.5 > them, held_back=False)
        self.frame_talking = bool(who)
        return pcm


class HearingSTT(FakeSTT):
    """Speech-to-text that writes down the sentences it was given the sound of (at least half of each)."""

    def __init__(self, room: Room) -> None:
        super().__init__()
        self.room = room

    async def open(self, on_event: Any) -> Any:
        self.stream = _Hearing(self, on_event)
        return self.stream


class _Hearing(FakeSTTStream):
    def __init__(self, provider: HearingSTT, on_event: Any) -> None:
        super().__init__(provider, on_event)
        self._rest = np.zeros(0, dtype=np.float32)
        self._got: collections.Counter[int] = collections.Counter()
        self._quiet = 0

    async def feed(self, samples: Any) -> None:
        from littlebot.assistant.speech import STTEvent

        await super().feed(samples)
        x = np.concatenate([self._rest, np.asarray(samples, dtype=np.float32)])
        n = len(x) // STEP * STEP
        self._rest = x[n:]
        for block in x[:n].reshape(-1, STEP):
            talking = tones(block)
            for who, level in talking.items():
                sentence = round((level - FIRST_LEVEL) / PER_SENTENCE)
                if 0 <= sentence < len(self.provider.room.sentences) and self.provider.room.sentences[sentence][0] == who:
                    if not self._got:
                        self.on_event(STTEvent("start_of_turn"))
                    self._got[sentence] += 1
            self._quiet = 0 if talking else self._quiet + 1
            if self._got and self._quiet * STEP / RATE >= TURN_ENDS_S:
                room = self.provider.room
                text = " ".join(room.sentences[i][1] for i, k in sorted(self._got.items()) if k * 2 >= room.sentences[i][2])
                self._got.clear()
                room.heard.append(text)
                self.on_event(STTEvent("end_of_turn", text))


async def begin(svc: Any, room: Room, who: int | None, company: float | None = None) -> None:
    """``who`` says "Hey LittleBot" (None: a button starts the conversation), and it is listening. ``company``: as for
    ``Room.wake_phrase``."""
    room.quiet(0.2)
    await svc.start_session(carry=room.wake_phrase(who, company=company) if who is not None else None)
    room.audio.session = svc._session  # noqa: SLF001


async def until_over(svc: Any, room: Room, timeout: float = 20.0) -> None:
    """Until everything was said and answered; then the conversation ends (without waiting for more)."""
    idle = 0
    for _ in range(int(timeout / 0.01)):
        session = svc._session  # noqa: SLF001
        if session is None or not svc.status()["active"]:
            return
        checks = session.one._checks if session.one is not None else ()  # noqa: SLF001
        busy = session._busy() or room.audio.speaking or any(not t.done() for t in checks)  # noqa: SLF001
        idle = idle + 1 if room.over and not busy else 0
        if idle >= 15:
            await svc.stop_session("test")
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the conversation went on and on")


__all__ = ["EarsAudio", "HearingSTT", "Room", "begin", "tones", "until_over"]
