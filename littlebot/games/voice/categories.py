"""Categories: a category and a letter ("a fruit beginning with P!"), name something that fits. Scattergories
by voice, for one person or named players taking turns.

The answer is judged on the robot (assets/games/categories.json, 16 categories with the answers LittleBot knows):

* it has to start with the letter, and not have been said already this game;
* one LittleBot knows for the category: :data:`POINTS`; one from another category ("potato" for a fruit): no,
  "potato's a vegetable!"; anything else that starts with the letter is allowed for :data:`HOUSE_POINTS`
  (house rules: the table can argue about it, the robot keeps the game moving).

A family robot never says or hints a drink for grown-ups (:data:`GROWN_UP`), but it takes "wine" from whoever says it.

A wrong letter or a wrong category is "try again" once; the second miss (or "skip") ends the turn with what
LittleBot would have said. "Hint" gives the first letters of one it knows, for half the points.

Difficulty picks the letter: easy ones have plenty of answers, hard ones only a few ("a sport beginning with Q").
"""

from __future__ import annotations

import re
from typing import Any, ClassVar

from littlebot.games.voice import answers, data
from littlebot.games.voice.base import Reply, sentence, spoken_list
from littlebot.games.voice.party import (
    RIGHT_CALLS,
    PartyGame,
    Player,
    final_words,
    is_self,
    players_view,
    possessive,
    standings,
    turn_call,
)

POINTS = 10
HOUSE_POINTS = 5  # not on LittleBot's list, but it starts with the letter
SOLO_TURNS = 8
MAX_TRIES = 2
MAX_WORDS = 4  # an answer is a few words; more is chat (for the AI)
LEVELS = ("easy", "medium", "hard")
_NOT_ANSWER = re.compile(r"^(?:what|why|how|who|where|when|can you|could you|do you|is it|are you|wait|hold on|"
                         r"let me think|hmm+|um+|uh+|oh|ok|okay|yes|yeah|no|nope|thats|this is|i dont|i cant|"
                         r"good one|nice|cool|wow|haha|lol)\b")
# On LittleBot's list, so a grown-up's answer counts, but never what LittleBot itself says or hints: small children
# play along.
GROWN_UP = frozenset("beer champagne cider cocktail gin mojito rum sangria tequila vodka whisky wine".split()) | {
    "pina colada"}
HOUSE = ("Not on my list, but I'll allow it!", "Hmm, not one I know, but I'll allow it!",
         "Ooh, creative! I'll allow it.")


def load() -> list[dict[str, Any]]:
    out = []
    for c in data.items("categories", "categories"):
        words = [answers.core(w) for w in c.get("words") or [] if isinstance(w, str)]
        words = [w for w in words if w]
        if c.get("id") and c.get("say") and words:
            out.append({"id": str(c["id"]), "say": str(c["say"]), "label": str(c.get("label") or c["id"]),
                        "words": words})
    return out


def letters_for(cat: dict[str, Any], level: str, used: set[str]) -> list[str]:
    """The letters a category can be played on at a level: easy has six or more answers LittleBot knows, medium
    three or more, hard two to five. Drinks for grown-ups don't count: a letter must have answers a child knows."""
    counts: dict[str, int] = {}
    for w in cat["words"]:
        if w in used or w in GROWN_UP or not w[:1].isalpha():
            continue
        counts[w[0]] = counts.get(w[0], 0) + 1
    want = {"easy": (6, 999), "medium": (3, 999), "hard": (2, 5)}.get(level, (3, 999))
    fit = [k for k, n in counts.items() if want[0] <= n <= want[1]]
    return sorted(fit or [k for k, n in counts.items() if n >= 2] or list(counts))


class Categories(PartyGame):
    id: ClassVar[str] = "categories"
    title: ClassVar[str] = "Categories"
    card_kind: ClassVar[str] = "party"
    party_title: ClassVar[str] = "Categories"
    has_levels: ClassVar[bool] = True
    lobby_hint: ClassVar[str] = "Say easy or hard for easier or trickier letters."

    def __init__(self, *, turns: int = SOLO_TURNS, **kw: Any) -> None:
        super().__init__(**kw)
        self.level = self.difficulty if self.difficulty in LEVELS else "medium"
        self.total = max(1, min(30, int(turns or SOLO_TURNS)))
        self.cats: list[dict[str, Any]] = []
        self.deck: list[dict[str, Any]] = []
        self.cat: dict[str, Any] | None = None
        self.letter = ""
        self.turn = 0  # turns played (the current one is turn + 1)
        self.tries = 0
        self.hinted = False
        self.used: set[str] = set()  # answers said this game
        self.result: dict[str, Any] | None = None
        self.call = ""

    # ------------------------------------------------------------ turns
    async def _begin_play(self) -> Reply:
        if len(self.players) == 1:
            self.players = []
        if self.multi:
            self.total = self.rounds * len(self.players)
        self.cats = load()
        if not self.cats:
            self.state = "over"
            return Reply("Sorry, I can't find my categories right now.", done=True)
        self._new_prompt()
        if self.multi:
            who = spoken_list(["you" if is_self(p) else p.name for p in self.players], "and")
            head = (f"Welcome to Categories! {who[:1].upper() + who[1:]}: {self.rounds} "
                    f"{'round' if self.rounds == 1 else 'rounds'}. I give you a category and a letter, you name "
                    "something that fits. Round 1!")
        else:
            head = (f"Categories! {self.total} turns: I give you a category and a letter, you name something that "
                    "fits.")
        return Reply(f"{head} {self._ask_text()}", sound="notes")

    def _new_prompt(self) -> None:
        if not self.deck:
            self.deck = list(self.cats)
            self.rng.shuffle(self.deck)
        self.cat = self.deck.pop(0)
        letters = letters_for(self.cat, self.level, self.used)
        self.letter = self.rng.choice(letters) if letters else "s"
        self.tries = 0
        self.hinted = False
        p = self.current_player()
        self.call = turn_call(p, self.rng) if p is not None else ""

    def current_player(self) -> Player | None:
        return self.player_for(self.turn) if self.multi and not self.over else None

    def _prompt(self) -> str:
        assert self.cat is not None
        return f"{self.cat['say'][:1].upper() + self.cat['say'][1:]} beginning with {self.letter.upper()}!"

    def _ask_text(self) -> str:
        if self.cat is None:
            return ""
        if self.call:
            return f"{self.call} {self._prompt()}"
        return f"Turn {self.turn + 1}: {self._prompt()}" if self.total > 1 else self._prompt()

    def _then(self, said: str, sound: str | None) -> Reply:
        self.turn += 1
        self.out_of = self.turn
        if self.players:
            self.score = self.top_score()
        if self.turn >= self.total:
            end = self.finish("done")
            return Reply(f"{said} {end}", done=True, sound="tada")
        self._new_prompt()
        banner = self.round_banner(self.turn) if self.multi else ""
        return Reply(f"{said} {banner}{self._ask_text()}", sound=sound)

    def _points(self, n: int) -> None:
        p = self.current_player()
        n = n // 2 if self.hinted else n
        if p is None:
            self.right(n)
        else:
            p.scored(n)
            self.turns += 1

    def _miss(self) -> None:
        p = self.current_player()
        if p is None:
            self.wrong()
        else:
            p.scored(0, right=False)
            self.turns += 1

    def _examples(self) -> list[str]:
        assert self.cat is not None
        known = [w for w in self.cat["words"] if w.startswith(self.letter) and w not in self.used
                 and w not in GROWN_UP]
        self.rng.shuffle(known)
        return known[:2]

    # ------------------------------------------------------------ moves
    def move(self, text: str) -> Reply | None:
        cat = self.cat
        if cat is None:
            return None
        norm = answers.strip_filler(answers.normalize(text))
        said = answers.core(text)
        if not said or len(said.split()) > MAX_WORDS or _NOT_ANSWER.match(norm) or len(said.replace(" ", "")) < 2:
            return None
        said = re.sub(r"^(?:some|a|an|the)\s+", "", said)
        known = _find(said, cat["words"])
        if known is None and answers.is_request(text):
            return None  # ("play baby shark" is no toy beginning with P)
        word = known or said
        if word in self.used or (known is None and any(answers.close(said, u) for u in self.used)):
            return Reply(f"{_cap(word)}'s been said already! Another one?")
        other = None if known is not None else next((c for c in self.cats if c is not cat and _find(said, c["words"])),
                                                    None)
        starts = word[:1] == self.letter
        if known is not None and starts:
            self.used.add(word)
            pts = POINTS // 2 if self.hinted else POINTS
            self._points(POINTS)
            self.result = {"id": self.turn + 1, "head": self.rng.choice(RIGHT_CALLS).rstrip("!"),
                           "text": _cap(word), "right": True}
            who = self._who_scores(pts)
            return self._then(f"{_cap(word)}! {self.rng.choice(RIGHT_CALLS)}{who}", "success")
        if known is None and other is None and starts:
            if not word.replace(" ", "").isalpha():
                return None
            self.used.add(word)
            self._points(HOUSE_POINTS)
            pts = HOUSE_POINTS // 2 if self.hinted else HOUSE_POINTS
            self.result = {"id": self.turn + 1, "head": "Allowed!", "text": _cap(word), "right": True}
            return self._then(f"{_cap(word)}? {self.rng.choice(HOUSE)} {pts} points.", "pop")
        if known is None and other is None:  # a wrong letter and not a word LittleBot knows: chat, or a slip
            if len(said.split()) > 2:
                return None
            why = f"That starts with {word[:1].upper()}, not {self.letter.upper()}!"
        elif other is not None and starts:
            why = f"Hmm, {word} is {other['say']}, not {cat['say']}!"
        else:
            why = f"{_cap(word)} doesn't start with {self.letter.upper()}!"
        self.tries += 1
        if self.tries < MAX_TRIES:
            return Reply(f"{why} One more try: {self._prompt()}")
        return self._out_of_tries(why)

    def _who_scores(self, pts: int) -> str:
        p = self.current_player()
        if p is None:
            return f" {pts} points."
        return f" {pts} points for {'you' if is_self(p) else p.name}."

    def _out_of_tries(self, why: str) -> Reply:
        self._miss()
        ex = self._examples()
        tail = f" I'd have said {spoken_list(ex)}." if ex else ""
        self.result = {"id": self.turn + 1, "head": "I'd have said:", "text": spoken_list([_cap(e) for e in ex]),
                       "right": False}
        return self._then(f"{why}{tail}", "uhoh")

    def hint(self) -> Reply:
        if self.cat is None or self.phase != "play":
            return self._out(Reply("No turn right now."), remember=False)
        ex = self._examples()
        if not ex:
            return self._out(Reply("I'm stumped too! Anything that starts with the letter counts."), remember=False)
        self.hinted = True
        w = ex[0]
        start = "-".join(w[:2].upper()) if len(w) > 3 else w[:1].upper()
        return self._out(Reply(f"Here's a start: {start}... {len(w.replace(' ', ''))} letters. Half points now!"),
                         remember=False)

    def skip(self) -> Reply:
        if self.cat is None or self.phase != "play":
            return self._out(Reply("No turn right now."), remember=False)
        return self._out(self._out_of_tries("Pass!"))

    def repeat(self) -> str:
        if self.phase == "setup":
            return self.lobby_words()
        return self._ask_text() if self.cat is not None and not self.over else super().repeat()

    def score_line(self) -> str:
        if self.multi:
            return f"{standings(self.players)}."
        return f"You have {self.score} points after {self.turn} {'turn' if self.turn == 1 else 'turns'}."

    # ------------------------------------------------------------ the setup and the end
    def _apply_more(self, setup: Any) -> list[str]:
        if setup.level:
            from littlebot.games.voice.trivia import shifted  # noqa: PLC0415

            self.level = shifted(self.level, setup.level)
            return [{"easy": "Easy letters it is!", "hard": "Hard letters, ooh!"}.get(self.level, "Medium letters.")]
        return []

    def settings_words(self) -> str:
        return sentence(f"{self.rounds} {'round' if self.rounds == 1 else 'rounds'}, {self.level} letters")

    def settings_chips(self) -> list[str]:
        return [f"{self.rounds} {'round' if self.rounds == 1 else 'rounds'}", f"{self.level.capitalize()} letters"]

    def summary(self) -> str:
        if self.phase == "setup" or self.turns == 0:
            return "Okay, maybe another time!"
        if self.multi:
            words = final_words(self.players)
            return f"Okay, we'll stop there! {words}" if self.end_reason == "stopped" else \
                f"That's the game! {words} Want another round?"
        head = "Okay, we'll stop there." if self.end_reason == "stopped" else "That's all the turns!"
        tail = "" if self.end_reason == "stopped" else " Want another round?"
        return f"{head} You scored {self.score} points.{self.best_line()}{tail}"

    def record_detail(self) -> Any:
        return {"level": self.level, **super().record_detail()}

    def describe(self) -> str:
        if self.phase == "setup":
            return (f"Voice game: Categories is being set up. Players: "
                    f"{', '.join(p.name for p in self.players) or 'nobody yet'}. Names, rounds, easy or hard and "
                    "\"start\" are understood automatically; help them in a few words if they say something else.")
        if self.over:
            return f"Voice game: Categories just ended. Scores: {standings(self.players) or self.score}."
        p = self.current_player()
        who = f" It's {possessive(p) if p is not None else 'your'} turn."
        scores = f" Scores: {standings(self.players, 8)}." if self.multi else f" Score: {self.score}."
        return (f"Voice game on: Categories, turn {self.turn + 1} of {self.total}.{who}{scores} Prompt: "
                f"{self._prompt() if self.cat else ''} Answers are judged automatically; never suggest an answer. "
                "If they say something else, reply in a few words and repeat the prompt.")

    def card_spec(self) -> dict[str, Any]:
        if self.phase == "setup":
            return self.lobby_spec()
        if self.over and self.multi:
            return self.final_spec({"result": dict(self.result) if self.result else None})
        p = self.current_player()
        title = f"{possessive(p)[:1].upper() + possessive(p)[1:]} turn" if p is not None else "Categories"
        spec: dict[str, Any] = {
            "card": "party", "mode": "play", "title": title, "game": self.id, "session": self.session,
            "kicker": "Categories", "prompt": (self.cat["say"][:1].upper() + self.cat["say"][1:]) if self.cat else "",
            "sub": f"beginning with {self.letter.upper()}" if self.cat else "", "big": self.letter.upper(),
            "options": [], "number": min(self.turn + 1, self.total), "total": self.total,
            "status": "Say your answer, \"hint\" or \"skip\"" if not self.over else f"{self.score} points!",
            "result": dict(self.result) if self.result else None, "over": self.over, "score": self.score,
        }
        if self.multi:
            spec["players"] = players_view(self.players, p)
        return spec

    def status(self) -> dict[str, Any]:
        return {**super().status(), "turn": self.turn, "total": self.total, "letter": self.letter,
                "category": self.cat["id"] if self.cat else "", "level": self.level}


def _find(said: str, words: list[str]) -> str | None:
    """The word in ``words`` that ``said`` is (give or take a slip or a plural), or None."""
    if said in words:
        return said
    for w in words:
        # ("bear" is not taken for beer, only "beers" is: LittleBot doesn't bring up the drinks for grown-ups)
        if answers.close(said, w) and said[:1] == w[:1] and (w not in GROWN_UP or said.startswith(w[:-1])):
            return w
    return None


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


__all__ = ["Categories", "GROWN_UP", "HOUSE_POINTS", "POINTS", "letters_for", "load"]
