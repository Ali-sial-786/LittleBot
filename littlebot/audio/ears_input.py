"""The microphone for the wake word and push-to-talk, heard through LittleBot's own ears.

:class:`EarsInput` is the usual microphone backend (:class:`~littlebot.audio.devices.SoundDeviceInput`) with the
sound process (littlebot/audio/duplex_process.py) in front of it: whatever the speaker plays is taken out, so
LittleBot can be called while it sings or shows a video. It needs PipeWire (Raspberry Pi OS has it), and LittleBot's
own sound must go through PipeWire too (it does with scripts/setup_echo_cancel.sh). Where that doesn't work the plain
microphone is used exactly as before, and the ears are tried again now and then (:meth:`EarsInput.better`).
"""

from __future__ import annotations

import collections
import logging
import threading
import time
from typing import Any, Callable

import numpy as np

from littlebot.audio import devices as dev
from littlebot.audio.devices import SoundDeviceInput
from littlebot.audio.duplex import Piece
from littlebot.audio.ears.echo import HOP
from littlebot.audio.errors import AudioDeviceError

log = logging.getLogger("littlebot.audio")

AGAIN_S = (30.0, 60.0, 120.0, 300.0, 600.0)  # something isn't as it should be: tried again after so long, then longer
RATE = 16000
PIECE_S = 0.02
GRACE_S = 1.5  # a sound LittleBot plays reaches the ears within this time, or they don't hear that speaker
PLAYING_S = 1.0  # after the last sound from the speaker it still counts as playing this long
TALK_S = 14.0  # how far back talked() can look
LEAST_BEFORE_S = 1.0  # talked_before() has to know at least so much


class EarsInput(SoundDeviceInput):
    """``sound()``: the DuplexProcess; ``speaker``: the setting ``audio.speaker.device``; ``usable()``: whether
    LittleBot's own sound goes where the ears can hear it; ``gain()``: the setting ``audio.input_gain``, applied here
    while the ears listen (:func:`turned_up`); ``memory()`` / ``remember(d)``: what was measured before (delay, clocks,
    how loud people are) and where to keep what is measured now."""

    def __init__(self, device: int | str | None, sample_rate: int, channels: int, *, sound: Callable[[], Any],
                 speaker: Any = None, usable: Callable[[], bool] = lambda: True, gain: Callable[[], float] = lambda: 1.0,
                 memory: Callable[[], Any] | None = None, remember: Callable[[dict[str, Any]], None] | None = None,
                 now: Callable[[], float] = time.monotonic, **kw: Any) -> None:
        super().__init__(device, sample_rate, channels, **kw)
        self._get_sound, self._speaker, self._usable, self._gain = sound, speaker, usable, gain
        self._told_gain = 1.0
        self._memory, self._remember, self._now = memory, remember, now
        self._sound: Any = None  # while the ears are listening (else the plain microphone, when open)
        self._opening = threading.RLock()  # the wake word and whoever takes the microphone from it may want it at once
        self._opener: int | None = None  # the thread that wanted it last
        self._deaf = False  # the ears could not listen when they were asked last
        self._look_at, self._tries = float("-inf"), 0  # when to try again, or to look (see better)
        self._noted = False
        self._ready = threading.Condition()
        self._pieces: collections.deque[Piece] = collections.deque(maxlen=250)  # 5 s
        # About what read() gave last (None: the plain microphone, which doesn't know):
        self.words: np.ndarray | None = None  # how likely each of ears.words.KINDS was just said
        self.talking: bool | None = None  # somebody in the room was talking
        self.heard_until: float | None = None  # when the end of it was heard
        self._talking: collections.deque[bool] = collections.deque(maxlen=round(TALK_S / PIECE_S))
        self._piece_at = self._played_at = float("-inf")
        self._gone = False

    @classmethod
    def instead_of(cls, plain: SoundDeviceInput, **kw: Any) -> EarsInput:
        """The same microphone, already looked for by ``plain``."""
        own = cls(plain.device_spec, plain.sample_rate, plain.channels, chunk_seconds=plain.chunk_seconds,
                  stall_seconds=plain.stall_seconds, **kw)
        own._index, own._dev_rate, own._dev_channels = plain._index, plain._dev_rate, plain._dev_channels
        own.device_name = plain.device_name
        own._set_status(plain.status, plain.detail)
        return own

    # ------------------------------------------------------------ what the ears know
    @property
    def own_ears(self) -> bool:
        """What the speaker plays is being taken out of the microphone."""
        return self._sound is not None

    def through(self, since: float) -> bool:
        """Whether what LittleBot has been playing ``since`` is taken out: the ears listen, and heard it played."""
        if self._sound is None:
            return False
        return self._played_at >= since - 0.2 or self._now() - since < GRACE_S

    @property
    def playing(self) -> bool:
        """The speaker played something just now: LittleBot, a video, anything."""
        return self._sound is not None and self._now() - self._played_at < PLAYING_S

    def talked(self, seconds: float) -> float:
        """For how many of the last ``seconds`` somebody in the room was talking."""
        with self._ready:
            flags = list(self._talking)[-round(seconds / PIECE_S):]
        return sum(flags) * PIECE_S

    def talked_before(self, ago: float, seconds: float) -> float | None:
        """For how much (0..1) of the ``seconds`` before ``ago`` seconds ago somebody in the room was talking; None: it was
        hardly listening then. (Counted back from what read() gave last.)"""
        with self._ready:
            flags, waiting = list(self._talking), len(self._pieces)
        last = len(flags) - waiting - round(ago / PIECE_S)
        known = flags[max(0, last - round(seconds / PIECE_S)):max(0, last)]
        return sum(known) / len(known) if len(known) * PIECE_S >= LEAST_BEFORE_S else None

    def pause(self, since: float, until: float) -> float:
        """The longest time nobody in the room was talking between ``since`` and ``until`` seconds ago."""
        with self._ready:
            flags = list(self._talking)
        first, last = len(flags) - round(since / PIECE_S), len(flags) - round(until / PIECE_S)
        longest = run = max(0, -first)  # before it began to listen there was nothing
        for talking in flags[max(0, first):max(0, last)]:
            run = 0 if talking else run + 1
            longest = max(longest, run)
        return longest * PIECE_S

    def info(self) -> dict[str, Any]:
        return {**super().info(), "own_ears": self.own_ears}

    # ------------------------------------------------------------ opening
    @property
    def is_open(self) -> bool:
        return self._sound is not None or super().is_open

    def open(self) -> None:
        with self._opening:
            self._opener = threading.get_ident()
            if self.is_open:
                return
            if (not self._deaf or self._now() >= self._look_at) and self._usable() and self._open_ears():
                return
            super().open()

    def give_back(self) -> None:
        """``close()``, unless another thread has wanted it since: then it is that one's to close."""
        with self._opening:
            if self._opener == threading.get_ident():
                self.close()

    def better(self) -> bool:
        """Whether it is worth closing it and opening it again now: for the ears, where the plain microphone had to do
        because they couldn't listen; or for the right devices, after one of them was unplugged for a while. (Asked
        often; looks now and then.)"""
        if not self.is_open or self._now() < self._look_at:
            return False
        sound = self._sound
        if sound is None:
            return self._usable()
        astray = bool(sound.astray(self.device_spec, self._speaker))
        self._tries = self._tries + 1 if astray else 0
        self._look_again()
        return astray

    def _look_again(self) -> None:
        self._look_at = self._now() + AGAIN_S[min(self._tries, len(AGAIN_S) - 1)]

    def _open_ears(self) -> bool:
        sound = self._get_sound()
        if sound is None:
            self._no_ears()
            return False
        known = self._memory() if self._memory is not None else None
        known = known if isinstance(known, dict) else {}
        self._gone = False
        with self._ready:
            self._pieces.clear()
            self._talking.clear()
        self._told_gain = self._gain()
        try:
            found = sound.listen(self.device_spec, self._speaker, self, delay=known.get("delay"),
                                 drift=float(known.get("drift") or 0.0), loud=known.get("loud"),
                                 names=str(known.get("names") or ""), mic_gain=self._told_gain,
                                 on_piece=self._piece, on_event=self._event)
        except Exception as e:  # noqa: BLE001 - the plain microphone still works
            self._no_ears()
            (log.debug if self._noted else log.info)(
                "audio: LittleBot can't hear the wake word while it plays something (%s)", e)
            self._noted = True
            if not isinstance(e, AudioDeviceError):
                log.debug("opening the ears failed", exc_info=True)
            return False
        self._piece_at, self._played_at = self._now(), float("-inf")
        self._sound = sound
        if self._deaf:
            self._deaf, self._tries = False, 0
        self._look_at = max(self._look_at, self._piece_at + AGAIN_S[0])
        name = str(found.get("mic") or self.device_name or "microphone")
        self.device_name = name
        self._set_status(dev.STATUS_OK, f"{name} (listening, through whatever {found.get('speaker')} plays)")
        if self._noted:
            self._noted = False
            log.info("audio: LittleBot hears the wake word also while it plays something, again")
        return True

    def _no_ears(self) -> None:
        self._deaf = True
        self._look_again()
        self._tries += 1

    # ------------------------------------------------------------ from the sound process (its thread)
    def _piece(self, p: Piece) -> None:
        with self._ready:
            self._piece_at = self._now()
            if p.voice_on:
                self._played_at = self._piece_at
            self._talking.append(p.talking)
            self._pieces.append(p)
            self._ready.notify()

    def _event(self, what: str, info: dict[str, Any]) -> None:
        with self._ready:
            if what in ("gone", "deaf"):
                self._gone = True
            elif what == "taken":  # a conversation needs the microphone for itself: closed, nothing went wrong
                self._sound = None
                self._pieces.clear()
            else:
                return
            self._ready.notify()

    # ------------------------------------------------------------ like any microphone
    def read(self, timeout: float) -> np.ndarray | None:
        self.words = self.talking = self.heard_until = None
        sound = self._sound
        if sound is None:
            return super().read(timeout)
        gain = self._gain()
        if gain != self._told_gain:  # moved on the dashboard
            self._told_gain = gain
            sound.turn_up(gain)
        with self._ready:
            if not self._pieces and not self._gone:
                self._ready.wait(max(0.0, timeout))
            if self._pieces:
                p = self._pieces.popleft()
                self.words, self.talking, self.heard_until = p.words, p.talking, p.at + HOP / RATE
                return p.room.astype(np.float32) / 32768.0
        if self._gone:
            why = "the sound process ended"
        elif self._now() - self._piece_at > self.stall_seconds:
            why = "microphone stopped delivering audio (unplugged?)"
        else:
            return None
        gone = self._gone
        self.close(keep_status=True)
        if not gone:
            self._set_status(dev.STATUS_DISCONNECTED, why)
            self._index = None
        raise AudioDeviceError(why)

    def flush(self) -> None:
        super().flush()
        with self._ready:
            self._pieces.clear()

    def close(self, keep_status: bool = False) -> None:
        sound, self._sound = self._sound, None
        if sound is not None:
            sound.close(self)
            measured = dict(getattr(sound, "listened", None) or {})
            if self._remember is not None and measured.get("delay") is not None:
                try:
                    self._remember(measured)
                except Exception:  # noqa: BLE001 - next time it is measured again
                    log.debug("remembering the ears' measurements failed", exc_info=True)
            if not keep_status and self.status == dev.STATUS_OK:
                self._set_status(dev.STATUS_OK, f"{self.device_name} (idle)")
            with self._ready:
                self._pieces.clear()
                self._ready.notify_all()
        super().close(keep_status)


def turned_up(mic: Any, sound: np.ndarray, gain: float) -> np.ndarray:
    """``sound`` as ``mic.read()`` gave it, at the microphone level the parent chose (``audio.input_gain``). LittleBot's
    own ears see to that themselves, before they listen."""
    if gain == 1.0 or getattr(mic, "own_ears", False):
        return sound
    return np.clip(sound * gain, -1.0, 1.0)
