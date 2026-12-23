"""The voice's sound as it comes over the network: put in order, decoded, and gaps filled in.

aiortc's own path for received sound holds every packet back until four are complete and never repairs a loss:
one packet lost on the Wi-Fi stops the voice for about 0.3 s, then everything that waited arrives at once.
:class:`VoiceReceiver` takes the place of its jitter buffer (:func:`take_over`) and does what a phone does:

* a packet is decoded the moment it arrives in order; one that overtook another waits for it, but only shortly;
* a lost packet is filled in at once: from the spare copy the next packet may carry (Opus "FEC"), else with
  Opus' own guess of how the sound went on ("PLC"), so a short loss can hardly be heard;
* the sound goes to the speaker's queue (littlebot/audio/playout.py), which evens out the network's timing.

The Opus library is the one PyAV already brings along (:func:`load_opus`), through ``ctypes``. Without it, or if a
future aiortc looks different inside, nothing is taken over and aiortc's own path is used as before.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import functools
import logging
from pathlib import Path
from typing import Any, Callable

import numpy as np

log = logging.getLogger("littlebot.chatgpt.live")

RATE = 48000
FRAME = RATE // 50  # what one packet usually holds (20 ms); the real length is read from each packet
MAX_FRAME = RATE * 120 // 1000  # Opus: at most 120 ms in a packet
WAIT_PACKETS = 2  # a missing packet is given up when this many later ones are here ...
WAIT_S = 0.05  # ... or when the first later one has waited this long
MAX_FILL = 5  # packets: a longer gap (0.1 s) isn't a loss to paint over, the voice simply goes on after it
MAX_AHEAD = 100  # packets further ahead than this: the sender started over

_BUFFER = "_RTCRtpReceiver__jitter_buffer"  # aiortc's private name for it (guarded in take_over)


# ---------------------------------------------------------------------------------------------- Opus
def _opus_paths() -> list[str]:
    out: list[str] = []
    try:
        import av  # noqa: PLC0415

        libs = Path(av.__file__).resolve().parent.parent / "av.libs"
        out += [str(p) for p in sorted(libs.glob("libopus-*.so*"))]
    except Exception:  # noqa: BLE001 - no PyAV: the system's library, if any
        pass
    found = ctypes.util.find_library("opus")
    return out + ([found] if found else []) + ["libopus.so.0"]


@functools.lru_cache(maxsize=1)
def load_opus() -> Any:
    """The Opus library through ctypes, or None."""
    for path in _opus_paths():
        try:
            lib = ctypes.CDLL(path)
            lib.opus_decoder_create.restype = ctypes.c_void_p
            lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
            lib.opus_decoder_destroy.restype = None
            lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
            lib.opus_decode_float.restype = ctypes.c_int
            lib.opus_decode_float.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32, ctypes.c_void_p,
                                              ctypes.c_int, ctypes.c_int]
            lib.opus_packet_get_nb_samples.restype = ctypes.c_int
            lib.opus_packet_get_nb_samples.argtypes = [ctypes.c_char_p, ctypes.c_int32, ctypes.c_int32]
            return lib
        except (OSError, AttributeError):
            continue
    return None


class OpusDecoder:
    """Opus packets -> mono float32 at 48 kHz, with the library's own ways to fill a gap."""

    def __init__(self) -> None:
        self._lib = load_opus()
        if self._lib is None:
            raise RuntimeError("no Opus library")
        err = ctypes.c_int(0)
        self._state = self._lib.opus_decoder_create(RATE, 1, ctypes.byref(err))
        if err.value != 0 or not self._state:
            raise RuntimeError(f"Opus decoder failed ({err.value})")
        self._out = np.zeros(MAX_FRAME, dtype=np.float32)

    def close(self) -> None:
        state, self._state = self._state, None
        if state:
            self._lib.opus_decoder_destroy(state)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001 - interpreter shutting down
            pass

    def samples(self, data: bytes) -> int:
        n = int(self._lib.opus_packet_get_nb_samples(data, len(data), RATE))
        return n if 0 < n <= MAX_FRAME else 0

    def decode(self, data: bytes) -> np.ndarray | None:
        return self._run(data, MAX_FRAME, 0)

    def fill(self, n: int, next_packet: bytes | None = None) -> np.ndarray | None:
        """``n`` samples that never arrived: from the spare copy in the packet after them, or guessed."""
        return self._run(next_packet, n, 1 if next_packet is not None else 0)

    def _run(self, data: bytes | None, size: int, fec: int) -> np.ndarray | None:
        if not self._state:
            return None
        got = self._lib.opus_decode_float(self._state, data, len(data) if data is not None else 0,
                                          self._out.ctypes.data, size, fec)
        return self._out[:got].copy() if got > 0 else None


# ---------------------------------------------------------------------------------------------- packets
class VoiceReceiver:
    """``add(packet)`` for every RTP packet of the voice; ``play(samples)`` for every stretch of sound, in order.

    ``low()``: True when the speaker is about to run out of sound: a gap is then filled without waiting for a
    packet that may still come. ``now``: seconds (monotonic).
    """

    def __init__(self, play: Callable[[np.ndarray], None], *, now: Callable[[], float],
                 low: Callable[[], bool] = lambda: False, decoder: Any = None, empty: Any = None) -> None:
        self._play, self._now, self._low = play, now, low
        self._decoder = decoder if decoder is not None else OpusDecoder()
        self._empty = empty  # what aiortc's own buffer returns when no frame is complete
        self._next: int | None = None  # the sequence number to play next (unwrapped)
        self._time: int | None = None  # and the RTP time it should have
        self._last = 0  # the newest sequence number so far (unwrapped)
        self._waiting: dict[int, tuple[bytes, int, float]] = {}  # packets that overtook a missing one
        self.packets = self.lost = self.late = self.repaired = self.reordered = 0
        self.closed = False

    # aiortc calls this in place of JitterBuffer.add
    def add(self, packet: Any, *_args: Any, **_kwargs: Any) -> tuple[bool, Any]:
        try:
            data = getattr(packet, "_data", None) or packet.payload
            self.push(int(packet.sequence_number), int(packet.timestamp), bytes(data or b""))
        except Exception:  # noqa: BLE001 - one odd packet must not end the call
            log.debug("live voice: a sound packet could not be played", exc_info=True)
        return False, self._empty

    def give_up(self, *_args: Any, **_kwargs: Any) -> tuple[bool, Any]:
        return False, self._empty

    def push(self, seq: int, timestamp: int, data: bytes) -> None:
        if self.closed or not data:
            return
        now = self._now()
        if self._next is None:
            self._last = seq
            self._next, self._time = seq, timestamp
        full = self._last + ((seq - self._last + 0x8000) & 0xFFFF) - 0x8000  # 16 bits, unwrapped
        assert self._next is not None
        self.packets += 1
        if full < self._next:
            if self._next - full > MAX_AHEAD:
                self._restart(full, timestamp)
            else:
                self.late += 1
                return
        elif full - self._next > MAX_AHEAD:
            self._restart(full, timestamp)
        self._last = max(self._last, full)
        if full in self._waiting:
            return
        self._waiting[full] = (data, timestamp, now)
        self.reordered += full != self._last
        self._drain(now)

    def _restart(self, full: int, timestamp: int) -> None:
        for seq in sorted(self._waiting):
            data, stamp, _ = self._waiting.pop(seq)
            self._decode(seq, data, stamp)
        self._next, self._time, self._last = full, timestamp, full

    def _drain(self, now: float) -> None:
        while self._waiting:
            assert self._next is not None
            entry = self._waiting.pop(self._next, None)
            if entry is not None:
                self._decode(self._next, entry[0], entry[1])
                continue
            first = min(self._waiting)
            if len(self._waiting) < WAIT_PACKETS and now - self._waiting[first][2] < WAIT_S and not self._low():
                return
            self._fill(first)

    def _fill(self, first: int) -> None:
        """Packets ``_next`` .. ``first - 1`` are lost: fill them in (a long gap is left out)."""
        assert self._next is not None
        missing = first - self._next
        data, stamp, _ = self._waiting[first]
        self.lost += missing
        size = self._decoder.samples(data) or FRAME
        gap = ((stamp - self._time) & 0xFFFFFFFF) if self._time is not None else missing * size
        wanted = min(missing, gap // size if gap < 0x80000000 else missing)
        if 0 < wanted <= MAX_FILL:
            for i in range(wanted):
                pcm = self._decoder.fill(size, data if i == wanted - 1 else None)
                if pcm is not None:
                    self.repaired += 1
                    self._play(pcm)
        self._next, self._time = first, stamp

    def _decode(self, seq: int, data: bytes, stamp: int) -> None:
        pcm = self._decoder.decode(data)
        self._next = seq + 1
        self._time = (stamp + (len(pcm) if pcm is not None else FRAME)) & 0xFFFFFFFF
        if pcm is not None:
            self._play(pcm)

    def close(self) -> None:
        self.closed = True
        self._waiting.clear()


def take_over(receiver: Any, play: Callable[[np.ndarray], None], *, now: Callable[[], float],
              low: Callable[[], bool] = lambda: False) -> VoiceReceiver | None:
    """Put a :class:`VoiceReceiver` in place of ``receiver``'s (an aiortc RTCRtpReceiver) jitter buffer. None when
    that isn't possible (another aiortc, no Opus library): the track's own frames are used then."""
    old = getattr(receiver, _BUFFER, None)
    if old is None or not callable(getattr(old, "add", None)):
        log.info("live voice: this aiortc receives sound differently: using its own buffer")
        return None
    if load_opus() is None:
        log.info("live voice: no Opus library to use directly: using aiortc's own buffer")
        return None
    # newer versions return a list of finished frames, older ones one frame or None
    returns = str(getattr(type(old).add, "__annotations__", {}).get("return", ""))
    empty: Any = [] if "list" in returns.lower() else None
    try:
        ours = VoiceReceiver(play, now=now, low=low, empty=empty)
    except Exception as e:  # noqa: BLE001 - optional
        log.info("live voice: Opus could not be used directly (%s): using aiortc's own buffer", e)
        return None
    setattr(receiver, _BUFFER, ours)
    return ours
