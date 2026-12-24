"""Dashboard: night time (``/api/system/night``): behind the login, checked, and it acts at once."""

from __future__ import annotations

from datetime import datetime

import pytest

from littlebot.core.night import NightTime

URL = "/api/system/night"


@pytest.fixture
def night(dctx) -> NightTime:
    dctx.settings.set("audio.volume", 0.6)
    dctx.night = NightTime(dctx, now=lambda: datetime(2026, 12, 24, 21, 0))
    return dctx.night


async def test_only_the_parent(client, night):
    assert (await client.get(URL)).status_code == 401
    assert (await client.put(URL, json={"enabled": True})).status_code in (401, 403)


async def test_switched_on_and_off(authed, dctx, night):
    d = (await authed.get(URL)).json()
    assert d == {"enabled": False, "start": "19:30", "end": "06:30", "volume": 0.25, "brightness": 0.3, "active": False}
    d = (await authed.put(URL, json={"enabled": True, "end": "07:15"})).json()
    assert d["active"] and d["end"] == "07:15" and dctx.settings.get("audio.volume") == 0.25
    assert (await authed.get("/api/status")).json()["night"] == {"active": True, "end": "07:15"}
    d = (await authed.put(URL, json={"enabled": False})).json()
    assert not d["active"] and dctx.settings.get("audio.volume") == 0.6


@pytest.mark.parametrize("wrong", [{}, {"start": "25:00"}, {"end": "8pm"}, {"volume": 0}, {"brightness": 0.01},
                                   {"enabled": True, "day": {}}])
async def test_what_makes_no_sense_changes_nothing(authed, dctx, night, wrong):
    assert (await authed.put(URL, json=wrong)).status_code == 422
    assert not dctx.settings.get("night.enabled")


async def test_a_robot_without_it(authed, dctx):
    dctx.night = None
    assert (await authed.get(URL)).status_code == 503
    assert (await authed.get("/api/status")).json()["night"] == {"active": False}
