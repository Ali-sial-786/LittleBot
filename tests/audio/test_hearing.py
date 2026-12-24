"""LittleBot hears people while it talks itself: real voices, the real ears and the real engine in a pretend room
(tests/audio/room.py). This is what the echo canceller, the listening network and the two-step decision are for."""

from __future__ import annotations

import numpy as np
import pytest

from littlebot.audio.duplex import FRAME, RATE, DuplexSettings
from littlebot.audio.ears.front import Ears
from littlebot.audio.ears.talk_over import DUCKED, Talk, TalkOverSettings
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


def test_it_can_talk_on_softer_until_their_words_are_there():
    """assistant.interrupt: words. They are heard from their first word on, and the voice only stops when it is told."""
    room = Room(READER, delay=KNOWN, settings=DuplexSettings(TalkOverSettings(through=True)))
    begin, end = room.say(VOICES["person"], 4.0, -26.0)
    room.run(end - 0.5)
    at, info = next((t, i) for t, what, i in room.events if what == "interrupted")
    assert info["soft"] and begin <= at <= begin + 1.2 and room.engine.state == DUCKED
    loud = rms(np.concatenate(room.played[round(2.0 * 50):round(4.0 * 50)]))
    soft = rms(np.concatenate(room.played[round((at + 0.1) * 50):]))
    assert 10.0 < db(loud / soft) < 25.0
    got = room.sent(at, end - 0.5)[::3]
    assert missing(got, VOICES["person"][:-EARS // 2]) < 0.2
    room.engine.drop()
    room._pos = len(room._voice)  # and nothing more comes of it
    room.run(1.0)
    assert np.abs(np.concatenate(room.played[-45:])).max() == 0.0


def test_words_go_to_speech_recognition_all_at_once():
    """Speech-to-text takes sound faster than it is said: what they said until the voice stopped comes in one piece."""
    room = Room(READER, delay=KNOWN, settings=DuplexSettings(TalkOverSettings(), send_rate=EARS, burst=True))
    begin, end = room.say(VOICES["person"], 4.0, -26.0)
    room.run(end + 0.5)
    stopped = room.when("interrupted")
    k = next(i for i, p in enumerate(room.pieces) if p.sent and i > 4.0 * 50 and len(p.send) > 320)
    assert abs((k + 1) / 50 - stopped) <= 0.021 and len(room.pieces[k].send) / EARS >= stopped - begin
    assert all(len(p.send) == 320 for p in room.pieces[:k] + room.pieces[k + 1:])  # never behind again
    got = np.concatenate([p.send for p in room.pieces[k:]]).astype(np.float32) / 32768.0
    assert missing(got, VOICES["person"]) < 0.15


def test_whoever_talks_over_its_other_sounds_is_heard_as_if_it_were_quiet():
    """The "I'm listening" sound isn't the voice: nothing has to be interrupted, and no word is lost under it."""
    # (half of a sound LittleBot makes reaches the microphone)
    room = Room(np.full(EARS, 1e-9, dtype=np.float32), echo_db=-186.0, delay=KNOWN)
    room.run(1.0)
    chime = 0.2 * np.sin(np.arange(RATE) / RATE * 2 * np.pi * 660).astype(np.float32)
    room.engine.chime(chime)
    room.engine.chime(chime[:RATE // 2])  # the next one waits for its turn
    begin, end = room.say(VOICES["person"], 1.2, -26.0)
    room.run(end)
    out = np.concatenate(room.played[round(1.0 * 50):])
    assert rms(out[:RATE]) > 0.1 and rms(out[RATE:RATE * 3 // 2]) > 0.1 and rms(out[RATE * 3 // 2 + FRAME:]) == 0.0
    assert not room.events and all(p.sent and not p.voice_on for p in room.pieces[50:])
    assert missing(room.sent(begin, end)[::3], VOICES["person"]) < 0.15  # and the chime is taken out of it
    assert room.engine.voice_heard_at == float("-inf") and room.engine.level == 0.0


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


@pytest.mark.parametrize(("what", "at", "seed"), [("microphone", 6.01, 2), ("speaker", 4.29, 1)])
def test_a_hole_in_the_sound_is_nobody_talking(what: str, at: float, seed: int):
    """The computer was too busy for a moment: the echo filter has to find its place again, and what it leaves of
    LittleBot's own voice until then once stopped LittleBot in these very places."""
    room = Room(np.concatenate([VOICES["reader"]] * 2), echo_db=-24.0, delay=1297, seed=seed)
    room.lose(what, at, 0.04)
    room.run(at + 1.2)
    assert not [e for e in room.events if e[1] in ("interrupted", "stopped")]


def test_people_heard_after_a_hole_still_stop_it():
    room = Room(READER, delay=KNOWN)
    room.lose("microphone", 3.0, 0.04)
    start, _ = room.say(VOICES["person"], 3.3, -24.0)
    room.run(6.0)
    stopped = room.when("interrupted", start)
    assert stopped is not None and stopped - start < 1.6


def test_a_microphone_that_is_far_too_loud_comes_out_as_loud_as_any_other():
    """The owner's USB microphone gives six times as much as the one behind PipeWire's echo canceller."""
    room = Room(np.zeros(1, dtype=np.float32) + 1e-9, echo_db=-186.0, delay=KNOWN)
    room.say(np.tile(VOICES["person"], 4)[:10 * EARS], 0.5, -8.0)
    room.run(10.0)
    raw = rms(np.concatenate(room.heard[400:500]))
    out = rms(np.concatenate([p.room for p in room.pieces[400:500]]).astype(np.float32) / 32768.0)
    assert raw > 0.2 and 0.03 < out < raw / 2 and room.pieces[-1].turned < 0.5
    assert room.engine.loud is not None and room.engine.loud > 0.3  # the next conversation begins like this


def test_what_was_understood_tells_how_loud_people_are_here():
    """Not the last one heard: that may have been the television in the next room."""
    room = Room(READER, delay=KNOWN)
    over, now = room.engine.talk_over, 100.0
    learned: list[float] = []
    over.usual.learn = learned.append  # type: ignore[method-assign]
    over.recent.clear()
    for n, (ago, speech, level) in enumerate([(9.0, 80, 0.5), (3.0, 60, 0.05), (1.0, 60, 0.004), (0.5, 10, 0.3)]):
        over.recent.append(Talk(number=n, onset=now - ago - 1.0, last=now - ago, speech=speech, level=level))
    room.engine.understood()
    assert learned == [0.05]  # not the one long ago, nor the television, nor a bang
    room.engine.understood(0.02)  # it knows better who that was
    assert learned == [0.05, 0.02]
