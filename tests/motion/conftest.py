"""Fixtures for the motion tests: fast simulated time, a pretend RP2040 base link."""

from __future__ import annotations

from typing import Any, Callable

import pytest

from littlebot.core.clock import ManualClock
from littlebot.motion.controller import MotionController
from littlebot.testing import make_test_context


@pytest.fixture
def make_ctx():
    """make_ctx(**motion_overrides) -> RobotContext."""
    made = []

    def _make(**motion: Any):
        ctx = make_test_context(motion=motion)
        made.append(ctx)
        return ctx

    yield _make
    for c in made:
        c.db.close()


@pytest.fixture
async def make_controller(make_ctx):
    """await make_controller(ctx=None, clock=None, start=True, link_factory=None, **motion) -> MotionController."""
    controllers: list[MotionController] = []

    async def _make(ctx: Any = None, *, clock: Any = None, start: bool = True,
                    link_factory: Callable[[str], Any] | None = None, **motion: Any) -> MotionController:
        ctx = ctx or make_ctx(**motion)
        c = MotionController(ctx, clock=clock or ManualClock(), link_factory=link_factory)
        if start:
            await c.start()
        controllers.append(c)
        return c

    yield _make
    for c in controllers:
        await c.stop()
