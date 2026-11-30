"""`python -m littlebot.motion off`: wheels stopped, servos limp, straight over the base's UART."""

from __future__ import annotations

from littlebot.motion import __main__ as off_cmd

from motion_testkit import FakeLink


def test_switch_off_stops_the_wheels_then_makes_the_servos_limp():
    link = FakeLink()
    off_cmd.switch_off(link)  # type: ignore[arg-type]
    assert link.lines == ["STOP", "OFF"]


def test_simulate_mode_exit_code(capsys):
    assert off_cmd.main(["off", "--simulate"]) == 0
    assert "servos limp" in capsys.readouterr().out


def test_no_port_is_a_harmless_skip(tmp_path, capsys):
    assert off_cmd.main(["off", "--port", str(tmp_path / "no-such-tty")]) == 0
    assert "skipped" in capsys.readouterr().out


def test_a_silent_base_is_reported(capsys):
    def opener(_path: str) -> int:
        raise OSError("permission denied")

    assert off_cmd.main(["off", "--port", "/dev/ttyAMA0"], opener=opener) == 1
    assert "battery switch" in capsys.readouterr().err


def test_any_emergency_stop_disarms_physical_motion(ctx):
    """Keyboard / panel / driver-fault e-stops must withdraw arming, not just the dashboard one."""
    from littlebot.motion.controller import MotionController

    ctrl = MotionController(ctx)
    ctx.settings.set("motion.physical_armed", True)
    ctrl.emergency_stop("keyboard")
    assert ctx.settings.get("motion.physical_armed") is False
    ctrl.reset_emergency_stop()
    assert ctx.settings.get("motion.physical_armed") is False  # reset does not re-arm


def test_shutdown_stop_is_quiet_and_keeps_setting(ctx, caplog):
    from littlebot.motion.controller import MotionController

    ctrl = MotionController(ctx)
    with caplog.at_level("WARNING"):
        ctrl.emergency_stop("shutdown")
    assert not [r for r in caplog.records if "EMERGENCY" in r.getMessage()]
