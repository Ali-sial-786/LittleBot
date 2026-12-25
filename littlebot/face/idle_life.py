"""Small signs of life while somebody is in front of LittleBot and nobody says anything.

Without them the eyes only followed the person, nothing else happened for 23 seconds, and then LittleBot fell asleep in
front of them. Now every 6 to 12 seconds it does one small thing of its own: a look aside and back, a small smile, a
slow double blink. After about a minute it only watches, and just before it dozes it gives them one last look and a
smile.

A small pure state machine like littlebot/face/doze.py (no threads, no clock of its own): the face controller calls
``update`` with the time and carries out what it returns. It does so *quietly*: these are LittleBot's own doing, not
something that happened, so they never put off dozing or the dark screen (the battery). It needs no motors, and nothing
of it happens during a conversation, a card, a game, a video, sleep or dozing.
"""

from __future__ import annotations

import random

EVERY_S = (6.0, 12.0)  # from one small thing to the next
FOR_S = 60.0  # ... this long after somebody came or something happened; then it only watches
LAST_LOOK_S = 3.0  # this long before it dozes: the last look at them, with a smile
CALM_BEFORE_S = 4.0  # nothing else this long before the last look: two smiles in a row look like a tic
LAST_LOOK_AGAIN_S = 60.0  # somebody who moves keeps it awake: not another goodbye each time
ACTS = ("aside", "smile", "blink")
LAST_LOOK = "last_look"


class IdleLife:
    """When to do which small thing. See the module docstring."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._since: float | None = None  # somebody is there and nothing else is going on, since
        self._next = 0.0
        self._last = ""
        self._last_look_at = -1e9

    def update(self, now: float, *, free: bool, quiet: float = 0.0, doze_in: float = float("inf")) -> str | None:
        """The small thing to do now, or None. ``free``: somebody is there and nothing else is going on; ``quiet``:
        seconds since something happened; ``doze_in``: seconds until the face dozes if nothing more happens."""
        if not free:
            self._since = None
            return None
        if self._since is None:
            self._since, self._next = now, now + self._rng.uniform(*EVERY_S)
        if doze_in <= LAST_LOOK_S:
            if now - self._last_look_at < LAST_LOOK_AGAIN_S:
                return None
            self._last_look_at = now
            return LAST_LOOK
        if now < self._next or doze_in <= LAST_LOOK_S + CALM_BEFORE_S or min(quiet, now - self._since) > FOR_S:
            return None
        self._next = now + self._rng.uniform(*EVERY_S)
        self._last = self._rng.choice([a for a in ACTS if a != self._last])  # never the same thing twice running
        return self._last
