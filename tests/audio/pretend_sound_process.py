"""The sound process of tests/audio/test_duplex_process.py: the real one (littlebot/audio/duplex_process.py) with a
pretend PortAudio, whose microphone hears a quiet copy of what its speaker plays. While nothing opens the speaker,
"another program" plays a noise on it, which the speaker's monitor records. ``mic`` = "missing": there is none;
"stuck": looking for it never ends; "single": only one can have it at a time."""

from __future__ import annotations

import collections
import contextlib
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

import numpy as np

from littlebot.audio import duplex_process
from littlebot.audio.duplex import Duplex
from littlebot.audio.errors import AudioDeviceError
from littlebot.audio.listening import Listening

MIC, SPEAKER, MONITOR, SINGLE = 0, 1, 2, 3


class Card:
    """All pretend devices on one clock: every 20 ms the speaker plays, its monitor hears that and, 100 ms later and
    quieter, the microphone does."""

    def __init__(self) -> None:
        self.streams: list[Stream] = []
        self.air: collections.deque[np.ndarray] = collections.deque([np.zeros(960, np.float32)] * 5, maxlen=5)
        self.noise = np.random.default_rng(5)
        threading.Thread(target=self.run, daemon=True).start()

    def on(self, device: int) -> list[Stream]:
        return [s for s in list(self.streams) if s.kw["device"] == device]

    def run(self) -> None:
        due = time.monotonic()
        while True:
            played = np.zeros(960, dtype=np.float32)
            for s in self.on(SPEAKER):
                out = np.zeros((960, s.kw["channels"]), dtype=np.float32)
                s.kw["callback"](out, 960, None, None)
                played += out[:, 0]
            if not self.on(SPEAKER):
                played = (0.1 * self.noise.standard_normal(960)).astype(np.float32)
            for s in self.on(MONITOR):
                s.kw["callback"](played[:, None].copy(), 960, None, None)
            self.air.append(played)
            heard = 0.3 * self.air[0].reshape(-1, 3).mean(axis=1)
            for s in self.on(MIC) + self.on(SINGLE):
                s.kw["callback"]((heard * 32767).astype(np.int16)[:, None], 320, None, None)
            due += 0.02
            time.sleep(max(0.0, due - time.monotonic()))


class Stream:
    latency = 0.02

    def __init__(self, **kw: Any) -> None:
        self.kw = kw
        if kw["device"] == SINGLE and CARD.on(SINGLE):
            raise OSError("Device unavailable")

    def start(self) -> None:
        CARD.streams.append(self)

    def abort(self) -> None:
        if self in CARD.streams:
            CARD.streams.remove(self)

    close = abort


def check_input(**kw: Any) -> None:
    if kw["samplerate"] != (16000 if kw["device"] in (MIC, SINGLE) else 48000):
        raise ValueError("Invalid sample rate")


SD = SimpleNamespace(check_input_settings=check_input, check_output_settings=lambda **kw: None, InputStream=Stream,
                     OutputStream=Stream)


class Devices:
    monitor = {"index": MONITOR, "name": "what the pretend speaker plays", "default_samplerate": 48000.0}
    around_monitor = contextlib.nullcontext()

    def find(self, mic: Any, speaker: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if mic == "missing":
            raise AudioDeviceError("no microphone found")
        if mic == "stuck":
            time.sleep(60)
        index = SINGLE if mic == "single" else MIC
        return ({"index": index, "name": "pretend microphone", "default_samplerate": 16000.0, "max_input_channels": 1},
                {"index": SPEAKER, "name": "pretend speaker", "default_samplerate": 48000.0, "max_output_channels": 1})

    def forget(self) -> None:
        pass

    def astray(self, mic: Any, speaker: Any) -> bool:
        return (mic, speaker) == ("the USB microphone", None)


if __name__ == "__main__":
    CARD = Card()
    sys.exit(duplex_process.main(sys.argv, Devices(), lambda **kw: Duplex(sd=SD, **kw),
                                 lambda **kw: Listening(sd=SD, **kw)))
