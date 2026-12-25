"""A conversation with one person, however many are in the room.

Whoever says "Hey LittleBot" has its attention until the conversation is over: nobody else's words are answered, end
their turn or talk over the voice. :class:`~littlebot.assistant.partner.Partner` works out whose voice is whose;
:class:`OneToOne` is what that takes in a session (session.py):

* the wake phrase is the first moment of their voice. LittleBot's ears follow it (``audio.follow``), and with
  "Recognise family voices" on it gets a voiceprint, which gets better with everything they say;
* speech-to-text gets what they say and silence for everything else (:meth:`hear`), a moment later where it isn't clear
  at once who it is. A turn that turns out to be somebody else's all the same gets no answer (:meth:`was_theirs`);
* nobody said "Hey LittleBot" (a button started it), or somebody was handed the conversation ("Sam wants to talk to
  you"): everybody is heard, and whoever says something first has it from then on (the baby's babbling isn't words);
* somebody else says "Hey LittleBot": now it is theirs (:meth:`named`);
* a voice game is for everybody (:meth:`everybody`).

Without voiceprints (voice recognition is off) the ears alone tell the voices apart; without LittleBot's own ears (the
old call audio) the voiceprints alone do, a turn at a time.

Nothing is recorded: the last seconds of the microphone and the moment of their voice stay in memory for as long as the
conversation lasts.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Sequence
from typing import Any

import numpy as np

from littlebot.assistant.partner import IN_DOUBT, STEP, Part, Partner, was_theirs
from littlebot.audio import dsp
from littlebot.voices.likeness import Sketch, first

log = logging.getLogger("littlebot.assistant")

RATE = 16000
PHRASE_LEAST_S = 0.4  # "Hey LittleBot" said quickly: less than that tells nothing about a voice
MORE_S = 0.5  # what they said right after it tells more about their voice if there is so much more of it
WAIT_S = 0.35  # an answer waits this long at most for "was that them?"
ADOPT_S = 1.0  # so much talking, and whoever it was has the conversation (when nobody said "Hey LittleBot")
FOLLOW_KNOWN_S = 10.0  # the ears get to know their voice better until so much of it was heard
SAME_PERSON, NOT_THEM = 1.0, -3.0  # odds (littlebot/voices/likeness.py): it is them after all; it surely isn't
# Two "Hey LittleBot" by one person? What the voiceprints' odds and the ears' are worth, and from what sum on it was.
PRINT_WORTH, EARS_WORTH, ONE_PERSON = 0.6, 0.75, 1.0
DOUBT = 1.0  # ... below this for every part of a turn, it may well have been somebody else: the brain is told so
LOUD = 0.01  # somebody talks there (RMS), when nobody can say it better
MOMENT_S = 6.0  # of their voice, kept for when the ears have to begin again
TELL_EARS = 2.0  # odds from which on the ears are told that they are wrong about who is talking
NAMED_AFTER_S = 0.25  # "Hey LittleBot" was over so long before the ears were sure of it
EXPECT = 0.25  # ... and how likely it is that the next one is them, when that has changed by so much (odds)
NOT_US = 0.7  # (assistant.listen_to: family) so likely nobody LittleBot knows: they get no answer


class OneToOne:
    """``voices()``: the voice recognition (littlebot/voices/service.py) while it may listen, else None. ``spawn``: runs a
    coroutine for as long as the session lasts. ``on_voice(heard)``: whose voice it is, as far as everything heard of it
    tells (``voices.service.Heard``). ``on_partner()``: the conversation is somebody else's from now on."""

    def __init__(self, *, voices: Callable[[], Any], spawn: Callable[[Coroutine[Any, Any, Any]], Any],
                 on_voice: Callable[[Any], None] | None = None, on_partner: Callable[[], None] | None = None,
                 bursts: bool = True) -> None:
        """``bursts``: whoever listens takes sound faster than it was said (speech-to-text does)."""
        self._voices = voices
        self._bursts = bursts
        self._spawn = spawn
        self._on_voice = on_voice
        self._on_partner = on_partner
        self.audio: Any = None
        self._moment: np.ndarray | None = None  # of their voice; None: it is nobody's yet
        self._had_it: Sketch | None = None  # the voice of whoever it was with before them
        self._everybody = False
        self._checks: set[asyncio.Task[Any]] = set()
        self._rest = np.zeros(0, dtype=np.float32)
        self._expected: float | None = None  # what the ears were told last (EXPECT)
        self._turn: list[Part] = []  # what the last turn was made of
        self.turned_away = 0  # for the log
        self._new_partner()

    def _new_partner(self, others: Sequence[Any] = ()) -> None:
        voices = self._voices()
        self.partner = Partner(others, voices.saved() if voices is not None else None, voiceprints=voices is not None,
                               bursts=self._bursts)
        self.partner.on_learned, self.partner.anybody = self._learned, not self.begun

    def met(self) -> None:
        """Somebody was put on Who's who, voice and all."""
        voices = self._voices()
        if voices is not None:
            self.partner.know_family(voices.saved())

    # ------------------------------------------------------------ whose it is
    @property
    def begun(self) -> bool:
        """It is known whose voice it belongs to."""
        return self._moment is not None

    @property
    def following(self) -> bool:
        """Only one voice is heard now."""
        return self.begun and not self._everybody

    @property
    def hears_one(self) -> bool:
        """... and LittleBot's own ears see to it: nothing of anybody else reaches speech-to-text."""
        return self.following and bool(getattr(self.audio, "follows", False))

    def begin(self, moment: np.ndarray | None, company: float | None = None) -> None:
        """Somebody has said "Hey LittleBot": ``moment`` (16 kHz float32, they alone). None, or too short to tell anything:
        whoever talks first has the conversation. ``company``: for how much (0..1) of the seconds before that somebody
        talked in the room; None: it isn't known."""
        self.partner.company(company)
        x = np.zeros(0, dtype=np.float32) if moment is None else np.asarray(moment, dtype=np.float32).reshape(-1)
        self._moment = x if len(x) >= PHRASE_LEAST_S * RATE else None
        self.partner.anybody = not self.begun
        if self._moment is not None and self._voices() is not None:
            self._check(self._know(self.partner, self._moment))

    def attach(self, audio: Any) -> None:
        """``audio``: the call audio of this session (once more when it is another one). Before it opens, best: then the
        ears know from the start whom to listen to."""
        self.audio = audio
        audio.leave_out = False  # whose words count is decided here (partner.py) ...
        audio.kept_back = lambda: self.undecided_s > 0  # ... a moment later, and the voice waits for them
        if self.following:
            self._follow()

    def _follow(self, sound: np.ndarray | None = None, *, more: bool = False) -> None:
        """The ears follow their voice (again), or, with ``more``, hear another moment of it."""
        audio = self.audio
        if audio is None or not getattr(audio, "follows", False):
            return
        likely = None if more else self.partner.likely  # (they expect them far too much until they are told)
        try:
            audio.follow(self._moment if sound is None else sound, first(self.partner.voice.voiceprint), more=more,
                         likely=likely)
        except Exception:  # noqa: BLE001 - everybody is heard then, as before
            log.warning("assistant: following one voice failed", exc_info=True)
            likely = None
        if not more:
            self._expected = likely

    async def _know(self, partner: Partner, moment: np.ndarray) -> None:
        """The voiceprint of the wake phrase."""
        voiceprint, seconds = await self._voiceprint(moment, PHRASE_LEAST_S)
        if voiceprint is None or partner is not self.partner or partner.known:
            return
        partner.know(voiceprint, seconds)
        if self.following:
            self._follow(moment, more=True)
        self._tell()

    async def said_at_once(self, sound: np.ndarray, rate: int) -> np.ndarray:
        """What was said in one breath with "Hey LittleBot" (``sound``, the wake phrase first, at ``rate``). -> what they
        said of it: silence where only others talked."""
        if not self.following or not len(sound):
            return sound
        x, theirs = np.asarray(dsp.resample(sound, rate, RATE), dtype=np.float32), sound
        if self.hears_one:
            try:
                from littlebot.audio.ears.one_voice import only_theirs  # noqa: PLC0415 - loads the network

                x = await asyncio.to_thread(only_theirs, x, self._moment, first(self.partner.voice.voiceprint))
                theirs = np.asarray(dsp.resample(x, RATE, rate), dtype=np.float32)
            except Exception:  # noqa: BLE001 - then all of it is taken for theirs, as before
                log.warning("assistant: telling who talked with the wake word failed", exc_info=True)
        if self._voices() is not None:
            self._check(self._know_better(self.partner, x))
        return theirs

    async def _know_better(self, partner: Partner, sound: np.ndarray) -> None:
        """More of their voice: the wake phrase, and what they said right after it."""
        voiceprint, seconds = await self._voiceprint(sound)
        if voiceprint is None or partner is not self.partner:
            return
        odds = partner.voice.odds(voiceprint, seconds)
        if odds is not None and (odds < 0 or seconds <= partner.voice.seconds + MORE_S):
            return  # (somebody else was heard louder than them; or there is hardly more of it than the phrase)
        partner.know(voiceprint, seconds)  # (the phrase is part of it)
        if self.following:
            self._follow(sound[-int(MOMENT_S * RATE):], more=True)
        self._tell()

    async def _voiceprint(self, sound: np.ndarray, least_s: float | None = None) -> tuple[np.ndarray | None, float]:
        voices = self._voices()
        if voices is None or not len(sound):
            return None, 0.0
        try:
            return await (voices.voiceprint(sound, RATE) if least_s is None else
                          voices.voiceprint(sound, RATE, least_s))
        except Exception:  # noqa: BLE001 - then the ears are believed
            log.debug("assistant: a voiceprint failed", exc_info=True)
            return None, 0.0

    async def same_voice(self, samples: np.ndarray, rate: int) -> bool | None:
        """Is the voice talking over LittleBot theirs? None: that can't be told (the ears decide)."""
        if not self.following:
            return None
        voiceprint, seconds = await self._voiceprint(dsp.resample(samples, rate, RATE))
        odds = self.partner.voice.odds(voiceprint, seconds)
        return None if odds is None or NOT_THEM < odds < SAME_PERSON else odds > 0

    async def whose(self, wait_s: float) -> Any:
        """Whose voice it is, by everything heard of it so far (``voices.service.Heard``), once the voiceprints of what was
        just said are there; None: nothing is known of it."""
        checks = {t for t in self._checks if not t.done()}
        if checks:
            await asyncio.wait(checks, timeout=wait_s)
        voices, v = self._voices(), self.partner.voice
        if voices is None or v.voiceprint is None:
            return None
        return voices.tell(v.voiceprint, v.seconds, one_voice=True)

    def everybody(self, on: bool) -> None:
        """Everybody may talk with it (a voice game waits for an answer), or only one again."""
        if on == self._everybody:
            return
        self._everybody = on
        if not self.begun:
            return
        if on:
            self.partner.believe()
            self._listen_to_all()
        else:
            self._follow()

    def _listen_to_all(self) -> None:
        if self.audio is not None and getattr(self.audio, "follows", False):
            self.audio.follow(None)

    def hand_over(self) -> None:
        """Somebody else will talk with it now ("Sam wants to talk to you"): whoever talks next."""
        self._pass_on(None)
        self._listen_to_all()
        self._tell_partner()

    def _pass_on(self, moment: np.ndarray | None) -> Partner:
        """The conversation is with somebody else from here on (None: it will be seen with whom). -> who had it."""
        old, voice = self.partner, self.partner.voice
        self._keep(old)
        self._moment, self._had_it = moment, voice
        self._new_partner([*old.others, voice] if voice.seconds else old.others)
        return old

    def _keep(self, partner: Partner) -> None:
        """What was heard of them makes their voiceprint on Who's who better, if it is surely them (a few numbers, and at
        most once in a while: voices.service.improve)."""
        voices, v = self._voices(), partner.voice
        if voices is None or v.voiceprint is None:
            return
        try:
            voices.improve(voices.tell(v.voiceprint, v.seconds, one_voice=True))
        except Exception:  # noqa: BLE001 - learning is a bonus
            log.debug("assistant: learning a voice failed", exc_info=True)

    def over(self) -> str:
        """The conversation has ended. -> how it went, for the log; "" if there is nothing to tell."""
        self._keep(self.partner)
        return self._counts() if self.begun else ""

    def _tell_partner(self) -> None:
        if self._on_partner is not None:
            self._on_partner()

    def named(self, samples: np.ndarray, them: bool, alike: float = 0.0) -> None:
        """Somebody said "Hey LittleBot" in the middle of it (``samples``): as far as the ears can tell ``them``, or
        somebody else, whom they follow already. ``alike``: how sure they are of it (the logarithm of the odds that it was
        them). A voiceprint of it can tell more, a moment later."""
        if not self.begun:
            return
        if them:
            if self._voices() is not None:
                self._check(self._them_again(self.partner, samples, alike))
            return
        before = self._moment
        old, moment = self._pass_on(samples), self._moment
        self.partner.go_on_from(old, NAMED_AFTER_S)
        self._check(self._somebody_else(self.partner, old, before, moment, alike))

    async def _somebody_else(self, partner: Partner, old: Partner, before: np.ndarray, moment: np.ndarray,
                             alike: float) -> None:
        """... or was it ``old``, whose voice sounded like ``before``, after all?"""
        voiceprint, seconds = await self._voiceprint(moment, PHRASE_LEAST_S)
        if partner is not self.partner:
            return
        if _one_person(old.voice.odds(voiceprint, seconds), alike):
            log.info("assistant: \"Hey LittleBot\" by the one it is talking with")
            partner.was(old)
            self._moment = np.concatenate([before, moment])[-int(MOMENT_S * RATE):]
            self._follow(before, more=True)
            return
        self._theirs_now(voiceprint, seconds)

    async def _them_again(self, partner: Partner, moment: np.ndarray, alike: float) -> None:
        """... or was it somebody else, after all?"""
        since = partner.heard_s
        voiceprint, seconds = await self._voiceprint(moment, PHRASE_LEAST_S)
        if partner is not self.partner or _one_person(partner.voice.odds(voiceprint, seconds), alike):
            return
        self._pass_on(moment)
        self.partner.go_on_from(partner, NAMED_AFTER_S + partner.heard_s - since)
        if self.following:
            self._follow()
        self._theirs_now(voiceprint, seconds)

    def _theirs_now(self, voiceprint: np.ndarray | None, seconds: float) -> None:
        log.info("assistant: somebody else said \"Hey LittleBot\": the conversation is theirs now")
        self._tell_partner()
        if voiceprint is not None:
            self.partner.know(voiceprint, seconds, isnt=self._had_it)
            if self.following:
                self._follow(more=True)
            self._tell()

    # ------------------------------------------------------------ the microphone
    def hear(self, y: np.ndarray, talking: bool | None) -> tuple[np.ndarray, bool | None]:
        """A piece of the microphone was read: ``y`` (16 kHz float32) is what of it is meant for speech-to-text, ``talking``
        whether somebody talks there (None: how loud it is has to tell). -> what speech-to-text gets now (nothing as long as
        it isn't clear whose words they are, and then all of them at once), and whether they say something in it."""
        if self._everybody or not getattr(self.audio, "follows", False) and self._voices() is None:
            return self._all_of_it(y, talking)  # (there is nothing to tell anybody apart by)
        piece = getattr(self.audio, "piece", None)
        if piece is None:  # the old call audio
            self._steps(np.concatenate([self._rest, y]), talking)
        else:
            room = np.asarray(piece.room, dtype=np.float32) / 32768.0
            eared = self.hears_one and piece.them is not None  # (None: the ears follow nobody (yet), or can't)
            them, others = (piece.them, piece.others) if eared else (float(piece.talking), None)
            self._step(room, them, others, y if piece.sent else None)
            self._expect()
        return self.partner.take()

    def _all_of_it(self, y: np.ndarray, talking: bool | None) -> tuple[np.ndarray, bool | None]:
        """Everybody is heard, and what was still kept back when that began comes first: it was said just before."""
        self.partner.believe()
        kept, theirs = self.partner.take()
        rest, self._rest = self._rest, self._rest[:0]
        return (np.concatenate([kept, rest, y]), theirs or talking) if len(kept) + len(rest) else (y, talking)

    def _steps(self, x: np.ndarray, talking: bool | None) -> None:
        n = len(x) // STEP * STEP
        for i in range(0, n, STEP):
            block = x[i:i + STEP]
            loud = float(np.dot(block, block)) >= LOUD * LOUD * STEP if talking is None else talking
            self._step(block, float(loud), None, block)
        self._rest = x[n:]

    def _step(self, room: np.ndarray, them: float, others: float | None, voice: np.ndarray | None) -> None:
        due = self.partner.hear(room, them, others, voice)
        if due is not None:
            self._judge(due)

    def _expect(self) -> None:
        """The ears are told how likely it is that whoever talks next is them: as long as LittleBot talks, they decide who
        may interrupt it."""
        likely = self.partner.likely
        if self.hears_one and (self._expected is None or abs(likely - self._expected) >= EXPECT):
            self._expected = likely
            self.audio.expect(likely)

    @property
    def undecided_s(self) -> float:
        """Somebody began to talk so long ago, and it isn't clear yet whether it is them (0: nobody did)."""
        return self.partner.undecided_s if self.following else 0.0

    # ------------------------------------------------------------ voiceprints
    def _check(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = self._spawn(coro)
        self._checks.add(task)
        task.add_done_callback(self._checks.discard)

    def _judge(self, part: Part) -> None:
        if self._voices() is not None:
            self._check(self._look_at(self.partner, part))
            return
        due: Part | None = part
        while due is not None:  # nothing but the ears to go by
            due = self.partner.judged(due, None, 0.0)

    async def _look_at(self, partner: Partner, part: Part) -> None:
        """Whose voice that part is: a voiceprint, and another one if one is wanted by then."""
        due: Part | None = part
        while due is not None and partner is self.partner:
            part, (voiceprint, seconds) = due, await self._voiceprint(due.sound())
            due = partner.judged(part, voiceprint, seconds)
            if voiceprint is not None and partner is self.partner and self.hears_one:
                self._tell_ears(part)

    def _tell_ears(self, part: Part) -> None:
        """What the ears got wrong about whoever is talking, by the voiceprint of what they have just said."""
        piece = getattr(self.audio, "piece", None)
        if piece is None or not self.partner.talks_on(part):
            return
        if part.odds >= TELL_EARS and piece.left_out:
            self.audio.told(True)
        elif part.odds <= -TELL_EARS and not piece.left_out:
            self.audio.told(False)

    def _learned(self, part: Part) -> None:
        """Another part that was surely theirs."""
        if self.following and self.partner.voice.seconds < FOLLOW_KNOWN_S:
            sound = part.sound()
            self._moment = np.concatenate([self._moment, sound])[-int(MOMENT_S * RATE):]
            self._follow(sound, more=True)
        self._tell()

    def _tell(self) -> None:
        voices, v = self._voices(), self.partner.voice
        if self._on_voice is None or voices is None or v.voiceprint is None:
            return
        try:
            self._on_voice(voices.tell(v.voiceprint, v.seconds, one_voice=True))
        except Exception:  # noqa: BLE001 - who it is is a bonus
            log.debug("assistant: telling whose voice it is failed", exc_info=True)

    # ------------------------------------------------------------ turns
    def in_doubt(self) -> bool:
        """What was heard of the turn so far (or in the one that has just ended) may well be somebody else's."""
        turn = self.partner.turn or self._turn
        return self.following and bool(turn) and max(p.odds for p in turn) < DOUBT

    def pass_over(self) -> None:
        """The turn that has just ended was nobody's (LittleBot's own voice, heard back)."""
        self.partner.turn_ended()

    def turn_over(self, words: bool) -> None:
        """A turn has just ended (``words``: with something said in it), and it is answered whoever said it (GPT-Live)."""
        turn = self._turn = self.partner.turn_ended()
        if words and not self.begun and not self._everybody:
            self._check(self._adopt(turn))

    async def was_theirs(self, words: bool = True, wait_s: float = WAIT_S, *, clearly: bool = False) -> bool:
        """A turn has just ended (``words``: with something said in it): True unless somebody else said it (``clearly``:
        or may well have). Waits ``wait_s`` at most for the voiceprints."""
        partner = self.partner
        turn = self._turn = partner.turn_ended()
        if self._everybody:
            return True
        checks = {t for t in self._checks if not t.done()}
        if checks and any(part.waits for part in turn):
            await asyncio.wait(checks, timeout=wait_s)
        if partner is not self.partner:
            return True  # ("Hey LittleBot" by somebody else came with it: what they say counts)
        if not self.begun:
            if words:
                await self._adopt(turn)
            return True
        if was_theirs(turn, DOUBT if clearly else IN_DOUBT):
            return True
        self.turned_away += 1
        return False

    def _counts(self) -> str:
        p = self.partner
        return f"{p.theirs_s:.0f} s of talking were theirs, {p.others_s:.0f} s somebody else's and left out, " \
               f"{self.turned_away} turn(s) of others got no answer, {p.voice.seconds:.0f} s of their voice known"

    async def _adopt(self, turn: list[Part]) -> None:
        """Nobody said "Hey LittleBot": whoever said this turn has the conversation from now on. If several have, whoever
        said most of it; and if that isn't clear, the next turn will tell."""
        voices = [[p for p in turn if (p.odds >= 0) is first_one] for first_one in (True, False)]
        less, talk = sorted(sum(p.talk_s for p in parts) for parts in voices)
        parts = max(voices, key=lambda parts: sum(p.talk_s for p in parts))
        sound = np.concatenate([p.sound() for p in parts]) if parts else np.zeros(0, dtype=np.float32)
        if talk < ADOPT_S or talk < 2 * less or len(sound) < ADOPT_S * RATE:
            return
        voiceprint, seconds = await self._voiceprint(sound)
        if self.begun:
            return
        log.info("assistant: from now on it listens to the voice that has just talked")
        self._pass_on(sound[-int(MOMENT_S * RATE):])
        self.partner.has_talked()
        if voiceprint is not None:
            self.partner.know(voiceprint, seconds)
        if self.following:
            self._follow()
        self._tell()


def _one_person(odds: float | None, alike: float) -> bool:
    """Whether two "Hey LittleBot" were said by the same person: what their voiceprints say (``odds``, None: nothing), and
    the ears (``alike``). Each of them alone is wrong about it about one time in ten. Together they take somebody else, who
    would talk to deaf ears then, for the same person one time in fifty; and the same person for somebody else one time in
    sixteen, or in seven when it was said over LittleBot's voice. They are heard just as well then."""
    if odds is None:  # (the ears follow either of them then)
        return alike >= 0.0
    return PRINT_WORTH * odds + EARS_WORTH * alike >= ONE_PERSON


def wake_phrase(carry: Any) -> np.ndarray | None:
    """"Hey LittleBot" as they said it (16 kHz float32), from what the wake word hands over (``audio.carry.SpeechCarry``);
    None: nobody said it."""
    moment = getattr(carry, "moment", None)
    if not callable(moment):
        return None
    return dsp.resample(np.asarray(moment(), dtype=np.float32), int(getattr(carry, "sample_rate", RATE) or RATE), RATE)


__all__ = ["OneToOne", "wake_phrase"]
