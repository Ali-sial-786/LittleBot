"""Who said what, as far as can be told.

One second of somebody's voice from across a room is little to know them by. LittleBot's ears and a voiceprint of that
second each take one person for another about one time in ten, and their mistakes come in rows: whom the ears take for
somebody else once, they take for somebody else all evening. Adding up such signs second by second only makes a mistake
more certain.

So the conversation is looked at as a whole. There are many ways it may have been: all of it was one person; the first
two sentences were theirs, then somebody else came in, and now it is them again; ... In each of these stories (:class:`Story`)
everybody has a voice of their own (:class:`Voice`), made of all they have said in it, and what is heard next fits one of
these voices more or less well, or none of them so far. The likeliest stories are kept (:data:`STORIES`), and a second was
theirs if it was in most of them. That way LittleBot gets to know everybody who talks and not only the one it is talking
with, and what comes later puts right what was taken wrongly before.

Two things are known of a second of talking (``partner.Part``): how the ears lead (whom they follow, or somebody else?),
and its voiceprint, if there is one. How the ears lead for one person is much the same all the time, whoever that is, and
is a part of their voice here: ears that keep saying "somebody else" about the very voice of the wake phrase are not
believed for long. The people on Who's who (:class:`~littlebot.voices.likeness.Saved`) count as well: a voice of this
conversation that is most likely Ali's is compared with Ali's saved voice too, and then nobody else's here is Ali's.

The numbers were tuned on 455 made-up conversations of 40 people in simulated rooms: nobody else there, somebody talking
after them, over them or all the time, the television on (docs/VOICES.md). Nothing here is kept: numbers, in memory, for as
long as the conversation lasts.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING

from littlebot.voices.likeness import KNOWN, Saved, Sketch

if TYPE_CHECKING:
    from littlebot.assistant.partner import Part

STORIES = 20  # so many of the likeliest are kept ...
UNLIKELY = 12.0  # ... and none that is less likely than the best one by so much (natural logarithm)
VOICES = 6  # they, and so many others less one; whoever comes after that is just somebody else

# Before a word of it was heard: whose is what is said next?
GOES_ON, GOES_ON_S = 0.37, 0.74  # whoever talked last goes on: so likely, and less the longer the pause ...
BOTH_GO_ON = 0.18  # ... if two talk at once now
AT_ONCE, AT_ONCE_S = (0.98, 0.94), 5.0  # ... and whoever has just said "Hey LittleBot": (nobody talked before, somebody did)
JOINS, JOINS_PARTS = (0.07, 0.8), 27.0  # if not: somebody else joins them (the same), less likely the longer nobody has
COMPANY = 0.5  # it isn't known whether anybody talked before
OTHERS = 0.68, 0.69  # others are there: it is one of them (the same) ...
SOMEBODY_NEW, MORE_NEW = (0.04, 0.1), 0.26  # ... and nobody who has said anything before (the same): the likelier the more of
# them there are already (the television), and the less the more they have said without anybody new among them (a family)

# What it sounds like. How well it fits a voice, by its voiceprint (likeness.odds, times VOICE), and by the ears. How the
# ears lead for a voice is of one of two kinds: most of those they follow they know well, and some hardly at all; and most of
# the others are nothing like it, and some are. For each kind: (how many voices are of it, how much the ears lead for them on
# average, and how much that differs from one voice to the next). Last: how much it differs from one second of a voice to
# the next.
VOICE, EVEN = 1.13, 0.18
EARS, EARS_FIRST = 0.42, 1.29  # what that is worth beside a voiceprint; ... as long as there is none of what was said
THEM = (0.81, 4.2, 2.5), (0.19, 0.15, 1.5), 2.7
OTHER = (0.57, -6.4, 1.7), (0.43, -3.0, 0.6), 1.5
BOTH_VOICE, BOTH_EARS, BOTH_EVEN = 0.47, 0.16, 2.5  # two at once: one of them is ... (the ears: how sure they hear them)
ALONE, ALONE_BOTH, ALONE_EVEN = 0.9, 0.2, 0.0  # the ears, when there are no voiceprints at all
FAMILY, FAMILY_HERE, FAMILY_NEW = 1.0, 0.8, 1.2  # a voice on Who's who: what the saved voice is worth, and theirs of this
# conversation; ... the saved one, when nothing was heard of them here yet
MOST = 12.0  # nothing is surer than this


class Voice:
    """What was heard of one person in this conversation (never changed: :meth:`plus` makes another one)."""

    __slots__ = ("sketch", "heard", "lead", "_is")

    def __init__(self, sketch: Sketch | None = None, heard: int = 0, lead: float = 0.0) -> None:
        self.sketch = sketch if sketch is not None else Sketch()
        self.heard, self.lead = heard, lead  # so many parts of it, and the ears' lead in them, added up
        self._is: tuple[Saved, tuple[float, ...], tuple[list[float], float]] | None = None

    def plus(self, part: Part) -> Voice:
        """... if they said that, too."""
        look, eared = part.look, part.eared and not part.short
        if look is None and not eared:
            return self
        sketch = self.sketch if look is None else self.sketch.plus(look.voiceprint, look.seconds)
        return Voice(sketch, self.heard + eared, self.lead + (part.mean_lead if eared else 0.0))

    def who(self, family: Saved, free: Sequence[float]) -> tuple[list[float], float]:
        """How likely it is each of the family's, and nobody's of them. ``free``: how likely each of them isn't somebody
        else here."""
        key = tuple(free)
        if self._is is None or self._is[0] is not family or self._is[1] != key:
            likely = [KNOWN / len(family) * f for f in free]
            new, v = 1.0 - KNOWN, self.sketch.voiceprint
            if v is not None:
                likely = [p * math.exp(min(30.0, x)) for p, x in zip(likely, family.odds(v, self.sketch.seconds))]
            total = sum(likely) + new
            self._is = family, key, ([p / total for p in likely], new / total)
        return self._is[2]


class Story:
    """One way it may have been."""

    __slots__ = ("weight", "voices", "last", "said", "theirs", "others")

    def __init__(self, weight: float, voices: tuple[Voice, ...], last: tuple[int, ...], said: tuple[bool, ...],
                 theirs: int, others: int) -> None:
        self.weight = weight  # how likely it is (natural logarithm)
        self.voices = voices  # everybody who said anything in it; the first is theirs, whose conversation it is
        self.last = last  # who talked last (two, if they talked at once; NOBODY: somebody of whom nothing is kept)
        self.said = said  # which of the parts that are still open were theirs
        self.theirs, self.others = theirs, others  # so many parts were, in all, and so many were said by one of the others


NOBODY = -1


class WhoSaid:
    """``tell(parts)``: how likely each of the parts that are still open was theirs; ``closed(part)``: nothing more will be
    known of the first of them."""

    def __init__(self, family: Saved | None = None, others: Sequence[Sketch] = (), *, voiceprints: bool = True) -> None:
        """``others``: voices of this conversation that aren't theirs. Without ``voiceprints`` the ears alone have to
        tell."""
        self.family = family if family is not None else Saved()
        self._knows = len(self.family) > 0
        self.company = COMPANY  # 0..1: people talked in the room before "Hey LittleBot"
        self.voiceprints = voiceprints
        self._stories = [Story(0.0, (Voice(), *(Voice(s) for s in others)), (0,), (), 0, len(others))]
        self._after: list[tuple[Part, object, list[Story]]] = []  # each of the open parts, as it was then: the stories with it
        self._begun = False  # somebody has talked

    # ------------------------------------------------------------ what is known of the voices
    def begins(self, voiceprint: object, seconds: float, *, isnt: Sketch | None = None) -> None:
        """That is their voice: a voiceprint of "Hey LittleBot". One of the others who sounds the same was them already, but
        not ``isnt``: that was seen better than by this voiceprint alone."""
        sketch = Sketch(voiceprint, seconds)  # type: ignore[arg-type]
        for s in self._stories:
            others = tuple(v for v in s.voices[1:]
                           if v.sketch is isnt or (v.sketch.odds(voiceprint, seconds) or 0.0) < 1.0)
            s.voices = (Voice(sketch, s.voices[0].heard, s.voices[0].lead), *others)
            s.last = (0,)
        self.forget()

    def has_begun(self) -> None:
        """They have talked already: whoever talks next isn't likelier them because it has just begun."""
        self._begun = True
        self.forget()

    def expects(self, company: float) -> None:
        """How likely (0..1) it is that there are others who may talk: they did just before "Hey LittleBot"."""
        self.company = max(0.0, min(1.0, company))
        self.forget()

    def knows(self, family: Saved) -> None:
        """The people on Who's who have changed."""
        self.family, self._knows = family, len(family) > 0
        self.forget()

    def forget(self) -> None:
        """What was worked out about the open parts."""
        for part, _, _ in self._after:
            part.fits = {}
        self._after = []

    @property
    def _best(self) -> Story:
        return max(self._after[-1][2] if self._after else self._stories, key=lambda s: s.weight)

    @property
    def voice(self) -> Sketch:
        """Their voice, as far as it is known."""
        return self._best.voices[0].sketch

    @property
    def others(self) -> list[Sketch]:
        """... and everybody else's."""
        return [v.sketch for v in self._best.voices[1:] if v.sketch.seconds > 0]

    @property
    def likely(self) -> float:
        """How likely it is that whoever talks next, after a while, is them."""
        stories = self._after[-1][2] if self._after else self._stories
        return sum(w * (1.0 - self._others(s)) for w, s in zip(_weights(stories), stories))

    def _others(self, s: Story) -> float:
        """How likely it is somebody else who talks next, whoever talked last."""
        if len(s.voices) > 1:
            return _between(OTHERS, self.company)
        return _between(JOINS, self.company) * JOINS_PARTS / (JOINS_PARTS + s.theirs)

    # ------------------------------------------------------------ the stories go on
    def tell(self, parts: Sequence[Part]) -> list[float]:
        """How likely each of ``parts`` (all that are open, in their order) was theirs, by everything heard so far."""
        stories, known = self._stories, True
        for i, part in enumerate(parts):
            if known and i < len(self._after) and self._after[i][0] is part and self._after[i][1] == part.version:
                stories = self._after[i][2]
                continue
            if known:
                known = False
                del self._after[i:]
            stories = self._go_on(stories, part)
            self._after.append((part, part.version, stories))
        del self._after[len(parts):]
        weights = _weights(stories)
        return [sum(w for w, s in zip(weights, stories) if s.said[i]) for i in range(len(parts))]

    def closed(self, part: Part) -> None:
        """What was said in ``part``, the first of the open ones, stays open in the stories, but nobody asks any more."""
        if not self._after or self._after[0][0] is not part:
            self.tell([part])
        (_, _, self._stories), *self._after = [(p, version, _first_closed(stories)) for p, version, stories in self._after]
        self._begun = self._begun or not part.blip

    def _go_on(self, stories: list[Story], part: Part) -> list[Story]:
        """Every story goes on in as many ways as there are people who may have said that."""
        ways: dict[object, Story] = {}
        if part.blip:  # (a cough, a word that the ears have cut off: whoever talked last)
            for s in stories:
                _add(ways, s.weight, s.voices, s.last, (*s.said, 0 in s.last), s.theirs, s.others)
            return _likeliest(ways)
        mixed, first = part.mixed, not self._begun and all(p.blip for p, _, _ in self._after)
        some_new = _between(SOMEBODY_NEW, self.company)
        if part.pause_s is None:  # another voice than before, as far as the ears can tell
            goes_on = 0.0
        elif first:
            goes_on = _between(AT_ONCE, self.company) * math.exp(-part.pause_s / AT_ONCE_S)
        else:
            goes_on = (BOTH_GO_ON if mixed else GOES_ON) * math.exp(-part.pause_s / GOES_ON_S)
        for s in stories:
            n, others = len(s.voices), self._others(s)
            new = others * min(1.0, (some_new + MORE_NEW * (n - 1)) / (some_new + max(s.others, n - 1)))
            each = (others - new) / (n - 1) if n > 1 else 0.0
            for k in range(n + 1):
                who = k if k < n else NOBODY
                usual = 1.0 - others if k == 0 else each if k < n else new
                p = (1.0 - goes_on) * usual + (goes_on / len(s.last) if who in s.last else 0.0)
                if p < 1e-9:
                    continue
                fits, voice = self._fits(s, k, part)
                if mixed:  # (somebody joined in, or both have gone on; nothing is learned about the voices)
                    voices, last = s.voices, s.last if who in s.last or k == n else (s.last[0], who)
                elif k < n:
                    voices, last = (*s.voices[:k], voice, *s.voices[k + 1:]), (k,)
                elif n < VOICES:
                    voices, last = (*s.voices, voice), (n,)
                else:
                    voices, last = s.voices, (NOBODY,)
                _add(ways, s.weight + math.log(p) + fits, voices, last, (*s.said, k == 0), s.theirs + (k == 0),
                     s.others + (0 < k < n or k == n and not mixed))
        return _likeliest(ways)

    def _fits(self, s: Story, k: int, part: Part) -> tuple[float, Voice]:
        """How well ``part`` fits the voice of number ``k`` (natural logarithm; one more than there are: nobody who has said
        anything so far), and what is known of that voice if it was theirs."""
        voice = s.voices[k] if k < len(s.voices) else _NEW
        key = voice, k == 0, s.voices[0] if k and self._knows else None
        got = part.fits.get(key)
        if got is None:
            got = part.fits[key] = self._how_well(voice, s.voices[0] if k else None, part), \
                voice if part.mixed else voice.plus(part)
        return got

    def _how_well(self, voice: Voice, them: Voice | None, part: Part) -> float:
        """``them``: whose conversation it is, if ``voice`` is somebody else's."""
        x = 0.0
        if part.look is not None:
            here = part.look.odds(voice.sketch)
            if self._knows:
                here = self._with_family(voice, them, part, here or 0.0)
            if here is not None:
                here = max(-MOST, min(MOST, here))
                x = BOTH_VOICE * here if part.mixed else VOICE * here + (EVEN if voice.sketch.seconds > 0 else 0.0)
        if not part.eared:
            return x
        if part.mixed:
            worth, even = (BOTH_EARS, BOTH_EVEN) if self.voiceprints else (ALONE_BOTH, ALONE_EVEN)
            return x + (worth * (part.mean_them - even) if them is None else 0.0)
        worth = ALONE if not self.voiceprints else EARS if part.look is not None else EARS_FIRST
        return x + worth * _leads(voice, them is None, part.mean_lead)

    def _with_family(self, voice: Voice, them: Voice | None, part: Part, here: float) -> float:
        """How well its voiceprint fits ``voice``, whoever of the family that may be. ``here``: how well it fits what was
        heard of that voice in this conversation."""
        saved = part.of_family(self.family)
        free = [1.0] * len(saved) if them is None else [1.0 - p for p in them.who(self.family, [1.0] * len(saved))[0]]
        who, new = voice.who(self.family, free)
        saved = [FAMILY * x + FAMILY_HERE * here for x in saved] if voice.sketch.seconds > 0 else \
            [FAMILY_NEW * x for x in saved]
        return math.log(sum(p * math.exp(min(MOST, x)) for p, x in zip(who, saved)) + new * math.exp(min(MOST, here)))


_NEW = Voice()


def _between(ends: tuple[float, float], x: float) -> float:
    return ends[0] + (ends[1] - ends[0]) * x


def _leads(voice: Voice, them: bool, lead: float) -> float:
    """How well it fits that the ears lead by ``lead``, by how they led for that voice before."""
    *kinds, varies = THEM if them else OTHER
    n, within, total, fits = voice.heard, varies ** 2, 0.0, 0.0
    for often, usual, differs in kinds:
        v = differs ** 2
        if n:
            mean, off = voice.lead / n, v + within / n
            often *= math.exp(-0.5 * (mean - usual) ** 2 / off) / math.sqrt(off)
            sure = 1.0 / v + n / within
            usual, v = (usual / v + voice.lead / within) / sure, 1.0 / sure
        v += within
        total += often
        fits += often * math.exp(-0.5 * (lead - usual) ** 2 / v) / math.sqrt(v)
    return math.log(max(1e-12, fits / max(1e-300, total)))


def _add(ways: dict[object, Story], weight: float, voices: tuple[Voice, ...], last: tuple[int, ...],
         said: tuple[bool, ...], theirs: int, others: int) -> None:
    """One more story; two that differ in nothing that will matter are one."""
    key = voices, last, said
    same = ways.get(key)
    if same is None:
        ways[key] = Story(weight, voices, last, said, theirs, others)
    elif weight > same.weight:
        same.weight = weight + math.log1p(math.exp(same.weight - weight))
        same.theirs, same.others = theirs, others
    else:
        same.weight += math.log1p(math.exp(weight - same.weight))


def _first_closed(stories: list[Story]) -> list[Story]:
    """Stories that differ only in whose the first of the open parts was are one."""
    ways: dict[object, Story] = {}
    for s in stories:
        _add(ways, s.weight, s.voices, s.last, s.said[1:], s.theirs, s.others)
    return _likeliest(ways)


def _likeliest(ways: dict[object, Story]) -> list[Story]:
    stories = sorted(ways.values(), key=lambda s: -s.weight)[:STORIES]
    best = stories[0].weight
    for s in stories:
        s.weight -= best
    return [s for s in stories if s.weight >= -UNLIKELY]


def _weights(stories: list[Story]) -> list[float]:
    best = max(s.weight for s in stories)
    each = [math.exp(s.weight - best) for s in stories]
    total = sum(each)
    return [x / total for x in each]


__all__ = ["NOBODY", "Story", "Voice", "WhoSaid"]
