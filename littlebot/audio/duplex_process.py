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
If the process dies, the owner is told (event "gone") and opens the sound again, which starts a new one. It has
one user at a time (``open`` for a conversation, ``listen`` for everything else): whoever opens it takes it over (the
one before is told: event "taken"), and only that one can close it.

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
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from littlebot.audio.duplex import FRAME, HOPS, RATE, Duplex, DuplexSettings, Piece
from littlebot.audio.ears.echo import HOP
from littlebot.audio.ears.talk_over import TalkOverSettings
from littlebot.audio.ears.words import KINDS
from littlebot.audio.errors import AudioDeviceError
from littlebot.audio.listening import Listening

log = logging.getLogger("littlebot.audio.duplex")

OPEN_TIMEOUT_S = 20.0  # looking for the devices again and waiting for one that is still busy included
CLOSE_TIMEOUT_S = 3.0
QUIT_TIMEOUT_S = 2.0
COUNTS_EVERY = 50  # pieces (1 s)
_MAX = 1 << 16
# heard at, mic block at, speaker block at, mic level, voice level, voice waiting (s), flags, mouths
_PIECE = struct.Struct("<dddfffBB")
_MOUTH = struct.Struct("<df8s")
_WORDS = struct.Struct(f"<{len(KINDS)}f")
_SENT, _VOICE_ON, _TALKING, _HAS_WORDS = 1, 2, 4, 8


# ---------------------------------------------------------------------------------------------- messages
@dataclass(slots=True)
class Report:
    """What comes with every piece of the microphone."""

    piece: Piece
    mic_at: float  # the latest block from the microphone, and the speaker's latest question for one
    speaker_at: float
    level: float  # the voice's loudness now
    waiting: float  # seconds of the voice waiting to be played (-1: it isn't talking)
    mouths: list[tuple[float, float, str]]


def pack_report(r: Report) -> bytes:
    p, mouths = r.piece, r.mouths
    flags = _SENT * p.sent | _VOICE_ON * p.voice_on | _TALKING * p.talking | _HAS_WORDS * (p.words is not None)
    head = _PIECE.pack(p.at, r.mic_at, r.speaker_at, p.level, r.level, r.waiting, flags, len(mouths))
    lips = b"".join(_MOUTH.pack(at, lvl, shape.encode()[:8]) for at, lvl, shape in mouths)
    words = _WORDS.pack(*map(float, p.words)) if p.words is not None else b""
    send = p.send.astype("<i2").tobytes() if p.sent else b""  # silence is not worth copying
    return b"".join((b"P", head, lips, words, p.room.astype("<i2").tobytes(), send))


def unpack_report(data: bytes, frame: int = FRAME, room: int = HOPS * HOP) -> Report:
    at, mic_at, speaker_at, mic, level, waiting, flags, n = _PIECE.unpack_from(data, 1)
    pos = 1 + _PIECE.size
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
    send = np.zeros(frame, np.int16)
    if sent:
        send = np.frombuffer(data, dtype="<i2", count=frame, offset=pos).astype(np.int16)
    piece = Piece(send=send, room=heard, at=at, sent=sent, voice_on=bool(flags & _VOICE_ON),
                  talking=bool(flags & _TALKING), level=mic, words=words)
    return Report(piece, mic_at, speaker_at, level, waiting, mouths)


def _pcm(pcm: np.ndarray) -> bytes:
    return np.clip(np.rint(np.asarray(pcm, dtype=np.float32) * 32767.0), -32768, 32767).astype("<i2").tobytes()


def _floats(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


# ---------------------------------------------------------------------------------------------- the process's side
class Host:
    """Runs a :class:`Duplex` for the messages it is given. ``devices``: a raw_devices.RawDevices."""

    def __init__(self, send: Callable[[bytes], None], devices: Any, engine: Callable[..., Duplex] = Duplex,
                 listener: Callable[..., Listening] = Listening) -> None:
        self._send, self._devices, self._engine, self._listener = send, devices, engine, listener
        self._duplex: Duplex | None = None  # while the devices are open
        self._kept: Duplex | None = None  # between conversations: the ears know these devices already
        self._names = ""  # which
        self._listening: Listening | None = None  # while it is open
        self._kept_listening: Listening | None = None
        self._listening_names = ""
        self._pieces = 0

    def handle(self, data: bytes) -> bool:
        """One message; False: the process should end."""
        kind = data[:1]
        d = self._duplex
        if kind == b"V":
            if d is not None:
                d.play(_floats(data[1:]))
            return True
        if kind == b"C":
            if d is not None:
                d.chime(_floats(data[1:]))
            return True
        if kind != b"J":
            return True
        msg = json.loads(data[1:])
        do = msg.pop("do", "")
        if do == "quit":
            self._close()
            return False
        if do == "open":
            self._open(**msg)
        elif do == "listen":
            self._listen(**msg)
        elif do == "close":
            self._close()
            self._tell("closed")
        elif d is None:
            pass
        elif do == "set":
            d.volume = float(msg.get("volume", d.volume))
            d.mic_gain = float(msg.get("mic_gain", d.mic_gain))
        elif do in ("drop", "carry_on", "mute", "stop_now", "judge", "understood"):
            getattr(d, do)(**msg)
        return True

    def _open(self, mic: Any, speaker: Any, settings: dict[str, Any], delay: int | None, drift: float,
              usual_level: float | None, names: str, volume: float, mic_gain: float) -> None:
        try:
            self._close()
            chosen = DuplexSettings(**{**settings, "talk_over": TalkOverSettings(**settings["talk_over"])})
            mic_dev, speaker_dev = self._devices.find(mic, speaker)
            labels = [str(d.get("label") or d["name"]) for d in (mic_dev, speaker_dev)]
            found = " / ".join(labels)
            d = self._kept if self._names == found else None
            if d is None:
                if names != found:  # measured with other devices: start from nothing
                    delay, drift, usual_level = None, 0.0, None
                d = self._engine(on_piece=self._piece, on_event=self._event, settings=chosen, delay=delay,
                                 drift=drift, usual_level=usual_level)
            d.settings = chosen
            d.volume, d.mic_gain = volume, mic_gain
            self._duplex = self._kept = d
            self._names = found
            d.open(mic_dev, speaker_dev)
        except Exception as e:  # noqa: BLE001 - told to LittleBot, which decides
            self._duplex = None
            self._devices.forget()
            self._tell("failed", error=f"{type(e).__name__}: {e}" if not isinstance(e, AudioDeviceError) else str(e))
            return
        mic_s, speaker_s = d.latencies
        self._tell("opened", mic=labels[0], speaker=labels[1], names=found, mic_rate=d.mic_rate,
                   out_rate=d.out_rate, mic_ms=round(mic_s * 1000), speaker_ms=round(speaker_s * 1000))

    def _listen(self, mic: Any, speaker: Any, delay: int | None, drift: float, names: str) -> None:
        try:
            self._close()
            mic_dev, speaker_dev = self._devices.find(mic, speaker)
            monitor = getattr(self._devices, "monitor", None)
            if monitor is None:
                raise AudioDeviceError("what the speaker plays can't be listened to here (no PipeWire)")
            labels = [str(d.get("label") or d["name"]) for d in (mic_dev, speaker_dev)]
            found = " / ".join(labels)
            w = self._kept_listening if self._listening_names == found else None
            if w is None:
                w = self._listener(on_piece=self._heard, on_event=self._event,
                                   delay=delay if names == found else None, drift=drift if names == found else 0.0)
            self._listening = self._kept_listening = w
            self._listening_names = found
            w.open(mic_dev, monitor, getattr(self._devices, "around_monitor", None))
        except Exception as e:  # noqa: BLE001 - told to LittleBot, which decides
            self._listening = None
            self._devices.forget()
            self._tell("failed", error=f"{type(e).__name__}: {e}" if not isinstance(e, AudioDeviceError) else str(e))
            return
        mic_s, monitor_s = w.latencies
        self._tell("opened", mic=labels[0], speaker=labels[1], names=found, mic_rate=w.mic_rate,
                   out_rate=w.monitor_rate, mic_ms=round(mic_s * 1000), speaker_ms=round(monitor_s * 1000))

    def _close(self) -> None:
        d, self._duplex = self._duplex, None
        w, self._listening = self._listening, None
        for engine in (d, w):
            if engine is not None:
                engine.close()
                self._tell("counts", counts=engine.counts())

    def _heard(self, p: Piece) -> None:
        w = self._listening
        if w is None:
            return
        self._send(pack_report(Report(p, w.mic_at or 0.0, w.monitor_at or 0.0, 0.0, -1.0, [])))
        self._pieces += 1
        if self._pieces % COUNTS_EVERY == 0:
            self._tell("counts", counts=w.counts())

    def _piece(self, p: Piece) -> None:
        d = self._duplex
        if d is None:
            return
        mouths = []
        while d.mouths and len(mouths) < 16:
            mouths.append(d.mouths.popleft())
        waiting = d.voice.queued_s if d.voice.playing else -1.0
        self._send(pack_report(Report(p, d.mic_at or 0.0, d.speaker_at or 0.0, d.level, waiting, mouths)))
        self._pieces += 1
        if self._pieces % COUNTS_EVERY == 0:
            self._tell("counts", counts=d.counts())

    def _event(self, what: str, info: dict[str, Any]) -> None:
        samples = info.pop("samples", None)
        body = json.dumps({"what": what, "info": info}).encode()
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
            host._close()  # noqa: SLF001
            return 0
        try:
            if not host.handle(data):
                return 0
        except Exception:  # noqa: BLE001
            log.exception("a command to the sound process failed")


# ---------------------------------------------------------------------------------------------- LittleBot's side
class DuplexProcess:
    """:class:`Duplex`, somewhere else. ``on_piece`` and ``on_event`` are called in a thread of its own."""

    def __init__(self, *, on_piece: Callable[[Piece], None], on_event: Callable[[str, dict[str, Any]], None],
                 settings: DuplexSettings | None = None, delay: int | None = None, drift: float = 0.0,
                 usual_level: float | None = None, command: list[str] | None = None) -> None:
        self.on_piece, self.on_event = on_piece, on_event  # for the next conversation
        self._pieces_to, self._events = on_piece, on_event  # of whoever has it open
        self.settings = settings or DuplexSettings(TalkOverSettings())
        self.delay, self.drift, self.usual_level = delay, drift, usual_level
        self.names = ""  # of the devices these were measured with
        self._command = command or [sys.executable, "-m", "littlebot.audio.duplex_process"]
        self._sock: socket.socket | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._answer: dict[str, Any] | None = None
        self._answered = threading.Condition()
        self._volume = self._mic_gain = 1.0
        self._asking = threading.Lock()  # one question at a time
        self.user: Any = None  # whoever opened it last
        self.is_open = False
        self.level = 0.0
        self.mouths: collections.deque[tuple[float, float, str]] = collections.deque(maxlen=64)
        self.mic_at: float | None = None
        self.speaker_at: float | None = None
        self.info: dict[str, Any] = {}
        self._counts: dict[str, float] = {}
        self._waiting, self._waiting_at = -1.0, 0.0  # the voice's reserve in the process, and when it said so
        self.lost = 0  # pieces of the voice the process didn't take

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
            self._do("quit")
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
        self.is_open = False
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

    # ------------------------------------------------------------ like Duplex
    def open(self, mic: Any, speaker: Any, user: Any = None) -> None:
        """Open the devices (``audio.microphone.device`` and ``audio.speaker.device``) for a conversation. Blocks;
        raises AudioDeviceError when they can't be opened."""
        self._begin(user, "open", self.on_piece, self.on_event, mic=mic, speaker=speaker,
                    settings=asdict(self.settings), delay=self.delay, drift=self.drift, usual_level=self.usual_level,
                    names=self.names, volume=self._volume, mic_gain=self._mic_gain)

    def listen(self, mic: Any, speaker: Any, user: Any, *, on_piece: Callable[[Piece], None],
               on_event: Callable[[str, dict[str, Any]], None], delay: int | None = None, drift: float = 0.0,
               names: str = "") -> None:
        """Listen to the microphone without what the speaker plays (littlebot/audio/listening.py). As ``open``;
        ``delay`` and ``drift``: measured by an earlier ``listen`` with the devices ``names`` (:attr:`listened`)."""
        self._begin(user, "listen", on_piece, on_event, mic=mic, speaker=speaker, delay=delay, drift=drift,
                    names=names)

    def _begin(self, user: Any, how: str, on_piece: Callable[[Piece], None],
               on_event: Callable[[str, dict[str, Any]], None], **args: Any) -> None:
        with self._asking:
            if self.is_open and user is not self.user:
                self._events("taken", {})
            self.is_open = False
            self.start()
            self.user = user
            self._counts = {}
            self._ask(how, ("opened", "failed"), OPEN_TIMEOUT_S, **args)
            if self._answer is None:  # it hangs in a driver, or would open them when nobody wants it any more
                self._end_stuck()
            answer = self._answer or {}
            if answer.get("what") != "opened":
                raise AudioDeviceError(str(answer.get("error") or "the sound process didn't answer"))
            self.info = answer
            if how == "open":
                self.names = str(answer.get("names") or "")
            self._waiting = -1.0
            self._pieces_to, self._events = on_piece, on_event
            self.is_open = True

    listened: dict[str, Any] = {}  # what the last listen() measured: "delay", "drift", "names"

    def close(self, user: Any = None) -> None:
        """``user``: does nothing unless this one opened it last."""
        with self._asking:
            if user is not None and user is not self.user:
                return
            self.is_open = False
            if self.running:
                self._ask("close", ("closed",), CLOSE_TIMEOUT_S)
                if (self._answer or {}).get("what") != "closed":
                    self._end_stuck()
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
            self._do("set", volume=self._volume)

    @property
    def mic_gain(self) -> float:
        return self._mic_gain

    @mic_gain.setter
    def mic_gain(self, value: float) -> None:
        if value != self._mic_gain:
            self._mic_gain = float(value)
            self._do("set", mic_gain=self._mic_gain)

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
    def low(self) -> bool:
        """The voice is about to run out in the middle of what it says."""
        return self._waiting >= 0.0 and self._waiting - (time.monotonic() - self._waiting_at) < 0.03

    def counts(self) -> dict[str, float]:
        return dict(self._counts)

    def play(self, pcm: np.ndarray) -> None:
        if not self._post(b"V" + _pcm(pcm)):
            self.lost += 1
        elif self._waiting >= 0.0:
            self._waiting += len(pcm) / RATE

    def chime(self, pcm: np.ndarray) -> None:
        self._post(b"C" + _pcm(pcm))

    def drop(self) -> None:
        self._do("drop")

    def carry_on(self, nobody: bool = False) -> None:
        self._do("carry_on", nobody=nobody)

    def mute(self) -> None:
        self.mouths.clear()
        self._do("mute")

    def stop_now(self, at: float, said: str, own: bool = False) -> None:
        self._do("stop_now", at=at, said=said, own=own)

    def judge(self, number: int, *, stops: bool, name: str | None = None, why: str = "") -> None:
        self._do("judge", number=number, stops=stops, name=name, why=why)

    def understood(self, level: float | None = None) -> None:
        self._do("understood", level=level)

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

    def _do(self, what: str, **args: Any) -> bool:
        return self._post(b"J" + json.dumps({"do": what, **args}).encode())

    def _ask(self, what: str, answers: tuple[str, ...], timeout: float, **args: Any) -> None:
        with self._answered:
            self._answer = None
            self._waiting_for = answers
            if not self._do(what, **args):
                self._answer = {"what": "failed", "error": "the sound process is gone"}
                return
            deadline = time.monotonic() + timeout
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
        if sock is self._sock and self.is_open:
            self.is_open = False
            log.warning("the sound process ended by itself")
            self._events("gone", {})

    def _got(self, data: bytes) -> None:
        kind = data[:1]
        if kind == b"P":
            if not self.is_open:
                return
            r = unpack_report(data)
            self.level, self.mic_at, self.speaker_at = r.level, r.mic_at or None, r.speaker_at or None
            self._waiting, self._waiting_at = r.waiting, time.monotonic()
            self.mouths.extend(r.mouths)
            self._pieces_to(r.piece)
        elif kind == b"E":
            n = struct.unpack_from("<I", data, 1)[0]
            msg = json.loads(data[5:5 + n])
            info = msg["info"]
            if len(data) > 5 + n:
                info["samples"] = _floats(data[5 + n:])
            self._events(msg["what"], info)
        elif kind == b"J":
            msg = json.loads(data[1:])
            what = msg.get("what")
            if what == "log":
                log.log(int(msg.get("level", logging.INFO)), "%s", msg.get("text", ""))
            elif what == "counts":
                self._counts = msg["counts"]
                delay = int(self._counts.get("delay", -1))
                if "holds" not in self._counts:  # measured while listening: not what a conversation starts with
                    self.listened = {"delay": delay if delay >= 0 else None, "names": str(self.info.get("names", "")),
                                     "drift": float(self._counts.get("drift_ppm", 0.0)) / 1e6}
                    return
                self.delay = delay if delay >= 0 else self.delay
                self.drift = float(self._counts.get("drift_ppm", 0.0)) / 1e6
                self.usual_level = float(self._counts.get("usual_level", 0.0)) or self.usual_level
            else:
                with self._answered:
                    if what in self._waiting_for:
                        self._answer = msg
                        self._answered.notify_all()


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
