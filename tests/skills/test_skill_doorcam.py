"""The door camera skill (littlebot/skills/doorcam.py): show_door_camera / close_door_camera, the words for the voice,
the view opening after the answer (takeover, never ending the voice chat), and what went wrong being said."""

from __future__ import annotations

from typing import Any

from littlebot.doorcam.service import DoorCameraService
from littlebot.skills import takeover
from littlebot.skills.base import ANNOUNCE
from littlebot.skills.doorcam import DoorCamera
from littlebot.skills.hub import SkillHub
from littlebot.testing import make_test_context


class FakeDoorcam:
    def __init__(self) -> None:
        self.why: str | None = None
        self.on = True
        self.shown: list[tuple[Any, str]] = []
        self.closed: list[str] = []
        self.kept: list[str] = []
        self.showing: str | None = None
        self.result: dict[str, Any] = {"ok": True, "opened": "camera"}

    def offered(self) -> bool:
        return self.on

    def check(self) -> str | None:
        return self.why

    def status(self) -> dict[str, Any]:
        return {"active": self.showing is not None, "camera_now": self.showing, "state": "showing",
                "camera": "Front Door"}

    def keep_open(self, source: str = "voice") -> bool:
        self.kept.append(source)
        return self.showing is not None

    async def show(self, camera: Any = None, *, source: str = "voice") -> dict[str, Any]:
        self.shown.append((camera, source))
        return self.result

    async def close(self, reason: str) -> bool:
        self.closed.append(reason)
        was, self.showing = self.showing is not None, None
        return was


def _skill() -> tuple[DoorCamera, FakeDoorcam, Any]:
    ctx = make_test_context()
    ctx.doorcam = FakeDoorcam()
    return DoorCamera(ctx), ctx.doorcam, ctx


async def test_show_answers_then_opens_after_the_answer() -> None:
    skill, svc, ctx = _skill()
    out = await skill.run("show_door_camera", {"camera": "front door"})
    assert out.startswith("ok:") and "coming up on your screen" in out and "close the door camera" in out
    assert svc.shown == []  # not mid-answer
    items = takeover.claim(ctx)
    assert [i.label for i in items] == ["doorcam front door"] and items[0].takeover is False  # the chat carries on
    assert await items[0].run() is True and svc.shown == [("front door", "voice")]
    ctx.db.close()


async def test_what_went_wrong_is_said_afterwards() -> None:
    skill, svc, ctx = _skill()
    said: list[str] = []
    ctx.bus.subscribe(ANNOUNCE, lambda e: said.append(e.data["text"]))
    for code, words in (("locked", "is locked"), ("no_phone", "Wireless debugging"), ("no_app", "isn't on that phone"),
                        ("busy", "screen is busy"), ("failed", "didn't open")):
        svc.result = {"ok": False, "error": code}
        await skill.run("show_door_camera", {})
        (item,) = takeover.claim(ctx)
        assert await item.run() is False and words in said[-1], code
    svc.result = {"ok": True, "opened": "app"}
    await skill.run("show_door_camera", {"camera": "garage"})
    (item,) = takeover.claim(ctx)
    assert await item.run() is True and "couldn't find the garage camera" in said[-1]
    n = len(said)
    svc.result = {"ok": True, "opened": "app"}
    await skill.run("show_door_camera", {})  # no name asked: the app is what was wanted
    (item,) = takeover.claim(ctx)
    assert await item.run() is True and len(said) == n
    ctx.db.close()


async def test_refused_before_anything_happens() -> None:
    skill, svc, ctx = _skill()
    for code, words in (("disabled", "switched off on the dashboard"), ("not_paired", "paired once"),
                        ("mirror_off", "phone mirroring is switched off"), ("not_ready", "a problem"),
                        ("not_installed", "isn't set up")):
        svc.why = code
        out = await skill.run("show_door_camera", {})
        assert out.startswith("error:") and words in out, code
    assert takeover.pending(ctx) == [] and svc.shown == []
    ctx.db.close()


async def test_already_on_stays_longer() -> None:
    skill, svc, ctx = _skill()
    svc.showing = "Front Door"
    out = await skill.run("show_door_camera", {})
    assert "already" in out and svc.kept == ["voice"] and takeover.pending(ctx) == []
    await skill.run("show_door_camera", {"camera": "backyard"})  # another camera: opened after the answer
    assert takeover.pending(ctx) == ["doorcam backyard"]
    ctx.db.close()


async def test_close_door_camera() -> None:
    skill, svc, ctx = _skill()
    assert "wasn't showing" in await skill.run("close_door_camera", {})
    svc.showing = "Front Door"
    assert "face is back" in await skill.run("close_door_camera", {})
    assert svc.closed[-1] == "asked in the voice chat"
    await skill.run("show_door_camera", {})  # asked for, then "no, stop" before it opened
    assert "face is back" in await skill.run("close_door_camera", {}) and takeover.pending(ctx) == []
    ctx.db.close()


async def test_offered_only_when_switched_on_and_notes() -> None:
    skill, svc, ctx = _skill()
    hub = SkillHub(ctx, [skill])
    names = {s["name"] for s in hub.specs()}
    assert {"show_door_camera", "close_door_camera"} <= names and "the front door" in hub.prompt_notes()
    assert skill.hearing_words() == ["Aosu", "Front Door"]
    assert skill.context_note() == ""
    svc.showing = "Front Door"
    assert "the Front Door camera is on your screen" in skill.context_note()
    svc.on = False
    assert not {"show_door_camera", "close_door_camera"} & {s["name"] for s in hub.specs()}
    ctx.doorcam = None
    assert skill.available() is False and (await skill.run("show_door_camera", {})).startswith("error:")
    ctx.db.close()


async def test_the_hub_builds_it_and_hides_it_until_switched_on() -> None:
    ctx = make_test_context()
    ctx.doorcam = DoorCameraService(ctx, screen=True)  # no mirroring, the parent's switch off
    hub = SkillHub(ctx)
    assert hub.get("doorcam") is not None
    assert "show_door_camera" not in {s["name"] for s in hub.specs()}
    ctx.db.close()
