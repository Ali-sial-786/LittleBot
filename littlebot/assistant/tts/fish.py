"""Fish Audio (cloud): S3 Pro, a natural voice; a backup voice to compare with Cartesia and ElevenLabs.

One streamed POST per sentence to ``https://api.fish.audio/v1/tts`` (the service's own schema,
https://api.fish.audio/openapi.json, read 2026-12-11): headers ``Authorization: Bearer <key>`` and ``model``
(s3-pro; an unknown one falls back to it); a JSON body with ``text``, ``format: pcm`` (16-bit mono), ``sample_rate``
(24000), ``latency`` (low | normal | balanced) and, to choose a voice, ``reference_id`` (a voice model's ID from
fish.audio; without one the service uses its own default voice). The answer is the sound itself, sent as it is
made. Not tried against the real service from here.

The key: ``FISH_API_KEY`` in .env, or data/fish_api_key (chmod 600).
"""

from __future__ import annotations

from typing import Any, Callable

from littlebot.assistant.speech import CloudOk
from littlebot.assistant.tts.base import HttpPcmTTS, Request

BASE_URL = "https://api.fish.audio"
RATE = 24000


class FishTTS(HttpPcmTTS):
    name = "fish"
    sample_rate = RATE
    warm_url = BASE_URL + "/"

    def __init__(self, *, key: Callable[[], str], cloud_ok: CloudOk, model: str = "s3-pro", voice: str = "",
                 latency: str = "balanced", base_url: str = BASE_URL, transport: Any = None) -> None:
        super().__init__(key=key, cloud_ok=cloud_ok, transport=transport)
        self.model = model
        self.voice = voice
        self.latency = latency if latency in ("low", "normal", "balanced") else "balanced"
        self.base_url = base_url.rstrip("/")

    def request(self, text: str, key: str) -> Request:
        body: dict[str, Any] = {"text": text, "format": "pcm", "sample_rate": RATE, "latency": self.latency}
        if self.voice:
            body["reference_id"] = self.voice
        return Request(f"{self.base_url}/v1/tts", {"Authorization": f"Bearer {key}", "model": self.model}, body)


__all__ = ["FishTTS"]
