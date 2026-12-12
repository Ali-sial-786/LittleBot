"""Synthetic acoustic paths. The acceptance tests use the same signals and analysis as the robot."""
from __future__ import annotations

import contextlib
import dataclasses

import numpy as np
import pytest

from scripts import respeaker_usb as usb


@pytest.fixture
def sample():
    voice = usb.test_voice(6, rate=usb.RATE, level=0.12)
    played, windows = usb.signals(voice, (-10, 0, 20))
    mic = played * 0.45
    # Channel 1 leaks the digital reference. Channel 0 rejects echo only at +20 ms.
    mic[windows[20], 0] *= 0.06
    mic += np.random.default_rng(7).normal(0, 0.0007, mic.shape)
    return played, windows, mic


def test_timing_and_repeatability(sample):
    played, windows, mic = sample
    shift = usb.RATE // 50
    p, n = played[windows[20]], played[windows[-10]]
    assert np.array_equal(p[shift:, 0], p[:-shift, 1])
    assert np.array_equal(n[:-shift // 2, 0], n[shift // 2:, 1])
    for col in range(2):
        usb.check_monitor(np.pad(played[:, col], (8532, 1200)), played[:, col], windows, "monitor")
    rows = usb.analyse(np.pad(mic, ((8054, 0), (0, 0))), played, windows, 0.1)
    assert [(r.channel, r.delay) for r in rows if r.passed] == [("FL", 20)]
    assert 22 < rows[-1].reduction < 26


@pytest.mark.parametrize("failure", ["missing", "changed", "crossfeed", "short"])
def test_unreliable_playback_cannot_pass(failure, sample):
    played, windows, _ = sample
    monitor = played[:, 0].copy()
    if failure == "missing":
        monitor[:] = 0
    if failure == "changed":
        monitor[windows[20]] *= 0.55
    if failure == "crossfeed":
        monitor += played[:, 1] * 0.05
    if failure == "short":
        monitor = monitor[:-usb.RATE]
    with pytest.raises(ValueError):
        usb.check_monitor(monitor, played[:, 0], windows, "speaker")


@pytest.mark.parametrize("failure", ["dead", "unstable", "loud", "clipped", "muted", "unhelpful"])
def test_failed_measurement_does_not_recommend_a_setting(failure, sample):
    played, windows, mic = sample
    if failure == "dead":
        mic[:, 0] = 0
    if failure == "unstable":
        mic[windows["repeat"], 0] *= 0.5
    if failure == "loud":
        mic[windows[20].start:windows[20].start + 640, 0] = 0.2
    if failure == "clipped":
        mic[windows["speaker"].start, 0] = 1
    if failure == "muted":
        mic[windows[20], 0] = 0
    if failure == "unhelpful":
        mic[:, 0] = 0.5 * played[:, 0]
    assert not any(r.passed for r in usb.analyse(mic, played, windows, 0.1))


def test_install_requires_independent_confirmation_on_same_channel(monkeypatch):
    profile = usb.respeaker.Profile("alsa_input.usb-Lite.0", "alsa_output.usb-Speaker.0", "alsa_output.usb-Lite.0")
    monkeypatch.setattr(usb, "output", lambda *a: "[]")
    monkeypatch.setattr(usb.respeaker, "discover", lambda *a: profile)
    monkeypatch.setattr(usb, "process", lambda *a: contextlib.nullcontext(type("Bus", (), {"poll": lambda _: None})()))
    monkeypatch.setattr(usb, "check_bus", lambda *a: None)
    installed = []
    monkeypatch.setattr(usb.subprocess, "call", lambda args: installed.append(args) or 0)
    best = usb.Result("FR", -10, 15, 0.01, 0)
    for second in ([], [dataclasses.replace(best, channel="FL")], [dataclasses.replace(best, bursts=2)], [best]):
        calls = iter([[best], second])
        monkeypatch.setattr(usb, "trial", lambda *a, **k: next(calls))
        assert usb.main(["--apply"]) == (0 if second == [best] else 2)
    assert len(installed) == 1
    assert installed[0][-4:] == ["--mic-channel", "FR", "--delay-ms", "-10"]
    assert "--respeaker-usb" in installed[0]
    monkeypatch.setattr(usb, "trial", lambda *a, **k: [best])
    assert usb.main([]) == 0 and len(installed) == 1


@pytest.mark.parametrize("case", ["ok", "muted", "lost_speech", "loud_echo", "clipping"])
def test_duplex_check_requires_audible_talk_in_both_windows(monkeypatch, case):
    profile = usb.respeaker.Profile("alsa_input.usb-Lite.0", "alsa_output.usb-Speaker.0", "alsa_output.usb-Lite.0")
    route = usb.ec_route.Route([profile.speaker], profile.speaker, profile.mic, hardware=profile)
    monkeypatch.setattr(usb.ec_route, "check", lambda: route)

    def record(p, played, live):
        assert p == profile and live
        speech = np.zeros_like(played)
        for start in (10, 16):
            if case == "muted" or (case == "lost_speech" and start == 16):
                continue
            speech[start * usb.RATE:(start + 5) * usb.RATE] = 0.06
        if case == "clipping":
            speech[12 * usb.RATE] = 0.998
        return speech + played * (0.8 if case == "loud_echo" else 0.01), played, played

    monkeypatch.setattr(usb, "record", record)
    assert usb.main(["--verify"]) == (0 if case == "ok" else 2)
