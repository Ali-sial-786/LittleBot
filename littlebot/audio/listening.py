"""LittleBot's ears between conversations: the microphone without whatever the speaker plays.

"Hey LittleBot" has to be heard while LittleBot sings, tells a story or shows a video, and so has "stop". In a
conversation the ears know what is played because they play it themselves (littlebot/audio/duplex.py). Here anybody
may be playing: the voice lines, the songs, the browser with a video. :class:`Listening` therefore records the
speaker's own signal too, the sum of everything that any program on the robot plays (PipeWire calls that the
"monitor" of the speaker; littlebot/audio/raw_devices.py), and the same ears take it out of the microphone.

The microphone waits :data:`HOLD_S` before it is looked at, so that what was played then (and :data:`AHEAD_S`
more, should the times of the two be off) has arrived for sure.

Like the conversation's sound this runs in the sound process (littlebot/audio/duplex_process.py). Nothing is
recorded: sound is looked at once, passed on in memory and forgotten.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Callable

import numpy as np

from littlebot.audio import devices as dev
from littlebot.audio.duplex import (FAILURES, HOPS, KEEP_BLOCKS, LATE_BLOCKS, TAIL_S, Piece, Shaken, _input_delay,
                                    _int16, _latency, _pick_rate)
from littlebot.audio.ears.echo import HOP, RATE as EARS_RATE
from littlebot.audio.ears.loudness import Loudness
from littlebot.audio.ears.rates import Resampler
from littlebot.audio.ears.reference import Reference
from littlebot.audio.errors import AudioDeviceError

log = logging.getLogger("littlebot.audio.duplex")

HOLD_S = 0.15
AHEAD_S = 0.05
LIKELY = 0.5  # somebody is talking


class Listening:
    """``open(mic, monitor)`` two devices as devices.query_devices() describes them; every 20 ms ``on_piece`` gets a
    :class:`~littlebot.audio.duplex.Piece` whose ``room`` is the microphone without the speaker's sound."""

    def __init__(self, *, on_piece: Callable[[Piece], None], on_event: Callable[[str, dict[str, Any]], None],
                 delay: int | None = None, drift: float = 0.0, loud: float | None = None, ears: Any = None,
                 sd: Any = None,
                 now: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 threaded: bool = True) -> None:
        self._on_piece, self._on_event = on_piece, on_event
        self._sd, self._now, self._sleep, self._threaded = sd, now, sleep, threaded
        self._delay_hint, self._drift = delay, drift
        self._ears = ears
        self.mic_gain = 1.0
        self.loudness = Loudness(loud)
        self.mic_rate = self.monitor_rate = EARS_RATE
        self._blocks: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._to_ears: Resampler | None = None
        self._monitor_channels = 1
        self._reference: Reference | None = None
        self._mic: Any = None
        self._monitor: Any = None
        self._thread: threading.Thread | None = None
        self.mic_at: float | None = None
        self.monitor_at: float | None = None
        self.late_blocks = self.overflows = self.stumbles = 0
        self.busy_s = 0.0
        self._fresh()

    def _fresh(self) -> None:
        self._pending = np.zeros(0, dtype=np.float32)
        self._room: list[np.ndarray] = []
        self._words: np.ndarray | None = None
        self._playing = self._talking = False
        self._level = 0.0
        self._failed = 0
        self._shaken = Shaken()
        self.busy_s = 0.0
        self.late_blocks = self.overflows = self.stumbles = 0

    # ------------------------------------------------------------ the devices
    def open(self, mic: dict[str, Any], monitor: dict[str, Any], around_monitor: Any = None) -> None:
        """``around_monitor``: a context manager for opening the monitor (raw_devices.of_the_speaker)."""
        sd = self._sd or dev.get_sounddevice()
        if sd is None:
            raise AudioDeviceError(f"PortAudio unavailable ({dev.sounddevice_error()})")
        if self._ears is None:
            from littlebot.audio.ears.front import Ears  # noqa: PLC0415 - loads the network

            self._ears = Ears(self._delay_hint)
        self._fresh()
        self.mic_rate = _pick_rate(sd.check_input_settings, mic, (EARS_RATE, int(mic.get("default_samplerate") or 0),
                                                                  48000, 44100, 32000))
        self._to_ears = Resampler(self.mic_rate, EARS_RATE)
        with dev._PA_LOCK:  # noqa: SLF001 - same lock the audio service uses around PortAudio
            if around_monitor is not None:
                with around_monitor:
                    self._open_monitor(sd, monitor)
            else:
                self._open_monitor(sd, monitor)
            try:
                self._mic = sd.InputStream(device=mic["index"], samplerate=self.mic_rate, channels=1, dtype="int16",
                                           blocksize=self.mic_rate // 50, latency="low", callback=self._record_cb)
                dev._stream_opened()  # noqa: SLF001
            except Exception:
                self._monitor.close()
                dev._stream_closed()  # noqa: SLF001
                self._monitor = None
                raise
        self._reference = Reference(self.monitor_rate, drift=self._drift, ahead_s=AHEAD_S)
        self.mic_at = self.monitor_at = None
        if self._threaded:
            self._thread = threading.Thread(target=self._work, name="littlebot-ears", daemon=True)
            self._thread.start()
        try:
            self._monitor.start()
            self._mic.start()
        except Exception:
            self.close()
            raise

    def _open_monitor(self, sd: Any, monitor: dict[str, Any]) -> None:
        self.monitor_rate = _pick_rate(sd.check_input_settings, monitor, (EARS_RATE, 48000, 44100))
        self._monitor = sd.InputStream(device=monitor["index"], samplerate=self.monitor_rate, channels=1,
                                       dtype="float32", blocksize=self.monitor_rate // 50, latency="low",
                                       callback=self._played_cb)
        dev._stream_opened()  # noqa: SLF001

    def close(self) -> None:
        for name in ("_mic", "_monitor"):
            stream = getattr(self, name)
            setattr(self, name, None)
            if stream is None:
                continue
            with dev._PA_LOCK:  # noqa: SLF001
                for end in (stream.abort, stream.close):  # not stop(): that waits for a device that went away
                    try:
                        end()
                    except Exception:  # noqa: BLE001
                        log.debug("closing a stream failed", exc_info=True)
                dev._stream_closed()  # noqa: SLF001
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            self._blocks.put(None)
            thread.join(timeout=2.0)
        if self._reference is not None:
            self._drift = self._reference.drift
        self._blocks = queue.SimpleQueue()

    @property
    def delay(self) -> int | None:
        return getattr(self._ears, "delay", None) if self._ears is not None else self._delay_hint

    @property
    def drift(self) -> float:
        return self._reference.drift if self._reference is not None else self._drift

    @property
    def latencies(self) -> tuple[float, float]:
        return _latency(self._mic), _latency(self._monitor)

    def counts(self) -> dict[str, float]:
        return {"overflows": self.overflows, "late_blocks": self.late_blocks, "busy_s": round(self.busy_s, 2),
                "drift_ppm": round(self.drift * 1e6, 1), "delay": self.delay if self.delay is not None else -1,
                "moved": getattr(self._ears, "moved", 0), "loud": round(self.loudness.level or 0.0, 5)}

    # ------------------------------------------------------------ PortAudio's threads
    def _played_cb(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        now = self.monitor_at = self._now()
        if self._reference is not None:
            self._reference.played(np.array(indata[:, 0], dtype=np.float32, copy=True),
                                   now - _input_delay(time_info, frames / self.monitor_rate))

    def _record_cb(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        now = self.mic_at = self._now()
        if status and getattr(status, "input_overflow", False):
            self.overflows += 1
        self._blocks.put((np.array(indata[:, 0], dtype=np.int16, copy=True),
                          now - _input_delay(time_info, frames / self.mic_rate)))
        if not self._threaded:
            self.look()

    # ------------------------------------------------------------ the ears' thread
    def look(self) -> None:
        """Work on every block whose time has come (tests; the thread does this by itself)."""
        while not self._blocks.empty():
            block, at = self._blocks.get()
            if self._now() - at - len(block) / self.mic_rate < HOLD_S:
                again: queue.SimpleQueue[Any] = queue.SimpleQueue()
                again.put((block, at))
                while not self._blocks.empty():
                    again.put(self._blocks.get())
                self._blocks = again
                return
            self._hear(block, at)

    def _work(self) -> None:
        blocks = self._blocks
        while True:
            item = blocks.get()
            if item is None:
                return
            if blocks.qsize() > LATE_BLOCKS:  # the computer is far too busy: better a hole than a growing delay
                while blocks.qsize() > KEEP_BLOCKS and item is not None:
                    self.late_blocks += 1
                    if self._reference is not None:
                        self._reference.skip(round(len(item[0]) * EARS_RATE / self.mic_rate))
                    item = blocks.get()
                if item is None:
                    return
            block, at = item
            wait = at + len(block) / self.mic_rate + HOLD_S - self._now()
            if wait > 0:
                self._sleep(min(wait, 2 * HOLD_S))
            began = time.perf_counter()
            try:
                self._hear(block, at)
            except Exception:  # noqa: BLE001 - this block is lost. If it goes on, no piece arrives and the owner notices
                log.warning("the ears stumbled", exc_info=self.stumbles == 0)
                self.stumbles += 1
            self.busy_s += time.perf_counter() - began

    def _hear(self, block: np.ndarray, at: float) -> None:
        x = block.astype(np.float32) / 32768.0
        self._level = float(np.sqrt(np.dot(x, x) / len(x))) if len(x) else 0.0
        if self.mic_gain != 1.0:
            x = x * np.float32(self.mic_gain)
        assert self._to_ears is not None
        x = np.concatenate([self._pending, self._to_ears.step(x)])
        end = at + len(block) / self.mic_rate
        used = len(x) // HOP * HOP
        for i in range(0, used, HOP):
            self._hop(x[i:i + HOP], end - (len(x) - i) / EARS_RATE)
        self._pending = x[used:]

    def _hop(self, mic: np.ndarray, at: float) -> None:
        audio, talk, level, since = mic, 0.0, 0.0, float("inf")
        if self._failed < FAILURES:
            try:
                assert self._reference is not None
                heard = self._ears.step(self._reference.read(HOP, at), mic)
                audio, talk, level, since = heard.audio, heard.talk, heard.level, heard.since_played
                if self._shaken.step(at, self._reference.jumps, self._ears.moved, self.late_blocks):
                    talk = 0.0  # a hole in the sound: what is left of a song sounds like somebody now
                elif heard.words is not None:
                    self._words = heard.words
                self._failed = 0
            except Exception:  # noqa: BLE001 - the owner decides what to do without the ears
                self._failed += 1
                log.warning("the ears failed (%d)", self._failed, exc_info=self._failed == 1)
                if self._failed == FAILURES:
                    self._emit("deaf", {})
        playing = since < TAIL_S
        self._playing |= playing
        self._talking |= talk >= LIKELY
        self._room.append(self.loudness.step(audio, level, None if playing else talk))
        if len(self._room) == HOPS:
            self._hand_over(at)

    def _hand_over(self, at: float) -> None:
        room = _int16(np.concatenate(self._room))
        piece = Piece(send=room, room=room, at=at, sent=False, voice_on=self._playing, talking=self._talking,
                      level=self._level, words=self._words, turned=self.loudness.gain)
        self._room.clear()
        self._words = None
        self._playing = self._talking = False
        try:
            self._on_piece(piece)
        except Exception:  # noqa: BLE001 - the owner's trouble must not stop the ears
            log.debug("handing a piece over failed", exc_info=True)

    def _emit(self, what: str, info: dict[str, Any]) -> None:
        try:
            self._on_event(what, info)
        except Exception:  # noqa: BLE001
            log.debug("event %r failed", what, exc_info=True)
