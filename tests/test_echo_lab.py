"""scripts/echo_lab.py: the switches, PipeWire's canceller swapped on and off in its file, and the measuring."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("echo_lab", ROOT / "scripts" / "echo_lab.py")
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


def test_switches_are_read_and_checked():
    assert lab.parse_pairs(["copy=on", "limit=1.5", "MIC_GAIN=60%", "interrupt=talk"]) == {
        "copy": "on", "limit": "1.5", "mic_gain": "60", "interrupt": "talk"}
    for bad in ("copy", "copy=maybe", "volume=3", "limit=loud", "mic_gain=400", "interrupt=shout"):
        with pytest.raises(ValueError):
            lab.parse_pairs([bad])
    assert lab.config_value("copy", "on") == "true" and lab.config_value("limit", "1.5") == "1.5"


def test_every_preset_is_made_of_real_switches_and_settings():
    from littlebot.core.config import load_config

    cfg = load_config(mode="pi", use_dotenv=False, environ={})
    for key in lab.CONFIG_KEYS.values():
        section, name = key.split(".")
        assert hasattr(getattr(cfg, section), name), key
    for name, switches in lab.PRESETS.items():
        assert lab.parse_pairs([f"{k}={v}" for k, v in {**lab.TONIGHT, **switches}.items()]), name
    # "tonight" is what LittleBot does with nothing set
    assert cfg.assistant.interrupt == lab.TONIGHT["interrupt"] and cfg.audio.reference_to_mic is False
    assert cfg.assistant.interrupt_raised_at_their_pitch is True and cfg.assistant.voice_peak_ratio == 0


def test_pipewires_canceller_is_swapped_in_its_file_and_back(tmp_path):
    text = 'args = {\n    library.name = aec/libspa-aec-webrtc\n    aec.args = { webrtc.gain_control = false }\n}\n'
    off = lab.swap_library(text, False)
    assert off is not None and "library.name = aec/libspa-aec-null" in off and "webrtc.gain_control" in off
    assert lab.swap_library(off, True) == text and lab.swap_library("nothing of ours", False) is None
    f = tmp_path / "ec.conf"
    f.write_text(off)
    assert lab.software_ec_now(f) == "off" and lab.software_ec_now(tmp_path / "none.conf") == "not set up"
    f.write_text(text)
    assert lab.software_ec_now(f) == "on"


def test_the_made_up_voice_has_loud_syllables_and_pauses():
    x = lab.test_voice(8.0)
    lv = lab.levels(x, 48000)
    assert len(x) == 8 * 48000 and abs(float(np.sqrt(np.mean(x ** 2))) - 0.2) < 0.02 and np.abs(x).max() <= 0.98
    assert (lv < 0.01).mean() > 0.1 and lv.max() > 2.5 * np.median(lv[lv > 0.02])


def test_a_measurement_says_how_much_is_left_and_whether_it_gets_worse(tmp_path):
    rate, lead, seconds = 16000, 1.5, 6.0
    rng = np.random.default_rng(2)
    voice = lab.test_voice(seconds, rate=rate)
    pad = np.zeros(int(lead * rate), dtype=np.float32)
    raw = np.concatenate([pad, 1.5 * voice, pad[:8000]]) + 0.002 * rng.standard_normal(len(pad) + len(voice) + 8000)
    raw = np.clip(raw, -1, 1)
    ec = np.concatenate([pad, 0.02 * voice, pad[:8000]])
    third = len(voice) // 3
    ec[len(pad) + 2 * third:len(pad) + 3 * third] *= 4.0  # it lets more through towards the end
    burst = len(pad) + int(1.0 * rate)
    ec[burst:burst + 1600] = 0.5 * np.sin(2 * np.pi * 250 * np.arange(1600) / rate)  # and one loud leak
    got = lab.analyse(raw.astype(np.float32), ec.astype(np.float32), rate, lead, seconds)
    assert got["raw_avg"] > 0.25 and got["raw_clipped_pct"] > 0 and got["room_raw"] < 0.005
    assert 4 <= got["bursts"] <= 6 and got["ec_peak"] > 0.3 and got["cancelled_db"] > 10
    assert got["drift_db"] > 3  # louder at the end than at the start
    row = {"setup": "copy=on", **got}
    text = lab.report(row)
    assert "copy=on" in text and "Moments loud enough to interrupt   : 5" in text
    assert lab.analyse(raw[:100], ec[:100], rate, lead, seconds) == {}
    lab.write_wav(tmp_path / "v.wav", voice, rate)
    back, r = lab.read_wav(tmp_path / "v.wav")
    assert r == rate and len(back) == len(voice) and np.abs(back - voice).max() < 1e-3


def test_the_help_and_bad_switches(capsys):
    assert lab.main(["set", "copy=maybe"]) == 2 and "on or off" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        lab.main(["preset", "nothing-like-it"])


def test_a_channel_that_follows_the_played_voice_is_told_from_one_that_doesnt(tmp_path):
    import wave

    voice = lab.test_voice(8)
    late = np.concatenate([np.zeros(int(1.74 * 16000)), 0.3 * voice[::3], np.zeros(8000)]).astype(np.float32)
    noise = (0.01 * np.random.default_rng(1).standard_normal(len(late))).astype(np.float32)
    c, lag = lab.follows(late, voice, 16000, 48000, 1.3)
    assert c > 0.95 and 300 <= lag <= 600
    assert lab.follows(noise, voice, 16000, 48000, 1.3)[0] < 0.4
    path = tmp_path / "two.wav"
    both = np.stack([late, noise], axis=1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes((both * 32767).astype(np.int16).tobytes())
    x, rate = lab.read_channels(path)
    assert rate == 16000 and x.shape == (len(late), 2)
    assert abs(float(np.abs(x[:, 0]).max()) - float(np.abs(late).max())) < 0.01


def test_hardware_mode_does_not_restart_or_mix_in_the_legacy_experiments(monkeypatch, tmp_path, capsys):
    from littlebot.audio import respeaker

    profile = respeaker.Profile("alsa_input.usb-Lite.0", "alsa_output.usb-Speaker.0", "alsa_output.usb-Lite.0")
    path = tmp_path / "usb.conf"
    path.write_text(profile.config())
    assert lab.software_ec_now(path) == "hardware"
    monkeypatch.setattr(lab, "software_ec_now", lambda: "hardware")
    monkeypatch.setattr(lab, "run", lambda *args: pytest.fail("changed the setup"))
    assert lab.main(["preset", "chip"]) == 1
    assert lab.main(["sweep"]) == 1
    assert "ReSpeaker USB" in capsys.readouterr().out
    assert "Taken out by PipeWire" not in lab.report({"setup": "software_ec=hardware"})


def test_usb_probe_is_scoped_to_one_lite(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(lab, "USB_DEVICES", tmp_path)
    for n, product in enumerate(["ReSpeaker XVF3800", "ReSpeaker Lite", "ReSpeaker Lite"]):
        board = tmp_path / str(n)
        board.mkdir()
        for k, v in {"idVendor": "2886", "idProduct": "0019", "busnum": "2", "devnum": "3", "product": product}.items():
            (board / k).write_text(v)
        if n == 1:
            with monkeypatch.context() as m:
                calls = []
                m.setattr(lab.os, "open", lambda path, flags: 42 if path == "/dev/bus/usb/002/003" else pytest.fail())
                m.setattr(lab.os, "close", lambda fd: None)
                m.setattr(lab, "usb_read", lambda fd, cmd: calls.append((fd, cmd)) or b"\x04")
                assert lab.chip() == 0
                assert calls == [(42, 0x30), (42, 0x40)]
                assert "cannot establish USB write support" in capsys.readouterr().out
        else:
            assert lab.chip() == 1


def test_usb_probe_uses_the_xmos_one_byte_vendor_read(monkeypatch):
    import ctypes

    fcntl = pytest.importorskip("fcntl")

    def transfer(fd, control, request):
        assert fd == 123
        assert control == 0xC0005500 | (ctypes.sizeof(request) << 16)
        assert (request.bRequestType, request.bRequest) == (0xC0, 0)
        assert (request.wValue, request.wIndex, request.wLength) == (0xB0, 0xF1, 1)
        ctypes.memmove(request.data, b"\x03", 1)
        return 1

    monkeypatch.setattr(fcntl, "ioctl", transfer)
    assert lab.usb_read(123, 0x30) == b"\x03"
