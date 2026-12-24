"""Who has the floor: the first voice of a round is the one LittleBot listens to and answers.

In a busy room (a party, the family at dinner, two people talking at once) speech-to-text hears everyone. Its turn
only ends on a pause, and with other people talking there never is one, so LittleBot never answered (the 30 s cap
ended the turn, on a mash of everyone's words). Its answer also waited for "them" to stop talking before it spoke,
and other people's words while it thought were added to the question, restarting it. The round now goes:

1. The first voice heard (the one that said "Hey LittleBot", or the first to talk when nobody holds the floor) takes
   the floor. Its voice is learned from its first second of speech: how loud it is at the microphone (they are
   talking TO the robot, so they are near it and louder than the room) and its pitch (a child's is ~250-450 Hz, a
   grown-up's ~85-260 Hz). With voice recognition switched on (opt-in: Who's who) its voiceprint too.
2. While they talk, every 20 ms of the microphone is either theirs (as loud as them, give or take
   ``assistant.floor_level_db``, at their pitch) or someone else's. Their turn ends when THEIR voice stopped for a
   pause, even if others go on talking (``Floor.holder_quiet_s``, used by the session to end the turn).
3. While LittleBot thinks and talks, other people's turns are ignored, and only the floor holder can talk over its
   voice (the barge-in detector gets their pitch band, and their voiceprint decides when there is one). Stop words
   ("stop", "wait") still work for anyone.
4. Once the answer has been said completely the floor is free again: whoever talks next holds it.

Nothing is kept: a few numbers about a voice (its level and pitch, and a voiceprint only while voice recognition is
on), forgotten when the round ends.
"""

from __future__ import annotations

import collections
import dataclasses
import logging
from typing import Any

import numpy as np

from littlebot.audio import dsp

log = logging.getLogger("littlebot.assistant.floor")

RATE = 16000
FRAME = RATE // 50  # 20 ms
PITCH_RATE = 8000  # pitch is looked for at this rate (16 kHz / 2), over 40 ms
MIN_LEVEL = 0.006  # quieter than this is nobody (the echo-cancelled ReSpeaker's room floor is ~0.002)
NOISE_OVER = 2.5  # ... and louder than the room's own noise by this much
LEARN_S = 0.8  # this much of their voiced speech learns who holds the floor
LEARN_MIN_S = 0.3  # less than this by the end of their turn: not enough to tell them from anyone else
SEED_LOOKBACK_S = 0.6  # a turn's start: its first syllables were heard this long before speech-to-text said so
PITCH_BAND = 1.4  # their pitch, give or take this factor (x / 1.4 .. x * 1.4), is theirs
CHILD_HZ = 250.0  # a voice pitched above this (median) is probably a child's
# Someone talking to the robot is at least this loud at its microphone. A quieter "voice" is a sound in the room (on
# the robot, 2026-12-12: its own listening sound at 425 Hz, level 0.022, and the tail of its own answer at 239 Hz,
# level 0.015, each became the voice to answer; people talking to it measured 0.19 and 0.25). Its pitch isn't
# trusted: the floor is held without a pitch band, so any grown-up can talk over the answer, as with no floor.
TRUST_LEVEL = 0.05
OTHERS_RECENT_S = 0.5  # someone else talked this recently: the room is busy
VOICED_R = 0.5  # normalised autocorrelation at the pitch: a voiced frame
SAME_VOICE = 0.40  # voiceprints this alike (cosine) are the same person ...
OTHER_VOICE = 0.25  # ... and this unlike, someone else (between: can't tell, the pitch and level decide)


@dataclasses.dataclass
class Voice:
    """What is known about the voice holding the floor (numbers only, never the sound)."""

    level: float  # its typical loudness at the microphone (RMS of its voiced 20 ms frames, median)
    pitch: float  # its median pitch in Hz, 0 when none was clear
    voiceprint: np.ndarray | None = dataclasses.field(default=None, repr=False)
    source: str = "speech"  # "wake" (the voice that said the wake word) | "speech"

    @property
    def child_like(self) -> bool:
        return self.pitch >= CHILD_HZ

    def band(self) -> tuple[float, float] | None:
        """Their pitch band (Hz), or None when no pitch was clear."""
        if self.pitch <= 0:
            return None
        return self.pitch / PITCH_BAND, self.pitch * PITCH_BAND

    def describe(self) -> str:
        pitch = f"{round(self.pitch)} Hz" if self.pitch else "no clear pitch"
        kind = ", probably a child" if self.child_like else ""
        vp = ", voiceprint" if self.voiceprint is not None else ""
        return f"{pitch}{kind}, level {self.level:.3f}{vp}"


def frame_pitch(window: np.ndarray) -> tuple[float, float]:
    """(F0 Hz, voicing 0..1) of a 40 ms window at PITCH_RATE (the barge-in detector's estimator)."""
    from littlebot.chatgpt.live_audio import estimate_pitch  # noqa: PLC0415 - one estimator for both

    return estimate_pitch(window, PITCH_RATE)


def profile(samples: np.ndarray, rate: int = RATE, *, source: str = "speech") -> Voice | None:
    """A ``Voice`` from a stretch of one person's speech (the wake phrase), or None if too little was voiced."""
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if rate != RATE and len(x):
        x = dsp.resample(x, rate, RATE)
    levels: list[float] = []
    pitches: list[float] = []
    prev = np.zeros(0, dtype=np.float32)
    floor = 0.0
    for i in range(0, len(x) - FRAME + 1, FRAME):
        f = x[i:i + FRAME]
        level = dsp.rms(f)
        low = f.reshape(-1, 2).mean(axis=1)
        window, prev = np.concatenate([prev, low]), low
        if level < max(MIN_LEVEL, floor * NOISE_OVER):
            floor = level if floor == 0 else 0.95 * floor + 0.05 * level
            continue
        levels.append(level)
        f0, voicing = frame_pitch(window)
        if voicing >= VOICED_R and f0 > 0:
            pitches.append(f0)
    if len(levels) * FRAME < LEARN_MIN_S * RATE:
        return None
    return Voice(float(np.median(levels)), float(np.median(pitches)) if len(pitches) >= 3 else 0.0, source=source)


class Floor:
    """Who holds the floor in this round, and what the microphone hears of them (see the module docstring).

    ``feed`` takes the session's 16 kHz microphone (any chunk size) with the time it was read. Single-threaded: the
    session's event loop calls everything."""

    def __init__(self, *, level_db: float = 12.0) -> None:
        self.level_ratio = 10 ** (-abs(float(level_db)) / 20)  # theirs: at least this x their typical level
        self.holder: Voice | None = None
        self._buf = np.zeros(0, dtype=np.float32)
        self._prev = np.zeros(0, dtype=np.float32)
        self.noise = 0.0  # the room's own level while nobody talks (follows quiet frames)
        # the last SEED_LOOKBACK_S of loud frames: (time, level, pitch) - a turn's start learns from them
        self._recent: collections.deque[tuple[float, float, float]] = collections.deque(
            maxlen=int(SEED_LOOKBACK_S * 50))
        self._learning: list[tuple[float, float]] | None = None  # (level, pitch) while learning the holder
        self.last_own: float | None = None  # the holder's voice was last heard then
        self.last_other: float | None = None  # someone else's voice was last heard then
        self.turn_own = 0  # 20 ms frames of the holder's voice since start_turn()
        self.turn_other = 0  # ... of other voices
        self.answered = False  # an answer was started this round (the floor is freed once it has been said)

    # ------------------------------------------------------------ the round
    @property
    def held(self) -> bool:
        return self.holder is not None

    @property
    def learning(self) -> bool:
        return self._learning is not None

    def take(self, voice: Voice, now: float) -> None:
        """``voice`` holds the floor now (the wake phrase's speaker)."""
        if voice.pitch > 0 and voice.level < TRUST_LEVEL:
            log.info("assistant: floor: a voice at %d Hz, but only %.3f loud: its pitch isn't used", round(voice.pitch),
                     voice.level)
            voice = dataclasses.replace(voice, pitch=0.0)
        self.holder, self._learning = voice, None
        self.last_own, self.answered = now, False
        log.info("assistant: floor to the voice that %s (%s)",
                 "woke it" if voice.source == "wake" else "spoke first", voice.describe())

    def begin(self, now: float) -> None:
        """Nobody holds the floor and someone started talking: learn their voice from what is being heard (its
        first syllables, heard a moment before speech-to-text said a turn started, included)."""
        if self.holder is not None or self._learning is not None:
            return
        self._learning = [(lv, f0) for t, lv, f0 in self._recent if now - t <= SEED_LOOKBACK_S]
        self.answered = False
        self._finish_learning(now)

    def release(self, why: str) -> None:
        """The round is over (its answer was said, or nobody really spoke): anyone may take the floor next."""
        if self.holder is None and self._learning is None:
            return
        if self.holder is not None:
            log.info("assistant: floor free again (%s)", why)
        self.holder, self._learning = None, None
        self.last_own, self.answered = None, False

    def set_voiceprint(self, voiceprint: Any) -> None:
        """The holder's voiceprint (voice recognition, when it is on), for telling them apart from anyone."""
        if self.holder is not None and voiceprint is not None and self.holder.voiceprint is None:
            vp = np.asarray(voiceprint, dtype=np.float32).reshape(-1)
            n = float(np.linalg.norm(vp))
            self.holder.voiceprint = vp / n if n > 0 else vp

    def same_voice(self, voiceprint: Any) -> bool | None:
        """True / False: ``voiceprint`` is / isn't the holder's; None when it can't be told."""
        held = self.holder.voiceprint if self.holder is not None else None
        if held is None or voiceprint is None:
            return None
        vp = np.asarray(voiceprint, dtype=np.float32).reshape(-1)
        if vp.size != held.size:
            return None
        n = float(np.linalg.norm(vp))
        score = float(np.dot(held, vp / n)) if n > 0 else 0.0
        if score >= SAME_VOICE:
            return True
        if score <= OTHER_VOICE:
            return False
        return None

    # ------------------------------------------------------------ one turn
    def start_turn(self) -> None:
        self.turn_own = self.turn_other = 0

    def turn_is_holders(self) -> bool:
        """The turn just heard was mostly the holder's voice (True when nobody holds the floor, or too little of
        it was voiced to tell)."""
        if self.holder is None:
            return True
        voiced = self.turn_own + self.turn_other
        if voiced < 10:  # under 200 ms voiced: can't tell
            return True
        return self.turn_own >= 0.4 * voiced

    def holder_quiet_s(self, now: float) -> float:
        """How long the holder's voice hasn't been heard (0 while nobody holds the floor)."""
        if self.holder is None or self.last_own is None:
            return 0.0
        return max(0.0, now - self.last_own)

    def others_talking(self, now: float) -> bool:
        return self.last_other is not None and now - self.last_other <= OTHERS_RECENT_S

    # ------------------------------------------------------------ the microphone
    def feed(self, samples: np.ndarray, now: float) -> None:
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        buf = np.concatenate([self._buf, x]) if len(self._buf) else x
        whole = len(buf) // FRAME * FRAME
        n = whole // FRAME
        for k, i in enumerate(range(0, whole, FRAME)):
            self._frame(buf[i:i + FRAME], now - (n - 1 - k) * 0.02)
        self._buf = buf[whole:].copy()

    def _frame(self, f: np.ndarray, t: float) -> None:
        level = dsp.rms(f)
        low = f.reshape(-1, 2).mean(axis=1)
        window, self._prev = np.concatenate([self._prev, low]), low
        if level < max(MIN_LEVEL, self.noise * NOISE_OVER):
            self.noise = level if self.noise == 0 else 0.97 * self.noise + 0.03 * level
            return
        f0, voicing = frame_pitch(window)
        f0 = f0 if voicing >= VOICED_R else 0.0
        self._recent.append((t, level, f0))
        if self._learning is not None:  # (what it learns from is theirs)
            self._learning.append((level, f0))
            self.last_own = t
            self.turn_own += 1
            self._finish_learning(t)
            return
        holder = self.holder
        if holder is None:
            return
        if self._is_holder(holder, level, f0):
            self.last_own = t
            self.turn_own += 1
        else:
            self.last_other = t
            self.turn_other += 1

    def _is_holder(self, holder: Voice, level: float, f0: float) -> bool:
        if level < holder.level * self.level_ratio:
            return False  # much quieter than them: someone further away
        band = holder.band()
        if band is None or f0 <= 0:
            return True  # no pitch to tell by (a consonant, or theirs wasn't clear): the level decides
        return band[0] <= f0 <= band[1]

    def _finish_learning(self, now: float) -> None:
        frames = self._learning
        if frames is None or len(frames) * 0.02 < LEARN_S:
            return
        levels = [lv for lv, _ in frames]
        pitches = [f0 for _, f0 in frames if f0 > 0]
        voice = Voice(float(np.median(levels)), float(np.median(pitches)) if len(pitches) >= 5 else 0.0)
        self.take(voice, now)

    def finish_learning_now(self, now: float) -> bool:
        """Their turn ended before LEARN_S of voice: learn from what there is (at least LEARN_MIN_S). True if the
        floor is held now."""
        frames = self._learning
        if frames is None:
            return self.holder is not None
        if len(frames) * 0.02 < LEARN_MIN_S:
            self._learning = None
            return False
        levels = [lv for lv, _ in frames]
        pitches = [f0 for _, f0 in frames if f0 > 0]
        self.take(Voice(float(np.median(levels)), float(np.median(pitches)) if len(pitches) >= 3 else 0.0), now)
        return True


__all__ = ["Floor", "Voice", "profile"]
