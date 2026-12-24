"""Motion, for the Drive card (Camera & drive page): the motors' state (wheels and servos, live or simulated), the
guarded arming, the emergency stop, the arms and head (hold-to-move, neutral, gestures) and the wheels
(hold-to-drive, a set distance, a turn)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from littlebot.dashboard.deps import DashState, get_dash, log
from littlebot.dashboard.models import (
    ARM_PHRASE, ArmBody, DriveBody, DriveMoveBody, DriveTurnBody, GestureBody, HoldBody, JointBody,
)

router = APIRouter(prefix="/api/motion", tags=["motion"])

SERVO_HINT = ("Simulated: the arms and head aren't wired yet. Once they are, set motion.servo_output: rp2040 in "
              "config/local.yaml and restart LittleBot.")
HOLD_SPEED_DPS = 150.0  # hold-to-move: brisk but easy to stop where you want (each joint's own top speed still caps it)
HOLD_TIMEOUT_S = 1.0  # ... that stops by itself when the page stops re-sending (a dropped phone, a lost Wi-Fi)
HOLD_TASK = "motion-hold"


def _drive_status(motion: Any) -> tuple[dict[str, Any] | None, str | None]:
    drive = getattr(motion, "drive", None) if motion is not None else None
    if drive is None:
        return None, None
    return drive.status(), drive.refusal()


def _view(dash: DashState) -> dict[str, Any]:
    ctx = dash.ctx
    motion = ctx.motion
    cfg = ctx.config.motion
    physical = bool(cfg.physical_enabled)
    status = motion.status() if motion is not None else {"status": "unavailable", "joints": {}}
    armed_setting = bool(ctx.settings.get("motion.physical_armed"))
    armed = physical and bool(status.get("armed", armed_setting))
    simulation_only = (not physical) or bool(status.get("simulation_only", False))
    reason = str(status.get("reason") or "")
    if not reason and not physical:
        reason = "Physical motion is disabled in the configuration (motion.physical_enabled: false)."
    refusal = getattr(motion, "refusal", None)
    drive, drive_refusal = _drive_status(motion)
    return {
        "available": motion is not None,
        "status": status,
        "gestures": motion.gestures() if motion is not None else [],
        "physical_enabled": physical,
        "armed": armed,  # as reported by the motion module
        "arm_requested": physical and armed_setting,  # the parent's motion.physical_armed setting
        "arm_phrase": ARM_PHRASE if physical else None,
        # the servos (arms and head)
        "servo_output": cfg.servo_output,
        "simulation_only": simulation_only,
        "reason": reason,
        "refusal": refusal() if callable(refusal) else None,
        "servo_hint": SERVO_HINT if cfg.servo_output != "rp2040" else None,
        "servos": {name: {"neutral": s.neutral, "min": s.min_angle, "max": s.max_angle, "inverted": s.inverted,
                          "positive_toward": s.positive_toward, "channel": s.channel}
                   for name, s in cfg.servos.items()},
        # the wheels
        "drive": drive,
        "drive_refusal": drive_refusal,
    }


def _joint_limits(dash: DashState, joint: str) -> tuple[float, float, str]:
    status = dash.ctx.motion.status() if dash.ctx.motion is not None else {}
    j = (status.get("joints") or {}).get(joint)
    servo = dash.ctx.config.motion.servos.get(joint)
    toward = str((j or {}).get("positive_toward") or (servo.positive_toward if servo else "max"))
    if isinstance(j, dict) and "min" in j and "max" in j:
        return float(j["min"]), float(j["max"]), toward
    if servo is None:
        raise HTTPException(status_code=404, detail="Unknown joint.")
    return float(servo.min_angle), float(servo.max_angle), toward


def _servos_or_409(dash: DashState) -> Any:
    motion = dash.need("motion")
    status = motion.status()
    if status.get("estop"):
        raise HTTPException(status_code=409, detail="Emergency stop is active. Reset it before moving again.")
    refusal = getattr(motion, "refusal", None)
    why = refusal() if callable(refusal) else None
    if why:
        raise HTTPException(status_code=409, detail=f"The arms and head can't move: {why}.")
    return motion


@router.get("")
async def motion_info(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    return _view(dash)


# ------------------------------------------------------------------ the arms and head
@router.post("/gesture")
async def gesture(body: GestureBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    motion = dash.need("motion")
    if body.name not in motion.gestures():
        raise HTTPException(status_code=404, detail="Unknown gesture.")
    _servos_or_409(dash)
    from littlebot.motion import show  # noqa: PLC0415

    # awake first, and with a face to match (a dance bounces on the screen for as long as the body dances)
    dash.spawn(show.perform(dash.ctx, body.name, source="dashboard"), name="motion")
    return {"ok": True, "started": body.name}


@router.post("/joint")
async def joint(body: JointBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    motion = dash.need("motion")
    lo, hi, _toward = _joint_limits(dash, body.joint)
    if not lo <= body.angle <= hi:
        raise HTTPException(status_code=422, detail=f"{body.joint} must stay between {lo:g}° and {hi:g}°.")
    _servos_or_409(dash)
    dash.spawn(motion.move_joint(body.joint, body.angle, speed_dps=body.speed_dps), name="motion")
    return {"ok": True}


@router.post("/neutral")
async def neutral(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    motion = _servos_or_409(dash)
    dash.cancel(HOLD_TASK)
    dash.spawn(motion.neutral(), name="motion")
    return {"ok": True}


async def _hold(dash: DashState, motion: Any, joint: str, target: float, token: object) -> None:
    """One hold-to-move: a steady move toward the joint's limit, cancelled (it stops smoothly where it is) when the
    page lets go or stops re-sending for HOLD_TIMEOUT_S."""
    hold = dash.motion_hold
    move = asyncio.ensure_future(motion.move_joint(joint, target, speed_dps=HOLD_SPEED_DPS))
    try:
        while not move.done():
            if hold.get("token") is not token or time.monotonic() - float(hold.get("at", 0.0)) > HOLD_TIMEOUT_S:
                break
            await asyncio.wait([move], timeout=0.1)
    finally:
        if not move.done():
            move.cancel()  # the controller stops the joint smoothly where it is
        if hold.get("token") is token:
            hold.clear()


@router.post("/hold")
async def hold(body: HoldBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Hold-to-move for the arms and head: the page sends ``{joint, direction: 1 | -1}`` every ~0.3 s while a button
    is held (+1 = raise an arm / turn the head to the robot's left) and ``direction: 0`` when it is let go."""
    if body.direction == 0:
        dash.cancel(HOLD_TASK)
        dash.motion_hold.clear()
        return {"ok": True, "stopped": True}
    motion = dash.need("motion")
    lo, hi, toward = _joint_limits(dash, body.joint)
    _servos_or_409(dash)
    key = (body.joint, body.direction)
    now = time.monotonic()
    if dash.motion_hold.get("key") == key and HOLD_TASK in dash.named_tasks:
        dash.motion_hold["at"] = now  # still held: keep going
        return {"ok": True, "holding": body.joint}
    up = (body.direction > 0) == (toward == "max")
    token = object()
    dash.motion_hold.clear()
    dash.motion_hold.update(key=key, at=now, token=token)
    dash.spawn(_hold(dash, motion, body.joint, hi if up else lo, token), name=HOLD_TASK)
    return {"ok": True, "holding": body.joint, "toward": hi if up else lo}


# ------------------------------------------------------------------ arming and the emergency stop
@router.post("/estop")
async def emergency_stop(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    motion = dash.need("motion")
    motion.emergency_stop("dashboard")  # synchronous and immediate: wheels and servos
    dash.cancel("motion")
    dash.cancel(HOLD_TASK)
    if dash.ctx.settings.get("motion.physical_armed"):
        dash.ctx.settings.set("motion.physical_armed", False, source="dashboard")
    log.warning("EMERGENCY STOP pressed on the dashboard")
    return {"ok": True, **_view(dash)}


@router.post("/estop/reset")
async def reset_emergency_stop(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    ok = dash.need("motion").reset_emergency_stop()
    if not ok:
        raise HTTPException(status_code=409, detail="The emergency stop could not be reset. Check the motion system.")
    return {"ok": True, **_view(dash)}


@router.post("/arm")
async def arm(body: ArmBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    ctx = dash.ctx
    if not body.armed:
        ctx.settings.set("motion.physical_armed", False, source="dashboard")
        return {"ok": True, **_view(dash)}
    if not ctx.config.motion.physical_enabled:
        raise PermissionError(
            "Physical motion is disabled in the configuration (motion.physical_enabled: false). "
            "LittleBot runs in simulation only."
        )
    if body.confirmation.strip().upper() != ARM_PHRASE:
        raise HTTPException(status_code=422, detail=f'Type "{ARM_PHRASE}" to confirm.')
    status = ctx.motion.status() if ctx.motion is not None else {}
    if status.get("estop"):
        raise HTTPException(status_code=409, detail="Emergency stop is active. Reset it before moving again.")
    ctx.settings.set("motion.physical_armed", True, source="dashboard")
    log.warning("physical motion ARMED from the dashboard")
    return {"ok": True, **_view(dash)}


# ------------------------------------------------------------------ the wheels
def _drive(dash: DashState) -> Any:
    drive = getattr(dash.need("motion"), "drive", None)
    if drive is None:
        raise HTTPException(status_code=503, detail="LittleBot has no wheels.")
    return drive


def _drive_or_409(dash: DashState) -> Any:
    drive = _drive(dash)
    why = drive.refusal()
    if why:
        raise HTTPException(status_code=409, detail=f"The wheels can't move: {why}.")
    return drive


@router.post("/drive")
async def drive_hold(body: DriveBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Hold-to-drive: the page sends this every ~0.3 s while a button is held. Open-ended: the wheels stop by
    themselves (motion.drive.watchdog_seconds) when it stops coming, so a dropped phone can't leave them running."""
    drive = _drive_or_409(dash)
    lim = drive.status().get("limits") or {}
    linear = float(body.linear) * float(lim.get("max_linear_mps", 0.0))
    angular = float(body.angular) * float(lim.get("max_angular_dps", 0.0))
    if abs(linear) < 1e-6 and abs(angular) < 1e-6:
        drive.stop()
        return {"ok": True, "stopped": True}
    dash.spawn(drive.drive(linear, angular, None))
    return {"ok": True, "linear_mps": round(linear, 3), "angular_dps": round(angular, 1)}


@router.post("/drive/stop")
async def drive_stop(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    _drive(dash).stop()
    return {"ok": True}


@router.post("/drive/move")
async def drive_move(body: DriveMoveBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    drive = _drive_or_409(dash)
    dash.spawn(drive.forward(float(body.meters)))
    return {"ok": True, "meters": body.meters}


@router.post("/drive/turn")
async def drive_turn(body: DriveTurnBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    drive = _drive_or_409(dash)
    dash.spawn(drive.turn(float(body.degrees)))
    return {"ok": True, "degrees": body.degrees}
