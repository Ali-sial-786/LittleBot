"""People in front of LittleBot (littlebot/app/behaviours.py): somebody joins, somebody goes, somebody moves while it
sleeps."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from littlebot.app import behaviours as B
from littlebot.app.behaviours import Behaviours
from littlebot.core.events import Topics
from littlebot.core.state import RobotState
from littlebot.testing import make_test_context


def faces(*spots: float) -> dict:
    return {"faces": [{"gaze_x": x, "gaze_y": 0.5, "w": 0.2, "h": 0.2, "primary": i == 0}
                      for i, x in enumerate(spots)]}


@pytest.fixture
def now(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(B, "time", SimpleNamespace(monotonic=lambda: t[0]))
    return t


@pytest.fixture
async def room(now):
    ctx = make_test_context()
    b = Behaviours(ctx)
    await b.start()

    def see(*spots: float, times: int = 1) -> None:
        for _ in range(times):
            now[0] += 0.1
            ctx.bus.publish(Topics.VISION_FACES, faces(*spots))

    yield SimpleNamespace(ctx=ctx, b=b, see=see, face=ctx.face, now=now)
    await b.stop()


async def test_a_second_person_gets_a_glance_and_a_smile(room):
    room.see(0.4, times=50)
    room.face.calls.clear()
    room.see(0.4, 0.8)  # one picture: may be a false face
    assert not room.face.called("look_at")
    room.see(0.4, 0.8)
    assert room.face.called("look_at") == [((0.8, 0.5), {"hold": 1.4})]
    assert room.face.called("set_expression") == [(("happy",), {"hold": 1.8})]
    room.see(0.4, 0.8, times=50)
    room.see(0.4, times=20)  # missed for two seconds, not gone
    room.see(0.4, 0.8, times=20)
    assert len(room.face.called("look_at")) == 1  # once is enough
    room.see(0.4, times=110)
    room.see(0.4, 0.2, times=3)
    assert room.face.called("look_at")[-1] == ((0.2, 0.5), {"hold": 1.4})  # somebody else, later


async def test_the_closer_newcomer_already_has_the_eyes(room):
    room.see(0.4, times=50)
    room.face.calls.clear()
    room.see(0.8, 0.4, times=3)  # (the camera's tracker made the closer one the first)
    assert room.face.called("set_expression") and not room.face.called("look_at")


@pytest.mark.parametrize("what", ["conversation", "dozing", "busy", "together", "switched off"])
async def test_no_glance_when_it_would_disturb(room, what):
    if what != "together":
        room.see(0.4, times=50)
    if what == "conversation":
        room.ctx.state.transition(RobotState.LISTENING, "test")
    elif what == "dozing":
        room.face.dozing = True
    elif what == "busy":  # the real face: a card, a game, a voice chat, a phone on the screen
        room.face.at_ease = False
    elif what == "switched off":
        room.ctx.settings.set("vision.follow_faces", False)
    room.face.calls.clear()
    room.see(0.4, 0.8, times=5)
    assert not room.face.called("look_at") and not room.face.called("set_expression")


async def test_somebody_leaving_leaves_the_eyes_on_their_side(room):
    room.see(0.4, times=5)
    room.face.calls.clear()
    room.ctx.bus.publish(Topics.VISION_PERSON_LEFT, {})
    assert room.face.called("set_expression") == [(("curious",), {"hold": 2.0})]
    assert not room.face.called("clear_gaze")  # that pulled them back to the middle


async def test_fallen_asleep_by_itself_it_wakes_when_somebody_moves(room):
    """Nobody "arrives": they were there all along, and it slept on in front of them until they had gone."""
    room.see(0.4, times=5)
    room.ctx.state.transition(RobotState.SLEEPING, B.IDLE_TIMEOUT)
    room.see(0.4, times=20)
    room.see(0.44, 0.38, 0.41, times=5)  # breathing, a hand: that is no reason
    assert room.ctx.state.state == RobotState.SLEEPING
    room.see(0.8)  # one wrong picture
    room.see(0.4, times=5)
    assert room.ctx.state.state == RobotState.SLEEPING
    room.see(0.6, times=B.MOVED_PICTURES)
    assert room.ctx.state.state == RobotState.IDLE
    assert room.face.called("open_eyes")


@pytest.mark.parametrize("why, night", [("bedtime", False), (B.IDLE_TIMEOUT, True)])
async def test_told_to_sleep_or_at_night_it_sleeps_on(room, why, night):
    room.ctx.night = SimpleNamespace(active=night)  # (somebody turns over in bed)
    room.see(0.4, times=5)
    room.ctx.state.transition(RobotState.SLEEPING, why)
    room.see(0.4, times=5)
    room.see(0.8, times=20)
    assert room.ctx.state.state == RobotState.SLEEPING
