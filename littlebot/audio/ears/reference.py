"""What the speaker played, read back in step with the microphone.

The echo canceller needs, for every 10 ms of microphone, exactly the 10 ms the speaker was playing then. The two
are separate devices with separate clocks: each hands over its sound in blocks, a little early or late, and
"48000 samples a second" of one is not quite the other's. :class:`Reference` keeps the last seconds of what was
played and reads them back at 16 kHz:

* the two streams are lined up once by the times PortAudio gives for each block, then followed by *counting
  samples*, so the jitter of the callbacks never moves the reference (a shift of a tenth of a millisecond already
  spoils the high notes of the echo filter);
* a slow drift between the two clocks is measured over a minute and evened out by reading a few millionths
  faster or slower (between the samples: a windowed-sinc interpolation that also takes 48 kHz down to 16 kHz);
* a jump (the speaker ran dry, or a block of microphone was lost) shows as a lasting step between the times and
  the count, and is followed at once.

How long the sound then still needs (buffers behind PortAudio's back, the air, the microphone's chip) is not known
here: :class:`~littlebot.audio.ears.delay.DelayFinder` hears it.
"""

from __future__ import annotations

import threading

import numpy as np

from littlebot.audio.ears.echo import RATE

AHEAD_S = 0.05  # read this much earlier than the times say: they may be too late, and an echo can't come first
SETTLE_S = 3.0  # what the times say on average in the first seconds is the line to hold
SMOOTH_S = 3.0
FOLLOW_S = 40.0  # a deviation is worked off over about this long
SURE_S = 10.0  # the clocks' difference is measured over at least this long ...
MEMORY_S = 90.0  # ... and mostly over the last minute and a half
MOST_DRIFT = 5e-4  # no two sound devices differ by more
JUMP_S = 0.004  # a lasting step larger than this is a jump
JUMP_BLOCKS = 12
_TAPS = 48
_PHASES = 64


class _Line:
    """``time = start + n / rate`` through the (jittery) times of a stream's blocks, and how far its clock is off."""

    def __init__(self, rate: float) -> None:
        self.rate = rate
        self.n = 0
        self.fresh()

    def fresh(self) -> None:
        """Forget the times so far (they jumped); keep counting."""
        self.start: float | None = None
        self._blocks = 0
        self._since: float | None = None
        self._zero = 0.0
        self._w = self._t = self._e = self._tt = self._te = 0.0  # weighted sums for the slope
        self._odd: list[float] = []

    def block(self, length: int, at: float) -> tuple[int, float]:
        """A block of ``length`` samples whose first one sounded at ``at``: (the number of that sample, by how many
        seconds the times have jumped against the count: 0.0 nearly always)."""
        first = self.n
        self.n += length
        off = at - first / self.rate
        if self.start is not None and abs(off - self.start) > JUMP_S:
            self._odd.append(off - self.start)  # one late callback, or the first after a jump: wait and see
            if len(self._odd) < JUMP_BLOCKS:
                return first, 0.0
            jump, start = float(np.median(self._odd)), self.start
            self.fresh()
            self.start, self._blocks = start + jump, 10
            return first, jump
        self._odd.clear()
        self._blocks += 1
        keep = max(1.0 / self._blocks, length / self.rate / SMOOTH_S)
        self.start = off if self.start is None else self.start + min(1.0, keep) * (off - self.start)
        if self._since is None:
            self._since, self._zero = at, off
        t, e = at - self._since, off - self._zero
        fade = 1.0 - length / self.rate / MEMORY_S
        self._w = fade * self._w + 1.0
        self._t = fade * self._t + t
        self._e = fade * self._e + e
        self._tt = fade * self._tt + t * t
        self._te = fade * self._te + t * e
        return first, 0.0

    @property
    def slope(self) -> float | None:
        """Seconds this clock loses per second (a straight line through the times), None before SURE_S."""
        if self._since is None or self._w < 20:
            return None
        spread = self._tt - self._t * self._t / self._w
        if self._t * 2.0 / self._w < SURE_S and spread / self._w < (SURE_S / 3.5) ** 2:
            return None
        return (self._te - self._t * self._e / self._w) / max(spread, 1e-9)


class Reference:
    """``played(block, heard_at)`` from the speaker's side, ``read(n, captured_at)`` from the microphone's.

    ``drift``: the two clocks' difference if known from an earlier run (:attr:`drift` then; measured all the time).
    ``ahead_s``: how much earlier than the times say to read; at most what the speaker's own buffer holds.
    """

    def __init__(self, rate: int, seconds: float = 3.0, drift: float = 0.0, ahead_s: float = AHEAD_S) -> None:
        self.rate = int(rate)
        self.ahead_s = min(AHEAD_S, max(0.0, float(ahead_s)))
        self._size = int(seconds * self.rate)
        self._table = _sinc_table(self.rate)
        self._lock = threading.Lock()
        self.drift = float(drift)  # how much slower the microphone's clock runs than the speaker's (fraction)
        self.jumps = 0
        self.reset()

    def reset(self) -> None:
        """A device was opened again: line everything up anew."""
        with self._lock:
            self._ring = np.zeros(self._size, dtype=np.float32)
            self._out = _Line(self.rate)
            self._mic = _Line(RATE)
            self._pos: float | None = None  # where in the played samples the microphone is
            self._forget()

    def _forget(self) -> None:
        self._line: float | None = None  # the deviation to hold
        self._smooth = 0.0
        self._settled = 0.0

    def played(self, block: np.ndarray, heard_at: float) -> None:
        """Mono samples handed to the speaker (after the volume); the first is heard at ``heard_at`` (seconds)."""
        n = len(block)
        with self._lock:
            first, jump = self._out.block(n, heard_at)
            self._jumped(-jump)
            at = first % self._size
            k = min(n, self._size - at)
            self._ring[at:at + k] = block[:k]
            if k < n:
                self._ring[:n - k] = block[k:]

    def read(self, n: int, captured_at: float) -> np.ndarray:
        """What was played while the ``n`` microphone samples (at 16 kHz) that began at ``captured_at`` came in."""
        with self._lock:
            first, jump = self._mic.block(n, captured_at)
            self._jumped(jump)
            if self._out.start is None or self._mic.start is None:
                return np.zeros(n, dtype=np.float32)
            should = (self._mic.start + first / RATE - self._out.start + self.ahead_s) * self.rate
            if self._pos is None:
                self._pos = should
            step = self._follow(should - self._pos, n / RATE)
            out = self._interpolate(self._pos, step, n)
            self._pos += step * n
            return out

    def skip(self, n: int) -> None:
        """``n`` microphone samples (at 16 kHz) that nobody looks at."""
        with self._lock:
            self._mic.n += n
            if self._pos is not None:
                self._pos += n * self.rate / RATE * (1.0 + self.drift)

    def _jumped(self, by_s: float) -> None:
        if by_s and self._pos is not None:
            self._pos += by_s * self.rate
            self.jumps += 1

    def _follow(self, off: float, dur: float) -> float:
        """How many played samples one microphone sample is worth now, after ``dur`` more seconds."""
        nominal = self.rate / RATE
        mic, out = self._mic.slope, self._out.slope
        if mic is not None and out is not None:
            self.drift += 0.05 * (float(np.clip(mic - out, -MOST_DRIFT, MOST_DRIFT)) - self.drift)
        self._settled += dur
        if self._line is None:
            self._smooth += min(1.0, dur / self._settled) * (off - self._smooth)
            if self._settled >= SETTLE_S:
                self._line = self._smooth
            return nominal * (1.0 + self.drift)
        self._smooth += dur / SMOOTH_S * (off - self._smooth)
        away = (self._smooth - self._line) / self.rate  # seconds
        return nominal * (1.0 + self.drift + away / FOLLOW_S)

    def _interpolate(self, pos: float, step: float, n: int) -> np.ndarray:
        at = pos + step * np.arange(n)
        base = np.floor(at)
        phase = np.minimum(((at - base) * _PHASES).round().astype(np.int64), _PHASES)
        index = base.astype(np.int64)[:, None] + np.arange(-_TAPS // 2 + 1, _TAPS // 2 + 1)
        have = (index >= max(0, self._out.n - self._size)) & (index < self._out.n)
        return ((self._ring[index % self._size] * have) * self._table[phase]).sum(axis=1).astype(np.float32)


def _sinc_table(rate: int) -> np.ndarray:
    """A low-pass (nothing above 7.6 kHz may fold down) read at every 1/64 of a sample."""
    cut = min(rate, RATE) * 0.475 / rate  # cycles per sample
    k = np.arange(-_TAPS // 2 + 1, _TAPS // 2 + 1)
    phases = np.arange(_PHASES + 1) / _PHASES
    t = k[None, :] - phases[:, None]
    window = 0.5 + 0.5 * np.cos(np.pi * np.clip(t / (_TAPS / 2), -1, 1))
    table = 2 * cut * np.sinc(2 * cut * t) * window
    return (table / table.sum(axis=1, keepdims=True)).astype(np.float32)
