"""DoorCameraService (littlebot/doorcam): the Aosu app's live view opened on a pretend Android phone (fake adb) and
mirrored (a real MirrorService with a fake scrcpy): waking, unlocking, opening, tapping, putting the phone back, the
gates, and opening by itself on a door alert. No network, no real phone, no keys."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from littlebot.core.arbiter import Priority, Resource
from littlebot.core.events import Topics
from littlebot.doorcam import phone as P
from littlebot.doorcam.service import LABEL, SHOWING, STARTED, STOPPED, DoorCameraService
from littlebot.mirror.service import MirrorService
from littlebot.testing import make_test_context

AOSU = "com.glazero.android"
LAUNCHER = "com.sec.android.app.launcher"
PHONE = {"guid": "adb-R5CT-abc123", "address": "192.168.1.23", "name": "Door phone", "paired_at": 1}
OTHER = {"guid": "adb-S24U-zzz999", "address": "192.168.1.40", "name": "Ali's S24", "paired_at": 2}
MDNS = ("List of discovered mdns services\n"
        "adb-S24U-zzz999\t_adb-tls-connect._tcp\t192.168.1.40:40001\n"
        "adb-R5CT-abc123\t_adb-tls-connect._tcp\t192.168.1.23:41235\n")
HOME_XML = f"""<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
<node text="" package="{AOSU}" clickable="false" bounds="[0,0][1080,2340]">
  <node text="" package="{AOSU}" clickable="true" bounds="[30,300][1050,900]">
    <node text="Front Door" package="{AOSU}" clickable="false" bounds="[60,320][500,380]" />
  </node>
  <node text="" package="{AOSU}" clickable="true" bounds="[30,950][1050,1550]">
    <node text="Backyard" package="{AOSU}" clickable="false" bounds="[60,970][500,1030]" />
  </node>
</node>
</hierarchy>"""


class FakePhone:
    """An Android phone as adb sees it: asleep or awake, locked (with or without a PIN), the app in front."""

    def __init__(self) -> None:
        self.awake = False
        self.locked = True  # the lock screen is up
        self.pin = False  # a PIN / fingerprint: dismiss-keyguard doesn't open it
        self.front = LAUNCHER
        self.installed = True
        self.ui = HOME_XML
        self.did: list[str] = []  # what LittleBot did to it, in words

    def state(self) -> str:
        focus = "NotificationShade" if self.locked else f"{self.front}/{self.front}.Main"
        return (f"  mWakefulness={'Awake' if self.awake else 'Asleep'}\n  mScreenOn={str(self.awake).lower()}\n"
                f"  mScreenLocked={str(self.locked).lower()}\n  mCurrentFocus=Window{{a1 u0 {focus}}}\n"
                f"  topResumedActivity=ActivityRecord{{b2 u0 {self.front}/.Main t9}}\n"
                f"home={LAUNCHER}/com.android.launcher3.Launcher\n")

    def shell(self, args: list[str]) -> tuple[int, str]:
        if args == [P.STATE_SHELL]:
            return 0, self.state()
        if args == [P.UI_SHELL]:
            self.did.append("ui dump")
            return 0, self.ui
        if args == ["wm", "size"]:
            return 0, "Physical size: 1440x3120\nOverride size: 1080x2340\n"
        if args == ["wm", "dismiss-keyguard"]:
            self.did.append("unlock")
            self.locked = self.locked and self.pin
            return 0, ""
        if args[:2] == ["input", "keyevent"]:
            key = args[2].removeprefix("KEYCODE_").lower()
            self.did.append(key)
            if key == "wakeup":
                self.awake = True
            elif key == "sleep":
                self.awake, self.locked = False, True
            elif key == "home":
                self.front = LAUNCHER
            return 0, ""
        if args[:1] == ["monkey"]:
            package = args[2]
            if package == AOSU and not self.installed:
                return 252, "** No activities found to run, monkey aborted.\n"
            self.did.append(f"open {package}")
            self.front = package
            return 0, "Events injected: 1\n## Network stats: elapsed time=20ms\n"
        if args[:2] == ["input", "tap"]:
            self.did.append(f"tap {args[2]},{args[3]}")
            return 0, ""
        return 1, f"/system/bin/sh: {args[0]}: inaccessible or not found\n"


class FakeAdb:
    """adb with two phones on the Wi-Fi (the door phone and someone's own), only reachable once connected."""

    def __init__(self) -> None:
        self.phones = {"192.168.1.23:41235": FakePhone(), "192.168.1.40:40001": FakePhone()}
        self.connected: list[str] = []
        self.calls: list[list[str]] = []
        self.mdns = MDNS

    @property
    def door(self) -> FakePhone:
        return self.phones["192.168.1.23:41235"]

    async def __call__(self, argv: Any, timeout: float, stdin: bytes | None = None) -> tuple[int, str]:
        cmd = list(argv)[1:]
        self.calls.append(cmd)
        if cmd[:1] == ["devices"]:
            return 0, "List of devices attached\n" + "".join(f"{s}\tdevice\n" for s in self.connected)
        if cmd[:2] == ["mdns", "services"]:
            return 0, self.mdns
        if cmd[:1] == ["connect"]:
            if cmd[1] not in self.connected:
                self.connected.append(cmd[1])
            return 0, f"connected to {cmd[1]}\n"
        if cmd[:1] == ["-s"]:
            if cmd[1] not in self.connected:
                return 1, f"adb: device '{cmd[1]}' not found\n"
            if cmd[2:3] == ["shell"]:
                return self.phones[cmd[1]].shell(cmd[3:])
        return 0, ""

    def phone_calls(self) -> list[list[str]]:
        return [c for c in self.calls if c[:1] == ["-s"]]


class FakeProc:
    def __init__(self, argv: list[str]) -> None:
        self.argv = argv
        self.pid = 4242
        self.returncode: int | None = None
        self._done = asyncio.Event()

    def exit(self, code: int = 0) -> None:
        if self.returncode is None:
            self.returncode = code
            self._done.set()

    def terminate(self) -> None:
        self.exit(-15)

    def kill(self) -> None:
        self.exit(-9)

    async def wait(self) -> int:
        await self._done.wait()
        return int(self.returncode or 0)

    async def lines(self) -> Any:
        await self._done.wait()
        return
        yield  # (an async generator with no lines)


class Env:
    def __init__(self, *, paired: tuple[dict[str, Any], ...] = (PHONE,), on: bool = True, app_start: float = 0.01,
                 **cfg: Any) -> None:
        self.ctx = make_test_context(door_camera=cfg) if cfg else make_test_context()
        self.adb = FakeAdb()
        self.procs: list[FakeProc] = []
        self.ctx.mirror = MirrorService(self.ctx, launcher=self.launch, runner=self.adb, which=lambda n: f"/usr/bin/{n}",
                                        screen=True, keep_awake_every=0.05, browser=self.browse)
        self.svc = DoorCameraService(self.ctx, screen=True, auto_seconds=0.6, max_seconds=5.0,
                                     app_start_seconds=app_start, settle_seconds=0.0, retry_seconds=0.01,
                                     tap_gap_seconds=0.0)
        self.ctx.doorcam = self.svc
        self.events: list[tuple[str, dict[str, Any]]] = []
        for topic in (STARTED, SHOWING, STOPPED):
            self.ctx.bus.subscribe(topic, lambda e, t=topic: self.events.append((t, dict(e.data or {}))))
        if paired:
            self.ctx.settings.set("mirror.android_phones", [dict(p) for p in paired])
        if on:
            self.ctx.settings.set("door_camera.enabled", True)

    async def launch(self, argv: Any, env: Any = None) -> FakeProc:
        p = FakeProc(list(argv))
        self.procs.append(p)
        return p

    async def browse(self) -> list[tuple[str, str]]:
        return []

    @property
    def door(self) -> FakePhone:
        return self.adb.door

    async def start(self) -> None:
        await self.ctx.mirror.start()
        await self.svc.start()

    async def done(self) -> None:
        await self.svc.stop()
        await self.ctx.mirror.stop()
        self.ctx.db.close()

    async def until(self, cond: Any, timeout: float = 3.0) -> None:
        end = asyncio.get_running_loop().time() + timeout
        while not cond():
            if asyncio.get_running_loop().time() > end:
                raise AssertionError("timed out")
            await asyncio.sleep(0.01)

    async def settle(self) -> None:
        for _ in range(5):
            await asyncio.sleep(0)
        await self.svc._wait_finishing(3.0)
        await self.ctx.mirror._wait_teardowns()

    def topics(self, topic: str) -> list[dict[str, Any]]:
        return [d for t, d in self.events if t == topic]

    def ring(self, kind: str = "doorbell", camera: str = "Front Door", said: bool = True) -> None:
        self.ctx.bus.publish("doorbell.event", {"kind": kind, "camera": camera, "said": said})


@pytest.fixture
async def env() -> Any:
    e = Env()
    await e.start()
    yield e
    await e.done()


# ---------------------------------------------------------------- asked for
async def test_it_wakes_unlocks_opens_mirrors_taps_and_puts_the_phone_back(env: Env) -> None:
    res = await env.svc.show("front door", source="voice")
    assert res["ok"] and res["state"] == "showing" and res["opened"] == "camera" and res["camera"] == "front door"
    assert env.door.did == ["wakeup", "unlock", f"open {AOSU}", "ui dump", "tap 540,600"]
    scrcpy = env.procs[-1].argv
    assert scrcpy[0] == "/usr/bin/scrcpy" and "--serial=192.168.1.23:41235" in scrcpy and "--no-control" in scrcpy
    mirror = env.ctx.mirror.status()
    assert mirror["active"] and mirror["label"] == LABEL and mirror["source"] == "voice"
    assert env.ctx.arbiter.holder(Resource.SCREEN).owner == "mirror"
    assert env.topics(STARTED) == [{"camera": "front door", "source": "voice"}]
    assert env.topics(SHOWING) == [{"camera": "front door", "opened": "camera"}]
    st = env.svc.status()
    assert st["active"] and st["state"] == "showing" and st["camera_now"] == "front door" and st["seconds_left"] > 4
    assert await env.svc.close("parent") is True
    await env.settle()
    assert env.door.did[-2:] == ["home", "sleep"] and not env.door.awake  # as it was
    assert not env.ctx.mirror.active and env.procs[-1].returncode is not None
    assert env.ctx.arbiter.holder(Resource.SCREEN) is None
    assert env.topics(STOPPED) == [{"camera": "front door", "reason": "parent", "code": None}]
    assert env.svc.status()["last"]["reason"] == "parent" and await env.svc.close("parent") is False


async def test_asked_for_while_littlebot_sleeps_it_wakes_up_for_it(env: Env) -> None:
    """(On an alert it stays closed then: test_an_alert_waits_for_what_matters.)"""
    from littlebot.core.state import RobotState  # noqa: PLC0415

    env.ctx.state.transition(RobotState.SLEEPING, "bedtime", force=True)
    assert env.svc.check() is None and env.svc.auto_why_not("doorbell") == "asleep"
    assert (await env.svc.show("front door", source="dashboard"))["state"] == "showing"
    assert env.ctx.state.state == RobotState.IDLE
    await env.svc.close("parent")
    env.ctx.state.transition(RobotState.ERROR, "test")
    assert env.svc.offered() and (await env.svc.show("front door"))["error"] == "not_ready"


async def test_the_parents_default_camera_and_asking_again(env: Env) -> None:
    env.ctx.settings.set("door_camera.camera", "Backyard")
    res = await env.svc.show(None, source="dashboard")
    assert res["ok"] and res["opened"] == "camera" and env.door.did[-1] == "tap 540,1250"
    again = await env.svc.show(None, source="voice")
    assert again["ok"] and again["already"] and len(env.procs) == 1


async def test_with_no_camera_name_the_app_stays_as_it_opens(env: Env) -> None:
    res = await env.svc.show()
    assert res["ok"] and res["opened"] == "app" and "ui dump" not in env.door.did


async def test_no_name_found_uses_the_configs_taps() -> None:
    e = Env(taps=[[0.5, 0.3], [0.9, 0.05]])
    await e.start()
    res = await e.svc.show("garage")
    assert res["ok"] and res["opened"] == "taps"
    assert e.door.did[-2:] == ["tap 540,702", "tap 972,117"] and e.door.did.count("ui dump") == 2  # looked twice
    await e.done()


async def test_a_phone_with_a_pin_is_put_back_to_sleep(env: Env) -> None:
    env.door.pin = True
    res = await env.svc.show("front door")
    assert not res["ok"] and res["error"] == "locked" and "can't unlock" in res["detail"]
    await env.settle()
    assert env.door.did == ["wakeup", "unlock", "sleep"] and not env.procs and not env.svc.active
    assert env.topics(STOPPED) == [] and env.svc.status()["last_error"] == "locked"


async def test_aosu_already_in_front_is_shown_as_it_is(env: Env) -> None:
    # The doorbell's "call" screen over the lock screen: nothing opened, tapped or put back.
    env.door.awake, env.door.pin, env.door.front = True, True, AOSU
    res = await env.svc.show("front door")
    assert res["ok"] and res["opened"] == "as_it_was" and env.door.did == []
    await env.svc.close("parent")
    await env.settle()
    assert env.door.did == [] and env.door.awake


async def test_a_phone_without_the_app(env: Env) -> None:
    env.door.installed = False
    res = await env.svc.show()
    assert not res["ok"] and res["error"] == "no_app" and not env.procs
    await env.settle()
    assert env.door.did == ["wakeup", "unlock", "sleep"]


async def test_someone_using_the_phone_gets_their_app_back(env: Env) -> None:
    env.door.awake, env.door.locked, env.door.front = True, False, "com.whatsapp"
    res = await env.svc.show("front door", source="voice")  # asked for: it opens anyway
    assert res["ok"] and env.door.did[:1] == [f"open {AOSU}"]
    await env.svc.close("parent")
    await env.settle()
    assert env.door.did[-1] == "open com.whatsapp" and env.door.awake


async def test_only_the_phone_with_the_app() -> None:
    e = Env(paired=(PHONE, OTHER))
    await e.start()
    e.ctx.settings.set("door_camera.phone", PHONE["guid"])
    res = await e.svc.show()
    assert res["ok"] and e.adb.connected == ["192.168.1.23:41235"]  # never someone's own phone
    assert "--serial=192.168.1.23:41235" in e.procs[-1].argv and e.adb.phones["192.168.1.40:40001"].did == []
    await e.done()


async def test_the_mirroring_stopping_closes_it_and_puts_the_phone_back(env: Env) -> None:
    await env.svc.show("front door")
    assert env.ctx.arbiter.acquire("games", [Resource.SCREEN], Priority.ACTIVITY) is not None
    await env.until(lambda: not env.svc.active)
    await env.settle()
    assert env.topics(STOPPED)[-1]["reason"] == "games took the screen"
    assert env.door.did[-2:] == ["home", "sleep"]


@pytest.mark.parametrize(("topic", "data", "reason"), [
    (Topics.STOP_ALL, {"source": "parent"}, "stop all"),
    (Topics.SETTINGS_CHANGED, {"key": "door_camera.enabled", "value": False}, "switched off"),
])
async def test_closing_events(env: Env, topic: str, data: dict[str, Any], reason: str) -> None:
    await env.svc.show()
    env.ctx.bus.publish(topic, data)
    assert not env.svc.active
    await env.settle()
    assert env.topics(STOPPED)[0]["reason"] == reason and not env.ctx.mirror.active


async def test_stop_while_opening() -> None:
    e = Env(app_start=0.4)
    await e.start()
    task = asyncio.create_task(e.svc.show("front door"))
    await e.until(lambda: bool(e.procs))  # the app is open and mirrored, the camera not tapped yet
    e.ctx.bus.publish(Topics.STOP_ALL, {"source": "parent"})
    res = await task
    await e.settle()
    assert not res["ok"] and not e.svc.active and not e.ctx.mirror.active
    assert "ui dump" not in e.door.did and e.door.did[-2:] == ["home", "sleep"]
    await e.done()


# ---------------------------------------------------------------- the gates
async def test_off_until_the_parent_switches_it_on() -> None:
    e = Env(on=False)
    await e.start()
    assert e.svc.check() == "disabled" and not e.svc.offered()
    assert (await e.svc.show())["error"] == "disabled" and e.adb.phone_calls() == []
    e.ring()
    await e.settle()
    assert e.adb.phone_calls() == [] and e.svc.status()["last_auto"] is None  # quietly: it's off
    await e.done()


async def test_what_it_needs() -> None:
    e = Env(paired=())
    await e.start()
    assert e.svc.check() == "not_paired" and (await e.svc.show())["error"] == "not_paired"
    e.ctx.settings.set("mirror.enabled", False)
    assert e.svc.check() == "mirror_off"
    await e.done()
    e = Env(enabled=False)
    assert e.svc.check() == "unavailable" and e.svc.status()["available"] is False
    e.ctx.db.close()
    ctx = make_test_context()
    ctx.config.display.headless = True
    assert DoorCameraService(ctx).unavailable_reason() == "no screen (headless run)"
    ctx.db.close()


async def test_no_phone_on_the_wifi(env: Env) -> None:
    env.ctx.settings.set("door_camera.phone", PHONE["guid"])
    env.adb.mdns = "List of discovered mdns services\nadb-S24U-zzz999\t_adb-tls-connect._tcp\t192.168.1.40:40001\n"
    res = await env.svc.show()  # only someone's own phone answers: not used
    assert not res["ok"] and res["error"] == "no_phone" and "Wireless debugging" in res["detail"]
    assert env.adb.connected == [] and not env.procs


async def test_the_parents_settings(env: Env) -> None:
    assert env.svc.change({"auto_events": ["doorbell", "MOTION"], "auto": False}).startswith("ok:")
    assert env.svc.auto_kinds() == ["doorbell", "motion"] and env.svc.setting("auto") is False
    assert env.svc.change({"auto_events": ["dragons"]}).startswith("error:")
    assert env.svc.change({"phone": "adb-NOT-paired"}).startswith("error:")
    assert env.svc.change({"phone": PHONE["guid"], "camera": "Front Door; rm -rf /"}).startswith("ok:")
    st = env.svc.status()
    assert st["phone"] == PHONE["guid"] and st["camera"] == "Front Door rm -rf"
    assert st["phones"] == [{"guid": PHONE["guid"], "address": PHONE["address"], "name": "Door phone"}]


# ---------------------------------------------------------------- by itself
async def test_a_doorbell_alert_opens_it_and_it_closes_by_itself(env: Env) -> None:
    env.ring("doorbell", "Front Door")
    await env.until(lambda: env.svc.status()["state"] == "showing")
    assert env.door.did[-1] == "tap 540,600" and env.svc.status()["source"] == "auto"
    v = env.svc._view
    before = v.deadline
    env.ring("person", "Backyard")  # another alert while it shows: longer, never another camera
    assert v.deadline > before and env.svc._view is v
    await env.until(lambda: not env.svc.active)
    await env.settle()
    assert env.topics(STOPPED)[-1]["reason"] == "the time is up" and env.door.did[-2:] == ["home", "sleep"]
    assert env.svc.status()["last_auto"]["why"] is None and len(env.procs) == 1


@pytest.mark.parametrize(("setup", "event", "why"), [
    ("", {"kind": "doorbell", "said": False}, "not_said"),
    ("", {"kind": "motion", "said": True}, "kind_off"),
    ("auto_off", {"kind": "doorbell", "said": True}, "auto_off"),
    ("talking", {"kind": "doorbell", "said": True}, "talking"),
    ("game", {"kind": "doorbell", "said": True}, "screen_busy"),
    ("asleep", {"kind": "doorbell", "said": True}, "asleep"),
])
async def test_an_alert_waits_for_what_matters(env: Env, setup: str, event: dict[str, Any], why: str) -> None:
    if setup == "auto_off":
        env.ctx.settings.set("door_camera.auto", False)
    elif setup == "talking":  # a voice chat holds the speaker (above a video's priority)
        assert env.ctx.arbiter.acquire("assistant", [Resource.AUDIO_OUT], Priority.MEDIA + 10) is not None
    elif setup == "game":
        assert env.ctx.arbiter.acquire("games", [Resource.SCREEN], Priority.ACTIVITY) is not None
    elif setup == "asleep":
        from littlebot.core.state import RobotState  # noqa: PLC0415

        env.ctx.state.transition(RobotState.SLEEPING, "bedtime", force=True)
    env.ctx.bus.publish("doorbell.event", {"camera": "Front Door", **event})
    await env.settle()
    assert env.svc.status()["last_auto"]["why"] == why
    assert env.adb.phone_calls() == [] and not env.procs and not env.svc.active


async def test_an_alert_leaves_a_phone_someone_is_using(env: Env) -> None:
    env.door.awake, env.door.locked, env.door.front = True, False, "com.whatsapp"
    env.ring()
    await env.until(lambda: (env.svc.status()["last_auto"] or {}).get("why") == "phone_in_use")
    assert env.door.did == [] and not env.procs and env.door.front == "com.whatsapp"


async def test_an_alert_with_the_phone_on_its_home_screen(env: Env) -> None:
    env.door.awake, env.door.locked, env.door.front = True, False, LAUNCHER  # a plugged-in phone left on
    env.ring()
    await env.until(lambda: env.svc.status()["state"] == "showing")
    await env.svc.close("parent")
    await env.settle()
    assert env.door.did[-1] == "home" and env.door.awake  # not woken by LittleBot: not put to sleep


async def test_someones_own_mirroring_is_never_taken_by_an_alert(env: Env) -> None:
    env.ctx.settings.set("mirror.android_phones", [dict(PHONE), dict(OTHER)])
    assert (await env.ctx.mirror.start("android", source="dashboard"))["ok"]
    env.ring()
    await env.settle()
    assert env.svc.status()["last_auto"]["why"] == "screen_busy" and env.ctx.mirror.status()["label"] == ""
