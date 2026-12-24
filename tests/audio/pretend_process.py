"""The sound process (littlebot/audio/duplex_process.py) as a conversation sees it: no process, no devices."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any, Callable

import numpy as np

from littlebot.audio.duplex import Piece
from littlebot.audio.errors import AudioDeviceError


class PretendProcess:
    """Microphone: ``person`` (a loudness) while somebody talks, or ``room(when)``: what is heard in the 20 ms from
    ``when`` on (time.monotonic()), as a loudness. ``slow``: opening it takes so many seconds."""

    def __init__(self, room: Callable[[float], float] | None = None, slow: float = 0.0) -> None:
        self.room, self.slow = room, slow
        self.settings: Any = None
        self.delay: int | None = None
        self.drift = 0.0
        self.usual_level: float | None = None
        self.loud: float | None = None
        self.names = ""
        self.info = {"mic": "ReSpeaker Lite", "speaker": "UACDemoV1.0"}
        self.volume, self.mic_gain, self.level, self.max_pitch_hz = 0.5, 1.0, 0.0, 260.0
        self.queued_s, self.voice_heard_at = 0.0, float("-inf")
        self.mic_rate, self.out_rate, self.latencies = 16000, 48000, (0.02, 0.02)
        self.low, self.mouths = False, deque()
        self.mic_at = self.speaker_at = None
        self.on_piece = self.on_event = lambda *a: None
        self.broken = 0  # opening fails this many times
        self.user: Any = None
        self.opened: list[tuple[Any, Any]] = []
        self.knew: list[tuple[int | None, str]] = []
        self.calls: list[str] = []
        self.voice: list[np.ndarray] = []
        self.person = 0.0
        self._task: Any = None

    # the way a call asks
    def open(self, mic: Any, speaker: Any, user: Any = None) -> None:
        time.sleep(self.slow)
        if self.broken:
            self.broken -= 1
            raise AudioDeviceError("Device unavailable")
        self.opened.append((mic, speaker))
        self.knew.append((self.delay, self.names))
        self.user, self.names = user, "ReSpeaker Lite / UACDemoV1.0"
        loop = user._loop
        loop.call_soon_threadsafe(lambda: setattr(self, "_task", loop.create_task(self._listen())))

    def close(self, user: Any = None) -> None:
        self.user = None
        if self._task is not None:
            self._task.cancel()

    def quit(self) -> None:
        self.calls.append("quit")

    def counts(self) -> dict[str, Any]:
        return {"delay": 2720, "drift_ppm": 12.0, "usual_level": 0.03, "gaps": 0, "holds": 0}

    def play(self, pcm: np.ndarray) -> None:
        self.voice.append(pcm)

    def __getattr__(self, name: str) -> Any:
        if name in ("mute", "unmute", "drop", "carry_on", "understood", "chime", "stop_now", "judge"):
            return lambda *a, **kw: self.calls.append(name)
        raise AttributeError(name)

    async def _listen(self) -> None:
        rate = self.settings.send_rate
        samples = rate // 50
        wave = np.where(np.arange(samples) % 96 < 48, 1.0, -1.0)
        n = int(time.monotonic() / 0.02)  # (pieces start at whole 20 ms, so that a test knows them by their number)
        while True:
            start = n * 0.02
            await asyncio.sleep(max(0.0, start + 0.03 - time.monotonic()))
            loud = self.person if self.room is None else self.room(start)
            send = np.full(samples, round(loud * 32767)) * (wave if self.room is None else 1)
            self.on_piece(Piece(send=send.astype(np.int16), room=np.zeros(320, dtype=np.int16), at=start + 0.01,
                                level=loud, talking=loud > 0, voice_on=False, sent=loud > 0))
            self.speaker_at = self.mic_at = time.monotonic()
            n += 1
