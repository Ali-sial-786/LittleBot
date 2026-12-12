"""The USB Lite needs both directions on the same physical card and a distinct speaker."""
import dataclasses

import pytest

from littlebot.audio import ec_route, respeaker


SPK = "alsa_output.usb-Jieli_UACDemoV1.0_00.analog-stereo"
MIC = "alsa_input.usb-Seeed_Studio_ReSpeaker_Lite_0000000001-00.analog-stereo"
REF = MIC.replace("alsa_input.", "alsa_output.")
PROFILE = respeaker.Profile(MIC, SPK, REF)


def node(name, card):
    return {"type": "PipeWire:Interface:Node", "info": {"props": {
        "node.name": name, "device.id": card,
        "media.class": "Audio/Sink" if name.startswith("alsa_output") else "Audio/Source"}}}


GRAPH = [node(REF, 41), node(SPK.replace("output", "input"), 67), node(MIC, 41), node(SPK, 67)]


def test_only_the_lite_on_the_same_card_is_a_reference():
    assert respeaker.discover(GRAPH) == PROFILE
    assert respeaker.discover(GRAPH, direct=True) == respeaker.Profile(MIC, REF)
    for graph in [GRAPH[1:], GRAPH[:-1], [node(REF, 51), *GRAPH[1:]], GRAPH + [node("alsa_output.usb-B.0", 21)]]:
        with pytest.raises(ValueError):
            respeaker.discover(graph)
    assert respeaker.discover(GRAPH + [node("alsa_output.usb-B.0", 21)], "UACDemo") == PROFILE
    with pytest.raises(ValueError):
        respeaker.discover(GRAPH, "ReSpeaker")
    with pytest.raises(ValueError):
        respeaker.discover([node(MIC.replace("Lite", "XVF3800"), 41), *GRAPH[:2], GRAPH[-1]])


def test_both_delay_signs_and_direct_cannot_generate_a_second_reference():
    for delay in (-25, 20):
        conf = dataclasses.replace(PROFILE, delay_ms=delay).config()
        assert "libpipewire-module-echo-cancel" not in conf and "libspa-aec" not in conf
        assert "combine.latency-compensate = true" in conf
        assert conf.count("state.restore-target = false") == 3
        assert conf.index(f'"Delay (s)" = {max(delay, 0)/1000:.3f}') < conf.index('name = reference label')
        assert conf.index(f'"Delay (s)" = {max(-delay, 0)/1000:.3f}') > conf.index('name = reference label')
    direct = respeaker.discover(GRAPH, direct=True)
    assert "combine-stream" not in direct.config() and SPK not in direct.config()
    with pytest.raises(ValueError):
        dataclasses.replace(direct, delay_ms=5)
    for args in ({"delay_ms": 101}, {"channel": "both"}, {"speaker": REF}, {"speaker": SPK + '" }'}):
        with pytest.raises(ValueError):
            dataclasses.replace(PROFILE, **args)


def fake_pw(profile, drop="", extra=""):
    paths = {"littlebot_ec_playback": profile.speaker}
    if profile.reference:
        paths.update(littlebot_ec_reference=profile.reference, littlebot_ec_split="littlebot_ec_bus")
    links = {f"{MIC}:capture_{profile.channel}": f"littlebot_ec_capture:input_{profile.channel}"}
    for stream, target in paths.items():
        for ch in ("FL", "FR"):
            links[f"{stream}:output_{ch}"] = f"{target}:playback_{ch}"
    listings = {"-o": "\n".join(links), "-i": "\n".join(links.values()),
                "-l": "\n".join(f"{a}\n  |-> {b}" for a, b in links.items() if drop != a) + extra}
    return lambda args: listings[args[0]]  # a manual move would fail the test


@pytest.mark.parametrize("profile", [PROFILE, dataclasses.replace(PROFILE, channel="FR"), respeaker.Profile(MIC, REF)])
def test_usb_check_and_legacy_copy_cannot_change_hardware_route(profile, tmp_path, monkeypatch):
    conf = tmp_path / "route"
    conf.write_text(profile.config())
    monkeypatch.setattr(ec_route, "_copy_to_mic", True)
    monkeypatch.setattr(ec_route, "_full_volume", lambda _: pytest.fail("changed volume"))
    route = ec_route.ensure(fake_pw(profile), conf)
    assert route.ok and route.hardware == profile and not route.copy
    assert profile.mic in route.describe() and profile.speaker in route.describe()
    for drop in [f"{MIC}:capture_{profile.channel}", "littlebot_ec_playback:output_FL"]:
        assert not ec_route.ensure(fake_pw(profile, drop), conf).ok
    if profile.reference:
        for drop in ("littlebot_ec_reference:output_FL", "littlebot_ec_split:output_FR"):
            assert not ec_route.ensure(fake_pw(profile, drop), conf).ok
        assert not ec_route.ensure(fake_pw(profile, extra=f"\n  |-> {SPK}:playback_FL"), conf).ok
