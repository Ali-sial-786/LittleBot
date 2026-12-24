"""Voiceprints of people who don't exist, as different and as uncertain as real ones: made with what LittleBot has learned
about how voices differ (littlebot/voices/likeness_704.npz), the other way round."""

from __future__ import annotations

import functools
import math

import numpy as np

from littlebot.voices.likeness import Voices, _voices

BOTH = 704  # numbers of the two voice models together


@functools.cache
def _learned() -> tuple[Voices, np.ndarray]:
    voices = _voices(BOTH)
    assert voices is not None
    return voices, np.linalg.pinv(voices.turn.astype(np.float64))


def voiceprint(who: int, take: int = 0, seconds: float = 1.0, noise: float = 1.0, day: int = 0) -> np.ndarray:
    """``seconds`` of ``who`` talking, unit length; another ``take`` is something else they say, and sounds a little
    different. ``noise``: how much of that. On another ``day``, in another place, they sound a little different too."""
    voices, back = _learned()
    size = len(voices.people)
    person = np.random.default_rng([1, who]).normal(size=size) * np.sqrt(voices.people)
    place = np.random.default_rng([2, who, day]).normal(size=size) * np.sqrt(voices.place)
    varies = voices.long * min(1.0, 1.5 / seconds) + voices.short / seconds
    said = np.random.default_rng([3, who, day, take]).normal(size=size) * np.sqrt(varies) * noise
    v = (back @ (person + place + said) + voices.middle) / math.sqrt(BOTH)
    return (v / np.linalg.norm(v)).astype(np.float32)


__all__ = ["BOTH", "voiceprint"]
