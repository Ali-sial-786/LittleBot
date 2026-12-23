"""Frequency bands and the numbers the listening network looks at.

Hearing works in bands that are narrow for low sounds and wide for high ones; :data:`BANDS` of them, shaped as
overlapping triangles that add up to one, describe a 20 ms frame well enough to tell a voice from an echo, and
their gains, spread back over the 161 frequencies, take the rest of an echo away without the "musical" noise
that single frequencies switched on and off would make.
"""

from __future__ import annotations

import numpy as np

from littlebot.audio.ears.echo import BINS, HOP, WIN

#: Band centres in bins of 50 Hz: every 100 Hz up to 1 kHz, then wider and wider up to 8 kHz.
CENTRES = (0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 23, 26, 30, 34, 38, 43, 48, 54, 60, 67, 74, 82, 90, 99, 108,
           118, 128, 138, 149, 160)
BANDS = len(CENTRES)

_FLOOR = 1e-7


def _triangles() -> np.ndarray:
    grid = np.arange(BINS)
    out = np.zeros((BINS, BANDS), dtype=np.float32)
    for band in range(BANDS):
        bump = np.zeros(BANDS)
        bump[band] = 1.0
        out[:, band] = np.interp(grid, CENTRES, bump)
    return out


SPREAD = _triangles()  # (bins, bands): gains per band -> per bin is ``SPREAD @ gains``
#: Analysis and synthesis window: squared, two of them half a window apart add up to one.
WINDOW = np.sin(np.pi * (np.arange(WIN) + 0.5) / WIN).astype(np.float32)


def level(power: np.ndarray) -> np.ndarray:
    """Band powers as numbers around -1..1 (one unit is 40 dB)."""
    return (np.log10(power + _FLOOR) + 1.0) * 0.5


def overlap_add(tail: np.ndarray, spectrum: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """One synthesis step: (finished block, the part that waits for the next frame)."""
    frame = np.fft.irfft(spectrum, WIN).astype(np.float32) * WINDOW
    return tail + frame[:HOP], frame[HOP:]
