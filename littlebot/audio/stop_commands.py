"""What people say to stop LittleBot when it isn't in a conversation: "stop", "be quiet", "stop the video".

LittleBot's own ears (littlebot/audio/ears_input.py) hear the room while it sings, tells a story or shows a video,
so it can be stopped by voice then, without the wake word and without a call: the wake word's recogniser listens for
these words too (littlebot/audio/wakeword.py). Two rules keep a family's own "stop it!" from ending things:

* It must be all they said. "Stop!" or "LittleBot, stop please" count, "stop hitting your brother" and "don't stop"
  don't: words before and after it make it something else.
* A video is only stopped by name ("stop the video", "LittleBot, stop"): one plays for a long time while people talk
  to each other. What LittleBot sings or says itself is stopped by a plain "stop".

Nothing here keeps or logs what was said, except the command itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

# Words that may come before or after the command.
_POLITE = frozenset("ok okay no oh hey please now just alright right thanks".split())
_NAMES = (("little", "bot"), ("lil", "bot"))
_THINGS = {  # what the command is about
    "video": "video", "movie": "video", "show": "video", "tv": "video",
    "song": "sound", "music": "sound", "singing": "sound", "story": "sound", "talking": "sound", "playing": "sound",
    "game": "game", "timer": "timer", "alarm": "timer",
}
_PLAIN = frozenset({("stop",), ("stop", "it"), ("stop", "that"), ("be", "quiet"), ("quiet",), ("shush",), ("enough",),
                    ("that's", "enough")})
_DOES = (("stop",), ("pause",), ("turn", "off"))
# Offered to the recogniser as they are said; which of them count is decided by stop_command().
PHRASES: tuple[str, ...] = (
    "stop", "stop it", "stop that", "be quiet", "quiet", "shush", "enough", "that's enough", "please stop",
    "stop please", "okay stop", "no stop", "little bot stop", "lil bot stop", "hey little bot stop",
    "stop little bot", "stop singing", "stop talking", "stop playing", "stop the song", "stop the music",
    "stop the story", "stop the video", "stop the movie", "stop the show", "stop the game", "stop the timer",
    "stop the alarm", "pause the video", "pause the movie", "pause the game", "turn off the video",
    "turn off the music", "turn off the timer", "turn off the tv", "turn the video off", "turn the music off")


@dataclass(frozen=True)
class StopCommand:
    about: str  # "" (just "stop") | "sound" (its song, its talking) | "video" | "game" | "timer"
    named: bool  # said to LittleBot by name
    said: str


def stop_command(words: Sequence[str]) -> StopCommand | None:
    """The command when ``words`` (everything they said) are one, else None."""
    w = [x.lower() for x in words]
    said = " ".join(w)
    named = False
    changed = True
    while changed and w:
        changed = False
        for name in _NAMES:
            if tuple(w[:2]) == name:
                w, named, changed = w[2:], True, True
            elif tuple(w[-2:]) == name:
                w, named, changed = w[:-2], True, True
        if len(w) > 1 and w[0] in _POLITE:
            w, changed = w[1:], True
        elif len(w) > 1 and w[-1] in _POLITE:
            w, changed = w[:-1], True
    core = tuple(w)
    if core in _PLAIN:
        return StopCommand("", named, said)
    if core[:1] == ("turn",) and core[-1:] == ("off",) and len(core) > 2:  # "turn the video off"
        core = ("turn", "off", *core[1:-1])
    for does in _DOES:
        if core[:len(does)] == does:
            thing = tuple(x for x in core[len(does):] if x not in ("the", "this", "that", "my"))
            if len(thing) == 1 and thing[0] in _THINGS:
                return StopCommand(_THINGS[thing[0]], named, said)
    return None


class SaidStop:
    """Finds a command in the recogniser's words so far, without waiting for it to decide that the sentence has
    ended: the same command twice in a row, and nobody talking any more."""

    def __init__(self) -> None:
        self._last: StopCommand | None = None

    def step(self, words: Sequence[str], quiet: bool) -> StopCommand | None:
        """``quiet``: nobody was talking during the last moments."""
        now = stop_command(words) if words else None
        settled = now is not None and now == self._last and quiet
        self._last = now
        return now if settled else None

    def reset(self) -> None:
        self._last = None
