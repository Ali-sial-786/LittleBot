"""The conversation's sound in a process of its own (littlebot/audio/duplex_process.py): a real second process with
a pretend microphone and speaker (pretend_sound_process.py), and the messages between the two."""

from __future__ import annotations

import logging
import os
import signal
import socket
import sys
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from littlebot.audio import duplex_process
from littlebot.audio.duplex import FRAME, RATE, DuplexSettings, Piece
from littlebot.audio.duplex_process import DuplexProcess, Host, Report, pack_report, unpack_report
from littlebot.audio.ears.loudness import Loudness
from littlebot.audio.ears.talk_over import TalkOverSettings
from littlebot.audio.errors import AudioDeviceError

needs_unix = pytest.mark.skipif(not hasattr(socket, "SOCK_SEQPACKET") or sys.platform == "darwin",
                                reason="Unix sockets with packets")


def wait_for(done: Any, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.01)


@pytest.fixture
def process():
    pieces: list[Piece] = []
    events: list[str] = []
    child = Path(__file__).with_name("pretend_sound_process.py")
    p = DuplexProcess(on_piece=pieces.append, on_event=lambda what, info: events.append(what),
                      command=[sys.executable, str(child)])
    p.pieces, p.events = pieces, events  # type: ignore[attr-defined]
    yield p
    p.quit()


def test_a_piece_survives_the_trip():
    rng = np.random.default_rng(1)
    piece = Piece(send=rng.integers(-32768, 32767, FRAME, dtype=np.int16),
                  room=rng.integers(-32768, 32767, 320, dtype=np.int16), at=123.456, sent=True, voice_on=False,
                  talking=True, level=0.25, turned=0.375)
    r = unpack_report(pack_report(Report(piece, 123.4, 123.5, level=0.125, voice_at=122.0, waiting=0.0625, playing=True,
                                         taken=48000, drops=300, mouths=[(123.6, 0.5, "ah"), (123.7, 1.0, "closed")])))
    assert np.array_equal(r.piece.send, piece.send) and np.array_equal(r.piece.room, piece.room)
    p = r.piece
    assert (p.at, p.sent, p.voice_on, p.talking, p.level, p.turned) == (123.456, True, False, True, 0.25, 0.375)
    assert (r.mic_at, r.speaker_at, r.level, r.voice_at, r.waiting) == (123.4, 123.5, 0.125, 122.0, 0.0625)
    assert (r.playing, r.taken, r.drops) == (True, 48000, 300 % 256)
    assert r.mouths == [(123.6, 0.5, "ah"), (123.7, 1.0, "closed")]
    assert r.piece.words is None
    piece.sent, piece.words = False, np.array([0.5, 0.25, 0.0, 1.0], dtype=np.float32)
    r = unpack_report(b"P" + pack_report(Report(piece, 0.0, 0.0, mouths=[(1.0, 0.5, "ah")])), 1)
    assert not r.piece.send.any() and len(r.piece.send) == FRAME  # silence isn't copied
    assert np.array_equal(r.piece.words, piece.words) and np.array_equal(r.piece.room, piece.room)
    assert r.voice_at == float("-inf") and not r.playing


@pytest.mark.parametrize("n", [160, 320, 19200])
def test_a_piece_may_be_shorter_or_much_longer(n):
    """At the ears' rate, and what somebody said before LittleBot's voice stopped, all at once."""
    send = np.arange(n, dtype=np.int16)
    piece = Piece(send=send, room=np.zeros(320, dtype=np.int16), at=1.0, sent=True, voice_on=True, talking=True,
                  level=0.0)
    packed = pack_report(Report(piece, 0.0, 0.0))
    assert np.array_equal(unpack_report(packed).piece.send, send) and len(packed) < duplex_process._MAX


@needs_unix
def test_the_voice_is_played_and_heard_there_and_kept_out_of_the_microphone(process, caplog):
    process.volume = 0.8
    process.open(None, None)
    assert process.is_open and process.running and process.info["mic"] == "pretend microphone"
    assert (process.mic_rate, process.out_rate) == (16000, 48000)
    rng = np.random.default_rng(3)
    started = time.monotonic()
    n = 0
    while time.monotonic() - started < 2.0:
        process.play((0.1 * rng.standard_normal(FRAME)).astype(np.float32))
        n += 1
        time.sleep(max(0.0, started + n * 0.02 - time.monotonic()))
    wait_for(lambda: len(process.pieces) > 90)
    assert process.mic_at is not None and time.monotonic() - process.mic_at < 1.0
    heard = [p for p in process.pieces if p.voice_on]
    assert len(heard) > 60 and max(p.level for p in heard) > 0.01  # the microphone hears the speaker ...
    assert not any(p.sent for p in heard[10:])  # ... and none of it is handed over
    assert process.mouths and process.level >= 0.0
    process.close()
    assert not process.is_open and process.counts()["delay"] >= 0
    # open again: the same process, quicker, and it still knows the devices
    pid = process._process.pid
    process.open(None, None)
    assert process._process.pid == pid and process.delay is not None
    before = len(process.pieces)
    wait_for(lambda: len(process.pieces) > before + 5)


@needs_unix
def test_devices_that_cannot_be_opened_are_an_error_and_the_process_lives_on(process):
    with pytest.raises(AudioDeviceError, match="no microphone found"):
        process.open("missing", None)
    assert process.running and not process.is_open
    process.open(None, None)
    assert process.is_open


@needs_unix
def test_a_process_that_dies_is_told_and_replaced(process, caplog):
    process.open(None, None)
    pid = process._process.pid
    with caplog.at_level(logging.WARNING):
        os.kill(pid, signal.SIGKILL)
        wait_for(lambda: "gone" in process.events)
    assert not process.is_open and "ended by itself" in caplog.text
    process.play(np.zeros(FRAME, dtype=np.float32))  # nothing breaks meanwhile
    process.open(None, None)
    assert process.is_open and process._process.pid != pid
    before = len(process.pieces)
    wait_for(lambda: len(process.pieces) > before + 5)


@needs_unix
def test_the_process_ends_with_littlebot(process):
    process.open(None, None)
    child = process._process
    process._sock.shutdown(socket.SHUT_RDWR)  # as when LittleBot itself is gone
    assert child.wait(timeout=10) == 0


@needs_unix
def test_the_voice_about_to_run_out_is_known(process):
    process.open(None, None)
    assert not process.low  # not talking
    tone = (0.1 * np.sin(np.arange(FRAME) / RATE * 2 * np.pi * 200)).astype(np.float32)
    for _ in range(12):
        process.play(tone)
    assert process.queued_s == pytest.approx(0.24, abs=0.03)  # at once, though the process hasn't said a word yet
    wait_for(lambda: process._reported.playing)
    assert not process.low
    wait_for(lambda: process.low, 2.0)
    wait_for(lambda: process.queued_s == 0.0 and not process.low, 2.0)


@needs_unix
def test_a_long_stretch_of_the_voice_arrives_whole_however_much_the_socket_takes(process):
    """Ten seconds at once (a phrase it says often comes ready-made): much more than fits on its way."""
    process.settings = DuplexSettings(TalkOverSettings(), paced=True)
    process.open(None, None)
    process.play(np.full(10 * RATE, 0.01, dtype=np.float32))
    assert process.queued_s == pytest.approx(10.0, abs=0.1)
    wait_for(lambda: process._reported.taken == 10 * RATE)
    assert not process._outgoing and process.lost == 0 and 9.0 < process._reported.waiting < 10.0
    begun = time.monotonic()
    process.drop()
    assert process.queued_s == 0.0
    process.play(np.full(RATE // 2, 0.01, dtype=np.float32))
    assert process.queued_s == pytest.approx(0.5, abs=0.01)
    wait_for(lambda: process._reported.drops == 1 and process._reported.taken == RATE // 2)
    assert process._reported.waiting <= 0.5  # nothing is left of what was dropped
    wait_for(lambda: process.queued_s == 0.0, 3.0)
    assert 0.4 < time.monotonic() - begun < 1.5


@needs_unix
def test_be_quiet_overtakes_a_voice_still_on_its_way_and_never_gets_lost(process, monkeypatch):
    process.open(None, None)
    taken: list[bytes] = []
    full = [True]
    really = process._post
    monkeypatch.setattr(process, "_post", lambda m: not full[0] and (taken.append(m) or really(m)))  # it takes nothing
    tone = np.full(FRAME, 0.01, dtype=np.float32)
    process.play(tone)
    process.chime(tone)
    process.carry_on()
    process.drop()
    process.play(tone)
    process.unmute()
    assert process.queued_s == pytest.approx(0.02) and not taken
    full[0] = False  # the next piece of the microphone tries again
    wait_for(lambda: not process._outgoing)
    said = [m[:1] if m[:1] != b"J" else m.split(b'"')[3] for m in taken]
    assert said == [b"C", b"carry_on", b"drop", b"V", b"unmute"]  # the voice that was dropped isn't sent any more
    process.close()
    process.play(tone)
    assert not process._outgoing and process.queued_s == 0.0  # nobody to say it to


@needs_unix
def test_muted_it_is_silent_until_it_may_talk_again(process):
    process.open(None, None)
    tone = (0.1 * np.sin(np.arange(FRAME) / RATE * 2 * np.pi * 200)).astype(np.float32)
    process.mute()
    process.play(np.tile(tone, 10))
    wait_for(lambda: process._reported.taken == 10 * FRAME)  # it arrived, and nothing came of it
    assert process._reported.waiting == 0.0 and process.voice_heard_at == float("-inf")
    process.unmute()
    process.play(np.tile(tone, 10))
    wait_for(lambda: process.voice_heard_at > 0.0)


@needs_unix
def test_other_sounds_are_played_but_they_arent_the_voice(process):
    process.open(None, None)
    process.chime((0.2 * np.sin(np.arange(RATE // 2) / RATE * 2 * np.pi * 500)).astype(np.float32))
    wait_for(lambda: any(p.level > 0.01 for p in process.pieces))  # the microphone hears it
    wait_for(lambda: len(process.pieces) > 40)
    assert process.voice_heard_at == float("-inf") and not any(p.voice_on for p in process.pieces)
    assert all(p.sent for p in process.pieces[2:])  # whoever says something meanwhile is heard


@needs_unix
def test_the_far_end_can_have_the_microphone_as_the_ears_do(process):
    process.settings = DuplexSettings(TalkOverSettings(), send_rate=16000, burst=True)
    process.open(None, None)
    wait_for(lambda: len(process.pieces) > 5)
    assert all(len(p.send) == 320 for p in process.pieces)


@needs_unix
def test_what_is_changed_while_the_devices_are_opened_is_not_forgotten(process, monkeypatch):
    begin = process._begin

    def slowly(*a: Any, **kw: Any) -> None:
        begin(*a, **kw)
        process._volume = 0.25  # (the owner's thread, a moment before is_open says so)

    said: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(process, "_begin", slowly)
    monkeypatch.setattr(process, "_say", lambda do, **args: said.append((do, args)))
    process.open(None, None)
    assert said == [("set", {"volume": 0.25, "mic_gain": 1.0})]


@needs_unix
def test_a_process_that_hangs_while_it_opens_the_devices_is_replaced(process, monkeypatch, caplog):
    process.start()
    pid = process._process.pid
    monkeypatch.setattr(duplex_process, "OPEN_TIMEOUT_S", 0.5)
    with caplog.at_level(logging.WARNING), pytest.raises(AudioDeviceError, match="didn't answer"):
        process.open("stuck", None)
    assert "is stuck" in caplog.text and not process.running and process.events == []  # (it knows: an error was raised)
    monkeypatch.undo()
    process.open(None, None)
    assert process.is_open and process._process.pid != pid


# ------------------------------------------------------------------ between conversations
class Listener:
    def __init__(self) -> None:
        self.pieces: list[Piece] = []
        self.events: list[str] = []

    def listen(self, process: DuplexProcess, mic: Any = None, **known: Any) -> dict[str, Any]:
        return process.listen(mic, None, self, on_piece=self.pieces.append,
                              on_event=lambda what, info: self.events.append(what), **known)


@needs_unix
def test_between_conversations_it_listens_without_what_another_program_plays(process):
    wake = Listener()
    assert wake.listen(process)["mic"] == "pretend microphone"
    assert process.listening and not process.is_open and process.info == {}
    wait_for(lambda: len(wake.pieces) > 150)
    last = wake.pieces[100:]
    assert all(p.voice_on for p in last) and process.pieces == []  # it is this listener's, not the conversation's
    heard = np.sqrt(np.mean([p.level**2 for p in last]))
    left = np.sqrt(np.mean(np.concatenate([p.room for p in last]).astype(np.float64)**2)) / 32768.0
    assert heard > 0.01 and left < heard / 5
    process.close(wake)
    known = process.listened
    assert known["delay"] is not None and known["names"] == "pretend microphone / pretend speaker"
    assert process.delay is None  # a conversation hears its own voice another way: measured by itself
    wake.listen(process, **known)
    assert process.listening


@needs_unix
def test_the_process_is_asked_whether_it_listens_to_the_right_devices(process):
    wake = Listener()
    assert not process.astray("the USB microphone", None)  # nothing is open
    wake.listen(process)
    assert process.astray("the USB microphone", None) and not process.astray("another one", None)
    process.close(wake)
    assert not process.astray("the USB microphone", None)


@needs_unix
def test_a_conversation_has_its_microphone_before_the_wake_word_lets_go_of_its_own(process):
    """So nothing is lost of a question asked in the same breath as "Hey LittleBot"."""
    wake, call = Listener(), object()
    wake.listen(process)
    pid = process._process.pid
    wait_for(lambda: len(wake.pieces) > 10)
    process.open(None, None, call)
    assert process.is_open and process.listening and wake.events == [] and process._process.pid == pid
    before, there = len(process.pieces), len(wake.pieces)
    wait_for(lambda: len(process.pieces) > before + 5 and len(wake.pieces) > there + 5)
    wait_for(lambda: process.pieces[0].at < wake.pieces[-1].at)  # (it runs 0.15 s late): both heard that moment
    process.close(wake)
    assert process.is_open and not process.listening
    before, there = len(process.pieces), len(wake.pieces)
    wait_for(lambda: len(process.pieces) > before + 5)
    assert len(wake.pieces) == there
    process.close(call)
    assert not process.is_open
    wake.listen(process)
    wait_for(lambda: len(wake.pieces) > there + 5)


@needs_unix
def test_a_microphone_only_one_can_have_goes_to_the_conversation(process):
    wake = Listener()
    wake.listen(process, "single")
    process.open("single", None, object())
    assert process.is_open and wake.events == ["taken"] and not process.listening
    process.close(wake)  # nothing of it is left to close
    before = len(process.pieces)
    wait_for(lambda: len(process.pieces) > before + 5)


@needs_unix
def test_both_are_told_when_the_process_dies(process):
    wake = Listener()
    wake.listen(process)
    process.open(None, None)
    os.kill(process._process.pid, signal.SIGKILL)
    wait_for(lambda: "gone" in process.events and "gone" in wake.events)
    assert not process.is_open and not process.listening


@needs_unix
def test_nothing_to_listen_in_on_is_an_error(process):
    with pytest.raises(AudioDeviceError, match="no microphone found"):
        process.listen("missing", None, object(), on_piece=lambda p: None, on_event=lambda what, info: None)
    assert not process.listening and process.running


@needs_unix
def test_how_loud_people_talk_is_forgotten_with_other_devices(process):
    process.usual_level, process.delay, process.names = 0.2, 700, "some other microphone / pretend speaker"
    process.open(None, None)
    process.close()
    assert process.counts()["usual_level"] == 0.0
    process.usual_level = 0.2
    assert process.names == "pretend microphone / pretend speaker"
    process.quit()
    process.open(None, None)
    process.close()
    assert process.counts()["usual_level"] == pytest.approx(0.2)


# ------------------------------------------------------------------ how loud people are at this microphone
class Known:
    """A pretend engine (duplex.Duplex or listening.Listening) that only remembers what it was told."""

    made: list[Any] = []
    mic_rate = out_rate = monitor_rate = 16000
    latencies = (0.0, 0.0)

    def __init__(self, *, loud: float | None = None, **kw: Any) -> None:
        self.loudness = Loudness(loud)
        self.mic_gain = 1.0
        Known.made.append(self)

    def open(self, *devices: Any) -> None:
        pass

    def close(self) -> None:
        pass

    def counts(self) -> dict[str, float]:
        return {"delay": 900, "drift_ppm": 10.0, "loud": self.loudness.level or 0.0}


def test_a_conversation_starts_with_what_the_wake_word_knows_of_the_microphone():
    Known.made = []
    find = {"name": "ReSpeaker Lite"}, {"name": "UACDemoV1.0"}
    devices = SimpleNamespace(find=lambda mic, speaker: find, forget=lambda: None, monitor={"name": "monitor"})
    host = Host(lambda data: None, devices, Known, Known)
    names = "ReSpeaker Lite / UACDemoV1.0"
    host._listen(None, None, delay=None, drift=0.0, loud=0.8, names=names, mic_gain=1.5)
    listening = Known.made[-1]
    assert listening.loudness.level == 0.8 and listening.mic_gain == 1.5
    host.handle(b'J{"do": "turn_up", "mic_gain": 2.5}')
    assert listening.mic_gain == 2.5
    args = {"mic": None, "speaker": None, "settings": asdict(DuplexSettings(TalkOverSettings())), "delay": None,
            "drift": 0.0, "usual_level": None, "volume": 1.0, "mic_gain": 1.0}
    host._open(**args, loud=0.5, names="another microphone / UACDemoV1.0")  # measured with another one: worth nothing
    assert Known.made[-1] is not listening and Known.made[-1].loudness.level == 0.8
    host._open(**args, loud=0.5, names=names)
    assert len(Known.made) == 2  # kept, with what it has learned since


def test_how_loud_people_are_comes_back_from_the_process_for_the_next_time():
    process = DuplexProcess(on_piece=lambda p: None, on_event=lambda what, info: None)
    process._got(b'J{"what": "counts", "of": "listening", "counts": {"delay": 900, "drift_ppm": 10, "loud": 0.7}}')
    assert process.listened["loud"] == 0.7 and process.loud is None
    process._got(b'J{"what": "counts", "of": "call", "counts": {"delay": 800, "drift_ppm": 10, "loud": 0.6}}')
    process._got(b'J{"what": "counts", "of": "call", "counts": {"delay": 800, "drift_ppm": 10, "loud": 0.0}}')
    assert process.loud == 0.6  # nobody said anything in the last one
