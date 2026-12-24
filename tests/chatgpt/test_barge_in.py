"""Barge-in: a grown-up talking over LittleBot's voice (with PipeWire's echo cancelling) stops it.

The detector on synthetic signals (a grown-up over the voice's echo, a baby, a cough, a short "mm", the echo
alone), then the whole flow through LiveAudio with a fake PortAudio driven 20 ms at a time on a fake clock:
the voice fades out and waits, their words go to ChatGPT from just before they started, and then either
ChatGPT hears them (the rest of that turn is dropped) or nothing comes (a false alarm: the voice plays on).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
from typing import Any

import numpy as np
import pytest

av = pytest.importorskip("av")

from littlebot.audio import devices as dev  # noqa: E402
from littlebot.chatgpt.live_audio import (  # noqa: E402
    FRAME,
    RATE,
    BargeInDetector,
    BargeInSettings,
    LiveAudio,
    estimate_pitch,
    is_go_ahead,
)

FRAME_S = FRAME / RATE


def voiced(f0: float, secs: float, level: float, *, seed: int = 1, vibrato: float = 0.03, syll: float = 4.0) -> np.ndarray:
    """A voiced, speech-like sound: harmonics of ``f0`` with a little vibrato and syllables, at ``level`` RMS."""
    rng = np.random.default_rng(seed)
    n = int(secs * RATE)
    t = np.arange(n) / RATE
    f = f0 * (1 + vibrato * np.sin(2 * np.pi * 1.3 * t))
    ph = 2 * np.pi * np.cumsum(f) / RATE
    x = sum((0.6 ** k) * np.sin((k + 1) * ph) for k in range(8))
    x = x * (0.55 + 0.45 * np.sin(2 * np.pi * syll * t) ** 2) + 0.05 * rng.standard_normal(n)
    return (x / np.sqrt(np.mean(x * x)) * level).astype(np.float32)


def frames_of(x: np.ndarray) -> list[np.ndarray]:
    return [x[i * FRAME:(i + 1) * FRAME] for i in range(len(x) // FRAME)]


# --------------------------------------------------------------------------- the detector alone
VOICE = voiced(210, 4.0, 0.12)  # LittleBot's voice as the speaker plays it
SPEAKER_LEVEL = float(np.sqrt(np.mean(VOICE ** 2))) * 1.4  # the loudest it played lately (syllables)
ECHO = 0.05 * np.roll(VOICE, 3 * FRAME)  # what echo cancelling leaves of it at the microphone (-26 dB), a bit late
NOISE = (0.002 * np.random.default_rng(7).standard_normal(len(VOICE))).astype(np.float32)


def at(sound: np.ndarray, start_s: float = 2.0) -> np.ndarray:
    out = np.zeros_like(VOICE)
    i = int(start_s * RATE)
    out[i:i + len(sound)] = sound[:len(out) - i]
    return out


def first_fire(mic: np.ndarray, settings: BargeInSettings | None = None, prepare: Any = None) -> float | None:
    """Seconds into ``mic`` at which the detector decides someone talks over the voice, else None."""
    det = BargeInDetector(settings or BargeInSettings())
    t0 = t = 100.0
    for f in frames_of(mic):
        if prepare is not None:
            prepare(det, t - t0)
        if det.step(f, SPEAKER_LEVEL, t, voice_on=True):
            return t - t0
        t += FRAME_S
    return None


def test_a_grown_up_talking_over_the_echo_interrupts_after_about_300_ms():
    fired = first_fire(ECHO + NOISE + at(voiced(120, 1.0, 0.05)))
    assert fired is not None and 2.2 <= fired <= 2.35  # they started at 2.0 s: 0.3 s of speech (live_barge_in_speech_ms)
    # a woman's voice too, and a deep one
    assert first_fire(ECHO + NOISE + at(voiced(230, 1.0, 0.05, seed=3))) is not None
    assert first_fire(ECHO + NOISE + at(voiced(90, 1.0, 0.05, seed=4))) is not None


def patchy(f0: float, secs: float, level: float, voiced_share: float, *, seed: int = 11) -> np.ndarray:
    """Speech as the echo-cancelled microphone hears it: only ``voiced_share`` of each 100 ms clearly pitched, the
    rest breathy and noisy (consonants, the canceller working during double talk) at the same loudness."""
    pitched = voiced(f0, secs, level, seed=seed)
    noisy = (np.random.default_rng(seed).standard_normal(len(pitched)) * level).astype(np.float32)
    block = int(0.1 * RATE)
    on = (np.arange(len(pitched)) % block) < int(voiced_share * block)
    return np.where(on, pitched, noisy).astype(np.float32)


def test_real_speech_with_few_clearly_pitched_frames_still_interrupts():
    # on the robot a parent talking over the voice was only 30-56 % clearly pitched and didn't get through
    # (here 15 % of each 100 ms is pitched; the detector's 40 ms pitch window stretches that to about a third)
    assert first_fire(ECHO + NOISE + at(patchy(165, 1.3, 0.05, 0.15))) is not None
    assert first_fire(ECHO + NOISE + at(patchy(450, 1.3, 0.08, 0.15))) is None  # the baby, just as patchy: no
    assert first_fire(ECHO + NOISE + at(patchy(165, 1.3, 0.05, 0.05))) is None  # hardly pitched at all: noise


@pytest.mark.parametrize(("label", "sound"), [
    ("the baby's babble (450 Hz)", voiced(450, 1.2, 0.08, vibrato=0.1, syll=3)),
    ("a high squeal (330 Hz)", voiced(330, 1.2, 0.06, seed=5)),
    ("a cough", (np.random.default_rng(2).standard_normal(int(0.25 * RATE))
                 * np.exp(-np.arange(int(0.25 * RATE)) / (0.06 * RATE)) * 0.3).astype(np.float32)),
    ('a short "mm"', voiced(130, 0.25, 0.05, syll=0.5)),
    ("a quiet TV across the room", voiced(140, 1.5, 0.004, seed=6)),
])
def test_what_must_not_interrupt(label, sound):
    assert first_fire(ECHO + NOISE + at(sound)) is None, label


def test_the_voice_s_own_echo_never_interrupts():
    assert first_fire(ECHO + NOISE) is None
    assert first_fire(0.6 * np.roll(VOICE, 3 * FRAME) + NOISE) is None  # poor echo cancelling: much louder echo
    long_voice = voiced(210, 20.0, 0.12, seed=9)
    gains = 10 ** (np.random.default_rng(3).normal(0, 6, len(long_voice) // FRAME) / 20)  # +-6 dB frame to frame
    echo = (0.05 * long_voice[:len(gains) * FRAME].reshape(len(gains), FRAME) * gains[:, None]).reshape(-1)
    det = BargeInDetector()
    t = 100.0
    for f in frames_of(echo.astype(np.float32)):
        assert not det.step(f, float(np.sqrt(np.mean(long_voice ** 2))) * 1.4, t, voice_on=True)
        t += FRAME_S
    assert 0.01 < det.coupling < 0.1  # it measured what is left of the voice (0.05 of it)


def test_nothing_interrupts_before_the_echo_is_measured():
    adult_at_once = voiced(120, 1.0, 0.05)
    mic = ECHO + NOISE
    mic[:len(adult_at_once)] += adult_at_once
    fired = first_fire(mic)
    assert fired is None or fired >= 0.3  # the first WARMUP_S of the call only measures


def test_an_echo_louder_than_the_level_the_speaker_played_is_still_measured():
    """A hot microphone beside the speaker, the volume low: its voice arrives louder than the level it was played
    at. That was "loud" from its first frame, so the echo was never measured (the first WARMUP_S only measures):
    nothing could cut in and every stop word was turned down, for the whole call."""
    played = 0.02  # the loudest the speaker played lately (RMS after the volume)
    echo = frames_of((0.7 * VOICE + NOISE).astype(np.float32))  # about 0.08 at the microphone: 4 x what was played
    det = BargeInDetector()
    t = 100.0
    for f in echo:
        assert not det.step(f, played, t, voice_on=True)
        t += FRAME_S
    assert det.voice_s >= 0.3 and 2.0 < det.coupling < 8.0  # measured: the microphone hears it some 4 x louder
    person = frames_of(voiced(120, 1.0, 0.6))  # someone well over that echo still cuts in
    assert any(det.step(f + e, played, t + i * FRAME_S, voice_on=True) for i, (f, e) in enumerate(zip(person, echo)))


def test_an_echo_that_jumps_about_from_frame_to_frame_is_measured_too():
    """+-6 dB from frame to frame (the canceller settling): each frame that came out loud stopped the measuring for
    a second, so in 20 s of voice it never finished (0.18 s of the 0.3 s) and nobody could have cut in."""
    long_voice = voiced(210, 20.0, 0.12, seed=9)
    gains = 10 ** (np.random.default_rng(3).normal(0, 6, len(long_voice) // FRAME) / 20)
    echo = frames_of((0.05 * long_voice[:len(gains) * FRAME].reshape(len(gains), FRAME) * gains[:, None])
                     .reshape(-1).astype(np.float32))
    person = frames_of(voiced(120, 1.0, 0.08))
    det = BargeInDetector()
    fired = []
    for i, f in enumerate(echo):
        t = i * FRAME_S
        if 10.0 <= t < 11.0:  # ten seconds in, someone talks over it
            f = f + person[i - int(10.0 / FRAME_S)]
        if det.step(f, SPEAKER_LEVEL, 100.0 + t, voice_on=True):
            fired.append(t)
        if abs(t - 3.0) < FRAME_S / 2:
            assert det.voice_s >= 0.3  # measured by now (WARMUP_S), after STUCK_S of trying
    assert fired and 10.25 <= fired[0] <= 10.5 and fired[-1] < 11.0  # they cut in; the echo alone never does


FAN = 0.021  # the Pi's fan beside the microphone, after echo cancelling (about 700 of 32767; the robot, 2026-12-05)


def fan(secs: float, seed: int = 21) -> np.ndarray:
    return (FAN * np.random.default_rng(seed).standard_normal(int(secs * RATE))).astype(np.float32)


def test_a_steady_noise_louder_than_min_level_is_learned_as_the_rooms_noise():
    """The room's noise was only measured in frames that weren't loud, and until it was known a frame was loud
    against live_barge_in_min_level (0.008): a fan at 0.02 was loud from the first frame and never measured. It
    then counted as someone making sound, for the whole call."""
    det = BargeInDetector()
    t = 100.0
    for f in frames_of(fan(2.0)):
        det.step(f, 0.0, t, voice_on=False)
        t += FRAME_S
    assert det.floor is not None and 0.017 <= det.floor <= 0.023
    assert det.level < det.threshold  # the fan alone is nobody talking (after a cut-in: "are they still talking?")
    for f in frames_of(fan(1.0, seed=22)):  # nor a sound over the voice's softer passages
        assert not det.step(f, 0.02, t, voice_on=True)
        assert det.run is None
        t += FRAME_S
    quiet_room = BargeInDetector()  # a quiet room with someone talking: their speech is not its noise
    talk = 0.002 * np.random.default_rng(8).standard_normal(3 * RATE).astype(np.float32)
    talk += at(voiced(120, 2.0, 0.08), 0.5)[:3 * RATE]
    for f in frames_of(talk):
        quiet_room.step(f, 0.0, t, voice_on=False)
        t += FRAME_S
    assert quiet_room.floor is not None and quiet_room.floor < 0.004


def test_the_rooms_noise_is_not_counted_as_the_voices_echo():
    """Counted as echo, the fan's noise read as a share of whatever the speaker played: a large one while the voice
    was soft, and then nobody could get over "the echo" where it was loud. Someone 12 dB over the fan cuts in; one
    only 6 dB over it does not (FLOOR_OVER: the room's noise plus 10 dB, whatever the voice does)."""
    voice = voiced(210, 10.0, 1.0, seed=9)
    played = voice * np.where((np.arange(len(voice)) // RATE) % 2 == 0, 0.15, 0.03).astype(np.float32)  # loud, soft
    levels = [float(np.sqrt(np.mean(f * f))) for f in frames_of(played)]
    mic = 0.05 * played + fan(10.0, seed=23)
    for start, level in ((6.2, 0.09), (8.2, 0.042)):  # both where the voice is loud
        mic[int(start * RATE):int((start + 0.7) * RATE)] += voiced(120, 0.7, level)
    det = BargeInDetector()
    t = 100.0
    for f in frames_of(fan(2.0)):
        det.step(f, 0.0, t, voice_on=False)
        t += FRAME_S
    fired, loudest = [], 0.0
    for i, f in enumerate(frames_of(mic)):
        if det.step(f, max(levels[max(0, i - 25):i + 1]), t + i * FRAME_S, voice_on=True):
            fired.append(i * FRAME_S)
        loudest = max(loudest, det.threshold if 50 <= i < 310 else 0.0)  # once the echo is measured, until they talk
    assert fired and 6.45 <= fired[0] <= 6.6 and fired[-1] < 6.9
    assert loudest < 0.075 and det.coupling < 0.2  # (10 dB over the fan is 0.066)


def test_voice_recognition_makes_a_grown_up_quicker_and_a_child_never():
    adult = ECHO + NOISE + at(voiced(120, 1.0, 0.05))
    alone = first_fire(adult)

    def known(grown_up: bool):
        def prepare(det: BargeInDetector, _t: float) -> None:
            if det.run is not None:
                det.run.grown_up, det.run.vetoed = grown_up, not grown_up
        return prepare

    quick = first_fire(adult, prepare=known(True))
    assert alone is not None and quick is not None and quick <= alone - 0.1 + 1e-6  # FAST_SPEECH_S, not 0.3 s
    assert first_fire(adult, prepare=known(False)) is None  # a child with a low voice: still no


def _with_floor(band: tuple[float, float] | None) -> Any:
    def prepare(det: BargeInDetector, _t: float) -> None:
        det.floor_band = band
    return prepare


def test_with_a_floor_holder_only_their_voice_talks_over_it_a_child_too():
    # the assistant answers whoever asked (littlebot/assistant/floor.py): their pitch band decides who may cut in
    child_band = (300 / 1.4, 300 * 1.4)
    dad_band = (120 / 1.4, 120 * 1.4)
    child = ECHO + NOISE + at(voiced(300, 1.2, 0.06, seed=5))
    dad = ECHO + NOISE + at(voiced(120, 1.0, 0.05))
    mum = ECHO + NOISE + at(voiced(230, 1.0, 0.05, seed=3))
    assert first_fire(child) is None  # no floor: the grown-up rule turns a child down ...
    assert first_fire(child, prepare=_with_floor(child_band)) is not None  # ... but the child it is answering may
    assert first_fire(dad, prepare=_with_floor(child_band)) is None  # and nobody else then
    assert first_fire(dad, prepare=_with_floor(dad_band)) is not None
    assert first_fire(mum, prepare=_with_floor(dad_band)) is None  # another grown-up at another pitch: no


def test_a_raised_voice_interrupts_though_short():
    # "STOP!" said loudly over a long answer: a fifth of a second, far louder than anything the voice leaves at the
    # microphone (the robot, 2026-12-08: eleven turned down, none taken)
    dad_band = (120 / 1.4, 120 * 1.4)
    stop = ECHO + NOISE + at(voiced(150, 0.2, 0.4, seed=8, syll=0.5))
    fired = first_fire(stop, prepare=_with_floor(dad_band))
    assert fired is not None and fired <= 2.2
    high = ECHO + NOISE + at(voiced(300, 0.2, 0.4, seed=8, syll=0.5))
    assert first_fire(high) is not None  # with nobody's floor, at any grown-up's pitch
    # not: the same short sound at a talking level, a loud bang (no pitch), a baby's loud squeal
    assert first_fire(ECHO + NOISE + at(voiced(150, 0.2, 0.05, seed=8, syll=0.5)), prepare=_with_floor(dad_band)) is None
    bang = (np.random.default_rng(3).standard_normal(int(0.2 * RATE)) * 0.5).astype(np.float32)
    assert first_fire(ECHO + NOISE + at(bang)) is None
    assert first_fire(ECHO + NOISE + at(voiced(520, 0.4, 0.4, seed=9))) is None


def test_with_a_floor_holder_a_raised_voice_at_another_pitch_is_not_theirs():
    # The robot, 2026-12-11: three answers in a row cut "by=raised_voice" with nobody talking. Its own voice came
    # back at 0.56 to 0.80 (254, 264 and 417 Hz) while the owner talks at about 130; none of it at his pitch.
    dad_band = (130 / 1.4, 130 * 1.4)
    for f0, level, secs in ((254, 0.8, 0.24), (264, 0.55, 0.24), (417, 0.64, 1.0)):
        own = ECHO + NOISE + at(voiced(f0, secs, level, seed=8, syll=0.5))
        assert first_fire(own, prepare=_with_floor(dad_band)) is None, f0
    assert first_fire(ECHO + NOISE + at(voiced(130, 0.2, 0.3, seed=8, syll=0.5)), prepare=_with_floor(dad_band))
    assert first_fire(ECHO + NOISE + at(voiced(170, 0.2, 0.44, seed=8, syll=0.5)), prepare=_with_floor(dad_band))


def test_a_grown_up_who_didnt_get_through_is_logged_with_why(caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    assert first_fire(ECHO + NOISE + at(voiced(130, 0.2, 0.05))) is None  # "mm": too short
    assert "someone talked over the voice for 0.2" in caplog.text and "too short" in caplog.text
    caplog.clear()
    assert first_fire(ECHO + NOISE + at(voiced(450, 1.2, 0.08, vibrato=0.1, syll=3))) is None  # the baby
    assert "talked over the voice" not in caplog.text


def test_settings_change_what_counts():
    adult = ECHO + NOISE + at(voiced(120, 1.0, 0.05))
    slow = first_fire(adult, BargeInSettings(speech_s=0.8))
    assert slow is not None and slow >= 2.75
    assert first_fire(adult, BargeInSettings(over_echo_db=40.0)) is None  # must be far louder than the echo
    assert first_fire(adult, BargeInSettings(max_pitch_hz=110.0)) is None  # 120 Hz counted as a child


def test_settings_from_config():
    from littlebot.core.config import ChatGPTConfig

    s = BargeInSettings.from_config(ChatGPTConfig(live_barge_in="on", live_barge_in_speech_ms=300,
                                                  live_barge_in_false_alarm_ms=900))
    assert (s.mode, s.speech_s, s.false_alarm_s, s.max_pitch_hz) == ("on", 0.3, 0.9, 260.0)
    assert BargeInSettings.from_config(object()) == BargeInSettings()


@pytest.mark.parametrize("f0", [85, 120, 200, 250, 300, 450, 600])
def test_pitch_estimate(f0):
    low = voiced(f0, 0.04, 0.1).reshape(-1, 6).mean(axis=1)  # as the detector sees it: 8 kHz, 40 ms
    pitch, voicing = estimate_pitch(low, 8000)
    assert abs(pitch - f0) / f0 < 0.03 and voicing > 0.8  # no octave errors: a baby is not a grown-up


def test_pitch_of_noise_and_silence():
    noise = np.random.default_rng(1).standard_normal(320).astype(np.float32)
    assert estimate_pitch(noise, 8000)[1] < 0.5
    assert estimate_pitch(np.zeros(320, np.float32), 8000) == (0.0, 0.0)


@pytest.mark.parametrize("text", ["Oops, go ahead.", "sorry, carry on", "Never mind, keep going!", "oh sorry you go ahead",
                                  "Continue.", "I wasn't talking to you", "my bad, please continue", "Go on then.",
                                  "Sorry to interrupt.", "It’s okay, go ahead", "talking to the baby"])
def test_go_ahead_phrases(text):
    assert is_go_ahead(text)


@pytest.mark.parametrize("text", ["", "Wait, what's a giraffe?", "go ahead and tell me about cows",
                                  "stop", "oops", "no, I want the other story", "keep going with the dinosaur one please"])
def test_real_turns_are_not_go_ahead(text):
    assert not is_go_ahead(text)


# --------------------------------------------------------------------------- the whole flow through LiveAudio
DEVICES = [
    {"index": 0, "name": "USB PnP Sound Device", "hostapi": 0, "max_input_channels": 1, "max_output_channels": 0,
     "default_samplerate": 44100.0},
    {"index": 1, "name": "UACDemoV1.0", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2,
     "default_samplerate": 48000.0},
    {"index": 2, "name": "littlebot_ec_mic", "hostapi": 0, "max_input_channels": 64, "max_output_channels": 64,
     "default_samplerate": 48000.0},
    {"index": 3, "name": "littlebot_ec_speaker", "hostapi": 0, "max_input_channels": 64, "max_output_channels": 64,
     "default_samplerate": 48000.0},
]


class FakeStream:
    def __init__(self, **kw: Any) -> None:
        self.kw = kw
        self.started = self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class FakeSD:
    """PortAudio reaching PipeWire: any rate, mono."""

    def __init__(self) -> None:
        self.streams: list[FakeStream] = []

    def check_input_settings(self, **kw: Any) -> None:
        if kw["samplerate"] != 48000:
            raise ValueError("rate")

    def check_output_settings(self, **kw: Any) -> None:
        if kw["samplerate"] != 48000:
            raise ValueError("rate")

    def InputStream(self, **kw: Any) -> FakeStream:  # noqa: N802
        self.streams.append(FakeStream(**kw))
        return self.streams[-1]

    OutputStream = InputStream


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


@dataclasses.dataclass
class Match:  # what ctx.voices.identify returns (littlebot/voices)
    person_id: str
    name: str
    role: str
    score: float
    is_child: bool


SPEECH_START = 80  # frames: the voice plays alone for 1.6 s first (past ONSET_GUARD_S; the echo is measured)
RESERVE = 3  # frames: the voice starts this much after its first frame came in (littlebot/audio/playout.py)


class Call:
    """Drives LiveAudio like PortAudio and the call do, one 20 ms frame at a time."""

    def __init__(self, audio: LiveAudio, clock: Clock) -> None:
        self.audio, self.clock = audio, clock
        voice = voiced(210, 30.0, 0.25, seed=11)
        self.voice = [np.clip(f * 32768, -32768, 32767).astype(np.int16) for f in frames_of(voice)]
        self.vi = 0  # the next frame of the voice from the network
        self.mics: list[np.ndarray] = []  # what the microphone heard
        self.sent: list[np.ndarray] = []  # what went to ChatGPT
        self.played: list[np.ndarray] = []  # what the speaker played
        self.events: list[str] = []
        self.noise = np.random.default_rng(5)
        self.room = 0.002  # the room's own noise at the microphone (RMS)
        audio.setup_barge_in(on_change=lambda what, info: self.events.append(what))

    async def tick(self, *, voice: bool = True, user: np.ndarray | None = None) -> np.ndarray:
        if voice:
            f = av.AudioFrame.from_ndarray(self.voice[self.vi].reshape(1, -1), format="s16", layout="mono")
            f.sample_rate = RATE
            self.audio.play_frame(f)
            self.vi += 1
        out = np.zeros((FRAME, 1), dtype=np.float32)
        self.audio._play_cb(out, FRAME, None, None)
        self.played.append(out[:, 0].copy())
        # echo cancelling left 10 % of it (``echo``: another share)
        mic = getattr(self, "echo", 0.1) * out[:, 0] + self.room * self.noise.standard_normal(FRAME)
        if user is not None:
            mic = mic + user
        block = np.clip(mic * 32768, -32768, 32767).astype(np.int16)
        self.mics.append(block)
        self.audio._record_cb(block.reshape(-1, 1), FRAME, None, None)
        sent = await asyncio.wait_for(self.audio.read_frame(), 1)
        self.sent.append(sent)
        await asyncio.sleep(0)  # voice recognition (a task) gets its turn
        self.clock.t += FRAME_S
        return sent

    async def warm_up(self) -> None:
        for i in range(SPEECH_START):
            sent = await self.tick()
            assert not sent.any() or i <= RESERVE  # the gate is shut while the voice plays
        assert self.audio.speaking and not self.audio.mic_open and not self.audio.interrupted

    async def talk_over(self, secs: float, f0: float = 120.0, *, until_interrupted: bool = False, **kw: Any) -> int | None:
        """They talk; returns the frame (counted from when they started) at which the voice stopped for them."""
        cut = None
        for i, u in enumerate(frames_of(voiced(f0, secs, 0.08, seed=13))):
            await self.tick(user=u, **kw)
            if cut is None and self.audio.interrupted:
                cut = i
                if until_interrupted:
                    break
        return cut


@pytest.fixture
def call(monkeypatch):
    monkeypatch.setattr(dev, "query_devices", lambda: [dict(d) for d in DEVICES])
    monkeypatch.setattr(dev, "_ec_mode", "auto")
    clock = Clock()

    def make(**kw: Any) -> tuple[LiveAudio, Call]:
        audio = LiveAudio(mic=None, speaker=None, volume=lambda: 0.5, sd=FakeSD(), now=clock,
                          barge_in=BargeInSettings(**kw))
        audio.open(asyncio.get_running_loop())
        return audio, Call(audio, clock)

    return make


async def test_cutting_in_stops_the_voice_and_sends_them_from_their_first_word(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    try:
        assert audio.echo_cancelled and audio.barge_in_on and audio.device_names[0] == "littlebot_ec_mic"
        u = voiced(120, 0.02, 0.08)
        assert np.array_equal(await c.tick(voice=False, user=u), c.mics[-1])  # nothing playing: the microphone is open
        await c.warm_up()
        cut = await c.talk_over(0.6)
        assert cut is not None and 13 <= cut <= 19  # about 0.3 s of their speech
        assert c.events == ["interrupted"] and audio.barge_ins == 1
        assert not audio.speaking and audio.mic_open and audio.interrupted
        assert "live voice: interrupted by a grown-up after 0.3 s of speech (pitch 12" in caplog.text
        # the voice faded out in FADE_S (the next ~3 blocks) and is silent since
        k = SPEECH_START + 1 + cut  # the frame read when it decided
        source = c.voice[k - RESERVE + 1].astype(np.float32) / 32768 * 0.5  # what it would have played
        ramp = np.clip(1 - np.arange(1, FRAME + 1) / (0.05 * RATE), 0, 1)
        assert np.abs(c.played[k]).max() > 0.05 and np.allclose(c.played[k + 1], source * ramp, atol=1e-4)
        assert all(not p.any() for p in c.played[k + 4:])
        # ChatGPT gets them from just before they started (the pre-roll), every frame in order, none twice
        first = next(i for i, m in enumerate(c.mics) if np.array_equal(m, c.sent[k]))
        start = SPEECH_START + 1
        assert start - 7 <= first <= start
        n = len(c.sent) - k
        assert all(np.array_equal(c.sent[k + j], c.mics[first + j]) for j in range(n))
        # the voice that kept coming is held, not played
        assert audio.voice.queued_s == pytest.approx((len(c.played) - (k + 4) + RESERVE - 1) * FRAME_S, abs=0.03)
    finally:
        audio.close()


async def test_for_the_assistant_what_they_said_over_the_voice_comes_at_once(call):
    # The assistant's speech-to-text takes audio faster than real time: the pre-roll at real time left it 400 ms
    # behind the microphone after a cut-in (the robot, 2026-10-31).
    audio, c = call()
    audio.burst_preroll = True
    try:
        await c.warm_up()
        cut = await c.talk_over(0.6)
        assert cut is not None
        k = SPEECH_START + cut  # the frame read when it decided (no tick before the voice here)
        burst = c.sent[k]
        assert len(burst) > FRAME and len(burst) % FRAME == 0  # the pre-roll and the frame just read, together
        first = next(i for i, m in enumerate(c.mics) if np.array_equal(m, burst[:FRAME]))
        n = len(burst) // FRAME
        assert all(np.array_equal(burst[j * FRAME:(j + 1) * FRAME], c.mics[first + j]) for j in range(n))
        assert first + n - 1 == k  # caught up: what follows is the microphone as it is read
        assert all(np.array_equal(c.sent[j], c.mics[j]) for j in range(k + 1, len(c.sent)))
        assert audio.input_behind_s() < FRAME_S
    finally:
        audio.close()


async def test_their_words_drop_the_rest_of_that_turn_and_the_next_one_plays(call):
    audio, c = call()
    try:
        await c.warm_up()
        await c.talk_over(1.0)
        assert audio.barge_in_heard("Wait, what is a", False) is None  # ChatGPT heard them
        assert c.events == ["interrupted", "heard"] and audio.voice.queued_s == 0
        for u in frames_of(voiced(120, 0.5, 0.08, seed=2)):  # still talking; the turn they cut into still comes
            await c.tick(user=u)
        assert audio.interrupted and not any(p.any() for p in c.played[-25:])
        assert audio.barge_in_heard("Wait, what is a giraffe?", True) is None  # a real turn: no note
        for _ in range(10):
            await c.tick()  # the end of that turn: still dropped
        assert audio.interrupted and not any(p.any() for p in c.played[-10:])
        for _ in range(20):
            await c.tick(voice=False)  # a pause: ChatGPT is thinking
        for _ in range(10):
            await c.tick()  # its answer
        assert not audio.interrupted and audio.speaking and not audio.mic_open
        assert all(p.any() for p in c.played[-6:])  # fades back in and plays
        assert not any(s.any() for s in c.sent[-8:])  # the gate is shut again while it talks
        assert audio.false_alarms == 0
    finally:
        audio.close()


async def test_oops_go_ahead_asks_the_voice_to_carry_on(call):
    audio, c = call()
    try:
        assert audio.barge_in_heard("oops, go ahead", True) is None  # nobody cut in
        await c.warm_up()
        await c.talk_over(0.6)
        assert audio.barge_in_heard("oops", False) is None
        assert audio.barge_in_heard("Oops, go ahead.", True) == "go ahead"
        assert audio.barge_in_heard("Go ahead.", True) is None  # only their first words after cutting in
    finally:
        audio.close()


async def test_a_yeah_over_the_voice_keeps_it_held_then_it_plays_on(call):
    # "Yeah." said over the voice dropped the answer about Alexander the Great (the robot, 2026-11-03)
    audio, c = call()
    try:
        await c.warm_up()
        await c.talk_over(0.5)
        assert audio.voice_held and audio.voice.queued_s > 0
        assert audio.barge_in_heard("Yeah", False, aside=True) is None
        assert audio.voice_held and c.events == ["interrupted"]  # still deciding: nothing dropped
        assert audio.barge_in_heard("Yeah.", True, aside=True) == "aside"
        assert c.events == ["interrupted", "carried_on"] and not audio.interrupted and audio.voice.queued_s > 0
        for _ in range(6):
            await c.tick()
        assert all(p.any() for p in c.played[-3:])  # it plays on
        await c.talk_over(0.5)
        assert audio.barge_in_heard("Yeah, but", False) is None  # more than that: dropped as before
        assert c.events[-1] == "heard" and audio.voice.queued_s == 0 and not audio.voice_held
    finally:
        audio.close()


async def test_drop_voice_empties_what_was_held_and_listens(call):
    audio, c = call()
    try:
        await c.warm_up()
        assert await c.talk_over(0.5) is not None and audio.interrupted and audio.voice.queued_s > 0
        audio.drop_voice()  # "stop": the call silences the voice
        assert audio.voice.queued_s == 0 and not audio.interrupted
        for _ in range(40):
            await c.tick(voice=False)
        assert audio.mic_open and not audio.speaking
    finally:
        audio.close()


async def test_a_false_alarm_lets_the_held_voice_play_on(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    try:
        await c.warm_up()
        cut = await c.talk_over(1.2)  # someone talking on for a while after it stopped (past ECHO_GONE_S), no words
        assert cut is not None
        k = SPEECH_START + 1 + cut
        while "carried_on" not in c.events:
            await c.tick()  # no words from ChatGPT
            assert len(c.sent) - k < 250, "never carried on"
        held = len(c.sent) - k
        assert 0.9 * 2.5 / FRAME_S <= held <= 2.9 / FRAME_S  # live_barge_in_false_alarm_ms
        assert c.events == ["interrupted", "carried_on"] and audio.false_alarms == 1
        assert "false alarm (no words within 2." in caplog.text and "the voice carried on" in caplog.text
        assert not audio.interrupted and audio.speaking
        for _ in range(8):
            await c.tick()
        assert not any(s.any() for s in c.sent[-8:])  # the gate is shut again
        # it plays on from where it stopped: all that came meanwhile still waits (it catches up bit by bit)
        assert np.abs(c.played[-1]).max() > 0.05 and audio.voice.queued_s > 1.5
        assert audio.barge_in_heard("go ahead", True) is None  # too late for that
    finally:
        audio.close()


async def test_quiet_the_moment_the_voice_stopped_is_its_own_echo_and_it_carries_on_soon(call, caplog):
    """On the robot (2026-10-31) its own voice leaking through held the answer 2.5 s: a person goes on talking once
    the voice stops; an echo (or a bump) ends with it."""
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    try:
        await c.warm_up()
        cut = await c.talk_over(0.5, until_interrupted=True)  # the sound stops as the voice is held
        assert cut is not None
        k = len(c.sent)
        while "carried_on" not in c.events:
            await c.tick()
            assert len(c.sent) - k < 250, "never carried on"
        held = len(c.sent) - k
        assert 0.7 / FRAME_S <= held <= 1.0 / FRAME_S  # ECHO_HOLD_S, not live_barge_in_false_alarm_ms
        assert "its own echo" in caplog.text and audio.false_alarms == 1
        assert not audio.interrupted and audio.speaking
    finally:
        audio.close()


async def test_beside_a_fan_a_false_alarm_does_not_hold_the_voice_four_seconds(call, caplog):
    """The fan's noise (never measured: louder than live_barge_in_min_level) read as them still talking, so a false
    alarm waited FALSE_ALARM_MAX_S instead of ECHO_HOLD_S, the voice silent all that time."""
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    c.room = FAN
    try:
        for _ in range(100):
            await c.tick(voice=False)  # the room, before it talks
        await c.warm_up()
        for u in frames_of(voiced(120, 0.5, 0.2, seed=13)):  # a bump, over as the voice is held
            await c.tick(user=u)
            if audio.interrupted:
                break
        assert audio.interrupted
        k = len(c.sent)
        while "carried_on" not in c.events:
            await c.tick()
            assert len(c.sent) - k < 250, "never carried on"
        assert 0.7 / FRAME_S <= len(c.sent) - k <= 1.0 / FRAME_S and "its own echo" in caplog.text
    finally:
        audio.close()


async def test_a_cue_plays_but_leaves_the_microphone_open(call):
    """The wake word's earcon played by the assistant (wakeword EARLY_START): they may talk over it."""
    audio, c = call()
    try:
        tone = (0.3 * np.sin(2 * np.pi * 880 * np.arange(int(0.3 * RATE)) / RATE)).astype(np.float32)
        audio.play_cue(tone, RATE)
        u = voiced(120, 0.02, 0.08)
        for _ in range(10):
            sent = await c.tick(voice=False, user=u)
            assert np.array_equal(sent, c.mics[-1])  # the microphone stays open
        assert max(float(np.abs(p).max()) for p in c.played) > 0.1  # and it played
        assert not audio.speaking and audio.barge_ins == 0 and c.events == []
    finally:
        audio.close()


async def test_the_voice_leaking_through_as_it_starts_after_a_silence_never_interrupts(call):
    """On the robot (2026-10-31) the echo canceller let the first words of an answer through for a moment, loud and
    at a grown-up's pitch (the voice is ~190 Hz), 0.3-0.8 s after the speaker played them: held as a false alarm.
    Someone who goes on talking past ONSET_GUARD_S still cuts in."""
    audio, c = call()
    try:
        await c.warm_up()
        for _ in range(80):  # that answer was said; 1.6 s of quiet before the next one
            await c.tick(voice=False)
        leak = frames_of(voiced(190, 0.5, 0.2, seed=3))  # much louder than the echo the detector measured
        for i in range(50):  # the next answer's first second, its echo leaking through 0.3-0.8 s in
            await c.tick(user=leak[i - 15] if 15 <= i < 15 + len(leak) else None)
        assert not audio.interrupted and c.events == [] and audio.barge_ins == 0
        assert await c.talk_over(0.8) is not None  # a person, after it: as usual
    finally:
        audio.close()


async def test_someone_who_goes_on_talking_is_still_waited_for(call):
    audio, c = call()
    try:
        await c.warm_up()
        cut = await c.talk_over(2.0, until_interrupted=True)
        assert cut is not None
        await c.talk_over(1.0)  # they go on talking, no words yet
        assert audio.interrupted and "carried_on" not in c.events
    finally:
        audio.close()


async def test_voice_recognition_saying_child_lets_the_voice_carry_on(call):
    asked: list[tuple[int, int]] = []

    async def identify(samples: np.ndarray, rate: int) -> Match:
        asked.append((len(samples), rate))
        return Match("p2", "Mia", "child", 0.9, is_child=True)

    audio, c = call()
    audio.setup_barge_in(identify=identify, on_change=lambda what, info: c.events.append(what))
    try:
        await c.warm_up()
        assert await c.talk_over(1.0) is None  # a low-voiced child: no interruption
        assert c.events == [] and audio.barge_ins == 0 and asked and asked[0][1] == 16000
        assert 0.15 * 16000 <= asked[0][0] <= 0.4 * 16000  # asked about the first ~0.2 s of it
    finally:
        audio.close()


async def test_voice_recognition_saying_grown_up_interrupts_sooner(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")

    async def identify(samples: np.ndarray, rate: int) -> Match:
        return Match("p1", "Ali", "parent", 0.8, is_child=False)

    audio, c = call()
    plain_audio, plain = call()
    audio.setup_barge_in(identify=identify, on_change=lambda what, info: c.events.append(what))
    try:
        await c.warm_up()
        quick = await c.talk_over(0.6, until_interrupted=True)
        await plain.warm_up()
        slow = await plain.talk_over(0.6, until_interrupted=True)
        assert quick is not None and slow is not None and quick < slow
        assert "voice Ali)" in caplog.text
    finally:
        audio.close()
        plain_audio.close()


async def test_voice_recognition_trouble_never_matters(call):
    async def identify(samples: np.ndarray, rate: int) -> None:
        raise RuntimeError("no model")

    audio, c = call()
    audio.setup_barge_in(identify=identify, on_change=lambda what, info: c.events.append(what))
    try:
        await c.warm_up()
        assert await c.talk_over(0.6) is not None  # the detector decides alone
    finally:
        audio.close()


async def test_live_barge_in_off_keeps_it_one_at_a_time(call):
    audio, c = call(mode="off")
    try:
        assert audio.echo_cancelled and not audio.barge_in_on
        await c.warm_up()
        assert await c.talk_over(1.0) is None
        assert not any(s.any() for s in c.sent[SPEECH_START + 1:]) and c.events == []
    finally:
        audio.close()


async def test_a_stalled_stream_reopens_with_barge_in_still_on(call):
    audio, c = call()
    try:
        await c.warm_up()
        det = audio._detector
        coupling = det.coupling
        c.clock.t += 2.1
        assert audio.stalled() == "microphone"
        await asyncio.to_thread(audio.reopen)
        assert audio.stalled() is None and audio.barge_in_on and audio._detector is det
        assert det.coupling == coupling  # the echo stays measured
        await c.warm_up()
        assert await c.talk_over(0.6) is not None
    finally:
        audio.close()
    assert not audio.interrupted


# --------------------------------------------------------------------------- stop words (stop_words.py)
class FakeStopWords:
    """What littlebot/chatgpt/stop_words.StopWords does for LiveAudio, with the stop word given by the test."""

    def __init__(self) -> None:
        self.pushed = self.quiets = 0
        self.hit: tuple[str, float] | None = None
        self.closed = False

    def push(self, frame: np.ndarray, at: float | None = None) -> None:
        self.pushed += 1

    def quiet(self) -> None:
        self.quiets += 1

    def take(self) -> tuple[str, float] | None:
        hit, self.hit = self.hit, None
        return hit

    def close(self) -> None:
        self.closed = True


async def short_word(c: Call, words: FakeStopWords | None, said: str = "stop", *, f0: float = 120.0,
                     late: int = 3) -> None:
    """A quick "stop!" over the voice (0.16 s, too short for live_barge_in_speech_ms), recognised ``late`` frames
    after it was said (the time stamp is when its audio was heard)."""
    for u in frames_of(voiced(f0, 0.16, 0.08, seed=13)):
        await c.tick(user=u)
    said_at = c.clock.t
    for i in range(max(10, late + 5)):
        if i == late and words is not None:
            words.hit = (said, said_at)  # the recogniser's words so far have it a moment after it was said
        await c.tick()


async def test_a_quick_stop_word_interrupts_however_short(call, caplog):
    # "it should look for words like stop even if they're shorter" (a parent, 2026-10-29)
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        await short_word(c, words)
        assert audio.interrupted and c.events == ["interrupted", "stop_word"] and words.pushed > 0
        assert "live voice: interrupted: they said 'stop' (recognised in " in caplog.text
    finally:
        audio.close()
    assert words.closed


async def test_a_stop_word_recognised_late_still_stops_it(call):
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        await short_word(c, words, late=60)  # the recogniser on the robot lagged over a second behind
        assert c.events == ["interrupted", "stop_word"]
    finally:
        audio.close()


async def test_a_stop_word_in_a_babys_squeal_does_not(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        await short_word(c, words, f0=480.0)
        assert c.events == [] and not audio.interrupted
        assert "heard 'stop', but it sounded like a child or its own voice (4" in caplog.text
    finally:
        audio.close()


@pytest.mark.parametrize("said,conf,stops", [("stop", 1.0, True), ("stop", 0.7, False), ("hang on", 1.0, False)])
async def test_a_very_sure_stop_stops_it_however_high_it_reads(call, caplog, said, conf, stops):
    # Over a long answer the echo canceller took the low half off a parent's 101 Hz "stop!": it read 571-608 Hz and
    # the news was read on for 38 s (the robot, 2026-10-31). The voice's own "hang on" still can't stop it.
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        for u in frames_of(voiced(600.0, 0.16, 0.08, seed=13)):
            await c.tick(user=u)
        said_at = c.clock.t
        for i in range(10):
            if i == 3:
                words.hit = (said, said_at, conf)
            await c.tick()
        assert c.events == (["interrupted", "stop_word"] if stops else [])
        if not stops:
            assert f"heard '{said}', but it sounded like a child or its own voice (6" in caplog.text
            assert f"{conf:.2f} sure" in caplog.text
    finally:
        audio.close()


@pytest.mark.parametrize("conf,stops", [(0.7, False), (1.0, True)])
async def test_a_stop_word_at_the_voices_own_pitch_is_its_echo_unless_sure(call, caplog, conf, stops):
    # OpenAI's voice (about 200 Hz, under live_barge_in_max_pitch_hz) stopped itself mid-answer: "no stop" heard at
    # 200 Hz with nobody talking (the robot, 2026-10-31). The test's voice plays at 210 Hz.
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        for u in frames_of(voiced(205.0, 0.16, 0.08, seed=13)):  # its echo leaking through, louder than measured
            await c.tick(user=u)
        said_at = c.clock.t
        for i in range(10):
            if i == 3:
                words.hit = ("no stop", said_at, conf)
            await c.tick()
        assert c.events == (["interrupted", "stop_word"] if stops else [])
        if not stops:
            assert "heard 'no stop' at the voice's own pitch (2" in caplog.text and "0.70 sure" in caplog.text
    finally:
        audio.close()


async def test_a_stop_says_how_sure_and_the_voices_own_pitch(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        await short_word(c, words)  # a grown-up at 120 Hz over the 210 Hz voice
        line = next(r.getMessage() for r in caplog.records if "interrupted: they said" in r.getMessage())
        assert "0.00 sure" in line and re.search(r"the voice's own 2[01]\d Hz", line), line
    finally:
        audio.close()


async def test_a_shouted_stop_higher_than_a_grown_ups_pitch_still_stops_it(call, caplog):
    # on the robot (2026-10-29) the parent's "stop!" had no frame at a grown-up's pitch: turned down three times
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        await short_word(c, words, f0=300.0)
        assert c.events == ["interrupted", "stop_word"]
        assert "live voice: interrupted: they said 'stop' (recognised in " in caplog.text and " pitch 0 Hz" not in \
            caplog.text
    finally:
        audio.close()


async def test_a_shh_is_never_judged_by_its_pitch(call, caplog):
    # on the robot (2026-10-31) a parent's "shh" measured 579 Hz (a hiss has no real pitch) and was turned down
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        await short_word(c, words, "shh", f0=480.0)
        assert c.events == ["interrupted", "stop_word"]
        assert "they said 'shh'" in caplog.text
    finally:
        audio.close()


async def test_its_own_hang_on_heard_back_higher_than_a_grown_up_does_not(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        await short_word(c, words, "hang on", f0=300.0)
        assert c.events == [] and "heard 'hang on', but it sounded like a child or its own voice" in caplog.text
    finally:
        audio.close()


async def test_a_stop_word_the_voice_just_said_itself_does_not(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words,
                         voice_said=lambda: "Okay. Let's stop there for today, and")
    try:
        await c.warm_up()
        await short_word(c, words)
        assert c.events == [] and "heard 'stop', but the voice itself just said it" in caplog.text
    finally:
        audio.close()


async def test_a_stop_that_outlasts_the_cut_in_is_still_listened_for(call, caplog):
    """"Stop talking" is long enough for the detector: it held the voice mid-phrase, and the stop words stopped
    listening right there. With no words from speech-to-text yet, so short a phrase was then taken for the voice's
    own echo (ECHO_HOLD_S) and it talked on."""
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        assert await c.talk_over(0.7) is not None  # the detector held the voice after 0.3 s of it
        pushed, said_at = words.pushed, c.clock.t
        for i in range(12):
            if i == 6:
                words.hit = ("stop talking", said_at)  # the recogniser has it a moment after they said it
            await c.tick()
        assert words.pushed > pushed  # it went on listening while the voice waited
        assert c.events == ["interrupted", "stop_word"] and audio.false_alarms == 0
        assert "live voice: they said 'stop talking' " in caplog.text and " ms after cutting in" in caplog.text
    finally:
        audio.close()


async def test_a_stop_word_recognised_after_the_hold_was_given_up_still_stops_it(call, caplog):
    """The recogniser on the robot lags over a second. By then the hold was given up as "its own echo", and the run
    that had held the voice was not among those a stop word may belong to: "nothing louder than its own echo"."""
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        assert await c.talk_over(0.7) is not None
        said_at = c.clock.t
        for _ in range(60):
            if "carried_on" in c.events:
                break
            await c.tick()
        assert c.events == ["interrupted", "carried_on"]  # no words within 0.8 s: taken for its own echo
        words.hit = ("stop", said_at)
        for _ in range(5):
            await c.tick()
        assert c.events == ["interrupted", "carried_on", "interrupted", "stop_word"]
        assert "nothing louder than its own echo" not in caplog.text
    finally:
        audio.close()


def _numbers(caplog, what: str) -> list[dict[str, str]]:
    """The "live voice: barge-in <what>: key=value ..." log lines as dicts; every one is labels and numbers only."""
    found = []
    for r in caplog.records:
        m = r.getMessage()
        if m.startswith(f"live voice: barge-in {what}: "):
            assert re.fullmatch(r"live voice: barge-in [a-z ]+: (?:[a-z_]+=[-a-z0-9_.:,]+ ?)+", m), m
            found.append(dict(kv.split("=", 1) for kv in m.split(": ", 2)[2].split()))
    return found


async def test_the_log_says_in_numbers_what_cut_in_and_when_the_speaker_was_quiet(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    try:
        await c.warm_up()
        assert await c.talk_over(1.0) is not None
        for _ in range(5):
            await c.tick()
        taken = _numbers(caplog, "taken")
        assert len(taken) == 1 and taken[0]["by"] == "speech" and 280 <= int(taken[0]["speech_ms"]) <= 360
        assert float(taken[0]["peak"]) > float(taken[0]["threshold"]) > 0 and 0.05 < float(taken[0]["coupling"]) < 0.5
        assert 100 <= int(taken[0]["pitch_hz"]) <= 140 and int(taken[0]["in_band"]) > int(taken[0]["above"])
        quiet = _numbers(caplog, "speaker quiet")
        assert len(quiet) == 1 and quiet[0]["cut"] == "cut-in" and quiet[0]["fade_ms"] == "50"
        assert 40 <= int(quiet[0]["after_ms"]) <= 100  # the 50 ms fade, in 20 ms blocks (the fake speaker has no delay)
        assert int(quiet[0]["after_first_sound_ms"]) >= int(quiet[0]["after_ms"]) + 280
    finally:
        audio.close()
    watch = _numbers(caplog, "watch")
    assert len(watch) == 1 and watch[0]["taken"] == "1" and watch[0]["not_taken"] == "-"
    assert 1.5 <= float(watch[0]["voice_s"]) <= 2.2 and 1.2 <= float(watch[0]["guard_s"]) <= 1.4  # ONSET_GUARD_S + WARMUP_S
    assert float(watch[0]["threshold_max"]) < 0.1
    assert float(watch[0]["mic_peak"]) > float(watch[0]["threshold_avg"]) > 0 and int(watch[0]["over_ms"]) >= 200


async def test_the_log_says_in_numbers_why_a_sound_over_the_voice_did_not_cut_in(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        await short_word(c, None)  # 0.16 s: too short, and no stop word in it
        for _ in range(15):
            await c.tick()  # a pause (longer than GAP_S): the next sound is another one
        await c.talk_over(1.0, f0=450.0)  # a child's pitch
        for _ in range(90):
            await c.tick()
        words.hit = ("stop", c.clock.t)  # the recogniser "hears" a stop where there was no sound: the voice's own
        for _ in range(5):
            await c.tick()
        assert c.events == []
        not_taken = _numbers(caplog, "not taken")
        assert [n["why"] for n in not_taken] == ["short", "high_pitch"]
        assert 100 <= int(not_taken[0]["speech_ms"]) <= 200
        assert float(not_taken[0]["peak"]) > float(not_taken[0]["threshold"]) > float(not_taken[0]["floor"]) >= 0
        assert int(not_taken[1]["above"]) > int(not_taken[1]["in_band"]) and int(not_taken[1]["pitch_hz"]) > 400
        stop = _numbers(caplog, "stop word not taken")
        assert len(stop) == 1 and stop[0]["why"] == "no_sound" and stop[0]["sounds_lately"] == "0"
        for _ in range(130):
            await c.tick(voice=False)  # the voice has been quiet for 2 s: the line for what it just said
        watch = _numbers(caplog, "watch")
        assert len(watch) == 1 and watch[0]["not_taken"] == "high_pitch:1,short:1"
        assert (watch[0]["taken"], watch[0]["stop_heard"], watch[0]["stop_taken"]) == ("0", "1", "0")
    finally:
        audio.close()
    assert len(_numbers(caplog, "watch")) == 1  # nothing new to say as it closes


async def test_the_same_short_sound_without_a_stop_word_does_not_interrupt(call):
    audio, c = call()
    try:
        await c.warm_up()
        await short_word(c, None)
        assert not audio.interrupted and c.events == []
    finally:
        audio.close()


async def test_the_voice_saying_wait_itself_does_not_stop_it(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    try:
        await c.warm_up()
        words.hit = ("wait", c.clock.t)  # heard in what is left of its own echo: nothing louder than the echo
        for _ in range(5):
            await c.tick()
        assert not audio.interrupted and c.events == []
        assert "heard 'wait' while the voice talked (" in caplog.text
        assert "but nothing louder than its own echo then: it carried on" in caplog.text
        for _ in range(40):
            await c.tick(voice=False)  # the voice stopped: what was being recognised is forgotten
        assert words.quiets > 0
    finally:
        audio.close()


class FakeRecognizer:
    def __init__(self, partials: list[str]) -> None:
        self.partials = list(partials)
        self.accepted = self.resets = 0

    def accept(self, pcm16: bytes) -> dict[str, Any] | None:
        self.accepted += 1
        return None

    def partial(self) -> str:
        return self.partials.pop(0) if self.partials else ""

    def reset(self) -> None:
        self.resets += 1


async def test_stop_words_finds_the_phrase_in_the_words_so_far():
    import time

    from littlebot.chatgpt.stop_words import StopWords, match

    rec = FakeRecognizer(["", "the bus", "okay stop"])
    phrases = [("stop", ("stop",)), ("okay stop", ("okay", "stop")), ("hold on", ("hold", "on"))]
    words = StopWords(lambda: (rec, phrases), rate=RATE)
    try:
        for _ in range(15):  # three batches of 0.1 s
            words.push(np.zeros(FRAME, dtype=np.int16))
        deadline = time.monotonic() + 3
        while words.heard == 0 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        hit = words.take()
        assert hit is not None and hit[0] == "okay stop" and words.take() is None and rec.resets == 1
    finally:
        words.close()
    assert match("so hold on a second".split(), phrases) == "hold on" and match(["holding"], phrases) is None


class SureRecognizer(FakeRecognizer):
    """Also forces its result out (VoskKeywordRecognizer.finish), with word confidences."""

    def __init__(self, partials: list[str], results: list[dict[str, Any]]) -> None:
        super().__init__(partials)
        self.results = list(results)

    def finish(self) -> dict[str, Any] | None:
        return self.results.pop(0) if self.results else None


def _result(*words: tuple[str, float]) -> dict[str, Any]:
    return {"text": " ".join(w for w, _ in words), "result": [{"word": w, "conf": c} for w, c in words]}


async def test_a_stop_word_counts_only_when_sure_and_not_inside_a_sentence():
    import time

    from littlebot.chatgpt.stop_words import StopWords, sure

    phrases = [("stop", ("stop",)), ("that's enough", ("that's", "enough"))]
    # heard on the robot (2026-10-31) while it answered: "what's the capital of Australia" as "that's enough"
    assert sure(_result(("what", 1.0), ("the", 0.6), ("that's", 0.3), ("enough", 0.4)), phrases) is None
    assert sure(_result(("tell", 1.0), ("me", 1.0), ("a", 1.0), ("lot", 1.0), ("stop", 0.92)), phrases) is None
    assert sure(_result(("what", 1.0), ("stop", 1.0)), phrases) is None
    assert sure(_result(("okay", 1.0), ("stop", 1.0)), phrases) == "stop"
    assert sure(_result(("hey", 1.0), ("little", 1.0), ("bot", 1.0), ("that's", 0.9), ("enough", 1.0)),
                phrases) == "that's enough"
    # one word, damaged by the echo canceller over a long answer (the robot, 2026-10-31: 0.44-0.86), still counts
    assert sure(_result(("stop", 0.5)), phrases) == "stop"
    assert sure(_result(("stop", 0.3)), phrases) is None and sure(_result(("stop", 0.0)), phrases) is None
    assert sure(_result(("that's", 0.5), ("enough", 0.5)), phrases) is None  # two words: as sure as before
    rec = SureRecognizer(["", "that's enough", "", "stop"],
                         [_result(("what", 1.0), ("that's", 0.3), ("enough", 0.4)), _result(("stop", 1.0))])
    words = StopWords(lambda: (rec, phrases), rate=RATE)
    try:
        for _ in range(25):  # five batches of 0.1 s
            words.push(np.zeros(FRAME, dtype=np.int16))
        deadline = time.monotonic() + 3
        while words.heard == 0 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        hit = words.take()
        assert hit is not None and hit[0] == "stop" and words.heard == 1 and not rec.results
    finally:
        words.close()


def test_no_stop_words_without_the_speech_model(tmp_path):
    from littlebot.chatgpt.stop_words import StopWords

    assert StopWords.from_model(tmp_path / "no-model") is None


async def test_a_raised_voice_stops_it_but_its_own_voice_coming_back_does_not(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    try:
        await c.warm_up()
        for u in frames_of(voiced(210, 0.2, 0.2, seed=17, syll=0.5)):  # its own voice back, as loud as it got (0.24)
            await c.tick(user=u)
        assert not audio.interrupted and c.events == []
        for _ in range(20):
            await c.tick()
        for u in frames_of(voiced(270, 0.2, 0.5, seed=18, syll=0.5)):  # "STOP!", at about the voice's own pitch
            await c.tick(user=u)
        assert audio.interrupted and c.events == ["interrupted"]  # held, as any cut-in: it talks on if no words come
        assert "barge-in taken: by=raised_voice" in caplog.text
    finally:
        audio.close()


def melodic(secs: float, level: float, *, seed: int = 31) -> np.ndarray:
    """A voice whose pitch moves as speech does (180-300 Hz, a new target every 0.15 s), at ``level`` RMS."""
    rng = np.random.default_rng(seed)
    n = int(secs * RATE)
    knots = rng.uniform(180, 300, n // int(0.15 * RATE) + 2)
    f = np.interp(np.arange(n), np.arange(len(knots)) * int(0.15 * RATE), knots)
    ph = 2 * np.pi * np.cumsum(f) / RATE
    x = sum((0.6 ** k) * np.sin((k + 1) * ph) for k in range(8)) + 0.05 * rng.standard_normal(n)
    return (x / np.sqrt(np.mean(x * x)) * level).astype(np.float32)


def _speaks_melodically(c) -> None:
    c.voice = [np.clip(f * 32768, -32768, 32767).astype(np.int16) for f in frames_of(melodic(30.0, 0.25))]


async def _own_voice_back(c, frames: int, *, late: int = 20, gain: float = 4.0, over: np.ndarray | None = None):
    """Echo cancelling lets go: what the speaker played ``late`` frames ago comes back ``gain`` times as loud."""
    extra = frames_of(over) if over is not None else []
    for i in range(frames):
        back = gain * c.played[-late]
        await c.tick(user=back + extra[i] if i < len(extra) else back)


async def test_its_own_voice_let_through_as_loud_as_a_shout_does_not_pause_it(call, caplog, monkeypatch):
    """At its loud syllables echo cancelling let its own voice through at 0.4-0.8, as loud as the owner's "stop":
    three answers in a minute were paused or cut with nobody talking (the robot, 2026-12-10). It follows the pitch
    of what the speaker played a moment ago, frame for frame; a person's voice doesn't."""
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    _speaks_melodically(c)
    try:
        await c.warm_up()
        await _own_voice_back(c, 25)  # half a second of it, 0.4 s late
        for _ in range(20):
            await c.tick()
        assert not audio.interrupted and c.events == []
        line = next(n for n in _numbers(caplog, "not taken") if n["why"] == "own_voice")
        assert int(line["own"]) >= 0.8 * int(line["own_of"]) and 350 <= int(line["own_lag_ms"]) <= 450
        # ... and it is that check that kept it talking: without it, this interrupts as a raised voice
        monkeypatch.setattr(LiveAudio, "_own_voice", lambda self, run, now: False)
        monkeypatch.setattr(LiveAudio, "_raised_at_own_pitch", lambda self, run, now: False)
        await _own_voice_back(c, 25)
        assert audio.interrupted and "barge-in taken: by=raised_voice" in caplog.text
    finally:
        audio.close()


async def test_someone_talking_while_its_own_voice_comes_back_still_stops_it(call):
    audio, c = call()
    _speaks_melodically(c)
    try:
        await c.warm_up()
        await _own_voice_back(c, 15)
        assert not audio.interrupted
        await _own_voice_back(c, 30, gain=1.0, over=voiced(140, 0.6, 0.6, seed=21))  # "hey, stop", over it
        assert audio.interrupted and c.events == ["interrupted"]
    finally:
        audio.close()


@pytest.mark.parametrize("seed", [42, 43, 44, 45, 46])
async def test_a_person_pitched_like_the_voice_still_stops_it(call, seed):
    """Their pitch is in the voice's own range, moving in its own way (not a copy of what was played): theirs.
    (Seed 41, whose pitch stays above a grown-up's and so could only get through as a raised voice, no longer
    does: a raised voice at LittleBot's own pitch is taken for its own, RAISED_OWN_PITCH. A stop word still works.)"""
    audio, c = call()
    _speaks_melodically(c)
    try:
        await c.warm_up()
        for u in frames_of(melodic(0.5, 0.5, seed=seed)):
            await c.tick(user=u)
        assert audio.interrupted and c.events == ["interrupted"]
    finally:
        audio.close()


async def test_the_voice_stays_held_while_speech_to_text_is_in_their_turn(call):
    """They cut in with a whole sentence; its words come from speech-to-text when the turn ends, a moment after
    they stop. The hold gave up 0.3 s after they stopped: "it quiets but doesn't stop" (the robot, 2026-12-10)."""
    audio, c = call()
    turn = {"open": True}
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), turn_open=lambda: turn["open"])
    try:
        await c.warm_up()
        assert await c.talk_over(0.6) is not None
        for _ in range(175):  # 3.5 s of quiet after them: past the false alarm's 2.5 s
            await c.tick()
        assert audio.interrupted and c.events == ["interrupted"]
        turn["open"] = False  # the turn ended without words: a false alarm after all
        for _ in range(10):
            await c.tick()
        assert not audio.interrupted and c.events == ["interrupted", "carried_on"]
    finally:
        audio.close()


# --------------------------------------------------------------------------- only a stop word interrupts
async def test_with_stop_words_only_someone_talking_doesnt_pause_the_voice(call, caplog):
    # "There's some really far background sound that it keeps pausing it ... if I told it to stop, then it'll
    # stop" (the robot's owner, 2026-12-10)
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    audio.stop_words_only = True
    try:
        await c.warm_up()
        assert await c.talk_over(1.2) is None  # it would have paused after 0.3 s
        assert c.events == [] and audio.speaking and not audio.interrupted and audio.sounds_talked_through >= 1
        assert all(p.any() for p in c.played[-20:])  # the voice never faded
        assert all(not s.any() for s in c.sent[SPEECH_START + 1:])  # and nothing of the room went to be heard
        assert "only a stop word interrupts it" in caplog.text
        for _ in range(25):
            await c.tick()
        await short_word(c, words)  # "stop!"
        assert audio.interrupted and c.events == ["interrupted", "stop_word"]
    finally:
        audio.close()


async def test_a_stop_word_said_in_the_sound_it_talked_through_still_stops_it(call):
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    audio.stop_words_only = True
    try:
        await c.warm_up()
        for i, u in enumerate(frames_of(voiced(120, 0.8, 0.08, seed=13))):  # "okay stop talking now"
            if i == 30:
                words.hit = ("stop talking", c.clock.t - 0.2)
            await c.tick(user=u)
        assert audio.interrupted and c.events == ["interrupted", "stop_word"]
    finally:
        audio.close()


async def test_stop_words_only_without_the_recogniser_is_the_usual_barge_in(call):
    audio, c = call()
    audio.stop_words_only = True  # no vosk model on the robot: nothing could stop it, so talking over it still does
    try:
        await c.warm_up()
        assert await c.talk_over(0.6) is not None and c.events == ["interrupted"]
    finally:
        audio.close()


# --------------------------------------------------------------------------- it talks on until their words come
async def test_listening_through_it_talks_on_until_their_words_come_then_stops(call, caplog):
    # "I also want to ... interrupt it when it's clear that I'm talking to it. It's just a background sound that
    # I don't want it to [pause for] ... I should be able to just interject and say, can you show me the hourly
    # forecast?" (the robot's owner, 2026-12-10)
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    audio.listen_through = True
    try:
        await c.warm_up()
        cut = await c.talk_over(0.8)
        assert cut is not None and audio.voice_held and audio.speaking  # listening, and still talking
        assert c.events == [] and audio.barge_ins == 0
        assert all(p.any() for p in c.played[-10:])  # no fade, no pause
        assert any(s.any() for s in c.sent[-10:])  # what they say goes to speech-to-text meanwhile
        assert "live voice: barge-in listening: by=speech" in caplog.text
        audio.barge_in_heard("can you show me", False)
        assert c.events == ["interrupted", "heard"] and audio.barge_ins == 1 and not audio.speaking
        for _ in range(8):
            await c.tick()
        assert all(not p.any() for p in c.played[-3:])  # quiet now: the rest of that answer is dropped
    finally:
        audio.close()


async def test_listening_through_a_sound_with_no_words_never_pauses_it(call, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    audio.listen_through = True
    try:
        await c.warm_up()
        assert await c.talk_over(0.6) is not None
        start = len(c.played)
        for _ in range(int(2.5 / FRAME_S)):  # the far-off voice stopped; speech-to-text made no words of it
            await c.tick()
        assert not audio.interrupted and audio.speaking and c.events == ["carried_on"]
        assert audio.false_alarms == 0 and audio.barge_ins == 0
        assert all(p.any() for p in c.played[start:])  # it talked the whole time
        assert not c.sent[-1].any()  # and the gate is shut again
        assert "not words for it" in caplog.text
    finally:
        audio.close()


async def test_listening_through_a_stop_word_still_stops_it_at_once(call):
    audio, c = call()
    words = FakeStopWords()
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words)
    audio.listen_through = True
    try:
        await c.warm_up()
        await short_word(c, words)
        assert c.events == ["interrupted", "stop_word"] and not audio.speaking
        c.events.clear()
        audio.drop_voice()
        for _ in range(SPEECH_START + 5):
            await c.tick()
        await c.talk_over(0.5)  # listening to them, the voice still playing...
        assert audio.voice_held and audio.speaking
        words.hit = ("stop talking", c.clock.t)  # ... and then they say it
        for _ in range(3):
            await c.tick()
        assert c.events == ["stop_word"]
    finally:
        audio.close()


async def test_listening_through_only_yeah_said_over_it_changes_nothing(call):
    audio, c = call()
    audio.listen_through = True
    try:
        await c.warm_up()
        await c.talk_over(0.5)
        assert audio.barge_in_heard("yeah", True, aside=True) == "aside"
        assert not audio.interrupted and audio.speaking and c.events == ["carried_on"] and audio.false_alarms == 0
    finally:
        audio.close()


# --------------------------------------------------------------------------- only a voice near the robot
async def _over(c: Call, level: float, secs: float = 1.2) -> int | None:
    cut = None
    for i, u in enumerate(frames_of(voiced(120, secs, level, seed=13))):
        await c.tick(user=u)
        if cut is None and c.audio.interrupted:
            cut = i
    return cut


async def test_a_far_off_voice_never_pauses_it_however_long_it_goes_on(call, caplog):
    # "There's some really far background sound that it keeps pausing it" (the robot's owner, 2026-12-10)
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call(near_level=0.1)
    try:
        await c.warm_up()
        assert await _over(c, 0.05, 2.0) is None  # louder than the echo left, but far from the robot
        for _ in range(20):
            await c.tick()
        assert c.events == [] and audio.speaking and audio.barge_ins == 0
        assert all(p.any() for p in c.played[-60:])
        assert "barge-in not taken: why=far" in caplog.text
    finally:
        audio.close()


async def test_a_voice_near_the_robot_pauses_it(call):
    # the owner's own tries (2026-12-11) peaked at 0.17 to 0.45
    audio, c = call(near_level=0.1)
    try:
        await c.warm_up()
        cut = await _over(c, 0.2, 0.6)
        assert cut is not None and 13 <= cut <= 19  # about 0.3 s of it, as for anyone
        assert c.events == ["interrupted"] and audio.voice_held and not audio.speaking
    finally:
        audio.close()


async def test_its_own_voice_loud_past_the_echo_canceller_is_not_a_raised_voice(call, caplog, monkeypatch):
    # the robot, 2026-12-11: silent for 2.4 s after "Tomorrow in Hamilton" with nobody talking. Its own voice came
    # back at 0.37 for a tenth of a second as it got loud again (252 Hz; it talks at about 248).
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    monkeypatch.setattr(LiveAudio, "_own_voice", lambda self, run, now: False)  # (the check that missed it)
    audio, c = call(near_level=0.1)
    try:
        await c.warm_up()
        for _ in range(30):
            await c.tick()
        for u in frames_of(voiced(214, 0.14, 0.5, seed=31, syll=0.5)):  # the rig's voice is at 210 Hz
            await c.tick(user=u)
        for _ in range(15):
            await c.tick()
        assert not audio.interrupted and c.events == [] and audio.speaking
        assert "barge-in not taken: why=own_pitch by=raised_voice" in caplog.text
        for u in frames_of(voiced(140, 0.2, 0.5, seed=32, syll=0.5)):  # someone really shouting over it
            await c.tick(user=u)
        assert audio.interrupted and c.events == ["interrupted"]
    finally:
        audio.close()


def test_the_near_level_comes_from_the_assistants_config():
    from littlebot.assistant.service import AssistantService
    from littlebot.testing import make_test_context

    ctx = make_test_context()
    try:
        assert ctx.config.assistant.interrupt == "talk" and ctx.config.assistant.interrupt_near_level == 0.1
        audio = AssistantService(ctx)._default_audio()
        assert audio.barge.near_level == 0.1 and not audio.listen_through and not audio.stop_words_only
    finally:
        ctx.db.close()


# --------------------------------------------------------------------------- compared with what the speaker played
def _to_8k(x: np.ndarray) -> np.ndarray:
    n = len(x) // 6 * 6
    return x[:n].reshape(-1, 6).mean(axis=1)


def test_sound_match_knows_what_the_speaker_played_from_another_voice():
    from littlebot.chatgpt.live_audio import sound_match

    played = _to_8k(melodic(1.9, 0.25, seed=11))
    n, late = int(0.4 * 8000), int(0.43 * 8000)
    own = played[len(played) - late - n:len(played) - late] * 2.5
    match, lag = sound_match(own, played, 8000.0)
    assert match > 0.9 and abs(lag - 0.43) <= 0.02  # itself, 0.43 s late
    assert sound_match(np.clip(own * 3, -0.9, 0.9), played, 8000.0)[0] > 0.7  # ... even clipped hard
    owner = _to_8k(voiced(130, 1.0, 0.3, seed=5))[2000:2000 + n]
    assert sound_match(owner, played, 8000.0)[0] < 0.3  # someone talking at 130 Hz
    assert abs(sound_match(0.2 * np.random.default_rng(1).standard_normal(n), played, 8000.0)[0]) < 0.3  # a noise
    assert sound_match(own[:800], played, 8000.0) == (0.0, 0.0)  # a tenth of a second says nothing
    assert sound_match(own, np.zeros(len(played)), 8000.0)[0] == 0.0  # the speaker was silent


async def test_a_sound_that_matches_what_was_played_does_not_interrupt(call, caplog, monkeypatch):
    """assistant.interrupt_own_match: with the two older checks out of the way, its own voice coming back loud
    is known by its sound; someone at 130 Hz still cuts in."""
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    monkeypatch.setattr(LiveAudio, "_own_voice", lambda self, run, now: False)
    monkeypatch.setattr(LiveAudio, "_raised_at_own_pitch", lambda self, run, now: False)
    audio, c = call(own_match=0.7)
    _speaks_melodically(c)
    try:
        await c.warm_up()
        for _ in range(40):
            await c.tick()
        await _own_voice_back(c, 20)
        for _ in range(15):
            await c.tick()
        assert not audio.interrupted and c.events == []
        line = next(n for n in _numbers(caplog, "not taken") if n["why"] == "own_sound")
        assert float(line["match"]) >= 0.7 and 300 <= int(line["match_lag_ms"]) <= 500
        cut = await c.talk_over(0.6, 130.0)
        assert cut is not None and c.events == ["interrupted"]
        taken = _numbers(caplog, "taken")[-1]
        assert float(taken["match"]) < 0.7  # measured for them too: that is what the threshold is tuned from
    finally:
        audio.close()


async def test_the_match_is_only_measured_until_it_is_switched_on(call, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    monkeypatch.setattr(LiveAudio, "_own_voice", lambda self, run, now: False)
    monkeypatch.setattr(LiveAudio, "_raised_at_own_pitch", lambda self, run, now: False)
    audio, c = call()  # own_match 0
    _speaks_melodically(c)
    try:
        await c.warm_up()
        for _ in range(40):
            await c.tick()
        await _own_voice_back(c, 20)
        assert audio.interrupted  # as before: nothing decided by it
        assert float(_numbers(caplog, "taken")[-1]["match"]) >= 0.7  # ... but the log has the number
    finally:
        audio.close()


async def test_a_sound_turned_down_for_another_reason_has_its_match_in_the_log_too(call, caplog):
    """Its own voice coming back, known by its pitch as before: the line saying so has how alike it was to what
    the speaker played (that is the number assistant.interrupt_own_match is set from on the robot)."""
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    _speaks_melodically(c)
    try:
        await c.warm_up()
        for _ in range(40):
            await c.tick()
        await _own_voice_back(c, 20)
        for _ in range(40):
            await c.tick()
        assert not audio.interrupted
        lines = [n for n in _numbers(caplog, "not taken") if "match" in n and n["why"] != "own_sound"]
        assert lines and max(float(n["match"]) for n in lines) >= 0.5
    finally:
        audio.close()


def test_a_shout_at_any_pitch_again_with_the_last_fix_switched_off():
    dad_band = (130 / 1.4, 130 * 1.4)
    own = ECHO + NOISE + at(voiced(254, 0.24, 0.8, seed=8, syll=0.5))
    assert first_fire(own, prepare=_with_floor(dad_band)) is None
    assert first_fire(own, BargeInSettings(raised_at_their_pitch=False), prepare=_with_floor(dad_band)) is not None


# --------------------------------------------------------------------------- the voice's loud syllables kept down
def _blocks(x: np.ndarray, n: int = 480) -> np.ndarray:
    m = len(x) // n
    return np.sqrt(np.mean(x[:m * n].reshape(m, n) ** 2, axis=1))


def test_the_limiter_keeps_loud_syllables_near_the_voices_usual_loudness():
    from littlebot.chatgpt.live_audio import VoiceLimiter

    rate = 48000
    t = np.arange(rate * 4) / rate
    voice = (0.1 * np.sin(2 * np.pi * 240 * t)).astype(np.float32)
    loud = slice(int(2.0 * rate), int(2.3 * rate))
    voice[loud] *= 5.0  # one syllable five times as loud
    lim = VoiceLimiter(1.5, rate)
    out = np.concatenate([lim.process(voice[i:i + 960]) for i in range(0, len(voice), 960)])
    before, after = _blocks(voice), _blocks(out)
    usual = float(np.median(before))
    assert before.max() > 4.5 * usual and after[205:228].max() < 1.8 * usual  # the loud syllable is held down
    assert abs(after[150] - before[150]) < 1e-4 and abs(after[300] - before[300]) < 0.1 * usual  # the rest as it was
    assert lim.limited > 0 and lim.lowest < 0.4 and len(out) == len(voice)
    quiet = np.zeros(4800, dtype=np.float32)
    assert VoiceLimiter(1.5, rate).process(quiet) is not None and VoiceLimiter(0.0, rate).process(voice) is voice


async def test_the_voice_is_limited_only_when_asked(call):
    audio, c = call()
    try:
        x = (0.3 * np.sin(2 * np.pi * 240 * np.arange(4800) / 48000)).astype(np.float32)
        assert audio._limit(x) is x
        audio.voice_peak_ratio = 1.5
        assert audio._limit(x) is not x and audio._limiter is not None
    finally:
        audio.close()


def test_the_new_switches_come_from_the_config():
    from littlebot.assistant.service import AssistantService
    from littlebot.testing import make_test_context

    ctx = make_test_context(assistant={"interrupt_own_match": 0.7, "voice_peak_ratio": 1.5,
                                       "interrupt_raised_at_their_pitch": False})
    try:
        audio = AssistantService(ctx)._default_audio()
        assert audio.barge.own_match == 0.7 and audio.voice_peak_ratio == 1.5
        assert audio.barge.raised_at_their_pitch is False
        assert "match:0.7" in audio.setup_note and "limit:1.5" in audio.setup_note and "copy:off" in audio.setup_note
        assert "raised_pitch:off" in audio.setup_note and " " not in audio.setup_note
    finally:
        ctx.db.close()
    ctx = make_test_context()
    try:
        c = ctx.config
        assert (c.assistant.interrupt_own_match, c.assistant.voice_peak_ratio, c.audio.reference_to_mic) == (0.5, 0,
                                                                                                             False)
        assert c.assistant.interrupt_raised_at_their_pitch is True
    finally:
        ctx.db.close()


# --------------------------------------------------------------------------- only the family's voices interrupt
class FamilyEar:
    """Voice recognition's answer to "is this one of the family?", and what it was asked with."""

    def __init__(self, *answers: bool | None) -> None:
        self.answers = list(answers)
        self.asked: list[float] = []  # seconds of sound each time

    async def __call__(self, samples: np.ndarray, rate: int) -> bool | None:
        self.asked.append(len(samples) / rate)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def _family(c: Call, ear: FamilyEar) -> None:
    c.audio.family_only = True
    c.audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), family_voice=ear)


async def test_a_family_voice_interrupts_as_before(call):
    audio, c = call()
    try:
        ear = FamilyEar(True)
        _family(c, ear)
        await c.warm_up()
        await c.talk_over(0.7)
        assert audio.voice_held and audio.family_listening
        assert audio.barge_in_heard("Can you show me", False) is None  # their words, before it is decided
        assert c.events == ["interrupted"] and audio.voice_held  # ... wait for the answer
        await c.talk_over(1.0)
        assert ear.asked and 0.8 <= ear.asked[0] <= 1.4  # asked with about a second of them
        assert c.events == ["interrupted", "heard"] and audio.interrupted and not audio.voice_held
        assert not audio.family_listening and audio.family_refused == 0
    finally:
        audio.close()


async def test_someone_elses_voice_is_passed_over_and_the_voice_plays_on(call):
    audio, c = call()
    try:
        ear = FamilyEar(False)
        _family(c, ear)
        await c.warm_up()
        await c.talk_over(0.7)
        assert audio.voice_held
        audio.barge_in_heard("and then he said to me", False)
        await c.talk_over(3.0)
        assert len(ear.asked) == 2 and ear.asked[1] > ear.asked[0]  # asked again with more before turning it down
        assert c.events[:2] == ["interrupted", "carried_on"] and "heard" not in c.events
        assert audio.family_refused == 1 and not audio.family_listening
        for _ in range(15):
            await c.tick()
        assert any(p.any() for p in c.played[-10:])  # it talks on
    finally:
        audio.close()


async def test_the_turns_end_decides_at_once_and_too_little_speech_is_as_before(call):
    audio, c = call()
    try:
        ear = FamilyEar(None)
        _family(c, ear)
        await c.warm_up()
        await c.talk_over(0.5)
        assert audio.voice_held and audio.family_listening and not ear.asked
        wait = asyncio.ensure_future(audio.family_verdict())  # the conversation: their turn has ended
        for _ in range(4):
            await c.tick(voice=False)
        assert await wait is None and len(ear.asked) == 1  # couldn't be told: as without it
        assert audio.voice_held and not audio.family_listening
        audio.barge_in_heard("Stop that.", True)
        assert c.events == ["interrupted", "heard"]
    finally:
        audio.close()


async def test_the_turns_end_with_a_strangers_voice_gives_a_no(call):
    audio, c = call()
    try:
        _family(c, FamilyEar(False))
        await c.warm_up()
        await c.talk_over(0.6)
        wait = asyncio.ensure_future(audio.family_verdict())
        for _ in range(4):
            await c.tick(voice=False)
        assert await wait is False and not audio.interrupted
        assert c.events == ["interrupted", "carried_on"]
    finally:
        audio.close()


async def test_without_the_setting_nobody_is_asked(call):
    audio, c = call()
    try:
        ear = FamilyEar(False)
        c.audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), family_voice=ear)
        await c.warm_up()
        await c.talk_over(0.7)
        audio.barge_in_heard("Wait, what is a", False)
        await c.talk_over(1.5)
        assert c.events == ["interrupted", "heard"] and not ear.asked
        assert await audio.family_verdict() is None
    finally:
        audio.close()


# --------------------------------------------------------------------------- "stop" while the echo isn't cancelled
async def test_a_sure_stop_word_is_taken_while_the_echo_is_not_cancelled(call, caplog):
    """The first answer after a restart on the robot (2026-12-12): the microphone heard the voice as loud as it was
    played, so nothing they said could be louder: "stop talking", 0.81 sure, did nothing."""
    caplog.set_level(logging.INFO, logger="littlebot.chatgpt.live")
    audio, c = call()
    words = FakeStopWords()
    said = ["Tomorrow will be mostly sunny."]
    audio.setup_barge_in(on_change=lambda what, info: c.events.append(what), stop_words=words,
                         voice_said=lambda: said[0])
    c.echo = 1.0
    try:
        await c.warm_up()
        for _ in range(60):
            await c.tick()
        assert audio._detector.coupling >= 0.5 and c.events == []
        words.hit = ("stop", c.clock.t, 0.6)  # not sure enough: as before
        for _ in range(5):
            await c.tick()
        assert c.events == []
        said[0] = "You can stop the timer any time."
        words.hit = ("stop", c.clock.t, 0.95)  # its own words: its echo
        for _ in range(5):
            await c.tick()
        assert c.events == []
        said[0] = "Tomorrow will be mostly sunny."
        words.hit = ("stop talking", c.clock.t, 0.81)
        for _ in range(5):
            await c.tick()
        assert "stop_word" in c.events
        line = _numbers(caplog, "stop word taken")[-1]
        assert line["why"] == "echo_not_cancelled" and float(line["coupling"]) >= 0.5
    finally:
        audio.close()
