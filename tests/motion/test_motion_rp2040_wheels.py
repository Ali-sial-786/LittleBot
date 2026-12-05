"""v5's base: the wheels and the servos talk to the RP2040 firmware over one serial line (here a pty with a fake
RP2040), through one shared RP2040Link."""

from __future__ import annotations

import asyncio
import os
import select
import threading
import time

import pytest

from littlebot.core.clock import ManualClock
from littlebot.core.config import DriveConfig
from littlebot.motion.controller import ARMED_KEY, MotionController
from littlebot.motion.drive import DriveError, MockDrive, RP2040Wheels, create_drive
from littlebot.motion.drivers import RP2040Servos
from littlebot.motion.rp2040 import LinkError, RP2040Link
from littlebot.testing import make_test_context

from motion_testkit import REAL_BASE

needs_pty = pytest.mark.skipif(not hasattr(os, "openpty"), reason="needs a pty (not on Windows)")


class FakeBase:
    """The RP2040's side of a pty: answers PING (PONG), STOP / CENTER / OFF (OK), records every line."""

    def __init__(self, answer: bool = True) -> None:
        self.master, self.slave = os.openpty()
        os.set_blocking(self.slave, False)
        self.lines: list[str] = []
        self.answer = answer
        self._stop = False
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self) -> None:
        buf = b""
        while not self._stop:
            r, _, _ = select.select([self.master], [], [], 0.05)
            if not r:
                continue
            try:
                buf += os.read(self.master, 1024)
            except OSError:
                return
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode().strip()
                self.lines.append(text)
                word = text.split(" ", 1)[0]
                if text == "PING" and self.answer:
                    os.write(self.master, b"PONG littlebot-base 1\n")
                elif word in ("STOP", "CENTER", "OFF"):
                    os.write(self.master, b"OK\n")
                elif word == "S" and len(text.split()) not in (3, 4):
                    os.write(self.master, b"ERR S: bad line\n")

    def wait_for(self, prefix: str, timeout: float = 2.0) -> str:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            hit = [ln for ln in self.lines if ln.startswith(prefix)]
            if hit:
                return hit[-1]
            time.sleep(0.01)
        raise AssertionError(f"no {prefix!r} line: {self.lines}")

    def close(self) -> None:
        self._stop = True
        self._t.join(timeout=1)
        os.close(self.master)


@pytest.fixture
def base():
    if not hasattr(os, "openpty"):
        pytest.skip("needs a pty (not on Windows)")
    b = FakeBase()
    yield b
    b.close()


def wheels(base: FakeBase, **kw) -> RP2040Wheels:
    cfg = DriveConfig(enabled=True, backend="rp2040", wheel_base_m=0.185, **kw)
    return RP2040Wheels(cfg, opener=lambda _path: base.slave)


def test_opens_when_the_base_answers_and_stops_it_first(base):
    w = wheels(base)
    assert base.wait_for("PING") == "PING" and base.wait_for("STOP") == "STOP"
    assert w.physical is True and w.describe()["driver"] == "RP2040 base"


@needs_pty
def test_a_silent_port_is_refused():
    for make in (lambda b: RP2040Wheels(DriveConfig(enabled=True, backend="rp2040"), opener=lambda _p: b.slave,
                                        probe_s=0.3),
                 lambda b: RP2040Link("/dev/pty", opener=lambda _p: b.slave, probe_s=0.3)):
        b = FakeBase(answer=False)
        try:
            with pytest.raises((DriveError, LinkError), match="no answer"):
                make(b)
        finally:
            b.close()


def test_velocity_becomes_wheel_percents(base):
    w = wheels(base)
    w.set_velocity(0.175, 0.0)                     # half the firmware's 350 mm/s on both wheels
    assert base.wait_for("D ") == "D 50 50"
    w.set_velocity(0.0, 90.0)                      # turning left on the spot: left wheel back, right forwards
    left, right = w.percents(0.0, 90.0)
    assert left < 0 < right and abs(left + right) < 1e-9
    assert base.wait_for("D -") == f"D {left:g} {right:g}"
    assert w.percents(1.0, 0.0) == (100.0, 100.0)  # clamped to the firmware's range
    w.stop()
    assert w.describe()["left_pct"] == 0.0


def test_close_stops_and_releases(base):
    w = wheels(base)
    base.lines.clear()
    w.close()
    assert base.wait_for("STOP") == "STOP"
    assert w.link.closed
    w.set_velocity(0.1, 0.0)  # closed: nothing written, nothing raised
    w.stop()


def test_wheels_and_servos_share_one_link(base):
    """One port, opened once: wheel lines and servo lines land whole, in order, with the replies drained."""
    link = RP2040Link("/dev/pty", opener=lambda _p: base.slave)
    w = RP2040Wheels(DriveConfig(enabled=True, backend="rp2040"), link=link)
    s = RP2040Servos(link)
    s.set_angle(0, 90, 60)
    w.set_velocity(0.175, 0.0)
    s.set_angle(2, 20, 90)
    s.center()
    s.off(1)
    s.all_off()
    w.stop()
    assert base.wait_for("STOP") and base.wait_for("OFF 1")
    time.sleep(0.1)
    commands = {"S", "D", "STOP", "CENTER", "OFF"}  # (a pty echoes the fake's own replies back: leave those out)
    assert [ln for ln in base.lines if ln.split(" ", 1)[0] in commands] == [
        "STOP", "S 0 90.0 60", "D 50 50", "S 2 20.0 90", "CENTER", "OFF 1", "OFF", "STOP"]
    assert link.ping(1.0) is True  # the OK replies were drained, never piled up
    s.close()
    assert not link.closed  # the servos never close the wheels' link
    w.close()
    assert link.closed


def test_following_a_face_leaves_out_the_tilt_v5_has_no_servo_for(base):
    """Real servos: head_tilt (channel 3) is simulation only. A face high in the view must not start "turns" of it
    (they can't move the camera, never end, and held up the pan), and the pan follows on its own."""
    ctx = make_test_context(motion={**REAL_BASE, "settle_seconds": 0.0})
    clock = ManualClock()

    async def go() -> None:
        c = MotionController(ctx, clock=clock,
                             link_factory=lambda port: RP2040Link(port, opener=lambda _p: base.slave))
        await c.start()
        try:
            ctx.settings.set(ARMED_KEY, True)
            for _ in range(3):  # straight ahead, high in the view: nothing to do
                assert c.look_at(0.5, 0.05) is True
                clock.advance(0.5)
                await asyncio.sleep(0.02)
            st = c.status()
            assert st["look"]["follows"] == 0 and st["moving"] is False
            assert st["joints"]["head_tilt"]["angle"] == pytest.approx(90)
            for _ in range(2):  # to one side and high: the pan turns, the tilt stays
                assert c.look_at(0.8, 0.05) is True
                clock.advance(0.5)
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.3)
            st = c.status()
            assert st["look"]["follows"] == 1
            assert st["joints"]["head_tilt"]["target"] == pytest.approx(90)
            assert st["joints"]["head"]["target"] != pytest.approx(st["joints"]["head"]["neutral"])
        finally:
            await c.stop()

    try:
        asyncio.run(go())
    finally:
        ctx.db.close()


def test_controller_drives_servos_on_the_wheels_link(base):
    """The real thing end to end: create_drive opens the port, the servos use the same link, arming gates them."""
    ctx = make_test_context(motion={**REAL_BASE, "settle_seconds": 0.0})

    async def go() -> None:
        c = MotionController(ctx, clock=ManualClock(),
                             link_factory=lambda port: RP2040Link(port, opener=lambda _p: base.slave))
        await c.start()
        try:
            assert c.physical and c.servos.link is c.drive.wheels.link
            assert await c.move_joint("left_arm", 60) is False  # not armed
            ctx.settings.set(ARMED_KEY, True)
            assert await c.move_joint("left_arm", 60) is True
            await asyncio.sleep(0.3)  # the last target is written off the loop, the fake base reads it in a thread
            assert base.wait_for("S 1 ") == "S 1 60.0 150"
            assert base.lines.index("S 1 20.0 150") < base.lines.index("S 1 60.0 150")  # primed at neutral first
            c.emergency_stop("test")
            assert base.wait_for("OFF") == "OFF"
        finally:
            await c.stop()

    try:
        asyncio.run(go())
    finally:
        ctx.db.close()
    assert base.lines.count("PING") == 1  # opened (and pinged) once


def test_create_drive_needs_physical_enabled_and_falls_back_without_a_base():
    cfg = DriveConfig(enabled=True, backend="rp2040", port="/nonexistent/tty")
    d = create_drive(cfg, physical_enabled=False)
    assert isinstance(d, MockDrive) and "physical_enabled" in d.status().get("note", "")
    d = create_drive(cfg, physical_enabled=True)
    assert isinstance(d, MockDrive) and "unavailable" in d.status().get("note", "")
