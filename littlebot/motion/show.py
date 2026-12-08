"""A move someone asked for ("dance", the dashboard's Dance button): the body's gesture with a face to match.

``perform(ctx, name)`` wakes LittleBot if it sleeps, shows the move's face (which also ends a doze: the face
controller keeps the face awake for anything it is asked to show) and runs the gesture. The face is kept up for
as long as the gesture runs: a dance bounces and wiggles on the screen until the body is done. When the body
can't move (motors not armed, emergency stop, simulated), the face still does its part.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

log = logging.getLogger("littlebot.motion.show")

# gesture -> (expression, the animations played in turn while it runs)
FACES: dict[str, tuple[str, tuple[str, ...]]] = {
    "dance": ("excited", ("bounce", "wiggle", "sparkle")),
    "celebrate": ("celebrating", ("confetti", "bounce")),
    "wave": ("happy", ("bounce",)),
    "wave_hello": ("happy", ("bounce",)),
    "wave_goodbye": ("affectionate", ("hearts",)),
    "raise_arms": ("excited", ("bounce",)),
    "arm_wiggle": ("playful", ("wiggle",)),
    "look_left": ("curious", ()),
    "look_right": ("curious", ()),
    "shake": ("playful", ("shake",)),
    "head_shake": ("playful", ("shake",)),
    "nod": ("happy", ("nod",)),
    "shrug": ("confused", ()),
}
BEAT_S = 1.6  # a new animation this often while the gesture runs
FACE_ONLY_S = 5.0  # the body can't move: the face performs this long (a dance) on its own
MAX_S = 40.0


def wake(ctx: Any, source: str) -> None:
    """Out of the deep sleep, if it is in it (a doze ends with the face's first expression)."""
    try:
        from littlebot.core.state import RobotState  # noqa: PLC0415

        if ctx.state.state != RobotState.SLEEPING:
            return
        robot = ctx.extras.get("robot")
        if robot is not None and callable(getattr(robot, "wake", None)):
            robot.wake(source)
        else:
            ctx.state.transition(RobotState.IDLE, f"wake ({source})")
    except Exception:  # noqa: BLE001 - waking is a nicety: the move still runs
        log.debug("wake before a move failed", exc_info=True)


def _face(ctx: Any, expression: str, animation: str | None, hold: float) -> None:
    face = getattr(ctx, "face", None)
    if face is None:
        return
    try:
        face.set_expression(expression, hold=hold)
        if animation:
            face.play_animation(animation)
    except Exception:  # noqa: BLE001 - a face glitch never stops a move
        log.debug("face for a move failed", exc_info=True)


def refusal(ctx: Any) -> str | None:
    """Why the body wouldn't move right now (None = it would, simulated or real)."""
    motion = getattr(ctx, "motion", None)
    if motion is None:
        return "no motion"
    try:
        if motion.status().get("estop"):
            return "emergency stop"
        why = getattr(motion, "refusal", None)
        return why() if callable(why) else None
    except Exception:  # noqa: BLE001
        return None


async def perform(ctx: Any, name: str, *, source: str = "parent") -> bool:
    """Wake up, show the move's face and run the gesture. True when the body did the whole gesture."""
    expression, animations = FACES.get(name, ("happy", ()))
    wake(ctx, source)
    motion = getattr(ctx, "motion", None)
    body: asyncio.Task[Any] | None = None
    if motion is not None and refusal(ctx) is None:
        body = asyncio.ensure_future(motion.run_gesture(name))
    loop = asyncio.get_running_loop()
    end = loop.time() + (MAX_S if body is not None else (FACE_ONLY_S if name == "dance" else 0.0))
    beat = 0
    try:
        while True:
            _face(ctx, expression, animations[beat % len(animations)] if animations else None, BEAT_S + 1.5)
            beat += 1
            if body is None:
                if loop.time() + BEAT_S > end:
                    return False
                await asyncio.sleep(BEAT_S)
                continue
            done, _ = await asyncio.wait({body}, timeout=BEAT_S)
            if done or loop.time() > end:
                break
        return bool(body.result()) if body.done() and not body.cancelled() and body.exception() is None else False
    except asyncio.CancelledError:
        if body is not None:
            body.cancel()
        raise
