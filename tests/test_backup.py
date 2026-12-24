"""LittleBot's backups (littlebot/core/backup.py, scripts/backup.py): made while it runs, put back when the
database is damaged or by hand."""

from __future__ import annotations

import asyncio
import errno
import importlib.util
import logging
import os
import sqlite3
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
    robot.make(now=NOON + timedelta(days=1), why="by-hand", keep=1)  # another kind: the daily ones are left alone
    assert sum(c.why == "daily" for c in backup.copies(robot.folder)) == 7


def test_a_strange_file_is_left_out_and_the_rest_is_copied(robot, caplog):
    sounds = robot.data / "sounds"
    os.utime(sounds / "giggle.wav", (0, 0))  # 1970: before zip files knew dates
    try:
        (sounds / os.fsdecode(b"caf\xe9.wav")).write_bytes(b"x")  # an old name, not in UTF-8
    except OSError:
        pytest.skip("this file system only takes UTF-8")
    c = robot.make(now=NOON)
    with zipfile.ZipFile(c.path) as z:
        assert sorted(z.namelist()) == ["config/local.yaml", "data/sounds/giggle.wav", "littlebot.db"]
        assert z.read("data/sounds/giggle.wav") == b"giggle"
    assert "is left out" in caplog.text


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
    healed = backup.heal(db, robot.folder, now=NOON)
    assert healed and healed.how == "copy" and "took its place" in healed.said and "took its place" in caplog.text
    assert _value(db) == 60
    assert (robot.data / "littlebot.db.damaged-2026-12-24-120000").exists()  # kept, in case it can be read elsewhere
    assert backup.heal(db, robot.folder) is None


def test_without_a_copy_it_starts_as_new_instead_of_not_at_all(robot):
    robot.db.close()
    db = robot.data / backup.DB_NAME
    _break(db)
    healed = backup.heal(db, robot.folder)
    assert healed and healed.how == "new" and "starts as new" in healed.said and not db.exists()
    assert _value(db) is None


def test_a_database_that_can_still_be_read_loses_nothing(robot):
    """It used to be thrown away, also on the first day, when there is no copy: profile, password and all."""
    robot.make(now=NOON - timedelta(days=1))
    robot.db.kv_set("volume", 77)  # after the last copy
    robot.db.close()
    db = robot.data / backup.DB_NAME
    raw = bytearray(db.read_bytes())
    raw[36:40] = (5).to_bytes(4, "big")  # "there are 5 free pages": there are none
    db.write_bytes(bytes(raw))
    assert "Freelist" in str(backup.damage(db))
    healed = backup.heal(db, robot.folder, now=NOON)
    assert healed and healed.how == "repaired" and backup.damage(db) is None and _value(db) == 77
    assert (robot.data / "littlebot.db.damaged-2026-12-24-120000").exists()
    assert stat.S_IMODE(db.stat().st_mode) == 0o600


def test_without_a_copy_what_can_still_be_read_is_kept(robot):
    robot.db.execute("CREATE TABLE stories (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT)")
    robot.db.executemany("INSERT INTO stories(text) VALUES (?)", [("x" * 500,) for _ in range(200)])
    robot.db.execute("CREATE INDEX by_text ON stories(text)")
    robot.db.kv_set("setting:privacy.camera_enabled", False)
    root = robot.db.query_one("SELECT rootpage FROM sqlite_master WHERE name = 'stories'")["rootpage"]
    robot.db.close()
    db = robot.data / backup.DB_NAME
    raw = bytearray(db.read_bytes())
    middle = root + 12  # one of the pages with stories in it
    raw[(middle - 1) * 4096:middle * 4096] = b"\x00" * 4096
    db.write_bytes(bytes(raw))
    healed = backup.heal(db, robot.folder)
    assert healed and healed.how == "part" and backup.damage(db) is None
    assert _value(db) == 40 and _value(db, "setting:privacy.camera_enabled") is False
    new = Database(db)
    assert 150 < new.query_one("SELECT count(*) AS n FROM stories")["n"] < 200  # both sides of the damaged piece
    new.close()


def test_a_database_that_is_gone_comes_back_from_the_copy(robot, tmp_path):
    robot.make(now=NOON)
    robot.db.kv_set("volume", 41)
    db = robot.data / backup.DB_NAME
    log_left = Path(f"{db}-wal").read_bytes()
    robot.db.close()
    db.unlink()
    Path(f"{db}-wal").write_bytes(log_left)  # of the one that is gone: it must not be played into the copy
    healed = backup.heal(db, robot.folder, now=NOON)
    assert healed and healed.how == "copy" and "was gone" in healed.said
    assert _value(db) == 40


def test_with_no_room_left_nothing_is_thrown_away(robot, monkeypatch):
    robot.make(now=NOON)
    robot.db.close()
    db = robot.data / backup.DB_NAME
    _break(db)
    was = db.read_bytes()

    def full(*_a: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(backup.shutil, "copyfileobj", full)
    healed = backup.heal(db, robot.folder)
    assert healed and healed.how == "stuck" and "free space" in healed.said and "No space left" in healed.said
    assert db.read_bytes() == was and sorted(p.name for p in robot.data.glob("littlebot.db*")) == ["littlebot.db"]
    monkeypatch.undo()
    assert backup.heal(db, robot.folder).how == "copy"  # once there is room


def test_a_piece_of_the_card_that_can_not_be_read_is_damage(robot, monkeypatch):
    robot.make(now=NOON)
    robot.db.close()
    db, connect, tries = robot.data / backup.DB_NAME, sqlite3.connect, []

    def worn_out(path: object, *a: object, **kw: object) -> sqlite3.Connection:
        if Path(str(path)) == db:
            tries.append(path)
            e = sqlite3.OperationalError("disk I/O error")
            e.sqlite_errorcode = sqlite3.SQLITE_IOERR_READ
            raise e
        return connect(path, *a, **kw)

    monkeypatch.setattr(backup.sqlite3, "connect", worn_out)
    monkeypatch.setattr(backup.time, "sleep", lambda s: None)
    healed = backup.heal(db, robot.folder)
    monkeypatch.undo()
    assert healed and healed.how == "copy" and len(tries) >= 2 and _value(db) == 40  # not after one bad moment


def test_a_database_in_use_is_not_damaged(robot, monkeypatch):
    def busy(*_a: object, **_kw: object) -> None:
        e = sqlite3.OperationalError("database is locked")
        e.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise e

    monkeypatch.setattr(backup.sqlite3, "connect", busy)
    assert backup.damage(robot.data / backup.DB_NAME) is None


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
    assert ctx.extras["database_healed"].how == "copy"
    st = backup.Backups(ctx).status()
    assert st["healed_how"] == "copy" and "took its place" in st["healed"]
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


def test_what_can_not_be_copied_first_is_moved_not_lost(robot):
    c = robot.make(now=NOON)
    robot.db.close()
    db = robot.data / backup.DB_NAME
    _break(db)
    was = db.read_bytes()
    (robot.config / "local.yaml").write_text("robot_name: Newer\n")
    told: list[str] = []
    backup.restore(c.path, robot.data, config_dir=robot.config, tell=told.append)
    assert _value(db) == 40 and (robot.config / "local.yaml").read_text() == "robot_name: Bo\n"
    aside = next(robot.folder.glob("before-restore-*"))
    assert len(told) == 1 and str(aside) in told[0] and "damaged" in told[0]
    assert (aside / "littlebot.db").read_bytes() == was
    assert (aside / "config" / "local.yaml").read_text() == "robot_name: Newer\n"
    assert (aside / "sounds" / "giggle.wav").exists()


def test_what_can_not_be_moved_either_stays_and_nothing_is_put_back(robot, monkeypatch):
    c = robot.make(now=NOON)
    robot.db.close()
    db, move = robot.data / backup.DB_NAME, backup.shutil.move
    _break(db)
    was = db.read_bytes()

    def stuck(what: str, to: Path) -> object:
        if Path(what).name == "giggle.wav" and "before-restore" in str(to):
            raise PermissionError("no")
        return move(what, to)

    monkeypatch.setattr(backup.shutil, "move", stuck)
    with pytest.raises(backup.BackupError):
        backup.restore(c.path, robot.data, config_dir=robot.config)
    assert db.read_bytes() == was and (robot.config / "local.yaml").exists()


def test_the_copy_being_put_back_is_never_thrown_away(robot):
    first = robot.make(now=NOON - timedelta(days=30), why="before-restore")
    for day in range(3):
        robot.make(now=NOON + timedelta(days=9000 + day), why="before-restore")
    first = robot.make(now=NOON - timedelta(days=30), why="before-restore")  # (the oldest: the next one would go)
    robot.db.close()
    backup.restore(first.path, robot.data, config_dir=robot.config)
    assert first.path.exists() and _value(robot.data / backup.DB_NAME) == 40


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


async def test_whatever_goes_wrong_with_the_daily_copy_is_told(robot, monkeypatch, caplog):
    ctx = SimpleNamespace(config=SimpleNamespace(system=SimpleNamespace(backups=2), data_path=robot.data), db=robot.db,
                          extras={})
    s = backup.Backups(ctx, config_dir=robot.config)
    monkeypatch.setattr(backup, "make", lambda *a, **kw: 1 / 0)
    with pytest.raises(backup.BackupError):
        await s.make()
    assert s.status()["failed"] == "division by zero" and "no copy could be made" in caplog.text


async def test_none_when_switched_off_or_for_a_database_elsewhere(robot):
    for keep, path in ((0, robot.db.path), (7, ":memory:")):
        ctx = SimpleNamespace(config=SimpleNamespace(system=SimpleNamespace(backups=keep), data_path=robot.data),
                              db=SimpleNamespace(path=path), extras={})
        s = backup.Backups(ctx)
        await s.start()
        assert s._task is None
        await s.stop()


@pytest.fixture
def script():
    spec = importlib.util.spec_from_file_location("backup_script", ROOT / "scripts" / "backup.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("state", "runs"), [("active", True), ("failed", True), ("activating", True),
                                             ("inactive", False), ("", False)])
def test_a_service_that_keeps_failing_is_started_again_with_what_was_put_back(robot, script, monkeypatch, state, runs):
    """The start limit: systemd refuses to start what failed too often, until it is told to forget that."""
    c = robot.make(now=NOON)
    robot.db.close()
    asked: list[list[str]] = []

    def systemctl(cmd: list[str], **_kw: object) -> SimpleNamespace:
        asked.append([x for x in cmd if x not in ("systemctl", "--user", "littlebot.service")])
        return SimpleNamespace(returncode=0, stdout=f"ActiveState={state}\n" if "show" in cmd and "--user" in cmd
                               else "ActiveState=inactive\n" if "show" in cmd else "")

    monkeypatch.setattr(script.subprocess, "run", systemctl)
    monkeypatch.setattr(script.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(backup, "CONFIG_DIR", robot.config)
    assert script.main(["--data-dir", str(robot.data), "restore", c.path.name, "--yes"]) == 0
    assert [a[0] for a in asked if a[0] != "show"] == (["stop", "reset-failed", "start"] if runs else [])


def test_the_command_lists_makes_and_puts_back(robot, script, capsys, monkeypatch):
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


def test_an_update_of_a_new_robot_has_nothing_to_copy_yet(script, tmp_path, capsys):
    """(scripts/update.py asks with --if-any: before LittleBot's first start there is no database.)"""
    where = ["--data-dir", str(tmp_path), "create"]
    assert script.main([*where, "--if-any"]) == 0 and "Nothing to back up yet" in capsys.readouterr().out
    assert script.main(where) == 1 and "No backup could be made" in capsys.readouterr().err
    (tmp_path / backup.DB_NAME).write_text("not a database at all")
    assert script.main([*where, "--if-any"]) == 1  # there is something, and it can't be copied: that is said


def test_seven_days_unless_told_otherwise():
    assert load_config().system.backups == 7
