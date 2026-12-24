"""Audio and camera devices: status, tests, volume, speech rate, microphone level, face following."""

from __future__ import annotations

import asyncio
import math
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from littlebot.audio.hearing_test import of as hearing_tests
from littlebot.core.interfaces import SOUND_NAMES
from littlebot.dashboard.deps import DashState, get_dash
from littlebot.dashboard.models import AudioSettingsBody, FaceSimBody, MicTestBody, SayBody, SoundBody, VisionSettingsBody
from littlebot.dashboard.scrub import scrub

router = APIRouter(prefix="/api", tags=["devices"])


def _bound(field: str, attr: str, default: float) -> float:
    """``ge`` / ``le`` of an AudioSettingsBody field, so the browser's sliders match what PUT accepts."""
    for m in AudioSettingsBody.model_fields[field].metadata:
        v = getattr(m, attr, None)
        if isinstance(v, (int, float)):
            return float(v)
    return default


INPUT_GAIN_MIN = _bound("input_gain", "ge", 0.5)
INPUT_GAIN_MAX = _bound("input_gain", "le", 4.0)


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def sound_view(ctx: Any, audio_status: Any = None) -> dict[str, Any]:
    """Speaker volume + microphone gain / level for the dashboard's top bar (part of every status poll).

    Cheap: settings and attributes only (``audio_status`` is the audio service's status the poll already
    has). ``mic_level`` is the RMS of the last chunk the microphone heard; it is only fresh while the robot
    is listening (the microphone is closed otherwise) and is ``None`` when the audio service has none."""
    audio = ctx.audio
    s = ctx.settings
    st = audio_status if isinstance(audio_status, dict) else {}
    max_volume = _num(ctx.config.audio.speaker.max_volume)
    max_volume = 1.0 if max_volume is None else max(0.0, min(1.0, max_volume))
    volume = _num(st.get("volume"))
    if volume is None:
        volume = _num(s.get("audio.volume"))
    volume = max(0.0, min(max_volume, volume if volume is not None else 0.0))
    gain = _num(getattr(audio, "input_gain", None)) if audio is not None else None
    if gain is None:
        gain = _num(s.get("audio.input_gain"))
    if gain is None:
        gain = _num(getattr(ctx.config.audio.microphone, "input_gain", None)) or 1.0
    level = _num(getattr(audio, "mic_level", None)) if audio is not None else None
    try:
        mic_enabled = bool(ctx.privacy.microphone_enabled)
    except Exception:  # noqa: BLE001 - status never raises
        mic_enabled = False
    return {
        "available": audio is not None,
        "volume": round(volume, 3),
        "max_volume": round(max_volume, 3),
        "muted": volume <= 0.0,
        "input_gain": round(gain, 3),
        "input_gain_min": INPUT_GAIN_MIN,
        "input_gain_max": INPUT_GAIN_MAX,
        "mic_enabled": mic_enabled,
        "mic_level": round(max(0.0, min(1.0, level)), 4) if level is not None and mic_enabled else None,
        "listening": bool(st.get("listening")) and mic_enabled,
        # the wake word: "listening" (waiting for "Hey LittleBot"), "paused", "disabled", "unavailable" or None
        "wake": _wake_state(ctx) if mic_enabled else None,
    }


def _wake_state(ctx: Any) -> str | None:
    wake = getattr(ctx, "wake", None)
    if wake is None:
        return None
    try:
        return str(wake.status().get("state") or "") or None
    except Exception:  # noqa: BLE001 - status never raises
        return None


# ----------------------------------------------------------------- audio
@router.get("/audio")
async def audio_info(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    audio = dash.ctx.audio
    s = dash.ctx.settings
    return {
        "available": audio is not None,
        "status": scrub(audio.status()) if audio is not None else {"status": "unavailable"},
        "settings": {"volume": s.get("audio.volume"), "tts_rate": s.get("audio.tts_rate"),
                     "input_gain": s.get("audio.input_gain")},
        "max_volume": dash.ctx.config.audio.speaker.max_volume,
        "sounds": list(SOUND_NAMES),
        "microphone_enabled": dash.ctx.privacy.microphone_enabled,
    }


@router.get("/audio/devices")
async def audio_devices(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    audio = dash.need("audio")
    devices = await asyncio.to_thread(audio.list_devices)  # may query PortAudio: keep off the loop
    return scrub(dict(devices or {}))


@router.put("/audio/settings")
async def audio_settings(body: AudioSettingsBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    s = dash.ctx.settings
    out: dict[str, Any] = {}
    audio = dash.ctx.audio
    if body.volume is not None:
        max_volume = float(dash.ctx.config.audio.speaker.max_volume)
        applied = audio.set_volume(body.volume) if audio is not None else min(body.volume, max_volume)
        out["volume"] = s.set("audio.volume", float(applied), source="dashboard")
    if body.tts_rate is not None:
        out["tts_rate"] = s.set("audio.tts_rate", float(body.tts_rate), source="dashboard")
    if body.input_gain is not None:
        out["input_gain"] = s.set("audio.input_gain", float(body.input_gain), source="dashboard")
    status = _status_of(audio)
    return {"ok": True, "settings": out, "sound": sound_view(dash.ctx, status)}


def _status_of(audio: Any) -> dict[str, Any] | None:
    if audio is None:
        return None
    try:
        st = audio.status()
    except Exception:  # noqa: BLE001
        return None
    return st if isinstance(st, dict) else None


@router.post("/audio/test-speaker")
async def test_speaker(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    result = await dash.need("audio").test_speaker()
    return {"ok": True, "result": scrub(dict(result or {}))}


@router.post("/audio/test-microphone")
async def test_microphone(body: MicTestBody | None = None, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    audio = dash.need("audio")
    if not dash.ctx.privacy.microphone_enabled:
        raise HTTPException(status_code=403, detail="The microphone is turned off in Privacy.")
    seconds = body.seconds if body is not None else 2.0
    result = await audio.test_microphone(seconds)
    return {"ok": True, "result": scrub(dict(result or {}))}


# Does it hear you while it talks? About a minute, with what to do now in ``text`` (littlebot/audio/hearing_test.py).
@router.get("/audio/hearing-test")
async def hearing_test(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    tests = hearing_tests(dash.ctx)
    return {**tests.state(), "why_not": None if tests.running else tests.why_not()}


@router.post("/audio/hearing-test")
async def start_hearing_test(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    tests = hearing_tests(dash.ctx)
    reason = tests.start()
    if reason is not None:
        raise HTTPException(status_code=409, detail=reason)
    return tests.state()


@router.post("/audio/hearing-test/stop")
async def stop_hearing_test(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    tests = hearing_tests(dash.ctx)
    tests.stop()
    return tests.state()


@router.post("/audio/say")
async def say(body: SayBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    audio = dash.need("audio")
    dash.spawn(audio.say(body.text), name="say")
    return {"ok": True}


@router.post("/audio/sound")
async def sound(body: SoundBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    audio = dash.need("audio")
    dash.spawn(audio.play_sound(body.name, wait=True), name="sound")
    return {"ok": True}


@router.post("/audio/stop")
async def stop_audio(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    dash.need("audio").stop_output()
    return {"ok": True}


# ----------------------------------------------------------------- vision
@router.get("/vision")
async def vision_info(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    vision = dash.ctx.vision
    return {
        "available": vision is not None,
        "status": scrub(vision.status()) if vision is not None else {"camera": "unavailable"},
        "follow_faces": bool(dash.ctx.settings.get("vision.follow_faces")),
        "camera_enabled": dash.ctx.privacy.camera_enabled,
    }


@router.put("/vision/settings")
async def vision_settings(body: VisionSettingsBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    dash.ctx.settings.set("vision.follow_faces", body.follow_faces, source="dashboard")
    if not body.follow_faces and dash.ctx.face is not None:
        dash.ctx.face.clear_gaze()
    return {"ok": True, "follow_faces": body.follow_faces}


@router.post("/vision/simulate-face")
async def simulate_face(body: FaceSimBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    dash.need("vision").simulate_face(body.x, body.y, body.size)
    return {"ok": True}


@router.post("/vision/simulate-no-face")
async def simulate_no_face(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    dash.need("vision").simulate_no_face()
    return {"ok": True}
