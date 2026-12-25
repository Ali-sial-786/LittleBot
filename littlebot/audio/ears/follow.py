"""Following one voice among several.

In a room with more than one person, whoever started the conversation is the one LittleBot listens to. Loudness and
pitch can't tell people apart reliably, and a voiceprint (littlebot/voices/) needs two or three seconds of somebody
talking alone: too late for "and tomorrow?", and no help at all when two people talk at the same time.
:class:`Follower` therefore listens the way people do at a party: it is given a moment of the voice to follow, the
"Hey LittleBot" that began the conversation, and from then on says 50 times a second how much of what the microphone
hears is that voice, and how much is somebody else. What isn't theirs is taken away, band by band; so speech-to-text
hears one person, notices when *they* are done, and never answers the others.

A small recurrent network does it (:class:`FollowNet`, run with numpy like the ears' other ones). Its first layer hears
what the microphone hears and makes a sketch of it every step; the sketches of the moment of the voice, averaged, are
the :class:`Portrait` its second layer compares everything with. So the voice to follow is never forgotten, however
long somebody only listens, and it can be known better and better (:meth:`Follower.learn`) while the conversation goes
on. A voiceprint, if there is one, helps from the first syllable on. It was trained on thousands of voices in simulated
rooms (docs/EARS.md).

Nothing is recorded: the portrait (a hundred numbers) is kept in memory for as long as the voice is followed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from littlebot.audio.ears.echo import HOP as EARS_HOP, RATE
from littlebot.audio.ears.net import Lstm, Weights, sigmoid

HOP = 2 * EARS_HOP  # samples per step: 20 ms
WIN = 2 * HOP
BINS = WIN // 2 + 1
STEP_S = HOP / RATE
#: Band centres in steps of 25 Hz: single lines up to 1 kHz, where voices differ in their pitch, then wider ones.
CENTRES = (*range(2, 41), *range(42, 81, 2), 84, 88, 93, 98, 104, 110, 117, 125, 133, 142, 152, 163, 175, 188, 202, 217,
           233, 250, 270, 290, 318)
BANDS = len(CENTRES)
VOICEPRINT = 512  # numbers

LEAST_S = 0.3  # less of a voice than this can't be followed
MOST_S = 6.0  # more than this isn't needed (and would take the network too long)
_LOUDEST, _PART = 95, 0.02  # the voice's own steps: at least this share (of the power) of its loudest ones
_TYPICAL = 75  # percentile of their power: what loudness is measured against
SAID_LEAST_S, SAID_MOST_S, SAID_WITHIN_S = 0.6, 0.9, 1.2  # "Hey LittleBot" is that long, hardly ever more (last_said)
# A pause before it is at least so long, with at least so much after it ("hey ... LittleBot"); it begins a little before it
# is loud.
_PAUSE_S, _AFTER_S, _LEAD_S = 0.14, 0.45, 0.04
#: Two portraits: (how alike they are when they are as likely one person's as two people's, and what more than that is
#: worth: the logarithm of the odds per 1.0 of the cosine). From 880 pairs of phrases, by one person or by two (docs/EARS.md).
_ALIKE, _ALIKE_WORTH = 0.5, 14.0


def _triangles() -> np.ndarray:
    grid = np.arange(BINS)
    out = np.zeros((BINS, BANDS), dtype=np.float32)
    for band in range(BANDS):
        bump = np.zeros(BANDS)
        bump[band] = 1.0
        out[:, band] = np.interp(grid, CENTRES, bump)
    return out


SPREAD = _triangles()
WINDOW = np.sin(np.pi * (np.arange(WIN) + 0.5) / WIN).astype(np.float32)


def powers(audio: np.ndarray) -> np.ndarray:
    """The band powers of all whole steps of ``audio`` (steps, BANDS): step n hears the samples up to (n + 1) * HOP."""
    steps = len(audio) // HOP
    x = np.concatenate([np.zeros(HOP, dtype=np.float32), audio[:steps * HOP]]).astype(np.float32)
    spectra = np.fft.rfft(np.lib.stride_tricks.sliding_window_view(x, WIN)[::HOP][:steps] * WINDOW, axis=1)
    return ((spectra.real ** 2 + spectra.imag ** 2) @ SPREAD).astype(np.float32)


def loudness(power: np.ndarray) -> float:
    """How loud somebody talks (band powers added up, as in a typical loud syllable), from the :func:`powers` of
    what they said."""
    total = power.sum(axis=1)
    theirs = total[total >= _PART * np.percentile(total, _LOUDEST)]
    return max(1e-9, float(np.percentile(theirs, _TYPICAL)))


def last_said(audio: np.ndarray) -> np.ndarray:
    """The last phrase of ``audio`` (16 kHz float32), without the pause and whatever was said before it: a moment of a
    voice should be of that voice alone. SAID_LEAST_S to SAID_MOST_S of it, or all there is."""
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    least, most = round(SAID_LEAST_S * RATE), round(SAID_MOST_S * RATE)
    if len(x) <= least:
        return x
    x = x[-round(SAID_WITHIN_S * RATE):]
    total = powers(x[len(x) % HOP:]).sum(axis=1)
    said = np.flatnonzero(total >= _PART * np.percentile(total, _LOUDEST))
    pauses = np.diff(said) > _PAUSE_S / STEP_S
    enough = len(total) - said[1:] >= _AFTER_S / STEP_S
    starts = said[1:][pauses & enough]
    first = starts[-1] if len(starts) else said[0] if len(said) else 0
    return x[-min(most, max(least, (len(total) - int(first)) * HOP + round(_LEAD_S * RATE))):]


@dataclass
class Portrait:
    """What the network knows of a voice: its sketches, added up, each as much as it is worth."""

    total: np.ndarray
    worth: float = 0.0

    def add(self, sketch: np.ndarray, worth: float) -> None:
        self.total = self.total + sketch * np.float32(worth)
        self.worth += worth

    def numbers(self) -> np.ndarray:
        return np.tanh(self.total / np.float32(self.worth + 1e-3))

    def alike(self, other: Portrait) -> float:
        """How likely both are the same person's voice (the logarithm of the odds)."""
        a, b = self.numbers(), other.numbers()
        cosine = float(a @ b) / max(1e-9, float(np.linalg.norm(a) * np.linalg.norm(b)))
        return (cosine - _ALIKE) * _ALIKE_WORTH


class FollowNet:
    """The network, one step (20 ms) at a time: :meth:`hear` is its first layer, :meth:`judge` its second, which has to
    be told whom to listen for (:meth:`know`)."""

    def __init__(self, weights: Weights | None = None) -> None:
        w = self._weights = weights if weights is not None else Weights.load("follow.npz")
        self._mean, self._scale = w["mean"], 1.0 / w["std"]
        self._w, self._b = w["inp.weight"], w["inp.bias"]
        self._first, self._second = Lstm(w, "l1"), Lstm(w, "l2")
        self._sketch, self._sketch_b = w["sketch.weight"], w["sketch.bias"]
        self._worth, self._worth_b = w["worth.weight"][0], float(w["worth.bias"][0])
        self._gain, self._gain_b = w["gain.weight"], w["gain.bias"]
        self._who, self._who_b = w["who.weight"], w["who.bias"]
        self._heard = (np.zeros(0, dtype=np.float32),) * 3
        self.know(self.nobody(), None)

    def nobody(self) -> Portrait:
        """An empty portrait."""
        return Portrait(np.zeros(len(self._sketch_b), dtype=np.float32))

    def reset(self) -> None:
        self._first.reset()
        self._second.reset()

    def another(self) -> FollowNet:
        """The same network, hearing something else (the weights are shared)."""
        return FollowNet(self._weights)

    def know(self, portrait: Portrait, voiceprint: np.ndarray | None) -> None:
        """Whom to listen for. ``voiceprint``: theirs (unit length), or None."""
        w = self._weights
        print_ = w["none"] if voiceprint is None else np.tanh(
            w["voice.weight"] @ (np.asarray(voiceprint, dtype=np.float32) * np.float32(VOICEPRINT ** 0.5)))
        self._them = portrait.numbers()
        both = np.concatenate([print_, self._them])
        self._times = 2.0 * (1.0 + w["mul.weight"] @ both + w["mul.bias"])
        self._plus = w["add.weight"] @ both + w["add.bias"]

    def hear(self, bands: np.ndarray) -> tuple[np.ndarray, float]:
        """-> (its sketch of whoever talks in this step, how much that is worth 0..1)"""
        x = np.tanh(self._w @ ((bands - self._mean) * self._scale) + self._b)
        a = self._first.step(x)
        sketch = self._sketch @ a + self._sketch_b
        self._heard = x, a, sketch
        return sketch, float(sigmoid(np.dot(self._worth, a) + self._worth_b))

    def judge(self) -> tuple[np.ndarray, np.ndarray]:
        """What was just heard -> (how much of each band to keep 0..1, (it is them, somebody else is talking))."""
        x, a, sketch = self._heard
        b = self._second.step(np.concatenate([np.tanh(a * self._times + self._plus), np.tanh(sketch) * self._them]))
        ab = np.concatenate([a, b])
        return sigmoid(self._gain @ np.concatenate([x, ab]) + self._gain_b), sigmoid(self._who @ ab + self._who_b)


@dataclass(slots=True)
class Theirs:
    """What :meth:`Follower.step` gives for 20 ms."""

    audio: np.ndarray  # the voice it follows (float32, HOP samples, 20 ms later than it went in)
    them: float  # 0..1: it is talking
    others: float  # 0..1: somebody else is


@dataclass
class _Moment:
    """A moment of the voice, still being listened to."""

    bands: np.ndarray
    level: float
    voiceprint: np.ndarray | None
    net: FollowNet
    portrait: Portrait
    done: int = 0
    heard: list[tuple[np.ndarray, ...]] = field(default_factory=list)


class Follower:
    """``follow(moment, voiceprint)`` once, then ``step(audio)`` every 20 ms. Until then, and after ``follow(None)``, it
    lets everybody through. ``learn(moment)``: more of the same voice, to know it better."""

    SLICE = 5  # steps of a moment to learn from per step of the microphone: there is no hurry, and others need the time

    def __init__(self, net: FollowNet | None = None) -> None:
        self._net = net
        self._level = 1.0
        self._portrait: Portrait | None = None  # of the voice it follows
        self._voiceprint: np.ndarray | None = None
        self._learning: _Moment | None = None
        self._last = np.zeros(HOP, dtype=np.float32)
        self._tail = np.zeros(HOP, dtype=np.float32)

    @property
    def following(self) -> bool:
        return self._portrait is not None

    def follow(self, moment: np.ndarray | None, voiceprint: np.ndarray | None = None) -> bool:
        """Follow the voice heard in ``moment`` (16 kHz float32, they alone; None: nobody any more), with its
        ``voiceprint`` if there is one. False: too little of it to go by, nothing has changed."""
        if moment is None:
            self._portrait = self._voiceprint = self._learning = None
            return True
        got = self._listen_to(moment, voiceprint)
        if got is None:
            return False
        for bands in got.bands:
            got.portrait.add(*got.net.hear(bands))
            got.heard.append(got.net._heard)  # noqa: SLF001 - the same network goes on with it
        got.net.know(got.portrait, voiceprint)
        for heard in got.heard:  # who was talking a moment ago: the second layer starts from there
            got.net._heard = heard  # noqa: SLF001
            got.net.judge()
        self._net, self._level = got.net, got.level
        self._portrait, self._voiceprint, self._learning = got.portrait, voiceprint, None
        return True

    def alike(self, other: Follower) -> float:
        """How likely ``other`` follows the same person's voice (the logarithm of the odds)."""
        return self._portrait.alike(other._portrait) if self._portrait is not None and other._portrait is not None else 0.0

    def learn(self, moment: np.ndarray, voiceprint: np.ndarray | None = None) -> bool:
        """``moment`` is the same voice (a sentence later): know it better, with a better ``voiceprint`` if there is one.
        It takes a while, and what is heard meanwhile is judged as before."""
        if self._portrait is None:
            return self.follow(moment, voiceprint)
        got = self._listen_to(moment, voiceprint if voiceprint is not None else self._voiceprint)
        if got is None:
            return False
        self._learning = got
        return True

    def _listen_to(self, moment: np.ndarray, voiceprint: np.ndarray | None) -> _Moment | None:
        x = np.asarray(moment, dtype=np.float32).reshape(-1)[-int(MOST_S * RATE):]
        if len(x) < LEAST_S * RATE:
            return None
        if self._net is None:
            self._net = FollowNet()
        net, power = self._net.another(), powers(x)
        level = loudness(power)
        return _Moment(np.log10(power / level + 1e-6), level, voiceprint, net, net.nobody())

    def _go_on_learning(self) -> None:
        got = self._learning
        if got is None or self._portrait is None or self._net is None:
            return
        for bands in got.bands[got.done:got.done + self.SLICE]:
            got.portrait.add(*got.net.hear(bands))
        got.done += self.SLICE
        if got.done < len(got.bands):
            return
        share = got.portrait.worth / max(1e-6, got.portrait.worth + self._portrait.worth)
        self._level *= (got.level / self._level) ** share
        self._portrait.add(got.portrait.total / max(1e-6, got.portrait.worth), got.portrait.worth)
        self._voiceprint, self._learning = got.voiceprint, None
        self._net.know(self._portrait, self._voiceprint)

    def step(self, audio: np.ndarray) -> Theirs:
        self._go_on_learning()
        frame = np.concatenate([self._last, audio])
        self._last = np.array(audio, dtype=np.float32)
        spectrum = np.fft.rfft(frame * WINDOW)
        if self._portrait is None or self._net is None:
            gain, them, others = np.float32(1.0), 0.0, 0.0
        else:
            power = (spectrum.real ** 2 + spectrum.imag ** 2) @ SPREAD
            self._net.hear(np.log10(power / self._level + 1e-6))
            bands, who = self._net.judge()
            gain, them, others = SPREAD @ bands, float(who[0]), float(who[1])
        out = np.fft.irfft(spectrum * gain, WIN).astype(np.float32) * WINDOW
        done, self._tail = self._tail + out[:HOP], out[HOP:]
        return Theirs(done, them, others)


__all__ = ["BANDS", "HOP", "LEAST_S", "MOST_S", "STEP_S", "FollowNet", "Follower", "Portrait", "Theirs", "last_said"]
