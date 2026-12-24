"""Dashboard: the Aosu door camera (``/api/doorcam``): status, show, close, the parent's settings (checked), parents
only, CSRF, 503 without the service, and the card on the Assistant page."""

from __future__ import annotations

from typing import Any

from littlebot.doorcam.service import DoorCameraService


class FakeDoorcam:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.calls: list[tuple[str, Any]] = []
        self.active = False

    def status(self) -> dict[str, Any]:
        return {"available": True, "enabled": bool(self.ctx.settings.get("door_camera.enabled")),
                "active": self.active, "state": "showing" if self.active else None, "phones": []}

    async def show(self, camera: Any = None, *, source: str = "voice") -> dict[str, Any]:
        self.calls.append(("show", (camera, source)))
        self.active = True
        return {"ok": True, "camera": camera, "state": "showing", "opened": "camera", "error": None, "detail": "",
                "already": False}

    async def close(self, reason: str) -> bool:
        self.calls.append(("close", reason))
        was, self.active = self.active, False
        return was

    def change(self, values: dict[str, Any], *, source: str = "dashboard") -> str:
        self.calls.append(("change", values))
        if values.get("phone") == "nope":
            return "error: that phone isn't paired (pair it under Phone mirroring first)"
        return "ok: changed"


async def test_without_the_service(authed: Any) -> None:
    d = (await authed.get("/api/doorcam")).json()
    assert d["available"] is False and d["active"] is False and d["enabled"] is False
    assert (await authed.post("/api/doorcam/show", json={})).status_code == 503
    assert (await authed.post("/api/doorcam/close")).status_code == 503
    assert (await authed.put("/api/doorcam/settings", json={"enabled": True})).status_code == 503


async def test_show_and_close(authed: Any, dctx: Any) -> None:
    dctx.doorcam = FakeDoorcam(dctx)
    r = await authed.post("/api/doorcam/show", json={"camera": "Front Door"})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["status"]["active"] is True
    assert dctx.doorcam.calls == [("show", ("Front Door", "dashboard"))]
    assert (await authed.post("/api/doorcam/show", json={})).status_code == 200
    assert dctx.doorcam.calls[-1] == ("show", (None, "dashboard"))
    r = await authed.post("/api/doorcam/close")
    assert r.status_code == 200 and r.json()["closed"] is True and r.json()["active"] is False
    for bad in ({"camera": "x" * 41}, {"camera": "Front", "x": 1}, {"camera": 5}):
        assert (await authed.post("/api/doorcam/show", json=bad)).status_code in (400, 422), bad


async def test_the_settings(authed: Any, dctx: Any) -> None:
    dctx.doorcam = FakeDoorcam(dctx)
    r = await authed.put("/api/doorcam/settings", json={"enabled": True, "auto_events": ["doorbell"]})
    assert r.status_code == 200 and dctx.doorcam.calls[-1] == ("change", {"enabled": True,
                                                                          "auto_events": ["doorbell"]})
    r = await authed.put("/api/doorcam/settings", json={"phone": "nope"})
    assert r.status_code == 422 and "isn't paired" in r.json()["detail"]
    assert (await authed.put("/api/doorcam/settings", json={})).status_code in (400, 422)
    assert (await authed.put("/api/doorcam/settings", json={"auto": "maybe"})).status_code in (400, 422)


async def test_the_real_service_checks_the_settings(authed: Any, dctx: Any) -> None:
    dctx.doorcam = DoorCameraService(dctx, screen=True)
    r = await authed.put("/api/doorcam/settings", json={"auto_events": ["dragons"]})
    assert r.status_code == 422
    r = await authed.put("/api/doorcam/settings", json={"enabled": True, "auto_events": ["package", "doorbell"],
                                                       "camera": "Front Door"})
    d = r.json()
    assert r.status_code == 200 and d["enabled"] is True and d["auto_events"] == ["doorbell", "package"]
    assert d["camera"] == "Front Door" and dctx.settings.get("door_camera.enabled") is True
    assert (await authed.post("/api/doorcam/show", json={})).json()["ok"] is False  # no mirroring in this test


async def test_parents_only(client: Any, dctx: Any) -> None:
    dctx.doorcam = FakeDoorcam(dctx)
    assert (await client.get("/api/doorcam")).status_code in (401, 403)
    assert (await client.post("/api/doorcam/show", json={})).status_code in (401, 403)
    assert (await client.post("/api/doorcam/close")).status_code in (401, 403)
    assert (await client.put("/api/doorcam/settings", json={"enabled": True})).status_code in (401, 403)
    assert dctx.doorcam.calls == [] and dctx.settings.get("door_camera.enabled") is False


async def test_csrf_is_needed(authed: Any, dctx: Any) -> None:
    dctx.doorcam = FakeDoorcam(dctx)
    token = authed.headers.pop("X-CSRF-Token")
    assert (await authed.post("/api/doorcam/show", json={})).status_code == 403
    assert (await authed.put("/api/doorcam/settings", json={"enabled": True})).status_code == 403
    assert dctx.doorcam.calls == []
    authed.headers["X-CSRF-Token"] = token
    assert (await authed.post("/api/doorcam/show", json={})).status_code == 200


async def test_the_assistant_page_has_the_card(authed: Any) -> None:
    js = await authed.get("/static/js/pages/assistant.js")
    assert js.status_code == 200 and "doorcamPanel" in js.text
    r = await authed.get("/static/js/pages/doorcam_panel.js")
    assert r.status_code == 200
    for words in ("/doorcam/show", "/doorcam/close", "/doorcam/settings", "Allow the door camera",
                  "Show it by itself", "no screen lock", "Phone mirroring"):
        assert words in r.text, words
