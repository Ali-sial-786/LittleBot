"""Moves by voice and the face that goes with a move (littlebot/skills/moves.py, littlebot/motion/show.py)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from littlebot.core.state import RobotState
from littlebot.motion import show
from littlebot.motion.gestures import GESTURES
from littlebot.skills.moves import MOVES, Moves


class Face:
    def __init__(self):
        self.expressions, self.animations = [], []

    def set_expression(self, name, *, hold=None):
        self.expressions.append(name)

    def play_animation(self, name):
        self.animations.append(name)


class Motion:
    def __init__(self, why=None, seconds=0.0):
        self.why, self.seconds, self.ran = why, seconds, []

    def status(self):
        return {"estop": False}

    def refusal(self):
        return self.why

    async def run_gesture(self, name, **_):
        self.ran.append(name)
        await asyncio.sleep(self.seconds)
        return True


class State:
    def __init__(self, state):
        self.state = state

    def transition(self, state, why):
        self.state = state
        return True


def make(motion, state=RobotState.IDLE):
    return SimpleNamespace(face=Face(), motion=motion, state=State(state), extras={})


def test_every_move_is_a_real_gesture_with_a_face():
    assert all(g in GESTURES for g in MOVES.values())
    assert all(g in GESTURES for g in show.FACES)


async def test_dance_wakes_up_dances_and_keeps_the_face_going(monkeypatch):
    monkeypatch.setattr(show, "BEAT_S", 0.02)
    ctx = make(Motion(seconds=0.07), RobotState.SLEEPING)
    assert await show.perform(ctx, "dance", source="dashboard") is True
    assert ctx.state.state == RobotState.IDLE and ctx.motion.ran == ["dance"]
    assert ctx.face.expressions[0] == "excited" and len(ctx.face.animations) >= 3
    assert ctx.face.animations[:2] == ["bounce", "wiggle"]


async def test_locked_motors_the_face_still_dances_and_the_answer_says_why(monkeypatch):
    monkeypatch.setattr(show, "BEAT_S", 0.01)
    monkeypatch.setattr(show, "FACE_ONLY_S", 0.03)
    ctx = make(Motion(why="motion is not armed"))
    skill = Moves(ctx)
    out = await skill.run("do_move", {"move": "dance"})
    assert "only the face" in out and "unlocks them on the dashboard" in out
    await skill._task
    assert ctx.motion.ran == [] and ctx.face.expressions and ctx.face.animations


async def test_do_move_by_voice():
    ctx = make(Motion())
    skill = Moves(ctx)
    assert skill.available() and "dance" in str(skill.tools()[0])
    assert "doing the wave" in await skill.run("do_move", {"move": "wave"})
    await skill._task
    assert ctx.motion.ran == ["wave_hello"] and ctx.face.expressions[0] == "happy"
    assert (await skill.run("do_move", {"move": "moonwalk"})).startswith("error")
