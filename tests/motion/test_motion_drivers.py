"""Servo outputs: the simulation and the RP2040 base's S / OFF / CENTER lines."""

from __future__ import annotations

import pytest

from littlebot.motion.drivers import DriverError, RP2040Servos, ServoOutput, SimulatedServos

from motion_testkit import FakeLink


def test_both_outputs_meet_the_protocol():
    assert isinstance(SimulatedServos(), ServoOutput)
    assert isinstance(RP2040Servos(FakeLink()), ServoOutput)
    assert SimulatedServos.physical is False and RP2040Servos.physical is True
    assert RP2040Servos.channels == (0, 1, 2) and RP2040Servos.blocking_io is True


def test_simulated_servos_remember_targets_and_go_limp():
    s = SimulatedServos()
    s.set_angle(0, 95.0, 60)
    s.set_angle(2, 20.0, 90)
    assert s.angle(0) == 95.0 and s.energised_channels() == [0, 2]
    s.off(0)
    assert s.energised_channels() == [2]
    s.all_off()
    assert s.energised_channels() == [] and s.all_off_calls == 1
    s.set_angle(1, 500.0, 10_000)  # clamped to the servo's range and the firmware's speeds
    assert s.angle(1) == 180.0 and s.speeds[1] == 600.0
    with pytest.raises(ValueError):
        s.set_angle(1, float("nan"), 60)
    s.close()
    assert s.closed and s.energised_channels() == []
    with pytest.raises(DriverError):
        s.set_angle(0, 90, 60)


def test_simulated_fault_injection():
    s = SimulatedServos()
    s.fail_next(1)
    with pytest.raises(DriverError):
        s.set_angle(0, 90, 60)
    s.set_angle(0, 90, 60)  # only the next call failed
    s.fail_always = True
    with pytest.raises(DriverError):
        s.all_off()


def test_rp2040_servos_send_the_firmware_lines():
    link = FakeLink()
    s = RP2040Servos(link)
    s.set_angle(0, 92.04, 60)
    s.set_angle(2, 20, 90)
    s.set_angle(3, 90, 60)  # no servo 3 on the base (head_tilt): nothing sent
    s.off(1)
    s.off(7)
    s.all_off()
    s.center()
    assert link.lines == ["S 0 92.0 60", "S 2 20.0 90", "OFF 1", "OFF", "CENTER"]
    assert s.describe()["port"] == "/dev/fake"


def test_rp2040_servos_turn_link_errors_into_driver_errors_and_never_close_the_link():
    link = FakeLink()
    s = RP2040Servos(link)
    link.fail = True
    with pytest.raises(DriverError, match="won't take"):
        s.set_angle(0, 90, 60)
    link.fail = False
    s.close()  # limp, but the link stays open: the wheels own it
    assert link.lines == ["OFF"] and link.closed is False
    with pytest.raises(DriverError, match="closed"):
        s.set_angle(0, 90, 60)
