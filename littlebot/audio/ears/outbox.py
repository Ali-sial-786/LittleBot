"""What is sent of the microphone in a conversation.

While only LittleBot talks, silence. When somebody talks over it, everything from their first word on: the last
second is always kept (in memory only), so the word that made LittleBot stop isn't lost. What is sent then runs a
moment behind; :class:`Outbox` catches up while they talk, by shortening their pauses and leaving out a pitch
period here and there (they seem to speak a tenth faster), so the far end notices soon after them that they are
done. A far end that takes sound faster than it is said (speech-to-text) gets all of it at once instead.

Somebody may have to be listened to for a moment before it is clear whether they are the one the conversation is with
(littlebot/audio/ears/attention.py). Meanwhile nothing is sent at all (:meth:`Outbox.wait`), also no silence where the
far end can do without: it would hear a pause that wasn't there.
"""

from __future__ import annotations

import collections

import numpy as np

from littlebot.audio.ears.echo import HOP, RATE
from littlebot.audio.playout import without_a_period

KEEP_S = 1.2  # the last sound of the microphone kept for "their first word"
KEEP_PAUSE = 8  # blocks (80 ms): a pause is never shortened below this
SKIP_EVERY = 6  # blocks: at most one pitch period left out per 60 ms


class Outbox:
    """``add`` 10 ms of the microphone, then ``take`` 10 ms to send. Silence until :meth:`open`, and again once
    :meth:`finish` was called and everything said before it is sent."""

    def __init__(self) -> None:
        self._ring: collections.deque[tuple[int, np.ndarray, bool]] = collections.deque(maxlen=int(KEEP_S * RATE / HOP))
        self._number = 0
        self.shut()

    @property
    def behind_s(self) -> float:
        return len(self._wait) / RATE

    def add(self, audio: np.ndarray, speech: bool) -> None:
        self._number += 1
        self._ring.append((self._number, audio, speech))
        if self._adding:
            self._queue([(self._number, audio, speech)])

    def open(self, last_s: float = 0.0) -> None:
        """Send from now on, beginning ``last_s`` seconds ago (only what wasn't sent already)."""
        if self._adding:
            return
        first = max(self._sent + 1, self._number + 1 - max(0, round(last_s * RATE / HOP)))
        self._adding = self.is_open = True
        self._holding = False
        self._pause = self._since_skip = 0
        self._queue([b for b in self._ring if b[0] >= first])

    def wait(self) -> None:
        """Whether what is heard now is to be sent isn't known yet: :meth:`open` or :meth:`finish` will tell."""
        self.finish()
        self._holding = True

    def finish(self) -> None:
        """Nothing new is sent; what waits still is."""
        self._adding = self._holding = False
        if not len(self._wait):
            self.is_open = False

    def shut(self) -> None:
        self.is_open = self._adding = self._holding = False
        self._wait = np.zeros(0, dtype=np.float32)
        self._speech = np.zeros(0, dtype=bool)  # per sample waiting: somebody was talking
        self._sent = self._number  # everything up to this block was sent (or is too late)
        self._pause = self._since_skip = 0

    def last(self, seconds: float) -> np.ndarray:
        """A copy of the last ``seconds`` of the microphone (at most KEEP_S)."""
        blocks = [a for _, a, _ in self._ring][-max(1, round(seconds * RATE / HOP)):]
        return np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.float32)

    def _queue(self, blocks: list[tuple[int, np.ndarray, bool]]) -> None:
        if not blocks:
            return
        self._wait = np.concatenate([self._wait, *(a for _, a, _ in blocks)])
        self._speech = np.concatenate([self._speech, *(np.full(len(a), s) for _, a, s in blocks)])
        self._sent = blocks[-1][0]

    def take(self, everything: bool = False) -> np.ndarray:
        """10 ms to send now, or ``everything`` that waits (for a far end that takes sound faster than it is said)."""
        if not self.is_open:
            return np.zeros(0 if everything and self._holding else HOP, dtype=np.float32)
        if everything:
            out = self._wait if len(self._wait) else np.zeros(HOP, dtype=np.float32)
            self._leave_out(len(self._wait))
            self.is_open = self._adding
            return out
        while len(self._wait) >= 2 * HOP and self._pause >= KEEP_PAUSE and not self._speech[:HOP].any():
            self._leave_out(HOP)
        if len(self._wait) >= 4 * HOP and self._since_skip >= SKIP_EVERY and self._speech[:HOP].all():
            self._since_skip = 0
            head = without_a_period(self._wait[:3 * HOP], HOP, RATE)
            gone = 3 * HOP - len(head)
            if gone:
                self._wait = np.concatenate([head, self._wait[3 * HOP:]])
                self._speech = self._speech[gone:]
        out, talked = self._wait[:HOP], bool(self._speech[:HOP].any())
        self._leave_out(HOP)
        self._since_skip += 1
        self._pause = 0 if talked else self._pause + 1
        if not self._adding and not len(self._wait):
            self.is_open = False
        return out if len(out) == HOP else np.concatenate([out, np.zeros(HOP - len(out), dtype=np.float32)])

    def _leave_out(self, n: int) -> None:
        self._wait, self._speech = self._wait[n:], self._speech[n:]
