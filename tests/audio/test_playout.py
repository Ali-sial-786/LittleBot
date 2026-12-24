"""Smooth playing of the voice (littlebot/audio/playout.py): a reserve, ringing on, catching up."""

from __future__ import annotations

import numpy as np
import pytest

from littlebot.audio.playout import BASE_S, MOST_S, Playout

RATE = 48000
FRAME = 960


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def tone(seconds: float, level: float = 0.1, start: int = 0, hz: float = 150.0) -> np.ndarray:
    t = (np.arange(int(seconds * RATE)) + start) / RATE
    return (level * (np.sin(2 * np.pi * hz * t) + 0.5 * np.sin(4 * np.pi * hz * t))).astype(np.float32)


def run(arrivals: list[float], seconds: float, sound: np.ndarray | None = None) -> tuple[np.ndarray, Playout]:
    """Frame i of ``sound`` arrives at ``arrivals[i]``; the speaker asks for 20 ms every 20 ms."""
    sound = tone(len(arrivals) * 0.02) if sound is None else sound
    clock = Clock()
    p = Playout(RATE, now=clock)
    events = sorted((a, i) for i, a in enumerate(arrivals))
    out, k = [], 0
    for block in range(int(seconds / 0.02)):
        while k < len(events) and events[k][0] <= block * 0.02:
            clock.t = events[k][0]
            i = events[k][1]
            p.push(sound[i * FRAME:(i + 1) * FRAME])
            k += 1
        clock.t = block * 0.02
        out.append(p.pull(FRAME))
    return np.concatenate(out), p


def silent_ms(y: np.ndarray) -> float:
    """Dead silence between the first and the last sound."""
    e = np.abs(y[:len(y) // 48 * 48].reshape(-1, 48)).max(axis=1)
    on = np.flatnonzero(e > 1e-4)
    return float((e[on[0]:on[-1]] <= 1e-4).sum()) if len(on) else 0.0


def test_everything_pushed_comes_out_in_order_after_a_short_reserve():
    sound = tone(1.0)
    out, p = run([i * 0.02 for i in range(50)], 1.4, sound)
    start = int(np.argmax(np.abs(out) > 1e-4))
    assert start / RATE <= BASE_S + 0.04
    got = out[start:start + len(sound) - FRAME]
    fade = int(0.004 * RATE) + 1
    lead = int(np.argmax(np.abs(sound) > 1e-4))
    np.testing.assert_allclose(got[fade:fade + 40000], sound[lead + fade - 1:lead + fade - 1 + 40000], atol=0.02)
    assert p.gaps <= 1  # only the end of the sound itself


def test_a_little_lateness_is_not_heard():
    rng = np.random.default_rng(1)
    out, p = run([i * 0.02 + float(rng.uniform(0, 0.03)) for i in range(200)], 4.0)
    assert silent_ms(out[: 48000 * 3]) == 0


def test_a_hole_in_the_network_rings_on_and_grows_the_reserve():
    late = [i * 0.02 + (0.15 if 100 <= i < 108 else 0.0) for i in range(300)]
    late = [max(late[:i + 1]) for i in range(len(late))]
    out, p = run(late, 6.0)
    assert p.gaps >= 1
    assert p.target_s > BASE_S + 0.02
    assert p.target_s <= MOST_S
    body = out[int(1.9 * RATE):int(2.4 * RATE)]
    assert silent_ms(body) < 130  # of 150: it rang on, and didn't wait for the whole bigger reserve
    assert p.stretched_s > 0  # that one it built while playing
    assert np.abs(np.diff(out)).max() < 0.05  # and nowhere broke off with a click


def test_a_long_pause_between_sentences_is_not_a_gap():
    sound = np.concatenate([tone(0.5), np.zeros(int(0.1 * RATE), dtype=np.float32), tone(0.5)])
    arrivals = [i * 0.02 for i in range(30)] + [2.0 + i * 0.02 for i in range(25)]
    out, p = run(arrivals, 3.0, sound)
    assert p.gaps <= 1  # the end of the last sentence at most, never the pause


def test_a_pile_is_caught_up_in_pauses_and_a_little_faster():
    clock = Clock()
    p = Playout(RATE, now=clock)
    speech = np.concatenate([np.concatenate([tone(0.6), np.zeros(int(0.4 * RATE), dtype=np.float32)])] * 6)
    p.push(speech[: 2 * RATE])  # two seconds at once (the voice was held), then in real time
    heard = 0
    for block in range(1000):
        clock.t = block * 0.02
        i = 2 * RATE + block * FRAME
        if i + FRAME <= len(speech):
            p.push(speech[i:i + FRAME])
        out = p.pull(FRAME)
        heard += FRAME if np.abs(out).max() > 0 else 0
        if i + FRAME > len(speech) and p.queued_s == 0:
            break
    assert p.caught_up_s > 0.7
    assert p.dropped_s == 0


def test_loud_sound_loses_a_whole_period_so_no_click():
    clock = Clock()
    p = Playout(RATE, now=clock)
    p.push(tone(1.0))
    out = []
    for block in range(45):
        clock.t = block * 0.02
        out.append(p.pull(FRAME))
    y = np.concatenate(out)
    assert p.caught_up_s > 0.03
    steepest = np.abs(np.diff(tone(0.2))).max()
    assert np.abs(np.diff(y[int(0.01 * RATE):int(0.6 * RATE)])).max() < 1.6 * steepest


def test_a_short_word_is_played_even_if_the_reserve_never_fills():
    out, _ = run([0.0], 0.5, tone(0.02))
    assert np.abs(out).max() > 0.05


def test_clear_empties_it_and_a_huge_pile_drops_the_oldest():
    p = Playout(RATE, now=Clock())
    p.longest_s = 1.0
    for i in range(100):
        p.push(tone(0.02, start=i * FRAME))
    assert p.queued_s == pytest.approx(1.0, abs=0.03)
    assert p.dropped_s == pytest.approx(1.0, abs=0.03)
    p.clear()
    assert p.queued_s == 0
    assert not np.any(p.pull(FRAME))


def words(*parts: tuple[float, float]) -> np.ndarray:
    """(seconds, level) after each other: a level of 0 is a pause."""
    return np.concatenate([tone(s, level) for s, level in parts])


def played(sound: np.ndarray, seconds: float) -> tuple[Playout, Clock]:
    """All of ``sound`` is there; the speaker has had this much of it."""
    clock = Clock()
    p = Playout(RATE, now=clock)
    p.push(sound)
    p.target_s = MOST_S  # nothing to catch up with: every sample as it came
    p.longest_s = 100.0
    for _ in range(round(seconds / 0.02)):
        clock.t += 0.02
        p.pull(FRAME)
    return p, clock


def test_after_a_false_alarm_the_word_it_was_cut_off_in_is_said_again(monkeypatch):
    monkeypatch.setattr("littlebot.audio.playout.CATCH_UP_S", 100.0)
    sound = words((0.5, 0.1), (0.1, 0.0), (0.6, 0.1), (0.1, 0.0), (0.6, 0.1))
    p, clock = played(sound, 1.0)  # 0.4 s into the second word, which began at 0.6 s
    back = p.rewind(0.02, 1.5)
    assert back == pytest.approx(0.4, abs=0.011)
    out = []
    for _ in range(50):
        clock.t += 0.02
        out.append(p.pull(FRAME))
    out = np.concatenate(out)
    assert np.abs(out[:FRAME]).max() > 0.05  # at once, without collecting a reserve first
    start = round((1.0 - back) * RATE)
    np.testing.assert_allclose(out[FRAME:40000], sound[start + FRAME:start + 40000], atol=1e-6)  # and nothing is lost


def test_without_a_pause_it_goes_back_to_the_quietest_moment(monkeypatch):
    monkeypatch.setattr("littlebot.audio.playout.CATCH_UP_S", 100.0)
    sound = words((0.8, 0.1), (0.05, 0.02), (1.0, 0.1))
    p, _ = played(sound, 1.2)
    assert p.rewind(0.02, 0.6) == pytest.approx(0.375, abs=0.026)  # the softer 50 ms at 0.8 s


def test_it_never_goes_back_further_than_asked_nor_less(monkeypatch):
    monkeypatch.setattr("littlebot.audio.playout.CATCH_UP_S", 100.0)
    p, _ = played(words((0.2, 0.1), (0.1, 0.0), (1.5, 0.1)), 1.4)  # the pause was 1.1 s ago
    assert 0.1 <= p.rewind(0.1, 0.5) <= 0.5
    p, _ = played(words((0.2, 0.1), (0.1, 0.0), (1.5, 0.1)), 1.4)
    assert p.rewind(0.1, 1.5) == pytest.approx(1.1, abs=0.011)


def test_there_is_nothing_to_go_back_to_before_it_said_anything():
    p = Playout(RATE, now=Clock())
    assert p.rewind(0.0, 1.0) == 0.0 and p.queued_s == 0.0
    p, _ = played(words((1.0, 0.1)), 0.5)
    p.clear()
    assert p.rewind(0.0, 1.0) == 0.0  # what was dropped stays dropped


def test_after_one_bad_moment_the_reserve_becomes_small_again():
    """The Wi-Fi was away for 0.2 s, and everything after it comes that much later: from then on it isn't late."""
    arrivals = [i * 0.02 + (0.2 if i > 100 else 0.0) for i in range(2000)]
    _, soon = run(arrivals[:160], 3.0)
    _, later = run(arrivals, 39.0)  # (10 ms less a second)
    assert soon.target_s > BASE_S + 0.1 and later.target_s == pytest.approx(BASE_S, abs=0.011)
    assert later.gaps == 1 and later.dropped_s == 0


def test_a_voice_whose_sender_keeps_ahead_is_played_as_it_is():
    """The assistant has whole sentences ready: nothing to wait for, to catch up with or to drop."""
    sound = tone(20.0)
    sound[-RATE // 10:] *= np.linspace(1.0, 0.0, RATE // 10, dtype=np.float32)  # it ends, and doesn't break off
    clock = Clock()
    p = Playout(RATE, now=clock, paced=True)
    p.push(sound)
    out = []
    for block in range(1010):
        clock.t = block * 0.02
        out.append(p.pull(FRAME))
    y = np.concatenate(out)
    assert (p.caught_up_s, p.stretched_s, p.dropped_s, p.gaps) == (0.0, 0.0, 0.0, 0)
    np.testing.assert_allclose(y[FRAME:len(sound)], sound[FRAME:], atol=1e-6)  # (from the first block on)
