"""How long what is played takes to reach the microphone signal.

Between the moment LittleBot hands a sample to the sound system and the moment it comes back in the
microphone's signal lie the buffers of the sound server, the two USB devices and the microphone's chip:
anywhere from a few to several hundred milliseconds, different on every robot and sometimes different after a
restart. :class:`DelayFinder` measures it from the sound itself: it compares what was played with what was
heard (a cross-correlation in which every frequency counts the same, "GCC-PHAT", summed over about two
seconds of sound) and says where the echo starts. Speech from people in the room only adds noise to that
comparison: it matches nothing that was played, except by chance for a moment. So one look is never enough, and
a delay that has been found before is only given up for another one that has shown for a good second.
"""

from __future__ import annotations

import numpy as np

from littlebot.audio.ears.echo import HOP, RATE, SILENT


class DelayFinder:
    """``push(reference, microphone)`` every block; :attr:`delay` in samples, None until it is sure."""

    EVERY = 25  # blocks between two looks (0.25 s)
    SEGMENT = 8000  # samples of microphone per look (0.5 s)
    KEEP = 0.75  # how much of the earlier looks still counts
    SURE = 11.0  # the peak, in times the average of everything else
    AGREE = 24  # samples: two looks that say the same
    LOOKS, LOOKS_TO_CHANGE = 2, 4  # this many looks in a row have to agree with the one before
    LOWEST, HIGHEST = 200.0, 7000.0  # Hz

    def __init__(self, max_s: float = 0.7, min_s: float = 0.0, known: int | None = None) -> None:
        self.max_lag = int(max_s * RATE)
        self.min_lag = int(min_s * RATE)  # negative: the microphone's samples are stamped too late
        lead = max(0, -self.min_lag)
        size = self.SEGMENT + self.max_lag + lead
        self._n = 1 << int(np.ceil(np.log2(size)))
        self._ref = np.zeros(self.SEGMENT + self.max_lag + lead, dtype=np.float32)
        self._mic = np.zeros(self.SEGMENT + lead, dtype=np.float32)
        self._lead = lead
        f = np.fft.rfftfreq(self._n, 1.0 / RATE)
        self._band = (f >= self.LOWEST) & (f <= self.HIGHEST)
        self._window = np.hanning(self.SEGMENT + 2)[1:-1].astype(np.float32)
        self.reset()
        self.delay = known

    def reset(self) -> None:
        self._sum = np.zeros(self._n // 2 + 1, dtype=np.complex64)
        self._blocks = 0
        self._active = 0
        self._last: int | None = None
        self._agreed = 0
        self.delay: int | None = None
        self.quality = 0.0

    def push(self, ref: np.ndarray, mic: np.ndarray) -> bool:
        """Take one block of each; True when a look was taken that is sure of :attr:`delay`."""
        n = len(ref)
        self._ref[:-n] = self._ref[n:]
        self._ref[-n:] = ref
        self._mic[:-n] = self._mic[n:]
        self._mic[-n:] = mic
        self._blocks += 1
        self._active += float(np.dot(ref, ref)) / n >= 100 * SILENT
        if self._blocks < self.EVERY or self._active < self.EVERY // 2:
            if self._blocks >= self.EVERY:
                self._blocks = self._active = 0
            return False
        self._blocks = self._active = 0
        return self._look()

    def _look(self) -> bool:
        # The microphone's segment against the reference from max_lag before it to `lead` after it.
        mic = self._mic[: self.SEGMENT] * self._window
        R = np.fft.rfft(self._ref, self._n)
        M = np.fft.rfft(mic, self._n)
        C = np.conj(R) * M
        C *= self._band / (np.abs(C) + 1e-9 * float(np.abs(C).mean()) + 1e-20)
        self._sum = (self.KEEP * self._sum + (1.0 - self.KEEP) * C).astype(np.complex64)
        c = np.abs(np.fft.irfft(self._sum, self._n))
        # A mic segment that starts at 0 and matches the reference from sample k: lag = max_lag - k.
        k = np.arange(0, self.max_lag + self._lead + 1)
        c = c[(-k) % self._n]
        best = int(np.argmax(c))
        self.quality = float(c[best] / (c.mean() + 1e-20))
        lag = self.max_lag - best
        same = self.quality >= self.SURE and self._last is not None and abs(lag - self._last) <= self.AGREE
        self._agreed = self._agreed + 1 if same else 0
        self._last = lag if self.quality >= 0.6 * self.SURE else None
        other = self.delay is not None and abs(lag - self.delay) > 2 * self.AGREE
        sure = self._agreed >= (self.LOOKS_TO_CHANGE if other else self.LOOKS)
        if sure:
            self.delay = lag
        return sure
