"""AssistantService (``ctx.assistant``): the fast voice pipeline's front door.

* ``start_session(parent_present=, carry=)`` / ``stop_session(reason)`` / ``status()``: the same as GPT-Live's
  (``ctx.live``), so the wake word starts whichever is in use (:func:`littlebot.assistant.voice_front`) and the
  dashboard shows either. One session at a time (:class:`~littlebot.assistant.session.VoiceSession`).
* ``use_cascade()``: ``assistant.pipeline`` auto = this pipeline when a streaming speech-to-text key (Deepgram) and
  a fast voice key (Cartesia or ElevenLabs) are set, else GPT-Live as before; cascade / live force one.
* ``handle_text(text, speak=)``: the same brain for typed chat (the dashboard's Assistant page), optionally said
  aloud. Its face wakes up for it when they can see it (the dashboard's live view of its screen) or hear it.
* ``speak(text)``: say something with the assistant's voice outside a session (an announcement).
* Announcements (bus ``assistant.announce``, littlebot/skills/base.py: a reminder rang, a game's tap was judged):
  said in the session if one is on, else passed to GPT-Live's call as news, else spoken through the speaker.
* ``history``: the last exchanges, in RAM only (``assistant.history_minutes`` / ``history_turns``), so "and
  tomorrow?" works across follow-ups and the next wake word.
* The dashboard's choices (core/settings.py ``CONFIG_OVERRIDES``: what listens, compares, thinks and speaks, the
  Cartesia voice): the services are made again from them at once, or when the conversation going on ends.
  ``try_voice(id, text)`` says a line in another Cartesia voice, to choose one.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import time
from typing import Any, Callable

import numpy as np

from littlebot.core.events import Event, Subscription, Topics
from littlebot.core.service import Service, ServiceStatus

log = logging.getLogger("littlebot.assistant")

# How the singing voice is told to sing (OpenAI's speech model takes instructions on how to say its words).
SING_INSTRUCTIONS = ("Sing these words; do not speak them. Sing them as a gentle song with a clear, simple, familiar "
                     "melody, in tune and in a steady rhythm, softly and warmly, like a parent singing to a small "
                     "child. If it is a well-known song, use its usual tune. Hold the long notes. No talking before "
                     "or after.")
SING_FIRST_AUDIO_S = 6.0

ERRORS = {
    "already_running": "A conversation is already on.",
    "parent_not_present": "A grown-up needs to be there to start a conversation.",
    "offline": "LittleBot is in offline mode.",
    "cloud_off": "Cloud communication is switched off on the Privacy page.",
    "mic_off": "The microphone is switched off on the Privacy page.",
    "no_audio": "LittleBot's audio isn't running.",
    "busy": "LittleBot is busy with something more important.",
    "no_stt": "No speech-to-text is set up.",
}
# Loaded in the background soon after start-up: importing them in the first session blocked the event loop for
# about 1.2 s on the robot (anthropic alone ~1 s), so the question said right after "Hey LittleBot" was lost.
PRELOAD_AFTER_S = 3.0
PRELOAD_MODULES = ("anthropic", "littlebot.brain.text_model", "littlebot.brain.providers.claude",
                   "littlebot.chatgpt.responses", "littlebot.assistant.session", "littlebot.chatgpt.live_audio",
                   "littlebot.chatgpt.tools", "littlebot.assistant.tts", "littlebot.assistant.stt")
DONE_TURNS = 4  # the history's note of what the tools did covers this many recent turns
LIVE_SPEAKER_FRESH_S = 60.0  # GPT-Live: a voice recognised this recently is still who is talking
# An answer they talked over: told in front of their next words, never in the answer's own. An answer kept as
# "... (interrupted)" taught the brain to write "(interrupted)" itself and stop ("Let me look again. (interrupted)",
# no look), and the safety check put its stock "Let's do something fun. Can you show me a big smile?" in its place
# (the robot's brain, 2026-11-06).
CUT_CONTEXT = "they talked over your answer above, so they heard only that much of it"
CUT_NOTE = f"[Context, not said by them: {CUT_CONTEXT}]\n"


def _cut(text: str, n: int) -> str:
    """``text`` at most ``n`` characters, cut between words ("..." when cut)."""
    text = " ".join(text.split()).replace(";", ",")
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(",.:") + "..."


def _import_all(names: tuple[str, ...]) -> list[str]:
    """Import ``names`` (in a worker thread); the ones that failed."""
    import importlib  # noqa: PLC0415

    failed = []
    for name in names:
        try:
            importlib.import_module(name)
        except Exception:  # noqa: BLE001 - missing optional parts are reported where they are used
            failed.append(name)
    return failed


class History:
    """The last exchanges (user / assistant pairs) in memory only, forgotten after ``minutes``."""

    def __init__(self, *, turns: int, minutes: float, now: Callable[[], float] = time.monotonic) -> None:
        self.turns = int(turns)
        self.minutes = float(minutes)
        self._now = now
        self._items: collections.deque[tuple[float, str, str, tuple[str, ...], bool]] = collections.deque(
            maxlen=max(1, self.turns))

    def add(self, user: str, assistant: str, done: list[str] | None = None, *, cut: bool = False) -> None:
        """``done``: what its tools did in that turn ("volume_down: Volume 50%"), see :meth:`done_note`. ``cut``:
        they talked over the answer, so ``assistant`` is only what they heard of it (CUT_NOTE)."""
        if self.turns <= 0 or not (user.strip() or assistant.strip()):
            return
        self._items.append((self._now(), user.strip()[:2000], assistant.strip()[:2000], tuple(done or ()), bool(cut)))

    def _fresh(self) -> list[tuple[float, str, str, tuple[str, ...], bool]]:
        cutoff = self._now() - self.minutes * 60
        while self._items and self._items[0][0] < cutoff:
            self._items.popleft()
        return list(self._items)

    def messages(self) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        cut_before = False
        for _, user, assistant, _done, cut in self._fresh():
            out += [{"role": "user", "content": CUT_NOTE + user if cut_before else user},
                    {"role": "assistant", "content": assistant}]
            cut_before = cut
        return out

    def done_note(self) -> str:
        """A context note of what the tools really did in the earlier turns, or "". The history keeps only the
        words, so without it the brain doubts its own actions ("I never actually checked the volume")."""
        # (no ";" in it: the context notes are joined with "; ", and the brain read the next note as part of a tool's
        # result cut short; the robot, 2026-11-06)
        turns = [f'after "{_cut(user, 60)}": ' + ", ".join(d.replace(";", ",") for d in done)
                 for _, user, _a, done, _was_cut in self._fresh()[-DONE_TURNS:] if done]
        return ("what your tools really did earlier in this chat (it happened, trust it): " + " | ".join(turns)
                if turns else "")

    def cut_note(self) -> str:
        """For the turn right after one they talked over: CUT_NOTE as a context note (``messages`` puts it in front
        of the next words kept, but the words of this turn aren't kept yet), or ""."""
        fresh = self._fresh()
        return CUT_CONTEXT if fresh and fresh[-1][4] else ""

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)


class AssistantService(Service):
    name = "assistant"

    def __init__(self, ctx: Any, *, audio_factory: Callable[[], Any] | None = None,
                 stt_factory: Callable[..., Any] | None = None, tts_factory: Callable[[], Any] | None = None,
                 brain: Any = None, now: Callable[[], float] = time.monotonic) -> None:
        super().__init__()
        self.ctx = ctx
        self.cfg = ctx.config.assistant
        self.now = now
        self._audio_factory = audio_factory
        self._stt_factory = stt_factory
        self._tts_factory = tts_factory
        self._tts: Any = None
        self._singer: Any = None  # singer(): made when first asked for
        self._said_gen = 0  # counts the lines that replace what is being said (_announce)
        self._stt: Any = None
        self._bg: set[asyncio.Task[Any]] = set()
        self._preloading: asyncio.Task[Any] | None = None
        if brain is None:
            from littlebot.assistant.agent import Brain  # noqa: PLC0415

            brain = Brain(ctx, now=now)
        self.brain = brain
        self.history = History(turns=self.cfg.history_turns, minutes=self.cfg.history_minutes, now=now)
        from littlebot.assistant.jokes import JokesTold  # noqa: PLC0415
        from littlebot.assistant.meeting import Strangers  # noqa: PLC0415

        self.jokes = JokesTold.for_context(ctx)
        self.strangers = Strangers(now)  # who was asked for their name and didn't tell it (RAM only)
        self._session: Any = None
        self._task: asyncio.Task[Any] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: list[Subscription] = []
        self.last_call: dict[str, Any] | None = None
        self.ears_failed: str | None = None
        self._told_pipeline: str | None = None
        self._remake = False  # the dashboard changed a choice: the services are made again when no session is on

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        bus = self.ctx.bus
        from littlebot.skills.base import ANNOUNCE  # noqa: PLC0415

        self._subs = [
            bus.subscribe(Topics.STOP_ALL, lambda e: self._end_threadsafe("stopped (STOP ALL)")),
            bus.subscribe(Topics.PRIVACY_CHANGED, self._on_privacy),
            bus.subscribe(ANNOUNCE, self._on_announce),
            bus.subscribe("game.news", self._on_game_news),
            bus.subscribe("screen.news", self._on_screen_news),
            bus.subscribe(Topics.SETTINGS_CHANGED, self._on_setting),
        ]
        why = self.pipeline_reason()
        log.info("assistant: voice pipeline %s (%s)", "assistant" if self.use_cascade() else "GPT-Live", why)
        self.set_status(ServiceStatus.RUNNING, why)
        if self.use_cascade():
            self._preloading = self._background(self.preload(PRELOAD_AFTER_S))

    async def preload(self, after: float = 0.0) -> None:
        """Get the first session ready before anyone talks: the libraries it imports load in a worker thread (the
        event loop keeps running), then the brain, the voice and speech-to-text are made (quick once imported)."""
        if after:
            await asyncio.sleep(after)
        t0 = self.now()
        failed = await asyncio.to_thread(_import_all, PRELOAD_MODULES)
        with contextlib.suppress(Exception):
            self.brain.provider()
        with contextlib.suppress(Exception):
            self.tts()
        with contextlib.suppress(Exception):
            self.stt_provider()
        log.info("assistant: ready for the first question (%d ms in the background%s)", int((self.now() - t0) * 1000),
                 f"; not loaded: {', '.join(failed)}" if failed else "")

    async def stop(self) -> None:
        for s in self._subs:
            s.cancel()
        self._subs.clear()
        if self._preloading is not None:
            self._preloading.cancel()
        await self.stop_session("service stop")
        with contextlib.suppress(Exception):
            await self.brain.aclose()
        for chain in (self._tts, self._stt):
            if chain is not None:
                with contextlib.suppress(Exception):
                    await chain.aclose()
        self.set_status(ServiceStatus.STOPPED)

    # ------------------------------------------------------------ which pipeline
    def keys(self) -> dict[str, bool]:
        c = self.ctx.config
        return {name: bool(c.secret(f"{name}_api_key")) for name in ("assemblyai", "cartesia", "elevenlabs", "fish", "dashscope")} | {
            "openai": bool(c.openai_api_key and c.openai_api_key.get_secret_value()),
            "anthropic": bool(c.anthropic_api_key and c.anthropic_api_key.get_secret_value())}

    def can_think(self) -> bool:
        """A brain is set up: Claude with its key, or ChatGPT signed in (which of them: ``agent.Brain.provider``)."""
        claude = bool(self.ctx.config.claude.model)
        if claude and self.keys()["anthropic"]:
            return True
        from littlebot.chatgpt import get_auth  # noqa: PLC0415

        return bool((self.ctx.config.text.fallback or not claude) and get_auth(self.ctx).signed_in)

    def speaker(self) -> Any:
        """Who is talking in the conversation going on now (``assistant.who.Who``: voice and face recognition), or
        None (no conversation, recognition off, or not sure). The calendar uses it: "what's on today?" is theirs."""
        session = self._session
        if session is None or getattr(session, "ended", False):
            return None
        try:
            return session.speaker
        except Exception:  # noqa: BLE001
            return None

    async def identify_speaker(self) -> Any:
        """Who is talking, for something meant for one person (the camera's "send it to my phone"): by voice, else a
        fresh look with the camera (``Session.identify``). Outside a conversation of this pipeline (GPT-Live), only
        the look. A sure ``assistant.who.Who``, or None."""
        session = self._session
        if session is not None and not getattr(session, "ended", False) and hasattr(session, "identify"):
            try:
                return await session.identify()
            except Exception:  # noqa: BLE001 - not knowing who is talking must never break a turn
                log.debug("assistant: identifying the speaker failed", exc_info=True)
                return None
        from littlebot.assistant.who import Who, by_face, child_test, look_now  # noqa: PLC0415

        heard = None  # GPT-Live's own voice recognition: its latest turn, when recent and clear
        with contextlib.suppress(Exception):
            last = self.ctx.bus.recent(1, Topics.VOICE_SPEAKER)
            if last and time.monotonic() - last[-1].ts <= LIVE_SPEAKER_FRESH_S:
                heard = last[-1].data
        if heard and heard.get("person_id") is not None and not heard.get("is_child") and heard.get("name"):
            return Who(int(heard["person_id"]), str(heard["name"]), str(heard.get("role") or ""), "voice", sure=True)
        people = await look_now(self.ctx)
        return by_face(people, None, child_test(self.ctx)) if people is not None else None

    def use_cascade(self) -> bool:
        mode = self.cfg.pipeline
        if mode == "live":
            return False
        if mode == "cascade":
            return True
        k = self.keys()
        return (k["assemblyai"] or k["elevenlabs"]) and (k["cartesia"] or k["elevenlabs"] or k["fish"]
                                                         or k["dashscope"])

    def ready(self) -> bool:
        """Something can hear (a speech-to-text provider is available): else the wake word keeps using GPT-Live."""
        try:
            return self.stt_provider() is not None
        except Exception:  # noqa: BLE001
            log.debug("assistant: no speech-to-text", exc_info=True)
            return False

    def pipeline_reason(self) -> str:
        mode = self.cfg.pipeline
        if mode != "auto":
            return f"assistant.pipeline is {mode}"
        k = self.keys()
        if self.use_cascade():
            return ("auto: " + ("AssemblyAI" if k["assemblyai"] else "ElevenLabs") + " (listening) and "
                    + next(n for n, key in (("Cartesia", "cartesia"), ("ElevenLabs", "elevenlabs"),
                                            ("Fish Audio", "fish"), ("Qwen", "dashscope")) if k[key])
                    + " (voice) keys are set")
        missing = [n for n, ok in (("ASSEMBLYAI_API_KEY or ELEVENLABS_API_KEY", k["assemblyai"] or k["elevenlabs"]),
                                   ("CARTESIA_API_KEY or ELEVENLABS_API_KEY",
                                    k["cartesia"] or k["elevenlabs"] or k["fish"] or k["dashscope"]))
                   if not ok]
        return "auto: GPT-Live until " + " and ".join(missing) + " are set"

    # ------------------------------------------------------------ factories
    @property
    def audio_factory(self) -> Callable[[], Any]:
        return self._audio_factory or self._default_audio

    def _default_audio(self) -> Any:
        """The call audio GPT-Live uses (LittleBot's own ears, barge-in, lip-sync), with the assistant's switches."""
        from littlebot.chatgpt.conversation_audio import conversation_audio  # noqa: PLC0415
        from littlebot.chatgpt.live_audio import BargeInSettings  # noqa: PLC0415

        a = self.ctx.config.audio
        live_cfg = self.ctx.config.chatgpt
        max_vol = float(a.speaker.max_volume)

        def volume() -> float:
            v = self.ctx.settings.get("audio.volume", a.speaker.volume)
            try:
                return max(0.0, min(max_vol, float(v)))
            except (TypeError, ValueError):
                return min(max_vol, float(a.speaker.volume))

        def gain() -> float:
            try:
                return float(self.ctx.settings.get("audio.input_gain", a.microphone.input_gain) or 1.0)
            except (TypeError, ValueError):
                return 1.0

        barge = BargeInSettings.from_config(live_cfg)
        if not self.cfg.barge_in:
            barge = BargeInSettings(mode="off")
        else:
            barge.near_level = float(self.cfg.interrupt_near_level)
            barge.raised_at_their_pitch = bool(self.cfg.interrupt_raised_at_their_pitch)
            barge.own_match = float(self.cfg.interrupt_own_match)
        def prepare(audio: Any) -> None:
            audio.family_only = getattr(self.cfg, "interrupt_voices", "anyone") == "family"
            audio.anybody_stops = getattr(self.cfg, "interrupt_voices", "anyone") == "anyone"
            audio.stop_words_only = self.cfg.interrupt == "stop_word"
            audio.listen_through = self.cfg.interrupt == "words"
            audio.voice_peak_ratio = float(self.cfg.voice_peak_ratio)
            audio.setup_note = self.setup_note()
            audio.paced = True  # voice_out.py keeps a little ahead of the speaker
            # what they said over the voice reaches speech-to-text at once, not at real time (it was 400 ms behind)
            audio.burst_preroll = True

        return conversation_audio(
            self.ctx, getattr(self.ctx.audio, "sound_process", None) or (lambda: None), prepare=prepare,
            failed=self.ears_failed, mic=a.microphone.device, speaker=a.speaker.device, volume=volume, mic_gain=gain,
            half_duplex=live_cfg.live_half_duplex, echo_tail_s=live_cfg.live_echo_tail_ms / 1000,
            voice_level=live_cfg.live_voice_level, barge_in=barge)

    def setup_note(self) -> str:
        """Which of the echo fixes are on, in a few words for the log (scripts/echo_lab.py reads it back)."""
        from littlebot.audio import ec_route  # noqa: PLC0415

        c = self.cfg
        gain = self.ctx.settings.get("audio.input_gain", self.ctx.config.audio.microphone.input_gain)
        return (f"interrupt:{c.interrupt},voices:{getattr(c, 'interrupt_voices', 'anyone')},"
                f"near:{c.interrupt_near_level:g},raised_pitch:"
                f"{'on' if c.interrupt_raised_at_their_pitch else 'off'},match:{c.interrupt_own_match:g},"
                f"limit:{c.voice_peak_ratio:g},copy:{'on' if ec_route.copy_to_mic() else 'off'},gain:{gain}")

    def tts(self) -> Any:
        if self._tts is None:
            if self._tts_factory is not None:
                self._tts = self._tts_factory()
            else:
                from littlebot.assistant.tts import build_tts_chain  # noqa: PLC0415

                self._tts = build_tts_chain(self.ctx)
        return self._tts

    def singer(self) -> Any:
        """The voice that sings (lullabies, nursery rhymes, "happy birthday"): OpenAI's speech model told to sing, the
        only one of LittleBot's voices that can. None without an OpenAI key or with the cloud off: the words are
        then said in the usual voice."""
        if self._singer is None:
            from littlebot.assistant.speech_http import cloud_ok_for, key_reader  # noqa: PLC0415
            from littlebot.assistant.tts import TTSChain  # noqa: PLC0415
            from littlebot.assistant.tts.openai import OpenAITTS  # noqa: PLC0415

            a = self.ctx.config.assistant
            ok = cloud_ok_for(self.ctx)
            voice = OpenAITTS(key=key_reader(self.ctx, "openai_api_key"), cloud_ok=ok, model=a.openai_tts_model,
                              voice=a.openai_tts_voice, instructions=SING_INSTRUCTIONS)
            self._singer = TTSChain([voice], cloud_ok=ok, first_audio_timeout=SING_FIRST_AUDIO_S)
        return self._singer if self._singer.missing() is None else None

    def stt_provider(self) -> Any:
        """Speech-to-text (``stt.STTChain``: the first of ``assistant.stt`` that works; one that fails is rested and
        the next opens), or None when none can be used now."""
        if self._stt_factory is not None:
            return self._stt_factory()
        if self._stt is None or self._stt.missing():  # kept between sessions: it remembers which ones failed lately
            from littlebot.assistant.stt import build_stt  # noqa: PLC0415

            self._stt = build_stt(self.ctx, keyterms=self.keyterms)
        return self._stt

    def keyterms(self) -> list[str]:
        """The words speech-to-text should listen harder for now (assistant/keyterms.py), with the recent turns'."""
        from littlebot.assistant.keyterms import hearing_terms  # noqa: PLC0415

        return hearing_terms(self.ctx, self.history.messages())

    # ------------------------------------------------------------ sessions
    def blocked_reason(self, parent_present: bool = True) -> str | None:
        ctx = self.ctx
        if self._session is not None:
            return "already_running"
        if not parent_present:
            return "parent_not_present"
        if ctx.config.is_offline and not self._local_only():
            return "offline"
        if not ctx.privacy.cloud_enabled and not self._local_only():
            return "cloud_off"
        if not ctx.privacy.microphone_enabled:
            return "mic_off"
        return None

    def _local_only(self) -> bool:
        return False  # the brain needs the cloud (a local model doesn't fit the Pi yet)

    def status(self) -> dict[str, Any]:
        session = self._session
        reason = self.blocked_reason() if session is None else None
        out: dict[str, Any] = {
            "available": True,
            "pipeline": "assistant" if self.use_cascade() else "live",
            "pipeline_setting": self.cfg.pipeline,
            "pipeline_reason": self.pipeline_reason(),
            "keys": self.keys(),  # whether each key is set (never the keys)
            "can_think": self.can_think(),
            "can_start": session is None and reason is None,
            "blocked": reason,
            "blocked_detail": ERRORS.get(reason or ""),
            "active": session is not None,
            "history_turns": len(self.history),
            "last_call": self.last_call,
            "ears_failed": self.ears_failed,  # why the last conversation went without LittleBot's own ears
            "choices": self.choices(),
            "choices_waiting": bool(self._remake and session is not None),  # until the conversation ends
        }
        for name, chain in (("tts", self._tts), ("stt", self._stt)):
            if chain is not None:
                with contextlib.suppress(Exception):
                    out[name] = chain.describe()
        if session is not None:
            out.update(session.snapshot())
        return out

    async def start_session(self, *, parent_present: bool = True, carry: Any = None,
                            source: str = "wake", opening: str = "", question: str = "") -> dict[str, Any]:
        """As GPT-Live's: ``carry`` is what was said with the wake word (dropped by the caller if this fails).
        ``opening``: words LittleBot says first, then it listens (a game started from a button). ``question``: their first
        words, when they were tapped and not said (``ask``)."""
        reason = self.blocked_reason(parent_present)
        if reason:
            return {"ok": False, "error": reason, "detail": ERRORS[reason]}
        if self.ctx.audio is None:
            return {"ok": False, "error": "no_audio", "detail": ERRORS["no_audio"]}
        from littlebot.assistant.session import VoiceSession, lease_for  # noqa: PLC0415

        self._loop = asyncio.get_running_loop()
        session = VoiceSession(self, carry=carry, source=source)
        session.opening = str(opening or "")
        session.question = str(question or "")
        lease = lease_for(self, lambda why: self._end_threadsafe(why))
        if lease is None:
            return {"ok": False, "error": "busy", "detail": ERRORS["busy"]}
        session.lease = lease
        self._session = session
        self._task = self._loop.create_task(self._run(session), name="assistant-session")
        return {"ok": True, **self.status()}

    def play_earcon(self, name: str, *, volume: float | None = None) -> bool:
        """The wake word's "listening" sound through the session's speaker stream: the session started before they
        were heard going on or waiting (wakeword EARLY_START). It leaves the microphone open. False: no session."""
        session = self._session
        if session is None or session.ended:
            return False
        return session.play_sound(name, volume=volume, cue=True)

    async def _run(self, session: Any) -> None:
        try:
            await session.run()
        finally:
            if self._session is session:
                self._session = None
            last = self.last_call = session.summary()
            if self._remake and self._session is None:
                self._remake_services()
        diary = getattr(session, "diary", None)
        if diary is not None and diary.turns:  # each person's memories of this chat, and when they last talked
            from littlebot.assistant import people  # noqa: PLC0415

            self._background(people.keep(self, diary))
        last["handing_over"] = True  # (as in chatgpt/live.py)
        try:
            done = await session.run_handover()
        finally:
            del last["handing_over"]
        if done:
            last["handed_over"] = done

    async def stop_session(self, reason: str = "stopped") -> dict[str, Any]:
        session, task = self._session, self._task
        if session is None or task is None:
            return {"ok": True, **self.status()}
        session.end(reason)
        try:
            await asyncio.wait_for(asyncio.shield(task), 8.0)
        except asyncio.TimeoutError:
            task.cancel()
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                raise  # we were cancelled ourselves
        except Exception:  # noqa: BLE001 - the session's own failure is in its summary
            log.debug("assistant: the session ended with an error", exc_info=True)
        return {"ok": True, **self.status()}

    def _background(self, coro: Any) -> asyncio.Task[Any]:
        """A task the service keeps a reference to until it is done (never garbage-collected mid-run)."""
        task = asyncio.ensure_future(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg_done)
        return task

    def _bg_done(self, task: asyncio.Task[Any]) -> None:
        self._bg.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.warning("assistant: a background job failed (%s)", type(task.exception()).__name__)

    def speak_later(self, text: str) -> None:
        """Say ``text`` through the speaker soon (an announcement a session ended before saying)."""
        loop = self._loop
        if loop is None or loop.is_closed() or not text.strip():
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(lambda: self._background(self._speak_when_free(text)))

    async def _speak_when_free(self, text: str) -> None:
        for _ in range(100):  # the session hands the speaker back first
            if self._session is None:
                break
            await asyncio.sleep(0.1)
        session = self._session
        if session is not None and not session.ended:
            session.announce(text)
        else:
            await self.speak(text)

    def _end_threadsafe(self, reason: str) -> None:
        session, loop = self._session, self._loop
        if session is None or loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(session.end, reason)

    def _on_privacy(self, event: Event) -> None:
        p = self.ctx.privacy
        if not (p.cloud_enabled and p.microphone_enabled):
            self._end_threadsafe("stopped (privacy settings changed)")

    # ------------------------------------------------------------ the dashboard's choices
    def choices(self) -> dict[str, Any]:
        """What listens, compares, thinks and speaks now (the config, with the dashboard's choices in it)."""
        a = self.cfg
        return {"pipeline": a.pipeline, "stt": list(a.stt), "stt_shadow": list(a.stt_shadow),
                "log_words": bool(a.log_words), "tts": list(a.tts), "cartesia_voice": a.cartesia_voice,
                "brain": self.ctx.config.claude.model, "deep_model": a.deep_model}

    def _on_setting(self, event: Event) -> None:
        from littlebot.core.settings import CONFIG_OVERRIDES, LISTENING  # noqa: PLC0415

        if event.get("key") not in CONFIG_OVERRIDES or event.get("key") in LISTENING:
            return
        self._remake = True  # at once, so a status asked right after the change shows it
        loop = self._loop
        if loop is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._choices_changed)

    def _choices_changed(self) -> None:
        if self._remake and self._session is None:
            self._remake_services()
        elif self._remake:
            log.info("assistant: the new choices are used when this conversation ends")

    def _remake_services(self) -> None:
        """Speech-to-text, the voice and the brain made again from the changed choices (the old ones closed),
        and made ready in the background so the next "Hey LittleBot" is as quick as ever."""
        self._remake = False
        old = [c for c in (self._tts, self._stt) if c is not None] + self.brain.forget_models()
        self._tts = self._stt = None
        self._singer = None
        if old:
            self._background(_close_all(old))
        c = self.choices()
        log.info("assistant: new choices: listens with %s%s, thinks with %s, speaks with %s (Cartesia voice %s)",
                 ", ".join(c["stt"]), f" ({' and '.join(c['stt_shadow'])} to compare)" if c["stt_shadow"] else "",
                 c["brain"] or "ChatGPT", ", ".join(c["tts"]), c["cartesia_voice"])
        if self.use_cascade() and self._loop is not None:
            self._preloading = self._background(self.preload())

    async def try_voice(self, voice_id: str, text: str) -> dict[str, Any]:
        """Say ``text`` in Cartesia voice ``voice_id`` through the speaker, to choose a voice: ``{ok, error}``
        (busy: a conversation is on; no_audio; or Cartesia's kind: no_key, cloud_off, auth, quota ...)."""
        if self._session is not None:
            return {"ok": False, "error": "busy"}
        play = getattr(self.ctx.audio, "play_speech", None)
        if play is None:
            return {"ok": False, "error": "no_audio"}
        from littlebot.assistant.tts import cartesia_tts  # noqa: PLC0415

        tts = cartesia_tts(self.ctx, voice=voice_id)
        try:
            chunks = [np.asarray(c, dtype=np.float32) async for c in tts.stream(text)]
        except Exception as e:  # noqa: BLE001 - SpeechError: its kind only
            return {"ok": False, "error": str(getattr(e, "kind", "") or "server_error")}
        finally:
            with contextlib.suppress(Exception):
                await tts.aclose()
        if not chunks:
            return {"ok": False, "error": "bad_audio"}
        await play(np.concatenate(chunks), int(tts.sample_rate), text)
        return {"ok": True, "error": None}

    # ------------------------------------------------------------ a recording from the dashboard (a phone's mic)
    async def transcribe_clip(self, samples: Any, *, wait_s: float = 10.0) -> str:
        """The words in one recording (16 kHz float32 mono), by the same speech-to-text the voice uses. ``""`` when
        nothing was said. Raises SpeechError when no speech-to-text can be used."""
        from littlebot.assistant.speech import SpeechError  # noqa: PLC0415

        stt = self.stt_provider()
        if stt is None:
            raise SpeechError("not_installed")
        heard: list[str] = []
        problems: list[str] = []
        ended = asyncio.Event()

        state = {"open": False, "last": 0.0}  # a turn the recogniser is in the middle of; its last sign of life

        def on_event(event: Any) -> None:
            state["last"] = time.monotonic()
            if event.kind == "end_of_turn":
                if event.text.strip():
                    heard.append(event.text.strip())
                state["open"] = False
                ended.set()
            elif event.kind == "error":
                problems.append(event.detail or "server_error")
                state["open"] = False
                ended.set()
            elif event.kind in ("start_of_turn", "partial", "turn_resumed"):
                state["open"] = True

        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        stream = await stt.open(on_event)
        try:
            step = 1600  # 100 ms
            for i in range(0, len(audio), step):
                await stream.feed(audio[i:i + step])
            for _ in range(5):  # half a second of quiet: the end of the turn
                await stream.feed(np.zeros(step, dtype=np.float32))
            await stream.finish()
            # Done when the words are in and the recogniser has been quiet for a moment (it may end a turn at a
            # pause and still be on the rest); nothing at all after a while: nothing was said.
            t_end = time.monotonic()
            state["last"] = max(state["last"], t_end)
            while time.monotonic() - t_end < wait_s:
                quiet = time.monotonic() - state["last"]
                if problems and not state["open"]:
                    break
                if heard and not state["open"] and quiet >= 0.3:
                    break
                if not heard and not state["open"] and time.monotonic() - t_end >= 2.5:
                    break
                await asyncio.sleep(0.03)
        finally:
            with contextlib.suppress(Exception):
                await stream.aclose()
        if not heard and problems:
            raise SpeechError(problems[0])
        return " ".join(heard)

    # ------------------------------------------------------------ typed chat
    async def ask(self, words: str, *, source: str = "touch") -> dict[str, Any]:
        """Words tapped on the screen (an idea card), taken as if they had been said: in the conversation that is on, or
        in a new one, which then listens for more ("Let's play trivia" needs their answers)."""
        words = " ".join(str(words or "").split())[:200]
        session = self._session
        if words and session is not None and not session.ended:
            session.ask(words)
            return {"ok": True}
        return await self.start_session(parent_present=True, source=source, question=words)

    async def tell(self, words: str) -> None:
        """Said now: in the conversation that is on, else just aloud (an idea card's "say it like this")."""
        session = self._session
        if session is not None and not session.ended:
            session.announce(words)
        else:
            await self.speak(words)

    async def handle_text(self, text: str, *, speak: bool = False, source: str = "dashboard",
                          on_sentence: Callable[[str], Any] | None = None) -> dict[str, Any]:
        """The brain for typed words (the dashboard): ``{reply, tools, error, provider, model, ms}``. ``speak``: also
        said aloud (when no voice session is on). ``on_sentence``: each sentence of the answer as soon as it is
        ready (the dashboard's talk shows and plays the first one while the rest is written)."""

        def tell(sentence: str) -> None:
            if not sentence:
                return
            if on_sentence is not None:
                with contextlib.suppress(Exception):
                    on_sentence(sentence)
            told.append(sentence)
            if to_say is not None:
                to_say.put_nowait(sentence)

        told: list[str] = []
        to_say: asyncio.Queue[str | None] | None = None

        text = " ".join(str(text or "").split())[:2000]
        if not text:
            return {"reply": "", "tools": [], "error": "empty"}
        if self.ctx.config.is_offline:
            return {"reply": "", "tools": [], "error": "offline"}
        if not self.ctx.privacy.cloud_enabled:
            return {"reply": "", "tools": [], "error": "cloud_off"}
        from littlebot.assistant import intents  # noqa: PLC0415
        from littlebot.chatgpt.tools import RobotToolbox  # noqa: PLC0415

        box = RobotToolbox(self.ctx, mode="chat", defer=False)
        screens = getattr(self.ctx, "screens", None)
        card_before = getattr(screens, "current", None)
        aloud = speak and self._session is None
        if aloud or self._watched():
            self._face_them(source)
        to_say = asyncio.Queue() if aloud else None
        if to_say is not None:  # LittleBot says each sentence as it is ready, one after another
            async def say_all(q: asyncio.Queue[str | None] = to_say) -> None:
                while (sentence := await q.get()) is not None:
                    await self.speak(sentence)

            self.hush()  # a newer answer: the one still being said stops
            self._saying = self._background(say_all())
        t0 = self.now()
        hit = intents.match(text)
        done: list[str] = []
        if hit is not None and hit.name in ("volume", "time"):
            reply = await intents.run(hit, box, self.ctx)
            tell(reply)
            out = {"reply": reply, "tools": list(box.calls), "error": None, "provider": "intent", "model": "",
                   "ms": int((self.now() - t0) * 1000)}
        else:
            said: list[str] = []
            res = await self.brain.respond(text, history=self.history.messages(), toolbox=box,
                                           on_sentence=lambda s: (said.append(s.text), tell(s.text)),
                                           extra=[self.history.done_note()])
            reply = " ".join(said)
            done = list(getattr(res, "done", None) or [])
            if res.error and not reply:
                from littlebot.assistant.session import SORRY, SORRY_DEFAULT  # noqa: PLC0415

                reply = SORRY.get(res.error, SORRY_DEFAULT)
                tell(reply)
            out = {"reply": reply, "tools": list(res.tools), "error": res.error, "provider": res.provider,
                   "model": res.model, "ms": int((self.now() - t0) * 1000), "silent": res.silent}
        if reply:
            self.history.add(text, reply, done)
        if to_say is not None:
            if reply and not told:
                to_say.put_nowait(reply)
            to_say.put_nowait(None)
        if reply and self._wants_backup_card(out, box, screens, card_before):
            self._background(self._backup_card(text, reply, box, screens, card_before))
        return out

    def _watched(self) -> bool:
        """Someone is looking at LittleBot's screen on the dashboard ("Show LittleBot's screen")."""
        from littlebot.face.screencast import get_screencast  # noqa: PLC0415

        try:
            return bool(get_screencast(self.ctx).wanted)
        except Exception:  # noqa: BLE001 - a watched face is a nicety: the answer comes all the same
            return False

    def _face_them(self, source: str) -> None:
        """Someone talks to LittleBot through the dashboard and sees or hears it: a sleeping face wakes up for them
        (they can't say "Hey LittleBot" first), and it doesn't fall asleep in the middle of the talk."""
        from littlebot.assistant.events import ASKED  # noqa: PLC0415
        from littlebot.core.state import RobotState  # noqa: PLC0415

        if self.ctx.state.state == RobotState.SLEEPING:
            self.ctx.state.transition(RobotState.IDLE, f"someone talks to it ({source})")
        self.ctx.bus.publish(ASKED, {"source": source}, source=self.name)

    def hush(self) -> bool:
        """Stop saying a dashboard answer (they talked over it, or asked something new). True when one was on."""
        task = getattr(self, "_saying", None)
        self._saying = None
        if task is None or task.done():
            return False
        task.cancel()
        with contextlib.suppress(Exception):
            self.ctx.audio.stop_output()
        return True

    def _wants_backup_card(self, out: dict[str, Any], box: Any, screens: Any, card_before: Any) -> bool:
        """An answer given from the dashboard while no card went up: the voice sessions' backup card (session.py's
        ``_card_missing``), so the screen shows the comparison / the facts here too."""
        if screens is None or not getattr(self.cfg, "card_backup", False) or not hasattr(self.brain, "card_after"):
            return False
        if out.get("error") or out.get("silent") or out.get("provider") == "intent":
            return False
        from littlebot.assistant.agent import QUIET_TOOLS  # noqa: PLC0415

        tools = set(out.get("tools") or [])
        if "change_card" in tools and "change_card" in (getattr(box, "failed", None) or ()):
            tools.discard("change_card")
        return (not tools & (QUIET_TOOLS | {"change_card", "show_on_screen", "end_conversation"})
                and getattr(screens, "current", None) is card_before)

    async def _backup_card(self, question: str, answer: str, box: Any, screens: Any, card_before: Any) -> None:
        showing = ""
        if card_before is not None:
            with contextlib.suppress(Exception):
                showing = str(screens.describe() or "")
        try:
            from littlebot.assistant.agent import card_clearer  # noqa: PLC0415

            shown = await self.brain.card_after(question, answer, box, showing=showing,
                                                still=lambda: getattr(screens, "current", None) is card_before,
                                                clear=card_clearer(self.ctx, card_before))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the answer was given all the same
            log.warning("assistant: the backup card for a dashboard answer failed", exc_info=True)
            return
        if shown:
            log.info("assistant: a backup card for a dashboard answer: %s", shown.split(":")[0])

    # ------------------------------------------------------------ speaking outside a session
    async def speak(self, text: str, *, still: Any = None) -> bool:
        """Say ``text`` with the assistant's voice through the speaker (no session needed). Falls back to the
        robot's own text-to-speech."""
        audio = self.ctx.audio
        if audio is None or not text.strip():
            return False
        play = getattr(audio, "play_speech", None)
        if play is not None and self.ctx.privacy.cloud_enabled and not self.ctx.config.is_offline:
            try:
                from littlebot.assistant.sentences import units_aloud  # noqa: PLC0415

                chunks = [np.asarray(c, dtype=np.float32) async for c in self.tts().stream(units_aloud(text))]
                if still is not None and not still():
                    return False  # something newer replaced it while the voice was being made
                if chunks:
                    return bool(await play(np.concatenate(chunks), int(getattr(self.tts(), "sample_rate", 48000)),
                                           text))
            except Exception as e:  # noqa: BLE001 - the plain voice instead
                log.info("assistant: speaking with the robot's own voice (%s)", getattr(e, "kind", type(e).__name__))
        return bool(await audio.say(text))

    def _on_announce(self, event: Event) -> None:
        text = str(event.get("text") or "").strip()
        card = event.get("card")
        loop = self._loop
        if not text or loop is None or loop.is_closed():
            return
        if event.get("kind") == "alarm":
            self._wake_for_alarm()
        with contextlib.suppress(RuntimeError):
            replace, sound = bool(event.get("replace")), str(event.get("sound") or "")
            loop.call_soon_threadsafe(lambda: self._background(self._announce(text, card, replace, sound)))

    def _wake_for_alarm(self) -> None:
        """An alarm ("wake me at 7") wakes LittleBot up if it was asleep, so its face and card show."""
        from littlebot.core.state import RobotState  # noqa: PLC0415

        with contextlib.suppress(Exception):
            if self.ctx.state.state == RobotState.SLEEPING:
                self.ctx.state.transition(RobotState.IDLE, "alarm")
                log.info("assistant: an alarm woke LittleBot up")

    def _on_game_news(self, event: Event) -> None:
        """An on-screen game's news ("Paper wraps rock: I win!"): its ready words are said in the session, as they
        are (its ``text`` is a note for GPT-Live, which says it in its own call)."""
        session = self._session
        text = str(event.get("say") or event.get("text") or "").strip()
        if session is not None and text and self._loop is not None:
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(session.announce, text)

    def _on_screen_news(self, event: Event) -> None:
        """A card's news during a session: a timer that rang is said ("The egg timer (5 minutes) has just finished");
        the rest (what a recipe card shows) the screen says by itself."""
        session = self._session
        text = str(event.get("text") or "").strip()
        if session is None or not text or "finished" not in text or self._loop is None:
            return
        line = text.split(";")[0].strip().rstrip(".") + "."
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(session.announce, f"Ding! {line}")

    async def _announce(self, text: str, card: Any = None, replace: bool = False, sound: str = "") -> None:
        if isinstance(card, dict) and getattr(self.ctx, "screens", None) is not None:
            with contextlib.suppress(Exception):
                await self.ctx.screens.show(card, source="assistant")
        session = self._session
        if session is not None and not session.ended:
            session.announce(text, now=replace, sound=sound)
            return
        if replace:  # no chat on: the speaker's queue is emptied, and an older line still being made is dropped
            self._said_gen += 1
            gen = self._said_gen
            with contextlib.suppress(Exception):
                self.ctx.audio.stop_output()
            if sound:
                with contextlib.suppress(Exception):
                    await self.ctx.audio.play_sound(sound, wait=False)
            await self.speak(text, still=lambda: self._said_gen == gen)
            return
        if sound:
            with contextlib.suppress(Exception):
                await self.ctx.audio.play_sound(sound, wait=False)
        live = getattr(self.ctx, "live", None)
        if live is not None and _active(live) and hasattr(live, "_to_call"):
            live._to_call("game_news", text)  # GPT-Live says it straight away  # noqa: SLF001
            return
        await self.speak(text)


def _active(svc: Any) -> bool:
    try:
        return bool(svc.status().get("active"))
    except Exception:  # noqa: BLE001
        return False


async def _close_all(things: list[Any]) -> None:
    for thing in things:
        close = getattr(thing, "aclose", None)
        if close is not None:
            with contextlib.suppress(Exception):
                await close()


__all__ = ["AssistantService", "ERRORS", "History"]
