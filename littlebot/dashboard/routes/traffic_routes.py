"""Traffic (Settings page): which traffic service answers, the saved places, and "check the traffic now".

The status says for each service only whether its key is set (the keys themselves are added on the Keys page and
never pass here). The saved places (a name and an address each: "home", "work", "daycare") are the parent's own,
kept on the robot (the setting ``traffic.places``) and shown back only on this signed-in page; LittleBot's voice
knows them by name. The check asks the traffic service once, like the voice tool does (littlebot/info/traffic.py).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from littlebot.dashboard.deps import DashState, get_dash, log
from littlebot.dashboard.models import Body
from littlebot.dashboard.scrub import scrub
from littlebot.info import traffic as T

router = APIRouter(prefix="/api/traffic", tags=["traffic"])

_STATUS = {"switched_off": 403, "offline": 403, "cloud_off": 403, "no_key": 409, "auth": 502, "limited": 503,
           "not_found": 404, "no_route": 404, "bad_request": 422, "bad_place": 422, "no_origin": 409,
           "private_address": 422, "same_place": 422, "timeout": 504, "network": 502, "bad_response": 502}
_DETAIL = {
    "switched_off": "The traffic tool is switched off in LittleBot's config (traffic.enabled).",
    "offline": "LittleBot is in offline mode, so it can't check the traffic.",
    "cloud_off": "Turn on cloud communication in Privacy first, so LittleBot can ask the traffic service.",
    "no_key": "No traffic service is set up yet. Add a TomTom key (free) or a Google Maps key on the Keys page.",
    "auth": "The traffic service refused LittleBot's key. Check it on the Keys page.",
    "limited": "The traffic service is busy, or its free requests are used up for now. Try again later.",
    "not_found": "The traffic service couldn't find {which}. Try its full name or address, with the town.",
    "no_route": "No driving route was found between those two places.",
    "bad_request": "The traffic service couldn't use those places. Try a full address, with the town.",
    "bad_place": "Type where the drive goes to.",
    "no_origin": "LittleBot doesn't know where home is yet. Save a place called “home” above, or type where the "
                 "drive starts.",
    "same_place": "Those are the same place.",
    "timeout": "The traffic service didn't answer in time. Check the robot's internet, then try again.",
    "network": "The traffic service couldn't be reached. Check the robot's internet, then try again.",
    "bad_response": "The traffic service gave an answer LittleBot couldn't read. Try again later.",
}


class TrafficPlace(Body):
    name: str = Field(max_length=T.MAX_NAME + 10)
    address: str = Field(default="", max_length=T.MAX_ADDRESS + 40)


class TrafficPlacesBody(Body):
    places: list[TrafficPlace] = Field(max_length=T.MAX_PLACES + 8)


class TrafficCheckBody(Body):
    origin: str = Field(default="", max_length=T.MAX_ADDRESS)  # "" = home
    destination: str = Field(max_length=T.MAX_ADDRESS)


def _view(dash: DashState) -> dict[str, Any]:
    return scrub(T.get_traffic(dash.ctx).status())


def _fail(e: T.TrafficError) -> HTTPException:
    detail = _DETAIL.get(e.kind, f"{e}.").replace("{which}", e.which or "one of the places")
    return HTTPException(status_code=_STATUS.get(e.kind, 502), detail=detail)


@router.get("")
async def traffic_status(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    return _view(dash)


@router.put("/places")
async def traffic_places(body: TrafficPlacesBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    try:
        T.get_traffic(dash.ctx).set_places([{"name": p.name, "address": p.address} for p in body.places],
                                           source="dashboard")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    return {"ok": True, **_view(dash)}


@router.post("/check")
async def traffic_check(body: TrafficCheckBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """One drive's traffic now, as the voice would say it (and one line for the parent). The places typed are
    never logged."""
    svc = T.get_traffic(dash.ctx)
    try:
        answer = await svc.travel(body.origin, body.destination)
    except T.TrafficError as e:
        log.info("traffic: check from dashboard: %s", e.kind)
        raise _fail(e) from None
    log.info("traffic: check from dashboard: ok (%s)", answer.route.provider)
    return scrub({"ok": True, "summary": answer.summary(), "says": answer.spoken(), "source": answer.source,
                  **_view(dash)})
