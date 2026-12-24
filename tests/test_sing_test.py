"""scripts/sing_test.py: one verse sung by every service that might (fake services, no network)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import httpx
from pydantic import SecretStr

from littlebot.testing import make_test_context

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("sing_test", ROOT / "scripts" / "sing_test.py")
sing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sing)  # type: ignore[union-attr]


def _ctx(cloud: bool = True):
    ctx = make_test_context(privacy={"cloud_enabled": cloud})
    ctx.settings.set("privacy.cloud_enabled", cloud)
    ctx.config.openai_api_key = SecretStr("openai-secret")
    ctx.config.elevenlabs_api_key = SecretStr("eleven-secret")
    return ctx


def test_each_service_sings_the_verse_and_a_refusal_is_only_its_own(tmp_path, capsys):
    asked = []

    def answer(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        asked.append((req.url.host, req.url.path, body))
        if body.get("model_id") == "eleven_v4":
            return httpx.Response(400, json={"detail": "not here"})
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, content=b"\x01\x10" * 24000)

    results = asyncio.run(sing.run(_ctx(), tmp_path, httpx.MockTransport(answer)))
    assert {n for n, r in results.items() if r.startswith("failed")} == {"v4"} and "HTTP 400" in results["v4"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["music.mp3", "now.wav", "v3.wav", "v4-turbo.wav"]
    assert "Sing these words" in asked[0][2]["instructions"]
    assert [b["model_id"] for _, _, b in asked[1:4]] == ["eleven_v4_turbo", "eleven_v4", "eleven_v3"]
    assert all(b["text"].startswith("[sings] Twinkle") for _, _, b in asked[1:4])
    assert asked[4][1] == "/v1/music/stream" and "Like a diamond" in asked[4][2]["prompt"]
    assert "secret" not in capsys.readouterr().out


def test_nothing_is_sent_with_the_cloud_off(tmp_path):
    def answer(_req):
        raise AssertionError("sent")

    results = asyncio.run(sing.run(_ctx(cloud=False), tmp_path, httpx.MockTransport(answer)))
    assert set(results.values()) == {"failed (cloud_off)"}
