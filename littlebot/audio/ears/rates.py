"""Changing the sample rate of a stream, block by block and without seams.

LittleBot's ears work at 16 kHz; a USB microphone may only offer 48 or 44.1 kHz, and a call wants 48 kHz back.
:class:`Resampler` keeps the few samples a filter needs from one block to the next, so any block size works and
nothing clicks at the joints (``dsp.resample`` is for whole recordings).
"""

from __future__ import annotations

import math

import numpy as np

_HALF = 16  # half the filter's length, in samples of the lower of the two rates


class Resampler:
    """``step(block) -> block`` at the other rate (mono float32); the sound comes out about 1 ms later."""

    def __init__(self, rate_in: int, rate_out: int) -> None:
        self.rate_in, self.rate_out = int(rate_in), int(rate_out)
        g = math.gcd(self.rate_in, self.rate_out)
        self._up, self._down = self.rate_out // g, self.rate_in // g
        low = min(self.rate_in, self.rate_out)
        half = math.ceil(_HALF * self.rate_in / low)
        self._taps = 2 * half
        cut = 0.475 * low / self.rate_in  # cycles per input sample
        k = np.arange(self._taps) - half + 1
        t = k[None, :] - np.arange(self._up)[:, None] / self._up
        window = 0.5 + 0.5 * np.cos(np.pi * np.clip(t / half, -1.0, 1.0))
        table = 2 * cut * np.sinc(2 * cut * t) * window
        self._table = (table / table.sum(axis=1, keepdims=True)).astype(np.float32)
        self.reset()

    def reset(self) -> None:
        self._kept = np.zeros(self._taps - 1, dtype=np.float32)
        self._phase = 0  # the next output sample, in 1/up input samples after the first kept one

    def step(self, block: np.ndarray) -> np.ndarray:
        x = np.concatenate([self._kept, np.asarray(block, dtype=np.float32)])
        if self._up == self._down:
            return x[self._taps - 1:]
        ready = len(x) - self._taps + 1  # input positions with a whole filter's worth of samples
        count = max(0, -((self._phase - ready * self._up) // self._down))
        if count:
            at = self._phase + self._down * np.arange(count)
            base, phase = np.divmod(at, self._up)
            if self._up == 1:  # 48 -> 16 kHz: one filter
                rows = np.lib.stride_tricks.sliding_window_view(x, self._taps)[base[0]::self._down][:count]
                out = rows @ self._table[0]
            else:
                rows = np.lib.stride_tricks.sliding_window_view(x, self._taps)[base]
                out = np.einsum("nk,nk->n", rows, self._table[phase])
        else:
            out = np.zeros(0, dtype=np.float32)
        used = len(x) - (self._taps - 1)
        self._phase += count * self._down - used * self._up
        self._kept = x[used:].copy()
        return out.astype(np.float32, copy=False)
