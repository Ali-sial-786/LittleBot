"""Home cameras on LittleBot's screen (littlebot/homecams): set up?, the cameras, show one, close, the parent's switch
and the sound switch. Never a camera's address with its password: the cameras file (data/cameras.json) is only
written on the robot, by scripts/setup_camera.py."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from littlebot.dashboard.deps import DashState, get_dash, log
from littlebot.dashboard.models import Body

router = APIRouter(prefix="/api/homecams", tags=["homecams"])

UNAVAILABLE = "The home cameras are unavailable right now."
SETUP_COMMAND = "cd ~/LittleBot && .venv/bin/python scripts/setup_camera.py"  # littlebot.homecams.service


class HomeCamShowBody(Body):
    camera: str | None = Field(default=None, max_length=40)  # the camera's name; none = the first


class HomeCamSettingsBody(Body):
    enabled: bool | None = None
    sound: bool | None = None


def _svc(dash: DashState) -> Any:
    svc = getattr(dash.ctx, "homecams", None)
    if svc is None:
        raise HTTPException(status_code=503, detail=UNAVAILABLE)
    return svc


def _view(dash: DashState) -> dict[str, Any]:
    svc = getattr(dash.ctx, "homecams", None)
    if svc is None:
        s = dash.ctx.settings
        return {"available": False, "enabled": bool(s.get("homecams.enabled", True)),
                "sound": bool(s.get("homecams.sound", False)), "detail": "not running", "set_up": False,
                "setup_command": SETUP_COMMAND, "cameras": [], "active": False, "camera": None, "state": None}
    return svc.status()


@router.get("")
async def homecams_status(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    return _view(dash)


@router.post("/show")
async def homecams_show(body: HomeCamShowBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    res = await _svc(dash).show(body.camera or None, source="dashboard")
    return {**res, "status": _view(dash)}


@router.post("/close")
async def homecams_close(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    closed = bool(await _svc(dash).close("parent"))
    return {"ok": True, "closed": closed, **_view(dash)}


@router.put("/settings")
async def homecams_settings(body: HomeCamSettingsBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    if body.enabled is None and body.sound is None:
        raise HTTPException(status_code=422, detail="Nothing to change.")
    s = dash.ctx.settings
    if body.enabled is not None:
        s.set("homecams.enabled", bool(body.enabled), source="dashboard")
        log.info("home cameras switched %s from dashboard", "on" if body.enabled else "off")
    if body.sound is not None:
        s.set("homecams.sound", bool(body.sound), source="dashboard")
        log.info("home camera sound switched %s from dashboard", "on" if body.sound else "off")
    return {"ok": True, **_view(dash)}
