"""The conversation's sound in a process of its own (littlebot/audio/duplex_process.py): a real second process with
a pretend microphone and speaker (pretend_sound_process.py), and the messages between the two."""

from __future__ import annotations

import logging
import os
import signal
import socket
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from littlebot.audio.duplex import FRAME, RATE, Piece
from littlebot.audio.duplex_process import DuplexProcess, Report, pack_report, unpack_report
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
                  talking=True, level=0.25)
    r = unpack_report(pack_report(Report(piece, 123.4, 123.5, 0.125, 0.0625, [(123.6, 0.5, "ah"), (123.7, 1.0, "closed")])))
    assert np.array_equal(r.piece.send, piece.send) and np.array_equal(r.piece.room, piece.room)
    assert (r.piece.at, r.piece.sent, r.piece.voice_on, r.piece.talking, r.piece.level) == (123.456, True, False, True, 0.25)
    assert (r.mic_at, r.speaker_at, r.level, r.waiting) == (123.4, 123.5, 0.125, 0.0625)
    assert r.mouths == [(123.6, 0.5, "ah"), (123.7, 1.0, "closed")]
    piece.sent = False
    assert not unpack_report(pack_report(Report(piece, 0.0, 0.0, 0.0, -1.0, []))).piece.send.any()  # silence isn't copied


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
    wait_for(lambda: process._waiting >= 0.0)
    assert not process.low
    wait_for(lambda: process.low, 2.0)
