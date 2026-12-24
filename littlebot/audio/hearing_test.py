"""Does LittleBot hear you while it talks? A test of about a minute, with an answer in plain words.

"It doesn't always hear me" can have many causes: a loud speaker right next to the microphone, a microphone that
faces the wall, a sound card that isn't the one LittleBot thinks. This finds out which, with LittleBot's own ears
(littlebot/audio/duplex.py) on the real microphone and speaker, exactly as in a live conversation but without one:

1. *Quiet*: how loud the room is.
2. *LittleBot talks alone*: how loud its voice arrives at its own microphone, how much of it its ears take out, how
   late it arrives, and whether it ever thinks that somebody is talking.
3. *You talk over it*, three times: whether its voice stops, how soon, and how loud you are next to it.

Run it on the dashboard (Audio & devices; :class:`HearingTests` borrows the microphone and speaker for it as live voice
does) or, with LittleBot stopped, with ``scripts/check_hearing.py``. Nothing is recorded: only levels and times are kept.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import numpy as np

from littlebot.audio import dsp
from littlebot.audio.duplex import FRAME, RATE, DuplexSettings, Piece
from littlebot.audio.ears.talk_over import TalkOverSettings
from littlebot.audio.errors import AudioDeviceError
from littlebot.core.arbiter import Priority, Resource
from littlebot.core.events import Topics

log = logging.getLogger("littlebot.audio.hearing_test")

QUIET_S = 2.5
ALONE_S = 9.0
LEARN_S = 3.0  # of ALONE_S: its ears get to know the room; not measured
TRIES = 3
TRY_S = 8.0  # they have this long to say something
AFTER_S = 1.5  # after they stopped it: time to finish their sentence
BETWEEN_S = 0.8
FRAME_S = FRAME / RATE
AHEAD_S = 0.12  # the voice is handed over this much ahead, like one that arrives over the internet
VOICE_LEVEL = 0.1  # RMS
SILENT_DB = -58.0  # LittleBot's voice this quiet at its own microphone: its speaker isn't heard at all
LOW_PITCH_HZ = 240.0  # grown-ups talk up to about here
LINES = 15  # of its recorded voice at most
SET = ".venv/bin/python scripts/set_config.py"
LAST = "audio.hearing_test"  # setting: the last result (numbers and advice, no sound)


def test_voice(store: Any = None, seconds: float = 30.0) -> tuple[np.ndarray, str]:
    """Somebody talking without a break (mono, 48 kHz), and who: LittleBot's own recorded lines when there are
    enough of them, else a person reading (LibriSpeech, CC BY 4.0: docs/EARS.md)."""
    clips: list[np.ndarray] = []
    if store is not None:
        try:
            for entry in list(store.entries().values())[:LINES]:
                clip = store.get(str(entry.get("text") or ""))
                if clip is not None:
                    clips.append(dsp.resample(clip[0], clip[1], RATE))
        except Exception:  # noqa: BLE001 - the reader will do
            log.debug("the recorded voice lines can't be used", exc_info=True)
    who = "its own recorded voice"
    if sum(len(c) for c in clips) < 6 * RATE:
        packed = np.load(Path(__file__).with_name("ears") / "test_voice.npz")["reader"].astype(np.float32)
        x = np.sign(packed) * (np.power(256.0, np.abs(packed) / 127.0) - 1.0) / 255.0  # 8-bit mu-law
        clips, who = [dsp.resample(x.astype(np.float32), 16000, RATE)], "a person reading"
    gap = np.zeros(round(0.15 * RATE), dtype=np.float32)
    one = np.concatenate([p for c in clips for p in (_levelled(c), gap)])
    return np.tile(one, math.ceil(seconds * RATE / len(one)))[:round(seconds * RATE)].astype(np.float32), who


test_voice.__test__ = False  # type: ignore[attr-defined] - not one of pytest's


def _levelled(x: np.ndarray) -> np.ndarray:
    return np.clip(x * (VOICE_LEVEL / max(1e-4, float(np.sqrt(np.mean(np.square(x)))))), -0.9, 0.9)


def _db(level: float) -> float:
    return 20.0 * math.log10(max(level, 1e-5))


@dataclass
class Try:
    """One time talking over LittleBot."""

    heard: bool
    after_s: float = 0.0  # from their first sound until the voice stopped
    level_db: float = 0.0  # how loud they were
    turned_down: bool = False  # it noticed something, but wasn't sure


@dataclass
class Result:
    ok: bool = False
    error: str = ""  # why there is no result
    room_db: float = 0.0  # everything relative to the loudest the microphone can give
    voice_db: float = 0.0  # LittleBot's voice at its own microphone
    left_db: float = 0.0  # what is left of it
    delay_ms: int | None = None
    mistakes: int = 0  # its voice stopped although nobody talked
    turned_down: int = 0
    tries: list[Try] = field(default_factory=list)
    devices: str = ""
    voice: str = ""
    settings: list[str] = field(default_factory=list)  # what in_the_way() found

    @property
    def removed_db(self) -> float:
        return max(0.0, self.voice_db - self.left_db)

    def summary(self) -> tuple[str, list[str], list[str]]:
        """("good" | "fair" | "poor" | "failed", what was found, what could help), in plain words."""
        if self.error:
            return "failed", [self.error], []
        found, tips = [], []
        if self.voice_db < SILENT_DB or self.voice_db < self.room_db + 3.0:
            found.append("LittleBot's own voice hardly reached its microphone: the speaker was silent, very quiet or far "
                         "away.")
            tips.append("Turn LittleBot's volume up and check the speaker (dashboard: Audio & devices, Test speaker).")
        else:
            how = "very well" if self.removed_db >= 35 else "well" if self.removed_db >= 22 else "only partly"
            late = f", {self.delay_ms} ms after it is played" if self.delay_ms is not None else ""
            found.append(f"Its own voice reaches the microphone{late}; its ears take it out {how} "
                         f"({self.removed_db:.0f} dB).")
            if self.removed_db < 22:
                tips.append("Sound that echoes or crackles is hard to take out: turn the volume down a little, and keep the "
                            "speaker from touching or facing the microphone.")
        if self.mistakes:
            found.append(f"It stopped {_times(self.mistakes)} although nobody talked over it.")
        hits = [t for t in self.tries if t.heard]
        if self.tries:
            found.append(f"You talked over it {_times(len(self.tries))}: it heard you {_times(len(hits))}" + (
                f", {statistics.median(t.after_s for t in hits):.1f} s after you began." if hits else "."))
        if hits and self.voice_db >= SILENT_DB:
            you = statistics.median(t.level_db for t in hits) - self.voice_db
            found.append(f"At its microphone you were {abs(you):.0f} dB " + (
                "louder than" if you >= 0 else "quieter than") + " its own voice.")
            if you < -10:
                tips.append("Its own voice is much louder than you at its microphone: turn its volume down a little, or "
                            "point the microphone away from the speaker and towards where you usually are.")
        missed = len(self.tries) - len(hits)
        if missed:
            if any(t.turned_down for t in self.tries if not t.heard):
                tips.append("It noticed you but wasn't sure: say it a little longer or louder (\"LittleBot, stop\").")
            else:
                tips.append("Check that the microphone isn't covered and faces the room, not a wall.")
        if self.room_db > -42:
            found.append(f"The room itself is loud ({self.room_db:.0f} dB).")
            tips.append("Something noisy is near the microphone (a fan, an air conditioner?).")
        share = len(hits) / len(self.tries) if self.tries else 1.0
        verdict = "good" if share == 1.0 and not self.mistakes and self.removed_db >= 22 else \
            "poor" if share < 0.5 or self.mistakes > 2 else "fair"
        if self.voice_db < SILENT_DB:
            verdict = "poor"
        return verdict, found, tips + self.settings

    def as_dict(self) -> dict[str, Any]:
        verdict, found, tips = self.summary()
        return {"ok": self.ok, "verdict": verdict, "found": found, "tips": tips, "devices": self.devices,
                "voice": self.voice, "numbers": {
                    "room_db": round(self.room_db, 1), "voice_db": round(self.voice_db, 1),
                    "left_db": round(self.left_db, 1), "removed_db": round(self.removed_db, 1),
                    "delay_ms": self.delay_ms, "mistakes": self.mistakes, "turned_down": self.turned_down,
                    "tries": [{"heard": t.heard, "after_s": round(t.after_s, 2), "level_db": round(t.level_db, 1)}
                              for t in self.tries]}}


def in_the_way(config: Any, between: bool | None = None) -> list[str]:
    """Settings, often left over from trying things out, that keep LittleBot from hearing people although its ears could.
    ``between``: it can listen while it sings or shows a video (None: not known)."""
    audio, talk = config.audio, config.chatgpt
    found: list[str] = []
    if audio.ears == "off":
        found.append("LittleBot's own ears are switched off (audio.ears), so conversations go on the way they did before "
                     f"it had them. To use them: {SET} audio.ears auto")
    if talk.live_barge_in == "off":
        found.append("In conversations it finishes its sentences whatever you say (chatgpt.live_barge_in is off). To be "
                     f"able to interrupt it: {SET} chatgpt.live_barge_in auto")
    elif not talk.live_stop_words:
        found.append("In conversations a short \"stop\" doesn't count (chatgpt.live_stop_words is off). To change that: "
                     f"{SET} chatgpt.live_stop_words true")
    if not talk.live_half_duplex and audio.ears != "off":
        found.append("The microphone is always open to ChatGPT (chatgpt.live_half_duplex is false). With its own ears that "
                     f"isn't needed, and it can make LittleBot answer itself: {SET} chatgpt.live_half_duplex true")
    if talk.live_barge_in_max_pitch_hz < LOW_PITCH_HZ:
        found.append(f"Voices above {talk.live_barge_in_max_pitch_hz:.0f} Hz count as a small child's and only stop it with "
                     "\"stop\" (chatgpt.live_barge_in_max_pitch_hz). Some grown-ups talk higher than that; if one of you "
                     f"does: {SET} chatgpt.live_barge_in_max_pitch_hz 260")
    if audio.ears == "calls":
        found.append("While it sings or shows a video it doesn't hear you (audio.ears is \"calls\"). To change that: "
                     f"{SET} audio.ears auto")
    elif audio.ears == "auto" and between is False:
        found.append("While it sings or shows a video it doesn't hear you yet: for that its sound has to go through "
                     "PipeWire. " + (
                         f"audio.echo_cancel is off; to change that: {SET} audio.echo_cancel auto"
                         if audio.echo_cancel == "off" else
                         f"audio.speaker.device names a sound card; to change that: {SET} --unset audio.speaker.device"
                         if audio.speaker.device is not None else "Run scripts/setup_echo_cancel.sh on the robot, once."))
    if any(SET in line for line in found):
        found.append("After changing a setting: systemctl --user restart littlebot")
    return found


def _times(n: int) -> str:
    return {0: "not once", 1: "once", 2: "twice"}.get(n, f"{n} times")


class HearingTest:
    """``sound``: a duplex_process.DuplexProcess (or its like) nobody else is using; ``say(step, text)`` tells the
    person what to do. ``run()`` may be cancelled at any time."""

    def __init__(self, sound: Any, *, mic: Any, speaker: Any, voice: np.ndarray, who: str = "", volume: float = 0.8,
                 mic_gain: float = 1.0, max_pitch_hz: float = 260.0,
                 say: Callable[[str, str], None] = lambda step, text: None, tries: int = TRIES,
                 now: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        self.sound = sound
        self.mic, self.speaker = mic, speaker
        self.volume, self.mic_gain = volume, mic_gain
        self.settings = DuplexSettings(TalkOverSettings(max_pitch_hz=max_pitch_hz))
        self.tries = tries
        self._voice = voice
        self._say, self._now, self._sleep = say, now, sleep
        self._levels: list[tuple[float, float]] = []  # (the microphone, what is left of it), per 20 ms
        self._events: list[tuple[str, dict[str, Any]]] = []
        self._pos = 0
        self._next: float | None = None
        self.result = Result(voice=who)

    # ------------------------------------------------------------ from the sound process (its thread)
    def _piece(self, p: Piece) -> None:
        x = p.room.astype(np.float32) / 32768.0
        self._levels.append((p.level * self.mic_gain, float(np.sqrt(np.mean(x * x)))))

    def _event(self, what: str, info: dict[str, Any]) -> None:
        self._events.append((what, {k: v for k, v in info.items() if k != "samples"}))

    # ------------------------------------------------------------ the test
    async def run(self) -> Result:
        r, s = self.result, self.sound
        s.settings, s.on_piece, s.on_event = self.settings, self._piece, self._event
        s.volume, s.mic_gain = self.volume, self.mic_gain
        try:
            await asyncio.to_thread(s.open, self.mic, self.speaker, self)
        except AudioDeviceError as e:
            r.error = f"The microphone and speaker couldn't be opened: {e}"
            self._say("done", r.error)
            return r
        except asyncio.CancelledError:  # stopped while they are still being opened: closing them waits for that
            await asyncio.to_thread(s.close, self)
            raise
        try:
            r.devices = str(s.info.get("names") or "")
            await self._measure()
            r.ok = not r.error
        finally:
            await asyncio.to_thread(s.close, self)
        self._say("done", "Thank you! That was all.")
        return r

    async def _measure(self) -> None:
        r = self.result
        self._say("quiet", "Please be quiet for a moment.")
        await self._sleep(QUIET_S)
        if not self._levels:
            r.error = "The microphone gives no sound at all."
            return
        r.room_db = _db(statistics.median(level for level, _ in self._levels[-round(1.5 / FRAME_S):]))

        self._say("alone", "Now LittleBot talks. Please stay quiet.")
        await self._talk(LEARN_S)
        self._levels.clear()
        self._events.clear()
        began = self._now()
        while self._now() - began < ALONE_S - LEARN_S:
            await self._talk(0.2)
            if self._saw("interrupted"):
                r.mistakes += 1
                self._events.clear()
                self.sound.carry_on()
            r.turned_down += self._saw("ducked")
            self._events[:] = [e for e in self._events if e[0] not in ("ducked", "back")]
        loud = sorted(self._levels, key=lambda x: x[0])[len(self._levels) // 2:]  # while it talks, not in its pauses
        if loud:
            r.voice_db = _db(float(np.sqrt(np.mean([a * a for a, _ in loud]))))
            r.left_db = _db(float(np.sqrt(np.mean([b * b for _, b in loud]))))
        delay = self.sound.delay
        r.delay_ms = round(delay / 16.0) if delay is not None else None
        for n in range(1, self.tries + 1):
            r.tries.append(await self._one_try(n))

    async def _one_try(self, n: int) -> Try:
        self._say("talk", f"Now talk over it, {n} of {self.tries}: say \"LittleBot, stop!\"")
        self._events.clear()
        began, seen = self._now(), Try(heard=False)
        while self._now() - began < TRY_S:
            await self._talk(0.1)
            seen.turned_down |= self._saw("ducked") > 0
            stop = next((info for what, info in self._events if what == "interrupted"), None)
            if stop is not None:
                seen = Try(True, float(stop.get("after_s") or 0.0), _db(float(stop.get("level") or 0.0)), True)
                self._say("heard", "It heard you.")
                await self._sleep(AFTER_S)
                break
        else:
            self._say("missed", "It didn't hear you that time.")
        self.sound.drop()
        self._next = None
        await self._sleep(BETWEEN_S)
        return seen

    def _saw(self, what: str) -> int:
        return sum(e[0] == what for e in self._events)

    async def _talk(self, seconds: float) -> None:
        """LittleBot's voice for this long, handed over as it would arrive in a conversation."""
        if self._next is None:
            self._next = self._now()
        end = self._next + seconds
        while self._next < end:
            wait = self._next - AHEAD_S - self._now()
            if wait > 0:
                await self._sleep(wait)
            piece = self._voice[self._pos:self._pos + FRAME]
            if len(piece) < FRAME:
                piece, self._pos = self._voice[:FRAME], 0
            self._pos += FRAME
            self.sound.play(piece)
            self._next += FRAME_S


# ------------------------------------------------------------------------------------------------ on the dashboard
class HearingTests:
    """The test on a running LittleBot: one at a time, with the speaker and microphone lent by the audio service, the
    wake word silent meanwhile. ``make``: for tests."""

    OWNER = "hearing test"

    def __init__(self, ctx: Any, make: Callable[..., HearingTest] = HearingTest) -> None:
        self.ctx = ctx
        self._make = make
        self._task: asyncio.Task[None] | None = None
        self._step, self._text = "", ""
        self._result: dict[str, Any] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def state(self) -> dict[str, Any]:
        """``step``: quiet, alone, talk, heard, missed or done; ``text``: what the person should do now; ``result``:
        the last test's, also from before a restart (``at``: when)."""
        result = self._result if self._result is not None or self.running else (self.ctx.settings.get(LAST) or None)
        return {"running": self.running, "step": self._step, "text": self._text, "result": result}

    def why_not(self) -> str | None:
        """Why it can't start now, in plain words (None: it can)."""
        audio = self.ctx.audio
        if audio is None or not hasattr(audio, "suspend"):
            return "LittleBot has no working audio system right now."
        if not self.ctx.privacy.microphone_enabled:
            return "The microphone is turned off in Privacy."
        if self.running:
            return "The hearing test is running already."
        holder = self.ctx.arbiter.holder(Resource.MICROPHONE)
        if holder is not None or getattr(audio, "suspended", None):
            return "LittleBot is in a conversation or listening for an activity right now. Try again after it."
        if audio.sound_process() is None:
            return ("LittleBot's own ears are switched off (audio.ears), so there is nothing to test. To use them: "
                    f"{SET} audio.ears auto")
        return None

    def start(self) -> str | None:
        """Begin; the reason if it can't."""
        reason = self.why_not()
        if reason is not None:
            return reason
        loop = asyncio.get_running_loop()
        lease = self.ctx.arbiter.acquire(self.OWNER, [Resource.AUDIO_OUT, Resource.MICROPHONE], Priority.PARENT,
                                         on_preempt=lambda _lease, _why: loop.call_soon_threadsafe(self.stop))
        if lease is None:
            return "LittleBot is busy right now. Try again in a moment."
        self._result = None
        self._say("start", "One moment...")
        self._task = loop.create_task(self._run(lease), name="hearing-test")
        return None

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()

    def _say(self, step: str, text: str) -> None:
        self._step, self._text = step, text

    async def _run(self, lease: Any) -> None:
        audio, settings, cfg = self.ctx.audio, self.ctx.settings, self.ctx.config.audio
        loop = asyncio.get_running_loop()
        privacy = self.ctx.bus.subscribe(Topics.PRIVACY_CHANGED, lambda _event: loop.call_soon_threadsafe(
            lambda: None if self.ctx.privacy.microphone_enabled else self.stop()))
        log.info("hearing test: started")
        try:
            between = getattr(audio, "ears_between", None)
            through = between() if between is not None else None
            await audio.suspend(self.OWNER)
            voice, who = await asyncio.to_thread(_own_voice, self.ctx)
            test = self._make(audio.sound_process(), mic=cfg.microphone.device, speaker=cfg.speaker.device, voice=voice,
                              who=who, volume=min(cfg.speaker.max_volume, float(settings.get("audio.volume"))),
                              mic_gain=float(settings.get("audio.input_gain") or 1.0),
                              max_pitch_hz=self.ctx.config.chatgpt.live_barge_in_max_pitch_hz, say=self._say)
            result = await test.run()
            result.settings = in_the_way(self.ctx.config, through)
            self._result = {**result.as_dict(), "at": time.time()}
            if result.ok:
                settings.set(LAST, self._result, source=self.OWNER)
            log.info("hearing test: %s: %s", self._result["verdict"], " ".join(self._result["found"]))
        except asyncio.CancelledError:
            self._say("stopped", "The hearing test was stopped.")
            log.info("hearing test: stopped")
        except Exception as e:  # noqa: BLE001 - told on the dashboard
            log.exception("the hearing test failed")
            self._result = Result(error=f"The hearing test failed ({type(e).__name__}).").as_dict()
            self._say("done", "")
        finally:
            privacy.cancel()
            audio.resume(self.OWNER)
            lease.release()


def _own_voice(ctx: Any) -> tuple[np.ndarray, str]:
    from littlebot.audio.voice_lines import get_store  # noqa: PLC0415

    with contextlib.suppress(Exception):  # a context without a data folder
        return test_voice(get_store(ctx))
    return test_voice()


def of(ctx: Any) -> HearingTests:
    """The robot's (made when it is first asked for)."""
    tests = ctx.extras.get("hearing_tests")
    if tests is None:
        tests = ctx.extras["hearing_tests"] = HearingTests(ctx)
    return tests
