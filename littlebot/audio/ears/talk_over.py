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
without being late. A small child's babble doesn't stop the voice (its pitch), nor do voices far quieter than the
people LittleBot talks with (a television in the next room), nor somebody voice recognition knows to be talking to
someone else, nor, while LittleBot listens to one voice only (littlebot/audio/ears/one_voice.py), anybody else. A stop
word stops it all the same, whoever says it, also a child or somebody across the room: :meth:`TalkOver.stop_now`. And
whoever says LittleBot's name is talking with it from then on: :meth:`TalkOver.meant`.

Whoever owns the voice may want more than a person: *words* (:attr:`TalkOverSettings.through`). Then the second step
only tells it, and the voice talks on, softer, until the owner has decided (:meth:`TalkOver.release`).

The signs are added up as evidence: a moment that is probably a person counts a little, a clear one a lot, one
without anybody takes it away again. Only what is said *over* the voice counts: the last words of a question aren't
talking over the answer, however quickly it comes. And when the voice was stopped by mistake, by somebody humming for
example, the same sound doesn't stop it again, and for a while it takes longer to (:data:`TalkOver.HARDER`).

Pure logic: no audio devices, no clock of its own.
"""

from __future__ import annotations

import collections
import math
from dataclasses import dataclass, field

import numpy as np

HOP_S = 0.01
CLEAR, DUCKED, HELD = "clear", "ducked", "held"
YOUNG_SHARE, YOUNG_LEAST = 0.67, 3  # a small child's voice: at least this share of its pitches is high, and so many
PITCHES = 100  # what somebody's pitch is judged by: every 20 ms of the last two seconds they were heard
FAINT = 0.2  # ... but nothing this much quieter than their loudest: there it may be an echo's pitch, not theirs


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
    through: bool = False  # sure of a person, the voice only gets softer: its owner decides, once it has their words


@dataclass
class Talk:
    """One stretch of somebody talking."""

    number: int
    onset: float
    last: float
    over: float = 0.0  # when they began to talk over LittleBot: `onset`, or when its voice began, if that was later
    speech: int = 0  # blocks of 10 ms in which a person was likely
    before: int = 0  # of them, before LittleBot's voice began
    surely: float = 0.0  # how likely, added up over them
    evidence: float = 0.0
    clear: int = 0  # of them, with LittleBot's voice turned down (or in one of its pauses)
    max_pitch_hz: float = 260.0
    pitches: collections.deque[tuple[float, float]] = field(
        default_factory=lambda: collections.deque(maxlen=PITCHES))  # (Hz, how loud it was there)
    level: float = 0.0  # RMS, near the loudest
    vetoed: str | None = None  # why this one doesn't stop the voice by talking (voice recognition)
    meant: bool = False  # they have said LittleBot's name: they do, whoever voice recognition takes them for
    theirs: bool | None = True  # it is the one LittleBot is talking with (None: can't tell yet)
    in_vain: bool = False  # the voice was stopped for this one, and nothing came of it
    grown_up: bool = False  # voice recognition: a grown-up LittleBot talks with
    name: str | None = None

    @property
    def speech_s(self) -> float:
        return self.speech * HOP_S

    @property
    def likely(self) -> float:
        """How likely a person was talking, on average over what sounded like one."""
        return self.surely / self.speech if self.speech else 0.0

    def _low_and_high(self) -> tuple[list[float], list[float]]:
        """The pitches heard where they were loud: a grown-up's, and the ones above."""
        clear = [hz for hz, level in self.pitches if level >= FAINT * self.level]
        return [hz for hz in clear if hz <= self.max_pitch_hz], [hz for hz in clear if hz > self.max_pitch_hz]

    @property
    def sounds_young(self) -> bool:
        """A small child's voice. A grown-up's is mistaken for a high one now and then, so it takes a clear majority."""
        if self.grown_up:
            return False
        low, high = self._low_and_high()
        return len(high) >= YOUNG_LEAST and len(high) >= YOUNG_SHARE * (len(low) + len(high))

    @property
    def pitch(self) -> float:
        """The usual pitch in Hz (0: nothing voiced)."""
        low, high = self._low_and_high()
        pitches = high if self.sounds_young else low or high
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
        # quickly towards quieter people, slowly towards louder ones: whoever sits further away is heard as well, also
        # after a child has talked into the microphone for an hour
        keep = 0.6 if level < self.level else 0.97
        self.level = math.exp(keep * math.log(self.level) + (1.0 - keep) * math.log(level))

    def least(self, quieter_db: float) -> float:
        return 0.0 if self.level is None else self.level * 10 ** (-quieter_db / 20.0)


class TalkOver:
    """``step(...)`` every 10 ms returns "duck", "back" or "hold" when something has to change, else None;
    :attr:`softer` (0..1) says how far down LittleBot's voice belongs. (With ``through``, "hold" doesn't make the
    :attr:`state` HELD; only a stop word does.)"""

    LEAST_LEVEL = 0.0012  # RMS: below this nobody is talking to LittleBot
    CHILD_DUCK_S = 0.6  # the voice stays down at most this long for a child's babble
    OWN_WORD_S, OWN_WORD_LIKELY = 0.18, 0.75  # a stop word the voice said itself: this much speech, this clearly
    CLEAREST = 4.0  # one block is worth at most this much (the logarithm of the odds)
    DOUBT = 1.0  # taken off every block: "perhaps" alone never adds up to somebody
    MOST = 14.0  # evidence for the first step is kept up to this, so it is over soon after they stop
    WEARY = 1.5  # after a false first sign the next one needs this much more ...
    WEARIEST = 6.0  # ... at most this
    WEARY_S = 45.0  # and it wears off in about this time
    WHO_S = 0.6  # after this much speech it stops for somebody it still can't tell from the one it is talking with
    BEGINS_S = 0.35  # silent for longer than this, the voice begins anew; shorter: a pause in what it says
    HARDER = 2.0  # stopped by mistake: the next one needs this many times more (speech and evidence) ...
    MISTAKES = 3  # ... and again after the next mistake, at most this often
    MISTAKE_S = 30.0  # one is forgiven after this long, all of them when somebody was understood

    def __init__(self, settings: TalkOverSettings | None = None, usual: UsualLevel | None = None) -> None:
        self.s = settings or TalkOverSettings()
        self.usual = usual or UsualLevel()
        self.recent: collections.deque[Talk] = collections.deque(maxlen=8)
        self.ducks = self.holds = 0
        self._count = 0
        self._mistakes = 0.0
        self.reset()

    def reset(self) -> None:
        self.state = CLEAR
        self.talk: Talk | None = None  # who is talking now
        self.stopped_by: Talk | None = None
        self.softer = 0.0
        self.evidence = 0.0
        self._at = 0.0
        self._peak = 0.0  # of it since the voice was turned down
        self._quiet = 0  # blocks without any since then
        self._no_duck: int | None = None  # the talk that has had its turned-down time already
        self._weary = 0.0
        self._silent = 10 ** 6  # blocks since LittleBot's voice was last heard

    # ---------------------------------------------------------------- every 10 ms
    def step(self, likely: float | None, level: float, at: float, *, voice_on: bool, turned_down: bool,
             pitch: float = 0.0, theirs: bool | None = True, since_s: float = 0.0) -> str | None:
        """``likely``: 0..1, a person is talking (None: can't tell at the moment); ``level``: how loud (RMS); ``at``:
        when (seconds); ``voice_on``: LittleBot's voice can be heard; ``turned_down``: and what is heard of it is the
        turned-down voice already; ``pitch``: of what is left without LittleBot's voice, in Hz (0: none). ``theirs``: it is
        the one LittleBot talks with, and has been for ``since_s`` (False: somebody else; None: can't tell yet)."""
        self._at = at
        if voice_on and self._silent * HOP_S > self.BEGINS_S:
            self._afresh()  # whoever was talking until now didn't talk over it
            self._no_duck = None
        self._silent = 0 if voice_on else self._silent + 1
        self._weary *= 1.0 - HOP_S / self.WEARY_S
        self._mistakes = max(0.0, self._mistakes - HOP_S / self.MISTAKE_S)
        if likely is None:  # whoever was talking may still be, and has to show it again afterwards
            self._afresh()
            if self.talk is not None:
                self.talk.last += HOP_S
            return None
        if level < self.LEAST_LEVEL:
            likely = min(likely, 0.02)
        if theirs and self.talk is not None and self.talk.theirs is False:
            self._joins_in(at, since_s)
        worth = self._worth(likely)
        talk = self._follow(likely, worth, level, at, voice_on, turned_down, pitch)
        if talk is not None:
            talk.theirs = theirs
        if level < self.usual.least(self.s.quieter_db):
            worth = min(worth, self._worth(0.0))  # far away: known, and heard if they say "stop", but no first sign
        self.evidence = min(self.MOST, max(0.0, self.evidence + worth))
        if not voice_on:
            return self._back()
        if self.state == HELD:
            return None
        if talk is not None and (talk.vetoed or theirs is False):
            return self._back()
        if self.stopped_by is not None:  # (`through`) the owner is waiting for their words
            self.state, self.softer = DUCKED, 1.0
            return None
        if talk is not None and self._is_sure(talk):
            self.state, self.stopped_by = DUCKED if self.s.through else HELD, talk
            self.softer = 1.0
            self.holds += self.state == HELD
            return "hold"
        return self._soften(talk)

    def _afresh(self) -> None:
        """What was heard until now doesn't count as talking over the voice (any more)."""
        self.evidence = 0.0
        if self.talk is not None:
            self.talk.before, self.talk.over = self.talk.speech, self._at
            self.talk.evidence, self.talk.clear = 0.0, 0

    def _joins_in(self, at: float, since_s: float) -> None:
        """Somebody else was talking until now; the one who counts has begun to, ``since_s`` ago."""
        self._over(self.talk)
        self._count += 1
        onset = at - since_s
        self.talk = Talk(self._count, onset=onset, last=at, over=onset, speech=round(since_s / HOP_S),
                         max_pitch_hz=self.s.max_pitch_hz)
        self.evidence = 0.0

    def _over(self, talk: Talk | None) -> None:
        self.talk = None
        if talk is not None:
            self.recent.append(talk)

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
                talk = self.talk = Talk(self._count, onset=at, last=at, over=at, max_pitch_hz=self.s.max_pitch_hz)
            talk.last = at
            talk.speech += 1
            talk.surely += likely
            talk.clear += turned_down or not voice_on
            talk.level = max(level, talk.level * 0.995)
            if pitch > 0:
                talk.pitches.append((pitch, level))
        elif talk is not None and at - talk.last > self.s.over_s:
            self._over(talk)
            return None
        if talk is not None:
            talk.evidence = max(0.0, talk.evidence + max(worth, -1.0))
        return self.talk

    def _is_sure(self, talk: Talk) -> bool:
        if talk.sounds_young or talk.in_vain or self.is_far(talk):
            return False
        if talk.theirs is None and talk.speech_s < self.WHO_S:
            return False
        harder = self.HARDER ** math.ceil(self._mistakes)
        need = self.s.speech_s * (0.7 if talk.grown_up else 1.0) * harder
        return ((talk.speech - talk.before) * HOP_S >= need - 1e-9 and talk.evidence >= self.s.sure * harder
                and talk.clear * HOP_S >= min(self.s.after_duck_s, need) - 1e-9)

    def is_far(self, talk: Talk) -> bool:
        """Far quieter than the people LittleBot talks with."""
        return talk.level < self.usual.least(self.s.quieter_db)

    # ---------------------------------------------------------------- from outside
    def stop_now(self, at: float, own: bool = False, highest_hz: float | None = None) -> Talk | None:
        """A stop word was heard in what was said at ``at``: the voice stops however short it was. None if nobody
        was talking then. ``own``: LittleBot's voice said that word itself lately, so it takes somebody who was
        clearly talking (what is left of an echo is never that clear for that long). ``highest_hz``: from a small
        child whose voice is higher than this, this word doesn't count."""
        for talk in self.talking_at(at):
            if own and (talk.speech_s < self.OWN_WORD_S or talk.likely < self.OWN_WORD_LIKELY):
                continue
            if highest_hz is not None and talk.sounds_young and talk.pitch > highest_hz:
                continue
            self.state, self.stopped_by, self.softer = HELD, talk, 1.0
            return talk
        return None

    def talking_at(self, at: float) -> list[Talk]:
        """Whoever was talking at ``at`` or just before, the latest first."""
        return [talk for talk in (self.talk, *reversed(self.recent)) if talk is not None
                and talk.onset - 0.3 <= at and talk.last >= at - 1.5]

    def meant(self, at: float) -> None:
        """Whoever was talking at ``at`` said LittleBot's name: what they say now is meant for it."""
        for talk in self.talking_at(at):
            talk.meant, talk.vetoed = True, None

    def judge(self, number: int, *, stops: bool, name: str | None = None, why: str = "") -> bool:
        """Voice recognition's answer about talk ``number``. True: the voice was stopped (with ``through``: is waiting
        for the words of) somebody it isn't talking with."""
        for talk in (self.talk, self.stopped_by, *self.recent):
            if talk is not None and talk.number == number:
                talk.name = name
                if stops:
                    talk.grown_up = True
                    return False
                if talk.meant:
                    return False
                talk.vetoed = why or "voice recognition"
                return self.stopped_by is talk
        return False

    def release(self, meant: bool | None = None) -> None:
        """The voice may go on, or what it still wanted to say was dropped. ``meant``: whoever stopped it was
        understood (True), or there was nobody who said anything (False)."""
        if meant:
            self._mistakes = 0.0
        elif meant is False and self.state == HELD:
            self._mistakes = min(float(self.MISTAKES), math.ceil(self._mistakes) + 1.0)
            if self.stopped_by is not None:
                self.stopped_by.in_vain = True
        self.state = CLEAR
        self.softer = 0.0
        self.stopped_by = None
        self._afresh()
        if self.talk is not None:
            self._no_duck = self.talk.number
