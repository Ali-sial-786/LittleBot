"""Simulator: inject speech for activities, caregiver answers and camera events without real devices."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from littlebot.core.events import Topics
from littlebot.dashboard.deps import DashState, get_dash
from littlebot.dashboard.models import CameraSimBody, RespondBody, SpeechSimBody

router = APIRouter(prefix="/api/sim", tags=["simulator"])


@router.post("/speech")
async def speech(body: SpeechSimBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Pretend the child said something: the words go to the audio input, as if heard by the microphone (they
    answer a pending listen(), e.g. inside an activity). The AI voice is tried with the wake word or the Assistant
    page's typed chat instead."""
    dash.need("audio").inject_utterance(body.text)
    return {"ok": True, "route": "microphone", "reply": None}


@router.post("/caregiver")
async def caregiver(body: RespondBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    ok = dash.need("activities").respond(body.response, body.prompt_id)
    if not ok:
        raise HTTPException(status_code=409, detail="There is no caregiver question waiting right now.")
    return {"ok": True}


@router.post("/camera")
async def camera(body: CameraSimBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Pretend camera events. ``x``/``y`` are where the child is *as seen facing LittleBot*
    (screen coordinates, like the face's gaze): tapping the left of the pad makes the eyes
    look left. The camera image is mirrored relative to that (``camera.mirror``, the default),
    so ``x_image = 1 - x``. ``person_left`` = no face; the vision module reports the person gone
    after its usual hysteresis (about 3 s)."""
    ctx = dash.ctx
    vision = ctx.vision
    mirror = getattr(getattr(ctx.config, "camera", None), "mirror", True)
    x_image = round(1.0 - body.x if mirror else body.x, 4)
    if vision is not None:
        if body.event == "face":
            vision.simulate_face(x_image, body.y, body.size)
        else:
            vision.simulate_no_face()
        return {"ok": True, "via": "vision", "x_image": x_image if body.event == "face" else None}
    # No vision module: publish the equivalent events so behaviours can still be exercised.
    if body.event == "face":
        gx, gy = body.x, body.y
        ctx.bus.publish(Topics.VISION_FACES, {
            "faces": [{"x": x_image, "y": body.y, "w": body.size, "h": body.size, "gaze_x": gx, "gaze_y": gy}],
            "frame_w": 1.0, "frame_h": 1.0}, source="simulator")
        ctx.bus.publish(Topics.VISION_PERSON_PRESENT, {"gaze_x": gx, "gaze_y": gy}, source="simulator")
    else:
        ctx.bus.publish(Topics.VISION_FACES, {"faces": [], "frame_w": 1.0, "frame_h": 1.0}, source="simulator")
        ctx.bus.publish(Topics.VISION_PERSON_LEFT, {}, source="simulator")
    return {"ok": True, "via": "events"}
