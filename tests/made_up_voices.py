"""Voiceprints of people who don't exist, as different and as uncertain as real ones: made with what LittleBot has learned
about how voices differ (littlebot/voices/likeness_704.npz), the other way round.

(Any test can import this: pytest puts tests/ on the path, because of its conftest.py.)"""

from __future__ import annotations

import functools
import math
from pathlib import Path

import numpy as np

from littlebot.testing import SPEAKER_HZ, FakeSpeakerEngine
from littlebot.voices.engine import Together
from littlebot.voices.likeness import Voices, _voices, halves, side_by_side
from littlebot.voices.service import MODEL, SECOND_MODEL

BOTH = 704  # numbers of the two voice models together
PEOPLE = 11, 4, 33, 129  # the first four sound no more and no less alike than two people usually do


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
    who = PEOPLE[who] if who < len(PEOPLE) else 1000 + who
    person = np.random.default_rng([1, who]).normal(size=size) * np.sqrt(voices.people)
    place = np.random.default_rng([2, who, day]).normal(size=size) * np.sqrt(voices.place)
    varies = voices.long * min(1.0, 1.5 / seconds) + voices.short / seconds
    said = np.random.default_rng([3, who, day, take]).normal(size=size) * np.sqrt(varies) * noise
    first, second = halves((back @ (person + place + said) + voices.middle) / math.sqrt(BOTH))
    assert second is not None
    return side_by_side(first, second)


def usual_engine() -> Together:
    """The two usual voice models, as far as LittleBot can tell: whoever talks as ``littlebot.testing.speaker_tone(who)``
    has ``voiceprint(who)``."""
    engines = []
    for half, file in enumerate((MODEL, SECOND_MODEL)):
        table = {k: halves(voiceprint(k))[half] for k in range(len(SPEAKER_HZ))}
        engines.append(FakeSpeakerEngine(dim=len(table[0]), table=table))
        engines[-1].name = Path(file).name
    return Together(*engines)


__all__ = ["BOTH", "usual_engine", "voiceprint"]
