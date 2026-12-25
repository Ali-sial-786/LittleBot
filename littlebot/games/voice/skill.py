"""VoiceGames: the voice + screen games as a skill (``ctx.skills.get("voice_games")``).

Two ways in, one engine (littlebot/games/voice/base.py):

* **The fast voice pipeline** (littlebot/assistant) calls :meth:`VoiceGames.handle_utterance` with the person's
  words *before* the brain. A :class:`Reply` comes back for a move ("B", "is there an E", "a towel?") or an explicit
  start ("let's play trivia", "quiz me on history", "play again" after a game): the assistant speaks ``reply.say``
  at once (and may play ``reply.sound`` first). None means "not a game move": the words go to the brain as usual,
  and the brain sees the game in :meth:`context_note`. With no game on, the check is a few regexes: cheap enough
  to call on every turn.
* **GPT-Live** (and the brain, when it decides) plays through the tools: ``start_voice_game``, ``game_answer``,
  ``game_hint``, ``game_skip``, ``stop_voice_game``, ``game_scores``. Their results carry the exact words
  ("ok: say exactly: ..."). On this path the skill plays the reply's sound itself.

Trivia and the party games (categories, two truths and a lie, higher or lower, closest wins) take named players:
said with the start ("let's play trivia with Ali, Sara and Dad, give Sara movies"), in a lobby first ("trivia night":
who's playing, then "start"), or as start_voice_game's ``players`` / ``rounds`` / ``player_settings``. The setup is
read on the robot (littlebot/games/voice/party.py). "Play again" keeps the players and their settings.

The card (quiz / word_game / game_board / party, littlebot/screens/cards) is put up by the skill and follows the game by
itself (it reads the game's live view); a tap on an option answers, and the reply is spoken with
:meth:`Skill.announce` (kind "game"). Showing ``reply.card`` again is harmless: the card already up is kept.

A game nobody finishes doesn't stay on: :data:`IDLE_SECONDS` after the last move it took it ends by itself, STOP
ALL ends it, and the conversation ends it with :meth:`VoiceGames.end_quietly` when it is told "stop" or "goodbye". It
used to run on for days, and took "play baby shark" for a wrong answer to a riddle nobody remembered.

Scores, recently asked questions and the would-you-rather tally live in SQLite (littlebot/games/voice/scores.py).
Trivia asks the text model for a fresh round (one structured call) when ``voice_games.use_model_questions`` is on,
Claude is set up and the cloud is allowed; otherwise it uses the offline bank.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import random
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from littlebot.core.events import Topics
from littlebot.games.voice import answers
from littlebot.games.voice.base import Reply, VoiceGame
from littlebot.games.voice.party import Setup, parse_setup, split_names
from littlebot.games.voice.scores import NAMES, ScoreStore
from littlebot.skills.base import STR, Skill, ToolSpec, err, ok, tool

log = logging.getLogger("littlebot.games.voice")

GAMES: dict[str, tuple[str, str]] = {
    "trivia": ("littlebot.games.voice.trivia", "Trivia"),
    "hangman": ("littlebot.games.voice.word_game", "Hangman"),
    "twenty_questions": ("littlebot.games.voice.twenty_questions", "TwentyQuestions"),
    "riddles": ("littlebot.games.voice.riddles", "Riddles"),
    "would_you_rather": ("littlebot.games.voice.would_you_rather", "WouldYouRather"),
    "categories": ("littlebot.games.voice.categories", "Categories"),
    "two_truths": ("littlebot.games.voice.two_truths", "TwoTruths"),
    "higher_lower": ("littlebot.games.voice.higher_lower", "HigherLower"),
    "closest_wins": ("littlebot.games.voice.closest", "ClosestWins"),
}
# The party games (littlebot/games/voice/party.py): named players, turns, rounds and a lobby. The value: does the
# setup know topics, and difficulties?
PARTY_GAMES: dict[str, tuple[bool, bool]] = {
    "trivia": (True, True), "categories": (False, True), "two_truths": (False, False),
    "higher_lower": (False, False), "closest_wins": (False, False),
}
# Ways to name a game (normalized words), longest first when searching.
GAME_ALIASES: dict[str, str] = {
    "twenty questions": "twenty_questions", "20 questions": "twenty_questions", "twenty q": "twenty_questions",
    "20q": "twenty_questions", "twenty_questions": "twenty_questions", "20 q": "twenty_questions",
    "would you rather": "would_you_rather", "would you rathers": "would_you_rather", "wyr": "would_you_rather",
    "would_you_rather": "would_you_rather",
    "hangman": "hangman", "hang man": "hangman", "word guess": "hangman", "word guessing": "hangman",
    "guess the word": "hangman", "word game": "hangman", "spelling game": "hangman", "word_game": "hangman",
    "riddles": "riddles", "riddle": "riddles", "riddle game": "riddles",
    "trivia": "trivia", "quiz": "trivia", "pub quiz": "trivia", "quiz show": "trivia", "trivia game": "trivia",
    "quiz game": "trivia",
    "trivia night": "trivia", "quiz night": "trivia", "party trivia": "trivia", "family trivia": "trivia",
    "team trivia": "trivia", "multiplayer trivia": "trivia", "group trivia": "trivia", "pub trivia": "trivia",
    "categories": "categories", "category game": "categories", "scattergories": "categories",
    "scatter categories": "categories", "name five": "categories",
    "two truths and a lie": "two_truths", "two truths": "two_truths", "2 truths and a lie": "two_truths",
    "two_truths": "two_truths", "truth or lie": "two_truths",
    "higher or lower": "higher_lower", "higher lower": "higher_lower", "higher_lower": "higher_lower",
    "high or low": "higher_lower",
    "closest wins": "closest_wins", "closest_wins": "closest_wins", "closest guess": "closest_wins",
    "guess the number": "closest_wins", "estimation game": "closest_wins", "estimate game": "closest_wins",
    "guesstimate": "closest_wins",
}
# Names that mean "set it up for a group first" (the lobby: who's playing, then "start").
LOBBY_ALIASES = frozenset(("trivia night", "quiz night", "party trivia", "family trivia", "team trivia",
                           "multiplayer trivia", "group trivia", "pub trivia"))
_ALIAS_RE = re.compile(r"\b(" + "|".join(sorted((re.escape(a) for a in GAME_ALIASES), key=len, reverse=True)) + r")\b")
LEVELS = {"easy": "easy", "simple": "easy", "medium": "medium", "normal": "medium", "hard": "hard",
          "difficult": "hard", "tough": "hard", "tricky": "hard", "expert": "hard", "challenging": "hard"}
_LEVEL_RE = re.compile(r"\b(" + "|".join(LEVELS) + r")\b")
_LEAD = (r"^(?:(?:ok|okay|hey|so|um+|uh+|yes|yeah|alright|all right|littlebot|little bot|please|now|well)\s+)*")
_START = re.compile(
    _LEAD + r"(?:(?:lets|let us|can we|could we|can you|could you|i want to|i wanna|wanna|i would like to|"
    r"id like to|shall we|we should|how about we|do you want to|you want to|want to|lets go|time to|i feel like|"
    r"we want to|we wanna)\s+)?(?:play|start|do|have|begin|try|playing|starting)\s+(?P<rest>.+)$")
_HOW_ABOUT = re.compile(_LEAD + r"(?:how about|what about|time for|lets have|lets do|i want|i want some|"
                                r"we want|give me)\s+(?P<rest>.+)$")
_QUIZ_ME = re.compile(_LEAD + r"(?:(?:can you|could you|will you|please)\s+)?(?:quiz|test) me(?:\s+(?:on|about|in)"
                              r"\s+(?P<topic>.+?))?(?:\s+please)?$")
_RIDDLE_ME = re.compile(_LEAD + r"(?:(?:can you|could you|will you|please)\s+)?(?:(?:ask|give|tell) me (?:a|another|"
                                r"some|one|a few) riddles?|riddle me this)(?:\s+please)?$")
_NOT_A_GAME = re.compile(r"\b(?:song|songs|video|videos|youtube|playlist|album|radio|spotify|podcast|on the tv|"
                         r"music by|movie about|show about)\b")
_FILLER_WORDS = frozenset("a an the some of game games round another more with me us together please now please "
                          "lets play quiz trivia questions question a round instead then again too time".split())
_NOT_TOPIC = frozenset("you i we me my your our like love hate know knows think about is are was were what that this "
                       "it how why when where who do does did can could have has had ever played heard any good "
                       "favourite favorite not dont never".split())
_AGAIN = re.compile(_LEAD + r"(?:(?:lets\s+)?play (?:it )?again|again|one more(?: round| game| time)?|"
                            r"another(?: one| round| game)?|lets go again|go again|same again|rematch|"
                            r"lets do (?:it|that|another|one more)(?: again)?|play another(?: one| round)?|"
                            r"(?:i want|can we have|can we do|can we play) (?:another|one more)(?: one| round| game)?)"
                            r"(?:\s+please)?$")
_YES = re.compile(_LEAD + r"(?:yes|yeah|yep|yup|sure|ok|okay|of course|definitely|lets do it|lets go|why not|"
                          r"absolutely|yes please|you bet|go on then|sure thing)(?:\s+please)?$")
_WHO_PLAYS = re.compile(_LEAD + r"(?P<who>[a-z ]{2,60}?)\s+(?P<verb>want to|wants to|wanna|would like to|"
                                 r"are going to|are gonna|are about to)\s+play\s+(?P<rest>.+)$")
_LOBBY_CUE = re.compile(r"\b(?:with|for)\s+(?:my\s+|the\s+|some\s+|a\s+|our\s+)?(?:friends|family|kids|"
                        r"whole family|everyone|everybody|guests|group|gang|crew|people|party|bunch of us|all of us|"
                        r"us all)\b|\b(?:as a (?:family|group|team)|multiplayer|multi player|in teams|together)\b")
AGAIN_SECONDS = 120.0  # "play again" works this long after a game
OFFER_SECONDS = 45.0  # "yes" to "Want another round?" works this long
ENDED_NOTE_SECONDS = 90.0  # the brain hears how the last game ended for this long
IDLE_SECONDS = 300.0  # no move for this long: they went on to something else, and the game ends by itself


def game_id(name: Any) -> str | None:
    """The game ``name`` means ("Trivia", "20 questions", "hangman"), or None."""
    s = answers.normalize(name).replace("_", " ")
    if not s:
        return None
    if s in GAME_ALIASES:
        return GAME_ALIASES[s]
    s2 = s.replace(" ", "_")
    if s2 in GAMES:
        return s2
    m = _ALIAS_RE.search(s)
    return GAME_ALIASES[m.group(1)] if m else None


@dataclass
class StartRequest:
    """A start the fast path understood: the game, a topic and difficulty, and for a party game the setup said
    with it ("with Ali, Sara and Dad, give Sara movies, three rounds") or ``lobby`` ("trivia night", "with the
    family": ask who's playing first)."""

    game: str
    topic: str = ""
    level: str = ""
    setup: Setup | None = None
    lobby: bool = False


def parse_start(text: Any) -> tuple[str, str, str] | None:
    """(game, topic, difficulty) when ``text`` clearly asks to start a voice game, else None (see
    :func:`start_request`, which also has the players)."""
    req = start_request(text)
    return (req.game, req.topic, req.level) if req is not None else None


def start_request(text: Any) -> StartRequest | None:
    """What ``text`` asks to start, or None when it doesn't clearly ask for a voice game.

    "let's play trivia", "play hard science trivia", "start a quiz about dinosaurs", "quiz me on history",
    "give me a riddle", "how about twenty questions", "trivia time", "let's play trivia with Ali, Sara and Dad,
    give Sara movies", "Ali and Sara want to play two truths and a lie", "trivia night", "let's play categories
    with the family". Not "play baby shark" or "play a trivia song"."""
    s = answers.normalize(text)
    if not s or len(s) > 200:
        return None
    m = _QUIZ_ME.match(s)
    if m:
        topic, level = _topic_level(m.group("topic") or "")
        return StartRequest("trivia", topic, level)
    if _RIDDLE_ME.match(s):
        return StartRequest("riddles")
    rest: str | None = None
    who: list[str] | None = None
    for pattern in (_START, _HOW_ABOUT):
        m = pattern.match(s)
        if m:
            rest = m.group("rest")
            break
    if rest is None:
        m = _WHO_PLAYS.match(s)  # "Ali and Sara want to play trivia"
        if m:
            light = _light(text)
            cut = light.find(" " + m.group("verb") + " ")
            who = split_names(light[:cut] if cut > 0 else m.group("who"))
            rest = m.group("rest") if who else None
    if rest is None:
        bare = re.sub(r"\s+(?:time|please|now)$", "", re.sub(_LEAD, "", s))
        if bare in GAME_ALIASES:
            return StartRequest(GAME_ALIASES[bare], lobby=bare in LOBBY_ALIASES)
        return None
    if _NOT_A_GAME.search(rest):
        return None
    m = _ALIAS_RE.search(rest)
    if not m:
        return None
    alias = m.group(1)
    game = GAME_ALIASES[alias]
    before, after = rest[: m.start()].strip(), rest[m.end():].strip()
    lobby = alias in LOBBY_ALIASES
    setup: Setup | None = None
    if game in PARTY_GAMES:
        before, counted = _counts(before)
        raw_after = _raw_after(text, alias)
        cue = _LOBBY_CUE.search(raw_after)
        if cue:  # "with the family": who's playing comes next
            lobby = True
            raw_after = (raw_after[: cue.start()] + " " + raw_after[cue.end():]).strip(" ,")
            after = answers.normalize(raw_after)
        if after and not re.match(r"^(?:game\s+)?(?:about|on|in|of)\s+", after):
            has_topics, has_levels = PARTY_GAMES[game]
            setup = parse_setup(raw_after, topics=_trivia_topics() if has_topics else None, levels=has_levels)
            if setup is not None:
                after = ""
        if who or counted:
            setup = setup or Setup()
            setup.add = [*(who or []), *setup.add]
            setup.rounds = setup.rounds or counted.get("rounds")
            setup.total = setup.total or counted.get("total")
    topic_text = ""
    mm = re.match(r"^(?:game\s+)?(?:about|on|with|in|of|for)\s+(?P<t>.+)$", after)
    if mm:
        topic_text = mm.group("t")
        if game in PARTY_GAMES and len(topic_text.split()) > 4:
            return None  # a setup it couldn't read: the brain can call start_voice_game with the players
    elif after and not set(after.split()) <= _FILLER_WORDS | set(LEVELS):
        return None  # "play trivia pursuit with dad's friends"... too unsure: let the brain decide
    else:
        topic_text = after
    pre = [w for w in before.split() if w not in _FILLER_WORDS]
    if len(pre) > 2 or any(w in _NOT_TOPIC for w in pre):
        return None  # "do you like trivia?", "have you ever played hangman"
    topic, level = _topic_level(" ".join(pre + topic_text.split()))
    if setup is not None:
        if setup.topics and not topic:
            topic = " and ".join(setup.topics)[:60]
        if setup.level and not level:
            level = {"easier": "easy", "harder": "hard"}.get(setup.level, setup.level)
        if setup.add:
            lobby = False  # names said: straight into the game
    return StartRequest(game, topic, level, setup, lobby)


def _light(text: Any) -> str:
    """Lower case, apostrophes gone, but commas kept: the setup reads them between names."""
    s = re.sub(r"['\u2019`]", "", str(text or "").lower())
    return " ".join(re.sub(r"[^a-z0-9,&+\s]", " ", s).split())


def _raw_after(text: Any, alias: str) -> str:
    """The words after the game's name, commas kept ("with Ali, Sara and Dad, give Sara movies")."""
    light = _light(text)
    m = re.search(r"\b" + re.escape(alias) + r"\b", light)
    return light[m.end():].strip(" ,") if m else ""


def _counts(before: str) -> tuple[str, dict[str, int]]:
    """ "3 rounds of" / "ten questions of" before the game's name, taken out of ``before``."""
    s = answers.words_to_digits(before)
    m = re.search(r"\b(?P<n>\d{1,2})\s+(?P<w>rounds?|questions?|turns?)(?:\s+of)?\b", s)
    if not m:
        return before, {}
    n = int(m.group("n"))
    key = "rounds" if m.group("w").startswith(("round", "turn")) else "total"
    return (s[: m.start()] + s[m.end():]).strip(), ({key: n} if n > 0 else {})


def _trivia_topics() -> Any:
    from littlebot.games.voice.trivia import known_topic  # noqa: PLC0415

    return known_topic


def _topic_level(text: str) -> tuple[str, str]:
    s = answers.normalize(text)
    level = ""
    m = _LEVEL_RE.search(s)
    if m:
        level = LEVELS[m.group(1)]
        s = (s[: m.start()] + s[m.end():]).strip()
    words = [w for w in s.split() if w not in _FILLER_WORDS and w not in ("questions", "mode", "level")]
    return " ".join(words)[:40], level


class VoiceGames(Skill):
    """Trivia, the party games, hangman, twenty questions, riddles and would you rather, by voice, with a card on
    the screen."""

    name = "voice_games"

    def __init__(self, ctx: Any, *, now: Callable[[], float] = time.time, rng: random.Random | None = None,
                 model: Any = None, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(ctx, now=now)
        self.rng = rng or random.Random()
        self.clock = clock
        self._model_override = model  # tests: a fake model (False: never use one)
        self._claude: Any = None
        self._store: ScoreStore | None = None
        self._game: VoiceGame | None = None
        self._last: VoiceGame | None = None
        self._last_end = -1e9
        self._offer_until = -1e9
        self._moved = -1e9  # when the running game last took a move
        self._idle_timer: asyncio.TimerHandle | None = None
        self._ending = threading.Lock()  # end_quietly may come from any thread
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock: asyncio.Lock | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        # A group game with nobody named starts by asking "How many players?" ("one" plays alone; more: their names).
        self.ask_players = bool(getattr(self._cfg(), "voice_games_ask_players", True))
        bus = getattr(ctx, "bus", None)
        if bus is not None:
            bus.subscribe(Topics.STOP_ALL, lambda _e: self.end_quietly())

    # ------------------------------------------------------------ setup
    def _cfg(self) -> Any:
        cfg = getattr(getattr(self.ctx, "config", None), "voice_games", None)
        if cfg is None:
            from littlebot.core.config import VoiceGamesConfig  # noqa: PLC0415

            cfg = VoiceGamesConfig()
        return cfg

    def available(self) -> bool:
        return bool(getattr(self._cfg(), "enabled", True))

    @property
    def store(self) -> ScoreStore | None:
        if self._store is None:
            db = getattr(self.ctx, "db", None)
            if db is None:
                return None
            self._store = ScoreStore(db, now=self.now)
        return self._store

    def _model(self) -> Any:
        """The text model for fresh trivia, or None (switched off, cloud off, Claude not set up)."""
        if not getattr(self._cfg(), "use_model_questions", True):
            return None
        if self._model_override is not None:
            return self._model_override or None
        try:
            from littlebot.brain import text_model  # noqa: PLC0415

            if text_model.cloud_block(self.ctx):
                return None
            if self._claude is None:
                self._claude = text_model.make_claude(self.ctx, purpose="games")
            return None if self._claude.missing() else self._claude
        except Exception:  # noqa: BLE001 - no model: the offline bank
            log.debug("voice games: no text model", exc_info=True)
            return None

    def _remember_loop(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    async def start(self, game_id: str | None = None, **kw: Any) -> Reply | None:  # type: ignore[override]
        """With no arguments: the skill's lifecycle start (the hub). With a game: start that game and return its
        first words (``topic=``, ``difficulty=``)."""
        self._remember_loop()
        if game_id is None:
            return None
        return await self.start_game(game_id, **kw)

    async def stop(self) -> None:  # the hub's lifecycle stop: end a running game quietly (its score is kept)
        g = self._game
        if g is not None and not g.over:
            g.finish("stopped")
        self._game = None
        self._idle_off()
        for t in list(self._tasks):
            t.cancel()

    # ------------------------------------------------------------ a game nobody finishes
    def end_quietly(self) -> None:
        """End the voice game without a word: LittleBot was told "stop" or "goodbye", STOP ALL was pressed, or
        nobody has made a move for :data:`IDLE_SECONDS`. Its score is kept, its card leaves the screen, and a late
        "again" or "yes" starts nothing. Safe from any thread, and when no game runs."""
        with self._ending:
            g, self._game = self._game, None
            shown = g or self._last  # (a finished game's scoreboard goes too)
            self._last_end = self._offer_until = -1e9
            if g is not None:
                self._last = g
                g.hushed = True
        if shown is None:
            return
        loop = self._loop
        if loop is not None and loop.is_running() and not _on_loop(loop):
            try:
                loop.call_soon_threadsafe(self._put_away, shown)  # a game is only touched on the robot's loop
                return
            except RuntimeError:  # it closed this moment
                pass
        self._put_away(shown)

    def _put_away(self, g: VoiceGame) -> None:
        """The end of a game nobody finished: its result kept, its card off the screen (no words)."""
        if self._game is None:
            self._idle_off()
        g.on_tap = None
        if not g.over:
            g.finish("stopped")
            log.info("voice game %s ended without a word (stopped, or nobody was playing it any more)", g.id)
        screens = getattr(self.ctx, "screens", None)
        cur = getattr(screens, "current", None)
        if cur is not None and getattr(cur, "session", None) == g.session:
            try:
                screens.close("the game ended")
            except Exception:  # noqa: BLE001 - it leaves the screen by itself, a little later
                log.debug("voice game %s: its card could not be closed", g.id, exc_info=True)

    def _idle(self) -> bool:
        return self.now() - self._moved > IDLE_SECONDS

    def _took_a_move(self) -> None:
        """The running game took a move (or just started): it has :data:`IDLE_SECONDS` from now."""
        self._moved = self.now()
        if self._idle_timer is None and self._loop is not None and _on_loop(self._loop):
            self._idle_timer = self._loop.call_later(IDLE_SECONDS + 1.0, self._end_if_idle)

    def _end_if_idle(self) -> None:
        self._idle_timer = None
        if self._game is None or self._loop is None:
            return
        if self._idle():
            self.end_quietly()
            return
        left = min(IDLE_SECONDS, max(0.0, IDLE_SECONDS - (self.now() - self._moved)))
        self._idle_timer = self._loop.call_later(left + 1.0, self._end_if_idle)

    def _idle_off(self) -> None:
        timer, self._idle_timer = self._idle_timer, None
        if timer is not None:
            timer.cancel()

    # ------------------------------------------------------------ the games
    @property
    def active(self) -> VoiceGame | None:
        """The running game, or None (also when nobody has made a move for :data:`IDLE_SECONDS`)."""
        g = self._game
        return g if g is not None and not g.over and not self._idle() else None

    def game_for(self, session: Any) -> VoiceGame | None:
        for g in (self._game, self._last):
            if g is not None and g.session == session:
                return g
        return None

    def _make(self, gid: str, topic: str, difficulty: str, *, setup: Setup | None = None,
              lobby: bool = False) -> VoiceGame:
        module, cls = GAMES[gid]
        kind = getattr(importlib.import_module(module), cls)
        cfg = self._cfg()
        kw: dict[str, Any] = {"store": self.store, "rng": random.Random(self.rng.random()), "topic": topic,
                              "difficulty": difficulty, "now": self.now}
        if gid == "trivia":
            kw.update(model=self._model(), questions=getattr(cfg, "trivia_questions", 10))
        elif gid == "hangman":
            kw["words"] = getattr(cfg, "hangman_words", 5)
        elif gid == "riddles":
            kw["riddles"] = getattr(cfg, "riddles_per_round", 5)
        elif gid == "would_you_rather":
            kw["questions"] = getattr(cfg, "would_you_rather_per_round", 5)
        elif gid == "twenty_questions":
            kw["clock"] = self.clock
        if gid in PARTY_GAMES:
            kw.update(lobby=lobby, default_rounds=getattr(cfg, "party_rounds", 3))
            if gid == "trivia":
                kw["steals"] = getattr(cfg, "trivia_steals", True)
        g = kind(**kw)
        if setup is not None and gid in PARTY_GAMES:
            g.apply_setup(setup)  # players, rounds, topics, everyone's own topic and level (its words unsaid)
        return g

    async def start_game(self, game: str, *, topic: str = "", difficulty: str = "", setup: Setup | None = None,
                         lobby: bool = False, ask_players: bool | None = None) -> Reply:
        """Start ``game`` (any name :func:`game_id` knows), ending one already running. Never raises.

        Party games (:data:`PARTY_GAMES`) take ``setup`` (players, rounds, topics, each player's own) and ``lobby``
        (ask who's playing first, then "start")."""
        self._remember_loop()
        gid = game_id(game)
        ask = self.ask_players if ask_players is None else ask_players
        if gid in PARTY_GAMES and ask and not (setup is not None and setup.add):
            lobby = True  # nobody named yet: "How many players?" first ("one": straight into the game, alone)
        if gid is None:
            return Reply("I know trivia, categories, two truths and a lie, higher or lower, closest wins, hangman, "
                         "twenty questions, riddles and would you rather. Which one?")
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            old = self._game
            if old is not None and not old.over:
                old.finish("stopped")
                self._ended(old)
            try:
                g = self._make(gid, str(topic or "")[:60], str(difficulty or "")[:20], setup=setup,
                               lobby=lobby)
            except Exception:  # noqa: BLE001
                log.exception("voice games: could not make %s", gid)
                return Reply("Hmm, that game isn't working right now.")
            g.on_tap = lambda i, s=g.session: self._tap_soon(s, i)
            self._took_a_move()
            self._game = g
            self._offer_until = -1e9
            try:
                reply = await g.start()
            except asyncio.CancelledError:  # the person talked over it, the session ended: no half-started game
                g.finish("cancelled")
                self._game = None
                raise
            except Exception:  # noqa: BLE001
                log.exception("voice games: %s failed to start", gid)
                self._game = None
                return Reply("Hmm, that game isn't working right now.")
            log.info("voice game %s started (%s)", gid, g.status().get("topic") or "-")
        await self._after(g, reply)
        return Reply("", done=True) if g.hushed else reply  # told to stop while it was still finding its questions

    async def handle_utterance(self, text: str) -> Reply | None:
        """The person's words, before the brain: a Reply to speak now, or None (not a game move)."""
        if not self.available():
            return None
        self._remember_loop()
        if self._game is not None and self._idle():  # an old game: these words are not meant for it
            self.end_quietly()
        g = self.active
        want = start_request(text)
        if g is not None:
            if want is not None and want.game != g.id:  # "let's play hangman instead"
                return await self._start(want)
            if want is not None and getattr(g, "phase", "") == "setup":  # the lobby: "let's play trivia" = go
                said = g.apply_setup(want.setup) if want.setup is not None else []  # type: ignore[attr-defined]
                g.starting = True  # type: ignore[attr-defined]
                reply = Reply(" ".join(said))
            else:
                version = g.version
                reply = g.handle(str(text or "")[:300])
                if g.version != version:  # (twenty questions counts a question that the brain answers)
                    self._took_a_move()
            if reply is not None:
                reply = await self._play_if_starting(g, reply)
                await self._after(g, reply)
                if g.hushed:  # told to stop while it was still finding its questions
                    return Reply("", done=True)
            return reply
        if want is not None:
            return await self._start(want)
        last, now = self._last, self.now()
        offer, self._offer_until = self._offer_until, -1e9  # only the very next words can answer the offer
        if last is not None and now - self._last_end <= AGAIN_SECONDS:
            s = answers.normalize(text)
            if _AGAIN.match(s) or (now <= offer and _YES.match(s)):
                return await self.play_again(last)
        return None

    async def _start(self, want: StartRequest) -> Reply:
        return await self.start_game(want.game, topic=want.topic, difficulty=want.level, setup=want.setup,
                                     lobby=want.lobby)

    async def play_again(self, last: VoiceGame) -> Reply:
        """The same game again: the same players, rounds, topics and everyone's own topic and level."""
        level = getattr(last, "level", "") if getattr(last, "level", "") in ("easy", "medium", "hard") else ""
        players = list(getattr(last, "players", None) or [])
        if not players:  # (played alone: again alone, without asking how many)
            return await self.start_game(last.id, topic=last.topic, difficulty=level or last.difficulty,
                                         ask_players=False)
        setup = Setup(add=[p.name for p in players],
                      rounds=last.rounds if getattr(last, "rounds_said", False) else None)  # type: ignore[attr-defined]
        if last.id == "trivia":
            setup.topics = list(getattr(last, "topics", []) or [])
        for p in players:
            opts = {k: v for k, v in (("topics", list(p.topics)), ("level", p.level)) if v}
            if opts:
                setup.per_player[p.name] = opts
        return await self.start_game(last.id, topic=last.topic, difficulty=level or last.difficulty, setup=setup)

    async def _play_if_starting(self, g: VoiceGame, reply: Reply) -> Reply:
        """The lobby heard "start": the game proper begins (trivia may wait a moment for fresh questions)."""
        if not getattr(g, "starting", False):
            return reply
        first = await g.play()  # type: ignore[attr-defined]
        say = f"{reply.say} {first.say}".strip()
        return Reply(say, done=first.done, card=first.card, sound=first.sound or reply.sound)

    async def _after(self, g: VoiceGame, reply: Reply) -> None:
        if g.hushed:  # ended without a word meanwhile: nothing more is shown or offered for it
            return
        self._took_a_move()
        if g.over:
            self._ended(g)
            if "another round" in reply.say.lower() or "play again" in reply.say.lower() or \
                    "want more" in reply.say.lower():
                self._offer_until = self.now() + OFFER_SECONDS
        await self._ensure_card(g)

    def _ended(self, g: VoiceGame) -> None:
        self._last, self._last_end = g, self.now()
        if self._game is g:
            self._game = None
        g.on_tap = None

    async def _ensure_card(self, g: VoiceGame) -> None:
        """Put the game's card up unless it is already showing (it follows the game by itself)."""
        screens = getattr(self.ctx, "screens", None)
        if screens is None:
            return
        cur = getattr(screens, "current", None)
        spec = dict(g.view or g.card_spec())
        if cur is not None and getattr(cur, "session", None) == g.session and not getattr(cur, "done", False) \
                and getattr(cur, "kind", spec.get("card")) == spec.get("card"):
            return
        if g.over and cur is None:
            return  # the game ended with its card already gone: don't bring it back just to say goodbye
        await self.show(spec)
        if g.hushed:  # ended without a word while its card was on the way
            self._put_away(g)

    # ------------------------------------------------------------ taps (display thread -> the loop)
    def _tap_soon(self, session: str, index: int) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._spawn, session, index)

    def _spawn(self, session: str, index: int) -> None:
        task = asyncio.ensure_future(self._on_tap(session, index))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _on_tap(self, session: str, index: int) -> None:
        g = self.active
        if g is None or g.session != session:
            return
        try:
            reply = g.tap(index)
        except Exception:  # noqa: BLE001
            log.exception("voice game %s: a tap failed", g.id)
            return
        if reply is None:
            return
        reply = await self._play_if_starting(g, reply)
        await self._after(g, reply)
        # instead of what it was saying: a tap answers the question while it is still being read out, and the voice
        # used to read on, falling a question or two behind the screen (the robot, 2026-12-10). The sound effect goes
        # with the words, through the same voice: played beside a chat it sounded like someone talking over it.
        sound = reply.sound if getattr(self._cfg(), "sounds", True) else None
        if getattr(self.ctx, "assistant", None) is None:  # nobody to play it with the words: the speaker does
            self._sound(sound)
            sound = None
        self.announce(reply.say, kind="game", card=reply.card, replace=True, sound=sound)

    def _sound(self, name: str | None) -> None:
        if not name or not getattr(self._cfg(), "sounds", True):
            return
        audio = getattr(self.ctx, "audio", None)
        if audio is None:
            return
        try:
            task = asyncio.ensure_future(audio.play_sound(name, wait=False))
        except Exception:  # noqa: BLE001
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------ tools
    def tools(self) -> list[ToolSpec]:
        games = list(GAMES)
        return [
            tool("start_voice_game",
                 "Start a voice game with a card on the screen: trivia (a quiz with options A-D; topics like "
                 "general, history, geography, science, space, nature, movies, tv, music, sports, food, "
                 "literature, art, tech, pop culture, nostalgia, mythology, words, brands, cars, holidays, Canada, "
                 "or any topic; difficulty easy, medium or hard), categories (name something in a category "
                 "starting with a letter), two_truths (two truths and a lie: spot the lie), higher_lower (higher "
                 "or lower), closest_wins (guess a number, closest wins), hangman, twenty_questions, riddles, or "
                 "would_you_rather. Trivia, categories, two_truths, higher_lower and closest_wins are party games: "
                 "pass the players' names to take turns with scores, rounds, and for trivia each player's own "
                 "topics and difficulty; setup=true asks who's playing first. The result has the exact words to "
                 "say.",
                 {"game": {"type": "string", "enum": games},
                  "topic": {**STR, "description": "Trivia topic or hangman category, optional ('science', "
                                                  "'dinosaurs', 'animals')."},
                  "difficulty": {"type": "string", "enum": ["easy", "medium", "hard"]},
                  "players": {"type": "array", "items": STR, "maxItems": 8,
                              "description": "Party games: the players' names, in turn order ('me' is whoever "
                                             "is talking)."},
                  "rounds": {"type": "integer", "minimum": 1, "maximum": 10,
                             "description": "Party games: rounds (each player has one turn a round)."},
                  "topics": {"type": "array", "items": STR, "maxItems": 6,
                             "description": "Trivia: several topics for the whole game."},
                  "player_settings": {"type": "array", "maxItems": 8,
                                      "description": "Trivia: a player's own topics and difficulty.",
                                      "items": {"type": "object", "additionalProperties": False,
                                                "properties": {"name": STR, "topics": {"type": "array",
                                                                                       "items": STR},
                                                               "difficulty": {"type": "string",
                                                                              "enum": ["easy", "medium", "hard"]}},
                                                "required": ["name"]}},
                  "setup": {"type": "boolean", "description": "Party games: ask who's playing (and topics, "
                                                              "rounds) before starting."}},
                 ("game",)),
            tool("game_answer",
                 "Pass what the user said as their move in the running voice game: an answer (a letter A-D or the "
                 "option in trivia), a letter or word in hangman, a riddle answer, a would-you-rather pick, a "
                 "twenty-questions question or guess, a word for categories, a guess (higher, lower, a number, "
                 "the lie), or a setup change (\"add Mom\", \"give Sara movies\", \"start\"). The result says "
                 "exactly what to say.",
                 {"answer": {**STR, "description": "The user's words, as they said them."}}, ("answer",)),
            tool("game_hint", "A hint in the running voice game (trivia: fifty-fifty; hangman: a letter)."),
            tool("game_skip", "Skip the current question, word or riddle in the running voice game (it reveals the "
                              "answer and moves on)."),
            tool("stop_voice_game", "End the running voice game (the score is kept)."),
            tool("game_fix",
                 "Put right something the running voice game got wrong, when they say so: never argue, fix it. "
                 "what=last_answer: their last answer was misheard and marked wrong (said: what they really said, "
                 "like 'D' or 'elephant', when they told you); what=score or what=lives: the points or lives are "
                 "off (amount: the change, like 1 or -1, or set_to: the right number; player: whose score, in a "
                 "game with players). The result has the exact words to say.",
                 {"what": {"type": "string", "enum": ["last_answer", "score", "lives"]},
                  "said": {**STR, "description": "What they really answered, if they said."},
                  "amount": {"type": "integer", "description": "The change: 1 gives one back, -1 takes one."},
                  "set_to": {"type": "integer", "description": "The right number of points or lives."},
                  "player": {**STR, "description": "Whose score (a player's name, or 'me')."}},
                 required=["what"]),
            tool("game_scores", "The voice games' high scores and best streaks ('what's my high score in trivia').",
                 {"game": {"type": "string", "enum": games}}),
        ]

    async def run(self, tool_name: str, args: dict[str, Any]) -> str:
        args = args if isinstance(args, dict) else {}
        self._remember_loop()
        if tool_name == "start_voice_game":
            gid = game_id(args.get("game"))
            if gid is None:
                return err("unknown game: use " + ", ".join(GAMES))
            topic = _text_arg(args.get("topic"), 60)
            level = _text_arg(args.get("difficulty"), 12).lower()
            if level and level not in ("easy", "medium", "hard"):
                level = LEVELS.get(level, "")
            setup = _tool_setup(args) if gid in PARTY_GAMES else None
            lobby = gid in PARTY_GAMES and args.get("setup") is True
            reply = await self.start_game(gid, topic=topic, difficulty=level, setup=setup, lobby=lobby)
            return self._said(reply)
        if tool_name == "game_scores":
            raw = args.get("game")
            gid = game_id(raw) if raw not in (None, "") else None
            if raw not in (None, "") and gid is None:
                return err("unknown game")
            store = self.store
            if store is None:
                return err("scores aren't available")
            return ok(store.summary(gid))
        g = self.active
        if g is None:
            if tool_name == "stop_voice_game":
                return err("no voice game is running")
            return err("no voice game is running: start one with start_voice_game")
        if tool_name == "game_answer":
            text = _text_arg(args.get("answer"), 300)
            if not text:
                return err("say what the user answered")
            if g.id == "twenty_questions" and answers.normalize(text) and _is_20q_move(g, text):
                result = g.answer_tool(text)  # type: ignore[attr-defined]
                self._took_a_move()
                if g.over:
                    self._ended(g)
                await self._ensure_card(g)
                return result
            reply = g.handle(text)
            if reply is None:
                if getattr(g, "phase", "") == "setup":
                    return err(f"{g.title} is being set up: ask who's playing, or say start")
                return err(f"that isn't a move in {g.title}: {_nudge(g.id)}")
            reply = await self._play_if_starting(g, reply)
            await self._after(g, reply)
            return self._said(reply)
        if tool_name == "game_fix":
            amount, set_to = args.get("amount"), args.get("set_to")
            reply = g.fix(_text_arg(args.get("what"), 20), said=_text_arg(args.get("said"), 80),
                          amount=amount if isinstance(amount, int) and not isinstance(amount, bool) else None,
                          set_to=set_to if isinstance(set_to, int) and not isinstance(set_to, bool) else None,
                          player=_text_arg(args.get("player"), 20))
            if reply is None:
                return err(f"nothing like that to fix in {g.title} just now; say so kindly and carry on")
            await self._after(g, reply)
            return self._said(reply)
        if getattr(g, "phase", "") == "setup" and tool_name in ("game_hint", "game_skip"):
            reply = g.handle("hint" if tool_name == "game_hint" else "skip") or Reply(g.repeat())
            reply = await self._play_if_starting(g, reply)
        elif tool_name == "game_hint":
            reply = g.hint()
        elif tool_name == "game_skip":
            reply = g.skip()
        elif tool_name == "stop_voice_game":
            reply = g.stop()
        else:
            return err(f"{self.name} has no tool called {str(tool_name)[:40]}")
        await self._after(g, reply)
        return self._said(reply)

    def _said(self, reply: Reply) -> str:
        self._sound(reply.sound)
        if not reply.say:  # told to stop while the game was still finding its questions
            return ok("they stopped the game: say nothing about it")
        return ok(f"say exactly: {reply.say}")

    # ------------------------------------------------------------ for the brain
    def prompt_note(self) -> str:
        return (
            "Voice games: trivia (22 topics like history, science, movies, music, sports, pop culture, "
            "nostalgia, or any topic; easy, medium or hard), the party games categories, two truths and a lie, "
            "higher or lower and closest wins, plus hangman, twenty questions, riddles and would you rather. "
            "Trivia and the party games take named players in turns with scores and rounds (\"trivia with Ali, "
            "Sara and Dad, give Sara movies\", \"trivia night\" asks who's playing first). "
            "When the user wants to play (\"let's play trivia\", \"quiz me on history\", \"give me a riddle\"), "
            "call start_voice_game and say exactly the words it returns. While a game is on, its answers are usually "
            "judged before you hear them; if one reaches you, pass it to game_answer and say exactly what it returns. "
            "When they say the game got something wrong (it misheard their answer and marked it wrong, the score "
            "or the lives are off), never argue or explain: call game_fix and say exactly what it returns. "
            "Use game_hint, game_skip or stop_voice_game when they ask for a hint, to skip or to stop, and "
            "game_scores for \"what's my high score\". During a game you are the game show host: warm, quick and a "
            "little theatrical, calling players by name, cheering right answers, teasing gently on wrong ones, "
            "building suspense for the winner. Keep game chat to a line or two.")

    def context_note(self) -> str:
        g = self.active
        if g is not None:
            return g.describe()
        last = self._last
        if last is not None and self.now() - self._last_end <= ENDED_NOTE_SECONDS:
            return last.describe()
        return ""

    def status(self) -> dict[str, Any]:
        g = self.active
        return {"name": self.name, "available": self.available(), "active": g.status() if g is not None else None,
                "games": [{"id": k, "name": NAMES.get(k, k)} for k in GAMES]}


def _on_loop(loop: asyncio.AbstractEventLoop) -> bool:
    """This thread is the one that runs ``loop``."""
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False


def _text_arg(value: Any, limit: int) -> str:
    if value is None or isinstance(value, (dict, list, tuple, set, bool)):
        return ""
    return " ".join(str(value).split())[:limit]


def _tool_setup(args: dict[str, Any]) -> Setup | None:
    """A party game's setup from start_voice_game's arguments (players, rounds, topics, player_settings)."""
    setup = Setup()
    players = args.get("players")
    if isinstance(players, list):
        setup.add = [n for n in (_text_arg(p, 20) for p in players[:8]) if n]
    rounds = args.get("rounds")
    if isinstance(rounds, int) and not isinstance(rounds, bool) and rounds > 0:
        setup.rounds = min(rounds, 10)
    topics = args.get("topics")
    if isinstance(topics, list):
        setup.topics = [t for t in (_text_arg(x, 40) for x in topics[:6]) if t]
    per = args.get("player_settings")
    for item in per[:8] if isinstance(per, list) else []:
        if not isinstance(item, dict):
            continue
        name = _text_arg(item.get("name"), 20)
        if not name:
            continue
        opts: dict[str, Any] = {}
        its = item.get("topics")
        if isinstance(its, list):
            opts["topics"] = [t for t in (_text_arg(x, 40) for x in its[:4]) if t]
        elif isinstance(its, str) and its.strip():
            opts["topics"] = [_text_arg(its, 40)]
        lvl = _text_arg(item.get("difficulty"), 12).lower()
        if lvl in ("easy", "medium", "hard"):
            opts["level"] = lvl
        if opts.get("topics") or opts.get("level"):
            setup.per_player[name] = opts
            if name.lower() not in {a.lower() for a in setup.add}:
                setup.add.append(name)
    return None if setup.empty() else setup


def _is_20q_move(g: VoiceGame, text: str) -> bool:
    """Twenty questions' tool path takes questions and guesses; commands (hint, stop) go through handle()."""
    from littlebot.games.voice.base import command  # noqa: PLC0415

    return command(text) is None


def _nudge(gid: str) -> str:
    return {
        "trivia": "ask them to answer A, B, C or D (or say hint, skip or stop)",
        "hangman": "ask them for a letter or the whole word",
        "riddles": "ask them for their answer, or offer a hint",
        "would_you_rather": "ask which of the two they'd pick",
        "twenty_questions": "answer it yourself if it's a yes/no question",
        "categories": "ask for something in the category starting with the letter (or say hint, skip or stop)",
        "two_truths": "ask which statement is the lie: one, two or three",
        "higher_lower": "ask them to say higher or lower",
        "closest_wins": "ask for their number guess",
    }.get(gid, "steer them back to the game")


__all__ = ["GAMES", "GAME_ALIASES", "IDLE_SECONDS", "PARTY_GAMES", "StartRequest", "VoiceGames", "game_id",
           "parse_start", "start_request"]
