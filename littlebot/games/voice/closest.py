"""Closest Wins: a question with a number for an answer ("How many keys are on a piano?"); everyone guesses, the
closest wins the round.

With named players, each question goes round the table: every player says a number in turn ("Sara, your guess?"),
then the host reveals the answer and who was closest (:data:`POINTS`; spot on: :data:`BULLSEYE`; ties share).
Who guesses first moves round each question. One person plays :data:`SOLO_TURNS` questions and scores by how
close they get (within 5%: :data:`POINTS`, within 20%: half). A year is judged in years, not percent (the year 1800 is
within 10% of 1969, and nowhere near the Moon landing). Numbers are read on the robot (``answers.spoken_number``:
"about two hundred", "1.5 million", "nineteen sixty nine"); for "how many billion years ..." both "four" and "four
billion" are four.
"""

from __future__ import annotations

from typing import Any, ClassVar

from littlebot.games.voice import answers, data
from littlebot.games.voice.base import Reply, sentence, spoken_list
from littlebot.games.voice.party import (
    PartyGame,
    Player,
    final_words,
    is_self,
    players_view,
    standings,
)

POINTS = 10
BULLSEYE = 20
SOLO_TURNS = 5
CLOSE = 0.05  # within 5%: full points (one person)
NEAR = 0.20  # within 20%: half
CLOSE_YEARS, NEAR_YEARS = 5, 20  # the same for "in what year ..."
UNITS = {"billion": 1e9, "million": 1e6, "thousand": 1e3}  # "how many billion years old is the Earth?"
GUESS_CALLS = ("{name}, your guess?", "{name}?", "And {name}?", "What do you say, {name}?")


def load() -> list[dict[str, Any]]:
    out = []
    for q in data.items("closest", "questions"):
        a = q.get("a")
        if not q.get("q") or not isinstance(a, (int, float)) or isinstance(a, bool):
            continue
        asked = str(q["q"]).lower()
        out.append({"q": str(q["q"]), "a": float(a), "say": str(q.get("say") or a), "fact": str(q.get("fact") or ""),
                    "key": data.key_of(q["q"]), "year": "what year" in asked,
                    "unit": next((u for u in UNITS if f"how many {u} " in asked), "")})
    return out


def number_words(x: float) -> str:
    """ "1,500,000", "4.5", "88": how a guess is said back."""
    if abs(x - round(x)) < 1e-9:
        return f"{int(round(x)):,}"
    return f"{x:,.2f}".rstrip("0").rstrip(".")


class ClosestWins(PartyGame):
    id: ClassVar[str] = "closest_wins"
    title: ClassVar[str] = "Closest Wins"
    card_kind: ClassVar[str] = "party"
    party_title: ClassVar[str] = "Closest Wins"

    def __init__(self, *, turns: int = SOLO_TURNS, **kw: Any) -> None:
        super().__init__(**kw)
        self.total = max(1, min(20, int(turns or SOLO_TURNS)))
        self.queue: list[dict[str, Any]] = []
        self.current: dict[str, Any] | None = None
        self.number = 0  # questions asked
        self.guesses: dict[str, float] = {}  # this question's guesses, by player name
        self.order: list[Player] = []  # who guesses this question, in turn
        self.result: dict[str, Any] | None = None

    async def _begin_play(self) -> Reply:
        if len(self.players) == 1:
            self.players = []
        if self.multi:
            self.total = self.rounds
        pool = load()
        seen: set[str] = set()
        if self.store is not None:
            try:
                seen = {k for k, _ in self.store.seen(self.id)}
            except Exception:  # noqa: BLE001
                seen = set()
        self.rng.shuffle(pool)
        pool.sort(key=lambda q: q["key"] in seen)
        self.queue = pool
        self.total = min(self.total, len(pool))
        if not self._advance():
            self.state = "over"
            return Reply("Sorry, I can't find my questions right now.", done=True)
        if self.multi:
            who = spoken_list(["you" if is_self(p) else p.name for p in self.players], "and")
            head = (f"Welcome to Closest Wins! {who[:1].upper() + who[1:]}: {self.total} "
                    f"{'question' if self.total == 1 else 'questions'}. Everyone guesses a number; closest takes "
                    f"{POINTS} points, spot on takes {BULLSEYE}!")
        else:
            head = f"Closest Wins! {self.total} questions: guess the number, the closer the better."
        return Reply(f"{head} {self._ask_text()}", sound="notes")

    def _advance(self) -> bool:
        self.guesses = {}
        if self.number >= self.total or not self.queue:
            self.current = None
            return False
        self.current = self.queue.pop(0)
        self.number += 1
        if self.multi:
            k = (self.number - 1) % len(self.players)  # who goes first moves round
            self.order = self.players[k:] + self.players[:k]
        if self.store is not None:
            try:
                self.store.mark_seen(self.id, [(self.current["key"], self.current["q"])])
            except Exception:  # noqa: BLE001
                pass
        return True

    def current_player(self) -> Player | None:
        if not self.multi or self.current is None or self.over:
            return None
        for p in self.order:
            if p.name not in self.guesses:
                return p
        return None

    def _call(self, p: Player) -> str:
        if is_self(p):
            return "Your guess?"
        return self.rng.choice(GUESS_CALLS).format(name=p.name)

    def _ask_text(self) -> str:
        c = self.current
        if c is None:
            return ""
        label = "Last question" if self.number == self.total and self.total > 1 else f"Question {self.number}"
        p = self.current_player()
        call = f" {self._call(p)}" if p is not None else ""
        return f"{label}: {sentence(c['q'])}{call}"

    # ------------------------------------------------------------ moves
    def move(self, text: str) -> Reply | None:
        if self.current is None:
            return None
        n = answers.spoken_number(text)
        if n is None:
            return None
        return self._guess(n)

    def _guess(self, n: float) -> Reply:
        c = self.current
        assert c is not None
        unit = c.get("unit") or ""
        if unit and n >= UNITS[unit] / 10:  # asked in billions: "4.5 billion" is 4.5
            n /= UNITS[unit]
        if not self.multi:
            return self._solo(n)
        p = self.current_player()
        assert p is not None
        self.guesses[p.name] = n
        nxt = self.current_player()
        if nxt is not None:
            who = "You say" if is_self(p) else f"{p.name} says"
            return Reply(f"{who} {self._said(n)}. {self._call(nxt)}", sound="pop")
        return self._reveal()

    def _said(self, n: float) -> str:
        """A guess said back: "1,500", "4.5 billion", and a year as a year ("1912", not "1,912")."""
        c = self.current or {}
        if c.get("year") and abs(n - round(n)) < 1e-9:
            return str(int(round(n)))
        return f"{number_words(n)} {c.get('unit') or ''}".strip()

    def _solo(self, n: float) -> Reply:
        c = self.current
        assert c is not None
        a = c["a"]
        off = abs(n - a) / max(abs(a), 1e-9)
        close, near = off <= CLOSE, off <= NEAR
        if c.get("year"):
            close, near = abs(n - a) <= CLOSE_YEARS, abs(n - a) <= NEAR_YEARS
        if abs(n - a) < 1e-9:
            self.right(BULLSEYE)
            head, sound, good = f"Bullseye! It's {c['say']}!", "success", True
        elif close:
            self.right(POINTS)
            head, sound, good = f"So close! It's {c['say']}.", "success", True
        elif near:
            self.right(POINTS // 2)
            head, sound, good = f"Not bad! It's {c['say']}.", "pop", True
        else:
            self.wrong()
            head, sound, good = f"Way off! It's {c['say']}.", "uhoh", False
        self.result = {"id": self.number, "head": "The answer:", "text": c["say"], "right": good}
        if c["fact"]:
            head += f" {sentence(c['fact'])}"
        return self._then(head, sound)

    def _reveal(self) -> Reply:
        c = self.current
        assert c is not None
        a = c["a"]
        dist = {name: abs(g - a) for name, g in self.guesses.items()}
        best = min(dist.values()) if dist else 0.0
        winners = [p for p in self.order if p.name in dist and abs(dist[p.name] - best) < 1e-9]
        exact = best < 1e-9
        pts = BULLSEYE if exact else POINTS
        for p in self.players:
            if p in winners:
                p.scored(pts)
            elif p.name in self.guesses:
                p.scored(0, right=False)
            self.turns += 1
        names = spoken_list(["you" if is_self(p) else p.name for p in winners], "and")
        names = names[:1].upper() + names[1:]
        if exact:
            head = f"The answer is {c['say']}! Bullseye from {names}! {pts} points!"
        elif len(winners) == 1:
            w = winners[0]
            g = self.guesses[w.name]
            head = (f"The answer is {c['say']}! Closest: {names}, with {self._said(g)}. {pts} points"
                    f"{'' if is_self(w) else ' to ' + w.name}!")
        else:
            head = f"The answer is {c['say']}! {names} tie for closest: {pts} points each!"
        if c["fact"]:
            head += f" {sentence(c['fact'])}"
        self.result = {"id": self.number, "head": "The answer:", "text": c["say"], "right": True,
                       "winners": [p.name for p in winners]}
        self.score = self.top_score()
        return self._then(head, "tada" if exact else "success")

    def _then(self, said: str, sound: str | None) -> Reply:
        self.out_of = self.number
        if self._advance():
            banner = f"Scores: {standings(self.players)}. " if self.multi else ""
            return Reply(f"{said} {banner}{self._ask_text()}", sound=sound)
        end = self.finish("done")
        return Reply(f"{said} {end}", done=True, sound="tada")

    def hint(self) -> Reply:
        c = self.current
        if c is None or self.phase != "play":
            return self._out(Reply("No question right now."), remember=False)
        a = c["a"]
        if c.get("year"):
            after = int(a - self.rng.uniform(20, 80)) // 10 * 10
            return self._out(Reply(f"Here's a clue: it was after {after}."), remember=False)
        low = a * self.rng.uniform(0.3, 0.6)
        return self._out(Reply(f"Here's a clue: it's more than {number_words(_round_nice(low))}."), remember=False)

    def skip(self) -> Reply:
        c = self.current
        if c is None or self.phase != "play":
            return self._out(Reply("No question right now."), remember=False)
        p = self.current_player()
        if p is not None:  # this player passes; the others still guess
            self.order = [q for q in self.order if q is not p]
            nxt = self.current_player()
            if nxt is not None:
                who = "You pass" if is_self(p) else f"{p.name} passes"
                return self._out(Reply(f"{who}! {self._call(nxt)}"))
            if self.guesses:
                return self._out(self._reveal())
        if not self.multi:
            self.wrong()
        self.result = {"id": self.number, "head": "The answer:", "text": c["say"], "right": False}
        return self._out(self._then(f"The answer was {c['say']}.", None))

    def repeat(self) -> str:
        if self.phase == "setup":
            return self.lobby_words()
        return self._ask_text() if self.current is not None else super().repeat()

    def score_line(self) -> str:
        if self.multi:
            return f"{standings(self.players)}."
        return f"You have {self.score} points after {self.number - 1}." if self.number > 1 else "No points yet!"

    def summary(self) -> str:
        if self.phase == "setup" or self.turns == 0:
            return "Okay, maybe another time!"
        if self.multi:
            words = final_words(self.players)
            return f"Okay, we'll stop there! {words}" if self.end_reason == "stopped" else \
                f"That's the game! {words} Want another round?"
        head = "Okay, we'll stop there." if self.end_reason == "stopped" else "That's the game!"
        tail = "" if self.end_reason == "stopped" else " Want another round?"
        return f"{head} You scored {self.score} points.{self.best_line()}{tail}"

    def describe(self) -> str:
        if self.phase == "setup":
            return ("Voice game: Closest Wins is being set up. Players: "
                    f"{', '.join(p.name for p in self.players) or 'nobody yet'}. Names, rounds and \"start\" are "
                    "understood automatically; help them in a few words if they say something else.")
        if self.over:
            return f"Voice game: Closest Wins just ended. Scores: {standings(self.players) or self.score}."
        c = self.current
        p = self.current_player()
        who = f" Waiting for {p.name}'s guess." if p is not None and not is_self(p) else ""
        said = "; ".join(f"{n} said {self._said(g)}" for n, g in self.guesses.items())
        scores = f" Scores: {standings(self.players, 8)}." if self.multi else f" Score: {self.score}."
        return (f"Voice game on: Closest Wins, question {self.number} of {self.total}: {c['q'] if c else ''}"
                f"{who}{' Guesses so far: ' + said + '.' if said else ''}{scores} Numbers they say are judged "
                "automatically: never give or hint the answer. If they say something else, reply in a few words "
                "and ask for a number.")

    def card_spec(self) -> dict[str, Any]:
        if self.phase == "setup":
            return self.lobby_spec()
        if self.over and self.multi:
            return self.final_spec({"result": dict(self.result) if self.result else None})
        p = self.current_player()
        c = self.current
        title = ("Your guess" if is_self(p) else f"{p.name}'s guess") if p is not None else "Closest Wins"
        spec: dict[str, Any] = {
            "card": "party", "mode": "play", "title": title, "game": self.id, "session": self.session,
            "kicker": "Closest Wins", "prompt": c["q"] if c else "", "sub": "", "big": "", "options": [],
            "number": self.number, "total": self.total,
            "status": "Say a number!" if not self.over else f"{self.score} points!",
            "result": dict(self.result) if self.result else None, "over": self.over, "score": self.score,
        }
        if self.multi:
            view = players_view(self.players, p)
            for row in view:
                g = self.guesses.get(row["name"])
                if g is not None:
                    row["note"] = self._said(g)
            spec["players"] = view
        return spec

    def status(self) -> dict[str, Any]:
        return {**super().status(), "number": self.number, "total": self.total,
                "guesses": {k: v for k, v in self.guesses.items()}}


def _round_nice(x: float) -> float:
    """A round number below ``x`` (37 -> 30, 1440 -> 1000, 0.7 -> 0.5)."""
    if x <= 0:
        return 0.0
    if x < 1:
        return 0.5 if x >= 0.5 else 0.1
    mag = 10 ** (len(str(int(x))) - 1)
    return float(int(x // mag) * mag)


__all__ = ["BULLSEYE", "ClosestWins", "POINTS", "load", "number_words"]
