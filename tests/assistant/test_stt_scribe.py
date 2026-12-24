"""ElevenLabs Scribe live speech-to-text (littlebot/assistant/stt/scribe.py), with a fake websocket."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import numpy as np

from littlebot.assistant.speech import STTEvent
from littlebot.assistant.stt.scribe import ScribeLive, terms_that_fit

KEY = "test-elevenlabs-key-never-shown"


class Closed(Exception):
    pass


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.inbox: asyncio.Queue[str | None] = asyncio.Queue()
        self.closed = False

    def push(self, kind: str, **more: Any) -> None:
        self.inbox.put_nowait(json.dumps({"message_type": kind, **more}))

    async def send(self, data: str) -> None:
        if self.closed:
            raise Closed("closed")
        self.sent.append(json.loads(data))

    async def recv(self) -> str:
        msg = await self.inbox.get()
        if msg is None:
            raise Closed("connection lost")
        return msg

    async def close(self) -> None:
        self.closed = True
        self.inbox.put_nowait(None)


class Connector:
    def __init__(self) -> None:
        self.ws = FakeWS()
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def __call__(self, url: str, headers: dict[str, str]) -> FakeWS:
        self.calls.append((url, dict(headers)))
        return self.ws


class Events(list):
    def __call__(self, event: STTEvent) -> None:
        self.append(event)


async def settle() -> None:
    for _ in range(8):
        await asyncio.sleep(0)


def _scribe(conn: Connector, cloud: list[bool] | None = None, **kw: Any) -> ScribeLive:
    flag = cloud if cloud is not None else [True]
    return ScribeLive(key=lambda: KEY, cloud_ok=lambda: flag[0], ws_connect=conn, **kw)


async def test_address_key_and_the_extras_that_are_switched_on():
    conn = Connector()
    stream = await _scribe(conn, keyterms=lambda: ["LittleBot", "Amara"]).open(Events())
    (url, headers), = conn.calls
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
    assert parse_qsl(parts.query) == [
        ("model_id", "scribe_v3_live"), ("audio_format", "pcm_16000"), ("language_code", "en"),
        ("commit_strategy", "turn_prediction"), ("filter_background_audio", "true"),
        ("keyterms", "LittleBot"), ("keyterms", "Amara")]
    assert headers == {"xi-api-key": KEY} and KEY not in url and KEY not in repr(_scribe(conn))
    older = dict(parse_qsl(urlsplit(_scribe(conn, model="scribe_v2_realtime", turn_silence_ms=750,
                                            filter_background=False).stream_url()).query))
    assert older["commit_strategy"] == "vad" and older["vad_silence_threshold_secs"] == "0.75"
    assert "filter_background_audio" not in older
    audio = np.full(4000, 0.25, dtype=np.float32)  # 250 ms: two 100 ms messages, the rest waits
    await stream.feed(audio)
    assert [m["message_type"] for m in conn.ws.sent] == ["input_audio_chunk"] * 2
    first = conn.ws.sent[0]
    assert first["commit"] is False and first["sample_rate"] == 16000
    assert len(base64.b64decode(first["audio_base_64"])) == 3200
    await stream.finish()  # the rest, and the turn ends now
    assert conn.ws.sent[-1]["commit"] is True and len(base64.b64decode(conn.ws.sent[-1]["audio_base_64"])) == 1600
    await stream.aclose()
    assert conn.ws.closed


async def test_words_become_turn_events():
    conn, events = Connector(), Events()
    stream = await _scribe(conn).open(events)
    ws = conn.ws
    ws.push("session_started", session_id="s1", config={"model_id": "scribe_v3_live"})
    ws.push("partial_transcript", text="")
    ws.push("partial_transcript", text="What's the", turn_probability=0.1)
    ws.push("partial_transcript", text="What's the")
    ws.push("partial_transcript", text="What's the weather")
    ws.push("committed_transcript", text="What's the weather?")
    ws.push("committed_transcript", text="")  # nothing said: no turn
    ws.push("committed_transcript", text="So then what did they")  # no partial first, and no full stop
    await settle()
    assert events == [STTEvent("start_of_turn"), STTEvent("partial", text="What's the"),
                      STTEvent("partial", text="What's the weather"),
                      STTEvent("end_of_turn", text="What's the weather?"),
                      STTEvent("start_of_turn"), STTEvent("end_of_turn", text="So then what did they", cut_off=True)]
    assert stream.stats()["turn_ends"] == 3
    await stream.aclose()


async def test_reset_forgets_the_turn_and_small_errors_are_passed_over():
    conn, events = Connector(), Events()
    stream = await _scribe(conn).open(events)
    ws = conn.ws
    ws.push("partial_transcript", text="never mind")
    await settle()
    await stream.reset()
    assert ws.sent[-1]["commit"] is True and ws.sent[-1]["audio_base_64"] == ""
    ws.push("committed_transcript", text="Never mind.")  # the forgotten turn's end
    ws.push("partial_transcript", text="Play")
    ws.push("committed_transcript", text="Play music.")
    ws.push("commit_throttled", error="too soon")
    await settle()
    assert [(e.kind, e.text) for e in events] == [("start_of_turn", ""), ("partial", "never mind"),
                                                  ("start_of_turn", ""), ("partial", "Play"),
                                                  ("end_of_turn", "Play music.")]
    ws.push("auth_error", error="bad key")
    await settle()
    assert events[-1] == STTEvent("error", detail="auth")
    await stream.feed(np.zeros(3200, dtype=np.float32))  # nothing more goes out
    assert ws.sent[-1]["commit"] is True
    await stream.aclose()


async def test_cloud_off_and_no_key_and_the_keyterm_limits():
    conn = Connector()
    assert _scribe(conn, cloud=[False]).missing() == "cloud_off"
    assert ScribeLive(key=lambda: "", cloud_ok=lambda: True, ws_connect=conn).missing() == "no_key"
    many = [f"word number {i}" for i in range(200)]
    kept = terms_that_fit(many)
    assert 0 < len(kept) <= 100 and sum(len(t) for t in kept) <= 1000
