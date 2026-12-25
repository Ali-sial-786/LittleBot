"""Whose conversation it is.

Several people talk in a living room, and LittleBot is talking with one of them: whoever said "Hey LittleBot". Two
things tell that voice from the others:

* **its ears** (littlebot/audio/ears/follow.py) know it from the wake phrase and say fifty times a second whether it is
  the one talking. That is quick and works while several people talk at once, but now and then they take one voice for
  another;
* **voiceprints** (littlebot/voices/, when "Recognise family voices" is on) need about a second of talking, and make
  mistakes of their own.

:class:`Partner` puts the two together. What the microphone hears is cut into parts: a second of talking each, or less
when they stop or another voice takes over. Each gets a voiceprint, and whose it was is seen from all that was said in the
conversation so far, and what comes next (:class:`~littlebot.assistant.who_said.WhoSaid`). The first second somebody talks is
kept back until its voiceprint is there, and as long as it isn't clear whose it is. If it was theirs, it is handed over at
once and whole, and so is what they go on to say, while they say it. If not, silence takes its place, so their turn is over
when *they* stop talking, whoever goes on. Speech-to-text takes sound faster than it is said, and the end of a sentence is
decided in the pause it takes to notice that it was one, so nobody has to wait for it. (A GPT-Live call can't take it any
faster: there only what isn't clear is kept back.)

Whoever it is with is easily lost and hard to get back: LittleBot would seem deaf. So in doubt it was them.

No clock, no threads, and nothing is kept: the sound of the last seconds, and numbers, in memory, for this conversation.
"""

from __future__ import annotations

import collections
import math
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from littlebot.assistant.who_said import WhoSaid
from littlebot.voices.likeness import Look, Saved, Sketch

STEP_S = 0.02  # what hear() is given at a time
STEP = 320  # ... in samples
TALKING = 0.5  # the ears: somebody is talking, from this likelihood on
PART_S = 1.0  # so much talking makes a part
PAUSE_S = 0.4  # nobody for so long: it is over before that
ASK_PAUSE_S = 0.2  # they seem to have stopped: whose it was is wanted now
LEAST_S = 0.55  # less talking than this has no voiceprint ...
BLIP_S = 0.2  # ... and less than this isn't looked at at all
WAIT_S = 1.0  # a voiceprint that isn't there after this long comes too late
KEEP_S = 12.0  # of the microphone
EARS_MOST = 6.0  # the ears are never surer than this of a moment (odds, natural logarithm)
TURNS, TURNS_S, LOOKS_BACK_S = 1.5, 0.16, 0.24  # another voice: the ears lead the other way by so much for so long
AGAIN = 5  # it is looked at again after so many more steps of talking
SURE = 0.55  # odds (natural logarithm: a little likelier than not) from which on it is handed over
SURE_AT_ONCE = 5.0  # ... without its voiceprint, by the ears alone, where waiting for that would make the answer come later
SURELY_NOT = -4.0  # ... and from which on it needn't be kept
IN_DOUBT = -2.8  # all is known of it, and it was somebody else unless it is this likely (one to sixteen) that it was them
DOUBT_S = 4.0  # as long as somebody talks on, it stays open for so long at most whose words those were
MUFFLED = 0.0  # below this the ears took it for somebody else's, and have left hardly anything of it: all of it, then
COMPANY = 0.25, 0.6  # somebody talked for less of the time before "Hey LittleBot" than that: there is no company; for more:
# there is, and they may talk on
LEARN, LEARN_LEAST_S = 3.0, 0.8  # odds from which on the ears learn from a part how their voice sounds, and how much it
# takes


class Step:
    """20 ms of the microphone."""

    __slots__ = ("room", "voice", "them", "lead", "alone", "part")

    def __init__(self, room: np.ndarray, them: float, others: float | None) -> None:
        self.room = room  # all that was heard (16 kHz float32) ...
        self.voice: np.ndarray | None = None  # ... and what the one voice said of it; None: not for speech-to-text
        self.them = _logit(them)  # the ears' odds that they talked ...
        self.lead: float | None = None  # ... and that it was them rather than somebody else; None: nobody talked
        self.alone = others is None or min(them, others) < TALKING  # nobody else at the same time
        self.part: Part | None = None
        if others is None:
            self.lead = 0.0 if them >= TALKING else None
        elif max(them, others) >= TALKING:
            self.lead = max(-EARS_MOST, min(EARS_MOST, _logit(them) - _logit(others)))


class Part:
    """A second of talking, or less: one voice, as far as the ears can tell."""

    def __init__(self, first: int, pause_s: float | None, eared: bool) -> None:
        self.first = first  # the number of its first step
        self.steps: list[Step] = []
        self.pause_s = pause_s  # since somebody talked last; None: another voice took over
        self.eared = eared  # the ears tell the voices apart
        self.talk = self.quiet = 0  # steps of talking; steps since the last of them
        self.alone = 0  # steps of one voice alone
        self.lead = self.them = 0.0  # the ears' odds, added up
        self.over = False
        self.asked = 0  # the last voiceprint was asked for after so many steps of talking
        self.waits = 0  # it is being made, for so many steps already
        self.look: Look | None = None  # its voiceprint
        self.odds = 0.0  # that it is them, all things considered (natural logarithm)
        self.theirs: bool | None = None  # what became of it: speech-to-text has it, or silence; None: kept back
        self.fits: dict[Any, Any] = {}  # (WhoSaid's: how well it fits the voices of this conversation ...
        self._fits_of: object = None  # ... for this version of it)
        self._family: tuple[Saved, Look, list[float]] | None = None

    @property
    def talk_s(self) -> float:
        return self.talk * STEP_S

    @property
    def mean_lead(self) -> float:
        return self.lead / max(1, self.talk)

    @property
    def mean_them(self) -> float:
        return self.them / max(1, self.talk)

    @property
    def short(self) -> bool:
        """Too little for a voiceprint."""
        return self.talk_s < LEAST_S

    @property
    def blip(self) -> bool:
        """So short that it says nothing at all."""
        return self.talk_s < BLIP_S

    @property
    def mixed(self) -> bool:
        """The ears heard two voices at once in most of it."""
        return self.alone * STEP_S < min(LEAST_S, 0.6 * self.talk_s)

    @property
    def version(self) -> object:
        """Changes when there is something new to know about it."""
        v = self.talk if self.over else self.talk // AGAIN, self.over, id(self.look)
        if v != self._fits_of:
            self._fits_of, self.fits = v, {}
        return v

    def of_family(self, family: Saved) -> list[float]:
        """How much its voiceprint is like each of the voices LittleBot knows from before (odds)."""
        if self.look is None:
            return [0.0] * len(family)
        if self._family is None or self._family[0] is not family or self._family[1] is not self.look:
            self._family = family, self.look, family.odds(self.look.voiceprint, self.look.seconds)
        return self._family[2]

    def sound(self) -> np.ndarray:
        """What it takes for a voiceprint: where one voice talked, and nobody else as well, if there is enough of that (16
        kHz float32)."""
        mixed = self.mixed
        talk = [s.room for s in self.steps if s.lead is not None and (mixed or s.alone)]
        return np.concatenate(talk) if talk else np.zeros(0, dtype=np.float32)

    def add(self, step: Step) -> None:
        step.part = self
        self.steps.append(step)
        if step.lead is None:
            self.quiet += 1
        else:
            self.talk, self.quiet = self.talk + 1, 0
            self.lead, self.them, self.alone = self.lead + step.lead, self.them + step.them, self.alone + step.alone
            if self.theirs is False:  # it goes on after all: whose it is has to be seen again
                self.theirs = None

    def give_back(self, n: int) -> list[Step]:
        """The last ``n`` steps weren't part of it after all."""
        steps, self.steps = self.steps, []
        self.talk = self.quiet = self.alone = 0
        self.lead = self.them = 0.0
        for step in steps[:-n]:
            self.add(step)
        return steps[-n:]


class Partner:
    """``hear(...)`` every 20 ms, then ``take()`` for what speech-to-text gets now. ``hear`` returns a :class:`Part` when a
    voiceprint of it is wanted (``part.sound()``); ``judged(part, voiceprint, seconds)`` brings it. ``turn_ended()``: what
    the turn that has just ended was made of."""

    def __init__(self, others: Sequence[Sketch] = (), family: Saved | None = None, *, voiceprints: bool = True,
                 bursts: bool = True) -> None:
        """``others``: voices of this conversation that aren't theirs; ``family``: the ones LittleBot knows from before.
        Without ``voiceprints`` the ears alone have to tell. ``bursts``: whoever listens takes what was kept back faster than
        it was said, so there is time to wait for a voiceprint."""
        self._who = WhoSaid(family, others, voiceprints=voiceprints)
        self._at_once = math.inf if bursts else SURE_AT_ONCE
        self.known = False  # there is a voiceprint of theirs
        self.anybody = False  # it is nobody's yet: whatever is said is handed over (whose it is, is worked out all the same)
        self.on_learned: Callable[[Part], None] | None = None  # that part told more about their voice
        self.theirs_s = self.others_s = 0.0  # seconds of talking so far that were theirs, and weren't
        self._steps: collections.deque[Step] = collections.deque(maxlen=round(KEEP_S / STEP_S))
        self._number = 0  # of the last step
        self._next = 1  # the first one take() hasn't handed over
        self._given = 0  # the last one of theirs it has
        self.now: Part | None = None  # somebody is talking
        self._eared = True  # the ears tell the voices apart
        self._last: tuple[Part, int] | None = None  # the last part, and the number of its last step of talking
        self._before: Part | None = None  # ... and the one before that
        self._seen: list[object] = []  # the open parts, as they were when they were looked at last
        self._open: list[Part] = []  # parts of which more may be known soon
        self._other_way = 0  # steps for which the ears have led the other way
        self._lead = 0.0  # what they think, over the last 0.1 s
        self.turn: list[Part] = []  # what speech-to-text got since the last turn ended

    def company(self, talked: float | None) -> None:
        """Somebody was talking in the room for so much (0..1) of the time just before "Hey LittleBot"; None: unknown."""
        if talked is not None:
            self._who.expects((talked - COMPANY[0]) / (COMPANY[1] - COMPANY[0]))

    def know(self, voiceprint: np.ndarray, seconds: float, *, isnt: Sketch | None = None) -> None:
        """This is their voice: "Hey LittleBot", as a voiceprint of so many seconds. ``isnt``: one of the other voices that
        surely isn't theirs, however much the two are alike."""
        self._who.begins(voiceprint, seconds, isnt=isnt)
        self.known = True

    def has_talked(self) -> None:
        """They have said something to LittleBot before this began."""
        self._who.has_begun()

    def know_family(self, family: Saved) -> None:
        """The voices LittleBot knows from before: they may be one of them, and so may everybody else in the room."""
        self._who.knows(family)

    def was(self, before: Partner) -> None:
        """It is the same person as ``before``, after all."""
        self._who, self.known = before._who, before.known
        self._who.forget()

    @property
    def voice(self) -> Sketch:
        """Their voice, as far as it is known."""
        return self._who.voice

    @property
    def others(self) -> list[Sketch]:
        """The voices of everybody else who has talked in this conversation."""
        return self._who.others

    def go_on_from(self, before: Partner, seconds: float) -> None:
        """They have taken the conversation over from ``before`` by saying "Hey LittleBot", ``seconds`` ago, and may have
        said more in the same breath."""
        for step in list(before._steps)[-round(seconds / STEP_S):]:
            self.hear(step.room, float(step.lead is not None), 0.0, step.room)

    @property
    def likely(self) -> float:
        """The odds that whoever talks next is them, before a word of it was heard."""
        return _logit(self._who.likely)

    @property
    def heard_s(self) -> float:
        """So much of the microphone was heard so far."""
        return self._number * STEP_S

    @property
    def undecided_s(self) -> float:
        """How long ago the first of what is kept back was heard, because it isn't clear yet whose it is (0: nothing is)."""
        return (self._number - self._next + 1) * STEP_S

    def talks_on(self, part: Part) -> bool:
        """Whoever said that is still talking, as far as the ears can tell."""
        now = self.now or (self._last[0] if self._last is not None else None)
        return now is not None and not now.quiet and (now is part or part is self._before and now.pause_s is not None)

    # ------------------------------------------------------------ every 20 ms
    def hear(self, room: np.ndarray, them: float, others: float | None, voice: np.ndarray | None = None) -> Part | None:
        """20 ms of the room (16 kHz float32) and what the ears think of it: how likely they talk, and somebody else (None:
        ``them`` is how likely anybody does). ``voice``: what the one voice said of it, if the microphone is meant for
        speech-to-text now (None: LittleBot is talking, and nobody has cut in); longer than 20 ms: also what was heard just
        before is. -> a part of which a voiceprint is wanted now."""
        self._number += 1
        self._eared = others is not None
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
        self._before, last = self._last if self._last is not None else (None, 0)
        pause = max(0, first - last - 1) * STEP_S
        if not turned:
            self._lead, self._other_way = 0.0, 0
        self.now = part = Part(first, None if turned else pause, self._eared)
        self._open.append(part)
        return part

    def _end(self, part: Part) -> None:
        part.over, self.now = True, None
        if not part.blip:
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
        if voiceprint is not None and part in self._open:
            part.look = Look(voiceprint, seconds)
        self._settle()
        return next((p for p in self._open if self._wants(p)), None)

    def _settle(self) -> None:
        """Decide what can be decided. As long as somebody talks on, what isn't clear can wait: more of it will tell."""
        if not self._open:
            return
        versions = [p.version for p in self._open]
        if versions != self._seen:
            self._seen = versions
            for part, likely in zip(self._open, self._who.tell(self._open)):
                part.odds = _logit(likely)
        now = self.now
        pause = now is None or now.quiet * STEP_S >= ASK_PAUSE_S
        known = pause and not any(p.waits or not p.short and p.talk != p.asked for p in self._open)
        for part in self._open:
            enough = known or (self._number - part.first) * STEP_S >= DOUBT_S and part.over and not part.waits
            odds = EARS_MOST if self.anybody else part.odds
            sure = SURE if self.anybody or not self._to_come(part) or self._goes_on(part) else self._at_once
            if part.theirs is not True and (odds >= sure and not part.blip or enough and odds >= IN_DOUBT):
                self._hand_over(part)
            elif part.theirs is None and (enough or odds <= SURELY_NOT and (part.over or not part.blip)):
                part.theirs = False  # (the first moment of somebody's talking says nothing yet about who it is)
        while self._open and self._open[0].over and not self._open[0].waits and (
                known and now is None or (self._number - self._open[0].first) * STEP_S >= DOUBT_S):
            self._close(self._open[0])

    def _to_come(self, part: Part) -> bool:
        """There is no voiceprint of it yet, and there will be one."""
        if part.look is not None or not self._who.voiceprints:
            return False
        return not part.over or not part.short and (part.waits > 0 or part.asked != part.talk)

    def _goes_on(self, part: Part) -> bool:
        """They were talking just before, by their voiceprint, and nobody else has begun since, as far as the ears can
        tell."""
        i = self._open.index(part)
        before = self._open[i - 1] if i else None
        return before is not None and before.look is not None and before.theirs is True and before.odds >= SURE \
            and part.pause_s is not None and part.pause_s < PAUSE_S

    def _hand_over(self, part: Part) -> None:
        if self._given < part.first:  # (there may have been silence in its place)
            self._next = min(self._next, part.first)
        part.theirs = True
        self.turn.append(part)

    def _close(self, part: Part) -> None:
        """Nothing more will be known of it."""
        self._open.remove(part)
        self._who.closed(part)
        if part.theirs:
            self.theirs_s += part.talk_s
        else:
            self.others_s += part.talk_s
        look, part.look, part.fits = part.look, None, {}
        if look is not None and look.seconds >= LEARN_LEAST_S and part.odds >= LEARN and not part.mixed \
                and self.on_learned is not None:
            self.on_learned(part)
        if not self.anybody:
            part.steps = []  # (whoever has it from now on is known by the sound of their first turn)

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


def was_theirs(turn: Sequence[Part], least: float = IN_DOUBT) -> bool:
    """That turn was (partly) theirs: always, unless all of it was somebody else. ``least``: the odds from which on a part
    of it counts as theirs."""
    return any(p.odds >= least for p in turn) or not turn


_SILENCE = np.zeros(STEP, dtype=np.float32)


def _logit(p: float) -> float:
    p = min(0.998, max(0.002, p))
    return math.log(p / (1.0 - p))


__all__ = ["PAUSE_S", "STEP", "STEP_S", "Part", "Partner", "was_theirs"]
