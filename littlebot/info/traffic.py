"""Traffic for LittleBot's tools: how long a drive takes right now, how much slower than usual, and the main road.

Which service answers (``traffic.providers``, the first that has a key; docs/TRAFFIC.md says what each costs):

    google   Google Maps Platform, Routes API (the owner's own key, a Cloud project with billing):
               POST https://routes.googleapis.com/directions/v2:computeRoutes
               headers  X-Goog-Api-Key: <key>   X-Goog-FieldMask: routes.duration,routes.staticDuration,...
               body     {"origin": {"address": ".."} | {"location": {"latLng": {..}}}, "destination": {..},
                         "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE", "regionCode": "ca"}
               answer   {"routes": [{"duration": "1924s", "staticDuration": "1452s", "distanceMeters": 21050,
                                     "description": "ON-403 E"}], "geocodingResults": {..}}
             Google finds the places itself (an address, a place's name, a town). ``duration`` is with traffic now,
             ``staticDuration`` the usual time.
    tomtom   TomTom (a free key, no card): each place is found first, then the route is asked:
               GET https://api.tomtom.com/search/2/search/<words>.json?key=..&limit=1&lat=..&lon=..
               GET https://api.tomtom.com/routing/1/calculateRoute/<lat,lon>:<lat,lon>/json?key=..&traffic=true
                   &computeTravelTimeFor=all&routeRepresentation=summaryOnly&sectionType=importantRoadStretch
               answer   {"routes": [{"summary": {"travelTimeInSeconds": 1924, "historicTrafficTravelTimeInSeconds":
                                     1452, "trafficDelayInSeconds": 430, "lengthInMeters": 21050}, "sections": [..]}]}

The next service is asked only when the one before refuses its key, is over its limit or can't be reached. With no
key at all the skill (littlebot/skills/traffic.py) shows Google Maps' directions in the browser view instead
(``map_url``): no key, no cost, but LittleBot can't read the times out.

Places: "home", "work" and any other name the parent saved on the dashboard (the setting ``traffic.places``, name ->
address). Home without a saved address is the weather's home town (littlebot/info/weather.py), which is only a town:
the answer then says "from <town>". Distances follow the weather's units (miles where the wind is in mph).

Privacy: places and addresses are personal. They go to the one service being asked and nowhere else: never into a
log line (those say the service, the result and the milliseconds), and a saved place's address never into a tool
result or a card: besides the service it is shown only to the signed-in parent, on the dashboard page where they
typed it. A street address said out loud never reaches this module at all
(LittleBot takes addresses out before its internet brain hears them): the tool then asks for a saved place or a
place's name. Nothing is sent in offline mode or while cloud communication is off in Privacy. The keys are read with
``config.secret`` when a request is made and are never logged or returned.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from dataclasses import dataclass, replace
from typing import Any, Callable
from urllib.parse import quote, urlencode

import httpx

from littlebot.info.weather import Place, get_weather, parse_coordinates, temperature_units, wind_units

log = logging.getLogger("littlebot.info.traffic")

GOOGLE_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
GOOGLE_FIELDS = ("routes.duration,routes.staticDuration,routes.distanceMeters,routes.description,"
                 "routes.polyline.encodedPolyline,geocodingResults")
# The route on a map, for the traffic card: Google's Maps Static API draws it (one picture; "Maps Static API" has to
# be switched on for the same key, docs/TRAFFIC.md). The line is the route's overview from the same Routes answer, in
# the colour of the traffic on it; the picture is asked for after the answer, so nothing waits for it.
STATIC_MAP_URL = "https://maps.googleapis.com/maps/api/staticmap"
MAP_SIZE = (516, 402)  # px, the card's right side (littlebot/screens/cards/traffic.py); Google's limit is 640
MAP_LINE_MAX = 7000  # characters of route line in the picture's address (Google takes 16,384 in all)
MAP_KEEP = 4  # pictures kept in memory (the newest)
MAP_LINE_COLORS = {"clear": "0x1e9e5aff", "quicker": "0x1e9e5aff", "a little slow": "0xf28c1eff",
                   "slow": "0xf28c1eff", "heavy": "0xd9363eff", "unknown": "0x1a73e8ff"}
# A place said by its name alone ("Walmart", "the library") is looked for near home first: Google's place search
# (Places API (New), Text Search) leans towards a circle round home and gives the nearest match's coordinates.
# Without it Google's route search gets the bare words and no idea where home is.
PLACES_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELDS = "places.location"
PLACES_RADIUS_M = 50000.0  # the widest circle Google takes; it only leans that way, nothing is ruled out
PLACES_OFF_S = 600.0  # after Google refuses the place search (not switched on for the key), not asked for this long
TOMTOM_SEARCH_URL = "https://api.tomtom.com/search/2/search/{query}.json"
TOMTOM_ROUTE_URL = "https://api.tomtom.com/routing/1/calculateRoute/{points}/json"
MAPS_DIRECTIONS_URL = "https://www.google.com/maps/dir/"

PLACES_SETTING = "traffic.places"
MAX_PLACES = 12
MAX_NAME = 30
MAX_ADDRESS = 160
MAX_QUERY = 120  # characters of a spoken place sent to a traffic service
FOUND_TTL_S = 24 * 3600.0  # where a place is (TomTom's search), kept in memory this long
TOWN_WAIT_S = 2.0  # the weather's home town, for "from home" without a saved address
REQUEST_SHARE = 0.7  # of the answer's time one request may take (so the next service still has a moment)

# A service that fails one of these ways is skipped for the next one that has a key; anything else is the answer.
NEXT_PROVIDER = frozenset({"auth", "limited", "network", "timeout", "bad_response"})
# ... and when no service could be asked at all for one of these, the map in the browser is the fallback.
MAP_INSTEAD = frozenset({"no_key", "auth", "limited"})

ERRORS = {
    "switched_off": "the traffic tool is switched off in LittleBot's config (traffic.enabled)",
    "offline": "LittleBot is in offline mode, so it can't check the traffic",
    "cloud_off": "cloud communication is off in Privacy, so LittleBot can't check the traffic",
    "no_key": "no traffic service is set up on LittleBot yet; a grown-up can add a TomTom or Google Maps key on the "
              "dashboard (More, Keys)",
    "auth": "the traffic service refused LittleBot's key (a wrong key, or its free requests are used up); a "
            "grown-up can check it on the dashboard (More, Keys)",
    "limited": "the traffic service is busy, or its free requests are used up for now",
    "not_found": "the traffic service couldn't find {which}; try its full name, or add the town",
    "no_route": "no driving route was found between those two places; if a name could be somewhere else too, add "
                "the town",
    "bad_request": "the traffic service couldn't use those places; try a place's full name, or add the town",
    "timeout": "the traffic service didn't answer in time",
    "network": "the traffic service couldn't be reached (is the robot online?)",
    "bad_response": "the traffic service gave an answer LittleBot couldn't read",
    "bad_place": "say where the drive goes to",
    "no_origin": "LittleBot doesn't know where home is yet; say where the drive starts, or a grown-up can save a "
                 "home address on the dashboard (Settings, Traffic)",
    "private_address": "LittleBot keeps street addresses to itself, so it didn't pass that address on; ask with a "
                       "saved place (a grown-up saves an address under a name on the dashboard: Settings, Traffic), "
                       "a place's name or a town",
    "same_place": "those are the same place",
}
SOURCES = {"google": "Google Maps", "tomtom": "TomTom"}
KEY_ATTRS = {"google": "google_maps_api_key", "tomtom": "tomtom_api_key"}
# What LittleBot's privacy scrub leaves where an address was said (littlebot/safety/content.py).
_SCRUBBED = re.compile(r"\[(?:address|phone|email|number|name|school)\]", re.I)
_NAME_OK = re.compile(r"^[a-z0-9][a-z0-9' ]*$")
_LEADING = ("my ", "our ", "the ", "to ", "from ", "at ")
_CONTROL = re.compile(r"[\x00-\x1f\x7f​-‏‪-‮⁦-⁩]")
# Other words for the two places every family has (used only when nothing is saved under the word itself).
ALIASES = {"house": "home", "home address": "home", "our place": "home", "my place": "home",
           "office": "work", "job": "work", "workplace": "work"}
_GOOGLE_REASON = re.compile(r"^[A-Z][A-Z_]{2,40}$")


class TrafficError(Exception):
    """Why there is no traffic answer: ``kind`` is a key of ERRORS; str() is a plain sentence. ``which``: "the
    starting place" / "the destination" for a place that wasn't found (never the place's words)."""

    def __init__(self, kind: str, which: str | None = None, *, provider: str | None = None) -> None:
        self.kind = kind if kind in ERRORS else "bad_response"
        self.which = which
        self.provider = provider
        super().__init__(ERRORS[self.kind].format(which=which or "one of the places"))


@dataclass(frozen=True)
class Spot:
    """One end of a drive. ``label`` is what it is called out loud and on the screen ("home", "work", "Pearson
    Airport", a town); ``query`` the words or address a service looks up ("" when ``lat`` / ``lon`` are known).
    ``saved``: a place of the parent's, whose address is never shown or said. ``approximate``: home known only
    as a town."""

    label: str
    query: str = ""
    lat: float | None = None
    lon: float | None = None
    saved: bool = False
    approximate: bool = False

    @property
    def has_coords(self) -> bool:
        return self.lat is not None and self.lon is not None

    @property
    def key(self) -> str:
        """For the answer cache and "the same place?" (never logged)."""
        return f"{self.lat:.4f},{self.lon:.4f}" if self.has_coords else " ".join(self.query.lower().split())

    def for_map(self) -> str:
        return f"{self.lat:.5f},{self.lon:.5f}" if self.has_coords else self.query


@dataclass(frozen=True)
class Route:
    provider: str  # google | tomtom
    seconds: int  # the drive right now, with traffic
    usual_seconds: int | None = None  # the same drive on a usual day (None: the service didn't say)
    meters: int | None = None
    via: str = ""  # the main road ("ON-403 E"), "" when the service gave none
    line: str = ""  # the route as Google's encoded polyline (an overview), "" when the service gave none


@dataclass(frozen=True)
class Trip:
    origin: Spot
    destination: Spot
    from_home: bool = False  # the start wasn't said: home


@dataclass(frozen=True)
class Answer:
    trip: Trip
    route: Route
    miles: bool = False

    # -- numbers ------------------------------------------------------------
    @property
    def minutes(self) -> int:
        return max(1, round(self.route.seconds / 60))

    @property
    def usual_minutes(self) -> int | None:
        usual = self.route.usual_seconds
        return max(1, round(usual / 60)) if usual else None

    @property
    def delay_minutes(self) -> int | None:
        """Minutes more than usual (negative: quicker than usual); None when the usual time isn't known."""
        usual = self.route.usual_seconds
        return None if not usual else round((self.route.seconds - usual) / 60)

    @property
    def level(self) -> str:
        """clear | quicker | a little slow | slow | heavy | unknown"""
        delay, usual = self.delay_minutes, self.usual_minutes
        if delay is None or usual is None:
            return "unknown"
        if delay <= -2:
            return "quicker"
        if delay < 2:
            return "clear"
        if delay >= 20 or (delay >= 10 and delay >= 0.5 * usual):
            return "heavy"
        return "slow" if delay >= 5 else "a little slow"

    @property
    def distance(self) -> str:
        return distance_text(self.route.meters, miles=self.miles)

    @property
    def source(self) -> str:
        return SOURCES.get(self.route.provider, self.route.provider)

    # -- words --------------------------------------------------------------
    def _journey(self) -> str:
        """ "The drive to work", "The drive home", "The drive from Hamilton to the airport" """
        o, d = self.trip.origin, self.trip.destination
        start = "" if self.trip.from_home and not o.approximate else f" from {o.label}"
        end = " home" if d.saved and d.label == "home" else f" to {d.label}"
        return f"The drive{start}{end}"

    def delay_words(self) -> str:
        """ "8 minutes more than usual", "about the same as usual", "" when the usual time isn't known."""
        delay = self.delay_minutes
        if delay is None:
            return ""
        if delay <= -2:
            return "a bit quicker than usual"
        if delay < 2:
            return "about the same as usual"
        return f"{say_minutes(round_delay(delay), about=False)} more than usual"

    def spoken(self) -> str:
        """One or two short sentences for the voice: the time now, the delay, the main road."""
        level, via = self.level, self.route.via
        first = f"{self._journey()} takes {say_minutes(self.minutes)} right now"
        if level != "unknown":
            first += f", {self.delay_words()}"
        first += "."
        if level == "heavy":
            return f"{first} Traffic is heavy{' along ' + via if via else ''}."
        return f"{first} The best way is along {via}." if via else first

    def summary(self) -> str:
        """One line for the parent (the dashboard, scripts/check_traffic.py): never an address."""
        parts = [f"{short_minutes(self.minutes)} now"]
        if self.usual_minutes is not None:
            parts.append(f"usually {short_minutes(self.usual_minutes)}")
        if self.distance:
            parts.append(self.distance)
        if self.route.via:
            parts.append(f"along {self.route.via}")
        return f"{self.source}: {', '.join(parts)}."

    def for_model(self) -> dict[str, Any]:
        """The tool's result: rounded numbers and plain words. A saved place is only ever its name."""
        o, d = self.trip.origin, self.trip.destination
        out: dict[str, Any] = {
            "from": o.label + (" (the home town; no home address is saved)" if o.approximate else ""),
            "to": d.label + (" (the home town; no home address is saved)" if d.approximate else ""),
            "drive_now": say_minutes(self.minutes), "minutes_now": self.minutes,
            "usual_minutes": self.usual_minutes, "compared_with_usual": self.delay_words() or None,
            "traffic": None if self.level == "unknown" else self.level,
            "main_road": self.route.via or None, "distance": self.distance or None, "source": self.source,
            "say": self.spoken(),
        }
        return {k: v for k, v in out.items() if v is not None}

    def card(self) -> dict[str, Any]:
        """The traffic card's spec (littlebot/screens/cards/traffic.py)."""
        o, d = self.trip.origin, self.trip.destination
        delay = self.delay_minutes
        if delay is None:
            note = ""
        elif delay <= -2:
            note = "Quicker than usual"
        elif delay < 2:
            note = "No delay"
        else:
            note = f"{short_minutes(round_delay(delay))} more than usual"
        return {"card": "traffic", "to": "Home" if d.saved and d.label == "home" else f"To {d.label}",
                "from": "" if self.trip.from_home and not o.approximate else f"From {o.label}",
                "minutes": self.minutes, "time": short_minutes(self.minutes), "delay": note, "level": self.level,
                "usual": f"Usually {short_minutes(self.usual_minutes)}" if self.usual_minutes else "",
                "via": self.route.via, "distance": self.distance, "source": self.source}


def decode_line(line: str) -> list[tuple[float, float]]:
    """Google's encoded polyline as (latitude, longitude) points; [] for one that can't be read."""
    out: list[tuple[float, float]] = []
    lat = lon = i = 0
    try:
        while i < len(line):
            for which in (0, 1):
                shift = value = 0
                while True:
                    b = ord(line[i]) - 63
                    i += 1
                    if not 0 <= b < 64:
                        return []
                    value |= (b & 0x1F) << shift
                    shift += 5
                    if b < 0x20:
                        break
                delta = ~(value >> 1) if value & 1 else value >> 1
                if which == 0:
                    lat += delta
                else:
                    lon += delta
            out.append((lat / 1e5, lon / 1e5))
    except IndexError:
        return []
    return out


# ---------------------------------------------------------------- words and numbers
def round_delay(minutes: int) -> int:
    """A delay as people say it: to the minute up to 20, then to the nearest 5."""
    return minutes if minutes < 20 else int(round(minutes / 5) * 5)


def say_minutes(minutes: int, *, about: bool = True) -> str:
    """ "about 32 minutes", "about 1 hour and 20 minutes" (from an hour on, to the nearest 5 minutes)."""
    minutes = max(1, int(minutes))
    if minutes < 60:
        text = "a minute" if minutes == 1 and about else f"{minutes} minute{'' if minutes == 1 else 's'}"
    else:
        hours, rest = divmod(int(round(minutes / 5) * 5), 60)
        text = f"{hours} hour{'' if hours == 1 else 's'}"
        if rest:
            text += f" and {rest} minutes"
    return f"about {text}" if about else text


def short_minutes(minutes: int | None) -> str:
    """ "32 min", "1 h 20 min": for the card and the parent's one line."""
    if minutes is None:
        return ""
    minutes = max(1, int(minutes))
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(int(round(minutes / 5) * 5), 60)
    return f"{hours} h {rest} min" if rest else f"{hours} h"


def distance_text(meters: int | None, *, miles: bool) -> str:
    """ "21 km", "4.5 km", "13 miles", "" when the distance isn't known."""
    if not meters or meters <= 0:
        return ""
    value = meters / 1609.344 if miles else meters / 1000.0
    number = f"{value:.1f}".rstrip("0").rstrip(".") if value < 10 else f"{value:.0f}"
    if miles:
        return f"{number} mile{'' if number == '1' else 's'}"
    return f"{number} km"


def clean_words(text: Any, limit: int = MAX_QUERY) -> str:
    """A spoken place as it is sent: one line, no control characters, at most ``limit`` characters."""
    return " ".join(_CONTROL.sub(" ", str(text or "")).split())[:limit].strip()


def place_name(text: Any) -> str:
    """A saved place's name as it is compared: lower case, no "my" / "the" in front ("My Work" -> "work")."""
    name = " ".join(re.sub(r"[^a-z0-9' ]+", " ", str(text or "").lower().replace("’", "'")).split())
    changed = True
    while changed:
        changed = False
        for lead in _LEADING:
            if name.startswith(lead) and len(name) > len(lead):
                name, changed = name[len(lead):], True
    return name


def clean_places(raw: Any) -> dict[str, str]:
    """The parent's saved places, checked: {name: address}. Raises ValueError with words for the parent."""
    if isinstance(raw, dict):
        items = list(raw.items())
    elif isinstance(raw, (list, tuple)):
        items = [(p.get("name"), p.get("address")) if isinstance(p, dict) else (None, None) for p in raw]
    else:
        raise ValueError("The saved places must be a list of names and addresses.")
    out: dict[str, str] = {}
    for name, address in items:
        name, address = place_name(name)[:MAX_NAME].strip(), clean_words(address, MAX_ADDRESS + 1)
        if not name and not address:
            continue
        if not name or not _NAME_OK.match(name):
            raise ValueError("Each place needs a short name made of letters and numbers (home, work, daycare).")
        if len(address) < 3:
            raise ValueError(f"Type an address for “{name}” (a street address with the town works best).")
        if len(address) > MAX_ADDRESS:
            raise ValueError(f"The address for “{name}” is too long ({MAX_ADDRESS} characters at most).")
        if name in out:
            raise ValueError(f"“{name}” is on the list twice.")
        out[name] = address
    if len(out) > MAX_PLACES:
        raise ValueError(f"At most {MAX_PLACES} places can be saved.")
    return out


def _seconds(value: Any) -> int | None:
    """Google's durations are strings in seconds ("1924s", "3.5s")."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)s\s*", str(value)) if isinstance(value, str) else None
    if m is None:
        return _whole(value)
    return int(round(float(m.group(1))))


def _whole(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return int(round(value))


def _road(text: Any) -> str:
    return clean_words(text, 60)


# ---------------------------------------------------------------- the services
class Provider:
    """One traffic service. ``route`` answers for two spots or raises TrafficError; it never logs or keeps what
    it was asked."""

    name = ""

    def __init__(self, svc: "TrafficService") -> None:
        self.svc = svc

    async def route(self, key: str, trip: Trip, near: Place | None) -> Route:
        raise NotImplementedError


class GoogleRoutes(Provider):
    name = "google"

    @staticmethod
    def _waypoint(spot: Spot) -> dict[str, Any]:
        if spot.has_coords:
            return {"location": {"latLng": {"latitude": spot.lat, "longitude": spot.lon}}}
        return {"address": spot.query}

    async def _nearby(self, key: str, spot: Spot, centre: tuple[float, float] | None, region: str) -> Spot:
        """``spot`` with the coordinates of the nearest place of that name to ``centre``, when it was said by name
        and Google's place search finds one; else ``spot`` as it is (the route search then looks its words up)."""
        svc = self.svc
        if spot.saved or spot.has_coords or not spot.query or centre is None or svc.places_off():
            return spot
        found_key = f"google|{spot.key}|{centre[0]:.2f},{centre[1]:.2f}"
        hit = svc.found(found_key)
        if hit is not None:
            return replace(spot, query="", lat=hit[0], lon=hit[1])
        body: dict[str, Any] = {"textQuery": spot.query, "pageSize": 1, "languageCode": "en", "locationBias": {
            "circle": {"center": {"latitude": round(centre[0], 3), "longitude": round(centre[1], 3)},
                       "radius": PLACES_RADIUS_M}}}
        if region:
            body["regionCode"] = region
        t0 = svc._now()
        try:
            status, data = await svc.request(
                "POST", PLACES_URL, json=body,
                headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": PLACES_FIELDS, "Content-Type": "application/json"})
        except TrafficError as e:
            svc.log_place_search(e.kind, svc._now() - t0)
            return spot
        places = data.get("places") if isinstance(data.get("places"), list) else []
        where = places[0].get("location") if places and isinstance(places[0], dict) else None
        lat, lon = (where.get("latitude"), where.get("longitude")) if isinstance(where, dict) else (None, None)
        ok = status < 400 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lon))
        if status in (401, 403):
            svc.places_refused()
        svc.log_place_search("ok" if ok else "refused" if status in (401, 403) else "none" if status < 400
                             else "failed", svc._now() - t0)
        if not ok:
            return spot
        svc.keep_found(found_key, (float(lat), float(lon)))
        return replace(spot, query="", lat=float(lat), lon=float(lon))

    async def route(self, key: str, trip: Trip, near: Place | None) -> Route:
        region = (near.country_code if near is not None else "").lower()
        home = (near.latitude, near.longitude) if near is not None else None
        o = trip.origin
        start = await self._nearby(key, o, home, region)
        # the destination is looked for near where the drive starts (home, or the place they said), else near home
        centre = (start.lat, start.lon) if start.has_coords else home
        end = await self._nearby(key, trip.destination, centre, region)  # type: ignore[arg-type]
        if start.has_coords and end.has_coords and start.key == end.key:
            raise TrafficError("same_place", provider=self.name)
        body: dict[str, Any] = {
            "origin": self._waypoint(start), "destination": self._waypoint(end),
            "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE", "languageCode": "en",
            "polylineQuality": "OVERVIEW",
        }
        if region:  # which country a bare name is in ("Toledo"); Google writes the UK as "uk"
            body["regionCode"] = "uk" if region == "gb" else region
        status, data = await self.svc.request(
            "POST", GOOGLE_URL, json=body,
            headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": GOOGLE_FIELDS, "Content-Type": "application/json"})
        if status >= 400:
            raise self._error(status, data)
        routes = data.get("routes") if isinstance(data.get("routes"), list) else []
        first = routes[0] if routes and isinstance(routes[0], dict) else None
        seconds = _seconds(first.get("duration")) if first else None
        if first is None or not seconds:
            which = self._not_found(data.get("geocodingResults"))
            if which:
                raise TrafficError("not_found", which, provider=self.name)
            raise TrafficError("no_route" if first is None else "bad_response", provider=self.name)
        line = first.get("polyline") if isinstance(first.get("polyline"), dict) else {}
        encoded = line.get("encodedPolyline")
        return Route(self.name, seconds, _seconds(first.get("staticDuration")), _whole(first.get("distanceMeters")),
                     _road(first.get("description")), encoded if isinstance(encoded, str) else "")

    @staticmethod
    def _not_found(results: Any) -> str | None:
        """Which end Google's own place search didn't find (its ``geocoderStatus`` has a code then)."""
        if not isinstance(results, dict):
            return None
        for end, words in (("origin", "the starting place"), ("destination", "the destination")):
            found = results.get(end)
            status = found.get("geocoderStatus") if isinstance(found, dict) else None
            if isinstance(status, dict) and status.get("code") not in (None, 0, "OK"):
                return words
        return None

    def _error(self, status: int, data: dict[str, Any]) -> TrafficError:
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        reasons = [d.get("reason") for d in err.get("details") or [] if isinstance(d, dict)]
        reason = next((r for r in reasons if isinstance(r, str) and _GOOGLE_REASON.match(r)), "")
        state = err.get("status") if isinstance(err.get("status"), str) and _GOOGLE_REASON.match(err["status"]) else ""
        self.svc.note(reason or state)  # a fixed word of Google's (SERVICE_DISABLED ...), never its message
        if status in (401, 403) or reason == "API_KEY_INVALID" or "API key not valid" in str(err.get("message")):
            return TrafficError("auth", provider=self.name)
        if status == 429:
            return TrafficError("limited", provider=self.name)
        if status == 404:
            return TrafficError("not_found", provider=self.name)
        if status == 400:
            return TrafficError("bad_request", provider=self.name)
        return TrafficError("bad_response", provider=self.name)


class TomTom(Provider):
    name = "tomtom"

    async def route(self, key: str, trip: Trip, near: Place | None) -> Route:
        start, end = await asyncio.gather(self._find(key, trip.origin, near, "the starting place"),
                                          self._find(key, trip.destination, near, "the destination"))
        points = f"{start[0]:.5f},{start[1]:.5f}:{end[0]:.5f},{end[1]:.5f}"
        status, data = await self.svc.request("GET", TOMTOM_ROUTE_URL.format(points=points), params={
            "key": key, "traffic": "true", "travelMode": "car", "routeType": "fastest",
            "computeTravelTimeFor": "all", "routeRepresentation": "summaryOnly",
            "sectionType": "importantRoadStretch", "language": "en-GB"})
        if status >= 400:
            code = self._code(data)
            self.svc.note(code)
            if code in ("NO_ROUTE_FOUND", "MAP_MATCHING_FAILURE"):
                raise TrafficError("no_route", provider=self.name)
            raise self._error(status)
        routes = data.get("routes") if isinstance(data.get("routes"), list) else []
        first = routes[0] if routes and isinstance(routes[0], dict) else None
        if first is None:
            raise TrafficError("no_route", provider=self.name)
        summary = first.get("summary") if isinstance(first.get("summary"), dict) else {}
        seconds = _whole(summary.get("travelTimeInSeconds"))
        if not seconds:
            raise TrafficError("bad_response", provider=self.name)
        usual = _whole(summary.get("historicTrafficTravelTimeInSeconds"))
        if not usual:  # not asked for or not given: the time now less the delay traffic adds
            delay = _whole(summary.get("trafficDelayInSeconds"))
            usual = max(1, seconds - delay) if delay is not None else None
        return Route(self.name, seconds, usual, _whole(summary.get("lengthInMeters")),
                     self._main_road(first.get("sections")))

    async def _find(self, key: str, spot: Spot, near: Place | None, which: str) -> tuple[float, float]:
        if spot.has_coords:
            return float(spot.lat), float(spot.lon)  # type: ignore[arg-type]
        coords = parse_coordinates(spot.query)
        if coords is not None:
            return coords.latitude, coords.longitude
        kept = self.svc.found(spot.key)
        if kept is not None:
            return kept
        params: dict[str, Any] = {"key": key, "limit": 1, "language": "en-GB"}
        if near is not None:  # places near home first ("the airport"); it only leans that way, nothing is ruled out
            params.update({"lat": f"{near.latitude:.3f}", "lon": f"{near.longitude:.3f}"})
        url = TOMTOM_SEARCH_URL.format(query=quote(spot.query, safe=""))
        status, data = await self.svc.request("GET", url, params=params)
        if status >= 400:
            raise self._error(status)
        results = data.get("results") if isinstance(data.get("results"), list) else []
        position = results[0].get("position") if results and isinstance(results[0], dict) else None
        lat = position.get("lat") if isinstance(position, dict) else None
        lon = position.get("lon") if isinstance(position, dict) else None
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            raise TrafficError("not_found", which, provider=self.name)
        self.svc.keep_found(spot.key, (float(lat), float(lon)))
        return float(lat), float(lon)

    @staticmethod
    def _code(data: dict[str, Any]) -> str:
        err = data.get("detailedError") if isinstance(data.get("detailedError"), dict) else {}
        code = err.get("code")
        return code if isinstance(code, str) and _GOOGLE_REASON.match(code) else ""

    def _error(self, status: int) -> TrafficError:
        if status in (401, 403):  # (403 is also TomTom's answer when the free requests are used up)
            return TrafficError("auth", provider=self.name)
        if status == 429:
            return TrafficError("limited", provider=self.name)
        if status == 400:
            return TrafficError("bad_request", provider=self.name)
        return TrafficError("bad_response", provider=self.name)

    @staticmethod
    def _main_road(sections: Any) -> str:
        """The most important stretch of road on the way: its number ("QEW", "M62": what the signs say), else its
        name."""
        best: tuple[int, str] | None = None
        for s in sections if isinstance(sections, list) else []:
            if not isinstance(s, dict) or s.get("sectionType") != "IMPORTANT_ROAD_STRETCH":
                continue
            street = s.get("streetName") if isinstance(s.get("streetName"), dict) else {}
            numbers = s.get("roadNumbers") if isinstance(s.get("roadNumbers"), list) else []
            number = numbers[0].get("text") if numbers and isinstance(numbers[0], dict) else ""
            name = _road(number or street.get("text"))
            index = s.get("importantRoadStretchIndex")
            index = index if isinstance(index, int) and not isinstance(index, bool) else 99
            if name and (best is None or index < best[0]):
                best = (index, name)
        return best[1] if best else ""


PROVIDERS: dict[str, type[Provider]] = {"google": GoogleRoutes, "tomtom": TomTom}


# ---------------------------------------------------------------- the service
class TrafficService:
    """``get_traffic(ctx)``: one per robot, shared by the skill, the dashboard and scripts/check_traffic.py."""

    def __init__(self, ctx: Any, *, transport: httpx.AsyncBaseTransport | None = None,
                 now: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time) -> None:
        self.ctx = ctx
        self._transport = transport
        self._now = now
        self._wall = wall
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None
        self._providers = {name: cls(self) for name, cls in PROVIDERS.items()}
        self._answers: dict[tuple[str, str], tuple[float, Route]] = {}
        self._found: dict[str, tuple[float, tuple[float, float]]] = {}
        self._note = ""
        self.last: dict[str, Any] | None = None  # {provider, result, ms, at}: for the dashboard, no places
        self._maps: dict[str, bytes | None] = {}  # token -> the route's picture (start_map), newest last
        self._map_n = 0
        self._map_tasks: set[asyncio.Task[None]] = set()
        self.map_state: str | None = None  # how the last picture went: ok | refused | limited | failed | ...

    @property
    def cfg(self) -> Any:
        return self.ctx.config.traffic

    # ------------------------------------------------------------ gates
    def blocked_reason(self) -> str | None:
        if not self.cfg.enabled:
            return "switched_off"
        if self.ctx.config.is_offline:
            return "offline"
        if not self.ctx.privacy.cloud_enabled:
            return "cloud_off"
        return None

    def _key(self, name: str) -> str:
        try:
            return str(self.ctx.config.secret(KEY_ATTRS[name]) or "").strip()
        except Exception:  # noqa: BLE001 - can't tell: no key
            return ""

    def ready(self) -> list[str]:
        """The services that have a key, in the order they are asked."""
        return [name for name in self.cfg.providers if name in self._providers and self._key(name)]

    # ------------------------------------------------------------ saved places
    def places(self) -> dict[str, str]:
        """{name: address} as the parent saved them (never give the addresses to a model or a log)."""
        raw = self.ctx.settings.get(PLACES_SETTING, None)
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items() if str(k).strip() and str(v).strip()}

    def place_names(self) -> list[str]:
        return list(self.places())

    def set_places(self, raw: Any, *, source: str = "dashboard") -> dict[str, str]:
        """Keep the parent's list (``clean_places`` raises ValueError with words for them)."""
        places = clean_places(raw)
        self.ctx.settings.set(PLACES_SETTING, places, source=source)
        self._answers.clear()
        log.info("traffic: saved places changed (%d saved)", len(places))
        return places

    def _saved(self, text: str) -> Spot | None:
        places = self.places()
        name = place_name(text)
        if name not in places:
            name = ALIASES.get(name, "")
        if name not in places:
            return None
        return self._spot_for(name, places[name])

    @staticmethod
    def _spot_for(name: str, address: str) -> Spot:
        coords = parse_coordinates(address)
        if coords is not None:
            return Spot(name, lat=coords.latitude, lon=coords.longitude, saved=True)
        return Spot(name, query=address, saved=True)

    # ------------------------------------------------------------ home, and where things are near
    async def town(self) -> Place | None:
        """The weather's home (a town): where a bare name is looked for first, which country it is in, the units,
        and the start of a drive when no home address is saved. Never raises; None when it isn't known."""
        try:
            place, _source = await asyncio.wait_for(get_weather(self.ctx).home(), TOWN_WAIT_S)
        except Exception:  # noqa: BLE001 - WeatherError, a timeout: home just isn't known
            return None
        return place

    def miles(self, town: Place | None) -> bool:
        """Distances in miles where the weather's wind is in mph (the US, the UK ...), else kilometres."""
        choice = str(self.ctx.settings.get("info.units", self.ctx.config.info.units) or "auto")
        code = town.country_code if town is not None else None
        return wind_units(temperature_units(choice, code), code) == "mph"

    def _home(self, town: Place | None) -> Spot | None:
        saved = self._saved("home")
        if saved is not None:
            return saved
        if town is None:
            return None
        return Spot(town.name, lat=town.latitude, lon=town.longitude, saved=True, approximate=True)

    def _spot(self, text: str, town: Place | None, which: str) -> Spot:
        if _SCRUBBED.search(text):
            raise TrafficError("private_address")
        saved = self._saved(text)
        if saved is not None:
            return saved
        if place_name(text) in ("home", *[a for a, n in ALIASES.items() if n == "home"]):
            home = self._home(town)
            if home is None:
                raise TrafficError("no_origin")
            return home
        coords = parse_coordinates(text)
        if coords is not None:
            return Spot(coords.name, lat=coords.latitude, lon=coords.longitude)
        if len(text) < 2:
            raise TrafficError("not_found", which)
        return Spot(text, query=text)

    # ------------------------------------------------------------ for the tools
    async def trip(self, origin: Any, destination: Any) -> tuple[Trip, Place | None]:
        """The two ends of the drive asked about (``origin`` empty: home), and the home town. Raises TrafficError;
        nothing is sent to a traffic service yet."""
        reason = self.blocked_reason()
        if reason:
            raise TrafficError(reason)
        origin, destination = clean_words(origin), clean_words(destination)
        if not destination:
            raise TrafficError("bad_place")
        town = await self.town()
        end = self._spot(destination, town, "the destination")
        if origin:
            start, from_home = self._spot(origin, town, "the starting place"), False
        else:
            home = self._home(town)
            if home is None:
                raise TrafficError("no_origin")
            start, from_home = home, True
        if start.key == end.key:
            raise TrafficError("same_place")
        return Trip(start, end, from_home), town

    async def answer(self, trip: Trip, town: Place | None = None) -> Answer:
        """The traffic for ``trip`` from the first service that has a key and answers. Raises TrafficError; never
        takes longer than ``traffic.timeout_seconds``."""
        reason = self.blocked_reason()
        if reason:
            raise TrafficError(reason)
        try:
            route = await asyncio.wait_for(self._route(trip, town), float(self.cfg.timeout_seconds))
        except asyncio.TimeoutError:
            self._log(self.ready()[0] if self.ready() else "none", "timeout", float(self.cfg.timeout_seconds))
            raise TrafficError("timeout") from None
        return Answer(trip, route, miles=self.miles(town))

    async def travel(self, origin: Any, destination: Any) -> Answer:
        """``trip`` then ``answer``: what the dashboard's "Check the traffic now" and the script use."""
        trip, town = await self.trip(origin, destination)
        return await self.answer(trip, town)

    async def _route(self, trip: Trip, town: Place | None) -> Route:
        ready = self.ready()
        if not ready:
            raise TrafficError("no_key")
        cache_key = (trip.origin.key, trip.destination.key)
        hit = self._answers.get(cache_key)
        if hit is not None and self._now() - hit[0] < float(self.cfg.cache_minutes) * 60:
            return hit[1]
        error: TrafficError | None = None
        for name in ready:
            t0 = self._now()
            self._note = ""
            try:
                route = await self._providers[name].route(self._key(name), trip, town)
            except TrafficError as e:
                e.provider = name
                self._log(name, e.kind, self._now() - t0)
                error = e
                if e.kind in NEXT_PROVIDER:
                    continue
                raise
            self._log(name, "ok", self._now() - t0)
            self._answers[cache_key] = (self._now(), route)
            while len(self._answers) > 32:
                self._answers.pop(next(iter(self._answers)))
            return route
        assert error is not None
        raise error

    def map_url(self, trip: Trip) -> str:
        """Google Maps' directions for the trip (its website: no key, no cost), for the browser view."""
        return MAPS_DIRECTIONS_URL + "?" + urlencode({"api": "1", "origin": trip.origin.for_map(),
                                                      "destination": trip.destination.for_map(),
                                                      "travelmode": "driving"})

    # ------------------------------------------------------------ for the providers
    def note(self, word: str) -> None:
        """A fixed word of the service's about its last answer (SERVICE_DISABLED, NO_ROUTE_FOUND) for the log."""
        self._note = word if isinstance(word, str) and _GOOGLE_REASON.match(word) else ""

    def places_off(self) -> bool:
        """Google refused the place search a moment ago (not switched on for the key): not asked again yet."""
        return self._now() < getattr(self, "_places_off_until", 0.0)

    def places_refused(self) -> None:
        self._places_off_until = self._now() + PLACES_OFF_S

    def log_place_search(self, result: str, seconds: float) -> None:
        """The place search's own line (never the words looked for)."""
        log.info("traffic: place search result=%s ms=%d%s", result, int(max(0.0, seconds) * 1000),
                 " (switch on 'Places API (New)' for the Google Maps key to find places near home: "
                 "docs/TRAFFIC.md)" if result == "refused" else "")

    def found(self, key: str) -> tuple[float, float] | None:
        hit = self._found.get(key)
        return hit[1] if hit is not None and self._now() - hit[0] < FOUND_TTL_S else None

    def keep_found(self, key: str, coords: tuple[float, float]) -> None:
        self._found[key] = (self._now(), coords)
        while len(self._found) > 50:
            self._found.pop(next(iter(self._found)))

    def _http(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._client_loop is not loop:
            from littlebot import __version__  # noqa: PLC0415

            each = max(1.0, float(self.cfg.timeout_seconds) * REQUEST_SHARE)
            self._client = httpx.AsyncClient(
                transport=self._transport, follow_redirects=False,
                headers={"User-Agent": f"LittleBot/{__version__}", "Accept": "application/json"},
                timeout=httpx.Timeout(each, connect=min(2.5, each)))
            self._client_loop = loop
        return self._client

    async def request(self, method: str, url: str, **kw: Any) -> tuple[int, dict[str, Any]]:
        """(HTTP status, the JSON answer or {}). Raises TrafficError for no answer; an error says only its kind
        (httpx's own messages hold the address asked, so none of them is kept or logged)."""
        try:
            resp = await self._http().request(method, url, **kw)
        except httpx.TimeoutException:
            raise TrafficError("timeout") from None
        except httpx.HTTPError:
            raise TrafficError("network") from None
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            if resp.status_code < 400:
                raise TrafficError("bad_response")
            data = {}
        return resp.status_code, data

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _log(self, provider: str, result: str, seconds: float) -> None:
        ms = int(max(0.0, seconds) * 1000)
        self.last = {"provider": provider, "result": result, "ms": ms, "at": self._wall()}
        note = f" detail={self._note}" if self._note and result != "ok" else ""
        log.info("traffic: provider=%s result=%s ms=%d%s", provider, result, ms, note)

    # ------------------------------------------------------------ the route on a map (the traffic card)
    def start_map(self, answer: Answer, size: tuple[int, int] = MAP_SIZE) -> str | None:
        """Ask Google for a picture of ``answer``'s route, in the background. A token for ``map_picture`` (it is
        all the card's spec holds: no address, no key), or None when there can be no picture (no Google key, no
        route line, no event loop)."""
        key, line = self._key("google"), answer.route.line
        points = decode_line(line) if line and len(line) <= MAP_LINE_MAX else []
        if not key or len(points) < 2 or self.blocked_reason():
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        self._map_n += 1
        token = f"map{self._map_n}"
        self._maps[token] = None
        while len(self._maps) > MAP_KEEP:
            self._maps.pop(next(iter(self._maps)))
        task = loop.create_task(self._fetch_map(token, key, line, points, answer.level, size))
        self._map_tasks.add(task)
        task.add_done_callback(self._map_tasks.discard)
        return token

    def map_picture(self, token: Any) -> bytes | None:
        """The picture for ``token`` (PNG), or None: not there yet, refused, or forgotten."""
        return self._maps.get(str(token or ""))

    async def _fetch_map(self, token: str, key: str, line: str, points: list[tuple[float, float]], level: str,
                         size: tuple[int, int]) -> None:
        a, b = points[0], points[-1]
        params = [("size", f"{int(size[0])}x{int(size[1])}"), ("scale", "1"), ("maptype", "roadmap"),
                  ("path", f"color:{MAP_LINE_COLORS.get(level, MAP_LINE_COLORS['unknown'])}|weight:6|enc:{line}"),
                  ("markers", f"size:mid|color:0x1a73e8|{a[0]:.5f},{a[1]:.5f}"),
                  ("markers", f"color:0xd9363e|{b[0]:.5f},{b[1]:.5f}"), ("key", key)]
        t0 = self._now()
        try:  # (httpx's own messages hold the address asked, with the key: none of them is kept or logged)
            resp = await self._http().get(STATIC_MAP_URL, params=params, headers={"Accept": "image/png"})
        except httpx.TimeoutException:
            result = "timeout"
        except httpx.HTTPError:
            result = "network"
        else:
            kind = resp.headers.get("content-type", "")
            if resp.status_code == 200 and kind.startswith("image/") and token in self._maps:
                self._maps[token] = resp.content
                result = "ok"
            else:  # 403: "Maps Static API" isn't switched on for the key (or the key is restricted to other APIs)
                result = "refused" if resp.status_code in (401, 403) else "limited" if resp.status_code == 429 \
                    else "failed"
        self.map_state = result
        log.info("traffic: map picture result=%s ms=%d%s", result, int((self._now() - t0) * 1000),
                 " (switch on 'Maps Static API' for the Google Maps key: docs/TRAFFIC.md)" if result == "refused"
                 else "")

    def log_map(self, result: str) -> None:
        """The skill's map fallback, in the same shape: provider=map result=ok|<the browser's error code>."""
        self.last = {"provider": "map", "result": result, "ms": 0, "at": self._wall()}
        log.info("traffic: provider=map result=%s", result)

    # ------------------------------------------------------------ for the dashboard
    def map_possible(self) -> bool:
        """The no-key fallback can work: it is allowed and the robot has a browser view that is switched on."""
        browser = getattr(self.ctx, "browser", None)
        try:
            return bool(self.cfg.map_fallback and browser is not None and browser.offered())
        except Exception:  # noqa: BLE001
            return False

    def status(self) -> dict[str, Any]:
        """What the dashboard shows: which service answers, whether each key is set (never a key), the saved
        places (the parent's own page), nothing fetched."""
        reason = self.blocked_reason()
        ready = self.ready()
        last = dict(self.last) if self.last else None
        if last is not None:
            last["seconds_ago"] = round(max(0.0, self._wall() - float(last.pop("at"))))
        return {
            "enabled": bool(self.cfg.enabled),
            "blocked": reason, "blocked_detail": ERRORS[reason] if reason else None,
            "providers": [{"name": name, "label": SOURCES[name], "key_set": bool(self._key(name)),
                           "asked": ready.index(name) + 1 if name in ready else None}
                          for name in self.cfg.providers if name in self._providers],
            "answers_with": ready[0] if ready else ("map" if self.map_possible() else "none"),
            "map_fallback": self.map_possible(),
            "map_picture": self.map_state,  # the route's picture on the card: ok | refused | ... (None: not asked)
            "places": [{"name": k, "address": v} for k, v in self.places().items()],
            "home_saved": "home" in self.places(),
            "max_places": MAX_PLACES,
            "last": last,
        }


_KEY = "traffic"


def get_traffic(ctx: Any) -> TrafficService:
    """The one TrafficService shared by the skill and the dashboard (``ctx.extras["traffic"]``)."""
    svc = ctx.extras.get(_KEY)
    if svc is None:
        svc = ctx.extras[_KEY] = TrafficService(ctx)
    return svc


__all__ = ["ERRORS", "MAP_INSTEAD", "MAP_SIZE", "Answer", "Route", "Spot", "TrafficError", "TrafficService", "Trip",
           "clean_places", "distance_text", "get_traffic", "place_name", "say_minutes", "short_minutes"]
