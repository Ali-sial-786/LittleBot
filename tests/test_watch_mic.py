"""scripts/watch_mic.py: the loudness numbers that tell a click from a steady noise, and the microphone's node."""

from __future__ import annotations

import array
import importlib.util
import math
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIC = "alsa_input.usb-Seeed_Studio_ReSpeaker_Lite_0000000001-00.analog-stereo"
NODES = f"""\tid 34, type PipeWire:Interface:Node/3
 \t\tobject.serial = "34"
 \t\tnode.name = "littlebot_ec_mic"
\tid 52, type PipeWire:Interface:Node/3
 \t\tobject.serial = "57"
 \t\tfactory.id = "18"
 \t\tnode.description = "ReSpeaker Lite Analog Stereo"
 \t\tnode.name = "{MIC}"
 \t\tmedia.class = "Audio/Source"
\tid 60, type PipeWire:Interface:Node/3
 \t\tnode.name = "alsa_output.usb-Jieli_Technology_UACDemoV1.0-00.analog-stereo"
"""


def _script():
    spec = importlib.util.spec_from_file_location("watch_mic", ROOT / "scripts" / "watch_mic.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _wav(path: Path, samples: list[int]) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(array.array("h", samples).tobytes())
    return path


def test_levels_tell_a_click_from_a_steady_noise_and_from_clipping(tmp_path):
    wm = _script()
    quiet = [int(150 * math.sin(i / 5)) for i in range(16000)]
    click = list(quiet)
    click[8000] = -32768  # one knock on the case: the peak alone reads like clipping
    hum = [int(6000 * math.sin(i / 5)) for i in range(16000)]  # something steady next to the microphone
    clipped = [max(-32768, min(32767, int(60000 * math.sin(i / 5)))) for i in range(16000)]

    q, c, h, o = (wm.levels(_wav(tmp_path / f"{n}.wav", s)) for n, s in
                  [("quiet", quiet), ("click", click), ("hum", hum), ("clipped", clipped)])
    assert q.peak <= 150 and q.average < 120 and q.full_scale == 0
    assert c.peak == 32768 and c.average < 300 and c.full_scale == 1
    assert 5900 <= h.peak <= 6000 and 4000 < h.average < 4500 and h.full_scale == 0
    assert o.peak == 32768 and o.average > 20000 and o.full_scale > 5000
    assert wm.peak(tmp_path / "click.wav") == 32768
    assert wm.levels(tmp_path / "missing.wav") == wm.Levels(0, 0, 0)
    assert wm.levels(_wav(tmp_path / "empty.wav", [])) == wm.Levels(0, 0, 0)


def test_a_line_keeps_the_old_columns_and_adds_the_averages():
    wm = _script()
    text = wm.line(wm.Levels(3244, 410, 0), wm.Levels(19606, 2100, 0), wm.Levels(0, 0, 0))
    assert text.startswith("usb mic 19606  echo-cancelled  3244  speaker     0  ok")
    assert "average: usb mic  2100  echo-cancelled   410" in text and "at full scale: usb mic 0 samples" in text
    muted = wm.line(wm.Levels(100, 20, 0), wm.Levels(32768, 9000, 412), wm.Levels(0, 0, 0))
    assert "MUTED" in muted and "at full scale: usb mic 412 samples" in muted


def test_the_usb_microphone_and_its_id_are_found_in_pipewires_listing():
    wm = _script()
    assert wm.usb_mic(NODES) == MIC
    assert wm.node_id(MIC, NODES) == 52
    assert wm.node_id("littlebot_ec_mic", NODES) == 34
    assert wm.node_id("not_there", NODES) is None and wm.usb_mic("") is None
