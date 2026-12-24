"""A live call's sound with LittleBot's own ears: it can talk and listen at the same time.

:class:`LiveAudio` (live_audio.py) shuts the microphone while the voice plays and has to guess, from what an echo
canceller left over, whether somebody wants to interrupt. :class:`FullDuplexAudio` hands both devices to
:class:`~littlebot.audio.duplex.Duplex`, which knows exactly what the speaker plays, takes it out of the microphone
and hears people *through* the voice. For the call it behaves like ``LiveAudio``; what is left to do here is the
part that needs the call:

* somebody cut in: the voice waits. ChatGPT understood them: the rest of the turn they cut into is dropped, until
  the next one starts. No words within ``live_barge_in_false_alarm_ms`` and they stopped: the voice goes on;
* stop words (stop_words.py) hear the microphone without LittleBot's voice, all the time it talks or waits;
* voice recognition may say that it was a child, or somebody who isn't talking with LittleBot;
* what is learned about the devices (how long sound takes from the speaker to the microphone, how loud people
  here talk) is kept for the next call (:class:`EarsMemory`).

The sound itself runs in a process of its own (littlebot/audio/duplex_process.py).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from littlebot.audio import dsp
from littlebot.audio.duplex import FRAME, RATE, DuplexSettings, Piece
from littlebot.audio.ears.echo import RATE as EARS_RATE
from littlebot.audio.ears.talk_over import TalkOverSettings
from littlebot.audio.errors import AudioDeviceError
from littlebot.chatgpt import live_audio as la

log = logging.getLogger("littlebot.chatgpt.live")

VOLUME_EVERY_S = 0.25
WAITING_PIECES = 50  # 1 s of microphone waiting for the call: it is stuck, the oldest goes
SPEAKING_S = 0.3  # the voice counts as speaking until this long after its last sound: a breath between two words


@dataclass
class EarsMemory:
    """What the ears learned about this robot's devices, for the next call (numbers only)."""

    delay: int | None = None
    drift: float = 0.0
    usual_level: float | None = None
    devices: str = ""

    @classmethod
    def from_dict(cls, d: Any) -> EarsMemory:
        try:
            delay = d.get("delay")
            level = d.get("usual_level")
            return cls(delay=int(delay) if delay is not None else None, drift=float(d.get("drift") or 0.0),
                       usual_level=float(level) if level else None, devices=str(d.get("devices") or ""))
        except (AttributeError, TypeError, ValueError):
            return cls()

    def as_dict(self) -> dict[str, Any]:
        return {"delay": self.delay, "drift": self.drift, "usual_level": self.usual_level, "devices": self.devices}


class FullDuplexAudio(la.LiveAudio):
    """See the module docstring. ``engine``: a DuplexProcess (kept between calls) or a Duplex."""

    stop_words_rate = EARS_RATE
    fallback: Callable[[], Any] | None = None  # the sound to use when this one can't be opened

    def __init__(self, engine: Any, *, memory: EarsMemory | None = None,
                 remember: Callable[[EarsMemory], None] | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.engine = engine
        self.memory = memory or EarsMemory()
        self._remember = remember
        self._pieces: list[tuple[np.ndarray, bool]] = []  # (sound, sent: not silence because only the voice talked)
        self._volume_at = float("-inf")
        self._voice_on_at = float("-inf")
        self._gone = False
        self.ducks = 0

    # ------------------------------------------------------------ lifecycle
    def open(self, loop: Any) -> None:
        self._loop = loop
        self._in_event = asyncio.Event()
        self._open_streams(None)

    def reopen(self) -> None:
        self._close_streams()
        self._open_streams(None, retry_s=la.REOPEN_S)

    def _open_streams(self, sd: Any, retry_s: float | None = None) -> None:
        e, m = self.engine, self.memory
        e.settings = self._settings()
        e.delay, e.drift, e.usual_level, e.names = m.delay, m.drift, m.usual_level, m.devices
        e.on_piece, e.on_event = self._from_engine(self._piece), self._from_engine(self._event)
        e.volume, e.mic_gain = self._now_volume(), self._now_gain()
        deadline = time.monotonic() + max(0.0, self.open_retry_s if retry_s is None else retry_s)
        tries = 0
        while True:
            tries += 1
            try:
                e.open(self.mic_spec, self.speaker_spec, self)
                break
            except AudioDeviceError as err:  # busy for a moment, or still coming back after a reset
                if time.monotonic() + la.OPEN_RETRY_STEP_S > deadline:
                    raise
                if tries == 1:
                    log.info("live audio: the speaker or microphone isn't free yet (%s); trying again", err)
                time.sleep(la.OPEN_RETRY_STEP_S)
        self._gone = False
        self._opened_at = self._now()
        self.mic_at = self.speaker_at = None
        self.mic_rate, self.out_rate = e.mic_rate, e.out_rate
        self.device_names = (str(e.info.get("mic", "")), str(e.info.get("speaker", "")))
        self.barge_in_on = self.barge.mode != "off"
        mic_s, speaker_s = e.latencies
        log.info("live audio: mic %s @ %d Hz, speaker %s @ %d Hz%s, latency mic %.0f ms / speaker %.0f ms; %s",
                 self.device_names[0], self.mic_rate, self.device_names[1], self.out_rate,
                 f" (after {tries} tries)" if tries > 1 else "", mic_s * 1000, speaker_s * 1000, self._mode_note())

    def _settings(self) -> DuplexSettings:
        b = self.barge
        over = TalkOverSettings(max_pitch_hz=b.max_pitch_hz)
        return DuplexSettings(over, can_stop=b.mode != "off", always_open=not self.half_duplex)

    def _mode_note(self) -> str:
        if self.barge.mode == "off":
            return "own ears: one at a time (live_barge_in: off)"
        return "own ears: people are heard while it talks, and can stop it"

    def _close_streams(self) -> None:
        e = self.engine
        try:
            e.close(self)
        except Exception:  # noqa: BLE001 - it is closed either way
            log.debug("closing the sound failed", exc_info=True)
        self._keep(e)

    def close(self) -> None:
        super().close()
        self._pieces.clear()

    def _keep(self, e: Any) -> None:
        """Remember what was learned about the devices."""
        counts = e.counts()
        if not counts:
            return
        log.info("live audio: sound of this call: %d gap(s) in the voice (%d ms), %d speaker and %d microphone "
                 "dropout(s), %d block(s) skipped; ears busy %.1f s, echo after %s ms, clocks %.0f ppm apart; "
                 "turned down %d time(s), stopped %d", counts.get("gaps", 0), counts.get("gap_ms", 0),
                 counts.get("underflows", 0), counts.get("overflows", 0), counts.get("late_blocks", 0),
                 counts.get("busy_s", 0.0), round(counts.get("delay", -1) / EARS_RATE * 1000)
                 if counts.get("delay", -1) >= 0 else "?", counts.get("drift_ppm", 0.0), counts.get("ducks", 0),
                 counts.get("holds", 0))
        self.memory = EarsMemory(e.delay, e.drift, counts.get("usual_level") or self.memory.usual_level, e.names)
        if self._remember is not None:
            try:
                self._remember(self.memory)
            except Exception:  # noqa: BLE001 - next time it is measured again
                log.debug("remembering the ears' measurements failed", exc_info=True)

    def stalled(self) -> str | None:
        if self._gone:
            return "speaker"
        self.mic_at, self.speaker_at = self.engine.mic_at, self.engine.speaker_at
        return super().stalled()

    # ------------------------------------------------------------ from the engine
    def _from_engine(self, handle: Callable[..., None]) -> Callable[..., None]:
        """``handle`` in the event loop, whichever thread the engine calls from."""
        def call(*args: Any) -> None:
            loop = self._loop
            if loop is None:
                return
            if asyncio._get_running_loop() is loop:  # noqa: SLF001 - None in any other thread
                handle(*args)
                return
            try:
                loop.call_soon_threadsafe(handle, *args)
            except RuntimeError:  # the loop is closed
                pass
        return call

    def _piece(self, p: Piece) -> None:
        now = self._now()
        self.mic_level = p.level
        self.level = self.engine.level
        self.peak_in = max(self.peak_in, p.level)
        if p.voice_on:
            self._voice_on_at = now
        if p.talking:
            self._user_loud_at = now
        self._pieces.append((p.send, p.sent))
        if len(self._pieces) > WAITING_PIECES:
            del self._pieces[0]
        if self._in_event is not None:
            self._in_event.set()
        self._listen_for_stop(p, now)
        if self._bstate == la._HELD:  # noqa: SLF001
            self._check_held(now)
        if now - self._volume_at >= VOLUME_EVERY_S:
            self._volume_at = now
            self.engine.volume, self.engine.mic_gain = self._now_volume(), self._now_gain()

    def _event(self, what: str, info: dict[str, Any]) -> None:
        now = self._now()
        if what == "ducked":
            self.ducks += 1
            log.debug("live voice: somebody may be talking: the voice is turned down")
        elif what == "interrupted":
            self._cut_in(now, info)
        elif what == "stopped":
            self._stopped(info)
        elif what == "unheard":
            log.info("live voice: heard '%s' while the voice talked, but nobody was talking then: it carried on",
                     info.get("said"))
        elif what == "who":
            self._who(int(info["number"]), info["samples"])
        elif what == "mistaken" and self._bstate == la._HELD:  # noqa: SLF001
            self._carry_on(str(info.get("why") or "voice recognition"))
        elif what == "deaf":
            log.warning("live voice: LittleBot's ears stopped working; one at a time from here on")
        elif what == "gone":
            self._gone = True  # stalled() says so, and the call opens the sound again

    # ------------------------------------------------------------ somebody cuts in
    def _cut_in(self, now: float, info: dict[str, Any]) -> None:
        self._bstate, self._barge_at = la._HELD, now  # noqa: SLF001
        self._await_final = True
        self._user_final = False
        self._user_loud_at = now
        self._mouth = (0.0, "closed")
        self.barge_ins += 1
        name = info.get("name")
        said = str(info.get("said") or "")
        log.info("live voice: interrupted%s after %.2f s (%.2f s of speech, pitch %d Hz%s)",
                 f" by '{said}'" if said else "", info.get("after_s", 0.0), info.get("speech_s", 0.0),
                 info.get("pitch_hz", 0), f", voice {name}" if name else "")
        self._notify("interrupted", {"speech_s": info.get("after_s", 0.0), "pitch_hz": info.get("pitch_hz", 0),
                                     "voice": name})

    def _listen_for_stop(self, p: Piece, now: float) -> None:
        words = self._stop_words
        if words is None:
            return
        if p.voice_on or self._bstate == la._HELD:  # noqa: SLF001
            words.push(p.room, p.at)
        else:
            words.quiet()
        hit = words.take()
        if hit is None or not self.barge_in_on or self._bstate == la._DROPPING:  # noqa: SLF001
            return
        said, at = hit
        self.engine.stop_now(at, said, self._said_it_itself(said))

    def _stopped(self, info: dict[str, Any]) -> None:
        """A stop word somebody really said: no waiting for ChatGPT's caption of so short a word."""
        said = str(info.get("said") or "stop")
        if info.get("young") and (said in la.VOICE_FILLERS or info.get("pitch_hz", 0) > la.STOP_MAX_PITCH_HZ):
            log.info("live voice: heard '%s', but it sounded like a small child (%d Hz): it carried on", said,
                     info.get("pitch_hz", 0))
            self._carry_on("a small child")
            return
        self._notify("stop_word", {"said": said})

    def _who(self, number: int, samples: np.ndarray) -> None:
        if self._identify is None:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._ask_who(number, samples))
        except RuntimeError:
            return
        self._id_tasks.add(task)
        task.add_done_callback(self._id_tasks.discard)

    async def _ask_who(self, number: int, samples: np.ndarray) -> None:
        try:
            match = await asyncio.wait_for(self._identify(samples, EARS_RATE), la.ID_TIMEOUT_S)  # type: ignore[misc]
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - optional: the ears decide alone
            log.debug("voice recognition for barge-in failed", exc_info=True)
            return
        if match is None:
            return
        name = str(getattr(match, "name", "") or "") or None
        if getattr(match, "is_child", False):
            self.engine.judge(number, stops=False, name=name, why="voice recognition says it was a child")
            return
        partner, who = self._partner(), getattr(match, "person_id", None)
        if partner is not None and who is not None and who != partner:
            self.engine.judge(number, stops=False, name=name, why=f"voice recognition says it was "
                              f"{name or 'someone else'}, not who it is talking with")
            return
        self.engine.judge(number, stops=True, name=name)

    def _carry_on(self, reason: str, nobody: bool = False) -> None:
        if self._bstate != la._HELD:  # noqa: SLF001
            return
        self._bstate, self._await_final = la._WATCH, False  # noqa: SLF001
        self.engine.carry_on(nobody=nobody)
        self.false_alarms += 1
        log.info("live voice: false alarm (%s), the voice carried on", reason)
        self._notify("carried_on", {"reason": reason})

    def barge_in_heard(self, text: str, final: bool) -> str | None:
        if final and text.strip():
            self.engine.understood()  # they talk about this loud when they mean LittleBot
        return super().barge_in_heard(text, final)

    def _confirm(self) -> None:
        now = self._now()
        self._bstate, self._drop_at = la._DROPPING, now  # noqa: SLF001
        self._quiet_since = None
        self.engine.drop()
        log.info("live voice: ChatGPT heard them %d ms after they cut in; the rest of that turn is dropped",
                 int((now - self._barge_at) * 1000))
        self._notify("heard", {})

    def drop_voice(self) -> None:
        self.engine.drop()
        self._bstate, self._await_final = la._WATCH, False  # noqa: SLF001

    # ------------------------------------------------------------ microphone
    async def read_frame(self) -> np.ndarray:
        while not self._pieces:
            assert self._in_event is not None
            self._in_event.clear()
            await self._in_event.wait()
        pcm, sent = self._pieces.pop(0)
        self.frames_in += 1  # counted here, where the call takes them: live.py sees by it that nothing is sent any more
        self.frames_gated += not sent
        return pcm

    # ------------------------------------------------------------ speaker
    @property
    def speaking(self) -> bool:
        return self._bstate == la._WATCH and self._now() - self._voice_on_at < SPEAKING_S  # noqa: SLF001

    @property
    def voice_low(self) -> bool:
        """The voice is about to run out: a lost packet is better filled in now than waited for."""
        return bool(self.engine.low)

    @property
    def mic_open(self) -> bool:
        return True

    @property
    def mouth(self) -> tuple[float, str]:
        now = self._now() + la.MOUTH_LEAD_S
        q = self.engine.mouths
        while q and q[0][0] <= now:
            _, level, shape = q.popleft()
            self._mouth = (level, shape)
        return self._mouth

    def mute(self) -> None:
        self._muted = True
        self._mouth = (0.0, "closed")
        self.engine.mute()

    def play_thinking(self) -> bool:
        if self._muted or self._bstate != la._WATCH or self.speaking:  # noqa: SLF001
            return False
        self.engine.chime(la._thinking_sound(RATE))  # noqa: SLF001
        return True

    def play_pcm(self, pcm: np.ndarray) -> None:
        """The next stretch of the voice (mono float32 at 48 kHz)."""
        if self._muted:
            return
        self.frames_out += 1
        if not (self._bstate == la._DROPPING and self._dropping(pcm)):  # noqa: SLF001
            self.engine.play(pcm)
        self._frame_at = self._now()

    def play_frame(self, frame: Any) -> None:
        """A decoded frame of the voice (aiortc's own path, when the packets can't be taken directly)."""
        pcm = dsp.as_mono_float(frame.to_ndarray().reshape(-1, len(frame.layout.channels)))
        rate = int(frame.sample_rate or RATE)
        self.play_pcm(pcm if rate == RATE else dsp.resample(pcm, rate, RATE))

    def _now_volume(self) -> float:
        try:
            return max(0.0, min(1.0, float(self._volume())))
        except Exception:  # noqa: BLE001
            return self.engine.volume

    def _now_gain(self) -> float:
        try:
            return max(0.0, min(4.0, float(self._mic_gain())))
        except Exception:  # noqa: BLE001
            return 1.0


__all__ = ["EarsMemory", "FullDuplexAudio", "FRAME", "RATE"]
