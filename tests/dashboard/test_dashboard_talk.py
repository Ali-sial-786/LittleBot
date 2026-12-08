"""Talking to LittleBot through the dashboard's microphone button (POST /api/assistant/talk)."""

from __future__ import annotations

import io
import wave

import numpy as np
import pytest

from littlebot.assistant.speech import STTEvent


def wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    pcm = (np.sin(2 * np.pi * 300 * t) * 12000).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class Stream:
    def __init__(self, on_event, text):
        self.on_event, self.text, self.fed = on_event, text, 0

    async def feed(self, samples):
        self.fed += len(samples)

    async def finish(self):
        self.on_event(STTEvent("end_of_turn", self.text))

    async def reset(self):
        pass

    async def aclose(self):
        pass


class STT:
    name = "fake"

    def __init__(self, text):
        self.text, self.streams = text, []

    def missing(self):
        return None

    async def open(self, on_event):
        self.streams.append(Stream(on_event, self.text))
        return self.streams[-1]


pytest.importorskip("av")


async def test_a_spoken_message_is_heard_and_answered(dctx, authed):
    from test_dashboard_assistant import _install

    svc = _install(dctx)
    dctx.privacy.set(cloud_enabled=True)
    stt = STT("what time is it")
    svc._stt_factory = lambda: stt
    asked = []

    async def handle_text(text, *, speak=False, source="dashboard"):
        asked.append((text, speak))
        return {"reply": "It's 3 o'clock.", "tools": [], "error": None}

    svc.handle_text = handle_text
    r = await authed.post("/api/assistant/talk?speak=true", content=wav(), headers={"Content-Type": "audio/wav"})
    assert r.status_code == 200, r.text
    assert r.json()["heard"] == "what time is it" and r.json()["reply"] == "It's 3 o'clock."
    assert asked == [("what time is it", True)]
    assert stt.streams[0].fed >= 16000 + 16000  # the recording and a second of quiet after it

    stt.text = ""
    r = await authed.post("/api/assistant/talk", content=wav(), headers={"Content-Type": "audio/wav"})
    assert r.status_code == 200 and r.json()["error"] == "nothing_heard" and len(asked) == 1

    r = await authed.post("/api/assistant/talk", content=b"not audio", headers={"Content-Type": "audio/wav"})
    assert r.status_code == 422


async def test_an_answer_in_littlebots_voice_for_the_phone(dctx, authed):
    import base64

    from test_dashboard_assistant import _install

    svc = _install(dctx)
    dctx.privacy.set(cloud_enabled=True)

    class TTS:
        sample_rate = 48000

        async def stream(self, text):
            yield np.full(4800, 0.25, dtype=np.float32)

    svc._tts = TTS()
    r = await authed.post("/api/assistant/voice", json={"text": "It's 3 o'clock."})
    assert r.status_code == 200, r.text
    with wave.open(io.BytesIO(base64.b64decode(r.json()["audio"]))) as w:
        assert w.getframerate() == 24000 and w.getnframes() == 2400 and w.getnchannels() == 1
    dctx.privacy.set(cloud_enabled=False)
    assert (await authed.post("/api/assistant/voice", json={"text": "hi"})).status_code == 403


async def test_talk_streams_the_answer_sentence_by_sentence_with_its_sound(dctx, authed):
    import json

    from test_dashboard_assistant import _install

    svc = _install(dctx)
    dctx.privacy.set(cloud_enabled=True)
    svc._stt_factory = lambda: STT("tell me two things")

    class TTS:
        sample_rate = 24000

        async def stream(self, text):
            yield np.full(240, 0.25, dtype=np.float32)

    svc._tts = TTS()

    async def handle_text(text, *, speak=False, source="dashboard", on_sentence=None):
        on_sentence("One.")
        on_sentence("Two.")
        return {"reply": "One. Two.", "tools": [], "error": None}

    svc.handle_text = handle_text
    r = await authed.post("/api/assistant/talk?stream=true&voice=true", content=wav(),
                          headers={"Content-Type": "audio/wav"})
    assert r.status_code == 200, r.text
    events = [json.loads(x) for x in r.text.splitlines()]
    assert events[0] == {"heard": "tell me two things"}
    assert [e["sentence"] for e in events if "sentence" in e] == ["One.", "Two."]
    assert len([e for e in events if "audio" in e]) == 2
    assert events[-1]["done"] is True and events[-1]["reply"] == "One. Two."
