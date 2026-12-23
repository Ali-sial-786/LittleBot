"""The sound process of tests/audio/test_duplex_process.py: the real one (littlebot/audio/duplex_process.py) with a
pretend PortAudio, whose microphone hears a quiet copy of what its speaker plays. ``mic`` = "missing": there is none."""

from __future__ import annotations

import collections
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

import numpy as np

from littlebot.audio import duplex_process
from littlebot.audio.duplex import Duplex
from littlebot.audio.errors import AudioDeviceError

LINE: collections.deque[np.ndarray] = collections.deque([np.zeros(960, np.float32)] * 5, maxlen=5)  # 100 ms of air


class Stream:
    latency = 0.02

    def __init__(self, kind: str, **kw: Any) -> None:
        self.kind, self.kw = kind, kw
        self.on = False

    def start(self) -> None:
        self.on = True
        threading.Thread(target=self.run, daemon=True).start()

    def run(self) -> None:
        due = time.monotonic()
        n = self.kw["blocksize"]
        while self.on:
            if self.kind == "out":
                out = np.zeros((n, self.kw["channels"]), dtype=np.float32)
                self.kw["callback"](out, n, None, None)
                LINE.append(out[:, 0].copy())
            else:
                heard = 0.3 * LINE[0].reshape(-1, 3).mean(axis=1)
                self.kw["callback"]((heard * 32767).astype(np.int16)[:, None], n, None, None)
            due += 0.02
            time.sleep(max(0.0, due - time.monotonic()))

    def abort(self) -> None:
        self.on = False

    def close(self) -> None:
        self.on = False


SD = SimpleNamespace(
    check_input_settings=lambda **kw: None, check_output_settings=lambda **kw: None,
    InputStream=lambda **kw: Stream("in", **kw), OutputStream=lambda **kw: Stream("out", **kw))


class Devices:
    def find(self, mic: Any, speaker: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if mic == "missing":
            raise AudioDeviceError("no microphone found")
        return ({"index": 0, "name": "pretend microphone", "default_samplerate": 16000.0, "max_input_channels": 1},
                {"index": 1, "name": "pretend speaker", "default_samplerate": 48000.0, "max_output_channels": 1})

    def forget(self) -> None:
        pass


if __name__ == "__main__":
    sys.exit(duplex_process.main(sys.argv, Devices(), lambda **kw: Duplex(sd=SD, **kw)))
