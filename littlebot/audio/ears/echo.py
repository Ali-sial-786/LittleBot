"""The linear half of LittleBot's own echo canceller: what the speaker played, as the microphone hears it.

:class:`EchoCanceller` learns the way from the speaker to the microphone (the loudspeaker, the case, the
room) as a filter and predicts the echo of what was just played, 10 ms at a time. It is a partitioned-block
frequency-domain Kalman filter (Enzner and Vary 2006; Kuech, Mabande and Enzner 2014): every frequency of
every 10 ms of the echo's tail has its own step size, worked out from how sure the filter already is and how
much else is in the room. That is what a grown-up talking over the voice needs: the more of the microphone
the echo does not explain, the less the filter changes, so it neither forgets what it learned nor learns
their voice. There is no "double-talk detector" with a threshold to set.

:class:`EchoGain` follows the gain between the prediction and the microphone, per frequency band, within a
few tens of milliseconds. A microphone chip like the ReSpeaker's turns its own gain up and down and
suppresses noise *after* the echo is already in the signal, faster than any echo filter can learn; one number
per band can.

Numpy only (prebuilt wheels on the Raspberry Pi). 16 kHz mono, blocks of :data:`HOP` samples, float32 in
-1..1.
"""

from __future__ import annotations

import numpy as np

RATE = 16000
HOP = 160  # 10 ms
WIN = 2 * HOP
BINS = HOP + 1  # 50 Hz apart
PARTS = 16  # 10 ms each: the echo's first 160 ms
SILENT = 1e-7  # mean square of a block of the reference below this (-70 dBFS): nothing is playing
_EPS = 1e-12

_rfft, _irfft = np.fft.rfft, np.fft.irfft


def _power(spectrum: np.ndarray) -> np.ndarray:
    return spectrum.real ** 2 + spectrum.imag ** 2


class EchoCanceller:
    """``step(reference, microphone) -> the echo in that microphone block``."""

    KEEP = 0.999 ** 2  # per block: how slowly the room may change
    NOISE_KEEP = 0.9  # smoothing of what the filter doesn't explain
    NOISE_GAIN = 0.8
    YOUNG = 100  # active blocks (1 s) in which the filter is kept open to learn
    FIRST_GUESS = 0.33  # how strong the echo may be to begin with, going by the two levels
    ALWAYS = 0.02  # and how much of that doubt always stays, so an echo that was away can come back
    QUIET_AFTER = 40  # blocks after the last sound from the speaker, only the room is left
    TOO_LOUD = 1.5  # a predicted echo with this times the microphone's whole power cannot be right

    def __init__(self, parts: int = PARTS) -> None:
        self.parts = int(parts)
        self._x = np.zeros(WIN, dtype=np.float32)
        self._e = np.zeros(WIN, dtype=np.float32)
        self._X = np.zeros((self.parts, BINS), dtype=np.complex64)
        self._X2 = np.zeros((self.parts, BINS), dtype=np.float32)
        self._decay = np.exp(-0.08 * np.arange(self.parts, dtype=np.float32))[:, None]
        self.corrections = 0  # times the prediction was turned down at once
        self._quiet = 0.0  # the room by itself (mean square); 0: not known yet
        self._since_played = 0  # blocks
        self.reset()

    def reset(self) -> None:
        """Forget the filter (another speaker, another delay); the reference's history stays."""
        self.W = np.zeros((self.parts, BINS), dtype=np.complex64)
        self.P = np.zeros((self.parts, BINS), dtype=np.float32)
        self._noise: np.ndarray | None = None
        self._ref_level = self._mic_level = 0.0
        self._echo_power = self._mic_power = 0.0
        self.age = 0  # blocks with something playing since the last reset

    # ---------------------------------------------------------------- one block
    def step(self, ref: np.ndarray, mic: np.ndarray) -> np.ndarray:
        x = self._x
        x[:HOP] = x[HOP:]
        x[HOP:] = ref
        X, X2 = self._X, self._X2
        X[1:] = X[:-1]
        X2[1:] = X2[:-1]
        X[0] = _rfft(x)
        X2[0] = _power(X[0])
        echo = self._predict()
        level = float(np.dot(mic, mic)) / HOP
        playing = float(np.dot(ref, ref)) / HOP >= SILENT
        self._since_played = 0 if playing else self._since_played + 1
        self._listen_to_the_room(level)
        if playing:
            echo = self._not_too_loud(echo, level)
            self._learn(mic - echo, level)
        return echo

    def _listen_to_the_room(self, level: float) -> None:
        """How loud the microphone is without any echo: only what it hears while nothing plays can tell (rain or a
        fan played by the speaker is as steady as a room's own noise)."""
        if level < self._quiet:
            self._quiet += 0.3 * (level - self._quiet)
        elif self._since_played > self.QUIET_AFTER:
            self._quiet = min(level, self._quiet * 1.003 + _EPS) if self._quiet else level

    def _predict(self) -> np.ndarray:
        return _irfft(np.einsum("pk,pk->k", self.W, self._X), WIN)[HOP:].astype(np.float32)

    def _not_too_loud(self, echo: np.ndarray, level: float) -> np.ndarray:
        """The echo is part of what the microphone hears, so it can't be louder than all of it. Predicted
        louder for a few blocks (learned from noise before the voice began, or the chip turned its gain
        down): scale the filter to what is possible now instead of unlearning it step by step."""
        self._echo_power = 0.9 * self._echo_power + 0.1 * float(np.dot(echo, echo)) / HOP
        self._mic_power = 0.9 * self._mic_power + 0.1 * level
        if self._echo_power <= self.TOO_LOUD * self._mic_power:
            return echo
        scale = 0.7 * float(np.sqrt(self._mic_power / self._echo_power))
        self.W *= scale
        self.P *= scale * scale
        self._echo_power *= scale * scale
        self.corrections += 1
        return echo * np.float32(scale)

    def _learn(self, err: np.ndarray, level: float) -> None:
        self._e[HOP:] = err
        E = _rfft(self._e).astype(np.complex64)
        E2 = _power(E)
        E2[1:-1] = (E2[:-2] + E2[1:-1] + E2[2:]) / 3.0
        self._noise = E2 if self._noise is None else self.NOISE_KEEP * self._noise + (1 - self.NOISE_KEEP) * E2
        X, X2, P = self._X, self._X2, self.P
        self.age += 1
        a = max(0.01, 1.0 / self.age)
        self._ref_level += a * (float(X2.mean()) - self._ref_level)
        self._mic_level += a * (max(0.0, level - 2.0 * self._quiet) * HOP - self._mic_level)
        possible = self._mic_level / max(self._ref_level, _EPS) * self._decay
        if self.age <= self.YOUNG:
            np.maximum(P, self.FIRST_GUESS * possible, out=P)
        mu = P / (self.doubt + self.NOISE_GAIN * self._noise + _EPS)
        grad = _irfft(mu * np.conj(X) * E, WIN, axis=1)
        grad[:, HOP:] = 0.0  # each part of the filter is HOP samples long
        self.W += _rfft(grad, axis=1).astype(np.complex64)
        P *= (1.0 - 0.5 * mu * X2) * self.KEEP
        P += (1.0 - self.KEEP) * (_power(self.W) + self.ALWAYS * possible)

    # ---------------------------------------------------------------- state
    @property
    def doubt(self) -> np.ndarray:
        """The echo the filter expects to have got wrong, per frequency (power)."""
        return 0.5 * np.einsum("pk,pk->k", self.P, self._X2)

    def impulse(self) -> np.ndarray:
        """The learned way from speaker to microphone as an impulse response (``parts`` x 10 ms)."""
        return _irfft(self.W, WIN, axis=1)[:, :HOP].reshape(-1).astype(np.float32)


class EchoGain:
    """The gain between the predicted echo and the microphone right now, per band: ``step(mic, echo)`` on two
    spectra returns one factor per frequency."""

    EDGES = (0, 6, 10, 16, 24, 36, 54, 82, 120, BINS)  # bins: 0, 300, 500, 800 Hz, 1.2, 1.8, 2.7, 4.1, 6 kHz
    KEEP = 0.7  # about 30 ms
    HIGHEST = 2.5

    def __init__(self) -> None:
        self._starts = np.array(self.EDGES[:-1])
        self._widths = np.diff(self.EDGES)
        self.reset()

    def reset(self) -> None:
        n = len(self._widths)
        self._cross = np.zeros(n, dtype=np.float32)
        self._auto = np.full(n, 1e-9, dtype=np.float32)

    def step(self, mic: np.ndarray, echo: np.ndarray) -> np.ndarray:
        cross = np.add.reduceat(mic.real * echo.real + mic.imag * echo.imag, self._starts)
        auto = np.add.reduceat(_power(echo), self._starts)
        self._cross = self.KEEP * self._cross + (1 - self.KEEP) * cross
        self._auto = self.KEEP * self._auto + (1 - self.KEEP) * auto
        gain = np.clip(self._cross / (self._auto + 1e-9), 0.0, self.HIGHEST)
        return np.repeat(gain, self._widths).astype(np.float32)
