"""Stand-ins for the two traffic services (Google's Routes API and TomTom) and the robot's browser view: no network.

The answers have the shapes the services' documentation gives (12.2026; docs/TRAFFIC.md lists the pages). The
addresses and keys here are made up, and distinctive on purpose: the tests look for them in logs and results.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import unquote

import httpx
from pydantic import SecretStr

GOOGLE_HOST = "routes.googleapis.com"
TOMTOM_HOST = "api.tomtom.com"
PLACES_HOST = "places.googleapis.com"
GOOGLE_KEY = "fake-google-maps-key-0031"
TOMTOM_KEY = "fake-tomtom-key-0032"
HOME_ADDRESS = "17 Zebrawood Crescent, Dundas, Ontario"
WORK_ADDRESS = "480 Quillfeather Avenue, Oakville"
DAYCARE_ADDRESS = "9 Marigold Lane, Dundas"
# Words that must never show up in a log line, a tool result or a card (parts of the addresses and the keys).
PRIVATE_WORDS = ("Zebrawood", "Quillfeather", "Marigold", GOOGLE_KEY, TOMTOM_KEY)

# The home town the weather knows (the dashboard's choice: nothing is looked up).
HAMILTON = {"name": "Hamilton", "latitude": 43.2557, "longitude": -79.8711, "region": "Ontario", "country": "Canada",
            "country_code": "CA", "timezone": "America/Toronto"}
LEEDS = {"name": "Leeds", "latitude": 53.7965, "longitude": -1.5478, "region": "England", "country": "United Kingdom",
         "country_code": "GB", "timezone": "Europe/London"}

# ---------------------------------------------------------------- Google: computeRoutes
GOOGLE_GEOCODED = {"geocoderStatus": {}, "type": ["premise"], "placeId": "ChIJfakefakefakefake0001"}


def google_route(seconds: int = 1924, usual: int = 1452, meters: int = 21050,
                 description: str = "ON-403 E") -> dict[str, Any]:
    """A computeRoutes answer for the field mask LittleBot sends (durations are strings in seconds)."""
    return {"routes": [{"distanceMeters": meters, "duration": f"{seconds}s", "staticDuration": f"{usual}s",
                        "description": description}],
            "geocodingResults": {"origin": dict(GOOGLE_GEOCODED), "destination": dict(GOOGLE_GEOCODED)}}


GOOGLE_NO_ROUTE: dict[str, Any] = {"geocodingResults": {"origin": dict(GOOGLE_GEOCODED),
                                                         "destination": dict(GOOGLE_GEOCODED)}}
# The destination's words matched no place: Google's own search says so for that end.
GOOGLE_PLACE_NOT_FOUND: dict[str, Any] = {"geocodingResults": {
    "origin": dict(GOOGLE_GEOCODED),
    "destination": {"geocoderStatus": {"code": 5, "message": "Geocoding failed"}}}}
GOOGLE_BAD_KEY = (400, {"error": {
    "code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT",
    "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID",
                 "domain": "googleapis.com", "metadata": {"service": "routes.googleapis.com"}}]}})
GOOGLE_API_OFF = (403, {"error": {
    "code": 403, "message": "Routes API has not been used in project 000000000000 before or it is disabled.",
    "status": "PERMISSION_DENIED",
    "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "SERVICE_DISABLED",
                 "domain": "googleapis.com", "metadata": {"service": "routes.googleapis.com"}}]}})
GOOGLE_OVER_LIMIT = (429, {"error": {"code": 429, "message": "Quota exceeded for quota metric 'ComputeRoutes'.",
                                     "status": "RESOURCE_EXHAUSTED"}})
GOOGLE_ADDRESS_NOT_FOUND = (404, {"error": {"code": 404, "message": "Address not found.", "status": "NOT_FOUND"}})

# ---------------------------------------------------------------- TomTom: fuzzy search, calculateRoute
TOMTOM_PLACES = {
    HOME_ADDRESS.lower(): (43.2664, -79.9532),
    WORK_ADDRESS.lower(): (43.4675, -79.6877),
    DAYCARE_ADDRESS.lower(): (43.2701, -79.9401),
    "pearson airport": (43.6777, -79.6248),
    "hamilton airport": (43.1736, -79.9350),
    "burlington": (43.3255, -79.7990),
}


def tomtom_search(lat: float, lon: float) -> dict[str, Any]:
    return {"summary": {"query": "", "queryType": "NON_NEAR", "queryTime": 41, "numResults": 1, "offset": 0,
                        "totalResults": 12, "fuzzyLevel": 1},
            "results": [{"type": "Point Address", "id": "fake-0001", "score": 9.1,
                         "address": {"municipality": "Somewhere", "countryCode": "CA"},
                         "position": {"lat": lat, "lon": lon}}]}


TOMTOM_NOTHING_FOUND: dict[str, Any] = {"summary": {"query": "", "queryType": "NON_NEAR", "queryTime": 12,
                                                     "numResults": 0, "offset": 0, "totalResults": 0,
                                                     "fuzzyLevel": 2}, "results": []}


def tomtom_route(seconds: int = 1924, usual: int = 1452, meters: int = 21050, delay: int | None = None,
                 sections: list[dict[str, Any]] | None = None, historic: bool = True) -> dict[str, Any]:
    """A calculateRoute answer with computeTravelTimeFor=all and sectionType=importantRoadStretch."""
    summary: dict[str, Any] = {
        "lengthInMeters": meters, "travelTimeInSeconds": seconds,
        "trafficDelayInSeconds": seconds - usual if delay is None else delay, "trafficLengthInMeters": 5200,
        "departureTime": "2026-12-04T17:05:11-05:00", "arrivalTime": "2026-12-04T17:37:15-05:00"}
    if historic:
        summary.update({"noTrafficTravelTimeInSeconds": usual - 70, "historicTrafficTravelTimeInSeconds": usual,
                        "liveTrafficIncidentsTravelTimeInSeconds": seconds})
    if sections is None:
        sections = [
            {"startPointIndex": 0, "endPointIndex": 310, "sectionType": "TRAVEL_MODE", "travelMode": "car"},
            {"startPointIndex": 150, "endPointIndex": 290, "sectionType": "IMPORTANT_ROAD_STRETCH",
             "importantRoadStretchIndex": 1, "streetName": {"text": "Trafalgar Road"}},
            {"startPointIndex": 20, "endPointIndex": 150, "sectionType": "IMPORTANT_ROAD_STRETCH",
             "importantRoadStretchIndex": 0, "streetName": {"text": "Queen Elizabeth Way"},
             "roadNumbers": [{"text": "QEW"}]},
        ]
    return {"formatVersion": "0.0.12", "routes": [{"summary": summary, "sections": sections}]}


TOMTOM_NO_ROUTE = (400, {"formatVersion": "0.0.12", "error": {"description": "No route found"},
                         "detailedError": {"message": "No route found", "code": "NO_ROUTE_FOUND"}})
TOMTOM_BAD_KEY = (403, {"detailedError": {"code": "Forbidden",
                                          "message": "You are not allowed to access this endpoint"}})
TOMTOM_OVER_LIMIT = (429, {"detailedError": {"code": "TooManyRequests", "message": "Too Many Requests"}})


class FakeRoads:
    """httpx handler for routes.googleapis.com and api.tomtom.com.

    ``google`` / ``tomtom``: what the route request gets: an answer (dict), (status, dict), or an exception to raise
    (httpx.ConnectError ...). ``tomtom_search``: the same for TomTom's place search (None: looked up in
    TOMTOM_PLACES, nothing found otherwise). ``delay``: seconds before every answer."""

    def __init__(self, *, google: Any = None, tomtom: Any = None, tomtom_search: Any = None,
                 delay: float = 0.0) -> None:
        self.google = google_route() if google is None else google
        self.tomtom = tomtom_route() if tomtom is None else tomtom
        self.tomtom_search = tomtom_search
        self.delay = delay
        self.requests: list[httpx.Request] = []
        # Google's place search (places.googleapis.com): by default not switched on for the key, as on a key
        # set up for routes only, so the route search gets the words. A dict or (status, dict) answers it.
        self.places: Any = (403, {"error": {"code": 403, "status": "PERMISSION_DENIED"}})

    @staticmethod
    def _answer(what: Any, request: httpx.Request) -> httpx.Response:
        if isinstance(what, BaseException) or (isinstance(what, type) and issubclass(what, BaseException)):
            raise what("fake failure", request=request) if isinstance(what, type) else what
        if isinstance(what, httpx.Response):
            return what
        status, body = what if isinstance(what, tuple) else (200, what)
        return httpx.Response(status, json=body)

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        host, path = request.url.host, request.url.path
        if host == GOOGLE_HOST and path == "/directions/v2:computeRoutes" and request.method == "POST":
            return self._answer(self.google, request)
        if host == PLACES_HOST and path == "/v1/places:searchText" and request.method == "POST":
            return self._answer(self.places, request)
        if host == "maps.googleapis.com" and path == "/maps/api/staticmap" and request.method == "GET":
            return self._answer(getattr(self, "pictures", (404, {})), request)
        if host == TOMTOM_HOST and path.startswith("/search/2/search/") and request.method == "GET":
            if self.tomtom_search is not None:
                return self._answer(self.tomtom_search, request)
            words = unquote(request.url.raw_path.decode().split("?")[0].rsplit("/", 1)[-1]).removesuffix(".json")
            found = TOMTOM_PLACES.get(words.lower())
            return httpx.Response(200, json=tomtom_search(*found) if found else TOMTOM_NOTHING_FOUND)
        if host == TOMTOM_HOST and path.startswith("/routing/1/calculateRoute/") and request.method == "GET":
            return self._answer(self.tomtom, request)
        return httpx.Response(404, json={})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def hosts(self) -> list[str]:
        return [r.url.host for r in self.requests]

    def to(self, host: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == host]

    def google_body(self, i: int = -1) -> dict[str, Any]:
        import json  # noqa: PLC0415

        return json.loads(self.to(GOOGLE_HOST)[i].content)

    def place_searches(self) -> list[dict[str, Any]]:
        """What Google's place search was asked, each as its JSON body."""
        import json  # noqa: PLC0415

        return [json.loads(r.content) for r in self.to(PLACES_HOST)]

    def routes(self) -> list[httpx.Request]:
        return [r for r in self.to(TOMTOM_HOST) if "/calculateRoute/" in r.url.path]

    def searches(self) -> list[str]:
        """The words TomTom's place search was asked for."""
        return [unquote(r.url.raw_path.decode().split("?")[0].rsplit("/", 1)[-1]).removesuffix(".json")
                for r in self.to(TOMTOM_HOST) if "/search/2/search/" in r.url.path]


class FakeBrowser:
    """The robot's browser view (littlebot/browser): what the map fallback opens."""

    def __init__(self, *, offered: bool = True, result: dict[str, Any] | None = None) -> None:
        self._offered = offered
        self.result = {"ok": True, "showing": "Google"} if result is None else result
        self.opened: list[dict[str, Any]] = []

    def offered(self) -> bool:
        return self._offered

    async def open(self, query: str | None = None, url: str | None = None, *, source: str = "tool") -> dict[str, Any]:
        self.opened.append({"query": query, "url": url, "source": source})
        return dict(self.result)


def set_keys(ctx: Any, *, google: bool = False, tomtom: bool = False) -> None:
    ctx.config.google_maps_api_key = SecretStr(GOOGLE_KEY) if google else None
    ctx.config.tomtom_api_key = SecretStr(TOMTOM_KEY) if tomtom else None


def traffic_service(ctx: Any, roads: FakeRoads | None = None, *, home: dict[str, Any] | None = HAMILTON,
                    google: bool = False, tomtom: bool = False, **kw: Any) -> Any:
    """A TrafficService on ``ctx`` (``ctx.extras["traffic"]``, as get_traffic would make it) that asks ``roads``.
    The weather's home town is ``home`` (None: not known), with no network behind it either."""
    from weather_fakes import FakeWeb, weather_service  # noqa: PLC0415

    from littlebot.info.traffic import TrafficService  # noqa: PLC0415

    weather_service(ctx, FakeWeb(ip_ok=()))
    ctx.settings.set("info.location", dict(home) if home else {}, source="test")
    set_keys(ctx, google=google, tomtom=tomtom)
    svc = TrafficService(ctx, transport=(roads or FakeRoads()).transport(), **kw)
    ctx.extras["traffic"] = svc
    return svc


def production_logging(caplog: Any) -> None:
    """Capture everything the way the robot logs it: INFO, with httpx and httpcore at WARNING (setup_logging: at
    INFO httpx writes whole request addresses, which is why LittleBot never runs it there)."""
    caplog.set_level(logging.WARNING, logger="httpx")
    caplog.set_level(logging.WARNING, logger="httpcore")
    caplog.set_level(logging.INFO)  # (last: each call also sets what the capture itself lets through)


def assert_nothing_private(text: str) -> None:
    for word in PRIVATE_WORDS:
        assert word not in text, f"{word!r} leaked"
