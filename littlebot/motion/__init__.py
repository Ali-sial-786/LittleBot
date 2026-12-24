"""Motion subsystem: joints, gestures, look_at, the wheels and e-stop, on v5's RP2040 base (or simulated).

Anything that really moves needs two independent keys: config (``motion.physical_enabled``, plus
``motion.drive.backend: rp2040`` for the wheels and ``motion.servo_output: rp2040`` for the servos)
AND a parent arming it at runtime (``motion.physical_armed``, never persisted). See
docs/MOTION_SAFETY.md and docs/modules/motion.md.
"""

from __future__ import annotations

from typing import Any


def create_service(ctx: Any) -> Any:
    """Factory used by app/robot.py. Returns a MotionController (MotionAPI + Service)."""
    from littlebot.motion.controller import MotionController

    return MotionController(ctx)


__all__ = ["create_service"]
