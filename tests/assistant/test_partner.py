"""Whose words speech-to-text gets, and when (littlebot/assistant/partner.py): 20 ms at a time, without a clock.

Everybody is a steady sound of their own (how loud it is says who), with a made-up voiceprint (made_up_voices.py).
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from made_up_voices import voiceprint  # tests/ is on the path

from littlebot.assistant.partner import BLIP_S, DOUBT_S, STEP, STEP_S, WAIT_S, Part, Partner, was_theirs

THEM, KIM = 0, 1
QUIET = None


def sound(who: int | None, steps: int = 1) -> np.ndarray:
    return np.full(steps * STEP, 0.0 if who is None else 0.1 * (who + 1), dtype=np.float32)


def whose(block: np.ndarray) -> int | None:
    level = float(np.median(block))
    return None if level < 0.05 else round(level * 10) - 1


class Room:
    """What the microphone hears, and what becomes of it."""

    def __init__(self, partner: Partner | None = None, *, late_s: float = 0.08, known: bool = True) -> None:
        self.p = partner or Partner()
        if known:
            self.p.know(voiceprint(THEM, seconds=0.8), 0.8)
        self.late = round(late_s / STEP_S)  # a voiceprint takes so long
        self.now = self.asked = 0
        self.due: list[tuple[int, Part, np.ndarray, float]] = []
        self.parts: list[Part] = []
        self.said: list[int | None] = []  # every 20 ms: who talked ...
        self.got: list[int | None] = []  # ... and what speech-to-text has heard of it by now

    def _ask(self, part: Part | None) -> None:
        if part is not None:
            x, self.asked = part.sound(), self.asked + 1
            self.due.append((self.now + self.late, part, voiceprint(whose(x) or 0, self.asked), min(3.0, len(x) / 16000)))

    def step(self, who: int | None, lead: float, voice: np.ndarray | None) -> None:
        self.now += 1
        them, others = (1 / (1 + math.exp(-x / 2)) for x in (lead, -lead)) if who is not None else (0.02, 0.02)
        self._ask(self.p.hear(sound(who), them, others, voice))
        for at in [d for d in self.due if d[0] <= self.now]:
            self.due.remove(at)
            self._ask(self.p.judged(*at[1:]))
        if self.p.now is not None and self.p.now not in self.parts:
            self.parts.append(self.p.now)
        self.said.append(who)
        self.got += [whose(b) for b in self.p.take()[0].reshape(-1, STEP)]

    def says(self, who: int | None, seconds: float, lead: float | None = None) -> None:
        """``lead``: how the ears lead (None: rightly)."""
        for _ in range(round(seconds / STEP_S)):
            self.step(who, (4.0 if who == THEM else -4.0) if lead is None else lead, sound(who))

    def heard(self, who: int | None) -> float:
        """Seconds of them that speech-to-text has got."""
        return self.got.count(who) * STEP_S


# ------------------------------------------------------------ what comes, and when
def test_their_words_come_while_they_are_still_talking() -> None:
    room = Room()
    room.says(THEM, 3.0)
    assert room.heard(THEM) > 2.8 and room.p.undecided_s < 0.2
    room.says(QUIET, 1.0)
    assert room.got == room.said  # nothing is missing, and nothing is there twice


def test_the_first_second_waits_for_its_voiceprint_and_what_follows_doesnt() -> None:
    """The ears expect whoever talked last to go on, and take somebody else's first words for theirs (19 of 40 times after a
    "Hey LittleBot" by another person)."""
    room = Room(late_s=0.3)
    room.says(THEM, 1.2)
    assert room.heard(THEM) == 0.0 and room.p.undecided_s == pytest.approx(1.2)
    room.says(THEM, 0.2)
    assert room.got == room.said and room.p.undecided_s == 0.0  # all of it at once
    for _ in range(20):
        room.says(THEM, 0.1)
        assert room.p.undecided_s <= BLIP_S  # they go on
    room.says(QUIET, 0.5)
    room.says(THEM, 0.5)
    assert room.p.undecided_s == pytest.approx(0.5)  # after a pause it may be anybody


def test_somebody_else_the_ears_take_for_them_is_silence_from_the_first_word_on() -> None:
    room = Room(late_s=0.1)
    for who, lead in ((THEM, 4.0), (KIM, 2.0), (THEM, 4.0), (KIM, 2.0)):  # (when they are wrong they are seldom sure)
        room.says(who, 1.8, lead)
        room.says(QUIET, 0.8)
    assert room.heard(THEM) == pytest.approx(3.6) and room.heard(KIM) == 0.0


def test_a_call_that_takes_sound_only_as_fast_as_it_is_said_doesnt_wait_when_the_ears_are_sure() -> None:
    room = Room(Partner(bursts=False), late_s=0.3)
    room.says(THEM, 2.0, lead=6.0)
    room.says(QUIET, 0.8)
    room.says(THEM, 0.7, lead=6.0)
    assert room.p.undecided_s < 0.3 and room.heard(THEM) == pytest.approx(2.7, abs=0.02)
    room.says(QUIET, 0.8)
    room.says(KIM, 0.7, lead=0.5)  # not that sure
    assert room.p.undecided_s == pytest.approx(0.7) and room.heard(KIM) == 0.0


def test_without_voice_recognition_nothing_waits_for_a_voiceprint() -> None:
    room = Room(Partner(voiceprints=False), known=False)
    room.p.judged = lambda part, voiceprint, seconds: None  # type: ignore[method-assign]
    room.says(THEM, 0.6)
    assert room.p.undecided_s == 0.0 and room.heard(THEM) == pytest.approx(0.6)


def test_somebody_elses_words_are_silence() -> None:
    room = Room()
    for who, seconds in ((THEM, 1.5), (QUIET, 0.8), (KIM, 2.5), (QUIET, 0.8), (THEM, 1.2), (QUIET, 0.8)):
        room.says(who, seconds)
    assert room.heard(KIM) == 0.0 and room.heard(THEM) == pytest.approx(2.7)
    assert room.got == [None if who == KIM else who for who in room.said]  # and every word is where it was
    assert room.p.theirs_s == pytest.approx(2.7) and room.p.others_s == pytest.approx(2.5)


def test_their_turn_is_over_when_they_stop_though_somebody_talks_on() -> None:
    room = Room()
    room.says(THEM, 1.6)
    room.says(KIM, 5.0)  # in the middle of their last word
    last = max(i for i, who in enumerate(room.got) if who == THEM)
    assert last * STEP_S == pytest.approx(1.6, abs=0.1)
    assert (len(room.got) - last) * STEP_S > 2.0  # speech-to-text has long noticed the pause
    assert room.heard(KIM) < 0.3


def test_what_is_unclear_is_kept_back_and_then_comes_whole() -> None:
    """The ears take them for somebody else, until a voiceprint says who it is."""
    room = Room(late_s=0.3)
    room.says(THEM, 2.0)
    before = len(room.got)
    room.says(THEM, 0.9, lead=-2.0)
    assert room.p.undecided_s > 0.4 and len(room.got) < len(room.said)
    room.says(QUIET, 0.6)
    assert room.p.undecided_s == 0.0 and room.got == room.said and before < len(room.got)


def test_nobody_waits_for_a_voiceprint_that_never_comes() -> None:
    room = Room()
    for who in (THEM, KIM):
        room.says(who, 1.4)
        room.says(QUIET, 0.8)
    room.late = 10 ** 6
    room.says(THEM, 0.9, lead=-1.0)
    room.says(QUIET, 0.3)
    assert room.p.undecided_s > 1.0
    room.says(QUIET, WAIT_S)
    assert room.p.undecided_s == 0.0


def test_nobody_waits_for_ever_while_somebody_talks_on() -> None:
    room = Room()
    longest = 0.0
    for _ in range(60):
        room.says(KIM, 0.2, lead=-1.0)
        longest = max(longest, room.p.undecided_s)
    assert longest <= DOUBT_S + 1.2  # (a part is a second)


def test_a_cough_is_no_word_of_theirs() -> None:
    room = Room()
    room.says(THEM, 1.2)
    room.says(QUIET, 0.6)
    room.says(KIM, 1.4)
    room.says(QUIET, 0.6)
    room.says(KIM, 0.1)
    room.says(QUIET, 0.6)
    assert room.heard(KIM) == 0.0 and room.p.undecided_s == 0.0


# ------------------------------------------------------------ how it is cut into parts
def test_a_part_is_a_second_of_talking() -> None:
    room = Room()
    room.says(THEM, 1.3)
    room.says(QUIET, 0.3)  # (a breath)
    room.says(THEM, 1.3)
    room.says(QUIET, 0.6)
    room.says(THEM, 0.4)
    room.says(QUIET, 0.6)
    assert [round(p.talk_s, 1) for p in room.parts] == [1.0, 1.0, 0.6, 0.4]
    assert [p.pause_s for p in room.parts] == [0.0, 0.0, 0.0, 0.6] and all(p.over for p in room.parts)


def test_another_voice_begins_another_part() -> None:
    room = Room()
    room.says(THEM, 1.5)
    room.says(KIM, 1.0)
    first = next(p for p in room.parts if p.mean_lead < 0)
    assert first.pause_s is None  # (nobody stopped talking)
    assert (first.first - 1) * STEP_S == pytest.approx(1.5, abs=0.12)  # where Kim began, although it took a moment to tell


def test_whoever_said_that_is_still_talking_or_not() -> None:
    room = Room()
    room.says(THEM, 1.5)
    done, now = room.parts
    assert room.p.talks_on(done) and room.p.talks_on(now)
    room.says(KIM, 1.0)
    assert not room.p.talks_on(done) and room.p.talks_on(room.parts[-1])
    room.says(QUIET, 0.1)
    assert not room.p.talks_on(room.parts[-1])


# ------------------------------------------------------------ over LittleBot's voice
def test_talking_over_littlebot_they_are_heard_from_their_first_word() -> None:
    room = Room()
    for _ in range(30):  # LittleBot is talking: nothing of the microphone is meant for speech-to-text ...
        room.step(None, 0.0, None)
    for _ in range(20):  # ... also when they begin, until it is clear that somebody cuts in
        room.step(THEM, 4.0, None)
    assert room.heard(THEM) == 0.0
    room.step(THEM, 4.0, sound(THEM, 21))  # now: with what was heard just before
    room.says(THEM, 1.0)
    room.says(QUIET, 0.6)
    assert room.heard(THEM) == pytest.approx(41 * STEP_S + 1.0 - 20 * STEP_S, abs=0.03)


def test_the_microphone_as_it_is_when_the_ears_left_out_the_wrong_one() -> None:
    """The ears took them for somebody else, and have left hardly anything of their words."""
    p = Partner()
    p.know(voiceprint(THEM, seconds=0.8), 0.8)
    out = []
    for i in range(80):
        talking = i < 45
        due = p.hear(sound(THEM if talking else None), 0.2 if talking else 0.02, 0.6 if talking else 0.02,
                     sound(THEM if talking else None) * 0.01)
        if due is not None:
            p.judged(due, voiceprint(THEM, 1), 0.9)
        out.append(p.take()[0])
    x = np.concatenate(out)
    assert float(np.max(x)) == pytest.approx(0.1) and (x > 0.05).sum() == 45 * STEP


# ------------------------------------------------------------ whose conversation
def test_what_is_surely_theirs_teaches_the_ears() -> None:
    room, learned = Room(), []
    room.p.on_learned = learned.append
    for who, seconds in ((THEM, 1.0), (QUIET, 0.8), (THEM, 0.6), (QUIET, 0.8), (KIM, 1.0), (QUIET, 0.8)):
        room.says(who, seconds)
    assert [round(p.talk_s, 1) for p in learned] == [1.0]  # (the second one is too short to be of use, the third is Kim's)
    assert room.p.voice.seconds > 0.8 and len(room.p.others) == 1


def test_company_is_how_much_of_the_time_somebody_talked() -> None:
    likely = []
    for talked in (0.0, 0.1, None, 0.9, 1.0):
        p = Partner()
        p.company(talked)
        likely.append(p.likely)
    assert likely[0] == likely[1] > likely[2] > likely[3] == likely[4]


def test_somebody_else_takes_the_conversation_over() -> None:
    room = Room()
    room.says(THEM, 1.5)
    room.says(QUIET, 0.8)
    room.says(KIM, 1.5)  # "Hey LittleBot, and what about me?"
    old = room.p
    new = Partner([*old.others, old.voice])
    new.go_on_from(old, 0.7)
    new.know(voiceprint(KIM, 50, 0.8), 0.8)
    room.p, room.got, room.said = new, [], []
    room.says(QUIET, 0.8)
    assert room.heard(KIM) == pytest.approx(0.7) and room.heard(THEM) == 0.0  # (what they had said in the same breath)
    room.says(THEM, 2.0, lead=-4.0)
    room.says(QUIET, 0.8)
    room.says(KIM, 1.0, lead=4.0)
    room.says(QUIET, 0.8)
    assert room.heard(THEM) == 0.0 and room.heard(KIM) == pytest.approx(1.7)


def test_it_was_them_after_all() -> None:
    room = Room()
    room.says(THEM, 2.5)
    room.says(QUIET, 0.8)
    old, new = room.p, Partner()
    new.was(old)
    assert new.known and new.voice.seconds == old.voice.seconds > 2.5


def test_what_a_turn_was_made_of() -> None:
    room = Room()
    room.says(THEM, 1.4)
    room.says(QUIET, 0.8)
    turn = room.p.turn_ended()
    assert sum(p.talk_s for p in turn) == pytest.approx(1.4) and was_theirs(turn) and room.p.turn == []
    room.says(KIM, 1.4)
    room.says(QUIET, 0.8)
    assert room.p.turn_ended() == [] and was_theirs([])  # (nothing is known against it)
    part = Part(1, None, True)
    part.odds = -8.0
    assert not was_theirs([part])


def test_as_long_as_it_is_nobodys_everybody_is_heard_at_once() -> None:
    p = Partner()
    p.anybody = True
    got: list[int | None] = []
    for who, seconds in ((KIM, 2.0), (QUIET, 0.6), (THEM, 2.0), (QUIET, 1.0)):
        for _ in range(round(seconds / STEP_S)):
            due = p.hear(sound(who), float(who is not None), None, sound(who))  # (the ears follow nobody)
            while due is not None:
                due = p.judged(due, voiceprint(whose(due.sound())), due.talk_s)
            got += [whose(b) for b in p.take()[0].reshape(-1, STEP)]
        assert got.count(who) * STEP_S == pytest.approx(seconds, abs=1.0 if who is QUIET else 0.01)
    turn = p.turn_ended()
    assert [part.odds > 0 for part in turn] == [True, True, False, False]  # (whose it was is worked out all the same)
    assert all(len(part.sound()) for part in turn)  # (whoever has it from now on will be known by that)


def test_as_long_as_it_is_nobodys_nothing_waits_for_a_voiceprint() -> None:
    room = Room(late_s=0.5, known=False)
    room.p.anybody = True
    for who in (KIM, THEM):
        for _ in range(8):
            room.says(who, 0.1)
            assert room.p.undecided_s < BLIP_S
        room.says(QUIET, 0.6)


def test_no_sound_is_kept_of_what_is_over() -> None:
    """A call may go on for an hour, and nobody asks what its turns were made of."""
    room = Room()
    for _ in range(3):
        room.says(THEM, 2.0)
        room.says(QUIET, 1.0)
    assert len(room.p.turn) == 6 and not any(p.steps for p in room.p.turn)


def test_everything_kept_back_can_be_let_go() -> None:
    """A voice game begins: everybody may talk."""
    room = Room()
    room.says(THEM, 1.5)
    room.says(QUIET, 1.0)
    room.late = 10 ** 6
    room.says(KIM, 0.9, lead=-2.0)
    assert room.heard(KIM) == 0.0 and room.p.undecided_s > 0.5
    room.p.believe()
    room.says(QUIET, 0.02)
    assert room.heard(KIM) == pytest.approx(0.9)
