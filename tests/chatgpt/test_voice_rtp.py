"""The voice's packets (littlebot/chatgpt/voice_rtp.py): order, loss, repair, and taking aiortc's buffer over."""

from __future__ import annotations

import fractions
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("av")
import av  # noqa: E402

from littlebot.chatgpt import voice_rtp  # noqa: E402
from littlebot.chatgpt.voice_rtp import FRAME, RATE, VoiceReceiver, load_opus, take_over  # noqa: E402

needs_opus = pytest.mark.skipif(load_opus() is None, reason="no Opus library here")


class FakeDecoder:
    """Every packet is one number: the sound is 960 times that number."""

    def __init__(self) -> None:
        self.filled: list[tuple[int, bytes | None]] = []

    def samples(self, data: bytes) -> int:
        return FRAME

    def decode(self, data: bytes) -> np.ndarray:
        return np.full(FRAME, float(data), dtype=np.float32)

    def fill(self, n: int, next_packet: bytes | None = None) -> np.ndarray:
        self.filled.append((n, next_packet))
        return np.full(n, -1.0, dtype=np.float32)


def receiver(**kw):
    heard: list[float] = []
    clock = SimpleNamespace(t=0.0)
    r = VoiceReceiver(lambda pcm: heard.append(float(pcm[0])), now=lambda: clock.t, decoder=FakeDecoder(), **kw)
    return r, heard, clock


def feed(r, *numbers, first=0):
    for n in numbers:
        r.push((first + n) & 0xFFFF, n * FRAME, str(n).encode())


def test_packets_are_played_the_moment_they_arrive_in_order():
    r, heard, _ = receiver()
    for n in range(4):
        feed(r, n)
        assert heard == [float(i) for i in range(n + 1)]


def test_a_packet_that_overtook_another_waits_for_it():
    r, heard, _ = receiver()
    feed(r, 0, 1, 3)
    assert heard == [0, 1]
    feed(r, 2)
    assert heard == [0, 1, 2, 3]
    assert r.lost == 0


def test_a_lost_packet_is_filled_in_after_two_later_ones():
    r, heard, _ = receiver()
    feed(r, 0, 1, 3, 4, 5)
    assert heard == [0, 1, -1, 3, 4, 5]
    assert (r.lost, r.repaired) == (1, 1)
    assert r._decoder.filled == [(FRAME, b"3")]  # from the spare copy in the packet after it
    feed(r, 2)
    assert r.late == 1 and heard[-1] == 5


def test_no_waiting_when_the_speaker_is_about_to_run_out():
    r, heard, _ = receiver(low=lambda: True)
    feed(r, 0, 2)
    assert heard == [0, -1, 2]


def test_no_waiting_longer_than_a_moment():
    r, heard, clock = receiver()
    feed(r, 0, 2)
    clock.t = 0.2
    feed(r, 2)  # a duplicate: nothing new, but time has passed
    feed(r, 3)
    assert heard == [0, -1, 2, 3]


def test_several_lost_in_a_row_are_filled_but_a_long_hole_is_left_out():
    r, heard, _ = receiver()
    feed(r, 0, 4, 5)
    assert heard == [0, -1, -1, -1, 4, 5]
    assert [d for _, d in r._decoder.filled] == [None, None, b"4"]
    feed(r, 30, 31)
    assert heard[-2:] == [30, 31] and len(r._decoder.filled) == 3


def test_a_pause_of_the_sender_is_not_a_loss():
    r, heard, _ = receiver()
    r.push(0, 0, b"0")
    r.push(1, 50 * FRAME, b"1")  # the next number, a second later: nothing was lost
    assert heard == [0, 1] and r.lost == 0


def test_sequence_numbers_wrap_around():
    r, heard, _ = receiver()
    feed(r, 0, 1, 2, 3, first=65534)
    assert heard == [0, 1, 2, 3] and r.lost == 0


def test_a_sender_that_starts_over_is_followed():
    r, heard, _ = receiver()
    feed(r, 0, 1)
    r.push(5000, 7 * FRAME, b"7")
    r.push(5001, 8 * FRAME, b"8")
    assert heard == [0, 1, 7, 8]
    r.push(100, 9 * FRAME, b"9")
    assert heard[-1] == 9


def test_an_odd_packet_never_raises():
    r, heard, _ = receiver(empty=[])
    assert r.add(SimpleNamespace(payload=None, sequence_number=None, timestamp=0)) == (False, [])
    assert r.add(SimpleNamespace(payload=b"3", sequence_number=3, timestamp=0), retransmitted=False) == (False, [])
    assert heard == [3]
    r.close()
    feed(r, 4)
    assert heard == [3]


class JitterBuffer:
    def add(self, packet) -> "tuple[bool, list[object]]":
        return False, []


class OldJitterBuffer:
    def add(self, packet) -> "tuple[bool, object | None]":
        return False, None


@needs_opus
@pytest.mark.parametrize(("buffer", "empty"), [(JitterBuffer, []), (OldJitterBuffer, None)])
def test_take_over_answers_like_the_buffer_it_replaces(buffer, empty):
    rx = SimpleNamespace(_RTCRtpReceiver__jitter_buffer=buffer())
    ours = take_over(rx, lambda pcm: None, now=lambda: 0.0)
    assert rx._RTCRtpReceiver__jitter_buffer is ours
    assert ours.add(SimpleNamespace(payload=b"", sequence_number=1, timestamp=0)) == (False, empty)


def test_an_unknown_aiortc_is_left_alone(monkeypatch):
    assert take_over(SimpleNamespace(), lambda pcm: None, now=lambda: 0.0) is None
    rx = SimpleNamespace(_RTCRtpReceiver__jitter_buffer=JitterBuffer())
    monkeypatch.setattr(voice_rtp, "load_opus", lambda: None)
    assert take_over(rx, lambda pcm: None, now=lambda: 0.0) is None
    assert isinstance(rx._RTCRtpReceiver__jitter_buffer, JitterBuffer)


def test_the_installed_aiortc_still_has_the_buffer_we_replace():
    rtc = pytest.importorskip("aiortc.rtcrtpreceiver")
    import inspect

    source = inspect.getsource(rtc.RTCRtpReceiver)
    assert "self.__jitter_buffer = JitterBuffer(" in source
    assert "self.__jitter_buffer.add(" in source


@needs_opus
def test_real_opus_with_a_lost_packet_has_no_hole():
    t = np.arange(RATE) / RATE
    voice = (0.2 * np.sin(2 * np.pi * 180 * t) * (1 + 0.3 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)
    enc = av.CodecContext.create("libopus", "w")
    enc.format, enc.layout, enc.sample_rate = "s16", "mono", RATE
    packets = []
    for i in range(50):
        f = av.AudioFrame.from_ndarray((voice[i * FRAME:(i + 1) * FRAME] * 32767).astype(np.int16).reshape(1, -1),
                                       format="s16", layout="mono")
        f.sample_rate, f.pts, f.time_base = RATE, i * FRAME, fractions.Fraction(1, RATE)
        packets += [bytes(p) for p in enc.encode(f)]
    out: list[np.ndarray] = []
    r = VoiceReceiver(out.append, now=lambda: 0.0)
    for i, p in enumerate(packets):
        if i not in (20, 33, 34):
            r.push(i, i * FRAME, p)
    sound = np.concatenate(out)
    assert len(sound) == len(packets) * FRAME
    assert (r.lost, r.repaired) == (3, 3)
    level = np.sqrt((sound[FRAME * 5:].reshape(-1, FRAME // 2) ** 2).mean(axis=1))
    assert level.min() > 0.03  # it goes on right through the lost packets
