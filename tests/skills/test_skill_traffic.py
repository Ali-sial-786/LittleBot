"""The traffic skill (littlebot/skills/traffic.py): the get_traffic tool as the voice sees it, the card it puts up,
the map in the browser view when there is no key, and that saved addresses and keys never reach a result or a log.
No network: stand-ins for the traffic services (tests/info/traffic_fakes.py)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "info"))
from traffic_fakes import (  # noqa: E402
    DAYCARE_ADDRESS, GOOGLE_BAD_KEY, GOOGLE_HOST, GOOGLE_PLACE_NOT_FOUND, HOME_ADDRESS, TOMTOM_BAD_KEY, WORK_ADDRESS,
    FakeBrowser, FakeRoads, assert_nothing_private, production_logging, traffic_service,
)

from littlebot.skills.hub import SKILLS, SkillHub  # noqa: E402
from littlebot.skills.traffic import Traffic  # noqa: E402
from littlebot.testing import make_test_context  # noqa: E402

PLACES = {"home": HOME_ADDRESS, "work": WORK_ADDRESS, "bright start": DAYCARE_ADDRESS}


class FakeScreens:
    """The screen service: keeps the cards it was asked to show."""

    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.shown: list[tuple[dict[str, Any], str]] = []

    async def show(self, spec: dict[str, Any], *, source: str = "") -> dict[str, Any]:
        self.shown.append((dict(spec), source))
        return {"ok": self.ok}


@pytest.fixture
def online(ctx):
    ctx.privacy.set(cloud_enabled=True)
    ctx.screens = FakeScreens()
    return ctx


def skill(ctx, roads=None, *, places=PLACES, **kw) -> Traffic:
    svc = traffic_service(ctx, roads, **kw)
    if places:
        svc.set_places(places)
    return Traffic(ctx)


def test_the_tool_as_the_voice_sees_it(ctx):
    sk = skill(ctx)
    (spec,) = sk.tools()
    assert spec["name"] == "get_traffic" and spec["parameters"]["required"] == ["destination"]
    assert set(spec["parameters"]["properties"]) == {"destination", "origin"}
    assert "how long" in spec["description"] and "traffic" in spec["description"]
    assert "get_traffic" in sk.prompt_note() and "Never guess a driving time" in sk.prompt_note()
    assert ("littlebot.skills.traffic", "Traffic") in SKILLS


def test_the_voice_knows_saved_places_by_name_only(ctx):
    sk = skill(ctx)
    assert sk.context_note() == "Saved places for traffic: home, work, bright start."
    assert sk.hearing_words() == ["bright start"]  # speech-to-text knows "home" and "work" already
    assert_nothing_private(sk.context_note() + sk.prompt_note() + json.dumps(sk.tools()) + json.dumps(sk.status()))
    sk.svc.set_places([])
    assert sk.context_note() == "" and sk.hearing_words() == []


async def test_how_long_to_get_to_work(online, caplog):
    production_logging(caplog)
    roads = FakeRoads()
    sk = skill(online, roads, google=True)
    result = json.loads(await sk.run("get_traffic", {"destination": "work"}))
    assert result["say"] == ("The drive to work takes about 32 minutes right now, 8 minutes more than usual. The best "
                             "way is along ON-403 E.")
    assert (result["from"], result["to"], result["minutes_now"], result["usual_minutes"]) == ("home", "work", 32, 24)
    assert result["traffic"] == "slow" and result["source"] == "Google Maps" and "on_screen" in result
    ((card, source),) = online.screens.shown
    assert source == "traffic" and card == {
        "card": "traffic", "to": "To work", "from": "", "minutes": 32, "time": "32 min",
        "delay": "8 min more than usual", "level": "slow", "usual": "Usually 24 min", "via": "ON-403 E",
        "distance": "21 km", "source": "Google Maps"}
    assert roads.hosts() == [GOOGLE_HOST]
    assert_nothing_private(json.dumps(result) + json.dumps(card) + caplog.text)


async def test_from_one_place_to_another_with_tomtom(online):
    sk = skill(online, FakeRoads(), tomtom=True)
    result = json.loads(await sk.run("get_traffic", {"origin": "Bright Start", "destination": "Pearson Airport"}))
    assert result["say"].startswith("The drive from bright start to Pearson Airport takes about 32 minutes right now")
    assert result["main_road"] == "QEW" and result["source"] == "TomTom"
    assert online.screens.shown[0][0]["from"] == "From bright start"
    assert_nothing_private(json.dumps(result))


async def test_without_a_screen_the_answer_is_still_said(ctx):
    ctx.privacy.set(cloud_enabled=True)
    result = json.loads(await skill(ctx, google=True).run("get_traffic", {"destination": "work"}))
    assert "on_screen" not in result and result["minutes_now"] == 32
    ctx.screens = FakeScreens(ok=False)
    result = json.loads(await skill(ctx, google=True).run("get_traffic", {"destination": "work"}))
    assert "on_screen" not in result


async def test_no_key_shows_the_map_and_never_guesses(online, caplog):
    production_logging(caplog)
    online.browser = FakeBrowser()
    roads = FakeRoads()
    sk = skill(online, roads)
    result = await sk.run("get_traffic", {"destination": "work"})
    assert result.startswith("ok: the map is on LittleBot's screen: Google Maps shows the drive to work")
    assert "no traffic service key yet" in result and "never guess a driving time" in result
    (opened,) = online.browser.opened
    assert opened["source"] == "tool" and opened["query"] is None
    assert opened["url"].startswith("https://www.google.com/maps/dir/?api=1&origin=17+Zebrawood+Crescent")
    assert "travelmode=driving" in opened["url"]
    assert roads.requests == [] and online.screens.shown == []  # no traffic service asked, no card made up
    assert "traffic: provider=map result=ok" in caplog.text
    assert_nothing_private(result + caplog.text)
    assert sk.status()["answers_with"] == "map"


async def test_no_key_and_no_browser(online):
    sk = skill(online, FakeRoads())
    result = await sk.run("get_traffic", {"destination": "work"})
    assert result.startswith("error: no traffic service is set up on LittleBot yet")
    assert "never guess a driving time" in result
    online.browser = FakeBrowser(offered=False)  # the browser view is switched off
    assert (await sk.run("get_traffic", {"destination": "work"})).startswith("error: no traffic service is set up")
    assert online.browser.opened == []
    online.browser = FakeBrowser(result={"ok": False, "error": "child", "detail": "a grown-up has to ask"})
    assert (await sk.run("get_traffic", {"destination": "work"})).startswith("error: no traffic service is set up")
    online.browser = FakeBrowser()
    online.config.traffic.map_fallback = False
    assert (await sk.run("get_traffic", {"destination": "work"})).startswith("error: no traffic service is set up")
    assert online.browser.opened == []


async def test_a_refused_key_shows_the_map_too(online):
    online.browser = FakeBrowser()
    sk = skill(online, FakeRoads(google=GOOGLE_BAD_KEY, tomtom_search=TOMTOM_BAD_KEY), google=True, tomtom=True)
    result = await sk.run("get_traffic", {"destination": "work"})
    assert result.startswith("ok: the map is on LittleBot's screen") and "refused LittleBot's key" in result
    online.browser = None
    result = await sk.run("get_traffic", {"destination": "work"})
    assert result.startswith("error: the traffic service refused LittleBot's key")


async def test_a_place_that_isnt_found_is_said_plainly(online):
    online.browser = FakeBrowser()
    sk = skill(online, FakeRoads(google=GOOGLE_PLACE_NOT_FOUND), google=True)
    result = await sk.run("get_traffic", {"destination": "Zzyzx Florbington"})
    assert result == ("error: the traffic service couldn't find the destination; try its full name, or add the "
                      "town. Say so briefly; never guess a driving time.")
    assert online.browser.opened == [] and online.screens.shown == []
    assert (await sk.run("get_traffic", {})).startswith("error: say where the drive goes to")
    assert (await sk.run("get_traffic", {"destination": "[address]"})).startswith(
        "error: LittleBot keeps street addresses to itself")


async def test_nothing_is_sent_while_cloud_communication_is_off(ctx):
    ctx.browser = FakeBrowser()
    roads = FakeRoads()
    sk = skill(ctx, roads, google=True, tomtom=True)
    result = await sk.run("get_traffic", {"destination": "work"})
    assert result.startswith("error: cloud communication is off in Privacy")
    assert roads.requests == [] and ctx.browser.opened == []  # not the map either


def test_offline_mode_hides_the_tool():
    ctx = make_test_context(mode="offline")
    try:
        sk = skill(ctx, google=True)
        assert sk.available() is False
        assert SkillHub(ctx, [sk]).specs() == []
    finally:
        ctx.db.close()


async def test_through_the_hub_the_log_says_only_that_it_ran(online, caplog):
    production_logging(caplog)
    roads = FakeRoads()
    sk = skill(online, roads, tomtom=True)
    hub = SkillHub(online, [sk])
    assert [s["name"] for s in hub.specs()] == ["get_traffic"]
    assert "Saved places for traffic" in hub.context_notes()
    result = await hub.run("get_traffic", '{"destination": "bright start", "origin": "work"}')
    assert json.loads(result)["minutes_now"] == 32
    assert "skill tool get_traffic" in caplog.text and "traffic: provider=tomtom result=ok" in caplog.text
    assert_nothing_private(caplog.text)
    for word in ("bright start", "Dundas", "Oakville"):
        assert word not in caplog.text
    await hub.stop()


def test_the_robots_own_skill_list_has_it(ctx):
    hub = SkillHub(ctx)
    assert isinstance(hub.get("traffic"), Traffic)
