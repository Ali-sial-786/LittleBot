"""The "ideas" card: a few things to ask LittleBot, word for word; tap one and it is asked.

Shown for "what can you do?" (littlebot/assistant/ideas.py picks them: only what works on this robot, others every
time). Six tiles, two a row: the kind of thing on a coloured chip and the words in quotes, as big as fits. A tap asks
those words as if they had been said, in the conversation that is on or in a new one (``ctx.assistant.ask``), and the
card makes room for the answer. An idea that would leave something behind (``try_it`` false: a reminder, a message, a
birthday that isn't Grandma's) isn't done by a tap: LittleBot says how to say it, and the card stays.

Spec: ``{"card": "ideas", "ideas": [{"label": "Timers", "say": "Set a pasta timer for 8 minutes"}, ...]}``; without
``ideas`` it picks some itself.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import pygame

from littlebot.games import art
from littlebot.screens.base import BODY_PX, PRESENTER_BOX, SMALL_PX, TITLE_PX, Card, CardType, H, W, register
from littlebot.screens.cards import _kit as kit

log = logging.getLogger("littlebot.screens")

KIND = "ideas"
MOST = 6
COLUMNS = 2
TOP = PRESENTER_BOX[1] + PRESENTER_BOX[3] + 12
GAP = 16
TILE_W = (W - 2 * GAP - GAP) // COLUMNS
TILE_H = (H - TOP - GAP - 2 * GAP) // 3
SIZES = (40, 36, 34, BODY_PX)  # the words, as big as fits on two lines
GOES_AFTER = 0.45  # s after a tap: the tile is seen to be pressed, then the card makes room for the answer
PRESSED_FOR = 3.0  # s a tile that only says how to say it stays marked
HOW = "Say it like this, in your own words: {}."
SAMPLES = ({"card": KIND, "ideas": [
    {"label": "Timers", "say": "Set a pasta timer for 8 minutes"},
    {"label": "Reminders", "say": "Remind me at 5 to call Grandma"},
    {"label": "Lists", "say": "Add milk to the shopping list"},
    {"label": "Music", "say": "Play some jazz"},
    {"label": "Quiz", "say": "Let's play trivia"},
    {"label": "Stories", "say": "Tell me a story about a brave dragon"}]},)


class IdeasCard(Card):
    kind = KIND

    def __init__(self, spec: dict[str, Any], host: Any = None, *, ask: Callable[[str], None] | None = None,
                 tell: Callable[[str], None] | None = None) -> None:
        super().__init__(spec, host)
        self.title = self.title or "Things to ask me"
        self.ideas = [(kit.clean(i.get("label"), 20), kit.clean(i.get("say"), 70)) for i in spec.get("ideas") or ()
                      if isinstance(i, dict) and kit.clean(i.get("say"), 70)][:MOST]
        self.only_said = {kit.clean(i.get("say"), 70) for i in spec.get("ideas") or ()
                          if isinstance(i, dict) and i.get("try_it") is False}
        self.asked: int | None = None  # the one that was tapped
        self.asked_at = 0.0
        self._ask, self._tell = ask, tell
        self.mood = "happy"

    def tile_rect(self, i: int) -> pygame.Rect:
        row, col = divmod(i, COLUMNS)
        return pygame.Rect(GAP + col * (TILE_W + GAP), TOP + row * (TILE_H + GAP), TILE_W, TILE_H)

    def tap(self, x: float, y: float) -> bool:
        for i in range(len(self.ideas)):
            if self.tile_rect(i).inflate(GAP, GAP).collidepoint(x, y):
                return self.ask(i)
        return False

    def ask(self, i: int) -> bool:
        say = self.ideas[i][1]
        do = self._tell if say in self.only_said else self._ask
        if self.asked is None and do is not None:
            self.asked, self.asked_at = i, self.t
            self.host.sound("pop")
            do(HOW.format(say.rstrip("?.!")) if say in self.only_said else say)
        return True

    def key(self, name: str) -> bool:
        return name.isdigit() and 1 <= int(name) <= len(self.ideas) and self.ask(int(name) - 1)

    def update(self, dt: float) -> None:
        super().update(dt)
        if self.asked is None:
            return
        if self.ideas[self.asked][1] in self.only_said:
            self.asked = self.asked if self.t - self.asked_at < PRESSED_FOR else None
        elif self.t - self.asked_at >= GOES_AFTER:
            self.done = True

    def describe(self) -> str:
        return "Things to ask: " + "; ".join(f'"{say}"' for _label, say in self.ideas)

    def draw(self, surf: pygame.Surface) -> None:
        surf.blit(art.background(), (0, 0))
        left = PRESENTER_BOX[0] + PRESENTER_BOX[2] + 20
        cx = (left + W - 16) / 2
        art.blit_text(surf, self.title, TITLE_PX, (cx, PRESENTER_BOX[1] + 34))
        art.blit_text(surf, "Tap one, or say it", SMALL_PX, (cx, PRESENTER_BOX[1] + 82), art.INK_SOFT)
        for i, (label, say) in enumerate(self.ideas):
            r = self.tile_rect(i)
            r.y += round((1.0 - art.ease_out_cubic(min(1.0, max(0.0, (self.t - 0.05 * i) / 0.35)))) * 26)
            self._draw_tile(surf, r, label, say, art.CANDY[(i * 3) % len(art.CANDY)], pressed=self.asked == i)

    def _draw_tile(self, surf: pygame.Surface, r: pygame.Rect, label: str, say: str, col: art.Color, *,
                   pressed: bool) -> None:
        fill = art.lighten(col, 0.72) if pressed else art.WHITE
        surf.blit(art.rounded_rect(r.w, r.h, 30, fill, shadow=5, border=art.inkier(col, 0.2) if pressed else None,
                                   border_w=4), r.topleft)
        chip = art.pill(label, SMALL_PX, art.INK, art.lighten(col, 0.6), pad=(14, 4))
        surf.blit(chip, (r.x + 18, r.y + 14))
        room = r.h - 14 - chip.get_height() - 20
        size, lines = kit.fit(f"\u201c{say}\u201d", [s for s in SIZES if 2 * kit.line_h(s) <= room] or SIZES[-1:],
                              r.w - 44, max_lines=2)
        block = kit.text_block(lines, size)
        top = r.y + 14 + chip.get_height()
        surf.blit(block, block.get_rect(midleft=(r.x + 22, top + (r.bottom - top) // 2)))


async def build(spec: dict[str, Any], ctx: Any, host: Any) -> IdeasCard | None:
    if not spec.get("ideas") and ctx is not None:
        from littlebot.assistant import ideas  # noqa: PLC0415

        spec = {**spec, "ideas": [i.spec for i in ideas.pick(ideas.available(ctx), ideas.SHOWN)]}
    loop = asyncio.get_running_loop()

    def through(name: str, words: str) -> None:  # (from the display's thread)
        do = getattr(getattr(ctx, "assistant", None), name, None)
        if do is not None:
            asyncio.run_coroutine_threadsafe(do(words), loop)

    card = IdeasCard(spec, host, ask=lambda words: through("ask", words), tell=lambda words: through("tell", words))
    return card if card.ideas else None


register(CardType(KIND, "A few things people can ask LittleBot, to tap or to say", {
    "ideas": {"type": "array", "items": {"type": "object", "properties": {
        "label": {"type": "string"}, "say": {"type": "string"}, "try_it": {"type": "boolean"}}}}}, build, offered=False))
