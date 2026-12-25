"""When LittleBot's face dozes: a small pure state machine (no threads, no clock of its own).

Dozing is only a *look* (droopy eyes that slowly close, a floating "zzz"): the robot stays IDLE and the
wake word, the camera, touch and the dashboard keep working. The deeper sleep (the SLEEPING state after
``system.sleep_after_idle_minutes``) is separate and unchanged.

The face is awake while something is happening and dozes once it has all been quiet for a while:

* ``begin(key)`` / ``end(key)``: something that lasts (a voice chat, LittleBot talking or playing a sound,
  a card, a game, an activity or a video on the screen, a busy robot state). The face never dozes while
  one is on; when it ends the quiet wait starts again. A hold can have a safety limit in case its end
  never arrives.
* ``showing(key, seconds)``: a sign, repeated now and then, that something is still on the screen (a phone being
  mirrored, the baby camera, a recording). It holds until the signs stop coming: nothing has to say that it is over,
  and the quiet wait counts from the last sign.
* ``activity()``: something just happened (the wake word, something said, a touch): awake now, and it
  dozes again ``doze_after`` seconds later unless more happens.
* ``arrival()``: someone new walked in (or someone moved): awake for at least ``awake_on_arrival``
  seconds. Deliberately *not* "for as long as they are there": a person who stays and keeps still
  lets it doze again.
* ``glance(seconds)``: the face was asked to show something (an expression, an animation, a look):
  awake at least while it plays.

Feed it events with a timestamp and call ``update(now)``; it returns ``("doze" | "wake", reason)`` when
the decision changes. Every method takes ``now`` so tests can use a fake clock. Not thread-safe on its own:
the face controller calls it under its lock.

The screen goes dark after a longer quiet spell (``screen_off_after``, 180 s; 0 = never) to save the battery:
``update_screen(now, asleep=...)`` returns ``("off" | "on", reason)`` when that changes. Same inputs as dozing:
anything that wakes the face lights the screen again. In the SLEEPING state (``asleep``) the state's own hold
doesn't keep it on, and going to sleep is not "something happening" (``begin(..., poke=False)``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

DOZE_AFTER_S = 30.0  # quiet for this long -> doze
AWAKE_ON_ARRIVAL_S = 20.0  # someone walked in -> awake for at least this long
MIN_DOZE_AFTER_S = 5.0
MAX_SECONDS = 3600.0  # settings are clamped into a sane range
SCREEN_OFF_AFTER_S = 180.0  # quiet for this long -> the screen goes dark (0 = never)
MIN_SCREEN_OFF_AFTER_S = 30.0  # a shorter setting would darken it between two sentences
ASLEEP_HOLD = "state"  # the robot state's hold: in SLEEPING it keeps the face from dozing, not the screen on


@dataclass
class _Hold:
    reason: str
    until: float | None  # safety limit (None: until end())
    waits_after: bool = True  # when the limit runs out, the quiet wait starts then (False: it ran all along)


def _seconds(value: object, default: float, lo: float) -> float:
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if math.isnan(v):
        return default
    return max(lo, min(MAX_SECONDS, v))


def screen_seconds(value: object, default: float = SCREEN_OFF_AFTER_S) -> float:
    """``screen_off_after`` from a setting: 0 (or less) = never, else MIN_SCREEN_OFF_AFTER_S..MAX_SECONDS."""
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if math.isnan(v):
        return default
    return 0.0 if v <= 0 else max(MIN_SCREEN_OFF_AFTER_S, min(MAX_SECONDS, v))


class DozeTimer:
    """Decides whether the face should be awake or dozing, and the screen on or off. See the module docstring."""

    def __init__(self, *, enabled: bool = True, doze_after: float = DOZE_AFTER_S,
                 awake_on_arrival: float = AWAKE_ON_ARRIVAL_S, screen_off_after: float = SCREEN_OFF_AFTER_S,
                 now: float = 0.0) -> None:
        self.enabled = bool(enabled)
        self.doze_after = _seconds(doze_after, DOZE_AFTER_S, MIN_DOZE_AFTER_S)
        self.awake_on_arrival = _seconds(awake_on_arrival, AWAKE_ON_ARRIVAL_S, 0.0)
        self.screen_off_after = screen_seconds(screen_off_after)
        self._last_activity = now  # starts awake: it dozes after the first quiet spell
        self._awake_until = now  # arrivals and glances
        self._holds: dict[str, _Hold] = {}
        self._reason = "starting up"
        self.dozing = False
        self.screen_dark = False

    # ------------------------------------------------------------ settings
    def configure(self, *, enabled: bool | None = None, doze_after: float | None = None,
                  awake_on_arrival: float | None = None, screen_off_after: float | None = None) -> None:
        if enabled is not None:
            self.enabled = bool(enabled)
        if doze_after is not None:
            self.doze_after = _seconds(doze_after, self.doze_after, MIN_DOZE_AFTER_S)
        if awake_on_arrival is not None:
            self.awake_on_arrival = _seconds(awake_on_arrival, self.awake_on_arrival, 0.0)
        if screen_off_after is not None:
            self.screen_off_after = screen_seconds(screen_off_after, self.screen_off_after)

    # ------------------------------------------------------------ inputs
    def activity(self, now: float, reason: str) -> None:
        """Something just happened: awake, and the quiet wait starts again."""
        self._last_activity = max(self._last_activity, now)
        self._reason = reason

    def arrival(self, now: float, reason: str = "someone walked in") -> None:
        """Someone new is here: awake for at least ``awake_on_arrival`` seconds."""
        self.glance(now, self.awake_on_arrival, reason)

    def glance(self, now: float, seconds: float, reason: str) -> None:
        """Awake for at least ``seconds`` (without restarting the quiet wait)."""
        self._awake_until = max(self._awake_until, now + max(0.0, seconds))
        self._reason = reason

    def begin(self, key: str, now: float, reason: str, max_seconds: float | None = None, *,
              poke: bool = True) -> None:
        """Something that lasts started (``end(key)`` when it is over). Never dozes meanwhile. ``poke=False``:
        it doesn't count as something happening (going to sleep: a dark screen stays dark)."""
        self._holds[key] = _Hold(reason, None if max_seconds is None else now + max_seconds)
        if poke:
            self.activity(now, reason)

    def showing(self, key: str, now: float, reason: str, seconds: float) -> None:
        """Something is (still) on the screen: never dozes for ``seconds``, or until ``end(key)``. Each sign counts
        as something happening, and the quiet wait runs from the last one: a hold that nobody ends would keep the
        screen lit for good, which emptied the battery."""
        self._holds[key] = _Hold(reason, now + max(0.0, seconds), waits_after=False)
        self.activity(now, reason)

    def end(self, key: str, now: float) -> None:
        hold = self._holds.pop(key, None)
        if hold is not None:
            self._last_activity = max(self._last_activity, now)

    def clear(self, now: float) -> None:
        """Forget every hold (STOP ALL): whatever was on has been stopped."""
        if self._holds:
            self._holds.clear()
            self._last_activity = max(self._last_activity, now)

    # ------------------------------------------------------------ queries
    def holding(self, now: float) -> list[str]:
        """Keys of the holds that are still on (expired safety limits are dropped)."""
        for key, hold in list(self._holds.items()):
            if hold.until is not None and now >= hold.until:
                del self._holds[key]
                if hold.waits_after:
                    self._last_activity = max(self._last_activity, hold.until)
        return list(self._holds)

    def should_doze(self, now: float) -> bool:
        if not self.enabled or self.holding(now):
            return False
        return now >= max(self._last_activity + self.doze_after, self._awake_until)

    def doze_in(self, now: float) -> float:
        """Seconds until it dozes if nothing more happens (infinite while something is on, or switched off)."""
        if not self.enabled or self.holding(now):
            return math.inf
        return max(self._last_activity + self.doze_after, self._awake_until) - now

    def quiet_for(self, now: float) -> float:
        return max(0.0, now - self._last_activity)

    def screen_should_be_off(self, now: float, *, asleep: bool = False) -> bool:
        """Nothing has happened for ``screen_off_after`` and nothing is on (asleep: the SLEEPING state's own hold
        doesn't count). Independent of ``enabled`` (dozing switched off still darkens the screen)."""
        if self.screen_off_after <= 0:
            return False
        if [k for k in self.holding(now) if not (asleep and k == ASLEEP_HOLD)]:
            return False
        return now >= max(self._last_activity + self.screen_off_after, self._awake_until)

    def update_screen(self, now: float, *, asleep: bool = False) -> tuple[str, str] | None:
        """Re-decide the screen; returns ``("off", why)`` or ``("on", why)`` when it changed, else None."""
        dark = self.screen_should_be_off(now, asleep=asleep)
        if dark == self.screen_dark:
            return None
        self.screen_dark = dark
        if dark:
            return "off", f"nothing happening for {self.screen_off_after:.0f} s"
        if self.screen_off_after <= 0:
            return "on", "the screen no longer goes off"
        return "on", self._reason

    def update(self, now: float) -> tuple[str, str] | None:
        """Re-decide; returns ``("doze", why)`` or ``("wake", why)`` when it changed, else None."""
        doze = self.should_doze(now)
        if doze == self.dozing:
            return None
        self.dozing = doze
        if doze:
            return "doze", f"nothing happening for {self.doze_after:.0f} s"
        if not self.enabled:
            return "wake", "dozing switched off"
        return "wake", self._reason

    def status(self, now: float) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "dozing": self.dozing,
            "doze_after": self.doze_after,
            "awake_on_arrival": self.awake_on_arrival,
            "holding": self.holding(now),
            "quiet_seconds": round(self.quiet_for(now), 1),
            "awake_for": round(max(0.0, max(self._last_activity + self.doze_after, self._awake_until) - now), 1),
            "screen_off_after": self.screen_off_after,
            "screen_dark": self.screen_dark,
        }
