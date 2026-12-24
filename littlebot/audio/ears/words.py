"""The few words LittleBot must not miss, heard by its own ears: its name, "stop", "wait", "be quiet".

General speech recognition (Vosk, littlebot/audio/wakeword.py and littlebot/chatgpt/stop_words.py) knows every
word, but it was never meant for a room in which a loudspeaker is talking too. :class:`WordSpotter` knows only
four kinds of words and learned them the way LittleBot hears them: said across a room, often over LittleBot's own
voice, a song or a video. It looks at what the ears (front.py) have worked out anyway, the bands of what is left of
the microphone, those of the echo, and whether somebody is talking, so it costs next to nothing.

It says how likely each kind has *just* been said, 50 times a second; :class:`Hits` makes one hit out of one word.
A hit is a hint, not yet a decision: whoever uses it knows whether somebody was talking then and what Vosk made
of it, and decides (talk_over.py, wakeword.py).
"""

from __future__ import annotations

import collections
from dataclasses import dataclass

import numpy as np

from littlebot.audio.ears.bands import BANDS
from littlebot.audio.ears.net import Gru, Weights

KINDS = ("wake", "stop", "wait", "quiet")
SAID = {"stop": "stop", "wait": "wait", "quiet": "be quiet"}  # the words that end LittleBot's own voice, for the log
STOPS = {"stop": 0.5, "wait": 0.5, "quiet": 0.5}  # and from how likely on they do
INPUTS = 2 * BANDS + 1  # what is left, the echo, somebody is talking
FRAMES = 2  # of 10 ms per step
STEP_S = 0.02
_SMOOTH = 3  # steps averaged: a single one is not a word
_SOFTEST = 1e-3
_LOWEST = -3.0


class WordSpotter:
    """``step(features, gain, talk)`` every 10 ms, all from front.py: every other time, how likely each of
    :data:`KINDS` has just been said (0..1); None in between."""

    def __init__(self, weights: Weights | None = None) -> None:
        w = weights if weights is not None else Weights.load("words.npz")
        self._mean, self._scale = w["mean"], 1.0 / w["std"]
        self._w, self._b = w["inp.weight"], w["inp.bias"]
        self._gru = Gru(w, "g1")
        self._out, self._out_b = w["out.weight"], w["out.bias"]
        self._x = np.zeros((FRAMES, INPUTS), dtype=np.float32)
        self.reset()

    def reset(self) -> None:
        self._gru.reset()
        self._n = 0
        self._last = np.zeros((_SMOOTH, len(KINDS)), dtype=np.float32)

    def step(self, features: np.ndarray, gain: np.ndarray, talk: float) -> np.ndarray | None:
        x = self._x[self._n]
        x[:BANDS] = np.maximum(features[BANDS:2 * BANDS] + np.log10(np.maximum(gain, _SOFTEST)), _LOWEST)
        x[BANDS:2 * BANDS] = features[2 * BANDS:3 * BANDS]
        x[-1] = talk
        self._n += 1
        if self._n < FRAMES:
            return None
        self._n = 0
        seen = ((self._x - self._mean) * self._scale).reshape(-1)
        score = self._out @ self._gru.step(np.tanh(self._w @ seen + self._b)) + self._out_b
        likely = np.exp(score - score.max())
        self._last[:-1] = self._last[1:]
        self._last[-1] = likely[1:] / likely.sum()  # (the first one is "none of them")
        return self._last.mean(axis=0)


@dataclass(slots=True)
class Hit:
    """One of :data:`KINDS` was said."""

    kind: str
    at: float
    likely: float


class Hits:
    """``step(likely, at)`` with every answer of the :class:`WordSpotter`: a :class:`Hit` once per word said, at the
    moment it is as sure as it gets (or :data:`SOON` after it passed ``least``)."""

    SOON = 3  # steps: not waiting longer than this for it to become surer
    AGAIN_S = 0.8  # the same word isn't said again sooner

    def __init__(self, least: dict[str, float]) -> None:
        self.least = np.array([least.get(k, 2.0) for k in KINDS], dtype=np.float32)
        self.reset()

    def reset(self) -> None:
        self._best = np.zeros(len(KINDS), dtype=np.float32)
        self._since = np.zeros(len(KINDS), dtype=np.int64)
        self._until = np.full(len(KINDS), -np.inf)

    def step(self, likely: np.ndarray, at: float) -> Hit | None:
        hit: Hit | None = None
        for k in np.flatnonzero((likely >= self.least) | (self._since > 0)):
            if at < self._until[k]:
                continue
            rising = likely[k] > self._best[k]
            self._best[k] = max(self._best[k], likely[k])
            self._since[k] += 1
            if rising and self._since[k] < self.SOON:
                continue
            if hit is None or self._best[k] > hit.likely:
                hit = Hit(KINDS[k], at, float(self._best[k]))
            self._best[k], self._since[k], self._until[k] = 0.0, 0, at + self.AGAIN_S
        return hit


class Lately:
    """The :class:`WordSpotter`'s answers of the last ``seconds``."""

    def __init__(self, seconds: float = 4.0) -> None:
        self._kept: collections.deque[tuple[float, np.ndarray]] = collections.deque(maxlen=round(seconds / STEP_S))

    def add(self, likely: np.ndarray, at: float) -> None:
        self._kept.append((at, likely))

    def best(self, kind: str, since: float, until: float = float("inf")) -> tuple[float, float]:
        """How likely ``kind`` was said between ``since`` and ``until``, and when it was most likely."""
        k = KINDS.index(kind)
        return max(((float(likely[k]), at) for at, likely in self._kept if since <= at <= until),
                   default=(0.0, float("-inf")))

    def latest(self, kind: str, least: float, since: float) -> float | None:
        """When ``kind`` was last at least this likely, if that was after ``since``."""
        k = KINDS.index(kind)
        return next((at for at, likely in reversed(self._kept) if at >= since and likely[k] >= least), None)

    def clear(self) -> None:
        self._kept.clear()


class SaidAgain:
    """Somebody who wasn't heard says it again. Two moments that were each only *perhaps* the word are as good as a sure
    one when they come shortly after each other: what only sounds like it is hardly ever said twice in a row."""

    APART_S = 1.0  # closer together than this it is one word
    WITHIN_S = 8.0  # further apart than this they have nothing to do with each other

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._before = float("-inf")

    def step(self, at: float) -> int:
        """Perhaps it was said at ``at``: 1 for a first time, 2 for the second one (as long as it is asked about that
        moment), 0 for a word that was counted already."""
        since = at - self._before
        if self.APART_S <= since <= self.WITHIN_S:
            return 2
        if since > 0:
            self._before = at
        return 1 if since > self.WITHIN_S else 0
