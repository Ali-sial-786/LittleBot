"""LittleBot's backups (littlebot/core/backup.py, scripts/backup.py): made while it runs, put back when the
database is damaged or by hand."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import stat
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from littlebot.core import backup
from littlebot.core.config import LittleBotConfig, load_config
from littlebot.core.context import build_core_context
from littlebot.core.storage import Database

ROOT = Path(__file__).resolve().parents[1]
NOON = datetime(2026, 12, 24, 12, 0, 0)


@pytest.fixture
def robot(tmp_path):
    """A data folder and a config folder as on a robot."""
    data, config = tmp_path / "data", tmp_path / "config"
    db = Database(data / backup.DB_NAME)
    db.kv_set("volume", 40)
    config.mkdir()
    (config / "local.yaml").write_text("robot_name: Bo\n")
    (config / "default.yaml").write_text("not mine\n")
    (data / "sounds").mkdir()
    (data / "sounds" / "giggle.wav").write_bytes(b"giggle")
    (data / "chatgpt_auth.json").write_text("secret")
    (data / "anthropic_api_key").write_text("secret")
    yield SimpleNamespace(data=data, config=config, db=db, folder=data / "backups",
                          make=lambda **kw: backup.make(data, config_dir=config, **kw))
    db.close()


def _value(path: Path, key: str = "volume") -> object:
    db = Database(path)
    try:
        return db.kv_get(key)
    finally:
        db.close()


def _break(path: Path) -> None:
    """As after a power cut: a piece of the file is something else."""
    raw = bytearray(path.read_bytes())
    raw[100:3000] = b"\x00" * 2900
    path.write_bytes(bytes(raw))


def test_a_copy_while_it_runs_has_what_is_its_own_and_no_secrets(robot):
    robot.db.kv_set("volume", 55)  # still in the write-ahead log
    c = robot.make(now=NOON)
    assert c.path.name == "littlebot-2026-12-24-120000.zip" and c.why == "daily"
    with zipfile.ZipFile(c.path) as z:
        assert sorted(z.namelist()) == ["config/local.yaml", "data/sounds/giggle.wav", "littlebot.db"]
        (robot.data / "x.db").write_bytes(z.read("littlebot.db"))
    assert _value(robot.data / "x.db") == 55
    assert stat.S_IMODE(c.path.stat().st_mode) == 0o600 and stat.S_IMODE(robot.folder.stat().st_mode) == 0o700
    assert [p.name for p in robot.folder.iterdir()] == [c.path.name]  # nothing half-made is left


def test_the_newest_are_kept_of_each_kind(robot):
    for day in reversed(range(12)):
        robot.make(now=NOON - timedelta(days=day), keep=7)
        robot.make(now=NOON - timedelta(days=day, hours=1), why="Before update", keep=7)
    there = backup.copies(robot.folder)
    assert [c.at for c in there if c.why == "daily"] == [NOON - timedelta(days=d) for d in range(7)]
    assert [c.at for c in there if c.why == "before-update"] == [NOON - timedelta(days=d, hours=1) for d in range(3)]
    assert there[0].at == NOON
    early = robot.make(now=NOON - timedelta(days=9000), keep=7)  # the clock was wrong: still not thrown away at once
    there = backup.copies(robot.folder)
    assert there[-1].path == early.path and sum(c.why == "daily" for c in there) == 7


@pytest.mark.parametrize("how", ["broken", "empty", "something else"])
def test_a_damaged_database_is_replaced_by_the_newest_good_copy(robot, caplog, how):
    robot.make(now=NOON - timedelta(days=1))
    robot.db.kv_set("volume", 60)
    robot.make(now=NOON)
    robot.db.kv_set("volume", 65)
    newest = robot.make(now=NOON + timedelta(days=1)).path
    robot.db.close()
    newest.write_bytes(newest.read_bytes()[:500])  # the power went while it was written to the card
    db = robot.data / backup.DB_NAME
    {"broken": lambda: _break(db), "empty": lambda: db.write_bytes(b""),
     "something else": lambda: db.write_bytes(b"\x00" * 8192)}[how]()
    assert backup.damage(db)
    said = backup.heal(db, robot.folder, now=NOON)
    assert said and "took its place" in said and said in caplog.text
    assert _value(db) == 60
    assert (robot.data / "littlebot.db.damaged-2026-12-24-120000").exists()  # kept, in case it can be read elsewhere
    assert backup.heal(db, robot.folder) is None


def test_without_a_copy_it_starts_as_new_instead_of_not_at_all(robot):
    robot.db.close()
    db = robot.data / backup.DB_NAME
    _break(db)
    said = backup.heal(db, robot.folder)
    assert said and "starts as new" in said and not db.exists()
    assert _value(db) is None


def test_a_good_or_missing_database_is_left_alone(robot, tmp_path):
    before = robot.data / backup.DB_NAME
    assert backup.heal(before, robot.folder) is None and _value(before) == 40
    assert backup.heal(tmp_path / "new.db", robot.folder) is None
    (tmp_path / "empty.db").write_bytes(b"")
    assert backup.heal(tmp_path / "empty.db", tmp_path / "none") is None  # SQLite makes a new one from it


def test_littlebot_starts_with_the_copy_after_a_power_cut(tmp_path, caplog):
    cfg = LittleBotConfig(mode="offline", data_dir=str(tmp_path / "data"))
    ctx = build_core_context(cfg)
    assert not ctx.extras
    ctx.db.kv_set("volume", 33)
    backup.make(cfg.data_path, config_dir=tmp_path)
    ctx.db.close()
    _break(cfg.data_path / backup.DB_NAME)
    ctx = build_core_context(cfg)
    assert ctx.db.kv_get("volume") == 33
    assert "took its place" in ctx.extras["database_healed"]
    ctx.db.close()


def test_a_damaged_database_is_not_copied_over_the_good_ones(robot):
    good = robot.make(now=NOON, keep=1)
    robot.db.close()
    _break(robot.data / backup.DB_NAME)
    with pytest.raises(backup.BackupError):
        robot.make(now=NOON + timedelta(days=1), keep=1)
    assert [c.path for c in backup.copies(robot.folder)] == [good.path]


def test_by_hand_everything_comes_back_and_what_was_there_is_copied_first(robot):
    c = robot.make(now=NOON)
    robot.db.kv_set("volume", 90)
    robot.db.close()
    (robot.config / "local.yaml").write_text("robot_name: Oops\n")
    done = backup.restore(c.path, robot.data, config_dir=robot.config)
    assert done == ["littlebot.db", "config/local.yaml", "data/sounds/giggle.wav"]
    assert _value(robot.data / backup.DB_NAME) == 40
    assert (robot.config / "local.yaml").read_text() == "robot_name: Bo\n"
    before = [b for b in backup.copies(robot.folder) if b.why == "before-restore"]
    backup.restore(before[0].path, robot.data, config_dir=robot.config, database_only=True)
    assert _value(robot.data / backup.DB_NAME) == 90
    assert (robot.config / "local.yaml").read_text() == "robot_name: Bo\n"


def test_only_files_of_a_backup_are_put_back(robot, tmp_path):
    c = robot.make(now=NOON)
    with zipfile.ZipFile(c.path, "a") as z:
        for name in ("../evil", "config/../../evil", "config/pi.yaml", "data/chatgpt_auth.json", "data/sounds/../../evil"):
            z.writestr(name, "evil")
    robot.db.close()
    done = backup.restore(c.path, robot.data, config_dir=robot.config)
    assert done == ["littlebot.db", "config/local.yaml", "data/sounds/giggle.wav"]
    assert not list(tmp_path.rglob("evil")) and (robot.data / "chatgpt_auth.json").read_text() == "secret"
    (tmp_path / "x.zip").write_bytes(b"no zip")
    with pytest.raises(backup.BackupError):
        backup.restore(tmp_path / "x.zip", robot.data, config_dir=robot.config)


async def test_every_day_by_itself(robot, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="littlebot.backup")
    monkeypatch.setattr(backup, "FIRST_S", 0.0)
    monkeypatch.setattr(backup, "CHECK_EVERY_S", 0.01)
    ctx = SimpleNamespace(config=SimpleNamespace(system=SimpleNamespace(backups=2), data_path=robot.data), db=robot.db,
                          extras={})
    s = backup.Backups(ctx, config_dir=robot.config)
    await s.start()
    for _ in range(200):
        if s.status()["copies"]:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    st = s.status()
    assert len(st["copies"]) == 1 and st["copies"][0]["why"] == "daily" and not s.due()  # one a day
    old = robot.folder / st["copies"][0]["name"]
    old.rename(old.with_name(f"littlebot-{datetime.now() - timedelta(days=1, minutes=1):%Y-%m-%d-%H%M%S}.zip"))
    for _ in range(200):
        if len(s.status()["copies"]) == 2:
            break
        await asyncio.sleep(0.01)
    assert len(s.status()["copies"]) == 2 and "backup: littlebot-" in caplog.text
    await s.stop()


async def test_none_when_switched_off_or_for_a_database_elsewhere(robot):
    for keep, path in ((0, robot.db.path), (7, ":memory:")):
        ctx = SimpleNamespace(config=SimpleNamespace(system=SimpleNamespace(backups=keep), data_path=robot.data),
                              db=SimpleNamespace(path=path), extras={})
        s = backup.Backups(ctx)
        await s.start()
        assert s._task is None
        await s.stop()


def test_the_command_lists_makes_and_puts_back(robot, capsys, monkeypatch):
    spec = importlib.util.spec_from_file_location("backup_script", ROOT / "scripts" / "backup.py")
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "_running", lambda: None)
    monkeypatch.setattr(backup, "CONFIG_DIR", robot.config)
    where = ["--data-dir", str(robot.data)]
    assert script.main(where) == 0 and "No backups yet" in capsys.readouterr().out
    assert script.main([*where, "restore", "latest", "--yes"]) == 1
    assert script.main([*where, "create"]) == 0
    assert script.main([*where, "list"]) == 0 and "by-hand" in capsys.readouterr().out
    robot.db.kv_set("volume", 1)
    robot.db.close()
    monkeypatch.setattr("builtins.input", lambda _q: "n")
    assert script.main([*where, "restore", "latest", "--database-only"]) == 1
    assert _value(robot.data / backup.DB_NAME) == 1
    assert script.main([*where, "restore", "latest", "--database-only", "--yes"]) == 0
    assert _value(robot.data / backup.DB_NAME) == 40


def test_seven_days_unless_told_otherwise():
    assert load_config().system.backups == 7
