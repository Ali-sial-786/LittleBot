"""How high somebody's voice is, from 40 ms of sound that may still have a little of LittleBot's own voice in it.

A voice repeats itself with every beat of the vocal cords; how often it does is its pitch. Compared with a copy of
itself shifted by that much, the sound looks the same (autocorrelation). It nearly does as well when one overtone is
far louder than the rest, as in "ee" or behind an echo canceller, and then a man's 150 Hz reads as 450 Hz, a small
child's. So the loud overtones are taken down first (the square root of the spectrum's power), and the edges of the
40 ms are faded: measured on read sentences, that takes a third off such mistakes.
"""

from __future__ import annotations

import functools
import math

import numpy as np

LOWEST_HZ, HIGHEST_HZ = 70.0, 650.0  # grown-ups talk at about 80 to 260 Hz, a baby babbles at 300 to 600 Hz
VOICED = 0.3  # how much alike the shifted copy has to be
NEARLY = 0.9  # of the best shift, the shortest one this good counts: 450 Hz also repeats at 225 Hz


@functools.lru_cache(maxsize=4)
def _window(n: int) -> tuple[np.ndarray, np.ndarray, int]:
    """The fade for ``n`` samples, how much it takes off each shift by itself, and the size of the transform."""
    size = 1 << (2 * n - 1).bit_length()
    fade = np.hanning(n)
    own = np.fft.irfft(np.abs(np.fft.rfft(fade, size)) ** 2, size)[:n]
    return fade, own[0] / np.maximum(own, 1e-9), size


def voice_pitch(x: np.ndarray, rate: int) -> float:
    """The pitch of ``x`` (mono, about 40 ms) in Hz, 0 when there is none."""
    n = len(x)
    first, last = max(2, int(rate / HIGHEST_HZ)), min(n // 2, math.ceil(rate / LOWEST_HZ))
    if last <= first + 2:
        return 0.0
    fade, undo, size = _window(n)
    x = (x.astype(np.float64) - float(np.mean(x))) * fade
    if float(np.dot(x, x)) <= 1e-12:
        return 0.0
    alike = np.fft.irfft(np.abs(np.fft.rfft(x, size)), size)
    r = alike[first - 1:last + 2] / alike[0] * undo[first - 1:last + 2]
    middle = r[1:-1]
    best = float(middle.max())
    if best < VOICED:
        return 0.0
    peaks = np.flatnonzero((middle >= r[:-2]) & (middle >= r[2:]) & (middle >= NEARLY * best))
    i = int(peaks[0]) + 1 if len(peaks) else int(middle.argmax()) + 1
    return rate / (first - 1 + i)


__all__ = ["HIGHEST_HZ", "LOWEST_HZ", "voice_pitch"]
