"""The wake word and "stop" while LittleBot plays something, heard through its own ears (audio.ears: auto): the real
AudioService and wake word service, a fake recogniser and a microphone that knows what littlebot/audio/ears_input.py
would (does the speaker play something, is somebody in the room talking)."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "media"))
from test_wakeword import ExclusiveMic, _listening, _sounds, rig, until  # noqa: E402,F401
from test_wakeword_video import _video  # noqa: E402

from littlebot.audio.devices import MockOutput  # noqa: E402
from littlebot.audio.ears.words import KINDS  # noqa: E402
from littlebot.audio.wakeword import (CAREFUL_SURE, FAIRLY, NAME_CLEAR, NAME_SURE, NAME_TIMES,  # noqa: E402
                                      NAME_TIMES_TALKING, PAUSE_S, STOP_SURE, SaidName)
from littlebot.core.state import RobotState  # noqa: E402

SONG = [("C4", 1.0), ("E4", 1.0), ("G4", 1.0), ("C5", 1.0)] * 10  # 40 beats


class HearingMic(ExclusiveMic):
    """The microphone without what the speaker plays."""

    own_ears = True

    def __init__(self) -> None:
        super().__init__()
        self.playing = False  # the speaker plays something
        self.talk_s = 0.0  # somebody in the room was talking for this long lately
        self.talking = False  # ...and still is
        self.pause_s = 1.0  # nobody was talking for this long before what they say now
        self.words: np.ndarray | None = None  # what the ears themselves made of it
        self.company: float | None = None  # how much of the time before that somebody talked
        self.asked_before: list[tuple[float, float]] = []

    def spot(self, **kinds: float) -> None:
        """The ears know a word: ``wake=0.95``."""
        self.words = np.array([kinds.get(k, 0.0) for k in KINDS], dtype=np.float32)

    def talked(self, seconds: float) -> float:
        return self.talk_s if seconds > 1.0 else seconds * self.talking

    def pause(self, since: float, until: float) -> float:
        assert since > until > 0
        return self.pause_s

    def talked_before(self, ago: float, seconds: float) -> float | None:
        self.asked_before.append((ago, seconds))
        return self.company

    def through(self, since: float) -> bool:
        return True


@pytest.fixture
async def erig(rig):
    """The rig with LittleBot's own ears and a speaker that takes as long as a real one."""
    async def _make(**kw: Any) -> Any:
        return await rig(mic=HearingMic(), out=MockOutput(time_scale=1.0), **kw)
    return _make


async def _singing(r: Any) -> None:
    await r.audio.play_melody(SONG, tempo_bpm=60, wait=False)
    await until(lambda: r.audio.making_sound, what="the song")
    r.mic.playing = True


async def _stays(what: Any, seconds: float = 0.4) -> None:
    for _ in range(round(seconds / 0.02)):
        assert what()
        await asyncio.sleep(0.02)


class Activity:
    """Enough of the activity engine: a story that runs until it is stopped."""

    def __init__(self) -> None:
        self.running = True
        self.stopped: list[str] = []

    def status(self) -> dict[str, Any]:
        return {"running": self.running}

    async def stop(self, reason: str = "stopped") -> None:
        self.running = False
        self.stopped.append(reason)


# ------------------------------------------------------------------ "Hey LittleBot"
async def test_its_name_is_heard_while_it_sings_and_ends_the_song(erig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await erig()
    r.ctx.activities = Activity()
    await _listening(r)
    await until(lambda: "wake word: heard also while LittleBot plays something" in caplog.text, what="the ears are on")
    await _singing(r)
    r.mic.talk_s = 0.8
    fed = r.rec.fed
    await until(lambda: r.rec.fed > fed, what="listening while it sings")  # (without the ears it is deaf then)
    r.rec.say("hey little bot", conf=0.5)
    await until(lambda: r.live.calls, what="live voice started")
    assert r.ctx.activities.stopped == ["called"]
    assert not r.audio.making_sound  # the song doesn't go on under the call
    assert _sounds(r.out)[-1] == "sound:listen"  # heard over a quiet speaker
    assert r.live.carries[0] is not None


async def test_a_song_that_says_its_name_does_not_call_it(erig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await erig()
    await _listening(r)
    await _singing(r)
    r.rec.say("hey little bot")  # nobody in the room is talking: it is the song
    await until(lambda: r.wake.video_ignored == 1, what="ignored")
    r.mic.talk_s = 0.8
    r.rec.say("hey bot")  # and while something plays, only the long phrases count
    await until(lambda: r.wake.video_ignored == 2, what="ignored")
    await _stays(lambda: not r.live.calls)
    assert "'hey little bot' ignored while something plays (nobody in the room was talking)" in caplog.text
    assert "'hey bot' ignored while something plays (only 'hey little bot' / 'hey lil bot' counts then)" in caplog.text
    assert r.audio.making_sound
    r.audio.stop_output()


async def test_when_nothing_plays_the_usual_rules_apply(erig):
    r = await erig()
    await _listening(r)
    r.rec.say("hey bot")
    await until(lambda: r.live.calls, what="live voice started")


async def test_a_question_asked_during_a_video_goes_into_the_call(erig):
    r = await erig()
    media = await _video(r)
    await _listening(r)
    st = r.wake.status()
    assert st["through_sound"] is True and st["stop_commands"] is True
    assert st["detail"].endswith(", also while it plays something.")
    r.mic.playing, r.mic.talk_s = True, 2.0
    r.rec.say("hey little bot what is the weather", wake_ended_ago=1.0)
    await until(lambda: r.live.calls, what="live voice started")
    assert media.status()["held"]["reason"] == "wake word"
    assert r.live.carries[0] is not None and r.live.carries[0].kept_talking
    await media.close()


# ------------------------------------------------------------------ before the sentence has ended
def test_the_name_must_stand_and_then_quiet_or_more_words():
    phrases = [("hey little bot", ("hey", "little", "bot")), ("hey bot", ("hey", "bot"))]

    def times(words: str, quiet: bool, n: int = 20) -> int | None:
        said = SaidName()
        return next((i + 1 for i in range(n) if said.step(words.split(), phrases, quiet)), None)

    assert times("hey little bot", quiet=True) == NAME_TIMES
    assert times("hey little bot what's the", quiet=False) == NAME_TIMES_TALKING
    assert times("hey bot", quiet=True) is None  # two words: the usual, stricter way
    assert times("hey little bot stop", quiet=True) is None  # a command, not a call
    assert times("hey little boat", quiet=True) is None
    said = SaidName()
    for _ in range(5):  # "hey little bottle": for a moment it looks like the name
        assert not any(said.step(w.split(), phrases, True) for w in ["hey little bot"] * (NAME_TIMES - 1) + ["hey little bottle"])


async def test_it_reacts_before_the_recogniser_has_decided_that_the_sentence_ended(erig):
    r = await erig()
    await _listening(r)
    r.mic.talk_s = 0.8
    r.rec.partial_text = "hey little bot"  # the recogniser never says that the sentence is over
    await until(lambda: r.live.calls, what="live voice started")
    assert _sounds(r.out)[-1] == "sound:listen" and not r.live.carries[0].kept_talking


async def test_a_long_question_starts_the_call_while_it_is_being_asked(erig):
    r = await erig()
    await _listening(r)
    r.mic.talk_s, r.mic.talking = 2.0, True
    r.rec.partial_text = "hey little bot what's the"
    await until(lambda: r.live.calls, what="live voice started")
    assert r.live.carries[0].kept_talking and not _sounds(r.out)  # no sound into their question


async def test_whether_anybody_talked_before_goes_along(erig):
    """People were talking, or the television: more of it is to be expected (littlebot/assistant/who_said.py)."""
    r = await erig()
    await _listening(r)
    r.mic.company = 0.8
    await until(lambda: r.rec.fed > 2 * 16000, what="two seconds heard")
    r.rec.say("hey little bot what is the weather", wake_ended_ago=1.0)
    await until(lambda: r.live.calls, what="live voice started")
    assert r.live.carries[0].company == 0.8
    (ago, seconds), = r.mic.asked_before
    assert seconds == 4.0 and 1.9 <= ago <= 2.4  # (the words after it, the wake phrase, and a little more)


async def test_not_sure_enough_is_no_call_either_way(erig):
    r = await erig()
    await _listening(r)
    r.mic.talk_s, r.rec.partial_conf = 0.8, 0.1
    r.rec.partial_text = "hey little bot"
    await until(lambda: not r.rec.partial_text, what="asked how sure it is")
    await _stays(lambda: not r.live.calls)


async def test_its_ears_know_its_name_whatever_the_recogniser_makes_of_it(erig):
    r = await erig()
    await _listening(r)
    r.mic.talk_s = 0.7
    r.rec.partial_text = "a little"  # "hey little bot" over a loud song
    r.mic.spot(wake=(NAME_CLEAR + NAME_SURE) / 2)
    await until(lambda: r.live.calls, what="live voice started")
    r.mic.words = None
    assert not r.live.carries[0].kept_talking and _sounds(r.out)[-1] == "sound:listen"


async def test_less_sure_ears_and_the_recogniser_together_are_enough(erig):
    r = await erig()
    await _listening(r)
    r.mic.talk_s = 0.7
    r.mic.spot(wake=(FAIRLY + NAME_CLEAR) / 2)
    await _stays(lambda: not r.live.calls)
    r.rec.partial_conf = 0.1  # (it isn't asked how sure it is)
    r.rec.partial_text = "hey little bot"
    await until(lambda: r.live.calls, what="live voice started")
    r.mic.words = None


async def test_a_name_that_was_not_clear_enough_counts_when_it_is_said_again(erig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await erig()
    await _listening(r)
    r.mic.talk_s, perhaps = 0.7, (FAIRLY + NAME_CLEAR) / 2
    r.mic.spot(wake=perhaps)
    await until(lambda: "perhaps LittleBot's name" in caplog.text, what="the first time")
    r.mic.words = None
    fed = r.wake._fed
    await until(lambda: r.wake._fed - fed > 1.2 * r.rec.sample_rate, what="a pause")
    assert not r.live.calls
    r.mic.spot(wake=perhaps)
    await until(lambda: r.live.calls, what="live voice started")
    r.mic.words = None
    assert "said twice" in caplog.text and caplog.text.count("perhaps LittleBot's name") == 1


async def test_in_the_middle_of_other_talk_it_has_to_be_surer(erig):
    r = await erig()
    await _listening(r)
    r.mic.talk_s, r.mic.pause_s = 2.0, PAUSE_S / 2
    r.mic.spot(wake=(NAME_CLEAR + NAME_SURE) / 2)
    await _stays(lambda: not r.live.calls)
    r.mic.spot(wake=NAME_SURE + 0.01)
    await until(lambda: r.live.calls, what="live voice started")
    r.mic.words = None


@pytest.mark.parametrize("talked", [True, False])
@pytest.mark.parametrize("end", ["live.call_ended", "assistant.session"])
async def test_after_a_conversation_nobody_talked_in_it_has_to_be_surer(erig, end, talked, caplog):
    """With GPT-Live and with the assistant."""
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await erig()
    await _listening(r)
    r.mic.talk_s = 0.7
    r.mic.spot(wake=(NAME_CLEAR + CAREFUL_SURE) / 2)
    await until(lambda: r.live.phase == "listening", what="live voice connected")
    r.mic.words = None
    await r.live.end()
    r.ctx.bus.publish(end, {"active": False, "reason": "hung up", "connected": True, "heard_user": talked})
    await _listening(r)
    r.mic.spot(wake=(NAME_CLEAR + CAREFUL_SURE) / 2)
    if not talked:
        await _stays(lambda: len(r.live.calls) == 1)
        r.mic.spot(wake=CAREFUL_SURE + 0.01)
    await until(lambda: len(r.live.calls) == 2, what="live voice started again")
    r.mic.words = None
    assert ("nobody said anything in that conversation" in caplog.text) is not talked


async def test_a_name_the_ears_never_learned_is_left_to_the_recogniser(erig):
    r = await erig(wake={"phrases": ["hey robot"], "video_phrases": []})
    await _listening(r)
    r.mic.talk_s = 0.7
    r.mic.spot(wake=0.99)
    await _stays(lambda: not r.live.calls)
    r.rec.say("hey robot")
    await until(lambda: r.live.calls, what="live voice started")
    r.mic.words = None


async def test_a_question_after_the_name_the_ears_know_goes_into_the_call(erig):
    r = await erig()
    await _listening(r)
    r.mic.talk_s, r.mic.talking = 1.0, True
    r.mic.spot(wake=0.97)
    await asyncio.sleep(0.1)
    r.mic.words = None
    await until(lambda: r.live.calls and r.live.carries[0].kept_talking, what="live voice started")
    assert not _sounds(r.out)  # they were still talking a moment later


async def test_the_name_and_stop_in_one_breath_only_stops(erig):
    r = await erig()
    r.ctx.activities = Activity()
    await _listening(r)
    await _singing(r)
    r.mic.talk_s, r.mic.talking = 1.0, True
    r.rec.partial_text = "hey little bot stop"
    await _stays(lambda: r.audio.making_sound and not r.live.calls, 0.3)
    r.mic.talking = False
    await until(lambda: not r.audio.making_sound, what="silence")
    r.rec.partial_text = ""
    await _stays(lambda: not r.live.calls)


# ------------------------------------------------------------------ "Stop"
async def test_stop_ends_its_story_without_a_call(erig, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.wake")
    r = await erig()
    r.ctx.activities = Activity()
    await _listening(r)
    await _singing(r)
    r.mic.talk_s, r.mic.talking = 0.3, True
    r.rec.partial_text = "stop"
    await _stays(lambda: r.audio.making_sound, 0.3)  # they may go on: "stop hitting your brother"
    r.mic.talking = False
    await until(lambda: not r.audio.making_sound, what="silence")
    await until(lambda: r.ctx.activities.stopped == ["asked to stop"], what="the story ended")
    r.rec.partial_text = ""
    assert r.live.calls == [] and r.wake.status()["stops"] == 1
    assert r.wake.status()["last_stop"]["said"] == "stop" and r.wake.status()["last_stop"]["what"] == "sound"
    assert "wake word: heard 'stop': stopping what LittleBot was saying" in caplog.text
    await _stays(lambda: r.wake.status()["listening"], 0.2)  # and it goes on listening


async def test_a_stop_only_its_ears_caught_ends_the_song(erig):
    r = await erig()
    await _listening(r)
    await _singing(r)
    r.mic.talk_s, r.mic.talking = 0.3, True
    r.mic.spot(stop=STOP_SURE + 0.02)
    await _stays(lambda: r.audio.making_sound, 0.3)  # they may go on
    r.mic.talking = False
    await until(lambda: not r.audio.making_sound, what="silence")
    r.mic.words = None
    assert r.wake.status()["last_stop"]["said"] == "stop" and not r.live.calls


async def test_a_stop_that_was_not_clear_enough_counts_when_it_is_said_again(erig):
    r = await erig()
    await _listening(r)
    await _singing(r)
    r.mic.talk_s = 0.3
    r.mic.spot(stop=(FAIRLY + STOP_SURE) / 2)
    await _stays(lambda: r.audio.making_sound, 0.3)
    r.mic.words = None
    fed = r.wake._fed
    await until(lambda: r.wake._fed - fed > 1.2 * r.rec.sample_rate, what="a pause")
    assert r.audio.making_sound
    r.mic.spot(quiet=(FAIRLY + STOP_SURE) / 2)  # "... be quiet!"
    await until(lambda: not r.audio.making_sound, what="silence")
    r.mic.words = None
    assert r.wake.status()["last_stop"]["said"] in ("stop", "be quiet") and not r.live.calls


@pytest.mark.parametrize(("likely", "talk_s"), [(STOP_SURE - 0.1, 0.3), (0.99, 1.6), (0.99, 0.0)])
async def test_a_stop_its_ears_doubt_or_that_was_part_of_more_stops_nothing(erig, likely, talk_s):
    r = await erig()
    await _listening(r)
    await _singing(r)
    r.mic.talk_s = talk_s
    r.mic.spot(stop=likely)
    await _stays(lambda: r.audio.making_sound and not r.live.calls)
    r.mic.words = None
    r.audio.stop_output()


@pytest.mark.parametrize(("said", "talk_s"), [("stop hitting", 0.5), ("don't stop", 0.5), ("stop", 0.0)])
async def test_what_is_not_meant_for_it_stops_nothing(erig, said, talk_s):
    """Said to somebody else, or by the song itself (nobody in the room talks)."""
    r = await erig()
    await _listening(r)
    await _singing(r)
    r.mic.talk_s = talk_s
    r.rec.partial_text = said
    r.rec.say(said)
    await _stays(lambda: r.audio.making_sound and not r.live.calls)
    r.audio.stop_output()


async def test_stop_with_nothing_to_stop_does_nothing(erig):
    r = await erig()
    await _listening(r)
    r.mic.talk_s = 0.5
    r.rec.say("stop")
    await _stays(lambda: r.wake.status()["stops"] == 0 and not r.live.calls)


async def test_a_video_is_stopped_by_name_only(erig):
    r = await erig()
    media = await _video(r)
    await _listening(r)
    r.mic.playing, r.mic.talk_s = True, 0.5
    r.rec.say("stop it")  # said to somebody in the room
    await _stays(lambda: r.ctx.state.state == RobotState.PLAYING_MEDIA)
    r.rec.say("stop the video please")
    await until(lambda: media.status()["held"], what="the video paused")
    assert media.status()["held"]["reason"] == "asked to stop" and r.live.calls == []
    assert r.ctx.state.state == RobotState.IDLE  # the face is back
    await media.close()


async def test_its_ears_know_who_a_stop_was_meant_for(erig):
    r = await erig()
    media = await _video(r)
    await _listening(r)
    r.mic.playing, r.mic.talk_s = True, 0.5
    r.mic.spot(stop=0.98)  # said to somebody in the room
    await _stays(lambda: r.ctx.state.state == RobotState.PLAYING_MEDIA)
    r.mic.words = None
    await _stays(lambda: not r.live.calls, 0.2)
    r.mic.talk_s, r.mic.talking = 1.2, True
    r.mic.spot(wake=0.95)  # "Hey LittleBot, stop!"
    await asyncio.sleep(0.2)
    r.mic.spot(stop=0.97)
    await asyncio.sleep(0.1)
    r.mic.talking = False
    await until(lambda: media.status()["held"], what="the video paused")
    r.mic.words = None
    assert media.status()["held"]["reason"] == "asked to stop" and r.live.calls == []
    await media.close()


async def test_a_ringing_timer_is_put_away_even_while_a_video_plays(erig):
    r = await erig()
    media = await _video(r)
    hushed: list[bool] = []

    class Screens:
        ringing = True

        def hush(self) -> bool:
            self.ringing = False
            hushed.append(True)
            return True

    r.ctx.screens = Screens()
    await _listening(r)
    r.mic.playing, r.mic.talk_s = True, 0.5
    r.rec.say("okay stop")
    await until(lambda: hushed, what="the timer put away")
    await _stays(lambda: r.ctx.state.state == RobotState.PLAYING_MEDIA, 0.2)
    await media.close()


async def test_stop_the_game(erig):
    r = await erig()
    stopped: list[str] = []
    r.ctx.games = SimpleNamespace(active=True, stop=stopped.append)
    await _listening(r)
    r.mic.talk_s = 0.5
    r.rec.say("stop the game")
    await until(lambda: stopped, what="the game stopped")
    assert stopped == ["asked to stop"]


async def test_stop_commands_can_be_switched_off(erig):
    r = await erig(wake={"stop_commands": False})
    await _listening(r)
    await _singing(r)
    r.mic.talk_s = 0.5
    r.rec.say("stop")
    await _stays(lambda: r.audio.making_sound)
    assert r.wake.status()["stop_commands"] is False
    r.audio.stop_output()


async def test_a_better_microphone_is_taken_when_nobody_is_talking_and_nothing_plays(erig):
    """EarsInput.better(): its own ears can listen again, or the USB microphone is plugged in again."""
    r = await erig()
    asked: list[str] = []
    r.mic.better = lambda: bool(asked.append(threading.current_thread().name)) or len(asked) == 3
    r.rec.partial_text = "hey little"  # they are just saying something
    await _listening(r)
    opened = len(r.mic.openers)
    await asyncio.sleep(1.2)
    assert not asked
    r.rec.partial_text = ""
    await _singing(r)
    await asyncio.sleep(0.7)
    asked.clear()  # (asked before the song began, perhaps)
    await asyncio.sleep(0.7)
    assert not asked and len(r.mic.openers) == opened
    r.audio.stop_output()
    r.mic.playing = False
    await until(lambda: len(r.mic.openers) > opened, what="opened again")
    assert asked == ["littlebot-wake"] * 3
    await _listening(r)
    r.mic.talk_s = 0.7  # (the song has only just ended: somebody in the room must have said it)
    r.rec.say("hey little bot")
    await until(lambda: r.live.calls, what="live voice started")
    assert r.mic.conflicts == 0
