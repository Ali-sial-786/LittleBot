"""Joint limits, joint angle -> servo angle, and configuration validation."""

from __future__ import annotations

import math

import pytest

from littlebot.core.config import MotionConfig, ServoChannelConfig
from littlebot.motion.joints import JointSpec, MotionConfigError, build_joint_specs, validate_specs


def spec(**kw) -> JointSpec:
    base = dict(name="j", channel=0, neutral=90.0, min_angle=0.0, max_angle=180.0)
    base.update(kw)
    return JointSpec(**base)


def default_specs() -> dict[str, JointSpec]:
    return build_joint_specs(MotionConfig())


# ----------------------------------------------------------------- mapping
@pytest.mark.parametrize("angle,servo", [(0, 0), (45, 45), (90, 90), (180, 180)])
def test_servo_angle_is_the_joint_angle(angle, servo):
    assert spec().servo_angle(angle) == pytest.approx(servo)


@pytest.mark.parametrize("angle,servo", [(0, 180), (45, 135), (90, 90), (180, 0)])
def test_servo_angle_inverted(angle, servo):
    s = spec(inverted=True)
    assert s.servo_angle(angle) == pytest.approx(servo)
    assert s.joint_angle(servo) == pytest.approx(angle)


def test_default_joints_map_to_the_v5_servos():
    specs = default_specs()
    assert {n: s.channel for n, s in specs.items()} == {"head": 0, "left_arm": 1, "right_arm": 2, "head_tilt": 3}
    assert specs["head"].servo_angle(90) == pytest.approx(90)
    # right arm is inverted: joint 160 == servo 20 == left arm joint 20 (the arms mirror each other)
    assert specs["right_arm"].servo_angle(160) == pytest.approx(20)
    assert specs["right_arm"].servo_angle(160) == pytest.approx(specs["left_arm"].servo_angle(20))


def test_commands_are_hard_clamped():
    head = default_specs()["head"]  # 50..130
    assert head.clamp(500) == 130 and head.clamp(-90) == 50
    assert head.servo_angle(500) == pytest.approx(130)
    assert head.servo_angle(-90) == pytest.approx(50)
    with pytest.raises(ValueError):
        head.clamp(float("nan"))
    with pytest.raises(ValueError):
        head.clamp(float("inf"))


def test_normalised_positions_follow_positive_direction():
    specs = default_specs()
    head, left, right = specs["head"], specs["left_arm"], specs["right_arm"]
    assert head.resolve(0) == 90 and head.resolve(1) == 130 and head.resolve(-1) == 50
    assert head.resolve(0.5) == pytest.approx(110)
    assert left.resolve(1) == 150 and left.resolve(-1) == 10
    assert right.resolve(1) == 30 and right.resolve(-1) == 170  # raise = toward min for the right arm
    assert right.resolve(5) == 30  # clamped to +-1
    with pytest.raises(ValueError):
        head.resolve(math.nan)
    for s in (head, left, right):  # normalise() is the inverse of resolve()
        for v in (-1.0, -0.3, 0.0, 0.25, 0.8, 1.0):
            assert s.normalise(s.resolve(v)) == pytest.approx(v)
    assert right.normalise(30) == 1.0 and right.normalise(170) == -1.0


# ----------------------------------------------------------------- validation
def test_default_config_is_valid():
    specs = default_specs()
    assert set(specs) == {"head", "head_tilt", "left_arm", "right_arm"}
    for s in specs.values():
        assert s.min_angle < s.neutral < s.max_angle


@pytest.mark.parametrize("override,needle", [
    ({"neutral": 10.0, "min_angle": 20.0}, "min_angle < neutral"),
    ({"neutral": 140.0}, "min_angle < neutral"),
    ({"max_angle": 200.0}, "<= 180"),
    ({"max_speed_dps": 0.0}, "max_speed_dps"),
    ({"max_speed_dps": 500.0}, "max_speed_dps"),
    ({"max_accel_dps2": 5000.0}, "max_accel_dps2"),
    ({"channel": 16}, "channel"),
    ({"neutral": float("nan")}, "finite"),
])
def test_invalid_joint_config_rejected(override, needle):
    servos = MotionConfig().servos
    servos["head"] = ServoChannelConfig.model_validate({**servos["head"].model_dump(), **override})
    with pytest.raises(MotionConfigError) as e:
        build_joint_specs(MotionConfig(servos=servos))
    assert needle in str(e.value)


def test_duplicate_channels_and_global_settings_rejected():
    servos = MotionConfig().servos
    servos["left_arm"] = ServoChannelConfig.model_validate({**servos["left_arm"].model_dump(), "channel": 0})
    with pytest.raises(MotionConfigError, match="already used"):
        build_joint_specs(MotionConfig(servos=servos))
    with pytest.raises(MotionConfigError, match="update_hz"):
        build_joint_specs(MotionConfig(update_hz=1000))
    with pytest.raises(MotionConfigError, match="speed_scale"):
        build_joint_specs(MotionConfig(speed_scale=2.0))
    assert validate_specs({}) == ["no servos configured"]


def test_speed_boost_raises_the_limits_up_to_its_own_ceilings():
    from littlebot.core.config import load_config
    from littlebot.motion.joints import BOOSTED_MAX_ACCEL_DPS2, BOOSTED_MAX_SPEED_DPS

    plain = build_joint_specs(MotionConfig())
    fast = build_joint_specs(MotionConfig(speed_boost=1.6))
    assert plain["head"].speed_limit == 120.0 and fast["head"].speed_limit == pytest.approx(192.0)
    assert fast["left_arm"].speed_limit == pytest.approx(240.0) and fast["head"].accel_limit == pytest.approx(640.0)
    top = build_joint_specs(MotionConfig(speed_boost=2.5))
    assert top["left_arm"].speed_limit == BOOSTED_MAX_SPEED_DPS and top["left_arm"].accel_limit <= BOOSTED_MAX_ACCEL_DPS2
    with pytest.raises(MotionConfigError, match="speed_boost"):
        build_joint_specs(MotionConfig(speed_boost=3.0))
    with pytest.raises(MotionConfigError, match="speed_boost"):
        build_joint_specs(MotionConfig(speed_boost=0.5))
    build_joint_specs(load_config("pi", include_local=False).motion)  # the Pi's own setting is valid
