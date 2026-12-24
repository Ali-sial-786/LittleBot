"""The words LittleBot's ears know themselves (littlebot/audio/ears/words.py): its name, "stop", "wait", "be quiet"."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from littlebot.audio.duplex import DuplexSettings
from littlebot.audio.ears.bands import BANDS
from littlebot.audio.ears.front import FEATURES, Ears
from littlebot.audio.ears.talk_over import HELD, TalkOverSettings
from littlebot.audio.ears.words import KINDS, STEP_S, Hits, Lately, SaidAgain, WordSpotter
from tests.audio.room import Room, voices

VOICES = voices()
READER = np.concatenate([VOICES["reader"]] * 2) * 0.8
KNOWN = 800


def likely(**kinds: float) -> np.ndarray:
    return np.array([kinds.get(k, 0.0) for k in KINDS], dtype=np.float32)


# ---------------------------------------------------------------- one word, one hit
def feed(hits: Hits, values: list[float], kind: str = "stop", at: float = 0.0, somebody: float = 0.0) -> list[Any]:
    found = [hits.step(likely(**{kind: v}), at + i * STEP_S, somebody) for i, v in enumerate(values)]
    return [h for h in found if h is not None]


@pytest.mark.parametrize("kind", ["stop", "wait", "quiet"])
def test_a_word_is_one_hit_as_soon_as_it_is_sure_enough(kind: str):
    [hit] = feed(Hits(), [0.1, 0.4, 0.6, 0.8, 0.9, 0.9, 0.7, 0.3, 0.1], kind)
    assert hit.kind == kind and hit.likely == pytest.approx(0.8) and hit.at == pytest.approx(3 * STEP_S)


def test_the_clearer_a_person_is_talking_the_less_sure_it_has_to_be():
    assert not feed(Hits(), [0.7, 0.7]) and feed(Hits(), [0.76])
    assert not feed(Hits(), [0.55], somebody=10.0) and feed(Hits(), [0.61], somebody=10.0)
    assert not feed(Hits(), [0.44], somebody=20.0) and feed(Hits(), [0.46], somebody=20.0)
    assert not feed(Hits(), [0.44], somebody=100.0)  # it still has to sound like it


def test_its_name_stops_nothing():
    assert not feed(Hits(), [0.6, 0.9, 0.4], "wake", somebody=20.0)


def test_the_same_word_said_again_counts_again():
    hits = Hits()
    word = [0.1, 0.9, 0.2] + [0.0] * 10
    assert len(feed(hits, word)) == 1
    assert not feed(hits, word, at=0.3)  # still the same one, ringing in the room
    assert len(feed(hits, word, at=1.2)) == 1
    hits.reset()
    assert len(feed(hits, word, at=1.4)) == 1


def test_of_two_words_at_once_the_likelier_one():
    hit = Hits().step(likely(stop=0.48, wait=0.5), 0.0, 20.0)
    assert hit is not None and hit.kind == "wait"


def test_what_was_likely_lately():
    lately = Lately(1.0)
    for i in range(100):
        lately.add(likely(wake=0.9 if i in (10, 70) else 0.1, stop=0.6 if i == 90 else 0.0), i * STEP_S)
    # (the one at 10 is longer ago than it keeps)
    assert lately.best("wake", 0.0) == (pytest.approx(0.9), pytest.approx(70 * STEP_S))
    assert lately.best("wake", 1.5)[0] == pytest.approx(0.1)
    assert lately.best("wake", 0.0, until=1.3)[0] == pytest.approx(0.1)
    assert lately.best("stop", 1.0) == (pytest.approx(0.6), pytest.approx(90 * STEP_S))
    assert lately.latest("wake", 0.5, 0.0) == pytest.approx(70 * STEP_S)
    assert lately.latest("wake", 0.5, 1.5) is None and lately.latest("wake", 0.95, 0.0) is None
    lately.clear()
    assert lately.best("stop", 0.0) == (0.0, float("-inf")) and lately.latest("stop", 0.0, 0.0) is None


def test_said_again_is_the_second_time_not_the_same_word_still():
    twice = SaidAgain()
    assert [twice.step(at) for at in (10.0, 10.1, 10.3, 10.3)] == [1, 0, 0, 0]  # one word, its surest moment moving on
    assert [twice.step(at) for at in (13.0, 13.1)] == [2, 2]  # again, as long as it is asked about it
    twice.reset()
    assert twice.step(14.0) == 1
    assert twice.step(14.0 + SaidAgain.WITHIN_S + 1.0) == 1  # too long ago: a first time again


# ---------------------------------------------------------------- the network
def test_the_shipped_network_says_how_likely_every_other_time():
    spotter = WordSpotter()
    said = [spotter.step(np.zeros(FEATURES, dtype=np.float32), np.ones(BANDS, dtype=np.float32), 0.0) for _ in range(6)]
    assert [s is None for s in said] == [True, False] * 3
    assert all(s.shape == (len(KINDS),) and (s >= 0.0).all() and s.sum() <= 1.0 + 1e-6 for s in said if s is not None)


# ---------------------------------------------------------------- in a conversation
class Told:
    """A word spotter that says what it is told: ``stop=(5.4, 5.6)`` is "stop" between these seconds."""

    def __init__(self, sure: float = 0.95, **when: tuple[float, float]) -> None:
        self.sure, self.when, self.n = sure, when, 0

    def reset(self) -> None:
        pass

    def step(self, *_: Any) -> np.ndarray | None:
        self.n += 1
        t = self.n * 0.01
        return None if self.n % 2 else likely(**{k: self.sure for k, (a, b) in self.when.items() if a <= t < b})


def talking_room(words: Any, **kw: Any) -> Room:
    return Room(READER, ears=Ears(KNOWN, words=words), **kw)


@pytest.mark.parametrize(("kind", "said"), [("stop", "stop"), ("wait", "wait"), ("quiet", "be quiet")])
def test_one_short_word_stops_the_voice_at_once(kind: str, said: str):
    room = talking_room(Told(**{kind: (5.2, 5.4)}))  # sooner than anybody talking at all is sure (5.34)
    room.say(VOICES["stop"], 5.0, -26.0)
    room.run(5.65)
    stopped = [(t, i) for t, what, i in room.events if what == "stopped"]
    assert len(stopped) == 1 and stopped[0][0] <= 5.3 and stopped[0][1]["said"] == said
    assert room.when("interrupted") == stopped[0][0]
    room.engine.stop_now(100.0 + 5.4, "stop")  # speech recognition has it a moment later: the same word
    room.run(0.5)
    assert [w for _, w, _ in room.events].count("stopped") == 1
    assert np.abs(np.concatenate(room.played[round(5.8 * 50):])).max() == 0.0


@pytest.mark.parametrize(("sure", "begins", "stops"), [
    (0.95, 5.06, True), (0.6, 5.06, False),  # hardly a sign of somebody yet: only a clear word counts
    (0.6, 5.45, True),  # somebody is clearly talking by now
])
def test_a_word_and_somebody_talking_make_up_for_each_other(sure: float, begins: float, stops: bool):
    room = talking_room(Told(sure, stop=(begins, begins + 0.02)))
    room.say(VOICES["stop"], 5.0, -26.0)
    room.run(5.8)
    assert [w for _, w, _ in room.events].count("stopped") == stops


def test_its_first_word_ever_stops_nothing():
    """The first second of LittleBot's voice: what the room does to it is still being learned, and sounds like
    anything."""
    room = talking_room(Told(stop=(0.3, 0.9)))
    somebody = [SimpleNamespace(evidence=20.0)]
    room.engine.talk_over.talking_at = lambda at: somebody  # type: ignore[method-assign,assignment]
    asked: list[float] = []
    room.engine.stop_now = lambda at, said, **kw: asked.append(at - 100.0)  # type: ignore[method-assign,assignment]
    room.run(1.5)
    assert not asked
    room.engine._ears._words.when = {"stop": (1.6, 1.7)}
    room.run(0.5)
    assert len(asked) == 1


def test_the_ears_know_whose_stop_it_was():
    """LittleBot's voice has just said "stop" itself, and speech recognition hears one: whose?"""
    for sure, stops in ((0.3, True), (0.05, False)):
        room = talking_room(Told(sure, stop=(5.5, 5.7)))
        room.engine.talk_over.OWN_WORD_S = 9.0  # (what else would tell: somebody talking for long enough)
        room.say(VOICES["stop"], 5.0, -26.0)
        room.run(5.8)
        room.events.clear()
        room.engine.stop_now(100.0 + 5.75, "stop", own=True)
        assert room.events[-1][1] == ("stopped" if stops else "unheard")


def test_a_word_nobody_said_stops_nothing():
    room = talking_room(Told(stop=(4.0, 4.2)))  # its own voice, however sure the spotter is
    room.run(5.0)
    assert room.when("interrupted") is None and room.when("stopped") is None


def test_with_talking_over_it_switched_off_no_word_counts():
    room = talking_room(Told(stop=(5.5, 5.7)), settings=DuplexSettings(TalkOverSettings(), can_stop=False,
                                                                       words_stop=False))
    room.say(VOICES["stop"], 5.0, -26.0)
    room.run(6.0)
    assert room.when("stopped") is None and room.when("interrupted") is None


def test_only_stop_stops_it():
    """assistant.interrupt: stop_word. Whoever talks, it talks on (not even softer), until somebody says "stop"."""
    settings = DuplexSettings(TalkOverSettings(), can_stop=False)
    room = talking_room(Told(stop=(9.3, 9.5)), settings=settings)
    begin, end = room.say(VOICES["person"], 5.0, -26.0)
    room.say(VOICES["stop"], 9.0, -26.0)
    room.run(end)
    assert not room.events and not any(p.sent for p in room.pieces[round(begin * 50):round(end * 50)])
    room.run(10.0 - end)
    assert room.when("stopped", 9.0) is not None and room.engine.state == HELD
    assert np.abs(np.concatenate(room.played[round(9.8 * 50):])).max() == 0.0


def test_in_its_pauses_there_is_nothing_to_stop():
    room = Room(np.zeros(16000, dtype=np.float32) + 1e-9, echo_db=-90.0, ears=Ears(KNOWN, words=Told(stop=(2.5, 2.7))))
    room.say(VOICES["stop"], 2.0, -26.0)
    room.run(3.5)
    assert room.when("stopped") is None  # they said it to LittleBot while it listened: ChatGPT hears it


# ---------------------------------------------------------------- all of it, with the shipped networks
@pytest.mark.parametrize("over", [-6.0, 0.0, 6.0])
def test_it_knows_a_real_stop_over_its_own_voice(over: float):
    room = Room(READER, echo_db=-26.0, delay=KNOWN)
    begin, end = room.say(VOICES["stop"], 5.0, -26.0 + over)
    room.run(6.5)
    stopped = [(t, i) for t, what, i in room.events if what == "stopped"]
    assert len(stopped) == 1 and stopped[0][1]["said"] == "stop" and begin < stopped[0][0] < end + 0.35


def test_nothing_else_somebody_says_is_a_stop():
    room = Room(READER, echo_db=-26.0, delay=KNOWN)
    room.say(VOICES["person"], 5.0, -26.0)
    room.run(9.0)
    assert room.when("interrupted") is not None  # it stops to listen, as for any sentence
    assert room.when("stopped") is None
