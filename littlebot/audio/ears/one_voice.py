"""Only one voice out of all the microphone hears: the :class:`~littlebot.audio.ears.follow.Follower` (what of the sound
is theirs) and :class:`~littlebot.audio.ears.attention.Attention` (is it them at all?) for the 10 ms blocks the ears
work with.

:class:`OneVoice` does it while a conversation goes on (littlebot/audio/duplex.py), :func:`only_theirs` for sound that
is there already: what somebody said in one breath with "Hey LittleBot"."""

from __future__ import annotations

import collections

import numpy as np

from littlebot.audio.ears.attention import OPEN, SHUT, WAITING, Attention
from littlebot.audio.ears.echo import HOP
from littlebot.audio.ears.follow import HOP as STEP, STEP_S, Follower

BLOCKS = STEP // HOP  # blocks per step of the follower
LATE = BLOCKS + 1  # what comes out was heard this many blocks ago ...
LATE_S = LATE * STEP_S / BLOCKS  # ... in seconds


class OneVoice:
    """``step(audio)`` with every 10 ms gives 10 ms: what was heard :data:`LATE` blocks ago, of the one voice only. After
    it :attr:`state` says whether that is to be handed over (OPEN), kept until it is clear who talks (WAITING), or left
    out (SHUT)."""

    def __init__(self, follower: Follower) -> None:
        self.follower = follower
        self.attention = Attention()
        self.them = self.others = 0.0  # how likely the voice, or somebody else, was talking just now
        self._wait: list[np.ndarray] = []
        self._ready: collections.deque[np.ndarray] = collections.deque([np.zeros(HOP, dtype=np.float32)])

    @property
    def state(self) -> str:
        return self.attention.state

    @property
    def talking(self) -> bool | None:
        """It is the voice that is talking (True), somebody else (False), or neither can be said (None)."""
        if self.attention.state == SHUT:
            return False
        return True if self.attention.state == OPEN and self.attention.somebody else None

    def step(self, audio: np.ndarray) -> np.ndarray:
        self._wait.append(audio)
        if len(self._wait) == BLOCKS:
            heard = self.follower.step(np.concatenate(self._wait))
            self._wait.clear()
            self._ready.extend(heard.audio.reshape(BLOCKS, HOP))
            self.them, self.others = heard.them, heard.others
            self.attention.step(heard.them, heard.others)
        return self._ready.popleft()


def only_theirs(audio: np.ndarray, moment: np.ndarray, voiceprint: np.ndarray | None = None,
                follower: Follower | None = None) -> np.ndarray:
    """What the voice heard in ``moment`` says in ``audio``, silence where only others talk (16 kHz float32, as long as
    ``audio``). ``audio`` itself when there is too little of that voice to go by."""
    follower = follower or Follower()
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    if not len(x) or not follower.follow(moment, voiceprint):
        return x
    steps = -(-len(x) // STEP)
    padded = np.concatenate([x, np.zeros((steps + 1) * STEP - len(x), dtype=np.float32)])
    attention, out, theirs = Attention(), np.zeros_like(padded), np.zeros(steps + 1, dtype=bool)
    before = attention.state
    for n, block in enumerate(padded.reshape(-1, STEP)):
        heard = follower.step(block)
        out[n * STEP:(n + 1) * STEP] = heard.audio
        state = attention.step(heard.them, heard.others)
        theirs[n] = state == OPEN
        if state == OPEN and before != OPEN:  # it was them all along
            theirs[max(0, n - round(attention.since_s / STEP_S)):n] = True
        before = state
    if before == WAITING:  # still unclear at its end: theirs, more likely than not
        theirs[max(0, steps - round(attention.since_s / STEP_S)):] = True
    return (out * np.repeat(theirs, STEP))[STEP:STEP + len(x)]


__all__ = ["LATE", "LATE_S", "OPEN", "SHUT", "WAITING", "OneVoice", "only_theirs"]
