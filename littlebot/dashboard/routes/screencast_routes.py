"""LittleBot's own screen, live on the dashboard (littlebot/face/screencast.py): the next picture, or nothing new."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from littlebot.dashboard.deps import DashState, get_dash
from littlebot.face.screencast import get_screencast

router = APIRouter(prefix="/api/screencast", tags=["screencast"])

FRAME_WAIT_SECONDS = 2.0


@router.get("")
async def screencast_status(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    return get_screencast(dash.ctx).status()


@router.get("/frame")
async def frame(after: int = Query(0, ge=0), dash: DashState = Depends(get_dash)) -> Response:
    """The newest picture of the screen after number ``after`` (JPEG, its number in X-Frame-Seq). Waits up to
    ~2 s; 204 when nothing changed by then, or the screen is off (X-Screen: off)."""
    cast = get_screencast(dash.ctx)
    jpeg, seq = await asyncio.to_thread(cast.frame, int(after), FRAME_WAIT_SECONDS)
    headers = {"X-Frame-Seq": str(int(seq)), "X-Screen": "off" if cast.dark else "on", "Cache-Control": "no-store"}
    if jpeg is None:
        return Response(status_code=204, headers=headers)
    return Response(jpeg, media_type="image/jpeg", headers=headers)
