"""Deep sleep (littlebot/app/deep_sleep.py): everything off but the dashboard, which wakes LittleBot up again."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from littlebot.dashboard.deps import DashState, get_dash, log
from littlebot.dashboard.models import DeepSleepBody
from littlebot.dashboard.routes.robot_routes import _call_safely

router = APIRouter(prefix="/api/deep-sleep", tags=["deep sleep"])

ANSWER_FIRST_S = 0.5  # LittleBot answers, and then does it


@router.get("")
async def deep_sleep(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """``now``: None while LittleBot is awake; ``why_not``: why it can't go into deep sleep."""
    robot = dash.robot
    if not callable(getattr(robot, "request_deep_sleep", None)):
        return {"now": None, "possible": False, "why_not": "Deep sleep is not available in this setup."}
    why_not = robot.why_no_deep_sleep()
    return {"now": robot.deep_sleep_view(), "possible": why_not is None, "why_not": why_not}


@router.post("")
async def go(body: DeepSleepBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(status_code=422, detail="Please confirm that LittleBot is to go into deep sleep.")
    robot = dash.robot
    if not callable(getattr(robot, "request_deep_sleep", None)):
        raise HTTPException(status_code=503, detail="Deep sleep is not available in this setup.")
    why_not = robot.why_no_deep_sleep()
    if why_not is not None:
        raise HTTPException(status_code=409, detail=why_not)
    log.info("parent sends LittleBot into deep sleep from the dashboard")
    asyncio.get_running_loop().call_later(ANSWER_FIRST_S, _call_safely, robot.request_deep_sleep, "from the dashboard")
    return {"ok": True, "deep_sleep": {"state": "falling_asleep"}}


@router.post("/wake")
async def wake(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    robot = dash.robot
    now = robot.deep_sleep_view() if callable(getattr(robot, "deep_sleep_view", None)) else None
    if now is None:
        return {"ok": True, "deep_sleep": None}  # it is awake already (woken up on another phone)
    if now["state"] == "falling_asleep":
        raise HTTPException(status_code=409, detail="LittleBot is just falling asleep. Try again in a few seconds.")
    if now["state"] == "asleep":
        log.info("parent wakes LittleBot up from deep sleep on the dashboard")
        asyncio.get_running_loop().call_later(ANSWER_FIRST_S, _call_safely, robot.request_wake)
    return {"ok": True, "deep_sleep": {**now, "state": "waking"}}
