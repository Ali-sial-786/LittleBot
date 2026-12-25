"""A conversation's sound with LittleBot's own ears: it can talk and listen at the same time.

:class:`LiveAudio` (live_audio.py) shuts the microphone while the voice plays and has to guess, from what an echo
canceller left over, whether somebody wants to interrupt. :class:`FullDuplexAudio` hands both devices to
:class:`~littlebot.audio.duplex.Duplex`, which knows exactly what the speaker plays, takes it out of the microphone
and hears people *through* the voice. For the assistant (littlebot/assistant) and for GPT-Live it behaves like
``LiveAudio``; what is left to do here is the part that needs the conversation:

* somebody cut in: the voice waits. Their words came: the rest of the turn they cut into is dropped, until the next
  one starts. Nobody talks any more and there were no words: the voice goes on where it was;
* with ``assistant.interrupt: words`` it doesn't even wait: it talks on, softer, and stops when their words come;
* stop words (stop_words.py) hear the microphone without LittleBot's voice, all the time it talks or waits;
* voice recognition may say that it was a child, or somebody who isn't talking with LittleBot, or none of the family;
* the conversation is with one person (:meth:`FullDuplexAudio.follow`): the ears hand over only what that voice says;
* what is learned about the devices (how long sound takes from the speaker to the microphone, how loud people
  here talk) is kept for the next conversation (:class:`EarsMemory`).

The guesses ``LiveAudio`` needs (how loud a voice has to be, whether it is LittleBot's own echo by its pitch or its
sound) have no place here: the ears can tell. The sound itself runs in a process of its own
(littlebot/audio/duplex_process.py).
"""

from __future__ import annotations

import asyncio
import collections
import logging
import math
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

import numpy as np

from littlebot.audio import dsp
from littlebot.audio.duplex import FRAME, RATE, DuplexSettings, Piece
from littlebot.audio.ears.echo import HOP, RATE as EARS_RATE
from littlebot.audio.ears.talk_over import TalkOverSettings
from littlebot.audio.errors import AudioDeviceError
from littlebot.chatgpt import live_audio as la

log = logging.getLogger("littlebot.chatgpt.live")

VOLUME_EVERY_S = 0.25
WAITING_PIECES = 100  # 2 s of microphone waiting for the call: it is stuck, the oldest goes
SPEAKING_S = 0.3  # the voice counts as speaking until this long after its last sound: a breath between two words
KEEP_PIECES = 60  # 1.2 s: what was heard until the voice stopped, for voice recognition
MOMENT_S = 6.0  # of the voice it follows, kept in memory for when the devices have to be opened again
# Nobody talks any more and speech-to-text has heard nobody begin a turn (it takes it well under a second): there was
# nobody. (GPT-Live doesn't say when a turn begins: there it is live_barge_in_false_alarm_ms.)
NO_TURN_S = 1.2


@dataclass
class EarsMemory:
    """What the ears learned about this robot's devices, for the next call (numbers only)."""

    delay: int | None = None  # from the speaker to the microphone, in samples at 16 kHz
    drift: float = 0.0
    usual_level: float | None = None  # talk_over.UsualLevel
    loud: float | None = None  # loudness.Loudness
    devices: str = ""

    @classmethod
    def from_dict(cls, d: Any) -> EarsMemory:
        try:
            delay = d.get("delay")
            level, loud = (float(d.get(k) or 0.0) or None for k in ("usual_level", "loud"))
            return cls(delay=int(delay) if delay is not None else None, drift=float(d.get("drift") or 0.0),
                       usual_level=level, loud=loud, devices=str(d.get("devices") or ""))
        except (AttributeError, TypeError, ValueError):
            return cls()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _Talker:
    """Whoever cut in."""

    number: int  # as the ears count them (talk_over.Talk)
    voice: str | None = None  # voice recognition knows them


class FullDuplexAudio(la.LiveAudio):
    """See the module docstring. ``engine``: a DuplexProcess (kept between calls) or a Duplex. ``paced`` and
    ``burst_preroll`` have to be set before :meth:`open`."""

    stop_words_rate = EARS_RATE
    named_takes_over = leave_out = True  # DuplexSettings (set before open())
    anybody_stops = False
    fallback: Callable[[], Any] | None = None  # the sound to use when this one can't be opened
    # What was just said is kept back until it is clear whose words they are (assistant/one_to_one.py): speech-to-text has
    # them a moment later, if they are theirs.
    kept_back: Callable[[], bool] | None = None

    def __init__(self, engine: Any, *, memory: EarsMemory | None = None,
                 remember: Callable[[EarsMemory], None] | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.engine = engine
        self.memory = memory or EarsMemory()
        self._remember = remember
        self._pieces: collections.deque[Piece] = collections.deque()  # not read yet
        self._room: collections.deque[np.ndarray] = collections.deque(maxlen=KEEP_PIECES)
        self._fam_rate = EARS_RATE
        self._volume_at = float("-inf")
        self._chimes_until = float("-inf")
        self._gone = self._deaf = False
        # What read_frame() gave last: somebody (while one voice is followed: it) was talking there (None: not known) ...
        self.frame_talking: bool | None = None
        self.piece: Piece | None = None  # ... and all there is to know about it
        self._whom: tuple[np.ndarray, np.ndarray | None] | None = None  # the voice it follows: a moment, a voiceprint
        self._likely: float | None = None  # ... and how likely it is the one that talks next (expect())
        self._listens = False  # the ears are open: they can be told whom to follow
        self._kept_at = float("-inf")  # words were kept_back() then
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
        e.delay, e.drift, e.usual_level, e.loud, e.names = m.delay, m.drift, m.usual_level, m.loud, m.devices
        e.on_piece, e.on_event = self._from_engine(self._piece), self._from_engine(self._event)
        e.volume, e.mic_gain = self._now_volume(), self._now_gain()
        self.frame_rate, self.heard_since = e.settings.send_rate, None
        deadline = time.monotonic() + max(0.0, self.open_retry_s if retry_s is None else retry_s)
        tries = 0
        while True:
            tries += 1
            whom = self._whom
            if whom is not None:
                e.follow(*whom, likely=self._likely)  # (every time: whoever can't be opened forgets it)
            try:
                e.open(self.mic_spec, self.speaker_spec, self)
                break
            except AudioDeviceError as err:  # busy for a moment, or still coming back after a reset
                if time.monotonic() + la.OPEN_RETRY_STEP_S > deadline:
                    raise
                if tries == 1:
                    log.info("live audio: the speaker or microphone isn't free yet (%s); trying again", err)
                time.sleep(la.OPEN_RETRY_STEP_S)
        self._listens = True
        if self._whom is not whom:  # more is known of the voice than when it began to open (follow(), meanwhile)
            e.follow(*(self._whom or (None,)), likely=self._likely)
        elif self._likely is not None:
            e.expect(self._likely)
        if self._muted:
            e.mute()
        self._gone = self._deaf = False
        self._opened_at = self._now()
        self.mic_at = self.speaker_at = None
        self.echo_cancelled = True
        self.mic_rate, self.out_rate = e.mic_rate, e.out_rate
        self.device_names = (str(e.info.get("mic", "")), str(e.info.get("speaker", "")))
        self.barge_in_on = self.barge.mode != "off"
        mic_s, speaker_s = e.latencies
        log.info("live audio: mic %s @ %d Hz, speaker %s @ %d Hz%s, latency mic %.0f ms / speaker %.0f ms; %s",
                 self.device_names[0], self.mic_rate, self.device_names[1], self.out_rate,
                 f" (after {tries} tries)" if tries > 1 else "", mic_s * 1000, speaker_s * 1000, self._mode_note())

    def _settings(self) -> DuplexSettings:
        b, on = self.barge, self.barge.mode != "off"
        over = TalkOverSettings(max_pitch_hz=b.max_pitch_hz, through=self.listen_through)
        # sent faster than it is said, it goes as the ears have it: speech-to-text wants 16 kHz too
        rate = EARS_RATE if self.burst_preroll else RATE
        return DuplexSettings(over, can_stop=on and not self.stop_words_only, words_stop=on,
                              always_open=not self.half_duplex, paced=self.paced, burst=self.burst_preroll,
                              send_rate=rate, named_takes_over=self.named_takes_over, leave_out=self.leave_out,
                              anybody_stops=self.anybody_stops)

    # ------------------------------------------------------------ one voice of several
    @property
    def follows(self) -> bool:  # type: ignore[override]
        return not self._deaf

    @property
    def following(self) -> bool:
        """Only one voice is handed over now."""
        return self._whom is not None and not self._deaf

    def follow(self, moment: np.ndarray | None, voiceprint: np.ndarray | None = None, *, more: bool = False,
               likely: float | None = None) -> None:
        """The conversation is with the voice heard in ``moment`` (16 kHz float32, they alone): only what it says is
        handed over from now on, and only it interrupts the voice (a stop word works for everybody all the same).
        ``voiceprint``: theirs, if known; ``more``: another moment of the voice it follows already; ``likely``: as in
        :meth:`expect`, from the first moment on; None: everybody again. Also before :meth:`open`, and kept when the
        devices are opened again."""
        if likely is not None:
            self._likely = likely
        if moment is None:
            self._whom = None
        elif more and self._whom is not None:
            known = np.concatenate([self._whom[0], moment])[-int(MOMENT_S * EARS_RATE):]
            self._whom = known, voiceprint if voiceprint is not None else self._whom[1]
        else:
            self._whom = np.array(moment, dtype=np.float32), voiceprint
        if self._listens:  # (else _open_streams tells them: ears that aren't open keep it for whoever opens them next)
            self.engine.follow(moment, voiceprint, more=more, likely=likely)

    def told(self, theirs: bool) -> None:
        """Whoever is talking now is the one it follows, or isn't (their voiceprint says so): the ears were wrong."""
        self.engine.told(theirs)

    def expect(self, likely: float) -> None:
        """How likely it is that whoever talks next is the one it follows (the logarithm of the odds). Kept when the devices
        are opened again, as in :meth:`follow`."""
        self._likely = likely
        if self._listens:
            self.engine.expect(likely)

    def _mode_note(self) -> str:
        if self.barge.mode == "off":
            return "own ears: one at a time (interrupting it is switched off)"
        if self.stop_words_only:
            return "own ears: only \"stop\" stops it while it talks"
        return "own ears: people are heard while it talks, and " + (
            "their words stop it" if self.listen_through else "can stop it")

    def _close_streams(self) -> None:
        e = self.engine
        self._listens = False
        try:
            e.close(self)
        except Exception:  # noqa: BLE001 - it is closed either way
            log.debug("closing the sound failed", exc_info=True)
        self._keep(e)

    def close(self) -> None:
        super().close()
        self._pieces.clear()
        self._room.clear()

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
        self.memory = EarsMemory(e.delay, e.drift, counts.get("usual_level") or self.memory.usual_level,
                                 counts.get("loud") or self.memory.loud, e.names)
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
        if self.heard_since is None:
            self.heard_since = p.at - HOP / EARS_RATE  # (`at` is the middle of a piece)
        if p.talking:
            self._user_loud_at = now
        self._pieces.append(p)
        if len(self._pieces) > WAITING_PIECES:
            self.lost_s += len(self._pieces.popleft().send) / self.frame_rate
        if self._in_event is not None:
            self._in_event.set()
        self._room.append(p.room)
        self._listen_for_stop(p)
        if self._bstate == la._HELD:  # noqa: SLF001
            self._fam_step(p.room, now)
            self._check_held(now)
        if now - self._volume_at >= VOLUME_EVERY_S:
            self._volume_at = now
            self.engine.volume, self.engine.mic_gain = self._now_volume(), self._now_gain()
            band = self._floor_band_now()  # the voice it is answering: a child's as well may cut in then
            self.engine.max_pitch_hz = max(self.barge.max_pitch_hz, band[1] if band is not None else 0.0)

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
            if info.get("child_hz"):
                log.info("live voice: heard '%s', but it sounded like a small child (%d Hz): it carried on",
                         info.get("said"), info["child_hz"])
            else:
                log.info("live voice: heard '%s' while the voice talked, but nobody was talking then: it carried on",
                         info.get("said"))
        elif what == "who":
            self._who(_Talker(int(info["number"])), info["samples"])
        elif what == "mistaken":
            run = self._barge_run
            if run is not None and run.number == info.get("number"):  # (the voice stopped before the answer came)
                self._carry_on(str(info.get("why") or "voice recognition"))
        elif what == "named":
            samples, them = info["samples"], bool(info.get("them"))
            if them and self._whom is not None:  # (another moment of the same voice)
                self._whom = np.concatenate([self._whom[0], samples])[-int(MOMENT_S * EARS_RATE):], self._whom[1]
            else:
                self._whom = samples, None
            log.info("live voice: %s said LittleBot's name: %s", "they" if them else "somebody else",
                     "it goes on listening to them" if them else "it listens to that voice from now on")
            self._notify("named", {"samples": samples, "them": them, "alike": float(info.get("alike") or 0.0)})
        elif what == "deaf":
            self._deaf = True
            log.warning("live voice: LittleBot's ears stopped working; one at a time from here on")
        elif what == "gone":
            self._gone = True  # stalled() says so, and the call opens the sound again

    # ------------------------------------------------------------ somebody cuts in
    def _cut_in(self, now: float, info: dict[str, Any]) -> None:
        """The voice stopped for somebody ("said": for a stop word), or, "soft", talks on and waits for their words."""
        self._fam_end(None)
        self._bstate, self._barge_at = la._HELD, now  # noqa: SLF001
        self._barge_run = _Talker(int(info["number"]), info.get("name"))
        self._await_final, self._user_final = True, False
        self._user_loud_at = now
        after, pitch = float(info.get("after_s", 0.0)), info.get("pitch_hz", 0)
        name, said = info.get("name"), str(info.get("said") or "")
        self._soft = bool(info.get("soft"))
        if self._soft:
            self.sounds_talked_through += 1
            log.info("live voice: listening to somebody after %.2f s of talking (pitch %d Hz%s): the voice, softer, "
                     "talks on until their words come", after, pitch, f", voice {name}" if name else "")
            return
        self._mouth = (0.0, "closed")
        self.barge_ins += 1
        if not said:
            frames = math.ceil((after + la.PREROLL_LEAD_S) / la.FRAME_S)
            self._fam_begin(list(self._room)[-frames:])
        log.info("live voice: interrupted%s after %.2f s (%.2f s of speech, pitch %d Hz%s)",
                 f" by '{said}'" if said else "", after, info.get("speech_s", 0.0), pitch,
                 f", voice {name}" if name else "")
        self._notify("interrupted", {"speech_s": after, "pitch_hz": pitch, "voice": name})

    def _listen_for_stop(self, p: Piece) -> None:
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
        said, at, *more = hit
        sure = bool(more) and more[0] >= la.STOP_SURE_CONF
        # From a small child: "wait" is said to others too, and babble sounds like "stop" now and then; but a "stop"
        # heard for certain is one, whoever says it, and "shh" has no pitch to go by.
        highest = 0.0 if said in la.VOICE_FILLERS else None if sure or said in la.UNVOICED_STOPS \
            else la.STOP_MAX_PITCH_HZ
        self.engine.stop_now(at, said, self._said_it_itself(said), highest_hz=highest, sure=sure)

    def _stopped(self, info: dict[str, Any]) -> None:
        """A stop word somebody really said: no waiting for speech-to-text to write down so short a word."""
        self._fam_end(self._fam_verdict)
        self._notify("stop_word", {"said": str(info.get("said") or "stop")})

    def _who(self, talker: _Talker, samples: np.ndarray) -> None:
        if self._identify is None and self._same_voice is None:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._identify_run(talker, samples))  # type: ignore[arg-type]
        except RuntimeError:
            return
        self._id_tasks.add(task)
        task.add_done_callback(self._id_tasks.discard)

    def _them(self, run: Any) -> None:
        self.engine.judge(run.number, stops=True, name=run.voice)

    def _not_them(self, run: Any, why: str, *, other_voice: bool = False) -> None:
        self.engine.judge(run.number, stops=False, name=run.voice, why=why)
        if self._barge_run is not None and self._barge_run.number == run.number:
            self._carry_on(why)

    def _check_held(self, now: float) -> None:
        """Held, and no words yet: how long to wait for them."""
        held = now - self._barge_at
        still = now - self._user_loud_at < la.STILL_TALKING_S
        if self._fam_state == "listening" and (self._fam_pending or self._fam_force) and held < la.FAMILY_MAX_WAIT_S:
            return  # their words are there: whether it is a family voice is being decided
        if held < la.HELD_TURN_MAX_S and self._turn_is_open():
            return  # speech-to-text is in the middle of their turn: its words come when that ends
        if held < la.FALSE_ALARM_MAX_S and self.kept_back is not None and self.kept_back():
            self._kept_at = now
            return  # speech-to-text doesn't have them all yet
        listened = now - max(self._barge_at, self._kept_at)
        if self._soft:
            if listened >= la.SOFT_LISTEN_S and (not still or held >= la.SOFT_LISTEN_MAX_S):
                self._carry_on(f"no words in {held:.1f} s of listening")
            return
        wait = self.barge.false_alarm_s if self._turn_open is None else min(NO_TURN_S, self.barge.false_alarm_s)
        if listened >= wait and (not still or held >= max(la.FALSE_ALARM_MAX_S, wait)):
            self._carry_on(f"no words within {held:.1f} s", nobody=True)

    def _play_on(self, *, again: bool, nobody: bool) -> None:
        self.engine.carry_on(nobody=nobody and again)

    def _forget_voice(self) -> None:
        self.engine.drop()

    def _mark_cut(self, why: str, first_sound: float | None = None) -> None:
        pass  # (how soon it was quiet: the ears stop it themselves, within DOWN_S)

    @property
    def without_own_voice(self) -> bool:
        """Nothing of LittleBot's own voice is handed over: whatever speech-to-text hears, somebody said it."""
        return self.half_duplex and not self.listen_through and not self._deaf

    def understood(self) -> None:
        self.engine.understood()  # they talk about this loud when they mean LittleBot

    def barge_in_heard(self, text: str, final: bool, *, aside: bool = False) -> str | None:
        if final and not aside and text.strip():
            self.understood()
        return super().barge_in_heard(text, final, aside=aside)

    def drop_voice(self) -> None:
        super().drop_voice()
        self._fam_end(self._fam_verdict)

    # ------------------------------------------------------------ microphone
    async def read_frame(self) -> np.ndarray:
        """The next piece of the microphone (int16 at :attr:`frame_rate`): 20 ms, or with ``burst_preroll`` more, when
        somebody has just cut in."""
        while not self._pieces:
            assert self._in_event is not None
            self._in_event.clear()
            await self._in_event.wait()
        p = self.piece = self._pieces.popleft()
        self.frames_in += 1  # counted here, where the call takes them: live.py sees by it that nothing is sent any more
        self.frames_gated += not p.sent
        long = len(p.send) > self.frame_rate * la.FRAME_S  # what somebody said until the voice stopped, in one go
        self.frame_talking = None if self._deaf else p.talking or long
        return p.send

    def flush_input(self, keep_s: float = 0.0) -> None:
        """Forget what wasn't read yet, but not what was heard in the last ``keep_s`` seconds."""
        self.hear_from(self._now() - keep_s if keep_s > 0 else float("inf"))

    def hear_from(self, at: float) -> None:
        """Forget what wasn't read yet and was heard before ``at`` (time.monotonic())."""
        while self._pieces and self._pieces[0].at + HOP / EARS_RATE <= at:
            self._pieces.popleft()
        self.lost_s = 0.0

    def input_behind_s(self) -> float:
        return sum(len(p.send) for p in self._pieces) / self.frame_rate

    # ------------------------------------------------------------ speaker
    @property
    def speaking(self) -> bool:
        return (self._bstate == la._WATCH or self._soft) \
            and self._now() - self.engine.voice_heard_at < SPEAKING_S  # noqa: SLF001

    @property
    def queued_s(self) -> float:
        return float(self.engine.queued_s)

    @property
    def voice_low(self) -> bool:
        """The voice is about to run out: a lost packet is better filled in now than waited for."""
        return bool(self.engine.low)

    @property
    def voice_rate(self) -> int:
        return RATE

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
        self._chimes_until = float("-inf")
        self.engine.mute()

    def unmute(self) -> None:
        if self._muted:
            self._muted = False
            self.engine.unmute()

    def play_thinking(self) -> bool:
        if self._muted or self._bstate != la._WATCH or self.speaking or self.queued_s > 0:  # noqa: SLF001
            return False
        if self._now() < self._chimes_until:
            return False
        self.play_cue(la._thinking_sound(RATE))  # noqa: SLF001
        return True

    def play_cue(self, samples: np.ndarray, rate: int = RATE) -> None:
        """A short sound that isn't the voice: people are heard, and heard out, as if it were quiet."""
        if self._muted or not len(samples):
            return
        pcm = np.asarray(samples, dtype=np.float32).reshape(-1)
        if rate != RATE:
            pcm = dsp.resample(pcm, rate, RATE)
        self.engine.chime(pcm)
        self._chimes_until = max(self._now(), self._chimes_until) + len(pcm) / RATE

    def _queue_voice(self, pcm: np.ndarray) -> None:
        self.engine.play(pcm)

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
