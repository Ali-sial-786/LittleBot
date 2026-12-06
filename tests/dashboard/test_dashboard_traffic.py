"""Dashboard: Traffic (Settings page) - which traffic service answers, the saved places, "check the traffic now".
The keys never pass here: only whether each is set."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "info"))
from traffic_fakes import (  # noqa: E402
    GOOGLE_BAD_KEY, GOOGLE_HOST, GOOGLE_KEY, GOOGLE_PLACE_NOT_FOUND, HOME_ADDRESS, TOMTOM_KEY, WORK_ADDRESS, FakeRoads,
    assert_nothing_private, production_logging, set_keys, traffic_service,
)


@pytest.fixture
def roads(dctx) -> FakeRoads:
    r = FakeRoads()
    traffic_service(dctx, r)
    return r


async def test_needs_a_parent_session(client, roads):
    assert (await client.get("/api/traffic")).status_code == 401
    assert (await client.put("/api/traffic/places", json={"places": []})).status_code in (401, 403)
    assert (await client.post("/api/traffic/check", json={"destination": "work"})).status_code in (401, 403)


async def test_the_status_says_whether_a_key_is_set_and_never_the_key(authed, roads, dctx):
    d = (await authed.get("/api/traffic")).json()
    assert d["blocked"] == "cloud_off" and d["answers_with"] == "none" and d["places"] == []
    assert [(p["name"], p["key_set"]) for p in d["providers"]] == [("google", False), ("tomtom", False)]
    dctx.privacy.set(cloud_enabled=True)
    set_keys(dctx, google=True, tomtom=True)
    r = await authed.get("/api/traffic")
    d = r.json()
    assert d["blocked"] is None and d["answers_with"] == "google"
    assert d["providers"] == [{"name": "google", "label": "Google Maps", "key_set": True, "asked": 1},
                              {"name": "tomtom", "label": "TomTom", "key_set": True, "asked": 2}]
    assert GOOGLE_KEY not in r.text and TOMTOM_KEY not in r.text
    assert not roads.requests  # looking at the page asks nobody


async def test_the_parent_saves_places(authed, roads, dctx):
    r = await authed.put("/api/traffic/places", json={"places": [
        {"name": "Home", "address": HOME_ADDRESS}, {"name": "my work", "address": WORK_ADDRESS},
        {"name": "", "address": ""}]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] and d["home_saved"] is True
    assert d["places"] == [{"name": "home", "address": HOME_ADDRESS}, {"name": "work", "address": WORK_ADDRESS}]
    assert dctx.settings.get("traffic.places") == {"home": HOME_ADDRESS, "work": WORK_ADDRESS}
    r = await authed.put("/api/traffic/places", json={"places": [{"name": "work", "address": ""}]})
    assert r.status_code == 422 and "Type an address" in r.json()["detail"]
    r = await authed.put("/api/traffic/places", json={"places": [{"name": "work", "address": "a b c"},
                                                                 {"name": "Work", "address": "d e f"}]})
    assert r.status_code == 422 and "twice" in r.json()["detail"]
    assert dctx.settings.get("traffic.places") == {"home": HOME_ADDRESS, "work": WORK_ADDRESS}  # unchanged
    assert (await authed.put("/api/traffic/places", json={"places": [], "extra": 1})).status_code == 422
    r = await authed.put("/api/traffic/places", json={"places": []})
    assert r.status_code == 200 and r.json()["places"] == [] and r.json()["home_saved"] is False
    assert not roads.requests  # saving a place looks nothing up


async def test_check_the_traffic_now(authed, roads, dctx, caplog):
    production_logging(caplog)
    dctx.privacy.set(cloud_enabled=True)
    set_keys(dctx, google=True)
    await authed.put("/api/traffic/places", json={"places": [{"name": "home", "address": HOME_ADDRESS},
                                                             {"name": "work", "address": WORK_ADDRESS}]})
    r = await authed.post("/api/traffic/check", json={"destination": "work"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["summary"] == "Google Maps: 32 min now, usually 24 min, 21 km, along ON-403 E."
    assert d["says"].startswith("The drive to work takes about 32 minutes right now")
    assert d["last"]["provider"] == "google" and d["last"]["result"] == "ok"
    assert roads.hosts() == [GOOGLE_HOST] and GOOGLE_KEY not in r.text
    assert "traffic: check from dashboard: ok (google)" in caplog.text
    assert_nothing_private(caplog.text)


async def test_check_says_what_went_wrong(authed, roads, dctx):
    await authed.put("/api/traffic/places", json={"places": [{"name": "work", "address": WORK_ADDRESS}]})
    r = await authed.post("/api/traffic/check", json={"destination": "work"})
    assert r.status_code == 403 and "Privacy" in r.json()["detail"]  # the cloud switch is off
    dctx.privacy.set(cloud_enabled=True)
    r = await authed.post("/api/traffic/check", json={"destination": "work"})
    assert r.status_code == 409 and "Keys page" in r.json()["detail"]  # no key yet
    assert not roads.requests
    set_keys(dctx, google=True)
    roads.google = GOOGLE_PLACE_NOT_FOUND
    r = await authed.post("/api/traffic/check", json={"origin": "work", "destination": "Zzyzx Florbington"})
    assert r.status_code == 404 and "couldn't find the destination" in r.json()["detail"]
    assert "Florbington" not in r.json()["detail"]
    roads.google = GOOGLE_BAD_KEY
    r = await authed.post("/api/traffic/check", json={"origin": "work", "destination": "Burlington"})
    assert r.status_code == 502 and "refused LittleBot's key" in r.json()["detail"]
    assert (await authed.post("/api/traffic/check", json={"destination": ""})).status_code == 422
    assert (await authed.post("/api/traffic/check", json={})).status_code == 422


async def test_the_settings_page_has_the_card(authed):
    js = await authed.get("/static/js/pages/settings.js")
    assert js.status_code == 200 and "trafficPanel" in js.text
    r = await authed.get("/static/js/pages/traffic_panel.js")
    assert r.status_code == 200
    for words in ("/traffic/places", "/traffic/check", "Saved places", "Check the traffic now", "Open the Keys page",
                  "No traffic key yet", "key set"):
        assert words in r.text, words
