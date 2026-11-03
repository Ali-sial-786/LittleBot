"""The Aosu door camera on LittleBot's screen (littlebot/doorcam): what's set up, show it, close it, the parent's
switches (on, by itself on a door alert and for which kinds), which paired phone has the Aosu app, and the camera's
name to open. Nothing secret: adb keeps its own keys, and the phone is paired under Phone mirroring."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from littlebot.dashboard.deps import DashState, get_dash, log
from littlebot.dashboard.models import Body

router = APIRouter(prefix="/api/doorcam", tags=["doorcam"])

UNAVAILABLE = "The door camera view is unavailable right now."


class DoorcamShowBody(Body):
    camera: str | None = Field(default=None, max_length=40)  # the camera's name in the Aosu app; none = the default


class DoorcamSettingsBody(Body):
    enabled: bool | None = None
    auto: bool | None = None
    auto_events: list[str] | None = Field(default=None, max_length=10)
    phone: str | None = Field(default=None, max_length=80)  # a paired phone's guid or address; "" = any
    camera: str | None = Field(default=None, max_length=40)


def _svc(dash: DashState) -> Any:
    svc = getattr(dash.ctx, "doorcam", None)
    if svc is None:
        raise HTTPException(status_code=503, detail=UNAVAILABLE)
    return svc


def _view(dash: DashState) -> dict[str, Any]:
    svc = getattr(dash.ctx, "doorcam", None)
    if svc is None:
        return {"available": False, "enabled": bool(dash.ctx.settings.get("door_camera.enabled", False)),
                "detail": "not running", "active": False, "state": None, "phones": []}
    return svc.status()


@router.get("")
async def doorcam_status(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    return _view(dash)


@router.post("/show")
async def doorcam_show(body: DoorcamShowBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    res = await _svc(dash).show(body.camera or None, source="dashboard")
    log.info("dashboard: door camera %s", "shown" if res.get("ok") else f"not shown ({res.get('error')})")
    return {**res, "status": _view(dash)}


@router.post("/close")
async def doorcam_close(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    closed = bool(await _svc(dash).close("parent"))
    return {"ok": True, "closed": closed, **_view(dash)}


@router.put("/settings")
async def doorcam_settings(body: DoorcamSettingsBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    change = body.model_dump(exclude_none=True)
    if not change:
        raise HTTPException(status_code=422, detail="Nothing to change.")
    res = _svc(dash).change(change, source="dashboard")
    if res.startswith("error"):
        raise HTTPException(status_code=422, detail=res.removeprefix("error: ").capitalize())
    log.info("dashboard: door camera settings changed (%s)", ", ".join(sorted(change)))
    return {"ok": True, **_view(dash)}
