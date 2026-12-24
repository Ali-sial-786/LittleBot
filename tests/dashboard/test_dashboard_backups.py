"""Dashboard: the copies of the settings (``/api/system/backups``): behind the login, made now, downloaded."""

from __future__ import annotations

import io
import zipfile
from types import SimpleNamespace

from littlebot.core.backup import Backups
from littlebot.core.storage import Database


def _service(dctx, tmp_path) -> Backups:
    db = Database(tmp_path / "littlebot.db")
    db.kv_set("volume", 12)
    ctx = SimpleNamespace(config=SimpleNamespace(system=SimpleNamespace(backups=7), data_path=tmp_path), db=db, extras={})
    dctx.backup = Backups(ctx, config_dir=tmp_path / "config")
    return dctx.backup


async def test_only_the_parent(client, dctx, tmp_path):
    _service(dctx, tmp_path)
    assert (await client.get("/api/system/backups")).status_code == 401
    assert (await client.post("/api/system/backups")).status_code in (401, 403)
    assert (await client.get("/api/system/backups/littlebot-2026-12-24-120000.zip")).status_code == 401


async def test_made_now_listed_and_downloaded(authed, dctx, tmp_path):
    _service(dctx, tmp_path)
    assert (await authed.get("/api/system/backups")).json()["copies"] == []
    d = (await authed.post("/api/system/backups")).json()
    assert d["ok"] and d["copies"][0]["why"] == "by-hand" and d["failed"] is None
    r = await authed.get(f"/api/system/backups/{d['copies'][0]['name']}")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert "littlebot.db" in zipfile.ZipFile(io.BytesIO(r.content)).namelist()


async def test_nothing_else_can_be_downloaded(authed, dctx, tmp_path):
    _service(dctx, tmp_path)
    for name in ("littlebot.db", "..%2Flittlebot.db", "littlebot-2026-12-24-120000.zip"):
        assert (await authed.get(f"/api/system/backups/{name}")).status_code == 404


async def test_a_failing_backup_says_why(authed, dctx, tmp_path):
    s = _service(dctx, tmp_path)
    s.ctx.db.close()
    (tmp_path / "littlebot.db").write_bytes(b"\x01" * 9000)
    r = await authed.post("/api/system/backups")
    assert r.status_code == 500 and "No backup could be made" in r.json()["detail"]
    assert (await authed.get("/api/system/backups")).json()["failed"]


async def test_without_a_database_file_there_is_nothing_to_back_up(authed, dctx):
    r = await authed.get("/api/system/backups")
    assert r.status_code == 409 and "in this setup" in r.json()["detail"]
