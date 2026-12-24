"""Two Truths and a Lie: LittleBot reads three surprising statements, A, B and C; which one is the lie?

The sets are LittleBot's own (assets/games/two_truths.json: two checked truths, one popular myth or a plausible
fib, and what's really true). The pick is judged on the robot like a trivia answer ("B", "the second one", "the
one about camels" when its words are said). Named players take turns, each with their own set; one person plays
:data:`SOLO_TURNS`. :data:`POINTS` for spotting the lie, half after a hint ("hint" crosses out one truth).
"""

from __future__ import annotations

from typing import Any, ClassVar

from littlebot.games.voice import answers, data
from littlebot.games.voice.base import Reply, sentence, spoken_list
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
SOLO_TURNS = 5
LETTERS = "ABC"


def load() -> list[dict[str, Any]]:
    out = []
    for s in data.items("two_truths", "sets"):
        truths, lie = s.get("truths"), str(s.get("lie") or "").strip()
        if not isinstance(truths, list) or len(truths) != 2 or not lie:
            continue
        out.append({"topic": str(s.get("topic") or ""), "truths": [str(t) for t in truths], "lie": lie,
                    "why": str(s.get("why") or ""), "key": data.key_of(lie)})
    return out


class TwoTruths(PartyGame):
    id: ClassVar[str] = "two_truths"
    title: ClassVar[str] = "Two Truths and a Lie"
    card_kind: ClassVar[str] = "party"
    party_title: ClassVar[str] = "Two Truths and a Lie"

    def __init__(self, *, turns: int = SOLO_TURNS, **kw: Any) -> None:
        super().__init__(**kw)
        self.total = max(1, min(20, int(turns or SOLO_TURNS)))
        self.queue: list[dict[str, Any]] = []
        self.current: dict[str, Any] | None = None
        self.statements: list[str] = []
        self.lie = 0
        self.removed: list[int] = []
        self.turn = 0
        self.right_count = 0
        self.result: dict[str, Any] | None = None
        self.call = ""

    async def _begin_play(self) -> Reply:
        if len(self.players) == 1:
            self.players = []
        if self.multi:
            self.total = self.rounds * len(self.players)
        pool = load()
        seen: set[str] = set()
        if self.store is not None:
            try:
                seen = {k for k, _ in self.store.seen(self.id)}
            except Exception:  # noqa: BLE001
                seen = set()
        self.rng.shuffle(pool)
        pool.sort(key=lambda s: s["key"] in seen)
        self.queue = pool
        self.total = min(self.total, len(pool))
        if not self._advance():
            self.state = "over"
            return Reply("Sorry, I can't find my statements right now.", done=True)
        if self.multi:
            who = spoken_list(["you" if is_self(p) else p.name for p in self.players], "and")
            head = (f"Welcome to Two Truths and a Lie! {who[:1].upper() + who[1:]}: {self.rounds} "
                    f"{'round' if self.rounds == 1 else 'rounds'}. Two of my statements are true, one is a lie. "
                    "Spot the lie! Round 1!")
        else:
            head = f"Two Truths and a Lie! {self.total} rounds: two of my statements are true, one is a lie."
        return Reply(f"{head} {self._ask_text()}", sound="notes")

    def _advance(self) -> bool:
        self.removed = []
        if self.turn >= self.total or not self.queue:
            self.current = None
            return False
        self.current = self.queue.pop(0)
        order = [*self.current["truths"], self.current["lie"]]
        idx = list(range(3))
        self.rng.shuffle(idx)
        self.statements = [order[i] for i in idx]
        self.lie = idx.index(2)
        p = self.current_player()
        self.call = turn_call(p, self.rng) if p is not None else ""
        if self.store is not None:
            try:
                self.store.mark_seen(self.id, [(self.current["key"], self.current["lie"])])
            except Exception:  # noqa: BLE001
                pass
        return True

    def current_player(self) -> Player | None:
        return self.player_for(self.turn) if self.multi and not self.over else None

    def _statements_text(self) -> str:
        parts = [f"{LETTERS[i]}: {sentence(s)}" for i, s in enumerate(self.statements) if i not in self.removed]
        if len(parts) > 1:
            parts[-1] = "Or " + parts[-1]
        return " ".join(parts)

    def _ask_text(self) -> str:
        c = self.current
        if c is None:
            return ""
        lead = self.call or (f"Round {self.turn + 1}." if self.total > 1 else "")
        topic = f" {c['topic']}." if c["topic"] else ""
        return f"{lead}{topic} Which is the lie? {self._statements_text()}".strip()

    # ------------------------------------------------------------ moves
    def move(self, text: str) -> Reply | None:
        if self.current is None:
            return None
        i = answers.match_choice(text, self.statements)
        if i is None or i in self.removed:
            return None
        return self._pick(i)

    def tap(self, index: int) -> Reply | None:
        if self.over or self.phase != "play" or self.current is None or not isinstance(index, int) \
                or not 0 <= index < 3 or index in self.removed:
            return None
        return self._out(self._pick(index))

    def _pick(self, i: int) -> Reply:
        c = self.current
        assert c is not None
        p = self.current_player()
        good = i == self.lie
        pts = POINTS // 2 if self.removed else POINTS
        if good:
            self.right_count += 1
            if p is None:
                self.right(pts)
            else:
                p.scored(pts)
                self.turns += 1
            who = "" if p is None else f" {pts} points for {'you' if is_self(p) else p.name}."
            said = f"{self.rng.choice(RIGHT_CALLS)} {LETTERS[i]} was the lie: {sentence(c['why'])}{who}"
            sound = "success"
        else:
            if p is None:
                self.wrong()
            else:
                p.scored(0, right=False)
                self.turns += 1
            said = (f"{self.rng.choice(WRONG_CALLS)} {LETTERS[i]} is true! The lie was {LETTERS[self.lie]}: "
                    f"{sentence(c['why'])}")
            sound = "uhoh"
        self.result = {"id": self.turn + 1, "head": "You spotted it!" if good else "The lie was:",
                       "text": sentence(self.statements[self.lie]), "right": good}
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
        if self.current is None or self.phase != "play":
            return self._out(Reply("No statements right now."), remember=False)
        if self.removed:
            return self._out(Reply(f"That's all the help I've got! {self._statements_text()}"), remember=False)
        truths = [i for i in range(3) if i != self.lie]
        k = self.rng.choice(truths)
        self.removed = [k]
        return self._out(Reply(f"Here's a clue: {LETTERS[k]} is true. Half points now!"), remember=False)

    def skip(self) -> Reply:
        c = self.current
        if c is None or self.phase != "play":
            return self._out(Reply("No statements right now."), remember=False)
        p = self.current_player()
        if p is None:
            self.wrong()
        else:
            p.scored(0, right=False)
            self.turns += 1
        self.result = {"id": self.turn + 1, "head": "The lie was:", "text": sentence(self.statements[self.lie]),
                       "right": False}
        return self._out(self._then(f"The lie was {LETTERS[self.lie]}: {sentence(c['why'])}", None))

    def repeat(self) -> str:
        if self.phase == "setup":
            return self.lobby_words()
        return self._ask_text() if self.current is not None else super().repeat()

    def score_line(self) -> str:
        if self.multi:
            return f"{standings(self.players)}."
        return f"You've spotted {self.right_count} of {self.turn} so far." if self.turn else \
            "No score yet: this is the first one!"

    def summary(self) -> str:
        if self.phase == "setup" or self.turns == 0:
            return "Okay, maybe another time!"
        if self.multi:
            words = final_words(self.players)
            return f"Okay, we'll stop there! {words}" if self.end_reason == "stopped" else \
                f"That's the game! {words} Want another round?"
        head = "Okay, we'll stop there." if self.end_reason == "stopped" else "That's the game!"
        tail = "" if self.end_reason == "stopped" else " Want another round?"
        return f"{head} You spotted {self.right_count} of {self.turn} lies, for {self.score} points." \
               f"{self.best_line()}{tail}"

    def describe(self) -> str:
        if self.phase == "setup":
            return ("Voice game: Two Truths and a Lie is being set up. Players: "
                    f"{', '.join(p.name for p in self.players) or 'nobody yet'}. Names, rounds and \"start\" are "
                    "understood automatically; help them in a few words if they say something else.")
        if self.over:
            return f"Voice game: Two Truths and a Lie just ended. Scores: {standings(self.players) or self.score}."
        p = self.current_player()
        who = f" It's {p.name}'s turn." if p is not None and not is_self(p) else ""
        scores = f" Scores: {standings(self.players, 8)}." if self.multi else f" Score: {self.score}."
        opts = " ".join(f"{LETTERS[i]}) {s}" for i, s in enumerate(self.statements) if i not in self.removed)
        return (f"Voice game on: Two Truths and a Lie, turn {self.turn + 1} of {self.total}.{who}{scores} The "
                f"statements: {opts} Their pick is judged automatically: never say which is the lie. If they say "
                "something else, reply in a few words and ask which one is the lie.")

    def card_spec(self) -> dict[str, Any]:
        if self.phase == "setup":
            return self.lobby_spec()
        if self.over and self.multi:
            return self.final_spec({"result": dict(self.result) if self.result else None})
        p = self.current_player()
        title = ("Your turn" if is_self(p) else f"{p.name}'s turn") if p is not None else "Two Truths and a Lie"
        spec: dict[str, Any] = {
            "card": "party", "mode": "play", "title": title, "game": self.id, "session": self.session,
            "kicker": (self.current or {}).get("topic", ""), "prompt": "Which one is the lie?", "sub": "", "big": "",
            "options": list(self.statements) if self.current is not None else [], "letters": True,
            "removed": list(self.removed), "number": min(self.turn + 1, self.total), "total": self.total,
            "status": "Say A, B or C" if not self.over else f"You spotted {self.right_count} of {self.turn}!",
            "result": dict(self.result) if self.result else None, "over": self.over, "score": self.score,
        }
        if self.multi:
            spec["players"] = players_view(self.players, p)
        return spec

    def status(self) -> dict[str, Any]:
        return {**super().status(), "turn": self.turn, "total": self.total, "right": self.right_count}


__all__ = ["POINTS", "TwoTruths", "load"]
