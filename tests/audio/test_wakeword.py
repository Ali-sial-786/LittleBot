"""Wake word ("Hey LittleBot" -> live voice): a fake recogniser on a mock microphone shared with the
real AudioService. No vosk, no model, no hardware, no network."""

from __future__ import annotations

import asyncio
import collections
import logging
import threading
import time
from typing import Any

import numpy as np
import pytest

from littlebot.audio import wakeword
from littlebot.audio.devices import MockInput, MockOutput
from littlebot.audio.errors import AudioDeviceError
from littlebot.audio.stt import MockSTT
from littlebot.audio.tts import MockTTS
from littlebot.audio.wakeword import WakeWordService, build_grammar, match_wake_phrase, normalise_phrase
from littlebot.core.config import WakeConfig
from littlebot.core.events import collect
from littlebot.core.service import ServiceStatus
from littlebot.core.state import RobotState
from littlebot.testing import FakeAudio, make_test_context


# ------------------------------------------------------------------ fakes
class FakeRecognizer:
    """Returns the results queued with ``say`` (one per accept call); counts what it was fed."""

    sample_rate = 16000

    def __init__(self) -> None:
        self.results: collections.deque[dict[str, Any]] = collections.deque()
        self.fed = 0
        self.resets = 0
        self.lock = threading.Lock()
        self.partial_text = ""  # the words so far (VoskKeywordRecognizer.partial)
        self.partial_conf = 1.0  # how sure it is of them when asked to decide now (VoskKeywordRecognizer.finish)

    def say(self, text: str, conf: float = 1.0, *, wake_ended_ago: float | None = None, wake_words: int = 3) -> None:
        """``wake_ended_ago``: give word times like Vosk (seconds since the first sample it was fed), with the
        first ``wake_words`` words ending that long before the audio fed so far ends."""
        with self.lock:
            result: dict[str, Any] = {"text": text, "result": [{"word": w, "conf": conf} for w in text.split()]}
            if wake_ended_ago is not None:
                result["wake_ended_ago"] = (wake_ended_ago, wake_words)
            self.results.append(result)

    def accept(self, pcm16: bytes) -> dict[str, Any] | None:
        with self.lock:
            self.fed += len(pcm16) // 2
            if not self.results:
                return None
            result = self.results.popleft()
            timing = result.pop("wake_ended_ago", None)
            if timing is not None:
                ago, n = timing
                end = self.fed / self.sample_rate - ago
                for i, w in enumerate(result["result"]):
                    w["start"], w["end"] = max(0.0, end - 0.3 * (n - i)), end + 0.2 * max(0, i - n + 1)
            return result

    def reset(self) -> None:
        self.resets += 1

    def partial(self) -> str:
        return self.partial_text

    def finish(self) -> dict[str, Any] | None:
        with self.lock:
            text, self.partial_text = self.partial_text, ""
            return {"text": text, "result": [{"word": w, "conf": self.partial_conf} for w in text.split()]}


class ExclusiveMic(MockInput):
    """Like a USB microphone's ALSA hw device: a second open() while open fails."""

    def __init__(self) -> None:
        super().__init__(chunk_seconds=0.02)
        self.conflicts = 0
        self.lock = threading.Lock()
        self.openers: list[str] = []

    def open(self) -> None:
        with self.lock:
            if self._open:
                self.conflicts += 1
                raise AudioDeviceError("Device or resource busy")
            super().open()
            self.openers.append(threading.current_thread().name)


class FakeLive:
    """Enough of LiveVoiceService; like the real one it borrows the audio devices while active."""

    def __init__(self, ctx: Any, *, error: str | None = None, connect: bool = True,
                 take_mic_after: float = 0.0) -> None:
        self.ctx = ctx
        self.error = error
        self.connect = connect
        self.take_mic_after = take_mic_after  # the real call borrows the devices at once; a slow start waits
        self.calls: list[bool] = []
        self.carries: list[Any] = []  # what the wake word carried into each call
        self.active = False
        self.phase: str | None = None
        self.last_call: dict[str, Any] | None = None
        self.heard_user = True  # the person said something in the call
        self.video: str | None = None  # what they asked about a paused video: resume | stop
        self.stopped: list[str] = []
        self._task: asyncio.Task[Any] | None = None

    def status(self) -> dict[str, Any]:
        return {"active": self.active, "phase": self.phase, "last_call": self.last_call,
                "heard_user": self.heard_user}

    async def stop_session(self, reason: str = "stopped by parent") -> dict[str, Any]:
        self.stopped.append(reason)
        await self.end()
        return {"ok": True}

    async def start_session(self, *, parent_present: bool, carry: Any = None) -> dict[str, Any]:
        self.calls.append(parent_present)
        self.carries.append(carry)
        if self.error:
            return {"ok": False, "error": self.error, "detail": "Sign in with ChatGPT first."}
        self.active, self.phase = True, "connecting"
        self._task = asyncio.get_running_loop().create_task(self._run())
        return {"ok": True}

    async def _run(self) -> None:
        audio = self.ctx.audio
        if self.take_mic_after:
            await asyncio.sleep(self.take_mic_after)
        await audio.suspend("live voice")
        await asyncio.sleep(0.05)
        if self.connect:
            self.phase = "listening"
            return
        audio.resume("live voice")
        self.active, self.phase = False, None
        self.last_call = {"connected": False, "error": "Could not connect to ChatGPT live voice."}

    async def end(self) -> None:
        if self.active:
            self.ctx.audio.resume("live voice")
            self.last_call = {"connected": True, "heard_user": self.heard_user, "video": self.video}
        self.active, self.phase = False, None


async def until(pred, timeout: float = 4.0, what: str = "") -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what or pred}")
        await asyncio.sleep(0.02)


# ------------------------------------------------------------------ fixtures
# These tests use "hey bot" for a two-word phrase (no longer a default one, see WakeConfig.phrases).
WITH_HEY_BOT = ["hey little bot", "hey littlebot", "hey lil bot", "hey bot", "lil bot", "little bot"]


@pytest.fixture
async def rig():
    """Real AudioService (mock speaker, exclusive mock mic) + WakeWordService with a fake recogniser."""
    made: list[Any] = []

    async def _make(*, error: str | None = None, connect: bool = True, start_wake: bool = True, mic: Any = None,
                    out: Any = None, **cfg: Any):
        cfg.setdefault("wake", {})
        cfg["wake"] = {"cooldown_seconds": 0.3, "phrases": WITH_HEY_BOT, **cfg["wake"]}
        ctx = make_test_context(fakes=False, **cfg)
        from littlebot.audio.service import AudioService

        mic = mic or ExclusiveMic()
        out = out or MockOutput(time_scale=0.0)
        audio = AudioService(ctx, output=out, input=mic, tts=MockTTS(), stt=MockSTT())
        ctx.audio = audio
        live = FakeLive(ctx, error=error, connect=connect)
        ctx.live = live
        rec = FakeRecognizer()
        wake = WakeWordService(ctx, recognizer_factory=lambda _rate: rec, allow_simulated_mic=True)
        ctx.wake = wake
        await audio.start()
        if start_wake:
            await wake.start()
        r = type("Rig", (), dict(ctx=ctx, audio=audio, mic=mic, out=out, live=live, rec=rec, wake=wake))
        made.append(r)
        return r

    yield _make
    for r in made:
        await r.wake.stop()
        await r.live.end()
        await r.audio.stop()
        r.ctx.db.close()


def _sounds(out: MockOutput) -> list[str]:
    return [p.label for p in out.played]


async def _listening(r: Any) -> None:
    await until(lambda: r.wake.status()["listening"] and r.mic.is_open, what="wake word listening")


async def _not_listening(r: Any, paused: str | None = None) -> None:
    await until(lambda: not r.wake.status()["listening"] and not r.mic.is_open, what="wake word paused")
    if paused is not None:
        await until(lambda: r.wake.status()["paused"] == paused, what=f"paused={paused}")


# ------------------------------------------------------------------ pure helpers
@pytest.mark.parametrize("raw,norm", [
    ("Hey LittleBot!", "hey little bot"), ("hey littlebot", "hey little bot"), ("HEY, Little  Bot.", "hey little bot"),
    ("Hey Bot", "hey bot"), ("Hey LilBot", "hey lil bot"), ("hey lil' bot", "hey lil' bot"), ("", ""),
])
def test_normalise_phrase(raw, norm):
    assert normalise_phrase(raw) == norm


def test_build_grammar_dedupes_drops_unknown_words_and_adds_distractors():
    known = {"hey", "little", "bot", "look", "robot", "bob"}
    grammar, usable, dropped = build_grammar(["hey little bot", "hey LittleBot", "hey bot", "hey zorblax"],
                                             known=lambda w: w in known)
    assert usable == [("hey little bot", ("hey", "little", "bot")), ("hey bot", ("hey", "bot"))]
    assert dropped == ["hey zorblax"]
    assert grammar[:2] == ["hey little bot", "hey bot"] and grammar[-1] == "[unk]"
    assert {"look", "robot", "bob"} <= set(grammar) and "zorblax" not in grammar
    assert set(grammar) - {"hey little bot", "hey bot", "[unk]"} <= known  # only words the model knows
    plain, _, _ = build_grammar(["hey bot"], distractors=False)
    assert plain == ["hey bot", "[unk]"]


def _res(*words, conf=1.0):
    return {"text": " ".join(words), "result": [{"word": w, "conf": conf} for w in words]}


def test_match_wake_phrase():
    _, phrases, _ = build_grammar(["hey little bot", "hey bot"], distractors=False)
    assert match_wake_phrase(_res("hey", "little", "bot"), phrases) == "hey little bot"
    assert match_wake_phrase(_res("hey", "bot"), phrases) == "hey bot"
    assert match_wake_phrase(_res("[unk]", "hey", "little", "bot", "[unk]"), phrases) == "hey little bot"
    assert match_wake_phrase(_res("hey", "[unk]", "bot"), phrases) is None  # words must be consecutive
    assert match_wake_phrase(_res("little", "bot"), phrases) is None
    assert match_wake_phrase(_res("hey"), phrases) is None
    assert match_wake_phrase(_res("bot", "hey"), phrases) is None
    assert match_wake_phrase(_res("hey", "bot", conf=0.4), phrases, 0.5) is None
    assert match_wake_phrase(_res("hey", "bot", conf=0.6), phrases, 0.5) == "hey bot"
    assert match_wake_phrase({"text": "hey little bot"}, phrases) == "hey little bot"  # no word details
    assert match_wake_phrase({}, phrases) is None


# ------------------------------------------------------------------ detection
async def test_wake_phrase_plays_earcon_and_starts_live_voice_once(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig()
    await _listening(r)
    events = collect(r.ctx.bus, ["audio.wake_word", "state.changed"])
    r.rec.say("hey little bot")
    await until(lambda: r.live.calls, what="live voice started")
    assert r.live.calls == [True]  # parent_present=True: the parent turned the wake word on
    assert "sound:listen" in _sounds(r.out)
    assert "sound:uhoh" not in _sounds(r.out)
    assert r.ctx.state.state == RobotState.LISTENING
    assert [e.data for e in events if e.topic == "audio.wake_word"] == [{"phrase": "hey little bot"}]
    assert any(e.data.get("new") == "LISTENING" and e.data.get("reason") == "wake word" for e in events)
    assert "wake word heard (phrase=hey little bot)" in caplog.text
    # live voice borrows the microphone: the wake word lets go of it and hears nothing meanwhile
    await _not_listening(r)
    assert r.audio.suspended == "live voice"
    r.rec.say("hey bot")
    await asyncio.sleep(0.6)
    assert r.live.calls == [True] and r.wake.triggers == 1
    assert r.mic.conflicts == 0
    st = r.wake.status()
    assert st["last_heard"]["phrase"] == "hey little bot" and st["last_heard"]["result"] in ("started", "connected")
    assert st["paused"] in ("live_voice", "mic_in_use", "cooldown")


async def test_listening_again_after_the_live_call(rig):
    r = await rig()
    await _listening(r)
    r.rec.say("hey bot")
    await until(lambda: r.live.calls and r.audio.suspended)
    await _not_listening(r)
    await r.live.end()
    await _listening(r)
    assert r.mic.conflicts == 0


async def test_a_wake_phrase_heard_but_not_sure_enough_is_logged(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig()
    await _listening(r)
    r.rec.say("hey bot", conf=0.3)
    await until(lambda: "not sure enough" in caplog.text, what="the unsure line")
    assert ("wake word: heard 'hey bot' but not sure enough (word confidence 0.30, wake.min_confidence 0.35)"
            in caplog.text)
    assert r.live.calls == []


async def test_hey_little_bot_heard_as_something_else_is_logged(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig()
    await _listening(r)
    r.rec.say("so a little but here")
    await until(lambda: "no wake phrase" in caplog.text, what="the near-miss line")
    assert "wake word: no wake phrase in 'a little but' (word confidence 1.00/1.00/1.00)" in caplog.text
    r.rec.say("what time is it")  # nothing like it: not logged
    await asyncio.sleep(0.3)
    assert caplog.text.count("no wake phrase") == 1 and r.live.calls == []


async def test_a_microphone_giving_only_silence_is_logged(rig, caplog, monkeypatch):
    from littlebot.audio import wakeword

    monkeypatch.setattr(wakeword, "SILENT_NOTE_SECONDS", 0.3)
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig()
    await _listening(r)
    await asyncio.sleep(0.5)
    assert "has given only silence" not in caplog.text  # the mock microphone's noise floor: a real room
    r.mic.set_level(0.0)
    await until(lambda: "has given only silence for" in caplog.text, what="the silence line")


async def test_live_voice_blocked_plays_uhoh_and_does_not_loop(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig(error="not_signed_in")
    await _listening(r)
    r.rec.say("hey little bot")
    await until(lambda: "sound:uhoh" in _sounds(r.out), what="uhoh")
    assert _sounds(r.out).index("sound:listen") < _sounds(r.out).index("sound:uhoh")
    assert r.live.calls == [True]
    assert "live voice could not start (not_signed_in" in caplog.text
    await until(lambda: r.ctx.state.state == RobotState.IDLE, what="state back to idle")
    st = r.wake.status()
    assert st["last_heard"]["result"] == "blocked" and st["last_heard"]["error"] == "not_signed_in"
    await _listening(r)  # back after the cooldown, but no new attempt without a new phrase
    await asyncio.sleep(0.5)
    assert r.live.calls == [True] and r.wake.triggers == 1


async def test_failed_connect_plays_uhoh(rig):
    r = await rig(connect=False)
    await _listening(r)
    r.rec.say("hey bot")
    await until(lambda: "sound:uhoh" in _sounds(r.out), what="uhoh after a failed connect")
    assert r.wake.status()["last_heard"]["result"] == "failed"
    await _listening(r)


class Unwell:
    """``ctx.health``: something is wrong with LittleBot (littlebot/core/health.py)."""

    def __init__(self, why: str) -> None:
        self.why = why

    def excuse(self) -> str:
        if self.why == "broken":
            raise RuntimeError("no idea")
        return self.why


@pytest.mark.parametrize("how", [{"error": "not_signed_in"}, {"connect": False}])
async def test_it_says_why_it_can_not_talk(rig, how):
    r = await rig(**how)
    r.ctx.health = Unwell("I'm not connected to the internet right now.")
    await _listening(r)
    r.rec.say("hey little bot")
    await until(lambda: any(s.startswith("speech:") for s in _sounds(r.out)), what="the reason, spoken")
    said = [s for s in _sounds(r.out) if s.startswith("speech:")]
    assert _sounds(r.out)[-2] == "sound:uhoh" and "internet" in said[0]
    await _listening(r)
    r.rec.say("hey little bot")  # again at once: the sound will do
    await until(lambda: _sounds(r.out).count("sound:uhoh") == 2, what="uhoh again")
    await _listening(r)
    assert len([s for s in _sounds(r.out) if s.startswith("speech:")]) == 1


@pytest.mark.parametrize("why", ["", "broken"])
async def test_without_a_known_reason_the_sound_has_to_do(rig, why):
    r = await rig(error="not_signed_in")
    r.ctx.health = Unwell(why)
    await _listening(r)
    r.rec.say("hey little bot")
    await until(lambda: "sound:uhoh" in _sounds(r.out), what="uhoh")
    await _listening(r)
    assert not any(s.startswith("speech:") for s in _sounds(r.out))


async def test_log_says_why_the_earcon_was_not_heard(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig()
    r.out.fail_on_open = True  # the USB speaker is gone
    await _listening(r)
    r.rec.say("hey bot")
    await until(lambda: r.live.calls, what="live voice started anyway")
    assert "wake word: earcon 'listen' not played (simulated speaker, volume 50%, speaker unavailable: " \
           "simulated: speaker missing; see the audio log)" in caplog.text
    assert "wake word: starting live voice" in caplog.text and "wake word: live voice started" in caplog.text
    await until(lambda: "wake word: live voice connected" in caplog.text, what="connected logged")
    await r.live.end()
    await _listening(r)
    assert "wake word: listening again" in caplog.text
    # volume 0: it "played", and the log says nothing could be heard
    q = await rig()
    q.audio.set_volume(0.0)
    await _listening(q)
    q.rec.say("hey bot")
    await until(lambda: q.live.calls, what="live voice started")
    assert "earcon 'listen' played (simulated speaker, volume 0%, speaker simulated: simulated speaker (nothing is " \
           "heard): the volume is 0, so nothing was heard)" in caplog.text


async def test_log_says_when_the_microphone_works_again(rig, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    monkeypatch.setattr(wakeword, "RETRY_SECONDS", 0.05)
    r = await rig(start_wake=False)
    real_open, fails = r.mic.open, [1, 2]

    def flaky_open() -> None:
        if fails:
            fails.pop()
            raise AudioDeviceError("Device or resource busy")
        real_open()

    r.mic.open = flaky_open
    await r.wake.start()
    await _listening(r)
    assert caplog.text.count("could not open the microphone") == 1  # only the first failure is a warning
    assert "wake word: the microphone works again (after 2 tries)" in caplog.text


async def test_a_stuck_speaker_never_holds_up_live_voice(rig, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    monkeypatch.setattr(wakeword, "EARCON_TIMEOUT", 0.2)
    r = await rig(wake={"sound": "chime"})  # 1.35 s, played in real time: "stuck" for longer than the timeout
    r.out.time_scale = 1.0
    await _listening(r)
    r.rec.say("hey bot")
    await until(lambda: r.live.calls, timeout=1.0, what="live voice started without waiting for the speaker")
    assert "earcon 'chime' not played within 0 s (the speaker seems stuck); going on" in caplog.text
    await until(lambda: "wake word: live voice connected" in caplog.text, what="connected")
    await r.live.end()
    await _listening(r)


async def test_debounce_no_retrigger_within_cooldown(rig):
    r = await rig(error="cloud_off", wake={"cooldown_seconds": 1.5})
    await _listening(r)
    r.rec.say("hey bot")
    await until(lambda: r.live.calls)
    r.rec.say("hey bot")  # straight away again
    await asyncio.sleep(0.8)
    assert r.live.calls == [True] and r.wake.status()["paused"] == "cooldown"
    await _listening(r)  # after the cooldown it listens again; the queued result is long gone or ignored
    r.rec.results.clear()
    r.rec.say("hey little bot")
    await until(lambda: len(r.live.calls) == 2)


async def test_other_words_and_low_confidence_do_not_trigger(rig):
    r = await rig(wake={"min_confidence": 0.7})
    await _listening(r)
    for text, conf in (("hey look", 1.0), ("little boat", 1.0), ("hey [unk] bot", 1.0), ("hey bot", 0.5),
                       ("lil bot", 0.6)):
        r.rec.say(text, conf)
    await until(lambda: not r.rec.results, what="results consumed")
    await asyncio.sleep(0.2)
    assert r.live.calls == [] and r.wake.triggers == 0 and r.wake.status()["listening"]


async def test_lil_bot_without_its_hey_wakes_it_when_sure(rig):
    # on the robot the "hey" of "hey lil bot" was sometimes not heard: "lil bot" at 0.83 / 1.00 (2026-10-29)
    r = await rig()
    await _listening(r)
    r.rec.say("lil bot", 0.83)
    await until(lambda: r.live.calls, what="the call")


# ------------------------------------------------------------------ carrying what was said into the call
def test_wake_phrase_end_uses_the_recognisers_word_times():
    words = ("hey", "little", "bot")
    timed = {"text": "hey little bot what [unk]", "result": [
        {"word": "hey", "start": 0.0, "end": 1.05, "conf": 1.0}, {"word": "little", "start": 1.05, "end": 1.38},
        {"word": "bot", "start": 1.38, "end": 1.8}, {"word": "what", "start": 1.89, "end": 2.19},
        {"word": "[unk]", "start": 2.31, "end": 2.9}]}
    assert wakeword.wake_phrase_end(timed, words) == (1.8, 2)
    assert wakeword.wake_phrase_end({"text": "look hey little bot", "result": [
        {"word": "look", "end": 0.4}, {"word": "hey", "end": 0.7}, {"word": "little", "end": 0.9},
        {"word": "bot", "end": 1.2}]}, words) == (1.2, 0)
    assert wakeword.wake_phrase_end(_res("hey", "little", "bot", "now"), words) == (None, 1)  # no word times
    assert wakeword.wake_phrase_end({"text": "hey little bot"}, words) == (None, 0)
    assert wakeword.wake_phrase_end(_res("hey", "little", "bot", conf=0.3), words, 0.5) == (None, 0)


def test_how_long_the_wake_phrase_took():
    """That much of what was heard before it was recognised is their voice (and what came before may be somebody else's)."""
    words = ("hey", "little", "bot")

    def took(*times: tuple[str, float, float]) -> float | None:
        items = [{"word": w, "start": a, "end": b} for w, a, b in times]
        return wakeword.wake_phrase_seconds({"text": " ".join(w for w, _, _ in times), "result": items}, words)

    said = (("hey", 2.0, 2.2), ("little", 2.2, 2.5), ("bot", 2.5, 2.8))
    assert took(*said) == pytest.approx(0.8)
    assert took(("look", 0.0, 2.0), *said, ("what", 2.9, 3.1)) == pytest.approx(0.8)
    # the silence before the first word of a sentence is counted into it
    assert took(("hey", 0.0, 2.2), *said[1:]) == pytest.approx(0.9)
    assert took(*said[:2]) is None and took() is None  # not said
    assert wakeword.wake_phrase_seconds(_res("hey", "little", "bot"), words) is None  # no word times


def test_preroll_keeps_only_the_sentence_being_recognised():
    from littlebot.audio.carry import PreRoll

    pre = PreRoll(10, max_seconds=1.0, keep_seconds=0.3)  # 10 samples a second: easy numbers
    at = 0
    for i in range(15):  # 1.5 s in 0.1 s blocks: only the last second (and a block) stays
        pre.add(at, np.full(1, i, dtype=np.float32))
        at += 1
    assert 1.0 <= pre.seconds <= 1.1 and float(pre.since(None)[-1][0]) == 14
    assert [float(b[0]) for b in pre.since(12)] == [12, 13, 14]  # from sample 12 on
    pre.decided()  # the recogniser decided: no wake phrase in it
    assert pre.seconds <= 0.4
    pre.clear()
    assert pre.since(None) == []


def test_the_end_of_the_wake_phrase_in_the_carry_is_not_going_on_talking():
    # On the robot (2026-10-31) the carry started inside "bot": ~0.3 s more of it, louder than a pause, took a bare
    # "hey little bot" for going on talking, and no earcon played.
    from littlebot.audio.carry import TAIL_SECONDS, SpeechCarry

    c = SpeechCarry(16000, quiet_level=0.01)
    c.add(np.full(int(TAIL_SECONDS * 16000), 0.1, dtype=np.float32))  # the rest of "bot"
    c.add(np.zeros(3200, dtype=np.float32))
    assert c.speech_seconds == pytest.approx(TAIL_SECONDS) and c.talk_seconds == 0.0
    c.add(np.full(1600, 0.1, dtype=np.float32))  # then the question
    assert c.talk_seconds == pytest.approx(0.1)
    c.seal("the assistant took the microphone")
    c.heard(0.1, 0.2)  # what the assistant's microphone heard after it (wakeword EARLY_START)
    c.heard(0.001, 0.1)
    assert c.talk_seconds == pytest.approx(0.3) and c.quiet_s == pytest.approx(0.1) and c.seconds < 0.7
    c.drop("over")
    c.heard(0.1, 1.0)
    assert c.talk_seconds == pytest.approx(0.3)  # nothing once dropped


def test_speech_carry_is_handed_over_once_and_dropping_forgets_it():
    from littlebot.audio.carry import SpeechCarry

    c = SpeechCarry(16000, quiet_level=0.01)
    assert c.add(np.full(1600, 0.1, dtype=np.float32)) and c.quiet_s == 0.0
    assert c.add(np.zeros(3200, dtype=np.float32)) and c.quiet_s == pytest.approx(0.2)
    assert c.seconds == pytest.approx(0.3) and c.speech_seconds == pytest.approx(0.1)
    c.seal("live voice took the microphone")
    assert not c.add(np.ones(10, dtype=np.float32)) and c.seconds == pytest.approx(0.3)  # nothing after sealing
    assert len(c.take()) == 4800 and len(c.take()) == 0  # once
    d = SpeechCarry(16000)
    d.add(np.ones(100, dtype=np.float32))
    d.drop("live voice could not start")
    assert d.dropped and len(d.take()) == 0 and not d.add(np.ones(10, dtype=np.float32))


def test_the_wake_phrase_is_the_moment_of_their_voice():
    """Speech-to-text hears the end of it, the ears learn the voice from all of it (littlebot/audio/ears/follow.py)."""
    from littlebot.audio.carry import MOMENT_SECONDS, PHRASE_KEEP_SECONDS, SpeechCarry

    before = np.arange(3 * 16000, dtype=np.float32)  # 3 s, the last of it is "Hey LittleBot"
    for seconds, kept in ((0.9, 0.9), (0.2, PHRASE_KEEP_SECONDS), (5.0, MOMENT_SECONDS)):
        c = SpeechCarry(16000)
        assert not len(c.moment())
        c.keep_phrase([before[:20000], before[20000:]], seconds)
        assert np.array_equal(c.moment(), before[-int(kept * 16000):])
        assert np.array_equal(c.take_phrase(), before[-int(PHRASE_KEEP_SECONDS * 16000):])
        c.moment()[:] = 0.0  # (a copy)
        assert len(c.moment()) and c.moment()[-1] == before[-1]
        c.drop("over")
        assert not len(c.moment())
        c.keep_phrase([before], seconds)
        assert not len(c.moment())  # nothing once dropped


@pytest.mark.parametrize("rate", [16000, 48000])
def test_a_wake_word_that_cant_tell_how_long_it_took(rate: int):
    """The pause before "Hey LittleBot" says where it begins: what somebody else said just before isn't their voice."""
    from littlebot.audio.carry import SpeechCarry

    t = np.arange(rate) / rate
    others, them = (0.2 * np.sin(2 * np.pi * hz * t).astype(np.float32) for hz in (300, 700))
    said = np.concatenate([others, np.zeros(rate // 5, dtype=np.float32), them[:int(0.7 * rate)]])
    c = SpeechCarry(rate)
    c.keep_phrase([said[:rate], said[rate:]], None)
    assert len(c.moment()) / rate == pytest.approx(0.75, abs=0.05)
    assert np.array_equal(c.moment(), said[-len(c.moment()):])
    c.keep_phrase([others], None)  # no pause: as much as "Hey LittleBot" takes at most
    assert len(c.moment()) / rate == pytest.approx(0.9, abs=0.01)
    c.keep_phrase([them[:rate // 2]], None)
    assert len(c.moment()) == rate // 2  # all there is


def test_what_was_taken_can_be_put_back_without_the_others():
    from littlebot.audio.carry import SpeechCarry

    c = SpeechCarry(16000)
    c.add(np.ones(4800, dtype=np.float32))
    c.seal("the assistant took the microphone")
    x = c.take()
    assert len(x) == 4800 and not len(c.take())
    x[:1600] = 0.0  # somebody else's words
    c.put_back(x)
    assert np.array_equal(c.take(), x) and not len(c.take())
    c.put_back(x[:0])
    assert not len(c.take())
    c.drop("over")
    c.put_back(x)
    assert not len(c.take())


async def test_said_in_one_breath_no_earcon_and_what_followed_goes_to_live_voice(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig()
    await _listening(r)
    await until(lambda: r.rec.fed >= 1.5 * 16000, what="1.5 s heard")  # some audio before the sentence: not carried
    r.rec.say("hey little bot what is the weather", wake_ended_ago=0.6)
    await until(lambda: r.live.calls, what="live voice started")
    carry = r.live.carries[0]
    await until(lambda: not carry.is_open, what="the microphone handed over")
    assert "sound:listen" not in _sounds(r.out)  # they asked already: no earcon
    assert "wake word: no earcon, they kept talking" in caplog.text
    assert carry.kept_talking and carry.phrase == "hey little bot" and carry.state == "sealed"
    # from where the wake phrase ended (0.6 s before the result, the recogniser's step earlier), to the hand-over
    assert 0.6 <= carry.lead_s <= 0.6 + wakeword.WAKE_CUT_MARGIN + 0.15
    assert carry.seconds >= carry.lead_s and carry.why == "live voice took the microphone"
    assert "wake word: kept" in caplog.text and "ms after the wake phrase" in caplog.text
    await _not_listening(r)
    assert r.audio.suspended == "live voice" and r.mic.conflicts == 0


async def test_only_the_wake_phrase_plays_the_earcon_and_still_carries(rig):
    r = await rig()
    await _listening(r)
    await until(lambda: r.rec.fed >= 16000, what="1 s heard")
    r.rec.say("hey little bot", wake_ended_ago=0.5)  # then a pause: they wait for the sound
    await until(lambda: r.live.calls, what="live voice started")
    carry = r.live.carries[0]
    assert "sound:listen" in _sounds(r.out) and not carry.kept_talking
    await until(lambda: not carry.is_open, what="the microphone handed over")
    assert carry.state == "sealed" and carry.lead_s <= 0.5 + wakeword.WAKE_CUT_MARGIN + 0.15
    # the wake phrase too, for the assistant's speech-to-text (memory only, once, dropped with the rest)
    assert carry.take_phrase().size > 0 and carry.take_phrase().size == 0
    carry.keep_phrase([np.ones(160, dtype=np.float32)])
    carry.drop("test")
    assert carry.take_phrase().size == 0


def _finish_early(r: Any, conf: float = 1.0) -> list[str]:
    """Give the fake recogniser ``finish`` (VoskKeywordRecognizer's result forced out): returns the words so far
    it was asked for, as the result."""
    asked: list[str] = []

    def finish() -> dict[str, Any]:
        text, r.rec.partial_text = r.rec.partial_text, ""
        asked.append(text)
        return {"text": text, "result": [{"word": w, "conf": conf} for w in text.split()]}

    r.rec.finish = finish
    return asked


async def test_heard_before_the_sentence_ended_and_they_go_on_no_earcon(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig()
    await _listening(r)
    asked = _finish_early(r)
    r.mic.set_level(0.1)  # they go on with their question
    r.rec.partial_text = "hey little bot"  # no final result: the sentence goes on
    await until(lambda: r.live.calls, what="live voice started")
    assert asked == ["hey little bot"]
    assert "wake word heard (phrase=hey little bot, before the sentence ended)" in caplog.text
    assert "sound:listen" not in _sounds(r.out) and r.live.carries[0].kept_talking
    assert "wake word: no earcon, they kept talking" in caplog.text


async def test_heard_before_the_sentence_ended_then_quiet_plays_the_earcon(rig):
    r = await rig()
    await _listening(r)
    _finish_early(r)
    r.rec.partial_text = "hey little bot"  # then quiet: they wait for the sound
    t0 = time.monotonic()
    await until(lambda: r.live.calls, what="live voice started")
    assert "sound:listen" in _sounds(r.out) and not r.live.carries[0].kept_talking
    assert time.monotonic() - t0 >= wakeword.EARCON_QUIET_SECONDS - 0.1


async def test_early_only_for_a_wake_phrase_and_still_word_confidence_decides(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig()
    await _listening(r)
    asked = _finish_early(r, conf=0.1)
    r.rec.partial_text = "just a little bit"
    await asyncio.sleep(0.3)
    assert asked == []  # not a wake phrase: the sentence goes on
    r.rec.partial_text = "hey little bot"
    await until(lambda: asked, what="decided early")
    await asyncio.sleep(0.3)
    assert not r.live.calls and "heard 'hey little bot' but not sure enough" in caplog.text
    r.ctx.config.wake.early = False
    r.rec.partial_text = "hey little bot"
    await asyncio.sleep(0.3)
    assert asked == ["hey little bot"]  # switched off: only final results


async def test_bot_alone_wakes_only_first_sure_and_without_music(rig, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig(wake={"phrases": ["hey little bot", "hey bot", "bot"]})
    await _listening(r)
    r.rec.say("did you see the bot")  # in the middle of a sentence
    await until(lambda: "'bot' ignored (not the first word heard)" in caplog.text, what="the mid-sentence line")
    r.ctx.vision = type("V", (), {"face_seen_within": staticmethod(lambda _s: True)})()
    r.rec.say("bot i wanted that", conf=0.6)  # "But I wanted that": an unsure "bot"; a face doesn't make up for it
    await until(lambda: "'bot' ignored (word confidence 0.60 below" in caplog.text, what="the unsure line")
    import littlebot.skills.spotify as spotify

    monkeypatch.setattr(spotify, "get_spotify", lambda _ctx: type("S", (), {"playing": lambda self: True})())
    r.rec.say("bot what time is it")
    await until(lambda: "'bot' ignored (music is playing)" in caplog.text, what="the music line")
    assert r.live.calls == [] and r.wake.short_ignored == 3
    monkeypatch.setattr(spotify, "get_spotify", lambda _ctx: None)
    r.rec.say("bot what time is it", conf=0.8)
    await until(lambda: r.live.calls, what="live voice started")
    assert "wake word heard (phrase=bot)" in caplog.text


async def test_bot_alone_is_decided_early_only_as_the_first_word(rig):
    r = await rig(wake={"phrases": ["hey little bot", "bot"]})
    await _listening(r)
    asked = _finish_early(r)
    r.rec.partial_text = "did you see the bot"
    await asyncio.sleep(0.3)
    assert asked == []  # the sentence goes on
    r.rec.partial_text = "bot"
    await until(lambda: r.live.calls, what="live voice started")
    assert asked == ["bot"]


def test_bot_and_hey_bot_are_default_wake_phrases():
    _, usable, _ = build_grammar(WakeConfig().phrases)
    assert {"lil bot", "hey lil bot", "hey bot", "bot"} <= {p for p, _ in usable}
    assert normalise_phrase("Lilbot") == "lil bot" and normalise_phrase("hey lilbot") == "hey lil bot"


async def test_a_call_already_listening_gets_the_microphone_at_once(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig()
    await _listening(r)
    r.mic.set_level(0.1)  # still talking: otherwise the hand-over waits for their next pause
    start = r.live.start_session

    async def listening_start(**kw: Any) -> dict[str, Any]:
        kw["carry"].taker_listens = True  # the assistant's call audio opened beside the wake word
        return await start(**kw)

    r.live.start_session = listening_start
    r.rec.say("hey little bot what is the weather", wake_ended_ago=0.6)
    await until(lambda: r.live.carries and not r.live.carries[0].is_open, what="the microphone handed over")
    await until(lambda: "at once (the call's microphone was open already)" in caplog.text, what="how it was handed over")


async def test_without_word_times_the_whole_sentence_is_carried(rig):
    r = await rig()
    await _listening(r)
    r.rec.say("hey look")  # a sentence without the wake phrase: forgotten when the recogniser decides
    await until(lambda: not r.rec.results, what="decided")
    await asyncio.sleep(0.4)
    r.rec.say("hey little bot")  # no word times (some recognisers): the sentence so far, wake phrase and all
    await until(lambda: r.live.calls, what="live voice started")
    lead = r.live.carries[0].lead_s
    assert 0.3 <= lead <= 1.2  # since "hey look" was decided (a pause of ~0.3 s kept), never more


async def test_carried_words_are_dropped_when_live_voice_cannot_start(rig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await rig(error="not_signed_in")
    await _listening(r)
    await until(lambda: r.rec.fed >= 16000, what="1 s heard")
    r.rec.say("hey little bot what is the weather", wake_ended_ago=0.6)
    await until(lambda: "sound:uhoh" in _sounds(r.out), what="uhoh")
    carry = r.live.carries[0]
    assert carry.dropped and carry.why == "live voice could not start" and len(carry.take()) == 0
    assert "wake word: kept" not in caplog.text
    await _listening(r)  # after the cooldown
    assert r.mic.conflicts == 0


async def test_what_littlebot_plays_while_carrying_is_never_carried(rig):
    r = await rig()
    r.live.take_mic_after = 0.6  # live voice takes its time to borrow the microphone
    r.out.time_scale = 1.0  # sounds take real time
    await _listening(r)
    r.rec.say("hey little bot what is that", wake_ended_ago=0.3)
    await until(lambda: r.live.carries, what="live voice started")
    carry = r.live.carries[0]
    play = asyncio.ensure_future(r.audio.play_sound("chime"))  # 1.35 s: LittleBot makes a sound meanwhile
    await until(lambda: r.audio.mic_muted(), what="the sound plays")
    held = carry.seconds
    await until(lambda: not carry.is_open, what="the microphone handed over")
    assert carry.seconds - held < 0.1  # nothing heard while it played was kept (else ~0.6 s more)
    await play


async def test_with_echo_cancelling_what_they_say_over_the_earcon_is_carried(rig, monkeypatch):
    # On the robot (2026-10-31) the earcon played in their pause after "hey little bot," and the start of
    # "who was Kublai Khan?" was dropped with it; the echo canceller takes the earcon out of the microphone anyway.
    from littlebot.audio.service import AudioService

    r = await rig()
    monkeypatch.setattr(AudioService, "echo_cancelling", property(lambda self: True))
    r.live.take_mic_after = 0.6
    r.out.time_scale = 1.0
    await _listening(r)
    r.rec.say("hey little bot what is that", wake_ended_ago=0.3)
    await until(lambda: r.live.carries, what="live voice started")
    carry = r.live.carries[0]
    play = asyncio.ensure_future(r.audio.play_sound("chime"))
    await until(lambda: r.audio.mic_muted(), what="the sound plays")
    held = carry.seconds
    await until(lambda: not carry.is_open, what="the microphone handed over")
    assert carry.seconds - held >= 0.3  # what they said meanwhile was kept
    await play


def _earcon_volumes(r: Any, monkeypatch: Any) -> list[Any]:
    """Echo cancelling on; the volume each sound is asked for (None: the voice's)."""
    from littlebot.audio.service import AudioService

    monkeypatch.setattr(AudioService, "echo_cancelling", property(lambda self: True))
    volumes: list[Any] = []
    play = r.audio.play_sound

    async def spy(name: str, **kw: Any) -> bool:
        volumes.append(kw.get("volume"))
        return await play(name, **kw)

    monkeypatch.setattr(r.audio, "play_sound", spy)
    return volumes


async def test_with_echo_cancelling_their_pause_before_the_question_plays_no_earcon(rig, monkeypatch):
    # On the robot (2026-10-31) 0.35 s of quiet ran out in the pause after "hey little bot,": the earcon played over
    # "seventeen" at full volume and "what's seventeen times twenty three" was heard as "one thirteen times ...".
    r = await rig()
    volumes = _earcon_volumes(r, monkeypatch)
    await _listening(r)
    _finish_early(r)
    r.rec.partial_text = "hey little bot"  # heard in their pause...
    await asyncio.sleep(0.4)
    r.mic.set_level(0.1)  # ...then the question
    await until(lambda: r.live.calls, what="live voice started")
    assert "sound:listen" not in _sounds(r.out) and r.live.carries[0].kept_talking and volumes == []


async def test_with_echo_cancelling_the_earcon_they_may_talk_over_is_quieter(rig, monkeypatch):
    r = await rig()
    volumes = _earcon_volumes(r, monkeypatch)
    await _listening(r)
    _finish_early(r)
    r.rec.partial_text = "hey little bot"  # and quiet: they wait for the sound
    await until(lambda: r.live.calls, what="live voice started")
    assert "sound:listen" in _sounds(r.out) and volumes == [wakeword.EARCON_OVER_SPEECH_VOLUME]


class EarlyLive(FakeLive):
    """The assistant (wakeword EARLY_START): it plays the earcon itself, and once it has the microphone it tells the
    carry how loud they are (session._pump)."""

    def __init__(self, ctx: Any, mic: Any) -> None:
        super().__init__(ctx)
        self.mic = mic
        self.earcons: list[tuple[str, Any]] = []

    def play_earcon(self, name: str, *, volume: float | None = None) -> bool:
        self.earcons.append((name, volume))
        return True

    async def _run(self) -> None:
        await super()._run()
        carry = self.carries[-1]
        while carry is not None and carry.levels_wanted and self.active:
            carry.heard(self.mic.noise_level, 0.02)
            await asyncio.sleep(0.02)


async def _early(rig: Any, monkeypatch: Any) -> Any:
    from littlebot.audio.service import AudioService

    r = await rig()
    monkeypatch.setattr(AudioService, "echo_cancelling", property(lambda self: True))
    r.live = r.ctx.live = EarlyLive(r.ctx, r.mic)
    return r


async def test_the_assistant_listens_at_once_and_plays_the_earcon_when_they_wait(rig, monkeypatch, caplog):
    # Flux works through what it is sent at about real time: the 0.45 s spent deciding on the earcon, sent at
    # once afterwards, ended their turn ~0.45 s later (the robot, 2026-10-31).
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await _early(rig, monkeypatch)
    await _listening(r)
    _finish_early(r)
    r.rec.partial_text = "hey little bot"  # and quiet: they wait for the sound
    await until(lambda: r.live.calls, what="the assistant started")
    carry = r.live.carries[0]
    assert r.live.earcons == [] and carry.levels_wanted  # listening before it is known whether they go on
    await until(lambda: r.live.earcons, what="the earcon")
    assert r.live.earcons == [("listen", wakeword.EARCON_OVER_SPEECH_VOLUME)]
    assert "sound:listen" not in _sounds(r.out)  # through the assistant's speaker stream, not the wake word's
    assert not carry.kept_talking and not carry.levels_wanted
    assert "earcon played by the assistant" in caplog.text


async def test_the_assistant_listens_at_once_and_plays_no_earcon_when_they_go_on(rig, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await _early(rig, monkeypatch)
    await _listening(r)
    _finish_early(r)
    r.rec.partial_text = "hey little bot"  # heard in their pause...
    await until(lambda: r.live.calls, what="the assistant started")
    carry = r.live.carries[0]
    r.mic.set_level(0.1)  # ...then the question, into the assistant's microphone
    await until(lambda: not carry.levels_wanted, what="decided")
    assert carry.kept_talking and r.live.earcons == [] and "sound:listen" not in _sounds(r.out)
    assert "no earcon, they kept talking (the assistant was listening already)" in caplog.text


async def test_with_the_earcon_off_no_sound_is_played_and_nothing_waits_for_it(rig, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await _early(rig, monkeypatch)
    r.ctx.config.assistant.earcon = False
    await _listening(r)
    _finish_early(r)
    r.rec.partial_text = "hey little bot"  # and quiet: they would have waited for the sound
    await until(lambda: r.live.calls, what="the assistant started")
    await asyncio.sleep(wakeword.EARCON_QUIET_SECONDS + 0.2)
    assert r.live.earcons == [] and "sound:listen" not in _sounds(r.out)
    assert not r.live.carries[0].levels_wanted and "earcon played" not in caplog.text


async def test_with_the_earcon_off_the_wake_phrase_alone_plays_nothing(rig):
    r = await rig()
    r.ctx.config.assistant.earcon = False
    await _listening(r)
    r.rec.say("hey little bot")
    await until(lambda: r.live.calls, what="live voice started")
    assert "sound:listen" not in _sounds(r.out)


async def test_without_echo_cancelling_the_earcon_is_decided_before_the_assistant_starts(rig, monkeypatch):
    r = await rig()
    r.live = r.ctx.live = EarlyLive(r.ctx, r.mic)
    r.ctx.config.audio.ears = "off"  # and no echo cancelling: the microphone can't hear over the sound
    await _listening(r)
    _finish_early(r)
    r.rec.partial_text = "hey little bot"  # and quiet
    await until(lambda: r.live.calls, what="the assistant started")
    assert "sound:listen" in _sounds(r.out) and r.live.earcons == [] and not r.live.carries[0].levels_wanted


def test_while_they_talk_the_microphone_is_handed_over_at_their_next_pause():
    from littlebot.audio.carry import SpeechCarry

    class Talking:
        """``talk`` seconds of talking, then quiet; real-time chunks of 32 ms."""

        sample_rate = 16000
        is_open = True

        def __init__(self, talk: float) -> None:
            self.t0, self.talk = time.monotonic(), talk

        def read(self, timeout: float) -> np.ndarray:
            time.sleep(0.032)
            loud = time.monotonic() - self.t0 < self.talk
            return np.full(512, 0.2 if loud else 0.0, dtype=np.float32)

    ctx = make_test_context()
    try:
        wake = WakeWordService(ctx, recognizer_factory=lambda _rate: FakeRecognizer())
        wake._audio_busy, wake._busy_reason = True, "lent"  # live voice asks for it at once
        carry = SpeechCarry(16000, quiet_level=0.01)
        carry.add(np.full(1600, 0.2, dtype=np.float32))  # they were talking when the recogniser decided
        t0 = time.monotonic()
        wake._carry_on(Talking(0.15), 16000, carry)
        took = time.monotonic() - t0
        assert 0.15 + wakeword.HANDOVER_QUIET_SECONDS <= took < wakeword.HANDOVER_WAIT_SECONDS  # at the pause
        assert carry.state == "sealed" and "at a pause" in carry.why and carry.speech_seconds >= 0.2
        endless = SpeechCarry(16000, quiet_level=0.01)
        endless.add(np.full(1600, 0.2, dtype=np.float32))
        t0 = time.monotonic()
        wake._carry_on(Talking(10.0), 16000, endless)  # no pause (a noisy room): not longer than the limit
        assert wakeword.HANDOVER_WAIT_SECONDS <= time.monotonic() - t0 < wakeword.HANDOVER_WAIT_SECONDS + 0.15
        assert "while they were still talking" in endless.why
        quiet = SpeechCarry(16000, quiet_level=0.01)
        quiet.add(np.zeros(1600, dtype=np.float32))  # already quiet: handed over straight away
        t0 = time.monotonic()
        wake._carry_on(Talking(0.15), 16000, quiet)
        assert time.monotonic() - t0 < 0.05 and quiet.seconds == pytest.approx(0.1)
    finally:
        ctx.db.close()


@pytest.mark.parametrize("knows", [True, False])
def test_with_the_calls_microphone_open_it_lets_go_as_soon_as_it_has_what_was_heard_before(knows: bool):
    from littlebot.audio.carry import LATE_SECONDS, SpeechCarry

    class Behind:
        """32 ms chunks that come ``late`` seconds after they were heard (LittleBot's own ears say when that was)."""

        sample_rate = 16000
        is_open = own_ears = True

        def __init__(self, late: float) -> None:
            self.late, self.next = late, time.monotonic() - late
            self.heard_until: float | None = None

        def read(self, timeout: float) -> np.ndarray:
            self.next += 0.032
            time.sleep(max(0.0, self.next + self.late - time.monotonic()))
            if knows:
                self.heard_until = self.next
            return np.full(512, 0.2, dtype=np.float32)

    ctx = make_test_context()
    try:
        wake = WakeWordService(ctx, recognizer_factory=lambda _rate: FakeRecognizer())
        wake._audio_busy, wake._busy_reason = True, "lent"
        began = time.monotonic() + 0.1  # it hears from now on, and that is known a little later still
        late = 0.2 if knows else 0.03
        carry = SpeechCarry(16000, quiet_level=0.01)
        carry.taker_listens = True
        carry.taker_since = lambda: began if time.monotonic() > began + 0.05 else None
        inp = Behind(late)
        wake._carry_on(inp, 16000, carry)
        took = time.monotonic() - began
        assert "at once" in carry.why and began <= inp.next < began + 0.1  # no hole, and not much twice
        assert 0.05 <= took < max(late, LATE_SECONDS) + 0.1 and carry.until >= began

        unknown = SpeechCarry(16000, quiet_level=0.01)  # a microphone that opened and then says nothing
        unknown.taker_listens, unknown.taker_since = True, lambda: None
        t0 = time.monotonic()
        wake._carry_on(Behind(0.0), 16000, unknown)
        assert wakeword.CATCH_UP_SECONDS <= time.monotonic() - t0 < wakeword.CATCH_UP_SECONDS + 0.15
        before = SpeechCarry(16000, quiet_level=0.01)  # the way it was before the ears: nobody says since when
        before.taker_listens = True
        t0 = time.monotonic()
        wake._carry_on(Behind(0.0), 16000, before)
        assert time.monotonic() - t0 < 0.05
    finally:
        ctx.db.close()


# ------------------------------------------------------------------ microphone sharing / pauses
async def test_listen_takes_the_microphone_from_the_wake_word(rig):
    r = await rig()
    await _listening(r)
    assert r.wake.status()["state"] == "listening"
    text_task = asyncio.ensure_future(r.audio.listen(timeout=0.3))
    await until(lambda: not r.wake.status()["listening"], what="wake word paused for listen()")
    assert await text_task is None  # nothing said; but the capture thread got the mic
    assert r.mic.conflicts == 0
    assert len(r.mic.openers) >= 2 and r.mic.openers[0] == "littlebot-wake" and r.mic.openers[1] != "littlebot-wake"
    await _listening(r)
    assert r.mic.openers[-1] == "littlebot-wake" and r.mic.conflicts == 0
    # injected (simulated) speech still reaches listen()
    r.audio.inject_utterance("banana")
    assert await r.audio.listen(timeout=1.0) == "banana"
    await _listening(r)
    assert r.mic.conflicts == 0


async def test_microphone_test_and_suspend_pause_it(rig):
    r = await rig()
    await _listening(r)
    res = await r.audio.test_microphone(0.3)
    assert "simulated" in res["detail"]  # the mock mic isn't real; still handed over cleanly
    await _listening(r)
    await r.audio.suspend("live voice")
    assert not r.mic.is_open and not r.wake.status()["listening"]  # closed before suspend() returned
    await asyncio.sleep(0.6)
    assert not r.mic.is_open and r.wake.status()["paused"] == "mic_in_use"
    r.audio.resume("live voice")
    await _listening(r)
    assert r.mic.conflicts == 0


async def test_pauses_while_live_voice_is_active(rig):
    r = await rig()
    await _listening(r)
    r.live.active = True  # started from the dashboard, before it borrowed the devices
    await _not_listening(r, "live_voice")
    r.live.active = False
    await _listening(r)


async def test_pauses_while_a_video_plays_when_switched_off_for_videos(rig):
    r = await rig(wake={"during_videos": False})
    await _listening(r)
    assert r.ctx.state.transition(RobotState.PLAYING_MEDIA, "test video")
    await _not_listening(r, "video")
    r.rec.say("hey bot")
    await asyncio.sleep(0.3)
    assert r.live.calls == []
    r.ctx.state.transition(RobotState.IDLE, "video over")
    await _listening(r)


async def test_privacy_microphone_switch(rig):
    r = await rig()
    await _listening(r)
    r.ctx.privacy.set(microphone_enabled=False)
    await _not_listening(r, "microphone_off")
    assert r.wake.status()["detail"].startswith("Paused: the microphone is turned off")
    r.ctx.privacy.set(microphone_enabled=True)
    await _listening(r)


async def test_ignores_audio_while_littlebot_makes_sound(rig):
    r = await rig()
    r.out.time_scale = 1.0  # sounds take real time now
    await _listening(r)
    await until(lambda: r.rec.fed > 0, what="audio fed")
    resets = r.rec.resets
    play = asyncio.ensure_future(r.audio.play_sound("chime"))  # 1.35 s
    await until(lambda: r.audio.mic_muted(), what="output busy")
    await asyncio.sleep(0.15)
    fed = r.rec.fed
    await asyncio.sleep(0.8)
    assert r.audio.mic_muted() and r.rec.fed == fed  # nothing fed while the speaker plays
    assert r.rec.resets > resets
    await play
    await until(lambda: r.rec.fed > fed, what="feeding again after the sound")


async def test_disabled_setting(rig):
    r = await rig(wake={"enabled": False})
    await until(lambda: r.wake.status()["state"] == "disabled")
    await asyncio.sleep(0.3)
    await until(lambda: r.wake.health()["status"] == ServiceStatus.DISABLED.value, what="health: disabled")
    assert r.mic.opens == 0
    r.ctx.settings.set("wake.enabled", True)
    await _listening(r)
    r.ctx.settings.set("wake.enabled", False)
    await _not_listening(r, "disabled")
    r.rec.say("hey bot")
    await asyncio.sleep(0.3)
    assert r.live.calls == []
    st = r.wake.status()
    assert st["enabled"] is False and st["state"] == "disabled" and st["listening"] is False


async def test_wake_enabled_defaults_on():
    ctx = make_test_context()
    try:
        assert ctx.settings.get("wake.enabled") is True
        assert ctx.config.wake.phrases == ["hey little bot", "hey littlebot", "hey lil bot", "okay little bot",
                                           "okay lil bot", "lil bot", "little bot", "hey bot", "bot"]
        assert ctx.config.wake.end_silence_seconds == 0.25 and ctx.config.wake.early is True
        assert ctx.config.wake.min_confidence == 0.35
    finally:
        ctx.db.close()


async def test_stop_releases_the_microphone(rig):
    r = await rig()
    await _listening(r)
    await r.wake.stop()
    assert not r.mic.is_open and r.wake.status()["state"] == "stopped"
    assert r.wake.health()["status"] == ServiceStatus.STOPPED.value


async def test_audio_stop_takes_the_microphone_back(rig):
    r = await rig()
    await _listening(r)
    await r.audio.stop()
    await _not_listening(r)
    assert r.mic.conflicts == 0


# ------------------------------------------------------------------ availability
async def test_missing_model_is_reported_not_crashing(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    monkeypatch.setattr(wakeword, "vosk_installed", lambda: True)
    ctx = make_test_context(fakes=False, wake={"model_path": str(tmp_path / "no-such-model")})
    from littlebot.audio.service import AudioService

    mic = ExclusiveMic()
    ctx.audio = AudioService(ctx, output=MockOutput(time_scale=0.0), input=mic, tts=MockTTS(), stt=MockSTT())
    wake = WakeWordService(ctx, allow_simulated_mic=True)
    try:
        await ctx.audio.start()
        await wake.start()
        await until(lambda: wake.status()["state"] == "unavailable")
        st = wake.status()
        assert st["available"] is False and st["model_missing"] is True and st["unavailable"] == "model_missing"
        assert "download_models.py vosk-en" in st["detail"] and st["listening"] is False
        await until(lambda: wake.health()["status"] == ServiceStatus.DEGRADED.value, what="health: degraded")
        await asyncio.sleep(0.3)
        assert mic.opens == 0  # never opened the microphone
        assert "wake word unavailable" in caplog.text
        ctx.settings.set("wake.enabled", False)  # off: still says what is missing (for the page)
        await until(lambda: wake.status()["state"] == "disabled")
        st = wake.status()
        assert st["available"] is False and "vosk-en" in st["unavailable_detail"] and st["detail"] == "Off."
        await until(lambda: wake.health()["status"] == ServiceStatus.DISABLED.value, what="health: disabled")
    finally:
        await wake.stop()
        await ctx.audio.stop()
        ctx.db.close()


async def test_without_vosk_installed(monkeypatch):
    monkeypatch.setattr(wakeword, "vosk_installed", lambda: False)
    ctx = make_test_context(fakes=False)
    from littlebot.audio.service import AudioService

    ctx.audio = AudioService(ctx, output=MockOutput(time_scale=0.0), input=MockInput(), tts=MockTTS(), stt=MockSTT())
    wake = wakeword.create_service(ctx)
    try:
        await ctx.audio.start()
        await wake.start()
        await until(lambda: wake.status()["state"] == "unavailable")
        st = wake.status()
        assert st["unavailable"] == "not_installed" and "local-stt" in st["detail"] and not st["model_missing"]
    finally:
        await wake.stop()
        await ctx.audio.stop()
        ctx.db.close()


async def test_unloadable_model_is_reported(rig):
    def broken(_rate):
        raise RuntimeError("Failed to create a model")

    r = await rig(start_wake=False)
    wake = WakeWordService(r.ctx, recognizer_factory=broken, allow_simulated_mic=True)
    try:
        await wake.start()
        await until(lambda: wake.status()["state"] == "unavailable")
        assert wake.status()["unavailable"] == "load_failed" and "Failed to create a model" in wake.status()["detail"]
        assert r.mic.opens == 0
    finally:
        await wake.stop()


async def test_with_a_fake_audio_service_it_is_unavailable():
    ctx = make_test_context()  # FakeAudio: no microphone sharing
    assert isinstance(ctx.audio, FakeAudio)
    wake = wakeword.create_service(ctx)
    try:
        await wake.start()
        await until(lambda: wake.status()["state"] == "unavailable")
        assert wake.status()["unavailable"] == "no_audio"
    finally:
        await wake.stop()
        ctx.db.close()


async def test_simulated_microphone_is_not_used_by_default(rig):
    r = await rig(start_wake=False)
    wake = WakeWordService(r.ctx, recognizer_factory=lambda _rate: r.rec)
    try:
        await wake.start()
        await until(lambda: wake.status()["paused"] == "no_microphone")
        assert r.mic.opens == 0 and "simulated microphone" in wake.status()["detail"]
    finally:
        await wake.stop()


# ------------------------------------------------------------------ scripts/download_models.py vosk-en
@pytest.fixture
def dl():
    import importlib.util
    import sys
    from pathlib import Path

    name = "littlebot_download_models_wake"
    path = Path(__file__).resolve().parents[2] / "scripts" / "download_models.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses resolve annotations through sys.modules
    try:
        spec.loader.exec_module(mod)
        yield mod
    finally:
        sys.modules.pop(name, None)


def _zip(path, files: dict[str, bytes]) -> bytes:
    import zipfile

    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path.read_bytes()


def test_download_models_vosk_archive_is_verified_and_unpacked(dl, tmp_path):
    import dataclasses
    import hashlib

    from littlebot.audio.stt.vosk import model_present

    real = dl.ARCHIVES["vosk-en"]
    assert real.dirname == "vosk-model-small-en-us-0.15" and len(real.sha256) == 64 and len(real.urls) >= 2
    assert "vosk-en" in dl.ARCHIVES and "vosk-en" not in dl.MODELS
    from littlebot.core.config import WakeConfig

    assert WakeConfig().model_path == f"models/{real.dirname}"  # where the wake word looks for it

    src = tmp_path / "m.zip"
    payload = _zip(src, {"m/conf/model.conf": b"--beam=10\n", "m/am/final.mdl": b"x" * 100, "m/README": b"hi"})
    arc = dataclasses.replace(real, dirname="m", filename="m.zip", sha256=hashlib.sha256(payload).hexdigest(),
                              size=len(payload), urls=[(tmp_path / "missing.zip").as_uri(), src.as_uri()])
    dest = tmp_path / "models"
    assert dl.download_archive(arc, dest, quiet=True)
    assert sorted(p.name for p in dest.iterdir()) == ["m"]  # unpacked; the zip and staging are gone
    assert (dest / "m" / "am" / "final.mdl").read_bytes() == b"x" * 100
    assert dl.archive_ready(arc, dest) and model_present(dest / "m")
    assert dl.download_archive(arc, dest, quiet=True)  # already there
    assert dl.download_archive(arc, dest, force=True, quiet=True)  # replaced in place
    assert sorted(p.name for p in dest.iterdir()) == ["m"]

    bad = dataclasses.replace(arc, sha256="0" * 64)
    assert not dl.download_archive(bad, tmp_path / "other", force=True, quiet=True)
    assert list((tmp_path / "other").iterdir()) == []

    evil_src = tmp_path / "evil.zip"
    evil = _zip(evil_src, {"m/conf/model.conf": b"", "m/../../escape.txt": b"no"})
    evil_arc = dataclasses.replace(arc, sha256=hashlib.sha256(evil).hexdigest(), size=len(evil),
                                   urls=[evil_src.as_uri()])
    assert not dl.download_archive(evil_arc, tmp_path / "evil", quiet=True)
    assert not (tmp_path / "escape.txt").exists() and list((tmp_path / "evil").iterdir()) == []


def test_download_models_cli_knows_vosk(dl, tmp_path, capsys, monkeypatch):
    assert dl.main(["--list", "--dest", str(tmp_path)]) == 0
    assert "vosk-en" in capsys.readouterr().out
    fetched: list[str] = []
    monkeypatch.setattr(dl, "download_archive", lambda a, dest, **kw: fetched.append(a.dirname) or True)
    assert dl.main(["vosk-en", "--dest", str(tmp_path)]) == 0
    assert fetched == ["vosk-model-small-en-us-0.15"]


# ------------------------------------------------------------------ the real PortAudio backend (fake PortAudio)
async def test_real_input_backend_is_shared_never_opened_twice(fake_sd):
    """With the real SoundDeviceInput: the wake word, listen() and live voice take turns on one stream."""
    from littlebot.audio.devices import SoundDeviceInput
    from littlebot.audio.service import AudioService

    refused: list[int] = []
    original = fake_sd.InputStream

    def exclusive(**kw):  # like ALSA hw: "Device unavailable" while another stream is running
        if any(s.active for s in fake_sd.in_streams):
            refused.append(kw.get("device"))
            raise fake_sd.PortAudioError("Device unavailable [PaErrorCode -9985]")
        return original(**kw)

    fake_sd.InputStream = exclusive
    ctx = make_test_context(fakes=False, wake={"cooldown_seconds": 0.3}, audio={"microphone": {"backend": "auto"}})
    audio = AudioService(ctx, output=MockOutput(time_scale=0.0), tts=MockTTS(), stt=MockSTT())
    ctx.audio = audio
    ctx.live = FakeLive(ctx)
    rec = FakeRecognizer()
    wake = WakeWordService(ctx, recognizer_factory=lambda _rate: rec)  # a real microphone: no simulation flag
    try:
        await audio.start()
        assert isinstance(audio.background_input(), SoundDeviceInput)
        await wake.start()
        await until(lambda: wake.status()["listening"] and rec.fed > 8000, what="listening on the USB mic")
        assert fake_sd.in_streams[-1].samplerate == 48000  # 48 kHz device, resampled to 16 kHz for the recogniser
        assert await audio.listen(timeout=0.3) is None  # push to talk gets the same device
        await until(lambda: wake.status()["listening"], what="back after listen()")
        rec.say("hey little bot")
        await until(lambda: ctx.live.calls and audio.suspended == "live voice", what="live voice")
        # free for live voice's own stream (at a pause: the fake microphone's tone never pauses, so after the wait)
        await until(lambda: not any(s.active for s in fake_sd.in_streams), timeout=wakeword.HANDOVER_WAIT_SECONDS + 1,
                    what="the microphone handed over")
        await ctx.live.end()
        await until(lambda: wake.status()["listening"], what="back after the call")
        assert refused == [] and len(fake_sd.in_streams) >= 3
        assert sum(s.active for s in fake_sd.in_streams) == 1
    finally:
        await wake.stop()
        await ctx.live.end()
        await audio.stop()
        ctx.db.close()
    assert not any(s.active for s in fake_sd.in_streams)


def test_a_quicker_model_folder_decides_after_a_short_silence(tmp_path) -> None:
    # The model's own rules wait 0.5-1.0 s of silence before deciding a phrase: "hey little bot" was heard 0.73 s
    # (1.4 s live) after it was said. A linked copy with its own conf decides after end_silence_seconds.
    src = tmp_path / "vosk-model-small-en-us-0.15"
    (src / "am").mkdir(parents=True)
    (src / "am" / "final.mdl").write_bytes(b"model")
    (src / "conf").mkdir()
    (src / "conf" / "mfcc.conf").write_text("--sample-frequency=16000\n")
    (src / "conf" / "model.conf").write_text("--beam=10.0\n--endpoint.rule2.min-trailing-silence=0.5\n"
                                             "--endpoint.rule3.min-trailing-silence=0.75\n"
                                             "--endpoint.rule4.min-trailing-silence=1.0\n")
    try:
        (tmp_path / "probe").symlink_to(src / "am")
    except OSError:
        pytest.skip("no symlinks here")
    dst = wakeword.tuned_model_dir(src, 0.15, tmp_path / "data" / "models")
    assert dst != src and (dst / "am" / "final.mdl").read_bytes() == b"model"
    assert (dst / "conf" / "mfcc.conf").is_file()
    conf = (dst / "conf" / "model.conf").read_text()
    assert "--beam=10.0" in conf and "rule2.min-trailing-silence=0.15" in conf
    assert "rule3.min-trailing-silence=0.25" in conf and "rule4.min-trailing-silence=0.40" in conf
    assert (src / "conf" / "model.conf").read_text().count("=0.5\n") == 1  # the model itself is untouched
    assert wakeword.tuned_model_dir(src, 0.15, tmp_path / "data" / "models") == dst  # made once
    assert wakeword.tuned_model_dir(tmp_path / "missing", 0.15, tmp_path / "data" / "models") == tmp_path / "missing"


def test_the_stop_words_load_the_wake_words_model_folder(tmp_path) -> None:
    # The stop words used to load the original folder: a second model in memory (~130 MB) at every conversation.
    from types import SimpleNamespace

    src = tmp_path / "model"
    (src / "conf").mkdir(parents=True)
    (src / "conf" / "model.conf").write_text("--endpoint.rule2.min-trailing-silence=0.5\n")
    try:
        (tmp_path / "probe").symlink_to(src / "conf")
    except OSError:
        pytest.skip("no symlinks here")
    cfg = SimpleNamespace(wake=SimpleNamespace(model_path=str(src), end_silence_seconds=0.15), data_path=tmp_path)
    assert wakeword.wake_model_dir(cfg) == wakeword.tuned_model_dir(src, 0.15, tmp_path / "models") != src
    cfg.wake.end_silence_seconds = None
    assert wakeword.wake_model_dir(cfg) == src


def test_ok_littlebot_is_a_wake_phrase():
    """"OK LittleBot" wakes it like "Hey LittleBot" ("ok" is heard as "okay"), also while a video plays."""
    from littlebot.core.config import WakeConfig

    cfg = WakeConfig()
    assert wakeword.normalise_phrase("OK, LittleBot!") == "okay little bot"
    _, usable, dropped = wakeword.build_grammar(cfg.phrases)
    assert not dropped
    assert wakeword.match_wake_phrase({"text": "okay little bot what time is it"}, usable) == "okay little bot"
    assert wakeword.match_wake_phrase({"text": "okay lil bot"}, usable) == "okay lil bot"
    assert wakeword.match_wake_phrase({"text": "okay then"}, usable) is None
    assert "okay little bot" in cfg.video_phrases
