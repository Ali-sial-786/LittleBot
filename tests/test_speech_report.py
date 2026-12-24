"""scripts/speech_report.py: the speech services compared from the robot's own logs (made-up lines, no network)."""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib.util
import json
import random
import sys
from pathlib import Path

import numpy as np
import pytest

from littlebot.assistant.speech import SpeechError
from littlebot.assistant.tts import TTSChain

ROOT = Path(__file__).resolve().parent.parent
T0 = dt.datetime(2026, 12, 20, 18, 0, 0)


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("speech_report", ROOT / "scripts" / "speech_report.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["speech_report"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _line(at_s: float, msg: str) -> str:
    ts = (T0 + dt.timedelta(seconds=at_s)).isoformat(timespec="milliseconds")
    return json.dumps({"ts": ts, "level": "INFO", "logger": "littlebot.assistant", "msg": msg})


def _turn(text_ms, audio_ms, tts, by="brain"):
    return (f"assistant turn: by={by} stt=assemblyai first_text_ms={text_ms} first_audio_ms={audio_ms} total_ms=4000 "
            f"tools=- tts={tts} model=claude-haiku-5-5 mouth_frames=9 quiet_cut_ms=0 prefix=-")


LOG = [
    _line(0.0, "assistant stt: compare assemblyai 'What is the weather?'"),
    _line(0.3, "assistant stt: compare elevenlabs 'what is the weather'"),
    _line(2.0, "assistant: said \"It's sunny. Lovely!\""),
    _line(3.0, _turn(600, 900, "cartesia")),
    _line(30.0, "assistant stt: compare elevenlabs 'play a leopard'"),
    _line(30.2, "assistant stt: compare assemblyai 'play it louder'"),
    _line(33.0, "assistant: said 'Turning it up.'"),
    _line(34.0, _turn(500, 1000, "cartesia")),
    _line(60.0, "assistant stt: compare assemblyai 'stop'"),
    _line(61.0, _turn(None, 50, "cartesia", by="stop")),
    _line(70.0, "assistant tts: cartesia failed (timeout); trying the next voice"),
    _line(71.0, _turn(500, 3500, "elevenlabs")),
    _line(80.0, "assistant stt: elevenlabs stopped (quota)"),
    _line(80.0, "assistant stt: elevenlabs (comparison) stopped (quota)"),
]


def _write(folder: Path) -> None:
    (folder / "littlebot.log.1").write_text("\n".join(LOG[:6]) + "\n\x00\x00{broken\n", encoding="utf-8")
    (folder / "littlebot.log").write_text("\n".join(LOG[4:]), encoding="utf-8")  # two lines are in both


def test_report_counts_each_service(script, tmp_path, capsys):
    _write(tmp_path)
    assert script.main(["--logs", str(tmp_path), "--no-journal"]) == 0
    out = capsys.readouterr().out
    assert "3 turns: 1 heard the same, 1 differently, 1 not by all of them" in out
    rows = {line.split()[0]: line.split()[1:] for line in out[out.index("3 turns:"):].splitlines()
            if line.startswith("  ") and line.split()}
    assert out.count("failed: elevenlabs 1x (quota)") == 1  # the "(comparison) stopped" line isn't a second failure
    assert "failed: cartesia 1x (timeout)" in out
    assert rows["assemblyai"] == ["3", "0", "50", "%", "100", "0"]
    assert rows["cartesia"] == ["3", "400", "-", "1"]  # 300 and 500 ms; "stop" had no text to time


def test_journal_prefix_and_other_lines_are_handled(script):
    recs = script.parse(["Dec 20 18:01:45 littlebot littlebot[1126]: " + LOG[0], LOG[0], "noise", _line(1, "other")])
    assert len(recs) == 1


def test_no_side_by_side_says_what_is_missing(script, tmp_path, capsys):
    (tmp_path / "littlebot.log").write_text(LOG[3], encoding="utf-8")
    script.main(["--logs", str(tmp_path), "--no-journal"])
    out = capsys.readouterr().out
    assert "assistant.log_words: true" in out and "Only one voice has spoken" in out


def test_each_service_on_its_own_chats(script, capsys):
    def ended(ms):
        return f"assistant: their turn ended (3 words, 900 ms from its start, {ms} ms after their voice stopped)"

    def listening(name):
        return f"assistant: listening 310 ms after the wake word (speech-to-text: {name}; call audio 20 ms, more)"

    script.report_answered(script.parse([
        _line(0, listening("deepgram")), _line(1, ended(300)), _line(2, _turn(1, 2, "cartesia").replace(
            "assemblyai", "deepgram")),
        _line(10, listening("assemblyai")), _line(11, ended(1000)), _line(12, _turn(1, 2, "cartesia")),
        _line(13, "assistant: speech-to-text assemblyai failed (timeout); switching"),
        _line(14, ended(500)), _line(15, _turn(1, 2, "cartesia").replace("assemblyai", "elevenlabs")),
        _line(20, listening("assemblyai")),
        _line(21, "assistant no turn: stt=assemblyai listened_s=9.0 carry_s=0.0 mic_s=9.0 voice_s=2.5 quiet_ms=1"),
        _line(30, "assistant no turn: stt=assemblyai listened_s=9.0 carry_s=0.0 mic_s=9.0 voice_s=0.1 quiet_ms=1"),
    ]))
    rows = {x.split()[0]: x.split()[6:] for x in capsys.readouterr().out.splitlines() if "20 Dec" in x}
    assert rows["deepgram"] == ["1", "1", "0", "0", "300", "-"]
    assert rows["assemblyai"] == ["2", "1", "1", "0", "1000", "-"]
    assert rows["elevenlabs"] == ["0", "1", "0", "0", "500", "-"]


def test_says_when_a_second_service_really_listened(script, capsys):
    ready = "assistant stt: assemblyai, elevenlabs, vosk (no_model)"
    script.report_compared(script.parse([
        _line(0, "assistant stt: the elevenlabs comparison needs assistant.log_words: true"), _line(0.1, ready),
        _line(60, "assistant stt: the elevenlabs comparison needs assistant.log_words: true"), _line(60.1, ready),
        _line(70, "assistant stt: assemblyai listening for 20 keyterms"),
        _line(71, "assistant stt: elevenlabs skipped (no_key)"),
        _line(120, ready + "; elevenlabs also listens, to compare"),
        _line(180, ready),
    ]))
    lines = [x.split("  ")[-1] for x in capsys.readouterr().out.splitlines() if "20 Dec" in x]
    assert lines == ["NOT compared: elevenlabs was chosen, but writing the words in the log was off",
                     "compared: elevenlabs listened too", "NOT compared: no second service"]


def test_judge_hides_names_and_counts_picks(script, capsys):
    recs = script.parse(LOG)
    _, differ, _ = script.split_turns(script.pair(script.heard_rows(recs)), ["assemblyai", "elevenlabs"])
    seen: list[str] = []

    def right(_prompt: str) -> str:
        seen.append(capsys.readouterr().out)
        line = next(x for x in seen[-1].splitlines() if x.endswith("play it louder"))
        return line.strip()[0]

    for seed in range(4):  # whichever letter it got
        assert script.judge(differ, script.answers(recs), 5, ask=right, rng=random.Random(seed)) == {"assemblyai": 1}
    assert not any("assemblyai" in s for s in seen[:1]) and "Turning it up." in seen[0]


class _Voice:
    is_cloud, sample_rate = False, 24000

    def __init__(self, name: str, fails: bool = False, missing: str | None = None) -> None:
        self.name, self.fails, self._missing, self.said = name, fails, missing, []

    def missing(self):
        return self._missing

    async def warm(self):
        pass

    async def stream(self, text):
        self.said.append(text)
        if self.fails:
            raise SpeechError("auth")
        yield np.full(2400, 0.1, dtype=np.float32)


def test_every_voice_says_the_same_words(script, tmp_path, capsys):
    good, bad, off = _Voice("cartesia"), _Voice("fish", fails=True), _Voice("qwen", missing="no_key")
    chain = TTSChain([good, bad, off], cloud_ok=lambda: True)
    texts = ["It's sunny.", "Turning it up."]
    results = asyncio.run(script.try_voices(chain, texts, tmp_path))
    script.report_voices(results, tmp_path)
    out = capsys.readouterr().out
    assert good.said == bad.said == texts and off.said == []
    assert "qwen: not tried (no_key)" in out and "2x auth" in out
    assert sorted(p.name for p in tmp_path.iterdir()) == ["01-cartesia.wav", "02-cartesia.wav"]


def test_long_answers_end_on_a_sentence(script):
    assert script.shorten("One. " * 100).endswith("One.") and len(script.shorten("One. " * 100)) <= script.MAX_CHARS
