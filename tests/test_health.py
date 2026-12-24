"""What is wrong with LittleBot itself, and what to do about it (littlebot/core/health.py)."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest

from littlebot.app.spoken_lines import _robot_lines
from littlebot.chatgpt.tools import RobotToolbox
from littlebot.core.config import Mode
from littlebot.core.health import (BAD, CHANGED, LOW_DISK_BYTES, NO_DISK_BYTES, SAY, SETTLE_S, WARN, Facts, Health,
                                   _clock_set, connected, problems)

FINE: dict[str, Any] = {
    "mode": "pi",
    "privacy": {"camera_enabled": True, "microphone_enabled": True, "cloud_enabled": True, "offline_mode": False},
    "system": {"temperature_c": 55.0, "throttled_flags": [], "system_memory_percent": 48.0},
    "audio": {"microphone": {"backend": "sounddevice", "status": "ok"}, "speaker": {"backend": "sounddevice", "status": "ok"}},
    "vision": {"camera": "ok"},
    "face": {"display": True},
    "live": {"available": True, "blocked": None, "last_call": {"connected": True, "error": None}, "ears_failed": None},
    "wake": {"enabled": True, "unavailable": None},
    "backup": {"failed": None, "healed": None},
    "services": {"face": {"status": "running"}, "power": {"status": "disabled"}},
}


def facts(change: dict[str, Any] | None = None, **kw: Any) -> Facts:
    """The robot when all is well, except for ``change`` ({part: {what: value}})."""
    status = {k: dict(v) if isinstance(v, dict) else v for k, v in FINE.items()}
    for part, values in (change or {}).items():
        status[part] = {**status[part], **values}
    return Facts(status, **{"network": True, "disk_free": 20_000_000_000, "clock_set": True, "now": 1e6, **kw})


def found(change: dict[str, Any] | None = None, **kw: Any) -> dict[str, str]:
    return {p.key: p.level for p in problems(facts(change, **kw))}


def test_a_robot_that_is_well_has_no_problems():
    assert found() == {}


@pytest.mark.parametrize(("change", "kw", "expected"), [
    ({"audio": {"microphone": {"backend": "sounddevice", "status": "disconnected"}}}, {}, {"microphone": BAD}),
    ({"audio": {"microphone": {"backend": "mock", "status": "simulated"}}}, {}, {"microphone": BAD}),  # never found
    ({"audio": {"speaker": {"backend": "null", "status": "unavailable"}}}, {}, {"speaker": BAD}),
    ({"vision": {"camera": "disconnected"}}, {}, {"camera": WARN}),
    ({"face": {"display": False}}, {}, {"screen": WARN}),
    ({"live": {"blocked": "not_signed_in"}}, {}, {"sign_in": BAD}),
    ({"live": {"blocked": "unavailable", "available": False}}, {}, {"live_voice": BAD}),
    ({}, {"network": False}, {"internet": BAD}),
    ({"system": {"throttled_flags": ["under-voltage now", "under-voltage has occurred"]}}, {}, {"power_supply": BAD}),
    ({"system": {"throttled_flags": ["under-voltage has occurred"]}}, {}, {"power_supply": WARN}),
    ({"system": {"temperature_c": 86.0}}, {}, {"heat": WARN}),
    ({"system": {"system_memory_percent": 97.0}}, {}, {"memory": WARN}),
    ({"services": {"media": {"status": "failed"}}}, {}, {"parts": BAD}),
    ({}, {"disk_free": LOW_DISK_BYTES - 1}, {"disk": WARN}),
    ({}, {"disk_free": NO_DISK_BYTES - 1}, {"disk": BAD}),
    ({"wake": {"unavailable": "model_missing", "unavailable_detail": "Download it."}}, {}, {"wake_word": WARN}),
    ({"live": {"ears_failed": "no such device"}}, {}, {"ears": WARN}),
    ({"backup": {"failed": "disk full"}}, {}, {"backup": WARN}),
    ({"backup": {"healed": "the copy of 24 Dec"}}, {}, {"healed": WARN}),
    ({}, {"clock_set": False}, {"clock": WARN}),
])
def test_what_is_wrong_is_found(change, kw, expected):
    assert found(change, **kw) == expected


def test_every_problem_says_what_to_do():
    everything = facts({"audio": {"microphone": {"status": "disconnected"}, "speaker": {"status": "disconnected"}},
                        "vision": {"camera": "unavailable"}, "live": {"blocked": "not_signed_in", "ears_failed": "x"},
                        "services": {"media": {"status": "failed"}}, "face": {"display": False},
                        "system": {"throttled_flags": ["under-voltage now"], "temperature_c": 90.0}},
                       disk_free=1000, network=False)
    some = problems(everything)
    assert len(some) >= 9 and all(p.title and p.fix.endswith((".", "200", "50M")) for p in some)
    assert [p.level for p in some] == sorted((p.level for p in some), key=lambda level: level != BAD)  # the worst first


@pytest.mark.parametrize(("change", "kw"), [
    ({"audio": {"microphone": {"status": "disconnected"}}, "privacy": {"microphone_enabled": False}}, {}),
    ({"vision": {"camera": "disconnected"}, "privacy": {"camera_enabled": False}}, {}),
    ({"live": {"blocked": "not_signed_in"}, "privacy": {"cloud_enabled": False}}, {"network": False}),
    ({"live": {"blocked": "not_signed_in"}, "privacy": {"offline_mode": True}}, {"network": False}),
    ({"wake": {"enabled": False, "unavailable": "model_missing"}}, {}),
    ({"audio": {"microphone": {"backend": "mock"}}, "vision": {"camera": "unavailable"}},
     {"own": {"microphone": True, "camera": True}}),
])
def test_what_a_parent_switched_off_is_no_problem(change, kw):
    assert found(change, **kw) == {}


def test_the_first_minute_and_the_simulation_are_not_judged():
    lost = {"audio": {"microphone": {"status": "disconnected"}, "speaker": {"status": "disconnected"}},
            "vision": {"camera": "disconnected"}, "face": {"display": False}}
    assert found(lost, settled=False) == {} and found(lost, real=False) == {}
    assert set(found(lost)) == {"microphone", "speaker", "camera", "screen"}


def test_a_conversation_that_could_not_start_is_told_until_one_does():
    failed = {"connected": False, "error": "The ChatGPT sign-in expired. Sign in again.", "ended_at": 1e6 - 60}
    assert found({"live": {"last_call": failed}}) == {"last_call": WARN}
    assert found({"live": {"last_call": failed}}, network=False) == {"internet": BAD}  # that explains it
    assert found({"live": {"last_call": {**failed, "ended_at": 1e6 - 86400}}}) == {}
    assert found({"live": {"last_call": {**failed, "connected": True}}}) == {}


def test_the_way_out_of_here(tmp_path):
    routes = tmp_path / "route"
    head = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
    local = "wlan0\t0032A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\n"
    routes.write_text(head + local)
    assert connected(routes) is False
    routes.write_text(head + "wlan0\t00000000\t0132A8C0\t0003\t0\t0\t600\t00000000\n" + local)
    assert connected(routes) is True
    assert connected(tmp_path / "nothing") is None  # not Linux: can't tell


def test_the_clock(tmp_path):
    flag = tmp_path / "timesync" / "synchronized"
    assert _clock_set(flag) is None  # something else keeps the time
    flag.parent.mkdir()
    assert _clock_set(flag) is False
    flag.touch()
    assert _clock_set(flag) is True


# ---------------------------------------------------------------- the service
class Robot:
    def __init__(self) -> None:
        self.now = {k: dict(v) if isinstance(v, dict) else v for k, v in FINE.items()}

    def status(self) -> dict[str, Any]:
        return self.now


@pytest.fixture
def health(ctx) -> Health:
    ctx.config.mode = Mode.PI
    ctx.config.audio.microphone.backend = ctx.config.audio.speaker.backend = ctx.config.camera.backend = "auto"
    ctx.extras["robot"] = Robot()
    clock = {"now": 1e6}
    h = Health(ctx, network=lambda: True, clock_set=lambda: True, now=lambda: clock["now"])
    clock["now"] += SETTLE_S + 1
    ctx.health = h
    return h


def test_what_begins_and_what_is_over_is_logged_and_told(health, ctx, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.health")
    told: list[Any] = []
    ctx.bus.subscribe(CHANGED, lambda e: told.append(e.get("problems")))
    health.look()
    assert health.status()["ok"] or [p.key for p in health.problems] == ["disk"]  # (a full disk here is not LittleBot's)
    caplog.clear()
    robot = ctx.extras["robot"]
    robot.now["audio"] = {**FINE["audio"], "microphone": {"backend": "sounddevice", "status": "disconnected", "detail": "gone"}}
    for _ in range(3):
        health.look()
    assert caplog.text.count("LittleBot needs help: LittleBot can't hear (gone).") == 1
    assert "microphone" in told[-1]
    st = health.status()
    assert not st["ok"] and st["problems"][0]["key"] == "microphone" and st["problems"][0]["page"] == "devices"
    json.dumps(st)
    robot.now["audio"] = FINE["audio"]
    health.look()
    assert "LittleBot is fine again: no longer \"LittleBot can't hear\"" in caplog.text
    assert "microphone" not in told[-1]


def test_a_robot_that_can_not_be_asked_is_no_crash(health, ctx, caplog):
    ctx.extras["robot"].status = lambda: 1 / 0
    assert health.look() == [] and "looking failed" in caplog.text


def test_its_excuse_is_why_it_can_not_talk(health, ctx):
    assert health.excuse() == ""
    ctx.extras["robot"].now["vision"] = {"camera": "disconnected"}
    assert health.excuse() == ""  # true, but not why
    ctx.extras["robot"].now["live"] = {**FINE["live"], "blocked": "not_signed_in"}
    assert health.excuse() == SAY["sign_in"]
    health._network = lambda: False
    assert health.excuse() == SAY["internet"]
    assert set(SAY.values()) <= set(_robot_lines())  # can be recorded in its ChatGPT voice


async def test_it_looks_by_itself(ctx):
    looked = asyncio.Event()
    h = Health(ctx, every_s=0.01)
    h.look = looked.set  # type: ignore[assignment,method-assign]
    loop = asyncio.get_running_loop()
    h.look = lambda: loop.call_soon_threadsafe(looked.set)  # type: ignore[assignment,method-assign]
    await h.start()
    await asyncio.wait_for(looked.wait(), 5.0)
    await h.stop()
    await h.stop()


async def test_are_you_okay(health, ctx):
    ctx.extras["robot"].now["vision"] = {"camera": "disconnected"}
    status = json.loads(await RobotToolbox(ctx).run("get_robot_status", "{}"))
    assert {"what": "LittleBot can't see", "what_to_do": next(p.fix for p in health.problems if p.key == "camera")} \
        in status["problems"]
    spec = next(s for s in RobotToolbox(ctx, mode="live").specs() if s.get("name") == "get_robot_status")
    assert "are you okay?" in spec["description"]
