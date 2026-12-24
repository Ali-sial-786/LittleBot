"""What becomes of LittleBot's voice when somebody talks while it talks.

One decision can't be both quick and sure, and a single threshold is always wrong for somebody: set for the quiet
"wait...", it stops for every rustle; set against the rustle, it talks on over the "wait". :class:`TalkOver` decides
in two steps instead, from how likely a person is talking (littlebot/audio/ears/front.py, every 10 ms):

1. At the first signs of a person LittleBot's voice gets *softer* (DUCKED), the more so the clearer they are.
   Whoever talks notices at once that it listens, and the echo of the voice shrinks with it, so what they say
   stands out far more clearly than before.
2. That makes the second look easy. Still a person: the voice *stops* (HELD), and what they said is sent from their
   first word on. Nobody after all: the voice comes back up, and all there was to hear is a softer syllable.

So the first step can be quick to react because a mistake costs nearly nothing, and the second can be sure
without being late. A small child's babble doesn't stop the voice (its pitch; a stop word still does, see
littlebot/chatgpt/stop_words.py), nor do voices far quieter than the people LittleBot talks with (a television
in the next room), nor somebody voice recognition knows to be talking to someone else.

The signs are added up as evidence: a moment that is probably a person counts a little, a clear one a lot, one
without anybody takes it away again. Pure logic: no audio devices, no clock of its own.
"""

from __future__ import annotations

import collections
import math
from dataclasses import dataclass, field

import numpy as np

HOP_S = 0.01
CLEAR, DUCKED, HELD = "clear", "ducked", "held"


@dataclass
class TalkOverSettings:
    speech_s: float = 0.25  # this much of a person's voice (pauses not counted) stops LittleBot's
    max_pitch_hz: float = 260.0  # a voice mostly above this is a small child's
    likely: float = 0.5  # a person is talking: from this probability on
    first_sign: float = 6.0  # this much evidence turns LittleBot's voice down
    sure: float = 20.0  # and this much stops it (with speech_s)
    over_s: float = 0.30  # nobody for this long: they stopped (or never were)
    after_duck_s: float = 0.08  # of speech_s, at least this much heard over the voice already turned down
    quieter_db: float = 14.0  # a voice this much quieter than the people usually talking isn't meant for LittleBot


@dataclass
class Talk:
    """One stretch of somebody talking."""

    number: int
    onset: float
    last: float
    speech: int = 0  # blocks of 10 ms in which a person was likely
    surely: float = 0.0  # how likely, added up over them
    evidence: float = 0.0
    clear: int = 0  # of them, with LittleBot's voice turned down (or silent)
    adult: int = 0
    child: int = 0
    pitches: list[float] = field(default_factory=list)
    high: list[float] = field(default_factory=list)
    level: float = 0.0  # RMS, near the loudest
    over_voice: bool = False  # LittleBot was talking during at least a part of it
    vetoed: str | None = None  # why this one doesn't stop the voice (voice recognition)
    grown_up: bool = False  # voice recognition: a grown-up LittleBot talks with
    name: str | None = None

    @property
    def speech_s(self) -> float:
        return self.speech * HOP_S

    @property
    def likely(self) -> float:
        """How likely a person was talking, on average over what sounded like one."""
        return self.surely / self.speech if self.speech else 0.0

    @property
    def sounds_young(self) -> bool:
        return self.child > self.adult and not self.grown_up

    @property
    def pitch(self) -> float:
        """The usual pitch in Hz (0: nothing voiced)."""
        pitches = self.high if self.child > self.adult else self.pitches or self.high
        return float(np.median(pitches)) if pitches else 0.0


class UsualLevel:
    """How loud the people LittleBot talks with usually are at this microphone (RMS; None: not known yet)."""

    def __init__(self, level: float | None = None) -> None:
        self.level = level

    def learn(self, level: float) -> None:
        """Somebody talked this loud, and it was meant for LittleBot (ChatGPT understood them)."""
        if level <= 0.0:
            return
        if self.level is None:
            self.level = level
            return
        # quickly towards quieter people, slowly towards louder ones: nobody should have to shout
        keep = 0.6 if level < self.level else 0.85
        self.level = math.exp(keep * math.log(self.level) + (1.0 - keep) * math.log(level))

    def least(self, quieter_db: float) -> float:
        return 0.0 if self.level is None else self.level * 10 ** (-quieter_db / 20.0)


class TalkOver:
    """``step(...)`` every 10 ms returns "duck", "back" or "hold" when something has to change, else None;
    :attr:`softer` (0..1) says how far down LittleBot's voice belongs."""

    LEAST_LEVEL = 0.0012  # RMS: below this nobody is talking to LittleBot
    CHILD_DUCK_S = 0.6  # the voice stays down at most this long for a child's babble
    OWN_WORD_S, OWN_WORD_LIKELY = 0.18, 0.75  # a stop word the voice said itself: this much speech, this clearly
    CLEAREST = 4.0  # one block is worth at most this much (the logarithm of the odds)
    DOUBT = 1.0  # taken off every block: "perhaps" alone never adds up to somebody
    MOST = 14.0  # evidence for the first step is kept up to this, so it is over soon after they stop
    WEARY = 1.5  # after a false first sign the next one needs this much more ...
    WEARIEST = 6.0  # ... at most this
    WEARY_S = 45.0  # and it wears off in about this time

    def __init__(self, settings: TalkOverSettings | None = None, usual: UsualLevel | None = None) -> None:
        self.s = settings or TalkOverSettings()
        self.usual = usual or UsualLevel()
        self.recent: collections.deque[Talk] = collections.deque(maxlen=8)
        self.ducks = self.holds = 0
        self._count = 0
        self.reset()

    def reset(self) -> None:
        self.state = CLEAR
        self.talk: Talk | None = None  # who is talking now
        self.stopped_by: Talk | None = None
        self.softer = 0.0
        self.evidence = 0.0
        self._peak = 0.0  # of it since the voice was turned down
        self._quiet = 0  # blocks without any since then
        self._no_duck: int | None = None  # the talk that has had its turned-down time already
        self._weary = 0.0

    # ---------------------------------------------------------------- every 10 ms
    def step(self, likely: float, level: float, at: float, *, voice_on: bool, turned_down: bool,
             pitch: float = 0.0) -> str | None:
        """``likely``: 0..1, a person is talking; ``level``: how loud (RMS); ``at``: when (seconds); ``voice_on``:
        LittleBot's voice can be heard; ``turned_down``: and what is heard of it is the turned-down voice already;
        ``pitch``: of what is left without LittleBot's voice, in Hz (0: none)."""
        if level < max(self.LEAST_LEVEL, self.usual.least(self.s.quieter_db)):
            likely = min(likely, 0.02)
        worth = self._worth(likely)
        self.evidence = min(self.MOST, max(0.0, self.evidence + worth))
        self._weary *= 1.0 - HOP_S / self.WEARY_S
        talk = self._follow(likely, worth, level, at, voice_on, turned_down, pitch)
        if not voice_on:
            return self._back()
        if self.state == HELD:
            return None
        if talk is not None and talk.vetoed:
            return self._back()
        if talk is not None and self._is_sure(talk):
            self.state, self.stopped_by = HELD, talk
            self.softer = 1.0
            self.holds += 1
            return "hold"
        return self._soften(talk)

    def _worth(self, likely: float) -> float:
        p = min(0.999, max(0.001, likely))
        return min(self.CLEAREST, max(-self.CLEAREST, math.log(p / (1.0 - p)))) - self.DOUBT

    def _soften(self, talk: Talk | None) -> str | None:
        """The first step: the voice's loudness follows the evidence, and comes back once that is gone."""
        first = self.s.first_sign + self._weary
        soft = min(1.0, max(0.0, (self.evidence - 0.5 * first) / (0.5 * first)))
        if self.state == CLEAR:
            if talk is None or talk.number == self._no_duck:
                self.softer = 0.0
                return None
            self.softer = soft
            if soft < 1.0:
                return None
            self.state, self._peak, self._quiet = DUCKED, self.evidence, 0
            self.ducks += 1
            return "duck"
        self.softer = 1.0
        self._peak = max(self._peak, self.evidence)
        self._quiet = self._quiet + 1 if self.evidence <= 0.0 else 0
        if talk is not None and talk.sounds_young and talk.speech_s >= self.CHILD_DUCK_S:
            self._no_duck = talk.number
            return self._back()
        # a word from somebody is followed by another one; what was hardly one is over at once
        wait = 0.08 + (self.s.over_s - 0.08) * min(1.0, max(0.0, self._peak - first) / (self.MOST - self.s.first_sign))
        if self._quiet * HOP_S >= wait:
            if self._peak < self.MOST:
                self._weary = min(self.WEARIEST, self._weary + self.WEARY)
            return self._back()
        return None

    def _back(self) -> str | None:
        self.softer = 0.0
        if self.state != DUCKED:
            return None
        self.state = CLEAR
        return "back"

    def _follow(self, likely: float, worth: float, level: float, at: float, voice_on: bool, turned_down: bool,
                pitch: float) -> Talk | None:
        """Keep up :attr:`talk`: one begins with the first likely block and is over ``over_s`` after the last."""
        talk = self.talk
        if likely >= self.s.likely:
            if talk is None:
                self._count += 1
                talk = self.talk = Talk(self._count, onset=at, last=at)
            talk.last = at
            talk.speech += 1
            talk.surely += likely
            talk.clear += turned_down or not voice_on
            talk.over_voice |= voice_on
            talk.level = max(level, talk.level * 0.995)
            if pitch > 0:
                if pitch <= self.s.max_pitch_hz:
                    talk.adult += 1
                    talk.pitches.append(pitch)
                else:
                    talk.child += 1
                    talk.high.append(pitch)
        elif talk is not None and at - talk.last > self.s.over_s:
            self.talk = None
            self.recent.append(talk)
            return None
        if talk is not None:
            talk.evidence = max(0.0, talk.evidence + max(worth, -1.0))
        return self.talk

    def _is_sure(self, talk: Talk) -> bool:
        if talk.sounds_young:
            return False
        need = self.s.speech_s * (0.7 if talk.grown_up else 1.0)
        return (talk.speech_s >= need - 1e-9 and talk.evidence >= self.s.sure
                and talk.clear * HOP_S >= min(self.s.after_duck_s, need) - 1e-9)

    # ---------------------------------------------------------------- from outside
    def stop_now(self, at: float, own: bool = False) -> Talk | None:
        """A stop word was heard in what was said at ``at``: the voice stops however short it was. None if nobody
        was talking then. ``own``: LittleBot's voice said that word itself lately, so it takes somebody who was
        clearly talking (what is left of an echo is never that clear for that long)."""
        for talk in self.talking_at(at):
            if own and (talk.speech_s < self.OWN_WORD_S or talk.likely < self.OWN_WORD_LIKELY):
                continue
            self.state, self.stopped_by, self.softer = HELD, talk, 1.0
            return talk
        return None

    def talking_at(self, at: float) -> list[Talk]:
        """Whoever was talking at ``at`` or just before, the latest first."""
        return [talk for talk in (self.talk, *reversed(self.recent)) if talk is not None and not talk.vetoed
                and talk.onset - 0.3 <= at and talk.last >= at - 1.5]

    def judge(self, number: int, *, stops: bool, name: str | None = None, why: str = "") -> bool:
        """Voice recognition's answer about talk ``number``. True: the voice was stopped for them by mistake."""
        for talk in (self.talk, self.stopped_by, *self.recent):
            if talk is not None and talk.number == number:
                talk.name = name
                if stops:
                    talk.grown_up = True
                    return False
                talk.vetoed = why or "voice recognition"
                return self.state == HELD and self.stopped_by is talk
        return False

    def release(self) -> None:
        """The voice may go on (nobody after all), or what it still wanted to say was dropped."""
        self.state = CLEAR
        self.softer = self.evidence = 0.0
        self.stopped_by = None
        if self.talk is not None:
            self._no_duck = self.talk.number
