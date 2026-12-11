"""ElevenLabs Scribe v3 Live (cloud): streaming speech-to-text, a backup to AssemblyAI and a second opinion on it.

API (https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime and the realtime guides,
read 2026-12-11): a websocket to ``wss://api.elevenlabs.io/v1/speech-to-text/realtime`` with header ``xi-api-key``
and the query ``model_id`` (scribe_v3_live, or scribe_v2_realtime), ``audio_format=pcm_16000``, ``language_code``,
``commit_strategy`` and ``keyterms`` (repeated; 100 terms and 1000 characters at most). The audio goes up as JSON:
``{"message_type": "input_audio_chunk", "audio_base_64": ..., "commit": false, "sample_rate": 16000}`` (100 ms a
message here); the same with ``commit: true`` and no audio ends the turn now. It answers with ``session_started``,
``partial_transcript`` (``text``: the turn so far), ``committed_transcript`` (``text``: the turn, finished), and
errors as their own message types (``auth_error``, ``quota_exceeded``, ``rate_limited`` ...) with an ``error`` text.

What is off by default there and on here, because it helps a robot in a living room:
- ``commit_strategy=turn_prediction`` (Scribe v3 Live only): it judges from the words whether they have finished,
  instead of waiting to be told (the default, "manual") or for a fixed quiet ("vad", used for other models, with
  ``vad_silence_threshold_secs`` from assistant.assemblyai_max_turn_silence_ms);
- ``filter_background_audio=true``: the TV and far-off voices are filtered before the words are made;
- ``keyterms``: the family's names and LittleBot's words, heard harder for (billed a little extra).

There is no "speech started" message: a turn's first words are its ``start_of_turn``. No word confidences either
(they come only with timestamps, as a second message per turn). Not tried against the real service from here.

The key: ``ELEVENLABS_API_KEY`` (the same key as the ElevenLabs voice). Price: about $0.22 an hour while the
connection is open (ElevenLabs' pricing, 2026-12-11).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any, Callable, Sequence
from urllib.parse import urlencode

import numpy as np

from littlebot.assistant.keyterms import fit
from littlebot.assistant.speech import STT_RATE, CloudOk, OnEvent, SpeechError, STTEvent
from littlebot.assistant.speech_http import is_allowed
from littlebot.assistant.stt.base import emit
from littlebot.assistant.stt.deepgram import WsConnect, connect_websocket, websockets_installed, ws_error
from littlebot.audio import dsp

log = logging.getLogger("littlebot.assistant.stt.scribe")

URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
PACKET_MS = 100
PACKET_BYTES = STT_RATE * 2 * PACKET_MS // 1000
OPEN_TIMEOUT_S = 5.0
CLOSE_WAIT_S = 1.0
MAX_TERMS = 100
MAX_TERM_CHARS_TOTAL = 1000
# message types that end the stream, as a SpeechError kind; the others with an ``error`` are logged and passed over
# (commit_throttled, insufficient_audio_activity: an end-the-turn that had nothing to end)
FATAL = {"auth_error": "auth", "quota_exceeded": "quota", "rate_limited": "rate_limit",
         "resource_exhausted": "rate_limit", "queue_overflow": "server_error", "transcriber_error": "server_error",
         "session_time_limit_exceeded": "closed", "invalid_request": "bad_request", "unaccepted_terms": "auth",
         "chunk_size_exceeded": "bad_request", "error": "server_error"}


def _chunk(pcm: bytes, commit: bool = False) -> str:
    return json.dumps({"message_type": "input_audio_chunk", "audio_base_64": base64.b64encode(pcm).decode("ascii"),
                       "commit": commit, "sample_rate": STT_RATE})


def terms_that_fit(terms: Sequence[str]) -> list[str]:
    """At most 100 keyterms and 1000 characters in all."""
    out: list[str] = []
    total = 0
    for t in fit(terms):
        if len(out) >= MAX_TERMS or total + len(t) > MAX_TERM_CHARS_TOTAL:
            break
        out.append(t)
        total += len(t)
    return out


class ScribeStream:
    """One session's ``STTStream`` over an open Scribe websocket."""

    def __init__(self, ws: Any, on_event: OnEvent, *, cloud_ok: CloudOk) -> None:
        self._ws = ws
        self._on_event = on_event
        self._cloud_ok = cloud_ok
        self._buf = bytearray()
        self._in_turn = False
        self._partial = ""
        self._drop_next = False  # reset(): the turn being ended is forgotten, not handed on
        self._closed = False
        self._failed = False
        self.packets = 0
        self._seen: dict[str, int] = {}
        self._reader: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._reader = asyncio.create_task(self._read())

    def stats(self) -> dict[str, float]:
        seen = self._seen
        return {"packets": self.packets, "messages": sum(seen.values()),
                "with_words": seen.get("partial_transcript", 0), "turn_ends": seen.get("committed_transcript", 0),
                "errors": seen.get("errors", 0)}

    async def feed(self, samples: np.ndarray) -> None:
        if self._closed or self._failed:
            return
        self._buf += dsp.to_int16(np.asarray(samples, dtype=np.float32).reshape(-1)).tobytes()
        while len(self._buf) >= PACKET_BYTES and not self._failed:
            packet = bytes(self._buf[:PACKET_BYTES])
            del self._buf[:PACKET_BYTES]
            await self._send(_chunk(packet), audio=True)

    async def finish(self) -> None:
        if self._closed or self._failed:
            return
        packet, self._buf = bytes(self._buf), bytearray()
        if self._in_turn or packet:
            await self._send(_chunk(packet, commit=True), audio=bool(packet))

    async def reset(self) -> None:
        self._partial = ""
        if self._in_turn:
            self._in_turn = False
            self._drop_next = True
            if not (self._closed or self._failed):
                await self._send(_chunk(b"", commit=True))

    async def set_keyterms(self, terms: Sequence[str]) -> None:
        if self._closed or self._failed:
            return
        terms = terms_that_fit(terms)
        if terms:
            await self._send(json.dumps({"message_type": "update_keyterms", "keyterms": terms}))

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._buf = bytearray()
        reader = self._reader
        if reader is not None and not reader.done():
            reader.cancel()
        try:
            await asyncio.wait_for(self._ws.close(), CLOSE_WAIT_S)
        except Exception:  # noqa: BLE001
            log.debug("scribe: closing the websocket failed", exc_info=True)

    async def _send(self, data: str, *, audio: bool = False) -> None:
        if not is_allowed(self._cloud_ok):
            await self._fail("cloud_off")
            return
        try:
            await self._ws.send(data)
            if audio:
                self.packets += 1
        except Exception as e:  # noqa: BLE001
            await self._fail(ws_error(e).kind)

    async def _read(self) -> None:
        try:
            while True:
                msg = await self._ws.recv()
                if isinstance(msg, (bytes, bytearray)):
                    continue
                try:
                    data = json.loads(msg)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    await self._handle(data)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - the connection ended
            if not self._closed:
                await self._fail(ws_error(e).kind)

    async def _handle(self, m: dict[str, Any]) -> None:
        kind = str(m.get("message_type") or "")
        self._seen[kind] = self._seen.get(kind, 0) + 1
        if self._closed:
            return
        if kind == "partial_transcript":
            text = str(m.get("text") or "").strip()
            if not text or self._drop_next:
                return
            if not self._in_turn:
                self._in_turn = True
                await emit(self._on_event, STTEvent("start_of_turn"))
            if text != self._partial:
                self._partial = text
                await emit(self._on_event, STTEvent("partial", text=text))
        elif kind == "committed_transcript":
            text = str(m.get("text") or "").strip()
            if self._drop_next:
                self._drop_next = False
                return
            was, self._in_turn, self._partial = self._in_turn, False, ""
            if not text and not was:
                return  # an end-the-turn with nothing said
            if text and not was:
                await emit(self._on_event, STTEvent("start_of_turn"))
            cut = bool(text) and not text.rstrip("\"'”’) ").endswith((".", "?", "!", "…"))
            await emit(self._on_event, STTEvent("end_of_turn", text=text, cut_off=cut))
        elif kind == "session_started":
            cfg = m.get("config") if isinstance(m.get("config"), dict) else {}
            log.debug("scribe: connected (%s)", str(cfg.get("model_id") or "?")[:40])
        elif "error" in m or kind in FATAL:
            self._seen["errors"] = self._seen.get("errors", 0) + 1
            if kind in FATAL:
                log.warning("scribe: %s", kind)
                await self._fail(FATAL[kind])
            else:
                self._drop_next = False
                log.info("scribe: %s (carrying on)", kind[:40] or "?")

    async def _fail(self, kind: str) -> None:
        if self._failed or self._closed:
            return
        self._failed = True
        log.warning("assistant stt: elevenlabs stopped (%s)", kind)
        await emit(self._on_event, STTEvent("error", detail=kind))


class ScribeLive:
    """The Scribe ``STTProvider`` (``streaming``: it finds the end of a turn itself)."""

    name = "elevenlabs"
    streaming = True
    is_cloud = True

    def __init__(self, *, key: Callable[[], str], cloud_ok: CloudOk, model: str = "scribe_v3_live",
                 language: str = "en", turn_silence_ms: int = 750, filter_background: bool = True,
                 keyterms: Sequence[str] | Callable[[], Sequence[str]] = (), url: str = URL,
                 ws_connect: WsConnect | None = None, open_timeout: float = OPEN_TIMEOUT_S) -> None:
        self._key = key
        self._cloud_ok = cloud_ok
        self.model = model
        self.language = language
        self.turn_silence_ms = turn_silence_ms
        self.filter_background = filter_background
        self._keyterms = keyterms
        self.url = url
        self._ws_connect = ws_connect
        self.open_timeout = open_timeout

    def __repr__(self) -> str:  # never the key
        return f"ScribeLive(model={self.model!r})"

    def _key_value(self) -> str:
        try:
            return str(self._key() or "")
        except Exception:  # noqa: BLE001
            return ""

    @property
    def keyterms(self) -> list[str]:
        terms = self._keyterms
        if callable(terms):
            try:
                terms = terms()
            except Exception:  # noqa: BLE001 - it listens without them
                log.debug("scribe: gathering the keyterms failed", exc_info=True)
                terms = ()
        return terms_that_fit(terms)

    def missing(self) -> str | None:
        if not self._key_value():
            return "no_key"
        if self._ws_connect is None and not websockets_installed():
            return "not_installed"
        if not is_allowed(self._cloud_ok):
            return "cloud_off"
        return None

    def stream_url(self, keyterms: Sequence[str] | None = None) -> str:
        params: list[tuple[str, Any]] = [("model_id", self.model), ("audio_format", f"pcm_{STT_RATE}")]
        if self.language:
            params.append(("language_code", self.language[:2].lower()))
        if "v3" in self.model:
            params.append(("commit_strategy", "turn_prediction"))
        else:
            params += [("commit_strategy", "vad"),
                       ("vad_silence_threshold_secs", round(min(3.0, max(0.3, self.turn_silence_ms / 1000)), 2))]
        if self.filter_background:
            params.append(("filter_background_audio", "true"))
        params += [("keyterms", t) for t in (self.keyterms if keyterms is None else keyterms)]
        return f"{self.url}?{urlencode(params)}"

    async def open(self, on_event: OnEvent) -> ScribeStream:
        why = self.missing()
        if why:
            raise SpeechError(why)
        connect = self._ws_connect or connect_websocket
        terms = self.keyterms
        try:
            ws = await asyncio.wait_for(connect(self.stream_url(terms), {"xi-api-key": self._key_value()}),
                                        self.open_timeout)
        except Exception as e:  # noqa: BLE001
            err = ws_error(e)
            log.warning("assistant stt: elevenlabs did not connect (%s)", err.kind)
            raise err from None
        log.info("assistant stt: elevenlabs (%s) listening for %d keyterms", self.model[:40], len(terms))
        stream = ScribeStream(ws, on_event, cloud_ok=self._cloud_ok)
        stream.start()
        return stream


__all__ = ["ScribeLive", "ScribeStream", "terms_that_fit"]
