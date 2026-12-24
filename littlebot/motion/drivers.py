"""Servo outputs: where the motion controller's joint angles go.

* ``SimulatedServos`` - no I/O: remembers what each servo was told (the simulator, the dashboard drawing, tests).
  It is what runs unless ``motion.servo_output: rp2040`` AND ``motion.physical_enabled`` AND the RP2040 base
  answered at start.
* ``RP2040Servos``    - v5's base (firmware/base_controller/main.py): ``S <n> <deg> <deg/s>`` moves servo n,
  ``OFF`` / ``OFF <n>`` makes them limp, ``CENTER`` puts all three at 90. It writes on the wheels' ``RP2040Link``
  (motion/rp2040.py): one port, never opened twice. The firmware ramps each servo at the deg/s it was given (the
  controller sends the joint's ``max_speed_dps``), so the Pi only sends new targets, at most ~10 a second.

Angles here are SERVO degrees 0..180 (the controller has already applied ``inverted`` and the joint limits; the
firmware clamps again to its own ``s<n>_min`` .. ``s<n>_max``). Nothing here decides whether a servo may move: that
is MotionController's job (physical_enabled + servo_output + a parent's arming - see docs/MOTION_SAFETY.md).
"""

from __future__ import annotations

import collections
import math
import threading
import time
from typing import Any, Protocol, runtime_checkable

from littlebot.motion.rp2040 import LinkError, RP2040Link

RP2040_CHANNELS = (0, 1, 2)  # v5: 0 head (pan), 1 left arm, 2 right arm
MIN_DPS, MAX_DPS = 5.0, 600.0  # what the firmware accepts


class DriverError(RuntimeError):
    """A servo command could not be sent."""


@runtime_checkable
class ServoOutput(Protocol):
    """What MotionController needs from a servo output.

    ``physical`` is True when real servos move. ``channels`` are the servo numbers it can drive (a joint on another
    channel moves in the simulation only). ``blocking_io`` is True when calls do real I/O (run off the event loop).
    """

    physical: bool
    channels: tuple[int, ...]
    blocking_io: bool

    def set_angle(self, channel: int, degrees: float, dps: float) -> None:
        """Servo ``channel`` toward ``degrees`` (servo degrees 0..180) at ``dps`` degrees a second."""

    def off(self, channel: int) -> None:
        """One servo limp (no more pulses)."""

    def all_off(self) -> None:
        """Every servo limp; must work from any thread."""

    def close(self) -> None: ...

    def describe(self) -> dict[str, Any]: ...


def _check(channel: int, degrees: float, dps: float) -> tuple[int, float, float]:
    ch = int(channel)
    deg, speed = float(degrees), float(dps)
    if not (math.isfinite(deg) and math.isfinite(speed)):
        raise ValueError("servo angle and speed must be finite numbers")
    return ch, min(180.0, max(0.0, deg)), min(MAX_DPS, max(MIN_DPS, speed))


class SimulatedServos:
    """No I/O. ``angles`` holds what each energised servo was last told (None = limp); ``history`` records
    ``(t, channel | None, degrees | None)`` for every change (channel None = all off).

    Fault injection for tests: ``fail_always = True`` (a broken link) or ``fail_next(n)`` makes calls raise
    ``DriverError`` like a real port would.
    """

    physical = False
    blocking_io = False

    def __init__(self, channels: tuple[int, ...] = tuple(range(16)), *, history: int = 5000) -> None:
        self.channels = tuple(channels)
        self.angles: dict[int, float | None] = {}
        self.speeds: dict[int, float] = {}
        self.history: collections.deque[tuple[float, int | None, float | None]] = collections.deque(maxlen=history)
        self.writes = 0
        self.all_off_calls = 0
        self.closed = False
        self.fail_always = False
        self._fail_count = 0
        self._lock = threading.Lock()

    def fail_next(self, n: int = 1) -> None:
        self._fail_count = max(0, int(n))

    def _maybe_fail(self) -> None:
        if self.fail_always or self._fail_count > 0:
            if self._fail_count > 0:
                self._fail_count -= 1
            raise DriverError("simulated servo link failure")

    def set_angle(self, channel: int, degrees: float, dps: float) -> None:
        ch, deg, speed = _check(channel, degrees, dps)
        with self._lock:
            if self.closed:
                raise DriverError("servo output is closed")
            self._maybe_fail()
            self.angles[ch], self.speeds[ch] = deg, speed
            self.writes += 1
            self.history.append((time.monotonic(), ch, deg))

    def off(self, channel: int) -> None:
        with self._lock:
            self._maybe_fail()
            self.angles[int(channel)] = None
            self.history.append((time.monotonic(), int(channel), None))

    def all_off(self) -> None:
        with self._lock:
            self._maybe_fail()
            for ch in self.angles:
                self.angles[ch] = None
            self.all_off_calls += 1
            self.history.append((time.monotonic(), None, None))

    def angle(self, channel: int) -> float | None:
        """What servo ``channel`` is holding now (None = limp)."""
        return self.angles.get(int(channel))

    def energised_channels(self) -> list[int]:
        return sorted(ch for ch, a in self.angles.items() if a is not None)

    def close(self) -> None:
        try:
            self.all_off()
        except DriverError:
            pass
        self.closed = True

    def describe(self) -> dict[str, Any]:
        return {"driver": "simulated servos", "simulated": True, "energised_channels": self.energised_channels(),
                "writes": self.writes, "closed": self.closed}


class RP2040Servos:
    """The v5 base's three servo outputs, over the wheels' link (never its own port)."""

    physical = True
    blocking_io = True  # a line can wait up to 0.2 s for the UART: off the event loop
    channels = RP2040_CHANNELS

    def __init__(self, link: RP2040Link) -> None:
        self.link = link
        self.angles: dict[int, float | None] = {}
        self.writes = 0
        self.closed = False

    def _send(self, line: str) -> None:
        if self.closed:
            raise DriverError("servo output is closed")
        try:
            self.link.send(line)
        except LinkError as e:
            raise DriverError(str(e)) from e

    def set_angle(self, channel: int, degrees: float, dps: float) -> None:
        ch, deg, speed = _check(channel, degrees, dps)
        if ch not in self.channels:
            return  # no such servo on the base (e.g. head_tilt): simulation only
        self._send(f"S {ch} {deg:.1f} {speed:.0f}")
        self.angles[ch] = deg
        self.writes += 1

    def off(self, channel: int) -> None:
        if int(channel) in self.channels:
            self._send(f"OFF {int(channel)}")
            self.angles[int(channel)] = None

    def all_off(self) -> None:
        self._send("OFF")
        for ch in self.angles:
            self.angles[ch] = None

    def center(self) -> None:
        """All three servos to 90 (the firmware's CENTER: for fitting the pinion and the arms, not a pose)."""
        self._send("CENTER")

    def close(self) -> None:
        """Servos limp; the link itself belongs to the wheels (they close it after us)."""
        if self.closed:
            return
        try:
            self.all_off()
        except DriverError:
            pass
        self.closed = True

    def describe(self) -> dict[str, Any]:
        return {"driver": "RP2040 base servos", "port": self.link.port, "closed": self.closed,
                "energised_channels": sorted(ch for ch, a in self.angles.items() if a is not None),
                "writes": self.writes}


__all__ = ["DriverError", "RP2040Servos", "RP2040_CHANNELS", "ServoOutput", "SimulatedServos"]
