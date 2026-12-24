"""Finding the microphone and speaker themselves (littlebot/audio/raw_devices.py), past PipeWire's echo canceller."""

from __future__ import annotations

import json
import os
from typing import Any

import pytest

from littlebot.audio import devices as dev
from littlebot.audio import raw_devices as raw


def node(name: str, cls: str, card: int | None, text: str = "") -> dict[str, Any]:
    props = {"node.name": name, "media.class": cls, "node.description": text or name}
    if card is not None:
        props["device.id"] = card
    return {"id": 1, "type": "PipeWire:Interface:Node", "info": {"props": props}}


RESPEAKER_MIC = node("alsa_input.usb-Seeed_Studio_ReSpeaker_Lite_0001-00.analog-stereo", "Audio/Source", 41, "ReSpeaker Lite Analog Stereo")
RESPEAKER_OUT = node("alsa_output.usb-Seeed_Studio_ReSpeaker_Lite_0001-00.analog-stereo", "Audio/Sink", 41, "ReSpeaker Lite Analog Stereo")
UAC_OUT = node("alsa_output.usb-Jieli_Technology_UACDemoV1.0_1120-01.analog-stereo", "Audio/Sink", 42, "UACDemoV1.0 Analog Stereo")
UAC_MIC = node("alsa_input.usb-Jieli_Technology_UACDemoV1.0_1120-01.mono-fallback", "Audio/Source", 42, "UACDemoV1.0 Mono")
HDMI = node("alsa_output.platform-107c701400.hdmi.hdmi-stereo", "Audio/Sink", 43, "Built-in Audio Digital Stereo (HDMI)")
EC = [node("littlebot_ec_mic", "Audio/Source", None), node("littlebot_ec_speaker", "Audio/Sink", None)]
ROBOT = [HDMI, *EC, UAC_MIC, UAC_OUT, RESPEAKER_OUT, RESPEAKER_MIC, {"type": "PipeWire:Interface:Client"}, "odd"]


def chosen(nodes: list[Any], mic: Any = None, speaker: Any = None) -> tuple[str | None, str | None]:
    m, s = raw.choose_nodes(raw.pipewire_nodes(json.dumps(nodes)), mic, speaker)
    return m and m["label"], s and s["label"]


def test_the_robots_two_usb_devices_are_found_past_the_echo_canceller():
    # names from the settings, as PortAudio, PipeWire or a person writes them
    assert chosen(ROBOT, "ReSpeaker Lite", "UACDemoV1.0: USB Audio (hw:2,0)") == ("ReSpeaker Lite Analog Stereo", "UACDemoV1.0 Analog Stereo")
    assert chosen(ROBOT, "respeaker", "uacdemo") == ("ReSpeaker Lite Analog Stereo", "UACDemoV1.0 Analog Stereo")
    # the echo canceller's own names mean "find them"
    for spec in (None, "", "auto", "littlebot_ec_mic", 3):
        assert chosen(ROBOT, spec, "UACDemo")[0] == "ReSpeaker Lite Analog Stereo"  # not the speaker's own microphone
    assert chosen(ROBOT, "ReSpeaker", "littlebot_ec_speaker")[1] == "UACDemoV1.0 Analog Stereo"  # nor its headphones


def test_one_sound_card_for_both_is_fine_too():
    assert chosen([HDMI, RESPEAKER_MIC, RESPEAKER_OUT]) == ("ReSpeaker Lite Analog Stereo", "ReSpeaker Lite Analog Stereo")


def test_nothing_usb_or_no_dump_finds_nothing():
    assert chosen([HDMI, *EC]) == (None, None)
    assert chosen(ROBOT, "system", "system") == (None, None)  # the desktop's own choice
    for text in ("", "not json", "{}", "[1, 2]"):
        assert raw.pipewire_nodes(text) == []


def test_the_alsa_file_leads_straight_to_them():
    text = raw.alsa_text("alsa_input.usb-X", None)
    assert text.startswith("</usr/share/alsa/alsa.conf>\n")
    assert 'pcm.littlebot_raw_mic {\n    type pipewire\n    capture_node "alsa_input.usb-X"\n}' in text
    assert "pcm.littlebot_raw_speaker {\n    type pipewire\n}" in text


@pytest.fixture
def sound(monkeypatch, tmp_path):
    """PipeWire is there, and PortAudio lists what its ALSA configuration says."""
    state: dict[str, Any] = {"dump": json.dumps(ROBOT), "refreshed": 0}
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("ALSA_CONFIG_PATH", raising=False)
    monkeypatch.setattr(raw, "_plugin_present", lambda: True)
    monkeypatch.setattr(raw, "_dump", lambda: state["dump"])
    monkeypatch.setattr(dev, "_ec_mode", "auto")

    def refresh() -> None:
        state["refreshed"] += 1

    def devices() -> list[dict[str, Any]]:
        both = {"hostapi": "ALSA", "default_samplerate": 48000.0, "default_input": False, "default_output": False}
        out = [{**both, "index": 0, "name": "UACDemoV1.0: USB Audio (hw:2,0)", "max_input_channels": 1, "max_output_channels": 2},
               {**both, "index": 1, "name": "ReSpeaker Lite: USB Audio (hw:3,0)", "max_input_channels": 2, "max_output_channels": 2}]
        if state.get("listed", True) and os.environ.get("ALSA_CONFIG_PATH"):
            for i, name in enumerate((raw.RAW_MIC, raw.RAW_SPEAKER), 2):
                out.append({**both, "index": i, "name": name, "max_input_channels": 64, "max_output_channels": 64})
        return out

    monkeypatch.setattr(dev, "refresh_portaudio", refresh)
    monkeypatch.setattr(dev, "query_devices", devices)
    return state


def test_with_pipewire_they_are_opened_by_name_and_looked_for_only_when_something_changed(sound, tmp_path):
    finder = raw.RawDevices()
    mic, speaker = finder.find("ReSpeaker Lite", "UACDemo")
    assert (mic["name"], speaker["name"]) == (raw.RAW_MIC, raw.RAW_SPEAKER)
    assert (mic["label"], speaker["label"]) == ("ReSpeaker Lite Analog Stereo", "UACDemoV1.0 Analog Stereo")
    path = tmp_path / f"littlebot-alsa-{os.getpid()}.conf"
    assert os.environ["ALSA_CONFIG_PATH"] == str(path) and path.stat().st_mode & 0o777 == 0o600
    assert "ReSpeaker_Lite" in path.read_text() and sound["refreshed"] == 1
    finder.find("ReSpeaker Lite", "UACDemo")
    assert sound["refreshed"] == 1  # the same devices: no second look
    finder.forget()  # opening them failed
    finder.find("ReSpeaker Lite", "UACDemo")
    assert sound["refreshed"] == 2
    sound["dump"] = json.dumps([HDMI, RESPEAKER_MIC, RESPEAKER_OUT])  # the speaker was unplugged
    assert finder.find(None, None)[1]["label"] == "ReSpeaker Lite Analog Stereo" and sound["refreshed"] == 3
    finder.close()
    assert not path.exists()


def numbered(*nodes: dict[str, Any]) -> list[dict[str, Any]]:
    return [{**n, "id": i} for i, n in enumerate(nodes, 100)]


def links(*pairs: tuple[int, int]) -> list[dict[str, Any]]:
    return [{"id": 300 + i, "type": "PipeWire:Interface:Link", "info": {"output-node-id": a, "input-node-id": b}}
            for i, (a, b) in enumerate(pairs)]


@pytest.mark.parametrize(("mic_from", "speaker_from", "astray"), [
    (100, 101, False),  # the USB microphone, and what the USB speaker plays
    (102, 101, True),  # moved to the echo-cancelled microphone while the USB one was unplugged
    (100, 103, True),  # moved to the screen's speaker
], ids=["right", "microphone", "speaker"])
def test_it_notices_when_pipewire_has_moved_it_to_other_devices(sound, mic_from, speaker_from, astray):
    devices = numbered(RESPEAKER_MIC, UAC_OUT, EC[0], HDMI)
    ours = [{"id": 200, "type": "PipeWire:Interface:Client", "info": {"props": {"pipewire.sec.pid": os.getpid()}}},
            {"id": 201, "type": "PipeWire:Interface:Client", "info": {"props": {"application.process.id": 1}}}]
    streams = [{"id": i, "type": "PipeWire:Interface:Node", "info": {"props": {
        "node.name": "alsa_capture.python", "media.class": "Stream/Input/Audio", "client.id": client}}}
        for i, client in ((210, 200), (211, 200), (212, 201))]
    everything = [*devices, *ours, *streams, *links((mic_from, 210), (speaker_from, 211), (102, 212))]
    sound["dump"] = json.dumps(everything)
    finder = raw.RawDevices()
    assert not finder.astray("ReSpeaker", "UACDemo")  # nothing was opened yet
    finder.find("ReSpeaker", "UACDemo")
    assert finder.astray("ReSpeaker", "UACDemo") is astray
    assert raw.recorded_by(sound["dump"], 1) == {"102"}  # (another program's)
    sound["dump"] = json.dumps(everything[1:])
    assert not finder.astray("ReSpeaker", "UACDemo")  # it isn't back yet: nothing better to be had
    sound["dump"] = json.dumps([*devices, *ours, *streams])
    assert not finder.astray("ReSpeaker", "UACDemo")  # not connected to anything right now: no reason to move
    sound["dump"] = None
    assert not finder.astray("ReSpeaker", "UACDemo")
    finder.close()


def test_without_pipewire_portaudios_own_list_is_used(sound, monkeypatch):
    monkeypatch.setattr(raw, "_plugin_present", lambda: False)
    mic, speaker = raw.RawDevices().find("ReSpeaker Lite", "UACDemo")
    assert (mic["index"], speaker["index"]) == (1, 0) and "ALSA_CONFIG_PATH" not in os.environ


def test_names_portaudio_does_not_list_fall_back_to_its_list(sound):
    sound["listed"] = False
    mic, speaker = raw.RawDevices().find("ReSpeaker Lite", "UACDemo")
    assert (mic["index"], speaker["index"]) == (1, 0)
