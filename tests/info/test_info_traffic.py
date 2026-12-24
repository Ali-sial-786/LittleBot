"""The traffic service (littlebot/info/traffic.py) against stand-ins for Google's Routes API and TomTom (no network):
which service is asked, what it is sent, what LittleBot makes of the answer, every way it can fail, and that places,
addresses and keys stay out of the logs."""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from traffic_fakes import (
    DAYCARE_ADDRESS, GOOGLE_ADDRESS_NOT_FOUND, GOOGLE_API_OFF, GOOGLE_BAD_KEY, GOOGLE_HOST, GOOGLE_KEY,
    GOOGLE_NO_ROUTE, GOOGLE_OVER_LIMIT, GOOGLE_PLACE_NOT_FOUND, HOME_ADDRESS, LEEDS, PLACES_HOST, TOMTOM_BAD_KEY,
    TOMTOM_HOST,
    TOMTOM_KEY, TOMTOM_NO_ROUTE, TOMTOM_NOTHING_FOUND, TOMTOM_OVER_LIMIT, WORK_ADDRESS, FakeBrowser, FakeRoads,
    assert_nothing_private, google_route, production_logging, tomtom_route, traffic_service,
)

from littlebot.info.traffic import (
    Answer, Route, Spot, TrafficError, Trip, clean_places, distance_text, place_name, round_delay, say_minutes,
    short_minutes,
)
from littlebot.testing import make_test_context

PLACES = {"home": HOME_ADDRESS, "work": WORK_ADDRESS, "daycare": DAYCARE_ADDRESS}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def online(ctx):
    ctx.privacy.set(cloud_enabled=True)
    return ctx


def service(ctx, roads=None, *, places=PLACES, **kw):
    svc = traffic_service(ctx, roads, **kw)
    if places:
        svc.set_places(places)
    return svc


async def kind_of(awaitable) -> str:
    with pytest.raises(TrafficError) as e:
        await awaitable
    return e.value.kind


# ------------------------------------------------------------------ Google answers
async def test_google_answers_with_the_time_now_the_usual_time_and_the_road(online):
    roads = FakeRoads()
    svc = service(online, roads, google=True, tomtom=True)
    answer = await svc.travel("", "work")
    assert roads.hosts() == [GOOGLE_HOST]  # one request, and TomTom isn't asked
    (req,) = roads.requests
    assert req.method == "POST" and str(req.url) == "https://routes.googleapis.com/directions/v2:computeRoutes"
    assert req.headers["x-goog-api-key"] == GOOGLE_KEY and GOOGLE_KEY not in str(req.url)
    assert req.headers["x-goog-fieldmask"] == ("routes.duration,routes.staticDuration,routes.distanceMeters,"
                                               "routes.description,routes.polyline.encodedPolyline,"
                                               "geocodingResults")
    assert roads.google_body() == {
        "origin": {"address": HOME_ADDRESS}, "destination": {"address": WORK_ADDRESS}, "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE", "languageCode": "en", "polylineQuality": "OVERVIEW",
        "regionCode": "ca"}
    assert answer.route == Route("google", 1924, 1452, 21050, "ON-403 E")
    assert (answer.minutes, answer.usual_minutes, answer.delay_minutes, answer.level) == (32, 24, 8, "slow")
    assert answer.spoken() == ("The drive to work takes about 32 minutes right now, 8 minutes more than usual. "
                               "The best way is along ON-403 E.")
    assert answer.summary() == "Google Maps: 32 min now, usually 24 min, 21 km, along ON-403 E."
    assert answer.for_model() == {
        "from": "home", "to": "work", "drive_now": "about 32 minutes", "minutes_now": 32, "usual_minutes": 24,
        "compared_with_usual": "8 minutes more than usual", "traffic": "slow", "main_road": "ON-403 E",
        "distance": "21 km", "source": "Google Maps", "say": answer.spoken()}
    assert_nothing_private(json.dumps(answer.for_model()) + json.dumps(answer.card()))


async def test_without_a_saved_home_the_drive_starts_at_the_weathers_home_town(online):
    roads = FakeRoads()
    svc = service(online, roads, google=True, places={"work": WORK_ADDRESS})
    answer = await svc.travel(None, "Pearson Airport")
    body = roads.google_body()
    assert body["origin"] == {"location": {"latLng": {"latitude": 43.2557, "longitude": -79.8711}}}
    assert body["destination"] == {"address": "Pearson Airport"}
    assert answer.trip.from_home and answer.trip.origin.approximate
    assert answer.spoken().startswith("The drive from Hamilton to Pearson Airport takes about 32 minutes")
    assert answer.for_model()["from"] == "Hamilton (the home town; no home address is saved)"
    assert answer.card()["from"] == "From Hamilton" and answer.card()["to"] == "To Pearson Airport"


async def test_home_is_not_known_at_all(online):
    roads = FakeRoads()
    svc = service(online, roads, google=True, places=None, home=None)
    assert await kind_of(svc.travel("", "Burlington")) == "no_origin"
    assert await kind_of(svc.travel("Burlington", "home")) == "no_origin"
    assert roads.requests == []
    answer = await svc.travel("Burlington", "Pearson Airport")  # both ends said: no home needed
    assert answer.spoken().startswith("The drive from Burlington to Pearson Airport takes")
    assert "regionCode" not in roads.google_body()


async def test_a_place_saved_as_coordinates_and_one_said_as_coordinates(online):
    roads = FakeRoads()
    svc = service(online, roads, google=True, places={"cottage": "44.512, -79.667"})
    await svc.travel("43.65, -79.38", "the cottage")
    body = roads.google_body()
    assert body["origin"] == {"location": {"latLng": {"latitude": 43.65, "longitude": -79.38}}}
    assert body["destination"] == {"location": {"latLng": {"latitude": 44.512, "longitude": -79.667}}}


async def test_miles_where_the_roads_are_in_miles(online):
    roads = FakeRoads()
    svc = service(online, roads, google=True, home=LEEDS, places=None)
    answer = await svc.travel("", "Manchester Airport")
    assert roads.google_body()["regionCode"] == "uk"  # Google's code for the United Kingdom
    assert answer.miles and answer.distance == "13 miles"
    online.settings.set("info.location", {"name": "Hamilton", "latitude": 43.2557, "longitude": -79.8711,
                                          "country_code": "CA"}, source="test")
    assert (await svc.travel("", "Manchester Airport")).distance == "21 km"


# ------------------------------------------------------------------ a place said by its name: the nearest one
WALMART = {"places": [{"location": {"latitude": 43.2301, "longitude": -79.7654}}]}


async def test_a_place_said_by_name_is_the_nearest_one_to_home(online, caplog):
    production_logging(caplog)
    roads = FakeRoads()
    roads.places = WALMART
    svc = service(online, roads, google=True, places=None)
    answer = await svc.travel("", "Walmart")
    (asked,) = roads.place_searches()
    assert asked["textQuery"] == "Walmart" and asked["pageSize"] == 1 and asked["regionCode"] == "ca"
    assert asked["locationBias"] == {"circle": {"center": {"latitude": 43.256, "longitude": -79.871},
                                                "radius": 50000.0}}
    search = roads.to(PLACES_HOST)[0]
    assert search.headers["X-Goog-Api-Key"] == GOOGLE_KEY and search.headers["X-Goog-FieldMask"] == "places.location"
    assert roads.google_body()["destination"] == {"location": {"latLng": {"latitude": 43.2301,
                                                                          "longitude": -79.7654}}}
    assert answer.spoken().startswith("The drive from Hamilton to Walmart takes")  # still called what they said
    assert "traffic: place search result=ok ms=" in caplog.text and "Walmart" not in caplog.text
    svc._answers.clear()
    await svc.travel("", "walmart")  # where it is is remembered: not searched for again
    assert len(roads.place_searches()) == 1


async def test_a_saved_place_and_coordinates_are_never_searched_for(online):
    roads = FakeRoads()
    roads.places = WALMART
    svc = service(online, roads, google=True, places={**PLACES, "cottage": "44.512, -79.667"})
    await svc.travel("", "work")
    await svc.travel("work", "the cottage")
    await svc.travel("43.65, -79.38", "daycare")
    assert roads.place_searches() == [] and roads.hosts() == [GOOGLE_HOST] * 3


async def test_the_destination_is_looked_for_near_where_the_drive_starts(online):
    roads = FakeRoads()
    roads.places = WALMART
    svc = service(online, roads, google=True, places=None)
    await svc.travel("43.65, -79.38", "Walmart")
    (asked,) = roads.place_searches()
    assert asked["locationBias"]["circle"]["center"] == {"latitude": 43.65, "longitude": -79.38}


@pytest.mark.parametrize("answer, result", [((403, {"error": {"status": "PERMISSION_DENIED"}}), "refused"),
                                            ({}, "none"), ({"places": [{"location": {}}]}, "none"),
                                            ((500, {}), "failed"), (httpx.ConnectError, "network")])
async def test_without_the_place_search_the_route_search_gets_the_words(online, caplog, answer, result):
    production_logging(caplog)
    roads = FakeRoads()
    roads.places = answer
    clock = Clock()
    svc = service(online, roads, google=True, places=None, now=clock)
    await svc.travel("", "Walmart")
    assert roads.google_body()["destination"] == {"address": "Walmart"}
    assert f"traffic: place search result={result} ms=" in caplog.text
    assert ("Places API (New)" in caplog.text) is (result == "refused")
    await svc.travel("", "Costco")
    assert len(roads.place_searches()) == (1 if result == "refused" else 2)  # refused: not asked again for a while
    clock.t += 601
    await svc.travel("", "Canadian Tire")
    assert len(roads.place_searches()) == (2 if result == "refused" else 3)


# ------------------------------------------------------------------ TomTom answers
async def test_tomtom_finds_both_places_then_asks_for_the_route(online):
    roads = FakeRoads()
    svc = service(online, roads, tomtom=True)
    answer = await svc.travel("", "work")
    assert roads.hosts() == [TOMTOM_HOST] * 3
    assert sorted(roads.searches()) == sorted([HOME_ADDRESS, WORK_ADDRESS])
    for req in roads.to(TOMTOM_HOST)[:2]:  # near home first: the weather's home town, to three decimals
        assert req.url.params["key"] == TOMTOM_KEY and req.url.params["limit"] == "1"
        assert (req.url.params["lat"], req.url.params["lon"]) == ("43.256", "-79.871")
    (route,) = roads.routes()
    assert route.url.path == "/routing/1/calculateRoute/43.26640,-79.95320:43.46750,-79.68770/json"
    params = dict(route.url.params)
    assert params == {"key": TOMTOM_KEY, "traffic": "true", "travelMode": "car", "routeType": "fastest",
                      "computeTravelTimeFor": "all", "routeRepresentation": "summaryOnly",
                      "sectionType": "importantRoadStretch", "language": "en-GB"}
    assert answer.route == Route("tomtom", 1924, 1452, 21050, "QEW")  # the most important stretch's road number
    assert answer.spoken() == ("The drive to work takes about 32 minutes right now, 8 minutes more than usual. "
                               "The best way is along QEW.")
    assert answer.source == "TomTom"


async def test_tomtom_remembers_where_a_place_is(online):
    roads = FakeRoads()
    svc = service(online, roads, tomtom=True)
    await svc.travel("", "work")
    await svc.travel("", "daycare")
    assert sorted(roads.searches()) == sorted([HOME_ADDRESS, WORK_ADDRESS, DAYCARE_ADDRESS])  # home asked once
    assert len(roads.routes()) == 2


async def test_tomtom_without_the_historic_time_and_without_road_names(online):
    roads = FakeRoads(tomtom=tomtom_route(seconds=1500, usual=1200, delay=240, historic=False, sections=[]))
    answer = await service(online, roads, tomtom=True).travel("", "work")
    assert answer.route == Route("tomtom", 1500, 1260, 21050, "")  # the time now less the delay traffic adds
    assert answer.spoken() == "The drive to work takes about 25 minutes right now, 4 minutes more than usual."
    roads = FakeRoads(tomtom=tomtom_route(sections=[
        {"sectionType": "IMPORTANT_ROAD_STRETCH", "importantRoadStretchIndex": 0,
         "streetName": {"text": "Trafalgar Road"}}]))
    answer = await service(online, roads, tomtom=True).travel("", "work")
    assert answer.route.via == "Trafalgar Road"  # no road number: the street's name


# ------------------------------------------------------------------ which service, and the next one
@pytest.mark.parametrize("failure,result", [
    (GOOGLE_BAD_KEY, "auth"), (GOOGLE_API_OFF, "auth"), (GOOGLE_OVER_LIMIT, "limited"),
    (httpx.ConnectError, "network"), (httpx.ReadTimeout, "timeout"), ((500, {}), "bad_response"),
    (httpx.Response(200, text="<html>not json</html>"), "bad_response"),
])
async def test_when_google_cant_answer_tomtom_is_asked(online, caplog, failure, result):
    production_logging(caplog)
    roads = FakeRoads(google=failure)
    svc = service(online, roads, google=True, tomtom=True)
    answer = await svc.travel("", "work")
    assert answer.source == "TomTom" and roads.hosts()[0] == GOOGLE_HOST and len(roads.routes()) == 1
    assert f"traffic: provider=google result={result} ms=" in caplog.text
    assert "traffic: provider=tomtom result=ok ms=" in caplog.text
    assert_nothing_private(caplog.text)


async def test_the_order_is_the_configs(online):
    online.config.traffic.providers = ["tomtom", "google"]
    roads = FakeRoads()
    svc = service(online, roads, google=True, tomtom=True)
    assert (await svc.travel("", "work")).source == "TomTom"
    assert GOOGLE_HOST not in roads.hosts()
    assert [p["name"] for p in svc.status()["providers"]] == ["tomtom", "google"]


async def test_a_refused_key_with_no_other_service(online):
    roads = FakeRoads(google=GOOGLE_BAD_KEY)
    assert await kind_of(service(online, roads, google=True).travel("", "work")) == "auth"
    roads = FakeRoads(tomtom_search=TOMTOM_BAD_KEY)
    assert await kind_of(service(online, roads, tomtom=True).travel("", "work")) == "auth"
    roads = FakeRoads(tomtom_search=httpx.Response(403, text="<h1>Developer Inactive</h1>"))  # not JSON at all
    assert await kind_of(service(online, roads, tomtom=True).travel("", "work")) == "auth"
    roads = FakeRoads(tomtom=TOMTOM_OVER_LIMIT)
    assert await kind_of(service(online, roads, tomtom=True).travel("", "work")) == "limited"
    roads = FakeRoads(google=GOOGLE_BAD_KEY, tomtom=TOMTOM_BAD_KEY)
    assert await kind_of(service(online, roads, google=True, tomtom=True).travel("", "work")) == "auth"


async def test_no_key_at_all_asks_nobody(online):
    roads = FakeRoads()
    svc = service(online, roads)
    assert await kind_of(svc.travel("", "work")) == "no_key"
    assert roads.requests == [] and svc.ready() == []
    assert svc.status()["answers_with"] == "none"
    online.browser = FakeBrowser()
    assert svc.status()["answers_with"] == "map" and svc.map_possible()
    online.config.traffic.map_fallback = False
    assert svc.status()["answers_with"] == "none"


# ------------------------------------------------------------------ a place or a route that isn't there
async def test_a_place_google_cant_find_is_not_asked_of_tomtom(online, caplog):
    production_logging(caplog)
    roads = FakeRoads(google=GOOGLE_PLACE_NOT_FOUND)
    svc = service(online, roads, google=True, tomtom=True)
    with pytest.raises(TrafficError) as e:
        await svc.travel("", "Zzyzx Florbington")
    assert e.value.kind == "not_found" and e.value.which == "the destination"
    assert str(e.value) == "the traffic service couldn't find the destination; try its full name, or add the town"
    assert roads.hosts() == [PLACES_HOST, GOOGLE_HOST]  # Google's own place search first, then its route search
    assert "Florbington" not in caplog.text and "result=not_found" in caplog.text
    roads = FakeRoads(google=GOOGLE_ADDRESS_NOT_FOUND)
    assert await kind_of(service(online, roads, google=True, tomtom=True).travel("", "Zzyzx")) == "not_found"
    assert roads.hosts() == [PLACES_HOST, GOOGLE_HOST]


async def test_a_place_tomtom_cant_find(online):
    roads = FakeRoads()
    svc = service(online, roads, tomtom=True)
    with pytest.raises(TrafficError) as e:
        await svc.travel("Zzyzx Florbington", "work")
    assert e.value.kind == "not_found" and e.value.which == "the starting place"
    assert roads.routes() == []
    roads = FakeRoads(tomtom_search=TOMTOM_NOTHING_FOUND)
    assert await kind_of(service(online, roads, tomtom=True).travel("", "work")) == "not_found"


async def test_no_route_between_the_places(online):
    roads = FakeRoads(google=GOOGLE_NO_ROUTE)
    svc = service(online, roads, google=True, tomtom=True)
    assert await kind_of(svc.travel("", "work")) == "no_route"
    assert roads.hosts() == [GOOGLE_HOST]  # the other service would say the same
    roads = FakeRoads(google={})
    assert await kind_of(service(online, roads, google=True).travel("", "work")) == "no_route"
    roads = FakeRoads(tomtom=TOMTOM_NO_ROUTE)
    assert await kind_of(service(online, roads, tomtom=True).travel("", "work")) == "no_route"
    roads = FakeRoads(tomtom={"formatVersion": "0.0.12", "routes": []})
    assert await kind_of(service(online, roads, tomtom=True).travel("", "work")) == "no_route"


async def test_an_answer_that_makes_no_sense(online):
    roads = FakeRoads(google={"routes": [{"distanceMeters": 5}]})  # a route without its time
    assert await kind_of(service(online, roads, google=True).travel("", "work")) == "bad_response"
    roads = FakeRoads(tomtom={"routes": [{"summary": {"lengthInMeters": 5}}]})
    assert await kind_of(service(online, roads, tomtom=True).travel("", "work")) == "bad_response"
    roads = FakeRoads(google=(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT"}}))
    assert await kind_of(service(online, roads, google=True, tomtom=True).travel("", "work")) == "bad_request"
    assert TOMTOM_HOST not in roads.hosts()


# ------------------------------------------------------------------ slow and unreachable
async def test_a_service_that_takes_too_long(online, caplog):
    production_logging(caplog)
    online.config.traffic.timeout_seconds = 0.15
    roads = FakeRoads(delay=2.0)
    svc = service(online, roads, google=True, tomtom=True)
    assert await kind_of(svc.travel("", "work")) == "timeout"
    assert "traffic: provider=google result=timeout ms=150" in caplog.text
    assert svc.status()["last"]["result"] == "timeout"
    assert_nothing_private(caplog.text)
    await svc.aclose()


async def test_no_internet(online, caplog):
    production_logging(caplog)
    roads = FakeRoads(google=httpx.ConnectError, tomtom_search=httpx.ConnectError)
    svc = service(online, roads, google=True, tomtom=True)
    with pytest.raises(TrafficError) as e:
        await svc.travel("", "work")
    assert e.value.kind == "network" and str(e.value) == ("the traffic service couldn't be reached (is the robot "
                                                           "online?)")
    assert e.value.__cause__ is None and e.value.__suppress_context__  # httpx's own error (it names the address) is dropped
    assert_nothing_private(caplog.text)


# ------------------------------------------------------------------ privacy: the switches
async def test_nothing_is_sent_while_cloud_communication_is_off(ctx):
    roads = FakeRoads()
    svc = service(ctx, roads, google=True, tomtom=True)  # the test context starts with the cloud switch off
    assert svc.blocked_reason() == "cloud_off"
    assert await kind_of(svc.travel("", "work")) == "cloud_off"
    trip = Trip(Spot("home", query=HOME_ADDRESS, saved=True), Spot("work", query=WORK_ADDRESS, saved=True), True)
    assert await kind_of(svc.answer(trip)) == "cloud_off"  # however it is asked
    assert roads.requests == []
    assert svc.status()["blocked"] == "cloud_off"


async def test_nothing_is_sent_in_offline_mode():
    ctx = make_test_context(mode="offline")
    try:
        roads = FakeRoads()
        svc = service(ctx, roads, google=True, tomtom=True)
        assert svc.blocked_reason() == "offline"
        assert await kind_of(svc.travel("", "work")) == "offline"
        assert roads.requests == []
    finally:
        ctx.db.close()


async def test_switched_off_in_the_config(online):
    online.config.traffic.enabled = False
    roads = FakeRoads()
    assert await kind_of(service(online, roads, google=True).travel("", "work")) == "switched_off"
    assert roads.requests == []


# ------------------------------------------------------------------ privacy: the logs and the status
async def test_places_addresses_and_keys_never_reach_the_logs(online, caplog):
    production_logging(caplog)
    roads = FakeRoads()
    svc = service(online, roads, google=True, tomtom=True)
    await svc.travel("", "work")
    await svc.travel("daycare", "Pearson Airport")
    online.config.google_maps_api_key = None
    await svc.travel("work", "Hamilton Airport")  # TomTom: its key and the places are in the request's address
    with pytest.raises(TrafficError):
        await svc.travel("", "Zzyzx Florbington")
    svc.set_places({**PLACES, "grandma": "3 Marigold Lane, Guelph"})
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("littlebot.info.traffic")]
    searches = [line for line in lines if line.startswith("traffic: place search")]
    assert len(searches) == 1 and "Pearson" not in searches[0]
    lines = [line for line in lines if line not in searches]
    assert len(lines) == 6 and lines[-1] == "traffic: saved places changed (4 saved)"
    lines = lines[1:]
    for line in lines[:2]:
        assert line.startswith("traffic: provider=google result=ok ms=")
    assert lines[2].startswith("traffic: provider=tomtom result=ok ms=")
    assert lines[3].startswith("traffic: provider=tomtom result=not_found ms=")
    assert_nothing_private(caplog.text)
    for word in ("Pearson", "Airport", "Florbington", "Dundas", "Oakville", "daycare", "grandma", "Guelph"):
        assert word not in caplog.text, word


async def test_the_status_says_only_whether_a_key_is_set(online):
    svc = service(online, FakeRoads(), google=True)
    await svc.travel("", "work")
    st = svc.status()
    assert st["providers"] == [{"name": "google", "label": "Google Maps", "key_set": True, "asked": 1},
                               {"name": "tomtom", "label": "TomTom", "key_set": False, "asked": None}]
    assert st["answers_with"] == "google" and st["blocked"] is None and st["home_saved"] is True
    assert st["last"]["provider"] == "google" and st["last"]["result"] == "ok"
    assert set(st["last"]) == {"provider", "result", "ms", "seconds_ago"}
    assert GOOGLE_KEY not in json.dumps(st)
    # the saved places are the parent's own list (their dashboard page shows them back)
    assert st["places"][0] == {"name": "home", "address": HOME_ADDRESS}


# ------------------------------------------------------------------ saved places
def test_saved_places_are_checked():
    assert clean_places([{"name": " My Work ", "address": "  480 Quillfeather\tAvenue,  Oakville "},
                         {"name": "", "address": ""}]) == {"work": "480 Quillfeather Avenue, Oakville"}
    assert clean_places({"Grandma's": "3 Marigold Lane"}) == {"grandma's": "3 Marigold Lane"}
    for bad in ([{"name": "", "address": "9 Marigold Lane"}], [{"name": "work", "address": ""}],
                [{"name": "work", "address": "x" * 161}], [{"name": "!!!", "address": "9 Marigold Lane"}],
                [{"name": "work", "address": "a b c"}, {"name": "the work", "address": "d e f"}],
                [{"name": f"p{i}", "address": "9 Marigold Lane"} for i in range(13)], "work"):
        with pytest.raises(ValueError) as e:
            clean_places(bad)
        assert "Marigold" not in str(e.value)  # what it says never repeats an address
    assert place_name("To the Daycare") == "daycare" and place_name("OUR place") == "place"


async def test_saved_places_are_found_by_how_they_are_said(online):
    roads = FakeRoads()
    svc = service(online, roads, google=True)
    for said in ("work", "Work", "my work", "the office", "to work"):
        svc._answers.clear()
        answer = await svc.travel("", said)
        assert answer.trip.destination == Spot("work", query=WORK_ADDRESS, saved=True), said
    answer = await svc.travel("work", "my house")
    assert answer.trip.destination.label == "home" and answer.spoken().startswith("The drive from work home takes")
    assert answer.card()["to"] == "Home" and answer.card()["from"] == "From work"
    assert svc.place_names() == ["home", "work", "daycare"]
    assert await kind_of(svc.travel("home", "my house")) == "same_place"
    assert await kind_of(svc.travel("", "")) == "bad_place"


async def test_a_street_address_said_out_loud_was_taken_out_before_it_got_here(online):
    roads = FakeRoads()
    svc = service(online, roads, google=True)
    with pytest.raises(TrafficError) as e:
        await svc.travel("", "[address]")
    assert e.value.kind == "private_address" and "saved place" in str(e.value)
    assert await kind_of(svc.travel("[address] in Dundas", "work")) == "private_address"
    assert roads.requests == []


async def test_the_map_address_for_the_no_key_fallback(online):
    svc = service(online, FakeRoads(), places={"work": WORK_ADDRESS})
    trip, _town = await svc.trip("", "work")
    assert svc.map_url(trip) == ("https://www.google.com/maps/dir/?api=1&origin=43.25570%2C-79.87110&destination="
                                 "480+Quillfeather+Avenue%2C+Oakville&travelmode=driving")


# ------------------------------------------------------------------ asked again
async def test_the_same_drive_asked_again_soon_is_not_fetched_again(online):
    clock = Clock()
    roads = FakeRoads()
    svc = service(online, roads, google=True, now=clock)
    await svc.travel("", "work")
    clock.t += 60
    await svc.travel("home", "the office")
    assert len(roads.requests) == 1
    clock.t += 120  # the traffic has changed by now
    await svc.travel("", "work")
    assert len(roads.requests) == 2
    await svc.travel("work", "home")  # the other way is another drive
    assert len(roads.requests) == 3


# ------------------------------------------------------------------ words and numbers
def _answer(seconds: int, usual: int | None, via: str = "", meters: int | None = None, miles: bool = False) -> Answer:
    trip = Trip(Spot("home", query="x", saved=True), Spot("work", query="y", saved=True), from_home=True)
    return Answer(trip, Route("tomtom", seconds, usual, meters, via), miles=miles)


def test_minutes_as_people_say_them():
    assert say_minutes(1) == "about a minute" and say_minutes(32) == "about 32 minutes"
    assert say_minutes(60) == "about 1 hour" and say_minutes(83) == "about 1 hour and 25 minutes"
    assert say_minutes(118) == "about 2 hours" and say_minutes(8, about=False) == "8 minutes"
    assert short_minutes(32) == "32 min" and short_minutes(85) == "1 h 25 min" and short_minutes(120) == "2 h"
    assert round_delay(8) == 8 and round_delay(23) == 25 and round_delay(37) == 35
    assert distance_text(21050, miles=False) == "21 km" and distance_text(4460, miles=False) == "4.5 km"
    assert distance_text(21050, miles=True) == "13 miles" and distance_text(1609, miles=True) == "1 mile"
    assert distance_text(None, miles=True) == "" and distance_text(0, miles=False) == ""


def test_what_littlebot_says_for_each_kind_of_traffic():
    assert _answer(1440, 1452, "QEW").spoken() == ("The drive to work takes about 24 minutes right now, about the "
                                                    "same as usual. The best way is along QEW.")
    assert _answer(1200, 1452).spoken() == "The drive to work takes about 20 minutes right now, a bit quicker than usual."
    assert _answer(3300, 1452, "QEW").spoken() == ("The drive to work takes about 55 minutes right now, 30 minutes "
                                                    "more than usual. Traffic is heavy along QEW.")
    assert _answer(1924, None, "QEW").spoken() == ("The drive to work takes about 32 minutes right now. The best way "
                                                    "is along QEW.")
    levels = [_answer(s, 1200).level for s in (1000, 1210, 1380, 1560, 1900, 2500)]
    assert levels == ["quicker", "clear", "a little slow", "slow", "heavy", "heavy"]
    assert _answer(1924, None).level == "unknown" and "traffic" not in _answer(1924, None).for_model()


def test_the_cards_spec():
    assert _answer(1924, 1452, "QEW", 21050).card() == {
        "card": "traffic", "to": "To work", "from": "", "minutes": 32, "time": "32 min",
        "delay": "8 min more than usual", "level": "slow", "usual": "Usually 24 min", "via": "QEW",
        "distance": "21 km", "source": "TomTom"}
    assert _answer(1440, 1452).card()["delay"] == "No delay"
    assert _answer(1200, 1452).card()["delay"] == "Quicker than usual"
    assert _answer(1924, None).card()["delay"] == "" and _answer(1924, None).card()["usual"] == ""


# ---------------------------------------------------------------- the route on a map (the traffic card)
LINE = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"  # Google's own example: (38.5, -120.2), (40.7, -120.95), (43.252, -126.453)
PNG = bytes.fromhex("89504e470d0a1a0a") + b"picture"


def test_the_route_line_is_decoded():
    from littlebot.info.traffic import decode_line

    assert decode_line(LINE) == [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)]
    assert decode_line("") == [] and decode_line("_p~iF~ps|U_ul") == [] and decode_line("\x01\x02") == []


async def test_the_routes_picture_is_asked_for_after_the_answer_and_never_logged(online, caplog):
    """With a Google key the route is drawn on a map for the card: one picture from Maps Static API, asked for in
    the background, with the route's own line in the traffic's colour. The card's spec holds a token only."""
    caplog.set_level(logging.DEBUG, logger="littlebot")  # (httpx's own logger is kept quiet: logging_setup.py)
    answer_body = google_route()
    answer_body["routes"][0]["polyline"] = {"encodedPolyline": LINE}
    roads = FakeRoads(google=answer_body)
    roads.pictures = httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
    svc = service(online, roads, google=True)
    answer = await svc.travel("", "work")
    assert answer.route.line == LINE
    token = svc.start_map(answer)
    assert token and svc.map_picture(token) is None  # not there yet: nothing waits for it
    await asyncio.sleep(0.05)
    assert svc.map_picture(token) == PNG and svc.status()["map_picture"] == "ok"
    req = roads.requests[-1]
    assert req.url.host == "maps.googleapis.com" and req.url.path == "/maps/api/staticmap"
    q = req.url.params
    assert q["size"] == "516x402" and q["path"] == f"color:0xf28c1eff|weight:6|enc:{LINE}" and q["key"] == GOOGLE_KEY
    assert q.get_list("markers") == ["size:mid|color:0x1a73e8|38.50000,-120.20000",
                                     "color:0xd9363e|43.25200,-126.45300"]
    assert "traffic: map picture result=ok" in caplog.text
    mine = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("littlebot"))
    assert GOOGLE_KEY not in mine and "Zebrawood" not in mine and "enc:" not in mine
    # refused (Maps Static API isn't switched on for the key): no picture, and the log says what to switch on
    roads.pictures = httpx.Response(403, content=b"The Google Maps Platform server rejected your request.")
    token = svc.start_map(answer)
    await asyncio.sleep(0.05)
    assert svc.map_picture(token) is None and svc.status()["map_picture"] == "refused"
    assert "switch on 'Maps Static API'" in caplog.text
    await svc.aclose()


async def test_no_picture_without_a_google_key_or_a_route_line(online):
    roads = FakeRoads()
    svc = service(online, roads, google=True)
    assert svc.start_map(await svc.travel("", "work")) is None  # Google gave no line
    await svc.aclose()
    svc = service(online, FakeRoads(), tomtom=True)
    assert svc.start_map(await svc.travel("", "work")) is None  # TomTom: the words alone
    await svc.aclose()
