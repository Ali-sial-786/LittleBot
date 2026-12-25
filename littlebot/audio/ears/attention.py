"""Which stretches of what the microphone hears are handed over, when only one voice is meant to be.

:class:`~littlebot.audio.ears.follow.Follower` says every 20 ms how likely it is that the voice it follows is talking,
and how likely somebody else is. At the first syllable that is a guess; half a second later it is nearly always clear.
Handing over everything until it is clear would give speech-to-text the first word of everybody else in the room;
handing over nothing would cost the first word of the one who counts. :class:`Attention` does neither: somebody who
begins to talk is *held back* until it is clear who it is, and then either handed over from their first syllable on, all
at once, or not at all. It is over in a fraction of a second, long before the end of the sentence, so nobody has to wait
for it.

Losing what they said is worse than hearing a word too many (LittleBot would seem deaf), so whoever stays unclear is let
through. Interrupting LittleBot by talking takes more: it has to be them clearly (:attr:`Attention.clearly`), or a
television would end one long answer after the other.

Who is expected to talk next counts, but only as a head start. It wears off while they talk on: a television that never
pauses would have it for minutes.

Pure logic: no sound, no clock of its own.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

STEP_S = 0.02
OPEN, WAITING, SHUT = "open", "waiting", "shut"


@dataclass(frozen=True)
class AttentionSettings:
    talking: float = 0.5  # somebody is talking: from this likelihood on
    smooth_s: float = 0.10  # the lead (below) is an average over about this long
    most: float = 4.0  # one moment counts at most this much (the logarithm of the odds)
    sure: float = 1.5  # the lead that settles it
    surely_not: float = 2.5  # ... that it is somebody else, before anything was handed over
    doubt: float = 1.0  # still unclear when it has to be decided: theirs, unless somebody else leads by this much
    least_s: float = 0.10  # never decided on less than this
    wait_s: float = 0.6  # by then it is decided
    pause_s: float = 0.2  # ... and when they fall silent for so long
    lost_s: float = 0.16  # somebody else for this long: it isn't them any more
    over_s: float = 0.4  # nobody talking for this long: whoever talks next is judged anew
    told: float = 3.0  # what somebody who knows better says (told()) is worth so much in every moment until then
    likely: float = 2.0  # before a word is heard it is them rather than somebody else (expect())
    first: float = 2.0  # whoever talks first when it has begun is even more likely them: worth so much more, if it is ...
    first_s: float = 2.5  # ... this soon
    fades_s: float = 3.0  # what speaks for them before a word is heard is down to a third after so much talking
    clear_s: float = 0.10  # a sure lead for so long, and it is them clearly
    lead_in_s: float = 0.16  # what is handed over begins this long before the first sign of somebody


class Attention:
    """``step(them, others)`` every 20 ms, then look at :attr:`state`: OPEN (hand it over), WAITING (keep it: nothing is
    decided yet) or SHUT (somebody else's). :attr:`since_s`: how long ago what they are saying began, whenever that was
    found out."""

    def __init__(self, settings: AttentionSettings | None = None) -> None:
        self.s = settings or AttentionSettings()
        self.reset()

    def reset(self) -> None:
        """It begins now: they have said "Hey LittleBot"."""
        self.state = OPEN
        self._begun = 0  # steps since then (until somebody talks)
        self._likely = self.s.likely
        self._before = 0.0  # what speaks for them before they have said a word: for the one who is talking
        self.lead = 0.0  # how clearly it is them (above 0) or somebody else (the logarithm of the odds)
        self._quiet = 10 ** 6  # steps since anybody talked
        self._steps = 0  # since they began to talk (while SHUT: somebody else did)
        self._doubted = 0  # steps in a row that somebody else has led
        self._lowest = (0.0, 0)  # the lead when it was least like them, and how many steps ago
        self._told = 0.0
        self._clear = 0  # steps in a row with a sure lead

    @property
    def somebody(self) -> bool:
        """Somebody is talking, or has only just stopped."""
        return self._quiet * STEP_S < self.s.over_s

    @property
    def since_s(self) -> float:
        return self._steps * STEP_S + self.s.lead_in_s if self.somebody else 0.0

    @property
    def clearly(self) -> bool:
        """It is them who is talking, and that is no guess any more: they may interrupt LittleBot."""
        return self._clear * STEP_S >= self.s.clear_s - 1e-9

    def expect(self, likely: float) -> None:
        """How likely it is, from the next one who talks on, that it is them (the logarithm of the odds): nearly certain
        when nobody else is in the room, not at all when the television is on. The conversation knows
        (littlebot/assistant/partner.py)."""
        self._likely = likely

    def told(self, theirs: bool) -> None:
        """Somebody knows better who is talking now (a voiceprint does, after a second of it): from now on it is handed
        over, or not, unless all that follows says otherwise."""
        if not self.somebody:
            return
        self._told = self.s.told if theirs else -self.s.told
        self.lead = self.s.most if theirs else -self.s.most
        if self.state != WAITING:  # (else what they have said so far is still there: all of it counts)
            self._steps = 0
        self.state, self._doubted, self._lowest = OPEN if theirs else SHUT, 0, (self.lead, 0)

    def step(self, them: float, others: float) -> str:
        s = self.s
        talking = max(them, others) >= s.talking
        self._begun += 1
        if talking and not self.somebody:
            self.state, self.lead, self._told = WAITING, 0.0, 0.0
            self._steps = self._doubted = 0
            self._before = self._likely + (s.first if self._begun * STEP_S <= s.first_s else 0.0)
            self._begun = 10 ** 6
        self._quiet = 0 if talking else self._quiet + 1
        self._steps += 1
        if not self.somebody:
            self.state, self._clear = OPEN, 0
            return self.state
        if talking:
            now = max(-s.most, min(s.most, _odds(them) - _odds(others) + (self._told or self._before)))
            self.lead += min(1.0, STEP_S / s.smooth_s) * (now - self.lead)
            if self._before > 0.0:
                self._before *= math.exp(-STEP_S / s.fades_s)
        {WAITING: self._waiting, OPEN: self._open, SHUT: self._shut}[self.state]()
        self._clear = self._clear + 1 if self.state == OPEN and self.lead >= s.sure else 0
        return self.state

    def _waiting(self) -> None:
        s, heard = self.s, self._steps * STEP_S
        time_is_up = heard >= s.wait_s or self._quiet * STEP_S >= s.pause_s
        if heard < s.least_s:
            return
        if self.lead >= s.sure or time_is_up and self.lead >= -s.doubt:
            self.state, self._doubted = OPEN, 0
        elif self.lead <= -s.surely_not or time_is_up:
            self.state, self._lowest = SHUT, (self.lead, 0)

    def _open(self) -> None:
        self._doubted = self._doubted + 1 if self.lead <= -self.s.sure else 0
        if self._doubted * STEP_S >= self.s.lost_s:
            self.state, self._lowest = SHUT, (self.lead, 0)

    def _shut(self) -> None:
        lowest, ago = self._lowest
        # they may begin to talk while somebody else still is: it is them from where the lead began to turn
        self._lowest = (min(self.lead, 0.0), 0) if self.lead <= lowest + 0.3 or self.lead < -self.s.sure \
            else (lowest, ago + 1)
        if self.lead >= self.s.sure:
            self.state, self._steps, self._doubted = OPEN, self._lowest[1], 0


def _odds(likely: float) -> float:
    p = min(0.999, max(0.001, likely))
    return math.log(p / (1.0 - p))


__all__ = ["OPEN", "SHUT", "STEP_S", "WAITING", "Attention", "AttentionSettings"]
