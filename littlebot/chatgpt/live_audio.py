"""Microphone and speaker for a live call: 20 ms frames in, the model's voice out.

Half-duplex gate: while LittleBot's speaker is playing the model's voice (and for ``echo_tail``
after), the microphone sends silence, or the model would hear itself and answer itself. "Speaking"
is measured on the audio actually handed to the speaker, so the gate follows what is audible, not
what arrived over the network.

Barge-in (:class:`BargeInDetector`): with PipeWire's echo cancelling (scripts/setup_echo_cancel.sh,
the ``littlebot_ec_*`` devices) a grown-up can talk over the voice. While the voice plays, the
microphone still sends silence, but the detector watches the echo-cancelled microphone for a
grown-up's voiced speech, louder than what is left of LittleBot's own voice. When it hears one
(:meth:`LiveAudio._interrupt`) the voice fades out at once and is *held*, and the microphone is
sent from their first word (a short ring buffer of what the gate kept back). ChatGPT's own turn
detection then takes their turn: once their words arrive (:meth:`LiveAudio.barge_in_heard`) the
held voice is dropped, and so is the rest of the turn they cut into, until the next one starts.
No words within ``false_alarm_s`` (a cough, the baby): the held voice plays on. Without echo
cancelling (``chatgpt.live_barge_in: auto``) it stays plain half-duplex.

The face's mouth follows the voice too: every block handed to the speaker gets a level and a
mouth shape (:class:`~littlebot.audio.dsp.VisemeEstimator`), stamped with the moment PortAudio
says it will be heard, and :attr:`LiveAudio.mouth` reads the one being heard now.

A call started by the wake word sends what was said with it first (:class:`CarryFeed`).

A USB microphone or speaker can stop mid-call (a power dip resets it, or another program still had
it): :meth:`LiveAudio.stalled` says which one went quiet, and :meth:`LiveAudio.reopen` opens both
again (littlebot/chatgpt/live.py does this, and ends the call if it doesn't help).

Nothing is recorded: samples only pass through small in-memory buffers.
"""

from __future__ import annotations

import asyncio
import collections
import dataclasses
import functools
import logging
import math
import re
import threading
import time
from typing import Any, Callable

import numpy as np

from littlebot.audio import devices as dev
from littlebot.audio import dsp
from littlebot.audio import ec_route
from littlebot.audio.errors import AudioDeviceError

log = logging.getLogger("littlebot.chatgpt.live")

RATE = 48000  # WebRTC / Opus
FRAME = RATE // 50  # 20 ms
MAX_QUEUED_S = 1.0  # more than this waiting for the speaker = we fell behind: drop the oldest
MOUTH_LEAD_S = 0.06  # report the mouth this early: polling (~20 Hz) and drawing the face take about that
MAX_OUTPUT_DELAY_S = 0.5  # a reported speaker delay above this is nonsense: ignore it
# CarryFeed: while frames wait to be sent, each pause is cut to KEEP_PAUSE_S (enough to keep words apart);
# the call is then back in real time at their first pause.
KEEP_PAUSE_S = 0.3
BEHIND_FRAMES = 2  # this many frames waiting = behind real time (fewer is ordinary jitter)
MAX_WAITING_S = 10.0  # never more than this waiting to be sent: the oldest goes
PACE_SLACK_S = 0.06  # a frame this late (the microphone or the encoder was slow) restarts the beat: no burst
STALL_S = 2.0  # no block from the microphone (or no request from the speaker) for this long: that stream stopped
OPEN_RETRY_S = 3.0  # a device still busy (a video's browser was just closed): keep trying this long
OPEN_RETRY_STEP_S = 0.25
REOPEN_S = 8.0  # reopen(): a device that went away mid-call is looked for this long
REOPEN_STEP_S = 0.5
# --- barge-in (BargeInDetector, LiveAudio._barge_frame); the main thresholds are BargeInSettings / config ---
FRAME_S = FRAME / RATE
PITCH_RATE = 8000  # the detector looks for a pitch in the microphone at this rate (48 kHz / 6)
ADULT_MIN_HZ = 75.0  # grown-ups' voices: about 80-260 Hz; a baby's babble 300-600 Hz
PITCH_MAX_HZ = 650.0
VOICED_R = 0.5  # normalised autocorrelation at the pitch: a voiced (pitched) sound
# Of a run's frames, at least this share voiced at a grown-up's pitch. Real speech through the ReSpeaker and the
# echo canceller has far fewer clearly pitched frames than the synthetic voices in the tests: on the robot
# (2026-10-29) a parent talking over the voice gave 30-56 %, so 0.4 let only one of three through.
ADULT_SHARE = 0.25
# Under the threshold this long: their speech (the run) ended; shorter gaps are consonants. It was 0.12: over the
# voice, the echo canceller dips a talker for longer than that between syllables, so a sentence came in pieces of
# 0.1-0.26 s, each "too short" (the robot, 2026-12-08: a follow-up question never got through).
GAP_S = 0.2
WARMUP_S = 0.3  # the voice's echo is measured this long in a call before anything can interrupt
STUCK_S = 2.0  # the voice played this long and its echo still isn't measured (every frame "loud"): measure it anyway
INITIAL_COUPLING = 1.0  # what is left of the voice at the microphone, relative to the speaker, before measuring
FLOOR_OVER = 3.16  # louder than the room's own noise by this much (10 dB) too
ROOM_S = 1.5  # the room has not been quieter than this for so long: that is its noise (BargeInDetector._room_floor)
# the echo of what the speaker played up to this long ago may still be at the microphone: on the robot (2026-10-31)
# the echo-cancelled microphone heard the voice 0.46 s after the speaker played it
ECHO_REF_S = 0.5
# The first words after a silence: the echo canceller lets the voice through for a moment (on the robot, 2026-10-31,
# five answers after ~28 s of quiet left 0.03-0.7 RMS, landing 0.3-0.8 s in; mid-answer sentences 0.001-0.1), loud
# and pitched like a grown-up (the voice is ~190 Hz): it held the answer as a false alarm. So for ONSET_GUARD_S
# after the voice starts again after ONSET_QUIET_S of quiet, nothing counts as someone talking over it.
ONSET_QUIET_S = 1.5
ONSET_GUARD_S = 1.0
ECHO_LEARN_MIN = 0.002  # the echo is measured only while the speaker plays at least this loud (RMS after volume)
ID_AFTER_S = 0.2  # ask voice recognition (ctx.voices) about a run once this much was heard
ID_TIMEOUT_S = 1.0
# assistant.interrupt_voices: family. Once the voice is held for someone, voice recognition says whether it is one
# of the family (the voiceprints on Who's who) from what they said since: first after FAMILY_FIRST_S of sound
# (FAMILY_MIN_S when their words are already there), once more after FAMILY_SECOND_S when that wasn't a family
# voice or was too little to tell. Not family: the voice plays on and their words are passed over. Too little
# speech to tell, even then: as without it. The words wait for the answer no longer than FAMILY_MAX_WAIT_S.
FAMILY_MIN_S = 0.8
FAMILY_FIRST_S = 1.2
FAMILY_SECOND_S = 2.4
FAMILY_KEEP_S = 6.0
FAMILY_MAX_WAIT_S = 4.0
FAMILY_CHECK_TIMEOUT_S = 2.0
# A raised voice: "STOP!" said loudly over a long answer is short (a fifth of a second), and a raised voice is higher
# than the same person's talking voice (a parent at 115-130 Hz read 250-360 Hz), so it was turned down as too short
# and as not the voice being answered: eleven times in three answers, none taken (the robot, 2026-12-08). A sound
# this much louder than what it had to reach, voiced, and under a baby's squeal interrupts whoever makes it.
# Pitch can't tell it from LittleBot's own voice coming back (the owner's raised voice read 260-300 Hz, the voice it
# played 200-270 Hz: a guard on that turned five real "stop"s down, 2026-12-08). Level can: its own voice came back
# at up to about 0.24 and interrupted itself at 0.15-0.24; the owner's "stop"s reached 0.31-0.87.
RAISED_FRAMES = 5  # loud frames (0.1 s)
RAISED_FRAMES_LOUDEST = 3  # enough when it reaches RAISED_LOUDEST (a clipped "STOP!" was 62 ms at 0.87)
RAISED_LOUDEST = 0.5
# ... and this much louder than the speaker itself was playing: when echo cancelling lets go for a moment the voice
# comes back about as loud as it was played (0.15-0.34 for 0.19-0.33 played; it interrupted itself), a person's
# "stop" was 2.9 to 5.9 times it.
RAISED_OVER_SPEAKER = 2.0
RAISED_OVER = 4.0  # its loudest frame over the threshold when it began
RAISED_MIN_LEVEL = 0.3  # and at least this loud (RMS; talking at arm's length is about 0.05)
RAISED_VOICED = 3  # frames with a pitch (a bang has none)
RAISED_MAX_HZ = 420.0
# A "raised voice" (RAISED_*) whose pitch is LittleBot's own, within this share, is its own voice leaking past the
# echo canceller as it gets loud again after a pause: 0.37 at 252 Hz in 0.1 s on the robot (2026-12-11; its voice
# is about 248 Hz), louder than the level the speaker was asked to play. Someone shouting over it reads at their
# own pitch (130 and 170 Hz the same evening).
RAISED_OWN_PITCH = 0.2  # (0.12 let one through at 254 Hz the same night)
RAISED_OWN_BACK_S = 1.2  # the voice's pitch over this long before now (its echo is up to a second late)
FAST_SPEECH_S = 0.2  # voice recognition says a grown-up: this much speech is enough
# A stop word ("stop", "wait" ... littlebot/chatgpt/stop_words.py) quiets the voice however short it was, when the
# detector heard this many frames louder than the voice's echo in a run that was still going at most STOP_RUN_S
# before the audio the word was found in ended, and not mostly above max_pitch_hz (a child, or its own echo).
STOP_LOUD_FRAMES = 3
STOP_RUN_S = 1.5
NOT_TAKEN_LINES = 30  # "barge-in not taken" log lines per call (a leaking echo makes many); the rest are only counted
WATCH_LOG_QUIET_S = 2.0  # the voice quiet this long: the "barge-in watch" log line for what it just said
# A stop word said higher than a grown-up's pitch still stops the voice: on the robot (2026-10-29) the parent's
# shouted "stop!" had no frame under live_barge_in_max_pitch_hz and was turned down three times. Not above this
# (the baby's squeals), nor a word the voice says itself as a filler ("hang on, the seven-day is up"), whose echo
# leaking through is higher than a grown-up's voice too.
STOP_MAX_PITCH_HZ = 400.0
# ... unless the recogniser is this sure of the word (not a filler the voice says itself). Over a long answer the
# echo canceller takes the low half off a parent's "stop!" and the pitch is read off a harmonic: on the robot
# (2026-10-31) a 101 Hz "stop" measured 571-608 Hz, higher than a baby's squeal, and the news was read on.
STOP_SURE_CONF = 0.9
# The echo canceller isn't taking the voice out (the detector's measured coupling at STOP_DEAF_COUPLING or more: on
# the robot it was 1.0 for the first answer after a restart, 0.05 to 0.2 once it had settled; 2026-12-12). Nothing
# they say can be louder than the voice's own echo then, so a stop word the recogniser is STOP_DEAF_CONF sure of,
# and that the voice didn't say itself, is taken without a sound to go with it ("stop talking" was heard, 0.81
# sure, and it talked on).
STOP_DEAF_COUPLING = 0.5
STOP_DEAF_CONF = 0.75
VOICE_FILLERS = frozenset({"wait", "wait a second", "wait a minute", "hold on", "hang on"})
# A stop word heard at the pitch the voice itself was playing then (within this share), and not STOP_SURE_CONF
# sure: its own echo leaking through. On the robot (2026-10-31) OpenAI's voice (about 200 Hz, under
# live_barge_in_max_pitch_hz) stopped itself mid-answer: "no stop" heard at 200 Hz, nobody talking.
OWN_PITCH_NEAR = 0.12
OWN_PITCH_KEEP = 600  # speaker blocks kept for it (about 6 s at 10 ms)
# Its own voice coming back. Echo cancelling lets go for a moment at the voice's loud syllables, and what comes
# through is as loud as a shout (up to 0.78 with nobody talking; the owner's own "stop" 0.31-0.87) and, read through
# the microphone, at the pitch of whoever it is answering: neither level nor pitch band can tell it from a person, and
# it paused or cut three answers in a minute (the robot, 2026-12-10). But it is a copy of what the speaker played a
# moment ago, so its pitch follows the speaker's frame for frame at one delay; a person's doesn't. Tried on that
# owner's recorded voice (about 136 Hz) against LittleBot's (about 248 Hz): a person's 0.3 s was taken for its own
# voice 0-1 % of the time, a copy of its own voice 9 times in 10.
OWN_TOL = 0.03  # a frame's pitch within this share of what the speaker played then
OWN_SHARE = 0.8  # this share of the run's voiced frames like that, at one delay: its own voice
OWN_MIN_VOICED = 3  # fewer voiced frames than this can't be judged (it interrupts as before)
OWN_ALL_UNDER = 6  # ... and fewer than this: every one of them
OWN_LAG_S = (-0.1, 1.0)  # the delays tried: speaker to microphone, through both sound paths
OWN_RUN_S = 0.6  # the last this much of the run is compared
OWN_HOP_S = 0.01  # the speaker's pitch is read this often
# A run taken for its own voice is looked at again after this many more loud frames, then twice as many, up to
# OWN_RECHECK_MAX (each look reads the pitch of 1.7 s of the speaker's audio: not something to do every frame).
OWN_RECHECK = 3
OWN_RECHECK_MAX = 12
# Said with no voice at all, so their "pitch" is noise (the robot measured a parent's "shh" at 579 Hz and turned it
# down, 2026-10-31): never judged by pitch. The voice saying one itself is still caught (_said_it_itself).
UNVOICED_STOPS = frozenset({"shh", "shush", "hush"})
PREROLL_MAX_S = 0.8  # the microphone kept for the pre-roll (in memory, the last 0.8 s only)
PREROLL_LEAD_S = 0.1  # the pre-roll starts this long before their speech did
QUIET_LEVEL = 0.0105  # RMS below which a frame of the pre-roll is a pause (as in littlebot/audio/carry.py)
FADE_S = 0.05  # the voice fades out (and back in) over this long
HOLD_MAX_S = 4.0  # the voice is held (not dropped) up to this long while deciding (FALSE_ALARM_MAX_S)
STILL_TALKING_S = 0.3  # loud this recently: they are still talking (a false alarm waits for them)
FALSE_ALARM_MAX_S = 4.0  # but no longer than this
HELD_TURN_MAX_S = 10.0  # ... or, while speech-to-text has their turn open (setup_barge_in's turn_open), this
# Nothing loud once the voice was held (after its last sound and the room's echo of it had died away): it was the
# voice's own echo leaking through, or a bump, not someone talking (they go on). It carries on after ECHO_HOLD_S, not
# false_alarm_s: on the robot (2026-10-31, the speaker at full volume) such a false alarm held the answer 2.5 s.
# What was already on its way to the speaker still echoes for about ECHO_REF_S after the voice is held.
ECHO_GONE_S = 0.55
ECHO_HOLD_S = 0.8
DROP_GAP_S = 0.25  # the turn they cut into has ended: the voice was quiet this long ...
USER_DONE_S = 0.25  # ... and they stopped talking this long ago (or their words are final)
DROP_MAX_S = 15.0  # never drop the voice longer than this
# LiveAudio's barge-in states: watching (the gate as usual), held (they cut in: the voice waits, they are heard),
# dropping (ChatGPT heard their words: the rest of the turn they cut into is dropped, they are heard).
_WATCH, _HELD, _DROPPING = "watch", "held", "dropping"
# assistant.interrupt: words. The voice talks on while speech-to-text listens to a sound over it: for at least
# SOFT_LISTEN_S, and while the sound goes on up to SOFT_LISTEN_MAX_S; then, with no words, it stops listening.
SOFT_LISTEN_S = 1.5
SOFT_LISTEN_MAX_S = 8.0


# ---------------------------------------------------------------------------------------------- barge-in
@dataclasses.dataclass
class BargeInSettings:
    """``chatgpt.live_barge_in*`` (littlebot/core/config.py, docs/CHATGPT.md)."""

    mode: str = "auto"  # auto: only with echo cancelling | on | off
    speech_s: float = 0.3  # voiced grown-up speech needed
    over_echo_db: float = 8.0  # louder than what is left of the voice (and the room's noise) by this much
    min_level: float = 0.008  # and at least this loud (RMS, full scale 1.0)
    max_pitch_hz: float = 260.0  # voiced above this: a child (doesn't interrupt)
    false_alarm_s: float = 2.5  # no words from ChatGPT by then: the voice carries on
    # Only a voice near the robot talks over it: a sound whose loudest moment stays under this (RMS) never does,
    # however long it goes on (a far-off voice, the TV in the next room). 0: any sound over the threshold may.
    near_level: float = 0.0
    # With a voice being answered, a raised voice interrupts only at that voice's pitch (the fix of 2026-12-11).
    # False: at any grown-up's pitch, as before it (for comparing the two on the robot).
    raised_at_their_pitch: bool = True
    # A sound over the voice is compared with what the speaker has just played (``sound_match``): at this match
    # or more it is LittleBot's own voice and doesn't interrupt. 0: only measured, for the log (match=...).
    own_match: float = 0.0

    @classmethod
    def from_config(cls, cfg: Any) -> BargeInSettings:
        d = cls()
        return cls(mode=str(getattr(cfg, "live_barge_in", d.mode) or d.mode).lower(),
                   speech_s=float(getattr(cfg, "live_barge_in_speech_ms", d.speech_s * 1000)) / 1000,
                   over_echo_db=float(getattr(cfg, "live_barge_in_over_echo_db", d.over_echo_db)),
                   min_level=float(getattr(cfg, "live_barge_in_min_level", d.min_level)),
                   max_pitch_hz=float(getattr(cfg, "live_barge_in_max_pitch_hz", d.max_pitch_hz)),
                   false_alarm_s=float(getattr(cfg, "live_barge_in_false_alarm_ms", d.false_alarm_s * 1000)) / 1000)


# Comparing a sound over the voice with what the speaker played (BargeInSettings.own_match): both as pictures of
# which tones are strong when (a spectrogram, MATCH_LO_HZ to MATCH_HI_HZ, a column every MATCH_HOP_S, each column's
# own loudness taken out). Its own voice coming back has the tones of what was played a moment before, in the
# same order, even clipped (clipping adds overtones, it doesn't move the ones there); someone talking doesn't.
LIMIT_BLOCK_S = 0.01
LIMIT_RELEASE_S = 0.12
LIMIT_VOICED = 0.004  # a block at least this loud (RMS) is the voice, not the pause between words
LIMIT_LEARN, LIMIT_LEARN_FAST = 0.005, 0.15  # how fast the usual loudness follows (per voiced block)
MATCH_WIN_S = 0.032
MATCH_HOP_S = 0.01
MATCH_LO_HZ, MATCH_HI_HZ = 150.0, 3600.0
MATCH_MIN_S = 0.25  # of microphone compared at least (shorter says nothing)
MATCH_MAX_S = 0.7
MATCH_BACK_S = 1.9  # of the speaker's sound it may be found in (its echo is up to a second late)
MATCH_FLOOR_DB = -80.0
MATCH_LOUD_DB = 20.0
MATCH_SMOOTH_HZ = 400.0  # a column's broad shape: its level averaged over this much around each tone


def _tone_picture(x: np.ndarray, rate: float) -> tuple[np.ndarray, np.ndarray]:
    """((columns, tones), columns): each tone's level every MATCH_HOP_S without the column's broad shape, and how
    loud each column is in dB."""
    win, hop = max(16, int(MATCH_WIN_S * rate)), max(1, int(MATCH_HOP_S * rate))
    n = (len(x) - win) // hop + 1
    freqs = np.fft.rfftfreq(win, 1.0 / rate)
    sel = (freqs >= MATCH_LO_HZ) & (freqs <= MATCH_HI_HZ)
    if n <= 0 or not sel.any():
        return np.zeros((0, int(sel.sum()))), np.zeros(0)
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(x[idx] * np.hanning(win)[None, :], axis=1))[:, sel] ** 2 / win
    db = np.maximum(10.0 * np.log10(spec + 1e-14), MATCH_FLOOR_DB)
    # each column without its broad shape (which every voice shares): what is left is where its tones are
    k = max(3, int(MATCH_SMOOTH_HZ / (rate / win)) | 1)
    pad = np.pad(db, ((0, 0), (k // 2, k // 2)), mode="edge")
    smooth = np.apply_along_axis(lambda row: np.convolve(row, np.ones(k) / k, mode="valid"), 1, pad)
    return db - smooth, 10.0 * np.log10(spec.sum(axis=1) + 1e-14)


def sound_match(mic: np.ndarray, played: np.ndarray, rate: float) -> tuple[float, float]:
    """How alike ``mic`` (the end of a sound over the voice) is to some stretch of ``played`` (what the speaker
    played until now), both mono at ``rate``: (-1..1, how long before now that stretch ended, in seconds). The
    microphone's picture is laid over the speaker's at every delay; the best fit is the match. (0.0, 0.0) when
    there is too little of either."""
    m, loud = _tone_picture(np.asarray(mic, dtype=np.float64), rate)
    p, _ = _tone_picture(np.asarray(played, dtype=np.float64), rate)
    t = len(m)
    if t < int(MATCH_MIN_S / MATCH_HOP_S) - 3 or len(p) < t:
        return 0.0, 0.0
    quiet = np.abs(p).sum(axis=1) < 1e-9  # the speaker played nothing then: no picture to fit
    # the sound itself counts, not the quiet before it: columns within MATCH_LOUD_DB of the loudest, the rest less
    w = np.clip((loud - (loud.max() - MATCH_LOUD_DB)) / MATCH_LOUD_DB, 0.0, 1.0) ** 2
    mw = m * w[:, None]
    mn = np.sqrt((mw * m).sum())
    if mn < 1e-9:
        return 0.0, 0.0
    lags = len(p) - t + 1
    windows = np.lib.stride_tricks.sliding_window_view(p, t, axis=0)  # (lags, tones, t)
    num = np.einsum("lft,tf->l", windows, mw)
    pn = np.sqrt(np.einsum("lft,lft,t->l", windows, windows, w))
    score = np.where(pn > 1e-9, num / np.maximum(pn * mn, 1e-12), 0.0)
    silent = np.convolve(quiet.astype(float), np.ones(t), mode="valid") > t / 2  # mostly silence there
    score[silent] = 0.0
    best = int(np.argmax(score))
    return float(score[best]), float((lags - 1 - best) * MATCH_HOP_S)


def estimate_pitch(x: np.ndarray, rate: int, lo: float = ADULT_MIN_HZ - 5, hi: float = PITCH_MAX_HZ) -> tuple[float, float]:
    """``(F0 in Hz, voicing 0..1)`` of a short mono stretch (40 ms) by normalised autocorrelation; F0 is 0 if none.

    Autocorrelation also peaks at twice the period (half the pitch), so the *shortest* period whose peak is
    nearly as high as the best one wins: a baby's 450 Hz must not read as a grown-up's 225 Hz."""
    n = len(x)
    if n < 16:
        return 0.0, 0.0
    x = x.astype(np.float64) - float(np.mean(x))
    energy = float(np.dot(x, x))
    if energy <= 1e-12:
        return 0.0, 0.0
    lag_min, lag_max = max(2, int(rate / hi)), min(n // 2, math.ceil(rate / lo))
    if lag_max <= lag_min + 2:
        return 0.0, 0.0
    nfft = 1 << (2 * n - 1).bit_length()
    spec = np.fft.rfft(x, nfft)
    ac = np.fft.irfft(spec.real * spec.real + spec.imag * spec.imag, nfft)[:lag_max + 2]
    lags = np.arange(lag_min - 1, lag_max + 2)
    r = ac[lag_min - 1:lag_max + 2] / energy * (n / (n - lags))  # unbiased: long lags overlap less
    mid = r[1:-1]
    best = float(np.max(mid))
    if best < 0.3:
        return 0.0, max(0.0, best)
    peaks = np.flatnonzero((mid >= r[:-2]) & (mid >= r[2:]) & (mid >= 0.85 * best))
    i = int(peaks[0]) + 1 if len(peaks) else int(np.argmax(mid)) + 1
    a, b, c = r[i - 1], r[i], r[i + 1]
    den = a - 2 * b + c
    shift = 0.5 * (a - c) / den if den < 0 else 0.0  # parabolic interpolation between lags
    lag = lags[i] + max(-0.5, min(0.5, shift))
    return float(rate / lag), float(max(0.0, min(1.0, b)))


@dataclasses.dataclass
class _Run:
    """One stretch of sound loud enough to be someone talking over the voice."""

    onset: float
    last_loud: float
    loud: int = 0
    adult: int = 0
    child: int = 0
    pitches: list[float] = dataclasses.field(default_factory=list)
    high: list[float] = dataclasses.field(default_factory=list)  # the pitches above a grown-up's
    grown_up: bool = False  # voice recognition: a grown-up
    vetoed: bool = False  # voice recognition: a child
    other_voice: bool = False  # not the voice being answered (the floor): can't talk over it, a stop word still works
    voice: str | None = None  # their name, from voice recognition
    asked: bool = False
    raised: bool = False  # it interrupted as a raised voice (RAISED_*), not by its length and pitch
    match: tuple[float, int] = (0.0, 0)  # (sound_match with what the speaker played, its delay in ms), for the log
    no_raise: bool = False  # at LittleBot's own pitch: only its length and pitch can interrupt now (not_raised)
    track: list[tuple[int, float]] = dataclasses.field(default_factory=list)  # (frame number, pitch), voiced frames
    own_voice: bool = False  # it followed the pitch the speaker played (OWN_*): LittleBot's own voice coming back
    own: tuple[int, int, int] = (0, 0, 0)  # (frames like the speaker's, voiced frames, at which delay in ms)
    recheck: int = 0  # nothing interrupts before this many loud frames (after it was taken for its own voice)
    own_checks: int = 0  # how often it was taken for its own voice
    loudest_played: float = 0.0  # the loudest the speaker played while it went on (echo_ref)
    peak: float = 0.0  # its loudest frame (RMS), and what a frame had to reach when it began: for the log only
    threshold: float = 0.0
    echo_ref: float = 0.0


class BargeInDetector:
    """Is a grown-up talking over LittleBot's voice? Looks at the echo-cancelled microphone 20 ms at a time.

    A frame counts when it is louder (by ``over_echo_db``) than what is left of the voice at the microphone after
    echo cancelling and than the room's own noise, and at least ``min_level``. What is left of the voice is
    measured all the time while only the voice plays: ``coupling`` is the microphone's level over the level the
    speaker played in the last ECHO_REF_S, tracked near the top of its spread (up fast, down slowly) and frozen
    while someone may be talking. Then a run of such frames must go on for ``speech_s`` (gaps of up to GAP_S are
    consonants), with at least ADULT_SHARE of it voiced at a grown-up's pitch (ADULT_MIN_HZ..``max_pitch_hz``)
    and more of it there than above (a child). So a cough (no pitch), a short "mm" (too short), the
    baby (too high), the voice's own echo (not louder than itself) and a quiet TV (the room's noise) don't.

    ``step`` costs one 1024-point FFT pair when a frame is loud, nothing more (measured: docs/CHATGPT.md).
    """

    def __init__(self, settings: BargeInSettings | None = None, rate: int = RATE) -> None:
        self.s = settings or BargeInSettings()
        self.rate = rate
        self._dec = max(1, rate // PITCH_RATE)
        self._over = 10 ** (self.s.over_echo_db / 20)
        self._prev = np.zeros(0, dtype=np.float32)  # the previous frame at PITCH_RATE (pitch over 40 ms)
        self.coupling = INITIAL_COUPLING
        self.floor: float | None = None
        self.voice_s = 0.0  # how long the echo has been measured (WARMUP_S)
        self._unmeasured_s = 0.0  # how long the voice has played with its echo not measured yet (STUCK_S)
        self._top: list[float] = []  # microphone level / speaker level of the frames measured then (_learn_top)
        self._room: collections.deque[float] = collections.deque(maxlen=round(ROOM_S / FRAME_S))  # (_room_floor)
        self.threshold = 0.0
        self.level = 0.0
        self.frames = 0  # frames seen (a run's ``track`` counts in these)
        self.run: _Run | None = None
        # the runs that ended lately: a stop word is recognised a moment (on the robot, over a second) after it
        self.recent: collections.deque[_Run] = collections.deque(maxlen=8)
        self.fired: _Run | None = None  # the run that interrupted last
        self._quiet_after: float = float("-inf")  # no echo measuring until then (someone may still talk)
        # The pitch band (Hz) of the voice LittleBot is answering (the assistant's floor holder,
        # littlebot/assistant/floor.py), or None. When set, a voiced frame in it counts as theirs ("adult" below)
        # and any other pitch as someone else's ("child"): a child it is answering can talk over it, nobody else.
        self.floor_band: tuple[float, float] | None = None
        # LiveAudio's "how alike is this to what the speaker played" (run.match), asked for a sound that ended
        # without interrupting, so its log line has the number too
        self.measure: Callable[[_Run], None] | None = None
        # For the log (numbers only): the sounds over the voice that didn't interrupt, by why, and their lines so far.
        self.not_taken: collections.Counter[str] = collections.Counter()
        self._not_taken_lines = 0

    def reset_run(self) -> None:
        self.run = None

    def not_theirs(self, run: _Run) -> None:
        """The run that just interrupted was the voice's own echo (LiveAudio._own_voice): it goes on as a run, and
        is looked at again once OWN_RECHECK more loud frames are in (someone may be talking by then)."""
        run.raised, run.own_voice = False, True
        run.recheck = run.loud + min(OWN_RECHECK_MAX, OWN_RECHECK << run.own_checks)
        run.own_checks += 1
        self.run, self.fired = run, None

    def not_raised(self, run: _Run) -> None:
        """The run that just interrupted as a raised voice is at LittleBot's own pitch (LiveAudio.
        _raised_at_own_pitch): it goes on as a run, and only 0.3 s of speech at a grown-up's pitch interrupts now
        (someone who does talk at its pitch still gets through that way)."""
        run.raised, run.no_raise = False, True
        run.recheck = run.loud + 1
        self.run, self.fired = run, None

    def step(self, frame: np.ndarray, echo_ref: float, now: float, *, voice_on: bool, guard: bool = False) -> bool:
        """One 20 ms frame (int16 or float, 48 kHz). ``echo_ref``: the loudest the speaker played lately (RMS after
        the volume), ``voice_on``: the voice is audible, ``guard``: its first words after a silence (ONSET_GUARD_S:
        nothing is loud then, and its echo isn't measured). True once per run, when it decides they are talking."""
        x = frame.astype(np.float32)
        if frame.dtype == np.int16:
            x = x / 32768.0
        self.frames += 1
        level = self.level = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        self._room_floor(level, voice_on)
        floor = self.floor if self.floor is not None else 0.0
        threshold = max(self.s.min_level, FLOOR_OVER * floor)
        if voice_on:
            threshold = max(threshold, self._over * self.coupling * echo_ref)
        self.threshold = threshold
        guarded = voice_on and guard
        # A loud frame isn't measured, and stops the measuring for a second (it may be someone talking). So an echo
        # that is loud before it is measured never was: one that arrives louder than the level the speaker played (a
        # hot microphone, the volume low), or one that jumps about from frame to frame (the canceller still
        # settling). Then nothing could cut in and every stop word was turned down ("nothing louder than its own
        # echo"), for the whole call. Still not measured after STUCK_S of voice: what is heard then is the echo,
        # loud or not, and the top of it is what counts.
        stuck = False
        if voice_on and not guarded and self.voice_s < WARMUP_S and echo_ref >= ECHO_LEARN_MIN:
            self._unmeasured_s += FRAME_S
            stuck = self._unmeasured_s >= STUCK_S
        loud = level >= threshold and not guarded and not stuck
        if stuck:
            self._learn_top(level, echo_ref)
        elif not loud and self.run is None and now >= self._quiet_after and not guarded:
            self._learn(level, echo_ref, voice_on)
        if not voice_on:  # nothing to talk over: only how loud it is matters (are they still talking?)
            if self.run is not None:
                self.recent.append(self.run)
            self.run = None
            self._prev = np.zeros(0, dtype=np.float32)
            return False
        n = len(x) // self._dec * self._dec
        low = x[:n].reshape(-1, self._dec).mean(axis=1)
        window = np.concatenate([self._prev, low])
        self._prev = low
        run = self.run
        if loud:
            if run is None:
                run = self.run = _Run(onset=now - FRAME_S, last_loud=now, threshold=threshold, echo_ref=echo_ref)
            run.last_loud, run.loud, run.peak = now, run.loud + 1, max(run.peak, level)
            run.loudest_played = max(run.loudest_played, echo_ref)
            self._quiet_after = now + 1.0
            f0, voicing = estimate_pitch(window, PITCH_RATE)
            band = self.floor_band
            if voicing >= VOICED_R and f0 > 0:
                run.track.append((self.frames, f0))
                if band is not None:  # the voice it is answering (theirs) or anyone else's
                    if band[0] <= f0 <= band[1]:
                        run.adult += 1
                        run.pitches.append(f0)
                    else:
                        run.child += 1
                        run.high.append(f0)
                elif ADULT_MIN_HZ <= f0 <= self.s.max_pitch_hz:
                    run.adult += 1
                    run.pitches.append(f0)
                elif f0 > self.s.max_pitch_hz:
                    run.child += 1
                    run.high.append(f0)
        elif run is not None and now - run.last_loud > GAP_S:
            self.run = None
            self.recent.append(run)
            self._missed(run)
            return False
        if run is None or run.vetoed or self.voice_s < WARMUP_S or run.loud < run.recheck:
            return False
        frames = max(1.0, (now - run.onset) / FRAME_S)
        need = FAST_SPEECH_S if run.grown_up else self.s.speech_s
        # only while they are still loud: a short "mm" ends, and the gap after it doesn't count as speech
        # More of it at their pitch than at any other. (For a day, with a floor holder, frames at other pitches did
        # not count against them: LittleBot's own voice coming back then passed whenever a quarter of it read at
        # their pitch, and it paused itself four times in one answer; the robot, 2026-12-10.)
        theirs = run.adult > run.child
        near = self.s.near_level
        if near > 0:
            if run.peak < near:
                return False  # far off so far (it may still come nearer: the run goes on)
            # (For an hour a sound this loud needed only 0.2 s of speech. LittleBot's own voice, leaking past the
            # echo canceller, is as loud as anyone near it: it paused itself; the robot, 2026-12-11.)
        if loud and now - run.onset + 1e-6 >= need and run.adult >= ADULT_SHARE * frames and theirs:
            self.fired, self.run = run, None
            return True
        # With a voice being answered, a raised voice is theirs only at their pitch. LittleBot's own voice comes
        # back past the echo canceller at 0.5 to 0.9 on its loud syllables, far over anything the speaker was asked
        # to play: three answers in a row were cut that way at 254, 264 and 417 Hz, none of it at the owner's pitch
        # (in_band=0; the robot, 2026-12-11). The owner's own cut-ins as a raised voice read at 130 and 170 Hz.
        at_their_pitch = self.floor_band is None or theirs or not self.s.raised_at_their_pitch
        if loud and not run.no_raise and at_their_pitch and self._raised(run):
            run.raised = True
            self.fired, self.run = run, None
            return True
        return False

    @staticmethod
    def _raised(run: _Run) -> bool:
        """A raised voice (RAISED_*): short and high, but far louder than anything the voice leaves behind."""
        need = RAISED_FRAMES_LOUDEST if run.peak >= RAISED_LOUDEST else RAISED_FRAMES
        if run.loud < need or run.adult + run.child < RAISED_VOICED:
            return False
        if run.peak < max(RAISED_MIN_LEVEL, RAISED_OVER * run.threshold, RAISED_OVER_SPEAKER * run.loudest_played):
            return False
        return float(np.median(run.pitches + run.high)) <= RAISED_MAX_HZ

    def _missed(self, run: _Run) -> None:
        """A grown-up-sounding run that ended without interrupting: say why in the log (the baby's babble and
        short noises aren't worth a line)."""
        speech = run.last_loud - run.onset
        if self.measure is not None and run.match == (0.0, 0) and run.loud >= STOP_LOUD_FRAMES:
            try:
                self.measure(run)
            except Exception:  # noqa: BLE001 - a number for the log
                log.debug("measuring a sound for the log failed", exc_info=True)
        self._say_not_taken(run, speech)
        if speech < 0.12 or run.adult < 3 or run.adult <= run.child:
            return
        frames = max(1, round(speech / FRAME_S))
        if self.voice_s < WARMUP_S:
            why = "the voice's own echo wasn't measured yet"
        elif run.vetoed:
            why = "voice recognition says it was a child"
        elif run.own_voice:
            return  # LittleBot's own voice coming back: nobody talked (the numbers are in "barge-in not taken")
        elif speech + 1e-6 < (FAST_SPEECH_S if run.grown_up else self.s.speech_s):
            why = f"too short: a pause longer than {GAP_S:.2f} s ended it"
        elif run.adult < ADULT_SHARE * frames:
            why = f"only {run.adult} of {frames} frames voiced at a grown-up's pitch"
        else:
            why = f"{run.child} of {frames} frames sounded higher, like a child ({run.adult} at a grown-up's pitch)"
        log.info("live voice: someone talked over the voice for %.2f s (pitch %d Hz) but it didn't stop: %s",
                 speech, round(self.pitch_of(run)), why)

    def _say_not_taken(self, run: _Run, speech: float) -> None:
        """Every sound over the voice that ended without interrupting, in numbers (never the sound): why, how long
        and how loud it was, and what it had to reach. The first NOT_TAKEN_LINES of a call; all are counted."""
        if run.loud < STOP_LOUD_FRAMES:
            return  # a click: not worth a count
        frames = max(1, round(speech / FRAME_S))
        if self.voice_s < WARMUP_S:
            why = "not_measured"
        elif run.vetoed:
            why = "other_voice" if run.other_voice else "child_by_voice"
        elif run.own_voice:
            why = "own_voice"
        elif 0 < run.peak < self.s.near_level:
            why = "far"
        elif speech + 1e-6 < (FAST_SPEECH_S if run.grown_up else self.s.speech_s):
            why = "short"
        elif run.adult + run.child == 0:
            why = "no_pitch"
        elif run.adult <= run.child:
            why = "other_pitch" if self.floor_band is not None else "high_pitch"
        elif run.adult < ADULT_SHARE * frames:
            why = "few_voiced"
        else:
            why = "ended"
        self.not_taken[why] += 1
        self._not_taken_lines += 1
        if self._not_taken_lines > NOT_TAKEN_LINES:
            return
        log.info("live voice: barge-in not taken: why=%s speech_ms=%d loud=%d in_band=%d above=%d pitch_hz=%d "
                 "peak=%.3f threshold=%.3f echo_ref=%.3f coupling=%.3f floor=%.3f measured_ms=%d own=%d own_of=%d "
                 "own_lag_ms=%d match=%.2f match_lag_ms=%d", why,
                 int(speech * 1000), run.loud, run.adult, run.child, round(self.pitch_of(run)), run.peak,
                 run.threshold, run.echo_ref, self.coupling, self.floor or 0.0, int(self.voice_s * 1000), *run.own,
                 *run.match)

    def _room_floor(self, level: float, voice_on: bool) -> None:
        """The room's noise is at least the quietest it has been in the last ROOM_S (while the voice is quiet).

        ``_learn`` only measures it in frames that aren't loud, and a frame is loud against ``min_level`` until a
        floor is known: a steady noise above that (the Pi's fan beside the microphone: about 0.02) was loud from the
        first frame, so it was never measured. It then counted as someone making sound: "still talking" for ever
        after a cut-in (a false alarm held the voice FALSE_ALARM_MAX_S), a "sound" that never ended under the voice's
        softer passages, and part of the echo (``_echo_of``)."""
        if voice_on:
            self._room.clear()
            return
        self._room.append(level)
        if len(self._room) == self._room.maxlen:
            low = max(min(self._room), 1e-6)
            if self.floor is None or low > self.floor:
                self.floor = low

    def _echo_of(self, level: float) -> tuple[float, bool]:
        """(What of ``level`` is the voice's echo, is it under the room's noise). The noise is not echo: counted
        as echo it reads as a share of whatever the speaker plays, so the louder the voice the more a person had to
        shout over a fan. An echo under the noise can't be measured, and can't be loud either (FLOOR_OVER)."""
        floor = self.floor or 0.0
        echo = math.sqrt(max(level * level - floor * floor, 0.0))
        return max(echo, floor, 1e-6), echo < floor

    def _learn(self, level: float, echo_ref: float, voice_on: bool) -> None:
        """Measure the echo (while only the voice plays) and the room's noise (while nothing does)."""
        if voice_on and echo_ref >= ECHO_LEARN_MIN:
            echo, under_noise = self._echo_of(level)
            ratio = math.log(echo / echo_ref)
            c = math.log(self.coupling)
            if self.voice_s < WARMUP_S:
                c += 0.3 * (ratio - c)  # the first measurements: get there quickly
            elif ratio > c:  # near the top of the echo's spread; in small steps, so the soft start of
                if not under_noise:  # someone's speech can't hide the rest of it (noise alone never raises it)
                    c += 0.05 * min(ratio - c, math.log(2.0))
            else:
                c += 0.01 * (ratio - c)
            self.coupling = math.exp(c)
            self.voice_s += FRAME_S
        elif not voice_on:
            lv = math.log(max(level, 1e-6))
            if self.floor is None:
                self.floor = max(level, 1e-6)
                return
            f = math.log(self.floor)
            f += (0.1 if lv < f else 0.005) * (lv - f)  # the quiet between sounds
            self.floor = math.exp(f)

    def _learn_top(self, level: float, echo_ref: float) -> None:
        """Measure an echo that was never quiet enough to be measured (STUCK_S): the loudest of the next WARMUP_S
        of it. Someone talking just then reads as echo too; it comes down again once they stop (``_learn``)."""
        self._top.append(self._echo_of(level)[0] / echo_ref)
        self.coupling = max(self._top)
        self.voice_s = len(self._top) * FRAME_S
        if self.voice_s >= WARMUP_S:
            log.info("live voice: barge-in echo measured late: after_ms=%d coupling=%.3f echo_ref=%.3f",
                     int(self._unmeasured_s * 1000), self.coupling, echo_ref)

    @staticmethod
    def pitch_of(run: _Run) -> float:
        """The run's median pitch at a grown-up's pitch, else above it (0: nothing voiced)."""
        pitches = run.pitches or run.high
        return float(np.median(pitches)) if pitches else 0.0


@dataclasses.dataclass
class _Watch:
    """The microphone while the voice talked, for one log line (LiveAudio._say_watch): counts and levels only."""

    frames: int = 0  # 20 ms frames with the voice audible
    guard: int = 0  # of them, those in which nothing interrupts (its first words after a silence, echo not measured)
    over: int = 0  # louder than a frame had to be
    clipped: int = 0  # with a sample at full scale
    level: float = 0.0  # summed, for the average
    peak: float = 0.0
    threshold: float = 0.0  # summed
    threshold_max: float = 0.0
    taken: int = 0
    false_alarms: int = 0
    stop_heard: int = 0
    stop_taken: int = 0


_GA_LEAD = (r"(?:oops|whoops|oopsie|oh|ah|uh|um|erm|hmm|sorry|so sorry|i'?m sorry|my bad|my mistake|pardon(?: me)?|"
            r"excuse me|no|nope|never ?mind|ok|okay|it'?s (?:ok|okay|fine|all right|alright)|all right|alright|sure|"
            r"yes|yeah|littlebot|little bot|lil bot|robot|bot)")
_GA_WHAT = (r"(?:go ahead|go on|carry on|keep going|keep talking|continue|(?:please |you can |you )continue|"
            r"you go(?: ahead| on)?|you first|after you|as you were|(?:please )?finish(?: what you were saying| your "
            r"sentence| it| that)?|go for it|(?:what )?you were saying|what were you saying|sorry (?:to interrupt|for "
            r"interrupting|i interrupted)|don'?t mind me|ignore me|ignore that|not you|nothing|it'?s nothing|"
            r"(?:i )?(?:wasn'?t|was not) talking to you|(?:i was )?talking to (?:the baby|her|him|them|someone else)|"
            r"wrong (?:robot|one|person))")
# Their whole turn, after they cut in, says only "carry on" (a careful list; anything more is a real turn).
GO_AHEAD = re.compile(rf"^(?:{_GA_LEAD} )*{_GA_WHAT}(?: (?:{_GA_LEAD}|please|then|again|sorry))*$")


def is_go_ahead(text: str) -> bool:
    """"oops, go ahead", "sorry, carry on", "never mind, keep going" ...: they didn't mean to interrupt."""
    plain = " ".join(re.sub(r"[^a-z' ]+", " ", text.lower().replace("’", "'")).split())
    return bool(plain) and GO_AHEAD.match(plain) is not None


def _latency_ms(stream: Any) -> float:
    """A stream's latency (PortAudio's figure, seconds) in ms for the log, 0 when it has none."""
    try:
        return max(0.0, float(getattr(stream, "latency", 0.0) or 0.0) * 1000)
    except (TypeError, ValueError):
        return 0.0


class LiveAudio:
    """Real devices through sounddevice (PortAudio). ``sd`` is injectable for tests."""

    stall_s = STALL_S

    def __init__(self, *, mic: int | str | None, speaker: int | str | None, volume: Callable[[], float],
                 mic_gain: Callable[[], float] = lambda: 1.0, half_duplex: bool = True, echo_tail_s: float = 0.45,
                 voice_level: float = 0.012, sd: Any = None, now: Callable[[], float] = time.monotonic,
                 open_retry_s: float = OPEN_RETRY_S, barge_in: BargeInSettings | None = None) -> None:
        self.mic_spec, self.speaker_spec = mic, speaker
        self._volume, self._mic_gain = volume, mic_gain
        self.half_duplex = half_duplex
        self.echo_tail_s = echo_tail_s
        self.voice_level = voice_level
        self._sd = sd
        self._now = now
        self._lock = threading.Lock()
        self._out: collections.deque[np.ndarray] = collections.deque()
        self._out_queued = 0
        self._in: collections.deque[np.ndarray] = collections.deque(maxlen=50)
        self._in_event: Any = None
        self._loop: Any = None
        self._in_stream: Any = None
        self._out_stream: Any = None
        self.mic_rate = RATE
        self.out_rate = RATE
        self._out_channels = 1
        self._in_resampler: Any = None
        self._pcm = np.zeros(0, dtype=np.int16)  # microphone audio at 48 kHz not yet sent
        self._out_resampler: Any = None
        self._pcm_resampler: tuple[int, Any] | None = None  # play_pcm's (source rate, dsp.StreamResampler)
        self._muted = False
        self._vol, self._vol_at = 0.0, float("-inf")
        self._last_loud = float("-inf")
        self._voice_onset = float("-inf")  # when the voice last started after ONSET_QUIET_S of quiet
        self._cue: collections.deque[np.ndarray] = collections.deque()  # play_cue's sounds, mixed over the voice
        self.level = 0.0  # last speaker block RMS (0..1)
        self._visemes: dsp.VisemeEstimator | None = None
        self._mouths: collections.deque[tuple[float, float, str]] = collections.deque(maxlen=64)  # (heard at, level, shape)
        self._mouth: tuple[float, str] = (0.0, "closed")
        self.mic_level = 0.0
        self.device_names = ("", "")
        # For the call's "still on" log line (littlebot/chatgpt/live.py, LiveCall._pulse): counts only, never sound.
        self.frames_in = self.frames_gated = self.frames_out = 0  # mic frames sent (of them silenced), voice frames
        self.peak_in = 0.0  # the loudest mic block since the last line
        # Seconds of microphone dropped unread: whoever reads the frames fell more than a second behind (a busy
        # event loop). A count only; the assistant's "no turn" log line says it.
        self.lost_s = 0.0
        self.open_retry_s = open_retry_s
        self._opened_at: float | None = None
        self.mic_at: float | None = None  # the latest block from the microphone (PortAudio's thread sets it)
        self.speaker_at: float | None = None  # the latest request for sound from the speaker
        # --- barge-in (see the module docstring); decided when the devices are open ---
        self.barge = barge_in or BargeInSettings(mode="off")
        self.echo_cancelled = False  # both devices are PipeWire's echo-cancelled ones
        self.barge_in_on = False
        # Only a stop word interrupts the voice (assistant.interrupt: stop_word): a sound over it, a far-off voice
        # or the TV, no longer pauses it to listen. Without the stop words' recogniser it has no effect.
        self.stop_words_only = False
        self.sounds_talked_through = 0
        # The voice talks on while speech-to-text listens to whoever talked over it, and stops only once their
        # words come (assistant.interrupt: words): a sound that isn't words to it, a far-off voice or the TV,
        # never pauses it. A stop word still stops it at once.
        self.listen_through = False
        # assistant.voice_peak_ratio: the voice's loud syllables kept under this many times its usual loudness
        # (VoiceLimiter). 0: as it comes.
        self.voice_peak_ratio = 0.0
        self._limiter: VoiceLimiter | None = None
        self.setup_note = ""  # which of the echo fixes are on (scripts/echo_lab.py), said in the log's watch line
        self._soft = False  # held that way now: listening, the voice still playing
        self._detector: BargeInDetector | None = None
        self._bstate = _WATCH
        self._ring: collections.deque[np.ndarray] = collections.deque(maxlen=int(PREROLL_MAX_S / FRAME_S))
        self._sendq: collections.deque[np.ndarray] = collections.deque()  # the pre-roll, then the microphone
        self._send_pause = 0
        # The pre-roll at once instead of at real time (read_frame then returns more than a frame): for a reader that
        # takes audio faster than real time (the assistant's speech-to-text), never for a WebRTC call (GPT-Live).
        self.burst_preroll = False
        self._hold = False  # the voice fades out and waits in the queue (PortAudio's thread reads this)
        self._hold_gain = 1.0  # PortAudio's thread only
        self._queue_cap_s = MAX_QUEUED_S
        self._played: collections.deque[tuple[float, float]] = collections.deque(maxlen=48)  # (heard at, RMS)
        # (heard at, the block at about PITCH_RATE, that rate): the voice's own pitch (OWN_PITCH_NEAR)
        self._played_low: collections.deque[tuple[float, np.ndarray, float]] = collections.deque(maxlen=OWN_PITCH_KEEP)
        self._identify: Callable[..., Any] | None = None  # ctx.voices.identify (optional)
        self._talking_with: Callable[[], Any] | None = None  # the call's current grown-up (optional)
        self._floor_band: Callable[[], tuple[float, float] | None] | None = None  # the voice being answered's pitch
        self._same_voice: Callable[..., Any] | None = None  # async: is it the voice being answered? (voiceprint)
        # assistant.interrupt_voices: family (FAMILY_*). family_voice(samples, rate): async, True / False / None
        self.family_only = False
        self._family_voice: Callable[..., Any] | None = None
        self._fam_state: str | None = None  # None | "listening" (not decided) | "family" | "unknown" (can't tell)
        self._fam_frames: list[np.ndarray] = []
        self._fam_tries = 0
        self._fam_busy = False
        self._fam_pending = False  # their words came before the answer: _confirm waits for it
        self._fam_force = False  # their turn has ended: decide from what there is
        self._fam_verdict: bool | None = None
        self._fam_done: asyncio.Event | None = None
        self.family_refused = 0
        self._turn_open: Callable[[], bool] | None = None  # speech-to-text is in the middle of their turn
        self._voice_said: Callable[[], str] | None = None  # the voice's words lately (optional)
        self._on_barge: Callable[[str, dict[str, Any]], None] | None = None
        self._stop_words: Any = None  # littlebot/chatgpt/stop_words.StopWords (optional)
        # (the stop word that interrupts now, ms to recognise it, how sure, the voice's own pitch then)
        self._stop_said: tuple[str, int, float, float] | None = None
        self._id_tasks: set[asyncio.Future[Any]] = set()
        self._barge_at = 0.0
        self._barge_run: _Run | None = None
        self._await_final = False  # their first final words after cutting in are still to come
        self._user_final = False
        self._user_loud_at = float("-inf")
        self._drop_at = 0.0
        self._frame_at: float | None = None  # the latest frame of the voice from the network
        self._quiet_since: float | None = None
        self.barge_ins = self.false_alarms = 0
        # --- for the log, numbers only (docs/ASSISTANT.md, "You say stop while it talks, and it talks on") ---
        self._out_delay_s = 0.0  # PortAudio's thread: how long after a block is filled it is heard
        # the voice was cut (when, "cut-in" / "dropped" / "muted", when their sound began): how soon was it quiet?
        self._cut: tuple[float, str, float | None] | None = None
        self._watch = _Watch()  # what the microphone was like while the voice talked ("barge-in watch")
        self._not_taken_seen: collections.Counter[str] = collections.Counter()  # the detector's counts at that line

    # ------------------------------------------------------------ lifecycle
    def open(self, loop: Any) -> None:
        sd = self._sd or dev.get_sounddevice()
        if sd is None:
            raise AudioDeviceError(f"PortAudio unavailable ({dev.sounddevice_error()})")
        self._loop = loop
        self._in_event = asyncio.Event()
        self._open_streams(sd)

    def reopen(self) -> None:
        """Close both streams and open them again (a stream stopped mid-call). Raises if they can't be opened.

        Blocking: call it from a worker thread. What the call reads keeps waiting on the same event, so
        the microphone simply carries on once it is back."""
        sd = self._sd or dev.get_sounddevice()
        if sd is None:
            raise AudioDeviceError(f"PortAudio unavailable ({dev.sounddevice_error()})")
        self._close_streams()
        try:
            self._open_streams(sd, retry_s=0.0)  # the same devices: quickest when the stream only stalled
            return
        except Exception as e:  # noqa: BLE001 - gone or reset: look for them again
            log.info("live audio: opening them again didn't work at once (%s); looking for them again", e)
        deadline = time.monotonic() + REOPEN_S
        while True:
            dev.refresh_portaudio()  # a USB device that was reset has a new index (done only while nothing is open)
            try:
                self._open_streams(sd)
                return
            except Exception:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(REOPEN_STEP_S)  # a USB microphone takes a few seconds to come back after a reset

    def _open_streams(self, sd: Any, retry_s: float | None = None) -> None:
        deadline = time.monotonic() + max(0.0, self.open_retry_s if retry_s is None else retry_s)
        tries = 0
        while True:
            tries += 1
            try:
                mic, spk = self._start_streams(sd)
                break
            except Exception as e:  # busy for a moment (Device unavailable): try again shortly
                if time.monotonic() + OPEN_RETRY_STEP_S > deadline:
                    raise
                if tries == 1:
                    log.info("live audio: the speaker or microphone isn't free yet (%s); trying again", e)
                time.sleep(OPEN_RETRY_STEP_S)
        self.device_names = (mic["name"], spk["name"])
        self._opened_at = self._now()
        self.mic_at = self.speaker_at = None
        self._decide_barge_in(mic, spk)
        log.info("live audio: mic %s @ %d Hz, speaker %s @ %d Hz%s, latency mic %.0f ms / speaker %.0f ms; %s",
                 mic["name"], self.mic_rate, spk["name"], self.out_rate, f" (after {tries} tries)" if tries > 1 else "",
                 _latency_ms(self._in_stream), _latency_ms(self._out_stream), self._mode_note())

    def _decide_barge_in(self, mic: dict[str, Any], spk: dict[str, Any]) -> None:
        self.echo_cancelled = dev.is_echo_cancel_device(mic, "input") and dev.is_echo_cancel_device(spk, "output")
        if self.echo_cancelled:
            ec_route.ensure_soon()  # the canceller really plays on the speaker (not a socket nobody hears)
        mode = (self.barge.mode or "auto").lower()
        self.barge_in_on = self.half_duplex and (mode == "on" or (mode == "auto" and self.echo_cancelled))
        if self.barge_in_on and self._detector is None:
            self._detector = BargeInDetector(self.barge)  # kept across a reopen: the echo stays measured
            self._detector.measure = lambda run: self._measure_match(run, self._now())

    def _mode_note(self) -> str:
        ec = "echo cancelling on (PipeWire)" if self.echo_cancelled else "no echo cancelling"
        if self.barge_in_on:
            return f"{ec}: a grown-up can talk over the voice (barge-in on)"
        if not self.half_duplex:
            return f"{ec}, microphone always open (live_half_duplex: false)"
        why = "live_barge_in: off" if self.barge.mode == "off" else "needs echo cancelling"
        return f"{ec}: one at a time (half-duplex; barge-in off, {why})"

    def setup_barge_in(self, *, identify: Callable[..., Any] | None = None,
                       on_change: Callable[[str, dict[str, Any]], None] | None = None,
                       talking_with: Callable[[], Any] | None = None, stop_words: Any = None,
                       voice_said: Callable[[], str] | None = None,
                       floor_band: Callable[[], tuple[float, float] | None] | None = None,
                       same_voice: Callable[..., Any] | None = None,
                       turn_open: Callable[[], bool] | None = None,
                       family_voice: Callable[..., Any] | None = None) -> None:
        """The call's hooks: ``identify(samples, rate)`` (ctx.voices, optional) and ``on_change(what, info)``
        with what = "interrupted" (the voice stopped for them), "heard" (ChatGPT has their words) or
        "carried_on" (a false alarm: the voice plays on). ``talking_with()``: the person_id of the grown-up
        the voice is talking with, or None: someone else recognised cutting in doesn't stop the voice (they
        were talking to each other). ``stop_words``: a ``StopWords`` (closed with the audio). ``voice_said()``:
        the voice's words lately (a stop word it said itself is its own echo). ``floor_band()``: the pitch band of
        the voice being answered (the assistant's floor holder), or None; ``same_voice(samples, rate)``: async,
        True / False / None: that voice or not, by voiceprint (decides before ``identify``; with a floor holder a
        child isn't turned down for being a child). Called in the event loop."""
        self._floor_band = floor_band if callable(floor_band) else None
        self._same_voice = same_voice if callable(same_voice) else None
        self._family_voice = family_voice if callable(family_voice) else None
        self._turn_open = turn_open if callable(turn_open) else None
        self._identify = identify if callable(identify) else None
        self._on_barge = on_change
        self._talking_with = talking_with if callable(talking_with) else None
        self._voice_said = voice_said if callable(voice_said) else None
        if self._stop_words is not None and self._stop_words is not stop_words:
            self._stop_words.close()
        self._stop_words = stop_words

    def _start_streams(self, sd: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        import av  # noqa: PLC0415  (comes with aiortc)

        mic = dev.find_device(self.mic_spec, "input")
        spk = dev.find_device(self.speaker_spec, "output")
        self.mic_rate = self._pick_rate(sd.check_input_settings, mic, 1)
        self.out_rate, self._out_channels = self._pick_output(sd, spk)
        self._in_resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        self._out_resampler = av.AudioResampler(format="s16", layout="mono", rate=self.out_rate)
        with dev._PA_LOCK:  # noqa: SLF001 - same lock the audio service uses around PortAudio
            self._out_stream = sd.OutputStream(device=spk["index"], samplerate=self.out_rate, channels=self._out_channels,
                                               dtype="float32", blocksize=self.out_rate // 50, latency="high",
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
        try:
            self._out_stream.start()
            self._in_stream.start()
        except Exception:
            self._close_streams()
            raise
        return mic, spk

    @staticmethod
    def _pick_rate(check: Callable[..., Any], d: dict[str, Any], channels: int) -> int:
        for rate in dev._rate_candidates(RATE, d.get("default_samplerate") or 0):  # noqa: SLF001
            try:
                check(device=d["index"], channels=channels, samplerate=rate, dtype="int16")
                return rate
            except Exception:  # noqa: BLE001
                continue
        raise AudioDeviceError(f"{d['name']}: no usable sample rate")

    def _pick_output(self, sd: Any, d: dict[str, Any]) -> tuple[int, int]:
        for channels in (1, 2):
            if channels > max(1, int(d.get("max_output_channels") or 1)):
                continue
            for rate in dev._rate_candidates(RATE, d.get("default_samplerate") or 0):  # noqa: SLF001
                try:
                    sd.check_output_settings(device=d["index"], channels=channels, samplerate=rate, dtype="float32")
                    return rate, channels
                except Exception:  # noqa: BLE001
                    continue
        raise AudioDeviceError(f"{d['name']}: no usable sample rate / channel layout")

    def close(self) -> None:
        self._say_quiet(closing=True)
        self._say_watch()
        self._close_streams()
        with self._lock:
            self._out.clear()
            self._out_queued = 0
            self._in.clear()
        self._pcm = np.zeros(0, dtype=np.int16)
        self.level = self.mic_level = 0.0
        self._mouths.clear()
        self._mouth = (0.0, "closed")
        self._opened_at = None
        for t in list(self._id_tasks):
            t.cancel()
        self._id_tasks.clear()
        if self._stop_words is not None:
            self._stop_words.close()
            self._stop_words = None
        self._ring.clear()
        self._sendq.clear()
        self._bstate, self._hold, self._barge_run, self._await_final = _WATCH, False, None, False

    def _close_streams(self) -> None:
        for name in ("_in_stream", "_out_stream"):
            stream = getattr(self, name)
            setattr(self, name, None)
            if stream is None:
                continue
            with dev._PA_LOCK:  # noqa: SLF001
                try:
                    stream.abort()  # not stop(): that waits for a stream that stalled (a USB device that went away)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    log.debug("closing live audio stream failed", exc_info=True)
                dev._stream_closed()  # noqa: SLF001

    # ------------------------------------------------------------ state
    def stalled(self) -> str | None:
        """"microphone" or "speaker" when that stream has given nothing for STALL_S (it stopped), else None."""
        if self._opened_at is None:
            return None
        now = self._now()
        if now - (self.mic_at if self.mic_at is not None else self._opened_at) >= self.stall_s:
            return "microphone"
        if now - (self.speaker_at if self.speaker_at is not None else self._opened_at) >= self.stall_s:
            return "speaker"
        return None

    @property
    def speaking(self) -> bool:
        """The model's voice is audible now (or was within the echo tail); never while someone cut in."""
        return (self._bstate == _WATCH or self._soft) and self._now() - self._last_loud < self.echo_tail_s

    @property
    def mic_open(self) -> bool:
        return self._bstate != _WATCH or not (self.half_duplex and self.speaking)

    @property
    def interrupted(self) -> bool:
        """Someone cut in: the voice is held (deciding) or the turn they cut into is being dropped."""
        return self._bstate != _WATCH

    @property
    def voice_held(self) -> bool:
        """Someone cut in and it isn't decided yet: the voice is held, not dropped (it may still play on)."""
        return self._bstate == _HELD

    @property
    def mouth(self) -> tuple[float, str]:
        """``(level 0..1, viseme)`` of the voice heard right now, for the face's lip-sync.

        Blocks are stamped with when the speaker will play them, so this follows the sound, not
        the network; it runs :data:`MOUTH_LEAD_S` early to make up for the face's own delay.
        """
        now = self._now() + MOUTH_LEAD_S
        q = self._mouths
        while q and q[0][0] <= now:  # only this reader pops; the audio thread only appends
            _, level, shape = q.popleft()
            self._mouth = (level, shape)
        return self._mouth

    def mute(self) -> None:
        """Silence the speaker at once and drop whatever is queued (safety cut, hang-up)."""
        self._mark_cut("muted")
        self._muted = True
        with self._lock:
            self._out.clear()
            self._out_queued = 0
        self._mouths.clear()
        self._mouth = (0.0, "closed")

    # ------------------------------------------------------------ microphone
    def flush_input(self, keep_s: float = 0.0) -> None:
        """Forget the microphone audio not read yet but its last ``keep_s`` seconds (the assistant opens the call
        audio while the wake word still listens: what was heard until the wake word let go is in its carry)."""
        with self._lock:
            keep: list[np.ndarray] = []
            if keep_s > 0 and self._in:
                per = max(1, len(self._in[-1])) / float(self.mic_rate or RATE)
                keep = list(self._in)[-max(1, math.ceil(keep_s / per)):]
            self._in.clear()
            self._in.extend(keep)
            self.lost_s = 0.0  # (what was dropped before this was not wanted either)
        self._pcm = np.zeros(0, dtype=np.int16)

    @property
    def mic_gain(self) -> float:
        """The gain the microphone's samples are multiplied by before they are sent (audio.input_gain, 0-4)."""
        try:
            return max(0.0, min(4.0, float(self._mic_gain())))
        except (TypeError, ValueError):
            return 1.0

    def input_behind_s(self) -> float:
        """How far behind the microphone the call reads: audio heard but not sent yet (seconds, for the log)."""
        with self._lock:
            waiting = sum(len(b) for b in self._in) / float(self.mic_rate or RATE)
        return waiting + len(self._pcm) / float(RATE) + len(self._sendq) * FRAME_S

    def _record_cb(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:  # PortAudio thread
        block = np.array(indata[:, 0], dtype=np.int16, copy=True)
        self.mic_at = self._now()
        with self._lock:
            if len(self._in) == self._in.maxlen:  # nobody read it in time: the oldest block goes
                self.lost_s += len(self._in[0]) / float(self.mic_rate or RATE)
            self._in.append(block)
        loop, ev = self._loop, self._in_event
        if loop is not None and ev is not None:
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:  # loop closed
                pass

    async def _next_block(self) -> np.ndarray:
        while True:
            with self._lock:
                block = self._in.popleft() if self._in else None
                if not self._in and self._in_event is not None:
                    self._in_event.clear()
            if block is not None:
                return block
            await self._in_event.wait()

    async def read_frame(self) -> np.ndarray:
        """The next 20 ms of microphone audio at 48 kHz (int16, mono); silence while the gate is shut."""
        import av  # noqa: PLC0415

        while len(self._pcm) < FRAME:
            block = await self._next_block()
            gain = self.mic_gain
            if gain != 1.0:
                block = np.clip(block.astype(np.float32) * gain, -32768, 32767).astype(np.int16)
            self.mic_level = float(np.sqrt(np.mean((block.astype(np.float32) / 32768.0) ** 2))) if len(block) else 0.0
            if self.mic_rate != RATE:
                frame = av.AudioFrame.from_ndarray(block.reshape(1, -1), format="s16", layout="mono")
                frame.sample_rate = self.mic_rate
                parts = [f.to_ndarray().reshape(-1) for f in self._in_resampler.resample(frame)]
                block = np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)
            self._pcm = np.concatenate([self._pcm, block.astype(np.int16)])
        out, self._pcm = self._pcm[:FRAME], self._pcm[FRAME:]
        if len(self._pcm) > RATE // 5:  # never let the microphone lag behind
            self.lost_s += (len(self._pcm) - FRAME) / float(RATE)
            self._pcm = self._pcm[-FRAME:]
        self.frames_in += 1
        self.peak_in = max(self.peak_in, self.mic_level)
        if self._cut is not None:
            self._say_quiet()
        if self.barge_in_on and self._detector is not None:
            return self._barge_frame(out)
        if not self.mic_open:
            self.frames_gated += 1
            return np.zeros(FRAME, dtype=np.int16)
        return out

    # ------------------------------------------------------------ barge-in
    def _echo_ref(self, now: float) -> float:
        """The loudest the speaker played in the last ECHO_REF_S: what could still echo at the microphone now."""
        played = list(self._played)  # appended by PortAudio's thread; copying a deque holds the GIL
        return max((lvl for at, lvl in played if now - ECHO_REF_S <= at <= now + FRAME_S), default=0.0)

    def _barge_frame(self, out: np.ndarray) -> np.ndarray:
        """The half-duplex gate with barge-in: what to send for this 20 ms of microphone (event loop)."""
        now = self._now()
        det = self._detector
        assert det is not None
        self._ring.append(out)
        if self._bstate == _WATCH:
            if now - self._last_loud < self.echo_tail_s:  # the voice is audible: watch for someone cutting in
                guard = now - self._voice_onset < ONSET_GUARD_S
                det.floor_band = self._floor_band_now()
                fired = det.step(out, self._echo_ref(now), now, voice_on=True, guard=guard)
                if fired and det.fired is not None:
                    like_played = self._own_sound(det.fired, now)  # always measured, for the log
                    if self._own_voice(det.fired, now):
                        det.not_theirs(det.fired)  # its own voice coming back: nobody is talking
                        fired = False
                    elif like_played:
                        det.not_theirs(det.fired)  # the sound of what the speaker has just played
                        fired = False
                    elif self._raised_at_own_pitch(det.fired, now):
                        det.not_raised(det.fired)
                        fired = False
                if fired and self.stop_words_only and self._stop_words is not None:
                    fired = False  # it talks on; the sound stays a candidate for a stop word said in it (det.fired)
                    self.sounds_talked_through += 1
                    if self.sounds_talked_through <= 5:
                        log.info("live voice: a sound over the voice (%d); only a stop word interrupts it "
                                 "(assistant.interrupt), so it talks on", self.sounds_talked_through)
                self._watched(out, det, guard)
                if fired or self._stop_word(out, now):
                    self._interrupt(now)
                    return self._send(None)
                self._maybe_identify(now)
                self.frames_gated += 1
                self._sendq.clear()
                return np.zeros(FRAME, dtype=np.int16)
            det.step(out, 0.0, now, voice_on=False)  # the room's own noise
            if self._stop_words is not None:
                self._stop_words.quiet()
            if self._watch.frames and now - self._last_loud >= WATCH_LOG_QUIET_S:
                self._say_watch()
            return self._send(out)
        if self._soft and now - self._last_loud < self.echo_tail_s:
            # the voice is still playing (listen_through): its echo is in the microphone, so "still talking" is
            # louder than that, and the room's own noise isn't learned from it
            det.step(out, self._echo_ref(now), now, voice_on=True)
        else:
            det.step(out, 0.0, now, voice_on=False)  # they cut in: are they still talking?
        if det.level >= det.threshold:
            self._user_loud_at = now
        if self._bstate == _HELD:
            # The stop words still listen: "stop talking" outlasts the 0.3 s of it that held the voice. They used to
            # stop listening right there, and with no words from speech-to-text within ECHO_HOLD_S so short a phrase
            # was taken for the voice's own echo: it talked on.
            if self._stop_word(out, now):
                self._stop_held(now)
            else:
                self._fam_step(out, now)
                self._check_held(now)
            if self._bstate == _WATCH:  # a false alarm (or told to stop: dropped): the gate is shut again
                self.frames_gated += 1
                return np.zeros(FRAME, dtype=np.int16)
        return self._send(out)

    def _watched(self, out: np.ndarray, det: BargeInDetector, guard: bool) -> None:
        """Count this frame heard while the voice talked (for the "barge-in watch" log line)."""
        w = self._watch
        w.frames += 1
        w.clipped += len(out) > 0 and int(np.abs(out.astype(np.int32)).max()) >= 32700
        if guard or det.voice_s < WARMUP_S:  # its first words after a silence, or its echo not measured yet:
            w.guard += 1  # nothing interrupts then, whatever the levels
            return
        w.level += det.level
        w.peak = max(w.peak, det.level)
        w.threshold += det.threshold
        w.threshold_max = max(w.threshold_max, det.threshold)
        w.over += det.level >= det.threshold

    def _say_watch(self) -> None:
        """One line, numbers only, for what the voice just said: how loud the microphone was beside what a sound had
        to reach to cut in, and what came of the sounds there were. With "barge-in not taken" it says why a "stop"
        over the voice did nothing: too quiet next to its own echo (peak under threshold), judged a child, too
        short, or not heard as a stop word at all."""
        w, det = self._watch, self._detector
        if det is None or w.frames == 0:
            return
        self._watch = _Watch()
        new = det.not_taken - self._not_taken_seen
        self._not_taken_seen = collections.Counter(det.not_taken)
        if w.frames < 25 and not (new or w.taken or w.stop_heard):
            return  # under half a second of voice and nothing over it
        n = float(max(1, w.frames - w.guard))  # (the levels are of the frames that could have cut in)
        log.info("live voice: barge-in watch: voice_s=%.1f guard_s=%.1f measured_s=%.1f coupling=%.3f floor=%.3f "
                 "threshold_avg=%.3f threshold_max=%.3f mic_avg=%.3f mic_peak=%.3f clipped_pct=%.1f over_ms=%d "
                 "taken=%d false_alarms=%d stop_heard=%d stop_taken=%d not_taken=%s limited_pct=%d limit_lowest=%.2f "
                 "setup=%s", w.frames * FRAME_S,
                 w.guard * FRAME_S, det.voice_s, det.coupling, det.floor or 0.0, w.threshold / n, w.threshold_max,
                 w.level / n, w.peak, 100.0 * w.clipped / w.frames, int(w.over * FRAME_S * 1000), w.taken,
                 w.false_alarms, w.stop_heard, w.stop_taken,
                 ",".join(f"{k}:{v}" for k, v in sorted(new.items())) or "-", *self._limit_stats(),
                 self.setup_note or "-")

    def _limit_stats(self) -> tuple[int, float]:
        """(the share of the voice's blocks the limiter turned down, the lowest gain it used) since the last line."""
        lim = self._limiter
        if lim is None or not lim.blocks:
            return 0, 1.0
        out = (round(100.0 * lim.limited / lim.blocks), lim.lowest)
        lim.limited, lim.blocks, lim.lowest = 0, 0, 1.0
        return out

    def _mark_cut(self, why: str, first_sound: float | None = None) -> None:
        """The voice is being cut now: remember when, so ``_say_quiet`` can say how soon the speaker was quiet."""
        now = self._now()
        if self._cut is None and (why == "cut-in" or now - self._last_loud <= 0.1):  # (only while it really plays)
            self._cut = (now, why, first_sound)

    def _say_quiet(self, *, closing: bool = False) -> None:
        """Once the speaker's callback has given a quiet block after a cut: one line with how long the voice went on
        after it. What was already handed to the sound card still plays (``out_delay_ms``, PortAudio's figure for
        its own buffer; PipeWire's echo canceller and the USB speaker add theirs, which it can't see)."""
        cut = self._cut
        if cut is None:
            return
        at, why, first = cut
        last, spoke = self._last_loud, self.speaker_at
        quiet = spoke is not None and spoke > last and spoke >= at and self.level < self.voice_level
        if not quiet and not closing and self._now() - at < 3.0:
            return  # still fading out (or the voice went straight on: given up after 3 s)
        self._cut = None
        if not quiet:
            return
        delay = self._out_delay_s
        heard_quiet = last + FRAME_S + delay
        log.info("live voice: barge-in speaker quiet: cut=%s after_ms=%d after_first_sound_ms=%s out_delay_ms=%d "
                 "fade_ms=%d", why, max(0, int((heard_quiet - at) * 1000)),
                 max(0, int((heard_quiet - first) * 1000)) if first is not None else "-", int(delay * 1000),
                 int(FADE_S * 1000) if why == "cut-in" else 0)

    def _stop_word(self, out: np.ndarray, now: float) -> bool:
        """A stop word ("stop", "wait" ...) said over the voice, however briefly: interrupt, if the detector heard
        a sound louder than the voice's echo when it was said (not the voice's own "wait")."""
        words, det = self._stop_words, self._detector
        if words is None or det is None:
            return False
        words.push(out, now)
        hit = words.take()
        if hit is None:
            return False
        said, at, *more = hit
        conf = float(more[0]) if more else 0.0
        self._watch.stop_heard += 1
        # The run that held the voice counts too (det.fired; it is in neither det.run nor det.recent): the recogniser
        # lags (on the robot, over a second), so "stop" was often recognised after the detector had held the voice
        # for it, or after that hold was given up as an echo, and was turned down for "nothing louder then".
        held = self._barge_run if self._bstate == _HELD else None
        if held is not None and at >= held.onset:
            run: _Run | None = held  # the voice is quiet and waits: whatever they say now is theirs
        else:
            runs = [r for r in (det.run, det.fired, *reversed(det.recent)) if r is not None]
            run = next((r for r in runs if r.loud >= STOP_LOUD_FRAMES and r.last_loud >= at - STOP_RUN_S
                        and r.onset <= at), None)
        late = int((now - at) * 1000)
        if run is None and det.voice_s >= WARMUP_S and det.coupling >= STOP_DEAF_COUPLING \
                and conf >= STOP_DEAF_CONF and not self._said_it_itself(said):
            log.info("live voice: barge-in stop word taken: why=echo_not_cancelled said=%s late_ms=%d sure=%.2f "
                     "coupling=%.3f threshold=%.3f", said.replace(" ", "_"), late, conf, det.coupling, det.threshold)
            det.fired = None
            self._stop_said = (said, late, conf, 0.0)
            self._watch.stop_taken += 1
            return True
        if run is None or det.voice_s < WARMUP_S:
            log.info("live voice: heard '%s' while the voice talked (%d ms ago), but nothing louder than its own "
                     "echo then: it carried on", said, late)
            log.info("live voice: barge-in stop word not taken: why=%s late_ms=%d sure=%.2f measured_ms=%d "
                     "threshold=%.3f coupling=%.3f sounds_lately=%d", "no_sound" if run is None else "not_measured",
                     late, conf, int(det.voice_s * 1000), det.threshold, det.coupling,
                     sum(1 for r in (det.run, *det.recent) if r is not None and r.last_loud >= at - STOP_RUN_S))
            return False
        if run.vetoed and not run.other_voice:
            log.info("live voice: heard '%s', but it sounded like the child (voice recognition): it carried on", said)
            return False
        if self._said_it_itself(said):
            log.info("live voice: heard '%s', but the voice itself just said it: it carried on", said)
            return False
        pitch = BargeInDetector.pitch_of(run)
        own = self._own_pitch(run.onset - ECHO_REF_S, run.last_loud)
        if own and pitch and abs(pitch - own) <= OWN_PITCH_NEAR * own and conf < STOP_SURE_CONF:
            log.info("live voice: heard '%s' at the voice's own pitch (%d Hz; it played %d Hz, %.2f sure): its echo, "
                     "it carried on", said, round(pitch), round(own), conf)
            return False
        if said not in UNVOICED_STOPS and run.child > run.adult and (said in VOICE_FILLERS or pitch > STOP_MAX_PITCH_HZ) \
                and (said in VOICE_FILLERS or conf < STOP_SURE_CONF):
            # a child, or the voice's own echo leaking through (on the robot its false alarms were 240-259 Hz, the
            # parent 107-154 Hz, 2026-10-29): the voice saying "hang on" must not stop itself
            log.info("live voice: heard '%s', but it sounded like a child or its own voice (%d Hz, %.2f sure): it "
                     "carried on", said, round(pitch), conf)
            return False
        det.fired, det.run = run, None
        self._stop_said = (said, late, conf, own)
        self._watch.stop_taken += 1
        return True

    # ------------------------------------------------------------ only the family's voices interrupt (FAMILY_*)
    @property
    def family_listening(self) -> bool:
        """The voice is held for someone and whether it is a family voice isn't decided yet."""
        return self._bstate == _HELD and self._fam_state == "listening"

    async def family_verdict(self, timeout: float = FAMILY_MAX_WAIT_S) -> bool | None:
        """Their turn has ended: decide now from what was heard, and wait for it. True: family; False: not (the
        voice plays on); None: it couldn't be told, or nothing was being decided."""
        done = self._fam_done
        if not self.family_listening or done is None:
            return self._fam_verdict
        self._fam_force = True
        try:
            await asyncio.wait_for(done.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        return self._fam_verdict

    def _fam_begin(self, frames: list[np.ndarray] | None) -> None:
        self._fam_end(None)
        if frames is None or not self.family_only or self._family_voice is None:
            return
        self._fam_state, self._fam_frames, self._fam_tries = "listening", list(frames), 0
        self._fam_done = asyncio.Event()

    def _fam_end(self, verdict: bool | None, state: str | None = None) -> None:
        self._fam_state, self._fam_verdict = state, verdict
        self._fam_frames, self._fam_pending, self._fam_force = [], False, False
        if self._fam_done is not None:
            self._fam_done.set()

    def _fam_step(self, out: np.ndarray, now: float) -> None:
        """Keep what they say while the voice is held, and ask voice recognition when there is enough of it."""
        if self._fam_state != "listening":
            return
        self._fam_frames.append(out)
        if len(self._fam_frames) > FAMILY_KEEP_S / FRAME_S:
            del self._fam_frames[0]
        if self._fam_busy or self._fam_tries >= 2:
            return
        heard = len(self._fam_frames) * FRAME_S
        due = FAMILY_FIRST_S if self._fam_tries == 0 else FAMILY_SECOND_S
        if self._fam_pending and self._fam_tries == 0:
            due = FAMILY_MIN_S
        if heard < due and not (self._fam_force and heard >= 0.3):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._fam_tries += 1
        self._fam_busy = True
        last = self._fam_force or self._fam_tries >= 2
        pcm = np.concatenate(self._fam_frames).astype(np.float32) / 32768.0
        task = loop.create_task(self._fam_check(self._barge_run, dsp.resample(pcm, RATE, 16000), last, heard))
        self._id_tasks.add(task)
        task.add_done_callback(self._id_tasks.discard)

    async def _fam_check(self, run: _Run | None, samples: np.ndarray, last: bool, heard_s: float) -> None:
        try:
            family = await asyncio.wait_for(self._family_voice(samples, 16000),  # type: ignore[misc]
                                            FAMILY_CHECK_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - voice recognition is optional: as without it
            log.debug("the family-voice check for barge-in failed", exc_info=True)
            family, last = None, True
        finally:
            self._fam_busy = False
            del samples
        if self._fam_state != "listening" or self._bstate != _HELD or self._barge_run is not run:
            return  # decided meanwhile (a stop word, a false alarm)
        last = last or self._fam_force
        if family is None and not last:
            return  # too little speech so far: once more with more of it
        if family is False and not last:
            return  # (the first second has the voice's own echo in it: once more before turning them down)
        pending = self._fam_pending
        if family is False:
            self.family_refused += 1
            if run is not None:
                run.vetoed = run.other_voice = True
            log.info("live voice: barge-in family voice: verdict=no heard_ms=%d words=%d: the voice plays on",
                     int(heard_s * 1000), int(pending))
            self._fam_verdict = False
            self._carry_on("not one of the family's voices")
            return
        log.info("live voice: barge-in family voice: verdict=%s heard_ms=%d words=%d",
                 "yes" if family else "cannot_tell", int(heard_s * 1000), int(pending))
        if family and run is not None:
            run.grown_up = True
        self._fam_end(bool(family) if family is not None else None, "family" if family else "unknown")
        if pending:
            self._confirm()

    def _stop_held(self, now: float) -> None:
        """A stop word while the voice is held for them: the call goes quiet now (no waiting for their words)."""
        stop, self._stop_said = self._stop_said, None
        if stop is None:
            return
        log.info("live voice: they said '%s' %d ms after cutting in (recognised in %d ms, %.2f sure): quiet now",
                 stop[0], int((now - self._barge_at) * 1000), stop[1], stop[2])
        self._notify("stop_word", {"said": stop[0]})

    def _own_pitch(self, start: float, end: float) -> float:
        """The voice's median pitch in what the speaker played between ``start`` and ``end`` (0: nothing voiced)."""
        chunks = [(c, rate) for at, c, rate in list(self._played_low) if start <= at <= end]
        if not chunks:
            return 0.0
        rate = chunks[-1][1]
        x = np.concatenate([c for c, r in chunks if r == rate])
        win = max(16, int(0.04 * rate))
        f0s = []
        for i in range(0, len(x) - win + 1, win // 2):
            f0, voicing = estimate_pitch(x[i:i + win], int(rate))
            if voicing >= VOICED_R and f0 > 0:
                f0s.append(f0)
        return float(np.median(f0s)) if f0s else 0.0

    def _own_sound(self, run: _Run, now: float) -> bool:
        """Does this run sound like what the speaker has just played (``sound_match``)? The match is left in
        ``run.match`` for the log; it decides only with ``BargeInSettings.own_match`` over 0."""
        got = self._measure_match(run, now)
        if got is None:
            return False
        match, lag = got
        need_match = self.barge.own_match
        if need_match <= 0 or match < need_match:
            return False
        run.own_voice = True
        log.info("live voice: barge-in not taken: why=own_sound by=%s speech_ms=%d loud=%d pitch_hz=%d peak=%.3f "
                 "match=%.2f match_lag_ms=%d needed=%.2f", "raised_voice" if run.raised else "speech",
                 int((now - run.onset) * 1000), run.loud, round(BargeInDetector.pitch_of(run)), run.peak, match,
                 int(lag * 1000), need_match)
        return True

    def _measure_match(self, run: _Run, now: float) -> tuple[float, float] | None:
        """``sound_match`` of the microphone's last moments with what the speaker played, kept in ``run.match``."""
        try:
            frames = list(self._ring)
            chunks = list(self._played_low)  # appended by PortAudio's thread; copying a deque holds the GIL
            if not frames or not chunks:
                return None
            want = min(MATCH_MAX_S, max(MATCH_MIN_S, now - run.onset + 0.1))
            n = max(1, min(len(frames), math.ceil(want / FRAME_S)))
            mic = np.concatenate(frames[-n:]).astype(np.float32)
            if frames[-1].dtype == np.int16:
                mic = mic / 32768.0
            dec = RATE // PITCH_RATE
            mic = mic[:len(mic) // dec * dec].reshape(-1, dec).mean(axis=1)
            rate = chunks[-1][2]
            need, have, parts = int(MATCH_BACK_S * rate), 0, []
            for _, c, r in reversed(chunks):
                if r != rate or have >= need:
                    break
                parts.append(c)
                have += len(c)
            if abs(rate - PITCH_RATE) > 1 or not parts:
                return None
            match, lag = sound_match(mic, np.concatenate(parts[::-1]), float(rate))
        except Exception:  # noqa: BLE001 - a measure for the log must never break the microphone
            log.debug("sound match failed", exc_info=True)
            return None
        run.match = (round(match, 2), int(lag * 1000))
        return match, lag

    def _raised_at_own_pitch(self, run: _Run, now: float) -> bool:
        """A run taken as a raised voice that sounds at the pitch LittleBot's own voice has just had
        (RAISED_OWN_PITCH): its own voice, loud past the echo canceller for a moment. Nobody is talking."""
        if not run.raised:
            return False
        mine = self._own_pitch(run.onset - RAISED_OWN_BACK_S, now)
        theirs = BargeInDetector.pitch_of(run)
        if mine <= 0 or theirs <= 0 or abs(theirs - mine) > RAISED_OWN_PITCH * mine:
            return False
        log.info("live voice: barge-in not taken: why=own_pitch by=raised_voice speech_ms=%d loud=%d pitch_hz=%d "
                 "own_pitch_hz=%d peak=%.3f threshold=%.3f echo_ref=%.3f", int((now - run.onset) * 1000), run.loud,
                 round(theirs), round(mine), run.peak, run.threshold, run.echo_ref)
        return True

    def _own_voice(self, run: _Run, now: float) -> bool:
        """Is this run LittleBot's own voice coming back (OWN_*)? The pitch of its voiced frames beside the pitch of
        what the speaker played, at every delay in OWN_LAG_S: its own voice follows it at one of them. The count is
        left in ``run.own`` for the log, whatever the answer."""
        det = self._detector
        chunks = list(self._played_low)  # appended by PortAudio's thread; copying a deque holds the GIL
        last = OWN_RUN_S / FRAME_S
        mine = [(n, f0) for n, f0 in run.track if det is not None and det.frames - n < last]
        run.own = (0, len(mine), 0)
        if det is None or len(mine) < OWN_MIN_VOICED or not chunks:
            return False
        rate = chunks[-1][2]
        need = int((OWN_LAG_S[1] + OWN_RUN_S + 0.1) * rate)
        parts: list[np.ndarray] = []
        have = 0
        for _, c, r in reversed(chunks):
            if r != rate or have >= need:
                break
            parts.append(c)
            have += len(c)
        x = np.concatenate(parts[::-1])
        win, hop = max(16, int(0.04 * rate)), max(1, int(OWN_HOP_S * rate))
        if len(x) < win:
            return False
        played = np.zeros((len(x) - win) // hop + 1)
        for k in range(len(played)):
            f0, voicing = estimate_pitch(x[k * hop:k * hop + win], int(rate))
            if voicing >= VOICED_R and f0 > 0:
                played[k] = f0
        # window k of the speaker's audio ends ``first + k * step`` (when it is heard); frame n of the microphone's
        # ended ``now - (det.frames - n) * FRAME_S``
        step = hop / rate
        first = chunks[-1][0] + len(chunks[-1][1]) / rate - (len(x) - win) / rate
        at = np.array([now - (det.frames - n) * FRAME_S for n, _ in mine])
        f0s = np.array([f0 for _, f0 in mine])
        best, best_lag = 0, 0.0
        for lag in np.arange(OWN_LAG_S[0], OWN_LAG_S[1], OWN_HOP_S):
            k = np.rint((at - lag - first) / step).astype(int)
            inside = (k >= 0) & (k < len(played))
            theirs = played[np.clip(k, 0, len(played) - 1)]
            like = inside & (theirs > 0) & (np.abs(f0s - theirs) <= OWN_TOL * np.maximum(theirs, 1.0))
            n_like = int(np.count_nonzero(like))
            if n_like > best:
                best, best_lag = n_like, float(lag)
        run.own = (best, len(mine), int(round(best_lag * 1000)))
        need_like = len(mine) if len(mine) < OWN_ALL_UNDER else math.ceil(OWN_SHARE * len(mine))
        return best >= need_like

    def _said_it_itself(self, said: str) -> bool:
        """The stop word is in the voice's own words lately: what was heard is its echo."""
        if self._voice_said is None:
            return False
        try:
            text = str(self._voice_said() or "")
        except Exception:  # noqa: BLE001 - optional: the other checks decide
            return False
        plain = " ".join(re.sub(r"[^a-z' ]+", " ", text.lower()).split())
        return re.search(rf"\b{re.escape(said)}\b", plain) is not None

    def _send(self, frame: np.ndarray | None) -> np.ndarray:
        """The pre-roll first, then the microphone, one frame per frame read (never a burst). While behind,
        pauses longer than KEEP_PAUSE_S are cut short, so it is back in real time at their first pause.
        ``burst_preroll`` (the assistant: speech-to-text takes audio faster than real time): all of it at once."""
        if frame is not None:
            if not self._sendq:
                return frame
            self._sendq.append(frame)
        if not self._sendq:
            return np.zeros(FRAME, dtype=np.int16)
        if self.burst_preroll:
            out = np.concatenate(list(self._sendq))
            self._sendq.clear()
            return out
        f = self._sendq.popleft()
        quiet = float(np.sqrt(np.mean((f.astype(np.float32) / 32768.0) ** 2))) < QUIET_LEVEL
        self._send_pause = self._send_pause + 1 if quiet else 0
        if quiet and self._sendq and self._send_pause > KEEP_PAUSE_S / FRAME_S:
            f = self._sendq.popleft()  # one frame of the pause left out
        return f

    def _maybe_identify(self, now: float) -> None:
        """Ask voice recognition (ctx.voices) once per run, in the background: a grown-up interrupts sooner,
        a child not at all. The detector never waits for it."""
        run = self._detector.run if self._detector is not None else None
        if run is None or run.asked or (self._identify is None and self._same_voice is None) \
                or now - run.onset < ID_AFTER_S:
            return
        run.asked = True
        frames = max(1, round((now - run.onset) / FRAME_S))
        pcm = np.concatenate(list(self._ring)[-frames:]).astype(np.float32) / 32768.0
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # not in the event loop (a test driving the gate by hand)
            return
        task = loop.create_task(self._identify_run(run, dsp.resample(pcm, RATE, 16000)))
        self._id_tasks.add(task)
        task.add_done_callback(self._id_tasks.discard)

    async def _identify_run(self, run: _Run, samples: np.ndarray) -> None:
        if self._same_voice is not None:  # the voice it is answering, by voiceprint: that alone decides
            try:
                same = await asyncio.wait_for(self._same_voice(samples, 16000), ID_TIMEOUT_S)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - optional: the pitch band and voice recognition decide
                log.debug("the floor's voice check for barge-in failed", exc_info=True)
                same = None
            if same is False:
                run.vetoed = run.other_voice = True
                if self._bstate == _HELD and self._barge_run is run:
                    self._carry_on("not the voice it is answering")
                return
            if same is True:
                run.grown_up = True  # (a child it is answering too: they asked)
                return
        if self._identify is None:
            return
        try:
            match = await asyncio.wait_for(self._identify(samples, 16000), ID_TIMEOUT_S)  # type: ignore[misc]
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - voice recognition is optional: the detector decides alone
            log.debug("voice recognition for barge-in failed", exc_info=True)
            return
        finally:
            del samples
        if match is None:
            return
        run.voice = str(getattr(match, "name", "") or "") or None
        if getattr(match, "is_child", False) and self._floor_band_now() is None:  # (answering a child: they may)
            run.vetoed = True
            if self._bstate == _HELD and self._barge_run is run:
                self._carry_on("voice recognition says it was a child")
            return
        partner = self._partner()
        who = getattr(match, "person_id", None)
        if partner is not None and who is not None and who != partner:
            run.vetoed = True  # someone else in the room, not the grown-up it is talking with
            if self._bstate == _HELD and self._barge_run is run:
                self._carry_on(f"voice recognition says it was {run.voice or 'someone else'}, not who it is "
                               "talking with")
            return
        run.grown_up = True

    def _floor_band_now(self) -> tuple[float, float] | None:
        if self._floor_band is None:
            return None
        try:
            band = self._floor_band()
        except Exception:  # noqa: BLE001 - optional: the grown-up pitch rule then
            return None
        return (float(band[0]), float(band[1])) if band else None

    def _partner(self) -> Any:
        if self._talking_with is None:
            return None
        try:
            return self._talking_with()
        except Exception:  # noqa: BLE001 - optional: anyone may cut in then
            return None

    def _interrupt(self, now: float) -> None:
        """A grown-up is talking over the voice: fade it out and hold it, send them from their first word."""
        det = self._detector
        run = det.fired if det is not None else None
        onset = run.onset if run is not None else now - self.barge.speech_s
        self._bstate, self._barge_at, self._barge_run = _HELD, now, run
        self._await_final = True
        self._user_final = False
        self._user_loud_at = now
        # listen_through: it talks on while speech-to-text hears them out (_confirm stops it when words come)
        soft = self._soft = self.listen_through and self._stop_said is None
        if not soft:
            self._queue_cap_s = max(MAX_QUEUED_S, HOLD_MAX_S)
            self._hold = True
            self._mouths.clear()
            self._mouth = (0.0, "closed")
        frames = min(len(self._ring), math.ceil((now - onset + PREROLL_LEAD_S) / FRAME_S))
        self._sendq = collections.deque(list(self._ring)[-frames:])
        self._fam_begin(list(self._ring)[-frames:] if not soft and self._stop_said is None else None)
        self._send_pause = 0
        if soft:
            self.sounds_talked_through += 1
            if run is not None and det is not None:
                log.info("live voice: barge-in listening: by=%s speech_ms=%d loud=%d pitch_hz=%d peak=%.3f "
                         "threshold=%.3f (the voice talks on until their words come)",
                         "raised_voice" if run.raised else "speech", int((now - onset) * 1000), run.loud,
                         round(BargeInDetector.pitch_of(run)), run.peak, run.threshold)
            return
        self.barge_ins += 1
        self._watch.taken += 1
        self._mark_cut("cut-in", onset)
        pitch = BargeInDetector.pitch_of(run) if run is not None else 0.0
        voice = run.voice if run is not None else None
        stop, self._stop_said = self._stop_said, None
        if run is not None and det is not None:  # in numbers (never the sound): what cut in, and what it had to reach
            log.info("live voice: barge-in taken: by=%s speech_ms=%d loud=%d in_band=%d above=%d pitch_hz=%d "
                     "peak=%.3f threshold=%.3f echo_ref=%.3f coupling=%.3f floor=%.3f queued_ms=%d own=%d own_of=%d "
                     "own_lag_ms=%d match=%.2f match_lag_ms=%d",
                     "stop_word" if stop is not None else "raised_voice" if run.raised else "speech",
                     int((now - onset) * 1000), run.loud, run.adult,
                     run.child, round(pitch), run.peak, run.threshold, run.echo_ref, det.coupling, det.floor or 0.0,
                     int(self.queued_s * 1000), *run.own, *run.match)
        if stop is not None:
            log.info("live voice: interrupted: they said '%s' (recognised in %d ms, %.2f sure; %.1f s of speech, pitch "
                     "%d Hz, the voice's own %d Hz%s)", stop[0], stop[1], stop[2], now - onset, round(pitch),
                     round(stop[3]), f", voice {voice}" if voice else "")
        else:
            log.info("live voice: interrupted by a grown-up after %.1f s of speech (pitch %d Hz%s)", now - onset,
                     round(pitch), f", voice {voice}" if voice else "")
        self._notify("interrupted", {"speech_s": round(now - onset, 2), "pitch_hz": round(pitch), "voice": voice})
        if stop is not None:  # no waiting for ChatGPT's caption of so short a word: the call goes quiet now
            self._notify("stop_word", {"said": stop[0]})
        # (A raised voice holds the voice like any cut-in, and it talks on when no words come. It used to drop the
        # answer for good, as for "wait": a tap's sound effect or its own voice then left a game's answer cut off
        # after a word or two, with nothing said after it; the robot, 2026-12-10.)

    def _check_held(self, now: float) -> None:
        """Held, and no words from ChatGPT: a false alarm once they stop (at the latest FALSE_ALARM_MAX_S), or
        sooner when it went quiet the moment the voice did (ECHO_HOLD_S: its own echo, not a person)."""
        held = now - self._barge_at
        still = now - self._user_loud_at < STILL_TALKING_S
        if self._fam_state == "listening" and (self._fam_pending or self._fam_force) and held < FAMILY_MAX_WAIT_S:
            return  # their words are there: whether it is a family voice is being decided
        if self._soft:  # the voice never stopped: nothing to give back, only to stop listening
            turn = held < HELD_TURN_MAX_S and self._turn_is_open()
            if not turn and held >= SOFT_LISTEN_S and (not still or held >= SOFT_LISTEN_MAX_S):
                self._carry_on(f"no words in {held:.1f} s of listening")
            return
        if held < HELD_TURN_MAX_S and self._turn_is_open():
            # Speech-to-text is in the middle of their turn: its words come when the turn ends, a moment after they
            # stop. The hold used to give up 0.3 s after they stopped, just before the words: "it quiets but doesn't
            # stop", and the answer talked on over their question (the robot, 2026-12-10).
            return
        if ECHO_HOLD_S <= held < self.barge.false_alarm_s and self._user_loud_at <= self._barge_at + ECHO_GONE_S:
            self._carry_on(f"quiet as soon as the voice stopped: its own echo, {held:.1f} s")
            return
        if held >= self.barge.false_alarm_s and (not still or held >= max(FALSE_ALARM_MAX_S, self.barge.false_alarm_s)):
            self._carry_on(f"no words within {held:.1f} s")

    def _turn_is_open(self) -> bool:
        if self._turn_open is None:
            return False
        try:
            return bool(self._turn_open())
        except Exception:  # noqa: BLE001 - optional: the hold's own timing decides
            return False

    def _carry_on(self, reason: str) -> None:
        """A false alarm: let the held voice play on and shut the gate again."""
        if self._bstate != _HELD:
            return
        self._fam_end(self._fam_verdict)
        soft, self._soft = self._soft, False
        self._bstate, self._barge_run, self._await_final = _WATCH, None, False
        self._hold = False
        if self._out_queued > 0:
            self._last_loud = self._now()  # the voice comes back now: no gap in the gate
        self._sendq.clear()
        if self._detector is not None:
            self._detector.reset_run()
        self._cut = None
        if soft:
            log.info("live voice: not words for it (%s): it talked on without a pause", reason)
            self._notify("carried_on", {"reason": reason})
            return
        self.false_alarms += 1
        self._watch.false_alarms += 1
        log.info("live voice: false alarm (%s), the voice carried on", reason)
        self._notify("carried_on", {"reason": reason})

    def barge_in_heard(self, text: str, final: bool, *, aside: bool = False) -> str | None:
        """ChatGPT's caption of what they say (littlebot/chatgpt/live.py passes every one). Their words while the
        voice is held: it was them, the held voice is dropped. Returns "go ahead" when their first final words
        after cutting in say only that ("oops, go ahead"): the voice should carry on where it stopped.

        ``aside``: the words are only "yeah", "okay", "mm" (the assistant decides): the voice stays held, and once
        they are the whole turn (``final``) it plays on where it stopped ("aside"). A "Yeah." said over it dropped
        the answer about Alexander the Great (the robot, 2026-11-03)."""
        if not self.barge_in_on or not text.strip():
            return None
        if self._bstate == _HELD:
            if aside:
                if final:
                    self._carry_on(f"only {text.strip()!r} said over it")
                    return "aside"
                return None
            self._confirm()
        if final and self._await_final:
            self._await_final = False
            self._user_final = True
            if is_go_ahead(text):
                return "go ahead"
        return None

    def _confirm(self) -> None:
        if self._fam_state == "listening":
            self._fam_pending = True  # (_fam_check confirms, or lets the voice play on)
            return
        self._fam_end(self._fam_verdict)
        now = self._now()
        if self._soft:  # it was still talking: this is the moment it stops for them
            self._soft = False
            self.barge_ins += 1
            self._watch.taken += 1
            self._mark_cut("cut-in", self._barge_run.onset if self._barge_run is not None else None)
            self._mouths.clear()
            self._mouth = (0.0, "closed")
            self._notify("interrupted", {"speech_s": round(now - self._barge_at, 2), "pitch_hz": 0, "voice": None})
        self._bstate, self._drop_at = _DROPPING, now
        with self._lock:
            self._out.clear()
            self._out_queued = 0
        self._hold = False
        self._queue_cap_s = MAX_QUEUED_S
        self._quiet_since = None
        log.info("live voice: ChatGPT heard them %d ms after they cut in; the rest of that turn is dropped",
                  int((now - self._barge_at) * 1000))
        self._notify("heard", {})

    def drop_voice(self) -> None:
        """They asked the voice to be quiet: what it was about to say is dropped at once (a short fade of the
        block playing is all that is left) and the microphone is theirs again."""
        self._mark_cut("dropped")
        with self._lock:
            self._out.clear()
            self._out_queued = 0
        self._hold = False
        self._queue_cap_s = MAX_QUEUED_S
        self._soft = False
        if self._bstate != _WATCH:
            self._bstate, self._barge_run, self._await_final = _WATCH, None, False
            self._sendq.clear()
            if self._detector is not None:
                self._detector.reset_run()

    def _dropping(self, pcm: np.ndarray) -> bool:
        """While the turn they cut into may still arrive: True = drop this. The next turn is sound after a pause
        of DROP_GAP_S, once they have stopped talking (or their words are final); at the latest DROP_MAX_S."""
        now = self._now()
        last = self._frame_at
        if self._quiet_since is None and last is not None and now - last >= DROP_GAP_S:
            self._quiet_since = last  # nothing arrived for a while: that was a pause too
        loud = len(pcm) > 0 and float(np.sqrt(np.mean(pcm * pcm))) >= self.voice_level
        if not loud:
            self._quiet_since = self._quiet_since if self._quiet_since is not None else now
            return True
        paused = self._quiet_since is not None and now - self._quiet_since >= DROP_GAP_S
        done = self._user_final or now - self._user_loud_at >= USER_DONE_S
        if (paused and done) or now - self._drop_at >= DROP_MAX_S:
            self._bstate = _WATCH
            log.debug("live voice: the voice's next turn starts %.1f s after they cut in", now - self._barge_at)
            return False
        self._quiet_since = None
        return True

    def _notify(self, what: str, info: dict[str, Any]) -> None:
        cb = self._on_barge
        if cb is None:
            return
        try:
            cb(what, info)
        except Exception:  # noqa: BLE001 - the call's bookkeeping must never break the microphone
            log.debug("barge-in callback failed", exc_info=True)

    # ------------------------------------------------------------ speaker
    def play_thinking(self) -> bool:
        """A soft "thinking" sound (two quiet notes, falling; 0.4 s) while LittleBot works on a hand-off, played
        through the call's own speaker stream. Only into silence: never over the voice or someone talking.
        True: queued."""
        if self._muted or self._hold or self._bstate != _WATCH or self.speaking:
            return False
        pcm = _thinking_sound(self.out_rate)
        with self._lock:
            if self._out_queued:
                return False
            self._out.append(pcm.copy())
            self._out_queued += len(pcm)
        return True

    def play_frame(self, frame: Any) -> None:
        """Queue one decoded frame of the model's voice (an av.AudioFrame from the remote track)."""
        if self._muted:
            return
        self.frames_out += 1
        for f in self._out_resampler.resample(frame):
            pcm = f.to_ndarray().reshape(-1).astype(np.float32) / 32768.0
            if self._bstate == _DROPPING and self._dropping(pcm):
                continue
            pcm = self._limit(pcm)
            with self._lock:
                self._out.append(pcm)
                self._out_queued += len(pcm)
                if not self._hold and self._out_queued <= MAX_QUEUED_S * self.out_rate:
                    self._queue_cap_s = MAX_QUEUED_S  # a held voice that played on has caught up again
                while self._out_queued > self._queue_cap_s * self.out_rate and len(self._out) > 1:
                    self._out_queued -= len(self._out.popleft())
        self._frame_at = self._now()

    def _limit(self, pcm: np.ndarray) -> np.ndarray:
        ratio = float(self.voice_peak_ratio or 0.0)
        if ratio <= 0:
            return pcm
        lim = self._limiter
        if lim is None or lim.ratio != ratio or lim.rate != float(self.out_rate):
            lim = self._limiter = VoiceLimiter(ratio, float(self.out_rate))
        return lim.process(pcm)

    def play_pcm(self, samples: np.ndarray, rate: int = RATE) -> None:
        """Queue float32 mono speech (-1..1) at ``rate``: the assistant's text-to-speech (littlebot/assistant), the
        same queue, gate, barge-in and lip-sync as the model's voice. The caller paces it (``queued_s``): more
        than the queue's cap waiting drops the oldest, as for the network's frames."""
        if self._muted or not len(samples):
            return
        pcm = np.asarray(samples, dtype=np.float32).reshape(-1)
        if rate != self.out_rate:
            if self._pcm_resampler is None or self._pcm_resampler[0] != rate:
                self._pcm_resampler = (rate, dsp.StreamResampler(rate, self.out_rate))
            pcm = self._pcm_resampler[1].process(pcm)
        if self._bstate == _DROPPING and self._dropping(pcm):
            return
        pcm = self._limit(pcm)
        self.frames_out += 1
        with self._lock:
            self._out.append(pcm)
            self._out_queued += len(pcm)
            if not self._hold and self._out_queued <= MAX_QUEUED_S * self.out_rate:
                self._queue_cap_s = MAX_QUEUED_S
            while self._out_queued > self._queue_cap_s * self.out_rate and len(self._out) > 1:
                self._out_queued -= len(self._out.popleft())
        self._frame_at = self._now()

    def play_cue(self, samples: np.ndarray, rate: int = RATE) -> None:
        """A short sound they may talk over (the wake word's earcon, played by the assistant: wakeword EARLY_START):
        mixed over whatever plays, and not the voice: it never shuts the microphone's gate, counts as something
        to cut in on or moves the mouth. Echo cancelling takes it out (it goes to the same speaker)."""
        if self._muted or not len(samples):
            return
        pcm = np.asarray(samples, dtype=np.float32).reshape(-1)
        if rate != self.out_rate:
            pcm = dsp.resample(pcm, rate, self.out_rate)
        with self._lock:
            self._cue.append(pcm.astype(np.float32))

    def _take_cue(self, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.float32)
        filled = 0
        with self._lock:
            while filled < n and self._cue:
                head = self._cue[0]
                k = min(n - filled, len(head))
                out[filled:filled + k] = head[:k]
                filled += k
                if k == len(head):
                    self._cue.popleft()
                else:
                    self._cue[0] = head[k:]
        return out

    @property
    def queued_s(self) -> float:
        """Seconds of voice waiting for the speaker."""
        return self._out_queued / float(self.out_rate or RATE)

    def unmute(self) -> None:
        """The speaker plays again after ``mute`` (the assistant mutes to cut an answer, then talks again)."""
        self._muted = False

    def _take(self, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.float32)
        filled = 0
        with self._lock:
            while filled < n and self._out:
                head = self._out[0]
                k = min(n - filled, len(head))
                out[filled:filled + k] = head[:k]
                filled += k
                if k == len(head):
                    self._out.popleft()
                else:
                    self._out[0] = head[k:]
                self._out_queued -= k
        return out

    def _output_delay(self, time_info: Any) -> float:
        """Seconds until the block being filled is heard: PortAudio's DAC time, else the stream latency."""
        try:
            delay = float(time_info.outputBufferDacTime) - float(time_info.currentTime)
            if 0.0 < delay <= MAX_OUTPUT_DELAY_S:
                return delay
        except Exception:  # noqa: BLE001 - no timing info (some hosts / fakes): use the latency
            pass
        try:
            latency = float(getattr(self._out_stream, "latency", 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0
        return latency if 0.0 <= latency <= MAX_OUTPUT_DELAY_S else 0.0

    def _faded(self, frames: int) -> np.ndarray:
        """The next block while the voice fades out to be held (it then waits in the queue) or back in."""
        if self._hold and self._hold_gain <= 0.0:
            return np.zeros(frames, dtype=np.float32)
        y = self._take(frames)
        step = 1.0 / max(1.0, FADE_S * self.out_rate)
        ramp = self._hold_gain + (-step if self._hold else step) * np.arange(1, frames + 1, dtype=np.float32)
        ramp = np.clip(ramp, 0.0, 1.0)
        self._hold_gain = float(ramp[-1]) if frames else self._hold_gain
        return y * ramp

    def _play_cb(self, outdata: Any, frames: int, time_info: Any, status: Any) -> None:  # PortAudio thread
        if self._muted:
            y = np.zeros(frames, dtype=np.float32)
        elif self._hold or self._hold_gain < 1.0:
            y = self._faded(frames)
        else:
            y = self._take(frames)
        rms = float(np.sqrt(np.mean(y * y))) if frames else 0.0
        self.level = rms
        now = self.speaker_at = self._now()
        delay = self._out_delay_s = self._output_delay(time_info)
        if rms >= self.voice_level:
            if now - self._last_loud > ONSET_QUIET_S:
                self._voice_onset = now
            self._last_loud = now
        try:  # lip-sync for the face: must never break the voice (an exception here stops the stream)
            est = self._visemes
            if est is None or est.sample_rate != self.out_rate:
                est = self._visemes = dsp.VisemeEstimator(self.out_rate)
            level, shape = est.process(y) if frames else (0.0, "closed")
            self._mouths.append((now + delay, level, shape))
        except Exception:  # noqa: BLE001
            log.debug("lip-sync estimate failed", exc_info=True)
        if now - self._vol_at > 0.25:  # re-read the volume a few times a second, not every block
            self._vol_at, self._vol = now, max(0.0, min(1.0, float(self._volume())))
        if self.barge_in_on:  # what the speaker plays, for the barge-in detector's echo measure
            heard_at = now + delay
            self._played.append((heard_at, rms * self._vol))
            dec = max(1, int(self.out_rate) // PITCH_RATE)
            n = len(y) // dec * dec
            if n:
                low = np.asarray(y[:n], dtype=np.float32).reshape(-1, dec).mean(axis=1)
                self._played_low.append((heard_at, low, self.out_rate / dec))
        if self._cue and not self._muted:
            y = y + self._take_cue(frames)  # after the voice's own measures: a cue is never the voice
        y = y * self._vol
        outdata[:] = np.repeat(y[:, None], self._out_channels, axis=1) if self._out_channels > 1 else y[:, None]


THINKING_GAIN = 0.3  # of full scale: a hint, quieter than the voice


class VoiceLimiter:
    """Keeps the voice's loud syllables down (``assistant.voice_peak_ratio``): no LIMIT_BLOCK_S of it is louder
    than ``ratio`` times its own usual loudness. On the robot its loudest syllables came back past the echo
    canceller at 0.5 to 0.9 with the microphone clipping (2026-12-11); evened out, there is less to leak. The gain
    comes down within a block and back up over LIMIT_RELEASE_S; the usual loudness is learned from the voice
    itself, so the speaker volume and the choice of voice don't matter."""

    def __init__(self, ratio: float, rate: float) -> None:
        self.ratio, self.rate = float(ratio), float(rate)
        self.block = max(8, int(LIMIT_BLOCK_S * rate))
        self.usual = 0.0  # the voice's usual loudness (RMS of its voiced blocks)
        self.gain = 1.0
        self.limited = 0  # blocks turned down, and all blocks with sound, for the log
        self.blocks = 0
        self.lowest = 1.0
        self.heard = 0  # blocks with sound since it began (the usual loudness is learned fast from the first)

    def process(self, pcm: np.ndarray) -> np.ndarray:
        if self.ratio <= 0 or not len(pcm):
            return pcm
        out = np.array(pcm, dtype=np.float32, copy=True)
        up = self.block / max(1.0, LIMIT_RELEASE_S * self.rate)  # how much of the way back up, per block
        for i in range(0, len(out), self.block):
            seg = out[i:i + self.block]
            rms = float(np.sqrt(np.mean(seg * seg)))
            if rms >= LIMIT_VOICED:
                self.blocks += 1
                self.heard += 1
                learn = LIMIT_LEARN_FAST if self.heard < 20 else LIMIT_LEARN
                # (a loud syllable counts as no louder than the ceiling: it must not teach it that loud is usual)
                heard = rms if self.heard < 20 else min(rms, max(1.0, self.ratio) * self.usual)
                self.usual = rms if self.usual <= 0 else self.usual + learn * (heard - self.usual)
            want = 1.0
            ceiling = self.ratio * self.usual
            if self.usual > 0 and rms > ceiling:
                want = ceiling / rms
            before = self.gain
            self.gain = want if want < self.gain else min(want, self.gain + up * (1.0 - self.gain) + 1e-3)
            if self.gain < 0.999:
                seg *= np.linspace(before, self.gain, len(seg), dtype=np.float32)
                if rms >= LIMIT_VOICED:
                    self.limited += 1
                    self.lowest = min(self.lowest, self.gain)
        return out


@functools.lru_cache(maxsize=2)
def _thinking_sound(rate: int) -> np.ndarray:
    """Two soft sine notes, D5 then A4 (falling, unlike the rising "listen" earcon), with gentle edges."""
    def note(freq: float, dur: float) -> np.ndarray:
        t = np.arange(int(dur * rate)) / rate
        edge = np.minimum(1.0, np.minimum(t / 0.02, (dur - t) / 0.06))
        return np.sin(2 * math.pi * freq * t) * np.exp(-t / 0.25) * edge
    gap = np.zeros(int(0.05 * rate))
    return (np.concatenate([note(587.33, 0.15), gap, note(440.0, 0.2)]) * THINKING_GAIN).astype(np.float32)


class CarryFeed:
    """The microphone of a call the wake word started: what was said with the wake word first, then ``audio``.

    ``start()`` (once the devices are open) reads ``audio.read_frame()`` all the time from then on, so what is
    said while the call connects waits here too (LiveAudio itself keeps only the last second) and the
    half-duplex gate is applied as it is heard, not when it is sent. ``read_frame()`` (the call's MicTrack)
    gives one 20 ms frame per 20 ms, never faster than real time: a burst could be dropped or mistimed by the
    far end. While frames are waiting, each pause is cut to KEEP_PAUSE_S, so the call is back in real time
    at their first pause. Timestamps stay continuous: MicTrack numbers the frames it is given.

    ``carry``: a littlebot.audio.carry.SpeechCarry (taken once; its audio is never kept anywhere else).
    """

    def __init__(self, audio: Any, carry: Any) -> None:
        self.audio = audio
        self._carry = carry
        self.quiet_level = float(getattr(carry, "quiet_level", 0.0105))
        self._waiting: collections.deque[np.ndarray] = collections.deque()
        self._arrived = asyncio.Event()
        self._puller: Any = None
        self._due: float | None = None
        self._pause = 0  # quiet frames in a row
        self._keep_pause = int(round(KEEP_PAUSE_S * RATE / FRAME))
        self._carried = 0  # frames of the carried speech still waiting
        self._on_at: float | None = None  # the first frame asked for: the call's sound flows
        self._first_heard: float | None = None  # the first frame from the call's own microphone
        self.sent = self.skipped = self.lost = 0
        self.caught_up = False
        samples = carry.take() if carry is not None else np.zeros(0, dtype=np.float32)
        rate = int(getattr(carry, "sample_rate", RATE) or RATE)
        if len(samples):
            pcm = dsp.to_int16(dsp.resample(dsp.fade(samples, rate, 0.01, 0.01), rate, RATE))  # no click at the cut
            pcm = np.concatenate([pcm, np.zeros(-len(pcm) % FRAME, dtype=np.int16)])
            self._waiting.extend(row.copy() for row in pcm.reshape(-1, FRAME))
            del samples, pcm
        self._carried = len(self._waiting)
        self.carried_s = self._carried * FRAME / RATE
        self.carried_speech_s = sum(1 for f in self._waiting if self._loud(f)) * FRAME / RATE

    def start(self, spawn: Callable[[Any], Any] = asyncio.ensure_future) -> None:
        """Start reading the microphone (``spawn`` makes the task; the call's own, so it ends with the call)."""
        if self._puller is None:
            self._puller = spawn(self._pull())

    def close(self) -> None:
        if self._puller is not None and not self._puller.done():
            self._puller.cancel()
        self._waiting.clear()
        self._arrived.set()
        self._carry = None

    @property
    def waiting_s(self) -> float:
        return len(self._waiting) * FRAME / RATE

    async def _pull(self) -> None:
        try:
            while True:
                frame = await self.audio.read_frame()
                if self._first_heard is None:
                    self._first_heard = time.monotonic()
                self._waiting.append(frame)
                while len(self._waiting) > MAX_WAITING_S * RATE / FRAME:  # far behind (a very slow connect)
                    self._waiting.popleft()
                    self._carried = max(0, self._carried - 1)
                    self.lost += 1
                self._arrived.set()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("live voice: reading the microphone failed")
            raise
        finally:
            self._arrived.set()  # a waiting reader then reads the microphone itself

    async def read_frame(self) -> np.ndarray:
        """The next 20 ms to send (int16, 48 kHz)."""
        if self._on_at is None:
            self._on_at = time.monotonic()
            self._log_start()
        await self._beat()
        while True:
            frame, waited = await self._next()
            if waited:  # nothing was waiting: the microphone sets the pace from here
                self._due = time.monotonic() + FRAME / RATE
            quiet = not self._loud(frame)
            self._pause = self._pause + 1 if quiet else 0
            if quiet and self._pause > self._keep_pause and len(self._waiting) >= BEHIND_FRAMES:
                self.skipped += 1  # a long pause while behind: catch up
                continue
            self.sent += 1
            if not self.caught_up and not self._carried and len(self._waiting) < BEHIND_FRAMES:
                self.caught_up = True
                log.info("live voice: caught up with real time %d ms after the call's microphone came on "
                         "(%.1f s of pauses left out)", int((time.monotonic() - self._on_at) * 1000),
                         self.skipped * FRAME / RATE)
            return frame

    async def _beat(self) -> None:
        """Wait for this frame's 20 ms slot (a slot missed by more than PACE_SLACK_S restarts the beat)."""
        now = time.monotonic()
        if self._due is None or now - self._due > PACE_SLACK_S:
            self._due = now
        elif self._due > now:
            await asyncio.sleep(self._due - now)
        self._due += FRAME / RATE

    async def _next(self) -> tuple[np.ndarray, bool]:
        waited = False
        while not self._waiting:
            if self._puller is None or self._puller.done():
                return await self.audio.read_frame(), True
            waited = True
            self._arrived.clear()
            await self._arrived.wait()
        if self._carried:
            self._carried -= 1
        return self._waiting.popleft(), waited

    def _loud(self, frame: np.ndarray) -> bool:
        x = frame.astype(np.float32)
        return float(np.sqrt(np.mean(x * x))) / 32768.0 >= self.quiet_level if len(x) else False

    def _log_start(self) -> None:
        carry = self._carry
        now = time.monotonic()
        heard_at = getattr(carry, "heard_at", None)
        handed_at = getattr(carry, "sealed_at", None)
        gap = ""
        if handed_at is not None and self._first_heard is not None:
            gap = f"; microphone hand-over gap about {max(0, int((self._first_heard - handed_at) * 1000) - 20)} ms"
        log.info("live voice: microphone on%s; sending first the %.1f s carried over from the wake word (%.1f s of "
                 "speech) and the %.1f s heard while connecting%s",
                 f" {int((now - heard_at) * 1000)} ms after the wake phrase" if heard_at is not None else "",
                 self.carried_s, self.carried_speech_s, max(0, len(self._waiting) - self._carried) * FRAME / RATE, gap)
