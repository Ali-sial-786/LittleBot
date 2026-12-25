"""A GPT-Live call with one person, however many are in the room.

Whose words are whose is worked out as for the assistant (:class:`littlebot.assistant.one_to_one.OneToOne`): whoever said
"Hey LittleBot" is heard, and nobody else until the conversation is over or somebody else says it. Two things are
different with GPT-Live:

* it takes sound only as fast as it is said. The assistant's speech-to-text gets what wasn't clear at first a moment later
  and all at once; here silence goes out while that is being decided (:class:`OnePersonMic`), and what turns out to be
  theirs after all follows late. The call then catches up in their next pauses (``live_audio.CarryFeed``);
* it answers by itself. What it has to know (somebody else is talking with it now, this voice is new) it is told in quiet
  notes, and what it finds out (their name) it hands back.
"""

from __future__ import annotations

import collections
import logging
from typing import Any

import numpy as np

from littlebot.assistant.partner import STEP
from littlebot.audio.dsp import to_int16
from littlebot.audio.ears.rates import Resampler
from littlebot.chatgpt.live_audio import FRAME, RATE

log = logging.getLogger("littlebot.chatgpt.live")

EARS_RATE = 16000
INTRO = ("LITTLEBOT LISTENS TO ONE PERSON AT A TIME: whoever started this chat by saying \"Hey LittleBot\" (or, if nobody "
         "did, whoever talks first). It leaves out what anybody else in the room says, so all you hear is them. Somebody "
         "else who wants to talk with you says \"Hey LittleBot\" too; from then on you hear only them, and a note tells "
         "you.")
SOMEBODY_ELSE = ("Somebody else has most likely taken over this chat: from now on you are talking with them, not with the one "
                 "before, and what was said before was the other one's (unless what they say shows that it is still the "
                 "same one). Don't announce this; just know it.")
CALLED = ("They said \"Hey LittleBot\" while you were talking: they want to say something. Drop what you were saying and "
          "listen.")


class OnePersonMic:
    """The call's microphone (``audio``: a full_duplex.FullDuplexAudio that hands over 16 kHz in bursts and everybody's
    words, ``one.attach(audio)``): 20 ms at a time, 48 kHz, with what the one person says and silence for everything else.
    Several frames may be ready at once: ``CarryFeed`` sends them one by one."""

    def __init__(self, audio: Any, one: Any) -> None:
        self.audio = audio
        self.one = one
        self._up = Resampler(EARS_RATE, RATE)
        self._rest = np.zeros(0, dtype=np.float32)  # upsampled, less than a frame
        self._ready: collections.deque[np.ndarray] = collections.deque()
        self._ahead = 0  # frames of silence that went out in place of what isn't decided yet
        self.late = 0  # frames of theirs that went out late (for the log)

    async def read_frame(self) -> np.ndarray:
        while not self._ready:
            y = (await self.audio.read_frame()).astype(np.float32) / 32768.0
            theirs, _talking = self.one.hear(y, self.audio.frame_talking)
            self._take(theirs)
            if not self._ready and len(theirs) == 0:
                self._ahead += 1
                return np.zeros(FRAME, dtype=np.int16)
        return self._ready.popleft()

    def _take(self, theirs: np.ndarray) -> None:
        for i in range(0, len(theirs), STEP):
            step = theirs[i:i + STEP]
            if self._ahead and not step.any():
                self._ahead -= 1  # (this silence has gone out already)
                continue
            self.late += bool(self._ahead)
            self._rest = np.concatenate([self._rest, self._up.step(step)])
            while len(self._rest) >= FRAME:
                self._ready.append(to_int16(self._rest[:FRAME]))
                self._rest = self._rest[FRAME:]
        if len(theirs) and not self.one.undecided_s:
            self._ahead = 0  # (their words went out behind the silence: CarryFeed catches up)

    def __getattr__(self, name: str) -> Any:  # everything else is the microphone's own
        return getattr(self.audio, name)


__all__ = ["CALLED", "INTRO", "SOMEBODY_ELSE", "OnePersonMic"]
