"""Party play (littlebot/games/voice/party.py) and the party games: the setup said out loud (players, rounds,
difficulty, topics for everyone or per player), multi-player trivia (turns, scores, steals, rounds, the winner),
the lobby, the new games' local judging (categories, two truths and a lie, higher or lower, closest wins), the
party card, and the skill starting all of it by voice and by tool."""

from __future__ import annotations

import json
from typing import Any

import pygame
import pytest

from littlebot.games.voice import answers
from littlebot.games.voice.categories import GROWN_UP, Categories, _find, letters_for
from littlebot.games.voice.closest import ClosestWins, load as closest_questions
from littlebot.games.voice.higher_lower import HigherLower, direction
from littlebot.games.voice.party import SELF_NAME, Player, final_words, parse_setup, split_names, standings
from littlebot.games.voice.scores import score_words
from littlebot.games.voice.skill import GAMES, PARTY_GAMES, VoiceGames, parse_start, start_request
from littlebot.games.voice.trivia import CATEGORIES, Trivia, known_topic, shifted
from littlebot.games.voice.two_truths import TwoTruths
from littlebot.screens import base
from littlebot.screens.base import RecordingHost
from littlebot.screens.cards import _gamekit as gk
from littlebot.screens.cards import party as party_card
from voice_game_helpers import rng, store

SENTINEL = (255, 0, 255)


def said(result: str) -> str:
    assert result.startswith("ok: say exactly: "), result
    return result[len("ok: say exactly: "):]


def setup(text: str, *, known: list[str] | None = None, playing: bool = False, topics: bool = True):
    return parse_setup(text, known=known, topics=known_topic if topics else None, levels=True, playing=playing)


@pytest.fixture
def sk(ctx):
    s = VoiceGames(ctx, rng=rng(), model=False)
    s.ask_players = False  # (the question "How many players?" has its own tests below)
    return s


# ---------------------------------------------------------------- names and the setup's words
@pytest.mark.parametrize("text, names", [
    ("Ali, Sara and Dad", ["Ali", "Sara", "Dad"]), ("me and my dad", [SELF_NAME, "Dad"]),
    ("Uncle Bob & Jo", ["Uncle Bob", "Jo"]), ("ali sara", ["Ali", "Sara"]),
    ("what time is it", None), ("easy", None),
])
def test_player_names(text, names):
    assert split_names(text, lambda w: w in ("easy", "hard")) == names


def test_players_are_added_and_removed():
    s = setup("Ali, Sara and Dad are playing")
    assert s is not None and s.add == ["Ali", "Sara", "Dad"]
    assert setup("add Mom").add == ["Mom"] and setup("Grandma wants to play").add == ["Grandma"]
    assert [n.lower() for n in setup("Dad's out", known=["Ali", "Dad"]).remove] == ["dad"]
    assert [n.lower() for n in setup("remove Ali", known=["Ali", "Dad"]).remove] == ["ali"]
    assert setup("players are Ali and Mo").add == ["Ali", "Mo"]


@pytest.mark.parametrize("text, rounds, total", [
    ("three rounds", 3, None), ("5 rounds", 5, None), ("ten questions", None, 10),
    ("2 questions each", 2, None), ("a short game", 2, None),
])
def test_rounds(text, rounds, total):
    s = setup(text)
    assert s is not None and s.rounds == rounds and s.total == total


@pytest.mark.parametrize("text, level", [
    ("hard", "hard"), ("make it easy", "easy"), ("medium difficulty", "medium"), ("make it harder", "harder"),
    ("easier questions please", "easier"),
])
def test_difficulty_words(text, level):
    s = setup(text)
    assert s is not None and s.level == level


def test_topics_for_everyone():
    s = setup("categories are science and history")
    assert s is not None and s.topics == ["science", "history"]
    s = setup("let's do movies, music and sports")
    assert s is not None and s.topics == ["movies", "music", "sports"]


def test_topics_and_levels_per_player():
    s = setup("give Sara movies and Dad sports", known=["Ali", "Sara", "Dad"])
    assert s is not None and s.per_player == {"Sara": {"topics": ["movies"]}, "Dad": {"topics": ["sports"]}}
    s = setup("Sara gets easy movies", known=["Sara"])
    assert s.per_player == {"Sara": {"topics": ["movies"], "level": "easy"}}
    s = setup("hard questions for Ali", known=["Ali"])
    assert s.per_player == {"Ali": {"level": "hard"}}
    s = setup("Sara wants dinosaurs", known=["Sara"])  # a free topic, said clearly
    assert s.per_player == {"Sara": {"topics": ["dinosaurs"]}}
    assert setup("Dad is tired", known=["Dad"]) is None  # not a topic


def test_during_a_game_only_clear_changes_count():
    assert setup("B", known=["Ali"], playing=True) is None
    assert setup("Jupiter", known=["Ali"], playing=True) is None
    assert setup("give Ali history", known=["Ali"], playing=True).per_player == {"Ali": {"topics": ["history"]}}
    assert setup("Mom wants to play", known=["Ali"], playing=True).add == ["Mom"]


def test_a_whole_setup_in_one_go():
    s = setup("Ali, Sara and Dad are playing, three rounds, hard, give Sara movies and Dad gets easy sports")
    assert s is not None and s.add == ["Ali", "Sara", "Dad"] and s.rounds == 3 and s.level == "hard"
    assert s.per_player == {"Sara": {"topics": ["movies"]}, "Dad": {"topics": ["sports"], "level": "easy"}}


def test_there_are_many_categories_and_levels_shift():
    assert len(CATEGORIES) >= 20
    assert shifted("medium", "harder") == "hard" and shifted("hard", "harder") == "hard"
    assert shifted("medium", "easier") == "easy" and shifted("easy", "hard") == "hard"


# ---------------------------------------------------------------- starting by voice
@pytest.mark.parametrize("text, game, players, lobby", [
    ("let's play trivia with Ali, Sara and Dad", "trivia", ["Ali", "Sara", "Dad"], False),
    ("Ali and Sara want to play trivia", "trivia", ["Ali", "Sara"], False),
    ("me and dad want to play two truths and a lie", "two_truths", [SELF_NAME, "Dad"], False),
    ("trivia night", "trivia", [], True), ("let's do quiz night", "trivia", [], True),
    ("let's play trivia with the family", "trivia", [], True),
    ("let's play categories with friends", "categories", [], True),
    ("let's play closest wins with Mom and Dad", "closest_wins", ["Mom", "Dad"], False),
    ("how about scattergories", "categories", [], False), ("let's play higher or lower", "higher_lower", [], False),
    ("let's play guess the number", "closest_wins", [], False),
])
def test_party_starts(text, game, players, lobby):
    req = start_request(text)
    assert req is not None and req.game == game and req.lobby == lobby
    assert (req.setup.add if req.setup else []) == players


def test_a_start_with_the_whole_setup():
    req = start_request("can we play trivia with Ali, Sara and Dad, categories are science and history, 2 rounds, "
                        "give Sara movies")
    assert req is not None and req.setup is not None
    assert req.setup.add == ["Ali", "Sara", "Dad"] and req.setup.topics == ["science", "history"]
    assert req.setup.rounds == 2 and req.setup.per_player == {"Sara": {"topics": ["movies"]}}
    assert start_request("let's play 3 rounds of trivia").setup.rounds == 3
    assert parse_start("let's play trivia, hard") == ("trivia", "", "hard")
    assert parse_start("let's play trivia with animals") == ("trivia", "animals", "")  # a topic, not a name
    assert parse_start("let's play hangman with animals") == ("hangman", "animals", "")


# ---------------------------------------------------------------- multi-player trivia
async def _trivia(ctx, players, **kw) -> Trivia:
    g = Trivia(store=store(ctx), rng=rng(), players=players, **kw)
    await g.start()
    return g


def _right(g: Trivia) -> str:
    return "ABCD"[g.current.answer]


def _wrong(g: Trivia) -> str:
    return "ABCD"[(g.current.answer + 1) % 4]


async def test_turns_rotate_and_rounds_set_the_length(ctx):
    g = await _trivia(ctx, ["Ali", "Sara", "Dad"], rounds=2, steals=False)
    assert g.total == 6 and g.multi and g.current_player().name == "Ali"
    assert g.last_say.startswith("Welcome to Trivia Night! Ali, Sara and Dad: 2 rounds")
    r = g.handle(_right(g))
    assert "Sara" in r.say and g.current_player().name == "Sara"
    assert [p.score for p in g.players] == [10, 0, 0]
    g.handle(_wrong(g))
    r = g.handle(_right(g))
    assert "End of round 1!" in r.say and "Final round!" in r.say and g.current_player().name == "Ali"
    for _ in range(2):
        g.handle(_right(g))
    r = g.handle(_wrong(g))
    assert r.done and g.over and "And the winner is... Ali, with 20 points!" in r.say
    assert r.card["card"] == "party" and r.card["mode"] == "final"
    assert [row["name"] for row in r.card["players"]][:1] == ["Ali"]
    best = g.store.best("trivia")
    assert best["detail"]["winner"] == "Ali" and best["detail"]["players"] == {"Ali": 20, "Sara": 10, "Dad": 10}


async def test_a_steal(ctx):
    g = await _trivia(ctx, ["Ali", "Sara"], rounds=1, steals=True)
    answer = g.current.answer
    r = g.handle(_wrong(g))
    assert "Sara, steal it for 5 points!" in r.say and g.stealer.name == "Sara"
    assert g.hint().say.startswith("No hints on a steal")
    r = g.handle("ABCD"[answer])
    assert r.say.startswith("Stolen!") and [p.score for p in g.players] == [0, 5]
    assert g.current_player().name == "Sara" and g.stealer is None


async def test_each_player_gets_their_own_topic_and_level(ctx):
    g = await _trivia(ctx, ["Ali", "Sara", "Dad"], rounds=3, steals=False,
                      player_options={"Sara": {"topics": ["movies"]}, "Dad": {"level": "easy"}}, difficulty="hard")
    seen: dict[str, list[tuple[str, str]]] = {"Ali": [], "Sara": [], "Dad": []}
    while not g.over:
        p = g.current_player()
        seen[p.name].append((g.current.category, g.current.difficulty))
        g.handle(_right(g))
    assert all(cat == "movies" for cat, _ in seen["Sara"])
    assert all(level == "easy" for _, level in seen["Dad"])
    assert all(level == "hard" for _, level in seen["Ali"])


async def test_setup_changes_during_the_game(ctx):
    g = await _trivia(ctx, ["Ali", "Sara"], rounds=2)
    r = g.handle("give Sara history")
    assert r is not None and "Sara gets history!" in r.say and g.players[1].topics == ["history"]
    r = g.handle("Mom wants to play")
    assert r is not None and "Mom is in!" in r.say and len(g.players) == 3
    assert g.handle("what a lovely day") is None


async def test_one_player_is_solo_trivia_as_before(ctx):
    g = await _trivia(ctx, ["Ali"], questions=10)
    assert not g.multi and g.last_say.startswith("Trivia time! 10 questions.")
    g2 = await _trivia(ctx, None, rounds=5)
    assert g2.total == 5  # "5 rounds" alone: five questions


def test_host_words():
    a, b, c = Player("Ali", score=20), Player("Sara", score=30), Player("Dad", score=10)
    assert standings([a, b, c]) == "Sara 30, Ali 20 and Dad 10"
    assert final_words([a, b, c]).startswith("And the winner is... Sara, with 30 points!")
    tie = final_words([Player("Ali", score=20), Player("Sara", score=20)])
    assert "tie" in tie.lower() and "Ali" in tie and "Sara" in tie


# ---------------------------------------------------------------- the lobby, through the skill
async def test_the_lobby(sk):
    r = await sk.handle_utterance("trivia night")
    assert r.say.startswith("Welcome to Trivia Night! How many players?") and r.card["mode"] == "lobby"
    g = sk.active
    assert g.phase == "setup"
    assert (await sk.handle_utterance("Ali, Sara and Mom")).say.startswith("Ali, Sara and Mom are in!")
    assert "Topics: science & history" in (await sk.handle_utterance("categories are science and history")).say
    assert (await sk.handle_utterance("give Sara movies")).say.startswith("Sara gets movies!")
    assert (await sk.handle_utterance("make it hard")).say.startswith("Hard it is!")
    assert (await sk.handle_utterance("two rounds")).say.startswith("2 rounds.")
    assert "Trivia Night" in sk.context_note() and "Sara" in sk.context_note()
    r = await sk.handle_utterance("start")
    assert r.say.startswith("Welcome to Trivia Night! Ali, Sara and Mom: 2 rounds") and g.phase == "play"
    assert g.total == 6 and g.level == "hard" and g.players[1].topics == ["movies"]


async def test_just_start_from_the_lobby_plays_solo(sk):
    await sk.handle_utterance("trivia night")
    r = await sk.handle_utterance("just start")
    assert r.say.startswith("Trivia time!") and sk.active.phase == "play" and not sk.active.multi


async def test_a_spoken_start_with_players_and_play_again(sk, clock_ok=None):
    r = await sk.handle_utterance("let's play trivia with Ali and Sara, give Sara movies, Ali gets easy questions, "
                                  "1 round")
    g = sk.active
    assert r.say.startswith("Welcome to Trivia Night! Ali and Sara: 1 round") and g.total == 2
    while not g.over:
        await sk.handle_utterance("ABCD"[g.current.answer])
    r = await sk.handle_utterance("play again")
    g2 = sk.active
    assert g2 is not g and [p.name for p in g2.players] == ["Ali", "Sara"] and g2.rounds == 1
    assert g2.players[1].topics == ["movies"] and g2.players[0].level == "easy"
    assert all(p.score == 0 for p in g2.players)


async def test_the_tool_start_with_players(sk):
    out = await sk.run("start_voice_game", {"game": "trivia", "players": ["Ali", "Sara"], "rounds": 2,
                                            "topics": ["science", "space"],
                                            "player_settings": [{"name": "Sara", "topics": ["music"],
                                                                 "difficulty": "easy"}]})
    words = said(out)
    g = sk.active
    assert words.startswith("Welcome to Trivia Night!") and g.total == 4 and g.topics == ["science", "space"]
    assert g.players[1].topics == ["music"] and g.players[1].level == "easy"
    out = await sk.run("start_voice_game", {"game": "two_truths", "setup": True})
    assert "How many players?" in said(out) and sk.active.phase == "setup"
    assert said(await sk.run("game_answer", {"answer": "Mom and Dad"})).startswith("Mom and Dad are in!")
    assert said(await sk.run("game_answer", {"answer": "start"})).startswith("Welcome to Two Truths and a Lie!")


def test_the_tools_list_the_party_games(sk):
    start = sk.tools()[0]["parameters"]["properties"]
    assert set(PARTY_GAMES) <= set(start["game"]["enum"]) and start["players"]["type"] == "array"
    assert set(start["player_settings"]["items"]["properties"]) == {"name", "topics", "difficulty"}
    assert "game show host" in sk.prompt_note()
    json.dumps(sk.tools())
    assert len(GAMES) == 9


# ---------------------------------------------------------------- categories
async def _cats(ctx, **kw) -> Categories:
    g = Categories(store=store(ctx), rng=rng(), **kw)
    await g.start()
    return g


def _word(g: Categories) -> str:
    return next(w for w in g.cat["words"] if w.startswith(g.letter) and w not in g.used)


async def test_categories_judging(ctx):
    g = await _cats(ctx, turns=4)
    w = _word(g)
    r = g.handle(w)
    assert "10 points" in r.say and g.score == 10
    letter, cat = g.letter, g.cat
    wrong = next(x for x in ("zebra", "banana", "quilt", "xylophone") if x[0] != letter)
    r = g.handle(wrong)
    assert "start with" in r.say and "One more try" in r.say and g.score == 10
    g.used.add(_word(g))
    again = next(iter(u for u in g.used if u.startswith(g.letter)))
    assert "been said already" in g.handle(again).say
    assert g.handle("what does that mean") is None  # chat, for the AI
    assert g.cat is cat


async def test_categories_other_category_and_house_rules(ctx):
    g = await _cats(ctx, turns=4)
    other = next(c for c in g.cats if c is not g.cat)
    in_other = [w for w in other["words"] if w.startswith(g.letter) and not any(
        answers.close(w, x) for x in g.cat["words"])]
    if in_other:
        assert f"is {other['say']}" in g.handle(in_other[0]).say
    g2 = await _cats(ctx, turns=4)
    made_up = g2.letter + "zorbleflip"
    r = g2.handle(made_up)
    assert "allow it" in r.say and g2.score == 5


async def test_littlebot_never_names_a_drink_for_grown_ups(ctx):
    """Passing on "a drink beginning with W" got "I'd have said whisky and wine", to whoever was playing."""
    g = await _cats(ctx, turns=30)
    drinks = next(c for c in g.cats if c["id"] == "drink")
    assert GROWN_UP <= {w for c in g.cats for w in c["words"]}  # each is on the list: a grown-up's answer counts
    for level in ("easy", "medium", "hard"):
        for letter in letters_for(drinks, level, set()):
            assert any(w[0] == letter and w not in GROWN_UP for w in drinks["words"]), letter
    for letter in sorted({w[0] for w in drinks["words"]}):
        g.cat, g.letter, g.used = drinks, letter, set()
        for _ in range(12):
            assert not GROWN_UP & set(g._examples())
    g.cat, g.letter, g.tries, g.hinted, g.used = drinks, "w", 0, False, {"water"}
    assert "Anything that starts with the letter" in g.hint().say  # nothing it would say: no "W-I, 4 letters"
    before = g.score
    assert "10 points" in g.handle("wine").say and g.score == before + 10
    for said, taken in (("whiskey", "whisky"), ("beers", "beer"), ("bear", None), ("gym", None)):
        assert _find(said, drinks["words"]) == taken


async def test_a_request_is_no_answer_in_categories(ctx):
    g = await _cats(ctx, turns=4)
    g.letter = "p"
    assert g.handle("play baby shark") is None and g.score == 0 and g.tries == 0


async def test_categories_hint_halves_and_players_take_turns(ctx):
    g = await _cats(ctx, players=["Ali", "Sara"], rounds=1, difficulty="easy")
    assert g.level == "easy" and g.current_player().name == "Ali"
    assert "Half points" in g.hint().say
    r = g.handle(_word(g))
    assert "5 points for Ali" in r.say and g.current_player().name == "Sara"
    r = g.skip()
    assert r.done and "And the winner is... Ali" in r.say


# ---------------------------------------------------------------- two truths and a lie
async def test_two_truths_judging(ctx):
    g = TwoTruths(store=store(ctx), rng=rng(), turns=3)
    await g.start()
    lie = g.lie
    r = g.handle(f"number {lie + 1}")
    assert "was the lie" in r.say and g.score == 10
    truth = (g.lie + 1) % 3
    r = g.handle("ABC"[truth])
    assert "is true" in r.say and g.score == 10
    assert g.hint().say and len(g.removed) == 1 and g.removed[0] != g.lie
    r = g.tap(g.lie)
    assert r.done and g.score == 15  # half points after the hint


# ---------------------------------------------------------------- higher or lower
@pytest.mark.parametrize("text, want", [
    ("higher", 1), ("lower", -1), ("it's bigger", 1), ("smaller I think", -1), ("more", 1),
    ("not higher", None), ("higher or lower", None), ("what", None), ("No, higher!", 1), ("No. Lower", -1),
])
def test_higher_or_lower_words(text, want):
    assert direction(text) == want


def test_a_deck_with_its_own_words():
    deck = {"up": "later", "down": "earlier", "up_words": ["newer", "after"], "down_words": ["older", "before"]}
    assert direction("later", deck) == 1 and direction("older", deck) == -1 and direction("before", deck) == -1


async def test_higher_or_lower_scores(ctx):
    g = HigherLower(store=store(ctx), rng=rng(), turns=3)
    await g.start()
    up = g.next["value"] > g.shown["value"]
    r = g.handle("higher" if up else "lower")
    assert g.score == 10 and r.sound == "success"
    up = g.next["value"] > g.shown["value"]
    g.tap(1 if up else 0)  # tile 0 is up, tile 1 is down: the wrong one
    assert g.score == 10


# ---------------------------------------------------------------- closest wins
@pytest.mark.parametrize("text, n", [
    ("1.5 million", 1_500_000), ("nineteen sixty nine", 1969), ("5k", 5000), ("about 300", 300),
    ("two hundred and six", 206), ("I think 42", 42), ("hello there", None),
    ("four and a half billion", 4_500_000_000), ("half a million", 500_000), ("a million and a half", 1_500_000),
    ("two and a quarter", 2.25), ("three and three quarters", 3.75),
])
def test_spoken_numbers(text, n):
    assert answers.spoken_number(text) == n


async def test_closest_wins_with_players(ctx):
    g = ClosestWins(store=store(ctx), rng=rng(), players=["Ali", "Sara", "Dad"], rounds=2)
    await g.start()
    a = g.current["a"]
    first = g.current_player().name
    assert first == "Ali" and g.handle("banana") is None
    g.handle(str(a * 3 + 10))
    g.handle(str(a))  # Sara: spot on
    r = g.handle(str(a * 2 + 5))
    assert "Bullseye" in r.say and g.players[1].score == 20 and g.players[0].score == 0
    assert g.current_player().name == "Sara"  # the next question starts with the next player
    b = g.current["b"] if "b" in g.current else g.current["a"]
    g.handle(str(b + 1))
    g.handle(str(b + 1))
    r = g.handle(str(b * 5 + 100))
    assert r.done and "share" in r.say.lower() or "Closest" in r.say or "tie" in r.say.lower()


async def _closest(ctx, about, **kw):
    g = ClosestWins(store=store(ctx), rng=rng(), **kw)
    await g.start()
    g.current = next(q for q in closest_questions() if about in q["q"])
    return g


@pytest.mark.parametrize("said, points", [
    ("4.5 billion", 20), ("four and a half billion", 20), ("four and a half", 20), ("4.5", 20), ("five", 5),
    ("four billion years", 5), ("half a billion", 0), ("five hundred million", 0), ("a hundred", 0),
])
async def test_how_many_billion_years_can_be_said_either_way(ctx, said, points):
    """ "How many billion years old is the Earth?" "4.5 billion." "Way off! It's about 4.5 billion years." """
    g = await _closest(ctx, "How many billion years")
    assert g.handle(said) is not None and g.score == points


async def test_the_billions_are_shared_by_every_player(ctx):
    g = await _closest(ctx, "How many billion years", players=["Ali", "Sara"], rounds=2)
    assert g.handle("four billion").say.startswith("Ali says 4 billion.")
    r = g.handle("9")
    assert g.players[0].score == 10 and "Closest: Ali, with 4 billion" in r.say


@pytest.mark.parametrize("about, said, points", [
    ("Titanic sink", "1912", 20), ("Titanic sink", "1910", 10), ("Titanic sink", "1930", 5),
    ("Titanic sink", "2000", 0), ("land on the Moon", "1800", 0), ("land on the Moon", "nineteen seventy", 10),
    ("Harry Potter", "1800", 0),
])
async def test_a_year_is_judged_in_years(ctx, about, said, points):
    """The year 1800 is within 10% of 1969: "Not bad!" for the Moon landing."""
    g = await _closest(ctx, about)
    g.handle(said)
    assert g.score == points


async def test_a_year_is_said_as_a_year(ctx):
    g = await _closest(ctx, "Titanic sink", players=["Ali", "Sara"], rounds=2)
    assert "it was after 18" in g.hint().say
    assert g.handle("1905").say.startswith("Ali says 1905.")


async def test_closest_wins_alone(ctx):
    g = ClosestWins(store=store(ctx), rng=rng(), turns=2)
    await g.start()
    a = g.current["a"]
    r = g.handle(str(a))
    assert r.say.startswith("Bullseye!") and g.score == 20
    a = g.current["a"]
    g.handle(str(a * 10 + 100))
    assert g.score == 20 and g.over


# ---------------------------------------------------------------- the party card
@pytest.fixture
def surf():
    return pygame.Surface((base.W, base.H))


def test_the_party_card_is_internal():
    types = base.card_types()
    assert "party" in types and not types["party"].offered


async def test_every_party_sample_draws(ctx, surf):
    for spec in party_card.SAMPLES:
        card = await base.build(dict(spec), ctx, RecordingHost())
        assert card is not None
        for dt in (0.0, 0.3, 1.0):
            surf.fill(SENTINEL)
            card.update(dt)
            card.draw(surf)
            assert pygame.mask.from_threshold(surf, SENTINEL, (1, 1, 1, 255)).count() == 0
        assert card.describe() and card.status()["kind"] == "party"


async def test_the_party_card_follows_two_truths_and_taps_answer(ctx, surf):
    g = TwoTruths(store=store(ctx), rng=rng(), players=["Ali", "Sara"], rounds=1)
    await g.start()
    host = RecordingHost()
    card = await gk.build_for(party_card.PartyCard, dict(g.view), ctx, host)
    assert card.game is g
    card.update(0.1)
    card.draw(surf)
    taps: list[int] = []
    g.on_tap = taps.append
    _, area = party_card.layout(card.view)
    rects = party_card.option_rects(3, area)
    assert card.tap(*rects[2].center) and taps == [2]
    g.handle(str(g.lie + 1))
    g.handle(str(g.lie + 1))
    card.update(gk.REVEAL_S + 0.2)
    card.draw(surf)
    assert g.over and card.view["mode"] == "final" and "final scores" in card.describe()


async def test_trivia_with_players_draws_on_the_quiz_card(ctx, surf):
    from littlebot.screens.cards import quiz  # noqa: PLC0415

    g = await _trivia(ctx, ["Ali", "Sara"], rounds=1)
    card = await gk.build_for(quiz.QuizCard, dict(g.view), ctx, RecordingHost())
    card.update(0.1)
    surf.fill(SENTINEL)
    card.draw(surf)
    assert card.view["turn"] == "Ali" and card.view["players"][0]["name"] == "Ali"
    taps: list[int] = []
    g.on_tap = taps.append
    assert card.tap(*quiz.tile_rect(g.current.answer, party=True).center) and taps == [g.current.answer]


# ---------------------------------------------------------------- scores
def test_score_words_name_the_winner():
    row: dict[str, Any] = {"score": 40, "out_of": 9, "detail": {"players": {"Ali": 40, "Sara": 20},
                                                                "winner": "Ali", "right": 4}}
    assert score_words("trivia", row) == "40 points, by Ali"
    assert score_words("categories", {"score": 30, "out_of": 8, "detail": {}}) == "30 points"


# ---------------------------------------------------------------- "How many players?" first
@pytest.mark.parametrize("text, n", [
    ("one", 1), ("just me", 1), ("by myself", 1), ("only one", 1), ("three", 3), ("2 players", 2),
    ("there are four of us", 4), ("the two of us", 2), ("Ali, Sara and Dad", None), ("me and Dad", None),
    ("start", None), ("what time is it", None), ("we have two players", 2), ("two people are playing", 2),
    ("there's two of us", 2), ("to", 2), ("too", 2), ("I think two", 2), ("it's just me", 1),
])
def test_how_many_players(text, n):
    from littlebot.games.voice.party import player_count

    assert player_count(text) == n


async def test_a_group_game_asks_how_many_then_the_names(ctx):
    """Asked for at the start of trivia and the other group games (the owner, 2026-12-09): "one" plays alone; more
    than one: it asks for that many names, and starts when it has them."""
    sk = VoiceGames(ctx, rng=rng(), model=False)
    r = await sk.handle_utterance("let's play trivia")
    assert r.say == "Welcome to Trivia Night! How many players?" and r.card["prompt"] == "How many players?"
    r = await sk.handle_utterance("just me")
    assert r.say.startswith("Just you. Here we go!") and "Question 1" in r.say
    assert sk.active.phase == "play" and not sk.active.players  # alone, as before
    await sk.handle_utterance("stop the game")

    r = await sk.handle_utterance("let's play trivia")
    r = await sk.handle_utterance("three")
    assert r.say == "3 players. What are your names?" and sk.active.expected == 3
    r = await sk.handle_utterance("Ali and Sara")
    assert "Who else? 1 more to go." in r.say and sk.active.phase == "setup"
    r = await sk.handle_utterance("Dad")
    assert sk.active.phase == "play" and [p.name for p in sk.active.players] == ["Ali", "Sara", "Dad"]
    await sk.handle_utterance("stop the game")

    r = await sk.handle_utterance("let's play trivia with Ali and Sara")  # names said with the start: nothing to ask
    assert sk.active.phase == "play" and len(sk.active.players) == 2
    await sk.handle_utterance("stop the game")
    r = await sk.handle_utterance("let's play hangman")  # not a group game: straight in
    assert r.say.startswith("Hangman!")


async def test_the_lobby_reads_names_said_in_a_sentence_and_asks_again_when_it_cant(ctx):
    sk = VoiceGames(ctx, rng=rng(), model=False)
    await sk.handle_utterance("let's play trivia")
    assert (await sk.handle_utterance("the green one over there")).say == "Sorry, I didn't catch that. How many players?"
    assert (await sk.handle_utterance("we have two players")).say == "2 players. What are your names?"
    r = await sk.handle_utterance("I'm Ali and this is Sara")
    g = sk.active
    assert g.phase == "play" and [p.name for p in g.players] == ["Ali", "Sara"]
    assert "Ali" in r.say and r.card["turn"] == "Ali"  # the first question says whose it is, and the card shows it


@pytest.mark.parametrize("answer", [
    "Two players. Me and Iraj.", "I said two players. Me and Iraj.", "two players me and iraj", "Two, me and Iraj",
])
async def test_the_count_and_the_names_in_one_answer_start_the_game(ctx, answer):
    """ "How many players?" "Two players. Me and Iraj." got "Sorry, I didn't catch that", twice (the robot,
    2026-12-10)."""
    sk = VoiceGames(ctx, rng=rng(), model=False)
    await sk.handle_utterance("let's play trivia")
    r = await sk.handle_utterance(answer)
    g = sk.active
    assert g.phase == "play" and [p.name for p in g.players] == ["You", "Iraj"], r.say
    assert "Sorry" not in r.say and r.card["turn"] == "You"


async def test_a_count_alone_after_i_said_and_a_number_that_isnt_one(ctx):
    sk = VoiceGames(ctx, rng=rng(), model=False)
    await sk.handle_utterance("let's play trivia")
    assert (await sk.handle_utterance("one more thing")).say.startswith("Sorry, I didn't catch that")
    assert (await sk.handle_utterance("I said three")).say == "3 players. What are your names?"


@pytest.mark.parametrize("words", ["umm", "Hmm...", "uh", "er", "mommy I'm hungry", "nobody", "Daddy I'm tired"])
async def test_thinking_aloud_and_being_hungry_are_not_players(ctx, words):
    """ "How many players?" "Umm." "Umm is in!" """
    sk = VoiceGames(ctx, rng=rng(), model=False)
    await sk.handle_utterance("let's play categories")
    r = await sk.handle_utterance(words)
    assert sk.active.players == [] and (r is None or " in!" not in r.say)


@pytest.mark.parametrize("words, names", [
    ("umm, Zoe and Daddy", ["Zoe", "Daddy"]), ("uh Zoe, um, and Daddy", ["Zoe", "Daddy"]),
    ("Will and Mommy", ["Will", "Mommy"]), ("Mommy, Will and Zoe", ["Mommy", "Will", "Zoe"]),
    ("Uncle Will and me", ["Uncle Will", "You"]), ("Will and Mommy are playing", ["Will", "Mommy"]),
])
async def test_names_with_an_umm_and_somebody_called_will(ctx, words, names):
    sk = VoiceGames(ctx, rng=rng(), model=False)
    await sk.handle_utterance("let's play categories")
    r = await sk.handle_utterance(words)
    assert [p.name for p in sk.active.players] == names, r


async def test_names_without_a_count_wait_for_start(ctx):
    sk = VoiceGames(ctx, rng=rng(), model=False)
    await sk.handle_utterance("let's play trivia")
    r = await sk.handle_utterance("me and Iraj")  # no count: they may still want to set things up
    assert sk.active.phase == "setup" and r.say.endswith("Anything else, or shall we start?")
    await sk.handle_utterance("start")
    assert sk.active.phase == "play" and len(sk.active.players) == 2
