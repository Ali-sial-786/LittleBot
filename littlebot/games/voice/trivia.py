"""Trivia: multiple-choice questions, A to D, judged instantly; one person, or a party of named players.

**Questions** come from the text model in ONE structured call per topic and level (``ask_json``: question, four
options, answer_index, fact) when the skill hands the game a ``model`` (``voice_games.use_model_questions``,
Claude set up, cloud allowed), else from the offline bank (assets/games/trivia.json, 200+ checked questions in
:data:`CATEGORIES`). The game never waits long for the model: a built-in category starts with a bank question if
the batch isn't back within :data:`QUICK_WAIT` seconds and switches to the model's questions as soon as they
arrive; a free topic ("quiz me on dinosaurs", "90s music": no bank for it) waits up to :data:`MODEL_TIMEOUT`, and
without the model falls back to the bank (a category named in it, like music, else a mix). Questions asked lately
are remembered (``voice_game_seen``) and not asked again soon, by the bank or the model.

**One person** ("let's play trivia"): ``voice_games.trivia_questions`` questions on one topic (or a few:
"science and history trivia"). 10 points a right answer, +5 from the third right answer in a row (the streak
bonus), half points after a fifty-fifty hint.

**A party** (littlebot/games/voice/party.py): named players take turns, each round everyone gets a question, by
name ("Sara, you're up! Movies: ..."). Each player can have their own topics and difficulty ("give Sara movies",
"Dad gets easy sports"); otherwise the game's are used. A wrong answer can be **stolen** by the next player for
:data:`STEAL_POINTS` (``voice_games.trivia_steals``). The scores are read out between rounds, the card shows
them all the time, and the end crowns the winner. "Trivia night" (or a start with names) sets it up; the lobby
takes the setup by voice, then "start".

The result (points, right answers, best streak; with players, the winner and everyone's points) is saved when the
game ends.
"""

from __future__ import annotations

import re
import asyncio
import json
import logging
from collections import Counter
from dataclasses import dataclass, field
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
    possessive,
    standings,
    turn_call,
)

log = logging.getLogger("littlebot.games.voice")

CATEGORIES = ("general", "history", "geography", "science", "space", "nature", "movies", "tv", "music", "sports",
              "food", "literature", "art", "tech", "pop_culture", "nostalgia", "mythology", "words", "brands", "cars",
              "holidays", "canada")
LABELS = {"general": "General knowledge", "history": "History", "geography": "Geography", "science": "Science",
          "space": "Space", "nature": "Nature & animals", "movies": "Movies", "tv": "TV", "music": "Music",
          "sports": "Sports", "food": "Food & drink", "literature": "Books", "art": "Art", "tech": "Tech",
          "pop_culture": "Pop culture", "nostalgia": "80s, 90s & 2000s", "mythology": "Mythology",
          "words": "Words & language", "brands": "Brands & business", "cars": "Cars", "holidays": "Holidays",
          "canada": "Canada", "mixed": "Mixed"}
# What the model is asked to write for each category (the label alone is too vague for some).
MODEL_TOPICS = {
    "general": "general knowledge", "nature": "nature and animals", "tv": "television shows",
    "literature": "books, authors and literature", "art": "art, painters and famous artworks",
    "pop_culture": "pop culture: celebrities, viral moments, games and fashion of the last 40 years",
    "nostalgia": "80s, 90s and 2000s nostalgia: toys, TV, music, games and gadgets of those decades",
    "mythology": "Greek, Roman and Norse mythology", "words": "words, language, spelling and word origins",
    "brands": "brands, logos, slogans and famous companies", "cars": "cars and motoring",
    "holidays": "holidays and celebrations around the world", "canada": "Canada",
    "food": "food and drink",
}
TOPIC_ALIASES = {
    "general knowledge": "general", "anything": "mixed", "everything": "mixed", "random": "mixed", "mix": "mixed",
    "mixed": "mixed", "all": "mixed", "any": "mixed", "a mix": "mixed", "whatever": "mixed", "surprise me": "mixed",
    "mixed bag": "mixed", "a bit of everything": "mixed", "all sorts": "mixed", "general": "general",
    "film": "movies", "films": "movies", "movie": "movies", "cinema": "movies", "disney": "movies",
    "hollywood": "movies", "the movies": "movies",
    "sport": "sports", "athletics": "sports", "olympics": "sports", "football": "sports", "hockey": "sports",
    "technology": "tech", "computers": "tech", "computer": "tech", "computing": "tech", "internet": "tech",
    "gadgets": "tech", "video games": "tech", "science and tech": "tech",
    "canadian": "canada", "oh canada": "canada", "canadian history": "canada",
    "geo": "geography", "countries": "geography", "capitals": "geography", "world": "geography",
    "places": "geography", "maps": "geography", "flags": "geography", "capital cities": "geography",
    "cooking": "food", "food and drink": "food", "foods": "food", "drink": "food", "drinks": "food",
    "food and drinks": "food", "cuisine": "food",
    "songs": "music", "musicians": "music", "bands": "music", "pop music": "music", "singers": "music",
    "sciences": "science", "the past": "history", "historical": "history", "world history": "history",
    "tv": "tv", "television": "tv", "tv shows": "tv", "telly": "tv", "sitcoms": "tv", "shows": "tv",
    "tv and movies": "tv", "cartoons": "tv",
    "animals": "nature", "animal": "nature", "wildlife": "nature", "plants": "nature", "birds": "nature",
    "nature and animals": "nature", "the natural world": "nature",
    "astronomy": "space", "planets": "space", "solar system": "space", "the solar system": "space",
    "outer space": "space", "stars": "space", "the universe": "space",
    "books": "literature", "book": "literature", "reading": "literature", "authors": "literature",
    "novels": "literature", "poetry": "literature", "writers": "literature", "literature": "literature",
    "art": "art", "artists": "art", "painting": "art", "paintings": "art", "art history": "art",
    "famous paintings": "art",
    "pop culture": "pop_culture", "celebrities": "pop_culture", "celebs": "pop_culture", "celebrity": "pop_culture",
    "popular culture": "pop_culture", "memes": "pop_culture", "pop_culture": "pop_culture",
    "nostalgia": "nostalgia", "retro": "nostalgia", "80s": "nostalgia", "90s": "nostalgia", "2000s": "nostalgia",
    "eighties": "nostalgia", "nineties": "nostalgia", "the eighties": "nostalgia", "the nineties": "nostalgia",
    "throwback": "nostalgia", "throwbacks": "nostalgia", "the 80s": "nostalgia", "the 90s": "nostalgia",
    "the 2000s": "nostalgia", "80s and 90s": "nostalgia", "90s and 2000s": "nostalgia", "decades": "nostalgia",
    "myths": "mythology", "myth": "mythology", "greek mythology": "mythology", "legends": "mythology",
    "gods": "mythology", "myths and legends": "mythology", "greek myths": "mythology",
    "language": "words", "languages": "words", "words": "words", "english": "words", "grammar": "words",
    "spelling": "words", "vocabulary": "words", "word origins": "words", "word": "words",
    "business": "brands", "brands": "brands", "logos": "brands", "companies": "brands", "slogans": "brands",
    "advertising": "brands", "ads": "brands", "brand": "brands",
    "car": "cars", "automobiles": "cars", "motoring": "cars", "motor": "cars", "cars": "cars",
    "christmas": "holidays", "halloween": "holidays", "festivals": "holidays", "celebrations": "holidays",
    "holiday": "holidays", "holidays": "holidays", "traditions": "holidays",
}
LEVELS = ("easy", "medium", "hard")
LEVEL_ALIASES = {"simple": "easy", "kids": "easy", "beginner": "easy", "normal": "medium", "regular": "medium",
                 "average": "medium", "difficult": "hard", "tough": "hard", "expert": "hard", "challenging": "hard",
                 "tricky": "hard"}
LETTERS = "ABCD"
POINTS = 10
STREAK_BONUS = 5  # from the third right answer in a row
STEAL_POINTS = 5  # the next player answers a missed question
QUICK_WAIT = 1.5  # s a built-in category waits for the model's questions before starting with a bank one
MODEL_TIMEOUT = 6.0  # s for the model's whole round
MAX_AVOID = 40  # recently asked questions shown to the model ("don't repeat these")
_NOT_TOPIC_WORDS = frozenset("it that this a an the some me you us them him her one ones yes no ok okay what".split())

PRAISE = ("Yes!", "Correct!", "That's right!", "You got it!", "Nailed it!", "Spot on!")
OOPS = ("Not quite:", "Nope:", "Close, but no:", "Sorry,", "Not this time:")

SYSTEM = (
    "You write trivia questions for LittleBot, a friendly home robot that hosts a spoken quiz for a family or a "
    "group of grown-up friends. Everything is read aloud: each question under 20 words, each option one to four "
    "words, no 'all of the above', no trick wording, no questions that depend on today's date or on recent events. "
    "Exactly one option is right. Only use facts that are well established and that you are certain of; if "
    "unsure, pick another question. The four options are distinct and plausible. 'fact' is one fun, accurate "
    "sentence under 20 words that adds something new. Difficulty: easy is what most people know, medium needs a "
    "bit of general knowledge, hard is for keen quiz fans. Family friendly: no violence, gore, crime, politics or "
    "scary topics. Vary the questions and don't repeat any listed under 'avoid'.")

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "answer_index": {"type": "integer"},
                    "fact": {"type": "string"},
                },
                "required": ["question", "options", "answer_index", "fact"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["questions"],
    "additionalProperties": False,
}


@dataclass
class Question:
    text: str
    options: list[str]  # in the order they are read out
    answer: int
    fact: str = ""
    category: str = ""
    difficulty: str = ""
    source: str = "bank"  # bank | model
    key: str = field(default="")

    def __post_init__(self) -> None:
        if not self.key:
            self.key = data.key_of(self.text)

    @property
    def right_text(self) -> str:
        return self.options[self.answer]


def pick_topic(topic: Any) -> str:
    """A category id, "mixed", or the free topic itself (lower case, tidy) for the model."""
    t = answers.normalize(topic)
    t = answers.strip_article(t)
    for suffix in (" questions", " trivia", " quiz", " stuff", " facts", " category", " topic"):
        if t.endswith(suffix):
            t = t[: -len(suffix)].strip()
    if not t or t in ("trivia", "quiz", "questions"):
        return "mixed"
    if t in CATEGORIES:
        return t
    if t in TOPIC_ALIASES:
        return TOPIC_ALIASES[t]
    if t.endswith("s") and t[:-1] in CATEGORIES:
        return t[:-1]
    if t + "s" in CATEGORIES:
        return t + "s"
    return t[:40]


def pick_topics(topic: Any) -> list[str]:
    """One topic or several ("science and history", "movies, music or tv"): known categories, or one free topic."""
    if isinstance(topic, (list, tuple)):
        out = [pick_topic(t) for t in topic if answers.normalize(t)]
        return list(dict.fromkeys(out)) or ["mixed"]
    whole = pick_topic(topic)
    if whole in CATEGORIES or whole == "mixed":
        return [whole]
    parts = [p for p in answers.normalize(topic).replace(" or ", " and ").split(" and ") if p.strip()]
    picked: list[str] = []
    for p in parts:
        got = _known_run(p)  # "movies music" (the commas lost): movies, music
        if got is None:
            return [whole]
        picked.extend(got)
    return list(dict.fromkeys(picked)) if picked else [whole]


def _known_run(words: str) -> list[str] | None:
    """Categories said one after another with nothing between ("movies music", "pop culture tv"), or None."""
    ws = words.split()
    out: list[str] = []
    i = 0
    while i < len(ws):
        for size in (3, 2, 1):
            t = pick_topic(" ".join(ws[i:i + size])) if i + size <= len(ws) else ""
            if t in CATEGORIES:
                out.append(t)
                i += size
                break
        else:
            return None
    return out or None


def known_topic(phrase: str, explicit: bool) -> list[str] | None:
    """For the setup words (littlebot/games/voice/party.py): the topic(s) a phrase names, a free one only when
    ``explicit`` ("give Sara dinosaurs"), else None."""
    t = answers.normalize(phrase)
    if not t or len(t) > 40:
        return None
    got = pick_topics(t)
    if all(x in CATEGORIES or x == "mixed" for x in got):
        return got
    if not explicit:
        return None
    words = [w for w in t.split() if w not in _NOT_TOPIC_WORDS]
    if not words or len(words) > 4 or not any(len(w) >= 3 for w in words):
        return None
    return [pick_topic(t)]


def fallback_category(topic: str) -> str:
    """The bank category for a free topic: one it names ("90s music" -> music, "marvel movies" -> movies), else a
    mix."""
    words = answers.normalize(topic).split()
    for i in range(len(words) - 1, -1, -1):
        for size in (2, 1):
            if i - size + 1 < 0:
                continue
            t = pick_topic(" ".join(words[i - size + 1:i + 1]))
            if t in CATEGORIES:
                return t
    return "mixed"


def pick_level(level: Any) -> str:
    t = answers.normalize(level)
    if t in LEVELS:
        return t
    return LEVEL_ALIASES.get(t, "medium")


def shifted(level: str, change: str) -> str:
    """ "harder" / "easier" from ``level``; a plain level as it is."""
    i = LEVELS.index(level) if level in LEVELS else 1
    if change == "harder":
        return LEVELS[min(2, i + 1)]
    if change == "easier":
        return LEVELS[max(0, i - 1)]
    return pick_level(change)


def topic_label(topic: str) -> str:
    return LABELS.get(topic, topic[:1].upper() + topic[1:])


def topics_label(topics: list[str]) -> str:
    return " & ".join(topic_label(t) for t in topics) if topics else "Mixed"


def bank() -> list[Question]:
    """The offline bank (options not shuffled yet: the right one first)."""
    out = []
    for q in data.items("trivia", "questions"):
        text, right, wrong = str(q.get("q") or "").strip(), str(q.get("a") or "").strip(), q.get("wrong")
        if not text or not right or not isinstance(wrong, list) or len(wrong) != 3:
            continue
        out.append(Question(text, [right, *[str(w) for w in wrong]], 0, str(q.get("fact") or ""),
                            str(q.get("cat") or "general"), str(q.get("lvl") or "medium")))
    return out


def clean_model_questions(raw: Any, *, topic: str, level: str) -> list[Question]:
    """The model's questions that are fit to read out: four distinct short options, a valid answer, family
    friendly (littlebot/safety/content.py). Anything else is dropped."""
    items = raw.get("questions") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    try:
        from littlebot.safety.content import find_blocked  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        def find_blocked(_text: str) -> list[str]:
            return []
    out: list[Question] = []
    for it in items[:40]:
        if not isinstance(it, dict):
            continue
        text = " ".join(str(it.get("question") or "").split())
        opts = it.get("options")
        idx = it.get("answer_index")
        fact = " ".join(str(it.get("fact") or "").split())
        if not (8 <= len(text) <= 200) or not isinstance(opts, list) or len(opts) != 4:
            continue
        if not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < 4:
            continue
        opts = [" ".join(str(o or "").split()).rstrip(".") for o in opts]
        if any(not o or len(o) > 60 for o in opts) or len({answers.core(o) for o in opts}) != 4:
            continue
        if len(fact) > 200:
            fact = ""
        if find_blocked(" ".join([text, *opts, fact])):
            continue
        out.append(Question(text, opts, idx, fact, topic, level, source="model"))
    return out


class _Pool:
    """The questions on one topic at one level: the model's once they're back, else the bank's."""

    def __init__(self, topic: str, level: str, bank_qs: list[Question]) -> None:
        self.topic = topic
        self.level = level
        self.free = topic not in CATEGORIES and topic != "mixed"
        self.bank = bank_qs
        self.model_qs: list[Question] = []
        self.fetch: asyncio.Future[list[Question]] | None = None
        self.got_model = False


class Trivia(PartyGame):
    id: ClassVar[str] = "trivia"
    title: ClassVar[str] = "Trivia"
    card_kind: ClassVar[str] = "quiz"
    party_title: ClassVar[str] = "Trivia Night"
    has_levels: ClassVar[bool] = True
    has_topics: ClassVar[bool] = True
    lobby_hint: ClassVar[str] = ("Pick topics, like \"science and history\", a difficulty, or one each: \"give Sara "
                                 "movies, Dad gets easy sports\".")

    def __init__(self, *, model: Any = None, questions: int = 10, quick_wait: float = QUICK_WAIT,
                 model_timeout: float = MODEL_TIMEOUT, topics: list[str] | None = None, steals: bool = True,
                 **kw: Any) -> None:
        super().__init__(**kw)
        self.topics = pick_topics(topics if topics else self.topic)
        self.level = pick_level(self.difficulty)
        self.total = max(3, min(30, int(questions or 10)))
        self.model = model
        self.quick_wait = quick_wait
        self.model_timeout = model_timeout
        self.steals = bool(steals)
        self.asked: list[Question] = []
        self.current: Question | None = None
        self.right_count = 0
        self.removed: list[int] = []  # options taken away (the fifty-fifty, a missed pick before a steal)
        self.reveal: dict[str, Any] | None = None  # the last answer, for the card's flash
        self.stealer: Player | None = None  # the player answering a missed question
        self.call = ""  # how the current player was called ("Sara, you're up!")
        self._last_wrong: dict[str, Any] | None = None  # the answer just marked wrong (_misheard)
        self._pools: dict[tuple[str, str], _Pool] = {}
        self._asked_keys: set[str] = set()
        self._seen_list: list[tuple[str, str]] | None = None
        self.used_model = False

    # ------------------------------------------------------------ what's asked
    @property
    def category(self) -> str:
        """The game's topic: the one topic, or "mixed" for several."""
        return self.topics[0] if len(self.topics) == 1 else "mixed"

    @property
    def free_topic(self) -> bool:
        return self.category not in CATEGORIES and self.category != "mixed"

    def _topic_for(self, turn: int, p: Player | None) -> str:
        if p is not None and p.topics:
            return p.topics[p.asked % len(p.topics)]
        return self.topics[turn % len(self.topics)]

    def _level_for(self, p: Player | None) -> str:
        return p.level if p is not None and p.level else self.level

    def _wanted(self, start: int = 0) -> Counter[tuple[str, str]]:
        """How many questions each (topic, level) will need from turn ``start`` to the end."""
        want: Counter[tuple[str, str]] = Counter()
        asked = {id(p): p.asked for p in self.players}
        for turn in range(start, self.total):
            p = self.player_for(turn) if self.multi else None
            if p is not None:
                topic = p.topics[asked[id(p)] % len(p.topics)] if p.topics else self.topics[turn % len(self.topics)]
                asked[id(p)] += 1
            else:
                topic = self.topics[turn % len(self.topics)]
            want[(topic, self._level_for(p))] += 1
        return want

    # ------------------------------------------------------------ questions
    def _seen(self) -> list[tuple[str, str]]:
        if self._seen_list is None:
            try:
                self._seen_list = self.store.seen(self.id) if self.store is not None else []
            except Exception:  # noqa: BLE001
                self._seen_list = []
        return self._seen_list

    def _bank_pool(self, topic: str, level: str) -> list[Question]:
        seen_keys = {k for k, _ in self._seen()}
        cat = topic if topic in CATEGORIES else (fallback_category(topic) if topic != "mixed" else "mixed")
        pool = bank()
        if cat in CATEGORIES:
            pool = [q for q in pool if q.category == cat] or pool
        level_rank = {lv: i for i, lv in enumerate(LEVELS)}
        want = level_rank.get(level, 1)
        self.rng.shuffle(pool)
        # unseen first, then the ones asked longest ago; the asked level first, then its neighbours
        pool.sort(key=lambda q: (q.key in seen_keys, abs(level_rank.get(q.difficulty, 1) - want)))
        return pool

    def _pool(self, topic: str, level: str, *, count: int = 0) -> _Pool:
        key = (topic, level)
        pool = self._pools.get(key)
        if pool is None:
            pool = _Pool(topic, level, self._bank_pool(topic, level))
            self._pools[key] = pool
            if self.model is not None and count > 0:
                try:
                    pool.fetch = asyncio.ensure_future(self._ask_model(pool, count))
                except RuntimeError:  # no loop running (a test calling a game directly)
                    pool.fetch = None
        return pool

    async def _ask_model(self, pool: _Pool, count: int) -> list[Question]:
        topic = pool.topic if pool.free else MODEL_TOPICS.get(pool.topic, LABELS.get(pool.topic, pool.topic))
        if pool.topic == "mixed":
            topic = ("a mix of general knowledge, history, geography, science, nature, movies, TV, music, sports and "
                     "food")
        count = max(1, min(30, count))
        avoid = [t for _, t in self._seen() if t]
        user = json.dumps({"topic": topic, "difficulty": pool.level, "count": count, "avoid": avoid[:MAX_AVOID]},
                          ensure_ascii=False)
        raw = await self.model.ask_json(system=SYSTEM, user=user, schema=SCHEMA, timeout=self.model_timeout,
                                        max_tokens=min(4096, 250 + 130 * count))
        qs = clean_model_questions(raw, topic=pool.topic, level=pool.level)
        log.info("trivia: the model wrote %d usable %s questions of %d asked", len(qs), pool.level, count)
        return qs

    def _take_model(self, pool: _Pool) -> None:
        """Move the model's questions in once they're back (never blocks)."""
        task = pool.fetch
        if task is None or not task.done():
            return
        pool.fetch = None
        try:
            qs = task.result()
        except asyncio.CancelledError:
            return
        except Exception as e:  # noqa: BLE001 - offline, slow, refused: the bank carries on
            log.info("trivia: no model questions (%s)", getattr(e, "kind", type(e).__name__))
            return
        asked = {answers.core(q.text) for q in self.asked} | {answers.core(q.right_text) for q in self.asked}
        seen = {k for k, _ in self._seen()}
        pool.model_qs = [q for q in qs if answers.core(q.text) not in asked and q.key not in seen] or \
            [q for q in qs if answers.core(q.text) not in asked]
        pool.got_model = pool.got_model or bool(pool.model_qs)
        self.used_model = self.used_model or bool(pool.model_qs)

    def _next(self, topic: str, level: str) -> Question | None:
        pool = self._pool(topic, level, count=max(3, self.total - len(self.asked)))
        self._take_model(pool)
        q = None
        for source in (pool.model_qs, pool.bank, self._pool("mixed", level).bank):
            while source and q is None:
                cand = source.pop(0)
                if cand.key not in self._asked_keys:
                    q = cand
            if q is not None:
                break
        if q is None:
            return None
        if q.source == "bank":  # the bank lists the right answer first: shuffle (the model's order is random)
            order = list(range(4))
            self.rng.shuffle(order)
            q = Question(q.text, [q.options[i] for i in order], order.index(q.answer), q.fact, q.category,
                         q.difficulty, q.source, q.key)
        return q

    def _cancel_fetches(self) -> None:
        for pool in self._pools.values():
            if pool.fetch is not None and not pool.fetch.done():
                pool.fetch.cancel()
            pool.fetch = None

    # ------------------------------------------------------------ starting
    async def _begin_play(self) -> Reply:
        if len(self.players) == 1:  # one name: a game for one, as usual
            self.players = []
        if self.multi:
            self.total = self.rounds * len(self.players)
        elif self.rounds_said:
            self.total = max(3, min(30, self.rounds))
        want = self._wanted()
        fetches = []
        for (topic, level), n in want.items():
            pool = self._pool(topic, level, count=n)
            if pool.fetch is not None:
                fetches.append(pool.fetch)
        if fetches:
            free = any(p.free for p in self._pools.values())
            wait = self.model_timeout + 0.5 if free else self.quick_wait
            await asyncio.wait(fetches, timeout=wait)
            for pool in list(self._pools.values()):
                self._take_model(pool)
        note = self._fall_back()
        if not self.multi and self.free_topic:  # no bank questions on it: as long as the model's questions
            pool = self._pools.get((self.category, self.level))
            self.total = min(self.total, max(3, len(pool.model_qs) if pool else 0))
        if not self._advance():
            self.state = "over"
            return Reply("Sorry, I can't find my trivia questions right now.", done=True)
        if self.multi:
            return Reply(f"{note}{self._party_intro()} {self._ask_text()}", sound="notes")
        what = topics_label(self.topics) if self.category != "mixed" or len(self.topics) > 1 else ""
        intro = f"{note}Trivia time! {self.total} {what.lower() + ' ' if what else ''}questions" + (
            f", {self.level}" if self.level != "medium" else "") + ". Say A, B, C or D."
        return Reply(f"{intro} {self._ask_text()}", sound="notes")

    def _fall_back(self) -> str:
        """Free topics the model didn't write questions for become a bank category; returns what to say."""
        notes: list[str] = []
        for pool in list(self._pools.values()):
            if not pool.free or pool.model_qs or pool.got_model:
                continue
            if pool.fetch is not None and not pool.fetch.done():
                pool.fetch.cancel()
            pool.fetch = None
            to = fallback_category(pool.topic)
            what = "a mix" if to == "mixed" else topic_label(to).lower()
            owners = [p for p in self.players if pool.topic in p.topics] if self.multi else []
            if pool.topic in self.topics:
                self.topics = [to if t == pool.topic else t for t in self.topics]
                notes.append(f"I don't have {pool.topic} questions handy, so let's do {what}!")
            for p in owners:
                p.topics = [to if t == pool.topic else t for t in p.topics]
                who = "you get" if is_self(p) else f"{p.name} gets"
                notes.append(f"I don't have {pool.topic} questions handy, so {who} {what}!")
        self.topics = list(dict.fromkeys(self.topics))
        return " ".join(dict.fromkeys(notes)) + (" " if notes else "")

    def _party_intro(self) -> str:
        who = spoken_list(["you" if is_self(p) else p.name for p in self.players], "and")
        bits = [f"{self.rounds} {'round' if self.rounds == 1 else 'rounds'}"]
        if self.category != "mixed" or len(self.topics) > 1:
            bits.append(topics_label(self.topics).lower())
        if self.level != "medium":
            bits.append(self.level)
        steal = " Miss one and the next player can steal it!" if self.steals else ""
        return (f"Welcome to Trivia Night! {who[:1].upper() + who[1:]}: {', '.join(bits)}. Answer A, B, C or D."
                f"{steal} Round 1!")

    # ------------------------------------------------------------ turns
    def _advance(self) -> bool:
        """The next question becomes the current one (False: none left or the game is over)."""
        self.removed = []
        self.stealer = None
        if len(self.asked) >= self.total:
            self.current = None
            return False
        turn = len(self.asked)
        p = self.player_for(turn) if self.multi else None
        q = self._next(self._topic_for(turn, p), self._level_for(p))
        if q is None:
            self.current = None
            return False
        self.current = q
        self.asked.append(q)
        self._asked_keys.add(q.key)
        if p is not None:
            p.asked += 1
            self.call = turn_call(p, self.rng)
        if self.store is not None:
            try:
                self.store.mark_seen(self.id, [(q.key, q.text)])
            except Exception:  # noqa: BLE001
                pass
        return True

    @property
    def number(self) -> int:
        return len(self.asked)

    def current_player(self) -> Player | None:
        if not self.multi or self.current is None:
            return None
        return self.player_for(self.number - 1)

    def _next_player(self, p: Player) -> Player:
        i = self.players.index(p) if p in self.players else 0
        return self.players[(i + 1) % len(self.players)]

    def _options_text(self, q: Question) -> str:
        parts = [f"{LETTERS[i]}, {o}" for i, o in enumerate(q.options) if i not in self.removed]
        if len(parts) > 1:
            parts[-1] = "Or " + parts[-1]
        return ". ".join(parts) + "?"

    def _ask_text(self) -> str:
        q = self.current
        if q is None:
            return ""
        if self.stealer is not None:
            return f"{self._steal_call(self.stealer)} {sentence(q.text)} {self._options_text(q)}"
        p = self.current_player()
        if p is not None:
            return f"{self.call} {topic_label(q.category)}: {sentence(q.text)} {self._options_text(q)}"
        label = "Last question" if self.number == self.total else f"Question {self.number}"
        return f"{label}: {sentence(q.text)} {self._options_text(q)}"

    def _steal_call(self, p: Player) -> str:
        who = "You" if is_self(p) else p.name
        return f"{who}, steal it for {STEAL_POINTS} points!"

    # ------------------------------------------------------------ moves
    def move(self, text: str) -> Reply | None:
        q = self.current
        if q is None:
            return None
        fixed = self._misheard(text)
        if fixed is not None:
            return fixed
        i = answers.match_choice(text, q.options)
        if i is None or i in self.removed:
            return None
        return self._answer(i)

    def _misheard(self, text: str) -> Reply | None:
        """ "I said D!" after an answer was marked wrong: speech-to-text mixes up the letters that rhyme (D heard
        as B: "I said D, what the hell?", the owner, 2026-12-10). When what they say they said is the right answer,
        the point is theirs after all; either way the question now waiting is asked again (they talked over it)."""
        last = self._last_wrong
        m = _SAID_CUE.search(answers.normalize(text))
        if last is None or m is None or answers.match_choice(m.group("w"), last["options"]) is None:
            return None
        words = self._fix_last(m.group("w"))
        return Reply(words, sound="success" if words and words.startswith("Sorry") else None) if words else None

    def asking_now(self) -> str:
        return self._ask_text() if self.current is not None and self.phase == "play" else ""

    def _fix_last(self, said: str) -> str | None:
        """The answer just marked wrong is put right: with what they say they said (``said``) when that is the right
        answer, or on their word alone when they don't say (the brain's game_fix)."""
        last = self._last_wrong
        if last is None:
            return None
        claimed = answers.match_choice(said, last["options"]) if said.strip() else last["answer"]
        self._last_wrong = None
        right = LETTERS[last["answer"]]
        if claimed is not None and claimed != last["answer"]:
            return f"I heard {LETTERS[last['chosen']]}, and the answer was {right}. {self._ask_text()}"
        p = last["player"]
        self.right_count += 1
        if p is None:
            self.score += POINTS
            self.streak = last["streak"] + 1
            self.best_streak = max(self.best_streak, self.streak)
        else:
            p.score += POINTS
            p.right += 1
            p.streak = last["streak"] + 1
            p.best_streak = max(p.best_streak, p.streak)
            self.score = self.top_score()
        if self.reveal and self.reveal.get("id") == last["id"]:
            self.reveal = {**self.reveal, "chosen": last["answer"], "right": True}
        return f"Sorry, I misheard you! {right} is right, so that point is yours. {self._ask_text()}"

    def tap(self, index: int) -> Reply | None:
        if self.over or self.phase != "play" or self.current is None or not isinstance(index, int) \
                or not 0 <= index < 4:
            return None
        if index in self.removed:
            return None
        return self._out(self._answer(index))

    def _answer(self, i: int) -> Reply:
        q = self.current
        assert q is not None
        if self.stealer is not None:
            return self._steal_answer(i)
        good = i == q.answer
        letter = LETTERS[q.answer]
        p = self.current_player()
        self._last_wrong = None
        if not good:  # (kept for "I said D!": _misheard)
            self._last_wrong = {"id": self.number, "options": list(q.options), "answer": q.answer, "chosen": i,
                                "player": p, "streak": self.streak if p is None else p.streak}
        if good:
            points = (POINTS // 2 if self.removed else POINTS)
            self.right_count += 1
            if p is None:
                self.right(0)
                streak_n = self.streak
            else:
                p.scored(0)
                self.turns += 1
                streak_n = p.streak
            if streak_n >= 3:
                points += STREAK_BONUS
            if p is None:
                self.score += points
                streak = {3: " Three in a row!", 5: " Five in a row, you're on fire!",
                          7: " Seven straight!", 10: " Ten in a row, incredible!"}.get(streak_n, "")
                said = f"{self.rng.choice(PRAISE)} {q.right_text}.{streak}"
            else:
                p.score += points
                streak = {3: " Three in a row", 5: " Five in a row", 7: " Seven straight"}.get(streak_n, "")
                if streak:
                    streak += " for you!" if is_self(p) else f" for {p.name}!"
                said = f"{self.rng.choice(RIGHT_CALLS)} {q.right_text}.{streak}"
            sound = "success"
        else:
            left = [k for k in range(4) if k not in self.removed and k != i]
            if p is not None:
                p.scored(0, right=False)
                self.turns += 1
                if self.steals and len(left) >= 2:  # the next player may steal it
                    self.removed = sorted({*self.removed, i})
                    self.stealer = self._next_player(p)
                    self._last_wrong = None  # (a steal is on: no going back)
                    return Reply(f"{self.rng.choice(WRONG_CALLS)} Not {LETTERS[i]}. {self._ask_text()}",
                                 sound="uhoh")
                said = f"{self.rng.choice(WRONG_CALLS)} It's {letter}, {q.right_text}."
            else:
                self.wrong()
                said = f"{self.rng.choice(OOPS)} it's {letter}, {q.right_text}."
            sound = "uhoh"
        if q.fact:
            said += f" {sentence(q.fact)}"
        self.reveal = {"id": self.number, "question": q.text, "options": list(q.options), "chosen": i,
                       "answer": q.answer, "right": good}
        return self._then(said, sound)

    def _steal_answer(self, i: int) -> Reply:
        q = self.current
        s = self.stealer
        assert q is not None and s is not None
        good = i == q.answer
        if good:
            s.score += STEAL_POINTS
            s.right += 1
            self.right_count += 1
            who = "you grab" if is_self(s) else f"{s.name} grabs"
            said = f"Stolen! {q.right_text}, and {who} {STEAL_POINTS} points!"
            sound = "success"
        else:
            said = f"No steal! It's {LETTERS[q.answer]}, {q.right_text}."
            sound = "uhoh"
        if q.fact:
            said += f" {sentence(q.fact)}"
        self.reveal = {"id": self.number, "question": q.text, "options": list(q.options), "chosen": i,
                       "answer": q.answer, "right": good}
        return self._then(said, sound)

    def _then(self, said: str, sound: str | None) -> Reply:
        """After an answer (or a skip): the next question, or the end of the game."""
        if self.players:
            self.score = self.top_score()
        if self._advance():
            banner = self.round_banner(self.number - 1) if self.multi else ""
            return Reply(f"{said} {banner}{self._ask_text()}", sound=sound)
        end = self.finish("done")
        won = self.multi or self.right_count * 2 >= self.total
        return Reply(f"{said} {end}", done=True, sound="tada" if won else sound)

    def hint(self) -> Reply:
        q = self.current
        if q is None or self.phase != "play":
            return self._out(Reply("No question right now."), remember=False)
        if self.stealer is not None:
            return self._out(Reply(f"No hints on a steal! {self._options_text(q)}"), remember=False)
        if self.removed:
            left = [i for i in range(4) if i not in self.removed]
            return self._out(Reply(f"That's all the help I've got: {LETTERS[left[0]]} or {LETTERS[left[1]]}?"),
                             remember=False)
        wrong = [i for i in range(4) if i != q.answer]
        self.rng.shuffle(wrong)
        self.removed = sorted(wrong[:2])
        left = [i for i in range(4) if i not in self.removed]
        a, b = left
        return self._out(Reply(f"Fifty-fifty: it's either {LETTERS[a]}, {q.options[a]}, or {LETTERS[b]}, "
                               f"{q.options[b]}."), remember=False)

    def skip(self) -> Reply:
        q = self.current
        if q is None or self.phase != "play":
            return self._out(Reply("No question right now."), remember=False)
        if self.stealer is None:
            p = self.current_player()
            if p is None:
                self.wrong()
            else:
                p.scored(0, right=False)
                self.turns += 1
        self.reveal = {"id": self.number, "question": q.text, "options": list(q.options), "chosen": -1,
                       "answer": q.answer, "right": False}
        head = "No steal!" if self.stealer is not None else "Skipping!"
        return self._out(self._then(f"{head} It was {LETTERS[q.answer]}, {q.right_text}.", None))

    def repeat(self) -> str:
        if self.phase == "setup":
            return self.lobby_words()
        return self._ask_text() if self.current is not None else super().repeat()

    def score_line(self) -> str:
        if self.multi:
            return f"{standings(self.players)}. Question {self.number} of {self.total}."
        done = self.number - (1 if self.current is not None else 0)
        return f"You have {self.score} points: {self.right_count} of {done} right." if done else \
            "No points yet: this is the first question!"

    # ------------------------------------------------------------ the setup
    def _topic_reader(self) -> Any:
        return known_topic

    def _apply_player(self, p: Player, opts: dict[str, Any]) -> list[str]:
        said: list[str] = []
        raw_topics = opts.get("topics") or opts.get("topic") or opts.get("category") or opts.get("categories")
        if raw_topics:
            p.topics = pick_topics(raw_topics)
        raw_level = answers.normalize(opts.get("level") or opts.get("difficulty") or "")
        if raw_level:
            p.level = shifted(p.level or pick_level(getattr(self, "difficulty", "")), raw_level)
        if p.topics or p.level:
            who = "You get" if is_self(p) else f"{p.name} gets"
            what = " ".join(x for x in (p.level if raw_level else "",
                                         topics_label(p.topics).lower() if raw_topics else "") if x)
            said.append(f"{who} {what or 'questions'}{' questions' if raw_level and not raw_topics else ''}!")
        return said

    def _apply_more(self, setup: Any) -> list[str]:
        said: list[str] = []
        if setup.topics:
            self.topics = pick_topics(setup.topics)
            said.append(f"Topics: {topics_label(self.topics).lower()}." if self.category != "mixed" or
                        len(self.topics) > 1 else "A mix of everything!")
        if setup.level:
            self.level = shifted(self.level, setup.level)
            said.append(f"{self.level.capitalize()} it is!")
        for name, opts in setup.per_player.items():
            from littlebot.games.voice.party import find_player  # noqa: PLC0415

            p = find_player(self.players, name)
            if p is not None:
                said.extend(self._apply_player(p, opts))
        return said

    def settings_words(self) -> str:
        bits = [f"{self.rounds} {'round' if self.rounds == 1 else 'rounds'}",
                topics_label(self.topics).lower() if self.category != "mixed" or len(self.topics) > 1 else
                "mixed topics", self.level]
        own = [f"{'You' if is_self(p) else p.name}: {self.player_note(p).lower()}" for p in self.players
               if p.topics or p.level]
        return sentence(", ".join(bits)) + (" " + ". ".join(own) + "." if own else "")

    def settings_chips(self) -> list[str]:
        return [f"{self.rounds} {'round' if self.rounds == 1 else 'rounds'}", topics_label(self.topics),
                self.level.capitalize()]

    def player_note(self, p: Player) -> str:
        if not p.topics and not p.level:
            return ""
        return " · ".join(x for x in (topics_label(p.topics) if p.topics else "", p.level.capitalize()
                                      if p.level else "") if x)

    def players_changed(self) -> None:
        if self.multi:
            self.total = max(self.number + 1, self.rounds * len(self.players))

    # ------------------------------------------------------------ the end
    def summary(self) -> str:
        if self.phase == "setup" or (self.multi and self.turns == 0 and self.end_reason == "stopped"):
            return "Okay, maybe another time!"
        played = self.out_of  # the questions answered or skipped (finish() counts them)
        if self.multi:
            words = final_words(self.players)
            if self.end_reason == "stopped":
                return f"Okay, we'll stop there! {words}"
            return f"That's the game! {words} Want another round?"
        if played == 0:
            return "Okay, no trivia for now."
        if self.end_reason == "stopped":
            head = f"Okay, we'll stop there. You got {self.right_count} of {played} right"
        else:
            head = f"That's the end! You got {self.right_count} out of {played}"
        line = f"{head}, for {self.score} points."
        if self.best_streak >= 3:
            line += f" Best streak: {self.best_streak}."
        line += self.best_line()
        if self.end_reason != "stopped":
            line += " Want another round?"
        return line

    def finish(self, reason: str = "done") -> str:
        if not self.over:
            asked = len(self.asked) - (1 if reason == "stopped" and self.current is not None else 0)
            self.out_of = max(0, asked)
            if self.players:
                self.best_streak = max([self.best_streak, *(p.best_streak for p in self.players)])
            self._cancel_fetches()
        return super().finish(reason)

    def record_detail(self) -> Any:
        return {"topic": self.category if len(self.topics) == 1 else "+".join(self.topics), "level": self.level,
                "right": self.right_count, "model": self.used_model, **super().record_detail()}

    # ------------------------------------------------------------ for the AI and the screen
    def describe(self) -> str:
        cat = topics_label(self.topics) if len(self.topics) > 1 else LABELS.get(self.category, self.category)
        if self.phase == "setup":
            who = ", ".join(f"{p.name}{' (' + self.player_note(p) + ')' if self.player_note(p) else ''}"
                            for p in self.players) or "nobody yet"
            return (f"Voice game: Trivia Night is being set up. Players: {who}. Settings: {self.settings_words()} "
                    "Setup words (names, rounds, topics, difficulty, per player, \"start\") are understood "
                    "automatically; if they say something else, help them in a few words: they can name players, "
                    "rounds, topics or difficulty, give a player their own topic, then say start.")
        if self.over:
            if self.multi:
                return (f"Voice game: Trivia Night just ended: {standings(self.players)}. If they want another, "
                        "call start_voice_game.")
            return (f"Voice game: Trivia just ended: {self.right_count} of {self.out_of} right, {self.score} points. "
                    "If they want another round, call start_voice_game.")
        q = self.current
        if self.multi:
            p = self.current_player()
            r = self.round_of(self.number - 1) if self.number else 1
            head = (f"Voice game on: Trivia Night, round {r} of {self.rounds}, question {self.number} of "
                    f"{self.total}. Scores: {standings(self.players, 8)}.")
            if p is not None:
                head += (f" It's {possessive(p)} turn ({topic_label(q.category) if q else cat}, "
                         f"{self._level_for(p)}).")
            if self.stealer is not None:
                head += f" {self.stealer.name} may steal it for {STEAL_POINTS} points."
        else:
            head = (f"Voice game on: Trivia ({cat}, {self.level}), question {self.number} of {self.total}, "
                    f"{self.score} points ({self.right_count} right, streak {self.streak}).")
        if q is None:
            return head
        opts = " ".join(f"{LETTERS[i]}) {o}" for i, o in enumerate(q.options) if i not in self.removed)
        return (f"{head} Current question: {q.text} Options: {opts}. Their answers (a letter or an option) are "
                "judged automatically before you hear anything, so never judge or give away the answer; if they "
                "say something else, answer in a few words and steer back to the question. They can say hint, "
                "skip, repeat or stop.")

    def card_spec(self) -> dict[str, Any]:
        if self.phase == "setup":
            return self.lobby_spec()
        if self.over and self.multi:
            result = None
            if self.reveal:
                r = self.reveal
                result = {"id": r["id"], "head": "Correct!" if r["right"] else "The answer:",
                          "text": r["options"][r["answer"]], "right": bool(r["right"])}
            return self.final_spec({"result": result, "status": f"{plural_q(self.out_of)} played"})
        q = self.current
        cat = topic_label(q.category) if q is not None else topics_label(self.topics)
        spec: dict[str, Any] = {
            "card": "quiz", "title": "Trivia", "game": self.id, "session": self.session,
            "category": cat if (q is not None and self.multi) or self.category != "mixed" or len(self.topics) > 1
            else "Mixed", "number": self.number, "total": self.total,
            "score": self.score, "right": self.right_count, "streak": self.streak, "over": self.over,
            "question": q.text if q is not None else "", "options": list(q.options) if q is not None else [],
            "removed": list(self.removed), "reveal": dict(self.reveal) if self.reveal else None,
        }
        if self.multi:
            p = self.current_player()
            spec["players"] = players_view(self.players, self.stealer or p)
            spec["turn"] = ("" if p is None else "You" if is_self(p) else p.name)
            spec["steal"] = ("You" if is_self(self.stealer) else self.stealer.name) if self.stealer else ""
            spec["round"] = [self.round_of(max(0, self.number - 1)), self.rounds]
        if self.over:
            spec["final"] = {"right": self.right_count, "total": self.out_of, "points": self.score,
                             "streak": self.best_streak}
        return spec

    def status(self) -> dict[str, Any]:
        return {**super().status(), "number": self.number, "total": self.total, "right": self.right_count,
                "category": self.category, "topics": list(self.topics), "level": self.level,
                "model_questions": self.used_model}


_SAID_CUE = re.compile(r"\b(?:i (?:just )?(?:said|meant|chose|picked|answered|did say|was saying)|my answer was|"
                       r"(?:the )?(?:right |correct )?answer was|it was|i guess(?:ed)?(?: the)?(?: right| correct)?"
                       r"(?: answer)?(?: was)?)\s+(?P<w>.+?)(?:\s+(?:what|not|you|though|actually|so)\b.*)?$")


def plural_q(n: int) -> str:
    return f"{n} question{'s' if n != 1 else ''}"


__all__ = ["CATEGORIES", "LABELS", "Question", "SCHEMA", "STEAL_POINTS", "SYSTEM", "Trivia", "bank",
           "clean_model_questions", "fallback_category", "known_topic", "pick_level", "pick_topic", "pick_topics",
           "shifted", "topic_label", "topics_label"]
