"""LittleBot hears people while it talks itself: real voices, the real ears and the real engine in a pretend room
(tests/audio/room.py). This is what the echo canceller, the listening network and the two-step decision are for."""

from __future__ import annotations

import numpy as np
import pytest

from littlebot.audio.ears.front import Ears
from tests.audio.room import EARS, Room, db, rms, voices

VOICES = voices()
READER = np.concatenate([VOICES["reader"]] * 2) * 0.8  # LittleBot's voice (another person's, really)
KNOWN = 800  # samples: about what the ears find in this room


def missing(got: np.ndarray, said: np.ndarray) -> float:
    """The share of ``said`` that isn't in ``got``: for every 40 ms of speech, the best match of the two waveforms."""
    window = 640
    cuts = [said[i:i + window] for i in range(0, len(said) - window + 1, window)]
    speech = [c for c in cuts if rms(c) > 0.25 * rms(said)]
    energy = np.convolve(np.square(got, dtype=np.float64), np.ones(window), "valid")
    lost = 0
    for cut in speech:
        match = np.correlate(got, cut, "valid") / np.sqrt(energy * float(np.dot(cut, cut)) + 1e-9)
        lost += float(match.max()) < 0.75
    return lost / len(speech)


@pytest.fixture(scope="module")
def alone() -> Room:
    """Nobody else in the room, and a device LittleBot has never used before."""
    room = Room(READER)
    room.run(9.0)
    return room


def test_it_never_hears_itself(alone: Room):
    assert not [e for e in alone.events if e[1] in ("interrupted", "deaf")]
    # nothing while it talks; in its pauses the microphone is open, and there is only the quiet room
    assert sum(p.sent for p in alone.pieces[25:]) < 150
    assert np.abs(alone.sent(0.5, 9.0)).max() < 0.005


def test_it_finds_out_how_late_its_own_voice_arrives(alone: Room):
    delay = alone.engine.delay
    assert delay is not None and 0 < delay < 0.2 * EARS


def test_what_is_left_of_its_own_voice_is_hardly_there(alone: Room):
    heard = np.concatenate(alone.heard[200:])
    left = np.concatenate([p.room for p in alone.pieces[200:]]).astype(np.float32) / 32768.0
    assert db(rms(heard) / rms(left)) > 25.0


@pytest.mark.parametrize("level_db", [-32.0, -26.0, -20.0])  # 6 dB quieter than its own voice, as loud, louder
def test_talking_over_it_stops_it_and_every_word_arrives(level_db: float):
    room = Room(READER, delay=KNOWN)
    begin, end = room.say(VOICES["person"], 4.0, level_db)
    room.run(end + 1.0)
    stopped = room.when("interrupted")
    assert stopped is not None and begin <= stopped <= begin + 1.2
    assert np.abs(np.concatenate(room.played[round((stopped + 0.1) * 50):])).max() == 0.0  # it really is silent
    got = room.sent(stopped, end + 1.0)[::3]
    assert missing(got, VOICES["person"]) < 0.2  # from their first word on, although it had to notice them first
    assert missing(got, VOICES["reader"][:len(VOICES["person"])]) > 0.5  # (somebody else's words aren't there)


def test_a_single_stop_turns_it_down_at_once():
    room = Room(READER, delay=KNOWN)
    begin, end = room.say(VOICES["stop"], 5.0, -26.0)
    room.run(end + 0.5)
    first = room.when("ducked", begin)
    assert first is not None and first <= begin + 0.5


def test_with_the_voice_silent_everything_is_handed_over_untouched():
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-9, echo_db=-90.0)
    begin, end = room.say(VOICES["person"], 1.0, -30.0)
    room.run(end + 0.2)
    assert all(p.sent for p in room.pieces[10:])
    got = room.sent(begin, end + 0.05)[::3]
    assert missing(got, VOICES["person"]) < 0.05


def test_ears_forget_nothing_when_the_delay_is_known():
    ears = Ears(delay=KNOWN)
    assert ears.delay == KNOWN and ears.moved == 0
