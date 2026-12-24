"""LittleBot's ears: the microphone, minus what LittleBot itself is playing, plus "is somebody talking?".

:class:`Ears` takes the microphone and an exact copy of what the speaker plays, 10 ms at a time, and gives back
the microphone without LittleBot's own voice, together with how likely it is that a person in the room is
talking right now, *also while LittleBot talks*. Five steps:

1. :class:`~littlebot.audio.ears.delay.DelayFinder` lines the two signals up (once per device, then remembered).
2. :class:`~littlebot.audio.ears.echo.EchoCanceller` predicts the echo and :class:`EchoGain` keeps the
   prediction in step with the microphone chip's own gain; the prediction is subtracted.
3. A small recurrent network (:mod:`littlebot.audio.ears.net`) looks at the microphone, the prediction, what is
   left and what was played, and says per band how much of the rest is a person in the room, and whether a
   person is talking at all. It was trained on real recordings of loudspeakers in rooms with people talking
   over them.
4. What isn't a person is turned down (never quite to nothing: a floor keeps the room audible).
5. A second, even smaller network (:mod:`littlebot.audio.ears.words`) looks at the outcome and knows LittleBot's name
   and the words that stop it.

Nothing here has a threshold to tune for a room, a microphone or a volume. 16 kHz mono float32; about 1 ms of
work per 10 ms of sound on a Raspberry Pi 5.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from littlebot.audio.ears.bands import BANDS, SPREAD, WINDOW, level, overlap_add
from littlebot.audio.ears.delay import DelayFinder
from littlebot.audio.ears.echo import HOP, RATE, SILENT, WIN, EchoCanceller, EchoGain
from littlebot.audio.ears.net import ListeningNet
from littlebot.audio.ears.words import WordSpotter

#: What the network sees per frame: seven numbers per band (see :meth:`Analysis.step`).
KINDS = 7
FEATURES = KINDS * BANDS
_COHERENCE_KEEP = 0.7

LEAD = 160  # samples: the filter starts this long before the echo's first sound (a delay measured a bit too long)
LATEST = 800  # the first sound may come at most this far into the filter (the rest of it is the room's tail)
FLOOR = 0.05  # -26 dB: what isn't a person is never turned down further
ECHO_GONE = 40  # blocks of silence from the speaker after which there is no echo left to look for (0.4 s)


@dataclass(slots=True)
class Frame:
    """One frame of analysis: spectra of the microphone and of what is left of it, and the features."""

    mic: np.ndarray
    rest: np.ndarray
    features: np.ndarray
    share: np.ndarray  # per band: how much of the microphone is echo (0..1)
    echo: float  # RMS of the predicted echo in the time domain


class Analysis:
    """Steps 2 and 3's input: aligned reference + microphone -> what is left + features."""

    def __init__(self) -> None:
        self.canceller = EchoCanceller()
        self.gain = EchoGain()
        self._frames = np.zeros((3, WIN), dtype=np.float32)  # microphone, predicted echo, reference
        self._auto = np.full((3, BANDS), 1e-9, dtype=np.float32)
        self._cross = np.zeros((2, BANDS), dtype=np.float32)

    def reset(self) -> None:
        self.canceller.reset()
        self.gain.reset()

    def step(self, ref: np.ndarray, mic: np.ndarray) -> Frame:
        echo = self.canceller.step(ref, mic)
        frames = self._frames
        frames[:, :HOP] = frames[:, HOP:]
        frames[0, HOP:] = mic
        frames[1, HOP:] = echo
        frames[2, HOP:] = ref
        spectra = np.fft.rfft(frames * WINDOW, axis=1).astype(np.complex64)
        M, H, X = spectra
        H = H * self.gain.step(M, H)
        E = M - H
        powers = np.stack([M, E, H, X])
        powers = (powers.real ** 2 + powers.imag ** 2) @ SPREAD
        cross = np.stack([M * np.conj(H), E * np.conj(H)]).real @ SPREAD
        k = _COHERENCE_KEEP
        self._auto = k * self._auto + (1 - k) * powers[:3]
        self._cross = k * self._cross + (1 - k) * cross
        together = self._cross / np.sqrt(self._auto[:2] * self._auto[2] + 1e-14)
        doubt = self.canceller.doubt @ SPREAD
        features = np.concatenate([level(powers).ravel(), level(doubt), together.ravel()]).astype(np.float32)
        share = np.minimum(1.0, (powers[2] + doubt) / (powers[0] + 1e-9)).astype(np.float32)
        return Frame(M, E, features, share, float(np.sqrt(np.dot(echo, echo) / HOP)))


@dataclass(slots=True)
class Heard:
    """What :meth:`Ears.step` gives for 10 ms: sound (10 ms later than it went in) and what it knows about it."""

    audio: np.ndarray  # the room without LittleBot's own voice (float32, HOP samples)
    talk: float  # 0..1: a person in the room is talking
    level: float  # RMS of `audio`
    echo: float  # RMS of LittleBot's own voice in the microphone (predicted)
    since_played: float  # seconds since the speaker last made a sound, as heard at the microphone
    words: np.ndarray | None = None  # how likely each of words.KINDS was just said (every other time)


class Ears:
    """The whole front end for one microphone and one speaker: ``step(reference, microphone) -> Heard``.

    ``delay``: samples between a sound in the reference and its echo in the microphone, if known from an
    earlier run (:attr:`delay` then; it is measured all the time and corrected if it was wrong).
    """

    def __init__(self, delay: int | None = None, net: ListeningNet | None = None, max_delay_s: float = 0.7,
                 words: WordSpotter | None = None) -> None:
        self._net = net if net is not None else ListeningNet()
        self._words = words if words is not None else WordSpotter()
        self._max_delay_s = max_delay_s
        self._lag = 0
        self.delay: int | None = None
        self.moved = 0  # times the delay turned out to be another one
        if delay is not None:
            self._align(int(delay))
        self._afresh()

    def _afresh(self) -> None:
        """Forget everything heard so far, but not the delay."""
        self._net.reset()
        self._words.reset()
        self._analysis = Analysis()
        self._finder = DelayFinder(self._max_delay_s, known=self.delay)
        self._history = np.zeros(int(self._max_delay_s * RATE) + 2 * HOP, dtype=np.float32)
        self._tail = np.zeros(HOP, dtype=np.float32)
        self._share = np.zeros(BANDS, dtype=np.float32)
        self._silent = 100 * ECHO_GONE

    @property
    def canceller(self) -> EchoCanceller:
        return self._analysis.canceller

    def _align(self, delay: int) -> None:
        self.delay = delay
        self._lag = max(0, delay - LEAD)

    def step(self, ref: np.ndarray, mic: np.ndarray) -> Heard:
        history = self._history
        history[:-HOP] = history[HOP:]
        history[-HOP:] = ref
        if self._finder.push(ref, mic):
            found = int(self._finder.delay or 0)
            first = found - self._lag  # where in the filter the echo starts
            if self.delay is None or not 0 <= first <= LATEST:
                self._align(found)
                self._analysis.reset()
                self.moved += 1
        end = len(history) - self._lag
        aligned = history[end - HOP:end]
        self._silent = 0 if float(np.dot(aligned, aligned)) / HOP >= SILENT else self._silent + 1
        frame = self._analysis.step(aligned, mic)
        gain, talk = self._net.step(frame.features)
        words = self._words.step(frame.features, gain, talk)
        gain = np.maximum(gain, self._floor(frame))
        spectrum = frame.rest * (SPREAD @ gain)
        audio, self._tail = overlap_add(self._tail, spectrum)
        power = float(np.dot(audio, audio)) / HOP
        if not math.isfinite(power + frame.echo + talk):  # it would stay in every filter, and the ears deaf, for good
            self._afresh()
            return Heard(np.zeros(HOP, dtype=np.float32), 0.0, 0.0, 0.0, 0.0)
        return Heard(audio, talk, math.sqrt(power), frame.echo, self._silent * HOP / RATE, words)

    def _floor(self, frame: Frame) -> np.ndarray:
        """Turn down only as much as there is echo to hide: nothing at all once the speaker is silent."""
        if self._silent > ECHO_GONE:
            self._share *= 0.9
        else:
            self._share = np.maximum(0.9 * self._share, np.minimum(1.0, 4.0 * frame.share))
        return np.maximum(FLOOR, 1.0 - self._share)
