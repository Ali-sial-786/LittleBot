"""scripts/mic_noise.py: names the noise at the microphone (hum, rumble, whine, hiss) from a quiet recording."""

from __future__ import annotations

import importlib.util
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from littlebot.core.paths import PROJECT_ROOT

SCRIPT = PROJECT_ROOT / "scripts" / "mic_noise.py"
RATE = 16000


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("mic_noise", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _t(seconds: float = 4.0) -> np.ndarray:
    return np.arange(int(RATE * seconds)) / RATE


def _scaled(x: np.ndarray, average: float) -> np.ndarray:
    return (x * (average / np.mean(np.abs(x)))).astype(np.int16)


def test_mains_hum_is_named_with_its_frequency() -> None:
    mod = _load()
    t = _t()
    x = sum(np.sin(2 * np.pi * 60 * k * t) / k for k in (1, 2, 3, 5)) + 0.02 * np.random.default_rng(1).normal(size=len(t))
    a = mod.analyse([_scaled(x, 4500)])
    assert a["mains"][0] == 60 and a["mains"][1] > 0.8
    assert a["verdict"].startswith("mains hum (60 Hz") and "charger" in a["verdict"]
    x50 = np.sin(2 * np.pi * 50 * t) + 0.5 * np.sin(2 * np.pi * 150 * t)
    assert mod.analyse([_scaled(x50, 3000)])["mains"][0] == 50


def test_rumble_from_moving_air_or_shaking() -> None:
    mod = _load()
    rng = np.random.default_rng(2)
    white = rng.normal(size=len(_t()))
    low = np.convolve(white, np.ones(120) / 120, mode="same")  # nearly all of it below about 130 Hz, no tone
    a = mod.analyse([_scaled(low, 4500)])
    assert a["bands"][0][1] + a["bands"][1][1] > 0.6 and a["tones"] == []
    assert a["verdict"].startswith("rumble") and "fan" in a["verdict"] and "steady" in a["verdict"]


def test_a_whine_names_its_tone() -> None:
    mod = _load()
    t = _t()
    x = np.sin(2 * np.pi * 2300 * t) + 0.05 * np.random.default_rng(3).normal(size=len(t))
    a = mod.analyse([_scaled(x, 2000)])
    assert a["tones"][0][0] == 2300
    assert a["verdict"].startswith("a whine: one tone at 2300 Hz")
    low = mod.analyse([_scaled(np.sin(2 * np.pi * 180 * t) + 0.05 * np.random.default_rng(4).normal(size=len(t)), 2000)])
    assert low["verdict"].startswith(("a low hum: one tone at 180 Hz", "mains hum"))


def test_hiss_a_quiet_room_and_room_sounds() -> None:
    mod = _load()
    rng = np.random.default_rng(5)
    white = rng.normal(size=len(_t()))
    assert mod.analyse([_scaled(white, 3000)])["verdict"].startswith("hiss")
    assert mod.analyse([_scaled(white, 40)])["verdict"].startswith("quiet")
    bursts = white * (np.sin(2 * np.pi * 0.7 * _t()) > 0.6)  # loud now and then, silent between
    assert mod.analyse([_scaled(bursts, 1500)])["verdict"].startswith("it comes and goes")


def test_the_louder_of_two_microphones_is_looked_at_and_both_are_shown(tmp_path: Path,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    mod = _load()
    t = _t(2.0)
    hum = _scaled(np.sin(2 * np.pi * 60 * t), 5000)
    quiet = _scaled(np.random.default_rng(6).normal(size=len(t)), 30)
    path = tmp_path / "two.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.stack([quiet, hum], axis=1).astype("<i2").tobytes())
    assert mod.main(["--wav", str(path)]) == 0
    out = capsys.readouterr().out
    assert "microphone 1: average 30" in out and "microphone 2: average 5000" in out
    assert "looks like:  mains hum (60 Hz" in out and "clear tones:  60 Hz" in out


def test_fan_test_measures_stops_the_fan_and_always_switches_it_back_on(monkeypatch: pytest.MonkeyPatch,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    mod = _load()
    white = np.random.default_rng(7).normal(size=len(_t()))
    loud, soft = mod.analyse([_scaled(white, 4000)]), mod.analyse([_scaled(white, 300)])
    heard = iter([loud, soft])
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(mod, "listen", lambda mic, seconds: next(heard))
    monkeypatch.setattr(mod, "fan_rpm", lambda: 0 if mod.FAN_OFF in calls and mod.FAN_AUTO not in calls else 4200)
    monkeypatch.setattr(mod, "pinctrl", lambda args: calls.append(args) or True)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    assert mod.fan_test("mic", 4.0) == 0
    assert calls == [mod.FAN_OFF, mod.FAN_AUTO]
    out = capsys.readouterr().out
    assert "fan running: 4200 rpm" in out and "fan stopped: 0 rpm, then switched back on: yes" in out
    assert "so:  the fan: the noise fell by 9" in out

    def broken(mic: str, seconds: float) -> Any:  # the second recording blows up: the fan still comes back
        if mod.FAN_OFF in calls:
            raise RuntimeError("boom")
        return loud

    calls.clear()
    monkeypatch.setattr(mod, "listen", broken)
    with pytest.raises(RuntimeError):
        mod.fan_test("mic", 4.0)
    assert calls == [mod.FAN_OFF, mod.FAN_AUTO]


def test_fan_test_verdicts_and_no_fan(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    mod = _load()
    a = {"average": [4000.0]}
    assert mod.compare(a, {"average": [3900.0]}).startswith("not the fan")
    assert mod.compare(a, {"average": [2600.0]}).startswith("partly the fan")
    assert mod.compare(a, {"average": [900.0]}).startswith("the fan:")
    assert mod.compare({"average": [50.0]}, {"average": [40.0]}).startswith("it was quiet already")
    calls: list[Any] = []
    monkeypatch.setattr(mod, "fan_rpm", lambda: None)
    monkeypatch.setattr(mod, "pinctrl", lambda args: calls.append(args) or True)
    assert mod.fan_test("mic", 4.0) == 1 and calls == []  # no fan: nothing is touched
    assert "no fan found" in capsys.readouterr().out
