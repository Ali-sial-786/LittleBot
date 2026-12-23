"""The words that stop LittleBot outside a conversation (littlebot/audio/stop_commands.py)."""

from __future__ import annotations

import pytest

from littlebot.audio.stop_commands import PHRASES, SaidStop, stop_command


@pytest.mark.parametrize(("said", "about", "named"), [
    ("stop", "", False), ("stop it", "", False), ("no stop please", "", False), ("okay stop now", "", False),
    ("be quiet", "", False), ("that's enough", "", False), ("little bot stop", "", True),
    ("hey little bot stop please", "", True), ("stop little bot", "", True), ("stop singing", "sound", False),
    ("turn the music off", "sound", False), ("stop the story", "sound", False), ("stop the video", "video", False),
    ("hey lil bot pause the movie", "video", True), ("turn off the tv", "video", False),
    ("stop the game", "game", False), ("stop the timer", "timer", False), ("turn off the alarm", "timer", False)])
def test_a_command_is_everything_they_said(said, about, named):
    command = stop_command(said.split())
    assert command is not None and (command.about, command.named, command.said) == (about, named, said)


@pytest.mark.parametrize("said", [
    "", "please", "hey", "little bot", "hey little bot", "don't stop", "stop hitting", "stop hitting your brother",
    "can you stop", "stop the", "the video", "turn off", "turn it off", "turn off the light", "stop [unk]",
    "[unk] stop", "is that enough", "we stop here", "pause", "off"])
def test_anything_else_is_not_a_command(said):
    assert stop_command(said.split()) is None


def test_every_phrase_the_recogniser_is_given_is_a_command():
    assert [p for p in PHRASES if stop_command(p.split()) is None] == []


def test_the_words_so_far_count_once_they_stopped_talking():
    s = SaidStop()
    assert s.step(["stop"], quiet=False) is None  # first seen
    assert s.step(["stop"], quiet=False) is None  # they are still talking...
    assert s.step(["stop", "the", "video"], quiet=False) is None  # ...and said something else
    assert s.step(["stop", "the", "video"], quiet=False) is None
    done = s.step(["stop", "the", "video"], quiet=True)
    assert done is not None and done.about == "video"
    s.reset()
    assert s.step(["stop"], quiet=True) is None  # twice in a row
    assert s.step(["stop"], quiet=True) is not None
    s.reset()
    assert s.step(["stop"], quiet=True) is None
    assert s.step(["stop", "hitting"], quiet=True) is None
    assert s.step([], quiet=True) is None
