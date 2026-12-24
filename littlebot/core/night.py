"""Night time: quieter and darker between two times of the day.

A parent switches it on and says from when until when (dashboard: Settings, or by voice: "be quiet from eight until
seven"). When it begins, LittleBot's volume, the videos' volume and the screen's brightness go down to their night
values (never up); in the morning, or when night time is switched off, they go back to what they were. Somebody can
still turn LittleBot up at night: that holds until morning.

What they were before the night is kept in the settings (``night.day``), so a restart or a power cut in the middle of
it loses nothing. The times are this robot's own clock.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from datetime import datetime, time
from typing import Any, Callable

from littlebot.core.events import Event, Subscription, Topics
from littlebot.core.runtime import cancel_and_wait
from littlebot.core.service import Service, ServiceStatus

log = logging.getLogger(__name__)

SOURCE = "night"
EVERY_S = 15.0
# What is turned down, and the setting that says how far.
TURNED_DOWN = {"audio.volume": "night.volume", "media.volume": "night.volume", "display.brightness": "night.brightness"}
LEAST = {"night.volume": 0.05, "night.brightness": 0.15}  # still to be heard and seen
_TIME = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def clock_time(value: Any) -> str:
    """"7:30" -> "07:30"; ValueError for what isn't a time of the day."""
    m = _TIME.match(str(value or ""))
    if m is None or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError("expected a time like 19:30")
    return f"{int(m[1]):02d}:{m[2]}"


def between(now: time, start: str, end: str) -> bool:
    """Whether ``now`` is in the time from ``start`` until ``end``, which may go past midnight."""
    a, b, t = clock_time(start), clock_time(end), f"{now:%H:%M}"
    return a <= t < b if a <= b else t >= a or t < b


def _share(key: str) -> Callable[[Any], float]:
    def check(value: Any) -> float:
        try:
            v = float(value)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{key}: expected a number between 0 and 1") from e
        if v != v:
            raise ValueError(f"{key}: expected a number between 0 and 1")
        return round(min(1.0, max(LEAST[key], v)), 3)
    return check


class NightTime(Service):
    name = "night"

    def __init__(self, ctx: Any, *, now: Callable[[], datetime] = datetime.now) -> None:
        super().__init__()
        self.ctx = ctx
        self._now = now
        self._lock = threading.RLock()  # the settings change from any thread
        self._changing = False
        self._task: asyncio.Task[None] | None = None
        self._sub: Subscription | None = None
        for key in ("night.start", "night.end"):
            ctx.settings.register_validator(key, clock_time)
        for key in LEAST:
            ctx.settings.register_validator(key, _share(key))

    async def start(self) -> None:
        self.tick()
        self._sub = self.ctx.bus.subscribe(Topics.SETTINGS_CHANGED, self._on_setting)
        self._task = asyncio.create_task(self._watch())
        self.set_status(ServiceStatus.RUNNING)

    async def stop(self) -> None:
        if self._sub is not None:
            self._sub.cancel()
            self._sub = None
        await cancel_and_wait(self._task)
        self._task = None
        self.set_status(ServiceStatus.STOPPED)

    @property
    def active(self) -> bool:
        """It is night time now, and things are turned down."""
        return bool(self.ctx.settings.get("night.day"))

    def status(self) -> dict[str, Any]:
        s = self.ctx.settings
        return {"enabled": bool(s.get("night.enabled")), "start": s.get("night.start"), "end": s.get("night.end"),
                "volume": s.get("night.volume"), "brightness": s.get("night.brightness"), "active": self.active}

    def change(self, source: str = "", **values: Any) -> dict[str, Any]:
        """Change ``enabled``, ``start``, ``end``, ``volume`` or ``brightness``, several at once; ValueError (and
        nothing is changed) for a time that isn't one."""
        for name in ("start", "end"):
            if name in values:
                values[name] = clock_time(values[name])
        with self._lock:
            self._changing = True
            try:
                for name, value in values.items():
                    self.ctx.settings.set(f"night.{name}", value, source=source)
            finally:
                self._changing = False
            self._changed({f"night.{name}" for name in values})
        return self.status()

    def tick(self) -> bool:
        """Begin or end the night if it is time to (True: it did)."""
        s = self.ctx.settings
        with self._lock:
            night = bool(s.get("night.enabled")) and between(self._now().time(), s.get("night.start"),
                                                             s.get("night.end"))
            day = s.get("night.day") or {}
            if night and not day:
                day = {key: s.get(key) for key in TURNED_DOWN}
                s.set("night.day", day, source=SOURCE)  # first, so that nothing is lost if the power goes now
                self._turn_down(day, set(LEAST))
                log.info("night time until %s: %s", s.get("night.end"), self._levels())
                return True
            if day and not night:
                for key in TURNED_DOWN:
                    if key in day:
                        s.set(key, day[key], source=SOURCE)
                s.set("night.day", {}, source=SOURCE)
                log.info("night time is over: %s", self._levels())
                return True
            return False

    def _turn_down(self, day: dict[str, Any], which: set[str]) -> None:
        s = self.ctx.settings
        for key, how_far in TURNED_DOWN.items():
            if key in day and how_far in which:
                s.set(key, min(float(day[key]), float(s.get(how_far))), source=SOURCE)

    def _levels(self) -> str:
        s = self.ctx.settings
        return (f"volume {float(s.get('audio.volume')):.0%}, videos {float(s.get('media.volume')):.0%}, "
                f"screen {float(s.get('display.brightness')):.0%}")

    def _on_setting(self, event: Event) -> None:
        key = str(event.get("key", ""))
        if key.startswith("night.") and key != "night.day" and not self._changing:
            self._changed({key})

    def _changed(self, keys: set[str]) -> None:
        with self._lock:
            if not self.tick() and self.active and keys & set(LEAST):  # how quiet or dark, in the middle of the night
                self._turn_down(self.ctx.settings.get("night.day"), keys)

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(EVERY_S)
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - tried again in a moment
                log.exception("night time: could not change the volume or the brightness")


def create_service(ctx: Any) -> NightTime:
    return NightTime(ctx)
