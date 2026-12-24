"""How loud people come out of the ears: about the same, whatever the microphone.

Some microphones have a chip that turns every voice up until it is as loud as it can be (the robot's does: several
times louder than an ordinary one, so loud that it clips). Everything behind the ears was made for ordinary ones: how
loud is a pause, is it quiet now, are they done talking? :class:`Loudness` therefore turns a loud microphone down,
until somebody's loud syllables are about :data:`LOUD`. It doesn't turn a quiet one up: that would make its noise
louder too, and the microphone level on the dashboard is there for it.
"""

from __future__ import annotations

import math

import numpy as np

LOUD = 0.15  # RMS (full scale 1.0) of 10 ms in somebody's loud syllables
LIKELY = 0.7  # somebody is talking: only then there is something to learn
LEAST = 0.002  # RMS: quieter than anybody talking to LittleBot
QUICKLY, SLOWLY = 0.1, 0.003  # per 10 ms of talking, towards a louder and towards a quieter voice (of the difference)
STEP = 1.02  # at most this much (as a factor) per 10 ms: nobody hears it


class Loudness:
    """``level``: how loud people's loud syllables are at this microphone (RMS), if known from earlier."""

    def __init__(self, level: float | None = None) -> None:
        self.level = level if level is not None and LEAST < level < 100.0 else None
        self.gain = self._goal()  # what is given out is turned down to this

    def _goal(self) -> float:
        return 1.0 if self.level is None else min(1.0, LOUD / self.level)

    def step(self, audio: np.ndarray, level: float, talk: float | None) -> np.ndarray:
        """10 ms of the ears' sound, as loud as it should be. ``level``: its RMS; ``talk``: how likely it is that
        somebody is talking (None: that can't be told right now)."""
        if talk is not None and talk >= LIKELY and level >= LEAST:
            if self.level is None:
                self.level = level
            else:
                share = QUICKLY if level > self.level else SLOWLY
                self.level = math.exp((1.0 - share) * math.log(self.level) + share * math.log(level))
        goal, before = self._goal(), self.gain
        if goal == before:
            return audio if before == 1.0 else audio * np.float32(before)
        self.gain = min(max(goal, before / STEP), before * STEP)
        return audio * np.linspace(before, self.gain, len(audio), dtype=np.float32)
