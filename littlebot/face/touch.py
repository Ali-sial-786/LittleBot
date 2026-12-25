"""What LittleBot does when somebody touches its face.

A tap makes it giggle; a finger that slides over the face is followed by its eyes; stroking to and fro makes it happy
(hearts); an eye that is poked winks; and tapping on and on is tickling: it wiggles, and at last there is confetti. For a
baby each of these is cause and effect ("I did that!"), and nothing here is louder than the giggle that was always there.

:class:`Touch` is pure (no pygame, no services): the display loop (littlebot/face/display.py) tells it about taps and
moves on the bare face, in parts of the face (0..1), and does what it answers. Taps on cards, games, the edge swipes and
the long hold never come here.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

GIGGLE_EVERY = 1.5  # seconds: a baby drumming on the face doesn't make it giggle over itself
TICKLE_SECONDS = 5.0  # taps this close together count as one tickling
TICKLE_TAPS = 3  # from this many on it wiggles ...
CONFETTI_TAPS = 7  # ... and with this many there is confetti ...
CONFETTI_EVERY = 20.0  # ... once in this many seconds (a treat, not a machine for confetti)
FOLLOW_HOLD = 0.9  # the eyes stay with a finger that slid this long after its last move
STROKE_LENGTH = 0.55  # stroked: a finger that went this far in all (parts of the face's width) ...
STROKE_TURNS = 2  # ... and turned round at least this often (a swipe across the face isn't one)
STROKE_TURN = 0.05  # going back by less than this is a trembling finger, not a turn
STROKE_EVERY = 4.0  # seconds between two rounds of hearts
ASPECT = 600 / 1024  # a move up or down, in parts of the width
# LittleBot's eyes when it looks ahead: (centre x, centre y), and half their width and height (littlebot/face/frame.py)
EYES = ((0.31, 0.45), (0.68, 0.45))
EYE_HALF = (0.10, 0.20)


@dataclass(frozen=True)
class Reaction:
    """What the face does, and the sound that goes with it (None: quiet)."""

    expression: str | None = None
    hold: float = 1.6
    animation: str | None = None
    sound: str | None = None
    volume: float = 1.0
    name: str = "tap"


GIGGLE = Reaction("happy", 1.6, "bounce", "giggle")
WINK = Reaction("playful", 1.8, None, "giggle", name="eye")
TICKLED = Reaction("excited", 1.8, "wiggle", "giggle", name="tickled")
CONFETTI = Reaction("celebrating", 2.6, "confetti", "yay", 0.8, name="confetti")
STROKED = Reaction("affectionate", 3.0, "hearts", "sparkle", 0.5, name="stroked")


class Touch:
    """Remembers the last taps and the finger that is sliding (display thread only)."""

    def __init__(self) -> None:
        self._taps: deque[float] = deque(maxlen=CONFETTI_TAPS)
        self._reacted = float("-inf")
        self._stroked = float("-inf")
        self._confetti = float("-inf")
        self._from: tuple[float, float] | None = None
        self._length = 0.0
        self._turns = 0
        self._way = [0, 0]  # which way it goes across and down: -1, 0 (not known yet), 1
        self._far = [0.0, 0.0]  # how far it got that way

    def tap(self, x: float, y: float, now: float) -> Reaction | None:
        """A finger (or a hand) touched the face. None: it only looks there (it is still giggling)."""
        while self._taps and now - self._taps[0] > TICKLE_SECONDS:
            self._taps.popleft()
        self._taps.append(now)
        if now - self._reacted < GIGGLE_EVERY:
            return None
        self._reacted = now
        if len(self._taps) >= CONFETTI_TAPS and now - self._confetti >= CONFETTI_EVERY:
            self._taps.clear()
            self._confetti = now
            return CONFETTI
        if len(self._taps) >= TICKLE_TAPS:
            return TICKLED
        return WINK if on_an_eye(x, y) else GIGGLE

    def press(self, x: float, y: float) -> None:
        """The finger went down: a slide may start here."""
        self._from = (x, y)
        self._length, self._turns = 0.0, 0
        self._way, self._far = [0, 0], [x, y * ASPECT]

    def move(self, x: float, y: float, now: float) -> Reaction | None:
        """The finger slid to ``x``, ``y``. :data:`STROKED` once it has gone to and fro."""
        if self._from is None:
            return None
        self._length += math.hypot(x - self._from[0], (y - self._from[1]) * ASPECT)
        self._from = (x, y)
        for i, at in enumerate((x, y * ASPECT)):
            gone = at - self._far[i]
            if self._way[i] == 0:
                if abs(gone) >= STROKE_TURN:
                    self._way[i], self._far[i] = (1 if gone > 0 else -1), at
            elif gone * self._way[i] > 0:
                self._far[i] = at
            elif abs(gone) >= STROKE_TURN:
                self._way[i], self._far[i] = -self._way[i], at
                self._turns += 1
        if self._length < STROKE_LENGTH or self._turns < STROKE_TURNS or now - self._stroked < STROKE_EVERY:
            return None
        self._length, self._turns = 0.0, 0
        self._stroked = self._reacted = now
        self._taps.clear()
        return STROKED

    def lift(self) -> None:
        self._from = None

    @property
    def sliding(self) -> bool:
        """A finger that touched the bare face is still on the screen."""
        return self._from is not None


def on_an_eye(x: float, y: float) -> bool:
    return any(((x - ex) / EYE_HALF[0]) ** 2 + ((y - ey) / EYE_HALF[1]) ** 2 <= 1.0 for ex, ey in EYES)
