"""Dashboard: LittleBot's own screen, live (``/api/screencast``)."""

from __future__ import annotations

import pytest

from littlebot.face.screencast import get_screencast

pygame = pytest.importorskip("pygame")


def _draw(cast, color=(30, 60, 90)):
    pygame.init()
    s = pygame.Surface((1024, 600))
    s.fill(color)
    cast.want()
    assert cast.offer(pygame, s)


async def test_signed_out_gets_nothing(client):
    assert (await client.get("/api/screencast/frame")).status_code == 401


async def test_the_newest_picture_then_nothing_new(authed, dctx, monkeypatch):
    from littlebot.dashboard.routes import screencast_routes

    monkeypatch.setattr(screencast_routes, "FRAME_WAIT_SECONDS", 0.05)
    cast = get_screencast(dctx)
    r = await authed.get("/api/screencast/frame")
    assert r.status_code == 204 and r.headers["X-Frame-Seq"] == "0" and r.headers["X-Screen"] == "on"
    assert (await authed.get("/api/screencast")).json()["watching"] is True  # asking is what makes pictures
    _draw(cast)
    r = await authed.get("/api/screencast/frame?after=0")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.headers["X-Frame-Seq"] == "1"
    assert r.content[:3] == b"\xff\xd8\xff" and r.headers["Cache-Control"] == "no-store"
    assert (await authed.get("/api/screencast/frame?after=1")).status_code == 204
    cast.set_dark(True)
    r = await authed.get("/api/screencast/frame?after=1")
    assert r.status_code == 204 and r.headers["X-Screen"] == "off"
