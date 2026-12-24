"""scripts/speech_autotest.py: voices and listening services tested on known sentences (fakes, no network)."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

from littlebot.assistant.speech import SpeechError, STTEvent
from littlebot.assistant.stt import STTChain
from littlebot.assistant.tts import TTSChain

ROOT = Path(__file__).resolve().parent.parent
SAID = ("Add milk and eggs.", "Make it louder please.")


@pytest.fixture
def script(monkeypatch):
    spec = importlib.util.spec_from_file_location("speech_autotest", ROOT / "scripts" / "speech_autotest.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "speech_autotest", mod)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    mod.WAIT_S, mod.SETTLE_S, mod.LEAD_S = 0.8, 0.1, 0.2
    return mod


class _Voice:
    is_cloud, sample_rate = True, 24000

    def __init__(self, name, fails=False):
        self.name, self.fails = name, fails

    def missing(self):
        return None

    async def warm(self):
        pass

    async def stream(self, text):
        if self.fails:
            raise SpeechError("quota")
        yield (0.3 * np.sin(np.arange(9600) / 20)).astype(np.float32)  # 0.4 s


class _Ear:
    """Hears ``words`` in turn: the first words with the voice, the turn's end ``late`` blocks after it stopped."""

    is_cloud = streaming = True

    def __init__(self, name, words, late=1, missing=None, dies=False):
        self.name, self.words, self.late, self._missing, self.dies = name, list(words), late, missing, dies
        self.opened = 0

    def missing(self):
        return self._missing

    async def open(self, on_event):
        self.opened += 1
        self.on_event, self.loud, self.quiet = on_event, False, 0
        return self

    async def feed(self, samples):
        if float(np.sqrt(np.mean(samples ** 2))) > 0.02:
            if self.dies:
                self.on_event(STTEvent("error", detail="closed"))
                return
            if not self.loud:
                self.on_event(STTEvent("partial", text=self.words[0].split()[0]))
            self.loud, self.quiet = True, 0
        elif self.loud:
            self.quiet += 1
            if self.quiet == self.late:
                self.loud = False
                self.on_event(STTEvent("end_of_turn", text=self.words.pop(0)))

    async def reset(self):
        pass

    async def aclose(self):
        pass


def _run(script, voices, ears, out):
    ok = lambda: True  # noqa: E731
    return asyncio.run(script.run(TTSChain(voices, cloud_ok=ok), STTChain(ears, cloud_ok=ok), out, SAID))


def _row(lines, name):
    return next(x for x in lines if x.startswith(f"  {name} ")).split()


def test_known_words_are_scored_and_timed(script, tmp_path):
    good = _Ear("good", ["add milk and eggs", "Make it louder, please."])
    slow = _Ear("slow", ["add milk and legs", "play a leopard video"], late=5)
    lines = _run(script, [_Voice("cartesia"), _Voice("fish", fails=True)],
                 [good, slow, _Ear("off", [], missing="no_key")], tmp_path)
    g, s = _row(lines, "good"), _row(lines, "slow")
    assert g[1:5] == ["100", "%", "0", "0"] and s[1:5] == ["38", "%", "5", "4"]
    assert int(s[6]) - int(g[6]) > 200  # four blocks of 80 ms later
    assert "  Most accurate: good" in lines and "  Quickest to finish: good" in lines
    assert "listening off: not tested (no_key)" in lines
    assert any("heard 'play a leopard video' for 'Make it louder please.'" in x for x in lines)
    assert "(quota)" in next(x for x in lines if x.startswith("  fish "))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["01-cartesia.wav", "02-cartesia.wav"]


def test_a_small_lead_is_too_close_to_call(script, tmp_path):
    ears = [_Ear("a", SAID), _Ear("b", ["Add milk and legs.", SAID[1]])]
    assert any("too close to call between a and b (0 and 1 words wrong)" in x
               for x in _run(script, [_Voice("cartesia")], ears, tmp_path))


def test_a_service_that_dies_is_opened_again_for_the_next_sentence(script, tmp_path):
    dies = _Ear("dies", SAID, dies=True)
    lines = _run(script, [_Voice("cartesia")], [_Ear("a", SAID), dies], tmp_path)
    assert dies.opened == 2 and _row(lines, "dies")[-1] == "2" and _row(lines, "a")[-1] == "0"


def test_wrong_words(script):
    assert script.wrong_words("What's the weather?", "whats the weather") == 0
    assert script.wrong_words("a little louder please", "a little leopard") == 2
    assert script.wrong_words("stop", "") == 1


@pytest.mark.parametrize("voices", [1, 2, 3, 4])
def test_every_voice_gets_noise_and_quiet(script, voices):
    seen = {(i % voices, script.is_noisy(i, voices)) for i in range(len(script.SENTENCES))}
    assert len(seen) == 2 * voices


def test_noise_is_as_far_below_the_voice_as_said(script):
    noise = script.room(16000, True, 1)
    assert 20 * np.log10(script.SPEECH_RMS / np.sqrt(np.mean(noise ** 2))) == pytest.approx(script.NOISE_DB, abs=0.1)
