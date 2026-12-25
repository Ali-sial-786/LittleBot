"""Small signs of life face to face, without words: when they come, and that they never put off dozing (the battery)."""

from __future__ import annotations

import random

import pytest
from test_face_doze import advance, clock, dozer, faces  # noqa: F401 - fixtures

from littlebot.core.events import Topics
from littlebot.face import idle_life as L
from littlebot.face.idle_life import IdleLife


def acts(life: IdleLife, seconds: float, *, start: float = 0.0, **kw: object) -> list[tuple[float, str]]:
    out = []
    for i in range(round(seconds * 10)):
        now = start + i / 10
        act = life.update(now, free=True, quiet=now - start, **kw)  # type: ignore[arg-type]
        if act:
            out.append((now, act))
    return out


# ------------------------------------------------------------------ the pure decision
def test_one_small_thing_every_six_to_twelve_seconds_for_about_a_minute():
    for seed in range(20):
        got = acts(IdleLife(random.Random(seed)), 300.0)
        times = [0.0, *(t for t, _ in got)]
        gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
        assert all(L.EVERY_S[0] <= g <= L.EVERY_S[1] + 0.2 for g in gaps)
        assert 4 <= len(got) <= 10 and times[-1] <= L.FOR_S + 0.1  # then it only watches
        assert all(a != b for (_, a), (_, b) in zip(got, got[1:], strict=False))  # never the same twice running


def test_nothing_while_something_else_is_going_on_and_the_wait_starts_again():
    life = IdleLife(random.Random(1))
    assert all(life.update(t / 10, free=False) is None for t in range(1000))
    assert life.update(100.0, free=True) is None and life.update(105.0, free=True) is None  # not at once either


def test_one_last_look_before_it_dozes():
    life = IdleLife(random.Random(1))
    life.update(0.0, free=True, doze_in=30.0)
    assert life.update(27.1, free=True, doze_in=2.9) == L.LAST_LOOK
    assert life.update(27.2, free=True, doze_in=2.8) is None
    assert life.update(45.0, free=True, doze_in=2.0) is None  # they moved, it stayed awake: not another goodbye


# ------------------------------------------------------------------ in the real face
def watch(dozer, clock, ctx, seconds: float, *, company: bool = True) -> list[str]:  # noqa: F811
    """Somebody sits still in front of it; returns what the face did."""
    seen: list[str] = []
    sub = ctx.bus.subscribe("face.*", lambda e: seen.append(e.topic + ":" + str(e.get("expression", e.get("double")))))
    for _ in range(round(seconds * 5)):
        if company:
            ctx.bus.publish(Topics.VISION_FACES, faces(0.5))
        advance(dozer, clock, 0.2, dt=0.05)
    sub.cancel()
    return seen


def test_it_lives_a_little_smiles_at_them_and_dozes_at_the_usual_time(dozer, clock, face_ctx):  # noqa: F811
    looks = []
    was = dozer.animator.sign_of_life
    dozer.animator.sign_of_life = lambda act: (looks.append((round(clock.t, 1), act)), was(act))[1]
    began = clock.t
    seen = watch(dozer, clock, face_ctx, 29.8)
    assert not dozer.dozing
    assert len(looks) >= 2 and looks[-1][0] - looks[-2][0] >= L.CALM_BEFORE_S
    assert looks[-1][1] == L.LAST_LOOK and looks[-1][0] - began == pytest.approx(27.0, abs=0.4)
    assert "face.expression:happy" in seen
    advance(dozer, clock, 0.5)
    assert dozer.dozing  # 30 s after the last thing that happened, as without all this
    advance(dozer, clock, 150.0)
    assert dozer.resting  # and the screen goes dark after 180 s


def test_none_of_it_with_nobody_there_in_a_card_or_when_the_eyes_do_not_follow(dozer, clock, face_ctx):  # noqa: F811
    looks: list[str] = []
    dozer.animator.sign_of_life = looks.append
    watch(dozer, clock, face_ctx, 40.0, company=False)
    face_ctx.bus.publish("screen.card_shown", {"kind": "clock"})
    watch(dozer, clock, face_ctx, 40.0)
    face_ctx.bus.publish("screen.card_closed", {"kind": "clock"})
    face_ctx.bus.publish(Topics.STATE_CHANGED, {"new": "LISTENING", "old": "IDLE"})
    watch(dozer, clock, face_ctx, 40.0)
    face_ctx.bus.publish(Topics.STATE_CHANGED, {"new": "IDLE", "old": "LISTENING"})
    face_ctx.settings.set("vision.follow_faces", False)
    watch(dozer, clock, face_ctx, 25.0)
    assert looks == []
