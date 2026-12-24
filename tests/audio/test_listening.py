"""LittleBot's ears between conversations (littlebot/audio/listening.py): another program plays something, and what
people say meanwhile comes out without it. Real voices, the real ears, a pretend room; nothing real is opened."""

from __future__ import annotations

import contextlib
import dataclasses
import threading
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from littlebot.audio.duplex import Duplex, Piece
from littlebot.audio.ears.front import Ears
from littlebot.audio.ears.rates import Resampler
from littlebot.audio.errors import AudioDeviceError
from littlebot.audio.listening import HOLD_S, Listening
from tests.audio.room import EARS, db, echo_path, rms, voices

VOICES = voices()
VIDEO = np.concatenate([VOICES["reader"]] * 2) * 0.8
BLOCK = EARS // 50


class SD:
    """PortAudio with a microphone (index 0) and the speaker's monitor (index 2)."""

    def __init__(self, broken: int | None = None) -> None:
        self.opened: dict[int, dict[str, Any]] = {}
        self.closed: list[int] = []
        self.broken = broken

    def check_input_settings(self, **kw: Any) -> None:
        pass

    def InputStream(self, **kw: Any) -> Any:  # noqa: N802 - PortAudio's name
        index = kw["device"]
        if index == self.broken:
            raise RuntimeError("Device unavailable")
        self.opened[index] = kw
        return SimpleNamespace(latency=0.02, start=lambda: None, abort=lambda: None,
                               close=lambda: self.closed.append(index))


MIC = {"index": 0, "name": "microphone", "default_samplerate": 16000.0}
MONITOR = {"index": 2, "name": "monitor", "default_samplerate": 48000.0}


class Room:
    """``video`` plays out of the speaker (some other program plays it); ``say`` puts somebody into the room."""

    def __init__(self, video: np.ndarray, *, echo_db: float = -26.0, late_s: float = 0.05, seed: int = 1,
                 ears: Any = None, **kw: Any) -> None:
        self.t = 0.0
        self.pieces: list[Piece] = []
        self.events: list[str] = []
        self.sd = SD()
        self.engine = Listening(on_piece=self.pieces.append, on_event=lambda what, info: self.events.append(what),
                                sd=self.sd, now=lambda: 100.0 + self.t, threaded=False,
                                ears=ears if ears is not None else Ears(kw.get("delay")), **kw)
        self.engine.open(MIC, MONITOR)
        n = 40 * EARS
        self._video = np.zeros(n, dtype=np.float32)
        self._video[:len(video)] = video
        d = 4.0
        echo = np.convolve(np.tanh(self._video * d) / d, echo_path(seed))[:n]
        late = round(late_s * EARS)
        self.mic = np.zeros(n, dtype=np.float32)
        self.mic[late:] = echo[:n - late] * 10 ** (echo_db / 20.0) / rms(echo[:len(video)])
        self.mic += 10 ** (-62.0 / 20.0) * np.random.default_rng(seed).normal(size=n).astype(np.float32)

    def say(self, sound: np.ndarray, at: float, level_db: float) -> tuple[float, float]:
        i = int(at * EARS)
        self.mic[i:i + len(sound)] += sound * np.float32(10 ** ((level_db + 20.0) / 20.0))
        return at, at + len(sound) / EARS

    def run(self, seconds: float) -> None:
        for _ in range(round(seconds * 50)):
            i = round(self.t * EARS)
            self.t += 0.02
            now = 100.0 + self.t
            info = SimpleNamespace(currentTime=now, inputBufferAdcTime=now - 0.02)
            self.engine._record_cb((np.clip(self.mic[i:i + BLOCK], -1, 1) * 32767).astype(np.int16)[:, None], BLOCK, info, None)
            self.engine._played_cb(self._video[i:i + BLOCK, None], BLOCK, info, None)

    def left(self, a: float, b: float) -> np.ndarray:
        """What the ears made of the microphone between the two times."""
        some = [p.room for p in self.pieces if a <= p.at - 100.0 < b]
        return np.concatenate(some).astype(np.float32) / 32768.0


@pytest.fixture(scope="module")
def watching() -> Room:
    """A video plays; at 7 s somebody says something."""
    room = Room(VIDEO)
    room.spoke = room.say(VOICES["person"], 7.0, -26.0)  # type: ignore[attr-defined]
    room.run(10.0)
    return room


def test_the_video_is_taken_out(watching: Room):
    before = watching.mic[4 * EARS:7 * EARS]
    assert db(rms(before) / rms(watching.left(4.0, 6.9))) > 20.0
    quiet = [p for p in watching.pieces if 4.0 <= p.at - 100.0 < 6.9]
    assert all(p.voice_on for p in quiet)  # the speaker plays something...
    assert sum(p.talking for p in quiet) <= 0.02 * len(quiet)  # ...and nobody is talking


def test_what_somebody_says_meanwhile_comes_out(watching: Room):
    a, b = watching.spoke  # type: ignore[attr-defined]
    said = [p for p in watching.pieces if a <= p.at - 100.0 < b]
    assert sum(p.talking for p in said) > 0.5 * len(said)
    got, want = watching.left(a, b), VOICES["person"]
    n = min(len(got), len(want))
    match = np.correlate(got[:n], want[:n], "full") / (np.linalg.norm(got[:n]) * np.linalg.norm(want[:n]))
    assert match.max() > 0.8


def test_steady_noise_from_the_speaker_is_taken_out_too():
    """Rain, a fan, "white noise" to sleep by: as steady as a room's own noise, but it comes from the speaker."""
    rain = 0.1 * np.random.default_rng(3).normal(size=8 * EARS).astype(np.float32)
    room = Room(rain)
    room.run(5.0)
    assert db(rms(room.mic[3 * EARS:5 * EARS]) / rms(room.left(3.0, 4.8))) > 25.0


def test_every_piece_comes_a_little_later_and_in_order(watching: Room):
    at = [p.at for p in watching.pieces]
    assert np.allclose(np.diff(at), 0.02, atol=1e-6)
    assert len(at) == pytest.approx(500 - HOLD_S / 0.02, abs=2)


def test_nothing_playing_leaves_the_microphone_as_it_is():
    room = Room(np.zeros(EARS, np.float32) + 1e-9, echo_db=-90.0)
    room.say(VOICES["person"], 1.0, -30.0)
    room.run(3.0)
    assert not any(p.voice_on for p in room.pieces)
    got = np.concatenate([p.room for p in room.pieces]).astype(np.float32) / 32768.0
    n = len(got)
    match = np.correlate(got, room.mic[:n], "full")
    assert match.max() / (np.linalg.norm(got) * np.linalg.norm(room.mic[:n])) > 0.97


def test_what_it_measured_can_be_used_next_time(watching: Room):
    counts = watching.engine.counts()
    assert counts["delay"] == watching.engine.delay >= 0 and "holds" not in counts
    assert counts["overflows"] == counts["late_blocks"] == 0
    watching.engine.close()
    assert sorted(watching.sd.closed) == [0, 2]


def test_both_devices_or_none():
    for broken in (0, 2):
        sd = SD(broken)
        engine = Listening(on_piece=lambda p: None, on_event=lambda what, info: None, sd=sd, ears=object(),
                           threaded=False)
        around: list[str] = []

        @contextlib.contextmanager
        def noted():
            around.append("in")
            yield
            around.append("out")

        with pytest.raises(RuntimeError):
            engine.open(MIC, MONITOR, noted())
        assert set(sd.closed) == set(sd.opened)
    assert around == ["in"]  # (the monitor itself failed) it is opened inside what it needs


def test_no_sound_system_is_an_error_the_owner_understands(monkeypatch):
    monkeypatch.setattr("littlebot.audio.devices.get_sounddevice", lambda: None)
    with pytest.raises(AudioDeviceError, match="PortAudio unavailable"):
        Listening(on_piece=lambda p: None, on_event=lambda what, info: None).open(MIC, MONITOR)


def test_ears_that_break_say_so_and_hand_the_microphone_over_untouched():
    class Broken:
        delay = None

        def step(self, played: Any, mic: Any) -> Any:
            raise ValueError("no")

    room = Room(VIDEO, ears=Broken())
    room.run(3.0)
    assert room.events == ["deaf"]
    assert len(room.pieces) > 100 and not any(p.voice_on or p.talking for p in room.pieces)


@pytest.mark.parametrize("kind", [Listening, Duplex])
def test_one_block_that_goes_wrong_does_not_end_the_listening(kind: Any, caplog):
    pieces: list[Any] = []
    engine = kind(on_piece=pieces.append, on_event=lambda what, info: None, ears=object(), sd=object())
    engine._to_ears = Resampler(EARS, EARS)
    engine.mic_rate = EARS
    hear = engine._hear
    engine._hear = lambda block, at: hear(block, at) if block.any() else 1 / 0  # the silent one
    thread = threading.Thread(target=engine._work, daemon=True)
    thread.start()
    for value in (1, 0, 0, 1):
        engine._blocks.put((np.full(320, value, dtype=np.int16), engine._now() - 1.0))
    engine._blocks.put(None)
    thread.join(5.0)
    assert not thread.is_alive() and len(pieces) == 2 and engine.stumbles == 2
    assert caplog.text.count("the ears stumbled") == 2 and caplog.text.count("ZeroDivisionError") == 1


def test_a_hole_in_the_sound_is_nobody_talking_and_no_word():
    room = Room(VIDEO)
    room.run(5.0)
    said = np.array([0.9, 0.0, 0.0, 0.0], dtype=np.float32)
    step = room.engine._ears.step
    room.engine._ears.step = lambda *a: (heard := step(*a)) and dataclasses.replace(heard, words=said, talk=0.99)
    room.run(0.2)
    assert all(p.words is said and p.talking for p in room.pieces[-5:])  # (what the ears say comes out)
    n = len(room.pieces)
    room.engine.late_blocks += 1  # the computer was too busy for a block
    room.run(0.38)
    after = room.pieces[n:]
    assert len(after) == 19 and not any(p.talking or p.words is not None for p in after)
    room.run(0.2)
    assert room.pieces[-1].talking and room.pieces[-1].words is said  # and then it trusts its ears again


def test_the_microphone_level_from_the_dashboard_counts_here_too():
    loud = []
    for gain in (1.0, 3.0, 40.0):
        room = Room(np.zeros(EARS, dtype=np.float32) + 1e-9, echo_db=-186.0)
        room.say(np.tile(VOICES["person"], 3)[:8 * EARS], 0.5, -40.0)
        room.engine.mic_gain = gain
        room.run(8.0)
        loud.append(rms(room.left(5.0, 7.8)))
    assert loud[1] == pytest.approx(3 * loud[0], rel=0.05)
    assert loud[2] < 0.5 * 40 * loud[0] and room.pieces[-1].turned < 0.5  # far too much: its ears turn it down again
