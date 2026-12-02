"""Shared helpers for the motion tests (imported by conftest.py and test modules)."""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from littlebot.motion.controller import MotionController
from littlebot.motion.rp2040 import LinkError

DEFAULT_JOINTS = {"head", "head_tilt", "left_arm", "right_arm"}
# v5 for real: the wheels and the servos on the RP2040 base (a parent still has to arm them)
REAL_BASE = {"physical_enabled": True, "servo_output": "rp2040", "drive": {"enabled": True, "backend": "rp2040"}}


class FakeLink:
    """Stands in for RP2040Link (no port): records every line; ``fail = True`` makes sends raise like a dead UART."""

    def __init__(self, port: str = "/dev/fake") -> None:
        self.port = port
        self.lines: list[str] = []
        self.fail = False
        self.closed = False

    def send(self, line: str) -> None:
        if self.fail:
            raise LinkError("the base's port won't take more bytes")
        if not self.closed:
            self.lines.append(line)

    def ping(self, timeout_s: float = 1.0) -> bool:
        return not self.fail

    def close(self) -> None:
        self.closed = True

    def describe(self) -> dict[str, Any]:
        return {"port": self.port, "open": not self.closed}

    def servo_lines(self, n: int | None = None) -> list[tuple[int, float, float]]:
        """The ``S <n> <deg> <dps>`` lines as numbers (only servo ``n`` when given)."""
        out = []
        for ln in self.lines:
            parts = ln.split()
            if parts[0] == "S" and (n is None or int(parts[1]) == n):
                out.append((int(parts[1]), float(parts[2]), float(parts[3])))
        return out


async def run_until(predicate: Callable[[], bool], max_iterations: int = 20000) -> None:
    """Yield to the loop until predicate() holds (simulated time advances via ManualClock)."""
    for _ in range(max_iterations):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")


def record_writes(controller: MotionController) -> list[tuple[float, int, float]]:
    """Wrap the controller's servo output so every target sent is recorded as (clock time, channel, servo degrees)."""
    log: list[tuple[float, int, float]] = []
    servos = controller.servos
    original = servos.set_angle

    def _rec(channel: int, degrees: float, dps: float) -> None:
        log.append((controller._clock.now(), channel, degrees))  # noqa: SLF001
        original(channel, degrees, dps)

    servos.set_angle = _rec  # type: ignore[method-assign]
    return log
