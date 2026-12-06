"""The traffic card: how long a drive takes right now.

Put up by the traffic skill (littlebot/skills/traffic.py) with the answer it just read out: where the drive goes as
the heading ("To work"), the time now big, a chip saying how that compares with a usual day (green: no delay, amber:
a little slow, red: heavy), then the main road, the usual time with the distance, and which service answered. Lingers
like any card; a tap closes it.

Never offered to the AI's show_on_screen: the numbers come from the traffic service, not from the brain. The card's
``title`` (which the screen service logs) is always "Traffic": a place's name is only ever drawn.
"""

from __future__ import annotations

from typing import Any

import pygame

from littlebot.games import art
from littlebot.screens.base import BODY_PX, SMALL_PX, TITLE_PX, Card, CardHost, CardType, register
from littlebot.screens.cards import _kit as kit

TIME_SIZES = (150, 128, 108, 92)  # "32 min" ... "1 h 25 min"
INNER = kit.PANEL.inflate(-2 * kit.PAD, -2 * kit.PAD)  # 940 x 402
LEFT = pygame.Rect(INNER.x, INNER.y, 440, INNER.h)  # the time now and the delay
RIGHT = pygame.Rect(LEFT.right + 2 * kit.GUTTER, INNER.y, INNER.right - LEFT.right - 2 * kit.GUTTER, INNER.h)
CHIP_PX = 32
GAP = 20

# The chip's colour for each traffic level (littlebot/info/traffic.py Answer.level).
LEVEL_COLORS: dict[str, art.Color] = {
    "clear": art.MINT, "quicker": art.MINT, "a little slow": art.TANGERINE, "slow": art.TANGERINE,
    "heavy": art.STRAWBERRY, "unknown": art.SKY,
}
MOODS = {"clear": "happy", "quicker": "happy", "heavy": "surprised"}


def _line() -> pygame.Surface:
    """The soft line between the two halves (a sprite)."""
    h = INNER.h - 16
    color = art.mix(kit.PANEL_BORDER, art.CREAM, 0.6)

    def make() -> pygame.Surface:
        out = pygame.Surface((2, h), pygame.SRCALPHA)
        for y in range(0, h, 18):
            pygame.draw.line(out, color, (0, y), (0, min(h, y + 9)), 2)
        return out

    return art.cached(("traffic_line", h, color), make)


class TrafficCard(Card):
    kind = "traffic"

    def __init__(self, spec: dict[str, Any], host: CardHost | None = None) -> None:
        super().__init__(spec, host)
        self.title = "Traffic"  # (logged by the screen service: never a place)
        self.to = kit.clean(spec.get("to"), 60)
        self.start = kit.clean(spec.get("from"), 60)
        self.time = kit.clean(spec.get("time"), 20)
        self.delay = kit.clean(spec.get("delay"), 40)
        self.level = str(spec.get("level") or "unknown")
        if self.level not in LEVEL_COLORS:
            self.level = "unknown"
        self.via = kit.clean(spec.get("via"), 60)
        self.usual = kit.clean(spec.get("usual"), 30)
        self.distance = kit.clean(spec.get("distance"), 20)
        self.source = kit.clean(spec.get("source"), 30)
        self.mood = MOODS.get(self.level, "neutral")

    def _heading(self) -> str:
        if self.to and self.start:
            return f"{self.start} {self.to[0].lower()}{self.to[1:]}"  # "From Hamilton to the airport"
        return self.to or "Traffic"

    def draw(self, surf: pygame.Surface) -> None:
        kit.background(surf, seed=53)
        kit.header_title(surf, self._heading())
        kit.panel(surf)
        self._draw_time(surf)
        surf.blit(_line(), (LEFT.right + kit.GUTTER - 1, INNER.y + 8))
        self._draw_details(surf)

    def _draw_time(self, surf: pygame.Surface) -> None:
        size = next((s for s in TIME_SIZES if kit.text_w(self.time, s) <= LEFT.w), TIME_SIZES[-1])
        big = art.text(self.time, size, art.INK)
        label = art.text("right now", BODY_PX, kit.TEXT_SOFT)
        chip = kit.chip(self.delay, LEVEL_COLORS[self.level], size=CHIP_PX) if self.delay else None
        total = big.get_height() + 4 + label.get_height() + (GAP + chip.get_height() if chip is not None else 0)
        y = LEFT.y + max(0, (LEFT.h - total) // 2)
        k = art.ease_out_back(kit.appear(self.t, 0.0, 0.45))
        art.blit_center(surf, art.scaled(big, max(0.05, k)), (LEFT.centerx, y + big.get_height() // 2))
        y += big.get_height() + 4
        surf.blit(label, label.get_rect(midtop=(LEFT.centerx, y)))
        y += label.get_height() + GAP
        if chip is not None:
            kit.blit_alpha(surf, chip, chip.get_rect(midtop=(LEFT.centerx, y)).topleft, kit.appear(self.t, 0.25))

    def _rows(self) -> list[tuple[str, tuple[str, ...]]]:
        """(a small heading, its lines) for the right half: the road, the usual time and the distance."""
        rows: list[tuple[str, tuple[str, ...]]] = []
        if self.via:
            lines = kit.wrap(self.via, BODY_PX, RIGHT.w)
            if len(lines) > 2:
                lines = (lines[0], kit.ellipsize(" ".join(lines[1:]), BODY_PX, RIGHT.w))
            rows.append(("Along", tuple(lines)))
        if self.usual:
            rows.append(("On a usual day", (self.usual.removeprefix("Usually ").strip() or self.usual,)))
        if self.distance:
            rows.append(("Distance", (self.distance,)))
        return rows

    def _draw_details(self, surf: pygame.Surface) -> None:
        blocks: list[tuple[pygame.Surface, int]] = []  # (sprite, the gap under it)
        for head, lines in self._rows():
            blocks.append((art.text(head, SMALL_PX, kit.TEXT_SOFT), 2))
            blocks.append((kit.text_block(list(lines), BODY_PX, kit.TEXT), GAP))
        if self.source:
            blocks.append((art.text(f"From {self.source}", SMALL_PX, kit.TEXT_SOFT), 0))
        if not blocks:
            return
        total = sum(img.get_height() + gap for img, gap in blocks) - blocks[-1][1]
        y = RIGHT.y + max(0, (RIGHT.h - total) // 2)
        for img, gap in blocks:
            surf.blit(img, (RIGHT.x, y))
            y += img.get_height() + gap

    def tap(self, x: float, y: float) -> bool:
        self.done = True
        return True

    def describe(self) -> str:
        """For the brain ("what's on the screen?") and the dashboard: the numbers, never a place."""
        parts = [f"{self.time} right now"] + [p for p in (self.delay.lower(), f"along {self.via}" if self.via else "")
                                              if p]
        return "the traffic for a drive: " + ", ".join(parts)


async def _build(spec: dict[str, Any], ctx: Any, host: CardHost) -> Card | None:
    if not kit.clean(spec.get("time"), 20):
        return None
    return TrafficCard(spec, host)


register(CardType(
    kind="traffic",
    description="The traffic for a drive: the time right now, the delay, the main road (shown by the traffic tool).",
    fields={},
    build=_build,
    offered=False,
))

# Example specs for scripts/screen_preview.py.
SAMPLES: list[dict[str, Any]] = [
    {"card": "traffic", "to": "To work", "from": "", "time": "32 min", "delay": "8 min more than usual",
     "level": "slow", "usual": "Usually 24 min", "via": "QEW", "distance": "21 km", "source": "Google Maps"},
    {"card": "traffic", "to": "To the airport", "from": "From Hamilton", "time": "1 h 25 min",
     "delay": "35 min more than usual", "level": "heavy", "usual": "Usually 50 min", "via": "ON-403 E and ON-401 E",
     "distance": "78 km", "source": "TomTom"},
    {"card": "traffic", "to": "Home", "from": "", "time": "18 min", "delay": "No delay", "level": "clear",
     "usual": "Usually 18 min", "via": "", "distance": "9.4 miles", "source": "TomTom"},
]

__all__ = ["LEVEL_COLORS", "SAMPLES", "TrafficCard"]
