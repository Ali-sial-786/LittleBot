"""Joint model: limits, joint angle <-> servo angle, and config validation.

Angle conventions (see docs/modules/motion.md):

* A **joint angle** is what config, gestures, the API and status use: degrees 0..180.
* The **servo angle** is joint angle, or ``180 - joint angle`` when ``inverted`` (a
  mirrored mounting). That is what goes to the RP2040 base (``S <n> <servo angle>``); its firmware
  turns it into a pulse (``us_min`` .. ``us_max``) and clamps it to its own limits (``s<n>_min`` ..).
* Every command is HARD-clamped to ``[min_angle, max_angle]``.
* Gestures use **normalised positions**: 0 = neutral, +1 = the limit named by
  ``positive_toward`` (arms: raised; head (pan): looking to the robot's left; head_tilt:
  looking up), -1 = the other.
* **Soft limits** (``soft_min`` .. ``soft_max``, ``soft_margin_deg`` inside the hard ones) bound
  look_at() and body-language targets; the hard limits bound everything.

Joint names: ``head`` is the head's PAN axis (kept as "head" for compatibility with configs
and activities), ``head_tilt`` its TILT axis (no servo on v5: simulation only), ``left_arm`` /
``right_arm`` the shoulders. Any subset may be configured: gestures and look_at skip missing joints.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, replace
from typing import Any, Iterable, Mapping

from littlebot.core.config import MotionConfig, ServoChannelConfig

SERVO_RANGE_DEG = 180.0
HARD_MAX_SPEED_DPS = 180.0  # no configuration can make a joint faster than this
HARD_MAX_ACCEL_DPS2 = 720.0
# motion.speed_boost (a robot whose servos can go faster than its measured config says) raises a joint's limits
# up to these, and no further
BOOSTED_MAX_SPEED_DPS = 300.0
BOOSTED_MAX_ACCEL_DPS2 = 1200.0
MAX_SPEED_BOOST = 2.5
MAX_SOFT_MARGIN_DEG = 20.0

HEAD_PAN = "head"  # turn left / right (+ = the robot's left)
HEAD_TILT = "head_tilt"  # nod up / down (+ = up)
LEFT_ARM = "left_arm"
RIGHT_ARM = "right_arm"
HEAD_JOINTS = (HEAD_PAN, HEAD_TILT)
NUM_CHANNELS = 16  # channel numbers a joint may use (the v5 base drives 0..2; the others are simulation only)
MIN_UPDATE_HZ, MAX_UPDATE_HZ = 5.0, 200.0

_NAME_RE = re.compile(r"^[a-z0-9_]{1,40}$")


class MotionConfigError(ValueError):
    """Motion configuration is unsafe or inconsistent; motion stays disabled."""

    def __init__(self, errors: Iterable[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors) or "invalid motion configuration")


# --------------------------------------------------------------------------- joint spec
def _boosted(value: float, boost: float, ceiling: float, boosted_ceiling: float) -> float:
    base = min(float(value), ceiling)
    b = max(1.0, min(float(boost), MAX_SPEED_BOOST))
    return base if b <= 1.0 else min(base * b, boosted_ceiling)


@dataclass(frozen=True)
class JointSpec:
    name: str
    channel: int
    neutral: float
    min_angle: float
    max_angle: float
    max_speed_dps: float = 90.0
    max_accel_dps2: float = 200.0
    inverted: bool = False
    positive_toward: str = "max"
    soft_margin_deg: float = 0.0
    boost: float = 1.0  # motion.speed_boost: multiplies the speed and acceleration limits (1 = as configured)

    @classmethod
    def from_config(cls, name: str, cfg: ServoChannelConfig) -> "JointSpec":
        return cls(
            name=name, channel=int(cfg.channel), neutral=float(cfg.neutral),
            min_angle=float(cfg.min_angle), max_angle=float(cfg.max_angle),
            max_speed_dps=float(cfg.max_speed_dps), max_accel_dps2=float(cfg.max_accel_dps2),
            inverted=bool(cfg.inverted), positive_toward=str(cfg.positive_toward),
            soft_margin_deg=float(cfg.soft_margin_deg),
        )

    # -- limits -----------------------------------------------------------
    @property
    def speed_limit(self) -> float:
        """Effective max speed (deg/s): config value, never above the hard ceiling."""
        return max(1e-6, _boosted(self.max_speed_dps, self.boost, HARD_MAX_SPEED_DPS, BOOSTED_MAX_SPEED_DPS))

    @property
    def accel_limit(self) -> float:
        return max(1e-6, _boosted(self.max_accel_dps2, self.boost, HARD_MAX_ACCEL_DPS2, BOOSTED_MAX_ACCEL_DPS2))

    def clamp(self, angle: float) -> float:
        """Hard-clamp a joint angle to [min_angle, max_angle]. Non-finite values -> ValueError."""
        a = float(angle)
        if not math.isfinite(a):
            raise ValueError(f"{self.name}: angle must be a finite number")
        return min(self.max_angle, max(self.min_angle, a))

    def is_within(self, angle: float, tol: float = 1e-6) -> bool:
        return self.min_angle - tol <= angle <= self.max_angle + tol

    @property
    def soft_min(self) -> float:
        """Lower soft limit: ``soft_margin_deg`` inside min_angle (never past neutral)."""
        return min(self.neutral, self.min_angle + max(0.0, self.soft_margin_deg))

    @property
    def soft_max(self) -> float:
        return max(self.neutral, self.max_angle - max(0.0, self.soft_margin_deg))

    def soft_clamp(self, angle: float) -> float:
        """Clamp to the soft limits (look_at / body language targets). Non-finite -> ValueError."""
        a = self.clamp(angle)
        return min(self.soft_max, max(self.soft_min, a))

    def toward(self, angle: float, degrees: float) -> float:
        """``angle`` moved ``degrees`` in the positive (normalised) direction; not clamped."""
        return float(angle) + (float(degrees) if self.positive_toward == "max" else -float(degrees))

    # -- mapping --------------------------------------------------------------
    def servo_angle(self, angle: float) -> float:
        """Joint angle -> the servo angle sent to the base (clamped to the joint limits first)."""
        a = self.clamp(angle)
        return SERVO_RANGE_DEG - a if self.inverted else a

    def joint_angle(self, servo_angle: float) -> float:
        """Inverse of ``servo_angle`` (not clamped; for diagnostics and tests)."""
        s = float(servo_angle)
        return SERVO_RANGE_DEG - s if self.inverted else s

    def resolve(self, value: float) -> float:
        """Normalised gesture position (-1..1, 0 = neutral) -> joint angle (within limits)."""
        v = float(value)
        if not math.isfinite(v):
            raise ValueError(f"{self.name}: position must be finite")
        v = max(-1.0, min(1.0, v))
        pos_end = self.max_angle if self.positive_toward == "max" else self.min_angle
        neg_end = self.min_angle if self.positive_toward == "max" else self.max_angle
        end = pos_end if v >= 0 else neg_end
        return self.clamp(self.neutral + abs(v) * (end - self.neutral))

    def normalise(self, angle: float) -> float:
        """Inverse of ``resolve``: joint angle -> normalised position -1..1 (for drawing / UIs)."""
        a = self.clamp(angle)
        pos_end = self.max_angle if self.positive_toward == "max" else self.min_angle
        neg_end = self.min_angle if self.positive_toward == "max" else self.max_angle
        offset = a - self.neutral
        if offset == 0:
            return 0.0
        if (offset > 0) == (pos_end > self.neutral):
            return max(-1.0, min(1.0, offset / (pos_end - self.neutral)))
        return max(-1.0, min(1.0, -offset / (neg_end - self.neutral)))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_joint(spec: JointSpec) -> list[str]:
    errs: list[str] = []
    n = spec.name
    if not _NAME_RE.match(n):
        errs.append(f"joint name {n!r} must be lowercase letters, digits or _")
    nums = {k: getattr(spec, k) for k in ("neutral", "min_angle", "max_angle", "max_speed_dps", "max_accel_dps2",
                                          "soft_margin_deg")}
    bad = [k for k, v in nums.items() if not isinstance(v, (int, float)) or not math.isfinite(float(v))]
    if bad:
        return errs + [f"{n}: {', '.join(bad)} must be finite numbers"]
    if not 0 <= spec.channel < NUM_CHANNELS:
        errs.append(f"{n}: channel {spec.channel} outside 0..{NUM_CHANNELS - 1}")
    if not 0.0 <= spec.min_angle < spec.neutral < spec.max_angle <= SERVO_RANGE_DEG:
        errs.append(f"{n}: need 0 <= min_angle < neutral < max_angle <= 180 "
                    f"(got min={spec.min_angle:g}, neutral={spec.neutral:g}, max={spec.max_angle:g})")
    if not 0 < spec.max_speed_dps <= HARD_MAX_SPEED_DPS:
        errs.append(f"{n}: max_speed_dps must be in (0, {HARD_MAX_SPEED_DPS:g}] (got {spec.max_speed_dps:g})")
    if not 0 < spec.max_accel_dps2 <= HARD_MAX_ACCEL_DPS2:
        errs.append(f"{n}: max_accel_dps2 must be in (0, {HARD_MAX_ACCEL_DPS2:g}] (got {spec.max_accel_dps2:g})")
    if spec.positive_toward not in ("max", "min"):
        errs.append(f"{n}: positive_toward must be 'max' or 'min'")
    if not 0.0 <= spec.soft_margin_deg <= MAX_SOFT_MARGIN_DEG:
        errs.append(f"{n}: soft_margin_deg must be 0..{MAX_SOFT_MARGIN_DEG:g} (got {spec.soft_margin_deg:g})")
    return errs


def validate_specs(specs: Mapping[str, JointSpec], *, update_hz: float = 50) -> list[str]:
    errs: list[str] = []
    if not specs:
        errs.append("no servos configured")
    channels: dict[int, str] = {}
    for name, spec in specs.items():
        if name != spec.name:
            errs.append(f"joint key {name!r} does not match spec name {spec.name!r}")
        errs.extend(validate_joint(spec))
        if spec.channel in channels:
            errs.append(f"{name}: channel {spec.channel} already used by {channels[spec.channel]}")
        channels.setdefault(spec.channel, name)
    if not MIN_UPDATE_HZ <= float(update_hz) <= MAX_UPDATE_HZ:
        errs.append(f"update_hz must be {MIN_UPDATE_HZ:g}..{MAX_UPDATE_HZ:g} (got {update_hz})")
    return errs


def validate_motion_settings(cfg: MotionConfig) -> list[str]:
    errs: list[str] = []
    checks = {
        "speed_scale": (cfg.speed_scale, 0.0, 1.0, False),
        "speed_boost": (cfg.speed_boost, 1.0, MAX_SPEED_BOOST, True),
        "homing_speed_factor": (cfg.homing_speed_factor, 0.0, 1.0, False),
        "positions_hz": (cfg.positions_hz, 0.0, 60.0, False),
        "min_move_seconds": (cfg.min_move_seconds, 0.0, 10.0, True),
        "settle_seconds": (cfg.settle_seconds, 0.0, 10.0, True),
        "release_when_idle_seconds": (cfg.release_when_idle_seconds, 0.0, 3600.0, True),
    }
    for key, (v, lo, hi, lo_inclusive) in checks.items():
        ok = math.isfinite(v) and (lo <= v if lo_inclusive else lo < v) and v <= hi
        if not ok:
            errs.append(f"motion.{key}={v} outside {'[' if lo_inclusive else '('}{lo:g}, {hi:g}]")
    return errs


def build_joint_specs(cfg: MotionConfig) -> dict[str, JointSpec]:
    """Config -> validated joint specs. Raises MotionConfigError."""
    specs = {name: replace(JointSpec.from_config(name, sc), boost=float(cfg.speed_boost))
             for name, sc in cfg.servos.items()}
    errs = validate_specs(specs, update_hz=cfg.update_hz)
    errs += validate_motion_settings(cfg)
    if errs:
        raise MotionConfigError(errs)
    return specs
