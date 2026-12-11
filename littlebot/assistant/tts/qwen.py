"""Qwen TTS (Alibaba Cloud Model Studio, Singapore): a backup voice to compare with the others.

Two families, told apart by the model's name, one streamed POST per sentence either way with headers
``Authorization: Bearer <key>`` and ``X-DashScope-SSE: enable`` (read 2026-12-11):

- Qwen-Audio TTS (``qwen-audio-3.1-tts-plus``, the newest; also ``-flash``): https://www.alibabacloud.com/help/en/
  model-studio/qwen-audio-tts-http-api. POST ``https://<workspace id>.ap-southeast-1.maas.aliyuncs.com/api/v1/
  services/audio/tts/SpeechSynthesizer``; body ``model`` and ``input`` with ``text``, ``voice``, ``format: pcm``,
  ``sample_rate: 24000`` and ``language_hints``. The address carries the account's workspace ID
  (``assistant.qwen_workspace_id``): without it this voice is skipped. A voice belongs to one model: Plus has
  longanlingxin_v3.1, longanhuan_v3.1, longanfengyue_v3.1 (female) and xunanchuan_v3.1 (male); the English-named
  ones (Emily_v3.1, Luna_v3.1, Abby_v3.1, Ava_v3.1) belong to ``qwen-audio-3.1-tts-flash``.
- Qwen3 TTS (``qwen3-tts-flash``): https://www.alibabacloud.com/help/en/model-studio/qwen-tts-api. POST
  ``https://dashscope-intl.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation``; ``input`` with
  ``text`` (600 characters at most), ``voice`` (Cherry, Serena, Ethan ...) and ``language_type``.

The answer is server-sent events: each ``data:`` line is JSON whose ``output.audio.data`` is a piece of the sound in
base64 (16-bit mono PCM at 24 kHz). An error is JSON with ``code`` and ``message``. Not tried against the real
service from here.

The key: ``DASHSCOPE_API_KEY`` in .env, or data/dashscope_api_key (chmod 600).
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any, AsyncIterator, Callable

import httpx
import numpy as np

from littlebot.assistant.speech import CloudOk, SpeechError
from littlebot.assistant.speech_http import PCM16Decoder, http_error, status_kind
from littlebot.assistant.tts.base import HttpPcmTTS, Request

BASE_URL = "https://dashscope-intl.aliyuncs.com"
PATH = "/api/v1/services/aigc/multimodal-generation/generation"
AUDIO_HOST = "https://{workspace}.ap-southeast-1.maas.aliyuncs.com"
AUDIO_PATH = "/api/v1/services/audio/tts/SpeechSynthesizer"
WORKSPACE = re.compile(r"^[A-Za-z0-9-]{3,64}$")
RATE = 24000
MAX_CHARS = 600
LANGUAGES = {"en": "English", "zh": "Chinese", "de": "German", "it": "Italian", "pt": "Portuguese", "es": "Spanish",
             "ja": "Japanese", "ko": "Korean", "fr": "French", "ru": "Russian"}


class QwenTTS(HttpPcmTTS):
    name = "qwen"
    sample_rate = RATE
    warm_url = BASE_URL + "/"

    def __init__(self, *, key: Callable[[], str], cloud_ok: CloudOk, model: str = "qwen-audio-3.1-tts-plus",
                 voice: str = "longanhuan_v3.1", language: str = "en", workspace: str = "",
                 base_url: str = "", transport: Any = None) -> None:
        super().__init__(key=key, cloud_ok=cloud_ok, transport=transport)
        self.model = model
        self.voice = voice
        self.language = language
        self.workspace = workspace.strip() if WORKSPACE.match(workspace.strip()) else ""
        self.audio_family = model.lower().startswith("qwen-audio")
        if base_url:
            self.base_url = base_url.rstrip("/")
        elif self.audio_family:
            self.base_url = AUDIO_HOST.format(workspace=self.workspace) if self.workspace else ""
        else:
            self.base_url = BASE_URL
        if self.base_url:
            self.warm_url = self.base_url + "/"

    def missing(self) -> str | None:
        why = super().missing()
        if why is None and not self.base_url:
            return "no_workspace"  # assistant.qwen_workspace_id isn't set
        return why

    def request(self, text: str, key: str) -> Request:
        headers = {"Authorization": f"Bearer {key}", "X-DashScope-SSE": "enable"}
        lang = (self.language or "")[:2].lower()
        if self.audio_family:
            spoken: dict[str, Any] = {"text": text, "voice": self.voice, "format": "pcm", "sample_rate": RATE}
            if lang:
                spoken["language_hints"] = [lang]
            return Request(self.base_url + AUDIO_PATH, headers, {"model": self.model, "input": spoken})
        body = {"model": self.model, "input": {"text": text[:MAX_CHARS], "voice": self.voice,
                                               "language_type": LANGUAGES.get(lang, "Auto")}}
        return Request(self.base_url + PATH, headers, body)

    async def stream(self, text: str) -> AsyncIterator[np.ndarray]:
        why = self.missing()
        if why:
            raise SpeechError(why)
        req = self.request(text, self._key_value())
        decoder = PCM16Decoder()
        try:
            async with self._http.get().stream("POST", req.url, json=req.body, headers=req.headers) as resp:
                if resp.status_code != 200:
                    raise SpeechError(status_kind(resp.status_code), f"HTTP {resp.status_code}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        event = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get("code"):  # an error in the stream: its code is a short word, never the text
                        raise SpeechError(_error_kind(str(event.get("code"))), "refused")
                    out = event.get("output") if isinstance(event.get("output"), dict) else {}
                    audio = out.get("audio") if isinstance(out.get("audio"), dict) else {}
                    data = audio.get("data")
                    if isinstance(data, str) and data:
                        try:
                            chunk = decoder.decode(base64.b64decode(data))
                        except (binascii.Error, ValueError):
                            raise SpeechError("bad_audio", "not sound") from None
                        if len(chunk):
                            yield chunk
        except httpx.HTTPError as e:
            raise http_error(e) from None


def _error_kind(code: str) -> str:
    c = code.lower()
    if "apikey" in c or "api_key" in c or "unauthorized" in c or "accessdenied" in c:
        return "auth"
    if "throttl" in c or "ratequota" in c or "limit" in c:
        return "rate_limit"
    if "quota" in c or "arrearage" in c or "balance" in c:
        return "quota"
    if "invalidparameter" in c:
        return "bad_request"
    return "failed"


__all__ = ["QwenTTS"]
