"""What it says when two voiceprints look alike.

A voiceprint of one second of somebody ("and tomorrow?") is a rough sketch; one of ten seconds is a portrait. Two
sketches of the same person look less alike than two portraits do, so no single number divides "the same person" from
"somebody else": one that is strict enough for a long sentence turns the family away at every short answer, and one that
lets short answers through takes strangers for family. :func:`odds` therefore weighs how much talking there is behind
each of the two, and answers with the odds that they are one person's. Odds from several looks can be added up, which is
all :func:`tell` does: it says how likely the voice is each of the people LittleBot knows, or none of them.

**Two voice models listen together.** Each hears different things in a voice, and the mistakes of the one are seldom those
of the other. Their voiceprints side by side are one (:func:`side_by_side`): 512 numbers of the first and 192 of the second,
so that the cosine of two such voiceprints is what both think of it. A voiceprint from before there was a second one, or
while it isn't on the robot, has only the first half; two are compared by what both have (:func:`alike`).

There are two ways to compare them:

* **within one conversation** (:func:`odds`, :class:`Sketch`): :class:`Voices` says in which of the many ways voiceprints
  differ people really differ, and in which one and the same person does from one sentence to the next. It was learned from
  39,000 pieces of speech of 7,000 people in simulated rooms, with noise, distance and the microphone chip's own processing
  (``likeness_704.npz``; ``likeness_512.npz`` for the first half alone);
* **with the voices saved on another day** (:func:`cosine_odds`, :class:`Saved`): by their cosine. There the learned way was
  no better: what it knows about one day in one room doesn't hold on another.

Any other model's voiceprints are always compared by their cosine, with numbers measured on CAM++, which is only roughly
right for them.
"""

from __future__ import annotations

import functools
import logging
import math
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger("littlebot.voices")

FIRST = 512  # numbers in the first model's voiceprint (WeSpeaker's CAM++) ...
SHARE = 0.4  # ... which has so much of a say in how alike two voiceprints are (their cosine)
# odds(cosine) = (slope) * (cosine - (even)), both growing with the seconds heard and the seconds known
SLOPE, SLOPE_HEARD, SLOPE_KNOWN = 15.7, 2.9, 1.1
EVEN, EVEN_HEARD, EVEN_KNOWN = 0.146, 0.075, 0.040
BOTH_SLOPE, BOTH_SLOPE_HEARD, BOTH_SLOPE_KNOWN = 22.5, -0.3, -0.6  # the same with both models
BOTH_EVEN, BOTH_EVEN_HEARD, BOTH_EVEN_KNOWN = 0.181, 0.096, 0.021
HEARD_S, KNOWN_S = (0.5, 5.0), (1.0, 10.0)  # what was measured; more than that changes nothing
HEARD_MOST_S, KNOWN_MOST_S = 3.0, 9.0  # ... within one conversation
KNOWN = 0.7  # before anything is heard: it is one of the people LittleBot knows (they live here) ...
SURE = 0.9  # it is them
NEW = 0.8  # ... it is nobody LittleBot knows (less than one in a hundred who is on Who's who is taken for new then)


def side_by_side(first: np.ndarray, second: np.ndarray) -> np.ndarray:
    """The voiceprints of the two models (of unit length) as one, of unit length too."""
    return np.concatenate([np.asarray(first, dtype=np.float32) * np.float32(math.sqrt(SHARE)),
                           np.asarray(second, dtype=np.float32) * np.float32(math.sqrt(1.0 - SHARE))])


def halves(voiceprint: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]:
    """What each of the two models made of it, of unit length; the second is None if there is nothing of it."""
    v = np.asarray(voiceprint, dtype=np.float32).reshape(-1)
    if v.size <= FIRST:
        return v, None
    a, b = v[:FIRST], v[FIRST:]
    return a / max(1e-6, float(np.linalg.norm(a))), b / max(1e-6, float(np.linalg.norm(b)))


def first(voiceprint: np.ndarray | None) -> np.ndarray | None:
    """The first model's half of it (LittleBot's ears know voices by that one: littlebot/audio/ears/follow.py)."""
    return None if voiceprint is None else halves(voiceprint)[0]


def _together(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Two voiceprints, as far as both have the same halves; None: they are different models'."""
    a, b = np.asarray(a, dtype=np.float32).reshape(-1), np.asarray(b, dtype=np.float32).reshape(-1)
    if a.size != b.size and max(a.size, b.size) > FIRST and min(a.size, b.size) == FIRST:
        a, b = halves(a)[0], halves(b)[0]
    return (a, b) if a.size == b.size else None


def alike(a: np.ndarray, b: np.ndarray) -> float | None:
    """How alike two voiceprints are (their cosine, by the halves both have); None: they can't be compared."""
    both = _together(a, b)
    return None if both is None else float(np.dot(*both))


class Voices:
    """How voices differ, for one kind of voiceprints. A voiceprint is turned (``turn``) so that each of its numbers says
    something of its own; ``people`` is how much people differ in it, ``place`` how much one person does with the room and
    the mood, ``long`` and ``short`` how much a voiceprint of theirs is off: always, and the more the shorter it is.
    Two voiceprints then fit one person or two (both are normal distributions, "PLDA"); ``worth`` turns that into odds that
    keep what they promise."""

    def __init__(self, file: Path) -> None:
        with np.load(file) as f:
            self.middle, self.turn, self.people, self.place, self.long, self.short, self.worth = (
                f[k].astype(np.float32) for k in ("middle", "turn", "people", "place", "long", "short", "worth"))

    @property
    def size(self) -> int:
        """Numbers in a voiceprint."""
        return len(self.middle)

    def turned(self, voiceprint: np.ndarray, seconds: float, most_s: float) -> tuple[np.ndarray, np.ndarray]:
        """(the voiceprint turned, how much each of its numbers varies): what :meth:`fit` takes, of up to ``most_s``
        seconds (``KNOWN_MOST_S`` of a voice that is known, ``HEARD_MOST_S`` of one that has just been heard)."""
        s = min(most_s, max(0.5, seconds))
        varies = self.people + self.place + self.long * min(1.0, 1.5 / s) + self.short / s
        x = self.turn @ (np.asarray(voiceprint, dtype=np.float32).reshape(-1) * math.sqrt(self.size) - self.middle)
        return x * math.sqrt(x.size / max(1e-9, float(np.sum(x * x / varies)))), varies

    def fit(self, known: tuple[np.ndarray, np.ndarray], known_s: float, heard: tuple[np.ndarray, np.ndarray],
            heard_s: float) -> float:
        """The odds that the two (:meth:`turned`) are one person's."""
        (a, va), (b, vb) = known, heard
        product, aa, ab, bb = va * vb, vb * a * a, a * b, va * b * b

        def fits(shared: np.ndarray) -> float:
            """How well the two go together if they have so much in common (the logarithm of the likelihood)."""
            rest = product - shared * shared
            return -0.5 * float(np.sum(np.log(rest) + (aa - 2 * shared * ab + bb) / rest))

        x = fits(self.people + self.place) - fits(self.place)
        h, k = math.log(min(3.0, max(0.5, heard_s))), math.log(min(10.0, max(1.0, known_s)))
        w = self.worth
        return float(w[0] * x + w[1] * x * h + w[2] * x * k + w[3] * h + w[4] * k + w[5])

    def odds(self, known: np.ndarray, known_s: float, heard: np.ndarray, heard_s: float) -> float:
        return self.fit(self.turned(known, known_s, KNOWN_MOST_S), known_s, self.turned(heard, heard_s, HEARD_MOST_S),
                        heard_s)


@functools.cache
def _voices(size: int) -> Voices | None:
    """What was learned about voiceprints of so many numbers; None: nothing."""
    file = Path(__file__).with_name(f"likeness_{size}.npz")
    if not file.is_file():
        return None
    try:
        return Voices(file)
    except (OSError, KeyError, ValueError):
        log.warning("voice recognition: %s can't be read; voices are compared less well", file.name, exc_info=True)
        return None


def odds(known: np.ndarray, known_s: float, heard: np.ndarray, heard_s: float) -> float | None:
    """How much a voiceprint of ``heard_s`` seconds of somebody and one of ``known_s`` seconds from the same conversation
    (both of unit length) speak for one person: 0 nothing either way, 3 is twenty to one, -3 one to twenty (natural
    logarithm); None: they are different models' and can't be compared."""
    both = _together(known, heard)
    if both is None:
        return None
    voices = _voices(both[0].size)
    if voices is not None:
        return voices.odds(both[0], known_s, both[1], heard_s)
    return cosine_odds(float(np.dot(*both)), heard_s, known_s, both[0].size > FIRST)


def cosine_odds(likeness: float, heard_s: float, known_s: float, both: bool = False) -> float:
    """The same by nothing but how alike the two are (their cosine; ``both``: by both models): for voiceprints of
    different days."""
    heard = math.log(min(HEARD_S[1], max(HEARD_S[0], heard_s)))
    known = math.log(min(KNOWN_S[1], max(KNOWN_S[0], known_s)))
    if both:
        return (BOTH_SLOPE + BOTH_SLOPE_HEARD * heard + BOTH_SLOPE_KNOWN * known) * (
            likeness - (BOTH_EVEN + BOTH_EVEN_HEARD * heard + BOTH_EVEN_KNOWN * known))
    return (SLOPE + SLOPE_HEARD * heard + SLOPE_KNOWN * known) * (
        likeness - (EVEN + EVEN_HEARD * heard + EVEN_KNOWN * known))


def saved_odds(known: np.ndarray, known_s: float, heard: np.ndarray, heard_s: float) -> float | None:
    """:func:`cosine_odds` of two voiceprints; None: they can't be compared."""
    both = _together(known, heard)
    return None if both is None else cosine_odds(float(np.dot(*both)), heard_s, known_s, both[0].size > FIRST)


def chance(x: float) -> float:
    """Odds (natural logarithm) as a probability 0..1."""
    return 1.0 / (1.0 + math.exp(-min(30.0, max(-30.0, x))))


class Look:
    """A voiceprint of somebody who has just talked for ``seconds``, to be compared with many (:meth:`odds`)."""

    __slots__ = ("voiceprint", "seconds", "turned")

    def __init__(self, voiceprint: np.ndarray, seconds: float) -> None:
        self.voiceprint, self.seconds = np.asarray(voiceprint, dtype=np.float32).reshape(-1), float(seconds)
        voices = _voices(self.voiceprint.size)
        self.turned = None if voices is None else voices.turned(self.voiceprint, self.seconds, HEARD_MOST_S)

    def odds(self, known: Sketch) -> float | None:
        """That it was whoever ``known`` is of (:func:`odds`); None: can't be compared, or nothing is known of them."""
        mine = known.voiceprint
        if mine is None:
            return None
        voices = _voices(mine.size) if mine.size == self.voiceprint.size else None
        if voices is None or self.turned is None:
            return odds(mine, known.seconds, self.voiceprint, self.seconds)
        if known.turned is None:
            known.turned = voices.turned(mine, known.seconds, KNOWN_MOST_S)
        return voices.fit(known.turned, known.seconds, self.turned, self.seconds)


class Sketch:
    """The voiceprint of somebody who goes on talking: every stretch of them makes it better."""

    def __init__(self, voiceprint: np.ndarray | None = None, seconds: float = 0.0) -> None:
        self._sum: np.ndarray | None = None
        self.seconds = 0.0
        self.turned: tuple[np.ndarray, np.ndarray] | None = None  # (Look.odds' own)
        if voiceprint is not None:
            self.add(voiceprint, seconds)

    def plus(self, voiceprint: np.ndarray, seconds: float) -> Sketch:
        """Another one: this one and ``seconds`` more."""
        s = Sketch()
        s._sum, s.seconds = self._sum, self.seconds  # (add never changes it in place)
        s.add(voiceprint, seconds)
        return s

    def add(self, voiceprint: np.ndarray, seconds: float) -> None:
        """Another ``seconds`` of them, as a voiceprint of unit length."""
        if seconds <= 0:
            return
        self.turned = None
        v = np.asarray(voiceprint, dtype=np.float32).reshape(-1) * np.float32(seconds)
        if self._sum is None or self._sum.size != v.size:  # (another model made this one: the old ones don't compare)
            self._sum, self.seconds = v, float(seconds)
            return
        self._sum = self._sum + v
        self.seconds += float(seconds)

    @property
    def voiceprint(self) -> np.ndarray | None:
        """Unit length; None: nothing was heard of them yet."""
        if self._sum is None:
            return None
        n = float(np.linalg.norm(self._sum))
        return self._sum / np.float32(n) if n > 1e-6 else None

    def odds(self, voiceprint: np.ndarray | None, seconds: float) -> float | None:
        """That ``voiceprint`` of ``seconds`` of talking is theirs too (:func:`odds`); None: can't be compared."""
        mine = self.voiceprint
        return None if mine is None or voiceprint is None else odds(mine, self.seconds, voiceprint, seconds)


@dataclass(frozen=True)
class Guess:
    """Whose voice it may be."""

    best: Hashable | None = None  # the key of whoever it is most like
    sure: float = 0.0  # 0..1: it is them
    new: float = 1.0  # 0..1: it is nobody LittleBot knows


class Saved:
    """The voices of the people LittleBot knows: ``people`` is (key, voiceprint, seconds behind it) of each. They were saved
    on another day, in another spot of the room, and there the cosine tells people apart as well as anything does."""

    def __init__(self, people: Sequence[tuple[Hashable, np.ndarray, float]] = ()) -> None:
        self.keys = [key for key, _, _ in people]
        self._voices = [(np.asarray(v, dtype=np.float32).reshape(-1), seconds) for _, v, seconds in people]

    def __len__(self) -> int:
        return len(self.keys)

    def odds(self, voiceprint: np.ndarray, seconds: float) -> list[float]:
        """That ``voiceprint`` (of ``seconds`` of talking) is theirs, for each of them (0: it can't be compared)."""
        return [saved_odds(v, known, voiceprint, seconds) or 0.0 for v, known in self._voices]

    def tell(self, voiceprint: np.ndarray, seconds: float, known: float = KNOWN) -> tuple[list[float], float]:
        """How likely it is each of them, and nobody of them (together 1). ``known``: how likely it was one of them before
        anything was heard."""
        if not len(self):
            return [], 1.0
        each = known / len(self)
        likely = [each * math.exp(min(30.0, x)) for x in self.odds(voiceprint, seconds)]
        total = sum(likely) + 1.0 - known
        return [x / total for x in likely], (1.0 - known) / total


def tell(voiceprint: np.ndarray, seconds: float, people: Sequence[tuple[Hashable, np.ndarray, float]],
         known: float = KNOWN) -> Guess:
    """Whose voice ``voiceprint`` (of ``seconds`` of talking) is, among ``people`` (as for :class:`Saved`)."""
    saved = Saved([p for p in people if _together(p[1], voiceprint) is not None])
    likely, new = saved.tell(voiceprint, seconds, known)
    if not likely:
        return Guess()
    best = max(range(len(likely)), key=likely.__getitem__)
    return Guess(saved.keys[best], likely[best], new)


__all__ = ["FIRST", "KNOWN", "NEW", "SURE", "Guess", "Look", "Saved", "Sketch", "Voices", "alike", "chance", "cosine_odds", "first",
           "halves", "odds", "saved_odds", "side_by_side", "tell"]
