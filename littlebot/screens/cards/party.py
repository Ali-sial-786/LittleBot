"""The party card (kind "party", internal): the voice party games with named players, in the game-show look.

Shown by the voice games only (never offered to the AI); it follows the live game
(littlebot/screens/cards/_gamekit.py). Three modes:

* ``lobby`` - setting a game up: who's playing (a tile each, with their own trivia topic and level), the game's
  settings as chips beside the title, and how to start;
* ``play`` - a turn in Categories, Two Truths and a Lie, Higher or Lower or Closest Wins: the prompt big (with
  Categories' letter in a gold disc), two or three tappable options when there are some (side by side, or as rows
  A to C), the players' scores along the bottom with whose turn it is lit up (each player's guess beside their
  name in Closest Wins); a turn's result flashes green (right) or gold (the answer) for a moment;
* ``final`` - the ranking: the winner on top in gold, everyone's points, how to play again.

On the 1024x600 screen: the title right of the presenter's eyes, the game in the area under both; the player pills
along the bottom (56 px), the prompt panel over the rest; option tiles at least 110 px tall.

Spec (JSON): mode, title, kicker, prompt, sub, big, options [0-3], letters (bool), removed [indexes], players
[{name, score, current, note, winner}], settings [chips], number, total, score, status,
result {id, head, text, right} | null, over, session.
"""

from __future__ import annotations

from typing import Any

import pygame

from littlebot.games import art
from littlebot.screens.base import BODY_PX, SMALL_PX, CardHost, CardType, register
from littlebot.screens.cards import _gamekit as gk
from littlebot.screens.cards import _kit as kit

STRIP_H = 56  # the players' pills (or the status line) along the bottom
STRIP_RECT = pygame.Rect(gk.AREA.x, gk.AREA.bottom - STRIP_H, gk.AREA.w, STRIP_H)
BODY_RECT = pygame.Rect(gk.AREA.x, gk.AREA.y, gk.AREA.w, STRIP_RECT.y - gk.GAP - gk.AREA.y)
PROMPT_SIZES = (88, 80, 72, 64, 60, 56, 52, 48, 44, 40, BODY_PX)
PROMPT_LINES = 4
OPTION_SIZES = (52, 48, 44, 40, BODY_PX)
OPTION_LINES = 3
SUB_SIZES = (44, 40, BODY_PX)
BIG_R = 76  # Categories' letter
BADGE_R = 28
ROW_SIZES = (52, 48, 44, 40, BODY_PX)

SAMPLES = [
    {"card": "party", "mode": "play", "title": "Sara's turn", "kicker": "Categories", "prompt": "A fruit",
     "sub": "beginning with P", "big": "P", "options": [], "number": 4, "total": 9, "status": "",
     "players": [{"name": "Ali", "score": 20, "current": False}, {"name": "Sara", "score": 15, "current": True},
                 {"name": "Dad", "score": 10, "current": False}], "result": None, "over": False},
    {"card": "party", "mode": "play", "title": "Dad's turn", "kicker": "Animals", "prompt": "Which one is the lie?",
     "options": ["Octopuses have three hearts.", "A group of flamingos is called a flamboyance.",
                 "Goldfish only remember things for three seconds."], "letters": True, "removed": [],
     "number": 3, "total": 6, "players": [{"name": "Ali", "score": 10, "current": False},
                                          {"name": "Dad", "score": 0, "current": True}], "result": None,
     "over": False},
    {"card": "party", "mode": "lobby", "title": "Trivia Night", "settings": ["3 rounds", "Mixed", "Medium"],
     "players": [{"name": "Ali", "score": 0, "note": ""}, {"name": "Sara", "score": 0, "note": "Movies"},
                 {"name": "Dad", "score": 0, "note": "Sports · Easy"}],
     "status": "Say \"start\" when you're ready", "over": False},
    {"card": "party", "mode": "final", "title": "Trivia Night", "players": [
        {"name": "Sara", "score": 50, "winner": True}, {"name": "Ali", "score": 40, "winner": False},
        {"name": "Dad", "score": 20, "winner": False}], "over": True, "result": None},
]


def option_rects(n: int, area: pygame.Rect) -> list[pygame.Rect]:
    """Two options side by side, three as rows (statements read best as lines)."""
    if n <= 0:
        return []
    if n == 2:
        w = (area.w - gk.GAP) // 2
        return [pygame.Rect(area.x, area.y, w, area.h), pygame.Rect(area.right - w, area.y, w, area.h)]
    h = (area.h - gk.GAP * (n - 1)) // n
    return [pygame.Rect(area.x, area.y + i * (h + gk.GAP), area.w, h) for i in range(n)]


def layout(view: dict[str, Any]) -> tuple[pygame.Rect, pygame.Rect | None]:
    """(the prompt's panel, the options' area or None) for a play view."""
    options = view.get("options") or []
    if not options:
        return BODY_RECT, None
    prompt_h = 120 if len(options) == 2 else 96
    prompt = pygame.Rect(BODY_RECT.x, BODY_RECT.y, BODY_RECT.w, prompt_h)
    area = pygame.Rect(BODY_RECT.x, prompt.bottom + gk.GAP, BODY_RECT.w, BODY_RECT.bottom - prompt.bottom - gk.GAP)
    return prompt, area


class PartyCard(gk.GameCard):
    kind = "party"

    def __init__(self, spec: dict[str, Any], host: CardHost | None = None, game: Any = None) -> None:
        super().__init__(spec, host, game)
        res = self.view.get("result")
        if self.view.get("mode") == "final" and isinstance(res, dict) and game is not None:
            # the game just ended with a last answer: show it a moment before the ranking
            self.flash, self.flash_at = dict(res), 0.0

    def update(self, dt: float) -> None:
        super().update(dt)
        if self.flashing and self.flash:
            self.mood = "happy" if self.flash.get("right") else "surprised"
        else:
            self.mood = "happy" if self.view.get("over") else "curious"

    # ------------------------------------------------------------ input
    def tap(self, x: float, y: float) -> bool:
        v = self.view
        if v.get("mode", "play") != "play":
            return False
        options = v.get("options") or []
        _, area = layout(v)
        if area is None:
            return False
        removed = set(v.get("removed") or [])
        for i, r in enumerate(option_rects(len(options), area)):
            if i not in removed and r.collidepoint(x, y):
                return self.press(i)
        return False

    def key(self, name: str) -> bool:
        n = len(self.view.get("options") or [])
        k = name.lower()
        if n and k in ("1", "2", "3", "a", "b", "c"):
            i = int(k) - 1 if k.isdigit() else "abc".index(k)
            return self.press(i) if i < n else False
        return False

    def command(self, action: str, args: dict[str, Any]) -> bool:
        return False  # steered by the game, not the screen tools

    def describe(self) -> str:
        v = self.view
        mode = v.get("mode", "play")
        players = v.get("players") or []
        scores = ", ".join(f"{p.get('name')} {p.get('score', 0)}" for p in players if isinstance(p, dict))
        if mode == "lobby":
            return f"{v.get('title', '')} setup: {', '.join(str(p.get('name')) for p in players) or 'no players yet'}"
        if mode == "final":
            return f"{v.get('title', '')} final scores: {scores}"
        parts = [str(v.get("title") or ""), str(v.get("prompt") or ""), str(v.get("sub") or "")]
        if v.get("options"):
            parts.append(" / ".join(str(o) for o in v["options"]))
        if scores:
            parts.append(scores)
        return ": ".join(p for p in parts if p)[:200]

    # ------------------------------------------------------------ frames
    def draw(self, surf: pygame.Surface) -> None:
        gk.background(surf)
        v = self.view
        mode = v.get("mode", "play")
        chips: list[pygame.Surface] = []
        if mode == "lobby":
            chips = [gk.chip(str(s)) for s in (v.get("settings") or [])[:3]]
        elif mode == "final":
            chips = [gk.chip("Final scores", fg=gk.GOLD)]
        elif not v.get("over"):
            if v.get("total"):
                chips.append(gk.chip(f"{kit.as_int(v.get('number'))} / {kit.as_int(v.get('total'))}"))
            if not v.get("players"):
                chips.append(gk.chip(f"{kit.as_int(v.get('score'))} pts", fg=gk.GOLD))
        right = gk.chips_right(surf, chips) if chips else None
        gk.title(surf, str(v.get("title") or ""), right=right)
        if self.flashing and self.flash:
            self._result(surf, self.flash)
            self._players(surf, v.get("players") or [], status=str(v.get("status") or ""))
            return
        if mode == "lobby":
            self._lobby(surf, v)
        elif mode == "final":
            self._final(surf, v.get("players") or [])
            return
        else:
            self._play(surf, v)
        self._players(surf, v.get("players") or [], status=str(v.get("status") or ""))

    def _players(self, surf: pygame.Surface, players: list[Any], *, status: str) -> None:
        """The scores along the bottom, whose turn it is lit up; without players, the status line."""
        rows = [p for p in players if isinstance(p, dict)]
        if not rows or self.view.get("mode") == "lobby":
            if status:
                gk.blit_text_in(surf, status, STRIP_RECT, (40, BODY_PX), 1, gk.INK_SOFT)
            return
        gk.player_pills(surf, STRIP_RECT, rows)

    def _play(self, surf: pygame.Surface, v: dict[str, Any]) -> None:
        intro = art.ease_out_cubic(kit.appear(self.t, self.changed_at, 0.35))
        dy = int((1 - intro) * 16)
        prompt_rect, area = layout(v)
        r = prompt_rect.move(0, dy)
        gk.box(surf, r, gk.PANEL_HI, radius=26)
        inner = r.inflate(-48, -28)
        big = str(v.get("big") or "")
        if big:  # Categories' letter in a gold disc on the left
            disc = art.circle(BIG_R, gk.GOLD)
            c = (inner.x + BIG_R, inner.centery)
            surf.blit(disc, disc.get_rect(center=c))
            t = art.text_outlined(big[:2], int(BIG_R * 1.3), gk.INK, gk.OUTLINE, 3)
            surf.blit(t, t.get_rect(center=c))
            inner = pygame.Rect(inner.x + 2 * BIG_R + 32, inner.y, inner.w - 2 * BIG_R - 32, inner.h)
        kicker = str(v.get("kicker") or "")
        if kicker and area is None:
            k = gk.text([kicker], SMALL_PX + 4, gk.CYAN, align="left")
            surf.blit(k, (inner.x, inner.y))
            inner = pygame.Rect(inner.x, inner.y + k.get_height() + 6, inner.w, inner.h - k.get_height() - 6)
        sub = str(v.get("sub") or "")
        prompt = str(v.get("prompt") or "")
        if sub:
            size, lines = gk.fitted(sub, SUB_SIZES, inner.w, 2)
            sub_h = gk.block_h(size, len(lines))
            top = pygame.Rect(inner.x, inner.y, inner.w, inner.h - sub_h - 10)
            gk.blit_text_in(surf, prompt, top, PROMPT_SIZES, PROMPT_LINES, align="left" if big else "center")
            img = gk.text(lines, size, gk.GOLD if big else gk.INK_SOFT, align="left" if big else "center")
            pos = img.get_rect(bottomleft=inner.bottomleft) if big else img.get_rect(midbottom=inner.midbottom)
            surf.blit(img, pos)
        else:
            gk.blit_text_in(surf, prompt, inner, PROMPT_SIZES, PROMPT_LINES if area is None else 2)
        if area is None:
            return
        options = [str(o) for o in (v.get("options") or [])][:3]
        rects = [x.move(0, dy) for x in option_rects(len(options), area)]
        removed = set(v.get("removed") or [])
        letters = bool(v.get("letters"))
        areas = [self._text_area(x, letters) for x in rects]
        sizes = gk.common_sizes(options, OPTION_SIZES, areas, OPTION_LINES)
        for i, (opt, x, ta) in enumerate(zip(options, rects, areas)):
            fill, edge, width, alpha = gk.PANEL, gk.BORDER, 3, 1.0
            if i in removed:
                alpha = 0.25
            elif i == self.pressed:
                fill, edge, width = gk.PANEL_HI, gk.CYAN, 5
            gk.box(surf, x, fill, border=edge, radius=22, border_w=width, alpha=alpha)
            if letters:
                badge = gk.letter_badge("ABC"[i], gk.LETTER_COLORS[i], BADGE_R)
                kit.blit_alpha(surf, badge, badge.get_rect(center=(x.x + 18 + BADGE_R, x.centery)).topleft, alpha)
            gk.blit_text_in(surf, opt, ta, sizes, OPTION_LINES, align="left" if letters else "center", alpha=alpha)

    @staticmethod
    def _text_area(r: pygame.Rect, letters: bool) -> pygame.Rect:
        if letters:
            x = r.x + 18 + 2 * BADGE_R + 16
            return pygame.Rect(x, r.y + 6, r.right - 18 - x, r.h - 12)
        return r.inflate(-36, -24)

    def _result(self, surf: pygame.Surface, f: dict[str, Any]) -> None:
        right = bool(f.get("right"))
        r = BODY_RECT
        if right:
            gk.box(surf, r, gk.GOOD_BOX, border=art.lighten(gk.GOOD, 0.3), radius=28, border_w=5)
        else:
            gk.box(surf, r, gk.PANEL_HI, border=gk.GOLD, radius=28, border_w=5)
        head = art.text_outlined(str(f.get("head") or ("Right!" if right else "The answer:"))[:40], 60,
                                 gk.INK if right else gk.GOLD, gk.OUTLINE, 3)
        hr = head.get_rect(midtop=(r.centerx, r.y + 24))
        surf.blit(head, hr)
        room = pygame.Rect(r.x + 40, hr.bottom + 12, r.w - 80, r.bottom - 24 - hr.bottom - 12)
        gk.blit_text_in(surf, str(f.get("text") or ""), room, PROMPT_SIZES, 4)

    def _lobby(self, surf: pygame.Surface, v: dict[str, Any]) -> None:
        players = [p for p in (v.get("players") or []) if isinstance(p, dict)][:8]
        if not players:
            gk.box(surf, BODY_RECT, gk.PANEL_HI, radius=28)
            inner = BODY_RECT.inflate(-64, -48)
            top = pygame.Rect(inner.x, inner.y, inner.w, inner.h * 3 // 5)
            gk.blit_text_in(surf, str(v.get("prompt") or "Who's playing?"), top, PROMPT_SIZES, 2)
            low = pygame.Rect(inner.x, top.bottom, inner.w, inner.h - top.h)
            gk.blit_text_in(surf, str(v.get("hint") or "Say your names, like \"Ali, Sara and Dad\""), low, SUB_SIZES, 2,
                            gk.INK_SOFT)
            return
        cols = 1 if len(players) <= 3 else 2
        rows = -(-len(players) // cols)
        w = (BODY_RECT.w - gk.GAP * (cols - 1)) // cols
        h = min(110, (BODY_RECT.h - gk.GAP * (rows - 1)) // rows)
        top = BODY_RECT.y + (BODY_RECT.h - (rows * h + gk.GAP * (rows - 1))) // 2
        for i, p in enumerate(players):
            col, row = (i // rows, i % rows) if cols == 2 else (0, i)
            r = pygame.Rect(BODY_RECT.x + col * (w + gk.GAP), top + row * (h + gk.GAP), w, h)
            pop = kit.appear(self.t, self.changed_at, 0.3) if i == len(players) - 1 else 1.0
            gk.box(surf, r, gk.PANEL_HI, radius=22, alpha=max(0.3, pop))
            badge = gk.letter_badge(str(i + 1), gk.LETTER_COLORS[i % 4], BADGE_R)
            surf.blit(badge, badge.get_rect(center=(r.x + 18 + BADGE_R, r.centery)))
            x = r.x + 18 + 2 * BADGE_R + 18
            note = str(p.get("note") or "")
            name_w = (r.right - 18 - x) * (3 if note else 5) // 5
            gk.blit_text_in(surf, str(p.get("name") or ""), pygame.Rect(x, r.y + 6, name_w, r.h - 12), ROW_SIZES,
                            1, align="left")
            if note:
                nr = pygame.Rect(x + name_w + 12, r.y + 6, r.right - 18 - x - name_w - 12, r.h - 12)
                size, lines = gk.fitted(note, (BODY_PX, SMALL_PX), nr.w, 2, nr.h)
                img = gk.text(lines, size, gk.GOLD, align="left")
                surf.blit(img, img.get_rect(midright=(nr.right, nr.centery)))

    def _final(self, surf: pygame.Surface, players: list[Any]) -> None:
        rows = [p for p in players if isinstance(p, dict)][:8]
        area = pygame.Rect(gk.AREA.x, gk.AREA.y, gk.AREA.w, STRIP_RECT.y - gk.GAP - gk.AREA.y)
        if not rows:
            gk.blit_text_in(surf, "Thanks for playing!", area, PROMPT_SIZES, 2)
        else:
            h = min(96, (area.h - gk.GAP * (len(rows) - 1)) // len(rows))
            top = area.y + (area.h - (len(rows) * h + gk.GAP * (len(rows) - 1))) // 2
            k = art.ease_out_back(kit.appear(self.t, self.over_at or 0.0, 0.5))
            rank = 0
            last = None
            for i, p in enumerate(rows):
                score = kit.as_int(p.get("score"))
                if score != last:
                    rank, last = i + 1, score
                win = bool(p.get("winner"))
                r = pygame.Rect(area.x + 60, top + i * (h + gk.GAP), area.w - 120, h)
                if win:
                    grow = int(10 * max(0.0, min(1.0, k)))
                    r = r.inflate(grow, grow // 2)
                gk.box(surf, r, gk.PANEL_HI if win else gk.PANEL, border=gk.GOLD if win else gk.BORDER,
                       radius=22, border_w=5 if win else 3)
                badge = gk.letter_badge(str(rank), gk.GOLD if win else gk.LETTER_COLORS[(rank - 1) % 4],
                                        min(BADGE_R + 4, h // 2 - 6))
                surf.blit(badge, badge.get_rect(center=(r.x + 24 + badge.get_width() // 2, r.centery)))
                pts = art.text_outlined(f"{score}", 56 if win else 48, gk.GOLD if win else gk.INK, gk.OUTLINE, 2)
                surf.blit(pts, pts.get_rect(midright=(r.right - 28, r.centery)))
                x = r.x + 24 + badge.get_width() + 20
                name = str(p.get("name") or "") + ("  - winner!" if win and i == 0 else "")
                gk.blit_text_in(surf, name, pygame.Rect(x, r.y + 4, r.right - 28 - pts.get_width() - 20 - x, r.h - 8),
                                ROW_SIZES, 1, align="left")
        gk.blit_text_in(surf, gk.PLAY_AGAIN, STRIP_RECT, (40, BODY_PX), 1, gk.INK_SOFT)


async def build(spec: dict[str, Any], ctx: Any, host: CardHost) -> PartyCard:
    return await gk.build_for(PartyCard, spec, ctx, host)  # type: ignore[return-value]


register(CardType(
    kind="party",
    description="A voice party game's board: players and scores, a prompt, options (voice games only).",
    fields={"title": {"type": "string"}, "prompt": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}}, "session": {"type": "string"}},
    build=build,
    offered=False,
))
