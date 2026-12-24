"""A whole live call through LittleBot's own ears: which sound it uses, the way of the voice from the network to
the speaker, and what happens when the ears can't be used.

A real aiortc call over this machine (chatgpt_helpers.FakeOpenAI) with a pretend sound process: no devices.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest

pytest.importorskip("aiortc")

from chatgpt_helpers import FakeLiveAudio, FakeOpenAI, FakeProvider, signed_in_auth  # noqa: E402

import littlebot.audio.duplex_process as duplex_process  # noqa: E402
import littlebot.chatgpt.live_audio as live_audio  # noqa: E402
from littlebot.audio.duplex import FRAME, RATE, Piece  # noqa: E402
from littlebot.audio.errors import AudioDeviceError  # noqa: E402
from littlebot.chatgpt.full_duplex import FullDuplexAudio  # noqa: E402
from littlebot.chatgpt.live import EARS_MEMORY, LiveVoiceService  # noqa: E402

pytestmark = pytest.mark.timeout(60)


class PretendProcess:
    """The sound process as a call sees it. Microphone: ``person`` (a loudness) while somebody talks."""

    def __init__(self) -> None:
        self.settings: Any = None
        self.delay: int | None = None
        self.drift = 0.0
        self.usual_level: float | None = None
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
        t0, n = time.monotonic(), 0
        while True:
            loud = self.person
            send = np.full(FRAME, int(loud * 32767), dtype=np.int16) * np.where(np.arange(FRAME) % 96 < 48, 1, -1)
            self.on_piece(Piece(send=send.astype(np.int16), room=np.zeros(320, dtype=np.int16), at=time.monotonic(),
                                level=loud, talking=loud > 0, voice_on=False, sent=loud > 0))
            self.speaker_at = self.mic_at = time.monotonic()
            n += 1
            await asyncio.sleep(max(0.0, t0 + n * FRAME / RATE - time.monotonic()))


class Lending:
    """The audio service, as far as a call needs it."""

    def __init__(self, sound: Any = None) -> None:
        if sound is not None:
            self.sound_process = lambda: sound

    async def suspend(self, owner: str, wait: float = 1.5) -> None:
        pass

    def resume(self, owner: str) -> None:
        pass

    def status(self) -> dict[str, Any]:
        return {"volume": 0.5}


async def wait_for(cond: Any, timeout: float = 15.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not cond():
        assert asyncio.get_running_loop().time() < deadline, "condition not met in time"
        await asyncio.sleep(0.02)


@pytest.fixture
async def call(ctx, tmp_path):
    ctx.privacy.set(cloud_enabled=True)
    server, sound = FakeOpenAI(), PretendProcess()
    ctx.audio = Lending(sound)
    svc = LiveVoiceService(ctx, auth=signed_in_auth(tmp_path), transport=httpx.MockTransport(server),
                           provider=FakeProvider())
    await svc.start()

    async def connect() -> Any:
        result = await svc.start_session(parent_present=True)
        assert result["ok"], result
        await wait_for(lambda: server.channel_ready.is_set() and svc.status().get("phase") == "listening")
        return svc._call

    yield SimpleNamespace(svc=svc, server=server, sound=sound, connect=connect, ctx=ctx)
    await svc.stop()
    await server.close()


def pitch(x: np.ndarray, rate: int = RATE) -> float:
    spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return float(np.argmax(spectrum)) * rate / len(x)


async def test_the_voice_goes_from_the_packets_straight_to_the_ears_and_their_words_to_chatgpt(call, caplog):
    with caplog.at_level(logging.INFO, logger="littlebot.chatgpt.live"):
        c = await call.connect()
    assert isinstance(c.audio, FullDuplexAudio) and c.audio.engine is call.sound
    assert "own ears" in caplog.text
    await wait_for(lambda: len(call.sound.voice) > 40)
    assert c._voice_in is not None and c._voice_in.packets > 30 and c._voice_in.lost == 0  # not aiortc's buffer
    heard = np.concatenate(call.sound.voice[10:40])
    assert heard.dtype == np.float32 and pitch(heard) == pytest.approx(440, abs=5)
    assert 0.15 < np.abs(heard).max() < 0.35  # 8000 of 32768: the voice as it was sent, no louder or softer
    # and the other way: what the ears heard in the room
    quiet = len(call.server.heard)
    call.sound.person = 0.2
    await wait_for(lambda: any(np.abs(f).max() > 2000 for f in call.server.heard[quiet:]))
    await call.svc.stop_session()
    assert call.sound.user is None and "quit" not in call.sound.calls  # the audio service's process, kept running


async def test_what_the_ears_measured_is_there_for_the_next_call(call):
    c = await call.connect()
    assert call.sound.knew == [(None, "")]
    await call.svc.stop_session()
    saved = call.ctx.settings.get(EARS_MEMORY)
    assert saved["usual_level"] == 0.03 and saved["devices"] == "ReSpeaker Lite / UACDemoV1.0"
    call.ctx.settings.set(EARS_MEMORY, {**saved, "delay": 2720})
    call.server.channel_ready.clear()
    c = await call.connect()
    assert call.sound.knew[1] == (2720, "ReSpeaker Lite / UACDemoV1.0")
    assert c.audio.memory.usual_level == 0.03


async def test_devices_the_ears_cannot_open_leave_the_call_as_it_was_before_them(call, monkeypatch, caplog):
    before = FakeLiveAudio()
    monkeypatch.setattr(live_audio, "LiveAudio", type("Before", (), {"__new__": lambda cls, **kw: before}))
    monkeypatch.setattr(FullDuplexAudio, "open_retry_s", 0.0, raising=False)
    call.sound.broken = 1000
    with caplog.at_level(logging.WARNING, logger="littlebot.chatgpt.live"):
        c = await call.connect()
    assert c.audio is before and before.opened
    assert "own ears could not start" in caplog.text
    await wait_for(lambda: before.frames > 10)  # and its voice comes in aiortc's own way
    assert before.peak > 1000
    assert call.svc.status()["ears_failed"]  # littlebot/core/health.py tells the parent
    await call.svc.stop_session()
    call.sound.broken = 0
    call.server.channel_ready.clear()
    c = await call.connect()
    assert isinstance(c.audio, FullDuplexAudio) and call.svc.status()["ears_failed"] is None


async def test_ears_off_uses_the_way_before_them(call):
    call.ctx.config.audio.ears = "off"
    audio = call.svc._default_audio()
    assert type(audio) is live_audio.LiveAudio


async def test_without_an_audio_service_to_share_with_the_call_has_its_own_process(call, monkeypatch):
    made: list[PretendProcess] = []

    def make(**kw: Any) -> PretendProcess:
        made.append(PretendProcess())
        return made[-1]

    monkeypatch.setattr(duplex_process, "DuplexProcess", make)
    call.ctx.audio = Lending()
    first = await call.connect()
    assert first.audio.engine is made[0]
    await call.svc.stop_session()
    call.server.channel_ready.clear()
    second = await call.connect()
    assert second.audio.engine is made[0] and len(made) == 1  # kept between calls: the next one starts at once
    await call.svc.stop()
    assert made[0].calls[-1] == "quit"


async def test_aiortcs_own_way_is_used_when_the_packets_cannot_be_taken(call, monkeypatch, caplog):
    import littlebot.chatgpt.voice_rtp as voice_rtp

    monkeypatch.setattr(voice_rtp, "load_opus", lambda: None)
    with caplog.at_level(logging.INFO, logger="littlebot.chatgpt.live"):
        c = await call.connect()
    assert c._voice_in is None and "aiortc's own buffer" in caplog.text
    await wait_for(lambda: len(call.sound.voice) > 40)
    assert pitch(np.concatenate(call.sound.voice[10:40])) == pytest.approx(440, abs=5)
