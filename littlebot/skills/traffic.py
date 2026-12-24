"""Traffic: "what's the traffic like from home to the airport?", "how long to get to work?".

One tool, ``get_traffic(destination, origin)``: the drive's time right now with traffic, how that compares with a
usual day, the main road and the distance, from the traffic service that has a key (littlebot/info/traffic.py:
Google Maps' Routes API, else TomTom; docs/TRAFFIC.md). The start is home when none is said. Either end can be a
place the parent saved on the dashboard ("work", "daycare"), a place's name or a town.

What is said: the tool's result has a ready line (``say``: "The drive to work takes about 32 minutes right now, 8
minutes more than usual. The best way is along the QEW.") and the numbers behind it. What is shown: a traffic card
(littlebot/screens/cards/traffic.py), put up by this skill.

No key (or the key refused): Google Maps' directions for the two places open in the browser view on LittleBot's
screen (littlebot/browser, a grown-up only, like any browser request), and the result tells the voice to say that
the map is on its screen and never to guess a time. No browser either: a short error saying what a grown-up can set
up.

Privacy: the brain knows saved places by name only (``context_note``); their addresses go from the robot to the one
traffic service asked, never into a result, a card's title or a log. A street address said out loud doesn't reach
this tool (LittleBot's privacy scrub replaces it before the brain hears it): the result then asks for a saved place
or a place's name. Nothing is sent in offline mode or while cloud communication is off in Privacy.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

from littlebot.info.traffic import MAP_INSTEAD, TrafficError, TrafficService, Trip, get_traffic
from littlebot.skills.base import STR, Skill, ToolSpec, as_json, err, ok, tool

log = logging.getLogger("littlebot.skills.traffic")

HEARING_MAX = 8  # saved place names offered to speech-to-text
COMMON = frozenset({"home", "work"})  # names speech-to-text needs no help with
NO_GUESS = "Say so briefly; never guess a driving time."


class Traffic(Skill):
    name = "traffic"

    def __init__(self, ctx: Any, *, now: Callable[[], float] = time.time,
                 service: TrafficService | None = None) -> None:
        super().__init__(ctx, now=now)
        self._service = service

    @property
    def svc(self) -> TrafficService:
        return self._service if self._service is not None else get_traffic(self.ctx)

    def available(self) -> bool:
        cfg = getattr(self.ctx.config, "traffic", None)
        return bool(cfg is not None and cfg.enabled) and not self.ctx.config.is_offline

    def tools(self) -> list[ToolSpec]:
        return [
            tool("get_traffic",
                 "The live traffic and driving time between two places, from a traffic service: how long the drive "
                 "takes right now, how that compares with a usual day, the main road and the distance. Call it for "
                 "any question about traffic, a commute or how long a drive takes now (\"what's the traffic like "
                 "from here to the airport?\", \"how long to get to work?\", \"is the highway busy on the way to "
                 "daycare?\"), instead of guessing or searching the web. It also shows a traffic card on the "
                 "screen.",
                 {"destination": {**STR, "description": "where the drive goes: a saved place by its name (home, "
                                                        "work, another saved name), a place's name with its town "
                                                        "if you know it ('Hamilton airport'), or a town"},
                  "origin": {**STR, "description": "where the drive starts, given the same way; leave it out when "
                                                   "they didn't say (the drive then starts at home)"}},
                 ("destination",)),
        ]

    def prompt_note(self) -> str:
        return ("Traffic: for the traffic, a commute or how long a drive takes right now, call get_traffic with the "
                "destination, and the origin only when they name one (without it the drive starts at home). Use a "
                "saved place by its name. Then say its 'say' line, or the same facts in your own one or two short "
                "sentences: the time now, how it compares with usual, the main road (road names the way people "
                "say them: 'Highway 403 east'). The traffic card goes up by itself, so don't make another card. "
                "When it says the map is on the screen, say just that. Never guess a driving time.")

    def context_note(self) -> str:
        names = self._names()
        return f"Saved places for traffic: {', '.join(names)}." if names else ""

    def hearing_words(self) -> list[str]:
        """The saved places' names (never their addresses) that speech-to-text may not expect ("Bright Start")."""
        return [n for n in self._names() if n not in COMMON][:HEARING_MAX]

    def _names(self) -> list[str]:
        try:
            return self.svc.place_names()
        except Exception:  # noqa: BLE001 - no names this time
            return []

    def status(self) -> dict[str, Any]:
        svc = self.svc
        return {**super().status(), "blocked": svc.blocked_reason(), "answers_with": svc.status()["answers_with"],
                "saved_places": len(svc.places())}

    async def stop(self) -> None:
        if self._service is not None or "traffic" in self.ctx.extras:
            await self.svc.aclose()

    async def run(self, name: str, args: dict[str, Any]) -> str:
        if name != "get_traffic":
            return await super().run(name, args)
        svc = self.svc
        destination = args.get("destination") or args.get("to")
        origin = args.get("origin") or args.get("from")
        try:
            trip, town = await svc.trip(origin, destination)
        except TrafficError as e:
            log.info("traffic: not asked (%s)", e.kind)
            return err(f"{e}. {NO_GUESS}")
        try:
            answer = await svc.answer(trip, town)
        except TrafficError as e:
            shown = await self._map(trip) if e.kind in MAP_INSTEAD else None
            if shown is not None:
                why = ("LittleBot has no traffic service key yet" if e.kind == "no_key"
                       else "the traffic service refused LittleBot's key")
                return ok(f"the map is on LittleBot's screen: Google Maps shows the drive{_between(trip)} with the "
                          f"traffic on the way. LittleBot couldn't read the times out itself ({why}; a grown-up can "
                          "set one up on the dashboard: More, Keys). Say in one short sentence that the map is on "
                          "your screen; never guess a driving time.")
            return err(f"{e}. {NO_GUESS}")
        out = answer.for_model()
        spec = answer.card()
        picture = svc.start_map(answer)  # the route on a map, asked for in the background (Google only)
        if picture is not None:
            spec["map"] = picture
        if await self.show(spec):
            out["on_screen"] = "the traffic card is up (the time now, the delay, the road): don't call show_on_screen"
        return as_json(out)

    async def _map(self, trip: Trip) -> str | None:
        """Google Maps' directions for ``trip`` in the browser view; what it shows, or None when it couldn't."""
        svc = self.svc
        if not svc.map_possible():
            return None
        try:
            result = await self.ctx.browser.open(url=svc.map_url(trip), source="tool")
        except Exception:  # noqa: BLE001 - the browser is a nice-to-have here
            log.warning("traffic: opening the map failed", exc_info=False)
            svc.log_map("failed")
            return None
        opened = bool(isinstance(result, dict) and result.get("ok"))
        svc.log_map("ok" if opened else str((result or {}).get("error") or "failed")[:20])
        return "Google Maps" if opened else None


def _between(trip: Trip) -> str:
    """ " to work", " from Hamilton to the airport": labels only (a saved place is its name)."""
    o, d = trip.origin, trip.destination
    start = "" if trip.from_home and not o.approximate else f" from {o.label}"
    return f"{start} {'home' if d.saved and d.label == 'home' else 'to ' + d.label}"


__all__ = ["Traffic"]
