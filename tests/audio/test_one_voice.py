"""One voice among several: the ears that follow it (littlebot/audio/ears/follow.py, attention.py, one_voice.py), and the
conversation's sound with them (littlebot/audio/duplex.py). Real voices in a pretend room (room.py)."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from room import EARS, Room, db, rms, voices

from littlebot.audio.duplex import HEY, NAMED_SAME, Duplex, DuplexSettings, Piece
from littlebot.audio.duplex_process import DuplexProcess, Host, Report, _whom, pack_report, unpack_report
from littlebot.audio.ears.attention import OPEN, SHUT, STEP_S, WAITING, Attention
from littlebot.audio.ears.follow import BANDS, HOP, LEAST_S, Follower, FollowNet, last_said, powers
from littlebot.audio.ears.one_voice import BLOCKS, LATE, OneVoice, only_theirs
from littlebot.audio.ears.talk_over import TalkOverSettings
from littlebot.audio.errors import AudioDeviceError

QUIET = np.zeros(EARS // 2, dtype=np.float32)


@pytest.fixture(scope="module")
def net() -> FollowNet:
    return FollowNet()


@pytest.fixture(scope="module")
def people() -> dict[str, np.ndarray]:
    """Two people: a moment of each ("Hey LittleBot"), and what they say later."""
    v = voices()
    rng = np.random.default_rng(1)
    v = {k: x + (0.0008 * rng.normal(size=len(x))).astype(np.float32) for k, x in v.items()}
    cut = int(1.2 * EARS)
    return {"moment": v["reader"][:cut], "more": v["reader"][int(1.6 * EARS):], "other": v["person"],
            "other_moment": v["person"][:EARS], "other_more": v["person"][EARS:]}


def heard(f: Follower, x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(what it hands over, how likely the voice it follows talks, and somebody else, in every step of talking)"""
    steps = x[:len(x) // HOP * HOP].reshape(-1, HOP)
    got = [f.step(b) for b in steps]
    level = np.array([rms(b) for b in steps])
    talk = level > 0.1 * np.percentile(level, 95)
    return (np.concatenate([g.audio for g in got]), np.array([g.them for g in got])[talk],
            np.array([g.others for g in got])[talk])


# ------------------------------------------------------------ the network
def test_a_second_of_a_voice_is_enough_to_know_it_again(net, people) -> None:
    f = Follower(net)
    assert not f.following and f.follow(people["moment"]) and f.following
    audio, them, others = heard(f, people["more"])
    assert them.mean() > 0.75 and others.mean() < 0.2
    assert abs(db(rms(audio) / rms(people["more"]))) < 1.5  # what they say is left as it is ...
    f = Follower(net)
    f.follow(people["moment"])
    audio, them, others = heard(f, people["other"])
    assert them.mean() < 0.2 and others.mean() > 0.8
    assert db(rms(audio) / rms(people["other"])) < -10.0  # ... and hardly anything of somebody else


def test_two_at_once_and_only_one_of_them_is_followed(net, people) -> None:
    n = min(len(people["more"]), len(people["other"]))
    theirs, both = people["more"][:n], people["more"][:n] + people["other"][:n]
    f = Follower(net)
    f.follow(people["moment"])
    audio, them, others = heard(f, both)

    def clear(x: np.ndarray) -> float:  # how much of it is theirs
        s = theirs[:len(x)]
        mine = np.dot(x, s) / np.dot(s, s) * s
        return db(rms(mine) / rms(x - mine))

    assert clear(audio[HOP:]) > clear(both[:len(audio) - HOP]) + 1.5
    assert them.mean() > 0.3 and others.mean() > 0.5  # and it knows that there are two


def test_too_little_of_a_voice_changes_nothing_and_nobody_is_everybody(net, people) -> None:
    f = Follower(net)
    short = people["moment"][:int(LEAST_S * EARS) - 1]
    assert not f.follow(short) and not f.following
    x = people["other"][:HOP * 50]
    out = np.concatenate([f.step(b).audio for b in x.reshape(-1, HOP)])
    assert np.allclose(out[HOP:], x[:-HOP], atol=1e-5)  # all of it, 20 ms later
    assert f.follow(people["moment"])
    assert not f.follow(short) and not f.learn(short) and f.following
    assert f.follow(None) and not f.following
    assert f.learn(people["moment"]) and f.following  # (nothing was known yet: that is whom to follow)


def test_it_learns_a_voice_better_a_little_at_a_time(net, people) -> None:
    f = Follower(net)
    f.follow(people["moment"][:int(0.4 * EARS)])
    worth = f._portrait.worth
    assert f.learn(people["more"][:2 * EARS])
    steps = 0
    while f._learning is not None:
        f.step(np.zeros(HOP, dtype=np.float32))
        steps += 1
        assert steps < 100
    assert steps == 2 / STEP_S / Follower.SLICE and f._portrait.worth > 2 * worth
    _, them, others = heard(f, people["more"][2 * EARS:])
    assert them.mean() > 0.75 > 0.2 > others.mean()


def test_a_voiceprint_is_used_when_there_is_one(net, people) -> None:
    rng = np.random.default_rng(2)
    v = rng.normal(size=512).astype(np.float32)
    plain, known = Follower(net), Follower(net)
    plain.follow(people["moment"])
    known.follow(people["moment"], v / np.linalg.norm(v))
    x = people["more"][:EARS // 2]
    assert not np.allclose(heard(plain, x)[1], heard(known, x)[1])
    assert powers(x).shape == (len(x) // HOP, BANDS)


# ------------------------------------------------------------ who is it: the logic
CLEAR, SOME, UNCLEAR = (0.97, 0.05), (0.75, 0.25), (0.6, 0.6)


def goes(a: Attention, who: tuple[float, float], seconds: float) -> list[str]:
    return [a.step(*who) for _ in range(round(seconds / STEP_S))]


def later(likely: float | None = None) -> Attention:
    """In the middle of a conversation: nobody has talked for a while."""
    a = Attention()
    if likely is not None:
        a.expect(likely)
    goes(a, CLEAR, 1.0)
    goes(a, (0.0, 0.0), 1.0)
    assert a.state == OPEN and not a.somebody and a.since_s == 0.0
    return a


def test_their_words_are_handed_over_from_the_first_one() -> None:
    a = later()
    states = goes(a, CLEAR, 0.4)
    first = states.index(OPEN)
    assert states[:first] == [WAITING] * first and 0.05 <= first * STEP_S <= 0.2
    assert a.since_s == pytest.approx(0.4 + a.s.lead_in_s, abs=0.03)  # what they said meanwhile isn't lost


def test_somebody_else_is_never_handed_over() -> None:
    a = later()
    states = goes(a, (0.05, 0.97), 3.0)
    assert OPEN not in states and states[-1] == SHUT
    assert goes(a, CLEAR, 0.5)[-1] == OPEN and a.since_s < 0.5 + a.s.lead_in_s  # they cut in: from there on
    assert goes(a, (0.05, 0.97), 0.6)[-1] == SHUT  # and the other one goes on


def test_who_stays_unclear_is_let_through() -> None:
    a = later()
    states = goes(a, UNCLEAR, 1.0)
    assert states[-1] == OPEN and states.index(OPEN) * STEP_S <= a.s.wait_s
    a = later()
    goes(a, UNCLEAR, 0.16)
    assert goes(a, (0.0, 0.0), 0.24)[-1] == OPEN and a.somebody  # "Yes." - it is over: now or never


def test_what_is_to_be_expected_tips_the_scales() -> None:
    other = tuple(reversed(SOME))
    assert goes(later(4.0), other, 0.7)[-1] == OPEN  # nobody else is in the room
    assert goes(later(-1.0), other, 0.7)[-1] == SHUT  # the television is on
    assert goes(later(-1.0), CLEAR, 0.7)[-1] == OPEN  # but clear is clear


def test_whoever_goes_on_right_after_hey_littlebot_is_them() -> None:
    a, b = Attention(), Attention()
    goes(b, (0.0, 0.0), 3.0)
    unlike = (0.2, 0.85)
    assert goes(a, unlike, 0.7)[-1] == OPEN and goes(b, unlike, 0.7)[-1] == SHUT


def test_the_head_start_wears_off_while_they_talk_on() -> None:
    """A television that never pauses, right after "Hey LittleBot"."""
    a, unlike = Attention(), (0.2, 0.85)
    states = goes(a, unlike, 6.0)
    assert states[round(0.7 / STEP_S)] == OPEN and states[-1] == SHUT
    assert 1.0 < states.index(SHUT) * STEP_S < 4.0 and OPEN not in states[states.index(SHUT):]
    a = Attention()
    states = goes(a, SOME, 20.0)  # they themselves need no head start to be heard for as long as they like
    assert SHUT not in states and a.clearly
    a = later(-2.0)  # nor does it get any better for somebody who isn't expected: clear is clear, the rest stays out
    assert goes(a, tuple(reversed(SOME)), 20.0)[-1] == SHUT


def test_to_interrupt_littlebot_it_has_to_be_them_clearly() -> None:
    a = later(0.0)
    assert not a.clearly
    states = goes(a, UNCLEAR, 2.0)
    assert states[-1] == OPEN and not a.clearly  # what they say is handed over, but that is all
    goes(a, CLEAR, 0.3)
    assert a.clearly
    goes(a, (0.05, 0.97), 0.1)
    assert a.state == OPEN and not a.clearly  # somebody else takes over: it is over with that at once
    a = later()
    for step in range(1, 20):
        a.step(*CLEAR)
        if a.clearly:
            break
    assert 0.1 <= step * STEP_S <= 0.25  # no quicker, and hardly any later, than they are handed over
    goes(a, (0.0, 0.0), 0.5)
    assert not a.clearly
    a = later()
    goes(a, (0.05, 0.97), 1.0)
    a.told(True)  # a voiceprint knows better
    assert goes(a, SOME, 0.12)[-1] == OPEN and a.clearly
    a.told(False)
    a.step(*SOME)
    assert not a.clearly


def test_a_voiceprint_puts_the_ears_right() -> None:
    a = later()
    a.told(True)
    assert a.state == OPEN and not a.somebody  # nobody is talking: there is nothing to put right
    goes(a, (0.05, 0.97), 1.0)
    assert a.state == SHUT
    a.told(True)
    assert a.state == OPEN and a.since_s == pytest.approx(a.s.lead_in_s)  # from now on
    assert goes(a, tuple(reversed(SOME)), 1.0)[-1] == OPEN
    a.told(False)
    assert a.state == SHUT and goes(a, SOME, 1.0)[-1] == SHUT
    goes(a, (0.0, 0.0), 1.0)
    assert goes(a, CLEAR, 0.5)[-1] == OPEN  # whoever talks next is judged anew


# ------------------------------------------------------------ in 10 ms blocks, and all at once
def test_one_voice_block_by_block(net, people) -> None:
    f = Follower(net)
    f.follow(people["moment"])
    one, hop = OneVoice(f), HOP // BLOCKS
    for _ in range(300):  # (whoever talks right after "Hey LittleBot" is most likely them: this is later)
        one.step(np.zeros(hop, dtype=np.float32))
    x = np.concatenate([people["other"], QUIET, people["more"][:EARS]])
    out, talking = [], []
    for block in x[:len(x) // hop * hop].reshape(-1, hop):
        out.append(one.step(block))
        talking.append(one.talking)
    cut = len(people["other"]) // hop
    assert all(len(b) == hop for b in out)
    assert talking[:cut].count(True) == 0 and talking[:cut].count(False) > 0.7 * cut
    assert talking[-60:].count(True) > 50 and one.state == OPEN
    late = np.concatenate(out)[LATE * hop:]
    theirs = x[:len(late)][-EARS // 2:]
    assert np.corrcoef(late[-EARS // 2:], theirs)[0, 1] > 0.9


def test_what_others_said_in_the_same_breath_is_taken_out(net, people) -> None:
    two = 2 * EARS
    x = np.concatenate([people["more"][:two], QUIET, QUIET, people["other"][:two], QUIET, people["more"][two:2 * two]])
    y = only_theirs(x, people["moment"], follower=Follower(net))
    assert len(y) == len(x)
    for begins in (0, 2 * two + EARS + len(QUIET)):
        assert abs(db(rms(y[begins:begins + two]) / rms(x[begins:begins + two]))) < 1.5
    other = slice(two + EARS, 2 * two + EARS)  # (it takes a moment to tell, and that is let through)
    assert rms(y[other]) < 0.35 * rms(x[other]) and not y[other][int(0.8 * EARS):].any()
    y = only_theirs(x, people["moment"][:1000], follower=Follower(net))
    assert np.array_equal(x, y)  # too little to go by: all of it
    assert not len(only_theirs(x[:0], people["moment"], follower=Follower(net)))


# ------------------------------------------------------------ in a conversation (duplex.py)
def settings(**kw: Any) -> DuplexSettings:
    return DuplexSettings(TalkOverSettings(), **kw)


def said(room: Room, a: float, b: float) -> list[Piece]:
    return room.pieces[round(a * 50):round(b * 50)]


def share(pieces: list[Piece], what: str) -> float:
    return float(np.mean([getattr(p, what) for p in pieces]))


def test_only_what_the_one_voice_says_is_handed_over(people) -> None:
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-4)
    assert room.engine.follow(people["moment"])
    a = room.say(people["other"], 3.0, -28.0)  # (whoever talks right after "Hey LittleBot" is most likely them)
    b = room.say(people["more"][:3 * EARS], 7.5, -28.0)
    room.run(11.0)
    others, theirs = said(room, a[0] + 0.7, a[1]), said(room, b[0] + 0.5, b[1])
    assert share(others, "left_out") > 0.8 and rms(room.sent(*a)) < 0.1 * rms(room.sent(*b))
    assert share(theirs, "left_out") < 0.1 and share(theirs, "talking") > 0.7
    assert np.mean([p.them for p in theirs]) > 0.6 > 0.3 > np.mean([p.them for p in others])


def test_everything_is_handed_over_to_who_knows_better(people) -> None:
    """The assistant decides itself whose words count (assistant/partner.py): it only wants to know what the ears think."""
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-4, settings=settings(leave_out=False, always_open=True))
    room.engine.follow(people["moment"])
    a = room.say(people["other"], 1.5, -28.0)
    room.run(5.0)
    assert share(said(room, *a), "sent") == 1.0
    assert np.mean([p.others for p in said(room, a[0] + 0.5, a[1])]) > 0.6


def test_whom_to_expect_is_known_from_the_first_moment_on(people) -> None:
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-4)
    assert room.engine.follow(people["moment"], likely=-1.0)
    assert room.engine._one.attention._likely == -1.0
    assert room.engine.follow(people["other_moment"]) and room.engine._one.attention._likely == -1.0  # (as told last)


@pytest.mark.parametrize(("who", "anybody", "stops"), [("more", False, True), ("other", False, False), ("other", True, True)])
def test_only_that_voice_interrupts_littlebot(people, who: str, anybody: bool, stops: bool) -> None:
    room = Room(voices()["reader"][::-1].copy(), settings=settings(anybody_stops=anybody))
    room.engine.follow(people["moment"])
    room.engine.expect(0.0)
    room.say(people[who][:3 * EARS], 3.5, -24.0)
    room.run(7.0)
    assert (room.when("interrupted", 3.4) is not None) == stops


def test_stop_works_for_everybody(people) -> None:
    room = Room(voices()["reader"][::-1].copy())
    room.engine.follow(people["other_moment"])
    room.engine.expect(-2.0)
    room.say(voices()["stop"], 4.0, -22.0)
    room.run(6.0)
    at = room.when("stopped", 3.9)
    assert at is not None and at < 5.2


def test_hey_littlebot_from_somebody_else_makes_the_conversation_theirs(people) -> None:
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-4)
    room.engine.follow(people["moment"])
    a = room.say(people["other_moment"], 2.0, -28.0)
    room.run(a[1] + 0.1)
    room.engine._named(100.0 + room.t)  # the ears' words heard it: "Hey LittleBot"
    assert room.events[-1][1] == "named" and room.events[-1][2]["them"] is False and room.events[-1][2]["alike"] < 0
    assert 0.6 * EARS <= len(room.events[-1][2]["samples"]) <= 0.9 * EARS  # (the phrase, not what was before it)
    b = room.say(people["other_more"], room.t + 0.5, -28.0)
    c = room.say(people["more"][:2 * EARS], b[1] + 1.0, -28.0)
    room.run(c[1] - room.t + 0.2)
    assert share(said(room, b[0] + 0.5, b[1]), "them") > 0.5 > share(said(room, c[0] + 0.5, c[1]), "them")


def test_hey_littlebot_from_the_one_it_listens_to_changes_nothing(people) -> None:
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-4)
    room.engine.follow(people["moment"])
    a = room.say(people["moment"][:int(0.8 * EARS)], 1.0, -31.0)  # (the same words, not quite so loud)
    room.run(a[1] + 0.1)
    one = room.engine._one
    room.engine._named(100.0 + room.t)
    _, what, info = room.events[-1]
    assert what == "named" and info["them"] is True and info["alike"] >= NAMED_SAME
    assert room.engine._one is one and one.follower._learning is not None  # another moment of their voice
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-4, settings=settings(named_takes_over=False))
    room.engine._named(101.0)  # everybody is heard: there is nobody to take it over from
    room.engine.follow(people["moment"])
    room.say(people["other_moment"], 1.0, -28.0)
    room.run(2.1)
    room.engine._named(100.0 + room.t)
    assert not any(what == "named" for _, what, _ in room.events)  # (a voice game: nobody takes it over)


@pytest.mark.parametrize("likely", [6.0, 0.0])
def test_who_said_the_name_doesnt_depend_on_who_was_expected_to(people, likely: float) -> None:
    """After an answer the ears expect the one they follow to go on, and take the first second of anybody for them:
    somebody else's "Hey LittleBot" changed nothing then, and what they said next was left out (17 of 40 times)."""
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-4)
    room.engine.follow(people["moment"])
    room.say(people["moment"], 0.5, -28.0)
    a = room.say(people["other_moment"][:int(0.8 * EARS)], 2.1, -28.0)
    room.run(a[0])
    room.engine.expect(likely)
    room.run(a[1] - a[0] + 0.1)
    if likely:
        assert room.engine._one.talking  # (that is what they think)
    room.engine._named(100.0 + room.t)
    assert room.events[-1][1] == "named" and room.events[-1][2]["them"] is False
    b = room.say(people["other_more"][:2 * EARS], room.t + 0.3, -28.0)
    room.run(b[1] - room.t + 0.1)
    assert share(said(room, b[0] + 0.4, b[1]), "left_out") < 0.1


def test_everybody_again_and_nothing_is_known_of_the_voice_in_the_next_conversation(people) -> None:
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-4)
    d = room.engine
    assert d.follow(None) and not d.follow(people["moment"][:1000])  # (nobody is followed; too little to go by)
    assert d.follow(people["moment"]) and d.follow(people["more"][:EARS], more=True)
    d.follow(None)
    a = room.say(people["other"], 1.0, -28.0)
    room.run(4.5)
    assert not any(p.left_out or p.held_back for p in said(room, *a)) and rms(room.sent(*a)) > 0.02
    d.follow(people["moment"])
    d.close()
    assert d._one is None


class NoDevices:
    """A computer whose microphone or speaker can't be opened."""

    def check_input_settings(self, **_: Any) -> None:
        raise OSError("Device unavailable")

    check_output_settings = check_input_settings


def test_a_conversation_that_never_began_leaves_nobody_to_follow_in_the_next_one(people) -> None:
    """The devices couldn't be opened: the next conversation was still with whoever had wanted that one."""
    d = Duplex(on_piece=lambda p: None, on_event=lambda what, info: None, sd=NoDevices(), threaded=False)
    d.follow(people["moment"])
    d.expect(3.0)
    mic = {"index": 0, "name": "mic", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 16000.0}
    with pytest.raises(AudioDeviceError):
        d.open(mic, {**mic, "index": 1, "max_input_channels": 0, "max_output_channels": 2})
    assert d._one is None and d._likely is None


def test_ears_that_cant_follow_anybody_hear_everybody(people, monkeypatch, caplog) -> None:
    """(the network's file is missing or broken)"""
    def missing(self: Any, weights: Any = None) -> None:
        raise FileNotFoundError("follow.npz")

    monkeypatch.setattr(FollowNet, "__init__", missing)
    room = Room(np.zeros(EARS, dtype=np.float32) + 1e-4)
    with caplog.at_level(logging.WARNING):
        assert room.engine.follow(people["moment"]) is False
    assert "can't follow one voice, so they hear everybody" in caplog.text
    room.engine.expect(1.0)
    room.engine.told(True)
    a = room.say(people["other"][:2 * EARS], 0.5, -28.0)
    room.run(a[1] + 0.1)
    room.engine._named(100.0 + room.t)
    assert not any(p.left_out for p in room.pieces) and share(said(room, a[0] + 0.3, a[1]), "talking") > 0.7
    assert {(p.them, p.others) for p in room.pieces} == {(None, None)}  # (they don't claim to know who talks)


# ------------------------------------------------------------ the moment of a voice
def phrase(x: np.ndarray, seconds: float, pause_s: float, before: np.ndarray | None = None) -> np.ndarray:
    """1.2 s that end with ``seconds`` of ``x``, after a pause, after somebody else."""
    n, pause = int(seconds * EARS), int(pause_s * EARS)
    y = 0.0008 * np.random.default_rng(3).normal(size=int(1.2 * EARS)).astype(np.float32)
    y[-n:] += x[:n]
    rest = len(y) - n - pause
    if before is not None and rest > 0:
        y[:rest] += before[:rest]
    return y


def test_the_phrase_alone_is_the_moment_of_their_voice(people) -> None:
    """Somebody else talked right before "Hey LittleBot": what the ears went by was a third theirs."""
    v = people["moment"][int(0.05 * EARS):]
    for seconds in (0.62, 0.75, 0.88):
        x = phrase(v, seconds, 0.2, people["other"])
        got = last_said(x)
        assert seconds - 0.03 <= len(got) / EARS <= seconds + 0.09
        assert np.array_equal(got, x[-len(got):])  # (its end is the end)


def test_a_moment_is_never_too_short_nor_too_long(people) -> None:
    v = people["moment"]
    assert len(last_said(phrase(v, 0.3, 0.3, people["other"]))) >= 0.6 * EARS  # (too short to know anybody by)
    assert len(last_said(people["more"][:2 * EARS])) <= 0.9 * EARS  # no pause at all: they said it in one breath
    assert len(last_said(phrase(v, 0.7, 0.5))) <= 0.8 * EARS  # nobody before it: without the silence
    for n in (0, 100, int(0.5 * EARS)):  # all there is
        assert len(last_said(v[:n])) == n
    assert len(last_said(np.zeros(2 * EARS, dtype=np.float32))) <= 0.9 * EARS  # nobody said anything at all


def test_two_moments_of_one_voice_are_more_alike_than_of_two(net, people) -> None:
    def know(x: np.ndarray) -> Follower:
        f = Follower(net)
        assert f.follow(x)
        return f

    a, b = know(people["moment"][:int(0.8 * EARS)]), know(people["other_moment"][:int(0.8 * EARS)])
    again = know(phrase(people["moment"][:int(0.8 * EARS)] * np.float32(0.5), 0.8, 0.2)[-int(0.85 * EARS):])
    more = know(people["more"][:int(0.8 * EARS)])
    assert a.alike(again) > NAMED_SAME and a.alike(again) > a.alike(more) > a.alike(b)  # (the same words tell more)
    assert max(a.alike(b), again.alike(b), more.alike(b)) < -2.0
    assert a.alike(b) == pytest.approx(b.alike(a)) and a.alike(a) == pytest.approx(7.0, abs=0.01)
    assert Follower(net).alike(a) == 0.0  # (it follows nobody)


def test_the_name_is_what_stopped_it() -> None:
    assert HEY not in ("stop", "wait", "quiet")  # what "stopped" says: whoever says the name wants to be heard


# ------------------------------------------------------------ and in the process of its own
def test_what_the_ears_think_of_a_piece_survives_the_trip() -> None:
    piece = Piece(send=np.ones(960, dtype=np.int16), room=np.ones(320, dtype=np.int16), at=1.0, sent=True, voice_on=False,
                  talking=False, level=0.1, them=0.25, others=0.75, left_out=True, held_back=False)
    p = unpack_report(pack_report(Report(piece, 0.0, 0.0))).piece
    assert (p.them, p.others, p.left_out, p.held_back) == (0.25, 0.75, True, False)
    piece.left_out, piece.held_back = False, True
    p = unpack_report(pack_report(Report(piece, 0.0, 0.0))).piece
    assert (p.left_out, p.held_back) == (False, True)
    piece.them = piece.others = None  # nobody is followed
    p = unpack_report(pack_report(Report(piece, 0.0, 0.0))).piece
    assert p.them is None and p.others is None


def test_what_is_only_more_of_a_voice_isnt_kept_for_a_conversation_that_doesnt_know_it() -> None:
    process, moment = DuplexProcess(on_piece=lambda p: None, on_event=lambda what, info: None), np.ones(3200, np.float32)
    process.follow(moment, more=True)
    assert process._whom == []
    process.follow(moment)
    assert len(process._whom) == 2  # (the moment, and the order: for the one that is opened right after)


class Engine:
    """A conversation's sound that writes down what it is told."""

    mic_rate, out_rate, latencies = 16000, 48000, (0.02, 0.02)
    busy = False  # its devices can't be opened

    def __init__(self, **kw: Any) -> None:
        self.told_: list[tuple[str, Any]] = []
        self.is_open = False

    def follow(self, moment: np.ndarray | None, voiceprint: np.ndarray | None = None, *, more: bool = False,
               likely: float | None = None) -> None:
        self.told_.append(("follow", (moment, voiceprint, more, self.is_open)))
        if likely is not None:
            self.expect(likely)

    def told(self, theirs: bool) -> None:
        self.told_.append(("told", theirs))

    def expect(self, likely: float) -> None:
        self.told_.append(("expect", likely))

    def open(self, *_: Any) -> None:
        if self.busy:
            raise AudioDeviceError("Device unavailable")
        self.is_open = True

    def close(self) -> None:
        self.is_open = False

    def counts(self) -> dict[str, Any]:
        return {}


def test_the_process_is_told_whom_the_conversation_is_with_before_it_begins() -> None:
    from dataclasses import asdict

    devices = SimpleNamespace(find=lambda mic, speaker: ({"name": "mic"}, {"name": "speaker"}), forget=lambda: None)
    sent: list[bytes] = []
    host = Host(sent.append, devices, engine=Engine)
    moment = np.linspace(-0.5, 0.5, 30000, dtype=np.float32)  # (longer than one message)
    voiceprint = np.linspace(-1.0, 1.0, 512, dtype=np.float32)
    order = {"do": "open", "mic": None, "speaker": None, "settings": asdict(settings()), "delay": None, "drift": 0.0,
             "usual_level": None, "loud": None, "names": "", "volume": 1.0, "mic_gain": 1.0}

    def say(*messages: bytes) -> None:
        for m in messages:
            host.handle(m)

    say(*_whom(moment, voiceprint, False, -0.98765), b"J" + json.dumps(order).encode())
    engine = host._duplex
    (what, (m, v, more, was_open)), expected = engine.told_
    assert what == "follow" and not more and not was_open and expected == ("expect", -0.988)  # from its first moment on
    del engine.told_[1:]
    assert np.allclose(m, moment, atol=1e-4) and np.allclose(v, voiceprint, atol=1e-4)
    say(*_whom(moment[:8000], None, True), b'J{"do": "told", "theirs": false}', b'J{"do": "expect", "likely": -1.5}',
        *_whom(None, None, False))
    assert [t[0] for t in engine.told_] == ["follow", "follow", "told", "expect", "follow"]
    assert len(engine.told_[1][1][0]) == 8000 and engine.told_[1][1][1:] == (None, True, True)
    assert engine.told_[2][1] is False and engine.told_[3][1] == -1.5 and engine.told_[4][1][0] is None
    say(b'J{"do": "close", "which": "call"}', b"J" + json.dumps(order).encode())
    assert len(engine.told_) == 5  # the next conversation is with whoever begins it
    say(b'J{"do": "close", "which": "call"}')
    engine.busy = True
    say(*_whom(moment, None, False), b"J" + json.dumps(order).encode())  # the devices can't be opened
    assert len(engine.told_) == 6 and not engine.is_open and host._duplex is None
    engine.busy = False
    say(b"J" + json.dumps(order).encode())
    assert len(engine.told_) == 6 and engine.is_open  # nor is it with the one before then
