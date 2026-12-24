"""``ctx.voices``: who is talking, by voice, among the family members a parent added (opt-in).

Nothing is recognised until the parent switches on "Recognise family voices"
(``privacy.voice_recognition_enabled``, off by default) on the Privacy page; the microphone switch must
be on too. Then:

* ``identify(samples, rate)``: whose voice this is (``VoiceMatch``), or None when LittleBot isn't sure,
  never a guess. How alike its voiceprint and somebody's are is weighed against how much talking there is
  behind each (``littlebot.voices.likeness``): it is them once that is ``voices.sure`` (0.9) likely, from at
  least ``MIN_SPEECH_S`` of speech, pauses left out (down to ``SHORT_MIN_SPEECH_S`` when the caller asks).
  (A voice model other than the usual one has no such measured odds: then the likeness itself, the cosine
  similarity, has to be at least ``voices.match_threshold``, 0.5, and clearly closer than to anyone else);
* ``voiceprint(samples, rate)`` and ``tell(voiceprint, seconds)``: the two halves of that, for a conversation
  that adds up what it hears of a voice (littlebot/assistant/partner.py), and to see that somebody is new;
* ``enrol(person_id, samples, rate)``: the dashboard's "Record voice" (three sentences, ~20 s);
* ``learn(person_id, samples, rate)``: in a chat, a grown-up said who they are ("I'm Ali");
  ``improve(heard)``: LittleBot was very sure it was them (``LEARN_SCORE``). Both are capped
  (``littlebot.voices.store``: at most 8 learned voiceprints a person, the oldest goes first);
* ``forget(person_id)``, ``status()``.

How: sherpa-onnx (``pip install -e '.[voices]'``) with two models that listen together
(``scripts/download_models.py voices``, 28 MB each): WeSpeaker's CAM++ turns up to ``MAX_EMBED_S`` of speech into 512
numbers, and 3D-Speaker's adds 192. Each takes other voices for one another, so the two together make half as many
mistakes as the first alone (docs/VOICES.md). Without the second one, or on a 2 GB Pi, the first works alone as before.
They are loaded on first use, in a worker thread, and kept while switched on where there is room (a 4 GB
Pi); on a 2 GB one the model is dropped after ``UNLOAD_IDLE_S`` without use. Switched off, they are always dropped.
"Hey LittleBot" loads them straight away (the wake word's ``audio.wake_word`` event), so they are ready when the call
wants to know who woke it.

Privacy: only voiceprints (numbers) are kept, in LittleBot's database (``voice_samples``), never a
recording: the sound is looked at in memory and dropped. The numbers never leave the robot and are never
logged, shown or sent; logs say counts and scores only. During a voice chat only the name and role of
who is talking go to the voice (OpenAI), as for faces. Switched off: nothing is processed at all.

Measured on an x86 dev machine (not the Pi): load ~0.3 s and ~75 MB, then ~50 ms for 1.5 s of speech and
~70 ms for 2 s with 2 threads (~+20 MB while computing 3 s). Expect roughly twice that on a Pi 5.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import threading
import time
from collections.abc import Collection
from pathlib import Path
from typing import Any

import numpy as np

from littlebot.core import memory
from littlebot.core.events import Event, Topics
from littlebot.core.service import Service, ServiceStatus
from littlebot.voices import likeness
from littlebot.voices import store as vstore
from littlebot.voices.engine import (
    MAX_EMBED_S,
    RATE,
    EngineUnavailable,
    SpeakerEngine,
    Together,
    sherpa_installed,
    speech_only,
    to_model_rate,
    unit,
    windows,
)

log = logging.getLogger("littlebot.voices")

# WeSpeaker CAM++ (VoxCeleb): the fastest of the models sherpa-onnx can load and more accurate than the one before
# it (VoxCeleb1 O / E / H equal error 0.80 / 0.93 / 1.86 %, WeSpeaker's own table; 512 numbers per voiceprint; 3 s
# of speech in 0.04 s on a desktop CPU against 0.10 s for the ERes2Net before it and 0.37 s for ResNet293-LM, the
# most accurate at 0.53 / 0.71 / 1.31 %: voices.model: models/wespeaker_en_voxceleb_resnet293_LM.onnx and
# download_models.py speaker_best for that one). Speed comes first: conversations must not wait for it (the
# owner, 2026-12-13). The older ERes2Net (192 numbers) is used while the new file hasn't been downloaded. A
# voiceprint belongs to the model that made it: after the change everyone records their voice again.
MODEL = "models/wespeaker_en_voxceleb_CAM++.onnx"
# Listens as well, where there is room for it: 3D-Speaker's CAM++, taught on 200,000 people (Chinese and English). As fast
# as the first; its numbers stand beside the first one's (voices/likeness.py), so voices saved before it came still count.
SECOND_MODEL = "models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
OLDER_MODEL = "models/3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx"
MATCH_THRESHOLD = 0.5  # default for voices.match_threshold (cosine similarity to a person's average)
MATCH_MARGIN = 0.10  # ...and at least this much closer to them than to the next person
MIN_SPEECH_S = 1.0  # identify() needs this much speech by default (pauses left out: about 1.5 s of talking)
SHORT_MIN_SPEECH_S = 0.6  # the least a caller may ask for (min_speech_s); below MIN_SPEECH_S the threshold is
SHORT_EXTRA = 0.05  # ...this much stricter
# Learning in chats: only from one clear voice (the two halves of what they said sound alike) ...
ONE_VOICE_MIN = 0.30
ONE_VOICE_MIN_SPEECH_S = 2.0  # ...which can only be told from this much speech (halves of 1 s)
CLAIM_MIN_SPEECH_S = 1.0  # "I'm Ali": at least this much of their speech in that turn (or the next one)
CLAIM_MIN_SCORE = 0.30  # ...and, if Ali has voiceprints already, not clearly a different voice
LEARN_SCORE = 0.62  # improve(): LittleBot is very sure (well above MATCH_THRESHOLD) ...
LEARN_MARGIN = 0.20  # ...and nobody else comes close
LEARN_SURE = 0.99  # ... or this sure, with the usual model
# "I'm Ali": odds (voices/likeness.py) below this say it is clearly a different voice. In made-up conversations of 110
# people everybody on the list who was asked for their name by mistake came out between -2.2 and -0.6; of people who only
# share the name, 14 % would be believed.
CLAIM_ODDS = -3.0
OTHER_ODDS = 3.0  # enrol(): from here up a recording is somebody else's voice
LEARN_MIN_SPEECH_S = 2.0
LEARN_GAP_S = 120.0  # at most one learned voiceprint per person this often
ENROL_MIN_SPEECH_S = 4.0  # the dashboard's recording: at least this much speech (reading all three: ~8-12 s)
ENROL_WINDOW_S = 3.0  # one voiceprint per this much of it ...
ENROL_MAX_SAMPLES = 4  # ...at most this many per recording
ENROL_CONSISTENT = 0.30  # every two pieces must sound alike (one voice; real speech: one person >= ~0.5, two <= ~0.2)
ENROL_MAX_ODD = 1 / 3  # up to this share of the pieces may be left out for sounding unlike the rest (a cough, the baby)
WAKE_TOPIC = "audio.wake_word"  # littlebot.audio.wakeword.WAKE_TOPIC: "Hey LittleBot" was heard
# The model (~75 MB) is dropped after this long without use on a 2 GB board (a 4 GB one keeps it): a chat
# started again soon after keeps it; later, the next chat loads it again (~0.4-1.1 s on a Pi 5, while who woke
# it is told a moment later).
UNLOAD_IDLE_S = 120.0
READY_AFTER_S = 45.0  # LittleBot has started so long ago: a 4 GB board loads them now, for the first conversation
RECORD_SECONDS = 20.0  # the dashboard's recording
SENTENCES = (
    "Hello LittleBot, it's me. I'm reading this so that you can learn my voice.",
    "The little duck swam across the pond to find her friends, splashing all the way.",
    "What's the weather like today? Shall we play a game, read a book or sing a song?",
)

ERRORS = {
    "off": "Recognising family voices is switched off. Turn it on in Privacy.",
    "microphone_off": "The microphone is turned off in Privacy.",
    "no_package": "The voice recognition package isn't installed yet. On the robot, run: "
                  ".venv/bin/python -m pip install -e '.[voices]'",
    "no_model": "The voice model isn't downloaded yet. On the robot, run: "
                ".venv/bin/python scripts/download_models.py voices",
    "load_failed": "The voice model couldn't be loaded. Download it again: "
                   ".venv/bin/python scripts/download_models.py voices --force, then switch it off and on.",
}
# Why a recording wasn't kept, for the parent ({name}: the person; {other}: who it sounds like instead).
ENROL_ERRORS = {
    "too_little": "LittleBot heard only {secs:.0f} seconds of talking. Read all three sentences out loud, about an "
                  "arm's length from the robot, then try again.",
    "many_voices": "That didn't sound like one voice (more than one person, or a lot of noise). Make sure only "
                   "{name} talks, in a quiet room, then try again.",
    "looks_like_other": "That sounds more like {other} than {name}, so it wasn't kept. Make sure only {name} talks, "
                        "then try again.",
}


@dataclasses.dataclass(frozen=True)
class VoiceMatch:
    """Whose voice it is (``is_child``: the little one, by the same rule as faces), and how close."""

    person_id: int
    name: str
    role: str
    score: float
    is_child: bool
    margin: float = 0.0

    @property
    def label(self) -> str:
        return f"{self.name} ({self.role})" if self.role else self.name


@dataclasses.dataclass(frozen=True)
class Heard:
    """What one stretch of sound told: how much speech, its voiceprint (never shown or sent), who it is.

    ``reason``: ok (``match`` is set) | unsure | too_short | nobody (nobody has a voiceprint) | a blocked
    reason (``ERRORS``). ``best_id`` / ``best``: the closest person and score even when unsure.
    ``one_voice``: the two halves sound alike (None: too short to tell). ``sure``: how likely it is the closest
    person, ``new``: ... and nobody LittleBot knows (0..1; None: the voice model has no measured odds)."""

    reason: str
    speech_s: float = 0.0
    match: VoiceMatch | None = None
    best_id: int | None = None
    best: float = 0.0
    second: float = -1.0
    one_voice: bool | None = None
    voiceprint: np.ndarray | None = dataclasses.field(default=None, repr=False, compare=False)
    sure: float | None = None
    new: float | None = None

    def score_for(self, voice: vstore.Voice | None) -> float | None:
        return None if voice is None or self.voiceprint is None else likeness.alike(self.voiceprint, voice.centre)


def best_match(voiceprint: np.ndarray, known: list[vstore.Voice], *, threshold: float = MATCH_THRESHOLD,
               margin: float = MATCH_MARGIN) -> tuple[vstore.Voice | None, float, float, vstore.Voice | None]:
    """(who, best score, second-best score, closest) - who is None unless close AND clearly closer than anyone else."""
    scores = sorted(((x, n) for n, k in enumerate(known)
                     if (x := likeness.alike(voiceprint, k.centre)) is not None), reverse=True)
    if not scores:
        return None, 0.0, -1.0, None
    best, idx = scores[0]
    second = scores[1][0] if len(scores) > 1 else -1.0
    closest = known[idx]
    return (closest if best >= threshold and best - second >= margin else None), best, second, closest


class VoiceRecognition(Service):
    """The family's voices (``ctx.voices``, ``get_voices(ctx)``), shared by live voice and the dashboard.

    Thread-safe: ``analyse_now`` / ``identify_now`` may be called from any thread (one voiceprint is
    computed at a time); the async methods run them in a worker thread."""

    name = "voices"

    def __init__(self, ctx: Any, *, engine: Any = None, root: Path | None = None) -> None:
        super().__init__()
        self.ctx = ctx
        self._engine = engine  # injected (tests) or loaded on first use
        self._injected = engine is not None
        self._root = root
        if engine is None:
            second = self._second_model()
            names = Path(self._model_setting()).name, second.name if second is not None else ""
        else:
            names = str(getattr(engine, "name", "test")), str(getattr(getattr(engine, "second", None), "name", ""))
        self.store = vstore.VoiceStore(ctx.db, *names)
        if self.weighs and self.threshold != MATCH_THRESHOLD:
            log.info("voice recognition: voices.match_threshold is only for other voice models. How sure it has to be with "
                     "this one: voices.sure (%.2f)", self.sure)
        self._lock = threading.Lock()
        self._load_error: str | None = None
        self._package: tuple[bool, float] | None = None  # (installed, when checked)
        self._last_used = 0.0
        self._unload_at: asyncio.TimerHandle | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._learned_at: dict[int, float] = {}
        self._ready_at: asyncio.TimerHandle | None = None
        self._subs = [ctx.bus.subscribe(Topics.PRIVACY_CHANGED, self._on_privacy),
                      ctx.bus.subscribe(WAKE_TOPIC, self._on_wake)]

    # -- lifecycle
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if not self._injected and memory.roomy_for(self.ctx):  # (they stay loaded there: see _used)
            self._ready_at = self._loop.call_later(READY_AFTER_S, self._get_ready)
        self.set_status(ServiceStatus.RUNNING)

    async def stop(self) -> None:
        if self._ready_at is not None:
            self._ready_at.cancel()
        for sub in self._subs:
            try:
                sub.cancel()
            except Exception:  # noqa: BLE001
                pass
        self._subs = []
        self.unload("stopping")
        self.set_status(ServiceStatus.STOPPED)

    # -- gates
    def enabled(self) -> bool:
        return bool(getattr(self.ctx.privacy, "voice_recognition_enabled", False))

    @property
    def threshold(self) -> float:
        value = getattr(getattr(self.ctx.config, "voices", None), "match_threshold", MATCH_THRESHOLD)
        try:
            return min(0.9, max(0.3, float(value)))
        except (TypeError, ValueError):
            return MATCH_THRESHOLD

    @property
    def sure(self) -> float:
        """How likely it has to be that a voice is somebody's (``voices.sure``)."""
        value = getattr(getattr(self.ctx.config, "voices", None), "sure", likeness.SURE)
        try:
            return min(0.99, max(0.6, float(value)))
        except (TypeError, ValueError):
            return likeness.SURE

    @property
    def weighs(self) -> bool:
        """The voice model is the one littlebot.voices.likeness was measured with."""
        return self.store.model == Path(MODEL).name

    def blocked_reason(self) -> str | None:
        """Why recognising isn't possible now (a key of ``ERRORS``), or None. Checked before any sound is looked at."""
        if not self.enabled():
            return "off"
        if not self.ctx.privacy.microphone_enabled:
            return "microphone_off"
        return self.models_problem()

    def _model_setting(self) -> str:
        """The model file to use: the configured one, or the older one while only that is on the robot."""
        chosen = getattr(self, "_model_chosen", None)
        if chosen is not None:
            return chosen
        wanted = str(getattr(getattr(self.ctx.config, "voices", None), "model", "") or MODEL)
        chosen = wanted
        if Path(wanted).name == Path(MODEL).name and not self._file(wanted).is_file() \
                and self._file(OLDER_MODEL).is_file():
            chosen = OLDER_MODEL
            log.warning("voice recognition: the newer voice model isn't on the robot yet (scripts/download_models.py "
                        "voices): the older one is used")
        self._model_chosen = chosen  # for this run: the voiceprints kept belong to it
        return chosen

    def _second_model(self) -> Path | None:
        """The model that listens beside the usual one; None: it isn't on the robot, isn't wanted (``voices.second_model``:
        "") or there is no room for it."""
        if not hasattr(self, "_second_chosen"):
            wanted = str(getattr(getattr(self.ctx.config, "voices", None), "second_model", SECOND_MODEL) or "")
            usual = Path(self._model_setting()).name == Path(MODEL).name
            file = self._file(wanted) if wanted and usual and memory.roomy_for(self.ctx) else None
            self._second_missing = file is not None and not file.is_file()
            self._second_chosen = None if self._second_missing else file
        return self._second_chosen  # (for this run, as the first one)

    def _file(self, setting: str) -> Path:
        from littlebot.core.paths import PROJECT_ROOT  # noqa: PLC0415

        p = Path(setting).expanduser()
        if getattr(self, "_root", None) is not None:
            return self._root / p.name
        return p if p.is_absolute() else PROJECT_ROOT / p

    def model_path(self) -> Path:
        from littlebot.core.paths import PROJECT_ROOT  # noqa: PLC0415

        p = Path(self._model_setting()).expanduser()
        if self._root is not None:
            return self._root / p.name
        return p if p.is_absolute() else PROJECT_ROOT / p

    def models_problem(self) -> str | None:
        """no_package | no_model | load_failed, or None (cheap: no loading)."""
        if self._injected:
            return None
        if self._load_error:
            return self._load_error
        now = time.monotonic()
        if self._package is None or (not self._package[0] and now - self._package[1] > 10.0):
            self._package = (sherpa_installed(), now)
        if not self._package[0]:
            return "no_package"
        # Looked at every 10 s, not at every call: the voice chat asks 50 times a second (session._pump), and with
        # the disk busy (Chromium starting for a call) each look at the file took so long that the microphone ran
        # ahead of it and the whole main loop stood still for over a minute (the robot, 2026-12-08).
        seen = getattr(self, "_model_seen", None)
        if seen is None or now - seen[1] > 10.0:
            seen = self._model_seen = (self.model_path().is_file(), now)
        if not seen[0]:
            return "no_model"
        return None

    def status(self) -> dict[str, Any]:
        reason = self.blocked_reason()
        problem = self.models_problem()
        return {"enabled": self.enabled(), "blocked": reason, "blocked_detail": ERRORS.get(reason) if reason else None,
                "models_ready": problem is None, "models_detail": ERRORS.get(problem) if problem else None,
                "loaded": self._engine is not None, "threshold": round(self.threshold, 3),
                "both_models": bool(self.store.second),
                # The second model would be used, but it wasn't on the robot when LittleBot started.
                "second_missing": bool(getattr(self, "_second_missing", False)),
                "people_with_voices": len(self.store.known())}

    def view(self) -> dict[str, Any]:
        """For the dashboard's Who's who: the status, counts per person and the sentences to read (never numbers)."""
        assistant = getattr(self.ctx.config, "assistant", None)
        return {**self.status(), "counts": {str(k): v for k, v in self.store.counts().items()},
                "listen_to": str(getattr(assistant, "listen_to", "anyone")),
                "ask_names": bool(getattr(assistant, "ask_names", False)),
                "sentences": list(SENTENCES), "record_seconds": RECORD_SECONDS,
                "max_recorded": vstore.MAX_RECORDED, "max_learned": vstore.MAX_LEARNED}

    # -- the model
    def engine(self) -> Any:
        """The models, loaded on first use (call from a worker thread: ~0.3-1 s and ~75 MB of RAM each)."""
        with self._lock:  # one load at a time
            engine = self._engine
            if engine is not None:
                return engine
            problem = self.models_problem()
            if problem:
                raise EngineUnavailable(problem)
            t0 = time.perf_counter()
            threads = int(getattr(getattr(self.ctx.config, "voices", None), "threads", 2) or 2)
            try:
                engine = SpeakerEngine(self.model_path(), threads=threads)
            except EngineUnavailable as e:
                if e.reason == "load_failed":
                    self._load_error = "load_failed"
                    log.warning("voice recognition: the voice model couldn't be loaded")
                raise
            second = self._second_model()
            if second is not None:
                try:
                    engine = Together(engine, SpeakerEngine(second, threads=threads))
                except EngineUnavailable:  # the first one alone does it too, only less well
                    log.warning("voice recognition: the second voice model couldn't be loaded; the first one works alone "
                                "(scripts/download_models.py voices --force)")
            log.info("voice recognition: %s loaded in %d ms", "two models" if isinstance(engine, Together) else "model",
                     int((time.perf_counter() - t0) * 1000))
            if self.enabled():  # not when it was switched off meanwhile: this one use only
                self._engine = engine
            return engine

    def unload(self, why: str) -> None:
        self._load_error = None
        if self._injected or self._engine is None:
            return
        self._engine = None
        memory.give_back_soon()
        log.info("voice recognition: model unloaded (%s)", why)

    def _remember_loop(self) -> None:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()

    def _used(self) -> None:
        """Keep the model a while after each use; drop it after UNLOAD_IDLE_S without one. With room to spare
        (a 4 GB Pi: littlebot/core/memory.py roomy) it stays while switched on: who woke it is known at once."""
        self._last_used = time.monotonic()
        if memory.roomy_for(self.ctx):
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._arm_unload()
        else:
            loop.call_soon_threadsafe(self._arm_unload)

    def _arm_unload(self) -> None:
        if self._unload_at is not None:
            self._unload_at.cancel()
        self._unload_at = asyncio.get_running_loop().call_later(UNLOAD_IDLE_S, self._unload_if_idle)

    def _unload_if_idle(self) -> None:
        self._unload_at = None
        if time.monotonic() - self._last_used >= UNLOAD_IDLE_S - 1:
            self.unload(f"not used for {UNLOAD_IDLE_S / 60:g} minutes")

    def _on_privacy(self, event: Event) -> None:
        if not self.enabled() or not self.ctx.privacy.microphone_enabled:
            self.unload("switched off")

    def useful(self) -> bool:
        """Voiceprints tell something: somebody's voice is known, or a conversation belongs to whoever started it, known or
        not (``assistant.listen_to``)."""
        listen_to = getattr(getattr(self.ctx.config, "assistant", None), "listen_to", "anyone")
        return str(listen_to) != "anyone" or self.store.has_samples()

    def _on_wake(self, event: Event) -> None:
        """"Hey LittleBot": the models have to be ready to tell who woke it."""
        self._get_ready()

    def _get_ready(self) -> None:
        """Load the models now, in a worker thread, unless they are or nobody needs them (any thread)."""
        loop = self._loop
        if self.blocked_reason() is not None or self._engine is not None or loop is None or loop.is_closed() \
                or not self.useful():
            return
        loop.call_soon_threadsafe(lambda: loop.run_in_executor(None, self._warm))

    def _warm(self) -> None:
        try:
            self.engine()
            self._used()
        except EngineUnavailable:
            pass
        except Exception:  # noqa: BLE001 - only getting ready
            log.debug("voice recognition: warming up failed", exc_info=True)

    # -- people
    def _child(self) -> str | None:
        from littlebot.brain.prompts import clean_child_name  # noqa: PLC0415

        try:
            profile = self.ctx.settings.get("profile") or {}
            return clean_child_name(profile.get("nickname")) if isinstance(profile, dict) else None
        except Exception:  # noqa: BLE001
            return None

    def _match(self, voice: vstore.Voice, score: float, margin: float) -> VoiceMatch:
        from littlebot.vision.faces import is_child  # noqa: PLC0415

        return VoiceMatch(voice.id, voice.name, voice.role, round(score, 3), is_child(voice.name, voice.role,
                                                                                       self._child()), round(margin, 3))

    # -- listening (blocking: any thread)
    def analyse_now(self, samples: np.ndarray, rate: int, *, min_speech_s: float = MIN_SPEECH_S, take: str = "last",
                    one_voice: bool = False) -> Heard:
        """Whose voice ``samples`` is (see ``Heard``). ``take``: which MAX_EMBED_S of the speech ("first" / "last")
        makes the voiceprint; ``one_voice``: also check that it is one voice (two more voiceprints)."""
        reason = self.blocked_reason()
        if reason is not None:
            return Heard(reason)  # switched off: the sound isn't even looked at
        x = speech_only(to_model_rate(samples, rate))
        speech_s = len(x) / RATE
        min_speech_s = max(SHORT_MIN_SPEECH_S, float(min_speech_s))
        if speech_s < min_speech_s:
            return Heard("too_short", speech_s)
        n = int(MAX_EMBED_S * RATE)
        clip = x[:n] if take == "first" else x[-n:]
        engine = self.engine()
        voiceprint = engine.embed(clip)
        same = None
        if one_voice and speech_s >= ONE_VOICE_MIN_SPEECH_S:
            half, one = len(clip) // 2, getattr(engine, "first", engine)
            same = float(np.dot(one.embed(clip[:half]), one.embed(clip[half:]))) >= ONE_VOICE_MIN
        del x, clip
        return self.tell(voiceprint, speech_s, behind_s=min(speech_s, MAX_EMBED_S), one_voice=same)

    def tell(self, voiceprint: np.ndarray, speech_s: float, *, behind_s: float | None = None,
             one_voice: bool | None = None) -> Heard:
        """Whose voice a ``voiceprint`` is (quick: no sound, no model). ``behind_s``: how much talking it was made of, if
        that was less than all of ``speech_s``."""
        known = self.store.known()
        if not known:
            return Heard("nobody", speech_s, one_voice=one_voice, voiceprint=voiceprint,
                         new=1.0 if self.weighs else None)
        threshold = self.threshold + (SHORT_EXTRA if speech_s < MIN_SPEECH_S else 0.0)
        who, best, second, closest = best_match(voiceprint, known, threshold=threshold, margin=MATCH_MARGIN)
        sure = new = None
        if self.weighs:
            guess = likeness.tell(voiceprint, speech_s if behind_s is None else behind_s,
                                  [(k.id, k.centre, k.seconds) for k in known])
            closest = next((k for k in known if k.id == guess.best), closest)
            sure, new = guess.sure, guess.new
            who = closest if sure >= self.sure else None
            if closest is not None:
                best = likeness.alike(voiceprint, closest.centre) or 0.0
        match = self._match(who, best, best - second) if who is not None else None
        return Heard("ok" if match else "unsure", speech_s, match, closest.id if closest else None, best, second,
                     one_voice, voiceprint, sure, new)

    def saved(self) -> likeness.Saved:
        """The voices of everyone on Who's who, to compare what is heard with (quick: no sound, no model)."""
        return likeness.Saved([(k.id, k.centre, k.seconds) for k in self.store.known()])

    def compare(self, voiceprint: np.ndarray, seconds: float) -> list[dict[str, Any]]:
        """For the dashboard's "Who's talking?": everyone whose voice is known, the likeliest first: how alike the two are
        (``score``), and how likely it is them (``sure``, 0..1; None: the voice model has no measured odds)."""
        known = self.store.known()
        sure = self.saved().tell(voiceprint, seconds)[0] if self.weighs else [None] * len(known)
        out = [{"name": k.label, "score": round(x, 2), "sure": None if p is None else round(p, 2), "samples": k.samples}
               for k, p in zip(known, sure) if (x := likeness.alike(voiceprint, k.centre)) is not None]
        return sorted(out, key=lambda r: (-(r["sure"] or 0.0), -r["score"]))

    def voiceprint_now(self, samples: np.ndarray, rate: int,
                       least_s: float = SHORT_MIN_SPEECH_S) -> tuple[np.ndarray | None, float]:
        """(the voiceprint of ``samples``, the seconds of talking behind it); None: switched off, or less of it than
        ``least_s``. Blocking: any thread."""
        if self.blocked_reason() is not None:
            return None, 0.0
        x = speech_only(to_model_rate(samples, rate))
        if len(x) < least_s * RATE:
            return None, len(x) / RATE
        clip = x[-int(MAX_EMBED_S * RATE):]
        return self.engine().embed(clip), len(clip) / RATE

    def identify_now(self, samples: np.ndarray, rate: int, *, min_speech_s: float = MIN_SPEECH_S) -> VoiceMatch | None:
        try:
            return self.analyse_now(samples, rate, min_speech_s=min_speech_s).match
        except EngineUnavailable:
            return None

    # -- listening (async)
    async def analyse(self, samples: np.ndarray, rate: int, **kw: Any) -> Heard:
        """``analyse_now`` in a worker thread (never raises for a missing or broken model: ``Heard(reason)``)."""
        reason = self.blocked_reason()
        if reason is not None:
            return Heard(reason)
        self._remember_loop()
        try:
            heard = await asyncio.to_thread(self.analyse_now, samples, rate, **kw)
        except EngineUnavailable as e:
            return Heard(e.reason)
        if heard.reason in ("ok", "unsure", "nobody"):
            self._used()
        return heard

    async def voiceprint(self, samples: np.ndarray, rate: int,
                         least_s: float = SHORT_MIN_SPEECH_S) -> tuple[np.ndarray | None, float]:
        """``voiceprint_now`` in a worker thread (never raises for a missing or broken model)."""
        if self.blocked_reason() is not None:
            return None, 0.0
        self._remember_loop()
        try:
            made = await asyncio.to_thread(self.voiceprint_now, samples, rate, least_s)
        except EngineUnavailable:
            return None, 0.0
        if made[0] is not None:
            self._used()
        return made

    async def identify(self, samples: np.ndarray, rate: int, *, min_speech_s: float = MIN_SPEECH_S) -> VoiceMatch | None:
        """Whose voice this is, or None (switched off, nobody has a voiceprint, too little speech, or unsure).

        ``samples``: mono float (-1..1) or int16 at ``rate``; resampled to 16 kHz here. Only the last
        MAX_EMBED_S of speech is used. ~1-2 s of speech is enough; ``min_speech_s`` may be lowered to
        SHORT_MIN_SPEECH_S (then stricter). Nothing is kept."""
        return (await self.analyse(samples, rate, min_speech_s=min_speech_s)).match

    # -- learning
    async def enrol(self, person_id: int, samples: np.ndarray, rate: int) -> dict[str, Any]:
        """The dashboard's recording of ``person_id`` reading the sentences: keep up to ENROL_MAX_SAMPLES
        voiceprints (never the sound) if it is clearly one voice, theirs."""
        person = self.store.people.person(person_id)
        if person is None:
            raise KeyError("That person isn't on the list.")
        reason = self.blocked_reason()
        if reason is not None:
            raise EngineUnavailable(reason)
        self._remember_loop()
        try:
            prints = await asyncio.to_thread(self._enrol_prints, samples, rate)
        except EngineUnavailable as e:
            raise EngineUnavailable(e.reason) from None
        self._used()
        speech_s, vs = prints
        error, other = None, None
        if speech_s < ENROL_MIN_SPEECH_S or not vs:
            error = "too_little"
        else:
            vs, scores, worst = one_voice_pieces(vs)
            log.info("voice recognition: recording of %.1f s of speech: %d piece(s), each like the rest %s, %d left "
                     "out, closest two apart %.2f (one voice: at least %.2f)", speech_s, len(scores),
                     [round(x, 2) for x in scores], len(scores) - len(vs), worst, ENROL_CONSISTENT)
            centre = unit(np.mean(vs, axis=0))
            if worst < ENROL_CONSISTENT:
                error = "many_voices"
            else:
                known = self.store.known()
                own = next((k for k in known if k.id == person["id"]), None)
                like = likeness.alike(centre, own.centre) if own is not None else None
                mine = -1.0 if like is None else like
                rivals = [(x, k) for k in known
                          if k.id != person["id"] and (x := likeness.alike(centre, k.centre)) is not None]
                close = max(rivals, key=lambda r: r[0], default=None)
                if close is not None and close[0] > mine:
                    odds = self._odds(centre, ENROL_WINDOW_S * len(vs), close[1])
                    if close[0] >= self.threshold if odds is None else odds >= OTHER_ODDS:
                        error, other = "looks_like_other", close[1].name
        if error is not None:
            log.info("voice recognition: recording not kept (%s; %.1f s of speech)", error, speech_s)
            return {"ok": False, "error": error, "person": person, "speech_s": round(speech_s, 1),
                    "detail": ENROL_ERRORS[error].format(name=person["name"], other=other, secs=speech_s)}
        for v in vs[:ENROL_MAX_SAMPLES]:
            count = self.store.add(person["id"], v, vstore.RECORDED, ENROL_WINDOW_S)
        log.info("voice recognition: recording kept (%d voiceprint(s) from %.1f s of speech; %d for that person)",
                 min(len(vs), ENROL_MAX_SAMPLES), speech_s, count)
        return {"ok": True, "samples": count, "speech_s": round(speech_s, 1), "person": person}

    def _enrol_prints(self, samples: np.ndarray, rate: int) -> tuple[float, list[np.ndarray]]:
        x = speech_only(to_model_rate(samples, rate))
        speech_s = len(x) / RATE
        if speech_s < ENROL_MIN_SPEECH_S:
            return speech_s, []
        engine = self.engine()
        pieces = windows(x, ENROL_WINDOW_S, min_seconds=MIN_SPEECH_S)
        return speech_s, [engine.embed(w) for w in pieces]

    async def learn(self, person_id: int, samples: np.ndarray, rate: int) -> dict[str, Any]:
        """In a chat, a grown-up said they are ``person_id`` ("I'm Ali"): keep a voiceprint of what they just
        said, when it is one clear voice and enough speech (and, if they have voiceprints already, not clearly
        someone else's voice). ``{ok, reason, first, samples}``; ``first``: their first voiceprint."""
        heard = await self.analyse(samples, rate, min_speech_s=CLAIM_MIN_SPEECH_S, one_voice=True)
        return self.keep_claimed(person_id, heard)

    def keep_claimed(self, person_id: int, heard: Heard, *, themselves: bool = True) -> dict[str, Any]:
        """``learn`` for sound already analysed (``analyse(..., one_voice=True)``). ``themselves``: False when somebody else
        may have said it of them ("this is Ali"): then it counts only in a voice that is rather theirs."""
        person = self.store.people.person(person_id)
        if person is None:
            return {"ok": False, "reason": "unknown_person"}
        from littlebot.vision.faces import is_child  # noqa: PLC0415

        if is_child(person["name"], person["role"], self._child()):
            return {"ok": False, "reason": "child"}  # the little one doesn't say "I'm ..."; a grown-up joking
        if heard.voiceprint is None:
            return {"ok": False, "reason": heard.reason}
        if heard.speech_s < CLAIM_MIN_SPEECH_S:
            return {"ok": False, "reason": "too_short"}
        if heard.one_voice is False:
            return {"ok": False, "reason": "many_voices"}
        if heard.match is not None and heard.match.person_id != person["id"]:
            return {"ok": False, "reason": "someone_else"}
        own = next((k for k in self.store.known() if k.id == person["id"]), None)
        if self._someone_else(heard.voiceprint, heard.speech_s, own):
            return {"ok": False, "reason": "different_voice"}
        if not themselves and not self._rather_theirs(heard.voiceprint, heard.speech_s, own):
            return {"ok": False, "reason": "unclear"}
        count = self.store.add(person["id"], heard.voiceprint, vstore.LEARNED, min(heard.speech_s, MAX_EMBED_S))
        self._learned_at[person["id"]] = time.monotonic()
        log.info("voice recognition: learned a voiceprint in a chat (they said who they are; %d for that person)",
                 count)
        return {"ok": True, "reason": "claimed", "first": own is None, "samples": count}

    def _odds(self, voiceprint: np.ndarray, seconds: float, voice: vstore.Voice | None) -> float | None:
        """How much speaks for ``voiceprint`` being theirs (``likeness.cosine_odds``); None: nothing to compare it with, or
        the voice model has no measured odds."""
        if voice is None or not self.weighs:
            return None
        return likeness.saved_odds(voice.centre, voice.seconds, voiceprint, min(seconds, MAX_EMBED_S))

    def _someone_else(self, voiceprint: np.ndarray, seconds: float, voice: vstore.Voice | None) -> bool:
        """It is clearly not the voice LittleBot knows as theirs."""
        odds = self._odds(voiceprint, seconds, voice)
        if odds is not None:
            return odds < CLAIM_ODDS
        like = likeness.alike(voiceprint, voice.centre) if voice is not None else None
        return like is not None and like < CLAIM_MIN_SCORE

    def another_voice(self, person_id: int, heard: Heard) -> bool:
        """LittleBot knows that person's voice, and this clearly isn't it."""
        own = next((k for k in self.store.known() if k.id == int(person_id)), None)
        return heard.voiceprint is not None and self._someone_else(heard.voiceprint, heard.speech_s, own)

    def _rather_theirs(self, voiceprint: np.ndarray, seconds: float, voice: vstore.Voice | None) -> bool:
        """It is rather the voice LittleBot knows as theirs than anybody else's."""
        odds = self._odds(voiceprint, seconds, voice)
        if odds is not None:
            return odds > 0.0
        like = likeness.alike(voiceprint, voice.centre) if voice is not None else None
        return like is not None and like >= self.threshold

    def meet(self, name: str, voiceprint: np.ndarray, seconds: float, *, role: str = "", child: bool = False,
             them: int | None = None, not_them: Collection[int] = (), wrong: dict[str, Any] | None = None) -> dict[str, Any]:
        """Somebody LittleBot didn't know has told it their name: they go on Who's who, and their voice with it. Whoever on
        the list may call themselves that (``naming.called``) is them, unless their voice is another one.

        ``them``: the one on the list they say they are, whatever their voice sounds like today; ``not_them``: those they
        say they aren't. ``wrong``: what this gave for the name LittleBot had misheard a moment ago; that is taken back.

        ``{ok, reason, person, new, first, since}``: ``new``: they weren't on the list; ``first``: LittleBot knew no voice of
        theirs; ``since``: for ``wrong``. Not ok, by ``reason``: ``same_name``: ``person`` is called that, with another
        voice; ``several``: more than one on the list is; ``taken``: somebody they aren't has just that name; ``full``: the
        list has no room; ``child``: that is the little one's name; ``name``: that isn't one; or why no voice is recognised
        now."""
        from littlebot.vision.faces import MAX_PEOPLE, clean_label, is_child  # noqa: PLC0415
        from littlebot.voices.naming import called  # noqa: PLC0415

        reason = self.blocked_reason()
        if reason is not None:
            return {"ok": False, "reason": reason}
        try:
            name, role = clean_label(name, field="name"), clean_label(role, field="role", required=False)
        except ValueError:
            return {"ok": False, "reason": "name"}
        everybody, others, little_one = self.store.people, set(not_them), is_child(name, role, self._child())
        if wrong is not None:
            before = wrong["person"]
            others.add(before["id"])
            if wrong["new"]:
                role, child = role or before["role"], child or before["child"]
                if not little_one and not called(name, [p for p in everybody.people() if p["id"] not in others]):
                    with contextlib.suppress(KeyError, ValueError):  # (they were deleted meanwhile; somebody is called that)
                        person = everybody.update_person(before["id"], name=name, role=role, child=child)
                        log.info("voice recognition: somebody new put their name right")
                        return {**wrong, "reason": "renamed", "person": person}
            self.take_back(wrong)
        if little_one:
            return {"ok": False, "reason": "child"}
        people = everybody.people()
        known = {k.id: k for k in self.store.known()}
        same = [p for p in called(name, people) if p["id"] not in others]
        theirs = [p for p in people if p["id"] == them] or \
            [p for p in same if not self._someone_else(voiceprint, seconds, known.get(p["id"]))]
        if len(theirs) != 1 and same:
            return {"ok": False, "reason": "several" if theirs else "same_name", "person": same[0]}
        if not theirs and any(p["name"].lower() == name.lower() for p in people):
            return {"ok": False, "reason": "taken"}
        if not theirs and len(people) >= MAX_PEOPLE:
            return {"ok": False, "reason": "full"}
        new, since = not theirs, self.store.newest()
        person = everybody.add_person(name, role, child=child, met=True) if new else theirs[0]
        if role and not person["role"] and person["met"]:
            person = everybody.update_person(person["id"], role=role)
        count = self.store.add(person["id"], voiceprint, vstore.LEARNED, seconds)
        self._learned_at[person["id"]] = time.monotonic()
        log.info("voice recognition: %s told LittleBot their name; their voice is remembered (%.1f s of it, %d "
                 "voiceprint(s))", "somebody new" if new else "somebody on the list", seconds, count)
        return {"ok": True, "reason": "met", "person": person, "new": new, "first": person["id"] not in known, "since": since}

    def take_back(self, met: dict[str, Any]) -> None:
        """``meet`` kept somebody (``met``: what it gave) who isn't called that, or doesn't want to be remembered: whoever
        was new is off the list again; somebody who was on it before keeps what LittleBot knew of their voice then."""
        if met["new"]:
            self.store.people.delete_person(met["person"]["id"])
        else:
            self.store.forget(met["person"]["id"], learned_after=met["since"])
        log.info("voice recognition: what was kept for somebody a moment ago is taken back")

    def improve(self, heard: Heard) -> bool:
        """LittleBot was very sure who was talking (LEARN_SURE, or LEARN_SCORE and LEARN_MARGIN; one voice, enough
        speech): keep that voiceprint too (at most one per person every LEARN_GAP_S; the oldest learned one goes)."""
        m = heard.match
        if m is None or heard.voiceprint is None or m.is_child or heard.one_voice is not True \
                or heard.speech_s < LEARN_MIN_SPEECH_S or self.blocked_reason() is not None:
            return False
        if heard.sure < LEARN_SURE if heard.sure is not None else m.score < LEARN_SCORE or m.margin < LEARN_MARGIN:
            return False
        now = time.monotonic()
        last = self._learned_at.get(m.person_id)
        if last is not None and now - last < LEARN_GAP_S:
            return False
        try:
            count = self.store.add(m.person_id, heard.voiceprint, vstore.LEARNED, min(heard.speech_s, MAX_EMBED_S))
        except KeyError:  # deleted meanwhile
            return False
        self._learned_at[m.person_id] = now
        log.info("voice recognition: voiceprint improved in a chat (score %.2f; %d for that person)", m.score, count)
        return True

    def forget(self, person_id: int) -> int:
        """Delete every voiceprint of ``person_id``; how many."""
        gone = self.store.forget(person_id)
        self._learned_at.pop(int(person_id), None)
        log.info("voice recognition: a person's voiceprints were deleted (%d)", gone)
        return gone


def get_voices(ctx: Any) -> VoiceRecognition:
    """The one VoiceRecognition (``ctx.voices``), made on first use if the robot didn't build it."""
    voices = getattr(ctx, "voices", None)
    if voices is None:
        voices = ctx.voices = VoiceRecognition(ctx)
    return voices


def one_voice_pieces(vs: list[np.ndarray]) -> tuple[list[np.ndarray], list[float], float]:
    """The recording's voiceprints that sound like one voice: ``(kept, scores, worst)``. ``scores``: each piece
    against the average of the others. Pieces unlike the rest (below ENROL_CONSISTENT: a cough, the baby, a door)
    are left out, the least alike first, up to ENROL_MAX_ODD of them; ``worst`` is then the least alike two kept
    (1.0 for one piece). Two people talking in turns leave more than that unlike each other: still below. (By the first
    voice model alone: these likenesses were measured with it.)"""
    if len(vs) < 2:
        return list(vs), [1.0] * len(vs), 1.0
    ones = [likeness.halves(v)[0] for v in vs]
    total = np.sum(ones, axis=0)
    scores = [float(np.dot(v, unit(total - v))) for v in ones]
    odd = sorted((i for i, x in enumerate(scores) if x < ENROL_CONSISTENT), key=lambda i: scores[i])
    odd = odd[:int(len(vs) * ENROL_MAX_ODD)]
    kept = [i for i in range(len(vs)) if i not in odd]
    worst = min((float(np.dot(ones[a], ones[b])) for n, a in enumerate(kept) for b in kept[n + 1:]), default=1.0)
    return [vs[i] for i in kept], scores, worst


__all__ = [
    "ENROL_ERRORS",
    "ERRORS",
    "MATCH_MARGIN",
    "MATCH_THRESHOLD",
    "MIN_SPEECH_S",
    "SENTENCES",
    "Heard",
    "VoiceMatch",
    "VoiceRecognition",
    "best_match",
    "get_voices",
    "one_voice_pieces",
]
