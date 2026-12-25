"""Dashboard: LittleBot's deep sleep (``/api/deep-sleep``): asked for here, and ended here, from anywhere."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from littlebot.core.events import Topics
from littlebot.dashboard.routes import deep_sleep_routes

from dashboard_fakes import make_client


@pytest.fixture
def robot(dctx, monkeypatch):
    """The fake robot, with a deep sleep (as in littlebot/app/robot.py)."""
    bot = dctx.extras["robot"]
    bot.deep_sleep, bot.view, bot.no, bot.asked = None, None, None, []

    def go(reason: str, **kw: Any) -> bool:
        bot.asked.append(("sleep", reason))
        bot.view = {"state": "falling_asleep"}
        return True

    def wake() -> bool:
        bot.asked.append(("wake",))
        bot.view = {**bot.view, "state": "waking"}
        return True

    bot.request_deep_sleep, bot.request_wake = go, wake
    bot.why_no_deep_sleep, bot.deep_sleep_view = lambda: bot.no, lambda: bot.view
    status = bot.status
    bot.status = lambda: {**status(), "deep_sleep": bot.view}
    monkeypatch.setattr(deep_sleep_routes, "ANSWER_FIRST_S", 0.0)
    return bot


def asleep(bot) -> None:
    bot.deep_sleep = object()
    bot.view = {"state": "asleep", "since": 5.0, "why": "parent", "percent_before": 41, "watts_before": 7.0,
                "usb_off": True, "usb_why_on": None}


async def test_only_a_parent_can_do_it(app, client, robot):
    from dashboard_fakes import do_setup

    assert (await client.get("/api/deep-sleep")).status_code == 401
    for path in ("/api/deep-sleep", "/api/deep-sleep/wake"):
        assert (await client.post(path, json={"confirm": True})).status_code in (401, 403)
    async with make_client(app) as c:
        await do_setup(c, app)
        c.headers.pop("x-csrf-token", None)
        for path in ("/api/deep-sleep", "/api/deep-sleep/wake"):
            assert (await c.post(path, json={"confirm": True})).status_code == 403
    assert robot.asked == []


async def test_into_deep_sleep(authed, robot):
    d = (await authed.get("/api/deep-sleep")).json()
    assert d == {"now": None, "possible": True, "why_not": None}
    assert (await authed.post("/api/deep-sleep", json={})).status_code == 422 and robot.asked == []
    r = await authed.post("/api/deep-sleep", json={"confirm": True})
    assert r.status_code == 200 and r.json() == {"ok": True, "deep_sleep": {"state": "falling_asleep"}}
    await asyncio.sleep(0.05)  # (it answers first)
    assert robot.asked == [("sleep", "from the dashboard")]
    assert (await authed.get("/api/status")).json()["deep_sleep"] == {"state": "falling_asleep"}
    assert (await authed.get("/api/activities")).status_code == 200  # not before it is
    r = await authed.post("/api/deep-sleep/wake")
    assert r.status_code == 409 and "falling asleep" in r.json()["detail"]


async def test_it_says_why_it_cannot(authed, dctx, robot):
    robot.no = "Only the dashboard can wake LittleBot up again, and it isn't running."
    assert (await authed.get("/api/deep-sleep")).json() == {"now": None, "possible": False, "why_not": robot.no}
    r = await authed.post("/api/deep-sleep", json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"] == robot.no and robot.asked == []
    del robot.request_deep_sleep  # (a setup without it)
    assert (await authed.get("/api/deep-sleep")).json()["possible"] is False
    assert (await authed.post("/api/deep-sleep", json={"confirm": True})).status_code == 503


async def test_in_deep_sleep_only_the_little_that_is_left(app, authed, robot):
    asleep(robot)
    for path in ("/api/status", "/api/power", "/api/session", "/api/health", "/api/auth/sessions", "/api/deep-sleep", "/"):
        assert (await authed.get(path)).status_code == 200, path
    assert (await authed.get("/api/session")).json()["deep_sleep"]["state"] == "asleep"  # the page begins with it
    for method, path in (("GET", "/api/activities"), ("GET", "/api/vision/snapshot"), ("GET", "/api/capture"),
                         ("GET", "/api/settings"), ("POST", "/api/assistant/ask"), ("POST", "/api/stop"),
                         ("POST", "/api/no-such-thing"), ("GET", "/player"), ("GET", "/share/abc"),
                         ("POST", "/hooks/doorbell/secret")):
        r = await authed.request(method, path, **({"json": {}} if method == "POST" else {}))
        assert r.status_code == 503 and r.json()["code"] == "deep_sleep" and "Wake it up" in r.json()["detail"], path
        assert r.headers["x-content-type-options"] == "nosniff"
    async with make_client(app) as stranger:  # without the login it says nothing about it
        r = await stranger.get("/api/activities")
        assert r.status_code == 401 and "deep" not in r.text
        assert (await stranger.get("/api/session")).json().get("deep_sleep") is None


async def test_awake_again(authed, robot):
    asleep(robot)
    r = await authed.post("/api/deep-sleep/wake")
    assert r.status_code == 200 and r.json()["deep_sleep"]["state"] == "waking"
    await asyncio.sleep(0.05)
    assert robot.asked == [("wake",)]
    r = await authed.post("/api/deep-sleep/wake")  # on a second phone, a moment later
    assert r.status_code == 200 and r.json()["deep_sleep"]["state"] == "waking"
    await asyncio.sleep(0.05)
    assert robot.asked == [("wake",)]
    robot.deep_sleep = robot.view = None
    r = await authed.post("/api/deep-sleep/wake")
    assert r.status_code == 200 and r.json() == {"ok": True, "deep_sleep": None}


async def test_the_session_says_it_only_to_those_logged_in(client, authed, robot):
    asleep(robot)
    assert (await authed.get("/api/session")).json()["deep_sleep"]["state"] == "asleep"
    robot.deep_sleep = robot.view = None
    assert (await authed.get("/api/session")).json()["deep_sleep"] is None


# ---------------------------------------------------------------- plugged in, and the battery goes down
async def _alerts(authed) -> list[dict[str, Any]]:
    return (await authed.get("/api/status")).json()["alerts"]


@pytest.mark.parametrize("measured", [True, False])
async def test_a_weak_charger_is_a_message(authed, dctx, robot, measured):
    gives, uses = (4.9, 7.2) if measured else (None, None)
    dctx.bus.publish(Topics.POWER_WEAK, {"percent": 40, "input_watts": gives, "uses_watts": uses})
    (a,) = await _alerts(authed)
    assert a["title"] == "Plugged in, but the battery goes down"
    assert ("less than LittleBot uses (4.9 of 7.2 watts)." if measured else "less than LittleBot uses.") in a["detail"]
    assert "USB-C fast charger" in a["detail"] and a["detail"].endswith("or a deep sleep to charge.")  # (not cut off)


async def test_an_empty_battery_with_a_weak_charger_is_a_message(authed, dctx, robot):
    dctx.bus.publish(Topics.POWER_CRITICAL, {"percent": 7, "reason": "the battery is at 7%", "deep_sleep": True})
    (a,) = await _alerts(authed)
    assert a["title"] == "Battery empty" and "goes into deep sleep to charge" in a["detail"]
    assert a["detail"].endswith("You can wake it up here.")


async def test_a_low_battery_although_it_is_plugged_in(authed, dctx, robot):
    from types import SimpleNamespace

    dctx.power = SimpleNamespace(gauge=SimpleNamespace(weak=True), status=lambda: {})
    dctx.bus.publish(Topics.POWER_LOW, {"percent": 18})
    (a,) = await _alerts(authed)
    assert "18% although it is plugged in" in a["detail"] and "Please plug the charger in" not in a["detail"]
    assert a["detail"].endswith("helps.")


async def test_the_simulator_can_plug_in_a_weak_charger(authed, dctx, robot):
    from littlebot.power.monitor import SimulatedMonitor
    from littlebot.power.service import PowerService

    svc = PowerService(dctx, source=SimulatedMonitor(percent=50, interval_s=0.02))
    dctx.power = svc
    await svc.start()
    try:
        r = await authed.post("/api/power/simulate", json={"charging": True, "weak": True})
        assert r.status_code == 200, r.text
        reading = None
        for _ in range(100):
            await asyncio.sleep(0.02)
            svc.drain()
            reading = svc.latest
            if reading is not None and reading.power_in:
                break
        assert reading.power_in and reading.pack_amps < 0 and reading.input_watts == pytest.approx(5.0, abs=0.1)
    finally:
        await svc.stop()
