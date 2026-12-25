"""A voice game nobody finishes ends by itself, and what is said to LittleBot during a game isn't taken for a guess
(littlebot/games/voice/skill.py, answers.is_request).

"Give me a riddle", "stop", and hours later "play baby shark" got "Nope! Try again, or say hint.": the game had no end
but its last question, and STOP ALL only took its card away."""

from __future__ import annotations

import asyncio
import threading

import pytest

from littlebot.core.events import Topics
from littlebot.games.voice import answers, data
from littlebot.games.voice.skill import IDLE_SECONDS, VoiceGames
from voice_game_helpers import FakeModel, right_letter, rng


class Clock:
    def __init__(self, t: float = 1_700_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def screens(ctx):
    from littlebot.screens.service import ScreenService

    s = ScreenService(ctx)
    ctx.screens = s
    yield s
    s.detach()


@pytest.fixture
def sk(ctx, clock):
    s = VoiceGames(ctx, now=clock, rng=rng(), model=False)
    s.ask_players = False
    yield s


# ---------------------------------------------------------------- nobody plays it any more
async def test_a_game_nobody_plays_any_more_ends_by_itself(sk, clock, screens):
    await sk.handle_utterance("give me a riddle")
    g = sk.active
    clock.t += IDLE_SECONDS - 1
    assert sk.active is g and "Riddles" in sk.context_note()
    clock.t += 2
    assert sk.active is None and sk.context_note() == ""  # the brain and the microphone see no game either
    assert await sk.handle_utterance("a towel") is None  # not a guess any more: the brain answers
    assert g.over and g.end_reason == "stopped" and screens.current is None
    assert (await sk.handle_utterance("give me a riddle")).say.startswith("Riddle time!")  # a new one starts as always


async def test_every_move_keeps_the_game_going(sk, clock):
    await sk.handle_utterance("give me a riddle")
    g = sk.active
    for words in ("hint", "a zeppelin", "I give up"):
        clock.t += IDLE_SECONDS - 10
        assert await sk.handle_utterance(words) is not None
    assert sk.active is g
    clock.t += IDLE_SECONDS - 10
    assert await sk.handle_utterance("that's a tough one") is None  # talk isn't a move
    clock.t += 20
    assert sk.active is None


async def test_a_question_the_brain_answers_keeps_twenty_questions_going(sk, clock):
    await sk.handle_utterance("let's play twenty questions")
    for words in ("does it live in water", "can you eat it", "is it bigger than a house"):
        clock.t += IDLE_SECONDS - 10
        assert await sk.handle_utterance(words) is None  # (counted, and answered by the brain)
    assert sk.active is not None and sk.active.questions == 3


async def test_the_card_goes_when_the_time_is_up_without_anybody_speaking(sk, clock, screens, monkeypatch):
    from littlebot.games.voice import skill

    monkeypatch.setattr(skill, "IDLE_SECONDS", -0.99)  # the timer rings after a hundredth of a second
    await sk.start_game("riddles")
    g = sk._game
    assert screens.current is not None
    clock.t += 1
    for _ in range(100):
        await asyncio.sleep(0.01)
        if g.over:
            break
    assert g.over and sk._game is None and screens.current is None and sk._idle_timer is None


# ---------------------------------------------------------------- stop, goodbye, STOP ALL
async def test_stop_all_ends_the_game(sk, ctx, screens):
    await sk.handle_utterance("let's play trivia")
    g = sk.active
    ctx.bus.publish(Topics.STOP_ALL, {}, source="parent")
    assert sk.active is None and g.over and screens.current is None


async def test_ending_quietly_keeps_the_score_and_says_nothing(sk, screens, ctx):
    from littlebot.skills.base import ANNOUNCE

    said = []
    ctx.bus.subscribe(ANNOUNCE, said.append)
    await sk.handle_utterance("let's play trivia")
    g = sk.active
    await sk.handle_utterance(right_letter(g))
    assert sk.end_quietly() is None
    assert g.over and sk.active is None and screens.current is None and not said
    assert sk.store.best("trivia")["score"] == g.score > 0  # what they had is kept
    assert not g.request_tap(0)  # a finger still on its card does nothing
    sk.end_quietly()  # again, with no game on: nothing happens


@pytest.mark.parametrize("words", ["again", "yes", "play again", "one more"])
async def test_a_late_again_or_yes_starts_nothing(sk, words):
    await sk.handle_utterance("give me a riddle")
    sk.end_quietly()
    assert await sk.handle_utterance(words) is None and sk.active is None


async def test_goodbye_after_the_last_question_takes_the_offer_back(sk, screens):
    """ "Want another round?" "Goodbye." and the next "yes", to something else, started one."""
    await sk.start_game("riddles")
    g = sk.active
    while not g.over:
        r = await sk.handle_utterance("I give up")
    assert "Want another round?" in r.say
    sk.end_quietly()
    assert await sk.handle_utterance("yes") is None and sk.active is None and screens.current is None


async def test_end_quietly_leaves_other_cards_alone(sk, screens):
    await sk.handle_utterance("give me a riddle")
    await screens.show({"card": "clock"})
    other = screens.current
    sk.end_quietly()
    assert other is not None and screens.current is other


async def test_end_quietly_from_another_thread(sk, screens):
    await sk.handle_utterance("give me a riddle")
    g = sk.active
    t = threading.Thread(target=sk.end_quietly)
    t.start()
    t.join(5)
    assert sk.active is None  # at once, for whoever asks next
    for _ in range(50):
        await asyncio.sleep(0.01)
        if g.over and screens.current is None:
            break
    assert g.over and screens.current is None


def test_end_quietly_without_a_game_or_a_loop(ctx):
    VoiceGames(ctx, rng=rng(), model=False).end_quietly()


async def test_told_to_stop_while_the_questions_are_still_being_written(ctx, screens):
    sk = VoiceGames(ctx, rng=rng(), model=FakeModel(delay=0.2))
    sk.ask_players = False
    starting = asyncio.ensure_future(sk.start_game("trivia", topic="dinosaurs"))
    for _ in range(100):
        await asyncio.sleep(0.005)
        if sk._game is not None:
            break
    sk.end_quietly()
    r = await starting
    assert r.say == "" and r.done and sk.active is None and screens.current is None
    assert await sk.handle_utterance("again") is None


# ---------------------------------------------------------------- something asked of LittleBot
REQUESTS = ("play baby shark", "Sing a song", "turn on the lights", "Good morning, LittleBot!", "I love you",
            "can we play outside", "tell me a story", "I'm hungry", "I want juice", "is it time to go", "hello",
            "put the timer on", "thank you", "call Grandma")


@pytest.mark.parametrize("words", REQUESTS)
async def test_a_request_during_a_riddle_goes_to_the_brain(sk, words):
    await sk.handle_utterance("give me a riddle")
    g = sk.active
    assert await sk.handle_utterance(words) is None
    assert sk.active is g and g.tries == 0 and g.number == 1  # the riddle waits


def test_answers_are_not_requests():
    for words in ("a towel", "is it a candle", "a watch", "a show", "is it time", "light bulb", "a set of stairs",
                  "set of stairs", "your name", "the letter m", "a door?", "time", "an echo", "I think it's a map"):
        assert not answers.is_request(words), words
    listed = [a for r in data.items("riddles", "riddles") for a in [*r["accept"], r["say"]]]
    listed += [w for c in data.items("categories", "categories") for w in c["words"]]
    assert [a for a in listed if answers.is_request(a)] == []


async def test_every_listed_answer_still_solves_its_riddle(sk):
    for r in data.items("riddles", "riddles"):
        for a in r["accept"]:
            await sk.start_game("riddles")
            g = sk.active
            g.current = {"q": r["q"], "say": r["say"], "accept": [*r["accept"], r["say"]], "hint": "", "key": "k"}
            g.handle(f"is it {a}?")
            assert g.score == 1, (r["q"], a)
