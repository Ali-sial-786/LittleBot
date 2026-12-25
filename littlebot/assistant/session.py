"""One voice session: from the wake word until LittleBot stops listening for follow-ups.

::

    wake word ─▶ open the call audio (LiveAudio: full duplex, echo gate, barge-in, lip-sync)
             ─▶ speech-to-text stream (what was said with the wake word first, then the microphone)
    end of their turn ─▶ instant intent? ─▶ a voice game's move? ─▶ the brain (one streamed call)
             ─▶ each sentence to text-to-speech as soon as it is written ─▶ the speaker
    answer heard ─▶ listen for a follow-up (``assistant.follow_up_seconds``, no wake word) ─▶ … ─▶ quiet: end

Talking over LittleBot (barge-in, with echo cancelling as for GPT-Live): the call audio holds the voice the moment
a grown-up's voice is heard over it; their first words from speech-to-text confirm it (``barge_in_heard``), and
the answer being said is dropped and the new turn answered. "Stop" (the call audio's stop words) quiets it at once.
Words said while LittleBot is still thinking (before it speaks) are added to the question instead.

Whose conversation it is (``assistant.listen_to``, one_to_one.py): whoever said "Hey LittleBot" has it to the end. Only
their voice is heard, answered and may talk over it (stop words: anyone); somebody else gets it by saying the wake word
too. Somebody it has never heard before is answered like anyone, and then asked for their name (meeting.py).

Who has the floor (``assistant.first_speaker``, floor.py), where the voices can't be told apart (no voice recognition
and not LittleBot's own ears) or everybody may talk: the first voice of a round is answered as soon as THAT voice stops,
even in a busy room with others still talking; other people's turns are ignored while it answers, only that voice can
talk over it (stop words: anyone), and once the answer was said anyone may talk again.

Take-overs (a video, an activity, sleep) asked for in a turn start once the answer was said and the session has
handed the speaker, microphone and screen back (``AssistantService`` runs ``run_pending``).

Nothing is recorded: audio passes through in-memory buffers only; the words are kept in RAM for the follow-ups
(``AssistantService.history``) and never written anywhere (only LittleBot's own jokes are kept, jokes.py).
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import dataclasses
import logging
import re
import time
from typing import Any, Sequence

import numpy as np

from littlebot.assistant import alone, care, intents, people
from littlebot.assistant import events as ev
from littlebot.assistant.agent import QUIET_TOOLS, card_clearer
from littlebot.assistant.floor import Floor
from littlebot.assistant.floor import profile as voice_profile
from littlebot.assistant.meeting import TOOL as REMEMBER_PERSON
from littlebot.assistant.meeting import KNOWN, Meeting, Strangers, wording
from littlebot.assistant.one_to_one import NOT_US, OneToOne, wake_phrase
from littlebot.assistant.stt.endpoint import pause_needed_ms
from littlebot.assistant.sentences import Sentence
from littlebot.assistant.speech import STT_RATE, STTEvent
from littlebot.assistant.voice_out import VoiceOut
from littlebot.audio.duplex import HEY
from littlebot.core.arbiter import Priority, Resource
from littlebot.core.events import Topics
from littlebot.core.state import RobotState

log = logging.getLogger("littlebot.assistant")

OWNER = "assistant"
POLL_S = 0.05
THINKING_AFTER_S = 0.9  # a tool still running after this long: the soft thinking sound (again every REPEAT)
THINKING_REPEAT_S = 2.2
QUESTION_FOLLOW_UP_S = 10.0  # LittleBot asked them something: wait at least this long for the answer
# A voice game is waiting for an answer (trivia, hangman ...): thinking takes longer than a follow-up does, and the chat
# used to end after 8 s with the question still on the screen; nothing then heard the answer (the robot, 2026-12-10).
GAME_FOLLOW_UP_S = 45.0
CHILD_FOLLOW_UP_S = 15.0  # ... and a child that long: they take their time to answer
MET_FRESH_S = 20.0  # "you last talked with Sam a week ago" is told this long after they are first recognised
HEARD_KEEP_S = 12.0  # the microphone kept (in memory only) to recognise whose voice a turn was
IDENTIFY_TIMEOUT_S = 3.0
IDENTIFY_WAIT_S = 2.5  # something meant for one person waits this long for the voice check of the turn just heard
ASK_WAIT_S = 0.5  # "What's your name?" so long after the answer was written (it is still being said then)
NOTICED_S = 1.0  # they talk: speech-to-text notices within this
FAMILY_TURN_WAIT_S = 0.25  # an answer waits this long at most for "is this one of the family's voices?"
CUE_ECHO_S = 0.6  # after the "listening" sound: its echo, and the speaker's own delay
SPECULATION_MAX_S = 8.0  # an early answer whose turn is neither confirmed nor resumed by then is dropped
# Instant intents that steer Spotify when it is what's playing on LittleBot (skills/spotify.py command()).
SPOTIFY_ACTIONS = {"pause": "pause", "resume": "resume", "skip": "next", "stop_media": "stop"}
STT_REOPENS = 3  # speech-to-text that fails this often in one session ends it
HEARING_GRACE_S = 2.0  # a turn that never ends (noise): finished after max_turn_seconds + this
_QUIET_STARTS: set[asyncio.Task[Any]] = set()  # quiet starts (Spotify) still going when their session ends
ECHO_MEMORY_S = 20.0  # what LittleBot said this recently may come back through the microphone
ECHO_SHARE = 0.8  # a turn whose words are mostly LittleBot's own recent words is its echo, not them
# ... but only words of sentences still being said (or just over: the echo, then speech-to-text's lag) when their
# turn began: "turn the volume down a bit", said 1.3 s after LittleBot's "Turning the volume down a bit." ended, was
# ignored as its own voice (the robot, 2026-10-31)
ECHO_LAG_S = 1.5
# Heard as it was cut off, one or two words, every one of them in what LittleBot said this recently, are its echo too
# ("One sec." heard back cut its own answer off; the robot, 2026-10-31) - unless one is a word people cut in with.
SHORT_ECHO_S = 2.5
SAYING_BYE_IGNORES = 2  # a turn of this many words or fewer while it says goodbye: the rest of "thanks, bye"
SPOKEN_CPS = 14.0  # characters a second, about, as Cartesia speaks: when a sentence that started then ended
THEIR_WORDS = frozenset("stop wait no nope yes yeah yep shh quiet pause cancel enough next skip okay ok hold hang "
                        "hey bye thanks".split())
PAUSE_WORDS = frozenset({"wait", "wait a second", "wait a minute", "hold on", "hang on", "pause"})
# A turn of only these, heard in a pause of an answer with more still to say and nobody cutting in, is no new turn:
# a "Yes." nobody said (in a pause between its sentences: the microphone opens then) cut the answer about Kublai
# Khan off (the robot, 2026-11-02), and a "yeah" said while listening would have done the same.
ASIDE_WORDS = frozenset("yes yeah yep yup ya okay ok mm mhm mmhmm hmm hm uh huh um oh ah aha right sure cool nice wow "
                        "alright".split())
ASIDE_MAX_WORDS = 3
# One or two words speech-to-text itself wasn't sure of, heard while its voice is held for a cut-in: a sigh, a cough,
# a grunt or its own echo, made into a word. "Mom." (a contact's name, so listened for) was made of a sound over the
# right answer about Alexander the Great: the answer was dropped and it offered to call Mom (the robot, 2026-12-10).
# Never these: said on their own they are meant, sure or not.
NOISE_MAX_WORDS = 2
NEVER_NOISE = frozenset("stop wait pause quiet enough shh shush hush no nope louder quieter next skip repeat again "
                        "cancel help hey hello littlebot bot".split())
NO_WORDS_TURN_S = 4.0  # a turn with no words at all after this long was a noise: listening goes on as before
CUT_IN_NOTE_S = 15.0  # a turn this soon after they talked over the voice is for LittleBot (_turn_notes)
# A short turn just after they cut in ("No," "Wait," "No, stop"): they mostly go on after a breath, but the turn had
# ended and "No." got "Understood." (the robot, 2026-11-02). Its answer is made at once but said only after
# CUT_IN_HOLD_S with no new words and nothing loud (CUT_IN_HOLD_MAX_S at most); what they say meanwhile joins the turn.
CUT_IN_HOLD_WORDS = 4
CUT_IN_HOLD_S = 1.2
CUT_IN_HOLD_MAX_S = 4.0
# A turn speech-to-text ended mid-sentence on its quiet limit (STTEvent.cut_off: "So then what did they"): the same,
# this long. It was answered with 'Probably "So then what did they use it for?"' (the robot, 2026-11-02).
CUT_OFF_HOLD_S = 0.8
# ... and a turn ending on a word that can't end a sentence ("the difference between Kublai Khan and"): they are
# thinking of the next word. 0.8 s answered "between Kublai Khan and" with a card about Kublai Khan alone (the robot,
# 2026-11-02); at most CUT_IN_HOLD_MAX_S in all.
DANGLING_HOLD_S = 2.5
DANGLING_WORDS = frozenset("and or but nor between versus vs than the a an my your his her their our um uh er because "
                           "if".split())  # (not "of", "to", "is", "on": "what's it made of", "turn it on" are done)
CARRY_OVERLAP_S = 0.02  # the call keeps this much from before the wake word's carry ended (a few ms twice, not lost)
EARS_RETRY_S = 1.0  # LittleBot's own ears that didn't open beside the wake word get so long once it has let go
# What was said with the wake word goes to speech-to-text at once, which works through it at about real time: its
# pauses (after "hey little bot,") are shortened to CARRY_PAUSE_S so the end of their turn isn't later for them
# (on the robot's clips, 2026-10-31, 0.1 s instead of 0.25 s ended turns another 0.1-0.4 s sooner).
CARRY_PAUSE_S = 0.15
CARRY_QUIET_RMS = 0.015  # a 20 ms frame quieter than this is a pause (the echo-cancelled microphone's floor: ~0.002)
# ... when it is also near the quietest of what was sent (within CARRY_QUIET_OVER of its quietest tenth) and far under
# the loudest (CARRY_QUIET_SHARE of it, 20 dB); what is under CARRY_QUIET_MIN (twice that floor) always is one. A
# quiet voice is under CARRY_QUIET_RMS itself (a child across the room; the echo-cancelled microphone at a sixth of
# the USB microphone's level, scripts/watch_mic.py, 2026-12-05): its words were cut out as pauses.
CARRY_QUIET_OVER = 3.0
CARRY_QUIET_SHARE = 0.1
CARRY_QUIET_MIN = 0.004
# The microphone is read from the moment the call audio has it; what it hears until speech-to-text is open (and what
# was said with the wake word has gone first) waits here, in memory, at most this long (the call audio itself keeps
# only the last second: with speech-to-text a second late, the start of their question was lost).
HELD_MAX_S = 10.0
CLIPPED = 0.99  # a sample this near full scale is clipped (the "assistant no turn:" log line counts them)
# Told to stop (a stop intent, a stop word over the voice, the brain's end_conversation): this short sound, and
# LittleBot goes to sleep at once instead of waiting idle for system.sleep_after_idle_minutes (the owner's ask,
# 2026-11-03). The wake word still wakes it.
STOP_SOUND = "listen_end"
STOP_SOUND_S = 0.35  # it is 0.3 s; the speaker stream's latency on top
VOICE_RMS = 0.01  # a 16 kHz chunk this loud is someone talking (the log says how long after it a turn ended)
# After Flux's "probably done" with an early answer ready: this long with no new words and nothing louder than
# LOUD_RMS (the echo-cancelled microphone's noise after speech reaches ~0.035) and their turn is ended at once.
FORCE_END_AFTER_S = 0.45
LOUD_RMS = 0.05
EXPRESSION_HOLD_S = 6.0
FLOOR_IDLE_S = 4.0  # the floor holder said nothing for this long and no answer is coming: anyone may talk
FLOOR_TALKING_S = 0.6  # the floor holder's voice heard this recently: they are still talking (an answer waits)
CHILD_PAUSE = 1.4  # a child's voice: children pause longer mid-sentence (busy_end_of_turn_ms x this)
SORRY = {
    "no_key": "My brain isn't set up yet.",
    "auth_error": "My brain's key was refused. Check it on the dashboard.",
    "offline": "I'm offline right now.",
    "cloud_off": "My internet brain is switched off in the privacy settings.",
}
SORRY_DEFAULT = "Sorry, I couldn't think of an answer just then. Try me again?"


class SessionFailed(Exception):
    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(detail or kind)
        self.kind = kind


class _Sent:
    """Sound that went to speech-to-text, as numbers only (never the sound): how much, how loud, how much of it
    clipped. For the log line of a session that ended without a turn (``VoiceSession._log_no_turn``)."""

    def __init__(self) -> None:
        self.n = self.clipped = self.voice_n = 0
        self.squares = 0.0
        self.peak = 0.0

    def add(self, y: np.ndarray) -> None:
        n = len(y)
        if not n:
            return
        self.n += n
        self.squares += float(np.dot(y, y))
        a = np.abs(y)
        self.peak = max(self.peak, float(a.max()))
        self.clipped += int(np.count_nonzero(a >= CLIPPED))
        frame = STT_RATE // 50  # 20 ms: louder than a quiet room (VOICE_RMS) frame by frame
        frames = n // frame
        if frames:
            rms = np.sqrt(np.mean(np.square(y[: frames * frame].reshape(frames, frame)), axis=1))
            self.voice_n += int(np.count_nonzero(rms >= VOICE_RMS)) * frame
        elif float(np.sqrt(np.mean(np.square(y)))) >= VOICE_RMS:
            self.voice_n += n

    @property
    def seconds(self) -> float:
        return self.n / float(STT_RATE)

    @property
    def rms(self) -> float:
        return float(np.sqrt(self.squares / self.n)) if self.n else 0.0

    @property
    def clipped_pct(self) -> float:
        return 100.0 * self.clipped / self.n if self.n else 0.0


class VoiceSession:
    def __init__(self, svc: Any, *, carry: Any = None, source: str = "wake") -> None:
        self.svc = svc
        self.ctx = svc.ctx
        self.cfg = svc.ctx.config.assistant
        self.carry = carry
        self.opening = ""  # said first, before listening for them (a game started from a button)
        self.question = ""  # their first words, tapped on the screen and not said (service.ask)
        self.source = source
        self.lease: Any = None
        self.audio: Any = None
        self.stt: Any = None
        self.stt_name = ""
        self.phase = "connecting"
        self.detail = "Getting ready..."
        self.error: str | None = None
        self.end_reason: str | None = None
        self.heard_user = False
        self._said_can = False  # what it still can do without the internet was told (once a conversation)
        self.connect_ms: int | None = None
        self.turns = 0
        self.barge_ins = 0
        self._cue_until = 0.0  # its own "listening" sound is in the room until then (play_sound, cue)
        self._cut_in_at: float | None = None  # when they last talked over the voice (their next turn is for it)
        self._cut_in_turn = False  # the turn being heard began by talking over the voice (or "wait")
        self._held: str | None = None  # a turn whose answer waits for more (CUT_IN_HOLD_S, CUT_OFF_HOLD_S)
        self._held_at = 0.0
        self._hold_s = 0.0
        self._held_cut_in = False  # (it was said just after cutting in)
        self._now = svc.now
        self._started = self._now()
        self._ended = asyncio.Event()
        self._events: asyncio.Queue[STTEvent] = asyncio.Queue()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._answer: asyncio.Task[Any] | None = None
        self._answer_text = ""
        self._answer_done: list[str] = []  # what the current answer's tools did (kept if they cut in)
        self._phrase_sent = False  # the wake phrase's sound went before their first words (_heard, phrase_first)
        self._voice: VoiceOut | None = None
        self._toolbox: Any = None
        self._hearing_since: float | None = None
        self._words_at: float | None = None  # the latest partial with words in the turn being heard
        self._voice_at: float | None = None  # the microphone last heard more than a quiet room, or their voice
        self._turn_ended_at = 0.0
        self._eager_at: float | None = None  # speech-to-text last said they were probably done (for the log)
        self._loud_at: float | None = None  # the microphone last heard surely someone talking (LOUD_RMS)
        self._said: collections.deque[tuple[float, str]] = collections.deque(maxlen=12)  # its own recent sentences
        self._deadline = self._started + self.cfg.first_words_seconds
        self._end_after: str | None = None  # end once the current answer was heard (said "bye")
        self._music_after = False  # music started under this answer: end once it was heard (the music comes up)
        self._unsure: tuple[str, ...] = ()  # the words speech-to-text wasn't sure of in their last turn
        self._quiet_end = False  # the brain called end_conversation: nothing more is said, and the session ends
        self._told_to_stop = False  # STOP_SOUND as it ends (_cleanup)
        self._handover: list[Any] = []  # take-overs to run after the session (a video, an activity ...)
        self._suspended = False
        self._our_state: RobotState | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._failed_stt: list[str] = []
        self._stt_chain: Any = None
        self._gate: asyncio.Event | None = None  # an early answer's: set once their turn really ended
        self._confirmed_at: float | None = None
        self._spec_at = 0.0
        self._mouths: list[VoiceOut] = []  # every VoiceOut made in this session (only the newest may talk)
        self.mouth_frames = 0  # lip-sync frames sent to the face in the current turn (its log line says how many)
        self._unsaid: list[str] = []  # announcements not said yet (busy until they are)
        self._say_tasks: set[asyncio.Task[Any]] = set()  # the announcements being said or waiting (drop_unsaid)
        self._saying = False
        # Who is talking (voice recognition, opt-in) and who is in view (face recognition, opt-in): for the brain.
        self.who: Any = None  # assistant.who.WhoTracker, made when voice or face recognition can be used
        self._claim: Any = None  # "I'm Ali" in the turn being recognised: its voiceprint is kept for Ali
        self._heard_audio: collections.deque[np.ndarray] = collections.deque()  # the last HEARD_KEEP_S, 16 kHz
        self._heard_n = 0
        self._faces: Any = None  # vision.faces.CallFaces while face recognition can look
        self._identifying: asyncio.Task[Any] | None = None  # the voice check of the turn just heard
        # Who said what, for each person's memories after the chat (people.py; RAM only, dropped with the session)
        self.diary = people.Diary()
        self._met: dict[int, float] = {}  # person id -> when they were first recognised in this session
        # Who has the floor this round (floor.py): the first voice is the one answered
        self._hands = self._hands_told = 0  # so often somebody else has taken the conversation over, and the brain was told
        self.floor: Floor | None = Floor(level_db=float(getattr(self.cfg, "floor_level_db", 12.0))) \
            if getattr(self.cfg, "first_speaker", True) else None
        # Whose conversation it is (one_to_one.py): whoever started it; None: everybody's (assistant.listen_to)
        self.one: OneToOne | None = None
        if str(getattr(self.cfg, "listen_to", "anyone")) != "anyone":
            self.one = OneToOne(voices=self._voices, spawn=self._spawn, on_voice=self._voice_told,
                                on_partner=self._with_somebody_else)
        # Somebody new is asked for their name (meeting.py); None: never (assistant.ask_names)
        self.meeting: Meeting | None = None
        if str(getattr(self.cfg, "listen_to", "anyone")) == "starter" and getattr(self.cfg, "ask_names", True):
            self.meeting = Meeting(getattr(svc, "strangers", None) or Strangers(self._now),
                                   robot_name=str(self.ctx.config.robot_name), child=_child_name(self.ctx))
        self._learned_first = ""  # somebody on the list has said who they are, and their voice is known from now on
        self._partial = ""  # the words so far in the turn being heard
        self._busy_end_at: float | None = None  # their turn was ended by the floor (others still talking) then
        # The microphone heard while speech-to-text can't take it yet (still opening, or opening again), 16 kHz
        self._held_audio: list[np.ndarray] = []
        self._held_n = 0
        self._mic_goes = False  # what was said with the wake word went first: the microphone follows it
        # Numbers for the log of a session that ends without a turn (_log_no_turn): never a word or a sound
        self._sent_carry = _Sent()  # what was said with the wake word, as sent
        self._sent_mic = _Sent()  # the microphone, as sent
        self._seen: collections.Counter[str] = collections.Counter()  # speech-to-text's events, by kind
        self._stt_errors: list[str] = []  # "assemblyai:closed"
        self._listening_at: float | None = None
        self._ended_at: float | None = None
        self._frame_at: float | None = None  # the microphone's latest frame
        self._gap_s = 0.0  # the longest wait for one
        self._held_lost_s = 0.0  # more than HELD_MAX_S waiting: dropped

    # ------------------------------------------------------------ status
    def snapshot(self) -> dict[str, Any]:
        return {"phase": self.phase, "detail": self.detail, "heard_user": self.heard_user, "turns": self.turns,
                "connect_ms": self.connect_ms, "stt": self.stt_name,
                "seconds": round(self._now() - self._started, 1),
                "barge_in": bool(getattr(self.audio, "barge_in_on", False))}

    def summary(self) -> dict[str, Any]:
        return {"connected": self.connect_ms is not None, "error": self.error, "ended_reason": self.end_reason,
                "heard_user": self.heard_user, "turns": self.turns, "barge_ins": self.barge_ins,
                "seconds": round(self._now() - self._started, 1), "ended_at": time.time(), "stt": self.stt_name}

    def end(self, reason: str) -> None:
        if not self._ended.is_set():
            self.end_reason = self.end_reason or reason
            self._ended_at = self._now()
            self._ended.set()

    @property
    def ended(self) -> bool:
        return self._ended.is_set()

    # ------------------------------------------------------------ run
    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        try:
            await self._open()
            if not self._ended.is_set():
                if self.opening.strip():
                    self.announce(self.opening)
                if self.question.strip():
                    self.ask(self.question)
                await self._main()
        except asyncio.CancelledError:
            self.end_reason = self.end_reason or "cancelled"
            raise
        except SessionFailed as e:
            self.error = e.kind
            log.warning("assistant: the session could not start (%s%s)", e.kind, f": {e}" if str(e) != e.kind else "")
        except Exception as e:  # noqa: BLE001 - always clean up and report
            name = type(e).__name__
            self.error = "audio" if name == "AudioDeviceError" else name
            log.exception("assistant: the session failed")
        finally:
            await self._cleanup()

    def _go_on_from_the_carry(self) -> None:
        """The wake word's carry has what was said until it let go of the microphone; the call keeps what came after."""
        until = getattr(self.carry, "heard_until", None)  # (known when LittleBot's own ears listened for it)
        sealed = getattr(self.carry, "sealed_at", None)
        hear_from = getattr(self.audio, "hear_from", None)
        if hear_from is not None and sealed is not None:
            hear_from(self.carry.until - CARRY_OVERLAP_S)
            return
        flush = getattr(self.audio, "flush_input", None)
        if flush is not None:
            since = until if until is not None else sealed
            flush(keep_s=time.monotonic() - since + CARRY_OVERLAP_S if since is not None else 0.0)

    async def _open(self) -> None:
        from littlebot.chatgpt.conversation_audio import open_audio  # noqa: PLC0415

        t0 = self._now()
        self._spawn(self._warm())  # the brain's and the voice's connections open while the microphone does
        audio_svc = self.ctx.audio
        self._set_phase("listening")
        self.audio = self.svc.audio_factory()
        self._begin_with_them()
        stt_ms: list[int] = []
        stt_open = asyncio.ensure_future(self._open_stt(stt_ms))  # speech-to-text connects while the audio opens
        try:
            early = False
            if self.carry is not None and hasattr(audio_svc, "suspend"):
                # The call audio opens while the wake word still listens (PipeWire shares the microphone), so
                # nothing said between the wake word letting go and the call's microphone opening (~150 ms) is lost.
                try:
                    await asyncio.to_thread(self.audio.open, self._loop)
                    early = True
                    self.svc.ears_failed = None
                    if hasattr(self.audio, "hear_from"):  # LittleBot's own ears know when they heard what
                        self.carry.taker_since = lambda: self.audio.heard_since
                    self.carry.taker_listens = True  # the wake word lets go at once, not at their next pause
                except Exception as e:  # noqa: BLE001 - a device only one stream may open: the old order
                    log.info("assistant: the call audio didn't open beside the wake word (%s); opening it after",
                             type(e).__name__)
                    with contextlib.suppress(Exception):
                        self.audio.close()
                    self.audio = self.svc.audio_factory()
                    if getattr(self.audio, "fallback", None) is not None:  # LittleBot's own ears: once more, and then
                        self.audio.open_retry_s = min(self.audio.open_retry_s, EARS_RETRY_S)  # without them
                    if self.one is not None:
                        self.one.attach(self.audio)
            t_audio = self._now()
            if hasattr(audio_svc, "suspend"):
                await audio_svc.suspend("assistant")
                self._suspended = True
                if early:
                    self._go_on_from_the_carry()
            t_lent = self._now()
            if not early:
                await open_audio(self, self._loop, self.svc, "assistant", self._ended.is_set)
                if self.one is not None and self.one.audio is not self.audio:
                    self.one.attach(self.audio)
                t_audio = self._now()
            # The microphone is read from now on: what it hears while speech-to-text is still opening waits in
            # _to_stt (the call audio keeps only its last second) and goes after what was said with the wake word.
            self._spawn(self._pump())
            self._log_devices()
            self._setup_barge_in()
            await stt_open
        finally:
            if not stt_open.done():
                stt_open.cancel()
        t_stt = self._now()
        self._who_woke()
        self._watch_faces()
        if self.carry is not None:  # what they said with the wake word goes first
            # the wake phrase itself before it: speech-to-text hears the sentence whole, not from the middle of "bot"
            # (heard as "not who was Kublai Khan"); _heard() takes it off the words
            take_phrase = getattr(self.carry, "take_phrase", None)
            phrase = np.asarray(take_phrase() if callable(take_phrase) else [], dtype=np.float32)
            samples = self.carry.take()
            rate = int(getattr(self.carry, "sample_rate", STT_RATE) or STT_RATE)
            if len(samples):
                from littlebot.audio import dsp  # noqa: PLC0415

                both = np.concatenate([phrase, np.asarray(samples, dtype=np.float32)])
                if self.one is not None:
                    both = await self.one.said_at_once(both, rate)
                self._floor_from_wake(both, rate)
                # speech-to-text works through it at about real time: the pause after the wake phrase only delays it
                short = _squeeze_quiet(both, rate, max(float(getattr(self.carry, "quiet_level", 0.0) or 0.0),
                                                       CARRY_QUIET_RMS))
                sent = dsp.resample(short, rate, STT_RATE)
                self._sent_carry.add(sent)
                await self.stt.feed(sent)
                self._phrase_sent = len(phrase) > 0
                log.info("assistant: %.1f s said with the wake word sent first (after %.1f s of the wake phrase; "
                         "%.1f s of pauses left out)", len(samples) / float(rate), len(phrase) / float(rate),
                         (len(both) - len(short)) / float(rate))
        self._mic_goes = True  # the microphone follows it: first what waited (_to_stt), then as it is heard
        self._spawn(self._watch())
        self._listening_at = self._now()
        self.connect_ms = int((self._listening_at - t0) * 1000)
        # The wait for their first words starts now, not at the wake word: after a slow start (the speaker busy,
        # speech-to-text a few seconds late) little or nothing of it was left.
        self._deadline = max(self._deadline, self._listening_at + self.cfg.first_words_seconds)
        self.detail = "Listening."
        audio_ms, lent_ms = ((t_audio - t0, t_lent - t_audio) if early else (t_audio - t_lent, t_lent - t0))
        log.info("assistant: listening %d ms after the wake word (speech-to-text: %s; call audio %d ms%s, devices lent "
                 "%d ms, speech-to-text %d ms beside them, waited for %d ms more)", self.connect_ms, self.stt_name,
                 int(audio_ms * 1000), " first" if early else "", int(lent_ms * 1000), stt_ms[0] if stt_ms else -1,
                 int((t_stt - max(t_audio, t_lent)) * 1000))
        self._publish(ev.SESSION, {"active": True, "source": self.source})

    def _log_devices(self) -> None:
        """Which microphone and speaker the session opened, and at what volume: the first thing to check when it
        talks (the face moves) but nothing is heard."""
        names = getattr(self.audio, "device_names", ("", ""))
        try:
            volume = float(self.ctx.settings.get("audio.volume", self.ctx.config.audio.speaker.volume))
        except (TypeError, ValueError):
            volume = -1.0
        log.info("assistant: microphone %s, speaker %s, volume %d%%%s", names[0] or "?", names[1] or "?",
                 round(volume * 100), " (TOO LOW TO HEAR: say 'volume 60')" if 0 <= volume < 0.08 else "")

    def _jokes_note(self, text: str) -> str:
        """The jokes it told lately, for a turn asking for one (jokes.py), or ""."""
        jokes = getattr(self.svc, "jokes", None)
        try:
            return jokes.note(text) if jokes is not None else ""
        except Exception:  # noqa: BLE001 - a note is optional
            return ""

    async def _warm(self) -> None:
        from littlebot.chatgpt.tools import RobotToolbox  # noqa: PLC0415

        try:  # the brain's prompt is cached for the first question too, as a turn sends it (Agent.warm)
            brain = self.svc.brain.warm(toolbox=RobotToolbox(self.ctx, mode="chat", defer=True),
                                        extra_tools=self._session_tools())
        except TypeError:  # a brain that only opens its connection
            brain = self.svc.brain.warm()
        jobs = [brain]
        warm_tts = getattr(self.svc.tts(), "warm", None)
        if warm_tts is not None:
            jobs.append(warm_tts())
        await asyncio.gather(*jobs, return_exceptions=True)

    async def _open_stt(self, took_ms: list[int] | None = None) -> None:
        """Open speech-to-text (the chain tries its providers in order; one that failed lately is skipped)."""
        t0 = self._now()
        if self._stt_chain is None:
            self._stt_chain = self.svc.stt_provider()
        chain = self._stt_chain
        if chain is None:
            raise SessionFailed("no_stt", "no speech-to-text is available")
        try:
            self.stt = await chain.open(self._on_stt)
        except Exception as e:  # noqa: BLE001 - SpeechError: none of them opened
            raise SessionFailed("stt_failed", str(getattr(e, "kind", "") or type(e).__name__)) from None
        self.stt_name = str(getattr(chain, "last_provider", None) or chain.name)
        if took_ms is not None:
            took_ms.append(int((self._now() - t0) * 1000))

    async def _refresh_keyterms(self) -> None:
        """After a turn: speech-to-text listens for the names in it too ("the Great Wall"), when it can change its
        keyterms mid-stream (Deepgram Flux's Configure)."""
        set_terms, terms = getattr(self.stt, "set_keyterms", None), getattr(self.svc, "keyterms", None)
        if set_terms is None or terms is None:
            return
        try:
            await set_terms(terms())
        except Exception:  # noqa: BLE001 - it hears as before
            log.debug("assistant: updating the keyterms failed", exc_info=True)

    def _on_stt(self, event: STTEvent) -> None:
        """From the STT provider (any thread): into the session's queue."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            if asyncio.get_running_loop() is loop:
                self._events.put_nowait(event)
                return
        except RuntimeError:
            pass
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(self._events.put_nowait, event)

    async def _pump(self) -> None:
        """The microphone, 16 kHz, into speech-to-text (the call audio's gate silences LittleBot's own voice)."""
        from littlebot.audio.dsp import StreamResampler  # noqa: PLC0415

        res = StreamResampler(int(getattr(self.audio, "frame_rate", 48000)), STT_RATE)
        while not self._ended.is_set():
            frame = await self.audio.read_frame()
            talking = getattr(self.audio, "frame_talking", None)  # LittleBot's own ears know; else it is guessed
            now = self._now()
            if self._frame_at is not None:
                self._gap_s = max(self._gap_s, now - self._frame_at)  # (for the log: a microphone that stuttered)
            self._frame_at = now
            x = np.asarray(frame, dtype=np.float32)
            if frame.dtype == np.int16:
                x = x / 32768.0
            y = res.process(x)
            if self.one is not None:
                y, talking = self.one.hear(y, talking)
            level = float(np.sqrt(np.mean(np.square(y)))) if len(y) else 0.0
            if level >= VOICE_RMS if talking is None else talking:
                self._voice_at = self._now()  # their voice (or a noise) was last heard now: the turn ends after it
            if level >= LOUD_RMS and talking is not False:
                self._loud_at = self._now()  # surely someone talking (louder than the room's noise ever is)
            carry = self.carry
            if carry is not None and getattr(carry, "levels_wanted", False):
                carry.heard(level, len(y) / STT_RATE, talking)  # the wake word still decides on its earcon
            if len(y) and self._voices() is not None:
                self._keep_heard(y)
            if len(y) and self.floor is not None:
                # Not while its own "listening" sound is in the room: with the echo canceller not settled yet that
                # sound comes back loud, and the floor learned IT as the voice to answer (about 400 Hz), so the
                # owner at 151 Hz couldn't talk over the answer ("not the voice it answers"; the robot, 2026-12-12).
                if self._now() >= self._cue_until:
                    self.floor.feed(y, self._now())
                self._floor_turn_end()
            if len(y):
                await self._to_stt(y)
            # Always a turn for everything else: with frames already waiting (the Pi busy, this loop behind) nothing
            # above waits, and the main loop stood still for as long as the microphone stayed ahead.
            await asyncio.sleep(0)

    async def _to_stt(self, y: np.ndarray) -> None:
        """The microphone (16 kHz) into speech-to-text. While it can't take it (still opening, what was said with
        the wake word not sent yet, opening again after a failure) it waits here, HELD_MAX_S at most, and goes
        first once it can: without its long pauses, like what was said with the wake word."""
        stt = self.stt
        if stt is None or not self._mic_goes:
            self._held_audio.append(y)
            self._held_n += len(y)
            while self._held_n - len(self._held_audio[0]) >= HELD_MAX_S * STT_RATE:
                gone = self._held_audio.pop(0)
                self._held_n -= len(gone)
                self._held_lost_s += len(gone) / float(STT_RATE)
            return
        if self._held_audio:
            waited = np.concatenate(self._held_audio)
            self._held_audio, self._held_n = [], 0
            y = np.concatenate([_squeeze_quiet(waited, STT_RATE, CARRY_QUIET_RMS), y])
        self._sent_mic.add(y)
        try:
            await stt.feed(y)
        except Exception as e:  # noqa: BLE001 - the provider died: the next one takes over
            await self._stt_failed(str(getattr(e, "kind", "") or type(e).__name__))

    async def _stt_failed(self, kind: str) -> None:
        if self._speculating():
            self._cut_answer(silence=True)  # its turn will never be confirmed now
        old, self.stt = self.stt, None
        self._failed_stt.append(self.stt_name)
        self._stt_errors.append(f"{self.stt_name}:{kind}"[:40])
        log.warning("assistant: speech-to-text %s failed (%s); switching", self.stt_name, kind)
        if old is not None:
            with contextlib.suppress(Exception):
                await old.aclose()
        if len(self._failed_stt) > STT_REOPENS:
            self.error = "stt_failed"
            self.end("speech-to-text kept failing")
            return
        try:
            await self._open_stt()
        except SessionFailed:
            self.error = "stt_failed"
            self.end("speech-to-text failed")

    # ------------------------------------------------------------ the main loop
    async def _main(self) -> None:
        while not self._ended.is_set():
            try:
                event = await asyncio.wait_for(self._events.get(), POLL_S * 4)
            except asyncio.TimeoutError:
                self._check_time()
                continue
            await self._on_event(event)
            self._check_time()

    def _busy(self) -> bool:
        return (self._answer is not None and not self._answer.done()) or self._hearing_since is not None or \
            bool(self._unsaid) or self._saying

    def _begins_to_talk(self, now: float) -> bool:
        """The one it is talking with has just begun to say something, and speech-to-text hasn't noticed yet; or somebody
        began before it was time to end, and it isn't clear yet whether it is them. (Whoever talks on and on, the
        television, doesn't keep the conversation open.)"""
        one = self.one
        if one is None or not one.following:
            return False
        return one.undecided_s > now - self._deadline or \
            (self._voice_at is not None and now - self._voice_at < NOTICED_S and self._voice_at > self._turn_ended_at)

    def _check_time(self) -> None:
        now = self._now()
        if self._speculating() and self._held is None and now - self._spec_at > SPECULATION_MAX_S:
            self._cut_answer()  # neither confirmed nor dropped by speech-to-text: never said
        if self._hearing_since is not None and self._words_at is None and \
                now - self._hearing_since > NO_WORDS_TURN_S:
            # speech-to-text started a turn on a noise and never ended it (seen with Flux on the robot, 2026-10-30):
            # no words came, so nobody is talking; listening as before (a real turn still ends with its words)
            log.info("assistant: a turn started %.1f s ago but no words came; not waiting for it",
                     now - self._hearing_since)
            self._hearing_since = None
            if not self._answering():
                self._set_phase("listening")
        self._floor_check(now)
        if self.one is not None:
            self.one.everybody(self._game_waiting())  # (in a game anyone may answer)
        if self._hearing_since is not None and now - self._hearing_since > self.cfg.max_turn_seconds + HEARING_GRACE_S:
            self._hearing_since = None
            if self.stt is not None:
                self._spawn(self.stt.finish())
        if now - self._started >= self.cfg.session_minutes * 60:
            self.end("time limit")
            return
        if self._busy() or getattr(self.audio, "speaking", False) or getattr(self.audio, "interrupted", False):
            self._deadline = max(self._deadline, now + 0.5)
            return
        if now >= self._deadline and not self._begins_to_talk(now):
            self.end("no follow-up" if self.heard_user else "no words after the wake word")

    async def _on_event(self, event: STTEvent) -> None:
        audio = self.audio
        said = bool(event.text.strip())
        if event.text and event.kind in ("partial", "eager_end_of_turn", "turn_resumed", "end_of_turn"):
            event = dataclasses.replace(event, text=_heard(event.text, phrase_first=self._phrase_sent))
        if event.kind in ("partial", "end_of_turn"):  # counted for the log (_log_no_turn): never the words
            words = bool(event.text.strip())
            self._seen["wake_only" if said and not words else event.kind if words else f"empty_{event.kind}"] += 1
        else:
            self._seen[event.kind] += 1
        if event.kind == "start_of_turn":
            if self._hearing_since is None:
                self._hearing_since = self._now()
                self._words_at = None
                self._floor_turn_started()
            if not self._answering():
                self._set_phase("hearing")
        elif event.kind == "partial":
            if event.text.strip() and getattr(audio, "interrupted", False):
                echo = self._echo_of_me(event.text, short=True)
                if self.cfg.log_words:
                    log.info("assistant: heard over the voice %r%s", event.text[:120], " (its own echo)" if echo else "")
                if not echo:  # their words: the held voice is dropped (only "yeah" so far: it waits)
                    # ... and it waits on a single word too: the turn's end says how sure speech-to-text was of it
                    # (_noise_over_voice). The voice is held, so nothing is heard meanwhile either way.
                    waits = self._aside_over_voice(event.text) or self._one_word_so_far(event.text)
                    audio.barge_in_heard(event.text, False, aside=waits)
            if self._hearing_since is None:
                self._hearing_since = self._now()
                self._floor_turn_started()
            if event.text.strip():
                self._words_at = self._now()
                self._partial = event.text
        elif event.kind == "eager_end_of_turn":
            self._unsure = event.unsure
            self._eager_at = at = self._now()
            self._speculate(" ".join(event.text.split()))
            if self._speculating() and self._loop is not None:
                self._loop.call_later(FORCE_END_AFTER_S, self._force_end, at)
        elif event.kind == "turn_resumed":
            if self._speculating():
                log.debug("assistant: they went on talking; the early answer is dropped")
                self._cut_answer()
                self._set_phase("hearing")
        elif event.kind == "end_of_turn":
            self._unsure = event.unsure
            self._turn_ended_at = self._now()
            began = self._hearing_since
            spoke_ms = int((self._now() - began) * 1000) if began is not None else 0
            self._hearing_since = self._words_at = None
            text = " ".join(event.text.split())
            game_on = self._game_waiting()
            if text and self._echo_of_me(text, since=began):
                # In a game an answer is made of the words LittleBot has just read out ("A, strawberry"), and said
                # over the options it comes with the end of them in front ("B raspberry. A, strawberry."): what
                # follows its own words is theirs. It was ignored whole, and "it doesn't listen to what I said" (the
                # owner, 2026-12-10).
                theirs = self._after_my_words(text) if game_on else ""
                if not theirs:
                    log.info("assistant: that turn was its own voice heard back (%d words); ignored",
                             len(text.split()))
                    if self.one is not None:
                        self.one.pass_over()
                    if not self._answering():
                        self._set_phase("listening")
                    return
                log.info("assistant: %d of that turn's %d words were its own voice heard back; the rest is theirs",
                         len(text.split()) - len(theirs.split()), len(text.split()))
                text = theirs
            if text:
                self._phrase_sent = False  # their first words are in: the wake phrase is behind them
                now = self._now()
                after = f", {int((now - self._voice_at) * 1000)} ms after their voice stopped" \
                    if self._voice_at is not None and now - self._voice_at < 10 else ""
                eager = f", probably done {int((now - self._eager_at) * 1000)} ms before" \
                    if self._eager_at is not None and now - self._eager_at < 10 else ""
                behind = _safe(audio.input_behind_s) if hasattr(audio, "input_behind_s") else None
                late = f", the microphone {int(behind * 1000)} ms behind" if isinstance(behind, float) else ""
                log.info("assistant: their turn ended (%d words, %d ms from its start%s%s%s)", len(text.split()),
                         spoke_ms, after, eager, late)
                if self.cfg.log_words:
                    log.info("assistant: heard %r%s", text[:300],
                             f" (unsure of: {', '.join(self._unsure)})" if self._unsure else "")
            self._eager_at = None
            self._partial, self._busy_end_at = "", None
            # (in a game anyone may answer: the floor's "only the one who asked" doesn't hold; and their own voice,
            # said over LittleBot's, often reads as someone else's)
            # ... and whoever the call audio stopped the voice for is heard out: over LittleBot's own voice their
            # pitch and voiceprint read as someone else's, so the one who asked was "left out" and it talked on.
            if text and getattr(audio, "family_listening", False):
                # only the family's voices talk over it: the answer to "is this one?" decides what these words are
                if await audio.family_verdict() is False:
                    log.info("assistant: %d words over its voice from a voice that isn't the family's: passed over",
                             len(text.split()))
                    return
            # Only the family's voices are answered (assistant.listen_to). The answer doesn't wait for that: the check
            # gets FAMILY_TURN_WAIT_S (it usually has its answer by then), after which the brain starts anyway and the
            # answer is dropped, before it is heard, if the voice turns out to be someone else's (_family_late).
            family_check: asyncio.Task[bool] | None = None
            if text and not game_on and getattr(self.cfg, "listen_to", "anyone") == "family":
                family_check = self._spawn(self._not_the_familys(spoke_ms, text))
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(family_check), FAMILY_TURN_WAIT_S)
                if family_check.done() and not family_check.cancelled() and family_check.exception() is None:
                    if family_check.result():
                        if not self._answering():
                            self._set_phase("listening")
                        return
                    family_check = None  # theirs: nothing more to wait for
            if self.one is not None and not await self.one.was_theirs(bool(text), clearly=self._talks_on()) \
                    and text and not self._says_stop(text):
                self._from_somebody_else(text)
                return
            by_floor = self.one is None or not self.one.hears_one
            if by_floor and not game_on and not getattr(audio, "interrupted", False) and self._floor_ignores(text):
                return
            if text and self._aside(text):
                return
            if text and not game_on and self._noise_over_voice(text, event.unsure):
                return
            if getattr(audio, "interrupted", False) and text:
                audio.barge_in_heard(text, True)
            hold = 0.0
            if text:
                cut_in = self._cut_in_turn or (self._held is not None and self._held_cut_in)
                if self._held is not None:
                    text = f"{self._held} {text}"  # they went on after a pause: one turn
                self._cut_in_turn, self._held = False, None
                if not self._end_after and self._speculable(text):
                    short = cut_in and len(_words(text)) <= CUT_IN_HOLD_WORDS
                    words = _words(text)
                    dangling = len(words) >= 3 and words[-1] in DANGLING_WORDS
                    hold = DANGLING_HOLD_S if dangling else CUT_IN_HOLD_S if short else \
                        CUT_OFF_HOLD_S if event.cut_off else 0.0
                    self._held_cut_in = short
            elif self._held is not None:
                return  # a noise: the held turn still waits for more (_release_hold)
            if self._speculating():
                if text and not hold and _same_words(text, self._answer_text):
                    self._confirmed_at = self._now()
                    self._gate.set()  # the early answer was right: it is said now
                    self._said_to_it(spoke_ms, text)
                    return
                self._cut_answer()  # their words changed: answer the final ones
            if not text:
                if not self._answering():
                    self._set_phase("listening")
                return
            self._said_to_it(spoke_ms, text)
            self._start_answer(text, hold=hold)
            if family_check is not None:  # still being checked: the answer is on its way meanwhile
                answer = self._answer
                family_check.add_done_callback(lambda t: self._family_late(t, answer))
        elif event.kind == "error":
            await self._stt_failed(event.detail or "error")

    # ------------------------------------------------------------ whose conversation it is (one_to_one.py)
    def _begin_with_them(self) -> None:
        """It is with whoever said "Hey LittleBot": the wake phrase is the first moment of their voice."""
        one = self.one
        if one is None:
            return
        one.begin(wake_phrase(self.carry), getattr(self.carry, "company", None))
        one.attach(self.audio)

    def _voice_told(self, heard: Any) -> None:
        """Whose voice it is, as far as all that was heard of it can tell (``voices.service.Heard``)."""
        before = self._tracker().current()
        self._log_who(before, self._tracker().voice(heard))

    @staticmethod
    def _log_who(before: Any, who: Any) -> None:
        """Who is talking has changed: who that is (their number on Who's who, never their name)."""
        if who is not None and (before is None or before.person_id != who.person_id or before.sure != who.sure):
            log.info("assistant: talking with %sperson #%s of Who's who (by %s)", "" if who.sure else "probably ",
                     who.person_id, who.how)

    def _with_somebody_else(self) -> None:
        """The conversation is somebody else's from now on: who that is is open again."""
        if self.who is not None:
            self.who.reset()
        if self.floor is not None:
            self.floor.release("somebody else has the conversation now")
        if self.meeting is not None:
            self.meeting.begin()
        self._learned_first = ""
        self._hands += 1
        self._deadline = max(self._deadline, self._now() + self.cfg.first_words_seconds)

    def _talks_on(self) -> bool:
        """Its voice goes on after what was just heard, and has more to say: that was said in a pause between two of its
        sentences, by somebody who didn't stop it. The one it is talking with does, by talking on. A television talks in
        every pause: its words, let through because it wasn't clear whose they were, ended many a long answer."""
        voice, audio = self._voice, self.audio
        return (self.one is not None and self.one.hears_one and self._answering() and voice is not None
                and voice.more_to_say and bool(getattr(audio, "speaking", False))
                and not getattr(audio, "interrupted", False))

    def _from_somebody_else(self, text: str) -> None:
        """A turn by somebody else than the one it is talking with: no answer, and whatever it is saying goes on."""
        audio = self.audio
        log.info("assistant: %d words from somebody else than the one it is talking with: no answer",
                 len(text.split()))
        if self.cfg.log_words:
            log.info("assistant: passed over %r", text[:200])
        if self._speculating() and self._held is None:
            self._cut_answer()  # (the early answer to it)
        if getattr(audio, "interrupted", False):
            audio.barge_in_heard(text, True, aside=True)
        if not self._answering():
            self._set_phase("listening")

    def _said_to_it(self, spoke_ms: int, text: str) -> None:
        """A turn of theirs that gets an answer."""
        self._publish(ev.HEARD, {"words": len(text.split()), "ms": spoke_ms})
        self._publish(ev.CAPTION, {"who": "user", "text": text})
        understood = getattr(self.audio, "understood", None)
        if understood is not None:  # its ears learn how loud people here talk to it
            understood()
        self._identify_turn(spoke_ms, text)

    def _answering(self) -> bool:
        return self._answer is not None and not self._answer.done()

    def _aside(self, text: str) -> bool:
        """Only "yes", "okay", "mm" (ASIDE_WORDS), while its answer is being said with a sentence still to come and
        no barge-in decided yet: not a new question. On its last sentence "yes" may answer it, so it counts there.
        Said over the voice (it is held): the voice plays on where it stopped."""
        audio = self.audio
        held = bool(getattr(audio, "voice_held", False))
        if getattr(audio, "interrupted", False) and not held:
            return False
        if not self._aside_over_voice(text):
            return False
        if held:
            audio.barge_in_heard(text, True, aside=True)
        log.info("assistant: %d words like 'okay' %s: it talks on", len(_words(text)),
                 "said over its voice" if held else "in a pause of its answer, nobody cutting in")
        return True

    def _one_word_so_far(self, text: str) -> bool:
        """A single word so far over its voice (not in a game, where one word is an answer; not "stop")."""
        words = _words(text)
        return len(words) == 1 and words[0] not in NEVER_NOISE and not self._game_waiting()

    def _noise_over_voice(self, text: str, unsure: Sequence[str]) -> bool:
        """Their whole turn, said over its voice (still held), is a word or two speech-to-text wasn't sure of
        (NOISE_MAX_WORDS): a noise. The voice plays on where it stopped, and nothing is answered."""
        audio = self.audio
        if not getattr(audio, "voice_held", False):
            return False
        words, doubted = _words(text), set(_words(" ".join(unsure or ())))
        if not 0 < len(words) <= NOISE_MAX_WORDS or any(w not in doubted or w in NEVER_NOISE for w in words):
            return False
        audio.barge_in_heard(text, True, aside=True)
        log.info("assistant: %d word(s) speech-to-text wasn't sure of, over its voice: a noise, it talks on",
                 len(words))
        return True

    def _aside_over_voice(self, text: str) -> bool:
        """``text`` is only ASIDE_WORDS and its answer has more to say."""
        voice = self._voice
        if voice is None or voice.first_audio_at is None or not voice.more_to_say or not self._answering():
            return False
        words = _words(text)
        return 0 < len(words) <= ASIDE_MAX_WORDS and all(w in ASIDE_WORDS for w in words)

    def _still_talking(self) -> bool:
        """They are saying more: a turn with words (or loud) that hasn't ended. An answer not heard yet waits for it.
        Its voice would shut the microphone on the rest of their sentence, and the turn that ended on that silence
        then cut the answer off. On the robot, 2026-11-02: "Hello, bot." was answered over "Can you tell me the
        difference between Google ...". Their turn's end joins both into one question (_start_answer)."""
        began = self._hearing_since
        talking = began is not None and (self._words_at is not None or (self._loud_at or 0.0) >= began)
        floor = self.floor
        if talking and floor is not None and floor.held:
            # only the voice it is answering is waited for: in a busy room someone is always talking (it never spoke)
            return floor.holder_quiet_s(self._now()) < FLOOR_TALKING_S
        return talking

    def _echo_of_me(self, text: str, *, short: bool = False, since: float | None = None) -> bool:
        """``text`` is mostly LittleBot's own recent words (its voice leaking back into the microphone), not theirs.
        Only for 3 words or more ("and tomorrow" may well be theirs); with ``short`` (words heard as it was cut off)
        also one or two, when all of them were said in the last SHORT_ECHO_S and none is in THEIR_WORDS ("stop",
        "yes", "next one" are always theirs). ``since``: when their turn began (a sentence over by ECHO_LAG_S before
        then can't be what was heard). LittleBot's own ears take its voice out before: whoever repeats its words
        then ("the one about the dragon") is a person."""
        words = _words(text)
        if not words or (len(words) < 3 and not short):
            return False
        if not short and getattr(self.audio, "without_own_voice", False):
            return False
        now = self._now()
        if len(words) < 3:
            if any(w in THEIR_WORDS for w in words):
                return False
            lately = {w for at, sentence in self._said if now - at <= SHORT_ECHO_S + len(sentence) / SPOKEN_CPS
                      for w in _words(sentence)}  # (from when each sentence ended, about)
            return all(w in lately for w in words)
        said = set()
        for at, sentence in self._said:
            if now - at > ECHO_MEMORY_S or (since is not None and at + len(sentence) / SPOKEN_CPS + ECHO_LAG_S < since):
                continue
            said |= set(_words(sentence))
        if not said:
            return False
        return sum(1 for w in words if w in said) / len(words) >= ECHO_SHARE

    def _after_my_words(self, text: str) -> str:
        """What is left of ``text`` after the words at its start that LittleBot has just said, in the order it said
        them ("b raspberry a strawberry" after reading "A, Strawberry. B, Raspberry.": "a strawberry"). "" when it
        is all its own words."""
        words = _words(text)
        mine = [w for _, sentence in list(self._said)[-12:] for w in _words(sentence)]
        best = 0
        for start in range(len(mine)):
            k = 0
            while k < len(words) and start + k < len(mine) and mine[start + k] == words[k]:
                k += 1
            best = max(best, k)
        return " ".join(words[best:]) if 0 < best < len(words) else ""

    def _remember_said(self, s: Sentence) -> None:
        self._said.append((self._now(), s.text))
    def _force_end(self, at: float) -> None:
        """FORCE_END_AFTER_S after "probably done" (``at``), no new words and nothing loud: their turn ends now.
        Flux alone waited 1.6 s after "who was Kublai Khan" (the robot, 2026-10-31) with the answer ready."""
        if self._eager_at != at or not self._speculating() or self.stt is None or self._ended.is_set():
            return
        if (self._words_at is not None and self._words_at > at) or (self._loud_at is not None and self._loud_at > at):
            return  # they went on (speech-to-text will say so, or end the turn itself)
        log.info("assistant: quiet %d ms after 'probably done': their turn ends now",
                 int((self._now() - at) * 1000))
        self._spawn(self.stt.finish())

    def _speculating(self) -> bool:
        """An early answer (started on "probably done") is waiting for their turn to really end."""
        return self._answering() and self._gate is not None and not self._gate.is_set()

    def _speculate(self, text: str) -> None:
        """Flux thinks they are probably done: start the brain now; it says nothing and runs no tool until the turn
        really ends with the same words (``end_of_turn``), and is dropped if they go on (``turn_resumed``)."""
        if not text or getattr(self.audio, "interrupted", False) or getattr(self.audio, "speaking", False):
            return
        if self._answering() and not self._speculating():
            return  # an answer they are waiting for is on its way
        held = self._held
        if held is not None:
            text = f"{held} {text}"  # what they said after cutting in, and now more
        if not self._speculable(text):
            return
        if self._speculating():
            self._cut_answer()
        self._held = held  # (their turn's end still adds it)
        self._gate = asyncio.Event()
        self._spec_at = self._now()
        self._voice = None
        self._answer_text = text
        self._answer = self._spawn(self._respond(text, gate=self._gate))

    def _media_on(self) -> tuple[bool, Any]:
        """(a video or YouTube music is on, the Spotify skill when Spotify plays or is paused on LittleBot)."""
        media = getattr(self.ctx, "media", None)
        st = _safe(media.status) if media is not None else None
        video_on = bool(st and st.get("state") in ("playing", "paused", "loading"))
        hub = getattr(self.ctx, "skills", None)
        sp = hub.get("spotify") if hub is not None and hasattr(hub, "get") else None
        spotify_on = sp is not None and bool(_safe(sp.playing) or _safe(sp.paused))
        return video_on, (sp if spotify_on else None)

    def _recording(self) -> bool:
        """LittleBot is recording a video (littlebot/capture): "stop" / "cut" are about the recording."""
        capture = getattr(self.ctx, "capture", None)
        return capture is not None and bool(_safe(lambda: capture.recording))

    def _speculable(self, text: str) -> bool:
        """Only the brain's answers start early (an instant intent or a game's move is quicker than that anyway)."""
        video_on, spotify = self._media_on()
        if intents.match(text, media_on=video_on or spotify is not None, recording_on=self._recording(),
                         card_on=intents.card_on(self.ctx), **intents.calls_flags(self.ctx)):
            return False
        if intents.camera_asking(self.ctx):  # the answer to "whose phone?" sends a photo: never early
            return False
        meeting = self.meeting
        if meeting is not None and meeting.waiting and meeting.answer(text, people.rows(self.ctx)) is not None:
            return False  # "I'm Sam": LittleBot understands that by itself (_told_name)
        hub = getattr(self.ctx, "skills", None)
        games = hub.get("voice_games") if hub is not None and hasattr(hub, "get") else None
        if games is not None and getattr(games, "active", None) is not None:
            return False
        if _safe(lambda: self.ctx.games.active):  # a move in the game on the screen ("rock!", "go")
            return False
        rem = hub.get("reminders") if hub is not None and hasattr(hub, "get") else None
        return not (rem is not None and _safe(rem.ringing))

    def ask(self, text: str) -> None:
        """Their words, tapped on the screen: answered as if they had been said."""
        log.info("assistant: %d words tapped on the screen", len(_words(text)))
        self._start_answer(text)

    def _start_answer(self, text: str, *, hold: float = 0.0) -> None:
        if self._end_after and self._answering():
            if len(_words(text)) <= SAYING_BYE_IGNORES:
                # "Thanks, bye" came as "Thanks." and "bought.": the second cut the goodbye off and went to the brain
                # (the robot, 2026-10-31)
                log.info("assistant: %d more words while saying goodbye; ignored", len(_words(text)))
                return
            self._end_after = None  # more to ask after all: the chat goes on
        if self.floor is not None:
            self.floor.answered = True  # the floor is free again once this answer has been said (_floor_check)
        if self._answering():
            voice = self._voice
            if voice is None or (voice.first_audio_at is None and not voice.heard):
                if self._says_stop(text, wait=False):
                    # not more of the question: "what's the capital of France stop talking" went to the brain, and
                    # its answer was said all the same
                    log.info("assistant: told to stop before the answer started; the question is dropped")
                else:
                    # they kept talking while it was thinking: one question
                    text = f"{self._answer_text} {text}".strip()
                    log.info("assistant: more words before the answer started; asking again with them")
            else:
                self._record_cut()
            self._cut_answer(silence=voice is not None and voice.first_audio_at is not None)
        self._answer_text = text
        self._voice = None  # until the new answer runs: more words now are added to this question
        if hold > 0:  # (CUT_IN_HOLD_S, CUT_OFF_HOLD_S) made now, said once they stay quiet (_release_hold)
            self._held, self._hold_s = text, hold
            self._held_at = self._spec_at = self._now()
            self._gate = gate = asyncio.Event()
            self._answer = self._spawn(self._respond(text, gate=gate))
            log.info("assistant: %d words %s; answering once they stay quiet %.1f s", len(_words(text)),
                     "just after cutting in" if self._held_cut_in else "cut off mid-sentence", hold)
            if self._loop is not None:
                self._loop.call_later(hold, self._release_hold, gate)
            return
        self._gate = None
        self._answer = self._spawn(self._respond(text))

    def _release_hold(self, gate: asyncio.Event) -> None:
        """The answer to a held turn is said once they stayed quiet its hold (nothing loud either; at most
        CUT_IN_HOLD_MAX_S of that). Never while they are talking again: their turn's end adds to it."""
        if gate is not self._gate or gate.is_set() or self._ended.is_set() or self._loop is None:
            return
        now = self._now()
        wait = 4 * POLL_S
        floor = self.floor
        by_floor = floor is not None and floor.held and floor.last_own is not None
        if self._hearing_since is None or (by_floor and not self._still_talking()):
            # (a busy room: only the floor holder's voice counts, others talking don't hold the answer back)
            quiet_from = max(self._held_at, (floor.last_own or 0.0) if by_floor else (self._loud_at or 0.0))
            wait = min(quiet_from + self._hold_s, self._held_at + CUT_IN_HOLD_MAX_S) - now
            if wait <= 0.01:
                self._held = None
                self._confirmed_at = now
                gate.set()
                return
        self._loop.call_later(max(wait, 0.05), self._release_hold, gate)

    # ------------------------------------------------------------ one answer
    async def _respond(self, text: str, *, gate: asyncio.Event | None = None) -> None:
        """Answer ``text``. ``gate``: an early answer (``_speculate``): nothing is heard and no tool runs until it
        is set (its first words are already being made into voice, so they are heard the moment it is)."""
        t0 = self._now()
        if gate is None:
            self.turns += 1
            self.heard_user = True
        self._set_phase("thinking")
        from littlebot.chatgpt.tools import RobotToolbox  # noqa: PLC0415

        box = self._toolbox = RobotToolbox(self.ctx, mode="chat", defer=True)
        card_before = getattr(getattr(self.ctx, "screens", None), "current", None)
        voice = self._voice = self._new_voice(gate)
        done = self._answer_done = []
        hands = self._hands

        def say(s: Sentence) -> None:
            if self._quiet_end:
                return  # told to stop: not a word more
            voice.say(s)

        async def opened() -> None:
            if gate is not None:
                await gate.wait()
                self.turns += 1
                self.heard_user = True
                self._hands_told = hands
                t_heard[0] = self._confirmed_at or self._now()

        t_heard = [t0]
        waiter = self._spawn(opened()) if gate is not None else None
        said_by, words = "brain", ""
        result: Any = None
        if self.meeting is not None and care.worrying(text):
            self.meeting.not_now()
        # (this turn answers "What's your name?")
        asked_before = self.meeting.questions if self.meeting is not None and self.meeting.waiting else 0
        after, asks = "", False
        try:
            # an early answer never takes a local path: those act at once (a game starts, an alarm snoozes)
            local = await self._local_answer(text, box) if gate is None else None
            if local is not None:
                said_by, words, end = local
                done.extend(_intent_done(said_by, words))
                for i, s in enumerate(_sentences(words)):
                    say(s if i or s.expression else dataclasses.replace(s, expression=_face_for(said_by, words)))
                if end:
                    self._end_after = said_by
            else:
                tools = box if gate is None else _GatedToolbox(box, gate)
                result = await self.svc.brain.respond(text, history=self.svc.history.messages(), toolbox=tools,
                                                      on_sentence=say, on_tool=self._tool_started, mark_day=False,
                                                      extra=[*self.who_notes(), *self._turn_notes(gate),
                                                             self.svc.history.done_note(),
                                                             self.svc.history.cut_note(), self._jokes_note(text)],
                                                      extra_tools=self._session_tools(gate), done=done, first_words=True,
                                                      own_name=self.meeting is not None and bool(self.meeting.note()))
                if result.error and not result.sentences:
                    by_itself = await alone.answer(text, box, self.ctx)  # a timer, the time, a sum: no brain needed
                    if by_itself:
                        said_by, words = "alone", by_itself
                    for i, s in enumerate(_sentences(by_itself or self._sorry(result.error))):
                        say(s if by_itself or i else dataclasses.replace(s, expression="sad"))
                self._start_quiet(box)
                if getattr(result, "silent", False):
                    log.info("assistant: answered nothing ([silent]: taken as talk not meant for it)")
            if waiter is not None:
                await waiter  # an early answer waits here until their turn really ended
            if self._card_missing(result, box, card_before):
                self._spawn(self._card_after(text, result.text, box, card_before))
            if asked_before and self.meeting is not None and said_by != "meeting" and \
                    self.meeting.questions == asked_before:  # (not when it has asked "are you the Ali I know?" since)
                self.meeting.went_on("" if result is None else result.text)  # (a quiz asks for names, too, but not theirs)
            after, asks = await self._ask_a_stranger(said_by, words if result is None else result.text, box)
            for s in _sentences(after):
                say(s)
            voice.close()
            await voice.done()
            if asks and self.meeting is not None and self.one is not None:
                self.meeting.was_asked(self.one.partner.voice)
            if voice.first_audio_at is None and getattr(self.audio, "interrupted", False):
                with contextlib.suppress(Exception):
                    self.audio.drop_voice()  # nothing was said after they cut in: the call audio listens normally
        except asyncio.CancelledError:
            if asks and voice.heard and voice.heard[-1] in after and self.meeting is not None and self.one is not None:
                self.meeting.was_asked(self.one.partner.voice)  # "Sam!", over the question
            voice.cancel()
            if waiter is not None:
                waiter.cancel()
            raise
        t0 = t_heard[0]
        heard = " ".join(voice.heard) or (getattr(result, "text", "") or "")
        if voice.heard and result is not None:
            with contextlib.suppress(Exception):
                self.svc.brain.talked_today()
        if heard and said_by != "stop":
            self.svc.history.add(text, heard, list(done))
            self.diary.add(self.speaker, text, heard)
            jokes = getattr(self.svc, "jokes", None)
            if jokes is not None and said_by == "brain":
                with contextlib.suppress(Exception):
                    jokes.told(text, heard)
            self._publish(ev.CAPTION, {"who": "robot", "text": heard})
            if self.cfg.log_words:
                log.info("assistant: said %r", heard[:400])
            await self._refresh_keyterms()
        await self._after_turn(box)
        first = int((voice.first_audio_at - t0) * 1000) if voice.first_audio_at is not None else None
        self._publish(ev.TURN_DONE, {"ms_to_first_audio": first, "tools": list(getattr(result, "tools", []) or [])})
        if self.cfg.log_timings:
            log.info("assistant turn: by=%s stt=%s first_text_ms=%s first_audio_ms=%s total_ms=%d tools=%s tts=%s "
                     "model=%s mouth_frames=%d quiet_cut_ms=%d prefix=%s%s", said_by, self.stt_name,
                     getattr(result, "first_text_ms", None), first, int((self._now() - t0) * 1000),
                     ",".join(getattr(result, "tools", []) or []) or "-", ",".join(voice.providers) or "-",
                     getattr(result, "model", "") or "-", self.mouth_frames, int(getattr(voice, "cut_s", 0.0) * 1000),
                     getattr(result, "prefix", "") or "-",
                     f" error={result.error}" if result is not None and result.error else "")
        self.mouth_frames = 0
        if self._quiet_end:
            self._told_to_stop = True
            self.end("asked to stop")
            return
        if self._end_after:
            self._told_to_stop = self._end_after == "stop"
            self.end(f"said {self._end_after}")
            return
        if self._music_after:
            # The music plays turned down while the session listens: it came up only after the follow-up wait,
            # ~8 s after the answer (the robot, 2026-11-02). "Hey LittleBot" still works over it.
            self._music_after = False
            self.end("music started")
            return
        follow = float(self.cfg.follow_up_seconds)
        if heard.rstrip().endswith("?"):
            follow = max(follow, CHILD_FOLLOW_UP_S if self._talking_to_child() else QUESTION_FOLLOW_UP_S)
        if follow > 0 and self._game_waiting():
            follow = max(follow, GAME_FOLLOW_UP_S)
        if follow <= 0:
            self.end("one question per wake word")
            return
        self._deadline = self._now() + follow
        self._set_phase("listening")

    def _card_missing(self, result: Any, box: Any, card_before: Any) -> bool:
        """An answer said while no card went up (the brain skipped it, or a tool's answer like the time in Tokyo
        had none): one is made from it while it is being said (``Brain.card_after``). Not after stopping or
        pausing something, a take-over (a video, a game) or a change to the card on the screen. A change that
        failed changed nothing ("show me a picture of butter chicken" over a recipe; the robot, 2026-11-03)."""
        screens = getattr(self.ctx, "screens", None)
        if not (getattr(self.cfg, "card_backup", False) and result is not None and screens is not None
                and hasattr(self.svc.brain, "card_after")):
            return False
        tools = set(result.tools)
        if "change_card" in tools and "change_card" in (getattr(box, "failed", None) or ()):
            tools.discard("change_card")
        return (not result.silent and not result.error and not self._quiet_end
                and not tools & (QUIET_TOOLS | {"change_card", "end_conversation"})
                and not getattr(box, "pending", None) and getattr(screens, "current", None) is card_before)

    async def _card_after(self, question: str, answer: str, box: Any, card_before: Any) -> None:
        screens = self.ctx.screens

        def still() -> bool:  # this turn's, and no card came up meanwhile
            return self._toolbox is box and getattr(screens, "current", None) is card_before
        showing = ""
        if card_before is not None:
            with contextlib.suppress(Exception):
                showing = str(screens.describe() or "")
        try:
            shown = await self.svc.brain.card_after(question, answer, box, showing=showing, still=still,
                                                    clear=card_clearer(self.ctx, card_before))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - never the session's end: the answer was said all the same
            log.warning("assistant: the backup card failed", exc_info=True)
            return
        if shown:  # (what it shows only with log_words: it is the answer's words)
            log.info("assistant: a backup card for an answer said without one: %s",
                     " ".join(shown.split())[:160] if self.cfg.log_words else shown.split(":")[0])

    def _sorry(self, error: str) -> str:
        """Why there is no answer. Without the internet also what LittleBot still can do, once a conversation."""
        said = alone.sorry(error, first=not self._said_can)
        self._said_can = self._said_can or said is not None
        return said or SORRY.get(error, SORRY_DEFAULT)

    async def _local_answer(self, text: str, box: Any) -> tuple[str, str, bool] | None:
        """(who answered, words, end the session) without the brain: an instant intent, a voice game's move or a
        routine's phrase; None: the brain answers."""
        alarm = self._alarm_answer(text)
        if alarm is not None:
            return "alarm", alarm, False
        whose = await intents.camera_reply(text, box, self.ctx)  # "Ali's" to "whose phone should I send it to?"
        if whose is not None:
            return "intent:send_photo", whose, False
        told = await self._told_name(text)
        if told is not None:
            return "meeting", told, False
        video_on, spotify = self._media_on()
        hit = intents.match(text, media_on=video_on or spotify is not None, recording_on=self._recording(),
                            card_on=intents.card_on(self.ctx), **intents.calls_flags(self.ctx))
        if hit is not None and hit.name != "stop" and self._routine_named(text):
            hit = None  # "Good night" is their own routine (the lights, the alarm), not just goodbye: the brain runs it
        if hit is not None:
            if spotify is not None and not video_on and hit.name in SPOTIFY_ACTIONS:
                try:  # "pause", "next", "carry on" while Spotify plays on LittleBot: no model, no video tools
                    done, sentence = await spotify.command(SPOTIFY_ACTIONS[hit.name])
                except Exception:  # noqa: BLE001
                    done, sentence = False, "I couldn't reach Spotify just now."
                return f"intent:{hit.name}", "" if done else str(sentence or ""), hit.end
            words = await intents.run(hit, box, self.ctx)
            if hit.name in ("stop", "bye"):
                self._end_voice_game()  # a riddle nobody finished took "play baby shark" for a guess, hours later
            if hit.name == "stop":
                return "stop", "", True
            return f"intent:{hit.name}", words, hit.end
        screen_game = getattr(self.ctx, "games", None)
        if _safe(lambda: screen_game.active) and _safe(lambda: screen_game.hear(text)):
            # a move in the game on the screen ("rock!", "go", "tricky mode"): the game says what happened itself
            # (game.news); the brain would make up its own pick (only GPT-Live passed them on before)
            log.info("assistant: their words went to the game on the screen")
            return "screen_game", "", False
        hub = getattr(self.ctx, "skills", None)
        games = hub.get("voice_games") if hub is not None and hasattr(hub, "get") else None
        if games is not None:  # every turn: a move, or "let's play trivia" / "play again" (cheap when no game runs)
            self._tool_started("voice_game")  # a free-topic trivia round takes a few seconds to write: a soft sound
            try:
                reply = games.handle_utterance(text)
                if asyncio.iscoroutine(reply):
                    reply = await reply
            except Exception:  # noqa: BLE001 - the game's bug: the brain answers instead
                log.warning("assistant: the voice game failed on a move", exc_info=True)
                reply = None
            if reply is not None:
                card = getattr(reply, "card", None)
                if card and getattr(self.ctx, "screens", None) is not None:
                    self._spawn(_show(self.ctx, card))
                sound = getattr(reply, "sound", None)
                if sound:
                    self.play_sound(str(sound))  # before the words
                return "game", str(getattr(reply, "say", "") or ""), False
        name = self._routine_named(text)
        if name:
            log.info("assistant: routine %r matched", name)  # the brain runs it (its context note says how)
        return None

    def _end_voice_game(self) -> None:
        hub = getattr(self.ctx, "skills", None)
        games = hub.get("voice_games") if hub is not None and hasattr(hub, "get") else None
        if hasattr(games, "end_quietly"):
            _safe(games.end_quietly)

    def _routine_named(self, text: str) -> str | None:
        """The family's routine whose phrase this is ("good night"), or None."""
        hub = getattr(self.ctx, "skills", None)
        routines = hub.get("routines") if hub is not None and hasattr(hub, "get") else None
        return _safe(lambda: routines.match_phrase(text)) if hasattr(routines, "match_phrase") else None

    # ------------------------------------------------------------ somebody new (meeting.py)
    async def _ask_a_stranger(self, said_by: str, answer: str, box: Any) -> tuple[str, bool]:
        """The answer has been given: what LittleBot says next to somebody it doesn't know, or "", and whether that is the
        question for their name (or, after "Hi, I'm Tom", whether it may remember their voice)."""
        meeting, one = self.meeting, self.one
        if meeting is None or one is None or self._voices() is None or meeting.person is not None or meeting.waiting:
            return "", False
        busy = self._end_after or self._quiet_end or self._music_after or getattr(box, "pending", None) or \
            self._unsaid or self._game_waiting() or said_by in ("alarm", "game", "screen_game", "stop", "meeting")
        if busy or not answer.strip() or answer.rstrip().endswith("?") or getattr(self.audio, "interrupted", False):
            return "", False
        if self._identifying is not None and not self._identifying.done():
            await asyncio.wait({self._identifying}, timeout=ASK_WAIT_S)
        learned, self._learned_first = self._learned_first, ""
        if learned:
            return KNOWN.format(name=learned), False  # "I'm Kim", by somebody on the list without a voice so far
        who = self.speaker
        if who is not None and who.sure:
            return "", False
        heard = await one.whose(ASK_WAIT_S)
        name = meeting.to_meet(heard, one.partner.voice, people.rows(self.ctx))
        if name:
            return await self._meet(name), False
        question = meeting.question(heard, one.partner.voice, self.turns)
        if question:
            log.info("assistant: a voice it has never heard before (%.1f s of it): asking for their name",
                     one.partner.voice.seconds)
        return question, bool(question)

    async def _told_name(self, text: str) -> str | None:
        """LittleBot has asked for their name: what it says to a turn that answers just that; None: the brain answers."""
        meeting = self.meeting
        if meeting is None or self.one is None or not meeting.waiting or self._game_waiting():
            return None
        what, name = meeting.answer(text, people.rows(self.ctx)) or ("", "")
        if what == "no":
            log.info("assistant: they'd rather not say their name: it won't ask again")
            return meeting.said_no(self.one.partner.voice)
        if what == "else":
            return meeting.not_them()
        return await self._meet(name, sure=True if what == "yes" else None) if what else None

    async def _meet(self, name: str, *, role: str = "", child: bool = False, sure: bool | None = None) -> str:
        """The person talking is called ``name``: they go on Who's who, and their voice with it. -> what to say."""
        meeting, one = self.meeting, self.one
        assert meeting is not None and one is not None
        await one.whose(IDENTIFY_TIMEOUT_S)  # (with what they have just said)
        before = meeting.person
        said = meeting.meet(self._voices(), one.partner.voice, name, role=role, child=child, sure=sure, turn=self.turns)
        one.met()
        person = meeting.person
        if before is not None and person != before:  # LittleBot had misheard the name
            self._tracker().reset()
            self.diary.put_right(before, person)
            if person is not None and person["id"] == before["id"]:
                people.renamed(self.ctx, str(before["name"]), str(person["name"]))
        if person is not None:
            self._tracker().said(int(person["id"]), str(person["name"]), str(person.get("role") or ""))
        return said

    async def _remember_person(self, args: dict[str, Any]) -> str:
        """remember_person: the brain understood who they are."""
        meeting, one = self.meeting, self.one
        if meeting is None or one is None or self._voices() is None:
            return ("error: recognising voices is off (a grown-up can switch it on on the dashboard's Privacy page), so "
                    "you know their name in this conversation only")
        if args.get("declined"):
            who = self.speaker
            if meeting.person is None and who is not None and who.sure:
                return (f"error: {who.name} has been on your list since an earlier conversation. Only a grown-up can take them "
                        "off it: Who's who, on the dashboard's Profile page. Say so in one short sentence")
            if meeting.person is not None:
                self._tracker().reset()
                self.diary.put_right(meeting.person, None)
            meeting.said_no(one.partner.voice, self._voices())
            return "ok: nothing about them is remembered, and you won't ask again"
        name = " ".join(str(args.get("name") or "").split())
        if not name:
            return "error: no name"
        sure = args.get("sure")
        said = await self._meet(name, role=str(args.get("role") or ""), child=bool(args.get("child")),
                                sure=sure if isinstance(sure, bool) else None)
        return f"ok. {wording(said)}"

    # ------------------------------------------------------------ who is talking, who is in view
    def _voices(self) -> Any:
        """``ctx.voices`` while voice recognition may listen (the parent's switch, the model), else None."""
        voices = getattr(self.ctx, "voices", None)
        try:
            return voices if voices is not None and voices.blocked_reason() is None else None
        except Exception:  # noqa: BLE001
            return None

    def _keep_heard(self, y: np.ndarray) -> None:
        self._heard_audio.append(y)
        self._heard_n += len(y)
        while self._heard_audio and self._heard_n - len(self._heard_audio[0]) >= HEARD_KEEP_S * STT_RATE:
            self._heard_n -= len(self._heard_audio.popleft())

    def _who_woke(self) -> None:
        """Whose voice said "Hey LittleBot" (the wake word keeps it only while voice recognition is on)."""
        carry = self.carry
        if carry is None or self._voices() is None:
            return
        try:
            samples = carry.voice_audio()
            carry.forget_voice()
        except Exception:  # noqa: BLE001
            return
        if self.one is not None:
            return  # (it knows: the phrase is where it began)
        if len(samples):
            rate = int(getattr(carry, "sample_rate", STT_RATE) or STT_RATE)
            with contextlib.suppress(Exception):  # the wake phrase is part of their first turn's voice
                from littlebot.audio import dsp  # noqa: PLC0415

                self._keep_heard(np.asarray(dsp.resample(np.asarray(samples, dtype=np.float32), rate, STT_RATE),
                                            dtype=np.float32))
            self._spawn(self._identify(samples, rate))

    def _tracker(self) -> Any:
        if self.who is None:
            from littlebot.assistant.who import WhoTracker  # noqa: PLC0415

            voices = getattr(self.ctx, "voices", None)
            child = _child_name(self.ctx)

            def is_child(name: str, role: str) -> bool:
                try:
                    from littlebot.vision.faces import is_child as _is_child  # noqa: PLC0415

                    return bool(_is_child(name, role, child))
                except Exception:  # noqa: BLE001
                    return False

            def lookup(person_id: int) -> tuple[str, str] | None:
                try:
                    row = voices.store.people.person(person_id)
                except Exception:  # noqa: BLE001
                    return None
                return (str(row["name"]), str(row.get("role") or "")) if row else None

            threshold = float(getattr(voices, "threshold", 0.5) or 0.5) if voices is not None else 0.5
            self.who = WhoTracker(threshold=threshold, is_child=is_child, lookup=lookup, now=self._now)
        return self.who

    def _identify_turn(self, spoke_ms: int, text: str = "") -> None:
        """Whose voice that turn was (in the background: the answer never waits for it; the next one knows).
        "I'm Ali" in it: that voiceprint is kept for Ali (learning in a chat)."""
        voices = self._voices()
        if voices is None or not self._heard_audio:
            self._said_who(text)  # no voice to check it against: "I'm Sam" still says who is talking
            return
        playing = self._game_waiting()  # "It's Paris!" is an answer to the quiz then
        claim = _claim(self.ctx, voices, text, playing) if text else None
        meeting = self.meeting
        if meeting is not None and text and not playing:
            meeting.heard(text, claim)
        if meeting is not None and meeting.waiting:
            claim = None  # (_told_name or the brain keeps it; if that forgets, _ask_a_stranger does)
        self._claim = claim
        if self.one is not None and self.one.partner.known:
            self._claim = None
            self._identifying = self._spawn(self._whose_turn(text, claim))
            return
        audio = np.concatenate(list(self._heard_audio))
        keep = int(min(HEARD_KEEP_S, max(1.0, spoke_ms / 1000 + 0.6)) * STT_RATE)
        self._identifying = self._spawn(self._identify(audio[-keep:], STT_RATE, learn=True))

    async def _identify(self, samples: np.ndarray, rate: int, *, learn: bool = False) -> None:
        voices = self._voices()
        if voices is None:
            return
        claim, self._claim = (self._claim, None) if learn else (None, self._claim)
        holder = self.floor.holder if self.floor is not None else None  # (whose turn this was)
        try:
            heard = await asyncio.wait_for(voices.analyse(samples, rate, one_voice=learn), IDENTIFY_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - optional: the brain just doesn't know who
            log.debug("assistant: voice recognition failed", exc_info=True)
            return
        finally:
            del samples
        if holder is not None and self.floor is not None and self.floor.holder is holder \
                and getattr(heard, "voiceprint", None) is not None:
            self.floor.set_voiceprint(heard.voiceprint)  # (the wake phrase's, or the floor holder's turn)
        before = self._tracker().current()
        self._log_who(before, self._tracker().voice(heard))
        if learn:
            self._learn_voice(claim, heard)

    async def _whose_turn(self, text: str, claim: Any) -> None:
        """Who they are, from everything heard of their voice in this conversation (that turn included)."""
        heard = await self.one.whose(IDENTIFY_TIMEOUT_S) if self.one is not None else None
        if heard is None:
            self._said_who(text)
            return
        self._voice_told(heard)
        if claim is not None:
            self._learn_voice(claim, heard)

    def _learn_voice(self, claim: Any, heard: Any) -> None:
        """Their voiceprint is kept if they said who they are, or it is very clear."""
        voices = self._voices()
        if voices is None:
            return
        try:
            if claim is not None and claim.person is not None:
                res = voices.keep_claimed(int(claim.person["id"]), heard,
                                          themselves=claim.themselves or self.meeting is None)
                log.info("assistant: they said who they are; voiceprint %s (%s)",
                         "kept" if res.get("ok") else "not kept", res.get("reason"))
                p = claim.person
                if res.get("ok") or res.get("reason") in ("too_short", "nobody"):
                    self._tracker().said(int(p["id"]), str(p["name"]), str(p.get("role") or ""))
                # What it says after its answer (_ask_a_stranger): their voice is known now, or "are you the Ali I know?"
                if res.get("ok") and res.get("first"):
                    self._learned_first = str(p["name"])
                elif res.get("reason") == "different_voice" and claim.themselves and self.meeting is not None:
                    self.meeting.another_voice(str(p["name"]))
            else:
                voices.improve(heard)  # very sure: its voiceprint sharpens theirs (rate-limited by the service)
        except Exception:  # noqa: BLE001 - learning is a bonus
            log.debug("assistant: learning a voice failed", exc_info=True)

    def _said_who(self, text: str) -> None:
        """ "I'm Sam" from someone on Who's who while voice recognition can't listen: they are who is talking."""
        if not text:
            return
        try:
            from littlebot.voices.naming import claimed  # noqa: PLC0415

            claim = claimed(text, people.rows(self.ctx), robot_name=self.ctx.config.robot_name, child=_child_name(self.ctx))
        except Exception:  # noqa: BLE001
            return
        if claim is not None and claim.person is not None and (claim.themselves or not self._game_waiting()):
            p = claim.person
            who = self._tracker().said(int(p["id"]), str(p["name"]), str(p.get("role") or ""), how="what they said")
            if who is not None:
                log.info("assistant: they said who they are: person #%s of Who's who", who.person_id)

    async def _talking_with(self, args: dict[str, Any]) -> str:
        """talking_with: the brain worked out who is talking from what was said ("Sam" to "who's this?")."""
        p = people.by_name(self.ctx, args.get("name"))
        if args.get("next") and self.one is not None:
            log.info("assistant: somebody else will talk next: it listens to whoever does")
            self.one.hand_over()
            if p is None:
                return "ok: it listens to whoever talks next"
        if p is None:
            return "error: nobody of that name is on LittleBot's list (Who's who on the dashboard)"
        who = self._tracker().said(int(p["id"]), str(p["name"]), str(p.get("role") or ""), how="what they said")
        if who is None:
            return "error: that is the little one, who doesn't talk yet"
        log.info("assistant: told who is talking: person #%s of Who's who", who.person_id)
        return f"ok: talking with {who.label}"

    def _watch_faces(self) -> None:
        """Who is in front of the camera during the session (opt-in face recognition, on the robot)."""
        try:
            from littlebot.vision import faces  # noqa: PLC0415

            recognition = faces.get_faces(self.ctx)
            if recognition.blocked_reason() in ("off", "no_camera", "camera_off"):
                return
            self._faces = faces.CallFaces(recognition, tell=lambda _text: False,
                                          hide=faces.hidden_child_name(self.ctx), now=self._now)
            self._spawn(self._faces.run())
        except Exception:  # noqa: BLE001 - knowing who is there must never stop the session
            log.debug("assistant: face recognition unavailable", exc_info=True)
            self._faces = None

    def who_notes(self) -> list[str]:
        """For the brain's context: who is talking (voice and face together) and who is in view. Names only."""
        notes: list[str] = []
        faces = self._faces
        if faces is not None:
            here = list(getattr(getattr(faces, "presence", None), "here", {}).values())
            self._tracker().faces(here)
        who = self.who.current() if self.who is not None else None
        if who is not None:
            notes.append(who.note())
        if faces is not None:
            seen = _safe(faces.summary) or ""
            if seen and seen not in ("off", "nobody it knows"):
                notes.append(f"in front of your camera: {seen} (recognised by face)")
        return [*notes, *self._people_notes(who)]

    def _people_notes(self, who: Any) -> list[str]:
        """For the brain (people.py): the people it knows; for the one talking, a child's way of talking, what it
        remembers about them and when they last talked; for a child's voice it can't name, to ask who it is."""
        try:
            notes = [people.roster_note(self.ctx)]
            if who is not None and who.sure:
                first = self._met.setdefault(int(who.person_id), self._now())
                notes += people.talking_notes(self.ctx, who, fresh=self._now() - first < MET_FRESH_S,
                                              child_voice=self._child_voice())
            elif self._child_voice():
                notes += people.child_voice_notes(self.ctx)
            return [n for n in notes if n]
        except Exception:  # noqa: BLE001 - knowing people is a bonus, never the answer's failure
            log.debug("assistant: the people notes failed", exc_info=True)
            return []

    def _child_voice(self) -> bool:
        """The voice that has the floor sounds like a child's (floor.py: its pitch)."""
        holder = self.floor.holder if self.floor is not None else None
        return bool(holder is not None and holder.child_like)

    def _talking_to_child(self) -> bool:
        who = self.speaker
        if who is not None and who.sure:
            return people.talks_as_a_child(self.ctx, who, self._child_voice())
        return self._child_voice()

    def _turn_notes(self, gate: asyncio.Event | None) -> list[str]:
        """For the brain: when what they said is certainly for LittleBot (so never [silent]). On the robot
        (2026-10-31) words said right after cutting in were twice taken for people talking to each other."""
        first = self.turns + (1 if gate is not None else 0) == 1
        notes = []
        if self.meeting is not None and self.meeting.note():
            notes.append(self.meeting.note())
        if self._hands != self._hands_told:
            # (one person's "Hey LittleBot" over its voice is taken for somebody else's now and then: one_to_one.py)
            notes.append("somebody else has most likely taken over the conversation: from now on you are talking with "
                         "another person than before (if your notes don't say who, you don't know them), unless what "
                         "they say shows that it is still the same one")
            if gate is None:  # (an early answer may still be thrown away: _respond)
                self._hands_told = self._hands
        cut_in = self._cut_in_at is not None and self._now() - self._cut_in_at < CUT_IN_NOTE_S
        if self.one is not None and not first and not cut_in and self.one.in_doubt():
            notes.append("there are several people in the room, and this didn't quite sound like the one you are talking "
                         "with. If it makes sense as something said to you, answer it as always; if it is clearly people "
                         "talking to each other or the TV, answer with exactly [silent]")
        if self._unsure:
            # (the robot, 2026-11-02: misheard words were taken literally, where GPT-Live, hearing the sound itself,
            # guessed what was meant)
            notes.append("speech-to-text wasn't sure of these words, so they may be misheard: "
                         + ", ".join(f'"{w}"' for w in self._unsure)
                         + ". Work out what they most likely said from how it sounds and the conversation, and answer "
                           "that; don't mention the mishearing or say what you think they said. But when the unsure "
                           "words are the very things the question is about (the names in \"tell me about\", "
                           "\"what is\", \"the difference between\") and neither the sound nor the conversation "
                           "tells you which famous names were meant, do not answer about the words as heard: ask in "
                           "a few words (\"Sorry, which two did you say?\") and show no card")
        if cut_in:
            # ("No." after cutting in got "Understood.", and they were only starting; the robot, 2026-11-02)
            # ("Stop talking." after cutting in was taken for a "wait" and got [silent]: the chat went on; the
            # robot, 2026-11-03)
            # ("What the fuck are you talking about? I said Alexander the Great and Genghis Khan." came through as
            # "Are you talking about Alexander the Great and Genghis Khan?" and got "No, I wasn't talking about
            # them. I answered your question about Jackass"; the robot, 2026-12-10)
            return [*notes, "they just talked over you to say this: it is for you; answer it (if it's a new "
                            "question, answer that one). Its first words were said over your voice and are often "
                            "missing (\"I said\", \"no, I asked about\"): when it names something other than "
                            "what you were just saying, they are telling you what they asked about, so give the "
                            "full answer about that at once, without defending or mentioning your earlier answer. "
                            "If they tell you to stop (stop, stop talking, be quiet, "
                            "enough), call end_conversation. If it is only a word like \"no\", \"wait\" or \"hold "
                            "on\", with nothing to answer yet, answer with exactly [silent]: they are still going on"]
        if first:
            # The wake word went off on election night's TV coverage and the chats went on answering the newsreaders
            # (the robot, 2026-11-03): "it is for you" alone made every first turn an answer.
            return [*notes, "the first thing heard after your wake word: it is almost always for you, so answer it. "
                            "But the wake word sometimes goes off by mistake on the TV, a video, a game or people "
                            "talking nearby: if this is clearly that (a newsreader, sports or game commentary, a show, "
                            "people talking to each other, nothing said to you), call end_conversation and say "
                            "nothing"]
        return notes

    def _session_tools(self, gate: asyncio.Event | None = None) -> dict[str, Any]:
        async def talking_with(args: dict[str, Any]) -> str:
            if gate is not None:
                await gate.wait()  # an early answer: only once their turn really ended
            return await self._talking_with(args)

        async def remember_person(args: dict[str, Any]) -> str:
            if gate is not None:
                await gate.wait()
            return await self._remember_person(args)

        return {"end_conversation": ({"name": "end_conversation", "final": True,
                                      "description": "End the conversation now, without a word: when they tell you "
                                                     "to stop (stop talking, be quiet, that's enough, end the call, "
                                                     "go away). Say nothing before or after it.",
                                      "parameters": {"type": "object", "properties": {},
                                                     "additionalProperties": False}},
                                     self._end_quietly),
                "who_is_here": ({"name": "who_is_here",
                                 "description": "Who is talking and who is in front of LittleBot's camera, from voice "
                                                "and face recognition on the robot (a fresh look). For 'do you know "
                                                "who I am?', 'who's here?', 'can you see me?'. Never guess a name "
                                                "it doesn't give.",
                                 "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
                                self._who_is_here),
                "talking_with": ({"name": "talking_with", "final": True,
                                  "description": "Tell LittleBot who is talking to you now, when what was said makes "
                                                 "it clear and your notes don't say so yet: a name in answer to "
                                                 "'who's this?', 'it's me, Sam!', or a grown-up saying 'Sam wants "
                                                 "to talk to you'. Only a name from 'the people you know'; never a "
                                                 "guess, and never for someone only talked about.",
                                  "parameters": {"type": "object", "additionalProperties": False,
                                                 "required": ["name"],
                                                 "properties": {
                                                     "name": {"type": "string"},
                                                     "next": {"type": "boolean",
                                                              "description": "true when that person is about to talk "
                                                                             "to you instead of the one who told you "
                                                                             "('Sam wants to talk to you', 'say hi to "
                                                                             "Grandma'), also for somebody who isn't "
                                                                             "one of 'the people you know': you only "
                                                                             "hear one person at a time, and this lets "
                                                                             "you hear them"}}}},
                                 talking_with),
                **({"remember_person": (REMEMBER_PERSON, remember_person)} if self.meeting is not None else {})}

    async def _end_quietly(self, _args: dict[str, Any]) -> str:
        """end_conversation: whatever was about to be said is dropped; the session ends once this turn is over."""
        self._quiet_end = True
        voice = self._voice
        if voice is not None:
            voice.cancel()
        with contextlib.suppress(Exception):
            self.audio.drop_voice()
        log.info("assistant: asked to stop; ending without a word")
        return "ok: the conversation is over; say nothing"

    async def _who_is_here(self, _args: dict[str, Any]) -> str:
        parts: list[str] = []
        faces = self._faces
        if faces is not None:
            try:
                parts.append("Camera: " + str(await faces.answer_now()))
            except Exception:  # noqa: BLE001
                parts.append("Camera: face recognition couldn't look just now.")
        else:
            parts.append("Camera: face recognition is off or there is no camera.")
        who = self.speaker
        if self._voices() is None:
            parts.append("Voice: voice recognition is off (a grown-up can switch it on in the dashboard's Privacy page "
                         "and record their voice under Who's who).")
        elif who is None:
            parts.append("Voice: not sure whose voice it is yet (they can say 'I'm <name>' to teach LittleBot).")
        else:
            parts.append(f"Voice: {'' if who.sure else 'probably '}{who.label} (by {who.how}).")
        return " ".join(parts)

    @property
    def speaker(self) -> Any:
        """Who is talking now (``assistant.who.Who``), or None."""
        return self.who.current() if self.who is not None else None

    async def identify(self, *, wait: float = IDENTIFY_WAIT_S) -> Any:
        """Who is talking, for something meant for one person (a photo sent to their phone): by voice first (the
        check of the turn just heard is waited for, at most ``wait`` seconds); when the voice isn't sure, a fresh
        look with the camera (``assistant.who.by_face``). A sure ``Who``, or None when neither can tell."""
        task = self._identifying
        if task is not None and not task.done():
            with contextlib.suppress(Exception):
                await asyncio.wait({task}, timeout=wait)
        who = self.speaker
        if who is not None and who.sure:
            return who
        from littlebot.assistant.who import by_face, look_now  # noqa: PLC0415

        faces = self._faces
        people: list[Any] | None = None
        if faces is not None:  # the call's own face checks: this look also tells the brain who is here
            before = faces.latest_at
            with contextlib.suppress(Exception):
                await faces.answer_now()
            if faces.latest is not None and faces.latest_at is not None and faces.latest_at != before:
                people = list(faces.latest.people())
        else:
            people = await look_now(self.ctx)
        if people is None:
            log.info("assistant: not sure who is talking, and the camera can't look")
            return None
        tracker = self._tracker()
        tracker.faces(people)
        found = by_face(people, who, tracker._is_child)  # noqa: SLF001 - the tracker's own child test
        log.info("assistant: %s", f"by a look with the camera, talking with person #{found.person_id} of Who's who (by "
                                  f"{found.how})" if found is not None else
                 f"a look with the camera didn't settle who is talking ({len(people)} known face(s) in view)")
        return found

    def _alarm_answer(self, text: str) -> str | None:
        """An alarm or reminder is ringing: "stop" / "okay" stops it, "snooze" snoozes it (no model needed)."""
        hub = getattr(self.ctx, "skills", None)
        rem = hub.get("reminders") if hub is not None and hasattr(hub, "get") else None
        if rem is None or not _safe(rem.ringing):
            return None
        if SNOOZE.match(text):
            done = _safe(rem.snooze) or []
            minutes = _safe(rem.snooze_minutes) or 9
            return f"Snoozed for {minutes} minutes." if done else None
        if intents.STOP.match(text) or STOP_ALARM.match(text) or intents.THANKS.match(text):
            return "Okay, it's off." if _safe(rem.stop_ringing) else None
        return None

    def _start_quiet(self, box: Any) -> None:
        """What needs neither the screen nor the speaker (Spotify) starts as soon as the answer is ready, under
        the voice still saying it (music starts turned down while a session is on), not after it was said: "play
        80s music" took 4-5 s more that way (the robot, 2026-11-02). Its own task, so the session ending meanwhile
        doesn't stop it. Music among them: the session ends once the answer was heard."""
        pending = list(getattr(box, "pending", []) or [])
        quiet = [p for p in pending if not getattr(p, "takeover", True)]
        if not quiet:
            return
        box.pending = [p for p in pending if getattr(p, "takeover", True)]
        if any(str(getattr(p, "label", "")).startswith("music") for p in quiet):
            self._music_after = True
        task = asyncio.ensure_future(_run_quiet(quiet))
        _QUIET_STARTS.add(task)
        task.add_done_callback(_QUIET_STARTS.discard)

    async def _after_turn(self, box: Any) -> None:
        pending = list(getattr(box, "pending", []) or [])
        if not pending:
            return
        later = [p for p in pending if getattr(p, "takeover", True)]
        box.pending = [p for p in pending if not getattr(p, "takeover", True)]
        if box.pending:
            await box.run_pending()
        if later:
            self._handover = later
            self.end("handing over to " + ", ".join(getattr(p, "label", "?") for p in later))

    def _sentence_started(self, s: Sentence) -> None:
        self._remember_said(s)
        self._set_phase("speaking")
        face = self.ctx.face
        if face is not None and self.cfg.expressions:
            with contextlib.suppress(Exception):
                if s.expression:
                    face.set_expression(s.expression, hold=EXPRESSION_HOLD_S)
                if s.animation:
                    face.play_animation(s.animation)
        self._publish(ev.SENTENCE, {"index": s.index, "chars": len(s.text), "expression": s.expression,
                                    "last": False})

    def _tool_started(self, name: str) -> None:
        if self.cfg.thinking_sound and not self._speculating():
            self._spawn(self._thinking_while(self._voice))

    async def _thinking_while(self, voice: VoiceOut | None) -> None:
        """The soft thinking sound while a tool runs and nothing else is heard."""
        await asyncio.sleep(THINKING_AFTER_S)
        while voice is self._voice and self._answering() and not self._ended.is_set():
            if voice is not None and voice.busy and getattr(self.audio, "queued_s", 0.0) > 0:
                return
            if not getattr(self.audio, "speaking", False):
                with contextlib.suppress(Exception):
                    self.audio.play_thinking()
            await asyncio.sleep(THINKING_REPEAT_S)

    def _new_voice(self, gate: asyncio.Event | None = None) -> VoiceOut:
        """A mouth for one answer or announcement. Only one ever talks: any other still playing (an announcement when
        they start a new question) is stopped first, with what it had queued. ``gate``: an early answer's (VoiceOut)."""
        old = [v for v in self._mouths if v.busy]
        for v in old:
            v.cancel()
        if old and self.audio is not None and not getattr(self.audio, "interrupted", False):
            with contextlib.suppress(Exception):
                self.audio.drop_voice()
        voice = VoiceOut(self.svc.tts(), self.audio, on_start=self._sentence_started, now=self._now, gate=gate,
                         wait_while=self._still_talking)
        with contextlib.suppress(Exception):
            voice.singer = self.svc.singer()
        self._mouths = [v for v in self._mouths if v.busy] + [voice]
        with contextlib.suppress(Exception):
            self.audio.unmute()
        return voice

    def play_sound(self, name: str, *, volume: float | None = None, cue: bool = False) -> bool:
        """A sound effect ("tada", "uhoh" ...) through the call's own speaker stream. ``cue``: one they may talk
        over (the wake word's earcon): the microphone stays open while it plays. True: queued."""
        hit = None
        with contextlib.suppress(Exception):
            hit = self.ctx.audio.sound_samples(name)
        if hit is None or self.audio is None:
            return False
        samples = np.asarray(hit[0], dtype=np.float32) * (1.0 if volume is None else float(volume))
        play = getattr(self.audio, "play_cue", None) if cue else None
        try:
            (play or self.audio.play_pcm)(samples, int(hit[1]))
        except Exception:  # noqa: BLE001 - a sound effect must never break the session
            return False
        if cue:  # the microphone stays open for it: what it hears until the sound and its echo are gone isn't them
            self._cue_until = self._now() + len(samples) / float(max(1, int(hit[1]))) + CUE_ECHO_S
        return True

    def announce(self, text: str, *, now: bool = False, sound: str = "") -> None:
        """Say ``text`` in this session (a reminder rang, a game's tap was judged): after what is being said, or
        with ``now`` instead of it and of anything else waiting (a tap answered the question still being read).
        Still unsaid when the session ends: the service says it with the speaker (never lost)."""
        if not text.strip():
            return
        if self._ended.is_set():
            self.svc.speak_later(text)
            return
        if now:
            self.drop_unsaid()
            self._cut_answer(silence=True)
        self._unsaid.append(text)
        task = self._spawn(self._say_now(text, sound))
        self._say_tasks.add(task)
        task.add_done_callback(self._say_tasks.discard)

    def drop_unsaid(self) -> None:
        """Nothing more of what was waiting to be said, or is being said by itself, is said."""
        for task in list(self._say_tasks):
            task.cancel()
        self._say_tasks.clear()
        self._unsaid.clear()

    async def _say_now(self, text: str, sound: str = "") -> None:
        while self._answering():
            await asyncio.sleep(0.1)
        with contextlib.suppress(ValueError):
            self._unsaid.remove(text)
        voice = self._voice = self._new_voice()
        if sound:
            self.play_sound(sound)  # before the words, through the call's own speaker stream
        self._saying = True
        try:
            for s in _sentences(text):
                voice.say(s)
            voice.close()
            await voice.done()
        except asyncio.CancelledError:
            voice.cancel()
            raise
        finally:
            self._saying = False
        self.svc.history.add("(LittleBot spoke up by itself)", text)
        wait = GAME_FOLLOW_UP_S if self._game_waiting() else max(4.0, float(self.cfg.follow_up_seconds))
        self._deadline = max(self._deadline, self._now() + wait)

    def _game_waiting(self) -> bool:
        """A voice game is on and waiting for a move."""
        hub = getattr(self.ctx, "skills", None)
        games = hub.get("voice_games") if hub is not None and hasattr(hub, "get") else None
        return games is not None and _safe(lambda: games.active) is not None

    def _record_cut(self) -> None:
        """They cut in: the answer's words heard so far, and what its tools did, go into the history (on the robot,
        2026-10-31, a video queued by a cut answer never started and the next answers didn't know; and as no answer
        had ended, each began with the day's first "Good morning")."""
        voice = self._voice
        if voice is not None and voice.heard:
            done = list(self._answer_done)
            if any(getattr(p, "takeover", True) for p in getattr(self._toolbox, "pending", None) or []):
                done.append("but they cut in, so what was to start after the answer did NOT start")
            self.svc.history.add(self._answer_text, " ".join(voice.heard), done, cut=True)
            with contextlib.suppress(Exception):
                self.svc.brain.talked_today()

    def _cut_answer(self, *, silence: bool = False) -> None:
        """Stop the answer being thought of or said (they cut in, or added to the question). ``silence``: also drop
        what was already handed to the speaker (not after a barge-in: the call audio has done that, and is still
        sending them their first words)."""
        if self._voice is not None:
            self._voice.cancel()
        if silence and self.audio is not None and not getattr(self.audio, "interrupted", False):
            with contextlib.suppress(Exception):
                self.audio.drop_voice()
        if self._answer is not None and not self._answer.done():
            self._answer.cancel()
        self._answer = None
        self._gate = None
        self._held = None

    # ------------------------------------------------------------ who has the floor (floor.py)
    def _floor_from_wake(self, samples: np.ndarray, rate: int) -> None:
        """The voice that said "Hey LittleBot" (and what came with it) holds the floor for its first question."""
        floor = self.floor
        if floor is None or floor.held:
            return
        try:
            voice = voice_profile(samples, rate, source="wake")
        except Exception:  # noqa: BLE001 - the floor is learned from their speech instead
            log.debug("assistant: learning the wake word's voice failed", exc_info=True)
            return
        if voice is not None:
            floor.take(voice, self._now())

    def _floor_turn_started(self) -> None:
        """A turn started: nobody holding the floor (and no answer on its way), its voice takes it."""
        floor = self.floor
        if floor is None:
            return
        floor.start_turn()
        self._partial, self._busy_end_at = "", None
        if not floor.held and not self._answering():
            floor.begin(self._now())

    def _floor_ignores(self, text: str) -> bool:
        """At the end of a turn: True when it is someone else talking while LittleBot answers the floor holder (it
        is left out). An empty turn from whoever was learned as the holder frees the floor again."""
        floor = self.floor
        if floor is None:
            return False
        now = self._now()
        if not text:
            if not floor.answered and not self._answering() and floor.learning:
                floor.release("no words")
            return False
        if not floor.held:
            floor.finish_learning_now(now)  # a short turn ("hi"): learned from what there was
            return False
        answering = floor.answered or self._answering() or getattr(self.audio, "speaking", False)
        if not answering or floor.turn_is_holders():
            return False
        if self._says_stop(text):
            # "Stop" and "wait" work for anyone. And said over its voice, their own "stop talking" often reads as
            # someone else's: echo cancelling takes level and pitch off it. It was left out with the rest, and the
            # voice talked on to the end of its answer.
            log.info("assistant: %d words from someone else while it answers, telling it to stop: taken",
                     len(text.split()))
            return False
        log.info("assistant: %d words from someone else while it answers the one who asked; left out",
                 len(text.split()))
        if self.cfg.log_words:
            log.info("assistant: left out %r", text[:200])
        if not self._answering() and not getattr(self.audio, "speaking", False):
            self._set_phase("listening")
        return True

    def _says_stop(self, text: str, *, wait: bool = True) -> bool:
        """The whole turn tells it to stop ("stop talking", "be quiet", "that's enough") or, with ``wait``, to wait
        ("hold on")."""
        if wait and " ".join(_words(text)) in PAUSE_WORDS:
            return True
        video_on, spotify = self._media_on()
        hit = intents.match(text, media_on=video_on or spotify is not None, recording_on=self._recording(),
                            card_on=intents.card_on(self.ctx), **intents.calls_flags(self.ctx))
        return hit is not None and hit.name in ("stop", "stop_media", "stop_record")

    def _floor_turn_end(self) -> None:
        """A busy room: the floor holder's voice stopped (a pause) while others go on talking, so speech-to-text,
        which waits for the room to go quiet, would never end their turn. It ends now."""
        floor = self.floor
        if floor is None or not floor.held or self._busy_end_at is not None or self.stt is None:
            return
        began, words_at = self._hearing_since, self._words_at
        if began is None or words_at is None or floor.last_own is None or floor.last_own < began - 0.5:
            return  # no turn of theirs with words being heard
        now = self._now()
        if not floor.others_talking(now):
            return  # a quiet room: speech-to-text's own end of turn is better (it knows when a sentence is done)
        base = float(getattr(self.cfg, "busy_end_of_turn_ms", 800))
        need = pause_needed_ms(self._partial, base) / 1000.0
        if floor.holder is not None and floor.holder.child_like:
            need *= CHILD_PAUSE
        quiet = floor.holder_quiet_s(now)
        if quiet < need:
            return
        self._busy_end_at = now
        log.info("assistant: their voice stopped %d ms ago, others still talking: their turn ends now",
                 int(quiet * 1000))
        self._spawn(self.stt.finish())

    def _floor_check(self, now: float) -> None:
        """The round is over once its answer was said completely (or the holder went quiet with nothing to answer):
        anyone may take the floor."""
        floor = self.floor
        if floor is None or not (floor.held or floor.learning):
            return
        audio = self.audio
        busy = self._answering() or bool(self._unsaid) or self._saying or self._held is not None or \
            getattr(audio, "speaking", False) or getattr(audio, "interrupted", False)
        if busy:
            return
        if floor.answered:
            floor.release("its answer was said")
        elif self._hearing_since is None and floor.holder_quiet_s(now) > FLOOR_IDLE_S:
            floor.release("they said nothing more")
        else:
            return
        if self._hearing_since is not None:  # someone is talking already: their voice takes the floor
            floor.start_turn()
            floor.begin(now)

    def _floor_band(self) -> tuple[float, float] | None:
        """The floor holder's pitch band, for the barge-in detector (None: nobody's, its own grown-up rule)."""
        floor = self.floor
        holder = floor.holder if floor is not None else None
        return holder.band() if holder is not None else None

    async def _floor_same_voice(self, samples: np.ndarray, rate: int) -> bool | None:
        """Is the voice talking over LittleBot the floor holder's? By voiceprint (voice recognition on), else None."""
        floor = self.floor
        voices = self._voices()
        if floor is None or voices is None or floor.holder is None or floor.holder.voiceprint is None:
            return None
        heard = await voices.analyse(samples, rate, min_speech_s=0.6)
        return floor.same_voice(getattr(heard, "voiceprint", None))

    def _family_late(self, check: asyncio.Task[bool], answer: Any) -> None:
        """The voice check came after the answer was started: someone else's voice, and that answer is dropped."""
        if check.cancelled() or check.exception() is not None or not check.result():
            return
        if answer is None or self._answer is not answer or self._ended.is_set():
            return  # (another answer has taken its place since)
        log.info("assistant: the answer on its way was for a voice that isn't the family's: dropped")
        self._cut_answer(silence=True)
        self._set_phase("listening")

    async def _not_the_familys(self, spoke_ms: int, text: str) -> bool:
        """assistant.listen_to: family. True when the turn just heard is in a voice that isn't one of the family's:
        it gets no answer. Their voice is compared with the voiceprints on Who's who (``_family_voice``); too little
        speech to tell is taken when one of the family is being talked with (by voice or face), and passed on
        otherwise too (nobody can be turned away on a single word). "Stop" is always taken."""
        if getattr(self.cfg, "listen_to", "anyone") != "family" or self._voices() is None or not self._heard_audio:
            return False
        if self._says_stop(text):
            return False
        t0 = self._now()
        audio = np.concatenate(list(self._heard_audio))
        keep = int(min(HEARD_KEEP_S, max(1.0, spoke_ms / 1000 + 0.6)) * STT_RATE)
        try:
            if self.one is not None and self.one.partner.known:  # by all that was heard of them
                family = None if self._game_waiting() else self._one_of_us(await self.one.whose(IDENTIFY_TIMEOUT_S))
            else:
                family = await asyncio.wait_for(self._family_voice(audio[-keep:], STT_RATE), IDENTIFY_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - voice recognition failing never makes it deaf
            log.debug("assistant: the family-voice check of a turn failed", exc_info=True)
            return False
        finally:
            del audio
        if family is not False:
            return False
        log.info("assistant: %d words in a voice that isn't one of the family's (checked in %d ms): no answer",
                 len(text.split()), int((self._now() - t0) * 1000))
        if self.cfg.log_words:
            log.info("assistant: passed over %r", text[:200])
        return True

    async def _family_voice(self, samples: np.ndarray, rate: int) -> bool | None:
        """Is the voice talking over LittleBot one of the family's (assistant.interrupt_voices: family)? True /
        False, or None when it can't be told: voice recognition off, nobody has a voiceprint, too little speech,
        or a game is waiting for anyone's answer."""
        voices = self._voices()
        if voices is None or self._game_waiting():
            return None
        return self._one_of_us(await voices.analyse(samples, rate, min_speech_s=0.6))

    def _one_of_us(self, heard: Any) -> bool | None:
        """``heard`` (``voices.service.Heard``) is one of the family's voices; None: it can't be told."""
        reason = str(getattr(heard, "reason", ""))
        if reason not in ("ok", "unsure"):
            log.info("assistant: family voice check: %s (%.1f s of speech)", reason or "?",
                     float(getattr(heard, "speech_s", 0.0)))
            return None
        best, needs = float(getattr(heard, "best", 0.0)), float(getattr(self.cfg, "interrupt_voice_score", 0.4))
        new = getattr(heard, "new", None)  # how likely it is nobody it knows: said by the usual voice model only
        family = heard.match is not None or (best >= needs if new is None else new < NOT_US)
        log.info("assistant: family voice check: %s closest=%.2f next=%.2f speech_s=%.1f %s",
                 "sure" if heard.match is not None else "like one of them" if family else "nobody's",
                 best, float(getattr(heard, "second", -1.0)), float(getattr(heard, "speech_s", 0.0)),
                 f"needs={needs:.2f}" if new is None else f"new={new:.2f}")
        return family

    def _family_known(self) -> bool:
        """Someone has a voiceprint (made with the voice model in use)."""
        voices = self._voices()
        try:
            return voices is not None and bool(voices.store.known())
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------ barge-in
    def _setup_barge_in(self) -> None:
        setup = getattr(self.audio, "setup_barge_in", None)
        if not callable(setup):
            return
        hooks: dict[str, Any] = {"on_change": self._barge_in_changed,
                                 "identify": getattr(getattr(self.ctx, "voices", None), "identify", None)}
        if getattr(self.audio, "barge_in_on", False) and getattr(self.ctx.config.chatgpt, "live_stop_words", False):
            try:
                from littlebot.audio.wakeword import wake_model_dir  # noqa: PLC0415
                from littlebot.chatgpt.live_audio import RATE  # noqa: PLC0415
                from littlebot.chatgpt.stop_words import StopWords  # noqa: PLC0415

                hooks["stop_words"] = StopWords.from_model(wake_model_dir(self.ctx.config),
                                                           rate=getattr(self.audio, "stop_words_rate", RATE))
            except Exception:  # noqa: BLE001 - stop words are optional
                log.debug("assistant: no stop words", exc_info=True)
        hooks["voice_said"] = lambda: " ".join((self._voice.heard if self._voice is not None else [])[-2:])
        hooks["turn_open"] = lambda: self._hearing_since is not None  # their words come when this turn ends
        if self.floor is not None:  # only the voice it is answering talks over it (floor.py)
            hooks["floor_band"] = self._floor_band
            if self.one is None:
                hooks["same_voice"] = self._floor_same_voice
            elif not getattr(self.audio, "anybody_stops", False):
                hooks["same_voice"] = self.one.same_voice
        if getattr(self.audio, "family_only", False):
            if self._voices() is None or not self._family_known():
                log.warning("assistant: only the family's voices should be listened to, but voice recognition "
                            "can't tell them yet (switch on 'Recognise family voices' and record each person's "
                            "voice on Who's who): it listens to anyone")
            hooks["family_voice"] = self._family_voice
        try:
            setup(**hooks)
        except TypeError:  # call audio without the floor's hooks (an older stand-in)
            hooks.pop("family_voice", None)
            hooks.pop("floor_band", None)
            hooks.pop("same_voice", None)
            hooks.pop("turn_open", None)
            with contextlib.suppress(TypeError):
                setup(**hooks)

    def _barge_in_changed(self, what: str, info: dict[str, Any]) -> None:
        if self._ended.is_set():
            return
        if what == "named":  # "Hey LittleBot" in the middle of it: by them, or by somebody who wants to talk with it now
            self._deadline = max(self._deadline, self._now() + self.cfg.first_words_seconds)
            if self.one is not None:
                self.one.named(info["samples"], bool(info.get("them")), float(info.get("alike") or 0.0))
        elif what == "interrupted":
            self._set_phase("hearing")
        elif what == "heard":  # their words confirmed it: the answer being said is dropped
            voice = self._voice
            if voice is None or (voice.first_audio_at is None and not voice.heard):
                return  # over the thinking sound, before any answer: their words join the question (_start_answer)
            self.barge_ins += 1
            self._cut_in_at = self._now()
            self._cut_in_turn = True
            self._record_cut()
            self._cut_answer()
            self._publish(ev.INTERRUPTED, {})
            log.info("assistant: interrupted; listening to them")
        elif what == "carried_on":  # a false alarm: it talks on
            self._set_phase("speaking" if self._answering() else "listening")
        elif what == "stop_word":
            said = str(info.get("said") or "stop")
            self.barge_ins += 1
            self._cut_in_at = self._now()
            self._record_cut()
            self.drop_unsaid()
            self._cut_answer()
            with contextlib.suppress(Exception):
                self.audio.drop_voice()
            self._publish(ev.INTERRUPTED, {"stop": True})
            if said in PAUSE_WORDS or said == HEY:  # "wait", "hold on": quiet, and listening for what they say next
                self._cut_in_turn = True
                wait = GAME_FOLLOW_UP_S if self._game_waiting() else max(2.0, float(self.cfg.follow_up_seconds))
                self._deadline = self._now() + wait
                self._set_phase("listening")
                log.info("assistant: '%s': quiet now, listening", said)
            else:  # "stop", "be quiet", "enough": quiet, and the conversation is over
                log.info("assistant: '%s': stopped", said)
                self._told_to_stop = True
                self.end(f"they said {said}")

    # ------------------------------------------------------------ the face and the dashboard
    async def _watch(self) -> None:
        """The mouth follows the voice; the phase follows the speaker; a stalled device is reopened."""
        last: tuple[float, str] | None = None
        sent = 0.0
        while not self._ended.is_set():
            now = self._now()
            speaking = bool(getattr(self.audio, "speaking", False))
            mouth = getattr(self.audio, "mouth", None) if speaking else (0.0, "closed")
            if mouth is None:
                mouth = (min(1.0, float(getattr(self.audio, "level", 0.0)) * 8.0), "")
            mouth = (round(float(mouth[0]), 2), str(mouth[1]))
            if mouth != last or (speaking and now - sent >= 0.15):
                last, sent = mouth, now
                self._publish(Topics.AUDIO_VISEME, {"level": mouth[0], **({"shape": mouth[1]} if mouth[1] else {})})
                if speaking and mouth[0] >= 0.05:
                    self.mouth_frames += 1  # for the turn's log line: the face's mouth really moved
            if not speaking and self.phase == "speaking" and not self._answering():
                self._set_phase("listening")
            stalled = getattr(self.audio, "stalled", None)
            which = stalled() if callable(stalled) else None
            if which is not None:
                log.warning("assistant: the %s stopped; opening the speaker and microphone again", which)
                try:
                    await asyncio.to_thread(self.audio.reopen)
                except Exception:  # noqa: BLE001
                    self.error = "audio"
                    self.end(f"the {which} stopped")
                    return
            await asyncio.sleep(POLL_S)

    def _set_phase(self, phase: str) -> None:
        if phase == self.phase:
            return
        self.phase = phase
        self.detail = {"listening": "Listening.", "hearing": "Hearing you.", "thinking": "Thinking...",
                       "speaking": "Talking."}.get(phase, self.detail)
        self._publish(ev.PHASE, {"phase": phase})
        state = {"speaking": RobotState.SPEAKING, "thinking": RobotState.THINKING}.get(phase, RobotState.LISTENING)
        sm = self.ctx.state
        if sm.state == state:
            self._our_state = state
        elif sm.transition(state, "assistant"):
            self._our_state = state

    def _publish(self, topic: str, data: dict[str, Any]) -> None:
        with contextlib.suppress(Exception):
            self.ctx.bus.publish(topic, data, source=OWNER)

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("assistant: a session task failed", exc_info=task.exception())
            if task is not self._answer:
                self.error = self.error or type(task.exception()).__name__
                self.end("failed")

    # ------------------------------------------------------------ cleanup
    async def _cleanup(self) -> None:
        self._ended.set()
        if self._voice is not None:
            self._voice.cancel()
        if self._told_to_stop and self.audio is not None:
            await self._stop_sound()
        if self.audio is not None:
            with contextlib.suppress(Exception):
                self.audio.mute()
        for t in list(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.stt is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.stt.aclose(), 3.0)
        if self.audio is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self.audio.close)
        if self._suspended:
            with contextlib.suppress(Exception):
                self.ctx.audio.resume("assistant")
        self._publish(Topics.AUDIO_VISEME, {"level": 0.0})
        if self.lease is not None:
            self.lease.release()
        current = self.ctx.state.state
        if self._our_state is not None and current in (RobotState.LISTENING, RobotState.SPEAKING, RobotState.THINKING):
            self.ctx.state.release(current, "assistant session ended")
        # Told to stop: quiet, the chat over, but awake (it slept at once before; "making it stop made it go to
        # sleep right away", the owner, 2026-12-08). "Go to sleep" still puts it to sleep.
        if self.carry is not None:
            self.carry.drop(self.end_reason or "session ended")
        if self._faces is not None:
            with contextlib.suppress(Exception):
                self._faces.close()
        self._heard_audio.clear()
        self._heard_n = 0
        waiting_s = self._held_n / float(STT_RATE)  # (speech-to-text never took it)
        self._held_audio, self._held_n = [], 0
        unsaid, self._unsaid = self._unsaid, []
        if self._told_to_stop:
            # told to stop: nothing waiting is said after all, and whatever the speaker has queued goes too ("I kept
            # asking it to stop talking, but it kept talking", the owner, 2026-12-10)
            unsaid = []
            with contextlib.suppress(Exception):
                self.ctx.audio.stop_output()
        for text in unsaid:  # an announcement that came as it ended: the speaker says it now
            self.svc.speak_later(text)
        self.end_reason = self.end_reason or ("failed" if self.error else "ended")
        self.phase = "ended"
        self._publish(ev.SESSION, {"active": False, "reason": self.end_reason[:60],
                                   "connected": self.connect_ms is not None, "heard_user": self.heard_user})
        log.info("assistant: session ended (%s) after %.1f s, %d turn(s)", self.end_reason,
                 self._now() - self._started, self.turns)
        whose = self.one.over() if self.one is not None else ""
        if whose:
            log.info("assistant: the one it talked with: %s", whose)
        if self.turns == 0 and self._listening_at is not None:
            self._log_no_turn(waiting_s)

    def _log_no_turn(self, waiting_s: float) -> None:
        """It listened and no turn came of it: one line that tells why from the log alone, in numbers and labels
        only, never a word or a sound (docs/ASSISTANT.md, "It hears its name, then nothing").

        The microphone as sent to speech-to-text (``mic_*``: seconds, loudest sample and RMS of full scale 1.0, the
        share of clipped samples, seconds louder than a quiet room, how long before the end it was last that loud),
        what was said with the wake word (``carry_*``), what was lost on the way (the gate shut on LittleBot's own
        sound, frames not read in time, the longest wait for a frame, what speech-to-text never took), the events
        speech-to-text gave the session, and its own counts (``stt_*``: ``UniversalStream.stats``)."""
        end = self._ended_at if self._ended_at is not None else self._now()
        listened_s = max(0.0, end - (self._listening_at if self._listening_at is not None else end))
        mic, carry, seen, audio = self._sent_mic, self._sent_carry, self._seen, self.audio
        quiet_ms = int(max(0.0, end - self._voice_at) * 1000) if self._voice_at is not None else -1
        try:
            gain = float(getattr(audio, "mic_gain", 1.0))
            gated_s = float(getattr(audio, "frames_gated", 0)) * 0.02
            lost_s = float(getattr(audio, "lost_s", 0.0)) + self._held_lost_s
        except (TypeError, ValueError):
            gain, gated_s, lost_s = 1.0, 0.0, self._held_lost_s
        stats = getattr(self.stt, "stats", None)
        numbers = _safe(stats) if callable(stats) else {"packets": getattr(self.stt, "packets", None)}
        own = "".join(f" stt_{re.sub(r'[^a-z0-9_]', '', str(k))[:24]}={v if isinstance(v, int) else round(v, 1)}"
                      for k, v in (numbers if isinstance(numbers, dict) else {}).items()
                      if isinstance(v, (int, float)) and not isinstance(v, bool))
        log.info("assistant no turn: stt=%s listened_s=%.1f carry_s=%.1f carry_peak=%.2f carry_rms=%.3f mic_s=%.1f "
                 "mic_peak=%.2f mic_rms=%.3f clipped_pct=%.1f voice_s=%.1f quiet_ms=%d gain=%.1f gated_s=%.1f "
                 "lost_ms=%d gap_ms=%d waiting_s=%.1f starts=%d partials=%d wake_only=%d ends=%d empty_ends=%d "
                 "errors=%s%s", self.stt_name or "-", listened_s, carry.seconds, carry.peak,
                 carry.rms, mic.seconds, mic.peak, mic.rms, mic.clipped_pct, mic.voice_n / float(STT_RATE), quiet_ms,
                 gain, gated_s, int(lost_s * 1000), int(self._gap_s * 1000), waiting_s, seen["start_of_turn"],
                 seen["partial"], seen["wake_only"], seen["end_of_turn"], seen["empty_end_of_turn"],
                 ",".join(re.sub(r"[^A-Za-z0-9_:-]", "", e) for e in self._stt_errors) or "-", own)

    async def _stop_sound(self) -> None:
        """Told to stop: STOP_SOUND through the call's own speaker, before it closes (nothing else is said)."""
        with contextlib.suppress(Exception):
            self.audio.drop_voice()
        with contextlib.suppress(Exception):
            self.audio.unmute()  # (cutting an answer off mutes it)
        if self.play_sound(STOP_SOUND, cue=True):
            await asyncio.sleep(STOP_SOUND_S)

    async def run_handover(self) -> list[str]:
        """The take-overs asked for in the last turn (a video, an activity, sleep), once everything is handed back."""
        if not self._handover:
            return []
        from littlebot.chatgpt.tools import RobotToolbox  # noqa: PLC0415

        box = RobotToolbox(self.ctx, mode="chat")
        box.pending, self._handover = self._handover, []
        return await box.run_pending()


def lease_for(svc: Any, end: Any) -> Any:
    """The session's lease: face, speaker and microphone at the parent's priority (as GPT-Live)."""
    return svc.ctx.arbiter.acquire(OWNER, [Resource.FACE, Resource.AUDIO_OUT, Resource.MICROPHONE], Priority.PARENT,
                                   on_preempt=lambda _lease, why: end(f"stopped ({why})"))


SNOOZE = re.compile(r"^\s*(?:(?:okay|ok|please|little ?bot)[\s,]*)*snooze(?: (?:it|that|the alarm))?(?: for \w+ "
                    r"minutes?)?[\s,]*(?:please)?[.!]*\s*$", re.I)
STOP_ALARM = re.compile(r"^\s*(?:(?:okay|ok|please|little ?bot)[\s,]*)*(?:stop|turn off|cancel|dismiss) (?:the |that )?"
                        r"(?:alarm|reminder)[\s,]*(?:please)?[.!]*\s*$|^\s*(?:i'?m up|i'?m awake|got it)[.!]*\s*$", re.I)


class _GatedToolbox:
    """An early answer's toolbox: a tool runs only once their turn really ended (``gate``)."""

    def __init__(self, box: Any, gate: asyncio.Event) -> None:
        self._box = box
        self._gate = gate

    def __getattr__(self, name: str) -> Any:
        return getattr(self._box, name)

    async def run(self, name: str, arguments: Any = None) -> str:
        await self._gate.wait()
        return await self._box.run(name, arguments)


def _words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]+", " ", text.lower()).split()


# The wake phrase at the start of what speech-to-text heard ("Hey, little bot. Who was Kublai Khan?"): the wake
# word's carry sends it first so the sentence is heard whole; LittleBot's name is no part of the question. After
# "hey", also as speech-to-text mishears it ("Hey, little bug." was answered "Hey there!", the robot, 2026-10-31;
# "Hello, bot." went to the brain as a whole turn, 2026-11-02).
_WAKE_LEAD = re.compile(r"^\s*(?:(?:hey|hi|hay|hello|a|okay|ok)[\s,.!]+)?(?:(?:little|lil|li'l)[\s-]*)?bot\b[\s,.!?]*|"
                        r"^\s*(?:(?:hey|hi|hay|hello|a|okay|ok)[\s,.!]+)?littlebot\b[\s,.!?]*|"
                        r"^\s*(?:hey|hi|hay|hello|okay|ok)[\s,.!]+(?:little|lil|li'l)[\s-]*(?:bought|boat|bug|bud|robot)\b"
                        r"[\s,.!?]*|"
                        r"^\s*(?:(?:hey|hi|hay|hello|a|okay|ok)[\s,.!]+)?(?:little|lil|li'l|middle|liddle)[\s-]*butt\b"
                        r"[\s,.!?]*|"
                        r"^\s*(?:(?:hey|hi|hay|hello|a|okay|ok)[\s,.!]+)?(?:middle|liddle)[\s-]*(?:bot|bought|boat)\b"
                        r"[\s,.!?]*", re.IGNORECASE)
# The wake phrase's own sound went first (their first turn), so their words start with it however it was heard
# ("little dots.", "middle butt,": the robot, 2026-10-31): a looser likeness, ending in a stop before more words.
_WAKE_LEAD_SENT = re.compile(r"^\s*(?:(?:hey|hi|hay|hello|a|okay|ok)[\s,.!]+)?(?:little|lil|li'l|middle|liddle|lidl)"
                             r"[\s-]*[bdp][oua][a-z]{0,4}[,.!?]+\s*(?=\S)", re.IGNORECASE)


def _squeeze_quiet(x: np.ndarray, rate: int, level: float, keep_s: float = CARRY_PAUSE_S) -> np.ndarray:
    """``x`` with every pause (20 ms frames quieter than ``level``) longer than ``keep_s`` shortened to it; the
    words are untouched, a quiet voice's too: a pause is also near the quietest of ``x`` (CARRY_QUIET_OVER) and
    far under its loudest (CARRY_QUIET_SHARE); what is under CARRY_QUIET_MIN always is one."""
    n = max(1, rate // 50)
    frames = len(x) // n
    if frames == 0:
        return x
    rms = np.sqrt(np.mean(np.square(x[: frames * n].reshape(frames, n)), axis=1))
    quietest, loudest = (float(v) for v in np.percentile(rms, (10, 95)))
    level = min(level, max(CARRY_QUIET_MIN, min(CARRY_QUIET_OVER * quietest, CARRY_QUIET_SHARE * loudest)))
    keep = max(1, int(round(keep_s * 50)))
    out: list[np.ndarray] = []
    run = 0
    for i in range(frames):
        run = run + 1 if rms[i] < level else 0
        if run <= keep:
            out.append(x[i * n:(i + 1) * n])
    out.append(x[frames * n:])
    return np.concatenate(out) if out else x


def _heard(text: str, *, phrase_first: bool = False) -> str:
    """What they said, without a wake phrase at its start ("" when that was all). ``phrase_first``: the wake
    phrase's sound went before these words (_WAKE_LEAD_SENT)."""
    rest = _WAKE_LEAD.sub("", text, count=1)
    if rest == text and phrase_first:
        rest = _WAKE_LEAD_SENT.sub("", text, count=1)
    return rest[:1].upper() + rest[1:] if rest and rest != text else rest


def _same_words(a: str, b: str) -> bool:
    """The same words, whatever the punctuation and case ("What's the weather?" / "what's the weather")."""
    def norm(t: str) -> str:
        return " ".join(re.sub(r"[^a-z0-9' ]+", " ", t.lower()).split())

    return norm(a) == norm(b)


def _child_name(ctx: Any) -> str | None:
    try:
        from littlebot.brain.prompts import clean_child_name  # noqa: PLC0415

        return clean_child_name((ctx.settings.get("profile") or {}).get("nickname"))
    except Exception:  # noqa: BLE001
        return None


def _claim(ctx: Any, voices: Any, text: str, playing: bool = False) -> Any:
    """They said who they are ("I'm Ali", "it's her dad"): the ``voices.naming.Claim``, else None. ``playing`` a game they
    have to say it clearly: "I'm Ali"."""
    try:
        from littlebot.voices.naming import claimed  # noqa: PLC0415

        claim = claimed(text, voices.store.people.people(), robot_name=ctx.config.robot_name, child=_child_name(ctx))
    except Exception:  # noqa: BLE001
        return None
    return None if playing and claim is not None and not claim.themselves else claim


async def _run_quiet(items: list[Any]) -> None:
    """Run quiet starts (``Session._start_quiet``), as ``RobotToolbox.run_pending`` does."""
    for p in items:
        label = getattr(p, "label", "?")
        try:
            started = await p.run()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("after the turn, %s didn't start (%s): %s", label, type(e).__name__, str(e)[:200])
            continue
        if started is not False:
            log.info("after the turn: %s (under the answer)", label)


# An instant command's turn kept in the history as the tool it stands for: with none, "How did you send it?" after
# "Can you send this picture to my phone?" -> "Sent to your phone." got "I should have checked that earlier: my last
# answer said it was sent, but I hadn't actually called the tool for it", and the photo was sent again (the robot,
# 2026-11-06).
INTENT_TOOLS = {"photo": "take_photo", "record": "start_recording", "stop_record": "stop_recording",
                "show_photos": "show_photos", "send_photo": "send_photo_to_phone", "volume": "set_volume",
                "pause": "pause_video", "resume": "resume_video", "skip": "skip_video", "stop_media": "stop_video",
                "save_clip": "save_last_minutes", "always_recording": "set_always_recording",
                "call": "whatsapp_call", "whatsapp": "open_whatsapp", "hang_up": "close_whatsapp"}


def _intent_done(said_by: str, words: str) -> list[str]:
    """For the history's note of what the tools did: an instant command's turn ("intent:send_photo"), or []."""
    tool = INTENT_TOOLS.get(said_by.removeprefix("intent:"))
    if tool is None:
        return []
    said = " ".join(str(words or "").split()).replace(";", ",")[:100]
    if said.endswith("?"):  # "Whose phone should I send it to: Ali's or Sara's?": nothing done yet
        return [f'{tool}: not done yet, your instant command asked "{said}"']
    return [f"{tool}: done by your instant command" + (f', and you said "{said}"' if said else "")]


# The face that goes with an answer LittleBot gives by itself (the brain picks its own).
_FACES = {"intent:thanks": "affectionate", "intent:bye": "happy", "intent:ideas": "happy", "intent:photo": "excited",
          "meeting": "happy"}


def _face_for(said_by: str, words: str) -> str | None:
    return "sleepy" if words in intents.ACK_NIGHT else _FACES.get(said_by)


def _sentences(text: str) -> list[Sentence]:
    from littlebot.assistant.sentences import SentenceSplitter  # noqa: PLC0415

    sp = SentenceSplitter()
    return [*sp.feed(text), *sp.flush()]


async def _show(ctx: Any, card: dict[str, Any]) -> None:
    with contextlib.suppress(Exception):
        await ctx.screens.show(card, source="assistant")


def _safe(fn: Any) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return None


__all__ = ["OWNER", "SessionFailed", "VoiceSession", "lease_for"]
