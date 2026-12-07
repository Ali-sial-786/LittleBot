"""The Camera & drive page's Drive card: hold-to-drive, stop, a set distance, a turn, the arms and head, refusals."""

from __future__ import annotations

import asyncio

from littlebot.core.clock import ManualClock
from littlebot.core.config import DriveConfig
from littlebot.motion.drive import MockDrive


async def settle(n: int = 5) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


def wheels(dctx, **kw) -> MockDrive:
    d = MockDrive(DriveConfig(enabled=True, max_linear_mps=0.2, max_angular_dps=80, **kw), clock=ManualClock())
    dctx.motion.drive = d
    return d


async def test_status_and_hold_to_drive(authed, dctx):
    d = wheels(dctx)
    info = (await authed.get("/api/motion")).json()  # the Drive card polls this one endpoint
    assert info["drive"]["enabled"] is True and info["drive_refusal"] is None
    r = await authed.post("/api/motion/drive", json={"linear": 0.5, "angular": 0.0})
    assert r.status_code == 200 and r.json()["linear_mps"] == 0.1
    await settle()
    assert d.status()["moving"] is True
    r = await authed.post("/api/motion/drive", json={"linear": 0, "angular": 0})
    assert r.json()["stopped"] is True
    assert (await authed.post("/api/motion/drive/stop")).status_code == 200


async def test_move_and_turn(authed, dctx):
    d = wheels(dctx)
    assert (await authed.post("/api/motion/drive/move", json={"meters": 0.5})).status_code == 200
    await settle()
    assert d.status()["moving"] is True
    assert (await authed.post("/api/motion/drive/turn", json={"degrees": -90})).status_code == 200
    assert (await authed.post("/api/motion/drive/move", json={"meters": 5})).status_code == 422
    assert (await authed.post("/api/motion/drive", json={"linear": 2})).status_code == 422


async def test_refused_when_disabled(authed, dctx):
    dctx.motion.drive = MockDrive(DriveConfig(enabled=False), clock=ManualClock())
    r = await authed.post("/api/motion/drive", json={"linear": 0.5})
    assert r.status_code == 409 and "disabled" in r.json()["detail"]
    r = await authed.post("/api/motion/drive/move", json={"meters": 0.3})
    assert r.status_code == 409
    assert (await authed.post("/api/motion/drive/stop")).status_code == 200  # stopping is never refused


async def test_info_shows_live_or_simulated_for_wheels_and_servos(authed, dctx):
    wheels(dctx)
    info = (await authed.get("/api/motion")).json()
    assert info["drive"]["physical"] is False and info["simulation_only"] is True
    assert info["servo_output"] == "off" and "motion.servo_output: rp2040" in info["servo_hint"]
    assert info["servos"]["left_arm"]["positive_toward"] == "max"


def slow_moves(dctx, monkeypatch) -> tuple[list, list]:
    """The fake's move_joint, but taking its time like a real servo (until cancelled)."""
    moves: list = []
    cancelled: list = []

    async def slow_move(joint, angle, *, speed_dps=None, **_kw):
        moves.append((joint, angle, speed_dps))
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(joint)
            raise
        return True

    monkeypatch.setattr(dctx.motion, "move_joint", slow_move)
    return moves, cancelled


async def test_hold_to_move_an_arm_then_let_go(authed, dctx, monkeypatch):
    moves, cancelled = slow_moves(dctx, monkeypatch)
    r = await authed.post("/api/motion/hold", json={"joint": "left_arm", "direction": 1})
    assert r.status_code == 200 and r.json()["toward"] == 150.0  # raise: toward the arm's max
    await settle()
    assert moves == [("left_arm", 150.0, 150.0)]
    r = await authed.post("/api/motion/hold", json={"joint": "left_arm", "direction": 1})
    assert r.json()["holding"] == "left_arm" and len(moves) == 1  # still held: a keep-alive only
    r = await authed.post("/api/motion/hold", json={"joint": "right_arm", "direction": 1})
    assert r.json()["toward"] == 30.0  # the right arm raises toward its min (mounted mirrored)
    await settle()
    assert cancelled == ["left_arm"] and moves[-1] == ("right_arm", 30.0, 150.0)  # one hold at a time
    assert (await authed.post("/api/motion/hold", json={"joint": "right_arm", "direction": 0})).json()["stopped"]
    await settle()
    assert cancelled == ["left_arm", "right_arm"]  # let go: it stops where it is
    assert (await authed.post("/api/motion/hold", json={"joint": "tail", "direction": 1})).status_code == 404
    assert (await authed.post("/api/motion/hold", json={"joint": "head", "direction": 2})).status_code == 422


async def test_hold_stops_by_itself_when_the_page_goes_quiet(authed, dctx, monkeypatch):
    from littlebot.dashboard.routes import motion_routes

    moves, cancelled = slow_moves(dctx, monkeypatch)
    monkeypatch.setattr(motion_routes, "HOLD_TIMEOUT_S", 0.05)
    assert (await authed.post("/api/motion/hold", json={"joint": "head", "direction": -1})).status_code == 200
    for _ in range(100):  # no keep-alive: the move is cancelled (it stops where it is)
        if cancelled:
            break
        await asyncio.sleep(0.02)
    assert moves == [("head", 50.0, 150.0)] and cancelled == ["head"]  # -1 = toward the robot's right (min)


async def test_servo_commands_refused_during_estop(authed, dctx):
    await authed.post("/api/motion/estop")
    r = await authed.post("/api/motion/hold", json={"joint": "head", "direction": 1})
    assert r.status_code == 409 and "Emergency stop" in r.json()["detail"]
    assert (await authed.post("/api/motion/neutral")).status_code == 409
    assert (await authed.post("/api/motion/hold", json={"joint": "head", "direction": 0})).status_code == 200