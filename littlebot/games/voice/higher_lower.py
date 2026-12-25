"""Higher or Lower: "The Eiffel Tower is 330 metres. Is the Statue of Liberty taller or shorter?"

Decks of things with a number (assets/games/higher_lower.json: landmarks, populations, years, speeds, sizes in
space, mountains), shuffled; each guess compares the next one with the one just revealed, which then becomes the
one to beat. "Higher", "taller", "more", "lower", "earlier"... are judged on the robot (:func:`direction`); the
card's two buttons work too. Named players take turns along the same chain; :data:`POINTS` a right guess, and the
host keeps the streak going ("four in a row!"). When a deck runs out the next one starts.
"""

from __future__ import annotations

import re
from typing import Any, ClassVar

from littlebot.games.voice import answers, data
from littlebot.games.voice.base import Reply, spoken_list
from littlebot.games.voice.party import (
    RIGHT_CALLS,
    WRONG_CALLS,
    PartyGame,
    Player,
    final_words,
    is_self,
    players_view,
    standings,
    turn_call,
)

POINTS = 10
SOLO_TURNS = 8
MAX_WORDS = 6
UP = ("higher", "more", "bigger", "larger", "greater", "above", "over", "up", "taller", "longer", "faster",
      "heavier", "further", "farther", "hotter", "high", "big", "tall", "fast", "plus")
DOWN = ("lower", "less", "fewer", "smaller", "below", "under", "down", "shorter", "slower", "lighter", "closer",
        "colder", "low", "small", "short", "slow", "minus")
_NOT = re.compile(r"\b(?:not|isnt|wasnt|no)\b")
_NO_FIRST = re.compile(r"^\s*(?:no|nope)\s*[,.!]+\s*(?=\S)", re.IGNORECASE)  # "No, higher!" says higher


def load() -> list[dict[str, Any]]:
    out = []
    for d in data.items("higher_lower", "decks"):
        items = [i for i in d.get("items") or [] if isinstance(i, dict) and i.get("name")
                 and isinstance(i.get("value"), (int, float))]
        values = [i["value"] for i in items]
        if len(items) < 3 or len(set(values)) != len(values):
            continue
        out.append({"title": str(d.get("title") or ""), "up": str(d.get("up") or "higher"),
                    "down": str(d.get("down") or "lower"),
                    "up_words": [answers.normalize(w) for w in d.get("up_words") or []],
                    "down_words": [answers.normalize(w) for w in d.get("down_words") or []],
                    "items": [{"name": str(i["name"]), "value": float(i["value"]),
                               "say": str(i.get("say") or i["value"])} for i in items]})
    return out


def direction(text: Any, deck: dict[str, Any] | None = None) -> int | None:
    """+1 for "higher" (and the deck's own words: "taller", "later"), -1 for "lower", None for neither or both."""
    s = answers.strip_filler(answers.normalize(_NO_FIRST.sub("", text) if isinstance(text, str) else text))
    if not s or len(s.split()) > MAX_WORDS or _NOT.search(s):
        return None
    words = set(s.split())
    up_extra = [answers.normalize(deck["up"])] + list(deck.get("up_words") or []) if deck else []
    down_extra = [answers.normalize(deck["down"])] + list(deck.get("down_words") or []) if deck else []
    up = any(w in words for w in UP) or any(_has(s, w) for w in up_extra)
    down = any(w in words for w in DOWN) or any(_has(s, w) for w in down_extra)
    if deck and deck.get("down_words"):  # a deck that names its own words ("later", "earlier") uses only those
        up = any(_has(s, w) for w in up_extra) or (up and not down)
        down = any(_has(s, w) for w in down_extra) or (down and not up)
    if up == down:
        return None
    return 1 if up else -1


def _has(s: str, phrase: str) -> bool:
    return bool(phrase) and re.search(rf"\b{re.escape(phrase)}\b", s) is not None


class HigherLower(PartyGame):
    id: ClassVar[str] = "higher_lower"
    title: ClassVar[str] = "Higher or Lower"
    card_kind: ClassVar[str] = "party"
    party_title: ClassVar[str] = "Higher or Lower"

    def __init__(self, *, turns: int = SOLO_TURNS, **kw: Any) -> None:
        super().__init__(**kw)
        self.total = max(1, min(30, int(turns or SOLO_TURNS)))
        self.decks: list[dict[str, Any]] = []
        self.deck: dict[str, Any] | None = None
        self.items: list[dict[str, Any]] = []
        self.shown: dict[str, Any] | None = None  # the one to beat (its number said)
        self.next: dict[str, Any] | None = None  # the one they guess about
        self.turn = 0
        self.right_count = 0
        self.result: dict[str, Any] | None = None
        self.call = ""
        self.fresh = True  # a new deck just started: say what it is

    async def _begin_play(self) -> Reply:
        if len(self.players) == 1:
            self.players = []
        if self.multi:
            self.total = self.rounds * len(self.players)
        self.decks = load()
        self.rng.shuffle(self.decks)
        if not self.decks or not self._advance():
            self.state = "over"
            return Reply("Sorry, I can't find my numbers right now.", done=True)
        if self.multi:
            who = spoken_list(["you" if is_self(p) else p.name for p in self.players], "and")
            head = (f"Welcome to Higher or Lower! {who[:1].upper() + who[1:]}: {self.rounds} "
                    f"{'round' if self.rounds == 1 else 'rounds'}. Round 1!")
        else:
            head = f"Higher or Lower! {self.total} guesses."
        return Reply(f"{head} {self._ask_text()}", sound="notes")

    def _new_deck(self) -> bool:
        if not self.decks:
            self.decks = load()
            self.rng.shuffle(self.decks)
        if not self.decks:
            return False
        self.deck = self.decks.pop(0)
        self.items = list(self.deck["items"])
        self.rng.shuffle(self.items)
        self.shown = self.items.pop(0)
        self.fresh = True
        return True

    def _advance(self) -> bool:
        if self.turn >= self.total:
            self.next = None
            return False
        if not self.items and not self._new_deck():
            return False
        self.next = self.items.pop(0)
        p = self.current_player()
        self.call = turn_call(p, self.rng) if p is not None else ""
        return True

    def current_player(self) -> Player | None:
        return self.player_for(self.turn) if self.multi and not self.over else None

    def _question(self) -> str:
        d, a, b = self.deck, self.shown, self.next
        if d is None or a is None or b is None:
            return ""
        return f"{a['name']}: {a['say']}. {b['name']}: {d['up']} or {d['down']}?"

    def _ask_text(self) -> str:
        if self.next is None or self.deck is None:
            return ""
        topic = f"Topic: {self.deck['title']}! " if self.fresh else ""
        lead = f"{self.call} " if self.call else ""
        return f"{topic}{lead}{self._question()}"

    # ------------------------------------------------------------ moves
    def move(self, text: str) -> Reply | None:
        if self.next is None:
            return None
        d = direction(text, self.deck)
        if d is None:
            return None
        return self._guess(d)

    def tap(self, index: int) -> Reply | None:
        if self.over or self.phase != "play" or self.next is None or index not in (0, 1):
            return None
        return self._out(self._guess(1 if index == 0 else -1))

    def _guess(self, d: int) -> Reply:
        deck, a, b = self.deck, self.shown, self.next
        assert deck is not None and a is not None and b is not None
        truth = 1 if b["value"] > a["value"] else -1
        word = deck["up"] if truth > 0 else deck["down"]
        p = self.current_player()
        good = d == truth
        if good:
            self.right_count += 1
            if p is None:
                self.right(POINTS)
                streak_n = self.streak
            else:
                p.scored(POINTS)
                self.turns += 1
                streak_n = p.streak
            streak = {3: " Three in a row!", 5: " Five in a row!", 8: " Eight straight!"}.get(streak_n, "")
            said = f"{self.rng.choice(RIGHT_CALLS)} {b['name']}: {b['say']}, {word}.{streak}"
            sound = "success"
        else:
            if p is None:
                self.wrong()
            else:
                p.scored(0, right=False)
                self.turns += 1
            said = f"{self.rng.choice(WRONG_CALLS)} {b['name']}: {b['say']}, {word}."
            sound = "uhoh"
        self.result = {"id": self.turn + 1, "head": "Right!" if good else "Not this time!",
                       "text": f"{b['name']}: {b['say']}", "right": good}
        self.shown = b
        self.fresh = False
        return self._then(said, sound)

    def _then(self, said: str, sound: str | None) -> Reply:
        self.turn += 1
        self.out_of = self.turn
        if self.players:
            self.score = self.top_score()
        if self._advance():
            banner = self.round_banner(self.turn) if self.multi else ""
            return Reply(f"{said} {banner}{self._ask_text()}", sound=sound)
        end = self.finish("done")
        return Reply(f"{said} {end}", done=True, sound="tada")

    def hint(self) -> Reply:
        return self._out(Reply("No hints in this one: go with your gut!"), remember=False)

    def skip(self) -> Reply:
        b = self.next
        if b is None or self.phase != "play" or self.deck is None or self.shown is None:
            return self._out(Reply("Nothing to skip right now."), remember=False)
        p = self.current_player()
        if p is None:
            self.wrong()
        else:
            p.scored(0, right=False)
            self.turns += 1
        word = self.deck["up"] if b["value"] > self.shown["value"] else self.deck["down"]
        self.result = {"id": self.turn + 1, "head": "It was:", "text": f"{b['name']}: {b['say']}", "right": False}
        self.shown = b
        self.fresh = False
        return self._out(self._then(f"Pass! {b['name']}: {b['say']}, {word}.", None))

    def repeat(self) -> str:
        if self.phase == "setup":
            return self.lobby_words()
        return self._ask_text() if self.next is not None else super().repeat()

    def score_line(self) -> str:
        if self.multi:
            return f"{standings(self.players)}."
        return f"{self.right_count} of {self.turn} right so far." if self.turn else "No guesses yet!"

    def summary(self) -> str:
        if self.phase == "setup" or self.turns == 0:
            return "Okay, maybe another time!"
        if self.multi:
            words = final_words(self.players)
            return f"Okay, we'll stop there! {words}" if self.end_reason == "stopped" else \
                f"That's the game! {words} Want another round?"
        head = "Okay, we'll stop there." if self.end_reason == "stopped" else "That's the game!"
        tail = "" if self.end_reason == "stopped" else " Want another round?"
        streak = f" Best streak: {self.best_streak}." if self.best_streak >= 3 else ""
        return f"{head} You got {self.right_count} of {self.turn} right.{streak}{self.best_line()}{tail}"

    def describe(self) -> str:
        if self.phase == "setup":
            return ("Voice game: Higher or Lower is being set up. Players: "
                    f"{', '.join(p.name for p in self.players) or 'nobody yet'}. Names, rounds and \"start\" are "
                    "understood automatically; help them in a few words if they say something else.")
        if self.over:
            return f"Voice game: Higher or Lower just ended. Scores: {standings(self.players) or self.score}."
        p = self.current_player()
        who = f" It's {p.name}'s turn." if p is not None and not is_self(p) else ""
        scores = f" Scores: {standings(self.players, 8)}." if self.multi else f" Score: {self.score}."
        return (f"Voice game on: Higher or Lower, guess {self.turn + 1} of {self.total}.{who}{scores} Now: "
                f"{self._question()} Their guess is judged automatically: never give the answer. If they say "
                "something else, reply in a few words and ask again.")

    def card_spec(self) -> dict[str, Any]:
        if self.phase == "setup":
            return self.lobby_spec()
        if self.over and self.multi:
            return self.final_spec({"result": dict(self.result) if self.result else None})
        p = self.current_player()
        d, a, b = self.deck, self.shown, self.next
        title = ("Your turn" if is_self(p) else f"{p.name}'s turn") if p is not None else "Higher or Lower"
        spec: dict[str, Any] = {
            "card": "party", "mode": "play", "title": title, "game": self.id, "session": self.session,
            "kicker": d["title"] if d else "", "prompt": b["name"] if b else "",
            "sub": f"{a['name']}: {a['say']}" if a else "", "big": "",
            "options": [d["up"].capitalize(), d["down"].capitalize()] if d and b else [],
            "number": min(self.turn + 1, self.total), "total": self.total,
            "status": f"Say \"{d['up']}\" or \"{d['down']}\"" if d and b else "",
            "result": dict(self.result) if self.result else None, "over": self.over, "score": self.score,
        }
        if self.multi:
            spec["players"] = players_view(self.players, p)
        return spec

    def status(self) -> dict[str, Any]:
        return {**super().status(), "turn": self.turn, "total": self.total, "right": self.right_count}


__all__ = ["HigherLower", "POINTS", "direction", "load"]
