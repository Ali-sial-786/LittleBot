"""Whose conversation it is.

Several people talk in a living room, and LittleBot is talking with one of them: whoever said "Hey LittleBot". Two
things tell that voice from the others:

* **its ears** (littlebot/audio/ears/follow.py) know it from the wake phrase and say fifty times a second whether it is
  the one talking. That is quick and works while several people talk at once, but now and then they take one voice for
  another;
* **voiceprints** (littlebot/voices/, when "Recognise family voices" is on) need about a second of talking, and make
  mistakes of their own.

:class:`Partner` puts the two together. What the microphone hears is cut into parts: a second of talking each, or less
when they stop or another voice takes over. Each gets a voiceprint, and what came just before it counts as well: whoever
talks now is most likely whoever talked a moment ago. A part that is surely theirs goes to speech-to-text while it is
still being said. Any other is kept back until it is clear whose it is, and then handed over at once and whole, or not at
all: silence takes its place, so their turn is over when *they* stop talking, whoever goes on. Speech-to-text takes sound
faster than it is said, and the end of a sentence is decided in the pause it takes to notice that it was one, so nobody
has to wait for it.

Whoever it is with is easily lost and hard to get back: LittleBot would seem deaf. So in doubt it was them. How much
doubt that takes depends on who is there: nobody else in the room, and every word is theirs, however odd one of them
sounds; the television on, and only half of what is heard. LittleBot can't see that, but it notices
(:attr:`Partner.company`): every part that sounded like somebody else makes company more likely, every one that sounded
like them less.

No clock, no threads, and nothing is kept: the sound of the last seconds, and numbers, in memory, for this conversation.
"""

from __future__ import annotations

import collections
import math
from collections.abc import Callable, Sequence

import numpy as np

from littlebot.voices.likeness import Saved, Sketch, chance

STEP_S = 0.02  # what hear() is given at a time
STEP = 320  # ... in samples
TALKING = 0.5  # the ears: somebody is talking, from this likelihood on
PART_S = 1.0  # so much talking makes a part
PAUSE_S = 0.4  # nobody for so long: it is over before that
ASK_PAUSE_S = 0.2  # they seem to have stopped: whose it was is wanted now
LEAST_S = 0.55  # less talking than this has no voiceprint
WAIT_S = 1.0  # a voiceprint that isn't there after this long comes too late
KEEP_S = 12.0  # of the microphone
EARS_MOST = 6.0  # the ears are never surer than this of a moment (odds, natural logarithm)
TURNS, TURNS_S, LOOKS_BACK_S = 1.5, 0.16, 0.24  # another voice: the ears lead the other way by so much for so long
# What each of the signs is worth, together: a logistic regression over 3,000 parts of conversations in which it was known
# who talked. Its result is odds again: 0 nothing either way, 3 twenty to one for them.
EARS, EARS_MIXED = 0.45, 0.1  # what the ears think, on average; where they heard two voices at once
VOICE, OTHERS, EVEN = 0.65, -1.0, 0.45  # how well its voiceprint fits them, and somebody else (_fits)
NEW = 0.4  # somebody else is nobody LittleBot knows
EARS_ALONE, EVEN_ALONE = 0.55, 0.3  # without a voiceprint
FOLLOWS, FOLLOWS_S = 0.5, 0.6  # whoever talked a moment ago talks on: so likely, and less the longer the pause
JOINED, LEFT = 0.0, 0.0  # ... if somebody else joins in, or one of two stops: so much of that
AT_ONCE, AT_ONCE_S = 0.8, 2.5  # ... and whoever has just said "Hey LittleBot"
COMPANY, COMPANY_LEAST, COMPANY_MOST = 0.25, 0.1, 0.98  # somebody else is around: at the beginning, at least, at most
OTHERS_TALK = 0.5  # ... and then so much of the talking is theirs
SURE = 2.5  # odds from which on it is handed over while it is being said
SURELY_NOT = -4.0  # ... and from which on it needn't be kept
IN_DOUBT = -1.0  # all is known of it: from here on it is theirs
DOUBT_S = 4.0  # as long as somebody talks on, it stays open for so long at most whose words those were
MUFFLED = 0.0  # below this the ears took it for somebody else's, and have left hardly anything of it: all of it, then
LEARN, LEARN_LEAST_S = 3.0, 0.8  # odds from which on a part tells more about their voice ...
LEARN_EARS, LEARN_VOICE = 1.0, 1.0  # ... if the ears and the voiceprint agree about it


class Step:
    """20 ms of the microphone."""

    __slots__ = ("room", "voice", "lead", "alone", "part")

    def __init__(self, room: np.ndarray, them: float, others: float | None) -> None:
        self.room = room  # all that was heard (16 kHz float32) ...
        self.voice: np.ndarray | None = None  # ... and what the one voice said of it; None: not for speech-to-text
        self.lead: float | None = None  # the ears' odds that it was them who talked; None: nobody did
        self.alone = others is None or min(them, others) < TALKING  # nobody else at the same time
        self.part: Part | None = None
        if others is None:
            self.lead = 0.0 if them >= TALKING else None
        elif max(them, others) >= TALKING:
            self.lead = max(-EARS_MOST, min(EARS_MOST, _logit(them) - _logit(others)))


class Part:
    """A second of talking, or less: one voice, as far as the ears can tell."""

    def __init__(self, first: int, usual: float, before: Part | None = None, follows: float = 0.0) -> None:
        self.first = first  # the number of its first step
        self.steps: list[Step] = []
        self.usual = usual  # how likely it was them before a word of it was heard ...
        self.before, self.follows = before, follows  # ... and how much the part before it says about that
        self.talk = self.quiet = 0  # steps of talking; steps since the last of them
        self.alone = 0  # steps of one voice alone
        self.lead = 0.0  # the ears' odds, added up
        self.over = False
        self.asked = 0  # the last voiceprint was asked for after so many steps of talking
        self.waits = 0  # it is being made, for so many steps already
        self.voiceprint: np.ndarray | None = None
        self.seconds = 0.0  # of talking behind it
        self.sign: float | None = None  # what the ears and the voiceprint say together (odds)
        self.after = 0.0  # ... and what was said after it (odds)
        self.theirs: bool | None = None  # what became of it: speech-to-text has it, or silence; None: kept back
        self.final: tuple[float, float] | None = None  # so_far and odds, once nothing more will be known

    @property
    def talk_s(self) -> float:
        return self.talk * STEP_S

    @property
    def mean_lead(self) -> float:
        return self.lead / max(1, self.talk)

    @property
    def evidence(self) -> float:
        """What its sound says: them (above 0) or somebody else?"""
        if self.sign is not None:
            return self.sign
        return EARS_ALONE * self.mean_lead + EVEN_ALONE

    @property
    def so_far(self) -> float:
        """The odds that it is them, by everything up to its end."""
        if self.final is not None:
            return self.final[0]
        p = self.usual
        if self.before is not None:
            stays, comes = self._goes_on()
            p = comes + (stays - comes) * chance(self.before.so_far)
        return _logit(p) + self.evidence

    def _goes_on(self) -> tuple[float, float]:
        """How likely it was them before a word of it was heard: if the part before it was them, and if it wasn't. (Two
        voices at once: one more has joined in, which says little about whose the first one was.)"""
        p, follows, mixed = self.usual, self.follows, self.mixed
        joined = mixed and self.before is not None and not self.before.mixed
        left = not mixed and self.before is not None and self.before.mixed
        return p + (1.0 - p) * follows * (LEFT if left else 1.0), p * (1.0 - follows * (JOINED if joined else 1.0))

    @property
    def odds(self) -> float:
        """That it is them, all things considered."""
        return self.final[1] if self.final is not None else self.so_far + self.after

    @property
    def mixed(self) -> bool:
        """The ears heard two voices at once in most of it."""
        return self.alone * STEP_S < min(LEAST_S, 0.6 * self.talk_s)

    def sound(self) -> np.ndarray:
        """What it takes for a voiceprint: where one voice talked, and nobody else as well, if there is enough of that (16
        kHz float32)."""
        mixed = self.mixed
        talk = [s.room for s in self.steps if s.lead is not None and (mixed or s.alone)]
        return np.concatenate(talk) if talk else np.zeros(0, dtype=np.float32)

    def looks_back(self) -> float:
        """How much more likely it, and what came after it, make it that the part before it was them (odds)."""
        stays, comes = self._goes_on()
        e = math.exp(max(-20.0, min(20.0, self.evidence + self.after)))
        return math.log((stays * e + 1.0 - stays) / (comes * e + 1.0 - comes))

    def add(self, step: Step) -> None:
        step.part = self
        self.steps.append(step)
        if step.lead is None:
            self.quiet += 1
        else:
            self.talk, self.quiet, self.lead = self.talk + 1, 0, self.lead + step.lead
            self.alone += step.alone
            if self.theirs is False:  # it goes on after all: whose it is has to be seen again
                self.theirs = None

    def give_back(self, n: int) -> list[Step]:
        """The last ``n`` steps weren't part of it after all."""
        steps, self.steps = self.steps, []
        self.talk = self.quiet = self.alone = 0
        self.lead = 0.0
        for step in steps[:-n]:
            self.add(step)
        return steps[-n:]


class Partner:
    """``hear(...)`` every 20 ms, then ``take()`` for what speech-to-text gets now. ``hear`` returns a :class:`Part` when a
    voiceprint of it is wanted (``part.sound()``); ``judged(part, voiceprint, seconds)`` brings it. ``turn_ended()``: what
    the turn that has just ended was made of."""

    def __init__(self, others: Sequence[Sketch] = (), family: Saved | None = None) -> None:
        """``others``: voices of this conversation that aren't theirs; ``family``: the ones LittleBot knows from before."""
        self.voice = Sketch()
        self.others = list(others)
        self.family = family if family is not None else Saved()
        self._is: tuple[list[float], float] = [0.0] * len(self.family), 1.0  # how likely they are each of the family,
        # ... and nobody of them
        self.on_learned: Callable[[Part], None] | None = None  # that part told more about their voice
        self.theirs_s = self.others_s = 0.0  # seconds of talking so far that were theirs, and weren't
        self._steps: collections.deque[Step] = collections.deque(maxlen=round(KEEP_S / STEP_S))
        self._number = 0  # of the last step
        self._next = 1  # the first one take() hasn't handed over
        self._given = 0  # the last one of theirs it has
        self.company = COMPANY  # how likely it is that somebody else is around
        self.now: Part | None = None  # somebody is talking
        self._last: tuple[Part, int] | None = None  # the last part, and the number of its last step of talking
        self._open: list[Part] = []  # parts of which more may be known soon
        self._other_way = 0  # steps for which the ears have led the other way
        self._lead = 0.0  # what they think, over the last 0.1 s
        self.turn: list[Part] = []  # what speech-to-text got since the last turn ended

    def know(self, voiceprint: np.ndarray, seconds: float) -> None:
        """This is all that is known of their voice: "Hey LittleBot", as a voiceprint of so many seconds."""
        self.others = [o for o in self.others if (o.odds(voiceprint, seconds) or 0.0) < 1.0]  # (it was them)
        self.voice = Sketch()
        self._learn(voiceprint, seconds)

    def go_on_from(self, before: Partner, seconds: float) -> None:
        """They have taken the conversation over from ``before`` by saying "Hey LittleBot", ``seconds`` ago, and may have
        said more in the same breath."""
        for step in list(before._steps)[-round(seconds / STEP_S):]:
            self.hear(step.room, float(step.lead is not None), 0.0, step.room)

    @property
    def known(self) -> bool:
        """There is a voiceprint of theirs."""
        return self.voice.seconds > 0

    @property
    def likely(self) -> float:
        """The odds that whoever talks next is them, before a word of it was heard."""
        return _logit(1.0 - self.company * OTHERS_TALK)

    @property
    def undecided_s(self) -> float:
        """How long ago the first of what is kept back was heard, because it isn't clear yet whose it is (0: nothing is)."""
        return (self._number - self._next + 1) * STEP_S

    def talks_on(self, part: Part) -> bool:
        """Whoever said that is still talking, as far as the ears can tell."""
        now = self.now or (self._last[0] if self._last is not None else None)
        return now is not None and not now.quiet and (now is part or now.before is part and now.follows > 0)

    # ------------------------------------------------------------ every 20 ms
    def hear(self, room: np.ndarray, them: float, others: float | None, voice: np.ndarray | None = None) -> Part | None:
        """20 ms of the room (16 kHz float32) and what the ears think of it: how likely they talk, and somebody else (None:
        ``them`` is how likely anybody does). ``voice``: what the one voice said of it, if the microphone is meant for
        speech-to-text now (None: LittleBot is talking, and nobody has cut in); longer than 20 ms: also what was heard just
        before is. -> a part of which a voiceprint is wanted now."""
        self._number += 1
        step = Step(room, them, others)
        self._steps.append(step)
        self._meant(voice)
        due = None
        if step.lead is not None:
            due = self._talking(step)
        elif self.now is not None:
            self.now.add(step)
            if self.now.quiet * STEP_S >= PAUSE_S:
                self._end(self.now)
        for part in self._open:
            if part.waits:
                part.waits += 1
                if part.waits * STEP_S > WAIT_S:
                    part.waits = 0
        self._settle()
        return due or next((p for p in self._open if self._wants(p)), None)

    def _meant(self, voice: np.ndarray | None) -> None:
        if voice is None or not len(voice):
            return
        n = min(len(voice) // STEP, len(self._steps))
        for i in range(n):
            end = len(voice) - i * STEP
            self._steps[-1 - i].voice = voice[end - STEP:end]
        if n > 1:  # they talked over LittleBot's voice, and are heard from their first word on
            self._next = min(self._next, self._number - n + 1)

    def _talking(self, step: Step) -> Part | None:
        assert step.lead is not None
        part = self.now
        if part is None:
            part = self._begin_part(self._number)
        self._lead += 0.2 * (max(-4.0, min(4.0, step.lead)) - self._lead)
        part.add(step)
        side = part.mean_lead if part.talk_s >= TURNS_S else 0.0
        turned = abs(self._lead) >= TURNS and self._lead * side < 0
        self._other_way = self._other_way + 1 if turned else 0
        if self._other_way * STEP_S >= TURNS_S and len(part.steps) * STEP_S > LOOKS_BACK_S + TURNS_S:
            back = part.give_back(round(LOOKS_BACK_S / STEP_S))  # another voice: it began a moment ago
            self._end(part)
            self._other_way = 0
            new = self._begin_part(self._number - len(back) + 1, turned=True)
            for s in back:
                new.add(s)
        elif part.talk_s >= PART_S:
            self._end(part)
        return None

    def _begin_part(self, first: int, turned: bool = False) -> Part:
        usual = 1.0 - self.company * OTHERS_TALK
        before, follows = None, 0.0
        if self._last is not None:
            before, last = self._last
            follows = 0.0 if turned else FOLLOWS * math.exp(-max(0, first - last - 1) * STEP_S / FOLLOWS_S)
        elif self._number * STEP_S <= AT_ONCE_S:
            usual += (1.0 - usual) * AT_ONCE
        if not turned:
            self._lead, self._other_way = 0.0, 0
        self.now = part = Part(first, usual, before, follows)
        self._open.append(part)
        return part

    def _end(self, part: Part) -> None:
        part.over, self.now = True, None
        self._last = part, part.first + len(part.steps) - 1 - part.quiet

    # ------------------------------------------------------------ whose it is
    def _wants(self, part: Part) -> bool:
        """A voiceprint of it is wanted now (and is on its way from here on)."""
        if part.waits or part.talk_s < LEAST_S or part.talk == part.asked:
            return False
        if not part.over and (part.theirs is not None or part.quiet * STEP_S < ASK_PAUSE_S):
            return False
        part.asked, part.waits = part.talk, 1
        return True

    def judged(self, part: Part, voiceprint: np.ndarray | None, seconds: float) -> Part | None:
        """The voiceprint of ``seconds`` of ``part`` (None: there wasn't enough of one voice in it). -> a part of which
        another one is wanted now."""
        part.waits = 0
        if part.final is None and voiceprint is not None:
            part.voiceprint, part.seconds = voiceprint, seconds
            part.sign = self._sign(part)
        self._settle()
        return next((p for p in self._open if self._wants(p)), None)

    def _learn(self, voiceprint: np.ndarray, seconds: float) -> None:
        self.voice.add(voiceprint, seconds)
        self.know_family(self.family)

    def know_family(self, family: Saved) -> None:
        """The voices LittleBot knows from before: they may be one of them, and so may everybody else in the room."""
        self.family = family
        mine = self.voice.voiceprint
        self._is = family.tell(mine, self.voice.seconds) if mine is not None else ([0.0] * len(family), 1.0)

    def _sign(self, part: Part) -> float | None:
        theirs = self.voice.odds(part.voiceprint, part.seconds)
        if theirs is None or part.voiceprint is None:
            return None
        them, others = self._fits(part.voiceprint, part.seconds, theirs)
        return (EARS_MIXED if part.mixed else EARS) * part.mean_lead + VOICE * them + OTHERS * others + EVEN

    def _fits(self, voiceprint: np.ndarray, seconds: float, theirs: float) -> tuple[float, float]:
        """How well a voiceprint fits them, and somebody else (odds against a voice nobody has heard before). It is theirs if
        it is like what was heard of them (``theirs``), or like the voice of whoever they most likely are; the more it is
        like somebody else's of the family, or of this conversation, the less."""
        family = [_fair(x) for x in self.family.odds(voiceprint, seconds)]
        who, new = self._is
        them = sum(p * math.exp(x) for p, x in zip(who, family)) + new * math.exp(_fair(theirs))
        others = [(1.0 - p, x) for p, x in zip(who, family)]
        others += [(1.0, _fair(x)) for o in self.others if (x := o.odds(voiceprint, seconds)) is not None]
        total = sum(p for p, _ in others)
        like = sum(p * math.exp(x) for p, x in others) / total if total > 1e-6 else 1.0
        return math.log(them), math.log(NEW + (1.0 - NEW) * like)

    def _settle(self) -> None:
        """Decide what can be decided. As long as somebody talks on, what isn't clear can wait: more of it will tell."""
        after = 0.0
        for part in reversed(self._open):
            part.after = after
            after = part.looks_back()
        now = self.now
        pause = now is None or now.quiet * STEP_S >= ASK_PAUSE_S
        known = pause and not any(p.waits or p.talk_s >= LEAST_S and p.talk != p.asked for p in self._open)
        for part in list(self._open):
            odds = part.odds
            enough = known or (self._number - part.first) * STEP_S >= DOUBT_S and part.over and not part.waits
            if part.theirs is not True and (odds >= SURE or enough and odds >= IN_DOUBT):
                self._hand_over(part)
            elif part.theirs is None and (odds <= SURELY_NOT or enough):
                part.theirs = False
        while self._open and self._open[0].over and not self._open[0].waits and (
                known and now is None or (self._number - self._open[0].first) * STEP_S >= DOUBT_S):
            self._close(self._open[0])

    def _hand_over(self, part: Part) -> None:
        if self._given < part.first:  # (there may have been silence in its place)
            self._next = min(self._next, part.first)
        part.theirs = True
        self.turn.append(part)

    def _close(self, part: Part) -> None:
        """Nothing more will be known of it. Was somebody else around? And what does it say about the voices?"""
        self._open.remove(part)
        sign = part.evidence
        part.final, part.before = (part.so_far, part.odds), None
        if part.theirs:
            self.theirs_s += part.talk_s
        else:
            self.others_s += part.talk_s
        fits = (1.0 - OTHERS_TALK) + OTHERS_TALK * math.exp(min(20.0, -sign))  # how well it fits if they aren't alone
        c = self.company * fits
        self.company = min(COMPANY_MOST, max(COMPANY_LEAST, c / (c + 1.0 - self.company)))
        v, part.voiceprint = part.voiceprint, None
        if v is None or part.seconds < LEARN_LEAST_S:
            return
        if part.odds >= LEARN and part.mean_lead >= LEARN_EARS and (self.voice.odds(v, part.seconds) or 0) >= LEARN_VOICE:
            self._learn(v, part.seconds)
            if self.on_learned is not None:
                self.on_learned(part)

    def believe(self) -> None:
        """All that is kept back is theirs."""
        for part in self._open:
            if part.theirs is None:
                self._hand_over(part)

    # ------------------------------------------------------------ what speech-to-text gets
    def take(self) -> tuple[np.ndarray, bool]:
        """All that was decided since the last time (16 kHz float32): their words, and silence for everything else. ->
        (that, whether there are any words of theirs in it)."""
        out: list[np.ndarray] = []
        given = self._given
        first = self._number - len(self._steps) + 1
        self._next = max(self._next, first)
        while self._next <= self._number:
            step = self._steps[self._next - first]
            part = step.part
            if part is not None and part.theirs is None:
                break
            if step.voice is None or part is not None and not part.theirs:
                out.append(_SILENCE)
            else:
                out.append(step.room if part is not None and part.mean_lead < MUFFLED else step.voice)
                if step.lead is not None:
                    self._given = self._next
            self._next += 1
        return np.concatenate(out) if out else _SILENCE[:0], self._given > given

    # ------------------------------------------------------------ turns
    def turn_ended(self) -> list[Part]:
        """What the turn that has just ended was made of."""
        turn, self.turn = self.turn, [p for p in self.turn if not p.over]
        return turn


def was_theirs(turn: Sequence[Part]) -> bool:
    """That turn was (partly) theirs: always, unless all of it was somebody else."""
    return any(p.odds >= IN_DOUBT for p in turn) or not turn


_SILENCE = np.zeros(STEP, dtype=np.float32)


def _fair(odds: float) -> float:
    return min(12.0, max(-12.0, odds))


def _logit(p: float) -> float:
    p = min(0.998, max(0.002, p))
    return math.log(p / (1.0 - p))


__all__ = ["PAUSE_S", "STEP", "STEP_S", "Part", "Partner", "was_theirs"]
