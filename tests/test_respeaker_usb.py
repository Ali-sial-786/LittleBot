"""Synthetic acoustic paths. The acceptance tests use the same signals and analysis as the robot."""
from __future__ import annotations

import contextlib
import dataclasses

import numpy as np
import pytest

from scripts import respeaker_usb as usb


@pytest.fixture
def sample():
    voice = np.concatenate([usb.test_voice(2, rate=usb.RATE, level=0.12, seed=i) for i in (7, 8, 9)])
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


@pytest.mark.parametrize("seconds,delays", [(2, (0,)), (6, usb.DELAYS), (10, (20,))])
def test_paired_warmup_and_short_reference_gaps(seconds, delays, monkeypatch):
    def unavailable(*args):
        raise usb.TTSError("unavailable in test")

    monkeypatch.setattr(usb.EspeakTTS, "synthesize", unavailable)
    voice = usb.speech(seconds, confirm=seconds == 10)
    played, windows = usb.signals(voice, delays)
    assert list(windows) == ["warmup", "speaker", *delays, "repeat", "reference"]
    assert all(usb.rms(x) > 0.1 for x in played[windows["warmup"]].T)
    audible = np.flatnonzero(np.abs(played[:, 1]) > 0.01)
    assert np.max(np.diff(audible)) < 3 * usb.RATE
    for name in ("speaker", "repeat", "reference"):
        active = int(name == "reference")
        assert np.array_equal(played[windows[name], active], voice[-usb.PHRASE:])
        assert not played[windows[name], 1 - active].any()
    for col in range(2):
        usb.check_monitor(played[:, col], played[:, col], windows, "monitor")


def test_processed_mono_and_failed_controls_still_explain_delays(sample, capsys):
    played, windows, _ = sample
    # Reproduce the robot's levels including much louder audio during the Lite-only block.
    x = played[:, 0].copy() * 0.05
    x[:usb.RATE // 2] = 0.0111
    for name, level in (("speaker", 0.0126), ("repeat", 0.0098), ("reference", 0.1083)):
        x[windows[name]] = played[windows["speaker"], 0] * (level / 0.12)
    assert not usb.analyse(np.column_stack((x, x)), played, windows, 0.1)
    text = capsys.readouterr().out
    assert "identical sample for sample" in text
    assert "too weak" in text and "follows the Lite-only phrase" in text
    assert text.count("ms  paired") == 3 and "reduction" not in text


def test_reference_noise_is_distinguished_from_a_returned_phrase(sample, capsys):
    played, windows, mic = sample
    x = mic[:, 0]
    x[windows["reference"]] = np.random.default_rng(5).normal(0, 0.1, usb.PHRASE)
    assert not usb.analyse(np.column_stack((x, x)), played, windows, 0.1)
    assert "without matching" in capsys.readouterr().out


def test_loud_residual_cannot_hide_behind_a_clean_last_phrase(sample):
    played, windows, mic = sample
    middle = slice(windows[20].start + usb.PHRASE, windows[20].stop - usb.PHRASE)
    mic[middle, 0] = 0.04
    assert not any(r.passed for r in usb.analyse(mic, played, windows, 0.1))


def test_microphone_and_monitor_links_must_be_physical():
    targets = ["mic", "speaker", "ref"]
    links = {f"{name}:{'monitor' if i else 'capture'}_{side}": [f"{usb.PREFIX}_rec{i}:input_{side}"]
             for i, name in enumerate(targets) for side in ("FL", "FR")}
    usb.check_inputs(targets, links)
    links["ref:monitor_FL"].append(f"{usb.PREFIX}_rec0:input_FL")
    with pytest.raises(ValueError, match="Expected recording from mic"):
        usb.check_inputs(targets, links)


def test_distinguish_player_gain_from_monitor_gain(capsys):
    profile = usb.respeaker.Profile("alsa_input.usb-Lite.0", "alsa_output.usb-Speaker.0", "alsa_output.usb-Lite.0")

    def node(name, params):
        return {"type": "PipeWire:Interface:Node", "info": {
            "props": {"node.name": name}, "params": {"Props": [params]}}}

    usb.report_gains(profile, [node(usb.PREFIX + "_player", {"channelVolumes": [0.008, 0.008]}),
                               node(profile.reference, {"monitorVolumes": [0.2, 0.2]}),
                               node("other_player", {"volume": 0.1})])
    text = capsys.readouterr().out
    assert "test player channelVolumes 0.008/0.008" in text
    assert "Lite output monitorVolumes 0.2/0.2" in text
    assert "other_player" not in text


def test_steady_quiet_speaker_and_different_reference_gain(sample, capsys):
    played, windows, mic = sample
    # A clean low monitor volume tripped the original fixed 0.001 RMS cutoff.
    spk = np.round(played[:, 0] * 0.004 * 32768) / 32768
    assert usb.MONITOR_FLOOR < usb.rms(spk[windows["speaker"]]) < 0.001
    monitors = [np.pad(spk, (8855, 1000)), np.pad(played[:, 1] * 0.6, (8130, 1000))]
    valid = usb.check_outputs(monitors, played, windows)
    assert valid == windows
    assert [r.delay for r in usb.analyse(mic, played, valid, 0.1) if r.passed] == [20]
    text = capsys.readouterr().out
    assert "USB speaker monitor baseline 0.000480 RMS" in text
    assert "Lite reference" in text


def test_monitor_drift_within_guard_does_not_change_delay_or_allow_dropouts(sample):
    played, windows, _ = sample
    start = windows["speaker"].start
    drift = 60 * usb.RATE // 1000
    monitor = np.concatenate((played[:start, 0], np.zeros(drift), played[start:, 0]))
    usb.check_monitor(monitor, played[:, 0], windows, "speaker")
    monitor[windows[20].start + drift:windows[20].stop + drift] = 0
    with pytest.raises(ValueError, match="at \\+20 ms"):
        usb.check_monitor(monitor, played[:, 0], windows, "speaker")


@pytest.mark.parametrize("failure", ["missing", "changed", "crossfeed", "short", "different", "too_quiet"])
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
    if failure == "different":
        monitor[windows[20]] = monitor[windows[20]][::-1]
    if failure == "too_quiet":
        monitor *= 0.0001
    with pytest.raises(ValueError):
        usb.check_monitor(monitor, played[:, 0], windows, "speaker")


@pytest.mark.parametrize("faulty", [0, 20])
@pytest.mark.parametrize("output", [0, 1])
def test_skip_only_the_damaged_delay(sample, capsys, faulty, output):
    played, windows, mic = sample
    monitors = played.copy()
    monitors[windows[faulty], output] = 0
    valid = usb.check_outputs(list(monitors.T), played, windows)
    assert set(valid) == set(windows) - {faulty}
    assert [r.delay for r in usb.analyse(mic, played, valid, 0.1) if r.passed] == ([] if faulty == 20 else [20])
    log = capsys.readouterr().out
    assert f"at {faulty:+d} ms measured 0.000000" in log


@pytest.mark.parametrize("key,output", [("speaker", 0), ("reference", 1), ("repeat", 0)])
def test_never_skip_a_failed_control(sample, key, output):
    played, windows, _ = sample
    monitors = played.copy()
    monitors[windows[key], output] = 0
    with pytest.raises(ValueError, match=key):
        usb.check_outputs(list(monitors.T), played, windows)


def test_quiet_monitor_crossfeed_still_fails_and_reports_both_outputs(sample, capsys):
    played, windows, _ = sample
    spk = (played[:, 0] + 0.1 * played[:, 1]) * 0.005
    with pytest.raises(ValueError, match="USB speaker during reference control"):
        usb.check_outputs([spk, played[:, 1]], played, windows)
    assert "Lite reference" in capsys.readouterr().out


def test_confirmation_cannot_use_a_dropped_signal(sample):
    played, windows, _ = sample
    spk = played[:, 0].copy()
    for delay in (-10, 0, 20):
        spk[windows[delay]] = 0
    with pytest.raises(ValueError, match="No timing|does not follow playback"):
        usb.check_outputs([spk, played[:, 1]], played, windows)


@pytest.mark.parametrize("device,props", [
    ("mic", {"mute": True}), ("speaker", {"channelVolumes": [0.0, 0.0]}),
    ("speaker", {"monitorMute": True}), ("reference", {"monitorVolumes": [0, 0]}),
])
def test_muted_nodes_fail_before_playback(device, props):
    profile = usb.respeaker.Profile("alsa_input.usb-Lite.0", "alsa_output.usb-Speaker.0", "alsa_output.usb-Lite.0")
    info = {"props": {"node.name": getattr(profile, device)}, "params": {"Props": [props]}}
    graph = [{"type": "PipeWire:Interface:Node", "info": info}]
    with pytest.raises(ValueError, match="muted"):
        usb.check_mutes(graph, profile)
    info["params"]["Props"] = [{"channelVolumes": [0, 0.5], "monitorVolumes": [0.004, 0.004]}]
    usb.check_mutes(graph, profile)


@pytest.mark.parametrize("case", ["ok", "dead_mic", "bad_reference"])
def test_short_probe_never_installs(case, monkeypatch, capsys):
    profile = usb.respeaker.Profile("alsa_input.usb-Lite.0", "alsa_output.usb-Speaker.0", "alsa_output.usb-Lite.0")
    monkeypatch.setattr(usb, "output", lambda *a: "[]")
    monkeypatch.setattr(usb.respeaker, "discover", lambda *a: profile)
    monkeypatch.setattr(usb, "calibration_bus", lambda p: contextlib.nullcontext())
    monkeypatch.setattr(usb.subprocess, "call", lambda *a: pytest.fail("unexpected install"))

    def record(p, played):
        assert p == profile and len(played) == 11 * usb.RATE
        mic = played * (0 if case == "dead_mic" else 0.4)
        return mic, played[:, 0], played[:, 1] * (0 if case == "bad_reference" else 1)

    monkeypatch.setattr(usb, "record", record)
    assert usb.main(["--probe"]) == (0 if case == "ok" else 1)
    log = capsys.readouterr().out
    assert "USB microphone recording RMS" in log and "Lite reference" in log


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
    for second in ([], [dataclasses.replace(best, channel="FL")], [dataclasses.replace(best, delay=0)],
                   [dataclasses.replace(best, bursts=2)], [best]):
        calls = iter([[best], second])
        monkeypatch.setattr(usb, "trial", lambda *a, **k: next(calls))
        assert usb.main(["--apply"]) == (0 if second == [best] else 2)
    assert len(installed) == 1
    assert installed[0][-4:] == ["--mic-channel", "FR", "--delay-ms", "-10"]
    assert "--respeaker-usb" in installed[0]
    monkeypatch.setattr(usb, "trial", lambda *a, **k: [best])
    assert usb.main([]) == 0 and len(installed) == 1


def test_verify_requires_successful_apply(monkeypatch, capsys):
    monkeypatch.setattr(usb.ec_route, "check", lambda: None)
    assert usb.main(["--verify"]) == 1
    assert "only after --apply succeeds" in capsys.readouterr().out


@pytest.mark.parametrize("case", ["ok", "muted", "lost_speech", "loud_echo", "clipping", "quiet", "no_reference",
                                  "dropped_playback", "other_audio"])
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
        mic = speech + played * (0.8 if case == "loud_echo" else 0.01)
        if case == "no_reference":
            return mic, played
        spk = played * (0.004 if case == "quiet" else 1)
        if case == "dropped_playback":
            spk[15 * usb.RATE:] = 0
        if case == "other_audio":
            spk[10 * usb.RATE:12 * usb.RATE] = 0.1
        return mic, spk, played

    monkeypatch.setattr(usb, "record", record)
    if case in ("no_reference", "dropped_playback", "other_audio"):
        assert usb.main(["--verify"]) == 1
    else:
        assert usb.main(["--verify"]) == (0 if case in ("ok", "quiet") else 2)
