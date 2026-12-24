#!/usr/bin/env python3
"""Can it sing? The same verse sung by every service that might, to listen to and choose.

    .venv/bin/python scripts/sing_test.py           # under a minute, a few credits; plays nothing

* now: LittleBot's singing voice today (OpenAI gpt-4o-mini-tts, which OpenAI switches off on 2027-01-06).
* v4-turbo, v4, v3: ElevenLabs' speech models in LittleBot's ElevenLabs voice, with its [sings] tag. ElevenLabs
  calls the tag experimental: how well it works depends on the voice.
* music: Eleven Music (paid plans), a real sung song in a voice of its own.

The songs are saved in data/sing_test/, and it also says how often singing failed in LittleBot's logs. It respects
the cloud switch.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from speech_report import build_context, read_logs  # noqa: E402

VERSE = ("Twinkle, twinkle, little star,\nHow I wonder what you are.\n"
         "Up above the world so high,\nLike a diamond in the sky.")
MUSIC_URL = "https://api.elevenlabs.io/v1/music/stream"
MUSIC_MODEL = "music_v2_5"
MUSIC_MS = 20000
MUSIC_PROMPT = ("A gentle lullaby for a small child, sung slowly and clearly by one warm, soft female voice to the "
                "traditional Twinkle Twinkle Little Star tune, with only a very quiet music box behind it. No "
                "intro: the singing starts at once. Lyrics:\n" + VERSE)
WHOLE_S = 60.0
SING_FAILED = re.compile(r"^assistant: the singing voice failed \((\w+)\)")


async def speech(voice: Any, text: str, path: Path) -> str:
    """A speech voice sings ``text`` into ``path``. What came of it, in words."""
    import numpy as np

    from littlebot.audio.dsp import write_wav

    chunks: list[Any] = []
    first = 0.0
    t0 = time.monotonic()
    async with asyncio.timeout(WHOLE_S), contextlib.aclosing(voice.stream(text)) as sound:
        async for chunk in sound:
            first = first or time.monotonic() - t0
            chunks.append(chunk)
    if not chunks:
        return "failed (no sound)"
    samples = np.concatenate(chunks)
    write_wav(path, samples, voice.sample_rate)
    return f"{path.name}: {len(samples) / voice.sample_rate:.0f} s of sound, started after {first:.1f} s"


async def music(key: str, path: Path, transport: Any = None) -> str:
    """Eleven Music sings the verse into ``path`` (MP3)."""
    import httpx

    from littlebot.assistant.speech import SpeechError
    from littlebot.assistant.speech_http import status_kind

    body = {"prompt": MUSIC_PROMPT, "music_length_ms": MUSIC_MS, "model_id": MUSIC_MODEL}
    data = bytearray()
    first = 0.0
    t0 = time.monotonic()
    async with asyncio.timeout(WHOLE_S), httpx.AsyncClient(timeout=WHOLE_S, transport=transport) as http, http.stream(
            "POST", MUSIC_URL, json=body, headers={"xi-api-key": key},
            params={"output_format": "mp3_44100_128"}) as resp:
        if resp.status_code != 200:
            raise SpeechError(status_kind(resp.status_code), f"HTTP {resp.status_code}")
        async for chunk in resp.aiter_bytes():
            first = first or time.monotonic() - t0
            data += chunk
    if not data:
        return "failed (no sound)"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(data))
    return f"{path.name}: {MUSIC_MS // 1000} s of sound, started after {first:.1f} s"


async def run(ctx: Any, out: Path, transport: Any = None) -> dict[str, str]:
    from littlebot.assistant.service import SING_INSTRUCTIONS
    from littlebot.assistant.speech_http import cloud_ok_for, key_reader
    from littlebot.assistant.tts.elevenlabs import ElevenLabsTTS
    from littlebot.assistant.tts.openai import OpenAITTS

    a, ok = ctx.config.assistant, cloud_ok_for(ctx)
    eleven = key_reader(ctx, "elevenlabs_api_key")
    voices: list[tuple[str, Any, str]] = [
        ("now", OpenAITTS(key=key_reader(ctx, "openai_api_key"), cloud_ok=ok, model=a.openai_tts_model,
                          voice=a.openai_tts_voice, instructions=SING_INSTRUCTIONS, transport=transport), VERSE)]
    for name, model in (("v4-turbo", "eleven_v4_turbo"), ("v4", "eleven_v4"), ("v3", "eleven_v3")):
        voices.append((name, ElevenLabsTTS(key=eleven, cloud_ok=ok, model=model, voice=a.elevenlabs_voice,
                                           language=a.language, fallback_model="", transport=transport),
                       "[sings] " + VERSE))
    results: dict[str, str] = {}

    async def attempt(name: str, job: Any) -> None:
        try:
            results[name] = await job
        except Exception as e:  # noqa: BLE001 - one service's failure is its result
            detail = str(e) if getattr(e, "kind", "") else type(e).__name__
            results[name] = f"failed ({detail})"
        print(f"  {name:9} {results[name]}", flush=True)

    for name, voice, text in voices:  # one at a time: a plan may allow few requests at once
        await attempt(name, speech(voice, text, out / f"{name}.wav"))
        with contextlib.suppress(Exception):
            await voice.aclose()
    why = voices[-1][1].missing()  # the same key and cloud switch as the ElevenLabs voices
    if why:
        results["music"] = f"failed ({why})"
        print(f"  music     {results['music']}")
    else:
        await attempt("music", music(eleven(), out / "music.mp3", transport))
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mode", default="pi", help="LittleBot's mode (default: pi)")
    args = ap.parse_args()
    failed = Counter(m.group(1) for _, msg in read_logs(ROOT / "data" / "logs", True) if (m := SING_FAILED.match(msg)))
    print("Singing that failed in the logs: " + (", ".join(f"{c}x {why}" for why, c in failed.items()) or "none"))
    out = ROOT / "data" / "sing_test"
    results = asyncio.run(run(build_context(args.mode), out))
    print(f"\nSaved in {out}")
    return 0 if any(not r.startswith("failed") for r in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
