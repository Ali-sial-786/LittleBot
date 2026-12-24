"""Smooth playing of sound that arrives over a network: between "it came in" and "the speaker wants 20 ms".

Sound from the internet arrives in small pieces, some late, some in bunches. Handed to the speaker as it comes,
every late piece is a gap in the middle of a word. :class:`Playout` keeps a little sound in reserve and:

* starts a sentence only once a reserve is there (:attr:`target_s`, 60-300 ms: as much as this network's
  lateness of the last few seconds asks for, so a good Wi-Fi keeps the delay small);
* if it runs dry all the same, lets the voice ring on for a few hundredths of a second (the last pitch period
  repeated, fading) instead of breaking off with a click, goes on as soon as there is a little sound again, and
  builds a bigger reserve while it plays: pauses get longer and a pitch period is repeated here and there, which
  sounds like speaking slightly slower;
* when more has piled up than is needed (after a bunch, or after the voice was held because somebody seemed to
  interrupt), catches up without losing a word: pauses are shortened, and one pitch period is left out here and
  there, which sounds like speaking slightly faster;
* can go back to the last pause (:meth:`Playout.rewind`), for a voice that was stopped in the middle of a word and
  goes on after all.

``paced``: whoever pushes the voice keeps a little ahead of the speaker itself (the assistant, which has whole
sentences ready). Then there is nothing to wait for and nothing to catch up with: it is played as it is.

``push`` is called where the sound arrives, ``pull`` by the audio thread. Samples are mono float32.
"""

from __future__ import annotations

import collections
import threading
import time
from typing import Callable

import numpy as np

BASE_S = 0.06  # the reserve on a perfect network
MOST_S = 0.30
PACED_S = 0.02  # ... and for a voice whose sender keeps ahead itself
SPARE_S = 0.02  # on top of the lateness that was measured
WINDOW = 400  # arrivals the lateness is measured over (8 s of 20 ms pieces)
SHARE = 0.97  # of them this share arrives within the reserve
NEW_SPURT_S = 0.25  # nothing arrived for this long: a new sentence
RING_S = 0.04  # out of sound: the voice rings on this long
FADE_S = 0.004  # and comes back in over this
CATCH_UP_S = 0.06  # this much more than the target is waiting: catch up
SLOW_DOWN_S = 0.04  # this much less: stretch a little
QUIET = 0.004  # RMS below which 10 ms are a pause
KEEP_PAUSE_S = 0.08  # a pause is never shortened below this
SKIP_EVERY_S = 0.06  # at most one pitch period left out (or repeated) per this much sound (about 12 %)
LONGEST_S = 8.0  # more than this waiting is dropped, oldest first
PLAYED_S = 2.5  # what was played last is kept this long, for rewind()
BREATH_S = 0.06  # a pause worth going back to


def repeats_after(x: np.ndarray, w: int, rate: int) -> int:
    """After how many samples ``x`` looks like its first ``w`` samples again (its pitch period); 0: it doesn't."""
    ref = x[:w]
    power = float(np.dot(ref, ref))
    best, at = 0.5, 0
    for lag in range(int(0.0025 * rate), int(0.0125 * rate), max(1, rate // 16000)):
        part = x[lag:lag + w]
        if len(part) < w:
            break
        score = float(np.dot(ref, part)) / (float(np.sqrt(power * np.dot(part, part))) + 1e-9)
        if score > best:
            best, at = score, lag
    return at


def without_a_period(x: np.ndarray, w: int, rate: int) -> np.ndarray:
    """``x`` with its first pitch period left out (faded over ``w`` samples, so it can't be heard), or ``x`` itself."""
    at = repeats_after(x, w, rate)
    if not at:
        return x
    ramp = np.linspace(0.0, 1.0, w, dtype=np.float32)
    joined = x[at:].copy()
    joined[:w] = x[:w] * (1.0 - ramp) + x[at:at + w] * ramp
    return joined


class Playout:
    """See the module docstring. ``rate``: samples per second of everything pushed and pulled."""

    def __init__(self, rate: int = 48000, *, now: Callable[[], float] = time.monotonic, base_s: float = BASE_S,
                 paced: bool = False) -> None:
        self.rate = int(rate)
        self.paced = paced
        base_s = PACED_S if paced else base_s
        self.base_s = base_s
        self.target_s = base_s
        self.longest_s = float("inf") if paced else LONGEST_S  # (whoever paces it knows how much is waiting)
        self._now = now
        self._lock = threading.Lock()
        self._chunks: collections.deque[np.ndarray] = collections.deque()
        self._queued = 0
        self._playing = False  # False: collecting the reserve
        self._first_at: float | None = None  # when the oldest piece of a new sentence came in
        self._tail = np.zeros(int(0.03 * self.rate), dtype=np.float32)  # what was played last
        self._ring = np.zeros(0, dtype=np.float32)  # what is left of the ringing on
        self._played: collections.deque[np.ndarray] = collections.deque()  # the voice of the last PLAYED_S
        self._played_n = 0
        self._fade_in = False
        self._dry_at: float | None = None
        self._lateness: collections.deque[float] = collections.deque(maxlen=WINDOW)
        self._offsets: collections.deque[float] = collections.deque(maxlen=WINDOW)  # of this spurt: came in when?
        self._media = 0.0  # seconds of sound in this spurt so far
        self._spurt_at: float | None = None
        self._last_in: float | None = None
        self._since_skip = 0
        self._pause = 0
        self.gaps = 0  # times it ran dry in the middle of the voice
        self.gap_s = 0.0
        self.caught_up_s = 0.0
        self.stretched_s = 0.0
        self.dropped_s = 0.0

    # ---------------------------------------------------------------- where the sound arrives
    def push(self, pcm: np.ndarray) -> None:
        x = np.asarray(pcm, dtype=np.float32).reshape(-1)
        if not len(x):
            return
        now = self._now()
        with self._lock:
            if not self.paced:
                self._measure(now, len(x) / self.rate)
            if not self._chunks and not self._playing and self._first_at is None:
                self._first_at = now
            self._chunks.append(x)
            self._queued += len(x)
            most = self.longest_s * self.rate
            while self._queued > most and len(self._chunks) > 1:
                gone = len(self._chunks.popleft())
                self._queued -= gone
                self.dropped_s += gone / self.rate

    def _measure(self, now: float, dur: float) -> None:
        """How late does sound come, compared with the promptest piece of the last seconds? (Not of all time: a voice
        that comes a bit later from some moment on, all of it, needs no bigger reserve for that.)"""
        if self._last_in is None or self._spurt_at is None or now - self._last_in > NEW_SPURT_S:
            self._spurt_at, self._media = now, 0.0
            self._offsets.clear()
        self._last_in = now
        self._offsets.append((now - self._spurt_at) - self._media)
        self._media += dur
        self._lateness.append(self._offsets[-1] - min(self._offsets))
        if len(self._lateness) >= 25:
            wanted = float(np.quantile(np.fromiter(self._lateness, dtype=np.float32), SHARE)) + SPARE_S
        else:
            wanted = 0.0
        wanted = min(MOST_S, max(self.base_s, wanted))
        # up at once, down slowly (about 10 ms a second)
        self.target_s = wanted if wanted > self.target_s else max(wanted, self.target_s - 0.01 * dur)

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._queued = 0
            self._playing = False
            self._first_at = None
            self._ring = np.zeros(0, dtype=np.float32)
            self._dry_at = None
            self._played.clear()
            self._played_n = 0

    def rewind(self, least_s: float, most_s: float) -> float:
        """Play again from the last pause that was at least ``least_s`` and at most ``most_s`` ago (without one,
        from its quietest moment). Returns how many seconds it went back."""
        ten = self.rate // 100
        with self._lock:
            x = np.concatenate([*self._played]) if self._played else np.zeros(0, dtype=np.float32)
            n = len(x) // ten
            least, most = round(least_s * 100), min(round(most_s * 100), n)
            if most <= least:
                return 0.0
            x = x[len(x) - n * ten:]
            loud = np.sqrt(np.mean(np.square(x.reshape(n, ten)), axis=1))
            width = min(n, max(1, round(BREATH_S * 100)))
            calm = np.array([loud[max(0, i - width):i].max(initial=0.0) if i else loud[0] for i in range(n)])
            ago = np.arange(n, 0, -1)  # the piece's beginning, in 10 ms before now
            fits = (ago >= max(1, least)) & (ago <= most)
            pauses = np.flatnonzero(fits & (calm < QUIET) & (loud >= QUIET))
            at = int(pauses[-1]) if len(pauses) else int(np.flatnonzero(fits)[np.argmin(loud[fits])])
            again = x[at * ten:]
            self._chunks.appendleft(again)
            self._queued += len(again)
            self._played.clear()
            self._played_n = 0
            self._fade_in = True
            if not self._playing and self._first_at is None:
                self._first_at = self._now() - MOST_S
            return len(again) / self.rate

    @property
    def queued_s(self) -> float:
        return self._queued / self.rate

    @property
    def playing(self) -> bool:
        """In the middle of the voice (not collecting its reserve, nor silent)."""
        return self._playing

    @property
    def low(self) -> bool:
        """About to run out in the middle of the voice."""
        return self._playing and self.queued_s < 0.03

    # ---------------------------------------------------------------- the audio thread
    def pull(self, n: int) -> np.ndarray:
        """The next ``n`` samples for the speaker (silence when there is nothing to say)."""
        now = self._now()
        with self._lock:
            if self._playing or self._ready(now):
                if not self._playing:
                    self._playing, self._fade_in, self._first_at = True, True, None
                    if self._dry_at is not None:
                        self.gap_s += max(0.0, now - self._dry_at)
                        self._dry_at = None
                out = self._next(n)
            else:
                out = self._ring_on(n)
            self._remember(out)
        return out

    def _ready(self, now: float) -> bool:
        if not self._queued:
            return False
        # after a hole in the voice, go on with little (and build the reserve while playing, _slow_down)
        lately = self._dry_at is not None and now - self._dry_at <= MOST_S
        wanted = min(self.target_s, self.base_s) if lately else self.target_s
        waited = now - self._first_at if self._first_at is not None else wanted
        return self._queued >= wanted * self.rate or waited >= wanted

    def _next(self, n: int) -> np.ndarray:
        out = np.empty(n, dtype=np.float32)
        have = 0
        while have < n and self._queued:
            if self.paced:
                pass
            elif self._queued > (self.target_s + CATCH_UP_S) * self.rate:
                self._catch_up()
            elif self._queued < (self.target_s - SLOW_DOWN_S) * self.rate:
                self._slow_down()
            head = self._chunks[0]
            k = min(n - have, len(head))
            out[have:have + k] = head[:k]
            have += k
            self._queued -= k
            self._since_skip += k
            if k == len(head):
                self._chunks.popleft()
            else:
                self._chunks[0] = head[k:]
        if self._fade_in and have:
            k = min(have, int(FADE_S * self.rate))
            out[:k] *= np.linspace(0.0, 1.0, k, dtype=np.float32)
            self._fade_in = False
        if have < n:
            self._dry(out[:have])
            out[have:] = self._ring_on(n - have)
        return out

    def _dry(self, last: np.ndarray) -> None:
        """Nothing left to play. Loud until now: a gap in the voice, so ring on; quiet: the sentence was over."""
        self._playing = False
        self._first_at = None
        tail = np.concatenate([self._tail, last])[-len(self._tail):]
        loud = float(np.sqrt(np.mean(tail[-len(tail) // 3:] ** 2))) >= QUIET * 2
        if loud:
            self.gaps += 1
            self._dry_at = self._now()
            self._ring = self._go_on(tail)
            if not self.paced:
                self.target_s = min(MOST_S, self.target_s + 0.02)
        else:
            self._ring = np.zeros(0, dtype=np.float32)

    def _go_on(self, tail: np.ndarray) -> np.ndarray:
        """The last pitch period of ``tail``, repeated and fading out."""
        n = int(RING_S * self.rate)
        lag = self._period(tail)
        reps = int(np.ceil(n / lag)) + 1
        return (np.tile(tail[-lag:], reps)[:n] * np.linspace(1.0, 0.0, n, dtype=np.float32)).astype(np.float32)

    def _period(self, x: np.ndarray) -> int:
        lo, hi = int(0.0025 * self.rate), int(0.0125 * self.rate)
        w = min(len(x) - hi, int(0.012 * self.rate))
        if w <= lo:
            return max(lo, len(x) // 2)
        ref = x[-w:]
        best, at = -1.0, hi
        step = max(1, self.rate // 16000)
        for lag in range(lo, hi, step):
            part = x[len(x) - w - lag:len(x) - lag]
            score = float(np.dot(ref, part)) / (float(np.sqrt(np.dot(ref, ref) * np.dot(part, part))) + 1e-9)
            if score > best + 0.02:
                best, at = score, lag
        return at

    def _ring_on(self, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.float32)
        k = min(n, len(self._ring))
        if k:
            out[:k] = self._ring[:k]
            self._ring = self._ring[k:]
        return out

    def _remember(self, out: np.ndarray) -> None:
        self._tail = np.concatenate([self._tail, out])[-len(self._tail):]
        self._played.append(out)
        self._played_n += len(out)
        while self._played_n - len(self._played[0]) > PLAYED_S * self.rate:
            self._played_n -= len(self._played.popleft())

    # ---------------------------------------------------------------- catching up
    def _head(self, n: int) -> np.ndarray | None:
        """The first ``n`` waiting samples in one piece (joins chunks), or None."""
        if self._queued < n:
            return None
        head = self._chunks[0]
        while len(head) < n:
            self._chunks.popleft()
            head = np.concatenate([head, self._chunks[0]])
            self._chunks[0] = head
        return head

    def _catch_up(self) -> None:
        ten = self.rate // 100
        head = self._head(3 * ten)
        if head is None:
            return
        if float(np.sqrt(np.mean(head[:ten] ** 2))) < QUIET:
            self._pause += 1
            if self._pause * 0.01 > KEEP_PAUSE_S:
                self._skip(ten)
            return
        self._pause = 0
        if self._since_skip < SKIP_EVERY_S * self.rate:
            return
        self._since_skip = 0
        shorter = without_a_period(head, ten, self.rate)
        gone = len(head) - len(shorter)
        self._chunks[0] = shorter
        self._queued -= gone
        self.caught_up_s += gone / self.rate

    def _slow_down(self) -> None:
        """The reserve is too small: repeat a pitch period (or 10 ms of a pause) of what is about to be played."""
        ten = self.rate // 100
        if self._since_skip < SKIP_EVERY_S * self.rate:
            return
        head = self._head(3 * ten)
        if head is None:
            return
        self._since_skip = 0
        if float(np.sqrt(np.mean(head[:ten] ** 2))) < QUIET:
            at = ten
        else:
            at = repeats_after(head, ten, self.rate)
        if not at:
            return
        # the first period, then back to its beginning: [0..at) [0..end), faded over at the joint
        ramp = np.linspace(0.0, 1.0, ten, dtype=np.float32)
        joined = np.concatenate([head[:at], head])
        joined[at:at + ten] = head[at:at + ten] * (1.0 - ramp) + head[:ten] * ramp
        self._chunks[0] = joined
        self._queued += at
        self.stretched_s += at / self.rate

    def _skip(self, n: int) -> None:
        head = self._chunks[0]
        n = min(n, len(head))
        self._chunks[0] = head[n:]
        self._queued -= n
        self.caught_up_s += n / self.rate
        if not len(self._chunks[0]):
            self._chunks.popleft()
