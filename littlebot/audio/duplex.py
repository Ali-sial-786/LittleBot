"""The microphone and the speaker of a conversation, both open all the time ("full duplex").

A walkie-talkie lets one side talk at a time; people don't talk like that. :class:`Duplex` plays LittleBot's voice
and listens *while* it plays:

* everything the speaker plays also goes, sample by sample, to LittleBot's ears (littlebot/audio/ears/), which take
  it out of what the microphone hears and say whether a person is talking;
* when one does, the voice is turned down at once and stops as soon as that is sure
  (littlebot/audio/ears/talk_over.py); what they said is handed over from their first word on (outbox.py);
* while only LittleBot talks, silence is handed over, so the far end never hears itself;
* with several people in the room only one of them may be meant (:meth:`Duplex.follow`): then only what that voice says
  is handed over, and only that voice interrupts LittleBot's (littlebot/audio/ears/one_voice.py);
* the voice itself waits in a :class:`~littlebot.audio.playout.Playout`, which evens out the network;
* LittleBot's other sounds (:meth:`chime`: the "I'm listening" earcon, the thinking sound) are taken out of the
  microphone as well, but they aren't the voice: people are heard as if it were quiet, and nothing interrupts them.

There is nothing here about calls, captions or ChatGPT: the owner (littlebot/chatgpt/full_duplex.py) gives it the
voice with :meth:`play` and gets every 20 ms a :class:`Piece` of the microphone (``on_piece``) and, when somebody
cuts in, an event (``on_event``), and answers with :meth:`drop` or :meth:`carry_on`. :class:`DuplexSettings` says what
may stop the voice, and in which form the owner wants the microphone.

Threads: PortAudio's two callbacks only move samples; the work is done in one thread of its own ("littlebot-ears").
Both callbacks need Python for a moment every 20 ms, so a busy program makes the sound choppy: on the robot all of
this runs in a process of its own (littlebot/audio/duplex_process.py). Nothing is recorded: the last second of
sound is kept in memory, nothing else.
"""

from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from littlebot.audio import devices as dev
from littlebot.audio import dsp
from littlebot.audio.ears.echo import HOP, RATE as EARS_RATE
from littlebot.audio.ears.follow import FollowNet, Follower, last_said
from littlebot.audio.ears.loudness import Loudness
from littlebot.audio.ears.one_voice import LATE_S, OPEN, SHUT, WAITING, OneVoice
from littlebot.audio.ears.outbox import KEEP_S, Outbox
from littlebot.audio.ears.pitch import voice_pitch
from littlebot.audio.ears.rates import Resampler
from littlebot.audio.ears.reference import AHEAD_S, Reference
from littlebot.audio.ears.talk_over import DUCKED, HELD, Talk, TalkOver, TalkOverSettings, UsualLevel
from littlebot.audio.ears.words import KINDS, SAID, STEP_S, Hits, Lately
from littlebot.audio.errors import AudioDeviceError
from littlebot.audio.playout import Playout

log = logging.getLogger("littlebot.audio.duplex")

RATE = 48000  # the voice that comes in and the microphone that goes out
FRAME = RATE // 50  # 20 ms
HOPS = FRAME * EARS_RATE // RATE // HOP  # blocks of the ears per piece (2)
SPEAKER_LATENCY_S = 0.08  # the speaker's buffer: rides out a busy moment, and the voice still stops quickly
DUCK_DB = 15.0  # the voice turned down as far as it goes (before it stops)
LOW = 0.35  # a voice below this (-9 dB) counts as turned down
DOWN_S, UP_S = 0.03, 0.18  # it goes down fast and comes back gently
TAIL_S = 0.15  # the room still rings this long after the voice
UNSURE_S = 1.0  # until the ears know how long sound takes from the speaker to the microphone: this long
LEAD_S = 0.15  # what is handed over begins this long before the first sign of a person
AGAIN_S = 1.6  # after a mistake the voice says at most this much again ...
AGAIN_WITHIN_S = 20.0  # ... if it wasn't silent for so long that it would sound odd
WHO_AFTER_S = 0.4  # voice recognition is asked once this much of somebody was heard
SAME_WORD_S = 1.0  # stop words this close together are one, heard in two ways
NEW_S = 1.0  # what the room does to LittleBot's voice isn't known sooner after its first word: no stop word counts yet
SHAKEN_S = 0.4  # after a hole in the sound the ears can't tell LittleBot's voice from somebody else's for so long
UNDERSTOOD_S, UNDERSTOOD_WITHIN_S = 0.25, 6.0  # what was understood just now: at least this much speech, this lately
SPOTTED_BEFORE_S, SPOTTED_MAYBE = 1.0, 0.25  # speech recognition's "stop": the ears had this much of it before
LATE_BLOCKS = 25  # 0.5 s of microphone waiting for the ears: they can't keep up, skip some
KEEP_BLOCKS = 4
MAX_DELAY_S = 0.5  # a delay above this reported by PortAudio is nonsense
FAILURES = 5  # blocks in a row the ears failed on: go on without them
RINGS_S = 0.1  # the voice's end isn't known better than this
# While only one voice counts, somebody else says "Hey LittleBot": from then on it is theirs. The ears have to be as sure
# of it as wakeword.py wants for the name by itself; it was said within the last NAMED_S, and is the moment their voice is
# known by; what they said in the last NAMED_AFTER_S came after the name. It has to be NAMED_SAME like the one voice (odds,
# natural logarithm) to be taken for it: whoever says the name wants to be heard, so in doubt it is somebody else.
NAME, NAMED_SURE, NAMED_S, NAMED_AFTER_S, NAMED_AGAIN_S = KINDS.index("wake"), 0.97, 1.2, 0.25, 3.0
NAMED_SAME = 2.0
HEY = "hey LittleBot"  # what "stopped" calls it when it was said over the voice: whoever says it wants to be heard
# From a small child these count up to this pitch (Hz), 0: not at all (they aren't always meant as "stop talking").
CHILDS = {"stop": 400.0, "wait": 0.0, "quiet": 400.0}


@dataclass(slots=True)
class Piece:
    """20 ms of the microphone."""

    # int16 at DuplexSettings.send_rate: what the far end should get (silence while only LittleBot talks). 20 ms of it,
    # except with DuplexSettings.burst: then what somebody said until LittleBot's voice stopped comes in one go
    send: np.ndarray
    room: np.ndarray  # int16, 16 kHz: the microphone without LittleBot's voice, always
    at: float  # when it was heard
    sent: bool  # False: `send` is silence because only LittleBot was talking
    voice_on: bool  # LittleBot's voice could be heard meanwhile
    talking: bool  # a person was talking
    level: float  # of the raw microphone (RMS)
    words: np.ndarray | None = None  # how likely each of ears.words.KINDS was just said (between conversations)
    turned: float = 1.0  # `send` and `room` were turned down to this (ears/loudness.py)
    # How likely the one voice it follows (Duplex.follow) was talking just now, and somebody else (0..1); None: it follows
    # nobody (perhaps because it can't).
    them: float | None = None
    others: float | None = None
    left_out: bool = False  # it was somebody else, as far as the ears can tell: `send` is silence (leave_out) ...
    held_back: bool = False  # ... or that isn't clear yet: nothing at all (leave_out and burst)


@dataclass
class DuplexSettings:
    talk_over: TalkOverSettings  # (its `through`: only the owner stops the voice, once it has somebody's words)
    can_stop: bool = True  # somebody talking stops the voice (False: they are only heard when it is silent)
    words_stop: bool = True  # and so does "stop"
    always_open: bool = False  # hand the microphone over all the time, whoever talks
    paced: bool = False  # whoever sends the voice keeps a little ahead of the speaker itself (playout.py)
    burst: bool = False  # the far end takes sound faster than it is said
    send_rate: int = RATE  # of Piece.send; EARS_RATE: just as the ears have it
    # While one voice is followed, what others say isn't handed over. False: it is, as the ears take that voice out of the
    # room (Piece.send), and the owner says whose words count: it knows better, a moment later (assistant/partner.py)
    leave_out: bool = True
    anybody_stops: bool = False  # ... and anybody who talks over LittleBot stops it, not only that voice
    named_takes_over: bool = True  # "Hey LittleBot" from somebody else than the one voice that counts: now it is theirs
    speaker_latency_s: float = SPEAKER_LATENCY_S


class Duplex:
    """See the module docstring. ``sd``: the sounddevice module (or a fake); ``threaded``: False does the ears' work
    right in the microphone's callback (tests)."""

    def __init__(self, *, on_piece: Callable[[Piece], None], on_event: Callable[[str, dict[str, Any]], None],
                 settings: DuplexSettings | None = None, delay: int | None = None, drift: float = 0.0,
                 usual_level: float | None = None, loud: float | None = None, ears: Any = None, sd: Any = None,
                 now: Callable[[], float] = time.monotonic, threaded: bool = True) -> None:
        self.settings = settings or DuplexSettings(TalkOverSettings())
        self._on_piece, self._on_event = on_piece, on_event
        self._sd, self._now, self._threaded = sd, now, threaded
        self._delay_hint, self._drift = delay, drift
        self._ears = ears
        self._lock = threading.RLock()  # the talk-over state and what is sent: the ears' thread and the owner's
        self.talk_over = TalkOver(self.settings.talk_over, UsualLevel(usual_level))
        self._hits, self._lately = Hits(), Lately()
        self._voice_s = 0.0  # LittleBot's voice was heard for so long so far
        self._told_at = float("-inf")  # a stop word was heard then, and stopped the voice
        self._hears_out = False  # somebody is handed over although the voice talks on (`through`)
        self._box = Outbox()
        self._one: OneVoice | None = None  # only this voice counts (follow()) ...
        self._likely: float | None = None  # ... and that is how likely it is the one that talks next (expect())
        self._follow_net: FollowNet | None = None
        self._heard: collections.deque[np.ndarray] = collections.deque(maxlen=round(KEEP_S * EARS_RATE / HOP))
        self._named_at = float("-inf")  # "Hey LittleBot" was last heard then
        # the speaker
        self.volume = 1.0
        self._vol = 1.0
        self.voice = Playout(RATE, now=now)
        self._to_speaker: Resampler | None = None
        self._chime_to_speaker: Resampler | None = None
        self._chimes: collections.deque[np.ndarray] = collections.deque()  # one after the other
        self._chime_lock = threading.Lock()  # they come from the owner's thread and go in the speaker's
        self._goal = 1.0  # what the voice's loudness moves to (1: as it is, less: turned down, 0: held)
        self._gain = 1.0
        self._low_since: float | None = None  # from when on the turned-down voice is heard
        self._soft = 0  # samples of the voice played turned down so far
        self._held_at = 0.0
        self._muted = False
        self.out_rate, self._out_channels = RATE, 1
        self.level = 0.0  # of the voice in the block being played, before the volume
        self._played: collections.deque[tuple[float, np.ndarray]] = collections.deque(maxlen=50)
        self._visemes: dsp.VisemeEstimator | None = None
        self.mouths: collections.deque[tuple[float, float, str]] = collections.deque(maxlen=64)  # (heard at, ...)
        self.voice_heard_at = float("-inf")  # the voice was last heard (loud enough to be speech) at
        # the microphone
        self.mic_gain = 1.0
        self.loudness = Loudness(loud)
        self.mic_rate = EARS_RATE
        self._blocks: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._to_ears: Resampler | None = None
        self._pending = np.zeros(0, dtype=np.float32)
        self._to_call = self._way_to_call()
        self._out: list[np.ndarray] = []
        self._room: list[np.ndarray] = []
        self._talking = self._sent = self._voice_on = self._left_out = self._held_back = False
        self._mic_level = 0.0
        self._pitch = _Pitch()
        self._reference: Reference | None = None
        self._failed = 0
        self._shaken = Shaken()
        self._asked: set[int] = set()
        # the devices
        self._in_stream: Any = None
        self._out_stream: Any = None
        self._thread: threading.Thread | None = None
        self.mic_at: float | None = None
        self.speaker_at: float | None = None
        self.underflows = self.overflows = self.late_blocks = self.stumbles = 0
        self.busy_s = 0.0  # time spent in the ears

    # ------------------------------------------------------------ the devices
    def open(self, mic: dict[str, Any], speaker: dict[str, Any]) -> None:
        """Open both devices (as devices.query_devices() describes them) and start."""
        try:
            self._open(mic, speaker)
        except Exception:
            self._with_nobody()  # (there was no conversation, and the next one may be with somebody else)
            raise

    def _open(self, mic: dict[str, Any], speaker: dict[str, Any]) -> None:
        sd = self._sd or dev.get_sounddevice()
        if sd is None:
            raise AudioDeviceError(f"PortAudio unavailable ({dev.sounddevice_error()})")
        if self._ears is None:
            from littlebot.audio.ears.front import Ears  # noqa: PLC0415 - loads the network

            self._ears = Ears(self._delay_hint)
        self._start_over()
        self.mic_rate = _pick_rate(sd.check_input_settings, mic, (EARS_RATE, int(mic.get("default_samplerate") or 0),
                                                                  48000, 44100, 32000))
        self.out_rate, self._out_channels = _pick_output(sd, speaker)
        self._to_ears = Resampler(self.mic_rate, EARS_RATE)
        same = self.out_rate == RATE
        self._to_speaker = None if same else Resampler(RATE, self.out_rate)
        self._chime_to_speaker = None if same else Resampler(RATE, self.out_rate)
        self.voice = Playout(self.out_rate, now=self._now, paced=self.settings.paced)
        with dev._PA_LOCK:  # noqa: SLF001 - same lock the audio service uses around PortAudio
            self._out_stream = sd.OutputStream(device=speaker["index"], samplerate=self.out_rate,
                                               channels=self._out_channels, dtype="float32",
                                               blocksize=self.out_rate // 50, latency=self.settings.speaker_latency_s,
                                               callback=self._play_cb)
            dev._stream_opened()  # noqa: SLF001
            try:
                self._in_stream = sd.InputStream(device=mic["index"], samplerate=self.mic_rate, channels=1,
                                                 dtype="int16", blocksize=self.mic_rate // 50, latency="low",
                                                 callback=self._record_cb)
                dev._stream_opened()  # noqa: SLF001
            except Exception:
                self._out_stream.close()
                dev._stream_closed()  # noqa: SLF001
                self._out_stream = None
                raise
        latency = _latency(self._out_stream) or self.settings.speaker_latency_s
        self._reference = Reference(self.out_rate, drift=self._drift, ahead_s=max(0.0, latency - 0.03))
        self.mic_at = self.speaker_at = None
        self._start_thread()
        try:
            self._out_stream.start()
            self._in_stream.start()
        except Exception:
            self.close()
            raise

    def _start_over(self) -> None:
        """A new conversation: nothing of the last one is left, except what was learned about the devices. (Whom it is
        with may be known already: follow().)"""
        self.underflows = self.overflows = self.late_blocks = self.stumbles = self._failed = 0
        self.busy_s = 0.0
        self._muted = False
        self._gain, self._vol = 1.0, max(0.0, min(1.0, self.volume))
        self._no_chimes()
        self._pending = np.zeros(0, dtype=np.float32)
        self._to_call = self._way_to_call()
        self._played.clear()
        self.mouths.clear()
        self._out.clear()
        self._room.clear()
        self._asked.clear()
        self.voice_heard_at = float("-inf")
        self._shaken = Shaken()
        self._heard.clear()
        self._named_at = float("-inf")
        with self._lock:
            self.talk_over = TalkOver(self.settings.talk_over, self.talk_over.usual)
            self._hits.reset()
            self._lately.clear()
            self._told_at = float("-inf")
            self._hears_out = False
            self._box = Outbox()
            self._set_goal()

    def _way_to_call(self) -> Resampler | None:
        rate = self.settings.send_rate
        return None if rate == EARS_RATE else Resampler(EARS_RATE, rate)

    def close(self) -> None:
        """Close both devices; what was learned about them stays (:attr:`delay`, :attr:`drift`)."""
        for name in ("_in_stream", "_out_stream"):
            stream = getattr(self, name)
            setattr(self, name, None)
            if stream is None:
                continue
            with dev._PA_LOCK:  # noqa: SLF001
                try:
                    stream.abort()  # not stop(): that waits for a stream that stalled (a device that went away)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    log.debug("closing a stream failed", exc_info=True)
                dev._stream_closed()  # noqa: SLF001
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            self._blocks.put(None)
            thread.join(timeout=2.0)
        if self._reference is not None:
            self._drift = self._reference.drift
        self._blocks = queue.SimpleQueue()
        self.voice.clear()
        self._no_chimes()
        with self._lock:
            self.talk_over.reset()
            self._hears_out = False
            self._box.shut()
            self._set_goal()
        self._with_nobody()

    def _with_nobody(self) -> None:
        """Whoever the conversation was with is forgotten."""
        with self._lock:
            self._one = self._likely = None

    def _start_thread(self) -> None:
        if self._threaded and self._thread is None:
            self._thread = threading.Thread(target=self._work, name="littlebot-ears", daemon=True)
            self._thread.start()

    @property
    def latencies(self) -> tuple[float, float]:
        """(microphone, speaker) in seconds, as PortAudio says."""
        return _latency(self._in_stream), _latency(self._out_stream)

    @property
    def delay(self) -> int | None:
        """What the ears measured between playing and hearing (samples at 16 kHz), to start with next time."""
        return getattr(self._ears, "delay", None) if self._ears is not None else self._delay_hint

    @delay.setter
    def delay(self, value: int | None) -> None:  # only a hint, before the ears are there
        self._delay_hint = value

    @property
    def drift(self) -> float:
        """How much faster the speaker's clock runs than the microphone's (a fraction)."""
        return self._reference.drift if self._reference is not None else self._drift

    @drift.setter
    def drift(self, value: float) -> None:
        if self._reference is None:
            self._drift = float(value)

    @property
    def usual_level(self) -> float | None:
        """How loud the people here usually talk (talk_over.UsualLevel)."""
        return self.talk_over.usual.level

    @usual_level.setter
    def usual_level(self, value: float | None) -> None:
        self.talk_over.usual.level = value

    @property
    def loud(self) -> float | None:
        """How loud people's loud syllables are at this microphone (loudness.Loudness)."""
        return self.loudness.level

    @loud.setter
    def loud(self, value: float | None) -> None:
        self.loudness = Loudness(value)

    @property
    def max_pitch_hz(self) -> float:
        """A voice mostly above this is a small child's (talk_over.py). It may change in the middle of a conversation:
        a child LittleBot is answering may interrupt it."""
        return self.settings.talk_over.max_pitch_hz

    @max_pitch_hz.setter
    def max_pitch_hz(self, value: float) -> None:
        with self._lock:
            self.settings.talk_over.max_pitch_hz = float(value)
            if self.talk_over.talk is not None:
                self.talk_over.talk.max_pitch_hz = float(value)

    @property
    def low(self) -> bool:
        """The voice is about to run out in the middle of what it says."""
        return self.voice.low

    @property
    def queued_s(self) -> float:
        """Seconds of the voice waiting to be played."""
        return self.voice.queued_s

    # ------------------------------------------------------------ what the owner says
    def play(self, pcm: np.ndarray) -> None:
        """The next stretch of the voice (mono float32 at 48 kHz)."""
        if self._muted:
            return
        self.voice.push(pcm if self._to_speaker is None else self._to_speaker.step(pcm))

    def chime(self, pcm: np.ndarray) -> None:
        """A short sound of LittleBot's own (mono float32 at 48 kHz), mixed in now, or after the one that is playing."""
        if self._muted or not len(pcm):
            return
        way = self._chime_to_speaker
        x = np.array(pcm, dtype=np.float32) if way is None else way.step(np.asarray(pcm, dtype=np.float32))
        with self._chime_lock:
            self._chimes.append(x)

    def _no_chimes(self) -> None:
        with self._chime_lock:
            self._chimes.clear()

    def _next_chime(self, n: int) -> np.ndarray:
        out, have = np.zeros(n, dtype=np.float32), 0
        with self._chime_lock:
            while have < n and self._chimes:
                head = self._chimes.popleft()
                k = min(n - have, len(head))
                out[have:have + k] = head[:k]
                have += k
                if k < len(head):
                    self._chimes.appendleft(head[k:])
        return out

    def follow(self, moment: np.ndarray | None, voiceprint: np.ndarray | None = None, *, more: bool = False,
               likely: float | None = None) -> bool:
        """The conversation is with the voice heard in ``moment`` (16 kHz float32, they alone, as :attr:`Piece.room` or
        the wake word had it): from now on only what it says is handed over, and only it interrupts LittleBot's voice (a
        stop word still works for everybody). ``voiceprint``: theirs, if known (littlebot/voices/). ``more``: another
        moment of the voice it follows already, to know it better. ``likely``: as in :meth:`expect`, from the first
        moment on. None: everybody again. May be told before :meth:`open`; forgotten with :meth:`close`. False: the
        moment is too short to go by, or the network that does it can't be used: everybody is heard then."""
        if likely is not None:
            self.expect(likely)
        one = self._one
        if moment is None:
            if one is not None:
                with self._lock:
                    one.follower.follow(None)
                    one.attention.reset()
            return True
        if more and one is not None and one.follower.following:
            with self._lock:
                return one.follower.learn(moment, voiceprint)
        try:
            if self._follow_net is None:
                self._follow_net = FollowNet()
            new = OneVoice(Follower(self._follow_net))
            if not new.follower.follow(moment, voiceprint):  # (it takes a while: the ears go on meanwhile)
                return False
        except Exception as e:  # noqa: BLE001 - better everybody than nobody at all
            log.warning("LittleBot's ears can't follow one voice, so they hear everybody (%s: %s)", type(e).__name__, e)
            self._with_nobody()
            return False
        with self._lock:
            self._one = new
            if self._likely is not None:
                new.attention.expect(self._likely)
        return True

    def told(self, theirs: bool) -> None:
        """Whoever is talking now is the one whose conversation it is, or isn't: a voiceprint can tell after a second of
        it (:attr:`Piece.room`), and the ears were wrong. What they say from now on is handed over, or left out."""
        with self._lock:
            if self._one is not None:
                self._one.attention.told(theirs)

    def expect(self, likely: float) -> None:
        """How likely it is that whoever talks next is the one voice it follows (the logarithm of the odds): the more
        people are around, the less."""
        with self._lock:
            self._likely = likely
            if self._one is not None:
                self._one.attention.expect(likely)

    def drop(self) -> None:
        """Forget what the voice still wanted to say (they are heard, or asked it to be quiet)."""
        self.voice.clear()
        self._release(meant=True)

    def carry_on(self, nobody: bool = False) -> None:
        """It wasn't meant for LittleBot, or (``nobody``) there was no one at all: the voice goes on, from the pause
        before the words it was stopped in."""
        if self.talk_over.state == HELD and self._now() - self._held_at < AGAIN_WITHIN_S:
            self.voice.rewind(self._soft / self.out_rate, AGAIN_S)
        self._release(meant=False if nobody else None)

    def _release(self, meant: bool | None) -> None:
        with self._lock:
            self.talk_over.release(meant)
            self._hears_out = False
            self._set_goal()

    def stop_now(self, at: float, said: str, own: bool = False, highest_hz: float | None = None,
                 sure: bool = False) -> None:
        """The stop word ``said`` was understood in what was heard at ``at``: the voice stops now, and the event
        "stopped" tells so, or "unheard" when nobody was talking then (it was LittleBot's own voice), or only a small
        child with a voice above ``highest_hz``. ``own``: the voice said that word itself lately; ``sure``: only passed
        on. The same word may be told twice (the ears know it at once, speech recognition a second later): it counts
        once."""
        with self._lock:
            if abs(at - self._told_at) < SAME_WORD_S:
                return
            if own and any(self._lately.best(kind, at - SPOTTED_BEFORE_S)[0] >= SPOTTED_MAYBE for kind in SAID):
                own = False  # the ears tell LittleBot's voice from a person's: this one came from the room
            was = self.talk_over.state
            talk = self.talk_over.stop_now(at, own, highest_hz)
            if talk is None:
                child = next((t for t in self.talk_over.talking_at(at) if t.sounds_young), None)
                self._emit("unheard", {"said": said, "child_hz": round(child.pitch) if child is not None else 0})
                return
            self._told_at = at
            self._set_goal()
            if was != HELD:
                self._begin(talk, self._now(), said=said)
            self._emit("stopped", {"said": said, "number": talk.number, "young": talk.sounds_young,
                                   "pitch_hz": round(talk.pitch), "sure": sure})

    def judge(self, number: int, *, stops: bool, name: str | None = None, why: str = "") -> None:
        """Voice recognition's answer to a "who" event."""
        with self._lock:
            mistaken = self.talk_over.judge(number, stops=stops, name=name, why=why)
        if mistaken:
            self._emit("mistaken", {"number": number, "why": why})

    def understood(self, level: float | None = None) -> None:
        """What was said last was meant for LittleBot: people here talk about this loud."""
        with self._lock:
            if level is None:  # the loudest of the last seconds: there may be a television in the next room as well
                since = self._now() - UNDERSTOOD_WITHIN_S
                level = max((t.level for t in (self.talk_over.talk, *self.talk_over.recent)
                             if t is not None and t.last >= since and t.speech_s >= UNDERSTOOD_S), default=None)
            if level:
                self.talk_over.usual.learn(level)

    def mute(self) -> None:
        """Silence at once, and nothing more from the voice (hang-up, safety) until :meth:`unmute`."""
        self._muted = True
        self.voice.clear()
        self._no_chimes()
        self.mouths.clear()

    def unmute(self) -> None:
        self._muted = False

    # ------------------------------------------------------------ the speaker (PortAudio's thread)
    def _set_goal(self) -> None:
        over = self.talk_over
        self._goal = 0.0 if over.state == HELD else 10 ** (-DUCK_DB * over.softer / 20.0) if over.softer else 1.0

    def _play_cb(self, outdata: Any, frames: int, time_info: Any, status: Any) -> None:
        now = self.speaker_at = self._now()
        if status and getattr(status, "output_underflow", False):
            self.underflows += 1
        heard_at = now + _output_delay(time_info, self._out_stream)
        goal, gain = self._goal, self._gain
        if self._muted or (goal <= 0.0 and gain <= 0.0):  # held: the voice waits where it is
            x = np.zeros(frames, dtype=np.float32)
        else:
            x = self.voice.pull(frames)
            self._soft = self._soft + frames if goal < 1.0 else 0
        if goal != gain:
            x = x * self._ramp(goal, gain, frames, heard_at)
        elif gain != 1.0:
            x = x * np.float32(gain)
        self.level = float(np.sqrt(np.dot(x, x) / frames)) if frames else 0.0
        self._played.append((heard_at, x))
        if self._chimes:
            x = x + self._next_chime(frames)
        volume = max(0.0, min(1.0, self.volume))
        if volume != self._vol:
            y = x * np.linspace(self._vol, volume, frames, dtype=np.float32)
            self._vol = volume
        else:
            y = x * np.float32(volume)
        if self._reference is not None:
            self._reference.played(y, heard_at)
        outdata[:] = y[:, None] if self._out_channels == 1 else np.repeat(y[:, None], self._out_channels, axis=1)

    def _ramp(self, goal: float, gain: float, frames: int, heard_at: float) -> np.ndarray:
        """The voice's loudness on its way from ``gain`` to ``goal`` during this block."""
        down = goal < gain
        step = (-1.0 / DOWN_S if down else 1.0 / UP_S) / self.out_rate
        ramp = gain + step * np.arange(1, frames + 1, dtype=np.float32)
        ramp = np.maximum(ramp, goal) if down else np.minimum(ramp, goal)
        self._gain = float(ramp[-1])
        if self._gain > LOW:
            self._low_since = None
        elif self._low_since is None:
            self._low_since = heard_at + int(np.argmax(ramp <= LOW)) / self.out_rate
        return ramp

    # ------------------------------------------------------------ the microphone
    def _record_cb(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:  # PortAudio's thread
        now = self.mic_at = self._now()
        if status and getattr(status, "input_overflow", False):
            self.overflows += 1
        at = now - _input_delay(time_info, frames / max(1, self.mic_rate))
        block = np.array(indata[:, 0], dtype=np.int16, copy=True)
        if self._threaded:
            self._blocks.put((block, at))
        else:
            self._hear(block, at)

    def _work(self) -> None:
        blocks = self._blocks
        while True:
            item = blocks.get()
            if item is None:
                return
            if blocks.qsize() > LATE_BLOCKS:  # the computer is far too busy: better a hole than a growing delay
                while blocks.qsize() > KEEP_BLOCKS and item is not None:
                    self.late_blocks += 1
                    if self._reference is not None:
                        self._reference.skip(round(len(item[0]) * EARS_RATE / self.mic_rate))
                    item = blocks.get()
                if item is None:
                    return
            began = time.perf_counter()
            try:
                self._hear(*item)
            except Exception:  # noqa: BLE001 - this block is lost; if it goes on, no piece arrives, and that is noticed
                log.warning("the ears stumbled", exc_info=self.stumbles == 0)
                self.stumbles += 1
            self.busy_s += time.perf_counter() - began

    def _hear(self, block: np.ndarray, at: float) -> None:
        x = block.astype(np.float32) / 32768.0
        self._mic_level = float(np.sqrt(np.dot(x, x) / len(x))) if len(x) else 0.0
        if self.mic_gain != 1.0:
            x = x * np.float32(self.mic_gain)  # not cut off at 1: a cut-off echo can't be taken out any more
        assert self._to_ears is not None
        x = np.concatenate([self._pending, self._to_ears.step(x)])
        end = at + len(block) / self.mic_rate
        used = len(x) // HOP * HOP
        for i in range(0, used, HOP):
            self._hop(x[i:i + HOP], end - (len(x) - i) / EARS_RATE)
        self._pending = x[used:]

    def _hop(self, mic: np.ndarray, at: float) -> None:
        """10 ms of the microphone that began at ``at``."""
        audio, level, since = mic, 0.0, float("inf")
        talk: float | None = 0.0
        words: np.ndarray | None = None
        if self._failed < FAILURES:
            try:
                assert self._reference is not None
                heard = self._ears.step(self._reference.read(HOP, at), mic)
                audio, talk, level, words = heard.audio, heard.talk, heard.level, heard.words
                since = heard.since_played
                shaken = self._shaken.step(at, self._reference.jumps, self._ears.moved, self.late_blocks)
                if shaken or self._ears.delay is None and since < UNSURE_S:
                    talk, words = None, None  # a hole in the sound, a new device's first second: echo or a person?
                self._failed = 0
            except Exception:  # noqa: BLE001 - the conversation must go on, if need be one at a time
                self._failed += 1
                log.warning("the ears failed (%d)", self._failed, exc_info=self._failed == 1)
                if self._failed == FAILURES:
                    self._emit("deaf", {})
        if self._failed:
            since = at - self.voice_heard_at if self.level < 1e-3 else 0.0
        self._move_mouth()
        voice_on = since < TAIL_S and at < self._rings_until()
        audio = self.loudness.step(audio, level, None if voice_on else talk)
        self._heard.append(audio)
        with self._lock:
            self._decide(audio, self._of_one_voice(audio), talk, level, at, voice_on)
            if words is not None:
                self._spot(words, at, voice_on)
            self._out.append(self._box.take(self.settings.burst))
        self._room.append(audio)
        self._voice_on |= voice_on
        if len(self._out) == HOPS:
            self._hand_over(at)

    def _of_one_voice(self, audio: np.ndarray) -> np.ndarray:
        """What the voice that counts says in it (heard a moment ago), or all of it when everybody counts."""
        if self._one is None:
            return audio
        try:
            return self._one.step(audio)
        except Exception:  # noqa: BLE001 - then everybody is heard again, as without it
            log.warning("following one voice failed", exc_info=True)
            self._one = None
            return audio

    def _rings_until(self) -> float:
        """Until when the microphone may still hear LittleBot's voice; whatever else the speaker played isn't it."""
        ahead = self._reference.ahead_s if self._reference is not None else AHEAD_S
        delay = self.delay
        late = MAX_DELAY_S if delay is None else max(0.0, delay / EARS_RATE - ahead)
        return self.voice_heard_at + late + TAIL_S + RINGS_S

    def _decide(self, audio: np.ndarray, theirs: np.ndarray, likely: float | None, level: float, at: float,
                voice_on: bool) -> None:
        """``audio``: 10 ms of the room; ``theirs``: of the one voice that counts."""
        over = self.talk_over
        one = self._one if self._one is not None and self._one.follower.following else None
        whose = one if not self.settings.anybody_stops else None  # only this voice may talk over it
        pitch = self._pitch.step(audio, likely is not None and likely >= over.s.likely)
        before = over.state
        what = over.step(likely, level, at, voice_on=voice_on and self.settings.can_stop,
                         turned_down=self._is_low(at), pitch=pitch, theirs=True if whose is None else whose.talking,
                         since_s=0.0 if whose is None else whose.attention.since_s,
                         clearly=whose is None or whose.attention.clearly)
        talk = over.talk
        speech = talk is not None and at - talk.last < 0.1
        self._talking |= speech and (one is None or one.state != SHUT)
        self._left_out |= one is not None and one.state == SHUT
        self._held_back |= one is not None and one.state == WAITING
        self._box.add(theirs, speech)
        self._set_goal()
        if what == "hold" and talk is not None:
            self._begin(talk, at)
        elif what == "duck" and talk is not None:
            self._emit("ducked", {"number": talk.number})
        elif what == "back" and before == DUCKED:
            self._emit("back", {})
        self._ask_who(talk, voice_on and self.settings.can_stop, at)
        wanted = self.settings.always_open or not voice_on or over.state == HELD or self._hears_out
        state = one.state if one is not None and self.settings.leave_out else OPEN
        if not wanted or state == SHUT:
            self._box.finish()
        elif state == WAITING:
            self._box.wait()
        else:
            self._box.open(self._began(talk, at))
        self._sent |= self._box.is_open

    def _named(self, at: float) -> None:
        """Somebody said LittleBot's name: the one it listens to, or somebody else who wants to talk with it now. The two
        moments of the same words are compared for that (who seems to be talking depends on who was expected to)."""
        one = self._one
        if one is None or not one.follower.following:
            return
        moment = last_said(self._last_heard(NAMED_S))
        new = OneVoice(Follower(self._follow_net))
        if not new.follower.follow(moment):
            return
        alike = one.follower.alike(new.follower)
        if alike >= NAMED_SAME:  # it is still the same one, and here is another moment of their voice
            one.follower.learn(moment)
            self._emit("named", {"samples": moment, "them": True, "alike": round(alike, 2)})
            return
        if not self.settings.named_takes_over:
            return
        self._one, self._likely = new, None
        if self.settings.leave_out:
            for audio in list(self._heard)[-round(NAMED_AFTER_S * EARS_RATE / HOP):]:  # they went on in the same breath
                self._box.add(new.step(audio), True)
            self._box.open(NAMED_AFTER_S)
        self._emit("named", {"samples": moment, "them": False, "alike": round(alike, 2)})

    def _began(self, talk: Talk | None, at: float) -> float:
        """What is being said began so many seconds ago (0: nobody is talking)."""
        since = at - talk.onset + LEAD_S if talk is not None else 0.0
        one = self._one
        if one is None or not one.follower.following or not self.settings.leave_out:
            return since
        return min(since, one.attention.since_s + LATE_S) if since else one.attention.since_s

    def _spot(self, words: np.ndarray, at: float, voice_on: bool) -> None:
        """A stop word the ears know themselves (ears/words.py): there is no waiting for speech recognition. Or
        LittleBot's name, while it listens to one voice only: somebody else wants to talk with it now."""
        self._lately.add(words, at)
        held = self.talk_over.state == HELD
        if words[NAME] >= NAMED_SURE and at - self._named_at >= NAMED_AGAIN_S:
            self._named_at = at
            self.talk_over.meant(at)
            self._named(at)
            if voice_on and not held and self.settings.words_stop and self._voice_s >= NEW_S:
                self.stop_now(at, HEY)
        if voice_on:
            self._voice_s += STEP_S
        if not self.settings.words_stop or not (held or voice_on and self._voice_s >= NEW_S):
            return
        talks = self.talk_over.talking_at(at)
        hit = self._hits.step(words, at, talks[0].evidence) if talks else None
        if hit is not None:
            self.stop_now(at, SAID[hit.kind], highest_hz=CHILDS[hit.kind])

    def _begin(self, talk: Talk, at: float, said: str = "") -> None:
        """Somebody stopped the voice, or (``through``) is heard out while it talks on ("soft")."""
        soft = self.talk_over.state != HELD
        if soft:
            self._hears_out = True
        else:
            self._held_at = self._now()
            self.mouths.clear()
        if talk.theirs is not False:  # (somebody else's "stop": the rest of what they say isn't handed over)
            self._box.open(self._began(talk, at))
        self._emit("interrupted", {"number": talk.number, "speech_s": round(talk.speech_s, 2),
                                   "after_s": round(at - talk.over, 2), "pitch_hz": round(talk.pitch),
                                   "name": talk.name, "level": round(talk.level, 4), "said": said, "soft": soft})

    def _is_low(self, at: float) -> bool:
        """What the microphone heard at ``at`` had the voice turned down already."""
        since = self._low_since
        if since is None:
            return False
        delay = self.delay
        ahead = self._reference.ahead_s if self._reference is not None else AHEAD_S
        return at >= since + max(0.0, (delay or 0) / EARS_RATE - ahead)

    def _ask_who(self, talk: Talk | None, voice_on: bool, at: float) -> None:
        if (talk is None or not voice_on or talk.speech_s < WHO_AFTER_S or talk.number in self._asked
                or self.talk_over.is_far(talk)):
            return
        self._asked.add(talk.number)
        self._emit("who", {"number": talk.number, "samples": self._last_heard(at - talk.onset + 0.05)})

    def _last_heard(self, seconds: float) -> np.ndarray:
        """The last ``seconds`` of the room (at most KEEP_S)."""
        blocks = list(self._heard)[-max(1, round(seconds * EARS_RATE / HOP)):]
        return np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.float32)

    def _hand_over(self, at: float) -> None:
        send, room = np.concatenate(self._out), np.concatenate(self._room)
        if self._to_call is not None:
            send = self._to_call.step(send)
        piece = Piece(send=_int16(send), room=_int16(room), at=at, sent=self._sent, voice_on=self._voice_on,
                      talking=self._talking, level=self._mic_level, turned=self.loudness.gain,
                      left_out=self._left_out, held_back=self._held_back)
        if self._one is not None and self._one.follower.following:
            piece.them, piece.others = self._one.them, self._one.others
        self._out.clear()
        self._room.clear()
        self._talking = self._sent = self._voice_on = self._left_out = self._held_back = False
        try:
            self._on_piece(piece)
        except Exception:  # noqa: BLE001 - the owner's trouble must not stop the ears
            log.debug("handing a piece over failed", exc_info=True)

    def _emit(self, what: str, info: dict[str, Any]) -> None:
        try:
            self._on_event(what, info)
        except Exception:  # noqa: BLE001
            log.debug("event %r failed", what, exc_info=True)

    def _move_mouth(self) -> None:
        """The mouth shapes of what was just given to the speaker (here, not in the speaker's own callback)."""
        while self._played:
            heard_at, x = self._played.popleft()
            est = self._visemes
            if est is None or est.sample_rate != self.out_rate:
                est = self._visemes = dsp.VisemeEstimator(self.out_rate)
            try:
                level, shape = est.process(x) if len(x) else (0.0, "closed")
            except Exception:  # noqa: BLE001 - only the lips
                level, shape = 0.0, "closed"
            if float(np.dot(x, x)) / max(1, len(x)) >= 1e-6:
                self.voice_heard_at = heard_at + len(x) / self.out_rate
            self.mouths.append((heard_at, level, shape))

    @property
    def state(self) -> str:
        """clear, ducked or held (talk_over.py)."""
        return self.talk_over.state

    def counts(self) -> dict[str, float]:
        """How it went so far, for the log and the dashboard (numbers only)."""
        ref = self._reference
        return {"gaps": self.voice.gaps, "gap_ms": round(self.voice.gap_s * 1000), "underflows": self.underflows,
                "overflows": self.overflows, "late_blocks": self.late_blocks, "busy_s": round(self.busy_s, 2),
                "ducks": self.talk_over.ducks, "holds": self.talk_over.holds, "jumps": ref.jumps if ref else 0,
                "drift_ppm": round(self.drift * 1e6, 1), "delay": self.delay if self.delay is not None else -1,
                "moved": getattr(self._ears, "moved", 0),
                "usual_level": round(self.talk_over.usual.level or 0.0, 5),
                "loud": round(self.loud or 0.0, 5),
                "reserve_ms": round(self.voice.target_s * 1000)}


class Shaken:
    """Was a piece of the sound lost a moment ago (a device ran dry, the computer was too busy), or did the echo turn
    out to come later than thought? The echo filter then has to find its place again, and until it has, what it leaves
    of LittleBot's own voice sounds like somebody."""

    def __init__(self) -> None:
        self._counts: tuple[int, ...] | None = None
        self._until = float("-inf")

    def step(self, at: float, *counts: int) -> bool:
        """``counts``: whatever goes up when that happens."""
        if counts != self._counts:
            if self._counts is not None:
                self._until = at + SHAKEN_S
            self._counts = counts
        return at < self._until


class _Pitch:
    """The pitch of the last 40 ms, every 20 ms while somebody may be talking."""

    def __init__(self) -> None:
        self._last = np.zeros(4 * HOP, dtype=np.float32)
        self._even = False

    def step(self, audio: np.ndarray, wanted: bool) -> float:
        self._last[:-HOP] = self._last[HOP:]
        self._last[-HOP:] = audio
        self._even = not self._even
        if not wanted or not self._even:
            return 0.0
        return voice_pitch(self._last.reshape(-1, 2).mean(axis=1), EARS_RATE // 2)  # 8 kHz is plenty for a pitch


def _int16(x: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(x * 32767.0), -32768, 32767).astype(np.int16)


def _latency(stream: Any) -> float:
    try:
        return max(0.0, float(getattr(stream, "latency", 0.0) or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _output_delay(time_info: Any, stream: Any) -> float:
    """Seconds until the block being filled is heard: PortAudio's DAC time, else the stream's latency."""
    try:
        delay = float(time_info.outputBufferDacTime) - float(time_info.currentTime)
        if 0.0 < delay <= MAX_DELAY_S:
            return delay
    except Exception:  # noqa: BLE001 - no timing (some hosts, fakes)
        pass
    latency = _latency(stream)
    return latency if latency <= MAX_DELAY_S else 0.0


def _input_delay(time_info: Any, block_s: float) -> float:
    """Seconds since the first sample of the block just received was heard."""
    try:
        delay = float(time_info.currentTime) - float(time_info.inputBufferAdcTime)
        if 0.0 < delay <= MAX_DELAY_S:
            return delay
    except Exception:  # noqa: BLE001
        pass
    return block_s


def _pick_rate(check: Callable[..., Any], d: dict[str, Any], rates: tuple[int, ...]) -> int:
    for rate in dict.fromkeys(r for r in rates if r > 0):
        try:
            check(device=d["index"], channels=1, samplerate=rate, dtype="int16")
            return rate
        except Exception:  # noqa: BLE001
            continue
    raise AudioDeviceError(f"{d['name']}: no usable sample rate")


def _pick_output(sd: Any, d: dict[str, Any]) -> tuple[int, int]:
    rates = dev._rate_candidates(RATE, d.get("default_samplerate") or 0)  # noqa: SLF001
    for channels in (1, 2):
        if channels > max(1, int(d.get("max_output_channels") or 1)):
            continue
        for rate in rates:
            try:
                sd.check_output_settings(device=d["index"], channels=channels, samplerate=rate, dtype="float32")
                return rate, channels
            except Exception:  # noqa: BLE001
                continue
    raise AudioDeviceError(f"{d['name']}: no usable sample rate / channel layout")
