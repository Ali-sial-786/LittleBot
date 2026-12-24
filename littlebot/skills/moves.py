"""Moves by voice: "dance", "wave", "do a little dance for us", "raise your arms", "celebrate", "look left".

The head and arms are ``ctx.motion`` (littlebot/motion/controller.py): the limits, the arming and the emergency
stop live there. ``do_move`` starts the move in the background (the answer is spoken while LittleBot moves) with a
face to match (littlebot/motion/show.py), awake first if it slept. When the motors are locked the face still
does it, and the answer says who unlocks them.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from littlebot.motion import show
from littlebot.skills.base import Skill, ToolSpec, err, ok, tool

log = logging.getLogger("littlebot.skills.moves")

# what people ask for -> the gesture
MOVES: dict[str, str] = {
    "dance": "dance", "wave": "wave_hello", "wave_goodbye": "wave_goodbye", "celebrate": "celebrate",
    "raise_arms": "raise_arms", "wiggle": "arm_wiggle", "look_left": "look_left", "look_right": "look_right",
    "shake_head": "shake", "shrug": "shrug",
}
LOCKED = (
    ("not armed", "the motors are locked: a grown-up unlocks them on the dashboard (Camera & drive page, arm the motors)"),
    ("emergency stop", "the emergency stop is on: a grown-up resets it on the dashboard"),
)


class Moves(Skill):
    name = "moves"

    def __init__(self, ctx: Any, **kwargs: Any) -> None:
        super().__init__(ctx, **kwargs)
        self._task: asyncio.Task[Any] | None = None

    def available(self) -> bool:
        return getattr(self.ctx, "motion", None) is not None

    def tools(self) -> list[ToolSpec]:
        return [
            tool("do_move", "Make LittleBot move its head and arms: dance, wave, celebrate and so on, with a face "
                 "to match on its screen. Use it whenever someone asks LittleBot to dance, wave, celebrate, raise "
                 "its arms, wiggle, shrug or look left or right.",
                 {"move": {"type": "string", "enum": list(MOVES)}}, ("move",)),
        ]

    def prompt_note(self) -> str:
        return ("Moves: do_move for \"dance\", \"wave\", \"celebrate\", \"raise your arms\", \"wiggle\", \"shrug\", "
                "\"look left / right\". Answer in a few happy words (\"Watch this!\"); the move starts as you speak. "
                "If the tool says the motors are locked, say so simply: the face still does the move.")

    async def run(self, tool_name: str, args: dict[str, Any]) -> str:
        if tool_name != "do_move":
            return err(f"moves has no tool called {tool_name}")
        move = str(args.get("move") or "").strip().lower().replace(" ", "_")
        gesture = MOVES.get(move)
        if gesture is None:
            return err(f"unknown move; the moves are: {', '.join(MOVES)}")
        why = show.refusal(self.ctx)
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = asyncio.get_running_loop().create_task(show.perform(self.ctx, gesture, source="voice"),
                                                            name="moves-skill")
        if why:
            words = next((w for key, w in LOCKED if key in why.lower()), why)
            return ok(f"only the face is doing the {move.replace('_', ' ')}: the head and arms can't move, {words}")
        return ok(f"doing the {move.replace('_', ' ')} now")

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
