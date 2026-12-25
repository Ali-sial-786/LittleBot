"""Party play for the voice games: named players taking turns, a setup said out loud, and a game host's words.

* :class:`Player` - a name and how their game is going (points, right answers, streak), plus their own trivia
  topics and difficulty when they have some ("give Sara movies", "Dad gets easy questions").
* :func:`parse_setup` - the setup, understood on the robot like the answers (no model wait): "Ali, Sara and Dad
  are playing", "add Mom", "Dad's out", "three rounds", "hard", "categories are science and history", "give Sara
  movies and Dad sports", "Sara gets easy movies", "make it harder", "start". Said in the lobby, or with the start
  ("let's play trivia with Ali and Sara, give Sara movies"), or during a game (assignments and players only).
* :class:`PartyGame` - a :class:`~littlebot.games.voice.base.VoiceGame` with players, turns and rounds, and a
  lobby (``lobby=True``: the setup first, then "start"). Without players it plays as before, for one person.
* the host's words: :func:`turn_call`, :func:`standings`, :func:`final_words` (the winner, ties, the rest).

A "round" is everyone having one turn. The skill (littlebot/games/voice/skill.py) starts the game proper when the
lobby hears "start": :meth:`PartyGame.handle` sets :attr:`PartyGame.starting` and the skill awaits
:meth:`PartyGame.play` (trivia may wait a moment for the text model's questions).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar

from littlebot.games.voice import answers
from littlebot.games.voice.base import Reply, VoiceGame, _fixed_number, command, plural, sentence, spoken_list

log = logging.getLogger("littlebot.games.voice")

MAX_PLAYERS = 8
MAX_ROUNDS = 30  # (one person's trivia: questions)
ROUNDS = 3  # a party game's rounds when nobody says
LEVELS = ("easy", "medium", "hard")
LEVEL_WORDS = {"easy": "easy", "easier": "easier", "simple": "easy", "simpler": "easier", "kids": "easy",
               "beginner": "easy", "medium": "medium", "normal": "medium", "regular": "medium", "average": "medium",
               "hard": "hard", "harder": "harder", "difficult": "hard", "tough": "hard", "tougher": "harder",
               "tricky": "hard", "trickier": "harder", "expert": "hard", "challenging": "hard"}
_LEVEL_RE = re.compile(r"\b(" + "|".join(LEVEL_WORDS) + r")\b")
SELF_NAME = "You"  # "me and Dad": whoever is talking (the host says "your turn")
# Two words that are one name: "Uncle Bob", "Grandma Jo".
RELATIONS = frozenset("uncle aunt auntie aunty grandma grandpa granny gran grandad granddad nana nan nanna papa "
                      "pops cousin mr mrs ms miss dr doctor big little baby lady sir".split())
# Words that are never a player's name.
_NOT_NAME = frozenset(
    "a an the and or but with for to too also plus then is are am was be its it this that these those there here "
    "we us our you your yours my mine me i he she they them his her their everyone everybody all both each "
    "players player play playing plays game games round rounds question questions turn turns point points start "
    "go ready begin trivia quiz party night team teams family friends people kids adults grownups guys "
    "yes no yeah ok okay sure please thanks hello hi hey littlebot little bot now just only one two three four "
    "five six seven eight nine ten more less some any what who how why where when which do does did can could "
    "would will should want wants gets get give has have had on off in out of at by about category categories "
    "topic topics level levels mode difficulty easy medium hard harder easier normal tough difficult "
    "not dont isnt cant wont remove add without minus join joining joined against versus vs lets let can maybe "
    "none nobody somebody someone anybody anyone nothing something hungry thirsty tired sleepy bored sad happy scared "
    "sick cold hot busy done finished sorry fine good bad great nice cool funny silly mad angry excited wow huh wait "
    "potty pee poop bathroom today tonight tomorrow later".split())
# What people say while they think: never a player ("Umm is in!").
_NOISE = re.compile(r"\b(?:u+h*m+|u+h+|h+m+|e+r+m*|[ao]+h+|m+h*m+)\b[\s,.!?]*", re.IGNORECASE)
_SELF_WORDS = frozenset(("me", "myself", "i", "im", "yours truly"))

# ---------------------------------------------------------------- the setup's sentences (normalized text)
_FILL = r"(?:(?:ok|okay|so|um+|uh+|well|alright|all right|and|also|then|now|oh|hey|littlebot|little bot)\s+)*"
_END = r"(?:\s+(?:please|too|as well|now|then|thanks|thank you|okay|ok))*"
START_RE = re.compile(
    rf"^{_FILL}(?:(?:lets|let us|we can|you can|can we|can you)\s+)?(?:go|start|begin|play|start the game|"
    r"start playing|begin the game|get started|get going|kick off|do it|go ahead|rock and roll|roll|"
    r"ready|were ready|im ready|we are ready|all ready|thats everyone|thats everybody|thats all|thats it|"
    r"thats all of us|just start|just go|just play|go go go|lets play|play the game|start the quiz|"
    rf"yes start|yes lets go|yes|yeah|yep|sure|ok|okay|good to go|were good|all good|sounds good|perfect){_END}$")
_START_TAIL = re.compile(r"\s+(?:and|then|now)\s+(?:lets\s+)?(?:go|start|begin|play)(?:\s+please)?$")
_REMOVE = (
    re.compile(rf"^{_FILL}(?:remove|take out|take off|drop|kick out|without|minus|no more|delete|cross off|"
               rf"scratch|forget)\s+(?P<n>.+?){_END}$"),
    re.compile(rf"^{_FILL}(?P<n>.+?)(?:\s+(?:is|are)|s)\s+(?:out|not playing|leaving|gone|left|not in|done)"
               rf"(?:\s+of (?:it|the game|this one))?{_END}$"),
    re.compile(rf"^{_FILL}(?P<n>.+?)\s+(?:isnt|arent|is not|are not|cant|cannot|can not|wont|doesnt|dont)\s+"
               rf"(?:playing|play|in|join|want to play|wanna play)(?:\s+(?:anymore|any more|after all))?{_END}$"),
)
_PLAYERS = (
    re.compile(rf"^{_FILL}(?:the\s+)?(?:players|teams|team|contestants)\s+(?:are|is|will be)\s+(?P<n>.+?){_END}$"),
    re.compile(rf"^{_FILL}(?P<n>.+?)\s+(?:are|is|am|s|re|will be|want to be|wanna be)\s+(?:playing|in|joining|"
               rf"in the game|playing tonight|playing today|here|on|up for it|the players){_END}$"),
    re.compile(rf"^{_FILL}(?P<n>.+?)\s+(?:want to|wants to|wanna|would like to|will|can|is going to|are going to|"
               rf"gonna)\s+(?:play|join(?: in)?|be in){_END}$"),
    re.compile(rf"^{_FILL}(?:add|include|put in|sign up|count in|deal in|with|for|its|it is|it will be|were|we are|"
               rf"playing are|playing is|playing|lets add|can you add|please add|also add|and also)\s+"
               rf"(?P<n>.+?){_END}$"),
)
_ROUNDS = re.compile(r"\b(?P<n>\d{1,3})\s+(?P<w>rounds?|turns?|questions?|goes|go)"
                     r"(?P<each>\s+(?:each|per player|per person|a person|apiece|for everyone|for each))?\b")
_LENGTH = re.compile(r"\b(?:a\s+)?(?P<w>short|quick|fast|long|longer|shorter|big|marathon)\s+"
                     r"(?:game|one|round|match)\b")
_GIVE = re.compile(rf"^{_FILL}(?:give|assign|set|put|make)\s+(?P<rest>.+?){_END}$")
_ASSIGN_VERBS = (r"gets|get|wants|want|takes|take|does|do|has|have|is on|on|plays|play|picks|pick|chooses|choose|"
                 r"goes|go|should get|will do|will have|can have|likes|like|is doing|would like|is|s|loves|love|"
                 r"is going for|goes for|prefers|prefer")
_ASSIGN = re.compile(rf"^{_FILL}(?P<n>[a-z]+(?:\s+[a-z]+)?)\s+(?P<v>{_ASSIGN_VERBS})\s+(?P<rest>.+?){_END}$")
# Verbs clear enough for a free trivia topic ("Sara wants dinosaurs"); "Dad is tired" is not one.
_STRONG = re.compile(r"^(?:gets|get|wants|want|takes|take|should get|can have|will have|picks|pick|chooses|choose|"
                     r"would like|goes for|is going for|prefers|prefer)$")
_FOR = re.compile(rf"^{_FILL}(?:and\s+)?(?P<rest>.+?)\s+(?:for|to)\s+(?P<n>[a-z]+(?:\s+[a-z]+)?){_END}$")
_TOPIC_CUE = re.compile(
    rf"^{_FILL}(?:(?:the\s+)?(?:categories|category|topics|topic|subjects|subject|themes|theme)\s+(?:are|is|will be|"
    r"should be|for everyone|for everybody|for all)?|(?:only|just)|(?:lets|let us|we want|we wanna|can we|i want)\s+"
    r"(?:do|have|play|get)?|switch to|change to|change it to|change the topic to|change the category to|"
    r"switch the topic to|go to|move to|how about|what about|make it|lets make it|lets go with|go with|"
    rf"everyone gets|everybody gets|all of us get|we all get)\s+(?P<rest>.+?){_END}$")
_LEVEL_CUE = re.compile(rf"^{_FILL}(?:(?:lets\s+)?make it|make them|make the questions|lets do|lets go|go|switch to|"
                        r"change to|set it to|set|put it on|put it to|we want|i want|can we have|can we do|"
                        rf"turn it up to|bump it up to)?\s*(?P<rest>.+?){_END}$")
_LEVEL_ONLY = re.compile(r"^(?:on\s+|at\s+)?(?:an?\s+)?(?P<l>[a-z]+)(?:\s+(?:mode|level|questions|difficulty|ones|"
                         r"one|game|trivia|quiz|setting|stuff|please))*$")
_EVERYONE = frozenset(("everyone", "everybody", "all", "all of us", "us", "us all", "the whole game", "the game",
                       "everyone else", "both", "both of us", "all players", "the rest", "the others"))
_AND_SPLIT = re.compile(r"\s+(?:and|then|also|plus)\s+")


@dataclass
class Player:
    name: str
    score: int = 0
    right: int = 0
    turns: int = 0
    streak: int = 0
    best_streak: int = 0
    topics: list[str] = field(default_factory=list)  # trivia: their own topics ([]: the game's)
    level: str = ""  # their own difficulty ("": the game's)
    asked: int = 0  # questions they've had (rotates through their topics)

    def scored(self, points: int, *, right: bool = True) -> None:
        self.turns += 1
        if right:
            self.right += 1
            self.streak += 1
            self.best_streak = max(self.best_streak, self.streak)
        else:
            self.streak = 0
        self.score += points


@dataclass
class Setup:
    """What a setup sentence said. ``topics`` / ``per_player[name]["topics"]`` hold trivia topics (category ids or
    a free topic); levels are "easy" / "medium" / "hard" or "easier" / "harder"."""

    add: list[str] = field(default_factory=list)
    remove: list[str] = field(default_factory=list)
    rounds: int | None = None
    total: int | None = None  # "ten questions" (not each): the whole game's length
    level: str = ""
    topics: list[str] = field(default_factory=list)
    per_player: dict[str, dict[str, Any]] = field(default_factory=dict)
    start: bool = False

    def empty(self) -> bool:
        return not (self.add or self.remove or self.rounds or self.total or self.level or self.topics
                    or self.per_player or self.start)


# ---------------------------------------------------------------- names
def tidy_name(word: str) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in word.split())


def name_words(piece: str, reserved: Callable[[str], bool] | None = None) -> list[str] | None:
    """The names in a normalized piece with no "and" in it ("ali", "uncle bob", "ali sara"), or None when a word
    can't be a name."""
    words = piece.split()
    if not words:
        return []
    if " ".join(words) in _SELF_WORDS:
        return [SELF_NAME]
    if words[-1] == "will" and (len(words) == 1 or (len(words) == 2 and words[0] in RELATIONS)):
        return [tidy_name(" ".join(words))]  # "Will and Mommy", "Uncle Will": on its own it can only be the name
    out: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        if w in _SELF_WORDS:
            out.append(SELF_NAME)
            i += 1
            continue
        if not _name_like(w, reserved):
            return None
        if w in RELATIONS and i + 1 < len(words) and _name_like(words[i + 1], reserved) \
                and words[i + 1] not in RELATIONS:
            out.append(tidy_name(f"{w} {words[i + 1]}"))
            i += 2
            continue
        out.append(tidy_name(w))
        i += 1
    return out


def _name_like(w: str, reserved: Callable[[str], bool] | None) -> bool:
    if not w.isalpha() or not 2 <= len(w) <= 15 or w in _NOT_NAME:
        return False
    return not (reserved is not None and reserved(w))


def split_names(text: str, reserved: Callable[[str], bool] | None = None) -> list[str] | None:
    """The players a phrase lists ("Ali, Sara and Dad", "me and my dad", "Uncle Bob & Jo"), or None when it
    isn't only names. At most :data:`MAX_PLAYERS`, each once."""
    raw = _NOISE.sub(" ", str(text or "")[:200])
    raw = re.sub(r"\b(?:my|our|the)\s+", " ", raw, flags=re.IGNORECASE)
    pieces = re.split(r"\s*(?:,|&|\+|/|\band\b|\bplus\b|\bwith\b|\bversus\b|\bvs\b|\bagainst\b)\s*", raw,
                      flags=re.IGNORECASE)
    out: list[str] = []
    for p in pieces:
        n = answers.normalize(p)
        if not n:
            continue
        names = name_words(n, reserved)
        if names is None:
            return None
        out.extend(names)
    seen: list[str] = []
    for n in out:
        if n.lower() not in {s.lower() for s in seen}:
            seen.append(n)
    return seen[:MAX_PLAYERS] if seen else None


def find_player(players: list[Player], name: str) -> Player | None:
    """The player called ``name`` (forgiving a small slip: "sarah" for Sara), or None."""
    key = answers.normalize(name)
    if key in _SELF_WORDS:
        key = SELF_NAME.lower()
    for p in players:
        if answers.normalize(p.name) == key:
            return p
    for p in players:
        if answers.close(answers.normalize(p.name), key):
            return p
    return None


# ---------------------------------------------------------------- the setup
TopicFn = Callable[[str, bool], "list[str] | None"]


def parse_setup(text: Any, *, known: list[str] | None = None, topics: TopicFn | None = None, levels: bool = True,
                playing: bool = False) -> Setup | None:
    """What ``text`` says about the game's setup, or None when it says nothing about it.

    ``known``: the players already in (so "give Sara movies and Dad sports" splits in two). ``topics(phrase,
    explicit)``: trivia's topic reader (category ids, or a free topic when ``explicit``); None: the game has no
    topics. ``levels``: the game has difficulties. ``playing``: a game is on, so only clear changes count
    (assignments, adding and removing players, "make it harder"), never a bare word that might be an answer."""
    raw = str(text or "")[:300]
    if not answers.normalize(raw):
        return None
    names = [n for n in (known or [])]
    setup = Setup()

    def reserved(w: str) -> bool:
        if w in LEVEL_WORDS:
            return True
        return topics is not None and bool(topics(w, False))

    clauses = _clauses(raw, names)
    carry: list[str] = []  # bare names waiting for "... are playing" in the next clause
    understood = 0
    for clause_raw in clauses:
        c = answers.words_to_digits(answers.normalize(clause_raw))
        if not c:
            continue
        m = _START_TAIL.search(c)
        if m:
            setup.start = True
            c = c[: m.start()].strip()
        if not playing and START_RE.match(c):
            setup.start = True
            understood += 1
            continue
        got = _clause(c, clause_raw, setup, names, reserved, topics, levels, playing, carry)
        if got:
            understood += 1
            carry = []
        elif not playing:
            bare = split_names(clause_raw, reserved)
            if bare and len(c.split()) <= 6:
                carry.extend(bare)
                continue
            return None if understood == 0 else _finish(setup, carry)
        else:
            return None if understood == 0 else setup
    return _finish(setup, carry) if (understood or carry) else None


def _finish(setup: Setup, carry: list[str]) -> Setup | None:
    for n in carry:  # names on their own in the lobby: they're playing
        if n.lower() not in {a.lower() for a in setup.add}:
            setup.add.append(n)
    return None if setup.empty() else setup


def _clauses(raw: str, names: list[str]) -> list[str]:
    """``raw`` cut where a new instruction starts: at commas and full stops, and at "and" before "give", "make" or
    a player's name followed by a verb ("Sara gets movies and Dad gets sports")."""
    parts = [p.strip() for p in re.split(r"[;.!?]+|,\s*(?=(?:and\s+|then\s+)?(?:give|make|set|add|remove|"
                                         r"take|let|start|go|categor\w*|topic\w*|only|just|\d|one|two|three|four|"
                                         r"five|six|seven|eight|nine|ten|easy|medium|hard)\b|"
                                         # ", Sara gets movies": a name, then a clear verb
                                         r"[a-z]+(?:\s+[a-z]+)?\s+(?:gets|wants|takes|has|plays|picks|chooses|"
                                         r"does|is on|should get|can have|will have|would like|goes for|prefers)"
                                         r"\b)",
                                         raw, flags=re.IGNORECASE) if p and p.strip()]
    out: list[str] = []
    for p in parts:
        out.extend(_split_and(p, names))
    return out


def _split_and(piece: str, names: list[str]) -> list[str]:
    low = [n.lower() for n in names]
    verbs = re.compile(rf"^(?:{_ASSIGN_VERBS})\b")
    words = piece.split()
    out: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        nxt = answers.normalize(" ".join(words[i + 1:i + 4]))
        if answers.normalize(w) in ("and", "then") and cur and nxt:
            first = nxt.split()[0]
            rest = " ".join(nxt.split()[1:])
            if first in ("give", "make", "set", "add", "remove", "start", "lets") or \
                    ((first in low or _name_like(first, None)) and verbs.match(rest or "")):
                out.append(" ".join(cur))
                cur = []
                i += 1
                continue
        cur.append(w)
        i += 1
    if cur:
        out.append(" ".join(cur))
    return out


def _clause(c: str, raw: str, setup: Setup, names: list[str], reserved: Callable[[str], bool],
            topics: TopicFn | None, levels: bool, playing: bool, carry: list[str]) -> bool:
    """Apply one clause (normalized ``c``; ``raw`` keeps the commas between names) to ``setup``. True: understood."""
    for pattern in _REMOVE:
        m = pattern.match(c)
        if m:
            gone = split_names(m.group("n"), reserved)
            if gone and (not playing or all(_known(n, names) for n in gone)):
                setup.remove.extend(gone)
                return True
    m = _ROUNDS.search(c) or None
    if m and not (playing and m.group("w").startswith("question") and not m.group("each")):
        n = max(1, min(30, int(m.group("n"))))
        if m.group("w").startswith("question") and not m.group("each"):
            setup.total = n
        else:
            setup.rounds = min(MAX_ROUNDS, n)
        rest = (c[: m.start()] + " " + c[m.end():]).strip()
        rest = re.sub(r"^(?:lets do|lets have|lets play|do|play|have|make it|we want|i want|with|and)\s+|"
                      r"\s+(?:please|and|of|each)$", "", rest).strip()
        if rest:
            _clause(rest, rest, setup, names, reserved, topics, levels, playing, carry)
        return True
    m = _LENGTH.search(c)
    if m and not playing:
        w = m.group("w")
        setup.rounds = 2 if w in ("short", "quick", "fast", "shorter") else 5
        return True
    for pattern in _PLAYERS:
        m = pattern.match(c)
        if not m:
            continue
        # the raw words keep the commas between the names ("Ali, Sara and Dad are playing")
        rm = pattern.match(raw.lower()) if not playing else None
        who = split_names(rm.group("n") if rm else m.group("n"), reserved) or split_names(m.group("n"), reserved)
        if who:
            who = carry + who
            setup.add.extend(n for n in who if n.lower() not in {a.lower() for a in setup.add})
            names.extend(n for n in who if n.lower() not in {x.lower() for x in names})
            return True
    m = _GIVE.match(c)
    if m and (topics is not None or levels):
        if _assign_list(m.group("rest"), setup, names, reserved, topics, levels, playing):
            return True
    m = _ASSIGN.match(c)
    if m and (topics is not None or levels) and _assign_one(
            m.group("n"), m.group("rest"), setup, names, reserved, topics, levels, playing,
            explicit=bool(_STRONG.match(m.group("v")))):
        return True
    m = _FOR.match(c)
    if m and (topics is not None or levels) and _assign_one(m.group("n"), m.group("rest"), setup, names, reserved,
                                                            topics, levels, playing, explicit=False):
        return True
    # the game's level / topics
    level, rest = _level_of(c, levels)
    explicit = bool(_TOPIC_CUE.match(c)) or bool(re.match(r"^(?:make it|lets make it|switch to|change to)\b", c))
    if level and (not playing or explicit or level in ("easier", "harder")):
        if rest:
            got = _topics_of(rest, topics, explicit=False)
            if got is None:
                return False
            setup.topics = got
        setup.level = level
        return True
    if topics is not None:
        m = _TOPIC_CUE.match(c)
        if m:
            got = _topics_of(m.group("rest"), topics, explicit=True)
            if got:
                lv, _ = _level_of(m.group("rest"), levels)
                setup.topics = got
                setup.level = setup.level or lv
                return True
        if not playing:
            got = _topics_of(re.sub(r"\s+(?:questions|trivia|quiz|please|only|stuff)$", "", c), topics,
                             explicit=False)
            if got:
                setup.topics = got
                return True
    return False


def _known(name: str, names: list[str]) -> bool:
    return any(answers.close(answers.normalize(name), answers.normalize(n)) for n in names)


def _level_of(text: str, levels: bool) -> tuple[str, str]:
    """(the level a phrase names, the phrase without it): "hard science" -> ("hard", "science")."""
    if not levels:
        return "", text
    m = _LEVEL_RE.search(text)
    if not m:
        return "", text
    level = LEVEL_WORDS[m.group(1)]
    rest = (text[: m.start()] + " " + text[m.end():]).strip()
    rest = re.sub(r"\b(?:mode|level|questions|question|difficulty|ones|setting|please|make it|lets make it|"
                  r"switch to|change to|lets do|lets go|go|on|at|a|an|the|it|its|for|set|put it|stuff|"
                  r"turn it up to|bump it up to)\b", " ", rest)
    return level, " ".join(rest.split())


def _topics_of(phrase: str, topics: TopicFn | None, *, explicit: bool) -> list[str] | None:
    """The topics in a phrase ("science and history", "movies"), or None."""
    if topics is None:
        return None
    phrase = re.sub(r"\b(?:questions|question|trivia|quiz|please|only|stuff|topics|topic|categories|category)\b",
                    " ", phrase)
    phrase = " ".join(phrase.split())
    if not phrase:
        return None
    whole = topics(phrase, False)
    if whole:
        return whole
    parts = [p for p in _AND_SPLIT.split(phrase) if p]
    if len(parts) > 1:
        out: list[str] = []
        for p in parts:
            got = topics(p, False)
            if not got:
                out = []
                break
            out.extend(x for x in got if x not in out)
        if out:
            return out
    return topics(phrase, True) if explicit else None


def _assign_list(rest: str, setup: Setup, names: list[str], reserved: Callable[[str], bool],
                 topics: TopicFn | None, levels: bool, playing: bool) -> bool:
    """ "give Sara movies and Dad sports": name + what, possibly several, split at "and <a player>"."""
    words = rest.split()
    low = {n.lower() for n in names}
    chunks: list[list[str]] = [[]]
    for i, w in enumerate(words):
        if w == "and" and i + 2 < len(words) and (words[i + 1] in low or f"{words[i + 1]} {words[i + 2]}" in low
                                                    or _name_like(words[i + 1], reserved)):
            chunks.append([])
            continue
        chunks[-1].append(w)
    done = False
    for ch in chunks:
        if len(ch) < 2:
            return done
        two = " ".join(ch[:2])
        if two in low and len(ch) > 2:
            who, what = two, " ".join(ch[2:])
        else:
            who, what = ch[0], " ".join(ch[1:])
        what = re.sub(r"^(?:the|some|only|just)\s+", "", what)
        if not _assign_one(who, what, setup, names, reserved, topics, levels, playing):
            return done
        done = True
    return done


def _assign_one(who: str, what: str, setup: Setup, names: list[str], reserved: Callable[[str], bool],
                topics: TopicFn | None, levels: bool, playing: bool, *, explicit: bool = True) -> bool:
    who = answers.normalize(who)
    what = re.sub(r"^(?:the|some|only|just|to do|to have|doing)\s+", "", answers.normalize(what))
    if not what:
        return False
    level, rest = _level_of(what, levels)
    got: list[str] | None = None
    if rest:
        got = _topics_of(rest, topics, explicit=explicit)
        if got is None:
            return False
    if not level and not got:
        return False
    if who in _EVERYONE:
        if got:
            setup.topics = got
        if level:
            setup.level = level
        return True
    person = name_words(who, reserved)
    if not person or len(person) != 1:
        return False
    name = person[0]
    if playing and not _known(name, names):
        return False
    if not _known(name, names):
        setup.add.append(name)
        names.append(name)
    entry = setup.per_player.setdefault(name, {})
    if got:
        entry["topics"] = got
    if level:
        entry["level"] = level
    return True


# ---------------------------------------------------------------- the host's words
TURN_CALLS = ("{name}, you're up!", "Over to you, {name}!", "{name}, this one's yours!", "{name}, your turn!",
              "Here's one for {name}!")
RIGHT_CALLS = ("Yes!", "Correct!", "That's right!", "Nailed it!", "Spot on!", "Brilliant!", "You got it!")
WRONG_CALLS = ("Ooh, no!", "Oh, so close!", "Not this time!", "Oh no!", "Ah, unlucky!")


_COUNT_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10, "a couple": 2, "couple": 2, "both of us": 2, "the two of us": 2}
_ALONE = re.compile(r"\b(?:just me|only me|me alone|by myself|on my own|myself|alone|solo|single player|"
                    r"one player|just one|only one)\b")
_COUNT = re.compile(r"^(?:(?:there (?:are|is)|we are|we re|were|its|it s|just|only|about|um+|uh+)\s+)*"
                    r"(?P<n>\d{1,2}|" + "|".join(sorted(_COUNT_WORDS, key=len, reverse=True)) + r")"
                    r"(?:\s+(?:of us|players?|people|persons?|kids|of them|teams?|playing))*$")


_COUNT_SOUNDS = {"to": 2, "too": 2, "tu": 2, "for": 4, "fore": 4, "won": 1, "tree": 3, "ate": 8, "sex": 6}
_COUNT_IN = re.compile(r"\b(?P<n>\d{1,2}|" + "|".join(sorted((w for w in _COUNT_WORDS if " " not in w), key=len,
                                                              reverse=True)) + r")\b")


_COUNT_TALK = re.compile(r"\b(?:players?|people|persons?|of us|playing|we|were|there s|there are|there is|think|guess|maybe|just|only|"
                         r"us|kids|its|it s)\b")


def player_count(text: str) -> int | None:
    """How many players a lobby answer says ("three", "2 players", "there are four of us", "just me"), or None
    when it isn't a count (names, "start", anything else)."""
    s = " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).split())
    if not s:
        return None
    if _ALONE.search(s) and not re.search(r"\band\b", s):
        return 1
    if s in _COUNT_SOUNDS:  # the whole answer, as speech-to-text hears a bare number ("to" for two)
        return _COUNT_SOUNDS[s]
    m = _COUNT.match(s)
    if not m and len(s.split()) <= 8 and not re.search(r"\b(?:and|with|plus)\b", s) and _COUNT_TALK.search(s):
        # a sentence around it, about who is playing: "we have two players", "I think there's three of us", "two
        # people are playing" (not any sentence with a number in it: "the green one over there")
        m = _COUNT_IN.search(s)
    if not m:
        return None
    n = m.group("n")
    count = int(n) if n.isdigit() else _COUNT_WORDS[n]
    return count if 1 <= count <= 20 else None


_COUNT_FIRST = re.compile(
    r"^(?:(?:i (?:just )?said|i told you|like i said|no|yes|yeah|okay|ok|um+|uh+|so|well)[\s,]+)*"
    r"(?:(?:there (?:are|is)|there s|we (?:are|have)|we re|its|it s|just|only)\s+)*"
    r"(?P<n>\d{1,2}|" + "|".join(sorted((w for w in _COUNT_WORDS if " " not in w), key=len, reverse=True)) + r")\b"
    r"(?:\s+(?:of us|players?|people|persons?|kids))?(?:\s+(?:are\s+)?playing)?[\s,.:;-]*(?P<rest>.*)$")


def count_and_names(text: str) -> tuple[int | None, str]:
    """A lobby answer that gives the count and goes on ("Two players. Me and Iraj.", "I said two players, me and
    Iraj"): (the count, the rest: their names), or (None, "") when it doesn't begin with a count."""
    s = " ".join(re.sub(r"[^a-z0-9 ,.']+", " ", str(text or "").lower()).replace("'", " ").split())
    m = _COUNT_FIRST.match(s)
    if not m:
        return None, ""
    n = m.group("n")
    count = int(n) if n.isdigit() else _COUNT_WORDS[n]
    if not 1 <= count <= 20:
        return None, ""
    return count, m.group("rest").strip(" ,.")


_NAME_LEADS = re.compile(r"\b(?:(?:our|the|their|my)\s+names?\s+(?:are|is)|my name s|we\s+are|we re|it s|its|it is|"
                         r"this is|that s|that is|i m|im|i am|she s|he s|she is|he is|they are|there s|there is|"
                         r"playing(?:\s+(?:are|is))?|the players are|players are)\b", re.IGNORECASE)


def names_only(text: str) -> str:
    """A lobby answer to "What are your names?" without its lead-ins ("our names are Ali and Sara", "I'm Ali and
    this is Sara" -> "Ali and Sara"), for the names' reader."""
    s = re.sub(r"[’']", " ", str(text or ""))
    s = re.sub(r"^\s*(?:(?:i (?:just )?said|i told you|like i said|no|yes|yeah|okay|ok)[\s,]+)+", " ", s,
               flags=re.IGNORECASE)
    return " ".join(_NAME_LEADS.sub(" ", s).split())


def is_self(p: Player | str) -> bool:
    return (p.name if isinstance(p, Player) else str(p)) == SELF_NAME


def turn_call(p: Player, rng: Any) -> str:
    if is_self(p):
        return "Your turn!"
    return rng.choice(TURN_CALLS).format(name=p.name)


def possessive(p: Player) -> str:
    return "your" if is_self(p) else f"{p.name}'s"


def ranked(players: list[Player]) -> list[Player]:
    return sorted(players, key=lambda p: -p.score)


def standings(players: list[Player], limit: int = 5) -> str:
    """ "Sara 30, Ali 20 and Dad 10", the leader first."""
    top = ranked(players)[:limit]
    return spoken_list([f"{'you' if is_self(p) else p.name} {p.score}" for p in top], "and")


def final_words(players: list[Player]) -> str:
    """The winner (or a tie), then the rest: "And the winner is... Sara, with 40 points! Then Ali 30 and Dad 10." """
    if not players:
        return ""
    order = ranked(players)
    top = order[0].score
    if top <= 0:
        return "Nobody scored, so it's a draw! Everyone's a winner tonight."
    best = [p for p in order if p.score == top]
    if len(best) > 1:
        who = spoken_list(["you" if is_self(p) else p.name for p in best], "and")
        head = f"It's a tie! {who[:1].upper() + who[1:]} share the crown with {plural(top, 'point')}!"
    elif is_self(best[0]):
        head = f"And the winner is... you, with {plural(top, 'point')}!"
    else:
        head = f"And the winner is... {best[0].name}, with {plural(top, 'point')}!"
    rest = order[len(best):]
    if rest:
        head += " Then " + spoken_list([f"{'you' if is_self(p) else p.name} {p.score}" for p in rest[:4]],
                                       "and") + "."
    return head


def players_view(players: list[Player], current: Player | None = None, *, notes: bool = False,
                 note: Callable[[Player], str] | None = None) -> list[dict[str, Any]]:
    """The players for a card (JSON-safe): name, points, whose turn it is, and a note (their topic, level)."""
    out = []
    for p in players:
        d: dict[str, Any] = {"name": p.name, "score": p.score, "current": p is current}
        if notes and note is not None:
            d["note"] = note(p)
        out.append(d)
    return out


# ---------------------------------------------------------------- the game
class PartyGame(VoiceGame):
    """A voice game for named players taking turns (see the module docstring). Subclasses implement
    :meth:`_begin_play` (async: the first words of the game proper) and, as usual, ``move`` / ``hint`` / ``skip``;
    they read :attr:`players`, :attr:`rounds` and :meth:`player_for`."""

    party_title: ClassVar[str] = ""  # what the host calls it with players ("Trivia Night")
    has_levels: ClassVar[bool] = False
    has_topics: ClassVar[bool] = False
    lobby_hint: ClassVar[str] = ""  # what else can be set in the lobby ("give Sara movies")

    def __init__(self, *, players: list[str] | None = None, rounds: int = 0, lobby: bool = False,
                 player_options: dict[str, dict[str, Any]] | None = None, default_rounds: int = ROUNDS,
                 **kw: Any) -> None:
        super().__init__(**kw)
        self.players: list[Player] = []
        for n in players or []:
            self._add_player(n)
        self.rounds = max(1, min(MAX_ROUNDS, int(rounds or default_rounds or ROUNDS)))
        self.rounds_said = bool(rounds)
        self.phase = "setup" if lobby else "play"
        self.starting = False  # the lobby heard "start": the skill calls play()
        self.expected = 0  # how many players they said (the lobby then asks for that many names, and starts)
        for name, opts in (player_options or {}).items():
            p = find_player(self.players, name) or self._add_player(name)
            if p is not None and isinstance(opts, dict):
                self._apply_player(p, opts)

    # ------------------------------------------------------------ players
    @property
    def multi(self) -> bool:
        return len(self.players) >= 2

    def _add_player(self, name: str) -> Player | None:
        name = " ".join(str(name or "").split())[:20]
        if not name or len(self.players) >= MAX_PLAYERS or find_player(self.players, name) is not None:
            return None
        if answers.normalize(name) in _SELF_WORDS:
            name = SELF_NAME
        p = Player(tidy_name(name) if name.islower() else name)
        self.players.append(p)
        return p

    def _apply_player(self, p: Player, opts: dict[str, Any]) -> list[str]:
        """A player's own topics / level (trivia overrides this); returns what changed, for the reply."""
        return []

    def player_for(self, turn: int) -> Player | None:
        """Whose turn ``turn`` (0-based, counting every player's turns) is: round robin."""
        if not self.players:
            return None
        return self.players[turn % len(self.players)]

    def round_of(self, turn: int) -> int:
        return turn // max(1, len(self.players)) + 1

    def round_banner(self, turn: int) -> str:
        """ "End of round 1! Sara 20, Ali 10. Final round! " before the first turn of a new round (several
        players), else ""."""
        n = len(self.players)
        if n < 2 or turn == 0 or turn % n:
            return ""
        done = turn // n
        head = f"End of round {done}! {standings(self.players)}."
        if done + 1 == self.rounds:
            return f"{head} Final round! "
        return f"{head} Round {done + 1}! "

    def top_score(self) -> int:
        return max((p.score for p in self.players), default=0)

    def _fix_score(self, amount: int | None, set_to: int | None, player: str) -> str | None:
        """A player's score put right (the brain's game_fix): the one named, or the only one."""
        if not self.players:
            return super()._fix_score(amount, set_to, player)
        p = find_player(self.players, player) if player else (self.players[0] if len(self.players) == 1 else None)
        if p is None:
            names = spoken_list(["yours" if is_self(x) else f"{x.name}'s" for x in self.players], "or")
            return f"Whose score should I fix: {names}?"
        new = _fixed_number(p.score, amount, set_to, 0, 100000)
        if new is None:
            return None
        p.score = new
        self.score = self.top_score()
        who = "You have" if is_self(p) else f"{p.name} has"
        return f"Fixed. {who} {plural(new, 'point')} now. {self.asking_now()}".strip()

    # ------------------------------------------------------------ the lobby
    async def _begin(self) -> Reply:
        if self.phase == "setup":
            return Reply(self.lobby_words(intro=True), sound="notes")
        return await self._begin_play()

    async def _begin_play(self) -> Reply:
        raise NotImplementedError

    async def play(self) -> Reply:
        """Leave the lobby and start the game proper."""
        self.starting = False
        self.phase = "play"
        try:
            reply = await self._begin_play()
        except Exception:  # noqa: BLE001
            log.exception("voice game %s failed to start from the lobby", self.id)
            reply = Reply("Hmm, that game isn't working right now.", done=True)
            self.finish("error")
        return self._out(reply)

    def lobby_words(self, *, intro: bool = False) -> str:
        title = self.party_title or self.title
        if not self.players:
            head = f"Welcome to {title}! " if intro else ""
            if self.expected >= 2:
                return f"{head}{self.expected} players. What are your names?"
            return f"{head}How many players?"
        who = spoken_list(["you" if is_self(p) else p.name for p in self.players], "and")
        head = f"Welcome to {title}! " if intro else ""
        settings = self.settings_words()
        return f"{head}Playing: {who}. {settings} Say \"start\" when you're ready!".replace("  ", " ")

    def settings_words(self) -> str:
        return sentence(plural(self.rounds, "round"))

    def handle(self, text: str) -> Reply | None:
        if self.over:
            return None
        if self.phase == "setup":
            try:
                reply = self._lobby_move(str(text or "")[:300])
            except Exception:  # noqa: BLE001
                log.exception("voice game %s failed in the lobby", self.id)
                return None
            return self._out(reply) if reply is not None else None
        reply = super().handle(text)
        if reply is not None or self.over:
            return reply
        try:
            changed = self._setup_in_play(str(text or "")[:300])
        except Exception:  # noqa: BLE001
            log.exception("voice game %s failed on a setup change", self.id)
            return None
        return self._out(changed) if changed is not None else None

    def _parse(self, text: str, *, playing: bool) -> Setup | None:
        return parse_setup(text, known=[p.name for p in self.players],
                           topics=self._topic_reader() if self.has_topics else None, levels=self.has_levels,
                           playing=playing)

    def _topic_reader(self) -> TopicFn | None:
        return None

    def _lobby_move(self, text: str) -> Reply | None:
        cmd = command(text)
        if cmd == "stop":
            return self.stop()
        if cmd in ("repeat", "score"):
            return Reply(self.lobby_words(), card=None)
        if cmd == "hint":
            return Reply(self.lobby_help())
        if cmd == "skip":
            self.starting = True
            return Reply("")
        first = not self.players and not self.expected  # the first question: how many players?
        if first:
            n, rest = count_and_names(text)  # "Two players. Me and Iraj.": the count and the names at once
            if rest and self._parse(names_only(rest), playing=False) is None:
                n, rest = None, ""  # what follows the number isn't names ("one more thing"): not a count either
            if n is None:
                n = player_count(text)
            if n == 1:  # "one", "just me": straight into the game, played alone
                self.starting = True
                return Reply("Just you. Here we go!")
            if n is not None:
                self.expected = min(n, MAX_PLAYERS)
                if not rest:
                    return Reply(f"{self.expected} players. What are your names?")
                text = rest
        setup = self._parse(text, playing=False)
        if setup is None and self.expected:  # "our names are Ali and Sara", "I'm Ali and this is Sara"
            setup = self._parse(names_only(text), playing=False)
        if setup is None:
            if self.expected or not self.players:  # the question stands: asked again, not handed to the brain
                return Reply(f"Sorry, I didn't catch that. {self.ready_words()}")
            return None
        said = self.apply_setup(setup)
        if setup.start:
            self.starting = True
            return Reply(" ".join(said))
        if not said:
            return None
        if self.expected and len(self.players) >= self.expected:  # everyone they counted is named: off we go
            self.starting = True
            return Reply(" ".join(said))
        return Reply(f"{' '.join(said)} {self.ready_words()}")

    def ready_words(self) -> str:
        if not self.players:
            return "What are your names?" if self.expected else "How many players?"
        more = self.expected - len(self.players)
        if more > 0:
            return f"Who else? {more} more to go."
        return "Anything else, or shall we start?"

    def lobby_help(self) -> str:
        extra = f" {self.lobby_hint}" if self.lobby_hint else ""
        return (f"Tell me who's playing, like \"Ali, Sara and Dad\", and how many rounds.{extra} Then say "
                "\"start\".")

    def apply_setup(self, setup: Setup, *, playing: bool = False) -> list[str]:
        """Apply a setup; returns the host's confirmations ("Sara's in!", "3 rounds.")."""
        said: list[str] = []
        added = [p for p in (self._add_player(n) for n in setup.add) if p is not None]
        if added:
            who = spoken_list(["you" if is_self(p) else p.name for p in added], "and")
            said.append(f"{who[:1].upper() + who[1:]} {'are' if len(added) > 1 or is_self(added[0]) else 'is'} in!")
        gone = []
        for n in setup.remove:
            p = find_player(self.players, n) or find_player(self.players, n + "s")  # "Chris out" read as "Chri"
            if p is not None and not (playing and p is self.current_player()):
                self.players.remove(p)
                gone.append(p)
        if gone:
            who = spoken_list(["you" if is_self(p) else p.name for p in gone], "and")
            said.append(f"Okay, {who} {'are' if len(gone) > 1 or is_self(gone[0]) else 'is'} out.")
        if setup.total and not setup.rounds:
            setup.rounds = max(1, -(-setup.total // max(1, len(self.players))))
        if setup.rounds:
            self.rounds = max(1, min(MAX_ROUNDS, setup.rounds))
            self.rounds_said = True
            said.append(f"{plural(self.rounds, 'round')}.")
        said.extend(self._apply_more(setup))
        if playing and (added or gone):
            self.players_changed()
        return said

    def _apply_more(self, setup: Setup) -> list[str]:
        """Topics and levels (trivia)."""
        return []

    def players_changed(self) -> None:
        """Players joined or left during the game."""

    def current_player(self) -> Player | None:
        return None

    def _setup_in_play(self, text: str) -> Reply | None:
        """A clear setup change during the game ("give Sara movies", "Mom wants to play", "make it harder")."""
        setup = self._parse(text, playing=True)
        if setup is None or setup.empty():
            return None
        said = self.apply_setup(setup, playing=True)
        if not said:
            return None
        more = self.repeat()
        return Reply(f"{' '.join(said)} {more}".strip(), sound="pop")

    # ------------------------------------------------------------ the end
    def finish(self, reason: str = "done") -> str:
        if not self.over and self.players:
            self.score = self.top_score()
        return super().finish(reason)

    def record_detail(self) -> Any:
        detail: dict[str, Any] = {}
        if self.players:
            order = ranked(self.players)
            detail["players"] = {p.name: p.score for p in self.players}
            if order and order[0].score > 0 and (len(order) == 1 or order[1].score < order[0].score):
                detail["winner"] = order[0].name
        return detail

    def best_line(self) -> str:
        return "" if self.multi else super().best_line()

    def status(self) -> dict[str, Any]:
        return {**super().status(), "phase": self.phase, "rounds": self.rounds,
                "players": [{"name": p.name, "score": p.score} for p in self.players]}

    def lobby_spec(self) -> dict[str, Any]:
        """The party card in the lobby: who's playing, the settings, how to start."""
        return {"card": "party", "mode": "lobby", "title": self.party_title or self.title, "game": self.id,
                "session": self.session, "players": players_view(self.players, notes=True, note=self.player_note),
                "settings": self.settings_chips(), "prompt": "" if self.players else ("What are your names?" if self.expected else "How many players?"),
                "hint": "" if self.players else ("Say them, like \"Ali, Sara and Dad\"" if self.expected
                                                 else "Say a number, or \"just me\""),
                "status": ("Say \"start\" when you're ready" if self.players else
                           "Say your names" if self.expected else "Say how many are playing"),
                "over": self.over, "result": None}

    def settings_chips(self) -> list[str]:
        return [plural(self.rounds, "round")]

    def player_note(self, p: Player) -> str:
        return ""

    def final_spec(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """The party card at the end: the ranking, the winner on top."""
        order = ranked(self.players)
        top = order[0].score if order else 0
        rows = [{"name": p.name, "score": p.score, "winner": p.score == top and top > 0} for p in order]
        spec = {"card": "party", "mode": "final", "title": self.party_title or self.title, "game": self.id,
                "session": self.session, "players": rows, "over": True, "status": "", "result": None}
        spec.update(extra or {})
        return spec


__all__ = ["LEVELS", "MAX_PLAYERS", "PartyGame", "Player", "ROUNDS", "SELF_NAME", "Setup", "final_words",
           "find_player", "is_self", "parse_setup", "players_view", "possessive", "ranked", "split_names",
           "standings", "turn_call"]
