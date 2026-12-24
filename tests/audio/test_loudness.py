"""How loud people come out of LittleBot's ears (littlebot/audio/ears/loudness.py)."""

from __future__ import annotations

import numpy as np
import pytest

from littlebot.audio.ears.loudness import LEAST, LOUD, STEP, Loudness

HOP = 160


def speech(seconds: float, loud: float, seed: int = 0) -> np.ndarray:
    """Syllables, four a second, their middle ``loud`` (RMS of 10 ms), and nearly nothing between them."""
    n = round(seconds * 100)
    at = np.arange(n) / 100
    shape = np.maximum(0.02, np.sin(2 * np.pi * 2 * at) ** 2)
    noise = np.random.default_rng(seed).normal(0, 1, (n, HOP)).astype(np.float32)
    noise /= np.sqrt(np.mean(noise ** 2, axis=1, keepdims=True))
    return noise * (loud * shape)[:, None].astype(np.float32)


def through(ears: Loudness, x: np.ndarray, talk: float | None = 0.95) -> np.ndarray:
    return np.stack([ears.step(b, float(np.sqrt(np.mean(b ** 2))), talk) for b in x])


def rms(x: np.ndarray) -> np.ndarray:
    return np.sqrt(np.mean(x ** 2, axis=1))


@pytest.mark.parametrize("loud", [0.3, 0.9, 1.6])
def test_a_microphone_that_is_far_too_loud_is_turned_down_within_a_few_words(loud: float):
    ears = Loudness()
    out = rms(through(ears, speech(12.0, loud)))
    assert np.percentile(out[300:], 95) == pytest.approx(LOUD, rel=0.25)
    assert np.percentile(out[150:300], 95) < 2 * LOUD  # nearly there after a second and a half
    # the pauses between the syllables stay as much quieter as they were: nothing is squashed
    assert np.percentile(out[300:], 95) / np.percentile(out[300:], 5) == pytest.approx(
        np.percentile(rms(speech(12.0, loud))[300:], 95) / np.percentile(rms(speech(12.0, loud))[300:], 5), rel=0.25)


def test_a_quiet_microphone_is_left_alone():
    x = speech(8.0, 0.08)
    ears = Loudness()
    assert np.array_equal(through(ears, x), x) and ears.gain == 1.0


def test_only_people_talking_say_anything_about_the_microphone():
    ears = Loudness()
    noise = speech(5.0, 0.9)
    through(ears, noise, talk=0.3)  # a vacuum cleaner
    through(ears, noise, talk=None)  # LittleBot's own voice is being taken out: it can't be told right now
    through(ears, noise * (LEAST / 2), talk=0.95)
    assert ears.level is None and ears.gain == 1.0


def test_it_changes_so_gently_that_nobody_hears_it():
    ears = Loudness()
    x = np.ones((400, HOP), dtype=np.float32) * 0.9
    out = through(ears, x).reshape(-1)
    steps = out[1:] / out[:-1]
    assert steps.min() > STEP ** (-1.2 / HOP) and steps.max() <= 1.0
    assert out[-1] == pytest.approx(LOUD, rel=0.02)


def test_somebody_quiet_after_somebody_loud_is_heard_as_they_are_again():
    ears = Loudness()
    through(ears, speech(6.0, 0.9))
    assert ears.gain < 0.25
    out = rms(through(ears, speech(30.0, 0.1, seed=1)))
    assert ears.gain == 1.0 and np.percentile(out[-300:], 95) == pytest.approx(0.1, rel=0.1)


def test_what_was_learned_counts_from_the_first_word_on():
    ears = Loudness()
    through(ears, speech(6.0, 0.9))
    again = Loudness(ears.level)
    assert again.gain == pytest.approx(ears.gain, rel=0.05)
    for odd in (0.0, -1.0, float("nan"), float("inf"), 1e-6):
        assert Loudness(odd).level is None and Loudness(odd).gain == 1.0
