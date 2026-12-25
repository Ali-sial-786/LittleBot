"""LittleBot's ears and voice in a process of their own.

PortAudio asks Python for the next 20 ms of sound fifty times a second and can't wait. Inside LittleBot's own
process that question competes with everything else Python does there: drawing the face, the camera, the
dashboard. When one of them takes a moment too long, the voice crackles and pieces of what people say are lost. So
the speaker, the microphone and the ears (littlebot/audio/duplex.py) live in a small process of their own, with
nothing else to do; it is started once, kept for the next call, and needs about 50 MB. Between conversations the
same process listens for the wake word (littlebot/audio/listening.py), so LittleBot hears it through its own songs
and videos.

:class:`DuplexProcess` is the side LittleBot sees and behaves like :class:`~littlebot.audio.duplex.Duplex`. The two
talk over a socket pair (nothing leaves the robot; no port is opened), one message per piece of sound or command.
If the process dies, the owner is told (event "gone") and opens the sound again, which starts a new one.

Two can use it: a conversation (``open``) and, between conversations, the wake word (``listen``). Both at once for a
moment, so that nothing is lost of a question asked in the same breath as "Hey LittleBot": the conversation has its
microphone before the wake word lets go of its own. Where only one stream can have the microphone, the conversation
gets it. Whoever opens either one takes it over from the one who had it, who is told (event "taken"), and only the
one who has it can close it.

``python -m littlebot.audio.duplex_process FD`` is the other side; LittleBot starts it itself.
"""

from __future__ import annotations

import atexit
import collections
import json
import logging
import os
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from littlebot.audio.duplex import HOPS, RATE, Duplex, DuplexSettings, Piece
from littlebot.audio.ears.echo import HOP, RATE as EARS_RATE
from littlebot.audio.ears.talk_over import TalkOverSettings
from littlebot.audio.ears.words import KINDS
from littlebot.audio.errors import AudioDeviceError
from littlebot.audio.listening import Listening

log = logging.getLogger("littlebot.audio.duplex")

OPEN_TIMEOUT_S = 20.0  # looking for the devices again and waiting for one that is still busy included
CLOSE_TIMEOUT_S = 3.0
LOOK_TIMEOUT_S = 6.0  # a little longer than PipeWire may take to answer
QUIT_TIMEOUT_S = 2.0
COUNTS_EVERY = 50  # pieces (1 s)
_MAX = 1 << 16
_AT_ONCE = RATE // 4  # samples of the voice per message, at most (0.25 s: well below _MAX)
_WAITING_MAX = 1 << 23  # bytes of voice waiting for a process that takes none (87 s of it): something is very wrong
CALL, LISTENING = "call", "listening"
# heard at, mic block at, speaker block at, voice heard at, mic level, turned down to, voice level, voice waiting (s),
# how likely the one voice that counts was talking, and others (_NOBODY: none does); samples of the voice taken, since the
# how-many-th drop, flags, mouths, samples to send
_PIECE = struct.Struct("<ddddffffffIBBBH")
_MOUTH = struct.Struct("<df8s")
_WORDS = struct.Struct(f"<{len(KINDS)}f")
_NOBODY = -1.0
_SENT, _VOICE_ON, _TALKING, _HAS_WORDS, _PLAYING, _LEFT_OUT, _HELD_BACK = 1, 2, 4, 8, 16, 32, 64


# ---------------------------------------------------------------------------------------------- messages
@dataclass(slots=True)
class Report:
    """What comes with every piece of the microphone."""

    piece: Piece
    mic_at: float  # the latest block from the microphone, and the speaker's latest question for one
    speaker_at: float
    level: float = 0.0  # the voice's loudness now
    voice_at: float = float("-inf")  # and when it was last heard (or will be, in a moment)
    waiting: float = 0.0  # seconds of the voice waiting to be played ...
    playing: bool = False  # ... and it is being played
    taken: int = 0  # samples of the voice that have arrived since the last drop() or mute() ...
    drops: int = 0  # ... of which there were so many (modulo 256)
    mouths: list[tuple[float, float, str]] = field(default_factory=list)


def pack_report(r: Report) -> bytes:
    p, mouths = r.piece, r.mouths
    them, others = (_NOBODY if x is None else x for x in (p.them, p.others))
    flags = (_SENT * p.sent | _VOICE_ON * p.voice_on | _TALKING * p.talking | _HAS_WORDS * (p.words is not None)
             | _PLAYING * r.playing | _LEFT_OUT * p.left_out | _HELD_BACK * p.held_back)
    head = _PIECE.pack(p.at, r.mic_at, r.speaker_at, r.voice_at, p.level, p.turned, r.level, r.waiting, them, others,
                       r.taken & 0xFFFFFFFF, r.drops & 0xFF, flags, len(mouths), len(p.send))
    lips = b"".join(_MOUTH.pack(at, lvl, shape.encode()[:8]) for at, lvl, shape in mouths)
    words = _WORDS.pack(*map(float, p.words)) if p.words is not None else b""
    send = p.send.astype("<i2").tobytes() if p.sent else b""  # silence is not worth copying
    return b"".join((head, lips, words, p.room.astype("<i2").tobytes(), send))


def unpack_report(data: bytes, start: int = 0, room: int = HOPS * HOP) -> Report:
    (at, mic_at, speaker_at, voice_at, mic, turned, level, waiting, them, others, taken, drops, flags, n,
     count) = _PIECE.unpack_from(data, start)
    pos = start + _PIECE.size
    mouths = []
    for _ in range(n):
        when, lvl, shape = _MOUTH.unpack_from(data, pos)
        mouths.append((when, lvl, shape.rstrip(b"\0").decode()))
        pos += _MOUTH.size
    words = None
    if flags & _HAS_WORDS:
        words = np.array(_WORDS.unpack_from(data, pos), dtype=np.float32)
        pos += _WORDS.size
    heard = np.frombuffer(data, dtype="<i2", count=room, offset=pos).astype(np.int16)
    pos += 2 * room
    sent = bool(flags & _SENT)
    send = np.frombuffer(data, dtype="<i2", count=count, offset=pos).astype(np.int16) if sent \
        else np.zeros(count, np.int16)
    piece = Piece(send=send, room=heard, at=at, sent=sent, voice_on=bool(flags & _VOICE_ON),
                  talking=bool(flags & _TALKING), level=mic, words=words, turned=turned,
                  them=None if them < 0 else them, others=None if others < 0 else others,
                  left_out=bool(flags & _LEFT_OUT), held_back=bool(flags & _HELD_BACK))
    return Report(piece, mic_at, speaker_at, level=level, voice_at=voice_at, waiting=waiting,
                  playing=bool(flags & _PLAYING), taken=taken, drops=drops, mouths=mouths)


def _order(do: str, **args: Any) -> bytes:
    return b"J" + json.dumps({"do": do, **args}).encode()


def _whom(moment: np.ndarray | None, voiceprint: np.ndarray | None, more: bool,
          likely: float | None = None) -> list[bytes]:
    """The messages for :meth:`Duplex.follow`: the moment in parts, then the order itself."""
    likely = None if likely is None else round(float(likely), 3)
    if moment is None:
        return [_order("follow", voiceprint=None, more=False, likely=likely)]
    numbers = None if voiceprint is None else [round(float(x), 5) for x in voiceprint]
    return [*(b"M" + _pcm(moment[i:i + _AT_ONCE]) for i in range(0, len(moment), _AT_ONCE)),
            _order("follow", voiceprint=numbers, more=more, likely=likely)]


def _pcm(pcm: np.ndarray) -> bytes:
    return np.clip(np.rint(np.asarray(pcm, dtype=np.float32) * 32767.0), -32768, 32767).astype("<i2").tobytes()


def _floats(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


# ---------------------------------------------------------------------------------------------- the process's side
class Host:
    """Runs a :class:`Duplex` and a :class:`Listening` for the messages it is given. ``devices``: a
    raw_devices.RawDevices."""

    def __init__(self, send: Callable[[bytes], None], devices: Any, engine: Callable[..., Duplex] = Duplex,
                 listener: Callable[..., Listening] = Listening) -> None:
        self._send, self._devices, self._engine, self._listener = send, devices, engine, listener
        self._duplex: Duplex | None = None  # while the devices are open
        self._kept: Duplex | None = None  # between conversations: the ears know these devices already
        self._names = ""  # which
        self._listening: Listening | None = None  # while it is open
        self._kept_listening: Listening | None = None
        self._listening_names = ""
        self._pieces = {CALL: 0, LISTENING: 0}
        self._taken = self._drops = 0  # (Report)
        self._moment: list[np.ndarray] = []  # of a voice, arriving in parts
        self._whom: dict[str, Any] | None = None  # whom the next conversation is with (Duplex.follow)

    def handle(self, data: bytes) -> bool:
        """One message; False: the process should end."""
        kind = data[:1]
        d = self._duplex
        if kind == b"V":
            x = _floats(data[1:])
            if d is not None:
                d.play(x)
            self._taken += len(x)
            return True
        if kind == b"C":
            if d is not None:
                d.chime(_floats(data[1:]))
            return True
        if kind == b"M":
            self._moment.append(_floats(data[1:]))
            return True
        if kind != b"J":
            return True
        msg = json.loads(data[1:])
        do = msg.pop("do", "")
        if do == "quit":
            self.close()
            return False
        if do == "open":
            self._open(**msg)
        elif do == "listen":
            self._listen(**msg)
        elif do == "close":
            (self._close_call if msg.get("which") == CALL else self._close_listening)()
            self._tell("closed")
        elif do == "turn_up":
            if self._listening is not None:
                self._listening.mic_gain = float(msg["mic_gain"])
        elif do == "follow":
            self._follow(**msg)
        elif do == "look":
            self._tell("looked", astray=self._listening is not None and self._devices.astray(**msg))
        elif d is None:
            pass
        elif do == "set":
            for name in ("volume", "mic_gain", "max_pitch_hz"):
                if name in msg:
                    setattr(d, name, float(msg[name]))
        elif do in ("drop", "mute"):
            drops = int(msg.pop("drops", 0))
            getattr(d, do)(**msg)
            self._taken, self._drops = 0, drops  # (after it: _piece() reads them in the other order)
        elif do in ("carry_on", "unmute", "stop_now", "judge", "understood", "told", "expect"):
            getattr(d, do)(**msg)
        return True

    def _follow(self, voiceprint: list[float] | None, more: bool, likely: float | None = None) -> None:
        moment, self._moment = np.concatenate(self._moment) if self._moment else None, []
        whom = {"moment": moment, "more": more, "likely": likely,
                "voiceprint": None if voiceprint is None else np.array(voiceprint, dtype=np.float32)}
        if self._duplex is not None:
            self._duplex.follow(**whom)
        else:
            self._whom = whom

    def _open(self, **asked: Any) -> None:
        """A conversation."""
        try:
            self._close_call()
            self._taken = self._drops = 0
            try:
                labels, d = self._open_call(**asked)
            except Exception as e:
                if self._listening is None:
                    raise
                log.info("sound: a conversation can't have the microphone while the wake word listens (%s): the wake "
                         "word lets go of it", e)
                self._close_listening()
                self._event("taken", {}, LISTENING)
                self._devices.forget()
                labels, d = self._open_call(**asked)
        except Exception as e:  # noqa: BLE001 - told to LittleBot, which decides
            self._whom = None
            self._failed(e)
            return
        self._whom = None
        self._opened(labels, d.mic_rate, d.out_rate, d.latencies)

    def _open_call(self, mic: Any, speaker: Any, settings: dict[str, Any], delay: int | None, drift: float,
                   usual_level: float | None, loud: float | None, names: str, volume: float,
                   mic_gain: float) -> tuple[list[str], Duplex]:
        chosen = DuplexSettings(**{**settings, "talk_over": TalkOverSettings(**settings["talk_over"])})
        mic_dev, speaker_dev = self._devices.find(mic, speaker)
        labels = [str(d.get("label") or d["name"]) for d in (mic_dev, speaker_dev)]
        found = " / ".join(labels)
        d = self._kept if self._names == found else None
        if d is None:
            if names != found:  # measured with other devices: start from nothing
                delay, drift, usual_level, loud = None, 0.0, None, None
            if loud is None and self._listening_names == found and self._kept_listening is not None:
                loud = self._kept_listening.loudness.level  # the wake word has just heard them
            d = self._engine(on_piece=self._piece, on_event=self._event, settings=chosen, delay=delay, drift=drift,
                             usual_level=usual_level, loud=loud)
        d.settings = chosen
        d.volume, d.mic_gain = volume, mic_gain
        self._duplex = self._kept = d
        self._names = found
        try:
            if self._whom is not None:
                d.follow(**self._whom)
            d.open(mic_dev, speaker_dev)
        except Exception:
            self._duplex = None
            raise
        return labels, d

    def _listen(self, mic: Any, speaker: Any, delay: int | None, drift: float, loud: float | None, names: str,
                mic_gain: float) -> None:
        try:
            self._close_listening()
            mic_dev, speaker_dev = self._devices.find(mic, speaker)
            monitor = getattr(self._devices, "monitor", None)
            if monitor is None:
                raise AudioDeviceError("what the speaker plays can't be listened to here (no PipeWire)")
            labels = [str(d.get("label") or d["name"]) for d in (mic_dev, speaker_dev)]
            found = " / ".join(labels)
            w = self._kept_listening if self._listening_names == found else None
            if w is None:
                known = names == found
                w = self._listener(on_piece=self._heard, on_event=lambda what, info: self._event(what, info, LISTENING),
                                   delay=delay if known else None, drift=drift if known else 0.0,
                                   loud=loud if known else None)
            w.mic_gain = mic_gain
            self._listening = self._kept_listening = w
            self._listening_names = found
            w.open(mic_dev, monitor, getattr(self._devices, "around_monitor", None))
        except Exception as e:  # noqa: BLE001 - told to LittleBot, which decides
            self._listening = None
            self._failed(e)
            return
        self._opened(labels, w.mic_rate, w.monitor_rate, w.latencies)

    def _opened(self, labels: list[str], mic_rate: int, out_rate: int, latencies: tuple[float, float]) -> None:
        self._tell("opened", mic=labels[0], speaker=labels[1], names=" / ".join(labels), mic_rate=mic_rate,
                   out_rate=out_rate, mic_ms=round(latencies[0] * 1000), speaker_ms=round(latencies[1] * 1000))

    def _failed(self, e: Exception) -> None:
        self._devices.forget()
        self._tell("failed", error=str(e) if isinstance(e, AudioDeviceError) else f"{type(e).__name__}: {e}")

    def close(self) -> None:
        self._close_call()
        self._close_listening()

    def _close_call(self) -> None:
        d, self._duplex = self._duplex, None
        if d is not None:
            d.close()
            self._tell("counts", of=CALL, counts=d.counts())

    def _close_listening(self) -> None:
        w, self._listening = self._listening, None
        if w is not None:
            w.close()
            self._tell("counts", of=LISTENING, counts=w.counts())

    def _heard(self, p: Piece) -> None:
        w = self._listening
        if w is not None:
            self._report(b"L", LISTENING, Report(p, w.mic_at or 0.0, w.monitor_at or 0.0), w)

    def _piece(self, p: Piece) -> None:
        d = self._duplex
        if d is None:
            return
        mouths = []
        while d.mouths and len(mouths) < 16:
            mouths.append(d.mouths.popleft())
        drops, taken = self._drops, self._taken  # first: a voice that arrives now may count twice, but never go missing
        self._report(b"P", CALL, Report(p, d.mic_at or 0.0, d.speaker_at or 0.0, level=d.level, taken=taken,
                                        voice_at=d.voice_heard_at, waiting=d.queued_s, playing=d.voice.playing,
                                        drops=drops, mouths=mouths), d)

    def _report(self, kind: bytes, which: str, r: Report, engine: Any) -> None:
        self._send(kind + pack_report(r))
        self._pieces[which] += 1
        if self._pieces[which] % COUNTS_EVERY == 0:
            self._tell("counts", of=which, counts=engine.counts())

    def _event(self, what: str, info: dict[str, Any], of: str = CALL) -> None:
        samples = info.pop("samples", None)
        body = json.dumps({"what": what, "of": of, "info": info}).encode()
        self._send(b"E" + struct.pack("<I", len(body)) + body + (_pcm(samples) if samples is not None else b""))

    def _tell(self, what: str, **more: Any) -> None:
        self._send(b"J" + json.dumps({"what": what, **more}).encode())


class _Forward(logging.Handler):
    """The process's log lines, written by LittleBot into its own log."""

    def __init__(self, send: Callable[[bytes], None]) -> None:
        super().__init__(logging.INFO)
        self._send = send

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info:
                text += "\n" + logging.Formatter().formatException(record.exc_info)
            self._send(b"J" + json.dumps({"what": "log", "level": record.levelno, "text": text[:4000]}).encode())
        except Exception:  # noqa: BLE001 - never the reason to stop
            pass


def main(argv: list[str], devices: Any = None, engine: Callable[..., Duplex] = Duplex,
         listener: Callable[..., Listening] = Listening) -> int:
    """The process: messages in on the socket, messages out on it, until it closes. ``devices``, ``engine`` and
    ``listener``: for tests."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is for LittleBot; the socket then closes
    sock = socket.socket(fileno=int(argv[1]))
    lock = threading.Lock()

    def send(data: bytes) -> None:
        with lock:
            try:
                sock.send(data, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):  # LittleBot is stuck: this piece is lost
                pass
            except OSError:
                pass  # it is gone: the loop below ends

    logger = logging.getLogger("littlebot")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(_Forward(send))
    for nice in (-11, -5):  # allowed on some systems (group "audio" or "pipewire"); not needed
        try:
            os.setpriority(os.PRIO_PROCESS, 0, nice)
            break
        except OSError:
            continue
    if devices is None:
        from littlebot.audio.raw_devices import RawDevices  # noqa: PLC0415 - loads PortAudio

        devices = RawDevices()
        atexit.register(devices.close)
    host = Host(send, devices, engine, listener)
    while True:
        try:
            data = sock.recv(_MAX)
        except InterruptedError:
            continue
        except OSError:
            data = b""
        if not data:
            host.close()
            return 0
        try:
            if not host.handle(data):
                return 0
        except Exception:  # noqa: BLE001
            log.exception("a command to the sound process failed")


# ---------------------------------------------------------------------------------------------- LittleBot's side
_NOTHING = Report(Piece(np.zeros(0, np.int16), np.zeros(0, np.int16), 0.0, False, False, False, 0.0), 0.0, 0.0)


class _Use:
    """What one of the two, the conversation or the listening between conversations, has open."""

    def __init__(self, which: str) -> None:
        self.which = which
        self.is_open = False
        self.user: Any = None  # whoever opened it last
        self.on_piece: Callable[[Piece], None] = lambda p: None
        self.on_event: Callable[[str, dict[str, Any]], None] = lambda what, info: None
        self.info: dict[str, Any] = {}
        self.counts: dict[str, float] = {}


class DuplexProcess:
    """:class:`Duplex`, somewhere else. ``on_piece`` and ``on_event`` (for the next conversation) are called in a
    thread of its own."""

    def __init__(self, *, on_piece: Callable[[Piece], None], on_event: Callable[[str, dict[str, Any]], None],
                 settings: DuplexSettings | None = None, delay: int | None = None, drift: float = 0.0,
                 usual_level: float | None = None, loud: float | None = None,
                 command: list[str] | None = None) -> None:
        self.on_piece, self.on_event = on_piece, on_event
        self.settings = settings or DuplexSettings(TalkOverSettings())
        self.delay, self.drift, self.usual_level, self.loud = delay, drift, usual_level, loud
        self.names = ""  # of the devices these were measured with
        self._command = command or [sys.executable, "-m", "littlebot.audio.duplex_process"]
        self._sock: socket.socket | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._answer: dict[str, Any] | None = None
        self._answered = threading.Condition()
        self._volume = self._mic_gain = 1.0
        self._asking = threading.Lock()  # one question at a time
        self._uses = {which: _Use(which) for which in (CALL, LISTENING)}
        self._call, self._ears = self._uses[CALL], self._uses[LISTENING]
        self.level = 0.0
        self.voice_heard_at = float("-inf")
        self.mouths: collections.deque[tuple[float, float, str]] = collections.deque(maxlen=64)
        self.mic_at: float | None = None
        self.speaker_at: float | None = None
        self.listened: dict[str, Any] = {}  # what the last listen() measured: "delay", "drift", "loud", "names"
        self.lost = 0  # pieces of the voice the process didn't take
        self._pushed = self._drops = 0  # samples of the voice since the last drop() or mute(), of which so many
        # What the conversation says to the process, in this order: a "stop" must not get lost, nor arrive after the
        # voice that comes next, because the process was too busy to take it for a moment.
        self._outgoing: collections.deque[tuple[str, bytes]] = collections.deque()  # ("voice", "chime" or "word", it)
        self._out_lock = threading.RLock()
        self._reported, self._reported_at = _NOTHING, 0.0  # the latest report
        self._whom: list[bytes] = []  # messages: whom the next conversation is with (follow())

    # ------------------------------------------------------------ the process
    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None and self._sock is not None

    def start(self) -> None:
        """Start the process if it isn't running (about half a second on a Raspberry Pi 5; nothing waits for it)."""
        if self.running:
            return
        self._reap()
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        for s in (ours, theirs):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 18)
        env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONUNBUFFERED": "1"}
        root = str(Path(__file__).resolve().parents[2])
        env["PYTHONPATH"] = os.pathsep.join(p for p in (root, env.get("PYTHONPATH")) if p)
        with theirs:
            self._process = subprocess.Popen(  # noqa: S603 - our own Python and module
                [*self._command, str(theirs.fileno())], pass_fds=[theirs.fileno()], env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self._sock = ours
        threading.Thread(target=self._read, args=(ours,), name="littlebot-sound", daemon=True).start()

    def quit(self) -> None:
        """End the process."""
        if self.running:
            self._post(_order("quit"))
        for use in self._uses.values():  # it was asked to: nobody has to be told
            use.is_open = False
        self._reap()

    def _end_stuck(self) -> None:
        """It doesn't answer: end it, which also closes its devices. The next one starts afresh."""
        log.warning("the sound process is stuck: ending it")
        if self._process is not None:
            self._process.kill()
        self._reap()

    def _reap(self) -> None:
        process, self._process = self._process, None
        sock, self._sock = self._sock, None
        if process is not None:
            try:
                process.wait(timeout=QUIT_TIMEOUT_S if process.poll() is None else 0.1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=QUIT_TIMEOUT_S)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
        self._all_gone()

    def _all_gone(self) -> None:
        """The process ended: tell whoever has something open."""
        for use in self._uses.values():
            was, use.is_open = use.is_open, False
            if was:
                use.on_event("gone", {})

    # ------------------------------------------------------------ like Duplex
    @property
    def is_open(self) -> bool:
        """A conversation has it."""
        return self._call.is_open

    @property
    def listening(self) -> bool:
        """The wake word has it."""
        return self._ears.is_open

    @property
    def info(self) -> dict[str, Any]:
        """The conversation's devices: "mic", "speaker", "names", "mic_rate" ..."""
        return self._call.info

    def open(self, mic: Any, speaker: Any, user: Any = None) -> None:
        """Open the devices (``audio.microphone.device`` and ``audio.speaker.device``) for a conversation. Blocks;
        raises AudioDeviceError when they can't be opened."""
        with self._asking:
            with self._out_lock:
                self._outgoing.clear()
                self._pushed = self._drops = 0
                self._reported = _NOTHING
            asked = {"volume": self._volume, "mic_gain": self._mic_gain}
            first, self._whom = self._whom, []
            self._begin(self._call, user, "open", self.on_piece, self.on_event, first, mic=mic, speaker=speaker,
                        settings=asdict(self.settings), delay=self.delay, drift=self.drift,
                        usual_level=self.usual_level, loud=self.loud, names=self.names, **asked)
            self.names = str(self._call.info.get("names") or "")
            now = {"volume": self._volume, "mic_gain": self._mic_gain}
            if now != asked:  # changed while the devices were being opened
                self._say("set", **now)

    def listen(self, mic: Any, speaker: Any, user: Any, *, on_piece: Callable[[Piece], None],
               on_event: Callable[[str, dict[str, Any]], None], delay: int | None = None, drift: float = 0.0,
               loud: float | None = None, names: str = "", mic_gain: float = 1.0) -> dict[str, Any]:
        """Listen to the microphone without what the speaker plays (littlebot/audio/listening.py). As ``open``; returns
        what :attr:`info` is for a conversation. ``delay``, ``drift`` and ``loud``: measured by an earlier ``listen``
        with the devices ``names`` (:attr:`listened`)."""
        with self._asking:
            self._begin(self._ears, user, "listen", on_piece, on_event, mic=mic, speaker=speaker, delay=delay,
                        drift=drift, loud=loud, names=names, mic_gain=mic_gain)
            return self._ears.info

    def turn_up(self, mic_gain: float) -> None:
        """The microphone's level (``audio.input_gain``) while it listens."""
        if self._ears.is_open:
            self._post(_order("turn_up", mic_gain=mic_gain))

    def astray(self, mic: Any, speaker: Any) -> bool:
        """Whether it listens to other devices than it should, though both are there (after one was unplugged)."""
        with self._asking:
            if not (self._ears.is_open and self.running):
                return False
            self._ask("look", ("looked",), LOOK_TIMEOUT_S, mic=mic, speaker=speaker)
            return bool((self._answer or {}).get("astray"))

    def _begin(self, use: _Use, user: Any, how: str, on_piece: Callable[[Piece], None],
               on_event: Callable[[str, dict[str, Any]], None], first: list[bytes] | None = None, **args: Any) -> None:
        if use.is_open and user is not use.user:
            use.on_event("taken", {})
        use.is_open = False
        self.start()
        use.user, use.counts = user, {}
        self._ask(how, ("opened", "failed"), OPEN_TIMEOUT_S, first, **args)
        if self._answer is None:  # it hangs in a driver, or would open them when nobody wants it any more
            self._end_stuck()
        answer = self._answer or {}
        if answer.get("what") != "opened":
            raise AudioDeviceError(str(answer.get("error") or "the sound process didn't answer"))
        use.info = answer
        use.on_piece, use.on_event = on_piece, on_event
        use.is_open = True

    def close(self, user: Any = None) -> None:
        """Close what ``user`` has open (None: everything)."""
        with self._asking:
            for use in self._uses.values():
                if user is None or user is use.user:
                    self._end(use)

    def _end(self, use: _Use) -> None:
        was, use.is_open = use.is_open, False
        if use is self._call:
            with self._out_lock:
                self._outgoing.clear()
        if was and self.running:
            self._ask("close", ("closed",), CLOSE_TIMEOUT_S, which=use.which)
            if (self._answer or {}).get("what") != "closed":
                self._end_stuck()
        if use is self._call:
            self.mouths.clear()
            self.level = 0.0
            self.mic_at = self.speaker_at = None

    @property
    def volume(self) -> float:
        return self._volume

    @volume.setter
    def volume(self, value: float) -> None:
        if value != self._volume:
            self._volume = float(value)
            self._say("set", volume=self._volume)

    @property
    def mic_gain(self) -> float:
        return self._mic_gain

    @mic_gain.setter
    def mic_gain(self, value: float) -> None:
        if value != self._mic_gain:
            self._mic_gain = float(value)
            self._say("set", mic_gain=self._mic_gain)

    @property
    def max_pitch_hz(self) -> float:
        return self.settings.talk_over.max_pitch_hz

    @max_pitch_hz.setter
    def max_pitch_hz(self, value: float) -> None:
        if value != self.settings.talk_over.max_pitch_hz:
            self.settings.talk_over.max_pitch_hz = float(value)
            self._say("set", max_pitch_hz=float(value))

    @property
    def latencies(self) -> tuple[float, float]:
        return float(self.info.get("mic_ms", 0)) / 1000, float(self.info.get("speaker_ms", 0)) / 1000

    @property
    def mic_rate(self) -> int:
        return int(self.info.get("mic_rate", 0))

    @property
    def out_rate(self) -> int:
        return int(self.info.get("out_rate", 0))

    @property
    def queued_s(self) -> float:
        """Seconds of the voice waiting to be played, those still on their way to the process included."""
        if not self._call.is_open:
            return 0.0
        r, since = self._reported, time.monotonic() - self._reported_at
        if r.drops != self._drops & 0xFF:  # from before the last drop(): nothing of that is left
            return self._pushed / RATE
        played = min(since, HOPS * HOP / EARS_RATE) if r.playing else 0.0
        return max(0.0, r.waiting + (self._pushed - r.taken) / RATE - played)

    @property
    def low(self) -> bool:
        """The voice is about to run out in the middle of what it says."""
        return self._reported.playing and self.queued_s < 0.03

    def counts(self) -> dict[str, float]:
        return dict(self._call.counts)

    def play(self, pcm: np.ndarray) -> None:
        self._hand_over("voice", b"V", pcm)

    def chime(self, pcm: np.ndarray) -> None:
        self._hand_over("chime", b"C", pcm)

    def drop(self) -> None:
        self._forget("drop", "voice")

    def carry_on(self, nobody: bool = False) -> None:
        self._say("carry_on", nobody=nobody)

    def mute(self) -> None:
        self.mouths.clear()
        self._forget("mute", "voice", "chime")

    def unmute(self) -> None:
        self._say("unmute")

    def stop_now(self, at: float, said: str, own: bool = False, highest_hz: float | None = None,
                 sure: bool = False) -> None:
        self._say("stop_now", at=at, said=said, own=own, highest_hz=highest_hz, sure=sure)

    def judge(self, number: int, *, stops: bool, name: str | None = None, why: str = "") -> None:
        self._say("judge", number=number, stops=stops, name=name, why=why)

    def understood(self, level: float | None = None) -> None:
        self._say("understood", level=level)

    def follow(self, moment: np.ndarray | None, voiceprint: np.ndarray | None = None, *, more: bool = False,
               likely: float | None = None) -> None:
        """:meth:`Duplex.follow`; right before :meth:`open`: for the conversation it opens."""
        whom = _whom(moment, voiceprint, more, likely)
        with self._out_lock:
            if not self._call.is_open:
                self._whom = [] if more else whom  # (more of whom? of nobody the next conversation knows)
                return
            self._outgoing.extend(("word", m) for m in whom)
            self._send_on()

    def told(self, theirs: bool) -> None:
        self._say("told", theirs=theirs)

    def expect(self, likely: float) -> None:
        self._say("expect", likely=round(float(likely), 3))

    # ------------------------------------------------------------ what the conversation says, in order
    def _hand_over(self, what: str, kind: bytes, pcm: np.ndarray) -> None:
        if not self._call.is_open:
            return
        with self._out_lock:
            for i in range(0, len(pcm), _AT_ONCE):
                part = pcm[i:i + _AT_ONCE]
                self._outgoing.append((what, kind + _pcm(part)))
                if what == "voice":
                    self._pushed += len(part)
            self._send_on()
            while self._outgoing and sum(len(m) for _, m in self._outgoing) > _WAITING_MAX:
                self._outgoing.popleft()
                self.lost += 1

    def _say(self, do: str, **args: Any) -> None:
        if not self._call.is_open:
            return
        with self._out_lock:
            self._outgoing.append(("word", _order(do, **args)))
            self._send_on()

    def _forget(self, how: str, *what: str) -> None:
        with self._out_lock:
            self._drops += 1
            self._pushed = 0
            waiting = [m for m in self._outgoing if m[0] not in what]
            self._outgoing.clear()
            self._outgoing.extend(waiting)
            self._say(how, drops=self._drops)

    def _send_on(self) -> None:
        """What the process can't take right now waits: every piece of the microphone tries again."""
        with self._out_lock:
            while self._outgoing and self._post(self._outgoing[0][1]):
                self._outgoing.popleft()

    # ------------------------------------------------------------ messages
    def _post(self, data: bytes) -> bool:
        sock = self._sock
        if sock is None:
            return False
        try:
            sock.send(data, socket.MSG_DONTWAIT)
            return True
        except OSError:  # full (it is stuck) or gone
            return False

    def _ask(self, what: str, answers: tuple[str, ...], timeout: float, first: list[bytes] | None = None,
             **args: Any) -> None:
        with self._answered:
            self._answer = None
            self._waiting_for = answers
            deadline = time.monotonic() + timeout
            for message in (*(first or ()), _order(what, **args)):
                while not self._post(message):  # it still has a lot to read
                    if not self.running or time.monotonic() >= deadline:
                        self._answer = {"what": "failed", "error": "the sound process is gone"}
                        return
                    time.sleep(0.01)
            while self._answer is None and self.running:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                self._answered.wait(min(left, 0.5))

    _waiting_for: tuple[str, ...] = ()

    def _read(self, sock: socket.socket) -> None:
        while True:
            try:
                data = sock.recv(_MAX)
            except OSError:
                data = b""
            if not data:
                break
            try:
                self._got(data)
            except Exception:  # noqa: BLE001 - one odd message
                log.debug("a message from the sound process could not be read", exc_info=True)
        with self._answered:
            self._answered.notify_all()
        if sock is self._sock and any(use.is_open for use in self._uses.values()):
            log.warning("the sound process ended by itself")
            self._all_gone()

    def _got(self, data: bytes) -> None:
        kind = data[:1]
        if kind == b"P":
            if self._call.is_open:
                self._report(unpack_report(data, 1))
        elif kind == b"L":
            if self._ears.is_open:
                self._ears.on_piece(unpack_report(data, 1).piece)
        elif kind == b"E":
            n = struct.unpack_from("<I", data, 1)[0]
            msg = json.loads(data[5:5 + n])
            use, what, info = self._uses[msg["of"]], msg["what"], msg["info"]
            if len(data) > 5 + n:
                info["samples"] = _floats(data[5 + n:])
            if what == "taken":
                use.is_open = False
            use.on_event(what, info)
        elif kind == b"J":
            msg = json.loads(data[1:])
            what = msg.get("what")
            if what == "log":
                log.log(int(msg.get("level", logging.INFO)), "%s", msg.get("text", ""))
            elif what == "counts":
                self._count(self._uses[msg["of"]], msg["counts"])
            else:
                with self._answered:
                    if what in self._waiting_for:
                        self._answer = msg
                        self._answered.notify_all()

    def _report(self, r: Report) -> None:
        self.level, self.mic_at, self.speaker_at = r.level, r.mic_at or None, r.speaker_at or None
        self.voice_heard_at = r.voice_at
        self._reported, self._reported_at = r, time.monotonic()
        self.mouths.extend(r.mouths)
        if self._outgoing:
            self._send_on()
        self._call.on_piece(r.piece)

    def _count(self, use: _Use, counts: dict[str, float]) -> None:
        """How it went so far, and what the ears have learned about the devices."""
        use.counts = counts
        delay = int(counts.get("delay", -1))
        drift = float(counts.get("drift_ppm", 0.0)) / 1e6
        loud = float(counts.get("loud", 0.0)) or None
        if use is self._ears:  # a conversation hears its own voice another way: measured by itself
            self.listened = {"delay": delay if delay >= 0 else None, "drift": drift, "loud": loud,
                             "names": str(use.info.get("names", ""))}
            return
        self.delay = delay if delay >= 0 else self.delay
        self.drift = drift
        self.loud = loud or self.loud
        self.usual_level = float(counts.get("usual_level", 0.0)) or self.usual_level


class DuplexHere(Duplex):
    """:class:`DuplexProcess`'s way of asking, in this process: tests, and systems without Unix sockets."""

    def __init__(self, *, devices: Any = None, on_piece: Callable[[Piece], None] = lambda p: None,
                 on_event: Callable[[str, dict[str, Any]], None] = lambda what, info: None, **kw: Any) -> None:
        super().__init__(on_piece=lambda p: self.on_piece(p), on_event=lambda what, info: self.on_event(what, info),
                         **kw)
        self.on_piece, self.on_event = on_piece, on_event
        self._devices = devices
        self.names = ""
        self.info: dict[str, Any] = {}

    def open(self, mic: Any, speaker: Any, user: Any = None) -> None:
        find = self._devices.find if self._devices is not None else _find
        mic_dev, speaker_dev = find(mic, speaker)
        super().open(mic_dev, speaker_dev)
        self.names = f"{mic_dev['name']} / {speaker_dev['name']}"
        self.info = {"mic": mic_dev["name"], "speaker": speaker_dev["name"], "names": self.names}

    def close(self, user: Any = None) -> None:
        super().close()

    def quit(self) -> None:
        self.close()


def _find(mic: Any, speaker: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    from littlebot.audio import devices as dev  # noqa: PLC0415

    return dev.find_device(mic, "input"), dev.find_device(speaker, "output")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
