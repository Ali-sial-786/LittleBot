"""Who said what in a conversation, by the ears and the voiceprints (littlebot/assistant/who_said.py).

The voiceprints are made-up people's (made_up_voices.py); the ears lead by 4 for the one they follow, by -4 for somebody
else, when they are right.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pytest
from made_up_voices import voiceprint  # tests/ is on the path

from littlebot.assistant.partner import STEP_S, Part
from littlebot.assistant.who_said import NOBODY, STORIES, VOICES, WhoSaid
from littlebot.voices.likeness import Look, Saved

THEM, KIM, LEE = 0, 1, 2  # who it is about: the first one said "Hey LittleBot"


class Talk:
    """What is said, part by part. ``people``: which ones (of many made-up threesomes)."""

    def __init__(self, who: WhoSaid, people: int = 0) -> None:
        self.who, self.people, self.parts, self.n = who, people, [], 0

    def says(self, who: int | None, lead: float | None = None, seconds: float = 1.0, pause: float | None = 0.6,
             noise: float = 1.0, mixed: bool = False) -> Part:
        """``who``: whose voiceprint it has (None: it has none); ``lead``: how the ears lead (None: they can't tell voices
        apart); ``pause``: how long nobody talked before it; ``noise``: how unclear the voiceprint is."""
        self.n += 1
        part = Part(self.n, pause, lead is not None)
        part.talk, part.over = round(seconds / STEP_S), True
        part.alone = 0 if mixed else part.talk
        part.lead = part.them = (lead or 0.0) * part.talk
        if who is not None:
            part.look = Look(voiceprint(100 * self.people + who, self.n, seconds, noise), seconds)
        self.parts.append(part)
        return part

    @property
    def theirs(self) -> list[float]:
        return self.who.tell(self.parts)


def started(company: float | None = None, family: Saved | None = None, people: int = 0, voiceprints: bool = True) -> Talk:
    """They have said "Hey LittleBot"."""
    who = WhoSaid(family, voiceprints=voiceprints)
    if company is not None:
        who.expects(company)
    if voiceprints:
        who.begins(voiceprint(100 * people + THEM, seconds=0.8), 0.8)
    return Talk(who, people)


def test_somebody_who_is_alone_stays_the_one() -> None:
    talk = started()
    for _ in range(8):
        talk.says(THEM, 4.0)
    assert min(talk.theirs) > 0.95 and len(talk.who.others) == 0
    assert talk.who.voice.seconds > 5  # it knows them better and better


def test_somebody_else_isnt_them_and_they_are_when_they_go_on() -> None:
    talk = started()
    for who, lead in ((THEM, 4.0), (KIM, -4.0), (KIM, -4.0), (THEM, 4.0), (LEE, -4.0), (LEE, -4.0), (THEM, 4.0)):
        talk.says(who, lead)
    assert [p > 0.5 for p in talk.theirs] == [True, False, False, True, False, False, True]
    assert all(p > 0.9 or p < 0.1 for p in talk.theirs)
    assert len(talk.who.others) == 2  # Kim and Lee


def test_ears_that_take_them_for_somebody_else_all_evening_arent_believed() -> None:
    """How the ears lead for one person is much the same all the time: that says nothing any more after a while."""
    talk = started()
    for _ in range(6):
        talk.says(THEM, -4.0)
    assert min(talk.theirs[1:]) > 0.9 and talk.theirs[0] > 0.7


def test_ears_that_take_somebody_else_for_them_all_evening_arent_believed() -> None:
    talk = started()
    for who in (THEM, KIM, THEM, KIM, KIM, THEM):
        talk.says(who, 4.0)
    assert [p > 0.5 for p in talk.theirs] == [True, False, True, False, False, True]


def test_what_comes_later_puts_right_what_was_taken_wrongly() -> None:
    """An unclear second between two of theirs, or before two of somebody else's in the same breath: on its own it could be
    anybody."""
    alone, before_theirs, before_kims = [], [], []
    for n in range(10):  # (ten pairs of people)
        talk = started(people=n)
        talk.says(THEM, 4.0)
        talk.says(None, 0.0, 0.5, pause=1.5)
        alone.append(talk.theirs[1])
        for goes_on, got in ((THEM, before_theirs), (KIM, before_kims)):
            talk = started(people=n)
            talk.says(THEM, 4.0)
            talk.says(None, 0.0, 0.5, pause=1.5)
            for _ in range(2):
                talk.says(goes_on, 4.0 if goes_on == THEM else -4.0, pause=0.0)
            got.append(talk.theirs[1])
            assert talk.theirs[0] > 0.9
    assert np.mean(before_theirs) > np.mean(alone) + 0.05 and np.mean(before_kims) < np.mean(alone) - 0.2


def test_too_little_for_a_voiceprint_goes_by_what_is_around_it() -> None:
    """"... yes ..." in the middle of what somebody says."""
    talk = started()
    for who, seconds, pause in ((THEM, 1.0, 0.6), (None, 0.4, 0.0), (KIM, 1.0, 1.5), (None, 0.4, 0.0), (KIM, 1.0, 0.0)):
        talk.says(who, 0.0 if who is None else 4.0 if who == THEM else -4.0, seconds, pause)
    assert [p > 0.5 for p in talk.theirs] == [True, True, False, False, False]


def test_a_cough_is_whoevers_who_talked_last() -> None:
    talk = started()
    talk.says(THEM, 4.0)
    talk.says(None, -6.0, 0.1)
    talk.says(KIM, -4.0, pause=1.5)
    talk.says(None, 6.0, 0.1)
    assert [p > 0.5 for p in talk.theirs] == [True, True, False, False]


def test_two_at_once_are_told_by_how_sure_the_ears_hear_them() -> None:
    talk = started(company=1.0)
    for who, lead in ((THEM, 4.0), (KIM, -4.0), (THEM, 4.0), (KIM, -4.0)):
        talk.says(who, lead)
    with_them, without = talk.says(None, 6.0, mixed=True, pause=1.0), talk.says(None, -3.0, mixed=True, pause=1.0)
    theirs = dict(zip(map(id, talk.parts), talk.theirs))
    assert theirs[id(with_them)] > 0.3 and theirs[id(with_them)] > 2 * theirs[id(without)]
    assert talk.who.voice.seconds < 3.5  # nothing is learned from two voices at once


def test_the_television_makes_somebody_else_likelier() -> None:
    """Nobody talked before "Hey LittleBot", or somebody did all the time: more of it is to be expected."""
    first = {}
    for company in (0.0, 1.0):
        talk = started(company)
        assert (talk.who.likely > 0.85) == (company == 0.0)
        talk.says(None, 0.0, pause=1.0)
        first[company] = talk.theirs[0]
    assert first[0.0] > first[1.0] + 0.02 and first[0.0] > 0.9
    talk = started(0.0)
    before = talk.who.likely
    for _ in range(10):
        talk.says(THEM, 4.0)
    assert talk.theirs and talk.who.likely > before  # and the longer it is only them, the more it is


def test_without_voiceprints_the_ears_alone_tell() -> None:
    talk = started(voiceprints=False)
    for lead in (4.0, 4.0, -4.5, -4.5, 4.0):
        talk.says(None, lead)
    assert [p > 0.5 for p in talk.theirs] == [True, True, False, False, True]
    assert talk.who.voice.voiceprint is None and talk.who.others == []


def test_without_the_ears_the_voiceprints_alone_tell() -> None:
    """The call audio from before LittleBot had its own ears."""
    talk = started()
    for who in (THEM, KIM, THEM, KIM):
        talk.says(who)
    assert [p > 0.5 for p in talk.theirs] == [True, False, True, False]


def test_a_whole_party_is_no_trouble() -> None:
    talk = started(company=1.0)
    said = [THEM, *range(1, 10), THEM, *range(1, 10), THEM]
    for who in said:
        talk.says(who, 4.0 if who == THEM else -4.0)
    assert [p > 0.5 for p in talk.theirs] == [who == THEM for who in said]
    stories = talk.who._after[-1][2]
    assert len(stories) <= STORIES and all(len(s.voices) <= VOICES for s in stories)
    assert any(s.last == (NOBODY,) for _, _, some in talk.who._after for s in some)  # (more than it keeps apart)


# ------------------------------------------------------------ the family's saved voices
def family(*who: int, people: int = 0) -> Saved:
    return Saved([(k, voiceprint(100 * people + k, seconds=9.0, day=1), 9.0) for k in who])


def test_with_everybody_on_whos_who_one_second_is_enough() -> None:
    """The first second after "Hey LittleBot", the ears can't tell: is it them, or somebody else of the family?"""
    got = {}
    for known in (False, True):
        for who in (THEM, KIM):
            some = []
            for n in range(10):
                talk = started(company=1.0, people=n, family=family(THEM, KIM, people=n) if known else None)
                talk.says(who, -1.5, pause=2.0)
                some.append(talk.theirs[0])
            got[known, who] = float(np.mean(some))
    assert got[False, THEM] > 0.8 and got[True, THEM] > 0.8
    assert got[True, KIM] < 0.15 < got[False, KIM]


def test_ears_that_are_wrong_arent_believed_about_the_family_either() -> None:
    talk = started(family=family(THEM, KIM))
    for who in (THEM, KIM, KIM, THEM):
        talk.says(who, 4.0, pause=0.0 if len(talk.parts) == 2 else 1.5)  # (they take Kim for them)
    assert [p > 0.5 for p in talk.theirs] == [True, False, False, True]


def test_whos_who_can_change_in_the_middle_of_it() -> None:
    talk = started()
    talk.says(THEM, 4.0)
    before = talk.theirs
    talk.who.knows(family(THEM, KIM))
    talk.says(KIM, -4.0)
    assert before[0] > 0.9 and talk.theirs[0] > 0.9 and talk.theirs[1] < 0.1
    talk.who.knows(Saved())
    assert talk.theirs[1] < 0.1


# ------------------------------------------------------------ bookkeeping
def scenes() -> Sequence[tuple[int | None, float, float, float, bool]]:
    rng = np.random.default_rng(3)
    who = rng.integers(0, 4, 25)
    return [(None if k == 3 else int(k), float(rng.normal(4 if k == 0 else -3, 1.5)), 0.4 if k == 3 else 1.0,
             float(rng.uniform(0, 2)), bool(rng.random() < 0.1)) for k in who]


@pytest.mark.parametrize("known", [False, True])
def test_part_by_part_comes_to_the_same_as_all_at_once(known: bool) -> None:
    """What was worked out about the parts before a new one is kept (a Raspberry Pi would be busy with it otherwise)."""
    step, whole = (started(family=family(KIM, LEE) if known else None) for _ in range(2))
    for who, lead, seconds, pause, mixed in scenes():
        for talk in (step, whole):
            talk.says(who, lead, seconds, pause, mixed=mixed)
        last = step.theirs
    assert last == pytest.approx(whole.theirs, abs=1e-9)
    # one of them is looked at again: a voiceprint has come
    for talk in (step, whole):
        talk.parts[12].look = Look(voiceprint(KIM, 77), 1.0)
    whole.who.forget()
    assert step.theirs == pytest.approx(whole.theirs, abs=1e-9)


def test_what_is_closed_stays_in_the_stories() -> None:
    open_, closed = started(), started()
    for i, (who, lead, seconds, pause, mixed) in enumerate(scenes()[:12]):
        for talk in (open_, closed):
            talk.says(who, lead, seconds, pause, mixed=mixed)
            talk.theirs  # noqa: B018 - they are told as it goes
        if i >= 3:
            closed.who.closed(closed.parts.pop(0))
    assert closed.theirs == pytest.approx(open_.theirs[-3:], abs=0.02)  # (but for the unlikeliest stories)
    closed.who.closed(Part(99, 0.0, True))  # (nobody asked about it: no harm done)


def test_somebody_else_has_the_conversation_now() -> None:
    """Their "Hey LittleBot": what was known of the voices stays, but whose it is has changed."""
    talk = started()
    for who, lead in ((THEM, 4.0), (KIM, -4.0), (KIM, -4.0)):
        talk.says(who, lead)
    assert talk.theirs[2] < 0.1
    now = WhoSaid(None, [*talk.who.others, talk.who.voice])
    now.begins(voiceprint(KIM, 9, 0.8), 0.8)
    assert len(now.others) == 1  # (they themselves aren't somebody else any more)
    talk = Talk(now)
    for who, lead in ((KIM, 4.0), (THEM, -4.0), (KIM, 4.0)):
        talk.says(who, lead)
    assert [p > 0.5 for p in talk.theirs] == [True, False, True]


def test_whoever_had_the_conversation_isnt_the_one_who_has_it_now_however_alike_they_sound() -> None:
    """Two sisters: a voiceprint of "Hey LittleBot" alone can't tell them apart. That it was the other one is known by then,
    and what she had said was let through as the new one's when her voice was forgotten."""
    talk = started()
    for _ in range(3):
        talk.says(THEM, 4.0)
    assert min(talk.theirs) > 0.9  # (their voice is known)
    had_it, sister = talk.who.voice, voiceprint(THEM, 40, 0.8)
    assert (had_it.odds(sister, 0.8) or 0.0) >= 1.0  # they sound the same
    for isnt, others in ((None, 0), (had_it, 1)):
        now = WhoSaid(None, [had_it])
        now.begins(sister, 0.8, isnt=isnt)
        assert len(now.others) == others
