"""A pretend room for the tests: what LittleBot's speaker plays comes back at its microphone, and people talk in it.

Nothing real is opened. :class:`Room` drives the real engine (littlebot/audio/duplex.py) 20 ms at a time, much
faster than real time: the speaker's sound is distorted a little (a small, cheap loudspeaker), rings in the room
and arrives at the microphone with everything else.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from littlebot.audio.duplex import FRAME, RATE, Duplex, DuplexSettings, Piece
from littlebot.audio.ears.front import Ears
from littlebot.audio.ears.rates import Resampler
from littlebot.audio.ears.reference import Reference
from littlebot.audio.ears.talk_over import TalkOverSettings

EARS = 16000
BLOCK = EARS // 50  # 20 ms at the ears' rate
SPEAKER_S = 0.08  # the speaker's buffer


def voices() -> dict[str, np.ndarray]:
    """Real voices (tests/audio/speech/README.md), mono float32 at 16 kHz, all equally loud (RMS 0.1)."""
    with np.load(Path(__file__).with_name("speech") / "voices.npz", allow_pickle=False) as f:
        return {k: _from_mulaw(f[k]) for k in f.files}


def _from_mulaw(x: np.ndarray) -> np.ndarray:
    y = x.astype(np.float32) / 127.0
    return (np.sign(y) * np.expm1(np.abs(y) * np.log(256.0)) / 255.0).astype(np.float32)


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) if len(x) else 0.0


def db(ratio: float) -> float:
    return 20.0 * float(np.log10(max(ratio, 1e-12)))


def echo_path(seed: int = 1, ring_s: float = 0.25) -> np.ndarray:
    """From the speaker to the microphone, 10 cm away: the direct sound, then the room (loudness 1 all together)."""
    rng = np.random.default_rng(seed)
    n = int(ring_s * EARS)
    h = 0.12 * rng.normal(size=n) * np.exp(-6.9 * np.arange(n) / n)
    h[:4] += (0.3, 1.0, -0.4, 0.1)
    return (h / np.sqrt(np.sum(h * h))).astype(np.float32)


class Room:
    """``say(...)`` puts somebody into the room, ``run(seconds)`` lets it go on; ``events`` and ``pieces`` are what
    the engine told. ``echo_db``: how loud LittleBot's own voice is at the microphone (RMS, full scale 1.0)."""

    def __init__(self, voice: np.ndarray, *, echo_db: float = -26.0, noise_db: float = -62.0, late_s: float = 0.03,
                 distortion: float = 1.0, delay: int | None = None, ears: Any = None, seed: int = 1,
                 settings: DuplexSettings | None = None) -> None:
        self.t = 0.0
        self._rng = np.random.default_rng(seed)
        self._voice = Resampler(EARS, RATE).step(voice)
        self._pos = 0
        self._distortion = distortion
        self._people = np.zeros(60 * EARS, dtype=np.float32)
        self._noise = 10 ** (noise_db / 20.0)
        h = echo_path(seed)
        self._h = h * 10 ** (echo_db / 20.0) / rms(np.convolve(self._bend(voice), h)[:len(voice)])
        self._ring = np.zeros(len(h) - 1, dtype=np.float32)
        self._late = np.zeros(round((SPEAKER_S + 0.02 + late_s) * EARS) + BLOCK, dtype=np.float32)
        self._down = Resampler(RATE, EARS)
        self._out = np.zeros((FRAME, 1), dtype=np.float32)
        self._blocks = 0
        self._holes: list[tuple[str, float, float]] = []
        self.events: list[tuple[float, str, dict[str, Any]]] = []
        self.pieces: list[Piece] = []
        self.heard: list[np.ndarray] = []  # the raw microphone
        self.played: list[np.ndarray] = []  # the speaker, at 48 kHz
        self.engine = Duplex(on_piece=self.pieces.append, on_event=self._event, sd=object(), threaded=False,
                             settings=settings or DuplexSettings(TalkOverSettings()), now=lambda: 100.0 + self.t,
                             ears=ears if ears is not None else Ears(delay))
        self.engine._to_ears = Resampler(EARS, EARS)  # what open() does with real devices
        self.engine._reference = Reference(RATE, ahead_s=SPEAKER_S - 0.03)

    def _event(self, what: str, info: dict[str, Any]) -> None:
        self.events.append((self.t, what, info))

    def _bend(self, x: np.ndarray) -> np.ndarray:
        d = 4.0 * max(self._distortion, 1e-3)
        return (np.tanh(x * d) / d).astype(np.float32)

    def say(self, sound: np.ndarray, at: float, level_db: float) -> tuple[float, float]:
        """Somebody says ``sound`` (RMS 0.1) from ``at`` on, this loud at the microphone: (from, to) in seconds."""
        i = int(at * EARS)
        self._people[i:i + len(sound)] += sound * np.float32(10 ** ((level_db + 20.0) / 20.0))
        return at, at + len(sound) / EARS

    def lose(self, what: str, at: float, seconds: float) -> None:
        """A hole in the sound of the "microphone" (blocks that never come) or of the "speaker" (it runs dry)."""
        self._holes.append((what, at, at + seconds - 0.001))

    def _lost(self, what: str) -> bool:
        return any(w == what and a <= self.t < b for w, a, b in self._holes)

    def run(self, seconds: float) -> None:
        for _ in range(round(seconds * 50)):
            self._tick()

    def _tick(self) -> None:
        self.t += 0.02
        d = self.engine
        if self._pos < len(self._voice):
            d.play(self._voice[self._pos:self._pos + FRAME])
            self._pos += FRAME
        now = 100.0 + self.t
        if self._lost("speaker"):
            self._out[:] = 0.0
        else:
            d._play_cb(self._out, FRAME, SimpleNamespace(currentTime=now, outputBufferDacTime=now + SPEAKER_S), None)
        self.played.append(self._out[:, 0].copy())
        self._late[:-BLOCK] = self._late[BLOCK:]
        self._late[-BLOCK:] = self._bend(self._down.step(self._out[:, 0]))
        ringing = np.convolve(self._late[:BLOCK], self._h)
        ringing[:len(self._ring)] += self._ring
        self._ring = ringing[BLOCK:].astype(np.float32)
        i = self._blocks * BLOCK
        mic = ringing[:BLOCK] + self._people[i:i + BLOCK] + self._noise * self._rng.normal(size=BLOCK)
        self._blocks += 1
        mic = np.clip(mic, -1.0, 1.0).astype(np.float32)
        self.heard.append(mic)
        if self._lost("microphone"):
            return
        d._record_cb((mic * 32767).astype(np.int16)[:, None], BLOCK,
                     SimpleNamespace(currentTime=now, inputBufferAdcTime=now - 0.02), None)

    def when(self, what: str, after: float = 0.0) -> float | None:
        """When the engine first told ``what`` after ``after`` (seconds)."""
        return next((t for t, w, _ in self.events if w == what and t >= after), None)

    def sent(self, a: float, b: float) -> np.ndarray:
        """What the far end got between the two times (16 kHz worth of 48 kHz sound, float)."""
        return np.concatenate([p.send for p in self.pieces[round(a * 50):round(b * 50)]]).astype(np.float32) / 32768.0
