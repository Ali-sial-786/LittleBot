"""Wake word: say "Hey LittleBot" (or "OK LittleBot", "Hey Lil Bot", "Hey Bot") and LittleBot starts a live voice call, hands-free.

Keyword spotting runs on the robot with Vosk (offline Kaldi speech recognition) and its small
English model (``vosk-model-small-en-us-0.15``: 40 MB download, ~130 MB RAM, shared with the
local STT when both use it). The recogniser runs in *grammar mode*: it may only choose between
the wake phrases, a list of common everyday words (``DISTRACTOR_WORDS``, so that "hey bob" or
"hey look" have somewhere better to go than "hey bot") and ``[unk]`` (anything else). That is
cheap - a few percent of one CPU core - and far less prone to false triggers than dictation.
Audio is processed in memory, 0.1 s at a time; only the sentence the recogniser is still deciding
on is kept (at most ``PREROLL_MAX_SECONDS``, in memory), and forgotten as soon as it decides that
sentence held no wake phrase. Nothing leaves the robot until a wake phrase was heard and live
voice (cloud) starts.

Two listeners
    Vosk recognises any phrase made of words its model knows, so the phrases can be changed in
    ``wake.phrases``; but it was made for a quiet room. LittleBot's own ears (``audio.ears``) have a
    tiny network of their own that knows "hey little bot", "stop" and "be quiet" as they sound across
    a room, over a song or a video (littlebot/audio/ears/words.py). When it is very sure, that is
    enough; when it is fairly sure and Vosk understood the phrase too, also. It says so within a
    quarter of a second, where Vosk first waits for the sentence to end.

Sharing the microphone
    The USB microphone is an exclusive ALSA device, so the listener never opens a stream of its
    own: it reads the AudioService's input backend (``audio.background_input()``) while nothing
    else needs it. Before ``listen()``, the microphone test, ``suspend()`` (live voice) and its
    own ``stop()`` the AudioService calls ``release_mic()``, which returns once this listener
    has closed the stream; ``mic_free()`` hands it back. The listener also pauses while live
    voice is on, while the privacy microphone switch or the ``wake.enabled`` setting is off.

While something plays: LittleBot's own ears
    With ``audio.ears: auto`` the microphone comes without whatever the speaker plays
    (littlebot/audio/ears_input.py), so LittleBot is called while it sings, tells a story or shows a
    video as when it is quiet. Two things stay stricter while the speaker plays something: only
    ``wake.video_phrases`` count, and only when the ears heard somebody in the room talking (a song
    may say "hey little bot" itself). A song or story ends when LittleBot is called; a video is paused
    (below). In a simulated living room with a video or music playing, "hey little bot" was heard 52 of
    64 times when it was at least as loud as that sound, as often as in a quiet room; with PipeWire's
    echo canceller 3 of 64 times.
    "Stop" works then too (``wake.stop_commands``): "stop", "be quiet" ... said on their own end what
    LittleBot sings or says and a ringing timer, "stop the video" / "LittleBot, stop" pause a video
    (littlebot/audio/stop_commands.py). No call is started for that, nothing leaves the robot.
    Without the ears (no PipeWire, ``audio.ears: calls`` or ``off``) the microphone hears the speaker:
    what it hears while LittleBot itself makes a sound is discarded (half-duplex), and

While a video plays without the ears
    it keeps listening (``wake.during_videos``), but some of the video's own sound may reach the
    microphone (all of it without echo cancelling), so stricter rules apply: only ``wake.video_phrases``
    count ("hey little bot"), each word needs ``wake.video_min_confidence``, and with
    ``wake.video_duck`` the video is turned down for a moment after a "hey ...". What was heard
    but didn't count is logged ("ignored while a video plays"), to check on the robot.

When a wake phrase is heard
    During a video, the video is paused first (``ctx.media.hold``: its position is kept, the player
    closes and the face comes back), so the earcon is heard over a quiet speaker. Then face listening
    (RobotState.LISTENING) -> "listen" earcon (two soft rising tones; none when they kept talking,
    below) -> ``ctx.live.start_session(parent_present=True, carry=...)``; live voice then takes the
    microphone. If live voice can't start (not signed in, cloud off ...) or doesn't connect,
    LittleBot plays "uhoh" and logs why. No new trigger for ``wake.cooldown_seconds``. A paused video
    carries on by itself when the chat couldn't start or nobody said anything in it (most likely the
    wake word heard the video); otherwise it waits for "keep watching" / "stop the video" (the live
    voice handles those) and stops ``media.chat_pause_minutes`` after the chat.

Carrying what was said into the call ("Hey LittleBot, what's the weather today?" in one breath)
    The wake phrase is known only some time after it was said (without LittleBot's own ears once the
    sentence has ended), so what they said since comes from the kept audio: from where the wake phrase
    ends (the recogniser's word times), the wake phrase itself left out. The listener then keeps the stream and goes on
    collecting what they say, without what it hears while LittleBot makes a sound, until live
    voice takes the microphone (``release_mic``). The call sends it first, at real-time pace,
    and catches up with real time by shortening the pauses (littlebot/chatgpt/live_audio.py,
    ``CarryFeed``). If the recogniser heard more words after the wake phrase, they are talking:
    no earcon, live voice starts at once. In memory only (littlebot/audio/carry.py); dropped if
    live voice can't start, doesn't connect, or when the call ends. During a video only with
    LittleBot's own ears or echo cancelling (its sound is taken out of the microphone then);
    without them the soundtrack would be sent as their words, so nothing is carried then.

A second opinion (``wake.oww_mode``)
    LittleBot's own trained "Hey LittleBot" model (littlebot/audio/oww.py) can score the same sound on its own
    thread. ``shadow``: it only logs its score for each wake (and its own peaks) in data/wake/shadow.jsonl, with
    how the chat went; waking is unchanged. ``confirm``: a wake only counts when its score is high enough. If it
    can't work it switches itself off and Vosk decides alone, as before.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

import numpy as np

from littlebot.audio import devices as dev
from littlebot.audio import dsp
from littlebot.audio.carry import QUIET_RATIO, PreRoll, SpeechCarry
from littlebot.audio.devices import SoundDeviceInput
from littlebot.audio.ears.words import SAID, Lately, SaidAgain
from littlebot.audio.ears_input import turned_up
from littlebot.audio.errors import AudioDeviceError
from littlebot.audio.stop_commands import PHRASES as STOP_PHRASES
from littlebot.audio.stop_commands import SaidStop, StopCommand, stop_command
from littlebot.audio.stt.vosk import load_model, model_present, resolve_model_path, vosk_installed
from littlebot.core.events import Event, Subscription, Topics
from littlebot.core.paths import PROJECT_ROOT
from littlebot.core.service import Service, ServiceStatus
from littlebot.core.state import RobotState

log = logging.getLogger("littlebot.wake")

WAKE_TOPIC = "audio.wake_word"  # {phrase} published when a wake phrase was heard
CALL_ENDED_TOPIC = "live.call_ended"  # littlebot/chatgpt/live.py CALL_ENDED: {reason, connected, heard_user}
SESSION_TOPIC = "assistant.session"  # littlebot/assistant/events.py SESSION: {active} and at its end the same
FOLLOW_UP = "follow-up"  # the "phrase" of a chat started by a follow-up (no wake word)
MODEL_PHRASE = "hey little bot"  # the phrase of a wake by the trained model (wake.oww_mode primary): all it knows
# While a video plays the trained model wakes LittleBot too, with echo cancelling (the soundtrack is taken out of the
# microphone), at this score or more, and only when Vosk heard part of a wake phrase as well (someone watching is
# always in front of the camera, so a face says nothing then). It used to be left to Vosk's whole phrase at
# wake.video_min_confidence, each word: "when it's on a YouTube video, it doesn't respond to me anymore" (the owner,
# 2026-12-10). A starting value, not yet measured on the robot: "wake model:" in the log has the scores.
VIDEO_MODEL_SCORE = 0.6
# Calls that ended by themselves (live.py end reasons): a follow-up may come. Not "goodbye", "asked to stop",
# a safety rule or a hand-over to a video: they meant it to end.
FOLLOW_UP_AFTER = ("time limit reached", "hung up after", "connection lost")
FOLLOW_UP_FACE_S = 1.5  # ...from someone whose face is in front of the camera this recently

READ_SECONDS = 0.1  # microphone read timeout
FEED_SAMPLES = 1600  # hand the recogniser 0.1 s at a time (16 kHz)
GATE_POLL_SECONDS = 0.5  # re-check "should I listen?" this often
MUTED_NOTE_SECONDS = 20.0  # ignoring the microphone (LittleBot making sound) this long: say so in the log
SILENT_NOTE_SECONDS = 30.0  # the microphone giving only silence this long: say so in the log
SILENT_LEVEL = 1e-4  # RMS below this is silence (a real room is louder, even through noise suppression)
RELEASE_TIMEOUT = 2.0  # release_mic() waits at most this long for the stream to close
SLOW_RELEASE_S = 0.2  # a hand-over slower than this is logged (it delays listening after the wake word)
RETRY_SECONDS = 5.0  # after a microphone error
AVAILABILITY_RECHECK = 10.0  # look for a newly downloaded model this often
MIN_LISTEN_SECONDS = 0.3  # a listen that ends sooner is followed by a short pause (no busy loop)
CONNECT_GRACE_SECONDS = 10.0  # beyond chatgpt.live_connect_timeout_seconds
# The earcon is 0.27 s: a speaker that hangs never keeps live voice (and so the wake word) waiting longer.
EARCON_TIMEOUT = 8.0
SAY_WHY_TIMEOUT, SAY_WHY_AGAIN_SECONDS = 20.0, 60.0  # "I'm not connected to the internet right now ..."
# A video was just closed for the chat: its browser lets go of the USB speaker a moment later. The earcon
# waits (at most this long) until the speaker plays again, or it fails and the speaker counts as unplugged.
VIDEO_SPEAKER_WAIT_SECONDS = 2.0
# "Hey LittleBot, what's the weather?" in one breath: the recogniser's final result only comes once the sentence
# has ended, so the sentence being recognised is kept (in memory, at most this long) and what was said after the
# wake phrase goes into the call (littlebot/audio/carry.py).
PREROLL_MAX_SECONDS = 8.0
# ``wake.early``: a wake phrase in the words so far is decided at once (the result forced out, with its word
# confidences), not after the sentence. Whether they go on talking (no earcon then) is known a moment later: at
# TALK_SPEECH_SECONDS of more speech, or EARCON_QUIET_SECONDS of quiet (they wait for the sound). People pause
# longer after "hey little bot," than that too: with echo cancelling the earcon then plays while they talk and
# nothing they say is lost; without it the microphone is deaf while it plays, so it waits longer.
# On the robot (2026-10-31) 0.35 s of quiet (counted from the wake phrase's end) ran out in the usual 0.3-0.6 s
# pause before the question: the earcon played over "seventeen" at full volume, the echo canceller couldn't take it
# out (the microphone clips) and "what's seventeen times twenty three" was heard as "one thirteen times twenty three".
# EARLY_START (the assistant, with echo cancelling): the call starts listening at once instead, and the decision is
# made on its microphone; speech-to-text works through what was said before it listened at about real time (on the
# robot, 2026-10-31, Flux ended a turn ~0.45 s later per 0.45 s of it sent at once), so the question goes in live.
TALK_SPEECH_SECONDS = 0.08
EARCON_QUIET_SECONDS = 0.6
EARCON_QUIET_NO_EC_SECONDS = 0.8
EARCON_OVER_SPEECH_VOLUME = 0.6  # x the volume: the earcon when they may still go on (it is cancelled out better)
TALK_WAIT_SECONDS = 1.5  # never longer (a noisy room is neither): then as if they went on
PHRASE_MARGIN_S = 0.15  # the recogniser's word times aren't exact: the wake phrase may have begun this much earlier
PHRASE_S = 0.9  # ... and it takes about this long, when they don't say
COMPANY_S = 4.0  # somebody talked in the room during the time before it, that long: they may talk on (carry.company)
WAKE_CUT_MARGIN = 0.03  # start the carried words this much before the wake phrase's end (the recogniser's step)
CARRY_WAIT_SECONDS = 5.0  # after the wake phrase: keep what they say this long at most until live voice takes over
# Live voice opens its own stream once this one is closed; what is said in between (~0.1-0.3 s) is lost. So
# while they are talking it gets the microphone at their next short pause, after at most HANDOVER_WAIT_SECONDS
# (in a noisy room there may be none: that is what the wait can cost).
HANDOVER_QUIET_SECONDS = 0.1
HANDOVER_WAIT_SECONDS = 0.4  # well within RELEASE_TIMEOUT
CATCH_UP_SECONDS = 0.5  # LittleBot's own ears are ~0.2 s behind: they catch up with the call's, at most this long
RATE_16K = 16000  # the trained model (wake.oww_mode) only hears 16 kHz sound
OUTCOME_WAIT_SECONDS = 1800.0  # how a chat after a wake went is noted when it ends, if within this long
AGREE_SECONDS = 3.0  # wake.oww_primary_agree: words Vosk heard this recently count as agreeing with a model wake
# With LittleBot's own ears (audio.ears), while the speaker plays something:
PLAYING_KEEP_SECONDS = 1.5  # words decided this soon after the last sound were said while it played
HEARD_BACK_SECONDS = 4.0  # looking this far back for somebody talking (the recogniser may be a bit behind)
WAKE_TALK_SECONDS = 0.25  # a wake phrase counts when somebody in the room talked for this long...
STOP_TALK_SECONDS = 0.1  # ...and "stop" for this long
STOP_QUIET_SECONDS = 0.24  # "stop" was all they said: nobody has been talking for this long
STOP_AGAIN_SECONDS = 1.0  # after a "stop" that worked, the next one counts this much later
# The recogniser takes another ~0.6 s of quiet to decide that a sentence has ended, and a whole question when they go
# on talking. With the ears "hey little bot" counts sooner: once it stands in the recogniser's words so far this many
# times (0.1 s each) in a row and they have stopped talking...
NAME_TIMES = 4
NAME_TIMES_TALKING = 8  # ...or while they go on ("Hey LittleBot, what's ..."); "Hey LittleBot, stop" has ended by then

# The ears know LittleBot's name and "stop" themselves (littlebot/audio/ears/words.py), and say how likely it was just
# said. Whoever calls somebody begins with the name; what only sounds like it stands in the middle of other talk.
# Talking that isn't meant for LittleBot must not start a conversation, so it takes...
NAME_SURE = 0.97  # ...this much for the name by itself,
NAME_CLEAR = 0.92  # this much when there was a pause before it,
FAIRLY = 0.6  # this much when the recogniser's words say it too, or when they say it twice (each time after a pause)
PAUSE_S = 0.2  # a pause: nobody talked for this long...
PAUSE_IN_S = (1.6, 0.5)  # ...somewhere between so many seconds before the moment they were surest
STOP_SURE = 0.9  # and this much for a "stop" that was all they said (or FAIRLY, twice)
PERHAPS = 0.3  # with a sure "stop": "LittleBot, stop", and "Hey LittleBot, stop" is no call
# Nobody said a word in the conversation the name started: most likely it wasn't meant for LittleBot (a television,
# people talking to each other). For CAREFUL_S they have to be surer of the name.
CAREFUL_S = 1800.0
CAREFUL_SURE, CAREFUL_FAIRLY = 0.98, 0.85
SPOTTED_FOR_S = 2.0  # what they spotted this long ago counts
NAME_ENDS_S = 0.2  # they know the name this long after it ended, at most
NAME_GOES_ON_S = 0.8  # still talking this long after it: "Hey LittleBot, what's ...", not "Hey LittleBot, stop"
EARS_NAME = ("hey", "little", "bot")  # the wake phrase they learned
STOP_ALL_S = 1.0  # more talking than this with a "stop": it was only part of what they said

# Pauses after which the model is unloaded (they usually last long; ~130 MB back for a video).
_LONG_PAUSES = {"disabled", "microphone_off", "video", "stopped"}
# Why a call that paused a video ended without anyone talking (the video then carries on).
NO_WORDS_REASON = "nobody spoke (the wake word may have heard the video)"

# Common words offered to the recogniser next to the wake phrases. Measured with espeak-ng
# voices: 48 of 184 "near miss" sentences ("hey bob", "hey look at that", "hey baby" ...)
# triggered with only the phrases + [unk]; 9 with this list, and none for "hey little bot".
DISTRACTOR_WORDS: tuple[str, ...] = tuple(dict.fromkeys("""
a about all and are as at back be because big bit boat body book boss box boy bus but by call can car cat
come could day did do dog done down eat fun get girl give go good got had has have he her here him his
home how i if in is it just know like lot made make man many me more my new no not now of off oh okay on
one only or our out over people play put ready right said see she so some stop take tell than that the
them then there they thing think this time to too two up us very want was water way we well went were what
when where which who why will with would yes you your bath bed ball bear bird blue bubbles bump cup daddy
mommy mama papa nana food hug kiss milk nap night please sorry thank toy uh um wow yeah bad bag bat bet
bought boot bud pot hot top tot pop dot bobby bob baby buddy mom dad look robot bottle hi hello hey little
""".split()))

_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_NON_WORD = re.compile(r"[^a-z' ]+")
_COMPOUNDS = {"littlebot": "little bot", "lilbot": "lil bot", "ok": "okay"}  # words the model doesn't know, as it hears them

PAUSE_TEXT: dict[str, str] = {
    "starting": "Starting…",
    "stopped": "Stopped.",
    "disabled": "Off.",
    "microphone_off": "Paused: the microphone is turned off in Privacy.",
    "mic_in_use": "Paused while LittleBot uses the microphone.",
    "mic_error": "Paused: the microphone isn't working right now; trying again in a few seconds.",
    "live_voice": "Paused while live voice is on.",
    "video": "Paused while a video plays (wake.during_videos is off).",
    "starting_live": "Heard you! Starting live voice…",
    "cooldown": "Back in a moment…",
    "no_audio": "Not available: the audio system isn't running.",
    "no_microphone": "Paused: no microphone found (LittleBot is using a simulated microphone).",
}


_STOPPED = {"timer": "the timer", "video": "the video", "sound": "what LittleBot was saying", "game": "the game"}


class KeywordRecognizer(Protocol):
    """Streaming recogniser: 16-bit mono PCM in, a final result dict when an utterance ended."""

    sample_rate: int

    def accept(self, pcm16: bytes) -> dict[str, Any] | None:
        """``{"text": "...", "result": [{"word", "conf"}, ...]}`` when an utterance just ended, else None."""

    def reset(self) -> None: ...

    # Optional: ``partial() -> str``, the words of the utterance so far (for ``wake.video_duck``, ``wake.early`` and
    # ``wake.stop_commands``), and ``finish() -> dict | None``, the result now as if the utterance ended here
    # (``wake.early``, and while something plays).


def normalise_phrase(text: str) -> str:
    """'Hey, LittleBot!' -> 'hey little bot' (lower case, words only, compounds split)."""
    t = _NON_WORD.sub(" ", _CAMEL.sub(" ", str(text or "")).lower())
    words: list[str] = []
    for w in t.split():
        words.extend(_COMPOUNDS.get(w, w).split())
    return " ".join(words)


def build_grammar(phrases: Sequence[str], *, known: Callable[[str], bool] | None = None, distractors: bool = True,
                  also: Sequence[str] = ()) -> tuple[list[str], list[tuple[str, tuple[str, ...]]], list[str]]:
    """(Vosk grammar, usable phrases as (phrase, words), dropped phrases with unknown words). ``also``: more
    phrases to recognise that aren't wake phrases."""
    usable: list[tuple[str, tuple[str, ...]]] = []
    dropped: list[str] = []
    for phrase in dict.fromkeys(normalise_phrase(p) for p in phrases):
        words = tuple(phrase.split())
        if not words:
            continue
        if known is not None and not all(known(w) for w in words):
            dropped.append(phrase)
            continue
        usable.append((phrase, words))
    extra = [p for p in also if known is None or all(known(w) for w in p.split())]
    extra += [w for w in DISTRACTOR_WORDS if known is None or known(w)] if distractors else []
    grammar = list(dict.fromkeys([p for p, _ in usable] + extra)) + ["[unk]"]
    return grammar, usable, dropped


def _heard_words(result: dict[str, Any]) -> tuple[list[str], list[float]]:
    """A recogniser result's words and their confidences (1.0 each when it gave no word details)."""
    words = result.get("result")
    if isinstance(words, list) and words:
        items = [w for w in words if isinstance(w, dict)]
        return [str(w.get("word", "")).lower() for w in items], [float(w.get("conf", 1.0)) for w in items]
    toks = str(result.get("text", "")).lower().split()
    return toks, [1.0] * len(toks)


def match_wake_phrase(result: dict[str, Any], phrases: Sequence[tuple[str, tuple[str, ...]]],
                      min_confidence: float = 0.0) -> str | None:
    """The wake phrase heard in a recogniser result (consecutive words, each confident enough)."""
    toks, confs = _heard_words(result)
    for phrase, ph in sorted(phrases, key=lambda p: -len(p[1])):  # "hey little bot" before "hey bot"
        n = len(ph)
        for i in range(len(toks) - n + 1):
            if tuple(toks[i:i + n]) == ph and min(confs[i:i + n]) >= min_confidence:
                return phrase
    return None


NEAR_WORDS = ("little", "lil")  # a sentence with one of these and no wake phrase: logged as a near miss


def _note_near_miss(result: dict[str, Any]) -> None:
    """"hey little bot" heard as something else ("a little but", "hey little boat"): the word before "little" to
    the one after, with the recogniser's confidences, for the log. They are words of its grammar (the wake
    phrases, DISTRACTOR_WORDS, [unk]), never dictation (a parent said it misses some, 2026-10-29)."""
    items = [w for w in result.get("result") or [] if isinstance(w, dict)]
    toks = [str(w.get("word", "")).lower() for w in items]
    i = next((n for n, t in enumerate(toks) if t in NEAR_WORDS), None)
    if i is None:
        return
    lo, hi = max(0, i - 1), min(len(toks), i + 2)
    confs = "/".join(f"{float(items[n].get('conf', 1.0)):.2f}" for n in range(lo, hi))
    log.info("wake word: no wake phrase in '%s' (word confidence %s)", " ".join(toks[lo:hi]), confs)


def wake_phrase_end(result: dict[str, Any], words: Sequence[str],
                    min_confidence: float = 0.0) -> tuple[float | None, int]:
    """(Where the wake phrase ``words`` ends in a recogniser result, in the recogniser's seconds; how many
    words were heard after it). The time is None without word timings. Vosk counts its seconds from the
    recogniser's first sample, also across ``reset()``; a first word's start includes the silence before
    it, its end is accurate."""
    items = [w for w in result.get("result") or [] if isinstance(w, dict)]
    if items:
        toks = [str(w.get("word", "")).lower() for w in items]
        confs = [float(w.get("conf", 1.0)) for w in items]
    else:
        toks = str(result.get("text", "")).lower().split()
        confs = [1.0] * len(toks)
    ph, n = tuple(words), len(words)
    for i in range(len(toks) - n + 1):
        if n and tuple(toks[i:i + n]) == ph and min(confs[i:i + n]) >= min_confidence:
            after = len(toks) - i - n
            try:
                return float(items[i + n - 1]["end"]), after
            except (IndexError, KeyError, TypeError, ValueError):
                return None, after
    return None, 0


def wake_phrase_seconds(result: dict[str, Any], words: Sequence[str]) -> float | None:
    """How long it took to say the wake phrase ``words`` in a recogniser result, or None. The recogniser counts the
    silence before the first word of a sentence into it: such a first word is taken to be as long as the others."""
    items = [w for w in result.get("result") or [] if isinstance(w, dict)]
    toks = [str(w.get("word", "")).lower() for w in items]
    ph, n = tuple(words), len(words)
    for i in range(len(toks) - n + 1):
        if n and tuple(toks[i:i + n]) == ph:
            try:
                times = [(float(w["start"]), float(w["end"])) for w in items[i:i + n]]
            except (KeyError, TypeError, ValueError):
                return None
            took = times[-1][1] - times[0][0]
            if n > 1:
                rest = times[-1][1] - times[1][0]
                took = min(took, rest * n / (n - 1))
            return took if took > 0 else None
    return None


_ENDPOINT_RULE = re.compile(r"^--endpoint\.rule([234])\.min-trailing-silence=.*$", re.M)
ENDPOINT_STEPS = {"2": 0.0, "3": 0.1, "4": 0.25}  # the model's three "this much silence ends it" rules


def tuned_model_dir(src: Path, end_silence: float, root: Path) -> Path:
    """``src`` (a Vosk model) whose recogniser decides a phrase after ``end_silence`` seconds of silence: a folder in
    ``root`` with links to the model's files and its own ``conf/model.conf``. ``src`` itself if that can't be made."""
    conf = src / "conf" / "model.conf"
    dst = root / f"{src.name}-wake-{int(round(end_silence * 1000))}ms"
    try:
        text = conf.read_text(encoding="utf-8")
        rules = {n: f"--endpoint.rule{n}.min-trailing-silence={end_silence + step:.2f}"
                 for n, step in ENDPOINT_STEPS.items()}
        tuned = _ENDPOINT_RULE.sub(lambda m: rules.pop(m.group(1), m.group(0)), text)
        tuned = tuned.rstrip("\n") + "\n" + "".join(f"{line}\n" for line in rules.values())
        if (dst / "conf" / "model.conf").is_file() and (dst / "conf" / "model.conf").read_text("utf-8") == tuned:
            return dst
        (dst / "conf").mkdir(parents=True, exist_ok=True)
        for p in src.iterdir():
            if p.name != "conf" and not (dst / p.name).exists():
                (dst / p.name).symlink_to(p.resolve(), target_is_directory=p.is_dir())
        for p in (src / "conf").iterdir():
            if p.name != "model.conf" and not (dst / "conf" / p.name).exists():
                (dst / "conf" / p.name).symlink_to(p.resolve())
        (dst / "conf" / "model.conf").write_text(tuned, encoding="utf-8")
        return dst
    except OSError as e:
        log.warning("wake word: couldn't make the quicker model folder (%s); using the model as it is", e)
        return src


def wake_model_dir(config: Any) -> Path | None:
    """The model folder the wake word loads (the quicker copy with ``wake.end_silence_seconds``): the stop words load
    the same one, so the model in memory is shared."""
    wake = getattr(config, "wake", None)
    path = resolve_model_path(getattr(wake, "model_path", None))
    silence = getattr(wake, "end_silence_seconds", None)
    if path is None or not silence or not model_present(path):
        return path
    return tuned_model_dir(path, float(silence), Path(config.data_path) / "models")


class SaidName:
    """Finds a wake phrase of three words in the recogniser's words so far, without waiting for the end of the
    sentence: NAME_TIMES in a row and nobody talking any more, or NAME_TIMES_TALKING in a row. Measured with
    recordings of people and near misses ("hey little boat", "a little bottle"): see docs/EARS.md."""

    def __init__(self) -> None:
        self.reset()

    def step(self, words: Sequence[str], phrases: Sequence[tuple[str, tuple[str, ...]]], quiet: bool) -> bool:
        """``quiet``: nobody was talking during the last moments."""
        long = [p for p in phrases if len(p[1]) > 2]
        phrase = match_wake_phrase({"text": " ".join(words)}, long) if words else None
        self._times = 0 if phrase is None else self._times + 1 if phrase == self._phrase else 1
        self._phrase = phrase
        if self._times < NAME_TIMES or stop_command(words) is not None:  # "hey little bot stop": SaidStop's
            return False
        return quiet or self._times >= NAME_TIMES_TALKING

    def reset(self) -> None:
        self._phrase: str | None = None
        self._times = 0


class VoskKeywordRecognizer:
    """Vosk ``KaldiRecognizer`` restricted to a grammar (wake phrases + distractors + [unk])."""

    def __init__(self, model: Any, grammar: list[str], sample_rate: int = 16000) -> None:
        import vosk  # noqa: PLC0415 - optional dependency

        self.sample_rate = int(sample_rate)
        self._model = model  # keeps the shared model alive as long as this recogniser
        self._rec = vosk.KaldiRecognizer(model, float(self.sample_rate), json.dumps(grammar))
        self._rec.SetWords(True)

    def accept(self, pcm16: bytes) -> dict[str, Any] | None:
        if not self._rec.AcceptWaveform(pcm16):
            return None
        try:
            out = json.loads(self._rec.Result() or "{}")
        except ValueError:
            return None
        return out if isinstance(out, dict) else None

    def reset(self) -> None:
        self._rec.Reset()

    def finish(self) -> dict[str, Any] | None:
        """The result now, as if the utterance ended here (what follows starts a new one)."""
        try:
            out = json.loads(self._rec.FinalResult() or "{}")
        except ValueError:
            return None
        return out if isinstance(out, dict) else None

    def partial(self) -> str:
        try:
            out = json.loads(self._rec.PartialResult() or "{}")
        except ValueError:
            return ""
        return str(out.get("partial") or "") if isinstance(out, dict) else ""


class WakeWordService(Service):
    """``ctx.wake``: listens for the wake phrases in a background thread and starts live voice."""

    name = "wake"

    def __init__(self, ctx: Any, *, recognizer_factory: Callable[[int], KeywordRecognizer] | None = None,
                 allow_simulated_mic: bool = False, model_check_factory: Callable[[], Any] | None = None) -> None:
        super().__init__()
        self.ctx = ctx
        self.cfg = ctx.config.wake
        self._factory = recognizer_factory  # None: Vosk
        self._check_factory = model_check_factory  # None: littlebot/audio/oww.py with the files in data/wake
        self._oww: Any = None  # the trained model next to Vosk (wake.oww_mode), while it works
        self._allow_sim = allow_simulated_mic
        self.model_path: Path | None = resolve_model_path(self.cfg.model_path)
        self._sample_rate = int(ctx.config.audio.microphone.sample_rate or 16000)
        _, self._phrases, _ = build_grammar(self.cfg.phrases, distractors=False)
        self._video_phrases = self._phrases_for_videos()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: list[Subscription] = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # _cv guards the microphone hand-over (_holding / _audio_busy) and wakes the thread up.
        self._cv = threading.Condition()
        self._holding = False  # the listener thread has the microphone stream open
        self._audio_busy = False  # the AudioService needs the microphone (release_mic .. mic_free)
        self._busy_reason = ""
        self._triggered = False  # a wake phrase is being handled on the event loop
        self._cooldown_until = 0.0
        self._retry_at = 0.0
        self._mic_failures = 0  # in a row (only the first one is logged as a warning)
        self._recognizer: KeywordRecognizer | None = None
        self._fed = 0  # samples given to this recogniser so far: its word times count from its first one
        self._unavailable: tuple[str, str] | None = None  # (code, detail) while it can't work
        self._next_check = 0.0
        self._paused = "starting"
        self._listening = False
        self._listened_once = False
        self._relisten_note = False  # log "listening again" once after a wake phrase was handled
        self._gain = 1.0
        self._tasks: set[asyncio.Task[Any]] = set()
        self._attached: Any = None
        self.triggers = 0
        self.last_heard: dict[str, Any] | None = None
        self.video_ignored = 0  # phrases heard while a video played that didn't count (stricter rules)
        self.short_ignored = 0  # "hey bot" heard but not sure enough, with nobody in front of the camera
        self.rescued = 0  # Vosk wasn't sure, the trained model was (wake.oww_mode rescue)
        self.follow_ups = 0
        self._follow_up_until = 0.0  # monotonic: a follow-up (no wake word) counts until then
        self.ducks = 0
        self._duck_until = 0.0
        self._last_partial = ""
        self._recent_words: collections.deque[tuple[float, tuple[str, ...]]] = collections.deque(maxlen=8)
        self._through = False  # the microphone comes without what the speaker plays (audio.ears)
        self._through_noted = False
        self._played_at = float("-inf")  # the speaker last played something then (only with the ears)
        self._said_stop, self._said_name = SaidStop(), SaidName()
        self._lately = Lately()  # the words the ears spotted themselves, at the recogniser's times
        self._name_twice, self._stop_twice = SaidAgain(), SaidAgain()
        self._by_name = False  # the conversation going on was started by the wake phrase
        self._careful_until = float("-inf")
        self._stop_again_at = self._say_why_again_at = 0.0
        self.stops = 0
        self.last_stop: dict[str, Any] | None = None

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop.clear()
        self._paused = "starting"
        bus = self.ctx.bus
        if not self._subs:
            self._subs = [
                bus.subscribe(Topics.SETTINGS_CHANGED, self._on_setting),
                bus.subscribe(Topics.PRIVACY_CHANGED, lambda _e: self._poke()),
                bus.subscribe(Topics.STATE_CHANGED, lambda _e: self._poke()),
                bus.subscribe(CALL_ENDED_TOPIC, self._on_call_ended),
                bus.subscribe(SESSION_TOPIC, lambda e: None if e.get("active") else self._nobody_there(e)),
            ]
        audio = self.ctx.audio
        if audio is not None and hasattr(audio, "attach_background_listener"):
            audio.attach_background_listener(self)
            self._attached = audio
        self._start_model_check()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._main, name="littlebot-wake", daemon=True)
            self._thread.start()
        self._update_health()

    async def stop(self) -> None:
        self._stop.set()
        self._poke()
        thread = self._thread
        if thread is not None and thread.is_alive():
            await asyncio.to_thread(thread.join, 3.0)
        self._thread = None
        for t in list(self._tasks):
            t.cancel()
        if self._attached is not None:
            with contextlib.suppress(Exception):
                self._attached.detach_background_listener(self)
            self._attached = None
        for s in self._subs:
            s.cancel()
        self._subs.clear()
        oww, self._oww = self._oww, None
        if oww is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(oww.stop)
        self._recognizer = None
        self._paused, self._listening = "stopped", False
        self.set_status(ServiceStatus.STOPPED)

    def _on_setting(self, event: Event) -> None:
        if event.get("key") == "wake.enabled":
            log.info("wake word turned %s", "on" if event.get("value") else "off")
            self._poke()

    def _poke(self) -> None:
        with self._cv:
            self._cv.notify_all()

    # ------------------------------------------- the trained model next to Vosk
    def _start_model_check(self) -> None:
        """``wake.oww_mode`` shadow / confirm: start littlebot/audio/oww.py (it loads its files on its own thread)."""
        mode = getattr(self.cfg, "oww_mode", "off")
        if mode == "off" or self._oww is not None:
            return
        try:
            if self._check_factory is not None:
                oww = self._check_factory()
            else:
                from littlebot.audio.oww import SHADOW_FILE, WakeModelCheck  # noqa: PLC0415

                folder = Path(self.cfg.oww_model_dir).expanduser()
                if not folder.is_absolute():
                    folder = Path(self.ctx.config.data_path) / folder
                oww = WakeModelCheck(folder, journal=folder / SHADOW_FILE, mode=mode,
                                     peak_threshold=self.cfg.oww_peak_threshold,
                                     window_seconds=self.cfg.oww_window_seconds,
                                     wake_threshold=self.cfg.oww_primary_threshold)
            oww.start()
            self._oww = oww
        except Exception as e:  # noqa: BLE001 - the wake word goes on with Vosk alone
            log.warning("wake model: switched off (%s: %s); the wake word goes on as before, with Vosk alone",
                        type(e).__name__, e)
            self._oww = None

    def _model(self, what: str, *args: Any, **kw: Any) -> Any:
        """Call ``what`` on the model check; None when it is off. An error switches it off (one warning), never
        the wake word."""
        oww = self._oww
        if oww is None:
            return None
        try:
            if not oww.working:
                self._oww = None
                return None
            return getattr(oww, what)(*args, **kw)
        except Exception as e:  # noqa: BLE001
            self._oww = None
            with contextlib.suppress(Exception):
                oww.switch_off(f"{what} failed: {type(e).__name__}: {e}")
            with contextlib.suppress(Exception):
                oww.stop(0.0)
            return None

    def _wake_confidence(self, result: dict[str, Any], phrase: str) -> float:
        """The lowest word confidence of the wake phrase in Vosk's result (1.0 without word details)."""
        words = dict(self._phrases).get(phrase) or tuple(phrase.split())
        items = [w for w in result.get("result") or [] if isinstance(w, dict)]
        toks = [str(w.get("word", "")).lower() for w in items]
        n = len(words)
        best = 0.0
        for i in range(len(toks) - n + 1):
            if n and tuple(toks[i:i + n]) == tuple(words):
                best = max(best, min(float(items[j].get("conf", 1.0)) for j in range(i, i + n)))
        return best if items else 1.0

    def _model_allows(self, result: dict[str, Any], phrase: str, *, early: bool, video: bool) -> tuple[bool, Any]:
        """Tell the model check about Vosk's wake: (wake or not, the wake's id for the chat's outcome). Only
        ``confirm`` can say no: when the model's score is below ``wake.oww_threshold``. Without a score (the model
        is off, loading or slow) Vosk alone decides, as before."""
        if self._oww is None or phrase == FOLLOW_UP:
            return True, None
        conf = self._wake_confidence(result, phrase)
        if self.cfg.oww_mode == "confirm":
            score = self._model("score_now", self.cfg.oww_confirm_wait_seconds)
            if score is not None and score < self.cfg.oww_threshold:
                log.info("wake word: Vosk heard '%s' (word confidence %.2f) but the wake model's score %.2f is below "
                         "wake.oww_threshold %.2f: not waking", phrase, conf, score, self.cfg.oww_threshold)
                self._model("vosk_wake", conf, early=early, video=video, blocked=True, score=score)
                return False, None
        return True, self._model("vosk_wake", conf, early=early, video=video)

    async def _model_outcome(self, live: Any, wake_id: Any) -> None:
        """After the chat a wake started has ended: how it went (a real request, dismissed, nobody spoke), for the
        model check's journal. Numbers and fixed words only, never what was said."""
        from littlebot.audio.oww import call_outcome  # noqa: PLC0415

        deadline = time.monotonic() + OUTCOME_WAIT_SECONDS
        last: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            try:
                st = live.status()
            except Exception:  # noqa: BLE001
                return
            if not st.get("active"):
                last = st.get("last_call") or None
                break
        else:
            return
        turns = last.get("turns") if isinstance(last, dict) else None
        secs = last.get("seconds") if isinstance(last, dict) else None
        self._model("outcome", wake_id, call_outcome(last), turns=turns if isinstance(turns, int) else None,
                    seconds=float(secs) if isinstance(secs, (int, float)) else None)

    # ------------------------------------------------- AudioService hand-over
    def release_mic(self, reason: str) -> None:
        """The AudioService needs the microphone: stop reading and close the stream (blocking)."""
        t0 = time.monotonic()
        with self._cv:
            self._audio_busy, self._busy_reason = True, reason
            self._cv.notify_all()
            deadline = time.monotonic() + RELEASE_TIMEOUT
            while self._holding:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    log.warning("wake word: microphone not released within %.1fs (%s)", RELEASE_TIMEOUT, reason)
                    break
                self._cv.wait(remaining)
        waited = time.monotonic() - t0
        if waited >= SLOW_RELEASE_S:
            log.info("wake word: gave the microphone up after %d ms (%s)", int(waited * 1000), reason)

    def mic_free(self) -> None:
        with self._cv:
            self._audio_busy, self._busy_reason = False, ""
            self._cv.notify_all()

    # ------------------------------------------------------------ gates
    def enabled(self) -> bool:
        try:
            return bool(self.ctx.settings.get("wake.enabled", self.cfg.enabled))
        except Exception:  # noqa: BLE001
            return False

    def _check_available(self) -> tuple[str, str] | None:
        """(code, detail) when the wake word can't work on this robot, else None (cached)."""
        now = time.monotonic()
        if self._recognizer is not None or now < self._next_check:
            return self._unavailable if self._recognizer is None else None
        self._next_check = now + AVAILABILITY_RECHECK
        audio = self.ctx.audio
        if audio is None or not hasattr(audio, "background_input"):
            self._unavailable = ("no_audio", PAUSE_TEXT["no_audio"])
        elif self._factory is not None:
            self._unavailable = None
        elif not vosk_installed():
            self._unavailable = ("not_installed", "The offline speech recogniser (vosk) isn't installed: re-run "
                                 "scripts/install_pi.sh, or run .venv/bin/python -m pip install -e '.[local-stt]' "
                                 "and restart LittleBot.")
        elif not model_present(self.model_path):
            self._unavailable = ("model_missing", f"The wake-word model is missing ({self._model_label()}): run "
                                 ".venv/bin/python scripts/download_models.py vosk-en (40 MB). LittleBot picks it "
                                 "up within a few seconds.")
        else:
            self._unavailable = None  # (also after a failed load: _get_recognizer tries again)
        return self._unavailable

    def _model_label(self) -> str:
        p = self.model_path
        if p is None:
            return "wake.model_path is not set"
        with contextlib.suppress(ValueError):
            return str(p.relative_to(PROJECT_ROOT))
        return str(p)

    def _live_active(self) -> bool:
        from littlebot.assistant import voice_active  # noqa: PLC0415

        return voice_active(self.ctx)  # GPT-Live or the assistant (littlebot/assistant)

    def _pause_reason(self) -> str | None:
        """Why the listener must not listen right now (a PAUSE_TEXT code), or None."""
        ctx = self.ctx
        if self._stop.is_set():
            return "stopped"
        unavailable = self._check_available() is not None  # also while off: the page can say what's missing
        if not self.enabled():
            return "disabled"
        if unavailable:
            return "unavailable"
        try:
            if not ctx.privacy.microphone_enabled:
                return "microphone_off"
        except Exception:  # noqa: BLE001 - fail closed
            return "microphone_off"
        if self._triggered:
            return "starting_live"
        now = time.monotonic()
        if now < self._cooldown_until:
            return "cooldown"
        if now < self._retry_at:
            return "mic_error"
        if self._audio_busy:
            return "mic_in_use"
        if self._live_active():
            return "live_voice"
        if not self.cfg.during_videos and self._video_on():
            return "video"
        return None

    def _video_on(self) -> bool:
        try:
            return self.ctx.state.state == RobotState.PLAYING_MEDIA
        except Exception:  # noqa: BLE001
            return False

    def _phrases_for_videos(self) -> list[tuple[str, tuple[str, ...]]]:
        """The wake phrases that count while a video plays (``wake.video_phrases``; [] = all of them)."""
        _, wanted, _ = build_grammar(self.cfg.video_phrases, distractors=False)
        names = {p for p, _ in wanted}
        return [p for p in self._phrases if p[0] in names] if names else list(self._phrases)

    # ------------------------------------------------------------ the thread
    def _main(self) -> None:
        while not self._stop.is_set():
            try:
                reason = self._pause_reason()
                if reason is None:
                    rec = self._get_recognizer()
                    if rec is None:
                        reason = "unavailable"
                    else:
                        inp, reason = self._acquire()
                        if inp is not None:
                            started = time.monotonic()
                            try:
                                detected = self._listen(inp, rec)
                            finally:
                                self._release()
                            if not detected and time.monotonic() - started < MIN_LISTEN_SECONDS:
                                self._stop.wait(MIN_LISTEN_SECONDS)
                            continue
                self._set_paused(reason or "mic_in_use")
                if reason in _LONG_PAUSES:
                    self._recognizer = None  # frees the model unless the local STT also uses it
                with self._cv:
                    if not self._stop.is_set():
                        self._cv.wait(GATE_POLL_SECONDS)
            except Exception:  # noqa: BLE001 - the listener must survive anything
                log.exception("wake word listener failed; retrying in %.0fs", RETRY_SECONDS)
                self._listening = False
                self._stop.wait(RETRY_SECONDS)
        self._listening = False

    def _get_recognizer(self) -> KeywordRecognizer | None:
        if self._recognizer is not None:
            return self._recognizer
        try:
            if self._factory is not None:
                rec = self._factory(self._sample_rate)
            else:
                rec = self._vosk_recognizer()
        except Exception as e:  # noqa: BLE001 - unreadable model, missing library ...
            log.warning("wake word: could not load the speech model: %s", e)
            self._unavailable = ("load_failed", f"The wake-word model could not be loaded ({e}).")
            self._next_check = time.monotonic() + AVAILABILITY_RECHECK * 6
            return None
        if rec is None:
            return None
        self._recognizer, self._unavailable, self._fed = rec, None, 0
        return rec

    def _vosk_recognizer(self) -> KeywordRecognizer | None:
        assert self.model_path is not None
        t0 = time.monotonic()
        path = self.model_path
        if self.cfg.end_silence_seconds:
            path = tuned_model_dir(path, self.cfg.end_silence_seconds, Path(self.ctx.config.data_path) / "models")
        model = load_model(path)  # the stop words load the same folder (wake_model_dir): one model in memory
        known = None
        if hasattr(model, "vosk_model_find_word"):
            known = lambda w: model.vosk_model_find_word(w) >= 0  # noqa: E731
        also = STOP_PHRASES if self.cfg.stop_commands and self.ctx.config.audio.ears == "auto" else ()
        grammar, usable, dropped = build_grammar(self.cfg.phrases, known=known, distractors=self.cfg.distractors,
                                                 also=also)
        if dropped:
            log.warning("wake word: ignoring phrase(s) with words the model doesn't know: %s", ", ".join(dropped))
        if not usable:
            self._unavailable = ("no_phrases", "None of the wake phrases (wake.phrases) can be recognised with "
                                 "this model.")
            self._next_check = time.monotonic() + AVAILABILITY_RECHECK * 6
            return None
        self._phrases = usable
        self._video_phrases = self._phrases_for_videos()
        if self.cfg.during_videos and not self._video_phrases:
            log.warning("wake word: none of wake.video_phrases is a usable wake phrase; nothing counts during videos")
        rec = VoskKeywordRecognizer(model, grammar, self._sample_rate)
        log.info("wake word: model ready in %.1fs (%d phrases, %d words)", time.monotonic() - t0, len(usable),
                 len(grammar))
        return rec

    def _acquire(self) -> tuple[Any, str | None]:
        """The microphone backend, now marked as held by this thread; or (None, pause reason)."""
        audio = self.ctx.audio
        with self._cv:
            if self._stop.is_set():
                return None, "stopped"
            if self._audio_busy:
                return None, "mic_in_use"
            inp = audio.background_input() if audio is not None else None
            if inp is None:
                return None, "mic_in_use"
            if not getattr(inp, "real", False) and not self._allow_sim:
                return None, "no_microphone"
            self._holding = True
            return inp, None

    def _release(self) -> None:
        with self._cv:
            self._holding = False
            self._cv.notify_all()

    def _set_paused(self, reason: str) -> None:
        if reason != self._paused:
            if reason == "unavailable" and self.enabled():
                detail = (self._unavailable or ("", ""))[1]
                log.info("wake word unavailable: %s", detail)
            else:
                log.debug("wake word paused (%s)", reason)
            self._paused = reason
            self._update_health()

    def _refresh_gain(self) -> None:
        try:
            g = float(getattr(self.ctx.audio, "input_gain", 1.0))
            self._gain = g if 0.0 < g <= 8.0 else 1.0
        except (TypeError, ValueError):
            self._gain = 1.0

    def _muted(self) -> bool:
        audio = self.ctx.audio
        fn = getattr(audio, "mic_muted", None)
        try:
            return bool(fn()) if fn is not None else False
        except Exception:  # noqa: BLE001
            return False

    def _echo_cancelled(self) -> bool:
        """PipeWire's echo canceller takes LittleBot's own sound out of the microphone (AudioService)."""
        try:
            on = getattr(self.ctx.audio, "echo_cancelling", False)
            return bool(on() if callable(on) else on)
        except Exception:  # noqa: BLE001
            return False

    def _ears(self, where: str) -> bool:
        """LittleBot's own ears (``audio.ears``) take what the speaker plays out of the microphone: ``between``
        conversations (this listener's) or in ``calls``."""
        fn = getattr(self.ctx.audio, f"ears_{where}", None)
        try:
            return bool(fn()) if callable(fn) else False
        except Exception:  # noqa: BLE001
            return False

    def _earcon_on(self) -> bool:
        """``assistant.earcon``: the "listen" sound when the wake word is heard (wake.sound)."""
        return bool(getattr(getattr(self.ctx.config, "assistant", None), "earcon", True))

    def _listen(self, inp: Any, rec: KeywordRecognizer) -> bool:
        """Read and recognise until a wake phrase (True) or until something needs the mic (False)."""
        if isinstance(inp, SoundDeviceInput) and inp.status in (dev.STATUS_DISCONNECTED, dev.STATUS_UNAVAILABLE):
            dev.refresh_portaudio()  # find a re-plugged USB microphone (only while no stream is open)
        try:
            inp.open()
        except AudioDeviceError as e:
            self._mic_failed(f"could not open the microphone: {e}")
            return False
        if self._mic_failures:
            log.info("wake word: the microphone works again (after %d %s)", self._mic_failures,
                     "try" if self._mic_failures == 1 else "tries")
        self._mic_failures = 0
        rec.reset()
        self._forget_words()
        self._refresh_gain()
        self._through = bool(getattr(inp, "own_ears", False))
        self._listening, self._paused = True, ""
        if not self._listened_once:
            self._listened_once = True
            log.info("wake word: listening for %s", " / ".join(f"'{p}'" for p, _ in self._phrases))
        elif self._relisten_note:
            self._relisten_note = False
            log.info("wake word: listening again")
        else:
            log.debug("wake word: listening")
        if self._through and not self._through_noted:
            self._through_noted = True
            log.info("wake word: heard also while LittleBot plays something%s",
                     "; 'stop' ends its songs, stories and timers, 'stop the video' a video"
                     if self.cfg.stop_commands else "")
        self._update_health()
        pending: list[np.ndarray] = []
        pending_n = 0
        muted = False
        muted_since: float | None = None  # ignoring the microphone since (LittleBot making sound)
        sound_at = time.monotonic()  # the microphone last gave more than silence
        self._last_partial = ""
        heard = PreRoll(rec.sample_rate, PREROLL_MAX_SECONDS)  # the sentence being recognised (see _carry_from)
        next_gate = time.monotonic() + GATE_POLL_SECONDS
        try:
            while not self._stop.is_set() and not self._audio_busy:
                now = time.monotonic()
                if now >= next_gate:
                    if self._pause_reason() is not None or self._better_mic(inp, rec):
                        return False
                    self._refresh_gain()
                    next_gate = now + GATE_POLL_SECONDS
                try:
                    chunk = inp.read(READ_SECONDS)
                except AudioDeviceError as e:
                    self._mic_failed(f"the microphone stopped: {e}")
                    return False
                if chunk is None or not len(chunk):
                    if not inp.is_open:
                        return False  # closed under us (privacy switch, device gone)
                    continue
                if self._muted():  # LittleBot is making sound: never listen to itself
                    if not muted:
                        rec.reset()
                        self._forget_words()
                        pending, pending_n, muted = [], 0, True
                        heard.clear()
                        muted_since = now
                    elif muted_since is not None and now - muted_since >= MUTED_NOTE_SECONDS:
                        log.info("wake word: not listening for %.0f s: LittleBot counts as making sound (%s)",
                                 now - muted_since, self._output_note())
                        muted_since = None  # once per stretch
                    continue
                muted, muted_since = False, None
                if float(np.sqrt(np.mean(np.square(chunk, dtype=np.float64)))) >= SILENT_LEVEL:
                    sound_at = now
                elif now - sound_at >= SILENT_NOTE_SECONDS:
                    log.info("wake word: the microphone (%s) has given only silence for %.0f s",
                             getattr(inp, "device_name", None) or getattr(inp, "name", "?"), now - sound_at)
                    sound_at = now  # again after as long
                pending.append(chunk)
                pending_n += len(chunk)
                spotted = getattr(inp, "words", None)
                if spotted is not None:
                    self._lately.add(spotted, self._fed / rec.sample_rate + pending_n / inp.sample_rate)
                if pending_n < FEED_SAMPLES:
                    continue
                block = np.concatenate(pending) if len(pending) > 1 else pending[0]
                pending, pending_n = [], 0
                block = turned_up(inp, block, self._gain)
                if inp.sample_rate != rec.sample_rate:
                    block = dsp.resample(block, inp.sample_rate, rec.sample_rate)
                heard.add(self._fed, block)
                pcm = dsp.to_int16(block)
                if rec.sample_rate == RATE_16K:
                    self._model("feed", pcm)  # the trained model scores the same sound (on its own thread)
                result = rec.accept(pcm.tobytes())
                del pcm
                self._fed += len(block)
                del block
                self._note_words(result)
                video = self._video_on()
                playing = self._playing(inp, now)
                early = False  # heard in the words so far, before their sentence ended
                talking = False  # they went on talking after the wake phrase
                spotted_name: dict[str, Any] | None = None
                if self._through:
                    words = str((result or {}).get("text") or "").split() if result else self._so_far(rec)
                    quiet, at = self._quiet(inp), self._fed / rec.sample_rate
                    if self._stop_heard(words, inp, final=bool(result), quiet=quiet, at=at):
                        rec.reset()
                        heard.clear()
                        self._forget_words()
                        self._last_partial = ""
                        continue
                    spotted_name = self._spotted_name(words, inp, at, quiet, playing=playing)
                if spotted_name is not None:
                    result, early, talking = spotted_name, True, bool(spotted_name["going_on"])
                elif self._model_woke(inp, heard, rec.sample_rate, rec, video=video, playing=playing):
                    return True
                elif not result and self._through and (playing or not self.cfg.early):
                    # a song or a film may say it too, and "Hey LittleBot, stop" is no call: a little later, surer
                    if self._said_name.step(words, self._video_phrases if playing else self._phrases, quiet):
                        result, early, talking = self._finish(rec), True, not quiet
                        self._note_words(result)
                elif not result and not video and self.cfg.early:
                    result = self._early_result(rec)
                    early = bool(result)
                    self._note_words(result)
                if result:
                    self._said_name.reset()
                if not result:
                    if video and self.cfg.video_duck:
                        self._maybe_duck(rec)
                    continue
                self._last_partial = ""
                clean = self._through or self._echo_cancelled()  # what the speaker plays is taken out
                phrase = self._match_playing(result, inp) if playing else self._match(result, video and not self._through)
                if phrase is None and not video and not playing and not early:
                    phrase = FOLLOW_UP if self._follow_up(result) else None
                if phrase is None and not video and not playing:
                    phrase = self._rescue(self._note_unsure(result))
                if phrase is not None and not self._audio_busy and not self._stop.is_set():
                    wake_ok, wake_id = self._model_allows(result, phrase, early=early, video=video) \
                        if spotted_name is None else (True, None)
                    if not wake_ok:  # wake.oww_mode confirm, and the trained model doesn't agree
                        heard.decided()
                        continue
                    # During a video only when its sound is taken out of the microphone: else the soundtrack would be
                    # sent as their words. With PipeWire's echo cancelling (the video plays through the echo-cancelled
                    # speaker) the microphone was near silent under narration (0.0001 against 0.01; the robot,
                    # 2026-10-31), and "Hey little bot, stop the video." in one breath had lost "stop the video".
                    carry = None if video and not clean else \
                        self._carry_from(heard, result, phrase, rec.sample_rate, talking, inp)
                    self._detected(phrase, carry, early=early, wake_id=wake_id)
                    if carry is not None:
                        self._carry_on(inp, rec.sample_rate, carry)
                    return True
                if self._model_woke(inp, heard, rec.sample_rate, rec, sync=True, video=video, playing=playing):
                    return True  # Vosk missed it, the model didn't (asked before the sentence is forgotten)
                heard.decided()  # no wake phrase in that sentence: it is forgotten
            return False
        finally:
            self._listening = self._through = False
            pending.clear()
            heard.clear()
            t_close = time.monotonic()
            with contextlib.suppress(Exception):
                getattr(inp, "give_back", inp.close)()
            if time.monotonic() - t_close >= SLOW_RELEASE_S:
                log.info("wake word: closing the microphone took %d ms", int((time.monotonic() - t_close) * 1000))

    def _better_mic(self, inp: Any, rec: KeywordRecognizer) -> bool:
        """The microphone is worth opening again (EarsInput.better), and nobody is saying anything right now."""
        better = getattr(inp, "better", None)
        return better is not None and not self._making_sound() and not self._so_far(rec) and bool(better())

    def _early_result(self, rec: KeywordRecognizer) -> dict[str, Any] | None:
        """``wake.early``: the words so far hold a wake phrase: the recogniser's result now (its word confidences
        decide, as in a final result), not after the rest of their sentence."""
        partial, finish = getattr(rec, "partial", None), getattr(rec, "finish", None)
        if partial is None or finish is None:
            return None
        try:
            text = str(partial() or "")
        except Exception:  # noqa: BLE001
            return None
        if text == self._last_partial:
            return None
        self._last_partial = text
        words = text.split()
        if not any(tuple(words[i:i + len(ph)]) == ph for _, ph in self._phrases
                   for i in range(len(words) if len(ph) > 1 else 1)):  # "bot" alone only counts first
            return None
        try:
            return finish()
        except Exception:  # noqa: BLE001 - the final result still comes as before
            return None

    def _forget_words(self) -> None:
        """What was said until now is over and done with."""
        self._model("reset")
        self._recent_words.clear()
        self._said_stop.reset()
        self._said_name.reset()
        self._lately.clear()
        self._name_twice.reset()
        self._stop_twice.reset()

    # ------------------------------------------------------------ while something plays: LittleBot's own ears
    def _playing(self, inp: Any, now: float) -> bool:
        """The speaker plays something (or did a moment ago), and the microphone comes without it."""
        if self._through and bool(getattr(inp, "playing", False)):
            self._played_at = now
        return self._through and now - self._played_at < PLAYING_KEEP_SECONDS

    @staticmethod
    def _talked(inp: Any, seconds: float) -> bool:
        """Somebody in the room has been talking for ``seconds`` lately (not only the speaker)."""
        talked = getattr(inp, "talked", None)
        return talked is None or float(talked(HEARD_BACK_SECONDS)) >= seconds

    @staticmethod
    def _quiet(inp: Any) -> bool:
        """Nobody has been talking for a moment: what they said is all they said."""
        talked = getattr(inp, "talked", None)
        return talked is None or float(talked(STOP_QUIET_SECONDS)) <= 0.0

    @staticmethod
    def _so_far(rec: KeywordRecognizer) -> list[str]:
        """The recogniser's words for the sentence that is being said."""
        partial = getattr(rec, "partial", None)
        try:
            return str(partial() or "").split() if partial is not None else []
        except Exception:  # noqa: BLE001 - then the end of the sentence decides
            return []

    @staticmethod
    def _finish(rec: KeywordRecognizer) -> dict[str, Any] | None:
        """The recogniser's result for the sentence so far (its word times and how sure it is)."""
        finish = getattr(rec, "finish", None)
        return finish() if finish is not None else None

    def _spotted_name(self, words: list[str], inp: Any, now: float, quiet: bool, *,
                      playing: bool = True) -> dict[str, Any] | None:
        """LittleBot's name as the ears heard it themselves, made to look like a result of the recogniser
        (``going_on``: they went on talking after it). ``words``: the recogniser's, for the sentence so far;
        ``now``: in its seconds."""
        if not any(p == EARS_NAME for _, p in self._phrases):  # LittleBot goes by another name here
            return None
        careful = time.monotonic() < self._careful_until
        likely, at = self._lately.best("wake", now - SPOTTED_FOR_S)
        if likely < (CAREFUL_FAIRLY if careful else FAIRLY):
            return None
        pause = getattr(inp, "pause", None)
        begins = pause is None or float(pause(*(now - at + ago for ago in PAUSE_IN_S))) >= PAUSE_S
        if likely >= (CAREFUL_SURE if careful else NAME_CLEAR if begins else NAME_SURE):
            why = "sure"
        elif match_wake_phrase({"text": " ".join(words)}, self._phrases) is not None:
            why = "and so did the recogniser"
        else:
            times = self._name_twice.step(at) if begins else 0
            if times == 1:
                log.info("wake word: perhaps LittleBot's name (%.2f), but its ears aren't sure enough: it counts when "
                         "it is said again", likely)
            if times < 2:
                return None
            why = "said twice"
        goes_on = not quiet and now - at >= NAME_GOES_ON_S
        if not (quiet or goes_on) and (playing or not self.cfg.early):
            return None  # is it "Hey LittleBot, stop"? (with nothing playing there is nothing to stop: at once)
        if stop_command(words) is not None or self._lately.latest("stop", PERHAPS, at) is not None:
            return None  # "Hey LittleBot, stop"
        self._lately.clear()
        self._name_twice.reset()
        end = at - NAME_ENDS_S
        log.info("wake word: LittleBot's own ears heard its name (%.2f, %s)", likely, why)
        return {"text": " ".join(EARS_NAME), "going_on": goes_on,
                "result": [{"word": w, "conf": likely, "start": end, "end": end} for w in EARS_NAME]}

    def _spotted_stop(self, inp: Any, now: float, quiet: bool) -> StopCommand | None:
        """"Stop" or "be quiet" as the ears heard it themselves, when it was all they said."""
        if not quiet:
            return None
        kinds, since = ("stop", "quiet"), now - SPOTTED_FOR_S
        heard = [(at, SAID[kind]) for kind in kinds if (at := self._lately.latest(kind, STOP_SURE, since)) is not None]
        sure = bool(heard)
        if not sure:
            likely, at, kind = max((*self._lately.best(kind, since), kind) for kind in kinds)
            if likely < FAIRLY:
                return None
            heard = [(at, SAID[kind])]
        at, said = max(heard)
        named = self._lately.best("wake", at - SPOTTED_FOR_S, at)[0] >= PERHAPS
        talked = getattr(inp, "talked", None)
        if talked is not None and float(talked(SPOTTED_FOR_S)) > STOP_ALL_S * (2 if named else 1):
            return None  # part of something longer
        if not sure and self._stop_twice.step(at) < 2:
            return None
        return StopCommand("", named, said)

    def _match_playing(self, result: dict[str, Any], inp: Any) -> str | None:
        """The wake phrase in a final result while the speaker plays something that the ears take out."""
        phrase = match_wake_phrase(result, self._video_phrases, self.cfg.min_confidence)
        why = ""
        if phrase is not None and not self._talked(inp, WAKE_TALK_SECONDS):
            phrase, why = None, "nobody in the room was talking"
        if phrase is None:
            heard = match_wake_phrase(result, self._phrases, 0.0)
            if heard is None:
                _note_near_miss(result)
                return None
            self.video_ignored += 1
            if not why:
                why = ("only " + " / ".join(f"'{p}'" for p, _ in self._video_phrases) + " counts then"
                       if not any(p == heard for p, _ in self._video_phrases)
                       else f"word confidence below wake.min_confidence {self.cfg.min_confidence:g}")
            log.info("wake word: '%s' ignored while something plays (%s)", heard, why)
        return phrase

    def _stop_heard(self, words: list[str], inp: Any, *, final: bool, quiet: bool, at: float) -> bool:
        """"Stop", "be quiet", "stop the video" ... was all they said, and there is something it stops: stop it.
        ``at``: now, in the recogniser's seconds."""
        if not self.cfg.stop_commands:
            return False
        if final:
            self._said_stop.reset()
            command = stop_command(words)
        else:
            command = self._said_stop.step(words, quiet)
        if command is None:
            command = self._spotted_stop(inp, at, quiet)
        now = time.monotonic()
        if command is None or now < self._stop_again_at or not self._talked(inp, STOP_TALK_SECONDS):
            return False
        what = self._what_stops(command)
        loop = self._loop
        if what is None or loop is None or loop.is_closed():
            return False
        self._stop_again_at = now + STOP_AGAIN_SECONDS
        self.stops += 1
        self.last_stop = {"said": command.said, "what": what, "at": time.time()}
        log.info("wake word: heard '%s': stopping %s", command.said, _STOPPED[what])
        if what == "sound":
            with contextlib.suppress(Exception):
                self.ctx.audio.stop_output()  # at once; the rest on the event loop
        with contextlib.suppress(RuntimeError):  # loop closed meanwhile
            asyncio.run_coroutine_threadsafe(self._stop_it(what), loop)
        return True

    def _what_stops(self, command: StopCommand) -> str | None:
        """What ``command`` ends right now ("timer", "video", "sound", "game"), or None: nothing it is about."""
        ctx, about = self.ctx, command.about
        try:
            screens = ctx.screens
            if about in ("", "timer") and screens is not None and bool(getattr(screens, "ringing", False)):
                return "timer"
            if self._video_on():  # people talk to each other while a video plays: only by name
                return "video" if about == "video" or (command.named and about in ("", "sound")) else None
            if about in ("", "sound") and (self._making_sound() or self._activity_on()):
                return "sound"
            games = ctx.games
            if (about == "game" or (command.named and about == "")) and games is not None and games.active:
                return "game"
        except Exception:  # noqa: BLE001 - a missing part of the robot is nothing to stop
            log.debug("wake word: looking for what to stop failed", exc_info=True)
        return None

    def _making_sound(self) -> bool:
        return bool(getattr(self.ctx.audio, "making_sound", False))

    def _activity_on(self) -> bool:
        activities = self.ctx.activities
        return activities is not None and bool((activities.status() or {}).get("running"))

    async def _stop_it(self, what: str) -> None:
        ctx = self.ctx
        try:
            if what == "timer":
                ctx.screens.hush()
            elif what == "game":
                ctx.games.stop("asked to stop")
            elif what == "video":
                if not await ctx.media.hold("asked to stop"):  # paused: "Hey LittleBot, keep watching" goes on
                    await ctx.media.stop("asked to stop")
            else:
                await self._hush("asked to stop")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("wake word: stopping %s failed", _STOPPED.get(what, what))

    async def _hush(self, why: str) -> None:
        """End what LittleBot itself sings or says."""
        if self._activity_on():
            await self.ctx.activities.stop(why)
        self.ctx.audio.stop_output()

    def _match(self, result: dict[str, Any], video: bool) -> str | None:
        """The wake phrase in a final result; while a video plays only the video phrases, more confident."""
        if not video:
            phrase = match_wake_phrase(result, self._phrases, self.cfg.min_confidence)
            if phrase is None or len(phrase.split()) > 2:
                return phrase
            return self._single_ok(result, phrase) if len(phrase.split()) == 1 else self._short_ok(result, phrase)
        phrase = match_wake_phrase(result, self._video_phrases, self.cfg.video_min_confidence)
        if phrase is None:
            heard = match_wake_phrase(result, self._phrases, 0.0)
            if heard is not None:  # something like it, from the video or from a person
                self.video_ignored += 1
                why = ("only " + " / ".join(f"'{p}'" for p, _ in self._video_phrases) + " counts then"
                       if not any(p == heard for p, _ in self._video_phrases)
                       else f"word confidence below wake.video_min_confidence {self.cfg.video_min_confidence:g}")
                log.info("wake word: '%s' ignored while a video plays (%s)", heard, why)
        return phrase

    def _nobody_there(self, event: Event) -> None:
        """A chat ended. When LittleBot was called and then nobody said a word, nobody may have called it."""
        by_name, self._by_name = self._by_name, False
        if by_name and event.get("connected") and event.get("heard_user") is False:
            self._careful_until = time.monotonic() + CAREFUL_S
            log.info("wake word: nobody said anything in that conversation; for %.0f minutes LittleBot's own ears have "
                     "to be surer of its name", CAREFUL_S / 60)

    def _on_call_ended(self, event: Event) -> None:
        """A chat ended by itself (not "goodbye", "stop" or a hand-over): a follow-up may come for a moment."""
        self._nobody_there(event)
        reason = str(event.get("reason") or "")
        secs = float(self.cfg.follow_up_seconds)
        if secs > 0 and reason.startswith(FOLLOW_UP_AFTER):
            self._follow_up_until = time.monotonic() + secs

    def _follow_up(self, result: dict[str, Any]) -> bool:
        """Within ``wake.follow_up_seconds`` of a chat that ended by itself: a few words said by someone facing
        the camera start the next chat without the wake word."""
        if time.monotonic() > self._follow_up_until:
            return False
        if len(str(result.get("text", "")).split()) < int(self.cfg.follow_up_words):
            return False
        seen = getattr(getattr(self.ctx, "vision", None), "face_seen_within", None)
        try:
            facing = bool(seen(FOLLOW_UP_FACE_S)) if seen is not None else False
        except Exception:  # noqa: BLE001 - no camera: no follow-ups
            facing = False
        if not facing:
            return False
        self._follow_up_until = 0.0  # once
        self.follow_ups += 1
        log.info("wake word: a follow-up (words right after the last chat, someone facing the camera)")
        return True

    def _short_ok(self, result: dict[str, Any], phrase: str) -> str | None:
        """"hey bot": sure enough (``wake.short_min_confidence``), or someone's face is in front of the camera."""
        if match_wake_phrase(result, [(phrase, tuple(phrase.split()))], self.cfg.short_min_confidence) == phrase:
            return phrase
        seen = getattr(getattr(self.ctx, "vision", None), "face_seen_within", None)
        try:
            face = bool(seen(self.cfg.short_face_seconds)) if seen is not None else False
        except Exception:  # noqa: BLE001 - no camera: only a sure "hey bot" counts
            face = False
        if face:
            log.info("wake word: '%s' (not so sure, but someone is in front of the camera)", phrase)
            return phrase
        self.short_ignored += 1
        log.info("wake word: '%s' ignored (word confidence below wake.short_min_confidence %.2f and nobody in "
                 "front of the camera)", phrase, self.cfg.short_min_confidence)
        return None

    def _single_ok(self, result: dict[str, Any], phrase: str) -> str | None:
        """"bot" alone: only as the first word heard after a pause ("Bot, what time is it?", not "the bot I
        made"), sure of it (``wake.short_min_confidence``; a face doesn't make up for it, as "But I..." is heard
        as an unsure "bot"), and not while Spotify plays (songs say "but" a lot)."""
        toks, confs = _heard_words(result)
        if not toks or toks[0] != phrase:
            why = "not the first word heard"
        elif confs[0] < self.cfg.short_min_confidence:
            why = f"word confidence {confs[0]:.2f} below wake.short_min_confidence {self.cfg.short_min_confidence:.2f}"
        elif self._music_on():
            why = "music is playing"
        else:
            return phrase
        self.short_ignored += 1
        log.info("wake word: '%s' ignored (%s)", phrase, why)
        return None

    def _music_on(self) -> bool:
        try:
            from littlebot.skills.spotify import get_spotify  # noqa: PLC0415

            sp = get_spotify(self.ctx)
            return bool(sp is not None and sp.playing())
        except Exception:  # noqa: BLE001 - no Spotify: no music to hear
            return False

    def _output_note(self) -> str:
        fn = getattr(self.ctx.audio, "output_note", None)
        try:
            return str(fn()) if fn is not None else "the speaker is busy"
        except Exception:  # noqa: BLE001 - only for the log
            return "the speaker is busy"

    def _note_unsure(self, result: dict[str, Any]) -> str | None:
        """A wake phrase heard, but not sure enough of it (a word below ``wake.min_confidence``, an unsure "hey bot",
        "bot" not first): say so in the log (else silent). The phrase heard, or None."""
        heard = match_wake_phrase(result, self._phrases, 0.0)
        if heard is None:
            _note_near_miss(result)
            return None
        self._model("vosk_unsure")
        words = [w for w in result.get("result") or [] if isinstance(w, dict)]
        confs = [float(w.get("conf", 1.0)) for w in words if str(w.get("word", "")).lower() in heard.split()]
        log.info("wake word: heard '%s' but not sure enough (word confidence %.2f, wake.min_confidence %.2f)",
                 heard, min(confs, default=0.0), self.cfg.min_confidence)
        return heard

    def _model_woke(self, inp: Any, heard: PreRoll, rate: int, rec: KeywordRecognizer | None = None, *,
                    sync: bool = False, video: bool = False, playing: bool = False) -> bool:
        """``wake.oww_mode: primary``: the trained model's score went over ``wake.oww_primary_threshold``: the call
        starts as for Vosk's early wake, with what was said from where the phrase ended (Vosk is the backup).
        ``sync``: first let the model score the sound so far (Vosk is about to forget that sentence).
        ``wake.oww_primary_agree``: only with a second opinion (``_second_opinion``)."""
        if getattr(self.cfg, "oww_mode", "off") != "primary" or self._audio_busy or self._stop.is_set():
            return False
        if video and not (self._through or self._echo_cancelled()):
            return False  # the soundtrack is in the microphone: Vosk's whole phrase only (_match)
        if playing and not self._talked(inp, WAKE_TALK_SECONDS):
            return False  # nobody in the room said it: the song, the story or the film did
        if sync:
            self._model("score_now", self.cfg.oww_confirm_wait_seconds)
        if video or playing:  # VIDEO_MODEL_SCORE: surer, and Vosk heard part of the phrase too
            hit = self._model("take_wake", agree=lambda: self._second_opinion(rec, face=False),
                              min_score=max(float(self.cfg.oww_primary_threshold), VIDEO_MODEL_SCORE))
        else:
            agree = (lambda: self._second_opinion(rec)) if getattr(self.cfg, "oww_primary_agree", True) else None
            hit = self._model("take_wake", agree=agree)
        if hit is None:
            return False
        ago, _score, wake_id = hit
        carry = self._carry_at(heard, max(0, self._fed - int(ago)), rate, MODEL_PHRASE, inp=inp)
        self._detected(MODEL_PHRASE, carry, early=True, wake_id=wake_id)
        self._carry_on(inp, rate, carry)
        return True

    def _note_words(self, result: dict[str, Any] | None) -> None:
        """Keep the words of a recogniser result a moment (``_second_opinion``)."""
        if result:
            self._recent_words.append((time.monotonic(), tuple(_heard_words(result)[0])))

    def _second_opinion(self, rec: KeywordRecognizer | None, *, face: bool = True) -> str | None:
        """What else says a model wake is real: Vosk heard a word of a wake phrase ("little", "lil", "bot"), sure
        of it or not, in its words so far or in the last AGREE_SECONDS; or someone's face is in front of the camera
        (``wake.short_face_seconds``). None: nothing did. On its own the model woke LittleBot about 50 times in a
        day on a cricket game, the TV and the room's noise, nobody speaking after (the robot, 2026-11-03), and
        Vosk heard nothing of a wake phrase in those; it does hear part of one when someone says it."""
        words = {w for _, ph in self._phrases for w in ph} - {"hey", "okay"}  # the greeting alone is no part of a wake phrase
        heard: list[str] = []
        partial = getattr(rec, "partial", None)
        if partial is not None:
            with contextlib.suppress(Exception):
                heard = str(partial() or "").split()
        now = time.monotonic()
        heard += [w for t, toks in self._recent_words if now - t <= AGREE_SECONDS for w in toks]
        if words.intersection(heard):
            return "Vosk"
        if face and self._face_seen(self.cfg.short_face_seconds):
            return "a face"
        return None

    def _face_seen(self, seconds: float) -> bool:
        """Someone's face was in front of the camera in the last ``seconds`` (False without a camera)."""
        seen = getattr(getattr(self.ctx, "vision", None), "face_seen_within", None)
        try:
            return bool(seen(seconds)) if seen is not None else False
        except Exception:  # noqa: BLE001 - no camera: nobody seen
            return False

    def _rescue(self, heard: str | None) -> str | None:
        """``wake.oww_mode: rescue``: Vosk heard ``heard`` but wasn't sure of it; a high enough score of the trained
        model just before wakes it all the same ("hey little bot" heard as an unsure "hey bot" while the model
        scored 0.79; the robot, 2026-11-02). Not while music plays (songs say "but" a lot)."""
        if heard is None or getattr(self.cfg, "oww_mode", "off") != "rescue" or self._music_on():
            return None
        score = self._model("score_now", self.cfg.oww_confirm_wait_seconds, self.cfg.oww_rescue_seconds)
        if score is None or score < self.cfg.oww_rescue_threshold:
            return None
        self.rescued += 1
        log.info("wake word: Vosk wasn't sure of '%s', but the wake model's score is %.2f (wake.oww_rescue_threshold "
                 "%.2f): waking", heard, score, self.cfg.oww_rescue_threshold)
        return heard

    def _maybe_duck(self, rec: KeywordRecognizer) -> None:
        """``wake.video_duck``: the words so far end in "hey": turn the video down while the rest is said."""
        partial = getattr(rec, "partial", None)
        if partial is None:
            return
        try:
            text = str(partial() or "")
        except Exception:  # noqa: BLE001
            return
        if text == self._last_partial:
            return
        self._last_partial = text
        words = text.split()
        leads = {ph[0] for _, ph in self._video_phrases}
        now = time.monotonic()
        if not words or words[-1] not in leads or now < self._duck_until:
            return
        media = self.ctx.media
        secs = float(self.cfg.video_duck_seconds)
        try:
            ok = bool(media is not None and media.duck(float(self.cfg.video_duck_volume), secs))
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            self._duck_until = now + secs
            self.ducks += 1
            log.debug("wake word: heard '%s' during a video; turned it down for %.1f s", words[-1], secs)

    def _quiet_level(self) -> float:
        try:
            return float(self.ctx.config.audio.microphone.vad_threshold) * QUIET_RATIO
        except (AttributeError, TypeError, ValueError):
            return 0.015 * QUIET_RATIO

    def _carry_from(self, heard: PreRoll, result: dict[str, Any], phrase: str, rate: int,
                    talking: bool = False, inp: Any = None) -> SpeechCarry:
        """What was said with the wake phrase, for the call: the sentence after it (by the recogniser's word
        times; the whole sentence when there are none)."""
        words = dict(self._phrases).get(phrase) or tuple(phrase.split())
        end, after = wake_phrase_end(result, words, self.cfg.min_confidence)
        cut = None if end is None else max(0, int((end - WAKE_CUT_MARGIN) * rate))
        return self._carry_at(heard, cut, rate, phrase, kept_talking=after > 0 or talking or phrase == FOLLOW_UP,
                              seconds=wake_phrase_seconds(result, words), inp=inp)

    def _carry_at(self, heard: PreRoll, cut: int | None, rate: int, phrase: str, *,
                  kept_talking: bool = False, seconds: float | None = None, inp: Any = None) -> SpeechCarry:
        """The carry: what was heard before sample ``cut`` is the wake phrase, the rest is what they said after."""
        carry = SpeechCarry(rate, phrase=phrase, quiet_level=self._quiet_level(),
                            kept_talking=kept_talking, keep_voice=self._voices_on())
        before = heard.before(cut)
        carry.keep_wake_phrase(before)  # who said it (littlebot/voices/call.py); only with keep_voice
        # the assistant's speech-to-text hears it whole, then takes it off the words; and it tells whose voice counts
        carry.keep_phrase(before, None if seconds is None else seconds + PHRASE_MARGIN_S)
        talked_before = getattr(inp, "talked_before", None)  # (only LittleBot's ears know when somebody talks)
        if talked_before is not None and cut is not None:
            began = (self._fed - cut) / float(rate) + (PHRASE_S if seconds is None else seconds) + PHRASE_MARGIN_S
            carry.company = talked_before(began, COMPANY_S)
        for block in heard.since(cut):
            carry.add(block)
        heard.clear()
        carry.lead_s = carry.seconds
        return carry

    def _voices_on(self) -> bool:
        """"Recognise family voices" is on: the carry also keeps the wake phrase, to tell who said it."""
        try:
            return bool(getattr(self.ctx.privacy, "voice_recognition_enabled", False))
        except Exception:  # noqa: BLE001 - fail closed
            return False

    def _carry_on(self, inp: Any, rate: int, carry: SpeechCarry) -> None:
        """After the wake phrase: keep what they say for the call until live voice takes the microphone
        (``release_mic``; while they talk, at their next pause), it can't start (the carry is dropped) or
        CARRY_WAIT_SECONDS. What the microphone hears while LittleBot makes a sound (the earcon) is left out."""
        deadline = time.monotonic() + CARRY_WAIT_SECONDS
        carry.heard_until = getattr(inp, "heard_until", None)
        why = ""
        asked: float | None = None  # when live voice asked for the microphone
        when = ""
        muted = False
        try:
            while carry.is_open:
                now = time.monotonic()
                if self._audio_busy:  # hand it over at a pause (or while LittleBot's own sound is left out anyway)
                    asked = now if asked is None else asked
                    if carry.taker_listens:
                        if not carry.behind or now - asked >= CATCH_UP_SECONDS:
                            when = " at once (the call's microphone was open already)"
                            break
                    elif muted or carry.quiet_s >= HANDOVER_QUIET_SECONDS:
                        if now - asked >= 0.05:
                            when = f" at a pause ({int((now - asked) * 1000)} ms after it asked)"
                        break
                    elif now - asked >= HANDOVER_WAIT_SECONDS:
                        when = f" while they were still talking (no pause within {HANDOVER_WAIT_SECONDS:g} s)"
                        break
                if self._stop.is_set() or not self._mic_allowed():
                    carry.drop("stopped" if self._stop.is_set() else "microphone off")
                    return
                if now >= deadline:
                    why = f"live voice didn't take the microphone within {CARRY_WAIT_SECONDS:g} s"
                    break
                try:
                    chunk = inp.read(READ_SECONDS)
                except AudioDeviceError as e:
                    self._mic_failed(f"the microphone stopped: {e}")
                    why = "the microphone stopped"
                    break
                if chunk is None or not len(chunk):
                    if not inp.is_open:
                        why = "the microphone was closed"
                        break
                    continue
                until = getattr(inp, "heard_until", None)
                if until is not None:
                    carry.heard_until = until
                # LittleBot's own sound (the earcon) is never carried; with echo cancelling, or its own ears, it is
                # taken out of the microphone already, and the earcon can play while they go on with their question
                muted = self._muted() and not (self._echo_cancelled() or getattr(inp, "own_ears", False))
                if muted:
                    continue
                chunk = turned_up(inp, chunk, self._gain)
                if inp.sample_rate != rate:
                    chunk = dsp.resample(chunk, inp.sample_rate, rate)
                carry.add(chunk, getattr(inp, "talking", None))
                if rate == RATE_16K:
                    self._model("feed", dsp.to_int16(chunk))  # the model's score just after the wake (shadow)
        finally:
            done = time.monotonic()
            if not why:
                busy = self._busy_reason
                why = ("live voice took the microphone" if busy in ("", "lent")
                       else f"the microphone was needed ({busy})") + when
            carry.seal(why)
            if not carry.dropped:
                log.info("wake word: kept %.1f s of what they said for live voice (%.1f s of it speech, %.1f s "
                         "said with the wake phrase); %s %d ms after the wake phrase", carry.seconds,
                         carry.speech_seconds, carry.lead_s, why, int((done - carry.heard_at) * 1000))

    def _mic_allowed(self) -> bool:
        try:
            return bool(self.ctx.privacy.microphone_enabled)
        except Exception:  # noqa: BLE001 - fail closed
            return False

    def _mic_failed(self, why: str) -> None:
        self._mic_failures += 1
        (log.warning if self._mic_failures == 1 else log.debug)("wake word: %s; retrying every %.0fs", why,
                                                                RETRY_SECONDS)
        self._retry_at = time.monotonic() + RETRY_SECONDS
        audio = self.ctx.audio
        with contextlib.suppress(Exception):
            audio._publish_device("microphone")  # noqa: SLF001 - keep the dashboard's device status fresh

    # ------------------------------------------------------------ detection
    def _detected(self, phrase: str, carry: SpeechCarry | None = None, *, early: bool = False,
                  wake_id: Any = None) -> None:
        """Runs in the listener thread (which then keeps ``carry`` filled until live voice takes the
        microphone): hand over to the loop. ``early``: heard in the words so far (``wake.early``)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            if carry is not None:
                carry.drop("no event loop")
            return
        with self._cv:
            self._triggered = True
        self.triggers += 1
        self._by_name = phrase != FOLLOW_UP
        self.last_heard = {"phrase": phrase, "at": time.time(), "result": "starting", "detail": None}
        log.info("wake word heard (phrase=%s%s)", phrase, ", before the sentence ended" if early else "")
        try:
            asyncio.run_coroutine_threadsafe(self._handle(phrase, carry, early=early, wake_id=wake_id), loop)
        except RuntimeError:  # loop closed meanwhile
            if carry is not None:
                carry.drop("no event loop")
            with self._cv:
                self._triggered = False

    async def _handle(self, phrase: str, carry: SpeechCarry | None = None, *, early: bool = False,
                      wake_id: Any = None) -> None:
        ctx = self.ctx
        outcome_noted = wake_id is None
        entered = False
        video: str | None = None
        started = False
        try:
            with contextlib.suppress(Exception):
                ctx.bus.publish(WAKE_TOPIC, {"phrase": phrase}, source="wake")
            if self._making_sound():  # heard through its own song or story: that ends now
                try:
                    await self._hush("called")
                except Exception:  # noqa: BLE001 - live voice stops it in any case
                    log.exception("wake word: stopping what LittleBot was saying failed")
            video = await self._pause_video()  # first: the earcon is then heard over a quiet speaker
            with contextlib.suppress(Exception):
                entered = ctx.state.state != RobotState.LISTENING and ctx.state.transition(RobotState.LISTENING,
                                                                                          "wake word")
            from littlebot.assistant import voice_front  # noqa: PLC0415

            live = voice_front(ctx)  # the assistant (assistant.pipeline) or GPT-Live
            earcon_volume: float | None = None
            sound = self.cfg.sound if self._earcon_on() else ""
            deciding = carry is not None and early and not carry.kept_talking and bool(sound)
            # EARLY_START: the assistant listens at once, while it is not known yet whether they go on talking, and
            # plays the earcon itself if they wait for it (_earcon_in_call)
            later = (deciding and video is None and live is not None
                     and (self._echo_cancelled() or self._ears("calls"))
                     and callable(getattr(live, "play_earcon", None)))
            if deciding and not later:
                ec = self._echo_cancelled() or self._ears("between")
                quiet = EARCON_QUIET_SECONDS if ec else EARCON_QUIET_NO_EC_SECONDS
                carry.kept_talking = await self._talk_goes_on(carry, quiet)
                earcon_volume = EARCON_OVER_SPEECH_VOLUME if ec else None  # they may start as it plays
            if later:
                carry.levels_wanted = True  # the call's microphone says how loud they are once it took over
            elif not sound:
                pass  # no earcon at all (assistant.earcon off): the face shows it is listening
            elif carry is not None and carry.kept_talking:
                # They asked in the same breath and wait for the answer, not for a sound; a sound now would also
                # hide what they say next (half-duplex). The face shows it is listening.
                log.info("wake word: no earcon, they kept talking (%.1f s said after the wake phrase)", carry.seconds)
            else:
                if video is not None:
                    await self._speaker_free()
                await self._play(sound, volume=earcon_volume)
            if live is None:
                res: dict[str, Any] = {"ok": False, "error": "unavailable",
                                       "detail": "Live voice isn't available on this robot."}
            else:
                log.info("wake word: starting %s", "the assistant" if live is getattr(ctx, "assistant", None)
                         else "live voice")
                res = await live.start_session(parent_present=True, carry=carry)
            if res.get("ok"):
                started = True  # the call has the carry now (it drops it when it ends)
                log.info("wake word: live voice started; connecting")
                self._note("started")
                if later:
                    self._spawn(self._earcon_in_call(live, carry))
                self._spawn(self._watch_connect(live))
                if not outcome_noted:
                    outcome_noted = True
                    self._spawn(self._model_outcome(live, wake_id))
                if video is not None or self._video_held():
                    self._spawn(self._after_video_chat(live, paused_now=video is not None))
                return
            error, detail = str(res.get("error") or "failed"), str(res.get("detail") or "")
            if carry is not None:
                carry.drop("live voice could not start")  # what they said is forgotten, never sent
            log.warning("wake word: live voice could not start (%s%s)", error, f": {detail}" if detail else "")
            self._note("blocked", error=error, detail=detail)
            if entered:
                ctx.state.release(RobotState.LISTENING, "wake word: live voice could not start")
            await self._play("uhoh", "error sound")
            await self._say_why()
            if video is not None:
                await self._resume_video("live voice could not start")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("wake word: starting live voice failed")
            if carry is not None and not started:
                carry.drop("live voice failed")
            self._note("failed", error=type(e).__name__, detail=str(e))
            if entered:
                with contextlib.suppress(Exception):
                    ctx.state.release(RobotState.LISTENING, "wake word: live voice failed")
            await self._play("uhoh", "error sound")
            if video is not None:
                await self._resume_video("live voice failed")
        finally:
            if not outcome_noted:
                self._model("outcome", wake_id, "not_started")
            if carry is not None and not started:
                carry.drop("live voice did not start")
            with self._cv:
                self._triggered = False
                self._relisten_note = True
                self._cooldown_until = time.monotonic() + float(self.cfg.cooldown_seconds)
                self._cv.notify_all()

    @staticmethod
    async def _talk_goes_on(carry: SpeechCarry, quiet: float = EARCON_QUIET_SECONDS) -> bool:
        """Heard early: do they go on talking after the wake phrase (more speech in the carry), or wait for the
        sound (``quiet`` seconds of quiet)? Not counting the wake phrase's own tail (carry.TAIL_SECONDS)."""
        start = carry.talk_seconds
        deadline = time.monotonic() + TALK_WAIT_SECONDS
        while (carry.is_open or (getattr(carry, "levels_wanted", False) and not carry.dropped)) \
                and time.monotonic() < deadline:
            if carry.talk_seconds - start >= TALK_SPEECH_SECONDS:
                return True
            if carry.quiet_s >= quiet:
                return False
            await asyncio.sleep(0.02)
        return carry.talk_seconds - start >= TALK_SPEECH_SECONDS or time.monotonic() >= deadline

    async def _earcon_in_call(self, live: Any, carry: SpeechCarry) -> None:
        """EARLY_START: the assistant listens already; the earcon through its own speaker stream once they wait for
        it (never when they go on talking)."""
        try:
            carry.kept_talking = await self._talk_goes_on(carry, EARCON_QUIET_SECONDS)
        finally:
            carry.levels_wanted = False
        if carry.dropped:
            return
        if carry.kept_talking:
            log.info("wake word: no earcon, they kept talking (the assistant was listening already)")
            return
        played = False
        with contextlib.suppress(Exception):
            played = bool(live.play_earcon(self.cfg.sound, volume=EARCON_OVER_SPEECH_VOLUME))
        log.info("wake word: they waited: earcon %s", "played by the assistant" if played else "not played (no call)")

    async def _watch_connect(self, live: Any) -> None:
        """Live voice connects in the background: an "uhoh" if that fails, so the child knows."""
        timeout = float(getattr(self.ctx.config.chatgpt, "live_connect_timeout_seconds", 20.0)) + CONNECT_GRACE_SECONDS
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(0.25)
            try:
                st = live.status()
            except Exception:  # noqa: BLE001
                return
            if st.get("active"):
                if st.get("phase") not in (None, "connecting"):
                    ms = st.get("connect_ms")
                    log.info("wake word: live voice connected%s", f" in {ms} ms" if ms is not None else "")
                    self._note("connected")
                    return
                continue
            last = st.get("last_call") or {}
            if not last.get("connected"):
                why = last.get("error") or last.get("ended_reason") or "ended before connecting"
                log.warning("wake word: live voice did not connect (%s)", why)
                self._note("failed", error="not_connected", detail=str(why))
                await self._play("uhoh", "error sound")
                await self._say_why()
            return
        log.warning("wake word: live voice still connecting after %.0f s", timeout)

    # ------------------------------------------------------------ a video playing
    async def _pause_video(self) -> str | None:
        """A video is playing: pause it for the chat (position kept, the face back). Its title, else None."""
        media = self.ctx.media
        if media is None or not hasattr(media, "hold") or not self._video_on():
            return None
        try:
            st = media.status()
            if st.get("held") or st.get("state") not in ("loading", "playing", "paused"):
                return None
            ok = await media.hold("wake word", wait=float(self.cfg.video_pause_wait_seconds))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - live voice still starts (it then stops the video)
            log.exception("wake word: pausing the video failed")
            return None
        if not ok:
            return None
        title = str((st.get("item") or {}).get("title") or "the video")
        log.info("wake word: the video is paused for the chat")
        heard = self.last_heard
        if heard is not None:
            heard["video"] = title
        return title

    async def _after_video_chat(self, live: Any, *, paused_now: bool = True) -> None:
        """A chat while a video is paused for one. Asked to keep watching: it carries on (also when the call
        ended before the voice's goodbye). For the chat that paused it (``paused_now``): nobody said anything in
        it (it didn't connect, or most likely the wake word heard the video itself, ``wake.video_no_words_seconds``)
        also carries on with it. Otherwise it waits (live voice handles "keep watching" / "stop the video") and
        stops ``media.chat_pause_minutes`` after the chat."""
        no_words = float(self.cfg.video_no_words_seconds) if paused_now else 0.0
        connected_at: float | None = None
        while True:
            await asyncio.sleep(0.25)
            try:
                st = live.status()
            except Exception:  # noqa: BLE001
                return
            if not st.get("active"):
                if (st.get("last_call") or {}).get("handing_over"):
                    continue  # it starts what the voice has promised: perhaps this very video, once the speaker is free
                break
            if st.get("phase") in (None, "connecting"):
                continue
            connected_at = connected_at or time.monotonic()
            if no_words > 0 and st.get("heard_user") is False and time.monotonic() - connected_at >= no_words:
                log.info("wake word: nobody spoke within %.0f s of the call that paused the video; ending it",
                         no_words)
                await live.stop_session(NO_WORDS_REASON)
                break
        try:
            last = live.status().get("last_call") or {}
        except Exception:  # noqa: BLE001
            return
        if last.get("video") == "resume":  # asked for in the chat (also if it ended before the voice's goodbye)
            await self._resume_video("they asked to keep watching")
        elif paused_now and (last.get("heard_user") is False or last.get("connected") is False):
            await self._resume_video("nobody spoke in the chat" if last.get("connected") is not False
                                     else "live voice did not connect")

    def _video_held(self) -> bool:
        media = self.ctx.media
        try:
            return bool(media is not None and (media.status() or {}).get("held"))
        except Exception:  # noqa: BLE001
            return False

    async def _resume_video(self, why: str) -> None:
        """Carry on with a video paused for a chat (if it still is)."""
        media = self.ctx.media
        try:
            if media is None or not (media.status() or {}).get("held"):
                return
            ok = await media.resume()
            if not ok and not (media.status() or {}).get("held"):
                return  # carried on (the voice's hand-over) or stopped meanwhile
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("wake word: carrying on with the video failed")
            return
        log.info("wake word: %s; the video %s", why, "carries on" if ok else "couldn't carry on (it stays paused)")

    async def _speaker_free(self) -> None:
        """Wait (briefly) until the speaker the video's browser had plays again. Never raises."""
        back = getattr(self.ctx.audio, "speaker_back", None)
        if back is None:
            return
        t0 = time.monotonic()
        try:
            ok = await asyncio.wait_for(back(VIDEO_SPEAKER_WAIT_SECONDS), VIDEO_SPEAKER_WAIT_SECONDS + 1.0)
        except asyncio.CancelledError:
            raise
        except Exception:  # the earcon is tried anyway
            log.debug("wake word: waiting for the speaker failed", exc_info=True)
            return
        took = int((time.monotonic() - t0) * 1000)
        if not ok:
            log.warning("wake word: the speaker was still busy %d ms after the video closed", took)
        elif took >= 300:
            log.info("wake word: the speaker was free %d ms after the video closed", took)

    async def _play(self, name: str, what: str = "earcon", *, volume: float | None = None) -> bool:
        """Play ``name`` (``volume``: x the volume) and log whether it was heard (and if not, why). Never raises,
        never hangs."""
        audio = self.ctx.audio
        if not name:
            return False
        if audio is None:
            log.warning("wake word: %s '%s' not played (no audio system)", what, name)
            return False
        try:
            play = audio.play_sound(name) if volume is None else audio.play_sound(name, volume=volume)
            ok = bool(await asyncio.wait_for(play, EARCON_TIMEOUT))
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            log.warning("wake word: %s '%s' not played within %.0f s (the speaker seems stuck); going on",
                        what, name, EARCON_TIMEOUT)
            return False
        except Exception as e:  # noqa: BLE001 - a missing sound never blocks live voice
            log.warning("wake word: %s '%s' not played (%s: %s)", what, name, type(e).__name__, e)
            return False
        if ok:
            log.info("wake word: %s '%s' played (%s)", what, name, _speaker_note(audio))
        else:
            lent = getattr(audio, "suspended", None)
            why = f"the speaker is lent to {lent}" if lent else f"{_speaker_note(audio)}; see the audio log"
            log.warning("wake word: %s '%s' not played (%s)", what, name, why)
        return ok

    async def _say_why(self) -> None:
        """LittleBot says why it can't talk with them ("I'm not connected to the internet right now ..."), if it knows
        (littlebot/core/health.py); once a minute at most. Never raises."""
        health, audio, now = getattr(self.ctx, "health", None), self.ctx.audio, time.monotonic()
        if health is None or audio is None or now < self._say_why_again_at:
            return
        try:
            why = await asyncio.to_thread(health.excuse)
            if why:
                self._say_why_again_at = now + SAY_WHY_AGAIN_SECONDS
                log.info("wake word: saying why: \"%s\"", why)
                await asyncio.wait_for(audio.say(why), SAY_WHY_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the sound before it has to do
            log.debug("wake word: saying why failed", exc_info=True)

    def _note(self, result: str, *, error: str | None = None, detail: str | None = None) -> None:
        heard = dict(self.last_heard or {"phrase": None, "at": time.time()})
        heard.update(result=result, error=error, detail=detail)
        self.last_heard = heard

    def _spawn(self, coro: Any) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------ status
    def _state(self) -> str:
        if self._listening:
            return "listening"
        if self._paused == "stopped":
            return "stopped"
        if not self.enabled():
            return "disabled"
        if self._paused == "unavailable" or (self._recognizer is None and self._unavailable is not None):
            return "unavailable"
        return "paused"

    def _update_health(self) -> None:
        if self._paused == "stopped":
            return
        state = self._state()
        if state == "unavailable":
            self.set_status(ServiceStatus.DEGRADED, (self._unavailable or ("", "unavailable"))[1])
        elif state == "disabled":
            self.set_status(ServiceStatus.DISABLED, "turned off (wake.enabled)")
        else:
            self.set_status(ServiceStatus.RUNNING, "")

    def status(self) -> dict[str, Any]:
        state = self._state()
        unavailable = self._unavailable if self._recognizer is None else None
        video = state == "listening" and self.cfg.during_videos and self._video_on()
        through = state == "listening" and self._through
        if video and not through:
            detail = ("Listening for " + " or ".join(f"“{p}”" for p, _ in self._video_phrases)
                      + " (a video is playing).")
        elif state == "listening":
            detail = "Listening for " + " or ".join(f"“{p}”" for p, _ in self._phrases)
            detail += ", also while it plays something." if through else "."
        elif state == "unavailable":
            detail = (unavailable or ("", "Not available."))[1]
        elif state == "disabled":
            detail = PAUSE_TEXT["disabled"]
        else:
            detail = PAUSE_TEXT.get(self._paused, "Paused.")
        return {
            "enabled": self.enabled(),
            "available": unavailable is None,
            "listening": state == "listening",
            "state": state,
            "paused": None if state == "listening" else (self._paused or None),
            "detail": detail,
            "unavailable": unavailable[0] if unavailable else None,
            "unavailable_detail": unavailable[1] if unavailable else None,
            "model_missing": bool(unavailable and unavailable[0] == "model_missing"),
            "model": self._model_label() if self._factory is None else "custom",
            "phrases": [p for p, _ in self._phrases],
            "during_video": video,
            "video_phrases": [p for p, _ in self._video_phrases] if self.cfg.during_videos else [],
            "video_ignored": self.video_ignored,
            "short_ignored": self.short_ignored,
            "follow_ups": self.follow_ups,
            "ducks": self.ducks,
            "through_sound": through,  # hears through what the speaker plays (audio.ears)
            "stop_commands": through and self.cfg.stop_commands,
            "stops": self.stops,
            "last_stop": dict(self.last_stop) if self.last_stop else None,
            "triggers": self.triggers,
            "last_heard": dict(self.last_heard) if self.last_heard else None,
            "wake_model": self._model_status(),
        }

    def _model_status(self) -> dict[str, Any] | None:
        """The trained model next to Vosk (wake.oww_mode), for the status page; None while it is off."""
        oww = self._oww
        try:
            return dict(oww.status()) if oww is not None else None
        except Exception:  # noqa: BLE001 - only for the status
            return None


def _speaker_note(audio: Any) -> str:
    """The speaker as the log should show it: device, volume and anything that keeps it quiet."""
    try:
        st = audio.status()
        spk = st.get("speaker") or {}
        vol = float(st.get("volume", 0.0))
    except Exception:  # noqa: BLE001 - only for the log
        return "speaker status unknown"
    note = f"{spk.get('device') or spk.get('backend') or 'speaker'}, volume {vol:.0%}"
    if spk.get("status") not in (None, dev.STATUS_OK):
        note += f", speaker {spk.get('status')}: {spk.get('detail') or ''}".rstrip(": ")
    if vol <= 0.01:
        note += ": the volume is 0, so nothing was heard"
    return note


def create_service(ctx: Any) -> WakeWordService:
    return WakeWordService(ctx)


__all__ = ["WakeWordService", "VoskKeywordRecognizer", "build_grammar", "match_wake_phrase", "normalise_phrase",
           "create_service", "DISTRACTOR_WORDS"]
