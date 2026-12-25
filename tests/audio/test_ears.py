"""The parts of LittleBot's ears one by one (littlebot/audio/ears/); all together: test_hearing.py."""

from __future__ import annotations

import numpy as np
import pytest

from littlebot.audio.ears.bands import BANDS, SPREAD, WINDOW, level, overlap_add
from littlebot.audio.ears.delay import DelayFinder
from littlebot.audio.ears.echo import BINS, HOP, RATE, WIN, EchoCanceller, EchoGain
from littlebot.audio.ears.front import FEATURES, Ears
from littlebot.audio.ears.net import Gru, ListeningNet, Weights
from littlebot.audio.ears.outbox import Outbox
from littlebot.audio.ears.rates import Resampler
from littlebot.audio.ears.reference import Reference
from littlebot.audio.ears.pitch import voice_pitch
from littlebot.audio.ears.talk_over import CLEAR, DUCKED, HELD, TalkOver, TalkOverSettings, UsualLevel
from tests.audio.room import db, echo_path, rms, voices

VOICES = voices()


def blocks(x: np.ndarray) -> np.ndarray:
    return x[:len(x) // HOP * HOP].reshape(-1, HOP)


# ---------------------------------------------------------------- the echo canceller
def cancel(canceller: EchoCanceller, ref: np.ndarray, mic: np.ndarray) -> np.ndarray:
    return np.concatenate([m - canceller.step(r, m) for r, m in zip(blocks(ref), blocks(mic), strict=True)])


def test_the_canceller_learns_the_room_and_keeps_it_while_somebody_talks():
    ref = VOICES["reader"]
    path = echo_path(3, 0.12) * 0.3
    echo = np.convolve(ref, path)[:len(ref)].astype(np.float32)
    person = np.zeros_like(echo)
    a, b = 4 * RATE, 4 * RATE + len(VOICES["person"])
    person[a:b] = VOICES["person"] * 0.5
    hiss = 1e-4 * np.random.default_rng(1).normal(size=len(ref)).astype(np.float32)
    canceller = EchoCanceller()
    left = cancel(canceller, ref, echo + person + hiss)
    assert db(rms(echo[2 * RATE:a]) / rms(left[2 * RATE:a])) > 18.0  # after two seconds
    assert db(rms(echo[a:b]) / rms((left - person)[a:b])) > 10.0  # still, with somebody louder than the echo
    assert db(rms(echo[b + RATE // 4:]) / rms(left[b + RATE // 4:])) > 18.0  # nothing was unlearned
    learned = canceller.impulse()
    assert np.dot(learned[:400], path[:400]) / (np.linalg.norm(learned[:400]) * np.linalg.norm(path[:400])) > 0.9


def test_the_canceller_does_nothing_while_nothing_plays():
    canceller = EchoCanceller()
    noise = np.random.default_rng(1).normal(size=(200, HOP)).astype(np.float32) * 0.05
    assert all(not canceller.step(np.zeros(HOP, dtype=np.float32), m).any() for m in noise)
    assert canceller.age == 0


def test_the_gain_follows_the_microphones_own_in_a_moment():
    rng = np.random.default_rng(2)
    gain = EchoGain()
    for k in range(60):
        echo = np.fft.rfft(rng.normal(size=WIN))
        factor = 1.0 if k < 30 else 0.4
        out = gain.step((echo * factor).astype(np.complex64), echo.astype(np.complex64))
        if k in (29, 44):
            np.testing.assert_allclose(out, factor, atol=0.05)


# ---------------------------------------------------------------- the delay
@pytest.mark.parametrize("delay", [0, 517, 4321])
def test_the_delay_is_found_within_two_seconds_with_somebody_talking(delay: int):
    ref = VOICES["reader"]
    mic = 0.2 * np.concatenate([np.zeros(delay, dtype=np.float32), ref])[:len(ref)]
    mic[:len(VOICES["person"])] += 0.2 * VOICES["person"]
    finder = DelayFinder()
    found = [k for k, (r, m) in enumerate(zip(blocks(ref), blocks(mic), strict=True)) if finder.push(r, m)]
    assert found and found[0] <= 200
    assert abs(finder.delay - delay) <= 8


def test_no_delay_is_found_in_what_only_a_person_says():
    ref, person = VOICES["reader"], np.concatenate([VOICES["person"]] * 3)
    finder = DelayFinder()
    assert not any(finder.push(r, m) for r, m in zip(blocks(ref), blocks(person), strict=False))


def test_a_known_delay_is_kept_unless_another_one_lasts():
    ref, person = VOICES["reader"], np.concatenate([VOICES["person"]] * 3)
    finder = DelayFinder(known=700)
    for r, m in zip(blocks(ref), blocks(person), strict=False):  # nothing of the voice arrives at the microphone
        finder.push(r, m)
    assert finder.delay == 700
    mic = np.concatenate([np.zeros(2100, dtype=np.float32), ref])[:len(ref)]  # another speaker, another delay
    changed = [k for k, (r, m) in enumerate(zip(blocks(ref), blocks(mic), strict=True))
               if finder.push(r, m) and finder.delay != 700]
    assert abs(finder.delay - 2100) <= 8 and 100 <= changed[0] <= 300


# ---------------------------------------------------------------- what was played, in step with the microphone
def read_back(seconds: float, *, off: float = 0.0, jitter: float = 0.002, seed: int = 4, jump_at: float = 1e9) -> tuple:
    """A tone played on a speaker whose clock runs ``off`` (a fraction) too fast, read back for a microphone."""
    rng = np.random.default_rng(seed)
    ref = Reference(48000, ahead_s=0.0)
    out, n, m, skipped = [], 0, 0, 0
    for k in range(int(seconds * 50)):
        t = k * 0.02
        if t >= jump_at and not skipped:
            skipped = 2400  # the speaker had nothing for 50 ms: what it plays from now on is heard later
        while (n + skipped) / (48000 * (1 + off)) < t + 0.1:
            x = 0.5 * np.sin(2 * np.pi * 440 * (n + np.arange(960)) / 48000)
            ref.played(x.astype(np.float32), (n + skipped) / (48000 * (1 + off)) + rng.uniform(-jitter, jitter))
            n += 960
        for _ in range(2):
            out.append(ref.read(HOP, m / RATE + rng.uniform(-jitter, jitter)))
            m += HOP
    return np.concatenate(out), ref


def phase(x: np.ndarray, hz: float = 440.0) -> np.ndarray:
    """The tone's phase in every 0.1 s, in samples at 16 kHz, without steps of whole periods."""
    t = np.arange(len(x)) / RATE
    turned = (x * np.exp(-2j * np.pi * hz * t))[:len(x) // 1600 * 1600].reshape(-1, 1600).mean(axis=1)
    return np.unwrap(np.angle(turned)) / (2 * np.pi * hz) * RATE


def test_the_reference_never_wobbles_with_the_callbacks():
    y, ref = read_back(12.0)
    p = phase(y[RATE:])
    assert np.abs(np.diff(p)).max() < 0.05  # samples: hundredths, although every time was up to 2 ms off
    assert abs(p[-1] - p[0]) < 1.0 and ref.jumps == 0
    assert 0.45 < np.abs(y[RATE:]).max() < 0.55


def test_a_speaker_with_another_clock_is_followed():
    y, ref = read_back(60.0, off=1e-4)  # 100 ppm: without following, 96 samples off after a minute
    assert ref.drift == pytest.approx(1e-4, abs=2e-5)
    p = phase(y, 440.0 * 1.0001)
    assert abs(p[-1] - p[-100]) < 1.0


def test_a_hole_in_what_was_played_is_followed_at_once():
    y, ref = read_back(10.0, jump_at=6.0)
    assert ref.jumps == 1
    before, after = phase(y[RATE:6 * RATE]), phase(y[7 * RATE:])
    assert np.abs(np.diff(after)).max() < 0.05 and np.abs(np.diff(before)).max() < 0.05


# ---------------------------------------------------------------- sample rates
@pytest.mark.parametrize("rates", [(48000, 16000), (16000, 48000), (44100, 16000), (48000, 44100), (16000, 16000)])
def test_resampling_block_by_block_has_no_seams(rates: tuple[int, int]):
    a, b = rates
    x = np.sin(2 * np.pi * 1000 * np.arange(a) / a).astype(np.float32)
    whole, parts = Resampler(a, b), Resampler(a, b)
    rng = np.random.default_rng(1)
    cuts = np.cumsum(rng.integers(1, a // 40, size=60))
    y = np.concatenate([parts.step(p) for p in np.split(x, cuts[cuts < a])])
    np.testing.assert_allclose(y, whole.step(x), atol=1e-6)
    assert abs(len(y) - b) <= 1 + 40 * b // a
    middle = y[len(y) // 4:3 * len(y) // 4]
    assert rms(middle) == pytest.approx(2 ** -0.5, abs=0.01)


def test_what_does_not_fit_the_lower_rate_is_taken_out():
    x = np.sin(2 * np.pi * 11000 * np.arange(48000) / 48000).astype(np.float32)  # would fold down to 5 kHz
    assert db(rms(Resampler(48000, 16000).step(x)[200:]) / rms(x)) < -50.0


# ---------------------------------------------------------------- bands and the network
def test_the_bands_share_every_frequency_and_the_frames_add_up_again():
    assert SPREAD.shape == (BINS, BANDS)
    np.testing.assert_allclose(SPREAD.sum(axis=1), 1.0, atol=1e-6)
    x = VOICES["person"]
    tail, out = np.zeros(HOP, dtype=np.float32), []
    padded = np.concatenate([np.zeros(HOP, dtype=np.float32), x])
    for i in range(0, len(padded) - WIN + 1, HOP):
        done, tail = overlap_add(tail, np.fft.rfft(padded[i:i + WIN] * WINDOW))
        out.append(done)
    y = np.concatenate(out)
    np.testing.assert_allclose(y[HOP:], x[:len(y) - HOP], atol=1e-5)
    assert level(np.array([1e-1, 1e-5])) == pytest.approx([0.0, -2.0], abs=0.01)


def test_a_gru_step_is_what_the_equations_say():
    rng = np.random.default_rng(3)
    n, m = 4, 3
    w = Weights({"g.weight_ih_l0": rng.normal(size=(3 * n, m)), "g.weight_hh_l0": rng.normal(size=(3 * n, n)),
                 "g.bias_ih_l0": rng.normal(size=3 * n), "g.bias_hh_l0": rng.normal(size=3 * n)})
    gru, h = Gru(w, "g"), np.zeros(n)

    def part(k: int, x: np.ndarray, h: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        s = slice(k * n, (k + 1) * n)
        return (w["g.weight_ih_l0"][s] @ x + w["g.bias_ih_l0"][s], w["g.weight_hh_l0"][s] @ h + w["g.bias_hh_l0"][s])

    for _ in range(5):
        x = rng.normal(size=m)
        r, z = (1 / (1 + np.exp(-sum(part(k, x, h)))) for k in (0, 1))
        a, b = part(2, x, h)
        h = (1 - z) * np.tanh(a + r * b) + z * h
        np.testing.assert_allclose(gru.step(x), h, atol=1e-6)


def test_the_shipped_network_answers_with_gains_and_a_likelihood():
    net = ListeningNet()
    features = np.zeros(FEATURES, dtype=np.float32) - 2.0
    for _ in range(50):
        gain, talk = net.step(features)
    assert gain.shape == (BANDS,) and 0.0 <= gain.min() and gain.max() <= 1.0 and 0.0 <= talk < 0.3


def test_something_that_is_no_number_does_not_stay_in_the_ears():
    ref = VOICES["reader"][:6 * RATE]
    echo = np.concatenate([np.zeros(500, dtype=np.float32), 0.3 * ref])[:len(ref)]
    ears = Ears(delay=500)
    played = blocks(ref.copy())
    played[200, 7] = np.nan
    with np.errstate(invalid="ignore"):
        heard = np.concatenate([ears.step(r, m).audio for r, m in zip(played, blocks(echo), strict=True)])
    assert np.isfinite(heard).all() and ears.delay == pytest.approx(500, abs=40)
    a = 4 * RATE  # two seconds after it the echo is taken out again
    assert db(rms(echo[a:]) / rms(heard[a:])) > 15.0


def test_without_an_echo_the_ears_change_nothing():
    ears = Ears(delay=500)
    silence = np.zeros(HOP, dtype=np.float32)
    x = 0.3 * VOICES["person"]
    heard = [ears.step(silence, m) for m in blocks(x)]
    y = np.concatenate([h.audio for h in heard])
    np.testing.assert_allclose(y[HOP:], x[:len(y) - HOP], atol=1e-4)  # 10 ms later, else the same
    assert np.mean([h.talk for h in heard[20:]]) > 0.6 and all(h.since_played > 0.4 for h in heard)


# ---------------------------------------------------------------- what is sent
def test_the_outbox_is_silent_until_somebody_talks_and_then_begins_with_their_first_word():
    box = Outbox()
    voice = blocks(np.concatenate([VOICES["person"]] * 2) + 1e-3)
    out = []
    for k, block in enumerate(voice):
        box.add(block, True)
        if k == 100:
            box.open(0.5)
        out.append(box.take())
    assert not np.any(out[:100])
    np.testing.assert_allclose(out[100], voice[51], atol=1e-6)
    assert box.behind_s < 0.15  # it was half a second behind and caught up while they talked


def test_the_outbox_sends_what_waits_before_it_closes_and_nothing_twice():
    box = Outbox()
    count = np.repeat(np.arange(1, 301, dtype=np.float32), HOP).reshape(-1, HOP) / 1000  # block k is all k/1000
    got: list[float] = []
    for k, block in enumerate(count):
        box.add(block, False)
        if k in (50, 200):
            box.open(0.3)
        if k in (80, 230):
            box.finish()
        got += [round(1000 * float(v)) for v in np.unique(box.take()) if v]
    assert got[0] == 22 and max(g for g in got if g < 150) == 81
    assert not box.is_open and len(got) == len(set(got)) and got == sorted(got)


# ---------------------------------------------------------------- the two steps
class Driver:
    """Runs a TalkOver every 10 ms, the voice playing all the time."""

    def __init__(self, over: TalkOver | None = None) -> None:
        self.over = over or TalkOver()
        self.t = 0.0
        self.said: list[tuple[str, float]] = []

    def run(self, seconds: float, likely: float | None, *, pitch: float = 120.0, level: float = 0.05,
            voice: bool = True) -> None:
        for _ in range(round(seconds * 100)):
            what = self.over.step(likely, level, self.t, voice_on=voice, turned_down=self.over.softer >= 1.0,
                                  pitch=pitch if likely is not None and likely > 0.4 else 0.0)
            if what:
                self.said.append((what, self.t))
            self.t += 0.01

    def held_after(self, likely: float = 0.97, most: float = 5.0) -> float | None:
        """Somebody talks from now on: after how long does the voice stop?"""
        began, n = self.t, self.what.count("hold")
        while self.t - began < most:
            self.run(0.01, likely)
            if self.what.count("hold") > n:
                return round(self.t - began, 2)
        return None

    @property
    def what(self) -> list[str]:
        return [w for w, _ in self.said]


def test_somebody_clear_is_noticed_at_once_and_stops_the_voice_a_moment_later():
    d = Driver()
    d.run(1.0, 0.03)
    d.run(0.5, 0.97)
    assert d.what == ["duck", "hold"]
    duck, hold = (t - 1.0 for _, t in d.said)
    assert duck <= 0.05 and 0.2 <= hold <= 0.3 and d.over.state == HELD


def test_somebody_who_may_be_the_one_it_talks_with_turns_it_down_and_stops_it_only_when_that_is_clear():
    """A television is somebody clear, too, and now and then sounds like them for a moment."""
    over = TalkOver()

    def talks(seconds: float, at: float, clearly: bool) -> list[str]:
        steps = (over.step(0.97, 0.05, at + 0.01 * i, voice_on=True, turned_down=over.softer >= 1.0, pitch=120.0,
                           clearly=clearly) for i in range(round(100 * seconds)))
        return [what for what in steps if what]

    assert talks(3.0, 0.0, False) == ["duck"] and over.state != HELD
    assert talks(0.02, 3.0, True) == ["hold"] and over.state == HELD
    over = TalkOver()
    assert talks(0.5, 0.0, False) == ["duck"] and over.stop_now(0.5) is not None and over.state == HELD  # a stop word would


def test_the_voice_gets_softer_with_the_evidence():
    d = Driver()
    seen = []
    for _ in range(12):
        d.run(0.01, 0.82)
        seen.append(d.over.softer)
    assert seen == sorted(seen) and any(0.1 < s < 0.9 for s in seen) and seen[-1] == 1.0


def test_perhaps_somebody_never_adds_up():
    d = Driver()
    d.run(5.0, 0.6)
    assert d.what == [] and d.over.softer == 0.0


def test_a_short_noise_turns_it_down_for_a_moment_and_makes_it_a_little_more_careful():
    d = Driver()
    d.run(0.06, 0.97)
    d.run(0.6, 0.03)
    assert d.what == ["duck", "back"] and d.said[1][1] - d.said[0][1] < 0.45 and d.over.state == CLEAR
    d.run(1.0, 0.03)
    before = d.t
    d.run(0.1, 0.97)
    assert d.what[-1] == "duck" and 0.02 <= d.said[-1][1] - before <= 0.08


def test_a_childs_babble_turns_it_down_but_does_not_stop_it():
    d = Driver()
    d.run(2.0, 0.95, pitch=420.0)
    assert d.what == ["duck", "back"] and d.over.state == CLEAR
    assert d.over.stop_now(d.t) is not None and d.over.state == HELD  # a stop word would


def test_a_few_wrong_pitches_do_not_make_a_grown_up_a_small_child():
    d = Driver()
    d.run(0.06, 0.95, pitch=440.0)  # the first sounds, misread: an overtone, or LittleBot's own voice under theirs
    d.run(0.3, 0.95, pitch=150.0)
    assert d.over.state == HELD
    d = Driver()
    d.run(0.3, 0.95, pitch=440.0, level=0.004)  # an echo's pitch, while they are hardly heard yet
    d.run(0.5, 0.95, pitch=150.0, level=0.05)
    assert d.over.state == HELD


def test_the_pitch_of_a_voice_with_one_loud_overtone():
    t = np.arange(320) / 8000
    rng = np.random.default_rng(1)

    def voice(hz: float, loud: int) -> np.ndarray:
        parts = [(6.0 if k == loud else 1.0) / k ** 0.5 * np.sin(2 * np.pi * k * hz * t + k) for k in range(1, 12)]
        return (0.03 * np.sum(parts, axis=0) + rng.normal(scale=0.003, size=len(t))).astype(np.float32)

    for hz, loud in ((110.0, 1), (150.0, 2), (150.0, 3), (220.0, 2), (400.0, 1)):
        assert voice_pitch(voice(hz, loud), 8000) == pytest.approx(hz, rel=0.06), (hz, loud)
    assert voice_pitch(rng.normal(scale=0.05, size=320).astype(np.float32), 8000) == 0.0
    assert voice_pitch(np.zeros(320, dtype=np.float32), 8000) == 0.0


def test_far_quieter_than_the_people_here_is_not_meant_for_it():
    d = Driver(TalkOver(usual=UsualLevel(0.05)))
    d.run(1.0, 0.97, level=0.004)
    assert d.what == []
    d.run(1.0, 0.97, level=0.02)
    assert d.what == ["duck", "hold"]


def test_somebody_quiet_is_heard_saying_stop_and_can_cut_in_once_they_were_understood():
    usual = UsualLevel(0.05)
    d = Driver(TalkOver(usual=usual))
    d.run(1.0, 0.97, level=0.005)  # ten times quieter than whoever talked before
    assert d.what == [] and d.over.softer == 0.0
    assert d.over.stop_now(d.t) is not None and d.over.state == HELD
    d.over.release()
    usual.learn(d.over.talk.level)  # what they said in a pause of the voice was meant for LittleBot
    d.run(0.5, 0.02)
    d.run(0.5, 0.97, level=0.005)
    assert d.what == ["duck", "hold"]


def test_the_end_of_a_question_does_not_stop_a_quick_answer():
    d = Driver()
    d.run(1.5, 0.97, voice=False)
    d.run(0.15, 0.97)  # LittleBot answers before their last word is over
    d.run(1.0, 0.03)
    assert "hold" not in d.what and d.over.state == CLEAR
    d = Driver()
    d.run(1.5, 0.97, voice=False)
    assert d.held_after() == pytest.approx(0.26, abs=0.03)  # they weren't done: now they do talk over it


def test_in_a_breath_between_two_words_of_the_voice_they_can_cut_in_as_well():
    d = Driver()
    d.run(1.0, 0.03)
    d.run(0.3, 0.97, voice=False)
    d.run(0.02, 0.97)
    assert d.what == ["hold"]


def test_the_same_humming_stops_it_once_and_after_mistakes_it_takes_longer_for_a_while():
    d = Driver()
    assert d.held_after() <= 0.3
    d.over.release(meant=False)  # nobody said anything
    assert d.held_after(most=6.0) is None  # it goes on: not again for the same one ...
    assert d.over.stop_now(d.t) is not None  # ... unless there is a "stop" in it
    d.over.release()
    d.run(0.5, 0.02)
    assert d.held_after() == pytest.approx(0.5, abs=0.03)
    for longer in (1.0, 2.0, 2.0):
        d.over.release(meant=False)
        d.run(0.5, 0.02)
        assert d.held_after() == pytest.approx(longer, abs=0.03)
    d.over.release(meant=False)
    d.run(TalkOver.MISTAKE_S * 3 + 1.0, 0.02)  # long ago now
    assert d.held_after() <= 0.3
    d.over.release(meant=False)
    d.run(0.5, 0.02)
    assert d.held_after() == pytest.approx(0.5, abs=0.03)
    d.over.release(meant=True)  # this time they were understood
    d.run(0.5, 0.02)
    assert d.held_after() <= 0.3


def test_who_was_understood_does_not_stop_it_a_second_time_in_the_same_breath():
    """The voice is over a moment after its rest was dropped: until then they may well go on talking."""
    d = Driver()
    assert d.held_after() <= 0.3
    d.over.release(meant=True)
    d.run(0.2, 0.97)
    assert d.what == ["duck", "hold"] and d.over.state == CLEAR
    d.run(0.5, 0.97, voice=False)
    assert d.held_after() <= 0.3  # LittleBot answers, and they are still talking


def test_while_the_ears_cannot_tell_nothing_counts_for_or_against_anybody():
    d = Driver()
    d.run(0.2, 0.97)
    talk = d.over.talk
    d.run(0.4, None)
    assert d.what == ["duck"] and d.over.talk is talk
    assert d.held_after() == pytest.approx(0.26, abs=0.03) and d.over.stopped_by is talk
    d = Driver()
    d.run(0.2, 0.97)
    d.run(0.4, None)
    d.run(1.0, 0.03)  # it was the voice itself
    assert d.what == ["duck", "back"]


def test_the_usual_level_comes_down_quickly_and_goes_up_slowly():
    usual = UsualLevel()
    assert usual.least(14.0) == 0.0
    usual.learn(0.05)
    usual.learn(0.01)
    down = usual.level
    usual.learn(0.05)
    assert 0.01 < down < 0.03 and down < usual.level < 0.03
    for _ in range(20):
        usual.learn(0.3)  # a child right at the microphone for a while
    assert usual.least(14.0) < down  # whoever sat across the room before is still heard


def test_a_stop_word_needs_somebody_who_was_talking_then():
    d = Driver()
    d.run(1.0, 0.02)
    assert d.over.stop_now(d.t) is None
    d.run(0.1, 0.7)
    d.run(0.4, 0.02)
    assert d.over.stop_now(1.1, own=True) is None  # too little, for a word the voice said itself
    assert d.over.stop_now(1.1) is not None and d.over.state == HELD
    d.over.release()
    assert d.over.state == CLEAR


def test_a_word_only_grown_ups_may_say_does_nothing_from_a_small_child():
    d = Driver()
    d.run(0.4, 0.9, pitch=340.0)
    assert d.over.talk.sounds_young and d.over.state != HELD
    assert d.over.stop_now(d.t, highest_hz=0.0) is None  # "wait"
    assert d.over.stop_now(d.t, highest_hz=300.0) is None and d.over.state != HELD
    assert d.over.stop_now(d.t, highest_hz=400.0) is not None and d.over.state == HELD
    d.over.release()
    d.run(0.5, 0.02)
    d.run(0.4, 0.6, pitch=120.0)
    assert d.over.stop_now(d.t, highest_hz=0.0) is not None  # a grown-up's voice is never too high


def test_it_can_wait_for_their_words_before_it_stops():
    """``through`` (assistant.interrupt: words): it says once that somebody talks, and talks on, softer."""
    d = Driver(TalkOver(TalkOverSettings(through=True)))
    d.run(1.0, 0.03)
    d.run(3.0, 0.97)
    assert d.what == ["duck", "hold"] and d.over.state == DUCKED and d.over.softer == 1.0 and d.over.holds == 0
    d.run(1.0, 0.02)
    d.run(0.5, 0.97)
    d.run(0.5, 0.02)
    assert d.what == ["duck", "hold"] and d.over.softer == 1.0  # a pause, more words: that is for the owner to decide
    number = d.over.stopped_by.number
    assert d.over.judge(number, stops=False, why="a child")  # whoever waits for their words needn't any more
    d.over.release(False)
    assert d.over.state == CLEAR and d.over.softer == 0.0  # as loud as before
    assert not d.over.judge(number, stops=False, why="a child")
    d.run(1.0, 0.97)
    assert d.what[-1] == "hold"  # nothing was stopped by mistake: the next one isn't any harder
    assert d.over.stop_now(d.t) is not None and d.over.state == HELD  # "stop" does it at once


def test_voice_recognition_can_let_the_voice_go_on():
    d = Driver()
    d.run(0.5, 0.97)
    number = d.over.stopped_by.number
    assert d.over.judge(number, stops=False, why="a child")
    d.over.release()
    d.run(1.0, 0.97)
    assert d.over.state in (CLEAR, DUCKED) and d.what.count("hold") == 1  # not by the same person again


def test_stop_is_obeyed_also_when_voice_recognition_says_it_is_somebody_else():
    """The robot listens to one of the family; the others can't talk over it, but "stop" is "stop"."""
    d = Driver()
    d.run(0.2, 0.97)
    assert not d.over.judge(d.over.talk.number, stops=False, why="not the voice it is answering")
    d.run(1.0, 0.97)
    assert "hold" not in d.what and d.over.state != HELD
    assert d.over.stop_now(d.t) is d.over.talk and d.over.state == HELD


def test_whoever_says_its_name_may_talk_over_it_from_then_on():
    d = Driver()
    d.run(0.2, 0.97)
    number = d.over.talk.number
    d.over.judge(number, stops=False, why="not the voice it is answering")
    d.run(0.6, 0.97)
    assert "hold" not in d.what
    d.over.meant(d.t)  # "Hey LittleBot"
    d.run(0.1, 0.97)
    assert d.what[-1] == "hold" and d.over.stopped_by.number == number
    assert not d.over.judge(number, stops=False, why="not the voice it is answering")  # (an answer that comes too late)
    assert d.over.stopped_by.vetoed is None


def test_a_grown_up_it_knows_needs_less():
    d = Driver(TalkOver(TalkOverSettings(speech_s=0.5)))
    d.run(0.2, 0.97)
    d.over.judge(d.over.talk.number, stops=True, name="Alex")
    d.run(0.3, 0.97)
    assert d.what == ["duck", "hold"] and d.said[-1][1] <= 0.36
