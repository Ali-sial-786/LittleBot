"""ElevenLabs (cloud): very natural voices. Eleven v4 Turbo by default (about 100 ms of model time, ElevenLabs'
figure), Flash v2.5 behind it.

One streamed POST per sentence to ``/v1/text-to-speech/{voice_id}/stream?output_format=pcm_24000`` (API reference:
https://elevenlabs.io/docs/api-reference/text-to-speech/stream, read 2026-12-11): header ``xi-api-key``; body
``text``, ``model_id`` and ``language_code`` (ignored by a model that doesn't take it, but not accepted by
multilingual v2). The answer is raw 16-bit PCM at 24 kHz as it is made (44.1 kHz needs the Pro plan; the chain
resamples to 48 kHz).

ElevenLabs' models page says v4 Turbo "is available via the Text to Dialogue websocket" and doesn't say whether
this endpoint takes it. So: when the request for ``model`` is refused as a bad request (400, 404, 422),
``fallback_model`` is asked instead, for that sentence and the rest of the run, and the log says so once.

The key: ``ELEVENLABS_API_KEY`` in .env, or data/elevenlabs_api_key (chmod 600).
"""

from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Callable
from urllib.parse import quote

import numpy as np

from littlebot.assistant.speech import CloudOk, SpeechError
from littlebot.assistant.tts.base import HttpPcmTTS, Request

log = logging.getLogger("littlebot.assistant.tts")

BASE_URL = "https://api.elevenlabs.io"
RATE = 24000
FORMAT = "pcm_24000"


class ElevenLabsTTS(HttpPcmTTS):
    name = "elevenlabs"
    sample_rate = RATE
    warm_url = BASE_URL + "/"

    def __init__(self, *, key: Callable[[], str], cloud_ok: CloudOk, model: str = "eleven_v4_turbo",
                 voice: str = "cgSgspJ2msm6clMCkdW9", language: str = "en", base_url: str = BASE_URL,
                 fallback_model: str = "eleven_flash_v2_5", transport: Any = None) -> None:
        super().__init__(key=key, cloud_ok=cloud_ok, transport=transport)
        self.model = model
        self.fallback_model = fallback_model if fallback_model and fallback_model != model else ""
        self.voice = voice
        self.language = language
        self.base_url = base_url.rstrip("/")

    def request(self, text: str, key: str) -> Request:
        body: dict[str, Any] = {"text": text, "model_id": self.model}
        if self.language and "multilingual_v2" not in self.model:
            body["language_code"] = self.language
        url = f"{self.base_url}/v1/text-to-speech/{quote(self.voice, safe='')}/stream"
        return Request(url, {"xi-api-key": key}, body, params={"output_format": FORMAT})

    async def stream(self, text: str) -> AsyncIterator[np.ndarray]:
        started = False
        try:
            async for chunk in super().stream(text):
                started = True
                yield chunk
            return
        except SpeechError as e:
            if started or not self.fallback_model or e.kind != "bad_request":
                raise
            log.warning("assistant tts: elevenlabs refused %s over this endpoint (%s); using %s from now on",
                        self.model[:40], e.detail if hasattr(e, "detail") else e.kind, self.fallback_model[:40])
            self.model, self.fallback_model = self.fallback_model, ""
        async for chunk in super().stream(text):
            yield chunk


__all__ = ["ElevenLabsTTS"]
